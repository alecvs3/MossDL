"""Publish built MossDL Capture store packages to Chrome Web Store and Firefox AMO.

Extension versions are intentionally decoupled from the desktop app version so
desktop-only releases skip store uploads automatically when the extension
version is already submitted on CWS and AMO.
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import hmac
import json
import os
import re
import shutil
import subprocess
import time
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Mapping

EXT_ROOT = Path(__file__).resolve().parents[1]
AMO_ADDON_SLUG = "mossdl-capture"
CWS_REQUIRED = ("CWS_CLIENT_ID", "CWS_CLIENT_SECRET", "CWS_REFRESH_TOKEN", "CWS_EXTENSION_ID", "CWS_PUBLISHER_ID")
CWS_API = "https://chromewebstore.googleapis.com"
CWS_SUBMITTED_STATES = {"PUBLISHED", "PENDING_REVIEW", "STAGED", "PUBLISHED_TO_TESTERS"}
AMO_REQUIRED = ("WEB_EXT_API_KEY", "WEB_EXT_API_SECRET")


def load_env_file(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    for raw in path.read_text(encoding="utf-8-sig").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, val = line.split("=", 1)
        values[key.strip()] = val.strip()
    return values


def parse_version(version: str) -> tuple[int, ...]:
    cleaned = version.strip().lstrip("vV")
    parts = re.findall(r"\d+", cleaned)
    if not parts:
        raise ValueError(f"Invalid version string: {version!r}")
    return tuple(int(p) for p in parts)


def is_version_submitted(remote_version: str | None, local_version: str) -> bool:
    if not remote_version:
        return False
    return parse_version(remote_version) >= parse_version(local_version)


def verify_version_sync(
    ext_root: Path = EXT_ROOT,
    expected_version: str | None = None,
) -> str:
    """Verify all extension manifests and configs agree on the same version."""
    sources = {
        "browser_extension/build.config.json": json.loads(
            (ext_root / "build.config.json").read_text(encoding="utf-8")
        )["extension_version"],
        "browser_extension/package.json": json.loads(
            (ext_root / "package.json").read_text(encoding="utf-8")
        )["version"],
        "browser_extension/manifest.chrome.json": json.loads(
            (ext_root / "manifest.chrome.json").read_text(encoding="utf-8")
        )["version"],
        "browser_extension/manifest.firefox.json": json.loads(
            (ext_root / "manifest.firefox.json").read_text(encoding="utf-8")
        )["version"],
    }

    versions = set(sources.values())
    if len(versions) != 1:
        detail = ", ".join(f"{k}={v}" for k, v in sources.items())
        raise ValueError(f"Extension version mismatch: {detail}")

    version = next(iter(versions))
    if expected_version and version != expected_version.lstrip("vV"):
        raise ValueError(
            f"Extension version {version} does not match expected version {expected_version}"
        )
    return version


def _cws_access_token(env: Mapping[str, str]) -> str:
    payload = urllib.parse.urlencode(
        {
            "client_id": env["CWS_CLIENT_ID"],
            "client_secret": env["CWS_CLIENT_SECRET"],
            "refresh_token": env["CWS_REFRESH_TOKEN"],
            "grant_type": "refresh_token",
        }
    ).encode("utf-8")
    req = urllib.request.Request("https://oauth2.googleapis.com/token", data=payload)
    with urllib.request.urlopen(req, timeout=30) as resp:
        return str(json.loads(resp.read().decode("utf-8"))["access_token"])


def _amo_jwt(env: Mapping[str, str]) -> str:
    def b64u(raw: bytes) -> str:
        return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")

    now = int(time.time())
    header = b64u(json.dumps({"alg": "HS256", "typ": "JWT"}).encode("utf-8"))
    payload = b64u(
        json.dumps({"iss": env["WEB_EXT_API_KEY"], "jti": str(now), "iat": now, "exp": now + 60}).encode("utf-8")
    )
    sig = b64u(hmac.new(env["WEB_EXT_API_SECRET"].encode("utf-8"), f"{header}.{payload}".encode("ascii"), hashlib.sha256).digest())
    return f"{header}.{payload}.{sig}"


def _cws_item(env: Mapping[str, str]) -> str:
    return f"publishers/{env['CWS_PUBLISHER_ID']}/items/{env['CWS_EXTENSION_ID']}"


def _cws_status(env: Mapping[str, str], token: str) -> dict:
    req = urllib.request.Request(
        f"{CWS_API}/v2/{_cws_item(env)}:fetchStatus",
        headers={"Authorization": f"Bearer {token}"},
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.loads(resp.read().decode("utf-8"))


def get_chrome_draft_version(env: Mapping[str, str], *, token: str | None = None) -> str | None:
    status = _cws_status(env, token or _cws_access_token(env))
    versions = []
    for key in ("publishedItemRevisionStatus", "submittedItemRevisionStatus"):
        revision = status.get(key) or {}
        if revision.get("state") in CWS_SUBMITTED_STATES:
            versions.extend(channel["crxVersion"] for channel in revision.get("distributionChannels", [])
                            if channel.get("crxVersion"))
    return max(versions, key=parse_version) if versions else None


def get_firefox_latest_version(env: Mapping[str, str], *, slug: str = AMO_ADDON_SLUG) -> str | None:
    url = f"https://addons.mozilla.org/api/v5/addons/addon/{slug}/versions/?filter=all_with_unlisted"
    req = urllib.request.Request(url, headers={"Authorization": f"JWT {_amo_jwt(env)}"})
    with urllib.request.urlopen(req, timeout=30) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    versions = [
        str(item["version"])
        for item in (data.get("results") or [])
        if item.get("version") and not item.get("is_disabled")
    ]
    if not versions:
        return None
    return max(versions, key=parse_version)


def check_publish_needed(
    version: str,
    env: Mapping[str, str],
    *,
    only: str | None = None,
    force: bool = False,
) -> dict[str, str]:
    plan: dict[str, str] = {}
    if only in (None, "chrome"):
        missing = [k for k in CWS_REQUIRED if not env.get(k)]
        if missing:
            print(f"[EXT_PUBLISH_SKIP] Chrome Web Store skipped; missing credentials: {', '.join(missing)}")
            plan["chrome"] = "skipped_missing_credentials"
        elif force:
            plan["chrome"] = "needed"
        else:
            remote = get_chrome_draft_version(env)
            if is_version_submitted(remote, version):
                print(f"[EXT_PUBLISH_SKIP] Chrome Web Store already has v{remote} (>= v{version}).")
                plan["chrome"] = "already_submitted"
            else:
                print(f"[EXT_PUBLISH_NEEDED] Chrome Web Store is on v{remote or 'none'}; local is v{version}.")
                plan["chrome"] = "needed"

    if only in (None, "firefox"):
        missing = [k for k in AMO_REQUIRED if not env.get(k)]
        if missing:
            print(f"[EXT_PUBLISH_SKIP] Firefox AMO skipped; missing credentials: {', '.join(missing)}")
            plan["firefox"] = "skipped_missing_credentials"
        elif force:
            plan["firefox"] = "needed"
        else:
            remote = get_firefox_latest_version(env)
            if is_version_submitted(remote, version):
                print(f"[EXT_PUBLISH_SKIP] Firefox AMO already has v{remote} (>= v{version}).")
                plan["firefox"] = "already_submitted"
            else:
                print(f"[EXT_PUBLISH_NEEDED] Firefox AMO is on v{remote or 'none'}; local is v{version}.")
                plan["firefox"] = "needed"

    return plan


def publish_chrome(
    version: str,
    env: Mapping[str, str],
    *,
    ext_root: Path = EXT_ROOT,
    dry_run: bool = False,
    force: bool = False,
) -> str:
    missing = [k for k in CWS_REQUIRED if not env.get(k)]
    if missing:
        print(f"[EXT_PUBLISH_SKIP] Chrome Web Store skipped; missing credentials: {', '.join(missing)}")
        return "skipped_missing_credentials"

    zip_path = ext_root / "release" / f"mossdl-chrome-{version}.zip"
    if not zip_path.is_file():
        raise FileNotFoundError(f"Missing Chrome store package: {zip_path}")

    if dry_run:
        print(f"[DRY_RUN] Would upload and publish {zip_path.name} to CWS item {env['CWS_EXTENSION_ID']}")
        return "dry_run"

    token = _cws_access_token(env)
    item = _cws_item(env)
    headers = {"Authorization": f"Bearer {token}"}

    if not force:
        remote = get_chrome_draft_version(env, token=token)
        if is_version_submitted(remote, version):
            print(
                f"[EXT_PUBLISH_SKIP] Chrome Web Store already has v{remote} (>= v{version}); "
                "use --force to re-upload a rejected draft."
            )
            return "already_submitted"

    up_req = urllib.request.Request(
        f"{CWS_API}/upload/v2/{item}:upload",
        data=zip_path.read_bytes(),
        method="POST",
        headers={**headers, "Content-Type": "application/zip"},
    )
    with urllib.request.urlopen(up_req, timeout=120) as resp:
        up_res = json.loads(resp.read().decode("utf-8"))
    upload_state = up_res.get("uploadState")
    deadline = time.monotonic() + 300
    while upload_state == "IN_PROGRESS" and time.monotonic() < deadline:
        time.sleep(5)
        upload_state = _cws_status(env, token).get("lastAsyncUploadState")
    if upload_state != "SUCCEEDED":
        raise RuntimeError(f"CWS upload failed or timed out: {upload_state}")

    pub_req = urllib.request.Request(
        f"{CWS_API}/v2/{item}:publish",
        data=b"{}",
        method="POST",
        headers={**headers, "Content-Type": "application/json"},
    )
    with urllib.request.urlopen(pub_req, timeout=60) as resp:
        pub_res = json.loads(resp.read().decode("utf-8"))
    if pub_res.get("state") not in CWS_SUBMITTED_STATES:
        raise RuntimeError(f"CWS publish failed: {json.dumps(pub_res)}")
    print(f"[EXT_PUBLISH_OK] Chrome Web Store submitted v{version}: {pub_res.get('state')}")
    return "published"


def publish_firefox(
    version: str,
    env: Mapping[str, str],
    *,
    ext_root: Path = EXT_ROOT,
    dry_run: bool = False,
    force: bool = False,
) -> str:
    missing = [k for k in AMO_REQUIRED if not env.get(k)]
    if missing:
        print(f"[EXT_PUBLISH_SKIP] Firefox AMO skipped; missing credentials: {', '.join(missing)}")
        return "skipped_missing_credentials"

    source_dir = ext_root / "build" / "firefox"
    source_zip = ext_root / "release" / f"mossdl-reviewer-source-{version}.zip"
    if not source_dir.is_dir():
        raise FileNotFoundError(f"Missing Firefox build directory: {source_dir}")
    if not source_zip.is_file():
        raise FileNotFoundError(f"Missing reviewer source archive: {source_zip}")

    if dry_run:
        print(f"[DRY_RUN] Would submit {source_dir} + {source_zip.name} to Firefox AMO (listed)")
        return "dry_run"

    if not force:
        remote = get_firefox_latest_version(env)
        if is_version_submitted(remote, version):
            print(f"[EXT_PUBLISH_SKIP] Firefox AMO already has v{remote} (>= v{version}).")
            return "already_submitted"

    npx = shutil.which("npx") or shutil.which("npx.cmd")
    if not npx:
        raise RuntimeError("npx not found on PATH; Node.js is required for web-ext sign")

    cmd = [
        npx, "web-ext", "sign",
        "--source-dir", str(source_dir),
        "--artifacts-dir", str(ext_root / "release" / "amo-signed"),
        "--channel", "listed",
        "--api-key", env["WEB_EXT_API_KEY"],
        "--api-secret", env["WEB_EXT_API_SECRET"],
        "--upload-source-code", str(source_zip),
        "--approval-timeout", "0",
    ]
    proc = subprocess.run(cmd, cwd=ext_root, capture_output=True, text=True)
    combined = f"{proc.stdout}\n{proc.stderr}"
    if proc.returncode != 0:
        if f"Version {version} already exists" in combined or "already exists" in combined.lower():
            print(f"[EXT_PUBLISH_SKIP] Firefox AMO already has version {version}.")
            return "already_submitted"
        raise RuntimeError(f"web-ext sign failed (exit {proc.returncode}):\n{combined.strip()}")
    print(f"[EXT_PUBLISH_OK] Firefox AMO submitted v{version}:\n{proc.stdout.strip()}")
    return "published"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Publish MossDL Capture to CWS and Firefox AMO")
    parser.add_argument("--expected-version", help="Optional expected extension version (e.g. 0.3.3)")
    parser.add_argument("--env-file", type=Path, help="Optional KEY=VALUE credentials file")
    parser.add_argument("--dry-run", action="store_true", help="Validate without uploading")
    parser.add_argument("--force", action="store_true", help="Re-upload even if remote version >= local")
    parser.add_argument("--check-needed", action="store_true", help="Only check whether either store needs an update")
    parser.add_argument("--github-output", type=Path, help="Write needed/version outputs for GitHub Actions")
    parser.add_argument("--only", choices=("chrome", "firefox"), help="Publish to a single store")
    args = parser.parse_args(argv)

    env: dict[str, str] = dict(os.environ)
    if args.env_file:
        env.update(load_env_file(args.env_file))

    version = verify_version_sync(expected_version=args.expected_version)
    if args.check_needed:
        plan = check_publish_needed(version, env, only=args.only, force=args.force)
        needed = any(state == "needed" for state in plan.values())
        if args.github_output:
            with args.github_output.open("a", encoding="utf-8") as fh:
                fh.write(f"needed={'true' if needed else 'false'}\n")
                fh.write(f"version={version}\n")
        print(json.dumps({"version": version, "needed": needed, "stores": plan}, indent=2))
        return 0

    results: dict[str, str] = {}
    if args.only in (None, "chrome"):
        results["chrome"] = publish_chrome(version, env, dry_run=args.dry_run, force=args.force)
    if args.only in (None, "firefox"):
        results["firefox"] = publish_firefox(version, env, dry_run=args.dry_run, force=args.force)
    print(json.dumps({"version": version, "results": results}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
