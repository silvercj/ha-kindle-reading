"""Config flow for Kindle Reading."""

from __future__ import annotations

from collections.abc import Mapping
import logging
from typing import Any

import voluptuous as vol

from homeassistant.config_entries import (
    SOURCE_REAUTH,
    SOURCE_RECONFIGURE,
    ConfigEntry,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlowWithReload,
)
from homeassistant.core import callback
from homeassistant.helpers.selector import (
    NumberSelector,
    NumberSelectorConfig,
    NumberSelectorMode,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
    TextSelector,
    TextSelectorConfig,
)

from homeassistant.util import dt as dt_util

from .amazon_auth import (
    LoginRequest,
    async_deregister,
    async_register_device,
    build_login_url,
    parse_authorization_code,
)
from .api import (
    KindleAuthError,
    KindleBlockedError,
    KindleClient,
    KindleDeviceTokenError,
    KindleError,
    has_sign_in_cookies,
    parse_cookie_header,
    parse_device_token,
)
from .const import (
    CONF_BOOKS_TO_CHECK,
    CONF_COOKIES,
    CONF_COOKIES_REFRESHED,
    CONF_DEVICE_TOKEN,
    CONF_FINISHED_THRESHOLD,
    CONF_READING_SPEED,
    CONF_REFRESH_TOKEN,
    CONF_REGION,
    CONF_SCAN_INTERVAL,
    DEFAULT_BOOKS_TO_CHECK,
    DEFAULT_FINISHED_THRESHOLD,
    DEFAULT_READING_SPEED,
    DEFAULT_REGION,
    DEFAULT_SCAN_INTERVAL,
    DOMAIN,
    MIN_SCAN_INTERVAL,
    REGIONS,
)

_LOGGER = logging.getLogger(__name__)

_MULTILINE = TextSelector(TextSelectorConfig(multiline=True))

CONF_METHOD = "method"
CONF_LOGIN_URL = "login_url"
METHOD_SIGN_IN = "sign_in"
METHOD_COOKIES = "cookies"
_METHOD_SELECTOR = SelectSelector(
    SelectSelectorConfig(
        options=[METHOD_SIGN_IN, METHOD_COOKIES],
        translation_key="method",
        mode=SelectSelectorMode.LIST,
    )
)


async def _validate(region: str, cookies: dict[str, str], token: str) -> tuple[dict[str, str], str | None]:
    """Try the library and device calls. Returns (errors, account hint)."""
    errors: dict[str, str] = {}
    if not has_sign_in_cookies(cookies):
        return {CONF_COOKIES: "missing_cookies"}, None
    client = KindleClient(REGIONS[region], cookies, token)
    try:
        books = await client.async_get_library(1)
        if token:
            await client.async_register_device()
        if books:
            # Proves progress can be read (with or without a device token).
            await client.async_get_progress(books[0].asin)
    except KindleAuthError:
        errors[CONF_COOKIES] = "invalid_auth"
    except KindleDeviceTokenError:
        errors[CONF_DEVICE_TOKEN] = "invalid_device_token"
    except KindleBlockedError:
        errors["base"] = "blocked"
    except KindleError:
        errors["base"] = "cannot_connect"
    except Exception:
        _LOGGER.exception("Unexpected error validating Kindle sign-in")
        errors["base"] = "unknown"
    finally:
        await client.async_close()
    ubid = next((v for k, v in cookies.items() if k.startswith("ubid-")), None)
    return errors, ubid


class KindleConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle the setup UI."""

    VERSION = 1

    def __init__(self) -> None:
        """Set up flow state."""
        self._region: str = DEFAULT_REGION
        self._login: LoginRequest | None = None

    # ----- shared steps -------------------------------------------------

    def _existing_entry(self) -> ConfigEntry | None:
        if self.source == SOURCE_REAUTH:
            return self._get_reauth_entry()
        if self.source == SOURCE_RECONFIGURE:
            return self._get_reconfigure_entry()
        return None

    async def _async_finish(
        self, cookies: dict[str, str], token: str, extra: dict[str, Any]
    ) -> ConfigFlowResult:
        """Create the entry, or update the one being reconnected."""
        entry = self._existing_entry()
        if entry is None:
            ubid = next((v for k, v in cookies.items() if k.startswith("ubid-")), None)
            await self.async_set_unique_id(f"{self._region}-{ubid or 'account'}")
            self._abort_if_unique_id_configured()
            return self.async_create_entry(
                title=f"Kindle ({self._region.upper()})",
                data={
                    CONF_REGION: self._region,
                    CONF_COOKIES: cookies,
                    CONF_DEVICE_TOKEN: token,
                    **extra,
                },
            )
        old_refresh = entry.data.get(CONF_REFRESH_TOKEN)
        data = {**entry.data, CONF_COOKIES: cookies, CONF_DEVICE_TOKEN: token, **extra}
        if CONF_REFRESH_TOKEN not in extra:
            # Back to pasted cookies: drop the device sign-in.
            data.pop(CONF_REFRESH_TOKEN, None)
            data.pop(CONF_COOKIES_REFRESHED, None)
        if old_refresh and old_refresh != data.get(CONF_REFRESH_TOKEN):
            # Tidy up the old device on the Amazon account, if it still exists.
            try:
                await async_deregister(entry.data[CONF_REGION], old_refresh)
            except KindleError as err:
                _LOGGER.debug("Old device not removed: %s", err)
        return self.async_update_reload_and_abort(entry, data=data)

    async def async_step_method(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Choose Amazon sign-in or pasted cookies."""
        if user_input is not None:
            if user_input[CONF_METHOD] == METHOD_SIGN_IN:
                return await self.async_step_amazon_login()
            return await self.async_step_cookies()
        return self.async_show_form(
            step_id="method",
            data_schema=vol.Schema(
                {vol.Required(CONF_METHOD, default=METHOD_SIGN_IN): _METHOD_SELECTOR}
            ),
        )

    async def async_step_amazon_login(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Sign in to Amazon in the browser, then paste the final address."""
        errors: dict[str, str] = {}
        if self._login is None:
            self._login = build_login_url(self._region)
        if user_input is not None:
            code = parse_authorization_code(user_input[CONF_LOGIN_URL])
            if not code:
                errors[CONF_LOGIN_URL] = "invalid_login_url"
            else:
                login, self._login = self._login, None
                try:
                    registration = await async_register_device(self._region, code, login)
                except KindleAuthError:
                    errors["base"] = "login_failed"
                except KindleError:
                    errors["base"] = "cannot_connect"
                else:
                    errors, _ = await _validate(self._region, registration.cookies, "")
                    if not errors:
                        return await self._async_finish(
                            registration.cookies,
                            "",
                            {
                                CONF_REFRESH_TOKEN: registration.refresh_token,
                                CONF_COOKIES_REFRESHED: dt_util.utcnow().isoformat(),
                            },
                        )
                    # The device works but the reader didn't accept its cookies.
                    try:
                        await async_deregister(self._region, registration.refresh_token)
                    except KindleError:
                        pass
                    if CONF_COOKIES in errors:
                        errors = {"base": "reader_rejected"}
                if self._login is None:
                    # A code works once: offer a new link.
                    self._login = build_login_url(self._region)
        return self.async_show_form(
            step_id="amazon_login",
            data_schema=vol.Schema({vol.Required(CONF_LOGIN_URL): _MULTILINE}),
            description_placeholders={"url": self._login.url},
            errors=errors,
        )

    async def async_step_cookies(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Paste a Cookie header (expires after about two weeks)."""
        errors: dict[str, str] = {}
        entry = self._existing_entry()
        if user_input is not None:
            cookies = parse_cookie_header(user_input[CONF_COOKIES])
            raw_token = (user_input.get(CONF_DEVICE_TOKEN) or "").strip()
            if raw_token:
                token = parse_device_token(raw_token)
            else:
                token = entry.data.get(CONF_DEVICE_TOKEN, "") if entry else ""
            errors, _ = await _validate(self._region, cookies, token)
            if not errors:
                return await self._async_finish(cookies, token, {})
        schema = vol.Schema(
            {
                vol.Required(CONF_COOKIES): _MULTILINE,
                vol.Optional(CONF_DEVICE_TOKEN): _MULTILINE,
            }
        )
        return self.async_show_form(step_id="cookies", data_schema=schema, errors=errors)

    # ----- entry points ---------------------------------------------------

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Pick the Amazon store, then how to sign in."""
        if user_input is not None:
            self._region = user_input[CONF_REGION]
            return await self.async_step_method()
        schema = vol.Schema(
            {
                vol.Required(CONF_REGION, default=DEFAULT_REGION): SelectSelector(
                    SelectSelectorConfig(
                        options=list(REGIONS),
                        translation_key="region",
                        mode=SelectSelectorMode.DROPDOWN,
                    )
                ),
            }
        )
        return self.async_show_form(step_id="user", data_schema=schema)

    async def async_step_reauth(self, entry_data: Mapping[str, Any]) -> ConfigFlowResult:
        """Start re-authentication when the sign-in stops working."""
        self._region = entry_data[CONF_REGION]
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Explain, then choose how to sign in again."""
        if user_input is not None:
            return await self.async_step_method()
        return self.async_show_form(step_id="reauth_confirm")

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Change how this entry signs in (for example, switch to Amazon sign-in)."""
        self._region = self._get_reconfigure_entry().data[CONF_REGION]
        return await self.async_step_method()

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> KindleOptionsFlow:
        """Options."""
        return KindleOptionsFlow()


class KindleOptionsFlow(OptionsFlowWithReload):
    """Polling and estimate settings."""

    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Show options."""
        if user_input is not None:
            return self.async_create_entry(data={k: int(v) for k, v in user_input.items()})
        opts = self.config_entry.options

        def num(minimum: int, maximum: int, step: int, unit: str | None = None) -> NumberSelector:
            return NumberSelector(
                NumberSelectorConfig(
                    min=minimum, max=maximum, step=step, mode=NumberSelectorMode.BOX,
                    unit_of_measurement=unit,
                )
            )

        schema = vol.Schema(
            {
                vol.Required(
                    CONF_SCAN_INTERVAL, default=opts.get(CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL)
                ): num(MIN_SCAN_INTERVAL, 240, 5, "min"),
                vol.Required(
                    CONF_READING_SPEED, default=opts.get(CONF_READING_SPEED, DEFAULT_READING_SPEED)
                ): num(300, 5000, 50),
                vol.Required(
                    CONF_FINISHED_THRESHOLD,
                    default=opts.get(CONF_FINISHED_THRESHOLD, DEFAULT_FINISHED_THRESHOLD),
                ): num(80, 100, 1, "%"),
                vol.Required(
                    CONF_BOOKS_TO_CHECK, default=opts.get(CONF_BOOKS_TO_CHECK, DEFAULT_BOOKS_TO_CHECK)
                ): num(1, 15, 1),
            }
        )
        return self.async_show_form(step_id="init", data_schema=schema)
