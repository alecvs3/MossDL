#!/usr/bin/env bash
# Headline run: every automatable client, under its shipped defaults, on the scenarios
# that carry the comparison (METHODOLOGY section 4), isolated from the operator's
# session (METHODOLOGY section 5.1). Results land in benchmark/results/<run-id>.jsonl.
#
# Isolation: clients are started by the harness on the hidden desktop "MossDLBench"
# (--manage-apps --desktop), pinned to CPUs 4-15 at above-normal priority; the operator
# keeps CPUs 0-3. Trials whose outside CPU load averaged over MAX_OUTSIDE_CPU percent of
# the machine (default 40) are re-run. 40 is provisional: it was not set from an idle
# baseline (loads seen during trials: 8-42%). Every trial's noise is recorded.
#
# Before running:
#   - Close Motrix, AB DM, Mister DM, FDM, JDownloader, XDM, IDM and any stand-alone aria2c,
#     so the harness starts its own hidden instances (an app you started is used as-is
#     and stays on your desktop).
#   - Turn off each client's completion toasts (Windows shows those on any desktop).
#   - Avoid builds or test suites elsewhere; the noise guard re-runs, it can't undo.
# Usage: [SCENARIOS="smoke"] [CLIENTS="mossdl aria2"] runs/headline.sh <run-id> <transfer-core.exe> [runner args...]
set -euo pipefail
cd "$(dirname "$0")/.."
run_id=${1:?run id}; core=${2:?transfer-core.exe path}; shift 2

scenarios=${SCENARIOS:-lan-1g-single many-100x10m filehost-throttled high-latency flaky-drops}
clients=${CLIENTS:-mossdl aria2 motrix mister xdm abdm fdm jdownloader idm}
args=()
for s in $scenarios; do args+=(--scenario "$s"); done
for c in $clients; do args+=(--client "$c"); done

python -m harness.runner "${args[@]}" \
  --desktop --manage-apps --priority above_normal --cpus 4-15 \
  --harness-priority above_normal --harness-cpus 4-15 --max-outside-cpu "${MAX_OUTSIDE_CPU:-40}" \
  --opt mossdl.mode=engine --opt "mossdl.core_path=$core" \
  --opt motrix.confirmed=1 --opt "motrix.version=Motrix 1.8.19" \
  --opt mister.confirmed=1 --opt "mister.ipc=$APPDATA/misterdownloadmanager/ipc.json" \
  --opt xdm.confirmed=1 --opt xdm.version=9.0.12 \
  --opt abdm.confirmed=1 \
  --opt fdm.confirmed=1 --opt idm.confirmed=1 \
  --opt jdownloader.confirmed=1 --opt "jdownloader.jd_home=$LOCALAPPDATA/JDownloader 2" \
  --run-id "$run_id" "$@"
