from __future__ import annotations

import json
from datetime import datetime, timezone

import pytest
from homeassistant.components.camera import CameraEntityFeature
from homeassistant.core import HomeAssistant

from custom_components.owlet_connect.const import (
    CONF_ENABLE_AYLA,
    CONF_ENABLE_CLIPS,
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
    ACCOUNT_CLIPS_URL,
    ACCOUNT_URL,
    CLIPS_RE,
    DEVICES_URL,
    EVENTS_RE,
    HLS_PLAYBACK_URL,
    IDENTITY_RE,
    INSIGHTS_RE,
    KVS_CLIP_URL,
    KVS_ENDPOINT_URL,
    KVS_HLS_URL,
    PROFILES_URL,
    SERVICES_URL,
    SLEEP_SESSIONS_RE,
    SLEEP_WINDOW_URL,
    STS_URL,
    make_test_mp4,
)
from .helpers import register_aws as _register_aws
from .helpers import register_ayla as _register_ayla
from .helpers import register_cloud as _register_cloud
from .integration_common import (
    _make_entry,
)


# ---------------------------------------------------------------------------
# Camera / video clips / full environment data
# ---------------------------------------------------------------------------
async def test_camera_and_clip_entities(hass: HomeAssistant, aioclient_mock):
    entry = _make_entry()
    entry.add_to_hass(hass)
    _register_cloud(aioclient_mock)
    _register_ayla(aioclient_mock)
    _register_aws(aioclient_mock)

    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    # Camera entity (streams the latest recorded clip)
    state = hass.states.get("camera.owlet_emma_camera")
    assert state is not None
    assert state.attributes["brand"] == "Owlet"
    assert state.attributes["model_name"] == "Owlet Camera"
    assert state.attributes["clip_count"] == 2
    assert state.attributes["clip_event"] == "crying"
    assert state.attributes["clip_stream"] == "emma-camera-stream-2"
    assert state.attributes["clip_start"].startswith("2026-12-22T10:00:00")
    assert state.attributes["clip_end"].startswith("2026-12-22T10:00:30")
    assert state.attributes["clip_name"].endswith("/clips/clip-2")
    assert state.attributes["clip_expires"].startswith("2027-01-20T10:00:30")
    # Recent clips are listed newest first.
    assert [clip["event"] for clip in state.attributes["clips"]] == ["crying", "motion"]
    assert state.attributes["clips"][1]["stream"] == "emma-camera-stream-1"

    # Latest clip sensors
    state = hass.states.get("sensor.owlet_emma_latest_camera_clip")
    assert state is not None
    assert state.state.startswith("2026-12-22T10:00:00")
    assert state.attributes["event"] == "crying"
    assert state.attributes["end"].startswith("2026-12-22T10:00:30")
    assert state.attributes["name"].endswith("/clips/clip-2")
    assert state.attributes["stream"] == "emma-camera-stream-2"

    state = hass.states.get("sensor.owlet_emma_latest_camera_clip_event")
    assert state is not None
    assert state.state == "crying"

    # The profile clips endpoint was queried with a 7-day window.
    clip_calls = [
        call
        for call in aioclient_mock.mock_calls
        if call[0].upper() == "GET"
        and call[1].path == "/v2/accounts/uid-123456/profiles/profile-1/clips"
    ]
    assert len(clip_calls) == 1
    query = dict(clip_calls[0][1].query)
    assert "startDate" in query and "endDate" in query and "timeZone" in query


async def test_camera_entity_streams_and_snapshots_latest_clip(
    hass: HomeAssistant, aioclient_mock
):
    entry = _make_entry()
    entry.add_to_hass(hass)
    _register_cloud(aioclient_mock)
    _register_ayla(aioclient_mock)
    _register_aws(aioclient_mock, clip=make_test_mp4())

    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    camera = hass.data["camera"].get_entity("camera.owlet_emma_camera")
    assert camera is not None
    assert camera.supported_features & CameraEntityFeature.STREAM

    # HLS stream URL for the latest clip (stream 2)
    source = await camera.stream_source()
    assert source == HLS_PLAYBACK_URL
    source_again = await camera.stream_source()
    assert source_again == HLS_PLAYBACK_URL

    # Still image decoded from the MP4 clip (GetClip), cached per clip.
    image = await camera.async_camera_image()
    assert image is not None
    assert image.startswith(b"\xff\xd8\xff")  # JPEG magic
    image_again = await camera.async_camera_image()
    assert image_again == image

    start = datetime(2026, 12, 22, 10, 0, tzinfo=timezone.utc).timestamp()
    endpoint_calls = [
        call for call in aioclient_mock.mock_calls if str(call[1]) == KVS_ENDPOINT_URL
    ]
    assert len(endpoint_calls) == 1
    assert json.loads(endpoint_calls[0][2]) == {
        "StreamName": "emma-camera-stream-2",
        "APIName": "GET_HLS_STREAMING_SESSION_URL",
    }
    hls_calls = [
        call for call in aioclient_mock.mock_calls if str(call[1]) == KVS_HLS_URL
    ]
    # The second stream_source() call reused the cached HLS session URL.
    assert len(hls_calls) == 1
    assert json.loads(hls_calls[0][2])["HLSFragmentSelector"] == {
        "FragmentSelectorType": "PRODUCER_TIMESTAMP",
        "TimestampRange": {"StartTimestamp": start, "EndTimestamp": start + 30},
    }
    clip_calls = [
        call for call in aioclient_mock.mock_calls if str(call[1]) == KVS_CLIP_URL
    ]
    # GetClip happened once; the second async_camera_image() used the cache.
    assert len(clip_calls) == 1
    assert json.loads(clip_calls[0][2])["StreamName"] == "emma-camera-stream-2"


async def test_camera_stream_returns_none_on_aws_error(
    hass: HomeAssistant, aioclient_mock
):
    entry = _make_entry()
    entry.add_to_hass(hass)
    _register_cloud(aioclient_mock)
    _register_ayla(aioclient_mock)
    # STS rejects the web identity token.
    aioclient_mock.post(
        STS_URL,
        status=400,
        text="<ErrorResponse><Error><Code>InvalidIdentityToken</Code></Error></ErrorResponse>",
        headers={"Content-Type": "text/xml"},
    )

    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    camera = hass.data["camera"].get_entity("camera.owlet_emma_camera")
    assert camera is not None
    assert await camera.stream_source() is None
    assert await camera.async_camera_image() is None


async def test_clips_fall_back_to_account_clip_list(
    hass: HomeAssistant, aioclient_mock
):
    entry = _make_entry(data={CONF_ENABLE_AYLA: False})
    entry.add_to_hass(hass)

    other_profile_clip = {
        **CLIPS[0],
        "name": "accounts/acct-key-1/profiles/other/clips/clip-x",
        "profile": "accounts/acct-key-1/profiles/other",
        "startTime": "2026-12-22T11:00:00+0000",
        "endTime": "2026-12-22T11:00:30+0000",
    }
    aioclient_mock.post(IDENTITY_RE, json=FIREBASE_SIGNIN)
    aioclient_mock.get(ACCOUNT_URL, json=ACCOUNT)
    aioclient_mock.get(PROFILES_URL, json={"profiles": PROFILES})
    aioclient_mock.get(SERVICES_URL, json={"services": SERVICES})
    aioclient_mock.get(DEVICES_URL, json={"devices": DEVICES})
    aioclient_mock.get(INSIGHTS_RE, json=INSIGHTS)
    aioclient_mock.get(SLEEP_WINDOW_URL, json=SLEEP_WINDOW)
    aioclient_mock.get(SLEEP_SESSIONS_RE, json=SLEEP_SESSIONS)
    aioclient_mock.get(EVENTS_RE, json={"events": []})
    aioclient_mock.get(CLIPS_RE, status=404, json={"message": "not found"})
    aioclient_mock.get(
        ACCOUNT_CLIPS_URL, json={"clips": [*CLIPS, other_profile_clip]}
    )

    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    # The account clip for another profile is filtered out.
    profile = entry.runtime_data.cloud.data.profile_data["profile-1"]
    assert [clip.name for clip in profile.clips] == [
        "accounts/acct-key-1/profiles/profile-1/clips/clip-1",
        "accounts/acct-key-1/profiles/profile-1/clips/clip-2",
    ]
    state = hass.states.get("camera.owlet_emma_camera")
    assert state is not None
    assert state.attributes["clip_count"] == 2
    assert state.attributes["clip_stream"] == "emma-camera-stream-2"


async def test_clips_can_be_disabled_in_options(hass: HomeAssistant, aioclient_mock):
    entry = _make_entry(options={CONF_ENABLE_CLIPS: False})
    entry.add_to_hass(hass)
    _register_cloud(aioclient_mock)
    _register_ayla(aioclient_mock)

    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    # No clips are fetched and no clip sensors / AWS client are created.
    assert not [
        call
        for call in aioclient_mock.mock_calls
        if call[1].path.endswith("/clips")
    ]
    assert entry.runtime_data.aws is None
    profile = entry.runtime_data.cloud.data.profile_data["profile-1"]
    assert profile.clips == []
    assert "clips" not in profile.groups
    assert hass.states.get("sensor.owlet_emma_latest_camera_clip") is None
    assert hass.states.get("sensor.owlet_emma_latest_camera_clip_event") is None
    # No clip camera entity is created when clips are disabled.
    assert hass.states.get("camera.owlet_emma_camera") is None
    assert hass.data["camera"].get_entity("camera.owlet_emma_camera") is None


async def test_no_camera_entities_without_camera_service(
    hass: HomeAssistant, aioclient_mock
):
    entry = _make_entry(data={CONF_ENABLE_AYLA: False})
    entry.add_to_hass(hass)

    sock_only_services = [SERVICES[0]]
    insights_without_camera = {
        key: value
        for key, value in INSIGHTS.items()
        if key not in ("cameraSummary", "cryReport")
    }
    aioclient_mock.post(IDENTITY_RE, json=FIREBASE_SIGNIN)
    aioclient_mock.get(ACCOUNT_URL, json=ACCOUNT)
    aioclient_mock.get(PROFILES_URL, json={"profiles": PROFILES})
    aioclient_mock.get(SERVICES_URL, json={"services": sock_only_services})
    aioclient_mock.get(DEVICES_URL, json={"devices": DEVICES})
    aioclient_mock.get(INSIGHTS_RE, json=insights_without_camera)
    aioclient_mock.get(SLEEP_WINDOW_URL, json=SLEEP_WINDOW)
    aioclient_mock.get(SLEEP_SESSIONS_RE, json=SLEEP_SESSIONS)
    aioclient_mock.get(CLIPS_RE, json={"clips": CLIPS})

    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert hass.states.get("camera.owlet_emma_camera") is None
    assert hass.states.get("sensor.owlet_emma_latest_camera_clip") is None
    assert not [
        call
        for call in aioclient_mock.mock_calls
        if call[1].path.endswith("/clips")
    ]


async def test_environment_detail_sensors_and_attributes(
    hass: HomeAssistant, aioclient_mock
):
    entry = _make_entry(data={CONF_ENABLE_AYLA: False})
    entry.add_to_hass(hass)
    _register_cloud(aioclient_mock)

    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    # Primary room sensors expose the full daily / hourly / history data.
    state = hass.states.get("sensor.owlet_emma_room_temperature_today_avg")
    assert state is not None
    assert state.attributes["history_average"] == 70.1
    assert state.attributes["weekly_average_condition"] == "IN_RANGE"
    assert state.attributes["trend"] == "AVERAGE"
    assert state.attributes["insight"] == "Stable"
    assert state.attributes["daily"] == [
        {
            "date": "2026-12-20",
            "label": "Sat",
            "min": 65.0,
            "max": 73.0,
            "avg": 69.0,
            "condition": "COOL",
        },
        {
            "date": "2026-12-21",
            "label": "Sun",
            "min": 66.0,
            "max": 74.0,
            "avg": 71.0,
            "condition": "IN_RANGE",
        },
    ]
    assert state.attributes["hourly"] == [
        {"dateTime": "2026-12-22T08:00:00+00:00", "value": 70.0},
        {"dateTime": "2026-12-22T09:00:00+00:00", "value": 71.0},
    ]

    # Weekly / history statistic sensors with their condition attributes.
    state = hass.states.get("sensor.owlet_emma_room_temperature_weekly_minimum")
    assert state is not None
    assert float(state.state) == pytest.approx(18.89, abs=0.1)
    assert state.attributes["condition"] == "COOL"
    state = hass.states.get("sensor.owlet_emma_room_temperature_weekly_maximum")
    assert state is not None
    assert float(state.state) == pytest.approx(23.33, abs=0.1)
    assert state.attributes["condition"] == "IN_RANGE"
    state = hass.states.get("sensor.owlet_emma_room_temperature_history_average")
    assert state is not None
    assert float(state.state) == pytest.approx(21.17, abs=0.1)
    assert state.attributes["condition"] == "IN_RANGE"

    state = hass.states.get("sensor.owlet_emma_room_humidity_weekly_minimum")
    assert state is not None
    assert state.state == "30.0"
    assert state.attributes["condition"] == "DRY"
    assert hass.states.get("sensor.owlet_emma_room_humidity_weekly_maximum").state == "55.0"
    assert hass.states.get("sensor.owlet_emma_room_humidity_history_average").state == "41.0"

    state = hass.states.get("sensor.owlet_emma_room_noise_weekly_minimum")
    assert state is not None
    assert state.state == "28.0"
    assert state.attributes["condition"] == "WHISPER"
    state = hass.states.get("sensor.owlet_emma_room_noise_weekly_maximum")
    assert state is not None
    assert state.attributes["condition"] == "LOUD"
    assert hass.states.get("sensor.owlet_emma_room_noise_history_average").state == "36.0"

    # Cry events list and clip count as attributes of the cry sensor.
    state = hass.states.get("sensor.owlet_emma_cry_events")
    assert state is not None
    assert state.attributes["clip_count"] == 1
    events = state.attributes["events"]
    assert len(events) == 2
    assert events[0]["start"].startswith("2026-12-21T22:00:00")
    assert events[0]["duration_seconds"] == 120
    assert events[0]["room_temp"] == 70.0
    assert events[0]["has_clip"] is True
    assert events[1]["has_clip"] is False
    assert state.attributes["room_temperature_avg"] == 70.5
    assert state.attributes["room_temperature_unit"] == "F"
    assert state.attributes["room_humidity_avg"] == 42.0
    assert state.attributes["report_date"] == "2026-12-21"
    assert state.attributes["night_window_start"] == "19:30:00"
    assert state.attributes["night_window_end"] == "07:00:00"
    # Quiet time is a native duration sensor in minutes (enabled now that cry
    # data is present).
    state = hass.states.get("sensor.owlet_emma_cry_quiet_time")
    assert state is not None
    assert state.state == "420"
    assert state.attributes["unit_of_measurement"] == "min"
    assert state.attributes["device_class"] == "duration"
