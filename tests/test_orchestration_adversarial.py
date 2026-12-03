"""Adversarial orchestration test suite entry point for MossDL.

Runs BOTH:
- Direct probes against MossDL's real orchestration modules (concurrency_auditor,
  reliability, timer_scheduler, provider_wait, limits, plugins, storage_concurrency,
  resolve_stagger, datanodes_resume, service, scheduler, challenge_scheduler), AND
- Deterministic virtual-clock 30-part FitGirl Datanodes + mixed-host Chaos Harness
  covering all 12 adversarial workflows.

Compatible with both ``pytest`` (strict XFAIL with ``CURRENT FLAW:`` reasons) and
``python -m unittest`` / ``scripts/run_all_tests.py``.
"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

_TESTS_DIR = Path(__file__).resolve().parent
_REPO_ROOT = _TESTS_DIR.parent
for _p in (str(_REPO_ROOT), str(_TESTS_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from orchestration_adversarial.probes_core import CoreOrchestrationAdversarialProbes
from orchestration_adversarial.probes_service import ServiceAndSchedulerAdversarialProbes
from orchestration_adversarial.scenarios_chaos import OrchestrationChaosHarnessTests

__all__ = [
    "CoreOrchestrationAdversarialProbes",
    "ServiceAndSchedulerAdversarialProbes",
    "OrchestrationChaosHarnessTests",
]

if __name__ == "__main__":
    unittest.main()
