"""End-to-end tests of the standalone CLI script (scripts/owlet_cli.py)."""

from __future__ import annotations

import argparse
import asyncio
import importlib.util
import json
import pathlib

import aiohttp

from .helpers import register_ayla, register_cloud

_SCRIPT = pathlib.Path(__file__).resolve().parent.parent / "scripts" / "owlet_cli.py"
_spec = importlib.util.spec_from_file_location("owlet_cli", _SCRIPT)
assert _spec is not None and _spec.loader is not None
owlet_cli = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(owlet_cli)


def _args(**overrides) -> argparse.Namespace:
    values = {
        "email": "test@example.com",
        "password": "secret",
        "region": "prod",
        "no_ayla": False,
        "no_clips": False,
        "timezone": "UTC",
        "temperature_unit": "F",
        "dump": None,
        "json": True,
    }
    values.update(overrides)
    return argparse.Namespace(**values)


def _patch_session(monkeypatch, aioclient_mock) -> None:
    """Make owlet_cli's aiohttp.ClientSession(...) use the mocked session."""

    def factory(*args, **kwargs):
        return aioclient_mock.create_session(asyncio.get_running_loop())

    monkeypatch.setattr(aiohttp, "ClientSession", factory)


async def test_cli_json_summary(aioclient_mock, monkeypatch, capsys):
    _patch_session(monkeypatch, aioclient_mock)
    register_cloud(aioclient_mock)
    register_ayla(aioclient_mock)

    rc = await owlet_cli._async_run(_args())
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    assert out["uid"] == "uid-123456"
    assert out["region"] == "prod"
    profile = out["profiles"]["profile-1"]
    assert profile["name"] == "Emma"
    assert profile["metrics"]["total_sleep_minutes"] == 612
    assert profile["metrics"]["sleep_grade"] == "RESTFUL"
    assert "camera" in profile["groups"]
    assert "clips" in profile["groups"]
    assert profile["clip_count"] == 2
    assert profile["metrics"]["latest_clip_event"] == "crying"
    assert profile["metrics"]["latest_clip_stream"] == "emma-camera-stream-2"
    ayla_entry = out["ayla"]["A1B2C3D4"]
    assert ayla_entry["vitals"]["ox"] == 98
    assert ayla_entry["vitals"]["hr"] == 120
    assert ayla_entry["vitals"]["alarm_flags"]["sensor_disconnected"] is True


async def test_cli_no_ayla_and_dump(aioclient_mock, monkeypatch, capsys, tmp_path):
    _patch_session(monkeypatch, aioclient_mock)
    register_cloud(aioclient_mock)
    dump_file = tmp_path / "dump.json"

    rc = await owlet_cli._async_run(
        _args(no_ayla=True, json=False, dump=str(dump_file))
    )
    assert rc == 0
    captured = capsys.readouterr().out
    assert "Signed in" in captured
    assert "profile-1" in captured
    assert dump_file.exists()
    dump = json.loads(dump_file.read_text())
    assert dump["account"]["email"] == "test@example.com"
    assert dump["profiles"][0]["givenName"] == "Emma"
    assert len(dump["profile"]["profile-1"]["insights"]["morningReports"]) == 2
    assert len(dump["profile"]["profile-1"]["clips"]) == 2
    assert "latest clip:" in captured
    assert "ayla_devices" not in dump


async def test_cli_no_clips(aioclient_mock, monkeypatch, capsys):
    _patch_session(monkeypatch, aioclient_mock)
    register_cloud(aioclient_mock)

    rc = await owlet_cli._async_run(_args(no_ayla=True, no_clips=True))
    assert rc == 0
    out = json.loads(capsys.readouterr().out)
    profile = out["profiles"]["profile-1"]
    assert "clips" not in profile["groups"]
    assert profile["clip_count"] == 0
    assert not [
        call for call in aioclient_mock.mock_calls if call[1].path.endswith("/clips")
    ]


async def test_cli_missing_credentials(capsys, monkeypatch):
    monkeypatch.delenv("OWLET_EMAIL", raising=False)
    monkeypatch.delenv("OWLET_PASSWORD", raising=False)
    rc = await owlet_cli._async_run(_args(email="", password=""))
    assert rc == 2
    assert "provide --email/--password" in capsys.readouterr().err
