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
    test_speed_parsing()
    
    print("\n✓ All tests passed!")


if __name__ == "__main__":
    main()