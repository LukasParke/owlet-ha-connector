# Vendored native runtime

This directory is adapted from **ohlsont/ha-owlet-cam v0.9.4** (MIT; see
`LICENSE.owlet-cam` and the repository `THIRD_PARTY_NOTICES.md`). The helper
binaries are downloaded from this repository's `helper-0.9.4` release and the
proprietary ThroughTek libraries are acquired locally at runtime; none of that
material lives in the source tree.

## Local adaptations

- `manager.py`: decoupled from upstream's config entry/entities; added
  audio-only loopback URL/consumer support, pre-warm helper, acquisition error
  reporting and diagnostics fields; removed unreferenced upstream probe/upload
  methods (frame probe, FFprobe stream probe, authentication probe, restart,
  validation-marker restore, in-memory upload/delete methods).
- `stream.py`: audio-only `/owlet-cam.aac` endpoint, self-describing ADTS/LOAS
  audio detection independent of codec label, and raw AAC ADTS wrapping.
- `acquire.py`, `apk.py`, `elf.py`, `cloud.py`, `exceptions.py`, `protocol.py`,
  `process.py`, `downloader.py`, `upload.py`, `const.py`: integration-specific
  credential acquisition, pinned hash gates and QEMU provisioning.
- `media_probe.py` (upstream FFprobe probe) was removed because no integration
  entity used it.

When syncing with a newer upstream release, diff against the matching tag and
port local adaptations intentionally; run the full test suite (including
`tests/test_audio_stream.py` and `tests/test_native.py`) afterwards.
