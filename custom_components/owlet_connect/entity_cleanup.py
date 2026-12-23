"""Shared entity-registry reconciliation helpers."""

from __future__ import annotations

from collections.abc import Callable, Iterable

from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import entity_registry as er


@callback
def async_remove_registry_entries(
    hass: HomeAssistant,
    entry_id: str,
    *,
    predicate: Callable[[er.RegistryEntry], bool],
    domains: Iterable[str] | None = None,
) -> int:
    """Remove registry entries matching ``predicate`` and their states.

    ``domains`` limits removal to entity ids in those domains (for example
    ``("sensor",)``); when omitted every domain is checked. Returns the number
    of removed entries.
    """
    prefixes = tuple(f"{domain}." for domain in domains) if domains else None
    registry = er.async_get(hass)
    removed = 0
    for reg_entry in list(
        er.async_entries_for_config_entry(registry, entry_id)
    ):
        if prefixes is not None and not reg_entry.entity_id.startswith(prefixes):
            continue
        if not predicate(reg_entry):
            continue
        registry.async_remove(reg_entry.entity_id)
        hass.states.async_remove(reg_entry.entity_id)
        removed += 1
    return removed
