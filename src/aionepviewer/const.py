"""Constants for the aionepviewer library."""

from __future__ import annotations

DEFAULT_HOST = "https://api.nepviewer.net"
API_BASE_PATH = "/v2"

DEFAULT_HEADERS = {
    "client": "web",
    "app": "0",
    "oem": "NEP",
    "lan": "6",
    "content-type": "application/json",
    "accept": "application/json, text/plain, */*",
}

REQUEST_TIMEOUT = 30
TOKEN_EXPIRY_MARGIN = 300  # Refresh token 5 min before expiry

# Envelope codes that reject the token, like HTTP 401/403. 223 ("Please log
# out and log in again") means another sign-in invalidated it.
TOKEN_REJECTED_CODES = frozenset({401, 403, 223})
# Sign-in codes that reject the credentials: 202 (user does not exist), 203,
# 204 and 258 (wrong password). The backend counts failed sign-ins and locks
# the account, so these must never be retried. Source:
# https://github.com/kaibae19/ha-nepviewer, verified against a live account.
CREDENTIALS_REJECTED_CODES = frozenset({202, 203, 204, 258})
