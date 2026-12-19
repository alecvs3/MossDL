# Direct CDP Transport vs. Patchright/Playwright (ADR)

## Decision
**Keep `patchright` (Clearcote/Chrome) and `playwright` (Camoufox) as the default browser transports.** Do not replace Patchright with an ad-hoc direct-CDP client yet.

## Verified Evidence (2026-12-19)
- **Stealth invariant (Cloudflare Turnstile):**
  - `playwright 1.57.0` calls `Runtime.enable` on Chromium pages (`driver/package/lib/server/chromium/crPage.js:422,623`), exposing a known anti-bot detection side channel (`Runtime.consoleAPICalled` / `ExecutionContextCreated`).
  - `patchright 1.62.3` (`driver/package/lib/coreBundle.js`) explicitly avoids `Runtime.enable`, uses `Page.createIsolatedWorld` (`grantUniveralAccess: true`), omits `--enable-automation`, and passes `--disable-blink-features=AutomationControlled`.
- **Camoufox constraint:**
  - Camoufox is Gecko-based and uses Playwright's Firefox/Juggler protocol (`engine/browser_solver.py:1401`, `engine/camoufox_manager.py:261`). Replacing Patchright alone does **not** eliminate the Node.js runtime while Camoufox uses Playwright.
- **Bundle footprint reality:**
  - `scripts/build_engine.py` already strips both ~90 MB `node(.exe)` binaries (fetched on demand by `engine/node_driver_manager.py`) and dev UI assets.
  - Remaining unpacked size after trimming `api.json`, `protocol.yml`, `index.d.ts`, `README.md`: ~10 MB (`patchright`) + ~8 MB (`playwright`), ~6–7 MB compressed total.

## Required Invariants for Any Future Direct-CDP Backend
If MossDL later builds an opt-in experimental CDP adapter for Clearcote-only users (to avoid requiring Node when Camoufox is not installed), it **must** satisfy all of:
1. **Zero `Runtime.enable`:** Track frames via `Page.enable` / `Page.frameNavigated`; evaluate only via `Page.createIsolatedWorld` + `Runtime.evaluate(contextId=...)`.
2. **Trusted clicks inside OOPiF iframes:** `Target.setAutoAttach(flatten=true)` + `DOM.getBoxModel` coordinate mapping + `Input.dispatchMouseEvent` (synthetic JS `el.click()` fails Turnstile).
3. **Full `Fetch` interception parity:** `Fetch.enable`, `Fetch.failRequest`, `Fetch.authRequired` (proxy & HTTP auth), and non-redirect-following POST probing (`route.fetch(max_redirects=0)` + `route.fulfill`, used in `engine/button_follower.py:861-867`).
4. **Isolation:** `Target.createBrowserContext(proxyServer=...)`, `Browser.setDownloadBehavior(eventsEnabled=true)`, `Page.javascriptDialogOpening` auto-dismiss, and popup target discovery.
5. **Canary gate before default cutover:** Must pass `tests/test_button_follower.py`, `tests/test_browser_step.py`, and live Cloudflare Turnstile solves behind a feature flag before changing the default or making Node conditional on Camoufox.
