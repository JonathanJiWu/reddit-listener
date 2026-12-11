"""Optional password protection, CSRF tokens and same-origin checks for the web app."""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
from urllib.parse import urlsplit

from starlette.types import ASGIApp, Receive, Scope, Send

# Paths that never ask for the UI password: they carry their own token (the capture API and
# the podcast feed), or are harmless (static files, the app manifest, the health check).
EXEMPT_PREFIXES = ("/api/", "/feed/", "/static/")
EXEMPT_PATHS = ("/healthz", "/manifest.webmanifest", "/favicon.ico")
USERNAME = "listener"


class PasswordMiddleware:
    """HTTP Basic auth for the UI when LISTENER_UI_PASSWORD is set (any username works)."""

    def __init__(self, app: ASGIApp, password: str | None):
        self.app = app
        self.password = password or None

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or not self.password or _exempt(scope.get("path", "")):
            await self.app(scope, receive, send)
            return
        if self._authorized(scope):
            await self.app(scope, receive, send)
            return
        body = b"Forum Listener needs a password. Use the one in LISTENER_UI_PASSWORD."
        await send({"type": "http.response.start", "status": 401, "headers": [
            (b"www-authenticate", b'Basic realm="Forum Listener", charset="UTF-8"'),
            (b"content-type", b"text/plain; charset=utf-8"),
            (b"content-length", str(len(body)).encode()),
        ]})
        await send({"type": "http.response.body", "body": body})

    def _authorized(self, scope: Scope) -> bool:
        for name, value in scope.get("headers", []):
            if name == b"authorization":
                scheme, _, encoded = value.decode("latin-1").partition(" ")
                if scheme.lower() != "basic":
                    return False
                try:
                    decoded = base64.b64decode(encoded.strip(), validate=True).decode("utf-8")
                except (binascii.Error, UnicodeDecodeError):
                    return False
                _, _, password = decoded.partition(":")
                return hmac.compare_digest(password.encode(), self.password.encode())  # type: ignore[union-attr]
        return False


def _exempt(path: str) -> bool:
    return path.startswith(EXEMPT_PREFIXES) or path in EXEMPT_PATHS


def csrf_token(secret: str) -> str:
    """A per-installation token that every form and fetch call sends back."""
    # The label is fixed. It keeps the product's old name so that open pages keep working across the rename.
    return hmac.new(secret.encode(), b"reddit-listener-csrf-v1", hashlib.sha256).hexdigest()[:40]


def same_origin(origin: str | None, allowed_hosts: set[str]) -> bool:
    """True when a request's Origin header (if any) names this server."""
    if origin is None:
        return True  # same-origin GET-style form posts from older browsers send no Origin
    if origin == "null":
        return False
    host = urlsplit(origin).netloc.lower()
    return host in allowed_hosts


def tokens_match(given: str | None, expected: str) -> bool:
    return bool(given) and hmac.compare_digest(given.strip().encode(), expected.encode())
