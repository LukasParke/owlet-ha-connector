# Entities & presentation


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
`native_stream_*`, `stream_mode`, clip metadata, `audio_stream_url` (a
24-hour signed URL for the audio-only stream when the runtime is ready) and
`live_environment` (latest live temperature, humidity, noise, brightness and
Wi-Fi signal while the native stream is active).

### Camera alerts (`binary_sensor.owlet_<name>_…`)

For every profile with a camera, four **binary sensors** expose clear
`off`/`on` detections for dashboards, automations and notifications (no
`unknown` state):

| Entity | Alert types (`alert_type` attribute) | Typical source |
|---|---|---|
| `Cry detected` | `crying` | Local sustained loud-noise heuristic; cloud cry report/clips |
| `Sound detected` | `sound` | Local live room-noise spike; cloud events/clips |
| `Motion detected` | `motion` | Owlet cloud events/clips |
| `Room comfort alert` | `temperature_high`, `temperature_low`, `humidity_high`, `humidity_low`, `illuminance_high`, `room_comfort` | Local live temperature/humidity/brightness thresholds; cloud events |

The sensors are `off` normally and switch to `on` when a new detection arrives,
auto-clearing after a short hold (90 s for cry, 60 s for sound/motion, 5 min
for room comfort; a new alert extends the hold). Each entity keeps a
`recent_detections` attribute (last 10 detections with timestamps/details) so
repeated alerts remain visible even when they occur within one hold window.
Each new alert also fires an `owlet_connect_alert` bus event with `entry_id`,
`profile_id`, `alert_type`, `source` (`camera_live_stream` for local
detections, `owlet_cloud` for cloud sources) and the detection attributes
(`owlet_event_type`, `started_at`, `notes`, `level_db`, `baseline_db`,
`threshold_db`, `temperature`, `humidity`, `illuminance`, `event_name`, `clip_stream`, …).
Example automation:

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

#### Deterministic local detections (bypasses Owlet detection)

While the native stream/sensors are active the helper reports live room noise
(dB, ~every 2 s), temperature, humidity and brightness. When **Live detections**
is enabled (default), the integration runs deterministic detectors on that
telemetry independently of Owlet's cloud detection:

* **Sound detected (`live_noise`)** — a slowly adapting noise floor is tracked
  from quiet samples; a sample is loud when it reaches
  `max(sound_threshold_db, baseline + 12 dB)` (default threshold 50 dB). Each
  loud episode emits one `sound` detection with `level_db`, `baseline_db`,
  `threshold_db`. Re-arms after 20 s without loud samples.
* **Cry detected (`live_noise` heuristic)** — sustained loud noise: at least
  **3 loud samples within 60 s** emits one `crying` detection (attributes
  `peaks`, `window_seconds`) and stays active while loud bursts continue
  (re-arms after 60 s quiet). This is intentionally a deterministic acoustic
  heuristic, not an AI cry classifier — tune `sound_threshold_db` in
  **Options → Alerts & live detections**.
* **Room comfort alert (`live_environment`)** — live temperature, humidity or
  brightness three consecutive samples outside the configured safe thresholds
  (defaults 61–79 °F / 16–26 °C, 25–70 % RH, ≤50 lx), with hysteresis to avoid
  flapping. Emits
  `temperature_high`/`temperature_low`/`humidity_high`/`humidity_low`/`illuminance_high`
  with the measured value and limits; re-arms when conditions return to range.
* **Motion detected** still comes from Owlet's cloud events/clips (there is no
  local video motion detector).

Local detections are emitted immediately (no `alert_interval` delay) and
recorded in diagnostics under `alerts.live_detection`
(`profiles.<id>.sensors`, `.noise` state including `peak_level_db`,
`loud_samples`, `last_loud_at`, `.environment` state, baseline and thresholds).

#### Comfort level rating (`sensor.owlet_<name>_comfort_level`)

Every camera profile with environment data gets a **Comfort level** sensor that
combines live temperature, humidity, brightness and noise with cloud daily
averages as fallback (live values win per metric). **Comfort and safety are
evaluated independently:**

**Comfort** uses all four environmental metrics (ideal sleep guidance:
68–72 °F / 20–22 °C, 40–60 % RH, ≤10 lx, ≤45 dB; comfort limits: 61–79 °F /
16–26 °C, 25–70 % RH, ≤50 lx, ≤50 dB):

* `Ideal` — temperature and humidity measured and within the ideal sleep
  guidance, and every other measured metric within its ideal guidance.
* Labels naming what is off ideal, combined with `, ` when several apply:
  `Cooler than ideal`, `Warmer than ideal`, `Drier than ideal`,
  `More humid than ideal`, `Brighter than ideal`, `Louder than ideal` (mild
  deviations — `rating` is `good`), or `Too hot`, `Too cold`, `Too humid`,
  `Too dry`, `Too bright`, `Too noisy` (outside the comfort limits — `rating`
  is `uncomfortable`). Missing core readings without deviations show `Good`.
* Attributes: `rating` (`ideal`/`good`/`uncomfortable`), `issues` and
  `issue_labels` (comfort-limit excursions, including too bright/noisy),
  `advisories` (milder out-of-ideal deviations), `summary`, per-metric
  statuses (`temperature_status`, `humidity_status`, `brightness_status`,
  `noise_status`), readings (`temperature`, `temperature_c`, `temperature_f`,
  `temperature_unit`, `humidity`, `brightness_lx`, `noise_db`,
  `wifi_signal_dbm`), ideal/safe ranges and limits, `source`
  (`camera_live_stream` or `owlet_cloud`) and `updated`.

**Safety** is a separate, temperature/humidity-only evaluation against the safe
limits (61–79 °F / 16–26 °C, 25–70 % RH). It never depends on the comfort state
or rating, and brightness/noise never affect it:

* `safe`: `true` when measured temperature/humidity are within the safe
  limits, `false` when either is outside them, `null` when neither has been
  measured yet.
* `safety_status`: `safe` / `unsafe` / `unknown`.
* `safety_issues` / `safety_issue_labels`: `too_hot`, `too_cold`, `too_humid`,
  `too_dry` and their labels.
* `safety_summary`: human-readable explanation with the limits/readings.

So a bright or noisy room (lights on, baby crying) can be `uncomfortable` for
comfort while still `safe`; temperature/humidity outside the safe limits make
safety `unsafe`. The separate `Room comfort alert` binary sensor still fires
`illuminance_high` when brightness crosses the comfort brightness limit.

Thresholds are editable on the **Alerts & live detections** options page.
Temperature fields follow Home Assistant's configured unit (°F or °C) while
values are stored canonically in °C; defaults are 61–79 °F (16–26 °C)
safe/comfort limits, 68–72 °F (20–22 °C) ideal, 25–70 % RH safe/comfort
limits, 40–60 % RH ideal, 50 lx comfort brightness (10 lx ideal) and the live
sound threshold (50 dB comfort noise limit, 45 dB ideal).

#### Owlet cloud sources (still merged as fallback)

* Owlet's account events feed (`GET v2/accounts/{accountId}/events`) polled
  every `alert_interval` seconds (default 30 s). The request probes filter
  shapes in order: full camera event-type filter, **time-only filter** (all
  event types in the window, filtered client-side), core sound/motion, then
  unfiltered. A filter accepted by the API but returning **zero events** is
  not treated as working (live accounts accept the time-only filter yet return
  nothing); probing continues until a mode actually returns events, and that
  mode becomes sticky for later polls. Filter shapes rejected with an API error
  are skipped on subsequent polls (retried when all modes fail). Event kinds
  are classified from exact type names and, for camera events, from
  substrings/notes as a fallback.
* Recorded-clip events (`cry`/`sound`/`motion`) already fetched by the cloud
  coordinator, when clips exist.
* Cry-report events (Cry Detection) from `insights.cryReport`, when the report
  contains events.

Events already present when Home Assistant starts are recorded as seen without
firing. Cloud events and local detections are deduplicated by name/start time
where applicable.

> Owlet's own push notifications are delivered through Firebase Cloud
> Messaging, which Home Assistant cannot receive directly; the integration
> polls cloud sources and combines them with the deterministic live detectors
> above. Diagnostics (`alerts.events_status`, `events_filter_mode`,
> `events_error`, `events_count`, `events_event_types`, `events_sample`,
> `events_matched`, `events_new`, `clips_events_seen`, `report_events_seen`,
> `live_detection`, `recent_alerts`) show exactly what each source returned.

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
  * `Room environment insight` (Owlet's written environment summary).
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

## Alarm & camera alert presentation

See also [troubleshooting.md](troubleshooting.md) for source limitations.
