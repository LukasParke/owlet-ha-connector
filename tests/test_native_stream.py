"""Vendored native stream tests (adapted from ha-owlet-cam v0.9.4 MIT)."""

from __future__ import annotations

import asyncio
import time
from urllib.parse import urlsplit

import pytest

from custom_components.owlet_connect.native import stream as stream_module
from custom_components.owlet_connect.native.stream import (
    H264LoopbackServer,
    _adts_header,
    _annex_b_nal_types,
    _is_loas,
    _loas_header,
    _MpegTsMuxer,
    _pat_section,
    _pmt_section,
)

SPS = b"\x00\x00\x00\x01\x67sps"
PPS = b"\x00\x00\x01\x68pps"
IDR = b"\x00\x00\x00\x01\x65idr"
PFRAME = b"\x00\x00\x01\x41pframe"


def test_detects_annex_b_nal_types() -> None:
    assert _annex_b_nal_types(SPS + PPS + IDR) == {5, 7, 8}
    assert _annex_b_nal_types(b"not-h264") == set()


def test_mpeg_ts_muxer_emits_tables_timestamped_video_and_fixed_packets() -> None:
    muxer = _MpegTsMuxer()
    payload = muxer.mux_access_unit(SPS + PPS + IDR, random_access=True)

    assert len(payload) == 3 * 188
    packets = [payload[index : index + 188] for index in range(0, len(payload), 188)]
    assert all(packet[0] == 0x47 for packet in packets)
    assert [_packet_pid(packet) for packet in packets] == [0, 0x1000, 0x100]
    assert b"\x00\x00\x01\xe0" in packets[2]
    assert _pat_section()[-4:] == bytes.fromhex("2ab104b2")
    assert _pmt_section()[-4:] == bytes.fromhex("15bd4d56")


def test_mpeg_ts_muxer_adds_raw_aac_as_adts_on_an_independent_pid() -> None:
    muxer = _MpegTsMuxer(audio_enabled=True)
    video = muxer.mux_access_unit(SPS + PPS + IDR, random_access=True)
    audio = muxer.mux_audio_access_unit(_adts_header(4) + b"aac!")

    video_packets = [video[index : index + 188] for index in range(0, len(video), 188)]
    audio_packets = [audio[index : index + 188] for index in range(0, len(audio), 188)]
    assert [_packet_pid(packet) for packet in video_packets] == [0, 0x1000, 0x100]
    assert all(_packet_pid(packet) == 0x101 for packet in audio_packets)
    assert b"\x00\x00\x01\xc0" in audio_packets[0]
    assert b"\xff\xf1" in audio_packets[0]
    assert bytes.fromhex("0fe101f000") in _pmt_section(audio_enabled=True)


def test_mpeg_ts_muxer_updates_the_pmt_for_latm_audio() -> None:
    muxer = _MpegTsMuxer(audio_enabled=True)
    video = muxer.mux_access_unit(SPS + PPS + IDR, random_access=True)
    loas = b"\x56\xe0\x04latm"
    audio = muxer.mux_audio_access_unit(loas, stream_type=0x11)

    packets = [audio[index : index + 188] for index in range(0, len(audio), 188)]
    assert [_packet_pid(packet) for packet in packets[:2]] == [0, 0x1000]
    assert all(_packet_pid(packet) == 0x101 for packet in packets[2:])
    assert bytes.fromhex("11e101f000") in packets[1]
    assert loas in b"".join(packets[2:])
    assert bytes.fromhex("0fe101f000") in video
    with pytest.raises(ValueError, match="audio stream type"):
        muxer.mux_audio_access_unit(loas, stream_type=0x12)


def test_adts_header_describes_aac_lc_8khz_mono() -> None:
    header = _adts_header(100)

    assert header[:2] == b"\xff\xf1"
    assert (header[2] >> 6) & 0x03 == 1
    assert (header[2] >> 2) & 0x0F == 11
    assert ((header[2] & 1) << 2) | (header[3] >> 6) == 1
    assert ((header[3] & 0x03) << 11) | (header[4] << 3) | (header[5] >> 5) == 107
    with pytest.raises(ValueError, match="AAC access unit size"):
        _adts_header(0)


def test_detects_loas_latm_syncword() -> None:
    assert _is_loas(b"\x56\xe0\x01x")
    assert not _is_loas(b"\x56\xc0\x01x")
    assert not _is_loas(b"\x56\xe0")

    header = _loas_header(0x123)
    assert header == b"\x56\xe1\x23"
    assert _is_loas(header + b"x" * 0x123)
    with pytest.raises(ValueError, match="AudioMuxElement size"):
        _loas_header(0)


async def test_loopback_server_discards_old_gop_before_a_new_producer(
    socket_enabled: None,
) -> None:
    server = H264LoopbackServer(
        on_first_client=_noop,
        on_last_client=_noop,
    )
    url = await server.async_start()
    await server.async_publish(SPS + PPS + IDR)
    assert server.healthy

    server.reset_media()

    assert not server.healthy
    reader, writer = await _open_stream(url)
    assert b"200 OK" in await reader.readuntil(b"\r\n\r\n")
    with pytest.raises(TimeoutError):
        async with asyncio.timeout(0.01):
            await reader.readexactly(188)

    await server.async_publish(SPS + PPS + IDR)
    _assert_transport_stream(await reader.readexactly(3 * 188))
    writer.close()
    await writer.wait_closed()
    await server.async_stop()


async def test_loopback_server_fans_out_one_gated_producer(
    socket_enabled: None,
) -> None:
    starts = 0
    stopped = asyncio.Event()

    async def on_first_client() -> None:
        nonlocal starts
        starts += 1

    async def on_last_client() -> None:
        stopped.set()

    server = H264LoopbackServer(
        on_first_client=on_first_client,
        on_last_client=on_last_client,
        audio_enabled=True,
    )
    url = await server.async_start()
    parsed = urlsplit(url)
    assert parsed.hostname == "127.0.0.1"
    assert parsed.path.endswith(".ts")
    assert server.url == url

    first_reader, first_writer = await _open_stream(url)
    response = await first_reader.readuntil(b"\r\n\r\n")
    assert b"200 OK" in response
    assert b"Content-Type: video/mp2t" in response
    await server.async_publish(PFRAME)
    await asyncio.sleep(0)
    assert not server.healthy

    bootstrap = SPS + PPS + IDR
    await server.async_publish(bootstrap)
    assert server.healthy
    first_bootstrap = await first_reader.readexactly(3 * 188)
    _assert_transport_stream(first_bootstrap)

    second_reader, second_writer = await _open_stream(url)
    assert b"200 OK" in await second_reader.readuntil(b"\r\n\r\n")
    second_bootstrap = await second_reader.readexactly(3 * 188)
    _assert_transport_stream(second_bootstrap)
    assert starts == 1
    assert server.client_count == 2

    await server.async_publish(PFRAME)
    _assert_transport_stream(await first_reader.readexactly(188))
    _assert_transport_stream(await second_reader.readexactly(188))

    assert await server.async_publish_audio(b"raw-aac", codec_id=0x86)
    first_audio = await first_reader.readexactly(188)
    second_audio = await second_reader.readexactly(188)
    assert _packet_pid(first_audio) == 0x101
    assert _packet_pid(second_audio) == 0x101
    assert b"\xff\xf1" in first_audio

    adts = _adts_header(4) + b"aac!"
    assert await server.async_publish_audio(adts, codec_id=0x87)
    assert _packet_pid(await first_reader.readexactly(188)) == 0x101
    assert _packet_pid(await second_reader.readexactly(188)) == 0x101
    assert await server.async_publish_audio(adts, codec_id=0x88)
    for native_adts in (
        await first_reader.readexactly(188),
        await second_reader.readexactly(188),
    ):
        assert _packet_pid(native_adts) == 0x101
        assert native_adts.count(adts) == 1
    assert await server.async_publish_audio(b"kalay-aac", codec_id=0x88)
    first_kalay_audio = await first_reader.readexactly(188)
    second_kalay_audio = await second_reader.readexactly(188)
    for kalay_audio in (first_kalay_audio, second_kalay_audio):
        assert _packet_pid(kalay_audio) == 0x101
        assert _adts_header(len(b"kalay-aac")) + b"kalay-aac" in kalay_audio

    loas = _loas_header(len(b"latm")) + b"latm"
    assert await server.async_publish_audio(loas, codec_id=0x88)
    first_latm = await first_reader.readexactly(3 * 188)
    second_latm = await second_reader.readexactly(3 * 188)
    for latm in (first_latm, second_latm):
        packets = [latm[index : index + 188] for index in range(0, len(latm), 188)]
        assert [_packet_pid(packet) for packet in packets] == [0, 0x1000, 0x101]
        assert loas in packets[2]
    assert not await server.async_publish_audio(b"unsupported", codec_id=0x8A)

    first_writer.close()
    second_writer.close()
    await first_writer.wait_closed()
    await second_writer.wait_closed()
    async with asyncio.timeout(1):
        await stopped.wait()
    assert server.client_count == 0

    await server.async_stop()
    assert server.url is None
    assert not server.healthy


async def test_loopback_server_rejects_unknown_path_without_starting_producer(
    socket_enabled: None,
) -> None:
    starts = 0

    async def on_first_client() -> None:
        nonlocal starts
        starts += 1

    server = H264LoopbackServer(
        on_first_client=on_first_client,
        on_last_client=_noop,
    )
    url = await server.async_start()
    parsed = urlsplit(url)
    reader, writer = await asyncio.open_connection("127.0.0.1", parsed.port)
    writer.write(b"GET /wrong.ts HTTP/1.1\r\nHost: localhost\r\n\r\n")
    await writer.drain()
    assert b"404 Not Found" in await reader.read()
    assert starts == 0
    writer.close()
    await writer.wait_closed()
    await server.async_stop()


async def test_loopback_server_shutdown_does_not_wait_for_retained_consumer(
    socket_enabled: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    server = H264LoopbackServer(
        on_first_client=_noop,
        on_last_client=_noop,
    )
    url = await server.async_start()
    reader, writer = await _open_stream(url)
    assert b"200 OK" in await reader.readuntil(b"\r\n\r\n")
    assert server.client_count == 1

    original_wait_closed = asyncio.StreamWriter.wait_closed
    never_closed = asyncio.Event()

    async def retained_wait_closed(_writer: asyncio.StreamWriter) -> None:
        await never_closed.wait()

    monkeypatch.setattr(asyncio.StreamWriter, "wait_closed", retained_wait_closed)
    monkeypatch.setattr(stream_module, "_CLIENT_CLOSE_TIMEOUT", 0.01)
    monkeypatch.setattr(stream_module, "_CLIENT_TASK_STOP_TIMEOUT", 0.05)

    started = time.monotonic()
    await server.async_stop()

    assert time.monotonic() - started < 0.5
    assert server.url is None
    assert server.client_count == 0
    assert not server._client_tasks
    monkeypatch.setattr(asyncio.StreamWriter, "wait_closed", original_wait_closed)
    writer.close()
    await original_wait_closed(writer)


async def _open_stream(
    url: str,
) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
    parsed = urlsplit(url)
    reader, writer = await asyncio.open_connection("127.0.0.1", parsed.port)
    writer.write(f"GET {parsed.path} HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n".encode())
    await writer.drain()
    return reader, writer


async def _noop() -> None:
    return None


def _assert_transport_stream(payload: bytes) -> None:
    assert payload
    assert len(payload) % 188 == 0
    assert all(payload[index] == 0x47 for index in range(0, len(payload), 188))


def _packet_pid(packet: bytes) -> int:
    return ((packet[1] & 0x1F) << 8) | packet[2]



def _pes_pts_values(payload: bytes, *, pid: int) -> list[int]:
    """Return PTS values from first TS packets of PES starts for one PID."""
    values: list[int] = []
    for offset in range(0, len(payload) - 187, 188):
        packet = payload[offset : offset + 188]
        if packet[0] != 0x47 or _packet_pid(packet) != pid:
            continue
        adaptation_control = (packet[3] >> 4) & 0x03
        cursor = 4
        if adaptation_control & 0x02:
            cursor += 1 + packet[4]
        if adaptation_control == 0x02 or cursor >= 188:
            continue
        pes = packet[cursor:]
        if not pes.startswith(b"\x00\x00\x01"):
            continue
        if (pes[7] & 0x80) == 0:
            continue
        pts_bytes = pes[9:14]
        pts = (
            ((pts_bytes[0] >> 1) & 0x07) << 30
            | pts_bytes[1] << 22
            | ((pts_bytes[2] >> 1) & 0x7F) << 15
            | pts_bytes[3] << 7
            | (pts_bytes[4] >> 1)
        )
        values.append(pts)
    return values


def test_muxer_reclocks_bursty_video_timestamps_without_visual_jumps() -> None:
    """Bursty helper/relay delivery must not turn into 2 ms / 200 ms PTS jumps."""
    clock = {"now": 0.0}
    muxer = _MpegTsMuxer(clock=lambda: clock["now"])
    output = bytearray()
    # 45 frames: bursts of three every 200 ms (15 fps average, highly jittery).
    for index in range(45):
        burst, offset = divmod(index, 3)
        clock["now"] = burst * 0.2 + offset * 0.002
        random_access = index == 0 or index % 15 == 0
        output += muxer.mux_access_unit(
            SPS + PPS + IDR if random_access else PFRAME,
            random_access=random_access,
        )
    pts = _pes_pts_values(bytes(output), pid=0x100)
    assert len(pts) == 45
    diffs = [pts[index + 1] - pts[index] for index in range(len(pts) - 1)]
    # Smooth ~15 fps spacing despite 2 ms bursts separated by ~196 ms gaps.
    assert min(diffs) > 4500  # > 50 ms
    assert max(diffs) < 8000  # < 89 ms
    # No accumulating clock drift over this short window.
    expected = int(clock["now"] * 90_000)
    assert abs((pts[-1] - pts[0]) - expected) < 90_000 * 0.2


def test_muxer_audio_pts_follows_adts_sample_clock_and_splits_frames() -> None:
    clock = {"now": 0.0}
    muxer = _MpegTsMuxer(audio_enabled=True, clock=lambda: clock["now"])
    output = bytearray(muxer.mux_access_unit(SPS + PPS + IDR, random_access=True))
    first = _adts_header(4) + b"aac!"
    second = _adts_header(5) + b"aac2!"

    clock["now"] = 0.05
    paired = muxer.mux_audio_access_unit(first + second)
    assert paired.count(b"\x00\x00\x01\xc0") == 2
    output += paired
    clock["now"] = 0.306
    single = muxer.mux_audio_access_unit(first)
    assert single.count(b"\x00\x00\x01\xc0") == 1
    output += single
    clock["now"] = 0.434
    output += muxer.mux_audio_access_unit(first)

    pts = _pes_pts_values(bytes(output), pid=0x101)
    assert len(pts) == 4
    diffs = [pts[index + 1] - pts[index] for index in range(3)]
    # 1024 samples at 8 kHz = 128 ms = 11,520 ticks per ADTS frame.
    assert diffs == [11_520, 11_520, 11_520]


def test_muxer_audio_pts_smooths_jittery_packet_arrival() -> None:
    clock = {"now": 0.0}
    muxer = _MpegTsMuxer(audio_enabled=True, clock=lambda: clock["now"])
    output = bytearray(muxer.mux_access_unit(SPS + PPS + IDR, random_access=True))
    frame = _adts_header(4) + b"aac!"
    arrivals = [0.03, 0.09, 0.29, 0.36, 0.50, 0.66]
    for arrival in arrivals:
        clock["now"] = arrival
        output += muxer.mux_audio_access_unit(frame)
    pts = _pes_pts_values(bytes(output), pid=0x101)
    assert len(pts) == len(arrivals)
    diffs = [pts[index + 1] - pts[index] for index in range(len(pts) - 1)]
    # Output stays monotonic and close to the 128 ms sample duration even when
    # packet arrival varies by 60-200 ms.
    assert all(9000 < diff < 14000 for diff in diffs)
    assert all(diff > 0 for diff in diffs)


def test_muxer_emits_frequent_pcr_and_marks_random_access_frames() -> None:
    clock = {"now": 0.0}
    muxer = _MpegTsMuxer(clock=lambda: clock["now"])
    packets: list[bytes] = []
    for index in range(12):
        clock["now"] = index / 15
        random_access = index % 6 == 0
        payload = muxer.mux_access_unit(
            SPS + PPS + IDR if random_access else PFRAME,
            random_access=random_access,
        )
        packets.extend(
            payload[offset : offset + 188] for offset in range(0, len(payload), 188)
        )
    video_packets = [packet for packet in packets if _packet_pid(packet) == 0x100]
    pcr_packets = 0
    random_access_packets = 0
    for packet in video_packets:
        if packet[3] & 0x20:  # adaptation field present
            adaptation_length = packet[4]
            if adaptation_length >= 1:
                flags = packet[5]
                if flags & 0x10:
                    pcr_packets += 1
                if flags & 0x40:
                    random_access_packets += 1
    # PCR at least every 50 ms of video time (every frame at 15 fps).
    assert pcr_packets >= 10
    # Random-access indicator only on the IDR frames (0 and 6), not P-frames.
    assert random_access_packets == 2


def test_adts_helpers_reject_malformed_and_parse_16khz_duration() -> None:
    assert stream_module._adts_frames(b"not-adts") is None
    assert stream_module._adts_frames(_adts_header(4) + b"aac!") is not None
    # Reject truncated or multi-frame buffers with a bad trailing frame.
    assert stream_module._adts_frames(_adts_header(4) + b"aac!" + b"junk") is None
    # 16 kHz ADTS frame (frequency index 8): 1024 samples = 64 ms = 5760 ticks.
    header = bytearray(_adts_header(4))
    header[2] = (header[2] & 0xC3) | (8 << 2)
    frame = bytes(header) + b"aac!"
    assert stream_module._adts_frame_duration_ticks(frame) == 5_760


def test_muxer_caps_long_producer_stalls_below_ha_timestamp_limit() -> None:
    """Helper/relay outages must not create >30 s DTS jumps for HA stream workers."""
    clock = {"now": 0.0}
    muxer = _MpegTsMuxer(audio_enabled=True, clock=lambda: clock["now"])
    output = bytearray()
    frame = _adts_header(4) + b"aac!"

    events: list[tuple[float, str, int]] = []
    for index in range(20):
        events.append((index / 15, "video", index))
    for index in range(10):
        events.append((index * 0.128, "audio", index))
    # Simulate a 45 s camera/helper outage followed by a reconnect.
    base = 45.0
    for offset in range(10):
        events.append((base + offset / 15, "video", 20 + offset))
    for offset in range(10):
        events.append((base + 0.01 + offset * 0.128, "audio", 10 + offset))
    events.sort(key=lambda item: (item[0], item[1]))

    for now, kind, index in events:
        clock["now"] = now
        if kind == "video":
            random_access = index in (0, 20)
            output.extend(
                muxer.mux_access_unit(
                    SPS + PPS + IDR if random_access else PFRAME,
                    random_access=random_access,
                )
            )
        else:
            output.extend(muxer.mux_audio_access_unit(frame))

    video_pts = _pes_pts_values(bytes(output), pid=0x100)
    audio_pts = _pes_pts_values(bytes(output), pid=0x101)
    assert len(video_pts) == 30
    assert len(audio_pts) == 20
    assert all(
        video_pts[index + 1] > video_pts[index]
        for index in range(len(video_pts) - 1)
    )
    assert all(
        audio_pts[index + 1] > audio_pts[index]
        for index in range(len(audio_pts) - 1)
    )
    video_gaps = [
        video_pts[index + 1] - video_pts[index]
        for index in range(len(video_pts) - 1)
    ]
    audio_gaps = [
        audio_pts[index + 1] - audio_pts[index]
        for index in range(len(audio_pts) - 1)
    ]
    # The outage becomes a <= ~2 s timeline gap, far below HA's 30 s limit,
    # and both tracks advance by the same capped gap to preserve sync.
    outage_video_gap = video_gaps[19]
    outage_audio_gap = audio_gaps[9]
    assert 1.5 * 90_000 < outage_video_gap < 2.3 * 90_000
    assert 1.5 * 90_000 < outage_audio_gap < 2.3 * 90_000
    assert abs(outage_video_gap - outage_audio_gap) < 0.3 * 90_000
    assert max(video_gaps) < 30 * 90_000
    assert max(audio_gaps) < 30 * 90_000


async def test_loopback_server_tracks_latest_keyframe_for_fast_stills(
    socket_enabled: None,
) -> None:
    server = H264LoopbackServer(
        on_first_client=_noop,
        on_last_client=_noop,
        audio_enabled=True,
    )
    assert server.latest_keyframe is None
    await server.async_publish(PFRAME)
    assert server.latest_keyframe is None

    await server.async_publish(SPS + PPS + IDR)
    assert server.latest_keyframe == SPS + PPS + IDR
    await server.async_publish(PFRAME)
    assert server.latest_keyframe == SPS + PPS + IDR

    server.reset_media()
    assert server.latest_keyframe is None
    await server.async_publish(SPS + PPS + IDR)
    assert server.latest_keyframe == SPS + PPS + IDR
    await server.async_stop()


def test_annex_b_nal_types_uses_start_codes_and_ignores_non_h264() -> None:
    # 3-byte and 4-byte start codes, plus a slice 1 (non-IDR) and slice 5.
    data = b"junk\x00\x00\x01\x67sps\x00\x00\x00\x01\x68pps\x00\x00\x01\x65idr"
    assert _annex_b_nal_types(data) == {5, 7, 8}
    assert _annex_b_nal_types(b"junk\x00\x00\x01\x41p") == {1}
    assert _annex_b_nal_types(b"\x00\x00\x01") == set()
    assert _annex_b_nal_types(b"not-h264-at-all") == set()
    # Large frame with trailing NAL: must still find the final NAL quickly.
    large = b"\x00\x00\x00\x01\x65" + b"\x11" * 200_000 + b"\x00\x00\x01\x41x"
    assert _annex_b_nal_types(large) == {1, 5}
