# Owlet Android Apps — Reverse-Engineering Report

**Scope:** `com.owletcare.sleep` (Owlet Dream 3.56.1), `com.owletcare.owletcare` (Owlet Care 3.25.0), `com.owletcare.babysat` (Owlet Care+ 3.32.0)
**Method:** static analysis only — JADX 1.5.7 + apktool 3.0.3 (smali) + string extraction.
**Artifact references:** This report was produced during a local static-analysis
session. File references such as `work/jadx-dream/sources/...`,
`work/apk-dream/smali.../...`, `work/dream-api-full.txt` refer to the local
decompilation workspace (JADX / apktool output, not distributed in this
repository). Class and method names, endpoints, JSON field names and constants
quoted in the text are the findings; the paths are cited only for provenance.

> This document describes how the Owlet Android apps talk to Owlet's backend, Ayla Networks IoT cloud, TUTK P2P camera SDK, and AWS Kinesis Video. It was produced for interoperability/security research from publicly available APK/XAPK packages. Endpoints, headers, credentials and constants are reproduced as observed in the binaries.

---

## 1. Packages analysed

| App | Package | Version | versionCode | minSdk / target | Application class | APK/XAPK |
|---|---|---|---|---|---|---|
| Owlet Dream | `com.owletcare.sleep` | 3.56.1 | 70672 | 32 / 36 | `com.owletcare.owletcare.OwletCareApp` | `apps/owlet-dream-3.56.1.xapk` (base + `config.arm64_v8a`, `config.en`, `config.mdpi`) |
| Owlet Care | `com.owletcare.owletcare` | 3.25.0 | 57179 | 24 / 35 | `com.owletcare.owletcare.OwletCareApp` | `apps/owlet-care-3.25.0.xapk` (base + splits) |
| Owlet Care+ | `com.owletcare.babysat` | 3.32.0 | 60043 | 24 / 35 | `com.owletcare.owletcare.OwletCareApp` | `apps/owlet-care-plus-3.32.0.apk` |

SHA-256 (downloads):
- Dream XAPK: `af58f61c74272eaf015ba8e5f84fdf792b5646d7a9d01e52890a32c75fe9e964`
- Care XAPK: `a2e36c6e15310cc5b0d3e8c064023779c7660c5677f953093e561ca4803fbb7c`
- Care+ APK: `b003b640854afb9ccd980b63d5f936220be911ea3ac94274ae08c42ac4931776`

Key lineage observations:
- All three apps share the Java namespace `com.owletcare.owletcare` and the same `OwletCareApp` application class; Care and Care+ share the Resource/Activity layout (`MainActivity`, `title_activity_sign_in`), while Dream is a much newer rewrite with Compose UI.
- **Dream and Care+ use the same Ayla/SSO app identities** (`owlet-dream-app-*`, `OwletCare-Android-EU-*`); Care uses the older `android-sso-*` / `sso-prod-3g-id` identities. See §3.
- Dream and Care ship TUTK native libraries; Care additionally ships `libKinesisVideoProducerJNI.so`; **Care+ has no native `.so` at all** (its camera/streaming features are therefore not functional or are cloud-only in that build).
- User-agent app names (`res/values/strings.xml`): `OwletDream`, `OwletCare`, `OwletCarePlus` (`user_agent_app_name`).

### 1.1 Manifest highlights (Dream)
- `usesCleartextTraffic=true`, `networkSecurityConfig` only permits cleartext to `192.168.0.1` (Ayla SoftAP setup AP).
- Deep links: `https://mobile.owletcare.com/...` and custom scheme `owletcare://` (e.g. `owletcare://home/liveSleep/` used for Live Activity / PiP resume).
- Components of interest: `BackgroundAudioService`, `GlobalVideoMaximizedActivity`, `VideoMaximizedActivity`, `SleepLiveActivityReceiver`, `ThermometerReadingService` (foreground service `connectedDevice`), `MockSockDataActivity`, `info.mqtt.android.service.MqttService`, WorkManager, Braze, RevenueCat, Sentry, Firebase (`FirebaseMessagingService`). `MainActivity` declares `supportsPictureInPicture=true`.
- Permissions include 24 (Care) / 26 (Care+); Bluetooth LE, camera, microphone, notifications, foreground service (`connectedDevice`, media playback), location, network.

---

## 2. Architecture overview

The apps are layered on four independent backend systems:

```
┌──────────────────────────────────────────────────────────────────────┐
│  Android app (single process, Redux-like StoreMapper + Kodein DI)    │
│                                                                      │
│  Firebase Auth (email/pw, Google, Apple) ──► Firebase ID token       │
│        │                                                             │
│        ├─► Owlet "v2" REST (Retrofit/OkHttp, Bearer ID token)        │
│        │      accounts{env}.owletdata.com  (accounts, profiles,      │
│        │      services, events, clips, tracks/devices, insights,     │
│        │      consent, sleep sessions/window, LLM morning report…)   │
│        │      + vital-data / sleep-data / app-device-registration /  │
│        │        trigger-wrapper / camera-kms / firmware / data-label │
│        │                                                             │
│        ├─► Owlet SSO mini-token ─► Ayla Networks cloud              │
│        │      (Ayla Android SDK bundled: com.aylanetworks.aylasdk)   │
│        │      • REST  apiv1/devices.json, apiv1/dsns/.../datapoints  │
│        │      • DSS v2 over MQTT/TLS 8883 (AylaDSManagerV2)          │
│        │                                                             │
│        ├─► AWS STS AssumeRoleWithWebIdentity (web identity = Firebase│
│        │      ID token) ─► temporary AWS creds ─► Kinesis Video      │
│        │      • KVS Archived Media (GetClip / GetHLSStreamingSession)│
│        │      • Care/Care+ bundle KVS Producer JNI + Java SDK v1     │
│        │                                                             │
│        └─► Firebase RTDB / Firestore (user, device & profile data)   │
│                                                                      │
│  Camera SDK (TUTK P2P: IOTCAPIs/AVAPIs/RDTAPIs/P2PTunnelAPIs)        │
│      UID + authKey ─► P2P session ─► AV channel(s) ─► IOCtrl JSON    │
│      (live video/audio, 2-way audio, camera settings, temp/humidity/ │
│       noise telemetry, notifications, OTA, cry detection)            │
│  AWS Kinesis Video (control plane) ─► clip playback/download         │
└──────────────────────────────────────────────────────────────────────┘
```

- **State management:** all three apps use a Redux-style architecture (Kotlin `StoreMapper`, `vel` store, actions/middleware) generated from a single source; obfuscation renames classes but the package `com.owletcare.*` remains mostly intact in Dream, while Care/Care+ have many obfuscated packages (`g2`, `x1`, `e2`, `i1`, `k2`, `q1`, …).
- **Networking:** Owlet REST uses a thin hand-rolled networker (`sbf` in Dream, `e2.p` in Care) for dynamic URLs plus Retrofit-style interfaces generated with annotation classes `ym9`=GET, `kcg`=POST, `fcg`=PATCH, `aa6`=DELETE, `flg`=Path, `g62`=Body, `rsh`=Query, `u2k`=skip-auth, and `nbc`=JSON field name (Moshi). Care uses the public `retrofit2.http.*` annotations with `@q` for skip-auth.
- **User-Agent:** `h/h`/`h/h` interceptor sets a custom UA (`user_agent_app_name` + version).
- **Auth interceptor:** adds `Authorization: Bearer <Firebase ID token>` (token from `FirebaseAuthTokenProvider`, refresh via `h/c`), `Accept-Language` (`h/a`), logging/body capture (`h/g`), retry/delay (`h/e`), and error mapping (`h/d`).

---

## 3. Environments, endpoints and embedded configuration

### 3.1 Owlet environment enum
Both `w78` (Dream) and `x1.y` (Care/Care+) define the same environment model, with `getEndpoint()` producing the DNS suffix:

| Enum | named | endpoint suffix | Example host |
|---|---|---|---|
| `Unknown` | `""` | `.unknown` | `accounts.unknown.owletdata.com` |
| `NotSet` | `""` | `.notset` | `accounts.notset.owletdata.com` |
| `Dev` | `dev` | `.dev` | `accounts.dev.owletdata.com` |
| `Staging` | `stage` | `.staging` | `accounts.staging.owletdata.com` |
| `Prod` | `prod` | `""` (none) | `accounts.owletdata.com` |
| `Europe` | `europe` | `.eu` | `accounts.eu.owletdata.com` |

Dream `w78` endpoint mapping (`work/jadx-dream/sources/defpackage/w78.java`), Care `x1.y` (`work/jadx-care/sources/x1/y.java`). 

### 3.2 Owlet host matrix (observed string templates)

| Service | Template | Where |
|---|---|---|
| Accounts / v2 REST | `https://accounts{env}.owletdata.com/` | `x78.java`, `hck.java`, `x1/q.java`, all Retrofit interfaces |
| Vital history | `https://vital-data{env}.owletdata.com/v1/accounts/{accountKey}/profiles/{id}/vitals?startTime={s}&endTime={e}&resolution=600&version={v}` | `hck.java` |
| Vital availability dates | `https://vital-data{env}.owletdata.com/v1/accounts/{accountKey}/profiles/{id}/dates?startDate={yyyy-MM-dd}&endDate={}&timeZone={}&version={}` | `ckk.smali` |
| Sleep history | `https://sleep-data{env}.owletdata.com/v1/accounts/{accountKey}/profiles/{id}/sleep?startTime={s}&endTime={e}&timeZone={tz}&version={v}&returnBodyPositions=true` | `hck.java` |
| Device registration | `https://app-device-registration{env}.owletdata.com/{sock|camera}/{dsn}` (`POST`, body `{"env": "<env-string>"}`); purge: `POST …/{sock|camera}/{dsn}?purge=true` | `x50.java`, `b07.java` |
| Ayla SSO mini-token | `https://ayla-sso{env}.owletdata.com/mini/` | `t81.java`, `q0.java` |
| Camera KMS | `https://camera-kms{env}.owletdata.com/kms/` (POST `{device_serial_number}`), `…/kms/{dsn}` (GET) | `k23.java` |
| Camera firmware | `https://firmware{env}.owletdata.com/updates/camera/{dsn}/latest/?version={v}`; `…/{dsn}/status/` (POST `{status, version}`) | `k23.java` |
| Push triggers | `https://trigger-wrapper{env}.owletdata.com/notifications/{dsn}/triggers/`, `…/trigger_apps/` | `PushNotificationNetworker.java` |
| Notifications v1 (clients) | `https://accounts{env}.owletdata.com/v1/clients/{clientId}`, `…/v1/accounts/{accountId}/services/{serviceId}/clients/{clientId}` | `PushNotificationNetworker.java`, `PushNotificationNetworker.smali` |
| Data label | `https://data-label{env}.owletdata.com/v1/form?profileId={id}&token={…}` | `oh4.java` |
| User mapper (smart sock migration) | `https://user-mapper{env}.owletdata.com/suid/{serviceUserKey}` (POST `{"dsn": "..."}` → `{dsn, suid, history_id}`) | `k2/e.java` |
| Devices public | `https://devices-public{env}.owletdata.com/` | Retrofit instance built in `x78.java` (concrete paths not resolved in decompile) |
| ELK logging | `https://logs.owletdata.com/v1/index/mobile` | `u08.smali` |
| CDN / content | `https://cdn.owletdata.com`, `content.owletcare.com` | constants |
| Firebase Remote Config | `integrations{env}.owletdata.com` (dev/eu/prod) | `FirebaseRemoteConfigManager$Companion` |

Note the `env` endpoint quirk: the app uses `.staging` for the REST host, while Ayla config selects staging via `stage`. `w78.getEndpoint()` returns `.staging` (Dream & Care), the `getNamed()` returns `stage`.

### 3.3 Firebase configuration (embedded)

| Environment | Firebase project | API key | Android app id | RTDB | Storage bucket |
|---|---|---|---|---|---|
| Prod (Dream) | `owletcare-prod` | `AIzaSyDlfp3urNTbyhCtHOCxZBOjHQf4WuN_Aws` | `1:561089101102:android:7703b1c03673b7a486cebf` | `https://owletcare-prod.firebaseio.com` | `owletcare-prod.appspot.com` |
| Prod (Care) | `owletcare-prod` | `AIzaSyCsDZ8kWxQuLJAMVnmEhKayH1TSxKXfGA` | `1:561089101102:android:f1145b652faa5f4a` | same | same |
| Prod (Care+) | `owletcare-prod` | `AIzaSyDlfp3urNTbyhCtHOCxZBOjHQf4WuN_Aws` | `1:561089101102:android:86dd89a62c5126f286cebf` | same | same |
| Dev | `owletcare-dev` | `AIzaSyAkicSeKouE_Yuq6gS9HxO5WiX9pwLENjw` | `1:704296504428:android:5637c3db896d0c56` | `https://owletcare-dev.firebaseio.com` | `owletcare-dev.appspot.com` |
| Staging | `owletcare-staging` | `AIzaSyBL5_z7YazZJ7DqPFstG2ufY0wRoKEHMrk` | n/a | `https://owletcare-staging.firebaseio.com` | `owletcare-staging.appspot.com` |
| Prod-EU | `owletcare-prod-eu` | `AIzaSyDm6EhV70wudwN3iOSq3vTjtsdGjdFLuuM` | n/a | `https://owletcare-prod-eu.firebaseio.com` | `owletcare-prod-eu.appspot.com` |

- Sender id `561089101102`; `google_app_id` / `gcm_defaultSenderId` in `res/values/strings.xml`.
- Multi-environment options are built in code (`g0/t.java` Care; `ozf` in Dream; `smali_classes3/ozf.smali`).
- Firebase Auth HTTP endpoints are the standard Google Identity Toolkit / Secure Token endpoints called by the Firebase SDK (`identitytoolkit.googleapis.com/v1/accounts:*`, `securetoken.googleapis.com/v1/token`) using the per-environment API key. The code itself calls `FirebaseAuth.signInWithEmailAndPassword`, `createUserWithEmailAndPassword`, `sendEmailVerification`, `GoogleAuthProvider`, `AppleAuthProvider` (via `OwletAuth`, `OwletFirebaseAuth`).

### 3.4 Ayla app identities (hard-coded in binary)

**Dream & Care+** — config constructed in `OwletCareApp.java` / `q1/c.smali` (Care) and `m5/j.smali` + `h.smali` (Care+); env/endpoint config in `t81.java` (Dream) and `j1$b.smali` (Care+):

| ServiceType | ServiceLocation | Name | appId | appSecret |
|---|---|---|---|---|
| Development | US | US Development Ayla and Development Firebase | `owlet-dream-app-pg-id` | `owlet-dream-app-SG90w4rdAZYtndTtTpCWJbVPkGA` |
| Development | US | US Development Ayla and Staging Firebase | `sso-staging-5A-id` | `sso-staging-YYP9ZgpJPzIzY-Abai7u9lMiMKY` |
| Development | US | US Development Ayla and Production Firebase | `sso-beta-Iw-id` | `sso-beta-oqu2V_-gOPyGpo5iasGqUw7QzgQ` |
| Field (US) | US | US Field Ayla and Staging Firebase | `owlet-dream-app-NA-id` | `owlet-dream-app-NF1Hc2-YSOVvgLFqK5zLZpQzLKU` |
| Field | US | US Field Ayla and Production Firebase | `owlet-dream-app-Qg-id` | `owlet-dream-app-EoSrt1LxspaBFtRZs4OEMhG148Q` |
| Field | Europe | EU Field Ayla and EU Firebase | `OwletCare-Android-EU-fw-id` | `OwletCare-Android-EU-JKupMPBoj_Npce_9a95Pc8Qo0Mw` |

**Care** (`android-sso-*`, built in `smali_classes5/q1/c.smali`):

| ServiceType | ServiceLocation | appId | appSecret |
|---|---|---|---|
| Development | US (Dev Firebase) | `android-sso-dg-id` | `android-sso-iliOXjaTaBAQRjzhAdpfUBHHHTY` |
| Development | US (Staging Firebase) | `sso-staging-5A-id` | `sso-staging-YYP9ZgpJPzIzY-Abai7u9lMiMKY` |
| Development | US (Prod Firebase) | `sso-beta-Iw-id` | `sso-beta-oqu2V_-gOPyGpo5iasGqUw7QzgQ` |
| Field | US (Staging Firebase) | `sso-stage-2g-id` | `sso-stage-FWG1PDEj85VwiYRN_UfLl9y5Zu0` |
| Field | US (Prod Firebase) | `sso-prod-3g-id` | `sso-prod-UEjtnPCtFfjdwIwxqnC0OipxRFU` |
| Field | Europe | `OwletCare-Android-EU-fw-id` | `OwletCare-Android-EU-JKupMPBoj_Npce_9a95Pc8Qo0Mw` |

**Ayla URL overrides** (set on `ServiceUrls.CloudService.*` before `AylaNetworks.initialize`, `t81.java`/`n0$b`/`j1$b`):
- Development: `user|log|metric|ads|mstream|mdss|rulesservice` → `https://{service}-dev-1a2039d9.aylanetworks.com/`
- Field US: `https://{service}-field-1a2039d9.aylanetworks.com/`
- Field EU: `https://{service}-field-eu-1a2039d9.aylanetworks.com/`

Default Ayla SDK ServiceUrls (when no override; from `work/jadx-care/sources/com/aylanetworks/aylasdk/util/ServiceUrls.java`) include:
- `user-dev|field|field-eu|field-rvnd.aylanetworks.com`, `user-dev|field.ayla.com.cn` (plus `log`, `metric`, `ads`, `mstream`, `mdss`, `rulesservice`, `gss`, `icc`, `message`, `oats`, `stream-field-rvnd`, `avs-*`).
- **MQTT brokers:** `mqtt-usfield.aylanetworks.com`, `mqtt-dev.aylanetworks.com`, `mqtt-cnfield.aylanetworks.com`, `mqtt-cndev.aylanetworks.com`; `cmqtt-web-{dev,field,field-rvnd}.aylanetworks.com`.

### 3.5 AWS Kinesis Video configuration

| Setting | Value | Source |
|---|---|---|
| KVS region | `eu-west-1` for Europe, `us-east-2` otherwise | `OwletCareApp.di_delegate$lambda$0$2` (Dream/Care) |
| Role ARNs (Dream & Care) | Dev: `arn:aws:iam::034210262611:role/owlet-enduser-mobile-client`; Staging: `arn:aws:iam::689691553171:role/owlet-enduser-mobile-client`; Prod: `arn:aws:iam::750865101069:role/owlet-enduser-mobile-client`; Europe: `arn:aws:iam::186247894726:role/owlet-enduser-mobile-client` | `OwletCareApp.di_delegate$lambda$0$1`, `q1`/DI lambda |
| Credential mechanism (Dream) | AWS Kotlin SDK `AssumeRoleWithWebIdentity` (STS) with web identity token = Firebase ID token (refresh when <5 min to expiry; cached; exchanges serialized with mutex; `"No Firebase token available for AWS Auth."`) | `work/jadx-dream/sources/defpackage/q0g.java` |
| Credential mechanism (Care/Care+) | AWS Java SDK v1 `WebIdentityFederationSessionCredentialsProvider(roleArn, sessionName, webIdentityToken)` | `work/jadx-care/sources/i/a.java` |
| Clients | Kinesis Video (`GetDataEndpoint`) and Kinesis Video Archived Media (`GetClip`, `GetHLSStreamingSessionURL`); Care+ also bundles Kinesis Video Signaling client classes (unused by app code) | `o31.java`, `w41.java`, `o2/*.java` |

---

## 4. Identity, login and session bootstrap

### 4.1 Firebase sign-in gate
1. User picks environment/region (settings; default Prod).
2. `FirebaseAuth.signInWithEmailAndPassword(email, password)` (or Google/Apple provider) inside `FirebaseAuthenticationManager.signIn(...)` (Dream `work/jadx-dream/sources/com/owletcare/owletcore/firebase/managers/FirebaseAuthenticationManager.java:694`; Care equivalent).
3. State machine events: `DidSignIn` → `FirebaseAuthenticationMiddleware`:
   - If `!firebaseUser.isEmailVerified` → `AuthenticationAction.DoesNeedVerification` (screen waits for the user to verify via email link; `sendEmailVerification` is called and failure maps to `VerificationEmailFailed`).
   - If verified → `DidAuthenticateFirebase(user)` and the post-auth bootstrap coroutine runs.
4. After auth, `FirebaseAuthenticationManager` reads the user's account from **Firestore** (`accountUsers/{firebaseUid}`); `hasAccountData` / `hasAccountDataFromFirestore` middleware checks whether the account exists in the Owlet backend.
5. Owlet account bootstrap:
   - `GET https://accounts{env}.owletdata.com/v2/accounts/{firebaseUid}` (Bearer ID token).
   - If missing → `POST v2/accounts` (skip-auth) with body `{"account":{"email":"<email>"},"password":"<password>"}` → `ApiAccount` (account key is the Firebase UID; `ApiAccount` JSON fields: `phoneNumber`, `phoneNumberLegacy`, `birthdate`, `email`, `givenName`, `familyName`, `name`).
   - Account is mirrored to Firestore `accounts/{id}` and RTDB.
   - Load profiles: `GET v2/accounts/{id}/profiles`; services: `GET v2/accounts/{id}/services`; `DeviceAction`/`ServiceAction` reducers then emit `DidFinishSettingUpAccount`.
   - `POST v2/accounts/{id}/analytics/{eventType}` is used for account-level analytics (`metricValue`).
6. Token provider: every Owlet REST call gets `Authorization: Bearer <Firebase ID token>` from `FirebaseAuthTokenProvider` (`FirebaseAuth.getCurrentUser().getIdToken(...)`), with an interceptor that refreshes on 401 (`h/c`), and error handling (`h/d`). `FirebaseAccountIdProvider` returns the Firebase UID (used as `accountId` path parameter).

### 4.2 Ayla sign-in (mini-token exchange)
Ayla is used for the smart sock/IoT device plane. Sign-in piggybacks on the Firebase session:

1. **Get Firebase ID token** — `com.owletcare.owletcore.core.f.g(user, timeoutHandler, onSuccess, onError)` (`blockingGetAuthTokenWithoutTimeout` for blocking callers). In the Dream FSM this runs in `r81` when the state becomes `h61`; on success it dispatches `MinifyFirebaseTokenSuccess(firebaseIdToken)`, on failure `MinifyFirebaseTokenFailure`.
2. **Minify** — when the state is `g61(token)`, `t81.a(token, …)` calls `GET https://ayla-sso{env}.owletdata.com/mini/` with header `Authorization: <raw Firebase ID token>` (no `Bearer` prefix; `t81.java` / Care `q0.java`). Response JSON: `{"mini_token":"..."}` (`MiniResponse`).
   - Failure handling: 401 stops retries (a `p` flag guards against a loop); 408/5xx use exponential backoff, retried in `t81.a(...)`, `te.java`.
   - Backoff helper `k81.a`: `delay = min(1000 + 2^attempt * 1000, 90000)` ms (increments a static counter).
3. **Sign in to Ayla** — the mini-token response is passed to `k81.i(miniToken)` (`work/jadx-dream/sources/defpackage/k81.java`), which calls `AylaNetworks.sharedInstance().getLoginManager().signIn(new g81().a(miniToken), "FirebaseProvider", …)`. `g81.authenticate()` sends `POST {aylaUserServiceUrl}api/v1/token_sign_in` with body:
   ```json
   {"token":"<mini_token>","app_id":"<app_id>","app_secret":"<app_secret>","provider":"owl_id"}
   ```
   (`work/jadx-dream/sources/defpackage/g81.java`; Care equivalent `g2/i0.java`). Response is `AylaAuthorization{accessToken, refreshToken, expiresIn, role, roleTags, url}`.
4. **Session header** for all Ayla REST calls: `Authorization: auth_token <accessToken>` (`AylaSessionManager.getAuthHeaderValue()`).
5. **Session lifecycle state machine** (`AylaAuthenticationAction`, `t81.newState`, Care `g2/n0.java`):
   - States (Dream `b61`/`l61` hierarchy): `k61` unauth, `i61` loading, `h61` fetching Firebase token / minifying, `g61(firebaseToken)` mini-token HTTP request in flight, `f61` reauth with cached auth, `e61` authenticated session, `j61` reauthenticating.
   - Actions: `Load` → `i61`; `MinifyFirebaseToken` → `h61` (runs `r81` → Firebase token); `MinifyFirebaseTokenSuccess(firebaseToken)` → `g61` (t81 → GET `/mini/` → `k81.i(miniToken)` → `signIn(FirebaseProvider, "FirebaseProvider")`); `MinifyFirebaseTokenFailure` → `k61`; `ReAuthenticateWithCachedAuth` → `f61` (`CachedAuthProvider.getCachedProvider(ctx)` → `signIn(cachedProvider, "CachedProvider")`); `ReAuthenticating` → `j61`; `AuthenticatedSession` → `e61`; `Unauthenticate` → `k61`.
   - When `e61`, `t81` registers a `SessionManagerListener`, obtains `AylaDeviceManager`, creates `n71` (device manager listener; starts/stops polling based on feature flags `ku8.a` / `ku8.b` and environment `FIELD`/`DEV`).
   - Care's session manager (`g2/n0.java`) additionally handles 401/422/429 responses from Ayla with re-auth/backoff and updates logging.
6. **Account/session name:** `"FirebaseProvider"`; cached provider name `"CachedProvider"`.
7. **Cached auth:** Ayla SDK's `CachedAuthProvider` stores the refresh token; on app start `Load` path checks existing cached session.

### 4.3 Sign-out / re-auth
- Firebase `signOut` emits `AuthenticationAction.DidSignOut` → Ayla `Unauthenticate` (session closed; `AylaSessionManager` state cleared), Firebase user cleared, navigation to login.
- Ayla 401 triggers `ReAuthenticateWithCachedAuth` (cached provider) or a fresh minify cycle if cached auth fails.

---

## 5. Owlet v2 REST API catalogue

Base URL: `https://accounts{env}.owletdata.com/`. All requests carry the Firebase ID token as `Authorization: Bearer …` unless marked **no-auth**. The full machine-extracted list is in `work/dream-api-full.txt` and `work/dream-api-interfaces.txt`.

### 5.1 Accounts (`sb`)
| Method | Path | Body / Query | Response model |
|---|---|---|---|
| GET | `v2/accounts/{accountId}` | – | `ApiAccount` |
| POST | `v2/accounts` **(no-auth)** | `ApiCreateAccountRequest{account: ApiAccount, password: string}` | `ApiAccount` |
| PATCH | `v2/accounts/{accountId}` | `ApiAccountPatch{givenName, familyName, email, birthdate, phoneNumber, role}` | `ApiAccount` |
| DELETE | `v2/accounts/{accountId}` | – | – |
| POST | `v2/accounts/{accountId}/analytics/{eventType}` | `AccountAnalyticsData{metricValue}` | – |
| POST | `v2/accounts/{accountId}/feedback` | `ApiAccountFeedbackRequest{profileId, submissionTime, category, rating, thumbsUp, notes, appVersion, clientDeviceType, deviceType}` | – |

### 5.2 Profiles, insights, notification preferences (`sgh`)
| Method | Path | Body / Query |
|---|---|---|
| GET | `v2/accounts/{accountId}/profiles` | – → `ApiListProfilesResponse{profiles: [ApiProfile]}` |
| POST | `v2/accounts/{accountId}/profiles` | `ApiCreateProfileRequest{profile: ApiProfile, requestId}` |
| DELETE | `v2/accounts/{accountId}/profiles/{profileId}` | – |
| POST | `v2/accounts/{accountId}/profiles/{profileId}:reassign` | `ApiReassignToProfileRequest{services: [...]}` |
| GET | `v2/accounts/{accountId}/profiles/{profileId}/insights` | query `timeZone`, `morningReportStartDate`, `morningReportEndDate`, `temperatureUnit`, `healthSummary`, `morningReports`, `cameraSummary`, `morningReportDates`, `sleepSummary`, `cryReports` (all flags bool) → `ApiInsights` |
| GET | `v2/clients/{clientId}/notification-preferences/profiles/{profileId}` | → `ApiNotificationPreferencesProfile{name, notificationPreferences:[{preferenceType, recoveryThreshold}]}` |
| PATCH | `v2/clients/{clientId}/notification-preferences/profiles/{profileId}` | `ApiNotificationPreferencesProfile` |

`ApiProfile` is a sealed Kotlin class (Moshi polymorphic `profileType`):
- `ApiProfile$Child` (`profileType="CHILD"`): JSON `isFirstChild, shouldDisplayCarousel, name, birthdate, dueDate, profileType, givenName, gender, nicuStay, races, relationship, weight`.
- `ApiProfile$Pregnancy` (`profileType="PREGNANCY"`): `pregnancyStatus, priorPregnancyCount, name, birthdate, dueDate, profileType, createTime, updateTime, babyNickname, dueDateConfirmed, firstName, lastName, pregnancyRisks`.

### 5.3 Services / devices (`yij`, `h67`, `vf0`)
| Method | Path | Body / Query |
|---|---|---|
| GET | `v2/accounts/{accountId}/services` | → `ApiListServicesResponse{services:[ApiService]}` |
| POST | `v2/accounts/{accountId}/services` | `ApiCreateServiceRequest{registrationToken, region, service, requestId}` |
| PATCH | `v2/accounts/{accountId}/services/{serviceId}` | `ApiServicePatch{serviceType, displayName}` |
| DELETE | `v2/accounts/{accountId}/services/{serviceId}` | – |
| GET | `v2/accounts/{accountId}/devices` | → list of `ApiServiceDevice` |
| GET | `v2/dsns/{dsn}/information` | device info |
| PATCH | `v2/dsns/{dsn}/information` | (Care+ only) update device info |
| POST | `v2/dsns/{dsn}:otaCheck` | `ApiCheckDeviceOtaRequest` |
| POST | `v2/accounts/{accountId}/tracks` | `ApiFetchAudioTracksRequest{uuids}` → `ApiAudioTracksResponse{tracks:[ApiAudioTrackMetadata{thumbnail,type,uuid,title,artist,duration}]}` |
| POST | `sock/{dsn}` | `ApiDeviceRegistrationRequest{env}` → `ApiDeviceRegistrationResponse{device:{deviceType, dsn}}` |

`ApiService`: `serviceType, device, displayName, name, profiles`.
Device types (`ApiServiceDevice` subclasses / `ServiceType`): `Camera`, `CameraV2`, `CameraV3`, `DreamSock`, `SockV3`, `SmartSock`, `SmartSock3`, `BabysatSock`, `Thermometer` — each device is `{dsn, firmwareVersion}`.
Device capabilities (`ApiDeviceCapabilitiesListResponse`): `ApiSockDeviceCapabilities{owletConnect, purchaseLocation, deviceType, name, healthNotificationsCapable, conversion}` or `ApiUnknownDeviceCapabilities{name, deviceType}`.

Standalone device registration service (`app-device-registration{env}.owletdata.com`):
- `POST /{sock|camera}/{dsn}` body `{"env":"<env string>"}` → same `{device:{dsn, deviceType}}` (used by Ayla setup to create/lookup the device record with the backend).
- `POST /{sock|camera}/{dsn}?purge=true` (Care, `b07.java`) to purge a device record.

### 5.4 Events (`vb8`)
| Method | Path | Body / Query |
|---|---|---|
| GET | `v2/accounts/{accountId}/events` | query `filter`, `totalSize` → `ApiListEventsResponse{events:[ApiEvent]}` |
| POST | `v2/accounts/{accountId}/events` | one of three request envelopes (below) |
| PATCH | `v2/accounts/{accountId}/events/{eventId}` | `ApiEventPatch{notes, profile, startTime, endTime, eventType}` |
| DELETE | `v2/accounts/{accountId}/events/{eventId}` | – |

POST bodies (`{"event": {...}}`):
1. **General/temperature event** — `ApiCreateEventRequestBody{temperatureUnit, readingSource, startTime, endTime, eventType, notes, profile, temperature}` — used by the BLE thermometer sync (temperature readings) and general events.
2. **Body-position event** — `ApiCreateBodyPositionEventRequestBody{userDefinedBodyPosition, userDefinedSockSide, eventType, profile, deviceSleepState, deviceBodyPosition, userDefinedSleepState}`.
3. **Device-registration event** — `ApiCreateDeviceRegistrationEventRequest{event: ApiDeviceRegistrationEvent{serviceId, deviceType, deviceRegistrationId, eventType, startTime, failureReason, deviceCategory, dsn}}`.

`ApiEvent` response fields: `temperatureUnit, readingSource, name, profile, eventTime, startTime, endTime, isDiscrete, eventType, notes, deviceType, isUserModified, profileType, service, serviceType, temperature`.

### 5.5 Video clips (`sb`)
| Method | Path | Body / Query |
|---|---|---|
| GET | `v2/accounts/{accountId}/profiles/{profileId}/clips` | `startDate`, `endDate`, `timeZone` → `ApiVideoClipsListResponse{clips:[ApiVideoClip]}` |
| GET | `v2/accounts/{accountId}/clips` (Care, `x1/q.java`) | → clips list |
| POST | `v2/accounts/{accountId}/clips:batchDelete` | `ApiDeleteVideoClipsRequest{clips:[...]}` |

`ApiVideoClip` JSON: `startTime, isPremium, endTime, event, expireTime, kinesisVideoStream, name, profile, service`.
`ApiVideoClipEvent`: `service, serviceType, createTime, deviceType, startTime, eventType, name, profile, profileType`.
`ApiCryReport`: `roomHumidity, cryEvents, name, nightWindowStart, nightWindowEnd, reportDateStart, nightQuality, nightQualityGrade, cryInsight, cryInsightTitle, totalCryEvents, quietTime, roomTemperature`.
`ApiCryEvent`: `roomTemp, thumbnail, startTime, endTime, kinesisVideoStream, duration`.

### 5.6 Sleep, predictions and insights data
| Method | Path | Query / Body |
|---|---|---|
| GET | `v1/accounts/{accountId}/profiles/{profileId}/sleep-sessions` | `timeZone`, `startDate`, `endDate` → `SleepSessionsResponse{owletDays:[OwletDaySleepData]}` |
| GET | `v2/accounts/{accountId}/profiles/{profileId}/sleep-window` | → `ApiSleepWindow{name, startTime, endTime, predictionId}` |
| POST | `v2/accounts/{accountId}/profiles/{profileId}/sleep-predictions/{predictionId}:notYet` | → `ApiSleepPredictionNotYetResponse{chainStopped, predictedStartTime}` |

Sleep models (`work/jadx-dream/sources/com/owletcare/api/`):
- `OwletDaySleepData`: `sleepSessions, timeZone, nightWindowEnd, nightWindowStart, owletDate, owletDateStart, sleepCumulativeMinutes, sleepGraph`.
- `SleepSession`: `sleepCumulativeMinutes, combinedSessions, sleepSessionId, origin, userModified, sessionType, ordinalIndex, inProgress, startTime, endTime`.
- `ApiInsights` (`GET …/insights`): `{healthSummary: ApiHealthInsights, morningReports: [SleepInsights], cameraSummary: EnvironmentInsights, sleepSummary: ApiSleepInsightsSummary, cryReport: ApiCryReport}`.
- `ApiHealthInsights`: `movementInsights, sevenDay, todaysSummary, sockWearingScore, ageInWeeks, pulseRateInsights, oxygenInsights, comfortTemperatureInsights`.
- `ApiSleepInsightsSummary`: `nightSleepCycleInsights, sevenNight, nightWindowStart, nightWindowEnd, sleepGradeInsight, nightDurationInsights, nightRoutineInsights, nightStretchInsights, nightWakingsInsights`.
- Night insight models: `ApiNightSleepInsights` (`nightSleepCycle, sleepGrade, summaryDate, dayLabelAbbreviated, nightDuration, nightRoutine, nightStretch, nightWakings`), `ApiNightSleepCycleInsights` (`deepCumulativeMinutesAvg, trendInsight, awakePercentageAvg, awakeCumulativeMinutesAvg, lightPercentageAvg, lightCumulativeMinutesAvg, deepPercentageAvg`), `ApiNightDurationInsights` (`trendInsight, weeklyAvg`), `ApiNightDuration` (`weeklyTrend, durationMinutes, previousNightTrend`), `ApiNightRoutineInsights` (`coreSleepOnsetTimeAvg, trendInsight, weeklyTrend`), `ApiNightWakingsInsights` (`wakingsAvg, trendInsight`), `ApiNightStretchInsights` (`stretchDurationAvg, trendInsight`).
- `SleepInsights` (the "morning report" item): `combinedSleepPositionGraph, developmentTip, reportDateStart, reportDateEnd, defaultWindow, defaultWindowStart, nightWindowStart, nightWindowEnd, sleepGrade, totalSleepMinutes, wakings, sleepStateDurationsMinutes, longestSleepSegmentMinutes, funInsight, sleepInsight, sleepInsightTitle, sleepGraph, sleepPositionInsight, combinedSleepPositionDurationMinutes`.
- Sleep graph/state payloads: `sleepStates` with `SleepSessionsGraphStatePoint{sleepState, startTime}`; state codes seen in `SleepStateDurations`: `8, 15, 0, 1` keys (plus duration minutes), `SleepStateSegment{sleepState, startTime}`, `SleepGraphData{sleepStates, sleepEndTime}`.
- `SleepPositionStats`: `pulseRateAvg, oxygenAvg, durationMinutes, percentageOfSleep`; `CombinedSleepSession{sleepSessionId, startTime, endTime}`; `CombinedSleepPositionDurationMinutes/Graph` keyed `BACK, SIDE, TUMMY`; `CombinedSleepPositionGraph`, `Distribution`, `DistributionDetail`, `Distribution_` (`range, value`), `ComfortMovementInsights{weeklyReport, trendInsight}`, `ComfortTempMovementDetail{deviation, trending, gauge}`.

### 5.7 Environmental / camera insights (embedded in `ApiInsights.cameraSummary`)
- `EnvironmentInsights`: `roomNoiseInsights, sevenDay, environmentInsight, temperatureUnit, roomTemperatureInsights, roomHumidityInsights`.
- `EnvironmentInsightsDay`: `roomHumidity, roomNoise, summaryDate, dayLabelAbbreviated, roomTemperature`.
- `EnvironmentInsightDetail`: `historyAvg, historyAvgCondition, historyInsight, hourlyHistory, trendInsight, weeklyMin, weeklyMinCondition, weeklyMax, weeklyMaxCondition, weeklyAvg, weeklyAvgCondition`.
- `EnvironmentDistributionDetail`: `min, max, avg, condition`; `EnvironmentInsightDataPoint`: `dateTime, value`; `ApiCamRoomStats`: `max, avg, min`.

### 5.8 Consent (`yi5`)
| Method | Path | Body |
|---|---|---|
| GET | `v2/accounts/{accountId}/consent` | → `ConsentRecord{consentStatus, accountId, consentTime, revokeTime, denyTime, consentType, version}` |
| POST | `v2/accounts/{accountId}/consent` | consent payload (Kotlin class `mj5`) |
| POST | `v2/accounts/{accountId}/consent/{consentType}` | grant |
| POST | `v2/accounts/{accountId}/consent/{consentType}/deny` | deny |

### 5.9 LLM morning report (`red`)
| Method | Path | Query / Body |
|---|---|---|
| GET | `v1/llm/feature/morningreport/accounts/{accountId}/profiles/{profileId}` | `?day=` → `ApiLlmMorningReport{showFeedback, sections:[ApiLlmMorningReportSection{section, title, text, icon, content:[{type, icon, title, subtext, paragraph:[{text}]}]}], feedback}` |
| POST | `v1/llm/feature/morningreport/accounts/{accountId}/profiles/{profileId}/feedback` | `?day=` + `ApiLlmMorningReportFeedbackPayload{helpful, ratings, freeform}` |

### 5.10 Misc endpoints
| Method | Path | Notes |
|---|---|---|
| GET | `v2/tips?ageDays=&totalSize=` | `ApiListTipsResponse{tips:[ApiTip{name, body, tipCategory}]}` |
| POST | `v1/redemption/accounts/{accountId}/cable:mint` | `OrderCableGuardRequest{items:[{group, dsn}], shipToCountryCode}` → `OrderCableGuardResponse{discountCodes, mintedCodeDsns, redeemedCodeDsns, redirectUrl}` |
| PATCH | `v1/accounts/{accountId}/dsns/{dsn}` (Care `x1/q.java`) | device conversion; body `DeviceConversionRequest{deviceType}` (subclasses `DreamSockConversionRequest`, `DreamSock4ConversionRequest`, `DreamSock4WithHnEnabledConversionRequest`) → `ApiDeviceConversion{status}` |
| – | `v1/accounts/{accountId}/dsns/...` | legacy Ayla↔Owlet migration helper (`work/apk-dream/smali/pe.smali` builds `https://accounts{env}.owletdata.com/v1/accounts/{id}/dsns/`) |
| GET/POST | `v1/accounts/{accountId}/services/{serviceId}/clients/{clientId}`, `v1/clients/{clientId}` | push client registration (via `accounts{env}`) |

### 5.11 Dynamic networker (`sbf` / `e2.p`) conventions
- `e(url, headers, onSuccess, onError)` = GET; `g(url, bearer, body, onSuccess, onError)` = POST JSON; `f(url, headers, body, …)` = PUT/PATCH-style; `c(...)`; `d(...)` = POST.
- Errors are passed as `(code:Int, message:String)`; 401 triggers Firebase token refresh and one retry.
- `sbf.c.e(strH, dzd.n0(rfg("Authorization", token)), …)` — the mini-token call sends raw `Authorization: <token>`.

---

## 6. Ayla Networks IoT cloud (sock / smart sock plane)

The Ayla Android SDK (`com.aylanetworks.aylasdk`) is bundled verbatim in all apps (Dream: `smali/`; Care/Care+: `smali/` and `smali_classes*`). Source is readable in `work/jadx-care/sources/com/aylanetworks/aylasdk/`.

### 6.1 SDK initialisation (Dream `t81`, Care `g2/n0$b` / Care+ `j1$b`)
`AylaSystemSettings` (`work/jadx-dream/sources/com/aylanetworks/aylasdk/AylaSystemSettings.java`):
- `appId`, `appSecret`, `serviceType` (`Field`/`Development`), `serviceLocation` (`US`/`Europe`/`China`), `allowOfflineUse`, `allowDSS` (Dream disables DSS metrics service), `disableMetricsService`, `allowLogcatLogs=false`, `disableUncaughtExceptionHandler=true`.
- `DeviceDetailProvider` is an app class (`vb`) supplying OEM model info.
- `AylaNetworks.initialize(context, settings)`; then for env-specific runs URLs are overridden via `ServiceUrls.setServiceURLOverride(CloudService.{User,Log,Metrics,Device,Datastream,mdssSubscription,Rules}, …)` (see §3.4).

### 6.2 Ayla REST endpoints used by the SDK / app
Standard Ayla SDK endpoints (service host `user-field-1a2039d9.aylanetworks.com` etc.):
- Auth: `api/v1/token_sign_in` (POST), `api/v1/users/…`, token refresh handled by `AylaSessionManager`.
- Devices: `apiv1/devices.json` (GET list / POST register), `apiv1/dsns/{dsn}.json` (GET), `apiv1/dsns/{dsn}/data.json`, `apiv1/dsns/{dsn}/devices/alert_history.json`, `apiv1/lan_ota/dsn/…`.
- Properties/datapoints: `AylaDevice.getProperty(name)` → `AylaProperty` with `getValue()`; writes via `AylaProperty.createDatapoint(value, metadata, listener, errorListener)` → `POST {deviceServiceUrl}apiv1/dsns/{dsn}/properties/{prop}/datapoints.json` with body `{"datapoint":{"value": …}}` (variants `createDatapointLAN`, `createDatapointBLE`, `createDatapointCloud`).
- Batch datapoints: `apiv1/batch_datapoints.json`.
- Other: `apiv1/notifications/`, `apiv1/schedules/`, `apiv1/schedule_actions/`, `apiv1/triggers/`, `apiv1/trigger_apps/`, `api/v1/users/{data,contacts,shares,link}.json`, `api/v1/users/configuration`, `api/v1/subscriptions`, `api/v1/partner_tokens.json`, `api/v1/app/logs.json`, `icc/v1/dsns/…`, `icc/v1/users/device_jobs`, `groupsceneservice/v1/collections…`, `messageservice/v1/destinations`, `rulesservice/v1/{rules,actions,actions/bulk,rule_actions/rules}/`, `oats`, `gss`.

### 6.3 Ayla device property model (Dream `y81` enum — 77 properties)
`work/apk-dream/smali_classes3/y81.smali` enumerates the complete set of sock/base-station properties referenced by the app:

```
APP_ACTIVE, ON_BOARDING, CURRENT_ALERTS_MASK, BASE_STATION_ON, SOCK_DISCON_ALRT,
SOCK_REC_PLACED, SOCK_OFF, LOW_OX_ALRT, HIGH_OX_ALRT, LOW_HR_ALRT, HIGH_HR_ALRT,
LOW_INTEG_READ, MOVEMENT, MOVEMENT_SMOOTHED, SOCK_CONNECTION, HEART_RATE, OXYGEN_LEVEL,
BATT_LEVEL, BATT_TIME_REMAINING, CHARGE_STATUS, CRIT_BATT_ALRT, CRIT_OX_ALRT,
LOW_BATT_ALRT, LOW_PA_ALRT, ALRT_SNS_BLE, ALRT_SNS_YLW, OTA_STATUS, CONNECTION_STATUS,
MISC_LOG_FILE_DATA, BASE_STATION_ON_CMD, SETTINGS_STATUS, ALRT_PAUSE_CMD,
FW_UPDATE_STATUS, FW_UPDATE_STATUS_FROM_RTV, FW_UPDATE_TIME, DEVICE_PING, REAL_TIME_VITALS,
CONFIG_STATUS, PREVIEW_LOW_PRIORITY_ALARM, PREVIEW_MED_PRIORITY_ALARM, PREVIEW_HIGH_PRIORITY_ALARM,
SETTINGS_CMD, ALRT_PAUSED_STATUS, SKIN_TEMPERATURE, SOFT_BRICK_STATUS, SLEEP_STATE,
DISCOMFORT_ALARM, BASE_STATION_POWER_LOSS, DATA_NOT_UPDATING_ALARM, OXYGEN_TEN_MINUTE_AVERAGE,
PERFUSION_INDEX, WELLNESS_ALERT, HARDWARE_VERSION, MONITORING_START_TIME, MONITORING_TIME_SESSION,
BASE_STATION_BATTERY_STATUS, RECOVERY_MODE_STATUS, ALARM_ON_MASK, OEM_MODEL,
ALARM_HEART_RATE_LOW_THRESHOLD, ALARM_HEART_RATE_HIGH_THRESHOLD, ALARM_OXYGEN_LOW_THRESHOLD,
ALARM_OXYGEN_HIGH_THRESHOLD, BLUETOOTH_RSSI_LEVEL, BODY_POSITION, MOBILE_VITALS,
APP_CMD_REQUEST, APP_CMD_RESPONSE, PREVIEW_ALERT_CMD, TURN_OFF_SENSOR, OEM_BASE_VERSION,
OEM_SOCK_VERSION
```

- Property reads/writes go through `AylaDevicePropertyWriter` (`work/jadx-dream/sources/com/owletcare/smartsock/ayla/AylaDevicePropertyWriter.java` / `work/apk-dream/smali_classes3/com/owletcare/smartsock/ayla/AylaDevicePropertyWriter.smali`): resolves `AylaDevice.getProperty(name)`, calls `createDatapoint(value, metadata)`, handles `AuthError` by re-authenticating (`handleAylaAuthError`) and returns `Boolean` success.
- `v71` (`work/jadx-dream/sources/defpackage/v71.java`) is the device listener: observes `AylaDevice` changes, watches `OEM_BASE_VERSION`, `OEM_SOCK_VERSION`, `APP_ACTIVE` and exposes:
  - `BASE_STATION_ON_CMD` write: `{"ts": <unix-sec>, "val": "true"|"false"}`
  - `ALRT_PAUSE_CMD` write (pause/resume alerts)
  - Logs `"AylaDeviceObserverV3: deviceChanged"` / `"Ayla Device State Changed"` with `dsn`, `oem`, LAN status, and `"app_active"` `lan`/`cloud`.

### 6.4 Sock telemetry: `REAL_TIME_VITALS` (`RealTimeData`)
`com.owletcare.smartsock.ayla.state.RealTimeData` (`work/jadx-dream/sources/com/owletcare/smartsock/ayla/state/RealTimeData.java`, `work/jadx-care/sources/.../RealTimeData.java`, Dream `RealTimeDataJsonAdapter.smali`). Field names → JSON keys (31 fields, Dream):

| JSON key | Kotlin field | Meaning |
|---|---|---|
| `ox` | `oxygenLevel` | SpO2 (%) |
| `hr` | `heartRate` | heart rate (bpm) |
| `mv` | `movement` | movement value |
| `sc` | `sockConnection` | sock connection state |
| `st` | `skinTemperature` | skin temperature |
| `bso` | `baseStationOn` | base station on/off |
| `bat` | `batteryLevel` | sock battery level |
| `btt` | `batteryTimeRemaining` | battery time remaining |
| `chg` | `sockChargingStatus` | charging status |
| `aps` | `alertPausedStatus` | alert paused |
| `alrt` | `currentAlertsMask` | active alert bit mask |
| `ota` | `firmwareUpdateStatus` | OTA status |
| `srf` | `sockReadingsFlag` | readings validity flags |
| `rsi` | `bluetoothRssiLevel` | BLE RSSI |
| `sb` | `softBrickStatus` | soft brick state |
| `ss` | `sleepState` | sleep state enum |
| `bp` | `bodyPosition` | body position |
| `mvb` | `movementBucket` | movement bucket |
| `oxta` | `oxygenTenMinuteAverage` | 10-minute SpO2 average (Integer) |
| `onm` | `wellnessAlert` | wellness alert |
| `hw` | `hardwareVersion` | hardware version string |
| `mst` | `monitoringStartTime` | monitoring start time |
| `bsb` | `baseStationBatteryStatus` | base station battery (Integer) |
| `mrs` | `recoveryModeStatus` | recovery mode (Integer) |
| `pi` | `perfusionIndex` | perfusion index (Integer) |
| `hrl` | `heartRateLowThreshold` | HR low threshold (Integer) |
| `hrh` | `heartRateHighThreshold` | HR high threshold (Integer) |
| `oxl` | `oxygenLowThreshold` | SpO2 low threshold (Integer) |
| `oxh` | `oxygenHighThreshold` | SpO2 high threshold (Integer) |
| `aem` | `alarmOnMask` | alarm enable bit mask (Integer) |
| `mts` | `monitoringTimeSession` | monitoring session (Integer) |

Care/Care+ `RealTimeData` has the same JSON key set minus the newest Dream additions (`bp/bodyPosition`, etc.) and includes getters such as `getSockConnection`, `getWellnessAlert`, `getAlarmOnMask`, `getPerfusionIndex`, `getRecoveryModeStatus`, etc.

The app subscribes to changes of `REAL_TIME_VITALS` on the Ayla device (polled `AylaDeviceManager` when in `FIELD`/`DEV` env; LAN-first when base station reachable: `AylaDevice.createDatapointLAN`/`isLanModeActive`). `v71` logs `app_active` (lan/cloud) and emits events consumed by the Redux store (`AylaSmartSockModuleAction`).

### 6.5 Sock commands (writes to Ayla properties)

All commands are written as JSON strings by `AylaDevicePropertyWriter` (the `nlk.write(name, obj, cont)` interface; `sb1` wraps write + ACK waiting):

1. **`APP_CMD_REQUEST`** — `CommandRequest{cmd, type, ts}` (`{"cmd":"alarm_preview","type":<previewLevel>,"ts":<sec>}`) and `StateCommandRequest{cmd, state, ts}` (`{"cmd":"mon_recovery","state":"<state>","ts":<sec>}`) — `fck.java` lines ~200/288, `sb1.java`.
2. **`SETTINGS_CMD`** — `SettingsRequest{settings: {hrl, hrh, oxl, oxh, aem}, ts}` — thresholds and alarm enable mask (`fp.java`, `fck.java:56`). `aem` is a 5-bit mask built from booleans in `ep` (HR low, HR high, SpO2 low, SpO2 high, …).
3. **`BASE_STATION_ON_CMD`** — `{"ts": <sec>, "val": "true"|"false"}` (`v71.java`).
4. **`ALRT_PAUSE_CMD`** — alert pause command (value written via `AylaDevicePropertyWriter`; `v71.java` also reads the `ALRT_PAUSED_STATUS` feedback).
5. **`PREVIEW_ALERT_CMD`** — `BabysatPreviewAlarmAppRequest{ts, val}` → JSON `{"ts":…,"val":"<level>"}` (`fck.java:160`, `dh1` helper).
6. **`APP_CMD_RESPONSE`** — read/ACK side (`CommandResponse{cmd, ts}`), and `AylaSmartSockModuleStateV3$SleepStatusData` (`{"sh": …}`).
7. Response/ACK tracking uses `sb1` timeouts (`Command ACK timeout`, `BabysatPreviewAlarmAppRequest ACK timeout`) with command-type logging.

### 6.6 DSS v2 over MQTT (Ayla Data Stream Service)
Classes in `work/apk-dream/smali/com/aylanetworks/aylasdk/mqtt/` and `work/jadx-care/sources/com/aylanetworks/aylasdk/{AylaDSManager,AylaDSSMetadata,AylaDSSubscription}.java`:
- Service: `AylaDSSv2Service` (endpoints `mqtteventprocessor/api/v1/credentials`, `.../filters`, `.../user-quotas` on the `mdssSubscription` host: `https://mdss-field-1a2039d9.aylanetworks.com/` etc.).
- `AylaDSMqttCredentials$AylaDSMqttCredentialsData{clientId, username, password, isFilterAvailable}`.
- Broker connection: `AylaMQTTConnection.connect(host, …)` uses `ssl://{mqttHost}:8883` (default hosts `mqtt-usfield.aylanetworks.com`, `mqtt-dev.aylanetworks.com`, `mqtt-cnfield`, `mqtt-cndev`; host chosen by `AylaDSManagerV2.getMqttHost()`).
- Subscribe topic: `AYLA_EVENTS/{clientId}/#` (`AylaMQTTConnection.getTopic(clientId)` = `"AYLA_EVENTS/" + clientId + "/#"`);
- On connect: `subscribe(clientId, MqttQoS.AT_LEAST_ONCE)`; `AylaDSManagerV2` creates/deletes DSS filters per subscription (`AylaDSSv2ManageFilter`, `_dsn` filter conditions) and processes incoming `DataStream` messages into `AylaProperty`/`AylaDataStream` values.
- The app sets `allowDSS` from config (Dream disables metrics, DSS enabled when Ayla `allowDSS` is true; feature-flagged by env).

### 6.7 Ayla setup flow (device onboarding)
`AylaSetupAction` subclasses (`work/jadx-dream/sources/com/owletcare/smartsock/ayla/state/AylaSetupAction.java`) show the state machine:
- `ScanForDevices`, `SearchForDeviceAccessPoints`, `DidReceiveDeviceAccessPoints` / `DidReceiveScanResult` / `DidReceiveScanResultError` → `ConnectToDevice`, `ConnectToDeviceManually`, `ConnectDeviceToNetwork` (send Wi-Fi SSID/password via BLE or SoftAP at `192.168.0.1`; cleartext allowed only for that IP in network security config) → `DeviceDidConnectToNetwork` / `DeviceFailedToConnectToNetwork` → `WaitForWifiPasswordRetry` → `ConnectToDevice`, `DidConnectToDevice`.
- Cloud registration: `RegisterDevice`, `DeviceDidFetch`, `DeviceDidRegister`, `FinishRegistration`; failures `DeviceFailedToFetch`, `DeviceFailedToRegister`, `FailedToAddDeviceRecord`, `FailedDueToStolenDevice`, `FailedToConnectToDevice`, `ResetRegistration`, `Abort`.
- After Ayla registration: the app POSTs `app-device-registration{env}.owletdata.com/{sock|camera}/{dsn}` (`{"env": ...}`) and records a device-registration event (`POST v2/accounts/{id}/events` with `ApiCreateDeviceRegistrationEventRequest`).
- Ayla BLE/wifi-config GATT UUIDs (from the Ayla SDK): service `0000FE28-…`, characteristics `01000001/2-fe28-…` (inbox/outbox), Wi-Fi config `1CF0FE66-…`, `1F80AF6A/6C/6D/6E-…` (connect/status/scan/scan-result), `7E9869ED-…`, `FCE3EC41-…`.
- `AylaDeviceManager` polling (`apiv1/devices.json`, `continuePolling()` started when a session is active) refreshes device/property state; Dream's `n71` listener stops polling according to feature flags (`ku8.a` for FIELD, `ku8.b` for DEV) and the Ayla service type (`d81.FIELD` / `d81.DEV`).

---

## 7. Video / camera pipeline

Three camera generations are distinguished in the data model: `Camera` (cam v1), `CameraV2`, `CameraV3` (`ServiceType.Camera*`, `ApiServiceDevice$Camera*`). Setup fragments exist for `CameraV1/2` and `CameraV3` (the latter uses BLE pairing: `CameraV3SetupEnableBluetoothFragment`, `…PairingFragment`, `…ConnectingWifiFragment`, `…RegistrationInProgressFragment`, `…CheckUpdatesFragment`, etc.). `cam/core/d.java` (CameraServiceManager) selects camera service per environment and feature flags (`isCamSdkEnabled`, `isCam3SetupInProgressFactory`).

### 7.1 Camera passwords / KMS (`k23.java`, `d.java`, `k.java`, `r.java`)
- **Generate password** — `POST https://camera-kms{env}.owletdata.com/kms/` with `Authorization: Bearer <Firebase ID token>` and body `{"device_serial_number":"<dsn>"}` → `PasswordResponse{password, tutkid, authKey}`.
- **Retrieve password** — `GET https://camera-kms{env}.owletdata.com/kms/{dsn}` → same `PasswordResponse`.
- The app stores `dsn → {password, tutkid, authKey}` in `SharedPreferences` (`SharedPreferencesAction.SaveCameraPasswordAndTutkid`, `CameraData`).
- Camera V2 setup (`cam/core/k.java`):
  - QR payload constructed as compact JSON: `{"s":"<ssid>","p":"<password>","l":"<token>","a":"<authKey>","r":"<registrationToken>","u":<int>}` (`getQrString`).
  - After KMS: camera added via `CameraV2SetupAction.AddCameraV2Setup(dsn, "1.0.0", tutkid, "admin", authKey, audioState, listener)` — `tutkid` is the TUTK UID, `"admin"` the initial AV-channel password, and `authKey` the IOTC session auth key; set-password command `sendSetPasswordRequest` → `P2PSetCameraPasswordRequest`.
  - `dispatchRemoveCamAction` / `getLiveChannelConnected` check whether a camera is Live (channel available).
- **Firmware updates** (Dream, `k23.java`):
  - `GET https://firmware{env}.owletdata.com/updates/camera/{dsn}/latest/?version={currentVersion}` → `UpdateResponse{remaining_updates, url, version}`.
  - `POST https://firmware{env}.owletdata.com/updates/camera/{dsn}/status/` body `StatusResponse{status, version}`.
  - OTA actions: `OTACameraAction` / `CameraSetupAction` / `SetupCameraAction`.

### 7.2 TUTK P2P SDK (live video/audio)
Native libs (arm64-v8a, Dream & Care): `libTUTKGlobalAPIs.so`, `libIOTCAPIs.so`, `libAVAPIs.so`, `libRDTAPIs.so`, `libP2PTunnelAPIs.so` (+ `…T.so` variants, `libIOTCAPIsT.so` etc.), `libTUTKGlobalAPIsT.so`. Care also has `libKinesisVideoProducerJNI.so`, `libconscrypt_jni.so`. Dream also `libsentry.so`, `libsentry-android.so`, `libdatastore_shared_counter.so`, `libandroidx.graphics.path.so`.

Dream camera SDK wiring (`com/owletcare/cam/core/d.java`, `defpackage`):
- Library load order (`d.loadTutkLibraries`): `crypto` (1.1), `curl`, `ssl` (1.1), then `TUTKGlobalAPIs`, `IOTCAPIs`, `AVAPIs`.
- `TUTK_SDK_Set_License_Key(<license key>)` — key is hard-coded in `OwletCareApp` (`smali_classes2/com/owletcare/owletcare/OwletCareApp.smali:3807`; identical key in Care `smali_classes5/com/owletcare/owletcare/OwletCareApp.smali:2787`):
  `AQAAAGHr2tF3sL8TGR+XirMqZSd8hKY3eBRqKIceLcUSy2okTWYU27qQmwzBORp3tw1yoqiX7l+yoikFTI+Dzh9M+utHJ/3UBjL8FkYk4kuTSdcE6FtpD3Gidjxnmu2z9TONdpEx15uXvTATqSexOCGDcldb3xtVXRmH0GoVx9SPKwVPaj7/iYJnPaaURxPzEbEr2Yfd0ckSZoZ8jRH5jxmcJdob`
- `TUTK_SDK_Set_Region(zone)` with region mapping `oid`: `CN`→`TUTKRegion.REGION_CN`, `EU`→`REGION_EU`, `US`→`REGION_US`. `nid.environmentToRegion`: any non-EU environment → `US`, EU → `EU`.
- `IOTCAPIs.IOTC_Set_LanSearchPort(63616)`, `IOTCAPIs.IOTC_Setup_Session_Alive_Timeout(20)`, `IOTCAPIs.IOTC_Initialize2(0)`, `AVAPIs.avInitialize(512)`. LAN search: `IOTCAPIs.IOTC_Search_Device_Start(timeout, interval)`, `…_Result(count, isNewOnly)`, `…_Stop`; port 63616, max 512 cameras, timeout 20 (TutkSdk constants in Care+).
- **Session establishment** (`o5b.java`, `jkj.java`, `cp2.java`, `ajj.java`, `wbd.java`, `ye4.java`, `nbd.java`):
  - `IOTCAPIs.IOTC_Connect_ByUIDEx(uid, timeout, St_IOTCConnectInput{authenticationType=0, authKey=<authKey>, timeout})` (or `IOTC_Connect_ByUID_Parallel(uid, timeout)`).
  - Session info via `IOTCAPIs.IOTC_Session_Check_Ex(sessionId, St_SInfoEx{Mode, RemoteIP, RemotePort, LocalNatType, RemoteNatType, IOTCVersion})` → `ajj.Session(uid, id, ipAddress, port, mode, localNatType, remoteNatType, version, sessionProvider)`.
  - `cp2` retry logic retries on specific TUTK errors: `IOTC_ER_TIMEOUT` (re-fetch KMS password once), `IOTC_ER_DEVICE_OFFLINE` (retry once), `IOTC_ER_UNLICENSE` (`TUTK_10`), `IOTC_ER_INVALID_ARG` (`TUTK_20000`), etc.
  - **AV channel auth** (`u1/a.java`, `n1/c.smali` in Care+; `w40.java`/`ye4.java`/`wbd.java` in Dream): `AVAPIs.avClientStartEx(St_AVClientStartInConfig{iotc_session_id, iotc_channel_id, account_or_identity="admin", password_or_token=<camera channel password>, timeout_sec=20, resend=1, security_mode=2, dtls_cipher_suites="DEFAULT:@SECLEVEL=0"}, outConfig)`; stop via `avClientStop`, `avClientExit`. For CameraV2 setup the app passes password `"admin"` (default) together with the KMS `authKey`; the v1/generated-password path uses the KMS-issued `PasswordResponse.password`. Care+ defaults the identity to `"admin"` (`n1/c.smali:209`) and exposes error strings `DEFAULT_PASSWORD_REJECTED`, `PASSWORD_RESTORE_EXHAUSTED`, `NULL_PASSWORD_CAMERA_AUTH_DATA` (`w1/g.java`).
  - Channel 0 = control; audio/video channels are allocated via `AVAPIs.avServStart2`/`avServStart`/`avRecvIOCtrl`/`avSendIOCtrl` helpers (`w40`, `y0l`). Channel IDs, speaker stream, live audio/video stream starts are driven by JSON commands.
  - Control commands (`IOCtrl`) use `avSendIOCtrl`/`avRecvIOCtrl` with JSON payloads (`TutkJsonCommand`; `com.owletcare.cam.core.k/j/o/p` in Dream; `com.owletcare.camera.tutk.*` in Care+).
- **P2P JSON command set** (from `oag.java` Dream / `p1/d.java` Care+ and string tables):
  - `P2PDeviceInfoRequest`, `P2PEnableEventsRequest`, `P2PGetDetectionParametersRequest`, `P2PSetDetectionParametersRequest`, `P2PGetLedStatusRequest`, `P2PSetLedStatusRequest`, `P2PGetRealtimeDataRequest`, `P2PGetWiFiStatusRequest`, `P2POtaRemoteUpgradeRequest`, `P2POtaUpgradeProgressRequest`, `P2PRegistrationStatusRequest`, `P2PSetAccountIdRequestRequest`, `P2PSetCameraPasswordRequest`, `P2PSetDasaRequest`, `P2PSetSessionUuidRequest`, `P2PSetVideoParamsRequest`, `P2PStartLiveAudioStreamRequest`, `P2PStopLiveAudioStreamRequestRequest`, `P2PStartLiveVideoStreamRequest`, `P2PStopLiveVideoStreamRequest`, `P2PStartSpeakerStreamRequest`, `P2PStopSpeakerStreamRequest`.
  - Audio player commands (`com.owletcare.camera.tutk` / Care+ `x1`): `CameraAudioPlayerSetRequest`, `CameraAudioPlayerSetQueueRequest`, `CameraAudioPlayerEnqueueTrackRequest`, `CameraAudioPlayerTransportRequest` with `CameraAudioPlayerTrackDto/QueueItem/StateDto` (white-noise/music playback on camera speaker).
  - Care+ telemetry names (`w1/v0.java` `TimedConnect`) reveal the connect sequence timing buckets: `authDataDuration`, `connectDuration`, `sessionInfoDuration`, `authenticationDuration`, `deviceInfoDuration`, `sessionUuidDuration`, `accountIdDuration` — i.e. session → session info → auth data (`P2PSetSessionUuidRequest`/`P2PSetAccountIdRequestRequest`) → device info.
- **Camera live channel** (`nbd.java`, `wbd.java`, `ye4.java`, `cp2.java`):
  - `LiveCamera` starts a session (`startSession`), then `startChannel()` creates `wbd(session, password, 0, controlServiceProvider, videoControllerProvider, liveCamera, clientId)` and `start()`.
  - Channel obtains an authID (`obtainedAuthID(authID)`), starts audio/video/speaker loops, polls telemetry (`startTelemetryDataTimer`), sends account ID (`P2PSetAccountIdRequestRequest`) if supported, reads/sets notifications (`GetNotifications`/`SetNotifications`: `type, enabled, threshold, timeBefore, coolDown, timeBetween, calibratedValue, clipsEnabled`).
  - Camera capabilities (`ow2` flags) include `UnifiedRealtimeData` (triggers `xag` vs `zag` telemetry parser), `NoFlag`, etc.
  - Audio: AAC via `MediaCodec` (`t1/f.java` Care+), `AudioRecord` for speaker/mic, gain/echo settings; white noise via app-supplied tracks.
  - `P2P` module notes: `CameraSDK` uses `TUTK` error codes (`jsl` enum in Dream, `TutkResponseCode`/`TutkError` in Care+), logs `CameraSDK connection has taken X seconds` and `IOTC_Connect_ByUIDEx` result.

### 7.3 Camera telemetry / environment data (live)
Camera properties in Dream (`defpackage`): a `property()` map of typed values (`b83` subclasses, `nbd.properties`/`wbd`):
| Property class | Field(s) | Meaning |
|---|---|---|
| `z73` | `tempCelsius` (int) | room temperature |
| `n73` | `humidityPercent` (int) | room humidity |
| `s73` | `decibels` (int) | room noise |
| `v73` | `brightness` (int) | ambient/light brightness |
| `u73` | `rssi` (int) | Wi-Fi RSSI |
| `a83` | `dasaSetting` (xb6), `resolution` (aki) | DASA on/off, video resolution |
| `i73` | `audioState` (fu0 On/Off) | audio/mic state |
| `q73` | `speakerOn` (jbl On/Off) | speaker |
| `t73` | `cry` (jbl) | cry detection enabled |
| `y73` | `lightOn` (jbl) | night light |
| `k73` | `on` (jbl) | camera on/off |
| `j73,l73,m73,o73,p73,r73,w73,x73` | singleton markers | event/ack markers (camera on/off, audio, etc.) |

- Home card `bma.java` reads `liveCamera.property(z73::class)` (temp), `s73` (noise), `n73` (humidity), `liveCamera.getNoiseEnabled()`, `getHumidityEnabled()`, and classifies comfort ranges (`d83.getTemperatureRange`, `d83.getHumidityRange` → `hzl.Hot/Cold`, `t4b.Humid/Dry`).
- Historical environmental data comes from `ApiInsights.cameraSummary` (`EnvironmentInsights` — room temperature/humidity/noise daily/hourly/weekly stats, §5.7) served by `GET v2/accounts/{id}/profiles/{pid}/insights?cameraSummary=true&sleepSummary=…`.

### 7.4 Cloud clips (AWS Kinesis Video) — list, play, download
**Clip list** (Owlet REST — see §5.5) returns per clip: `kinesisVideoStream` (KVS stream name), `startTime`, `endTime`, `expireTime`, `name`, `service`, `event` (`eventType`, `deviceType`, `profile`, `serviceType`, `createTime`, …), `isPremium`.

**Playback / download** (`work/jadx-dream/sources/defpackage/o31.java`, `i41.java`, `w41.java`, `k0g..q0g`, `j31`, `i31`, `m31`, `l31`, `h31`; Care `o2/c.java`, `o2/a.java`, `o2/b.java`, `o2/f.java`, `o2/g.java`):
1. Clip timestamps parsed with `SimpleDateFormat("yyyy-MM-dd'T'HH:mm:ssZ")` — note: no milliseconds.
2. `KinesisVideoClient.GetDataEndpoint(StreamName=<kinesisVideoStream>, APIName=GET_HLS_STREAMING_SESSION_URL)` → data endpoint host (cached per `accountId:streamName`; Dream `w41.d`, Care `o2/c.b`).
3. **Streaming (HLS):** `KinesisVideoArchivedMediaClient.GetHLSStreamingSessionURL` with `StreamName`, `HLSFragmentSelector{TimestampRange{StartTimestamp, EndTimestamp}}` / `PlaybackMode` (Dream `w41`/`i31`/`m31`; `p89(byte 6)` builder with `sb0`=GET_HLS_STREAMING_SESSION_URL; Care `o2/b`). Returned HLS URL is loaded by ExoPlayer/Media3.
4. **Download:** `KinesisVideoArchivedMediaClient.GetClip(StreamName, ClipFragmentSelector{ClipTimestampRange{StartTimestamp, EndTimestamp}})` → MP4 payload written to `File.createTempFile("owlet_clip", ".tmp")` (Dream `i31`, `l31`, `h31`; Care `o2/a` `GetClipRequest`).
5. AWS archive SDKs: Dream bundles AWS Kotlin SDK (`aws.sdk.kotlin.services.kinesisvideo`, `…kinesisvideoarchivedmedia`, `aws.smithy.kotlin`) and endpoint providers (`https://kinesisvideo.{region}.amazonaws.com`, `https://kinesisvideo-fips.*`); Care/Care+ bundle AWS Java SDK v1 (`com.amazonaws.services.kinesisvideo`, `…kinesisvideoarchivedmedia`, plus unused `kinesisvideo` signaling client).
6. Care/Care+ additionally bundle the **Kinesis Video Producer** SDK (Java `com.amazonaws.kinesisvideo.producer.*` + `libKinesisVideoProducerJNI.so`) used to ingest/produce KVS streams; in Care it is initialised through DI (`com.owletcare.ormazd.di.OrmazdModuleKt` exposes `AWSCredentialsProvider`/`AWSKinesisVideoClient` bindings). The app-side usage is inside the camera relay code (obfuscated); the JNI lib is loaded by `NativeKinesisVideoProducerJni` as `"KinesisVideoProducerJNI"`.

**Cry events / reports:**
- `ApiCryEvent` carries `kinesisVideoStream`, `startTime`, `endTime`, `duration`, `roomTemp`, `thumbnail`.
- `ApiCryReport` (in `ApiInsights.cryReport`) aggregates `cryEvents`, `totalCryEvents`, `nightQuality`, `nightQualityGrade`, `quietTime`, `roomTemperature`, `roomHumidity`, `cryInsight`, `nightWindowStart/End`, `reportDateStart`.
- Cry event video is fetched the same way (KVS stream via `GetClip`/`GetHLSStreamingSessionURL`).

**Live view UX:** `VideoMaximizedActivity`, `GlobalVideoMaximizedActivity`, `CameraView`, Picture-in-Picture, `BackgroundAudioService`, deep link `owletcare://home/liveSleep/`, `SleepLiveActivityReceiver` (Android Live Updates/PiP tile), and `camera_v3_*` setup screens.

---

## 8. Environmental / vitals monitoring summary

| Data | Source | Transport / endpoint |
|---|---|---|
| Live SpO2, HR, movement, skin temp, perfusion index, battery, alerts, thresholds, sleep state, body position | Sock → Ayla cloud → app | Ayla property `REAL_TIME_VITALS` (JSON `RealTimeData`), pushed via Ayla DSS v2 MQTT (`AYLA_EVENTS/{clientId}/#`) or polled (`apiv1/devices.json`) / LAN |
| Sock commands (alarm thresholds/mask, pause alerts, preview alerts, base station on/off, monitoring recovery) | App → sock | Ayla property writes: `SETTINGS_CMD`, `ALRT_PAUSE_CMD`, `PREVIEW_ALERT_CMD`, `BASE_STATION_ON_CMD`, `APP_CMD_REQUEST` |
| Sock history vitals | Owlet backend | `GET https://vital-data{env}.owletdata.com/v1/accounts/{accountKey}/profiles/{id}/vitals?startTime=&endTime=&resolution=600&version=`; availability: `…/dates?startDate=&endDate=&timeZone=&version=` |
| Sock sleep history / body positions / graphs | Owlet backend | `GET https://sleep-data{env}.owletdata.com/v1/accounts/{accountKey}/profiles/{id}/sleep?startTime=&endTime=&timeZone=&version=&returnBodyPositions=true`; `GET v1/accounts/{id}/profiles/{pid}/sleep-sessions`; `GET v2/…/sleep-window`; `POST …/sleep-predictions/{id}:notYet` |
| Sleep/health insights, morning reports, cry report, camera/env summary | Owlet backend | `GET v2/accounts/{id}/profiles/{pid}/insights?…&healthSummary=true&sleepSummary=true&morningReports=true&cameraSummary=true&cryReports=true` |
| LLM morning report | Owlet backend | `GET v1/llm/feature/morningreport/accounts/{id}/profiles/{pid}?day=` |
| Camera room temp / humidity / noise / brightness / RSSI (live) | Camera → TUTK IOCtrl JSON telemetry → app | `P2PGetRealtimeDataRequest`; `LiveCamera` property map (`z73`, `n73`, `s73`, `v73`, `u73`) |
| Camera room environment history | Owlet backend | `GET v2/accounts/{id}/profiles/{pid}/insights?cameraSummary=true` (`EnvironmentInsights`, `EnvironmentInsightsDay`, `EnvironmentInsightDetail`) |
| Thermometer readings | BLE thermometer → app → backend | `ThermometerReadingService` (`thermometer-sync` foreground service, `ThermometerReadingSyncCoordinator`), uploaded as events: `POST v2/accounts/{id}/events` (`ApiCreateEventRequestBody.temperature`, `temperatureUnit`, `readingSource`) |
| Body-position events | App/backend | `POST v2/accounts/{id}/events` (`ApiCreateBodyPositionEventRequestBody`) |
| Device registration / OTA events | App | `POST v2/accounts/{id}/events` (`ApiCreateDeviceRegistrationEventRequest`), `POST sock/{dsn}`, `POST v2/dsns/{dsn}:otaCheck`, `POST v2/accounts/{id}/tracks` |

---

## 9. Notifications, Firebase data layout, misc

### 9.1 Push notifications
- Firebase Cloud Messaging (`FirebaseMessagingService` subclass in `com.owletcare.owletcare.notifications`), notification channels, `PushNotificationNetworker`.
- `PushNotificationNetworker` endpoints (Bearer Firebase token):
  - `POST https://trigger-wrapper{env}.owletdata.com/notifications/{dsn}/triggers/`
  - `POST https://trigger-wrapper{env}.owletdata.com/notifications/{dsn}/trigger_apps/`
  - `GET https://accounts{env}.owletdata.com/v1/clients/{clientID}`
  - `GET/POST/PATCH …/v1/accounts/{accountId}/services/{serviceId}/clients/{clientId}`
- Notification preferences (per profile): `GET/PATCH v2/clients/{clientId}/notification-preferences/profiles/{profileId}`; preference types include `recoveryThreshold`.
- Notification history stored in RTDB `notificationsHistory/{id}` (`Reference.NotificationsHistory`).
- Local/system notifications for sock alerts (`LOW_OX_ALRT`, `HIGH_HR_ALRT`, `SOCK_DISCON_ALRT`, `CRIT_BATT_ALRT`, etc. mirrored in y81 property enum).

### 9.2 Firebase Realtime Database & Firestore
- RTDB instances: `https://owletcare-prod.firebaseio.com` (others per env, §3.3).
- Reference nodes (from `Reference`/`ReferenceKt` d2 metadata in Dream `smali_classes3/com/owletcare/owletcore/firebase/`): `accounts`, `accountUsers`, `devices`, `services`, `serviceUsers`, `tips`, `appLogging`, `versions`, `notificationsHistory`, `Age`.
  - Typed models: `Reference.Account{id, serviceKeys, serviceUserKeys, careNpsSubmittedAt, dreamNpsSubmittedAt}`, `Reference.User`, `Reference.Service`, `Reference.Device{id, accountKey, active, aylaEnvironment, connect, dsn, model, name, sdSize, streamQuality, type, version}`, `Reference.Monitoree{id, accountKey, … ChildMonitoree{weight, gender, isFirstChild, nicuStay, nightWindowStart, races, relationship, shouldDisplayCarousel, sock4EducationComplete}, MomMonitoree{numberPriorPregnancies, nickname, isHighRisk, highRiskItems, isDueDateConfirmed}}`, `Reference.Tip`, `Reference.TipId{age, tipId}`, `Reference.NotificationsHistory{accountKey, id, serviceNotificationsHistory}`, `Reference.AppLogging{versions}`, `Reference.Avatar{childId, filename, timestamp}`, `Reference.Link{copy, url}`.
- Firestore collections (`ReferenceKt.getFirestoreReference`): `appLogging/versions`, `accountUsers/{id}`, `services/{id}`, `serviceUsers/{id}`, `tips/{id}`, `accounts/{id}`, `devices/{id}`, `notificationsHistory/{id}`.
- Storage buckets: `owletcare-{prod,dev,staging,prod-eu}.appspot.com`; paths for child profile photos/avatars.

### 9.3 Other SDKs / third-party endpoints (not Owlet APIs)
RevenueCat (`api.revenuecat.com`, `a.revenue.cat`), Braze, Sentry (`o4509647209103360.ingest.us.sentry.io`), Leanplum, Split (`auth.split.io`), Klaviyo, Firebase Analytics/Crashlytics/Remote Config/App Distribution, Google Play/Advertising ID, Facebook SDK/Custom Tabs, Tencent WeChat OpenSDK, ZXing, ExoPlayer/Media3, OkHttp/Retrofit/Moshi, Kodein DI, Coroutines, Glide, BouncyCastle/Conscrypt, slf4j, snakeyaml, NanoHTTPD, jTime (desugaring). These appear in `work/dream-urls-raw.txt` and should not be confused with Owlet endpoints.

---

## 10. Security-relevant observations

- Hard-coded Ayla `app_id`/`app_secret` pairs for all environments (Dream/Care+/Care) and hard-coded **TUTK SDK license key** in `OwletCareApp` (both Dream and Care).
- Hard-coded Firebase API keys/app ids for all environments (normal for Firebase but usable for password sign-in against Identity Toolkit with email enumeration/credential stuffing protections only server-side).
- Hard-coded AWS account IDs/role ARNs; temporary AWS credentials are derived from the user's Firebase ID token via STS `AssumeRoleWithWebIdentity` — anyone with a valid Firebase token for the project can obtain KVS-restricted credentials for the role (scoped by IAM policy, presumably to that account's streams).
- Ayla auth relies on a short-lived `mini_token` minted from the Firebase ID token (`/mini/`) and exchanged with the embedded app secret (`provider: "owl_id"`); no separate Ayla password is set by the user.
- `usesCleartextTraffic=true` with a network security config that allows cleartext to `192.168.0.1` (Ayla SoftAP provisioning AP). Camera setup QR code contains Wi-Fi SSID/password plus auth/registration tokens (`{"s","p","l","a","r","u"}`) — anyone reading the QR can join the Wi-Fi and authenticate to the camera.
- Ayla TUTK P2P auth uses `admin` + KMS-issued `authKey` as the AV channel password, and session connect uses the same `authKey` (`IOTC_Connect_ByUIDEx`).
- Owlet REST uses Firebase ID tokens as bearer tokens; account IDs equal Firebase UIDs.
- `MockSockDataActivity` (debug drawer) allows injecting fake sock telemetry in Dream.
- Sensitive logging: `end`/`end.a` logging includes mini-token failures, camera error logs, etc.; body logging interceptor (`h/g`).

---

## 11. Differences between the three apps (summary)

| Area | Owlet Care 3.25.0 | Owlet Care+ 3.32.0 | Owlet Dream 3.56.1 |
|---|---|---|---|
| Base | legacy Care codebase (`com.owletcare.owletcare`) | Care-like codebase with Dream-era configs | rewrite with Compose + Camera SDK v2 (`cam/core`) |
| API interfaces | `e/a,k,n,p,r,s` (v2 accounts/events/profiles/services/sleep-window/tips) + `x1/q` dynamic calls | `d1/b,c0,e0,n,p,s,t,x,z` (adds clips, devices, tracks, otaCheck, consent, sleep-window, tips) | 13 Retrofit interfaces (`sb,sgh,yij,vb8,h67,vf0,u8k,x9k,yi5,enm,red,izb`) + dynamic networker |
| Ayla app IDs | `android-sso-*` / `sso-prod-3g-id` | Dream IDs (`owlet-dream-app-*`) | Dream IDs (`owlet-dream-app-*`) |
| Ayla sign-in | `g2/i0` (owl_id token_sign_in), `g2/n0` FSM | `j1`/`m1` | `g81` + `k81` + `t81` FSM |
| Native libs | TUTK + `libKinesisVideoProducerJNI.so` + `libconscrypt_jni.so` | **none** | TUTK only (+ sentry) |
| KVS | AWS Java SDK v1 + Producer JNI (HLS/GetClip + produce) | AWS Java SDK v1 present in smali | AWS Kotlin SDK (GetDataEndpoint, GetClip, GetHLSStreamingSessionURL) |
| Camera setup | QR (v1/v2), KMS `camera-kms`, firmware updates | same-ish camera core | v1/v2 TUTK + v3 BLE setup (`CameraV3*` fragments), QR JSON with registration token |
| Insights / LLM morning report | not present | not present | present (`/insights` flags, `v1/llm/feature/morningreport/...`) |
| Sleep sessions / window / predictions | sleep-window only | sleep-window | full (`sleep-sessions`, `sleep-window`, `sleep-predictions/:notYet`) |
| Environmental insights | not present | present (models exist) | present (cameraSummary) |
| Thermometer | no | no | yes (`ThermometerReadingService`, `ApiServiceDevice$Thermometer`) |
| Consent API | no | yes (`/consent`) | yes |
| Clips v2 | v2 accounts/{id}/clips | v2 accounts/{id}/profiles/{pid}/clips | v2 accounts/{id}/profiles/{pid}/clips |
| Device info/OTA | – | GET/PATCH `/v2/dsns/{dsn}/information`, `:otaCheck`, `/tracks` | `:otaCheck`, `/tracks`, `/devices` |

---

## 12. Gaps / not fully resolved

- `devices-public{env}.owletdata.com` — a Retrofit client is constructed in `x78.java` with interceptors but no concrete endpoint paths were recovered (likely used for public device metadata).
- Camera V3 setup protocol details (BLE GATT UUIDs/characteristics, pairing commands) live in Compose/setup obfuscated classes that JADX did not fully decompile; only fragment names, state classes and `CameraV3SetupAction` action payloads were recovered (`ssid`, `password`, `tutkid`, `password`, `authKey`, `audio`, `listener`).
- The Dream camera SDK obfuscated classes (IOCtrl JSON field schemas beyond command names, live video frame demuxing) are only partially readable; the Care+ `t1/u1/v1/w1/x1` camera-library tree gives the clearer view of the same TUTK protocol (TutkSdk, session/channel auth, audio, telemetry).
- Care+ source tree was only ~94 % decompiled by JADX (process ended before completion); enough of `com/owletcare` and `d1`/`u1`/`w1`/`x1` is available for the facts cited.
- Exact KVS stream naming convention (how `kinesisVideoStream` is generated from DSN/profile) is server-side; the app only consumes the field.
- The Care camera relay (TUTK → Kinesis Video Producer) implementation is in heavily obfuscated packages; the Java Producer SDK and native JNI presence is confirmed, but the exact frame-forwarding pipeline was not traced byte-for-byte.

---

## 13. Artifact index

- `apps/owlet-dream-3.56.1.xapk`, `apps/owlet-care-3.25.0.xapk`, `apps/owlet-care-plus-3.32.0.apk` — originals.
- `extracted/{dream,care,careplus}/` — unpacked XAPK/APK contents.
- `work/apk-{dream,care,careplus}/` — apktool decodes (smali, manifest, resources, assets).
- `work/jadx-{dream,care,careplus}/sources/` — JADX output.
- `work/dream-api-full.txt`, `work/dream-api-interfaces.txt` — Owlet v2 API extraction.
- `work/apk-{dream,care,careplus}-const-{paths,urls}.txt`, `work/dream-urls-raw.txt` — smali string/URL extracts.
- `work/logs/` — jadx/apktool logs.
- Key source files cited in the text: `work/jadx-dream/sources/defpackage/{t81,k81,g81,g81-related r81,x78,w41,o31,i41,i31,q0g,msl,oid,o5b,jkj,cp2,nbd,wbd,w78,fp,fck,v71,sb1}.java`, `work/jadx-dream/sources/com/owletcare/cam/core/{d,k}.java`, `work/jadx-dream/sources/com/owletcare/owletcore/firebase/Reference*.java`, `work/jadx-dream/sources/com/owletcare/smartsock/ayla/state/*`, `work/jadx-dream/sources/com/owletcare/api/*`, `work/jadx-care/sources/{i/a,g2/n0,g2/q0,x1/q,x1/y,k2/e,o2/a,o2/b,o2/c,o2/g,o2/f}.java`, `work/jadx-careplus/sources/{u1/a,w1/g1,t1/f,x1/p,com/owlet/tutk/TutkSdk}.java`, `work/apk-dream/smali/com/aylanetworks/aylasdk/mqtt/*.smali`, `work/jadx-care/sources/com/aylanetworks/aylasdk/**`.
