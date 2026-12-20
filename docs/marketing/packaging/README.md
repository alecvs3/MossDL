# Package-manager manifests (drafts)

Drafts for MossDL v0.1.1. Nothing here is submitted yet.

## winget (`winget/`)

- Validated with `winget validate --manifest docs/marketing/packaging/winget` (winget
  1.29): passes.
- Installer hash checked against the downloaded release asset and `SHA256SUMS.txt`.
- The installer is per-user (Tauri NSIS default), so `Scope: user`.
- To submit: fork `microsoft/winget-pkgs`, copy the three files to
  `manifests/a/alecvs3/MossDL/0.1.1/`, open a PR. Or run
  `wingetcreate submit docs/marketing/packaging/winget`, which opens the PR for you.
- Unsigned installers are accepted, but Microsoft's validation pipeline runs a malware
  scan. A clean VirusTotal result helps if a reviewer asks.
- The installer writes `Publisher: transfer` to Apps & Features, because Tauri derives it
  from the bundle identifier `ai.transfer.manager`. Set `bundle.publisher` in
  `src-tauri/tauri.conf.json` before the next release, then update `AppsAndFeaturesEntries`.
- For later versions, `wingetcreate update alecvs3.MossDL --version <v> --urls <url> --submit`
  can run from the release workflow.

## Scoop (`scoop/mossdl.json`)

- Extracts the NSIS installer with 7-Zip (tested: extracts cleanly to `MossDL.exe`,
  `resources/`, `_up_/`) and drops NSIS's `$PLUGINSDIR`.
- Not tested: running MossDL from an extracted folder (native-messaging registration for
  the browser extension, in-app updater). Test this with `scoop install
  .\docs\marketing\packaging\scoop\mossdl.json` before submitting.
- `ScoopInstaller/Extras` expects apps to be reasonably well known. With 0 stars, expect
  a "not notable enough" reply. The alternative is a personal bucket repo
  (`alecvs3/scoop-bucket`). Users run `scoop bucket add mossdl https://github.com/alecvs3/scoop-bucket`.
