from filipides import garmin


def test_normalize_activity_basic():
    act = {
        "activityId": 123, "activityName": "Mountain Trail", "startTimeLocal": "2026-10-04 09:15:00",
        "activityType": {"typeKey": "trail_running"}, "distance": 21500.0, "duration": 7200.4,
        "averageSpeed": 2.986, "averageHR": 151.6, "maxHR": 178, "elevationGain": 940.0,
        "activityTrainingLoad": 210.5,
    }
    n = garmin.normalize_activity(act)
    assert n["source_id"] == "123" and n["sport"] == "trail_running"
    assert n["distance_km"] == 21.5 and n["duration_sec"] == 7200
    assert n["avg_hr"] == 152 and n["avg_pace_min_km"] == 5.58
    assert n["start_time"].year == 2026


def test_parse_splits_skips_short_laps():
    detail = {"lapDTOs": [{"distance": 1000, "duration": 300, "averageSpeed": 1000 / 300},
                          {"distance": 40, "duration": 20}]}
    s = garmin.parse_splits(detail)
    assert len(s) == 1 and s[0]["pace_min_km"] == 5.0


def test_parse_wellness_full():
    sleep = {"dailySleepDTO": {"sleepTimeSeconds": 27000, "sleepScores": {"overall": {"value": 82}}},
             "restingHeartRate": 49}
    hrv = {"hrvSummary": {"lastNightAvg": 61}}
    summary = {"restingHeartRate": 47, "bodyBatteryHighestValue": 92, "bodyBatteryLowestValue": 18,
               "averageStressLevel": 27}
    readiness = [{"score": 73}]
    w = garmin.parse_wellness(sleep, hrv, summary, readiness)
    assert w == {"hrv_ms": 61.0, "sleep_hours": 7.5, "sleep_score": 82, "rhr_bpm": 47,
                 "body_battery_max": 92, "body_battery_min": 18, "stress_avg": 27,
                 "training_readiness": 73}


def test_parse_wellness_missing_everything():
    w = garmin.parse_wellness(None, None, None, [])
    assert all(v is None for v in w.values())


def test_parse_wellness_fallbacks():
    # HRV without summary -> sleep's avgOvernightHrv; resting HR without summary -> the sleep one
    w = garmin.parse_wellness({"avgOvernightHrv": 58.4, "restingHeartRate": 50}, None, {}, None)
    assert w["hrv_ms"] == 58.4 and w["rhr_bpm"] == 50


def test_describe_shape_hides_values():
    shape = garmin.describe_shape({"a": 5, "b": {"c": "secret"}, "d": [1, 2], "e": None})
    assert shape == {"a": "int", "b": {"c": "str"}, "d": ["list[2]", "int"], "e": "None"}


def test_probe_reports_errors_and_shapes():
    from datetime import date

    class Fake:
        def get_sleep_data(self, d): return {"dailySleepDTO": {"sleepTimeSeconds": 25000}}
        def get_hrv_data(self, d): raise RuntimeError("boom")
        def get_user_summary(self, d): return {}
        def get_training_readiness(self, d): return []

    garmin.PAUSE = 0
    r = garmin.probe_wellness(Fake(), date(2026, 11, 8))
    assert r["sleep"]["ok"] and not r["hrv"]["ok"] and "boom" in r["hrv"]["error"]
    assert r["parsed_has_value"]["sleep_hours"] is True
    assert r["parsed_has_value"]["hrv_ms"] is False


def test_parse_wellness_negative_means_no_data():
    # Garmin returns -1 for stress (and sometimes other fields) when there is no measurement
    w = garmin.parse_wellness({}, {}, {"averageStressLevel": -1, "restingHeartRate": -1,
                                       "bodyBatteryHighestValue": -1}, [{"score": -1}])
    assert all(v is None for v in w.values())


def test_parse_wellness_keeps_zero_battery():
    w = garmin.parse_wellness({}, {}, {"bodyBatteryLowestValue": 0, "averageStressLevel": 0}, [])
    assert w["body_battery_min"] == 0 and w["stress_avg"] == 0


# ── Newer watches: power, running dynamics, stamina and thresholds ──────────
def test_normalize_activity_running_dynamics():
    act = {"activityId": 9, "startTimeLocal": "2026-11-02 10:30:00", "activityType": {"typeKey": "running"},
           "distance": 9311, "duration": 2674, "avgPower": 363.0, "maxPower": 597.0, "normPower": 374.0,
           "avgGroundContactTime": 254.6000061, "avgVerticalOscillation": 9.3, "avgVerticalRatio": 7.69,
           "avgStrideLength": 122.39, "deviceId": 1234567890}
    n = garmin.normalize_activity(act)
    assert (n["avg_power_watts"], n["max_power_watts"], n["norm_power_watts"]) == (363, 597, 374)
    assert n["avg_ground_contact_ms"] == 254.6000061 and n["avg_vertical_oscillation_cm"] == 9.3
    assert n["avg_vertical_ratio_pct"] == 7.69 and n["avg_stride_length_m"] == 1.224
    assert n["avg_gct_balance_pct"] is None and n["device_id"] == "1234567890"


def test_normalize_activity_old_watch_has_no_dynamics():
    n = garmin.normalize_activity({"activityId": 1, "startTimeLocal": "2026-10-05 10:00:00",
                                   "activityType": {"typeKey": "running"}, "avgStrideLength": 116.4})
    assert n["avg_power_watts"] is None and n["max_power_watts"] is None
    assert n["avg_ground_contact_ms"] is None and n["avg_stride_length_m"] == 1.164


def test_parse_splits_reads_lap_power_and_dynamics():
    # In laps Garmin calls it averagePower (not avgPower): with avgPower everything came out empty.
    detail = {"lapDTOs": [{"distance": 1000, "duration": 240, "averageSpeed": 1000 / 240,
                           "averagePower": 391.4, "maxPower": 520, "normalizedPower": 395,
                           "groundContactTime": 238.5, "verticalOscillation": 9.1, "verticalRatio": 7.4,
                           "strideLength": 131.0, "groundContactBalanceLeft": 50.4}]}
    s = garmin.parse_splits(detail)[0]
    assert s["power_watts"] == 391 and s["max_power_watts"] == 520 and s["norm_power_watts"] == 395
    assert s["ground_contact_ms"] == 238.5 and s["vertical_oscillation_cm"] == 9.1
    assert s["vertical_ratio_pct"] == 7.4 and s["stride_length_m"] == 1.31 and s["gct_balance_pct"] == 50.4


def test_parse_splits_accepts_summary_style_names_and_missing_dynamics():
    s = garmin.parse_splits({"lapDTOs": [{"distance": 1000, "duration": 300, "avgPower": 300}]})[0]
    assert s["power_watts"] == 300 and s["ground_contact_ms"] is None and s["gct_balance_pct"] is None


def test_parse_stamina_finds_keys_at_any_depth():
    detail = {"activityId": 1, "summaryDTO": {"beginPotentialStamina": 100, "endPotentialStamina": 62,
                                             "minAvailableStamina": 55.4, "averageHR": 150}}
    assert garmin.parse_stamina(detail) == {"stamina_start": 100, "stamina_end": 62, "stamina_min": 55}


def test_parse_stamina_absent_is_none():
    assert garmin.parse_stamina({"summaryDTO": {"averageHR": 150}}) == \
        {"stamina_start": None, "stamina_end": None, "stamina_min": None}
    assert garmin.parse_stamina(None) == {"stamina_start": None, "stamina_end": None, "stamina_min": None}


def test_fetch_activity_extras_survives_partial_failure():
    class Fake:
        def get_activity_splits(self, i): return {"lapDTOs": [{"distance": 1000, "duration": 300, "averagePower": 350}]}
        def get_activity(self, i): raise RuntimeError("boom")

    garmin.PAUSE = 0
    out = garmin.fetch_activity_extras(Fake(), "1")
    assert out["splits"][0]["power_watts"] == 350 and out["detail"] is None
    assert out["stamina"]["stamina_end"] is None


def test_fetch_activity_extras_propagates_fatal_errors():
    import pytest
    from garminconnect import GarminConnectTooManyRequestsError

    class Fake:
        def get_activity_splits(self, i): raise GarminConnectTooManyRequestsError("429")

    garmin.PAUSE = 0
    with pytest.raises(GarminConnectTooManyRequestsError):
        garmin.fetch_activity_extras(Fake(), "1")


THRESHOLD_RAW = {
    "lactate": {"speed_and_heart_rate": {"calendarDate": "2026-11-03", "speed": 0.35, "heartRate": 165},
                "power": {"functionalThresholdPower": 300, "weight": 68.0}},
    "hr_zones": [{"sport": "DEFAULT", "maxHeartRateUsed": 186, "restingHeartRateUsed": 55},
                 {"sport": "RUNNING", "maxHeartRateUsed": 188, "restingHeartRateUsed": 52,
                  "lactateThresholdHeartRateUsed": 165, "zone1Floor": 115, "zone2Floor": 134}],
    "power_zones": {"sport": "RUNNING", "zone1Floor": 0, "zone2Floor": 250},
    "max_metrics": {"generic": {"vo2MaxPreciseValue": 52.1}, "cycling": {"vo2MaxValue": 48}},
    "cycling_ftp": {"functionalThresholdPower": 210},
    "user_profile": {"userData": {"lactateThresholdHeartRate": 160}},
}


def test_parse_thresholds_full():
    t = garmin.parse_thresholds(THRESHOLD_RAW)
    assert t["lthr_bpm"] == 165 and t["lt_speed_raw"] == 0.35 and t["lt_pace_min_km"] == 4.76
    assert t["running_ftp_w"] == 300 and t["cycling_ftp_w"] == 210
    assert t["max_hr_bpm"] == 188 and t["rhr_bpm"] == 52           # RUNNING profile, not DEFAULT
    assert t["vo2max_running"] == 52.1 and t["vo2max_cycling"] == 48.0
    assert str(t["calendar_date"]) == "2026-11-03" and t["hr_zones"]["zone2Floor"] == 134


def test_parse_thresholds_falls_back_to_profile_and_handles_empty():
    only_profile = garmin.parse_thresholds({"user_profile": {"userData": {
        "lactateThresholdHeartRate": 160, "lactateThresholdSpeed": 0.33}}})
    assert only_profile["lthr_bpm"] == 160 and only_profile["lt_pace_min_km"] == 5.05
    empty = garmin.parse_thresholds({})
    assert all(v is None for v in empty.values())


def test_lt_pace_accepts_ms_or_decameters():
    assert garmin._lt_pace(0.4) == garmin._lt_pace(4.0) == 4.17
    assert garmin._lt_pace(None) is None


def test_threshold_fingerprint_changes_only_on_real_changes():
    a = garmin.parse_thresholds(THRESHOLD_RAW)
    same_but_vo2 = dict(a, vo2max_running=56.0, rhr_bpm=47)
    assert garmin.threshold_fingerprint(a) == garmin.threshold_fingerprint(same_but_vo2)
    assert garmin.threshold_fingerprint(a) != garmin.threshold_fingerprint(dict(a, lthr_bpm=170))
    assert garmin.threshold_fingerprint(a) != garmin.threshold_fingerprint(dict(a, running_ftp_w=280))


def test_fetch_thresholds_tolerates_missing_endpoints_and_failures():
    class Fake:  # without get_power_zones_for_sport (old version) and with a failing endpoint
        def get_lactate_threshold(self, latest=True): return THRESHOLD_RAW["lactate"]
        def get_heart_rate_zones(self): raise RuntimeError("boom")
        def get_user_profile(self): return THRESHOLD_RAW["user_profile"]

    garmin.PAUSE = 0
    values, raw = garmin.fetch_thresholds(Fake())
    assert values["lthr_bpm"] == 165 and raw["hr_zones"] is None and raw["power_zones"] is None


def test_gap_pace_in_activity_and_laps():
    n = garmin.normalize_activity({"activityId": 1, "startTimeLocal": "2026-11-03 11:00:00",
                                   "activityType": {"typeKey": "running"}, "avgGradeAdjustedSpeed": 3.396})
    assert n["avg_gap_pace_min_km"] == 4.91
    assert garmin.normalize_activity({"activityId": 2, "startTimeLocal": "2026-11-03 11:00:00",
                                      "activityType": {"typeKey": "running"}})["avg_gap_pace_min_km"] is None
    lap = garmin.parse_splits({"lapDTOs": [{"distance": 1000, "duration": 240, "avgGradeAdjustedSpeed": 4.0}]})[0]
    assert lap["gap_pace_min_km"] == 4.17
    assert garmin.parse_splits({"lapDTOs": [{"distance": 1000, "duration": 240}]})[0]["gap_pace_min_km"] is None


def test_parse_impact_load():
    assert garmin.parse_impact_load({"summaryDTO": {"impactLoad": 10670.0}}) == 10670.0
    assert garmin.parse_impact_load({"summaryDTO": {}}) is None
    assert garmin.parse_impact_load(None) is None


def test_fetch_activity_extras_returns_impact_load():
    class Fake:
        def get_activity_splits(self, i): return {"lapDTOs": []}
        def get_activity_details(self, i): return {}
        def get_activity(self, i): return {"summaryDTO": {"impactLoad": 9560, "beginPotentialStamina": 100}}

    garmin.PAUSE = 0
    out = garmin.fetch_activity_extras(Fake(), "1")
    assert out["impact_load"] == 9560 and out["stamina"]["stamina_start"] == 100


def test_strength_and_hiit_are_imported():
    assert {"strength_training", "hiit"} <= garmin.ACTIVITY_TYPES
    assert "running" in garmin.ACTIVITY_TYPES  # what was already imported stays the same


def test_fetch_activities_keeps_strength_and_drops_unknown_types():
    class Fake:
        def get_activities_by_date(self, startdate, enddate, activitytype=None):
            return [
                {"activityId": 1, "startTimeLocal": "2026-12-16 19:00:00", "duration": 2400.0,
                 "activityType": {"typeKey": "strength_training"}, "averageHR": 118.4},
                {"activityId": 2, "startTimeLocal": "2026-12-16 08:00:00", "duration": 1800.0,
                 "activityType": {"typeKey": "walking"}},
                {"activityId": 3, "startTimeLocal": "2026-12-15 11:00:00", "duration": 3000.0,
                 "activityType": {"typeKey": "hiit"}},
            ]

    got = garmin.fetch_activities(Fake(), "2026-12-12")
    assert [a["source_id"] for a in got] == ["1", "3"]


def test_normalize_strength_has_no_distance_or_pace():
    n = garmin.normalize_activity({
        "activityId": 9, "startTimeLocal": "2026-12-16 19:00:00", "duration": 2400.6,
        "activityType": {"typeKey": "strength_training"}, "distance": 0.0, "averageSpeed": 0.0,
        "averageHR": 118.4, "maxHR": 161, "calories": 310, "activityTrainingLoad": 64.2,
    })
    assert n["sport"] == "strength_training" and n["duration_sec"] == 2400
    assert n["distance_km"] is None and n["avg_pace_min_km"] is None
    assert n["avg_hr"] == 118 and n["calories"] == 310 and n["training_load"] == 64.2
