# Troubleshooting & limitations


* **Unofficial / private API.** Request shapes were reconstructed from the
  Android apps and verified against mocked responses, not against a live
  account. If Owlet changes a payload shape, affected sensors simply show
  `unknown` (the CLI script below helps diagnose this).
* **Only one control: the base station switch.** No alert pause, threshold or
  other settings writes are exposed (the Ayla client has an
  `async_write_property` helper if you want to build more).
* **Camera-only accounts.** With an Owlet camera but no sock/birthdate,
  camera environment data (temperature, humidity, noise) is fully populated,
  while sock sleep/health payloads are placeholders by design:
  `morningReports` can return `sleepGrade: NO_BIRTHDATE` / `NOT_ENOUGH_DATA`
  with null totals, `healthSummary` says "Use your Dream Sock to unlock
  insights" and `sockWearingScore` is 0. `cryReport` can be
  `nightQualityGrade: IN_PROGRESS` ("In Progress...") until Owlet finalizes
  the night's report. Starting with v0.5.1 these placeholder sections (and the
  placeholder sleep window / empty clip lists) no longer create entities, so a
  camera-only account only shows camera, environment and live entities.
* **Why the clips list can be empty.** Owlet only records event clips (~10 s
  each, triggered by cry / sound / motion) when camera notifications for those
  event types are enabled in the Owlet app for at least one device, and clip
  retention depends on the account's subscription (free storage is short,
  Owlet360 extends history). If `clips_profile` / `clips_account` both return
  `ok (0 clip(s))` with payload `{"clips": []}` (visible in diagnostics), the
  API has no clips for the account — enable Cry/Sound/Motion notifications in
  the Owlet app and check the retention/subscription shown there. Note that a
  clip newer than the last cloud poll appears after the next refresh (default
  15 min).
* **Live video runtime is acquired and cached automatically.** ThroughTek's
  TUTK libraries are proprietary and cannot be redistributed in this public
  release, so on first setup the integration downloads the pinned Owlet Dream
  3.36.0 bundle from APKPure, verifies the library hashes, extracts/caches
  them privately, provisions `qemu-aarch64` on x86_64 and downloads the MIT
  helper from the `helper-0.9.4` release. Once ready, everything is served
  from the on-disk cache. If automatic preparation is disabled and no package
  is supplied (or the probe fails), the camera entity falls back to an explicit
  `live_stream_url`, an Owlet-To-Rtsp bridge, and finally Owlet's **recorded
  clips**. Supported host architectures: `x86_64` (QEMU emulation of ARM64
  libraries) and `aarch64` (native).
* **Cloud room-environment history is hourly.** Polling faster does not create
  finer cloud data; backfill imports the hourly/daily cloud history, while
  fine-interval readings come from the native live sensors or the bridge.
* **AWS access is reconstructed from the apps.** The STS role, Kinesis Video
  endpoints and request bodies come from the decompiled Owlet Dream app and
  are covered by mocked tests (SigV4 is verified against AWS's test vector and
  botocore). They could not be validated against a live camera/account here;
  if clip playback fails, the CLI and the Home Assistant log show whether STS,
  `GetDataEndpoint`, `GetHLSStreamingSessionURL` or `GetClip` failed.
* **Clip snapshots need PyAV + Pillow** (bundled with Home Assistant's
  `stream`/`camera` components). Without them the camera streams fine but
  still images are empty.
* **One camera entity per profile.** If several cameras are linked to one
  child profile (not typical), the first camera service is used for
  detection while clips are still fetched per profile.
* **Thermometer BLE sync** is not implemented.
* **Environment sensors need `cameraSummary`.** They only appear when the
  profile's `insights` response contains a `cameraSummary` block (i.e. an
  Owlet camera is linked to that child profile). If room temperature/humidity/
  noise stay missing, download diagnostics and check the profile's `groups`:
  `debug.insights` shows whether the insights request succeeded (`ok` /
  `ok_reduced` / an HTTP error) and `raw_insights` is the exact payload Owlet
  returned. Starting with v0.3.1 the request sends the `temperatureUnit` enum
  names the app uses (`FAHRENHEIT` / `CELSIUS`); older 0.3.0 builds sent
  `F` / `C`, which the API rejects.
* **Body position** is decoded from the app's enum order; the raw numeric
  state is exposed and the label is an attribute. Sleep state codes (`0/1/8/15`)
  follow the Owlet sleep graph states.
* **Profile ids** come from the resource-style `name` field of the v2 profile
  payload (`accounts/{accountKey}/profiles/{profileId}`), as the app does.
* **Camera alerts combine deterministic live detections with cloud polling.**
  Live room noise/temperature/humidity/brightness drive Sound detected, Cry
  detected (sustained loud-noise heuristic) and Room comfort alerts without
  relying on Owlet's cloud detection; Motion and additional cloud events still
  come from the Owlet events feed/clips/cry report. The Comfort level sensor
  rates comfort from all four metrics (Ideal / Good with off-ideal labels / Too
  hot/Too cold/Too humid/Too dry/Too bright/Too noisy), while safety is a
  separate temperature/humidity-only flag (`safe`, `safety_status`,
  `safety_issues`); brightness and noise never affect safety. Diagnostics show both sources under
  `alerts.live_detection` and `alerts.events_*`; if Cry detected seems
  insensitive, check `profiles.<id>.noise` (`peak_level_db`, `loud_samples`,
  `threshold_db`) and lower the sound threshold on the Alerts & live
  detections options page (default 50 dB).
* **Owlet's cloud event feed is sparse.** For some accounts the events API
  only records sound/motion (crying never appears), rejects broad event-type
  filters, or accepts the time-only filter but returns zero events. The
  integration probes filter modes until one returns events and relies on the
  live detectors for cry/comfort; local cry detection is a sustained-loud-noise
  heuristic, not a medical or AI cry classifier.
* **Choppy native video/audio.** The loopback muxer reclocks jittery
  helper/relay delivery into steady 15 fps video PTS, ADTS sample-clock audio
  PTS and frequent PCR, so playback is smooth even when frames arrive in
  bursts. If it is still choppy, check diagnostics under `native.managers[]`:
  `stream_fps` should be ~15 fps and `audio_fps` ~7.8 packets/s with
  `*_max_frame_gap_ms` near the normal frame interval. Low fps or large gaps
  mean the camera/uplink is dropping packets or the host is CPU-starved (the
  helper runs under QEMU on x86_64); disabling native live sensors reduces
  helper polling, and the `stream:` `ll_hls` settings in
  [native-runtime.md](native-runtime.md) can shorten frontend buffering. If the
  live view falls back to a still frame after a longer outage, check
  `stream_reconnect_count` and `stream_overflow_disconnects` in diagnostics;
  outages are capped to a 2 s timestamp gap and helpers reconnect after 2 s so
  viewers recover automatically.
* **Camera alerts are polled, not pushed.** Owlet's push notifications use
  Firebase Cloud Messaging (not receivable by Home Assistant), so the
  integration polls the account event feed and clips instead: expect up to
  `alert_interval` seconds of delay (default 30 s), and room-comfort alerts
  only appear if Owlet's event feed returns those event types for your account.
  Cry/sound/motion alerts also work from the clip list when clips are enabled.
  Check diagnostics `alerts` if no alerts show up.
* **Rate limits.** The defaults (30 s live, 30 s alerts, 15 min cloud) are
  conservative.
  Two API calls per sock every 30 s plus about 6–9 calls per profile every
  15 min (including the clips list); streaming a clip in the frontend adds
  short-lived STS / Kinesis Video calls. Increase the intervals in the options
  if you hit throttling.
* **Credentials** are stored in the Home Assistant config entry (as with other
  cloud integrations) and exchanged for short-lived Firebase/Ayla tokens.
  Diagnostics redact email, password and tokens; the raw CLI dump does not.
* The `via_device` hierarchy is Account → Profile → Sock; the "Owlet account"
  device has no entities of its own.

---
