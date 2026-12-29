# Zyxel GS1200 Home Assistant Integration

Home Assistant custom integration for reading statistics from Zyxel GS1200 series managed switches (GS1200-8HP v2 and similar models with the v1-style web interface).

## Features

- **System sensors**: device name, firmware version, MAC address, IP address, uptime, loop protection status
- **PoE sensors**: total power budget and total power draw
- **Per-port sensors**: link status, speed, received packets, transmitted packets
- **VLAN sensors**: per-port PVID and the 802.1Q VLAN table (VID + tagged/untagged bitmaps)
- Config flow (UI-based setup, no YAML required)
- Automatic polling with configurable interval

## Installation

### Via HACS (recommended)

1. Install [HACS](https://hacs.xyz/)
2. Add this repository as a custom repository in HACS
3. Install "Zyxel GS1200 Switch"
4. Restart Home Assistant

### Manual installation

1. Copy the `custom_components/zyxel_gs1200` folder to your Home Assistant `custom_components` directory
2. Restart Home Assistant

## Configuration

1. Go to **Settings → Devices & Services → Add Integration**
2. Search for "Zyxel GS1200 Switch"
3. Enter:
   - **Host**: IP address or hostname of the switch (e.g., `192.168.1.123`)
   - **Password**: Admin password for the switch web interface
   - **Scan Interval**: Polling interval in seconds (default: 30)

## How it works

The GS1200 series switches have no SNMP or REST API. This integration reads statistics by:

1. Logging into the switch's web configurator via `/login.cgi` (replicating the firmware's password obfuscation)
2. Fetching static `*_data.js` state files that the web UI itself consumes:
   - `system_data.js`: system information, uptime, loop status
   - `link_data.js`: port status, speed, traffic counters
   - `poe_data.js`: PoE power budget and draw
   - `port_state_data.js`: port configuration state
   - `VLAN_1Q_List_data.js`: 802.1Q VLAN table and per-port PVIDs

### Important notes

- **Single session**: The switch allows only ONE active management session. If you're logged into the web UI, the integration cannot log in until you log out. The integration automatically tries to release stale sessions via `/logout.html` and retries login for a few seconds.
- **Last known value on failure**: If a fetch fails (e.g. login is blocked because the web UI holds the session), the sensors keep their last known values instead of becoming unavailable. They update again automatically once a fetch succeeds; while data is stale, the sensors carry a `stale: true` attribute.
- **Login success detection**: Patch 3+ firmware (e.g. `V2.00(ABMF.x)C0`) signals a successful login by setting a `token` session cookie — the response body does not contain it. The client detects the cookie (and also handles the body-based signalling of pre-Patch-3 firmware).
- **Flaky web server**: The switch's web server sometimes returns incomplete responses. The integration retries requests automatically.
- **Read-only**: This integration only reads statistics; it does not modify switch configuration.
- **Port counters**: The `Stats` rows in `link_data.js` count frames, not bytes. Following the switch's own web UI logic: TX(Pkts) = columns 1 + 2 + 3, RX(Pkts) = columns 6 + 7 + 8 + 10 (cumulative since last switch reboot; columns 0/4 are fixed constants `65432`/`256`).

## Supported models

- Zyxel GS1200-8HP v2 (tested)
- Zyxel GS1200-5HP v2 (likely compatible)
- Other GS1200 v2 models with the same web interface

**Not supported**: GS1200 v1 models with RSA login or the new GS1900/GS1920 series with `cgi-bin/dispatcher.cgi`.

## Project structure

```
ZyxelManager/
├── custom_components/
│   └── zyxel_gs1200/
│       ├── __init__.py          # Integration setup and coordinator
│       ├── config_flow.py       # UI configuration flow
│       ├── const.py             # Constants
│       ├── manifest.json        # Integration manifest
│       ├── sensor.py            # Sensor platform
│       └── zyxel_api.py         # API client for the switch
├── hacs.json                    # HACS repository metadata
├── test_integration.py          # Unit tests
├── README.md                    # This file
└── LICENSE                      # MIT license
```

## Testing

Run the unit tests:

```bash
python3 test_integration.py
```

The tests verify:
- Password encryption matches the firmware's obfuscation scheme
- JavaScript data file parsing works correctly
- Speed string parsing extracts Mbps values

## Credits

- Protocol reverse-engineering inspired by [zyxel-gs1200-cli](https://github.com/kryp/zyxel-gs1200-cli) and [ha-zyxel-poe](https://github.com/firepinn/ha-zyxel-poe)
- Password obfuscation scheme from the switch's login page JavaScript

## License

MIT License