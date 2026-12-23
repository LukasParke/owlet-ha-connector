"""Tests for the embedded native video runtime plumbing."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from homeassistant.exceptions import HomeAssistantError

from custom_components.owlet_connect.api import OwletApiClient
from custom_components.owlet_connect.button import OwletNativeProbeButton
from custom_components.owlet_connect.const import ENVIRONMENTS, REGION_PROD
from custom_components.owlet_connect.native import const as native_const
from custom_components.owlet_connect.native import downloader
from custom_components.owlet_connect.native.cloud import NativeCloudAdapter
from custom_components.owlet_connect.native.exceptions import (
    OwletAuthenticationError,
    OwletCameraNotFoundError,
    OwletConnectionError,
)
from custom_components.owlet_connect.native.manager import OwletRuntimeError

from .conftest import FIREBASE_SIGNIN
from .helpers import IDENTITY_RE, KMS_URL


async def _adapter(aioclient_mock, api_session, *, email="test@example.com"):
    aioclient_mock.post(IDENTITY_RE, json=FIREBASE_SIGNIN)
    client = OwletApiClient(
        api_session, ENVIRONMENTS[REGION_PROD], email, "secret", language="en"
    )
    await client.async_login()
    return NativeCloudAdapter(client, api_session)


async def test_native_kms_credentials(aioclient_mock, api_session):
    adapter = await _adapter(aioclient_mock, api_session)
    aioclient_mock.get(
        KMS_URL,
        json={"tutkid": "UID-1", "authKey": "AUTH-KEY-1", "password": "AV-PASS-1"},
    )

    credentials = await adapter.async_get_camera_credentials("OC0982091907118")
    assert credentials.uid == "UID-1"
    assert credentials.auth_key == "AUTH-KEY-1"
    assert credentials.av_password == "AV-PASS-1"

    kms_calls = [
        call for call in aioclient_mock.mock_calls if "camera-kms" in str(call[1])
    ]
    assert len(kms_calls) == 1
    method, url, _data, headers = kms_calls[0]
    assert method.upper() == "GET"
    assert str(url) == KMS_URL
    # camera-kms expects the raw Firebase ID token, not "Bearer ...".
    assert headers["Authorization"] == "firebase-id-token-1"
    assert headers["Accept-Language"] == "en"


async def test_native_kms_authentication_error(aioclient_mock, api_session):
    adapter = await _adapter(aioclient_mock, api_session)
    aioclient_mock.get(KMS_URL, status=401, json={"message": "unauthorized"})
    with pytest.raises(OwletAuthenticationError):
        await adapter.async_get_camera_credentials("OC0982091907118")


async def test_native_kms_error_mapped_to_camera_not_found(aioclient_mock, api_session):
    adapter = await _adapter(aioclient_mock, api_session)
    kms_url = "https://camera-kms.owletdata.com/kms/OCUNKNOWN123"
    aioclient_mock.get(kms_url, status=403, json={"message": "forbidden"})
    # Firestore discovery also fails (no documents registered).
    aioclient_mock.get(
        "https://firestore.googleapis.com/v1/projects/owletcare-prod/databases/(default)/documents/accounts/uid-123456",
        status=403,
        json={"error": {"message": "forbidden"}},
    )
    with pytest.raises(OwletCameraNotFoundError):
        await adapter.async_get_camera_credentials("OCUNKNOWN123")


async def test_native_kms_firestore_discovery_fallback(aioclient_mock, api_session):
    adapter = await _adapter(aioclient_mock, api_session)
    user_dsn = "OCUSER12345"
    internal_dsn = "OCINTERNAL123"
    base = "https://firestore.googleapis.com/v1/projects/owletcare-prod/databases/(default)/documents"
    aioclient_mock.get(
        f"https://camera-kms.owletdata.com/kms/{user_dsn}",
        status=403,
        json={"message": "forbidden"},
    )
    aioclient_mock.get(
        f"{base}/accounts/uid-123456",
        json={"fields": {"serviceKeys": {"mapValue": {"fields": {"svc1": {"stringValue": "x"}}}}}},
    )
    aioclient_mock.get(
        f"{base}/services/svc1",
        json={"fields": {"deviceKey": {"stringValue": "dev1"}}},
    )
    aioclient_mock.get(
        f"{base}/devices/dev1",
        json={"fields": {"dsn": {"stringValue": internal_dsn}}},
    )
    aioclient_mock.get(
        f"https://camera-kms.owletdata.com/kms/{internal_dsn}",
        json={"uid": "UID-INT", "authkey": "AK-INT", "avPassword": "PW-INT"},
    )

    credentials = await adapter.async_get_camera_credentials(user_dsn)
    assert credentials.uid == "UID-INT"
    assert credentials.auth_key == "AK-INT"
    assert credentials.av_password == "PW-INT"


async def test_native_kms_incomplete_payload(aioclient_mock, api_session):
    adapter = await _adapter(aioclient_mock, api_session)
    aioclient_mock.get(KMS_URL, json={"unrelated": True})
    with pytest.raises(OwletConnectionError):
        await adapter.async_get_camera_credentials("OC0982091907118")


def test_vendored_helper_release_constants():
    assert native_const.EXPECTED_HELPER_VERSION == "0.9.4"
    assert native_const.HELPER_RELEASE_TAG == "helper-0.9.4"
    assert downloader.RELEASE_BASE_URL == (
        "https://github.com/LukasParke/owlet-ha-connector/releases/download/helper-0.9.4"
    )
    # Stream capture + Bionic linker are part of the pinned helper archive.
    assert "bin/stream_capture" in downloader._ALLOWED_FILES
    assert "runtime/bin/linker64" in downloader._ALLOWED_FILES
    checksums = (
        "405502cc776f1851c1d0c6cd94fdee656b65120b7fd8f7f65d0bbc139001782f  "
        "owlet-cam-helper-x86_64.tar.gz\n"
        "8f49bc7f29a7adbf390acccb855163a360dd7a8ed0c6caa655c475d2170a0b12  "
        "owlet-cam-helper-aarch64.tar.gz\n"
    )
    assert downloader._checksum_for_asset(checksums.encode(), "owlet-cam-helper-x86_64.tar.gz") == (
        "405502cc776f1851c1d0c6cd94fdee656b65120b7fd8f7f65d0bbc139001782f"
    )
    assert downloader._checksum_for_asset(checksums.encode(), "owlet-cam-helper-aarch64.tar.gz") == (
        "8f49bc7f29a7adbf390acccb855163a360dd7a8ed0c6caa655c475d2170a0b12"
    )


def test_native_helper_invocation_uses_bionic_linker(tmp_path):
    from custom_components.owlet_connect.native.manager import (
        OwletRuntimeManager,
        PreparedRuntime,
        RuntimeManifest,
    )

    helper_root = tmp_path / "helper"
    library_dir = tmp_path / "libs"
    manifest = RuntimeManifest(
        version="0.9.4",
        architecture="x86_64",
        root=helper_root,
        files=frozenset({"bin/stream_capture"}),
    )
    prepared = PreparedRuntime(
        manifest=manifest,
        library_directory=library_dir,
        libraries=(),
        source_sha256="abc",
    )
    command, environment = OwletRuntimeManager._helper_invocation(
        prepared, "stream_capture"
    )
    assert command == (
        str(helper_root / "runtime/bin/linker64"),
        str(helper_root / "bin/stream_capture"),
    )
    assert environment == {
        "LD_LIBRARY_PATH": f"{helper_root / 'runtime/lib64'}:{library_dir}"
    }


async def test_native_probe_button_presses_manager():
    runtime = SimpleNamespace(entry_id="entry-1")
    manager = MagicMock()
    manager.async_prepare_and_probe_libraries = AsyncMock()
    button = OwletNativeProbeButton(runtime, "profile-1", manager)
    assert button.unique_id == "entry-1_profile_profile-1_native_probe"

    await button.async_press()
    manager.async_prepare_and_probe_libraries.assert_awaited_once()

    manager.async_prepare_and_probe_libraries = AsyncMock(
        side_effect=OwletRuntimeError("library_probe_failed", "boom")
    )
    with pytest.raises(HomeAssistantError):
        await button.async_press()


def test_store_uploaded_path_private_storage(tmp_path):
    from custom_components.owlet_connect.native.upload import (
        OwletUploadError,
        store_uploaded_path,
    )

    source = tmp_path / "package.owletcam"
    source.write_bytes(b"owletcam-bytes")
    uploads = tmp_path / "uploads"
    uploads.mkdir()
    stored = store_uploaded_path(source, uploads)
    files = list(uploads.iterdir())
    assert len(files) == 1
    assert files[0].suffix == ".owletcam"
    assert files[0].name.startswith("application-")
    assert files[0].read_bytes() == b"owletcam-bytes"
    assert stored.size == len(b"owletcam-bytes")

    bad = tmp_path / "notes.txt"
    bad.write_bytes(b"nope")
    with pytest.raises(OwletUploadError):
        store_uploaded_path(bad, uploads)
