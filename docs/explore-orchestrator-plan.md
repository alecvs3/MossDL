# Explore discovery and resolution plan

## Reproduced incident, December 7, 2026

At 14:44:26 Edmonton time the dev engine ranked 114 article elements, marked seven high utility, demoted 72 as page chrome and reported no winner. Fifteen seconds later the transfer engine resolved the cover JPEG in zero shortlink hops and completed 53,776 bytes. The trace does not identify who or what selected that row. The archive page was ranked 11 times. During one 4.3-second Follow RPC, a button hint missed, the follower navigated archive → article → archive, then found nothing to click. The repeated ranking events do not establish 11 automatic retries. See dev engine.jsonl events 462, 477, 489 and 529–535.

Separate curl and Requests GETs both returned HTTP 200, 73,051 bytes of HTML and zero HTTP redirects. The static download section contains three mirror rows with five numbered links each, three rows with five printed part labels but only one link apiece, three “Uploading…” placeholders, and a separate torrent option. All 18 multipart anchors point to the same intermediary hostname. Mirror identity comes from the preceding text. Live host availability and final package identity remain unverified. [Article examined](https://igg-games.com/attack-on-titan-3-a-o-t-3-free-download.html)

## Implementation order

1. **Capture a deterministic baseline.** Build a local fixture from the observed structure using invented filenames and localhost endpoints. Include a related tag that repeats the title, artwork named “Free Download,” identical part labels across mirrors, disabled parts, one redirect and a landing page returning HTML with status 200. Exercise the normal Explore RPC, Follow RPC and queue handoff. Snapshot the selected package, available part indices, rejected candidates, page visits and first queued item. Run the current release first. A regression test should fail on the original behavior.
2. **Carry section and row context through discovery.** Extend the existing Rust DOM cleaner and structural ranker in `transfer-core`, with parity coverage for the Python fallback. Preserve nearest heading, preceding mirror label, list/table row, link text, resolved href and whether a control is actionable. Limit inherited context at section boundaries. Reuse the existing matrix role, logical group, mirror and multipart fields. Keep declared mirror, intermediary host and verified file host distinct. Group article → package → mirror → part, count unique actionable indices, and retain the expected indices and gaps. An inactive label contributes evidence of an expected part, never a clickable row. Preserve alternate formats and the provider tree.
3. **Make Explore and Follow agree on the selected item.** Today `engine/button_follower.py:pick` rebuilds a reduced element from tag, label, href, ID and classes, then breaks score ties by area. Pass the ranked candidate identity and scoped evidence into Follow. Re-match using page identity, normalized destination or control identity, mirror and part before considering a heuristic. A missed explicit selection should return a refreshed choice if identity is ambiguous. Penalize taxonomy, “related” sections, promotional artwork and optional helpers in package mode. Keep images eligible when the selected target is an image.
4. **Resolve only promising paths.** In `engine/explore_orchestrator.py` retain the existing provider and static fast paths. Return a useful package tree as soon as the HTML supports it. On resolve, try direct metadata, the existing shortlink/provider route, then a rendered interaction when the selected control needs it. Carry the selected variant, part and scoped session across hops. Explore alternative candidates on a dead end. Start with two live branches, eight total navigations and a 30-second interactive budget per selection, cancel outstanding work when the user navigates away. Track canonical URL plus meaningful rendered state, and source/action/destination edges. A redirect to a seen state closes that branch. A newly enabled control at the same URL can still advance. Validate redirects under the engine’s network policy, scope cookies to their destination, and stop for user input at login, consent, payment or CAPTCHA. Emit a reason for each skipped or exhausted path.
5. **Verify artifact identity before queueing.** Reuse existing file-response probes. Stream and cap any probe body even if Range is ignored. Compare response status, disposition filename, MIME, available size and a small signature sample against the selected role, variant and part number. Classify HTML interstitials, artwork, sidecars and duplicate parts explicitly. A candidate may be discovered while file availability is still unknown. Prefer one complete mirror, show incomplete mirrors with missing indices, and offer cross-mirror substitution only when file identity is corroborated. Transfer owns final verification and all download state. UI consumes append-only fields and retains ordinary browse, explicit image download, tree selection and batch operations.
6. **Make failures diagnosable.** Correlate Explore, Follow and transfer with one operation ID. Record source section, chosen role, candidate score components, hint match, sanitized destination host, hop reason, verification outcome and stop reason. Omit credentials and signed query values. Coalesce duplicate in-flight requests per URL, intent and session after measuring their origin. Distinguish an explicit revisit from an automatic retry.

## Development corpus

Use each start with the target below. Landing-page inspection established the workflows. Verification of terminal files is part of the benchmark. Pin a dated version and acceptable variants when recording a run.

| Start | Target and development signal |
|---|---|
| [Kenney Sketch Town](https://kenney-assets.itch.io/sketch-town) | Free asset ZIP through a name-your-price dialog |
| [Visual C++ Redistributable](https://learn.microsoft.com/en-us/cpp/windows/latest-supported-vc-redist?view=msvc-170) | Current v14 x64 installer via publisher shortlink |
| [OpenOffice](https://www.openoffice.org/download/) | Windows en-US full installer through a version/language selector |
| [Linux Mint](https://linuxmint.com/download.php) | Cinnamon ISO through edition and mirror choices |
| [PostgreSQL](https://www.postgresql.org/download/windows/) | Windows installer through the external distributor |
| [Eclipse Packages](https://www.eclipse.org/downloads/packages/) | Java Developers package for Windows x86_64 among adjacent packages |
| [PeaZip on FossHub](https://www.fosshub.com/PeaZip.html) | Windows portable ZIP through catalog and publisher controls |
| [Tux Paint on SourceForge](https://sourceforge.net/projects/tuxpaint/files/) | Windows installer through folder/version/file selection |
| [qBittorrent](https://www.qbittorrent.org/download) | Standard Windows x64 installer beside alternate build, signature and checksum |
| [Debian](https://www.debian.org/distrib/) | amd64 offline DVD-1 ISO among netinst, torrents and later discs |
| [LibreOffice](https://www.libreoffice.org/download/download-libreoffice/) | Windows ARM64 suite among language packs and mirrors |
| [GIMP](https://www.gimp.org/downloads/) | Linux ARM64 AppImage among OS, architecture and torrent choices |
| [ScummVM freeware games](https://www.scummvm.org/games/) | Beneath a Steel Sky CD archive beside floppy edition |
| [Audacity](https://www.audacityteam.org/download/windows/) | Standalone x64 package beside MuseHub |
| [Wikimedia dumps](https://dumps.wikimedia.org/enwiki/latest/) | Numbered pages-articles-multistream data shards, excluding indexes, feeds and monolithic archive |

## Held-out starts

Freeze the resolver, build ID, budgets and scoring rubric before running these. Have an evaluator record expected publisher, edition, variant and acceptable filename patterns independently. Keep selectors and final URLs out of tuning. These are distinct starting sites. Tag shared downstream infrastructure such as SourceForge or GitHub and report results both overall and on unseen downstream services.

| Start | Evaluation target |
|---|---|
| [Mental Omega](https://www.moddb.com/mods/mental-omega/downloads) | Full installer |
| [OpenRA](https://www.openra.net/download/) | Stable Windows release |
| [The Dark Mod](https://www.thedarkmod.com/downloads/) | Linux installer ZIP |
| [Forged Alliance Forever](https://www.faforever.com/play) | Windows community client |
| [UCI Iris DOI](https://doi.org/10.24432/C56C76) | Iris dataset archive |
| [RCSB 4HHB](https://www.rcsb.org/structure/4HHB) | Structure coordinates in PDB format |
| [Natural Earth](https://www.naturalearthdata.com/downloads/10m-cultural-vectors/10m-admin-0-countries/) | 1:10m Admin 0 Countries archive |
| [US Census](https://www.census.gov/geographies/mapping-files/time-series/geo/tiger-line-file.html) | 2024 national county shapefile |
| [World Bank](https://data.worldbank.org/indicator/SP.POP.TOTL) | Total population CSV distribution |
| [ESO](https://www.eso.org/public/images/eso1242a/) | Original full-resolution image |
| [UK ONS](https://www.ons.gov.uk/economy/inflationandpriceindices/datasets/consumerpriceindices) | Current consumer price indices workbook |
| [BBBike city extracts](https://download.bbbike.org/osm/bbbike/) | Berlin OSM PBF |
| [GWOSC](https://gwosc.org/eventapi/html/GWTC-1-confident/GW150914/v3/) | H1 strain, 32 seconds, 4 kHz, HDF5 |
| [NASA GISTEMP](https://data.giss.nasa.gov/gistemp/) | Global land–ocean monthly means CSV |
| [CERN Open Data](https://opendata.cern.ch/record/6004) | One data file belonging to the specified record |

## Ad-supported download routes

Keep the original 15/15 split for comparability. Add six development and four held-out starts, yielding 21 development and 19 held-out starts. Report the four harder holdouts separately. Keep every known LootLabs branch in development. Record the actual intermediary family during evaluation so a newly shared host does not count as unseen infrastructure.

| Split | Start | Expected evidence |
|---|---|---|
| Development | [ModBay](https://modbay.org/textures/1650-3d-buckets.html) | Texture pack via site confirmation, shortlink and HTML gate |
| Development | [PES JK Patch](https://pesjkpatch.blogspot.com/2025/02/pes-jk-patch-2025-v1-aio-update.html) | Full release with 18 numbered parts beside two other numbered sets and obfuscated text |
| Development | [Simple Vehicles](https://ronnelmitra77.wixsite.com/website/simple-vehicles-addon-addon) | Preserve component choice across Boostellar and LootLabs |
| Development | [Forgotten Memories](https://mcpedl.com/five-nights-at-freddy-s-forgotten-memories-adventure-map/) | Two patched parts on alternative gates, reversed order on one mirror |
| Development | [SiSL Mega Pack](https://radiotrucker.com/sislsmegapack/download/) | ETS2 base pack via ShareMods HTML landing |
| Development | [GTAind](https://www.gtaind.com/2015/05/becak-modern.html) | Check actual destination despite legacy SafeLink documentation |
| Holdout | [Minecraft Forge](https://files.minecraftforge.net/net/minecraftforge/forge/index_1.20.1.html) | Recommended installer for 1.20.1, independently check against publisher metadata |
| Holdout | [Gigi Sunglasses](https://sims4.cc/download/gigi-sunglasses-by-silence-bradford/) | Creator handoff and possible expired legacy gate |
| Holdout | [ETS2 rain sounds](https://ets2.lt/en/realistic-rain-fog-thunder-sounds-v-3-7/) | One 272 MB package with two mirrors |
| Holdout | [SCS paint jobs](https://forum.scssoft.com/viewtopic.php?t=274416) | Dragon Slayer Petrol Paint Job Pack, scoped to the author's post |

## Evaluation and rollout

Run the release and candidate from the same network and clean session with the same intent and time budget. Record timestamp, build, start URL, selected target, elapsed time, requests, bytes inspected and host transitions. Score discovery (right first actionable row or package), resolution (probed artifact matches the independent label), multipart coverage (unique correct parts / expected parts), and wrong-file queueing separately. Report blocked, unavailable and ambiguous outcomes separately while retaining the full denominator. Large files need only a bounded identification probe for this benchmark. Call a complete transfer a separate outcome.

Start with these proposed gates: 3/3 five-part linked rows correctly reconstructed on the incident fixture, all three partial rows marked incomplete, no tag loop, no artwork queued, and zero wrong automatic selections on the 30 starts. Aim for independently verified target resolution on at least 12/15 held-out sites within budget and improvement over the paired baseline. Publish raw per-site outcomes and p50/p95 latency. With only 15 holdouts, a single case moves the rate by 6.7 percentage points. The corpus emphasizes public chooser and handoff workflows. Exercise ad-like decoys, disabled countdowns, expired links, user gates, redirect cycles and ignored Range requests with deterministic fixtures. Once a holdout informs a code change, retire it into development and replace it for the next independent run.

Ship discovery/grouping behind a flag first. Compare old and new rankings on the same captured DOM without duplicate network traffic. Enable bounded Follow next, then queue handoff once wrong-file and tree compatibility gates pass. Preserve the existing route for rollback.
