"""Adversarial orchestration test suite package (virtual clocks, probes, chaos harness)."""
from __future__ import annotations

import sys
import unittest
from typing import Any, Callable


def current_flaw(reason: str) -> Callable[[Any], Any]:
    """Mark a test that proves a reproducible current production flaw.

    Uses strict ``pytest.mark.xfail`` under pytest (preserving the exact reason
    in ``-v -rx`` output) and ``unittest.expectedFailure`` under stdlib unittest
    so both runners stay green while immediately turning red (XPASS / unexpected
    success) the moment the underlying flaw is fixed.
    """
    full_reason = f"CURRENT FLAW: {reason}"

    def decorator(fn: Any) -> Any:
        fn._current_flaw_reason = full_reason
        if "pytest" in sys.modules:
            import pytest
            return pytest.mark.xfail(strict=True, reason=full_reason)(fn)
        return unittest.expectedFailure(fn)

    return decorator
