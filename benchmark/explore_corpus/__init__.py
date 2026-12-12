"""Explore v2 benchmark corpus, offline snapshot recorder, plugin-gap analyzer, and eval runner."""
from __future__ import annotations

from typing import Any

from benchmark.explore_corpus.loader import (
    DEFAULT_CORPUS_PATH,
    REQUIRED_FIELDS,
    VALID_ARCHETYPES,
    VALID_OUTCOMES,
    VALID_SPLITS,
    VALID_TIERS,
    CorpusEntry,
    CorpusValidationError,
    ValidationReport,
    corpus_stats,
    load_corpus,
    validate_corpus,
)
from benchmark.explore_corpus.plugin_gap import (
    DEFAULT_PLUGINS_INDEX,
    PluginGapAnalyzer,
    PluginIndexMatcher,
    TerminalHostRecord,
)
from benchmark.explore_corpus.recorder import (
    DEFAULT_SNAPSHOTS_DIR,
    PageSnapshot,
    SnapshotRecorder,
    extract_elements_and_candidates,
    generate_synthetic_snapshot,
)

__all__ = [
    "CorpusEntry",
    "CorpusValidationError",
    "DEFAULT_CORPUS_PATH",
    "DEFAULT_PLUGINS_INDEX",
    "DEFAULT_SNAPSHOTS_DIR",
    "PageSnapshot",
    "PluginGapAnalyzer",
    "PluginIndexMatcher",
    "REQUIRED_FIELDS",
    "SnapshotRecorder",
    "TerminalHostRecord",
    "VALID_ARCHETYPES",
    "VALID_OUTCOMES",
    "VALID_SPLITS",
    "VALID_TIERS",
    "ValidationReport",
    "corpus_stats",
    "evaluate_offline_entry",
    "extract_elements_and_candidates",
    "generate_synthetic_snapshot",
    "load_corpus",
    "run_evaluation",
    "summarize_metrics",
    "validate_corpus",
]


def __getattr__(name: str) -> Any:
    if name in ("evaluate_offline_entry", "run_evaluation", "summarize_metrics"):
        from benchmark.explore_corpus import eval_corpus

        return getattr(eval_corpus, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
