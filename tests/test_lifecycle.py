from __future__ import annotations

import json

import pytest
from homeassistant import config_entries
from homeassistant.const import CONF_PASSWORD
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType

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
    ACCOUNT_URL,
    AYLA_ACTIVATE_RE,
    AYLA_DEVICES_URL,
    CLIPS_RE,
    DEVICES_URL,
    EVENTS_RE,
    IDENTITY_RE,
    INSIGHTS_RE,
    MINI_URL,
    PROFILES_URL,
    SERVICES_URL,
    SLEEP_SESSIONS_RE,
    SLEEP_WINDOW_URL,
    TOKEN_SIGN_IN_URL,
    sequence,
)
from .helpers import register_ayla as _register_ayla
from .helpers import register_cloud as _register_cloud
from .integration_common import (
    ADS,
    USER_INPUT,
    _make_entry,
    _open_options,
    _options_choose,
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

    result = await _open_options(hass, entry.entry_id)
    result = await _options_choose(hass, result["flow_id"], "general")
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "general"
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        user_input={
            CONF_ENABLE_AYLA: False,
            CONF_ENABLE_CLIPS: True,
            CONF_BACKFILL: True,
            CONF_LIVE_INTERVAL: 45,
            CONF_CLOUD_INTERVAL: 600,
            CONF_ALERT_INTERVAL: 60,
        },
    )
    assert result["type"] is FlowResultType.MENU

    result = await _options_choose(hass, result["flow_id"], "alerts")
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "alerts"
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        user_input={
            "live_detection": True,
            "sound_threshold_db": 60.0,
            "comfort_temperature_min": 17.0,
            "comfort_temperature_max": 25.0,
            "comfort_humidity_min": 30.0,
            "comfort_humidity_max": 65.0,
            "comfort_illuminance_max": 40.0,
            "comfort_ideal_temperature_min": 20.5,
            "comfort_ideal_temperature_max": 22.5,
            "comfort_ideal_humidity_min": 42.0,
            "comfort_ideal_humidity_max": 58.0,
        },
    )
    assert result["type"] is FlowResultType.MENU

    result = await _options_choose(hass, result["flow_id"], "native")
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "native"
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        user_input={
            CONF_NATIVE_VIDEO: True,
            CONF_NATIVE_AUDIO: False,
            CONF_NATIVE_SENSORS: True,
            CONF_NATIVE_KEEP_WARM: True,
            CONF_NATIVE_IDLE_TIMEOUT: 90,
            CONF_AUTO_PREPARE_NATIVE: True,
        },
    )
    assert result["type"] is FlowResultType.MENU

    result = await _options_choose(hass, result["flow_id"], "bridge")
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "bridge"
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        user_input={
            CONF_BRIDGE_URL: "",
            CONF_LIVE_STREAM_URL: "",
            CONF_BRIDGE_INTERVAL: 10,
        },
    )
    assert result["type"] is FlowResultType.MENU

    result = await _options_choose(hass, result["flow_id"], "save")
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
        "live_detection": True,
        "sound_threshold_db": 60.0,
        "comfort_temperature_min": 17.0,
        "comfort_temperature_max": 25.0,
        "comfort_humidity_min": 30.0,
        "comfort_humidity_max": 65.0,
        "comfort_illuminance_max": 40.0,
        "comfort_ideal_temperature_min": 20.5,
        "comfort_ideal_temperature_max": 22.5,
        "comfort_ideal_humidity_min": 42.0,
        "comfort_ideal_humidity_max": 58.0,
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


async def test_options_alerts_temperature_fields_follow_fahrenheit(
    hass: HomeAssistant,
):
    """Temperature options are displayed and entered in Home Assistant's unit."""
    from homeassistant.util.unit_system import US_CUSTOMARY_SYSTEM

    from custom_components.owlet_connect.const import (
        CONF_COMFORT_HUMIDITY_MAX,
        CONF_COMFORT_HUMIDITY_MIN,
        CONF_COMFORT_IDEAL_HUMIDITY_MAX,
        CONF_COMFORT_IDEAL_HUMIDITY_MIN,
        CONF_COMFORT_IDEAL_TEMPERATURE_MAX,
        CONF_COMFORT_IDEAL_TEMPERATURE_MIN,
        CONF_COMFORT_ILLUMINANCE_MAX,
        CONF_COMFORT_TEMPERATURE_MAX,
        CONF_COMFORT_TEMPERATURE_MIN,
        CONF_LIVE_DETECTION,
        CONF_SOUND_THRESHOLD_DB,
    )

    hass.config.units = US_CUSTOMARY_SYSTEM
    entry = _make_entry()
    entry.add_to_hass(hass)
    result = await _open_options(hass, entry.entry_id)
    result = await _options_choose(hass, result["flow_id"], "alerts")
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "alerts"

    defaults: dict[str, object] = {}
    for marker in result["data_schema"].schema:
        key = getattr(marker, "schema", None)
        if isinstance(key, str):
            default = getattr(marker, "default", None)
            defaults[key] = default() if callable(default) else default
    # Sane defaults converted to Fahrenheit (61-79 F safe, 68-72 F ideal).
    assert defaults[CONF_COMFORT_TEMPERATURE_MIN] == 61.0
    assert defaults[CONF_COMFORT_TEMPERATURE_MAX] == 79.0
    assert defaults[CONF_COMFORT_IDEAL_TEMPERATURE_MIN] == 68.0
    assert defaults[CONF_COMFORT_IDEAL_TEMPERATURE_MAX] == 72.0

    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        user_input={
            CONF_LIVE_DETECTION: True,
            CONF_SOUND_THRESHOLD_DB: 50.0,
            CONF_COMFORT_TEMPERATURE_MIN: 61.0,
            CONF_COMFORT_TEMPERATURE_MAX: 77.0,
            CONF_COMFORT_HUMIDITY_MIN: 30.0,
            CONF_COMFORT_HUMIDITY_MAX: 60.0,
            CONF_COMFORT_ILLUMINANCE_MAX: 20.0,
            CONF_COMFORT_IDEAL_TEMPERATURE_MIN: 68.0,
            CONF_COMFORT_IDEAL_TEMPERATURE_MAX: 72.0,
            CONF_COMFORT_IDEAL_HUMIDITY_MIN: 40.0,
            CONF_COMFORT_IDEAL_HUMIDITY_MAX: 60.0,
        },
    )
    assert result["type"] is FlowResultType.MENU
    result = await _options_choose(hass, result["flow_id"], "save")
    await hass.async_block_till_done()
    assert result["type"] is FlowResultType.CREATE_ENTRY

    # Stored canonical values remain Celsius.
    assert entry.options[CONF_COMFORT_TEMPERATURE_MIN] == pytest.approx(16.11, abs=0.01)
    assert entry.options[CONF_COMFORT_TEMPERATURE_MAX] == 25.0
    assert entry.options[CONF_COMFORT_IDEAL_TEMPERATURE_MIN] == 20.0
    assert entry.options[CONF_COMFORT_IDEAL_TEMPERATURE_MAX] == pytest.approx(
        22.22, abs=0.01
    )
    assert entry.options[CONF_COMFORT_ILLUMINANCE_MAX] == 20.0
