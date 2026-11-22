"""ASGI middleware: private-network guard, CSRF header check, security headers."""
from __future__ import annotations

import json

from starlette.types import ASGIApp, Receive, Scope, Send

from app.core.config import get_settings
from app.core.lan import is_allowed_client

MUTATING = {"POST", "PUT", "PATCH", "DELETE"}


async def _json(send: Send, status: int, message: str) -> None:
    body = json.dumps({"detail": message}).encode()
    await send({"type": "http.response.start", "status": status,
                "headers": [(b"content-type", b"application/json"), (b"content-length", str(len(body)).encode())]})
    await send({"type": "http.response.body", "body": body})


class LANGuardMiddleware:
    """Reject clients that are not on loopback / private LAN ranges (HTTP and WebSocket)."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] in ("http", "websocket") and get_settings().lan_guard:
            client = scope.get("client")
            host = client[0] if client else None
            if not is_allowed_client(host):
                if scope["type"] == "http":
                    await _json(send, 403, "Access is limited to the local network")
                else:
                    await send({"type": "websocket.close", "code": 1008})
                return
        await self.app(scope, receive, send)


class CSRFMiddleware:
    """State-changing API calls must carry ``X-BeatSync: 1`` (browsers cannot add it cross-site without CORS)."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http" and scope["method"] in MUTATING and scope["path"].startswith("/api/"):
            headers = dict(scope.get("headers") or [])
            if headers.get(b"x-beatsync") != b"1":
                await _json(send, 403, "Missing X-BeatSync header")
                return
        await self.app(scope, receive, send)


class SecurityHeadersMiddleware:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        async def wrapped(message):  # type: ignore[no-untyped-def]
            if message["type"] == "http.response.start":
                h = list(message.get("headers") or [])
                h += [(b"x-content-type-options", b"nosniff"), (b"x-frame-options", b"DENY"),
                      (b"referrer-policy", b"same-origin")]
                message["headers"] = h
            await send(message)

        await self.app(scope, receive, wrapped)
