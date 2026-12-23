"""Tests for native audio muxing, audio-only streaming and audio media source."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from urllib.parse import urlsplit

from homeassistant.components.media_source import MediaSourceItem, PlayMedia

from custom_components.owlet_connect.audio import (
    OwletAudioStreamView,
    async_register_audio_view,
)
from custom_components.owlet_connect.const import DEFAULT_NATIVE_AUDIO, DOMAIN
from custom_components.owlet_connect.media_source import OwletConnectMediaSource
from custom_components.owlet_connect.native import const as native_const
from custom_components.owlet_connect.native.stream import (
    H264LoopbackServer,
    _adts_header,
    _loas_header,
)

SPS = b"\x00\x00\x00\x01\x67sps"
PPS = b"\x00\x00\x01\x68pps"
IDR = b"\x00\x00\x00\x01\x65idr"


def _packet_pid(packet: bytes) -> int:
    return ((packet[1] & 0x1F) << 8) | packet[2]


async def _open_stream(url: str) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
    parsed = urlsplit(url)
    assert parsed.hostname == "127.0.0.1"
    reader, writer = await asyncio.open_connection("127.0.0.1", parsed.port)
    writer.write(
        f"GET {parsed.path} HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n".encode()
    )
    await writer.drain()
    return reader, writer


async def _noop() -> None:
    return None


def test_audio_is_enabled_by_default():
    assert DEFAULT_NATIVE_AUDIO is True
    assert native_const.DEFAULT_ENABLE_AUDIO is True


async def test_audio_only_loopback_endpoint_streams_framed_aac(socket_enabled):
    starts = 0
    stops = asyncio.Event()

    async def on_first_client() -> None:
        nonlocal starts
        starts += 1

    async def on_last_client() -> None:
        stops.set()

    server = H264LoopbackServer(
        on_first_client=on_first_client,
        on_last_client=on_last_client,
        audio_enabled=True,
    )
    ts_url = await server.async_start()
    audio_url = server.audio_url
    assert ts_url.endswith("/owlet-cam.ts")
    assert audio_url is not None and audio_url.endswith("/owlet-cam.aac")
    assert server.audio_client_count == 0

    audio_reader, audio_writer = await _open_stream(audio_url)
    headers = await audio_reader.readuntil(b"\r\n\r\n")
    assert b"200 OK" in headers
    assert b"Content-Type: audio/aac" in headers
    assert starts == 1
    assert server.client_count == 1
    assert server.audio_client_count == 1

    # Bare AAC with the Kalay codec label gets an ADTS header.
    assert await server.async_publish_audio(b"raw", codec_id=0x88)
    assert await asyncio.wait_for(audio_reader.readexactly(len(b"raw") + 7), 1) == (
        _adts_header(3) + b"raw"
    )

    # Native ADTS/LOAS frames pass through untouched, even for unknown codecs.
    adts = _adts_header(4) + b"aac!"
    assert await server.async_publish_audio(adts, codec_id=0x88)
    assert await asyncio.wait_for(audio_reader.readexactly(len(adts)), 1) == adts
    loas = _loas_header(4) + b"latm"
    assert await server.async_publish_audio(loas, codec_id=0x99)
    assert await asyncio.wait_for(audio_reader.readexactly(len(loas)), 1) == loas

    # A non-self-describing frame with an unknown codec id is rejected.
    assert not await server.async_publish_audio(b"unknown", codec_id=0x8A)

    # Adding a video+audio TS consumer shares the same producer session.
    ts_reader, ts_writer = await _open_stream(ts_url)
    ts_headers = await ts_reader.readuntil(b"\r\n\r\n")
    assert b"Content-Type: video/mp2t" in ts_headers
    assert starts == 1
    assert server.client_count == 2
    assert server.audio_client_count == 1

    await server.async_publish(SPS + PPS + IDR)
    bootstrap = await asyncio.wait_for(ts_reader.readexactly(3 * 188), 1)
    assert [_packet_pid(bootstrap[i : i + 188]) for i in range(0, len(bootstrap), 188)] == [
        0,
        0x1000,
        0x100,
    ]

    # Audio goes to both consumers: raw ADTS for audio-only and TS for video.
    frame = _adts_header(4) + b"more"
    assert await server.async_publish_audio(frame, codec_id=0x88)
    ts_audio = await asyncio.wait_for(ts_reader.readexactly(188), 1)
    assert _packet_pid(ts_audio) == 0x101
    assert frame in ts_audio
    assert await asyncio.wait_for(audio_reader.readexactly(len(frame)), 1) == frame

    audio_writer.close()
    ts_writer.close()
    await audio_writer.wait_closed()
    await ts_writer.wait_closed()
    async with asyncio.timeout(1):
        await stops.wait()
    assert server.client_count == 0
    assert server.audio_client_count == 0
    await server.async_stop()
    assert server.url is None
    assert server.audio_url is None


async def test_audio_view_registration_and_media_source():
    registered: list[OwletAudioStreamView] = []
    hass = SimpleNamespace(
        http=SimpleNamespace(register_view=registered.append),
        data={},
    )
    async_register_audio_view(hass)
    async_register_audio_view(hass)
    assert len(registered) == 1
    view = registered[0]
    assert view.requires_auth is True
    assert "entry_id" in view.url and "profile_id" in view.url

    # A no-http hass (tests) is simply skipped.
    async_register_audio_view(SimpleNamespace(data={}))

    cloud_data = SimpleNamespace(
        profile_data={
            "profile-1": SimpleNamespace(has_camera=True, name="Emma"),
            "profile-2": SimpleNamespace(has_camera=False, name="No Cam"),
        }
    )
    runtime = SimpleNamespace(
        cloud=SimpleNamespace(data=cloud_data),
        native_managers={
            "profile-1": SimpleNamespace(audio_enabled=True),
            "profile-2": SimpleNamespace(audio_enabled=True),
        },
    )
    entry = SimpleNamespace(entry_id="entry-1", runtime_data=runtime)
    fake_hass = SimpleNamespace(
        config_entries=SimpleNamespace(async_entries=lambda domain: [entry])
    )
    source = OwletConnectMediaSource(fake_hass)
    browsed = await source.async_browse_media(
        MediaSourceItem(fake_hass, DOMAIN, "", None)
    )
    assert browsed.title == "Owlet Connect"
    assert len(browsed.children) == 1
    child = browsed.children[0]
    assert child.identifier == "entry-1/profile-1"
    assert child.can_play is True

    resolved = await source.async_resolve_media(
        MediaSourceItem(fake_hass, DOMAIN, "entry-1/profile-1", None)
    )
    assert isinstance(resolved, PlayMedia)
    assert resolved.url == "/api/owlet_connect/audio/entry-1/profile-1"
    assert resolved.mime_type == "audio/aac"

    # Disabling audio removes the item from the media source.
    runtime.native_managers["profile-1"].audio_enabled = False
    empty = await source.async_browse_media(
        MediaSourceItem(fake_hass, DOMAIN, "", None)
    )
    assert empty.children == []
    try:
        await source.async_resolve_media(
            MediaSourceItem(fake_hass, DOMAIN, "entry-1/profile-1", None)
        )
    except Exception as err:  # noqa: BLE001
        assert "Could not resolve" in str(err)
    else:
        raise AssertionError("disabled audio should not resolve")


async def test_audio_http_view_proxies_loopback_stream(
    hass, aioclient_mock, hass_client, monkeypatch
):
    """The signed audio URL streams raw ADTS AAC through Home Assistant."""
    import aiohttp

    from custom_components.owlet_connect import audio as audio_module
    from custom_components.owlet_connect.audio import async_signed_audio_url
    from custom_components.owlet_connect.const import CONF_ENABLE_AYLA

    from .helpers import register_cloud
    from .integration_common import _make_entry

    async def _noop_cb() -> None:
        return None

    loopback = H264LoopbackServer(
        on_first_client=_noop_cb,
        on_last_client=_noop_cb,
        audio_enabled=True,
    )
    await loopback.async_start()
    assert loopback.audio_url is not None

    class _Manager:
        audio_enabled = True
        stream_available = True

        async def async_get_audio_stream_source(self) -> str:
            return loopback.audio_url

    register_cloud(aioclient_mock)
    entry = _make_entry(data={CONF_ENABLE_AYLA: False})
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    entry.runtime_data.native_managers["profile-1"] = _Manager()

    signed = async_signed_audio_url(hass, entry.entry_id, "profile-1")
    assert signed is not None
    parsed = urlsplit(signed)
    path = parsed.path + (f"?{parsed.query}" if parsed.query else "")

    client = await hass_client()
    # aioclient_mock intercepts the shared HA session; use a real session for
    # the loopback proxy request in this test.
    async with aiohttp.ClientSession() as loopback_session:
        monkeypatch.setattr(
            audio_module, "async_get_clientsession", lambda _hass: loopback_session
        )
        response = await client.get(path)
        assert response.status == 200
        assert response.headers["Content-Type"] == "audio/aac"
        assert loopback.client_count == 1
        assert loopback.audio_client_count == 1

        frame = _adts_header(4) + b"live"
        assert await loopback.async_publish_audio(frame, codec_id=0x88)
        data = await asyncio.wait_for(response.content.readexactly(len(frame)), 2)
        assert data == frame
        response.close()
    await loopback.async_stop()

    # Missing/invalid profile is a 404, not a stream.
    bad = await client.get(
        f"/api/owlet_connect/audio/{entry.entry_id}/missing"
    )
    assert bad.status == 404
