# Changelog

## [0.11.0]
- **Performance, buffering & faster loading review:**
  - **Startup and refresh concurrency:** initial Ayla and bridge refreshes now overlap the cloud's first refresh; the alert refresh and native runtime prepare/prewarm overlap remaining startup work and platform setup; the native keep-warm session starts as soon as the camera profiles are known. The duplicate account fetch at setup was removed (the cloud's parallel resource fetch already retrieves it).
  - **Parallel cloud/bridge requests:** static cloud resources (account, profiles, services, devices) are fetched concurrently; per-profile insights, sleep window and sleep sessions run concurrently, and clip lists are prefetched in the same round trip when the camera service is known; bridge `/api/cameras` and `/api/vitals` are polled concurrently.
  - **Leaner loopback fan-out:** queued MPEG-TS payloads are coalesced into one socket write/drain per burst and the subscriber queue-get task is reused instead of recreated per frame. H.264 NAL scanning now uses C-level `bytes.find` instead of a per-byte Python loop (benchmark: 150 60 KB frames ~4 ms instead of ~1.57 s), removing significant event-loop CPU and scheduling jitter during live playback.
  - **Faster still images while streaming:** the camera decodes the loopback server's newest cached SPS/PPS/IDR Annex-B keyframe directly in-process (with a lock and short cache) instead of opening an HTTP/MPEG-TS demux connection; the URL path remains as fallback.
- Tests: 266 tests.

## [0.10.3]
- **Live view stays connected across producer stalls/reconnects.** Long helper/relay outages no longer make Home Assistant's stream worker reject the stream for a >30 s timestamp discontinuity and fall back to the camera's still frame:
  - The muxer now maintains a shared media timeline offset: any gap between producer events longer than 2 s is capped to 2 s for both video and audio, preserving A/V sync and keeping every DTS step far below HA's 30 s limit. Short hiccups resync after 1 s instead of 2 s.
  - Helper reconnect backoff now starts at 2 s (`2, 4, 8, …` capped at 300 s) instead of 30 s, so live video recovers much sooner after a session interruption.
  - The loopback subscriber queue increased from 64 to 256 payloads (~11 s buffer) to absorb transient local stalls instead of disconnecting the HA stream worker; diagnostics now report `stream_overflow_disconnects` so slow-consumer drops are visible.
- Tests: 263 tests (added long-outage timestamp-continuity test).

## [0.10.2]
- **Smoother native live video and audio.** The loopback MPEG-TS muxer no longer stamps raw arrival times, which turned helper/relay/QEMU delivery jitter into bursts of frames with 2 ms timestamps and ~200 ms gaps:
  - Video PTS now runs from an adaptive ~15 fps phase-locked loop (capped per-frame correction plus slow interval tracking, resyncing only after a >2 s stall). Bursty or jittery frame delivery is emitted with steady frame spacing, and other camera frame rates adapt automatically.
  - Audio PTS now follows the ADTS sample clock (1024 samples at the sample rate in the ADTS header) and splits concatenated ADTS frames into separate timestamped PES packets; a gentle phase correction keeps audio locked to real time without unbounded drift.
  - PCR is now emitted at least every 50 ms (in addition to random-access frames) for players that rely on the transport clock.
  - Native diagnostics now include rolling `stream_fps`, `stream_max_frame_gap_ms`, `audio_fps` and `audio_max_frame_gap_ms` under `native.managers[]` to distinguish source packet loss from playback issues.
- Tests: 262 tests (new muxer reclocking, ADTS splitting/duration, PCR cadence and malformed ADTS tests).

## [0.10.1]
- **Comfort and safety are now independent evaluations.** The Comfort level sensor state describes comfort only, while safety is reported separately through `safe`, `safety_status`, `safety_issues`, `safety_issue_labels` and `safety_summary`.
  - Comfort uses all camera environment metrics: state is `Ideal` when temperature/humidity and every other measured metric are within ideal sleep guidance, otherwise it names what is off (for example `Cooler than ideal, Brighter than ideal`, `Too bright, Too noisy`, `Too hot, Too dry, Too bright, Too noisy`). `rating` is `ideal`, `good` or `uncomfortable` (no `safe` value); `issues` lists comfort-limit excursions including brightness/noise, `advisories` lists milder out-of-ideal deviations.
  - Safety uses temperature and humidity only against the safe limits: `safe` is `true`/`false`/`null` and `safety_status` is `safe`/`unsafe`/`unknown`. Brightness and noise never affect safety, so a bright or noisy room (lights on, baby crying) can be `uncomfortable` for comfort while still `safe`; temperature/humidity outside the safe limits make safety `unsafe`.
  - Options descriptions and docs updated to match the decoupled model; the brightness option is now labelled **Comfort brightness maximum**.

## [0.10.0]
- **Comfort level rating** (`sensor.owlet_<name>_comfort_level`): combines live room temperature, humidity, brightness (illuminance) and noise (with cloud daily averages filling any missing live values) into an explicit rating:
  - `Ideal` (68–72 °F / 20–22 °C, 40–60 % RH, ≤10 lx, ≤45 dB), `Safe` with advisories when outside ideal sleep guidance but inside the safe limits, or `Too hot` / `Too cold` / `Too humid` / `Too dry` / `Too bright` / `Too noisy` (combined with `, `) when outside safe limits.
  - Attributes include `rating` (`ideal`/`safe`/`uncomfortable`), `safe` (`true`/`false`), `issues`, `issue_labels`, `advisories`, `summary`, per-metric statuses, live/cloud readings, and ideal/safe ranges in Home Assistant's temperature unit.
  - Sane defaults (safe 61–79 °F / 16–26 °C, 25–70 % RH, ≤50 lx, ≤50 dB; ideal 68–72 °F / 20–22 °C, 40–60 % RH) with optional overrides on the **Alerts & live detections** options page.
- **All camera environment data included**: live brightness now feeds a `Too bright` rating and an `illuminance_high` room-comfort alert (3 consecutive samples, 50 lx default); camera entity gains a `live_environment` attribute; cloud `Room environment insight` is enabled by default.
- **Options follow Home Assistant's temperature unit**: safe/ideal temperature thresholds are shown and entered in °F on US-unit systems and °C on metric systems (stored canonically in °C). Defaults display as 61/79 °F safe and 68/72 °F ideal.
- **Alerts fixes**:
  - Live cry heuristic made more useful after real overnight data: default sound threshold lowered from 55 dB to 50 dB, adaptive rise from +15 dB to +12 dB, and cry window widened from 45 s to 60 s (3 loud samples). Diagnostics now expose `peak_level_db`, `loud_samples` and `last_loud_at` per profile.
  - Cloud events feed: an accepted-but-empty time-only filter no longer pins the coordinator forever; modes are probed until one actually returns events, then that mode is reused. Failed filter shapes are not re-sent on every poll.
- Tests: 256 tests (comfort rating unit + integration tests, filter-probe regression, Fahrenheit options flow).

## [0.9.0]
- **Deterministic local detections** from live camera telemetry (bypassing Owlet's cloud detection when needed):
  - `live_detection.py` adds a noise-floor-adaptive sound detector (default 55 dB threshold, 20 s episode gap) and a sustained-loud-noise `Cry detected` heuristic (3 loud samples within 45 s, 60 s re-arm gap), plus live temperature/humidity room-comfort detectors (3 consecutive samples outside configured ranges, hysteresis).
  - Detections feed the existing `Sound detected`, `Cry detected` and `Room comfort alert` binary sensors immediately via native manager listeners, with `source: camera_live_stream`, detector metrics (`level_db`, `baseline_db`, `threshold_db`, `peaks`, temperature/humidity limits) and a `recent_detections` attribute (last 10 detections per sensor).
  - New **Alerts & live detection** options page: enable/disable live detections, sound threshold (dB), comfort temperature/humidity min/max. Enabled by default.
- **Cloud events feed fixes** (for motion and extra cloud events): filter fallback order changed to `full → time → core → none` so accounts rejecting specific camera event-type filters no longer fall back to a sound/motion-only filter that excludes crying; broader event-type classification (substring/notes fallback for camera events); longer overlap/accept windows; richer diagnostics (`events_sample`, `events_new`, `clips_events_*`, `report_events_*`, live detector state).
- Tests: 245 tests (new detector unit tests, live-telemetry integration tests and event-classification fallback tests); docs updated.

## [0.8.4]
- Pinned `pycares==4.5.0` in the legacy CI job: newer pycares releases spawn a daemon DNS thread that the older pytest-homeassistant plugin treats as a leaked thread during teardown.

## [0.8.3]
- Moved the legacy HA 2025.1 compatibility pins inline into the CI workflow and deleted `requirements-dev-legacy.txt`, keeping the repository's dependency manifests clean (resolves the dev-only Dependabot alert noise).

## [0.8.2]
- Alert tests unload their config entries explicitly so transient detection-hold timers are cancelled cleanly (fixes the HA 2025.1 CI teardown check).

## [0.8.1]
- Slimmed `requirements-dev-legacy.txt` to top-level pins only (Home Assistant and the test plugin pin their own transitive dependencies), avoiding a large lockfile of old dev-only packages.

## [0.8.0]
- Options flow is now menu-driven: **General, polling & backfill**, **Native live video, audio & sensors**, **Bridge, stream URL & bridge polling**, then **Save & finish**. Changes are held until Save & finish; URL/upload validation errors stay on the relevant page.
- Split the 2,300-line integration test module into focused files (`test_lifecycle.py`, `test_camera_clips.py`, `test_cloud_requests.py`, `test_backfill.py`, `test_bridge_native.py`, `test_options_cleanup.py`) with shared helpers in `integration_common.py`.
- Added vendored-runtime unit tests adapted from upstream ha-owlet-cam v0.9.4: MPEG-TS stream server/muxer, APK/runtime-pack extraction, upload storage, ELF inspection, helper protocol parsers, supervised process runner (media/audio/sensor pipes) and checksum-pinned helper install/download.
- Test suite grew from 150 to 235 tests; total coverage ~80% (CI enforces a 75% floor via `pytest-cov`).
- Updated documentation and test layout notes for the menu options flow and reorganized test suite.

## [0.7.0]
- Codebase cleanup release (no behaviour change intended):
  - Moved all declarative sensor specs/metadata into `sensor_specs.py` with contract tests (`tests/test_specs.py`) tying specs, extraction output and backfill keys together.
  - Removed dead native runtime code (unused FFprobe stream probe, frame probe, authentication/restart/upload helpers) and the unused morning-report API method; documented vendored runtime adaptations in `native/README.md`.
  - Shared entity-registry cleanup helper (`entity_cleanup.py`) used by sensor/binary-sensor registry reconciliation.
  - Split README documentation into focused pages under `docs/` and added `CHANGELOG.md`.
  - CI now runs HA 2026.10/Python 3.14 and HA 2025.1/Python 3.12 stacks plus Ruff lint; `pyproject.toml` configures Ruff.
  - Updated options/setup text for automatic runtime preparation and audio defaults.

## [0.6.1]
- Camera alerts are now `off`/`on` binary sensors (`Cry detected`, `Sound detected`, `Motion detected`, `Room comfort alert`) with auto-clear holds instead of event entities that showed `unknown` until first trigger. Legacy `event.*` alert entities are removed on upgrade.
- Events feed retries simpler filters (`full` → `core` sound/motion → `time` → unfiltered) and remembers the working mode; account-level events resolve profiles via service or single-camera fallback.
- Cry-report events are merged into crying alerts; diagnostics report filter mode, event types, matched counts and report events.

## [0.6.0]
- Native camera audio (AAC-LC 8 kHz mono) enabled by default and muxed into the live MPEG-TS stream; v1 entries migrate to audio-on; `audio_status` exposed.
- Loopback audio-only `/owlet-cam.aac` endpoint, authenticated HA proxy URL (signed `audio_stream_url` camera attribute) and media source (`media-source://owlet_connect/<entry_id>/<profile_id>`).
- Camera alert binary sensors and `owlet_connect_alert` bus event fed by events feed, clips and cry reports.
- New options: audio on/off, alert poll interval.

## [0.5.2]
- Insights request window matches the Dream app (`today - 7 … today + 1`), fixing stale cloud “today” data.
- Cry event count derived from `cryEvents` list when `totalCryEvents` is missing/zero; in-progress reports ignored unless they carry events.
- Cloud environment sensors labelled `(today avg)` with `date` attribute; primary `min`/`max` attributes fixed.

## [0.5.1]
- Data-only cloud entities: groups are only created when Owlet returns real data; placeholders and empty clip lists no longer create `unknown`/zero sensors.
- Stale cloud sensor/binary registry entries removed automatically on reload; last finalized cry/sleep metrics carried across polls.
- Labels distinguish `(today avg)` cloud data, `(live)` native stream data and `(bridge)` data; native sensors expose `source`/`updated`.
- Cry event durations renamed `duration_seconds`; quiet time in minutes enabled by default; `room_temperature_unit` attribute.

## [0.5.0]
- Native Home Assistant entity model: proper units/device classes/state classes, display precision, enum sensors (sleep state, body position), diagnostic categorisation, consistent icons and camera model.
- Bluetooth RSSI as `signal_strength` dBm; age in native weeks; cry quiet time as `duration` minutes.

## [0.4.2]
- Faster live view: keep-warm pre-warm defaults, cached KMS credentials, fast stills from the warm loopback stream.

## [0.4.1]
- Automatic native runtime acquisition and private on-disk cache (APKPure Dream bundle hash-gated, Debian `qemu-user` for x86_64) plus diagnostic `Prepare native runtime` button.

## [0.4.0]
- Embedded native TUTK live streaming runtime, loopback MPEG-TS source, bridge live sensors/RTSP, explicit live stream URL, statistics backfill, 5-minute default cloud poll, clip fallback throttling.

## [0.3.x]
- 0.3.1: `temperatureUnit` enum fix.
- 0.3.2: required `Accept-Language` header and empty-clip diagnostics.
- 0.3.3: sleep debug outcomes.
