"""Isolation for one case process: no keyring, no internet, chosen browser only."""
from __future__ import annotations

import os
import socket
from pathlib import Path

LOOPBACK = {"127.0.0.1", "localhost", "::1", None, ""}
blocked_connects: list[str] = []


def prepare_environment(tmp: Path) -> None:
    """Call before importing anything from `engine`."""
    # A null keyring makes SecretManager fall back to memory: the user's real
    # credentials are neither read nor written.
    os.environ["PYTHON_KEYRING_BACKEND"] = "keyring.backends.null.Keyring"
    for name in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"):
        os.environ.pop(name, None)
    os.environ["TRANSFER_PLUGIN_DIRS"] = ""
    os.environ["MOSSDL_DEV_DATA_DIR"] = str(tmp / "unused-dev")
    os.environ["XDG_CACHE_HOME"] = str(tmp / "cache")


def block_internet() -> None:
    """Refuse non-loopback name lookups and connects from this Python process."""
    real_getaddrinfo = socket.getaddrinfo
    real_connect = socket.socket.connect
    real_connect_ex = socket.socket.connect_ex

    def check(host):
        if isinstance(host, bytes):
            host = host.decode()
        if host not in LOOPBACK and not str(host).startswith("127."):
            blocked_connects.append(str(host))
            raise OSError(f"matrix guard: non-loopback access to {host} refused")

    def getaddrinfo(host, *args, **kwargs):
        check(host)
        return real_getaddrinfo(host, *args, **kwargs)

    def connect(self, address):
        if isinstance(address, tuple):
            check(address[0])
        return real_connect(self, address)

    def connect_ex(self, address):
        if isinstance(address, tuple):
            check(address[0])
        return real_connect_ex(self, address)

    socket.getaddrinfo = getaddrinfo
    socket.socket.connect = connect
    socket.socket.connect_ex = connect_ex


def select_browser(browser: str) -> None:
    """Make the engine see only the requested browser; fence the launched one in."""
    from engine import browser_solver, camoufox_manager, clearcote_manager

    if browser != "clearcote":
        clearcote_manager.get_clearcote_executable = lambda: None
        browser_solver.get_clearcote_executable = lambda: None
    if browser != "camoufox":
        camoufox_manager.get_camoufox_executable = lambda: None
        browser_solver.get_camoufox_executable = lambda: None
    clearcote_manager.get_system_chrome_candidates = lambda: []

    for module in ("patchright.async_api", "playwright.async_api"):
        try:
            api = __import__(module, fromlist=["BrowserType"])
        except ImportError:
            continue
        _fence(api.BrowserType)


def _fence(browser_type) -> None:
    real_launch = browser_type.launch

    async def launch(self, *args, **kwargs):
        if self.name == "firefox":
            prefs = dict(kwargs.get("firefox_user_prefs") or {})
            prefs.update({"network.dns.disabled": True, "network.captive-portal-service.enabled": False,
                          "app.update.disabledForTesting": True,
                          # Firefox skips proxies for loopback; the site is loopback.
                          "network.proxy.allow_hijacking_localhost": True})
            kwargs["firefox_user_prefs"] = prefs
        else:
            kwargs["args"] = [*(kwargs.get("args") or []), "--disable-background-networking",
                              "--disable-component-update",
                              "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1, EXCLUDE localhost"]
        return await real_launch(self, *args, **kwargs)

    browser_type.launch = launch


def watch_picker(crash: bool) -> list[int]:
    """Count calls to the Rust picker; for model=crashing, make each one fail."""
    from engine.rust_session import CoreSession

    calls = [0]
    real = CoreSession.request

    def request(self, method, params, timeout):
        if method == "explore_pick":
            calls[0] += 1
            if crash:
                raise RuntimeError("matrix: injected picker crash")
        return real(self, method, params, timeout)

    CoreSession.request = request
    return calls


def make_service(tmp: Path, case: dict):
    from engine.secrets import InMemorySecretBackend, SecretManager
    from engine.service import EngineService

    service = EngineService(tmp / "data")
    service.secrets = SecretManager(InMemorySecretBackend())
    service.flaresolverr.endpoint = "http://127.0.0.1:1"
    auto = case["autosolve"] == "on"
    service.dispatch("ui_settings_update", {"settings": {
        # Only sent when on: the setting does not exist before the request search.
        **({"general": {"exploreRequest": True}} if case["model"] != "today" else {}),
        "network": {"adblockFullLists": False},
        "captcha": {"captchaMaster": auto, "captchaAutoSolve": auto, "captchaAutoSolveExplore": True},
    }})
    return service
