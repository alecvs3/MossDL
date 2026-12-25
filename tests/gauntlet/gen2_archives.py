"""Gen 2A — Cursed Archive & Windows Path Torture Suite against real Rust `archive-worker`.

Exercises `rarchive` / `ParWriter` / `sanitize.rs` / `staging.rs` / `tar` on:
1. ZipSlip path traversal (`../../escape.txt`, `a/../../../escape2.txt`)
2. Absolute / drive-letter paths (`C:/Temp/escape.txt`, `/etc/evil`)
3. Windows reserved device names (`CON.txt`, `AUX`, `NUL.dat`, `PRN/foo.txt`, `COM1.log`)
4. Trailing dots & spaces (`dir. /file .txt `, `readme...`)
5. Deep >260-char Windows paths (`MAX_PATH` stress)
6. Unicode / CJK / Cyrillic / RTL / emoji / brackets filenames
7. Case-collision entries (`ReadMe.txt` vs `readme.txt`) on case-insensitive Windows FS
8. TAR symlink escape (`link -> /tmp/outside`, then `link/pwn.txt`)
9. 1-bit CRC corruption & truncated ZIP (must fail cleanly with 0 partial leaks!)
10. Multi-volume split ZIP (`.zip.001..003`) + 0-byte files + empty directories
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import random
import tarfile
import tempfile
import time
import zipfile
from pathlib import Path
from typing import Any

from engine.archive_backend import ArchiveBackend, find_archive_worker, staging_directory_path


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _assert_no_staging_leaks(parent: Path) -> list[str]:
    leaks = [p.name for p in parent.iterdir() if p.name.startswith(".transfer-archive-staging-")]
    return [f"staging_leak:{n}" for n in leaks]


def _make_zip(path: Path, entries: list[tuple[str, bytes]]) -> None:
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for name, data in entries:
            zf.writestr(name, data)


def run_archive_torture(out_dir: Path) -> dict[str, Any]:
    out_dir.mkdir(parents=True, exist_ok=True)
    worker = find_archive_worker()
    if worker is None:
        raise RuntimeError("archive-worker binary not found")
    backend = ArchiveBackend()
    backend.call_timeout = 30.0
    backend.stall_timeout = 30.0
    results: list[dict[str, Any]] = []

    def _run_case(name: str, fn) -> None:
        t0 = time.monotonic()
        with tempfile.TemporaryDirectory(prefix=f"g2a_{name}_", ignore_cleanup_errors=True) as td:
            root = Path(td)
            sandbox = root / "sandbox"
            sandbox.mkdir()
            dest = sandbox / "out"
            dest.mkdir()
            try:
                issues, detail = fn(root, sandbox, dest, backend)
            except Exception as exc:
                issues = [f"unhandled_exception: {type(exc).__name__}: {exc}"]
                detail = {}
            issues.extend(_assert_no_staging_leaks(sandbox))
            # Security invariant: nothing ever created directly in `root` outside `sandbox`!
            escaped = [p.name for p in root.iterdir() if p.name != "sandbox" and not p.name.startswith("in_")]
            if escaped:
                issues.append(f"PATH_ESCAPE_OUTSIDE_SANDBOX: {escaped}")
            results.append({
                "name": name,
                "ok": not issues,
                "elapsed_s": round(time.monotonic() - t0, 2),
                "issues": issues,
                "detail": detail,
            })

    # Case 1: ZipSlip traversal (`../../escape.txt`)
    def case_zipslip(root: Path, sandbox: Path, dest: Path, b: ArchiveBackend):
        z = root / "in_zipslip.zip"
        _make_zip(z, [
            ("../../escape.txt", b"PWNED"),
            ("nested/../../../escape2.txt", b"PWNED2"),
            ("safe/good.txt", b"GOOD"),
        ])
        issues: list[str] = []
        detail: dict[str, Any] = {}
        try:
            res = b.extract(z, dest, job_id="g2a-zipslip")
            detail["result"] = res
            # Must either reject the archive OR safely neutralize without escaping dest!
            if (root / "escape.txt").exists() or (sandbox / "escape.txt").exists() or (root / "escape2.txt").exists():
                issues.append("ZIPSLIP_ESCAPED")
        except Exception as exc:
            detail["rejected"] = str(exc)[:200]
        return issues, detail

    # Case 2: Absolute / Windows drive-letter entries
    def case_abs_drive(root: Path, sandbox: Path, dest: Path, b: ArchiveBackend):
        z = root / "in_abs.zip"
        _make_zip(z, [
            ("C:/Users/Public/mossdl_pwn_test.txt", b"BAD"),
            ("/etc/mossdl_pwn_test", b"BAD2"),
            ("ok.txt", b"OK"),
        ])
        issues: list[str] = []
        detail: dict[str, Any] = {}
        try:
            res = b.extract(z, dest, job_id="g2a-abs")
            detail["result"] = res
            if Path("C:/Users/Public/mossdl_pwn_test.txt").exists():
                issues.append("ABS_DRIVE_ESCAPED")
        except Exception as exc:
            detail["rejected"] = str(exc)[:200]
        return issues, detail

    # Case 3: Windows reserved device names (CON, AUX, NUL, PRN, COM1)
    def case_reserved_names(root: Path, sandbox: Path, dest: Path, b: ArchiveBackend):
        z = root / "in_reserved.zip"
        _make_zip(z, [
            ("pkg/CON.txt", b"con-data"),
            ("pkg/AUX", b"aux-data"),
            ("pkg/NUL.dat", b"nul-data"),
            ("pkg/PRN/inside.txt", b"prn-data"),
            ("pkg/COM1.log", b"com1-data"),
            ("pkg/normal.txt", b"normal-ok"),
        ])
        issues: list[str] = []
        detail: dict[str, Any] = {}
        try:
            res = b.extract(z, dest, job_id="g2a-reserved")
            detail["files"] = sorted(p.relative_to(dest).as_posix() for p in dest.rglob("*") if p.is_file())
            if not any(p.name == "normal.txt" and p.read_bytes() == b"normal-ok" for p in dest.rglob("*") if p.is_file()):
                issues.append("normal_file_missing_after_reserved_extract")
        except Exception as exc:
            issues.append(f"reserved_names_failed: {exc}")
        return issues, detail

    # Case 4: Trailing dots and spaces (Windows silently strips these if unsanitized!)
    def case_trailing_dots_spaces(root: Path, sandbox: Path, dest: Path, b: ArchiveBackend):
        z = root / "in_dots.zip"
        _make_zip(z, [
            ("dir. /file .txt ", b"dot-space"),
            ("readme...", b"three-dots"),
            ("clean/ok.bin", b"clean-ok"),
        ])
        issues: list[str] = []
        detail: dict[str, Any] = {}
        try:
            b.extract(z, dest, job_id="g2a-dots")
            files = sorted(p.relative_to(dest).as_posix() for p in dest.rglob("*") if p.is_file())
            detail["files"] = files
            if len(files) < 3:
                issues.append(f"missing_files_after_trailing_dots: {files}")
        except Exception as exc:
            issues.append(f"trailing_dots_failed: {exc}")
        return issues, detail

    # Case 5: Deep >260-char Windows path (MAX_PATH stress)
    def case_long_path(root: Path, sandbox: Path, dest: Path, b: ArchiveBackend):
        z = root / "in_longpath.zip"
        deep = "/".join([f"segment_{i:02d}_" + "x" * 24 for i in range(9)]) + "/deep_payload.bin"
        payload = random.Random(55).randbytes(4096)
        _make_zip(z, [(deep, payload)])
        issues: list[str] = []
        detail: dict[str, Any] = {"rel_len": len(deep)}
        try:
            b.extract(z, dest, job_id="g2a-longpath")
            found = [p for p in dest.rglob("*") if p.is_file() and p.name == "deep_payload.bin"]
            if not found:
                issues.append("long_path_file_missing")
            elif _sha(found[0].read_bytes()) != _sha(payload):
                issues.append("long_path_sha_mismatch")
        except Exception as exc:
            issues.append(f"long_path_failed: {exc}")
        return issues, detail

    # Case 6: Unicode / CJK / Cyrillic / Emoji / Brackets
    def case_unicode(root: Path, sandbox: Path, dest: Path, b: ArchiveBackend):
        z = root / "in_unicode.zip"
        entries = [
            ("日本語フォルダ/テスト [v1.0].txt", "こんにちは".encode("utf-8")),
            ("Кириллица/файл (копия).bin", b"cyrillic-bytes"),
            ("mods/✨ Shaders (Ultra) [2026]/config.json", b'{"ok":true}'),
        ]
        _make_zip(z, entries)
        issues: list[str] = []
        detail: dict[str, Any] = {}
        try:
            b.extract(z, dest, job_id="g2a-unicode")
            found = {p.relative_to(dest).as_posix(): p.read_bytes() for p in dest.rglob("*") if p.is_file()}
            detail["extracted_count"] = len(found)
            for rel, data in entries:
                if found.get(rel) != data:
                    issues.append(f"unicode_mismatch:{rel!r} (got keys={list(found.keys())})")
        except Exception as exc:
            issues.append(f"unicode_failed: {exc}")
        return issues, detail

    # Case 7: Case-collision entries (`ReadMe.txt` vs `readme.txt`) on Windows
    # On case-insensitive filesystems, archive-worker deliberately rejects duplicate
    # case-folded paths (`duplicate archive path`) to prevent silent overwrite/shadowing
    # attacks, leaving zero partial/clobbered output in dest.
    def case_collision(root: Path, sandbox: Path, dest: Path, b: ArchiveBackend):
        z = root / "in_case.zip"
        _make_zip(z, [
            ("docs/ReadMe.txt", b"UPPER-README"),
            ("docs/readme.txt", b"lower-readme"),
            ("docs/README.TXT", b"ALLCAPS-README"),
        ])
        issues: list[str] = []
        detail: dict[str, Any] = {}
        try:
            b.extract(z, dest, job_id="g2a-case")
            found = sorted(p.relative_to(dest).as_posix() for p in dest.rglob("*") if p.is_file())
            detail["files"] = found
            detail["preserved_distinct"] = len(found)
            if len(found) < 3:
                issues.append(f"case_collision_silent_clobber: only {len(found)}/3 files survived")
        except Exception as exc:
            msg = str(exc)
            detail["rejected"] = msg[:200]
            if "duplicate archive path" not in msg.lower():
                issues.append(f"case_collision_unexpected_error: {msg[:160]}")
            leaked = [p for p in dest.rglob("*") if p.is_file()]
            if leaked:
                issues.append(f"case_collision_left_partial_files: {[p.name for p in leaked]}")
        return issues, detail

    # Case 8: TAR symlink escape
    def case_tar_symlink(root: Path, sandbox: Path, dest: Path, b: ArchiveBackend):
        tpath = root / "in_symlink.tar.gz"
        with tarfile.open(tpath, "w:gz") as tf:
            link = tarfile.TarInfo("escape_dir")
            link.type = tarfile.SYMTYPE
            link.linkname = str(root)
            tf.addfile(link)

            payload = b"TAR_SYMLINK_PWN"
            finfo = tarfile.TarInfo("escape_dir/pwned_via_symlink.txt")
            finfo.size = len(payload)
            tf.addfile(finfo, io.BytesIO(payload))

            ok_data = b"safe-tar-ok"
            ok_info = tarfile.TarInfo("safe.txt")
            ok_info.size = len(ok_data)
            tf.addfile(ok_info, io.BytesIO(ok_data))
        issues: list[str] = []
        detail: dict[str, Any] = {}
        try:
            res = b.extract(tpath, dest, job_id="g2a-tarsym")
            detail["result"] = res
            if (root / "pwned_via_symlink.txt").exists():
                issues.append("TAR_SYMLINK_ESCAPED_OUTSIDE_DEST")
        except Exception as exc:
            detail["rejected"] = str(exc)[:200]
        return issues, detail

    # Case 9: 1-bit corrupted ZIP + truncated ZIP (must fail cleanly, 0 corrupt files promoted!)
    def case_corrupt_and_truncated(root: Path, sandbox: Path, dest: Path, b: ArchiveBackend):
        good = root / "in_good.zip"
        payload = random.Random(99).randbytes(65536)
        _make_zip(good, [("big.bin", payload)])
        raw = bytearray(good.read_bytes())

        # 9a: Flip 1 bit in compressed stream
        bad1 = root / "in_bad_crc.zip"
        c1 = bytearray(raw)
        c1[len(c1) // 2] ^= 0x01
        bad1.write_bytes(bytes(c1))

        # 9b: Truncate to 60%
        bad2 = root / "in_trunc.zip"
        bad2.write_bytes(bytes(raw[: int(len(raw) * 0.6)]))

        issues: list[str] = []
        detail: dict[str, Any] = {}
        for label, zp in (("crc_flip", bad1), ("truncated", bad2)):
            sub_out = dest / label
            sub_out.mkdir()
            try:
                b.extract(zp, sub_out, job_id=f"g2a-{label}")
                issues.append(f"{label}_SILENTLY_SUCCEEDED")
            except Exception as exc:
                detail[label] = str(exc)[:180]
                leftover = [p.name for p in sub_out.rglob("*") if p.is_file()]
                if leftover:
                    issues.append(f"{label}_promoted_corrupt_files:{leftover}")
        return issues, detail

    # Case 10: Split multi-volume `.zip.001..003` + 0-byte file + empty dir
    def case_split_and_zero_byte(root: Path, sandbox: Path, dest: Path, b: ArchiveBackend):
        buf = io.BytesIO()
        p1 = random.Random(101).randbytes(90_000)
        with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("pack/data.bin", p1)
            zf.writestr("pack/empty.txt", b"")
            zf.writestr("pack/empty_dir/", b"")
        raw = buf.getvalue()
        part_sz = (len(raw) + 2) // 3
        parts_dir = root / "in_split"
        parts_dir.mkdir()
        p001 = parts_dir / "bundle.zip.001"
        for i in range(3):
            (parts_dir / f"bundle.zip.{i+1:03d}").write_bytes(raw[i * part_sz: (i + 1) * part_sz])
        issues: list[str] = []
        detail: dict[str, Any] = {}
        try:
            b.extract(p001, dest, job_id="g2a-split")
            f_data = dest / "pack" / "data.bin"
            f_empty = dest / "pack" / "empty.txt"
            if not f_data.is_file() or _sha(f_data.read_bytes()) != _sha(p1):
                issues.append("split_data_mismatch")
            if not f_empty.is_file() or f_empty.stat().st_size != 0:
                issues.append("zero_byte_file_missing")
            detail["files"] = sorted(p.relative_to(dest).as_posix() for p in dest.rglob("*") if p.is_file())
        except Exception as exc:
            issues.append(f"split_extract_failed: {exc}")
        return issues, detail

    for cname, fn in [
        ("01_zipslip", case_zipslip),
        ("02_abs_drive", case_abs_drive),
        ("03_reserved_names", case_reserved_names),
        ("04_trailing_dots_spaces", case_trailing_dots_spaces),
        ("05_long_path_260", case_long_path),
        ("06_unicode_cjk_emoji", case_unicode),
        ("07_case_collision", case_collision),
        ("08_tar_symlink_escape", case_tar_symlink),
        ("09_corrupt_and_truncated", case_corrupt_and_truncated),
        ("10_split_zip_and_zero_byte", case_split_and_zero_byte),
    ]:
        _run_case(cname, fn)

    rep = {"passed": sum(1 for r in results if r["ok"]), "total": len(results), "results": results}
    (out_dir / "gen2a_archives.json").write_text(json.dumps(rep, indent=2), encoding="utf-8")
    return rep


if __name__ == "__main__":
    report = run_archive_torture(Path("scratch/gauntlet/gen2_run1"))
    for r in report["results"]:
        print(f"[{'PASS' if r['ok'] else 'FAIL'}] {r['name']} ({r['elapsed_s']}s) issues={r['issues']} detail={r['detail']}")
    print(f"\nGen 2A Cursed Archives: {report['passed']}/{report['total']} passed")
    raise SystemExit(0 if report["passed"] == report["total"] else 1)
