# MossDL distribution plan

Tagline: **All-in-one download manager for the whole download process.**

Target user: people who download from file hosts and link pages full of ads, fake
"Download" buttons, countdown timers and popups (mirror sites, Mediafire/Gofile/Pixeldrain
style hosts, archive collections). They want the file, not the page. These people are wary of
malware, so trust signals matter more than reach.

Sources reused: `website/planning/CONTENT_AND_SEO.md` (claim rules, SEO pages),
`benchmark/ARTICLES.md` (comparison articles), `docs/brand/` (demo.mp4, GIFs,
feature stills, social-preview.png), `browser_extension/store/LISTING.md`.

## Ground rules

- Pitch the problem ("skip the ad maze, get the file"), not piracy. Never name a piracy site
  or show copyrighted content in screenshots or demos.
- Claims follow the evidence table in `CONTENT_AND_SEO.md`: supported hosts only, no
  "works on every site", no speed numbers until the benchmark articles back them.
- One honest post per community, from the maintainer's own account, disclosed as the
  maintainer. No sock puppets, no automated posting, no reposting the same text everywhere.
- Fix the trust gap first: the installer is unsigned (SignPath pending), so SmartScreen
  warns. Link a VirusTotal report and SHA256 sums in every post until signing lands.

## Ranked avenues

Ranked by (reach to the target user) x (trust/longevity) / effort.

| # | Avenue | Why it fits | Effort | Who does it |
|---|---|---|---|---|
| 1 | **AlternativeTo** listing as an alternative to IDM, JDownloader 2, Free Download Manager, AB Download Manager | People searching "IDM alternative free" land here; listings rank for years | Low | User submits; Claude drafts text, tags, screenshots |
| 2 | **winget + Scoop manifests** (Chocolatey later) | `winget install MossDL` is a trust signal and a discovery channel; winget PRs are reviewed, not spam | Low–Med | Claude writes manifests and opens the PRs with your OK |
| 3 | **Awesome lists**: awesome-windows, awesome-open-source alternatives, awesome download-manager lists | Durable backlinks, read by exactly the power users who recommend tools | Low | Claude drafts one PR per list, you approve each |
| 4 | **Reddit, one post each**: r/software, r/windows, r/DataHoarder (file-host bulk downloads are their daily problem), r/browsers for the extension. Not r/opensource: its Oct 2026 rules exclude projects under a year old or built with AI help (see `research/RESEARCH_AUDIT.md`) | Largest pool of the target user; DataHoarder especially | Med | User writes and posts (read each sub's self-promo rule first; many ban AI-written posts); Claude can list points to cover |
| 5 | **Download portals**: Softpedia, MajorGeeks, Uptodown, FileHorse, Neowin Software | This audience already browses these; Softpedia "100% clean" badge helps trust | Low | User submits via their forms; Claude prepares a submission packet |
| 6 | **"How to download from X without the ads" guides** on mossdownloader.com, one per supported host | Captures the exact search the target user types; honest per-host limits | Med | Claude writes from `plugins/*/` fixtures; you review |
| 7 | **Benchmark/comparison articles** (`ARTICLES.md`: vs IDM, vs JDownloader, combined six-way) | Ranks for "X vs Y"; reproducible data earns links from HN/Reddit | High | Blocked on benchmark runs |
| 8 | **Show HN** | Big one-day spike plus long-tail links; HN rewards the Rust/Tauri engine and reproducible benchmark story | Low to post, high to land | User posts; wait for signing + one benchmark article |
| 9 | **Short demo video** (YouTube + Reddit video post) from `docs/brand/demo.mp4`: paste an ad-heavy host link, get the file | Shows the value in 30 s better than any copy | Low | Claude scripts/captions; user uploads |
| 10 | **Tech-news tip lines**: gHacks, Neowin, How-To Geek, XDA, AlternativeTo news | One article reaches tens of thousands of Windows power users | Low | Claude drafts a short pitch email per outlet; user sends |
| 11 | **Extension store listing tuning** (Chrome/Firefox, already live) | Free organic discovery inside the stores | Low | Claude rewrites description/keywords; user updates dashboards |
| 12 | **Lemmy / Tildes / Discord communities** (DataHoarder, open-source Windows) | Smaller but high-trust, early-adopter crowds | Low | User posts |
| 13 | Product Hunt | General tech crowd, weak fit for this user | Med | Optional, last |

## Suggested order

1. Now: AlternativeTo, winget/Scoop, awesome-list PRs, store listing tuning, portal
   submissions. Cheap, durable, no launch spike wasted.
2. With signing approved: Reddit posts (staggered, one sub per few days, answer every
   comment), demo video, tip-line pitches.
3. With first benchmark article: Show HN, then the comparison articles.
4. Ongoing: one host guide per week on the site.

## Measuring

GitHub release download counts per asset, extension store installs, AlternativeTo likes,
Search Console queries once the domain is verified. No analytics on the site (see
`CONTENT_AND_SEO.md` section 7).
