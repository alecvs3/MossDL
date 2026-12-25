param(
  [string]$Output = "src-tauri/resources/transfer-engine",
  [string]$TransferCoreOutput = "src-tauri/resources/transfer-core",
  [string]$ArchiveWorkerOutput = "src-tauri/resources/archive-worker",
  [string]$NativeHostOutput = "src-tauri/resources/native-host",
  [switch]$Parallel,
  [switch]$Locked
)

# Unified cross-platform packager: delegate directly to scripts/build_engine.py so
# Windows, macOS, and Linux share one PyInstaller spec, identical media/metadata bundling
# (yt-dlp, yt-dlp-ejs, gallery-dl, settings_schema.json), and verify_media_bundle().
$ErrorActionPreference = "Stop"
$scriptPath = Join-Path $PSScriptRoot "build_engine.py"
$pyArgs = @(
  $scriptPath,
  "--output", $Output,
  "--transfer-core-output", $TransferCoreOutput,
  "--archive-worker-output", $ArchiveWorkerOutput,
  "--native-host-output", $NativeHostOutput
)
if ($Parallel) { $pyArgs += "--parallel" }
if ($Locked) { $pyArgs += "--locked" }
python @pyArgs
if ($LASTEXITCODE -ne 0) {
  throw "Engine bundling failed (scripts/build_engine.py exited with code $LASTEXITCODE)."
}
