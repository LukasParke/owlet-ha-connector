"""The Owlet Connect integration.

Connects Home Assistant to an Owlet account (Dream Sock / SmartSock /
thermometer / camera environment summaries) using the same cloud APIs as the
Owlet Android apps:

* Firebase Authentication + Owlet v2 REST API for profiles, sleep insights,
  sleep sessions, predicted sleep windows, room-environment summaries and
  recorded camera clips.
* Ayla Networks cloud (optional) for live sock telemetry
  (``REAL_TIME_VITALS``) and base-station control.
* AWS STS + Kinesis Video (optional) to stream the latest recorded camera clip
  and decode a still frame from it.
"""

from __future__ import annotations

import logging
from pathlib import Path

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_EMAIL, CONF_PASSWORD, Platform
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed, ConfigEntryNotReady
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .alerts import OwletAlertsCoordinator
from .api import (
    OwletAccountNotFoundError,
    OwletApiClient,
    OwletApiError,
    OwletAuthError,
)
from .audio import async_register_audio_view
from .aws import OwletAwsClient
from .ayla import OwletAylaClient
from .bridge import OwletBridgeCoordinator, normalize_bridge_url
from .const import (
    CONF_AUTO_PREPARE_NATIVE,
    CONF_BACKFILL,
    CONF_BRIDGE_URL,
    CONF_ENABLE_AYLA,
    CONF_ENABLE_CLIPS,
    CONF_LIVE_STREAM_URL,
    CONF_NATIVE_AUDIO,
    CONF_NATIVE_IDLE_TIMEOUT,
    CONF_NATIVE_KEEP_WARM,
    CONF_NATIVE_SENSORS,
    CONF_NATIVE_VIDEO,
    CONF_REGION,
    DEFAULT_AUTO_PREPARE_NATIVE,
    DEFAULT_BACKFILL,
    DEFAULT_BRIDGE_URL,
    DEFAULT_ENABLE_AYLA,
    DEFAULT_ENABLE_CLIPS,
    DEFAULT_LIVE_STREAM_URL,
    DEFAULT_NATIVE_AUDIO,
    DEFAULT_NATIVE_IDLE_TIMEOUT,
    DEFAULT_NATIVE_KEEP_WARM,
    DEFAULT_NATIVE_SENSORS,
    DEFAULT_NATIVE_VIDEO,
    ENVIRONMENTS,
    MAX_NATIVE_IDLE_TIMEOUT,
    MIN_NATIVE_IDLE_TIMEOUT,
)
from .coordinator import (
    OwletAylaCoordinator,
    OwletCloudCoordinator,
    OwletRuntimeData,
)
from .entity import account_device_info
from .native.acquire import async_prepare_runtime as async_prepare_native_runtime
from .native.cloud import NativeCloudAdapter
from .native.manager import OwletRuntimeManager
from .statistics_backfill import async_backfill_runtime

_LOGGER = logging.getLogger(__name__)

PLATFORMS: list[Platform] = [
    Platform.SENSOR,
    Platform.BINARY_SENSOR,
    Platform.SWITCH,
    Platform.CAMERA,
    Platform.BUTTON,
]


async def async_migrate_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Migrate v1 config entries to v2 (audio enabled by default)."""
    if entry.version < 2:
        data = dict(entry.data)
        options = dict(entry.options)
        # In v1 native audio was experimental and off by default. It now works
        # with the Owlet camera audio stream, so carry existing entries over to
        # audio-on while keeping the option to switch back to video-only.
        data[CONF_NATIVE_AUDIO] = True
        if CONF_NATIVE_AUDIO in options:
            options[CONF_NATIVE_AUDIO] = True
        hass.config_entries.async_update_entry(
            entry, data=data, options=options, version=2
        )
        _LOGGER.debug("Migrated Owlet Connect entry %s to version 2", entry.entry_id)
    return True


async def _async_prepare_native_runtime(
    hass: HomeAssistant,
    runtime: OwletRuntimeData,
    manager: OwletRuntimeManager,
    profile_id: str,
    allow_acquire: bool,
) -> None:
    """Acquire (if needed), prepare and probe the native runtime in background."""
    try:
        await async_prepare_native_runtime(
            hass,
            runtime,
            manager,
            profile_id,
            allow_acquire=allow_acquire,
        )
    except Exception as err:  # noqa: BLE001 - native video is optional
        _LOGGER.warning(
            "Native video runtime preparation failed for profile %s: %s",
            profile_id,
            err,
        )


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Set up Owlet Connect from a config entry."""
    region = entry.data[CONF_REGION]
    environment = ENVIRONMENTS.get(region)
    if environment is None:
        raise ConfigEntryNotReady(f"Unsupported Owlet region: {region}")

    session = async_get_clientsession(hass)
    client = OwletApiClient(
        session,
        environment,
        entry.data[CONF_EMAIL],
        entry.data[CONF_PASSWORD],
        language=getattr(hass.config, "language", None),
    )

    # Validate the stored credentials / account before setting up platforms.
    try:
        await client.async_login()
        await client.async_get_account()
    except OwletAuthError as err:
        raise ConfigEntryAuthFailed(str(err)) from err
    except (OwletAccountNotFoundError, OwletApiError) as err:
        raise ConfigEntryNotReady(str(err)) from err

    cloud = OwletCloudCoordinator(hass, entry, client)
    await cloud.async_config_entry_first_refresh()

    ayla: OwletAylaCoordinator | None = None
    enable_ayla = entry.options.get(
        CONF_ENABLE_AYLA, entry.data.get(CONF_ENABLE_AYLA, DEFAULT_ENABLE_AYLA)
    )
    if enable_ayla:
        ayla_client = OwletAylaClient(session, environment, client.async_get_id_token)
        ayla_coordinator = OwletAylaCoordinator(hass, entry, ayla_client)
        try:
            await ayla_coordinator.async_refresh()
        except ConfigEntryAuthFailed:
            raise
        except Exception as err:  # noqa: BLE001 - Ayla is optional live telemetry
            _LOGGER.warning(
                "Initial Ayla live telemetry refresh failed (will retry): %s", err
            )
        else:
            if not ayla_coordinator.last_update_success:
                _LOGGER.warning(
                    "Initial Ayla live telemetry refresh failed (will retry): %s",
                    ayla_coordinator.last_exception,
                )
            else:
                _LOGGER.debug(
                    "Ayla live telemetry available for %d sock(s)",
                    len(ayla_coordinator.data or {}),
                )
        ayla = ayla_coordinator

    aws: OwletAwsClient | None = None
    enable_clips = entry.options.get(
        CONF_ENABLE_CLIPS, entry.data.get(CONF_ENABLE_CLIPS, DEFAULT_ENABLE_CLIPS)
    )
    if enable_clips:
        # Used for camera clips: STS AssumeRoleWithWebIdentity with the
        # Firebase ID token + Kinesis Video GetClip / GetHLSStreamingSessionURL.
        aws = OwletAwsClient(session, client.async_get_id_token)

    live_stream_url = (
        str(
            entry.options.get(
                CONF_LIVE_STREAM_URL,
                entry.data.get(CONF_LIVE_STREAM_URL, DEFAULT_LIVE_STREAM_URL),
            )
            or ""
        ).strip()
        or None
    )
    bridge_url = normalize_bridge_url(
        entry.options.get(
            CONF_BRIDGE_URL,
            entry.data.get(CONF_BRIDGE_URL, DEFAULT_BRIDGE_URL),
        )
    )
    bridge: OwletBridgeCoordinator | None = None
    if bridge_url:
        bridge = OwletBridgeCoordinator(hass, entry, session, bridge_url)
        try:
            await bridge.async_refresh()
        except Exception as err:  # noqa: BLE001 - bridge is optional live video
            _LOGGER.warning(
                "Initial Owlet bridge refresh failed (will retry): %s", err
            )
        else:
            if not bridge.last_update_success:
                _LOGGER.warning(
                    "Initial Owlet bridge refresh failed (will retry): %s",
                    bridge.last_exception,
                )
            else:
                _LOGGER.debug(
                    "Owlet bridge available with %d camera(s)",
                    len(bridge.data.cameras) if bridge.data else 0,
                )

    runtime = OwletRuntimeData(
        entry_id=entry.entry_id,
        client=client,
        cloud=cloud,
        ayla=ayla,
        aws=aws,
        live_stream_url=live_stream_url,
        bridge=bridge,
        backfill_enabled=bool(
            entry.options.get(
                CONF_BACKFILL,
                entry.data.get(CONF_BACKFILL, DEFAULT_BACKFILL),
            )
        ),
    )

    # Camera alert events (cry, sound, motion, room comfort) polled separately
    # from the slower cloud summary so notification automations are timely.
    alerts = OwletAlertsCoordinator(hass, entry, client, cloud)
    try:
        await alerts.async_config_entry_first_refresh()
    except ConfigEntryAuthFailed:
        raise
    except Exception as err:  # noqa: BLE001 - alerts are optional
        _LOGGER.warning(
            "Initial camera alert refresh failed (will retry): %s", err
        )
    runtime.alerts = alerts

    # Native TUTK live streaming: one runtime manager per camera DSN. The
    # helper binaries are downloaded from our pinned helper release and the
    # proprietary ThroughTek libraries come from a user-supplied .owletcam
    # package (prepared from an Owlet Android app the user owns).
    native_enabled = bool(
        entry.options.get(
            CONF_NATIVE_VIDEO,
            entry.data.get(CONF_NATIVE_VIDEO, DEFAULT_NATIVE_VIDEO),
        )
    )
    runtime.auto_prepare_native = bool(
        entry.options.get(
            CONF_AUTO_PREPARE_NATIVE,
            entry.data.get(CONF_AUTO_PREPARE_NATIVE, DEFAULT_AUTO_PREPARE_NATIVE),
        )
    )
    if native_enabled and cloud.data is not None:
        native_root = Path(hass.config.path("owlet_connect")) / "native"
        runtime.native_root = native_root
        adapter = NativeCloudAdapter(client, session)
        enable_audio = bool(
            entry.options.get(
                CONF_NATIVE_AUDIO,
                entry.data.get(CONF_NATIVE_AUDIO, DEFAULT_NATIVE_AUDIO),
            )
        )
        enable_sensors = bool(
            entry.options.get(
                CONF_NATIVE_SENSORS,
                entry.data.get(CONF_NATIVE_SENSORS, DEFAULT_NATIVE_SENSORS),
            )
        )
        keep_warm = bool(
            entry.options.get(
                CONF_NATIVE_KEEP_WARM,
                entry.data.get(CONF_NATIVE_KEEP_WARM, DEFAULT_NATIVE_KEEP_WARM),
            )
        )
        try:
            idle_timeout = float(
                entry.options.get(
                    CONF_NATIVE_IDLE_TIMEOUT,
                    entry.data.get(
                        CONF_NATIVE_IDLE_TIMEOUT, DEFAULT_NATIVE_IDLE_TIMEOUT
                    ),
                )
            )
        except (TypeError, ValueError):
            idle_timeout = float(DEFAULT_NATIVE_IDLE_TIMEOUT)
        idle_timeout = max(
            float(MIN_NATIVE_IDLE_TIMEOUT),
            min(float(MAX_NATIVE_IDLE_TIMEOUT), idle_timeout),
        )
        runtime.native_keep_warm = keep_warm
        runtime.native_cloud_adapter = adapter
        managers_by_dsn: dict[str, OwletRuntimeManager] = {}
        for profile_id, profile in cloud.data.profile_data.items():
            if not profile.has_camera or not profile.camera_dsn:
                continue
            manager = managers_by_dsn.get(profile.camera_dsn)
            if manager is None:
                manager = OwletRuntimeManager(
                    hass,
                    root=native_root,
                    client=adapter,
                    camera_identifier=profile.camera_dsn,
                    keep_warm=keep_warm,
                    idle_disconnect_timeout=idle_timeout,
                    no_frame_timeout=15.0,
                    reconnect_backoff=30.0,
                    enable_audio=enable_audio,
                    enable_local_sensors=enable_sensors,
                )
                try:
                    await manager.async_refresh_proprietary_state()
                except Exception as err:  # noqa: BLE001
                    _LOGGER.debug(
                        "Could not inspect native runtime files: %s", err
                    )
                managers_by_dsn[profile.camera_dsn] = manager
            runtime.native_managers[profile_id] = manager

    if runtime.alerts is not None:
        for profile_id, manager in runtime.native_managers.items():
            runtime.alerts.attach_live_manager(profile_id, manager)

    entry.runtime_data = runtime

    # Create the account ("hub") device so profile and sock devices can
    # reference it as their via_device.
    dr.async_get(hass).async_get_or_create(
        config_entry_id=entry.entry_id, **account_device_info(runtime)
    )

    async_register_audio_view(hass)

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)

    # Prepare/probe the native runtime automatically in the background. When no
    # package has been staged yet and auto-prepare is enabled, the integration
    # downloads the pinned Owlet Dream bundle from APKPure, verifies the
    # ThroughTek library hashes, caches the extracted libraries (and qemu-aarch64
    # on x86_64) privately and then probes the helper - no manual prep needed.
    scheduled_managers: set[int] = set()
    for profile_id, manager in runtime.native_managers.items():
        if id(manager) in scheduled_managers:
            continue
        try:
            present = manager.snapshot.proprietary_files_present
        except Exception:  # noqa: BLE001
            present = False
        if not present and not runtime.auto_prepare_native:
            continue
        scheduled_managers.add(id(manager))
        hass.async_create_background_task(
            _async_prepare_native_runtime(
                hass,
                runtime,
                manager,
                profile_id,
                allow_acquire=runtime.auto_prepare_native,
            ),
            f"owlet_connect_native_prepare_{entry.entry_id}_{profile_id}",
        )

    # Backfill long-term statistics from Owlet's hourly/daily history once the
    # sensor entities exist, and again after every successful cloud refresh
    # (only new/changed points are imported).
    if runtime.backfill_enabled and "recorder" in hass.config.components:

        def _schedule_backfill() -> None:
            hass.async_create_task(async_backfill_runtime(hass, runtime))

        _schedule_backfill()
        entry.async_on_unload(runtime.cloud.async_add_listener(_schedule_backfill))

    entry.async_on_unload(entry.add_update_listener(_async_update_listener))
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Unload an Owlet Connect config entry."""
    runtime: OwletRuntimeData | None = entry.runtime_data
    unloaded = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unloaded and runtime is not None:
        if runtime.alerts is not None:
            runtime.alerts.async_close()
        if runtime.bridge is not None:
            await runtime.bridge.async_shutdown()
        for manager in set(runtime.native_managers.values()):
            try:
                await manager.async_shutdown()
            except Exception as err:  # noqa: BLE001
                _LOGGER.debug("Native runtime shutdown failed: %s", err)
    return unloaded


async def _async_update_listener(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Reload the entry when options change."""
    await hass.config_entries.async_reload(entry.entry_id)
