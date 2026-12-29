"""Tests for the Zyxel GS1200 integration."""

import sys
import os

# Add the custom component to the path
sys.path.insert(0, os.path.join(os.path.dirname(__file__), 'custom_components', 'zyxel_gs1200'))

# Import the functions we want to test (inline versions to avoid aiohttp dependency)
import re
import string
import random

RANDOM_CHARS = string.digits + string.ascii_letters


def encrypt_password(password: str) -> str:
    """Replicate the firmware's password obfuscation."""
    out = []
    n = len(password)
    for ch in password:
        out.append(random.choice(RANDOM_CHARS))
        out.append(chr(ord(ch) - n))
    out.append(random.choice(RANDOM_CHARS))
    return "".join(out)


def _parse_js_array(raw: str):
    """Convert a JS array literal into a Python list."""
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
            result.append(_parse_js_array(item))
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


def _parse_js_vars(text: str) -> dict:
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
                data[name] = _parse_js_array(raw)
            except Exception:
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


def to_int(value) -> int:
    """Coerce a parsed JS value ('255', 255, '0xFF') to int (inline copy)."""
    if isinstance(value, int):
        return value
    text = str(value).strip()
    return int(text, 16) if text.lower().startswith("0x") else int(text)


def port_count(settings: dict) -> int:
    """Return the number of ports a parsed state file describes (inline copy)."""
    for key in ("Max_Port", "Max_port"):
        try:
            count = to_int(settings[key])
        except (KeyError, ValueError, TypeError):
            continue
        if count > 0:
            return count
    return 0


def test_password_encryption():
    """Test password encryption matches expected format."""
    password = os.environ.get("ZYXEL_PASSWORD", "testpass")
    encrypted = encrypt_password(password)
    
    # Should be twice the length plus 1 (random char at end)
    assert len(encrypted) == len(password) * 2 + 1, f"Expected length {len(password)*2+1}, got {len(encrypted)}"
    
    # Verify the character shift is correct
    # For each char in password, there should be a random char followed by chr(ord(ch) - len(password))
    n = len(password)
    for i, ch in enumerate(password):
        random_char = encrypted[i * 2]
        shifted_char = encrypted[i * 2 + 1]
        assert ord(shifted_char) == ord(ch) - n, f"Char {i}: expected {chr(ord(ch) - n)}, got {shifted_char}"
    
    print("✓ Password encryption test passed")


def test_system_data_parsing():
    """Test parsing of system_data.js."""
    data = """
var Max_port = '8';
var model_name = 'GS1200-8HP v2';
var sys_dev_name = 'GS1200-8HP_v2';
var sys_fmw_ver = 'V2.00(ABMF.4)C0';
var system_uptime = '970134';
var loop = 'Normal';
var loop_status = ['Normal','Normal','Normal','Normal','Normal','Normal','Normal','Normal','Loop','Loop','Loop',];
var isTrunk0 = 0;
"""
    
    parsed = _parse_js_vars(data)
    
    assert parsed['Max_port'] == '8'
    assert parsed['model_name'] == 'GS1200-8HP v2'
    assert parsed['sys_dev_name'] == 'GS1200-8HP_v2'
    assert parsed['sys_fmw_ver'] == 'V2.00(ABMF.4)C0'
    assert parsed['system_uptime'] == '970134'
    assert parsed['loop'] == 'Normal'
    assert isinstance(parsed['loop_status'], list)
    assert len(parsed['loop_status']) == 11
    assert parsed['isTrunk0'] == 0
    
    print("✓ System data parsing test passed")


def test_link_data_parsing():
    """Test parsing of link_data.js with nested arrays."""
    data = """
var portstatus = ['Up','Up','Up','Up','Up','Down','Down','Up'];
var speed = ['1000 Mbps Full','100 Mbps Full','100 Mbps Full','100 Mbps Full','1000 Mbps Full','0 Mbps','0 Mbps','1000 Mbps Full'];
var Stats = [
['65432',13076127,0,0,'256','65432',5935801,10,0,'256',0],
['65432',1965038,0,0,'256','65432',2089661,0,0,'256',0],
['65432',0,0,0,'256','65432',0,0,0,'256',0]];
"""
    
    parsed = _parse_js_vars(data)
    
    assert parsed['portstatus'] == ['Up','Up','Up','Up','Up','Down','Down','Up']
    assert len(parsed['speed']) == 8
    assert len(parsed['Stats']) == 3
    
    # Check nested array structure
    assert isinstance(parsed['Stats'][0], list)
    assert parsed['Stats'][0][0] == '65432'
    assert parsed['Stats'][0][1] == 13076127
    assert parsed['Stats'][0][4] == '256'
    
    print("✓ Link data parsing test passed")


def test_poe_data_parsing():
    """Test parsing of poe_data.js."""
    data = """
var total_power = 60;
var max_led_power = 50;
var port_power =[ 4.4,4.5,4.3,4.8];
 var total_real_power = 18.1;
"""
    
    parsed = _parse_js_vars(data)
    
    assert parsed['total_power'] == 60
    assert parsed['max_led_power'] == 50
    assert isinstance(parsed['port_power'], list)
    assert len(parsed['port_power']) == 4
    assert parsed['port_power'][0] == 4.4
    assert parsed['total_real_power'] == 18.1
    
    print("✓ PoE data parsing test passed")


def test_port_state_data_parsing():
    """Test parsing of port_state_data.js (port admin state / PoE bitmasks)."""
    data = """
var Max_Port = '8';
var portState = '255';
var portPoE = '15';
var portFlctl = '0';
var portSpeed = [0,0,0,0,0,0,0,0];
"""

    parsed = _parse_js_vars(data)

    assert port_count(parsed) == 8
    # The firmware may quote the bitmasks as strings or leave them as ints;
    # both must coerce to the same value.
    assert to_int(parsed["portState"]) == 255
    assert to_int(parsed["portPoE"]) == 15
    assert to_int(parsed["portFlctl"]) == 0
    assert isinstance(parsed["portSpeed"], list)
    assert len(parsed["portSpeed"]) == 8

    # Unquoted variants parse to ints directly.
    data2 = """
var Max_Port = 5;
var portState = 31;
var portPoE = 15;
"""
    parsed2 = _parse_js_vars(data2)
    assert port_count(parsed2) == 5
    assert to_int(parsed2["portState"]) == 31

    print("✓ Port state data parsing test passed")


def test_to_int_coercion():
    """Test coercion of parsed JS values to int."""
    assert to_int("255") == 255
    assert to_int(255) == 255
    assert to_int("0xFF") == 255
    assert to_int(" 15 ") == 15
    assert to_int(0) == 0

    try:
        to_int("not-a-number")
        assert False, "Expected ValueError"
    except ValueError:
        pass

    print("✓ to_int coercion test passed")


def test_port_bitmask_layout():
    """Test the per-port bitmask layout: bit i represents port i+1.

    This is the layout used by the switch's portState/portPoE variables and
    by the g_port_state/g_port_poe form fields of port_state_set.cgi.
    """
    all_enabled = (1 << 8) - 1  # 255 for an 8-port switch
    assert all_enabled == 255

    # Disabling port 3 clears bit 2 (255 & ~4 = 251).
    mask = all_enabled & ~(1 << 2)
    assert mask == 251
    # Disabling port 1 clears bit 0; port 8 sets/clears bit 7.
    assert (all_enabled & ~(1 << 0)) == 254
    assert ((all_enabled & ~(1 << 7)) == 127)

    # Re-enabling port 3 restores the full mask.
    assert (mask | (1 << 2)) == all_enabled

    # A 4-port PoE mask: all four PoE ports on = 15 (0b1111), matching the
    # values documented for the GS1200 HP models (port1=1, port2=2, ...).
    poe_mask = 0
    for port_idx in range(4):
        poe_mask |= 1 << port_idx
    assert poe_mask == 15
    poe_mask &= ~(1 << 1)  # turn PoE off on port 2
    assert poe_mask == 13
    assert not (poe_mask & (1 << 1))

    print("✓ Port bitmask layout test passed")


def test_speed_parsing():
    """Test parsing speed strings like '1000 Mbps Full'."""
    speed_str = "1000 Mbps Full"
    parts = speed_str.split()
    speed_mbps = int(parts[0])
    assert speed_mbps == 1000
    
    speed_str = "100 Mbps Full"
    parts = speed_str.split()
    speed_mbps = int(parts[0])
    assert speed_mbps == 100
    
    speed_str = "0 Mbps"
    parts = speed_str.split()
    speed_mbps = int(parts[0])
    assert speed_mbps == 0
    
    print("✓ Speed parsing test passed")


def main():
    """Run all tests."""
    print("Running Zyxel GS1200 integration tests...\n")
    
    test_password_encryption()
    test_system_data_parsing()
    test_link_data_parsing()
    test_poe_data_parsing()
    test_port_state_data_parsing()
    test_to_int_coercion()
    test_port_bitmask_layout()
    test_speed_parsing()
    
    print("\n✓ All tests passed!")


if __name__ == "__main__":
    main()