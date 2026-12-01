"""Exceptions for the aionepviewer library."""

from __future__ import annotations


class NepError(Exception):
    """Base exception for aionepviewer."""


class NepAuthError(NepError):
    """Raised when the credentials are rejected.

    Also raised when a request that must not sign in again, such as
    logging out, is rejected.
    """


class NepSessionError(NepError):
    """Raised when the server rejects a token it has just issued.

    Signing in worked, so the credentials are fine. Most likely another
    client signed in to the same account in the meantime, so a later
    request can succeed again.
    """


class NepConnectionError(NepError):
    """Raised when a network connection error occurs."""


class NepApiError(NepError):
    """Raised when the API returns a non-success response code."""

    def __init__(self, code: int, message: str) -> None:
        super().__init__(f"API error {code}: {message}")
        self.code = code
        self.message = message


class NepTimeoutError(NepConnectionError):
    """Raised when a request times out."""
