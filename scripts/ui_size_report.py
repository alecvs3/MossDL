#!/usr/bin/env python3
"""Measure mossdl-ui.exe PE section sizes and per-crate PDB contributions.

Usage:
    python scripts/ui_size_report.py [path/to/mossdl-ui.exe] [--save out.json] [--diff base.json]
"""

from __future__ import annotations

import argparse
import json
import os
import struct
import sys
from collections import defaultdict
from pathlib import Path

DEFAULT_EXE = Path(__file__).resolve().parent.parent / "rust_migration" / "mossdl-ui" / "target" / "release" / "mossdl-ui.exe"


def parse_pe_sections(exe: Path) -> dict[str, int]:
    size = exe.stat().st_size
    with exe.open("rb") as f:
        hdr = f.read(4096)
        pe_off = struct.unpack_from("<I", hdr, 0x3C)[0]
        num_sec = struct.unpack_from("<H", hdr, pe_off + 6)[0]
        opt_sz = struct.unpack_from("<H", hdr, pe_off + 20)[0]
        sec_off = pe_off + 24 + opt_sz
        if sec_off + num_sec * 40 > len(hdr):
            f.seek(0)
            hdr = f.read(sec_off + num_sec * 40)
    sections: dict[str, int] = {}
    last_end = 0
    for i in range(num_sec):
        o = sec_off + i * 40
        name = hdr[o : o + 8].rstrip(b"\x00").decode("ascii", "replace")
        _vsize, _vaddr, rsize, rptr = struct.unpack_from("<IIII", hdr, o + 8)
        sections[name] = rsize
        last_end = max(last_end, rptr + rsize)
    if size > last_end:
        sections["OVERLAY"] = size - last_end
    return sections


def parse_pdb_crates(pdb: Path) -> dict[str, dict[str, int]]:
    if not pdb.is_file():
        return {}
    data = pdb.read_bytes()
    if not data.startswith(b"Microsoft C/C++ MSF 7.00\r\n\x1aDS\x00\x00\x00"):
        return {}
    block_size, _fpm, _num_blocks, dir_size, _, dir_map_block = struct.unpack_from("<IIIIII", data, 32)

    def read_stream(blocks: tuple[int, ...], length: int) -> bytes:
        out = bytearray()
        for b in blocks:
            out.extend(data[b * block_size : (b + 1) * block_size])
        return bytes(out[:length])

    num_dir_blocks = (dir_size + block_size - 1) // block_size
    dir_map_blocks = struct.unpack_from(f"<{num_dir_blocks}I", data, dir_map_block * block_size)
    dir_bytes = read_stream(dir_map_blocks, dir_size)
    num_streams = struct.unpack_from("<I", dir_bytes, 0)[0]
    stream_sizes = struct.unpack_from(f"<{num_streams}I", dir_bytes, 4)
    off = 4 + 4 * num_streams
    streams: list[tuple[int, ...]] = []
    for sz in stream_sizes:
        if sz in (0, 0xFFFFFFFF):
            streams.append(())
            continue
        nb = (sz + block_size - 1) // block_size
        streams.append(struct.unpack_from(f"<{nb}I", dir_bytes, off))
        off += 4 * nb

    dbi = read_stream(streams[3], stream_sizes[3])
    mod_info_sz, sec_contrib_sz = struct.unpack_from("<ii", dbi, 24)

    mods: list[tuple[str, str]] = []
    pos = 64
    end_mod = 64 + mod_info_sz
    while pos < end_mod:
        pos += 64
        z1 = dbi.index(b"\x00", pos)
        mname = dbi[pos:z1].decode("utf-8", "replace")
        pos = z1 + 1
        z2 = dbi.index(b"\x00", pos)
        oname = dbi[pos:z2].decode("utf-8", "replace")
        pos = (z2 + 1 + 3) & ~3
        mods.append((mname, oname))

    sc_pos = end_mod
    sc_ver = struct.unpack_from("<I", dbi, sc_pos)[0]
    sc_pos += 4
    sc_end = end_mod + sec_contrib_sz
    entry_sz = 28 if sc_ver == 0xF12EBA2D else 32

    by_crate: dict[str, list[int]] = defaultdict(lambda: [0, 0, 0])
    while sc_pos + entry_sz <= sc_end:
        sec, _pad, _off, size, _chars, mod_idx = struct.unpack_from("<HHiiiH", dbi, sc_pos)
        sc_pos += entry_sz
        if size <= 0 or not (0 <= mod_idx < len(mods)):
            continue
        mname, oname = mods[mod_idx]
        base = (oname or mname).replace("\\", "/").split("/")[-1]
        if base.startswith("lib") and ".rlib" in base:
            crate = base[3:].split("-")[0]
        elif ".rlib" in base:
            crate = base.split("-")[0]
        elif ".rcgu.o" in base:
            crate = base.split(".")[0].split("-")[0]
        else:
            crate = base
        by_crate[crate][0] += size
        if sec == 1:
            by_crate[crate][1] += size
        elif sec == 2:
            by_crate[crate][2] += size

    return {k: {"total": v[0], "text": v[1], "rdata": v[2]} for k, v in by_crate.items()}


def inspect_exe(exe: Path) -> dict:
    pdb = exe.with_name(exe.stem.replace("-", "_") + ".pdb")
    return {
        "exe": str(exe),
        "bytes": exe.stat().st_size,
        "sections": parse_pe_sections(exe),
        "crates": parse_pdb_crates(pdb),
    }


def fmt_mb(n: int) -> str:
    return f"{n / 1048576:.2f} MB"


def main() -> int:
    ap = argparse.ArgumentParser(description="Report mossdl-ui.exe size and per-crate PDB breakdown")
    ap.add_argument("exe", nargs="?", default=str(DEFAULT_EXE))
    ap.add_argument("--save", help="Write JSON snapshot to path")
    ap.add_argument("--diff", help="Compare against a saved baseline JSON")
    ap.add_argument("--top", type=int, default=20, help="Number of crates to display")
    args = ap.parse_args()

    exe = Path(args.exe)
    if not exe.is_file():
        print(f"Binary not found: {exe}", file=sys.stderr)
        return 1

    rep = inspect_exe(exe)
    base = json.loads(Path(args.diff).read_text(encoding="utf-8")) if args.diff else None

    delta_str = ""
    if base:
        d = rep["bytes"] - base["bytes"]
        sign = "+" if d >= 0 else ""
        delta_str = f"  ({sign}{d / 1048576:.2f} MB vs baseline)"
    print(f"=== {exe.name}: {rep['bytes']:,} bytes ({fmt_mb(rep['bytes'])}){delta_str} ===")
    for sec, sz in rep["sections"].items():
        bd = ""
        if base and sec in base.get("sections", {}):
            d = sz - base["sections"][sec]
            bd = f"  ({d / 1048576:+.2f} MB)"
        print(f"  {sec:10s} {sz:12,d}  ({fmt_mb(sz):>9s}){bd}")

    if rep["crates"]:
        print(f"\nTop {args.top} crates (from PDB):")
        print(f"  {'CRATE':32s} {'TOTAL':>9s} {'.text':>9s} {'.rdata':>9s}" + ("  DELTA" if base else ""))
        ranked = sorted(rep["crates"].items(), key=lambda kv: -kv[1]["total"])[: args.top]
        for crate, v in ranked:
            bd = ""
            if base:
                prev = base.get("crates", {}).get(crate, {}).get("total", 0)
                bd = f"  {(v['total'] - prev) / 1048576:+.2f} MB"
            print(f"  {crate:32s} {fmt_mb(v['total']):>9s} {fmt_mb(v['text']):>9s} {fmt_mb(v['rdata']):>9s}{bd}")

    if args.save:
        out = Path(args.save)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(rep, indent=2), encoding="utf-8")
        print(f"\nSaved snapshot to {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
