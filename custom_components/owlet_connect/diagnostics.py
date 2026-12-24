"""Diagnostics support for Owlet Connect."""

from __future__ import annotations

from datetime import date, datetime
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.redact import async_redact_data

from .const import (
    CONF_ALERT_INTERVAL,
    CONF_AUTO_PREPARE_NATIVE,
    CONF_BACKFILL,
    CONF_BRIDGE_INTERVAL,
    CONF_BRIDGE_URL,
    CONF_CLOUD_INTERVAL,
    CONF_ENABLE_AYLA,
    CONF_ENABLE_CLIPS,
    CONF_LIVE_STREAM_URL,
    CONF_NATIVE_AUDIO,
    CONF_NATIVE_IDLE_TIMEOUT,
    CONF_NATIVE_KEEP_WARM,
    CONF_NATIVE_SENSORS,
    CONF_NATIVE_VIDEO,
    CONF_REGION,
    DEFAULT_ALERT_INTERVAL,
    DEFAULT_AUTO_PREPARE_NATIVE,
    DEFAULT_BACKFILL,
    DEFAULT_BRIDGE_INTERVAL,
    DEFAULT_BRIDGE_URL,
    DEFAULT_CLOUD_INTERVAL,
    DEFAULT_LIVE_STREAM_URL,
    DEFAULT_NATIVE_AUDIO,
    DEFAULT_NATIVE_IDLE_TIMEOUT,
    DEFAULT_NATIVE_KEEP_WARM,
    DEFAULT_NATIVE_SENSORS,
    DEFAULT_NATIVE_VIDEO,
)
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


def _redact_url(value: Any) -> str | None:
    """Hide credentials embedded in a URL (scheme://user:pass@host/...)."""
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip()
    if "://" not in text:
        return text
    scheme, rest = text.split("://", 1)
    if "@" in rest.split("/", 1)[0]:
        host_part = rest.split("@", 1)[1]
    else:
        host_part = rest
    return f"{scheme}://{host_part}"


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

    cloud_diag: dict[str, Any] = {
        "account": None,
        "account_id": None,
        "debug": None,
        "profiles": [],
        "services": [],
    }
    if cloud_data is not None:
        cloud_diag["account"] = {
            "has_account_id": bool(cloud_data.account.get("id") or cloud_data.account.get("accountId")),
            "name": cloud_data.account.get("name"),
            "keys": sorted(str(key) for key in cloud_data.account),
        }
        try:
            cloud_diag["account_id"] = runtime.client.uid
        except Exception:  # noqa: BLE001 - diagnostics must never fail
            cloud_diag["account_id"] = None
        cloud_diag["debug"] = _jsonable(cloud_data.debug)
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
                    "clips_source": profile.raw.get("clips_source"),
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
                    "debug": _jsonable(profile.debug),
                    "metrics": _jsonable(profile.metrics),
                    "raw_insights": _jsonable(profile.raw.get("insights")),
                    "raw_clips": _jsonable(profile.raw.get("clips")),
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

    from .native.acquire import (
        EMULATED_RUNTIME_DIR,
        normalized_machine,
        qemu_cache_path,
    )

    qemu_cached: bool | None = None
    if runtime.native_root is not None:
        qemu_path = qemu_cache_path(runtime.native_root)
        qemu_cached = qemu_path.is_file()
    native_diag: dict[str, Any] = {
        "enabled": bool(runtime.native_managers),
        "auto_prepare": runtime.auto_prepare_native,
        "keep_warm": runtime.native_keep_warm,
        "architecture": normalized_machine(),
        "qemu_fallback_dir": EMULATED_RUNTIME_DIR
        if normalized_machine() == "x86_64"
        else None,
        "qemu_cached": qemu_cached,
        "acquire_error": runtime.native_acquire_error,
        "managers": [],
    }
    for profile_id, manager in runtime.native_managers.items():
        snap = manager.snapshot
        native_diag["managers"].append(
            {
                "profile_id": profile_id,
                "status": snap.status,
                "helper_version": snap.helper_version,
                "detected_apk_version": snap.detected_apk_version,
                "libraries_compatible": snap.libraries_compatible,
                "last_error_code": snap.last_error_code,
                "application_status": snap.application_status,
                "proprietary_files_present": snap.proprietary_files_present,
                "stream_available": manager.stream_available,
                "stream_status": snap.stream_status,
                "stream_healthy": snap.stream_healthy,
                "stream_active": snap.stream_active,
                "stream_frames": snap.stream_frames,
                "stream_fps": snap.stream_fps,
                "stream_max_frame_gap_ms": snap.stream_max_frame_gap_ms,
                "stream_reconnect_count": snap.stream_reconnect_count,
                "stream_overflow_disconnects": getattr(
                    manager, "stream_overflow_disconnects", None
                ),
                "audio_status": snap.audio_status,
                "audio_frames": snap.audio_frames,
                "audio_fps": snap.audio_fps,
                "audio_max_frame_gap_ms": snap.audio_max_frame_gap_ms,
                "audio_bytes": snap.audio_bytes,
                "audio_codec_id": (
                    f"0x{snap.audio_codec_id:04x}"
                    if snap.audio_codec_id is not None
                    else None
                ),
                "audio_native_framing": snap.audio_native_framing,
                "audio_last_frame_at": _jsonable(snap.audio_last_frame_at),
                "audio_last_error_code": snap.audio_last_error_code,
                "local_sensors_enabled": manager.local_sensors_enabled,
                "sensors": {
                    "temperature": snap.temperature,
                    "humidity": snap.humidity,
                    "sound_level": snap.sound_level,
                    "illuminance": snap.illuminance,
                    "wifi_signal": snap.wifi_signal,
                },
                "last_sensor_update_at": _jsonable(snap.last_sensor_update_at),
            }
        )

    bridge_diag: dict[str, Any] = {"enabled": runtime.bridge is not None}
    if runtime.bridge is not None:
        bridge = runtime.bridge
        bridge_data = bridge.data
        bridge_diag.update(
            {
                "url": _redact_url(bridge.base_url),
                "last_update_success": bridge.last_update_success,
                "rtsp_port": bridge_data.rtsp_port if bridge_data else None,
                "cameras": _jsonable(
                    [
                        {
                            "name": camera.get("name"),
                            "camera_dsn": camera.get("camera_dsn"),
                            "stream_up": camera.get("stream_up"),
                            "codec": camera.get("codec"),
                            "have_key": camera.get("have_key"),
                        }
                        for camera in (bridge_data.cameras if bridge_data else [])
                    ]
                ),
                "vitals": _jsonable(
                    {
                        name: {
                            "ts": item.get("ts"),
                            "sensors": item.get("sensors"),
                        }
                        for name, item in (
                            bridge_data.vitals.items() if bridge_data else []
                        )
                    }
                ),
                "error": bridge_data.error if bridge_data else None,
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
                    "enable_clips": entry.data.get(CONF_ENABLE_CLIPS),
                },
                TO_REDACT,
            ),
            "options": dict(entry.options),
            "enable_clips_effective": bool(
                entry.options.get(
                    CONF_ENABLE_CLIPS,
                    entry.data.get(CONF_ENABLE_CLIPS, True),
                )
            ),
            "bridge_url_effective": _redact_url(
                entry.options.get(
                    CONF_BRIDGE_URL,
                    entry.data.get(CONF_BRIDGE_URL, DEFAULT_BRIDGE_URL),
                )
            ),
            "live_stream_url_effective": _redact_url(
                entry.options.get(
                    CONF_LIVE_STREAM_URL,
                    entry.data.get(CONF_LIVE_STREAM_URL, DEFAULT_LIVE_STREAM_URL),
                )
            ),
            "bridge_interval_effective": entry.options.get(
                CONF_BRIDGE_INTERVAL, DEFAULT_BRIDGE_INTERVAL
            ),
            "cloud_interval_effective": entry.options.get(
                CONF_CLOUD_INTERVAL, DEFAULT_CLOUD_INTERVAL
            ),
            "alert_interval_effective": entry.options.get(
                CONF_ALERT_INTERVAL, DEFAULT_ALERT_INTERVAL
            ),
            "backfill_effective": bool(
                entry.options.get(
                    CONF_BACKFILL,
                    entry.data.get(CONF_BACKFILL, DEFAULT_BACKFILL),
                )
            ),
            "native_video_effective": bool(
                entry.options.get(
                    CONF_NATIVE_VIDEO,
                    entry.data.get(CONF_NATIVE_VIDEO, DEFAULT_NATIVE_VIDEO),
                )
            ),
            "native_audio_effective": bool(
                entry.options.get(
                    CONF_NATIVE_AUDIO,
                    entry.data.get(CONF_NATIVE_AUDIO, DEFAULT_NATIVE_AUDIO),
                )
            ),
            "native_live_sensors_effective": bool(
                entry.options.get(
                    CONF_NATIVE_SENSORS,
                    entry.data.get(CONF_NATIVE_SENSORS, DEFAULT_NATIVE_SENSORS),
                )
            ),
            "auto_prepare_native_effective": bool(
                entry.options.get(
                    CONF_AUTO_PREPARE_NATIVE,
                    entry.data.get(
                        CONF_AUTO_PREPARE_NATIVE, DEFAULT_AUTO_PREPARE_NATIVE
                    ),
                )
            ),
            "native_keep_warm_effective": bool(
                entry.options.get(
                    CONF_NATIVE_KEEP_WARM,
                    entry.data.get(
                        CONF_NATIVE_KEEP_WARM, DEFAULT_NATIVE_KEEP_WARM
                    ),
                )
            ),
            "native_idle_timeout_effective": entry.options.get(
                CONF_NATIVE_IDLE_TIMEOUT,
                entry.data.get(
                    CONF_NATIVE_IDLE_TIMEOUT, DEFAULT_NATIVE_IDLE_TIMEOUT
                ),
            ),
        },
        "cloud": cloud_diag,
        "ayla": ayla_diag,
        "aws": {
            "enabled": runtime.aws is not None,
        },
        "bridge": bridge_diag,
        "native": native_diag,
        "alerts": (
            runtime.alerts.diagnostics()
            if getattr(runtime, "alerts", None) is not None
            else {"enabled": False}
        ),
        "live_stream": {
            "url_configured": bool(runtime.live_stream_url),
        },
        "backfill": {
            "enabled": runtime.backfill_enabled,
            "imported_points": len(runtime.backfill_seen),
        },
    }
