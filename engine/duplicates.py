"""One download per file: every way in goes through `add`.

What a link that is already in Downloads leads to depends on the download that has it:
unfinished -> that download is named, failed or canceled -> it is tried again, finished with its file still on disk ->
the file is named, finished and the file gone -> a normal new download. "Add anyway" skips the check.

Keys live in their own table: a download keeps the keys of every address it had, so a link it was switched away from
is still recognised, and rows without one (older databases, downloads added by Rust) get it at the next check.
"""
from __future__ import annotations

import hashlib
import json
import os
import threading
import time
from pathlib import Path
from typing import Any

from . import other_hosts
from .download_key import download_key
from .file_ownership import files_to_delete, path_key
from .telemetry import telemetry_bus

INSIDE = "\0duplicates"  # marks the call `add` makes itself
_ADDING = threading.RLock()  # adds wait for each other, so a package's parts and an idempotency key are seen by the next
_OVER = {"completed", "failed", "canceled"}
_CAN_GAIN_A_HOST = {"paused", "needs_user", "failed"}  # nothing is writing these rows
_KEY_LIFETIME = 7 * 86400
_TABLE = """CREATE TABLE IF NOT EXISTS download_keys (task_id TEXT NOT NULL, source_url TEXT NOT NULL, key TEXT NOT NULL,
  PRIMARY KEY(task_id, source_url), FOREIGN KEY(task_id) REFERENCES tasks(id) ON DELETE CASCADE)"""


def _log(message: str, **context: Any) -> None:
    telemetry_bus.record(level="INFO", subsystem="engine:duplicates", tier="engine", message=f"[DUPLICATES] {message}",
                         context=context)


def add(service: Any, params: dict[str, Any]) -> dict[str, Any]:
    """`add_task`, once per idempotency key."""
    client_key = str(params.get("idempotency_key") or "")
    with _ADDING:
        if client_key:
            digest = hashlib.sha256(json.dumps(params, sort_keys=True).encode()).hexdigest()
            earlier = service.store.get_idempotency_record(client_key, "add_task")
            if earlier:
                if earlier["request_hash"] != digest:
                    raise ValueError("idempotency key was reused with different parameters")
                return json.loads(earlier["response_json"])
        result = service._dispatch_internal("add_task", {**params, INSIDE: True})
        if client_key:
            service.store.save_idempotent(client_key, "add_task", digest, result)
            with service.store._lock:
                service.store.db.execute("DELETE FROM api_idempotency WHERE operation='add_task' AND created_at < ?",
                                         (time.time() - _KEY_LIFETIME,))
                service.store.db.commit()
        return result


def existing(service: Any, task: Any, params: dict[str, Any]) -> dict[str, Any] | None:
    """The answer when `task` is already in Downloads, else None."""
    return None if params.get("add_anyway") else _look(service, task, _key(service, task, params), params)[0]


def insert(service: Any, task: Any, params: dict[str, Any]) -> dict[str, Any] | None:
    """Save a new task, or answer like `existing`. The check and the insert are one database step."""
    key = _key(service, task, params)
    while True:
        answer, gone = (None, set()) if params.get("add_anyway") else _look(service, task, key, params)
        if answer is not None:
            return answer
        store = service.store
        with store._lock:
            store.db.commit()
            store.db.execute("BEGIN IMMEDIATE")  # the Rust side writes to the same file
            try:
                _fill(store)
                rivals = [] if params.get("add_anyway") else [r for r in _rows(store, key, task) if r["id"] not in gone]
                if not rivals:
                    task.revision = max(1, int(task.revision) + 1)
                    store._save_task_unlocked(task)
                    store.db.execute("INSERT OR REPLACE INTO download_keys VALUES (?,?,?)", (task.id, task.source_url, key))
                    store.db.commit()
                    return None
            finally:
                if store.db.in_transaction:
                    store.db.rollback()


def _key(service: Any, task: Any, params: dict[str, Any]) -> str:
    """A captured link is kept without its secrets; what it names is judged from the whole link."""
    return download_key(live_url(service, task.source_url, params) or task.source_url)


def live_url(service: Any, url: str, params: dict[str, Any]) -> str | None:
    from .capture import redacted_url
    from .url_cleanup import strip_tracking_params
    context = params.get("browser_context") or {}
    batch = str(params.get("capture_batch_id") or context.get("batch_id") or "")
    if not batch:
        return None
    named = service._live_capture_urls.get((batch, str(context.get("candidate_id") or "")))
    bare = redacted_url(strip_tracking_params(url))
    return named or next((live for (owner, _), live in list(service._live_capture_urls.items())
                          if owner == batch and redacted_url(strip_tracking_params(live)) == bare), None)


def _fill(store: Any) -> None:
    """Give every download without a key for its present address one."""
    store.db.execute(_TABLE)
    store.db.execute("CREATE INDEX IF NOT EXISTS idx_download_keys_key ON download_keys(key)")
    rows = store.db.execute("""SELECT t.id, t.source_url FROM tasks t LEFT JOIN download_keys k
                               ON k.task_id=t.id AND k.source_url=t.source_url WHERE k.task_id IS NULL""").fetchall()
    for row in rows:
        try:
            key = download_key(row["source_url"])
        except ValueError as exc:
            _log("address cannot be read; it only matches itself", task_id=row["id"], error=str(exc))
            key = hashlib.sha256(row["source_url"].encode("utf-8", "replace")).hexdigest()
        store.db.execute("INSERT OR IGNORE INTO download_keys VALUES (?,?,?)", (row["id"], row["source_url"], key))


def _choice(selection: Any, context: dict[str, Any]) -> tuple[str, str]:
    """What was picked from the address: files of a folder, and format options of a video."""
    from .db import TaskStore
    media = TaskStore._strip_ephemeral(context.get("media_options") or None)
    return json.dumps(sorted(map(str, selection or []))), json.dumps(media, sort_keys=True)


def _rows(store: Any, key: str, task: Any) -> list[Any]:
    """Downloads with this key that are not something else from the same address."""
    _fill(store)
    choice, context = _choice(task.selected_item_ids, task.browser_context or {}), task.browser_context or {}
    # One chosen file is the common case, and an album can have hundreds of downloads from one address.
    one = task.selected_item_ids and len(task.selected_item_ids) == 1
    rows = store.db.execute(
        "SELECT * FROM tasks WHERE id IN (SELECT task_id FROM download_keys WHERE key=?)"
        + (" AND selection_json=?" if one else ""),
        (key, json.dumps(task.selected_item_ids)) if one else (key,)).fetchall()
    found = []
    for row in rows:
        theirs = json.loads(row["browser_context_json"] or "{}")
        if _choice(json.loads(row["selection_json"] or "null"), theirs) != choice:
            why = "other files or format"
        elif None not in (row["package_part_number"], task.package_part_number) \
                and row["package_part_number"] != task.package_part_number:
            why = "another part"
        elif None not in (theirs.get("link_label"), context.get("link_label")) and theirs["link_label"] != context["link_label"]:
            why = "another button of the same page"
        else:
            found.append(row)
            continue
        _log("same address, not the same download", task_id=row["id"], why=why)
    return found


def finished_path(service: Any, task: Any) -> str | None:
    """Where a finished download's file is now; the extracted folder when only the archive was cleared away."""
    recorded = list(service.store.task_files(task.id))
    if recorded and all(os.path.exists(path) for path in recorded):
        return recorded[0]
    first = service._completed_task_primary_path(task)
    if len(recorded) < 2 and first is not None and first.exists():
        return str(first)
    return next((job["output_directory"] for job in service.store.list_archive_jobs(task.id)
                 if job["state"] == "completed" and os.path.isdir(job["output_directory"])), None)


def _look(service: Any, task: Any, key: str, params: dict[str, Any]) -> tuple[dict[str, Any] | None, set[str]]:
    """The answer, or the ids of finished downloads whose file is gone and that do not count."""
    store = service.store
    with store._lock:
        rows = [store._row_to_task(row) for row in _rows(store, key, task)]
        store.db.commit()
    if unfinished := next((t for t in rows if t.state not in _OVER), None):
        return _answer(service, unfinished, "waiting", params), set()
    finished = [(t, finished_path(service, t)) for t in rows if t.state == "completed"]
    for known, path in finished:
        if path:
            return _answer(service, known, "finished", params, path), set()
    if again := next((t for t in reversed(rows) if t.state in {"failed", "canceled"}), None):
        _try_again(service, again, task, key, params)
        return _answer(service, again, "retried", params), set()
    return None, {t.id for t, _ in finished}


def _answer(service: Any, known: Any, status: str, params: dict[str, Any], path: str | None = None) -> dict[str, Any]:
    """The known task as `add_task` returns one, plus why it is not a new one."""
    _log("already in Downloads", task_id=known.id, status=status)
    if params.get("capture_batch_id"):
        service.store.update_capture_batch(str(params["capture_batch_id"]), state="duplicate")
    return {**service._task_public(service.store.get(known.id) or known),
            "duplicate": {"status": status, "existing_task_id": known.id, "path": path}}


def _try_again(service: Any, known: Any, new: Any, key: str, params: dict[str, Any]) -> None:
    """Retry with what the new request knows better: a fresh link, its page, more hosts."""
    if download_key(known.source_url) != key and known.source_url != new.source_url:
        other_hosts.move_to(service, known, new.source_url)  # it was on another host by now
    known.source_url, known.source_fingerprint = new.source_url, new.source_fingerprint
    known.request_headers = new.request_headers or known.request_headers
    known.referrer = new.referrer or known.referrer
    known.account_ref = new.account_ref or known.account_ref
    known.browser_context = {**(known.browser_context or {}), **(new.browser_context or {})}
    have = {other.get("url") for other in known.alternate_urls or []} | {known.source_url}
    known.alternate_urls = [*(known.alternate_urls or []), *(o for o in new.alternate_urls or [] if o.get("url") not in have)]
    service.store.save(known)
    live = live_url(service, new.source_url, params)
    service.dispatch("retry_task", {"id": known.id})
    if live:
        service._remember_live_url(service._live_task_urls, known.id, live, 512)


def _twins(store: Any, task: Any) -> list[Any]:
    """Stopped downloads with this name and exact size from another host."""
    if not task.size or not task.display_name:
        return []
    with store._lock:
        rows = [store._row_to_task(row) for row in store.db.execute(
            "SELECT * FROM tasks WHERE size=? AND display_name=? COLLATE NOCASE AND id<>?", (task.size, task.display_name, task.id))]
    return [t for t in rows if t.state in _CAN_GAIN_A_HOST and other_hosts.host_of(t.source_url) != other_hosts.host_of(task.source_url)
            and not t.selected_item_ids and not task.selected_item_ids]


def same_file(service: Any, task: Any) -> dict[str, Any]:
    """Only a suggestion: the same name and size is likely, not certainly, the same file."""
    twin = next(iter(_twins(service.store, task)), None)
    return {"same_file": {"task_id": twin.id, "name": twin.display_name, "host": other_hosts.host_of(twin.source_url)}} if twin else {}


def use_as_other_host(service: Any, task_id: str, into: str) -> dict[str, Any]:
    """The user agrees: `task_id` leaves the list and its link becomes another host of `into`."""
    task = service.store.get(task_id)
    if task is None:
        raise KeyError("task not found")
    twin = next((t for t in _twins(service.store, task) if t.id == into), None)
    if twin is None or task.state == "completed":
        raise ValueError("these downloads cannot be joined")
    have = {other.get("url") for other in twin.alternate_urls or []}
    twin.alternate_urls = [*(twin.alternate_urls or []),
                           *(o for o in [{"url": task.source_url}, *(task.alternate_urls or [])] if o.get("url") not in have)]
    other_hosts.note(service, twin)
    service.store.save_if_revision(twin, twin.revision)
    service.events.emit("TaskUpdated", twin.id, {"alternate_urls": twin.alternate_urls, "user_challenge": twin.user_challenge})
    with service.store._lock:
        service.store.db.execute("INSERT OR REPLACE INTO download_keys SELECT ?, source_url, key FROM download_keys WHERE task_id=?",
                                 (twin.id, task.id))
        service.store.db.commit()
    _remove(service, [task], [twin])
    return service._task_public(twin)


def copies(service: Any) -> list[str]:
    """Ids to remove so that each download is left once. Copies the user asked for with "Add anyway" stay."""
    store = service.store
    with store._lock:
        _fill(store)
        store.db.commit()
        tasks = {t.id: t for t in store.list() if not (t.browser_context or {}).get("add_anyway")}
        keys = store.db.execute("SELECT key, task_id FROM download_keys").fetchall()
    groups: dict[tuple[Any, ...], list[Any]] = {}
    for row in keys:
        if t := tasks.get(row["task_id"]):
            context = t.browser_context or {}
            groups.setdefault((row["key"], _choice(t.selected_item_ids, context), t.package_part_number,
                               context.get("link_label")), []).append(t)
    extra: set[str] = set()
    for group in groups.values():
        left = list({t.id: t for t in group if t.id not in extra}.values())
        if len(left) > 1:
            best = max(left, key=lambda t: _progress(service, t))
            extra.update(t.id for t in left if t is not best)
    return [t_id for t_id in tasks if t_id in extra]


def _progress(service: Any, task: Any) -> tuple[bool, int, bool]:
    if task.state == "completed":
        return (True, int(task.completed_bytes or 0), False) if finished_path(service, task) else (False, 0, False)
    return False, int(task.completed_bytes or 0), task.state not in _OVER


def remove_copies(service: Any, shown: list[str]) -> dict[str, Any]:
    """Remove the copies the user was asked about, as far as they still are copies. Finished files stay on disk."""
    ids = set(copies(service)) & set(map(str, shown))
    everything = service.store.list()
    _remove(service, [t for t in everything if t.id in ids], [t for t in everything if t.id not in ids])
    return {"removed": sorted(ids)}


def _remove(service: Any, tasks: list[Any], kept: list[Any]) -> None:
    def partials(task: Any) -> set[str]:
        return {path_key(Path(p)) for p in files_to_delete(task, {}, include_final=False)}

    in_use = set().union(*(partials(t) for t in kept if t.state != "completed")) if kept else set()
    for task in tasks:
        # Two copies of one download can have the same partial file.
        service.dispatch("delete_task", {"id": task.id, "delete_files": False,
                                         "keep_partial_files": bool(partials(task) & in_use)})
