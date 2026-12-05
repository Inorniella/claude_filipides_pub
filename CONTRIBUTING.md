# Contributing

Thanks for your interest! Issues and pull requests are welcome.

## Before you open an issue

- Run `python -m filipides --help` and check the **Known limitations** section of the README.
- For Garmin login/sync problems, say which command failed and paste the error **without** credentials, tokens or personal data. `python -m filipides probe` prints the structure of the wellness data without values.
- Say which watch model you use if the problem is about missing fields (running dynamics, stamina, thresholds, routes).

## Development

```bash
pip install -e .
pip install pytest
pytest            # parsing, workouts and GPX: no network, no database
```

Database tests run only if `TEST_DATABASE_URL` points to a **throwaway** Postgres with the migrations applied (`python -m filipides migrate`). They truncate tables: never use real data.

## Pull requests

- Keep them small and focused; describe what changed and why.
- Add or update tests when you touch parsing, `workouts.py` or `gpx.py`.
- Migrations must be **idempotent** and numbered after the last one. If a view gets new columns, use `DROP VIEW IF EXISTS ... ; CREATE VIEW ...`.
- Add a line to `CHANGELOG.md`.
- Never commit `.env`, tokens, GPX of your real routes or exports of your Garmin data. Use synthetic data in tests and examples.
