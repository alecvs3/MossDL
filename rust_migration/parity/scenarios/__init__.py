"""Scenario context and registry for the MossDL Cross-UI Parity Suite."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable

from rust_migration.parity.engine_harness import EngineHarness
from rust_migration.parity.guardrails import check_engine_truth_invariant
from rust_migration.parity.protocol import CanonicalAppState, GuardrailViolation, UiDriver


@dataclass
class ScenarioContext:
    driver: UiDriver
    harness: EngineHarness
    fuzz_steps: int = 40
    seed: int = 42
    steps: list[str] = field(default_factory=list)
    checkpoints: dict[str, dict[str, Any]] = field(default_factory=dict)
    violations: list[GuardrailViolation] = field(default_factory=list)

    def step(self, label: str) -> None:
        self.steps.append(label)

    def checkpoint(self, name: str, *, check_engine_truth: bool = False) -> CanonicalAppState:
        state = self.driver.project_state()
        self.checkpoints[name] = state.to_dict()
        self.violations.extend(self.driver.check_layout_and_accessibility())
        if check_engine_truth:
            self.violations.extend(check_engine_truth_invariant(state, self.harness.db_tasks()))
        return state

    def assert_true(self, cond: bool, msg: str) -> None:
        if not cond:
            raise AssertionError(msg)


@dataclass
class ScenarioSpec:
    id: str
    title: str
    fresh_profile: bool
    run: Callable[[ScenarioContext], None]
