"""CLI: python -m filipides {login,sync,thresholds,wellness,log-session,push-plan,route,export,import-plan,probe,migrate,genkey}"""
import argparse
import logging
import sys
from pathlib import Path

from . import db, garmin
from .config import env
from .crypto import generate_key

MIGRATIONS_DIR = Path(__file__).resolve().parents[2] / "migrations"


def cmd_login(_args) -> int:
    client = garmin.login_interactive(env("GARMIN_EMAIL", required=True),
                                      env("GARMIN_PASSWORD", required=True))
    with db.connect() as conn:
        user_id = db.resolve_user_id(conn)
        db.save_garmin_token(conn, user_id, garmin.dump_token(client))
        conn.commit()
    print("Garmin session saved (encrypted) to the database.")
    return 0


def cmd_sync(args) -> int:
    from .sync import sync_activities, sync_thresholds, sync_wellness

    print("activities:", sync_activities(days=args.days, with_splits=not args.no_splits,
                                          force_splits=args.force_splits))
    if not args.no_thresholds:
        print("thresholds:", sync_thresholds())
    if not args.no_wellness:
        print("wellness:  ", sync_wellness(days=args.wellness_days))
    return 0


def cmd_thresholds(_args) -> int:
    from .sync import sync_thresholds

    print(sync_thresholds())
    return 0


def cmd_wellness(args) -> int:
    from .sync import sync_wellness

    print(sync_wellness(days=args.days))
    return 0


def cmd_log_session(args) -> int:
    """Log a strength/HIIT class that was not recorded with the watch, so the time counts."""
    from datetime import datetime

    at = None
    if args.at:
        try:
            at = datetime.fromisoformat(args.at)
        except ValueError:
            raise RuntimeError("--at must be 'YYYY-MM-DD HH:MM' (local time)")
    with db.connect() as conn:
        activity_id = db.log_manual_session(conn, args.sport, args.minutes, at, args.name,
                                            args.avg_hr, args.rpe, args.notes)
        conn.commit()
    print(f"Session logged ({args.sport}, {args.minutes} min): {activity_id}")
    return 0


def cmd_push_plan(args) -> int:
    from .sync import push_plans

    res = push_plans(days=args.days, plan_id=args.id, dry_run=args.dry_run)
    for line in res.pop("details"):
        print(line)
    print("summary:", res)
    return 1 if res["failed"] else 0


def cmd_route(args) -> int:
    from . import db, routes

    if args.route_cmd == "add":
        print("added:", routes.add_route_file(args.file, name=args.name, notes=args.notes))
    elif args.route_cmd == "list":
        with db.connect() as conn:
            rows = db.list_routes(conn, db.resolve_user_id(conn))
        for r in rows:
            gain = f"{r['elevation_gain_m']:.0f} m+" if r["elevation_gain_m"] is not None else "no elevation"
            garmin = "in Garmin" if r["garmin_course_id"] else "local only"
            print(f"{r['id']}  {r['name']}  {r['distance_km']:.1f} km  {gain}  [{r['source']}, {garmin}]")
        if not rows:
            print("No routes. Add one with `route add file.gpx` or fetch your Garmin ones with `route import-garmin`.")
    elif args.route_cmd == "import-garmin":
        res = routes.import_garmin_courses()
        for line in res.pop("details"):
            print(line)
        print("summary:", res)
        return 1 if res["failed"] else 0
    elif args.route_cmd == "export":
        print("saved to", routes.export_route(args.id, args.out))
    elif args.route_cmd == "push":
        print(routes.push_route(args.id))
    return 0


def cmd_export(args) -> int:
    from .exchange import export_text

    text = export_text(fmt=args.format, weeks=args.weeks)
    if args.out:
        Path(args.out).write_text(text, encoding="utf-8")
        print("saved to", args.out)
    else:
        sys.stdout.write(text)
    return 0


def cmd_import_plan(args) -> int:
    from .exchange import PlanImportError, import_plan

    text = sys.stdin.read() if args.file == "-" else Path(args.file).read_text(encoding="utf-8")
    try:
        res = import_plan(text, source=args.source, dry_run=args.dry_run)
    except PlanImportError as exc:
        print("The plan was not imported. Fix these and try again (nothing was written):", file=sys.stderr)
        for line in exc.problems:
            print(f"- {line}", file=sys.stderr)
        return 1
    for line in res.pop("details"):
        print(line)
    print("summary:", res)
    return 0


def cmd_probe(args) -> int:
    """Diagnostics: what Garmin returns for a given day, showing structure only."""
    import json
    from datetime import date, timedelta

    from .sync import _client_for

    with db.connect() as conn:
        client = _client_for(conn, db.resolve_user_id(conn))
    day = date.today() - timedelta(days=args.back)
    print(f"Probed day: {day.isoformat()}")
    print(json.dumps(garmin.probe_wellness(client, day), indent=2, ensure_ascii=False))
    return 0


def cmd_migrate(args) -> int:
    files = sorted(MIGRATIONS_DIR.glob("*.sql"))
    if args.only:
        files = [f for f in files if args.only in f.name]
    if not files:
        raise RuntimeError(f"No migrations found in {MIGRATIONS_DIR} (install with `pip install -e .`)")
    with db.connect() as conn:
        for f in files:
            print("applying", f.name)
            conn.execute(f.read_text(encoding="utf-8"))
            conn.commit()
    return 0


def cmd_genkey(_args) -> int:
    print(generate_key())
    return 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="filipides")
    sub = parser.add_subparsers(dest="cmd", required=True)

    sub.add_parser("login", help="First Garmin login (MFA) and store the session").set_defaults(fn=cmd_login)

    p = sub.add_parser("sync", help="Activities + wellness")
    p.add_argument("--days", type=int, default=None,
                   help="History of N days. Without it: incremental since the last activity")
    p.add_argument("--wellness-days", type=int, default=7)
    p.add_argument("--no-splits", action="store_true")
    p.add_argument("--force-splits", action="store_true",
                   help="Download laps, running dynamics and stamina again for every activity in the window")
    p.add_argument("--no-thresholds", action="store_true", help="Do not query the watch's thresholds and zones")
    p.add_argument("--no-wellness", action="store_true")
    p.set_defaults(fn=cmd_sync)

    sub.add_parser("thresholds", help="Lactate threshold, threshold power and zones according to the watch").set_defaults(fn=cmd_thresholds)

    p = sub.add_parser("log-session", help="Log a strength/HIIT session recorded without the watch (the time counts)")
    p.add_argument("--minutes", type=int, required=True)
    p.add_argument("--sport", choices=["strength", "hiit", "cardio"], default="strength")
    p.add_argument("--at", default=None, help="Start, local time 'YYYY-MM-DD HH:MM' (default: now)")
    p.add_argument("--name", default=None, help="For example: Body Pump")
    p.add_argument("--avg-hr", type=int, default=None)
    p.add_argument("--rpe", type=int, default=None, help="Perceived exertion 1-10")
    p.add_argument("--notes", default=None)
    p.set_defaults(fn=cmd_log_session)

    p = sub.add_parser("push-plan", help="Sync plans with the watch (Garmin Connect): push new ones and propagate changes")
    p.add_argument("--days", type=int, default=7, help="Plans from today to today+N days (default 7)")
    p.add_argument("--id", default=None, help="A specific plan; if already uploaded, it is updated even if unchanged")
    p.add_argument("--dry-run", action="store_true", help="Show what would be pushed, without touching Garmin")
    p.set_defaults(fn=cmd_push_plan)

    p = sub.add_parser("route", help="GPX routes: add, list, import from Garmin, export, push")
    rsub = p.add_subparsers(dest="route_cmd", required=True)
    r = rsub.add_parser("add", help="Store a GPX in the route library")
    r.add_argument("file")
    r.add_argument("--name", default=None, help="Name (defaults to the file name)")
    r.add_argument("--notes", default=None)
    rsub.add_parser("list", help="List the stored routes")
    rsub.add_parser("import-garmin", help="Fetch the routes (courses) you already have in Garmin Connect")
    r = rsub.add_parser("export", help="Export a route to a GPX file")
    r.add_argument("id")
    r.add_argument("out")
    r = rsub.add_parser("push", help="Upload a route to Garmin Connect without attaching it to a plan")
    r.add_argument("id")
    p.set_defaults(fn=cmd_route)

    p = sub.add_parser("export", help="Summary of the coach.* views (Markdown or JSON) to paste into a chat assistant")
    p.add_argument("--format", choices=("md", "json"), default="md")
    p.add_argument("--weeks", type=int, default=None, help="Weeks of weekly load to include (default 8)")
    p.add_argument("--out", default=None, help="Write to this file instead of the screen")
    p.set_defaults(fn=cmd_export)

    p = sub.add_parser("import-plan", help="Insert into planned_workouts the JSON plan an assistant returned")
    p.add_argument("file", help="JSON file, or - to read it from standard input")
    p.add_argument("--source", default="import",
                   help="Value for planned_workouts.created_by (e.g. chatgpt); default import")
    p.add_argument("--dry-run", action="store_true", help="Validate and show what would be inserted, writing nothing")
    p.set_defaults(fn=cmd_import_plan)

    p = sub.add_parser("wellness", help="Daily wellness only")
    p.add_argument("--days", type=int, default=7)
    p.set_defaults(fn=cmd_wellness)

    p = sub.add_parser("probe", help="Wellness diagnostics (structure only, no values)")
    p.add_argument("--back", type=int, default=1, help="Days back (1 = yesterday)")
    p.set_defaults(fn=cmd_probe)

    p = sub.add_parser("migrate", help="Apply migrations/*.sql")
    p.add_argument("--only", help="Only files whose name contains this text")
    p.set_defaults(fn=cmd_migrate)

    sub.add_parser("genkey", help="Generate an ENCRYPTION_KEY").set_defaults(fn=cmd_genkey)

    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
    try:
        return args.fn(args)
    except RuntimeError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("\nInterrupted. Whatever was already saved is kept; you can rerun the command.", file=sys.stderr)
        return 130


if __name__ == "__main__":
    sys.exit(main())
