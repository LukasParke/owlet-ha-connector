"""Home Assistant integration tests for Owlet Connect (config flow, setup, entities)."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

import pytest
from homeassistant import config_entries
from homeassistant.components.camera import CameraEntityFeature
from homeassistant.const import CONF_PASSWORD, UnitOfTemperature
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.owlet_connect.const import (
    CONF_CLOUD_INTERVAL,
    CONF_ENABLE_AYLA,
    CONF_ENABLE_CLIPS,
    CONF_LIVE_INTERVAL,
    CONF_REGION,
    DOMAIN,
)
from custom_components.owlet_connect.diagnostics import (
    async_get_config_entry_diagnostics,
)

from .conftest import (
    ACCOUNT,
    AYLA_DEVICES_V2,
    AYLA_PROPERTIES_V2,
    AYLA_TOKEN,
    CLIPS,
    DEVICES,
    FIREBASE_SIGNIN,
    INSIGHTS,
    PROFILES,
    SERVICES,
    SLEEP_SESSIONS,
    SLEEP_WINDOW,
    VITALS,
)
from .helpers import (
    ACCOUNT_CLIPS_URL,
    ACCOUNT_URL,
    AYLA_ACTIVATE_RE,
    AYLA_DEVICES_URL,
    CLIPS_RE,
    DEVICES_URL,
    HLS_PLAYBACK_URL,
    IDENTITY_RE,
    INSIGHTS_RE,
    KVS_CLIP_URL,
    KVS_ENDPOINT_URL,
    KVS_HLS_URL,
    MINI_URL,
    PROFILES_URL,
    PROD,
    SERVICES_URL,
    SLEEP_SESSIONS_RE,
    SLEEP_WINDOW_URL,
    STS_URL,
    TOKEN_SIGN_IN_URL,
    make_test_mp4,
    register_aws as _register_aws,
    register_ayla as _register_ayla,
    register_cloud as _register_cloud,
    sequence,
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
    return MockConfigEntry(
        domain=DOMAIN,
        title="Owlet (test@example.com)",
        data=data,
        unique_id="prod:test@example.com",
        **kwargs,
    )


# ---------------------------------------------------------------------------
# Config flow
# ---------------------------------------------------------------------------
async def test_config_flow_creates_entry(hass: HomeAssistant, aioclient_mock):
    _register_cloud(aioclient_mock)
    _register_ayla(aioclient_mock)

    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"
    assert "email" in result["data_schema"].schema

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input=USER_INPUT
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "Owlet (test@example.com)"
    assert result["data"] == USER_INPUT
    entry = result["result"]
    assert entry.unique_id == "prod:test@example.com"
    assert entry.state is config_entries.ConfigEntryState.LOADED


async def test_config_flow_invalid_auth(hass: HomeAssistant, aioclient_mock):
    aioclient_mock.post(
        IDENTITY_RE,
        status=400,
        json={"error": {"message": "INVALID_LOGIN_CREDENTIALS"}},
    )
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input=USER_INPUT
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "invalid_auth"}


async def test_config_flow_account_not_found(hass: HomeAssistant, aioclient_mock):
    aioclient_mock.post(IDENTITY_RE, json=FIREBASE_SIGNIN)
    aioclient_mock.get(ACCOUNT_URL, status=404, json={"message": "not found"})
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input=USER_INPUT
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "account_not_found"}


async def test_config_flow_cannot_connect(hass: HomeAssistant, aioclient_mock):
    aioclient_mock.post(IDENTITY_RE, status=503, json={"error": {"message": "BACKEND"}})
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input=USER_INPUT
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "cannot_connect"}


async def test_config_flow_already_configured(hass: HomeAssistant, aioclient_mock):
    entry = _make_entry()
    entry.add_to_hass(hass)
    _register_cloud(aioclient_mock)
    _register_ayla(aioclient_mock)
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input=USER_INPUT
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


# ---------------------------------------------------------------------------
# Setup and entities
# ---------------------------------------------------------------------------
async def test_setup_entry_creates_cloud_and_sock_entities(hass: HomeAssistant, aioclient_mock):
    entry = _make_entry()
    entry.add_to_hass(hass)

    _register_cloud(aioclient_mock)
    _register_ayla(aioclient_mock)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert entry.state is config_entries.ConfigEntryState.LOADED

    # ----- Cloud sensors (profile device "Owlet Emma") -----
    state = hass.states.get("sensor.owlet_emma_total_sleep")
    assert state is not None
    assert state.state == "612"
    assert state.attributes["unit_of_measurement"] == "min"

    state = hass.states.get("sensor.owlet_emma_sleep_grade")
    assert state is not None
    assert state.state == "RESTFUL"

    state = hass.states.get("sensor.owlet_emma_night_wakings")
    assert state is not None
    assert state.state == "3"

    state = hass.states.get("sensor.owlet_emma_deep_sleep")
    assert state is not None
    assert state.state == "287"

    state = hass.states.get("sensor.owlet_emma_night_sleep_7_night_average")
    assert state is not None
    assert state.state == "600"

    state = hass.states.get("sensor.owlet_emma_sock_wearing_score")
    assert state is not None
    assert state.state == "92"

    # Environment (native °F, converted by HA to the test unit system)
    state = hass.states.get("sensor.owlet_emma_room_temperature")
    assert state is not None
    assert float(state.state) == pytest.approx(21.67, abs=0.1)
    assert state.attributes["condition"] == "IN_RANGE"
    assert state.attributes["weekly_min"] == 66.0

    state = hass.states.get("sensor.owlet_emma_room_humidity")
    assert state is not None
    assert state.state == "43.0"

    state = hass.states.get("sensor.owlet_emma_room_noise")
    assert state is not None
    assert state.state == "38.0"

    state = hass.states.get("sensor.owlet_emma_cry_events")
    assert state is not None
    assert state.state == "2"

    state = hass.states.get("sensor.owlet_emma_predicted_sleep_window_start")
    assert state is not None
    assert state.state == "19:45:00"

    state = hass.states.get("sensor.owlet_emma_last_sleep_duration")
    assert state is not None
    assert state.state == "630"

    state = hass.states.get("sensor.owlet_emma_last_sleep_type")
    assert state is not None
    assert state.state == "NIGHT"

    state = hass.states.get("sensor.owlet_emma_last_sleep_start")
    assert state is not None
    # 2026-12-21T20:15:00-05:00 == 2026-12-22T01:15:00+00:00
    assert state.state.startswith("2026-12-22T01:15:00")

    state = hass.states.get("binary_sensor.owlet_emma_sleep_in_progress")
    assert state is not None
    assert state.state == "on"

    # ----- Live sock sensors (Ayla device "Owlet Smart Sock 3") -----
    state = hass.states.get("sensor.owlet_smart_sock_3_oxygen_saturation")
    assert state is not None
    assert state.state == "98"
    assert state.attributes["unit_of_measurement"] == "%"

    state = hass.states.get("sensor.owlet_smart_sock_3_heart_rate")
    assert state is not None
    assert state.state == "120"

    state = hass.states.get("sensor.owlet_smart_sock_3_oxygen_10_minute_average")
    assert state is not None
    assert state.state == "97"

    state = hass.states.get("sensor.owlet_smart_sock_3_skin_temperature")
    assert state is not None
    assert state.state == "33"
    assert state.attributes["unit_of_measurement"] == "°C"

    state = hass.states.get("sensor.owlet_smart_sock_3_last_reading")
    assert state is not None
    assert state.state.startswith("2026-12-22T10:00:00")

    state = hass.states.get("sensor.owlet_smart_sock_3_sock_battery")
    assert state is not None
    assert state.state == "85"

    state = hass.states.get("sensor.owlet_smart_sock_3_sleep_state")
    assert state is not None
    assert state.state == "light_sleep"
    assert state.attributes["code"] == 8

    state = hass.states.get("sensor.owlet_smart_sock_3_body_position")
    assert state is not None
    assert state.state == "0"
    assert state.attributes["label"] == "on_back"

    # Binary sensors
    state = hass.states.get("binary_sensor.owlet_smart_sock_3_connected")
    assert state is not None
    assert state.state == "on"

    state = hass.states.get("binary_sensor.owlet_smart_sock_3_base_station_on")
    assert state is not None
    assert state.state == "on"

    state = hass.states.get("binary_sensor.owlet_smart_sock_3_awake")
    assert state is not None
    assert state.state == "off"

    state = hass.states.get("switch.owlet_smart_sock_3_base_station")
    assert state is not None
    assert state.state == "on"

    # alrt == 16 -> sensor disconnected only
    state = hass.states.get("binary_sensor.owlet_smart_sock_3_sensor_disconnected_alarm")
    assert state is not None
    assert state.state == "on"

    state = hass.states.get("binary_sensor.owlet_smart_sock_3_low_oxygen_alarm")
    assert state is not None
    assert state.state == "off"

    state = hass.states.get("binary_sensor.owlet_smart_sock_3_red_alarm_any")
    assert state is not None
    assert state.state == "off"


async def test_red_alarms_are_decoded(hass: HomeAssistant, aioclient_mock):
    entry = _make_entry()
    entry.add_to_hass(hass)
    vitals = {**VITALS, "alrt": 1 | 4}  # low oxygen + low heart rate (+ any red)

    _register_cloud(aioclient_mock)
    _register_ayla(aioclient_mock, vitals=vitals)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert hass.states.get("binary_sensor.owlet_smart_sock_3_low_oxygen_alarm").state == "on"
    assert hass.states.get("binary_sensor.owlet_smart_sock_3_low_heart_rate_alarm").state == "on"
    assert hass.states.get("binary_sensor.owlet_smart_sock_3_red_alarm_any").state == "on"
    assert hass.states.get("binary_sensor.owlet_smart_sock_3_high_oxygen_alarm").state == "off"
    assert hass.states.get("binary_sensor.owlet_smart_sock_3_sensor_disconnected_alarm").state == "off"


async def test_setup_survives_ayla_outage(hass: HomeAssistant, aioclient_mock):
    entry = _make_entry()
    entry.add_to_hass(hass)

    _register_cloud(aioclient_mock)
    aioclient_mock.get(MINI_URL, status=500, json={"error": "boom"})
    aioclient_mock.post(TOKEN_SIGN_IN_URL, status=500, json={"error": "boom"})

    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert entry.state is config_entries.ConfigEntryState.LOADED
    state = hass.states.get("sensor.owlet_emma_total_sleep")
    assert state is not None
    assert state.state == "612"
    # No sock entities yet (Ayla unavailable), but the cloud ones exist.
    assert hass.states.get("sensor.owlet_smart_sock_3_oxygen_saturation") is None


async def test_entry_without_ayla_creates_only_cloud_entities(hass: HomeAssistant, aioclient_mock):
    entry = _make_entry(data={CONF_ENABLE_AYLA: False})
    entry.add_to_hass(hass)

    _register_cloud(aioclient_mock)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert entry.state is config_entries.ConfigEntryState.LOADED
    assert hass.states.get("sensor.owlet_emma_total_sleep").state == "612"
    assert hass.states.get("sensor.owlet_smart_sock_3_oxygen_saturation") is None


async def test_options_flow_disables_ayla_and_reloads(hass: HomeAssistant, aioclient_mock):
    entry = _make_entry()
    entry.add_to_hass(hass)

    _register_cloud(aioclient_mock)
    _register_ayla(aioclient_mock)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert hass.states.get("sensor.owlet_smart_sock_3_oxygen_saturation") is not None

    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "init"

    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        user_input={
            CONF_ENABLE_AYLA: False,
            CONF_ENABLE_CLIPS: True,
            CONF_LIVE_INTERVAL: 45,
            CONF_CLOUD_INTERVAL: 600,
        },
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert entry.options == {
        CONF_ENABLE_AYLA: False,
        CONF_ENABLE_CLIPS: True,
        CONF_LIVE_INTERVAL: 45,
        CONF_CLOUD_INTERVAL: 600,
    }
    assert entry.state is config_entries.ConfigEntryState.LOADED
    # Reloaded without Ayla: sock entities are no longer provided (HA restores
    # their registry entries as unavailable), cloud entities remain.
    sock_state = hass.states.get("sensor.owlet_smart_sock_3_oxygen_saturation")
    assert sock_state is None or sock_state.state == "unavailable"
    assert hass.states.get("sensor.owlet_emma_total_sleep").state == "612"


async def test_reauth_flow_updates_password(hass: HomeAssistant, aioclient_mock):
    entry = _make_entry(data={"password": "old-password"})
    entry.add_to_hass(hass)

    _register_cloud(aioclient_mock)
    _register_ayla(aioclient_mock)

    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={
            "source": config_entries.SOURCE_REAUTH,
            "entry_id": entry.entry_id,
        },
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reauth_confirm"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input={"password": "new-password"}
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert entry.data["password"] == "new-password"
    assert entry.state is config_entries.ConfigEntryState.LOADED


async def test_setup_raises_reauth_on_bad_password(hass: HomeAssistant, aioclient_mock):
    entry = _make_entry(data={"password": "wrong-password"})
    entry.add_to_hass(hass)

    aioclient_mock.post(
        IDENTITY_RE,
        status=400,
        json={"error": {"message": "INVALID_LOGIN_CREDENTIALS"}},
    )
    assert not await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    # HA starts a reauth flow when the entry fails with ConfigEntryAuthFailed.
    flows = hass.config_entries.flow.async_progress()
    assert any(flow["context"]["source"] == config_entries.SOURCE_REAUTH for flow in flows)


async def test_diagnostics_redacts_secrets(hass: HomeAssistant, aioclient_mock):
    entry = _make_entry()
    entry.add_to_hass(hass)

    _register_cloud(aioclient_mock)
    _register_ayla(aioclient_mock)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    diagnostics = await async_get_config_entry_diagnostics(hass, entry)

    assert diagnostics["entry"]["data"]["password"] == "**REDACTED**"
    assert diagnostics["entry"]["data"]["email"] == "**REDACTED**"
    assert diagnostics["entry"]["data"]["region"] == "prod"
    assert diagnostics["cloud"]["account_id"] == "uid-123456"
    cloud_profile = diagnostics["cloud"]["profiles"][0]
    assert cloud_profile["id"] == "profile-1"
    assert cloud_profile["metrics"]["total_sleep_minutes"] == 612
    assert cloud_profile["metrics"]["env_temperature_avg"] == 71.0
    assert cloud_profile["debug"]["insights"] == "ok"
    assert cloud_profile["debug"]["insights_keys"][:1] == ["cameraSummary"]
    assert cloud_profile["debug"]["sleep_window"] == "ok"
    assert cloud_profile["debug"]["sleep_sessions"] == "ok (2 day(s))"
    assert cloud_profile["debug"]["clips_profile"] == "ok (2 clip(s))"
    assert diagnostics["entry"]["enable_clips_effective"] is True
    assert cloud_profile["clips_source"] == "profile"
    assert cloud_profile["raw_insights"]["cameraSummary"]["temperatureUnit"] == "F"
    assert len(cloud_profile["raw_clips"]) == 2
    assert diagnostics["aws"]["enabled"] is True
    ayla_entry = diagnostics["ayla"][0]
    assert ayla_entry["dsn"] == "A1B2C3D4"
    assert ayla_entry["vitals"]["ox"] == 98


async def test_base_station_switch_sends_command(hass: HomeAssistant, aioclient_mock):
    entry = _make_entry()
    entry.add_to_hass(hass)
    _register_cloud(aioclient_mock)
    _register_ayla(aioclient_mock)

    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    state = hass.states.get("switch.owlet_smart_sock_3_base_station")
    assert state is not None
    assert state.state == "on"

    await hass.services.async_call(
        "switch",
        "turn_off",
        {"entity_id": "switch.owlet_smart_sock_3_base_station"},
        blocking=True,
    )
    await hass.async_block_till_done()

    cmd_calls = [
        call
        for call in aioclient_mock.mock_calls
        if call[0].upper() == "POST"
        and call[1].path.endswith("/properties/BASE_STATION_ON_CMD/datapoints.json")
    ]
    assert len(cmd_calls) == 1
    _, _url, data, _headers = cmd_calls[0]
    payload = json.loads(data["datapoint"]["value"])
    assert payload["val"] == "false"
    assert isinstance(payload["ts"], int)

    # APP_ACTIVE is posted before sending the command.
    activate_calls = [
        call
        for call in aioclient_mock.mock_calls
        if call[0].upper() == "POST"
        and call[1].path.endswith("/properties/APP_ACTIVE/datapoints.json")
    ]
    assert activate_calls

    state = hass.states.get("switch.owlet_smart_sock_3_base_station")
    assert state is not None
    assert state.state == "off"


async def test_cloud_entities_appear_when_new_groups_show_up(
    hass: HomeAssistant, aioclient_mock
):
    entry = _make_entry(data={CONF_ENABLE_AYLA: False})
    entry.add_to_hass(hass)
    base_insights = {
        key: value
        for key, value in INSIGHTS.items()
        if key not in ("cameraSummary", "cryReport")
    }

    aioclient_mock.post(IDENTITY_RE, json=FIREBASE_SIGNIN)
    aioclient_mock.get(ACCOUNT_URL, json=ACCOUNT)
    aioclient_mock.get(PROFILES_URL, json={"profiles": PROFILES})
    aioclient_mock.get(SERVICES_URL, json={"services": SERVICES})
    aioclient_mock.get(DEVICES_URL, json={"devices": DEVICES})
    aioclient_mock.get(
        INSIGHTS_RE,
        side_effect=sequence({"json": base_insights}, {"json": INSIGHTS}),
    )
    aioclient_mock.get(SLEEP_WINDOW_URL, json=SLEEP_WINDOW)
    aioclient_mock.get(SLEEP_SESSIONS_RE, json=SLEEP_SESSIONS)
    aioclient_mock.get(CLIPS_RE, json={"clips": CLIPS})

    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    # First insights response had no cameraSummary / cryReport.
    assert hass.states.get("sensor.owlet_emma_total_sleep").state == "612"
    assert hass.states.get("sensor.owlet_emma_room_temperature") is None
    assert hass.states.get("sensor.owlet_emma_cry_events") is None

    # Next poll returns the full insights payload; the previously missing
    # sensor groups are added without reloading the entry.
    await entry.runtime_data.cloud.async_refresh()
    await hass.async_block_till_done()

    state = hass.states.get("sensor.owlet_emma_room_temperature")
    assert state is not None
    assert float(state.state) == pytest.approx(21.67, abs=0.1)
    state = hass.states.get("sensor.owlet_emma_cry_events")
    assert state is not None
    assert state.state == "2"


async def test_v2_sock_is_supported(hass: HomeAssistant, aioclient_mock):
    entry = _make_entry()
    entry.add_to_hass(hass)
    _register_cloud(aioclient_mock)
    aioclient_mock.get(MINI_URL, json={"mini_token": "mini-token-1"})
    aioclient_mock.post(TOKEN_SIGN_IN_URL, json=AYLA_TOKEN)
    aioclient_mock.get(AYLA_DEVICES_URL, json=AYLA_DEVICES_V2)
    aioclient_mock.post(AYLA_ACTIVATE_RE, json={"datapoint": {"value": 1}})
    aioclient_mock.get(
        f"{ADS}/apiv1/dsns/V2SOCK01/properties.json", json=AYLA_PROPERTIES_V2
    )

    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    state = hass.states.get("sensor.owlet_smart_sock_2_oxygen_saturation")
    assert state is not None
    assert state.state == "97"
    assert hass.states.get("sensor.owlet_smart_sock_2_heart_rate").state == "118"
    assert hass.states.get("sensor.owlet_smart_sock_2_sock_battery").state == "64"
    # Smart Sock 2 has no skin temperature / sleep state properties; those
    # entities exist but stay unknown.
    skin_state = hass.states.get("sensor.owlet_smart_sock_2_skin_temperature")
    assert skin_state is None or skin_state.state == "unknown"
    state = hass.states.get("binary_sensor.owlet_smart_sock_2_low_heart_rate_alarm")
    assert state is not None
    assert state.state == "on"
    state = hass.states.get("binary_sensor.owlet_smart_sock_2_low_oxygen_alarm")
    assert state is not None
    assert state.state == "off"
    assert hass.states.get("switch.owlet_smart_sock_2_base_station") is not None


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
    state = hass.states.get("sensor.owlet_emma_room_temperature")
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
    assert events[0]["duration"] == 120
    assert events[0]["room_temp"] == 70.0
    assert events[0]["has_clip"] is True
    assert events[1]["has_clip"] is False
    assert state.attributes["room_temperature_avg"] == 70.5
    assert state.attributes["room_humidity_avg"] == 42.0
    assert state.attributes["report_date"] == "2026-12-21"
    assert state.attributes["night_window_start"] == "19:30:00"
    assert state.attributes["night_window_end"] == "07:00:00"


async def test_reconfigure_flow_updates_password(hass: HomeAssistant, aioclient_mock):
    entry = _make_entry(data={"password": "old-password"})
    entry.add_to_hass(hass)
    _register_cloud(aioclient_mock)
    _register_ayla(aioclient_mock)

    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={
            "source": config_entries.SOURCE_RECONFIGURE,
            "entry_id": entry.entry_id,
        },
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reconfigure"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input={CONF_REGION: "prod", CONF_PASSWORD: "new-password"},
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    assert entry.data["password"] == "new-password"
    assert entry.data[CONF_REGION] == "prod"
    assert entry.state is config_entries.ConfigEntryState.LOADED


async def test_reconfigure_flow_rejects_bad_password(
    hass: HomeAssistant, aioclient_mock
):
    entry = _make_entry()
    entry.add_to_hass(hass)
    aioclient_mock.post(
        IDENTITY_RE,
        status=400,
        json={"error": {"message": "INVALID_LOGIN_CREDENTIALS"}},
    )

    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={
            "source": config_entries.SOURCE_RECONFIGURE,
            "entry_id": entry.entry_id,
        },
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        user_input={CONF_REGION: "prod", CONF_PASSWORD: "wrong"},
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "invalid_auth"}


# ---------------------------------------------------------------------------
# v0.3.1: insights parameter fix + clip fallbacks + diagnostics detail
# ---------------------------------------------------------------------------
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
    if clips is _DEFAULT:
        aioclient_mock.get(CLIPS_RE, json={"clips": CLIPS})
    elif clips is not None:
        aioclient_mock.get(CLIPS_RE, json={"clips": clips})


async def test_insights_sends_enum_temperature_unit_and_retries_reduced(
    hass: HomeAssistant, aioclient_mock
):
    entry = _make_entry(data={CONF_ENABLE_AYLA: False})
    entry.add_to_hass(hass)
    _register_cloud_manual(aioclient_mock, insights=None, clips=CLIPS)
    aioclient_mock.get(
        INSIGHTS_RE,
        side_effect=sequence({"status": 400, "json": {"message": "Bad Request"}}, {"json": INSIGHTS}),
    )

    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    # The reduced request succeeded and all groups (incl. camera/cry) exist.
    state = hass.states.get("sensor.owlet_emma_room_temperature")
    assert state is not None
    assert state.state != "unknown"
    assert hass.states.get("sensor.owlet_emma_total_sleep").state == "612"

    insights_calls = [
        call for call in aioclient_mock.mock_calls if call[1].path.endswith("/insights")
    ]
    assert len(insights_calls) == 2
    first_query = dict(insights_calls[0][1].query)
    second_query = dict(insights_calls[1][1].query)
    # The API rejects requests without Accept-Language.
    assert insights_calls[0][3]["Accept-Language"] == "en-US,en;q=0.9"
    assert insights_calls[1][3]["Accept-Language"] == "en-US,en;q=0.9"
    # The API expects the enum name (CELSIUS / FAHRENHEIT), never C / F.
    expected_unit = (
        "CELSIUS"
        if hass.config.units.temperature_unit == UnitOfTemperature.CELSIUS
        else "FAHRENHEIT"
    )
    assert first_query["temperatureUnit"] == expected_unit
    assert first_query["morningReportDates"] == "false"
    assert first_query["sleepSummary"] == "true"
    assert first_query["cryReports"] == "true"
    assert "morningReportStartDate" in first_query
    assert second_query["temperatureUnit"] == expected_unit
    assert second_query["morningReportDates"] == "false"
    assert "sleepSummary" not in second_query
    assert "cryReports" not in second_query
    assert "morningReportStartDate" not in second_query

    profile = entry.runtime_data.cloud.data.profile_data["profile-1"]
    assert profile.debug["insights"] == "ok_reduced"
    assert "400" in profile.debug["insights_first_error"]
    assert "reduced_error" not in profile.debug
    assert "cameraSummary" in profile.debug["insights_keys"]

    diagnostics = await async_get_config_entry_diagnostics(hass, entry)
    diag_profile = diagnostics["cloud"]["profiles"][0]
    assert diag_profile["raw_insights"]["cameraSummary"]["environmentInsight"] == "Comfy room"
    assert diag_profile["debug"]["insights"] == "ok_reduced"


async def test_clips_fall_back_to_account_when_profile_list_is_empty(
    hass: HomeAssistant, aioclient_mock
):
    entry = _make_entry(data={CONF_ENABLE_AYLA: False})
    entry.add_to_hass(hass)

    other_profile_clip = {
        **CLIPS[0],
        "name": "accounts/acct-key-1/profiles/other/clips/clip-x",
        "profile": "accounts/acct-key-1/profiles/other",
    }
    _register_cloud_manual(aioclient_mock, clips=[])
    aioclient_mock.get(
        ACCOUNT_CLIPS_URL, json={"clips": [*CLIPS, other_profile_clip]}
    )

    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    profile = entry.runtime_data.cloud.data.profile_data["profile-1"]
    assert len(profile.clips) == 2
    assert profile.debug["clips_profile"] == "ok (0 clip(s))"
    assert profile.debug["clips_account"] == "ok (3 total, 2 for profile)"
    assert profile.debug["clips_source"] == "account"
    assert profile.raw["clips_source"] == "account"
    assert entry.runtime_data.cloud.data.profile_data["profile-1"].metrics["clip_count"] == 2

    state = hass.states.get("camera.owlet_emma_camera")
    assert state is not None
    assert state.attributes["clip_count"] == 2
    assert state.attributes["clip_event"] == "crying"
    assert "clips_status" not in state.attributes


async def test_clips_fall_back_to_single_day_queries(
    hass: HomeAssistant, aioclient_mock
):
    entry = _make_entry(data={CONF_ENABLE_AYLA: False})
    entry.add_to_hass(hass)
    today = dt_util.now().date()
    time_zone = hass.config.time_zone

    # Today's single-day query works (registered first: first match wins),
    # while the 7-day range / account list / other days fail.
    aioclient_mock.get(
        f"{PROD}/v2/accounts/uid-123456/profiles/profile-1/clips",
        params={
            "startDate": today.isoformat(),
            "endDate": (today + timedelta(days=1)).isoformat(),
            "timeZone": time_zone,
        },
        json={"clips": CLIPS},
    )
    aioclient_mock.get(CLIPS_RE, status=400, json={"message": "range too large"})
    _register_cloud_manual(aioclient_mock, clips=None)
    aioclient_mock.get(
        ACCOUNT_CLIPS_URL, status=500, json={"message": "server error"}
    )

    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    profile = entry.runtime_data.cloud.data.profile_data["profile-1"]
    assert len(profile.clips) == 2
    assert profile.debug["clips_profile"].startswith("error HTTP 400")
    assert profile.debug["clips_account"].startswith("error HTTP 500")
    assert profile.debug["clips_today"] == "ok (2 clip(s))"
    assert profile.debug["clips_source"] == "daily"
    assert profile.metrics["clip_count"] == 2
    assert profile.metrics["latest_clip_event"] == "crying"
    # The remaining days were probed too (single-day requests) and failed
    # with 400; they are recorded in the debug info.
    assert any(key.startswith("clips_day_") for key in profile.debug)


async def test_camera_exposes_clip_status_when_no_clips(
    hass: HomeAssistant, aioclient_mock
):
    entry = _make_entry(data={CONF_ENABLE_AYLA: False})
    entry.add_to_hass(hass)
    _register_cloud_manual(aioclient_mock, clips=[])
    aioclient_mock.get(ACCOUNT_CLIPS_URL, json={"clips": []})

    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    state = hass.states.get("camera.owlet_emma_camera")
    assert state is not None
    assert state.attributes["clip_count"] == 0
    assert state.attributes["clips"] == []
    assert state.attributes["clips_status"]["clips_profile"] == "ok (0 clip(s))"
    assert state.attributes["clips_status"]["clips_account"] == "ok (0 total, 0 for profile)"
    assert state.attributes["clips_status"]["clips_today"] == "ok (0 clip(s))"
    # Clip sensors still exist (clips group is present) but are unknown.
    assert hass.states.get("sensor.owlet_emma_latest_camera_clip").state == "unknown"

    # The exact empty clip bodies are captured for diagnostics (but kept out
    # of the compact camera state attributes).
    profile = entry.runtime_data.cloud.data.profile_data["profile-1"]
    assert profile.debug["clips_profile_payload"] == '{"clips": []}'
    assert profile.debug["clips_account_payload"] == '{"clips": []}'
    assert "clips_profile_payload" not in state.attributes["clips_status"]
    assert "clips_account_payload" not in state.attributes["clips_status"]

    diagnostics = await async_get_config_entry_diagnostics(hass, entry)
    diag_profile = diagnostics["cloud"]["profiles"][0]
    assert diag_profile["debug"]["clips_profile_payload"] == '{"clips": []}'
    assert diag_profile["debug"]["clips_account_payload"] == '{"clips": []}'


async def test_account_clips_for_other_profile_are_recorded(
    hass: HomeAssistant, aioclient_mock
):
    entry = _make_entry(data={CONF_ENABLE_AYLA: False})
    entry.add_to_hass(hass)
    other = {
        **CLIPS[0],
        "name": "accounts/acct-key-1/profiles/other/clips/clip-x",
        "profile": "accounts/acct-key-1/profiles/other",
    }
    _register_cloud_manual(aioclient_mock, clips=[])
    aioclient_mock.get(ACCOUNT_CLIPS_URL, json={"clips": [other]})

    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    profile = entry.runtime_data.cloud.data.profile_data["profile-1"]
    assert profile.clips == []
    assert profile.debug["clips_account"] == "ok (1 total, 0 for profile)"
    assert profile.debug["clips_account_profiles"] == [
        "accounts/acct-key-1/profiles/other"
    ]


async def test_missing_sleep_window_and_sessions_are_recorded(
    hass: HomeAssistant, aioclient_mock
):
    entry = _make_entry(data={CONF_ENABLE_AYLA: False})
    entry.add_to_hass(hass)
    # Registered first (first match wins) to override the default mocks.
    aioclient_mock.get(SLEEP_WINDOW_URL, status=404, json={"message": "not found"})
    aioclient_mock.get(SLEEP_SESSIONS_RE, status=404, json={"message": "not found"})
    _register_cloud_manual(aioclient_mock, clips=CLIPS)

    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    profile = entry.runtime_data.cloud.data.profile_data["profile-1"]
    assert profile.debug["sleep_window"] == "unavailable"
    assert profile.debug["sleep_sessions"] == "unavailable"
    assert profile.debug["insights"] == "ok"
    assert "camera" in profile.groups
    assert "window" not in profile.groups
    assert "sessions" not in profile.groups
