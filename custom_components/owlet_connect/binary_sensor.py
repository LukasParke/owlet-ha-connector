"""Binary sensors for Owlet Connect.

* Sock connectivity (Ayla device ``connection_status`` == "Online")
* Base station power state (``bso`` in REAL_TIME_VITALS)
* Sock alarms decoded from the ``alrt`` bit mask (CURRENT_ALERTS_MASK)
* "Sleep in progress" per profile (latest sleep session)
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .coordinator import (
    OwletAylaCoordinator,
    OwletCloudCoordinator,
    OwletRuntimeData,
)
from .entity import profile_device_info, sock_device_info
from .extract import ALARM_BITS


@dataclass(frozen=True)
class LiveBinarySpec:
    key: str
    name: str
    kind: str  # "connectivity" | "base_station" | "alarm"
    mask: int = 0
    device_class: BinarySensorDeviceClass | None = None
    icon: str | None = None
    enabled_default: bool = True
    diagnostic: bool = False


def _alarm(
    name: str, bits_key: str, *, enabled: bool = True, diagnostic: bool = False
) -> LiveBinarySpec:
    return LiveBinarySpec(
        key=f"alarm_{bits_key}",
        name=name,
        kind="alarm",
        mask=ALARM_BITS[bits_key],
        device_class=BinarySensorDeviceClass.PROBLEM,
        icon="mdi:alert-circle-outline",
        enabled_default=enabled,
        diagnostic=diagnostic,
    )


LIVE_BINARY_SPECS: tuple[LiveBinarySpec, ...] = (
    LiveBinarySpec(
        "connected", "Connected", "connectivity",
        device_class=BinarySensorDeviceClass.CONNECTIVITY,
        icon="mdi:bluetooth-connect",
    ),
    LiveBinarySpec(
        "base_station_on", "Base station on", "base_station",
        device_class=BinarySensorDeviceClass.POWER,
        icon="mdi:access-point",
    ),
    LiveBinarySpec("awake", "Awake", "awake", icon="mdi:eye-outline"),
    _alarm("Low oxygen alarm", "low_oxygen"),
    _alarm("High oxygen alarm", "high_oxygen"),
    _alarm("Low heart rate alarm", "low_heart_rate"),
    _alarm("High heart rate alarm", "high_heart_rate"),
    _alarm("Sensor disconnected alarm", "sensor_disconnected"),
    _alarm("Low integrity reading alarm", "low_integrity_reading"),
    _alarm("Sensor off alarm", "sensor_off"),
    _alarm("Data not updating alarm", "data_not_updating"),
    _alarm("Low sensor battery alarm", "low_sensor_battery"),
    _alarm("Discomfort alarm", "discomfort"),
    _alarm("Base power loss alarm", "base_power_loss"),
    _alarm("Red alarm (any)", "any_red"),
    _alarm(
        "Preview high priority alarm", "preview_high_priority",
        enabled=False, diagnostic=True,
    ),
    _alarm(
        "Preview medium priority alarm", "preview_medium_priority",
        enabled=False, diagnostic=True,
    ),
    _alarm(
        "Preview low priority alarm", "preview_low_priority",
        enabled=False, diagnostic=True,
    ),
    _alarm(
        "Direct connection lost", "direct_connection_lost",
        enabled=False, diagnostic=True,
    ),
)


class OwletSockBinarySensor(
    CoordinatorEntity[OwletAylaCoordinator], BinarySensorEntity
):
    """Binary sensor for a sock's live Ayla state / alarms."""

    def __init__(
        self,
        runtime: OwletRuntimeData,
        dsn: str,
        spec: LiveBinarySpec,
    ) -> None:
        assert runtime.ayla is not None
        super().__init__(runtime.ayla)
        self._runtime = runtime
        self._dsn = dsn
        self._spec = spec

        self._attr_has_entity_name = True
        self._attr_name = spec.name
        self._attr_device_class = spec.device_class
        self._attr_icon = spec.icon
        self._attr_entity_registry_enabled_default = spec.enabled_default
        if spec.diagnostic:
            self._attr_entity_category = EntityCategory.DIAGNOSTIC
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
    def is_on(self) -> bool | None:
        spec = self._spec
        if spec.kind == "connectivity":
            sock = self._sock
            if sock is None:
                return None
            status = sock.device.get("connection_status")
            if not isinstance(status, str):
                return None
            return status.strip().lower() == "online"

        metrics = self._metrics
        if spec.kind == "base_station":
            value = metrics.get("bso")
            if not isinstance(value, (int, float)):
                return None
            return bool(value)

        if spec.kind == "awake":
            state = metrics.get("ss")
            if not isinstance(state, (int, float)):
                return None
            # 8 = light sleep, 15 = deep sleep -> not awake
            return int(state) not in (8, 15)

        if spec.kind == "alarm":
            raw = metrics.get("alrt")
            if not isinstance(raw, (int, float)):
                return None
            return bool(int(raw) & spec.mask)
        return None


class OwletSleepInProgressBinarySensor(
    CoordinatorEntity[OwletCloudCoordinator], BinarySensorEntity
):
    """Whether the latest sleep session for a profile is still in progress."""

    _attr_device_class = BinarySensorDeviceClass.RUNNING
    _attr_icon = "mdi:bed"

    def __init__(self, runtime: OwletRuntimeData, profile_id: str) -> None:
        super().__init__(runtime.cloud)
        self._runtime = runtime
        self._profile_id = profile_id
        self._attr_has_entity_name = True
        self._attr_name = "Sleep in progress"
        self._attr_unique_id = (
            f"{runtime.entry_id}_profile_{profile_id}_sleep_in_progress"
        )

    @property
    def device_info(self):
        return profile_device_info(self._runtime, self._profile_id)

    @property
    def is_on(self) -> bool | None:
        data = self.coordinator.data
        if data is None:
            return None
        profile = data.profile_data.get(self._profile_id)
        if profile is None:
            return None
        value = profile.metrics.get("sleep_in_progress")
        return value if isinstance(value, bool) else None


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up Owlet binary sensors."""
    runtime: OwletRuntimeData = entry.runtime_data
    known_profiles: set[str] = set()

    def _add_new_cloud() -> None:
        data = runtime.cloud.data
        if data is None:
            return
        new_entities: list[BinarySensorEntity] = []
        for profile_id, profile in data.profile_data.items():
            if profile_id in known_profiles or "sessions" not in profile.groups:
                continue
            known_profiles.add(profile_id)
            new_entities.append(OwletSleepInProgressBinarySensor(runtime, profile_id))
        if new_entities:
            async_add_entities(new_entities)

    known_dsns: set[str] = set()

    def _add_new_socks() -> None:
        if runtime.ayla is None or not runtime.ayla.data:
            return
        new_entities: list[BinarySensorEntity] = []
        for dsn in runtime.ayla.data:
            if dsn in known_dsns:
                continue
            known_dsns.add(dsn)
            for spec in LIVE_BINARY_SPECS:
                new_entities.append(OwletSockBinarySensor(runtime, dsn, spec))
        if new_entities:
            async_add_entities(new_entities)

    def _cleanup_stale_cloud_binary() -> None:
        """Remove a previously created sleep-in-progress sensor without sessions."""
        data = runtime.cloud.data
        if data is None:
            return
        registry = er.async_get(hass)
        prefix = f"{runtime.entry_id}_profile_"
        suffix = "_sleep_in_progress"
        for reg_entry in list(
            er.async_entries_for_config_entry(registry, entry.entry_id)
        ):
            if not reg_entry.entity_id.startswith("binary_sensor."):
                continue
            uid = reg_entry.unique_id
            if not uid.startswith(prefix) or not uid.endswith(suffix):
                continue
            profile_id = uid[len(prefix) : -len(suffix)]
            profile = data.profile_data.get(profile_id)
            if profile is not None and "sessions" in profile.groups:
                continue
            registry.async_remove(reg_entry.entity_id)
            hass.states.async_remove(reg_entry.entity_id)

    # Add profile entities first so their devices exist before sock devices
    # reference them via via_device.
    _add_new_cloud()
    _cleanup_stale_cloud_binary()
    entry.async_on_unload(runtime.cloud.async_add_listener(_add_new_cloud))

    _add_new_socks()
    if runtime.ayla is not None:
        entry.async_on_unload(runtime.ayla.async_add_listener(_add_new_socks))
