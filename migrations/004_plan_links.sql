-- 004 (v0.2.0): plan <-> activity link, step structure, Garmin IDs and an immutable original plan.
-- Idempotent: safe to run several times.

-- ── New columns in planned_workouts ─────────────────────────────────────────
ALTER TABLE planned_workouts
    ADD COLUMN IF NOT EXISTS activity_id       UUID REFERENCES activities(id) ON DELETE SET NULL,
    ADD COLUMN IF NOT EXISTS structure         JSONB,
    ADD COLUMN IF NOT EXISTS garmin_workout_id TEXT,
    ADD COLUMN IF NOT EXISTS garmin_course_id  TEXT,
    ADD COLUMN IF NOT EXISTS original_plan     JSONB;

-- An activity can only fulfil one plan.
CREATE UNIQUE INDEX IF NOT EXISTS uq_planned_activity
    ON planned_workouts (activity_id) WHERE activity_id IS NOT NULL;

COMMENT ON COLUMN planned_workouts.activity_id IS
    'Activity that fulfilled this plan. Filled by coach.link_planned_activities() (on every sync) or set by hand.';
COMMENT ON COLUMN planned_workouts.structure IS
    'Workout steps (warm-up, intervals, recovery, targets). This is what gets pushed to the watch.';
COMMENT ON COLUMN planned_workouts.garmin_workout_id IS 'ID of the workout uploaded to Garmin Connect (push-plan).';
COMMENT ON COLUMN planned_workouts.garmin_course_id IS 'ID of the associated Garmin route (course), if the session has a GPX.';
COMMENT ON COLUMN planned_workouts.original_plan IS
    'Snapshot of the plan at creation. It does not change when the row is edited: it lets you compare what was proposed with what was done.';

-- ── Immutable original plan ─────────────────────────────────────────────────
CREATE OR REPLACE FUNCTION public.planned_workouts_snapshot() RETURNS trigger
LANGUAGE plpgsql SET search_path = public, pg_temp AS $$
BEGIN
    IF TG_OP = 'INSERT' THEN
        IF NEW.original_plan IS NULL THEN
            NEW.original_plan := jsonb_build_object(
                'planned_date',        NEW.planned_date,
                'sport',               NEW.sport,
                'title',               NEW.title,
                'session_type',        NEW.session_type,
                'target_distance_km',  NEW.target_distance_km,
                'target_duration_min', NEW.target_duration_min,
                'target_elevation_m',  NEW.target_elevation_m,
                'target_rpe',          NEW.target_rpe,
                'description',         NEW.description,
                'structure',           NEW.structure
            );
        END IF;
    ELSE
        -- On UPDATE the original snapshot is not touched (unless it was empty: rows from before 004).
        IF OLD.original_plan IS NOT NULL THEN
            NEW.original_plan := OLD.original_plan;
        END IF;
        NEW.updated_at := NOW();
    END IF;
    RETURN NEW;
END $$;

DROP TRIGGER IF EXISTS trg_planned_snapshot ON planned_workouts;
CREATE TRIGGER trg_planned_snapshot
    BEFORE INSERT OR UPDATE ON planned_workouts
    FOR EACH ROW EXECUTE FUNCTION public.planned_workouts_snapshot();

-- Existing rows: the best approximation of the original is their current state.
UPDATE planned_workouts
   SET original_plan = jsonb_build_object(
           'planned_date', planned_date, 'sport', sport, 'title', title,
           'session_type', session_type, 'target_distance_km', target_distance_km,
           'target_duration_min', target_duration_min, 'target_elevation_m', target_elevation_m,
           'target_rpe', target_rpe, 'description', description, 'structure', structure,
           'backfilled', true)
 WHERE original_plan IS NULL;

-- ── Link plans to activities ────────────────────────────────────────────────
-- For each plan without an activity, dated today or earlier: the longest activity of the same
-- day and sport family that is not already linked to another plan. If the plan was 'planned',
-- it becomes 'done'. Returns how many plans were linked.
CREATE OR REPLACE FUNCTION coach.link_planned_activities() RETURNS INTEGER
LANGUAGE plpgsql SET search_path = public, pg_temp AS $$
DECLARE
    p      RECORD;
    act_id UUID;
    n      INTEGER := 0;
BEGIN
    FOR p IN
        SELECT id, user_id, planned_date, sport
        FROM planned_workouts
        WHERE activity_id IS NULL
          AND status IN ('planned', 'done', 'modified')
          AND planned_date <= current_date
        ORDER BY planned_date, created_at
    LOOP
        SELECT a.id INTO act_id
        FROM activities a
        WHERE a.user_id = p.user_id
          AND a.start_time::date = p.planned_date
          AND coach.sport_family(a.sport) = p.sport
          AND NOT EXISTS (SELECT 1 FROM planned_workouts q WHERE q.activity_id = a.id)
        ORDER BY a.duration_sec DESC NULLS LAST
        LIMIT 1;

        IF act_id IS NOT NULL THEN
            UPDATE planned_workouts
               SET activity_id = act_id,
                   status = CASE WHEN status = 'planned' THEN 'done' ELSE status END
             WHERE id = p.id;
            n := n + 1;
        END IF;
    END LOOP;
    RETURN n;
END $$;

COMMENT ON FUNCTION coach.link_planned_activities() IS
    'Links plans without an activity to the longest activity of the same day and sport. Called on every sync.';

-- ── Plan vs. actual (replaces the one from 002) ─────────────────────────────
-- Same columns as 002 in the same order, with the new ones at the end. Uses the explicit link
-- and, if there is none, the same-day match.
-- DROP + CREATE: when migrate is rerun, each version recreates the whole view (columns cannot
-- be removed with CREATE OR REPLACE) and grants the permissions again below.
DROP VIEW IF EXISTS coach.plan_vs_actual;
CREATE VIEW coach.plan_vs_actual AS
SELECT p.id,
       p.user_id,
       p.planned_date,
       p.sport,
       p.title,
       p.session_type,
       p.status,
       p.target_distance_km,
       p.target_duration_min,
       p.target_rpe,
       a.distance_km                       AS actual_distance_km,
       round(a.duration_sec / 60.0, 1)     AS actual_minutes,
       a.avg_hr                            AS actual_avg_hr,
       a.rpe                               AS actual_rpe,
       a.id IS NOT NULL                    AS has_activity,
       -- New columns (004):
       a.id                                AS activity_id,
       CASE WHEN p.activity_id IS NOT NULL THEN 'linked'
            WHEN a.id IS NOT NULL THEN 'same_day' END AS match_type,
       p.target_elevation_m,
       a.elevation_gain_m                  AS actual_elevation_m,
       a.avg_pace_min_km                   AS actual_pace_min_km,
       CASE WHEN p.target_distance_km > 0 AND a.distance_km IS NOT NULL
            THEN round((100 * a.distance_km / p.target_distance_km)::numeric) END AS distance_pct,
       CASE WHEN p.target_duration_min > 0 AND a.duration_sec IS NOT NULL
            THEN round((100 * a.duration_sec / 60.0 / p.target_duration_min)::numeric) END AS duration_pct,
       p.structure,
       p.original_plan,
       p.garmin_workout_id,
       p.garmin_course_id
FROM public.planned_workouts p
LEFT JOIN LATERAL (
    SELECT x.* FROM public.activities x
    WHERE (p.activity_id IS NOT NULL AND x.id = p.activity_id)
       OR (p.activity_id IS NULL
           AND x.user_id = p.user_id
           AND x.start_time::date = p.planned_date
           AND coach.sport_family(x.sport) = p.sport)
    ORDER BY x.duration_sec DESC
    LIMIT 1
) a ON true
ORDER BY p.planned_date DESC;

COMMENT ON VIEW coach.plan_vs_actual IS
    'Each plan with its activity: the linked one (match_type=linked) or, if there is none, the longest of that day and sport (same_day).';

-- ── Permissions for the optional role from 003 ──────────────────────────────
DO $$
BEGIN
    IF EXISTS (SELECT FROM pg_roles WHERE rolname = 'claude_planner') THEN
        GRANT EXECUTE ON FUNCTION coach.link_planned_activities() TO claude_planner;
        GRANT SELECT ON coach.plan_vs_actual TO claude_planner;
    END IF;
END $$;
