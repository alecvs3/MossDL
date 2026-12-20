# Instant Link Detection & Provider Logo Architecture Spec

> **Status**: Proposed Design Spec  
> **Scope**: Build-time `yt-dlp` + Plugin catalog serialization, zero-latency TS/Rust link matcher, privacy-preserving logo resolution, and `AddUrlWindow` / `Explore` UX.

---

## 1. Problem Statement & Current Gaps

Today, when a user types or pastes a URL into `AddUrlWindow` (`src/figma/components/AddUrlWindow.tsx`):

1. **Perceptible Latency on Paste**: `AddUrlWindow` waits for a `350 ms` debounce, then calls `analyzeLink(url)` over IPC to the Python engine (`engine/intake_analysis.py`).
2. **Cold-Start `yt-dlp` Penalty**: If no first-class plugin matches, `intake_analysis.py` calls `_ytdlp_can_handle(url)` (`engine/media_extractor.py`), which lazily imports `yt_dlp` (~400 ms cold start) and linearly scans all ~1,800+ extractors via `ie.suitable(url)`.
3. **Lost Site Identity for `yt-dlp` Links**: When `yt-dlp` matches, `intake_analysis.py` returns a generic `_VIDEO_PROVIDER` rather than the actual site identity (e.g., YouTube, Vimeo, SoundCloud, Instagram, Bilibili), and `src/lib/providerDetection.ts` only hardcodes 17 domains.
4. **Generic Loading States**: During `state === "checking"`, `BatchView` replaces the provider icon with a spinner and `SingleFileView` cannot render a provider badge, capability hints, or cookie/auth guidance until the engine IPC round-trip finishes.

### Goal
Detect any supported plugin or `yt-dlp` URL **instantly (`< 1 ms`) on every keystroke or paste** purely in-memory—without waking Python or making network requests—bringing in the site's **logo, display name, capability badges (folders/playlists/resume), and auth/cookie hints**.

### Architectural Boundary (Tier 1 vs. Tier 2)
Per `AGENTS.md`:
- **Engine (Tier 2)** remains the sole source of truth for download state, redirects, shortlink unwrapping, file metadata, and folder enumeration.
- **Instant Link Detection** is strictly a **read-only static classifier / UI preview**. It never simulates download state or bypasses `analyzeLink()`. Instead, it provides immediate visual identity and hints while `analyzeLink()` runs asynchronously to confirm redirects, filenames, sizes, and folder trees.

---

## 2. Architecture Overview

```mermaid
flowchart LR
    subgraph BuildTime["Build Time (scripts/build_link_catalog.py)"]
        P["plugins/*/manifest.jsonc<br/>(74+ plugins)"] --> GEN["Catalog Compiler"]
        Y["yt_dlp.extractor.gen_extractors()<br/>(~1,800 extractors)"] --> GEN
        C["Curated Overrides<br/>(auth hints, display names, logos)"] --> GEN
        GEN --> ART1["src/generated/linkCatalog.json<br/>(~25-35 KB gzipped)"]
        GEN --> ART2["engine/generated/ytdlp_domains.json<br/>(optional fast pre-filter)"]
    end

    subgraph RuntimeUI["Runtime UI (< 1 ms, Zero Python Wakeup)"]
        ART1 --> MATCH["matchLinkInstant(url)<br/>src/lib/providerDetection.ts"]
        LIVE["ProviderPresentationContext<br/>(runtime/external plugins)"] --> MATCH
        ASSETS["src/figma/assets/providers/*<br/>+ Monogram Fallback"] --> LOGO["resolveProviderLogo()"]
        MATCH --> LOGO
        LOGO --> ADD["AddUrlWindow<br/>(Instant Pill + Batch Icons)"]
        LOGO --> EXP["Explore Address Bar<br/>(Instant Site Badge)"]
    end

    subgraph RuntimeEngine["Runtime Engine (Authoritative Async)"]
        ADD -. "350ms debounce" .-> IPC["analyzeLink(url)"]
        ART2 -. "O(1) skip non-media" .-> IPC
    end
```

---

## 3. Build-Time Serialized Catalog (`scripts/build_link_catalog.py`)

A single deterministic Python generator compiles both first-class plugin manifests and `yt-dlp` extractors into a compact, version-controlled (or prebuild-generated) JSON artifact at `src/generated/linkCatalog.json`.

### 3.1 Introspecting `yt_dlp.extractor.gen_extractors()`

At build time, the script imports `yt_dlp.extractor.gen_extractors()` and processes every extractor class:

1. **Filter Non-Site Extractors**:
   - Skip `GenericIE` (`IE_NAME == "generic"`).
   - Skip abstract/helper extractors with no `_VALID_URL` or `_ENABLED = False`.
   - Flag extractors with `_WORKING = False` as `broken: true` (excluded from the default index unless overridden).

2. **Extract Concrete Domains from `_VALID_URL`**:
   - Parse `_VALID_URL` (string or list of strings) using a dedicated regex-literal domain extractor:
     - Strip scheme prefix (`https?://`), optional subdomains (`(?:www\.|m\.|mobile\.)?`), and port/path suffixes.
     - Expand bounded alternations such as `(?:youtube\.com|youtu\.be|youtube-nocookie\.com)` into individual hostnames.
     - Reject wildcard/unbounded host patterns (`[^/]+`, `.+`, `[\w.-]+` without a fixed eTLD+1) to avoid false positives.
     - Normalize each extracted host to lowercase ASCII (punycode-safe) and derive its **eTLD+1** (using `tldextract` or a lightweight embedded PSL subset) plus any significant subdomain hosts (e.g., `music.youtube.com`, `clips.twitch.tv`, `drive.google.com`).
   - Merge a small curated `EXTRA_DOMAINS` table for extractors whose `_VALID_URL` uses complex regex backreferences or runtime indirection.

3. **Collapse Multi-Extractor Families into Site Records**:
   - `yt-dlp` defines ~1,800 extractor classes, but many belong to the same site (e.g., `YoutubeIE`, `YoutubeTabIE`, `YoutubePlaylistIE`, `YoutubeShortsIE`, `YoutubeLivestreamEmbedIE`, `YoutubeMusicSearchURLIE`).
   - Group by base family key (prefix before `:` in `IE_NAME`, e.g., `youtube:tab` → `youtube`, or shared canonical eTLD+1) into **~950–1,100 unique site entries**.
   - Merging families automatically computes collection capabilities:
     - `supports_playlists = true` if any extractor in the family has `Playlist`, `Channel`, `User`, `Tab`, `Album`, `Set`, `Feed`, `Series`, or `Season` in its `ie_key` / `IE_NAME`.

4. **Detect Auth & Cookie Requirements**:
   - **Automated introspection**:
     - Check `bool(getattr(ie, "_NETRC_MACHINE", None))`
     - Check `bool(getattr(ie, "LOGIN_URL", None))` or overridden `_perform_login`
     - Check `bool(getattr(ie, "_LOGIN_REQUIRED", False))`
   - **Curated `AUTH_HINTS` overlay** (reflecting real-world bot-check / login-wall behavior that `yt-dlp` flags alone don't capture):
     - `cookies_recommended`: `instagram`, `patreon`, `facebook`, `onlyfans`, `fansly`, `pixiv`, `crunchyroll`, `nebula`, `floatplane`, `nicovideo`, `dropout`
     - `optional_cookies`: `youtube` (age-gated / members-only / bot-check), `twitter` / `x` (NSFW / login wall), `tiktok` (rate-limit / region), `twitch` (sub-only VODs), `bilibili` (1080p+ / 4K), `vimeo` (private/passworded), `reddit` (quarantined/NSFW), `soundcloud` (Go+ tracks)
     - `none`: public unauthenticated extractors with no login support.

5. **Infer Category & Logo Key**:
   - `category`: `video` | `audio` | `social` | `livestream` | `gallery` | `other` (inferred from curated top-100 map + `IE_DESC` keyword heuristics such as radio/podcast/music → `audio`, live/stream → `livestream`).
   - `logo_key`: matched automatically against filenames in `src/figma/assets/providers/` plus an explicit alias map (`x` → `twitter`, `youtu.be` → `youtube`, `gdrive` → `google-drive`). Null if no bundled asset exists.

### 3.2 Compiling First-Class Plugins (`plugins/*/manifest.jsonc`)

The same generator reads all 74+ `plugins/*/manifest.jsonc` files (using `engine.plugin_catalog.load_manifest`) and emits a `plugins` table containing:
- `id`, `displayName` (`display_name`), `category`, `hosts`, `schemes` (`match.schemes`), `pathRegex` (`match.path_regex`)
- `capabilities`: `{ folders: bool(capabilities.folders), playlists: bool(capabilities.playlists), resume: bool(capabilities.ranges) }`
- `authHint`:
  - `"api_key"` if `permissions.secrets` is non-empty (e.g., `api_token` in `pixeldrain`)
  - `"optional_cookies"` if `capabilities.accounts` or `capabilities.token` is true
  - `"none"` otherwise
- `logoKey`: normalized `id` (or explicit icon alias)

Catch-all plugins (`hosts == ["*"]`) are excluded from instant branding so they never mask `yt-dlp` or direct files.

### 3.3 Compact Serialized Format & Size Budget

To stay well under **40 KB gzipped** while giving **O(1)** keystroke lookups, the JSON artifact uses an integer-indexed provider table and a flat domain lookup map:

```jsonc
{
  "schemaVersion": 1,
  "ytdlpVersion": "2026.11.18",
  "plugins": [
    {
      "id": "gofile",
      "name": "Gofile",
      "cat": "file-host",
      "hosts": ["gofile.io"],
      "schemes": ["https"],
      "pathRe": "^/d/",
      "caps": 5,         // bitmask: 1=folders, 2=playlists, 4=resume
      "auth": 1,         // enum: 0=none, 1=optional_cookies, 2=cookies_recommended, 3=api_key
      "logo": "gofile"
    }
  ],
  "ytdlp": [
    // Compact tuple or short-key objects: [id, displayName, cat, capsMask, authEnum, logoKey?]
    ["youtube", "YouTube", "video", 6, 1, "youtube"],
    ["instagram", "Instagram", "social", 2, 2, "instagram"],
    ["vimeo", "Vimeo", "video", 6, 1, "vimeo"]
  ],
  "pluginHosts": {
    "gofile.io": [0],
    "pixeldrain.com": [1]
  },
  "pluginWildcards": [
    // Only plugins with glob wildcards like "*.bunkr.*"
  ],
  "ytdlpHosts": {
    "youtube.com": 0,
    "youtu.be": 0,
    "music.youtube.com": 0,
    "instagram.com": 1,
    "vimeo.com": 2
  }
}
```

#### Size Budget Estimate
| Artifact Component | Entries | Raw JSON | Gzipped |
|---|---|---|---|
| `plugins` (74 manifests + host map) | ~75 | ~12 KB | ~3 KB |
| `ytdlp` (deduplicated families, tuple-encoded) | ~1,050 | ~48 KB | ~15 KB |
| `ytdlpHosts` (domain → index map) | ~1,600 | ~38 KB | ~12 KB |
| **Total `src/generated/linkCatalog.json`** | **~1,125 sites** | **~98 KB** | **~30 KB** |

- **CI Guardrail**: `scripts/build_link_catalog.py --check` (wired into `scripts/check_all.py`) fails if:
  1. Gzipped artifact exceeds **40 KB**, or
  2. `plugins/*/manifest.jsonc` changed without regenerating `linkCatalog.json`.

---

## 4. Unified Instant Matcher (`src/lib/providerDetection.ts`)

Upgrade `src/lib/providerDetection.ts` in place (Single Source of Truth per `AGENTS.md`) rather than creating a parallel detector. Preserve backward-compatible `detectProvider()` and `providerLabel()` wrappers while introducing `matchLinkInstant()`.

### 4.1 Exact Return Payload

```ts
export type AuthHint =
  | "none"
  | "optional_cookies"
  | "cookies_recommended"
  | "api_key";

export type LinkCategory =
  | "file-host"
  | "cloud"
  | "video"
  | "audio"
  | "social"
  | "livestream"
  | "gallery"
  | "direct";

export interface InstantLinkMatch {
  kind: "plugin" | "ytdlp" | "direct";
  id: string;
  displayName: string;
  logoUrl: string | null;
  logoKey: string | null;
  category: LinkCategory;
  capabilities: {
    folders: boolean;
    playlists: boolean;
    resume: boolean;
  };
  authHint: AuthHint;
  matchedDomain: string;
  matchConfidence: "exact_path" | "domain" | "fallback";
}
```

### 4.2 Matching Priority & Algorithm (O(1) Average)

Given an input string `rawUrl`:

1. **Fast URL Parse**:
   - Normalize bare host pastes (`rawUrl.startsWith("http") ? rawUrl : "https://" + rawUrl`) with `new URL(...)`. If invalid or non-`http(s)` scheme (except `magnet:`), return `null`.
   - Extract lowercase `hostname` (stripped of trailing `.`), `scheme`, and `pathname`.
   - Compute host suffix chain from most-specific to eTLD+1 (e.g., `["music.youtube.com", "youtube.com"]`, at most 3–4 probes).

2. **Tier 1 — First-Class Plugins** (highest priority):
   - Check runtime external plugins from `ProviderPresentationContext` (if any not in the static bundle), then check `catalog.pluginHosts` along the suffix chain, then `catalog.pluginWildcards`.
   - Mirror `engine/plugins.py:_matches_manifest`:
     - Verify `schemes` (if declared).
     - Verify `pathRe` (precompiled `RegExp` cached on module init). If host matches *and* `pathRe` matches → `matchConfidence: "exact_path"`.
     - If a plugin host matches *without* `pathRe` matching (e.g., user is mid-typing `https://gofile.io/` before pasting `/d/abc`), do **not** falsely claim an exact match; fall through or mark as domain-only hint depending on whether `yt-dlp` also matches.

3. **Tier 2 — Serialized `yt-dlp` Domain Index**:
   - Probe `catalog.ytdlpHosts` along the hostname suffix chain (exact subdomain first, e.g., `clips.twitch.tv`, then `twitch.tv`).
   - O(1) hash lookup (`< 0.05 ms`).
   - Returns `{ kind: "ytdlp", ..., matchConfidence: "domain" }`.

4. **Tier 3 — Generic Direct HTTP / File Fallback**:
   - Inspect `pathname` extension against a shared list of common downloadable extensions (`.zip`, `.rar`, `.7z`, `.tar.gz`, `.iso`, `.exe`, `.dmg`, `.mp4`, `.mkv`, `.mp3`, `.flac`, `.pdf`, `.safetensors`, `.bin`).
   - Returns `{ kind: "direct", id: "direct", displayName: hasFileExt ? "Direct File" : "Web Link", logoUrl: null, capabilities: { folders: false, playlists: false, resume: true }, authHint: "none", matchedDomain: hostname, matchConfidence: "fallback" }`.

### 4.3 TypeScript vs. Rust Placement

- **Primary UI Matcher → TypeScript (`src/lib/providerDetection.ts`)**:
  - Typing/pasting in `AddUrlWindow` and `Explore` executes synchronously in the renderer process in **`< 0.1 ms`** with **zero Tauri IPC overhead** and **zero Python process startup**.
- **Optional Rust Front-Door Mirror (`src-tauri/src/transfer_core/link_catalog.rs`)**:
  - Because `linkCatalog.json` is language-agnostic data, Rust (`src-tauri/` and `mossdl-native-host`) can embed the exact same artifact via `include_str!` when needed for future Rust-side clipboard monitoring or instant browser-extension capture tagging before Python boots.
- **Bonus Python Engine Optimization (`engine/intake_analysis.py`)**:
  - `engine/media_extractor.py` can load the generated `ytdlpHosts` set (~1,600 strings) as an O(1) pre-filter before calling `import yt_dlp` and `gen_extractors()`. Any non-media URL (like a random blog post or direct file) skips the `~400 ms` `yt-dlp` cold import completely!

---

## 5. Privacy-Preserving Logo Resolution Strategy

> **Hard Privacy Invariant**: MossDL **never** sends user-pasted URLs or domains to third-party favicon APIs (`google.com/s2/favicons`, DuckDuckGo icons, Clearbit, etc.) and never renders unrouted remote `<img>` tags that could leak IP/route info outside the user's configured VPN/proxy.

### Three-Tier Resolution (`resolveProviderLogo`)

1. **Tier 1 — Bundled Local Assets (`src/figma/assets/providers/`)**:
   - Already eagerly bundled via Vite `import.meta.glob("./assets/providers/*.{png,svg}", { eager: true, query: "?url", import: "default" })` in `src/figma/icons.tsx` (currently 74 PNGs, ~110 KB total).
   - **Expand bundled coverage** to include the top ~30 `yt-dlp` platforms that don't yet have assets in `src/figma/assets/providers/` (prefer crisp, tiny `< 2 KB` SVGs for new logos):
     - *Already bundled*: `bandcamp`, `dailymotion`, `flickr`, `giphy`, `odysee`, `pinterest`, `rumble`, `streamable`, `tiktok`, `twitch`, `twitter`, `vsco`, `archive_org`.
     - *Add next (~25 high-traffic media icons)*: `youtube`, `instagram`, `vimeo`, `soundcloud`, `reddit`, `bilibili`, `patreon`, `facebook`, `kick`, `vk`, `nicovideo`, `nebula`, `crunchyroll`, `ted`, `loom`, `mixcloud`, `peertube`, `mastodon`, `bluesky`, `threads`, `tumblr`, `newgrounds`, `medal`, `streamja`, `spotify`.
   - Total bundled icons: ~100 assets, covering **>95% of real-world pasted links**.

2. **Tier 2 — Alias Normalization (`logoKey`)**:
   - Multiple domains and extractors map to one canonical asset (`youtu.be` / `music.youtube.com` → `youtube`; `x.com` → `twitter`; `drive.google.com` → `google-drive`; `old.reddit.com` / `v.redd.it` → `reddit`).

3. **Tier 3 — Deterministic Monogram + Category Badge Fallback**:
   - For the ~900+ long-tail `yt-dlp` extractors without a bundled asset, render a crisp `<ProviderMonogram>` SVG badge:
     - 1–2 uppercase initials derived from `displayName` (e.g., `AR` for `ArteTV`, `NH` for `NHK`)
     - Subtle category-accented background tint (e.g., rose for `video`, violet for `audio`, sky for `social`, amber for `livestream`, emerald for `file-host`) with a deterministic hue shift from `hash(id)`.
     - Zero network requests, zero broken-image flashes, consistent look on glass/dark surfaces.

*(Note: The existing `SiteIcon` component backed by the engine's route-isolated favicon cache remains solely for generic web pages after `analyzeLink` confirms `kind === "page"`.)*

---

## 6. UI/UX Design in `AddUrlWindow` & `Explore`

### 6.1 `AddUrlWindow` — Single URL Mode

As soon as `splitPastedLinks(text)` yields 1 URL, compute `const instant = useMemo(() => matchLinkInstant(links[0]), [links])` synchronously (no debounce):

1. **Instant Provider Pill (0 ms, above or inside the preview card)**:
   ```text
   [YouTube Logo] YouTube · Video · Playlists supported     [🍪 Cookies optional ↗]
   ```
   - **Logo + Name**: Rendered immediately from `instant.logoUrl` (or monogram).
   - **Capability Chips**: Compact muted pills for `Folder` (plugins with `capabilities.folders`), `Playlist` (`yt-dlp` with `capabilities.playlists`), or `Resumable`.
   - **Smooth Handoff to `analyzeLink()`**:
     - While `entry.state === "checking"`, the card already shows the provider logo, display name, and editable filename placeholder with a subtle inline spinner (`Checking details…`)—eliminating layout shift and blank waiting states.
     - Once `IntakeAnalysis` arrives, authoritative engine fields (`analysis.file.name`, `analysis.file.size`, `analysis.provider_id` after redirects/shortlinks, or `analysis.kind === "folder"` tree picker) enrich or supersede the instant preview.

2. **Actionable Auth / Cookie Hint Pill**:
   - `authHint === "cookies_recommended"` (amber subtle badge):
     - Label: `Cookies recommended`
     - Tooltip / Click action: **"Share cookies from MossDL Capture"** (triggers/opens the MossDL Capture browser extension cookie-sync hint or Settings → Accounts/Cookies panel, explaining that signing in via the browser extension lets MossDL access private/login-gated content without storing passwords).
   - `authHint === "optional_cookies"` (neutral subtle badge):
     - Label: `Cookies optional` (hover: *"Works publicly; share cookies via MossDL Capture for age-gated, member-only, or higher-quality streams"*).
   - `authHint === "api_key"` (neutral/info badge, shown only if no credential is configured for that provider):
     - Label: `API key optional` → links to Settings → Providers.

### 6.2 `AddUrlWindow` — Batch Paste Mode (`BatchView`)

- Immediately render each row's `<ProviderIcon>` from `matchLinkInstant(entry.url)` **even while `entry.state === "checking"`**, moving the tiny checking spinner to the status subtext rather than hiding the logo.
- Add a compact header summary bar above the batch list:
  - Example: `14 links · 9 Gofile · 4 YouTube · 1 Direct`
  - If any batch items have `cookies_recommended`, show one consolidated banner at the top rather than repeating it per row.

### 6.3 `Explore` Address Bar

- Inside the `Explore` URL input, show a compact leading `[Logo] Display Name` pill computed via `matchLinkInstant(addressBarUrl)`.
- If `kind === "plugin"` or `kind === "ytdlp"`, offer a subtle inline **"Direct download"** button so users who paste a YouTube/Gofile link into Explore by habit can jump straight to native extraction without spinning up a full page scrape.

---

## 7. Plugin Roadmap Bonus: High-Demand Non-`yt-dlp` Sites

`yt-dlp` excels at streaming video/audio/social media, while MossDL's 74 existing plugins focus heavily on file hosters, image hosts, and cloud drives. The following high-demand platforms are **not** well-served by `yt-dlp` and are strong candidates for first-class `plugins/*/manifest.jsonc` additions:

| Platform | Primary Use Case | Key Plugin Capabilities | Auth / Notes |
|---|---|---|---|
| **GitHub Releases & Repos** | Software binaries, multi-asset releases, source tarballs | `folders` (release asset tree picker), `ranges` (resumable), checksum verification | Optional GitHub PAT (`api_token`) to avoid 60 req/hr unauthenticated API limit |
| **Hugging Face** | Multi-GB AI models (`.safetensors`, `.gguf`), datasets | `folders` (repo file tree picker), LFS pointer resolution, `ranges` | Optional HF token (`api_token`) for gated models (Llama, Flux, etc.) |
| **Civitai** | Stable Diffusion / Flux checkpoints, LoRAs, versioned assets | Model version resolution, SHA-256 verification, `ranges` | `api_token` required for gated/early-access & NSFW downloads |
| **Kaggle** | ML datasets & competition archives | Dataset version resolution, `folders`, `ranges` | `api_token` (`kaggle.json` username + key) required |
| **Modrinth / itch.io** | Game mods, indie builds, versioned `.jar`/`.zip` releases | Version/asset picker (`folders`), `ranges` | Public API (Modrinth); optional cookie/API key for owned purchases (itch.io) |
| **Nexus Mods** | Large game mod archives | Multi-file mod page tree (`folders`), CDN mirror selection | `api_token` required (Nexus public API) |

---

## 8. Implementation Plan & Verification

### Phased Rollout
1. **Phase 1 — Catalog Compiler**: Add `scripts/build_link_catalog.py` + curated overrides (`scripts/link_catalog_overrides.json`), generate `src/generated/linkCatalog.json`, and add `--check` drift + `< 40 KB` gzipped budget guard to `scripts/check_all.py`.
2. **Phase 2 — Unified Instant Matcher & Logos**: Upgrade `src/lib/providerDetection.ts` with `matchLinkInstant()`, add `<ProviderMonogram>` fallback in `src/figma/icons.tsx`, and bundle the top ~25 missing `yt-dlp` SVG logos in `src/figma/assets/providers/`.
3. **Phase 3 — UI Integration**: Wire `matchLinkInstant()` into `AddUrlWindow.tsx` (instant pill, cookie/auth CTA, batch summary + instant row icons) and `Explore` address bar.
4. **Phase 4 — Engine Pre-Filter (Optional Perf Win)**: Use the generated `ytdlpHosts` set in `engine/media_extractor.py` to skip the ~400 ms `import yt_dlp` cold start on non-media URLs.

### Verification Checklist
- **Python tests**: Test `build_link_catalog.py` domain extraction on representative `_VALID_URL` patterns (alternations, subdomains, wildcards, broken extractors) and assert gzipped size `< 40 KB`.
- **TypeScript tests**: Unit tests for `matchLinkInstant()` covering plugin priority over `yt-dlp`, `path_regex` matching, subdomain suffix walking (`music.youtube.com` → `youtube`), direct file fallback, and `< 1 ms` benchmark over 1,000 URLs.
- **Typecheck & Linters**: `npx tsc --noEmit` and `python scripts/check_all.py` must pass with zero errors.
