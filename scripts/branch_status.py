"""Show what every branch and worktree still holds, and save work before cleanup.

python scripts/branch_status.py                 list branches and worktrees
python scripts/branch_status.py --save PATH     keep a worktree's commit and its uncommitted
                                                files under refs/archive/ (local, never pushed
                                                by default). Ignored files are not saved.
Restore with: git switch -c NAME refs/archive/NAME
"""
from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

MAIN_LINES = ("internal", "v0.6.0-rust", "origin/main")


def git(*args: str, cwd: str | None = None, env: dict[str, str] | None = None, check: bool = True) -> str:
    done = subprocess.run(["git", *args], cwd=cwd, env=env, capture_output=True, text=True, encoding="utf-8")
    if check and done.returncode:
        raise SystemExit(f"git {' '.join(args)} failed: {done.stderr.strip()}")
    return done.stdout.strip()


def worktrees() -> list[dict[str, str]]:
    found = []
    for block in git("worktree", "list", "--porcelain").split("\n\n"):
        fields = dict(line.partition(" ")[::2] for line in block.splitlines())
        found.append({"path": fields["worktree"], "head": fields.get("HEAD", ""),
                      "branch": fields.get("branch", "").removeprefix("refs/heads/")})
    return found


def changed(path: str) -> int:
    return len(git("status", "--porcelain", cwd=path).splitlines()) if Path(path).is_dir() else 0


def report() -> None:
    trees = worktrees()
    lines = [name for name in MAIN_LINES if git("rev-parse", "--verify", "-q", name, check=False)]
    branches = git("for-each-ref", "--format=%(refname:short)", "refs/heads").splitlines()
    rows = [(name, name, next((t["path"] for t in trees if t["branch"] == name), "")) for name in branches]
    rows += [("(no branch)", tree["head"], tree["path"]) for tree in trees if not tree["branch"]]

    def describe(row: tuple[str, str, str]) -> str:
        name, ref, path = row
        others = [line for line in lines if line != name]
        unmerged = int(git("rev-list", "--count", ref, "--not", *others))
        dirty = changed(path) if path else 0
        age = git("log", "-1", "--format=%cr", ref)
        if name in MAIN_LINES:
            verdict = "main line"
        elif dirty:
            verdict = "commit or --save first"
        else:
            verdict = "merge or --save" if unmerged else "merged: can go"
        return f"{name:<38} {unmerged:>4} unmerged {dirty:>4} uncommitted  {age:<15} {verdict}\n    {path or '(no folder)'}"

    with ThreadPoolExecutor(8) as pool:
        print("\n".join(pool.map(describe, rows)))


def save(path: str) -> None:
    root = git("rev-parse", "--show-toplevel", cwd=path)
    name = git("branch", "--show-current", cwd=root) or "-".join(Path(root).parts[-2:])
    ref = f"refs/archive/{re.sub(r'[^A-Za-z0-9._/-]+', '-', name)}-{time.strftime('%Y%m%d-%H%M%S')}"
    head = target = git("rev-parse", "HEAD", cwd=root)
    if changed(root):
        with tempfile.TemporaryDirectory() as folder:
            # A separate index leaves the worktree's own staged files alone.
            env = {**os.environ, "GIT_INDEX_FILE": str(Path(folder) / "index")}
            git("read-tree", "HEAD", cwd=root, env=env)
            git("add", "-A", cwd=root, env=env)
            tree = git("write-tree", cwd=root, env=env)
        target = git("commit-tree", tree, "-p", head, "-m", f"archive: uncommitted files of {name}", cwd=root)
    git("update-ref", ref, target, "")
    print(f"saved {root} as {ref} ({target[:8]})")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--save", metavar="PATH", nargs="+")
    options = parser.parse_args()
    if options.save:
        for item in options.save:
            save(item)
    else:
        report()
    sys.exit(0)
