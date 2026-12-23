"""Audio-only stream endpoint for the native Owlet camera audio.

The native helper already receives incoming AAC audio from the camera while a
live session is active. The loopback server exposes those frames on a private
``/owlet-cam.aac`` endpoint; this module proxies that stream through Home
Assistant's authenticated HTTP server so it can be played by media players,
go2rtc/ffmpeg or a browser on the local network without loading the video.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import timedelta

from aiohttp import ClientTimeout, web
from homeassistant.components.http import HomeAssistantView
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import EVENT_HOMEASSISTANT_STARTED
from homeassistant.core import Event, HomeAssistant, callback
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .const import DOMAIN

_LOGGER = logging.getLogger(__name__)

AUDIO_STREAM_PATH = "/api/owlet_connect/audio/{entry_id}/{profile_id}"
_AUDIO_VIEW_REGISTERED = f"{DOMAIN}_audio_view_registered"
_SIGNED_URL_LIFETIME = timedelta(hours=24)
_SIGNED_URL_CACHE_SECONDS = 12 * 3600


def async_register_audio_view(hass: HomeAssistant) -> None:
    """Register the authenticated audio proxy view once per HA instance."""

    @callback
    def _register(_event: Event | None = None) -> None:
        http = getattr(hass, "http", None)
        if http is None or hass.data.get(_AUDIO_VIEW_REGISTERED):
            return
        http.register_view(OwletAudioStreamView())
        hass.data[_AUDIO_VIEW_REGISTERED] = True

    _register()
    if not hass.data.get(_AUDIO_VIEW_REGISTERED) and getattr(hass, "bus", None):
        # If the http component is still loading, register once HA starts.
        hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STARTED, _register)


def async_signed_audio_url(
    hass: HomeAssistant, entry_id: str, profile_id: str
) -> str | None:
    """Return a temporary signed URL for the profile's audio-only stream."""
    if getattr(hass, "http", None) is None:
        return None
    try:
        from homeassistant.components.http.auth import async_sign_path

        signed = async_sign_path(
            hass,
            f"/api/owlet_connect/audio/{entry_id}/{profile_id}",
            _SIGNED_URL_LIFETIME,
        )
    except Exception:  # noqa: BLE001 - URL generation is best effort
        _LOGGER.debug("Could not sign the Owlet audio stream URL", exc_info=True)
        return None
    try:
        from homeassistant.helpers.network import get_url

        base = get_url(hass)
    except Exception:  # noqa: BLE001 - fall back to a relative path
        return signed
    return f"{base.rstrip('/')}/{signed.lstrip('/')}"


class OwletAudioStreamView(HomeAssistantView):
    """Proxy the native audio-only loopback stream with HA authentication."""

    url = AUDIO_STREAM_PATH
    name = f"api:{DOMAIN}:audio"
    requires_auth = True

    async def get(
        self, request: web.Request, entry_id: str, profile_id: str
    ) -> web.StreamResponse:
        hass: HomeAssistant = request.app["hass"]
        entry = hass.config_entries.async_get_entry(entry_id)
        if entry is None or entry.state is not ConfigEntryState.LOADED:
            raise web.HTTPNotFound()
        runtime = getattr(entry, "runtime_data", None)
        manager = runtime.native_managers.get(profile_id) if runtime else None
        if (
            manager is None
            or not manager.audio_enabled
            or not manager.stream_available
        ):
            raise web.HTTPNotFound()
        try:
            loopback_url = await manager.async_get_audio_stream_source()
        except Exception as err:  # noqa: BLE001 - runtime unavailable
            _LOGGER.debug("Owlet audio stream is unavailable: %s", err)
            raise web.HTTPServiceUnavailable() from err

        session = async_get_clientsession(hass)
        # No total timeout: this response is a live stream that stays open
        # until the listener disconnects.
        upstream = await session.get(
            loopback_url,
            timeout=ClientTimeout(total=None, sock_connect=10, sock_read=None),
        )
        if upstream.status != 200:
            upstream.close()
            raise web.HTTPServiceUnavailable()

        response = web.StreamResponse(
            status=200,
            reason="OK",
            headers={
                "Content-Type": upstream.headers.get("Content-Type", "audio/aac"),
                "Cache-Control": "no-store",
                "Connection": "close",
            },
        )
        await response.prepare(request)
        try:
            async for chunk in upstream.content.iter_chunked(4096):
                await response.write(chunk)
        except (ConnectionError, asyncio.CancelledError):
            pass
        finally:
            upstream.close()
            try:
                await response.write_eof()
            except (ConnectionError, RuntimeError):
                pass
        return response
