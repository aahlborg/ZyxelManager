# AGENTS.md — developer & agent notes

Implementation details for working on this integration. End-user documentation
(installation, configuration, behavior notes) lives in `README.md`.

## Architecture: how it works

The GS1200 series switches have no SNMP and no REST API. The integration reads
statistics through the switch's own web interface:

1. Logs in via `/login.cgi`, replicating the firmware's password obfuscation:
   for each character of the password, prepend a random character and append
   `chr(ord(ch) - len(password))` (mirrors `encryptString()` in the login page
   JS).
2. Fetches the static `*_data.js` state files the web UI itself consumes:
   - `system_data.js`: system information, uptime, loop status
   - `link_data.js`: port status, speed, traffic counters
   - `poe_data.js`: PoE power budget and draw
   - `port_state_data.js`: port configuration state
   - `VLAN_1Q_List_data.js`: 802.1Q VLAN table and per-port PVIDs

### Project structure

```
ZyxelManager/
├── custom_components/
│   └── zyxel_gs1200/
│       ├── __init__.py          # Integration setup and coordinator
│       ├── config_flow.py       # UI configuration flow (incl. reauth)
│       ├── icon.png             # Integration icon (HA loads it by convention)
│       ├── const.py             # Constants
│       ├── manifest.json        # Integration manifest
│       ├── parsers.py           # Pure JS/data parsing helpers (no HA/aiohttp deps)
│       ├── sensor.py            # Sensor platform
│       ├── strings.json         # Source strings (build-time)
│       ├── switch.py            # Switch platform (port state + PoE control)
│       ├── translations/
│       │   └── en.json         # Runtime UI strings (what HA actually reads)
│       └── zyxel_api.py         # API client for the switch
├── hacs.json                    # HACS repository metadata
├── test_integration.py           # Unit tests
├── README.md                    # End-user documentation
└── LICENSE                      # MIT license
```

`parsers.py` is deliberately free of aiohttp/Home Assistant dependencies so the
tests can import it standalone. Keep it that way.

## Implementation notes & gotchas

- **Single management session**: the switch allows only ONE active management
  session. The client serialises all requests with an `asyncio.Lock`, and on a
  blocked login it calls `/logout.html` to try and free the session, with
  retries. This constraint also applies to writes.
- **Login success detection**: Patch 3+ firmware (e.g. `V2.00(ABMF.x)C0`)
  signals success by setting a `token` session cookie — the response body does
  NOT contain the token. Older firmware signals success/failure in the response
  body text. Both are handled.
- **Flaky web server**: requests sometimes return without a body, so requests
  are retried. `login()` passes `attempts=1` to avoid multiplying retries;
  worst case is `max_retries + 2` requests.
- **Blocked-session detection**: `is_blocked_response()` matches the firmware's
  "already logged in" wording with a `\balready\b` word-boundary regex
  (case-insensitive), avoiding false positives on unrelated text.
- **Empty/partial polls**: the coordinator raises `UpdateFailed` when no data
  file parses, and when any of `CORE_DATA_FILES` (`system_data.js`,
  `link_data.js`, `port_state_data.js`) is missing. `poe_data.js` and
  `VLAN_1Q_List_data.js` are optional — they don't exist on every model.
- **Auth errors**: `ZyxelGS1200InvalidAuth` becomes `ConfigEntryAuthFailed`
  in both setup and the coordinator, triggering HA's reauth flow. The config
  flow distinguishes `invalid_auth` from `cannot_connect`.
- **Writing switch configuration**: toggling a port-state or PoE switch
  performs a read-modify-write against `port_state_set.cgi` — the same endpoint
  the web UI's port-control page uses. Fields the switch didn't report are
  OMITTED from the payload rather than guessed (posting `0` would silently
  reset speed/duplex/flow-control settings). Needs real-hardware confirmation
  that the CGI tolerates missing fields.
- **Port count**: `num_ports()` checks `Max_port`/`Max_Port` in the state
  files, falling back to 8. Sensors and switches use it for entity creation.
- **Port counter math**: the `Stats` rows in `link_data.js` count frames, not
  bytes. Following the switch's own web UI logic: TX(Pkts) = columns 1 + 2 + 3,
  RX(Pkts) = columns 6 + 7 + 8 + 10 (cumulative since last switch reboot;
  columns 0/4 are fixed constants `65432`/`256`).
- **802.1Q table columns**: `VLAN_1Q_List_data.js` reports `qvlans` rows as
  `[vid, member_bitmap, tagged_bitmap]` — *not* `[vid, tagged, untagged]`.
  Untagged membership is `members - tagged`, computed by `decode_qvlan_row`.
  Confirmed on real hardware: under the tagged/untagged reading, a VLAN with
  tagged members on ports 1+8 lists the same ports in both columns, which is
  semantically impossible. Bit *i* = port *i+1* throughout.
- **Port bitmasks**: bit *i* of `portState`/`portPoE` corresponds to port
  *i+1* (`coerce_int` degrades malformed values instead of raising). The same
  layout is expanded to 1-based port lists by `bitmask_to_ports`.
- **PoE-capable ports**: detected from `port_power` in `poe_data.js` / the
  `portPoE` bitmask in `port_state_data.js`; on GS1200 HP models these are
  ports 1–4. Non-PoE models get no PoE switches.
- **Management-page settings (EEE, LED ECO)**: the device-wide 802.3az EEE
  and LED ECO mode settings live on `Management.html` and are written by
  posting a single form field to `eee.cgi` (`eee_state_f`) / `led_cfg.cgi`
  (`led_state_f`), value 0/1; the resulting state is reported back as
  `sys_eee_state` / `sys_led_state` (quoted `'0'`/`'1'` strings) in
  `system_data.js`, which is already polled — so reading costs no extra
  requests. Writes go through `ZyxelGS1200Client._set_management_setting`,
  which does **not** trust the POST response: `eee.cgi` applies the change
  but then drops the connection without ever sending a body (observed on
  every request), so success is decided by re-reading `system_data.js` and
  checking the variable (`_setting_applied`), retrying until the switch
  confirms. The setting-switch entities are only created when the polled
  `system_data.js` carries the variable, mirroring the PoE gating.
- **Unsupported variants**: GS1200 v1 models with RSA login and the
  GS1900/GS1920 series (`cgi-bin/dispatcher.cgi`) are NOT supported.

## Testing

Run the unit tests:

```bash
python3 test_integration.py
```

The test functions are plain `assert`-based, so `pytest test_integration.py`
works too if pytest is installed. The tests import the *real* parsing helpers
from `custom_components/zyxel_gs1200/parsers.py`, so there is no duplicated
logic to drift. They verify:

- Password encryption matches the firmware's obfuscation scheme (tested with
  password lengths 8/1/10 to cover the character-shift edge cases)
- JavaScript data file parsing works correctly (system, link, PoE, port-state)
- Speed parsing handles quoted strings (`"1000 Mbps Full"`), bare numbers, and garbage
- Port-count detection (`Max_port`/`Max_Port`) drives entity creation on 5- and 8-port models
- Bitmask coercion (`coerce_int`) and the per-port bitmask layout (bit *i* = port *i+1*)
- Bitmask-to-port-list expansion (`bitmask_to_ports`) used for the VLAN table attributes
- 802.1Q table row decoding (`decode_qvlan_row`), including the corrected
  `[vid, member_bitmap, tagged_bitmap]` column layout
- The word-boundary "already logged in" session-blocked marker
- The Management-page setting state variables (`sys_eee_state` /
  `sys_led_state`) as the firmware reports them (quoted `'0'`/`'1'`)

Note: `homeassistant` is NOT installed in the development environment — only
`parsers.py` and the tests can run here; the rest is compile-checked only.
