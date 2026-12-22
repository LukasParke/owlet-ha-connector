"""Switch entities for Owlet Connect (base station power)."""

from __future__ import annotations

import time
from typing import Any

from homeassistant.components.switch import SwitchEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .ayla import OwletAylaError
from .coordinator import OwletAylaCoordinator, OwletRuntimeData
from .entity import sock_device_info

# How long a just-sent command overrides the polled value while waiting for
# the cloud to reflect it.
OPTIMISTIC_STATE_TTL = 25.0


class OwletBaseStationSwitch(
    CoordinatorEntity[OwletAylaCoordinator], SwitchEntity
):
    """Turn the sock's base station on or off (BASE_STATION_ON_CMD)."""

    def __init__(self, runtime: OwletRuntimeData, dsn: str) -> None:
        assert runtime.ayla is not None
        super().__init__(runtime.ayla)
        self._runtime = runtime
        self._dsn = dsn
        self._optimistic: tuple[float, bool] | None = None
        self._attr_has_entity_name = True
        self._attr_name = "Base station"
        self._attr_icon = "mdi:access-point"
        self._attr_unique_id = f"{runtime.entry_id}_sock_{dsn}_base_station_on"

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
    def available(self) -> bool:
        return super().available and self._sock is not None

    @property
    def is_on(self) -> bool | None:
        if self._optimistic is not None:
            sent_at, value = self._optimistic
            if time.monotonic() - sent_at < OPTIMISTIC_STATE_TTL:
                return value
            self._optimistic = None
        value = self._metrics.get("bso")
        if not isinstance(value, (int, float)):
            return None
        return bool(value)

    async def _async_set(self, on: bool) -> None:
        try:
            await self.coordinator.client.async_set_base_station(self._dsn, on)
        except OwletAylaError as err:
            raise HomeAssistantError(
                f"Could not send the base station command: {err}"
            ) from err
        self._optimistic = (time.monotonic(), on)
        self.async_write_ha_state()
        await self.coordinator.async_request_refresh()

    async def async_turn_on(self, **kwargs: Any) -> None:
        await self._async_set(True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self._async_set(False)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up the Owlet base station switch per sock."""
    runtime: OwletRuntimeData = entry.runtime_data
    known_dsns: set[str] = set()

    def _add_new_switches() -> None:
        if runtime.ayla is None or not runtime.ayla.data:
            return
        new_entities: list[SwitchEntity] = []
        for dsn in runtime.ayla.data:
            if dsn in known_dsns:
                continue
            known_dsns.add(dsn)
            new_entities.append(OwletBaseStationSwitch(runtime, dsn))
        if new_entities:
            async_add_entities(new_entities)

    _add_new_switches()
    if runtime.ayla is not None:
        entry.async_on_unload(runtime.ayla.async_add_listener(_add_new_switches))
