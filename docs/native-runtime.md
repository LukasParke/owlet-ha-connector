# Native live streaming, audio & runtime acquisition

This page covers embedded live video/audio, automatic runtime preparation/caching, keep-warm tuning and the bridge/live URL options.

## Native live video streaming (embedded, fully automatic + cached)

Live video from an Owlet camera uses ThroughTek/Kalay (TUTK) P2P, which needs
proprietary native libraries. **This integration includes the full native
runtime logic** (adapted from the MIT-licensed `ohlsont/ha-owlet-cam` v0.9.4
project, see [`THIRD_PARTY_NOTICES.md`](../THIRD_PARTY_NOTICES.md)) and performs
**all preparation itself — no desktop tools, uploads, or manual steps are
needed**:

1. On first setup, the integration fetches the pinned **Owlet Dream 3.36.0**
   bundle from APKPure (third-party mirror, ~228 MB), extracts the five
   ThroughTek libraries + SDK key, and checks every library against a trusted
   SHA-256 record (fail closed if the bundle changed).
2. The validated libraries and SDK key are cached **privately** under
   `<config>/owlet_connect/native/extracted/`; the downloaded bundle is deleted
   after a successful probe. No proprietary Owlet/ThroughTek files are ever
   published in this repository or its releases.
3. On **x86_64** hosts the integration additionally downloads the pinned
   Debian 13 `qemu-user` package (~71 MB), extracts `usr/bin/qemu-aarch64`
   and verifies its SHA-256 against the pinned value, then caches it at
   `<config>/owlet_connect/native/runtime/aarch64-emulated/bin/qemu-aarch64`.
   The clean-room ARM64 helper and ARM64 libraries run under QEMU user-mode
   emulation. On **aarch64** hosts the native ARM64 helper runs directly.
4. The clean-room helper binaries (MIT) are downloaded from this repository's
   [`helper-0.9.4` release](https://github.com/LukasParke/owlet-ha-connector/releases/tag/helper-0.9.4)
   (checksum + manifest verified) and cached under
   `<config>/owlet_connect/native/runtime/`.
5. The runtime is probed automatically; watch
   `sensor.owlet_<name>_native_video_status` become `ready`. The camera entity
   then streams live video and native live room sensors start updating while
   streaming. The first preparation takes a couple of minutes (mostly
   downloads); every later restart or integration update is served from the
   on-disk cache in well under a second.

No manual preparation is required. If the automatic download fails (e.g. no
internet or APKPure/Debian mirror unavailable), diagnostics show the safe error
code (`runtime_source_unavailable`, `runtime_download_failed`,
`invalid_qemu_runtime`, `qemu_download_failed`, `library_incompatible`, …)
under `native.acquire_error` / `native.managers[].last_error_code`. Enable and
press the diagnostic button **Prepare native runtime** to retry at any time.
You can also turn off **Automatically prepare native runtime** and use the
**Manual runtime package upload** option with a `.owletcam` package built by
`owlet-cam-prepare.pyz` from the `helper-0.9.4` release (for example from a
Dream app archive containing x86_64 libraries).

**Speeding up live view (defaults in v0.4.2):**

* **Keep-warm + pre-warm (on by default).** After the runtime probes `ready`,
  the integration starts the native producer immediately, connects the camera
  and lets the loopback server cache the current H.264 GOP (SPS/PPS/IDR). When
  you open the camera entity, Home Assistant's stream worker receives the
  cached keyframe straight away instead of waiting for the TUTK P2P handshake
  (~10 s) and the next keyframe. Loading drops to the HLS player startup time.
* **Idle timeout 120 s when keep-warm is off.** If you disable keep-warm to
  coexist with the Owlet phone app, the session still stays connected for two
  minutes after the last viewer leaves, so reopening is instant.
* **Cached camera credentials.** The camera KMS credentials are cached in
  memory for 10 minutes, removing an HTTPS round trip from stream start and
  snapshot requests.
* **Fast stills while streaming.** When the native stream is active/warm,
  still-image requests decode the loopback server's newest cached SPS/PPS/IDR
  keyframe directly in-process (with a per-camera lock and 2 s cache),
  avoiding both a separate camera snapshot session and an HTTP/MPEG-TS demux
  round trip. The loopback URL remains as a fallback. The loopback server also
  coalesces queued MPEG-TS payloads into single writes and scans NAL types
  with C-level `bytes.find`, keeping event-loop CPU low during playback.
* **Optional lower-latency HLS settings** in `configuration.yaml` (global to
  Home Assistant's stream component; defaults are `ll_hls: true`,
  `part_duration: 1`, `segment_duration: 6`):

  ```yaml
  stream:
    ll_hls: true
    part_duration: 0.5
    segment_duration: 4
  ```

  A shorter part duration lets the frontend start and advance playback sooner.

**Audio (on by default in v0.6.0):**

* The native camera session already receives incoming AAC-LC audio (8 kHz
  mono) from the camera. The helper drains it over a separate pipe, and the
  integration adds it to the same loopback MPEG-TS stream as the H.264 video,
  so Home Assistant's live camera view plays sound as well as video (unmute
  the player in the Home Assistant frontend). Camera models that send
  self-describing ADTS/LOAS frames are passed through regardless of the codec
  ID they advertise; bare AAC access units get the ADTS header the Owlet apps
  use.
* **Smooth timestamps for jittery delivery.** Frames reach Home Assistant
  through the camera's P2P/relay connection and (on x86_64) an emulated helper,
  so raw arrival times can be bursty. Before MPEG-TS packetization the muxer
  reclocks video PTS from an adaptive 15 fps phase-locked loop, follows the ADTS
  sample clock for audio (splitting concatenated ADTS frames into separate PES
  packets), and emits PCR at least every 50 ms. This keeps HLS/WebRTC playback
  smooth without accumulating A/V drift.
* `audio_status` is exposed on the camera entity (`streaming` when frames are
  arriving) and in `sensor.owlet_<name>_native_video_status` / diagnostics;
  audio failures are isolated and never stop the video track. Diagnostics also
  report rolling `stream_fps`, `stream_max_frame_gap_ms`, `audio_fps`,
  `audio_max_frame_gap_ms` and `stream_overflow_disconnects` under
  `native.managers[]`. Long producer outages are capped to a 2 s media
  timeline gap (shared by video and audio) so existing Home Assistant stream
  workers stay connected, and helper reconnects start with a 2 s backoff.
* **Audio-only stream.** With native audio enabled, the loopback server also
  serves `/owlet-cam.aac` (raw ADTS/LOAS AAC, no video). Home Assistant
  proxies it at the authenticated path
  `/api/owlet_connect/audio/<entry_id>/<profile_id>` (a 24-hour signed URL is
  exposed as the camera attribute `audio_stream_url` for external players
  such as VLC, ffplay or go2rtc on the local network). It is also registered
  as a **media source**: open **Media → Owlet Connect → `<child>` camera
  audio** in Home Assistant
  and play it on any media player that supports AAC/HTTP — no video is
  streamed or decoded. (Media source URI: `media-source://owlet_connect/<entry_id>/<profile_id>`.)

Notes:

* The native camera allows one session; with **keep-warm on** the Owlet phone
  app may not be able to start live view while Home Assistant holds the
  session. Turn **Keep native camera session warm** off if you mostly watch in
  the Owlet app; HA then reconnects automatically when live view is opened and
  keeps the session for `native_idle_timeout` seconds (default 120).
* Native live room sensors (`Room temperature/humidity/noise/brightness (live)`,
  `Camera Wi-Fi signal (live)`) update only while the native stream session is
  active (the helper reports temperature, humidity, noise, brightness and
  Wi-Fi RSSI from the video frame info and camera telemetry); values are
  retained afterwards.
* Audio uses the camera's own AAC-LC stream, untranscoded; the HA frontend
  needs to be unmuted for sound. Disable `native_audio` in the options for a
  lighter video-only session (the audio-only endpoint and media source item
  then disappear as well).
* The cached runtime lives in `<config>/owlet_connect/native/` (QEMU ~17 MB,
  helper ~3 MB, extracted libraries ~8 MB, SDK key mode 0600). It is preserved
  across HACS updates and restarts. No re-download occurs once ready.
* Automatic preparation contacts APKPure and (on x86_64) the Debian mirror
  once; disable `auto_prepare_native` if you do not want those requests.

For alerts see [entities.md](entities.md); for troubleshooting see [troubleshooting.md](troubleshooting.md).
