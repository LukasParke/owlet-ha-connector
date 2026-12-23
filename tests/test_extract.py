"""Unit tests for the pure-python extraction helpers."""

from __future__ import annotations

import json
from datetime import date, datetime, timedelta, timezone

from custom_components.owlet_connect.extract import (
    ALARM_BITS,
    ClipInfo,
    clip_event_label,
    extract_clip_metrics,
    extract_cloud_profile,
    live_metrics,
    parse_clips,
    parse_dt,
    parse_realtime_vitals,
    vitals_from_properties,
    vitals_updated_at,
)

from .conftest import (
    AYLA_PROPERTIES,
    AYLA_PROPERTIES_V2,
    CLIPS,
    INSIGHTS,
    SLEEP_SESSIONS,
    SLEEP_WINDOW,
    VITALS,
)


def test_parse_realtime_vitals_accepts_json_string_and_dict():
    assert parse_realtime_vitals(json.dumps(VITALS)) == VITALS
    assert parse_realtime_vitals(VITALS) == VITALS
    assert parse_realtime_vitals("") is None
    assert parse_realtime_vitals("not json") is None
    assert parse_realtime_vitals('{"foo": 1}') is None
    assert parse_realtime_vitals(None) is None


def test_live_metrics_decodes_values_and_alarm_bits():
    metrics = live_metrics(VITALS)
    assert metrics["ox"] == 98
    assert metrics["hr"] == 120
    assert metrics["oxta"] == 97
    assert metrics["pi"] == 12
    assert metrics["ss"] == 8
    assert metrics["sleep_state_label"] == "light_sleep"
    assert metrics["bp"] == 0
    assert metrics["body_position_label"] == "on_back"
    assert metrics["hw"] == "1.2.3"
    # alrt=16 -> sensor disconnected
    assert metrics["alarm_flags"]["sensor_disconnected"] is True
    assert metrics["alarm_flags"]["low_oxygen"] is False
    assert metrics["alarm_flags"]["any_red"] is False


def test_alarm_bits_match_app_constants():
    assert ALARM_BITS["low_oxygen"] == 1
    assert ALARM_BITS["high_heart_rate"] == 8
    assert ALARM_BITS["low_integrity_reading"] == 32
    assert ALARM_BITS["low_sensor_battery"] == 256
    assert ALARM_BITS["discomfort"] == 4096
    assert ALARM_BITS["base_power_loss"] == 8192
    assert ALARM_BITS["any_red"] == 15


def test_parse_dt_handles_owlet_formats():
    assert parse_dt("2026-12-21T20:15:00-05:00") == datetime(
        2026, 12, 21, 20, 15, tzinfo=timezone(timedelta(hours=-5))
    )
    assert parse_dt("2026-12-21T20:15:00+0000") == datetime(
        2026, 12, 21, 20, 15, tzinfo=timezone.utc
    )
    assert parse_dt("2026-12-21T20:15:00.123Z") == datetime(
        2026, 12, 21, 20, 15, 0, 123000, tzinfo=timezone.utc
    )
    assert parse_dt("2026-12-21T20:15:00") == datetime(
        2026, 12, 21, 20, 15, tzinfo=timezone.utc
    )
    assert parse_dt("garbage") is None
    assert parse_dt(None) is None


def test_extract_cloud_profile_full_snapshot():
    metrics, groups = extract_cloud_profile(INSIGHTS, SLEEP_WINDOW, SLEEP_SESSIONS)

    assert groups == {"sleep", "health", "camera", "cry", "window", "sessions"}

    # Latest morning report is 2026-12-21 (RESTFUL), not the older OKAY one.
    assert metrics["sleep_grade"] == "RESTFUL"
    assert metrics["total_sleep_minutes"] == 612
    assert metrics["wakings"] == 3
    assert metrics["longest_sleep_segment_minutes"] == 240
    assert metrics["deep_sleep_minutes"] == 287
    assert metrics["light_sleep_minutes"] == 300
    assert metrics["awake_minutes"] == 25
    assert metrics["sleep_report_date"] == date(2026, 12, 21)
    assert metrics["sleep_insight_title"] == "Great night"
    assert metrics["sleep_insight"] == "Slept soundly"
    assert metrics["sleep_position_insight"] == "Back sleeper"

    # Weekly summary
    assert metrics["sleep_grade_insight"] == "Consistent nights"
    assert metrics["night_duration_avg"] == 600
    assert metrics["night_wakings_avg"] == 2
    assert metrics["night_stretch_avg"] == 300
    assert metrics["deep_sleep_pct_avg"] == 46
    assert metrics["light_sleep_pct_avg"] == 50
    assert metrics["awake_pct_avg"] == 4
    assert metrics["core_sleep_onset_avg"] == "20:00:00"

    # Health summary
    assert metrics["sock_wearing_score"] == 92
    assert metrics["age_in_weeks"] == 20
    assert metrics["pulse_rate_weekly_avg"] == 112
    assert metrics["oxygen_weekly_avg"] == 97
    assert metrics["oxygen_trend"] == "HIGH"

    # Camera / environment: latest day (2026-12-21) is used for avg/min/max/condition
    assert metrics["env_temperature_unit"] == "F"
    assert metrics["env_temperature_date"] == "2026-12-21"
    assert metrics["env_humidity_date"] == "2026-12-21"
    assert metrics["env_noise_date"] == "2026-12-21"
    assert metrics["env_temperature_avg"] == 71.0
    assert metrics["env_temperature_min"] == 66.0
    assert metrics["env_temperature_max"] == 74.0
    assert metrics["env_temperature_condition"] == "IN_RANGE"
    assert metrics["env_temperature_weekly_avg"] == 70.5
    assert metrics["env_temperature_history_avg"] == 70.1
    assert metrics["env_temperature_trend"] == "AVERAGE"
    assert metrics["env_temperature_insight"] == "Stable"
    assert metrics["env_humidity_avg"] == 43.0
    assert metrics["env_humidity_condition"] == "IN_RANGE"
    assert metrics["env_noise_avg"] == 38.0
    assert metrics["env_noise_condition"] == "QUIET"
    assert metrics["env_noise_min"] == 28.0
    assert metrics["env_noise_max"] == 60.0

    # Cry report
    assert metrics["cry_total_events"] == 2
    assert metrics["cry_report_date"] == date(2026, 12, 21)
    assert metrics["cry_night_window_start"] == "19:30:00"
    assert metrics["cry_night_window_end"] == "07:00:00"
    assert metrics["cry_night_quality_grade"] == "A"
    assert metrics["cry_quiet_time"] == 420
    assert metrics["cry_room_temperature_avg"] == 70.5
    assert metrics["cry_room_humidity_avg"] == 42.0

    # Predicted sleep window
    assert metrics["sleep_window_name"] == "Bedtime"
    assert metrics["sleep_window_start"] == "19:45:00"
    assert metrics["sleep_window_end"] == "07:00:00"
    assert metrics["sleep_window_prediction_id"] == "pred-1"

    # Sleep sessions (latest day = 2026-12-21)
    assert metrics["sleep_session_count"] == 1
    assert metrics["sleep_cumulative_minutes"] == 612
    assert metrics["last_sleep_type"] == "NIGHT"
    assert metrics["last_sleep_origin"] == "SOCK"
    assert metrics["sleep_in_progress"] is True
    assert metrics["last_sleep_minutes"] == 630
    assert metrics["last_sleep_start"] == datetime(
        2026, 12, 21, 20, 15, tzinfo=timezone(timedelta(hours=-5))
    )


def test_extract_cloud_profile_empty_payload_returns_no_groups():
    metrics, groups = extract_cloud_profile(None, None, None)
    assert metrics == {}
    assert groups == set()


def test_extract_cloud_profile_ignores_placeholder_sections():
    # Mirrors a camera-only account: no sock/birthdate, cry report in progress
    # and the API's placeholder sleep window => no empty groups are created.
    insights = {
        "morningReports": [
            {
                "reportDateStart": "2026-12-21",
                "reportDateEnd": "2026-12-22",
                "sleepGrade": "NO_BIRTHDATE",
                "totalSleepMinutes": None,
                "wakings": None,
                "sleepStateDurationsMinutes": {},
            }
        ],
        "sleepSummary": {
            "sleepGradeInsight": "Enter birthdate",
            "nightDurationInsights": {
                "weeklyAvg": None,
                "trendInsight": "Enter their birthdate...",
            },
            "nightWakingsInsights": {"wakingsAvg": None},
        },
        "healthSummary": {
            "todaysSummary": "Use your Dream Sock to unlock insights.",
            "sockWearingScore": 0,
            "ageInWeeks": None,
            "pulseRateInsights": {"weeklyAvg": None, "trendInsight": "No data"},
            "oxygenInsights": {"weeklyAvg": None, "trendInsight": "No data"},
        },
        "cryReport": {
            "nightQuality": "In Progress...",
            "nightQualityGrade": "IN_PROGRESS",
            "cryInsightTitle": "Copper",
            "cryInsight": "Almost there!",
            "reportDateStart": "2026-12-22",
        },
    }
    placeholder_window = {
        "name": "accounts/umr/profiles/p/sleep-window",
        "startTime": "2026-01-01T00:00:00+00:00",
        "endTime": "2026-01-01T03:00:00+00:00",
        "predictionId": None,
    }
    metrics, groups = extract_cloud_profile(insights, placeholder_window, None)
    assert metrics == {}
    assert groups == set()


def test_extract_cloud_profile_partial_payload():
    insights = {
        "cameraSummary": {
            "temperatureUnit": "C",
            "roomTemperatureInsights": {"weeklyAvg": 21.5, "historyAvg": 21.0},
            "roomHumidityInsights": {"weeklyAvg": 48.0},
        }
    }
    metrics, groups = extract_cloud_profile(insights)
    assert groups == {"camera"}
    assert metrics["env_temperature_unit"] == "C"
    assert metrics["env_temperature_avg"] == 21.5
    assert metrics["env_temperature_history_avg"] == 21.0
    assert metrics["env_humidity_avg"] == 48.0
    assert metrics["env_noise_avg"] is None


def test_extract_cloud_profile_temperature_unit_variants():
    for unit in ("C", "CELSIUS"):
        insights = {
            "cameraSummary": {
                "temperatureUnit": unit,
                "roomTemperatureInsights": {"weeklyAvg": 21.5},
            }
        }
        metrics, groups = extract_cloud_profile(insights)
        assert groups == {"camera"}
        assert metrics["env_temperature_unit"] == unit
        assert metrics["env_temperature_avg"] == 21.5


def test_extract_cloud_profile_environment_detail():
    metrics, _groups = extract_cloud_profile(INSIGHTS)

    # Weekly min/max/average and long-term history conditions.
    assert metrics["env_temperature_weekly_min"] == 66.0
    assert metrics["env_temperature_weekly_max"] == 74.0
    assert metrics["env_temperature_weekly_min_condition"] == "COOL"
    assert metrics["env_temperature_weekly_max_condition"] == "IN_RANGE"
    assert metrics["env_temperature_weekly_avg_condition"] == "IN_RANGE"
    assert metrics["env_temperature_history_avg_condition"] == "IN_RANGE"
    assert metrics["env_humidity_weekly_min"] == 30.0
    assert metrics["env_humidity_weekly_min_condition"] == "DRY"
    assert metrics["env_noise_weekly_max"] == 60.0
    assert metrics["env_noise_weekly_max_condition"] == "LOUD"

    # Seven-day daily distributions.
    assert metrics["env_temperature_daily"] == [
        {
            "date": "2026-12-20",
            "label": "Sat",
            "min": 65.0,
            "max": 73.0,
            "avg": 69.0,
            "condition": "COOL",
        },
        {
            "date": "2026-12-21",
            "label": "Sun",
            "min": 66.0,
            "max": 74.0,
            "avg": 71.0,
            "condition": "IN_RANGE",
        },
    ]
    assert metrics["env_humidity_daily"][1]["avg"] == 43.0
    assert metrics["env_noise_daily"][1]["max"] == 60.0

    # Hourly history.
    assert metrics["env_temperature_hourly"] == [
        {"dateTime": "2026-12-22T08:00:00+00:00", "value": 70.0},
        {"dateTime": "2026-12-22T09:00:00+00:00", "value": 71.0},
    ]
    assert metrics["env_humidity_hourly"][0]["value"] == 42.0
    assert metrics["env_noise_hourly"][1]["value"] == 38.0


def test_extract_cloud_profile_cry_events():
    metrics, _groups = extract_cloud_profile(INSIGHTS)
    events = metrics["cry_events"]
    assert len(events) == 2
    assert events[0] == {
        "start": "2026-12-21T22:00:00-05:00",
        "end": "2026-12-21T22:02:00-05:00",
        "duration_seconds": 120,
        "room_temp": 70.0,
        "has_clip": True,
    }
    assert events[1]["has_clip"] is False
    assert events[1]["duration_seconds"] == 60
    assert "thumbnail" not in events[1]
    assert metrics["cry_clip_count"] == 1


def test_parse_clips_and_metrics():
    parsed = parse_clips({"clips": [CLIPS[1], CLIPS[0]]})
    assert len(parsed) == 2
    first, latest = parsed
    assert isinstance(first, ClipInfo)
    # Sorted by start time even when the API returns them out of order.
    assert first.stream == "emma-camera-stream-1"
    assert first.start == datetime(2026, 12, 22, 9, 50, tzinfo=timezone.utc)
    assert first.end == datetime(2026, 12, 22, 9, 50, 30, tzinfo=timezone.utc)
    assert first.expire == datetime(2027, 1, 20, 9, 50, 30, tzinfo=timezone.utc)
    assert first.event_type == "EVENT_TYPE_SERVICE_CAMERA_MOTION"
    assert first.event_label == "motion"
    assert first.event_start == datetime(2026, 12, 22, 9, 50, tzinfo=timezone.utc)
    assert first.is_premium is False
    assert first.name.endswith("/clips/clip-1")
    assert latest.stream == "emma-camera-stream-2"
    assert latest.event_label == "crying"
    assert latest.is_premium is True

    metrics = extract_clip_metrics(parsed)
    assert metrics == {
        "clip_count": 2,
        "latest_clip_start": datetime(2026, 12, 22, 10, 0, tzinfo=timezone.utc),
        "latest_clip_end": datetime(2026, 12, 22, 10, 0, 30, tzinfo=timezone.utc),
        "latest_clip_event": "crying",
        "latest_clip_name": "accounts/acct-key-1/profiles/profile-1/clips/clip-2",
        "latest_clip_stream": "emma-camera-stream-2",
    }
    assert extract_clip_metrics([]) == {
        "clip_count": 0,
        "latest_clip_start": None,
        "latest_clip_end": None,
        "latest_clip_event": None,
        "latest_clip_name": None,
        "latest_clip_stream": None,
    }
    assert extract_clip_metrics(None) == {}


def test_parse_clips_tolerates_bad_entries():
    assert parse_clips(None) == []
    assert parse_clips({"clips": "nope"}) == []
    assert parse_clips([]) == []
    # Raw list payload is accepted too.
    assert len(parse_clips([CLIPS[0]])) == 1
    assert parse_clips(
        {
            "clips": [
                {"kinesisVideoStream": "s", "startTime": "bad", "endTime": "bad"},
                {"startTime": "2026-12-22T10:00:00+0000", "endTime": "2026-12-22T10:00:30+0000"},
                "not a dict",
            ]
        }
    ) == []


def test_clip_event_labels():
    assert clip_event_label("EVENT_TYPE_SERVICE_CAMERA_MOTION") == "motion"
    assert clip_event_label("EVENT_TYPE_SERVICE_CAMERA_SOUND") == "sound"
    assert clip_event_label("EVENT_TYPE_SERVICE_CAMERA_CRYING") == "crying"
    assert clip_event_label("EVENT_TYPE_SERVICE_CAMERA_CRY") == "crying"
    assert clip_event_label("EVENT_TYPE_SOMETHING_ELSE") == "EVENT_TYPE_SOMETHING_ELSE"
    assert clip_event_label(None) is None


def _props(items):
    return {item["property"]["name"]: item["property"] for item in items}


def test_vitals_from_properties_v3():
    vitals, version = vitals_from_properties(_props(AYLA_PROPERTIES))
    assert version == 3
    assert vitals == VITALS
    updated = vitals_updated_at(_props(AYLA_PROPERTIES))
    assert updated == datetime(2026, 12, 22, 10, 0, tzinfo=timezone.utc)


def test_vitals_from_properties_v2():
    props = _props(AYLA_PROPERTIES_V2)
    vitals, version = vitals_from_properties(props)
    assert version == 2
    assert vitals["hr"] == 118
    assert vitals["ox"] == 97
    assert vitals["bat"] == 64
    assert vitals["mv"] == 2
    assert vitals["chg"] == 0
    assert vitals["bso"] == 1
    assert vitals["sc"] == 1
    assert vitals["ota"] == 0
    assert vitals["rsi"] == -70
    assert vitals["hw"] == "1.4.2"
    # LOW_HR_ALRT=1 is mapped onto the alrt bit mask (bit 4).
    assert vitals["alrt"] == ALARM_BITS["low_heart_rate"]
    metrics = live_metrics(vitals)
    assert metrics["alarm_flags"]["low_heart_rate"] is True
    assert metrics["alarm_flags"]["low_oxygen"] is False
    # Newest reading timestamp across the individual vital properties.
    assert vitals_updated_at(props) == datetime(
        2026, 12, 22, 10, 0, 5, tzinfo=timezone.utc
    )


def test_vitals_from_properties_non_sock():
    assert vitals_from_properties({}) == (None, None)
    assert vitals_from_properties(None) == (None, None)
    assert vitals_from_properties({"property": {"name": "FOO", "value": 1}}) == (None, None)
    assert vitals_updated_at({}) is None


def _cry_payload(**overrides):
    base = {
        "nightQuality": "Good",
        "nightQualityGrade": "A",
        "cryInsightTitle": "Copper",
        "cryInsight": "Few cries",
        "reportDateStart": "2026-12-22",
        "quietTime": 400,
    }
    base.update(overrides)
    return base


def test_cry_event_count_uses_event_list_when_total_is_zero_or_missing():
    events = [
        {
            "startTime": "2026-12-22T22:00:00-05:00",
            "endTime": "2026-12-22T22:01:00-05:00",
            "duration": 60,
        },
        {
            "startTime": "2026-12-22T23:00:00-05:00",
            "endTime": "2026-12-22T23:02:00-05:00",
            "duration": 120,
        },
    ]
    # Owlet can send totalCryEvents: 0 while cryEvents already lists events.
    metrics, groups = extract_cloud_profile(
        {"cryReport": _cry_payload(totalCryEvents=0, cryEvents=events)}
    )
    assert groups == {"cry"}
    assert metrics["cry_total_events"] == 2
    assert len(metrics["cry_events"]) == 2

    # Missing totalCryEvents still counts the events.
    metrics, _groups = extract_cloud_profile(
        {"cryReport": _cry_payload(cryEvents=events)}
    )
    assert metrics["cry_total_events"] == 2

    # A larger declared total wins when the event list is truncated.
    metrics, _groups = extract_cloud_profile(
        {"cryReport": _cry_payload(totalCryEvents=7, cryEvents=events)}
    )
    assert metrics["cry_total_events"] == 7


def test_cry_report_in_progress_zero_is_hidden_but_events_are_shown():
    # Placeholder in-progress report with a zero total creates no entities.
    metrics, groups = extract_cloud_profile(
        {
            "cryReport": {
                "nightQuality": "In Progress...",
                "nightQualityGrade": "IN_PROGRESS",
                "cryInsightTitle": "Copper",
                "cryInsight": "Almost there!",
                "reportDateStart": "2026-12-22",
                "totalCryEvents": 0,
                "cryEvents": [],
            }
        }
    )
    assert metrics == {}
    assert groups == set()

    # An in-progress report that already carries events is shown with the
    # real event count.
    events = [
        {
            "startTime": "2026-12-22T23:00:00-05:00",
            "endTime": "2026-12-22T23:02:00-05:00",
            "duration": 120,
        }
    ]
    metrics, groups = extract_cloud_profile(
        {
            "cryReport": {
                "nightQualityGrade": "IN_PROGRESS",
                "reportDateStart": "2026-12-22",
                "totalCryEvents": 0,
                "cryEvents": events,
            }
        }
    )
    assert groups == {"cry"}
    assert metrics["cry_total_events"] == 1
    assert len(metrics["cry_events"]) == 1


def test_cry_report_finalized_zero_cry_night_is_shown():
    metrics, groups = extract_cloud_profile(
        {
            "cryReport": _cry_payload(
                nightQuality="Calm", nightQualityGrade="A", totalCryEvents=0, cryEvents=[]
            )
        }
    )
    assert groups == {"cry"}
    assert metrics["cry_total_events"] == 0
    assert metrics["cry_events"] == []


def test_latest_empty_report_and_env_day_do_not_hide_real_data():
    insights = {
        "morningReports": [
            {
                "reportDateStart": "2026-12-21",
                "reportDateEnd": "2026-12-22",
                "sleepGrade": "RESTFUL",
                "totalSleepMinutes": 590,
            },
            {
                "reportDateStart": "2026-12-22",
                "reportDateEnd": "2026-12-23",
                "sleepGrade": "IN_PROGRESS",
                "totalSleepMinutes": None,
            },
        ],
        "cameraSummary": {
            "temperatureUnit": "F",
            "roomTemperatureInsights": {"weeklyAvg": 70.5, "hourlyHistory": []},
            "sevenDay": [
                {
                    "summaryDate": "2026-12-21",
                    "roomTemperature": {"min": 66.0, "max": 74.0, "avg": 71.0},
                },
                {
                    "summaryDate": "2026-12-22",
                    "roomTemperature": {"min": None, "max": None, "avg": None},
                },
            ],
        },
    }
    metrics, groups = extract_cloud_profile(insights)
    assert groups == {"sleep", "camera"}
    # The finalized report from the previous night is still used.
    assert metrics["sleep_grade"] == "RESTFUL"
    assert metrics["total_sleep_minutes"] == 590
    assert metrics["sleep_report_date"] == date(2026, 12, 21)
    # The last day that actually has measurements is used for today's avg.
    assert metrics["env_temperature_date"] == "2026-12-21"
    assert metrics["env_temperature_avg"] == 71.0
    assert metrics["env_temperature_min"] == 66.0
    assert metrics["env_temperature_max"] == 74.0
