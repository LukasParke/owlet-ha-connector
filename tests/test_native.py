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


async def test_native_probe_button_prepares_runtime():
    from unittest.mock import patch

    runtime = SimpleNamespace(entry_id="entry-1")
    manager = MagicMock()
    button = OwletNativeProbeButton(runtime, "profile-1", manager)
    assert button.unique_id == "entry-1_profile_profile-1_native_probe"
    # Entity must be added to hass for async_press to have self.hass.
    button.hass = MagicMock()

    with patch(
        "custom_components.owlet_connect.button.async_prepare_runtime",
        new=AsyncMock(),
    ) as prepare:
        await button.async_press()
        prepare.assert_awaited_once_with(
            button.hass, runtime, manager, "profile-1", allow_acquire=True
        )

    with patch(
        "custom_components.owlet_connect.button.async_prepare_runtime",
        new=AsyncMock(side_effect=OwletRuntimeError("library_probe_failed", "boom")),
    ):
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


# ---------------------------------------------------------------------------
# Automatic runtime acquisition + caching
# ---------------------------------------------------------------------------
import asyncio
import base64
import hashlib
import io
import tarfile
from types import SimpleNamespace as _NS


def _apkpure_body(filename: str) -> tuple[bytes, str]:
    fn = base64.urlsafe_b64encode(filename.encode()).decode().rstrip("=")
    url = f"https://download.pureapk.com/b/XAPK/abc123?_fn={fn}&as=token"
    body = b"\x00\x01junk" + url.encode() + b"\x01\x02tail"
    return body, url


def test_select_apkpure_url_picks_pinned_version():
    from custom_components.owlet_connect.native import acquire

    body_336, url_336 = _apkpure_body("Owlet Dream_v3.36.0_apkpure.com.xapk")
    body_350, _ = _apkpure_body("Owlet Dream_v3.50.0_apkpure.com.xapk")
    body = body_350 + body_336
    assert acquire._select_apkpure_url(body) == url_336

    with pytest.raises(acquire.NativeAcquireError) as excinfo:
        acquire._select_apkpure_url(body_350)
    assert excinfo.value.code == "runtime_source_unavailable"


def test_acquire_constants_match_runtime_guard():
    from custom_components.owlet_connect.native import acquire, manager

    assert acquire.QEMU_BINARY_SHA256 == manager._QEMU_SHA256
    trusted = next(iter(acquire.TRUSTED_LIBRARY_SETS))
    assert len(trusted) == 5
    assert ("libIOTCAPIs.so", "3fbfc08b8fe67c1fb2495af0d0d5871d5e3b2a9207fe104284baaf8416d1bada") in trusted


def _ar_member(name: str, data: bytes) -> bytes:
    header = (
        f"{name:<16}{0:<12}{0:<6}{0:<6}{'100644':<8}{len(data):<10}`\n".encode()
    )
    return header + data + (b"\n" if len(data) % 2 else b"")


def test_extract_qemu_binary_from_deb(tmp_path):
    from custom_components.owlet_connect.native import acquire

    fake_binary = b"\x7fELFfake-qemu-aarch64-binary"
    tar_buffer = io.BytesIO()
    with tarfile.open(fileobj=tar_buffer, mode="w:xz") as archive:
        info = tarfile.TarInfo("usr/bin/qemu-aarch64")
        info.size = len(fake_binary)
        info.mode = 0o755
        archive.addfile(info, io.BytesIO(fake_binary))
    deb = (
        b"!<arch>\n"
        + _ar_member("debian-binary", b"2.0\n")
        + _ar_member("data.tar.xz", tar_buffer.getvalue())
    )
    deb_path = tmp_path / "qemu-user.deb"
    deb_path.write_bytes(deb)
    expected = hashlib.sha256(fake_binary).hexdigest()
    assert acquire._extract_qemu_binary_from_deb(deb_path, expected_sha256=expected) == fake_binary

    with pytest.raises(acquire.NativeAcquireError) as excinfo:
        acquire._extract_qemu_binary_from_deb(deb_path, expected_sha256="0" * 64)
    assert excinfo.value.code == "invalid_qemu_runtime"

    bad = tmp_path / "bad.deb"
    bad.write_bytes(b"not an ar archive")
    with pytest.raises(acquire.NativeAcquireError):
        acquire._extract_qemu_binary_from_deb(bad, expected_sha256=expected)

    target = tmp_path / "runtime" / "aarch64-emulated" / "bin" / "qemu-aarch64"
    acquire._write_qemu_binary(target, fake_binary)
    assert target.read_bytes() == fake_binary
    assert (target.stat().st_mode & 0o777) == 0o700


def test_verify_trusted_libraries():
    from custom_components.owlet_connect.native import acquire

    trusted = dict(next(iter(acquire.TRUSTED_LIBRARY_SETS)))
    app = SimpleNamespace(
        libraries={name: SimpleNamespace(sha256=sha) for name, sha in trusted.items()}
    )
    acquire.verify_trusted_libraries(app)

    tampered = dict(trusted)
    tampered["libIOTCAPIs.so"] = "0" * 64
    app_bad = SimpleNamespace(
        libraries={name: SimpleNamespace(sha256=sha) for name, sha in tampered.items()}
    )
    with pytest.raises(acquire.NativeAcquireError) as excinfo:
        acquire.verify_trusted_libraries(app_bad)
    assert excinfo.value.code == "library_incompatible"


class _PrepareManager:
    def __init__(self, *, present: bool):
        self.snapshot = SimpleNamespace(
            status="ready" if present else "not_prepared",
            proprietary_files_present=present,
            last_error_code=None,
        )
        self.refresh_calls = 0
        self.probe_calls = 0
        self.acquire_errors: list[str] = []
        self.notifications = 0
        self.stream_available = True

    async def async_refresh_proprietary_state(self):
        self.refresh_calls += 1
        self.snapshot.proprietary_files_present = True

    async def async_prepare_and_probe_libraries(self):
        self.probe_calls += 1
        self.snapshot.status = "ready"

    def notify_listeners(self):
        self.notifications += 1

    def record_acquisition_error(self, code):
        self.acquire_errors.append(code)
        self.snapshot.last_error_code = code
        self.snapshot.status = "error"


async def test_async_prepare_runtime_acquires_once_then_probes(tmp_path, monkeypatch):
    from custom_components.owlet_connect.native import acquire

    runtime = SimpleNamespace(
        native_acquire_lock=asyncio.Lock(),
        native_root=tmp_path,
        native_acquire_error=None,
    )
    manager = _PrepareManager(present=False)
    calls: list = []

    async def fake_acquire(hass, root):
        calls.append(root)
        return tmp_path / "uploads" / "application-x.xapk"

    async def fake_ensure_qemu(hass, session, root):
        calls.append(("qemu", root))
        return tmp_path / "qemu"

    monkeypatch.setattr(acquire, "async_acquire_runtime_package", fake_acquire)
    monkeypatch.setattr(acquire, "async_ensure_qemu", fake_ensure_qemu)
    monkeypatch.setattr(acquire, "normalized_machine", lambda: "aarch64")
    monkeypatch.setattr(acquire, "async_get_clientsession", lambda hass: None)

    hass = SimpleNamespace()
    await acquire.async_prepare_runtime(
        hass, runtime, manager, "profile-1", allow_acquire=True
    )
    assert calls == [tmp_path]
    assert manager.refresh_calls == 1
    assert manager.probe_calls == 1
    assert manager.notifications == 1
    assert runtime.native_acquire_error is None

    # Second call: package is present, so no acquisition happens.
    await acquire.async_prepare_runtime(
        hass, runtime, manager, "profile-1", allow_acquire=True
    )
    assert calls == [tmp_path]
    assert manager.probe_calls == 2


async def test_async_prepare_runtime_x86_64_provisions_qemu(tmp_path, monkeypatch):
    from custom_components.owlet_connect.native import acquire

    runtime = SimpleNamespace(
        native_acquire_lock=asyncio.Lock(),
        native_root=tmp_path,
        native_acquire_error=None,
    )
    manager = _PrepareManager(present=True)
    ensured: list = []

    async def fake_ensure_qemu(hass, session, root):
        ensured.append(root)
        return tmp_path / "qemu"

    async def fail_acquire(hass, root):
        raise AssertionError("should not acquire when package present")

    monkeypatch.setattr(acquire, "async_ensure_qemu", fake_ensure_qemu)
    monkeypatch.setattr(acquire, "async_acquire_runtime_package", fail_acquire)
    monkeypatch.setattr(acquire, "normalized_machine", lambda: "x86_64")
    monkeypatch.setattr(acquire, "async_get_clientsession", lambda hass: None)

    await acquire.async_prepare_runtime(
        SimpleNamespace(), runtime, manager, "profile-1", allow_acquire=False
    )
    assert ensured == [tmp_path]
    assert manager.probe_calls == 1

    # Auto-acquire disabled and nothing staged -> no work, no QEMU download.
    ensured.clear()
    fresh_runtime = SimpleNamespace(
        native_acquire_lock=asyncio.Lock(),
        native_root=tmp_path,
        native_acquire_error=None,
    )
    empty_manager = _PrepareManager(present=False)
    await acquire.async_prepare_runtime(
        SimpleNamespace(), fresh_runtime, empty_manager, "profile-1", allow_acquire=False
    )
    assert ensured == []
    assert empty_manager.probe_calls == 0


async def test_async_prepare_runtime_records_acquisition_failure(
    tmp_path, monkeypatch
):
    from custom_components.owlet_connect.native import acquire

    runtime = SimpleNamespace(
        native_acquire_lock=asyncio.Lock(),
        native_root=tmp_path,
        native_acquire_error=None,
    )
    manager = _PrepareManager(present=False)

    async def failing_acquire(hass, root):
        raise acquire.NativeAcquireError(
            "runtime_source_unavailable", "no pinned bundle"
        )

    monkeypatch.setattr(acquire, "async_acquire_runtime_package", failing_acquire)
    monkeypatch.setattr(acquire, "normalized_machine", lambda: "aarch64")
    monkeypatch.setattr(acquire, "async_get_clientsession", lambda hass: None)

    with pytest.raises(OwletRuntimeError) as excinfo:
        await acquire.async_prepare_runtime(
            SimpleNamespace(), runtime, manager, "profile-1", allow_acquire=True
        )
    assert excinfo.value.code == "runtime_source_unavailable"
    assert manager.acquire_errors == ["runtime_source_unavailable"]
    assert runtime.native_acquire_error.startswith("runtime_source_unavailable")
    assert manager.probe_calls == 0


async def test_native_kms_credentials_are_cached(aioclient_mock, api_session):
    adapter = await _adapter(aioclient_mock, api_session)
    aioclient_mock.get(
        KMS_URL,
        json={"tutkid": "UID-C", "authKey": "AK-C", "password": "PW-C"},
    )

    first = await adapter.async_get_camera_credentials("OC0982091907118")
    second = await adapter.async_get_camera_credentials("OC0982091907118")
    assert first == second
    kms_calls = [
        call for call in aioclient_mock.mock_calls if "camera-kms" in str(call[1])
    ]
    assert len(kms_calls) == 1

    adapter.invalidate("OC0982091907118")
    third = await adapter.async_get_camera_credentials("OC0982091907118")
    assert third == first
    kms_calls = [
        call for call in aioclient_mock.mock_calls if "camera-kms" in str(call[1])
    ]
    assert len(kms_calls) == 2


class _PrewarmManager(_PrepareManager):
    def __init__(self, *, present: bool):
        super().__init__(present=present)
        self.prewarm_calls = 0

    async def async_prewarm_stream(self):
        self.prewarm_calls += 1
        return "http://127.0.0.1:9999/owlet-cam.ts"


async def test_async_prepare_runtime_prewarms_when_keep_warm(tmp_path, monkeypatch):
    from custom_components.owlet_connect.native import acquire

    async def fake_ensure_qemu(hass, session, root):
        return tmp_path / "qemu"

    monkeypatch.setattr(acquire, "async_ensure_qemu", fake_ensure_qemu)
    monkeypatch.setattr(acquire, "normalized_machine", lambda: "x86_64")
    monkeypatch.setattr(acquire, "async_get_clientsession", lambda hass: None)

    runtime = SimpleNamespace(
        native_acquire_lock=asyncio.Lock(),
        native_root=tmp_path,
        native_acquire_error=None,
        native_keep_warm=True,
    )
    manager = _PrewarmManager(present=True)
    await acquire.async_prepare_runtime(
        SimpleNamespace(), runtime, manager, "profile-1", allow_acquire=False
    )
    assert manager.probe_calls == 1
    assert manager.prewarm_calls == 1

    # keep-warm disabled: probe only, no pre-warm.
    runtime_off = SimpleNamespace(
        native_acquire_lock=asyncio.Lock(),
        native_root=tmp_path,
        native_acquire_error=None,
        native_keep_warm=False,
    )
    manager_off = _PrewarmManager(present=True)
    await acquire.async_prepare_runtime(
        SimpleNamespace(), runtime_off, manager_off, "profile-1", allow_acquire=False
    )
    assert manager_off.probe_calls == 1
    assert manager_off.prewarm_calls == 0
