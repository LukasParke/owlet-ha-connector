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
    CLIPS,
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
CLIPS_RE = re.compile(
    rf"https://accounts\.owletdata\.com/v2/accounts/{UID}/profiles/profile-1/clips\?.*"
)
ACCOUNT_CLIPS_URL = f"{PROD}/v2/accounts/{UID}/clips"
EVENTS_RE = re.compile(rf"https://accounts\.owletdata\.com/v2/accounts/{UID}/events(\?.*)?$")

# AWS STS + Kinesis Video mocks
AWS_REGION = "us-east-2"
STS_URL = f"https://sts.{AWS_REGION}.amazonaws.com/"
KVS_ENDPOINT_URL = f"https://kinesisvideo.{AWS_REGION}.amazonaws.com/getDataEndpoint"
KVS_DATA_ENDPOINT = "https://kvs-data.example"
KVS_HLS_URL = f"{KVS_DATA_ENDPOINT}/getHLSStreamingSessionURL"
KVS_CLIP_URL = f"{KVS_DATA_ENDPOINT}/getClip"
HLS_PLAYBACK_URL = "https://kvs-data.example/hls/session.m3u8?SessionToken=abc123"
FAKE_MP4 = b"\x00\x00\x00\x18ftypmp42\x00\x00\x00\x00mp42isom" + b"\x00" * 32

STS_RESPONSE_XML = """<AssumeRoleWithWebIdentityResponse xmlns="https://sts.amazonaws.com/doc/2011-06-15/">
  <AssumeRoleWithWebIdentityResult>
    <AssumedRoleUser>
      <Arn>arn:aws:sts::750865101069:assumed-role/owlet-enduser-mobile-client/owlet-connect</Arn>
      <AssumedRoleId>AROAEXAMPLE:owlet-connect</AssumedRoleId>
    </AssumedRoleUser>
    <Credentials>
      <AccessKeyId>ASIAEXAMPLEACCESSKEY</AccessKeyId>
      <SecretAccessKey>example-secret-access-key</SecretAccessKey>
      <SessionToken>example-session-token</SessionToken>
      <Expiration>2099-01-01T00:00:00Z</Expiration>
    </Credentials>
  </AssumeRoleWithWebIdentityResult>
  <ResponseMetadata><RequestId>req-1</RequestId></ResponseMetadata>
</AssumeRoleWithWebIdentityResponse>"""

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
        kwargs = dict(items.pop(0))
        if "content" in kwargs:
            kwargs["response"] = kwargs.pop("content")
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
    mock.get(CLIPS_RE, json={"clips": CLIPS})
    mock.get(ACCOUNT_CLIPS_URL, json={"clips": CLIPS})
    mock.get(EVENTS_RE, json={"events": []})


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


def register_aws(
    mock: AiohttpClientMocker,
    *,
    hls_url: str = HLS_PLAYBACK_URL,
    clip: bytes = FAKE_MP4,
) -> None:
    """Register AWS STS + Kinesis Video responses for camera clip tests."""
    mock.post(STS_URL, text=STS_RESPONSE_XML, headers={"Content-Type": "text/xml"})
    mock.post(KVS_ENDPOINT_URL, json={"DataEndpoint": KVS_DATA_ENDPOINT})
    mock.post(KVS_HLS_URL, json={"HLSStreamingSessionURL": hls_url})
    mock.post(KVS_CLIP_URL, content=clip, headers={"Content-Type": "video/mp4"})


def make_test_mp4() -> bytes:
    """Create a tiny valid MP4 (3 frames, 64x48) for camera snapshot tests."""
    import io

    import av

    buffer = io.BytesIO()
    with av.open(buffer, mode="w", format="mp4") as container:
        stream = container.add_stream("mpeg4", rate=5)
        stream.width = 64
        stream.height = 48
        stream.pix_fmt = "yuv420p"
        for index in range(3):
            frame = av.VideoFrame(64, 48, "yuv420p")
            for plane in frame.planes:
                plane.update(bytes([100 + index * 10]) * plane.buffer_size)
            for packet in stream.encode(frame):
                container.mux(packet)
        for packet in stream.encode():
            container.mux(packet)
    return buffer.getvalue()


# Owlet-To-Rtsp bridge mocks and camera KMS credentials
BRIDGE_URL = "http://bridge.local:8088"
BRIDGE_CAMERAS_URL = f"{BRIDGE_URL}/api/cameras"
BRIDGE_VITALS_URL = f"{BRIDGE_URL}/api/vitals"
BRIDGE_SNAPSHOT_URL = f"{BRIDGE_URL}/img/nursery.jpg"
BRIDGE_CAMERAS = {
    "cameras": [
        {
            "name": "nursery",
            "camera_dsn": "OC0982091907118",
            "stream_up": True,
            "codec": "H.264",
            "have_key": True,
        }
    ],
    "rtsp_port": 18554,
    "http_port": 1985,
    "webrtc_port": 18555,
}
BRIDGE_VITALS = {
    "units": "metric",
    "devices": [
        {
            "dsn": "nursery",
            "name": "nursery",
            "kind": "cam",
            "model": "Owlet Cam",
            "ts": 1797933600,
            "sensors": {
                "temperature": 21.5,
                "humidity": 48.2,
                "noise": 36.1,
                "brightness": 120.0,
                "wifi_rssi": -55,
            },
        }
    ],
}
BRIDGE_JPEG = b"\xff\xd8\xff\xe0" + b"\x00" * 16 + b"\xff\xd9"

KMS_URL = "https://camera-kms.owletdata.com/kms/OC0982091907118"


def register_bridge(
    mock: AiohttpClientMocker,
    *,
    cameras: dict | None = None,
    vitals: dict | None = None,
    snapshot: bytes = BRIDGE_JPEG,
) -> None:
    """Register Owlet-To-Rtsp bridge HTTP responses."""
    mock.get(BRIDGE_CAMERAS_URL, json=cameras if cameras is not None else BRIDGE_CAMERAS)
    mock.get(BRIDGE_VITALS_URL, json=vitals if vitals is not None else BRIDGE_VITALS)
    mock.get(
        BRIDGE_SNAPSHOT_URL,
        content=snapshot,
        headers={"Content-Type": "image/jpeg"},
    )
