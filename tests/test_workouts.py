"""Translation of plans into Garmin workouts. No network or database."""
import pytest

from filipides.workouts import PlanError, build_garmin_workout, pace_range_mps, summarize, unsupported_reason

INTERVALS = {"id": "p1", "title": "6x1000", "sport": "running", "description": "Track intervals",
          "structure": {"steps": [
              {"type": "warmup", "duration_min": 15},
              {"type": "repeat", "times": 6, "steps": [
                  {"type": "interval", "distance_m": 1000, "target_pace": "4:05-4:15"},
                  {"type": "recovery", "duration_min": 2}]},
              {"type": "cooldown", "duration_min": 10, "target_hr_zone": 2}]}}


def _steps(w):
    return w["workoutSegments"][0]["workoutSteps"]


def test_intervals_structure():
    w = build_garmin_workout(INTERVALS)
    assert w["sportType"] == {"sportTypeId": 1, "sportTypeKey": "running"}
    warm, rep, cool = _steps(w)
    assert warm["endCondition"]["conditionTypeKey"] == "time" and warm["endConditionValue"] == 900
    assert rep["type"] == "RepeatGroupDTO" and rep["numberOfIterations"] == 6
    interval, recovery = rep["workoutSteps"]
    assert interval["endConditionValue"] == 1000 and interval["targetType"]["workoutTargetTypeKey"] == "pace.zone"
    assert interval["targetValueOne"] < interval["targetValueTwo"]  # slow < fast in m/s
    assert cool["zoneNumber"] == 2
    # unique, consecutive stepOrder, also inside the repeat
    assert [warm["stepOrder"], rep["stepOrder"], interval["stepOrder"], recovery["stepOrder"], cool["stepOrder"]] == [1, 2, 3, 4, 5]
    # 15 + 6 x (1 km a 4:10 + 2 min) + 10 ≈ 62 min
    assert 61 * 60 <= w["estimatedDurationInSecs"] <= 63 * 60
    assert w["description"].endswith("[filipides p1]")


def test_without_structure_uses_targets():
    w = build_garmin_workout({"title": "Easy run", "sport": "running", "target_duration_min": 50})
    (step,) = _steps(w)
    assert step["endCondition"]["conditionTypeKey"] == "time" and step["endConditionValue"] == 3000
    w = build_garmin_workout({"title": "Long run", "sport": "running", "target_distance_km": 18})
    assert _steps(w)[0]["endConditionValue"] == 18000
    w = build_garmin_workout({"title": "Free ride", "sport": "cycling"})
    assert _steps(w)[0]["endCondition"]["conditionTypeKey"] == "lap.button"
    assert w["sportType"]["sportTypeKey"] == "cycling"


def test_single_pace_gets_margin():
    lo, hi = pace_range_mps("4:10")
    assert round(1000 / lo) == 255 and round(1000 / hi) == 245


def test_custom_hr_and_list_structure():
    w = build_garmin_workout({"title": "Z2", "sport": "running",
                              "structure": [{"type": "run", "duration_min": 40, "target_hr": "150-140"}]})
    (s,) = _steps(w)
    assert (s["targetValueOne"], s["targetValueTwo"]) == (140, 150) and "zoneNumber" not in s


@pytest.mark.parametrize("plan, msg", [
    ({"title": "x", "sport": "swimming"}, "swimming"),
    ({"title": "x", "sport": "running", "session_type": "rest"}, "rest day"),
])
def test_unsupported(plan, msg):
    assert msg in unsupported_reason(plan)
    with pytest.raises(PlanError):
        build_garmin_workout(plan)


@pytest.mark.parametrize("step", [
    {"type": "sprint", "duration_min": 1},
    {"type": "interval", "duration_min": 1, "target_pace": "4:10", "target_hr_zone": 3},
    {"type": "interval", "target_pace": "fast"},
    {"type": "repeat", "times": 0, "steps": [{"duration_min": 1}]},
    {"type": "repeat", "times": 3, "steps": []},
    {"type": "interval", "target_hr_zone": 7},
])
def test_invalid_steps(step):
    with pytest.raises(PlanError):
        build_garmin_workout({"title": "x", "sport": "running", "structure": {"steps": [step]}})


def test_summary_is_readable():
    text = summarize(build_garmin_workout(INTERVALS))
    assert "6x:" in text and "1000 m @ 4:15-4:05/km" in text and "Z2" in text


def test_matches_garminconnect_typed_model():
    """The JSON passes the library's typed model validation (if pydantic is installed)."""
    model = pytest.importorskip("garminconnect.workout")
    pytest.importorskip("pydantic")
    w = build_garmin_workout(INTERVALS)
    typed = model.RunningWorkout(**w).to_dict()
    assert typed["workoutSegments"][0]["workoutSteps"][1]["numberOfIterations"] == 6


def test_plan_fingerprint_changes_with_content_and_date():
    import datetime as dt
    from filipides import workouts
    plan = {"id": "p1", "planned_date": dt.date(2026, 12, 2), "title": "Tempo", "sport": "running",
            "structure": {"steps": [{"type": "interval", "duration_min": 20}]}}
    base = workouts.plan_fingerprint(plan, workouts.build_garmin_workout(plan))
    assert base == workouts.plan_fingerprint(plan, workouts.build_garmin_workout(plan))  # stable

    moved = {**plan, "planned_date": dt.date(2026, 12, 3)}
    assert workouts.plan_fingerprint(moved, workouts.build_garmin_workout(moved)) != base  # the date counts

    longer = {**plan, "structure": {"steps": [{"type": "interval", "duration_min": 25}]}}
    assert workouts.plan_fingerprint(longer, workouts.build_garmin_workout(longer)) != base

    renamed = {**plan, "title": "Tempo largo"}
    assert workouts.plan_fingerprint(renamed, workouts.build_garmin_workout(renamed)) != base
