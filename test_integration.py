"""Tests for the Zyxel GS1200 integration.

These import the *real* parsing functions from
``custom_components/zyxel_gs1200/parsers.py`` so the tests exercise exactly
the code the integration runs at runtime. ``parsers.py`` is deliberately
free of aiohttp/Home Assistant dependencies, which is what makes this
possible without installing them.
"""

import os
import sys

# Make the component's parsers module importable as a top-level module.
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "custom_components", "zyxel_gs1200"))

from parsers import (
    bitmask_to_ports,
    coerce_int,
    coerce_int_or_none,
    decode_qvlan_row,
    encrypt_password,
    is_blocked_response,
    num_ports,
    parse_js_vars,
    parse_speed_mbps,
    port_count,
    to_int,
)


def test_password_encryption():
    """Test password encryption matches expected format."""
    # A few fixed passwords of different lengths: the character shift is
    # ord(ch) - len(password), so the offset depends on the length.
    for password in ("testpass", "a", "0123456789"):
        encrypted = encrypt_password(password)

        # Should be twice the length plus 1 (random char at end)
        assert len(encrypted) == len(password) * 2 + 1, (
            f"Expected length {len(password)*2+1}, got {len(encrypted)}"
        )

        # Verify the character shift is correct
        # For each char in password, there should be a random char followed
        # by chr(ord(ch) - len(password))
        n = len(password)
        for i, ch in enumerate(password):
            random_char = encrypted[i * 2]
            shifted_char = encrypted[i * 2 + 1]
            assert ord(shifted_char) == ord(ch) - n, (
                f"Char {i}: expected {chr(ord(ch) - n)}, got {shifted_char}"
            )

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

    parsed = parse_js_vars(data)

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

    parsed = parse_js_vars(data)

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

    parsed = parse_js_vars(data)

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

    parsed = parse_js_vars(data)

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
    parsed2 = parse_js_vars(data2)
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


def test_num_ports_detection():
    """Test the shared port-count helper used by both platforms."""
    # system_data.js spelling (Max_port) wins when present.
    assert num_ports({"system_data.js": {"Max_port": "5"}}) == 5
    # port_state_data.js spelling (Max_Port) as fallback source.
    assert num_ports({"port_state_data.js": {"Max_Port": "4"}}) == 4
    # Unquoted ints work too.
    assert num_ports({"system_data.js": {"Max_port": 8}}) == 8
    # Garbage / missing values fall back to the default of 8.
    assert num_ports({}) == 8
    assert num_ports({"system_data.js": {"Max_port": "junk"}}) == 8
    assert num_ports({"system_data.js": {"Max_port": "0"}}) == 8

    print("✓ num_ports detection test passed")


def test_coerce_int():
    """Test graceful int coercion for unexpected value shapes."""
    # Normal shapes coerce as before.
    assert coerce_int("255", 0) == 255
    assert coerce_int(255, 7) == 255
    assert coerce_int("0xFF", 0) == 255

    # Unexpected shapes fall back to the default instead of raising, so a
    # firmware revision that reports portFlctl as a list cannot crash a
    # port toggle mid-write.
    assert coerce_int(["1", "0"], 5) == 5
    assert coerce_int(None, 3) == 3
    assert coerce_int("junk", 42) == 42
    assert coerce_int("", 9) == 9

    print("✓ coerce_int test passed")


def test_coerce_int_or_none():
    """Test the None-returning coercion used where guessing is harmful.

    coerce_int_or_none is used for the PoE bitmask: degrading to 0 would
    post a mask that silently disables PoE on every port, so an unexpected
    shape must surface as None (and the caller fails loudly) instead.
    """
    # Normal shapes coerce as before.
    assert coerce_int_or_none("255") == 255
    assert coerce_int_or_none(255) == 255
    assert coerce_int_or_none("0xFF") == 255
    assert coerce_int_or_none(" 15 ") == 15

    # Unexpected shapes return None instead of a guessed default.
    assert coerce_int_or_none(["1", "0"]) is None
    assert coerce_int_or_none(None) is None
    assert coerce_int_or_none("junk") is None
    assert coerce_int_or_none("") is None

    print("✓ coerce_int_or_none test passed")


def test_bitmask_to_ports():
    """Test the bitmask -> 1-based port list expansion (bit i = port i+1)."""
    # All eight ports of a GS1200-8: quoted string, bare int and hex all
    # coerce the same way (the firmware's quoting is inconsistent).
    assert bitmask_to_ports("255") == [1, 2, 3, 4, 5, 6, 7, 8]
    assert bitmask_to_ports(255) == [1, 2, 3, 4, 5, 6, 7, 8]
    assert bitmask_to_ports("0xFF") == [1, 2, 3, 4, 5, 6, 7, 8]

    # Zero means "no ports", not an error.
    assert bitmask_to_ports("0") == []
    assert bitmask_to_ports(0) == []

    # Single and scattered bits: bit 2 is port 3, bits 0+3 are ports 1+4.
    assert bitmask_to_ports(4) == [3]
    assert bitmask_to_ports(9) == [1, 4]

    # Malformed shapes degrade to [] instead of raising, so an unexpected
    # firmware revision cannot break the VLAN sensor attributes.
    assert bitmask_to_ports(None) == []
    assert bitmask_to_ports("junk") == []
    assert bitmask_to_ports(["1", "0"]) == []
    assert bitmask_to_ports(-1) == []

    print("✓ bitmask_to_ports test passed")


def test_decode_qvlan_row():
    """Test the 802.1Q row decoding against a real-hardware observation.

    The firmware's qvlans rows are [vid, member_bitmap, tagged_bitmap] —
    NOT [vid, tagged, untagged]. Confirmed on a GS1200-8 configured with
    VLAN 1 (all ports untagged members) and VLAN 5 (tagged members on
    ports 1+8 only): under the tagged/untagged reading, VLAN 5 would list
    the same ports in both columns, which is semantically impossible.
    """
    # VLAN 1: all 8 ports are members, none tagged -> all untagged.
    assert decode_qvlan_row(["1", "0xFF", "0x0"]) == {
        "vid": "1",
        "members": [1, 2, 3, 4, 5, 6, 7, 8],
        "tagged": [],
        "untagged": [1, 2, 3, 4, 5, 6, 7, 8],
    }
    # VLAN 5: ports 1+8 are members and both are tagged -> no untagged.
    # (ports 1 and 8 = bits 0 and 7 -> 0x81)
    assert decode_qvlan_row(["5", "0x81", "0x81"]) == {
        "vid": "5",
        "members": [1, 8],
        "tagged": [1, 8],
        "untagged": [],
    }
    # Bare-number variants (unquoted firmware revisions) decode the same.
    assert decode_qvlan_row([1, 255, 0])["untagged"] == [1, 2, 3, 4, 5, 6, 7, 8]
    # A mixed row: members 1-4, tagged 2-3 -> untagged 1 and 4.
    assert decode_qvlan_row([10, 0x0F, 0x06])["untagged"] == [1, 4]

    # Malformed shapes degrade gracefully instead of raising.
    assert decode_qvlan_row("junk") == "junk"
    assert decode_qvlan_row([]) == {"vid": None, "members": [], "tagged": [], "untagged": []}
    assert decode_qvlan_row(["5", "junk", "junk"]) == {
        "vid": "5",
        "members": [],
        "tagged": [],
        "untagged": [],
    }
    assert decode_qvlan_row(["5", "0x81"]) == {
        "vid": "5",
        "members": [1, 8],
        "tagged": [],
        "untagged": [1, 8],
    }

    print("✓ decode_qvlan_row test passed")


def test_is_blocked_response():
    """Test the word-boundary blocked-session marker."""
    # The real alert wording matches.
    assert is_blocked_response("You are already logged in")
    assert is_blocked_response("session already in use")
    assert is_blocked_response("ALREADY logged in")  # case-insensitive

    # Words that merely contain "already" must NOT match (the old substring
    # check false-positived on e.g. a VLAN named "already_vpn").
    assert not is_blocked_response("alreadyconfigured")
    assert not is_blocked_response("var name = 'alreadyhere'")
    assert not is_blocked_response("var portstatus = ['Up']")

    print("✓ is_blocked_response test passed")


def test_speed_parsing():
    """Test the real speed parser: '1000 Mbps Full', bare numbers, garbage."""
    # Quoted strings as the GS1200-8HP v2 reports them.
    assert parse_speed_mbps("1000 Mbps Full") == 1000
    assert parse_speed_mbps("100 Mbps Full") == 100
    assert parse_speed_mbps("0 Mbps") == 0

    # Unquoted values: the JS parser returns int/float for bare numbers, so
    # the speed parser must not assume a string (fix: .split() on an int
    # used to raise AttributeError inside native_value).
    assert parse_speed_mbps(1000) == 1000
    assert parse_speed_mbps(0) == 0
    assert parse_speed_mbps("1000.0") == 1000

    # Garbage degrades to None instead of raising.
    assert parse_speed_mbps("") is None
    assert parse_speed_mbps(None) is None
    assert parse_speed_mbps("junk") is None

    print("✓ Speed parsing test passed")


def test_management_setting_state_parsing():
    """Test the Management-page settings as they arrive in system_data.js.

    The device-wide 802.3az EEE and LED ECO mode settings are reported as
    quoted '0'/'1' strings (verified on a GS1200-8HP v2). The setting
    switch entities coerce them with coerce_int, so both the quoted and the
    bare-number spellings must yield the same boolean.
    """
    data = """
var sys_eee_state = '0';
var sys_led_state = '1';
"""
    parsed = parse_js_vars(data)
    assert parsed["sys_eee_state"] == "0"
    assert parsed["sys_led_state"] == "1"

    # The is_on path: quoted strings and bare ints coerce the same way.
    assert bool(coerce_int(parsed["sys_eee_state"], 0)) is False
    assert bool(coerce_int(parsed["sys_led_state"], 0)) is True
    assert bool(coerce_int(1, 0)) is True
    assert bool(coerce_int("0", 0)) is False

    # A firmware revision without the variable must not crash the entity:
    # coerce_int falls back to the default instead of raising KeyError.
    assert bool(coerce_int(parsed.get("sys_missing_state", 0), 0)) is False

    print("✓ Management setting state parsing test passed")


def main():
    """Run all tests."""
    print("Running Zyxel GS1200 integration tests...\n")

    test_password_encryption()
    test_system_data_parsing()
    test_link_data_parsing()
    test_poe_data_parsing()
    test_port_state_data_parsing()
    test_to_int_coercion()
    test_coerce_int()
    test_coerce_int_or_none()
    test_port_bitmask_layout()
    test_bitmask_to_ports()
    test_decode_qvlan_row()
    test_num_ports_detection()
    test_is_blocked_response()
    test_speed_parsing()
    test_management_setting_state_parsing()

    print("\n✓ All tests passed!")


if __name__ == "__main__":
    main()