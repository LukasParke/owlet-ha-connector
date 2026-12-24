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
  drives the ThroughTek libraries extracted locally from the pinned Owlet
  Dream Android bundle (verified against pinned SHA-256 hashes) and publishes
  live H.264 video with AAC audio to Home Assistant's camera/stream stack
  through a loopback MPEG-TS source owned by this integration. No manual
  preparation and no external bridge container are required.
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
| **Camera alerts** (deterministic live detection + cloud polling) | Home Assistant **binary sensors**: `Cry detected`, `Sound detected`, `Motion detected`, `Room comfort alert` — `off`/`on` with auto-clear and `recent_detections`. Sound/cry-like and room-comfort detections (temperature, humidity, brightness, noise) come from deterministic live detectors (enabled by default, ~2 s samples, tunable thresholds); motion and extra cry/sound events are merged from Owlet's event feed, recorded clips and cry report. Each alert also fires an `owlet_connect_alert` bus event. |
| **Comfort level** sensor (per camera profile) | Continuous room **comfort** rating from all camera environment data (live temperature, humidity, brightness and noise; cloud daily averages fill gaps): `Ideal`, good-but-off-ideal labels (`Cooler than ideal`, `Brighter than ideal`, `Louder than ideal`, …), or combined comfort issues (`Too hot`, `Too cold`, `Too humid`, `Too dry`, `Too bright`, `Too noisy`) with `rating` (`ideal`/`good`/`uncomfortable`), `issues`, `advisories`, per-metric statuses and ranges in your HA unit. **Safety is separate and temperature/humidity-only**: `safe` (`true`/`false`/`null`), `safety_status` (`safe`/`unsafe`/`unknown`), `safety_issues` and `safety_summary`; brightness/noise never affect safety. Sane defaults (safe/comfort limits 61–79 °F / 16–26 °C, 25–70 % RH, ≤50 lx, ≤50 dB; ideal 68–72 °F / 20–22 °C, 40–60 % RH, ≤10 lx, ≤45 dB) with optional overrides. |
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

Options (configurable later from the integration's **Configure** button, which opens menu pages for **General, polling & backfill**, **Native live video, audio & sensors**, and **Bridge, stream URL & bridge polling**; choose **Save & finish** to apply):

| Option | Default | Meaning |
|---|---|---|
| Enable live Sock telemetry (Ayla) | on | Toggle the live sock coordinator. |
| Enable camera clips (AWS Kinesis Video) | on | List recorded camera clips and expose the clip camera entity / sensors. Turn off to skip the clips API and AWS calls entirely. |
| Enable native live video streaming (embedded TUTK helper) | on | Use the embedded native runtime for live video/snapshots/live sensors (runtime is prepared automatically). |
| Enable native live stream audio (AAC-LC) | on | Incoming camera audio (AAC-LC, 8 kHz mono) in the native live stream and the audio-only stream. Turn off for video-only streaming. Existing v1 entries are migrated to on. |
| Enable native live room sensors | on | Expose the helper's live room sensors while the native stream is active. |
| Live detections (Alerts & live detections page) | on | Deterministic Sound/Cry-like/Room-comfort alerts from live room noise, temperature, humidity and brightness, with tunable sound threshold (50 dB default), safe comfort ranges (61–79 °F / 16–26 °C, 25–70 % RH, ≤50 lx) and ideal sleep guidance (68–72 °F / 20–22 °C, 40–60 % RH). Temperature fields follow Home Assistant's °F/°C unit. |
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

### Documentation

* [Native live streaming, audio & runtime acquisition](docs/native-runtime.md)
* [Entities, alert sensors & native Home Assistant presentation](docs/entities.md)
* [Architecture: cloud APIs, Ayla, clips & backfill](docs/architecture.md)
* [Troubleshooting & limitations](docs/troubleshooting.md)
* [Changelog](CHANGELOG.md)
* [Reverse-engineering report](docs/reverse-engineering-report.md)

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
pytest                                 # 245 tests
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
  sensor.py          live + cloud sensor entities
  sensor_specs.py    declarative sensor specs (units, classes, precision, attributes)
  binary_sensor.py   sock/cloud/detection binary sensors (alerts with auto-clear)
  alerts.py          camera alert coordinator (live detections + cloud events)
  comfort.py         deterministic decoupled comfort rating + safety evaluation
  live_detection.py  deterministic live noise/cry-heuristic/room-comfort detectors
  audio.py           authenticated audio-only HTTP proxy for native camera audio
  media_source.py    "Owlet Connect" audio-only media source
  switch.py          base station on/off switch
  camera.py          camera entity: native live -> URL -> bridge -> clip fallback
  bridge.py          optional Owlet-To-Rtsp bridge client + live sensor coordinator
  statistics_backfill.py  recorder statistics backfill (env hourly/daily + sleep)
  button.py          "Prepare native runtime" diagnostic button (retry auto-prepare)
  native/            vendored native TUTK runtime (ha-owlet-cam v0.9.4, MIT):
                     helper downloader, APK/.owletcam extraction, ELF checks,
                     helper process runner, H.264/AAC loopback MPEG-TS server,
                     runtime manager, camera KMS credentials adapter; see
                     native/README.md for local adaptations
  entity.py          device registry info
  entity_cleanup.py  shared entity-registry reconciliation helper
  diagnostics.py     redacted diagnostics
scripts/owlet_cli.py standalone probe
tests/               pytest suite (extract, specs, detectors, api, aws, ayla, native
                     runtime, audio, alerts, live detections, comfort/safety evaluation, split HA integration domains, CLI); 262 tests
docs/                entities, architecture, native runtime, troubleshooting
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
* CI (`.github/workflows/tests.yml`) runs the suite with coverage on both
  stacks (HA 2026.10 / Python 3.14 via `requirements-dev.txt`, plus a legacy
  HA 2025.1 / Python 3.12 compatibility job with its top-level pins inline in
  the workflow) and `ruff check` on every push and pull request. Coverage must
  stay above 75% (currently ~80%). Run Ruff locally with
  `ruff check custom_components tests scripts`.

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
