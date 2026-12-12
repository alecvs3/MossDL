"""Replay captured starts and probe Explore's first ranked GET route without queueing.

Run from the repository root with python -m benchmark.harness.explore_routes DIRECTORY.
DIRECTORY contains manifest.json (url, final_url, status, ms) and HOST.html snapshots.
Prints JSON lines. Reuses responses between the baseline and candidate per site.
"""
import argparse
import json
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.parse import unquote, urlsplit
from urllib.request import Request

from engine import route_http
from engine.button_follower import is_file_response
from engine.explore_orchestrator import _parse_html, rank_page_links
from engine.reliability import has_html_prefix


def discover(body, url, contextual):
    html = body.decode("utf-8", errors="replace")
    page = _parse_html(html, url)
    rows, _ = rank_page_links(page, html, url, contextual=contextual)
    return next((r for r in rows if r.category == "high_utility" and not r.is_chrome and
                 r.method == "GET" and r.target_url.startswith(("https://", "http://"))), None), len(rows)


def fetch(url, timeout):
    with route_http.urlopen(Request(url, headers={"User-Agent": "MossDL Explore benchmark",
                                                 "Range": "bytes=0-524287"}), timeout=timeout) as response:
        headers = {k.lower(): v for k, v in response.headers.items()}
        prefix = response.read(512)
        final = response.geturl()
        mime = headers.get("content-type", "").split(";")[0].strip()
        html = has_html_prefix(prefix) or mime in {"text/html", "application/xhtml+xml"}
        if html:
            return final, prefix + response.read(524288 - len(prefix)), "", mime
        name = is_file_response(headers) or unquote(urlsplit(final).path.rsplit("/", 1)[-1])
        return final, None, name[:150], mime


def run(start, directory):
    host = urlsplit(start["url"]).hostname
    path = directory / f"{host}.html"
    record = {"host": host, "status": start.get("status"), "fetch_ms": start["ms"]}
    if not path.is_file():
        return record
    cache = {}
    for mode in ("baseline", "candidate"):
        began = time.monotonic()
        url, body = start["final_url"], path.read_bytes()
        visited = set()
        result = {"hosts": [], "stop": "hop budget"}
        for _ in range(8):
            try:
                row, count = discover(body, url, mode == "candidate")
                if not visited:
                    result["rows"] = count
                    result["first"] = row.text[:100] if row else ""
                if row is None:
                    result["stop"] = "no high-utility GET"
                    break
                target = row.target_url
                if target in visited:
                    result["stop"] = "cycle"
                    break
                visited.add(target)
                result["hosts"].append(urlsplit(target).hostname)
                remaining = 30 - (time.monotonic() - began)
                if remaining <= 0:
                    result["stop"] = "time budget"
                    break
                if target not in cache:
                    cache[target] = fetch(target, min(8, remaining))
                url, body, name, mime = cache[target]
                if body is None:
                    result.update(stop="non-HTML response", filename=name, mime=mime)
                    break
            except (OSError, ValueError, RuntimeError) as exc:
                result["stop"] = f"{type(exc).__name__} {getattr(exc, 'code', '')}".strip()
                break
        result["ms"] = round((time.monotonic() - began) * 1000)
        record[mode] = result
    return record


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    directory = parser.parse_args().directory
    starts = json.loads((directory / "manifest.json").read_text(encoding="utf-8"))
    with ThreadPoolExecutor(max_workers=3) as pool:
        for record in pool.map(lambda start: run(start, directory), starts):
            print(json.dumps(record), flush=True)
