"""API client for Zyxel GS1200 (v1-style web interface) switches.

The GS1200 series has no SNMP and no REST API. Statistics are read from the
switch's web configurator by logging in via ``/login.cgi`` (the password is
obfuscated with a simple character-shift scheme in the browser JS) and then
fetching the static ``*_data.js`` state files the UI itself consumes.

Notes:
- The switch allows only ONE active management session. If a user is logged
  in via the web UI, login fails until that session is released (we call
  ``/logout.cgi`` to try and free it, with retries).
- The web server is flaky: requests sometimes return without a body, so
  requests are retried.
"""

from __future__ import annotations

import asyncio
import logging
import random
import re
import string
from urllib.parse import quote

import aiohttp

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


class ZyxelGS1200Error(Exception):
    """Base error for the Zyxel GS1200 client."""


class ZyxelGS1200AuthError(ZyxelGS1200Error):
    """Raised when login fails (e.g. another session is active)."""


class ZyxelGS1200Client:
    """Async client for a single Zyxel GS1200 switch."""

    def __init__(
        self,
        host: str,
        password: str,
        session: aiohttp.ClientSession,
        max_retries: int = 3,
        retry_delay: float = 1.0,
    ) -> None:
        self._host = host
        self._password = password
        self._session = session
        self._max_retries = max_retries
        self._retry_delay = retry_delay
        self._token: str | None = None
        self._base_url = f"http://{host}"

    async def _request(self, path: str, *, data: str | None = None) -> str:
        """Perform an HTTP request with retry, returning the response body."""
        url = f"{self._base_url}{path}"
        last_error: Exception | None = None
        for attempt in range(self._max_retries):
            try:
                headers = {}
                if self._token:
                    headers["Cookie"] = f"token={self._token}"
                if data is not None:
                    async with self._session.post(
                        url,
                        data=data,
                        headers={
                            **headers,
                            "Content-Type": "application/x-www-form-urlencoded",
                        },
                        timeout=aiohttp.ClientTimeout(total=15),
                    ) as resp:
                        if resp.status != 200:
                            raise ZyxelGS1200Error(
                                f"Request to {url} returned HTTP {resp.status}"
                            )
                        return await resp.text()
                async with self._session.get(
                    url, headers=headers, timeout=aiohttp.ClientTimeout(total=15)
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
        """Log in to the switch, retrying while another session is active."""
        # Try to release any stale session first.
        try:
            await self._request("/logout.cgi")
        except ZyxelGS1200Error:
            pass

        body = "password=" + quote(encrypt_password(self._password), safe="")
        for attempt in range(self._max_retries + 2):
            try:
                resp = await self._request("/login.cgi", data=body)
            except ZyxelGS1200Error as err:
                _LOGGER.debug("Login attempt %d error: %s", attempt + 1, err)
                await asyncio.sleep(self._retry_delay)
                continue

            if BLOCKED_MARKER in resp:
                _LOGGER.debug("Login blocked (session active), retrying...")
                await asyncio.sleep(self._retry_delay)
                continue

            match = re.search(r"token=([^;\s]+)", resp)
            if match:
                self._token = match.group(1)
                _LOGGER.debug("Logged in to %s (token=%s)", self._host, self._token)
                return

            # No token and not blocked: unexpected response.
            _LOGGER.debug("Unexpected login response: %s", resp[:200])
            await asyncio.sleep(self._retry_delay)

        raise ZyxelGS1200AuthError(
            f"Could not log in to {self._host}: another session may be active "
            "or credentials are wrong."
        )

    async def logout(self) -> None:
        """Release the session so the web UI can be used again."""
        if not self._token:
            return
        try:
            await self._request("/logout.cgi")
        except ZyxelGS1200Error:
            pass
        self._token = None

    async def fetch_data_files(self) -> dict:
        """Fetch and parse all ``*_data.js`` state files."""
        if not self._token:
            await self.login()

        result: dict = {}
        for name in DATA_FILES:
            try:
                text = await self._request(f"/{name}")
            except ZyxelGS1200Error as err:
                _LOGGER.warning("Could not fetch %s: %s", name, err)
                continue
            if BLOCKED_MARKER in text:
                # Session was taken over; re-login once.
                _LOGGER.debug("Session lost while fetching %s, re-login", name)
                await self.login()
                try:
                    text = await self._request(f"/{name}")
                except ZyxelGS1200Error as err:
                    _LOGGER.warning("Could not fetch %s after re-login: %s", name, err)
                    continue
            result[name] = _parse_js_vars(text)
        return result

    async def async_update(self) -> dict:
        """Login, fetch all data files, and return parsed stats."""
        await self.login()
        try:
            return await self.fetch_data_files()
        finally:
            await self.logout()