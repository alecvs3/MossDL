"""Walk one marked journey through the real engine once and print what happened as JSON.

  python journey.py CASE.json OUT.json --engine ROOT --data DIR

`prove.py` starts this in a fresh process with an empty data folder. The steps are the calls the app's window makes:
open a page in Explore, follow one of its links, add a link to Downloads.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import sys
import time
import traceback
import urllib.parse
from pathlib import Path
from typing import Any

ENDED = {"needs_user", "failed", "completed", "canceled", "paused"}
MAGIC = {b"PK": "zip", b"Rar!": "rar", b"7z\xbc\xaf": "7z", b"fLaC": "flac", b"ID3": "mp3", b"\xff\xfb": "mp3",
         b"MZ": "exe", b"%PDF": "pdf", b"OggS": "ogg", b"\x1f\x8b": "gz", b"\xd0\xcf\x11\xe0": "msi"}
ARCHIVES = {"zip", "rar", "7z", "tar", "gz"}
SAME = {"msi": "exe", "cbz": "zip", "apk": "zip", "jar": "zip", "epub": "zip"}


def _hit(pattern: str, *values: Any) -> bool:
    return any(re.search(pattern, form, re.I) for value in values for form in (str(value or ""), urllib.parse.unquote(str(value or ""))))


def _on_link(pattern: str, row: dict[str, Any]) -> bool:
    """A pattern may name a row together with its size: "720p.* \\| 1.04 GB"."""
    return _hit(pattern, row["url"], row["text"], f"{row['text']} | {row.get('size') or ''}")


def look(head: bytes, name: str) -> tuple[str, str]:
    """What the first bytes are, and what is wrong with them for a file of this name."""
    kind = "tar" if head[257:262] == b"ustar" else next((kind for magic, kind in MAGIC.items() if head.startswith(magic)), "")
    wanted = name.rsplit(".", 1)[-1].lower() if "." in name else ""
    if kind in ARCHIVES and wanted in ARCHIVES:
        return kind, ""  # sites misname archives, and the app opens them by content
    if not head:
        return kind, "it is empty"
    if re.match(rb"\s*(<!doctype html|<html|<head|<script)", head, re.I):
        return kind, "it is a web page instead of a file"
    if wanted in {"tar", *MAGIC.values(), *SAME} and kind not in (wanted, SAME.get(wanted)):
        return kind, f"the first bytes are not a .{wanted} file"
    return kind, ""


class Journey:
    def __init__(self, data: Path, tape: Any):
        from engine.service import EngineService
        self.tape, self.data = tape, data
        self.engine = EngineService(data)
        settings = self.engine.store.get_setting("ui_settings", {}) or {}
        settings["network"] = {**settings.get("network", {}), "adblockFullLists": False}
        settings["captcha"] = {**settings.get("captcha", {}), "captchaAcknowledged": True, "captchaMaster": True, "captchaAutoSolve": True}
        self.settings = settings
        self.engine.store.set_setting("ui_settings", settings)
        self.page: dict[str, Any] = {}
        self.page_url = self.source_url = ""
        self.handed: dict[str, dict[str, Any]] = {}
        self.said: list[str] = []
        self.telemetry_flags: list[str] = []
        from engine.telemetry import telemetry_bus
        telemetry_bus.add_listener(self._hear)

    def _hear(self, event: Any) -> None:
        """What the engine reported, shown when a step goes wrong."""
        msg = str(getattr(event, "message", "") or "")
        if event.level in {"WARN", "ERROR", "FATAL"} or "captcha" in str(event.subsystem) or "SOLVER" in msg:
            self.said.append(f"{event.level} {msg}"[:220])
        if "[CLEARANCE_NOT_REUSED]" in msg and "user_agent_mismatch" in msg:
            self.telemetry_flags.append(msg[:180])
        elif "[STALL DETECTED]" in msg and "hoster_wait_timer" in str(getattr(event, "context", "") or ""):
            self.telemetry_flags.append(msg[:180])

    # -- steps -----------------------------------------------------------------------------------------------------
    def explore(self, url: str, source: str = "") -> dict[str, Any]:
        self.page = self.engine.crawl_page_matrix(url, source_url=source)
        self.page_url, self.source_url = str(self.page.get("url") or url), source
        links = [{"text": " ".join(str(e.get("text") or "").split())[:120], "url": e.get("target_url") or "", "score": e.get("score"),
                  "size": e.get("size_hint") or "",
                  "shown": e.get("category") == "high_utility" and not e.get("is_chrome"), "best": bool(e.get("is_best")),
                  "followable": e.get("followable", True)} for e in self.page.get("elements") or []]
        return {"url": self.page_url, "outcome": self.page.get("outcome"), "gate": self.page.get("gate_type"),
                "ended": self.page.get("terminal_reason"), "links": links}

    def follow(self, pattern: str) -> dict[str, Any]:
        """The same choice of path as `follow` in useExploreData.ts."""
        element = self._offered(pattern)
        target = element.get("target_url") or ""
        if not element.get("followable", True):
            raise LookupError(f"the app does not let this link be followed: {element.get('unfollowable_reason')}")
        if element.get("is_shortlink") or element.get("method") == "POST":
            found = self.engine.dispatch("shortlink_resolve", {"url": target, "method": element.get("method") or "GET",
                                                               "form_data": element.get("form_data"), "explore": True,
                                                               "source_url": self.page_url})
            final = found.get("final_url") or ""
            if final and (final != target or element.get("method") == "POST") and not any(found.get(key) for key in ("direct_url", "filename", "captcha", "error")):
                return self.explore(final, target)
            return self._arrived(found, "resolver")
        if element.get("tag") == "button" or not target:
            start = self.page_url
            hint = {"text": element.get("text") or "", "tag": element.get("tag"),
                    **({"link_key": element["form_data"]["link_key"]} if (element.get("form_data") or {}).get("link_key") else {}),
                    **({"element_id": element["element_id"]} if element.get("element_id") else {}),
                    **({"classes": element["element_classes"]} if element.get("element_classes") else {})}
            declared = element.get("multipart_format") == "declared_text_link"
            return self._arrived(self.engine.dispatch("follow_download", {"url": target if declared else start,
                                                                          "source_url": start if declared else self.source_url,
                                                                          **({} if declared else {"button_hint": hint})}), "browser")
        return self.explore(target, self.page_url)

    def _arrived(self, found: dict[str, Any], via: str) -> dict[str, Any]:
        """Where a click or a resolved link ended. What it found can be added by the next step."""
        final = found.get("direct_url") or found.get("final_url") or ""
        name = found.get("filename") or ""
        self.page = {"elements": [{"text": name, "target_url": final, "category": "high_utility"}] if final else []}
        gate = "captcha" if found.get("captcha") else found.get("outcome") or "gated" if found.get("gated") else None
        return {"url": final, "via": via, "outcome": "direct_file" if found.get("direct_url") else "resolved", "gate": gate,
                "name": name, "ended": found.get("error"), "links": []}

    def add(self, pattern: str = "", url: str = "", solve: bool = False) -> dict[str, Any]:
        """Add to Downloads and wait until it stops, or until the file itself starts coming."""
        # Nobody watches a journey, so a download that asks for a CAPTCHA stops there unless the step says "solve".
        self.settings["captcha"]["captchaAutoSolve"] = solve
        self.engine.store.set_setting("captcha_ui_preferences", dict(self.settings["captcha"]))
        self.engine.store.set_setting("ui_settings", self.settings)
        self.engine._ui_settings(force_reload=True)
        url = url or self._offered(pattern)["target_url"]
        whole = os.environ.get("MOSSDL_PROOF_WHOLE_FILE") == "1"
        seconds = (380 if solve else 150) + (1000 if whole else 0)
        if not whole:
            self._stop_at_transfer()
        folder = self.data / "downloads"
        folder.mkdir(exist_ok=True)
        task_id = str(self.engine.dispatch("add_task", {"url": url, "destination": str(folder), "folder_path": str(folder),
                                                        "referrer": self.page_url or None})["id"])
        self.engine.dispatch("resume_engine")
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline and task_id not in self.handed:
            task = self.engine.store.get(task_id)
            if task and task.state in ENDED:
                # Until the solver is done with it, a CAPTCHA is a stop along the way.
                if not (solve and task.state == "needs_user" and self._still_solving(task)):
                    break
            if task and (task.user_challenge or {}).get("free_limit_until"):
                task.error = "waiting for the host's free limit to end"
                break
            time.sleep(0.1)
        else:
            task = self.engine.store.get(task_id)
        file = self.handed.get(task_id)
        if whole and task.state == "completed":
            # Unpacking starts after the download completes, and works in a staging folder until it is done.
            time.sleep(2)
            while time.monotonic() < deadline and any(folder.glob(".transfer-archive-staging-*")):
                time.sleep(0.5)
            file = self._on_disk(folder)
        return {"url": url, "end": "file" if file else task.state, "provider": task.provider, "file": file,
                "action": None if file else task.user_action, "reason": None if file else task.error or task.paused_reason, "name": task.display_name}

    def _still_solving(self, task: Any) -> bool:
        asked = task.user_challenge or {}
        challenge = self.engine.captcha.get_challenge(asked.get("challenge_id") or asked.get("id") or "")
        return challenge is not None and challenge.params.get("coordinator_state") != "manual_required"

    # -- helpers ---------------------------------------------------------------------------------------------------
    def _offered(self, pattern: str) -> dict[str, Any]:
        rows = [e for e in self.page.get("elements") or [] if _hit(pattern, e.get("target_url"), e.get("text"))]
        if not rows:
            raise LookupError(f"no link matching {pattern!r} was offered")
        return next((e for e in rows if e.get("category") == "high_utility"), rows[0])

    def _stop_at_transfer(self) -> None:
        """Take over where the site is done and the transfer begins: check what the server really sends, then hold."""
        async def handover(task: Any, item: Any, *_: Any, **__: Any) -> None:
            self.handed[task.id] = await asyncio.to_thread(self._first_bytes, item)
            await asyncio.Event().wait()
        self.engine._transfer_with_fallback = handover

    @staticmethod
    def _on_disk(folder: Path) -> dict[str, Any]:
        """What a finished download left, after the app unpacked it if it does that."""
        rows, problems = [], []
        for path in sorted(p for p in folder.rglob("*") if p.is_file()):
            with open(path, "rb") as file:
                kind, problem = look(file.read(4096), path.name)
            rows.append(f"{path.relative_to(folder).as_posix()} ({kind or 'unknown type'}, {path.stat().st_size:,} bytes)")
            if path.suffix.lower() in {".part", ".tmp"} or ".transfer-archive-staging-" in str(path.relative_to(folder)):
                problem = "it is an unfinished leftover"
            if problem:
                problems.append(f"{path.name}: {problem}")
        problems = problems if rows else ["nothing was saved"]
        return {"saved": rows, "ok": not problems, **({"problem": "; ".join(problems)} if problems else {})}

    def _first_bytes(self, item: Any) -> dict[str, Any]:
        from engine import http_client
        url, name = item.direct_url or item.source_url, item.display_name or ""
        found = {"host": urllib.parse.urlsplit(url).hostname, "name": name, "ok": False}
        try:
            ranged = {} if (item.metadata or {}).get("whole_file_only") else {"Range": "bytes=0-65535"}
            answer = http_client.request("GET", url, headers={**(getattr(item, "headers", None) or {}), **ranged},
                                         stream=True, timeout=40)
            head = b""
            for chunk in answer.iter_content():
                head += chunk
                if len(head) >= 4096:
                    break
            answer.close()
        except Exception as exc:
            return {**found, "problem": f"{type(exc).__name__}: {exc}"[:300]}
        kind, problem = look(head, name)
        if answer.status not in (200, 206):
            problem = f"the server answered {answer.status}"
        return {**found, "status": answer.status, "type": kind, "ok": not problem, **({"problem": problem} if problem else {})}


def judge(want: dict[str, Any], got: dict[str, Any]) -> list[str]:
    """Every way this step's result differs from what the case expects."""
    bad: list[str] = []
    links = got.get("links") or []
    shown = [row for row in links if row["shown"]]
    for key in ("outcome", "gate", "end", "provider", "action"):
        if key in want and got.get(key) != want[key]:
            bad.append(f"{key} is {got.get(key)!r}, expected {want[key]!r}")
    for key in ("url", "reason", "ended", "name"):
        if key in want and not _hit(want[key], got.get(key)):
            bad.append(f"{key} is {got.get(key)!r}, expected something like {want[key]!r}")
    for pattern in want.get("shown", []):
        if not any(_on_link(pattern, row) for row in shown):
            bad.append(f"no download shown matching {pattern!r}")
    for pattern in want.get("hidden", []):
        bad += [f"shows {row['text']!r} {row['url'][:120]}, which should not be a download" for row in shown if _on_link(pattern, row)]
    if "first" in want and not (shown and _on_link(want["first"], shown[0])):
        bad.append(f"first download is {(shown[0]['text'], shown[0]['url'][:120]) if shown else None}, expected {want['first']!r}")
    if want.get("end") == "file" and got.get("file") and not got["file"]["ok"]:
        bad.append(f"the file is not usable: {got['file'].get('problem')}")
    if want.get("strict_telemetry") and got.get("telemetry_flags"):
        bad.append(f"telemetry invariant violation(s): {got['telemetry_flags'][:3]}")
    return bad


def walk(case: dict[str, Any], data: Path, tape: Any) -> list[dict[str, Any]]:
    done: list[dict[str, Any]] = []
    journey = Journey(data, tape)
    for number, step in enumerate(case["steps"], 1):
        action = next(name for name in ("explore", "follow", "add", "add_url") if name in step)
        began = time.monotonic()
        row: dict[str, Any] = {"step": number, "do": f"{action} {step[action]}"}
        try:
            before_flags = len(journey.telemetry_flags)
            got = {"explore": journey.explore, "follow": journey.follow,
                   "add": lambda link: journey.add(link, solve=bool(step.get("solve"))),
                   "add_url": lambda url: journey.add(url=url, solve=bool(step.get("solve")))}[action](step[action])
            new_flags = journey.telemetry_flags[before_flags:]
            if new_flags:
                got["telemetry_flags"] = new_flags
            row.update(got=got, bad=judge(step.get("expect", {}), got))
        except Exception as exc:
            row.update(bad=[f"{type(exc).__name__}: {exc}"], trace=traceback.format_exc()[-1500:])
        row["seconds"] = round(time.monotonic() - began, 1)
        done.append(row)
        if row["bad"]:
            row["trace"] = row.get("trace") or "\n".join(journey.said[-14:])
            break  # later steps start from this one's page
    return done


def main() -> None:
    parser = argparse.ArgumentParser()
    for name in ("case", "out", "--engine", "--data"):
        parser.add_argument(name, type=Path, **({"required": True} if name.startswith("--") else {}))
    args = parser.parse_args()
    here = Path(__file__).resolve().parent
    sys.path[0] = str(args.engine)
    sys.path.append(str(here))
    os.environ["MOSSDL_PROOF_ENGINE"] = str(args.engine)
    import tape as taping
    tape = taping.install_from_env()
    from engine import plugins
    plugins.plugin_worker_command = lambda folder: [sys.executable, str(here / "worker.py"), "--plugin-dir", str(folder)]
    taping.tap_browser(tape)
    steps = walk(json.loads(args.case.read_text(encoding="utf-8")), args.data, tape)
    args.out.write_text(json.dumps(steps, ensure_ascii=False, default=str), encoding="utf-8")
    from engine import browser_solver
    if getattr(browser_solver.solver_daemon, "_actor_thread", None) is not None:
        browser_solver.solver_daemon.close()
    from engine.rust_session import session
    getattr(session(), "close", lambda: None)()
    sys.stdout.flush()
    os._exit(0)  # held transfers and idle workers must not keep a finished journey open


if __name__ == "__main__":
    main()
