-- 009 (v0.7.1): impact load and grade-adjusted pace (GAP) as columns.
-- Idempotent: safe to run several times. Only adds.

ALTER TABLE activities
    ADD COLUMN IF NOT EXISTS impact_load         DOUBLE PRECISION,
    ADD COLUMN IF NOT EXISTS avg_gap_pace_min_km NUMERIC(5, 2);

ALTER TABLE splits
    ADD COLUMN IF NOT EXISTS gap_pace_min_km NUMERIC(5, 2);

COMMENT ON COLUMN activities.impact_load IS 'Impact load according to Garmin (impactLoad), in equivalent metres: Garmin shows it in km (10670 = 10.67 km) next to the real distance. Divided by the real distance it gives the impact load factor (1.0 = reference).';
COMMENT ON COLUMN activities.avg_gap_pace_min_km IS 'Average grade-adjusted pace (min/km). On trails, use it instead of the actual pace.';
COMMENT ON COLUMN splits.gap_pace_min_km IS 'Grade-adjusted pace of the lap (min/km).';

-- New columns at the end: CREATE OR REPLACE VIEW only allows adding at the end.
CREATE OR REPLACE VIEW coach.running_dynamics AS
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
       device_id,
       impact_load,
       avg_gap_pace_min_km,
       elevation_gain_m,
       round((impact_load / nullif(distance_km * 1000, 0))::numeric, 2) AS impact_factor
FROM public.activities
WHERE coach.sport_family(sport) = 'running'
  AND start_time >= now() - interval '120 days'
ORDER BY start_time DESC;
