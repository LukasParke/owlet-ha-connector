"""Binary sensors for Owlet Connect.

* Sock connectivity (Ayla device ``connection_status`` == "Online")
* Base station power state (``bso`` in REAL_TIME_VITALS)
* Sock alarms decoded from the ``alrt`` bit mask (CURRENT_ALERTS_MASK)
* "Sleep in progress" per profile (latest sleep session)
* Camera alert detections (cry, sound, motion, room comfort) per camera profile
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.event import async_call_later
from homeassistant.helpers.update_coordinator import CoordinatorEntity
from homeassistant.util import dt as dt_util

from .alerts import AlertEvent, OwletAlertsCoordinator
from .coordinator import (
    OwletAylaCoordinator,
    OwletCloudCoordinator,
    OwletRuntimeData,
)
from .entity import profile_device_info, sock_device_info
from .entity_cleanup import async_remove_registry_entries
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


@dataclass(frozen=True)
class AlertBinarySpec:
    key: str
    name: str
    event_types: tuple[str, ...]
    device_class: BinarySensorDeviceClass | None
    icon: str
    hold_seconds: int = 60


ALERT_BINARY_SPECS: tuple[AlertBinarySpec, ...] = (
    AlertBinarySpec(
        "cry",
        "Cry detected",
        ("crying",),
        BinarySensorDeviceClass.SOUND,
        "mdi:account-voice",
        hold_seconds=90,
    ),
    AlertBinarySpec(
        "sound",
        "Sound detected",
        ("sound",),
        BinarySensorDeviceClass.SOUND,
        "mdi:volume-high",
        hold_seconds=60,
    ),
    AlertBinarySpec(
        "motion",
        "Motion detected",
        ("motion",),
        BinarySensorDeviceClass.MOTION,
        "mdi:motion-sensor",
        hold_seconds=60,
    ),
    AlertBinarySpec(
        "room_comfort",
        "Room comfort alert",
        (
            "temperature_high",
            "temperature_low",
            "humidity_high",
            "humidity_low",
            "illuminance_high",
            "room_comfort",
        ),
        BinarySensorDeviceClass.PROBLEM,
        "mdi:thermometer-alert",
        hold_seconds=300,
    ),
)


class OwletAlertBinarySensor(
    CoordinatorEntity[OwletAlertsCoordinator], BinarySensorEntity
):
    """Transient detection state for one Owlet camera alert category."""

    _attr_has_entity_name = True

    def __init__(
        self,
        runtime: OwletRuntimeData,
        profile_id: str,
        spec: AlertBinarySpec,
    ) -> None:
        assert runtime.alerts is not None
        CoordinatorEntity.__init__(self, runtime.alerts)
        self._runtime = runtime
        self._profile_id = profile_id
        self._spec = spec
        self._attr_name = spec.name
        self._attr_device_class = spec.device_class
        self._attr_icon = spec.icon
        self._attr_unique_id = (
            f"{runtime.entry_id}_profile_{profile_id}_alert_{spec.key}"
        )
        self._active_until: datetime | None = None
        self._last_alert: AlertEvent | None = None
        self._unsub_expire: CALLBACK_TYPE | None = None
        self._recent_detections: deque[dict[str, Any]] = deque(maxlen=10)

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
        )

    @property
    def is_on(self) -> bool:
        return bool(
            self._active_until is not None
            and dt_util.utcnow() < self._active_until
        )

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        attrs: dict[str, Any] = {"alert_types": list(self._spec.event_types)}
        alert = self._last_alert
        if alert is not None:
            event_attrs = alert.attributes()
            started = event_attrs.get("started_at")
            attrs.update(event_attrs)
            attrs["alert_type"] = alert.kind
            attrs["last_detected_at"] = started or dt_util.utcnow().isoformat()
        if self._active_until is not None and self.is_on:
            attrs["active_until"] = self._active_until.isoformat()
        if self._recent_detections:
            attrs["recent_detections"] = list(self._recent_detections)
        return attrs

    def _activate(self, alert: AlertEvent) -> None:
        now = dt_util.utcnow()
        until = now + timedelta(seconds=self._spec.hold_seconds)
        if alert.ended_at is not None:
            end_hold = alert.ended_at + timedelta(seconds=30)
            if end_hold > until:
                until = end_hold
        if self._active_until is None or until > self._active_until:
            self._active_until = until
        self._last_alert = alert
        detection_attrs = alert.attributes()
        self._recent_detections.appendleft(
            {
                "alert_type": alert.kind,
                "detected_at": (
                    detection_attrs.get("started_at")
                    or now.isoformat()
                ),
                **{
                    key: value
                    for key, value in detection_attrs.items()
                    if key
                    in (
                        "source",
                        "notes",
                        "clip_stream",
                        "event_name",
                        "level_db",
                        "baseline_db",
                        "threshold_db",
                        "temperature",
                        "humidity",
                    )
                },
            }
        )
        self._schedule_expiry()

    def _schedule_expiry(self) -> None:
        if self._unsub_expire is not None:
            self._unsub_expire()
            self._unsub_expire = None
        if self._active_until is None or self.hass is None:
            return
        delay = max(
            0.0, (self._active_until - dt_util.utcnow()).total_seconds()
        )

        @callback
        def _expired(_now: datetime) -> None:
            self._unsub_expire = None
            if self._active_until is not None:
                self._active_until = None
                self.async_write_ha_state()

        self._unsub_expire = async_call_later(self.hass, delay, _expired)

    @callback
    def _handle_coordinator_update(self) -> None:
        data = self.coordinator.data or {}
        triggered = False
        for alert in data.get(self._profile_id, ()):
            if alert.kind not in self._spec.event_types:
                continue
            self._activate(alert)
            triggered = True
        if triggered:
            self.async_write_ha_state()
        else:
            super()._handle_coordinator_update()

    async def async_will_remove_from_hass(self) -> None:
        if self._unsub_expire is not None:
            self._unsub_expire()
            self._unsub_expire = None
        await super().async_will_remove_from_hass()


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

    known_alert_keys: set[str] = set()

    def _add_new_alerts() -> None:
        if runtime.alerts is None:
            return
        data = runtime.cloud.data
        if data is None:
            return
        new_entities: list[BinarySensorEntity] = []
        for profile_id, profile in data.profile_data.items():
            if not profile.has_camera:
                continue
            for spec in ALERT_BINARY_SPECS:
                unique_id = (
                    f"{runtime.entry_id}_profile_{profile_id}_alert_{spec.key}"
                )
                if unique_id in known_alert_keys:
                    continue
                known_alert_keys.add(unique_id)
                new_entities.append(
                    OwletAlertBinarySensor(runtime, profile_id, spec)
                )
        if new_entities:
            async_add_entities(new_entities)

    def _cleanup_legacy_alert_events() -> None:
        """Remove v0.6.0 event-domain alert entities (now binary sensors)."""
        prefix = f"{runtime.entry_id}_profile_"
        async_remove_registry_entries(
            hass,
            entry.entry_id,
            predicate=lambda reg_entry: reg_entry.unique_id.startswith(prefix)
            and "_alert_" in reg_entry.unique_id,
            domains=("event",),
        )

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
        prefix = f"{runtime.entry_id}_profile_"
        suffix = "_sleep_in_progress"

        def _is_stale(reg_entry: er.RegistryEntry) -> bool:
            uid = reg_entry.unique_id
            if not uid.startswith(prefix) or not uid.endswith(suffix):
                return False
            profile_id = uid[len(prefix) : -len(suffix)]
            profile = data.profile_data.get(profile_id)
            return profile is None or "sessions" not in profile.groups

        async_remove_registry_entries(
            hass, entry.entry_id, predicate=_is_stale, domains=("binary_sensor",)
        )

    # Add profile entities first so their devices exist before sock devices
    # reference them via via_device.
    _add_new_cloud()
    _cleanup_stale_cloud_binary()
    entry.async_on_unload(runtime.cloud.async_add_listener(_add_new_cloud))

    _add_new_alerts()
    _cleanup_legacy_alert_events()
    if runtime.alerts is not None:
        entry.async_on_unload(runtime.alerts.async_add_listener(_add_new_alerts))

    _add_new_socks()
    if runtime.ayla is not None:
        entry.async_on_unload(runtime.ayla.async_add_listener(_add_new_socks))
