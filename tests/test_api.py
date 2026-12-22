"""HTTP-level tests for OwletApiClient using aioresponses."""

from __future__ import annotations

import re
from datetime import date
from urllib.parse import parse_qs, urlsplit

import pytest
from aioresponses import CallbackResult, aioresponses

from custom_components.owlet_connect.api import (
    OwletAccountNotFoundError,
    OwletApiClient,
    OwletApiError,
    OwletAuthError,
)
from custom_components.owlet_connect.const import ENVIRONMENTS, REGION_EU, REGION_PROD

from .conftest import (
    ACCOUNT,
    FIREBASE_REFRESH,
    FIREBASE_SIGNIN,
    INSIGHTS,
    PROFILES,
    SERVICES,
    SLEEP_SESSIONS,
    SLEEP_WINDOW,
)

IDENTITY_RE = re.compile(
    r"https://identitytoolkit\.googleapis\.com/v1/accounts:signInWithPassword"
)
TOKEN_RE = re.compile(r"https://securetoken\.googleapis\.com/v1/token")
PROD_BASE = "https://accounts.owletdata.com"
EU_BASE = "https://accounts.eu.owletdata.com"
ACCOUNT_URL = f"{PROD_BASE}/v2/accounts/uid-123456"
SLEEP_WINDOW_URL = f"{PROD_BASE}/v2/accounts/uid-123456/profiles/profile-1/sleep-window"


def _make_client(session, region=REGION_PROD):
    return OwletApiClient(session, ENVIRONMENTS[region], "test@example.com", "secret")


async def _signed_in_client(mocked: aioresponses, session, region=REGION_PROD):
    mocked.post(IDENTITY_RE, payload=FIREBASE_SIGNIN)
    client = _make_client(session, region)
    await client.async_login()
    return client


async def test_login_uses_prod_firebase_key_and_uid(api_session):
    with aioresponses() as mocked:

        def identity(url, **kwargs):
            assert kwargs["params"]["key"] == ENVIRONMENTS[REGION_PROD].firebase_api_key
            assert kwargs["json"] == {
                "email": "test@example.com",
                "password": "secret",
                "returnSecureToken": True,
            }
            return CallbackResult(status=200, payload=FIREBASE_SIGNIN)

        mocked.post(IDENTITY_RE, callback=identity)
        client = _make_client(api_session)
        await client.async_login()
        assert client.uid == "uid-123456"
        assert client.email == "test@example.com"


async def test_login_invalid_credentials_raises_auth_error(api_session):
    with aioresponses() as mocked:
        mocked.post(
            IDENTITY_RE,
            status=400,
            payload={"error": {"code": 400, "message": "INVALID_LOGIN_CREDENTIALS"}},
        )
        client = _make_client(api_session)
        with pytest.raises(OwletAuthError):
            await client.async_login()


async def test_login_other_error_raises_api_error(api_session):
    with aioresponses() as mocked:
        mocked.post(
            IDENTITY_RE,
            status=500,
            payload={"error": {"code": 500, "message": "INTERNAL_ERROR"}},
        )
        client = _make_client(api_session)
        with pytest.raises(OwletApiError) as err:
            await client.async_login()
        assert not isinstance(err.value, OwletAuthError)


async def test_account_request_uses_bearer_token(api_session):
    with aioresponses() as mocked:
        client = await _signed_in_client(mocked, api_session)

        def account(url, **kwargs):
            assert str(url) == ACCOUNT_URL
            assert kwargs["headers"]["Authorization"] == "Bearer firebase-id-token-1"
            return CallbackResult(status=200, payload=ACCOUNT)

        mocked.get(ACCOUNT_URL, callback=account)
        account_data = await client.async_get_account()
        assert account_data["email"] == "test@example.com"


async def test_account_404_raises_not_found(api_session):
    with aioresponses() as mocked:
        client = await _signed_in_client(mocked, api_session)
        mocked.get(ACCOUNT_URL, status=404, payload={"message": "not found"})
        with pytest.raises(OwletAccountNotFoundError):
            await client.async_get_account()


async def test_401_triggers_token_refresh_and_retry(api_session):
    with aioresponses() as mocked:
        client = await _signed_in_client(mocked, api_session)

        def refresh(url, **kwargs):
            assert kwargs["params"]["key"] == ENVIRONMENTS[REGION_PROD].firebase_api_key
            assert kwargs["data"] == {
                "grant_type": "refresh_token",
                "refresh_token": "firebase-refresh-token-1",
            }
            return CallbackResult(status=200, payload=FIREBASE_REFRESH)

        def account_ok(url, **kwargs):
            assert kwargs["headers"]["Authorization"] == "Bearer firebase-id-token-2"
            return CallbackResult(status=200, payload=ACCOUNT)

        mocked.get(ACCOUNT_URL, status=401, payload={"message": "Unauthorized"})
        mocked.post(TOKEN_RE, callback=refresh)
        mocked.get(ACCOUNT_URL, callback=account_ok)

        account_data = await client.async_get_account()
        assert account_data["email"] == "test@example.com"


async def test_refresh_failure_falls_back_to_password_login(api_session):
    with aioresponses() as mocked:
        client = await _signed_in_client(mocked, api_session)
        second_login = {**FIREBASE_SIGNIN, "idToken": "firebase-id-token-3"}

        def account_ok(url, **kwargs):
            assert kwargs["headers"]["Authorization"] == "Bearer firebase-id-token-3"
            return CallbackResult(status=200, payload=ACCOUNT)

        mocked.get(ACCOUNT_URL, status=401, payload={"message": "Unauthorized"})
        mocked.post(TOKEN_RE, status=400, payload={"error": {"message": "TOKEN_EXPIRED"}})
        mocked.post(IDENTITY_RE, payload=second_login)
        mocked.get(ACCOUNT_URL, callback=account_ok)

        account_data = await client.async_get_account()
        assert account_data["email"] == "test@example.com"


async def test_refresh_failure_with_bad_password_raises_auth_error(api_session):
    with aioresponses() as mocked:
        client = await _signed_in_client(mocked, api_session)
        mocked.get(ACCOUNT_URL, status=401, payload={"message": "Unauthorized"})
        mocked.post(TOKEN_RE, status=400, payload={"error": {"message": "TOKEN_EXPIRED"}})
        mocked.post(
            IDENTITY_RE,
            status=400,
            payload={"error": {"message": "INVALID_LOGIN_CREDENTIALS"}},
        )
        with pytest.raises(OwletAuthError):
            await client.async_get_account()


async def test_eu_environment_uses_eu_hosts_and_key(api_session):
    with aioresponses() as mocked:

        def identity(url, **kwargs):
            assert kwargs["params"]["key"] == ENVIRONMENTS[REGION_EU].firebase_api_key
            return CallbackResult(status=200, payload=FIREBASE_SIGNIN)

        def account(url, **kwargs):
            assert str(url) == f"{EU_BASE}/v2/accounts/uid-123456"
            return CallbackResult(status=200, payload=ACCOUNT)

        mocked.post(IDENTITY_RE, callback=identity)
        mocked.get(f"{EU_BASE}/v2/accounts/uid-123456", callback=account)
        client = _make_client(api_session, REGION_EU)
        await client.async_login()
        await client.async_get_account()


async def test_profiles_services_devices_and_404_tolerance(api_session):
    with aioresponses() as mocked:
        client = await _signed_in_client(mocked, api_session)
        mocked.get(f"{PROD_BASE}/v2/accounts/uid-123456/profiles", payload={"profiles": PROFILES})
        mocked.get(f"{PROD_BASE}/v2/accounts/uid-123456/services", payload={"services": SERVICES})
        mocked.get(
            f"{PROD_BASE}/v2/accounts/uid-123456/devices",
            status=404,
            payload={"message": "not found"},
        )

        profiles = await client.async_get_profiles()
        services = await client.async_get_services()
        devices = await client.async_get_devices()

        assert profiles[0]["id"] == "profile-1"
        assert services[0]["device"]["dsn"] == "A1B2C3D4"
        assert devices == []


async def test_insights_query_params(api_session):
    with aioresponses() as mocked:
        client = await _signed_in_client(mocked, api_session)

        def insights(url, **kwargs):
            parts = urlsplit(str(url))
            assert parts.path == "/v2/accounts/uid-123456/profiles/profile-1/insights"
            query = parse_qs(parts.query)
            assert query["timeZone"] == ["America/New_York"]
            assert query["morningReportStartDate"] == ["2026-12-15"]
            assert query["morningReportEndDate"] == ["2026-12-22"]
            assert query["temperatureUnit"] == ["C"]
            for flag in (
                "healthSummary",
                "morningReports",
                "cameraSummary",
                "morningReportDates",
                "sleepSummary",
                "cryReports",
            ):
                assert query[flag] == ["true"]
            return CallbackResult(status=200, payload=INSIGHTS)

        mocked.get(
            re.compile(
                r"https://accounts\.owletdata\.com/v2/accounts/uid-123456/profiles/profile-1/insights\?.*"
            ),
            callback=insights,
        )
        result = await client.async_get_insights(
            "profile-1",
            time_zone="America/New_York",
            start_date=date(2026, 12, 15),
            end_date=date(2026, 12, 22),
            temperature_unit="C",
        )
        assert result["healthSummary"]["sockWearingScore"] == 92


async def test_sleep_window_and_sessions_optional_endpoints(api_session):
    with aioresponses() as mocked:
        client = await _signed_in_client(mocked, api_session)

        def sessions(url, **kwargs):
            parts = urlsplit(str(url))
            assert parts.path == "/v1/accounts/uid-123456/profiles/profile-1/sleep-sessions"
            query = parse_qs(parts.query)
            assert query == {
                "timeZone": ["UTC"],
                "startDate": ["2026-12-20"],
                "endDate": ["2026-12-22"],
            }
            return CallbackResult(status=200, payload=SLEEP_SESSIONS)

        mocked.get(SLEEP_WINDOW_URL, status=404, payload={"message": "no prediction"})
        mocked.get(
            re.compile(
                r"https://accounts\.owletdata\.com/v1/accounts/uid-123456/profiles/profile-1/sleep-sessions\?.*"
            ),
            callback=sessions,
        )

        assert await client.async_get_sleep_window("profile-1") is None
        result = await client.async_get_sleep_sessions(
            "profile-1",
            time_zone="UTC",
            start_date=date(2026, 12, 20),
            end_date=date(2026, 12, 22),
        )
        assert len(result["owletDays"]) == 2


async def test_sleep_window_payload(api_session):
    with aioresponses() as mocked:
        client = await _signed_in_client(mocked, api_session)
        mocked.get(SLEEP_WINDOW_URL, payload=SLEEP_WINDOW)
        window = await client.async_get_sleep_window("profile-1")
        assert window["predictionId"] == "pred-1"
