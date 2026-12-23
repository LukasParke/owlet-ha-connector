"""Owlet camera KMS credentials for the native streaming helper.

Adapted from ``ohlsont/ha-owlet-cam`` (MIT) ``api/cloud.py``: looks up the
camera's ThroughTek (TUTK) UID / auth key / AV password via Owlet's
``camera-kms`` service using the Firebase ID token already held by the
integration, with a Firestore camera-discovery fallback for serials that
differ from the internal KMS DSN.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from typing import Any
from urllib.parse import quote

import aiohttp

from ..api import OwletApiClient, OwletAuthError
from .exceptions import (
    OwletAuthenticationError,
    OwletCameraNotFoundError,
    OwletConnectionError,
)

_LOGGER = logging.getLogger(__name__)

_FIRESTORE_DOCUMENT_URL = (
    "https://firestore.googleapis.com/v1/projects/{project}/"
    "databases/(default)/documents/{collection}/{document_id}"
)
_FIRESTORE_PROJECTS = {
    "prod": "owletcare-prod",
    "eu": "owletcare-prod-eu",
}
_ANDROID_USER_AGENT = "Dream/3.36.0 (Home Assistant, Android compatible)"
_REQUEST_TIMEOUT = aiohttp.ClientTimeout(total=20)
# Camera KMS credentials are camera-local auth material (not short-lived cloud
# tokens), so cache them briefly in memory to skip an HTTPS round trip on every
# stream/snapshot start.
CREDENTIALS_CACHE_TTL = 600.0


@dataclass(frozen=True, slots=True)
class NativeCameraCredentials:
    """Short-lived camera credentials handed to the helper over stdin only."""

    uid: str
    auth_key: str
    av_password: str


def _first_string(payload: dict[str, Any], *keys: str) -> str | None:
    for key in keys:
        value = payload.get(key)
        if isinstance(value, str) and value:
            return value
    return None


def _firestore_string(fields: object, name: str) -> str | None:
    if not isinstance(fields, dict):
        return None
    value = fields.get(name)
    if not isinstance(value, dict):
        return None
    string_value = value.get("stringValue")
    return string_value if isinstance(string_value, str) and string_value else None


def _firestore_map_keys(fields: object, name: str) -> tuple[str, ...]:
    if not isinstance(fields, dict):
        return ()
    value = fields.get(name)
    if not isinstance(value, dict):
        return ()
    map_value = value.get("mapValue")
    if not isinstance(map_value, dict):
        return ()
    map_fields = map_value.get("fields")
    if not isinstance(map_fields, dict):
        return ()
    return tuple(key for key in map_fields if isinstance(key, str) and key)


class NativeCloudAdapter:
    """Camera-credential provider consumed by ``OwletRuntimeManager``."""

    def __init__(
        self,
        client: OwletApiClient,
        session: aiohttp.ClientSession,
        *,
        cache_ttl: float = CREDENTIALS_CACHE_TTL,
    ) -> None:
        self._client = client
        self._session = session
        self._cache_ttl = cache_ttl
        self._cache: dict[str, tuple[float, NativeCameraCredentials]] = {}

    def invalidate(self, identifier: str | None = None) -> None:
        """Forget cached camera credentials (all, or one identifier)."""
        if identifier is None:
            self._cache.clear()
        else:
            self._cache.pop(identifier.strip(), None)

    @property
    def _environment(self):
        return self._client.environment

    async def _async_token(self) -> str:
        try:
            return await self._client.async_get_id_token()
        except OwletAuthError as err:
            raise OwletAuthenticationError(
                "Owlet account session is invalid", reason="session_invalid"
            ) from err

    async def _async_get_json(
        self,
        url: str,
        *,
        headers: dict[str, str],
        operation: str,
    ) -> dict[str, Any]:
        try:
            async with self._session.get(
                url, headers=headers, timeout=_REQUEST_TIMEOUT
            ) as response:
                status = response.status
                try:
                    payload = await response.json(content_type=None)
                except ValueError as err:
                    raise OwletConnectionError(
                        "Owlet service returned invalid data",
                        reason="invalid_response",
                        http_status=status,
                    ) from err
        except (aiohttp.ClientError, TimeoutError) as err:
            raise OwletConnectionError(
                "Owlet service connection failed", reason="connection_failed"
            ) from err
        if not isinstance(payload, dict):
            raise OwletConnectionError(
                "Owlet service returned invalid data",
                reason="invalid_shape",
                http_status=status,
            )
        if status >= 400:
            if operation == "kms":
                if status == 401:
                    raise OwletAuthenticationError(
                        "Owlet account session is invalid",
                        reason="session_invalid",
                    )
                if status in {400, 403, 404}:
                    raise OwletCameraNotFoundError(
                        "Camera is not available to this Owlet account",
                        reason="kms_lookup_failed",
                        http_status=status,
                    )
            elif operation == "discovery":
                if status == 401:
                    raise OwletAuthenticationError(
                        "Owlet account session is invalid",
                        reason="session_invalid",
                    )
                if status in {403, 404}:
                    raise OwletCameraNotFoundError(
                        "Camera discovery is unavailable to this Owlet account",
                        reason="camera_discovery_unavailable",
                        http_status=status,
                    )
            raise OwletConnectionError(
                "Owlet service request failed", http_status=status
            )
        return payload

    async def _async_get_kms_payload(
        self, dsn: str, token: str
    ) -> dict[str, Any]:
        environment = self._environment
        url = (
            f"https://camera-kms{environment.rest_suffix}.owletdata.com/"
            f"kms/{quote(dsn, safe='')}"
        )
        return await self._async_get_json(
            url,
            headers={
                # camera-kms expects the raw Firebase ID token (no "Bearer ").
                "Authorization": token,
                "User-Agent": _ANDROID_USER_AGENT,
                "Accept-Language": "en",
            },
            operation="kms",
        )

    async def _async_get_firestore_document(
        self, *, collection: str, document_id: str, token: str
    ) -> dict[str, Any]:
        project = _FIRESTORE_PROJECTS.get(
            self._environment.key, f"owletcare-{self._environment.key}"
        )
        return await self._async_get_json(
            _FIRESTORE_DOCUMENT_URL.format(
                project=project,
                collection=collection,
                document_id=quote(document_id, safe=""),
            ),
            headers={"Authorization": f"Bearer {token}"},
            operation="discovery",
        )

    async def _async_discover_camera_dsns(self, token: str) -> tuple[str, ...]:
        try:
            account_id = self._client.uid
        except Exception as err:  # noqa: BLE001
            raise OwletConnectionError("Account id is unavailable") from err
        account = await self._async_get_firestore_document(
            collection="accounts", document_id=account_id, token=token
        )
        service_keys = _firestore_map_keys(account.get("fields"), "serviceKeys")
        device_keys: list[str] = []
        for service_key in service_keys:
            service = await self._async_get_firestore_document(
                collection="services", document_id=service_key, token=token
            )
            device_key = _firestore_string(service.get("fields"), "deviceKey")
            if device_key is not None:
                device_keys.append(device_key)
        discovered: set[str] = set()
        for device_key in device_keys:
            device = await self._async_get_firestore_document(
                collection="devices", document_id=device_key, token=token
            )
            candidate = _firestore_string(device.get("fields"), "dsn")
            if candidate:
                discovered.add(candidate.strip())
        return tuple(sorted(discovered))

    async def async_get_camera_credentials(
        self, identifier: str
    ) -> NativeCameraCredentials:
        """Return KMS credentials for a camera DSN (with discovery fallback)."""
        cache_key = identifier.strip()
        now = time.monotonic()
        cached = self._cache.get(cache_key)
        if cached is not None and cached[0] - now > 0:
            return cached[1]
        token = await self._async_token()
        kms_dsn = cache_key
        try:
            payload = await self._async_get_kms_payload(kms_dsn, token)
        except OwletCameraNotFoundError as direct_error:
            try:
                discovered = await self._async_discover_camera_dsns(token)
            except (OwletCameraNotFoundError, OwletConnectionError):
                raise direct_error
            if kms_dsn in discovered:
                pass
            elif len(discovered) == 1:
                kms_dsn = discovered[0]
            else:
                raise direct_error
            payload = await self._async_get_kms_payload(kms_dsn, token)

        uid = _first_string(payload, "tutkid", "uid") or ""
        auth_key = _first_string(payload, "authKey", "authkey") or ""
        av_password = _first_string(payload, "password", "avPassword") or ""
        if not uid and not auth_key and not av_password:
            raise OwletConnectionError(
                "Camera metadata response was incomplete",
                reason="incomplete_kms_response",
            )
        credentials = NativeCameraCredentials(
            uid=uid, auth_key=auth_key, av_password=av_password
        )
        if self._cache_ttl > 0:
            self._cache[cache_key] = (now + self._cache_ttl, credentials)
        return credentials
