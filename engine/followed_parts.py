"""Several links behind one pressed button: the parts of one file become a package, anything else stays separate links.

`FollowResult.links` says which links the last page offered. Names come from the addresses, or else from the host's
plugin. They are a package only when the names count 1..N of the same archive with none missing. A set that lacks its
last parts looks complete by name, so that cannot be told here.
"""
from __future__ import annotations

import time
from concurrent.futures import TimeoutError as LookupTimeout
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlsplit

from .archive_joiner import MultiPartDetector
from .element_scorer import MatrixElement, apply_multipart_grouping
from .file_classifier import classify_file
from .file_details import file_details
from .file_types import is_file_link
from .telemetry import telemetry_bus

NAME_SECONDS = 20.0
# The volume without a number: x.rar comes before x.r00, x.zip comes after x.z01.
_UNNUMBERED = {"numbered_rar": ".rar", "multipart_zip": ".zip"}
Found = tuple[str, str, int | None]  # address, file name ("" when unknown), size


def _log(event: str, level: str = "INFO", **context: Any) -> None:
    telemetry_bus.record(level=level, subsystem="engine:button_follower", tier="engine",
                         message=f"[FOLLOWED_PARTS] {event}", context=context)


def _host(url: str) -> str:
    return (urlsplit(url).hostname or "").lower().removeprefix("www.")


def _name_in(url: str) -> str:
    """The file name an address carries; hosts often add ".html" to it."""
    leaf = unquote(urlsplit(url).path).rstrip("/").rsplit("/", 1)[-1]
    for page_ending in (".html", ".htm"):
        leaf = leaf.removesuffix(page_ending)
    return leaf if MultiPartDetector.detect(leaf) or is_file_link(f"https://{_host(url)}/{leaf}") else ""


def _named(plugins: Any, links: list[str]) -> list[Found]:
    lookup, deadline = file_details(plugins), time.monotonic() + NAME_SECONDS
    asked: dict[str, Any] = {}
    for url in links:
        if _name_in(url):
            continue
        fresh, details = lookup.known(url)
        why = "" if fresh else lookup.refusal(url)
        if why:
            _log("name not looked up", host=_host(url), why=why)
        asked[url] = details if fresh or why else lookup.ask(url)
    found: list[Found] = []
    for url in links:
        details = asked.get(url)
        if hasattr(details, "result"):
            try:
                details = details.result(timeout=max(0.0, deadline - time.monotonic()))
            except LookupTimeout:
                _log("name lookup took too long", "WARN", host=_host(url), seconds=NAME_SECONDS)
                details = None
        single = details if details and details["files"] == 1 else None  # a folder's name says nothing about one part
        found.append((url, _name_in(url) or (single["name"] if single else ""), single["size"] if single else None))
    return found


def _numbering(names: list[str]) -> tuple[str, list[int], str]:
    """(archive name, each file's part number, "") when these are all parts of one archive, else ("", [], why not)."""
    if not all(names):
        return "", [], "a file could not be named"
    infos = [MultiPartDetector.detect(name) for name in names]
    first = next((info for info in infos if info), None)
    if first is None:
        return "", [], "the names have no part numbers"
    base, ending = first.base_name.lower(), _UNNUMBERED.get(first.format_type, "")
    numbers = []
    for name, info in zip(names, infos):
        if info and (info.base_name.lower(), info.format_type) == (base, first.format_type):
            numbers.append(info.part_number)
        elif ending and name.lower() == base + ending:
            numbers.append(1 if ending == ".rar" else len(names))
        else:
            return "", [], "the files belong to different archives"
    if sorted(numbers) != list(range(1, len(names) + 1)):
        return "", [], "parts are missing or listed twice"
    if ending == ".zip" and not any(name.lower() == base + ending for name in names):
        return "", [], "parts are missing or listed twice"
    return first.base_name, numbers, ""


def parts_behind(plugins: Any, result: dict[str, Any]) -> list[MatrixElement]:
    """What a follow found, when that is more than one file; [] when it is one. Parts of one archive carry package fields."""
    links = list(result.get("links") or [])
    chosen = str(result.get("final_url") or "")
    if len(links) < 2 or result.get("direct_url") or result.get("captcha"):
        return []
    if chosen not in links:
        links.insert(0, chosen)
    found = _named(plugins, links)
    if found[0][1] and len({(name.lower(), size) for _, name, size in found}) == 1:
        _log("the same file several times", links=len(links))
        return []
    base, numbers, why = _numbering([name for _, name, _ in found])
    from .explore_orchestrator import _format_size
    items = [MatrixElement(id=f"part:{index}", tag="a", text=name, target_url=url, host=_host(chosen), score=0,
                           category="candidate", filename_hint=name, size_hint=_format_size(size),
                           file_kind="archives" if base else classify_file(filename=name).category if name else "other")
             for index, (url, name, size) in enumerate(found, 1)]
    if base:
        for item, number in zip(items, numbers):
            item.is_multipart, item.multipart_base, item.multipart_part = True, base, number
        apply_multipart_grouping(items, boost_score=False)
        items.sort(key=lambda item: item.multipart_part)
    _log("package" if base else "separate files", host=_host(chosen), links=len(links), why=why)
    return items


def with_parts(plugins: Any, result: dict[str, Any]) -> dict[str, Any]:
    """The follow result with `parts` when it leads to more than one file; otherwise the same result."""
    items = parts_behind(plugins, result)
    return {**result, "parts": [item.to_dict() for item in items]} if items else result


async def add_others(service: Any, task: Any, page: str, result: dict[str, Any]) -> str:
    """Make a download whose page offers a whole package its part, and add the others. Returns why it must stop, or ""."""
    import asyncio
    if service._task_multipart_info(task)[0]:
        return ""  # already a part: this is a repeat, or Explore added all of them
    items = await asyncio.to_thread(parts_behind, service.plugins, result)
    if not items:
        return ""
    if not items[0].is_multipart:
        return f"it offers {len(items)} links that are not the complete parts of one file"
    own = next(item for item in items if item.target_url == result["final_url"])
    package, key = own.package_name, f"{own.mirror_host}:{own.package_name.lower()}"
    marks = {"package_name": package, "package_kind": "archive", "mirror_host": own.mirror_host}
    shared = {k: v for k, v in (task.browser_context or {}).items() if k not in {"page_checks", "name_source", "release_name"}}
    folder = Path(task.destination)
    if not task.completed_bytes and not task.folder_path and service._package_subfolder_enabled([task]) \
            and not service._already_in_package_folder(folder, package):
        folder = folder / service._package_folder_name(package)
        folder.mkdir(parents=True, exist_ok=True)
        task.destination = task.folder_path = str(folder)
    task.package_key, task.package_part_number, task.package_part_count = key, own.multipart_part, len(items)
    task.display_name = own.filename_hint
    # Its size may soon be a copy of another part's, so say that its own address is a page (EngineService._is_shortlink_part).
    task.browser_context = {**{k: v for k, v in (task.browser_context or {}).items() if k != "name_source"}, **marks, "behind_page": True}
    service.store.save(task)
    service.events.emit("TaskUpdated", task.id, task.to_dict())
    for item in items:
        if item is own:
            continue
        try:
            added = service.dispatch("add_task", {
                "url": item.target_url, "destination": str(folder), "folder_path": task.folder_path, "subfolder_applied": True,
                "display_name": item.filename_hint, "package_key": key, "package_part_number": item.multipart_part,
                "package_part_count": len(items), "browser_context": {**shared, **marks}, "referrer": page,
                "route_profile_id": task.route_profile_id, "queue_id": task.queue_id, "priority": task.priority,
                "password_ref": task.password_ref, "duplicate_strategy": "skip",
                "idempotency_key": f"followed:{task.id}:{item.multipart_part}"})
            if added.get("duplicate"):
                service._log_task(task, "info", "multipart", f"Part {item.multipart_part} was already in Downloads and stays where it is",
                                  {"part": item.multipart_part, **added["duplicate"]})
        except Exception as exc:
            service._log_task(task, "warn", "multipart", f"Part {item.multipart_part} could not be added: {exc}",
                              {"part": item.multipart_part, "url": item.target_url})
    service._log_task(task, "info", "multipart", f"The page offers {len(items)} parts of {package}; all were added as one package",
                      {"package_key": key, "own_part": own.multipart_part})
    return ""
