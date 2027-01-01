"""Switch platform for the Zyxel GS1200 integration.

Three kinds of switch entities are created:

- ``Port <n> State``: the port's administrative state (the "State" column
  on the switch's own port-control page). Turning it off disables the port,
  cutting off network access for whatever is plugged into it.
- ``Port <n> PoE``: PoE delivery on a port. Only created on PoE-capable
  models (the ``port_power`` list in ``poe_data.js`` / the ``portPoE``
  bitmask in ``port_state_data.js`` reveal which ports can source power;
  on the GS1200 HP models these are ports 1-4).
- ``IEEE 802.3az EEE`` / ``LED ECO Mode``: the device-wide settings from
  the Management page. Their current values ride along in the polled
  ``system_data.js`` (``sys_eee_state`` / ``sys_led_state``); toggling
  posts the same single-field form the web UI submits and the client
  verifies the new value was accepted. Only created when the polled data
  actually carries the setting's state variable.

Toggling a port switch performs a read-modify-write against the switch's
``port_state_set.cgi`` endpoint (see ``ZyxelGS1200Client.async_set_port``),
so settings that are not being changed are preserved.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any

from homeassistant.components.switch import SwitchEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from . import ZyxelGS1200Coordinator, build_device_info
from .const import DOMAIN
from .parsers import coerce_int, num_ports


def _poe_port_count(coordinator: ZyxelGS1200Coordinator) -> int:
    """Number of PoE-capable ports (0 on non-PoE models)."""
    data = coordinator.data or {}
    port_power = (data.get("poe_data.js") or {}).get("port_power")
    if isinstance(port_power, list) and port_power:
        return len(port_power)
    if "portPoE" in (data.get("port_state_data.js") or {}):
        # PoE models in this series source power on ports 1-4.
        return min(4, num_ports(data))
    return 0


def _setting_switches(
    coordinator: ZyxelGS1200Coordinator, entry: ConfigEntry
) -> list[ZyxelGS1200SettingSwitch]:
    """Create the device-wide setting switches the firmware exposes.

    An entity is only created when the polled ``system_data.js`` actually
    carries the setting's state variable, mirroring how the PoE switches are
    limited to PoE-capable models: a firmware revision without the feature
    gets no entity rather than one that can never be turned on.
    """
    sys_data = (coordinator.data or {}).get("system_data.js") or {}
    client = coordinator.client
    switches: list[ZyxelGS1200SettingSwitch] = []
    if "sys_eee_state" in sys_data:
        switches.append(
            ZyxelGS1200SettingSwitch(
                coordinator,
                entry,
                key_suffix="eee",
                name="IEEE 802.3az EEE",
                state_key="sys_eee_state",
                setter=client.async_set_eee,
                icon_on="mdi:leaf",
                icon_off="mdi:leaf-off",
            )
        )
    if "sys_led_state" in sys_data:
        switches.append(
            ZyxelGS1200SettingSwitch(
                coordinator,
                entry,
                key_suffix="led_eco",
                name="LED ECO Mode",
                state_key="sys_led_state",
                setter=client.async_set_led_eco,
                icon_on="mdi:led-on",
                icon_off="mdi:led-off",
            )
        )
    return switches


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up the Zyxel GS1200 switch platform."""
    coordinator: ZyxelGS1200Coordinator = hass.data[DOMAIN][entry.entry_id]

    entities: list[CoordinatorEntity] = []
    for port_idx in range(num_ports(coordinator.data or {})):
        entities.append(ZyxelGS1200PortStateSwitch(coordinator, entry, port_idx))
    for port_idx in range(_poe_port_count(coordinator)):
        entities.append(ZyxelGS1200PoeSwitch(coordinator, entry, port_idx))
    entities.extend(_setting_switches(coordinator, entry))

    async_add_entities(entities)


class ZyxelGS1200PortSwitch(CoordinatorEntity, SwitchEntity):
    """A switch that controls one feature of one port.

    The current state is read from the coordinator's polled copy of
    ``port_state_data.js``; writing goes through the client's read-modify-write
    ``async_set_port`` so that unrelated settings are preserved.
    """

    def __init__(
        self,
        coordinator: ZyxelGS1200Coordinator,
        entry: ConfigEntry,
        port_idx: int,
        *,
        key_suffix: str,
        name: str,
        mask_key: str,
        write_kwarg: str,
        icon_on: str,
        icon_off: str,
    ) -> None:
        """Initialize the switch."""
        super().__init__(coordinator)
        self._port_idx = port_idx
        self._mask_key = mask_key
        self._write_kwarg = write_kwarg
        self._icon_on = icon_on
        self._icon_off = icon_off
        self._attr_unique_id = f"{entry.entry_id}_{key_suffix.format(port=port_idx + 1)}"
        self._attr_name = name.format(port=port_idx + 1)
        # Device info (model/firmware come from the switch's own data).
        self._attr_device_info = build_device_info(entry.entry_id, coordinator)

    @property
    def available(self) -> bool:
        """Return if entity is available.

        Always True, mirroring the sensor platform: when the switch cannot be
        reached the entity keeps serving its last known state instead of
        flipping to "unavailable".
        """
        return True

    @property
    def _mask(self) -> int:
        """Return the current bitmask for this switch from the coordinator data."""
        port_state = (self.coordinator.data or {}).get("port_state_data.js") or {}
        return coerce_int(port_state.get(self._mask_key), 0)

    @property
    def is_on(self) -> bool:
        """Return True when the port feature is enabled."""
        return bool(self._mask & (1 << self._port_idx))

    @property
    def icon(self) -> str:
        """Return the icon based on the current state."""
        return self._icon_on if self.is_on else self._icon_off

    async def _apply(self, enabled: bool) -> None:
        """Write the new state to the switch, then resync all entities."""
        await self.coordinator.client.async_set_port(
            port_idx=self._port_idx, **{self._write_kwarg: enabled}
        )
        await self.coordinator.async_request_refresh()

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Turn the port feature on."""
        await self._apply(True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Turn the port feature off."""
        await self._apply(False)


class ZyxelGS1200PortStateSwitch(ZyxelGS1200PortSwitch):
    """Switch that enables or disables a port's network access."""

    def __init__(
        self,
        coordinator: ZyxelGS1200Coordinator,
        entry: ConfigEntry,
        port_idx: int,
    ) -> None:
        """Initialize the switch."""
        super().__init__(
            coordinator,
            entry,
            port_idx,
            key_suffix="port_{port}_state",
            name="Port {port} State",
            mask_key="portState",
            write_kwarg="enabled",
            icon_on="mdi:ethernet",
            icon_off="mdi:ethernet-off",
        )


class ZyxelGS1200PoeSwitch(ZyxelGS1200PortSwitch):
    """Switch that enables or disables PoE delivery on a port."""

    def __init__(
        self,
        coordinator: ZyxelGS1200Coordinator,
        entry: ConfigEntry,
        port_idx: int,
    ) -> None:
        """Initialize the switch."""
        super().__init__(
            coordinator,
            entry,
            port_idx,
            key_suffix="port_{port}_poe",
            name="Port {port} PoE",
            mask_key="portPoE",
            write_kwarg="poe",
            icon_on="mdi:flash",
            icon_off="mdi:flash-off",
        )


class ZyxelGS1200SettingSwitch(CoordinatorEntity, SwitchEntity):
    """A switch for one device-wide setting from the Management page.

    The current value rides along in the polled ``system_data.js``
    (``sys_eee_state`` / ``sys_led_state``), so reading it costs nothing
    extra. Toggling posts the same single-field form the switch's own web UI
    submits (``eee.cgi`` / ``led_cfg.cgi``); the client verifies the new
    value was accepted before reporting success, because the flaky web server
    sometimes drops the write response entirely (see
    ``ZyxelGS1200Client._set_management_setting``).
    """

    def __init__(
        self,
        coordinator: ZyxelGS1200Coordinator,
        entry: ConfigEntry,
        *,
        key_suffix: str,
        name: str,
        state_key: str,
        setter: Callable[[bool], Awaitable[None]],
        icon_on: str,
        icon_off: str,
    ) -> None:
        """Initialize the switch."""
        super().__init__(coordinator)
        self._state_key = state_key
        self._setter = setter
        self._icon_on = icon_on
        self._icon_off = icon_off
        self._attr_unique_id = f"{entry.entry_id}_{key_suffix}"
        self._attr_name = name
        # Device info (model/firmware come from the switch's own data).
        self._attr_device_info = build_device_info(entry.entry_id, coordinator)

    @property
    def available(self) -> bool:
        """Return if entity is available.

        Always True, mirroring the port switches: when the switch cannot be
        reached the entity keeps serving its last known state instead of
        flipping to "unavailable".
        """
        return True

    @property
    def is_on(self) -> bool:
        """Return True when the setting is enabled."""
        sys_data = (self.coordinator.data or {}).get("system_data.js") or {}
        return bool(coerce_int(sys_data.get(self._state_key), 0))

    @property
    def icon(self) -> str:
        """Return the icon based on the current state."""
        return self._icon_on if self.is_on else self._icon_off

    async def _apply(self, enabled: bool) -> None:
        """Write the new state to the switch, then resync all entities."""
        await self._setter(enabled)
        await self.coordinator.async_request_refresh()

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Turn the setting on."""
        await self._apply(True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Turn the setting off."""
        await self._apply(False)
