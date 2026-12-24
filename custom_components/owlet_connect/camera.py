"""Camera entity for Owlet Connect.

Live video is preferred when available, in this order:

1. The embedded native TUTK runtime (Owlet-To-Rtsp style clean-room helper
   driving the user-supplied ThroughTek libraries from an Owlet app, exposed
   as a loopback H.264/MPEG-TS source owned by this integration).
2. An explicit RTSP/HLS ``live_stream_url`` option.
3. An Owlet-To-Rtsp bridge (auto-discovered RTSP + live snapshots).
4. Owlet's recorded clips from AWS Kinesis Video (HLS + MP4 still frames).
"""

from __future__ import annotations

import asyncio
import io
import logging
import time
from typing import Any

from homeassistant.components.camera import Camera, CameraEntityFeature
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .audio import async_signed_audio_url
from .aws import OwletAwsError
from .coordinator import OwletCloudCoordinator, OwletRuntimeData
from .entity import profile_device_info
from .extract import ClipInfo
from .native.manager import OwletRuntimeError

_LOGGER = logging.getLogger(__name__)


LIVE_SNAPSHOT_TIMEOUT = 12.0
_LIVE_OPEN_OPTIONS = {
    "rtsp_transport": "tcp",
    "stimeout": "8000000",
}


def _frame_to_jpeg(container: Any) -> bytes | None:
    """Decode the first video frame of an opened PyAV container to JPEG."""
    for frame in container.decode(video=0):
        image = frame.to_image()
        image.thumbnail((1280, 1280))
        out = io.BytesIO()
        image.save(out, format="JPEG", quality=80)
        return out.getvalue()
    return None


def _mp4_to_jpeg(mp4: bytes) -> bytes | None:
    """Decode the first video frame of an MP4 clip to JPEG (if PyAV/Pillow exist)."""
    try:
        import av  # type: ignore[import-not-found]
        from PIL import Image  # type: ignore[import-not-found]  # noqa: F401
    except Exception:  # noqa: BLE001 - optional dependencies
        return None
    try:
        with av.open(io.BytesIO(mp4)) as container:
            return _frame_to_jpeg(container)
    except Exception:  # noqa: BLE001 - decoding is best effort
        _LOGGER.debug("Could not extract a still image from the clip", exc_info=True)
    return None


def _h264_file_to_jpeg(path: Any) -> bytes | None:
    """Decode one Annex-B H.264 capture file (native snapshot) to JPEG."""
    try:
        import av  # type: ignore[import-not-found]
        from PIL import Image  # type: ignore[import-not-found]  # noqa: F401
    except Exception:  # noqa: BLE001 - optional dependencies
        return None
    try:
        with av.open(str(path), format="h264") as container:
            return _frame_to_jpeg(container)
    except Exception:  # noqa: BLE001 - decoding is best effort
        _LOGGER.debug("Could not decode the native H.264 snapshot", exc_info=True)
    return None


def _h264_bytes_to_jpeg(data: bytes) -> bytes | None:
    """Decode one cached Annex-B keyframe to JPEG without HTTP/MPEG-TS overhead."""
    try:
        import av  # type: ignore[import-not-found]
        from PIL import Image  # type: ignore[import-not-found]  # noqa: F401
    except Exception:  # noqa: BLE001 - optional dependencies
        return None
    try:
        with av.open(io.BytesIO(data), format="h264") as container:
            return _frame_to_jpeg(container)
    except Exception:  # noqa: BLE001 - decoding is best effort
        _LOGGER.debug("Could not decode the cached live keyframe", exc_info=True)
    return None


def _live_url_to_jpeg(url: str) -> bytes | None:
    """Grab one frame from a live RTSP/HTTP(S) stream (blocking; run in executor)."""
    try:
        import av  # type: ignore[import-not-found]
        from PIL import Image  # type: ignore[import-not-found]  # noqa: F401
    except Exception:  # noqa: BLE001 - optional dependencies
        return None
    try:
        options = _LIVE_OPEN_OPTIONS if url.startswith(("rtsp://", "rtsps://")) else None
        with av.open(url, options=options) as container:
            return _frame_to_jpeg(container)
    except Exception:  # noqa: BLE001 - live snapshot is best effort
        _LOGGER.debug("Could not grab a live snapshot from %s", url, exc_info=True)
    return None


class OwletClipCamera(CoordinatorEntity[OwletCloudCoordinator], Camera):
    """Stream the latest recorded clip of an Owlet profile's camera."""

    _attr_supported_features = CameraEntityFeature.STREAM
    _attr_brand = "Owlet"
    _attr_model = "Owlet Camera"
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
        self._native_image_cache: tuple[float, bytes] | None = None
        self._live_image_cache: tuple[float, bytes] | None = None
        self._live_snapshot_lock = asyncio.Lock()
        self._native_snapshot_lock = asyncio.Lock()
        self._audio_url_cache: tuple[float, str | None] | None = None

    @property
    def device_info(self):
        return profile_device_info(self._runtime, self._profile_id)

    @property
    def _native_manager(self):
        return self._runtime.native_managers.get(self._profile_id)

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        manager = self._native_manager
        if manager is not None:
            self.async_on_remove(
                manager.async_add_listener(self.async_write_ha_state)
            )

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
        if not (super().available and profile is not None and profile.has_camera):
            return False
        runtime = self._runtime
        manager = self._native_manager
        if manager is not None and manager.stream_available:
            return True
        has_fallback = bool(
            runtime.aws is not None
            or runtime.live_stream_url
            or runtime.bridge is not None
        )
        if has_fallback:
            return True
        # Native streaming only: unavailable until the runtime is prepared.
        return False

    def _live_source(self, profile: Any) -> str | None:
        """Return the explicit live stream URL for a profile (with {dsn})."""
        template = self._runtime.live_stream_url
        if not template:
            return None
        dsn = profile.camera_dsn if profile is not None else None
        return template.replace("{dsn}", dsn or "")

    def _bridge_camera(self, profile: Any) -> dict[str, Any] | None:
        bridge = self._runtime.bridge
        if bridge is None or profile is None:
            return None
        return bridge.camera_for_dsn(profile.camera_dsn)

    def _stream_mode(self, profile: Any) -> str | None:
        if profile is None:
            return None
        if self._live_source(profile):
            return "live"
        manager = self._native_manager
        if manager is not None and manager.stream_available:
            return "live_native"
        if self._bridge_camera(profile) is not None:
            return "live_bridge"
        if self._runtime.aws is not None and profile.latest_clip is not None:
            return "clip"
        return None

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        profile = self._profile
        if profile is None:
            return None
        clip = profile.latest_clip
        attrs: dict[str, Any] = {
            "clip_count": profile.metrics.get("clip_count"),
            "stream_mode": self._stream_mode(profile),
        }
        bridge_camera = self._bridge_camera(profile)
        if bridge_camera is not None:
            attrs["bridge_camera"] = bridge_camera.get("name")
        manager = self._native_manager
        if manager is not None:
            snap = manager.snapshot
            attrs.update(
                {
                    "native_status": snap.status,
                    "native_error": snap.last_error_code,
                    "native_libraries_compatible": snap.libraries_compatible,
                    "native_application_status": snap.application_status,
                    "native_stream_status": snap.stream_status,
                    "native_stream_healthy": snap.stream_healthy,
                    "audio_status": snap.audio_status,
                }
            )
            audio_url = self._audio_stream_url(manager)
            if audio_url:
                attrs["audio_stream_url"] = audio_url
            live_environment = {
                "temperature_c": getattr(snap, "temperature", None),
                "humidity_percent": getattr(snap, "humidity", None),
                "noise_db": getattr(snap, "sound_level", None),
                "brightness_lx": getattr(snap, "illuminance", None),
                "wifi_signal_dbm": getattr(snap, "wifi_signal", None),
            }
            live_environment = {
                key: value
                for key, value in live_environment.items()
                if value is not None
            }
            if live_environment:
                attrs["live_environment"] = live_environment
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

    def _audio_stream_url(self, manager: Any) -> str | None:
        """Return a cached signed URL for the audio-only stream."""
        now = time.monotonic()
        cached = self._audio_url_cache
        if cached is not None and now - cached[0] < 12 * 3600:
            return cached[1]
        url: str | None = None
        if (
            self.hass is not None
            and getattr(manager, "audio_enabled", False)
            and getattr(manager, "stream_available", False)
        ):
            url = async_signed_audio_url(
                self.hass, self._runtime.entry_id, self._profile_id
            )
        # Only cache successful URLs so the attribute appears as soon as the
        # native runtime becomes ready after startup.
        if url is not None:
            self._audio_url_cache = (now, url)
        return url

    async def _async_native_snapshot(self, manager: Any) -> bytes | None:
        """Capture and decode a native H.264 snapshot with a short cache."""
        cached = self._native_image_cache
        if cached is not None and time.monotonic() - cached[0] < 5.0:
            return cached[1]
        async with self._native_snapshot_lock:
            cached = self._native_image_cache
            if cached is not None and time.monotonic() - cached[0] < 5.0:
                return cached[1]

            async def _decode(path: Any) -> bytes | None:
                if self.hass is None:
                    return None
                try:
                    return await self.hass.async_add_executor_job(
                        _h264_file_to_jpeg, path
                    )
                except Exception:  # noqa: BLE001
                    return None

            try:
                image = await manager.async_capture_snapshot(_decode)
            except Exception:  # noqa: BLE001 - fall back to stream/bridge/clip
                image = None
            if image:
                self._native_image_cache = (time.monotonic(), image)
            return image

    async def stream_source(self) -> str | None:
        """Return a live stream URL when configured, else the latest clip HLS URL."""
        profile = self._profile
        if profile is None:
            return None

        # 1) Explicit live stream URL (e.g. from the Owlet-To-Rtsp bridge).
        live_url = self._live_source(profile)
        if live_url:
            return live_url

        # 2) Embedded native TUTK runtime (loopback MPEG-TS source).
        manager = self._native_manager
        if manager is not None and manager.stream_available:
            try:
                native_url = await manager.async_get_stream_source()
            except OwletRuntimeError as err:
                _LOGGER.debug("Native stream source unavailable: %s", err)
                native_url = None
            if native_url:
                return native_url

        # 3) Bridge auto-discovery (GET /api/cameras -> rtsp://host:port/<name>).
        bridge = self._runtime.bridge
        if bridge is not None:
            rtsp_url = bridge.rtsp_url_for_dsn(profile.camera_dsn)
            if rtsp_url:
                return rtsp_url

        # 4) Recorded clip via AWS Kinesis Video (HLS).
        aws = self._runtime.aws
        clip = profile.latest_clip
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
        """Return a live snapshot when available, else the latest clip frame."""
        profile = self._profile
        if profile is None:
            return None

        # 1) Native snapshot from the embedded TUTK runtime (H.264 capture
        #    decoded to JPEG; cached briefly because snapshots open a short
        #    native camera session).
        manager = self._native_manager
        if (
            manager is not None
            and manager.snapshot_available
            and not manager.snapshot.stream_active
        ):
            image = await self._async_native_snapshot(manager)
            if image:
                return image
        if manager is not None and manager.stream_available and self.hass is not None:
            # A live stream may already be active (either a viewer or the
            # keep-warm producer); snapshot_capture refuses while streaming.
            # Decode the loopback server's newest cached SPS/PPS/IDR in-process
            # first (no HTTP/MPEG-TS demux round trip); fall back to grabbing a
            # frame from the loopback URL. A short cache plus a lock coalesces
            # repeated dashboard thumbnail requests.
            cached = self._live_image_cache
            if cached is not None and time.monotonic() - cached[0] < 2.0:
                return cached[1]
            async with self._live_snapshot_lock:
                cached = self._live_image_cache
                if cached is not None and time.monotonic() - cached[0] < 2.0:
                    return cached[1]
                keyframe = getattr(manager, "latest_stream_keyframe", None)
                if keyframe:
                    try:
                        jpeg = await asyncio.wait_for(
                            self.hass.async_add_executor_job(
                                _h264_bytes_to_jpeg, keyframe
                            ),
                            timeout=LIVE_SNAPSHOT_TIMEOUT,
                        )
                    except (asyncio.TimeoutError, Exception):  # noqa: BLE001
                        jpeg = None
                    if jpeg:
                        self._live_image_cache = (time.monotonic(), jpeg)
                        return jpeg
                try:
                    native_source = await manager.async_get_stream_source()
                    if native_source:
                        jpeg = await asyncio.wait_for(
                            self.hass.async_add_executor_job(
                                _live_url_to_jpeg, native_source
                            ),
                            timeout=LIVE_SNAPSHOT_TIMEOUT,
                        )
                        if jpeg:
                            self._live_image_cache = (time.monotonic(), jpeg)
                            return jpeg
                except Exception:  # noqa: BLE001
                    pass

        # 2) Live JPEG from the bridge (fast HTTP snapshot of the live stream).
        bridge = self._runtime.bridge
        if bridge is not None and bridge.camera_for_dsn(profile.camera_dsn) is not None:
            snapshot = await bridge.async_get_snapshot(profile.camera_dsn)
            if snapshot:
                return snapshot

        # 3) Explicit live stream URL: grab a frame with PyAV in the executor.
        live_url = self._live_source(profile)
        if live_url and self.hass is not None:
            try:
                jpeg = await asyncio.wait_for(
                    self.hass.async_add_executor_job(_live_url_to_jpeg, live_url),
                    timeout=LIVE_SNAPSHOT_TIMEOUT,
                )
            except (asyncio.TimeoutError, Exception):  # noqa: BLE001
                jpeg = None
            if jpeg:
                return jpeg

        # 4) Recorded clip frame via AWS Kinesis Video GetClip.
        aws = self._runtime.aws
        clip = profile.latest_clip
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

    def _native_configured() -> bool:
        return any(
            manager.snapshot.proprietary_files_present
            or manager.snapshot.status not in ("not_prepared", "stopped")
            for manager in runtime.native_managers.values()
        )

    def _add_new_cameras() -> None:
        if (
            runtime.aws is None
            and not runtime.live_stream_url
            and runtime.bridge is None
            and not _native_configured()
        ):
            # Neither clips nor a configured live stream source exist yet.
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
    for manager in set(runtime.native_managers.values()):
        entry.async_on_unload(manager.async_add_listener(_add_new_cameras))
