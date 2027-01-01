"""Pure parsing helpers for the Zyxel GS1200 web interface.

These functions have no dependency on aiohttp or Home Assistant, so they can
be imported (and unit-tested) standalone. ``zyxel_api.py`` and the test suite
both import from here — there is exactly one copy of this logic.
"""

from __future__ import annotations

import random
import re
import string
from typing import Any

# Charset used by the firmware's random-string generator.
RANDOM_CHARS = string.digits + string.ascii_letters


def encrypt_password(password: str) -> str:
    """Replicate the firmware's password obfuscation.

    For each character of the password, prepend a random character and
    append ``chr(ord(ch) - len(password))``; finally append one random
    character. Mirrors ``encryptString()`` in the login page JS.
    """
    out = []
    n = len(password)
    for ch in password:
        out.append(random.choice(RANDOM_CHARS))
        out.append(chr(ord(ch) - n))
    out.append(random.choice(RANDOM_CHARS))
    return "".join(out)


def parse_js_array(raw: str):
    """Convert a JS array literal into a Python list (handles nested arrays)."""
    inner = raw[1:-1].strip()
    if not inner:
        return []
    items = []
    depth = 0
    current = ""
    in_str = False
    quote_char = ""
    for ch in inner:
        if in_str:
            current += ch
            if ch == quote_char:
                in_str = False
            continue
        if ch in ("'", '"'):
            in_str = True
            quote_char = ch
            current += ch
        elif ch == "[":
            depth += 1
            current += ch
        elif ch == "]":
            depth -= 1
            current += ch
        elif ch == "," and depth == 0:
            items.append(current.strip())
            current = ""
        else:
            current += ch
    if current.strip():
        items.append(current.strip())

    result = []
    for item in items:
        if item.startswith("["):
            result.append(parse_js_array(item))
        elif item.startswith("'") or item.startswith('"'):
            result.append(item[1:-1])
        else:
            try:
                result.append(int(item))
            except ValueError:
                try:
                    result.append(float(item))
                except ValueError:
                    result.append(item)
    return result


def parse_js_vars(text: str) -> dict:
    """Parse a ``*_data.js`` file into a dict of JS variables."""
    data: dict = {}
    pattern = re.compile(
        r"var\s+(\w+)\s*=\s*(\[.*?\]|'[^']*'|\"[^\"]*\"|[^;]+);",
        re.DOTALL,
    )
    for name, raw in pattern.findall(text):
        raw = raw.strip()
        if raw.startswith("["):
            try:
                data[name] = parse_js_array(raw)
            except Exception:  # noqa: BLE001
                data[name] = raw
        elif raw.startswith("'") or raw.startswith('"'):
            data[name] = raw[1:-1]
        else:
            try:
                data[name] = int(raw)
            except ValueError:
                try:
                    data[name] = float(raw)
                except ValueError:
                    data[name] = raw
    return data


def to_int(value: Any) -> int:
    """Coerce a parsed JS value (``'255'``, ``255``, ``'0xFF'``) to ``int``.

    The firmware quotes some state variables and leaves others unquoted, so
    the same bitmask can arrive as a string or an integer.
    """
    if isinstance(value, int):
        return value
    text = str(value).strip()
    return int(text, 16) if text.lower().startswith("0x") else int(text)


def coerce_int(value: Any, default: int) -> int:
    """``to_int`` with a fallback for values of an unexpected shape.

    Used when building CGI form payloads: if the firmware ever reports a
    field in a shape ``to_int`` cannot handle (e.g. a per-port list where
    a scalar bitmask is expected), the write degrades to ``default``
    instead of raising a confusing error mid-toggle.
    """
    try:
        return to_int(value)
    except (ValueError, TypeError):
        return default


def coerce_int_or_none(value: Any) -> int | None:
    """``to_int`` returning ``None`` for values of an unexpected shape.

    Used where guessing a default would be actively harmful — e.g. the PoE
    bitmask: degrading to 0 would post a mask that silently disables PoE on
    every port. Callers omit the field from the write instead.
    """
    try:
        return to_int(value)
    except (ValueError, TypeError):
        return None


def bitmask_to_ports(value: Any) -> list[int]:
    """Expand a port bitmask into a list of 1-based port numbers.

    Bit *i* of the mask corresponds to port *i+1*, the same convention used
    by the ``portState``/``portPoE`` bitmasks and the per-port entities.
    Malformed values degrade to an empty list instead of raising, so a
    firmware revision reporting an unexpected shape cannot break the VLAN
    attributes.
    """
    try:
        mask = to_int(value)
    except (ValueError, TypeError):
        return []
    if mask < 0:
        return []
    return [i + 1 for i in range(mask.bit_length()) if (mask >> i) & 1]


def decode_qvlan_row(row: Any) -> Any:
    """Decode one ``qvlans`` row into readable membership lists.

    The firmware's 802.1Q table rows are ``[vid, member_bitmap,
    tagged_bitmap]`` — *not* ``[vid, tagged, untagged]``. The first mask
    lists every port that is a member of the VLAN; the second lists which
    of those members send tagged frames. Untagged membership is therefore
    ``members - tagged``.

    Confirmed against real hardware (VLAN 1 with all ports untagged, VLAN 5
    tagged on ports 1+8 only): under the tagged/untagged reading, VLAN 5
    would list the same ports in both columns, which is semantically
    impossible — a port cannot be both tagged and untagged in one VLAN.
    Rows with an unexpected shape are returned unchanged rather than dropped.
    """
    if not isinstance(row, list):
        return row
    vid = row[0] if row else None
    members = bitmask_to_ports(row[1]) if len(row) > 1 else []
    tagged = bitmask_to_ports(row[2]) if len(row) > 2 else []
    tagged_set = set(tagged)
    untagged = [port for port in members if port not in tagged_set]
    return {"vid": vid, "members": members, "tagged": tagged, "untagged": untagged}


# The switch reports "already logged in" using this word. Word boundaries
# keep data files that merely contain the word (e.g. a VLAN named
# "already_x") from being mistaken for a blocked-session alert, and the
# check is case-insensitive everywhere it is used.
_BLOCKED_RE = re.compile(r"\balready\b", re.IGNORECASE)


def is_blocked_response(text: str) -> bool:
    """Return True when a response body signals an active management session.

    The GS1200 allows only ONE session; when the web UI (or a stale session)
    holds it, login responses carry an "already ..." alert.
    """
    return _BLOCKED_RE.search(text) is not None


def parse_speed_mbps(value: Any) -> int | None:
    """Coerce a parsed JS speed value to Mbps.

    The firmware reports port speed as a quoted string (``'1000 Mbps Full'``)
    on some revisions and as a bare number on others, so this accepts both
    (plus ``None``/garbage, which yield ``None`` instead of raising).
    """
    text = str(value).strip()
    if not text:
        return None
    first = text.split()[0]
    try:
        return int(first)
    except ValueError:
        try:
            return int(float(first))
        except ValueError:
            return None


def port_count(settings: dict) -> int:
    """Return the number of ports a parsed state file describes (0 = unknown).

    ``system_data.js`` uses ``Max_port`` while ``port_state_data.js`` uses
    ``Max_Port``; both spellings are accepted.
    """
    for key in ("Max_Port", "Max_port"):
        try:
            count = to_int(settings[key])
        except (KeyError, ValueError, TypeError):
            continue
        if count > 0:
            return count
    return 0


# Fallback port count when the polled data does not reveal one (GS1200-8).
DEFAULT_PORT_COUNT = 8


def num_ports(data: dict) -> int:
    """Return the number of physical ports from the coordinator's data.

    ``data`` is the dict of parsed ``*_data.js`` files keyed by file name.
    Falls back to ``DEFAULT_PORT_COUNT`` when no state file reveals a count.
    """
    for name in ("system_data.js", "port_state_data.js"):
        count = port_count(data.get(name) or {})
        if count > 0:
            return count
    return DEFAULT_PORT_COUNT