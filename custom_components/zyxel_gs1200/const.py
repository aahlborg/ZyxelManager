"""Constants for the Zyxel GS1200 integration."""

DOMAIN = "zyxel_gs1200"

CONF_HOST = "host"
CONF_PASSWORD = "password"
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