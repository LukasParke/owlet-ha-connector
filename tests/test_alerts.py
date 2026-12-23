"""Tests for Owlet camera alert events (event entities + bus events)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.test_util.aiohttp import (
    AiohttpClientMockResponse,
)

from custom_components.owlet_connect.alerts import (
    ALERT_BUS_EVENT,
    _alert_from_clip,
    _alert_keys,
)
from custom_components.owlet_connect.const import CONF_ENABLE_AYLA
from custom_components.owlet_connect.diagnostics import (
    async_get_config_entry_diagnostics,
)
from custom_components.owlet_connect.extract import ClipInfo

from .helpers import EVENTS_RE, register_cloud
from .test_integration import _make_entry


def _event(event_type, name, start, *, notes=None, **extra):
    payload = {
        "name": f"accounts/acct-key-1/events/{name}",
        "profile": "accounts/acct-key-1/profiles/profile-1",
        "eventType": event_type,
        "startTime": start,
        "endTime": start,
    }
    if notes is not None:
        payload["notes"] = notes
    payload.update(extra)
    return payload


async def test_camera_alerts_fire_event_entities_and_bus_event(
    hass: HomeAssistant, aioclient_mock
):
    now = dt_util.utcnow()
    iso = now.isoformat(timespec="seconds")
    events_state: dict[str, list[dict]] = {"events": []}

    async def _events_side_effect(method, url, data):
        return AiohttpClientMockResponse(
            method=method, url=url, json={"events": events_state["events"]}
        )

    # Register the events side effect before register_cloud's static mock.
    aioclient_mock.get(EVENTS_RE, side_effect=_events_side_effect)
    register_cloud(aioclient_mock)

    entry = _make_entry(data={CONF_ENABLE_AYLA: False})
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    for entity_id in (
        "event.owlet_emma_cry_detected",
        "event.owlet_emma_sound_detected",
        "event.owlet_emma_motion_detected",
        "event.owlet_emma_room_comfort_alert",
    ):
        state = hass.states.get(entity_id)
        assert state is not None, entity_id
        assert state.state == "unknown"
    # No alert entities for non-camera profiles.
    assert hass.states.get("event.owlet_emma_cry_detected").attributes[
        "event_types"
    ] == ["crying"]
    comfort_state = hass.states.get("event.owlet_emma_room_comfort_alert")
    assert set(comfort_state.attributes["event_types"]) == {
        "temperature_high",
        "temperature_low",
        "humidity_high",
        "humidity_low",
    }

    bus_events: list[dict] = []
    hass.bus.async_listen(ALERT_BUS_EVENT, lambda event: bus_events.append(event.data))

    events_state["events"] = [
        _event(
            "EVENT_TYPE_SERVICE_CAMERA_CRYING",
            "evt-cry-1",
            iso,
            notes="Crying detected",
        ),
        _event("EVENT_TYPE_SERVICE_CAMERA_SOUND", "evt-sound-1", iso),
        _event("EVENT_TYPE_SERVICE_CAMERA_MOTION", "evt-motion-1", iso),
        _event(
            "EVENT_TYPE_SERVICE_CAMERA_TEMPERATURE_HIGH",
            "evt-temp-1",
            iso,
            notes="Room too hot",
            temperature=82,
            temperatureUnit="F",
        ),
        _event(
            "EVENT_TYPE_SERVICE_CAMERA_HUMIDITY_LOW",
            "evt-hum-1",
            iso,
        ),
        # Non-camera event and another profile are ignored.
        _event("EVENT_TYPE_PROFILE_LOW_OX_ALRT", "evt-sock-1", iso),
        {
            **_event("EVENT_TYPE_SERVICE_CAMERA_CRYING", "evt-other-1", iso),
            "profile": "accounts/acct-key-1/profiles/profile-other",
        },
    ]

    alerts = entry.runtime_data.alerts
    await alerts.async_refresh()
    await hass.async_block_till_done()

    cry_state = hass.states.get("event.owlet_emma_cry_detected")
    assert cry_state.state != "unknown"
    assert cry_state.attributes["event_type"] == "crying"
    assert cry_state.attributes["owlet_event_type"] == "EVENT_TYPE_SERVICE_CAMERA_CRYING"
    assert cry_state.attributes["event_name"] == "accounts/acct-key-1/events/evt-cry-1"
    assert cry_state.attributes["notes"] == "Crying detected"
    assert cry_state.attributes["started_at"] == iso
    assert cry_state.attributes["source"] == "owlet_cloud"

    assert hass.states.get("event.owlet_emma_sound_detected").attributes[
        "event_type"
    ] == "sound"
    assert hass.states.get("event.owlet_emma_motion_detected").attributes[
        "event_type"
    ] == "motion"
    comfort_state = hass.states.get("event.owlet_emma_room_comfort_alert")
    # Two room-comfort events arrived in one poll; the entity keeps the latest
    # one while both were fired on the bus below.
    assert comfort_state.attributes["event_type"] == "humidity_low"

    assert sorted(event["alert_type"] for event in bus_events) == sorted(
        ["crying", "sound", "motion", "temperature_high", "humidity_low"]
    )
    temp_alert = next(
        event for event in bus_events if event["alert_type"] == "temperature_high"
    )
    assert temp_alert["temperature"] == 82
    assert temp_alert["temperature_unit"] == "F"
    assert temp_alert["notes"] == "Room too hot"
    assert {event["profile_id"] for event in bus_events} == {"profile-1"}
    assert all(event["entry_id"] == entry.entry_id for event in bus_events)

    # Re-polling the same events does not trigger duplicates.
    cry_timestamp = cry_state.state
    await alerts.async_refresh()
    await hass.async_block_till_done()
    assert hass.states.get("event.owlet_emma_cry_detected").state == cry_timestamp
    assert len(bus_events) == 5

    # A newly recorded clip triggers the same alert entity even when the
    # event feed does not return it; a clip duplicating the event is ignored.
    profile = entry.runtime_data.cloud.data.profile_data["profile-1"]
    profile.clips.append(
        ClipInfo(
            stream="stream-clip-dup",
            start=now,
            end=now,
            event_type="EVENT_TYPE_SERVICE_CAMERA_CRYING",
            event_label="crying",
            event_name="accounts/acct-key-1/events/evt-cry-1",
            event_start=now,
        )
    )
    await alerts.async_refresh()
    await hass.async_block_till_done()
    assert len(bus_events) == 5

    later = now + timedelta(seconds=30)
    profile.clips.append(
        ClipInfo(
            stream="stream-clip-new",
            start=later,
            end=later,
            event_type="EVENT_TYPE_SERVICE_CAMERA_CRYING",
            event_label="crying",
            event_name="accounts/acct-key-1/events/evt-clip-cry",
            event_start=later,
        )
    )
    await alerts.async_refresh()
    await hass.async_block_till_done()
    cry_state = hass.states.get("event.owlet_emma_cry_detected")
    assert cry_state.attributes["event_name"] == "accounts/acct-key-1/events/evt-clip-cry"
    assert cry_state.attributes["clip_stream"] == "stream-clip-new"
    assert len(bus_events) == 6
    assert bus_events[-1]["alert_type"] == "crying"

    diagnostics = await async_get_config_entry_diagnostics(hass, entry)
    assert diagnostics["alerts"]["events_status"] == "ok"
    assert diagnostics["alerts"]["events_count"] == 7
    assert diagnostics["alerts"]["seen_events"] >= 6
    assert diagnostics["alerts"]["recent_alerts"][0]["alert_type"] == "crying"


async def test_initial_event_feed_is_baseline_only(
    hass: HomeAssistant, aioclient_mock
):
    """Events already present during setup do not fire notifications."""
    now = dt_util.utcnow()
    iso = now.isoformat(timespec="seconds")
    old_event = _event(
        "EVENT_TYPE_SERVICE_CAMERA_CRYING",
        "evt-old",
        (now - timedelta(minutes=5)).isoformat(timespec="seconds"),
    )
    events_state: dict[str, list[dict]] = {"events": [old_event]}

    async def _events_side_effect(method, url, data):
        return AiohttpClientMockResponse(
            method=method, url=url, json={"events": events_state["events"]}
        )

    aioclient_mock.get(EVENTS_RE, side_effect=_events_side_effect)
    register_cloud(aioclient_mock)
    entry = _make_entry(data={CONF_ENABLE_AYLA: False})
    entry.add_to_hass(hass)
    bus_events: list[dict] = []
    hass.bus.async_listen(ALERT_BUS_EVENT, lambda event: bus_events.append(event.data))
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert hass.states.get("event.owlet_emma_cry_detected").state == "unknown"
    assert bus_events == []

    # A newer event after setup does fire.
    new_event = _event(
        "EVENT_TYPE_SERVICE_CAMERA_CRYING",
        "evt-new",
        dt_util.utcnow().isoformat(timespec="seconds"),
    )
    events_state["events"] = [old_event, new_event]
    await entry.runtime_data.alerts.async_refresh()
    await hass.async_block_till_done()
    assert hass.states.get("event.owlet_emma_cry_detected").state != "unknown"
    assert [event["event_name"] for event in bus_events] == [
        "accounts/acct-key-1/events/evt-new"
    ]


def test_alert_helpers_map_clip_events_and_dedupe_keys():
    now = datetime(2026, 12, 23, 2, 0, tzinfo=timezone.utc)
    clip = ClipInfo(
        stream="stream-1",
        start=now,
        end=now,
        event_type="EVENT_TYPE_SERVICE_CAMERA_CRYING",
        event_label="crying",
        event_name="accounts/a/events/evt-1",
        event_start=now,
    )
    alert = _alert_from_clip("profile-1", clip)
    assert alert is not None
    assert alert.kind == "crying"
    assert alert.clip_stream == "stream-1"
    keys = _alert_keys(alert)
    assert "name:accounts/a/events/evt-1" in keys
    assert "profile-1:crying:2026-12-23T02:00:00+00:00" in keys

    unknown = ClipInfo(
        stream="stream-2",
        start=now,
        end=now,
        event_type="EVENT_TYPE_SERVICE_CAMERA_UNSPECIFIED",
        event_label="EVENT_TYPE_SERVICE_CAMERA_UNSPECIFIED",
    )
    assert _alert_from_clip("profile-1", unknown) is None


async def test_clip_alerts_work_when_event_feed_fails(
    hass: HomeAssistant, aioclient_mock
):
    """If the events endpoint errors, recorded-clip events still fire alerts."""
    aioclient_mock.get(
        EVENTS_RE, status=500, json={"message": "event feed unavailable"}
    )
    register_cloud(aioclient_mock)
    entry = _make_entry(data={CONF_ENABLE_AYLA: False})
    entry.add_to_hass(hass)
    bus_events: list[dict] = []
    hass.bus.async_listen(ALERT_BUS_EVENT, lambda event: bus_events.append(event.data))
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    # Existing fixture clips were present at baseline -> no alerts.
    assert bus_events == []
    alerts = entry.runtime_data.alerts
    assert alerts.debug["events_status"] == "error"
    assert "500" in alerts.debug["events_error"]

    now = dt_util.utcnow() + timedelta(minutes=1)
    profile = entry.runtime_data.cloud.data.profile_data["profile-1"]
    profile.clips.append(
        ClipInfo(
            stream="stream-new-cry",
            start=now,
            end=now,
            event_type="EVENT_TYPE_SERVICE_CAMERA_CRYING",
            event_label="crying",
            event_name="accounts/acct-key-1/events/evt-new-cry",
            event_start=now,
        )
    )
    await alerts.async_refresh()
    await hass.async_block_till_done()
    state = hass.states.get("event.owlet_emma_cry_detected")
    assert state.state != "unknown"
    assert state.attributes["event_type"] == "crying"
    assert state.attributes["clip_stream"] == "stream-new-cry"
    assert len(bus_events) == 1
    assert bus_events[0]["alert_type"] == "crying"

    diagnostics = await async_get_config_entry_diagnostics(hass, entry)
    assert diagnostics["alerts"]["events_status"] == "backoff"
    assert diagnostics["alerts"]["events_error"] is not None
    # The events feed stays backed off after repeated failures.
    await alerts.async_refresh()
    assert alerts.debug["events_status"] == "backoff"
