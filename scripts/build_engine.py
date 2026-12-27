"""Cross-platform bundler for the frozen Python engine and Rust helper binaries.

Works identically on Windows, Linux, and macOS CI/release builds:
- Discovers every `engine.*` module imported by shipped `plugins/**/*.py` hooks
- Runs PyInstaller `--onedir` with `patchright`, `playwright`, and `keyring` metadata
- Trims unused Playwright/Patchright dev assets and duplicate `playwright/driver/node`
- Builds release `transfer-core` and `archive-worker` binaries and stages them
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
_IMPORT_RE = re.compile(r"^\s*(?:from|import)\s+(engine(?:\.\w+)*)(?:\s+import\s+(.+))?")
_EXE = ".exe" if sys.platform == "win32" else ""


def _run(cmd: list[str], *, env: dict[str, str] | None = None) -> None:
    print("+", " ".join(cmd), flush=True)
    subprocess.run(cmd, cwd=ROOT, env=env, check=True)


def _discover_hook_imports() -> list[str]:
    modules: set[str] = set()
    for py_file in (ROOT / "plugins").rglob("*.py"):
        for line in py_file.read_text(encoding="utf-8", errors="ignore").splitlines():
            match = _IMPORT_RE.match(line)
            if not match:
                continue
            mod = match.group(1)
            if mod != "engine":
                modules.add(mod)
                continue
            rest = match.group(2) or ""
            for part in rest.split(","):
                name = part.strip().split()[0] if part.strip() else ""
                if name and (ROOT / "engine" / f"{name}.py").is_file():
                    modules.add(f"engine.{name}")
    if not modules:
        raise RuntimeError("No engine imports found in plugins/*.py; provider hook discovery is broken.")
    return sorted(modules)


def _clean_directory_keep_gitkeep(path: Path) -> None:
    if path.exists():
        for entry in path.iterdir():
            if entry.name == ".gitkeep":
                continue
            if entry.is_dir() and not entry.is_symlink():
                shutil.rmtree(entry)
            else:
                entry.unlink()
    else:
        path.mkdir(parents=True, exist_ok=True)


def _read_app_version() -> str:
    conf = json.loads((ROOT / "src-tauri" / "tauri.conf.json").read_text(encoding="utf-8"))
    return str(conf.get("version") or "0.0.0").strip()


def write_bundle_manifest(component_dir: Path, component: str, app_version: str) -> Path:
    """Write bundle-manifest.json listing all shipped files for safe upgrade pruning."""
    files: list[str] = []
    for item in component_dir.rglob("*"):
        if item.is_dir() and not item.is_symlink():
            continue
        rel = item.relative_to(component_dir).as_posix()
        if rel in ("bundle-manifest.json", ".gitkeep"):
            continue
        files.append(rel)
    files.sort()
    manifest_path = component_dir / "bundle-manifest.json"
    payload = {
        "schema": 1,
        "component": component,
        "app_version": app_version,
        "files": files,
    }
    manifest_path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    return manifest_path


def _version_quad(version: str) -> tuple[int, int, int, int]:
    parts = [int(p) if p.isdigit() else 0 for p in re.split(r"[.\-+]", version)[:3]]
    while len(parts) < 3:
        parts.append(0)
    return (parts[0], parts[1], parts[2], 0)


def _write_windows_version_file(dest: Path, version: str) -> Path:
    """Write a PyInstaller VSVersionInfo file matching our Rust PE metadata."""
    quad = _version_quad(version)
    dest.parent.mkdir(parents=True, exist_ok=True)
    text = f"""# UTF-8
VSVersionInfo(
  ffi=FixedFileInfo(
    filevers={quad},
    prodvers={quad},
    mask=0x3F,
    flags=0x0,
    OS=0x40004,
    fileType=0x1,
    subtype=0x0,
    date=(0, 0),
  ),
  kids=[
    StringFileInfo(
      [
        StringTable(
          "040904B0",
          [
            StringStruct("CompanyName", "MossDL"),
            StringStruct("FileDescription", "MossDL Transfer Engine"),
            StringStruct("FileVersion", {version!r}),
            StringStruct("InternalName", "transfer-engine"),
            StringStruct("LegalCopyright", "GPL-3.0-or-later"),
            StringStruct("OriginalFilename", "transfer-engine.exe"),
            StringStruct("ProductName", "MossDL"),
            StringStruct("ProductVersion", {version!r}),
          ],
        )
      ]
    ),
    VarFileInfo([VarStruct("Translation", [1033, 1200])]),
  ],
)
"""
    dest.write_text(text, encoding="utf-8")
    return dest


def verify_media_bundle(executable: Path) -> None:
    """Check the actual frozen archive, including dynamically discovered site modules."""
    from PyInstaller.archive.readers import CArchiveReader

    modules = CArchiveReader(str(executable)).open_embedded_archive("PYZ.pyz").toc
    required = {"yt_dlp.extractor.youtube", "yt_dlp_ejs", "gallery_dl.extractor.imgur"}
    missing = required.difference(modules)
    if missing:
        raise RuntimeError(f"Missing packaged media modules: {sorted(missing)}")


def main() -> None:
    parser = argparse.ArgumentParser(description="Build frozen transfer-engine and Rust helpers.")
    parser.add_argument("--output", type=Path, default=ROOT / "src-tauri/resources/transfer-engine")
    parser.add_argument("--transfer-core-output", type=Path, default=ROOT / "src-tauri/resources/transfer-core")
    parser.add_argument("--archive-worker-output", type=Path, default=ROOT / "src-tauri/resources/archive-worker")
    parser.add_argument("--native-host-output", type=Path, default=ROOT / "src-tauri/resources/native-host")
    parser.add_argument("--rust-target", default="", help="Optional Cargo --target triple (e.g. aarch64-apple-darwin)")
    parser.add_argument("--parallel", action="store_true", help="Run PyInstaller and Cargo helper builds concurrently")
    parser.add_argument("--locked", action="store_true", help="Pass --locked to Cargo builds")
    args = parser.parse_args()

    env = dict(os.environ)
    env["PYTHONDONTWRITEBYTECODE"] = "1"

    _run([sys.executable, "-c", "import certifi, curl_cffi, yt_dlp, gallery_dl, yt_dlp_ejs, patchright, playwright, keyring, Crypto"], env=env)

    hook_imports = _discover_hook_imports()
    print(f"Bundling {len(hook_imports)} engine modules imported by provider hooks")

    pyi_root = ROOT / ".build" / "pyinstaller"
    pyi_dist = pyi_root / "dist"
    if pyi_dist.exists():
        shutil.rmtree(pyi_dist)

    sep = os.pathsep
    challenge_rules = str((ROOT / "engine" / "challenge_rules.json").resolve())
    tlds = str((ROOT / "engine" / "tlds.txt").resolve())
    settings_schema = str((ROOT / "engine" / "settings_schema.json").resolve())
    file_types = str((ROOT / "engine" / "file_types.json").resolve())

    pyi_cmd = [
        sys.executable, "-m", "PyInstaller",
        "--clean", "--onedir", "--noupx", "--name", "transfer-engine",
        "--add-data", f"{challenge_rules}{sep}engine",
        "--add-data", f"{tlds}{sep}engine",
        "--add-data", f"{settings_schema}{sep}engine",
        "--add-data", f"{ROOT / 'engine' / 'schema.sql'}{sep}engine",
        "--add-data", f"{ROOT / 'engine' / 'failure_reasons.json'}{sep}engine",
        "--add-data", f"{file_types}{sep}engine",
        "--collect-all", "gallery_dl",
        "--collect-all", "yt_dlp",
        "--collect-all", "yt_dlp_ejs",
        "--copy-metadata", "gallery_dl",
        "--copy-metadata", "yt_dlp",
        "--copy-metadata", "yt_dlp_ejs",
        "--collect-all", "patchright",
        "--collect-all", "playwright",
        "--collect-all", "keyring",
        "--copy-metadata", "keyring",
        "--collect-data", "certifi",
        "--hidden-import", "certifi",
        "--hidden-import", "engine.plugin_worker",
        "--collect-submodules", "engine.providers",
    ]
    for mod in hook_imports:
        pyi_cmd.extend(["--hidden-import", mod])
    excluded_modules = [
        "camoufox", "browserforge", "numpy", "PIL", "Pillow",
        "onnxruntime", "ddddocr", "scipy", "torch", "tkinter",
        "pygments", "rich", "werkzeug", "trio",
        "setuptools", "pkg_resources", "click",
        "OpenSSL", "lxml",
    ]
    # On Windows and macOS, keyring uses native OS APIs and none of engine/,
    # plugins/, yt_dlp, gallery_dl, playwright, patchright, or curl_cffi import
    # cryptography at runtime. Keep cryptography on Linux for keyring's
    # SecretStorage (D-Bus Secret Service) backend.
    if sys.platform != "linux":
        excluded_modules.append("cryptography")
    for excluded in excluded_modules:
        pyi_cmd.extend(["--exclude-module", excluded])
    if sys.platform == "win32":
        version_file = _write_windows_version_file(
            pyi_root / "transfer-engine-version.txt",
            _read_app_version(),
        )
        pyi_cmd.extend(["--version-file", str(version_file)])
        icon_path = ROOT / "src-tauri" / "icons" / "icon.ico"
        if icon_path.is_file():
            pyi_cmd.extend(["--icon", str(icon_path)])
    pyi_cmd.extend([
        "--distpath", str(pyi_dist),
        "--workpath", str(pyi_root),
        "--specpath", str(pyi_root),
        str(ROOT / "engine_entrypoint.py"),
    ])
    cargo_base = [
        "cargo", "build",
        "--manifest-path", str(ROOT / "src-tauri" / "Cargo.toml"),
        "--release",
    ]
    if args.locked:
        cargo_base.append("--locked")
    cargo_base.extend([
        "-p", "transfer-core",
        "-p", "archive-worker",
        "-p", "mossdl-native-host",
    ])
    if args.rust_target:
        cargo_base.extend(["--target", args.rust_target])
    target_dir = (
        ROOT / "src-tauri" / "target" / args.rust_target / "release"
        if args.rust_target
        else ROOT / "src-tauri" / "target" / "release"
    )

    bins = (
        ("transfer-core", args.transfer_core_output),
        ("archive-worker", args.archive_worker_output),
        ("mossdl-native-host", args.native_host_output),
    )
    cargo_cmd = [*cargo_base]
    for bin_name, _ in bins:
        cargo_cmd.extend(["--bin", bin_name])

    if args.parallel:
        print("+", " ".join(pyi_cmd), flush=True)
        print("+", " ".join(cargo_cmd), flush=True)
        pyi_proc = subprocess.Popen(pyi_cmd, cwd=ROOT, env=env)
        cargo_proc = subprocess.Popen(cargo_cmd, cwd=ROOT, env=env)
        pyi_rc = pyi_proc.wait()
        cargo_rc = cargo_proc.wait()
        if pyi_rc != 0:
            raise subprocess.CalledProcessError(pyi_rc, pyi_cmd)
        if cargo_rc != 0:
            raise subprocess.CalledProcessError(cargo_rc, cargo_cmd)
    else:
        _run(pyi_cmd, env=env)

    # Trim unused Patchright/Playwright dev/test tooling and BOTH ~88 MB bundled node
    # binaries: engine/node_driver_manager.py reuses system Node >= 20 or downloads
    # only the single pinned Node binary on demand during stealth-browser setup.
    built_engine_dir = pyi_dist / "transfer-engine"
    verify_media_bundle(built_engine_dir / f"transfer-engine{_EXE}")
    bundled_ca = built_engine_dir / "_internal" / "certifi" / "cacert.pem"
    if not bundled_ca.is_file() or bundled_ca.stat().st_size < 10_000:
        raise RuntimeError(f"Missing or truncated certifi CA bundle in frozen engine: {bundled_ca}")
    for driver_name in ("patchright", "playwright"):
        driver_pkg = built_engine_dir / "_internal" / driver_name / "driver" / "package"
        if driver_pkg.is_dir():
            for rel in (
                "types",
                "api.json",
                "protocol.yml",
                "index.d.ts",
                "README.md",
                "lib/vite/traceViewer",
                "lib/vite/htmlReport",
                "lib/vite/recorder",
                "lib/vite/dashboard",
                "lib/webp_codec.wasm",
            ):
                victim = driver_pkg / rel
                if victim.is_dir():
                    shutil.rmtree(victim)
                elif victim.exists():
                    victim.unlink()
        bundled_node = built_engine_dir / "_internal" / driver_name / "driver" / f"node{_EXE}"
        if bundled_node.exists():
            bundled_node.unlink()

    # `--collect-all` compiles every module into PYZ.pyz inside transfer-engine.exe
    # AND copies raw .py sources into `_internal/<pkg>/` (~16.6 MiB of pure duplicate
    # source files across yt_dlp, gallery_dl, patchright, and playwright). Drop the
    # duplicate .py sources while keeping every non-.py runtime asset (JS solvers,
    # driver bundles, dist-info metadata).
    pruned_py_bytes = 0
    pruned_py_files = 0
    for pkg_name in ("yt_dlp", "gallery_dl", "patchright", "playwright"):
        pkg_dir = built_engine_dir / "_internal" / pkg_name
        if not pkg_dir.is_dir():
            continue
        for py_file in pkg_dir.rglob("*.py"):
            if py_file.is_file():
                pruned_py_bytes += py_file.stat().st_size
                pruned_py_files += 1
                py_file.unlink()
        for folder in sorted((d for d in pkg_dir.rglob("*") if d.is_dir()), reverse=True):
            try:
                folder.rmdir()
            except OSError:
                pass
        try:
            pkg_dir.rmdir()
        except OSError:
            pass
    if pruned_py_files:
        print(
            f"Pruned {pruned_py_files} duplicate .py files ({pruned_py_bytes / (1 << 20):.2f} MiB) from _internal"
        )

    app_version = _read_app_version()
    _clean_directory_keep_gitkeep(args.output)
    for item in built_engine_dir.iterdir():
        dest = args.output / item.name
        if item.is_dir() and not item.is_symlink():
            shutil.copytree(item, dest, symlinks=True)
        else:
            shutil.copy2(item, dest, follow_symlinks=False)
    write_bundle_manifest(args.output, "transfer-engine", app_version)

    if not args.parallel:
        _run(cargo_cmd, env=env)

    for bin_name, out_dir in bins:
        out_dir.mkdir(parents=True, exist_ok=True)
        src = target_dir / f"{bin_name}{_EXE}"
        shutil.copy2(src, out_dir / f"{bin_name}{_EXE}")
        write_bundle_manifest(out_dir, bin_name, app_version)

    print("Engine and Rust helpers staged successfully.")


if __name__ == "__main__":
    main()
