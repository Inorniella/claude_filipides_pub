"""Orchestration: Garmin -> Postgres. Idempotent; safe to rerun without duplicating anything."""
import json
import logging
import time
from datetime import date, timedelta

from . import db, garmin

logger = logging.getLogger("filipides.sync")


def _client_for(conn, user_id: str):
    token = db.load_garmin_token(conn, user_id)
    if not token:
        raise RuntimeError("No Garmin session stored. Run `python -m filipides login`.")
    client = garmin.client_from_token(token)
    if client is None:
        raise RuntimeError("The Garmin session is no longer valid. Run `python -m filipides login`.")
    return client


def _persist_refreshed_token(user_id: str, client) -> None:
    """Garmin renews the token during the session: saving the new one avoids full logins."""
    try:
        token = garmin.dump_token(client)
        with db.connect() as conn:
            db.save_garmin_token(conn, user_id, token)
    except Exception as exc:
        logger.warning("Could not save the refreshed token: %s", exc)


def sync_activities(days: int | None = None, with_splits: bool = True, force_splits: bool = False) -> dict:
    """days=None -> incremental from the last stored activity (with a 3-day margin).

    Laps, per-lap power, running dynamics and stamina are downloaded for new activities and
    for those that do not have the detail stored yet (so a normal sync backfills the latest
    ones on its own). force_splits=True downloads them again for every activity in the
    window: use it with `days` to backfill history.

    Database connections are short-lived: they are opened only to save, because Supabase
    closes idle ones while we wait for Garmin.
    """
    started = time.time()
    with db.connect() as conn:
        user_id = db.resolve_user_id(conn)
        client = _client_for(conn, user_id)
        if days is not None:
            from_date = (date.today() - timedelta(days=days)).isoformat()
            mode = "history"
        else:
            last = db.last_activity_date(conn, user_id)
            from_date = (last - timedelta(days=3) if last else date.today() - timedelta(days=365)).isoformat()
            mode = "incremental"

    fetched = new = splits_saved = extras = stamina_found = 0
    status, error = "ok", None
    try:
        activities = garmin.fetch_activities(client, from_date)
        fetched = len(activities)
        for act in activities:
            with db.connect() as conn:
                activity_id, inserted = db.upsert_activity(conn, user_id, act)
            new += inserted
            # Laps and detail only for new ones, those missing them, or all if forced:
            # avoids hundreds of calls on every run.
            if not with_splits:
                continue
            if not (inserted or force_splits):
                with db.connect() as conn:
                    if not db.activity_needs_extras(conn, activity_id):
                        continue
            data = garmin.fetch_activity_extras(client, act["source_id"])  # no connection open
            with db.connect() as conn:
                splits_saved += db.replace_splits(conn, user_id, activity_id, data["splits"])
                db.save_activity_extras(conn, activity_id, data["stamina"], data["detail"],
                                        data["splits_raw"], data["impact_load"])
            extras += 1
            stamina_found += any(v is not None for v in data["stamina"].values())
    except Exception as exc:
        status, error = "error", str(exc)[:500]
        raise
    finally:
        _persist_refreshed_token(user_id, client)
        with db.connect() as conn:
            db.log_sync(conn, user_id, mode, from_date, fetched, new, splits_saved,
                        round(time.time() - started, 1), status, error)
    merged = absorb_manual_sessions()
    linked = link_plans()
    return {"mode": mode, "from": from_date, "fetched": fetched, "new": new, "splits": splits_saved,
            "detail_downloaded": extras, "with_stamina": stamina_found, "manual_merged": merged,
            "plans_linked": linked}


def sync_thresholds() -> dict:
    """Lactate threshold, threshold power, max HR, VO2max and zones according to the watch.

    Stores a row only if something changed since the last one (the history says when the
    watch recalculated). A failure here does not take down the sync.
    """
    with db.connect() as conn:
        user_id = db.resolve_user_id(conn)
        client = _client_for(conn, user_id)
    try:
        values, raw = garmin.fetch_thresholds(client)
        scalars = {k: v for k, v in values.items() if k not in ("hr_zones", "power_zones", "calendar_date")}
        if all(v is None for v in scalars.values()) and not values.get("hr_zones"):
            return {"saved": False, "reason": "Garmin returned no threshold"}
        fingerprint = garmin.threshold_fingerprint(values)
        with db.connect() as conn:
            if db.last_threshold_fingerprint(conn, user_id) == fingerprint:
                return {"saved": False, "reason": "unchanged", "lthr_bpm": values["lthr_bpm"],
                        "running_ftp_w": values["running_ftp_w"]}
            db.insert_thresholds(conn, user_id, values, raw, fingerprint)
        return {"saved": True, "lthr_bpm": values["lthr_bpm"], "lt_pace_min_km": values["lt_pace_min_km"],
                "running_ftp_w": values["running_ftp_w"], "max_hr_bpm": values["max_hr_bpm"]}
    except Exception as exc:
        logger.warning("Could not save the thresholds: %s", str(exc)[:200])
        return {"saved": False, "reason": f"error: {str(exc)[:200]}"}
    finally:
        _persist_refreshed_token(user_id, client)


def absorb_manual_sessions() -> int | None:
    """Merge manually logged sessions with the ones that already arrived from the watch. None if 010 is missing.

    Runs before linking plans, so the plan ends up pointing at the Garmin session. A failure here
    must not take down the sync.
    """
    try:
        with db.connect() as conn:
            return db.absorb_manual_sessions(conn)
    except Exception as exc:
        logger.warning("Could not merge manual sessions (is migration 010 missing?): %s", str(exc)[:200])
        return None


def link_plans() -> int | None:
    """Link plans to already downloaded activities. None if migration 004 is missing.

    A failure here must not take down the sync: the activities are already stored.
    """
    try:
        with db.connect() as conn:
            return db.link_planned_activities(conn)
    except Exception as exc:
        logger.warning("Could not link plans to activities (is migration 004 missing?): %s",
                       str(exc)[:200])
        return None


def sync_wellness(days: int = 7) -> dict:
    """Fetch sleep, HRV, resting HR, body battery, stress and readiness for the last N days."""
    saved = empty = failed = 0
    with db.connect() as conn:
        user_id = db.resolve_user_id(conn)
        client = _client_for(conn, user_id)

    logger.info("Wellness: %d days, 4 requests per day; may take several minutes. "
                "Each day is saved as it finishes; you can interrupt with Ctrl+C.", days)
    try:
        for done, day in enumerate(garmin.daterange(days), start=1):
            if done % 10 == 0:
                logger.info("Wellness: %d/%d days (saved %d, no data %d, failed %d)",
                            done, days, saved, empty, failed)
            values, raw = garmin.fetch_wellness_day(client, day)
            if all(v is None for v in values.values()):
                empty += 1  # day without data (watch not synced or tracking off)
                continue
            try:
                with db.connect() as conn:  # short connection: only while saving
                    db.upsert_wellness(conn, user_id, day, values, json.dumps(raw, ensure_ascii=False))
                saved += 1
            except Exception as exc:  # one problematic day must not take down the rest
                failed += 1
                logger.warning("Could not save wellness for %s: %s", day, str(exc)[:200])
    finally:
        _persist_refreshed_token(user_id, client)
    return {"days_requested": days, "saved": saved, "empty": empty, "failed": failed}


def push_plans(days: int = 7, plan_id: str | None = None, dry_run: bool = False) -> dict:
    """Sync plans with the Garmin Connect calendar.

    - New: uploads `planned` plans from today to today+days that are not in Garmin yet and
      schedules them.
    - Already pushed (v0.5.0): if the content changed, the workout is updated in place; if the
      date changed, it is rescheduled (or removed if the new date falls outside the push
      window); if the plan became `skipped`, it is removed from the calendar. Anything
      unchanged is left alone.
    - With plan_id: only that plan, and if it was already pushed it is updated even if
      unchanged.

    The Garmin ID is stored right after uploading (before scheduling): if something fails
    afterwards, rerunning does not duplicate the workout. dry_run=True needs no Garmin session.
    """
    from . import workouts

    with db.connect() as conn:
        user_id = db.resolve_user_id(conn)
        plans = db.plans_to_push(conn, user_id, days, plan_id)
        if plan_id:
            sent = [p for p in plans if p.get("garmin_workout_id")]
            plans = [p for p in plans if not p.get("garmin_workout_id")]
        else:
            sent = db.plans_to_sync(conn, user_id)
        client = None if dry_run else _client_for(conn, user_id)

    result = {"found": len(plans), "checked": len(sent), "uploaded": 0, "updated": 0, "scheduled": 0,
              "rescheduled": 0, "removed": 0, "unchanged": 0, "routes_uploaded": 0,
              "skipped": 0, "failed": 0, "details": []}
    try:
        for plan in plans:
            _push_new(client, plan, result, dry_run)
        for plan in sent:
            _sync_sent(client, plan, result, dry_run, days, force=bool(plan_id))
    finally:
        if client is not None:
            _persist_refreshed_token(user_id, client)
    return result


def _is_gone(exc: Exception) -> bool:
    """Garmin says the workout no longer exists (e.g. it was deleted by hand in Garmin Connect)."""
    text = str(exc).lower()
    return "404" in text or "not found" in text


def _upload_and_schedule(client, plan: dict, payload: dict, result: dict):
    """Upload the workout and schedule it on the plan's date. Returns the Garmin ID.

    The ID and fingerprint are stored before scheduling; the scheduled date, after. That way a
    half-finished failure is distinguishable from an unpushed plan and recovers on the next pass.
    """
    from . import workouts

    fingerprint = workouts.plan_fingerprint(plan, payload)
    created = client.upload_workout(payload)
    workout_id = (created or {}).get("workoutId")
    if not workout_id:
        raise RuntimeError(f"Garmin did not return a workoutId: {str(created)[:200]}")
    with db.connect() as conn:
        db.set_garmin_workout_id(conn, plan["id"], workout_id)
        db.set_garmin_sync_state(conn, plan["id"], None, None, fingerprint)
    result["uploaded"] += 1
    scheduled = client.schedule_workout(workout_id, plan["planned_date"].isoformat())
    result["scheduled"] += 1
    with db.connect() as conn:
        db.set_garmin_sync_state(conn, plan["id"], (scheduled or {}).get("workoutScheduleId"),
                                 plan["planned_date"], fingerprint)
    return workout_id


def _push_new(client, plan: dict, result: dict, dry_run: bool) -> None:
    from . import workouts

    label = f"{plan['planned_date']} {plan['title']}"
    reason = workouts.unsupported_reason(plan)
    if reason:
        result["skipped"] += 1
        result["details"].append(f"skipped   {label}: {reason}")
        return
    try:
        payload = workouts.build_garmin_workout(_with_route(plan))
    except workouts.PlanError as exc:
        result["failed"] += 1
        result["details"].append(f"invalid   {label}: {exc}")
        return

    if dry_run:
        line = f"would push {plan['planned_date']} " + workouts.summarize(payload)
        if plan.get("route_id"):
            state = "already in Garmin" if plan.get("route_garmin_course_id") else "will upload"
            line += f"\n  route: {plan['route_name']} ({state})"
        result["details"].append(line)
        return

    try:
        route_note = _push_route(client, plan, result) if plan.get("route_id") else ""
        workout_id = _upload_and_schedule(client, plan, payload, result)
        result["details"].append(f"pushed    {label} (Garmin {workout_id}){route_note}")
    except Exception as exc:  # one problematic plan does not take down the rest
        result["failed"] += 1
        result["details"].append(f"error     {label}: {str(exc)[:200]}")
        logger.warning("Could not push %s: %s", label, exc)


def _sync_sent(client, plan: dict, result: dict, dry_run: bool, days: int, force: bool) -> None:
    """A plan that is already in Garmin: did anything change since the last push?"""
    from . import workouts

    label = f"{plan['planned_date']} {plan['title']}"
    today = date.today()
    new_date = plan["planned_date"]
    sched_date = plan.get("garmin_scheduled_date")
    sched_id = plan.get("garmin_schedule_id")

    # 1. Remove: skipped plan, or one that can no longer be pushed (sport changed, became rest...)
    why = "plan marked as skipped" if plan.get("status") == "skipped" else workouts.unsupported_reason(plan)
    if not why and sched_date is not None and sched_date != new_date and not force \
            and not today <= new_date <= today + timedelta(days=days):
        why = f"new date {new_date} is outside the push window; it will be pushed when it gets closer"
    if why:
        if dry_run:
            result["details"].append(f"would remove {label}: {why}")
        else:
            _remove(client, plan, result, label, why)
        return

    try:
        payload = workouts.build_garmin_workout(_with_route(plan))
    except workouts.PlanError as exc:
        result["failed"] += 1
        result["details"].append(f"invalid   {label}: {exc}")
        return

    fingerprint = workouts.plan_fingerprint(plan, payload)
    moved = sched_date is not None and sched_date != new_date
    # Uploaded by this version but not scheduled (failed midway): there is a fingerprint and no date.
    pending = sched_date is None and plan.get("garmin_synced_hash") is not None
    changed = fingerprint != plan.get("garmin_synced_hash")  # no fingerprint (v0.3/0.4): adopt it
    if not (force or moved or pending or changed):
        result["unchanged"] += 1
        return

    if dry_run:
        what = (f"would reschedule {sched_date} -> {new_date}" if moved
                else "would schedule (was left unscheduled)" if pending else "would update")
        result["details"].append(f"{what}  {label} (Garmin {plan['garmin_workout_id']})")
        return

    workout_id = plan["garmin_workout_id"]
    try:
        route_note = _push_route(client, plan, result) if plan.get("route_id") else ""
        if moved and not sched_id:
            # Without the calendar entry it cannot be moved: delete the workout and upload it again.
            _delete_quietly(client, workout_id)
            with db.connect() as conn:
                db.clear_garmin_sync_state(conn, plan["id"])
            new_id = _upload_and_schedule(client, plan, payload, result)
            result["rescheduled"] += 1
            result["details"].append(f"rescheduled {label} (Garmin {new_id}, was {sched_date}){route_note}")
            return
        try:
            client.update_workout(workout_id, payload)
        except Exception as exc:
            if not _is_gone(exc):
                raise
            # It was deleted in Garmin: create and schedule it again.
            with db.connect() as conn:
                db.clear_garmin_sync_state(conn, plan["id"])
            new_id = _upload_and_schedule(client, plan, payload, result)
            result["details"].append(f"recreated  {label} (Garmin {new_id}; the previous one no longer existed){route_note}")
            return
        result["updated"] += 1
        if moved:
            sched_id = _move_schedule(client, workout_id, sched_id, new_date)
            result["rescheduled"] += 1
        elif pending:
            scheduled = client.schedule_workout(workout_id, new_date.isoformat())
            result["scheduled"] += 1
            sched_id = (scheduled or {}).get("workoutScheduleId")
        with db.connect() as conn:
            db.set_garmin_sync_state(conn, plan["id"], sched_id, new_date, fingerprint)
        verb = "rescheduled" if moved else "scheduled" if pending else "updated"
        extra = f", was {sched_date}" if moved else ""
        result["details"].append(f"{verb} {label} (Garmin {workout_id}{extra}){route_note}")
    except Exception as exc:
        result["failed"] += 1
        result["details"].append(f"error     {label}: {str(exc)[:200]}")
        logger.warning("Could not sync %s: %s", label, exc)


def _move_schedule(client, workout_id, schedule_id, new_date):
    """Move the calendar entry to another date. Returns the entry ID."""
    try:
        client.reschedule_workout(schedule_id, new_date.isoformat())
        return schedule_id
    except Exception as exc:
        logger.warning("reschedule_workout failed (%s); removing and scheduling again", exc)
        try:
            client.unschedule_workout(schedule_id)
        except Exception as inner:
            logger.warning("unschedule_workout failed: %s", inner)
        created = client.schedule_workout(workout_id, new_date.isoformat())
        return (created or {}).get("workoutScheduleId")


def _delete_quietly(client, workout_id) -> None:
    try:
        client.delete_workout(workout_id)
    except Exception as exc:
        if not _is_gone(exc):
            raise


def _remove(client, plan: dict, result: dict, label: str, why: str) -> None:
    """Remove the workout from the Garmin calendar and library, and clear the plan's state."""
    try:
        if plan.get("garmin_schedule_id"):
            try:
                client.unschedule_workout(plan["garmin_schedule_id"])
            except Exception as exc:
                logger.warning("unschedule_workout failed (the workout is deleted anyway): %s", exc)
        _delete_quietly(client, plan["garmin_workout_id"])
        with db.connect() as conn:
            db.clear_garmin_sync_state(conn, plan["id"])
        result["removed"] += 1
        result["details"].append(f"removed    {label}: {why}")
    except Exception as exc:
        result["failed"] += 1
        result["details"].append(f"error     {label}: could not remove: {str(exc)[:200]}")
        logger.warning("Could not remove %s: %s", label, exc)


def _with_route(plan: dict) -> dict:
    """Complete the plan with its route: name it in the description and, if the plan has no
    steps or targets, use the route's distance as the target."""
    if not plan.get("route_id"):
        return plan
    plan = dict(plan)
    note = f"Route: {plan['route_name']}"
    plan["description"] = f"{plan.get('description') or ''}\n{note}".strip()
    if (not plan.get("structure") and not plan.get("target_duration_min")
            and not plan.get("target_distance_km") and plan.get("route_distance_km")):
        plan["target_distance_km"] = round(plan["route_distance_km"], 2)
    return plan


def _push_route(client, plan: dict, result: dict) -> str:
    """Make sure the plan's route is in Garmin and store its ID on the plan."""
    from . import routes

    course_id, uploaded = routes.ensure_course(client, plan["route_id"], plan["route_name"],
                                               course_id=plan.get("route_garmin_course_id"))
    result["routes_uploaded"] += uploaded
    if plan.get("garmin_course_id") != course_id:
        with db.connect() as conn:
            db.set_plan_course_id(conn, plan["id"], course_id)
    return f", route {plan['route_name']} (course {course_id})"
