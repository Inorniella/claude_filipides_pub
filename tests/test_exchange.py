"""export / import-plan: validation and rendering. No network or database."""
import datetime as dt
import json
from decimal import Decimal

import pytest

from filipides.exchange import (PlanImportError, check_source, parse_plan, render_json, render_markdown,
                                _cell)

GOOD = {"workouts": [
    {"planned_date": "2026-12-15", "sport": "running", "session_type": "easy", "title": "Easy run",
     "description": "Conversational.", "target_duration_min": 45, "target_rpe": 3,
     "structure": {"steps": [{"type": "run", "duration_min": 45, "target_hr": "140-150"}]}},
    {"planned_date": "2026-12-17", "title": "6 x 1 km", "session_type": "intervals",
     "structure": {"steps": [
         {"type": "warmup", "duration_min": 15},
         {"type": "repeat", "times": 6, "steps": [
             {"type": "interval", "distance_m": 1000, "target_pace": "4:05-4:15"},
             {"type": "recovery", "duration_min": 2}]},
         {"type": "cooldown", "duration_min": 10}]}},
    {"planned_date": "2026-12-18", "sport": "strength", "title": "Gym", "target_duration_min": 50},
    {"planned_date": "2026-12-19", "session_type": "rest", "title": "Rest"},
]}


def test_parse_good_plan():
    rows = parse_plan(json.dumps(GOOD))
    assert [r["title"] for r in rows] == ["Easy run", "6 x 1 km", "Gym", "Rest"]
    assert rows[0]["planned_date"] == dt.date(2026, 12, 15)
    assert rows[1]["sport"] == "running"  # default
    assert rows[0]["target_rpe"] == 3


def test_accepts_bare_list_and_code_fence():
    text = "Here is your plan:\n```json\n" + json.dumps(GOOD["workouts"]) + "\n```\nGood luck!"
    assert len(parse_plan(text)) == 4


def test_invalid_json():
    with pytest.raises(PlanImportError, match="not valid JSON"):
        parse_plan("{not json")


def test_reports_every_problem_at_once():
    bad = {"workouts": [
        {"planned_date": "15/12/2026", "title": "A"},
        {"planned_date": "2026-12-16", "title": "B", "sport": "rowing", "target_rpe": 11},
        {"planned_date": "2026-12-17", "title": "C", "date": "2026-12-17"},
    ]}
    with pytest.raises(PlanImportError) as err:
        parse_plan(json.dumps(bad))
    text = "\n".join(err.value.problems)
    assert "workout 1: planned_date must be YYYY-MM-DD" in text
    assert "workout 2: sport must be one of" in text
    assert "target_rpe must be between 1 and 10" in text
    assert "workout 3: unknown field(s) ['date']" in text


def test_two_targets_in_one_step_are_rejected_like_push_plan():
    bad = {"workouts": [{"planned_date": "2026-12-15", "title": "Easy",
                         "structure": {"steps": [{"type": "run", "duration_min": 30,
                                                  "target_pace": "5:30", "target_hr": "140-150"}]}}]}
    with pytest.raises(PlanImportError, match="only one target"):
        parse_plan(json.dumps(bad))


def test_bad_pace_and_step_type_are_rejected():
    for step, msg in (({"type": "run", "duration_min": 5, "target_pace": "fast"}, "invalid pace"),
                      ({"type": "sprint", "duration_min": 5}, "unknown step type")):
        bad = [{"planned_date": "2026-12-15", "title": "X", "structure": {"steps": [step]}}]
        with pytest.raises(PlanImportError, match=msg):
            parse_plan(json.dumps(bad))


def test_non_pushable_sport_keeps_free_structure():
    rows = parse_plan(json.dumps([{"planned_date": "2026-12-18", "sport": "swimming", "title": "Swim",
                                   "structure": {"note": "free text"}}]))
    assert rows[0]["structure"] == {"note": "free text"}


def test_shoe_and_route_must_be_uuids():
    bad = [{"planned_date": "2026-12-15", "title": "X", "shoe_id": "my shoes"}]
    with pytest.raises(PlanImportError, match="shoe_id must be the UUID"):
        parse_plan(json.dumps(bad))
    ok = [{"planned_date": "2026-12-15", "title": "X", "shoe_id": "123e4567-e89b-12d3-a456-426614174000"}]
    assert parse_plan(json.dumps(ok))[0]["shoe_id"]


def test_empty_and_oversized():
    with pytest.raises(PlanImportError, match="non-empty"):
        parse_plan('{"workouts": []}')
    many = [{"planned_date": "2026-12-15", "title": f"T{i}"} for i in range(61)]
    with pytest.raises(PlanImportError, match="too many"):
        parse_plan(json.dumps(many))


def test_wrong_top_level():
    with pytest.raises(PlanImportError, match="top level"):
        parse_plan('{"plan": []}')


def test_check_source():
    assert check_source("chatgpt") == "chatgpt"
    for bad in ("", "Chat GPT", "x" * 21, "a;b"):
        with pytest.raises(PlanImportError):
            check_source(bad)


# ── export rendering ────────────────────────────────────────────────────────
DATA = {
    "weekly_load": [{"week_start": "2026-12-07", "sessions": 4, "km": 38.5, "hours": 3.75, "load_approx": None}],
    "athlete_thresholds": [{"calendar_date": "2026-12-01", "lthr_bpm": 168, "hr_zones": {"z1": [100, 120]}}],
    "routes": [],
}


def test_markdown_export():
    md = render_markdown(DATA, dt.date(2026, 12, 13))
    assert md.startswith("# Training data export (2026-12-13)")
    assert "do not assume or invent values" in md
    assert "| week_start | sessions | km | hours | load_approx |" in md
    assert "| 2026-12-07 | 4 | 38.5 | 3.75 |  |" in md  # None -> empty cell
    assert '```json\n{"calendar_date": "2026-12-01"' in md
    assert "## routes: " in md and "(no data)" in md
    assert "## plan_vs_actual" in md  # every section present even without data


def test_json_export_roundtrips():
    doc = json.loads(render_json(DATA, dt.date(2026, 12, 13)))
    assert doc["generated_on"] == "2026-12-13" and doc["sections"]["weekly_load"][0]["km"] == 38.5


def test_cell_formatting():
    assert _cell(None) == "" and _cell(True) == "yes" and _cell(5.0) == "5" and _cell(5.25) == "5.25"
    assert _cell("a|b\nc") == "a/b c"
    assert _cell(Decimal("1")) == "1"
