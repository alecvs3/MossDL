"""Stands in for a person using Explore, following what the UI does today.

Mirrors src/figma/pages/explore (exploreModel.matrixNode, useExploreData.follow,
useExploreDownload) and App.addUrl/startTask. `choose` is the model plug-in point.
"""
from __future__ import annotations

import time
from urllib.parse import urlsplit

from .judge import REQUESTS, STRONG

MAX_PAGES = 5


def choose_today(elements: list[dict], request: str | None) -> dict:
    """Today's app: the engine's order (starred first). There is no request field."""
    return next((e for e in elements if e.get("is_best")), elements[0])


MODELS = {"today": choose_today, "simple": choose_today, "crashing": choose_today}


def rated_files(response: dict) -> list[dict]:
    """Files rated against the request, in the order the UI shows them."""
    return [e for e in response.get("elements") or [] if isinstance(e.get("chance"), (int, float))]


def _http(url: str) -> bool:
    return str(url or "").startswith(("http://", "https://"))


def _is_real(element: dict) -> bool:
    return element.get("element_id") == "real"


def _note_top(record: dict, page: str, elements: list[dict], top: dict) -> None:
    record["top"].append({
        "page": urlsplit(page).path, "text": (top.get("text") or "")[:60], "score": top.get("score"),
        "is_best": bool(top.get("is_best")), "target": urlsplit(top.get("target_url") or "").path,
        "elements": len(elements),
        "correct_rank": next((i + 1 for i, e in enumerate(elements) if _is_real(e)), None),
    })


class Stop(Exception):
    def __init__(self, kind: str, detail: str, gate_type: str | None = None, kept: int | None = None):
        super().__init__(detail)
        self.kind, self.detail, self.gate_type, self.kept = kind, detail, gate_type, kept


def explore_to_link(service, entry: str, case: dict, record: dict, auth: dict | None, headless: bool = False) -> dict:
    """Explore and follow until there is something to hand to Downloads."""
    choose = MODELS[case["model"]]
    page, source, seen = entry, "", set()
    for _ in range(MAX_PAGES):
        if page in seen:
            raise Stop("dead_end", f"loop back to {urlsplit(page).path}")
        seen.add(page)
        params = {"url": page, "force_headless": headless}
        if source:
            params["source_url"] = source
        if auth:
            params["auth"] = auth
        request = REQUESTS[case["request"]]
        if request and page == entry:
            params["request"] = request
            params["explore_progress_id"] = "matrix-search"
        response = service.dispatch("crawl_page_matrix", params)
        if response.get("pick_unavailable"):
            record["pick_unavailable"] = True
        if response.get("pick"):
            offered = [e for e in response["elements"] if e.get("id") in (response["pick"].get("buttons") or [])]
            if offered and not rated_files(response) and not response.get("gated"):  # a person presses the button they are shown
                record["tiers"].append(response.get("tier_used"))
                record["offered"] = [e.get("text") for e in offered]
                found = _follow(service, offered[0]["found_on"], offered[0], record, auth)
                return {"url": found, "element": offered[0], "page": offered[0]["found_on"], "followed": True}
            return _rated_choice(response, case, record)
        record["tiers"].append(response.get("tier_used"))
        record["stage_errors"].update(response.get("stage_errors") or {})
        elements = response.get("elements") or []
        if response.get("gated"):
            raise Stop("gate", response.get("terminal_reason") or "", response.get("gate_type"), len(elements))
        if not elements:
            raise Stop("dead_end", response.get("terminal_reason") or f"no results ({response.get('outcome')})")
        top = choose(elements, None)
        _note_top(record, page, elements, top)
        target, method = top.get("target_url") or "", top.get("method") or "GET"
        kind = top.get("file_kind") or "other"
        if method != "POST" and kind != "other" and _http(target):
            return {"url": target, "element": top, "page": response.get("url") or page, "followed": False}
        button = top.get("tag") != "a" or not _http(target)
        if top.get("followable") is False:
            raise Stop("dead_end", f"top result is not followable: {top.get('unfollowable_reason')}")
        if button:
            found = _follow(service, page, top, record, auth)
            return {"url": found, "element": top, "page": response.get("url") or page, "followed": True}
        if top.get("is_shortlink") or method == "POST":
            result = service.dispatch("shortlink_resolve", {"url": target, "method": method,
                                                             "form_data": top.get("form_data"), "explore": True})
            record["tiers"].append("shortlink_resolve")
            if result.get("captcha"):
                raise Stop("gate", result.get("error") or "captcha", "captcha_gate", 0)
            page, source = result.get("final_url") or target, page
            continue
        page, source = target, page
    raise Stop("dead_end", "page budget used up")


def _rated_choice(response: dict, case: dict, record: dict) -> dict:
    """What a person does with a search result: take the first rated file, or heed a gate."""
    pick, rated = response["pick"], rated_files(response)
    record["tiers"].append(response.get("tier_used"))
    top = rated[0] if rated else None
    chance = float(top["chance"]) if top else 0.0
    record["pick"] = {
        "chance": chance if top else None, "stopped": pick.get("stopped"), "none": pick.get("none"),
        "pages": [urlsplit(p).path for p in pick.get("pages") or []],
        "gates": [(urlsplit(g["page_url"]).path, g.get("gate_type")) for g in pick.get("gates") or []],
        "files": [((e.get("filename_hint") or e.get("text") or "")[:40], e["chance"]) for e in rated[:4]],
        "reasons": top.get("chance_reasons") if top else None,
    }
    if response.get("gated"):
        raise Stop("gate", response.get("terminal_reason") or "", response.get("gate_type"), len(response["elements"]))
    gate = next((g for g in pick.get("gates") or [] if g.get("chance", 0) > chance), None)
    if gate:
        raise Stop("gate", gate.get("reason") or "", gate.get("gate_type"), len(rated))
    if top is None:
        raise Stop("no_match", f"no rated file after {len(pick.get('pages') or [])} page(s), {pick.get('stopped')}")
    if case["request"] == "version_gone" and chance < STRONG:
        raise Stop("no_strong", f"best chance {chance}")
    return {"url": top["target_url"], "element": top, "page": response.get("url"), "followed": False}


def _follow(service, page: str, top: dict, record: dict, auth: dict | None) -> str:
    hint = {"text": top.get("text") or "", "tag": top.get("tag")}
    if top.get("tag") == "a" and top.get("target_url"):
        hint["href"] = top["target_url"]
    if top.get("element_id"):
        hint["element_id"] = top["element_id"]
    if top.get("element_classes"):
        hint["classes"] = top["element_classes"]
    params = {"url": page, "button_hint": hint}
    if auth:
        params["auth"] = auth
    result = service.dispatch("follow_download", params)
    record["tiers"].append("follow_download")
    record["follow"] = {k: result.get(k) for k in ("direct_url", "final_url", "captcha", "gated", "outcome", "error",
                                                   "plugin_provider")}
    if result.get("captcha"):
        raise Stop("gate", result.get("error") or "follow stopped at a captcha", "captcha_gate", 0)
    if not result.get("direct_url") and not result.get("filename") and result.get("error"):
        gate = result.get("outcome") if result.get("gated") else None
        raise Stop("gate" if gate else "error", str(result["error"]), gate, 0 if gate else None)
    found = result.get("direct_url") or result.get("final_url")
    if not result.get("direct_url") and not result.get("filename") and found == page:
        raise Stop("dead_end", "follow ended on the same page")
    return found


def download(service, link: dict, destination: str, record: dict, timeout: float = 130.0) -> dict:
    element = link["element"]
    params = {"url": link["url"], "destination": destination, "auto_extract": False,
              "referrer": link["page"], "browser_context": {"page_url": link["page"]}}
    if not link["followed"]:
        params["display_name"] = element.get("filename_hint") or element.get("text") or None
    if element.get("item_id"):
        params["selected_item_ids"] = [element["item_id"]]
    task = service.dispatch("add_task", params)
    service.dispatch("download_task", {"id": task["id"]})
    deadline = time.monotonic() + timeout
    while True:
        task = service.dispatch("task_status", {"id": task["id"]})
        if task["state"] in ("completed", "failed", "needs_user", "canceled") or time.monotonic() > deadline:
            break
        time.sleep(0.2)
    record["task"] = {"state": task["state"], "error": task.get("error"), "url": urlsplit(link["url"]).path,
                      "retries": task.get("retry_count")}
    return task
