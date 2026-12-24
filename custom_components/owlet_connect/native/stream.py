"""Loopback-only MPEG-TS fan-out for Home Assistant stream consumers."""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable
from contextlib import suppress
from typing import Final

_MAX_REQUEST_HEADERS: Final = 8192
_MAX_GOP_BYTES: Final = 16 * 1024 * 1024
_SUBSCRIBER_QUEUE_DEPTH: Final = 256
_CLIENT_WRITE_TIMEOUT: Final = 10.0
_CLIENT_CLOSE_TIMEOUT: Final = 1.0
_CLIENT_TASK_STOP_TIMEOUT: Final = 3.0
_TS_PACKET_SIZE: Final = 188
_PAT_PID: Final = 0x0000
_VIDEO_PID: Final = 0x0100
_AUDIO_PID: Final = 0x0101
_PMT_PID: Final = 0x1000
_PTS_CLOCK: Final = 90_000
_AAC_SAMPLE_RATE: Final = 8_000
_AAC_CHANNELS: Final = 1
_AAC_SAMPLES_PER_FRAME: Final = 1_024
_ADTS_SAMPLE_RATES: Final = (
    96_000,
    88_200,
    64_000,
    48_000,
    44_100,
    32_000,
    24_000,
    22_050,
    16_000,
    12_000,
    11_025,
    8_000,
    7_350,
)
_DEFAULT_VIDEO_FRAME_TICKS: Final = _PTS_CLOCK // 15  # Owlet Cam 15 fps
_MIN_VIDEO_FRAME_TICKS: Final = _PTS_CLOCK // 60
_MAX_VIDEO_FRAME_TICKS: Final = _PTS_CLOCK // 2
_VIDEO_STEP_INTEGRAL_GAIN: Final = 0.005
_PTS_CORRECTION_GAIN: Final = 0.08
_MAX_PTS_CORRECTION_TICKS: Final = 450  # 5 ms per frame/packet
_PTS_RESYNC_TICKS: Final = _PTS_CLOCK  # resync after a >1 s hiccup
_MAX_TIMELINE_GAP_SECONDS: Final = 2.0  # cap outages below HA's 30 s DTS limit
_PCR_INTERVAL_TICKS: Final = _PTS_CLOCK // 20  # MPEG-TS PCR every <=50 ms
_CODEC_AAC_RAW: Final = 0x86
_CODEC_AAC_ADTS: Final = 0x87
_CODEC_AAC_LATM: Final = 0x88
_TS_STREAM_AAC_ADTS: Final = 0x0F
_TS_STREAM_AAC_LATM: Final = 0x11
_STREAM_PATH: Final = "/owlet-cam.ts"
_AUDIO_STREAM_PATH: Final = "/owlet-cam.aac"

type AsyncCallback = Callable[[], Awaitable[None]]


class H264LoopbackServer:
    """Packetize one H.264 producer as MPEG-TS for local HTTP consumers."""

    def __init__(
        self,
        *,
        on_first_client: AsyncCallback,
        on_last_client: AsyncCallback,
        audio_enabled: bool = False,
    ) -> None:
        self._on_first_client = on_first_client
        self._on_last_client = on_last_client
        self._server: asyncio.Server | None = None
        self._subscribers: dict[asyncio.Queue[bytes | None], bool] = {}
        # Audio-only consumers (/owlet-cam.aac) receive raw self-describing AAC
        # (ADTS or LOAS) frames without an MPEG-TS container or video track.
        self._audio_subscribers: set[asyncio.Queue[bytes | None]] = set()
        self._client_tasks: set[asyncio.Task[None]] = set()
        self._parameter_sets: dict[int, bytes] = {}
        self._gop: list[bytes] = []
        self._gop_bytes = 0
        self._latest_keyframe: bytes | None = None
        self._healthy = False
        self._stopping = False
        self._audio_enabled = audio_enabled
        self._overflow_disconnects = 0
        self._muxer = _MpegTsMuxer(audio_enabled=audio_enabled)

    @property
    def healthy(self) -> bool:
        """Return whether SPS, PPS, and an IDR have been packetized."""
        return self._healthy

    @property
    def client_count(self) -> int:
        """Return the number of active local media consumers."""
        return len(self._subscribers) + len(self._audio_subscribers)

    @property
    def audio_client_count(self) -> int:
        """Return the number of active audio-only consumers."""
        return len(self._audio_subscribers)

    @property
    def overflow_disconnects(self) -> int:
        """Return how many local consumers were dropped for queue overflow."""
        return self._overflow_disconnects

    @property
    def latest_keyframe(self) -> bytes | None:
        """Return the latest Annex-B SPS/PPS/IDR for fast in-process stills."""
        return self._latest_keyframe

    @property
    def url(self) -> str | None:
        """Return the private loopback video source without performing I/O."""
        port = self._port
        if port is None:
            return None
        return f"http://127.0.0.1:{port}{_STREAM_PATH}"

    @property
    def audio_url(self) -> str | None:
        """Return the private audio-only loopback source without I/O."""
        port = self._port
        if port is None:
            return None
        return f"http://127.0.0.1:{port}{_AUDIO_STREAM_PATH}"

    @property
    def _port(self) -> int | None:
        server = self._server
        if server is None or not server.sockets:
            return None
        return int(server.sockets[0].getsockname()[1])

    async def async_start(self) -> str:
        """Bind an ephemeral IPv4 loopback port and return its source URL."""
        if self._server is None:
            self._stopping = False
            self._server = await asyncio.start_server(
                self._async_handle_client,
                host="127.0.0.1",
                port=0,
                limit=_MAX_REQUEST_HEADERS,
            )
        url = self.url
        if url is None:
            raise RuntimeError("Loopback media server did not bind")
        return url

    async def async_publish(self, frame: bytes) -> None:
        """Packetize one Annex-B access unit and publish it to consumers."""
        nal_types = _annex_b_nal_types(frame)
        if not nal_types:
            return
        if 7 in nal_types:
            self._parameter_sets[7] = frame
        if 8 in nal_types:
            self._parameter_sets[8] = frame

        is_idr = 5 in nal_types
        if is_idr:
            bootstrap = _unique_parameter_sets(self._parameter_sets, nal_types)
            keyframe = b"".join((*bootstrap, frame))
            payload = self._muxer.mux_access_unit(
                keyframe,
                random_access=True,
            )
            self._latest_keyframe = keyframe
            self._gop = [payload]
            self._gop_bytes = len(payload)
            self._healthy = 7 in self._parameter_sets and 8 in self._parameter_sets
        elif self._gop:
            payload = self._muxer.mux_access_unit(frame, random_access=False)
            if self._gop_bytes + len(payload) <= _MAX_GOP_BYTES:
                self._gop.append(payload)
                self._gop_bytes += len(payload)
            else:
                self._gop.clear()
                self._gop_bytes = 0
                return
        else:
            return

        for queue, ready in tuple(self._subscribers.items()):
            if not ready and (not is_idr or not self._healthy):
                continue
            queued_payload = payload
            if not ready:
                queued_payload = b"".join(self._gop)
                self._subscribers[queue] = True
            try:
                queue.put_nowait(queued_payload)
            except asyncio.QueueFull:
                self._disconnect_slow_subscriber(queue)

    async def async_publish_audio(self, frame: bytes, *, codec_id: int) -> bool:
        """Publish one supported AAC access unit without affecting video health."""
        if not self._audio_enabled or not frame:
            return False
        if _is_adts(frame):
            # Native ADTS AAC-LC frames are already self-describing (this is
            # what Owlet Cam 1 sends even when it labels the codec 0x88).
            access_unit = frame
            stream_type = _TS_STREAM_AAC_ADTS
        elif _is_loas(frame):
            access_unit = frame
            stream_type = _TS_STREAM_AAC_LATM
        elif codec_id in (_CODEC_AAC_RAW, _CODEC_AAC_ADTS, _CODEC_AAC_LATM):
            # Bare AAC access units: add the ADTS header the Owlet apps use
            # (AAC-LC, 8 kHz, mono). Honouring self-describing framing first
            # keeps other camera models working regardless of their codec id.
            access_unit = _adts_header(len(frame)) + frame
            stream_type = _TS_STREAM_AAC_ADTS
        else:
            return False

        # Audio-only consumers get self-describing AAC frames immediately,
        # even before the first video keyframe makes the TS muxer healthy.
        for queue in tuple(self._audio_subscribers):
            try:
                queue.put_nowait(access_unit)
            except asyncio.QueueFull:
                self._disconnect_slow_subscriber(queue)
        if not self._healthy:
            return True

        payload = self._muxer.mux_audio_access_unit(
            access_unit, stream_type=stream_type
        )
        for queue, ready in tuple(self._subscribers.items()):
            if not ready:
                continue
            try:
                queue.put_nowait(payload)
            except asyncio.QueueFull:
                self._disconnect_slow_subscriber(queue)
        return True

    async def async_stop(self) -> None:
        """Close the listener and every active response."""
        self._stopping = True
        server = self._server
        self._server = None
        if server is not None:
            server.close()
        for queue in tuple(self._subscribers):
            self._disconnect_slow_subscriber(queue)
        for queue in tuple(self._audio_subscribers):
            self._disconnect_slow_subscriber(queue)
        self._subscribers.clear()
        self._audio_subscribers.clear()
        if self._client_tasks:
            tasks = tuple(self._client_tasks)
            _done, pending = await asyncio.wait(
                tasks, timeout=_CLIENT_TASK_STOP_TIMEOUT
            )
            for task in pending:
                task.cancel()
            if pending:
                await asyncio.gather(*pending, return_exceptions=True)
        if server is not None:
            # Python 3.14 waits for accepted connections as well as the
            # listening socket. Close our tracked responses first so a
            # retained go2rtc consumer cannot deadlock config-entry unload.
            await server.wait_closed()
        self.reset_media()

    def reset_media(self) -> None:
        """Discard cached media and reset timestamps before a new producer."""
        self._parameter_sets.clear()
        self._gop.clear()
        self._gop_bytes = 0
        self._latest_keyframe = None
        self._healthy = False
        self._muxer.reset()

    async def _async_handle_client(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        queue: asyncio.Queue[bytes | None] | None = None
        disconnect_task: asyncio.Task[bytes] | None = None
        frame_task: asyncio.Task[bytes | None] | None = None
        current_task = asyncio.current_task()
        if current_task is not None:
            self._client_tasks.add(current_task)
        try:
            try:
                async with asyncio.timeout(5):
                    request = await reader.readuntil(b"\r\n\r\n")
            except (
                TimeoutError,
                asyncio.IncompleteReadError,
                asyncio.LimitOverrunError,
            ):
                await _async_write_response(writer, b"400 Bad Request")
                return
            request_line = request.split(b"\r\n", 1)[0]
            is_audio_only = request_line.startswith(
                f"GET {_AUDIO_STREAM_PATH} HTTP/1.".encode()
            )
            expected = f"GET {_STREAM_PATH} HTTP/1.".encode()
            if not is_audio_only and not request_line.startswith(expected):
                await _async_write_response(writer, b"404 Not Found")
                return

            first_client = self.client_count == 0
            if first_client:
                try:
                    await self._on_first_client()
                except Exception:
                    await _async_write_response(writer, b"503 Service Unavailable")
                    return
            queue = asyncio.Queue(maxsize=_SUBSCRIBER_QUEUE_DEPTH)
            if is_audio_only:
                self._audio_subscribers.add(queue)
                content_type = b"audio/aac"
            else:
                self._subscribers[queue] = bool(self._gop) and self._healthy
                content_type = b"video/mp2t"
            writer.write(
                b"HTTP/1.1 200 OK\r\n"
                b"Content-Type: " + content_type + b"\r\n"
                b"Cache-Control: no-store\r\n"
                b"Connection: close\r\n\r\n"
            )
            if not is_audio_only and self._gop and self._healthy:
                writer.write(b"".join(self._gop))
            await writer.drain()
            disconnect_task = asyncio.create_task(reader.read())
            frame_task = asyncio.create_task(queue.get())
            while True:
                done, _pending = await asyncio.wait(
                    (frame_task, disconnect_task),
                    return_when=asyncio.FIRST_COMPLETED,
                )
                if disconnect_task in done:
                    frame_task.cancel()
                    frame_task = None
                    break
                frame = frame_task.result()
                frame_task = None
                if frame is None:
                    break
                # Coalesce queued payloads into one socket write/drain. This
                # absorbs jittery producer bursts and keeps the event loop
                # overhead low under load.
                chunks = [frame]
                closing = False
                while not queue.empty():
                    extra = queue.get_nowait()
                    if extra is None:
                        closing = True
                        break
                    chunks.append(extra)
                writer.write(chunks[0] if len(chunks) == 1 else b"".join(chunks))
                async with asyncio.timeout(_CLIENT_WRITE_TIMEOUT):
                    await writer.drain()
                if closing:
                    break
                frame_task = asyncio.create_task(queue.get())
        except (ConnectionError, TimeoutError, asyncio.CancelledError):
            pass
        finally:
            tasks = [task for task in (disconnect_task, frame_task) if task is not None]
            for task in tasks:
                if not task.done():
                    task.cancel()
            if tasks:
                await asyncio.gather(*tasks, return_exceptions=True)
            if queue is not None:
                self._subscribers.pop(queue, None)
                self._audio_subscribers.discard(queue)
                if self.client_count == 0 and not self._stopping:
                    await self._on_last_client()
            writer.close()
            try:
                async with asyncio.timeout(_CLIENT_CLOSE_TIMEOUT):
                    await writer.wait_closed()
            except (ConnectionError, TimeoutError):
                # A Home Assistant/go2rtc WebRTC consumer may retain its source
                # TCP connection until the frontend session is closed. Entry
                # unload must not wait indefinitely for that remote lifecycle.
                writer.transport.abort()
            if current_task is not None:
                self._client_tasks.discard(current_task)

    def _disconnect_slow_subscriber(self, queue: asyncio.Queue[bytes | None]) -> None:
        self._overflow_disconnects += 1
        self._subscribers.pop(queue, None)
        self._audio_subscribers.discard(queue)
        while not queue.empty():
            with suppress(asyncio.QueueEmpty):
                queue.get_nowait()
        with suppress(asyncio.QueueFull):
            queue.put_nowait(None)


class _MpegTsMuxer:
    """Minimal H.264 and optional AAC MPEG-TS packetizer with smooth clocks.

    Frames from the camera arrive through a userspace P2P relay and an
    emulated helper process, so wall-clock arrival jitter does not match the
    camera's capture cadence. Video PTS is reclocked from an adaptive frame
    interval with gentle wall-clock tracking (instead of stamping raw arrival
    times), and audio PTS follows the ADTS sample clock (splitting concatenated
    ADTS frames into separate PES packets) while tracking arrival time with
    the same slow correction. This keeps playback smooth without unbounded
    A/V drift. PCR is emitted at least every 100 ms for players that use it.
    """

    def __init__(
        self,
        *,
        audio_enabled: bool = False,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._audio_enabled = audio_enabled
        self._clock = clock
        self._continuity: dict[int, int] = {}
        self._started_at: float | None = None
        self._last_event_at: float | None = None
        self._timeline_offset = 0.0
        self._last_pts = 0
        self._video_started = False
        self._video_step = float(_DEFAULT_VIDEO_FRAME_TICKS)
        self._last_audio_pts: int | None = None
        self._next_audio_pts: int | None = None
        self._last_pcr_pts: int | None = None
        self._audio_stream_type = _TS_STREAM_AAC_ADTS
        self._audio_tables_emitted = False

    def reset(self) -> None:
        """Reset timestamps and continuity counters for a new producer."""
        self._continuity.clear()
        self._started_at = None
        self._last_event_at = None
        self._timeline_offset = 0.0
        self._last_pts = 0
        self._video_started = False
        self._video_step = float(_DEFAULT_VIDEO_FRAME_TICKS)
        self._last_audio_pts = None
        self._next_audio_pts = None
        self._last_pcr_pts = None
        self._audio_stream_type = _TS_STREAM_AAC_ADTS
        self._audio_tables_emitted = False

    def _elapsed_pts(self, now: float) -> int:
        """Return a continuous media clock, capping long producer outages.

        Home Assistant's stream worker rejects timestamp jumps above 30 s. A
        helper/relay reconnect after a longer stall therefore advances the
        media timeline by at most ``_MAX_TIMELINE_GAP_SECONDS`` instead of the
        real outage length, keeping existing viewers connected. Video and
        audio share the same offset so A/V sync is preserved.
        """
        if self._started_at is None:
            self._started_at = now
            self._last_event_at = now
            return 0
        if self._last_event_at is not None:
            gap = now - self._last_event_at
            if gap > _MAX_TIMELINE_GAP_SECONDS:
                self._timeline_offset += gap - _MAX_TIMELINE_GAP_SECONDS
        self._last_event_at = now
        elapsed = now - self._started_at - self._timeline_offset
        return max(0, int(elapsed * _PTS_CLOCK))

    @staticmethod
    def _phase_correction(error: int) -> int:
        """Return a capped phase correction for a timing error in ticks."""
        return int(
            max(
                -_MAX_PTS_CORRECTION_TICKS,
                min(_MAX_PTS_CORRECTION_TICKS, error * _PTS_CORRECTION_GAIN),
            )
        )

    def mux_access_unit(self, access_unit: bytes, *, random_access: bool) -> bytes:
        """Return PAT, PMT, and one timestamped H.264 PES as TS packets."""
        now = self._clock()
        arrival_pts = self._elapsed_pts(now)
        if not self._video_started:
            self._video_started = True
            pts = max(arrival_pts, 1)
        else:
            predicted = self._last_pts + int(round(self._video_step))
            error = arrival_pts - predicted
            if error > _PTS_RESYNC_TICKS:
                # The producer stalled (network handoff/helper restart): keep
                # a real-time gap instead of catching up with a burst.
                pts = max(arrival_pts, self._last_pts + 1)
            else:
                self._video_step = max(
                    float(_MIN_VIDEO_FRAME_TICKS),
                    min(
                        float(_MAX_VIDEO_FRAME_TICKS),
                        self._video_step
                        + error * _VIDEO_STEP_INTEGRAL_GAIN,
                    ),
                )
                pts = max(
                    predicted + self._phase_correction(error),
                    self._last_pts + 1,
                )
        self._last_pts = pts

        tables = b""
        if random_access:
            tables = self._psi_packet(_PAT_PID, _pat_section()) + self._psi_packet(
                _PMT_PID,
                _pmt_section(
                    audio_enabled=self._audio_enabled,
                    audio_stream_type=self._audio_stream_type,
                ),
            )
            self._audio_tables_emitted = self._audio_enabled
        emit_pcr = (
            random_access
            or self._last_pcr_pts is None
            or pts - self._last_pcr_pts >= _PCR_INTERVAL_TICKS
        )
        if emit_pcr:
            self._last_pcr_pts = pts
        pes = _pes_packet(access_unit, pts, stream_id=0xE0, bounded_length=False)
        return tables + self._packetize_pes(
            pes,
            pid=_VIDEO_PID,
            pcr=pts if emit_pcr else None,
            random_access=random_access,
        )

    def mux_audio_access_unit(
        self,
        access_unit: bytes,
        *,
        stream_type: int = _TS_STREAM_AAC_ADTS,
    ) -> bytes:
        """Return timestamped AAC PES packets for one or more ADTS frames."""
        if not self._audio_enabled:
            raise ValueError("Audio is disabled")
        if stream_type not in (_TS_STREAM_AAC_ADTS, _TS_STREAM_AAC_LATM):
            raise ValueError("Unsupported MPEG-TS audio stream type")

        if stream_type == _TS_STREAM_AAC_ADTS:
            adts_frames = _adts_frames(access_unit)
            if adts_frames:
                frames = [
                    (frame, _adts_frame_duration_ticks(frame))
                    for frame in adts_frames
                ]
            else:
                frames = [(access_unit, _default_audio_duration_ticks())]
        else:
            frames = [(access_unit, _default_audio_duration_ticks())]

        tables = b""
        if stream_type != self._audio_stream_type or not self._audio_tables_emitted:
            self._audio_stream_type = stream_type
            tables = self._psi_packet(_PAT_PID, _pat_section()) + self._psi_packet(
                _PMT_PID,
                _pmt_section(
                    audio_enabled=True,
                    audio_stream_type=stream_type,
                ),
            )
            self._audio_tables_emitted = True

        now = self._clock()
        elapsed_pts = self._elapsed_pts(now)
        if self._next_audio_pts is None:
            start_pts = max(elapsed_pts, 1)
        else:
            predicted = self._next_audio_pts
            error = elapsed_pts - predicted
            if error > _PTS_RESYNC_TICKS:
                start_pts = max(elapsed_pts, (self._last_audio_pts or 0) + 1)
            else:
                start_pts = max(
                    predicted + self._phase_correction(error),
                    (self._last_audio_pts or 0) + 1,
                )

        payloads: list[bytes] = []
        cursor = start_pts
        for frame, duration in frames:
            pes = _pes_packet(
                frame, cursor, stream_id=0xC0, bounded_length=True
            )
            payloads.append(
                self._packetize_pes(
                    pes,
                    pid=_AUDIO_PID,
                    pcr=None,
                    random_access=False,
                )
            )
            self._last_audio_pts = cursor
            cursor += duration
        self._next_audio_pts = cursor
        return tables + b"".join(payloads)

    def _psi_packet(self, pid: int, section: bytes) -> bytes:
        payload = b"\x00" + section
        if len(payload) > 184:
            raise ValueError("PSI section is too large")
        header = _ts_header(pid, True, False, self._next_continuity(pid))
        return header + payload + (b"\xff" * (184 - len(payload)))

    def _packetize_pes(
        self,
        pes: bytes,
        *,
        pid: int,
        pcr: int | None,
        random_access: bool,
    ) -> bytes:
        packets: list[bytes] = []
        offset = 0
        first = True
        while offset < len(pes):
            remaining = len(pes) - offset
            require_pcr = first and pcr is not None
            first_flags = first and (require_pcr or random_access)
            max_payload = 176 if require_pcr else 182 if first_flags else 184
            payload_size = min(remaining, max_payload)
            has_adaptation = first_flags or payload_size < 184
            adaptation = b""
            if has_adaptation:
                adaptation_length = 183 - payload_size
                flags = (0x10 if require_pcr else 0) | (
                    0x40 if first and random_access else 0
                )
                if require_pcr:
                    if pcr is None:
                        raise RuntimeError("PCR timestamp is unavailable")
                    body = bytes((flags,)) + _encode_pcr(pcr)
                    body += b"\xff" * (adaptation_length - len(body))
                else:
                    body = bytes((flags,)) + b"\xff" * (adaptation_length - 1)
                adaptation = bytes((adaptation_length,)) + body
            header = _ts_header(
                pid,
                first,
                has_adaptation,
                self._next_continuity(pid),
            )
            packet = header + adaptation + pes[offset : offset + payload_size]
            if len(packet) != _TS_PACKET_SIZE:
                raise RuntimeError("Invalid MPEG-TS packet size")
            packets.append(packet)
            offset += payload_size
            first = False
        return b"".join(packets)

    def _next_continuity(self, pid: int) -> int:
        value = self._continuity.get(pid, 0)
        self._continuity[pid] = (value + 1) & 0x0F
        return value


async def _async_write_response(writer: asyncio.StreamWriter, status: bytes) -> None:
    writer.write(
        b"HTTP/1.1 " + status + b"\r\nContent-Length: 0\r\nConnection: close\r\n\r\n"
    )
    with suppress(ConnectionError):
        await writer.drain()


def _unique_parameter_sets(
    parameter_sets: dict[int, bytes], current_types: frozenset[int]
) -> tuple[bytes, ...]:
    """Return stored SPS/PPS payloads not already present, without duplicates."""
    values: list[bytes] = []
    for nal_type in (7, 8):
        value = parameter_sets.get(nal_type)
        if nal_type not in current_types and value is not None and value not in values:
            values.append(value)
    return tuple(values)


def _ts_header(pid: int, start: bool, adaptation: bool, continuity: int) -> bytes:
    return bytes(
        (
            0x47,
            (0x40 if start else 0) | ((pid >> 8) & 0x1F),
            pid & 0xFF,
            (0x30 if adaptation else 0x10) | continuity,
        )
    )


def _pat_section() -> bytes:
    section = bytes.fromhex("00b00d0001c100000001f000")
    return section + _mpeg_crc32(section).to_bytes(4, "big")


def _pmt_section(
    *,
    audio_enabled: bool = False,
    audio_stream_type: int = _TS_STREAM_AAC_ADTS,
) -> bytes:
    streams = bytes.fromhex("1be100f000")
    if audio_enabled:
        if audio_stream_type not in (_TS_STREAM_AAC_ADTS, _TS_STREAM_AAC_LATM):
            raise ValueError("Unsupported MPEG-TS audio stream type")
        streams += bytes((audio_stream_type,)) + bytes.fromhex("e101f000")
    section_length = 9 + len(streams) + 4
    section = (
        bytes((0x02, 0xB0 | ((section_length >> 8) & 0x0F), section_length & 0xFF))
        + bytes.fromhex("0001c10000e100f000")
        + streams
    )
    return section + _mpeg_crc32(section).to_bytes(4, "big")


def _mpeg_crc32(data: bytes) -> int:
    crc = 0xFFFFFFFF
    for value in data:
        crc ^= value << 24
        for _ in range(8):
            if crc & 0x80000000:
                crc = ((crc << 1) ^ 0x04C11DB7) & 0xFFFFFFFF
            else:
                crc = (crc << 1) & 0xFFFFFFFF
    return crc


def _pes_packet(
    access_unit: bytes,
    pts: int,
    *,
    stream_id: int,
    bounded_length: bool,
) -> bytes:
    pes_length = len(access_unit) + 8
    if not bounded_length or pes_length > 0xFFFF:
        pes_length = 0
    return (
        b"\x00\x00\x01"
        + bytes((stream_id,))
        + pes_length.to_bytes(2, "big")
        + b"\x80\x80\x05"
        + _encode_pts(pts)
        + access_unit
    )


def _adts_frames(data: bytes) -> list[bytes] | None:
    """Split a buffer of one or more self-describing ADTS frames."""
    frames: list[bytes] = []
    offset = 0
    length = len(data)
    while offset < length:
        if offset + 7 > length or not _is_adts(data[offset : offset + 7]):
            return None
        sample_rate_index = (data[offset + 2] >> 2) & 0x0F
        frame_length = (
            ((data[offset + 3] & 0x03) << 11)
            | (data[offset + 4] << 3)
            | (data[offset + 5] >> 5)
        )
        if (
            sample_rate_index >= len(_ADTS_SAMPLE_RATES)
            or frame_length < 7
            or offset + frame_length > length
        ):
            return None
        frames.append(data[offset : offset + frame_length])
        offset += frame_length
    return frames or None


def _adts_frame_duration_ticks(frame: bytes) -> int:
    """Return one ADTS AAC frame's duration in 90 kHz ticks."""
    if len(frame) < 7:
        return _default_audio_duration_ticks()
    sample_rate_index = (frame[2] >> 2) & 0x0F
    if sample_rate_index >= len(_ADTS_SAMPLE_RATES):
        return _default_audio_duration_ticks()
    sample_rate = _ADTS_SAMPLE_RATES[sample_rate_index]
    return round(_PTS_CLOCK * _AAC_SAMPLES_PER_FRAME / sample_rate)


def _default_audio_duration_ticks() -> int:
    return round(_PTS_CLOCK * _AAC_SAMPLES_PER_FRAME / _AAC_SAMPLE_RATE)


def _adts_header(payload_size: int) -> bytes:
    """Build an AAC-LC, 8 kHz, mono ADTS header for one raw access unit."""
    if not 0 < payload_size <= 0x1FFF - 7:
        raise ValueError("AAC access unit size is invalid")
    frame_length = payload_size + 7
    profile = 1  # AAC Low Complexity minus one, as encoded by ADTS.
    frequency_index = 11  # 8 kHz, ISO/IEC 14496-3 table 1.16.
    channels = _AAC_CHANNELS
    return bytes(
        (
            0xFF,
            0xF1,
            (profile << 6) | (frequency_index << 2) | (channels >> 2),
            ((channels & 0x03) << 6) | (frame_length >> 11),
            (frame_length >> 3) & 0xFF,
            ((frame_length & 0x07) << 5) | 0x1F,
            0xFC,
        )
    )


def _is_adts(frame: bytes) -> bool:
    return len(frame) >= 7 and frame[0] == 0xFF and frame[1] & 0xF6 == 0xF0


def _is_loas(frame: bytes) -> bool:
    """Return whether a frame starts with the 11-bit LOAS syncword 0x2B7."""
    return len(frame) >= 3 and frame[0] == 0x56 and frame[1] & 0xE0 == 0xE0


def _loas_header(payload_size: int) -> bytes:
    """Build a LOAS sync and 13-bit AudioMuxElement length header."""
    if not 0 < payload_size <= 0x1FFF:
        raise ValueError("LATM AudioMuxElement size is invalid")
    return bytes((0x56, 0xE0 | (payload_size >> 8), payload_size & 0xFF))


def _encode_pts(pts: int) -> bytes:
    value = pts & ((1 << 33) - 1)
    return bytes(
        (
            0x21 | (((value >> 30) & 0x07) << 1),
            (value >> 22) & 0xFF,
            (((value >> 15) & 0x7F) << 1) | 0x01,
            (value >> 7) & 0xFF,
            ((value & 0x7F) << 1) | 0x01,
        )
    )


def _encode_pcr(pts: int) -> bytes:
    base = pts & ((1 << 33) - 1)
    return bytes(
        (
            (base >> 25) & 0xFF,
            (base >> 17) & 0xFF,
            (base >> 9) & 0xFF,
            (base >> 1) & 0xFF,
            ((base & 0x01) << 7) | 0x7E,
            0x00,
        )
    )


def _annex_b_nal_types(data: bytes) -> frozenset[int]:
    """Return H.264 NAL types without decoding the access unit.

    ``bytes.find`` runs in C: scanning each 1080p access unit byte-by-byte in
    Python would burn event-loop CPU every video frame (15 times per second)
    and add scheduling jitter to the loopback stream.
    """
    found: set[int] = set()
    length = len(data)
    index = 0
    while True:
        start = data.find(b"\x00\x00\x01", index)
        if start < 0:
            break
        nal = start + 3
        if nal < length:
            found.add(data[nal] & 0x1F)
        index = nal + 1
    return frozenset(found)
