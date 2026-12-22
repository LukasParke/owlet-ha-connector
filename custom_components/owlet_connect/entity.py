"""Entity helpers and device registry entries for Owlet Connect."""

from __future__ import annotations

from typing import Any

from homeassistant.helpers.device_registry import DeviceInfo

from .const import CONFIGURATION_URL, DOMAIN, MANUFACTURER, VERSION
from .coordinator import OwletRuntimeData, SockData


def _nonempty(value: Any) -> str | None:
    return value.strip() if isinstance(value, str) and value.strip() else None


def account_device_id(runtime: OwletRuntimeData) -> tuple[str, str]:
    return (DOMAIN, f"{runtime.entry_id}_account")


def profile_device_id(runtime: OwletRuntimeData, profile_id: str) -> tuple[str, str]:
    return (DOMAIN, f"{runtime.entry_id}_profile_{profile_id}")


def sock_device_id(runtime: OwletRuntimeData, dsn: str) -> tuple[str, str]:
    return (DOMAIN, f"{runtime.entry_id}_sock_{dsn}")


def account_device_info(runtime: OwletRuntimeData) -> DeviceInfo:
    return DeviceInfo(
        identifiers={account_device_id(runtime)},
        name="Owlet account",
        manufacturer=MANUFACTURER,
        model="Owlet cloud account",
        sw_version=VERSION,
        configuration_url=CONFIGURATION_URL,
    )


def profile_device_info(runtime: OwletRuntimeData, profile_id: str) -> DeviceInfo:
    cloud = runtime.cloud.data
    name = cloud.profile_name(profile_id) if cloud else "profile"
    profile_type = cloud.profile_type(profile_id) if cloud else "CHILD"
    model = (
        "Pregnancy profile"
        if "PREGNANCY" in profile_type.upper()
        else "Child profile"
    )
    return DeviceInfo(
        identifiers={profile_device_id(runtime, profile_id)},
        name=f"Owlet {name}",
        manufacturer=MANUFACTURER,
        model=model,
        via_device=account_device_id(runtime),
    )


def sock_display_name(dsn: str, device: dict[str, Any] | None = None) -> str:
    device = device or {}
    for key in ("product_name", "model", "oem_model"):
        name = _nonempty(device.get(key))
        if name:
            return name
    return f"Owlet Sock {dsn[-4:]}"


def sock_device_info(runtime: OwletRuntimeData, dsn: str) -> DeviceInfo:
    ayla_data = runtime.ayla.data if runtime.ayla is not None and runtime.ayla.data else {}
    sock: SockData | None = ayla_data.get(dsn)
    device = sock.device if sock else {}

    name = sock_display_name(dsn, device)
    model = _nonempty(device.get("oem_model")) or _nonempty(device.get("model"))
    sw_version = _nonempty(device.get("sw_version"))
    via = account_device_id(runtime)
    cloud = runtime.cloud.data
    if cloud is not None:
        profile_id = cloud.profile_id_for_dsn(dsn)
        # Only link to the profile device if that profile is known (its device
        # entry is created together with the profile's entities).
        if profile_id and profile_id in cloud.profile_data:
            via = profile_device_id(runtime, profile_id)

    info = DeviceInfo(
        identifiers={sock_device_id(runtime, dsn)},
        name=name,
        manufacturer=MANUFACTURER,
        model=model or "Sock",
        serial_number=dsn,
        via_device=via,
    )
    if sw_version:
        info["sw_version"] = sw_version
    return info
