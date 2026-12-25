"""Join contextual directory leads with versioned release records and index entries."""
from __future__ import annotations

import re
from collections import defaultdict
from urllib.parse import urlsplit

DIRECTORY = "https://raw.githubusercontent.com/vinta/awesome-python/master/README.md"
# Fixed, bounded pilot. No URL from the directory is fetched.
PROJECTS = {
    "requests": ("2.32.4", "2.32.5"),
    "httpx": ("0.27.2", "0.28.1"),
    "flask": ("3.1.1", "3.1.2"),
    "click": ("8.2.1", "8.3.0"),
    "rich": ("14.0.0", "14.1.0"),
    "pillow": ("11.2.1", "11.3.0"),
}
_ENTRY = re.compile(r"^\s*[-*] \[([^\]]+)\]\((https://github\.com/[^)]+)\)")
_SHA = re.compile(r"[0-9a-f]{64}")


def repository(url):
    if not isinstance(url, str):
        return None
    parts = urlsplit(url)
    if parts.scheme != "https" or parts.netloc.lower() != "github.com":
        return None
    path = parts.path.strip("/").lower().removesuffix(".git")
    if re.fullmatch(r"[\w.-]+/[\w.-]+", path, re.ASCII):
        return path
    return None


def directory(text):
    category = None
    leads = defaultdict(list)
    for line_no, line in enumerate(text.splitlines(), 1):
        if line.startswith("### "):
            category = line[4:].strip()
        elif line.startswith(("# ", "## ")):
            category = None
        elif category and (match := _ENTRY.match(line)):
            project = match[1].casefold()
            if project in PROJECTS and (repo := repository(match[2])):
                leads[project].append({"category": category, "repo": repo, "line": line_no})
    return dict(leads)


def releases_for(project, version, leads, release, index):
    """Cross-check two metadata surfaces of one registry. No byte verification."""
    info = release["info"]
    if (info["name"].lower() != project or info["version"] != version
            or index["name"].lower() != project):
        raise ValueError("wrong_project_or_version")
    repos = {repository(url) for url in (info.get("project_urls") or {}).values()}
    matches = [lead for lead in leads if lead["repo"] in repos]
    if not matches or len({lead["repo"] for lead in matches}) != 1:
        raise ValueError("unresolved_repository")
    by_name = defaultdict(list)
    for item in index["files"]:
        by_name[item["filename"]].append(item)
    choices = []
    for asset in release["urls"]:
        if asset["yanked"] is not False:
            continue  # yanked count is reported by the caller
        name, digest = asset["filename"], asset["digests"]["sha256"]
        if (not re.fullmatch(r"[a-zA-Z0-9_.+-]{1,200}", name)
                or not name.lower().startswith(f"{project}-{version}-")
                and name.lower() != f"{project}-{version}.tar.gz"):
            raise ValueError("inconsistent_filename")
        found = by_name.get(name, [])
        if len(found) != 1:
            raise ValueError("index_missing_or_ambiguous")
        other = found[0]
        if (not _SHA.fullmatch(digest) or other["hashes"].get("sha256") != digest
                or other["yanked"] is not False or other.get("size") != asset["size"]
                or not isinstance(asset["size"], int) or asset["size"] <= 0):
            raise ValueError("index_disagreement")
        kind = asset["packagetype"]
        if (kind, name.endswith(".whl"), name.endswith(".tar.gz")) not in {
            ("bdist_wheel", True, False), ("sdist", False, True)
        }:
            raise ValueError("unknown_distribution")
        choices.append({"name": name, "size": asset["size"], "kind": kind, "sha256": digest})
    if len({c["name"] for c in choices}) != len(choices):
        raise ValueError("duplicate_release_asset")
    return {"project": project, "version": version, "sources": matches, "choices": choices}


def build_tasks(record):
    project = record["project"]
    requests = [("sdist", "source", None)]
    if project == "pillow":
        requests.extend([("bdist_wheel", "wheel", f"cp312-cp312-{arch}")
                         for arch in ("win_amd64", "win_arm64")])
    else:
        requests.append(("bdist_wheel", "wheel", "py3-none-any"))
    for kind, fmt, tag in requests:
        valid = [x for x in record["choices"] if x["kind"] == kind
                 and (not tag or x["name"].endswith("-" + tag + ".whl"))]
        goal = {"project": project, "version": record["version"], "format": fmt, "tag": tag}
        if len(valid) != 1:
            yield goal, None
        else:
            yield goal, valid[0]
