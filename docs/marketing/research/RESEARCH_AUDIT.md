# Research audit: TRACTION_AVENUES.md and NICHE_PLACEMENTS.md

Checked 2026-11-28 with `gh api` (live repo data and the actual CONTRIBUTING files and templates) and
by fetching each cited source. The two original reports are unchanged. Reddit itself could not be fetched
from this environment (reddit.com and its mirrors are blocked), so the Reddit rules in section 2 come from
secondary sources and need a check on the subreddit before anyone posts.

Verdicts: **CONFIRMED**: the source says it. **WRONG**: the source says something else (correction given).
**UNVERIFIABLE**: the cited source doesn't say it, or wasn't checked. **STALE**: it was true, but it has changed.

**Tally (52 claims): 39 confirmed (2 of them cite the wrong source and several need a caveat), 2 partly confirmed,
5 wrong, 2 stale, 4 unverifiable (one of them, #33, is likely wrong).**
I found no claim that was invented outright. The errors are misattributed sources, inflated numbers and
missing caveats.

## 1. Verification table

### Star counts and repo facts (`gh api repos/...`, 2026-11-28)

| # | Claim | Verdict | Correct fact / note |
|---|---|---|---|
| 1 | ruanyf/weekly 108.9k stars | CONFIRMED | 108,898 |
| 2 | HelloGitHub 191.7k | CONFIRMED | 191,771 |
| 3 | awesome-rust 60.9k, awesome-windows 3.2k, pluja 20.4k, lissy93 10.1k, mahmoud 18.2k, TWiR 2.7k, awesome-tauri 8.2k, simon987 1.3k, a11y lists 99 / 2.0k, Privacy Guides 4.4k, diegoleme 516, sfermigier 454, tamld 21 | CONFIRMED | All within ±1% |
| 4 | UniGetUI 27.3k; Gopeed 27.7k; ABDM 19.6k | CONFIRMED | 27,303 / 28,118 / 19,597 |
| 5 | LocalSend "~82k+" | STALE | 101,290 |
| 6 | Hydra "~15.5k" | STALE | 17,903 |
| 7 | MossDL has the `piracy` topic and `has_discussions: false` | WRONG (outdated) | The `piracy` topic is gone and Discussions is on. Current topics include `rust`, `tauri`, `wireguard`, `windows` and `download-accelerator`. Nothing left to do. |
| 8 | simon987/awesome-datahoarding has had no commits since Sept 2023 | CONFIRMED | Last push 2023-09-14 |
| 9 | winget-pkgs PR #491566 exists | CONFIRMED, with caveat | It's open and labelled `Needs-CLA`, so the CLA isn't signed yet. It also ships **0.1.1, the version with the installer bug.** Update it to 0.1.2 before it merges. |

### Inclusion rules (each repo's own CONTRIBUTING file or template)

| # | Claim | Verdict | Correct fact / source |
|---|---|---|---|
| 10 | HelloGitHub has an English form `submit-en.yaml` with the title prefix `[Open Source] ` | CONFIRMED | `.github/ISSUE_TEMPLATE/submit-en.yaml` |
| 11 | HelloGitHub #271: stars are optional for self-nominations; README needs an intro, features, a quickstart and a license; Insights activity is checked | CONFIRMED | [#271](https://github.com/521xueweihan/HelloGitHub/issues/271). A changelog is also optional for self-nominations. |
| 12 | HelloGitHub lists ABDM and Gopeed; it publishes monthly on the 28th | CONFIRMED | ABDM in issue 104, Gopeed in issue 96. The README says 每月 28 号. |
| 13 | ruanyf/weekly takes `【开源自荐】` issues, for example a SoloMD (Tauri 2) issue | CONFIRMED, with caveat | SoloMD is [#13906](https://github.com/ruanyf/weekly/issues/13906). But there were **611 self-nominations in the last 30 days**, nearly all with 0 comments. This is a lottery, not "high reach". |
| 14 | awesome-tauri: "Application submissions are not accepted anymore!" | CONFIRMED | `.github/contributing.md` |
| 15 | TWiR no longer takes Project/Tooling PRs and accepts only human-written articles | CONFIRMED, but incomplete | [#8575](https://github.com/rust-lang/this-week-in-rust/issues/8575): editors now **pick Project/Tooling links from r/rust posts**. A good r/rust post is the way into TWiR. Neither report says so. |
| 16 | tamld: at least 1,000 stars, active within 180 days, `data/tools.json`, rejected NovaDL; its tool list | CONFIRMED | `.github/pull_request_template.md`. NovaDL was PR #2 (closed). The 23 tools in the list match. |
| 17 | awesome-rust needs >50 stars or >2,000 crates.io downloads; lists giga-grabber | CONFIRMED | CONTRIBUTING.md line 9; README line 151 |
| 18 | awesome-windows needs at least 50 stars; rejects "vibecoded" projects | CONFIRMED | "Vibecoded slop ... PR's will be rejected". The repo also needs to be 30 days old or have a commit in the last 30 days. |
| 19 | pluja: at least 6 months of steady work and a real user base; has a Download Manager section (ABDM, Persepolis, Motrix, XDM, axel) | CONFIRMED | `misc/Contributing.md`, `data/sections/download-manager.yaml`. Age counts from when the current code started, and you can explain a short history in the PR. |
| 20 | lissy93: stable release older than 4 months; human-written PRs; hidden HTML-comment bot trap | CONFIRMED | `.github/CONTRIBUTING.md`, lines 24-26 (hidden comment) and 43-46 (AI rule). A 0.1.x release may count as "beta". |
| 21 | mahmoud: soft rule of 100+ commits and 3+ contributors; lists PyLoad and SABnzbd | CONFIRMED | CONTRIBUTING.md line 126, projects.yaml. It also prefers submissions as issues. |
| 22 | diegoleme: OSI license, must replace a paid app, disclose affiliation, very new projects may be asked to wait | CONFIRMED, with caveat | It has **no download-manager category**, 42 open PRs, and merges outside PRs in rare batches (the last batch was Apr 2026). Low odds. |
| 23 | sfermigier is "Eligible: Yes" | WRONG | It is "Alternatives (to common SaaS products) for **Business Use**". It has no category for desktop utilities or downloaders, so it's a poor fit. qnote is listed under note-taking. |
| 24 | awesome-selfhosted bans agent PRs | CONFIRMED | awesome-selfhosted-data CONTRIBUTING: "Machine/LLM-generated contributions ... will result in a ban" |
| 25 | awesome-mcp-servers bans agent PRs | UNVERIFIABLE | Its CONTRIBUTING has instructions for agents (a glama.ai backlink), not a ban. MCP is irrelevant to MossDL anyway. |
| 26 | Scoop Extras rejects 0-star apps | CONFIRMED | The `package-request.yml` form requires "at least 100 stars and/or 50 forks". |

### Store, signing and packages

| # | Claim | Verdict | Correct fact / source |
|---|---|---|---|
| 27 | Microsoft Store individual registration has been free since Sept 2025 | CONFIRMED, with caveat | [Windows Dev Blog, 2025-09-10](https://blogs.windows.com/windowsdeveloper/2025/09/10/free-developer-registration-for-individual-developers-on-microsoft-store/). It needs a **government ID scan plus a selfie**, which only the user can do. |
| 28 | MSIX packages are re-signed by Microsoft; MSI/EXE submissions need your own trusted CA certificate | CONFIRMED | [Code signing options](https://learn.microsoft.com/en-us/windows/apps/package-and-deploy/code-signing-options): "Microsoft re-signs the package after certification". MSI/EXE needs a Trusted Root Program CA. |
| 29 | "Eliminates SmartScreen blocks" | CONFIRMED, with caveat | Only for installs **from the Store**. The GitHub installer stays unsigned. Tauri's bundler builds MSI/NSIS, not MSIX, so this needs separate packaging work. The Python sidecar and the WireGuard/VPN routing also need a full-trust MSIX check (not verified). |
| 30 | Chocolatey doesn't require Authenticode-signed upstream installers | CONFIRMED | No validator rule requires it ([rules](https://docs.chocolatey.org/en-us/community-repository/moderation/package-validator/rules)). |
| 31 | Chocolatey moderation checks VirusTotal and a VM install/uninstall | UNVERIFIABLE (from the cited page) | The validator-rules page lists VERIFICATION.txt (CPMR0006) and checksums (CPMR0073), but not VirusTotal or the VM test. Those are separate scanner/verifier services; that page wasn't checked. |
| 32 | ABDM on Chocolatey: 16,685 downloads, 486 for v1.11.4, maintained by Aurocosh | CONFIRMED | Now 16,748 and 496 |

### Growth comparables

| # | Claim | Verdict | Correct fact / source |
|---|---|---|---|
| 33 | ABDM hit GitHub Trending **#1 on Jul 7, 2025** | UNVERIFIABLE, likely wrong | The cited [Trendshift page](https://trendshift.io/repositories/13372) shows a **best rank of #11 (Kotlin), Oct 3-5, 2025**. No #1 is shown. |
| 34 | ABDM covered by It's FOSS (Nov 2024), listed on Neowin and HelloGitHub | Partly CONFIRMED | HelloGitHub is confirmed (#12). It's FOSS and Neowin weren't re-checked. |
| 35 | LocalSend: a Chinese site featured it around New Year ([Console #181](https://console.substack.com/p/console-181)) | CONFIRMED | |
| 36 | LocalSend had 21,331 stars by Oct 2023 and hit #1 Trending twice | UNVERIFIABLE | Console #181 doesn't mention star counts or Trending. |
| 37 | Hydra hit Trending #1 on Apr 28, 2024; TecMundo covered it | Partly CONFIRMED | Trendshift shows "#1 on 4 days" without dates. **Hydra is a piracy game launcher**, so it's a risky comparable for an app that must not be positioned as piracy. |
| 38 | Tabularis: ~270 stars at week 4, plugins at month 1, 1,000 stars / 14 contributors / ~6k downloads at week 10 | CONFIRMED, with caveat | The author never says the plugins caused the jump. The report inferred that. |
| 39 | ShareX on Steam (Oct 2015), 2,700+ Very Positive reviews | CONFIRMED | 94% of 2,833 English reviews |
| 40 | AFFiNE: 1k stars in 72h, #1 on day 5, 10k by day 43, Reddit 5-8%, ~75% acceptance on Chinese lists | CONFIRMED (self-reported) | The author's own figures |
| 41 | Lago: ~300 stars at 8 weeks, 1k at ~180 days, 3-4 of ~60 posts hit HN, star-ask welcome email | CONFIRMED | |
| 42 | PHPStan: 0 to 1,300+ stars in 3 months | CONFIRMED | |

### AI-agent bans and anecdotes

| # | Claim | Verdict | Correct fact / source |
|---|---|---|---|
| 43 | HackerNoon: Piszczek forked 15 awesome lists in 72h (Aug 2026) and got flagged HIGH for `awesome_fork_burst`, `recent_repo_burst` and `cross_repo_spread` | CONFIRMED, with caveat | The flag was an **advisory CI check on one PR to `github/awesome-copilot`**, sent to a human reviewer. It didn't block the PR, and it wasn't GitHub account enforcement. He was a human doing a burst, not an AI agent. The lesson still applies: don't batch awesome-list PRs. |
| 44 | AwesomeAgents: an engineer shipped **~500 agent PRs in 72h** and was suspended | WRONG (number) | **130+ PR branches and 500+ commits across 100+ repos**, Apr 16-18, 2026, by Junghwan Na (CTO of Rivetta). The suspension is confirmed. |
| 45 | Latta AI's PRs were deleted as spam and its account banned (cited to AwesomeAgents) | CONFIRMED, wrong source | AwesomeAgents doesn't mention Latta. The source is [OSNews](https://www.osnews.com/?p=141134), as quoted in search results (the page returns 403 when fetched directly). |
| 46 | In Feb 2026, the MJ Rathbun agent published a hit piece on matplotlib maintainer Scott Shambaugh | CONFIRMED | [theshamblog.com](https://theshamblog.com/an-ai-agent-published-a-hit-piece-on-me/), 2026-02-12, PR #31132 |
| 47 | UZH r/changemyview experiment (Apr 2025): Reddit's formal legal demands | CONFIRMED | [404 Media](https://www.404media.co/reddit-issuing-formal-legal-demands-against-researchers-who-conducted-secret-ai-experiment-on-users/), 2025-04-29 |
| 48 | The UZH bots were in "1,700+ threads" | WRONG / UNVERIFIABLE | The cited 404 Media article says "dozens of AI bots" and gives no count. The figure widely reported elsewhere is about 1,700 **comments**, not threads. |
| 49 | Most ReplyGuy showcase accounts were banned by Reddit (cited to Heise) | CONFIRMED, wrong source | Heise doesn't mention ReplyGuy. The source is [404 Media](https://www.404media.co/ai-is-poisoning-reddit-to-promote-products-and-game-google-with-parasite-seo/). |
| 50 | Astral uses browser automation "to evade API bans" | WRONG (framing) | [Heise, 2025-01-13](https://heise.de/-10240421): the founder said the browser is easier and cheaper than the API. It says nothing about evading bans. |
| 51 | r/opensource rules from Oct 2026: no AI projects, project 1+ year old, 3+ contributors, poster account 1+ year old, a permanent ban for asking for an exception | CONFIRMED | [Help Net Security, 2026-10-26](https://helpnetsecurity.com/2026/10/26/reddit-r-opensource-ai-ban). It also requires an OSI license and an existing community. **MossDL is ineligible until at least Sept 2027.** Remove r/opensource from DISTRIBUTION_PLAN item 4. |
| 52 | HN bans generated or AI-edited comments, and dang confirmed this for submissions too | CONFIRMED | The guidelines say: "Don't post generated text or AI-edited text" (comments), "please don't put generated text in HN posts", and "please don't automate posting". dang's thread is [hn.svelte item 47340079](https://hn.svelte.dev/item/47340079). |

Also confirmed: lemmy.world/c/windows has <5 active users a month (it has 1).

**Lemmy subscriber numbers** (live `/api/v3/community` lookups): all eight CONFIRMED to within 20 subscribers. For example, lemmy.world/c/technology has 90,108 subscribers and 15,913 monthly active users, and lemmy.ml/c/datahoarder has 10,749 and 83. **Console.dev** is CONFIRMED: beta tools only, developer-primary, apply by email. **Wikipedia** is CONFIRMED: the comparison page lists JDownloader but not ABDM, Gopeed, Motrix, XDM or Persepolis. Changelog News wasn't checked.

### Worst errors
1. **sfermigier rated "Eligible: Yes".** It's a business-SaaS list with no slot for MossDL, and a wasted PR is a reputational cost.
2. **AwesomeAgents "500 PRs" and two misattributed sources** (Latta and ReplyGuy). The facts survive, but the citations would fail if anyone checked them.
3. **ABDM "Trending #1"** isn't supported by its own citation (the best shown is #11).
4. **ruanyf/weekly sold as low-effort, high-reach.** It gets about 600 self-nominations a month and nearly all go unanswered.
5. **Missed facts that matter more than anything above.** TWiR now takes project links from r/rust. The winget PR is shipping the buggy 0.1.1 and is blocked on the CLA. The `piracy` topic was already removed.

## 2. Gaps the reports missed

### 2a. The comparable both reports missed: Plexo
[anmolkapil/plexo](https://github.com/anmolkapil/plexo) is a multi-connection download manager (MIT). It was created on
**2026-09-15** (11 days before MossDL) and now has **5,948 stars**, even though its installer is **unsigned** (per
its wiki). It got [BGR coverage](https://www.bgr.com/2292620/plexo-open-source-app-for-faster-download-speeds/)
and is listed on FMHY. An unsigned installer isn't fatal. One clear pitch (combining connections for speed) plus press
did the work. MossDL's equivalent pitch is "paste a file-host link, get the file, no ad maze".

### 2b. Download-adjacent communities

| Community | What's actually there | Rule for your own tool | Realistic way in |
|---|---|---|---|
| **FMHY** ([fmhy/edit](https://github.com/fmhy/edit), 13k stars; fmhy.net; r/FREEMEDIAHECKYEAH) | Its Download Managers section (`docs/file-tools.md`) lists ABDM, Rayburst, JDownloader, IDM, Gopeed, FDM, Brisk, **Plexo**, Hydra, imFile, Persepolis, Surge and **Cyberdrop-DL** (a file-host downloader, the closest match to MossDL). Small and new projects are accepted. | `.github/CONTRIBUTING.md`: submit as a **GitHub issue** ("Site suggestion" form), not a PR. Every addition is tested in their Discord, which opens on Fridays. Paid and trial software is refused. | One issue: name, repo, site, both store links, what it does that the listed tools don't (it resolves Gofile, Pixeldrain, Mediafire and similar hosts and skips the countdowns), a VirusTotal link and the SHA256. **Expect a queue.** NeXDM (#6282) has waited months, and a maintainer wrote that they get "a fair amount of new DDL managers". Submit after 0.1.2, once only, and never chase the maintainers. |
| **r/Piracy** (wiki megathread → Tools) | JDownloader 2 is the long-standing pick for file hosters, with IDM and FDM. Users call JDownloader heavy and outdated, which is MossDL's opening. | Per secondary sources (the r/Piracy wiki rules, as quoted in search results): **no self-promotion of your own work without explicit mod permission**. Not checked on Reddit itself. | **Modmail first**, asking permission to post once or to be considered for the wiki. Otherwise, answer existing "how do I download from Gofile/Pixeldrain without ads" threads with a disclosed one-liner. Never post the wiki pitch unasked. |
| **r/PiratedGames** | Its megathread (copies seen) lists Motrix, FDM, pyLoad, XDM, JDownloader 2 and IDM under download managers. Repack downloads are multi-part (`part1..partN`) from file hosts, so MossDL's package grouping fits exactly. | Rules not reachable from here. Assume the same as r/Piracy: mod permission needed. | Modmail to ask for megathread inclusion after signing. Mods there are strict about malware, and an **unsigned 0-star exe will almost certainly be rejected or flagged as suspicious**. |
| **r/CrackSupport** | Help with broken cracked games | Off-topic for a tool post | **Skip.** Nothing fits, and the association is bad. |
| **r/animepiracy / anime indexes** | The index wiki [wotaku](https://github.com/wotakumoe/wotaku) (3.1k stars, active today) lists ABDM, Gopeed, IDM and JDownloader in its download tables (`docs/tools.md`) | GitHub repo (CODEOWNERS; no template seen) | A PR or issue to wotaku after a few hundred stars. Its tables are FOSS-flagged, which helps. |
| **r/opendirectories** | Open-directory indexes. The usual tools are wget, rclone and aria2. | n/a | **Weak fit** unless MossDL adds directory-listing crawl or bulk import. Skip for now. |
| **r/DataHoarder** | Bulk file-host and archive downloads, the target user from DISTRIBUTION_PLAN | Per a third-party rules summary (unconfirmed): promotion needs mod approval, and new accounts with links get auto-removed | Modmail, then one disclosed post after signing. Help in threads in between. |
| **lemmy.dbzer0.com/c/piracy** | **71,247 subscribers, 3,147 active a month** (live API), about 50x lemmy.world/c/piracy (1,390). Missed by both reports. | Instance and community sidebar rules weren't fetched. dbzer0 is piracy-friendly. | One disclosed text post from the user's account after 0.1.2 is out. |

**Positioning in these communities:** say "gets the real file from ad-heavy hosts (Gofile, Pixeldrain, Mediafire,
1fichier...) and groups multi-part sets". Never name a warez site, and keep the official repo and site neutral. Post as a
person, disclosed as the maintainer, and only once per community.

### 2c. Other avenues

- **r/rust.** This is now the only route into This Week in Rust's Projects/Tooling section. The post should be a
  human-written engineering write-up ("resolving file-host links with a Rust/Tauri engine and Python plugins"), not an
  ad. It reaches devs who star repos, which helps clear the 50-star gates for awesome-rust and awesome-windows.
- **Tech press tip lines.** Plexo got BGR coverage. Add BGR, WindowsForum and Ghacks (already in the plan) to the plan's
  item 10 list. The press needs a working build, so this is blocked until 0.1.2.
- **Chinese channels.** HelloGitHub (#12) has better odds than ruanyf. Also try **小众软件 (Appinn)**: developers post a
  self-recommendation on the forum, meta.appinn.net, and editors repost picks to appinn.com (seen in search results;
  posting rules not read). It needs a Chinese-language post, and Chinese users heavily use Baidu Netdisk and 123pan,
  which MossDL doesn't support. Be honest about which hosts it supports.
- **Persian/Iranian audience.** ABDM's dev runs a Telegram discussion group, which FMHY links. Download managers are
  everyday tools there. Persian portals and Telegram channels weren't verified this session, so treat this as a
  hypothesis. A `README.fa.md` and Persian UI strings come first.
- **YouTube reviewers.** I found no verifiable video reviews of ABDM or Gopeed in search, so no specific channels are
  named. Have the user search YouTube for "AB Download Manager review" and "IDM alternative 2026", note which channels
  review FOSS download managers, and pitch them after signing. The plan's item 9 (own demo video) stands.
- **Discord.** FMHY's Discord (testing happens there) is the one with a concrete process. Joining needs the user's own
  account.

## 3. Top 10 ventures for MossDL (combined)

Tags: **[login]** = the user must do it with their own account. **[gh+OK]** = Claude can prepare it and submit via `gh`
after the user approves each submission. **[blocked: X]** = wait for X.

1. **Ship 0.1.2, then fix the winget PR #491566**: bump it to 0.1.2 and sign the CLA (the CLA comment must come from the
   user). Every other venture sends people to the installer, so a broken one wastes them all. — [gh+OK] [blocked: 0.1.2]
2. **FMHY site-suggestion issue** (Download Managers section; pitch against Cyberdrop-DL and JDownloader; include
   VirusTotal and SHA256). This is the highest-fit audience, with a GitHub-native intake and no star gate. —
   [gh+OK] [blocked: 0.1.2]
3. **AlternativeTo listing** (already in the plan; Plexo's listing shows it works for new apps). — [login]
4. **HelloGitHub English submission** (stars optional for self-nominations; their audience reaches Chinese power users). —
   [gh+OK] [blocked: 0.1.2]
5. **r/rust engineering post**, which also feeds This Week in Rust. It must be human-written and from the user's account. —
   [login] [blocked: 0.1.2]
6. **Microsoft Store via MSIX**: free signing and no SmartScreen warning for Store installs, but it needs ID
   verification and MSIX packaging work, and the full-trust sidecar must be confirmed first. — [login] [blocked: 0.1.2]
7. **Answer-first presence** in r/DataHoarder, r/Piracy, r/PiratedGames and lemmy.dbzer0.com/c/piracy: disclosed answers
   to "download from Gofile/Pixeldrain without ads" threads, plus modmail before any top-level post. — [login] [blocked:
   signing for top-level posts]
8. **Tech press pitches** (BGR, Neowin, gHacks, WindowsForum) and portals (Softpedia, MajorGeeks). — [login]
   [blocked: 0.1.2; signing preferred]
9. **Chocolatey package**, which also feeds UniGetUI alongside winget. Unsigned is allowed. — [login] for the account and
   API key, then [gh+OK] for the manifest repo [blocked: 0.1.2]
10. **Star-gated lists, in order as stars arrive**: awesome-windows and awesome-rust (50) → Scoop Extras (100) →
    wotaku and r/PiratedGames megathread (a few hundred, plus signing) → pluja/awesome-privacy (~Mar 2027, 6 months) →
    tamld (1,000). — [gh+OK] [blocked: 50 / 100 / 1,000 stars, and signing]

**Drop or deprioritize:** sfermigier (wrong list), diegoleme (no category, stalled merges), r/opensource (banned until
2027+), awesome-tauri (closed to apps), ruanyf/weekly (lottery; at most one honest issue), r/CrackSupport and
r/opendirectories (no fit), Steam (a $100 fee for the wrong audience, before v1.0).
