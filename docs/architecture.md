# How it works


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
