-- 006 (v0.5.0): state of the last push of each plan to the watch, so changes propagate on their own.
-- Idempotent: safe to run several times.

ALTER TABLE planned_workouts
    ADD COLUMN IF NOT EXISTS garmin_schedule_id    TEXT,
    ADD COLUMN IF NOT EXISTS garmin_scheduled_date DATE,
    ADD COLUMN IF NOT EXISTS garmin_synced_hash    TEXT;

COMMENT ON COLUMN planned_workouts.garmin_schedule_id IS
    'ID of the Garmin calendar entry where the workout was scheduled (push-plan). Do not touch.';
COMMENT ON COLUMN planned_workouts.garmin_scheduled_date IS
    'Date on which it was scheduled in Garmin. If planned_date changes, push-plan reschedules it. Do not touch.';
COMMENT ON COLUMN planned_workouts.garmin_synced_hash IS
    'Fingerprint of the workout and date as they were pushed. If they change, push-plan updates Garmin. Do not touch.';
