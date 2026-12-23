"""Automatic, cached acquisition of the native live-streaming runtime inputs.

Because ThroughTek/TUTK libraries and the Owlet SDK key are proprietary, they
cannot be redistributed in this public repository. Instead the integration
performs all preparation itself once and caches the result privately on the
Home Assistant host (``<config>/owlet_connect/native``):

* On aarch64: downloads the pinned Owlet Dream 3.36.0 bundle from APKPure,
  verifies the five ThroughTek library SHA-256 hashes against the trusted
  record, extracts them + the SDK key and lets the runtime manager persist
  them (the downloaded archive is removed after a successful probe).
* On x86_64: additionally downloads the pinned Debian ``qemu-user`` package,
  verifies/extracts ``usr/bin/qemu-aarch64`` (SHA-256 pinned) into
  ``runtime/aarch64-emulated/bin/qemu-aarch64`` and runs the ARM64 helper and
  ARM64 libraries under QEMU user-mode emulation.
* The clean-room helper binaries are downloaded from this repository's
  ``helper-0.9.4`` release (checksum verified by the vendored runtime manager).

Later restarts and integration updates reuse the cached QEMU binary, helper
runtime, extracted libraries and persisted SDK key — no re-download happens.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import io
import logging
import os
import platform
import re
import shutil
import stat
import tarfile
import tempfile
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, unquote, urlsplit

import aiohttp
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .apk import (
    OWLET_ANDROID_PACKAGES,
    REQUIRED_LIBRARIES,
    ExtractedOwletApplication,
    OwletArchiveError,
    extract_owlet_application,
)
from .manager import OwletRuntimeError

_LOGGER = logging.getLogger(__name__)

APKPURE_API_URL = "https://api.pureapk.com/m/v3/cms/app_version"
APKPURE_HEADERS = {
    "x-cv": "3172501",
    "x-sv": "29",
    "x-gp": "1",
    "x-abis": "arm64-v8a,armeabi-v7a,armeabi,x86,x86_64",
    "Cache-Control": "no-cache, no-store",
}
TARGET_DREAM_PACKAGE = "com.owletcare.sleep"
TARGET_DREAM_VERSION = "3.36.0"
TARGET_ABI = "arm64-v8a"

# Library SHA-256 hashes from the APKPure Owlet Dream 3.36.0 bundle (the same
# trust record used by ohlsont/ha-owlet-cam v0.9.4). The SDK key is checked by
# the extractor and never logged or stored here.
TRUSTED_LIBRARY_SETS: frozenset[frozenset[tuple[str, str]]] = frozenset(
    {
        frozenset(
            {
                (
                    "libAVAPIs.so",
                    "9aebb5557966218798b1a43af2f623c48116f73f9bbee65214ca2af264bd022b",
                ),
                (
                    "libIOTCAPIs.so",
                    "3fbfc08b8fe67c1fb2495af0d0d5871d5e3b2a9207fe104284baaf8416d1bada",
                ),
                (
                    "libP2PTunnelAPIs.so",
                    "771a424d3ae77dd1c265fcf34a933bfaebb14e2ffe990f4c24ead8e9d1c6e40e",
                ),
                (
                    "libRDTAPIs.so",
                    "3d0da6449c9417b5f60f13119c6927be6c12ea6591ad7997324ec77e96d7c27f",
                ),
                (
                    "libTUTKGlobalAPIs.so",
                    "67e9eca19b730cec70178a38b1d5e265a4a00b28127d941696f133af879f4593",
                ),
            }
        )
    }
)

# Debian 13 amd64 qemu-user package (1:10.0.13+ds-0+deb13u1).
QEMU_DEB_URLS = (
    "https://deb.debian.org/debian/pool/main/q/qemu/qemu-user_10.0.13+ds-0+deb13u1_amd64.deb",
    "https://ftp.debian.org/debian/pool/main/q/qemu/qemu-user_10.0.13+ds-0+deb13u1_amd64.deb",
)
QEMU_DEB_SHA256 = "ca6ede739327a20ae5a3498230c8a3a9a072c586e131bc6bcc1201eb1725e336"
QEMU_DEB_MAX_SIZE = 150 * 1024 * 1024
# SHA-256 of usr/bin/qemu-aarch64 inside that package (matches the runtime's
# _QEMU_SHA256 verification).
QEMU_BINARY_SHA256 = "73cc2584f119f9e74c85c0a8549dbb6fd104ae3897a06a7500797f9e5b4d0943"
QEMU_MEMBER = "usr/bin/qemu-aarch64"
EMULATED_RUNTIME_DIR = "aarch64-emulated"

XAPK_MAX_SIZE = 400 * 1024 * 1024
DOWNLOAD_TIMEOUT = aiohttp.ClientTimeout(
    total=900, sock_connect=30, sock_read=120
)
CHUNK_SIZE = 1024 * 1024

_APKPURE_URL_RE = re.compile(
    r"https://download\.pureapk\.com/b/XAPK/[^\x00-\x20\"\\]+"
)


class NativeAcquireError(Exception):
    """Automatic runtime acquisition failed with a safe, non-secret code."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def normalized_machine() -> str:
    """Return the normalized host architecture (x86_64 / aarch64)."""
    machine = platform.machine().strip().lower()
    return {"arm64": "aarch64", "amd64": "x86_64"}.get(machine, machine)


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


# ---------------------------------------------------------------------------
# APKPure URL discovery
# ---------------------------------------------------------------------------
def _decode_fn_param(url: str) -> str | None:
    try:
        query = parse_qs(urlsplit(url).query)
        values = query.get("_fn")
        if not values:
            return None
        raw = unquote(values[0])
        padded = raw + "=" * (-len(raw) % 4)
        try:
            return base64.urlsafe_b64decode(padded.encode()).decode(
                "utf-8", "replace"
            )
        except Exception:  # noqa: BLE001
            return base64.b64decode(padded.encode()).decode("utf-8", "replace")
    except Exception:  # noqa: BLE001
        return None


def _select_apkpure_url(
    response_body: bytes, version: str = TARGET_DREAM_VERSION
) -> str:
    """Pick the XAPK download URL for the pinned Owlet Dream version."""
    text = response_body.decode("latin1")
    candidates: list[str] = []
    for match in _APKPURE_URL_RE.finditer(text):
        url = match.group(0)
        # Trim stray trailing non-URL characters from the protobuf payload.
        while url and ord(url[-1]) >= 127:
            url = url[:-1]
        filename = _decode_fn_param(url)
        if filename is None:
            continue
        if not filename.lower().endswith(".xapk"):
            continue
        if f"v{version}" in filename or f"_{version}" in filename:
            candidates.append(url)
    if not candidates:
        raise NativeAcquireError(
            "runtime_source_unavailable",
            f"No Owlet Dream {version} bundle is available from the runtime source",
        )
    return candidates[0]


async def async_fetch_apkpure_url(
    session: aiohttp.ClientSession, version: str = TARGET_DREAM_VERSION
) -> str:
    """Ask APKPure for the pinned Owlet Dream bundle download URL."""
    try:
        async with session.get(
            APKPURE_API_URL,
            params={"hl": "en-US", "package_name": TARGET_DREAM_PACKAGE},
            headers=APKPURE_HEADERS,
            timeout=aiohttp.ClientTimeout(total=30),
        ) as response:
            if response.status != 200:
                raise NativeAcquireError(
                    "runtime_source_unavailable",
                    f"Runtime source returned HTTP {response.status}",
                )
            body = await response.read()
    except NativeAcquireError:
        raise
    except (aiohttp.ClientError, asyncio.TimeoutError) as err:
        raise NativeAcquireError(
            "runtime_source_unavailable", "The runtime source could not be reached"
        ) from err
    return _select_apkpure_url(body, version)


# ---------------------------------------------------------------------------
# Downloading
# ---------------------------------------------------------------------------
async def _async_download_to_path(
    hass: HomeAssistant,
    session: aiohttp.ClientSession,
    url: str,
    destination: Path,
    *,
    max_size: int,
    timeout: aiohttp.ClientTimeout = DOWNLOAD_TIMEOUT,
) -> None:
    """Stream one URL to a private file, enforcing a size limit."""
    destination.parent.mkdir(parents=True, exist_ok=True)
    handle = await hass.async_add_executor_job(
        lambda: destination.open("wb")
    )
    try:
        async with session.get(url, timeout=timeout) as response:
            if response.status != 200:
                raise NativeAcquireError(
                    "runtime_download_failed",
                    f"Download returned HTTP {response.status}",
                )
            written = 0
            async for chunk in response.content.iter_chunked(CHUNK_SIZE):
                if not chunk:
                    continue
                written += len(chunk)
                if written > max_size:
                    raise NativeAcquireError(
                        "runtime_download_failed", "Download exceeds the size limit"
                    )
                await hass.async_add_executor_job(handle.write, chunk)
            if written == 0:
                raise NativeAcquireError(
                    "runtime_download_failed", "Download was empty"
                )
    except NativeAcquireError:
        raise
    except (aiohttp.ClientError, asyncio.TimeoutError, OSError) as err:
        raise NativeAcquireError(
            "runtime_download_failed", "Runtime download failed"
        ) from err
    finally:
        await hass.async_add_executor_job(handle.close)
        try:
            if destination.exists() and destination.stat().st_size == 0:
                destination.unlink()
        except OSError:
            pass


# ---------------------------------------------------------------------------
# QEMU fallback for x86_64 hosts (ARM64 helper + ARM64 libraries)
# ---------------------------------------------------------------------------
def _ar_members(raw: bytes) -> list[tuple[str, bytes]]:
    """Parse a Debian .deb (Unix ar) archive into (name, bytes) members."""
    if not raw.startswith(b"!<arch>\n"):
        raise NativeAcquireError("invalid_qemu_runtime", "Invalid .deb archive")
    members: list[tuple[str, bytes]] = []
    offset = 8
    while offset + 60 <= len(raw):
        header = raw[offset : offset + 60]
        name = header[:16].decode("ascii", "replace").strip().rstrip("/")
        raw_size = header[48:58].decode("ascii", "replace").strip()
        try:
            size = int(raw_size)
        except ValueError as err:
            raise NativeAcquireError(
                "invalid_qemu_runtime", "Invalid .deb member size"
            ) from err
        body = raw[offset + 60 : offset + 60 + size]
        if len(body) != size:
            raise NativeAcquireError(
                "invalid_qemu_runtime", "Truncated .deb archive"
            )
        members.append((name, body))
        offset += 60 + size + (size % 2)
    return members


def _extract_qemu_binary_from_deb(
    deb_path: Path, *, expected_sha256: str = QEMU_BINARY_SHA256
) -> bytes:
    """Extract and verify usr/bin/qemu-aarch64 from the Debian qemu-user .deb."""
    try:
        raw = deb_path.read_bytes()
    except OSError as err:
        raise NativeAcquireError(
            "invalid_qemu_runtime", "Could not read the qemu-user package"
        ) from err
    data_member = None
    for name, body in _ar_members(raw):
        if name.startswith("data.tar"):
            data_member = body
            break
    if data_member is None:
        raise NativeAcquireError(
            "invalid_qemu_runtime", "The qemu-user package has no data archive"
        )
    try:
        with tarfile.open(fileobj=io.BytesIO(data_member), mode="r:*") as archive:
            for info in archive.getmembers():
                normalized = info.name.lstrip("./")
                if normalized != QEMU_MEMBER or not info.isfile():
                    continue
                extracted = archive.extractfile(info)
                if extracted is None:
                    break
                binary = extracted.read()
                digest = hashlib.sha256(binary).hexdigest()
                if digest != expected_sha256:
                    raise NativeAcquireError(
                        "invalid_qemu_runtime",
                        "The QEMU executable failed its checksum gate",
                    )
                return binary
    except NativeAcquireError:
        raise
    except (tarfile.TarError, OSError, EOFError) as err:
        raise NativeAcquireError(
            "invalid_qemu_runtime", "Could not read the qemu-user package"
        ) from err
    raise NativeAcquireError(
        "invalid_qemu_runtime", "The qemu-aarch64 executable was not found"
    )


def _write_qemu_binary(target: Path, binary: bytes) -> None:
    target.parent.mkdir(parents=True, mode=0o700, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(
        prefix=".qemu-aarch64.", suffix=".partial", dir=target.parent
    )
    try:
        os.fchmod(descriptor, 0o700)
        with os.fdopen(descriptor, "wb", closefd=False) as handle:
            handle.write(binary)
            handle.flush()
            os.fsync(handle.fileno())
        os.close(descriptor)
        descriptor = -1
        os.chmod(temporary, 0o700)
        os.replace(temporary, target)
    finally:
        if descriptor >= 0:
            os.close(descriptor)
        Path(temporary).unlink(missing_ok=True)


def qemu_cache_path(root: Path) -> Path:
    return root / "runtime" / EMULATED_RUNTIME_DIR / "bin" / "qemu-aarch64"


def _qemu_is_cached(path: Path) -> bool:
    try:
        if path.is_symlink() or not path.is_file():
            return False
        if not os.access(path, os.X_OK):
            return False
        return _sha256_file(path) == QEMU_BINARY_SHA256
    except OSError:
        return False


async def async_ensure_qemu(
    hass: HomeAssistant, session: aiohttp.ClientSession, root: Path
) -> Path:
    """Return the cached qemu-aarch64 path, downloading the Debian package once."""
    target = qemu_cache_path(root)
    if await hass.async_add_executor_job(_qemu_is_cached, target):
        return target

    temporary_dir = root / "tmp"
    await hass.async_add_executor_job(
        lambda: temporary_dir.mkdir(parents=True, mode=0o700, exist_ok=True)
    )
    last_error: NativeAcquireError | None = None
    for url in QEMU_DEB_URLS:
        deb_path = temporary_dir / f"qemu-user-{os.getpid()}.deb"
        try:
            await _async_download_to_path(
                hass,
                session,
                url,
                deb_path,
                max_size=QEMU_DEB_MAX_SIZE,
                timeout=aiohttp.ClientTimeout(
                    total=300, sock_connect=30, sock_read=120
                ),
            )
            # Verify the package checksum as well as the extracted executable.
            deb_sha = await hass.async_add_executor_job(_sha256_file, deb_path)
            if deb_sha != QEMU_DEB_SHA256:
                raise NativeAcquireError(
                    "invalid_qemu_runtime",
                    "The qemu-user package failed its checksum gate",
                )
            binary = await hass.async_add_executor_job(
                _extract_qemu_binary_from_deb, deb_path
            )
            await hass.async_add_executor_job(_write_qemu_binary, target, binary)
            return target
        except NativeAcquireError as err:
            last_error = err
            _LOGGER.debug("QEMU provisioning attempt failed: %s", err)
        finally:
            await hass.async_add_executor_job(deb_path.unlink, True)
    raise last_error or NativeAcquireError(
        "qemu_download_failed", "The qemu-aarch64 runtime could not be provisioned"
    )


# ---------------------------------------------------------------------------
# Owlet Dream bundle validation + staging
# ---------------------------------------------------------------------------
def verify_trusted_libraries(application: ExtractedOwletApplication) -> None:
    """Fail closed unless the extracted native libraries match the trust record."""
    library_set = frozenset(
        (name, library.sha256) for name, library in application.libraries.items()
    )
    if library_set not in TRUSTED_LIBRARY_SETS:
        raise NativeAcquireError(
            "library_incompatible",
            "The downloaded Owlet bundle contains unrecognised native libraries",
        )


def _validate_xapk_into_uploads(
    xapk_path: Path, uploads_dir: Path, work_dir: Path
) -> Path:
    """Validate a downloaded Dream bundle and stage it for the runtime manager."""
    try:
        application = extract_owlet_application(
            xapk_path, work_dir, target_abi=TARGET_ABI
        )
    except OwletArchiveError as err:
        raise NativeAcquireError(
            "invalid_application", "The downloaded Owlet bundle is invalid"
        ) from err
    if application.package_name not in OWLET_ANDROID_PACKAGES:
        raise NativeAcquireError(
            "invalid_application", "The downloaded bundle is not the Owlet Dream app"
        )
    if application.sdk_key is None:
        raise NativeAcquireError(
            "missing_sdk_key", "The downloaded Owlet bundle has no SDK key"
        )
    if set(application.libraries) != set(REQUIRED_LIBRARIES):
        raise NativeAcquireError(
            "library_incompatible", "The downloaded Owlet bundle is incomplete"
        )
    verify_trusted_libraries(application)

    uploads_dir.mkdir(parents=True, mode=0o700, exist_ok=True)
    staged = uploads_dir / f"application-{application.source_sha256[:16]}.xapk"
    descriptor, temporary = tempfile.mkstemp(
        prefix=".upload.", suffix=".partial", dir=uploads_dir
    )
    try:
        os.fchmod(descriptor, 0o600)
        with xapk_path.open("rb") as source, os.fdopen(
            descriptor, "wb", closefd=False
        ) as target:
            shutil.copyfileobj(source, target, length=1024 * 1024)
            target.flush()
            os.fsync(target.fileno())
        os.close(descriptor)
        descriptor = -1
        os.chmod(temporary, 0o600)
        os.replace(temporary, staged)
    finally:
        if descriptor >= 0:
            os.close(descriptor)
        Path(temporary).unlink(missing_ok=True)
    return staged


# ---------------------------------------------------------------------------
# Orchestration
# ---------------------------------------------------------------------------
def _prepare_dirs(root: Path) -> None:
    root.mkdir(parents=True, mode=0o700, exist_ok=True)
    for name in ("uploads", "extracted", "runtime", "logs", "state", "tmp"):
        path = root / name
        path.mkdir(mode=0o700, exist_ok=True)


async def async_acquire_runtime_package(
    hass: HomeAssistant, root: Path
) -> Path:
    """Download, validate and stage the pinned Owlet Dream bundle."""
    await hass.async_add_executor_job(_prepare_dirs, root)
    session = async_get_clientsession(hass)
    temp_dir = root / "tmp"
    url = await async_fetch_apkpure_url(session)
    xapk_path = temp_dir / f"owlet-dream-{os.getpid()}.xapk"
    work_dir = temp_dir / f"verify-{os.getpid()}"
    try:
        await _async_download_to_path(
            hass, session, url, xapk_path, max_size=XAPK_MAX_SIZE
        )
        return await hass.async_add_executor_job(
            _validate_xapk_into_uploads,
            xapk_path,
            root / "uploads",
            work_dir,
        )
    finally:
        await hass.async_add_executor_job(xapk_path.unlink, True)
        await hass.async_add_executor_job(shutil.rmtree, work_dir, True)


async def async_prepare_runtime(
    hass: HomeAssistant,
    runtime: Any,
    manager: Any,
    profile_id: str,
    *,
    allow_acquire: bool = True,
) -> None:
    """Ensure runtime inputs exist (auto-acquiring once), then probe the helper."""
    async with runtime.native_acquire_lock:
        try:
            if not manager.snapshot.proprietary_files_present and not allow_acquire:
                return
            root = runtime.native_root
            if root is None:
                raise NativeAcquireError(
                    "invalid_runtime_storage",
                    "Native runtime storage directory is unavailable",
                )
            session = async_get_clientsession(hass)
            if normalized_machine() == "x86_64":
                # QEMU must exist before the manager chooses its runtime target.
                await async_ensure_qemu(hass, session, root)
            if not manager.snapshot.proprietary_files_present:
                manager.snapshot.status = "preparing"
                manager.notify_listeners()
                await async_acquire_runtime_package(hass, root)
                await manager.async_refresh_proprietary_state()
            await manager.async_prepare_and_probe_libraries()
            runtime.native_acquire_error = None
            if (
                getattr(runtime, "native_keep_warm", False)
                and manager.stream_available
            ):
                # Connect the camera now and cache the current GOP in the
                # loopback server, so the first viewer gets video immediately.
                try:
                    await manager.async_prewarm_stream()
                except Exception as err:  # noqa: BLE001 - prewarm is best effort
                    _LOGGER.debug("Native stream prewarm failed: %s", err)
        except NativeAcquireError as err:
            runtime.native_acquire_error = f"{err.code}: {err}"
            try:
                manager.record_acquisition_error(err.code)
            except Exception:  # noqa: BLE001
                pass
            raise OwletRuntimeError(err.code, str(err)) from err
