"""Every engine request that is not itself a transfer goes out on the active route.

Transfers carry their own route profile. Everything else the engine fetches
(page crawls, favicons, shortlink and host resolvers, preflights) used to open
sockets directly, so a user with a VPN or proxy route selected still showed
their real address to every site they explored. Those requests go through
here instead, and when the route cannot be honoured they fail rather than
quietly going direct.
"""
from __future__ import annotations

import asyncio
import contextlib
import contextvars
import threading
import urllib.parse
import urllib.request
from typing import Any, Awaitable, Callable, Iterator

from .telemetry import telemetry_bus
from .tls import default_ssl_context

# Routes the operating system already carries: the kernel sends the socket the
# right way, and a proxy would be a second, wrong hop.
KERNEL_ROUTED_KINDS = {"direct", "system_vpn", "wireguard"}


class RouteUnavailable(RuntimeError):
    """The selected route cannot carry this request; sending it direct would leak."""


class VpnOff(RouteUnavailable):
    """The user wants traffic held while this VPN is off, and it is off (vpn_guard)."""


def proxy_url_for(route_profile: dict | None) -> str | None:
    """The proxy URL a route profile implies, or None when the kernel routes it."""
    if not route_profile:
        return None
    kind = str(route_profile.get("kind", "direct") or "direct").lower()
    if kind == "wireguard" and route_profile.get("local_proxy"):
        # A tunnel run by the transfer core: a local SOCKS port, DNS inside the tunnel.
        return f"socks5h://{route_profile['local_proxy']}"
    if kind in KERNEL_ROUTED_KINDS:
        return None
    endpoint = str(route_profile.get("endpoint") or "").strip()
    if not endpoint:
        raise RouteUnavailable(f"route kind {kind!r} has no endpoint to proxy through")
    if kind == "http_proxy":
        return endpoint if "://" in endpoint else f"http://{endpoint}"
    if kind in {"socks5", "docker_socks5"}:
        # socks5h keeps DNS on the proxy side; resolving locally would leak
        # the hostname past the route the user picked.
        if "://" not in endpoint:
            return f"socks5h://{endpoint}"
        return endpoint.replace("socks5://", "socks5h://", 1)
    raise RouteUnavailable(f"route kind {kind!r} is not supported for proxied requests")


class _ActiveRoute:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.profile_id = "direct"
        self.proxy: str | None = None
        self.error: str | None = None


_active = _ActiveRoute()
# Sentinel: "use whatever route is active", as opposed to an explicit proxy or None.
ACTIVE: Any = object()


def set_active_route(profile_id: str, proxy: str | None, error: str | None = None) -> None:
    """Record the route non-transfer requests use. An error blocks them instead."""
    with _active.lock:
        _active.profile_id, _active.proxy, _active.error = profile_id, proxy, error
    telemetry_bus.record(
        level="WARN" if error else "INFO", subsystem="engine:route_http",
        message=f"[ROUTE_ACTIVE] {profile_id} " + (f"blocked: {error}" if error else ("proxied" if proxy else "kernel-routed")),
        context={"profile_id": profile_id, "proxied": bool(proxy), "error": error}, tier="engine",
    )


def blocked_route() -> str | None:
    """The active route's id while requests on it are blocked, else None."""
    with _active.lock:
        return _active.profile_id if _active.error else None


# A task's own route, bound for the rest of its asyncio task. asyncio.to_thread
# copies context, so provider resolution run for the task inherits it: a host
# that ties its download link to the resolving IP sees the same IP both times.
_task_route: contextvars.ContextVar[tuple[str | None] | None] = contextvars.ContextVar("task_route", default=None)
# Which route profile that is. Kept apart because a system VPN has no proxy to tell it by.
_task_route_id: contextvars.ContextVar[str | None] = contextvars.ContextVar("task_route_id", default=None)

# Raises VpnOff for a route the user wants held (vpn_guard installs it).
_vpn_gate: Callable[[str | None], None] | None = None


def set_vpn_gate(gate: Callable[[str | None], None]) -> None:
    global _vpn_gate
    _vpn_gate = gate


def clear_vpn_gate(gate: Callable[[str | None], None]) -> None:
    """Remove this gate, unless a newer engine has put in its own."""
    global _vpn_gate
    if _vpn_gate == gate:
        _vpn_gate = None


def bind_task_route(proxy: str | None, profile_id: str | None = None) -> None:
    """Send this task's non-transfer requests (resolvers, preflights) on its route."""
    _task_route.set((proxy,))
    if profile_id is not None:
        _task_route_id.set(profile_id)


@contextlib.contextmanager
def task_route(route_profile: dict) -> Iterator[None]:
    """Use a download's route for a while on a thread that other work shares."""
    route = _task_route.set((proxy_url_for(route_profile),))
    route_id = _task_route_id.set(route_profile["id"])
    try:
        yield
    finally:
        _task_route_id.reset(route_id)
        _task_route.reset(route)


def _current_route_id() -> str:
    return _task_route_id.get() or _active.profile_id


def request_check() -> Callable[[], Awaitable[bool]]:
    """Whether a page opened on the current route may still send requests.

    Browser callbacks run outside the caller's context, so the route is taken now. The
    check reads the network adapters, which is not for the browser's event loop.
    """
    route_id = _current_route_id()

    async def may_send() -> bool:
        if _vpn_gate is None or route_id == "direct":
            return True
        try:
            await asyncio.to_thread(_vpn_gate, route_id)
            return True
        except VpnOff:
            return False

    return may_send


def active_proxy() -> str | None:
    """The bound task route, else the active route; raises when that is unusable."""
    if _vpn_gate is not None:
        _vpn_gate(_current_route_id())
    bound = _task_route.get()
    if bound is not None:
        return bound[0]
    with _active.lock:
        if _active.error:
            raise RouteUnavailable(f"route {_active.profile_id!r} is unavailable: {_active.error}")
        return _active.proxy


def _resolve(proxy: Any) -> str | None:
    return active_proxy() if proxy is ACTIVE else proxy


def _socks_handler(proxy: str) -> urllib.request.BaseHandler:
    try:
        import socks  # PySocks
        from sockshandler import SocksiPyConnectionS, SocksiPyHandler
    except ImportError as exc:  # pragma: no cover - PySocks is a declared requirement
        raise RouteUnavailable("SOCKS routes need PySocks, which is not installed") from exc

    class _RoutedSocksHandler(SocksiPyHandler):
        def https_open(self, req):
            def build(host, port=None, timeout=0, **kwargs):
                kw = {**self.kw, **kwargs, "context": default_ssl_context()}
                return SocksiPyConnectionS(*self.args, host=host, port=port, timeout=timeout, **kw)
            return self.do_open(build, req)

    parts = urllib.parse.urlsplit(proxy)
    kind = socks.SOCKS4 if parts.scheme.startswith("socks4") else socks.SOCKS5
    # rdns: the proxy resolves hostnames, so DNS never leaves on the local link.
    return _RoutedSocksHandler(kind, parts.hostname, parts.port or 1080, rdns=True,
                               username=urllib.parse.unquote(parts.username) if parts.username else None,
                               password=urllib.parse.unquote(parts.password) if parts.password else None)


def same_site(first: str, second: str) -> bool:
    """Whether one URL's host is the other's, or a subdomain of it (ignoring www)."""
    a, b = ((urllib.parse.urlsplit(url).hostname or "").lower().removeprefix("www.") for url in (first, second))
    return bool(a and b) and (a == b or a.endswith("." + b) or b.endswith("." + a))


def _origin(url: urllib.parse.SplitResult) -> str:
    """Scheme, host and any unusual port: what a browser compares, without credentials."""
    host = (url.hostname or "").encode("idna").decode() if not (url.hostname or "").isascii() else url.hostname
    host = f"[{host}]" if ":" in host else host
    port = "" if url.port in (None, {"http": 80, "https": 443}[url.scheme]) else f":{url.port}"
    return f"{url.scheme}://{host}{port}"


def source_referer(source: str, target: str) -> str:
    """The referrer a browser sends by default when a link on `source` opens `target`.

    The full address within one origin, only the origin to any other, and nothing from https to plain http.
    """
    try:
        src, dst = urllib.parse.urlsplit(source or ""), urllib.parse.urlsplit(target or "")
        if not {src.scheme, dst.scheme} <= {"http", "https"} or not src.hostname or not dst.hostname:
            return ""
        if src.scheme == "https" and dst.scheme == "http":
            return ""
        origin = _origin(src)
        if origin != _origin(dst):
            return origin + "/"
    except ValueError:  # a malformed host or port has no origin
        return ""
    page = urllib.parse.urlunsplit(("", "", src.path or "/", src.query, ""))
    return origin + urllib.parse.quote(page, safe="%/:?#[]@!$&'()*+,;=~")


class _CredentialSafeRedirects(urllib.request.HTTPRedirectHandler):
    """urllib copies every header to the next host. Sign-in headers stay on their own site, and the
    referrer is cut down for each new host as a browser does."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        redirected = super().redirect_request(req, fp, code, msg, headers, newurl)
        if redirected is not None and not same_site(req.full_url, newurl):
            for name in ("Authorization", "Cookie"):
                redirected.remove_header(name)
        if redirected is not None and (referer := redirected.get_header("Referer")):
            redirected.remove_header("Referer")
            if allowed := source_referer(referer, newurl):
                redirected.add_header("Referer", allowed)
        return redirected


_opener_cache: dict[str | None, urllib.request.OpenerDirector] = {}
_opener_lock = threading.Lock()


def opener(*handlers: urllib.request.BaseHandler, proxy: Any = ACTIVE) -> urllib.request.OpenerDirector:
    """A urllib opener bound to the route (the active one unless `proxy` is given)."""
    url = _resolve(proxy)
    if not handlers:
        with _opener_lock:
            cached = _opener_cache.get(url)
            if cached is not None:
                return cached
    if not any(isinstance(h, urllib.request.HTTPRedirectHandler) or
               (isinstance(h, type) and issubclass(h, urllib.request.HTTPRedirectHandler)) for h in handlers):
        route_handlers: tuple[Any, ...] = (*handlers, _CredentialSafeRedirects())
    else:
        route_handlers = handlers
    has_https_handler = any(
        isinstance(h, urllib.request.HTTPSHandler)
        or (isinstance(h, type) and issubclass(h, urllib.request.HTTPSHandler))
        for h in route_handlers
    )
    if not url:
        # An empty ProxyHandler also ignores HTTP(S)_PROXY from the environment:
        # the route the user picked is the only route.
        extra = () if has_https_handler else (urllib.request.HTTPSHandler(context=default_ssl_context()),)
        built = urllib.request.build_opener(urllib.request.ProxyHandler({}), *extra, *route_handlers)
    elif url.startswith("socks"):
        built = urllib.request.build_opener(urllib.request.ProxyHandler({}), _socks_handler(url), *route_handlers)
    else:
        extra = () if has_https_handler else (urllib.request.HTTPSHandler(context=default_ssl_context()),)
        built = urllib.request.build_opener(
            urllib.request.ProxyHandler({"http": url, "https": url}), *extra, *route_handlers
        )
    if not handlers:
        with _opener_lock:
            _opener_cache[url] = built
    return built


def urlopen(request: urllib.request.Request | str, timeout: float, *, proxy: Any = ACTIVE):
    """Drop-in for urllib.request.urlopen that stays on the route."""
    return opener(proxy=proxy).open(request, timeout=timeout)


def curl_proxies(proxy: Any = ACTIVE) -> dict[str, str] | None:
    """The same route in the form curl_cffi and requests expect."""
    url = _resolve(proxy)
    return {"http": url, "https": url} if url else None


def playwright_proxy(proxy: Any = ACTIVE) -> dict[str, str] | None:
    """The route as a Playwright browser-context proxy.

    Chromium resolves hostnames on the far side of a SOCKS5 proxy by itself, so
    socks5h becomes plain socks5 here. It cannot authenticate to a SOCKS proxy
    at all; that route is refused rather than silently bypassed.
    """
    url = _resolve(proxy)
    if not url:
        return None
    parts = urllib.parse.urlsplit(url)
    scheme = "socks5" if parts.scheme.startswith("socks5") else parts.scheme
    server = f"{scheme}://{parts.hostname}:{parts.port}" if parts.port else f"{scheme}://{parts.hostname}"
    if parts.username and scheme.startswith("socks"):
        raise RouteUnavailable("the browser cannot sign in to a SOCKS proxy; use an HTTP proxy or a tunnel for browser steps")
    result = {"server": server}
    if parts.username:
        result["username"] = urllib.parse.unquote(parts.username)
        result["password"] = urllib.parse.unquote(parts.password or "")
    return result
