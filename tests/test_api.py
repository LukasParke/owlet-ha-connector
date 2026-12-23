"""HTTP-level tests for OwletApiClient (aioclient_mock)."""

from __future__ import annotations

from datetime import date
from urllib.parse import parse_qs, urlsplit

import pytest

from custom_components.owlet_connect.api import (
    OwletAccountNotFoundError,
    OwletApiClient,
    OwletApiError,
    OwletAuthError,
    _accept_language,
)
from custom_components.owlet_connect.const import ENVIRONMENTS, REGION_EU, REGION_PROD

from .conftest import (
    ACCOUNT,
    CLIPS,
    FIREBASE_REFRESH,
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
    EVENTS_RE,
    IDENTITY_RE,
    INSIGHTS_RE,
    PROD,
    SLEEP_SESSIONS_RE,
    SLEEP_WINDOW_URL,
    TOKEN_RE,
    sequence,
)

EU_BASE = "https://accounts.eu.owletdata.com"


def _make_client(session, region=REGION_PROD):
    return OwletApiClient(session, ENVIRONMENTS[region], "test@example.com", "secret")


async def _signed_in_client(aioclient_mock, session, region=REGION_PROD):
    aioclient_mock.post(IDENTITY_RE, json=FIREBASE_SIGNIN)
    client = _make_client(session, region)
    await client.async_login()
    # Drop the login mock/call so assertions only see the calls under test.
    aioclient_mock.clear_requests()
    return client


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


async def test_login_uses_prod_firebase_key_and_uid(aioclient_mock, api_session):
    aioclient_mock.post(IDENTITY_RE, json=FIREBASE_SIGNIN)
    client = _make_client(api_session)
    await client.async_login()

    assert client.uid == "uid-123456"
    assert client.email == "test@example.com"

    calls = _calls(aioclient_mock, "POST")
    assert len(calls) == 1
    _, url, data, _ = calls[0]
    parts = urlsplit(url)
    assert parts.path == "/v1/accounts:signInWithPassword"
    assert parse_qs(parts.query) == {
        "key": [ENVIRONMENTS[REGION_PROD].firebase_api_key]
    }
    assert data == {
        "email": "test@example.com",
        "password": "secret",
        "returnSecureToken": True,
    }


async def test_login_invalid_credentials_raises_auth_error(api_session, aioclient_mock):
    aioclient_mock.post(
        IDENTITY_RE,
        status=400,
        json={"error": {"code": 400, "message": "INVALID_LOGIN_CREDENTIALS"}},
    )
    client = _make_client(api_session)
    with pytest.raises(OwletAuthError):
        await client.async_login()


async def test_login_other_error_raises_api_error(api_session, aioclient_mock):
    aioclient_mock.post(
        IDENTITY_RE,
        status=500,
        json={"error": {"code": 500, "message": "INTERNAL_ERROR"}},
    )
    client = _make_client(api_session)
    with pytest.raises(OwletApiError) as err:
        await client.async_login()
    assert not isinstance(err.value, OwletAuthError)


async def test_account_request_uses_bearer_token(aioclient_mock, api_session):
    client = await _signed_in_client(aioclient_mock, api_session)
    aioclient_mock.get(ACCOUNT_URL, json=ACCOUNT)

    account_data = await client.async_get_account()
    assert account_data["email"] == "test@example.com"

    calls = _calls(aioclient_mock, "GET")
    assert len(calls) == 1
    _, url, data, headers = calls[0]
    assert url == ACCOUNT_URL
    assert data is None
    assert headers["Authorization"] == "Bearer firebase-id-token-1"


async def test_account_404_raises_not_found(aioclient_mock, api_session):
    client = await _signed_in_client(aioclient_mock, api_session)
    aioclient_mock.get(ACCOUNT_URL, status=404, json={"message": "not found"})
    with pytest.raises(OwletAccountNotFoundError):
        await client.async_get_account()


async def test_401_triggers_token_refresh_and_retry(aioclient_mock, api_session):
    client = await _signed_in_client(aioclient_mock, api_session)
    aioclient_mock.post(TOKEN_RE, json=FIREBASE_REFRESH)
    aioclient_mock.get(
        ACCOUNT_URL,
        side_effect=sequence(
            {"status": 401, "json": {"message": "Unauthorized"}},
            {"json": ACCOUNT},
        ),
    )

    account_data = await client.async_get_account()
    assert account_data["email"] == "test@example.com"

    # Two account requests: original token, then the refreshed token.
    account_calls = _calls(aioclient_mock, "GET")
    assert [c[3]["Authorization"] for c in account_calls] == [
        "Bearer firebase-id-token-1",
        "Bearer firebase-id-token-2",
    ]
    # One token refresh call with the refresh token and project API key.
    refresh_calls = _calls(aioclient_mock, "POST")
    assert len(refresh_calls) == 1
    _, url, data, _ = refresh_calls[0]
    assert parse_qs(urlsplit(url).query) == {
        "key": [ENVIRONMENTS[REGION_PROD].firebase_api_key]
    }
    assert data == {
        "grant_type": "refresh_token",
        "refresh_token": "firebase-refresh-token-1",
    }


async def test_refresh_failure_falls_back_to_password_login(aioclient_mock, api_session):
    client = await _signed_in_client(aioclient_mock, api_session)
    second_login = {**FIREBASE_SIGNIN, "idToken": "firebase-id-token-3"}
    aioclient_mock.post(IDENTITY_RE, json=second_login)
    aioclient_mock.post(TOKEN_RE, status=400, json={"error": {"message": "TOKEN_EXPIRED"}})
    aioclient_mock.get(
        ACCOUNT_URL,
        side_effect=sequence(
            {"status": 401, "json": {"message": "Unauthorized"}},
            {"json": ACCOUNT},
        ),
    )

    account_data = await client.async_get_account()
    assert account_data["email"] == "test@example.com"

    account_calls = _calls(aioclient_mock, "GET")
    assert [c[3]["Authorization"] for c in account_calls] == [
        "Bearer firebase-id-token-1",
        "Bearer firebase-id-token-3",
    ]


async def test_refresh_failure_with_bad_password_raises_auth_error(
    aioclient_mock, api_session
):
    client = await _signed_in_client(aioclient_mock, api_session)
    aioclient_mock.post(
        IDENTITY_RE,
        status=400,
        json={"error": {"message": "INVALID_LOGIN_CREDENTIALS"}},
    )
    aioclient_mock.post(TOKEN_RE, status=400, json={"error": {"message": "TOKEN_EXPIRED"}})
    aioclient_mock.get(ACCOUNT_URL, status=401, json={"message": "Unauthorized"})

    with pytest.raises(OwletAuthError):
        await client.async_get_account()


async def test_eu_environment_uses_eu_hosts_and_key(aioclient_mock, api_session):
    aioclient_mock.post(IDENTITY_RE, json=FIREBASE_SIGNIN)
    aioclient_mock.get(f"{EU_BASE}/v2/accounts/uid-123456", json=ACCOUNT)

    client = _make_client(api_session, REGION_EU)
    await client.async_login()
    await client.async_get_account()

    login_calls = _calls(aioclient_mock, "POST")
    assert parse_qs(urlsplit(login_calls[0][1]).query) == {
        "key": [ENVIRONMENTS[REGION_EU].firebase_api_key]
    }
    account_calls = _calls(aioclient_mock, "GET")
    assert account_calls[0][1] == f"{EU_BASE}/v2/accounts/uid-123456"


async def test_profiles_services_devices_and_404_tolerance(aioclient_mock, api_session):
    client = await _signed_in_client(aioclient_mock, api_session)
    aioclient_mock.get(f"{PROD}/v2/accounts/uid-123456/profiles", json={"profiles": PROFILES})
    aioclient_mock.get(f"{PROD}/v2/accounts/uid-123456/services", json={"services": SERVICES})
    aioclient_mock.get(
        f"{PROD}/v2/accounts/uid-123456/devices",
        status=404,
        json={"message": "not found"},
    )

    profiles = await client.async_get_profiles()
    services = await client.async_get_services()
    devices = await client.async_get_devices()

    assert profiles[0]["givenName"] == "Emma"
    assert profiles[0]["name"] == "accounts/acct-key-1/profiles/profile-1"
    assert services[0]["device"]["dsn"] == "A1B2C3D4"
    assert devices == []


async def test_insights_query_params(aioclient_mock, api_session):
    client = await _signed_in_client(aioclient_mock, api_session)
    aioclient_mock.get(INSIGHTS_RE, json=INSIGHTS)

    result = await client.async_get_insights(
        "profile-1",
        time_zone="America/New_York",
        start_date=date(2026, 12, 15),
        end_date=date(2026, 12, 22),
        temperature_unit="C",
    )
    assert result["healthSummary"]["sockWearingScore"] == 92

    calls = _calls(aioclient_mock, "GET")
    assert len(calls) == 1
    parts = urlsplit(calls[0][1])
    assert parts.path == "/v2/accounts/uid-123456/profiles/profile-1/insights"
    query = parse_qs(parts.query)
    assert query["timeZone"] == ["America/New_York"]
    assert query["morningReportStartDate"] == ["2026-12-15"]
    assert query["morningReportEndDate"] == ["2026-12-22"]
    # The Owlet apps send the enum name (CELSIUS / FAHRENHEIT), not C / F.
    assert query["temperatureUnit"] == ["CELSIUS"]
    for flag in (
        "healthSummary",
        "morningReports",
        "cameraSummary",
        "sleepSummary",
        "cryReports",
    ):
        assert query[flag] == ["true"]
    assert query["morningReportDates"] == ["false"]


async def test_insights_reduced_params_and_fahrenheit(aioclient_mock, api_session):
    client = await _signed_in_client(aioclient_mock, api_session)
    aioclient_mock.get(INSIGHTS_RE, json=INSIGHTS)

    await client.async_get_insights(
        "profile-1",
        time_zone="America/Chicago",
        end_date=date(2026, 12, 22),
        temperature_unit="F",
        include_extras=False,
    )
    [call] = _calls(aioclient_mock, "GET")
    query = parse_qs(urlsplit(call[1]).query)
    assert query["temperatureUnit"] == ["FAHRENHEIT"]
    assert query["morningReportEndDate"] == ["2026-12-22"]
    assert query["morningReportDates"] == ["false"]
    assert "morningReportStartDate" not in query
    assert "sleepSummary" not in query
    assert "cryReports" not in query


async def test_sleep_window_and_sessions_optional_endpoints(aioclient_mock, api_session):
    client = await _signed_in_client(aioclient_mock, api_session)
    aioclient_mock.get(SLEEP_WINDOW_URL, status=404, json={"message": "no prediction"})
    aioclient_mock.get(SLEEP_SESSIONS_RE, json=SLEEP_SESSIONS)

    assert await client.async_get_sleep_window("profile-1") is None
    result = await client.async_get_sleep_sessions(
        "profile-1",
        time_zone="UTC",
        start_date=date(2026, 12, 20),
        end_date=date(2026, 12, 22),
    )
    assert len(result["owletDays"]) == 2

    sessions_calls = _calls(
        aioclient_mock,
        "GET",
        "/v1/accounts/uid-123456/profiles/profile-1/sleep-sessions",
    )
    assert len(sessions_calls) == 1
    query = parse_qs(urlsplit(sessions_calls[0][1]).query)
    assert query == {
        "timeZone": ["UTC"],
        "startDate": ["2026-12-20"],
        "endDate": ["2026-12-22"],
    }


async def test_sleep_window_payload(aioclient_mock, api_session):
    client = await _signed_in_client(aioclient_mock, api_session)
    aioclient_mock.get(SLEEP_WINDOW_URL, json=SLEEP_WINDOW)
    window = await client.async_get_sleep_window("profile-1")
    assert window["predictionId"] == "pred-1"


async def test_clips_endpoints(aioclient_mock, api_session):
    client = await _signed_in_client(aioclient_mock, api_session)
    aioclient_mock.get(CLIPS_RE, json={"clips": CLIPS})
    aioclient_mock.get(ACCOUNT_CLIPS_URL, json={"clips": CLIPS})

    clips = await client.async_get_clips(
        "profile-1",
        time_zone="America/New_York",
        start_date=date(2026, 12, 16),
        end_date=date(2026, 12, 23),
    )
    assert [clip["kinesisVideoStream"] for clip in clips] == [
        "emma-camera-stream-1",
        "emma-camera-stream-2",
    ]
    [call] = _calls(
        aioclient_mock, "GET", "/v2/accounts/uid-123456/profiles/profile-1/clips"
    )
    query = parse_qs(urlsplit(call[1]).query)
    assert query == {
        "startDate": ["2026-12-16"],
        "endDate": ["2026-12-23"],
        "timeZone": ["America/New_York"],
    }

    account_clips = await client.async_get_account_clips()
    assert len(account_clips) == 2
    account_calls = _calls(aioclient_mock, "GET", "/v2/accounts/uid-123456/clips")
    assert len(account_calls) == 1


async def test_account_clips_404_returns_empty(aioclient_mock, api_session):
    client = await _signed_in_client(aioclient_mock, api_session)
    aioclient_mock.get(ACCOUNT_CLIPS_URL, status=404, json={"message": "not found"})
    assert await client.async_get_account_clips() == []


def test_accept_language_header_values():
    assert _accept_language(None) == "en-US,en;q=0.9"
    assert _accept_language("en") == "en-US,en;q=0.9"
    assert _accept_language("nl") == "nl,en;q=0.9"
    assert _accept_language("en_US") == "en-US,en;q=0.9"
    assert _accept_language("pt-br") == "pt-BR,pt;q=0.9"
    assert _accept_language("  ") == "en-US,en;q=0.9"


async def test_requests_include_accept_language_header(aioclient_mock, api_session):
    aioclient_mock.post(IDENTITY_RE, json=FIREBASE_SIGNIN)
    aioclient_mock.get(ACCOUNT_URL, json=ACCOUNT)
    client = _make_client(api_session)
    await client.async_login()
    aioclient_mock.clear_requests()
    aioclient_mock.get(ACCOUNT_URL, json=ACCOUNT)

    await client.async_get_account()
    [call] = _calls(aioclient_mock, "GET")
    assert call[3]["Accept-Language"] == "en-US,en;q=0.9"
    assert call[3]["Authorization"] == "Bearer firebase-id-token-1"

    # A custom language (from Home Assistant's hass.config.language) is used.
    aioclient_mock.clear_requests()
    other = OwletApiClient(
        api_session,
        ENVIRONMENTS[REGION_PROD],
        "test@example.com",
        "secret",
        language="nl",
    )
    aioclient_mock.post(IDENTITY_RE, json=FIREBASE_SIGNIN)
    aioclient_mock.get(ACCOUNT_URL, json=ACCOUNT)
    await other.async_login()
    await other.async_get_account()
    account_calls = _calls(aioclient_mock, "GET")
    assert account_calls[0][3]["Accept-Language"] == "nl,en;q=0.9"


async def test_empty_clips_payload_is_recorded_in_debug(aioclient_mock, api_session):
    client = await _signed_in_client(aioclient_mock, api_session)
    aioclient_mock.get(CLIPS_RE, json={"clips": []})
    aioclient_mock.get(ACCOUNT_CLIPS_URL, json={"clips": []})

    debug: dict = {}
    items = await client.async_get_clips(
        "profile-1",
        time_zone="UTC",
        start_date=date(2026, 12, 16),
        end_date=date(2026, 12, 23),
        debug=debug,
    )
    assert items == []
    assert debug == {"clips_profile_payload": '{"clips": []}'}

    debug = {}
    assert await client.async_get_account_clips(debug=debug) == []
    assert debug == {"clips_account_payload": '{"clips": []}'}


async def test_unexpected_clips_payload_shape_is_recorded(aioclient_mock, api_session):
    client = await _signed_in_client(aioclient_mock, api_session)
    aioclient_mock.get(CLIPS_RE, json={"videoClips": [{"name": "x"}]})
    debug: dict = {}
    assert (
        await client.async_get_clips(
            "profile-1",
            time_zone="UTC",
            start_date=date(2026, 12, 16),
            end_date=date(2026, 12, 23),
            debug=debug,
        )
        == []
    )
    assert debug["clips_profile_payload"] == '{"videoClips": [{"name": "x"}]}'


async def test_get_events_sends_filter_and_parses_events(aioclient_mock, api_session):
    client = await _signed_in_client(aioclient_mock, api_session)
    aioclient_mock.get(
        EVENTS_RE,
        side_effect=sequence(
            {"json": {"events": [{"name": "evt-1", "eventType": "X"}]}},
            {"status": 404, "json": {"message": "not found"}},
        ),
    )
    events = await client.async_get_events(
        filter="(eventType=EVENT_TYPE_SERVICE_CAMERA_CRYING) AND (startTime >= 2026-12-23T00:00:00+00:00)",
        total_size=50,
    )
    assert events == [{"name": "evt-1", "eventType": "X"}]
    call = aioclient_mock.mock_calls[-1]
    query = parse_qs(urlsplit(str(call[1])).query)
    assert query["totalSize"] == ["50"]
    assert "EVENT_TYPE_SERVICE_CAMERA_CRYING" in query["filter"][0]

    # Missing event feed (404) is treated as no events, not an error.
    assert await client.async_get_events() == []
    query = parse_qs(urlsplit(str(aioclient_mock.mock_calls[-1][1])).query)
    assert query["totalSize"] == ["100"]
    assert "filter" not in query
