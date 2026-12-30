# MossDL Sentinel — Layer 3 Live Parallel Canary & HAR Flight Recorder

Layer 3 (`tests/canary/`) verifies live plugin compatibility against real hosts while capping every download probe to **<64 KiB** (`Range: bytes=0-65535` + `Range: bytes=32768-65535`), recording scrubbed HAR 1.2 wire traces, auto-diffing failures against Layer 1 VCR cassettes (`tests/canary/vcr/cassettes/`), and generating an `91/91` (`100%` `plugins/plugins_index.json` coverage) Plugin Health Scorecard.

---

## 1. 3-Bucket Anchor Strategy (`tests/canary/manifest.json`)

Every plugin in `plugins/plugins_index.json` (`>= 86`, currently `91/91`) is mapped to one of three anchor buckets:

1. **`permanent_public`** — Immutable public-domain, OSS, or official sample anchors (e.g. `archive_org`, `huggingface`, `modrinth`, `sourceforge`, `generic`, `media`, `page`, `shortlink`, `discourse`, `wordpress_media`, social/media hosts).
2. **`keep_alive`** — Publicly hosted small test files or stable community/parity mirrors kept alive via periodic canary checks (`mediafire`, `mega`, `gofile`, `pixeldrain`, `transfer.it`, `koofr`, `pcloud`, image hosts, etc.).
3. **`discovery_fallback`** — Ephemeral/volatile uploaders, auth-gated hosts, or wildcard self-hosted patterns (`*chevereto*`, `*owncloud*`). Entries without a valid unauthenticated public anchor carry an explicit `live_status`:
   - `"active"` — Run live through the 4-stage ladder.
   - `"NEEDS_AUTH"` — Requires account/cookie/API credentials (e.g. `terabox`); validated offline in Layer 1 VCR and explicitly reported in the scorecard.
   - `"DEAD_FIXTURE"` — Ephemeral/wildcard host without a stable unauthenticated public fixture; validated offline in Layer 1 VCR and explicitly reported in the scorecard.

---

## 2. 4-Stage `<64 KiB` Assertion Ladder (`tests/canary/ladder.py`)

Each active plugin runs in parallel (`ThreadPoolExecutor(max_workers=8..12)`, default `10`) with a per-hostname `Semaphore(1)` (at most 1 concurrent request per hostname):

1. **`MATCH`** — Verifies `plugins/<id>/manifest.jsonc` matches the anchor URL (`engine.plugins._matches_manifest`).
2. **`RESOLVE`** — Invokes `hooks.<op>(params)` (`resolve`, `metadata` for `media`, `extract_links` for `page`/`shortlink`) in-process via `tests.canary.vcr.replay.isolated_plugin_call` wrapped in `HarRecorder`, and validates the output with `engine.provider_sdk.validate_operation_envelope`.
3. **`FIRST_64K`** — Probes the resolved `direct_url` with `Range: bytes=0-65535` (or a streamed `GET` aborted at 65,536 bytes), asserting HTTP `200`/`206`, non-empty bytes, `!is_html_payload` (`has_html_prefix` / non-HTML `Content-Type`), and magic-byte / `mega-ctr` keystream sanity.
4. **`RESUME_PROOF`** — Sends `Range: bytes=32768-65535` (scaled for <64 KiB assets) asserting HTTP `206 Partial Content`, unless `supports_ranges: false` is declared (recorded explicitly as `no_range`).

---

## 3. HAR Flight Recorder (`tests/canary/har_recorder.py`)

`HarRecorder` intercepts all 5 plugin HTTP layers in pass-through mode with thread-local isolation:
- `engine.http_client.request`
- `engine.route_http.urlopen`
- `urllib.request.urlopen`
- `urllib.request.OpenerDirector.open`
- `curl_cffi.requests.{get,post,request}`

Scrubbed HAR 1.2 files are written to `tests/canary/traces/<plugin>.har.json` (gitignored) with:
- Redirect hops, scrubbed request/response headers, and query parameters
- TLS/impersonation profile (`curl_cffi:chrome131` vs `urllib`)
- `Content-Security-Policy` header and `Set-Cookie` cookie names + attributes (cookie values are never persisted)
- Timing breakdown and a **capped <=4 KiB UTF-8 body snippet**

---

## 4. Failure Classifier & Cassette Auto-Diff (`tests/canary/classifier.py`)

Every failure is classified into one of five categories and auto-diffed against `tests/canary/vcr/cassettes/<plugin>.vcr.json` (status code, content-type, HTML `<title>` / top-level JSON keys):

- **`DEAD_FIXTURE`** — HTTP `404`/`410`, `ProviderMappedError(..., category="not_found")`, or offline/deleted markers.
- **`BOT_CHALLENGE`** — `NeedsCaptcha`, `NeedsUser` challenge/browser handoff, or HTTP `403`/`429`/`503` Cloudflare/Turnstile/hCaptcha/reCAPTCHA/Fastly challenge.
- **`TRANSPORT_REJECTED`** — TLS/ALPN/HTTP2 reset, `WinError 10054`, `curl_cffi` impersonation rejection, non-challenge `403` WAF block, or HTML returned on `FIRST_64K`.
- **`PARSER_BROKEN`** — Selector/regex/JSON key miss (`ProviderUnavailable`, `KeyError`, `AttributeError`, `IndexError`, `ValueError`, empty `resolve()` on HTTP 200). Fix these in `engine/providers/` or `plugins/*/provider.py`.
- **`NEEDS_AUTH`** — Manifest `NEEDS_AUTH`, HTTP `401`/`407`, or login/password/API-key `NeedsUser`.

---

## 5. Usage

```bash
# Validate 100% manifest coverage and MATCH rules offline
python tests/canary/runner.py --offline-validate

# Run full live parallel scorecard (concurrency 10, max 1 per host)
python tests/canary/runner.py --concurrency 10

# Filter by bucket or plugin(s)
python tests/canary/runner.py --bucket permanent_public --concurrency 8
python tests/canary/runner.py --plugin mediafire,gofile,pixeldrain
```

---

## 6. Optional `httptoolkit-mcp` Interactive MITM Handoff

When `runner.py` flags a plugin with `BOT_CHALLENGE` or `TRANSPORT_REJECTED` and the scrubbed HAR trace alone does not explain the TLS/header/cookie rejection, use the `httptoolkit-mcp` server for live interactive wire inspection:

1. **Start the MITM interceptor**:
   - Call `httptoolkit-mcp::activate_interceptor` (e.g. `interceptorId: "fresh-terminal"` or `"chrome"`).
2. **Attach an intercepted client**:
   - For CLI/Python/Rust reproduction, call `httptoolkit-mcp::intercept_fresh_terminal` and run:
     ```bash
     python tests/canary/runner.py --plugin <plugin_id>
     ```
   - For browser-gated flows (Turnstile/Cloudflare/cookie handoff), call `httptoolkit-mcp::intercept_chrome` and open the anchor URL to inspect exact TLS fingerprint, HTTP/2 pseudo-headers, redirects, `Set-Cookie`, and POST payloads.
3. **Update provider & re-record fixtures**:
   - Patch the provider (`engine/providers/` or `plugins/<id>/provider.py`).
   - Re-run `python tests/canary/runner.py --plugin <plugin_id>` to verify the 4-stage ladder passes and capture a fresh HAR trace.
   - Re-record the scrubbed Layer 1 VCR cassette via `tests/canary/vcr/recorder.py`.
4. **Teardown**:
   - Call `httptoolkit-mcp::deactivate_interceptor` when done.

---

## 7. Live Fixture Discovery & Link-Hunting Playbook

When ephemeral canary anchors expire (`DEAD_FIXTURE` / HTTP 404), use this proven workflow to refresh them reliably without guessing.

### A. Best Acquisition Method by Host Class

| Host Class | Fastest Reliable Method | Verified Working Endpoints / Examples |
| :--- | :--- | :--- |
| **Anonymous Upload File/Image Hosters** | Upload a deterministic 4–64 KiB benign payload (`scripts/e2e_seed_and_verify.py`) or 64×64 PNG to get an instant, guaranteed-live URL. | `buzzheavier` (`PUT w.buzzheavier.com/{name}`), `pixhost` (`POST api.pixhost.to/images`, `content_type=0`), `imgbox`, `imagevenue`. *(Note: `pixeldrain` PUT now requires an API key HTTP 401; `new.fileditch.com` closed anonymous uploads; `krakenfiles` `hs1.krakencloud.net` may time out on 443.)* |
| **Public OSS / Demo / Showcase Anchors** | Target immutable official demo pages, GitHub/Modrinth/HuggingFace/SourceForge/Archive.org releases, or Chevereto's public demo. | `demo.chevereto.com/image/4Mf`, `send.now` official `Demo.zip`, `archive.org`, `modrinth.com/mod/sodium`, `huggingface.co/hf-internal-testing/...`, `sourceforge.net` 7-Zip. |
| **File Lockers & Transfer Services** | Query search engines (`search_web`) with exact `site:` + path-prefix operators matching `plugins/<id>/manifest.jsonc` `path_regex`, targeting benign SFW public archives/software/docs. | `site:akirabox.to`, `site:ddownload.com`, `site:filekeeper.net`, `site:megaup.net`, `site:nitroflare.com/view/`, `site:rapidgator.net/file/`, `site:rootz.so/d/`, `site:sendvid.com`, `site:swisstransfer.com/dl/`, `site:transfer.it/t/`, `site:transfernow.net/dl/`, `site:turbobit.net`, `site:webshare.cz/#/file/`, `site:1024terabox.com/s/`. |
| **Dedicated Status Check APIs** | Prefer lightweight host metadata/check APIs before full page scrapes when validating liveness. | Turbobit: `POST https://app.turbobit.net/api/links/check`; SwissTransfer: `GET https://api.infomaniak.com/1/swisstransfer/links/{uuid}`; NitroFlare/Rapidgator/AkiraBox: `PluginRegistry().enumerate()` / `describe()`. |

### B. Mandatory Verification Rules (Never Trust Search Snippets Alone)

1. **Always verify live with `curl_cffi` (`impersonate="chrome131"`) + `PluginRegistry()` / `mossdl_plugin_cli`:** Search indexes frequently cache expired transfers.
2. **Distinguish live gated pages from 404s:** For Turnstile/timer/account-gated lockers (`akirabox`, `ddownload`, `filekeeper`, `fileditch`, `megaup`, `nitroflare`, `rapidgator`, `terabox`, `turbobit`), a valid live anchor returns HTTP 200 with a real filename/size via `describe()`/`enumerate()` and raises `NeedsUser`/`NeedsCaptcha` on `resolve()` — NOT `not_found`.
3. **Control-test bogus IDs on SPA/WASM hosts:** Some hosts (e.g., `fileditchfiles.me`) return HTTP 200 with a WASM/JS gate *even for nonexistent random IDs*. Always compare a candidate URL against a bogus ID (or alternate mirror like `theditch.st`) to confirm the file actually exists.

### C. Common Pitfalls & Traps Recorded in Production

- **False-offline regexes on Next.js / SPA pages:** Modern Next.js pages (e.g., `transfernow`) embed i18n JSON dictionaries containing `"transfer_not_found_alt":"Transfer not found"` on *every* valid page. Never match raw English error strings globally without scoping to visible DOM / API status.
- **Back-to-back IP rate-limiting during Python vs. Rust parity runs:** Hosts like `1fichier` (60-min IP cooldown), `gofile` (`api.gofile.io/accounts` HTTP 429), and `rootz` (2-min per-IP cooldown) will rate-limit the second runner if Python and Rust hit the same URL 1 second apart. Test rate-limited hosts standalone or space requests apart.
- **HTML attribute ordering drift:** `sendvid` swapped `src` before `id="video_source"` in `<source>`, breaking rigid Python regexes while Rust `scraper` CSS selectors (`#video_source`) kept working. Prefer CSS selectors over attribute-order regexes.
- **Upstream URL & API migrations:** `swisstransfer` migrated new links from `/d/<uuidv4>` (`www.swisstransfer.com/api/links/`) to `/dl/<uuidv7>` (`api.infomaniak.com/1/swisstransfer/links/`); `nova_storage` moved from `/api/file/{id}/info` to `/api/filesystem/{id}?stat`.
- **Permanently dead / parked / login-walled domains:** Verify DNS + redirect target before hunting endlessly:
  - `anontransfer.com` → permanently 301-redirects all paths to an unrelated photography site.
  - `gupload.to` → `NXDOMAIN`; `gupload.xyz` → invalid SSL cert + parked ad-router stub.
  - `iceyfile.com` → YetiShare login/CAPTCHA wall with no guest upload or public directory.
  - `nova_storage` → paid-account-only service with no anonymous public shares.
