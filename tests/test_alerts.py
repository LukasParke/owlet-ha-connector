"""Tests for Owlet camera alert detections (binary sensors + bus events)."""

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
from .integration_common import _make_entry

ALERT_ENTITIES = (
    "binary_sensor.owlet_emma_cry_detected",
    "binary_sensor.owlet_emma_sound_detected",
    "binary_sensor.owlet_emma_motion_detected",
    "binary_sensor.owlet_emma_room_comfort_alert",
)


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


async def test_camera_alerts_fire_binary_sensors_and_bus_event(
    hass: HomeAssistant, aioclient_mock
):
    now = dt_util.utcnow()
    iso = now.isoformat(timespec="seconds")
    events_state: dict[str, list[dict]] = {"events": []}

    async def _events_side_effect(method, url, data):
        return AiohttpClientMockResponse(
            method=method, url=url, json={"events": events_state["events"]}
        )

    aioclient_mock.get(EVENTS_RE, side_effect=_events_side_effect)
    register_cloud(aioclient_mock)
    entry = _make_entry(data={CONF_ENABLE_AYLA: False})
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    for entity_id in ALERT_ENTITIES:
        state = hass.states.get(entity_id)
        assert state is not None, entity_id
        assert state.state == "off"
    cry_initial = hass.states.get(ALERT_ENTITIES[0])
    assert cry_initial.attributes["alert_types"] == ["crying"]
    comfort_initial = hass.states.get(ALERT_ENTITIES[3])
    assert set(comfort_initial.attributes["alert_types"]) == {
        "temperature_high",
        "temperature_low",
        "humidity_high",
        "humidity_low",
        "illuminance_high",
        "room_comfort",
    }

    bus_events: list[dict] = []
    hass.bus.async_listen(ALERT_BUS_EVENT, lambda event: bus_events.append(event.data))
    events_state["events"] = [
        _event("EVENT_TYPE_SERVICE_CAMERA_CRYING", "evt-cry-1", iso, notes="Crying detected"),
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
        _event("EVENT_TYPE_SERVICE_CAMERA_HUMIDITY_LOW", "evt-hum-1", iso),
        _event("EVENT_TYPE_PROFILE_LOW_OX_ALRT", "evt-sock-1", iso),
        {
            **_event("EVENT_TYPE_SERVICE_CAMERA_CRYING", "evt-other-1", iso),
            "profile": "accounts/acct-key-1/profiles/profile-other",
        },
    ]
    alerts = entry.runtime_data.alerts
    await alerts.async_refresh()
    await hass.async_block_till_done()

    cry_state = hass.states.get(ALERT_ENTITIES[0])
    assert cry_state.state == "on"
    assert cry_state.attributes["alert_type"] == "crying"
    assert cry_state.attributes["owlet_event_type"] == "EVENT_TYPE_SERVICE_CAMERA_CRYING"
    assert cry_state.attributes["event_name"] == "accounts/acct-key-1/events/evt-cry-1"
    assert cry_state.attributes["notes"] == "Crying detected"
    assert cry_state.attributes["last_detected_at"] == iso
    assert cry_state.attributes["source"] == "owlet_cloud"
    assert hass.states.get(ALERT_ENTITIES[1]).state == "on"
    assert hass.states.get(ALERT_ENTITIES[2]).state == "on"
    comfort_state = hass.states.get(ALERT_ENTITIES[3])
    assert comfort_state.state == "on"
    assert comfort_state.attributes["alert_type"] == "humidity_low"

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

    # Re-polling the same events does not trigger duplicates.
    await alerts.async_refresh()
    await hass.async_block_till_done()
    assert len(bus_events) == 5

    # Recorded clips merge with the feed; duplicates are ignored.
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
    cry_state = hass.states.get(ALERT_ENTITIES[0])
    assert cry_state.attributes["event_name"] == "accounts/acct-key-1/events/evt-clip-cry"
    assert cry_state.attributes["clip_stream"] == "stream-clip-new"
    assert len(bus_events) == 6
    assert bus_events[-1]["alert_type"] == "crying"

    diagnostics = await async_get_config_entry_diagnostics(hass, entry)
    assert diagnostics["alerts"]["events_status"] == "ok"
    assert diagnostics["alerts"]["events_count"] == 7
    assert "EVENT_TYPE_SERVICE_CAMERA_CRYING" in diagnostics["alerts"]["events_event_types"]
    assert diagnostics["alerts"]["events_matched"] == 5
    assert diagnostics["alerts"]["recent_alerts"][0]["alert_type"] == "crying"
    await hass.config_entries.async_unload(entry.entry_id)


async def test_initial_event_feed_is_baseline_only(
    hass: HomeAssistant, aioclient_mock
):
    """Events already present during setup do not fire detections."""
    now = dt_util.utcnow()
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
    assert hass.states.get(ALERT_ENTITIES[0]).state == "off"
    assert bus_events == []

    new_event = _event(
        "EVENT_TYPE_SERVICE_CAMERA_CRYING",
        "evt-new",
        dt_util.utcnow().isoformat(timespec="seconds"),
    )
    events_state["events"] = [old_event, new_event]
    await entry.runtime_data.alerts.async_refresh()
    await hass.async_block_till_done()
    assert hass.states.get(ALERT_ENTITIES[0]).state == "on"
    assert [event["event_name"] for event in bus_events] == [
        "accounts/acct-key-1/events/evt-new"
    ]
    await hass.config_entries.async_unload(entry.entry_id)


async def test_event_filter_falls_back_to_time_then_core(
    hass: HomeAssistant, aioclient_mock
):
    """Accounts rejecting event-type filters still receive all event types."""
    from urllib.parse import parse_qs, urlsplit

    now = dt_util.utcnow()
    iso = now.isoformat(timespec="seconds")
    state = {"filters": [], "events": []}

    async def _events_side_effect(method, url, data):
        query = parse_qs(urlsplit(str(url)).query)
        filter_value = query.get("filter", [""])[0]
        state["filters"].append(filter_value)
        if "eventType=" in filter_value and "CAMERA_CRYING" in filter_value:
            return AiohttpClientMockResponse(
                method=method, url=url, status=400, json={"message": "unknown eventType"}
            )
        return AiohttpClientMockResponse(
            method=method, url=url, json={"events": state["events"]}
        )

    aioclient_mock.get(EVENTS_RE, side_effect=_events_side_effect)
    register_cloud(aioclient_mock)
    entry = _make_entry(data={CONF_ENABLE_AYLA: False})
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    alerts = entry.runtime_data.alerts
    # full filter rejected -> time-only filter succeeds (all event types).
    assert alerts.debug["events_filter_mode"] == "time"
    assert alerts.debug["events_status"] == "ok"
    assert any("EVENT_TYPE_SERVICE_CAMERA_CRYING" in f for f in state["filters"])
    assert any(
        f.startswith("(startTime >=") and "eventType=" not in f
        for f in state["filters"]
    )

    # A crying event now comes through even though the specific filter failed.
    state["events"] = [
        _event("EVENT_TYPE_SERVICE_CAMERA_CRYING", "evt-cry-time-filter", iso)
    ]
    await alerts.async_refresh()
    await hass.async_block_till_done()
    assert hass.states.get(ALERT_ENTITIES[0]).state == "on"
    assert alerts.debug["events_filter_mode"] == "time"
    count = len(state["filters"])
    await alerts.async_refresh()
    assert all("CAMERA_CRYING" not in f for f in state["filters"][count:])
    await hass.config_entries.async_unload(entry.entry_id)


async def test_event_filter_falls_back_to_core_when_time_rejected(
    hass: HomeAssistant, aioclient_mock
):
    """If time-only filters are rejected too, core sound/motion still works."""
    from urllib.parse import parse_qs, urlsplit

    now = dt_util.utcnow()
    iso = now.isoformat(timespec="seconds")
    state = {"events": []}

    async def _events_side_effect(method, url, data):
        query = parse_qs(urlsplit(str(url)).query)
        filter_value = query.get("filter", [""])[0]
        if "eventType=" not in filter_value or "CAMERA_CRYING" in filter_value:
            return AiohttpClientMockResponse(
                method=method, url=url, status=400, json={"message": "bad filter"}
            )
        return AiohttpClientMockResponse(
            method=method, url=url, json={"events": state["events"]}
        )

    aioclient_mock.get(EVENTS_RE, side_effect=_events_side_effect)
    register_cloud(aioclient_mock)
    entry = _make_entry(data={CONF_ENABLE_AYLA: False})
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    alerts = entry.runtime_data.alerts
    assert alerts.debug["events_filter_mode"] == "core"
    state["events"] = [_event("EVENT_TYPE_SERVICE_CAMERA_SOUND", "evt-sound-core", iso)]
    await alerts.async_refresh()
    await hass.async_block_till_done()
    assert hass.states.get(ALERT_ENTITIES[1]).state == "on"
    await hass.config_entries.async_unload(entry.entry_id)


async def test_clip_and_cry_report_alerts_when_event_feed_fails(
    hass: HomeAssistant, aioclient_mock
):
    """Clips and finalized cry reports still produce alerts when /events fails."""
    aioclient_mock.get(EVENTS_RE, status=500, json={"message": "feed unavailable"})
    register_cloud(aioclient_mock)
    entry = _make_entry(data={CONF_ENABLE_AYLA: False})
    entry.add_to_hass(hass)
    bus_events: list[dict] = []
    hass.bus.async_listen(ALERT_BUS_EVENT, lambda event: bus_events.append(event.data))
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    alerts = entry.runtime_data.alerts
    assert bus_events == []
    assert alerts.debug["events_status"] == "error"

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
    state = hass.states.get(ALERT_ENTITIES[0])
    assert state.state == "on"
    assert state.attributes["alert_type"] == "crying"
    assert state.attributes["clip_stream"] == "stream-new-cry"
    assert [event["alert_type"] for event in bus_events] == ["crying"]

    # A new cry-report event also feeds the same alert category.
    report_start = now + timedelta(minutes=5)
    profile.metrics["cry_events"] = [
        {
            "start": report_start.isoformat(),
            "end": (report_start + timedelta(minutes=2)).isoformat(),
            "duration_seconds": 120,
            "has_clip": False,
        }
    ]
    await alerts.async_refresh()
    await hass.async_block_till_done()
    assert len(bus_events) == 2
    assert bus_events[-1]["alert_type"] == "crying"
    assert bus_events[-1]["source"] == "owlet_cloud"

    diagnostics = await async_get_config_entry_diagnostics(hass, entry)
    assert diagnostics["alerts"]["events_status"] == "backoff"
    assert diagnostics["alerts"]["events_error"] is not None
    assert diagnostics["alerts"]["report_events_seen"] == 1
    await hass.config_entries.async_unload(entry.entry_id)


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


def test_cloud_event_classification_handles_variants_and_rejects_sock_alerts():
    from custom_components.owlet_connect.alerts import (
        _alert_from_clip,
        _alert_from_cloud_event,
    )

    profile = "accounts/acct/profiles/profile-1"
    # Unknown camera event variant with the same keywords is classified.
    alert = _alert_from_cloud_event(
        {
            "name": "accounts/acct/events/evt-cry-variant",
            "profile": profile,
            "eventType": "EVENT_TYPE_CAMERA_CRYING_V2",
            "startTime": "2026-12-24T02:00:00+00:00",
        },
        {"profile-1"},
    )
    assert alert is not None and alert.kind == "crying"

    # Camera event without a profile resolves on a single-camera account.
    alert = _alert_from_cloud_event(
        {
            "eventType": "SOME_FUTURE_CAMERA_EVENT",
            "notes": "Sound detected in nursery",
            "startTime": "2026-12-24T02:01:00+00:00",
        },
        {"profile-1"},
    )
    assert alert is not None
    assert alert.kind == "sound"
    assert alert.profile_id == "profile-1"

    # Sock/profile alerts (with crying-related notes) are ignored.
    assert (
        _alert_from_cloud_event(
            {
                "name": "accounts/acct/events/evt-sock",
                "profile": profile,
                "eventType": "EVENT_TYPE_PROFILE_LOW_OX_ALRT",
                "notes": "Crying or moving naturally affecting readings",
                "startTime": "2026-12-24T02:02:00+00:00",
            },
            {"profile-1"},
        )
        is None
    )

    # Unknown clip event variants with camera keywords work too.
    clip = ClipInfo(
        stream="stream-1",
        start=datetime(2026, 12, 24, 2, 0, tzinfo=timezone.utc),
        end=datetime(2026, 12, 24, 2, 0, tzinfo=timezone.utc),
        event_type="EVENT_TYPE_CAMERA_CRY_V2",
        event_label=None,
    )
    clip_alert = _alert_from_clip("profile-1", clip)
    assert clip_alert is not None and clip_alert.kind == "crying"


async def test_event_filter_keeps_probing_when_time_filter_returns_empty(
    hass: HomeAssistant, aioclient_mock
):
    """A time-only filter accepted with zero events must not hide later events."""
    from urllib.parse import parse_qs, urlsplit

    now = dt_util.utcnow()
    iso = now.isoformat(timespec="seconds")
    state: dict[str, object] = {"filters": [], "events": []}

    async def _events_side_effect(method, url, data):
        query = parse_qs(urlsplit(str(url)).query)
        filter_value = query.get("filter", [""])[0]
        state["filters"].append(filter_value)
        if "CAMERA_CRYING" in filter_value:
            return AiohttpClientMockResponse(
                method=method, url=url, status=400, json={"message": "unknown eventType"}
            )
        if "eventType=" not in filter_value:
            # Live accounts accept the time-only filter but return no events.
            return AiohttpClientMockResponse(
                method=method, url=url, json={"events": []}
            )
        return AiohttpClientMockResponse(
            method=method, url=url, json={"events": state["events"]}
        )

    aioclient_mock.get(EVENTS_RE, side_effect=_events_side_effect)
    register_cloud(aioclient_mock)
    entry = _make_entry(data={CONF_ENABLE_AYLA: False})
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    alerts = entry.runtime_data.alerts

    # Setup probed all modes; none had events yet, so no mode is sticky.
    assert alerts._filter_mode is None
    assert alerts.debug["events_filter_mode"] == "time"

    state["events"] = [
        _event("EVENT_TYPE_SERVICE_CAMERA_SOUND", "evt-sound-probe", iso)
    ]
    await alerts.async_refresh()
    await hass.async_block_till_done()
    assert alerts._filter_mode == "core"
    assert alerts.debug["events_filter_mode"] == "core"
    assert hass.states.get(ALERT_ENTITIES[1]).state == "on"

    # Once a productive mode is found, polls stick to it (single request).
    count = len(state["filters"])
    await alerts.async_refresh()
    assert len(state["filters"]) == count + 1
    assert "eventType=" in str(state["filters"][-1])
    assert "CAMERA_CRYING" not in str(state["filters"][-1])
    await hass.config_entries.async_unload(entry.entry_id)
