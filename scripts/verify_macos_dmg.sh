#!/usr/bin/env bash
# Check the mounted, final DMG on the actual macOS host and architecture.
set -euo pipefail

dmg=$(python3 -c 'import pathlib, sys; print(pathlib.Path(sys.argv[1]).resolve())' "$1")
script_dir=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
work=$(mktemp -d)
mount="$work/mount"
pid=""
cleanup() {
    if [[ -n "$pid" ]]; then
        kill "$pid" 2>/dev/null || true
        wait "$pid" 2>/dev/null || true
    fi
    if [[ -d "$mount/MossDL.app" ]]; then
        hdiutil detach "$mount" -quiet
    fi
    rm -rf -- "$work"
}
trap cleanup EXIT
mkdir -p "$mount" "$work/profile"
hdiutil attach "$dmg" -readonly -nobrowse -mountpoint "$mount" -quiet
app="$mount/MossDL.app"
test -x "$app/Contents/MacOS/MossDL"
resources="$app/Contents/Resources"

# Launch with an isolated home, including the Foundation home override.
export HOME="$work/profile" CFFIXED_USER_HOME="$work/profile"
cd "$HOME"
"$app/Contents/MacOS/MossDL" > "$work/app.log" 2>&1 &
pid=$!
if ! swift - "$pid" <<'SWIFT'
import Foundation
import CoreGraphics

let pid = Int32(CommandLine.arguments[1])!
let deadline = Date().addingTimeInterval(30)
while Date() < deadline {
    guard kill(pid, 0) == 0 else { exit(1) }
    let windows = CGWindowListCopyWindowInfo([.optionOnScreenOnly, .excludeDesktopElements], kCGNullWindowID) as? [[String: Any]] ?? []
    for window in windows {
        let owner = window[kCGWindowOwnerPID as String] as? NSNumber
        let layer = window[kCGWindowLayer as String] as? NSNumber
        let bounds = window[kCGWindowBounds as String] as? [String: NSNumber]
        if owner?.int32Value == pid && layer?.intValue == 0 && (bounds?["Width"]?.doubleValue ?? 0) >= 700 && (bounds?["Height"]?.doubleValue ?? 0) >= 500 {
            print("MossDL opened a window on macOS")
            exit(0)
        }
    }
    Thread.sleep(forTimeInterval: 0.5)
}
exit(1)
SWIFT
then
    cat "$work/app.log" >&2
    echo "MossDL did not open its main window on macOS" >&2
    exit 1
fi
kill "$pid"
wait "$pid" || true
pid=""

# Use the packaged helpers and provider manifests inside the mounted bundle.
python3 "$script_dir/verify_packaged_engine.py" "$resources/resources" \
    --plugins "$resources/_up_/plugins"
