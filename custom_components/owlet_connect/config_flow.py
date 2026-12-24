"""Config and options flow for Owlet Connect."""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any, Mapping

import voluptuous as vol
from homeassistant import config_entries
from homeassistant.config_entries import ConfigEntry, ConfigFlowResult, OptionsFlow
from homeassistant.const import CONF_EMAIL, CONF_PASSWORD, UnitOfTemperature
from homeassistant.core import HomeAssistant, callback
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
    CONF_ALERT_INTERVAL,
    CONF_AUTO_PREPARE_NATIVE,
    CONF_BACKFILL,
    CONF_BRIDGE_INTERVAL,
    CONF_BRIDGE_URL,
    CONF_CLOUD_INTERVAL,
    CONF_COMFORT_HUMIDITY_MAX,
    CONF_COMFORT_HUMIDITY_MIN,
    CONF_COMFORT_IDEAL_HUMIDITY_MAX,
    CONF_COMFORT_IDEAL_HUMIDITY_MIN,
    CONF_COMFORT_IDEAL_TEMPERATURE_MAX,
    CONF_COMFORT_IDEAL_TEMPERATURE_MIN,
    CONF_COMFORT_ILLUMINANCE_MAX,
    CONF_COMFORT_TEMPERATURE_MAX,
    CONF_COMFORT_TEMPERATURE_MIN,
    CONF_ENABLE_AYLA,
    CONF_ENABLE_CLIPS,
    CONF_LIVE_DETECTION,
    CONF_LIVE_INTERVAL,
    CONF_LIVE_STREAM_URL,
    CONF_NATIVE_AUDIO,
    CONF_NATIVE_IDLE_TIMEOUT,
    CONF_NATIVE_KEEP_WARM,
    CONF_NATIVE_SENSORS,
    CONF_NATIVE_VIDEO,
    CONF_REGION,
    CONF_RUNTIME_PACKAGE,
    CONF_SOUND_THRESHOLD_DB,
    DEFAULT_ALERT_INTERVAL,
    DEFAULT_AUTO_PREPARE_NATIVE,
    DEFAULT_BACKFILL,
    DEFAULT_BRIDGE_INTERVAL,
    DEFAULT_BRIDGE_URL,
    DEFAULT_CLOUD_INTERVAL,
    DEFAULT_COMFORT_HUMIDITY_MAX,
    DEFAULT_COMFORT_HUMIDITY_MIN,
    DEFAULT_COMFORT_IDEAL_HUMIDITY_MAX,
    DEFAULT_COMFORT_IDEAL_HUMIDITY_MIN,
    DEFAULT_COMFORT_IDEAL_TEMPERATURE_MAX,
    DEFAULT_COMFORT_IDEAL_TEMPERATURE_MIN,
    DEFAULT_COMFORT_ILLUMINANCE_MAX,
    DEFAULT_COMFORT_TEMPERATURE_MAX,
    DEFAULT_COMFORT_TEMPERATURE_MIN,
    DEFAULT_ENABLE_AYLA,
    DEFAULT_ENABLE_CLIPS,
    DEFAULT_LIVE_DETECTION,
    DEFAULT_LIVE_INTERVAL,
    DEFAULT_LIVE_STREAM_URL,
    DEFAULT_NATIVE_AUDIO,
    DEFAULT_NATIVE_IDLE_TIMEOUT,
    DEFAULT_NATIVE_KEEP_WARM,
    DEFAULT_NATIVE_SENSORS,
    DEFAULT_NATIVE_VIDEO,
    DEFAULT_SOUND_THRESHOLD_DB,
    DOMAIN,
    ENVIRONMENTS,
    MAX_ALERT_INTERVAL,
    MAX_BRIDGE_INTERVAL,
    MAX_COMFORT_ILLUMINANCE,
    MAX_COMFORT_TEMPERATURE,
    MAX_NATIVE_IDLE_TIMEOUT,
    MAX_SOUND_THRESHOLD_DB,
    MAX_UPDATE_INTERVAL,
    MIN_ALERT_INTERVAL,
    MIN_BRIDGE_INTERVAL,
    MIN_COMFORT_ILLUMINANCE,
    MIN_COMFORT_TEMPERATURE,
    MIN_NATIVE_IDLE_TIMEOUT,
    MIN_SOUND_THRESHOLD_DB,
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


def _float_or(value: Any, default: float) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _c_to_f(celsius: float) -> float:
    return celsius * 9.0 / 5.0 + 32.0


def _f_to_c(fahrenheit: float) -> float:
    return (fahrenheit - 32.0) * 5.0 / 9.0


_ALERT_TEMPERATURE_KEYS = (
    CONF_COMFORT_TEMPERATURE_MIN,
    CONF_COMFORT_TEMPERATURE_MAX,
    CONF_COMFORT_IDEAL_TEMPERATURE_MIN,
    CONF_COMFORT_IDEAL_TEMPERATURE_MAX,
)
_ALERT_TEMPERATURE_DEFAULTS = {
    CONF_COMFORT_TEMPERATURE_MIN: DEFAULT_COMFORT_TEMPERATURE_MIN,
    CONF_COMFORT_TEMPERATURE_MAX: DEFAULT_COMFORT_TEMPERATURE_MAX,
    CONF_COMFORT_IDEAL_TEMPERATURE_MIN: DEFAULT_COMFORT_IDEAL_TEMPERATURE_MIN,
    CONF_COMFORT_IDEAL_TEMPERATURE_MAX: DEFAULT_COMFORT_IDEAL_TEMPERATURE_MAX,
}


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

    VERSION = 2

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


def _store_runtime_package(hass: HomeAssistant, file_id: str) -> None:
    """Persist one file-selector upload into the private native runtime dir."""
    from homeassistant.components.file_upload import process_uploaded_file

    from .native.upload import store_uploaded_path

    uploads = Path(hass.config.path("owlet_connect")) / "native" / "uploads"
    uploads.mkdir(parents=True, exist_ok=True)
    with process_uploaded_file(hass, file_id) as source:
        store_uploaded_path(source, uploads)


class OwletConnectOptionsFlow(OptionsFlow):
    """Menu-driven options for Owlet Connect.

    Each page edits one area (polling/general, native streaming/audio, bridge
    or URLs) and returns to the menu; **Save & finish** writes the merged
    options and reloads the config entry.
    """

    _MENU = ["general", "alerts", "native", "bridge", "save"]

    def _pending(self) -> dict[str, Any]:
        pending = getattr(self, "_pending_options", None)
        if pending is None:
            pending = self._resolved_options()
            self._pending_options = pending
        return pending

    def _resolved_options(self) -> dict[str, Any]:
        entry = self.config_entry

        def _value(key: str, fallback: Any) -> Any:
            return entry.options.get(key, entry.data.get(key, fallback))

        bridge_url = str(_value(CONF_BRIDGE_URL, DEFAULT_BRIDGE_URL) or "").strip()
        live_stream_url = str(
            _value(CONF_LIVE_STREAM_URL, DEFAULT_LIVE_STREAM_URL) or ""
        ).strip()
        return {
            CONF_ENABLE_AYLA: bool(_value(CONF_ENABLE_AYLA, DEFAULT_ENABLE_AYLA)),
            CONF_ENABLE_CLIPS: bool(_value(CONF_ENABLE_CLIPS, DEFAULT_ENABLE_CLIPS)),
            CONF_NATIVE_VIDEO: bool(_value(CONF_NATIVE_VIDEO, DEFAULT_NATIVE_VIDEO)),
            CONF_NATIVE_AUDIO: bool(_value(CONF_NATIVE_AUDIO, DEFAULT_NATIVE_AUDIO)),
            CONF_NATIVE_SENSORS: bool(
                _value(CONF_NATIVE_SENSORS, DEFAULT_NATIVE_SENSORS)
            ),
            CONF_AUTO_PREPARE_NATIVE: bool(
                _value(CONF_AUTO_PREPARE_NATIVE, DEFAULT_AUTO_PREPARE_NATIVE)
            ),
            CONF_NATIVE_KEEP_WARM: bool(
                _value(CONF_NATIVE_KEEP_WARM, DEFAULT_NATIVE_KEEP_WARM)
            ),
            CONF_NATIVE_IDLE_TIMEOUT: _int_or(
                _value(CONF_NATIVE_IDLE_TIMEOUT, DEFAULT_NATIVE_IDLE_TIMEOUT),
                DEFAULT_NATIVE_IDLE_TIMEOUT,
            ),
            CONF_BRIDGE_URL: bridge_url.rstrip("/"),
            CONF_LIVE_STREAM_URL: live_stream_url,
            CONF_BRIDGE_INTERVAL: _int_or(
                _value(CONF_BRIDGE_INTERVAL, DEFAULT_BRIDGE_INTERVAL),
                DEFAULT_BRIDGE_INTERVAL,
            ),
            CONF_BACKFILL: bool(_value(CONF_BACKFILL, DEFAULT_BACKFILL)),
            CONF_LIVE_INTERVAL: _int_or(
                _value(CONF_LIVE_INTERVAL, DEFAULT_LIVE_INTERVAL),
                DEFAULT_LIVE_INTERVAL,
            ),
            CONF_CLOUD_INTERVAL: _int_or(
                _value(CONF_CLOUD_INTERVAL, DEFAULT_CLOUD_INTERVAL),
                DEFAULT_CLOUD_INTERVAL,
            ),
            CONF_ALERT_INTERVAL: _int_or(
                _value(CONF_ALERT_INTERVAL, DEFAULT_ALERT_INTERVAL),
                DEFAULT_ALERT_INTERVAL,
            ),
            CONF_LIVE_DETECTION: bool(
                _value(CONF_LIVE_DETECTION, DEFAULT_LIVE_DETECTION)
            ),
            CONF_SOUND_THRESHOLD_DB: _float_or(
                _value(CONF_SOUND_THRESHOLD_DB, DEFAULT_SOUND_THRESHOLD_DB),
                DEFAULT_SOUND_THRESHOLD_DB,
            ),
            CONF_COMFORT_TEMPERATURE_MIN: _float_or(
                _value(
                    CONF_COMFORT_TEMPERATURE_MIN,
                    DEFAULT_COMFORT_TEMPERATURE_MIN,
                ),
                DEFAULT_COMFORT_TEMPERATURE_MIN,
            ),
            CONF_COMFORT_TEMPERATURE_MAX: _float_or(
                _value(
                    CONF_COMFORT_TEMPERATURE_MAX,
                    DEFAULT_COMFORT_TEMPERATURE_MAX,
                ),
                DEFAULT_COMFORT_TEMPERATURE_MAX,
            ),
            CONF_COMFORT_HUMIDITY_MIN: _float_or(
                _value(
                    CONF_COMFORT_HUMIDITY_MIN,
                    DEFAULT_COMFORT_HUMIDITY_MIN,
                ),
                DEFAULT_COMFORT_HUMIDITY_MIN,
            ),
            CONF_COMFORT_HUMIDITY_MAX: _float_or(
                _value(
                    CONF_COMFORT_HUMIDITY_MAX,
                    DEFAULT_COMFORT_HUMIDITY_MAX,
                ),
                DEFAULT_COMFORT_HUMIDITY_MAX,
            ),
            CONF_COMFORT_ILLUMINANCE_MAX: _float_or(
                _value(
                    CONF_COMFORT_ILLUMINANCE_MAX,
                    DEFAULT_COMFORT_ILLUMINANCE_MAX,
                ),
                DEFAULT_COMFORT_ILLUMINANCE_MAX,
            ),
            CONF_COMFORT_IDEAL_TEMPERATURE_MIN: _float_or(
                _value(
                    CONF_COMFORT_IDEAL_TEMPERATURE_MIN,
                    DEFAULT_COMFORT_IDEAL_TEMPERATURE_MIN,
                ),
                DEFAULT_COMFORT_IDEAL_TEMPERATURE_MIN,
            ),
            CONF_COMFORT_IDEAL_TEMPERATURE_MAX: _float_or(
                _value(
                    CONF_COMFORT_IDEAL_TEMPERATURE_MAX,
                    DEFAULT_COMFORT_IDEAL_TEMPERATURE_MAX,
                ),
                DEFAULT_COMFORT_IDEAL_TEMPERATURE_MAX,
            ),
            CONF_COMFORT_IDEAL_HUMIDITY_MIN: _float_or(
                _value(
                    CONF_COMFORT_IDEAL_HUMIDITY_MIN,
                    DEFAULT_COMFORT_IDEAL_HUMIDITY_MIN,
                ),
                DEFAULT_COMFORT_IDEAL_HUMIDITY_MIN,
            ),
            CONF_COMFORT_IDEAL_HUMIDITY_MAX: _float_or(
                _value(
                    CONF_COMFORT_IDEAL_HUMIDITY_MAX,
                    DEFAULT_COMFORT_IDEAL_HUMIDITY_MAX,
                ),
                DEFAULT_COMFORT_IDEAL_HUMIDITY_MAX,
            ),
        }

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Show the options menu."""
        self._pending()
        return self.async_show_menu(step_id="init", menu_options=list(self._MENU))

    async def async_step_save(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Persist all resolved options and finish the flow."""
        data = self._pending()
        self._pending_options = None
        return self.async_create_entry(title="", data=data)

    async def async_step_general(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Edit polling, Ayla/clips/backfill toggles."""
        pending = self._pending()
        if user_input is not None:
            pending.update(
                {
                    CONF_ENABLE_AYLA: bool(user_input[CONF_ENABLE_AYLA]),
                    CONF_ENABLE_CLIPS: bool(user_input[CONF_ENABLE_CLIPS]),
                    CONF_BACKFILL: bool(
                        user_input.get(CONF_BACKFILL, DEFAULT_BACKFILL)
                    ),
                    CONF_LIVE_INTERVAL: int(user_input[CONF_LIVE_INTERVAL]),
                    CONF_CLOUD_INTERVAL: int(user_input[CONF_CLOUD_INTERVAL]),
                    CONF_ALERT_INTERVAL: int(
                        user_input.get(
                            CONF_ALERT_INTERVAL, DEFAULT_ALERT_INTERVAL
                        )
                    ),
                }
            )
            return await self.async_step_init()
        schema = vol.Schema(
            {
                vol.Required(
                    CONF_ENABLE_AYLA,
                    default=pending[CONF_ENABLE_AYLA],
                ): selector.BooleanSelector(),
                vol.Required(
                    CONF_ENABLE_CLIPS,
                    default=pending[CONF_ENABLE_CLIPS],
                ): selector.BooleanSelector(),
                vol.Required(
                    CONF_BACKFILL,
                    default=pending[CONF_BACKFILL],
                ): selector.BooleanSelector(),
                vol.Required(
                    CONF_LIVE_INTERVAL,
                    default=pending[CONF_LIVE_INTERVAL],
                ): vol.All(
                    vol.Coerce(int),
                    vol.Range(min=MIN_UPDATE_INTERVAL, max=MAX_UPDATE_INTERVAL),
                ),
                vol.Required(
                    CONF_CLOUD_INTERVAL,
                    default=pending[CONF_CLOUD_INTERVAL],
                ): vol.All(
                    vol.Coerce(int),
                    vol.Range(min=MIN_UPDATE_INTERVAL, max=MAX_UPDATE_INTERVAL),
                ),
                vol.Required(
                    CONF_ALERT_INTERVAL,
                    default=pending[CONF_ALERT_INTERVAL],
                ): vol.All(
                    vol.Coerce(int),
                    vol.Range(min=MIN_ALERT_INTERVAL, max=MAX_ALERT_INTERVAL),
                ),
            }
        )
        return self.async_show_form(step_id="general", data_schema=schema)

    async def async_step_alerts(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Edit deterministic live-detection and comfort settings."""
        pending = self._pending()
        fahrenheit = (
            self.hass.config.units.temperature_unit
            != UnitOfTemperature.CELSIUS
        )

        def _display_temp(celsius: float) -> float:
            return round(_c_to_f(celsius)) if fahrenheit else celsius

        def _store_temp(value: Any, fallback_c: float) -> float:
            number = _float_or(value, _display_temp(fallback_c))
            if fahrenheit:
                number = _f_to_c(number)
            return round(number, 2)

        if user_input is not None:
            update: dict[str, Any] = {
                CONF_LIVE_DETECTION: bool(
                    user_input.get(CONF_LIVE_DETECTION, DEFAULT_LIVE_DETECTION)
                ),
                CONF_SOUND_THRESHOLD_DB: _float_or(
                    user_input.get(CONF_SOUND_THRESHOLD_DB),
                    DEFAULT_SOUND_THRESHOLD_DB,
                ),
                CONF_COMFORT_HUMIDITY_MIN: _float_or(
                    user_input.get(CONF_COMFORT_HUMIDITY_MIN),
                    DEFAULT_COMFORT_HUMIDITY_MIN,
                ),
                CONF_COMFORT_HUMIDITY_MAX: _float_or(
                    user_input.get(CONF_COMFORT_HUMIDITY_MAX),
                    DEFAULT_COMFORT_HUMIDITY_MAX,
                ),
                CONF_COMFORT_ILLUMINANCE_MAX: _float_or(
                    user_input.get(CONF_COMFORT_ILLUMINANCE_MAX),
                    DEFAULT_COMFORT_ILLUMINANCE_MAX,
                ),
                CONF_COMFORT_IDEAL_HUMIDITY_MIN: _float_or(
                    user_input.get(CONF_COMFORT_IDEAL_HUMIDITY_MIN),
                    DEFAULT_COMFORT_IDEAL_HUMIDITY_MIN,
                ),
                CONF_COMFORT_IDEAL_HUMIDITY_MAX: _float_or(
                    user_input.get(CONF_COMFORT_IDEAL_HUMIDITY_MAX),
                    DEFAULT_COMFORT_IDEAL_HUMIDITY_MAX,
                ),
            }
            for key in _ALERT_TEMPERATURE_KEYS:
                fallback = _ALERT_TEMPERATURE_DEFAULTS[key]
                update[key] = _store_temp(
                    user_input.get(key, _display_temp(pending[key])),
                    fallback,
                )
            pending.update(update)
            return await self.async_step_init()

        temp_min = (
            _display_temp(MIN_COMFORT_TEMPERATURE)
            if fahrenheit
            else MIN_COMFORT_TEMPERATURE
        )
        temp_max = (
            _display_temp(MAX_COMFORT_TEMPERATURE)
            if fahrenheit
            else MAX_COMFORT_TEMPERATURE
        )

        def _temperature_field(key: str) -> tuple[Any, Any]:
            fallback = _ALERT_TEMPERATURE_DEFAULTS[key]
            default = _display_temp(
                _float_or(pending.get(key), fallback)
            )
            return (
                vol.Required(key, default=default),
                vol.All(
                    vol.Coerce(float),
                    vol.Range(min=temp_min, max=temp_max),
                ),
            )

        schema_dict: dict[Any, Any] = {
            vol.Required(
                CONF_LIVE_DETECTION,
                default=pending[CONF_LIVE_DETECTION],
            ): selector.BooleanSelector(),
            vol.Required(
                CONF_SOUND_THRESHOLD_DB,
                default=_float_or(
                    pending[CONF_SOUND_THRESHOLD_DB],
                    DEFAULT_SOUND_THRESHOLD_DB,
                ),
            ): vol.All(
                vol.Coerce(float),
                vol.Range(
                    min=MIN_SOUND_THRESHOLD_DB,
                    max=MAX_SOUND_THRESHOLD_DB,
                ),
            ),
        }
        for key in _ALERT_TEMPERATURE_KEYS:
            field, validator = _temperature_field(key)
            schema_dict[field] = validator
        schema_dict.update(
            {
                vol.Required(
                    CONF_COMFORT_HUMIDITY_MIN,
                    default=pending[CONF_COMFORT_HUMIDITY_MIN],
                ): vol.All(vol.Coerce(float), vol.Range(min=0.0, max=100.0)),
                vol.Required(
                    CONF_COMFORT_HUMIDITY_MAX,
                    default=pending[CONF_COMFORT_HUMIDITY_MAX],
                ): vol.All(vol.Coerce(float), vol.Range(min=0.0, max=100.0)),
                vol.Required(
                    CONF_COMFORT_ILLUMINANCE_MAX,
                    default=pending[CONF_COMFORT_ILLUMINANCE_MAX],
                ): vol.All(
                    vol.Coerce(float),
                    vol.Range(
                        min=MIN_COMFORT_ILLUMINANCE,
                        max=MAX_COMFORT_ILLUMINANCE,
                    ),
                ),
                vol.Required(
                    CONF_COMFORT_IDEAL_HUMIDITY_MIN,
                    default=pending[CONF_COMFORT_IDEAL_HUMIDITY_MIN],
                ): vol.All(vol.Coerce(float), vol.Range(min=0.0, max=100.0)),
                vol.Required(
                    CONF_COMFORT_IDEAL_HUMIDITY_MAX,
                    default=pending[CONF_COMFORT_IDEAL_HUMIDITY_MAX],
                ): vol.All(vol.Coerce(float), vol.Range(min=0.0, max=100.0)),
            }
        )
        return self.async_show_form(
            step_id="alerts", data_schema=vol.Schema(schema_dict)
        )

    async def async_step_native(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Edit embedded native streaming, audio and room sensors."""
        pending = self._pending()
        errors: dict[str, str] = {}
        if user_input is not None:
            file_id = user_input.get(CONF_RUNTIME_PACKAGE)
            if isinstance(file_id, str) and file_id.strip():
                try:
                    await self.hass.async_add_executor_job(
                        _store_runtime_package, self.hass, file_id.strip()
                    )
                except Exception as err:  # noqa: BLE001 - invalid upload
                    _LOGGER.warning(
                        "Native runtime package upload failed: %s", err
                    )
                    errors["base"] = "invalid_runtime_package"
            if not errors:
                pending.update(
                    {
                        CONF_NATIVE_VIDEO: bool(
                            user_input.get(
                                CONF_NATIVE_VIDEO, DEFAULT_NATIVE_VIDEO
                            )
                        ),
                        CONF_NATIVE_AUDIO: bool(
                            user_input.get(
                                CONF_NATIVE_AUDIO, DEFAULT_NATIVE_AUDIO
                            )
                        ),
                        CONF_NATIVE_SENSORS: bool(
                            user_input.get(
                                CONF_NATIVE_SENSORS, DEFAULT_NATIVE_SENSORS
                            )
                        ),
                        CONF_NATIVE_KEEP_WARM: bool(
                            user_input.get(
                                CONF_NATIVE_KEEP_WARM,
                                DEFAULT_NATIVE_KEEP_WARM,
                            )
                        ),
                        CONF_NATIVE_IDLE_TIMEOUT: int(
                            user_input.get(
                                CONF_NATIVE_IDLE_TIMEOUT,
                                DEFAULT_NATIVE_IDLE_TIMEOUT,
                            )
                        ),
                        CONF_AUTO_PREPARE_NATIVE: bool(
                            user_input.get(
                                CONF_AUTO_PREPARE_NATIVE,
                                DEFAULT_AUTO_PREPARE_NATIVE,
                            )
                        ),
                    }
                )
                return await self.async_step_init()
        schema = vol.Schema(
            {
                vol.Required(
                    CONF_NATIVE_VIDEO,
                    default=pending[CONF_NATIVE_VIDEO],
                ): selector.BooleanSelector(),
                vol.Required(
                    CONF_NATIVE_AUDIO,
                    default=pending[CONF_NATIVE_AUDIO],
                ): selector.BooleanSelector(),
                vol.Required(
                    CONF_NATIVE_SENSORS,
                    default=pending[CONF_NATIVE_SENSORS],
                ): selector.BooleanSelector(),
                vol.Required(
                    CONF_NATIVE_KEEP_WARM,
                    default=pending[CONF_NATIVE_KEEP_WARM],
                ): selector.BooleanSelector(),
                vol.Required(
                    CONF_NATIVE_IDLE_TIMEOUT,
                    default=pending[CONF_NATIVE_IDLE_TIMEOUT],
                ): vol.All(
                    vol.Coerce(int),
                    vol.Range(
                        min=MIN_NATIVE_IDLE_TIMEOUT,
                        max=MAX_NATIVE_IDLE_TIMEOUT,
                    ),
                ),
                vol.Required(
                    CONF_AUTO_PREPARE_NATIVE,
                    default=pending[CONF_AUTO_PREPARE_NATIVE],
                ): selector.BooleanSelector(),
                vol.Optional(
                    CONF_RUNTIME_PACKAGE,
                ): selector.FileSelector(
                    selector.FileSelectorConfig(
                        accept=".owletcam,.apk,.apkm,.xapk,.zip"
                    )
                ),
            }
        )
        return self.async_show_form(
            step_id="native", data_schema=schema, errors=errors
        )

    async def async_step_bridge(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Edit the optional bridge, stream URL override and interval."""
        pending = self._pending()
        errors: dict[str, str] = {}
        if user_input is not None:
            bridge_url = str(user_input.get(CONF_BRIDGE_URL, "") or "").strip()
            bridge_url = bridge_url.rstrip("/")
            live_stream_url = str(
                user_input.get(CONF_LIVE_STREAM_URL, "") or ""
            ).strip()
            if bridge_url and not bridge_url.startswith(("http://", "https://")):
                errors[CONF_BRIDGE_URL] = "invalid_bridge_url"
            if live_stream_url and "://" not in live_stream_url:
                errors[CONF_LIVE_STREAM_URL] = "invalid_live_stream_url"
            if not errors:
                pending.update(
                    {
                        CONF_BRIDGE_URL: bridge_url,
                        CONF_LIVE_STREAM_URL: live_stream_url,
                        CONF_BRIDGE_INTERVAL: int(
                            user_input.get(
                                CONF_BRIDGE_INTERVAL, DEFAULT_BRIDGE_INTERVAL
                            )
                        ),
                    }
                )
                return await self.async_step_init()
        shown_bridge = (
            user_input.get(CONF_BRIDGE_URL, pending[CONF_BRIDGE_URL])
            if user_input is not None
            else pending[CONF_BRIDGE_URL]
        )
        shown_live = (
            user_input.get(CONF_LIVE_STREAM_URL, pending[CONF_LIVE_STREAM_URL])
            if user_input is not None
            else pending[CONF_LIVE_STREAM_URL]
        )
        shown_interval = (
            user_input.get(CONF_BRIDGE_INTERVAL, pending[CONF_BRIDGE_INTERVAL])
            if user_input is not None
            else pending[CONF_BRIDGE_INTERVAL]
        )
        schema = vol.Schema(
            {
                vol.Optional(
                    CONF_BRIDGE_URL,
                    default=str(shown_bridge or ""),
                ): selector.TextSelector(
                    selector.TextSelectorConfig(type=selector.TextSelectorType.URL)
                ),
                vol.Optional(
                    CONF_LIVE_STREAM_URL,
                    default=str(shown_live or ""),
                ): selector.TextSelector(
                    selector.TextSelectorConfig(type=selector.TextSelectorType.URL)
                ),
                vol.Required(
                    CONF_BRIDGE_INTERVAL,
                    default=_int_or(shown_interval, DEFAULT_BRIDGE_INTERVAL),
                ): vol.All(
                    vol.Coerce(int),
                    vol.Range(min=MIN_BRIDGE_INTERVAL, max=MAX_BRIDGE_INTERVAL),
                ),
            }
        )
        return self.async_show_form(
            step_id="bridge", data_schema=schema, errors=errors
        )
