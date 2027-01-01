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
import re
from typing import Any
from urllib.parse import quote

import aiohttp
import yarl

from .const import DATA_FILES
from .parsers import (
    coerce_int,
    coerce_int_or_none,
    encrypt_password,
    is_blocked_response,
    parse_js_vars,
    port_count,
)

_LOGGER = logging.getLogger(__name__)

# Device-wide settings from the Management page: name -> (CGI endpoint the
# web UI posts to, the single form field that form carries, the
# ``system_data.js`` variable that reports the resulting state). Verified on
# a GS1200-8HP v2 (V2.00(ABMF.x)C0): posting the field applies the change
# immediately and the value shows up in the polled system_data.js. Note that
# ``eee.cgi`` applies the change but never sends a response body (it drops
# the connection), so writes must be verified by re-reading the state file
# rather than by trusting the HTTP response — see
# ``ZyxelGS1200Client._set_management_setting``.
_MANAGEMENT_SETTINGS = {
    "eee": ("/eee.cgi", "eee_state_f", "sys_eee_state"),
    "led_eco": ("/led_cfg.cgi", "led_state_f", "sys_led_state"),
}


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


class ZyxelGS1200InvalidAuth(ZyxelGS1200AuthError):
    """Raised when the switch itself rejects the password.

    Distinct from a plain :class:`ZyxelGS1200AuthError` (ambiguous
    failures such as "another session may be active"), so callers can
    trigger Home Assistant's reauthentication flow only for genuinely
    wrong credentials.
    """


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
        # Set once the legacy-firmware login path has been taken, so the
        # warning is logged once per client instead of on every poll cycle.
        self._legacy_login_warned = False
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

    async def _request(
        self, path: str, *, data: str | None = None, attempts: int | None = None
    ) -> str:
        """Perform an HTTP request with retry, returning the response body.

        Session cookies (the ``token`` the switch sets on login) are attached
        automatically by the client's cookie jar. ``attempts`` overrides the
        default retry count — ``login()`` uses a single attempt here because
        its own retry loop already re-runs the whole login cycle, and
        nesting the two multiplied every failure into ~15 HTTP requests.
        """
        url = f"{self._base_url}{path}"
        max_attempts = self._max_retries if attempts is None else max(1, attempts)
        last_error: Exception | None = None
        for attempt in range(max_attempts):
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
                # Only pause between attempts; sleeping after the final
                # failure just delays the error we are about to raise.
                if attempt < max_attempts - 1:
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
                # Single HTTP attempt per cycle: this loop already retries
                # the whole login (network errors, blocked sessions, empty
                # bodies), so nesting _request's own retries multiplied
                # every failure into ~15 requests.
                resp = await self._request("/login.cgi", data=body, attempts=1)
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

            if is_blocked_response(resp):
                # The switch allows only ONE management session; the web UI
                # (or a stale session) holds it. Wait and retry.
                _LOGGER.debug("Login blocked (session active), retrying...")
                await asyncio.sleep(self._retry_delay)
                continue

            if "incorrect password" in resp.lower():
                raise ZyxelGS1200InvalidAuth(
                    f"Login to {self._host} failed: incorrect password."
                )

            if not resp.strip():
                # Empty body from the flaky web server; retry.
                await asyncio.sleep(self._retry_delay)
                continue

            # 3. Legacy firmware: no token cookie, no failure markers -> OK.
            self._token = "legacy"
            if not self._legacy_login_warned:
                self._legacy_login_warned = True
                _LOGGER.warning(
                    "Login to %s returned no token cookie: assuming legacy "
                    "firmware that only signals failure via response body. "
                    "If no statistics arrive, the firmware may have changed "
                    "its login response wording.",
                    self._host,
                )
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
                # not expose portState (or exposes it in an unexpected
                # shape), assume every port is enabled. coerce_int keeps a
                # malformed value from crashing the toggle mid-write.
                state = coerce_int(current.get("portState"), (1 << num_ports) - 1)
                if enabled is not None:
                    state = self._set_bit(state, port_idx, enabled)

                # PoE mask. Only present on PoE-capable models; pass the
                # current value through when only the state changes. Never
                # guess the mask: if a PoE change was requested but the
                # current mask is missing or uninterpretable, fail loudly
                # instead of posting a mask built from 0, which would
                # silently disable PoE on every other port.
                poe_mask: int | None = None
                if "portPoE" in current:
                    poe_mask = coerce_int_or_none(current["portPoE"])
                if poe is not None:
                    if poe_mask is None:
                        raise ZyxelGS1200Error(
                            f"Cannot change PoE on port {port_idx + 1}: the "
                            "switch reported no readable portPoE mask"
                        )
                    poe_mask = self._set_bit(poe_mask, port_idx, poe)

                # Preserve the fields we are NOT changing — but only when the
                # switch actually reported them. Guessing (e.g. posting 0 for
                # every port's speed when portSpeed is absent) could silently
                # reset speed/duplex/flow-control settings the user configured
                # in the web UI, so unknown fields are omitted instead.
                payload: dict[str, Any] = {"g_port_state": state}
                flctl = current.get("portFlctl")
                if flctl is not None:
                    payload["g_port_flwcl"] = coerce_int(flctl, 0)
                speeds = current.get("portSpeed")
                if isinstance(speeds, list):
                    for i in range(min(num_ports, len(speeds))):
                        payload[f"g_port_speed{i}"] = coerce_int(speeds[i], 0)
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

    async def async_set_eee(self, enabled: bool) -> None:
        """Enable or disable IEEE 802.3az Energy Efficient Ethernet.

        The device-wide setting from the switch's Management page; the state
        is reported back in ``system_data.js`` (``sys_eee_state``).
        """
        await self._set_management_setting("eee", int(enabled))

    async def async_set_led_eco(self, enabled: bool) -> None:
        """Enable or disable the LED ECO mode.

        The device-wide setting from the switch's Management page; the state
        is reported back in ``system_data.js`` (``sys_led_state``).
        """
        await self._set_management_setting("led_eco", int(enabled))

    async def _set_management_setting(self, name: str, value: int) -> None:
        """Apply one of the Management-page device settings, verifying it.

        The write endpoint takes a single form field (``<setting>_state_f``
        = 0/1), the same form the web UI's Management page submits. The web
        server is flaky enough that an endpoint can apply the change and then
        drop the connection without sending any response (``eee.cgi`` does
        this on every request), so the POST response is not trusted: success
        is decided by re-reading ``system_data.js`` and checking that the
        reported value matches. The write is retried until the switch
        confirms it, or until the attempts run out.
        """
        path, field, state_key = _MANAGEMENT_SETTINGS[name]
        async with self._session_lock:
            await self.login()
            try:
                for attempt in range(self._max_retries):
                    try:
                        await self._request(
                            path, data=_form_body({field: value}), attempts=1
                        )
                    except ZyxelGS1200Error as err:
                        # The server may drop the connection after applying
                        # the change; the verification read decides success.
                        _LOGGER.debug(
                            "Write to %s failed (attempt %d): %s",
                            path,
                            attempt + 1,
                            err,
                        )
                    if await self._setting_applied(state_key, value):
                        _LOGGER.debug(
                            "Setting %s=%d applied on %s", name, value, self._host
                        )
                        return
                    await asyncio.sleep(self._retry_delay)
                raise ZyxelGS1200Error(
                    f"Setting '{name}' did not take effect on {self._host}: the "
                    f"switch kept reporting the old value after "
                    f"{self._max_retries} attempts"
                )
            finally:
                await self.logout()

    async def _setting_applied(self, state_key: str, value: int) -> bool:
        """Return True when ``system_data.js`` reports the expected value."""
        current = await self._fetch_data_file("system_data.js")
        if current is None:
            return False
        # The setting variables arrive as quoted strings ('0'/'1'); coerce_int
        # tolerates either shape. A missing key coerces to -1, which can never
        # equal the 0/1 being written, so it counts as "not applied".
        return coerce_int(current.get(state_key, -1), -1) == value

    @staticmethod
    def _session_lost(text: str) -> bool:
        """Return True if the response is a login page rather than data.

        When the session expires or is taken over (e.g. by the web UI), the
        switch answers requests for the ``*_data.js`` files with the login
        page instead of the requested data.
        """
        if is_blocked_response(text):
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
        return parse_js_vars(text)

    async def fetch_data_files(self) -> dict:
        """Fetch and parse all ``*_data.js`` state files."""
        if not self._token:
            await self.login()

        result: dict = {}
        for name in DATA_FILES:
            parsed = await self._fetch_data_file(name)
            # Skip None (fetch failed) and empty dicts (login page / garbage
            # that parsed to no variables) so a fully failed cycle yields {}.
            if parsed:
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