import math
from dataclasses import dataclass
from typing import Any


class EngineError(Exception):
    """Base engine error."""


class LeaseOwnershipError(EngineError):
    """Raised when Python attempts to mutate a task row leased by Rust."""


def is_rust_lease(lease_id: str | None) -> bool:
    """True when a task or transfer lease belongs to the Rust control plane / orchestrator."""
    return bool(lease_id) and str(lease_id).startswith("rust:")


class NeedsUser(EngineError):
    """The provider needs a user action such as a password or CAPTCHA."""

    def __init__(self, message: str, action: str = "user_action", challenge: dict | None = None) -> None:
        super().__init__(message)
        self.action = action
        self.challenge = challenge or {"action": action, "message": message}


class NeedsCaptcha(NeedsUser):
    """A provider or host requires a CAPTCHA challenge to be solved."""

    def __init__(self, message: str, captcha_type: str, params: dict | None = None,
                 timeout: float = 90.0, challenge_id: str | None = None) -> None:
        challenge = {
            "action": "captcha",
            "captcha_type": captcha_type,
            "params": params or {},
            "timeout_seconds": timeout,
            "challenge_id": challenge_id,
            "message": message,
        }
        super().__init__(message, action="captcha", challenge=challenge)
        self.captcha_type = captcha_type
        self.params = params or {}
        self.timeout = timeout
        self.challenge_id = challenge_id


class ProviderUnavailable(EngineError):
    """A provider cannot resolve the supplied URL."""


class ProviderMappedError(ProviderUnavailable):
    """A provider error classified by a manifest/recipe mapping."""

    def __init__(self, message: str, category: str, status_code: int | None = None,
                 retry_after: float | None = None) -> None:
        super().__init__(message)
        self.category = category
        self.status_code = status_code
        self.retry_after = retry_after


class ProviderQuarantined(ProviderUnavailable):
    """The dedicated provider for a URL is paused after plugin faults.

    ``retry_in`` is the remaining probation. It is deliberately not called
    ``retry_after``: that name means host back-pressure and would trip the
    host's concurrency breaker for a fault that is ours.
    """

    category = "transient_network"

    def __init__(self, provider_id: str, display_name: str, retry_in: float) -> None:
        minutes = max(1, math.ceil(retry_in / 60.0))
        super().__init__(f"{display_name} is temporarily paused after plugin faults; "
                         f"try again in about {minutes} min")
        self.provider_id = provider_id
        self.retry_in = retry_in


class DownloadPaused(EngineError):
    """A transfer was intentionally paused."""


class DownloadCanceled(EngineError):
    """A transfer was intentionally canceled."""


class QuotaExceeded(EngineError):
    """A provider or route has exceeded its bandwidth/quota limit."""

    def __init__(self, message: str = "quota exceeded", provider_id: str | None = None,
                 retry_after: float | None = None, status_code: int | None = 429) -> None:
        super().__init__(message)
        self.provider_id = provider_id
        self.retry_after = retry_after
        self.status_code = status_code


def is_account_quota(error: BaseException | str) -> bool:
    evidence = getattr(getattr(error, "transport_signal", None), "evidence", "")
    text = f"{error} {evidence}".lower()
    return any(marker in text for marker in ("account quota", "account limit"))


def is_provider_quota(error: BaseException | str, status_code: int | None = None) -> bool:
    """Separate exhausted allowances from temporary host throttling."""
    category = str(getattr(error, "category", "")).lower().replace("-", "_")
    if isinstance(error, QuotaExceeded) or category in {"quota", "quota_exceeded"}:
        return True
    status = status_code or getattr(error, "status_code", None)
    text = str(error).lower()
    if status == 509 or text in {"quota", "quota_exceeded"}:
        return True
    if status in {429, 503} or category in {"rate_limit", "rate_limited"}:
        return False
    return is_account_quota(error) or any(marker in text for marker in (
        "quota exceeded", "quota reached", "quota exhausted", "quota_exceeded",
        "traffic exhausted", "daily limit",
        "bandwidth limit exceeded", "free limit reached for your ip", "ip limit reached",
        "too many users have viewed or downloaded",
    ))


@dataclass(frozen=True, slots=True)
class ProviderFailurePolicy:
    """Stable engine policy for provider/account outcomes."""

    category: str
    retryable: bool = False
    retry_after: float | None = None
    user_action: str | None = None
    quarantine: bool = False


def classify_provider_failure(error: BaseException | str, *, status_code: int | None = None,
                              retry_after: float | None = None) -> ProviderFailurePolicy:
    """Map provider failures to durable, actionable engine semantics.

    Provider messages are untrusted input. Classification is deliberately
    conservative: only explicit plugin faults are quarantine candidates;
    normal quota, authentication, and user-action outcomes remain recoverable
    provider states.
    """
    category = str(getattr(error, "category", "") or "").lower().replace("-", "_")
    text = str(error).lower()
    quota = is_provider_quota(error, status_code)
    if quota or status_code == 429 or category in {"rate_limit", "rate_limited"} or text == "rate_limited":
        return ProviderFailurePolicy("quota" if quota else "rate_limited", retryable=True,
                                    retry_after=retry_after if retry_after is not None else getattr(error, "retry_after", None))
    if category in {"captcha", "challenge"} or "captcha" in text:
        return ProviderFailurePolicy("captcha", user_action="captcha")
    if category in {"login_required", "authentication", "auth_required"} or \
            any(marker in text for marker in ("login required", "authentication required", "not authenticated")):
        return ProviderFailurePolicy("login_required", user_action="login")
    if category in {"expired_source", "refresh_required", "refresh_failed"} or "expired source" in text:
        return ProviderFailurePolicy("refresh_failed" if category == "refresh_failed" else "expired_source",
                                    retryable=category != "refresh_failed", user_action="refresh")
    if category in {"unsupported", "not_supported"} or "unsupported" in text:
        return ProviderFailurePolicy("unsupported")
    if category in {"admission_rejected", "disabled", "quarantined"}:
        return ProviderFailurePolicy("admission_rejected")
    if category in {"provider_unavailable", "unavailable", "network"} or \
            any(marker in text for marker in ("provider unavailable", "temporarily unavailable")):
        return ProviderFailurePolicy("provider_unavailable", retryable=True,
                                    retry_after=retry_after)
    if category in {"plugin_fault", "malformed_result", "sandbox_violation"}:
        return ProviderFailurePolicy("plugin_fault", quarantine=True)
    return ProviderFailurePolicy(category or "provider_failure", retryable=False)
