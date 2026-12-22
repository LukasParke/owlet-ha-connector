"""Shared aioresponses mock registrations for integration / CLI tests."""

from __future__ import annotations

import json
import re

from aioresponses import aioresponses

from .conftest import (
    ACCOUNT,
    AYLA_DEVICES,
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
    rf"https://accounts\.owletdata\.com/v2/accounts/{UID}/profiles/profile-1/insights.*"
)
SLEEP_WINDOW_URL = f"{PROD}/v2/accounts/{UID}/profiles/profile-1/sleep-window"
SLEEP_SESSIONS_RE = re.compile(
    rf"https://accounts\.owletdata\.com/v1/accounts/{UID}/profiles/profile-1/sleep-sessions.*"
)

IDENTITY_RE = re.compile(
    r"https://identitytoolkit\.googleapis\.com/v1/accounts:signInWithPassword"
)
MINI_URL = "https://ayla-sso.owletdata.com/mini/"
TOKEN_SIGN_IN_URL = (
    "https://user-field-1a2039d9.aylanetworks.com/api/v1/token_sign_in"
)
AYLA_DEVICES_URL = "https://ads-field-1a2039d9.aylanetworks.com/apiv1/devices.json"
AYLA_PROPS_RE = re.compile(
    r"https://ads-field-1a2039d9\.aylanetworks\.com/apiv1/dsns/A1B2C3D4/properties\.json.*"
)


def register_cloud(mocked: aioresponses) -> None:
    """Register all Owlet REST + Firebase auth responses (repeatable)."""
    mocked.post(IDENTITY_RE, payload=FIREBASE_SIGNIN, repeat=True)
    mocked.get(ACCOUNT_URL, payload=ACCOUNT, repeat=True)
    mocked.get(PROFILES_URL, payload={"profiles": PROFILES}, repeat=True)
    mocked.get(SERVICES_URL, payload={"services": SERVICES}, repeat=True)
    mocked.get(DEVICES_URL, payload={"devices": DEVICES}, repeat=True)
    mocked.get(INSIGHTS_RE, payload=INSIGHTS, repeat=True)
    mocked.get(SLEEP_WINDOW_URL, payload=SLEEP_WINDOW, repeat=True)
    mocked.get(SLEEP_SESSIONS_RE, payload=SLEEP_SESSIONS, repeat=True)


def register_ayla(mocked: aioresponses, vitals: dict | None = None) -> None:
    """Register all Ayla responses (repeatable)."""
    if vitals is None:
        vitals = VITALS
    mocked.get(MINI_URL, payload={"mini_token": "mini-token-1"}, repeat=True)
    mocked.post(TOKEN_SIGN_IN_URL, payload=AYLA_TOKEN, repeat=True)
    mocked.get(AYLA_DEVICES_URL, payload=AYLA_DEVICES, repeat=True)
    mocked.get(
        AYLA_PROPS_RE,
        payload=[
            {
                "property": {
                    "name": "REAL_TIME_VITALS",
                    "value": json.dumps(vitals),
                    "data_updated_at": "2026-12-22T10:00:00Z",
                }
            }
        ],
        repeat=True,
    )
