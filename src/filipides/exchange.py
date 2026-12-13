"""Hand data to any chat assistant and take its plan back, without a database connection on its side.

`export` reads the `coach.*` views and renders them as Markdown or JSON, to paste into a chat.
`import-plan` reads the JSON the assistant answers with, validates it (same rules as `push-plan`,
see `workouts.py`) and inserts it into `planned_workouts`.

Parsing and rendering are pure functions (no network or database) so they can be tested.
"""
from __future__ import annotations

import datetime as dt
import json
import re
from decimal import Decimal
from typing import Any

from .workouts import PlanError, build_garmin_workout, unsupported_reason

SPORTS = ("running", "cycling", "swimming", "strength", "other")
SESSION_TYPES = ("easy", "long", "tempo", "intervals", "hills", "trail", "race", "recovery",
                 "rest", "strength", "other")
MAX_WORKOUTS = 60
SOURCE_RE = re.compile(r"[a-z0-9_-]{1,20}")
UUID_RE = re.compile(r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}")

# Every key a workout in the JSON may have; anything else is most likely a typo (e.g. "date").
_FIELDS = {"planned_date", "sport", "title", "session_type", "target_distance_km", "target_duration_min",
           "target_elevation_m", "target_rpe", "description", "structure", "shoe_id", "route_id"}


class PlanImportError(ValueError):
    """The JSON cannot be imported. `problems` has one line per issue, ready to show to the assistant."""

    def __init__(self, problems: list[str]):
        self.problems = problems
        super().__init__("; ".join(problems))


# ── Import: JSON -> validated rows ──────────────────────────────────────────
def _extract_json(text: str) -> Any:
    """Parse JSON, tolerating a Markdown code fence around it (chat assistants add one)."""
    text = text.strip()
    fence = re.search(r"```(?:json)?\s*\n(.*?)```", text, re.DOTALL)
    if fence:
        text = fence.group(1).strip()
    try:
        return json.loads(text)
    except json.JSONDecodeError as exc:
        raise PlanImportError([f"not valid JSON: {exc.msg} (line {exc.lineno}, column {exc.colno})"]) from exc


def _number(value: Any, name: str, problems: list[str], where: str, *, integer: bool = False,
            low: float = 0, high: float | None = None) -> float | int | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        problems.append(f"{where}: {name} must be a number, not {value!r}")
        return None
    if value < low or (high is not None and value > high):
        limit = f"between {low:g} and {high:g}" if high is not None else f"at least {low:g}"
        problems.append(f"{where}: {name} must be {limit}, not {value!r}")
        return None
    if integer:
        if int(value) != value:
            problems.append(f"{where}: {name} must be a whole number, not {value!r}")
            return None
        return int(value)
    return float(value)


def _validate_workout(raw: Any, index: int, problems: list[str]) -> dict | None:
    where = f"workout {index + 1}"
    if not isinstance(raw, dict):
        problems.append(f"{where}: must be an object, not {type(raw).__name__}")
        return None
    unknown = sorted(set(raw) - _FIELDS)
    if unknown:
        problems.append(f"{where}: unknown field(s) {unknown}; allowed: {sorted(_FIELDS)}")
    before = len(problems)

    try:
        day = dt.date.fromisoformat(str(raw.get("planned_date")))
    except ValueError:
        problems.append(f"{where}: planned_date must be YYYY-MM-DD, not {raw.get('planned_date')!r}")
        day = None
    title = raw.get("title")
    if not isinstance(title, str) or not title.strip():
        problems.append(f"{where}: title is required")
    sport = raw.get("sport", "running")
    if sport not in SPORTS:
        problems.append(f"{where}: sport must be one of {', '.join(SPORTS)}, not {sport!r}")
    session_type = raw.get("session_type")
    if session_type is not None and session_type not in SESSION_TYPES:
        problems.append(f"{where}: session_type must be one of {', '.join(SESSION_TYPES)}, not {session_type!r}")
    description = raw.get("description")
    if description is not None and not isinstance(description, str):
        problems.append(f"{where}: description must be text")

    row = {
        "planned_date": day,
        "sport": sport,
        "title": title.strip() if isinstance(title, str) else None,
        "session_type": session_type,
        "description": description,
        "target_distance_km": _number(raw.get("target_distance_km"), "target_distance_km", problems, where),
        "target_duration_min": _number(raw.get("target_duration_min"), "target_duration_min", problems,
                                       where, integer=True),
        "target_elevation_m": _number(raw.get("target_elevation_m"), "target_elevation_m", problems, where),
        "target_rpe": _number(raw.get("target_rpe"), "target_rpe", problems, where, integer=True, low=1, high=10),
        "structure": raw.get("structure"),
        "shoe_id": raw.get("shoe_id"),
        "route_id": raw.get("route_id"),
    }
    for key in ("shoe_id", "route_id"):
        if row[key] is not None and not (isinstance(row[key], str) and UUID_RE.fullmatch(row[key])):
            problems.append(f"{where}: {key} must be the UUID from the export, or null")

    structure = row["structure"]
    if structure is not None and not isinstance(structure, (dict, list)):
        problems.append(f"{where}: structure must be an object with a 'steps' list")
    elif len(problems) == before and sport in ("running", "cycling") and session_type != "rest":
        # Same builder and rules as push-plan (one target per step, valid pace formats...), so a plan that
        # imports cleanly can also be pushed to the watch.
        try:
            build_garmin_workout({**row, "id": "check"})
        except PlanError as exc:
            problems.append(f"{where} ({row['title']}): {exc}")
    return row if len(problems) == before else None


def parse_plan(text: str) -> list[dict]:
    """JSON text -> list of rows ready for `planned_workouts`. Raises PlanImportError listing every problem."""
    data = _extract_json(text)
    if isinstance(data, dict):
        extra = sorted(set(data) - {"workouts"})
        if "workouts" not in data:
            raise PlanImportError(['top level must be {"workouts": [...]} or a list of workouts'])
        if extra:
            raise PlanImportError([f"unknown top-level field(s) {extra}"])
        data = data["workouts"]
    if not isinstance(data, list) or not data:
        raise PlanImportError(["'workouts' must be a non-empty list"])
    if len(data) > MAX_WORKOUTS:
        raise PlanImportError([f"too many workouts ({len(data)}); the limit is {MAX_WORKOUTS} per import"])
    problems: list[str] = []
    rows = [_validate_workout(w, i, problems) for i, w in enumerate(data)]
    if problems:
        raise PlanImportError(problems)
    return rows  # type: ignore[return-value]


def check_source(source: str) -> str:
    if not SOURCE_RE.fullmatch(source or ""):
        raise PlanImportError([f"--source must be 1-20 characters from a-z, 0-9, '_' and '-', not {source!r}"])
    return source


# ── Export: coach.* views -> Markdown / JSON ────────────────────────────────
# (name, title, SQL with %s for the athlete, then LIMIT). Columns are listed so the export stays small.
SECTIONS: list[tuple[str, str, str, int]] = [
    ("weekly_load", "Weekly load (most recent first)",
     "SELECT week_start, sessions, km, hours, elevation_m, load_approx FROM coach.weekly_load "
     "WHERE user_id = %s ORDER BY week_start DESC LIMIT %s", 8),
    ("acwr_daily", "Acute/chronic load ratio, approximate (rough sweet spot 0.8-1.3)",
     "SELECT day, daily_load, acute_7d, chronic_weekly_avg, acwr FROM coach.acwr_daily "
     "WHERE user_id = %s ORDER BY day DESC LIMIT %s", 28),
    ("wellness_trend", "Wellness with 7- and 60-day averages (empty = no data that day)",
     "SELECT date, hrv_ms, hrv_7d_avg, hrv_60d_avg, rhr_bpm, rhr_7d_avg, rhr_60d_avg, sleep_hours, sleep_score, "
     "body_battery_max, stress_avg, training_readiness FROM coach.wellness_trend "
     "WHERE user_id = %s ORDER BY date DESC LIMIT %s", 14),
    ("recent_activities", "Latest activities",
     "SELECT start_time, sport_family, sport, name, distance_km, minutes, avg_pace_min_km, avg_hr, max_hr, "
     "elevation_gain_m, training_load, rpe, feeling, user_notes FROM coach.recent_activities "
     "WHERE user_id = %s ORDER BY start_time DESC LIMIT %s", 20),
    ("athlete_thresholds", "Thresholds and zones according to the watch (first = current)",
     "SELECT calendar_date, lthr_bpm, lt_pace_min_km, running_ftp_w, cycling_ftp_w, max_hr_bpm, rhr_bpm, "
     "vo2max_running, vo2max_cycling, hr_zones, power_zones FROM coach.athlete_thresholds "
     "WHERE user_id = %s ORDER BY observed_at DESC LIMIT %s", 2),
    ("shoe_mileage", "Shoes (use `shoe_id` in plans)",
     "SELECT shoe_id, brand, model, nickname, total_km, km_left_to_alert, last_used FROM coach.shoe_mileage "
     "WHERE user_id = %s AND NOT retired ORDER BY last_used DESC NULLS LAST LIMIT %s", 10),
    ("routes", "Saved routes (use `id` as `route_id` in plans)",
     "SELECT id, name, distance_km, elevation_gain_m, gain_m_per_km, in_garmin, notes FROM coach.routes "
     "WHERE user_id = %s ORDER BY name LIMIT %s", 30),
    ("plan_vs_actual", "Planned vs. done (latest planned dates first, includes upcoming)",
     "SELECT planned_date, sport, title, session_type, status, target_distance_km, target_duration_min, "
     "actual_distance_km, actual_minutes, actual_avg_hr, distance_pct, duration_pct, match_type "
     "FROM coach.plan_vs_actual WHERE user_id = %s ORDER BY planned_date DESC LIMIT %s", 20),
]

PREAMBLE = (
    "Training data exported from my own database. Dates are ISO (YYYY-MM-DD). An empty cell means there is no "
    "data: do not assume or invent values. ACWR and load are approximations."
)


def _plain(value: Any) -> Any:
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, (dt.datetime, dt.date)):
        return value.isoformat()
    return value


def collect(conn, user_id: str, *, weeks: int | None = None) -> dict[str, list[dict]]:
    """Run every section query. `weeks` overrides how many weeks of weekly_load to include."""
    out: dict[str, list[dict]] = {}
    for name, _title, sql, limit in SECTIONS:
        n = weeks if (name == "weekly_load" and weeks) else limit
        rows = conn.execute(sql, (user_id, n)).fetchall()
        out[name] = [{k: _plain(v) for k, v in dict(r).items()} for r in rows]
    return out


def _cell(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "yes" if value else "no"
    if isinstance(value, float):
        return f"{value:.2f}".rstrip("0").rstrip(".")
    if isinstance(value, (dict, list)):
        value = json.dumps(value, ensure_ascii=False, separators=(",", ":"))
    return str(value).replace("|", "/").replace("\r", " ").replace("\n", " ")


def render_markdown(data: dict[str, list[dict]], generated_on: dt.date | None = None) -> str:
    day = (generated_on or dt.date.today()).isoformat()
    lines = [f"# Training data export ({day})", "", PREAMBLE, ""]
    for name, title, _sql, _limit in SECTIONS:
        rows = data.get(name, [])
        lines += [f"## {name}: {title}", ""]
        if not rows:
            lines += ["(no data)", ""]
        elif name == "athlete_thresholds":
            lines += ["```json", *(json.dumps(r, ensure_ascii=False) for r in rows), "```", ""]
        else:
            cols = list(rows[0])
            lines += ["| " + " | ".join(cols) + " |", "|" + "---|" * len(cols)]
            lines += ["| " + " | ".join(_cell(r.get(c)) for c in cols) + " |" for r in rows]
            lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def render_json(data: dict[str, list[dict]], generated_on: dt.date | None = None) -> str:
    doc = {"generated_on": (generated_on or dt.date.today()).isoformat(), "note": PREAMBLE, "sections": data}
    return json.dumps(doc, ensure_ascii=False, indent=1) + "\n"


# ── Database side ───────────────────────────────────────────────────────────
def export_text(fmt: str = "md", weeks: int | None = None) -> str:
    from . import db

    with db.connect() as conn:
        data = collect(conn, db.resolve_user_id(conn), weeks=weeks)
    return render_json(data) if fmt == "json" else render_markdown(data)


def _missing_refs(conn, user_id: str, rows: list[dict]) -> list[str]:
    problems = []
    for key, table in (("shoe_id", "shoes"), ("route_id", "routes")):
        for i, r in enumerate(rows):
            if r[key] and not conn.execute(f"SELECT 1 FROM {table} WHERE id = %s AND user_id = %s",
                                           (r[key], user_id)).fetchall():
                problems.append(f"workout {i + 1}: {key} {r[key]} does not exist in {table} (copy it from the export)")
    return problems


def import_plan(text: str, *, source: str = "import", dry_run: bool = False) -> dict:
    """Validate and insert the plan. Already imported sessions (same date, sport and title, still
    'planned') are skipped, so rerunning the same file does not duplicate anything."""
    from . import db

    source = check_source(source)
    rows = parse_plan(text)
    today = dt.date.today()
    summary: dict[str, Any] = {"inserted": 0, "skipped": 0, "details": []}
    with db.connect() as conn:
        user_id = db.resolve_user_id(conn)
        problems = _missing_refs(conn, user_id, rows)
        if problems:
            raise PlanImportError(problems)
        for r in rows:
            label = f"{r['planned_date']} {r['title']}"
            if r["planned_date"] < today:
                summary["details"].append(f"warning: {label} is in the past")
            if conn.execute("SELECT 1 FROM planned_workouts WHERE user_id = %s AND planned_date = %s "
                            "AND sport = %s AND title = %s AND status = 'planned'",
                            (user_id, r["planned_date"], r["sport"], r["title"])).fetchall():
                summary["skipped"] += 1
                summary["details"].append(f"skipped (already planned): {label}")
                continue
            if not dry_run:
                conn.execute(
                    "INSERT INTO planned_workouts (user_id, planned_date, sport, title, session_type, "
                    "target_distance_km, target_duration_min, target_elevation_m, target_rpe, description, "
                    "status, created_by, structure, shoe_id, route_id) "
                    "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, 'planned', %s, %s::jsonb, %s, %s)",
                    (user_id, r["planned_date"], r["sport"], r["title"], r["session_type"],
                     r["target_distance_km"], r["target_duration_min"], r["target_elevation_m"], r["target_rpe"],
                     r["description"], source,
                     json.dumps(r["structure"]) if r["structure"] is not None else None,
                     r["shoe_id"], r["route_id"]))
            summary["inserted"] += 1
            reason = unsupported_reason(r)
            summary["details"].append(f"{'would insert' if dry_run else 'inserted'}: {label}"
                                      + (f" (not pushed to the watch: {reason})" if reason else ""))
        if not dry_run:
            conn.commit()
    return summary
