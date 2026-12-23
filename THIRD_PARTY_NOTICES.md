# Third-party notices

Owlet Connect is not affiliated with, endorsed by, or supported by Owlet Baby
Care or ThroughTek. It includes or uses the following third-party work:

## ha-owlet-cam (MIT)

The native live-streaming runtime in `custom_components/owlet_connect/native/`
is adapted from **ha-owlet-cam v0.9.4** by Tomas Ohlson and contributors
(https://github.com/ohlsont/ha-owlet-cam), used under the MIT License.
Adapted files:

- `native/apk.py`
- `native/downloader.py`
- `native/elf.py`
- `native/exceptions.py`
- `native/manager.py`
- `native/media_probe.py`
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

## User-supplied proprietary material

The integration does **not** distribute Owlet applications, ThroughTek/TUTK
libraries, SDK license keys, or camera credentials. Users may prepare a private
`.owletcam` package from an Owlet Android application they legitimately
obtained; that package stays on their Home Assistant host and is never uploaded
anywhere by this integration.

## Home Assistant

Home Assistant and its bundled components (camera, stream, recorder, ffmpeg
integration, etc.) are licensed under the Apache License 2.0.
