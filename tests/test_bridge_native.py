from __future__ import annotations

from unittest.mock import AsyncMock, patch

import pytest
from homeassistant import config_entries
from homeassistant.core import HomeAssistant

from custom_components.owlet_connect.const import (
    CONF_BRIDGE_URL,
    CONF_ENABLE_AYLA,
    CONF_ENABLE_CLIPS,
    CONF_LIVE_STREAM_URL,
    CONF_NATIVE_KEEP_WARM,
    CONF_NATIVE_VIDEO,
)
from custom_components.owlet_connect.diagnostics import (
    async_get_config_entry_diagnostics,
)

from .helpers import (
    BRIDGE_CAMERAS_URL,
    BRIDGE_JPEG,
    BRIDGE_URL,
    HLS_PLAYBACK_URL,
    make_test_mp4,
)
from .helpers import register_aws as _register_aws
from .helpers import register_cloud as _register_cloud
from .integration_common import (
    _FakeNativeManager,
    _make_entry,
)


# ---------------------------------------------------------------------------
# Bridge live video / live sensors
# ---------------------------------------------------------------------------
async def test_bridge_live_stream_sensors_and_snapshot(hass: HomeAssistant, aioclient_mock):
    from .helpers import register_bridge

    entry = _make_entry(
        data={CONF_ENABLE_AYLA: False}, options={CONF_BRIDGE_URL: BRIDGE_URL}
    )
    entry.add_to_hass(hass)
    _register_cloud(aioclient_mock)
    _register_aws(aioclient_mock)
    register_bridge(aioclient_mock)

    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    # Fine-interval live room sensors from the bridge (/api/vitals).
    state = hass.states.get("sensor.owlet_emma_room_temperature_bridge")
    assert state is not None
    assert float(state.state) == pytest.approx(21.5)
    assert state.attributes["bridge_camera"] == "nursery"
    assert hass.states.get("sensor.owlet_emma_room_humidity_bridge").state == "48.2"
    assert hass.states.get("sensor.owlet_emma_room_noise_bridge").state == "36.1"
    assert hass.states.get("sensor.owlet_emma_room_brightness_bridge").state == "120.0"
    assert hass.states.get("sensor.owlet_emma_camera_wi_fi_signal_bridge").state == "-55"

    # The bridge /api/vitals endpoint was polled with metric units.
    vitals_calls = [
        call
        for call in aioclient_mock.mock_calls
        if call[1].path == "/api/vitals"
    ]
    assert vitals_calls
    assert vitals_calls[0][1].query.get("units") == "metric"

    # Camera prefers the bridge RTSP stream + live JPEG snapshots.
    camera_state = hass.states.get("camera.owlet_emma_camera")
    assert camera_state is not None
    assert camera_state.attributes["stream_mode"] == "live_bridge"
    assert camera_state.attributes["bridge_camera"] == "nursery"

    camera = hass.data["camera"].get_entity("camera.owlet_emma_camera")
    assert await camera.stream_source() == "rtsp://bridge.local:18554/nursery"
    image = await camera.async_camera_image()
    assert image == BRIDGE_JPEG
    snapshot_calls = [
        call for call in aioclient_mock.mock_calls if call[1].path == "/img/nursery.jpg"
    ]
    assert len(snapshot_calls) == 1
    # No clip download was needed for the snapshot.
    assert not [
        call for call in aioclient_mock.mock_calls if str(call[1]).endswith("/getClip")
    ]

    diag = await async_get_config_entry_diagnostics(hass, entry)
    assert diag["bridge"]["enabled"] is True
    assert diag["bridge"]["cameras"][0]["camera_dsn"] == "OC0982091907118"
    assert diag["bridge"]["vitals"]["nursery"]["sensors"]["humidity"] == 48.2
    assert diag["entry"]["bridge_url_effective"] == BRIDGE_URL


async def test_bridge_unavailable_falls_back_to_clips(hass: HomeAssistant, aioclient_mock):
    entry = _make_entry(
        data={CONF_ENABLE_AYLA: False}, options={CONF_BRIDGE_URL: BRIDGE_URL}
    )
    entry.add_to_hass(hass)
    _register_cloud(aioclient_mock)
    _register_aws(aioclient_mock, clip=make_test_mp4())
    aioclient_mock.get(BRIDGE_CAMERAS_URL, status=500, json={"error": "down"})

    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    # Bridge is down, but setup survives and no live sensors are created.
    assert entry.state is config_entries.ConfigEntryState.LOADED
    assert hass.states.get("sensor.owlet_emma_room_temperature_bridge") is None
    camera = hass.data["camera"].get_entity("camera.owlet_emma_camera")
    assert camera is not None
    assert await camera.stream_source() == HLS_PLAYBACK_URL
    image = await camera.async_camera_image()
    assert image is not None and image.startswith(b"\xff\xd8\xff")
    state = hass.states.get("camera.owlet_emma_camera")
    assert state.attributes["stream_mode"] == "clip"


async def test_explicit_live_stream_url_without_clips(hass: HomeAssistant, aioclient_mock):
    entry = _make_entry(
        data={CONF_ENABLE_AYLA: False},
        options={
            CONF_ENABLE_CLIPS: False,
            CONF_LIVE_STREAM_URL: "rtsp://cam.local/live/{dsn}",
        },
    )
    entry.add_to_hass(hass)
    _register_cloud(aioclient_mock)

    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert entry.runtime_data.aws is None
    camera = hass.data["camera"].get_entity("camera.owlet_emma_camera")
    assert camera is not None
    assert await camera.stream_source() == "rtsp://cam.local/live/OC0982091907118"
    state = hass.states.get("camera.owlet_emma_camera")
    assert state.attributes["stream_mode"] == "live"

    with patch(
        "custom_components.owlet_connect.camera._live_url_to_jpeg",
        return_value=b"\xff\xd8\xff\xe0live\xff\xd9",
    ) as grab:
        image = await camera.async_camera_image()
        assert image == b"\xff\xd8\xff\xe0live\xff\xd9"
        assert grab.call_count == 1
        assert grab.call_args[0][0] == "rtsp://cam.local/live/OC0982091907118"

    with patch(
        "custom_components.owlet_connect.camera._live_url_to_jpeg", return_value=None
    ):
        assert await camera.async_camera_image() is None

    diag = await async_get_config_entry_diagnostics(hass, entry)
    assert diag["live_stream"]["url_configured"] is True


# ---------------------------------------------------------------------------
# Embedded native TUTK runtime wiring (fake manager for unit-level coverage)
# ---------------------------------------------------------------------------


async def test_native_runtime_camera_sensors_and_probe(hass: HomeAssistant, aioclient_mock):
    _FakeNativeManager.created = []
    entry = _make_entry(
        data={CONF_ENABLE_AYLA: False},
        options={CONF_ENABLE_CLIPS: False, CONF_NATIVE_KEEP_WARM: True},
    )
    entry.add_to_hass(hass)
    _register_cloud(aioclient_mock)

    with (
        patch(
            "custom_components.owlet_connect.OwletRuntimeManager", _FakeNativeManager
        ),
        patch(
            "custom_components.owlet_connect.native.acquire.async_ensure_qemu",
            new=AsyncMock(),
        ),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    assert entry.state is config_entries.ConfigEntryState.LOADED
    assert len(_FakeNativeManager.created) == 1
    manager = _FakeNativeManager.created[0]
    assert manager.camera_identifier == "OC0982091907118"
    assert manager.audio_enabled is True
    assert entry.runtime_data.native_managers == {"profile-1": manager}
    # Auto-probed in the background because a runtime package is present, and
    # pre-warmed because keep-warm is enabled.
    assert manager.probe_calls == 1
    assert manager.prewarm_calls == 1

    # Native status + live room sensors.
    state = hass.states.get("sensor.owlet_emma_native_video_status")
    assert state is not None
    assert state.state == "ready"
    assert state.attributes["stream_available"] is True
    assert state.attributes["local_sensors_enabled"] is True
    state = hass.states.get("sensor.owlet_emma_room_temperature_live")
    assert state is not None
    assert float(state.state) == pytest.approx(22.0)
    assert state.attributes["source"] == "camera_live_stream"
    assert state.attributes["updated"].startswith("2026-12-22T10:00:00")
    assert hass.states.get("sensor.owlet_emma_room_humidity_live").state == "50"
    assert hass.states.get("sensor.owlet_emma_room_noise_live").state == "40"
    assert hass.states.get("sensor.owlet_emma_room_brightness_live").state == "300"
    assert hass.states.get("sensor.owlet_emma_camera_wi_fi_signal_live").state == "-60"

    # Camera exists without clips (native-only) and streams the loopback source.
    camera_state = hass.states.get("camera.owlet_emma_camera")
    assert camera_state is not None
    assert camera_state.attributes["stream_mode"] == "live_native"
    assert camera_state.attributes["native_status"] == "ready"
    assert camera_state.attributes["audio_status"] == "streaming"
    camera = hass.data["camera"].get_entity("camera.owlet_emma_camera")
    assert await camera.stream_source() == "http://127.0.0.1:9999/owlet-cam.ts"

    with patch(
        "custom_components.owlet_connect.camera._h264_file_to_jpeg",
        return_value=b"\xff\xd8\xff\xe0native\xff\xd9",
    ) as decode:
        image = await camera.async_camera_image()
        assert image == b"\xff\xd8\xff\xe0native\xff\xd9"
        image_again = await camera.async_camera_image()
        assert image_again == image
        # Cached for 5 seconds: manager capture + decode called once.
        assert manager.capture_calls == 1
        assert decode.call_count == 1

    # While the stream is active (keep-warm or a viewer), still images skip
    # the one-shot capture and grab a frame from the warm loopback source.
    manager.snapshot.stream_active = True
    manager.capture_calls = 0
    with patch(
        "custom_components.owlet_connect.camera._live_url_to_jpeg",
        return_value=b"\xff\xd8\xff\xe0live\xff\xd9",
    ) as live_grab:
        live_image = await camera.async_camera_image()
        assert live_image == b"\xff\xd8\xff\xe0live\xff\xd9"
        live_again = await camera.async_camera_image()
        assert live_again == live_image
        assert manager.capture_calls == 0
        assert live_grab.call_count == 1
        assert live_grab.call_args[0][0] == "http://127.0.0.1:9999/owlet-cam.ts"

    # Fast path: the loopback server's cached SPS/PPS/IDR is decoded directly
    # in-process without opening a second HTTP/TS connection.
    camera._live_image_cache = None
    manager.latest_stream_keyframe = b"\x00\x00\x00\x01\x65raw-keyframe"
    with (
        patch(
            "custom_components.owlet_connect.camera._h264_bytes_to_jpeg",
            return_value=b"\xff\xd8\xff\xe0fast\xff\xd9",
        ) as fast_decode,
        patch(
            "custom_components.owlet_connect.camera._live_url_to_jpeg",
            return_value=b"\xff\xd8\xff\xe0unused\xff\xd9",
        ) as live_grab_unused,
    ):
        fast_image = await camera.async_camera_image()
        assert fast_image == b"\xff\xd8\xff\xe0fast\xff\xd9"
        assert fast_decode.call_count == 1
        assert fast_decode.call_args[0][0] == manager.latest_stream_keyframe
        assert live_grab_unused.call_count == 0
    del manager.latest_stream_keyframe
    manager.snapshot.stream_active = False

    diag = await async_get_config_entry_diagnostics(hass, entry)
    assert diag["native"]["enabled"] is True
    assert diag["native"]["keep_warm"] is True
    native_manager = diag["native"]["managers"][0]
    assert native_manager["status"] == "ready"
    assert native_manager["stream_available"] is True
    assert native_manager["sensors"]["temperature"] == 22

    # Unloading shuts the native runtime down.
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    assert manager.shutdown_calls == 1


async def test_native_runtime_disabled_in_options(hass: HomeAssistant, aioclient_mock):
    _FakeNativeManager.created = []
    entry = _make_entry(
        data={CONF_ENABLE_AYLA: False},
        options={CONF_ENABLE_CLIPS: False, CONF_NATIVE_VIDEO: False},
    )
    entry.add_to_hass(hass)
    _register_cloud(aioclient_mock)
    with patch(
        "custom_components.owlet_connect.OwletRuntimeManager", _FakeNativeManager
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    assert _FakeNativeManager.created == []
    assert entry.runtime_data.native_managers == {}
    assert hass.states.get("camera.owlet_emma_camera") is None
    assert hass.states.get("sensor.owlet_emma_native_video_status") is None


def test_h264_bytes_to_jpeg_decodes_annex_b_keyframe():
    import io

    import av

    from custom_components.owlet_connect.camera import _h264_bytes_to_jpeg

    assert _h264_bytes_to_jpeg(b"not h264") is None
    buffer = io.BytesIO()
    with av.open(buffer, mode="w", format="h264") as container:
        stream = container.add_stream("libx264", rate=1)
        stream.width = 64
        stream.height = 48
        stream.pix_fmt = "yuv420p"
        stream.options = {"preset": "ultrafast", "tune": "zerolatency"}
        frame = av.VideoFrame(64, 48, "yuv420p")
        for plane in frame.planes:
            plane.update(b"\x80" * plane.buffer_size)
        for packet in stream.encode(frame):
            container.mux(packet)
        for packet in stream.encode():
            container.mux(packet)
    jpeg = _h264_bytes_to_jpeg(buffer.getvalue())
    assert jpeg is not None and jpeg.startswith(b"\xff\xd8\xff")
