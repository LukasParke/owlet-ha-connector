"""HTTP-level tests for OwletAylaClient (mini-token, sign-in, devices, properties)."""

from __future__ import annotations

import json
from urllib.parse import parse_qs, urlsplit

import pytest

from custom_components.owlet_connect.ayla import (
    OwletAylaAuthError,
    OwletAylaClient,
    OwletAylaError,
)
from custom_components.owlet_connect.const import ENVIRONMENTS, REGION_EU, REGION_PROD

from .conftest import AYLA_DEVICES, AYLA_PROPERTIES, AYLA_TOKEN, VITALS
from .helpers import (
    AYLA_ACTIVATE_URL,
    AYLA_DEVICES_URL,
    AYLA_PROPS_RE,
    AYLA_PROPS_URL,
    MINI_URL,
    TOKEN_SIGN_IN_URL,
    sequence,
)

ADS_PROD = "https://ads-field-1a2039d9.aylanetworks.com"
MINI_EU = "https://ayla-sso.eu.owletdata.com/mini/"
USER_EU = "https://user-field-eu-1a2039d9.aylanetworks.com"
ADS_EU = "https://ads-field-eu-1a2039d9.aylanetworks.com"
DATAPOINT_URL = (
    f"{ADS_PROD}/apiv1/dsns/A1B2C3D4/properties/ALRT_PAUSE_CMD/datapoints.json"
)


def _client(session, region=REGION_PROD, token="firebase-id-token-1"):
    async def provider():
        return token

    return OwletAylaClient(session, ENVIRONMENTS[region], provider)


def _calls(aioclient_mock, method: str | None = None, path: str | None = None):
    """Return recorded calls as (method, str(url), data, headers) tuples."""
    result = []
    for call_method, url, data, headers in aioclient_mock.mock_calls:
        call_path = urlsplit(str(url)).path
        if method is not None and call_method.upper() != method:
            continue
        if path is not None and call_path != path:
            continue
        result.append((call_method.upper(), str(url), data, headers))
    return result


async def test_ayla_sign_in_devices_and_properties(aioclient_mock, api_session):
    aioclient_mock.get(MINI_URL, json={"mini_token": "mini-token-1"})
    aioclient_mock.post(TOKEN_SIGN_IN_URL, json=AYLA_TOKEN)
    aioclient_mock.get(AYLA_DEVICES_URL, json=AYLA_DEVICES)
    aioclient_mock.post(AYLA_ACTIVATE_URL, json={"datapoint": {"value": 1}})
    aioclient_mock.get(AYLA_PROPS_RE, json=AYLA_PROPERTIES)

    client = _client(api_session)
    devices = await client.async_get_devices()
    assert len(devices) == 1
    assert devices[0]["dsn"] == "A1B2C3D4"
    assert devices[0]["oem_model"] == "SMARTSOCK3"

    props = await client.async_get_properties("A1B2C3D4", ["REAL_TIME_VITALS"])
    prop = props["REAL_TIME_VITALS"]
    assert json.loads(prop["value"]) == VITALS
    assert prop["data_updated_at"] == "2026-12-22T10:00:00Z"

    # APP_ACTIVE=1 is posted before the properties request ...
    activate_calls = _calls(aioclient_mock, "POST", "/apiv1/dsns/A1B2C3D4/properties/APP_ACTIVE/datapoints.json")
    assert len(activate_calls) == 1
    assert activate_calls[0][2] == {"datapoint": {"metadata": {}, "value": 1}}

    # 1) mini-token: raw Firebase ID token in Authorization (no "Bearer " prefix)
    mini_calls = _calls(aioclient_mock, "GET", "/mini/")
    assert len(mini_calls) == 1
    assert mini_calls[0][1] == MINI_URL
    assert mini_calls[0][3]["Authorization"] == "firebase-id-token-1"

    # 2) token_sign_in: mini token + app identity + provider "owl_id"
    sign_in_calls = _calls(aioclient_mock, "POST", "/api/v1/token_sign_in")
    assert len(sign_in_calls) == 1
    assert sign_in_calls[0][2] == {
        "token": "mini-token-1",
        "app_id": ENVIRONMENTS[REGION_PROD].ayla_app_id,
        "app_secret": ENVIRONMENTS[REGION_PROD].ayla_app_secret,
        "provider": "owl_id",
    }

    # 3) device call: "auth_token <access_token>"
    device_calls = _calls(aioclient_mock, "GET", "/apiv1/devices.json")
    assert device_calls[0][3]["Authorization"] == "auth_token ayla-access-token-1"

    # 4) properties call: names[] query parameter
    prop_calls = _calls(aioclient_mock, "GET")
    prop_calls = [c for c in prop_calls if c[1].split("?")[0].endswith("/properties.json")]
    assert len(prop_calls) == 1
    parts = urlsplit(prop_calls[0][1])
    assert parts.path == "/apiv1/dsns/A1B2C3D4/properties.json"
    assert parse_qs(parts.query) == {"names[]": ["REAL_TIME_VITALS"]}


async def test_ayla_401_reauthenticates_and_retries(aioclient_mock, api_session):
    token2 = {**AYLA_TOKEN, "access_token": "ayla-access-token-2"}
    aioclient_mock.get(
        MINI_URL,
        side_effect=sequence(
            {"json": {"mini_token": "mini-token-1"}},
            {"json": {"mini_token": "mini-token-2"}},
        ),
    )
    aioclient_mock.post(
        TOKEN_SIGN_IN_URL,
        side_effect=sequence({"json": AYLA_TOKEN}, {"json": token2}),
    )
    aioclient_mock.get(
        AYLA_DEVICES_URL,
        side_effect=sequence(
            {"status": 401, "json": {"error": "unauthorized"}},
            {"json": AYLA_DEVICES},
        ),
    )

    client = _client(api_session)
    devices = await client.async_get_devices()
    assert devices[0]["dsn"] == "A1B2C3D4"

    # Two sign-ins with different mini tokens / access tokens.
    sign_in_calls = _calls(aioclient_mock, "POST", "/api/v1/token_sign_in")
    assert [c[2]["token"] for c in sign_in_calls] == ["mini-token-1", "mini-token-2"]
    device_calls = _calls(aioclient_mock, "GET", "/apiv1/devices.json")
    assert [c[3]["Authorization"] for c in device_calls] == [
        "auth_token ayla-access-token-1",
        "auth_token ayla-access-token-2",
    ]


async def test_ayla_mini_token_rejected_raises_auth_error(aioclient_mock, api_session):
    aioclient_mock.get(MINI_URL, status=401, json={"error": "invalid token"})
    client = _client(api_session)
    with pytest.raises(OwletAylaAuthError):
        await client.async_get_devices()


async def test_ayla_token_sign_in_rejected_raises_auth_error(aioclient_mock, api_session):
    aioclient_mock.get(MINI_URL, json={"mini_token": "mini-token-1"})
    aioclient_mock.post(TOKEN_SIGN_IN_URL, status=401, json={"error": "bad app"})
    client = _client(api_session)
    with pytest.raises(OwletAylaAuthError):
        await client.async_get_devices()


async def test_ayla_server_error_raises_ayla_error(aioclient_mock, api_session):
    aioclient_mock.get(MINI_URL, json={"mini_token": "mini-token-1"})
    aioclient_mock.post(TOKEN_SIGN_IN_URL, json=AYLA_TOKEN)
    aioclient_mock.get(AYLA_DEVICES_URL, status=502, json={"error": "bad gateway"})
    client = _client(api_session)
    with pytest.raises(OwletAylaError) as err:
        await client.async_get_devices()
    assert not isinstance(err.value, OwletAylaAuthError)


async def test_ayla_eu_hosts(aioclient_mock, api_session):
    aioclient_mock.get(MINI_EU, json={"mini_token": "mini-eu"})
    aioclient_mock.post(f"{USER_EU}/api/v1/token_sign_in", json=AYLA_TOKEN)
    aioclient_mock.get(f"{ADS_EU}/apiv1/devices.json", json=AYLA_DEVICES)

    client = _client(api_session, REGION_EU)
    devices = await client.async_get_devices()
    assert devices[0]["dsn"] == "A1B2C3D4"

    sign_in_calls = _calls(aioclient_mock, "POST", "/api/v1/token_sign_in")
    assert sign_in_calls[0][2]["app_id"] == ENVIRONMENTS[REGION_EU].ayla_app_id
    assert sign_in_calls[0][1].startswith(USER_EU)
    device_calls = _calls(aioclient_mock, "GET", "/apiv1/devices.json")
    assert device_calls[0][1] == f"{ADS_EU}/apiv1/devices.json"


async def test_ayla_write_property(aioclient_mock, api_session):
    aioclient_mock.get(MINI_URL, json={"mini_token": "mini-token-1"})
    aioclient_mock.post(TOKEN_SIGN_IN_URL, json=AYLA_TOKEN)
    aioclient_mock.post(DATAPOINT_URL, json={"datapoint": {"value": "ok"}})

    client = _client(api_session)
    result = await client.async_write_property(
        "A1B2C3D4", "ALRT_PAUSE_CMD", {"ts": 1, "val": "true"}
    )
    assert result["datapoint"]["value"] == "ok"

    calls = _calls(aioclient_mock, "POST", "/apiv1/dsns/A1B2C3D4/properties/ALRT_PAUSE_CMD/datapoints.json")
    assert len(calls) == 1
    assert calls[0][2] == {
        "datapoint": {"metadata": {}, "value": '{"ts": 1, "val": "true"}'}
    }
    assert calls[0][3]["Authorization"] == "auth_token ayla-access-token-1"


async def test_ayla_get_properties_full_list(aioclient_mock, api_session):
    aioclient_mock.get(MINI_URL, json={"mini_token": "mini-token-1"})
    aioclient_mock.post(TOKEN_SIGN_IN_URL, json=AYLA_TOKEN)
    aioclient_mock.post(AYLA_ACTIVATE_URL, json={"datapoint": {"value": 1}})
    aioclient_mock.get(AYLA_PROPS_URL, json=AYLA_PROPERTIES)

    client = _client(api_session)
    props = await client.async_get_properties("A1B2C3D4")
    assert "REAL_TIME_VITALS" in props
    assert "APP_ACTIVE" in props

    prop_calls = _calls(aioclient_mock, "GET", "/apiv1/dsns/A1B2C3D4/properties.json")
    assert len(prop_calls) == 1
    assert prop_calls[0][1] == AYLA_PROPS_URL  # no names[] filter


async def test_ayla_set_base_station(aioclient_mock, api_session):
    aioclient_mock.get(MINI_URL, json={"mini_token": "mini-token-1"})
    aioclient_mock.post(TOKEN_SIGN_IN_URL, json=AYLA_TOKEN)
    aioclient_mock.post(AYLA_ACTIVATE_URL, json={"datapoint": {"value": 1}})
    aioclient_mock.post(
        f"{ADS_PROD}/apiv1/dsns/A1B2C3D4/properties/BASE_STATION_ON_CMD/datapoints.json",
        json={"datapoint": {"value": 1}},
    )

    client = _client(api_session)
    await client.async_set_base_station("A1B2C3D4", False)

    cmd_url = f"{ADS_PROD}/apiv1/dsns/A1B2C3D4/properties/BASE_STATION_ON_CMD/datapoints.json"
    calls = _calls(aioclient_mock, "POST", "/apiv1/dsns/A1B2C3D4/properties/BASE_STATION_ON_CMD/datapoints.json")
    assert len(calls) == 1
    assert calls[0][1] == cmd_url
    value = calls[0][2]["datapoint"]["value"]
    payload = json.loads(value)
    assert payload["val"] == "false"
    assert isinstance(payload["ts"], int)


async def test_ayla_sign_in_falls_back_to_secondary_app_identity(
    aioclient_mock, api_session
):
    aioclient_mock.get(MINI_URL, json={"mini_token": "mini-token-1"})
    aioclient_mock.post(
        TOKEN_SIGN_IN_URL,
        side_effect=sequence(
            {"status": 401, "json": {"error": "bad app"}},
            {"json": AYLA_TOKEN},
        ),
    )
    aioclient_mock.get(AYLA_DEVICES_URL, json=AYLA_DEVICES)

    client = _client(api_session)
    devices = await client.async_get_devices()
    assert devices[0]["dsn"] == "A1B2C3D4"

    sign_ins = _calls(aioclient_mock, "POST", "/api/v1/token_sign_in")
    assert len(sign_ins) == 2
    assert sign_ins[0][2]["app_id"] == ENVIRONMENTS[REGION_PROD].ayla_app_id
    fallback_id = ENVIRONMENTS[REGION_PROD].ayla_fallback_apps[0][0]
    assert sign_ins[1][2]["app_id"] == fallback_id
    assert sign_ins[1][2]["token"] == "mini-token-1"
