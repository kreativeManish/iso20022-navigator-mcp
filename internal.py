"""
internal.py — marks calls that come from the developer's own network, without storing the caller's address.

INTERNAL_IPS is a comma-separated list of addresses or networks (for example "203.0.113.7, 2001:db8:1234::/64").
For each HTTP request, the middleware compares the caller's address with that list in memory and sets one yes/no
flag for the call. calls.py then adds "internal": true to that call's log line. The address itself is never
logged, stored or passed on: only the flag leaves this module.

The caller's address is read from the proxy header X-Forwarded-For (first entry), because the server sits behind
the host's proxy; without that header it is the direct peer. A caller can send that header themselves, so the flag
only separates the developer's own traffic in the usage numbers. It grants nothing and is not a security control.
"""
import contextvars
import ipaddress
import os

# True while a call from an internal address is being handled. Worker threads started for a call inherit it.
internal_call: contextvars.ContextVar[bool] = contextvars.ContextVar("internal_call", default=False)

_parsed: tuple[str, tuple] = ("", ())          # (raw setting, networks): parsed again only when the setting changes


def _networks() -> tuple:
    global _parsed
    raw = os.environ.get("INTERNAL_IPS", "")
    if raw != _parsed[0]:
        nets = []
        for part in raw.split(","):
            part = part.strip()
            if part:
                try:
                    nets.append(ipaddress.ip_network(part, strict=False))
                except ValueError:
                    pass                       # a bad entry never stops the server; it just matches nothing
        _parsed = (raw, tuple(nets))
    return _parsed[1]


def is_internal(address: str | None) -> bool:
    nets = _networks()
    if not nets or not address:
        return False
    try:
        ip = ipaddress.ip_address(address.strip())
    except ValueError:
        return False
    if getattr(ip, "ipv4_mapped", None):
        ip = ip.ipv4_mapped
    return any(ip.version == n.version and ip in n for n in nets)


class InternalCallerMiddleware:
    """Pure ASGI middleware: sets internal_call for the request, then forgets the address."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or not _networks():
            await self.app(scope, receive, send)
            return
        forwarded = dict(scope.get("headers") or []).get(b"x-forwarded-for", b"").decode("latin-1")
        address = forwarded.split(",")[0].strip() if forwarded else (scope.get("client") or (None,))[0]
        token = internal_call.set(is_internal(address))
        try:
            await self.app(scope, receive, send)
        finally:
            internal_call.reset(token)
