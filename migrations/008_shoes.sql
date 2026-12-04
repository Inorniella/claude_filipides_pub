-- 008 (v0.7.0): kilometre counter per shoe.
-- Idempotent: safe to run several times. Only adds; does not touch existing data.

CREATE TABLE IF NOT EXISTS shoes (
    id            UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id       UUID        NOT NULL DEFAULT coach.athlete_id(),
    brand         TEXT        NOT NULL,
    model         TEXT        NOT NULL,
    nickname      TEXT,
    initial_km    NUMERIC(7, 1) NOT NULL DEFAULT 0,
    initial_as_of DATE        NOT NULL,
    alert_km      INTEGER,
    retired       BOOLEAN     NOT NULL DEFAULT false,
    notes         TEXT,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now()
);

ALTER TABLE shoes ENABLE ROW LEVEL SECURITY;

COMMENT ON TABLE shoes IS 'Running shoes and their kilometres. The counter adds initial_km plus the activities after initial_as_of.';
COMMENT ON COLUMN shoes.initial_km IS 'Kilometres the shoe already had on initial_as_of (that day included).';
COMMENT ON COLUMN shoes.initial_as_of IS 'Day up to which (inclusive) initial_km counts. Activities of that day are not added again.';
COMMENT ON COLUMN shoes.alert_km IS 'Kilometres from which it is worth checking them. A generic, editable reference, not the manufacturer''s.';

-- Which shoe was used: the activity's (takes precedence) or, if none, the linked plan's.
ALTER TABLE activities       ADD COLUMN IF NOT EXISTS shoe_id UUID REFERENCES shoes(id) ON DELETE SET NULL;
ALTER TABLE planned_workouts ADD COLUMN IF NOT EXISTS shoe_id UUID REFERENCES shoes(id) ON DELETE SET NULL;

COMMENT ON COLUMN activities.shoe_id IS 'Shoe actually used. If NULL, the linked plan''s shoe is used (planned_workouts.shoe_id).';
COMMENT ON COLUMN planned_workouts.shoe_id IS 'Shoe planned for the workout. Once linked to its activity it counts towards the counter, unless the activity names another one.';

CREATE OR REPLACE VIEW coach.shoe_mileage AS
SELECT s.user_id,
       s.id AS shoe_id,
       s.brand,
       s.model,
       s.nickname,
       s.retired,
       s.initial_km,
       s.initial_as_of,
       round((s.initial_km + coalesce(sum(u.distance_km), 0))::numeric, 1)  AS total_km,
       round(coalesce(sum(u.distance_km), 0)::numeric, 1)                   AS km_since_baseline,
       count(u.id)                                                          AS runs_since_baseline,
       max(u.start_time)                                                    AS last_used,
       s.alert_km,
       CASE WHEN s.alert_km IS NULL THEN NULL
            ELSE round((s.alert_km - s.initial_km - coalesce(sum(u.distance_km), 0))::numeric, 1)
       END                                                                  AS km_left_to_alert
FROM public.shoes s
LEFT JOIN (
    SELECT a.id, a.start_time, a.distance_km, coalesce(a.shoe_id, p.shoe_id) AS shoe_id
    FROM public.activities a
    LEFT JOIN public.planned_workouts p ON p.activity_id = a.id
    WHERE coach.sport_family(a.sport) = 'running'
) u ON u.shoe_id = s.id AND u.start_time::date > s.initial_as_of
GROUP BY s.id;

COMMENT ON VIEW coach.shoe_mileage IS 'Accumulated kilometres per shoe: the initial ones plus later runs, using the activity''s shoe or, if none, the linked plan''s.';

-- Runs with no known shoe since the counter started: ask which one it was.
CREATE OR REPLACE VIEW coach.running_without_shoe AS
SELECT a.user_id, a.id AS activity_id, a.start_time, a.name, a.distance_km
FROM public.activities a
LEFT JOIN public.planned_workouts p ON p.activity_id = a.id
WHERE coach.sport_family(a.sport) = 'running'
  AND coalesce(a.shoe_id, p.shoe_id) IS NULL
  AND a.start_time::date >= (SELECT min(initial_as_of) FROM public.shoes WHERE NOT retired)
ORDER BY a.start_time DESC;

COMMENT ON VIEW coach.running_without_shoe IS 'Runs since the start of the counter with no shoe assigned (neither on the activity nor on the plan). Ask which one was used and fill activities.shoe_id.';

DO $$
BEGIN
    IF EXISTS (SELECT FROM pg_roles WHERE rolname = 'claude_planner') THEN
        GRANT SELECT, INSERT, UPDATE ON public.shoes TO claude_planner;
        GRANT SELECT ON coach.shoe_mileage, coach.running_without_shoe TO claude_planner;
        GRANT UPDATE (shoe_id) ON public.activities TO claude_planner;
        DROP POLICY IF EXISTS claude_planner_all ON public.shoes;
        CREATE POLICY claude_planner_all ON public.shoes FOR ALL TO claude_planner USING (true) WITH CHECK (true);
        DROP POLICY IF EXISTS claude_planner_update_shoe ON public.activities;
        CREATE POLICY claude_planner_update_shoe ON public.activities FOR UPDATE TO claude_planner USING (true) WITH CHECK (true);
    END IF;
END $$;
