<div align="center">

<a href="https://github.com/alecvs3/MossDL">
  <img src="src/figma/assets/brand/mossdl-logo.svg" width="80" height="80" alt="MossDL logo: a moss-covered Earth with a download arrow badge">
</a>

<h1>MossDL</h1>

<!-- languages -->
<p><strong>English</strong> · <a href="docs/readme/es.md">Español</a> · <a href="docs/readme/fr.md">Français</a> · <a href="docs/readme/de.md">Deutsch</a> · <a href="docs/readme/pt-BR.md">Português (Brasil)</a> · <a href="docs/readme/zh-Hans.md">简体中文</a> · <a href="docs/readme/ja.md">日本語</a></p>
<!-- /languages -->

<p>MossDL (short for MossDownloader) is a free, open-source, cross-platform <strong>download manager</strong> for Windows, macOS, and Linux — zero Java, zero Electron, zero adware. Drop any link — 95 native file hosts, 3,194+ video/audio/gallery sites (bundled <code>yt-dlp</code> &amp; <code>gallery-dl</code>), cloud folders, or direct URLs — and pull it at full speed with our #1 benchmarked Rust engine (<strong>4.17× faster than IDM</strong> on 1 GiB files, <strong>21.3×</strong> on 100-file batches, <strong>4.64× faster than JDownloader 2</strong>), pure-Rust RAR/7z/ZIP auto-extraction, and per-download WireGuard VPN.</p>

<p>
  <a href="https://github.com/alecvs3/MossDL/releases/latest"><strong>Download</strong></a> ·
  <a href="https://mossdownloader.com">Website</a> ·
  <a href="#browser-extension">Browser extension</a> ·
  <a href="#privacy">Privacy</a> ·
  <a href="#building-from-source">Build from source</a>
</p>

<p>
  <a href="https://github.com/alecvs3/MossDL/releases/latest"><img alt="Latest release" src="https://img.shields.io/github/v/release/alecvs3/MossDL?include_prereleases&label=release"></a>
  <a href="LICENSE"><img alt="License: GPL-3.0-or-later" src="https://img.shields.io/badge/license-GPL--3.0--or--later-blue"></a>
  <img alt="Platforms: Windows, macOS, and Linux" src="https://img.shields.io/badge/platform-Windows%20%7C%20macOS%20%7C%20Linux-informational">
  <a href="https://github.com/alecvs3/MossDL/actions/workflows/ci.yml"><img alt="CI" src="https://img.shields.io/github/actions/workflow/status/alecvs3/MossDL/ci.yml?label=CI"></a>
  <a href="https://github.com/alecvs3/MossDL/releases/latest"><img alt="VirusTotal release scans" src="https://img.shields.io/badge/VirusTotal-every%20release%20scanned-394eff"></a>
  <a href="https://discord.gg/EfgvaACc6m"><img alt="Join MossDL on Discord" src="https://img.shields.io/badge/Discord-Join%20us-5865F2?logo=discord&amp;logoColor=white"></a>
  <a href="https://github.com/alecvs3/MossDL/stargazers"><img alt="GitHub stars" src="https://img.shields.io/github/stars/alecvs3/MossDL?style=flat&amp;label=stars&amp;color=e3b341"></a>
  <a href="https://github.com/alecvs3/MossDL/releases"><img alt="GitHub release asset downloads" src="https://img.shields.io/github/downloads/alecvs3/MossDL/total?label=release%20downloads&amp;color=2ea44f"></a>
</p>

<picture>
  <source media="(prefers-reduced-motion: reduce)" srcset="docs/brand/demo-poster.png">
  <source media="(max-width: 768px) and (prefers-color-scheme: light)" srcset="docs/brand/demo-light-mobile.webp">
  <source media="(max-width: 768px)" srcset="docs/brand/demo-dark-mobile.webp">
  <source type="image/avif" media="(prefers-color-scheme: light)" srcset="docs/brand/demo-light.avif">
  <source type="image/avif" media="(prefers-color-scheme: dark)" srcset="docs/brand/demo-dark.avif">
  <source media="(prefers-color-scheme: light)" srcset="docs/brand/demo-light.gif">
  <img src="docs/brand/demo-dark.gif" width="880" alt="MossDL finds a mirror in Explore, waits for the countdown, and shows the file’s progress in Downloads.">
</picture>

</div>

> [!NOTE]
> MossDL is early software (v0.4). Release installers are not code-signed yet, so Windows SmartScreen or macOS Gatekeeper will warn you the first time you run one. See [Install](#install) for SHA-256 verification.

[Features](#features) · [Install](#install) · [Comparisons](#how-mossdl-compares) · [Contributing](#contributing) · [Request a site](#requesting-a-site)

> [!IMPORTANT]
> **Download MossDL only from [GitHub Releases](https://github.com/alecvs3/MossDL/releases), [mossdownloader.com](https://mossdownloader.com), the [Chrome Web Store](https://chromewebstore.google.com/detail/mossdl-capture/dknlgnaknfaoflbmobdknjfjdagieccm), or [Firefox Add-ons](https://addons.mozilla.org/firefox/addon/mossdl-capture/).** Lookalike domains and third-party re-uploads are not affiliated with MossDL. Nobody from MossDL will ever ask you to paste a command into PowerShell, Terminal, or the Windows Run box (`Win+R`) to install, verify, or fix the app — any page or message that does is malware. Always verify installers against [`SHA256SUMS.txt`](https://github.com/alecvs3/MossDL/releases/latest) and the VirusTotal links in each release's notes.

## Features

### Faster than IDM, FDM, JDownloader 2, and aria2
- **#1 of 9 benchmarked clients.** Native Rust transfer core (`transfer-core`) with Bi-Directional Factoring v3, aligned direct NVMe writes (`FILE_FLAG_NO_BUFFERING`), and adaptive connection reuse (8 connections by default, up to 32) hit **1,206.2 MiB/s** on 1 GiB single files (**4.17× faster than IDM**, **4.64× faster than JDownloader 2**) and **2.12 s** on 100 × 10 MiB batches (**21.3× faster than IDM**). See the [9-client table](#how-mossdl-compares).
- **Drop-proof pause & resume.** Checkpointed transfers recover forced 16 MiB connection drops at **776.2 MiB/s** (3/3 verified, vs 0/6 timed out on JDownloader 2 and aria2) and resume automatically after restarts.
- **Your limits & integrity checks.** Global speed caps, concurrency, retries, timeouts, plus automatic SHA-256 hashing and MD5/SHA-1 verification against host-published checksums.

### Download from 95+ file hosts and 3,194+ media sites
- **95 native provider plugins** for file hosts, cloud drives, mod lockers, and archives — including MEGA (local Rust AES-CTR decryption), Google Drive, **OneDrive & SharePoint** public folders, Dropbox, Hugging Face, MediaFire, pixeldrain, Gofile, DataNodes, BuzzHeavier, 1fichier, TeraBox, SwissTransfer, SourceForge, Modrinth, WeTransfer, and Internet Archive ([full searchable directory](https://mossdownloader.com/supported-sites/)).
- **Bundled `yt-dlp`, `yt-dlp-ejs`, and `gallery-dl` (3,194+ sites).** Grab public video, audio, and image galleries from YouTube, SoundCloud, Bandcamp, Pinterest, and 3,000+ other sites (optional one-click FFmpeg install in Settings → Media for muxing), plus RSS/Atom feeds, S3/open directories, and unencrypted HLS/DASH streams.
- **Explore & button-following.** Paste a link, folder, shortlink, or page — MossDL resolves redirects, clicks through mirror pages, "free download" buttons, and countdowns in a controlled browser, and lets you pick exactly what to download. Every skipped button is logged with the reason.
- **Click'N'Load (CNL / CNL2).** Built-in native Rust listener receives encrypted link containers directly from Click'N'Load buttons.

### Block the ads on the way
- **uBlock Origin's filter lists** (EasyList, EasyPrivacy, uBlock filters and badware, Peter Lowe's list), compiled by Brave's ad-block engine inside the transfer core. Ad links never become download candidates, and ads are hidden in the browser MossDL drives.
- **Works offline from the first run.** A built-in ad-domain list is used until the full lists are fetched; they refresh weekly.

### Choose the connection for each download
- **WireGuard inside the app.** Import a `.conf` and MossDL runs the tunnel itself. There is no WireGuard client or driver to install, you don't need admin rights, and several locations can be active at once.
- **Native VPN providers & Mullvad.** Sign in to Mullvad, NordVPN, IVPN, PIA, OVPN, CyberGhost, IPVanish, Cloudflare WARP, Tailscale, ExpressVPN, Windscribe or Tor directly from Connections.
- **HTTP and SOCKS5 proxies**, plus detection of a system-wide VPN you already use.
- **Nothing goes out the wrong way.** Page crawls, link resolving and icon fetches use the selected connection too. If that connection can't carry a request, the request fails instead of silently going out on your normal connection.
- **Hit a download quota?** MossDL can switch to the next healthy connection. You decide whether proxies, or your direct connection, are allowed in that rotation.

### Captchas, handled or handed back
- **Your choice from setup.** Automatic captcha solving is opt-in during first-run setup and can be toggled or disabled anytime in Settings.
- **Solvers in order:** local OCR for image captchas, an optional audio solver, [FlareSolverr](https://github.com/FlareSolverr/FlareSolverr) if you run it, or a 2Captcha / Anti-Captcha key of your own.
- **Finish it in your own browser.** When a person is needed, MossDL opens the real page in your browser. The extension returns the answer tied to that one download, with a single-use ticket the site never sees.
- **Captchas page.** See what's waiting, what was solved before, and which solvers are available.

### Unpack what you downloaded
- **Pure-Rust parallel archive extraction (`mossdl-archive`)** extracts single-part and multi-part **ZIP, 7z, TAR, gzip, and RAR 1.5–7** archives automatically in a separate sandboxed worker (no WinRAR or 7-Zip required). Output goes to a staging folder first and is only moved into place once extraction succeeds.
- Optional [7-Zip](https://www.7-zip.org/) fallback is only needed for legacy RAR 1.3/1.4 archives.

### A desktop app that behaves like one
- **Cross-platform: Windows 10/11 (x64), macOS (Apple Silicon & Intel), and Linux (x64)** — native Rust + Tauri (no JVM, no Electron, no adware bundles), Mica styling on Windows 11, 26 languages with live switching, interactive onboarding tours, five themes (Midnight, Graphite, Indigo, Evergreen and Daylight) or Match System, adjustable interface scale and row density.
- Explorer-style customizable column headers with an integrated inline filter, tray icon, launch on startup, notifications with sounds, rebindable keyboard shortcuts, an optional clipboard watcher, and a History page that keeps finished downloads across restarts.

<p align="center">
  <img src="docs/brand/feature-downloads.png" width="49%" alt="Downloads: a package downloading over several connections">
  <img src="docs/brand/feature-explore.png" width="49%" alt="Explore: every file, button and mirror on a page as one tree">
  <img src="docs/brand/feature-following.png" width="49%" alt="Following a download button through a countdown with the ads blocked">
  <img src="docs/brand/feature-connections.png" width="49%" alt="Connections: WireGuard locations and Mullvad cities per download">
  <br>
  <img src="docs/brand/feature-captchas.png" width="66%" alt="Captchas: solved automatically when allowed, or handed to your browser">
</p>

## Install

**Windows 10/11 (x64), macOS (Apple Silicon & Intel), and Linux (x64).**

1. Download the latest installer for your platform from [GitHub Releases](https://github.com/alecvs3/MossDL/releases/latest):
   - **Windows:** `MossDL_<version>_x64-setup.exe` or `.msi` (per-user, no admin rights required)
   - **macOS:** `.dmg` (`aarch64` for Apple Silicon or `x64` for Intel)
   - **Linux:** `.AppImage`, `.deb`, or `.rpm`
2. Verify your download against [`SHA256SUMS.txt`](https://github.com/alecvs3/MossDL/releases/latest) and run it.
3. Optional: install the [browser extension](#browser-extension), and [7-Zip](https://www.7-zip.org/) if you download RAR archives.

> [!IMPORTANT]
> **Release installers are not code-signed yet.** On Windows, SmartScreen will show "Windows protected your PC" — choose **More info → Run anyway** only if you downloaded the file from this repository's Releases page and verified its hash against [`SHA256SUMS.txt`](https://github.com/alecvs3/MossDL/releases/latest). On macOS, you may need to allow the app in **System Settings → Privacy & Security**.

### Code signing policy

Trusted Authenticode / notarized code signing is not yet active on release builds; every release is built reproducibly from this repository's source on GitHub-hosted runners and published with `SHA256SUMS.txt`. Roles and signing scope once enabled: [code signing policy](docs/CODE_SIGNING_POLICY.md). Privacy: [privacy policy](docs/PRIVACY.md).

**Updates.** Settings → Updates checks for a new version only when you click it.

## Browser extension

**MossDL Capture** sends downloads from your browser to the app. It works in Chrome, Edge and Firefox.

- Right-click any link, a text selection, or the page: *Download with MossDL*, *Capture All Links on Page*, *Capture Page Media / Video*.
- Optionally takes over downloads the browser starts, spots HLS/DASH streams, and strips tracking parameters from links.
- *Sync session* shares one site's cookies with MossDL, so the app can download from that site as you are signed in there.
- Finishes captchas that MossDL hands to your browser (see [Captchas](#captchas-handled-or-handed-back)).

The extension talks only to the MossDL app on your computer, over the browser's native messaging. It does not contact any other server.

Install from the [Chrome Web Store](https://chromewebstore.google.com/detail/mossdl-capture/dknlgnaknfaoflbmobdknjfjdagieccm) (Chrome and Edge), [Firefox Add-ons](https://addons.mozilla.org/firefox/addon/mossdl-capture/), directly in the app under **Settings → Browser extension**, or from source with `npm run browser:install`.

## Privacy

MossDL has **no analytics, no crash reporting and no accounts**. Its logs are written to your own disk, with passwords, cookies, tokens and signed URLs removed before anything is recorded.

Apart from the downloads you ask for, this is every host MossDL contacts on its own, and when:

| When | Host | Why | Turn it off |
|---|---|---|---|
| Weekly, on your selected connection | `easylist.to`, `ublockorigin.github.io`, `pgl.yoyo.org` | Refresh the ad-blocking filter lists (about 4 MB) | Settings → **Full filter lists** (the built-in list is used instead) |
| When a site is shown in the list | That site itself | Fetch its icon. No third-party icon service is used. | n/a |
| When you sign in to Mullvad | `api.mullvad.net` | Register a device key and fetch the list of relays | Don't sign in |
| When you install the solver browser | `api.github.com` (Clearcote releases) | Download the browser used for Explore and captchas | Don't install it |
| When you click "Check for updates" | Update feed | Check for a newer version | Don't click it |
| Only if you enable automatic captcha solving **and** the audio solver | `api.wit.ai` | Speech-to-text for audio captchas: the captcha's audio clip is sent | Settings → Captcha → **Audio solver / speech-to-text** |
| Only if you enter your own API key | `2captcha.com` / `api.anti-captcha.com` | Paid captcha solving | Leave the key empty |

**Connections and leaks.** Every request MossDL makes goes out on the connection you selected, including page crawls, link resolving and icon fetches. If that connection is down, the request fails instead of going out on your normal connection. The one exception is quota rotation: by default, when a host's download quota is reached, MossDL may move that download to another healthy connection, **including your direct one**. If you depend on a VPN, turn off **Connections → Settings → Allow falling back to Direct**.

**Secrets.** Mullvad account numbers, WireGuard keys, proxy passwords and API keys are kept in your OS credential store (Windows Credential Manager, macOS Keychain, or Linux Secret Service), not in plain-text settings.

The full [privacy policy](docs/PRIVACY.md) says the same, for the app and the browser extension.

## How MossDL compares

<a href="https://mossdownloader.com/compare/">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/brand/bench-1g-dark.webp">
    <img src="docs/brand/bench-1g-light.webp" width="900" alt="MossDL v0.2.0 led nine clients at 1,206.2 MiB/s on a local 1 GiB download. It won four tests and placed fifth with an 8 MiB/s cap.">
  </picture>
</a>

In our reproducible 9-client Windows 11 NVMe benchmark (SHA-256 verified, default client settings), MossDL ranked **#1 of 9** on every unthrottled workload:

| Rank (1 GiB) | Download Manager | 1 GiB Single | 100 × 10 MiB Batch | Forced 16 MiB Drops | 150 ms Latency | Rate-Limited (8 MiB/s) |
|---:|---|---:|---:|---:|---:|---:|
| **#1** | **MossDL (0.2.0)** | **1,206.2 MiB/s (0.85 s)** | **471.3 MiB/s (2.12 s)** | **776.2 MiB/s (0.33 s)** | **412.6 MiB/s (0.62 s)** | 7.8 MiB/s (33.02 s) |
| #2 | Mister Download Manager (0.5.2) | 895.9 MiB/s (1.14 s) | 225.1 MiB/s (4.44 s) | 213.7 MiB/s (1.20 s) | 135.6 MiB/s (1.89 s) | 7.9 MiB/s (32.36 s) |
| #3 | Xtreme Download Manager (9.0.12) | 705.9 MiB/s (1.45 s) | 57.5 MiB/s (17.38 s) | 32.9 MiB/s (7.79 s) | 265.7 MiB/s (0.96 s) | 7.9 MiB/s (32.51 s) |
| #4 | Free Download Manager (6.36.0) | 567.7 MiB/s (1.80 s) | 180.7 MiB/s (5.53 s) | 110.3 MiB/s (2.32 s) | 266.9 MiB/s (0.96 s) | 7.9 MiB/s (32.50 s) |
| #5 | AB Download Manager (1.11.4) | 365.4 MiB/s (2.80 s) | 71.0 MiB/s (14.08 s) | 119.5 MiB/s (2.14 s) | 192.9 MiB/s (1.33 s) | 7.9 MiB/s (32.23 s) |
| #6 | Internet Download Manager (6.43.19) | 288.9 MiB/s (3.54 s) | 22.1 MiB/s (45.24 s) | 158.0 MiB/s (1.62 s) | 228.9 MiB/s (1.12 s) | 7.6 MiB/s (33.53 s) |
| #7 | JDownloader 2 (2.0 r50639) | 260.1 MiB/s (3.94 s) | 212.5 MiB/s (4.71 s) | Failed (0/6) | 216.0 MiB/s (1.19 s) | 1.0 MiB/s (256.48 s) |
| #8 | Motrix (1.8.19 / aria2 1.36.0) | 233.3 MiB/s (4.39 s) | 141.9 MiB/s (7.05 s) | 208.9 MiB/s (1.23 s) | 168.1 MiB/s (1.52 s) | 6.6 MiB/s (38.86 s) |
| #9 | aria2 (reference, 1.37.0) | 214.5 MiB/s (4.77 s) | 226.0 MiB/s (4.43 s) | Failed (0/6) | 173.9 MiB/s (1.47 s) | 1.0 MiB/s (256.01 s) |

*Methodology: Interleaved runs against a local Windows 11 NVMe server (Ryzen 7 7840HS, WD_BLACK SN7100X NVMe, CPU-isolated, default client settings, `FILE_FLAG_NO_BUFFERING` direct NVMe writes on MossDL). Real-world CDN/hoster speeds depend on remote throttling, though MossDL `v0.4.0` ships the same Rust `transfer-core` engine with additional skip-probe fast start. Raw CSV/JSON and paired 7/7 head-to-head data vs Mister DM 0.5.2 (1.13×–6.01×): [mossdownloader.com/fastest-download-manager/](https://mossdownloader.com/fastest-download-manager/), [mossdownloader.com/compare/](https://mossdownloader.com/compare/), and [benchmark/METHODOLOGY.md](benchmark/METHODOLOGY.md).*

- **[MossDL vs IDM](https://mossdownloader.com/idm-alternative/):** **4.17×** faster on 1 GiB files, **21.3×** faster on 100-file batches, **4.91×** faster under connection drops, **1.80×** under 150 ms latency — free GPL-3.0 on Windows, macOS & Linux (vs $24.95+ Windows-only), with 87 native host plugins (incl. OneDrive & SharePoint), bundled `yt-dlp`/`gallery-dl`, and per-download WireGuard.
- **[MossDL vs JDownloader 2](https://mossdownloader.com/jdownloader-alternative/):** **4.64×** faster on 1 GiB files, **2.22×** faster on batches, **7.8×** faster on rate-limited hosts (1.0 vs 7.8 MiB/s), **3/3 vs 0/6** forced drop recovery — native Rust with **no Java/JVM overhead** and **no adware-bundled installer**, plus Click'N'Load (CNL2), auto-CAPTCHA solving, and uBlock Origin filtering.
- **[MossDL vs Mister Download Manager (MDM)](https://mossdownloader.com/mister-download-manager-alternative/):** Separate open-source GPL-3.0 Rust projects (`MossDL ≠ MDM`). MossDL won **7/7** paired scenarios vs MDM `0.5.2` (1.13×–6.01×; fresh re-run vs MDM `0.6.0` planned) with 87 hosters, auto-CAPTCHA, and per-task WireGuard.

**Honest trade-offs — pick something else if:**
- **You need BitTorrent or magnet links.** Use [qBittorrent](https://github.com/qbittorrent/qBittorrent) or FDM.
- **You need headless CLI scripting or Docker/NAS remote control.** Use standalone [yt-dlp](https://github.com/yt-dlp/yt-dlp) for scripted media (MossDL already **bundles** `yt-dlp`, `yt-dlp-ejs`, and `gallery-dl` for GUI downloads across 3,194+ sites), or `aria2` / JDownloader 2 (`MyJDownloader`) for headless/NAS queues.
- **You need `.dlc`/`.ccf`/`.rsdf` container decryption or obscure legacy hoster plugins.** JDownloader 2 still has a larger legacy plugin catalog (MossDL supports Click'N'Load CNL/CNL2).
- **You need DRM-protected or encrypted streams.** MossDL deliberately skips them.

## Building from source

MossDL has three parts: a **Tauri** desktop shell with a React UI (`src-tauri/`, `src/`), a **Rust** workspace (`src-tauri/crates/`) with the front-door control plane & Click'N'Load listener (`crates/control-plane/`), transfer core (`crates/transfer-core/`), sandboxed archive worker (`crates/archive-worker/`), and browser native-messaging host (`crates/native-host/`), and a **Python** engine (`engine/`, `plugins/`) spawned lazily for site scrapers, plugins, and browser/captcha orchestration.

**Prerequisites:**
- [Node.js](https://nodejs.org/) 22.6 or newer (the UI tests use `--experimental-strip-types`)
- [Rust](https://rustup.rs/) stable, plus the [Tauri prerequisites](https://v2.tauri.app/start/prerequisites/) for your OS (on Windows: MSVC toolchain, Visual Studio C++ Build Tools, and WebView2)
- [Python](https://www.python.org/) 3, available on `PATH` as `python`

```powershell
git clone https://github.com/alecvs3/MossDL.git
cd MossDL
npm install
python -m pip install -r requirements.txt

# Build the Rust helper binaries (transfer core, archive worker, native messaging host)
cargo build --manifest-path src-tauri/Cargo.toml -p transfer-core -p archive-worker -p mossdl-native-host

# Run the app with hot reload
npm run tauri dev
```

Optional engine extras: `patchright` (drives the browser that Explore and the captcha solvers use) and `ddddocr` (local OCR for image captchas).

**Before you open a pull request**, run the quick quality gate. It type-checks and builds the UI, runs the Python, UI and Rust tests, and runs the duplication and dead-code checks:

```powershell
python scripts/check_all.py --profile fast
```

**Release builds** (installers, packaged extensions, update metadata): `scripts/release.ps1`. The header of that script lists the optional signing and update environment variables.

## Contributing

Bug reports, fixes and new site plugins are welcome.

- Read [CONTRIBUTING.md](CONTRIBUTING.md) and keep changes small and focused.
- To improve a translation, follow the [README and homepage translation guide](docs/readme/TRANSLATING.md).
- `python scripts/check_all.py --profile fast` must pass with zero errors.
- Open an [issue](https://github.com/alecvs3/MossDL/issues/new/choose) before starting on large changes.
- Security problems: please report them privately as described in [SECURITY.md](SECURITY.md), not in a public issue.

## Requesting a site

If a site doesn't work, [request a plugin](https://github.com/alecvs3/MossDL/issues/new?template=plugin_request.yml) and include an example link and what happens now.

To write one yourself, most sites need only a declarative `recipe.jsonc` and no code. Start with

```powershell
python -m engine.cli plugin scaffold example-host --host example.com
python -m engine.cli plugin test example-host
```

and read the [plugin SDK](PLUGIN_SDK.md). Plugins run in separate processes, only reach the hosts their manifest declares, and never choose where files are written.

## Acknowledgements

MossDL is built on the work of these projects:

- [Tauri](https://tauri.app/), the desktop shell and updater, with [React](https://react.dev/), [Vite](https://vite.dev/), [TypeScript](https://www.typescriptlang.org/) and [Tailwind CSS](https://tailwindcss.com/)
- [Tokio](https://tokio.rs/) and [reqwest](https://github.com/seanmonstar/reqwest), which run the transfer core's async networking
- [rusqlite](https://github.com/rusqlite/rusqlite) (SQLite WAL state store) and [scraper](https://github.com/rust-scraper/scraper) (HTML/DOM parsing) in the Rust control plane and transfer core
- [boringtun](https://github.com/cloudflare/boringtun) (WireGuard protocol) and [smoltcp](https://github.com/smoltcp-rs/smoltcp) (TCP/IP stack) for the in-app tunnels
- [adblock-rust](https://github.com/brave/adblock-rust) by Brave, running the filter lists from [uBlock Origin](https://github.com/gorhill/uBlock) / [uAssets](https://github.com/uBlockOrigin/uAssets), [EasyList and EasyPrivacy](https://easylist.to/) and [Peter Lowe's list](https://pgl.yoyo.org/adservers/)
- [sevenz-rust2](https://github.com/hasenbanck/sevenz-rust2), [zip](https://github.com/zip-rs/zip2), [tar-rs](https://github.com/alexcrichton/tar-rs) and [flate2](https://github.com/rust-lang/flate2-rs) for archives, and [7-Zip](https://www.7-zip.org/) (yours, for RAR)
- [RustCrypto](https://github.com/RustCrypto) (SHA-2, SHA-1, MD5, AES) and [PyCryptodome](https://www.pycryptodome.org/) for checksums, MEGA decryption and WireGuard keys
- [HTTPX](https://www.python-httpx.org/), [PySocks](https://github.com/Anorov/PySocks) and [keyring](https://github.com/jaraco/keyring) in the Python engine
- [Patchright](https://github.com/Kaliiiiiiiiii-Vinyzu/patchright) and the [Clearcote](https://github.com/clearcotelabs/clearcote-browser) browser, [ddddocr](https://github.com/sml2h3/ddddocr) and [FlareSolverr](https://github.com/FlareSolverr/FlareSolverr) for captchas
- [Buster](https://github.com/dessant/buster), whose approach the audio captcha solver follows

Full list of licences: [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).

## License

MossDL is free software, licensed under the [GNU General Public License v3.0 or later](LICENSE) (`GPL-3.0-or-later`).
