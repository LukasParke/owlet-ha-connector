"""Home Assistant integration tests for Owlet Connect (config flow, setup, entities)."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, patch

import pytest
from homeassistant import config_entries
from homeassistant.components.camera import CameraEntityFeature
from homeassistant.const import CONF_PASSWORD, UnitOfTemperature
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.owlet_connect.const import (
    CONF_ALERT_INTERVAL,
    CONF_AUTO_PREPARE_NATIVE,
    CONF_BACKFILL,
    CONF_BRIDGE_INTERVAL,
    CONF_BRIDGE_URL,
    CONF_CLOUD_INTERVAL,
    CONF_ENABLE_AYLA,
    CONF_ENABLE_CLIPS,
    CONF_LIVE_INTERVAL,
    CONF_LIVE_STREAM_URL,
    CONF_NATIVE_AUDIO,
    CONF_NATIVE_IDLE_TIMEOUT,
    CONF_NATIVE_KEEP_WARM,
    CONF_NATIVE_SENSORS,
    CONF_NATIVE_VIDEO,
    CONF_REGION,
    CONF_RUNTIME_PACKAGE,
    DOMAIN,
    RESOURCE_REFRESH_SECONDS,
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
    BRIDGE_CAMERAS_URL,
    BRIDGE_JPEG,
    BRIDGE_URL,
    CLIPS_RE,
    DEVICES_URL,
    EVENTS_RE,
    HLS_PLAYBACK_URL,
    IDENTITY_RE,
    INSIGHTS_RE,
    KVS_CLIP_URL,
    KVS_ENDPOINT_URL,
    KVS_HLS_URL,
    MINI_URL,
    PROD,
    PROFILES_URL,
    SERVICES_URL,
    SLEEP_SESSIONS_RE,
    SLEEP_WINDOW_URL,
    STS_URL,
    TOKEN_SIGN_IN_URL,
    make_test_mp4,
    sequence,
)
from .helpers import register_aws as _register_aws
from .helpers import register_ayla as _register_ayla
from .helpers import register_cloud as _register_cloud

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
    state = hass.states.get("sensor.owlet_emma_room_temperature_today_avg")
    assert state is not None
    assert float(state.state) == pytest.approx(21.67, abs=0.1)
    assert state.attributes["condition"] == "IN_RANGE"
    assert state.attributes["date"] == "2026-12-21"
    assert state.attributes["min"] == 66.0
    assert state.attributes["device_class"] == "temperature"
    temp_entity = hass.data["sensor"].get_entity("sensor.owlet_emma_room_temperature_today_avg")
    assert temp_entity.suggested_display_precision == 1

    state = hass.states.get("sensor.owlet_emma_room_humidity_today_avg")
    assert state is not None
    assert state.state == "43.0"

    state = hass.states.get("sensor.owlet_emma_room_noise_today_avg")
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
    assert state.state == "on_back"
    assert state.attributes["code"] == 0
    assert state.attributes["device_class"] == "enum"
    assert "on_back" in state.attributes["options"]
    assert "unknown" in state.attributes["options"]
    assert "suggested_display_precision" not in state.attributes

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
    assert state.attributes["icon"] == "mdi:eye-outline"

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
            CONF_NATIVE_VIDEO: True,
            CONF_NATIVE_AUDIO: False,
            CONF_NATIVE_SENSORS: True,
            CONF_NATIVE_KEEP_WARM: True,
            CONF_NATIVE_IDLE_TIMEOUT: 90,
            CONF_AUTO_PREPARE_NATIVE: True,
            CONF_BRIDGE_URL: "",
            CONF_LIVE_STREAM_URL: "",
            CONF_BRIDGE_INTERVAL: 10,
            CONF_BACKFILL: True,
            CONF_LIVE_INTERVAL: 45,
            CONF_CLOUD_INTERVAL: 600,
            CONF_ALERT_INTERVAL: 60,
        },
    )
    await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert entry.options == {
        CONF_ENABLE_AYLA: False,
        CONF_ENABLE_CLIPS: True,
        CONF_NATIVE_VIDEO: True,
        CONF_NATIVE_AUDIO: False,
        CONF_NATIVE_SENSORS: True,
        CONF_NATIVE_KEEP_WARM: True,
        CONF_NATIVE_IDLE_TIMEOUT: 90,
        CONF_AUTO_PREPARE_NATIVE: True,
        CONF_BRIDGE_URL: "",
        CONF_LIVE_STREAM_URL: "",
        CONF_BRIDGE_INTERVAL: 10,
        CONF_BACKFILL: True,
        CONF_LIVE_INTERVAL: 45,
        CONF_CLOUD_INTERVAL: 600,
        CONF_ALERT_INTERVAL: 60,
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
    aioclient_mock.get(EVENTS_RE, json={"events": []})

    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    # First insights response had no cameraSummary / cryReport.
    assert hass.states.get("sensor.owlet_emma_total_sleep").state == "612"
    assert hass.states.get("sensor.owlet_emma_room_temperature_today_avg") is None
    assert hass.states.get("sensor.owlet_emma_cry_events") is None

    # Next poll returns the full insights payload; the previously missing
    # sensor groups are added without reloading the entry.
    await entry.runtime_data.cloud.async_refresh()
    await hass.async_block_till_done()

    state = hass.states.get("sensor.owlet_emma_room_temperature_today_avg")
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
    aioclient_mock.get(EVENTS_RE, json={"events": []})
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
    state = hass.states.get("sensor.owlet_emma_room_temperature_today_avg")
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
    # Matches the Dream app's Insights window: today - 7 .. today + 1.
    from datetime import timedelta as _timedelta
    today = dt_util.now().date()
    assert first_query["morningReportStartDate"] == (today - _timedelta(days=7)).isoformat()
    assert first_query["morningReportEndDate"] == (today + _timedelta(days=1)).isoformat()
    assert second_query["temperatureUnit"] == expected_unit
    assert second_query["morningReportDates"] == "false"
    assert second_query["morningReportEndDate"] == (today + _timedelta(days=1)).isoformat()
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
    # No clips => no permanent unknown/zero clip sensors are created.
    assert hass.states.get("sensor.owlet_emma_latest_camera_clip") is None
    assert hass.states.get("sensor.owlet_emma_latest_camera_clip_event") is None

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


# ---------------------------------------------------------------------------
# v0.4.0: statistics backfill, polling cache, bridge, native streaming
# ---------------------------------------------------------------------------
async def test_backfill_imports_environment_and_sleep_statistics(
    hass: HomeAssistant, recorder_mock, aioclient_mock
):
    from datetime import datetime, timezone

    from homeassistant.components.recorder.statistics import statistics_during_period

    entry = _make_entry(data={CONF_ENABLE_AYLA: False})
    entry.add_to_hass(hass)
    _register_cloud(aioclient_mock)

    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    await recorder_mock.async_block_till_done()

    start = datetime(2026, 12, 19, tzinfo=timezone.utc)
    end = datetime(2026, 12, 23, tzinfo=timezone.utc)

    temp_stats = statistics_during_period(
        hass,
        start,
        end,
        {"sensor.owlet_emma_room_temperature_today_avg"},
        "hour",
        None,
        {"mean", "min", "max"},
    )["sensor.owlet_emma_room_temperature_today_avg"]
    def _by_time(rows):
        return {
            datetime.fromtimestamp(row["start"], tz=timezone.utc): row for row in rows
        }

    by_time = _by_time(temp_stats)
    # Hourly points 08:00/09:00 UTC (70/71 °F -> 21.11/21.67 °C)
    assert by_time[datetime(2026, 12, 22, 8, tzinfo=timezone.utc)]["mean"] == pytest.approx(21.111, abs=0.01)
    assert by_time[datetime(2026, 12, 22, 9, tzinfo=timezone.utc)]["mean"] == pytest.approx(21.667, abs=0.01)
    # Daily aggregates for 12-20 and 12-21 at local noon (20:00 UTC in PST)
    day20 = by_time[datetime(2026, 12, 20, 20, tzinfo=timezone.utc)]
    assert day20["mean"] == pytest.approx(20.556, abs=0.01)  # 69 °F
    assert day20["min"] == pytest.approx(18.333, abs=0.01)  # 65 °F
    assert day20["max"] == pytest.approx(22.778, abs=0.01)  # 73 °F
    day21 = by_time[datetime(2026, 12, 21, 20, tzinfo=timezone.utc)]
    assert day21["mean"] == pytest.approx(21.667, abs=0.01)  # 71 °F

    humidity_stats = statistics_during_period(
        hass, start, end, {"sensor.owlet_emma_room_humidity_today_avg"}, "hour", None, {"mean", "min", "max"}
    )["sensor.owlet_emma_room_humidity_today_avg"]
    humidity_by_time = _by_time(humidity_stats)
    assert humidity_by_time[datetime(2026, 12, 22, 8, tzinfo=timezone.utc)]["mean"] == 42.0
    assert humidity_by_time[datetime(2026, 12, 20, 20, tzinfo=timezone.utc)]["mean"] == 40.0
    assert humidity_by_time[datetime(2026, 12, 20, 20, tzinfo=timezone.utc)]["max"] == 50.0

    noise_stats = statistics_during_period(
        hass, start, end, {"sensor.owlet_emma_room_noise_today_avg"}, "hour", None, {"mean", "min", "max"}
    )["sensor.owlet_emma_room_noise_today_avg"]
    noise_by_time = _by_time(noise_stats)
    assert noise_by_time[datetime(2026, 12, 22, 9, tzinfo=timezone.utc)]["mean"] == 38.0
    assert noise_by_time[datetime(2026, 12, 21, 20, tzinfo=timezone.utc)]["mean"] == 38.0

    # Sleep reports: two nights (2026-12-20 total sleep 500; 2026-12-21 612/3 wakings/...)
    sleep_stats = statistics_during_period(
        hass, start, end, {"sensor.owlet_emma_total_sleep"}, "hour", None, {"mean", "min", "max"}
    )["sensor.owlet_emma_total_sleep"]
    sleep_by_time = _by_time(sleep_stats)
    assert sleep_by_time[datetime(2026, 12, 20, 20, tzinfo=timezone.utc)]["mean"] == 500.0
    assert sleep_by_time[datetime(2026, 12, 21, 20, tzinfo=timezone.utc)]["mean"] == 612.0

    wakings_stats = statistics_during_period(
        hass, start, end, {"sensor.owlet_emma_night_wakings"}, "hour", None, {"mean", "min", "max"}
    )["sensor.owlet_emma_night_wakings"]
    wakings_by_time = _by_time(wakings_stats)
    assert wakings_by_time[datetime(2026, 12, 21, 20, tzinfo=timezone.utc)]["mean"] == 3.0
    assert datetime(2026, 12, 20, 20, tzinfo=timezone.utc) not in wakings_by_time

    deep_stats = statistics_during_period(
        hass, start, end, {"sensor.owlet_emma_deep_sleep"}, "hour", None, {"mean"}
    )["sensor.owlet_emma_deep_sleep"]
    assert _by_time(deep_stats)[
        datetime(2026, 12, 21, 20, tzinfo=timezone.utc)
    ]["mean"] == 287.0

    diag = await async_get_config_entry_diagnostics(hass, entry)
    assert diag["backfill"]["enabled"] is True
    assert diag["backfill"]["imported_points"] > 0


async def test_backfill_can_be_disabled(recorder_mock, hass: HomeAssistant, aioclient_mock):
    from datetime import datetime, timezone

    from homeassistant.components.recorder.statistics import statistics_during_period

    entry = _make_entry(data={CONF_ENABLE_AYLA: False}, options={CONF_BACKFILL: False})
    entry.add_to_hass(hass)
    _register_cloud(aioclient_mock)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    await recorder_mock.async_block_till_done()

    stats = statistics_during_period(
        hass,
        datetime(2026, 12, 19, tzinfo=timezone.utc),
        datetime(2026, 12, 23, tzinfo=timezone.utc),
        {"sensor.owlet_emma_room_temperature_today_avg"},
        "hour",
        None,
        {"mean"},
    )
    assert stats.get("sensor.owlet_emma_room_temperature_today_avg", []) == []
    assert entry.runtime_data.backfill_seen == {}


# ---------------------------------------------------------------------------
# Polling cache / clip probe throttling
# ---------------------------------------------------------------------------
async def test_cloud_refresh_caches_static_resources(hass: HomeAssistant, aioclient_mock):
    entry = _make_entry(data={CONF_ENABLE_AYLA: False})
    entry.add_to_hass(hass)
    _register_cloud(aioclient_mock)

    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    cloud = entry.runtime_data.cloud
    assert cloud.update_interval == timedelta(seconds=300)

    def _calls(path: str) -> int:
        return len(
            [
                call
                for call in aioclient_mock.mock_calls
                if call[0].upper() == "GET" and call[1].path == path
            ]
        )

    assert _calls("/v2/accounts/uid-123456/profiles") == 1
    assert _calls("/v2/accounts/uid-123456/services") == 1
    assert _calls("/v2/accounts/uid-123456/profiles/profile-1/insights") == 1

    # Second refresh keeps the cached account/profiles/services/devices.
    await cloud.async_refresh()
    await hass.async_block_till_done()
    assert _calls("/v2/accounts/uid-123456/profiles") == 1
    assert _calls("/v2/accounts/uid-123456/services") == 1
    assert _calls("/v2/accounts/uid-123456/profiles/profile-1/insights") == 2
    assert cloud.data.debug["resources_cached"] is True

    # Once the cache is stale the static resources are fetched again.
    cloud._resources_refreshed_at = cloud._resources_refreshed_at - timedelta(
        seconds=RESOURCE_REFRESH_SECONDS + 1
    )
    await cloud.async_refresh()
    await hass.async_block_till_done()
    assert _calls("/v2/accounts/uid-123456/profiles") == 2
    assert _calls("/v2/accounts/uid-123456/services") == 2


async def test_clip_fallbacks_are_throttled_when_empty(hass: HomeAssistant, aioclient_mock):
    entry = _make_entry(data={CONF_ENABLE_AYLA: False})
    entry.add_to_hass(hass)
    _register_cloud_manual(aioclient_mock, clips=[])
    aioclient_mock.get(ACCOUNT_CLIPS_URL, json={"clips": []})

    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    cloud = entry.runtime_data.cloud

    def _clip_calls() -> list:
        return [
            call
            for call in aioclient_mock.mock_calls
            if call[1].path.endswith("/clips")
        ]

    # First poll: profile 7-day list + account-wide list + today's daily probe.
    assert len(_clip_calls()) == 3
    profile = cloud.data.profile_data["profile-1"]
    assert profile.debug["clips_source"] == "empty"

    # Second poll: only the cheap profile list is queried; the heavier
    # fallbacks are skipped because the full probe ran recently.
    await cloud.async_refresh()
    await hass.async_block_till_done()
    assert len(_clip_calls()) == 4
    profile = cloud.data.profile_data["profile-1"]
    assert profile.debug["clips_probe"] == "skipped (full probe ran recently)"
    assert profile.clips == []
    assert cloud._clip_last_source["profile-1"] == "empty"


# ---------------------------------------------------------------------------
# Bridge live video / live sensors
# ---------------------------------------------------------------------------
async def test_bridge_live_stream_sensors_and_snapshot(hass: HomeAssistant, aioclient_mock):
    from .helpers import register_bridge

    entry = _make_entry(
        data={CONF_ENABLE_AYLA: False}, options={CONF_BRIDGE_URL: BRIDGE_URL}
    )
    entry.add_to_hass(hass)
    _register_cloud(aioclient_mock)
    _register_aws(aioclient_mock)
    register_bridge(aioclient_mock)

    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    # Fine-interval live room sensors from the bridge (/api/vitals).
    state = hass.states.get("sensor.owlet_emma_room_temperature_bridge")
    assert state is not None
    assert float(state.state) == pytest.approx(21.5)
    assert state.attributes["bridge_camera"] == "nursery"
    assert hass.states.get("sensor.owlet_emma_room_humidity_bridge").state == "48.2"
    assert hass.states.get("sensor.owlet_emma_room_noise_bridge").state == "36.1"
    assert hass.states.get("sensor.owlet_emma_room_brightness_bridge").state == "120.0"
    assert hass.states.get("sensor.owlet_emma_camera_wi_fi_signal_bridge").state == "-55"

    # The bridge /api/vitals endpoint was polled with metric units.
    vitals_calls = [
        call
        for call in aioclient_mock.mock_calls
        if call[1].path == "/api/vitals"
    ]
    assert vitals_calls
    assert vitals_calls[0][1].query.get("units") == "metric"

    # Camera prefers the bridge RTSP stream + live JPEG snapshots.
    camera_state = hass.states.get("camera.owlet_emma_camera")
    assert camera_state is not None
    assert camera_state.attributes["stream_mode"] == "live_bridge"
    assert camera_state.attributes["bridge_camera"] == "nursery"

    camera = hass.data["camera"].get_entity("camera.owlet_emma_camera")
    assert await camera.stream_source() == "rtsp://bridge.local:18554/nursery"
    image = await camera.async_camera_image()
    assert image == BRIDGE_JPEG
    snapshot_calls = [
        call for call in aioclient_mock.mock_calls if call[1].path == "/img/nursery.jpg"
    ]
    assert len(snapshot_calls) == 1
    # No clip download was needed for the snapshot.
    assert not [
        call for call in aioclient_mock.mock_calls if str(call[1]).endswith("/getClip")
    ]

    diag = await async_get_config_entry_diagnostics(hass, entry)
    assert diag["bridge"]["enabled"] is True
    assert diag["bridge"]["cameras"][0]["camera_dsn"] == "OC0982091907118"
    assert diag["bridge"]["vitals"]["nursery"]["sensors"]["humidity"] == 48.2
    assert diag["entry"]["bridge_url_effective"] == BRIDGE_URL


async def test_bridge_unavailable_falls_back_to_clips(hass: HomeAssistant, aioclient_mock):
    entry = _make_entry(
        data={CONF_ENABLE_AYLA: False}, options={CONF_BRIDGE_URL: BRIDGE_URL}
    )
    entry.add_to_hass(hass)
    _register_cloud(aioclient_mock)
    _register_aws(aioclient_mock, clip=make_test_mp4())
    aioclient_mock.get(BRIDGE_CAMERAS_URL, status=500, json={"error": "down"})

    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    # Bridge is down, but setup survives and no live sensors are created.
    assert entry.state is config_entries.ConfigEntryState.LOADED
    assert hass.states.get("sensor.owlet_emma_room_temperature_bridge") is None
    camera = hass.data["camera"].get_entity("camera.owlet_emma_camera")
    assert camera is not None
    assert await camera.stream_source() == HLS_PLAYBACK_URL
    image = await camera.async_camera_image()
    assert image is not None and image.startswith(b"\xff\xd8\xff")
    state = hass.states.get("camera.owlet_emma_camera")
    assert state.attributes["stream_mode"] == "clip"


async def test_explicit_live_stream_url_without_clips(hass: HomeAssistant, aioclient_mock):
    entry = _make_entry(
        data={CONF_ENABLE_AYLA: False},
        options={
            CONF_ENABLE_CLIPS: False,
            CONF_LIVE_STREAM_URL: "rtsp://cam.local/live/{dsn}",
        },
    )
    entry.add_to_hass(hass)
    _register_cloud(aioclient_mock)

    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert entry.runtime_data.aws is None
    camera = hass.data["camera"].get_entity("camera.owlet_emma_camera")
    assert camera is not None
    assert await camera.stream_source() == "rtsp://cam.local/live/OC0982091907118"
    state = hass.states.get("camera.owlet_emma_camera")
    assert state.attributes["stream_mode"] == "live"

    with patch(
        "custom_components.owlet_connect.camera._live_url_to_jpeg",
        return_value=b"\xff\xd8\xff\xe0live\xff\xd9",
    ) as grab:
        image = await camera.async_camera_image()
        assert image == b"\xff\xd8\xff\xe0live\xff\xd9"
        assert grab.call_count == 1
        assert grab.call_args[0][0] == "rtsp://cam.local/live/OC0982091907118"

    with patch(
        "custom_components.owlet_connect.camera._live_url_to_jpeg", return_value=None
    ):
        assert await camera.async_camera_image() is None

    diag = await async_get_config_entry_diagnostics(hass, entry)
    assert diag["live_stream"]["url_configured"] is True


# ---------------------------------------------------------------------------
# Embedded native TUTK runtime wiring (fake manager for unit-level coverage)
# ---------------------------------------------------------------------------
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
            stream_session_count=1,
            stream_last_started_at=None,
            stream_last_frame_at=None,
            stream_last_interruption_at=None,
            stream_last_interruption_code=None,
            stream_last_recovery_at=None,
            stream_last_stopped_at=None,
            stream_stop_count=0,
            stream_bytes=0,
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


async def test_native_runtime_camera_sensors_and_probe(hass: HomeAssistant, aioclient_mock):
    _FakeNativeManager.created = []
    entry = _make_entry(
        data={CONF_ENABLE_AYLA: False},
        options={CONF_ENABLE_CLIPS: False, CONF_NATIVE_KEEP_WARM: True},
    )
    entry.add_to_hass(hass)
    _register_cloud(aioclient_mock)

    with (
        patch(
            "custom_components.owlet_connect.OwletRuntimeManager", _FakeNativeManager
        ),
        patch(
            "custom_components.owlet_connect.native.acquire.async_ensure_qemu",
            new=AsyncMock(),
        ),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    assert entry.state is config_entries.ConfigEntryState.LOADED
    assert len(_FakeNativeManager.created) == 1
    manager = _FakeNativeManager.created[0]
    assert manager.camera_identifier == "OC0982091907118"
    assert manager.audio_enabled is True
    assert entry.runtime_data.native_managers == {"profile-1": manager}
    # Auto-probed in the background because a runtime package is present, and
    # pre-warmed because keep-warm is enabled.
    assert manager.probe_calls == 1
    assert manager.prewarm_calls == 1

    # Native status + live room sensors.
    state = hass.states.get("sensor.owlet_emma_native_video_status")
    assert state is not None
    assert state.state == "ready"
    assert state.attributes["stream_available"] is True
    assert state.attributes["local_sensors_enabled"] is True
    state = hass.states.get("sensor.owlet_emma_room_temperature_live")
    assert state is not None
    assert float(state.state) == pytest.approx(22.0)
    assert state.attributes["source"] == "camera_live_stream"
    assert state.attributes["updated"].startswith("2026-12-22T10:00:00")
    assert hass.states.get("sensor.owlet_emma_room_humidity_live").state == "50"
    assert hass.states.get("sensor.owlet_emma_room_noise_live").state == "40"
    assert hass.states.get("sensor.owlet_emma_room_brightness_live").state == "300"
    assert hass.states.get("sensor.owlet_emma_camera_wi_fi_signal_live").state == "-60"

    # Camera exists without clips (native-only) and streams the loopback source.
    camera_state = hass.states.get("camera.owlet_emma_camera")
    assert camera_state is not None
    assert camera_state.attributes["stream_mode"] == "live_native"
    assert camera_state.attributes["native_status"] == "ready"
    assert camera_state.attributes["audio_status"] == "streaming"
    camera = hass.data["camera"].get_entity("camera.owlet_emma_camera")
    assert await camera.stream_source() == "http://127.0.0.1:9999/owlet-cam.ts"

    with patch(
        "custom_components.owlet_connect.camera._h264_file_to_jpeg",
        return_value=b"\xff\xd8\xff\xe0native\xff\xd9",
    ) as decode:
        image = await camera.async_camera_image()
        assert image == b"\xff\xd8\xff\xe0native\xff\xd9"
        image_again = await camera.async_camera_image()
        assert image_again == image
        # Cached for 5 seconds: manager capture + decode called once.
        assert manager.capture_calls == 1
        assert decode.call_count == 1

    # While the stream is active (keep-warm or a viewer), still images skip
    # the one-shot capture and grab a frame from the warm loopback source.
    manager.snapshot.stream_active = True
    manager.capture_calls = 0
    with patch(
        "custom_components.owlet_connect.camera._live_url_to_jpeg",
        return_value=b"\xff\xd8\xff\xe0live\xff\xd9",
    ) as live_grab:
        live_image = await camera.async_camera_image()
        assert live_image == b"\xff\xd8\xff\xe0live\xff\xd9"
        live_again = await camera.async_camera_image()
        assert live_again == live_image
        assert manager.capture_calls == 0
        assert live_grab.call_count == 1
        assert live_grab.call_args[0][0] == "http://127.0.0.1:9999/owlet-cam.ts"
    manager.snapshot.stream_active = False

    diag = await async_get_config_entry_diagnostics(hass, entry)
    assert diag["native"]["enabled"] is True
    assert diag["native"]["keep_warm"] is True
    native_manager = diag["native"]["managers"][0]
    assert native_manager["status"] == "ready"
    assert native_manager["stream_available"] is True
    assert native_manager["sensors"]["temperature"] == 22

    # Unloading shuts the native runtime down.
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    assert manager.shutdown_calls == 1


async def test_native_runtime_disabled_in_options(hass: HomeAssistant, aioclient_mock):
    _FakeNativeManager.created = []
    entry = _make_entry(
        data={CONF_ENABLE_AYLA: False},
        options={CONF_ENABLE_CLIPS: False, CONF_NATIVE_VIDEO: False},
    )
    entry.add_to_hass(hass)
    _register_cloud(aioclient_mock)
    with patch(
        "custom_components.owlet_connect.OwletRuntimeManager", _FakeNativeManager
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    assert _FakeNativeManager.created == []
    assert entry.runtime_data.native_managers == {}
    assert hass.states.get("camera.owlet_emma_camera") is None
    assert hass.states.get("sensor.owlet_emma_native_video_status") is None


# ---------------------------------------------------------------------------
# Options flow: URL validation + bridge/native settings
# ---------------------------------------------------------------------------
async def test_options_flow_validates_urls_and_saves_bridge_settings(
    hass: HomeAssistant, aioclient_mock
):
    from .helpers import register_bridge

    entry = _make_entry(data={CONF_ENABLE_AYLA: False})
    entry.add_to_hass(hass)
    _register_cloud(aioclient_mock)
    register_bridge(aioclient_mock)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert result["type"] is FlowResultType.FORM

    bad_input = {
        CONF_ENABLE_AYLA: False,
        CONF_ENABLE_CLIPS: True,
        CONF_NATIVE_VIDEO: True,
        CONF_NATIVE_AUDIO: False,
        CONF_NATIVE_SENSORS: True,
        CONF_NATIVE_KEEP_WARM: False,
        CONF_NATIVE_IDLE_TIMEOUT: 120,
        CONF_AUTO_PREPARE_NATIVE: False,
        CONF_BRIDGE_URL: "ftp://not-http",
        CONF_LIVE_STREAM_URL: "not-a-url",
        CONF_BRIDGE_INTERVAL: 10,
        CONF_BACKFILL: True,
        CONF_LIVE_INTERVAL: 30,
        CONF_CLOUD_INTERVAL: 300,
    }
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], user_input=bad_input
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {
        CONF_BRIDGE_URL: "invalid_bridge_url",
        CONF_LIVE_STREAM_URL: "invalid_live_stream_url",
    }
    assert entry.options == {
        CONF_AUTO_PREPARE_NATIVE: False,
        CONF_NATIVE_KEEP_WARM: False,
    }

    good_input = {
        **bad_input,
        CONF_BRIDGE_URL: f"{BRIDGE_URL}/",
        CONF_LIVE_STREAM_URL: "",
        CONF_NATIVE_KEEP_WARM: True,
        CONF_NATIVE_IDLE_TIMEOUT: 180,
        CONF_BRIDGE_INTERVAL: 15,
        CONF_BACKFILL: False,
    }
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], user_input=good_input
    )
    await hass.async_block_till_done()
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert entry.options[CONF_BRIDGE_URL] == BRIDGE_URL
    assert entry.options[CONF_NATIVE_KEEP_WARM] is True
    assert entry.options[CONF_NATIVE_IDLE_TIMEOUT] == 180
    assert entry.options[CONF_BRIDGE_INTERVAL] == 15
    assert entry.options[CONF_BACKFILL] is False
    assert entry.state is config_entries.ConfigEntryState.LOADED
    # Reloaded with the bridge: live sensors exist and the camera uses the bridge.
    assert hass.states.get("sensor.owlet_emma_room_temperature_bridge") is not None
    assert (
        hass.states.get("camera.owlet_emma_camera").attributes["stream_mode"]
        == "live_bridge"
    )


async def test_options_flow_handles_runtime_package_upload(
    hass: HomeAssistant, aioclient_mock, monkeypatch
):
    calls: list[str] = []
    bad_id = "00000000-0000-4000-8000-000000000001"
    good_id = "00000000-0000-4000-8000-000000000002"

    def fake_store(hass_arg, file_id):
        calls.append(file_id)
        if file_id == bad_id:
            raise ValueError("not a valid archive")

    monkeypatch.setattr(
        "custom_components.owlet_connect.config_flow._store_runtime_package",
        fake_store,
    )
    entry = _make_entry(data={CONF_ENABLE_AYLA: False})
    entry.add_to_hass(hass)
    _register_cloud(aioclient_mock)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    result = await hass.config_entries.options.async_init(entry.entry_id)
    base_input = {
        CONF_ENABLE_AYLA: False,
        CONF_ENABLE_CLIPS: True,
        CONF_NATIVE_VIDEO: True,
        CONF_NATIVE_AUDIO: False,
        CONF_NATIVE_SENSORS: True,
        CONF_NATIVE_KEEP_WARM: True,
        CONF_NATIVE_IDLE_TIMEOUT: 180,
        CONF_AUTO_PREPARE_NATIVE: False,
        CONF_BRIDGE_URL: "",
        CONF_LIVE_STREAM_URL: "",
        CONF_BRIDGE_INTERVAL: 10,
        CONF_BACKFILL: True,
        CONF_LIVE_INTERVAL: 30,
        CONF_CLOUD_INTERVAL: 300,
    }
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        user_input={**base_input, CONF_RUNTIME_PACKAGE: bad_id},
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "invalid_runtime_package"}
    assert calls == [bad_id]

    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        user_input={**base_input, CONF_RUNTIME_PACKAGE: good_id},
    )
    await hass.async_block_till_done()
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert calls == [bad_id, good_id]
    # The transient upload id is not persisted in the entry options.
    assert CONF_RUNTIME_PACKAGE not in entry.options
    assert entry.state is config_entries.ConfigEntryState.LOADED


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


async def test_native_runtime_auto_prepare_scheduled_by_default(
    hass: HomeAssistant, aioclient_mock
):
    _FakeNativeManager.created = []
    entry = _make_entry(
        data={CONF_ENABLE_AYLA: False},
        options={CONF_ENABLE_CLIPS: False, CONF_AUTO_PREPARE_NATIVE: True},
    )
    entry.add_to_hass(hass)
    _register_cloud(aioclient_mock)

    with (
        patch(
            "custom_components.owlet_connect.OwletRuntimeManager",
            _NotPreparedNativeManager,
        ),
        patch(
            "custom_components.owlet_connect.async_prepare_native_runtime",
            new=AsyncMock(),
        ) as prepare,
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    assert len(_FakeNativeManager.created) == 1
    prepare.assert_awaited_once()
    args, kwargs = prepare.call_args
    assert args[0] is hass
    assert args[1] is entry.runtime_data
    assert args[2] is _FakeNativeManager.created[0]
    assert args[3] == "profile-1"
    assert kwargs == {"allow_acquire": True}


async def test_native_runtime_auto_prepare_can_be_disabled(
    hass: HomeAssistant, aioclient_mock
):
    _FakeNativeManager.created = []
    entry = _make_entry(
        data={CONF_ENABLE_AYLA: False},
        options={CONF_ENABLE_CLIPS: False, CONF_AUTO_PREPARE_NATIVE: False},
    )
    entry.add_to_hass(hass)
    _register_cloud(aioclient_mock)

    with (
        patch(
            "custom_components.owlet_connect.OwletRuntimeManager",
            _NotPreparedNativeManager,
        ),
        patch(
            "custom_components.owlet_connect.async_prepare_native_runtime",
            new=AsyncMock(),
        ) as prepare,
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    prepare.assert_not_awaited()
    assert entry.runtime_data.auto_prepare_native is False
    # No native package and auto-prepare off: no native entities are created.
    assert hass.states.get("sensor.owlet_emma_native_video_status") is None


async def test_stale_empty_entities_are_cleaned_up_and_only_data_shown(
    hass: HomeAssistant, aioclient_mock
):
    """Camera-only accounts: placeholder sleep/health/cry/window/clip sensors
    are removed from the registry instead of showing unknown/zero forever."""
    placeholder_insights = {
        "morningReports": [
            {
                "reportDateStart": "2026-12-21",
                "reportDateEnd": "2026-12-22",
                "sleepGrade": "NO_BIRTHDATE",
                "totalSleepMinutes": None,
                "wakings": None,
                "sleepStateDurationsMinutes": {},
            }
        ],
        "sleepSummary": {
            "sleepGradeInsight": "Enter birthdate",
            "nightDurationInsights": {
                "weeklyAvg": None,
                "trendInsight": "Enter their birthdate",
            },
            "nightWakingsInsights": {"wakingsAvg": None},
        },
        "healthSummary": {
            "todaysSummary": "Use your Dream Sock to unlock insights.",
            "sockWearingScore": 0,
            "ageInWeeks": None,
            "pulseRateInsights": {"weeklyAvg": None, "trendInsight": "No data"},
            "oxygenInsights": {"weeklyAvg": None, "trendInsight": "No data"},
        },
        "cameraSummary": INSIGHTS["cameraSummary"],
        "cryReport": {
            "nightWindowStart": "19:30",
            "nightWindowEnd": "07:30",
            "reportDateStart": "2026-12-22",
            "nightQuality": "In Progress...",
            "nightQualityGrade": "IN_PROGRESS",
            "cryInsightTitle": "Copper",
            "cryInsight": "Almost there!",
        },
    }
    placeholder_window = {
        "name": "accounts/acct-key-1/profiles/profile-1/sleep-window",
        "startTime": "2026-01-01T00:00:00+00:00",
        "endTime": "2026-01-01T03:00:00+00:00",
        "predictionId": None,
    }
    entry = _make_entry(data={CONF_ENABLE_AYLA: False})
    entry.add_to_hass(hass)

    aioclient_mock.post(IDENTITY_RE, json=FIREBASE_SIGNIN)
    aioclient_mock.get(ACCOUNT_URL, json=ACCOUNT)
    aioclient_mock.get(PROFILES_URL, json={"profiles": PROFILES})
    aioclient_mock.get(SERVICES_URL, json={"services": SERVICES})
    aioclient_mock.get(DEVICES_URL, json={"devices": DEVICES})
    aioclient_mock.get(
        INSIGHTS_RE,
        side_effect=sequence({"json": INSIGHTS}, {"json": placeholder_insights}),
    )
    aioclient_mock.get(
        SLEEP_WINDOW_URL,
        side_effect=sequence({"json": SLEEP_WINDOW}, {"json": placeholder_window}),
    )
    sessions_available = {"value": True}

    async def _sessions_side_effect(method, url, data):
        from pytest_homeassistant_custom_component.test_util.aiohttp import (
            AiohttpClientMockResponse as _Resp,
        )

        payload = SLEEP_SESSIONS if sessions_available["value"] else {"owletDays": []}
        return _Resp(method=method, url=url, json=payload)

    aioclient_mock.get(SLEEP_SESSIONS_RE, side_effect=_sessions_side_effect)
    clips_available = {"value": True}

    async def _clips_side_effect(method, url, data):
        from pytest_homeassistant_custom_component.test_util.aiohttp import (
            AiohttpClientMockResponse as _Resp,
        )

        payload = {"clips": CLIPS if clips_available["value"] else []}
        return _Resp(method=method, url=url, json=payload)

    aioclient_mock.get(CLIPS_RE, side_effect=_clips_side_effect)
    aioclient_mock.get(ACCOUNT_CLIPS_URL, json={"clips": []})
    aioclient_mock.get(EVENTS_RE, json={"events": []})

    # First setup: full data -> all optional groups/entities are created.
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    for entity_id in (
        "sensor.owlet_emma_sleep_grade",
        "sensor.owlet_emma_total_sleep",
        "sensor.owlet_emma_sock_wearing_score",
        "sensor.owlet_emma_predicted_sleep_window_start",
        "sensor.owlet_emma_cry_events",
        "sensor.owlet_emma_latest_camera_clip",
        "sensor.owlet_emma_room_temperature_today_avg",
    ):
        assert hass.states.get(entity_id) is not None, entity_id

    # Reload with a camera-only style account: no sock, no birthdate, cry report
    # in progress, placeholder sleep window, no recorded clips.
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    clips_available["value"] = False
    sessions_available["value"] = False
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    # Only data-bearing groups remain.
    profile = entry.runtime_data.cloud.data.profile_data["profile-1"]
    assert profile.groups == {"camera"}
    # Camera environment data is shown...
    state = hass.states.get("sensor.owlet_emma_room_temperature_today_avg")
    assert state is not None
    assert hass.states.get("sensor.owlet_emma_room_temperature_live") is None
    # ...while sleep/health/window/cry/clip entities were removed.
    for entity_id in (
        "sensor.owlet_emma_sleep_grade",
        "sensor.owlet_emma_total_sleep",
        "sensor.owlet_emma_sock_wearing_score",
        "sensor.owlet_emma_predicted_sleep_window_start",
        "sensor.owlet_emma_cry_events",
        "sensor.owlet_emma_latest_camera_clip",
        "sensor.owlet_emma_latest_camera_clip_event",
    ):
        assert hass.states.get(entity_id) is None, entity_id
    from homeassistant.helpers import entity_registry as er
    registry = er.async_get(hass)
    assert registry.async_get("sensor.owlet_emma_sleep_grade") is None
    assert registry.async_get("sensor.owlet_emma_cry_events") is None
    assert registry.async_get("sensor.owlet_emma_latest_camera_clip") is None
    assert registry.async_get("sensor.owlet_emma_room_temperature_today_avg") is not None


async def test_migrate_entry_enables_native_audio(hass: HomeAssistant, aioclient_mock):
    """v1 entries had audio off by default; migration turns it on."""
    entry = _make_entry(
        version=1,
        data={CONF_ENABLE_AYLA: False, CONF_NATIVE_AUDIO: False},
        options={CONF_NATIVE_AUDIO: False},
    )
    entry.add_to_hass(hass)
    _register_cloud(aioclient_mock)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.version == 2
    assert entry.data[CONF_NATIVE_AUDIO] is True
    assert entry.options[CONF_NATIVE_AUDIO] is True


async def test_audio_stream_url_attribute_and_options_default(
    hass: HomeAssistant, aioclient_mock
):
    """Camera exposes a signed audio URL when native audio is available."""
    from custom_components.owlet_connect.camera import OwletClipCamera

    assert _make_entry().options.get(CONF_NATIVE_AUDIO) is None
    entry = _make_entry(data={CONF_ENABLE_AYLA: False})
    entry.add_to_hass(hass)
    _register_cloud(aioclient_mock)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    # Without http/setup in the test harness the audio URL is omitted, but the
    # signed-url helper is exercised directly with a stub http component.
    camera = hass.data["camera"].get_entity("camera.owlet_emma_camera")
    assert isinstance(camera, OwletClipCamera)

    class _Http:
        def register_view(self, view):
            self.view = view

    camera.hass.http = _Http()
    calls = []
    camera._runtime.entry_id = entry.entry_id

    from custom_components.owlet_connect import audio as audio_module

    monkeypatch_url = "https://ha.example/api/owlet_connect/audio/signed"
    original = audio_module.async_signed_audio_url

    def fake_signed(hass_arg, entry_id, profile_id):
        calls.append((entry_id, profile_id))
        return monkeypatch_url

    audio_module.async_signed_audio_url = fake_signed
    # camera.py imported the helper directly; patch the module-level reference.
    import custom_components.owlet_connect.camera as camera_module

    camera_module.async_signed_audio_url = fake_signed
    try:
        # A real native manager is required for stream_available; inject a stub
        # into the runtime for the URL attribute check.
        from types import SimpleNamespace

        class _Manager:
            audio_enabled = True
            stream_available = True
            snapshot = SimpleNamespace(
                status="ready",
                last_error_code=None,
                libraries_compatible=True,
                application_status="stored",
                stream_status="streaming",
                stream_healthy=True,
                audio_status="streaming",
            )

        manager = _Manager()
        camera._runtime.native_managers["profile-1"] = manager
        state = camera.extra_state_attributes
        assert state["audio_status"] == "streaming"
        assert state["audio_stream_url"] == monkeypatch_url
        assert calls == [(entry.entry_id, "profile-1")]
    finally:
        camera_module.async_signed_audio_url = original
