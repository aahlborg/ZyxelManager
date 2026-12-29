"""Sensor platform for the Zyxel GS1200 switch integration."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorStateClass,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import UnitOfInformation, UnitOfTime
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from . import ZyxelGS1200Coordinator
from .const import DOMAIN


@dataclass
class SensorDescription:
    """Describes a sensor entity."""

    key: str
    name: str
    unit: str | None = None
    device_class: str | None = None
    state_class: str | None = None
    icon: str | None = None


# System sensors (from system_data.js)
SYSTEM_SENSORS = {
    "sys_dev_name": SensorDescription(
        key="sys_dev_name",
        name="Device Name",
        icon="mdi:server",
    ),
    "sys_fmw_ver": SensorDescription(
        key="sys_fmw_ver",
        name="Firmware Version",
        icon="mdi:package",
    ),
    "sys_MAC": SensorDescription(
        key="sys_MAC",
        name="MAC Address",
        icon="mdi:identifier",
    ),
    "sys_IP": SensorDescription(
        key="sys_IP",
        name="IP Address",
        icon="mdi:ip-network",
    ),
    "system_uptime": SensorDescription(
        key="system_uptime",
        name="Uptime",
        unit=UnitOfTime.SECONDS,
        device_class=SensorDeviceClass.DURATION,
        state_class=SensorStateClass.MEASUREMENT,
        icon="mdi:clock-out-outline",
    ),
    "loop": SensorDescription(
        key="loop",
        name="Loop Protection",
        icon="mdi:shield-check",
    ),
}

# PoE sensors (from poe_data.js)
POE_SENSORS = {
    "total_power": SensorDescription(
        key="total_power",
        name="PoE Total Power Budget",
        unit="W",
        device_class=SensorDeviceClass.POWER,
        state_class=SensorStateClass.MEASUREMENT,
        icon="mdi:flash",
    ),
    "total_real_power": SensorDescription(
        key="total_real_power",
        name="PoE Total Power Draw",
        unit="W",
        device_class=SensorDeviceClass.POWER,
        state_class=SensorStateClass.MEASUREMENT,
        icon="mdi:flash-outline",
    ),
}


# VLAN sensors (from VLAN_1Q_List_data.js)
VLAN_SENSORS = {
    "pvids": SensorDescription(
        key="pvids",
        name="Port VLAN IDs (PVID)",
        icon="mdi:vector-square",
    ),
    "qvlans": SensorDescription(
        key="qvlans",
        name="802.1Q VLANs",
        icon="mdi:vector-arrange-bring-to-front",
    ),
}


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up the Zyxel GS1200 sensor platform."""
    coordinator: ZyxelGS1200Coordinator = hass.data[DOMAIN][entry.entry_id]

    entities: list[ZyxelGS1200Sensor] = []

    # System sensors
    for desc in SYSTEM_SENSORS.values():
        entities.append(ZyxelGS1200Sensor(coordinator, entry, desc, "system"))

    # PoE sensors
    for desc in POE_SENSORS.values():
        entities.append(ZyxelGS1200Sensor(coordinator, entry, desc, "poe"))

    # VLAN sensors
    for desc in VLAN_SENSORS.values():
        entities.append(ZyxelGS1200Sensor(coordinator, entry, desc, "vlan"))

    # Per-port sensors (link status, speed, RX/TX counters)
    num_ports = 8  # GS1200-8 has 8 ports; could be dynamic from data
    for port_idx in range(num_ports):
        port_num = port_idx + 1
        entities.append(
            ZyxelGS1200Sensor(
                coordinator,
                entry,
                SensorDescription(
                    key=f"port_{port_num}_status",
                    name=f"Port {port_num} Status",
                    icon="mdi:ethernet",
                ),
                "link",
                port_idx,
            )
        )
        entities.append(
            ZyxelGS1200Sensor(
                coordinator,
                entry,
                SensorDescription(
                    key=f"port_{port_num}_pvid",
                    name=f"Port {port_num} PVID",
                    icon="mdi:vector-square",
                ),
                "vlan",
                port_idx,
            )
        )
        entities.append(
            ZyxelGS1200Sensor(
                coordinator,
                entry,
                SensorDescription(
                    key=f"port_{port_num}_speed",
                    name=f"Port {port_num} Speed",
                    unit="Mbps",
                    state_class=SensorStateClass.MEASUREMENT,
                    icon="mdi:speedometer",
                ),
                "link",
                port_idx,
            )
        )
        entities.append(
            ZyxelGS1200Sensor(
                coordinator,
                entry,
                SensorDescription(
                    key=f"port_{port_num}_rx_bytes",
                    name=f"Port {port_num} Received",
                    unit=UnitOfInformation.BYTES,
                    device_class=SensorDeviceClass.DATA_SIZE,
                    state_class=SensorStateClass.TOTAL_INCREASING,
                    icon="mdi:download",
                ),
                "link",
                port_idx,
            )
        )
        entities.append(
            ZyxelGS1200Sensor(
                coordinator,
                entry,
                SensorDescription(
                    key=f"port_{port_num}_tx_bytes",
                    name=f"Port {port_num} Transmitted",
                    unit=UnitOfInformation.BYTES,
                    device_class=SensorDeviceClass.DATA_SIZE,
                    state_class=SensorStateClass.TOTAL_INCREASING,
                    icon="mdi:upload",
                ),
                "link",
                port_idx,
            )
        )

    async_add_entities(entities)


class ZyxelGS1200Sensor(CoordinatorEntity, SensorEntity):
    """Representation of a Zyxel GS1200 sensor."""

    def __init__(
        self,
        coordinator: ZyxelGS1200Coordinator,
        entry: ConfigEntry,
        description: SensorDescription,
        data_source: str,
        port_idx: int | None = None,
    ) -> None:
        """Initialize the sensor."""
        super().__init__(coordinator)
        self._attr_unique_id = f"{entry.entry_id}_{description.key}"
        self._attr_name = description.name
        self._attr_native_unit_of_measurement = description.unit
        self._attr_device_class = description.device_class
        self._attr_state_class = description.state_class
        self._attr_icon = description.icon
        self._data_source = data_source
        self._port_idx = port_idx
        self._description = description

        # Device info
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, entry.entry_id)},
            name="Zyxel GS1200 Switch",
            manufacturer="Zyxel",
            model="GS1200-8HP v2",
            sw_version=None,  # Will be updated from data
        )

    @property
    def available(self) -> bool:
        """Return if entity is available."""
        return self.coordinator.last_update_success

    @property
    def native_value(self) -> Any:
        """Return the state of the sensor."""
        if not self.coordinator.data:
            return None

        if self._data_source == "system":
            value = self.coordinator.data.get("system_data.js", {}).get(
                self._description.key
            )
            # Numeric-looking values (e.g. uptime) are returned as strings by
            # the JS parser; convert so sensors with units work properly.
            if isinstance(value, str) and value.isdigit():
                return int(value)
            return value

        if self._data_source == "poe":
            return self.coordinator.data.get("poe_data.js", {}).get(self._description.key)

        if self._data_source == "vlan":
            vlan_data = self.coordinator.data.get("VLAN_1Q_List_data.js", {})
            if self._description.key.endswith("_pvid"):
                # Per-port PVID: pvids is a list of PVID per port (index 8, 9
                # are the trunk pseudo-ports on the GS1200 and report 0).
                pvids = vlan_data.get("pvids", [])
                if self._port_idx is not None and self._port_idx < len(pvids):
                    return pvids[self._port_idx]
                return None
            if self._description.key == "pvids":
                # Aggregate PVID sensor: return the full list as attributes.
                return vlan_data.get("pvids", [])
            if self._description.key == "qvlans":
                # qvlans: list of [vid, tagged_ports_bitmap, untagged_bitmap]
                # e.g. ['1', '0xFF', '0x0'] = VLAN 1, ports 1-8 tagged, none untagged.
                return vlan_data.get("qvlans", [])
            return None

        if self._data_source == "link" and self._port_idx is not None:
            link_data = self.coordinator.data.get("link_data.js", {})
            portstatus = link_data.get("portstatus", [])
            speed = link_data.get("speed", [])
            stats = link_data.get("Stats", [])

            if self._description.key.endswith("_status"):
                if self._port_idx < len(portstatus):
                    return portstatus[self._port_idx]
            elif self._description.key.endswith("_speed"):
                if self._port_idx < len(speed):
                    # Parse "1000 Mbps Full" -> 1000
                    speed_str = speed[self._port_idx]
                    try:
                        return int(speed_str.split()[0])
                    except (ValueError, IndexError):
                        return None
            elif self._description.key.endswith("_rx_bytes"):
                if self._port_idx < len(stats):
                    # Stats row: [rx_pkts?, rx_bytes, rx_err, rx_drop, mtu,
                    #            tx_pkts?, tx_bytes, tx_err, tx_drop, mtu, 0]
                    # Verified empirically: column 1 = received bytes,
                    # column 6 = transmitted bytes (cumulative counters).
                    port_stats = stats[self._port_idx]
                    if len(port_stats) > 1:
                        try:
                            return int(port_stats[1])
                        except (ValueError, TypeError):
                            return None
            elif self._description.key.endswith("_tx_bytes"):
                if self._port_idx < len(stats):
                    port_stats = stats[self._port_idx]
                    if len(port_stats) > 6:
                        try:
                            return int(port_stats[6])
                        except (ValueError, TypeError):
                            return None

        return None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return additional state attributes."""
        attrs = {}
        if self._data_source == "system" and self.coordinator.data:
            sys_data = self.coordinator.data.get("system_data.js", {})
            attrs["firmware_build_date"] = sys_data.get("sys_bld_date")
            attrs["subnet_mask"] = sys_data.get("sys_sbnt_msk")
            attrs["gateway"] = sys_data.get("sys_gateway")
        return attrs