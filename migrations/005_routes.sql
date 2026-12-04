-- 005 (v0.4.0): library of reusable GPX routes and their link to plans.
-- Idempotent: safe to run several times.

CREATE TABLE IF NOT EXISTS routes (
    id                UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id           UUID NOT NULL DEFAULT coach.athlete_id() REFERENCES users(id) ON DELETE CASCADE,
    name              TEXT NOT NULL,
    source            VARCHAR(20) NOT NULL DEFAULT 'gpx_file'
                          CHECK (source IN ('gpx_file', 'garmin', 'strava', 'other')),
    gpx               TEXT NOT NULL,
    distance_km       DOUBLE PRECISION,
    elevation_gain_m  DOUBLE PRECISION,
    elevation_loss_m  DOUBLE PRECISION,
    points            INTEGER,
    start_lat         DOUBLE PRECISION,
    start_lon         DOUBLE PRECISION,
    garmin_course_id  TEXT,
    notes             TEXT,
    created_at        TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at        TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE UNIQUE INDEX IF NOT EXISTS uq_routes_garmin_course
    ON routes (user_id, garmin_course_id) WHERE garmin_course_id IS NOT NULL;

COMMENT ON TABLE routes IS 'Reusable GPX routes. Each is uploaded to Garmin as a course only once (garmin_course_id).';
COMMENT ON COLUMN routes.gpx IS 'Full GPX content. To choose routes use coach.routes, which does not include it.';
COMMENT ON COLUMN routes.garmin_course_id IS 'Course ID in Garmin Connect; NULL if it has not been uploaded yet.';

ALTER TABLE routes ENABLE ROW LEVEL SECURITY;

ALTER TABLE planned_workouts
    ADD COLUMN IF NOT EXISTS route_id UUID REFERENCES routes(id) ON DELETE SET NULL;
COMMENT ON COLUMN planned_workouts.route_id IS
    'Route to follow in the session. push-plan uploads it to Garmin if needed and copies its ID into garmin_course_id.';

-- ── View to choose routes (without the GPX) ─────────────────────────────────
CREATE OR REPLACE VIEW coach.routes AS
SELECT id, user_id, name, source,
       round(distance_km::numeric, 1)      AS distance_km,
       round(elevation_gain_m::numeric)    AS elevation_gain_m,
       round(elevation_loss_m::numeric)    AS elevation_loss_m,
       CASE WHEN distance_km > 0 THEN round((elevation_gain_m / distance_km)::numeric) END AS gain_m_per_km,
       start_lat, start_lon,
       garmin_course_id IS NOT NULL        AS in_garmin,
       notes, created_at
FROM public.routes
ORDER BY name;

COMMENT ON VIEW coach.routes IS 'Routes available to assign to plans (planned_workouts.route_id), without the GPX.';

-- ── Plan vs. actual: adds the route at the end ──────────────────────────────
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
       p.garmin_course_id,
       -- New columns (005):
       p.route_id,
       r.name                              AS route_name,
       round(r.distance_km::numeric, 1)    AS route_distance_km,
       round(r.elevation_gain_m::numeric)  AS route_elevation_m
FROM public.planned_workouts p
LEFT JOIN public.routes r ON r.id = p.route_id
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

-- ── Permissions for the optional role from 003 ──────────────────────────────
DO $$
BEGIN
    IF EXISTS (SELECT FROM pg_roles WHERE rolname = 'claude_planner') THEN
        GRANT SELECT ON coach.routes, coach.plan_vs_actual TO claude_planner;
        GRANT SELECT ON public.routes TO claude_planner;
        DROP POLICY IF EXISTS claude_planner_read ON public.routes;
        CREATE POLICY claude_planner_read ON public.routes FOR SELECT TO claude_planner USING (true);
    END IF;
END $$;
