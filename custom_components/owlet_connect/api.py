"""Async client for Owlet's cloud REST API and Firebase Authentication.

The app signs users in with Firebase Authentication (email/password) and then
calls the Owlet "v2" REST API with the Firebase ID token as a Bearer token.
This module reproduces that flow using the public Google Identity Toolkit REST
endpoints and the Firebase Web API keys embedded in the Owlet Android apps.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from dataclasses import dataclass
from datetime import date
from typing import Any

import aiohttp

from .const import OwletEnvironment

_LOGGER = logging.getLogger(__name__)

IDENTITY_TOOLKIT_URL = (
    "https://identitytoolkit.googleapis.com/v1/accounts:signInWithPassword"
)
SECURE_TOKEN_URL = "https://securetoken.googleapis.com/v1/token"

REQUEST_TIMEOUT = aiohttp.ClientTimeout(total=30)
TOKEN_EXPIRY_MARGIN = 120  # seconds

# Firebase error codes that mean "the user's credentials are not valid".
AUTH_ERROR_CODES = frozenset(
    {
        "EMAIL_NOT_FOUND",
        "INVALID_PASSWORD",
        "INVALID_LOGIN_CREDENTIALS",
        "INVALID_EMAIL",
        "MISSING_PASSWORD",
        "USER_DISABLED",
        "USER_NOT_FOUND",
        "TOKEN_EXPIRED",
        "INVALID_REFRESH_TOKEN",
        "INVALID_GRANT",
    }
)

_MISSING = object()


class OwletError(Exception):
    """Base class for all errors raised by this client."""


class OwletAuthError(OwletError):
    """Firebase authentication failed (bad credentials or revoked session)."""


class OwletAccountNotFoundError(OwletError):
    """The Firebase user has no Owlet account record."""


class OwletApiError(OwletError):
    """The Owlet API returned an error."""

    def __init__(self, status: int, message: str) -> None:
        super().__init__(f"HTTP {status}: {message}" if status else message)
        self.status = status
        self.message = message


@dataclass
class _Tokens:
    id_token: str
    refresh_token: str
    expires_at: float
    local_id: str
    email: str | None = None


def _loads(raw: str) -> Any:
    if not raw:
        return None
    try:
        return json.loads(raw)
    except ValueError:
        return None


def _short(raw: str, limit: int = 200) -> str:
    text = (raw or "").strip().replace("\n", " ")
    return text[:limit]


def _to_int(value: Any, default: int) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _firebase_error_code(payload: Any) -> str | None:
    """Extract the error code from an Identity Toolkit / Secure Token error."""
    if isinstance(payload, dict):
        error = payload.get("error")
        if isinstance(error, dict):
            message = error.get("message")
            if isinstance(message, str) and message:
                return message.split(" : ")[0].strip()
        elif isinstance(error, str) and error:
            return error
        description = payload.get("error_description")
        if isinstance(description, str) and description:
            return description.split(" : ")[0].strip()
    return None


def _error_message(payload: Any, raw: str) -> str:
    if isinstance(payload, dict):
        for key in ("message", "error_description", "error", "detail"):
            value = payload.get(key)
            if isinstance(value, str) and value:
                return value
            if isinstance(value, dict):
                message = value.get("message")
                if isinstance(message, str) and message:
                    return message
    return _short(raw)


def _temperature_unit_param(value: str) -> str:
    """Map a temperature unit to the enum name the Owlet apps send.

    The Dream app serialises its temperature-unit enum (CELSIUS / FAHRENHEIT)
    into the ``temperatureUnit`` query parameter; sending ``C`` / ``F`` is
    rejected by the insights endpoint.
    """
    text = str(value or "").strip().upper()
    return "CELSIUS" if text.startswith("C") else "FAHRENHEIT"


def _accept_language(language: str | None) -> str:
    """Build the Accept-Language header the Owlet REST API expects.

    The API rejects requests without it (HTTP 400 "Missing header parameter
    'Accept-Language'"). The Dream app sends a q-weighted list of the device
    locales, e.g. ``en-US,en;q=0.9``.
    """
    raw = str(language or "en").strip().replace("_", "-")
    if not raw:
        raw = "en"
    parts = [part for part in raw.split("-") if part]
    if not parts:
        return "en-US,en;q=0.9"
    base = parts[0]
    if len(parts) > 1:
        return f"{base}-{parts[1].upper()},{base};q=0.9"
    if base.lower() == "en":
        return "en-US,en;q=0.9"
    return f"{base},en;q=0.9"


def _payload_preview(payload: Any, limit: int = 1500) -> str:
    """Compact string preview of a raw API payload for diagnostics."""
    try:
        text = json.dumps(payload, default=str)
    except (TypeError, ValueError):
        text = repr(payload)
    return text if len(text) <= limit else text[:limit] + "...(truncated)"


def _as_list(payload: Any, key: str) -> list[Any]:
    if isinstance(payload, list):
        return payload
    if isinstance(payload, dict):
        value = payload.get(key)
        if isinstance(value, list):
            return value
    return []


class OwletApiClient:
    """Async Owlet cloud client (Firebase auth + Owlet REST API)."""

    def __init__(
        self,
        session: aiohttp.ClientSession,
        environment: OwletEnvironment,
        email: str,
        password: str,
        *,
        language: str | None = None,
    ) -> None:
        self._session = session
        self._env = environment
        self._email = email
        self._password = password
        self._tokens: _Tokens | None = None
        self._auth_lock = asyncio.Lock()
        self._rest_base = f"https://accounts{environment.rest_suffix}.owletdata.com/"
        self._accept_language = _accept_language(language)

    # ------------------------------------------------------------------
    # Properties
    # ------------------------------------------------------------------
    @property
    def environment(self) -> OwletEnvironment:
        return self._env

    @property
    def email(self) -> str:
        return self._email

    @property
    def uid(self) -> str:
        """Owlet account id (equal to the Firebase UID)."""
        if self._tokens is None:
            raise OwletAuthError("Not signed in")
        return self._tokens.local_id

    # ------------------------------------------------------------------
    # Firebase Authentication
    # ------------------------------------------------------------------
    async def async_login(self) -> None:
        """Sign in with email/password and store the token set."""
        try:
            async with self._session.post(
                IDENTITY_TOOLKIT_URL,
                params={"key": self._env.firebase_api_key},
                json={
                    "email": self._email,
                    "password": self._password,
                    "returnSecureToken": True,
                },
                timeout=REQUEST_TIMEOUT,
            ) as resp:
                status = resp.status
                raw = await resp.text()
        except (aiohttp.ClientError, asyncio.TimeoutError) as err:
            raise OwletApiError(0, f"Connection error: {err}") from err

        payload = _loads(raw)
        if status >= 400 or not isinstance(payload, dict) or "idToken" not in payload:
            code = _firebase_error_code(payload)
            if code in AUTH_ERROR_CODES:
                raise OwletAuthError(code)
            raise OwletApiError(
                status, code or _error_message(payload, raw) or "Firebase sign-in failed"
            )

        self._tokens = _Tokens(
            id_token=str(payload["idToken"]),
            refresh_token=str(payload.get("refreshToken") or ""),
            expires_at=time.time() + _to_int(payload.get("expiresIn"), 3600),
            local_id=str(payload["localId"]),
            email=payload.get("email", self._email),
        )
        _LOGGER.debug(
            "Signed in to Firebase for %s (uid=%s)", self._email, self._tokens.local_id
        )

    async def _async_refresh_locked(self) -> None:
        """Refresh the Firebase ID token. Must be called with _auth_lock held."""
        tokens = self._tokens
        if tokens is None:
            await self.async_login()
            return
        if not tokens.refresh_token:
            await self.async_login()
            return

        try:
            async with self._session.post(
                SECURE_TOKEN_URL,
                params={"key": self._env.firebase_api_key},
                data={
                    "grant_type": "refresh_token",
                    "refresh_token": tokens.refresh_token,
                },
                timeout=REQUEST_TIMEOUT,
            ) as resp:
                status = resp.status
                raw = await resp.text()
        except (aiohttp.ClientError, asyncio.TimeoutError) as err:
            raise OwletApiError(0, f"Connection error refreshing token: {err}") from err

        payload = _loads(raw)
        if status >= 400 or not isinstance(payload, dict) or "id_token" not in payload:
            code = _firebase_error_code(payload)
            _LOGGER.debug(
                "Firebase token refresh rejected (%s, HTTP %s); retrying password sign-in",
                code,
                status,
            )
            # The refresh token may have been revoked or rotated: fall back to
            # a full password sign-in. Raises OwletAuthError if that also fails.
            await self.async_login()
            return

        self._tokens = _Tokens(
            id_token=str(payload["id_token"]),
            refresh_token=str(payload.get("refresh_token") or tokens.refresh_token),
            expires_at=time.time() + _to_int(payload.get("expires_in"), 3600),
            local_id=str(payload.get("user_id") or tokens.local_id),
            email=tokens.email,
        )

    async def async_get_id_token(self, *, force_refresh: bool = False) -> str:
        """Return a valid Firebase ID token, refreshing it if needed."""
        async with self._auth_lock:
            if self._tokens is None:
                await self.async_login()
            elif (
                force_refresh
                or self._tokens.expires_at - time.time() < TOKEN_EXPIRY_MARGIN
            ):
                await self._async_refresh_locked()
            assert self._tokens is not None
            return self._tokens.id_token

    # ------------------------------------------------------------------
    # Low level REST helper
    # ------------------------------------------------------------------
    async def _request(
        self,
        method: str,
        path: str,
        *,
        params: Any = None,
        json_body: Any = None,
        expect_404: Any = _MISSING,
    ) -> Any:
        url = path if path.startswith("http") else f"{self._rest_base}{path.lstrip('/')}"
        last_error: OwletError | None = None

        for attempt in (0, 1):
            token = await self.async_get_id_token(force_refresh=attempt == 1)
            headers = {
                "Authorization": f"Bearer {token}",
                "Accept": "application/json",
                "Accept-Language": self._accept_language,
            }
            try:
                async with self._session.request(
                    method,
                    url,
                    params=params,
                    json=json_body,
                    headers=headers,
                    timeout=REQUEST_TIMEOUT,
                ) as resp:
                    status = resp.status
                    raw = await resp.text()
            except (aiohttp.ClientError, asyncio.TimeoutError) as err:
                raise OwletApiError(0, f"Connection error: {err}") from err

            payload = _loads(raw)

            if status == 401 and attempt == 0:
                _LOGGER.debug("Owlet API returned 401 for %s; refreshing token", path)
                last_error = OwletAuthError("Unauthorized")
                continue
            if status == 401:
                raise OwletAuthError(
                    _error_message(payload, raw) or "Unauthorized (401)"
                )
            if status == 404:
                if expect_404 is not _MISSING:
                    return expect_404
                raise OwletApiError(404, _error_message(payload, raw) or "Not found")
            if status >= 400:
                raise OwletApiError(
                    status,
                    _error_message(payload, raw) or f"HTTP {status}",
                )
            return payload

        raise last_error or OwletApiError(0, "Request failed")

    # ------------------------------------------------------------------
    # Owlet REST API
    # ------------------------------------------------------------------
    async def async_get_account(self) -> dict[str, Any]:
        """GET v2/accounts/{accountId}."""
        try:
            payload = await self._request("GET", f"v2/accounts/{self.uid}")
        except OwletApiError as err:
            if err.status == 404:
                raise OwletAccountNotFoundError(
                    "No Owlet account exists for this Firebase login"
                ) from err
            raise
        return payload if isinstance(payload, dict) else {}

    async def async_get_profiles(self) -> list[dict[str, Any]]:
        """GET v2/accounts/{accountId}/profiles."""
        payload = await self._request("GET", f"v2/accounts/{self.uid}/profiles")
        return [p for p in _as_list(payload, "profiles") if isinstance(p, dict)]

    async def async_get_services(self) -> list[dict[str, Any]]:
        """GET v2/accounts/{accountId}/services."""
        payload = await self._request("GET", f"v2/accounts/{self.uid}/services")
        return [s for s in _as_list(payload, "services") if isinstance(s, dict)]

    async def async_get_devices(self) -> list[dict[str, Any]]:
        """GET v2/accounts/{accountId}/devices (tolerates 404 on older accounts)."""
        payload = await self._request(
            "GET", f"v2/accounts/{self.uid}/devices", expect_404=[]
        )
        return [d for d in _as_list(payload, "devices") if isinstance(d, dict)]

    async def async_get_insights(
        self,
        profile_id: str,
        *,
        time_zone: str,
        end_date: date,
        start_date: date | None = None,
        temperature_unit: str = "F",
        include_extras: bool = True,
    ) -> dict[str, Any]:
        """GET v2/accounts/{accountId}/profiles/{profileId}/insights.

        ``include_extras=False`` sends only the base parameter set
        (timeZone, morningReportEndDate, temperatureUnit, healthSummary,
        morningReports, cameraSummary, morningReportDates) accepted by older
        app versions.
        """
        params: dict[str, Any] = {
            "timeZone": time_zone,
            "morningReportEndDate": end_date.isoformat(),
            "temperatureUnit": _temperature_unit_param(temperature_unit),
            "healthSummary": "true",
            "morningReports": "true",
            "cameraSummary": "true",
            "morningReportDates": "false",
        }
        if include_extras:
            if start_date is not None:
                params["morningReportStartDate"] = start_date.isoformat()
            params["sleepSummary"] = "true"
            params["cryReports"] = "true"
        return await self.async_get_insights_raw(profile_id, params)

    async def async_get_insights_raw(
        self, profile_id: str, params: dict[str, str]
    ) -> dict[str, Any]:
        """GET .../insights with an explicit query parameter dict."""
        payload = await self._request(
            "GET",
            f"v2/accounts/{self.uid}/profiles/{profile_id}/insights",
            params=params,
        )
        return payload if isinstance(payload, dict) else {}

    async def async_get_sleep_window(self, profile_id: str) -> dict[str, Any] | None:
        """GET v2/accounts/{accountId}/profiles/{profileId}/sleep-window."""
        payload = await self._request(
            "GET",
            f"v2/accounts/{self.uid}/profiles/{profile_id}/sleep-window",
            expect_404=None,
        )
        return payload if isinstance(payload, dict) else None

    async def async_get_sleep_sessions(
        self,
        profile_id: str,
        *,
        time_zone: str,
        start_date: date,
        end_date: date,
    ) -> dict[str, Any] | None:
        """GET v1/accounts/{accountId}/profiles/{profileId}/sleep-sessions."""
        params = {
            "timeZone": time_zone,
            "startDate": start_date.isoformat(),
            "endDate": end_date.isoformat(),
        }
        payload = await self._request(
            "GET",
            f"v1/accounts/{self.uid}/profiles/{profile_id}/sleep-sessions",
            params=params,
            expect_404=None,
        )
        return payload if isinstance(payload, dict) else None

    async def async_get_clips(
        self,
        profile_id: str,
        *,
        time_zone: str,
        start_date: date,
        end_date: date,
        debug: dict[str, Any] | None = None,
    ) -> list[dict[str, Any]]:
        """GET v2/accounts/{accountId}/profiles/{profileId}/clips."""
        params = {
            "startDate": start_date.isoformat(),
            "endDate": end_date.isoformat(),
            "timeZone": time_zone,
        }
        payload = await self._request(
            "GET",
            f"v2/accounts/{self.uid}/profiles/{profile_id}/clips",
            params=params,
        )
        items = [c for c in _as_list(payload, "clips") if isinstance(c, dict)]
        if not items and debug is not None:
            # Keep the exact body when the list parses as empty, so unexpected
            # response shapes can be spotted in diagnostics.
            debug["clips_profile_payload"] = _payload_preview(payload)
        return items

    async def async_get_account_clips(
        self, debug: dict[str, Any] | None = None
    ) -> list[dict[str, Any]]:
        """GET v2/accounts/{accountId}/clips (all clips of the account)."""
        payload = await self._request(
            "GET", f"v2/accounts/{self.uid}/clips", expect_404=[]
        )
        items = [c for c in _as_list(payload, "clips") if isinstance(c, dict)]
        if not items and debug is not None:
            debug["clips_account_payload"] = _payload_preview(payload)
        return items

    async def async_get_events(
        self,
        *,
        filter: str | None = None,
        total_size: int = 100,
    ) -> list[dict[str, Any]]:
        """GET v2/accounts/{accountId}/events (account alert/event history)."""
        params: dict[str, Any] = {"totalSize": str(total_size)}
        if filter:
            params["filter"] = filter
        payload = await self._request(
            "GET",
            f"v2/accounts/{self.uid}/events",
            params=params,
            expect_404=[],
        )
        return [item for item in _as_list(payload, "events") if isinstance(item, dict)]

    async def async_get_morning_report(
        self, profile_id: str, day: date
    ) -> dict[str, Any] | None:
        """GET v1/llm/feature/morningreport/accounts/{accountId}/profiles/{profileId}."""
        payload = await self._request(
            "GET",
            f"v1/llm/feature/morningreport/accounts/{self.uid}/profiles/{profile_id}",
            params={"day": day.isoformat()},
            expect_404=None,
        )
        return payload if isinstance(payload, dict) else None
