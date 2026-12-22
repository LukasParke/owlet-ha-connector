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
from homeassistant.const import EntityCategory, UnitOfTemperature
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .coordinator import (
    OwletAylaCoordinator,
    OwletCloudCoordinator,
    OwletRuntimeData,
)
from .entity import profile_device_info, sock_device_info
from .extract import SLEEP_STATE_LABELS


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
    dynamic_unit: str | None = None
    attributes: tuple[tuple[str, str], ...] = ()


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
    kind: str = "vitals"  # "vitals" | "sleep_state" | "updated_at"
    attribute_key: str | None = None
    options: tuple[str, ...] | None = None


SLEEP_STATE_OPTIONS: tuple[str, ...] = (
    "unknown",
    "awake",
    "light_sleep",
    "deep_sleep",
)


_MEAS = SensorStateClass.MEASUREMENT
_DURATION = SensorDeviceClass.DURATION
_TIMESTAMP = SensorDeviceClass.TIMESTAMP

def _env_attrs(prefix: str) -> tuple[tuple[str, str], ...]:
    """Attribute mapping of a primary room-environment sensor."""
    return (
        (f"{prefix}_condition", "condition"),
        (f"{prefix}_min", "weekly_min"),
        (f"{prefix}_max", "weekly_max"),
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
        unit="min", device_class=_DURATION, state_class=_MEAS, icon="mdi:sleep",
    ),
    CloudSensorSpec(
        "wakings", "Night wakings", "sleep",
        state_class=_MEAS, icon="mdi:weather-night",
    ),
    CloudSensorSpec(
        "longest_sleep_segment_minutes", "Longest sleep segment", "sleep",
        unit="min", device_class=_DURATION, state_class=_MEAS,
        icon="mdi:timeline-clock",
    ),
    CloudSensorSpec(
        "deep_sleep_minutes", "Deep sleep", "sleep",
        unit="min", device_class=_DURATION, state_class=_MEAS, icon="mdi:sleep",
    ),
    CloudSensorSpec(
        "light_sleep_minutes", "Light sleep", "sleep",
        unit="min", device_class=_DURATION, state_class=_MEAS, icon="mdi:sleep",
    ),
    CloudSensorSpec(
        "awake_minutes", "Awake time", "sleep",
        unit="min", device_class=_DURATION, state_class=_MEAS,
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
        unit="min", device_class=_DURATION, state_class=_MEAS,
        icon="mdi:calendar-week",
    ),
    CloudSensorSpec(
        "night_wakings_avg", "Night wakings (7-night average)", "sleep",
        state_class=_MEAS, icon="mdi:weather-night",
    ),
    CloudSensorSpec(
        "night_stretch_avg", "Longest stretch (7-night average)", "sleep",
        unit="min", device_class=_DURATION, state_class=_MEAS,
        icon="mdi:timeline-clock",
    ),
    CloudSensorSpec(
        "deep_sleep_pct_avg", "Deep sleep average", "sleep",
        unit="%", state_class=_MEAS, icon="mdi:sleep",
    ),
    CloudSensorSpec(
        "light_sleep_pct_avg", "Light sleep average", "sleep",
        unit="%", state_class=_MEAS, icon="mdi:sleep",
    ),
    CloudSensorSpec(
        "awake_pct_avg", "Awake average", "sleep",
        unit="%", state_class=_MEAS, icon="mdi:eye-outline",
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
        unit="%", state_class=_MEAS, icon="mdi:percent",
    ),
    CloudSensorSpec(
        "age_in_weeks", "Age in weeks", "health",
        unit="wk", state_class=_MEAS, icon="mdi:calendar-clock",
    ),
    CloudSensorSpec(
        "pulse_rate_weekly_avg", "Pulse rate (7-night average)", "health",
        unit="bpm", state_class=_MEAS, icon="mdi:heart-pulse",
    ),
    CloudSensorSpec(
        "oxygen_weekly_avg", "Oxygen (7-night average)", "health",
        unit="%", state_class=_MEAS, icon="mdi:lungs",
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
        "env_temperature_avg", "Room temperature", "camera",
        device_class=SensorDeviceClass.TEMPERATURE, state_class=_MEAS,
        dynamic_unit="temperature", icon="mdi:thermometer",
        attributes=_TEMP_ATTRS,
    ),
    CloudSensorSpec(
        "env_humidity_avg", "Room humidity", "camera",
        unit="%", device_class=SensorDeviceClass.HUMIDITY, state_class=_MEAS,
        icon="mdi:water-percent", attributes=_HUMIDITY_ATTRS,
    ),
    CloudSensorSpec(
        "env_noise_avg", "Room noise", "camera",
        unit="dB", device_class=SensorDeviceClass.SOUND_PRESSURE,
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
        unit="%", device_class=SensorDeviceClass.HUMIDITY, state_class=_MEAS,
        icon="mdi:water-percent",
        attributes=(("env_humidity_weekly_min_condition", "condition"),),
    ),
    CloudSensorSpec(
        "env_humidity_weekly_max", "Room humidity weekly maximum", "camera",
        unit="%", device_class=SensorDeviceClass.HUMIDITY, state_class=_MEAS,
        icon="mdi:water-percent",
        attributes=(("env_humidity_weekly_max_condition", "condition"),),
    ),
    CloudSensorSpec(
        "env_humidity_history_avg", "Room humidity history average", "camera",
        unit="%", device_class=SensorDeviceClass.HUMIDITY, state_class=_MEAS,
        icon="mdi:water-percent",
        attributes=(("env_humidity_history_avg_condition", "condition"),),
    ),
    CloudSensorSpec(
        "env_noise_weekly_min", "Room noise weekly minimum", "camera",
        unit="dB", device_class=SensorDeviceClass.SOUND_PRESSURE,
        state_class=_MEAS, icon="mdi:volume-low",
        attributes=(("env_noise_weekly_min_condition", "condition"),),
    ),
    CloudSensorSpec(
        "env_noise_weekly_max", "Room noise weekly maximum", "camera",
        unit="dB", device_class=SensorDeviceClass.SOUND_PRESSURE,
        state_class=_MEAS, icon="mdi:volume-high",
        attributes=(("env_noise_weekly_max_condition", "condition"),),
    ),
    CloudSensorSpec(
        "env_noise_history_avg", "Room noise history average", "camera",
        unit="dB", device_class=SensorDeviceClass.SOUND_PRESSURE,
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
        icon="mdi:volume-off", enabled_default=False,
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
        unit="min", device_class=_DURATION, state_class=_MEAS,
        icon="mdi:timer-outline",
    ),
    CloudSensorSpec(
        "last_sleep_type", "Last sleep type", "sessions",
        icon="mdi:weather-night",
    ),
    CloudSensorSpec(
        "sleep_cumulative_minutes", "Sleep (latest day)", "sessions",
        unit="min", device_class=_DURATION, state_class=_MEAS,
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


LIVE_SENSOR_SPECS: tuple[LiveSensorSpec, ...] = (
    LiveSensorSpec(
        "ox", "Oxygen saturation", unit="%", state_class=_MEAS,
        icon="mdi:lungs",
    ),
    LiveSensorSpec(
        "hr", "Heart rate", unit="bpm", state_class=_MEAS,
        icon="mdi:heart-pulse",
    ),
    LiveSensorSpec(
        "oxta", "Oxygen 10-minute average", unit="%", state_class=_MEAS,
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
        "bp", "Body position", icon="mdi:baby", attribute_key="body_position_label",
    ),
    LiveSensorSpec(
        "bat", "Sock battery", unit="%", device_class=SensorDeviceClass.BATTERY,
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
        "oxl", "Low oxygen threshold", unit="%", state_class=_MEAS,
        icon="mdi:lungs", enabled_default=False, diagnostic=True,
    ),
    LiveSensorSpec(
        "oxh", "High oxygen threshold", unit="%", state_class=_MEAS,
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
        "rsi", "Bluetooth RSSI (raw)", icon="mdi:signal",
        enabled_default=False, diagnostic=True,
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
class _OwletSensorBase(SensorEntity):
    """Shared attribute setup for the sensor entities."""

    _spec: CloudSensorSpec | LiveSensorSpec

    def _apply_spec(self, spec: CloudSensorSpec | LiveSensorSpec) -> None:
        self._spec = spec
        self._attr_has_entity_name = True
        self._attr_name = spec.name
        self._attr_icon = spec.icon
        if isinstance(spec, CloudSensorSpec) or isinstance(spec, LiveSensorSpec):
            self._attr_native_unit_of_measurement = spec.unit
            self._attr_device_class = spec.device_class
            self._attr_state_class = spec.state_class
            self._attr_entity_registry_enabled_default = spec.enabled_default
            if spec.diagnostic:
                self._attr_entity_category = EntityCategory.DIAGNOSTIC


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
        return self._metrics.get(spec.key)

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        spec = self._spec
        if not isinstance(spec, LiveSensorSpec):
            return None
        if spec.kind == "sleep_state":
            code = self._metrics.get("ss")
            return {"code": code} if isinstance(code, (int, float)) else None
        if spec.attribute_key is None:
            return None
        label = self._metrics.get(spec.attribute_key)
        return {"label": label} if label is not None else None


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
    _add_new_cloud()
    entry.async_on_unload(runtime.cloud.async_add_listener(_add_new_cloud))

    _add_new_socks()
    if runtime.ayla is not None:
        entry.async_on_unload(runtime.ayla.async_add_listener(_add_new_socks))
