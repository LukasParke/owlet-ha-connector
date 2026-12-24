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

import asyncio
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

    # Validate the stored credentials before setting up platforms. The account
    # record itself is fetched in the cloud coordinator's first refresh
    # (concurrently with profiles/services/devices), avoiding a duplicate
    # startup round trip.
    try:
        await client.async_login()
    except OwletAuthError as err:
        raise ConfigEntryAuthFailed(str(err)) from err
    except OwletApiError as err:
        raise ConfigEntryNotReady(str(err)) from err

    startup_tasks: list[asyncio.Task] = []

    async def _cancel_tasks(tasks: list[asyncio.Task]) -> None:
        for task in tasks:
            if not task.done():
                task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

    def _option(key: str, default: object, *, data_fallback: bool = True) -> object:
        value = entry.options.get(key)
        if value is None and data_fallback:
            value = entry.data.get(key)
        return default if value is None else value

    enable_ayla = bool(_option(CONF_ENABLE_AYLA, DEFAULT_ENABLE_AYLA))
    enable_clips = bool(_option(CONF_ENABLE_CLIPS, DEFAULT_ENABLE_CLIPS))
    live_stream_url = (
        str(_option(CONF_LIVE_STREAM_URL, DEFAULT_LIVE_STREAM_URL) or "").strip()
        or None
    )
    bridge_url = normalize_bridge_url(
        _option(CONF_BRIDGE_URL, DEFAULT_BRIDGE_URL)
    )
    native_enabled = bool(_option(CONF_NATIVE_VIDEO, DEFAULT_NATIVE_VIDEO))
    auto_prepare_native = bool(
        _option(CONF_AUTO_PREPARE_NATIVE, DEFAULT_AUTO_PREPARE_NATIVE)
    )
    enable_audio = bool(_option(CONF_NATIVE_AUDIO, DEFAULT_NATIVE_AUDIO))
    enable_sensors = bool(_option(CONF_NATIVE_SENSORS, DEFAULT_NATIVE_SENSORS))
    keep_warm = bool(_option(CONF_NATIVE_KEEP_WARM, DEFAULT_NATIVE_KEEP_WARM))
    backfill_enabled = bool(_option(CONF_BACKFILL, DEFAULT_BACKFILL))
    try:
        idle_timeout = float(
            _option(CONF_NATIVE_IDLE_TIMEOUT, DEFAULT_NATIVE_IDLE_TIMEOUT)
        )
    except (TypeError, ValueError):
        idle_timeout = float(DEFAULT_NATIVE_IDLE_TIMEOUT)
    idle_timeout = max(
        float(MIN_NATIVE_IDLE_TIMEOUT),
        min(float(MAX_NATIVE_IDLE_TIMEOUT), idle_timeout),
    )

    # Ayla live telemetry and the optional Owlet-To-Rtsp bridge are independent
    # of the cloud summary. Start them in the background while the cloud's
    # first refresh runs, so setup latency is bounded by one slow round trip.
    ayla: OwletAylaCoordinator | None = None
    if enable_ayla:
        ayla_client = OwletAylaClient(session, environment, client.async_get_id_token)
        ayla_coordinator = OwletAylaCoordinator(hass, entry, ayla_client)
        ayla = ayla_coordinator

        async def _refresh_ayla(coordinator: OwletAylaCoordinator = ayla_coordinator) -> None:
            try:
                await coordinator.async_refresh()
            except ConfigEntryAuthFailed:
                raise
            except Exception as err:  # noqa: BLE001 - Ayla is optional live telemetry
                _LOGGER.warning(
                    "Initial Ayla live telemetry refresh failed (will retry): %s", err
                )
            else:
                if not coordinator.last_update_success:
                    _LOGGER.warning(
                        "Initial Ayla live telemetry refresh failed (will retry): %s",
                        coordinator.last_exception,
                    )
                else:
                    _LOGGER.debug(
                        "Ayla live telemetry available for %d sock(s)",
                        len(coordinator.data or {}),
                    )

        startup_tasks.append(asyncio.create_task(_refresh_ayla()))

    bridge: OwletBridgeCoordinator | None = None
    if bridge_url:
        bridge = OwletBridgeCoordinator(hass, entry, session, bridge_url)
        bridge_coordinator = bridge

        async def _refresh_bridge(
            coordinator: OwletBridgeCoordinator = bridge_coordinator,
        ) -> None:
            try:
                await coordinator.async_refresh()
            except Exception as err:  # noqa: BLE001 - bridge is optional live video
                _LOGGER.warning(
                    "Initial Owlet bridge refresh failed (will retry): %s", err
                )
            else:
                if not coordinator.last_update_success:
                    _LOGGER.warning(
                        "Initial Owlet bridge refresh failed (will retry): %s",
                        coordinator.last_exception,
                    )
                else:
                    _LOGGER.debug(
                        "Owlet bridge available with %d camera(s)",
                        len(coordinator.data.cameras) if coordinator.data else 0,
                    )

        startup_tasks.append(asyncio.create_task(_refresh_bridge()))

    aws: OwletAwsClient | None = (
        OwletAwsClient(session, client.async_get_id_token) if enable_clips else None
    )

    cloud = OwletCloudCoordinator(hass, entry, client)
    try:
        await cloud.async_config_entry_first_refresh()
    except BaseException:
        await _cancel_tasks(startup_tasks)
        raise

    runtime = OwletRuntimeData(
        entry_id=entry.entry_id,
        client=client,
        cloud=cloud,
        ayla=ayla,
        aws=aws,
        live_stream_url=live_stream_url,
        bridge=bridge,
        backfill_enabled=backfill_enabled,
    )
    runtime.auto_prepare_native = auto_prepare_native
    runtime.native_keep_warm = keep_warm

    # Camera alert events (cry, sound, motion, room comfort) polled separately
    # from the slower cloud summary so notification automations are timely.
    alerts = OwletAlertsCoordinator(hass, entry, client, cloud)
    runtime.alerts = alerts

    async def _refresh_alerts(
        coordinator: OwletAlertsCoordinator = alerts,
    ) -> None:
        try:
            await coordinator.async_config_entry_first_refresh()
        except ConfigEntryAuthFailed:
            raise
        except Exception as err:  # noqa: BLE001 - alerts are optional
            _LOGGER.warning(
                "Initial camera alert refresh failed (will retry): %s", err
            )

    startup_tasks.append(asyncio.create_task(_refresh_alerts()))

    # Native TUTK live streaming: one runtime manager per camera DSN. The
    # helper binaries are downloaded from our pinned helper release and the
    # proprietary ThroughTek libraries come from a user-supplied .owletcam
    # package (prepared from an Owlet Android app the user owns).
    prepare_tasks: list[asyncio.Task] = []
    try:
        if native_enabled and cloud.data is not None:
            native_root = Path(hass.config.path("owlet_connect")) / "native"
            runtime.native_root = native_root
            adapter = NativeCloudAdapter(client, session)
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
                        reconnect_backoff=2.0,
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

        for profile_id, manager in runtime.native_managers.items():
            alerts.attach_live_manager(profile_id, manager)

        # Prepare/probe the native runtime and prewarm the keep-warm camera
        # session right away, in parallel with the remaining startup tasks and
        # platform setup. When the runtime is already cached this connects the
        # camera and fills the loopback GOP before the first viewer opens.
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
            prepare_tasks.append(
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
            )

        if startup_tasks:
            await asyncio.gather(*startup_tasks)
    except BaseException:
        await _cancel_tasks(startup_tasks)
        await _cancel_tasks(prepare_tasks)
        for manager in set(runtime.native_managers.values()):
            try:
                await manager.async_shutdown()
            except Exception as err:  # noqa: BLE001 - best-effort cleanup
                _LOGGER.debug("Native runtime cleanup failed: %s", err)
        raise

    entry.runtime_data = runtime

    # Create the account ("hub") device so profile and sock devices can
    # reference it as their via_device.
    dr.async_get(hass).async_get_or_create(
        config_entry_id=entry.entry_id, **account_device_info(runtime)
    )

    async_register_audio_view(hass)

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)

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
