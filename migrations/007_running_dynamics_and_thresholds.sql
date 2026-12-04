-- 007 (v0.6.0): running dynamics, power, stamina and thresholds computed by the watch.
-- Idempotent: safe to run several times. Only adds; does not touch existing data.

-- ── Activities: metrics from newer watches ──────────────────────────────────
-- avg_power_watts already existed. The rest is filled from Garmin
-- (activity summary + a detail call). The *_json columns store the raw response so it can
-- be re-parsed in SQL without asking Garmin again.
ALTER TABLE activities
    ADD COLUMN IF NOT EXISTS max_power_watts             INTEGER,
    ADD COLUMN IF NOT EXISTS norm_power_watts            INTEGER,
    ADD COLUMN IF NOT EXISTS avg_ground_contact_ms       DOUBLE PRECISION,
    ADD COLUMN IF NOT EXISTS avg_vertical_oscillation_cm DOUBLE PRECISION,
    ADD COLUMN IF NOT EXISTS avg_vertical_ratio_pct      DOUBLE PRECISION,
    ADD COLUMN IF NOT EXISTS avg_stride_length_m         DOUBLE PRECISION,
    ADD COLUMN IF NOT EXISTS avg_gct_balance_pct         DOUBLE PRECISION,
    ADD COLUMN IF NOT EXISTS stamina_start               INTEGER,
    ADD COLUMN IF NOT EXISTS stamina_end                 INTEGER,
    ADD COLUMN IF NOT EXISTS stamina_min                 INTEGER,
    ADD COLUMN IF NOT EXISTS device_id                   TEXT,
    ADD COLUMN IF NOT EXISTS detail_json                 JSONB,
    ADD COLUMN IF NOT EXISTS splits_json                 JSONB;

COMMENT ON COLUMN activities.avg_ground_contact_ms IS 'Average ground contact time (ms).';
COMMENT ON COLUMN activities.avg_vertical_oscillation_cm IS 'Average vertical oscillation (cm).';
COMMENT ON COLUMN activities.avg_vertical_ratio_pct IS 'Average vertical ratio (%).';
COMMENT ON COLUMN activities.avg_stride_length_m IS 'Average stride length (m).';
COMMENT ON COLUMN activities.avg_gct_balance_pct IS 'Ground contact balance (% left foot). Only with a sensor that measures it.';
COMMENT ON COLUMN activities.stamina_start IS 'Potential stamina at the start (%), according to the watch.';
COMMENT ON COLUMN activities.stamina_end IS 'Potential stamina at the end (%), according to the watch.';
COMMENT ON COLUMN activities.stamina_min IS 'Minimum stamina reached during the activity (%).';
COMMENT ON COLUMN activities.detail_json IS 'Raw get_activity response (detail). To re-parse without calling Garmin.';
COMMENT ON COLUMN activities.splits_json IS 'Raw get_activity_splits response. To re-parse without calling Garmin.';

-- ── Splits: power and running dynamics per lap ──────────────────────────────
-- power_watts already existed (always empty until now because of a wrong field name).
ALTER TABLE splits
    ADD COLUMN IF NOT EXISTS max_power_watts       INTEGER,
    ADD COLUMN IF NOT EXISTS norm_power_watts      INTEGER,
    ADD COLUMN IF NOT EXISTS ground_contact_ms     DOUBLE PRECISION,
    ADD COLUMN IF NOT EXISTS vertical_oscillation_cm DOUBLE PRECISION,
    ADD COLUMN IF NOT EXISTS vertical_ratio_pct    DOUBLE PRECISION,
    ADD COLUMN IF NOT EXISTS stride_length_m       DOUBLE PRECISION,
    ADD COLUMN IF NOT EXISTS gct_balance_pct       DOUBLE PRECISION;

-- ── Thresholds and zones computed by the watch ──────────────────────────────
-- A new row only when something changes (fingerprint different from the last one): the
-- history shows when the watch recalculated the lactate threshold, critical power or zones.
CREATE TABLE IF NOT EXISTS athlete_thresholds (
    id              BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    user_id         UUID        NOT NULL,
    observed_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
    calendar_date   DATE,
    lthr_bpm        INTEGER,
    lt_speed_raw    DOUBLE PRECISION,
    lt_pace_min_km  NUMERIC(5, 2),
    running_ftp_w   INTEGER,
    cycling_ftp_w   INTEGER,
    max_hr_bpm      INTEGER,
    rhr_bpm         INTEGER,
    vo2max_running  NUMERIC(4, 1),
    vo2max_cycling  NUMERIC(4, 1),
    hr_zones        JSONB,
    power_zones     JSONB,
    raw             JSONB,
    fingerprint     TEXT        NOT NULL
);

CREATE INDEX IF NOT EXISTS athlete_thresholds_user_observed
    ON athlete_thresholds (user_id, observed_at DESC);

ALTER TABLE athlete_thresholds ENABLE ROW LEVEL SECURITY;

COMMENT ON TABLE athlete_thresholds IS
    'Lactate threshold (HR and pace), threshold power, max HR, VO2max and zones according to Garmin. A new row only when they change.';
COMMENT ON COLUMN athlete_thresholds.lt_speed_raw IS
    'Threshold speed as Garmin gives it. Usually in decametres/s (0.35 = 3.5 m/s); lt_pace_min_km already converts it.';

-- ── Views for Claude ────────────────────────────────────────────────────────
CREATE OR REPLACE VIEW coach.athlete_thresholds AS
SELECT user_id, observed_at, calendar_date, lthr_bpm, lt_pace_min_km, running_ftp_w, cycling_ftp_w,
       max_hr_bpm, rhr_bpm, vo2max_running, vo2max_cycling, hr_zones, power_zones
FROM public.athlete_thresholds
ORDER BY observed_at DESC;

COMMENT ON VIEW coach.athlete_thresholds IS
    'History of the watch''s thresholds and zones, most recent row first. The first one is current: use it to set target heart rates and powers.';

-- DROP + CREATE: 009 adds columns to this view, and CREATE OR REPLACE cannot remove them when
-- migrate is rerun. 009 (applied afterwards) extends it again; the grants below are repeated.
DROP VIEW IF EXISTS coach.running_dynamics;
CREATE VIEW coach.running_dynamics AS
SELECT user_id,
       start_time,
       name,
       distance_km,
       avg_pace_min_km,
       avg_hr,
       avg_power_watts,
       max_power_watts,
       norm_power_watts,
       avg_ground_contact_ms,
       avg_vertical_oscillation_cm,
       avg_vertical_ratio_pct,
       avg_stride_length_m,
       avg_gct_balance_pct,
       stamina_start,
       stamina_end,
       stamina_min,
       device_id
FROM public.activities
WHERE coach.sport_family(sport) = 'running'
  AND start_time >= now() - interval '120 days'
ORDER BY start_time DESC;

COMMENT ON VIEW coach.running_dynamics IS
    'Power, running dynamics and stamina per running activity (last 120 days). Only populated for watches that report these metrics; device_id shows which device recorded each run.';

-- Permissions for the optional role from migration 003, only if it exists.
DO $$
BEGIN
    IF EXISTS (SELECT FROM pg_roles WHERE rolname = 'claude_planner') THEN
        GRANT SELECT ON public.athlete_thresholds TO claude_planner;
        GRANT SELECT ON coach.athlete_thresholds, coach.running_dynamics TO claude_planner;
        DROP POLICY IF EXISTS claude_planner_read ON public.athlete_thresholds;
        CREATE POLICY claude_planner_read ON public.athlete_thresholds
            FOR SELECT TO claude_planner USING (true);
    END IF;
END $$;
