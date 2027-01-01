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
from homeassistant.const import UnitOfTime
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from . import ZyxelGS1200Coordinator, build_device_info
from .const import DOMAIN
from .parsers import bitmask_to_ports, num_ports, parse_speed_mbps


def _decode_qvlan_row(row: Any) -> Any:
    """Decode one ``qvlans`` row into a readable dict.

    Rows are ``[vid, tagged_bitmap, untagged_bitmap]``; the bitmaps are
    expanded to 1-based port-number lists so users don't have to read hex.
    Rows with an unexpected shape are returned unchanged rather than dropped.
    """
    if not isinstance(row, list):
        return row
    vid = row[0] if row else None
    tagged = bitmask_to_ports(row[1]) if len(row) > 1 else []
    untagged = bitmask_to_ports(row[2]) if len(row) > 2 else []
    return {"vid": vid, "tagged": tagged, "untagged": untagged}


@dataclass
class SensorDescription:
    """Describes a sensor entity."""

    key: str
    name: str
    unit: str | None = None
    device_class: str | None = None
    state_class: str | None = None
    icon: str | None = None


def _port_total_counter(
    coordinator: ZyxelGS1200Coordinator, port_idx: int, direction: str
) -> int | None:
    """Cumulative frame counter for one port from the ``Stats`` rows.

    Each row has 11 columns; per Zyxel's web UI (and confirmed on their
    support forum), the frame totals are:

    - TX frames = columns 1 + 2 + 3
    - RX frames = columns 6 + 7 + 8 + 10

    (Columns 0 and 4 are fixed constants ``65432`` / ``256``, and columns
    5, 9 and 11 are unused.)
    """
    stats = coordinator.data.get("link_data.js", {}).get("Stats", [])
    if port_idx >= len(stats):
        return None
    row = stats[port_idx]
    try:
        if direction == "tx":
            return int(row[1]) + int(row[2]) + int(row[3])
        return int(row[6]) + int(row[7]) + int(row[8]) + int(row[10])
    except (ValueError, TypeError, IndexError):
        return None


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


# VLAN sensors (from VLAN_1Q_List_data.js). The per-port PVIDs are exposed
# as individual "Port N PVID" sensors (created per port below); the full
# PVID list also rides along as an attribute on the 802.1Q sensor, so no
# separate aggregate PVID entity is needed.
VLAN_SENSORS = {
    "qvlans": SensorDescription(
        key="qvlans",
        name="802.1Q VLANs",
        icon="mdi:arrange-bring-to-front",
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

    # Per-port sensors (link status, speed, RX/TX counters). The port count
    # comes from the polled data (fallback: 8), matching the switch platform.
    for port_idx in range(num_ports(coordinator.data or {})):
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
                    key=f"port_{port_num}_rx_packets",
                    name=f"Port {port_num} Received",
                    unit="packets",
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
                    key=f"port_{port_num}_tx_packets",
                    name=f"Port {port_num} Transmitted",
                    unit="packets",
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

        # Device info (model/firmware come from the switch's own data).
        self._attr_device_info = build_device_info(entry.entry_id, coordinator)

    @property
    def available(self) -> bool:
        """Return if entity is available.

        Always True: when the switch cannot be reached (e.g. login is blocked
        because the web UI holds the switch's only management session), the
        sensors keep serving their last known value instead of flipping to
        "unavailable". The failure is still reported via the coordinator's
        logs and the ``stale`` attribute until a fetch succeeds again.
        """
        return True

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
                # are the trunk pseudo-ports on the GS1200 and report 0). The
                # per-port sensors are the only PVID entities: the aggregate
                # one was removed because it just duplicated these states
                # (and leaked the trunk pseudo-ports into its value).
                pvids = vlan_data.get("pvids", [])
                if self._port_idx is not None and self._port_idx < len(pvids):
                    return pvids[self._port_idx]
                return None
            if self._description.key == "qvlans":
                # qvlans: list of [vid, tagged_ports_bitmap, untagged_bitmap]
                # e.g. ['1', '0xFF', '0x0'] = VLAN 1, ports 1-8 tagged, none
                # untagged. HA states must be primitive, so the state is a
                # comma-separated list of the VLAN IDs ("1,10,20"); the
                # decoded membership table goes to extra_state_attributes.
                qvlans = vlan_data.get("qvlans", [])
                if isinstance(qvlans, list):
                    return (
                        ",".join(
                            str(row[0]) if isinstance(row, list) and row else str(row)
                            for row in qvlans
                        )
                        if qvlans
                        else None
                    )
                return qvlans
            return None

        if self._data_source == "link" and self._port_idx is not None:
            link_data = self.coordinator.data.get("link_data.js", {})
            portstatus = link_data.get("portstatus", [])
            speed = link_data.get("speed", [])

            if self._description.key.endswith("_status"):
                if self._port_idx < len(portstatus):
                    return portstatus[self._port_idx]
            elif self._description.key.endswith("_speed"):
                if self._port_idx < len(speed):
                    # Parse "1000 Mbps Full" -> 1000; tolerate bare numbers.
                    return parse_speed_mbps(speed[self._port_idx])
            elif self._description.key.endswith("_rx_packets"):
                # Cumulative received frames (columns 6 + 7 + 8 + 10 of the
                # Stats row), matching the switch's RX(Pkts) counter.
                return _port_total_counter(self.coordinator, self._port_idx, "rx")
            elif self._description.key.endswith("_tx_packets"):
                # Cumulative transmitted frames (columns 1 + 2 + 3), matching
                # the switch's TX(Pkts) counter.
                return _port_total_counter(self.coordinator, self._port_idx, "tx")

        return None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return additional state attributes."""
        attrs = {}
        if not self.coordinator.last_update_success:
            # The last fetch failed; the state shown is the last known value.
            attrs["stale"] = True
        if self._data_source == "system" and self.coordinator.data:
            sys_data = self.coordinator.data.get("system_data.js", {})
            attrs["firmware_build_date"] = sys_data.get("sys_bld_date")
            attrs["subnet_mask"] = sys_data.get("sys_sbnt_msk")
            attrs["gateway"] = sys_data.get("sys_gateway")
        if self._data_source == "vlan" and self.coordinator.data:
            # The 802.1Q aggregate sensor keeps its state primitive (the VLAN
            # ID list); the decoded membership table lives here as an
            # attribute. Bitmaps are decoded to 1-based port numbers so users
            # don't have to read hex.
            vlan_data = self.coordinator.data.get("VLAN_1Q_List_data.js", {})
            if self._description.key == "qvlans":
                # The full per-port PVID list rides along as an attribute (the
                # dedicated aggregate PVID sensor was removed as redundant with
                # the per-port PVID entities). It is the raw list the switch
                # reports: entries past the physical port count are the
                # GS1200's trunk pseudo-ports (index 8, 9 on an 8-port model).
                attrs["pvids"] = vlan_data.get("pvids", [])
                qvlans = vlan_data.get("qvlans", [])
                attrs["qvlans"] = (
                    [_decode_qvlan_row(row) for row in qvlans]
                    if isinstance(qvlans, list)
                    else qvlans
                )
        return attrs