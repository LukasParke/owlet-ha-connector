"""AWS STS + Kinesis Video helpers for Owlet camera clips.

The Owlet Android apps obtain temporary AWS credentials from STS with the
user's Firebase ID token (``AssumeRoleWithWebIdentity`` using the
``owlet-enduser-mobile-client`` role) and then use Kinesis Video /
Kinesis Video Archived Media to play recorded camera clips:

* ``POST https://kinesisvideo.{region}.amazonaws.com/getDataEndpoint``
* ``POST {dataEndpoint}/getHLSStreamingSessionURL`` (HLS playback)
* ``POST {dataEndpoint}/getClip`` (MP4 download)

Both clip requests use ``PRODUCER_TIMESTAMP`` fragment selectors with the
clip's start/end timestamps, exactly like the Dream app. Requests are signed
with AWS Signature Version 4 (service ``kinesisvideo``).
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import logging
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Awaitable, Callable
from urllib.parse import parse_qsl, quote, urlsplit
from xml.etree import ElementTree

import aiohttp

_LOGGER = logging.getLogger(__name__)

REQUEST_TIMEOUT = aiohttp.ClientTimeout(total=60)
CREDENTIAL_EXPIRY_MARGIN = 300  # seconds
HLS_SESSION_EXPIRES = 3600  # seconds (KVS allows 300..43200)
HLS_CACHE_MARGIN = 120  # seconds
SESSION_NAME = "owlet-connect"
STS_API_VERSION = "2011-06-15"


class OwletAwsError(Exception):
    """An AWS request failed."""


class OwletAwsAuthError(OwletAwsError):
    """STS or Kinesis Video rejected the credentials / web identity token."""


@dataclass
class AwsCredentials:
    """Temporary AWS credentials returned by STS."""

    access_key: str
    secret_key: str
    session_token: str
    expires_at: float


@dataclass
class _HlsSession:
    url: str
    expires_at: float


# ---------------------------------------------------------------------------
# AWS Signature Version 4
# ---------------------------------------------------------------------------
def _hmac_sha256(key: bytes, message: str) -> bytes:
    return hmac.new(key, message.encode("utf-8"), hashlib.sha256).digest()


def sign_aws_v4(
    method: str,
    url: str,
    headers: dict[str, str],
    body: bytes,
    *,
    region: str,
    service: str,
    access_key: str,
    secret_key: str,
    session_token: str | None = None,
    now: datetime | None = None,
    sign_content_sha256: bool = True,
) -> dict[str, str]:
    """Sign an HTTP request with AWS Signature Version 4.

    Returns the headers to send, including ``Authorization``. The ``host``
    header is included in the signature but not returned (aiohttp adds it
    from the URL). ``sign_content_sha256`` can be disabled for services whose
    canonical request does not include the ``x-amz-content-sha256`` header
    (some AWS SigV4 test vectors); Kinesis Video requests keep it enabled.
    """
    method = method.upper()
    parts = urlsplit(url)
    now = now or datetime.now(timezone.utc)
    amz_date = now.strftime("%Y%m%dT%H%M%SZ")
    date_stamp = now.strftime("%Y%m%d")
    payload_hash = hashlib.sha256(body or b"").hexdigest()

    signed: dict[str, str] = {
        key.lower(): value for key, value in headers.items() if key.lower() != "authorization"
    }
    signed.setdefault("host", parts.netloc)
    signed["x-amz-date"] = amz_date
    if sign_content_sha256:
        signed["x-amz-content-sha256"] = payload_hash
    if session_token:
        signed["x-amz-security-token"] = session_token

    canonical_uri = parts.path or "/"
    query_pairs = parse_qsl(parts.query, keep_blank_values=True)
    canonical_query = "&".join(
        f"{quote(key, safe='-_.~')}={quote(value, safe='-_.~')}"
        for key, value in sorted(query_pairs)
    )
    header_names = sorted(signed)
    canonical_headers = "".join(
        f"{name}:{signed[name].strip()}\n" for name in header_names
    )
    signed_headers = ";".join(header_names)
    canonical_request = "\n".join(
        [
            method,
            canonical_uri,
            canonical_query,
            canonical_headers,
            signed_headers,
            payload_hash,
        ]
    )
    scope = f"{date_stamp}/{region}/{service}/aws4_request"
    string_to_sign = "\n".join(
        [
            "AWS4-HMAC-SHA256",
            amz_date,
            scope,
            hashlib.sha256(canonical_request.encode("utf-8")).hexdigest(),
        ]
    )
    k_date = _hmac_sha256(("AWS4" + secret_key).encode("utf-8"), date_stamp)
    k_region = _hmac_sha256(k_date, region)
    k_service = _hmac_sha256(k_region, service)
    k_signing = _hmac_sha256(k_service, "aws4_request")
    signature = hmac.new(
        k_signing, string_to_sign.encode("utf-8"), hashlib.sha256
    ).hexdigest()

    result = {key: value for key, value in signed.items() if key != "host"}
    result["Authorization"] = (
        f"AWS4-HMAC-SHA256 Credential={access_key}/{scope}, "
        f"SignedHeaders={signed_headers}, Signature={signature}"
    )
    return result


# ---------------------------------------------------------------------------
# XML helpers for the STS query API
# ---------------------------------------------------------------------------
def _local_name(tag: Any) -> str:
    if not isinstance(tag, str):
        return ""
    return tag.rsplit("}", 1)[-1]


def _find_text(root: ElementTree.Element, name: str) -> str | None:
    for element in root.iter():
        if _local_name(element.tag) == name and element.text:
            return element.text.strip()
    return None


def _find_error(root: ElementTree.Element) -> tuple[str | None, str | None]:
    for element in root.iter():
        if _local_name(element.tag) == "Error":
            code = None
            message = None
            for child in element:
                if _local_name(child.tag) == "Code" and child.text:
                    code = child.text.strip()
                elif _local_name(child.tag) == "Message" and child.text:
                    message = child.text.strip()
            return code, message
    return None, None


def _parse_iso_datetime(value: str | None) -> float:
    if not value:
        return time.time() + 3600
    raw = value.strip()
    if raw.endswith("Z"):
        raw = raw[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(raw)
    except ValueError:
        return time.time() + 3600
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.timestamp()


# ---------------------------------------------------------------------------
# Client
# ---------------------------------------------------------------------------
class OwletAwsClient:
    """Exchange the Firebase ID token for AWS credentials and read KVS clips."""

    def __init__(
        self,
        session: aiohttp.ClientSession,
        id_token_provider: Callable[[], Awaitable[str]],
    ) -> None:
        self._session = session
        self._id_token_provider = id_token_provider
        self._credentials: dict[tuple[str, str], AwsCredentials] = {}
        self._lock = asyncio.Lock()
        self._data_endpoints: dict[tuple[str, str], str] = {}
        self._hls_sessions: dict[tuple[str, str, float, float], _HlsSession] = {}

    # ------------------------------------------------------------------
    # STS
    # ------------------------------------------------------------------
    async def async_assume_role(
        self, region: str, role_arn: str
    ) -> AwsCredentials:
        """POST AssumeRoleWithWebIdentity with the Firebase ID token."""
        token = await self._id_token_provider()
        url = f"https://sts.{region}.amazonaws.com/"
        form = {
            "Action": "AssumeRoleWithWebIdentity",
            "Version": STS_API_VERSION,
            "RoleArn": role_arn,
            "RoleSessionName": SESSION_NAME,
            "WebIdentityToken": token,
            "DurationSeconds": "3600",
        }
        try:
            async with self._session.post(
                url,
                data=form,
                headers={"Accept": "application/xml"},
                timeout=REQUEST_TIMEOUT,
            ) as resp:
                status = resp.status
                raw = await resp.text()
        except (aiohttp.ClientError, asyncio.TimeoutError) as err:
            raise OwletAwsError(f"Connection error talking to AWS STS: {err}") from err

        root: ElementTree.Element | None
        try:
            root = ElementTree.fromstring(raw.strip()) if raw.strip() else None
        except ElementTree.ParseError:
            root = None

        if status >= 400 or root is None:
            code = message = None
            if root is not None:
                code, message = _find_error(root)
            detail = " ".join(part for part in (code, message) if part) or raw[:200]
            text = f"AWS STS AssumeRoleWithWebIdentity failed (HTTP {status}): {detail}"
            if status in (400, 401, 403):
                raise OwletAwsAuthError(text)
            raise OwletAwsError(text)

        access_key = _find_text(root, "AccessKeyId")
        secret_key = _find_text(root, "SecretAccessKey")
        session_token = _find_text(root, "SessionToken")
        if not access_key or not secret_key or not session_token:
            raise OwletAwsError("AWS STS response did not contain credentials")
        credentials = AwsCredentials(
            access_key=access_key,
            secret_key=secret_key,
            session_token=session_token,
            expires_at=_parse_iso_datetime(_find_text(root, "Expiration")),
        )
        _LOGGER.debug("Obtained temporary AWS credentials for role %s", role_arn)
        return credentials

    async def _async_ensure_credentials(
        self, region: str, role_arn: str
    ) -> AwsCredentials:
        key = (region, role_arn)
        async with self._lock:
            credentials = self._credentials.get(key)
            if (
                credentials is not None
                and credentials.expires_at - time.time() > CREDENTIAL_EXPIRY_MARGIN
            ):
                return credentials
            credentials = await self.async_assume_role(region, role_arn)
            self._credentials[key] = credentials
            return credentials

    # ------------------------------------------------------------------
    # Kinesis Video (signed JSON requests)
    # ------------------------------------------------------------------
    async def _async_kvs_request(
        self,
        url: str,
        body: dict[str, Any],
        *,
        region: str,
        role_arn: str,
        binary: bool = False,
    ) -> Any:
        payload = json.dumps(body).encode("utf-8")
        for attempt in (0, 1):
            credentials = await self._async_ensure_credentials(region, role_arn)
            headers = sign_aws_v4(
                "POST",
                url,
                {"content-type": "application/json"},
                payload,
                region=region,
                service="kinesisvideo",
                access_key=credentials.access_key,
                secret_key=credentials.secret_key,
                session_token=credentials.session_token,
            )
            try:
                async with self._session.post(
                    url, data=payload, headers=headers, timeout=REQUEST_TIMEOUT
                ) as resp:
                    status = resp.status
                    content_type = resp.headers.get("Content-Type", "")
                    raw = await resp.read()
            except (aiohttp.ClientError, asyncio.TimeoutError) as err:
                raise OwletAwsError(
                    f"Connection error talking to Kinesis Video: {err}"
                ) from err

            if status in (401, 403) and attempt == 0:
                # Credentials may have been revoked early; refresh and retry.
                _LOGGER.debug(
                    "Kinesis Video returned %s; refreshing AWS credentials", status
                )
                self._credentials.pop((region, role_arn), None)
                continue

            if status >= 400 or (binary and "json" in content_type.lower()):
                message = raw[:200].decode("utf-8", "replace")
                try:
                    error_payload = json.loads(raw)
                    if isinstance(error_payload, dict):
                        message = str(
                            error_payload.get("message")
                            or error_payload.get("Message")
                            or error_payload.get("__type")
                            or message
                        )
                except ValueError:
                    pass
                text = f"Kinesis Video request failed (HTTP {status}): {message}"
                if status in (401, 403):
                    self._credentials.pop((region, role_arn), None)
                    raise OwletAwsAuthError(text)
                raise OwletAwsError(text)

            if binary:
                return raw
            if not raw:
                return {}
            try:
                data = json.loads(raw)
            except ValueError as err:
                raise OwletAwsError("Kinesis Video returned invalid JSON") from err
            return data if isinstance(data, dict) else {}

        raise OwletAwsAuthError("Kinesis Video rejected the AWS credentials")

    async def async_get_data_endpoint(
        self, stream: str, *, region: str, role_arn: str
    ) -> str:
        """Return (and cache) the KVS data endpoint for a stream."""
        key = (region, stream)
        endpoint = self._data_endpoints.get(key)
        if endpoint:
            return endpoint
        data = await self._async_kvs_request(
            f"https://kinesisvideo.{region}.amazonaws.com/getDataEndpoint",
            {"StreamName": stream, "APIName": "GET_HLS_STREAMING_SESSION_URL"},
            region=region,
            role_arn=role_arn,
        )
        endpoint = data.get("DataEndpoint")
        if not isinstance(endpoint, str) or not endpoint:
            raise OwletAwsError("Kinesis Video GetDataEndpoint returned no endpoint")
        endpoint = endpoint.rstrip("/")
        self._data_endpoints[key] = endpoint
        return endpoint

    async def async_get_hls_url(
        self,
        stream: str,
        start_timestamp: float,
        end_timestamp: float,
        *,
        region: str,
        role_arn: str,
    ) -> str:
        """Return an HLS playback URL for a clip (GetHLSStreamingSessionURL)."""
        cache_key = (
            region,
            stream,
            round(start_timestamp, 3),
            round(end_timestamp, 3),
        )
        cached = self._hls_sessions.get(cache_key)
        if cached is not None and cached.expires_at - time.time() > HLS_CACHE_MARGIN:
            return cached.url

        endpoint = await self.async_get_data_endpoint(
            stream, region=region, role_arn=role_arn
        )
        data = await self._async_kvs_request(
            f"{endpoint}/getHLSStreamingSessionURL",
            {
                "StreamName": stream,
                "PlaybackMode": "ON_DEMAND",
                "HLSFragmentSelector": {
                    "FragmentSelectorType": "PRODUCER_TIMESTAMP",
                    "TimestampRange": {
                        "StartTimestamp": round(start_timestamp, 3),
                        "EndTimestamp": round(end_timestamp, 3),
                    },
                },
                "Expires": HLS_SESSION_EXPIRES,
            },
            region=region,
            role_arn=role_arn,
        )
        url = data.get("HLSStreamingSessionURL")
        if not isinstance(url, str) or not url:
            raise OwletAwsError("Kinesis Video returned no HLS streaming session URL")

        # Keep the cache small: drop expired entries and the oldest extras.
        now = time.time()
        for key, session in list(self._hls_sessions.items()):
            if session.expires_at <= now:
                self._hls_sessions.pop(key, None)
        while len(self._hls_sessions) >= 16:
            oldest = min(self._hls_sessions, key=lambda k: self._hls_sessions[k].expires_at)
            self._hls_sessions.pop(oldest, None)
        self._hls_sessions[cache_key] = _HlsSession(
            url=url, expires_at=now + HLS_SESSION_EXPIRES
        )
        return url

    async def async_get_clip(
        self,
        stream: str,
        start_timestamp: float,
        end_timestamp: float,
        *,
        region: str,
        role_arn: str,
    ) -> bytes:
        """Download a clip as MP4 bytes (GetClip)."""
        endpoint = await self.async_get_data_endpoint(
            stream, region=region, role_arn=role_arn
        )
        data = await self._async_kvs_request(
            f"{endpoint}/getClip",
            {
                "StreamName": stream,
                "ClipFragmentSelector": {
                    "FragmentSelectorType": "PRODUCER_TIMESTAMP",
                    "TimestampRange": {
                        "StartTimestamp": round(start_timestamp, 3),
                        "EndTimestamp": round(end_timestamp, 3),
                    },
                },
            },
            region=region,
            role_arn=role_arn,
            binary=True,
        )
        if not isinstance(data, (bytes, bytearray)) or not data:
            raise OwletAwsError("Kinesis Video GetClip returned no media payload")
        return bytes(data)
