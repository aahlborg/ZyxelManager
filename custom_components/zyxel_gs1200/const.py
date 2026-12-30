"""Constants for the Zyxel GS1200 integration."""

DOMAIN = "zyxel_gs1200"

# CONF_HOST / CONF_PASSWORD are imported from homeassistant.const (they have
# been part of it since at least HA 2024.1), so they are not redefined here.
CONF_SCAN_INTERVAL = "scan_interval"

DEFAULT_SCAN_INTERVAL = 30  # seconds
DEFAULT_NAME = "Zyxel GS1200 Switch"

# Data files exposed by the switch's web server (v1-style GS1200 firmware).
DATA_FILES = [
    "system_data.js",
    "link_data.js",
    "poe_data.js",
    "port_state_data.js",
    "VLAN_1Q_List_data.js",
]

# The subset of DATA_FILES whose absence means a poll cycle has effectively
# failed: they drive the core entities (identity/uptime, port status &
# counters, and the port/PoE bitmasks the switch entities read). Optional
# files (poe_data.js, VLAN_1Q_List_data.js) are not required — they do not
# exist on every model/firmware revision.
CORE_DATA_FILES = ["system_data.js", "link_data.js", "port_state_data.js"]