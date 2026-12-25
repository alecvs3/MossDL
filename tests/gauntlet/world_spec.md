# Clean-Room World Specification (Download Site Authoring Brief)

You are building a **realistic, awkward, real-world-style local download website** running on `127.0.0.1` to test a general-purpose desktop download manager.

**Rules:**
- Do **NOT** read any download-manager source code (`engine/`, `src-tauri/`, `src/`, `plugins/`, `tests/`). Build strictly from your knowledge of how messy, frustrating, realistic download sites work on the real web.
- Use only Python standard library (`http.server`, `socket`, `threading`, `zipfile`, `hashlib`, `json`, `urllib`, `time`, `html`, etc.) plus optional helpers from `tests.gauntlet.adv_server` if helpful (never required).
- Everything must run 100% locally on `127.0.0.1` with zero external internet requests, zero copyrighted files (generate deterministic dummy bytes with `random.Random(seed).randbytes(...)`), and complete cleanly within ~30 seconds when a well-behaved client downloads the target.

## Required Module Interface (`world.py`)

Each scenario lives in its own folder under `scratch/gauntlet/blind_worlds/<world_id>/world.py` and exports:

```python
def create_world(seed: int = 1, server_log_path: Path | None = None) -> WorldHandle:
    ...
```

Where `WorldHandle` has:
- `manifest: dict` (JSON-serializable):
  - `world_id: str` — short lowercase slug (e.g. `"sketchy_mod_portal"`)
  - `title: str` — plain-English user goal (e.g. `"Download PixelCraft Modpack v2.4 Windows ZIP"`)
  - `entry_url: str` — starting landing page URL on `http://127.0.0.1:<port>/...`
  - `direct_download: dict` — direct escape-hatch for verifying the payload & testing transfer/extraction independently of page crawling:
    - `url: str` — URL that serves the real file (or list of `urls` for multi-part archives)
    - `headers: dict[str, str]` (optional — e.g. `Referer` or custom header required by the download endpoint)
    - `cookies: dict[str, str]` (optional — session/token cookies required by the download endpoint)
    - `filename: str` (optional — expected downloaded filename before extraction)
  - `auto_extract: bool` — `True` if the downloaded payload is an archive (`.zip`, multi-part `.zip.001..N`, etc.) whose contents should be extracted and checked; `False` if the downloaded file itself is checked.
  - `expected_files: dict[str, dict]` — ground-truth oracle mapping relative path (or filename) to `{"size": int, "sha256": str}` (lowercase hex SHA-256).
    - If `auto_extract` is `False`: map the final downloaded filename to its `{size, sha256}`.
    - If `auto_extract` is `True`: map each expected extracted file's relative POSIX path (e.g. `"mod/readme.txt"`, `"mod/data.bin"`) to its `{size, sha256}`.
  - `expected_outcome: str` — `"complete"` (default) if a capable download manager should succeed, or `"needs_user"` / `"failed"` only if the site intentionally presents an unavoidable barrier.
  - `expected_error_patterns: list[str]` (optional) — regex patterns if `expected_outcome != "complete"`.
  - `notes: str` — short human description of what makes this site realistic/awkward.
- `close() -> None` — cleanly shuts down all local servers/threads without hanging.

## Important Quality Requirements
1. **Genuinely solvable by a real user/client:** The intended download MUST be reachable from `entry_url` (and via `direct_download`) and produce the exact bytes declared in `expected_files`.
2. **Fast enough for automated runs:** Keep countdowns/delays realistic but bounded (e.g., 1–4 seconds, not 60 seconds) and payloads compact (e.g., 64 KB – 2 MB) so full E2E runs stay fast.
3. **Wire logging (optional but helpful):** If `server_log_path` is provided, append one JSON line per HTTP request:
   `{"epoch_ms": int, "level": "INFO"|"WARN", "tier": "server", "subsystem": "gauntlet:server", "message": "GET /path -> 200", "context": {...}}`.
