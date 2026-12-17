"""Postgres (Supabase) access with pg8000: a 100 % pure-Python driver, no native DLLs.

pg8000 is used instead of psycopg because on some Windows machines (Smart App Control /
App Control) the libpq DLL bundled with psycopg[binary] gets blocked. The `Connection`
class mimics the part of the psycopg API used by the rest of the code:
`conn.execute(sql, params)` returning rows as dicts, plus `commit`, `rollback` and `with`.
"""
import json
import ssl
import uuid
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from urllib.parse import parse_qs, unquote, urlparse

import pg8000.dbapi

from .config import env
from .crypto import decrypt, encrypt


class Result:
    """Query result; rows are returned as dicts {column: value}."""

    def __init__(self, cursor):
        self._cur = cursor
        self._cols = [d[0] for d in cursor.description] if cursor.description else None

    def fetchone(self):
        if self._cols is None:
            return None
        row = self._cur.fetchone()
        return None if row is None else dict(zip(self._cols, row))

    def fetchall(self):
        if self._cols is None:
            return []
        return [dict(zip(self._cols, r)) for r in self._cur.fetchall()]


class Connection:
    def __init__(self, raw):
        self._raw = raw

    def execute(self, sql: str, params=None) -> Result:
        cur = self._raw.cursor()
        cur.execute(sql, tuple(params) if params else ())
        return Result(cur)

    def commit(self) -> None:
        self._raw.commit()

    def rollback(self) -> None:
        self._raw.rollback()

    def close(self) -> None:
        self._raw.close()


def _ssl_context(mode: str, host: str):
    """libpq-style sslmode. `require` encrypts without verifying the certificate (same as
    psycopg by default); `verify-full` also verifies it; `disable` uses no TLS."""
    if mode == "disable":
        return None
    ctx = ssl.create_default_context()
    if mode != "verify-full":
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
    return ctx


def _connect_kwargs(url: str) -> dict:
    u = urlparse(url)
    q = {k: v[0] for k, v in parse_qs(u.query).items()}
    host = q.get("host") or u.hostname or "localhost"
    port = int(q.get("port") or u.port or 5432)
    local = host.startswith("/") or host in ("localhost", "127.0.0.1")
    mode = env("DATABASE_SSLMODE") or q.get("sslmode") or ("disable" if local else "require")
    kwargs = {
        "user": unquote(u.username or "postgres"),
        "password": unquote(u.password) if u.password else None,
        "database": (u.path or "/postgres").lstrip("/") or "postgres",
        "ssl_context": _ssl_context(mode, host),
    }
    if host.startswith("/"):  # unix socket (local tests)
        kwargs["unix_sock"] = f"{host}/.s.PGSQL.{port}"
    else:
        kwargs["host"], kwargs["port"] = host, port
    return kwargs


@contextmanager
def connect():
    raw = pg8000.dbapi.connect(**_connect_kwargs(env("DATABASE_URL", required=True)))
    conn = Connection(raw)
    try:
        yield conn
        conn.commit()
    except BaseException:
        conn.rollback()
        raise
    finally:
        conn.close()


def resolve_user_id(conn) -> str:
    """Athlete UUID: ATHLETE_USER_ID or the only user in the users table."""
    explicit = env("ATHLETE_USER_ID")
    if explicit:
        return explicit
    rows = conn.execute("SELECT id FROM users ORDER BY created_at LIMIT 2").fetchall()
    if len(rows) != 1:
        raise RuntimeError(
            f"Found {len(rows)} rows in the users table (expected exactly 1); set ATHLETE_USER_ID."
        )
    return str(rows[0]["id"])


# ── Garmin session (encrypted token) ────────────────────────────────────────
SESSION_TTL = timedelta(days=30)


def load_garmin_token(conn, user_id: str) -> str | None:
    row = conn.execute(
        "SELECT token_enc FROM user_sessions WHERE user_id = %s AND source = 'garmin'",
        (user_id,),
    ).fetchone()
    if not row:
        return None
    token = decrypt(row["token_enc"])
    return token or None


def save_garmin_token(conn, user_id: str, token_str: str) -> None:
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    conn.execute(
        """
        INSERT INTO user_sessions (user_id, source, token_enc, expires_at, created_at, updated_at)
        VALUES (%s, 'garmin', %s, %s, %s, %s)
        ON CONFLICT (user_id, source) DO UPDATE
           SET token_enc = EXCLUDED.token_enc,
               expires_at = EXCLUDED.expires_at,
               updated_at = EXCLUDED.updated_at
        """,
        (user_id, encrypt(token_str), now + SESSION_TTL, now, now),
    )


# ── Activities and splits ────────────────────────────────────────────────────
ACTIVITY_COLS = (
    "source_id", "source", "start_time", "name", "sport", "distance_km", "duration_sec",
    "avg_pace_min_km", "avg_hr", "max_hr", "calories", "elevation_gain_m", "avg_cadence",
    "training_load", "vo2max_estimate", "avg_temperature", "avg_power_watts", "avg_swolf",
    "max_power_watts", "norm_power_watts", "avg_ground_contact_ms", "avg_vertical_oscillation_cm",
    "avg_vertical_ratio_pct", "avg_stride_length_m", "avg_gct_balance_pct", "device_id",
    "avg_gap_pace_min_km", "raw_json",
)


def upsert_activity(conn, user_id: str, act: dict) -> tuple[str, bool]:
    """Insert or update an activity. Returns (activity_id, is_new).

    The UUID is generated here: `activities.id` has no DEFAULT in the schema.
    """
    cols = ", ".join(ACTIVITY_COLS)
    placeholders = ", ".join(["%s"] * len(ACTIVITY_COLS))
    updates = ", ".join(
        f"{c} = EXCLUDED.{c}" for c in ACTIVITY_COLS if c not in ("source_id", "source")
    )
    row = conn.execute(
        f"""
        INSERT INTO activities (id, user_id, {cols}, synced_at)
        VALUES (%s, %s, {placeholders}, NOW())
        ON CONFLICT (user_id, source_id, source) DO UPDATE SET {updates}, synced_at = NOW()
        RETURNING id, (xmax = 0) AS inserted
        """,
        (str(uuid.uuid4()), user_id, *[act[c] for c in ACTIVITY_COLS]),
    ).fetchone()
    return str(row["id"]), bool(row["inserted"])


SPLIT_COLS = ("km", "distance_m", "duration_sec", "pace_min_km", "avg_hr", "max_hr", "avg_cadence",
              "elevation_gain_m", "elevation_loss_m", "temperature", "power_watts", "max_power_watts",
              "norm_power_watts", "ground_contact_ms", "vertical_oscillation_cm", "vertical_ratio_pct",
              "stride_length_m", "gct_balance_pct", "gap_pace_min_km")


def replace_splits(conn, user_id: str, activity_id: str, splits: list[dict]) -> int:
    conn.execute("DELETE FROM splits WHERE activity_id = %s", (activity_id,))
    cols = ", ".join(SPLIT_COLS)
    placeholders = ", ".join(["%s"] * len(SPLIT_COLS))
    for sp in splits:
        conn.execute(
            f"INSERT INTO splits (activity_id, user_id, {cols}) VALUES (%s, %s, {placeholders})",
            (activity_id, user_id, *[sp.get(c) for c in SPLIT_COLS]),
        )
    conn.execute(
        "UPDATE activities SET total_splits = %s WHERE id = %s", (len(splits), activity_id)
    )
    return len(splits)


def activity_needs_extras(conn, activity_id: str) -> bool:
    """Is the detail (stamina) of this activity still missing? Lets a normal sync backfill the
    last few days on its own without forcing anything."""
    row = conn.execute("SELECT detail_json IS NULL AS missing FROM activities WHERE id = %s",
                       (activity_id,)).fetchone()
    return bool(row and row["missing"])


def save_activity_extras(conn, activity_id: str, stamina: dict, detail, splits_raw,
                         impact_load=None) -> None:
    """Store stamina and the raw responses. COALESCE: if Garmin returns nothing this time,
    what was already stored is kept."""
    conn.execute(
        """
        UPDATE activities
           SET stamina_start = COALESCE(%s, stamina_start),
               stamina_end   = COALESCE(%s, stamina_end),
               stamina_min   = COALESCE(%s, stamina_min),
               impact_load   = COALESCE(%s, impact_load),
               detail_json   = COALESCE(%s::jsonb, detail_json),
               splits_json   = COALESCE(%s::jsonb, splits_json)
         WHERE id = %s
        """,
        (stamina.get("stamina_start"), stamina.get("stamina_end"), stamina.get("stamina_min"),
         impact_load,
         None if detail is None else json.dumps(detail, ensure_ascii=False),
         None if splits_raw is None else json.dumps(splits_raw, ensure_ascii=False),
         activity_id),
    )


def last_activity_date(conn, user_id: str):
    row = conn.execute(
        "SELECT max(start_time)::date AS d FROM activities WHERE user_id = %s AND source = 'garmin'",
        (user_id,),
    ).fetchone()
    return row["d"] if row else None


# ── Watch thresholds and zones (migration 007) ──────────────────────────────
THRESHOLD_COLS = ("calendar_date", "lthr_bpm", "lt_speed_raw", "lt_pace_min_km", "running_ftp_w",
                  "cycling_ftp_w", "max_hr_bpm", "rhr_bpm", "vo2max_running", "vo2max_cycling")


def _json_or_none(value):
    return None if value is None else json.dumps(value, ensure_ascii=False, default=str)


def last_threshold_fingerprint(conn, user_id: str) -> str | None:
    row = conn.execute(
        "SELECT fingerprint FROM athlete_thresholds WHERE user_id = %s ORDER BY observed_at DESC, id DESC LIMIT 1",
        (user_id,),
    ).fetchone()
    return row["fingerprint"] if row else None


def insert_thresholds(conn, user_id: str, values: dict, raw: dict, fingerprint: str) -> None:
    cols = ", ".join(THRESHOLD_COLS)
    placeholders = ", ".join(["%s"] * len(THRESHOLD_COLS))
    conn.execute(
        f"""
        INSERT INTO athlete_thresholds (user_id, {cols}, hr_zones, power_zones, raw, fingerprint)
        VALUES (%s, {placeholders}, %s::jsonb, %s::jsonb, %s::jsonb, %s)
        """,
        (user_id, *[values.get(c) for c in THRESHOLD_COLS],
         _json_or_none(values.get("hr_zones")), _json_or_none(values.get("power_zones")),
         _json_or_none(raw), fingerprint),
    )


# ── Daily wellness ────────────────────────────────────────────────────────
WELLNESS_COLS = (
    "hrv_ms", "sleep_hours", "sleep_score", "rhr_bpm", "body_battery_max",
    "body_battery_min", "stress_avg", "training_readiness",
)


def upsert_wellness(conn, user_id: str, day, values: dict, raw_json: str) -> None:
    cols = ", ".join(WELLNESS_COLS)
    placeholders = ", ".join(["%s"] * len(WELLNESS_COLS))
    # COALESCE: a partial Garmin failure does not erase what we already had for that day.
    updates = ", ".join(
        f"{c} = COALESCE(EXCLUDED.{c}, wellness_log.{c})" for c in WELLNESS_COLS
    )
    conn.execute(
        f"""
        INSERT INTO wellness_log (user_id, date, {cols}, raw, source, updated_at)
        VALUES (%s, %s, {placeholders}, %s::jsonb, 'garmin', NOW())
        ON CONFLICT (user_id, date) DO UPDATE
           SET {updates}, raw = EXCLUDED.raw, source = 'garmin', updated_at = NOW()
        """,
        (user_id, day, *[values.get(c) for c in WELLNESS_COLS], raw_json),
    )


def log_sync(conn, user_id: str, mode: str, from_date: str, fetched: int, new: int,
             splits: int, duration: float, status: str, error: str | None = None) -> None:
    conn.execute(
        """
        INSERT INTO sync_log (user_id, synced_at, source, mode, from_date, activities_fetched,
                              activities_new, splits_saved, duration_sec, status, error)
        VALUES (%s, NOW(), 'garmin', %s, %s, %s, %s, %s, %s, %s, %s)
        """,
        (user_id, mode, from_date, fetched, new, splits, duration, status, error),
    )


# ── Plan ↔ activity (migration 004) ─────────────────────────────────────────
# ── Strength / HIIT sessions (migration 010) ────────────────────────────────
def log_manual_session(conn, sport: str, minutes: int, at=None, name: str | None = None,
                       avg_hr: int | None = None, rpe: int | None = None, notes: str | None = None) -> str:
    """Log a session recorded without the watch (strength, hiit or cardio). Returns the activity id."""
    row = conn.execute(
        "SELECT coach.log_manual_session(%s, %s, %s, %s, %s, %s, %s) AS id",
        (sport, minutes, at, name, avg_hr, rpe, notes),
    ).fetchone()
    return str(row["id"])


def absorb_manual_sessions(conn) -> int:
    """Merge manual sessions with the Garmin one of the same day. Returns how many."""
    row = conn.execute("SELECT coach.absorb_manual_sessions() AS n").fetchone()
    return int(row["n"] or 0)


def link_planned_activities(conn) -> int:
    """Link plans without an activity to the same-day, same-sport activity. Returns how many."""
    row = conn.execute("SELECT coach.link_planned_activities() AS n").fetchone()
    return int(row["n"] or 0)


# ── Pushing plans to the watch (v0.3.0) ─────────────────────────────────────
PLAN_COLS = ("id", "planned_date", "sport", "title", "session_type", "target_distance_km",
             "target_duration_min", "description", "structure", "status", "garmin_workout_id",
             "garmin_course_id", "route_id", "garmin_schedule_id", "garmin_scheduled_date",
             "garmin_synced_hash")
_PLAN_SELECT = (", ".join(f"p.{c}" for c in PLAN_COLS)
                + ", r.name AS route_name, r.distance_km AS route_distance_km,"
                  " r.garmin_course_id AS route_garmin_course_id"
                  " FROM planned_workouts p LEFT JOIN routes r ON r.id = p.route_id")


def plans_to_push(conn, user_id: str, days: int = 7, plan_id: str | None = None) -> list[dict]:
    """Plans waiting to be pushed: today to today+days, 'planned', no garmin_workout_id.

    With plan_id it returns that plan whatever its status (to resend or update it).
    Includes its route data (route_name, route_distance_km, route_garmin_course_id).
    """
    if plan_id:
        rows = conn.execute(f"SELECT {_PLAN_SELECT} WHERE p.user_id = %s AND p.id = %s",
                            (user_id, plan_id)).fetchall()
    else:
        rows = conn.execute(
            f"""
            SELECT {_PLAN_SELECT}
            WHERE p.user_id = %s AND p.status = 'planned' AND p.garmin_workout_id IS NULL
              AND p.planned_date BETWEEN current_date AND current_date + %s::int
            ORDER BY p.planned_date, p.created_at
            """,
            (user_id, days),
        ).fetchall()
    for r in rows:
        r["id"] = str(r["id"])
        r["route_id"] = str(r["route_id"]) if r["route_id"] else None
    return rows


def plans_to_sync(conn, user_id: str) -> list[dict]:
    """Plans already pushed to Garmin that may have changed (v0.5.0).

    Future ones (today onwards, by current date or by the date they hold in Garmin) with a
    garmin_workout_id, in status 'planned' or 'skipped'. `push_plans` decides which changed.
    Past ones are left alone: they were done (or not) and Garmin keeps their history.
    """
    rows = conn.execute(
        f"""
        SELECT {_PLAN_SELECT}
        WHERE p.user_id = %s AND p.garmin_workout_id IS NOT NULL
          AND p.status IN ('planned', 'skipped')
          AND (p.planned_date >= current_date OR p.garmin_scheduled_date >= current_date)
        ORDER BY p.planned_date, p.created_at
        """,
        (user_id,),
    ).fetchall()
    for r in rows:
        r["id"] = str(r["id"])
        r["route_id"] = str(r["route_id"]) if r["route_id"] else None
    return rows


def set_garmin_workout_id(conn, plan_id: str, workout_id: str) -> None:
    conn.execute("UPDATE planned_workouts SET garmin_workout_id = %s WHERE id = %s",
                 (str(workout_id), plan_id))


def set_garmin_sync_state(conn, plan_id: str, schedule_id, scheduled_date, synced_hash: str) -> None:
    """Store what was pushed: calendar entry, scheduled date and fingerprint (v0.5.0)."""
    conn.execute(
        """UPDATE planned_workouts
              SET garmin_schedule_id = %s, garmin_scheduled_date = %s, garmin_synced_hash = %s
            WHERE id = %s""",
        (str(schedule_id) if schedule_id else None, scheduled_date, synced_hash, plan_id))


def clear_garmin_sync_state(conn, plan_id: str) -> None:
    """The workout is no longer in Garmin: the plan goes back to 'to push'."""
    conn.execute(
        """UPDATE planned_workouts
              SET garmin_workout_id = NULL, garmin_schedule_id = NULL,
                  garmin_scheduled_date = NULL, garmin_synced_hash = NULL
            WHERE id = %s""",
        (plan_id,))


def set_plan_course_id(conn, plan_id: str, course_id: str) -> None:
    conn.execute("UPDATE planned_workouts SET garmin_course_id = %s WHERE id = %s",
                 (str(course_id), plan_id))


# ── GPX routes (migration 005) ──────────────────────────────────────────────
ROUTE_COLS = ("name", "source", "gpx", "distance_km", "elevation_gain_m", "elevation_loss_m",
              "points", "start_lat", "start_lon", "garmin_course_id", "notes")


def insert_route(conn, user_id: str, route: dict) -> str:
    cols = ", ".join(ROUTE_COLS)
    placeholders = ", ".join(["%s"] * len(ROUTE_COLS))
    row = conn.execute(
        f"INSERT INTO routes (user_id, {cols}) VALUES (%s, {placeholders}) RETURNING id",
        (user_id, *[route.get(c) for c in ROUTE_COLS]),
    ).fetchone()
    return str(row["id"])


def list_routes(conn, user_id: str) -> list[dict]:
    return conn.execute(
        "SELECT id::text AS id, name, source, distance_km, elevation_gain_m, garmin_course_id "
        "FROM routes WHERE user_id = %s ORDER BY name", (user_id,),
    ).fetchall()


def get_route(conn, user_id: str, route_id: str) -> dict | None:
    return conn.execute(
        "SELECT id::text AS id, name, gpx, garmin_course_id FROM routes WHERE user_id = %s AND id = %s",
        (user_id, route_id),
    ).fetchone()


def garmin_course_ids(conn, user_id: str) -> set[str]:
    rows = conn.execute("SELECT garmin_course_id FROM routes WHERE user_id = %s "
                        "AND garmin_course_id IS NOT NULL", (user_id,)).fetchall()
    return {r["garmin_course_id"] for r in rows}


def set_route_course_id(conn, route_id: str, course_id: str) -> None:
    conn.execute("UPDATE routes SET garmin_course_id = %s, updated_at = NOW() WHERE id = %s",
                 (str(course_id), route_id))
