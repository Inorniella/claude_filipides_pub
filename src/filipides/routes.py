"""GPX routes: store them in Supabase, fetch them from Garmin, export them and upload them as courses."""
from __future__ import annotations

import logging
import re
import tempfile
from pathlib import Path

from . import db
from .gpx import GpxError, parse_gpx

logger = logging.getLogger("filipides.routes")


def route_from_gpx(content: str, name: str | None = None, source: str = "gpx_file",
                   notes: str | None = None, garmin_course_id: str | None = None) -> dict:
    """GPX -> routes row with distance, elevation and start point computed."""
    summary = parse_gpx(content)
    return {
        "name": (name or summary.name or "Unnamed route").strip(),
        "source": source,
        "gpx": content,
        "distance_km": summary.distance_km,
        "elevation_gain_m": summary.elevation_gain_m,
        "elevation_loss_m": summary.elevation_loss_m,
        "points": summary.points,
        "start_lat": summary.start_lat,
        "start_lon": summary.start_lon,
        "garmin_course_id": garmin_course_id,
        "notes": notes,
    }


def add_route_file(path: str, name: str | None = None, notes: str | None = None) -> dict:
    content = Path(path).read_text(encoding="utf-8")
    route = route_from_gpx(content, name=name or Path(path).stem, notes=notes)
    with db.connect() as conn:
        route["id"] = db.insert_route(conn, db.resolve_user_id(conn), route)
    return {k: route[k] for k in ("id", "name", "distance_km", "elevation_gain_m", "points")}


def export_route(route_id: str, out_path: str) -> str:
    with db.connect() as conn:
        route = db.get_route(conn, db.resolve_user_id(conn), route_id)
    if not route:
        raise RuntimeError(f"Route {route_id} does not exist")
    Path(out_path).write_text(route["gpx"], encoding="utf-8")
    return out_path


def _course_id(obj) -> str | None:
    if isinstance(obj, dict):
        value = obj.get("courseId") or obj.get("id")
        return str(value) if value else None
    return None


def upload_course(client, name: str, gpx: str) -> str:
    """Upload a GPX to Garmin Connect as a course and return its ID.

    Garmin may return the route already saved (with courseId) or only converted, not
    saved; in that case it is saved with create_course.
    """
    safe = re.sub(r"[^\w\-]+", "_", name, flags=re.UNICODE).strip("_")[:60] or "route"
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / f"{safe}.gpx"
        path.write_text(gpx, encoding="utf-8")
        imported = client.import_course(str(path))
    course_id = _course_id(imported)
    if course_id:
        return course_id
    if not isinstance(imported, dict) or not imported:
        raise RuntimeError(f"Garmin did not return the imported route: {str(imported)[:200]}")
    imported.setdefault("courseName", name)
    created = client.create_course(imported)
    course_id = _course_id(created)
    if not course_id:
        raise RuntimeError(f"Garmin did not return a courseId when saving the route: {str(created)[:200]}")
    return course_id


def ensure_course(client, route_id: str, name: str, gpx: str | None = None,
                  course_id: str | None = None) -> tuple[str, bool]:
    """Return (course_id, uploaded_now). Uploads the route only if it is not in Garmin yet."""
    if course_id:
        return course_id, False
    if gpx is None:
        with db.connect() as conn:
            route = db.get_route(conn, db.resolve_user_id(conn), route_id)
        gpx = route["gpx"]
    new_id = upload_course(client, name, gpx)
    with db.connect() as conn:  # store immediately: rerunning does not upload it again
        db.set_route_course_id(conn, route_id, new_id)
    return new_id, True


def push_route(route_id: str) -> dict:
    """Upload a route to Garmin without attaching it to any plan."""
    from .sync import _client_for, _persist_refreshed_token

    with db.connect() as conn:
        user_id = db.resolve_user_id(conn)
        route = db.get_route(conn, user_id, route_id)
        if not route:
            raise RuntimeError(f"Route {route_id} does not exist")
        client = _client_for(conn, user_id)
    try:
        course_id, uploaded = ensure_course(client, route["id"], route["name"], route["gpx"],
                                            route["garmin_course_id"])
    finally:
        _persist_refreshed_token(user_id, client)
    return {"route": route["name"], "garmin_course_id": course_id, "uploaded": uploaded}


def import_garmin_courses() -> dict:
    """Bring into the library the routes you already have in Garmin Connect (only the missing ones)."""
    from .sync import _client_for, _persist_refreshed_token

    with db.connect() as conn:
        user_id = db.resolve_user_id(conn)
        known = db.garmin_course_ids(conn, user_id)
        client = _client_for(conn, user_id)
    result = {"found": 0, "imported": 0, "already": 0, "failed": 0, "details": []}
    try:
        courses = client.get_courses() or []
        if isinstance(courses, dict):  # some versions return {"coursesForUser": [...]}
            courses = courses.get("coursesForUser") or courses.get("courses") or []
        result["found"] = len(courses)
        for course in courses:
            course_id = _course_id(course)
            name = course.get("courseName") or f"Garmin {course_id}"
            if not course_id:
                continue
            if course_id in known:
                result["already"] += 1
                continue
            try:
                raw = client.download_course(course_id, fmt="gpx")
                gpx = raw.decode("utf-8") if isinstance(raw, bytes) else str(raw)
                route = route_from_gpx(gpx, name=name, source="garmin", garmin_course_id=course_id)
                with db.connect() as conn:
                    db.insert_route(conn, user_id, route)
                result["imported"] += 1
                result["details"].append(f"imported  {name} ({route['distance_km']:.1f} km)")
            except (GpxError, Exception) as exc:  # one broken route does not stop the others
                result["failed"] += 1
                result["details"].append(f"error     {name}: {str(exc)[:200]}")
    finally:
        _persist_refreshed_token(user_id, client)
    return result
