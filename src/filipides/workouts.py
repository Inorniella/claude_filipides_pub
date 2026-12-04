"""Translate a `planned_workouts` plan into the Garmin Connect workout JSON.

Pure functions (no network or database) so they can be tested and the result reviewed
with `push-plan --dry-run` before uploading anything.

Format of `structure` (jsonb):

    {"steps": [
        {"type": "warmup", "duration_min": 15},
        {"type": "repeat", "times": 6, "steps": [
            {"type": "interval", "distance_m": 1000, "target_pace": "4:05-4:15"},
            {"type": "recovery", "duration_min": 2}
        ]},
        {"type": "cooldown", "duration_min": 10}
    ]}

Each step ends on ONE condition: `duration_min`, `duration_s`, `distance_m`, `distance_km`
or, if there is none, when the lap button is pressed. Optional target (one):
`target_pace` ("4:10" or "4:05-4:15", min/km), `target_hr_zone` (1-5), `target_hr` ("140-150", bpm).
Types: warmup, interval (or run/active), recovery, rest, cooldown, repeat, other.
"""
from __future__ import annotations

import hashlib
import json
import re
from typing import Any

# IDs from /workout-service/workout/types (the same ones garminconnect.workout uses).
SPORTS = {
    "running": {"sportTypeId": 1, "sportTypeKey": "running"},
    "cycling": {"sportTypeId": 2, "sportTypeKey": "cycling"},
}
UNSUPPORTED_SPORTS = {
    "swimming": "swimming needs pool length and strokes; not pushed yet",
    "strength": "strength needs exercises from Garmin's database; not pushed yet",
    "other": "sport 'other' has no workout type in Garmin",
}

STEP_TYPES = {
    "warmup": (1, "warmup", 1),
    "cooldown": (2, "cooldown", 2),
    "interval": (3, "interval", 3),
    "run": (3, "interval", 3),
    "active": (3, "interval", 3),
    "recovery": (4, "recovery", 4),
    "rest": (5, "rest", 5),
    "repeat": (6, "repeat", 6),
    "other": (7, "other", 7),
}

COND_LAP = {"conditionTypeId": 1, "conditionTypeKey": "lap.button", "displayOrder": 1, "displayable": True}
COND_TIME = {"conditionTypeId": 2, "conditionTypeKey": "time", "displayOrder": 2, "displayable": True}
COND_DISTANCE = {"conditionTypeId": 3, "conditionTypeKey": "distance", "displayOrder": 3, "displayable": True}
COND_ITERATIONS = {"conditionTypeId": 7, "conditionTypeKey": "iterations", "displayOrder": 7, "displayable": False}

NO_TARGET = {"workoutTargetTypeId": 1, "workoutTargetTypeKey": "no.target", "displayOrder": 1}
HR_ZONE = {"workoutTargetTypeId": 4, "workoutTargetTypeKey": "heart.rate.zone", "displayOrder": 4}
PACE_ZONE = {"workoutTargetTypeId": 6, "workoutTargetTypeKey": "pace.zone", "displayOrder": 6}

PACE_MARGIN_S = 5  # a single pace "4:10" is pushed as 4:05-4:15
DESCRIPTION_MAX = 500
ESTIMATE_PACE_S = 330  # 5:30/km, to estimate the duration of distance steps without a pace


class PlanError(ValueError):
    """The plan cannot be converted into a Garmin workout."""


def parse_pace(text: str) -> float:
    """'4:10' -> seconds per km."""
    m = re.fullmatch(r"\s*(\d{1,2}):([0-5]\d)\s*", str(text))
    if not m:
        raise PlanError(f"invalid pace: {text!r} (use m:ss, e.g. 4:10)")
    return int(m.group(1)) * 60 + int(m.group(2))


def pace_range_mps(text: str) -> tuple[float, float]:
    """'4:05-4:15' or '4:10' -> (slow, fast) in m/s, the order Garmin expects."""
    parts = [p for p in re.split(r"\s*[-–]\s*", str(text).strip()) if p]
    if len(parts) == 1:
        sec = parse_pace(parts[0])
        lo_sec, hi_sec = sec + PACE_MARGIN_S, sec - PACE_MARGIN_S
    elif len(parts) == 2:
        a, b = parse_pace(parts[0]), parse_pace(parts[1])
        lo_sec, hi_sec = max(a, b), min(a, b)
    else:
        raise PlanError(f"invalid pace range: {text!r}")
    if hi_sec <= 0:
        raise PlanError(f"pace too fast: {text!r}")
    return round(1000 / lo_sec, 4), round(1000 / hi_sec, 4)


def _end_condition(step: dict) -> tuple[dict, float | None, float]:
    """Return (condition, value, estimated seconds)."""
    if step.get("duration_min") is not None:
        sec = float(step["duration_min"]) * 60
        return COND_TIME, sec, sec
    if step.get("duration_s") is not None:
        sec = float(step["duration_s"])
        return COND_TIME, sec, sec
    if step.get("distance_km") is not None or step.get("distance_m") is not None:
        meters = float(step["distance_m"]) if step.get("distance_m") is not None else float(step["distance_km"]) * 1000
        sec_per_km = ESTIMATE_PACE_S
        if step.get("target_pace"):
            lo, hi = pace_range_mps(step["target_pace"])
            sec_per_km = 1000 / ((lo + hi) / 2)
        return COND_DISTANCE, meters, meters / 1000 * sec_per_km
    return COND_LAP, None, 0.0


def _target(step: dict) -> dict:
    given = [k for k in ("target_pace", "target_hr_zone", "target_hr") if step.get(k) is not None]
    if len(given) > 1:
        raise PlanError(f"a step accepts only one target, this one has {given}")
    if not given:
        return {"targetType": NO_TARGET}
    if step.get("target_pace") is not None:
        lo, hi = pace_range_mps(step["target_pace"])
        return {"targetType": PACE_ZONE, "targetValueOne": lo, "targetValueTwo": hi}
    if step.get("target_hr_zone") is not None:
        zone = int(step["target_hr_zone"])
        if not 1 <= zone <= 5:
            raise PlanError(f"HR zone outside 1-5: {zone}")
        return {"targetType": HR_ZONE, "zoneNumber": zone}
    m = re.fullmatch(r"\s*(\d{2,3})\s*[-–]\s*(\d{2,3})\s*", str(step["target_hr"]))
    if not m:
        raise PlanError(f"invalid target_hr: {step['target_hr']!r} (use '140-150')")
    a, b = sorted((int(m.group(1)), int(m.group(2))))
    return {"targetType": HR_ZONE, "targetValueOne": a, "targetValueTwo": b}


class _Builder:
    def __init__(self):
        self.order = 0
        self.seconds = 0.0

    def steps(self, steps: list, multiplier: int = 1) -> list[dict]:
        if not isinstance(steps, list) or not steps:
            raise PlanError("each list of steps needs at least one step")
        return [self.step(s, multiplier) for s in steps]

    def step(self, step: dict, multiplier: int) -> dict:
        if not isinstance(step, dict):
            raise PlanError(f"invalid step: {step!r}")
        kind = str(step.get("type", "interval")).lower()
        if kind not in STEP_TYPES:
            raise PlanError(f"unknown step type: {kind!r} (use {', '.join(sorted(STEP_TYPES))})")
        type_id, type_key, display = STEP_TYPES[kind]
        self.order += 1
        step_type = {"stepTypeId": type_id, "stepTypeKey": type_key, "displayOrder": display}

        if kind == "repeat":
            times = int(step.get("times") or 0)
            if times < 1:
                raise PlanError("a 'repeat' needs 'times' >= 1")
            order = self.order
            children = self.steps(step.get("steps"), multiplier * times)
            out = {"type": "RepeatGroupDTO", "stepOrder": order, "stepType": step_type,
                   "numberOfIterations": times, "workoutSteps": children,
                   "endCondition": COND_ITERATIONS, "endConditionValue": float(times),
                   "smartRepeat": False}
            if step.get("skip_last_recovery"):
                out["skipLastRestStep"] = True
            return out

        cond, value, est = _end_condition(step)
        self.seconds += est * multiplier
        out = {"type": "ExecutableStepDTO", "stepOrder": self.order, "stepType": step_type,
               "endCondition": cond, **_target(step)}
        if value is not None:
            out["endConditionValue"] = value
        if step.get("note"):
            out["description"] = str(step["note"])[:DESCRIPTION_MAX]
        return out


def _default_steps(plan: dict) -> list[dict]:
    """Without `structure`: a single step with the plan's overall target."""
    step: dict[str, Any] = {"type": "interval"}
    if plan.get("target_duration_min"):
        step["duration_min"] = plan["target_duration_min"]
    elif plan.get("target_distance_km"):
        step["distance_km"] = plan["target_distance_km"]
    return [step]


def unsupported_reason(plan: dict) -> str | None:
    """Reason why a plan is not pushed to the watch, or None if it can be pushed."""
    if plan.get("session_type") == "rest":
        return "rest day"
    sport = plan.get("sport") or "running"
    if sport in UNSUPPORTED_SPORTS:
        return UNSUPPORTED_SPORTS[sport]
    if sport not in SPORTS:
        return f"unknown sport: {sport}"
    return None


def build_garmin_workout(plan: dict) -> dict:
    """Plan (a planned_workouts row as a dict) -> JSON for `Garmin.upload_workout`."""
    reason = unsupported_reason(plan)
    if reason:
        raise PlanError(reason)
    sport = SPORTS[plan.get("sport") or "running"]
    structure = plan.get("structure") or {}
    if isinstance(structure, list):
        structure = {"steps": structure}
    steps = structure.get("steps") or _default_steps(plan)

    builder = _Builder()
    workout_steps = builder.steps(steps)

    description = (plan.get("description") or "").strip()
    marker = f"[filipides {plan['id']}]" if plan.get("id") else ""
    description = (description[: DESCRIPTION_MAX - len(marker) - 1] + "\n" + marker).strip()

    return {
        "workoutName": str(plan.get("title") or "Workout").strip(),
        "description": description,
        "sportType": sport,
        "estimatedDurationInSecs": int(round(builder.seconds)),
        "workoutSegments": [{"segmentOrder": 1, "sportType": sport, "workoutSteps": workout_steps}],
    }


def plan_fingerprint(plan: dict, workout: dict) -> str:
    """Fingerprint of what is pushed to Garmin: the built workout plus the date.

    If the plan changes (steps, title, description, route, date...) the fingerprint changes,
    and `push-plan` knows it has to update the watch. It is stored when pushing.
    """
    blob = json.dumps({"date": str(plan.get("planned_date")), "workout": workout},
                      sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()[:16]


def summarize(workout: dict) -> str:
    """Human-readable summary of an already built workout (for --dry-run)."""
    def fmt(steps, indent=0):
        lines = []
        for s in steps:
            pad = "  " * indent
            key = s["stepType"]["stepTypeKey"]
            if s["type"] == "RepeatGroupDTO":
                lines.append(f"{pad}{s['numberOfIterations']}x:")
                lines += fmt(s["workoutSteps"], indent + 1)
                continue
            cond = s["endCondition"]["conditionTypeKey"]
            val = s.get("endConditionValue")
            end = {"time": lambda v: f"{v / 60:g} min", "distance": lambda v: f"{v:g} m"}.get(
                cond, lambda v: "lap button")(val)
            tgt = ""
            tkey = s["targetType"]["workoutTargetTypeKey"]
            if tkey == "pace.zone":
                lo, hi = s["targetValueOne"], s["targetValueTwo"]
                mmss = lambda mps: f"{int(1000 / mps // 60)}:{int(round(1000 / mps % 60)):02d}"
                tgt = f" @ {mmss(lo)}-{mmss(hi)}/km"
            elif tkey == "heart.rate.zone":
                tgt = (f" @ Z{s['zoneNumber']}" if s.get("zoneNumber")
                       else f" @ {s['targetValueOne']:g}-{s['targetValueTwo']:g} bpm")
            lines.append(f"{pad}{key}: {end}{tgt}")
        return lines

    seg = workout["workoutSegments"][0]
    head = f"{workout['workoutName']} ({workout['sportType']['sportTypeKey']}, ~{workout['estimatedDurationInSecs'] // 60} min)"
    return "\n".join([head] + fmt(seg["workoutSteps"], 1))
