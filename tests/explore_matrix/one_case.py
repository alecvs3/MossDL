"""Run one case in its own process. Usage: one_case.py <case.json> <result.json>."""
from __future__ import annotations

import json
import os
import sys
import tempfile
import time
import traceback
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from tests.explore_matrix import case_env  # noqa: E402

BUG_TYPES = (TypeError, AttributeError, KeyError, IndexError, NameError, UnboundLocalError, AssertionError)


def run_case(case: dict, seed: int, tmp: Path) -> dict:
    case_env.prepare_environment(tmp)
    from tests.explore_matrix import judge, proxies, user
    from tests.explore_matrix.plugin_stub import write_plugin
    from tests.explore_matrix.site import SESSION, Site

    if case["plugin"] != "none":
        os.environ["TRANSFER_PLUGIN_DIRS"] = str(write_plugin(tmp / "plugins", case["plugin"]))
    case_env.block_internet()
    site = Site(case["page"], case["gate"], seed)
    proxy, profile, seen_by_proxy = proxies.start(case["connection"])
    case_env.select_browser(case["browser"])
    picker = case_env.watch_picker(case["model"] == "crashing")
    service = case_env.make_service(tmp, case)
    record = {"tiers": [], "top": [], "stage_errors": {}}
    started_flow = False
    destination = tmp / "downloads"
    destination.mkdir()
    try:
        if profile:
            service.dispatch("save_route_profile", profile)
            service.dispatch("ui_settings_update", {"settings": {"routes": {"activeLocation": "matrix-route"}}})
        auth = None
        if case["signin"] == "saved":
            auth = {"cookies": f"session={SESSION}", "save_for_domain": True, "use_saved": True}
        stop, task = None, None
        started_flow = True
        try:
            link = user.explore_to_link(service, site.entry, case, record, auth)
            site.drop_armed = True
            task = user.download(service, link, str(destination), record)
        except user.Stop as exc:
            stop = exc
        files = judge.saved_files(destination, site.manifest)
        outcome, cause = judge.judge(case, stop, task, files, site.file_log, record, picker[0])
        record.update({
            "outcome": outcome, "cause": cause[:300], "expected": judge.expected(case), "files": files,
            "gate_reported": stop.gate_type if stop else None,
            "chance": (record.get("pick") or {}).get("chance"),
            "kept_before_gate": stop.kept if stop and stop.kind == "gate" else None,
        })
        if stop is not None and stop.kind == "gate" and case["gate"] in ("captcha", "login", "blocked"):
            record["mirror_probe"] = _mirror_probe(service, site)
        if case["gate"] == "captcha" and stop is not None and stop.kind == "gate":
            record["after_user_solve"] = _after_user_solve(service, site, case, seed, tmp, record)
        return record
    except Exception as exc:
        exc.record = record
        # Setup failures are the harness's fault and must not be blamed on the app.
        exc.harness_setup = not started_flow
        raise
    finally:
        record.update({
            "picker_calls": picker[0],
            "pages": site.page_log[:30], "file_requests": site.file_log[:20], "ad_hits": site.ad_hits,
            "plugin_api_hits": site.api_hits, "site_requests": site.requests,
            "proxy_seen": seen_by_proxy() if proxy else None,
            "blocked_connects": sorted(set(case_env.blocked_connects))[:10],
        })
        try:
            service.close()
        finally:
            site.close()
            if proxy:
                proxy.close()


def _mirror_probe(service, site) -> dict:
    """Explore the same gate again with a real mirror link beside it."""
    from tests.explore_matrix import pages

    site.preview_mirror = True
    try:
        response = service.dispatch("crawl_page_matrix", {"url": site.origin + pages.content_path(site.page)})
        return {"gate_type": response.get("gate_type"),
                "kept": [e.get("text", "")[:40] for e in response.get("elements") or []]}
    except Exception as exc:
        return {"error": f"{type(exc).__name__}: {exc}"[:200]}
    finally:
        site.preview_mirror = False


def _after_user_solve(service, site, case, seed, tmp, record) -> str:
    """The human clears the CAPTCHA, then presses the UI's retry."""
    from tests.explore_matrix import judge, user

    site.user_solved = True
    second = {"tiers": [], "top": [], "stage_errors": {}}
    destination = tmp / "downloads-after"
    destination.mkdir()
    try:
        link = user.explore_to_link(service, site.entry, case, second, {"use_saved": True}, headless=True)
        site.drop_armed = True
        user.download(service, link, str(destination), second, timeout=20)
        files = judge.saved_files(destination, site.manifest)
        good = any(f["matches"] == "Widget-2.4.0-win-x64.exe" for f in files)
        record["after_user_solve_detail"] = {"task": second.get("task"), "files": files, "top": second["top"]}
        return "right_file" if good else ("wrong_file" if files else "no_file")
    except user.Stop as exc:
        return f"stopped:{exc.kind}:{exc.gate_type or ''} {exc.detail}"[:200]
    except Exception as exc:
        return f"error:{type(exc).__name__}: {exc}"[:200]


def main() -> int:
    spec = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
    out = Path(sys.argv[2])
    started = time.monotonic()
    tmp = Path(tempfile.mkdtemp(prefix="case-", dir=spec["tmp"]))
    try:
        record = run_case(spec["case"], spec["seed"], tmp)
    except Exception as exc:
        frames = traceback.extract_tb(exc.__traceback__)
        engine = [f for f in frames if "engine" in Path(f.filename).parts] or frames
        where = f"{Path(engine[-1].filename).name}:{engine[-1].lineno}"
        # A raised engine error is what the UI would show; a programming error is a crash.
        outcome = "crash" if isinstance(exc, BUG_TYPES) else "stopped_wrongly"
        if getattr(exc, "harness_setup", False):
            outcome = "harness_error"
        record = {**getattr(exc, "record", {}), "outcome": outcome, "cause": f"{type(exc).__name__} at {where}: {exc}"[:300],
                  "traceback": traceback.format_exc()[-3000:]}
    record["seconds"] = round(time.monotonic() - started, 2)
    out.write_text(json.dumps(record, default=str), encoding="utf-8")
    sys.stdout.flush()
    os._exit(0)  # daemon actor threads must not hold the case process open


if __name__ == "__main__":
    main()
