# Niche Placements & Autonomous Eligibility Research

Verified directory, awesome-list, package-catalog, newsletter, and community placements for MossDL (`alecvs3/MossDL`, GPL-3.0, Windows, Tauri + Rust + Python, created 2026-09-26, 0 GitHub stars, unsigned installer). Excludes avenues already covered in `DISTRIBUTION_PLAN.md` unless a specific gate/comparable detail was needed.

**Autonomy definition:** *Yes (PR/Issue)* = an agent can prepare and submit via `gh` CLI under the maintainer's authenticated account **with one-click maintainer approval per submission**. *No* = requires web login, CAPTCHA, email, or human identity.

## Summary Table

| Spot | Audience Signal | Key Inclusion Criteria | Method | Autonomous (`gh`)? | Eligible Now? |
|---|---|---|---|---|---|
| [`ruanyf/weekly`](https://github.com/ruanyf/weekly) | 108.9k★; huge CN/global dev reach | Open source / useful tool; clear Chinese/bilingual pitch | GitHub Issue (`【开源自荐】`) | **Yes** (with OK) | **Yes** |
| [`521xueweihan/HelloGitHub`](https://github.com/521xueweihan/HelloGitHub) | 191.7k★; monthly curated digest | Good README/quickstart/license, active Insights; stars optional for self-nom | GitHub Issue (`submit-en.yaml`) | **Yes** (with OK) | **Yes** |
| [`diegoleme/awesome-open-source-alternatives`](https://github.com/diegoleme/awesome-open-source-alternatives) | 516★; active | OSI license, replaces paid app (IDM), active, disclose affiliation | PR to `README.md` | **Yes** (with OK) | **Borderline** (may ask for more users) |
| [`sfermigier/awesome-foss-alternatives`](https://github.com/sfermigier/awesome-foss-alternatives) | 454★; active | FOSS alternative, repo link + license | PR to `README.md` | **Yes** (with OK) | **Yes** |
| [Chocolatey Community](https://community.chocolatey.org/) | High Windows CLI + UniGetUI reach | Valid nuspec, silent install, SHA256, VirusTotal + human review | `choco push` + API key | **Partial** (human account setup) | **Yes** (unsigned allowed) |
| [Microsoft Store (MSIX)](https://developer.microsoft.com/en-us/windows/publish) | Millions of Windows 10/11 users | Free individual account; MSIX re-signed by MS | Partner Center web | **No** (web portal) | **After MSIX build** |
| [`rust-unofficial/awesome-rust`](https://github.com/rust-unofficial/awesome-rust) | 60.9k★; Rust ecosystem | **>= 50 GitHub stars** (or 2k crates.io DLs), alphabetical, CI badge | PR to `README.md` | **Yes** (with OK) | **After 50★** |
| [`0PandaDEV/awesome-windows`](https://github.com/0PandaDEV/awesome-windows) | 3.2k★; Windows power users | **>= 50 GitHub stars**, not "vibecoded" | PR to `README.md` | **Yes** (with OK) | **After 50★** |
| [`pluja/awesome-privacy`](https://github.com/pluja/awesome-privacy) | 20.4k★; has `Download Manager` | **>= 6 months steady work**, real user base, private by default | PR to `data/sections/` | **Yes** (with OK) | **After ~Mar 2027 + users** |
| [`lissy93/awesome-privacy`](https://github.com/lissy93/awesome-privacy) | 10.1k★; privacy directory | **Stable release > 4 months**, human-written PR (has AI bot trap!) | PR to `awesome-privacy.yml` | **Caution** (strict human-written rule) | **After v1.0 + 4 mo** |
| [`tamld/awesome-download-manager`](https://github.com/tamld/awesome-download-manager) | 21★; curated DM list | **>= 1,000 GitHub stars**, auditable source, active < 180d | PR to `data/tools.json` | **Yes** (with OK) | **After 1,000★** |
| [`mahmoud/awesome-python-applications`](https://github.com/mahmoud/awesome-python-applications) | 18.2k★; lists PyLoad & SABnzbd | Substantial Python, **100+ commits, 3+ contributors**, well-known | Issue or PR (`projects.yaml`) | **Yes** (with OK) | **After 3+ contributors** |
| [`rust-lang/this-week-in-rust`](https://github.com/rust-lang/this-week-in-rust) | 2.7k★; Rust newsletter | **No project/tooling PRs anymore**; accepts human-written Rust tech articles | PR to `drafts/` | **No** (article must be human) | **Only for deep-dive blog post** |
| [`tauri-apps/awesome-tauri`](https://github.com/tauri-apps/awesome-tauri) | 8.2k★ | **Closed to app submissions** ("Application submissions are not accepted anymore!") | N/A | **No** | **Closed for apps** |
| [`simon987/awesome-datahoarding`](https://github.com/simon987/awesome-datahoarding) | 1.3k★; lists aria2/wget/HTTrack | No commits since Sept 2023; open PRs sit unmerged | PR | Yes | **Skip (stale)** |
| [`lukeslp/awesome-accessibility`](https://github.com/lukeslp/awesome-accessibility) / [`brunopulis/awesome-a11y`](https://github.com/brunopulis/awesome-a11y) | 99★ / 2.0k★ | Assistive tech, inclusive design, a11y testing | PR | No | **Not a fit** (unless a11y-focused) |
| [Privacy Guides](https://github.com/privacyguides/privacyguides.org) | 4.4k★; high trust | Security/privacy audits, cross-platform, no Download Manager category | GitHub Discussion | No | **Not a fit** |
| [Lemmy (`lemmy.ml`, `lemmy.world`, `programming.dev`)](https://lemmy.ml/c/opensource) | 50k–90k subs across top communities | Human account, sub-specific rules, disclose maintainer | Web post | **No** (web login) | **Yes (human post)** |
| [Console.dev](https://console.dev/selection-criteria) | High dev newsletter reach | Primary user must be **developers** (CLI/API/dev workflow); pre-1.0 OK | Email `hello@console.dev` | **No** (email) | **Weak fit** (end-user app) |
| [Changelog News](https://changelog.com/submit) | High dev news reach | Hacker-focused dev appeal; requires account login | Web form | **No** (login) | **Wait for benchmark / dev story** |
| [SourceForge](https://sourceforge.net/) / [Fossies](https://fossies.org/) | Legacy OSS mirrors | Project page / archive indexing (Motrix has `motrix.mirror`) | Web form | **No** | **Low priority** (wait for signing) |
| [LibHunt](https://www.libhunt.com/) / [OSS Insight](https://ossinsight.io/) | Organic dev comparison traffic | Auto-indexed from GitHub + Reddit/HN/dev.to mentions | Automatic | N/A | **Passive** (follows traction) |
| [Wikipedia: Comparison of download managers](https://en.wikipedia.org/wiki/Comparison_of_download_managers) | High SEO visibility | WP:N secondary reliable sources (ABDM/Gopeed/Motrix/XDM aren't even listed) | Wiki edit (COI rules) | **No** | **Not yet** (needs independent press) |

---

## Detailed Notes & Comparable Projects

### 1. Best PR/Issue Targets Eligible Today (via `gh` CLI with Maintainer Approval)
- **`ruanyf/weekly`** (`108,861★`): Weekly Friday tech digest by Ruan Yifeng. Open issues actively accept self-nominations under `【开源自荐】` (e.g., open issue for `SoloMD`, a Tauri 2 desktop app). No star floor.
- **`521xueweihan/HelloGitHub`** (`191,659★`): Monthly digest on the 28th. Lists **AB Download Manager** and **Gopeed**. Has an English template (`.github/ISSUE_TEMPLATE/submit-en.yaml`) under `[Open Source] `. Per [Review Guidelines #271](https://github.com/521xueweihan/HelloGitHub/issues/271), star count is optional for self-nominations (`自荐项目`), provided README has intro, features, quickstart, license, and active Insights.
- **`diegoleme/awesome-open-source-alternatives`** (`516★`) & **`sfermigier/awesome-foss-alternatives`** (`454★`): Both accept PRs for OSI-licensed replacements of proprietary software (IDM). `diegoleme` notes brand-new projects with very few users may be asked to wait, and requires linking the GitHub repo + disclosing affiliation. `sfermigier` already includes newer Tauri 2 apps (e.g., `Omibranch/qnote`).

### 2. Package Catalogs & UniGetUI Amplification
- **UniGetUI** (`Devolutions/UniGetUI`, `27,297★`): Does not have its own package registry—it aggregates **winget**, **Scoop**, and **Chocolatey**. Getting MossDL merged in `winget-pkgs` (#491566), a Scoop bucket, and Chocolatey automatically gives MossDL GUI discovery inside UniGetUI.
- **Chocolatey** (`community.chocolatey.org`): **AB Download Manager** has 16,685 downloads via community maintainer `Aurocosh`. Chocolatey does **not** strictly require upstream installers to be Authenticode-signed; automated moderation verifies checksums (`VERIFICATION.txt`), VirusTotal scans, and VM install/uninstall ([Package Validator Rules](https://docs.chocolatey.org/en-us/community-repository/moderation/package-validator/rules)).
- **Microsoft Store (MSIX):** Individual accounts are free since Sept 2025 ([Windows Dev Blog](https://blogs.windows.com/windowsdeveloper/2025/09/10/free-developer-registration-for-individual-developers-on-microsoft-store/)). Submitting an **MSIX** (instead of EXE/MSI) gets **automatic Microsoft signing** ([Store FAQ](https://learn.microsoft.com/en-us/windows/apps/publish/faq/get-started-with-the-microsoft-store)), bypassing SmartScreen without a paid cert.

### 3. Curated Lists That Have Specific Gates or Are Closed
- **`pluja/awesome-privacy`** (`20,377★`): Has a dedicated `### Download Manager` section listing **AB Download Manager**, **axel**, **Motrix**, **Persepolis**, and **XDM**. Requires **6+ months** of steady work (MossDL created 2026-09-26 → eligible ~late March 2027) and an established user base (`misc/Contributing.md`).
- **`lissy93/awesome-privacy`** (`10,140★`): Requires a stable (non-alpha/beta) release > 4 months old and human-written PRs/descriptions (embeds a hidden HTML-comment bot trap in `.github/CONTRIBUTING.md`).
- **`rust-unofficial/awesome-rust`** (`60,879★`): Lists Tauri desktop apps (including **giga-grabber**, a Mega downloader). Hard gate: **>= 50 GitHub stars** or 2,000 crates.io downloads.
- **`tamld/awesome-download-manager`** (`21★`): Lists ABDM, Gopeed, Rayburst, Mister DM, Motrix, Prism, XDM, Brisk, AriaNg. Hard gate in `.github/pull_request_template.md`: **>= 1,000 GitHub stars** and full auditable source (rejects closed-binary repos like NovaDL).
- **`mahmoud/awesome-python-applications`** (`18,197★`): Lists **PyLoad** and **SABnzbd**. Soft rule in `CONTRIBUTING.md`: 100+ commits, **3+ contributors**, prominently used in niche.
- **`tauri-apps/awesome-tauri`** (`8,196★`): `.github/contributing.md` explicitly states **"Application submissions are not accepted anymore!"** (only plugins & templates).
- **`rust-lang/this-week-in-rust`** (`2,669★`): No longer accepts Project/Tooling Updates PRs ([issue #8575](https://github.com/rust-lang/this-week-in-rust/issues/8575)). Only accepts **human-written** Rust deep-dive blog posts (no LLM-written articles).

### 4. Non-GitHub Niche Communities & Wikis (Human-Posted)
- **Active Lemmy Communities** (live stats checked 2026-11-27 via `/api/v3/community`):
  - `lemmy.world/c/technology` (90,096 subs, 15,913 active/mo)
  - `lemmy.world/c/selfhosted` (64,087 subs, 5,769 active/mo)
  - `lemmy.ml/c/privacy` (52,252 subs, 6,051 active/mo)
  - `lemmy.ml/c/opensource` (50,281 subs, 4,441 active/mo)
  - `programming.dev/c/programming` (29,413 subs, 3,445 active/mo)
  - `lemmy.ml/c/datahoarder` (10,749 subs, 83 active/mo — small but exact audience)
  - `programming.dev/c/rust` (8,388 subs, 325 active/mo) & `programming.dev/c/opensource` (7,099 subs, 1,692 active/mo)
  - *(Note: `lemmy.world/c/windows` and `lemmy.ml/c/windows` have < 5 monthly active users — skip.)*
- **r/DataHoarder Wiki & r/youtubedl GUI Wiki:** `r/youtubedl` maintains a wiki page for third-party GUIs (including Tauri-based `imsyy/yt-dlp-gui`); `r/DataHoarder` wiki is moderator-curated and favors established tools like JDownloader—mention MossDL organically in `r/DataHoarder` threads once signed rather than pitching the wiki directly.
- **Wikipedia `Comparison of download managers`:** Lists JDownloader, KGet, MLDonkey, Shareaza, Jigdo; does *not* even list ABDM (19.6k★), Gopeed (27.7k★), or Motrix (58.8k★). Requires independent secondary reliable coverage (`WP:N`) and has strict conflict-of-interest rules against maintainers editing themselves in.
