"""Unified TLS CA bundle resolution for frozen and source engine runs.

Frozen PyInstaller builds on macOS and cross-distro Linux (AppImage / .deb / .rpm)
compile OpenSSL against the build runner's CA paths, which often do not exist on
end-user machines (causing ``SSL: CERTIFICATE_VERIFY_FAILED`` on every ``urllib``
request). This module provides a single source of truth that:

1. Respects explicit user overrides (``SSL_CERT_FILE``) when valid on disk.
2. Uses ``certifi``'s bundled Mozilla root store (falling back to standard OS CA
   paths if ``certifi`` is unavailable).
3. Merges the bundle on top of ``ssl.create_default_context()`` so OS/enterprise
   roots (e.g. Windows Certificate Store) remain trusted alongside public roots.
"""
from __future__ import annotations

import os
import ssl
import threading
from pathlib import Path

_SYSTEM_CA_FALLBACKS = (
    "/etc/ssl/certs/ca-certificates.crt",
    "/etc/pki/tls/certs/ca-bundle.crt",
    "/etc/ssl/cert.pem",
)

_ctx_lock = threading.Lock()
_ctx_cache: tuple[tuple[str | None, str | None, str | None], ssl.SSLContext] | None = None


def _existing_file(path: str | os.PathLike[str] | None) -> str | None:
    if not path:
        return None
    candidate = str(path).strip()
    if not candidate:
        return None
    try:
        return candidate if Path(candidate).is_file() else None
    except OSError:
        return None


def ca_bundle_path() -> str | None:
    """Return the active PEM CA bundle path, preferring valid user overrides then certifi."""
    env_bundle = _existing_file(os.environ.get("SSL_CERT_FILE"))
    if env_bundle:
        return env_bundle
    try:
        import certifi
    except ImportError:
        certifi = None
    if certifi is not None:
        certifi_bundle = _existing_file(certifi.where())
        if certifi_bundle:
            return certifi_bundle
    for system_path in _SYSTEM_CA_FALLBACKS:
        found = _existing_file(system_path)
        if found:
            return found
    return None


def ensure_ssl_env() -> str | None:
    """Populate SSL_CERT_FILE / REQUESTS_CA_BUNDLE when unset or pointing to a missing file."""
    bundle = ca_bundle_path()
    if not bundle:
        return None
    for env_key in ("SSL_CERT_FILE", "REQUESTS_CA_BUNDLE"):
        if not _existing_file(os.environ.get(env_key)):
            os.environ[env_key] = bundle
    return bundle


def default_ssl_context() -> ssl.SSLContext:
    """Return a cached verified SSLContext backed by OS roots plus the bundled CA store."""
    global _ctx_cache
    bundle = ca_bundle_path()
    cache_key = (os.environ.get("SSL_CERT_FILE"), os.environ.get("SSL_CERT_DIR"), bundle)
    with _ctx_lock:
        if _ctx_cache is not None and _ctx_cache[0] == cache_key:
            return _ctx_cache[1]
        ctx = ssl.create_default_context()
        loaded: set[str] = set()
        # Preserve OS/enterprise roots on Linux/macOS even when ensure_ssl_env()
        # populates SSL_CERT_FILE with certifi for third-party HTTP libraries.
        for system_path in _SYSTEM_CA_FALLBACKS:
            existing = _existing_file(system_path)
            if existing and existing not in loaded:
                try:
                    ctx.load_verify_locations(cafile=existing)
                    loaded.add(existing)
                except (OSError, ssl.SSLError):
                    pass
        if bundle and bundle not in loaded:
            ctx.load_verify_locations(cafile=bundle)
        _ctx_cache = (cache_key, ctx)
        return ctx


def reset_ssl_context_cache() -> None:
    """Clear the cached SSLContext (intended for tests)."""
    global _ctx_cache
    with _ctx_lock:
        _ctx_cache = None
