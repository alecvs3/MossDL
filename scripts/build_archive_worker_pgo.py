"""Build a PGO-trained release `archive-worker` binary using LLVM Profile-Guided Optimization.

Usage:
    python scripts/build_archive_worker_pgo.py [--out-dir PATH]

Requires `llvm-profdata` (installed via `rustup component add llvm-tools`).
Generates a realistic multi-format corpus (ZIP Deflate/Zstd, RAR 5, and 7z LZMA2 when
7-Zip is present), runs the instrumented binary to collect branch profiles, merges them
with `llvm-profdata`, and rebuilds `archive-worker` with `-Cprofile-use`.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TAURI_DIR = ROOT / "src-tauri"
EXE = ".exe" if os.name == "nt" else ""


def find_llvm_profdata() -> Path:
    found = shutil.which("llvm-profdata")
    if found:
        return Path(found)
    sysroot = subprocess.check_output(["rustc", "--print", "sysroot"], text=True).strip()
    candidates = list(Path(sysroot).rglob(f"llvm-profdata{EXE}"))
    if candidates:
        return candidates[0]
    raise SystemExit(
        "llvm-profdata not found. Install it with: rustup component add llvm-tools"
    )


def build_training_corpus(corpus_dir: Path) -> list[Path]:
    corpus_dir.mkdir(parents=True, exist_ok=True)
    archives: list[Path] = []

    seed = 0x12345678
    block = bytearray()
    for k in range(1024):
        seed = (seed * 1664525 + 1013904223) & 0xFFFFFFFF
        block.extend(f"record={k:04d} hash={seed:08x} status=ok payload=".encode())
        block.extend(((seed >> s) & 0xFF) for s in (0, 8, 16, 24))
        block.extend(b"\n")
    chunk = bytes(block)

    # 1. Multi-file Deflate ZIP
    z_large = corpus_dir / "train_deflate.zip"
    with zipfile.ZipFile(z_large, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        for i in range(4):
            zf.writestr(f"large/file_{i}.bin", (bytes([65 + i]) + chunk[1:]) * 64)
        for i in range(200):
            zf.writestr(f"small_{i % 10}/item_{i:04d}.txt", chunk[:4096])
    archives.append(z_large)

    # 2. Real RAR fixtures from tests/fixtures/archives
    fixtures = ROOT / "tests" / "fixtures" / "archives"
    for name in ("solid.rar", "linked_solid.rar", "unicode.rar"):
        p = fixtures / name
        if p.exists():
            archives.append(p)

    # 3. Real 7z LZMA2 solid archive if 7z is installed
    sevenz = shutil.which("7z") or shutil.which("7zz")
    if not sevenz and os.name == "nt":
        cand = Path(r"C:\Program Files\7-Zip\7z.exe")
        if cand.exists():
            sevenz = str(cand)
    if sevenz:
        src = corpus_dir / "_src_7z"
        src.mkdir(exist_ok=True)
        for i in range(4):
            (src / f"s_{i}.dat").write_bytes((bytes([97 + i]) + chunk[1:]) * 64)
        sz = corpus_dir / "train_solid.7z"
        subprocess.run(
            [sevenz, "a", "-t7z", "-m0=lzma2", "-mx=5", "-ms=on", str(sz), str(src / "*")],
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        archives.append(sz)
        shutil.rmtree(src, ignore_errors=True)

    return archives


def run_worker(worker: Path, archive: Path, out_dir: Path) -> None:
    req = json.dumps({
        "jsonrpc": "2.0",
        "id": 1,
        "method": "extract",
        "params": {"path": str(archive), "output_directory": str(out_dir), "job_id": "pgo"},
    })
    proc = subprocess.run([str(worker)], input=req + "\n", capture_output=True, text=True, check=True)
    resp = next(m for m in map(json.loads, proc.stdout.splitlines()) if m.get("id") == 1)
    if resp.get("error"):
        raise RuntimeError(f"PGO training failed on {archive.name}: {resp['error']}")


def main() -> None:
    parser = argparse.ArgumentParser(description="Build PGO-optimized archive-worker")
    parser.add_argument("--out-dir", type=Path, default=None, help="Optional copy destination")
    args = parser.parse_args()

    profdata_bin = find_llvm_profdata()
    with tempfile.TemporaryDirectory(prefix="mossdl-pgo-") as tmp_str:
        tmp = Path(tmp_str)
        prof_dir = tmp / "profiles"
        prof_dir.mkdir()
        merged = tmp / "merged.profdata"

        # Stage 1: instrumented build
        env1 = os.environ.copy()
        env1["RUSTFLAGS"] = f"-Cprofile-generate={prof_dir}"
        env1.pop("RUSTC_WRAPPER", None)
        print("[PGO 1/3] Building instrumented archive-worker...")
        subprocess.run(
            ["cargo", "build", "-p", "archive-worker", "--release"],
            cwd=TAURI_DIR,
            env=env1,
            check=True,
        )

        # Stage 2: run training corpus
        worker = TAURI_DIR / "target" / "release" / f"archive-worker{EXE}"
        archives = build_training_corpus(tmp / "corpus")
        print(f"[PGO 2/3] Training on {len(archives)} archives...")
        for idx, arc in enumerate(archives):
            run_worker(worker, arc, tmp / f"out_{idx}")

        profraws = [str(p) for p in prof_dir.glob("*.profraw")]
        if not profraws:
            raise SystemExit("No .profraw profile files were generated.")
        subprocess.run([str(profdata_bin), "merge", "-o", str(merged), *profraws], check=True)

        # Stage 3: PGO-optimized rebuild
        env2 = os.environ.copy()
        env2["RUSTFLAGS"] = f"-Cprofile-use={merged} -Cllvm-args=-pgo-warn-missing-function"
        env2.pop("RUSTC_WRAPPER", None)
        print("[PGO 3/3] Rebuilding archive-worker with merged profile...")
        subprocess.run(
            ["cargo", "build", "-p", "archive-worker", "--release"],
            cwd=TAURI_DIR,
            env=env2,
            check=True,
        )
        print(f"[PGO DONE] {worker} ({worker.stat().st_size:,} bytes)")
        if args.out_dir:
            args.out_dir.mkdir(parents=True, exist_ok=True)
            shutil.copy2(worker, args.out_dir / worker.name)


if __name__ == "__main__":
    main()
