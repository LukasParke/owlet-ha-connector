# Owlet Connect — Home Assistant connector

An unofficial Home Assistant custom integration for **Owlet** baby-monitoring
accounts: Owlet Dream Sock / SmartSock live telemetry, the Owlet cloud sleep
reports and insights, **full camera room-environment data with history
backfill**, **recorded camera clips**, and **live video streaming with native
TUTK support built in**.

It talks to the same cloud APIs as the Owlet Android apps, as recovered by
static reverse engineering (see [`docs/reverse-engineering-report.md`](docs/reverse-engineering-report.md)):

* **Firebase Authentication + Owlet REST API** — profiles, sleep insights,
  sleep sessions, predicted sleep window, room temperature / humidity / noise
  summaries, cry report, and the recorded camera clip list.
* **Ayla Networks cloud** — the sock's live `REAL_TIME_VITALS` telemetry
  (oxygen saturation, heart rate, skin temperature, perfusion index, battery,
  sleep state, body position, alarm flags) and the base-station switch.
* **AWS STS + Kinesis Video** — temporary credentials are obtained with the
  user's Firebase ID token (`AssumeRoleWithWebIdentity`) and used to request
  an HLS playback URL or MP4 download for each recorded camera clip.
* **Native TUTK live streaming (embedded)** — a clean-room native helper
  (MIT, from [`ohlsont/ha-owlet-cam`](https://github.com/ohlsont/ha-owlet-cam))
  drives the ThroughTek libraries supplied by the user in a private
  `.owletcam` package (prepared from an Owlet Android app the user owns) and
  publishes the live H.264 stream to Home Assistant's camera/stream stack
  through a loopback MPEG-TS source owned by this integration. No external
  bridge container is required.
* **Optional Owlet-To-Rtsp bridge** — alternatively (or as fallback) an
  [`btoth525/Owlet-To-Rtsp`](https://github.com/btoth525/Owlet-To-Rtsp) bridge
  URL can be configured for live RTSP + live room sensors.

> **Disclaimer** — this is not affiliated with or endorsed by Owlet Baby Care.
> Owlet's mobile API is private and undocumented; endpoints, payloads or
> embedded application credentials can change at any time and break the
> integration. Use at your own risk. The integration only sends the same
> commands as the Owlet app (base-station on/off); everything else is read-only.

---

## Features

| Source | Data |
|---|---|
| Owlet cloud (REST, default every 5 min; static account resources cached 30 min) | Sleep grade, total sleep, night wakings, longest stretch, deep/light/awake durations, 7-night sleep averages, sock wearing score, pulse-rate & oxygen weekly averages, **full room-environment data** (today's daily average, weekly min/max/average and history average for temperature, humidity and noise — each with its condition — plus the 7-day daily breakdown, trend, insight and 48-point hourly history), cry events list & cry report, predicted sleep window, last sleep session start/end/duration/type, "sleep in progress" |
| **Statistics backfill** (recorder) | Imports Owlet's hourly room-environment history, 7-day daily aggregates and past nightly sleep reports into Home Assistant long-term statistics, so history graphs are filled in immediately and new hourly points are added on every poll |
| Camera clips (Owlet clip list + AWS Kinesis Video, with the cloud poll) | Latest recorded clip per camera as the **camera entity fallback** (HLS stream + still image decoded from the MP4), clip sensors (latest clip start/event, 7-day clip count), clip count/event/name/stream attributes, cry events with clip references |
| **Native live video** (embedded TUTK runtime, default enabled) | **Live H.264 video with AAC audio in the camera entity** (loopback MPEG-TS source for HA stream; audio on by default), live JPEG snapshots, an **audio-only stream** (loopback `/owlet-cam.aac`, authenticated HA URL + media source), runtime status + probe diagnostics, and optional live room sensors (temperature, humidity, noise, brightness, Wi-Fi signal; native Home Assistant device classes/units, Wi-Fi as diagnostic) emitted by the camera during the stream session |
| **Camera alerts** (polled every 30 s by default) | Owlet camera alerts as Home Assistant **binary sensors**: `Cry detected`, `Sound detected`, `Motion detected`, `Room comfort alert` (temperature/humidity high/low) — `off`/`on` with auto-clear, fed from Owlet's account event feed, recorded-clip events and cry-report events, plus an `owlet_connect_alert` bus event for automations |
| Optional Owlet-To-Rtsp bridge (default 10 s live-sensor poll) | Live RTSP stream + bridge live JPEG snapshots + live room sensors (temperature, humidity, noise, brightness, Wi-Fi signal) — alternative/fallback when not using the embedded runtime |
| Ayla cloud (live, default every 30 s) | Oxygen saturation, heart rate, 10-minute oxygen average, skin temperature (°C), perfusion index, sleep state (enum), body position, sock battery, battery time remaining, last reading time, base-station state, charging/connection status, Bluetooth RSSI, alarm thresholds/masks; binary sensors for connectivity, awake, base-station power and the sock's alarm bit field; a **Base station** on/off switch |

Per-profile cloud entities are attached to a device for each child/pregnancy
profile (`Owlet <name>`). Live sock entities are attached to a device per sock
DSN (`Owlet Smart Sock 3`, …) which is linked to its profile (via `via_device`).
All devices hang off the `Owlet account` hub device.

---

## Installation

Requires Home Assistant 2025.1 or newer (tested against 2025.1.4 and
2026.10.4).

### HACS (custom repository)

1. In HACS, open the three-dot menu → **Custom repositories**.
2. Add `https://github.com/LukasParke/owlet-ha-connector` with category
   **Integration**.
3. Install **Owlet Connect**, then restart Home Assistant.
4. Go to **Settings → Devices & services → Add integration → Owlet Connect**.
   (If it is not listed, refresh your browser / clear the frontend cache.)

### Manual

Copy the `custom_components/owlet_connect` folder into your Home Assistant
configuration directory (`<config>/custom_components/owlet_connect/`) so that
`<config>/custom_components/owlet_connect/manifest.json` exists, then restart
Home Assistant and add **Owlet Connect** from the integrations page.

No extra Python packages are needed at runtime — the integration only uses
`aiohttp`, which ships with Home Assistant.

---

## Configuration

The config flow asks for:

| Field | Description |
|---|---|
| **Email** / **Password** | The credentials you use in the Owlet Dream / Owlet Care app (Firebase email/password sign-in). Stored in the Home Assistant config entry so the integration can refresh its session. |
| **Region** | `Production (US / default)` or `Europe` (plus internal `Staging` / `Development`). See [Regions](#regions). |
| **Enable live Sock telemetry (Ayla)** | When on, the integration signs in to Ayla with a mini-token derived from your Firebase session and polls `REAL_TIME_VITALS`. Turn off for cloud-only sleep summaries. |

To change the region or re-enter the password later, use the integration's
three-dot menu → **Reconfigure** (an expired session also triggers a reauth
prompt automatically).

Options (configurable later from the integration's **Configure** button):

| Option | Default | Meaning |
|---|---|---|
| Enable live Sock telemetry (Ayla) | on | Toggle the live sock coordinator. |
| Enable camera clips (AWS Kinesis Video) | on | List recorded camera clips and expose the clip camera entity / sensors. Turn off to skip the clips API and AWS calls entirely. |
| Enable native live video streaming (embedded TUTK helper) | on | Use the embedded native runtime for live video/snapshots/live sensors once a `.owletcam` package is uploaded. |
| Enable native live stream audio (AAC-LC) | on | Incoming camera audio (AAC-LC, 8 kHz mono) in the native live stream and the audio-only stream. Turn off for video-only streaming. Existing v1 entries are migrated to on. |
| Enable native live room sensors | on | Expose the helper's live room sensors while the native stream is active. |
| Keep native camera session warm (fast live view) | on | Pre-connects the native camera stream once the runtime is ready and keeps it connected, caching the current H.264 GOP in the loopback server so live view opens almost immediately. The camera allows one session, so the Owlet phone app may be unable to stream while HA holds it warm; turn off if you use the phone app for live view. |
| Native idle disconnect timeout | `120` s | When keep-warm is off: how long the native camera session stays connected after the last viewer leaves (10–3600 s). Reopening within this window is instant. |
| Automatically prepare native runtime (download + cache) | on | On first setup downloads the pinned Owlet Dream 3.36.0 bundle from APKPure (~230 MB), validates the ThroughTek library hashes, extracts/caches them privately, provisions `qemu-aarch64` on x86_64 hosts and downloads the helper from the `helper-0.9.4` release. Later restarts/updates reuse the cache. |
| Manual runtime package upload (.owletcam / Owlet app archive) | – | Optional manual fallback. Stored privately under `<config>/owlet_connect/native/uploads`; ingested and probed automatically after saving. Normally not needed with automatic preparation. |
| Live video bridge URL (Owlet-To-Rtsp) | – | Optional bridge base URL (`http://host:8088`) for live RTSP + live room sensors instead of / in addition to the native runtime. |
| Live stream URL override | – | Optional explicit RTSP/HLS URL for live video (`{dsn}` placeholder supported). Overrides the bridge stream URL. |
| Bridge live sensor interval | `10` s | Poll interval for bridge `/api/vitals` live sensors (3–300 s). |
| Backfill long-term statistics from Owlet history | on | Import hourly environment history, daily aggregates and past sleep reports into recorder statistics. |
| Live telemetry interval | `30` s | Poll interval for Ayla (`REAL_TIME_VITALS`). |
| Cloud summary interval | `300` s | Poll interval for Owlet REST (insights, sleep window/sessions, clips; 15–3600 s). Static account resources are refreshed at most every 30 min; when the profile clips list is empty the heavier clip fallbacks are probed at most every 30 min. |
| Camera alert poll interval | `30` s | Poll interval for Owlet camera event alerts (cry, sound, motion, room comfort; 15–3600 s). |

### Native live video streaming (embedded, fully automatic + cached)

Live video from an Owlet camera uses ThroughTek/Kalay (TUTK) P2P, which needs
proprietary native libraries. **This integration includes the full native
runtime logic** (adapted from the MIT-licensed `ohlsont/ha-owlet-cam` v0.9.4
project, see [`THIRD_PARTY_NOTICES.md`](THIRD_PARTY_NOTICES.md)) and performs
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
  still-image requests decode a frame from the loopback source (2 s cache)
  instead of opening a separate snapshot session.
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
* `audio_status` is exposed on the camera entity (`streaming` when frames are
  arriving) and in `sensor.owlet_<name>_native_video_status` / diagnostics;
  audio failures are isolated and never stop the video track.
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

### Regions

| Region | REST host | Firebase project key | Ayla hosts | Ayla app identity | Kinesis Video |
|---|---|---|---|---|---|
| `prod` | `accounts.owletdata.com` | `AIzaSyDlfp3…Aws` (`owletcare-prod`) | `*-field-1a2039d9.aylanetworks.com` | `owlet-dream-app-Qg-id` | `us-east-2`, account `750865101069` |
| `eu` | `accounts.eu.owletdata.com` | `AIzaSyDm6Eh…` (`owletcare-prod-eu`) | `*-field-eu-1a2039d9.aylanetworks.com` | `OwletCare-Android-EU-fw-id` | `eu-west-1`, account `186247894726` |
| `staging` | `accounts.staging.owletdata.com` | `AIzaSyBL5_z…` (`owletcare-staging`) | `*-dev-1a2039d9.aylanetworks.com` | `sso-staging-5A-id` | `us-east-2`, account `689691553171` |
| `dev` | `accounts.dev.owletdata.com` | `AIzaSyAkicS…` (`owletcare-dev`) | `*-dev-1a2039d9.aylanetworks.com` | `owlet-dream-app-pg-id` | `us-east-2`, account `034210262611` |

The Kinesis Video role in every region is `owlet-enduser-mobile-client`.

All keys/identities are embedded in the Owlet Android apps (see `const.py`).

---

## How it works

### 1. Authentication

```
POST https://identitytoolkit.googleapis.com/v1/accounts:signInWithPassword?key=<firebase_api_key>
     {"email": "...", "password": "...", "returnSecureToken": true}
  -> idToken (JWT), refreshToken, localId (= Owlet accountId), expiresIn

POST https://securetoken.googleapis.com/v1/token?key=<firebase_api_key>
     grant_type=refresh_token&refresh_token=...
  -> fresh idToken
```

The Firebase `idToken` is sent as `Authorization: Bearer <idToken>` to every
Owlet REST call, together with `Accept: application/json` and an
`Accept-Language` header (built from Home Assistant's configured language, e.g.
`en-US,en;q=0.9`; the Dream app sends a q-weighted list of the device locales).
The insights endpoint rejects requests that omit `Accept-Language`
(`HTTP 400: Missing header parameter 'Accept-Language'`), which is fixed in
v0.3.2. Every Owlet account id equals the Firebase UID.

### 2. Owlet cloud REST (per profile)

```
GET https://accounts{env}.owletdata.com/v2/accounts/{uid}
GET https://accounts{env}.owletdata.com/v2/accounts/{uid}/profiles
GET https://accounts{env}.owletdata.com/v2/accounts/{uid}/services
GET https://accounts{env}.owletdata.com/v2/accounts/{uid}/devices
GET https://accounts{env}.owletdata.com/v2/accounts/{uid}/profiles/{pid}/insights
      ?timeZone=<HA time zone>
      &morningReportStartDate=<today-7d>&morningReportEndDate=<today>
      &temperatureUnit=FAHRENHEIT|CELSIUS
      &healthSummary=true&morningReports=true&cameraSummary=true
      &morningReportDates=true&sleepSummary=true&cryReports=true
GET https://accounts{env}.owletdata.com/v1/accounts/{uid}/profiles/{pid}/sleep-sessions
      ?timeZone=...&startDate=<today-2d>&endDate=<today>
GET https://accounts{env}.owletdata.com/v2/accounts/{uid}/profiles/{pid}/sleep-window
GET https://accounts{env}.owletdata.com/v2/accounts/{uid}/profiles/{pid}/clips
      ?startDate=<today-6d>&endDate=<today+1d>&timeZone=...
GET https://accounts{env}.owletdata.com/v2/accounts/{uid}/clips     (fallback)
```

`insights` returns `healthSummary`, `morningReports` (latest night's sleep
report), `sleepSummary` (7-night aggregates), `cameraSummary` (room
temperature/humidity/noise: `sevenDay[]` daily min/max/avg/condition, per-metric
`weeklyMin`/`weeklyMax`/`weeklyAvg`/`historyAvg` + conditions, `hourlyHistory[]`,
`trendInsight`, `historyInsight`) and `cryReport` (cry stats, room
temperature/humidity range and `cryEvents[]`). Optional endpoints tolerate
`404` (e.g. no sleep-window prediction yet). The first 4 requests and one
insight request per profile are made on every cloud refresh. A camera is
detected from the account's services (`serviceType: SERVICE_TYPE_CAMERA`,
`deviceType: DEVICE_TYPE_CAMERA` / `DEVICE_TYPE_CAMERA2` / `DEVICE_TYPE_CAMERA3`)
or from a `cameraSummary` / `cryReport` in `insights`.

> **Important API requirements** (both fixed after real-account diagnostics):
>
> * `temperatureUnit` must be the enum name `FAHRENHEIT` or `CELSIUS` (that is
>   what the Dream app sends). Sending `F` / `C` makes the insights endpoint
>   reject the request, which leaves every cloud sensor `unknown` (fixed in
>   v0.3.1). `morningReportDates` is sent as `false`, like the app.
> * `Accept-Language` is a required header on the Owlet REST API (see
>   Authentication above); without it insights returns `400 Missing header
>   parameter 'Accept-Language'` (fixed in v0.3.2).

Clips are fetched in this order, matching the app's behaviour:

1. Per-profile clips for the last 7 days (`startDate=today-6d`,
   `endDate=today+1d`, `timeZone=...`), exactly like the app's clip history
   view (`date` .. `date+1d`).
2. If that fails or returns nothing: the account-wide `GET /v2/accounts/{uid}/clips`
   list (the call the Dream app makes for its clips tab), filtered to the
   profile.
3. If still nothing: single-day per-profile queries for today first, then each
   of the previous 6 days (only if today has clips). Some accounts reject
   multi-day ranges.

Clips are deduplicated and sorted by `startTime` (newest last). The source
used (`profile`, `account`, `daily`, `empty`) is recorded in diagnostics and
in the camera's `clips_status` attribute when no clip is available.

### 3. Ayla live telemetry (per sock)

```
GET  https://ayla-sso{env}.owletdata.com/mini/
       Authorization: <raw Firebase ID token>            (no "Bearer " prefix)
  -> {"mini_token": "..."}

POST https://user-field{env}-1a2039d9.aylanetworks.com/api/v1/token_sign_in
       {"token": "<mini_token>", "app_id": "...", "app_secret": "...", "provider": "owl_id"}
  -> {"access_token": "...", "expires_in": "3600", ...}

GET  https://ads-field{env}-1a2039d9.aylanetworks.com/apiv1/devices.json
       Authorization: auth_token <access_token>

POST .../apiv1/dsns/{dsn}/properties/APP_ACTIVE/datapoints.json
       {"datapoint": {"metadata": {}, "value": 1}}
GET  .../apiv1/dsns/{dsn}/properties.json
```

`APP_ACTIVE=1` is posted before every property read, just like the Owlet app
does while it is open; the cloud uses it to keep the sock's real-time readings
flowing. On Smart Sock 3 / Dream Sock the response contains `REAL_TIME_VITALS`
(a JSON string with the keys below). On Smart Sock 2 the individual properties
(`HEART_RATE`, `OXYGEN_LEVEL`, `BATT_LEVEL`, `MOVEMENT`, `CHARGE_STATUS`,
`BASE_STATION_ON`, `SOCK_CONNECTION`, `OTA_STATUS`, `BLE_RSSI`,
`oem_sock_version` and the `*_ALRT` booleans) are mapped onto the same model.

### 5. Native live streaming runtime

```
HA integration (native/ package, adapted from ha-owlet-cam MIT + acquire.py):
  GET api.pureapk.com ... (x-abis list) -> XAPK URL for Owlet Dream 3.36.0
      -> download once, extract arm64-v8a libs + SDK key, verify pinned SHA-256
         library set, stage for the runtime manager, cache in extracted/
  GET deb.debian.org qemu-user_10.0.13+ds-0+deb13u1_amd64.deb   (x86_64 only)
      -> verify deb SHA-256, extract usr/bin/qemu-aarch64, verify pinned SHA-256
  GET .../releases/download/helper-0.9.4/checksums.txt + owlet-cam-helper-<arch>.tar.gz
      -> checksum + manifest verified, installed under <config>/owlet_connect/native/runtime
  GET https://camera-kms{env}.owletdata.com/kms/{dsn}  (raw Firebase ID token)
      -> tutkid / authKey / password  (Firestore discovery fallback for serial aliases)
  runs: runtime/bin/linker64 bin/stream_capture  (or qemu-aarch64 -E ... on x86_64)
      secret JSON payload over stdin only; H.264 on stdout; optional audio/sensor pipes
  H264LoopbackServer -> http://127.0.0.1:<ephemeral>/owlet-cam.ts  (MPEG-TS, loopback only)
  camera entity stream_source() -> loopback URL -> Home Assistant stream/camera
  camera entity snapshot -> helper snapshot_capture -> H.264 decode -> JPEG
```

The vendored runtime also provides bounded probes (`probe_libraries`,
`frame_probe`), runtime status/diagnostics, automatic reconnect with backoff,
idle disconnect and cleanup that scrubs the SDK key from memory. The helper
binaries are downloaded at runtime from this repository's `helper-0.9.4`
release (no binaries are stored in the integration source tree); the Owlet
bundle and QEMU package are fetched once and cached locally.

### 6. Statistics backfill and polling

* Owlet's cloud room-environment history is **hourly** (`hourlyHistory`,
  12 points in the sample account) plus 7 daily aggregates (`sevenDay`) and
  one sleep report per night (`morningReports`).
* On setup (once the entities exist) and after every successful cloud poll, the
  integration imports new/changed points into Home Assistant long-term
  statistics for the existing sensor entities (`Room temperature`,
  `Room humidity`, `Room noise`, `Total sleep`, `Night wakings`, `Deep sleep`,
  `Light sleep`, `Awake time`, `Longest sleep segment`). Hourly points are
  imported at their top-of-hour timestamp; daily aggregates for days not
  covered by hourly points are imported at local noon. Temperatures are
  converted to the sensor's unit; imports are idempotent.
* Default cloud polling is every **5 minutes**, so each new hourly point is
  picked up promptly; static account resources are cached for 30 minutes and
  empty-clip fallback probes are throttled to 30 minutes to keep the API load
  reasonable. You can lower the interval to 15 s in the options if desired — it
  will not create finer data than Owlet's hourly cloud resolution.
* For **fine-interval live measurements** (seconds instead of hours), enable
  the native runtime (its live room sensors update while streaming) or the
  bridge live sensors.
* The **Base station** switch posts
`BASE_STATION_ON_CMD` with `{"ts": <unix seconds>, "val": "true"|"false"}`
(the same payload the Owlet app sends). If the primary Ayla app identity is
rejected by `token_sign_in`, the Owlet Care app identity is tried as a
fallback.

### 4. Camera clips (AWS STS + Kinesis Video)

Recorded camera clips are stored by Owlet in AWS Kinesis Video Streams. Each
clip in the REST list carries `kinesisVideoStream`, `startTime`, `endTime`,
`expireTime`, `name`, `isPremium` and an `event` (`eventType` is
`EVENT_TYPE_SERVICE_CAMERA_MOTION`, `…_SOUND` or `…_CRYING`; timestamps look
like `2026-12-22T10:00:00+0000`).

```
POST https://sts.{region}.amazonaws.com/
       Action=AssumeRoleWithWebIdentity&Version=2011-06-15
       &RoleArn=arn:aws:iam::{account}:role/owlet-enduser-mobile-client
       &RoleSessionName=owlet-connect&WebIdentityToken=<Firebase ID token>
       &DurationSeconds=3600
  -> temporary AccessKeyId / SecretAccessKey / SessionToken

POST https://kinesisvideo.{region}.amazonaws.com/getDataEndpoint
       {"StreamName": "...", "APIName": "GET_HLS_STREAMING_SESSION_URL"}
  -> {"DataEndpoint": "https://..."}

POST {DataEndpoint}/getHLSStreamingSessionURL
       {"StreamName": "...", "PlaybackMode": "ON_DEMAND", "Expires": 3600,
        "HLSFragmentSelector": {"FragmentSelectorType": "PRODUCER_TIMESTAMP",
          "TimestampRange": {"StartTimestamp": <epoch s>, "EndTimestamp": <epoch s>}}}
  -> {"HLSStreamingSessionURL": "https://..."}

POST {DataEndpoint}/getClip
       {"StreamName": "...",
        "ClipFragmentSelector": {"FragmentSelectorType": "PRODUCER_TIMESTAMP",
          "TimestampRange": {"StartTimestamp": <epoch s>, "EndTimestamp": <epoch s>}}}
  -> raw MP4 bytes
```

The three Kinesis Video calls are signed with **AWS Signature Version 4**
(service `kinesisvideo`, header `x-amz-security-token` from STS). Temporary
credentials are cached until shortly before expiry, data endpoints are cached
per stream, and HLS session URLs are cached per clip for an hour. If Kinesis
Video answers `401`/`403`, the client discards the cached credentials, assumes
the role again and retries the request once.

---

## Entities

### Live sock sensors (`sensor.owlet_<sock>_…`)

| JSON key | Entity | Unit | Default | Notes |
|---|---|---|---|---|
| `ox` | Oxygen saturation | % | on | SpO₂ |
| `hr` | Heart rate | bpm | on | |
| `oxta` | Oxygen 10-minute average | % | on | |
| `st` | Skin temperature | °C | on | temperature sensor (HA converts to °F for US unit systems) |
| `pi` | Perfusion index | – | on | |
| `ss` | Sleep state | – | on | enum: `unknown`, `awake`, `light_sleep`, `deep_sleep`; the raw code is the `code` attribute |
| `bp` | Body position | – | on | raw code; `label` attribute maps `0=on_back, 1=side, 2=tummy, 3=moving, 4=no_data, 5=undetected` (inferred enum order) |
| `bat` | Sock battery | % | on | |
| `btt` | Battery time remaining (raw) | – | on | |
| – | Last reading | – | on | diagnostic timestamp: when the cloud last received a reading (`data_updated_at`) |
| `mv`, `mvb` | Movement / movement bucket | – | off (diag) | |
| `chg`, `sc`, `bso`, `bsb` | Charging status, sock connection status, base station on, base station battery | – | off (diag) | |
| `alrt`, `aps`, `aem` | Active alerts bitmask, alerts paused, alarm enable bitmask | – | off (diag) | raw masks |
| `hrl`, `hrh`, `oxl`, `oxh` | Alarm thresholds | bpm / % | off (diag) | |
| `onm`, `mrs`, `mst`, `mts`, `hw`, `rsi`, `srf`, `sb`, `ota` | Wellness alert, recovery mode, monitoring start/session, hardware version, RSSI, readings flag, soft brick, OTA status | – | off (diag) | |

Disabled-by-default entities are still created (under the device's
**Diagnostic** section) and can be enabled from the entity settings.

### Live sock binary sensors (`binary_sensor.owlet_<sock>_…`)

| Entity | Source | On means |
|---|---|---|
| Connected | Ayla device `connection_status == "Online"` | sock online |
| Base station on | `bso != 0` | base station on |
| Awake | sleep state (`ss`) not light/deep | baby is awake (or state unknown/0/1) |
| Low oxygen alarm | `alrt & 1` | alarm active |
| High oxygen alarm | `alrt & 2` | |
| Low heart rate alarm | `alrt & 4` | |
| High heart rate alarm | `alrt & 8` | |
| Sensor disconnected alarm | `alrt & 16` | |
| Low integrity reading alarm | `alrt & 32` | |
| Sensor off alarm | `alrt & 64` | |
| Data not updating alarm | `alrt & 128` | |
| Low sensor battery alarm | `alrt & 256` | |
| Discomfort alarm | `alrt & 4096` | |
| Base power loss alarm | `alrt & 8192` | |
| Red alarm (any) | `alrt & 15` | any of the four red alarms (SpO₂ low/high, HR low/high) |
| Preview high/medium/low priority alarm, Direct connection lost | `alrt` bits 512/1024/2048/1048576 | disabled by default (diagnostic) |

### Switch (`switch.owlet_<sock>_base_station`)

| Entity | Source |
|---|---|
| Base station | Sends `BASE_STATION_ON_CMD` (JSON `{"ts": …, "val": "true"}` or `"false"`) through Ayla; state comes from the polled `bso` value (with a short optimistic override after sending) |

### Camera (`camera.owlet_<name>_camera`)

Created for every profile linked to an Owlet camera service. It plays the
**latest recorded clip** (motion / sound / crying) as a standard Home Assistant
stream camera:

* `stream_source()` → Kinesis Video HLS URL (`GetHLSStreamingSessionURL`,
  `ON_DEMAND`, clip start/end timestamps, cached for an hour).
* `async_camera_image()` → a JPEG still decoded from the first video frame of
  the clip (`GetClip` → PyAV → Pillow), cached per clip. If PyAV/Pillow are
  unavailable the stream still works and snapshots return nothing.
* State attributes: `clip_count`, `clip_start`, `clip_end`, `clip_event`,
  `clip_name`, `clip_stream`, `clip_expires`, and `clips` (metadata of the 10
  most recent clips, newest first: `start`, `end`, `event`, `name`, `stream`,
  `expires`). When there are no clips, `clips_status` shows what each clip
  endpoint returned (e.g. `clips_profile: "ok (0 clip(s))"` or an HTTP error).
* The entity is unavailable for profiles without a camera and has no stream
  while there are no clips yet or clips are disabled in the options.

The bundled `camera` / `stream` components of Home Assistant provide the
decoder; the integration adds no extra Python requirements.

Camera attributes also include `audio_status` (when native audio is enabled),
`native_stream_*`, `stream_mode`, clip metadata and `audio_stream_url` (a
24-hour signed URL for the audio-only stream when the runtime is ready).

### Camera alerts (`binary_sensor.owlet_<name>_…`)

For every profile with a camera, four **binary sensors** turn Owlet's camera
alerts into clear `off`/`on` detections for dashboards, automations and
notifications (no `unknown` state):

| Entity | Alert types (`alert_type` attribute) | Owlet alert |
|---|---|---|
| `Cry detected` | `crying` | Cry detection notification |
| `Sound detected` | `sound` | Sound detection notification |
| `Motion detected` | `motion` | Motion detection notification |
| `Room comfort alert` | `temperature_high`, `temperature_low`, `humidity_high`, `humidity_low` | Room comfort / Sleep Assist notifications |

The sensors are `off` normally and switch to `on` when a new alert arrives,
auto-clearing after a short hold (90 s for cry, 60 s for sound/motion, 5 min
for room comfort; a new alert extends the hold). Each new alert also fires an
`owlet_connect_alert` bus event with `entry_id`, `profile_id`, `alert_type` and
the event attributes (`owlet_event_type`, `event_name`, `started_at`,
`ended_at`, `clip_stream`, `notes`, `temperature`, `temperature_unit`,
`source`, `last_detected_at`). Example automation:

```yaml
alias: Owlet camera alerts
trigger:
  - platform: state
    entity_id:
      - binary_sensor.owlet_emma_cry_detected
      - binary_sensor.owlet_emma_sound_detected
      - binary_sensor.owlet_emma_motion_detected
      - binary_sensor.owlet_emma_room_comfort_alert
    to: "on"
action:
  - action: notify.mobile_app_phone
    data:
      title: "{{ state_attr(trigger.entity_id, 'alert_type') | replace('_', ' ') | title }}"
      message: "{{ state_attr(trigger.entity_id, 'notes') or 'Owlet camera alert' }}"
```

Alert sources, merged and deduplicated by event name/start time:

* Owlet's account events feed (`GET v2/accounts/{accountId}/events`) polled
  every `alert_interval` seconds (default 30 s). The request starts with a
  filter containing all camera alert event types and falls back automatically
  to progressively simpler filters (`core` sound/motion types, `time`-only,
  then unfiltered) if the API rejects newer event types; the first working mode
  is remembered. Events can be account-level (no profile field) on
  single-camera accounts and are matched through the service when needed.
* Recorded-clip events (`cry`/`sound`/`motion`) already fetched by the cloud
  coordinator.
* Cry-report events (Cry Detection) from `insights.cryReport`, when the report
  contains events.

Events already present when Home Assistant starts are recorded as seen without
firing (no notification flood on restart). Only profiles that have a camera
get alert sensors.

> Owlet's own push notifications are delivered through Firebase Cloud
> Messaging, which Home Assistant cannot receive directly; cloud polling adds
> up to `alert_interval` seconds of latency and the events must exist in the
> account feed/clips/cry report. Diagnostics (`alerts.events_status`,
> `events_filter_mode`, `events_error`, `events_count`, `events_event_types`,
> `events_matched`, `report_events_seen`, `recent_alerts`) show exactly what
> each source returned. Legacy v0.6.0 `event.*` alert entities are removed
> automatically on upgrade.

### Cloud sensors (per profile, `sensor.owlet_<name>_…`)

* **Sleep (latest report)** — `Sleep grade`, `Total sleep`, `Night wakings`,
  `Longest sleep segment`, `Deep sleep`, `Light sleep`, `Awake time`;
  disabled by default: `Sleep insight title`, `Sleep insight` (attributes:
  `position_insight`).
* **Sleep summary (7-night)** — `Night sleep (7-night average)`, `Night wakings
  (7-night average)`, `Longest stretch (7-night average)`, `Deep sleep
  average`, `Light sleep average`, `Awake average`, `Core sleep onset
  average`; disabled: `Sleep grade insight`.
* **Health summary** — `Sock wearing score`, `Age in weeks`, `Pulse rate
  (7-night average)`, `Oxygen (7-night average)`; disabled: `Pulse rate
  trend`, `Oxygen trend`, `Today's health summary`.
* **Room environment** (only if the account has a camera summary with data) —
  * `Room temperature (today avg)` (today's cloud **daily average**; native
    unit follows the API's `temperatureUnit`, HA converts to your unit
    system), `Room humidity (today avg)` (%), `Room noise (today avg)` (dB).
    These are Owlet's cloud daily averages — not instantaneous readings; the
    `(live)` sensors (or the `(bridge)` sensors) carry the real-time,
    fine-grained values from the camera stream.
    Attributes of each primary sensor: `condition`, `date` (the cloud day the
    average belongs to), `min`, `max` (that day's range), `weekly_average`,
    `weekly_average_condition`, `history_average`, `trend`, `insight`, `daily`
    (list of the 7 days with `date`, `label`, `min`, `max`, `avg`, `condition`)
    and `hourly` (up to 48 `{dateTime, value}` points from `hourlyHistory`).
  * `Room temperature / humidity / noise weekly minimum`,
    `… weekly maximum`, `… history average` — all values from the camera's
    environment insights, each with a `condition` attribute.
  * Disabled: `Room environment insight`.
* **Cry report** (only once Owlet has finalized the night's report) —
  `Cry events` (attributes: `events` list with `start`, `end`,
  `duration_seconds`, `room_temp`, `has_clip`; `clip_count`; `report_date`,
  `night_window_start`, `night_window_end`; `room_temperature_min/avg/max`
  plus `room_temperature_unit`; `room_humidity_min/avg/max`), `Cry night
  quality grade`, `Cry quiet time` (min); disabled: `Cry night quality`,
  `Cry insight title`, `Cry insight`. While Owlet reports the night as
  `IN_PROGRESS` the in-progress payload is ignored and the last finalized
  report stays visible (unless the in-progress report already carries an event
  list, in which case those events are shown). The event count is derived from
  the `cryEvents` list as well as `totalCryEvents`, because Owlet can send
  `totalCryEvents: 0` (or omit it) while `cryEvents` already contains the
  night's crying episodes; a larger declared total is kept when the list is
  truncated. Cry event durations are reported by Owlet in seconds (the app
  formats them as `MM:SS`), hence the attribute name `duration_seconds`.
* **Camera clips** (only if clips exist for the profile) — `Latest camera clip`
  (timestamp of the newest clip; attributes `end`, `event`, `name`, `stream`),
  `Latest camera clip event` (`motion`, `sound`, `crying`); disabled:
  `Camera clips (last 7 days)`.
* **Predicted sleep window** (only if a real prediction exists) — `Predicted
  sleep window start`, `Predicted sleep window end` (text, e.g. `19:45:00`).
  Owlet's placeholder response (`2026-01-01T00:00:00`–`03:00:00` with no
  `predictionId`) is ignored.
* **Sleep sessions** (only if present) — `Last sleep start` (timestamp),
  `Last sleep end` (timestamp), `Last sleep duration` (min), `Last sleep
  type`; disabled: `Sleep (latest day)`, `Sleep sessions (latest day)`,
  `Last sleep origin`.
* **Binary sensor** — `Sleep in progress` (device class `running`).

> **Data-only entities.** Sensor groups are only created when Owlet actually
> returns data for them. On a camera-only account (no sock, no birthdate) the
> placeholder sleep/health sections, the in-progress cry report, the
> placeholder sleep window and empty clip lists produce **no** entities at all,
> instead of a wall of `unknown`/`0` sensors. When a new profile or data group
> later appears in a poll, its entities are added automatically without a
> reload. If a group disappears (for example after updating from an older
> version that created those blank entities), its entities are removed from the
> entity registry at integration setup/reload and recreated automatically if
> data ever appears. Socks discovered by Ayla work the same way.

---

## Entity presentation & native Home Assistant types

The entity model is aligned with Home Assistant's native sensor/binary-sensor
semantics so dashboards, statistics, history and automations work without
templates:

* **Units & device classes** use Home Assistant constants: temperatures are
  `temperature` sensors in °C/°F (following the API's `temperatureUnit` and
  converted by HA to your unit system), humidity is `humidity` in `%`, room
  noise is `sound_pressure` in `dB`, brightness is `illuminance` in `lx`,
  Wi-Fi/Bluetooth signal is `signal_strength` in `dBm`, sleep/cry durations are
  `duration` in `min`, timestamps are `timestamp` sensors, battery is
  `battery` in `%`, and age is in native weeks (`w`).
* **Numeric statistics** use `state_class: measurement`, so long-term
  statistics (and the backfill) work natively for environment, sleep, cry and
  live sensors.
* **Display precision**: one decimal for temperature/humidity/noise, zero
  decimals for counts, minutes, percentages, brightness and signal strength
  (`suggested_display_precision`).
* **Enums**: `Sleep state` (`unknown` / `awake` / `light_sleep` / `deep_sleep`)
  and `Body position` (`on_back` / `side` / `tummy` / `moving` / `no_data` /
  `undetected` / `unknown`) are native `enum` sensors. The state is the
  readable label and the raw numeric code is exposed as the `code` attribute
  (previously Body position showed the raw number).
* **Diagnostic category**: raw protocol values (bitmasks, thresholds,
  movement bucket, raw charging/connection flags, monitoring start/session,
  hardware/firmware fields, sleep origin), Wi-Fi signal sensors, native status
  and the runtime probe button are `diagnostic`; verbose raw entities are
  disabled by default and can be enabled per entity. Primary measurements,
  alarm binary sensors and controls stay in the main device section.
* **Binary sensors** use native device classes (`connectivity`, `power`,
  `problem`, `running`) with consistent icons (`Awake`, alarms, base station).
* **Camera**: brand `Owlet`, model `Owlet Camera`; clip and live-sensor
  attributes are filtered so empty/null values are not shown.
* **Clear source labels**: cloud environment sensors are `(today avg)` — the
  current cloud day's daily average from Owlet's insights, whose date is in
  the `date` attribute — native live-stream sensors are `(live)` (real-time,
  fine-grained data from the camera while streaming) and bridge sensors are
  `(bridge)`. Native live sensors also expose `source: camera_live_stream` and
  an `updated` timestamp so dashboards/automations can tell fresh camera data
  apart from the cloud summary. The insights request uses the same window as
  the Dream app's Insights tab (`morningReportStartDate = today - 7 days`,
  `morningReportEndDate = today + 1 day`), so the cloud "today" data includes
  the current day instead of lagging behind.
* **Cry events** report durations in seconds (`duration_seconds`, matching
  Owlet's raw payload) and `Cry quiet time` is a native `duration` sensor in
  minutes; the count comes from the event list when Owlet's `totalCryEvents`
  is missing or lower than the number of listed events. The temperature unit
  for the cry report's room stats is exposed as `room_temperature_unit`.
* **Attributes**: timestamps/date values in attributes are ISO-8601 strings,
  daily/hourly environment history stays structured lists, and null
  attributes are omitted.
* Entity unique ids are unchanged from v0.4.x, so existing entity ids,
  automations and statistics keep working; only friendly names/precision (and
  the Body position state label) change. Entities whose data group is empty
  are removed from the registry at startup and recreated with the same unique
  id if data appears later.

## Limitations & notes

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

## Standalone probe / CLI

`scripts/owlet_cli.py` uses the same client modules without needing Home
Assistant (only `aiohttp`):

```bash
python scripts/owlet_cli.py --email me@example.com --password '…' --region prod
python scripts/owlet_cli.py --email me@example.com --password '…' --no-ayla --json
OWLET_EMAIL=… OWLET_PASSWORD=… python scripts/owlet_cli.py --dump owlet_dump.json
python scripts/owlet_cli.py --email me@example.com --password '…' --no-ayla --no-clips
```

It prints the account id, every profile's flattened cloud metrics (including
the latest clip and all environment fields), the services list and (unless
`--no-ayla`) the Ayla devices with their live vitals. `--no-clips` skips the
clip list call. `--dump` writes the raw JSON payloads — including the raw
`clips` list — to a file (contains personal data — treat it like a password).

> The CLI does not download clip media or call AWS; use the integration's
> camera entity for playback/snapshots.

You can also use it to verify the endpoint shapes after an Owlet app update:
if a metric becomes `None`, compare the raw dump with the key names in
`extract.py`.

---

## Diagnostics

**Settings → Devices & services → Owlet Connect → ⋮ → Download diagnostics**
returns a JSON document with the redacted entry data/options, the resolved
account id, each profile's group list, flattened metrics, `has_camera` flag,
clip count, `clips_source` and latest clip, the service list, whether the AWS
client is enabled, and (if Ayla is enabled) each sock's device info and live
metrics. For troubleshooting it also includes:

* `cloud.debug` — errors/keys of the account, profiles, services and devices
  requests.
* per-profile `debug` — outcome of the insights request(s) (`insights: "ok"` or
  `"ok_reduced"`, `insights_first_error`, `insights_keys`), sleep window /
  sessions outcomes (`sleep_window`, `sleep_sessions` = `ok (N day(s))`,
  `empty`, `unavailable` or an `*_error`), and every clip endpoint attempt
  (`clips_profile`, `clips_account`, `clips_today`, `clips_day_…`,
  `clips_source`, `clips_raw_count`).
* `entry.enable_clips_effective` — whether clip fetching/AWS is active for the
  entry (option falls back to the default, which is on).
* per-profile `raw_insights` and `raw_clips` — the raw API payloads (child
  names and camera data included; review before sharing publicly).
* `clips_profile_payload` / `clips_account_payload` — the exact response body
  when a clips endpoint returns something that parses as an empty list (so an
  unexpected JSON shape is visible); `clips_account_profiles` when the
  account-wide list has clips but none belong to this profile.

If room-environment or clip sensors are missing/unknown, these fields show
whether the API returned `cameraSummary` in `insights`, whether clips exist,
and which HTTP error each endpoint produced.

---

## Development & tests

Requires Python 3.14+ (Home Assistant 2026.x); the integration itself supports
Home Assistant 2025.1 and newer.

```bash
python3.14 -m venv .venv
. .venv/bin/activate
pip install -r requirements-dev.txt   # Home Assistant 2026.10 test stack
pytest                                 # 146 tests
```

Layout:

```
custom_components/owlet_connect/
  __init__.py        entry setup/unload, hub device, platforms
  api.py             Firebase Identity Toolkit + Owlet REST client (aiohttp only)
  ayla.py            Ayla mini-token exchange + devices/properties client
  aws.py             AWS SigV4 + STS AssumeRoleWithWebIdentity + Kinesis Video client
  extract.py         pure-python payload → metric extraction (vitals, insights, clips)
  coordinator.py     OwletCloudCoordinator / OwletAylaCoordinator
  config_flow.py     user / reauth / reconfigure / options flows
  sensor.py          live + cloud sensors (spec tables at the top)
  binary_sensor.py   connectivity, awake, base-station and alarm-mask binary sensors
  switch.py          base station on/off switch
  camera.py          camera entity: native live -> URL -> bridge -> clip fallback
  bridge.py          optional Owlet-To-Rtsp bridge client + live sensor coordinator
  statistics_backfill.py  recorder statistics backfill (env hourly/daily + sleep)
  button.py          "Prepare native runtime" diagnostic button (retry auto-prepare)
  native/            vendored native TUTK runtime (ha-owlet-cam v0.9.4, MIT):
                     helper downloader, APK/.owletcam extraction, ELF checks,
                     helper process runner, H.264 loopback MPEG-TS server,
                     runtime manager, camera KMS credentials adapter
  entity.py          device registry info
  diagnostics.py     redacted diagnostics
scripts/owlet_cli.py standalone probe
tests/               pytest suite (extract, api, aws, ayla, native, audio/alerts, HA integration, CLI)
```

Test notes:

* `requirements-dev.txt` pins `pytest-homeassistant-custom-component==0.13.375`
  which brings `homeassistant==2026.10.4`, `pytest` and `pytest-asyncio`, plus
  the camera platform's dependencies (`PyTurboJPEG`, `av`, `numpy`, `pillow`)
  that Home Assistant's `camera` / `stream` components import.
* `tests/test_aws.py` checks the SigV4 signer against the official AWS
  `get-vanilla` test-suite vector, and exercises STS / Kinesis Video against
  `aioclient_mock`. The camera test decodes a real tiny MP4 generated with
  PyAV into a JPEG snapshot.
* HTTP is mocked with Home Assistant's own `aioclient_mock` fixture
  (`pytest_homeassistant_custom_component.test_util.aiohttp`), so no network
  access and no extra mocking library are needed. The same suite also passes
  on the older Home Assistant 2025.1.4 / Python 3.12 test stack.
* `habluetooth` is pinned to `7.1.2` (the version Home Assistant 2026.10.4
  expects) because the test plugin's fixtures patch
  `habluetooth.util.recover_adapter`, which newer `habluetooth` releases
  removed.
* Entity ids in the tests (`sensor.owlet_emma_total_sleep`,
  `sensor.owlet_smart_sock_3_oxygen_saturation`, …) come from the device names
  in `tests/conftest.py`; adjust them if you rename the sample data.
* CI (`.github/workflows/tests.yml`) runs the suite on Python 3.14 on every
  push and pull request.

---

## Related projects

* [`lucasvollebergh/owlet`](https://github.com/lucasvollebergh/owlet) — the
  long-running, field-tested community "Owlet Smart Sock" integration (domain
  `owlet`, HACS). It is built purely on the Ayla side (Firebase → mini token →
  Ayla properties), supports Smart Sock 2/3 and Dream Sock, adds stale-data
  detection, repairs, a sleep-session tracker and the same base-station switch.
  It is the mature choice for live sock vitals; `owlet_connect` adds the Owlet
  v2 REST data (sleep reports, 7-night averages, predicted sleep window, sleep
  sessions, room environment and cry summaries) and broader live diagnostics.
  Both can run side by side (different domains), though each polls Ayla.
* [`ohlsont/ha-owlet-cam`](https://github.com/ohlsont/ha-owlet-cam) — HACS
  integration exposing Owlet cameras as native camera entities for **live**
  video (embedded TUTK mode or external bridge). The native streaming runtime in
  `owlet_connect/native/` is adapted from its MIT-licensed v0.9.4 code; the
  `helper-0.9.4` release mirrors its clean-room helper binaries and preparer.
  `owlet_connect` adds cloud sleep/health insights, camera environment history
  with statistics backfill, recorded clips and cry events.
* [`btoth525/Owlet-To-Rtsp`](https://github.com/btoth525/Owlet-To-Rtsp) —
  Docker bridge exposing an Owlet camera as RTSP/WebRTC/HLS plus live room
  sensors; supported directly via the optional bridge URL option.

---

## Provenance

Everything about the endpoints, payload field names, alarm bit masks, Ayla
application credentials and regional hosts comes from the decompiled Owlet
Android apps — Owlet Dream 3.56.1 (`com.owletcare.sleep`), Owlet Care 3.25.0
(`com.owletcare.owletcare`) and Owlet Care+ 3.32.0 (`com.owletcare.babysat`).
See [`docs/reverse-engineering-report.md`](docs/reverse-engineering-report.md)
for the full analysis (login flows, API catalogue, Ayla/MQTT, TUTK/Kinesis
Video camera stack, hard-coded credentials and security observations).
