# AlternativeTo submission: MossDL

Submit at https://alternativeto.net/add-application/ while signed in as the maintainer.
Every claim below is checked against v0.2.0. Re-check after each release.

## Fields

**Name:** MossDL

**Website:** https://mossdownloader.com

**Tagline / short description (max ~110 chars):**
All-in-one download manager for the whole download process.

**Description:**

> MossDL is a free, open-source download manager for Windows 10 and 11 designed to handle
> the entire download process—from finding files behind web pages to transferring and
> unpacking them. Paste a direct link, folder, shortened URL, or web page, and MossDL
> inspects it in a sortable tree, blocks ad redirects using uBlock Origin filter lists,
> and follows download buttons and countdown timers on supported file hosts.
>
> It ships with over 70 site plugins—including MEGA (with built-in decryption), Google
> Drive, Dropbox, OneDrive, MediaFire, Pixeldrain, Gofile, 1fichier, WeTransfer, pCloud,
> KrakenFiles, and the Internet Archive—alongside generic handlers for regular web pages
> and unencrypted HLS/DASH streams. A Rust transfer core splits files across multiple
> connections (up to 32 per file), checkpoints progress for crash-safe pause and resume,
> groups multi-part archives into packages, and verifies files with SHA-256 and
> host-published MD5/SHA-1 checksums.
>
> Each download can use a different network connection simultaneously: your direct
> connection, a system VPN, HTTP/SOCKS5 proxies, or built-in userspace WireGuard tunnels
> (via imported .conf files or a Mullvad account), with no system-wide driver or
> administrator rights required and optional automatic rotation on host quotas. Opt-in
> captcha handling supports local OCR, FlareSolverr, third-party solver keys, or handing
> challenges back to your own browser. Finished ZIP, 7z, TAR, and gzip archives can be
> extracted automatically in a sandboxed worker (with optional 7-Zip integration for RAR).
>
> The companion MossDL Capture extension for Chrome, Edge, and Firefox sends links,
> detected page media, and optional per-site session cookies locally to the app. MossDL
> has no ads, no user accounts, no analytics, and no telemetry, stores credentials in
> Windows Credential Manager, and is licensed under the GPL-3.0.

**License:** Free, Open Source (GPL-3.0-or-later)

**Platforms:** Windows. Add Chrome and Firefox only as extension platforms if the form
separates them; the extension needs the desktop app.

**Source code:** https://github.com/alecvs3/MossDL

**Alternative to (add each):**
Internet Download Manager, JDownloader 2, Free Download Manager, AB Download Manager,
Xtreme Download Manager, Motrix

**Tags / features to select:** Download manager, Ad-free, Open source, No registration
required, Download accelerator, Pause and resume downloads, Browser integration,
Proxy support, Batch download, VPN

**Screenshots (in this order):** from `docs/brand/`
1. `hero-dark.png`
2. `feature-explore.png` (shows the found-files step, the main differentiator)
3. `feature-downloads.png`
4. `feature-connections.png`
5. `feature-captchas.png`

Check each screenshot for real file names or URLs before uploading.

**Logo:** `src/figma/assets/brand/mossdl-logo.svg` (export a 512 px PNG if SVG is refused).

## Don't

- Don't list sites that can't be verified in the shipped plugins, and don't say "any site".
- Don't mention piracy. Do not add adult hosts to the public host list.
- Don't ask friends to "like" the listing. AlternativeTo removes vote manipulation.
