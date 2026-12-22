"""Shared request mocks (Home Assistant ``aioclient_mock``) for tests."""

from __future__ import annotations

import json
import re
from typing import Any, Callable

from pytest_homeassistant_custom_component.test_util.aiohttp import (
    AiohttpClientMocker,
    AiohttpClientMockResponse,
)

from .conftest import (
    ACCOUNT,
    AYLA_DEVICES,
    AYLA_PROPERTIES,
    AYLA_TOKEN,
    DEVICES,
    FIREBASE_SIGNIN,
    INSIGHTS,
    PROFILES,
    SERVICES,
    SLEEP_SESSIONS,
    SLEEP_WINDOW,
    VITALS,
)

PROD = "https://accounts.owletdata.com"
UID = "uid-123456"
ACCOUNT_URL = f"{PROD}/v2/accounts/{UID}"
PROFILES_URL = f"{PROD}/v2/accounts/{UID}/profiles"
SERVICES_URL = f"{PROD}/v2/accounts/{UID}/services"
DEVICES_URL = f"{PROD}/v2/accounts/{UID}/devices"
INSIGHTS_RE = re.compile(
    rf"https://accounts\.owletdata\.com/v2/accounts/{UID}/profiles/profile-1/insights\?.*"
)
SLEEP_WINDOW_URL = f"{PROD}/v2/accounts/{UID}/profiles/profile-1/sleep-window"
SLEEP_SESSIONS_RE = re.compile(
    rf"https://accounts\.owletdata\.com/v1/accounts/{UID}/profiles/profile-1/sleep-sessions\?.*"
)

IDENTITY_RE = re.compile(
    r"https://identitytoolkit\.googleapis\.com/v1/accounts:signInWithPassword\?.*"
)
TOKEN_RE = re.compile(r"https://securetoken\.googleapis\.com/v1/token\?.*")
MINI_URL = "https://ayla-sso.owletdata.com/mini/"
TOKEN_SIGN_IN_URL = (
    "https://user-field-1a2039d9.aylanetworks.com/api/v1/token_sign_in"
)
AYLA_DEVICES_URL = "https://ads-field-1a2039d9.aylanetworks.com/apiv1/devices.json"
ADS_DEVICE = "https://ads-field-1a2039d9.aylanetworks.com/apiv1/dsns/A1B2C3D4"
AYLA_PROPS_URL = f"{ADS_DEVICE}/properties.json"
AYLA_PROPS_RE = re.compile(
    r"https://ads-field-1a2039d9\.aylanetworks\.com/apiv1/dsns/A1B2C3D4/properties\.json(\?.*)?$"
)
AYLA_ACTIVATE_URL = f"{ADS_DEVICE}/properties/APP_ACTIVE/datapoints.json"
AYLA_BASE_STATION_CMD_URL = f"{ADS_DEVICE}/properties/BASE_STATION_ON_CMD/datapoints.json"
AYLA_DEVICE_PROPS_URL = re.compile(
    r"https://ads-field-1a2039d9\.aylanetworks\.com/apiv1/dsns/([^/]+)/properties\.json(\?.*)?$"
)
AYLA_ACTIVATE_RE = re.compile(
    r"https://ads-field-1a2039d9\.aylanetworks\.com/apiv1/dsns/([^/]+)/properties/APP_ACTIVE/datapoints\.json$"
)


def sequence(*responses: dict[str, Any]) -> Callable[..., Any]:
    """Build an ``aioclient_mock`` side_effect returning responses in order.

    Each item is a kwargs dict for ``AiohttpClientMockResponse`` (e.g.
    ``{"json": {...}}``, ``{"status": 401, "json": {...}}``).
    """
    items = list(responses)

    async def side_effect(method: str, url: Any, data: Any):
        if not items:
            raise AssertionError(f"Unexpected extra request: {method} {url}")
        kwargs = items.pop(0)
        return AiohttpClientMockResponse(method=method, url=url, **kwargs)

    return side_effect


def register_cloud(mock: AiohttpClientMocker, *, insights: dict | None = None) -> None:
    """Register all Owlet REST + Firebase auth responses (reusable)."""
    mock.post(IDENTITY_RE, json=FIREBASE_SIGNIN)
    mock.get(ACCOUNT_URL, json=ACCOUNT)
    mock.get(PROFILES_URL, json={"profiles": PROFILES})
    mock.get(SERVICES_URL, json={"services": SERVICES})
    mock.get(DEVICES_URL, json={"devices": DEVICES})
    mock.get(INSIGHTS_RE, json=insights if insights is not None else INSIGHTS)
    mock.get(SLEEP_WINDOW_URL, json=SLEEP_WINDOW)
    mock.get(SLEEP_SESSIONS_RE, json=SLEEP_SESSIONS)


def register_ayla(mock: AiohttpClientMocker, vitals: dict | None = None) -> None:
    """Register all Ayla responses for the Dream Sock device (reusable)."""
    if vitals is None:
        vitals = VITALS
    props = [
        {
            "property": {
                "name": "REAL_TIME_VITALS",
                "value": json.dumps(vitals),
                "data_updated_at": "2026-12-22T10:00:00Z",
            }
        },
        {"property": {"name": "APP_ACTIVE", "value": 1}},
    ]
    mock.get(MINI_URL, json={"mini_token": "mini-token-1"})
    mock.post(TOKEN_SIGN_IN_URL, json=AYLA_TOKEN)
    mock.get(AYLA_DEVICES_URL, json=AYLA_DEVICES)
    mock.post(AYLA_ACTIVATE_RE, json={"datapoint": {"value": 1}})
    mock.post(
        re.compile(
            r"https://ads-field-1a2039d9\.aylanetworks\.com/apiv1/dsns/A1B2C3D4/properties/BASE_STATION_ON_CMD/datapoints\.json$"
        ),
        json={"datapoint": {"value": 1}},
    )
    mock.get(AYLA_PROPS_URL, json=props)
