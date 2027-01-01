# Zyxel GS1200 Home Assistant Integration

Home Assistant custom integration for reading statistics from — and controlling ports on — Zyxel GS1200 series managed switches (GS1200-8HP v2 and similar models with the v1-style web interface).

## Features

- **System sensors**: device name, firmware version, MAC address, IP address, uptime, loop protection status
- **PoE sensors**: total power budget and total power draw
- **Per-port sensors**: link status, speed, received packets, transmitted packets
- **VLAN sensors**: per-port PVID and the 802.1Q VLAN table (membership decoded from hex bitmaps to readable port-number lists — `members`/`tagged`/`untagged` per VLAN — in the sensor attributes)
- **Per-port switches**: enable/disable a port's network access, and enable/disable PoE delivery on PoE-capable ports
- **Device-wide switches**: IEEE 802.3az EEE and LED ECO mode (the Management page settings)
- Config flow (UI-based setup, no YAML required)
- Automatic polling with configurable interval

## Installation

Requires Home Assistant 2025.12 or newer (enforced by HACS; manual installs on older versions are not supported).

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

## Important notes

- **Single session**: The switch allows only ONE active management session. If you're logged into the web UI, the integration cannot log in until you log out. The integration automatically tries to release stale sessions and retries login for a few seconds.
- **Password changes**: If the admin password is changed on the switch, Home Assistant will prompt you to reauthenticate (Settings → Devices & Services); no manual re-entry of the host is needed.
- **Last known value on failure**: If a fetch fails, the sensors keep their last known values instead of becoming unavailable, and carry a `stale: true` attribute until data is fresh again.
- **Disabling a port**: Turning a "Port N State" switch off disables the port on the switch itself — whatever is plugged into it loses network access. Be careful not to disable the port your Home Assistant machine is connected through.
- **PoE switches**: Only created on PoE-capable models (on the GS1200-5HP v2 / GS1200-8HP v2 these are ports 1–4). Non-PoE models get no PoE switches.
- **Flaky web server**: The switch's web server sometimes returns incomplete responses; the integration retries requests automatically.

## Supported models

- Zyxel GS1200-8HP v2 (tested)
- Zyxel GS1200-5HP v2 (likely compatible)
- Other GS1200 v2 models with the same web interface

**Not supported**: GS1200 v1 models with RSA login or the new GS1900/GS1920 series.

## Credits

- Protocol reverse-engineering inspired by [zyxel-gs1200-cli](https://github.com/kryp/zyxel-gs1200-cli) and [ha-zyxel-poe](https://github.com/firepinn/ha-zyxel-poe)
- Password obfuscation scheme from the switch's login page JavaScript

## License

MIT License

---

*Implementation details, architecture, and testing information: see [AGENTS.md](AGENTS.md).*
