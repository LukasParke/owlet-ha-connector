"""Unit tests for the pure-python extraction helpers."""

from __future__ import annotations

import json
from datetime import date, datetime, timedelta, timezone

from custom_components.owlet_connect.extract import (
    ALARM_BITS,
    extract_cloud_profile,
    live_metrics,
    parse_dt,
    parse_realtime_vitals,
    vitals_from_properties,
    vitals_updated_at,
)

from .conftest import (
    AYLA_PROPERTIES,
    AYLA_PROPERTIES_V2,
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


def test_extract_cloud_profile_empty_payload_returns_base_groups():
    metrics, groups = extract_cloud_profile(None, None, None)
    assert metrics == {}
    assert groups == {"sleep", "health"}


def test_extract_cloud_profile_partial_payload():
    insights = {
        "cameraSummary": {
            "temperatureUnit": "C",
            "roomTemperatureInsights": {"weeklyAvg": 21.5, "historyAvg": 21.0},
            "roomHumidityInsights": {"weeklyAvg": 48.0},
        }
    }
    metrics, groups = extract_cloud_profile(insights)
    assert groups == {"sleep", "health", "camera"}
    assert metrics["env_temperature_unit"] == "C"
    assert metrics["env_temperature_avg"] == 21.5
    assert metrics["env_temperature_history_avg"] == 21.0
    assert metrics["env_humidity_avg"] == 48.0
    assert metrics["env_noise_avg"] is None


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
