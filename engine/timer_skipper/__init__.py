"""Modular client-side timer fast-forwarder with anti-bot gating and fallback.

Public surface:
    - :class:`TimerSkipper` — policy gate + browser execution + telemetry.
    - :class:`HostTimerCache` — TTL cache of per-host enforcement outcomes.
    - :class:`SkipDecision` / :class:`SkipOutcome` — structured results.
    - :func:`extract_static_redirect` — L1 zero-injection shortcut extractor.
    - :func:`is_server_rejection` — detects server-side timer/token rejections.
    - Script builders in :mod:`engine.timer_skipper.scripts`.
"""

from .cache import HostTimerCache
from .policy import (
    SkipDecision,
    SkipOutcome,
    TimerSkipper,
    extract_static_redirect,
    is_server_rejection,
)
from .scripts import (
    build_fastforward_script,
    build_keepalive_script,
    build_mutation_wait_script,
)

__all__ = [
    "HostTimerCache",
    "SkipDecision",
    "SkipOutcome",
    "TimerSkipper",
    "build_fastforward_script",
    "build_keepalive_script",
    "build_mutation_wait_script",
    "extract_static_redirect",
    "is_server_rejection",
]
