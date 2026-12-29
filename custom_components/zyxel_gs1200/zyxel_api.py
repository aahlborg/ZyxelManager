"""API client for Zyxel GS1200 (v1-style web interface) switches.

The GS1200 series has no SNMP and no REST API. Statistics are read from the
switch's web configurator by logging in via ``/login.cgi`` (the password is
obfuscated with a simple character-shift scheme in the browser JS) and then
fetching the static ``*_data.js`` state files the UI itself consumes.

Notes:
- The switch allows only ONE active management session. If a user is logged
  in via the web UI, login fails until that session is released (we call
  ``/logout.html`` to try and free it, with retries).
- Patch 3+ firmware ("secure" generation, e.g. V2.00(ABMF.x)C0) signals a
  successful login by setting a ``token`` session cookie; the response body
  does NOT contain the token. Older firmware signals success/failure in the
  response body text. Both are handled.
- The web server is flaky: requests sometimes return without a body, so
  requests are retried.
"""

from __future__ import annotations

import asyncio
import logging
import random
import re
import string
from typing import Any
from urllib.parse import quote

import aiohttp
import yarl

from .const import DATA_FILES

_LOGGER = logging.getLogger(__name__)

# Charset used by the firmware's random-string generator.
RANDOM_CHARS = string.digits + string.ascii_letters

# The switch reports "already logged in" as this alert in the response body.
BLOCKED_MARKER = "already"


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


def _parse_js_array(raw: str):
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


def _form_body(payload: dict) -> str:
    """URL-encode a form payload the way the switch's web UI submits it."""
    return "&".join(
        f"{quote(str(key), safe='')}={quote(str(value), safe='')}"
        for key, value in payload.items()
    )


class ZyxelGS1200Error(Exception):
    """Base error for the Zyxel GS1200 client."""


class ZyxelGS1200AuthError(ZyxelGS1200Error):
    """Raised when login fails (e.g. another session is active)."""


class ZyxelGS1200Client:
    """Async client for a single Zyxel GS1200 switch.

    The client owns its HTTP session and cookie jar so that the switch's
    ``token`` session cookie is stored and sent automatically. The jar must
    be created with ``unsafe=True``: aiohttp refuses cookies for IP-address
    hosts otherwise, and the switch is reached by IP.
    """

    def __init__(
        self,
        host: str,
        password: str,
        max_retries: int = 3,
        retry_delay: float = 1.0,
    ) -> None:
        self._host = host
        self._password = password
        self._session = aiohttp.ClientSession(
            cookie_jar=aiohttp.CookieJar(unsafe=True)
        )
        self._max_retries = max_retries
        self._retry_delay = retry_delay
        self._token: str | None = None
        self._base_url = f"http://{host}"
        # The switch allows only ONE management session. Serialise every
        # login/fetch/write cycle so that polling and switch commands never
        # fight each other for that single slot.
        self._session_lock = asyncio.Lock()

    async def async_close(self) -> None:
        """Close the underlying HTTP session."""
        if not self._session.closed:
            await self._session.close()

    def _jar_token(self) -> str | None:
        """Return the live ``token`` session cookie, if any.

        Expired cookies (e.g. the placeholder the firmware sets on logged-out
        pages) are filtered out by the jar.
        """
        cookies = self._session.cookie_jar.filter_cookies(
            yarl.URL(self._base_url)
        )
        morsel = cookies.get("token")
        return morsel.value if morsel is not None else None

    async def _request(self, path: str, *, data: str | None = None) -> str:
        """Perform an HTTP request with retry, returning the response body.

        Session cookies (the ``token`` the switch sets on login) are attached
        automatically by the client's cookie jar.
        """
        url = f"{self._base_url}{path}"
        last_error: Exception | None = None
        for attempt in range(self._max_retries):
            try:
                if data is not None:
                    async with self._session.post(
                        url,
                        data=data,
                        headers={"Content-Type": "application/x-www-form-urlencoded"},
                        timeout=aiohttp.ClientTimeout(total=15),
                    ) as resp:
                        if resp.status != 200:
                            raise ZyxelGS1200Error(
                                f"Request to {url} returned HTTP {resp.status}"
                            )
                        return await resp.text()
                async with self._session.get(
                    url, timeout=aiohttp.ClientTimeout(total=15)
                ) as resp:
                    if resp.status != 200:
                        raise ZyxelGS1200Error(
                            f"Request to {url} returned HTTP {resp.status}"
                        )
                    return await resp.text()
            except (
                aiohttp.ClientError,
                asyncio.TimeoutError,
                ZyxelGS1200Error,
            ) as err:
                last_error = err
                _LOGGER.debug(
                    "Request to %s failed (attempt %d): %s", url, attempt + 1, err
                )
                await asyncio.sleep(self._retry_delay)
        raise ZyxelGS1200Error(f"Request to {url} failed: {last_error}")

    async def login(self) -> None:
        """Log in to the switch, retrying while another session is active.

        Success is detected in three ways, covering both firmware generations:

        1. A live ``token`` session cookie was set (Patch 3+ firmware).
        2. The response body carries ``token=...`` (some revisions).
        3. Pre-Patch-3 ("legacy") firmware has no token cookie and reports
           failure only via body text; a body without failure markers means
           success.
        """
        body = "password=" + quote(encrypt_password(self._password), safe="")

        # Try to release a stale session we may still be holding, so the
        # switch does not block this login with "logged in already".
        try:
            await self._request("/logout.html")
        except ZyxelGS1200Error:
            pass

        for attempt in range(self._max_retries + 2):
            try:
                resp = await self._request("/login.cgi", data=body)
            except ZyxelGS1200Error as err:
                _LOGGER.debug("Login attempt %d error: %s", attempt + 1, err)
                await asyncio.sleep(self._retry_delay)
                continue

            # 1. Patch 3+ firmware: success is signalled by the token cookie.
            token = self._jar_token()
            if token:
                self._token = token
                _LOGGER.debug("Logged in to %s (token=%s)", self._host, token)
                return

            # 2. Body-carried token (if a revision exposes it there).
            match = re.search(r"token=([^;\s\"&]+)", resp)
            if match:
                self._token = match.group(1)
                _LOGGER.debug("Logged in to %s (token from body)", self._host)
                return

            lowered = resp.lower()
            if BLOCKED_MARKER in lowered:
                # The switch allows only ONE management session; the web UI
                # (or a stale session) holds it. Wait and retry.
                _LOGGER.debug("Login blocked (session active), retrying...")
                await asyncio.sleep(self._retry_delay)
                continue

            if "incorrect password" in lowered:
                raise ZyxelGS1200AuthError(
                    f"Login to {self._host} failed: incorrect password."
                )

            if not resp.strip():
                # Empty body from the flaky web server; retry.
                await asyncio.sleep(self._retry_delay)
                continue

            # 3. Legacy firmware: no token cookie, no failure markers -> OK.
            self._token = "legacy"
            _LOGGER.debug("Logged in to %s (legacy firmware assumed)", self._host)
            return

        raise ZyxelGS1200AuthError(
            f"Could not log in to {self._host}: another session may be active "
            "(log out of the switch's web interface) or credentials are wrong."
        )

    async def logout(self) -> None:
        """Release the session so the web UI can be used again."""
        if not self._token:
            return
        try:
            await self._request("/logout.html")
        except ZyxelGS1200Error:
            pass
        self._token = None

    @staticmethod
    def _set_bit(mask: int, index: int, value: bool) -> int:
        """Return ``mask`` with bit ``index`` set or cleared (bit 0 = port 1)."""
        if value:
            return mask | (1 << index)
        return mask & ~(1 << index)

    async def async_set_port(
        self,
        *,
        port_idx: int,
        enabled: bool | None = None,
        poe: bool | None = None,
    ) -> None:
        """Change a port's administrative state and/or PoE delivery.

        Performs a read-modify-write against ``port_state_set.cgi``: the
        switch's current ``port_state_data.js`` is fetched, the requested
        bit(s) are changed, and the full port-settings form is posted back
        so that settings which are not being changed (other ports' state,
        per-port speed, flow control, PoE) are preserved.

        ``port_idx`` is 0-based (port 1 = 0). Bit ``i`` of the switch's
        ``portState`` / ``portPoE`` bitmasks represents port ``i + 1``.
        """
        if enabled is None and poe is None:
            raise ValueError("Either enabled or poe must be given")

        async with self._session_lock:
            await self.login()
            try:
                current = await self._fetch_data_file("port_state_data.js")
                if current is None:
                    raise ZyxelGS1200Error(
                        "Could not read the current port state from the switch"
                    )

                num_ports = port_count(current) or 8

                # Administrative state (bit per port). If the firmware does
                # not expose portState, assume every port is enabled.
                state = to_int(current.get("portState", (1 << num_ports) - 1))
                if enabled is not None:
                    state = self._set_bit(state, port_idx, enabled)

                # PoE mask. Only present on PoE-capable models; pass the
                # current value through when only the state changes.
                poe_mask: int | None = None
                if "portPoE" in current:
                    poe_mask = to_int(current["portPoE"])
                if poe is not None:
                    poe_mask = self._set_bit(poe_mask or 0, port_idx, poe)

                payload: dict[str, Any] = {
                    "g_port_state": state,
                    "g_port_flwcl": to_int(current.get("portFlctl", 0)),
                }
                speeds = current.get("portSpeed")
                for i in range(num_ports):
                    value = (
                        speeds[i]
                        if isinstance(speeds, list) and i < len(speeds)
                        else 0
                    )
                    payload[f"g_port_speed{i}"] = to_int(value)
                if poe_mask is not None:
                    payload["g_port_poe"] = poe_mask

                response = await self._request(
                    "/port_state_set.cgi", data=_form_body(payload)
                )
                if 'action="login.cgi"' in response.lower():
                    # The session died mid-write; the change was not applied.
                    raise ZyxelGS1200Error(
                        "Session lost while applying port settings"
                    )
                _LOGGER.debug(
                    "Port %d: state=%s poe=%s (g_port_state=%d, g_port_poe=%s)",
                    port_idx + 1,
                    enabled,
                    poe,
                    state,
                    poe_mask,
                )
            finally:
                await self.logout()

    @staticmethod
    def _session_lost(text: str) -> bool:
        """Return True if the response is a login page rather than data.

        When the session expires or is taken over (e.g. by the web UI), the
        switch answers requests for the ``*_data.js`` files with the login
        page instead of the requested data.
        """
        if BLOCKED_MARKER in text:
            return True
        lowered = text.lower()
        return 'action="login.cgi"' in lowered or "incorrect password" in lowered

    async def _fetch_data_file(self, name: str) -> dict | None:
        """Fetch and parse one ``*_data.js`` file.

        Re-logins once if the session was lost (the switch answers requests
        with the login page when the session expires or is taken over).
        Returns ``None`` when the file could not be fetched.
        """
        if not self._token:
            await self.login()

        try:
            text = await self._request(f"/{name}")
        except ZyxelGS1200Error as err:
            _LOGGER.warning("Could not fetch %s: %s", name, err)
            return None
        if self._session_lost(text):
            # Session expired or was taken over; re-login once and retry.
            _LOGGER.debug("Session lost while fetching %s, re-login", name)
            await self.login()
            try:
                text = await self._request(f"/{name}")
            except ZyxelGS1200Error as err:
                _LOGGER.warning("Could not fetch %s after re-login: %s", name, err)
                return None
        return _parse_js_vars(text)

    async def fetch_data_files(self) -> dict:
        """Fetch and parse all ``*_data.js`` state files."""
        if not self._token:
            await self.login()

        result: dict = {}
        for name in DATA_FILES:
            parsed = await self._fetch_data_file(name)
            if parsed is not None:
                result[name] = parsed
        return result

    async def async_update(self) -> dict:
        """Login, fetch all data files, and return parsed stats."""
        async with self._session_lock:
            await self.login()
            try:
                return await self.fetch_data_files()
            finally:
                await self.logout()