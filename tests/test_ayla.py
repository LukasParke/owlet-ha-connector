"""HTTP-level tests for OwletAylaClient (mini-token, sign-in, devices, properties)."""

from __future__ import annotations

import json
import re
from urllib.parse import parse_qs, urlsplit

import pytest
from aioresponses import CallbackResult, aioresponses

from custom_components.owlet_connect.ayla import (
    OwletAylaAuthError,
    OwletAylaClient,
    OwletAylaError,
)
from custom_components.owlet_connect.const import ENVIRONMENTS, REGION_EU, REGION_PROD

from .conftest import AYLA_DEVICES, AYLA_PROPERTIES, AYLA_TOKEN, VITALS

MINI_PROD = "https://ayla-sso.owletdata.com/mini/"
MINI_EU = "https://ayla-sso.eu.owletdata.com/mini/"
USER_PROD = "https://user-field-1a2039d9.aylanetworks.com"
ADS_PROD = "https://ads-field-1a2039d9.aylanetworks.com"
TOKEN_SIGN_IN = f"{USER_PROD}/api/v1/token_sign_in"
DEVICES_URL = f"{ADS_PROD}/apiv1/devices.json"
PROPERTIES_URL = f"{ADS_PROD}/apiv1/dsns/A1B2C3D4/properties.json"
DATAPOINT_URL = f"{ADS_PROD}/apiv1/dsns/A1B2C3D4/properties/ALRT_PAUSE_CMD/datapoints.json"


def _client(session, region=REGION_PROD, token="firebase-id-token-1"):
    async def provider():
        return token

    return OwletAylaClient(session, ENVIRONMENTS[region], provider)


async def test_ayla_sign_in_devices_and_properties(api_session):
    with aioresponses() as mocked:

        def mini(url, **kwargs):
            assert str(url) == MINI_PROD
            # The raw Firebase ID token is sent without a "Bearer " prefix.
            assert kwargs["headers"]["Authorization"] == "firebase-id-token-1"
            return CallbackResult(status=200, payload={"mini_token": "mini-token-1"})

        def sign_in(url, **kwargs):
            assert str(url) == TOKEN_SIGN_IN
            assert kwargs["json"] == {
                "token": "mini-token-1",
                "app_id": ENVIRONMENTS[REGION_PROD].ayla_app_id,
                "app_secret": ENVIRONMENTS[REGION_PROD].ayla_app_secret,
                "provider": "owl_id",
            }
            return CallbackResult(status=200, payload=AYLA_TOKEN)

        def devices(url, **kwargs):
            assert str(url) == DEVICES_URL
            assert kwargs["headers"]["Authorization"] == "auth_token ayla-access-token-1"
            return CallbackResult(status=200, payload=AYLA_DEVICES)

        def properties(url, **kwargs):
            parts = urlsplit(str(url))
            assert parts.path == "/apiv1/dsns/A1B2C3D4/properties.json"
            assert parse_qs(parts.query) == {"names[]": ["REAL_TIME_VITALS"]}
            assert kwargs["headers"]["Authorization"] == "auth_token ayla-access-token-1"
            return CallbackResult(status=200, payload=AYLA_PROPERTIES)

        mocked.get(MINI_PROD, callback=mini)
        mocked.post(TOKEN_SIGN_IN, callback=sign_in)
        mocked.get(DEVICES_URL, callback=devices)
        mocked.get(re.compile(r".*/properties\.json\?.*"), callback=properties)

        client = _client(api_session)
        devices = await client.async_get_devices()
        assert len(devices) == 1
        assert devices[0]["dsn"] == "A1B2C3D4"
        assert devices[0]["oem_model"] == "SMARTSOCK3"

        props = await client.async_get_properties("A1B2C3D4", ["REAL_TIME_VITALS"])
        prop = props["REAL_TIME_VITALS"]
        assert json.loads(prop["value"]) == VITALS
        assert prop["data_updated_at"] == "2026-12-22T10:00:00Z"


async def test_ayla_401_reauthenticates_and_retries(api_session):
    with aioresponses() as mocked:
        token2 = {**AYLA_TOKEN, "access_token": "ayla-access-token-2"}
        state = {"sign_ins": 0, "devices": 0}

        def sign_in(url, **kwargs):
            state["sign_ins"] += 1
            token = "mini-token-1" if state["sign_ins"] == 1 else "mini-token-2"
            assert kwargs["json"]["token"] == token
            return CallbackResult(
                status=200,
                payload=AYLA_TOKEN if state["sign_ins"] == 1 else token2,
            )

        def devices(url, **kwargs):
            state["devices"] += 1
            auth = kwargs["headers"]["Authorization"]
            if state["devices"] == 1:
                assert auth == "auth_token ayla-access-token-1"
                return CallbackResult(status=401, payload={"error": "unauthorized"})
            assert auth == "auth_token ayla-access-token-2"
            return CallbackResult(status=200, payload=AYLA_DEVICES)

        mocked.get(MINI_PROD, payload={"mini_token": "mini-token-1"})
        mocked.post(TOKEN_SIGN_IN, callback=sign_in)
        mocked.get(DEVICES_URL, callback=devices)
        mocked.get(DEVICES_URL, callback=devices)
        mocked.get(MINI_PROD, payload={"mini_token": "mini-token-2"})
        mocked.post(TOKEN_SIGN_IN, callback=sign_in)

        client = _client(api_session)
        devices = await client.async_get_devices()
        assert devices[0]["dsn"] == "A1B2C3D4"
        assert state == {"sign_ins": 2, "devices": 2}


async def test_ayla_mini_token_rejected_raises_auth_error(api_session):
    with aioresponses() as mocked:
        mocked.get(MINI_PROD, status=401, payload={"error": "invalid token"})
        mocked.post(TOKEN_SIGN_IN, payload=AYLA_TOKEN)
        client = _client(api_session)
        with pytest.raises(OwletAylaAuthError):
            await client.async_get_devices()


async def test_ayla_token_sign_in_rejected_raises_auth_error(api_session):
    with aioresponses() as mocked:
        mocked.get(MINI_PROD, payload={"mini_token": "mini-token-1"})
        mocked.post(TOKEN_SIGN_IN, status=401, payload={"error": "bad app"})
        client = _client(api_session)
        with pytest.raises(OwletAylaAuthError):
            await client.async_get_devices()


async def test_ayla_server_error_raises_ayla_error(api_session):
    with aioresponses() as mocked:
        mocked.get(MINI_PROD, payload={"mini_token": "mini-token-1"})
        mocked.post(TOKEN_SIGN_IN, payload=AYLA_TOKEN)
        mocked.get(DEVICES_URL, status=502, payload={"error": "bad gateway"})
        client = _client(api_session)
        with pytest.raises(OwletAylaError) as err:
            await client.async_get_devices()
        assert not isinstance(err.value, OwletAylaAuthError)


async def test_ayla_eu_hosts(api_session):
    with aioresponses() as mocked:
        eu_user = "https://user-field-eu-1a2039d9.aylanetworks.com"
        eu_ads = "https://ads-field-eu-1a2039d9.aylanetworks.com"

        def mini(url, **kwargs):
            assert str(url) == MINI_EU
            return CallbackResult(status=200, payload={"mini_token": "mini-eu"})

        def sign_in(url, **kwargs):
            assert str(url) == f"{eu_user}/api/v1/token_sign_in"
            assert kwargs["json"]["app_id"] == ENVIRONMENTS[REGION_EU].ayla_app_id
            return CallbackResult(status=200, payload=AYLA_TOKEN)

        def devices(url, **kwargs):
            assert str(url) == f"{eu_ads}/apiv1/devices.json"
            return CallbackResult(status=200, payload=AYLA_DEVICES)

        mocked.get(MINI_EU, callback=mini)
        mocked.post(f"{eu_user}/api/v1/token_sign_in", callback=sign_in)
        mocked.get(f"{eu_ads}/apiv1/devices.json", callback=devices)

        client = _client(api_session, REGION_EU)
        devices = await client.async_get_devices()
        assert devices[0]["dsn"] == "A1B2C3D4"


async def test_ayla_write_property(api_session):
    with aioresponses() as mocked:
        mocked.get(MINI_PROD, payload={"mini_token": "mini-token-1"})
        mocked.post(TOKEN_SIGN_IN, payload=AYLA_TOKEN)

        def datapoint(url, **kwargs):
            assert str(url) == DATAPOINT_URL
            assert kwargs["json"] == {"datapoint": {"value": '{"ts": 1, "val": "true"}'}}
            return CallbackResult(status=200, payload={"datapoint": {"value": '{"ts": 1, "val": "true"}'}})

        mocked.post(DATAPOINT_URL, callback=datapoint)
        client = _client(api_session)
        result = await client.async_write_property(
            "A1B2C3D4", "ALRT_PAUSE_CMD", {"ts": 1, "val": "true"}
        )
        assert result["datapoint"]["value"] == '{"ts": 1, "val": "true"}'
