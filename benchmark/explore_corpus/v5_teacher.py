"""Live pre-action policy inputs and deterministic branch disposition for V5."""
from __future__ import annotations

import hashlib
import json
import math
import re
from urllib.parse import unquote, urlsplit

from engine.element_scorer import CleanedElement, ElementScorer
from engine.explore_features import FEATURE_COUNT, ExploreFeaturePageContext, extract_page_features

GOAL_KEYS = ("token_overlap", "version_match", "platform_match", "format_match")
PLATFORMS = {"windows", "win32", "win64", "linux", "macos", "android", "x86", "x64", "arm64"}
FORMATS = {"zip", "exe", "msi", "7z", "rar", "tar", "gz", "dmg", "apk", "deb", "rpm", "jar"}


def teacher_script(script):
    """Read DOM metadata in the same evaluation as the numbered control list."""
    return """() => {
      const meta = {};
      const rows = (""" + script + """)((i, el) => {
        let depth = 0;
        for (let p=el.parentElement; p; p=p.parentElement)
          if (p.matches('details,.spoiler,[data-spoiler]')) depth++;
        meta[i] = {spoiler_depth: depth, method: el.formMethod || el.form?.method || 'GET',
                   in_main: !!el.closest('main,article,[role=main]')};
      });
      return [document.title, rows.map(c => ({...c,...meta[c.index]}))];
    }"""


def _terms(text):
    return set(re.findall(r"\d+(?:\.\d+)+|[^\W_]+", text.casefold()))


def _matches(goal, text):
    terms = _terms(text)
    def match(group):
        return int(bool(group & terms)) if group else -1
    return [len(goal & terms) / max(1, len(goal)),
            match({x for x in goal if "." in x}), match(goal & PLATFORMS), match(goal & FORMATS)]


def enrich(goal, title, source, height, raw, normalized):
    """Compute before selection. No raw URL query or page title is persisted."""
    terms = _terms(goal)
    if not terms:
        raise ValueError("A concrete artifact goal is required")
    inputs = []
    for c, n in zip(raw, normalized, strict=True):
        href = c.get("href") or ""
        region = n["dom_region"] or ("main" if c.get("in_main") else "")
        element = CleanedElement(c["tag"], c["text"], href, method=c["method"].upper(),
                                 element_id=c.get("id", ""), element_classes=c["classes"],
                                 dom_region=region, spoiler_depth=c["spoiler_depth"])
        item = ElementScorer.score_element(element, source)
        data = dict(n, url=href, host=item.host, filename_hint=item.filename_hint,
                    base_score=item.score, is_known_hoster=ElementScorer.is_storage_host(item.host),
                    is_shortlink=item.is_shortlink, file_kind=item.file_kind, size_hint=item.size_hint,
                    method=element.method, spoiler_depth=element.spoiler_depth, dom_region=region)
        inputs.append(data)
        signals = _matches(terms, c["text"] + " " + unquote(urlsplit(href).path))
        for dest in (c, n):
            dest.update(base_score=item.score, goal_v1=signals)
    ctx = ExploreFeaturePageContext(page_title=title, source_url=source, viewport_height=height)
    for n, row in zip(normalized, extract_page_features(inputs, ctx), strict=True):
        n["policy_v1"] = list(row)


def preserved_rows(candidates):
    if not any("policy_v1" in c or "goal_v1" in c for c in candidates):
        return None
    rows = []
    for c in candidates:
        for key, width in (("policy_v1", FEATURE_COUNT), ("goal_v1", len(GOAL_KEYS))):
            values = c.get(key)
            if not isinstance(values, list) or len(values) != width or not all(
                type(x) in (int, float) and math.isfinite(x) for x in values
            ):
                raise ValueError(f"Invalid or partial {key} vector")
        if not 0 <= c["goal_v1"][0] <= 1 or any(x not in (-1, 0, 1) for x in c["goal_v1"][1:]):
            raise ValueError("Invalid goal match")
        if type(c.get("base_score")) not in (float, int) or not math.isfinite(c["base_score"]):
            raise ValueError("Missing pre-click score")
        rows.append(c["policy_v1"])
    return rows


def alternatives(candidates, selected, tried=()):
    """Prefer competing high scores, then goal overlap. Never assign negative labels."""
    live = [c for c in candidates if c.get("visible") and not c.get("disabled")]
    base = next(c["base_score"] for c in live if c["index"] == selected)
    pool = [c for c in live if c["index"] != selected and c["index"] not in tried]
    return sorted(pool, key=lambda c: (c["base_score"] < base, -c["base_score"],
                                       -c["goal_v1"][0], c["index"]))


def action_key(url, candidates, target):
    # Ignore cosmetic movement and volatile query strings. A changed panel is a new state.
    def identity(c):
        return [c.get(k) for k in ("tag", "text", "href_host", "href_path_shape", "frame_index",
                                   "in_shadow", "is_visible", "is_disabled", "element_id")]
    state = [url, [identity(c) for c in candidates], target]
    return hashlib.sha256(json.dumps(state, ensure_ascii=False).encode()).hexdigest()


def disposition(record, *, repeated=False, exhausted=False):
    """An attempt can stop without closing the site. Only v5_completion can approve it."""
    terminal = record["terminal"]
    status = terminal["status"]
    if status in {"verified_download", "observed_download"}:
        links = terminal["terminal_links"]
        if len(links) != 1 or not links[0].get("filename") or not links[0].get("size_bytes"):
            return "investigate_file_identity"
        return "review_payload" if status == "verified_download" else "review_file_response"
    if status in {"blocked_gate", "login_gate", "captcha_gate"}:
        return status
    if repeated:
        return "backtrack_loop"
    if record["hops"] and record["hops"][-1]["outcome"] == "candidate_changed":
        return "reinspect_changed_control"
    if status == "provider_handoff":
        return "continue_provider"
    if exhausted:
        return "budget_exhausted"
    return "investigate_stop"
