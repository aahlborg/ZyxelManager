"""Switch platform for the Zyxel GS1200 integration.

Two kinds of switch entities are created:

- ``Port <n> State``: the port's administrative state (the "State" column
  on the switch's own port-control page). Turning it off disables the port,
  cutting off network access for whatever is plugged into it.
- ``Port <n> PoE``: PoE delivery on a port. Only created on PoE-capable
  models (the ``port_power`` list in ``poe_data.js`` / the ``portPoE``
  bitmask in ``port_state_data.js`` reveal which ports can source power;
  on the GS1200 HP models these are ports 1-4).

Toggling performs a read-modify-write against the switch's
``port_state_set.cgi`` endpoint (see ``ZyxelGS1200Client.async_set_port``),
so settings that are not being changed are preserved.
"""

from __future__ import annotations

from typing import Any

from homeassistant.components.switch import SwitchEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from . import ZyxelGS1200Coordinator
from .const import DOMAIN
from .zyxel_api import port_count, to_int


def _num_ports(coordinator: ZyxelGS1200Coordinator) -> int:
    """Number of physical ports, from the polled data (fallback: 8)."""
    data = coordinator.data or {}
    for name in ("system_data.js", "port_state_data.js"):
        count = port_count(data.get(name) or {})
        if count > 0:
            return count
    return 8


def _poe_port_count(coordinator: ZyxelGS1200Coordinator) -> int:
    """Number of PoE-capable ports (0 on non-PoE models)."""
    data = coordinator.data or {}
    port_power = (data.get("poe_data.js") or {}).get("port_power")
    if isinstance(port_power, list) and port_power:
        return len(port_power)
    if "portPoE" in (data.get("port_state_data.js") or {}):
        # PoE models in this series source power on ports 1-4.
        return min(4, _num_ports(coordinator))
    return 0


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up the Zyxel GS1200 switch platform."""
    coordinator: ZyxelGS1200Coordinator = hass.data[DOMAIN][entry.entry_id]

    entities: list[ZyxelGS1200PortSwitch] = []
    for port_idx in range(_num_ports(coordinator)):
        entities.append(ZyxelGS1200PortStateSwitch(coordinator, entry, port_idx))
    for port_idx in range(_poe_port_count(coordinator)):
        entities.append(ZyxelGS1200PoeSwitch(coordinator, entry, port_idx))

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
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, entry.entry_id)},
            name="Zyxel GS1200 Switch",
            manufacturer="Zyxel",
            model="GS1200-8HP v2",
            sw_version=None,  # Will be updated from data
        )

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
        return to_int(port_state.get(self._mask_key, 0))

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
