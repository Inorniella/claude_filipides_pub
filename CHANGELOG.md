# Changelog

Semantic versioning. Each version lists the migrations it includes; apply them with `python -m filipides migrate`.

## [0.9.0] - 2026-12-17

Strength and HIIT sessions (Body Pump...) in the sync and the analysis, and manual logging when the class was not recorded with the watch. Includes migration 010 (you must apply it: `python -m filipides migrate --only 010`).

### Added
- The sync now imports `strength_training`, `hiit`, `cardio_training` and `indoor_cardio` (before, only running, cycling and swimming; the rest was silently dropped). No distance or pace: they store time, heart rate, calories and Garmin's load.
- Migration `010_strength_sessions.sql`: `coach.sport_family` returns `strength` for those types, so a `strength` plan ("Gym: Body Pump") links to its same-day session and shows up in `coach.plan_vs_actual`. View `coach.weekly_training_time` (minutes and hours per week and family, with the weekly total). Function `coach.log_manual_session(...)` and command `python -m filipides log-session --minutes 40 --name "Body Pump"` to log a class recorded without the watch (`source = 'manual'`, idempotent per day, time and type).
- `coach.absorb_manual_sessions()`, called on every sync before linking plans: if the Garmin session of the same day, family and similar duration (±25 %, minimum 10 min) arrives later, the manual one is merged into it (it inherits rpe, feeling and notes, and the plan moves to the Garmin one) so the time is not counted twice.
- Sync Garmin workflow: new `push_days` input (default 7) to choose the window of the push-plan step from the Run workflow button. The daily schedule is unchanged.

### Verified
- Run end to end with ChatGPT (see `docs/chatgpt.md`): read over MCP, plan stored in `planned_workouts` with `created_by = 'chatgpt'`, running and cycling workouts pushed to Garmin Connect. The route the plan took into the database (a direct write through MCP, as reported, or `import-plan --source chatgpt`) cannot be told apart from the rows alone.

### Limitations
- A manual session has no `training_load`: `coach.weekly_load` and the ACWR use its minutes, which are not on the same scale as Garmin's load. Time (`coach.weekly_training_time`) is exact.
- Type names come from Garmin Connect's type table (checked on 2026-12-17: a Body Pump class shows up as "Strength training" = `strength_training`). If a class arrives with another `typeKey` it will not be imported: add it to `STRENGTH_TYPES` in `garmin.py` and to `coach.sport_family`.
- Strength is still not pushed to the watch (`push-plan` only pushes running and cycling).

## [0.8.0] - 2026-12-13

Works with ChatGPT (and any assistant), not only Claude. No migrations.

### Added
- `python -m filipides export [--format md|json] [--weeks N] [--out FILE]`: a summary of the `coach.*` views to paste into a chat assistant that has no database connection.
- `python -m filipides import-plan FILE [--source NAME] [--dry-run]`: validates the JSON plan an assistant returns (same builder and rules as `push-plan`, every problem listed at once) and inserts it into `planned_workouts`. Nothing is written unless the whole file is valid; sessions already loaded are skipped, so rerunning does not duplicate.
- `docs/chatgpt.md`: the three ways to use ChatGPT (paste an export, load its plan, MCP) and what is still unverified, in particular whether ChatGPT can write through MCP on each plan. **Not tested with ChatGPT yet.**
- `examples/sample-plan.json`.

### Changed
- `docs/claude-project-instructions.md` is now `docs/coach-instructions.md`, split into a base block plus Variant A (database access) and Variant B (export and `import-plan`). The old path stays as a short pointer so existing links keep working.
- `planned_workouts.created_by` keeps its default `claude` (no migration, nothing reads it); `import-plan` sets it from `--source`, and Variant A tells ChatGPT to use `chatgpt`.

## [0.7.1]

Impact load and grade-adjusted pace as columns. Includes migration 009.

### Added
- Migration `009_impact_load_and_gap.sql`: `activities.impact_load` and `activities.avg_gap_pace_min_km`, `splits.gap_pace_min_km`, and `coach.running_dynamics` with `impact_load`, `avg_gap_pace_min_km` and `elevation_gain_m` at the end.
- The sync stores the impact load (`impactLoad` from the detail) and the grade-adjusted pace (`avgGradeAdjustedSpeed`, for the activity and for every lap).

### Fixed
- Migration 007 recreates `coach.running_dynamics` with `DROP VIEW` + `CREATE VIEW`, so rerunning `migrate` after 009 does not fail with "cannot drop columns from view".

### Limitations
- Garmin does not document the scale of the impact load: it is only useful to compare between your own runs.

## [0.7.0]

Kilometre counter per shoe. Includes migration 008.

### Added
- Migration `008_shoes.sql`: `shoes` table (brand, model, initial kilometres and the day up to which they count, wear alert), columns `activities.shoe_id` and `planned_workouts.shoe_id`, and the views `coach.shoe_mileage` (accumulated kilometres and how many are left until the alert) and `coach.running_without_shoe` (runs with no known shoe).
- Each run counts towards its activity's shoe or, if it has none, its linked plan's shoe.

### Changed
- `docs/claude-project-instructions.md`: Claude assigns a shoe to every running plan, checks `coach.running_without_shoe` and asks which one was used before accepting the kilometres.

## [0.6.0]

Per-lap power, running dynamics, stamina and the watch's thresholds. Includes migration 007.

### Added
- Migration `007_running_dynamics_and_thresholds.sql`: new columns in `activities` (`max_power_watts`, `norm_power_watts`, `avg_ground_contact_ms`, `avg_vertical_oscillation_cm`, `avg_vertical_ratio_pct`, `avg_stride_length_m`, `avg_gct_balance_pct`, `stamina_start/end/min`, `device_id`, and the raw responses `detail_json` and `splits_json`) and in `splits` (max/normalized power, contact time, oscillation, vertical ratio, stride length, balance). `athlete_thresholds` table (lactate threshold HR and pace, threshold power, max HR, VO2max and zones) and views `coach.athlete_thresholds` and `coach.running_dynamics`.
- `sync` now stores, for each activity, max/normalized power, ground contact time, vertical oscillation and ratio, stride length and stamina (start, end, minimum), and Garmin's raw responses so they can be re-parsed without asking again.
- `sync_thresholds` (and the `thresholds` command): stores the lactate threshold, threshold power, max HR, VO2max and zones the watch calculates. It only inserts a row when something changes, so the history says when the watch recalculated. It runs on every `sync` (skip it with `--no-thresholds`).
- `sync --force-splits` and the `rescan` checkbox of the workflow: download laps, dynamics and stamina again for the activities in the `--days` window, to backfill history.
- A normal sync downloads on its own the detail of the activities in its window that do not have it yet.

### Fixed
- `splits.power_watts` was always empty: in laps Garmin calls the field `averagePower`, not `avgPower`.
- `activities.max_power_watts` was always empty even though the summary had `maxPower`.
- Laps were only downloaded for new activities, so any field added later was never recovered from history.

### Limitations
- The exact field names of laps, stamina and zones are not verified against a real account: parsing is defensive and looks for several names. If something comes back empty, the raw response is in `activities.detail_json`, `activities.splits_json` and `athlete_thresholds.raw`.
- Left/right balance and other dynamics data only exist if the watch or a sensor measures them.
- Metrics from a newer watch (`device_id` changes) are not comparable with those from an older one.

## [0.5.0]

Plans can be adapted: changes to an already pushed plan reach the watch on their own. Includes migration 006.

### Added
- Migration `006_plan_sync_state.sql`: `planned_workouts.garmin_schedule_id`, `garmin_scheduled_date` and `garmin_synced_hash` (Garmin calendar entry, date on which it was scheduled and fingerprint of what was sent). Idempotent.
- `push-plan` propagates changes to plans already pushed, from today onwards: if the content changes it updates the workout in place; if `planned_date` changes it reschedules the calendar entry (or, if it is unknown, deletes the workout and uploads it again); if the new date falls outside the push window it removes it so it can be pushed again when it gets closer; if the plan becomes `skipped` or stops being pushable it removes it from the calendar and from Garmin's library. Anything unchanged is not touched. Plans with past dates are never touched.
- `workouts.plan_fingerprint`: fingerprint of the built workout plus the date, to detect changes.
- `push-plan` summary with new counters: `checked`, `unchanged`, `rescheduled`, `removed`. `--dry-run` also describes what it would update, reschedule or remove.
- *Run workflow* button with two new options: `push` (`auto`: only if `PUSH_PLANS=true` exists; `dry-run`: only show; `now`: push and propagate changes even if the variable does not exist) and `plan_id` (force a specific plan).
- Failure recovery: if the push failed between uploading and scheduling, the next pass schedules without uploading again; if you deleted the workout by hand in Garmin Connect, it is recreated.
- Tests for all those cases with a simulated Garmin client.

### Changed
- Plans pushed with v0.3/v0.4 have no fingerprint: the first pass updates them once and records it (assuming they are still scheduled on `planned_date`).
- `docs/claude-project-instructions.md`: Claude does not touch the new columns and knows that editing a pushed plan is enough for the watch to reflect it.

### Limitations
- Apply `python -m filipides migrate` **before** the workflow runs with this code: `push-plan` reads the new columns.
- Not yet tested against a real Garmin account: `reschedule_workout`, `unschedule_workout` and `delete_workout` are verified with a simulated client and against the `garminconnect` 0.3.20 signature, and the calendar entry ID is read from the `workoutScheduleId` key of the `schedule_workout` response. If Garmin does not return it, a date change is resolved by deleting and uploading the workout again.
- If you change the date of a plan that was pushed with v0.3/v0.4, the change cannot be detected (the scheduled date was not stored): use `push-plan --id <uuid>` or move it in Garmin Connect.

## [0.4.0]

Reusable GPX routes and pushing them to Garmin. Includes migration 005.

### Added
- Migration `005_routes.sql`: `routes` table (GPX, distance, elevation, start point, `garmin_course_id`), column `planned_workouts.route_id`, view `coach.routes` (without the GPX) and the route in `coach.plan_vs_actual` (`route_id`, `route_name`, `route_distance_km`, `route_elevation_m`, at the end).
- `route` command: `add` (stores a GPX), `list`, `import-garmin` (fetches the routes you already have in Garmin, only the missing ones), `export` (to a GPX file) and `push` (uploads a route without a plan).
- `push-plan` uploads the plan's route as a course if it is not in Garmin yet (only once), stores its ID on the route and on the plan, names it in the workout description and uses its distance as the target if the plan has no other.
- `gpx.py` module (standard library): haversine distance and elevation with 3 m hysteresis.
- Tests for the GPX reader, the route library and pushing with a route (including the case where Garmin returns the imported route without saving it).

### Changed
- 004 and 005 recreate `coach.plan_vs_actual` with `DROP VIEW` + `CREATE VIEW` (and grant permissions again), so rerunning `migrate` does not clash when the view is extended.

### Limitations
- The workout and the route are not linked inside Garmin: on the watch they are chosen separately.
- The response of `import_course` is handled in both of its possible forms (saved or only converted).

## [0.3.0]

Push plans to the watch. No new migrations (uses the columns from 004).

### Added
- `push-plan` command: uploads to Garmin Connect the `planned` plans from today to today+N days (`--days`, default 7) without `garmin_workout_id`, schedules them on their date and stores the ID. With `--id` it pushes or updates a specific plan (`update_workout` keeps the schedule). With `--dry-run` it shows a summary without touching Garmin or needing a session.
- `workouts.py` module: converts `structure` into Garmin's workout JSON (warm-up, intervals, recovery, rest, cool-down, nested repeats; end by time, distance or lap button; pace target, HR zone or HR range). Without `structure`, one step with the target duration or distance. It does not need pydantic.
- Optional `Push plans` step in the daily workflow, enabled with the repository variable `PUSH_PLANS=true`.
- Tests for the translator (including validation against `garminconnect`'s typed model) and for pushing with a simulated Garmin client.

### Limitations
- Running and cycling only. Swimming, strength and `other` are skipped with a notice.
- Changing the date of an already pushed plan does not reschedule it in Garmin.

## [0.2.0]

Plan stored, linked to what was done and preserved as originally proposed. Includes migration 004.

### Added
- Migration `004_plan_links.sql`. New columns in `planned_workouts`:
  - `activity_id`: activity that fulfilled the plan (an activity can only fulfil one plan).
  - `structure` (jsonb): workout steps, ready to be pushed to the watch in v0.3.0.
  - `garmin_workout_id` and `garmin_course_id`: references to Garmin Connect, for v0.3.0 and v0.4.0.
  - `original_plan` (jsonb): snapshot of the plan at creation; a trigger prevents changing it. Earlier rows are filled with their current state (`"backfilled": true`).
- Function `coach.link_planned_activities()`: links plans without an activity to the longest free one of the same day and sport, and moves `planned` ones to `done`.
- `sync` calls that function when it finishes and returns `plans_linked` (it is `None`, with a warning, if migration 004 is missing).
- `coach.plan_vs_actual` uses the explicit link and, if there is none, the same-day match. New columns at the end: `activity_id`, `match_type` (`linked` / `same_day`), `target_elevation_m`, `actual_elevation_m`, `actual_pace_min_km`, `distance_pct`, `duration_pct`, `structure`, `original_plan`, `garmin_workout_id`, `garmin_course_id`.
- Database tests for the link, the view and the original plan.

### Changed
- `002_coach_views.sql` only creates `coach.plan_vs_actual` if it does not exist, so rerunning `migrate` does not clash with the extended version from 004.
- Claude project instructions: how to fill `structure` and how to review with the new view.

## [0.1.0]

- Syncing of activities, splits and wellness from Garmin into Supabase.
- `planned_workouts` table, `coach.*` views and optional `claude_planner` role (migrations 000-003).
