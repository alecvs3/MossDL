"""Inject AppImage update metadata, embed gh-releases-zsync info, and generate .zsync.

Runs on Linux after `npx tauri bundle` to make MossDL AppImages compatible with
AppImageUpdate and managers such as AppManager:

1. Writes X-AppImage-{Homepage,Name,Version,Arch,UpdateURL} into the AppDir
   .desktop entry with X-AppImage-Version sourced dynamically from tauri.conf.json.
2. Repacks the AppDir with `appimagetool --no-appstream -u <gh-releases-zsync|...>`
   so the update string is embedded in the ELF `.upd_info` section and a matching
   `<name>.AppImage.zsync` delta file is emitted alongside the AppImage.
3. Re-signs `<name>.AppImage.sig` with `tauri signer sign` whenever Tauri update
   signing is configured so in-app updater signatures match the final binary.
"""
from __future__ import annotations

import argparse
import glob
import json
import os
import re
import shutil
import stat
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_REPO = "alecvs3/MossDL"
DEFAULT_APP_NAME = "MossDL"
DEFAULT_DESKTOP_ARCH = "x86_64"


def read_app_version(tauri_conf: Path | None = None) -> str:
    conf_path = tauri_conf or (ROOT / "src-tauri" / "tauri.conf.json")
    data = json.loads(conf_path.read_text(encoding="utf-8"))
    version = str(data.get("version") or "").strip()
    if not version:
        raise ValueError(f"Missing version in {conf_path}")
    return version


def update_info_string(
    *,
    repo: str = DEFAULT_REPO,
    app_name: str = DEFAULT_APP_NAME,
    arch_suffix: str = "amd64",
    channel: str = "latest",
) -> str:
    parts = [p.strip() for p in repo.split("/") if p.strip()]
    if len(parts) != 2:
        raise ValueError(f"repo must be OWNER/REPOSITORY, got {repo!r}")
    owner, name = parts
    return f"gh-releases-zsync|{owner}|{name}|{channel}|{app_name}_*_{arch_suffix}.AppImage.zsync"


def desktop_metadata_entries(
    *,
    version: str,
    repo: str = DEFAULT_REPO,
    app_name: str = DEFAULT_APP_NAME,
    arch: str = DEFAULT_DESKTOP_ARCH,
) -> dict[str, str]:
    repo_url = f"https://github.com/{repo}"
    return {
        "X-AppImage-Homepage": repo_url,
        "X-AppImage-Name": app_name,
        "X-AppImage-Version": version,
        "X-AppImage-Arch": arch,
        "X-AppImage-UpdateURL": repo_url,
    }


def patch_desktop_entry(
    content: str,
    *,
    version: str,
    repo: str = DEFAULT_REPO,
    app_name: str = DEFAULT_APP_NAME,
    arch: str = DEFAULT_DESKTOP_ARCH,
) -> str:
    """Idempotently set X-AppImage-* keys inside the [Desktop Entry] section."""
    entries = desktop_metadata_entries(version=version, repo=repo, app_name=app_name, arch=arch)
    lines = content.splitlines()

    section_start: int | None = None
    section_end = len(lines)
    for idx, line in enumerate(lines):
        stripped = line.strip()
        if stripped == "[Desktop Entry]":
            section_start = idx
            continue
        if section_start is not None and stripped.startswith("[") and stripped.endswith("]"):
            section_end = idx
            break

    if section_start is None:
        raise ValueError("Desktop entry is missing a [Desktop Entry] header")

    before = lines[: section_start + 1]
    body = lines[section_start + 1 : section_end]
    after = lines[section_end:]

    filtered_body: list[str] = []
    for line in body:
        key = line.split("=", 1)[0].strip() if "=" in line else ""
        if key in entries:
            continue
        filtered_body.append(line)

    # Trim trailing blank lines inside [Desktop Entry] before appending keys.
    trailing_blanks: list[str] = []
    while filtered_body and not filtered_body[-1].strip():
        trailing_blanks.insert(0, filtered_body.pop())

    for key, value in entries.items():
        filtered_body.append(f"{key}={value}")
    filtered_body.extend(trailing_blanks)

    return "\n".join([*before, *filtered_body, *after]) + "\n"


def verify_desktop_entry(
    content: str,
    *,
    version: str,
    repo: str = DEFAULT_REPO,
    app_name: str = DEFAULT_APP_NAME,
    arch: str = DEFAULT_DESKTOP_ARCH,
) -> None:
    expected = desktop_metadata_entries(version=version, repo=repo, app_name=app_name, arch=arch)
    found: dict[str, str] = {}
    in_entry = False
    for line in content.splitlines():
        stripped = line.strip()
        if stripped.startswith("[") and stripped.endswith("]"):
            in_entry = stripped == "[Desktop Entry]"
            continue
        if in_entry and "=" in line:
            k, v = line.split("=", 1)
            found[k.strip()] = v.strip()
    missing = {k: v for k, v in expected.items() if found.get(k) != v}
    if missing:
        raise ValueError(f"AppImage .desktop metadata mismatch: expected {missing}, found {found}")


def verify_zsync_file(zsync_path: Path, appimage_name: str) -> None:
    if not zsync_path.is_file() or zsync_path.stat().st_size < 64:
        raise ValueError(f"Missing or empty .zsync file: {zsync_path}")
    # Header is plain ASCII terminated by a blank line before binary block checksums.
    head = zsync_path.read_bytes()[:4096].decode("latin-1", errors="replace")
    if not head.startswith("zsync:"):
        raise ValueError(f"Invalid zsync header in {zsync_path}")
    url_match = re.search(r"(?m)^URL:\s*(.+?)\s*$", head)
    if not url_match or url_match.group(1) != appimage_name:
        raise ValueError(
            f"Unexpected zsync URL header in {zsync_path}: got {url_match.group(1) if url_match else None!r}, "
            f"expected {appimage_name!r}"
        )


def read_embedded_update_info(appimage: Path) -> str:
    """Read the embedded AppImage update-information string (via runtime flag or ELF section)."""
    # First inspect ELF .upd_info via readelf if available (works without executing binary).
    readelf = shutil.which("readelf")
    if readelf:
        proc = subprocess.run(
            [readelf, "-p", ".upd_info", str(appimage)],
            capture_output=True,
            text=True,
            check=False,
        )
        if proc.returncode == 0:
            chunks = re.findall(r"\[\s*[0-9a-fA-F]+\]\s*(.+)", proc.stdout)
            joined = "".join(chunks).strip()
            if joined:
                return joined
    # Fallback: scan the first 512 KiB (ELF runtime stub before SquashFS payload).
    stub = appimage.read_bytes()[: 512 * 1024]
    match = re.search(rb"gh-releases-zsync\|[A-Za-z0-9_.\-*|]+", stub)
    return match.group(0).decode("ascii") if match else ""


def find_appimagetool(explicit: str | None = None) -> Path:
    if explicit:
        path = Path(explicit).resolve()
        if not path.is_file():
            raise FileNotFoundError(f"Specified appimagetool not found: {path}")
        return path
    on_path = shutil.which("appimagetool")
    if on_path:
        return Path(on_path)
    cache_dir = Path.home() / ".cache" / "tauri"
    for pattern in ("appimagetool-*.AppImage", "appimagetool*"):
        matches = sorted(glob.glob(str(cache_dir / pattern)))
        for candidate in matches:
            p = Path(candidate)
            if p.is_file():
                return p
    raise FileNotFoundError(
        "appimagetool not found on PATH or in ~/.cache/tauri; install or pass --appimagetool"
    )


def _infer_arch_suffix(appimage_name: str) -> str:
    m = re.search(r"_([A-Za-z0-9]+)\.AppImage$", appimage_name)
    return m.group(1) if m else "amd64"


def finalize_appimage(
    appimage: Path,
    *,
    version: str,
    repo: str = DEFAULT_REPO,
    app_name: str = DEFAULT_APP_NAME,
    arch: str = DEFAULT_DESKTOP_ARCH,
    appimagetool_path: str | None = None,
) -> Path:
    appimage = appimage.resolve()
    if not appimage.is_file():
        raise FileNotFoundError(f"AppImage not found: {appimage}")

    arch_suffix = _infer_arch_suffix(appimage.name)
    upd_info = update_info_string(repo=repo, app_name=app_name, arch_suffix=arch_suffix)
    tool = find_appimagetool(appimagetool_path)
    zsync_out = Path(f"{appimage}.zsync")
    sig_path = Path(f"{appimage}.sig")
    had_sig = sig_path.is_file()

    # Extract via --appimage-offset + unsquashfs (works in FUSE-less CI containers).
    offset_raw = subprocess.check_output([str(appimage), "--appimage-offset"], text=True).strip()
    offset = int(offset_raw)

    with tempfile.TemporaryDirectory(prefix="mossdl-appimage-") as tmp:
        appdir = Path(tmp) / "AppDir"
        subprocess.run(
            ["unsquashfs", "-quiet", "-no-progress", "-o", str(offset), "-d", str(appdir), str(appimage)],
            check=True,
        )

        desktop_files = sorted(
            {
                *appdir.glob("*.desktop"),
                *(appdir / "usr" / "share" / "applications").glob("*.desktop"),
            }
        )
        if not desktop_files:
            raise RuntimeError(f"No .desktop file found inside {appimage}")

        for desktop in desktop_files:
            patched = patch_desktop_entry(
                desktop.read_text(encoding="utf-8"),
                version=version,
                repo=repo,
                app_name=app_name,
                arch=arch,
            )
            desktop.write_text(patched, encoding="utf-8")

        repacked = Path(tmp) / appimage.name
        env = dict(os.environ)
        env["ARCH"] = arch
        env["APPIMAGE_EXTRACT_AND_RUN"] = "1"
        subprocess.run(
            [str(tool), "--no-appstream", "-u", upd_info, str(appdir), str(repacked)],
            cwd=tmp,
            env=env,
            check=True,
        )
        if not repacked.is_file():
            raise RuntimeError(f"appimagetool did not produce {repacked}")

        repacked.chmod(repacked.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
        shutil.move(str(repacked), str(appimage))

        generated_zsync = Path(tmp) / f"{appimage.name}.zsync"
        if generated_zsync.is_file():
            shutil.move(str(generated_zsync), str(zsync_out))
        else:
            subprocess.run(
                ["zsyncmake", "-u", appimage.name, "-o", str(zsync_out), str(appimage)],
                check=True,
            )

    if had_sig or os.environ.get("TAURI_SIGNING_PRIVATE_KEY"):
        subprocess.run(["npx", "tauri", "signer", "sign", str(appimage)], cwd=ROOT, check=True)

    verify_appimage_metadata(
        appimage,
        version=version,
        repo=repo,
        app_name=app_name,
        arch=arch,
    )
    print(f"Finalized {appimage.name} with X-AppImage-Version={version}, update-info={upd_info}, and {zsync_out.name}")
    return zsync_out


def verify_appimage_metadata(
    appimage: Path,
    *,
    version: str,
    repo: str = DEFAULT_REPO,
    app_name: str = DEFAULT_APP_NAME,
    arch: str = DEFAULT_DESKTOP_ARCH,
    extracted_appdir: Path | None = None,
) -> None:
    appimage = appimage.resolve()
    arch_suffix = _infer_arch_suffix(appimage.name)
    expected_upd = update_info_string(repo=repo, app_name=app_name, arch_suffix=arch_suffix)

    embedded = read_embedded_update_info(appimage)
    if embedded != expected_upd:
        raise ValueError(
            f"Embedded AppImage update info mismatch in {appimage.name}: "
            f"got {embedded!r}, expected {expected_upd!r}"
        )

    verify_zsync_file(Path(f"{appimage}.zsync"), appimage.name)

    if extracted_appdir is not None:
        top_desktops = list(extracted_appdir.glob("*.desktop"))
        if not top_desktops:
            raise ValueError(f"No top-level .desktop file in {extracted_appdir}")
        for desktop in top_desktops:
            verify_desktop_entry(
                desktop.read_text(encoding="utf-8"),
                version=version,
                repo=repo,
                app_name=app_name,
                arch=arch,
            )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("appimage", type=Path, help="Path to the built .AppImage file")
    parser.add_argument("--version", default="", help="App version (defaults to src-tauri/tauri.conf.json)")
    parser.add_argument("--repo", default=DEFAULT_REPO, help="GitHub OWNER/REPOSITORY")
    parser.add_argument("--app-name", default=DEFAULT_APP_NAME, help="Application name")
    parser.add_argument("--arch", default=DEFAULT_DESKTOP_ARCH, help="Desktop entry X-AppImage-Arch")
    parser.add_argument("--appimagetool", default="", help="Optional explicit path to appimagetool")
    parser.add_argument("--verify", action="store_true", help="Verify metadata and .zsync without modifying")
    parser.add_argument("--appdir", type=Path, default=None, help="Optional already-extracted AppDir for --verify")
    args = parser.parse_args()

    version = args.version.strip() or read_app_version()
    if args.verify:
        verify_appimage_metadata(
            args.appimage,
            version=version,
            repo=args.repo,
            app_name=args.app_name,
            arch=args.arch,
            extracted_appdir=args.appdir,
        )
        print(f"Verified AppImage update metadata and .zsync for {args.appimage.name} ({version})")
    else:
        finalize_appimage(
            args.appimage,
            version=version,
            repo=args.repo,
            app_name=args.app_name,
            arch=args.arch,
            appimagetool_path=args.appimagetool or None,
        )


if __name__ == "__main__":
    main()
