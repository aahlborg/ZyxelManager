"""Support for the Zyxel GS1200 switch integration."""

from __future__ import annotations

import logging
from datetime import timedelta

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_HOST, CONF_PASSWORD
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import (
    ConfigEntryAuthFailed,
    ConfigEntryNotReady,
)
from homeassistant.helpers.entity import DeviceInfo
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .const import (
    CONF_SCAN_INTERVAL,
    CORE_DATA_FILES,
    DEFAULT_NAME,
    DEFAULT_SCAN_INTERVAL,
    DOMAIN,
)
from .zyxel_api import (
    ZyxelGS1200AuthError,
    ZyxelGS1200Client,
    ZyxelGS1200Error,
    ZyxelGS1200InvalidAuth,
)

_LOGGER = logging.getLogger(__name__)

PLATFORMS = ["sensor", "switch"]


def _resolve_scan_interval(entry: ConfigEntry) -> int:
    """Return the effective scan interval, preferring options over data."""
    return entry.options.get(
        CONF_SCAN_INTERVAL, entry.data.get(CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL)
    )


async def _async_update_listener(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Apply options changes (scan interval) without a full reload."""
    coordinator = hass.data.get(DOMAIN, {}).get(entry.entry_id)
    if coordinator is not None:
        coordinator.update_interval = timedelta(seconds=_resolve_scan_interval(entry))


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Set up Zyxel GS1200 from a config entry."""
    host = entry.data[CONF_HOST]
    password = entry.data[CONF_PASSWORD]
    scan_interval = _resolve_scan_interval(entry)

    client = ZyxelGS1200Client(host, password)

    try:
        # Initial connection check.
        await client.login()
        await client.logout()

        coordinator = ZyxelGS1200Coordinator(hass, client, scan_interval)
        await coordinator.async_config_entry_first_refresh()
    except ZyxelGS1200InvalidAuth as err:
        # The switch rejected the password: trigger HA's reauthentication
        # flow instead of retrying the same credentials forever.
        await client.async_close()
        raise ConfigEntryAuthFailed(f"Authentication failed for {host}: {err}") from err
    except ZyxelGS1200Error as err:
        # Don't leak the client's HTTP session; HA retries setup later.
        await client.async_close()
        raise ConfigEntryNotReady(f"Could not connect to {host}: {err}") from err
    except Exception:
        await client.async_close()
        raise

    hass.data.setdefault(DOMAIN, {})[entry.entry_id] = coordinator
    entry.async_on_unload(entry.add_update_listener(_async_update_listener))

    try:
        await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    except Exception:
        # Platform setup failed: remove the coordinator and close the
        # client instead of leaking the HTTP session; HA retries the
        # entry setup later.
        hass.data.get(DOMAIN, {}).pop(entry.entry_id, None)
        await client.async_close()
        raise

    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Unload a config entry."""
    unload_ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unload_ok:
        coordinator = hass.data[DOMAIN].pop(entry.entry_id, None)
        if coordinator is not None:
            await coordinator.client.async_close()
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
            data = await self.client.async_update()
        except ZyxelGS1200InvalidAuth as err:
            # The switch actively rejects the stored password (e.g. it was
            # changed on the device). Trigger HA's reauthentication flow.
            raise ConfigEntryAuthFailed(f"Authentication failed: {err}") from err
        except ZyxelGS1200AuthError as err:
            # Ambiguous failure (e.g. the single management session is held
            # by the web UI): report a failed update, HA keeps the last data.
            raise UpdateFailed(f"Authentication error: {err}") from err
        except ZyxelGS1200Error as err:
            raise UpdateFailed(f"Error communicating with switch: {err}") from err
        if not data:
            # Every data file failed to fetch/parse (e.g. the switch answered
            # with the login page for all of them). Report the cycle as failed
            # so entities expose their ``stale`` attribute instead of silently
            # serving empty data.
            raise UpdateFailed("Switch returned no readable data files")
        # Require the core files as well: a cycle where, say, only the VLAN
        # table parsed is still a failed poll for the port/system entities,
        # and should surface the stale indicator rather than look healthy.
        missing = [name for name in CORE_DATA_FILES if name not in data]
        if missing:
            raise UpdateFailed(
                "Switch did not return readable data files: "
                + ", ".join(missing)
            )
        return data


def build_device_info(entry_id: str, coordinator: ZyxelGS1200Coordinator) -> DeviceInfo:
    """Build the device registry info from the switch's own data.

    Model and firmware version come from ``system_data.js`` (``model_name`` /
    ``sys_fmw_ver``), so the registry reflects the actual hardware (e.g.
    GS1200-8HP v2 vs GS1200-5HP v2) instead of a hard-coded string. Both
    sensor and switch platforms share this builder so their device info can
    never drift apart.
    """
    system = (coordinator.data or {}).get("system_data.js") or {}
    model = system.get("model_name") or "GS1200 series"
    return DeviceInfo(
        identifiers={(DOMAIN, entry_id)},
        name=DEFAULT_NAME,
        manufacturer="Zyxel",
        model=str(model),
        sw_version=system.get("sys_fmw_ver"),
    )