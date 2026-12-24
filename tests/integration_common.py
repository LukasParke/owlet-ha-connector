"""Shared helpers/fakes for Home Assistant integration tests."""

from __future__ import annotations

from datetime import datetime, timezone

from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.owlet_connect.const import (
    CONF_AUTO_PREPARE_NATIVE,
    CONF_ENABLE_AYLA,
    CONF_NATIVE_KEEP_WARM,
    CONF_REGION,
    DOMAIN,
)

from .conftest import (
    ACCOUNT,
    CLIPS,
    DEVICES,
    FIREBASE_SIGNIN,
    INSIGHTS,
    PROFILES,
    SERVICES,
    SLEEP_SESSIONS,
    SLEEP_WINDOW,
)
from .helpers import (
    ACCOUNT_URL,
    CLIPS_RE,
    DEVICES_URL,
    EVENTS_RE,
    IDENTITY_RE,
    INSIGHTS_RE,
    PROFILES_URL,
    SERVICES_URL,
    SLEEP_SESSIONS_RE,
    SLEEP_WINDOW_URL,
)

ADS = "https://ads-field-1a2039d9.aylanetworks.com"

USER_INPUT = {
    "email": "test@example.com",
    "password": "secret",
    "region": "prod",
    "enable_ayla": True,
}


def _make_entry(**kwargs) -> MockConfigEntry:
    data = {
        "email": "test@example.com",
        "password": "secret",
        CONF_REGION: "prod",
        CONF_ENABLE_AYLA: True,
    }
    data.update(kwargs.pop("data", {}))
    options = dict(kwargs.pop("options", {}) or {})
    # Tests never download the real runtime or hold the camera warm unless
    # they explicitly opt in.
    options.setdefault(CONF_AUTO_PREPARE_NATIVE, False)
    options.setdefault(CONF_NATIVE_KEEP_WARM, False)
    return MockConfigEntry(
        domain=DOMAIN,
        title="Owlet (test@example.com)",
        data=data,
        options=options,
        unique_id="prod:test@example.com",
        **kwargs,
    )


async def _open_options(hass: HomeAssistant, entry_id: str):
    result = await hass.config_entries.options.async_init(entry_id)
    assert result["type"] is FlowResultType.MENU
    assert result["step_id"] == "init"
    assert set(result["menu_options"]) >= {"general", "native", "bridge", "save"}
    return result


async def _options_choose(hass: HomeAssistant, flow_id: str, step: str):
    return await hass.config_entries.options.async_configure(
        flow_id, user_input={"next_step_id": step}
    )




def _make_entry(**kwargs) -> MockConfigEntry:
    data = {
        "email": "test@example.com",
        "password": "secret",
        CONF_REGION: "prod",
        CONF_ENABLE_AYLA: True,
    }
    data.update(kwargs.pop("data", {}))
    options = dict(kwargs.pop("options", {}) or {})
    # Tests never download the real runtime or hold the camera warm unless
    # they explicitly opt in.
    options.setdefault(CONF_AUTO_PREPARE_NATIVE, False)
    options.setdefault(CONF_NATIVE_KEEP_WARM, False)
    return MockConfigEntry(
        domain=DOMAIN,
        title="Owlet (test@example.com)",
        data=data,
        options=options,
        unique_id="prod:test@example.com",
        **kwargs,
    )


async def _open_options(hass: HomeAssistant, entry_id: str):
    result = await hass.config_entries.options.async_init(entry_id)
    assert result["type"] is FlowResultType.MENU
    assert result["step_id"] == "init"
    assert set(result["menu_options"]) >= {"general", "native", "bridge", "save"}
    return result


async def _options_choose(hass: HomeAssistant, flow_id: str, step: str):
    return await hass.config_entries.options.async_configure(
        flow_id, user_input={"next_step_id": step}
    )


_DEFAULT = object()


def _register_cloud_manual(
    aioclient_mock, *, insights=_DEFAULT, clips=_DEFAULT
):
    """Register cloud mocks individually so tests can override endpoints.

    Pass ``insights=None`` / ``clips=None`` to leave that endpoint unregistered
    (for tests that register their own mock or side effect for it).
    """
    aioclient_mock.post(IDENTITY_RE, json=FIREBASE_SIGNIN)
    aioclient_mock.get(ACCOUNT_URL, json=ACCOUNT)
    aioclient_mock.get(PROFILES_URL, json={"profiles": PROFILES})
    aioclient_mock.get(SERVICES_URL, json={"services": SERVICES})
    aioclient_mock.get(DEVICES_URL, json={"devices": DEVICES})
    if insights is _DEFAULT:
        aioclient_mock.get(INSIGHTS_RE, json=INSIGHTS)
    elif insights is not None:
        aioclient_mock.get(INSIGHTS_RE, json=insights)
    aioclient_mock.get(SLEEP_WINDOW_URL, json=SLEEP_WINDOW)
    aioclient_mock.get(SLEEP_SESSIONS_RE, json=SLEEP_SESSIONS)
    aioclient_mock.get(EVENTS_RE, json={"events": []})
    if clips is _DEFAULT:
        aioclient_mock.get(CLIPS_RE, json={"clips": CLIPS})
    elif clips is not None:
        aioclient_mock.get(CLIPS_RE, json={"clips": clips})


class _FakeNativeSnapshot:
    def __init__(self, **overrides):
        values = dict(
            status="ready",
            helper_version="0.9.4",
            detected_apk_version="3.56.1",
            libraries_compatible=True,
            last_error_code=None,
            application_status="stored",
            proprietary_files_present=True,
            stream_status="idle",
            stream_healthy=True,
            stream_active=False,
            stream_frames=0,
            stream_reconnect_count=0,
            audio_status="streaming",
            audio_frames=12,
            audio_bytes=3456,
            audio_codec_id=0x88,
            audio_native_framing="adts",
            audio_last_frame_at=None,
            audio_last_error_code=None,
            audio_fps=None,
            audio_max_frame_gap_ms=None,
            stream_session_count=1,
            stream_last_started_at=None,
            stream_last_frame_at=None,
            stream_last_interruption_at=None,
            stream_last_interruption_code=None,
            stream_last_recovery_at=None,
            stream_last_stopped_at=None,
            stream_stop_count=0,
            stream_bytes=0,
            stream_fps=None,
            stream_max_frame_gap_ms=None,
            last_sensor_update_at=datetime(2026, 12, 22, 10, 0, tzinfo=timezone.utc),
            frame_probe=None,
            last_frame_probe=None,
            last_snapshot_at=None,
            temperature=22,
            humidity=50,
            sound_level=40,
            illuminance=300,
            wifi_signal=-60,
        )
        values.update(overrides)
        self.__dict__.update(values)


class _FakeNativeManager:
    created: list["_FakeNativeManager"] = []

    def __init__(self, hass, *, root, client, camera_identifier, **kwargs):
        self.hass = hass
        self.root = root
        self.client = client
        self.camera_identifier = camera_identifier
        self.options = kwargs
        self.snapshot = _FakeNativeSnapshot()
        self.stream_available = True
        self.snapshot_available = True
        self.frame_probe_available = True
        self.local_sensors_enabled = bool(kwargs.get("enable_local_sensors", True))
        self.audio_enabled = bool(kwargs.get("enable_audio", True))
        self.source = "http://127.0.0.1:9999/owlet-cam.ts"
        self.audio_source = "http://127.0.0.1:9999/owlet-cam.aac"
        self.listeners: set = set()
        self.probe_calls = 0
        self.prewarm_calls = 0
        self.capture_calls = 0
        self.shutdown_calls = 0
        _FakeNativeManager.created.append(self)

    async def async_refresh_proprietary_state(self):
        return None

    async def async_prepare_and_probe_libraries(self):
        self.probe_calls += 1

    def async_add_listener(self, listener):
        self.listeners.add(listener)
        return lambda: self.listeners.discard(listener)

    async def async_prewarm_stream(self):
        self.prewarm_calls += 1
        return self.source

    async def async_get_stream_source(self):
        return self.source

    async def async_get_audio_stream_source(self):
        if not self.audio_enabled:
            raise RuntimeError("audio disabled")
        return self.audio_source

    async def async_capture_snapshot(self, decode):
        self.capture_calls += 1
        return await decode("dummy.h264")

    async def async_shutdown(self):
        self.shutdown_calls += 1


class _NotPreparedNativeManager(_FakeNativeManager):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.snapshot = _FakeNativeSnapshot(
            proprietary_files_present=False,
            status="not_prepared",
            libraries_compatible=None,
            application_status="not_uploaded",
            stream_healthy=False,
        )
        self.stream_available = False
        self.snapshot_available = False
        self.frame_probe_available = False

