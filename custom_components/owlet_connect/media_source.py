"""Expose the native camera audio-only stream as a Home Assistant media source."""

from __future__ import annotations

from homeassistant.components.media_player import BrowseError, MediaClass
from homeassistant.components.media_source import (
    BrowseMediaSource,
    MediaSource,
    MediaSourceItem,
    PlayMedia,
    Unresolvable,
)
from homeassistant.core import HomeAssistant

from .const import DOMAIN

_MEDIA_PATH = "/api/owlet_connect/audio/{entry_id}/{profile_id}"


async def async_get_media_source(hass: HomeAssistant) -> OwletConnectMediaSource:
    """Set up the Owlet Connect media source."""
    return OwletConnectMediaSource(hass)


class OwletConnectMediaSource(MediaSource):
    """Live audio-only streams from Owlet cameras."""

    name = "Owlet Connect"

    def __init__(self, hass: HomeAssistant) -> None:
        """Initialize the media source."""
        super().__init__(DOMAIN)
        self.hass = hass

    def _audio_cameras(self) -> list[tuple[str, str, str]]:
        cameras: list[tuple[str, str, str]] = []
        for entry in self.hass.config_entries.async_entries(DOMAIN):
            runtime = getattr(entry, "runtime_data", None)
            if runtime is None or runtime.cloud.data is None:
                continue
            for profile_id, profile in runtime.cloud.data.profile_data.items():
                manager = runtime.native_managers.get(profile_id)
                if manager is None or not profile.has_camera:
                    continue
                if not manager.audio_enabled:
                    continue
                name = profile.name or "Camera"
                cameras.append((entry.entry_id, profile_id, f"{name} camera audio"))
        return cameras

    def _find_camera(self, identifier: str) -> tuple[str, str, str] | None:
        entry_id, _, profile_id = identifier.partition("/")
        if not entry_id or not profile_id:
            return None
        for candidate in self._audio_cameras():
            if candidate[0] == entry_id and candidate[1] == profile_id:
                return candidate
        return None

    async def async_resolve_media(self, item: MediaSourceItem) -> PlayMedia:
        """Resolve an audio stream media item to the signed-ready HA URL."""
        camera = self._find_camera(item.identifier)
        if camera is None:
            raise Unresolvable(f"Could not resolve media item: {item.identifier}")
        entry_id, profile_id, _title = camera
        return PlayMedia(
            _MEDIA_PATH.format(entry_id=entry_id, profile_id=profile_id),
            "audio/aac",
        )

    async def async_browse_media(
        self, item: MediaSourceItem
    ) -> BrowseMediaSource:
        """Browse available camera audio streams."""
        if item.identifier:
            raise BrowseError("Unknown item")
        cameras = self._audio_cameras()
        return BrowseMediaSource(
            domain=DOMAIN,
            identifier=None,
            media_class=MediaClass.APP,
            media_content_type="",
            title=self.name,
            can_play=False,
            can_expand=True,
            children_media_class=MediaClass.MUSIC,
            children=[
                BrowseMediaSource(
                    domain=DOMAIN,
                    identifier=f"{entry_id}/{profile_id}",
                    media_class=MediaClass.MUSIC,
                    media_content_type="music",
                    title=title,
                    can_play=True,
                    can_expand=False,
                )
                for entry_id, profile_id, title in cameras
            ],
        )
