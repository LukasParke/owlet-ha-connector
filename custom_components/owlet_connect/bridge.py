"""Optional client + coordinator for an Owlet camera live-stream bridge.

Live video from Owlet cameras uses ThroughTek/Kalay (TUTK) P2P, which needs
proprietary native libraries and cannot be spoken from pure Python. The
community project ``btoth525/Owlet-To-Rtsp`` runs those libraries in a Docker
container and exposes:

* ``GET /api/cameras`` — cameras, their DSNs and the RTSP port
* ``GET /api/vitals?units=metric`` — live camera room sensors
  (temperature, humidity, noise, brightness, Wi-Fi RSSI)
* ``GET /img/<camera>.jpg`` — a fresh JPEG snapshot from the live stream
* ``rtsp://<host>:<rtsp_port>/<camera>`` — the live RTSP stream

This module talks to that HTTP API. It is completely optional; without a
configured bridge the integration keeps using recorded clips for its camera.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any
from urllib.parse import quote, urlsplit

import aiohttp
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .const import (
    CONF_BRIDGE_INTERVAL,
    DEFAULT_BRIDGE_INTERVAL,
    DOMAIN,
    MAX_BRIDGE_INTERVAL,
    MIN_BRIDGE_INTERVAL,
)

_LOGGER = logging.getLogger(__name__)

REQUEST_TIMEOUT = aiohttp.ClientTimeout(total=10)
DEFAULT_RTSP_PORT = 8554


def normalize_bridge_url(value: str | None) -> str:
    """Return a clean ``scheme://host[:port]`` base URL (no trailing slash)."""
    return str(value or "").strip().rstrip("/")


@dataclass
class BridgeData:
    """Last successful bridge poll."""

    cameras: list[dict[str, Any]] = field(default_factory=list)
    rtsp_port: int = DEFAULT_RTSP_PORT
    http_port: int | None = None
    webrtc_port: int | None = None
    # camera name -> {"sensors": {...}, "ts": <bridge timestamp>}
    vitals: dict[str, dict[str, Any]] = field(default_factory=dict)
    error: str | None = None


class OwletBridgeCoordinator(DataUpdateCoordinator[BridgeData]):
    """Poll the Owlet-To-Rtsp bridge for cameras and live room sensors."""

    config_entry: ConfigEntry

    def __init__(
        self,
        hass: HomeAssistant,
        entry: ConfigEntry,
        session: aiohttp.ClientSession,
        base_url: str,
    ) -> None:
        interval = entry.options.get(
            CONF_BRIDGE_INTERVAL, DEFAULT_BRIDGE_INTERVAL
        )
        try:
            interval = int(interval)
        except (TypeError, ValueError):
            interval = DEFAULT_BRIDGE_INTERVAL
        interval = max(MIN_BRIDGE_INTERVAL, min(MAX_BRIDGE_INTERVAL, interval))
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=f"{DOMAIN}_bridge",
            update_interval=timedelta(seconds=interval),
        )
        self._session = session
        self.base_url = normalize_bridge_url(base_url)

    # ------------------------------------------------------------------
    # HTTP
    # ------------------------------------------------------------------
    async def _async_get_json(self, path: str, **kwargs: Any) -> Any:
        url = f"{self.base_url}{path}"
        try:
            async with self._session.get(
                url, timeout=REQUEST_TIMEOUT, **kwargs
            ) as resp:
                if resp.status >= 400:
                    raise UpdateFailed(
                        f"Bridge {path} returned HTTP {resp.status}"
                    )
                return await resp.json(content_type=None)
        except UpdateFailed:
            raise
        except (aiohttp.ClientError, asyncio.TimeoutError, ValueError) as err:
            raise UpdateFailed(f"Bridge {path} failed: {err}") from err

    async def _async_update_data(self) -> BridgeData:
        previous = self.data
        cameras: list[dict[str, Any]] = []
        rtsp_port = DEFAULT_RTSP_PORT
        http_port = None
        webrtc_port = None
        # Both bridge endpoints are independent; poll them in one round trip.
        cameras_payload, vitals_payload = await asyncio.gather(
            self._async_get_json("/api/cameras"),
            self._async_get_json("/api/vitals", params={"units": "metric"}),
            return_exceptions=True,
        )
        try:
            if isinstance(cameras_payload, BaseException):
                raise cameras_payload
        except UpdateFailed as err:
            if previous is not None and previous.cameras:
                _LOGGER.debug("Bridge cameras refresh failed; using cached list: %s", err)
                cameras = previous.cameras
                rtsp_port = previous.rtsp_port
                http_port = previous.http_port
                webrtc_port = previous.webrtc_port
            else:
                raise
        else:
            if isinstance(cameras_payload, dict):
                raw_cameras = cameras_payload.get("cameras")
                if isinstance(raw_cameras, list):
                    cameras = [c for c in raw_cameras if isinstance(c, dict)]
                for key in ("rtsp_port", "http_port", "webrtc_port"):
                    if isinstance(cameras_payload.get(key), int):
                        if key == "rtsp_port":
                            rtsp_port = cameras_payload[key]
                        elif key == "http_port":
                            http_port = cameras_payload[key]
                        else:
                            webrtc_port = cameras_payload[key]

        vitals: dict[str, dict[str, Any]] = (
            dict(previous.vitals) if previous is not None else {}
        )
        error: str | None = None
        if isinstance(vitals_payload, BaseException):
            if isinstance(vitals_payload, UpdateFailed):
                error = str(vitals_payload)
                _LOGGER.debug("Bridge vitals refresh failed: %s", vitals_payload)
            else:
                raise vitals_payload
        elif isinstance(vitals_payload, dict):
            devices = vitals_payload.get("devices")
            if isinstance(devices, list):
                fresh: dict[str, dict[str, Any]] = {}
                for device in devices:
                    if not isinstance(device, dict):
                        continue
                    name = device.get("name") or device.get("dsn")
                    sensors = device.get("sensors")
                    if not isinstance(name, str) or not isinstance(sensors, dict):
                        continue
                    # Camera room sensors are published with kind "cam";
                    # accept any device whose sensors look like camera
                    # telemetry too (sock entries carry vitals instead).
                    if device.get("kind") not in (None, "cam"):
                        continue
                    fresh[name] = {
                        "sensors": sensors,
                        "ts": device.get("ts"),
                        "kind": device.get("kind"),
                    }
                vitals = fresh

        return BridgeData(
            cameras=cameras,
            rtsp_port=rtsp_port,
            http_port=http_port,
            webrtc_port=webrtc_port,
            vitals=vitals,
            error=error,
        )

    # ------------------------------------------------------------------
    # Lookups
    # ------------------------------------------------------------------
    def camera_for_dsn(self, dsn: str | None) -> dict[str, Any] | None:
        """Find the bridge camera entry matching an Owlet camera DSN."""
        cameras = self.data.cameras if self.data else []
        if dsn:
            target = dsn.strip().upper()
            for camera in cameras:
                if str(camera.get("camera_dsn") or "").strip().upper() == target:
                    return camera
            for camera in cameras:
                if str(camera.get("name") or "").strip().upper() == target:
                    return camera
        if len(cameras) == 1:
            # Bridge camera DSNs can differ from the cloud service DSN (e.g.
            # an internal serial); with a single bridge camera there is no
            # ambiguity.
            return cameras[0]
        return None

    def rtsp_url_for_dsn(self, dsn: str | None) -> str | None:
        """Return the live RTSP URL for a camera DSN (from bridge discovery)."""
        camera = self.camera_for_dsn(dsn)
        if camera is None:
            return None
        name = camera.get("name")
        if not isinstance(name, str) or not name:
            return None
        host = urlsplit(self.base_url).hostname
        if not host:
            return None
        if ":" in host and not host.startswith("["):
            host = f"[{host}]"
        port = self.data.rtsp_port if self.data else DEFAULT_RTSP_PORT
        return f"rtsp://{host}:{port}/{quote(name, safe='')}"

    def sensors_for_dsn(
        self, dsn: str | None
    ) -> tuple[dict[str, Any], Any, str | None]:
        """Return ``(sensors, timestamp, bridge camera name)`` for a DSN."""
        camera = self.camera_for_dsn(dsn)
        if camera is None:
            return {}, None, None
        name = camera.get("name")
        if not isinstance(name, str) or not name:
            return {}, None, None
        entry = self.data.vitals.get(name) if self.data else None
        if not isinstance(entry, dict):
            return {}, None, name
        sensors = entry.get("sensors")
        return (sensors if isinstance(sensors, dict) else {}), entry.get("ts"), name

    def camera_stream_up(self, dsn: str | None) -> bool | None:
        camera = self.camera_for_dsn(dsn)
        if camera is None:
            return None
        value = camera.get("stream_up")
        return bool(value) if isinstance(value, bool) else None

    async def async_get_snapshot(self, dsn: str | None) -> bytes | None:
        """Fetch a live JPEG snapshot from the bridge for a camera DSN."""
        camera = self.camera_for_dsn(dsn)
        if camera is None:
            return None
        name = camera.get("name")
        if not isinstance(name, str) or not name:
            return None
        url = f"{self.base_url}/img/{quote(name, safe='')}.jpg"
        try:
            async with self._session.get(url, timeout=REQUEST_TIMEOUT) as resp:
                if resp.status != 200:
                    return None
                content_type = resp.headers.get("Content-Type", "")
                data = await resp.read()
        except (aiohttp.ClientError, asyncio.TimeoutError):
            return None
        if not data or "json" in content_type.lower():
            return None
        return bytes(data)
