"""Sensor entities for Owlet Connect.

Two families of sensors are exposed:

* Cloud sensors (per child profile) built from the Owlet REST insights,
  sleep-window and sleep-session data.
* Live sock sensors (per sock DSN) built from the Ayla ``REAL_TIME_VITALS``
  property (oxygen, heart rate, skin temperature, battery, ...).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from typing import Any

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorStateClass,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import (
    LIGHT_LUX,
    PERCENTAGE,
    SIGNAL_STRENGTH_DECIBELS_MILLIWATT,
    EntityCategory,
    UnitOfSoundPressure,
    UnitOfTemperature,
    UnitOfTime,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .bridge import OwletBridgeCoordinator
from .coordinator import (
    OwletAylaCoordinator,
    OwletCloudCoordinator,
    OwletRuntimeData,
)
from .entity import profile_device_info, sock_device_info
from .extract import BODY_POSITION_LABELS, SLEEP_STATE_LABELS


# ---------------------------------------------------------------------------
# Specs
# ---------------------------------------------------------------------------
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


# ---------------------------------------------------------------------------
# Entities
# ---------------------------------------------------------------------------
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


class _OwletSensorBase(SensorEntity):
    """Shared attribute setup for the sensor entities."""

    _spec: CloudSensorSpec | LiveSensorSpec

    def _apply_spec(self, spec: CloudSensorSpec | LiveSensorSpec) -> None:
        self._spec = spec
        _apply_sensor_spec(self, spec)


class OwletCloudSensor(_OwletSensorBase, CoordinatorEntity[OwletCloudCoordinator]):
    """A sensor backed by Owlet cloud data for one profile."""

    def __init__(
        self,
        runtime: OwletRuntimeData,
        profile_id: str,
        spec: CloudSensorSpec,
    ) -> None:
        CoordinatorEntity.__init__(self, runtime.cloud)
        self._runtime = runtime
        self._profile_id = profile_id
        self._apply_spec(spec)
        self._attr_unique_id = (
            f"{runtime.entry_id}_profile_{profile_id}_{spec.key}"
        )

    @property
    def device_info(self):
        return profile_device_info(self._runtime, self._profile_id)

    @property
    def _metrics(self) -> dict[str, Any]:
        data = self.coordinator.data
        if data is None:
            return {}
        profile = data.profile_data.get(self._profile_id)
        return profile.metrics if profile else {}

    @property
    def native_value(self) -> Any:
        return self._metrics.get(self._spec.key)

    @property
    def native_unit_of_measurement(self) -> str | None:
        spec = self._spec
        assert isinstance(spec, CloudSensorSpec)
        if spec.dynamic_unit == "temperature":
            unit = self._metrics.get("env_temperature_unit")
            if isinstance(unit, str) and unit.strip():
                return (
                    UnitOfTemperature.CELSIUS
                    if unit.strip().upper().startswith("C")
                    else UnitOfTemperature.FAHRENHEIT
                )
            return None
        return spec.unit

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        spec = self._spec
        if not isinstance(spec, CloudSensorSpec) or not spec.attributes:
            return None
        metrics = self._metrics
        attrs: dict[str, Any] = {}
        for metric_key, attr_name in spec.attributes:
            value = metrics.get(metric_key)
            if isinstance(value, (datetime, date)):
                value = value.isoformat()
            if value is not None:
                attrs[attr_name] = value
        return attrs or None


class OwletLiveSensor(_OwletSensorBase, CoordinatorEntity[OwletAylaCoordinator]):
    """A sensor backed by the sock's live Ayla properties."""

    def __init__(
        self,
        runtime: OwletRuntimeData,
        dsn: str,
        spec: LiveSensorSpec,
    ) -> None:
        assert runtime.ayla is not None
        CoordinatorEntity.__init__(self, runtime.ayla)
        self._runtime = runtime
        self._dsn = dsn
        self._apply_spec(spec)
        if spec.options is not None:
            self._attr_options = list(spec.options)
        self._attr_unique_id = f"{runtime.entry_id}_sock_{dsn}_{spec.key}"

    @property
    def device_info(self):
        return sock_device_info(self._runtime, self._dsn)

    @property
    def _sock(self):
        data = self.coordinator.data
        return data.get(self._dsn) if data else None

    @property
    def _metrics(self) -> dict[str, Any]:
        sock = self._sock
        return sock.metrics if sock else {}

    @property
    def native_value(self) -> Any:
        spec = self._spec
        assert isinstance(spec, LiveSensorSpec)
        if spec.kind == "updated_at":
            sock = self._sock
            return sock.updated_at if sock else None
        if spec.kind == "sleep_state":
            code = self._metrics.get("ss")
            if not isinstance(code, (int, float)):
                return None
            return SLEEP_STATE_LABELS.get(int(code), "unknown")
        if spec.kind == "body_position":
            code = self._metrics.get("bp")
            if not isinstance(code, (int, float)):
                return None
            return BODY_POSITION_LABELS.get(int(code), "unknown")
        return self._metrics.get(spec.key)

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        spec = self._spec
        if not isinstance(spec, LiveSensorSpec):
            return None
        if spec.kind == "sleep_state":
            code = self._metrics.get("ss")
            return {"code": code} if isinstance(code, (int, float)) else None
        if spec.kind == "body_position":
            code = self._metrics.get("bp")
            return {"code": code} if isinstance(code, (int, float)) else None
        if spec.attribute_key is None:
            return None
        label = self._metrics.get(spec.attribute_key)
        return {"label": label} if label is not None else None


class OwletBridgeSensor(
    CoordinatorEntity[OwletBridgeCoordinator], SensorEntity
):
    """A live camera room sensor polled from an Owlet-To-Rtsp bridge."""

    def __init__(
        self,
        runtime: OwletRuntimeData,
        profile_id: str,
        spec: BridgeSensorSpec,
    ) -> None:
        assert runtime.bridge is not None
        CoordinatorEntity.__init__(self, runtime.bridge)
        self._runtime = runtime
        self._profile_id = profile_id
        self._spec = spec
        _apply_sensor_spec(self, spec)
        self._attr_unique_id = (
            f"{runtime.entry_id}_profile_{profile_id}_live_{spec.key}"
        )

    @property
    def device_info(self):
        return profile_device_info(self._runtime, self._profile_id)

    @property
    def _profile(self):
        data = self._runtime.cloud.data
        return data.profile_data.get(self._profile_id) if data else None

    @property
    def _bridge_data(self):
        bridge = self._runtime.bridge
        profile = self._profile
        if bridge is None or profile is None:
            return None, None, None
        return bridge.sensors_for_dsn(profile.camera_dsn)

    @property
    def available(self) -> bool:
        if not super().available:
            return False
        profile = self._profile
        bridge = self._runtime.bridge
        if profile is None or bridge is None or not profile.has_camera:
            return False
        return bridge.camera_for_dsn(profile.camera_dsn) is not None

    @property
    def native_value(self) -> Any:
        sensors, _ts, _name = self._bridge_data
        if not isinstance(sensors, dict):
            return None
        value = sensors.get(self._spec.key)
        if value is None or isinstance(value, bool):
            return None
        if isinstance(value, (int, float)):
            return value
        try:
            return float(value)
        except (TypeError, ValueError):
            return None

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        _sensors, ts, name = self._bridge_data
        attrs: dict[str, Any] = {}
        if ts is not None:
            attrs["bridge_timestamp"] = ts
        if name:
            attrs["bridge_camera"] = name
        return attrs or None


class _OwletNativeEntity(SensorEntity):
    """Base for sensors backed by the native runtime manager snapshot."""

    _attr_should_poll = False
    _attr_has_entity_name = True

    def __init__(
        self,
        runtime: OwletRuntimeData,
        profile_id: str,
        manager,
        key: str,
    ) -> None:
        self._runtime = runtime
        self._profile_id = profile_id
        self._manager = manager
        self._attr_unique_id = f"{runtime.entry_id}_profile_{profile_id}_{key}"

    @property
    def device_info(self):
        return profile_device_info(self._runtime, self._profile_id)

    @property
    def available(self) -> bool:
        return True

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self.async_on_remove(
            self._manager.async_add_listener(self.async_write_ha_state)
        )


class OwletNativeStatusSensor(_OwletNativeEntity):
    """Diagnostic status of the embedded native video runtime."""

    def __init__(self, runtime: OwletRuntimeData, profile_id: str, manager) -> None:
        super().__init__(runtime, profile_id, manager, "native_status")
        self._attr_name = "Native video status"
        self._attr_icon = "mdi:video-check-outline"
        self._attr_entity_category = EntityCategory.DIAGNOSTIC

    @property
    def native_value(self) -> Any:
        return self._manager.snapshot.status

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        snap = self._manager.snapshot
        attrs: dict[str, Any] = {
            "helper_version": snap.helper_version,
            "detected_apk_version": snap.detected_apk_version,
            "libraries_compatible": snap.libraries_compatible,
            "application_status": snap.application_status,
            "last_error_code": snap.last_error_code,
            "stream_available": self._manager.stream_available,
            "stream_status": snap.stream_status,
            "stream_healthy": snap.stream_healthy,
            "stream_frames": snap.stream_frames,
            "stream_reconnect_count": snap.stream_reconnect_count,
            "frame_probe_available": self._manager.frame_probe_available,
            "snapshot_available": self._manager.snapshot_available,
            "audio_status": snap.audio_status,
            "local_sensors_enabled": self._manager.local_sensors_enabled,
            "last_sensor_update_at": (
                snap.last_sensor_update_at.isoformat()
                if snap.last_sensor_update_at is not None
                else None
            ),
        }
        return {key: value for key, value in attrs.items() if value is not None}


class OwletNativeSensor(_OwletNativeEntity):
    """Live camera room sensor exposed by the native TUTK helper."""

    def __init__(
        self,
        runtime: OwletRuntimeData,
        profile_id: str,
        manager,
        spec: NativeSensorSpec,
    ) -> None:
        super().__init__(runtime, profile_id, manager, f"native_{spec.attr}")
        self._spec = spec
        _apply_sensor_spec(self, spec)

    @property
    def available(self) -> bool:
        return bool(self._manager.local_sensors_enabled)

    @property
    def native_value(self) -> Any:
        value = getattr(self._manager.snapshot, self._spec.attr, None)
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            return value
        return None

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        updated = self._manager.snapshot.last_sensor_update_at
        if updated is None:
            return None
        return {"updated": updated.isoformat(), "source": "camera_live_stream"}


# ---------------------------------------------------------------------------
# Platform setup
# ---------------------------------------------------------------------------
async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up Owlet cloud and live sock sensors."""
    runtime: OwletRuntimeData = entry.runtime_data

    # ----- Cloud sensors: one set per profile, added on demand -----
    # Entities are created when a profile (or a new data group such as the
    # camera environment or sleep sessions) first appears, so a failed first
    # insights request does not permanently hide sensors.
    cloud_known: dict[str, set[str]] = {}

    def _add_new_cloud() -> None:
        data = runtime.cloud.data
        if data is None:
            return
        new_entities: list[SensorEntity] = []
        for profile_id, profile in data.profile_data.items():
            known = cloud_known.setdefault(profile_id, set())
            new_groups = profile.groups - known
            if not new_groups:
                continue
            known |= profile.groups
            for spec in CLOUD_SENSOR_SPECS:
                if spec.group in new_groups:
                    new_entities.append(OwletCloudSensor(runtime, profile_id, spec))
        if new_entities:
            async_add_entities(new_entities)

    # ----- Live sock sensors: one set per sock DSN, added on demand -----
    known_dsns: set[str] = set()

    def _add_new_socks() -> None:
        if runtime.ayla is None or not runtime.ayla.data:
            return
        new_entities: list[SensorEntity] = []
        for dsn in runtime.ayla.data:
            if dsn in known_dsns:
                continue
            known_dsns.add(dsn)
            for spec in LIVE_SENSOR_SPECS:
                new_entities.append(OwletLiveSensor(runtime, dsn, spec))
        if new_entities:
            async_add_entities(new_entities)

    # Add profile entities first so their devices exist before sock devices
    # reference them via via_device.
    # ----- Bridge live sensors: one set per profile with a bridge camera -----
    bridge_profiles: set[str] = set()

    def _add_new_bridge() -> None:
        if runtime.bridge is None or runtime.bridge.data is None:
            return
        cloud_data = runtime.cloud.data
        if cloud_data is None:
            return
        new_entities: list[SensorEntity] = []
        for profile_id, profile in cloud_data.profile_data.items():
            if profile_id in bridge_profiles:
                continue
            if not profile.has_camera or not profile.camera_dsn:
                continue
            if runtime.bridge.camera_for_dsn(profile.camera_dsn) is None:
                continue
            bridge_profiles.add(profile_id)
            for spec in BRIDGE_SENSOR_SPECS:
                new_entities.append(OwletBridgeSensor(runtime, profile_id, spec))
        if new_entities:
            async_add_entities(new_entities)

    def _cleanup_stale_cloud_entities() -> None:
        """Remove previously created cloud sensors whose data group is empty.

        Older versions always created sleep/health/cry/clip sensors even when
        the account had no sock, no birthdate or no finalized report, leaving
        many unknown/zero entities. Registry entries for absent groups are
        removed here; they are recreated automatically if data appears later.
        """
        data = runtime.cloud.data
        if data is None:
            return
        registry = er.async_get(hass)
        prefix = f"{runtime.entry_id}_profile_"
        for reg_entry in list(
            er.async_entries_for_config_entry(registry, entry.entry_id)
        ):
            if not reg_entry.entity_id.startswith("sensor."):
                continue
            uid = reg_entry.unique_id
            if not uid.startswith(prefix):
                continue
            rest = uid[len(prefix):]
            matched_spec: CloudSensorSpec | None = None
            profile_id = ""
            for spec in CLOUD_SENSOR_SPECS:
                suffix = f"_{spec.key}"
                if rest.endswith(suffix):
                    matched_spec = spec
                    profile_id = rest[: -len(suffix)]
                    break
            if matched_spec is None:
                continue
            profile = data.profile_data.get(profile_id)
            if profile is not None and matched_spec.group in profile.groups:
                continue
            registry.async_remove(reg_entry.entity_id)
            hass.states.async_remove(reg_entry.entity_id)

    _add_new_cloud()
    _cleanup_stale_cloud_entities()
    entry.async_on_unload(runtime.cloud.async_add_listener(_add_new_cloud))

    _add_new_socks()
    if runtime.ayla is not None:
        entry.async_on_unload(runtime.ayla.async_add_listener(_add_new_socks))

    _add_new_bridge()
    if runtime.bridge is not None:
        entry.async_on_unload(runtime.bridge.async_add_listener(_add_new_bridge))
        entry.async_on_unload(runtime.cloud.async_add_listener(_add_new_bridge))

    # ----- Native runtime sensors: status + live room telemetry -----
    # Created once a runtime package/extracted files exist (or the runtime has
    # been prepared), so default installations are not cluttered with runtime
    # entities before native streaming is set up.
    native_known: set[str] = set()

    def _add_new_native() -> None:
        new_entities: list[SensorEntity] = []
        for profile_id, manager in runtime.native_managers.items():
            if profile_id in native_known:
                continue
            snap = manager.snapshot
            if not snap.proprietary_files_present and snap.status in (
                "not_prepared",
                "stopped",
            ):
                continue
            native_known.add(profile_id)
            new_entities.append(
                OwletNativeStatusSensor(runtime, profile_id, manager)
            )
            if manager.local_sensors_enabled:
                for spec in NATIVE_SENSOR_SPECS:
                    new_entities.append(
                        OwletNativeSensor(runtime, profile_id, manager, spec)
                    )
        if new_entities:
            async_add_entities(new_entities)

    _add_new_native()
    for manager in set(runtime.native_managers.values()):
        entry.async_on_unload(manager.async_add_listener(_add_new_native))
