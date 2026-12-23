"""Declarative entity specs for Owlet Connect sensors.

All native Home Assistant metadata (units, device classes, precision,
attributes, diagnostic/enabled defaults) lives here, separate from the
entity implementations in ``sensor.py`` so specs can be inspected and tested
without importing coordinator/entity code.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorStateClass,
)
from homeassistant.const import (
    LIGHT_LUX,
    PERCENTAGE,
    SIGNAL_STRENGTH_DECIBELS_MILLIWATT,
    EntityCategory,
    UnitOfSoundPressure,
    UnitOfTemperature,
    UnitOfTime,
)


@dataclass(frozen=True)
class CloudSensorSpec:
    key: str
    name: str
    group: str
    unit: str | None = None
    device_class: SensorDeviceClass | None = None
    state_class: SensorStateClass | None = None
    icon: str | None = None
    enabled_default: bool = True
    diagnostic: bool = False
    suggested_display_precision: int | None = None
    dynamic_unit: str | None = None
    attributes: tuple[tuple[str, str], ...] = ()


@dataclass(frozen=True)
class BridgeSensorSpec:
    """Live room sensor published by an Owlet-To-Rtsp bridge."""

    key: str
    name: str
    unit: str | None = None
    device_class: SensorDeviceClass | None = None
    state_class: SensorStateClass | None = None
    icon: str | None = None
    diagnostic: bool = False
    suggested_display_precision: int | None = None


@dataclass(frozen=True)
class LiveSensorSpec:
    key: str
    name: str
    unit: str | None = None
    device_class: SensorDeviceClass | None = None
    state_class: SensorStateClass | None = None
    icon: str | None = None
    enabled_default: bool = True
    diagnostic: bool = False
    kind: str = "vitals"  # "vitals" | "sleep_state" | "body_position" | "updated_at"
    attribute_key: str | None = None
    options: tuple[str, ...] | None = None
    suggested_display_precision: int | None = None


SLEEP_STATE_OPTIONS: tuple[str, ...] = (
    "unknown",
    "awake",
    "light_sleep",
    "deep_sleep",
)
BODY_POSITION_OPTIONS: tuple[str, ...] = (
    "on_back",
    "side",
    "tummy",
    "moving",
    "no_data",
    "undetected",
    "unknown",
)


_MEAS = SensorStateClass.MEASUREMENT
_DURATION = SensorDeviceClass.DURATION
_TIMESTAMP = SensorDeviceClass.TIMESTAMP

def _env_attrs(prefix: str) -> tuple[tuple[str, str], ...]:
    """Attribute mapping of a primary room-environment sensor.

    The primary cloud sensor is the selected day's daily average (``date``);
    ``min``/``max`` are that day's range while ``weekly_average`` and
    ``history_average`` come from Owlet's longer-term summaries.
    """
    return (
        (f"{prefix}_condition", "condition"),
        (f"{prefix}_date", "date"),
        (f"{prefix}_min", "min"),
        (f"{prefix}_max", "max"),
        (f"{prefix}_weekly_avg", "weekly_average"),
        (f"{prefix}_weekly_avg_condition", "weekly_average_condition"),
        (f"{prefix}_history_avg", "history_average"),
        (f"{prefix}_trend", "trend"),
        (f"{prefix}_insight", "insight"),
        (f"{prefix}_daily", "daily"),
        (f"{prefix}_hourly", "hourly"),
    )


_TEMP_ATTRS = _env_attrs("env_temperature")
_HUMIDITY_ATTRS = _env_attrs("env_humidity")
_NOISE_ATTRS = _env_attrs("env_noise")

CLOUD_SENSOR_SPECS: tuple[CloudSensorSpec, ...] = (
    # ----- Sleep (latest morning report) -----
    CloudSensorSpec(
        "sleep_grade", "Sleep grade", "sleep",
        icon="mdi:star-circle",
        attributes=(("sleep_report_date", "report_date"),),
    ),
    CloudSensorSpec(
        "total_sleep_minutes", "Total sleep", "sleep",
        unit=UnitOfTime.MINUTES, device_class=_DURATION, state_class=_MEAS, icon="mdi:sleep",
    ),
    CloudSensorSpec(
        "wakings", "Night wakings", "sleep",
        state_class=_MEAS, icon="mdi:weather-night",
    ),
    CloudSensorSpec(
        "longest_sleep_segment_minutes", "Longest sleep segment", "sleep",
        unit=UnitOfTime.MINUTES, device_class=_DURATION, state_class=_MEAS,
        icon="mdi:timeline-clock",
    ),
    CloudSensorSpec(
        "deep_sleep_minutes", "Deep sleep", "sleep",
        unit=UnitOfTime.MINUTES, device_class=_DURATION, state_class=_MEAS, icon="mdi:sleep",
    ),
    CloudSensorSpec(
        "light_sleep_minutes", "Light sleep", "sleep",
        unit=UnitOfTime.MINUTES, device_class=_DURATION, state_class=_MEAS, icon="mdi:sleep",
    ),
    CloudSensorSpec(
        "awake_minutes", "Awake time", "sleep",
        unit=UnitOfTime.MINUTES, device_class=_DURATION, state_class=_MEAS,
        icon="mdi:eye-outline",
    ),
    CloudSensorSpec(
        "sleep_insight_title", "Sleep insight title", "sleep",
        icon="mdi:lightbulb-on-outline", enabled_default=False,
    ),
    CloudSensorSpec(
        "sleep_insight", "Sleep insight", "sleep",
        icon="mdi:lightbulb-on-outline", enabled_default=False,
        attributes=(("sleep_position_insight", "position_insight"),),
    ),
    # ----- Sleep summary (7-night trends) -----
    CloudSensorSpec(
        "night_duration_avg", "Night sleep (7-night average)", "sleep",
        unit=UnitOfTime.MINUTES, device_class=_DURATION, state_class=_MEAS,
        icon="mdi:calendar-week",
    ),
    CloudSensorSpec(
        "night_wakings_avg", "Night wakings (7-night average)", "sleep",
        state_class=_MEAS, icon="mdi:weather-night",
    ),
    CloudSensorSpec(
        "night_stretch_avg", "Longest stretch (7-night average)", "sleep",
        unit=UnitOfTime.MINUTES, device_class=_DURATION, state_class=_MEAS,
        icon="mdi:timeline-clock",
    ),
    CloudSensorSpec(
        "deep_sleep_pct_avg", "Deep sleep average", "sleep",
        unit=PERCENTAGE, state_class=_MEAS, icon="mdi:sleep",
    ),
    CloudSensorSpec(
        "light_sleep_pct_avg", "Light sleep average", "sleep",
        unit=PERCENTAGE, state_class=_MEAS, icon="mdi:sleep",
    ),
    CloudSensorSpec(
        "awake_pct_avg", "Awake average", "sleep",
        unit=PERCENTAGE, state_class=_MEAS, icon="mdi:eye-outline",
    ),
    CloudSensorSpec(
        "core_sleep_onset_avg", "Core sleep onset average", "sleep",
        icon="mdi:clock-start",
    ),
    CloudSensorSpec(
        "sleep_grade_insight", "Sleep grade insight", "sleep",
        icon="mdi:lightbulb-on-outline", enabled_default=False,
    ),
    # ----- Health summary -----
    CloudSensorSpec(
        "sock_wearing_score", "Sock wearing score", "health",
        unit=PERCENTAGE, state_class=_MEAS, icon="mdi:percent",
    ),
    CloudSensorSpec(
        "age_in_weeks", "Age in weeks", "health",
        unit=UnitOfTime.WEEKS, state_class=_MEAS, icon="mdi:calendar-clock",
    ),
    CloudSensorSpec(
        "pulse_rate_weekly_avg", "Pulse rate (7-night average)", "health",
        unit="bpm", state_class=_MEAS, icon="mdi:heart-pulse",
    ),
    CloudSensorSpec(
        "oxygen_weekly_avg", "Oxygen (7-night average)", "health",
        unit=PERCENTAGE, state_class=_MEAS, icon="mdi:lungs",
    ),
    CloudSensorSpec(
        "pulse_rate_trend", "Pulse rate trend", "health",
        icon="mdi:trending-up", enabled_default=False,
        attributes=(("pulse_rate_fun_insight", "fun_insight"),
                    ("pulse_rate_comparative_insight", "comparative_insight")),
    ),
    CloudSensorSpec(
        "oxygen_trend", "Oxygen trend", "health",
        icon="mdi:trending-up", enabled_default=False,
        attributes=(("oxygen_fun_insight", "fun_insight"),
                    ("oxygen_comparative_insight", "comparative_insight")),
    ),
    CloudSensorSpec(
        "health_todays_summary", "Today's health summary", "health",
        icon="mdi:text-box-outline", enabled_default=False,
    ),
    # ----- Camera / room environment summary -----
    CloudSensorSpec(
        "env_temperature_avg", "Room temperature (today avg)", "camera",
        device_class=SensorDeviceClass.TEMPERATURE, state_class=_MEAS,
        dynamic_unit="temperature", icon="mdi:thermometer",
        attributes=_TEMP_ATTRS,
    ),
    CloudSensorSpec(
        "env_humidity_avg", "Room humidity (today avg)", "camera",
        unit=PERCENTAGE, device_class=SensorDeviceClass.HUMIDITY, state_class=_MEAS,
        icon="mdi:water-percent", attributes=_HUMIDITY_ATTRS,
    ),
    CloudSensorSpec(
        "env_noise_avg", "Room noise (today avg)", "camera",
        unit=UnitOfSoundPressure.DECIBEL, device_class=SensorDeviceClass.SOUND_PRESSURE,
        state_class=_MEAS, icon="mdi:volume-high", attributes=_NOISE_ATTRS,
    ),
    CloudSensorSpec(
        "environment_insight", "Room environment insight", "camera",
        icon="mdi:lightbulb-on-outline", enabled_default=False,
    ),
    # Weekly / history statistics of each room-environment measurement.
    CloudSensorSpec(
        "env_temperature_weekly_min", "Room temperature weekly minimum", "camera",
        device_class=SensorDeviceClass.TEMPERATURE, state_class=_MEAS,
        dynamic_unit="temperature", icon="mdi:thermometer-low",
        attributes=(("env_temperature_weekly_min_condition", "condition"),),
    ),
    CloudSensorSpec(
        "env_temperature_weekly_max", "Room temperature weekly maximum", "camera",
        device_class=SensorDeviceClass.TEMPERATURE, state_class=_MEAS,
        dynamic_unit="temperature", icon="mdi:thermometer-high",
        attributes=(("env_temperature_weekly_max_condition", "condition"),),
    ),
    CloudSensorSpec(
        "env_temperature_history_avg", "Room temperature history average", "camera",
        device_class=SensorDeviceClass.TEMPERATURE, state_class=_MEAS,
        dynamic_unit="temperature", icon="mdi:thermometer",
        attributes=(("env_temperature_history_avg_condition", "condition"),),
    ),
    CloudSensorSpec(
        "env_humidity_weekly_min", "Room humidity weekly minimum", "camera",
        unit=PERCENTAGE, device_class=SensorDeviceClass.HUMIDITY, state_class=_MEAS,
        icon="mdi:water-percent",
        attributes=(("env_humidity_weekly_min_condition", "condition"),),
    ),
    CloudSensorSpec(
        "env_humidity_weekly_max", "Room humidity weekly maximum", "camera",
        unit=PERCENTAGE, device_class=SensorDeviceClass.HUMIDITY, state_class=_MEAS,
        icon="mdi:water-percent",
        attributes=(("env_humidity_weekly_max_condition", "condition"),),
    ),
    CloudSensorSpec(
        "env_humidity_history_avg", "Room humidity history average", "camera",
        unit=PERCENTAGE, device_class=SensorDeviceClass.HUMIDITY, state_class=_MEAS,
        icon="mdi:water-percent",
        attributes=(("env_humidity_history_avg_condition", "condition"),),
    ),
    CloudSensorSpec(
        "env_noise_weekly_min", "Room noise weekly minimum", "camera",
        unit=UnitOfSoundPressure.DECIBEL, device_class=SensorDeviceClass.SOUND_PRESSURE,
        state_class=_MEAS, icon="mdi:volume-low",
        attributes=(("env_noise_weekly_min_condition", "condition"),),
    ),
    CloudSensorSpec(
        "env_noise_weekly_max", "Room noise weekly maximum", "camera",
        unit=UnitOfSoundPressure.DECIBEL, device_class=SensorDeviceClass.SOUND_PRESSURE,
        state_class=_MEAS, icon="mdi:volume-high",
        attributes=(("env_noise_weekly_max_condition", "condition"),),
    ),
    CloudSensorSpec(
        "env_noise_history_avg", "Room noise history average", "camera",
        unit=UnitOfSoundPressure.DECIBEL, device_class=SensorDeviceClass.SOUND_PRESSURE,
        state_class=_MEAS, icon="mdi:volume-medium",
        attributes=(("env_noise_history_avg_condition", "condition"),),
    ),
    # ----- Cry report -----
    CloudSensorSpec(
        "cry_total_events", "Cry events", "cry",
        state_class=_MEAS, icon="mdi:account-voice",
        attributes=(
            ("cry_clip_count", "clip_count"),
            ("cry_events", "events"),
            ("cry_report_date", "report_date"),
            ("cry_night_window_start", "night_window_start"),
            ("cry_night_window_end", "night_window_end"),
            ("cry_room_temperature_min", "room_temperature_min"),
            ("cry_room_temperature_avg", "room_temperature_avg"),
            ("cry_room_temperature_max", "room_temperature_max"),
            ("cry_room_humidity_min", "room_humidity_min"),
            ("cry_room_humidity_avg", "room_humidity_avg"),
            ("cry_room_humidity_max", "room_humidity_max"),
            ("env_temperature_unit", "room_temperature_unit"),
        ),
    ),
    CloudSensorSpec(
        "cry_night_quality_grade", "Cry night quality grade", "cry",
        icon="mdi:star-circle",
    ),
    CloudSensorSpec(
        "cry_night_quality", "Cry night quality", "cry",
        icon="mdi:information-outline", enabled_default=False,
    ),
    CloudSensorSpec(
        "cry_quiet_time", "Cry quiet time", "cry",
        unit=UnitOfTime.MINUTES, device_class=_DURATION, state_class=_MEAS,
        icon="mdi:volume-off",
    ),
    CloudSensorSpec(
        "cry_insight_title", "Cry insight title", "cry",
        icon="mdi:lightbulb-on-outline", enabled_default=False,
    ),
    CloudSensorSpec(
        "cry_insight", "Cry insight", "cry",
        icon="mdi:lightbulb-on-outline", enabled_default=False,
    ),
    # ----- Recorded camera clips (AWS Kinesis Video) -----
    CloudSensorSpec(
        "latest_clip_start", "Latest camera clip", "clips",
        device_class=_TIMESTAMP, icon="mdi:movie-open-outline",
        attributes=(
            ("latest_clip_end", "end"),
            ("latest_clip_event", "event"),
            ("latest_clip_name", "name"),
            ("latest_clip_stream", "stream"),
        ),
    ),
    CloudSensorSpec(
        "latest_clip_event", "Latest camera clip event", "clips",
        icon="mdi:motion-sensor",
    ),
    CloudSensorSpec(
        "clip_count", "Camera clips (last 7 days)", "clips",
        state_class=_MEAS, icon="mdi:filmstrip", enabled_default=False,
    ),
    # ----- Predicted sleep window -----
    CloudSensorSpec(
        "sleep_window_start", "Predicted sleep window start", "window",
        icon="mdi:clock-start",
        attributes=(("sleep_window_name", "name"),
                    ("sleep_window_prediction_id", "prediction_id")),
    ),
    CloudSensorSpec(
        "sleep_window_end", "Predicted sleep window end", "window",
        icon="mdi:clock-end",
    ),
    # ----- Sleep sessions -----
    CloudSensorSpec(
        "last_sleep_start", "Last sleep start", "sessions",
        device_class=_TIMESTAMP, icon="mdi:clock-start",
    ),
    CloudSensorSpec(
        "last_sleep_end", "Last sleep end", "sessions",
        device_class=_TIMESTAMP, icon="mdi:clock-end",
    ),
    CloudSensorSpec(
        "last_sleep_minutes", "Last sleep duration", "sessions",
        unit=UnitOfTime.MINUTES, device_class=_DURATION, state_class=_MEAS,
        icon="mdi:timer-outline",
    ),
    CloudSensorSpec(
        "last_sleep_type", "Last sleep type", "sessions",
        icon="mdi:weather-night",
    ),
    CloudSensorSpec(
        "sleep_cumulative_minutes", "Sleep (latest day)", "sessions",
        unit=UnitOfTime.MINUTES, device_class=_DURATION, state_class=_MEAS,
        icon="mdi:calendar-today", enabled_default=False,
    ),
    CloudSensorSpec(
        "sleep_session_count", "Sleep sessions (latest day)", "sessions",
        state_class=_MEAS, icon="mdi:format-list-numbered",
        enabled_default=False,
    ),
    CloudSensorSpec(
        "last_sleep_origin", "Last sleep origin", "sessions",
        icon="mdi:information-outline", enabled_default=False,
        diagnostic=True,
    ),
)


@dataclass(frozen=True)
class NativeSensorSpec:
    """Live room sensor emitted by the embedded native TUTK helper."""

    attr: str
    name: str
    unit: str | None = None
    device_class: SensorDeviceClass | None = None
    state_class: SensorStateClass | None = None
    icon: str | None = None
    diagnostic: bool = False
    suggested_display_precision: int | None = None


NATIVE_SENSOR_SPECS: tuple[NativeSensorSpec, ...] = (
    NativeSensorSpec(
        "temperature", "Room temperature (live)",
        unit=UnitOfTemperature.CELSIUS,
        device_class=SensorDeviceClass.TEMPERATURE, state_class=_MEAS,
        icon="mdi:thermometer",
    ),
    NativeSensorSpec(
        "humidity", "Room humidity (live)", unit=PERCENTAGE,
        device_class=SensorDeviceClass.HUMIDITY, state_class=_MEAS,
        icon="mdi:water-percent",
    ),
    NativeSensorSpec(
        "sound_level", "Room noise (live)", unit=UnitOfSoundPressure.DECIBEL,
        device_class=SensorDeviceClass.SOUND_PRESSURE, state_class=_MEAS,
        icon="mdi:volume-high",
    ),
    NativeSensorSpec(
        "illuminance", "Room brightness (live)", unit=LIGHT_LUX,
        device_class=SensorDeviceClass.ILLUMINANCE, state_class=_MEAS,
        icon="mdi:brightness-6",
    ),
    NativeSensorSpec(
        "wifi_signal", "Camera Wi-Fi signal (live)",
        unit=SIGNAL_STRENGTH_DECIBELS_MILLIWATT,
        device_class=SensorDeviceClass.SIGNAL_STRENGTH, state_class=_MEAS,
        icon="mdi:wifi", diagnostic=True,
    ),
)


BRIDGE_SENSOR_SPECS: tuple[BridgeSensorSpec, ...] = (
    BridgeSensorSpec(
        "temperature", "Room temperature (bridge)", unit=UnitOfTemperature.CELSIUS,
        device_class=SensorDeviceClass.TEMPERATURE, state_class=_MEAS,
        icon="mdi:thermometer",
    ),
    BridgeSensorSpec(
        "humidity", "Room humidity (bridge)", unit=PERCENTAGE,
        device_class=SensorDeviceClass.HUMIDITY, state_class=_MEAS,
        icon="mdi:water-percent",
    ),
    BridgeSensorSpec(
        "noise", "Room noise (bridge)", unit=UnitOfSoundPressure.DECIBEL,
        device_class=SensorDeviceClass.SOUND_PRESSURE, state_class=_MEAS,
        icon="mdi:volume-high",
    ),
    BridgeSensorSpec(
        "brightness", "Room brightness (bridge)", unit=LIGHT_LUX,
        device_class=SensorDeviceClass.ILLUMINANCE, state_class=_MEAS,
        icon="mdi:brightness-6",
    ),
    BridgeSensorSpec(
        "wifi_rssi", "Camera Wi-Fi signal (bridge)",
        unit=SIGNAL_STRENGTH_DECIBELS_MILLIWATT,
        device_class=SensorDeviceClass.SIGNAL_STRENGTH, state_class=_MEAS,
        icon="mdi:wifi", diagnostic=True,
    ),
)


LIVE_SENSOR_SPECS: tuple[LiveSensorSpec, ...] = (
    LiveSensorSpec(
        "ox", "Oxygen saturation", unit=PERCENTAGE, state_class=_MEAS,
        icon="mdi:lungs",
    ),
    LiveSensorSpec(
        "hr", "Heart rate", unit="bpm", state_class=_MEAS,
        icon="mdi:heart-pulse",
    ),
    LiveSensorSpec(
        "oxta", "Oxygen 10-minute average", unit=PERCENTAGE, state_class=_MEAS,
        icon="mdi:lungs",
    ),
    LiveSensorSpec(
        "st", "Skin temperature", unit=UnitOfTemperature.CELSIUS,
        device_class=SensorDeviceClass.TEMPERATURE, state_class=_MEAS,
        icon="mdi:thermometer",
    ),
    LiveSensorSpec(
        "updated_at", "Last reading", device_class=_TIMESTAMP, kind="updated_at",
        icon="mdi:clock-outline", diagnostic=True,
    ),
    LiveSensorSpec(
        "pi", "Perfusion index", state_class=_MEAS, icon="mdi:chart-bell-curve",
    ),
    LiveSensorSpec(
        "ss", "Sleep state", device_class=SensorDeviceClass.ENUM, kind="sleep_state",
        icon="mdi:sleep", options=SLEEP_STATE_OPTIONS,
    ),
    LiveSensorSpec(
        "bp", "Body position", device_class=SensorDeviceClass.ENUM,
        kind="body_position", icon="mdi:baby", options=BODY_POSITION_OPTIONS,
    ),
    LiveSensorSpec(
        "bat", "Sock battery", unit=PERCENTAGE, device_class=SensorDeviceClass.BATTERY,
        state_class=_MEAS,
    ),
    LiveSensorSpec(
        "btt", "Battery time remaining (raw)", state_class=_MEAS,
        icon="mdi:timer-sand",
    ),
    LiveSensorSpec(
        "mv", "Movement", state_class=_MEAS, icon="mdi:run",
        enabled_default=False,
    ),
    LiveSensorSpec(
        "mvb", "Movement bucket", icon="mdi:run-fast",
        enabled_default=False, diagnostic=True,
    ),
    LiveSensorSpec(
        "chg", "Charging status", icon="mdi:battery-charging",
        enabled_default=False, diagnostic=True,
    ),
    LiveSensorSpec(
        "sc", "Sock connection status", icon="mdi:bluetooth-connect",
        enabled_default=False, diagnostic=True,
    ),
    LiveSensorSpec(
        "bso", "Base station on (raw)", icon="mdi:power",
        enabled_default=False, diagnostic=True,
    ),
    LiveSensorSpec(
        "bsb", "Base station battery (raw)", state_class=_MEAS,
        icon="mdi:battery", enabled_default=False, diagnostic=True,
    ),
    LiveSensorSpec(
        "alrt", "Active alerts bitmask", icon="mdi:alert-circle-outline",
        enabled_default=False, diagnostic=True,
    ),
    LiveSensorSpec(
        "aps", "Alerts paused", icon="mdi:bell-off",
        enabled_default=False, diagnostic=True,
    ),
    LiveSensorSpec(
        "aem", "Alarm enable bitmask", icon="mdi:bell-ring",
        enabled_default=False, diagnostic=True,
    ),
    LiveSensorSpec(
        "hrl", "Low heart rate threshold", unit="bpm", state_class=_MEAS,
        icon="mdi:heart-minus", enabled_default=False, diagnostic=True,
    ),
    LiveSensorSpec(
        "hrh", "High heart rate threshold", unit="bpm", state_class=_MEAS,
        icon="mdi:heart-plus", enabled_default=False, diagnostic=True,
    ),
    LiveSensorSpec(
        "oxl", "Low oxygen threshold", unit=PERCENTAGE, state_class=_MEAS,
        icon="mdi:lungs", enabled_default=False, diagnostic=True,
    ),
    LiveSensorSpec(
        "oxh", "High oxygen threshold", unit=PERCENTAGE, state_class=_MEAS,
        icon="mdi:lungs", enabled_default=False, diagnostic=True,
    ),
    LiveSensorSpec(
        "onm", "Wellness alert", icon="mdi:alert-outline",
        enabled_default=False, diagnostic=True,
    ),
    LiveSensorSpec(
        "mrs", "Recovery mode status", icon="mdi:backup-restore",
        enabled_default=False, diagnostic=True,
    ),
    LiveSensorSpec(
        "mst", "Monitoring start time (raw)", icon="mdi:clock-start",
        enabled_default=False, diagnostic=True,
    ),
    LiveSensorSpec(
        "mts", "Monitoring time session", icon="mdi:timer-outline",
        enabled_default=False, diagnostic=True,
    ),
    LiveSensorSpec(
        "hw", "Hardware version", icon="mdi:chip",
        enabled_default=False, diagnostic=True,
    ),
    LiveSensorSpec(
        "rsi", "Bluetooth signal",
        unit=SIGNAL_STRENGTH_DECIBELS_MILLIWATT,
        device_class=SensorDeviceClass.SIGNAL_STRENGTH, state_class=_MEAS,
        icon="mdi:signal", enabled_default=False, diagnostic=True,
    ),
    LiveSensorSpec(
        "srf", "Sock readings flag", icon="mdi:flag-outline",
        enabled_default=False, diagnostic=True,
    ),
    LiveSensorSpec(
        "sb", "Soft brick status", icon="mdi:alert-octagon-outline",
        enabled_default=False, diagnostic=True,
    ),
    LiveSensorSpec(
        "ota", "Firmware update status", icon="mdi:update",
        enabled_default=False, diagnostic=True,
    ),
)


def _suggested_precision(spec: Any) -> int | None:
    """Return a sensible display precision for native Home Assistant formatting."""
    explicit = getattr(spec, "suggested_display_precision", None)
    if explicit is not None:
        return explicit
    device_class = getattr(spec, "device_class", None)
    if device_class in (
        SensorDeviceClass.TEMPERATURE,
        SensorDeviceClass.HUMIDITY,
        SensorDeviceClass.SOUND_PRESSURE,
    ):
        return 1
    if device_class in (
        SensorDeviceClass.ILLUMINANCE,
        SensorDeviceClass.SIGNAL_STRENGTH,
        SensorDeviceClass.BATTERY,
        SensorDeviceClass.DURATION,
    ):
        return 0
    if getattr(spec, "state_class", None) == SensorStateClass.MEASUREMENT:
        return 0
    return None


def _apply_sensor_spec(entity: SensorEntity, spec: Any) -> None:
    """Apply shared Home Assistant sensor metadata from a spec dataclass."""
    entity._attr_has_entity_name = True
    entity._attr_name = spec.name
    entity._attr_icon = getattr(spec, "icon", None)
    entity._attr_native_unit_of_measurement = getattr(spec, "unit", None)
    entity._attr_device_class = getattr(spec, "device_class", None)
    entity._attr_state_class = getattr(spec, "state_class", None)
    precision = _suggested_precision(spec)
    if precision is not None:
        entity._attr_suggested_display_precision = precision
    entity._attr_entity_registry_enabled_default = getattr(
        spec, "enabled_default", True
    )
    if getattr(spec, "diagnostic", False):
        entity._attr_entity_category = EntityCategory.DIAGNOSTIC
