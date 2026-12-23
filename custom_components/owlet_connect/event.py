"""Event entities for Owlet camera alerts (cry, sound, motion, room comfort)."""

from __future__ import annotations

from dataclasses import dataclass

from homeassistant.components.event import EventEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .alerts import OwletAlertsCoordinator
from .coordinator import OwletRuntimeData
from .entity import profile_device_info


@dataclass(frozen=True)
class AlertEntitySpec:
    key: str
    name: str
    event_types: tuple[str, ...]
    icon: str


ALERT_EVENT_SPECS: tuple[AlertEntitySpec, ...] = (
    AlertEntitySpec(
        "cry",
        "Cry detected",
        ("crying",),
        "mdi:account-voice",
    ),
    AlertEntitySpec(
        "sound",
        "Sound detected",
        ("sound",),
        "mdi:volume-high",
    ),
    AlertEntitySpec(
        "motion",
        "Motion detected",
        ("motion",),
        "mdi:motion-sensor",
    ),
    AlertEntitySpec(
        "room_comfort",
        "Room comfort alert",
        (
            "temperature_high",
            "temperature_low",
            "humidity_high",
            "humidity_low",
        ),
        "mdi:thermometer-alert",
    ),
)


class OwletAlertEventEntity(
    CoordinatorEntity[OwletAlertsCoordinator], EventEntity
):
    """Last alert of one Owlet camera alert category for a profile."""

    _attr_has_entity_name = True

    def __init__(
        self,
        runtime: OwletRuntimeData,
        profile_id: str,
        spec: AlertEntitySpec,
    ) -> None:
        assert runtime.alerts is not None
        CoordinatorEntity.__init__(self, runtime.alerts)
        self._runtime = runtime
        self._profile_id = profile_id
        self._spec = spec
        self._attr_name = spec.name
        self._attr_icon = spec.icon
        self._attr_event_types = list(spec.event_types)
        self._attr_unique_id = (
            f"{runtime.entry_id}_profile_{profile_id}_alert_{spec.key}"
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
        )

    @callback
    def _handle_coordinator_update(self) -> None:
        data = self.coordinator.data or {}
        triggered = False
        for alert in data.get(self._profile_id, ()):
            if alert.kind not in self._spec.event_types:
                continue
            self._trigger_event(alert.kind, alert.attributes())
            self.async_write_ha_state()
            triggered = True
        if not triggered:
            super()._handle_coordinator_update()


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    runtime: OwletRuntimeData = entry.runtime_data
    alerts = runtime.alerts
    if alerts is None:
        return
    known: set[str] = set()

    @callback
    def _add_new() -> None:
        data = runtime.cloud.data
        if data is None:
            return
        new_entities: list[OwletAlertEventEntity] = []
        for profile_id, profile in data.profile_data.items():
            if not profile.has_camera:
                continue
            for spec in ALERT_EVENT_SPECS:
                unique_id = (
                    f"{runtime.entry_id}_profile_{profile_id}_alert_{spec.key}"
                )
                if unique_id in known:
                    continue
                known.add(unique_id)
                new_entities.append(
                    OwletAlertEventEntity(runtime, profile_id, spec)
                )
        if new_entities:
            async_add_entities(new_entities)

    _add_new()
    entry.async_on_unload(alerts.async_add_listener(_add_new))
