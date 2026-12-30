"""Request id, client address, security headers, CSRF check, body limit, access log."""

from __future__ import annotations

import ipaddress
import json
import logging
import re
import secrets
import time
from collections.abc import Awaitable, Callable, MutableMapping
from typing import Any

from app.core.config import Network

Scope = MutableMapping[str, Any]
Message = MutableMapping[str, Any]
Receive = Callable[[], Awaitable[Message]]
Send = Callable[[Message], Awaitable[None]]
ASGIApp = Callable[[Scope, Receive, Send], Awaitable[None]]

log = logging.getLogger("app.access")

UNSAFE = frozenset({"POST", "PUT", "PATCH", "DELETE"})
MAX_BODY = 1024 * 1024
_REQ_ID = re.compile(r"^[A-Za-z0-9._-]{8,64}$")
HEADERS = {
    "x-content-type-options": "nosniff",
    "x-frame-options": "DENY",
    "referrer-policy": "same-origin",
    "permissions-policy": "camera=(), geolocation=(), microphone=()",
    "cross-origin-opener-policy": "same-origin",
    # Element Plus positions popovers with inline styles; scripts stay strictly same-origin.
    "content-security-policy": (
        "default-src 'none'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
        "img-src 'self' data:; font-src 'self'; connect-src 'self'; "
        "base-uri 'none'; form-action 'self'; frame-ancestors 'none'"
    ),
}


def client_ip(peer: str | None, forwarded: str | None, trusted: tuple[Network, ...]) -> str | None:
    """Right-most untrusted hop of X-Forwarded-For, and only when the peer itself is trusted."""

    def is_trusted(addr: str) -> bool:
        ip = ipaddress.ip_address(addr)
        return any(ip in net for net in trusted)

    try:
        if peer is None or not forwarded or not is_trusted(peer):
            return peer
        for hop in reversed([h.strip() for h in forwarded.split(",") if h.strip()][-20:]):
            if not is_trusted(hop):
                return hop
    except ValueError:  # malformed chain: trust none of it
        pass
    return peer


class CoreMiddleware:
    def __init__(self, app: ASGIApp, trusted: tuple[Network, ...], secure_url: str | None = None):
        self.app = app
        self.trusted = trusted
        self.secure_url = secure_url  # set once the console has a web address

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        headers = {k.decode("latin-1"): v.decode("latin-1") for k, v in scope["headers"]}
        given = headers.get("x-request-id", "")
        rid = given if _REQ_ID.match(given) else secrets.token_hex(8)
        peer = scope["client"][0] if scope.get("client") else None
        state = scope.setdefault("state", {})
        state["request_id"] = rid
        state["client_ip"] = client_ip(peer, headers.get("x-forwarded-for"), self.trusted)
        # Only the proxy in front says this; the SSH tunnel does not.
        arrived = headers.get("x-forwarded-proto") if self.secure_url else None
        is_api = scope["path"].startswith("/api/")
        started, status = time.perf_counter(), 0

        async def _send(message: Message) -> None:
            nonlocal status
            if message["type"] == "http.response.start":
                status = message["status"]
                extra = {**HEADERS, "x-request-id": rid}
                if is_api:
                    extra["cache-control"] = "no-store"
                if arrived == "https":
                    extra["strict-transport-security"] = "max-age=31536000"
                message["headers"] = [
                    *message.get("headers", []),
                    *((k.encode(), v.encode()) for k, v in extra.items()),
                ]
            await send(message)

        async def refuse(code: int, name: str, text: str) -> None:
            body = json.dumps({"error": {"code": name, "message": text}}).encode()
            head = [(b"content-type", b"application/json"), (b"connection", b"close")]
            await _send({"type": "http.response.start", "status": code, "headers": head})
            await _send({"type": "http.response.body", "body": body})

        try:
            if arrived == "http":  # nothing is answered in the clear, not even an error
                head = [(b"location", f"{self.secure_url}/".encode())]
                await _send({"type": "http.response.start", "status": 308, "headers": head})
                await _send({"type": "http.response.body", "body": b""})
                return
            if scope["method"] in UNSAFE:
                # A cross-site page cannot set this header without a CORS preflight, and this
                # API never answers one.
                if headers.get("x-requested-with") != "fetch":
                    await refuse(403, "csrf", "Missing request header")
                    return
                length = headers.get("content-length", "0")
                chunked = "transfer-encoding" in headers
                if chunked or not length.isdigit() or int(length) > MAX_BODY:
                    await refuse(413, "too_large", "Request body too large")
                    return
            await self.app(scope, receive, _send)
        finally:
            ms = (time.perf_counter() - started) * 1000
            # Path only: query strings and bodies are never logged.
            log.info("%s %s %s %.1fms rid=%s", scope["method"], scope["path"], status, ms, rid)
