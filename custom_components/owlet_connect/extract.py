"""Pure-python helpers that turn raw Owlet / Ayla payloads into metric dicts.

Nothing in this module imports Home Assistant so it can be unit-tested and
re-used by the standalone CLI script.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import date, datetime, timezone
from typing import Any

# JSON keys of the sock's REAL_TIME_VITALS property (Ayla property payload).
LIVE_VITAL_KEYS: tuple[str, ...] = (
    "ox",
    "hr",
    "mv",
    "st",
    "sc",
    "bso",
    "bat",
    "btt",
    "chg",
    "aps",
    "alrt",
    "ota",
    "srf",
    "rsi",
    "sb",
    "ss",
    "bp",
    "mvb",
    "oxta",
    "onm",
    "hw",
    "mst",
    "bsb",
    "mrs",
    "pi",
    "hrl",
    "hrh",
    "oxl",
    "oxh",
    "aem",
    "mts",
)

# Sleep state codes used by the Owlet sleep graphs / SleepStateDurations.
SLEEP_STATE_LABELS: dict[int, str] = {
    0: "unknown",
    1: "awake",
    8: "light_sleep",
    15: "deep_sleep",
}

# Sock body-position codes (ON_BACK, SIDE, TUMMY, MOVING, NO_DATA, UNDETECTED).
# Mapping is inferred from the app's body-position enum order.
BODY_POSITION_LABELS: dict[int, str] = {
    0: "on_back",
    1: "side",
    2: "tummy",
    3: "moving",
    4: "no_data",
    5: "undetected",
}

# Bit masks of the CURRENT_ALERTS_MASK ("alrt") / ALARM_ON_MASK ("aem") fields.
ALARM_BITS: dict[str, int] = {
    "low_oxygen": 1,
    "high_oxygen": 2,
    "low_heart_rate": 4,
    "high_heart_rate": 8,
    "sensor_disconnected": 16,
    "low_integrity_reading": 32,
    "sensor_off": 64,
    "data_not_updating": 128,
    "low_sensor_battery": 256,
    "preview_high_priority": 512,
    "preview_medium_priority": 1024,
    "preview_low_priority": 2048,
    "discomfort": 4096,
    "base_power_loss": 8192,
    "app_command_request": 16384,
    "direct_connection_lost": 1048576,
    "any_red": 15,
}


# ---------------------------------------------------------------------------
# Generic helpers
# ---------------------------------------------------------------------------
def dig(obj: Any, *path: Any, default: Any = None) -> Any:
    """Safely walk nested dicts/lists."""
    cur = obj
    for key in path:
        if isinstance(cur, dict):
            cur = cur.get(key)
        elif isinstance(cur, (list, tuple)) and isinstance(key, int):
            if 0 <= key < len(cur):
                cur = cur[key]
            else:
                return default
        else:
            return default
        if cur is None:
            return default
    return cur


def to_num(value: Any) -> int | float | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return value
    if isinstance(value, str):
        try:
            f = float(value)
        except ValueError:
            return None
        return int(f) if f.is_integer() else f
    return None


def to_text(value: Any) -> str | None:
    if isinstance(value, str) and value.strip():
        return value
    return None


def text_or_num(value: Any) -> str | int | float | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return value
    return to_text(value)


def _first_num(*values: Any) -> int | float | None:
    for value in values:
        num = to_num(value)
        if num is not None:
            return num
    return None


def _first_text(*values: Any) -> str | None:
    for value in values:
        text = to_text(value)
        if text is not None:
            return text
    return None


def parse_dt(value: Any) -> datetime | None:
    """Parse an ISO-8601 / Owlet timestamp into an aware datetime."""
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    if not isinstance(value, str):
        return None
    raw = value.strip()
    if not raw:
        return None
    if raw.endswith("Z"):
        raw = raw[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(raw)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


def parse_date(value: Any) -> date | None:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if not isinstance(value, str):
        return None
    raw = value.strip()
    if not raw:
        return None
    try:
        return date.fromisoformat(raw[:10])
    except ValueError:
        return None


# ---------------------------------------------------------------------------
# Live sock vitals (Ayla REAL_TIME_VITALS)
# ---------------------------------------------------------------------------
def parse_realtime_vitals(value: Any) -> dict[str, Any] | None:
    """Parse the REAL_TIME_VITALS property value (JSON string or dict)."""
    data: Any = value
    if isinstance(value, str):
        if not value.strip():
            return None
        try:
            data = json.loads(value)
        except ValueError:
            return None
    if not isinstance(data, dict):
        return None
    if not any(key in data for key in LIVE_VITAL_KEYS):
        return None
    return data


def live_metrics(vitals: dict[str, Any] | None) -> dict[str, Any]:
    """Normalise a REAL_TIME_VITALS dict into a flat metrics dict."""
    if not isinstance(vitals, dict):
        return {}
    metrics: dict[str, Any] = {}
    for key in LIVE_VITAL_KEYS:
        value = vitals.get(key)
        if isinstance(value, bool):
            value = int(value)
        if isinstance(value, (int, float)):
            metrics[key] = value
        elif key == "hw" and isinstance(value, str):
            metrics[key] = value

    raw_alerts = to_num(vitals.get("alrt"))
    if raw_alerts is not None:
        mask = int(raw_alerts)
        metrics["alarm_flags"] = {
            name: bool(mask & bit) for name, bit in ALARM_BITS.items()
        }

    state = to_num(vitals.get("ss"))
    if state is not None:
        metrics["sleep_state_label"] = SLEEP_STATE_LABELS.get(int(state), "unknown")
    position = to_num(vitals.get("bp"))
    if position is not None:
        metrics["body_position_label"] = BODY_POSITION_LABELS.get(int(position))
    return metrics


# Smart Sock 2 devices do not report REAL_TIME_VITALS; each vital is a
# separate Ayla property instead.
V2_VITAL_PROPERTIES: dict[str, str] = {
    "hr": "HEART_RATE",
    "ox": "OXYGEN_LEVEL",
    "bat": "BATT_LEVEL",
    "mv": "MOVEMENT",
    "chg": "CHARGE_STATUS",
    "bso": "BASE_STATION_ON",
    "sc": "SOCK_CONNECTION",
    "ota": "OTA_STATUS",
    "rsi": "BLE_RSSI",
}

# Boolean alert properties of older socks mapped onto the alrt bit mask.
V2_ALERT_PROPERTIES: dict[str, str] = {
    "LOW_OX_ALRT": "low_oxygen",
    "HIGH_OX_ALRT": "high_oxygen",
    "LOW_HR_ALRT": "low_heart_rate",
    "HIGH_HR_ALRT": "high_heart_rate",
    "SOCK_DISCON_ALRT": "sensor_disconnected",
    "SOCK_OFF": "sensor_off",
    "LOW_BATT_ALRT": "low_sensor_battery",
    "LOST_POWER_ALRT": "base_power_loss",
}

# Raw Ayla properties whose data_updated_at reflects a fresh vitals reading.
FRESHNESS_PROPERTIES: tuple[str, ...] = (
    "REAL_TIME_VITALS",
    "HEART_RATE",
    "OXYGEN_LEVEL",
    "BATT_LEVEL",
    "CHARGE_STATUS",
)


def _prop_number(value: Any) -> int | float | None:
    if isinstance(value, bool):
        return int(value)
    return to_num(value)


def vitals_from_properties(
    properties: dict[str, Any] | None,
) -> tuple[dict[str, Any] | None, int | None]:
    """Normalise raw Ayla properties into a REAL_TIME_VITALS-like dict.

    Returns ``(vitals, version)``: version 3 when ``REAL_TIME_VITALS`` is
    present (Smart Sock 3 / Dream Sock), version 2 when the device reports the
    individual Smart Sock 2 properties. Returns ``(None, None)`` for
    non-sock devices.
    """
    if not isinstance(properties, dict):
        return None, None

    real_time = properties.get("REAL_TIME_VITALS")
    if isinstance(real_time, dict):
        vitals = parse_realtime_vitals(real_time.get("value"))
        if vitals is not None:
            return vitals, 3

    v2: dict[str, Any] = {}
    for key, prop_name in V2_VITAL_PROPERTIES.items():
        prop = properties.get(prop_name)
        if not isinstance(prop, dict):
            continue
        num = _prop_number(prop.get("value"))
        if num is None:
            continue
        if key == "bso":
            num = 1 if num else 0
        v2[key] = num
    if not v2:
        return None, None

    hw = properties.get("oem_sock_version")
    if isinstance(hw, dict) and isinstance(hw.get("value"), str) and hw["value"]:
        v2["hw"] = hw["value"]

    mask = 0
    for prop_name, bit_name in V2_ALERT_PROPERTIES.items():
        prop = properties.get(prop_name)
        if isinstance(prop, dict) and _prop_number(prop.get("value")):
            mask |= ALARM_BITS[bit_name]
    if mask:
        v2["alrt"] = mask
    return v2, 2


def vitals_updated_at(properties: dict[str, Any] | None) -> datetime | None:
    """Return when the sock last reported readings (max data_updated_at)."""
    if not isinstance(properties, dict):
        return None
    best: datetime | None = None
    for name in FRESHNESS_PROPERTIES:
        prop = properties.get(name)
        if not isinstance(prop, dict):
            continue
        parsed = parse_dt(prop.get("data_updated_at"))
        if parsed is not None and (best is None or parsed > best):
            best = parsed
    return best


# ---------------------------------------------------------------------------
# Owlet v2 resource helpers
# ---------------------------------------------------------------------------
def resource_id(value: Any, kind: str) -> str | None:
    """Extract the id from an Owlet resource name.

    Owlet v2 resources use AIP-style names: the profile ``name`` field is
    ``accounts/{accountKey}/profiles/{profileId}`` (and services are
    ``accounts/{accountKey}/services/{serviceId}``). ``kind`` is the plural
    resource segment, e.g. ``"profiles"`` or ``"services"``.
    """
    if not isinstance(value, str):
        return None
    parts = [part for part in value.strip().split("/") if part]
    if len(parts) < 2:
        return None
    for index in range(len(parts) - 1):
        if parts[index] == kind:
            return parts[index + 1]
    return parts[-1]


def profile_id(profile: dict[str, Any]) -> str | None:
    """Return the profile id of an Owlet v2 profile payload.

    The API model has no ``id`` field: the profile id is the last segment of
    the resource ``name`` (``accounts/{accountKey}/profiles/{profileId}``).
    Explicit id fields are still honoured in case Owlet adds one.
    """
    for key in ("id", "profileId", "uuid"):
        value = profile.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return resource_id(profile.get("name"), "profiles")


def profile_name(profile: dict[str, Any]) -> str:
    """Return a human friendly name for a profile.

    ``name`` is the resource path for v2 profiles, so the child's or parent's
    actual name comes from ``givenName`` / ``firstName`` / ``babyNickname``.
    """
    for key in ("givenName", "firstName", "babyNickname"):
        value = profile.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    name = profile.get("name")
    if isinstance(name, str) and "/" not in name and name.strip():
        return name.strip()
    return "profile"


def profile_type(profile: dict[str, Any]) -> str:
    """Return the profile type (``CHILD`` / ``PREGNANCY``)."""
    value = profile.get("profileType")
    return value.strip() if isinstance(value, str) and value.strip() else "CHILD"


# ---------------------------------------------------------------------------
# Cloud profile data (Owlet REST insights + sleep window + sleep sessions)
# ---------------------------------------------------------------------------
_ENV_METRICS: tuple[tuple[str, str, str], ...] = (
    ("env_temperature", "roomTemperature", "roomTemperatureInsights"),
    ("env_humidity", "roomHumidity", "roomHumidityInsights"),
    ("env_noise", "roomNoise", "roomNoiseInsights"),
)


def _extract_env(
    metrics: dict[str, Any],
    camera: dict[str, Any],
    latest_day: dict[str, Any] | None,
    prefix: str,
    day_key: str,
    detail_key: str,
) -> None:
    detail = camera.get(detail_key) if isinstance(camera.get(detail_key), dict) else {}
    day_detail = (
        latest_day.get(day_key)
        if isinstance(latest_day, dict) and isinstance(latest_day.get(day_key), dict)
        else {}
    )

    weekly_avg = to_num(detail.get("weeklyAvg"))
    history_avg = to_num(detail.get("historyAvg"))
    day_avg = to_num(day_detail.get("avg"))
    avg = day_avg if day_avg is not None else (
        weekly_avg if weekly_avg is not None else history_avg
    )

    metrics[f"{prefix}_avg"] = avg
    metrics[f"{prefix}_date"] = (
        _date_text(latest_day.get("summaryDate"))
        if isinstance(latest_day, dict)
        else None
    )
    metrics[f"{prefix}_min"] = _first_num(day_detail.get("min"), detail.get("weeklyMin"))
    metrics[f"{prefix}_max"] = _first_num(day_detail.get("max"), detail.get("weeklyMax"))
    metrics[f"{prefix}_condition"] = _first_text(
        day_detail.get("condition"),
        detail.get("weeklyAvgCondition"),
        detail.get("historyAvgCondition"),
    )
    metrics[f"{prefix}_trend"] = to_text(detail.get("trendInsight"))
    metrics[f"{prefix}_insight"] = to_text(detail.get("historyInsight"))
    metrics[f"{prefix}_weekly_avg"] = weekly_avg
    metrics[f"{prefix}_history_avg"] = history_avg
    # Full weekly / history statistics from EnvironmentInsightDetail.
    metrics[f"{prefix}_weekly_min"] = to_num(detail.get("weeklyMin"))
    metrics[f"{prefix}_weekly_max"] = to_num(detail.get("weeklyMax"))
    metrics[f"{prefix}_weekly_min_condition"] = to_text(
        detail.get("weeklyMinCondition")
    )
    metrics[f"{prefix}_weekly_max_condition"] = to_text(
        detail.get("weeklyMaxCondition")
    )
    metrics[f"{prefix}_weekly_avg_condition"] = to_text(
        detail.get("weeklyAvgCondition")
    )
    metrics[f"{prefix}_history_avg_condition"] = to_text(
        detail.get("historyAvgCondition")
    )

    # Seven-day daily distributions (for the primary sensor's "daily" attribute).
    daily: list[dict[str, Any]] = []
    seven_day = camera.get("sevenDay")
    if isinstance(seven_day, list):
        for entry in seven_day:
            if not isinstance(entry, dict):
                continue
            distribution = entry.get(day_key)
            if not isinstance(distribution, dict):
                continue
            daily.append(
                {
                    "date": _date_text(entry.get("summaryDate")),
                    "label": to_text(entry.get("dayLabelAbbreviated")),
                    "min": to_num(distribution.get("min")),
                    "max": to_num(distribution.get("max")),
                    "avg": to_num(distribution.get("avg")),
                    "condition": to_text(distribution.get("condition")),
                }
            )
    daily.sort(key=lambda item: item.get("date") or "")
    metrics[f"{prefix}_daily"] = daily

    # Hourly history (last 48 points) for the primary sensor's "hourly" attribute.
    hourly: list[dict[str, Any]] = []
    history = detail.get("hourlyHistory")
    if isinstance(history, list):
        for point in history:
            if not isinstance(point, dict):
                continue
            value = to_num(point.get("value"))
            timestamp = parse_dt(point.get("dateTime"))
            if value is None:
                continue
            hourly.append(
                {
                    "dateTime": timestamp.isoformat() if timestamp else None,
                    "value": value,
                }
            )
    metrics[f"{prefix}_hourly"] = hourly[-48:]


def _date_text(value: Any) -> str | None:
    parsed = parse_date(value)
    if parsed is not None:
        return parsed.isoformat()
    return to_text(value)


def _env_day_has_data(day: dict[str, Any]) -> bool:
    """Return True when a sevenDay entry has any numeric environment value."""
    for key in ("roomTemperature", "roomHumidity", "roomNoise"):
        distribution = day.get(key)
        if isinstance(distribution, dict) and any(
            to_num(distribution.get(field)) is not None
            for field in ("min", "max", "avg")
        ):
            return True
    return False


def _latest_env_day(seven_day: Any) -> dict[str, Any] | None:
    if not isinstance(seven_day, list):
        return None
    days = [d for d in seven_day if isinstance(d, dict)]
    if not days:
        return None

    def sort_key(day: dict[str, Any]) -> str:
        parsed = parse_date(day.get("summaryDate"))
        return parsed.isoformat() if parsed else ""

    # Prefer the latest day that actually has measurements, so an empty
    # placeholder entry for the current day cannot hide the last real day.
    days_with_data = [d for d in days if _env_day_has_data(d)]
    return max(days_with_data or days, key=sort_key)


def _latest_report(reports: Any) -> dict[str, Any] | None:
    """Return the most recent morning report that has real measurements."""
    if not isinstance(reports, list):
        return None
    items = [
        r for r in reports if isinstance(r, dict) and _report_has_data(r)
    ]
    if not items:
        return None

    def sort_key(report: dict[str, Any]) -> str:
        for key in ("reportDateStart", "reportDateEnd"):
            parsed = parse_date(report.get(key))
            if parsed:
                return parsed.isoformat()
        return ""

    return max(items, key=sort_key)


def _latest_sleep_day(days: list[Any]) -> dict[str, Any] | None:
    items = [d for d in days if isinstance(d, dict)]
    if not items:
        return None

    def sort_key(day: dict[str, Any]) -> str:
        started = parse_dt(day.get("owletDateStart"))
        if started:
            return started.isoformat()
        parsed = parse_date(day.get("owletDate"))
        return parsed.isoformat() if parsed else ""

    return max(items, key=sort_key)


def _latest_session(sessions: list[Any]) -> dict[str, Any] | None:
    items = [s for s in sessions if isinstance(s, dict)]
    if not items:
        return None

    def sort_key(session: dict[str, Any]) -> str:
        started = parse_dt(session.get("startTime"))
        return started.isoformat() if started else ""

    return max(items, key=sort_key)


_PLACEHOLDER_SLEEP_GRADES = {"NO_BIRTHDATE", "NOT_ENOUGH_DATA", "IN_PROGRESS", "ERROR"}


def _report_has_data(report: Any) -> bool:
    """Return True when a morning report contains real sleep measurements."""
    if not isinstance(report, dict):
        return False
    grade = to_text(report.get("sleepGrade"))
    if grade and grade.strip().upper() not in _PLACEHOLDER_SLEEP_GRADES:
        return True
    if any(
        to_num(report.get(key)) is not None
        for key in ("totalSleepMinutes", "wakings", "longestSleepSegmentMinutes")
    ):
        return True
    durations = report.get("sleepStateDurationsMinutes")
    return any(to_num(dig(durations, key)) is not None for key in ("15", "8", "1"))


def _sleep_window_valid(window: Any) -> bool:
    """Return False for the API's placeholder sleep window (no prediction)."""
    if not isinstance(window, dict):
        return False
    start = to_text(window.get("startTime"))
    end = to_text(window.get("endTime"))
    prediction = to_text(window.get("predictionId"))
    if prediction:
        return True
    if not start and not end:
        return False
    # Placeholder returned when no prediction exists:
    # startTime=2026-01-01T00:00:00+00:00, endTime=2026-01-01T03:00:00+00:00
    if (
        start
        and end
        and start[4:].startswith("-01-01T00:00:00")
        and end[4:].startswith("-01-01T03:00:00")
    ):
        return False
    return bool(start and end)


def _cry_report_finalized(cry: dict[str, Any]) -> bool:
    """Return True only when the cry report holds real, finalized data.

    While Owlet builds the night's report the payload can be
    ``nightQualityGrade: IN_PROGRESS`` with no event list (and occasionally a
    placeholder ``totalCryEvents: 0``); that must not replace the last
    finalized report. If an in-progress report already carries events, those
    events are shown (the event list is the source of truth for the count).
    """
    if isinstance(cry.get("cryEvents"), list) and cry["cryEvents"]:
        return True
    grade = to_text(cry.get("nightQualityGrade"))
    if grade:
        if grade.strip().upper() == "IN_PROGRESS":
            return False
        return True
    if any(
        to_num(dig(cry, "roomTemperature", key)) is not None
        for key in ("min", "avg", "max")
    ):
        return True
    if any(
        to_num(dig(cry, "roomHumidity", key)) is not None
        for key in ("min", "avg", "max")
    ):
        return True
    if to_num(cry.get("quietTime")) is not None:
        return True
    total = to_num(cry.get("totalCryEvents"))
    return total is not None and total > 0


def extract_cloud_profile(
    insights: Any,
    sleep_window: Any = None,
    sleep_sessions: Any = None,
) -> tuple[dict[str, Any], set[str]]:
    """Flatten a profile's cloud payloads.

    Returns ``(metrics, groups)``. Sensor groups are only added when the API
    actually returned data for them (``sleep``, ``health``, ``camera``, ``cry``,
    ``window``, ``sessions``), so entities are not created for empty/placeholder
    sections (for example a camera-only account without a sock or birthdate).
    """
    metrics: dict[str, Any] = {}
    groups: set[str] = set()
    insights = insights if isinstance(insights, dict) else {}

    # ----- Latest night's sleep report (morningReports) -----
    report = _latest_report(insights.get("morningReports"))
    if report:
        report_metrics: dict[str, Any] = {
            "sleep_grade": to_text(report.get("sleepGrade")),
            "total_sleep_minutes": to_num(report.get("totalSleepMinutes")),
            "wakings": to_num(report.get("wakings")),
            "longest_sleep_segment_minutes": to_num(
                report.get("longestSleepSegmentMinutes")
            ),
            "sleep_insight_title": to_text(report.get("sleepInsightTitle")),
            "sleep_insight": to_text(report.get("sleepInsight")),
            "sleep_position_insight": to_text(report.get("sleepPositionInsight")),
            "sleep_report_date": parse_date(report.get("reportDateStart")),
            "night_window_start": to_text(report.get("nightWindowStart")),
            "night_window_end": to_text(report.get("nightWindowEnd")),
        }
        durations = report.get("sleepStateDurationsMinutes")
        report_metrics["deep_sleep_minutes"] = to_num(dig(durations, "15"))
        report_metrics["light_sleep_minutes"] = to_num(dig(durations, "8"))
        report_metrics["awake_minutes"] = to_num(dig(durations, "1"))
        metrics.update(report_metrics)
        groups.add("sleep")

    # ----- Weekly sleep summary -----
    summary = insights.get("sleepSummary")
    if isinstance(summary, dict) and summary:
        summary_metrics: dict[str, Any] = {
            "sleep_grade_insight": to_text(summary.get("sleepGradeInsight")),
            "night_duration_avg": to_num(
                dig(summary, "nightDurationInsights", "weeklyAvg")
            ),
            "night_duration_trend": to_text(
                dig(summary, "nightDurationInsights", "trendInsight")
            ),
            "night_wakings_avg": to_num(
                dig(summary, "nightWakingsInsights", "wakingsAvg")
            ),
            "night_wakings_trend": to_text(
                dig(summary, "nightWakingsInsights", "trendInsight")
            ),
            "night_stretch_avg": to_num(
                dig(summary, "nightStretchInsights", "stretchDurationAvg")
            ),
            "night_stretch_trend": to_text(
                dig(summary, "nightStretchInsights", "trendInsight")
            ),
            "deep_sleep_pct_avg": to_num(
                dig(summary, "nightSleepCycleInsights", "deepPercentageAvg")
            ),
            "light_sleep_pct_avg": to_num(
                dig(summary, "nightSleepCycleInsights", "lightPercentageAvg")
            ),
            "awake_pct_avg": to_num(
                dig(summary, "nightSleepCycleInsights", "awakePercentageAvg")
            ),
            "night_cycle_trend": to_text(
                dig(summary, "nightSleepCycleInsights", "trendInsight")
            ),
            "core_sleep_onset_avg": to_text(
                dig(summary, "nightRoutineInsights", "coreSleepOnsetTimeAvg")
            ),
            "night_routine_trend": to_text(
                dig(summary, "nightRoutineInsights", "trendInsight")
            ),
        }
        if any(
            summary_metrics.get(key) is not None
            for key in (
                "night_duration_avg",
                "night_wakings_avg",
                "night_stretch_avg",
                "deep_sleep_pct_avg",
                "light_sleep_pct_avg",
                "awake_pct_avg",
            )
        ):
            metrics.update(summary_metrics)
            groups.add("sleep")

    # ----- Health summary (pulse rate / oxygen / sock wearing) -----
    health = insights.get("healthSummary")
    if isinstance(health, dict) and health:
        health_metrics: dict[str, Any] = {
            "health_todays_summary": to_text(health.get("todaysSummary")),
            "sock_wearing_score": to_num(health.get("sockWearingScore")),
            "age_in_weeks": to_num(health.get("ageInWeeks")),
            "pulse_rate_weekly_avg": to_num(
                dig(health, "pulseRateInsights", "weeklyAvg")
            ),
            "pulse_rate_trend": to_text(
                dig(health, "pulseRateInsights", "trendInsight")
            ),
            "pulse_rate_fun_insight": to_text(
                dig(health, "pulseRateInsights", "funInsight")
            ),
            "pulse_rate_comparative_insight": to_text(
                dig(health, "pulseRateInsights", "comparativeInsight")
            ),
            "oxygen_weekly_avg": to_num(
                dig(health, "oxygenInsights", "weeklyAvg")
            ),
            "oxygen_trend": to_text(dig(health, "oxygenInsights", "trendInsight")),
            "oxygen_fun_insight": to_text(
                dig(health, "oxygenInsights", "funInsight")
            ),
            "oxygen_comparative_insight": to_text(
                dig(health, "oxygenInsights", "comparativeInsight")
            ),
        }
        wearing = health_metrics.get("sock_wearing_score")
        has_health = (
            health_metrics.get("pulse_rate_weekly_avg") is not None
            or health_metrics.get("oxygen_weekly_avg") is not None
            or health_metrics.get("age_in_weeks") is not None
            or (isinstance(wearing, (int, float)) and wearing > 0)
        )
        if has_health:
            metrics.update(health_metrics)
            groups.add("health")

    # ----- Camera / room environment summary -----
    camera = insights.get("cameraSummary")
    if isinstance(camera, dict) and camera:
        env_metrics: dict[str, Any] = {
            "env_temperature_unit": to_text(camera.get("temperatureUnit")),
            "environment_insight": to_text(camera.get("environmentInsight")),
        }
        latest_day = _latest_env_day(camera.get("sevenDay"))
        for prefix, day_key, detail_key in _ENV_METRICS:
            _extract_env(env_metrics, camera, latest_day, prefix, day_key, detail_key)
        has_env = any(
            env_metrics.get(f"{prefix}_{field}") is not None
            for prefix, _day, _detail in _ENV_METRICS
            for field in (
                "avg",
                "min",
                "max",
                "weekly_avg",
                "weekly_min",
                "weekly_max",
                "history_avg",
            )
        ) or any(
            bool(env_metrics.get(f"{prefix}_{series}"))
            for prefix, _day, _detail in _ENV_METRICS
            for series in ("hourly", "daily")
        )
        if has_env:
            metrics.update(env_metrics)
            groups.add("camera")

    # ----- Cry report (only once Owlet has finalized the night's report) -----
    cry = insights.get("cryReport")
    if isinstance(cry, dict) and cry and _cry_report_finalized(cry):
        groups.add("cry")
        metrics["cry_report_date"] = parse_date(cry.get("reportDateStart"))
        metrics["cry_night_window_start"] = to_text(cry.get("nightWindowStart"))
        metrics["cry_night_window_end"] = to_text(cry.get("nightWindowEnd"))
        metrics["cry_night_quality"] = to_text(cry.get("nightQuality"))
        metrics["cry_night_quality_grade"] = to_text(cry.get("nightQualityGrade"))
        metrics["cry_insight_title"] = to_text(cry.get("cryInsightTitle"))
        metrics["cry_insight"] = to_text(cry.get("cryInsight"))
        metrics["cry_quiet_time"] = text_or_num(cry.get("quietTime"))
        metrics["cry_room_temperature_min"] = to_num(
            dig(cry, "roomTemperature", "min")
        )
        metrics["cry_room_temperature_avg"] = to_num(
            dig(cry, "roomTemperature", "avg")
        )
        metrics["cry_room_temperature_max"] = to_num(
            dig(cry, "roomTemperature", "max")
        )
        metrics["cry_room_humidity_min"] = to_num(dig(cry, "roomHumidity", "min"))
        metrics["cry_room_humidity_avg"] = to_num(dig(cry, "roomHumidity", "avg"))
        metrics["cry_room_humidity_max"] = to_num(dig(cry, "roomHumidity", "max"))
        cry_events: list[dict[str, Any]] = []
        raw_cry_events = cry.get("cryEvents")
        if isinstance(raw_cry_events, list):
            for item in raw_cry_events:
                if not isinstance(item, dict):
                    continue
                start = parse_dt(item.get("startTime"))
                end = parse_dt(item.get("endTime"))
                cry_events.append(
                    {
                        "start": start.isoformat() if start else None,
                        "end": end.isoformat() if end else None,
                        # Owlet reports the event duration in seconds (the
                        # app formats it as MM:SS).
                        "duration_seconds": to_num(item.get("duration")),
                        "room_temp": to_num(item.get("roomTemp")),
                        "has_clip": bool(item.get("kinesisVideoStream")),
                    }
                )
            cry_events.sort(key=lambda item: item.get("start") or "")
        metrics["cry_events"] = cry_events
        # The event list is the source of truth: Owlet can report
        # totalCryEvents: 0 (or omit it) while cryEvents already contains the
        # night's crying episodes (in-progress reports and some finalized
        # ones). Keep a larger declared total when the list is truncated.
        declared_total = to_num(cry.get("totalCryEvents"))
        if declared_total is None:
            total_events = (
                len(cry_events) if isinstance(raw_cry_events, list) else None
            )
        else:
            total_events = max(int(declared_total), len(cry_events))
        metrics["cry_total_events"] = total_events
        metrics["cry_clip_count"] = sum(1 for item in cry_events if item["has_clip"])

    # ----- Sleep window (prediction; ignore the placeholder response) -----
    if _sleep_window_valid(sleep_window):
        groups.add("window")
        metrics["sleep_window_name"] = to_text(sleep_window.get("name"))
        metrics["sleep_window_start"] = text_or_num(sleep_window.get("startTime"))
        metrics["sleep_window_end"] = text_or_num(sleep_window.get("endTime"))
        metrics["sleep_window_prediction_id"] = to_text(
            sleep_window.get("predictionId")
        )

    # ----- Sleep sessions -----
    days = sleep_sessions.get("owletDays") if isinstance(sleep_sessions, dict) else None
    if isinstance(days, list) and days:
        day = _latest_sleep_day(days)
        sessions = day.get("sleepSessions") if isinstance(day, dict) else None
        if isinstance(sessions, list) and sessions:
            groups.add("sessions")
            metrics["sleep_session_count"] = len(sessions)
            metrics["sleep_cumulative_minutes"] = to_num(
                day.get("sleepCumulativeMinutes")
            )
            latest = _latest_session(sessions)
            if latest:
                start = parse_dt(latest.get("startTime"))
                end = parse_dt(latest.get("endTime"))
                metrics["last_sleep_start"] = start
                metrics["last_sleep_end"] = end
                metrics["last_sleep_type"] = to_text(latest.get("sessionType"))
                metrics["last_sleep_origin"] = to_text(latest.get("origin"))
                if isinstance(latest.get("inProgress"), bool):
                    metrics["sleep_in_progress"] = latest["inProgress"]
                if start and end:
                    metrics["last_sleep_minutes"] = round(
                        (end - start).total_seconds() / 60
                    )

    return metrics, groups


# ---------------------------------------------------------------------------
# Camera video clips (Owlet REST list + Kinesis Video stream references)
# ---------------------------------------------------------------------------
CLIP_EVENT_LABELS: dict[str, str] = {
    "EVENT_TYPE_SERVICE_CAMERA_MOTION": "motion",
    "EVENT_TYPE_SERVICE_CAMERA_SOUND": "sound",
    "EVENT_TYPE_SERVICE_CAMERA_CRYING": "crying",
    "EVENT_TYPE_SERVICE_CAMERA_CRY": "crying",
}


def clip_event_label(value: Any) -> str | None:
    """Turn an Owlet clip event type into a short label."""
    text = to_text(value)
    if text is None:
        return None
    return CLIP_EVENT_LABELS.get(text, text)


@dataclass(frozen=True)
class ClipInfo:
    """One recorded camera clip stored in AWS Kinesis Video Streams."""

    stream: str
    start: datetime
    end: datetime
    expire: datetime | None = None
    name: str | None = None
    event_type: str | None = None
    event_label: str | None = None
    event_name: str | None = None
    event_start: datetime | None = None
    service: str | None = None
    profile: str | None = None
    is_premium: bool | None = None


def parse_clips(payload: Any) -> list[ClipInfo]:
    """Parse the Owlet clips response into ClipInfo objects sorted by start."""
    if isinstance(payload, dict):
        items = payload.get("clips")
    else:
        items = payload
    if not isinstance(items, list):
        return []
    clips: list[ClipInfo] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        stream = to_text(item.get("kinesisVideoStream"))
        start = parse_dt(item.get("startTime"))
        end = parse_dt(item.get("endTime"))
        if not stream or start is None or end is None:
            continue
        event = item.get("event") if isinstance(item.get("event"), dict) else {}
        event_type = to_text(event.get("eventType"))
        is_premium = item.get("isPremium")
        clips.append(
            ClipInfo(
                stream=stream,
                start=start,
                end=end,
                expire=parse_dt(item.get("expireTime")),
                name=to_text(item.get("name")),
                event_type=event_type,
                event_label=clip_event_label(event_type),
                event_name=to_text(event.get("name")),
                event_start=parse_dt(event.get("startTime")),
                service=to_text(item.get("service")),
                profile=to_text(item.get("profile")),
                is_premium=is_premium if isinstance(is_premium, bool) else None,
            )
        )
    clips.sort(key=lambda clip: clip.start)
    return clips


def extract_clip_metrics(clips: list[ClipInfo] | None) -> dict[str, Any]:
    """Flatten the clip list into sensor-friendly metrics."""
    if clips is None:
        return {}
    latest = clips[-1] if clips else None
    return {
        "clip_count": len(clips),
        "latest_clip_start": latest.start if latest else None,
        "latest_clip_end": latest.end if latest else None,
        "latest_clip_event": latest.event_label if latest else None,
        "latest_clip_name": latest.name if latest else None,
        "latest_clip_stream": latest.stream if latest else None,
    }
