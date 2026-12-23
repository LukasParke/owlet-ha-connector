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
