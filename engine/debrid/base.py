"""Core debrid unlocker contracts, auth-URL validation, and secret-safe URL masking."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol
from urllib.parse import urlsplit


class DebridError(RuntimeError):
    """Typed debrid error carrying a machine-readable category."""

    def __init__(self, message: str, *, code: str = "debrid_error", retryable: bool = False) -> None:
        super().__init__(message)
        self.code = code
        self.retryable = retryable


@dataclass(frozen=True)
class DebridResult:
    direct_url: str
    filename: str | None = None
    size: int | None = None
    host: str | None = None


class DebridUnlocker(Protocol):
    provider_id: str

    def unlock(self, url: str, token: str) -> DebridResult: ...


def mask_direct_url(url: str) -> str:
    """Return only `scheme://host` so ephemeral debrid tokens never enter logs."""
    try:
        parts = urlsplit(url)
        if parts.scheme and parts.hostname:
            return f"{parts.scheme}://{parts.hostname}/***"
    except ValueError:
        pass
    return "***"


def validate_auth_url(url: str, allowed_hosts: set[str]) -> str:
    """Ensure device-code OAuth verification pages use HTTPS on the service's own host."""
    parts = urlsplit((url or "").strip())
    host = (parts.hostname or "").lower().rstrip(".")
    allowed = {h.lower().rstrip(".") for h in allowed_hosts}
    if parts.scheme.lower() != "https" or host not in allowed:
        raise DebridError(f"refused untrusted debrid auth URL host: {host!r}", code="untrusted_auth_url")
    return url.strip()
