# Third-party notices

Owlet Connect is not affiliated with, endorsed by, or supported by Owlet Baby
Care or ThroughTek. It includes or uses the following third-party work:

## ha-owlet-cam (MIT)

The native live-streaming runtime in `custom_components/owlet_connect/native/`
is adapted from **ha-owlet-cam v0.9.4** by Tomas Ohlson and contributors
(https://github.com/ohlsont/ha-owlet-cam), used under the MIT License.
Adapted files (see `custom_components/owlet_connect/native/README.md` for local adaptations):

- `native/apk.py`
- `native/downloader.py`
- `native/elf.py`
- `native/exceptions.py`
- `native/manager.py`
- `native/process.py`
- `native/protocol.py`
- `native/stream.py`
- `native/upload.py`

The full upstream license text is included at
`custom_components/owlet_connect/native/LICENSE.owlet-cam`.

Release tag `helper-0.9.4` on this repository mirrors the upstream
ha-owlet-cam v0.9.4 release assets used by that runtime:

- `owlet-cam-helper-x86_64.tar.gz`
- `owlet-cam-helper-aarch64.tar.gz`
- `owlet-cam-prepare.pyz`
- `checksums.txt`

The helper archives contain clean-room helper binaries built by the
ha-owlet-cam project together with a minimal AOSP Bionic runtime; their own
`LICENSES/` directory (MIT license for the helper and the AOSP notice for the
Bionic files) is preserved inside each archive. These files are not stored in
the integration source tree; they are downloaded at runtime from the
`helper-0.9.4` release and verified against pinned SHA-256 checksums.

## User-supplied / automatically acquired proprietary material

The integration does **not** distribute Owlet applications, ThroughTek/TUTK
libraries, SDK license keys, or camera credentials in this repository or in its
release assets. To make native live video work without manual preparation, the
integration itself downloads the pinned **Owlet Dream 3.36.0** application
bundle from APKPure (a third-party mirror not affiliated with this project),
verifies the five native libraries against a trusted SHA-256 library set, and
extracts them plus the embedded SDK key into private local storage under
`<config>/owlet_connect/native/`. The downloaded bundle is deleted after a
successful probe; the extracted libraries and SDK key stay on the user's Home
Assistant host and are never uploaded anywhere by this integration.

Automatic acquisition only happens when the `auto_prepare_native` option is
enabled (default on). Users can disable it or supply a package prepared from an
Owlet Android application they legitimately obtained (via the
`owlet-cam-prepare.pyz` utility from the `helper-0.9.4` release).

## QEMU user-mode emulator (GPLv2, via Debian)

On x86_64 hosts the integration downloads the Debian 13 `qemu-user` package
(`qemu-user_10.0.13+ds-0+deb13u1_amd64.deb`) directly from the Debian mirror
(deb.debian.org / ftp.debian.org), verifies its SHA-256 and the SHA-256 of the
extracted `usr/bin/qemu-aarch64` binary, and caches that binary under
`<config>/owlet_connect/native/runtime/aarch64-emulated/bin/qemu-aarch64`.
QEMU is Copyright (c) 2003-2025 Fabrice Bellard and the QEMU Project developers
and is licensed under GPLv2; the binary is not redistributed by this project.
Source is available from Debian at
https://deb.debian.org/debian/pool/main/q/qemu/ (package `qemu`,
version `1:10.0.13+ds-0+deb13u1`).

## APKPure

Automatic runtime preparation requests the Owlet Dream version list and
downloads the pinned 3.36.0 XAPK from APKPure (`api.pureapk.com`,
`download.pureapk.com`). APKPure is a third-party service; its normal network
metadata (including the requesting IP address and package name) is visible to
it. This project is not affiliated with APKPure. If you do not want these
requests, turn off **Automatically prepare native runtime** and upload/install
the runtime package yourself.

## Home Assistant

Home Assistant and its bundled components (camera, stream, recorder, ffmpeg
integration, etc.) are licensed under the Apache License 2.0.
