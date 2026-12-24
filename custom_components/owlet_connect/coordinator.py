"""Data update coordinators for the Owlet Connect integration.

Two coordinators are used:

* ``OwletCloudCoordinator`` polls the Owlet REST API (profiles, insights,
  sleep window, sleep sessions) every ``cloud_interval`` seconds (default 15
  minutes).
* ``OwletAylaCoordinator`` polls the Ayla cloud for the sock's properties
  (``REAL_TIME_VITALS`` on Smart Sock 3 / Dream Sock, individual properties on
  Smart Sock 2) every ``live_interval`` seconds (default 30).
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import UnitOfTemperature
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.update_coordinator import (
    DataUpdateCoordinator,
    UpdateFailed,
)
from homeassistant.util import dt as dt_util

from .api import (
    OwletAccountNotFoundError,
    OwletApiClient,
    OwletApiError,
    OwletAuthError,
)
from .aws import OwletAwsClient
from .ayla import OwletAylaAuthError, OwletAylaClient, OwletAylaError
from .const import (
    CLIP_FULL_PROBE_INTERVAL,
    CLIP_LOOKBACK_DAYS,
    CONF_CLOUD_INTERVAL,
    CONF_ENABLE_CLIPS,
    CONF_LIVE_INTERVAL,
    DEFAULT_CLOUD_INTERVAL,
    DEFAULT_ENABLE_CLIPS,
    DEFAULT_LIVE_INTERVAL,
    DOMAIN,
    RESOURCE_REFRESH_SECONDS,
)
from .extract import (
    ClipInfo,
    extract_clip_metrics,
    extract_cloud_profile,
    live_metrics,
    parse_clips,
    vitals_from_properties,
    vitals_updated_at,
)
from .extract import profile_id as _profile_id
from .extract import profile_name as _profile_name
from .extract import profile_type as _profile_type
from .extract import resource_id as _resource_id

if TYPE_CHECKING:
    from .bridge import OwletBridgeCoordinator

_LOGGER = logging.getLogger(__name__)


def _interval_option(value: Any, default: int) -> int:
    try:
        interval = int(value)
    except (TypeError, ValueError):
        return default
    return interval if interval > 0 else default


# ---------------------------------------------------------------------------
# Cloud data model
# ---------------------------------------------------------------------------
@dataclass
class ProfileCloud:
    """Cloud data + flattened metrics for one child / pregnancy profile."""

    id: str
    name: str
    profile_type: str
    metrics: dict[str, Any]
    groups: set[str]
    raw: dict[str, Any] = field(default_factory=dict)
    clips: list[ClipInfo] = field(default_factory=list)
    has_camera: bool = False
    camera_dsn: str | None = None
    debug: dict[str, Any] = field(default_factory=dict)

    @property
    def latest_clip(self) -> ClipInfo | None:
        return self.clips[-1] if self.clips else None


@dataclass
class OwletCloudData:
    """Data returned by the Owlet REST API."""

    account: dict[str, Any]
    profiles: list[dict[str, Any]]
    services: list[dict[str, Any]]
    devices: list[dict[str, Any]]
    profile_data: dict[str, ProfileCloud]
    debug: dict[str, Any] = field(default_factory=dict)

    def profile_name(self, profile_id: str) -> str:
        profile = self.profile_data.get(profile_id)
        return profile.name if profile else "profile"

    def profile_type(self, profile_id: str) -> str:
        profile = self.profile_data.get(profile_id)
        return profile.profile_type if profile else "CHILD"

    def profile_id_for_dsn(self, dsn: str) -> str | None:
        """Map an Ayla sock DSN to its profile via the account's services."""
        for service in self.services:
            device = service.get("device")
            if not isinstance(device, dict) or device.get("dsn") != dsn:
                continue
            profiles = service.get("profiles")
            if isinstance(profiles, (list, tuple, set)):
                for entry in profiles:
                    if isinstance(entry, str) and entry.strip():
                        return _resource_id(entry, "profiles") or entry.strip()
                    if isinstance(entry, dict):
                        pid = entry.get("id") or _resource_id(
                            entry.get("name"), "profiles"
                        )
                        if isinstance(pid, str) and pid:
                            return pid
        return None


# ---------------------------------------------------------------------------
# Ayla (live sock) data model
# ---------------------------------------------------------------------------
@dataclass
class SockData:
    """Live Ayla data for one sock DSN."""

    dsn: str
    device: dict[str, Any]
    vitals: dict[str, Any] | None = None
    metrics: dict[str, Any] = field(default_factory=dict)
    updated_at: datetime | None = None
    version: int | None = None


@dataclass
class OwletRuntimeData:
    """Everything stored on ``ConfigEntry.runtime_data``."""

    entry_id: str
    client: OwletApiClient
    cloud: OwletCloudCoordinator
    ayla: OwletAylaCoordinator | None = None
    aws: OwletAwsClient | None = None
    # Optional live video: an explicit RTSP/HLS URL or an Owlet-To-Rtsp bridge.
    live_stream_url: str | None = None
    bridge: "OwletBridgeCoordinator | None" = None
    # Camera alert events (cry/sound/motion/room comfort) poller.
    alerts: Any = None
    # Native TUTK live streaming runtime managers, keyed by profile id.
    native_managers: dict[str, Any] = field(default_factory=dict)
    native_root: Any = None
    native_acquire_lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    native_acquire_error: str | None = None
    auto_prepare_native: bool = True
    native_keep_warm: bool = False
    native_cloud_adapter: Any = None
    # Backfill (long-term statistics) state.
    backfill_enabled: bool = True
    backfill_seen: dict[tuple[str, str], tuple[float, float, float]] = field(
        default_factory=dict
    )
    backfill_lock: asyncio.Lock = field(default_factory=asyncio.Lock)


def _camera_services_by_profile(
    services: list[dict[str, Any]],
) -> dict[str, dict[str, Any]]:
    """Map profile ids to the first camera service linked to that profile."""
    cameras: dict[str, dict[str, Any]] = {}
    for service in services:
        if not isinstance(service, dict):
            continue
        device = service.get("device") if isinstance(service.get("device"), dict) else {}
        service_type = str(service.get("serviceType") or "").strip().upper()
        device_type = str(device.get("deviceType") or "").strip().upper()
        # Real payloads use "SERVICE_TYPE_CAMERA" / "DEVICE_TYPE_CAMERA" (or
        # DEVICE_TYPE_CAMERA2 / CAMERA3); tolerate bare "CAMERA" as well.
        if "CAMERA" not in service_type and "CAMERA" not in device_type:
            continue
        entries = service.get("profiles")
        if not isinstance(entries, (list, tuple, set)):
            continue
        for entry in entries:
            pid: str | None = None
            if isinstance(entry, str):
                pid = _resource_id(entry, "profiles") or entry.strip()
            elif isinstance(entry, dict):
                pid = entry.get("id") or _resource_id(entry.get("name"), "profiles")
            if isinstance(pid, str) and pid and pid not in cameras:
                cameras[pid] = {
                    "dsn": device.get("dsn"),
                    "firmwareVersion": device.get("firmwareVersion"),
                    "deviceType": device.get("deviceType"),
                }
    return cameras


# ---------------------------------------------------------------------------
# Coordinators
# ---------------------------------------------------------------------------
class OwletCloudCoordinator(DataUpdateCoordinator[OwletCloudData]):
    """Poll the Owlet REST API for profile insights and sleep summaries."""

    config_entry: ConfigEntry

    def __init__(
        self,
        hass: HomeAssistant,
        entry: ConfigEntry,
        client: OwletApiClient,
    ) -> None:
        interval = _interval_option(
            entry.options.get(CONF_CLOUD_INTERVAL), DEFAULT_CLOUD_INTERVAL
        )
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=f"{DOMAIN}_cloud",
            update_interval=timedelta(seconds=interval),
        )
        self.client = client
        self.clips_enabled = bool(
            entry.options.get(CONF_ENABLE_CLIPS, DEFAULT_ENABLE_CLIPS)
        )
        # Static resources (account, profiles, services, devices) are cached
        # between polls and refreshed every RESOURCE_REFRESH_SECONDS.
        self._resources_refreshed_at: datetime | None = None
        # Clip fallback throttling / last successful source per profile.
        self._clip_full_probe_at: dict[str, datetime] = {}
        self._clip_last_source: dict[str, str] = {}

    @staticmethod
    def _clip_matches_profile(clip: dict[str, Any], profile_id: str) -> bool:
        value = clip.get("profile")
        if not isinstance(value, str) or not value:
            return True
        return (_resource_id(value, "profiles") or value) == profile_id

    async def _async_fetch_clips(
        self,
        profile_id: str,
        *,
        time_zone: str,
        today: Any,
        debug: dict[str, Any],
    ) -> tuple[list[ClipInfo], list[dict[str, Any]], str] | None:
        """Fetch recent clips for a profile, with throttled fallbacks.

        Returns ``(clips, raw_clips, source)`` or ``None`` when every endpoint
        failed. Tries the profile list first (7-day window), then the
        account-wide list (what the Dream app uses), and finally single-day
        profile queries like the app's day-by-day history view. When the
        profile list is empty, the heavier fallbacks are only probed every
        CLIP_FULL_PROBE_INTERVAL seconds (or when they are known to be the
        working source), to keep fast polling light on API calls.
        """
        collected: list[dict[str, Any]] = []
        sources: list[str] = []
        any_ok = False

        async def _fetch(
            start_date: Any, end_date: Any, label: str
        ) -> list[dict[str, Any]] | None:
            nonlocal any_ok
            api_debug: dict[str, Any] = {}
            try:
                items = await self.client.async_get_clips(
                    profile_id,
                    time_zone=time_zone,
                    start_date=start_date,
                    end_date=end_date,
                    debug=api_debug,
                )
            except OwletAuthError:
                raise
            except OwletApiError as err:
                debug[label] = f"error {err}"
                return None
            any_ok = True
            debug[label] = f"ok ({len(items)} clip(s))"
            if label == "clips_profile":
                debug.update(api_debug)
            return items

        async def _probe_account() -> None:
            nonlocal any_ok
            api_debug: dict[str, Any] = {}
            try:
                account_raw = await self.client.async_get_account_clips(
                    debug=api_debug
                )
            except OwletAuthError:
                raise
            except OwletApiError as err:
                debug["clips_account"] = f"error {err}"
                return
            any_ok = True
            debug.update(api_debug)
            filtered = [
                clip
                for clip in account_raw
                if self._clip_matches_profile(clip, profile_id)
            ]
            debug["clips_account"] = (
                f"ok ({len(account_raw)} total, {len(filtered)} for profile)"
            )
            if filtered:
                collected.extend(filtered)
                sources.append("account")
            elif account_raw:
                # Clips exist on the account but the profile filter removed
                # them: record the profile fields so a mismatch is visible.
                debug["clips_account_profiles"] = sorted(
                    {
                        str(clip.get("profile"))
                        for clip in account_raw
                        if clip.get("profile") is not None
                    }
                )[:10]

        async def _probe_daily(fetch_all_days: bool) -> None:
            today_items = await _fetch(today, today + timedelta(days=1), "clips_today")
            if today_items:
                collected.extend(today_items)
                sources.append("daily")
            elif not fetch_all_days:
                return
            if today_items or fetch_all_days:
                for offset in range(1, CLIP_LOOKBACK_DAYS):
                    day = today - timedelta(days=offset)
                    items = await _fetch(
                        day, day + timedelta(days=1), f"clips_day_{day.isoformat()}"
                    )
                    if items:
                        collected.extend(items)

        start = today - timedelta(days=CLIP_LOOKBACK_DAYS - 1)
        raw = await _fetch(start, today + timedelta(days=1), "clips_profile")
        if raw:
            collected.extend(raw)
            sources.append("profile")

        full_probe_ran = False
        if not collected:
            last_source = self._clip_last_source.get(profile_id)
            last_full = self._clip_full_probe_at.get(profile_id)
            now = dt_util.utcnow()
            full_probe_due = (
                last_full is None
                or (now - last_full).total_seconds() >= CLIP_FULL_PROBE_INTERVAL
            )
            need_account = full_probe_due or raw is None or last_source == "account"
            need_daily = full_probe_due or last_source == "daily"
            if full_probe_due:
                full_probe_ran = True
                self._clip_full_probe_at[profile_id] = now
            if need_account:
                await _probe_account()
            if not collected and need_daily:
                # When the profile range call worked and simply had no clips,
                # only today is probed during a full probe; the full week is
                # only walked when the profile range failed or daily queries
                # are the known working source.
                await _probe_daily(
                    fetch_all_days=last_source == "daily" or raw is None
                )
            if not need_account and not need_daily:
                debug["clips_probe"] = "skipped (full probe ran recently)"

        if not any_ok:
            return None

        deduped: list[dict[str, Any]] = []
        seen: set[tuple[Any, Any, Any, Any]] = set()
        for clip in collected:
            if not isinstance(clip, dict):
                continue
            key = (
                clip.get("name"),
                clip.get("kinesisVideoStream"),
                clip.get("startTime"),
                clip.get("endTime"),
            )
            if key in seen:
                continue
            seen.add(key)
            deduped.append(clip)
        source = "+".join(sources) if sources else "empty"
        if sources:
            self._clip_last_source[profile_id] = sources[0]
        elif full_probe_ran:
            self._clip_last_source[profile_id] = "empty"
        debug["clips_source"] = source
        debug["clips_raw_count"] = len(deduped)
        return parse_clips(deduped), deduped, source

    async def _async_fetch_insights(
        self,
        profile_id: str,
        *,
        time_zone: str,
        temperature_unit: str,
        today: Any,
        debug: dict[str, Any],
    ) -> dict[str, Any] | None:
        # The Dream app's Insights tab requests a 7-night window ending
        # tomorrow (today - 7 .. today + 1). Ending the window today would
        # exclude the current day's report/environment data, leaving "today"
        # values a day behind the app (and the live camera stream).
        start_date = today - timedelta(days=7)
        end_date = today + timedelta(days=1)
        try:
            result = await self.client.async_get_insights(
                profile_id,
                time_zone=time_zone,
                start_date=start_date,
                end_date=end_date,
                temperature_unit=temperature_unit,
            )
            debug["insights"] = "ok"
            return result
        except OwletAuthError:
            raise
        except OwletApiError as err:
            debug["insights_first_error"] = str(err)
            if err.status != 400:
                raise
            # Some accounts reject the extended parameter set (morning report
            # date range / sleepSummary / cryReports). Retry with the smaller
            # set understood by older app versions.
            _LOGGER.debug(
                "Insights request for %s was rejected (%s); retrying with reduced parameters",
                profile_id,
                err,
            )
            try:
                result = await self.client.async_get_insights(
                    profile_id,
                    time_zone=time_zone,
                    end_date=end_date,
                    temperature_unit=temperature_unit,
                    include_extras=False,
                )
            except OwletAuthError:
                raise
            except OwletApiError as err2:
                debug["insights_reduced_error"] = str(err2)
                raise
            debug["insights"] = "ok_reduced"
            return result

    async def _async_load_profile(
        self,
        profile: dict[str, Any],
        *,
        time_zone: str,
        temperature_unit: str,
        today: Any,
        cameras: dict[str, dict[str, Any]],
    ) -> tuple[str, ProfileCloud] | None:
        profile_id = _profile_id(profile)
        if not profile_id:
            _LOGGER.debug("Skipping profile without a usable id: %s", profile)
            return None

        previous = self.data.profile_data.get(profile_id) if self.data else None
        previous_raw = previous.raw if previous else {}
        camera_info = cameras.get(profile_id)
        camera_dsn = (
            camera_info.get("dsn") if isinstance(camera_info, dict) else None
        )
        debug: dict[str, Any] = {}

        async def _load_insights() -> tuple[Any, OwletApiError | None]:
            try:
                return (
                    await self._async_fetch_insights(
                        profile_id,
                        time_zone=time_zone,
                        temperature_unit=temperature_unit,
                        today=today,
                        debug=debug,
                    ),
                    None,
                )
            except OwletAuthError:
                raise
            except OwletApiError as err:
                return None, err

        async def _load_window() -> tuple[Any, OwletApiError | None]:
            try:
                return await self.client.async_get_sleep_window(profile_id), None
            except OwletAuthError:
                raise
            except OwletApiError as err:
                return None, err

        async def _load_sessions() -> tuple[Any, OwletApiError | None]:
            try:
                return (
                    await self.client.async_get_sleep_sessions(
                        profile_id,
                        time_zone=time_zone,
                        start_date=today - timedelta(days=2),
                        end_date=today,
                    ),
                    None,
                )
            except OwletAuthError:
                raise
            except OwletApiError as err:
                return None, err

        # The three profile endpoints are independent. When the camera service
        # is already known from the static resources, start the clip request in
        # the same round trip as well.
        prefetch_clips = self.clips_enabled and camera_info is not None
        pending: list[Any] = [_load_insights(), _load_window(), _load_sessions()]
        if prefetch_clips:
            pending.append(
                self._async_fetch_clips(
                    profile_id, time_zone=time_zone, today=today, debug=debug
                )
            )
        fetched = await asyncio.gather(*pending, return_exceptions=True)
        for item in fetched:
            if isinstance(item, BaseException):
                raise item

        insights, insights_error = fetched[0]
        if insights_error is not None:
            _LOGGER.warning(
                "Could not fetch insights for profile %s: %s",
                profile_id,
                insights_error,
            )
            debug["insights_error"] = str(insights_error)
            insights = previous_raw.get("insights")
        if isinstance(insights, dict):
            debug["insights_keys"] = sorted(str(key) for key in insights)

        window, window_error = fetched[1]
        if window_error is not None:
            _LOGGER.debug(
                "Could not fetch sleep window for %s: %s", profile_id, window_error
            )
            debug["sleep_window_error"] = str(window_error)
            window = previous_raw.get("sleep_window")
        else:
            debug["sleep_window"] = (
                "ok" if isinstance(window, dict) and window else "unavailable"
            )

        sessions, sessions_error = fetched[2]
        if sessions_error is not None:
            _LOGGER.debug(
                "Could not fetch sleep sessions for %s: %s",
                profile_id,
                sessions_error,
            )
            debug["sleep_sessions_error"] = str(sessions_error)
            sessions = previous_raw.get("sleep_sessions")
        else:
            days = (
                sessions.get("owletDays") if isinstance(sessions, dict) else None
            )
            if isinstance(days, list):
                debug["sleep_sessions"] = (
                    f"ok ({len(days)} day(s))" if days else "empty"
                )
            else:
                debug["sleep_sessions"] = "unavailable"

        metrics, groups = extract_cloud_profile(insights, window, sessions)
        has_camera = (
            camera_info is not None or "camera" in groups or "cry" in groups
        )
        debug["has_camera"] = has_camera

        clips: list[ClipInfo] | None = None
        clip_raw: list[dict[str, Any]] = []
        clip_source: str | None = None
        if self.clips_enabled and has_camera:
            clips_result: Any = fetched[3] if prefetch_clips else None
            if not prefetch_clips:
                clips_result = await self._async_fetch_clips(
                    profile_id, time_zone=time_zone, today=today, debug=debug
                )
            if clips_result is not None:
                clips, clip_raw, clip_source = clips_result
            elif previous is not None:
                clips = previous.clips
                clip_raw = previous.raw.get("clips") or []
                clip_source = previous.raw.get("clips_source")
        if clips is not None:
            metrics.update(extract_clip_metrics(clips))
            # Only expose the clip sensor group when there are clips; otherwise
            # they would be permanent "unknown" entities on clip-less accounts.
            if clips:
                groups.add("clips")

        if previous is not None:
            # Keep optional sensor groups/metrics that were present before, so
            # entities do not disappear (and last finalized data, e.g. the
            # previous night's cry report, stays visible while Owlet rebuilds
            # the current day's in-progress report). Clip metrics are always
            # current, never carried over.
            for key, value in previous.metrics.items():
                if key.startswith(("clip_", "latest_clip_")):
                    continue
                metrics.setdefault(key, value)
            groups |= previous.groups

        return profile_id, ProfileCloud(
            id=profile_id,
            name=_profile_name(profile),
            profile_type=_profile_type(profile),
            metrics=metrics,
            groups=groups,
            raw={
                "insights": insights,
                "sleep_window": window,
                "sleep_sessions": sessions,
                "clips": clip_raw,
                "clips_source": clip_source,
            },
            clips=clips or [],
            has_camera=has_camera,
            camera_dsn=camera_dsn if isinstance(camera_dsn, str) else None,
            debug=debug,
        )

    async def _async_update_data(self) -> OwletCloudData:
        now = dt_util.now()
        today = now.date()
        time_zone = self.hass.config.time_zone or "UTC"
        temperature_unit = (
            "C"
            if self.hass.config.units.temperature_unit == UnitOfTemperature.CELSIUS
            else "F"
        )
        previous_account = self.data.account if self.data else {}
        previous_services = self.data.services if self.data else []
        previous_devices = self.data.devices if self.data else []
        previous_profiles = self.data.profiles if self.data else []
        cloud_debug: dict[str, Any] = {}

        refresh_resources = (
            self.data is None
            or self._resources_refreshed_at is None
            or (dt_util.utcnow() - self._resources_refreshed_at).total_seconds()
            >= RESOURCE_REFRESH_SECONDS
        )
        resources_ok = True
        if refresh_resources:
            # Static resources are independent; fetch them concurrently so
            # setup and the 30-minute refresh are bounded by one round trip.
            (
                account_result,
                profiles_result,
                services_result,
                devices_result,
            ) = await asyncio.gather(
                self.client.async_get_account(),
                self.client.async_get_profiles(),
                self.client.async_get_services(),
                self.client.async_get_devices(),
                return_exceptions=True,
            )
            results = (
                account_result,
                profiles_result,
                services_result,
                devices_result,
            )
            for result in results:
                if isinstance(result, OwletAuthError):
                    raise ConfigEntryAuthFailed(str(result)) from result
                if isinstance(result, BaseException) and not isinstance(
                    result, (OwletAccountNotFoundError, OwletApiError)
                ):
                    raise result

            if isinstance(account_result, BaseException):
                _LOGGER.warning(
                    "Could not fetch the Owlet account record: %s", account_result
                )
                cloud_debug["account_error"] = str(account_result)
                account = previous_account
            else:
                account = account_result

            if isinstance(profiles_result, BaseException):
                _LOGGER.warning(
                    "Could not fetch Owlet profiles (%s); keeping %d previous profile(s)",
                    profiles_result,
                    len(previous_profiles),
                )
                cloud_debug["profiles_error"] = str(profiles_result)
                profiles = previous_profiles
                resources_ok = False
            else:
                profiles = profiles_result

            if isinstance(services_result, BaseException):
                _LOGGER.warning("Could not fetch Owlet services: %s", services_result)
                cloud_debug["services_error"] = str(services_result)
                services = previous_services
                resources_ok = False
            else:
                services = services_result

            if isinstance(devices_result, BaseException):
                _LOGGER.warning("Could not fetch Owlet devices: %s", devices_result)
                cloud_debug["devices_error"] = str(devices_result)
                devices = previous_devices
            else:
                devices = devices_result

            if resources_ok:
                self._resources_refreshed_at = dt_util.utcnow()
        else:
            account = previous_account
            profiles = previous_profiles
            services = previous_services
            devices = previous_devices
            cloud_debug["resources_cached"] = True
        cloud_debug["account_keys"] = sorted(str(key) for key in account)

        cameras = _camera_services_by_profile(services)
        try:
            results = await asyncio.gather(
                *(
                    self._async_load_profile(
                        profile,
                        time_zone=time_zone,
                        temperature_unit=temperature_unit,
                        today=today,
                        cameras=cameras,
                    )
                    for profile in profiles
                )
            )
        except OwletAuthError as err:
            raise ConfigEntryAuthFailed(str(err)) from err

        profile_data: dict[str, ProfileCloud] = {}
        for result in results:
            if result is not None:
                profile_data[result[0]] = result[1]

        return OwletCloudData(
            account=account,
            profiles=profiles,
            services=services,
            devices=devices,
            profile_data=profile_data,
            debug=cloud_debug,
        )


class OwletAylaCoordinator(DataUpdateCoordinator[dict[str, SockData]]):
    """Poll Ayla for the sock properties and derive its live vitals."""

    config_entry: ConfigEntry

    def __init__(
        self,
        hass: HomeAssistant,
        entry: ConfigEntry,
        client: OwletAylaClient,
    ) -> None:
        interval = _interval_option(
            entry.options.get(CONF_LIVE_INTERVAL), DEFAULT_LIVE_INTERVAL
        )
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=f"{DOMAIN}_ayla",
            update_interval=timedelta(seconds=interval),
        )
        self.client = client

    @staticmethod
    def _looks_like_sock(device: dict[str, Any]) -> bool:
        text = " ".join(
            str(device.get(key) or "")
            for key in ("oem_model", "model", "product_name", "oem")
        ).lower()
        return "sock" in text

    async def _async_load_device(
        self, device: dict[str, Any]
    ) -> tuple[str, SockData] | None:
        dsn = device.get("dsn")
        if not isinstance(dsn, str) or not dsn:
            return None

        try:
            # Fetch all properties: APP_ACTIVE is posted first (keeps the live
            # stream going) and the response contains REAL_TIME_VITALS on
            # Smart Sock 3 / Dream Sock or the individual V2 properties.
            props = await self.client.async_get_properties(dsn)
        except OwletAylaAuthError as err:
            raise UpdateFailed(str(err)) from err
        except OwletAylaError as err:
            _LOGGER.debug("Could not fetch Ayla properties for %s: %s", dsn, err)
            props = {}

        vitals, version = vitals_from_properties(props)
        if vitals is None and not self._looks_like_sock(device):
            return None

        return dsn, SockData(
            dsn=dsn,
            device=device,
            vitals=vitals,
            metrics=live_metrics(vitals),
            updated_at=vitals_updated_at(props),
            version=version,
        )

    async def _async_update_data(self) -> dict[str, SockData]:
        try:
            devices = await self.client.async_get_devices()
        except (OwletAylaAuthError, OwletAylaError) as err:
            raise UpdateFailed(str(err)) from err

        results = await asyncio.gather(
            *(self._async_load_device(device) for device in devices)
        )
        data: dict[str, SockData] = {}
        for result in results:
            if result is not None:
                data[result[0]] = result[1]
        return data
