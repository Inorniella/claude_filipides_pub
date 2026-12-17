"""Garmin Connect client: token-based session, activities, splits and wellness.

The `normalize_*` and `parse_*` functions are pure (dict -> dict) so they can be tested
without network access. garminconnect endpoints return different JSON depending on the
device and firmware, so all parsing is defensive: a missing field is None, never an error.
"""
import json
import logging
import time
from datetime import date, datetime, timedelta

logger = logging.getLogger("filipides.garmin")

PAUSE = 0.5  # seconds between requests, to avoid hammering the unofficial API

# Strength and gym classes (Body Pump, HIIT...): no distance or pace, only time, heart rate and load.
STRENGTH_TYPES = {"strength_training", "hiit", "cardio_training", "indoor_cardio"}

ACTIVITY_TYPES = {
    "running", "trail_running", "treadmill_running",
    "cycling", "road_biking", "indoor_cycling", "virtual_ride",
    "gravel_cycling", "mountain_biking",
    "lap_swimming", "open_water_swimming", "swimming",
} | STRENGTH_TYPES


# ── Session ──────────────────────────────────────────────────────────────────
def login_interactive(email: str, password: str):
    """First login. Prompts for the MFA code on the console if Garmin requires it."""
    from garminconnect import Garmin

    client = Garmin(email, password, prompt_mfa=lambda: input("Garmin MFA code: ").strip())
    client.login()
    return client


def client_from_token(token_str: str):
    """Restore the session from the serialized token. Returns None if it is no longer valid."""
    from garminconnect import Garmin

    try:
        client = Garmin()
        client.login(token_str)
        client.get_user_summary(date.today().isoformat())  # minimal sanity check
        return client
    except Exception as exc:  # expired or revoked token
        logger.warning("The stored token is not usable (%s). Run `filipides login` again.", exc)
        return None


def dump_token(client) -> str:
    """Current token (it may have been refreshed during the session)."""
    return client.client.dumps()


# ── Parsing helpers ───────────────────────────────────────────────────────
def _dig(data, *path):
    for key in path:
        if isinstance(data, list):
            data = data[0] if data else None
        if not isinstance(data, dict):
            return None
        data = data.get(key)
    return data


def _int(value):
    return None if value is None else int(round(float(value)))


def _measure(value):
    """Garmin uses negative values (e.g. -1 for stress) to mean 'no measurement'."""
    if value is None:
        return None
    number = float(value)
    return None if number < 0 else number


def pace_from_speed(speed_m_s):
    if not speed_m_s:
        return 0.0
    return round(1000 / (speed_m_s * 60), 2)


def _pace_or_none(speed_m_s):
    """min/km from a speed in m/s; None if there is no data (pace_from_speed gives 0.0)."""
    speed = _num(speed_m_s)
    return pace_from_speed(speed) if speed else None


def _num(value):
    """float or None; ignores non-numeric values and the negative 'no measurement' ones."""
    try:
        return _measure(value)
    except (TypeError, ValueError):
        return None


def _first(data: dict, *keys):
    """First non-null value among several keys: Garmin names the same datum differently
    depending on the endpoint (summary, laps, detail) and the firmware."""
    for key in keys:
        if data.get(key) is not None:
            return data[key]
    return None


def _stride_m(value):
    """Garmin gives stride length in cm (122.4); we store it in metres (1.22)."""
    number = _num(value)
    if number is None:
        return None
    return round(number / 100 if number > 10 else number, 3)


def find_keys(obj, pattern: str, _depth: int = 0, containers: bool = False) -> dict:
    """Search at any depth for keys matching `pattern` (case-insensitive) and return
    {key: value}. Useful for data whose exact location is undocumented (stamina, for
    example). If a key repeats, the first one wins.
    By default only simple values are returned; with containers=True dicts and lists too."""
    import re

    found: dict = {}
    if _depth > 6:
        return found
    if isinstance(obj, dict):
        for key, value in obj.items():
            if re.search(pattern, str(key), re.IGNORECASE) and (
                    containers or not isinstance(value, (dict, list))):
                found.setdefault(key, value)
            for k, v in find_keys(value, pattern, _depth + 1, containers).items():
                found.setdefault(k, v)
    elif isinstance(obj, list):
        for item in obj[:50]:
            for k, v in find_keys(item, pattern, _depth + 1, containers).items():
                found.setdefault(k, v)
    return found


# ── Activities ─────────────────────────────────────────────────────────────
def normalize_activity(act: dict) -> dict:
    start = act.get("startTimeLocal")
    device = act.get("deviceId")
    sport = _dig(act, "activityType", "typeKey") or ""
    no_distance = sport in STRENGTH_TYPES  # distance and pace mean nothing in a strength class
    return {
        "source_id": str(act.get("activityId", "")),
        "source": "garmin",
        "start_time": datetime.fromisoformat(start[:19]) if start else datetime.utcnow(),
        "name": act.get("activityName", ""),
        "sport": sport,
        "distance_km": None if no_distance else round((act.get("distance") or 0) / 1000, 3),
        "duration_sec": int(act.get("duration") or 0),
        "avg_pace_min_km": None if no_distance else pace_from_speed(act.get("averageSpeed") or 0),
        "avg_hr": _int(act.get("averageHR")),
        "max_hr": _int(act.get("maxHR")),
        "calories": _int(act.get("calories")),
        "elevation_gain_m": act.get("elevationGain"),
        "avg_cadence": _int(act.get("averageRunningCadenceInStepsPerMinute")),
        "training_load": act.get("activityTrainingLoad"),
        "vo2max_estimate": act.get("vO2MaxValue"),
        "avg_temperature": act.get("averageTemperature"),
        "avg_power_watts": _int(act.get("avgPower")),
        "max_power_watts": _int(act.get("maxPower")),
        "norm_power_watts": _int(act.get("normPower")),
        "avg_ground_contact_ms": _num(act.get("avgGroundContactTime")),
        "avg_vertical_oscillation_cm": _num(act.get("avgVerticalOscillation")),
        "avg_vertical_ratio_pct": _num(act.get("avgVerticalRatio")),
        "avg_stride_length_m": _stride_m(act.get("avgStrideLength")),
        "avg_gct_balance_pct": _num(_first(act, "avgGroundContactBalance", "groundContactBalanceLeft")),
        "device_id": str(device) if device is not None else None,
        "avg_gap_pace_min_km": _pace_or_none(act.get("avgGradeAdjustedSpeed")),
        "avg_swolf": act.get("avgStrokes"),
        "raw_json": json.dumps(act, ensure_ascii=False),
    }


def parse_splits(detail: dict) -> list[dict]:
    splits = []
    laps = (detail or {}).get("lapDTOs") or (detail or {}).get("laps") or []
    for i, lap in enumerate(laps):
        dist = lap.get("distance") or 0
        if dist < 100:
            continue
        splits.append({
            "km": i + 1,
            "distance_m": round(dist, 1),
            "duration_sec": round(lap.get("duration") or 0, 1),
            "pace_min_km": pace_from_speed(lap.get("averageSpeed") or 0),
            "avg_hr": _int(lap.get("averageHR") or lap.get("avgHr")),
            "max_hr": _int(lap.get("maxHR") or lap.get("maxHr")),
            "avg_cadence": _int(lap.get("averageRunCadence")),
            "elevation_gain_m": lap.get("elevationGain"),
            "elevation_loss_m": lap.get("elevationLoss"),
            "temperature": lap.get("averageTemperature"),
            # In laps Garmin calls it `averagePower` (not `avgPower`, which is the activity
            # summary name): with the wrong name everything came out empty.
            "power_watts": _int(_first(lap, "averagePower", "avgPower")),
            "max_power_watts": _int(_first(lap, "maxPower")),
            "norm_power_watts": _int(_first(lap, "normalizedPower", "normPower")),
            "ground_contact_ms": _num(_first(lap, "groundContactTime", "avgGroundContactTime")),
            "vertical_oscillation_cm": _num(_first(lap, "verticalOscillation", "avgVerticalOscillation")),
            "vertical_ratio_pct": _num(_first(lap, "verticalRatio", "avgVerticalRatio")),
            "stride_length_m": _stride_m(_first(lap, "strideLength", "avgStrideLength")),
            "gct_balance_pct": _num(_first(lap, "groundContactBalanceLeft", "avgGroundContactBalance")),
            "gap_pace_min_km": _pace_or_none(lap.get("avgGradeAdjustedSpeed")),
        })
    return splits


def parse_impact_load(detail: dict):
    """Impact load of the activity (`impactLoad` in the detail summary). Garmin does not
    document its scale: it is only useful to compare between your own runs."""
    found = find_keys(detail, r"^impactLoad$")
    return _num(next(iter(found.values()), None))


def parse_stamina(detail: dict) -> dict:
    """Stamina (start, end, minimum) from the `get_activity` response.

    We do not know at which level Garmin puts it, so it is searched by name at any depth:
    begin/end/min + 'stamina'. Anything not found stays None; the raw response is stored
    in `activities.detail_json` so it can be checked and re-parsed.
    """
    keys = find_keys(detail, r"stamina")
    out = {"stamina_start": None, "stamina_end": None, "stamina_min": None}
    for key, value in keys.items():
        low = key.lower()
        number = _num(value)
        if number is None:
            continue
        if "begin" in low or "start" in low:
            out["stamina_start"] = _int(number)
        elif "end" in low:
            out["stamina_end"] = _int(number)
        elif "min" in low:
            out["stamina_min"] = _int(number)
    return out


def fetch_activities(client, from_date: str, limit: int = 1000) -> list[dict]:
    raw = client.get_activities_by_date(
        startdate=from_date, enddate=date.today().isoformat(), activitytype=None
    )
    out = []
    for act in raw:
        if _dig(act, "activityType", "typeKey") not in ACTIVITY_TYPES:
            continue
        out.append(normalize_activity(act))
        if len(out) >= limit:
            break
    return out


def fetch_splits(client, source_id: str) -> list[dict]:
    return fetch_activity_extras(client, source_id)["splits"]


def fetch_activity_extras(client, source_id: str) -> dict:
    """Laps (with power and running dynamics) and detail (stamina) of an activity.

    Returns {"splits", "splits_raw", "detail", "impact_load", "stamina"}. Each call fails
    separately: if the detail does not arrive, the laps are still saved. A fatal failure
    (authentication or rate limit) is propagated, because continuing only makes things worse.
    """
    out = {"splits": [], "splits_raw": None, "detail": None, "impact_load": None,
           "stamina": {"stamina_start": None, "stamina_end": None, "stamina_min": None}}
    time.sleep(PAUSE)
    try:
        raw = client.get_activity_splits(source_id)
        out["splits_raw"] = raw
        out["splits"] = parse_splits(raw)
        if not out["splits"]:
            out["splits"] = parse_splits(client.get_activity_details(source_id))
    except Exception as exc:
        if _is_fatal(exc):
            raise
        logger.warning("Splits not available for %s: %s", source_id, exc)
    time.sleep(PAUSE)
    try:
        out["detail"] = client.get_activity(source_id)
        out["stamina"] = parse_stamina(out["detail"])
        out["impact_load"] = parse_impact_load(out["detail"])
    except Exception as exc:
        if _is_fatal(exc):
            raise
        logger.warning("Detail not available for %s: %s", source_id, exc)
    return out


# ── Daily wellness ────────────────────────────────────────────────────────
def parse_wellness(sleep: dict | None, hrv: dict | None, summary: dict | None,
                   readiness) -> dict:
    """Combine the four Garmin responses into one wellness_log row."""
    sleep_seconds = _dig(sleep, "dailySleepDTO", "sleepTimeSeconds")
    hrv_ms = _dig(hrv, "hrvSummary", "lastNightAvg")
    if hrv_ms is None:
        hrv_ms = _dig(sleep, "avgOvernightHrv")
    rhr = _dig(summary, "restingHeartRate")
    if rhr is None:
        rhr = _dig(sleep, "restingHeartRate")
    hrv_ms = _measure(hrv_ms)
    return {
        "hrv_ms": hrv_ms if hrv_ms else None,
        "sleep_hours": round(sleep_seconds / 3600, 2) if sleep_seconds and sleep_seconds > 0 else None,
        "sleep_score": _int(_measure(_dig(sleep, "dailySleepDTO", "sleepScores", "overall", "value"))),
        "rhr_bpm": _int(_measure(rhr)),
        "body_battery_max": _int(_measure(_dig(summary, "bodyBatteryHighestValue"))),
        "body_battery_min": _int(_measure(_dig(summary, "bodyBatteryLowestValue"))),
        "stress_avg": _int(_measure(_dig(summary, "averageStressLevel"))),
        "training_readiness": _int(_measure(_dig(readiness, "score"))),
    }


def fetch_wellness_day(client, day: date) -> tuple[dict, dict]:
    """Return (values, raw). Each endpoint fails separately without taking down the day."""
    iso = day.isoformat()
    calls = {
        "sleep": client.get_sleep_data,
        "hrv": client.get_hrv_data,
        "summary": client.get_user_summary,
        "readiness": client.get_training_readiness,
    }
    raw = {}
    for name, fn in calls.items():
        time.sleep(PAUSE)
        try:
            raw[name] = fn(iso)
        except Exception as exc:
            if _is_fatal(exc):
                raise
            logger.warning("Garmin %s %s failed: %s: %s", name, iso, type(exc).__name__, str(exc)[:160])
            raw[name] = None
    values = parse_wellness(raw["sleep"], raw["hrv"], raw["summary"], raw["readiness"])
    return values, raw


# ── Thresholds and zones computed by the watch ──────────────────────────────
def _find_first(obj, *names):
    """Value of the first key matching one of those names (exact, case-insensitive),
    searching at any depth."""
    wanted = {n.lower() for n in names}
    for key, value in find_keys(obj, "|".join(f"^{n}$" for n in names), containers=True).items():
        if key.lower() in wanted and value is not None:
            return value
    return None


def _pick_hr_zone_profile(zones) -> dict | None:
    """From the list of HR zone profiles, the running one; if none, the generic one."""
    if isinstance(zones, dict):
        zones = [zones]
    if not isinstance(zones, list):
        return None
    profiles = [z for z in zones if isinstance(z, dict)]
    for wanted in ("RUNNING", "DEFAULT"):
        for z in profiles:
            if str(z.get("sport") or z.get("sportKey") or "").upper() == wanted:
                return z
    return profiles[0] if profiles else None


def _as_date(value):
    try:
        return date.fromisoformat(str(value)[:10]) if value else None
    except ValueError:
        return None


def _lt_pace(speed_raw):
    """Garmin gives the threshold speed in decametres/s (0.35 = 3.5 m/s); in case some
    firmware gave it in m/s, a value >= 1.5 is taken as is (nobody runs their threshold at 1.5 m/s)."""
    speed = _num(speed_raw)
    if not speed:
        return None
    ms = speed * 10 if speed < 1.5 else speed
    return round(1000 / (ms * 60), 2)


def parse_thresholds(raw: dict) -> dict:
    """Lactate threshold, threshold power, max HR, VO2max and zones, from Garmin's raw
    responses. Defensive: anything not found stays None."""
    lactate = raw.get("lactate") or {}
    sph = lactate.get("speed_and_heart_rate") if isinstance(lactate, dict) else None
    sph = sph if isinstance(sph, dict) else {}
    profile_data = _find_first(raw.get("user_profile"), "userData") or {}
    profile_data = profile_data if isinstance(profile_data, dict) else {}
    hr_profile = _pick_hr_zone_profile(raw.get("hr_zones"))

    lthr = _first(sph, "heartRate") or (hr_profile or {}).get("lactateThresholdHeartRateUsed") \
        or profile_data.get("lactateThresholdHeartRate")
    speed = _first(sph, "speed") or profile_data.get("lactateThresholdSpeed")
    running_ftp = _find_first(lactate.get("power") if isinstance(lactate, dict) else None,
                              "functionalThresholdPower", "ftp") \
        or profile_data.get("functionalThresholdPower")
    cycling_ftp = _find_first(raw.get("cycling_ftp"), "functionalThresholdPower", "ftp")
    max_metrics = raw.get("max_metrics") if isinstance(raw.get("max_metrics"), dict) else {}

    def vo2(section):
        data = max_metrics.get(section)
        return _num(_first(data, "vo2MaxPreciseValue", "vo2MaxValue")) if isinstance(data, dict) else None

    return {
        "calendar_date": _as_date(sph.get("calendarDate")),
        "lthr_bpm": _int(lthr) if lthr is not None else None,
        "lt_speed_raw": _num(speed),
        "lt_pace_min_km": _lt_pace(speed),
        "running_ftp_w": _int(running_ftp) if running_ftp is not None else None,
        "cycling_ftp_w": _int(cycling_ftp) if cycling_ftp is not None else None,
        "max_hr_bpm": _int((hr_profile or {}).get("maxHeartRateUsed")) if (hr_profile or {}).get("maxHeartRateUsed") else None,
        "rhr_bpm": _int((hr_profile or {}).get("restingHeartRateUsed")) if (hr_profile or {}).get("restingHeartRateUsed") else None,
        "vo2max_running": vo2("generic"),
        "vo2max_cycling": vo2("cycling"),
        "hr_zones": hr_profile,
        "power_zones": raw.get("power_zones"),
    }


# Which changes count as "the watch recalculated something". VO2max and resting HR change
# almost daily and are already stored in other tables, so they do not open a new row.
_FINGERPRINT_KEYS = ("lthr_bpm", "lt_speed_raw", "running_ftp_w", "cycling_ftp_w", "max_hr_bpm",
                     "hr_zones", "power_zones")


def threshold_fingerprint(values: dict) -> str:
    import hashlib

    payload = json.dumps({k: values.get(k) for k in _FINGERPRINT_KEYS}, sort_keys=True, default=str)
    return hashlib.sha1(payload.encode()).hexdigest()[:16]


def fetch_thresholds(client) -> tuple[dict, dict]:
    """Return (values, raw). Each endpoint fails separately without taking down the rest."""
    calls = {
        "lactate": ("get_lactate_threshold", {"latest": True}),
        "hr_zones": ("get_heart_rate_zones", {}),
        "power_zones": ("get_power_zones_for_sport", {"sport": "running"}),
        "max_metrics": ("get_max_metrics_latest", {}),
        "cycling_ftp": ("get_cycling_ftp", {}),
        "user_profile": ("get_user_profile", {}),
    }
    raw = {}
    for name, (method, kwargs) in calls.items():
        fn = getattr(client, method, None)
        if fn is None:  # garminconnect version without that endpoint
            raw[name] = None
            continue
        time.sleep(PAUSE)
        try:
            raw[name] = fn(**kwargs)
        except Exception as exc:
            if _is_fatal(exc):
                raise
            logger.warning("Garmin %s failed: %s: %s", name, type(exc).__name__, str(exc)[:160])
            raw[name] = None
    return parse_thresholds(raw), raw


def _is_fatal(exc: Exception) -> bool:
    """Authentication or rate limit: continuing to call only makes things worse."""
    from garminconnect import GarminConnectAuthenticationError, GarminConnectTooManyRequestsError

    return isinstance(exc, (GarminConnectAuthenticationError, GarminConnectTooManyRequestsError))


def daterange(days: int):
    today = date.today()
    for offset in range(days - 1, -1, -1):
        yield today - timedelta(days=offset)


# ── Diagnostics ─────────────────────────────────────────────────────────────
def describe_shape(obj, depth: int = 2):
    """Shape of a Garmin response (keys and types), without any values."""
    if obj is None:
        return "None"
    if isinstance(obj, dict):
        if depth <= 0:
            return f"dict[{len(obj)} keys]"
        return {k: describe_shape(v, depth - 1) for k, v in obj.items()}
    if isinstance(obj, list):
        if not obj:
            return "list[0]"
        return [f"list[{len(obj)}]", describe_shape(obj[0], depth - 1)]
    return type(obj).__name__


def probe_wellness(client, day: date) -> dict:
    """Call each wellness endpoint and summarize what it returned, without exposing values."""
    iso = day.isoformat()
    calls = {
        "sleep": client.get_sleep_data,
        "hrv": client.get_hrv_data,
        "summary": client.get_user_summary,
        "readiness": client.get_training_readiness,
    }
    raw, report = {}, {}
    for name, fn in calls.items():
        time.sleep(PAUSE)
        try:
            raw[name] = fn(iso)
            report[name] = {"ok": True, "shape": describe_shape(raw[name])}
        except Exception as exc:
            raw[name] = None
            report[name] = {"ok": False, "error": f"{type(exc).__name__}: {str(exc)[:200]}"}
    parsed = parse_wellness(raw["sleep"], raw["hrv"], raw["summary"], raw["readiness"])
    report["parsed_has_value"] = {k: v is not None for k, v in parsed.items()}
    return report
