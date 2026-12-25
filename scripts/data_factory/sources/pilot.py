"""Bounded public metadata pilot. Reads cached inputs unless --fetch is supplied."""
from __future__ import annotations

import argparse
import hashlib
import json
import time
from collections import Counter
from pathlib import Path
from urllib.request import build_opener, HTTPRedirectHandler, Request

from scripts.data_factory import DEFAULT_FACTORY_DIR
from .publisher import DIRECTORY, PROJECTS, build_tasks, directory, releases_for


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise ValueError("unexpected_redirect")


def _digest(raw):
    return hashlib.sha256(raw).hexdigest()


def _inputs():
    yield "directory", DIRECTORY
    for project, versions in PROJECTS.items():
        yield project, f"https://pypi.org/simple/{project}/"
        for version in versions:
            yield project + "-" + version, f"https://pypi.org/pypi/{project}/{version}/json"


def fetch(root):
    cache = root / "objects"
    cache.mkdir(parents=True, exist_ok=True)
    manifest = {}
    client = build_opener(_NoRedirect)
    for name, url in _inputs():
        request = Request(url, headers={"User-Agent": "MossDL-Research/1.0 (metadata pilot)"})
        if "/simple/" in url:
            request.add_header("Accept", "application/vnd.pypi.simple.v1+json")
        with client.open(request, timeout=15) as response:
            raw = response.read(8_000_001)
        if len(raw) > 8_000_000:
            raise ValueError("source_too_large")
        if name != "directory":
            json.loads(raw)
        digest = _digest(raw)
        obj = cache / digest
        if not obj.exists():
            with obj.open("xb") as handle:
                handle.write(raw)
        manifest[name] = {"url": url, "digest": digest}
        time.sleep(0.15)  # Pace fixed metadata requests.
    raw = json.dumps(manifest, sort_keys=True, indent=2).encode()
    revision = _digest(raw)
    (root / (revision + ".json")).write_bytes(raw)
    (root / "latest").write_text(revision, encoding="ascii")
    return revision


def generate(root: Path, revision: str):
    if len(revision) != 64 or not all(c in "0123456789abcdef" for c in revision):
        raise ValueError("invalid_revision")
    raw = (root / (revision + ".json")).read_bytes()
    if _digest(raw) != revision:
        raise ValueError("changed_manifest")
    manifest = json.loads(raw)
    sources = {}
    for name, url in _inputs():
        entry = manifest[name]
        digest = entry["digest"]
        if entry["url"] != url or len(digest) != 64 or not all(c in "0123456789abcdef" for c in digest):
            raise ValueError("bad_source")
        blob = (root / "objects" / digest).read_bytes()
        if _digest(blob) != digest:
            raise ValueError("changed_input")
        sources[name] = blob.decode("utf-8") if name == "directory" else json.loads(blob)

    leads = directory(sources["directory"])
    issues, records, requests, keys = [], [], [], {}
    counts = Counter()
    for project, versions in PROJECTS.items():
        for version in versions:
            release = sources[project + "-" + version]
            counts["yanked"] += sum(bool(x["yanked"]) for x in release["urls"])
            try:
                record = releases_for(project, version, leads.get(project, []), release, sources[project])
            except ValueError as exc:
                issues.append({"project": project, "version": version, "reason": str(exc)})
                continue
            records.append({"project": project, "version": version, "sources": record["sources"],
                            "options": [x["name"] for x in record["choices"]]})
            counts["accepted_files"] += len(record["choices"])
            for goal, key in build_tasks(record):
                if key is None:
                    issues.append({**goal, "reason": "no_unique_eligible_asset"})
                else:
                    task_id = _digest(json.dumps(goal, sort_keys=True).encode())[:20]
                    keys[task_id] = key
                    requests.append({"id": task_id, "goal": goal})
    report = {"revision": revision, "partition": "development_only", "projects_screened": len(PROJECTS),
              "directory_matches": len(leads), "accepted_releases": len(records), **counts,
              "selection_tasks": len(requests), "verified_deliveries": 0, "issues": issues}
    output = root / "datasets" / revision
    output.mkdir(exist_ok=True, parents=True)
    for name, value in (("report", report), ("catalog", records), ("requests", requests),
                        ("verifier_only", keys)):
        (output / (name + ".json")).write_text(json.dumps(value, indent=2, sort_keys=True), encoding="utf-8")
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=DEFAULT_FACTORY_DIR / "publisher")
    source = parser.add_mutually_exclusive_group()
    source.add_argument("--fetch", action="store_true")
    source.add_argument("--revision")
    args = parser.parse_args()
    revision = fetch(args.root) if args.fetch else args.revision or (args.root / "latest").read_text().strip()
    print(json.dumps(generate(args.root, revision), indent=2))


if __name__ == "__main__":
    main()
