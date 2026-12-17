-- 010 (v0.9.0): strength and HIIT sessions (Body Pump...) in the analysis, and manual logging when not recorded with the watch.
-- Idempotent: safe to run several times. Does not touch existing data.

-- ── Sport family: adds 'strength' (aligned with planned_workouts.sport) ──
-- Used by coach.recent_activities, coach.link_planned_activities and coach.plan_vs_actual: with this
-- a 'strength' plan (e.g. "Gym: Body Pump") links to its same-day strength session.
CREATE OR REPLACE FUNCTION coach.sport_family(sport TEXT) RETURNS TEXT
LANGUAGE sql IMMUTABLE AS $$
    SELECT CASE
        WHEN sport IN ('running', 'trail_running', 'treadmill_running') THEN 'running'
        WHEN sport IN ('cycling', 'road_biking', 'indoor_cycling', 'virtual_ride',
                       'gravel_cycling', 'mountain_biking') THEN 'cycling'
        WHEN sport IN ('lap_swimming', 'open_water_swimming', 'swimming') THEN 'swimming'
        WHEN sport IN ('strength_training', 'hiit', 'cardio_training', 'indoor_cardio') THEN 'strength'
        ELSE 'other'
    END
$$;

-- ── Training time per week and family ───────────────────────────────────────
-- Minutes/hours of everything in activities (watch + manual), with the weekly total
-- repeated on every row so nobody has to add it up by hand.
CREATE OR REPLACE VIEW coach.weekly_training_time AS
SELECT user_id,
       date_trunc('week', start_time)::date                                  AS week_start,
       coach.sport_family(sport)                                             AS sport_family,
       count(*)                                                              AS sessions,
       round((sum(duration_sec) / 60.0)::numeric)                            AS minutes,
       round((sum(duration_sec) / 3600.0)::numeric, 2)                       AS hours,
       count(*) FILTER (WHERE source = 'manual')                             AS manual_sessions,
       round((sum(sum(duration_sec)) OVER (PARTITION BY user_id, date_trunc('week', start_time))
              / 60.0)::numeric)                                              AS week_total_minutes
FROM public.activities
GROUP BY user_id, date_trunc('week', start_time), coach.sport_family(sport)
ORDER BY week_start DESC, sport_family;

COMMENT ON VIEW coach.weekly_training_time IS
    'Minutes and hours per week (Monday) and sport family, with the weekly total (week_total_minutes). manual_sessions counts the ones logged by hand.';

-- ── Manual logging of a session without the watch ───────────────────────────
-- coach.log_manual_session('strength', 40, '2026-12-16 19:00', 'Body Pump') logs a 40-minute class so it
-- counts in training time and load. Repeating the call with the same day, time and type
-- updates the row, it does not duplicate it. training_load stays empty: weekly load uses the minutes.
CREATE OR REPLACE FUNCTION coach.log_manual_session(
    p_sport   TEXT,
    p_minutes INTEGER,
    p_at      TIMESTAMP DEFAULT NULL,
    p_name    TEXT DEFAULT NULL,
    p_avg_hr  INTEGER DEFAULT NULL,
    p_rpe     INTEGER DEFAULT NULL,
    p_notes   TEXT DEFAULT NULL
) RETURNS UUID
LANGUAGE plpgsql SECURITY DEFINER SET search_path = public, pg_temp AS $$
DECLARE
    v_type  TEXT;
    v_at    TIMESTAMP;
    v_uid   UUID := coach.athlete_id();
    v_id    UUID;
BEGIN
    v_type := CASE lower(p_sport)
        WHEN 'strength' THEN 'strength_training'
        WHEN 'strength_training' THEN 'strength_training'
        WHEN 'hiit' THEN 'hiit'
        WHEN 'cardio' THEN 'cardio_training'
        WHEN 'cardio_training' THEN 'cardio_training'
        ELSE NULL END;
    IF v_type IS NULL THEN
        RAISE EXCEPTION 'Invalid session type: % (use strength, hiit or cardio)', p_sport;
    END IF;
    IF p_minutes IS NULL OR p_minutes <= 0 THEN
        RAISE EXCEPTION 'Minutes must be greater than 0';
    END IF;
    IF p_rpe IS NOT NULL AND p_rpe NOT BETWEEN 1 AND 10 THEN
        RAISE EXCEPTION 'Perceived exertion (rpe) goes from 1 to 10';
    END IF;

    -- Athlete's local time: Garmin stores start_time as local time without a zone.
    v_at := date_trunc('minute', COALESCE(
        p_at,
        now() AT TIME ZONE COALESCE((SELECT timezone FROM users WHERE id = v_uid), 'Europe/Madrid')));

    INSERT INTO activities (id, user_id, source_id, source, start_time, name, sport, duration_sec,
                            avg_hr, rpe, user_notes, synced_at)
    VALUES (gen_random_uuid(), v_uid,
            'manual-' || to_char(v_at, 'YYYYMMDD"T"HH24MI') || '-' || v_type, 'manual', v_at,
            COALESCE(p_name, CASE v_type WHEN 'strength_training' THEN 'Strength' WHEN 'hiit' THEN 'HIIT' ELSE 'Cardio' END),
            v_type, p_minutes * 60, p_avg_hr, p_rpe, p_notes, now())
    ON CONFLICT (user_id, source_id, source) DO UPDATE
        SET name = EXCLUDED.name, duration_sec = EXCLUDED.duration_sec, avg_hr = EXCLUDED.avg_hr,
            rpe = EXCLUDED.rpe, user_notes = EXCLUDED.user_notes, synced_at = now()
    RETURNING id INTO v_id;
    RETURN v_id;
END $$;

COMMENT ON FUNCTION coach.log_manual_session(TEXT, INTEGER, TIMESTAMP, TEXT, INTEGER, INTEGER, TEXT) IS
    'Manually logs a strength, HIIT or cardio session without a watch (source = manual). Idempotent per day, time and type.';

-- ── Avoid duplicates when the session does arrive from the watch ────────────
-- If a Garmin session appears for a manual one on the same day and family with similar duration
-- (±25 %, minimum 10 min), the Garmin one wins: it inherits rpe, feeling and notes from the manual one if it
-- has none, the linked plan moves to the Garmin one and the manual one is deleted. Returns how many it merged.
CREATE OR REPLACE FUNCTION coach.absorb_manual_sessions() RETURNS INTEGER
LANGUAGE plpgsql SET search_path = public, pg_temp AS $$
DECLARE
    m RECORD;
    g_id UUID;
    n INTEGER := 0;
BEGIN
    FOR m IN
        SELECT id, user_id, start_time, sport, duration_sec, rpe, feeling, user_notes
        FROM activities
        WHERE source = 'manual'
        ORDER BY start_time
    LOOP
        SELECT g.id INTO g_id
        FROM activities g
        WHERE g.user_id = m.user_id
          AND g.source = 'garmin'
          AND g.start_time::date = m.start_time::date
          AND coach.sport_family(g.sport) = coach.sport_family(m.sport)
          AND abs(coalesce(g.duration_sec, 0) - coalesce(m.duration_sec, 0))
              <= greatest(600, 0.25 * coalesce(m.duration_sec, 0))
        ORDER BY abs(coalesce(g.duration_sec, 0) - coalesce(m.duration_sec, 0))
        LIMIT 1;

        IF g_id IS NOT NULL THEN
            UPDATE activities
               SET rpe        = COALESCE(rpe, m.rpe),
                   feeling    = COALESCE(feeling, m.feeling),
                   user_notes = COALESCE(user_notes, m.user_notes)
             WHERE id = g_id;
            -- A plan can only point to one activity, and the Garmin one must not be linked already.
            UPDATE planned_workouts p
               SET activity_id = g_id
             WHERE p.activity_id = m.id
               AND NOT EXISTS (SELECT 1 FROM planned_workouts q WHERE q.activity_id = g_id);
            DELETE FROM activities WHERE id = m.id;
            n := n + 1;
        END IF;
    END LOOP;
    RETURN n;
END $$;

COMMENT ON FUNCTION coach.absorb_manual_sessions() IS
    'Merges manual sessions into the Garmin one of the same day, family and similar duration. Called on every sync.';

-- ── Permissions for the optional role of 003 ────────────────────────────────
REVOKE ALL ON FUNCTION coach.log_manual_session(TEXT, INTEGER, TIMESTAMP, TEXT, INTEGER, INTEGER, TEXT) FROM PUBLIC;
DO $$
BEGIN
    IF EXISTS (SELECT FROM pg_roles WHERE rolname = 'claude_planner') THEN
        GRANT SELECT ON coach.weekly_training_time TO claude_planner;
        GRANT EXECUTE ON FUNCTION coach.log_manual_session(TEXT, INTEGER, TIMESTAMP, TEXT, INTEGER, INTEGER, TEXT)
            TO claude_planner;
    END IF;
END $$;
