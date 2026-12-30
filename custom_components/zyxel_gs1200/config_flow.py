"""Config flow for the Zyxel GS1200 integration."""

from __future__ import annotations

import logging
from typing import Any

import voluptuous as vol
from homeassistant import config_entries
from homeassistant.const import CONF_HOST, CONF_PASSWORD
from homeassistant.data_entry_flow import FlowResult

from .const import CONF_SCAN_INTERVAL, DEFAULT_NAME, DEFAULT_SCAN_INTERVAL, DOMAIN
from .zyxel_api import (
    ZyxelGS1200Client,
    ZyxelGS1200Error,
    ZyxelGS1200InvalidAuth,
)

_LOGGER = logging.getLogger(__name__)

SCAN_INTERVAL_SCHEMA = vol.All(vol.Coerce(int), vol.Range(min=5, max=86400))

STEP_USER_DATA_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_HOST): str,
        vol.Required(CONF_PASSWORD): str,
        vol.Optional(CONF_SCAN_INTERVAL, default=DEFAULT_SCAN_INTERVAL): SCAN_INTERVAL_SCHEMA,
    }
)


class ZyxelGS1200ConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    """Handle a config flow for Zyxel GS1200."""

    VERSION = 1

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> FlowResult:
        """Handle the initial step."""
        errors: dict[str, str] = {}

        if user_input is not None:
            host = user_input[CONF_HOST]
            password = user_input[CONF_PASSWORD]

            await self.async_set_unique_id(host)
            self._abort_if_unique_id_configured()

            client = ZyxelGS1200Client(host, password)

            try:
                await client.login()
                await client.logout()
            except ZyxelGS1200InvalidAuth:
                errors["base"] = "invalid_auth"
            except ZyxelGS1200Error as err:
                _LOGGER.error("Login failed for %s: %s", host, err)
                errors["base"] = "cannot_connect"
            else:
                return self.async_create_entry(
                    title=DEFAULT_NAME,
                    data=user_input,
                )
            finally:
                await client.async_close()

        return self.async_show_form(
            step_id="user",
            data_schema=STEP_USER_DATA_SCHEMA,
            errors=errors,
        )

    async def async_step_reauth(self, entry_data: Any = None) -> FlowResult:
        """Perform reauth upon an API authentication error."""
        self._reauth_host: str | None = None
        if isinstance(entry_data, dict):
            self._reauth_host = entry_data.get(CONF_HOST)
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> FlowResult:
        """Ask for a new password after the switch rejected the stored one."""
        errors: dict[str, str] = {}
        entry = self._reauth_entry()

        if user_input is not None:
            password = user_input[CONF_PASSWORD]
            if entry is None:
                errors["base"] = "unknown"
            else:
                host = entry.data.get(CONF_HOST, "")
                client = ZyxelGS1200Client(host, password)
                try:
                    await client.login()
                    await client.logout()
                except ZyxelGS1200InvalidAuth:
                    errors["base"] = "invalid_auth"
                except ZyxelGS1200Error as err:
                    _LOGGER.error(
                        "Reauth login failed for %s: %s", host, err
                    )
                    errors["base"] = "cannot_connect"
                else:
                    # Update the existing entry (never create a new one in a
                    # reauth flow) and reload it so the coordinator picks up
                    # the new password.
                    self.hass.config_entries.async_update_entry(
                        entry, data={**entry.data, CONF_PASSWORD: password}
                    )
                    await self.hass.config_entries.async_reload(entry.entry_id)
                    return self.async_abort(reason="reauth_successful")
                finally:
                    await client.async_close()

        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=vol.Schema({vol.Required(CONF_PASSWORD): str}),
            errors=errors,
        )

    def _reauth_entry(self):
        """Find the config entry that needs reauthentication."""
        getter = getattr(self, "_get_reauth_entry", None)
        if getter is not None:
            return getter()
        # Fallback for older HA versions: the reauth flow context carries the
        # entry id; failing that, match by unique id (the host), or by
        # elimination when only one entry is configured.
        context = getattr(self, "context", None) or {}
        entry_id = context.get("entry_id")
        if entry_id:
            entry = self.hass.config_entries.async_get_entry(entry_id)
            if entry is not None:
                return entry
        entries = self.hass.config_entries.async_entries(DOMAIN)
        host = getattr(self, "_reauth_host", None)
        if host:
            for entry in entries:
                if entry.unique_id == host:
                    return entry
        if len(entries) == 1:
            return entries[0]
        return None

    @staticmethod
    def async_get_options_flow(config_entry):
        """Get the options flow for this handler."""
        return ZyxelGS1200OptionsFlow(config_entry)


class ZyxelGS1200OptionsFlow(config_entries.OptionsFlow):
    """Handle options for Zyxel GS1200."""

    def __init__(self, config_entry: config_entries.ConfigEntry) -> None:
        self.config_entry = config_entry

    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> FlowResult:
        """Manage the options."""
        if user_input is not None:
            return self.async_create_entry(title="", data=user_input)

        return self.async_show_form(
            step_id="init",
            data_schema=vol.Schema(
                {
                    vol.Optional(
                        CONF_SCAN_INTERVAL,
                        default=self.config_entry.options.get(
                            CONF_SCAN_INTERVAL,
                            self.config_entry.data.get(
                                CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL
                            ),
                        ),
                    ): SCAN_INTERVAL_SCHEMA,
                }
            ),
        )