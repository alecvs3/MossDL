"""Loader and strict validator for the Explore v2 benchmark corpus."""
from __future__ import annotations

import json
import urllib.parse
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable

DEFAULT_CORPUS_PATH = Path(__file__).resolve().parent / "corpus.json"

VALID_SPLITS: frozenset[str] = frozenset({"train", "val", "frozen_holdout"})
VALID_TIERS: frozenset[str] = frozenset({"normal", "hard_chain"})
VALID_OUTCOMES: frozenset[str] = frozenset({
    "direct_file",
    "provider_handoff",
    "multipart_package",
    "captcha_gate",
    "login_gate",
})
VALID_ARCHETYPES: frozenset[str] = frozenset({
    # normal
    "official_installer",
    "git_release",
    "open_directory",
    "media_collection",
    "direct_mirror",
    "spa_download_card",
    # hard_chain
    "shortlink_to_supported_host",
    "shortlink_to_unsupported_host",
    "waf_multi_mirror_hub",
    "countdown_post_locker",
    "js_blob_popup_iframe_shadow",
})
REQUIRED_FIELDS: tuple[str, ...] = (
    "id",
    "domain",
    "url",
    "split",
    "tier",
    "archetype",
    "expected_outcome",
    "chain_depth_estimate",
)


class CorpusValidationError(ValueError):
    """Raised when corpus validation fails."""

    def __init__(self, errors: list[str]) -> None:
        self.errors = list(errors)
        summary = f"Corpus validation failed with {len(errors)} error(s): " + "; ".join(errors[:5])
        super().__init__(summary)


@dataclass(frozen=True)
class CorpusEntry:
    id: str
    domain: str
    url: str
    split: str
    tier: str
    archetype: str
    expected_outcome: str
    chain_depth_estimate: int
    expected_terminal_host: str | None = None

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "id": self.id,
            "domain": self.domain,
            "url": self.url,
            "split": self.split,
            "tier": self.tier,
            "archetype": self.archetype,
            "expected_outcome": self.expected_outcome,
            "chain_depth_estimate": self.chain_depth_estimate,
        }
        if self.expected_terminal_host is not None:
            out["expected_terminal_host"] = self.expected_terminal_host
        return out

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> "CorpusEntry":
        th = raw.get("expected_terminal_host")
        return cls(
            id=str(raw["id"]),
            domain=normalize_domain(str(raw["domain"])),
            url=str(raw["url"]),
            split=str(raw["split"]),
            tier=str(raw["tier"]),
            archetype=str(raw["archetype"]),
            expected_outcome=str(raw["expected_outcome"]),
            chain_depth_estimate=int(raw["chain_depth_estimate"]),
            expected_terminal_host=normalize_domain(str(th)) if th else None,
        )


@dataclass
class ValidationReport:
    ok: bool
    total_entries: int
    unique_domains: int
    split_counts: dict[str, int] = field(default_factory=dict)
    tier_counts: dict[str, int] = field(default_factory=dict)
    errors: list[str] = field(default_factory=list)


def normalize_domain(host: str) -> str:
    return (host or "").strip().lower().removeprefix("www.").rstrip(".")


def _extract_raw_entries(source: Path | str | dict[str, Any] | Iterable[dict[str, Any] | CorpusEntry]) -> list[dict[str, Any]]:
    if isinstance(source, (str, Path)):
        payload = json.loads(Path(source).read_text(encoding="utf-8"))
        sites = payload["sites"] if isinstance(payload, dict) else payload
        return list(sites)
    if isinstance(source, dict):
        return list(source.get("sites", []))
    return [e.to_dict() if isinstance(e, CorpusEntry) else dict(e) for e in source]


def validate_corpus(
    source: Path | str | dict[str, Any] | Iterable[dict[str, Any] | CorpusEntry] = DEFAULT_CORPUS_PATH,
    *,
    min_domains: int = 250,
    check_ratios: bool = True,
    raise_on_error: bool = True,
) -> ValidationReport:
    """Strictly validate corpus entries for schema, enums, domain uniqueness, and split ratios."""
    raw_entries = _extract_raw_entries(source)
    errors: list[str] = []
    seen_ids: set[str] = set()
    domain_to_split: dict[str, str] = {}
    split_counts: Counter[str] = Counter()
    tier_counts: Counter[str] = Counter()

    for idx, entry in enumerate(raw_entries):
        if not isinstance(entry, dict):
            errors.append(f"entry[{idx}] is not a dict")
            continue
        missing = [f for f in REQUIRED_FIELDS if f not in entry or entry[f] in (None, "")]
        if missing:
            errors.append(f"entry[{idx}] missing required fields: {missing}")
            continue

        eid = str(entry["id"]).strip()
        if eid in seen_ids:
            errors.append(f"duplicate id '{eid}'")
        seen_ids.add(eid)

        domain = normalize_domain(str(entry["domain"]))
        url = str(entry["url"]).strip()
        split = str(entry["split"])
        tier = str(entry["tier"])
        archetype = str(entry["archetype"])
        outcome = str(entry["expected_outcome"])
        depth = entry["chain_depth_estimate"]

        if split not in VALID_SPLITS:
            errors.append(f"{eid}: invalid split '{split}'")
        if tier not in VALID_TIERS:
            errors.append(f"{eid}: invalid tier '{tier}'")
        if archetype not in VALID_ARCHETYPES:
            errors.append(f"{eid}: invalid archetype '{archetype}'")
        if outcome not in VALID_OUTCOMES:
            errors.append(f"{eid}: invalid expected_outcome '{outcome}'")
        if isinstance(depth, bool) or not isinstance(depth, int) or not (1 <= depth <= 5):
            errors.append(f"{eid}: chain_depth_estimate must be int in 1..5, got {depth!r}")

        parsed = urllib.parse.urlsplit(url)
        url_host = normalize_domain(parsed.hostname or "")
        if parsed.scheme not in ("http", "https") or not url_host:
            errors.append(f"{eid}: invalid url '{url}'")
        elif url_host != domain and not url_host.endswith("." + domain):
            errors.append(f"{eid}: url host '{url_host}' does not match domain '{domain}'")

        th = entry.get("expected_terminal_host")
        if th is not None and (not isinstance(th, str) or not normalize_domain(th)):
            errors.append(f"{eid}: expected_terminal_host must be non-empty string or null")

        if domain in domain_to_split:
            prev_split = domain_to_split[domain]
            if prev_split != split:
                errors.append(f"domain '{domain}' overlaps splits '{prev_split}' and '{split}'")
            else:
                errors.append(f"duplicate domain '{domain}' within split '{split}'")
        else:
            domain_to_split[domain] = split

        split_counts[split] += 1
        tier_counts[tier] += 1

    unique_domains = len(domain_to_split)
    if unique_domains < min_domains:
        errors.append(f"unique domains {unique_domains} < required minimum {min_domains}")

    total = len(raw_entries)
    if check_ratios and total > 0:
        tr_ratio = split_counts["train"] / total
        va_ratio = split_counts["val"] / total
        ho_ratio = split_counts["frozen_holdout"] / total
        if not (0.35 <= tr_ratio <= 0.65):
            errors.append(f"train split ratio {tr_ratio:.2f} outside [0.35, 0.65]")
        if not (0.10 <= va_ratio <= 0.30):
            errors.append(f"val split ratio {va_ratio:.2f} outside [0.10, 0.30]")
        if not (0.20 <= ho_ratio <= 0.45):
            errors.append(f"frozen_holdout split ratio {ho_ratio:.2f} outside [0.20, 0.45]")

        norm_ratio = tier_counts["normal"] / total
        hard_ratio = tier_counts["hard_chain"] / total
        if not (0.25 <= norm_ratio <= 0.55):
            errors.append(f"normal tier ratio {norm_ratio:.2f} outside [0.25, 0.55]")
        if not (0.45 <= hard_ratio <= 0.75):
            errors.append(f"hard_chain tier ratio {hard_ratio:.2f} outside [0.45, 0.75]")

    report = ValidationReport(
        ok=not errors,
        total_entries=total,
        unique_domains=unique_domains,
        split_counts=dict(split_counts),
        tier_counts=dict(tier_counts),
        errors=errors,
    )
    if errors and raise_on_error:
        raise CorpusValidationError(errors)
    return report


def load_corpus(
    path: Path | str = DEFAULT_CORPUS_PATH,
    *,
    split: str | None = None,
    tier: str | None = None,
    archetype: str | None = None,
    limit: int | None = None,
    validate: bool = True,
) -> list[CorpusEntry]:
    """Load corpus entries with optional filtering and validation."""
    raw_entries = _extract_raw_entries(path)
    if validate:
        validate_corpus(raw_entries, raise_on_error=True)

    entries = [CorpusEntry.from_dict(r) for r in raw_entries]
    if split and split != "all":
        if split not in VALID_SPLITS:
            raise ValueError(f"Unknown split '{split}'; expected one of {sorted(VALID_SPLITS)}")
        entries = [e for e in entries if e.split == split]
    if tier:
        entries = [e for e in entries if e.tier == tier]
    if archetype:
        entries = [e for e in entries if e.archetype == archetype]
    if limit is not None and limit >= 0:
        entries = entries[:limit]
    return entries


def corpus_stats(entries: Iterable[CorpusEntry]) -> dict[str, Any]:
    """Compute summary statistics over a sequence of CorpusEntry objects."""
    items = list(entries)
    by_split = Counter(e.split for e in items)
    by_tier = Counter(e.tier for e in items)
    by_archetype = Counter(e.archetype for e in items)
    by_outcome = Counter(e.expected_outcome for e in items)
    return {
        "total": len(items),
        "unique_domains": len({e.domain for e in items}),
        "by_split": dict(sorted(by_split.items())),
        "by_tier": dict(sorted(by_tier.items())),
        "by_archetype": dict(sorted(by_archetype.items())),
        "by_outcome": dict(sorted(by_outcome.items())),
    }
