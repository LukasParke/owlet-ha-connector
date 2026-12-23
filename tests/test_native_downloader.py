"""Vendored runtime verification/install/downloader tests (adapted from ha-owlet-cam v0.9.4 MIT)."""

from __future__ import annotations

import hashlib
import io
import json
import tarfile
from pathlib import Path

import pytest
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from pytest_homeassistant_custom_component.test_util.aiohttp import AiohttpClientMocker

from custom_components.owlet_connect.native.downloader import (
    RELEASE_BASE_URL,
    OwletRuntimeDownloadError,
    OwletRuntimeInstallError,
    async_ensure_release_runtime,
    install_runtime_archive,
)
from custom_components.owlet_connect.native.manager import (
    OwletRuntimeError,
    _prepare_directories,
    _verify_runtime,
)


def _runtime_tree(root: Path, *, architecture: str = "aarch64") -> None:
    files = (
        "bin/frame_probe",
        "bin/probe_libraries",
        "bin/snapshot_capture",
        "runtime/bin/linker64",
        "runtime/lib64/libc.so",
        "runtime/lib64/libdl.so",
        "runtime/lib64/libm.so",
    )
    hashes: dict[str, str] = {}
    for index, relative in enumerate(files):
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        content = f"fixture-runtime-{index}".encode()
        path.write_bytes(content)
        hashes[relative] = hashlib.sha256(content).hexdigest()
    (root / "runtime-manifest.json").write_text(
        json.dumps(
            {
                "schema_version": 1,
                "version": "0.4.0-test",
                "architecture": architecture,
                "files": hashes,
            }
        )
    )


def test_verifies_checksum_pinned_runtime_tree(tmp_path: Path) -> None:
    root = tmp_path / "current"
    _runtime_tree(root)

    manifest = _verify_runtime(root)

    assert manifest.version == "0.4.0-test"
    assert manifest.architecture == "aarch64"


def test_rejects_symlinked_runtime_storage(tmp_path: Path) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    root = tmp_path / "userfiles"
    root.mkdir()
    (root / "uploads").symlink_to(outside, target_is_directory=True)

    with pytest.raises(OwletRuntimeError) as caught:
        _prepare_directories(root)

    assert caught.value.code == "invalid_runtime_storage"


def test_rejects_runtime_checksum_mismatch(tmp_path: Path) -> None:
    root = tmp_path / "current"
    _runtime_tree(root)
    (root / "bin/frame_probe").write_bytes(b"changed")

    with pytest.raises(OwletRuntimeError) as caught:
        _verify_runtime(root)

    assert caught.value.code == "runtime_checksum_mismatch"

def test_runtime_installer_rejects_bad_checksum_and_traversal(tmp_path: Path) -> None:
    archive = tmp_path / "unsafe.tar.gz"
    with tarfile.open(archive, "w:gz") as output:
        content = b"unsafe"
        member = tarfile.TarInfo("../escape")
        member.size = len(content)
        output.addfile(member, io.BytesIO(content))
    checksum = hashlib.sha256(archive.read_bytes()).hexdigest()

    with pytest.raises(OwletRuntimeInstallError, match="checksum"):
        install_runtime_archive(
            archive,
            expected_sha256="0" * 64,
            runtime_parent=tmp_path / "bad-checksum",
        )
    with pytest.raises(OwletRuntimeInstallError, match="unsafe"):
        install_runtime_archive(
            archive,
            expected_sha256=checksum,
            runtime_parent=tmp_path / "traversal",
        )

    assert not (tmp_path / "escape").exists()


def _release_runtime_archive(
    tmp_path: Path, *, version: str = "0.7.0", architecture: str = "aarch64"
) -> tuple[Path, str]:
    archive_path = tmp_path / f"owlet-cam-helper-{architecture}.tar.gz"
    files = {
        name: f"open-source:{name}".encode()
        for name in (
            "LICENSES/AOSP-NOTICE.html.gz",
            "LICENSES/OWLET-CAM-MIT.txt",
            "bin/frame_probe",
            "bin/probe_libraries",
            "bin/snapshot_capture",
            "bin/stream_capture",
            "runtime/bin/linker64",
            "runtime/lib64/libc.so",
            "runtime/lib64/libdl.so",
            "runtime/lib64/libm.so",
        )
    }
    manifest = {
        "schema_version": 1,
        "version": version,
        "architecture": architecture,
        "files": {
            name: hashlib.sha256(content).hexdigest() for name, content in files.items()
        },
    }
    files["runtime-manifest.json"] = json.dumps(manifest).encode()
    with tarfile.open(archive_path, "w:gz") as archive:
        for name, content in files.items():
            member = tarfile.TarInfo(name)
            member.size = len(content)
            archive.addfile(member, io.BytesIO(content))
    return archive_path, hashlib.sha256(archive_path.read_bytes()).hexdigest()

@pytest.mark.parametrize("architecture", ["aarch64", "x86_64"])
async def test_downloads_checksum_pinned_release_runtime(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    tmp_path: Path,
    architecture: str,
) -> None:
    archive, checksum = _release_runtime_archive(tmp_path, architecture=architecture)
    release = RELEASE_BASE_URL
    aioclient_mock.get(
        f"{release}/checksums.txt",
        text=f"{checksum}  {archive.name}\n",
    )
    aioclient_mock.get(
        f"{release}/{archive.name}",
        content=archive.read_bytes(),
    )

    installed = await async_ensure_release_runtime(
        hass,
        async_get_clientsession(hass),
        version="0.7.0",
        architecture=architecture,
        runtime_parent=tmp_path / "installed",
    )

    assert installed.version == "0.7.0"
    assert installed.architecture == architecture
    assert installed.root.name == "current"
    assert not list((tmp_path / "installed").glob("*.partial"))


async def test_release_runtime_rejects_checksum_and_version_mismatch(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    tmp_path: Path,
) -> None:
    archive, _checksum = _release_runtime_archive(tmp_path, version="0.6.0")
    release = RELEASE_BASE_URL
    actual = hashlib.sha256(archive.read_bytes()).hexdigest()
    aioclient_mock.get(
        f"{release}/checksums.txt",
        text=f"{'0' * 64}  owlet-cam-helper-aarch64.tar.gz\n",
    )
    aioclient_mock.get(
        f"{release}/owlet-cam-helper-aarch64.tar.gz",
        content=archive.read_bytes(),
    )
    with pytest.raises(OwletRuntimeInstallError, match="checksum"):
        await async_ensure_release_runtime(
            hass,
            async_get_clientsession(hass),
            version="0.7.0",
            architecture="aarch64",
            runtime_parent=tmp_path / "bad-checksum",
        )

    aioclient_mock.clear_requests()
    aioclient_mock.get(
        f"{release}/checksums.txt",
        text=f"{actual}  owlet-cam-helper-aarch64.tar.gz\n",
    )
    aioclient_mock.get(
        f"{release}/owlet-cam-helper-aarch64.tar.gz",
        content=archive.read_bytes(),
    )
    with pytest.raises(OwletRuntimeInstallError, match="does not match"):
        await async_ensure_release_runtime(
            hass,
            async_get_clientsession(hass),
            version="0.7.0",
            architecture="aarch64",
            runtime_parent=tmp_path / "bad-version",
        )


async def test_release_runtime_reports_unavailable_without_url_leak(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    tmp_path: Path,
) -> None:
    release = RELEASE_BASE_URL
    aioclient_mock.get(f"{release}/checksums.txt", status=404)

    with pytest.raises(OwletRuntimeDownloadError) as caught:
        await async_ensure_release_runtime(
            hass,
            async_get_clientsession(hass),
            version="0.7.0",
            architecture="aarch64",
            runtime_parent=tmp_path / "unavailable",
        )

    assert "github" not in str(caught.value).casefold()
    assert "http" not in str(caught.value).casefold()

