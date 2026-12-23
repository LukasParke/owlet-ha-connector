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

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_EMAIL, CONF_PASSWORD, Platform
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed, ConfigEntryNotReady
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .api import (
    OwletAccountNotFoundError,
    OwletApiClient,
    OwletApiError,
    OwletAuthError,
)
from .aws import OwletAwsClient
from .ayla import OwletAylaClient
from .const import (
    CONF_ENABLE_AYLA,
    CONF_ENABLE_CLIPS,
    CONF_REGION,
    DEFAULT_ENABLE_AYLA,
    DEFAULT_ENABLE_CLIPS,
    DOMAIN,
    ENVIRONMENTS,
)
from .coordinator import (
    OwletAylaCoordinator,
    OwletCloudCoordinator,
    OwletRuntimeData,
)
from .entity import account_device_info

_LOGGER = logging.getLogger(__name__)

PLATFORMS: list[Platform] = [
    Platform.SENSOR,
    Platform.BINARY_SENSOR,
    Platform.SWITCH,
    Platform.CAMERA,
]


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

    runtime = OwletRuntimeData(
        entry_id=entry.entry_id,
        client=client,
        cloud=cloud,
        ayla=ayla,
        aws=aws,
    )
    entry.runtime_data = runtime

    # Create the account ("hub") device so profile and sock devices can
    # reference it as their via_device.
    dr.async_get(hass).async_get_or_create(
        config_entry_id=entry.entry_id, **account_device_info(runtime)
    )

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    entry.async_on_unload(entry.add_update_listener(_async_update_listener))
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Unload an Owlet Connect config entry."""
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)


async def _async_update_listener(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Reload the entry when options change."""
    await hass.config_entries.async_reload(entry.entry_id)
