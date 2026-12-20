# MossDL v0.4.2

This patch focuses on reliability and cross-platform installation.

- **Linux and macOS startup:** the native shell reveals the main window during WebKit startup, including when the machine is offline. The Linux AppImage is checked as a regular user with networking isolated.
- **MediaFire reliability:** file names and content verification follow the downloaded payload instead of stale landing-page metadata. Actual HTML error responses are still rejected.
- **Settings navigation:** download actions jump directly to the default save location, media mode, or account setting they concern.
- **Accurate download totals:** the Downloads footer reports total file size and active transfer speed at the correct scale.
- **Release verification:** the final AppImage, Debian package, RPM, and both macOS DMGs are tested using their packaged engine, provider workers, and a real fixture download checked by SHA-256. Linux packaging tools are excluded from release downloads.

## Signing and verification

Release assets include `SHA256SUMS.txt` and signed Windows updater artifacts. Windows Authenticode and macOS notarization are pending, so operating-system warnings may appear on first launch.
