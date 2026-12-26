#!/usr/bin/env bash
# Exercise the final SquashFS permissions and an offline first launch as a regular user.
set -euo pipefail

image=$(realpath "$1")
test_user=${2:?Pass a non-root test user}
python_bin=${3:-$(command -v python3)}
script_dir=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
test "$(id -u "$test_user")" -ne 0
work=$(mktemp -d)
trap 'rm -rf -- "$work"' EXIT
chmod 755 "$work"
install -d -o "$test_user" -m 700 "$work/profile"
install -d -o "$test_user" -m 700 "$work/profile/runtime"

offset=$(runuser -u "$test_user" -- "$image" --appimage-offset)
unsquashfs -quiet -no-progress -o "$offset" -d "$work/AppDir" "$image"
for launcher in AppRun AppRun.wrapped usr/bin/MossDL; do
    if ! runuser -u "$test_user" -- test -x "$work/AppDir/$launcher"; then
        stat -c '%A %U:%G %n' "$work/AppDir/$launcher"
        echo "AppImage launcher is not executable by $test_user: $launcher" >&2
        exit 1
    fi
done

"$python_bin" "$script_dir/finalize_appimage.py" --verify "$image" --appdir "$work/AppDir"

# Retain loopback for desktop IPC but isolate the process from external networking.
# The positional arguments belong to the shell inside the namespace.
# shellcheck disable=SC2016
unshare --net -- bash -euc '
    ip link set lo up
    runuser -u "$1" -- env -i PATH=/usr/bin:/bin HOME="$2/profile" \
        XDG_CONFIG_HOME="$2/profile/config" XDG_DATA_HOME="$2/profile/data" \
        XDG_CACHE_HOME="$2/profile/cache" XDG_RUNTIME_DIR="$2/profile/runtime" GDK_BACKEND=x11 \
        APPIMAGE="$3" APPDIR="$2/AppDir" \
        timeout 40s xvfb-run -a dbus-run-session -- bash -es
' bash "$test_user" "$work" "$image" <<'LAUNCH'
cd "$HOME"
"$APPDIR/AppRun" > app.log 2>&1 &
pid=$!
trap 'kill "$pid" 2>/dev/null || true; wait "$pid" 2>/dev/null || true' EXIT
for attempt in {1..30}; do
    if ! kill -0 "$pid" 2>/dev/null; then
        cat app.log >&2
        exit 1
    fi
    if xdotool search --onlyvisible --name '^MossDL$' getwindowgeometry %@; then
        echo "MossDL opened a window with networking disabled"
        exit 0
    fi
    sleep 1
done
cat app.log >&2
xdotool search --name . getwindowname %@ >&2 || true
find "$XDG_DATA_HOME" -path '*/logs/*.jsonl' -exec tail -n 20 {} \; >&2
echo "MossDL did not open a window within 30 seconds" >&2
exit 1
LAUNCH

# Reuse the complete worker/Explore/download smoke on the files actually
# extracted from the release AppImage, with no checkout resource fallback.
runuser -u "$test_user" -- env HOME="$work/profile" \
    XDG_CONFIG_HOME="$work/profile/config" XDG_DATA_HOME="$work/profile/data" \
    XDG_CACHE_HOME="$work/profile/cache" \
    "$python_bin" "$script_dir/verify_packaged_engine.py" \
    "$work/AppDir/usr/lib/MossDL/resources" \
    --plugins "$work/AppDir/usr/lib/MossDL/_up_/plugins"
