"""Minimal async client for the Ayla Networks cloud API used by Owlet socks.

Flow (as implemented by the Owlet Android apps):

1. ``GET https://ayla-sso{env}.owletdata.com/mini/`` with the raw Firebase ID
   token in the ``Authorization`` header returns ``{"mini_token": "..."}``.
2. ``POST {ayla_user_host}api/v1/token_sign_in`` with
   ``{"token": mini_token, "app_id": ..., "app_secret": ..., "provider": "owl_id"}``
   returns an Ayla authorization (``access_token`` ...).
3. Device calls use ``Authorization: auth_token <access_token>``:
   - ``GET apiv1/devices.json``
   - ``GET apiv1/dsns/{dsn}/properties.json[?names[]=...]``
   - ``POST apiv1/dsns/{dsn}/properties/{name}/datapoints.json``
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from typing import Any, Awaitable, Callable, Sequence

import aiohttp

from .const import OwletEnvironment

_LOGGER = logging.getLogger(__name__)

REQUEST_TIMEOUT = aiohttp.ClientTimeout(total=30)
AYLA_TOKEN_MARGIN = 120  # seconds
AYLA_PROVIDER = "owl_id"


class OwletAylaError(Exception):
    """Base error for Ayla cloud failures."""


class OwletAylaAuthError(OwletAylaError):
    """Ayla rejected the session or the token exchange."""


def _loads(raw: str) -> Any:
    if not raw:
        return None
    try:
        return json.loads(raw)
    except ValueError:
        return None


def _short(raw: str, limit: int = 200) -> str:
    return (raw or "").strip().replace("\n", " ")[:limit]


def _to_int(value: Any, default: int) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _unwrap_list(payload: Any, key: str) -> list[dict[str, Any]]:
    """Unwrap Ayla's ``[{"device": {...}}, ...]`` style envelopes."""
    items: Any = payload
    if isinstance(payload, dict):
        items = payload.get(key)
    if not isinstance(items, list):
        return []
    result: list[dict[str, Any]] = []
    for item in items:
        if isinstance(item, dict):
            inner = item.get(key)
            result.append(inner if isinstance(inner, dict) else item)
    return result


class OwletAylaClient:
    """Async Ayla cloud client (mini-token exchange + device/property reads)."""

    def __init__(
        self,
        session: aiohttp.ClientSession,
        environment: OwletEnvironment,
        id_token_provider: Callable[[], Awaitable[str]],
    ) -> None:
        self._session = session
        self._env = environment
        self._id_token_provider = id_token_provider
        self._access_token: str | None = None
        self._expires_at: float = 0.0
        self._lock = asyncio.Lock()
        self._mini_url = (
            f"https://ayla-sso{environment.ayla_sso_suffix}.owletdata.com/mini/"
        )
        self._user_base = environment.ayla_user_host
        self._device_base = environment.ayla_device_host

    # ------------------------------------------------------------------
    # Authentication
    # ------------------------------------------------------------------
    async def async_sign_in(self) -> None:
        """Exchange a Firebase ID token for an Ayla access token."""
        id_token = await self._id_token_provider()

        try:
            async with self._session.get(
                self._mini_url,
                headers={"Authorization": id_token, "Accept": "application/json"},
                timeout=REQUEST_TIMEOUT,
            ) as resp:
                status = resp.status
                raw = await resp.text()
        except (aiohttp.ClientError, asyncio.TimeoutError) as err:
            raise OwletAylaError(
                f"Connection error requesting Ayla mini token: {err}"
            ) from err

        payload = _loads(raw)
        if status == 401:
            raise OwletAylaAuthError("Ayla SSO rejected the Firebase token (401)")
        if status >= 400 or not isinstance(payload, dict) or not payload.get("mini_token"):
            raise OwletAylaError(
                f"Ayla mini-token request failed (HTTP {status}): {_short(raw)}"
            )
        mini_token = str(payload["mini_token"])

        body = {
            "token": mini_token,
            "app_id": self._env.ayla_app_id,
            "app_secret": self._env.ayla_app_secret,
            "provider": AYLA_PROVIDER,
        }
        try:
            async with self._session.post(
                f"{self._user_base}api/v1/token_sign_in",
                json=body,
                headers={"Accept": "application/json"},
                timeout=REQUEST_TIMEOUT,
            ) as resp:
                status = resp.status
                raw = await resp.text()
        except (aiohttp.ClientError, asyncio.TimeoutError) as err:
            raise OwletAylaError(f"Connection error signing in to Ayla: {err}") from err

        auth = _loads(raw)
        if status >= 400 or not isinstance(auth, dict) or not auth.get("access_token"):
            message = f"Ayla token_sign_in failed (HTTP {status}): {_short(raw)}"
            if status in (400, 401, 403):
                raise OwletAylaAuthError(message)
            raise OwletAylaError(message)

        self._access_token = str(auth["access_token"])
        self._expires_at = time.time() + _to_int(auth.get("expires_in"), 3600)
        _LOGGER.debug("Ayla sign-in successful (role=%s)", auth.get("role"))

    async def _async_get_access_token(self, *, force_refresh: bool = False) -> str:
        async with self._lock:
            if (
                force_refresh
                or self._access_token is None
                or time.time() > self._expires_at - AYLA_TOKEN_MARGIN
            ):
                await self.async_sign_in()
            assert self._access_token is not None
            return self._access_token

    # ------------------------------------------------------------------
    # Low level helper
    # ------------------------------------------------------------------
    async def _request(
        self,
        method: str,
        path: str,
        *,
        params: Any = None,
        json_body: Any = None,
        base: str | None = None,
    ) -> Any:
        url = f"{base or self._device_base}{path.lstrip('/')}"
        last_error: OwletAylaError | None = None

        for attempt in (0, 1):
            token = await self._async_get_access_token(force_refresh=attempt == 1)
            headers = {
                "Authorization": f"auth_token {token}",
                "Accept": "application/json",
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
                raise OwletAylaError(f"Connection error talking to Ayla: {err}") from err

            payload = _loads(raw)

            if status == 401 and attempt == 0:
                _LOGGER.debug("Ayla returned 401 for %s; re-authenticating", path)
                last_error = OwletAylaAuthError("Ayla session unauthorized (401)")
                continue
            if status == 401:
                raise OwletAylaAuthError("Ayla session unauthorized (401)")
            if status >= 400:
                raise OwletAylaError(
                    f"Ayla request failed (HTTP {status}) for {path}: {_short(raw)}"
                )
            return payload

        raise last_error or OwletAylaError("Ayla request failed")

    # ------------------------------------------------------------------
    # Device / property API
    # ------------------------------------------------------------------
    async def async_get_devices(self) -> list[dict[str, Any]]:
        """GET apiv1/devices.json -> list of Ayla device dictionaries."""
        payload = await self._request("GET", "apiv1/devices.json")
        return _unwrap_list(payload, "device")

    async def async_get_properties(
        self, dsn: str, names: Sequence[str] | None = None
    ) -> dict[str, dict[str, Any]]:
        """GET apiv1/dsns/{dsn}/properties.json -> {property name: property}."""
        params = [("names[]", name) for name in names] if names else None
        payload = await self._request(
            "GET", f"apiv1/dsns/{dsn}/properties.json", params=params
        )
        result: dict[str, dict[str, Any]] = {}
        if isinstance(payload, list):
            for item in payload:
                prop = item.get("property") if isinstance(item, dict) else None
                if isinstance(prop, dict) and isinstance(prop.get("name"), str):
                    result[prop["name"]] = prop
        elif isinstance(payload, dict) and isinstance(payload.get("properties"), list):
            for prop in payload["properties"]:
                if isinstance(prop, dict) and isinstance(prop.get("name"), str):
                    result[prop["name"]] = prop
        return result

    async def async_get_property(
        self, dsn: str, name: str
    ) -> dict[str, Any] | None:
        """Fetch a single property of a device."""
        return (await self.async_get_properties(dsn, [name])).get(name)

    async def async_write_property(self, dsn: str, name: str, value: Any) -> Any:
        """POST apiv1/dsns/{dsn}/properties/{name}/datapoints.json.

        Not used by the read-only Home Assistant entities; provided for
        tooling / future control entities.
        """
        if not isinstance(value, (str, int, float)):
            value = json.dumps(value)
        return await self._request(
            "POST",
            f"apiv1/dsns/{dsn}/properties/{name}/datapoints.json",
            json_body={"datapoint": {"value": value}},
        )
