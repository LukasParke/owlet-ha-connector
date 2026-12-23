"""Vendored native runtime unit tests (adapted from ha-owlet-cam v0.9.4 MIT).

Covers the ELF structural gate, helper JSON protocol parsers and the supervised
helper process runner (including audio/sensor pipe isolation).
"""

from __future__ import annotations

import asyncio
import json
import os
import struct
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from custom_components.owlet_connect.native.elf import (
    EM_AARCH64,
    EM_X86_64,
    ElfInspectionError,
    inspect_elf,
)
from custom_components.owlet_connect.native.process import (
    OwletHelperProcessError,
    OwletHelperProcessRunner,
    _consume_audio_frames,
)
from custom_components.owlet_connect.native.protocol import (
    OwletHelperProtocolError,
    OwletHelperReportedError,
    parse_library_probe_output,
    parse_snapshot_capture_output,
)


def _minimal_elf(
    *,
    machine: int = EM_AARCH64,
    writable_executable: bool = False,
    include_nobits: bool = False,
    symbol_defined: bool = True,
) -> bytes:
    program_offset = 64
    section_offset = 128
    section_count = 5 if include_nobits else 4
    string_offset = section_offset + section_count * 64
    strings = b"\0libc.so\0probe_symbol\0"
    symbol_offset = string_offset + len(strings)
    dynamic_offset = symbol_offset + 48
    total_size = dynamic_offset + 32
    data = bytearray(total_size)

    identifier = bytearray(16)
    identifier[:4] = b"\x7fELF"
    identifier[4] = 2
    identifier[5] = 1
    identifier[6] = 1
    struct.pack_into(
        "<16sHHIQQQIHHHHHH",
        data,
        0,
        bytes(identifier),
        3,
        machine,
        1,
        0,
        program_offset,
        section_offset,
        0,
        64,
        56,
        1,
        64,
        section_count,
        0,
    )
    flags = 7 if writable_executable else 5
    struct.pack_into(
        "<IIQQQQQQ",
        data,
        program_offset,
        1,
        flags,
        0,
        0,
        0,
        total_size,
        total_size,
        4096,
    )

    def section(
        index: int,
        section_type: int,
        offset: int,
        size: int,
        *,
        link: int = 0,
        entry_size: int = 0,
    ) -> None:
        struct.pack_into(
            "<IIQQQQIIQQ",
            data,
            section_offset + index * 64,
            0,
            section_type,
            0,
            0,
            offset,
            size,
            link,
            0,
            1,
            entry_size,
        )

    section(0, 0, 0, 0)
    section(1, 3, string_offset, len(strings))
    section(2, 11, symbol_offset, 48, link=1, entry_size=24)
    section(3, 6, dynamic_offset, 32, link=1, entry_size=16)
    if include_nobits:
        section(4, 8, total_size + 4096, 4096)
    data[string_offset : string_offset + len(strings)] = strings
    struct.pack_into(
        "<IBBHQQ", data, symbol_offset + 24, 9, 0, 0, int(symbol_defined), 0, 0
    )
    struct.pack_into("<QQ", data, dynamic_offset, 1, 1)
    struct.pack_into("<QQ", data, dynamic_offset + 16, 0, 0)
    return bytes(data)

def test_inspects_arm64_dependencies_and_symbols(tmp_path: Path) -> None:
    library = tmp_path / "library.so"
    library.write_bytes(_minimal_elf())

    report = inspect_elf(library, required_symbols=frozenset({"probe_symbol"}))

    assert report.architecture == "AArch64"
    assert report.dependencies == ("libc.so",)
    assert report.required_symbols_present is True
    assert report.has_writable_executable_segment is False


def test_reports_missing_required_symbol(tmp_path: Path) -> None:
    library = tmp_path / "library.so"
    library.write_bytes(_minimal_elf())

    report = inspect_elf(library, required_symbols=frozenset({"missing"}))

    assert report.required_symbols_present is False
    assert report.missing_required_symbols == ("missing",)


def test_does_not_count_undefined_import_as_export(tmp_path: Path) -> None:
    library = tmp_path / "library.so"
    library.write_bytes(_minimal_elf(symbol_defined=False))

    report = inspect_elf(library, required_symbols=frozenset({"probe_symbol"}))

    assert report.required_symbols_present is False


def test_rejects_wrong_architecture(tmp_path: Path) -> None:
    library = tmp_path / "library.so"
    library.write_bytes(_minimal_elf(machine=EM_X86_64))

    with pytest.raises(ElfInspectionError, match="expected AArch64"):
        inspect_elf(library)


def test_detects_writable_executable_segment(tmp_path: Path) -> None:
    library = tmp_path / "library.so"
    library.write_bytes(_minimal_elf(writable_executable=True))

    report = inspect_elf(library)

    assert report.has_writable_executable_segment is True


def test_accepts_nobits_section_without_file_backing(tmp_path: Path) -> None:
    library = tmp_path / "library.so"
    library.write_bytes(_minimal_elf(include_nobits=True))

    report = inspect_elf(library)

    assert report.architecture == "AArch64"


@pytest.mark.parametrize(
    ("content", "message"),
    [(b"not-elf", "not an ELF"), (b"\x7fELF" + b"\0" * 80, "not 64-bit")],
)
def test_rejects_malformed_elf(tmp_path: Path, content: bytes, message: str) -> None:
    library = tmp_path / "library.so"
    library.write_bytes(content)

    with pytest.raises(ElfInspectionError, match=message):
        inspect_elf(library)

def test_parses_strict_snapshot_capture_result() -> None:
    payload = {
        "event": "snapshot_capture",
        "ok": True,
        "frames": 3,
        "bytes": 120_000,
        "capture_bytes": 80_000,
        "sps": 1,
        "pps": 1,
        "idr": 1,
        "width": 1920,
        "height": 1080,
        "estimated_fps": 12.5,
        "first_frame_ms": 200,
        "session_mode": "lan",
        "clean_shutdown": True,
    }

    result = parse_snapshot_capture_output(json.dumps(payload).encode())

    assert result.capture_bytes == 80_000
    assert result.width == 1920
    assert result.clean_shutdown


@pytest.mark.parametrize(
    "update",
    [
        {"capture_bytes": 0},
        {"capture_bytes": 4 * 1024 * 1024 + 1},
        {"uid": "forbidden"},
        {"sps": 0},
        {"clean_shutdown": False},
    ],
)
def test_rejects_invalid_snapshot_capture_result(update: dict[str, object]) -> None:
    payload: dict[str, object] = {
        "event": "snapshot_capture",
        "ok": True,
        "frames": 3,
        "bytes": 120_000,
        "capture_bytes": 80_000,
        "sps": 1,
        "pps": 1,
        "idr": 1,
        "width": 1920,
        "height": 1080,
        "estimated_fps": 12.5,
        "first_frame_ms": 200,
        "session_mode": "lan",
        "clean_shutdown": True,
    }
    payload.update(update)

    with pytest.raises(OwletHelperProtocolError):
        parse_snapshot_capture_output(json.dumps(payload).encode())


def test_parses_complete_library_probe() -> None:
    libraries = (
        "libAVAPIs.so",
        "libIOTCAPIs.so",
        "libP2PTunnelAPIs.so",
        "libRDTAPIs.so",
        "libTUTKGlobalAPIs.so",
    )
    output = b"".join(
        json.dumps({"event": "library_probe", "library": name, "ok": True}).encode()
        + b"\n"
        for name in libraries
    )
    output += b'{"event":"probe_complete","ok":true,"failures":0}\n'

    result = parse_library_probe_output(output)

    assert result.compatible
    assert result.libraries == libraries


@pytest.mark.parametrize("output", [b"\xff", b"{}\n{}\n", b""])
def test_rejects_invalid_library_probe_shapes(output: bytes) -> None:
    with pytest.raises(OwletHelperProtocolError):
        parse_library_probe_output(output)


def test_library_probe_maps_failed_load_to_safe_error() -> None:
    output = b'{"event":"library_probe","library":"libAVAPIs.so","ok":false}\n'

    with pytest.raises(OwletHelperReportedError) as caught:
        parse_library_probe_output(output)

    assert caught.value.stage == "probe_libraries"

async def test_process_runner_scrubs_stdin_and_bounds_output(tmp_path: Path) -> None:
    runner = OwletHelperProcessRunner()
    secret = bytearray(b"fixture-private-input")
    command = (
        sys.executable,
        "-c",
        "import sys; sys.stdin.buffer.read(); sys.stdout.buffer.write(b'{}')",
    )

    result = await runner.async_run(
        command, stdin=secret, timeout_seconds=5, cwd=tmp_path
    )

    assert result.returncode == 0
    assert result.stdout == b"{}"
    assert secret == bytearray(len(secret))
    assert not runner.running
    assert runner.diagnostics() == {
        "active": False,
        "started_count": 1,
        "reaped_count": 1,
        "all_reaped": True,
        "forced_kill_count": 0,
        "last_exit_reason": "exited",
    }


async def test_process_runner_applies_only_explicit_non_secret_environment(
    tmp_path: Path,
) -> None:
    runner = OwletHelperProcessRunner()
    command = (
        sys.executable,
        "-c",
        "import os; print(os.environ['LD_LIBRARY_PATH'])",
    )

    result = await runner.async_run(
        command,
        timeout_seconds=5,
        cwd=tmp_path,
        environment={"LD_LIBRARY_PATH": "/runtime/lib64:/libraries"},
    )

    assert result.stdout == b"/runtime/lib64:/libraries\n"


async def test_process_runner_does_not_drain_empty_stdin_for_fast_probe(
    tmp_path: Path,
) -> None:
    """A no-input helper may exit before an empty stdin drain completes."""
    runner = OwletHelperProcessRunner()
    stdout = asyncio.StreamReader()
    stderr = asyncio.StreamReader()
    stdout.feed_eof()
    stderr.feed_eof()
    stdin_pipe = MagicMock()
    stdin_pipe.drain = AsyncMock(
        side_effect=ConnectionResetError("fast helper already exited")
    )
    stdin_pipe.wait_closed = AsyncMock()
    process = SimpleNamespace(
        stdin=stdin_pipe,
        stdout=stdout,
        stderr=stderr,
        returncode=0,
        wait=AsyncMock(return_value=0),
    )

    with patch("asyncio.create_subprocess_exec", AsyncMock(return_value=process)):
        result = await runner.async_run(
            (tmp_path / "probe",), timeout_seconds=5, cwd=tmp_path
        )

    assert result.returncode == 0
    stdin_pipe.write.assert_not_called()
    stdin_pipe.drain.assert_not_awaited()
    stdin_pipe.close.assert_called_once_with()
    stdin_pipe.wait_closed.assert_awaited_once_with()


@pytest.mark.parametrize(
    ("command", "timeout_seconds"),
    [
        ((), 1.0),
        (("probe",), 0.0),
    ],
)
async def test_process_runner_rejects_invalid_configuration(
    command: tuple[str, ...], timeout_seconds: float
) -> None:
    runner = OwletHelperProcessRunner()

    with pytest.raises(ValueError, match="Invalid helper process configuration"):
        await runner.async_run(command, timeout_seconds=timeout_seconds)


async def test_process_runner_tolerates_closed_secret_stdin(
    tmp_path: Path,
) -> None:
    """A helper exit while stdin closes must not retain the secret payload."""
    runner = OwletHelperProcessRunner()
    secret = bytearray(b"fixture-secret")
    stdout = asyncio.StreamReader()
    stderr = asyncio.StreamReader()
    stdout.feed_eof()
    stderr.feed_eof()
    stdin_pipe = MagicMock()
    stdin_pipe.drain = AsyncMock()
    stdin_pipe.wait_closed = AsyncMock(side_effect=ConnectionResetError)
    process = SimpleNamespace(
        stdin=stdin_pipe,
        stdout=stdout,
        stderr=stderr,
        returncode=0,
        wait=AsyncMock(return_value=0),
    )

    with patch("asyncio.create_subprocess_exec", AsyncMock(return_value=process)):
        result = await runner.async_run(
            (tmp_path / "probe",),
            stdin=secret,
            timeout_seconds=5,
            cwd=tmp_path,
        )

    assert result.returncode == 0
    assert secret == bytearray(len(secret))
    stdin_pipe.write.assert_called_once()
    stdin_pipe.drain.assert_awaited_once_with()


async def test_process_runner_times_out_and_reaps_child(tmp_path: Path) -> None:
    runner = OwletHelperProcessRunner()
    command = (sys.executable, "-c", "import time; time.sleep(30)")

    with pytest.raises(OwletHelperProcessError, match="timed out"):
        await runner.async_run(command, timeout_seconds=0.01, cwd=tmp_path)

    assert not runner.running
    assert runner.diagnostics()["all_reaped"] is True


async def test_process_runner_stops_active_probe(tmp_path: Path) -> None:
    runner = OwletHelperProcessRunner()
    command = (sys.executable, "-c", "import time; time.sleep(30)")
    task = asyncio.create_task(
        runner.async_run(command, timeout_seconds=30, cwd=tmp_path)
    )
    for _attempt in range(100):
        if runner.running:
            break
        await asyncio.sleep(0)

    await runner.async_stop()
    result = await task

    assert result.returncode < 0
    assert not runner.running


async def test_process_runner_rejects_excess_output(tmp_path: Path) -> None:
    runner = OwletHelperProcessRunner()
    command = (
        sys.executable,
        "-c",
        "import sys; sys.stdout.buffer.write(b'x' * 70000)",
    )

    with pytest.raises(OwletHelperProcessError, match="exceeded"):
        await runner.async_run(command, timeout_seconds=5, cwd=tmp_path)


async def test_process_runner_reports_missing_executable_safely(tmp_path: Path) -> None:
    runner = OwletHelperProcessRunner()

    with pytest.raises(OwletHelperProcessError, match="could not be started"):
        await runner.async_run((tmp_path / "missing",), timeout_seconds=1, cwd=tmp_path)


async def test_process_runner_passes_only_explicit_media_descriptor(
    tmp_path: Path,
) -> None:
    runner = OwletHelperProcessRunner()
    read_descriptor, write_descriptor = os.pipe()
    command = (
        sys.executable,
        "-c",
        "import os,sys; os.write(int(sys.argv[1]), b'capture')",
        str(write_descriptor),
    )
    try:
        result = await runner.async_run(
            command,
            timeout_seconds=5,
            cwd=tmp_path,
            pass_fds=(write_descriptor,),
        )
        os.close(write_descriptor)
        write_descriptor = -1

        assert result.returncode == 0
        assert os.read(read_descriptor, 7) == b"capture"
    finally:
        os.close(read_descriptor)
        if write_descriptor >= 0:
            os.close(write_descriptor)


async def test_process_runner_streams_length_framed_media_and_scrubs_stdin(
    tmp_path: Path,
) -> None:
    runner = OwletHelperProcessRunner()
    payload = bytearray(b"fixture-secret\n")
    received: list[bytes] = []

    async def receive(frame: bytes) -> None:
        received.append(frame)

    command = (
        sys.executable,
        "-c",
        "import sys; sys.stdin.buffer.read(); data=b'\\x00\\x00\\x00\\x01\\x65frame'; "
        "sys.stdout.buffer.write(len(data).to_bytes(4,'big')+data); "
        "sys.stdout.buffer.flush(); sys.stderr.buffer.write(b'{\\\"ok\\\":true}\\n')",
    )

    status = await runner.async_stream(
        command,
        stdin=payload,
        no_frame_timeout=5,
        on_frame=receive,
        cwd=tmp_path,
    )

    assert received == [b"\x00\x00\x00\x01\x65frame"]
    assert status == b'{"ok":true}\n'
    assert payload == bytearray(len(payload))
    assert not runner.running


async def test_process_runner_drains_audio_from_a_separate_inherited_pipe(
    tmp_path: Path,
) -> None:
    runner = OwletHelperProcessRunner()
    payload = bytearray(b"fixture-secret\n")
    video: list[bytes] = []
    audio: list[tuple[int, bytes]] = []
    read_descriptor, write_descriptor = os.pipe()

    async def receive_video(frame: bytes) -> None:
        video.append(frame)

    async def receive_audio(codec_id: int, frame: bytes) -> None:
        audio.append((codec_id, frame))

    command = (
        sys.executable,
        "-c",
        "import os,sys; sys.stdin.buffer.read(); "
        "v=b'\\x00\\x00\\x00\\x01\\x65frame'; a=b'aac'; "
        "h=len(a).to_bytes(4,'big')+b'\\x00\\x86\\x00\\x00'; "
        "os.write(int(sys.argv[1]), h+a); "
        "os.close(int(sys.argv[1])); "
        "sys.stdout.buffer.write(len(v).to_bytes(4,'big')+v); "
        "sys.stdout.buffer.flush(); sys.stderr.buffer.write(b'{\\\"ok\\\":true}\\n')",
        str(write_descriptor),
    )

    status = await runner.async_stream(
        command,
        stdin=payload,
        no_frame_timeout=5,
        on_frame=receive_video,
        audio_pipe=(read_descriptor, write_descriptor),
        on_audio_frame=receive_audio,
        cwd=tmp_path,
    )

    assert video == [b"\x00\x00\x00\x01\x65frame"]
    assert audio == [(0x86, b"aac")]
    assert status == b'{"ok":true}\n'
    assert payload == bytearray(len(payload))
    assert runner.diagnostics()["all_reaped"] is True


async def test_process_runner_drains_local_sensors_from_inherited_pipe(
    tmp_path: Path,
) -> None:
    runner = OwletHelperProcessRunner()
    received: list[dict[str, int]] = []
    read_descriptor, write_descriptor = os.pipe()

    async def receive_sensor_values(values: dict[str, int]) -> None:
        received.append(values)

    command = (
        sys.executable,
        "-c",
        "import os,struct,sys; sys.stdin.buffer.read(); "
        "record=struct.pack('>Iiiiii',31,22,47,33,9,-61); "
        "os.write(int(sys.argv[1]),record); os.close(int(sys.argv[1])); "
        "v=b'video'; sys.stdout.buffer.write(len(v).to_bytes(4,'big')+v); "
        "sys.stdout.buffer.flush()",
        str(write_descriptor),
    )

    await runner.async_stream(
        command,
        stdin=bytearray(b"secret\n"),
        no_frame_timeout=5,
        on_frame=AsyncMock(),
        sensor_pipe=(read_descriptor, write_descriptor),
        on_sensor_values=receive_sensor_values,
        cwd=tmp_path,
    )

    assert received == [
        {
            "temperature": 22,
            "humidity": 47,
            "sound_level": 33,
            "illuminance": 9,
            "wifi_signal": -61,
        }
    ]
    assert runner.diagnostics()["all_reaped"] is True


async def test_malformed_audio_does_not_terminate_video_stream(tmp_path: Path) -> None:
    runner = OwletHelperProcessRunner()
    read_descriptor, write_descriptor = os.pipe()
    received: list[bytes] = []
    errors: list[str] = []

    async def receive(frame: bytes) -> None:
        received.append(frame)

    async def audio_error(code: str) -> None:
        errors.append(code)

    command = (
        sys.executable,
        "-c",
        "import os,sys; sys.stdin.buffer.read(); "
        "os.write(int(sys.argv[1]), b'\\xff\\xff\\xff\\xff\\x00\\x86\\x00\\x00'); "
        "os.close(int(sys.argv[1])); v=b'video'; "
        "sys.stdout.buffer.write(len(v).to_bytes(4,'big')+v); "
        "sys.stdout.buffer.flush()",
        str(write_descriptor),
    )

    await runner.async_stream(
        command,
        stdin=bytearray(b"secret\n"),
        no_frame_timeout=5,
        on_frame=receive,
        audio_pipe=(read_descriptor, write_descriptor),
        on_audio_frame=AsyncMock(),
        on_audio_error=audio_error,
        cwd=tmp_path,
    )

    assert received == [b"video"]
    assert errors == ["audio_invalid_frame"]


async def test_audio_consumer_reduces_callback_and_truncation_failures() -> None:
    callback_reader = asyncio.StreamReader()
    callback_reader.feed_data(
        b"\x00\x00\x00\x03\x00\x86\x00\x00aac\x00\x00\x00\x03\x00\x86\x00\x00aac"
    )
    callback_reader.feed_eof()
    callback_errors: list[str] = []

    async def record_callback_error(code: str) -> None:
        callback_errors.append(code)

    callback = AsyncMock(side_effect=RuntimeError("fixture failure"))
    await _consume_audio_frames(
        callback_reader,
        on_audio_frame=callback,
        on_audio_error=record_callback_error,
    )

    truncated_reader = asyncio.StreamReader()
    truncated_reader.feed_data(b"\x00\x00\x00\x03\x00\x86\x00\x00aa")
    truncated_reader.feed_eof()
    truncated_errors: list[str] = []

    async def record_truncated_error(code: str) -> None:
        truncated_errors.append(code)

    await _consume_audio_frames(
        truncated_reader,
        on_audio_frame=AsyncMock(),
        on_audio_error=record_truncated_error,
    )

    assert callback_errors == ["audio_publish_failed"]
    assert callback.await_count == 1
    assert truncated_errors == ["audio_incomplete_frame"]


async def test_process_runner_terminates_stream_after_no_frame_timeout(
    tmp_path: Path,
) -> None:
    runner = OwletHelperProcessRunner()
    payload = bytearray(b"fixture-secret\n")
    command = (
        sys.executable,
        "-c",
        "import sys,time; sys.stdin.buffer.read(); time.sleep(10)",
    )

    with pytest.raises(OwletHelperProcessError, match="no media frames") as caught:
        await runner.async_stream(
            command,
            stdin=payload,
            no_frame_timeout=0.01,
            on_frame=AsyncMock(),
            cwd=tmp_path,
        )

    assert payload == bytearray(len(payload))
    assert not runner.running
    assert caught.value.code == "stream_no_frames"
    assert runner.diagnostics()["all_reaped"] is True

