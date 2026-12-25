"""RPC handlers for the explore_capture domain (extracted from EngineService._dispatch_internal)."""
from __future__ import annotations

from typing import Any
from .. import route_http
from ..browser_bridge import validate_capture
from ..capture import public_candidate
from ..capture import rank_candidates
from ..collection import redact
from ..container_import import normalize_import
from ..container_import import records_as_graph
from ..errors import ProviderMappedError
from ..linkgrabber import extract_urls
from ..linkgrabber import new_link
from ..models import CollectionPlan
from ..models import ResolutionContext
from ..paths import effective_directory
from ..platform import request_hash
from ..protocols import resolve_protocol
from ..resolution import public_item
from ..service_common import _normalize_input_url
from ..url_cleanup import strip_tracking_params
from pathlib import Path
from uuid import uuid4
import asyncio
import json

METHODS: tuple[str, ...] = (
    "import_links_from_text",
    "grabber_expand_url",
    "inspect_url",
    "intake_analyze",
    "list_linkgrabber",
    "linkgrabber_add",
    "linkgrabber_update",
    "linkgrabber_bulk_update",
    "linkgrabber_bulk_delete",
    "linkgrabber_retry",
    "linkgrabber_inspect",
    "linkgrabber_resolve",
    "linkgrabber_delete",
    "linkgrabber_clear",
    "linkgrabber_enqueue",
    "browser_capture_batch",
    "capture_batch",
    "browser_bridge_handle",
    "capture_review_list",
    "capture_inbox_list",
    "capture_dismiss",
    "capture_review_get",
    "capture_batch_get",
    "capture_import",
    "capture_review_import",
    "browser_import",
    "capture_candidates",
    "browser_capture",
    "inspect_candidates",
    "resolve_page",
    "extract_links",
    "follow_download",
    "page_window_open",
    "page_window_look",
    "page_window_do",
    "resolve_chain",
    "shortlink_catalog",
    "list_shortlink_chain",
    "enumerate",
    "protocol_resolve",
    "resolution_resolve",
    "resolution_current",
    "container_import",
    "import_container",
    "crawl_import",
    "crawl_snapshot",
    "crawl_list",
    "crawl_continue",
    "crawl_inspect",
    "crawl_status",
    "collection_create",
    "collection_get",
    "collection_select",
    "collection_next_page",
    "collection_item_status",
    "list_collection_plans",
    "collection_enqueue",
    "collection_cancel",
    "crawl_get",
    "collection_graph_get",
    "crawl_events",
    "collection_graph_events",
    "crawl_cancel",
    "urls_extract",
    "favicons_get",
    "shortlink_resolve_recursive",
    "shortlink_resolve",
    "shortlink_bypass_vip_config",
    "shortlink_list_supported_hosts",
    "crawl_page_matrix",
    "explore_search_cancel",
    "explore_file_details",
    "probe_links",
    "resolve",
)


def handle(self: Any, method: str, params: dict[str, Any]) -> Any:
    if method == "import_links_from_text":
        from ..link_unwrap import extract_links_from_text, parse_ef2_blocks, parse_shortcut_file_text
        text = str(params.get("text") or "")
        existing = params.get("existing_urls")
        known = [str(u) for u in existing] if isinstance(existing, list) else [t.source_url for t in self.store.list()]
        shortcut = parse_shortcut_file_text(text)
        ef2 = parse_ef2_blocks(text)
        if ef2:
            return {
                "kind": "ef2",
                "entries": [
                    {"url": e.url, "filename": e.filename, "referer": e.referer, "user_agent": e.user_agent}
                    for e in ef2
                ],
            }
        if shortcut:
            return {"kind": "shortcut", "urls": [shortcut]}
        return {"kind": "text", "urls": extract_links_from_text(text, existing_urls=known)}
    if method == "grabber_expand_url":
        from ..grabbers import fetch_github_release_assets, parse_github_release_url, parse_huggingface_url
        url = _normalize_input_url(params.get("url"))
        if parse_github_release_url(url):
            assets, skipped = fetch_github_release_assets(url)
            return {
                "source": "github_release",
                "url": url,
                "skipped": skipped,
                "assets": [
                    {"name": a.name, "relative_path": a.relative_path, "url": a.url, "size": a.size, "sha256": a.sha256}
                    for a in assets
                ],
            }
        hf = parse_huggingface_url(url)
        if hf:
            kind, owner, repo, rev, subpath = hf
            return {"source": "huggingface", "kind": kind, "owner": owner, "repo": repo, "revision": rev, "subpath": subpath, "assets": []}
        raise ValueError("URL is not a supported GitHub release or Hugging Face repository")
    if method == "inspect_url":
        return self.plugins.inspect_url(_normalize_input_url(params["url"]))
    if method == "intake_analyze":
        return self._intake_analyze(str(params.get("url") or ""))
    if method == "list_linkgrabber":
        return self.store.list_links(params.get("state"), params.get("query"))
    if method == "linkgrabber_add":
        entries = []
        for url in extract_urls(str(params.get("text", ""))) or [str(params.get("url", ""))]:
            try:
                entries.append(self.store.save_link(new_link(url, params.get("source", "manual"), params.get("source_context"))))
            except ValueError:
                continue
        return entries
    if method == "linkgrabber_update":
        changes = {key: params[key] for key in ("state", "selected", "title", "error") if key in params}
        result = self.store.update_link(params["id"], **changes)
        if not result:
            raise KeyError("link not found")
        return result
    if method == "linkgrabber_bulk_update":
        ids = [str(item) for item in params.get("ids", [])]
        changed = self.store.bulk_update_links(ids, **{key: params[key] for key in ("state", "selected", "title", "error") if key in params})
        return {"updated": changed, "ids": ids}
    if method == "linkgrabber_bulk_delete":
        ids = [str(item) for item in params.get("ids", [])]
        for link_id in ids:
            self.store.delete_link(link_id)
        return {"deleted": len(ids)}
    if method == "linkgrabber_retry":
        ids = set(str(item) for item in params.get("ids", []))
        entries = self.store.list_links(params.get("state"))
        if ids:
            entries = [entry for entry in entries if entry["id"] in ids]
        changed = 0
        for entry in entries:
            if entry["state"] in {"failed", "ignored"}:
                self.store.update_link(entry["id"], state="pending", error=None)
                changed += 1
        return {"retried": changed}
    if method in {"linkgrabber_inspect", "linkgrabber_resolve"}:
        entry = next((item for item in self.store.list_links() if item["id"] == params["id"]), None)
        if not entry:
            raise KeyError("link not found")
        url = entry["normalized_url"]
        if method == "linkgrabber_resolve":
            future = asyncio.run_coroutine_threadsafe(self.shortlink_resolver.resolve_chain(url), self._loop)
            url, _hops = future.result(timeout=60)
        result = self.universal_resolver.inspect(url, headers=params.get("headers"))
        provider = (result.get("candidates") or [{}])[0].get("provider")
        self.store.update_link(entry["id"], state="resolved" if result.get("candidates") else "failed",
                               provider_id=provider, title=(result.get("candidates") or [{}])[0].get("filename"),
                               error=None if result.get("candidates") else "no downloadable candidates")
        return {"link": next(item for item in self.store.list_links() if item["id"] == entry["id"]), **result}
    if method == "linkgrabber_delete":
        self.store.delete_link(params["id"])
        return {"deleted": params["id"]}
    if method == "linkgrabber_clear":
        for entry in self.store.list_links(params.get("state")):
            self.store.delete_link(entry["id"])
        return {"cleared": True}
    if method == "linkgrabber_enqueue":
        entries = self.store.list_links(params.get("state", "pending"))
        ids = set(str(value) for value in params.get("ids", []))
        if ids:
            entries = [entry for entry in entries if entry["id"] in ids]
        created = []
        pw_refs: dict[str, str] = {}
        base_dest = Path(effective_directory(
            params.get("destination") or self.store.get_setting("download_directory", str(self.data_dir / "downloads")),
            self.data_dir,
            create=True,
        )).resolve()
        use_pkg_subfolder = bool(self._ui_settings()["general"].get("packageSubfolder", True))
        for entry in entries:
            if entry["state"] not in {"pending", "resolved", "failed"}:
                continue
            meta = self.store.link_batch(entry["id"])
            task_params: dict[str, Any] = {
                "url": entry["normalized_url"],
                "destination": params.get("destination"),
                "category": params.get("category", "linkgrabber"),
            }
            if entry.get("title") or entry.get("display_name"):
                task_params["display_name"] = entry.get("title") or entry.get("display_name")
            if entry.get("size") is not None:
                task_params["size"] = entry.get("size")
            if entry.get("folder_path"):
                task_params["folder_path"] = entry.get("folder_path")
            if meta:
                if meta.get("package") and not task_params.get("folder_path"):
                    task_params["folder_path"] = meta["package"]
                    if use_pkg_subfolder and not params.get("destination"):
                        candidate_dir = (base_dest / meta["package"]).resolve()
                        if candidate_dir.is_relative_to(base_dest):
                            candidate_dir.mkdir(parents=True, exist_ok=True)
                            task_params["destination"] = str(candidate_dir)
                            task_params["subfolder_applied"] = True
                if meta.get("referrer"):
                    task_params["referrer"] = meta["referrer"]
                task_params["browser_context"] = {
                    "capture_source": "cnl",
                    "page_url": meta.get("source_url"),
                    "page_origin": meta.get("origin"),
                }
                passwords = meta.get("passwords") or ()
                if passwords:
                    hint_refs: list[str] = []
                    for pw_raw in passwords[:20]:
                        pw_str = str(pw_raw)
                        if pw_str not in pw_refs:
                            pw_refs[pw_str] = self.secrets.put(pw_str, kind="archive_password")
                        ref = pw_refs[pw_str]
                        if ref not in hint_refs:
                            hint_refs.append(ref)
                    task_params["password_ref"] = hint_refs[0]
                    if hint_refs:
                        task_params["password_hint_refs"] = hint_refs
            task = self.dispatch("add_task", task_params)
            self.store.update_link(entry["id"], state="queued", selected=False, title=task.get("display_name"))
            self.store.forget_link_passwords(entry["id"])  # The secret store has them now.
            created.append(task)
        return created
    if method in {"browser_capture_batch", "capture_batch"}:
        return self._capture_batch(params)
    if method == "browser_bridge_handle":
        return self._handle_browser_bridge_frame(params)
    if method in {"capture_review_list", "capture_inbox_list"}:
        from ..capture import with_file_kinds
        batches = self.store.list_capture_batches(int(params.get("limit", 100)))
        if not params.get("include_dismissed"):
            batches = [b for b in batches if b.get("state") != "dismissed"]
        blocked: set[str] = set()
        if self._ui_settings()["network"].get("adblock", True):
            urls = [str(c.get("url") or "") for b in batches for c in (b.get("candidates") or []) if isinstance(c, dict)]
            blocked = self._adblock().blocked_urls([u for u in urls if u])
        return {"batches": [with_file_kinds(batch, blocked) for batch in batches]}
    if method == "capture_dismiss":
        # Removing a capture from Explore / the banner. Kept in the store (as
        # "dismissed") so a re-sent capture is still recognised as seen.
        ids = [str(i) for i in params.get("batch_ids", [])]
        for batch_id in ids:
            self.store.update_capture_batch(batch_id, state="dismissed", acknowledged=True)
            for key in [k for k in self._live_capture_urls if k[0] == batch_id]:
                self._live_capture_urls.pop(key, None)
        return {"dismissed": ids}
    if method in {"capture_review_get", "capture_batch_get"}:
        result = self.store.get_capture_batch(batch_id=params.get("batch_id"), request_id=params.get("request_id"))
        if result is None:
            raise KeyError("capture batch not found")
        return result
    if method in {"capture_import", "capture_review_import"}:
        return self._capture_import(params)
    if method == "browser_import":
        if params.get("batch_id"):
            return self._capture_import(params)
        capture = validate_capture(params)
        candidates = params.get("candidates") or []
        if candidates:
            ranked = rank_candidates(candidates, page_url=capture["url"])
            if not ranked:
                raise ValueError("browser capture did not contain a usable candidate")
            chosen = ranked[0]
            capture = {**capture, **public_candidate(chosen), "url": chosen.url,
                       "display_name": chosen.filename or capture.get("display_name")}
        task_params = {"url": capture["url"], "destination": params.get("destination"),
                       "display_name": capture.get("display_name"), "priority": params.get("priority", 0),
                       "queue_id": params.get("queue_id", "default"), "category": params.get("category"),
                       "duplicate_strategy": params.get("duplicate_strategy", "skip"),
                       "request_headers": capture["headers"], "referrer": capture.get("referrer"),
                       "browser_context": {**capture.get("page_context", {}),
                                           "credential_ref": capture.get("credential_ref"),
                                           "capture_source": "browser"}}
        return self.dispatch("add_task", task_params)
    if method in {"capture_candidates", "browser_capture"}:
        values = list(params.get("candidates") or [])
        if params.get("url"):
            values.append({"url": params["url"], "headers": params.get("headers", {}),
                           "referrer": params.get("referrer"), "credential_ref": params.get("credential_ref"),
                           "mime": params.get("mime"), "filename": params.get("display_name"),
                           "confidence": params.get("confidence", 0.2)})
        ranked = rank_candidates(values, page_url=params.get("page_url"), limit=int(params.get("limit", 128)))
        result = {"candidates": [public_candidate(item) for item in ranked]}
        if params.get("enqueue") and ranked:
            result["task"] = self.dispatch("browser_import", {**params, **public_candidate(ranked[0]),
                                                                  "url": ranked[0].url, "candidates": []})
        return result
    if method in {"inspect_candidates", "resolve_page"}:
        url = _normalize_input_url(params["url"])
        return self.universal_resolver.inspect(url, headers=params.get("headers"))
    if method == "extract_links":
        return [item.to_dict() for item in self.plugins.extract_links(_normalize_input_url(params["url"]), params.get("secrets"))]
    if method == "follow_download":
        # In the browser, on the active route, with ads blocked (button_follower).
        from ..browser_solver import solver_daemon
        from ..explore_auth import resolve_effective_auth
        target_url = _normalize_input_url(params["url"])
        eff_auth = resolve_effective_auth(target_url, params.get("auth"), self.secrets)
        button_hint = params.get("button_hint") if isinstance(params.get("button_hint"), dict) else None
        from ..explore_captcha import run_with_verification

        def follow(verified_url: str) -> dict[str, Any]:
            return solver_daemon.follow_download_sync(
                target_url,
                timeout_seconds=float(params.get("timeout", 60)),
                initial_cookies=eff_auth.playwright_cookies(target_url, verified_url=verified_url) or None,
                http_credentials=eff_auth.playwright_credentials(),
                button_hint=button_hint,
                referer=route_http.source_referer(str(params.get("source_url") or ""), target_url),
                disable_adblock=bool(params.get("disable_adblock", False)),
            )

        from ..live_challenge import person_present
        with person_present(self.captcha) as person:  # the user pressed this and can answer a check
            def follow_with_person(verified_url: str) -> dict[str, Any]:
                result = follow(verified_url)
                # The user has had the check and let it go; a second visit would only repeat it.
                return {**result, "verification_tried": True} if person.gave_up else result

            followed = run_with_verification(self, target_url, eff_auth, follow_with_person)
        from ..followed_parts import with_parts
        return with_parts(self.plugins, followed)
    if method == "page_window_open":
        # On the active route with the site's saved sign-in, like follow_download.
        from ..explore_auth import resolve_effective_auth
        page_url = _normalize_input_url(params["url"])
        return self.page_windows.open(
            page_url, referer=route_http.source_referer(str(params.get("source_url") or ""), page_url),
            cookies=resolve_effective_auth(page_url, {"use_saved": True}, self.secrets).playwright_cookies(page_url) or None)
    if method == "page_window_look":
        return self.page_windows.look(params["session"], int(params.get("known") or 0))
    if method == "page_window_do":
        return self.page_windows.do(params["session"], str(params.get("action")), version=int(params.get("version") or 0),
                                    x=float(params.get("x") or 0), y=float(params.get("y") or 0), by=float(params.get("by") or 0))
    if method == "resolve_chain":
        return [item.to_dict() for item in self.plugins.resolve_chain(_normalize_input_url(params["url"]), params.get("secrets"), int(params.get("max_hops", 8)))]
    if method == "shortlink_catalog":
        from ..shortlinks import load_catalog
        catalog = load_catalog()
        return {"version": catalog.get("version", 1), "count": len(catalog.get("entries", [])),
                "entries": catalog.get("entries", [])}
    if method == "list_shortlink_chain":
        return self.store.list_shortlink_chain(params["task_id"])
    if method == "enumerate":
        return [item.to_dict() for item in self.plugins.enumerate(_normalize_input_url(params["url"]), params.get("secrets"))]
    if method == "protocol_resolve":
        return [item.to_dict() for item in resolve_protocol(strip_tracking_params(params["url"]), credential_ref=params.get("credential_ref"))]
    if method == "resolution_resolve":
        context = ResolutionContext(**{key: params[key] for key in ResolutionContext.__dataclass_fields__ if key in params})
        account = next((item for item in self.store.list_accounts(context.provider_id)
                        if item["id"] == context.account_ref), None) if context.account_ref else None
        if context.account_ref and not account:
            raise KeyError("account not found")
        if account and (not account.get("enabled", True) or account.get("state") in {"disabled", "quarantined"}):
            raise ProviderMappedError("account is not admitted", "admission_rejected")
        credential_ref = account.get("credential_ref") if account else params.get("credential_ref")
        supplied = params.get("secrets")
        def credentials(_ref):
            if supplied:
                return dict(supplied)
            value = self.secrets.resolve_operation(credential_ref)
            return {"credential": value} if value else {}
        refreshed = {"done": False}
        def refresh(source, operation_credentials):
            provider = context.provider_id or (account or {}).get("provider_id") or self.plugins.provider_for(source)
            result = self.plugins.authenticate(provider, {"account": self._account_public(account or {}),
                                                           "mode": "refresh", "secrets": operation_credentials})
            refreshed["done"] = True
            return result if result is not None else True
        items = self.resolution_broker.resolve_with_account(
            context,
            lambda source, operation_credentials: self.plugins.resolve_chain(source, operation_credentials, 8),
            credentials,
            refresh=refresh if account else None,
            on_refresh=lambda reason: self.events.emit("ProviderRefresh", None, {
                "provider_id": context.provider_id, "account_ref": context.account_ref,
                "reason": reason, "outcome": "refreshed"},
                f"refresh:{context.account_ref}:{reason}"),
        )
        if params.get("enqueue") and items:
            queued = self.dispatch("add_task", {"url": items[0].source_url,
                                                   "destination": params.get("destination"),
                                                   "display_name": items[0].display_name,
                                                   "account_ref": context.account_ref,
                                                   "category": "provider"})
            return {"items": [public_item(item) for item in items], "task": queued}
        return [public_item(item) for item in items]
    if method == "resolution_current":
        context = ResolutionContext(**{key: params[key] for key in ResolutionContext.__dataclass_fields__ if key in params})
        return [item.to_dict() for item in self.resolution_broker.current(context)]
    if method in {"container_import", "import_container", "crawl_import"}:
        idem = params.get("idempotency_key")
        idem_hash = request_hash(params) if idem else None
        if idem:
            cached = self.store.get_idempotency_record(str(idem), method)
            if cached is not None:
                if cached["request_hash"] != idem_hash:
                    raise ValueError("idempotency key was reused with different parameters")
                return json.loads(cached["response_json"])
        payload = params.get("content", params.get("data"))
        if payload is None and params.get("path"):
            payload = Path(params["path"])
        if payload is None:
            raise ValueError("container import requires content, data, or path")
        imported = normalize_import(payload, name=params.get("name"), format=params.get("format"),
                                    container_id=params.get("container_id"),
                                    max_bytes=int(params.get("max_bytes", 4 * 1024 * 1024)),
                                    max_entries=int(params.get("max_entries", 10000)))
        crawl_id = imported.collection_key
        raw = self.store.get_collection_plan(crawl_id)
        nodes, events = records_as_graph(imported, params.get("provider_id", "generic"))
        if raw is not None:
            existing_ids = {node["node_id"] for node in raw.get("nodes", [])}
            nodes = raw.get("nodes", []) + [node for node in nodes if node["node_id"] not in existing_ids]
            existing_events = raw.get("events", [])
            events = existing_events + [event for event in events if event not in existing_events]
            prior_items = raw.get("items", [])
        else:
            prior_items = []
        from ..models import CollectionItem
        item_ids = {item["stable_id"] for item in prior_items}
        items = list(prior_items)
        for node in nodes:
            if node.get("status") == "container":
                continue
            stable_id = node["node_id"]
            if stable_id in item_ids:
                continue
            items.append(CollectionItem(stable_id, node["source_url"], node["display_name"],
                                         node.get("folder_path", ""), node.get("size"), False,
                                         node.get("status", "discovered"), None, node.get("metadata", {}),
                                         node.get("parent_id"), int(node.get("depth", 0)), 0, None,
                                         node.get("folder_path", ""), node.get("package_path", ""),
                                         node.get("outcome")).to_dict())
            item_ids.add(stable_id)
        plan = CollectionPlan(crawl_id, "container://" + imported.container_id, params.get("provider_id", "generic"),
                              [], max_items=int(params.get("max_entries", 10000)), state="complete",
                              outcome="success", graph_revision=(int(raw.get("graph_revision", 0)) if raw else 0) + 1,
                              nodes=nodes, events=events)
        plan.items = [CollectionItem(**item) for item in items]
        self.store.save_collection_plan(plan)
        self.events.emit("CrawlSnapshot", plan.id, {"crawl_id": plan.id, "revision": plan.graph_revision,
                                                     "state": plan.state, "outcome": plan.outcome,
                                                     "source_format": imported.format, "nodes": redact(nodes)},
                         f"crawl:{plan.id}:{plan.graph_revision}")
        result = {**plan.to_dict(), "import": {"format": imported.format, "container_id": imported.container_id,
                                                "source_name": imported.source_name, "imported_count": len(imported.records),
                                                "new_count": len(items) - len(prior_items), "deduplicated_count": len(imported.records) - len(items) + len(prior_items)}}
        if idem:
            self.store.save_idempotent(str(idem), method, idem_hash, result)
        return result
    if method in {"crawl_snapshot", "crawl_list", "crawl_continue", "crawl_inspect", "crawl_status"}:
        aliases = {"crawl_snapshot": "crawl_get", "crawl_list": "list_collection_plans",
                   "crawl_continue": "collection_next_page", "crawl_inspect": "crawl_get", "crawl_status": "crawl_get"}
        return self.dispatch(aliases[method], params)
    if method == "collection_create":
        source_url = _normalize_input_url(params["url"])
        raw_items = params.get("items")
        crawl_id = params.get("id", str(uuid4()))
        provider_id = params.get("provider_id")
        if raw_items is not None:
            # Fixture/test callers can provide one deterministic provider page;
            # the planner still owns graph creation and all persistence.
            fixture_page = {"used": False}
            def fetch(_url, _secrets):
                if fixture_page["used"]:
                    return []
                fixture_page["used"] = True
                return raw_items
        else:
            fetch = lambda url, secrets: self.plugins.enumerate(url, secrets)
        plan = self.collection_planner.crawl(crawl_id, source_url, provider_id, fetch,
                                             max_depth=params.get("max_depth"), max_pages=params.get("max_pages"),
                                             max_items=params.get("max_items"), cursor=params.get("cursor"),
                                             cancel=lambda: False, secrets=params.get("secrets"))
        self.store.save_collection_plan(plan)
        self.events.emit("CrawlSnapshot", plan.id, {"crawl_id": plan.id, "revision": plan.graph_revision,
                                                     "state": plan.state, "outcome": plan.outcome,
                                                     "nodes": redact(plan.nodes)}, f"crawl:{plan.id}:{plan.graph_revision}")
        return plan.to_dict()
    if method == "collection_get":
        result = self.store.get_collection_plan(params["id"])
        if result is None:
            raise KeyError("collection plan not found")
        return result
    if method == "collection_select":
        raw = self.store.get_collection_plan(params["id"])
        if raw is None:
            raise KeyError("collection plan not found")
        plan = CollectionPlan(**{**raw, "items": []})
        from ..models import CollectionItem
        plan.items = [CollectionItem(**item) for item in raw.get("items", [])]
        plan = self.collection_planner.select(plan, params.get("item_ids", []), bool(params.get("selected", True)))
        self.store.save_collection_plan(plan)
        return plan.to_dict()
    if method == "collection_next_page":
        raw = self.store.get_collection_plan(params["id"])
        if raw is None:
            raise KeyError("collection plan not found")
        plan = CollectionPlan(**{**raw, "items": []})
        from ..models import CollectionItem
        plan.items = [CollectionItem(**item) for item in raw.get("items", [])]
        if plan.state in {"canceled", "complete"} or plan.outcome in {"canceled", "quota"} and not plan.has_more:
            return plan.to_dict()
        page_items = params.get("items")
        if page_items is None:
            page_items = self.plugins.enumerate(plan.source_url, params.get("secrets"))
        plan = self.collection_planner.append(plan, page_items, cursor=params.get("cursor"),
                                              has_more=bool(params.get("has_more", False)))
        self.store.save_collection_plan(plan)
        return plan.to_dict()
    if method == "collection_item_status":
        raw = self.store.get_collection_plan(params["id"])
        if raw is None:
            raise KeyError("collection plan not found")
        plan = CollectionPlan(**{**raw, "items": []})
        from ..models import CollectionItem
        plan.items = [CollectionItem(**item) for item in raw.get("items", [])]
        plan = self.collection_planner.update_status(plan, params["item_id"], params["status"], params.get("error"))
        self.store.save_collection_plan(plan)
        return plan.to_dict()
    if method == "list_collection_plans":
        return self.store.list_collection_plans()
    if method == "collection_enqueue":
        raw = self.store.get_collection_plan(params["id"])
        if raw is None:
            raise KeyError("collection plan not found")
        if raw.get("state") == "canceled" or raw.get("outcome") == "canceled":
            return {"collection_id": params["id"], "queued": [], "outcome": "canceled"}
        destination = params.get("destination")
        items_by_id = {item["stable_id"]: item for item in raw.get("items", [])}
        requested = params.get("item_ids")
        selected = list(requested if requested is not None else
                        [item["stable_id"] for item in raw.get("items", []) if item.get("selected")])
        unknown = [item_id for item_id in selected if item_id not in items_by_id]
        if unknown:
            raise ValueError(f"stale or unknown collection item IDs: {', '.join(map(str, unknown))}")
        if len(set(selected)) != len(selected):
            raise ValueError("collection item IDs must be unique")
        candidates = [items_by_id[item_id] for item_id in selected]
        parent_ids = {node.get("parent_id") for node in raw.get("nodes", []) if node.get("parent_id")}
        containers = [item["stable_id"] for item in candidates if item["stable_id"] in parent_ids]
        if containers:
            raise ValueError(f"collection parent nodes are not resolved items: {', '.join(containers)}")
        blocked = [item["stable_id"] for item in candidates if item.get("status") in {"queued", "completed"}]
        if blocked:
            raise ValueError(f"collection items are no longer enqueueable: {', '.join(blocked)}")
        created = []
        for item in candidates:
            task = self.dispatch("add_task", {"url": item["source_url"], "destination": destination,
                                               "display_name": item.get("display_name"),
                                               "category": "collection", "account_ref": params.get("account_ref"),
                                               "queue_id": params.get("queue_id", "default"),
                                               "selected_item_ids": [item["stable_id"]],
                                               "browser_context": {"collection_id": params["id"],
                                                                    "collection_item_id": item["stable_id"]}})
            self.dispatch("collection_item_status", {"id": params["id"], "item_id": item["stable_id"], "status": "queued"})
            created.append(task)
        return {"collection_id": params["id"], "queued": created}
    if method == "collection_cancel":
        raw = self.store.get_collection_plan(params["id"])
        if raw is None:
            raise KeyError("collection plan not found")
        plan = CollectionPlan(**{**raw, "items": []})
        from ..models import CollectionItem
        plan.items = [CollectionItem(**item) for item in raw.get("items", [])]
        plan.state = "canceled"
        plan.outcome = "canceled"
        plan.graph_revision += 1
        for item in plan.items:
            if item.status not in {"completed", "failed"}:
                item.status = "canceled"
        self.store.save_collection_plan(plan)
        self.events.emit("CrawlOutcome", plan.id, {"crawl_id": plan.id, "revision": plan.graph_revision,
                                                    "state": plan.state, "outcome": plan.outcome}, f"crawl:{plan.id}:canceled")
        return plan.to_dict()
    if method in {"crawl_get", "collection_graph_get"}:
        raw = self.store.get_collection_plan(params["id"])
        if raw is None:
            raise KeyError("crawl not found")
        return {**raw, "nodes": self.store.list_crawl_nodes(params["id"]),
                "events": self.store.list_crawl_events(params["id"])}
    if method in {"crawl_events", "collection_graph_events"}:
        return self.store.list_crawl_events(params["id"])
    if method == "crawl_cancel":
        return self.dispatch("collection_cancel", {"id": params["id"]})
    if method == "urls_extract":
        # One parser for every place links are typed or pasted (scheme-less included).
        return {"urls": extract_urls(str(params.get("text", "")))}
    if method == "favicons_get":
        icons, pending = self._favicons().get_many_with_pending([str(h) for h in params.get("hosts", [])])
        return {"icons": icons, "pending": pending}
    if method in {"shortlink_resolve_recursive", "shortlink_resolve"}:
        from ..explore_captcha import explore_auto_solve
        from ..explore_visits import HopSession, keep_visit
        explore = params.get("explore") is True
        visit = HopSession() if explore else None
        future = asyncio.run_coroutine_threadsafe(
            self.shortlink_resolver.resolve_chain(
                strip_tracking_params(params["url"]),
                params.get("task_id"),
                method=params.get("method", "GET"),
                form_data=params.get("form_data"),
                source_url=str(params.get("source_url") or ""),
                **({"allow_captcha": explore_auto_solve(self), "session": visit} if explore else {}),
            ),
            self._loop,
        )
        final_url, hops = future.result(timeout=60)
        if visit is not None:
            keep_visit(str(params["url"]), final_url, visit)
        # If an Explore POST form returned a 200 JS/countdown page with no static link,
        # hand off to Clearcote button_follower on the source page to click and wait it out.
        if (
            explore
            and str(params.get("method") or "GET").upper() == "POST"
            and params.get("source_url")
            and hops
            and hops[-1].strategy == "form_post_error"
            and any(tok in str(hops[-1].error or "").lower() for tok in ("did not return a host link", "returned http 403"))
        ):
            src = str(params["source_url"])
            follow_params: dict[str, Any] = {"url": src, "source_url": src}
            if params.get("button_hint"):
                follow_params["button_hint"] = params["button_hint"]
            followed = self.dispatch("follow_download", follow_params)
            if isinstance(followed, dict) and (followed.get("direct_url") or followed.get("final_url")):
                return followed
        from dataclasses import asdict
        result = {"final_url": final_url, "hops": [asdict(h) for h in hops]}
        if explore and hops and hops[-1].strategy == "captcha_failed":
            result["captcha"] = True
        if hops and hops[-1].error:
            result["error"] = hops[-1].error
        return result
    if method == "shortlink_bypass_vip_config":
        if hasattr(self.shortlink_resolver, "bypass_vip"):
            self.shortlink_resolver.bypass_vip.configure(
                base_url=params.get("base_url"),
                api_key=params.get("api_key"),
                enabled=params.get("enabled"),
                timeout=params.get("timeout"),
            )
            return {
                "configured": True,
                "base_url": self.shortlink_resolver.bypass_vip.base_url,
                "enabled": self.shortlink_resolver.bypass_vip.enabled,
            }
        return {"configured": False, "error": "bypass_vip not configured"}
    if method == "shortlink_list_supported_hosts":
        from ..shortlinks import load_catalog
        cat = load_catalog()
        catalog_count = len(cat.get("entries", []))
        return {
            "catalog_hosts_count": catalog_count,
            "tier0_strategies": ["base64", "reversed_base64", "hex", "rot13", "url_in_path", "known_query_params"],
            "tier1_specialized_rules": ["adshrink", "network_loop", "ouo", "rekonise", "bstlar", "spaste"],
            "tier2_cloud_fallback": "bypass.vip",
            "tier3_antibot": "flaresolverr",
        }
    if method == "crawl_page_matrix":
        url = str(params.get("url") or "").strip()
        if not url:
            raise ValueError("Missing 'url' parameter")
        force_headless = bool(params.get("force_headless", False))
        from ..explore_request import request_text
        return self.crawl_page_matrix(url, force_headless=force_headless, auth=params.get("auth"),
                                      source_url=str(params.get("source_url") or ""),
                                      request=request_text(self, params),
                                      search_id=str(params.get("explore_progress_id") or ""))
    if method == "explore_search_cancel":
        from ..explore_request import cancel_search
        return cancel_search(str(params.get("explore_progress_id") or ""))
    if method == "explore_file_details":
        from ..file_details import explore_file_details
        return explore_file_details(self, params)
    if method == "probe_links":
        raw_urls = params.get("urls") or []
        urls = [str(u).strip() for u in raw_urls if isinstance(u, str) and str(u).strip().startswith(("http://", "https://"))][:40]
        if not urls:
            return {"outcomes": []}
        proxy = route_http.active_proxy()
        capsule = dict(params.get("capsule") or {})
        if proxy and not capsule.get("proxy"):
            capsule["proxy"] = proxy
        rust_core = getattr(self, "transfer_core", None) or getattr(self, "_transfer_core", None)
        if rust_core is not None and hasattr(rust_core, "rpc_call"):
            try:
                res = rust_core.rpc_call("probe_links", {
                    "urls": urls,
                    "capsule": capsule,
                    "max_concurrency": int(params.get("max_concurrency") or 8),
                    "timeout_ms": int(params.get("timeout_ms") or 5000),
                }, timeout=15.0)
                if isinstance(res, dict) and isinstance(res.get("outcomes"), list):
                    return res
            except Exception:
                pass
        from concurrent.futures import ThreadPoolExecutor
        import time as _time
        import urllib.request

        def _probe_one(u: str) -> dict[str, Any]:
            t0 = _time.perf_counter()
            req = urllib.request.Request(u, method="HEAD", headers={"User-Agent": str(capsule.get("user_agent") or "Mozilla/5.0 Chrome/136.0.0.0")})
            try:
                with route_http.urlopen(req, timeout=5.0) as resp:
                    status = int(getattr(resp, "status", 200))
                    hdrs = {k.lower(): v for k, v in resp.headers.items()}
                    clen = hdrs.get("content-length", "")
                    size_bytes = int(clen) if clen.isdigit() else None
                    final_url = getattr(resp, "geturl", lambda: u)() or u
                    fname = final_url.split("?")[0].rsplit("/", 1)[-1] or None
                    is_trap = bool(fname and fname.lower().endswith((".exe", ".scr", ".bat", ".msi")) and size_bytes and size_bytes < 3 * 1024 * 1024)
                    return {
                        "url": u, "final_url": final_url, "status": status, "alive": 200 <= status < 400,
                        "size_bytes": size_bytes, "accept_ranges": "bytes" in hdrs.get("accept-ranges", "").lower(),
                        "filename": fname, "content_type": hdrs.get("content-type", ""), "is_trap_exe": is_trap,
                        "latency_ms": int((_time.perf_counter() - t0) * 1000), "error": None,
                    }
            except Exception as exc:
                return {
                    "url": u, "final_url": u, "status": None, "alive": False, "size_bytes": None,
                    "accept_ranges": False, "filename": None, "content_type": "", "is_trap_exe": False,
                    "latency_ms": int((_time.perf_counter() - t0) * 1000), "error": str(exc),
                }

        with ThreadPoolExecutor(max_workers=min(8, len(urls))) as pool:
            return {"outcomes": list(pool.map(_probe_one, urls))}
    if method == "resolve":
        items = self.plugins.resolve(_normalize_input_url(params["url"]), params.get("secrets"))
        return [item.to_dict() for item in items]
    raise KeyError(f"unknown engine method: {method}")
