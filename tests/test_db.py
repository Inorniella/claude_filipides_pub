"""Require a Postgres database with the migrations applied. Skipped without TEST_DATABASE_URL."""
import datetime as dt
import os

import pytest

pytestmark = pytest.mark.skipif(not os.environ.get("TEST_DATABASE_URL"), reason="TEST_DATABASE_URL not set")


@pytest.fixture()
def conn(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", os.environ["TEST_DATABASE_URL"])
    from cryptography.fernet import Fernet
    monkeypatch.setenv("ENCRYPTION_KEY", Fernet.generate_key().decode())
    from filipides import db
    with db.connect() as c:
        c.execute("TRUNCATE sync_log, user_sessions, splits, activities, wellness_log, planned_workouts, "
                  "routes, athlete_thresholds, shoes, users RESTART IDENTITY CASCADE")
        c.execute("INSERT INTO users DEFAULT VALUES")  # the single athlete
        c.commit()
        yield c
        c.rollback()


def _act(i="1", dist=10.0):
    from filipides.garmin import normalize_activity
    return normalize_activity({"activityId": i, "startTimeLocal": "2026-10-04 09:00:00",
                               "activityType": {"typeKey": "running"}, "distance": dist * 1000, "duration": 3000})


def test_activity_upsert_is_idempotent(conn):
    from filipides import db
    uid = db.resolve_user_id(conn)
    a1, new1 = db.upsert_activity(conn, uid, _act())
    a2, new2 = db.upsert_activity(conn, uid, _act(dist=12.0))
    assert a1 == a2 and new1 is True and new2 is False
    assert conn.execute("SELECT distance_km FROM activities").fetchone()["distance_km"] == 12.0


def test_splits_replace(conn):
    from filipides import db
    uid = db.resolve_user_id(conn)
    aid, _ = db.upsert_activity(conn, uid, _act())
    splits = [{"km": 1, "distance_m": 1000, "duration_sec": 300, "pace_min_km": 5.0, "avg_hr": 150,
               "max_hr": 160, "avg_cadence": 170, "elevation_gain_m": 5, "elevation_loss_m": 3,
               "temperature": 12, "power_watts": None}]
    assert db.replace_splits(conn, uid, aid, splits) == 1
    assert db.replace_splits(conn, uid, aid, splits * 2) == 2
    assert conn.execute("SELECT count(*) AS n FROM splits").fetchone()["n"] == 2


def test_wellness_partial_update_keeps_old_values(conn):
    from filipides import db
    uid = db.resolve_user_id(conn)
    day = dt.date(2026, 11, 1)
    db.upsert_wellness(conn, uid, day, {"hrv_ms": 60.0, "rhr_bpm": 48}, "{}")
    db.upsert_wellness(conn, uid, day, {"sleep_hours": 7.0}, "{}")  # Garmin only returned sleep
    row = conn.execute("SELECT hrv_ms, rhr_bpm, sleep_hours FROM wellness_log").fetchone()
    assert row == {"hrv_ms": 60.0, "rhr_bpm": 48, "sleep_hours": 7.0}


def test_token_roundtrip_is_encrypted(conn):
    from filipides import db
    uid = db.resolve_user_id(conn)
    db.save_garmin_token(conn, uid, "secret-token")
    stored = conn.execute("SELECT token_enc FROM user_sessions").fetchone()["token_enc"]
    assert "secret-token" not in stored
    assert db.load_garmin_token(conn, uid) == "secret-token"
    db.save_garmin_token(conn, uid, "other")  # upsert
    assert db.load_garmin_token(conn, uid) == "other"


def test_planned_workout_default_user(conn):
    conn.execute("INSERT INTO planned_workouts (planned_date, title) VALUES (current_date, 'x')")
    assert conn.execute("SELECT user_id IS NOT NULL AS ok FROM planned_workouts").fetchone()["ok"]


# ── Migration 004: plan <-> activity link and original plan ──────────────────
def _act_on(i, day, minutes, sport="running"):
    from filipides.garmin import normalize_activity
    return normalize_activity({"activityId": i, "startTimeLocal": f"{day} 09:00:00",
                               "activityType": {"typeKey": sport}, "distance": 10000,
                               "duration": minutes * 60})


def test_link_planned_activities(conn):
    from filipides import db
    uid = db.resolve_user_id(conn)
    long_id, _ = db.upsert_activity(conn, uid, _act_on("a", "2026-11-02", 90))
    short_id, _ = db.upsert_activity(conn, uid, _act_on("b", "2026-11-02", 30))
    db.upsert_activity(conn, uid, _act_on("c", "2026-11-02", 60, sport="cycling"))
    conn.execute("INSERT INTO planned_workouts (planned_date, title, target_duration_min) "
                 "VALUES ('2026-11-02', 'long', 90), ('2026-11-02', 'easy', 30), "
                 "('2026-11-03', 'no activity', 40)")
    assert db.link_planned_activities(conn) == 2
    rows = {r["title"]: r for r in conn.execute(
        "SELECT title, activity_id::text AS aid, status FROM planned_workouts").fetchall()}
    # Two running sessions on the same day: each plan gets a different activity.
    assert {rows["long"]["aid"], rows["easy"]["aid"]} == {long_id, short_id}
    assert rows["long"]["status"] == "done"
    assert rows["no activity"]["aid"] is None and rows["no activity"]["status"] == "planned"
    assert db.link_planned_activities(conn) == 0  # idempotent


def test_plan_vs_actual_prefers_linked(conn):
    from filipides import db
    uid = db.resolve_user_id(conn)
    db.upsert_activity(conn, uid, _act_on("a", "2026-11-02", 90))
    short_id, _ = db.upsert_activity(conn, uid, _act_on("b", "2026-11-02", 30))
    conn.execute("INSERT INTO planned_workouts (planned_date, title, target_duration_min, activity_id) "
                 "VALUES ('2026-11-02', 'easy', 30, %s)", (short_id,))
    row = conn.execute("SELECT activity_id::text AS aid, match_type, actual_minutes, duration_pct "
                       "FROM coach.plan_vs_actual").fetchone()
    assert row["aid"] == short_id and row["match_type"] == "linked"
    assert float(row["actual_minutes"]) == 30.0 and int(row["duration_pct"]) == 100


def test_original_plan_is_immutable(conn):
    conn.execute("INSERT INTO planned_workouts (planned_date, title, target_distance_km, structure) "
                 "VALUES ('2026-11-05', 'intervals', 10, '{\"steps\": [\"6x1000\"]}')")
    conn.execute("UPDATE planned_workouts SET title = 'easy run', target_distance_km = 8, status = 'modified'")
    row = conn.execute("SELECT title, original_plan FROM planned_workouts").fetchone()
    assert row["title"] == "easy run"
    assert row["original_plan"]["title"] == "intervals"
    assert row["original_plan"]["target_distance_km"] == 10
    assert row["original_plan"]["structure"] == {"steps": ["6x1000"]}


# ── v0.3.0: push-plan with a fake Garmin client ──────────────────────────────
class FakeGarmin:
    def __init__(self):
        self.uploaded, self.scheduled, self.updated = [], [], []
        self.imported, self.created = [], []
        self.rescheduled, self.unscheduled, self.deleted = [], [], []
        self.update_error = None  # exception to raise in update_workout (e.g. "404")

    def upload_workout(self, payload):
        self.uploaded.append(payload)
        return {"workoutId": 1000 + len(self.uploaded)}

    def schedule_workout(self, workout_id, date_str):
        self.scheduled.append((workout_id, date_str))
        return {"workoutScheduleId": 500 + len(self.scheduled)}

    def update_workout(self, workout_id, payload):
        if self.update_error:
            raise self.update_error
        self.updated.append((workout_id, payload))
        return {}

    def reschedule_workout(self, schedule_id, date_str):
        self.rescheduled.append((schedule_id, date_str))
        return {}

    def unschedule_workout(self, schedule_id):
        self.unscheduled.append(schedule_id)

    def delete_workout(self, workout_id):
        self.deleted.append(workout_id)

    # Routes: import returns the converted route NOT saved (no courseId); create saves it.
    def import_course(self, path):
        self.imported.append(open(path, encoding="utf-8").read())
        return {"courseName": "imported", "geoPoints": []}

    def create_course(self, course):
        self.created.append(course)
        return {"courseId": 5000 + len(self.created)}

    def get_courses(self):
        return [{"courseId": 5001, "courseName": "already known"}, {"courseId": 7000, "courseName": "New Hill"}]

    def download_course(self, course_id, fmt="gpx"):
        from tests.test_gpx import make_gpx
        return make_gpx([(46.00, 7.00, 10), (46.01, 7.00, 60)], name="x").encode()


def test_push_plans(conn, monkeypatch):
    from filipides import db, sync
    conn.execute("""INSERT INTO planned_workouts (planned_date, title, sport, session_type, target_duration_min, status)
                    VALUES (current_date + 1, 'easy run', 'running', 'easy', 45, 'planned'),
                           (current_date + 2, 'swim', 'swimming', 'other', 40, 'planned'),
                           (current_date + 3, 'rest day', 'running', 'rest', NULL, 'planned'),
                           (current_date + 20, 'far away', 'running', 'easy', 45, 'planned'),
                           (current_date - 1, 'past', 'running', 'easy', 45, 'planned')""")
    conn.commit()
    fake = FakeGarmin()
    monkeypatch.setattr(sync, "_client_for", lambda *_: fake)
    monkeypatch.setattr(sync, "_persist_refreshed_token", lambda *_: None)

    dry = sync.push_plans(dry_run=True)
    assert dry["found"] == 3 and dry["skipped"] == 2 and not fake.uploaded

    res = sync.push_plans()
    assert (res["uploaded"], res["scheduled"], res["skipped"], res["failed"]) == (1, 1, 2, 0)
    row = conn.execute("SELECT id::text AS id, garmin_workout_id, planned_date FROM planned_workouts "
                       "WHERE title = 'easy run'").fetchone()
    assert row["garmin_workout_id"] == "1001"
    assert fake.scheduled == [(1001, row["planned_date"].isoformat())]

    again = sync.push_plans()  # the uploaded one no longer appears; the non-pushable ones are still skipped
    assert (again["found"], again["uploaded"], len(fake.uploaded)) == (2, 0, 1)
    upd = sync.push_plans(plan_id=row["id"])  # resend a specific one -> updates in Garmin
    assert upd["updated"] == 1 and fake.updated[0][0] == "1001" and len(fake.uploaded) == 1


# ── v0.4.0: GPX routes ──────────────────────────────────────────────────────
def test_route_add_export_and_push_plan(conn, monkeypatch, tmp_path):
    from filipides import db, routes, sync
    from tests.test_gpx import make_gpx
    gpx_file = tmp_path / "hill.gpx"
    gpx_file.write_text(make_gpx([(46.00, 7.00, 10), (46.02, 7.00, 210)]), encoding="utf-8")
    added = routes.add_route_file(str(gpx_file), notes="climb")
    assert added["name"] == "hill" and added["distance_km"] == pytest.approx(2.22, abs=0.02)

    out = tmp_path / "copy.gpx"
    routes.export_route(added["id"], str(out))
    assert out.read_text(encoding="utf-8") == gpx_file.read_text(encoding="utf-8")

    conn.execute("INSERT INTO planned_workouts (planned_date, title, sport, route_id) "
                 "VALUES (current_date + 1, 'hill climb', 'running', %s)", (added["id"],))
    conn.commit()
    fake = FakeGarmin()
    monkeypatch.setattr(sync, "_client_for", lambda *_: fake)
    monkeypatch.setattr(sync, "_persist_refreshed_token", lambda *_: None)

    dry = sync.push_plans(dry_run=True)
    assert "route: hill (will upload)" in dry["details"][0] and "2220 m" in dry["details"][0]

    res = sync.push_plans()
    assert (res["uploaded"], res["routes_uploaded"], res["failed"]) == (1, 1, 0), res
    assert fake.created and fake.uploaded[0]["description"].startswith("Route: hill")
    plan = conn.execute("SELECT id::text AS id, garmin_course_id FROM planned_workouts").fetchone()
    route = conn.execute("SELECT garmin_course_id FROM routes").fetchone()
    assert plan["garmin_course_id"] == route["garmin_course_id"] == "5001"

    # Resending the plan does not upload the route again
    again = sync.push_plans(plan_id=plan["id"])
    assert again["updated"] == 1 and again["routes_uploaded"] == 0 and len(fake.created) == 1


def test_import_garmin_courses(conn, monkeypatch):
    from filipides import db, routes, sync
    from tests.test_gpx import make_gpx
    uid = db.resolve_user_id(conn)
    db.insert_route(conn, uid, routes.route_from_gpx(make_gpx([(46.0, 7.0, 0), (46.01, 7.0, 0)]),
                                                    garmin_course_id="5001"))
    conn.commit()
    monkeypatch.setattr(sync, "_client_for", lambda *_: FakeGarmin())
    monkeypatch.setattr(sync, "_persist_refreshed_token", lambda *_: None)
    res = routes.import_garmin_courses()
    assert (res["found"], res["imported"], res["already"], res["failed"]) == (2, 1, 1, 0)
    row = conn.execute("SELECT name, source, garmin_course_id, elevation_gain_m FROM routes "
                       "WHERE garmin_course_id = '7000'").fetchone()
    assert row["name"] == "New Hill" and row["source"] == "garmin" and row["elevation_gain_m"] == 50
    assert routes.import_garmin_courses()["imported"] == 0  # idempotent


# ── v0.5.0: changes to an already pushed plan propagate on their own ─────────
def _setup_push(conn, monkeypatch, days_ahead=1, title="intervals", structure=None):
    """A running plan `days_ahead` days out, with a fake Garmin, already pushed once."""
    from filipides import sync
    import json
    conn.execute("""INSERT INTO planned_workouts (planned_date, title, sport, session_type, target_duration_min,
                                                  structure, status)
                    VALUES (current_date + %s::int, %s, 'running', 'intervals', 45, %s::jsonb, 'planned')""",
                 (days_ahead, title, json.dumps(structure) if structure else None))
    conn.commit()
    fake = FakeGarmin()
    monkeypatch.setattr(sync, "_client_for", lambda *_: fake)
    monkeypatch.setattr(sync, "_persist_refreshed_token", lambda *_: None)
    first = sync.push_plans()
    assert (first["uploaded"], first["scheduled"], first["failed"]) == (1, 1, 0), first
    return fake


def _plan_row(conn):
    conn.rollback()  # see what other connections have committed
    return conn.execute("SELECT id::text AS id, planned_date, status, garmin_workout_id, garmin_schedule_id, "
                        "garmin_scheduled_date, garmin_synced_hash FROM planned_workouts").fetchone()


def test_push_records_sync_state(conn, monkeypatch):
    _setup_push(conn, monkeypatch)
    row = _plan_row(conn)
    assert row["garmin_workout_id"] == "1001" and row["garmin_schedule_id"] == "501"
    assert row["garmin_scheduled_date"] == row["planned_date"]
    assert row["garmin_synced_hash"] and len(row["garmin_synced_hash"]) == 16


def test_unchanged_plan_is_not_touched(conn, monkeypatch):
    from filipides import sync
    fake = _setup_push(conn, monkeypatch)
    res = sync.push_plans()
    assert (res["unchanged"], res["updated"], res["rescheduled"], res["failed"]) == (1, 0, 0, 0), res
    assert not fake.updated and not fake.rescheduled and len(fake.uploaded) == 1


def test_changed_content_updates_in_place(conn, monkeypatch):
    from filipides import sync
    fake = _setup_push(conn, monkeypatch)
    before = _plan_row(conn)["garmin_synced_hash"]
    conn.execute("UPDATE planned_workouts SET title = 'short intervals', target_duration_min = 30")
    conn.commit()
    res = sync.push_plans()
    assert (res["updated"], res["rescheduled"], res["uploaded"], res["failed"]) == (1, 0, 0, 0), res
    assert fake.updated[0][0] == "1001" and fake.updated[0][1]["workoutName"] == "short intervals"
    assert not fake.rescheduled and len(fake.uploaded) == 1
    assert _plan_row(conn)["garmin_synced_hash"] != before
    assert sync.push_plans()["unchanged"] == 1  # and it is no longer updated again


def test_moved_plan_is_rescheduled(conn, monkeypatch):
    from filipides import sync
    fake = _setup_push(conn, monkeypatch, days_ahead=1)
    conn.execute("UPDATE planned_workouts SET planned_date = current_date + 3")
    conn.commit()
    res = sync.push_plans()
    assert (res["rescheduled"], res["uploaded"], res["failed"]) == (1, 0, 0), res
    row = _plan_row(conn)
    assert fake.rescheduled == [("501", row["planned_date"].isoformat())]
    assert row["garmin_scheduled_date"] == row["planned_date"] and row["garmin_workout_id"] == "1001"
    assert sync.push_plans()["unchanged"] == 1


def test_moved_plan_without_schedule_id_is_replaced(conn, monkeypatch):
    from filipides import sync
    fake = _setup_push(conn, monkeypatch, days_ahead=1)
    conn.execute("UPDATE planned_workouts SET garmin_schedule_id = NULL, planned_date = current_date + 3")
    conn.commit()
    res = sync.push_plans()
    assert (res["rescheduled"], res["uploaded"], res["failed"]) == (1, 1, 0), res
    row = _plan_row(conn)
    assert fake.deleted == ["1001"] and row["garmin_workout_id"] == "1002"
    assert fake.scheduled[-1] == (1002, row["planned_date"].isoformat())


def test_plan_moved_out_of_window_is_removed_then_resent(conn, monkeypatch):
    from filipides import sync
    fake = _setup_push(conn, monkeypatch, days_ahead=1)
    conn.execute("UPDATE planned_workouts SET planned_date = current_date + 30")
    conn.commit()
    res = sync.push_plans()
    assert (res["removed"], res["failed"]) == (1, 0), res
    assert fake.unscheduled == ["501"] and fake.deleted == ["1001"]
    row = _plan_row(conn)
    assert row["garmin_workout_id"] is None and row["garmin_synced_hash"] is None
    # when the new date gets closer it comes back in as a new plan
    conn.execute("UPDATE planned_workouts SET planned_date = current_date + 2")
    conn.commit()
    again = sync.push_plans()
    assert (again["uploaded"], again["scheduled"]) == (1, 1) and _plan_row(conn)["garmin_workout_id"] == "1002"


def test_skipped_plan_is_removed_from_garmin(conn, monkeypatch):
    from filipides import sync
    fake = _setup_push(conn, monkeypatch)
    conn.execute("UPDATE planned_workouts SET status = 'skipped'")
    conn.commit()
    res = sync.push_plans()
    assert (res["removed"], res["failed"]) == (1, 0), res
    assert fake.unscheduled == ["501"] and fake.deleted == ["1001"]
    assert _plan_row(conn)["garmin_workout_id"] is None
    assert sync.push_plans()["removed"] == 0  # nothing left to remove


def test_plan_sent_before_v050_is_adopted_without_rescheduling(conn, monkeypatch):
    """Plans pushed by v0.3/0.4 have no fingerprint or date: the content is updated and recorded."""
    from filipides import sync
    fake = _setup_push(conn, monkeypatch)
    conn.execute("UPDATE planned_workouts SET garmin_schedule_id = NULL, garmin_scheduled_date = NULL, "
                 "garmin_synced_hash = NULL")
    conn.commit()
    res = sync.push_plans()
    assert (res["updated"], res["rescheduled"], res["scheduled"], res["failed"]) == (1, 0, 0, 0), res
    row = _plan_row(conn)
    assert row["garmin_scheduled_date"] == row["planned_date"] and row["garmin_synced_hash"]
    assert sync.push_plans()["unchanged"] == 1


def test_upload_without_scheduling_is_completed_next_run(conn, monkeypatch):
    """If it failed right when scheduling (fingerprint but no date), it is scheduled without uploading again."""
    from filipides import sync
    fake = _setup_push(conn, monkeypatch)
    conn.execute("UPDATE planned_workouts SET garmin_schedule_id = NULL, garmin_scheduled_date = NULL")
    conn.commit()
    res = sync.push_plans()
    assert (res["scheduled"], res["uploaded"], res["failed"]) == (1, 0, 0), res
    assert len(fake.uploaded) == 1 and len(fake.scheduled) == 2
    assert _plan_row(conn)["garmin_scheduled_date"] is not None


def test_workout_deleted_in_garmin_is_recreated(conn, monkeypatch):
    from filipides import sync
    fake = _setup_push(conn, monkeypatch)
    conn.execute("UPDATE planned_workouts SET title = 'another name'")
    conn.commit()
    fake.update_error = RuntimeError("404 Client Error: Not Found")
    res = sync.push_plans()
    assert (res["uploaded"], res["failed"]) == (1, 0), res
    assert any(line.startswith("recreated") for line in res["details"])
    assert _plan_row(conn)["garmin_workout_id"] == "1002"


def test_dry_run_reports_changes_without_touching_garmin(conn, monkeypatch):
    from filipides import sync
    fake = _setup_push(conn, monkeypatch, days_ahead=1)
    conn.execute("UPDATE planned_workouts SET planned_date = current_date + 3, title = 'another'")
    conn.commit()
    res = sync.push_plans(dry_run=True)
    assert any(line.startswith("would reschedule") for line in res["details"]), res["details"]
    assert not fake.updated and not fake.rescheduled and not fake.deleted and len(fake.uploaded) == 1
    conn.execute("UPDATE planned_workouts SET status = 'skipped'")
    conn.commit()
    res = sync.push_plans(dry_run=True)
    assert any(line.startswith("would remove") for line in res["details"]) and not fake.deleted


def test_plan_id_forces_update_even_if_unchanged(conn, monkeypatch):
    from filipides import sync
    fake = _setup_push(conn, monkeypatch)
    res = sync.push_plans(plan_id=_plan_row(conn)["id"])
    assert (res["updated"], res["failed"]) == (1, 0) and fake.updated[0][0] == "1001"


def test_past_plans_are_never_touched(conn, monkeypatch):
    from filipides import sync
    fake = _setup_push(conn, monkeypatch)
    conn.execute("UPDATE planned_workouts SET planned_date = current_date - 2, garmin_scheduled_date = current_date - 2, "
                 "title = 'changed after doing it'")
    conn.commit()
    res = sync.push_plans()
    assert (res["checked"], res["updated"], res["removed"], res["rescheduled"]) == (0, 0, 0, 0), res
    assert not fake.updated and not fake.deleted


# ── Strength and HIIT (migration 010) ────────────────────────────────────────
def _garmin_strength(i="500", minutes=40, day="2026-12-16", hour="19:00:00"):
    from filipides.garmin import normalize_activity
    return normalize_activity({"activityId": i, "startTimeLocal": f"{day} {hour}",
                               "activityType": {"typeKey": "strength_training"},
                               "duration": minutes * 60, "averageHR": 120})


def test_manual_session_is_idempotent_and_counts_time(conn):
    from filipides import db
    db.resolve_user_id(conn)
    when = dt.datetime(2026, 12, 16, 19, 0)
    a = db.log_manual_session(conn, "strength", 40, when, "PAM")
    b = db.log_manual_session(conn, "strength", 45, when, "PAM")  # fixes the duration, no duplicate
    assert a == b
    row = conn.execute("SELECT source, sport, duration_sec, name FROM activities").fetchone()
    assert (row["source"], row["sport"], row["duration_sec"], row["name"]) == ("manual", "strength_training", 2700, "PAM")
    week = conn.execute("SELECT sport_family, minutes, week_total_minutes, manual_sessions "
                        "FROM coach.weekly_training_time").fetchone()
    assert (week["sport_family"], int(week["minutes"]), int(week["week_total_minutes"]), week["manual_sessions"]) \
        == ("strength", 45, 45, 1)


def test_manual_session_rejects_bad_input(conn):
    import pytest
    from filipides import db
    db.resolve_user_id(conn)
    with pytest.raises(Exception):
        db.log_manual_session(conn, "yoga", 40)
    conn.rollback()
    with pytest.raises(Exception):
        db.log_manual_session(conn, "strength", 0)


def test_manual_session_links_to_strength_plan(conn):
    from filipides import db
    uid = db.resolve_user_id(conn)
    conn.execute("INSERT INTO planned_workouts (user_id, planned_date, sport, title, status) "
                 "VALUES (%s, '2026-12-16', 'strength', 'Gym: Body Pump', 'planned')", (uid,))
    db.log_manual_session(conn, "strength", 40, dt.datetime(2026, 12, 16, 19, 0))
    assert db.link_planned_activities(conn) == 1
    plan = conn.execute("SELECT status, activity_id FROM planned_workouts").fetchone()
    assert plan["status"] == "done" and plan["activity_id"] is not None


def test_garmin_session_absorbs_manual_one(conn):
    from filipides import db
    uid = db.resolve_user_id(conn)
    conn.execute("INSERT INTO planned_workouts (user_id, planned_date, sport, title, status) "
                 "VALUES (%s, '2026-12-16', 'strength', 'Gym: Body Pump', 'planned')", (uid,))
    manual = db.log_manual_session(conn, "strength", 40, dt.datetime(2026, 12, 16, 19, 0), rpe=8, notes="hard")
    db.link_planned_activities(conn)  # the plan ends up linked to the manual one
    garmin_id, _ = db.upsert_activity(conn, uid, _garmin_strength(minutes=38))
    assert db.absorb_manual_sessions(conn) == 1
    rows = conn.execute("SELECT id, source, rpe, user_notes FROM activities").fetchall()
    assert len(rows) == 1 and rows[0]["source"] == "garmin" and str(rows[0]["id"]) == garmin_id
    assert rows[0]["rpe"] == 8 and rows[0]["user_notes"] == "hard"  # inherits what was logged by hand
    assert str(conn.execute("SELECT activity_id FROM planned_workouts").fetchone()["activity_id"]) == garmin_id
    assert str(manual) != garmin_id


def test_manual_session_stays_when_garmin_one_is_different(conn):
    from filipides import db
    uid = db.resolve_user_id(conn)
    db.log_manual_session(conn, "strength", 40, dt.datetime(2026, 12, 16, 19, 0))
    db.upsert_activity(conn, uid, _garmin_strength(minutes=10))  # 10 vs 40 min: another session
    db.upsert_activity(conn, uid, _garmin_strength("501", 40, day="2026-12-17"))  # another day
    assert db.absorb_manual_sessions(conn) == 0
    assert conn.execute("SELECT count(*) AS n FROM activities").fetchone()["n"] == 3


def test_import_plan_and_export(conn):
    import json

    from filipides.exchange import PlanImportError, export_text, import_plan

    plan = json.dumps({"workouts": [
        {"planned_date": "2030-01-10", "title": "Easy run", "session_type": "easy",
         "structure": {"steps": [{"type": "run", "duration_min": 40, "target_hr": "140-150"}]}}]})
    assert import_plan(plan, source="chatgpt", dry_run=True)["inserted"] == 1
    assert conn.execute("SELECT count(*) AS n FROM planned_workouts").fetchone()["n"] == 0
    assert import_plan(plan, source="chatgpt")["inserted"] == 1
    assert import_plan(plan, source="chatgpt")["skipped"] == 1  # same file again: nothing duplicated
    row = conn.execute("SELECT created_by, status, structure FROM planned_workouts").fetchone()
    assert row["created_by"] == "chatgpt" and row["status"] == "planned"
    with pytest.raises(PlanImportError, match="does not exist in shoes"):
        import_plan(json.dumps([{"planned_date": "2030-01-11", "title": "X",
                                 "shoe_id": "123e4567-e89b-12d3-a456-426614174000"}]))
    assert "Easy run" in export_text("md") and "Easy run" in export_text("json")
