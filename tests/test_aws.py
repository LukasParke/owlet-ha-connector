"""Tests for the AWS STS + Kinesis Video client used for camera clips."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from urllib.parse import parse_qs

import pytest

from custom_components.owlet_connect.aws import (
    OwletAwsAuthError,
    OwletAwsClient,
    OwletAwsError,
    sign_aws_v4,
)

from .helpers import (
    FAKE_MP4,
    HLS_PLAYBACK_URL,
    KVS_CLIP_URL,
    KVS_DATA_ENDPOINT,
    KVS_ENDPOINT_URL,
    KVS_HLS_URL,
    STS_RESPONSE_XML,
    STS_URL,
    register_aws,
    sequence,
)

ROLE_ARN = "arn:aws:iam::750865101069:role/owlet-enduser-mobile-client"


def _make_aws(api_session, token: str = "firebase-id-token-1") -> OwletAwsClient:
    async def _token() -> str:
        return token

    return OwletAwsClient(api_session, _token)


def _form(data) -> dict[str, list[str]]:
    if isinstance(data, dict):
        return {key: [str(value)] for key, value in data.items()}
    if isinstance(data, (bytes, bytearray)):
        data = data.decode("utf-8")
    return parse_qs(str(data)) if data is not None else {}


def _json_body(data) -> dict:
    if isinstance(data, dict):
        return data
    if isinstance(data, (bytes, bytearray, str)):
        return json.loads(data)
    return {}


def _kvs_calls(aioclient_mock, url: str) -> list[tuple]:
    return [
        call
        for call in aioclient_mock.mock_calls
        if call[0].upper() == "POST" and str(call[1]) == url
    ]


# ---------------------------------------------------------------------------
# SigV4
# ---------------------------------------------------------------------------
def test_sign_aws_v4_matches_aws_test_suite_vector():
    """Official AWS SigV4 test suite "get-vanilla" request."""
    result = sign_aws_v4(
        "GET",
        "https://example.amazonaws.com/",
        {},
        b"",
        region="us-east-1",
        service="service",
        access_key="AKIDEXAMPLE",
        secret_key="wJalrXUtnFEMI/K7MDENG+bPxRfiCYEXAMPLEKEY",
        now=datetime(2015, 8, 30, 12, 36, 0, tzinfo=timezone.utc),
        sign_content_sha256=False,
    )
    assert result["x-amz-date"] == "20150830T123600Z"
    assert result["Authorization"] == (
        "AWS4-HMAC-SHA256 "
        "Credential=AKIDEXAMPLE/20150830/us-east-1/service/aws4_request, "
        "SignedHeaders=host;x-amz-date, "
        "Signature=5fa00fa31553b73ebf1942676e86291e8372ff2a2260956d9b8aae1d763fbf31"
    )


def test_sign_aws_v4_includes_security_token_and_payload_hash():
    result = sign_aws_v4(
        "POST",
        "https://kvs-data.example/getClip",
        {"content-type": "application/json"},
        b"{}",
        region="us-east-2",
        service="kinesisvideo",
        access_key="ASIAEXAMPLE",
        secret_key="secret",
        session_token="session-token",
        now=datetime(2026, 12, 22, 12, 0, 0, tzinfo=timezone.utc),
    )
    assert result["x-amz-date"] == "20261222T120000Z"
    assert result["x-amz-security-token"] == "session-token"
    assert result["x-amz-content-sha256"] == (
        "44136fa355b3678a1146ad16f7e8649e94fb4fc21fe77e8310c060f61caaff8a"
    )
    assert "SignedHeaders=content-type;host;x-amz-content-sha256;x-amz-date;x-amz-security-token" in result["Authorization"]
    assert "Credential=ASIAEXAMPLE/20261222/us-east-2/kinesisvideo/aws4_request" in result["Authorization"]
    # The Host header is signed but left to aiohttp to send.
    assert "host" not in result


# ---------------------------------------------------------------------------
# STS
# ---------------------------------------------------------------------------
async def test_assume_role_parses_credentials(aioclient_mock, api_session):
    aioclient_mock.post(STS_URL, text=STS_RESPONSE_XML, headers={"Content-Type": "text/xml"})
    aws = _make_aws(api_session, token="firebase-id-token-9")

    credentials = await aws.async_assume_role("us-east-2", ROLE_ARN)

    assert credentials.access_key == "ASIAEXAMPLEACCESSKEY"
    assert credentials.secret_key == "example-secret-access-key"
    assert credentials.session_token == "example-session-token"
    assert credentials.expires_at == 4070908800.0  # 2099-01-01T00:00:00Z

    [call] = aioclient_mock.mock_calls
    method, url, data, _headers = call
    assert method.upper() == "POST"
    assert str(url) == STS_URL
    form = _form(data)
    assert form["Action"] == ["AssumeRoleWithWebIdentity"]
    assert form["Version"] == ["2011-06-15"]
    assert form["RoleArn"] == [ROLE_ARN]
    assert form["RoleSessionName"] == ["owlet-connect"]
    assert form["WebIdentityToken"] == ["firebase-id-token-9"]
    assert form["DurationSeconds"] == ["3600"]


async def test_assume_role_auth_error(aioclient_mock, api_session):
    aioclient_mock.post(
        STS_URL,
        status=403,
        text=(
            "<ErrorResponse xmlns='https://sts.amazonaws.com/doc/2011-06-15/'>"
            "<Error><Type>Sender</Type><Code>InvalidIdentityToken</Code>"
            "<Message>Token expired</Message></Error></ErrorResponse>"
        ),
        headers={"Content-Type": "text/xml"},
    )
    aws = _make_aws(api_session)
    with pytest.raises(OwletAwsAuthError) as excinfo:
        await aws.async_assume_role("us-east-2", ROLE_ARN)
    assert "InvalidIdentityToken" in str(excinfo.value)
    assert "Token expired" in str(excinfo.value)


async def test_assume_role_server_error(aioclient_mock, api_session):
    aioclient_mock.post(STS_URL, status=503, text="unavailable")
    aws = _make_aws(api_session)
    with pytest.raises(OwletAwsError) as excinfo:
        await aws.async_assume_role("us-east-2", ROLE_ARN)
    assert not isinstance(excinfo.value, OwletAwsAuthError)


async def test_assume_role_missing_credentials(aioclient_mock, api_session):
    aioclient_mock.post(STS_URL, text="<AssumeRoleWithWebIdentityResponse/>")
    aws = _make_aws(api_session)
    with pytest.raises(OwletAwsError):
        await aws.async_assume_role("us-east-2", ROLE_ARN)


# ---------------------------------------------------------------------------
# Kinesis Video
# ---------------------------------------------------------------------------
async def test_hls_url_flow_and_caching(aioclient_mock, api_session):
    register_aws(aioclient_mock)
    aws = _make_aws(api_session)

    url = await aws.async_get_hls_url(
        "emma-camera-stream-2", 1797933600.0, 1797933630.0, region="us-east-2", role_arn=ROLE_ARN
    )
    assert url == HLS_PLAYBACK_URL

    # Cached: STS, GetDataEndpoint and GetHLSStreamingSessionURL are not repeated.
    again = await aws.async_get_hls_url(
        "emma-camera-stream-2", 1797933600.0, 1797933630.0, region="us-east-2", role_arn=ROLE_ARN
    )
    assert again == HLS_PLAYBACK_URL
    sts_calls = _kvs_calls(aioclient_mock, STS_URL)
    endpoint_calls = _kvs_calls(aioclient_mock, KVS_ENDPOINT_URL)
    hls_calls = _kvs_calls(aioclient_mock, KVS_HLS_URL)
    assert len(sts_calls) == 1
    assert len(endpoint_calls) == 1
    assert len(hls_calls) == 1

    # GetDataEndpoint request
    _, _url, data, headers = endpoint_calls[0]
    assert _json_body(data) == {
        "StreamName": "emma-camera-stream-2",
        "APIName": "GET_HLS_STREAMING_SESSION_URL",
    }
    assert headers["Authorization"].startswith(
        "AWS4-HMAC-SHA256 Credential=ASIAEXAMPLEACCESSKEY/"
    )
    assert headers["x-amz-security-token"] == "example-session-token"
    assert "x-amz-content-sha256" in headers
    assert headers["content-type"] == "application/json"

    # GetHLSStreamingSessionURL request
    _, _url, data, headers = hls_calls[0]
    body = _json_body(data)
    assert body["StreamName"] == "emma-camera-stream-2"
    assert body["PlaybackMode"] == "ON_DEMAND"
    assert body["Expires"] == 3600
    assert body["HLSFragmentSelector"] == {
        "FragmentSelectorType": "PRODUCER_TIMESTAMP",
        "TimestampRange": {
            "StartTimestamp": 1797933600.0,
            "EndTimestamp": 1797933630.0,
        },
    }
    assert headers["Authorization"].startswith("AWS4-HMAC-SHA256 ")


async def test_get_clip_returns_mp4_bytes(aioclient_mock, api_session):
    register_aws(aioclient_mock)
    aws = _make_aws(api_session)

    data = await aws.async_get_clip(
        "emma-camera-stream-2", 1797933600.0, 1797933630.0, region="us-east-2", role_arn=ROLE_ARN
    )
    assert data == FAKE_MP4

    clip_calls = _kvs_calls(aioclient_mock, KVS_CLIP_URL)
    assert len(clip_calls) == 1
    _, _url, request_data, headers = clip_calls[0]
    assert _json_body(request_data) == {
        "StreamName": "emma-camera-stream-2",
        "ClipFragmentSelector": {
            "FragmentSelectorType": "PRODUCER_TIMESTAMP",
            "TimestampRange": {
                "StartTimestamp": 1797933600.0,
                "EndTimestamp": 1797933630.0,
            },
        },
    }
    assert headers["content-type"] == "application/json"


async def test_kvs_auth_failure_refreshes_credentials_and_retries(
    aioclient_mock, api_session
):
    aioclient_mock.post(STS_URL, text=STS_RESPONSE_XML, headers={"Content-Type": "text/xml"})
    aioclient_mock.post(
        KVS_ENDPOINT_URL,
        side_effect=sequence(
            {"status": 403, "json": {"message": "ExpiredTokenException"}},
            {"json": {"DataEndpoint": KVS_DATA_ENDPOINT}},
        ),
    )
    aioclient_mock.post(KVS_CLIP_URL, content=FAKE_MP4, headers={"Content-Type": "video/mp4"})
    aws = _make_aws(api_session)

    data = await aws.async_get_clip(
        "emma-camera-stream-2", 100.0, 130.0, region="us-east-2", role_arn=ROLE_ARN
    )
    assert data == FAKE_MP4
    assert len(_kvs_calls(aioclient_mock, KVS_ENDPOINT_URL)) == 2
    # A fresh STS call was made after the 403.
    assert len(_kvs_calls(aioclient_mock, STS_URL)) == 2


async def test_kvs_persistent_auth_failure_raises(aioclient_mock, api_session):
    aioclient_mock.post(STS_URL, text=STS_RESPONSE_XML, headers={"Content-Type": "text/xml"})
    aioclient_mock.post(
        KVS_ENDPOINT_URL, status=403, json={"message": "AccessDeniedException"}
    )
    aws = _make_aws(api_session)
    with pytest.raises(OwletAwsAuthError) as excinfo:
        await aws.async_get_hls_url(
            "emma-camera-stream-2", 100.0, 130.0, region="us-east-2", role_arn=ROLE_ARN
        )
    assert "AccessDeniedException" in str(excinfo.value)
    assert len(_kvs_calls(aioclient_mock, STS_URL)) == 2


async def test_get_clip_rejects_json_error_payload(aioclient_mock, api_session):
    aioclient_mock.post(STS_URL, text=STS_RESPONSE_XML, headers={"Content-Type": "text/xml"})
    aioclient_mock.post(KVS_ENDPOINT_URL, json={"DataEndpoint": KVS_DATA_ENDPOINT})
    aioclient_mock.post(
        KVS_CLIP_URL,
        status=200,
        json={"message": "No fragments found"},
        headers={"Content-Type": "application/json"},
    )
    aws = _make_aws(api_session)
    with pytest.raises(OwletAwsError) as excinfo:
        await aws.async_get_clip(
            "emma-camera-stream-2", 100.0, 130.0, region="us-east-2", role_arn=ROLE_ARN
        )
    assert "No fragments found" in str(excinfo.value)


async def test_get_data_endpoint_without_endpoint_raises(aioclient_mock, api_session):
    aioclient_mock.post(STS_URL, text=STS_RESPONSE_XML, headers={"Content-Type": "text/xml"})
    aioclient_mock.post(KVS_ENDPOINT_URL, json={})
    aws = _make_aws(api_session)
    with pytest.raises(OwletAwsError):
        await aws.async_get_data_endpoint(
            "emma-camera-stream-2", region="us-east-2", role_arn=ROLE_ARN
        )
