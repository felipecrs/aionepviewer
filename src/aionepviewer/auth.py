"""Authentication layer for the NEP API."""

from __future__ import annotations

import asyncio
import hashlib
import json
import time
from typing import Any

import aiohttp

from .const import (
    API_BASE_PATH,
    CREDENTIALS_REJECTED_CODES,
    DEFAULT_HEADERS,
    DEFAULT_HOST,
    REQUEST_TIMEOUT,
    TOKEN_EXPIRY_MARGIN,
    TOKEN_REJECTED_CODES,
)
from .exceptions import (
    NepApiError,
    NepAuthError,
    NepConnectionError,
    NepTimeoutError,
)
from .models.auth import AuthData, TokenInfo


async def read_response(
    resp: aiohttp.ClientResponse,
    auth_codes: frozenset[int] = TOKEN_REJECTED_CODES,
) -> dict[str, Any]:
    """Read an API response and return the ``data`` field of its envelope.

    Raises
    ------
    NepAuthError
        If the API rejected the token or the credentials, by HTTP status or
        by one of ``auth_codes`` in the envelope.
    NepApiError
        If the API reported any other failure or the body is not valid JSON.
    NepConnectionError
        If the server failed (HTTP 5xx) or the connection failed while
        reading the body.
    NepTimeoutError
        If reading the body timed out.
    """
    if resp.status in (401, 403):
        resp.release()
        raise NepAuthError(f"Authentication failed (HTTP {resp.status})")

    if resp.status >= 500:
        resp.release()
        raise NepConnectionError(f"Server error (HTTP {resp.status})")

    try:
        body = await resp.read()
    except TimeoutError as err:
        raise NepTimeoutError(f"Request timed out: {err}") from err
    except aiohttp.ClientError as err:
        raise NepConnectionError(f"Connection error: {err}") from err

    try:
        result = json.loads(body)
    except ValueError as err:
        text = body.decode(errors="replace")
        raise NepApiError(resp.status, f"Invalid JSON response: {text}") from err
    if not isinstance(result, dict):
        raise NepApiError(resp.status, f"Unexpected response: {result!r}")

    code = result.get("code", 0)
    msg = result.get("msg", "")

    if code in auth_codes:
        raise NepAuthError(f"Authentication failed: {msg}")

    if code != 200:
        raise NepApiError(code, msg)

    data: dict[str, Any] | None = result.get("data")
    return data if data is not None else {}


class NepAuth:
    """Handles authentication and signed requests to the NEP API.

    This class manages the JWT token lifecycle and provides the low-level
    ``request`` method used by :class:`~aionepviewer.nepviewer.NepViewer`.

    The ``request`` method returns a raw :class:`aiohttp.ClientResponse` so
    that response parsing stays in the client layer, following Home Assistant
    API library best practices.

    Parameters
    ----------
    session:
        An ``aiohttp.ClientSession`` instance.  The caller owns the session
        and is responsible for closing it.
    email:
        NEP account email address.
    password:
        NEP account password.
    host:
        Base URL for the API (default: ``https://api.nepviewer.net``).
    """

    def __init__(
        self,
        session: aiohttp.ClientSession,
        email: str,
        password: str,
        host: str = DEFAULT_HOST,
    ) -> None:
        self._session = session
        self._email = email
        self._password = password
        self._host = host.rstrip("/")
        self._token_info: TokenInfo | None = None
        # Each sign-in invalidates the tokens issued before it, so concurrent
        # requests must share a single sign-in.
        self._sign_in_lock = asyncio.Lock()

    @property
    def token(self) -> str | None:
        """The current JWT token, or ``None`` if not authenticated."""
        if self._token_info is None:
            return None
        return self._token_info.token

    @property
    def is_token_valid(self) -> bool:
        """Return ``True`` if the token exists and has not expired."""
        if self._token_info is None:
            return False
        return time.time() < (self._token_info.expires_at - TOKEN_EXPIRY_MARGIN)

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    async def sign_in(self) -> AuthData:
        """Authenticate with the NEP API and store the token.

        Raises
        ------
        NepAuthError
            If the credentials are rejected.
        """
        body = {"account": self._email, "password": self._password}
        resp = await self._raw_request("POST", "/sign-in", json_body=body, auth=False)
        auth_data = AuthData(
            await read_response(resp, TOKEN_REJECTED_CODES | CREDENTIALS_REJECTED_CODES)
        )
        self._token_info = auth_data.token_info
        return auth_data

    async def ensure_token(self) -> str:
        """Return a valid token, signing in first if there is none or it expired.

        Concurrent callers wait for a single sign-in instead of each signing
        in, which would invalidate the tokens the others just received.
        """
        async with self._sign_in_lock:
            token_info = self._token_info
            if token_info is None or not self.is_token_valid:
                token_info = (await self.sign_in()).token_info
            return token_info.token

    async def request(
        self,
        method: str,
        path: str,
        *,
        json_body: dict[str, Any] | None = None,
    ) -> aiohttp.ClientResponse:
        """Make an authenticated API request, refreshing the token if needed.

        Returns the raw :class:`aiohttp.ClientResponse`.  The caller is
        responsible for parsing the response body.
        """
        await self.ensure_token()
        return await self._raw_request(method, path, json_body=json_body, auth=True)

    def clear_token(self, token: str | None = None) -> None:
        """Invalidate the stored token.

        If ``token`` is given, the stored token is only cleared when it is
        still that token, so a rejected request cannot discard a newer token
        that a concurrent request already obtained.
        """
        if token is None or self.token == token:
            self._token_info = None

    # ------------------------------------------------------------------
    # Internal
    # ------------------------------------------------------------------

    @staticmethod
    def _compute_sign(body_bytes: bytes) -> str:
        """Compute the ``sign`` header value: MD5 of the raw request body."""
        return hashlib.md5(body_bytes).hexdigest().upper()

    async def _raw_request(
        self,
        method: str,
        path: str,
        *,
        json_body: dict[str, Any] | None = None,
        auth: bool = True,
    ) -> aiohttp.ClientResponse:
        url = f"{self._host}{API_BASE_PATH}{path}"

        body_bytes = (
            json.dumps(json_body, separators=(",", ":")).encode() if json_body else b""
        )

        headers = dict(DEFAULT_HEADERS)
        headers["sign"] = self._compute_sign(body_bytes)
        if auth and self._token_info is not None:
            headers["authorization"] = self._token_info.token
        else:
            headers["authorization"] = ""

        try:
            return await self._session.request(
                method,
                url,
                data=body_bytes if body_bytes else None,
                headers=headers,
                timeout=aiohttp.ClientTimeout(total=REQUEST_TIMEOUT),
            )
        # aiohttp timeout errors are also ClientErrors, so check them first.
        except TimeoutError as err:
            raise NepTimeoutError(f"Request timed out: {err}") from err
        except aiohttp.ClientError as err:
            raise NepConnectionError(f"Connection error: {err}") from err
