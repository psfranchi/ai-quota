"""Minimal, locked-down HTTPS client.

Security properties (keep these when editing):
  * Only hosts in ALLOWED_HOSTS can be contacted, and only over https.
  * Redirects are refused: urllib would otherwise forward the Authorization
    header to wherever the redirect points.
  * TLS certificates are always verified (default SSL context).
  * Error messages never include request headers (which carry tokens).
"""

from __future__ import annotations

import http.client
import json
import ssl
import urllib.error
import urllib.parse
import urllib.request

ALLOWED_HOSTS = frozenset({
    "api.anthropic.com",  # Claude usage
    "chatgpt.com",        # Codex usage
})

TIMEOUT_SECONDS = 15


class HttpError(Exception):
    def __init__(self, message: str, status: int | None = None):
        super().__init__(message)
        self.status = status


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: D401
        raise HttpError(f"refusing redirect ({code}) away from {req.host}", code)


_opener = urllib.request.build_opener(
    _NoRedirect(),
    urllib.request.HTTPSHandler(context=ssl.create_default_context()),
)


def check_url(url: str) -> None:
    parts = urllib.parse.urlsplit(url)
    if parts.scheme != "https":
        raise HttpError(f"refusing non-https URL scheme {parts.scheme!r}")
    if parts.hostname not in ALLOWED_HOSTS:
        raise HttpError(f"host {parts.hostname!r} is not in the allowlist")


def get_json(url: str, headers: dict[str, str]) -> dict:
    check_url(url)
    req = urllib.request.Request(url, headers=headers, method="GET")
    try:
        with _opener.open(req, timeout=TIMEOUT_SECONDS) as resp:
            body = resp.read(2_000_000)
    except HttpError:
        raise
    except urllib.error.HTTPError as e:
        raise HttpError(f"HTTP {e.code} from {req.host}", e.code) from None
    except urllib.error.URLError as e:
        raise HttpError(f"network error contacting {req.host}: {e.reason}") from None
    except TimeoutError:
        raise HttpError(f"timeout contacting {req.host}") from None
    except (ValueError, http.client.HTTPException, OSError):
        # e.g. a header value urllib rejects, IncompleteRead, ConnectionResetError.
        # Never include the exception text: it could quote a header.
        raise HttpError(f"request to {req.host} failed") from None
    try:
        data = json.loads(body)
    except ValueError:
        raise HttpError(f"invalid JSON from {req.host}") from None
    if not isinstance(data, dict):
        raise HttpError(f"unexpected JSON shape from {req.host}")
    return data
