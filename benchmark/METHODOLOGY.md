# Benchmark methodology: MossDL vs IDM, FDM, JDownloader 2, AB Download Manager, Motrix, Mister Download Manager, XDM

Goal: numbers that a sceptical reader, or a competitor's developer, could reproduce and
would accept as fair. Rule zero: **no number is published unless it was measured by this
harness (or by the documented manual protocol) and its raw record is kept in `results/`.**

## 1. Principles

1. **Controlled first, real-world second.** Most scenarios use the harness server
   (`harness/server.py`). It serves deterministic, incompressible content with exact
   network conditions, so differences come from the clients. The public-CDN scenario
   corroborates the controlled results but is never the headline. This mirrors the
   repo's own `engine/benchmarking.py` ("fixture is release gate, live is corroborating only").
2. **Two policies, always labelled.**
   - `defaults`: each app exactly as installed. This is what users get, and connection
     defaults differ a lot: JD 1, MossDL and IDM 8, Motrix 64.
   - `equalized`: the same connections per file (8) and concurrent downloads (4) for
     everyone, so the comparison is engine against engine.

   Charts must say which policy they show. Never mix the two in one bar group.
3. **Correctness gates speed.** Each file's SHA-256 is compared with the expected value
   (computed from the generator, or published for public files). A trial whose output is
   wrong counts as failed and is excluded from speed statistics. The success rate is
   shown next to every median.
4. **What a feature a competitor lacks counts for.** Scenarios a client cannot run (IDM
   and a pasted HLS URL, AB DM and HLS, Motrix and HLS, file-host plugins) are recorded
   as `unsupported`, with the reason, and shown as "not supported" in the charts. They are
   **never** scored as zero speed and never silently omitted.
5. **The harness must not be the bottleneck.** Run `python -m harness.selftest` on the
   test machine. On the development machine (loopback, in-process Python server) it
   measured about **361 MiB/s with 1 connection, 488 MiB/s with 8, and 466 MiB/s with 32**
   for 1 GiB. Any result at 90% or more of the ceiling is *server-bound* and must be
   labelled that way. For headline "fast link" numbers, run the server on a second machine
   over wired gigabit (`python -m harness.server --host 0.0.0.0` on a trusted LAN) so the
   link, not the harness, is the cap.

## 2. Scenarios (`harness/scenarios.py`)

| Name | Payload | Server profile | What it shows |
|---|---|---|---|
| `lan-1g-single` | 1 x 1 GiB | unshaped | Client ceiling, CPU/RAM per GiB, disk behaviour (pre-allocation, temp-file assembly) |
| `many-100x10m` | 100 x 10 MiB | unshaped | Queueing, per-task overhead, concurrency policy. **Note:** MossDL does not segment files of 16 MiB or less |
| `tiny-1000x64k` | 1000 x 64 KiB | unshaped | Pure per-task overhead (optional, 3 trials) |
| `filehost-throttled` | 256 MiB | 1 MiB/s per connection, max 8 connections, 503 beyond | The classic file-host case: throughput scales with connections up to the cap |
| `filehost-strict` | 128 MiB | 1 MiB/s per connection, **max 2**, 503 + Retry-After beyond | Does the client back off and finish, or fail? |
| `high-latency` | 256 MiB | 150 +/- 20 ms before each response | Request-latency sensitivity. For true RTT, also run with a packet shaper (section 5) |
| `flaky-drops` | 256 MiB | every response cut after 16 MiB | Retry and range-resume inside a session |
| `no-range` | 256 MiB | Range ignored, not advertised | Correct fallback to a single stream |
| `resume-kill` | 512 MiB | 4 MiB/s per connection | Process tree hard-killed at 40% of bytes, relaunched. Metrics: correctness, re-downloaded bytes (`server.overhead_ratio`), time to finish |
| `hls-vod` | 300 x 1 MiB segments | unshaped | Playlist handling, byte-exact concatenation (synthetic segments, see section 7) |
| `public-cdn` | e.g. an Ubuntu ISO with its published SHA-256 | real internet, TLS | Corroboration only: interleaved, at least 5 rounds, time of day recorded |
| `idle-footprint` | none | none | App launched and idle for 60 s: background CPU and RAM of the full app (MossDL: `MossDL.exe` + WebView2 + engine + core) |
| `smoke` | 64 MiB + 10 x 4 MiB | unshaped | Harness self-check only. Never published |

File-host plugin coverage (MEGA, Gofile, and so on) is **not** a speed benchmark. It is a
capability matrix: for each host, can the client fetch a public test link without manual
steps? It is run by hand with the authors' own uploads, recorded as yes/no/manual, and
compared only with JDownloader, the one competitor with host plugins. Never benchmark
against third-party uploads or hammer real hosts.

## 3. Metrics (`harness/result.schema.json`)

| Metric | Definition | Source |
|---|---|---|
| Total time | `completed_at - submitted_at`. Submission is the moment the harness issues the add/start command to an already-running, idle client | runner clock |
| Goodput | payload bytes / total time | derived |
| TTFB | first payload byte sent by the server minus `submitted_at` | server, clock-offset corrected |
| Wire throughput | payload / (last byte - first byte), which excludes submission overhead. This is the fair metric for semi-manual clients such as FDM | server |
| CPU seconds, CPU s/GiB | user+system CPU of the client's whole process tree during the trial | psutil sampler, 250 ms |
| Peak RAM | peak sum of working sets over the process tree. `sum_process_peak_wset_bytes` is an upper bound | psutil |
| Disk write amplification | bytes the tree wrote / payload. This exposes temp-file assembly (IDM on another volume), pre-allocation, journals | psutil `io_counters` |
| Connections used | server-observed peak concurrent payload connections | server |
| Overhead ratio | bytes the server sent / payload - 1. This exposes overlapping ranges and restart-from-zero | server |
| Correctness | SHA-256 per file. Leftover temp files and unexpected files are listed | harness |

Completion is decided from evidence the harness controls, not from the app's UI:

- every file is present under its final name at the expected size;
- no temp sibling exists (`.part`, `.aria2`, `.crdownload`, ...);
- the harness server reports no active payload connections;
- the client's own status API, where one exists, agrees;
- sizes and mtimes stay unchanged for 0.5 s.

`completed_at` is the moment these first held.

## 4. Trials and statistics

- **1 warm-up round** per client, scenario and policy, recorded with `warmup: true` and
  excluded. JVM clients (JD, AB DM) especially need this.
- **5 measured rounds** by default (3 for `tiny-1000x64k` and `idle-footprint`). Raise
  this to 10 if the IQR is more than 10% of the median. That is the same spirit as the
  Phoronix dynamic run count.
- **Interleaving:** in each round the client order is shuffled with a fixed seed
  (`--seed`), so thermal drift, background activity and CDN time-of-day affect every
  client alike.
- **Reporting:** median, IQR, min/max, n_ok/n, and a seeded bootstrap 95% CI of the
  median (`harness/aggregate.py`). Means are not headlined.
- **Claims:** "A is faster than B" only when the two 95% CIs do not overlap. Otherwise
  say "within measurement noise".
- **Cold runs:** "first run after app launch" is a separate, clearly named variant. Record
  it by relaunching the app before a round, not by mixing it into warm results.

### 4.1 Adaptive trials (`--adaptive`, off by default)

Fixed rounds spend as much time on a client whose repeats agree to 0.5% as on one that
swings by 30%. With `--adaptive`, each (scenario, policy, client) cell gets another round
until the first of these holds (`harness/stopping.py`). The reason is stored in the record
(`adaptive.stop`) and shown by `aggregate.py` (`stop`):

| Reason | Rule |
|---|---|
| `ci` | At least 3 ok trials, and the 95% CI of the median total time has a half-width of at most `--ci-target` (default 0.05, i.e. 5%) of the median |
| `capped` | The minimum number of rounds is done, `ci` does not hold, and the median is above `--slow-cap SECONDS`. Off unless given. Listed in the aggregate footnote |
| `failing` | The minimum number of rounds is done and none succeeded |
| `no-metric` | The minimum is done and the scenario has no total time (`idle-footprint`) |
| `max` | `--max-trials` (default 5) measured rounds |

- The minimum is 3, or `--trials` when that is higher. Rounds that failed count towards the
  minimum and maximum, not towards the interval. Warm-ups and rejected attempts count
  towards neither.
- **The interval** is the seeded percentile bootstrap that `aggregate.py` publishes, so the
  stopping rule and the published number agree. **With 5 or fewer trials it equals the
  observed range (min to max)**, so the rule then reads "the slowest and fastest trial
  differ by at most 10% of the median". By binomial order statistics, that range covers the
  true median with probability 75% (n=3), 87.5% (n=4) and 93.75% (n=5). A distribution-free
  95% interval needs at least 6 trials. Call a 3 to 5 trial interval "range of n", not
  "95%", when a claim depends on it, and use `--max-trials 10` for such claims.
- Looking at the data after every round and stopping when it agrees makes intervals
  slightly too narrow on average. State that a run was adaptive, and give n per row. Do
  not mix adaptive and fixed runs in one bar group.
- **Interleaving is kept:** every unfinished client gets one turn per round, in a shuffled
  order. The order of round *r* depends only on the seed, scenario, policy and *r*, so a
  resumed run sees the same order.

## 5. Environment and fairness rules

Recorded automatically (`results/<run>.env.json`, via `harness/env.py`, read-only): OS
build, CPU, core counts, RAM, destination volume and filesystem, disk model, power
scheme, Defender real-time state, NIC link speeds, CPU load at start, Python and psutil
versions, and all CLI arguments.

The operator must:

1. Use a machine that is otherwise idle: no browser, no sync clients, no Windows Update.
   Use AC power and the High performance plan, and record it.
2. **Antivirus:** real-time scanning inspects every written file and costs throughput
   unevenly. Either (a) run with the destination folder excluded, for all clients, or (b)
   leave Defender on for all clients. Record which. The harness never changes security
   settings; the operator does it by hand.
3. Use one destination volume for every client, an NVMe/SSD with at least 3x the payload
   free. Place IDM's temporary directory on the **same volume** (otherwise IDM pays for a
   cross-volume copy) and record it.
4. Turn off anything that is not downloading: auto-extract, virus-scan-after-download,
   completion popups and sounds, "open folder when done", speed limits, clipboard
   monitoring and scheduled queues.
5. Clear finished entries between trials (the adapters print a reminder where they
   cannot do it themselves). The harness deletes each destination between trials.
6. **MossDL-specific:** the engine persists learned per-host concurrency ceilings in
   `<install>/logs/host_concurrency_profiles.json`, outside the data dir. That state is
   recorded in each engine-mode record (`client.settings.learned_host_profile`). For
   fresh-install parity, start from a file without the test host and say so.
7. Do not run the benchmark against real file hosts or other people's servers at scale.
   The public-CDN scenario uses mirrors that publish speed-test or ISO files, and 5
   rounds at most.
8. Packet-level conditions (true RTT, loss) come from a shaper, not the harness:
   toxiproxy (latency/bandwidth toxics) or clumsy on Windows, or `tc netem` on a Linux
   router between two machines. Record the tool and its parameters.
9. HTTP/1.1 only in the controlled scenarios. IDM 6.43 advertises HTTP/2 improvements and
   several clients use TLS stacks with different costs, so HTTP/2 and TLS are covered only
   by the public-CDN scenario. Say so in the article.

### 5.1 Isolation: benchmarking on a machine someone is using

Rule 1 (an idle machine) is the gold standard. When the benchmark PC is also the
operator's workstation, the harness offers in-host isolation (`harness/isolation.py`,
the single launch point every adapter uses) and a noise guard. Every setting is applied
identically to every client and recorded in `env.json` (`isolation`) and in each record
(`isolation`, `noise`).

| Layer | Flag | Stops benchmark → operator | Stops operator → benchmark |
|---|---|---|---|
| Hidden desktop | `--desktop [NAME]` | Client windows, dialogs and focus steals stay on desktop `WinSta0\MossDLBench`, which is never shown. | No |
| Priority class | `--priority above_normal` | No (raises benchmark priority) | Yes, for CPU contention |
| CPU set | `--cpus 8-15` (clients), `--harness-cpus 6-7` | Yes: the clients cannot use the other logical CPUs | Partly: the operator's apps can still use those CPUs |
| Noise guard | `--max-outside-cpu PCT`, `--noise-retries N` | No | Trials with too much outside load are re-run and counted |
| Managed apps | `--manage-apps` | The harness starts Motrix, AB DM, Mister DM or a private aria2c on the hidden desktop and closes them at the end. | No |

How it works: launched processes join one Windows **job object**. Its priority class and
affinity limits bind every descendant, and clients cannot change them. KILL_ON_JOB_CLOSE
means nothing the harness started can outlive it as an invisible orphan. With
`--desktop` the process is created with `STARTUPINFO.lpDesktop` set to the hidden
desktop, and children inherit it. No admin rights are needed.

What the hidden desktop cannot hide:

- **Store/MSIX apps.** The system starts the packaged app outside the job, on the
  operator's desktop. Windows 11 Notepad behaves this way. Every benchmarked client is a
  Win32 install, and `--manage-apps` warns if a client's process escapes the job.
- **Toast notifications.** These go through the notification platform. Turn completion
  notifications off in every client (rule 4).
- **ConPTY's zero-size `PseudoConsoleWindow`.** It appears on the default desktop and
  cannot be seen.
- **An app the operator already started.** It keeps running where it was started.
  `--manage-apps` uses it as-is, records `isolation.app.managed=false`, and never closes it.

Fairness:

- The desktop, job and limits are the same for every client, and the interleaved client
  order (section 4) is unchanged.
- A hidden desktop adds no I/O or network layer. Disk and loopback are the host's own, so
  results remain comparable with unisolated runs.
- GUI clients keep running normally there. Chromium/Electron may throttle painting of
  windows nobody sees, which removes UI cost that would otherwise land on the client's
  CPU figure. That is the same for every client, but `idle-footprint` should be measured
  on the visible desktop.
- Do not pin clients to fewer logical CPUs than the busiest client needs. Use the same
  CPU set for every client and report it.

Noise guard (`harness/noise.py`): outside CPU = machine busy time − client tree − harness
process. It is computed per trial, together with the 1-second peak, the top 5 outside
processes, outside I/O and machine disk bytes. With `--max-outside-cpu`, a measured trial
over the threshold is written with `noise.rejected=true` and re-run immediately, up to
`--noise-retries` times. The last attempt is always kept and flagged
`noise.retries_exhausted`. Every rejection is printed. `aggregate.py` excludes rejected
attempts and reports `n_noise_rejected` / `n_noise_kept_over` per row, plus a footnote.

Choosing a setup (Windows 11 Home):

1. **A second PC on the LAN** running the clients, with the harness server on another
   machine (`--server-url`). This gives the cleanest isolation in both directions and the
   real-NIC numbers we want anyway (section 7). It costs a spare machine.
2. **This PC with `--desktop --manage-apps --priority above_normal --cpus 4-15
   --max-outside-cpu 10`.** This stops windows and focus theft and keeps CPUs 0-3 for the
   operator. Noisy trials are re-run and counted. Remaining interference: shared disk,
   memory bandwidth and thermals. It is zero setup.
3. **A VirtualBox or VMware Workstation Pro VM (both free).** It isolates windows
   completely. However, this host already runs the Windows hypervisor (VBS is on), so
   both run on top of it through WHP, and their virtual disk and NAT/bridged network
   distort absolute throughput. That distortion is the same for every client, but the
   numbers are not comparable with bare-metal runs, and the VM still shares CPU and disk
   with the operator. Use it for UI-automation convenience, not headline numbers.
4. **A second local user account** (fast user switching). Windows from a disconnected
   session are never shown, so it is equivalent to the hidden desktop for windows. It
   needs separate per-user installs and settings for every client (most of them install
   per user under `%LOCALAPPDATA%`), and it shares CPU and disk. It brings no fairness gain
   over option 2.
5. Windows Sandbox and Hyper-V are **not available on Home** (Pro/Enterprise/Education
   only).

## 6. Driving each client

| Client | Adapter | Submission | Completion | Status |
|---|---|---|---|---|
| MossDL | `mossdl` (`mode=core` or `engine`) | Child process: warm, idle, then "go" | Driver events + files | **Runnable** |
| Motrix 1.8.19 | `motrix` | aria2 JSON-RPC `aria2.addUri`; port/secret read from the running engine's command line | `tellStatus == complete` + files | **Runnable** (winget default is v2 beta; pin `--version 1.8.19`) |
| aria2 1.37 (neutral reference) | `aria2` | aria2 JSON-RPC :6800; matched by pid, never Motrix's bundled aria2c | same | **Runnable**; start `aria2c --enable-rpc` first |
| Mister DM 0.5.2 | `mister` | Local API from `%APPDATA%\misterdownloadmanager\ipc.json` (`misterdownloadmanager-cli api on`) | Files (`.mdm.part` renamed) | **Runnable** |
| XDM 9.0.12 | `xdm` | `xdm-app.exe --headless -o DIR -f NAME -s N -y --quiet URL`, one JVM per file | Exit code + files | **Runnable**; resume/HLS unsupported headless |
| AB DM 1.11.4 | `abdm` | `POST :15151/start-headless-download` with `startDownload`, `X-API-Key` from `appSettings.json` | Files | **Runnable**; the adapter removes each trial's list items (`ABDownloadManagerCli download remove`), else re-runs get `name_1.bin` |
| JDownloader 2 r50639 | `jdownloader` | Private copy of the install (`%LOCALAPPDATA%\mossdl-bench\jdownloader2`); Deprecated local API :3128 `linkgrabberv2/addLinks` (autostart, AutoConfirmDelay 0); policy via `config/set` | Files (`.part` renamed at the end); API for failed links | **Runnable** with `--desktop`; operator's JD untouched |
| IDM 6.43.19 | `idm` | `IDMan.exe /n /a /d URL /p DIR /f NAME` per file, then `/s` | Files (moved from DwnlData at the end) | **Runnable** with `--opt idm.confirmed=1 --desktop NAME`. Needs a registered IDM; exit it first (tray > Exit). The adapter sets connections (default 8), queue size (default 4) and no completion dialog, holds the operator's own queue, and restores all of it after each trial. No settings by hand |
| FDM 6.36 | `fdm` | `fdm.exe --url URL` + **one click per URL** | Files | Semi-manual; compare on wire throughput |
| Persepolis 5.2 | `persepolis` | `--link URL --name NAME` with "Don't show add link window" on | Files (`.persepolis` control file removed) | Written, not yet smoke-tested |
| Neat DM 1.4.24 | `neatdm` (not registered) | Extension WebSocket :10007 | NeatDB.db | **Excluded** at the operator's request: server sent 36-43% extra bytes in 3 smoke trials (1 of 3 timed out; run 20261127-204133). Cause not established; adds sent <1 s apart are also dropped |

"Settings by hand" means the operator sets connections and concurrency in the app and
passes `--opt <client>.confirmed=1`. The runner refuses to drive any installed GUI client
(everything except `mossdl` and `aria2`) until that option is given; such clients are
recorded as `unsupported` with the reason.

MossDL modes:

- **core** measures the shipped Rust core through `RustTransferBackend`, with production
  defaults (8 connections, 16 MiB minimum segment, 6 concurrent).
- **engine** runs a private `EngineService` (queueing, plugin resolution, host
  admission) exactly as the UI does.

Neither mode includes the WebView UI. The UI's cost is measured by `idle-footprint`
against the installed app. **Publish engine-mode numbers as "MossDL". Core-mode numbers
are an engineering reference, labelled "MossDL transfer core".**

## 7. Scenario caveats to state in every write-up

- `hls-vod` segments are synthetic bytes, not real MPEG-TS. That is fine for clients that
  concatenate, but a client that remuxes to MP4 will not match byte for byte. For those
  clients, serve a real ffmpeg-generated HLS folder with `--static-dir` and check
  duration and stream count with ffprobe instead of SHA-256.
- `high-latency` adds per-request delay only (section 5.8).
- The harness server is Python. Treat results near the self-test ceiling as server-bound.
- Loopback is not a network: no NIC offload, no real congestion. The LAN setup is the
  one to quote for "fast link" claims.

## 8. Running it

From `benchmark` (Python 3.10+, `psutil`). **psutil is not in the repo's
`requirements.txt`; add it there or install it in a separate venv. The harness does not
install anything.**

```text
python -m harness.selftest                                   # server correctness + ceiling
python -m harness.runner --scenario smoke --client mossdl    # 1-minute smoke
python -m harness.runner --scenario lan-1g-single --scenario many-100x10m --scenario filehost-throttled \
    --client mossdl --opt mossdl.mode=engine --client motrix --client jdownloader \
    --opt jdownloader.jd_home="C:/Users/<you>/AppData/Local/JDownloader 2.0" --opt jdownloader.confirmed=1 \
    --policy both
python -m harness.runner --scenario public-cdn --client mossdl --public-url <iso-url> \
    --public-sha256 <hex> --public-size <bytes>
python -m harness.aggregate "results/*.jsonl" --csv results/summary.csv --md results/summary.md
```

Isolated run on a machine in use (section 5.1):

```text
python -m harness.runner --scenario lan-1g-single --client mossdl --client motrix --client abdm --client mister \
    --opt motrix.confirmed=1 --opt abdm.confirmed=1 --opt mister.confirmed=1 \
    --desktop --manage-apps --priority above_normal --cpus 4-15 --harness-cpus 2-3 \
    --max-outside-cpu 10 --noise-retries 2
python -m harness.isolation windows                       # what is open on the hidden desktop (stuck dialogs?)
python -m harness.isolation demo --cpus 8-15 -- <exe>     # check a client stays off the visible desktop
```

| Flag | Effect |
|---|---|
| `--desktop [NAME]` | Start clients on hidden desktop NAME (default `MossDLBench`) |
| `--priority CLASS` | Priority class of every launched client tree (`below_normal`, `normal`, `above_normal`, `high`) |
| `--cpus SET` | Logical CPUs for launched client trees, e.g. `4-15` or `0,2,4-7` |
| `--harness-priority`, `--harness-cpus` | The same for the harness process (runner, sampler, in-process server) |
| `--manage-apps` | Start Motrix / AB DM / Mister DM (or a private `aria2c` on `--opt aria2.port`) if not running, and close them at the end. `--opt <client>.exe=` overrides the install path |
| `--max-outside-cpu PCT` | Re-run a measured trial whose outside CPU average exceeds PCT % of the machine |
| `--noise-retries N` | Re-runs per trial (default 2); the last is kept and flagged |

| `--adaptive`, `--max-trials N`, `--ci-target F`, `--slow-cap SECONDS` | Adaptive trials (section 4.1) |
| `--plan-only` | Print the trial count and time estimate, run nothing |
| `--resume` | Continue `--run-id` after an interruption (below) |

The headline script passes extra arguments through, so it needs no change:

```text
runs/headline.sh <run-id> <transfer-core.exe> --trials 3                      # fixed 3 rounds
runs/headline.sh <run-id> <transfer-core.exe> --adaptive --slow-cap 120       # 3 to 5 rounds per client
runs/headline.sh <run-id> <transfer-core.exe> <the same arguments> --resume   # continue an interrupted run
```

**Plan and ETA.** At the start the runner prints the number of trials and an estimate per
scenario. Trial times come from the newest `results/*.jsonl` that has the same scenario
(payload and profile), policy, client and mode, else from theory (per-connection cap times
the client's default connections). Trials of the current run replace them as they finish.
In adaptive mode the number of rounds is a forecast from the spread seen so far.

**Resume.** Trials already recorded as ok are skipped (a noise-rejected attempt is not a
recorded trial, but it counts towards `--noise-retries`). Failed trials are run again and
**the failed records stay in the file**, so n grows and the success rate keeps them. In a
fixed run every failed round is retried; in an adaptive run only while its cell is
unfinished. A client with measured rounds left repeats its warm-up in that scenario, because
the apps were restarted. A partial last line, left by a crash, is cut from the results file
and kept in `<run>.resume-N.env.json`, which also records the environment of the resumed
part. The resume is refused (exit code 2, reasons printed and written to the event stream
as `resume_refused`) when a scenario list, client list, policy, `--opt`, isolation, noise or
stopping parameter differs, when a scenario definition or client version changed, or when
another process is running the same run id.

**Event stream.** `results/<run>.events.jsonl` gets one JSON object per line, flushed at
once: `{"t": epoch seconds, "type": ..., ...}`. It is a progress feed for dashboards.
Statistics come only from `<run>.jsonl`.

| Type | Fields |
|---|---|
| `plan` | `run_id, total_trials, est_seconds, scenarios, clients, policies, args` (secret `--opt` values redacted) |
| `client_unavailable` | `client, reason` (not usable in the whole run) |
| `scenario_start`, `scenario_end` | `scenario, policy` |
| `trial_start` | `scenario, policy, client, round, warmup, index, total, est_seconds` (this trial), `eta_seconds` (whole run) |
| `heartbeat` | `active` ("scenario/client/round"), at trial start and every 5 s |
| `trial_end` | `scenario, policy, client, round, warmup, status, goodput_mibs, total_s, cpu_s, peak_rss_mib, noise_avg_pct, rejected, error` |
| `noise_reject` | `scenario, client, round, avg_pct, threshold, attempt` |
| `run_end` | `run_id, duration_s, results_path, totals, completed` (false if interrupted) |
| `resume_refused` | `run_id, reasons` |

`client` is the CLI id. Each noise re-run emits its own `trial_start`/`trial_end` with the
same `index`. An unsupported scenario emits `trial_end` alone, with status `unsupported`,
and does not advance `index`. Resumed trials count in `index` and `total`, not in
`est_seconds`. A resume appends another `plan` to the same file.

When a trial fails with `--desktop`, its notes list the windows open on the hidden
desktop, so a modal dialog that blocked a client is visible in the record.

LAN setup: on the server machine run `python -m harness.server --host 0.0.0.0 --port
8765 [--conn-rate ...]`, then run the runner with `--server-url http://<server-ip>:8765`.
The server's profile is set by its own flags, so start one server per shaped scenario.

## 9. Smoke run status (2026-09-26)

`results/smoke-20260926.jsonl` holds single-trial runs of MossDL core mode on the
development machine (loopback). **These are harness validation runs, not benchmark
results, and must not be quoted.** They exercised every code path and showed:

- `filehost-strict` fails in core mode (503 cap);
- `resume-kill` finished correctly but the server sent 1.41x the payload.

Both are filed for investigation (RESEARCH.md section 0).
