# claude-filipides

Download your Garmin data into Supabase and let an AI assistant read it, write your training plan and push it to your watch. It works with Claude (a training project on claude.ai, or Claude Code) and with ChatGPT; for ChatGPT see [docs/chatgpt.md](docs/chatgpt.md) (run end to end once: it read the data over MCP, wrote a plan that ended up in the database, and `push-plan` sent it to Garmin).

**Sync + planning + push to your watch, in one open-source repo.** Most Garmin tools cover only one of these; this one closes the loop.

```
Garmin Connect ──(garminconnect)──▶ Supabase Postgres ◀──(MCP)── Claude / ChatGPT
   ▲        ▲                                │
   │        └── push-plan (workouts, routes) │
   │                                         ▼
GitHub Actions (daily + button)    `coach.*` views + `planned_workouts` table
```

**Why this one?** Your data lives in your own Postgres (not a local SQLite file), your assistant (Claude or ChatGPT) reads ready-made `coach.*` views and writes the plan to `planned_workouts`, and changes to a plan reach your watch on their own (workouts, dates, GPX routes), with shoe mileage and the watch's own thresholds on top.

## Quick start

```bash
pip install -e .
cp .env.example .env            # set DATABASE_URL (your Supabase session-pooler string)
python -m filipides genkey      # put the output in .env as ENCRYPTION_KEY
python -m filipides migrate
python -m filipides login       # asks for your Garmin MFA code
python -m filipides sync --days 60
```

Then connect your assistant (Claude or ChatGPT) with the Supabase MCP and paste [`docs/coach-instructions.md`](docs/coach-instructions.md) into your project. Details and daily automation with GitHub Actions: see [Setup](#setup).

The schema (`users`, `activities`, `splits`, `wellness_log`, `user_sessions`, `sync_log`, `planned_workouts`, `routes`, `shoes`, `athlete_thresholds`) is created by the migrations in `migrations/`. It is a single-athlete design: one row in `users`.

> **Unofficial.** Garmin has no public API for personal use. This project uses [`garminconnect`](https://github.com/cyberjunky/python-garminconnect), which is unofficial and can break whenever Garmin changes its login. Use it at your own risk and respect Garmin's terms of service.

## Setup

1. **Supabase.** Create a project (the free plan is enough). Use the *session pooler* connection string (IPv4) from *Project Settings → Database*.
2. **Variables.** Copy `.env.example` to `.env` and fill it in (`DATABASE_URL`). Generate the encryption key with `python -m filipides genkey`. Never commit `.env`.
3. **Install.** `pip install -e .`
4. **Migrations.** `python -m filipides migrate` applies `migrations/*.sql` in order. Migration 003 (`claude_planner` role) is optional; read its header first. All of them are idempotent, so you can rerun them safely.
5. **First login (once, on your own computer).** `python -m filipides login` asks for the MFA code and stores the encrypted session in the database.
6. **History.** `python -m filipides sync --days 400 --wellness-days 180` (to build a baseline for HRV and resting HR).
7. **Automate.** In GitHub: *Settings → Secrets and variables → Actions*, create `DATABASE_URL`, `ENCRYPTION_KEY` and, if there is more than one user, `ATHLETE_USER_ID`. The `Sync Garmin` workflow runs daily and has a *Run workflow* button in the Actions tab.

## Commands

| Command | What it does |
|---|---|
| `python -m filipides login` | Log in with MFA and store the encrypted token |
| `python -m filipides sync` | Incremental: new activities (running, cycling, swimming, strength/HIIT) + 7 days of wellness + the watch's thresholds |
| `python -m filipides sync --days 400` | Activity history |
| `python -m filipides sync --days 60 --force-splits` | Download laps, running dynamics and stamina again for every activity in the window (backfill) |
| `python -m filipides log-session --minutes 40 [--sport strength\|hiit\|cardio] [--name ...] [--at 'YYYY-MM-DD HH:MM']` | Log a strength/HIIT class recorded without the watch, so its time counts (migration 010) |
| `python -m filipides thresholds` | Store the lactate threshold, threshold power, max HR, VO2max and zones the watch calculated (a new row only when something changes) |
| `python -m filipides wellness --days 30` | Wellness only: sleep, HRV, resting HR, body battery, stress, readiness |
| `python -m filipides push-plan --dry-run` | Show the workouts that would be pushed to the watch (does not touch Garmin) |
| `python -m filipides push-plan [--days 7]` | Push new plans to Garmin Connect and propagate changes to the ones already pushed (content, date, `skipped`) |
| `python -m filipides push-plan --id <uuid>` | Push or update a specific plan (even if unchanged) |
| `python -m filipides route add route.gpx [--name ...]` | Store a GPX in the route library |
| `python -m filipides route import-garmin` | Fetch the routes you already have in Garmin Connect |
| `python -m filipides route list` | List the routes (distance, elevation, whether it is in Garmin) |
| `python -m filipides route export <id> out.gpx` | Download a route as GPX |
| `python -m filipides route push <id>` | Upload a route to Garmin without attaching it to a plan |
| `python -m filipides export [--format json] [--weeks N] [--out file]` | Summary of the `coach.*` views to paste into a chat assistant |
| `python -m filipides import-plan plan.json [--source chatgpt] [--dry-run]` | Validate and insert into `planned_workouts` a JSON plan an assistant returned |
| `python -m filipides probe` | Diagnostics: shape of what Garmin returns (no values) |
| `python -m filipides migrate [--only 002]` | Apply migrations |
| `python -m filipides genkey` | Generate an `ENCRYPTION_KEY` |

After downloading activities, `sync` links each plan in `planned_workouts` to the activity that fulfilled it (same day and sport, the longest free one) and marks it `done`.

Runs are idempotent: rerunning a day does not duplicate anything, and if Garmin returns an incomplete day it does not erase what you already had.

## Pushing plans to the watch

`push-plan` takes the `planned` plans of the next few days that do not have a `garmin_workout_id` yet, turns them into Garmin workouts (with the steps in `structure` or, if there are none, the target duration or distance), uploads them and schedules them on the calendar. The watch receives them when it syncs. The Garmin ID is stored on the plan, so rerunning does not duplicate anything.

- It pushes running and cycling. Swimming, strength, `other` and rest days are skipped with a notice.
- Strength and HIIT sessions are imported from the watch; if they were not recorded, `python -m filipides log-session --minutes 40 --name "Body Pump"` logs them by hand so the time counts.
- **Changes propagate on their own** (v0.5.0). When pushing, the plan stores a fingerprint of what was sent, its date and the calendar entry. On every run `push-plan` compares them and, for already pushed plans from today onwards:
  - the content changed (steps, title, description, route...) → the workout is updated in place;
  - `planned_date` changed → the calendar entry is rescheduled; if the new date falls outside the push window it is removed and will be pushed again when it gets closer;
  - you mark it `skipped` (or it stops being pushable) → it is removed from the calendar and from Garmin's workout library;
  - nothing changed → Garmin is not touched.

  Plans dated in the past are never touched. If you delete a workout by hand in Garmin Connect, it is created again on the next pass. Plans pushed with v0.3/v0.4 have no fingerprint: the first time they are updated once and recorded.
- In GitHub Actions pushing is off by default: create the repository variable `PUSH_PLANS=true` so the daily job runs it after the sync. Without the variable, the *Run workflow* button can also launch it: choose `push = now` (push and propagate changes), `push = dry-run` (only show what it would do) or give a `plan_id` to force a specific one. The `push_days` input (default 7) sets the window: plans from today to today+N days. The daily job always uses 7, so a plan written for two weeks from now is only pushed when it gets within a week; for it to go out earlier, run the workflow by hand with a larger `push_days`.
- It needs migration 006 (`python -m filipides migrate`) **before** the workflow runs with this code.
- The format of `structure` is described in `docs/coach-instructions.md` and in the header of `src/filipides/workouts.py`.

## GPX routes

Routes are stored in the `routes` table (full GPX, with distance, elevation and start point computed). To assign one to a session, put its `id` in `planned_workouts.route_id`; the assistant sees them in `coach.routes`. When `push-plan` runs, the route is uploaded to Garmin Connect as a *course* if it was not there yet (only once, even if you use it in many plans) and its ID is kept in `routes.garmin_course_id` and `planned_workouts.garmin_course_id`. If the plan has no steps or targets, the route's distance is used as the workout target.

The workout and the route are separate in Garmin: on the watch, pick the route under *Navigation → Courses* and the workout under *Training* (or from the calendar). Whether an uploaded route reaches the watch depends on the model; if it does not show up, send it from the Garmin Connect app.

## Running dynamics, thresholds and shoes

- `sync` stores, for each activity, max and normalized power, ground contact time, vertical oscillation and ratio, stride length, stamina (start, end, minimum), impact load and grade-adjusted pace, plus the raw Garmin responses (`detail_json`, `splits_json`) so you can re-parse without asking Garmin again. Which fields exist depends on the watch (and on a sensor for some of them).
- Strength and HIIT classes (Body Pump...) are imported with time, heart rate, calories and Garmin's load, but no distance or pace. `coach.weekly_training_time` adds up the minutes per week and sport family. If a class was not recorded, `log-session` logs it by hand and the sync merges it with the watch's session if that arrives later (migration 010).
- `athlete_thresholds` keeps the history of the lactate threshold, threshold power, max HR, VO2max and zones the watch calculates; `coach.athlete_thresholds` shows it with the most recent row first.
- `shoes` tracks the kilometres of each pair (`coach.shoe_mileage`) and `coach.running_without_shoe` lists runs with no known shoe, so the assistant can ask which one you used.

## Connecting Claude or ChatGPT

- **Supabase MCP (the simple way).** Connect it to this project and paste `docs/coach-instructions.md` (Base + Variant A) into your Claude or ChatGPT project's instructions (for ChatGPT, check first that your plan allows MCP writes: see [docs/chatgpt.md](docs/chatgpt.md)). It connects with full project permissions: use it only with your own account and scope it to this project.
- **ChatGPT, or any assistant without a database connection.** `python -m filipides export` prints the `coach.*` summary to paste into a chat, and `python -m filipides import-plan plan.json` loads the JSON plan it answers with. Details, and what is still unverified, in [docs/chatgpt.md](docs/chatgpt.md).
- **Least privilege.** Apply migration 003, set a password for `claude_planner` and use a Postgres MCP server with that role: it reads the views and only writes to `planned_workouts`, `shoes` and `activities.shoe_id`.

The views live in the `coach` schema, which the Supabase REST API does not expose, and every table has RLS enabled with no public policies.

## Security notes

- Everything is stored in **your own** Supabase project. Keep `DATABASE_URL`, `ENCRYPTION_KEY` and your Garmin credentials out of the repository (they belong in `.env` and GitHub Actions secrets).
- If you lose or change `ENCRYPTION_KEY`, the stored session can no longer be decrypted; just run `login` again.
- Your training and health data is personal. Think twice before pointing a third-party tool at this database.

## What this is (and is not)

- **Unofficial.** It is not made, endorsed or supported by Garmin. It uses the community library [`garminconnect`](https://github.com/cyberjunky/python-garminconnect), which talks to Garmin Connect the way the web app does; Garmin can change that at any time and break it.
- **Your data stays yours.** It goes from Garmin to *your* Supabase project. There is no server run by this project and no telemetry.
- **A bridge, not an app.** There is no web UI: the "interface" is your assistant (Claude or ChatGPT) plus the `coach.*` views. It does not replace Garmin Connect, your watch or a human coach, and the plans the assistant writes are suggestions to review, not medical advice.
- **Running and cycling only** are pushed to the watch (see [Pushing plans to the watch](#pushing-plans-to-the-watch)).

## Known limitations

- The database is accessed with `pg8000` (pure Python) instead of `psycopg`, because on some Windows machines with Smart App Control the native psycopg DLL gets blocked. By default the connection is encrypted without verifying the certificate, like libpq with `sslmode=require`; to verify it, set `DATABASE_SSLMODE=verify-full`.
- If the job fails with "session is no longer valid", run `login` again locally.
- Garmin blocks some datacenter IPs. If GitHub runners fail, run the same command from your computer (e.g. Windows Task Scheduler or cron) or from an always-on machine.
- Supabase's free plan pauses a project after a week of inactivity; the daily job keeps it active.
- `acwr_daily` and `load_approx` are approximations (Garmin's training_load or activity minutes), not TSS or TRIMP.
- Pushing workouts, routes and the schedule/update/removal calls are verified against a simulated Garmin client and the `garminconnect` signatures; running and cycling workouts have also been uploaded and scheduled on a real Garmin Connect account, but not checked on every account and watch model. The exact field names for laps, stamina and zones are parsed defensively; if something comes back empty, the raw response is in `activities.detail_json`, `activities.splits_json` and `athlete_thresholds.raw`.

## Examples

See [`examples/`](examples/): a sample plan to insert, and what a conversation with an assistant looks like (shown with Claude).

## Contributing

Issues and PRs are welcome, see [CONTRIBUTING.md](CONTRIBUTING.md).

## Tests

`pytest` (parsing, workout translation and GPX, no network). The database tests are enabled with `TEST_DATABASE_URL` pointing to a **throwaway** Postgres with the migrations applied. They truncate the tables, so never point them at real data.

## License

[MIT](LICENSE)
