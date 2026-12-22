# Owlet Connect — Home Assistant connector

An unofficial Home Assistant custom integration for **Owlet** baby-monitoring
accounts (Owlet Dream Sock / SmartSock, plus the room-environment and cry
summaries produced by an Owlet camera).

It talks to the same cloud APIs as the Owlet Android apps, as recovered by
static reverse engineering (see [`docs/reverse-engineering-report.md`](docs/reverse-engineering-report.md)):

* **Firebase Authentication + Owlet REST API** — profiles, sleep insights,
  sleep sessions, predicted sleep window, room temperature / humidity / noise
  summaries and cry report.
* **Ayla Networks cloud** — the sock's live `REAL_TIME_VITALS` telemetry
  (oxygen saturation, heart rate, skin temperature, perfusion index, battery,
  sleep state, body position, alarm flags).

> **Disclaimer** — this is not affiliated with or endorsed by Owlet Baby Care.
> Owlet's mobile API is private and undocumented; endpoints, payloads or
> embedded application credentials can change at any time and break the
> integration. Use at your own risk. It is **read-only**: it never sends
> commands to a sock or changes anything on your account.

---

## Features

| Source | Data |
|---|---|
| Owlet cloud (REST, default every 15 min) | Sleep grade, total sleep, night wakings, longest stretch, deep/light/awake durations, 7-night sleep averages, sock wearing score, pulse-rate & oxygen weekly averages, room temperature / humidity / noise (with conditions and weekly stats), cry events & cry report, predicted sleep window, last sleep session start/end/duration/type, "sleep in progress" |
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

Options (configurable later from the integration's **Configure** button):

| Option | Default | Meaning |
|---|---|---|
| Enable live Sock telemetry (Ayla) | on | Toggle the live sock coordinator. |
| Live telemetry interval | `30` s | Poll interval for Ayla (`REAL_TIME_VITALS`). |
| Cloud summary interval | `900` s | Poll interval for Owlet REST (insights, sleep window, sleep sessions). |

### Regions

| Region | REST host | Firebase project key | Ayla hosts | Ayla app identity |
|---|---|---|---|---|
| `prod` | `accounts.owletdata.com` | `AIzaSyDlfp3…Aws` (`owletcare-prod`) | `*-field-1a2039d9.aylanetworks.com` | `owlet-dream-app-Qg-id` |
| `eu` | `accounts.eu.owletdata.com` | `AIzaSyDm6Eh…` (`owletcare-prod-eu`) | `*-field-eu-1a2039d9.aylanetworks.com` | `OwletCare-Android-EU-fw-id` |
| `staging` | `accounts.staging.owletdata.com` | `AIzaSyBL5_z…` (`owletcare-staging`) | `*-dev-1a2039d9.aylanetworks.com` | `sso-staging-5A-id` |
| `dev` | `accounts.dev.owletdata.com` | `AIzaSyAkicS…` (`owletcare-dev`) | `*-dev-1a2039d9.aylanetworks.com` | `owlet-dream-app-pg-id` |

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
Owlet REST call. Every Owlet account id equals the Firebase UID.

### 2. Owlet cloud REST (per profile)

```
GET https://accounts{env}.owletdata.com/v2/accounts/{uid}
GET https://accounts{env}.owletdata.com/v2/accounts/{uid}/profiles
GET https://accounts{env}.owletdata.com/v2/accounts/{uid}/services
GET https://accounts{env}.owletdata.com/v2/accounts/{uid}/devices
GET https://accounts{env}.owletdata.com/v2/accounts/{uid}/profiles/{pid}/insights
      ?timeZone=<HA time zone>
      &morningReportStartDate=<today-7d>&morningReportEndDate=<today>
      &temperatureUnit=F|C
      &healthSummary=true&morningReports=true&cameraSummary=true
      &morningReportDates=true&sleepSummary=true&cryReports=true
GET https://accounts{env}.owletdata.com/v1/accounts/{uid}/profiles/{pid}/sleep-sessions
      ?timeZone=...&startDate=<today-2d>&endDate=<today>
GET https://accounts{env}.owletdata.com/v2/accounts/{uid}/profiles/{pid}/sleep-window
```

`insights` returns `healthSummary`, `morningReports` (latest night's sleep
report), `sleepSummary` (7-night aggregates), `cameraSummary` (room
temperature/humidity/noise) and `cryReport`. Optional endpoints tolerate `404`
(e.g. no sleep-window prediction yet). The first 4 requests and one insight
request per profile are made on every cloud refresh.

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

The **Base station** switch posts
`BASE_STATION_ON_CMD` with `{"ts": <unix seconds>, "val": "true"|"false"}`
(the same payload the Owlet app sends). If the primary Ayla app identity is
rejected by `token_sign_in`, the Owlet Care app identity is tried as a
fallback.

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
* **Room environment** (only if the account has a camera summary) — `Room
  temperature` (native unit follows the API's `temperatureUnit`, HA converts
  to your unit system; attributes `condition`, `weekly_min`, `weekly_max`,
  `weekly_average`, `trend`, `insight`), `Room humidity` (%), `Room noise`
  (dB); disabled: `Room environment insight`.
* **Cry report** (only if present) — `Cry events`, `Cry night quality grade`;
  disabled: `Cry night quality`, `Cry quiet time`, `Cry insight title`,
  `Cry insight`.
* **Predicted sleep window** (only if present) — `Predicted sleep window
  start`, `Predicted sleep window end` (text, e.g. `19:45:00`).
* **Sleep sessions** (only if present) — `Last sleep start` (timestamp),
  `Last sleep end` (timestamp), `Last sleep duration` (min), `Last sleep
  type`; disabled: `Sleep (latest day)`, `Sleep sessions (latest day)`,
  `Last sleep origin`.
* **Binary sensor** — `Sleep in progress` (device class `running`).

> Cloud entities are created on demand: when a new profile or a new data group
> (camera environment, cry report, sleep window, sleep sessions) first appears
> in a poll, the corresponding entities are added automatically without a
> reload. Socks discovered by Ayla are added the same way.

---

## Limitations & notes

* **Unofficial / private API.** Request shapes were reconstructed from the
  Android apps and verified against mocked responses, not against a live
  account. If Owlet changes a payload shape, affected sensors simply show
  `unknown` (the CLI script below helps diagnose this).
* **Only one control: the base station switch.** No alert pause, threshold or
  other settings writes are exposed (the Ayla client has an
  `async_write_property` helper if you want to build more).
* **No camera / video entity.** Live TUTK P2P video and AWS Kinesis Video
  clips are not implemented. The cloud `cameraSummary` / `cryReport` summaries
  (room temperature, humidity, noise, cry events) are included when the
  account has a camera assigned to the profile. For an actual camera entity
  see the community project [`ohlsont/ha-owlet-cam`](https://github.com/ohlsont/ha-owlet-cam).
* **Thermometer BLE sync** is not implemented.
* **Environment sensors need `cameraSummary`.** They only appear when the
  profile's `insights` response contains a `cameraSummary` block (i.e. an
  Owlet camera is linked to that child profile). If room temperature/humidity/
  noise stay missing, download diagnostics and check the profile's `groups`.
* **Body position** is decoded from the app's enum order; the raw numeric
  state is exposed and the label is an attribute. Sleep state codes (`0/1/8/15`)
  follow the Owlet sleep graph states.
* **Profile ids** come from the resource-style `name` field of the v2 profile
  payload (`accounts/{accountKey}/profiles/{profileId}`), as the app does.
* **Rate limits.** The defaults (30 s live, 15 min cloud) are conservative.
  Two API calls per sock every 30 s plus about 5–8 calls per profile every
  15 min. Increase the intervals in the options if you hit throttling.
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
```

It prints the account id, every profile's flattened cloud metrics, the
services list and (unless `--no-ayla`) the Ayla devices with their live
vitals. `--dump` writes the raw JSON payloads (contains personal data — treat
it like a password).

You can also use it to verify the endpoint shapes after an Owlet app update:
if a metric becomes `None`, compare the raw dump with the key names in
`extract.py`.

---

## Diagnostics

**Settings → Devices & services → Owlet Connect → ⋮ → Download diagnostics**
returns a JSON document with the redacted entry data/options, each profile's
group list and flattened metrics, the service list, and (if Ayla is enabled)
each sock's device info and live metrics.

---

## Development & tests

Requires Python 3.14+ (Home Assistant 2026.x); the integration itself supports
Home Assistant 2025.1 and newer.

```bash
python3.14 -m venv .venv
. .venv/bin/activate
pip install -r requirements-dev.txt   # Home Assistant 2026.10 test stack
pytest                                 # 52 tests
```

Layout:

```
custom_components/owlet_connect/
  __init__.py        entry setup/unload, hub device, platforms
  api.py             Firebase Identity Toolkit + Owlet REST client (aiohttp only)
  ayla.py            Ayla mini-token exchange + devices/properties client
  extract.py         pure-python payload → metric extraction
  coordinator.py     OwletCloudCoordinator / OwletAylaCoordinator
  config_flow.py     user / reauth / options flows
  sensor.py          live + cloud sensors (spec tables at the top)
  binary_sensor.py   connectivity, awake, base-station and alarm-mask binary sensors
  switch.py          base station on/off switch
  entity.py          device registry info
  diagnostics.py     redacted diagnostics
scripts/owlet_cli.py standalone probe
tests/               pytest suite (extract, api, ayla, HA integration, CLI)
```

Test notes:

* `requirements-dev.txt` pins `pytest-homeassistant-custom-component==0.13.375`
  which brings `homeassistant==2026.10.4`, `pytest` and `pytest-asyncio`.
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
  integration exposing Owlet cameras as native camera entities (pre-release;
  embedded TUTK mode or an external bridge).

---

## Provenance

Everything about the endpoints, payload field names, alarm bit masks, Ayla
application credentials and regional hosts comes from the decompiled Owlet
Android apps — Owlet Dream 3.56.1 (`com.owletcare.sleep`), Owlet Care 3.25.0
(`com.owletcare.owletcare`) and Owlet Care+ 3.32.0 (`com.owletcare.babysat`).
See [`docs/reverse-engineering-report.md`](docs/reverse-engineering-report.md)
for the full analysis (login flows, API catalogue, Ayla/MQTT, TUTK/Kinesis
Video camera stack, hard-coded credentials and security observations).
