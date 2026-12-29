"""Support for the Zyxel GS1200 switch integration."""

from __future__ import annotations

import logging
from datetime import timedelta

import aiohttp
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_HOST, CONF_PASSWORD
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryNotReady
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .const import (
    CONF_SCAN_INTERVAL,
    DEFAULT_SCAN_INTERVAL,
    DOMAIN,
)
from .zyxel_api import ZyxelGS1200AuthError, ZyxelGS1200Client, ZyxelGS1200Error

_LOGGER = logging.getLogger(__name__)

PLATFORMS = ["sensor"]


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Set up Zyxel GS1200 from a config entry."""
    host = entry.data[CONF_HOST]
    password = entry.data[CONF_PASSWORD]
    scan_interval = entry.options.get(
        CONF_SCAN_INTERVAL, entry.data.get(CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL)
    )

    session = async_get_clientsession(hass)
    client = ZyxelGS1200Client(host, password, session)

    # Initial connection check.
    try:
        await client.login()
        await client.logout()
    except ZyxelGS1200Error as err:
        raise ConfigEntryNotReady(f"Could not connect to {host}: {err}") from err

    coordinator = ZyxelGS1200Coordinator(hass, client, scan_interval)
    await coordinator.async_config_entry_first_refresh()

    hass.data.setdefault(DOMAIN, {})[entry.entry_id] = coordinator

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Unload a config entry."""
    unload_ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unload_ok:
        hass.data[DOMAIN].pop(entry.entry_id)
    return unload_ok


class ZyxelGS1200Coordinator(DataUpdateCoordinator):
    """Coordinator that polls the switch for statistics."""

    def __init__(self, hass: HomeAssistant, client: ZyxelGS1200Client, scan_interval: int) -> None:
        super().__init__(
            hass,
            _LOGGER,
            name=DOMAIN,
            update_interval=timedelta(seconds=scan_interval),
        )
        self.client = client

    async def _async_update_data(self) -> dict:
        """Fetch data from the switch."""
        try:
            return await self.client.async_update()
        except ZyxelGS1200AuthError as err:
            raise UpdateFailed(f"Authentication error: {err}") from err
        except ZyxelGS1200Error as err:
            raise UpdateFailed(f"Error communicating with switch: {err}") from err