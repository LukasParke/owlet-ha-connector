"""Home Assistant integration tests for Owlet Connect (config flow, setup, entities)."""

from __future__ import annotations

import pytest
from aioresponses import aioresponses
from homeassistant import config_entries
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.owlet_connect.const import (
    CONF_CLOUD_INTERVAL,
    CONF_ENABLE_AYLA,
    CONF_LIVE_INTERVAL,
    CONF_REGION,
    DOMAIN,
)
from custom_components.owlet_connect.diagnostics import (
    async_get_config_entry_diagnostics,
)

from .conftest import FIREBASE_SIGNIN, VITALS
from .helpers import (
    ACCOUNT_URL,
    IDENTITY_RE,
    MINI_URL,
    TOKEN_SIGN_IN_URL,
    register_ayla as _register_ayla,
    register_cloud as _register_cloud,
)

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
async def test_config_flow_creates_entry(hass: HomeAssistant):
    with aioresponses() as mocked:
        _register_cloud(mocked)
        _register_ayla(mocked)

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


async def test_config_flow_invalid_auth(hass: HomeAssistant):
    with aioresponses() as mocked:
        mocked.post(
            IDENTITY_RE,
            status=400,
            payload={"error": {"message": "INVALID_LOGIN_CREDENTIALS"}},
        )
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": config_entries.SOURCE_USER}
        )
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], user_input=USER_INPUT
        )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "invalid_auth"}


async def test_config_flow_account_not_found(hass: HomeAssistant):
    with aioresponses() as mocked:
        mocked.post(IDENTITY_RE, payload=FIREBASE_SIGNIN)
        mocked.get(ACCOUNT_URL, status=404, payload={"message": "not found"})
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": config_entries.SOURCE_USER}
        )
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], user_input=USER_INPUT
        )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "account_not_found"}


async def test_config_flow_cannot_connect(hass: HomeAssistant):
    with aioresponses() as mocked:
        mocked.post(IDENTITY_RE, status=503, payload={"error": {"message": "BACKEND"}})
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": config_entries.SOURCE_USER}
        )
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], user_input=USER_INPUT
        )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "cannot_connect"}


async def test_config_flow_already_configured(hass: HomeAssistant):
    entry = _make_entry()
    entry.add_to_hass(hass)
    with aioresponses() as mocked:
        _register_cloud(mocked)
        _register_ayla(mocked)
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
async def test_setup_entry_creates_cloud_and_sock_entities(hass: HomeAssistant):
    entry = _make_entry()
    entry.add_to_hass(hass)

    with aioresponses() as mocked:
        _register_cloud(mocked)
        _register_ayla(mocked)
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

    state = hass.states.get("sensor.owlet_smart_sock_3_skin_temperature_raw")
    assert state is not None
    assert state.state == "33"

    state = hass.states.get("sensor.owlet_smart_sock_3_sock_battery")
    assert state is not None
    assert state.state == "85"

    state = hass.states.get("sensor.owlet_smart_sock_3_sleep_state")
    assert state is not None
    assert state.state == "8"
    assert state.attributes["label"] == "light"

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


async def test_red_alarms_are_decoded(hass: HomeAssistant):
    entry = _make_entry()
    entry.add_to_hass(hass)
    vitals = {**VITALS, "alrt": 1 | 4}  # low oxygen + low heart rate (+ any red)

    with aioresponses() as mocked:
        _register_cloud(mocked)
        _register_ayla(mocked, vitals=vitals)
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    assert hass.states.get("binary_sensor.owlet_smart_sock_3_low_oxygen_alarm").state == "on"
    assert hass.states.get("binary_sensor.owlet_smart_sock_3_low_heart_rate_alarm").state == "on"
    assert hass.states.get("binary_sensor.owlet_smart_sock_3_red_alarm_any").state == "on"
    assert hass.states.get("binary_sensor.owlet_smart_sock_3_high_oxygen_alarm").state == "off"
    assert hass.states.get("binary_sensor.owlet_smart_sock_3_sensor_disconnected_alarm").state == "off"


async def test_setup_survives_ayla_outage(hass: HomeAssistant):
    entry = _make_entry()
    entry.add_to_hass(hass)

    with aioresponses() as mocked:
        _register_cloud(mocked)
        mocked.get(MINI_URL, status=500, payload={"error": "boom"}, repeat=True)
        mocked.post(TOKEN_SIGN_IN_URL, status=500, payload={"error": "boom"}, repeat=True)

        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    assert entry.state is config_entries.ConfigEntryState.LOADED
    state = hass.states.get("sensor.owlet_emma_total_sleep")
    assert state is not None
    assert state.state == "612"
    # No sock entities yet (Ayla unavailable), but the cloud ones exist.
    assert hass.states.get("sensor.owlet_smart_sock_3_oxygen_saturation") is None


async def test_entry_without_ayla_creates_only_cloud_entities(hass: HomeAssistant):
    entry = _make_entry(data={CONF_ENABLE_AYLA: False})
    entry.add_to_hass(hass)

    with aioresponses() as mocked:
        _register_cloud(mocked)
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    assert entry.state is config_entries.ConfigEntryState.LOADED
    assert hass.states.get("sensor.owlet_emma_total_sleep").state == "612"
    assert hass.states.get("sensor.owlet_smart_sock_3_oxygen_saturation") is None


async def test_options_flow_disables_ayla_and_reloads(hass: HomeAssistant):
    entry = _make_entry()
    entry.add_to_hass(hass)

    with aioresponses() as mocked:
        _register_cloud(mocked)
        _register_ayla(mocked)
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
                CONF_LIVE_INTERVAL: 45,
                CONF_CLOUD_INTERVAL: 600,
            },
        )
        await hass.async_block_till_done()

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert entry.options == {
        CONF_ENABLE_AYLA: False,
        CONF_LIVE_INTERVAL: 45,
        CONF_CLOUD_INTERVAL: 600,
    }
    assert entry.state is config_entries.ConfigEntryState.LOADED
    # Reloaded without Ayla: sock entities are no longer provided (HA restores
    # their registry entries as unavailable), cloud entities remain.
    sock_state = hass.states.get("sensor.owlet_smart_sock_3_oxygen_saturation")
    assert sock_state is None or sock_state.state == "unavailable"
    assert hass.states.get("sensor.owlet_emma_total_sleep").state == "612"


async def test_reauth_flow_updates_password(hass: HomeAssistant):
    entry = _make_entry(data={"password": "old-password"})
    entry.add_to_hass(hass)

    with aioresponses() as mocked:
        _register_cloud(mocked)
        _register_ayla(mocked)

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


async def test_setup_raises_reauth_on_bad_password(hass: HomeAssistant):
    entry = _make_entry(data={"password": "wrong-password"})
    entry.add_to_hass(hass)

    with aioresponses() as mocked:
        mocked.post(
            IDENTITY_RE,
            status=400,
            payload={"error": {"message": "INVALID_LOGIN_CREDENTIALS"}},
        )
        assert not await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    # HA starts a reauth flow when the entry fails with ConfigEntryAuthFailed.
    flows = hass.config_entries.flow.async_progress()
    assert any(flow["context"]["source"] == config_entries.SOURCE_REAUTH for flow in flows)


async def test_diagnostics_redacts_secrets(hass: HomeAssistant):
    entry = _make_entry()
    entry.add_to_hass(hass)

    with aioresponses() as mocked:
        _register_cloud(mocked)
        _register_ayla(mocked)
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

        diagnostics = await async_get_config_entry_diagnostics(hass, entry)

    assert diagnostics["entry"]["data"]["password"] == "**REDACTED**"
    assert diagnostics["entry"]["data"]["email"] == "**REDACTED**"
    assert diagnostics["entry"]["data"]["region"] == "prod"
    assert diagnostics["cloud"]["profiles"][0]["id"] == "profile-1"
    assert diagnostics["cloud"]["profiles"][0]["metrics"]["total_sleep_minutes"] == 612
    assert diagnostics["cloud"]["profiles"][0]["metrics"]["env_temperature_avg"] == 71.0
    ayla_entry = diagnostics["ayla"][0]
    assert ayla_entry["dsn"] == "A1B2C3D4"
    assert ayla_entry["vitals"]["ox"] == 98
