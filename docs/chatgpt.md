# Using it with ChatGPT

The Python code does not depend on Claude: it syncs Garmin to Supabase and pushes plans to the watch. Only the assistant on top is replaceable. There are three ways to put ChatGPT there, from least to most setup.

> **Status: run end to end once (December 2026).** ChatGPT read the training data from Supabase over MCP (read access confirmed), wrote a five-day plan (three runs, one bike ride, one Body Pump class), `import-plan --dry-run --source chatgpt` accepted all five as valid, and the five rows ended up in `planned_workouts` with `created_by = 'chatgpt'` and one shared creation timestamp. After that, `push-plan` uploaded and scheduled the four running and cycling workouts on Garmin Connect and left the strength class as a plan, as documented. What the data cannot show: whether the rows went in through a direct write over MCP (as reported by the person running it) or through `import-plan --source chatgpt`, which leaves the same `created_by` and, being one transaction, the same timestamp. If you rely on MCP writes, check it on your own account (see below), and whether it works the same on every ChatGPT plan. `export` and `import-plan` are also covered by automated tests. Tell us in an issue what worked for you.

## 1. ChatGPT reads, you paste (no connection)

```bash
python -m filipides export            # Markdown on screen
python -m filipides export --out week.md
python -m filipides export --format json --weeks 12
```

It prints one section per `coach.*` view (weekly load, ACWR, wellness, latest activities, thresholds, shoes, routes, plan vs. actual), small enough to paste into a chat. Empty cells mean no data.

1. Create a ChatGPT Project and paste **Base + Variant B** of [`coach-instructions.md`](coach-instructions.md) into its instructions.
2. Run `export`, paste the result and ask for next week's plan.

**This sends your training and health data to OpenAI.** Check what the export contains before pasting it, and use the data controls of your ChatGPT account as you see fit.

## 2. ChatGPT answers, you load the plan (`import-plan`)

With Variant B, ChatGPT answers with a JSON block like this:

```json
{"workouts": [
  {"planned_date": "2026-12-15", "sport": "running", "session_type": "easy", "title": "Easy run",
   "description": "Conversational pace.", "target_duration_min": 45,
   "structure": {"steps": [{"type": "run", "duration_min": 45, "target_hr": "140-150"}]}}
]}
```

Save it to a file and load it:

```bash
python -m filipides import-plan plan.json --dry-run --source chatgpt   # validate, write nothing
python -m filipides import-plan plan.json --source chatgpt             # insert
```

- Validation uses the same builder as `push-plan`, so a plan that imports can also be pushed. Every problem is listed at once, with its workout number; paste that list back into the chat and ChatGPT can correct it. Nothing is written unless the whole file is valid.
- A code fence around the JSON is fine. `-` reads from standard input.
- Sessions already loaded (same date, sport and title, still `planned`) are skipped, so rerunning the same file does not duplicate anything. To change a loaded plan, edit it in the database (or mark it `skipped`) and import the new one.
- `push-plan` is unchanged: after the import, the next run sends the plans to the watch. The daily job only looks 7 days ahead; to push a plan written further out, run the *Sync Garmin* workflow by hand with a larger `push_days` (for example 14).
- Strength plans (Body Pump...) are accepted and stored, but not sent to the watch: the importer says so for each one.

## 3. ChatGPT connected to Supabase (MCP)

Reading works (verified, see the status above). ChatGPT only accepts **remote** MCP servers, and the Supabase one is remote, so the connection is possible in principle. Whether ChatGPT may **write** with it depends on your plan, and the sources disagree:

- OpenAI's [help page](https://help.openai.com/en/articles/12584461-developer-mode-and-full-mcp-connectors-in-chatgpt) places full MCP support, with write actions, on Business and Enterprise/Edu workspaces, and requires an admin to enable developer mode.
- OpenAI's [developer docs](https://developers.openai.com/api/docs/guides/developer-mode) say developer mode supports read and write tools, without mentioning plans.
- Some third-party guides say Plus and Pro users can connect custom MCP servers **read-only**.

So check it on the actual account before relying on it. If ChatGPT can connect but not write, use way 2 for the plan. If it can do both, paste **Base + Variant A** with `created_by = 'chatgpt'`.

Connecting with full project permissions is risky: scope the Supabase MCP to this project, or use the least-privilege `claude_planner` role described in the README. The role is called `claude_planner` for historical reasons; any assistant can use it.

## About `created_by`

`planned_workouts.created_by` says who wrote a plan. Its database default stays `claude` so nothing changes for existing setups, and nothing in the code reads it. The rest is up to the writer:

| Writer | Value |
|---|---|
| Claude through MCP | `claude` (the default) |
| ChatGPT through MCP | `chatgpt`, as Variant A tells it |
| `import-plan` | whatever you pass with `--source` (default `import`) |
| You, by hand | anything up to 20 characters |
