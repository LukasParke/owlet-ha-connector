"""Sensor entities for Owlet Connect.

Two families of sensors are exposed:

* Cloud sensors (per child profile) built from the Owlet REST insights,
  sleep-window and sleep-session data.
* Live sock sensors (per sock DSN) built from the Ayla ``REAL_TIME_VITALS``
  property (oxygen, heart rate, skin temperature, battery, ...).
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Any

from homeassistant.components.sensor import (
    SensorEntity,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import (
    EntityCategory,
    UnitOfTemperature,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .bridge import OwletBridgeCoordinator
from .comfort import (
    ComfortResult,
    ComfortSettings,
    SafetyResult,
    comfort_attributes,
    comfort_settings_from_entry,
    evaluate_comfort,
    evaluate_safety,
    safety_attributes,
)
from .coordinator import (
    OwletAylaCoordinator,
    OwletCloudCoordinator,
    OwletRuntimeData,
)
from .entity import profile_device_info, sock_device_info
from .entity_cleanup import async_remove_registry_entries
from .extract import BODY_POSITION_LABELS, SLEEP_STATE_LABELS

# ---------------------------------------------------------------------------
# Specs
# ---------------------------------------------------------------------------
from .sensor_specs import (
    BRIDGE_SENSOR_SPECS,
    CLOUD_SENSOR_SPECS,
    LIVE_SENSOR_SPECS,
    NATIVE_SENSOR_SPECS,
    BridgeSensorSpec,
    CloudSensorSpec,
    LiveSensorSpec,
    NativeSensorSpec,
    _apply_sensor_spec,
)
from .sensor_specs import _suggested_precision as _suggested_precision


# ---------------------------------------------------------------------------
# Entities
# ---------------------------------------------------------------------------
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


class OwletComfortSensor(
    CoordinatorEntity[OwletCloudCoordinator], SensorEntity
):
    """Continuous room-comfort rating from all available camera environment data."""

    _attr_has_entity_name = True
    _attr_name = "Comfort level"

    def __init__(
        self,
        runtime: OwletRuntimeData,
        profile_id: str,
        settings: ComfortSettings,
    ) -> None:
        CoordinatorEntity.__init__(self, runtime.cloud)
        self._runtime = runtime
        self._profile_id = profile_id
        self._settings = settings
        self._attr_unique_id = (
            f"{runtime.entry_id}_profile_{profile_id}_comfort"
        )

    @property
    def device_info(self):
        return profile_device_info(self._runtime, self._profile_id)

    @property
    def _profile(self):
        data = self._runtime.cloud.data
        if data is None:
            return None
        return data.profile_data.get(self._profile_id)

    @property
    def available(self) -> bool:
        profile = self._profile
        return bool(
            super().available
            and profile is not None
            and profile.has_camera
            and self._collect()[0]
        )

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        manager = self._runtime.native_managers.get(self._profile_id)
        if manager is not None:
            self.async_on_remove(
                manager.async_add_listener(self.async_write_ha_state)
            )

    def _temperature_unit(self) -> str:
        if (
            self.hass is not None
            and self.hass.config.units.temperature_unit
            == UnitOfTemperature.CELSIUS
        ):
            return UnitOfTemperature.CELSIUS
        return UnitOfTemperature.FAHRENHEIT

    def _collect(self) -> tuple[dict[str, Any], str | None, datetime | None]:
        """Combine live camera telemetry with cloud daily averages.

        Live readings win per metric; any metric not yet available live is
        filled in from the Owlet camera summary (daily averages).
        """
        profile = self._profile
        metrics = profile.metrics if profile is not None else {}
        cloud_values: dict[str, Any] = {}
        temperature = metrics.get("env_temperature_avg")
        if isinstance(temperature, (int, float)) and not isinstance(
            temperature, bool
        ):
            unit = str(metrics.get("env_temperature_unit") or "").strip().upper()
            cloud_values["temperature_c"] = (
                (float(temperature) - 32.0) * 5.0 / 9.0
                if "F" in unit
                else float(temperature)
            )
        for key, metric in (
            ("humidity", "env_humidity_avg"),
            ("noise_db", "env_noise_avg"),
        ):
            value = metrics.get(metric)
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                cloud_values[key] = float(value)

        manager = self._runtime.native_managers.get(self._profile_id)
        snap = getattr(manager, "snapshot", None) if manager is not None else None
        live_values: dict[str, Any] = {}
        if snap is not None:
            source_values = {
                "temperature_c": getattr(snap, "temperature", None),
                "humidity": getattr(snap, "humidity", None),
                "illuminance_lx": getattr(snap, "illuminance", None),
                "noise_db": getattr(snap, "sound_level", None),
            }
            live_values = {
                key: float(value)
                for key, value in source_values.items()
                if isinstance(value, (int, float))
                and not isinstance(value, bool)
            }
            wifi = getattr(snap, "wifi_signal", None)
            if isinstance(wifi, (int, float)) and not isinstance(wifi, bool):
                live_values["wifi_signal_dbm"] = float(wifi)
        if live_values:
            updated = getattr(snap, "last_sensor_update_at", None)
            return (
                {**cloud_values, **live_values},
                "camera_live_stream",
                updated if isinstance(updated, datetime) else None,
            )
        if cloud_values:
            return cloud_values, "owlet_cloud", None
        return {}, None, None

    def _evaluate(
        self,
    ) -> tuple[ComfortResult, SafetyResult, str | None, datetime | None]:
        values, source, updated = self._collect()
        unit = self._temperature_unit()
        comfort = evaluate_comfort(
            **values,
            settings=self._settings,
            temperature_unit=unit,
        )
        safety = evaluate_safety(
            temperature_c=values.get("temperature_c"),
            humidity=values.get("humidity"),
            settings=self._settings,
            temperature_unit=unit,
        )
        return comfort, safety, source, updated

    @property
    def native_value(self) -> str | None:
        comfort, _safety, _source, _updated = self._evaluate()
        return comfort.state

    @property
    def icon(self) -> str:
        comfort, _safety, _source, _updated = self._evaluate()
        return {
            "ideal": "mdi:emotion-happy-outline",
            "good": "mdi:emotion-neutral-outline",
            "uncomfortable": "mdi:thermometer-alert",
        }.get(comfort.rating, "mdi:home-thermometer-outline")

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        comfort, safety, source, updated = self._evaluate()
        attrs = comfort_attributes(comfort)
        attrs.update(safety_attributes(safety))
        if source is not None:
            attrs["source"] = source
        if updated is not None:
            attrs["updated"] = updated.isoformat()
        return attrs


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
    comfort_settings = comfort_settings_from_entry(entry)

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
            has_environment = "camera" in profile.groups or (
                profile_id in runtime.native_managers
            )
            if (
                profile.has_camera
                and has_environment
                and "comfort" not in known
            ):
                known.add("comfort")
                new_entities.append(
                    OwletComfortSensor(runtime, profile_id, comfort_settings)
                )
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
        prefix = f"{runtime.entry_id}_profile_"

        def _is_stale(reg_entry: er.RegistryEntry) -> bool:
            uid = reg_entry.unique_id
            if not uid.startswith(prefix):
                return False
            rest = uid[len(prefix):]
            for spec in CLOUD_SENSOR_SPECS:
                suffix = f"_{spec.key}"
                if not rest.endswith(suffix):
                    continue
                profile_id = rest[: -len(suffix)]
                profile = data.profile_data.get(profile_id)
                return profile is None or spec.group not in profile.groups
            return False

        async_remove_registry_entries(
            hass, entry.entry_id, predicate=_is_stale, domains=("sensor",)
        )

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
