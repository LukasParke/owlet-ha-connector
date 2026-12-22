"""Data update coordinators for the Owlet Connect integration.

Two coordinators are used:

* ``OwletCloudCoordinator`` polls the Owlet REST API (profiles, insights,
  sleep window, sleep sessions) every ``cloud_interval`` seconds (default 15
  minutes).
* ``OwletAylaCoordinator`` polls the Ayla cloud for the sock's
  ``REAL_TIME_VITALS`` property every ``live_interval`` seconds (default 30).
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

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
from .ayla import OwletAylaAuthError, OwletAylaClient, OwletAylaError
from .const import (
    CONF_CLOUD_INTERVAL,
    CONF_LIVE_INTERVAL,
    DEFAULT_CLOUD_INTERVAL,
    DEFAULT_LIVE_INTERVAL,
    DOMAIN,
)
from .extract import extract_cloud_profile, live_metrics, parse_dt, parse_realtime_vitals

_LOGGER = logging.getLogger(__name__)


def _interval_option(value: Any, default: int) -> int:
    try:
        interval = int(value)
    except (TypeError, ValueError):
        return default
    return interval if interval > 0 else default


def _profile_name(profile: dict[str, Any]) -> str:
    for key in ("name", "givenName", "babyNickname"):
        value = profile.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return "profile"


def _profile_type(profile: dict[str, Any]) -> str:
    value = profile.get("profileType")
    return value.strip() if isinstance(value, str) and value.strip() else "CHILD"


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


@dataclass
class OwletCloudData:
    """Data returned by the Owlet REST API."""

    account: dict[str, Any]
    profiles: list[dict[str, Any]]
    services: list[dict[str, Any]]
    devices: list[dict[str, Any]]
    profile_data: dict[str, ProfileCloud]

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
                    if isinstance(entry, str) and entry:
                        return entry
                    if isinstance(entry, dict) and isinstance(entry.get("id"), str):
                        return entry["id"]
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


@dataclass
class OwletRuntimeData:
    """Everything stored on ``ConfigEntry.runtime_data``."""

    entry_id: str
    client: OwletApiClient
    cloud: OwletCloudCoordinator
    ayla: OwletAylaCoordinator | None = None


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

    async def _async_load_profile(
        self,
        profile: dict[str, Any],
        *,
        time_zone: str,
        temperature_unit: str,
        today: Any,
    ) -> tuple[str, ProfileCloud] | None:
        profile_id = profile.get("id") or profile.get("profileId")
        if not isinstance(profile_id, str) or not profile_id:
            return None

        previous = self.data.profile_data.get(profile_id) if self.data else None
        previous_raw = previous.raw if previous else {}

        insights: Any = None
        window: Any = None
        sessions: Any = None

        try:
            insights = await self.client.async_get_insights(
                profile_id,
                time_zone=time_zone,
                start_date=today - timedelta(days=7),
                end_date=today,
                temperature_unit=temperature_unit,
            )
        except OwletApiError as err:
            _LOGGER.warning(
                "Could not fetch insights for profile %s: %s", profile_id, err
            )
            insights = previous_raw.get("insights")

        try:
            window = await self.client.async_get_sleep_window(profile_id)
        except OwletApiError as err:
            _LOGGER.debug("Could not fetch sleep window for %s: %s", profile_id, err)
            window = previous_raw.get("sleep_window")

        try:
            sessions = await self.client.async_get_sleep_sessions(
                profile_id,
                time_zone=time_zone,
                start_date=today - timedelta(days=2),
                end_date=today,
            )
        except OwletApiError as err:
            _LOGGER.debug("Could not fetch sleep sessions for %s: %s", profile_id, err)
            sessions = previous_raw.get("sleep_sessions")

        metrics, groups = extract_cloud_profile(insights, window, sessions)
        if previous is not None:
            # Keep optional sensor groups that were present before, so entities
            # do not disappear when a single poll returns partial data.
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
            },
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

        try:
            account, profiles, services, devices = await asyncio.gather(
                self.client.async_get_account(),
                self.client.async_get_profiles(),
                self.client.async_get_services(),
                self.client.async_get_devices(),
            )
        except OwletAuthError as err:
            raise ConfigEntryAuthFailed(str(err)) from err
        except OwletAccountNotFoundError as err:
            raise UpdateFailed(str(err)) from err
        except OwletApiError as err:
            raise UpdateFailed(str(err)) from err

        try:
            results = await asyncio.gather(
                *(
                    self._async_load_profile(
                        profile,
                        time_zone=time_zone,
                        temperature_unit=temperature_unit,
                        today=today,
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
        )


class OwletAylaCoordinator(DataUpdateCoordinator[dict[str, SockData]]):
    """Poll Ayla for the sock REAL_TIME_VITALS property."""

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
    def _looks_like_sock(device: dict[str, Any], vitals: dict[str, Any] | None) -> bool:
        if vitals is not None:
            return True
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

        vitals: dict[str, Any] | None = None
        updated_at: datetime | None = None
        try:
            props = await self.client.async_get_properties(dsn, ["REAL_TIME_VITALS"])
        except OwletAylaAuthError as err:
            raise UpdateFailed(str(err)) from err
        except OwletAylaError as err:
            _LOGGER.debug("Could not fetch Ayla properties for %s: %s", dsn, err)
            props = {}

        prop = props.get("REAL_TIME_VITALS")
        if isinstance(prop, dict):
            vitals = parse_realtime_vitals(prop.get("value"))
            updated_at = parse_dt(prop.get("data_updated_at"))

        if not self._looks_like_sock(device, vitals):
            return None

        return dsn, SockData(
            dsn=dsn,
            device=device,
            vitals=vitals,
            metrics=live_metrics(vitals),
            updated_at=updated_at,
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
