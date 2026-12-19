# Custom Slim FFmpeg Build Spec (LGPLv3+)

## Current Status
MossDL currently keeps **pinned `imageio-ffmpeg` 0.8.2 wheels** (`engine/ffmpeg_wheels.py`) as an on-demand SHA-256-verified download:
- Adds **0 MB** to the MossDL installer.
- Downloads ~38.9 MB (~60+ MiB unpacked) on Windows x64 when a user opts into FFmpeg.
- Full codec coverage reduces edge-case breakage across `yt-dlp` sites.

## When to Adopt a Custom Slim Build
Adopt [scripts/build_slim_ffmpeg.sh](../scripts/build_slim_ffmpeg.sh) only if MossDL switches to **pre-bundling FFmpeg inside the installer** for zero-download merging (~15–20 MB unpacked vs. ~60+ MiB). Note that **merging speed will not change** (`-c copy` is disk/I/O-bound); native parallel HLS segment downloading is already handled by `transfer-core`'s `hls_download` RPC.

## Verified FFmpeg Surface Across MossDL
- **`ffprobe`:** 0 call sites (not needed).
- **Video encoders:** 0 call sites (never re-encodes video).
- **Test-only note:** `tests/test_media_tagging.py` and `tests/integration/test_media_e2e.py` use `lavfi` / `libx264` only to synthesize test fixtures. Keep `libx264` **out** of production builds so FFmpeg stays **LGPLv3+** (no `--enable-gpl` / `--enable-nonfree`).
- **Critical non-obvious flags included in the script:**
  - `--enable-muxer=ipod` (required for `.m4a` / `.m4b` output!)
  - `--enable-muxer=opus` (required for `.opus` output!)
  - Minimal `libavfilter` (`aresample`, `aformat`, `abuffer`, `abuffersink`) required by the `ffmpeg` CLI for sample-format/layout conversion when encoding `libmp3lame`, `flac`, or `libopus`.
  - `--enable-bsf=aac_adtstoasc` (explicitly used in `engine/media_tools.py:363`).
  - Per-OS TLS: `schannel` (Windows), `securetransport` (macOS), `mbedtls` (Linux, Apache-2.0 compatible under `--enable-version3`).

## Licensing & Distribution
- Output binary license: **LGPLv3+** (100% compatible with MossDL's `GPL-3.0-or-later`).
- Components: FFmpeg core (`--enable-version3`, no `--enable-gpl`/`--enable-nonfree`), `libmp3lame` (LGPLv2+), `libopus` (BSD-3-Clause), `zlib` (zlib), OS TLS / `mbedtls`.
- Keep signing consistent with MossDL's existing release flow: publish custom FFmpeg binaries as GitHub Release assets with `SHA256SUMS.txt` (do **not** route third-party binaries through `.signpath/binaries.xml`, which enforces MossDL PE metadata).
