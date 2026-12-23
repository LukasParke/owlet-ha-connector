"""Config and options flow for Owlet Connect."""

from __future__ import annotations

import logging
from typing import Any, Mapping

import voluptuous as vol

from homeassistant import config_entries
from homeassistant.config_entries import ConfigEntry, ConfigFlowResult, OptionsFlow
from homeassistant.const import CONF_EMAIL, CONF_PASSWORD
from homeassistant.core import callback
from homeassistant.helpers import selector
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .api import (
    OwletAccountNotFoundError,
    OwletApiClient,
    OwletApiError,
    OwletAuthError,
)
from .ayla import OwletAylaClient
from .const import (
    CONF_CLOUD_INTERVAL,
    CONF_ENABLE_AYLA,
    CONF_ENABLE_CLIPS,
    CONF_LIVE_INTERVAL,
    CONF_REGION,
    DEFAULT_CLOUD_INTERVAL,
    DEFAULT_ENABLE_AYLA,
    DEFAULT_ENABLE_CLIPS,
    DEFAULT_LIVE_INTERVAL,
    DOMAIN,
    ENVIRONMENTS,
    MAX_UPDATE_INTERVAL,
    MIN_UPDATE_INTERVAL,
    REGION_LABELS,
    REGION_PROD,
)

_LOGGER = logging.getLogger(__name__)


def _int_or(value: Any, default: int) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _password_selector() -> selector.TextSelector:
    return selector.TextSelector(
        selector.TextSelectorConfig(type=selector.TextSelectorType.PASSWORD)
    )


def _email_selector() -> selector.TextSelector:
    return selector.TextSelector(
        selector.TextSelectorConfig(type=selector.TextSelectorType.EMAIL)
    )


class OwletConnectConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    """Handle the Owlet Connect config flow."""

    VERSION = 1

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> OwletConnectOptionsFlow:
        return OwletConnectOptionsFlow()

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------
    async def _async_validate(
        self,
        *,
        region: str,
        email: str,
        password: str,
        check_ayla: bool,
    ) -> str | None:
        """Validate credentials. Returns an error key or None on success."""
        environment = ENVIRONMENTS[region]
        session = async_get_clientsession(self.hass)
        client = OwletApiClient(
            session,
            environment,
            email,
            password,
            language=getattr(self.hass.config, "language", None),
        )
        try:
            await client.async_login()
            await client.async_get_account()
        except OwletAuthError:
            return "invalid_auth"
        except OwletAccountNotFoundError:
            return "account_not_found"
        except OwletApiError as err:
            _LOGGER.debug("Owlet API error during config validation: %s", err)
            return "cannot_connect"
        except Exception:  # noqa: BLE001
            _LOGGER.exception("Unexpected error while validating Owlet credentials")
            return "unknown"

        if check_ayla:
            ayla = OwletAylaClient(session, environment, client.async_get_id_token)
            try:
                await ayla.async_get_devices()
            except Exception as err:  # noqa: BLE001 - Ayla live data is optional
                _LOGGER.warning(
                    "Ayla live telemetry check failed; live sock sensors may be "
                    "unavailable until the next refresh: %s",
                    err,
                )
        return None

    # ------------------------------------------------------------------
    # User step
    # ------------------------------------------------------------------
    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        errors: dict[str, str] = {}

        if user_input is not None:
            region = user_input[CONF_REGION]
            email = str(user_input[CONF_EMAIL]).strip()
            password = str(user_input[CONF_PASSWORD])
            enable_ayla = bool(
                user_input.get(CONF_ENABLE_AYLA, DEFAULT_ENABLE_AYLA)
            )

            error = await self._async_validate(
                region=region,
                email=email,
                password=password,
                check_ayla=enable_ayla,
            )
            if error is None:
                await self.async_set_unique_id(f"{region}:{email.lower()}")
                self._abort_if_unique_id_configured()
                return self.async_create_entry(
                    title=f"Owlet ({email})",
                    data={
                        CONF_EMAIL: email,
                        CONF_PASSWORD: password,
                        CONF_REGION: region,
                        CONF_ENABLE_AYLA: enable_ayla,
                    },
                )
            errors["base"] = error

        defaults = user_input or {}
        schema = vol.Schema(
            {
                vol.Required(
                    CONF_EMAIL, default=defaults.get(CONF_EMAIL, "")
                ): _email_selector(),
                vol.Required(CONF_PASSWORD): _password_selector(),
                vol.Required(
                    CONF_REGION,
                    default=defaults.get(CONF_REGION, REGION_PROD),
                ): vol.In(REGION_LABELS),
                vol.Required(
                    CONF_ENABLE_AYLA,
                    default=defaults.get(CONF_ENABLE_AYLA, DEFAULT_ENABLE_AYLA),
                ): selector.BooleanSelector(),
            }
        )
        return self.async_show_form(
            step_id="user", data_schema=schema, errors=errors
        )

    # ------------------------------------------------------------------
    # Re-authentication
    # ------------------------------------------------------------------
    async def async_step_reauth(
        self, entry_data: Mapping[str, Any]
    ) -> ConfigFlowResult:
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        entry = self._get_reauth_entry()
        errors: dict[str, str] = {}

        if user_input is not None:
            email = entry.data[CONF_EMAIL]
            region = entry.data[CONF_REGION]
            password = str(user_input[CONF_PASSWORD])
            error = await self._async_validate(
                region=region, email=email, password=password, check_ayla=False
            )
            if error is None:
                return self.async_update_reload_and_abort(
                    entry, data_updates={CONF_PASSWORD: password}
                )
            errors["base"] = error

        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=vol.Schema(
                {vol.Required(CONF_PASSWORD): _password_selector()}
            ),
            errors=errors,
            description_placeholders={"email": entry.data.get(CONF_EMAIL, "")},
        )

    # ------------------------------------------------------------------
    # Reconfigure (change region or re-enter the password)
    # ------------------------------------------------------------------
    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        entry = self._get_reconfigure_entry()
        errors: dict[str, str] = {}

        if user_input is not None:
            region = user_input[CONF_REGION]
            password = str(user_input[CONF_PASSWORD])
            error = await self._async_validate(
                region=region,
                email=entry.data[CONF_EMAIL],
                password=password,
                check_ayla=False,
            )
            if error is None:
                return self.async_update_reload_and_abort(
                    entry,
                    data_updates={CONF_REGION: region, CONF_PASSWORD: password},
                )
            errors["base"] = error

        schema = vol.Schema(
            {
                vol.Required(
                    CONF_REGION, default=entry.data.get(CONF_REGION, REGION_PROD)
                ): vol.In(REGION_LABELS),
                vol.Required(CONF_PASSWORD): _password_selector(),
            }
        )
        return self.async_show_form(
            step_id="reconfigure",
            data_schema=schema,
            errors=errors,
            description_placeholders={"email": entry.data.get(CONF_EMAIL, "")},
        )


class OwletConnectOptionsFlow(OptionsFlow):
    """Options for Owlet Connect (polling intervals and live telemetry)."""

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        entry = self.config_entry
        if user_input is not None:
            return self.async_create_entry(
                data={
                    CONF_ENABLE_AYLA: bool(user_input[CONF_ENABLE_AYLA]),
                    CONF_ENABLE_CLIPS: bool(user_input[CONF_ENABLE_CLIPS]),
                    CONF_LIVE_INTERVAL: int(user_input[CONF_LIVE_INTERVAL]),
                    CONF_CLOUD_INTERVAL: int(user_input[CONF_CLOUD_INTERVAL]),
                }
            )

        options = entry.options
        schema = vol.Schema(
            {
                vol.Required(
                    CONF_ENABLE_AYLA,
                    default=options.get(
                        CONF_ENABLE_AYLA,
                        entry.data.get(CONF_ENABLE_AYLA, DEFAULT_ENABLE_AYLA),
                    ),
                ): selector.BooleanSelector(),
                vol.Required(
                    CONF_ENABLE_CLIPS,
                    default=options.get(
                        CONF_ENABLE_CLIPS,
                        entry.data.get(CONF_ENABLE_CLIPS, DEFAULT_ENABLE_CLIPS),
                    ),
                ): selector.BooleanSelector(),
                vol.Required(
                    CONF_LIVE_INTERVAL,
                    default=_int_or(
                        options.get(CONF_LIVE_INTERVAL), DEFAULT_LIVE_INTERVAL
                    ),
                ): vol.All(
                    vol.Coerce(int),
                    vol.Range(min=MIN_UPDATE_INTERVAL, max=MAX_UPDATE_INTERVAL),
                ),
                vol.Required(
                    CONF_CLOUD_INTERVAL,
                    default=_int_or(
                        options.get(CONF_CLOUD_INTERVAL), DEFAULT_CLOUD_INTERVAL
                    ),
                ): vol.All(
                    vol.Coerce(int),
                    vol.Range(min=MIN_UPDATE_INTERVAL, max=MAX_UPDATE_INTERVAL),
                ),
            }
        )
        return self.async_show_form(step_id="init", data_schema=schema)
