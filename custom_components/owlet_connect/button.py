"""Diagnostic button for the embedded native video runtime."""

from __future__ import annotations

from homeassistant.components.button import ButtonEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .coordinator import OwletRuntimeData
from .entity import profile_device_info
from .native.manager import OwletRuntimeError


class OwletNativeProbeButton(ButtonEntity):
    """Prepare the native helper and probe the user-supplied TUTK libraries."""

    _attr_has_entity_name = True
    _attr_name = "Run native runtime probe"
    _attr_icon = "mdi:video-check-outline"
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_entity_registry_enabled_default = False

    def __init__(self, runtime: OwletRuntimeData, profile_id: str, manager) -> None:
        self._runtime = runtime
        self._profile_id = profile_id
        self._manager = manager
        self._attr_unique_id = (
            f"{runtime.entry_id}_profile_{profile_id}_native_probe"
        )

    @property
    def device_info(self):
        return profile_device_info(self._runtime, self._profile_id)

    @property
    def available(self) -> bool:
        return True

    async def async_press(self) -> None:
        try:
            await self._manager.async_prepare_and_probe_libraries()
        except Exception as err:  # noqa: BLE001 - OwletRuntimeError or OSError
            raise HomeAssistantError(
                f"Native runtime probe failed: {err}"
            ) from err


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Create one native runtime probe button per camera profile."""
    runtime: OwletRuntimeData = entry.runtime_data
    entities = [
        OwletNativeProbeButton(runtime, profile_id, manager)
        for profile_id, manager in runtime.native_managers.items()
    ]
    if entities:
        async_add_entities(entities)
