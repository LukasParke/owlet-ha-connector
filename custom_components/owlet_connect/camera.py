"""Camera entity for Owlet Connect: plays the latest recorded Owlet camera clip.

The Owlet cloud stores camera recordings (motion, sound and crying clips) in
AWS Kinesis Video Streams and lists them through the account's clips API. This
camera streams the most recent clip (HLS via GetHLSStreamingSessionURL) and
can serve a still frame extracted from the clip (MP4 via GetClip) when PyAV
and Pillow are available.
"""

from __future__ import annotations

import io
import logging
from typing import Any

from homeassistant.components.camera import Camera, CameraEntityFeature
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .aws import OwletAwsError
from .coordinator import OwletCloudCoordinator, OwletRuntimeData
from .entity import profile_device_info
from .extract import ClipInfo

_LOGGER = logging.getLogger(__name__)


def _mp4_to_jpeg(mp4: bytes) -> bytes | None:
    """Decode the first video frame of an MP4 clip to JPEG (if PyAV/Pillow exist)."""
    try:
        import av  # type: ignore[import-not-found]
        from PIL import Image  # type: ignore[import-not-found]  # noqa: F401
    except Exception:  # noqa: BLE001 - optional dependencies
        return None
    try:
        with av.open(io.BytesIO(mp4)) as container:
            for frame in container.decode(video=0):
                image = frame.to_image()
                image.thumbnail((1280, 1280))
                out = io.BytesIO()
                image.save(out, format="JPEG", quality=80)
                return out.getvalue()
    except Exception:  # noqa: BLE001 - decoding is best effort
        _LOGGER.debug("Could not extract a still image from the clip", exc_info=True)
    return None


class OwletClipCamera(CoordinatorEntity[OwletCloudCoordinator], Camera):
    """Stream the latest recorded clip of an Owlet profile's camera."""

    _attr_supported_features = CameraEntityFeature.STREAM
    _attr_brand = "Owlet"
    _attr_name = "Camera"

    def __init__(self, runtime: OwletRuntimeData, profile_id: str) -> None:
        CoordinatorEntity.__init__(self, runtime.cloud)
        # Camera.__init__ does not call super().__init__(), so initialise it
        # explicitly (access tokens, stream state, WebRTC provider fields).
        Camera.__init__(self)
        self._runtime = runtime
        self._profile_id = profile_id
        self._attr_has_entity_name = True
        self._attr_unique_id = f"{runtime.entry_id}_profile_{profile_id}_camera"
        self._image_cache: tuple[tuple[Any, ...], bytes] | None = None

    @property
    def device_info(self):
        return profile_device_info(self._runtime, self._profile_id)

    @property
    def _profile(self):
        data = self.coordinator.data
        if data is None:
            return None
        return data.profile_data.get(self._profile_id)

    @property
    def _latest_clip(self) -> ClipInfo | None:
        profile = self._profile
        return profile.latest_clip if profile else None

    @property
    def available(self) -> bool:
        profile = self._profile
        return super().available and profile is not None and profile.has_camera

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        profile = self._profile
        if profile is None:
            return None
        clip = profile.latest_clip
        attrs: dict[str, Any] = {
            "clip_count": profile.metrics.get("clip_count"),
        }
        if clip is not None:
            attrs.update(
                {
                    "clip_start": clip.start.isoformat(),
                    "clip_end": clip.end.isoformat(),
                    "clip_event": clip.event_label,
                    "clip_name": clip.name,
                    "clip_stream": clip.stream,
                }
            )
            if clip.expire is not None:
                attrs["clip_expires"] = clip.expire.isoformat()
        # Recent clip history (newest first, metadata only) so automations can
        # see the other recordings that are available to stream.
        attrs["clips"] = [
            {
                "start": item.start.isoformat(),
                "end": item.end.isoformat(),
                "event": item.event_label,
                "name": item.name,
                "stream": item.stream,
                "expires": item.expire.isoformat() if item.expire else None,
            }
            for item in reversed(profile.clips[-10:])
        ]
        if not profile.clips:
            # Surface why there is nothing to play (endpoint errors/status).
            clip_status = {
                key: value
                for key, value in profile.debug.items()
                if key.startswith("clips")
                and not key.endswith(("_payload", "_sample"))
            }
            if clip_status:
                attrs["clips_status"] = clip_status
        return {key: value for key, value in attrs.items() if value is not None}

    async def stream_source(self) -> str | None:
        """Return an HLS URL for the latest clip."""
        aws = self._runtime.aws
        clip = self._latest_clip
        if aws is None or clip is None:
            return None
        environment = self._runtime.client.environment
        try:
            return await aws.async_get_hls_url(
                clip.stream,
                clip.start.timestamp(),
                clip.end.timestamp(),
                region=environment.aws_region,
                role_arn=environment.aws_role_arn,
            )
        except OwletAwsError as err:
            _LOGGER.warning("Could not get the clip stream URL: %s", err)
            return None

    async def async_camera_image(
        self, width: int | None = None, height: int | None = None
    ) -> bytes | None:
        """Return a still frame of the latest clip (uses Kinesis Video GetClip)."""
        aws = self._runtime.aws
        clip = self._latest_clip
        if aws is None or clip is None:
            return None
        cache_key = (clip.stream, clip.start, clip.end)
        if self._image_cache is not None and self._image_cache[0] == cache_key:
            return self._image_cache[1]
        environment = self._runtime.client.environment
        try:
            mp4 = await aws.async_get_clip(
                clip.stream,
                clip.start.timestamp(),
                clip.end.timestamp(),
                region=environment.aws_region,
                role_arn=environment.aws_role_arn,
            )
        except OwletAwsError as err:
            _LOGGER.warning("Could not download the clip for a still image: %s", err)
            return None
        jpeg = _mp4_to_jpeg(mp4)
        if jpeg is None:
            return None
        self._image_cache = (cache_key, jpeg)
        return jpeg


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up one clip camera per profile that has an Owlet camera."""
    runtime: OwletRuntimeData = entry.runtime_data
    known_profiles: set[str] = set()

    def _add_new_cameras() -> None:
        if runtime.aws is None:
            # Clips are disabled in the options; a clip camera cannot play.
            return
        data = runtime.cloud.data
        if data is None:
            return
        new_entities: list[OwletClipCamera] = []
        for profile_id, profile in data.profile_data.items():
            if profile_id in known_profiles or not profile.has_camera:
                continue
            known_profiles.add(profile_id)
            new_entities.append(OwletClipCamera(runtime, profile_id))
        if new_entities:
            async_add_entities(new_entities)

    _add_new_cameras()
    entry.async_on_unload(runtime.cloud.async_add_listener(_add_new_cameras))
