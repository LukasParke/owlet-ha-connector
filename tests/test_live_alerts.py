"""Integration tests for deterministic live-telemetry detections."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, patch

from homeassistant.core import HomeAssistant

from custom_components.owlet_connect.alerts import ALERT_BUS_EVENT
from custom_components.owlet_connect.const import (
    CONF_ENABLE_AYLA,
    CONF_LIVE_DETECTION,
)
from custom_components.owlet_connect.diagnostics import (
    async_get_config_entry_diagnostics,
)

from .helpers import register_cloud
from .integration_common import _FakeNativeManager, _make_entry

T0 = datetime(2026, 12, 24, 2, 0, tzinfo=timezone.utc)
SOUND = "binary_sensor.owlet_emma_sound_detected"
CRY = "binary_sensor.owlet_emma_cry_detected"
COMFORT = "binary_sensor.owlet_emma_room_comfort_alert"


async def _setup(hass: HomeAssistant, aioclient_mock, options=None):
    _FakeNativeManager.created = []
    entry = _make_entry(data={CONF_ENABLE_AYLA: False}, options=options or {})
    entry.add_to_hass(hass)
    register_cloud(aioclient_mock)
    with (
        patch(
            "custom_components.owlet_connect.OwletRuntimeManager",
            _FakeNativeManager,
        ),
        patch(
            "custom_components.owlet_connect.native.acquire.async_ensure_qemu",
            new=AsyncMock(),
        ),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    return entry, _FakeNativeManager.created[0]


def _feed(manager, ts: datetime, *, sound=35, temp=22, humidity=50) -> None:
    snap = manager.snapshot
    snap.sound_level = sound
    snap.temperature = temp
    snap.humidity = humidity
    snap.last_sensor_update_at = ts
    for listener in list(manager.listeners):
        listener()


async def test_live_telemetry_produces_sound_cry_and_comfort_alerts(
    hass: HomeAssistant, aioclient_mock
):
    entry, manager = await _setup(hass, aioclient_mock)
    assert manager.listeners, "alerts coordinator should attach to the manager"

    bus_events: list[dict] = []
    hass.bus.async_listen(ALERT_BUS_EVENT, lambda event: bus_events.append(event.data))

    # Warmup samples settle the noise floor.
    _feed(manager, T0)
    _feed(manager, T0 + timedelta(seconds=2))
    await hass.async_block_till_done()
    assert bus_events == []

    # A single loud sample triggers Sound detected immediately.
    _feed(manager, T0 + timedelta(seconds=4), sound=60)
    await hass.async_block_till_done()
    sound_state = hass.states.get(SOUND)
    assert sound_state is not None and sound_state.state == "on"
    assert sound_state.attributes["alert_type"] == "sound"
    assert sound_state.attributes["source"] == "camera_live_stream"
    assert sound_state.attributes["detector"] == "live_noise"
    assert sound_state.attributes["level_db"] == 60.0
    assert len(sound_state.attributes["recent_detections"]) == 1
    assert bus_events[-1]["alert_type"] == "sound"
    assert bus_events[-1]["source"] == "camera_live_stream"

    # Sustained bursts trigger the cry-like heuristic.
    for offset, level in ((8, 35), (10, 61), (12, 35), (14, 62)):
        _feed(manager, T0 + timedelta(seconds=offset), sound=level)
    await hass.async_block_till_done()
    cry_state = hass.states.get(CRY)
    assert cry_state is not None and cry_state.state == "on"
    assert cry_state.attributes["alert_type"] == "crying"
    assert cry_state.attributes["detector"] == "live_noise"
    assert cry_state.attributes["peaks"] == 3
    assert "Sustained loud noise" in cry_state.attributes["notes"]
    assert [event["alert_type"] for event in bus_events].count("crying") == 1

    # Three consecutive out-of-range live temperature samples trigger comfort.
    for offset in (16, 18, 20):
        _feed(manager, T0 + timedelta(seconds=offset), temp=30, humidity=50)
    await hass.async_block_till_done()
    comfort_state = hass.states.get(COMFORT)
    assert comfort_state is not None and comfort_state.state == "on"
    assert comfort_state.attributes["alert_type"] == "temperature_high"
    assert comfort_state.attributes["temperature"] == 30.0
    assert comfort_state.attributes["detector"] == "live_environment"
    assert comfort_state.attributes["source"] == "camera_live_stream"
    assert bus_events[-1]["alert_type"] == "temperature_high"
    assert bus_events[-1]["source"] == "camera_live_stream"

    diagnostics = await async_get_config_entry_diagnostics(hass, entry)
    live = diagnostics["alerts"]["live_detection"]
    assert live["enabled"] is True
    assert live["sound_threshold_db"] == 55.0
    profile_live = live["profiles"]["profile-1"]
    assert profile_live["noise"]["threshold_db"] >= 55.0
    assert profile_live["noise"]["samples"] >= 10
    assert profile_live["environment"]["temperature"]["active"] == "high"
    sources = {alert["source"] for alert in diagnostics["alerts"]["recent_alerts"]}
    assert {"live_noise", "live_environment"} <= sources

    # Unload removes the manager listener and cancels entity hold timers.
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    assert manager.listeners == set()


async def test_live_detection_can_be_disabled_in_options(
    hass: HomeAssistant, aioclient_mock
):
    entry, manager = await _setup(
        hass, aioclient_mock, options={CONF_LIVE_DETECTION: False}
    )
    alerts = entry.runtime_data.alerts
    assert alerts.diagnostics()["live_detection"]["enabled"] is False
    assert alerts.diagnostics()["live_detection"]["profiles"] == {}
    assert alerts._live_managers == {}
    assert alerts._live_removers == []
    _feed(manager, T0)
    _feed(manager, T0 + timedelta(seconds=2))
    _feed(manager, T0 + timedelta(seconds=4), sound=90, temp=40)
    await hass.async_block_till_done()
    assert hass.states.get(SOUND).state == "off"
    assert hass.states.get(CRY).state == "off"
    assert hass.states.get(COMFORT).state == "off"
    assert await hass.config_entries.async_unload(entry.entry_id)
