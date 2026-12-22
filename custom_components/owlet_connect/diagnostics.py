"""Diagnostics support for Owlet Connect."""

from __future__ import annotations

from datetime import date, datetime
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.redact import async_redact_data

from .const import CONF_ENABLE_AYLA, CONF_REGION
from .coordinator import OwletRuntimeData

TO_REDACT = {
    "password",
    "email",
    "refresh_token",
    "access_token",
    "id_token",
    "mini_token",
}

_DEVICE_KEYS = (
    "oem_model",
    "model",
    "product_name",
    "sw_version",
    "connection_status",
    "lan_ip",
    "lan_enabled",
    "oem",
)


def _jsonable(value: Any) -> Any:
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, dict):
        return {str(k): _jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [_jsonable(v) for v in value]
    return value


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: ConfigEntry
) -> dict[str, Any]:
    """Return diagnostics for an Owlet Connect config entry."""
    runtime: OwletRuntimeData = entry.runtime_data
    cloud_data = runtime.cloud.data

    cloud_diag: dict[str, Any] = {"account": None, "profiles": [], "services": []}
    if cloud_data is not None:
        cloud_diag["account"] = {
            "has_account_id": bool(cloud_data.account.get("id") or cloud_data.account.get("accountId")),
        }
        for profile_id, profile in cloud_data.profile_data.items():
            latest = profile.latest_clip
            cloud_diag["profiles"].append(
                {
                    "id": profile_id,
                    "name": profile.name,
                    "profile_type": profile.profile_type,
                    "groups": sorted(profile.groups),
                    "has_camera": profile.has_camera,
                    "clip_count": len(profile.clips),
                    "latest_clip": _jsonable(
                        {
                            "stream": latest.stream,
                            "start": latest.start,
                            "end": latest.end,
                            "event": latest.event_label,
                            "name": latest.name,
                        }
                    )
                    if latest is not None
                    else None,
                    "metrics": _jsonable(profile.metrics),
                }
            )
        cloud_diag["services"] = [
            {
                "serviceType": service.get("serviceType"),
                "displayName": service.get("displayName"),
                "name": service.get("name"),
                "profiles": service.get("profiles"),
                "device": service.get("device"),
            }
            for service in cloud_data.services
        ]

    ayla_diag: list[dict[str, Any]] | None = None
    if runtime.ayla is not None and runtime.ayla.data is not None:
        ayla_diag = []
        for dsn, sock in runtime.ayla.data.items():
            ayla_diag.append(
                {
                    "dsn": dsn,
                    "device": {key: sock.device.get(key) for key in _DEVICE_KEYS},
                    "vitals": _jsonable(sock.metrics),
                    "updated_at": sock.updated_at.isoformat() if sock.updated_at else None,
                }
            )

    return {
        "entry": {
            "data": async_redact_data(
                {
                    "email": entry.data.get("email"),
                    "password": entry.data.get("password"),
                    "region": entry.data.get(CONF_REGION),
                    "enable_ayla": entry.data.get(CONF_ENABLE_AYLA),
                },
                TO_REDACT,
            ),
            "options": dict(entry.options),
        },
        "cloud": cloud_diag,
        "ayla": ayla_diag,
        "aws": {
            "enabled": runtime.aws is not None,
        },
    }
