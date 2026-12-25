# Builds a MossDL release: quality gate, bundled engine and core, store-ready
# browser extensions, and the Windows installers (NSIS and MSI).
#
# Optional, from the environment (nothing is signed or published without them):
#   WINDOWS_SIGN_COMMAND        Code signing, run by Tauri per file with %1 as the
#                               path, e.g. 'signtool sign /fd sha256 /tr http://timestamp.digicert.com /td sha256 /a "%1"'
#                               or Azure Trusted Signing's 'trusted-signing-cli ... %1'.
#   TAURI_SIGNING_PRIVATE_KEY   (+ _PASSWORD) The update signing key from `npx tauri signer generate`.
#   MOSSDL_UPDATER_PUBKEY      Its public half; baked into the app to verify updates.
#   MOSSDL_UPDATE_URL          Where the app reads latest.json, e.g. https://example.com/mossdl/latest.json
#   MOSSDL_DOWNLOAD_BASE_URL   Where the installers will be hosted; used to write latest.json.
#
# Output: dist/release/<version>/ with the installers, extension zips and, when
# updates are configured, the .sig files and latest.json to upload.
#
# -Preflight: build the engine + Rust helpers and smoke the packaged engine,
# then stop before the installers. Run this before tagging: it covers the
# steps every platform's release job shares. CI on main runs the test suite
# (and publish waits for it), so -Preflight skips the gate unless -Full.
param([switch]$SkipGate, [switch]$Preflight, [switch]$Full, [switch]$SkipFrontendBuild, [switch]$SkipExtensionPackage, [switch]$Parallel, [switch]$Locked)

$ErrorActionPreference = "Stop"
$env:PYTHONDONTWRITEBYTECODE = "1"
Set-Location (Resolve-Path "$PSScriptRoot/..")
$version = (Get-Content src-tauri/tauri.conf.json -Raw | ConvertFrom-Json).version
$out = "dist/release/$version"
New-Item -ItemType Directory -Force -Path $out | Out-Null

if (-not $SkipGate -and (-not $Preflight -or $Full)) {
  python scripts/check_all.py --profile ci
  if ($LASTEXITCODE -ne 0) { throw "Quality gate failed; not building a release." }
}

$buildEngineArgs = @{}
if ($Parallel) { $buildEngineArgs.Parallel = $true }
if ($Locked) { $buildEngineArgs.Locked = $true }
& "$PSScriptRoot/build_engine.ps1" @buildEngineArgs
if ($LASTEXITCODE -ne 0) { throw "Engine build failed." }
python "$PSScriptRoot/verify_packaged_engine.py"
if ($LASTEXITCODE -ne 0) { throw "Packaged engine smoke failed." }
if ($Preflight) {
  Write-Host "Release preflight passed (engine build, packaged smoke$(if ($Full) { ", quality gate" }))."
  exit 0
}

$overrides = @{ bundle = @{ windows = @{} } }
if ($env:WINDOWS_SIGN_COMMAND) {
  $overrides.bundle.windows.signCommand = $env:WINDOWS_SIGN_COMMAND
} else {
  Write-Warning "WINDOWS_SIGN_COMMAND is not set: the installers will be unsigned (SmartScreen will warn users)."
}
$updates = $env:TAURI_SIGNING_PRIVATE_KEY -and $env:MOSSDL_UPDATER_PUBKEY -and $env:MOSSDL_UPDATE_URL
if ($updates) {
  $overrides.bundle.createUpdaterArtifacts = $true
  $overrides.plugins = @{ updater = @{
    pubkey = $env:MOSSDL_UPDATER_PUBKEY.Trim()
    endpoints = @($env:MOSSDL_UPDATE_URL)
  } }
} else {
  Write-Warning "Update signing is not configured: this build will report 'updates not configured' in Settings."
}

New-Item -ItemType Directory -Force -Path ".build" | Out-Null
$configFile = Join-Path (Resolve-Path ".build") "tauri.release.json"
$overrides | ConvertTo-Json -Depth 5 | Set-Content -Encoding utf8 $configFile

if (-not $SkipFrontendBuild) {
  npm run build
  if ($LASTEXITCODE -ne 0) { throw "Frontend build failed." }
}
$previousConfig = $env:TAURI_CONFIG
try {
  $env:TAURI_CONFIG = Get-Content $configFile -Raw
  $cargoArgs = @("build", "--manifest-path", "src-tauri/Cargo.toml", "--release", "--features", "custom-protocol", "--bin", "transfer-manager")
  if ($Locked) { $cargoArgs += "--locked" }
  cargo @cargoArgs
  if ($LASTEXITCODE -ne 0) { throw "Desktop build failed." }
} finally { $env:TAURI_CONFIG = $previousConfig }
Copy-Item src-tauri/target/release/transfer-manager.exe src-tauri/target/release/MossDL.exe
# Purge any Python bytecode caches under bundled resource trees before Tauri packages them.
foreach ($resRoot in @("engine", "plugins", "scripts")) {
  if (Test-Path $resRoot) {
    Get-ChildItem -Path $resRoot -Recurse -Directory -Filter "__pycache__" -ErrorAction SilentlyContinue |
      Remove-Item -Recurse -Force
  }
}
npx tauri bundle --config $configFile
if ($LASTEXITCODE -ne 0) { throw "Installer bundling/signing failed." }

New-Item -ItemType Directory -Force -Path $out | Out-Null

if (-not $SkipExtensionPackage) {
  python scripts/build_browser_extension.py package --output "$out/browser-extension"
  if ($LASTEXITCODE -ne 0) { throw "Browser extension packaging failed." }
}

$bundle = "src-tauri/target/release/bundle"
Get-ChildItem "$bundle/nsis/*_$($version)_*.exe", "$bundle/msi/*_$($version)_*.msi", "$bundle/nsis/*_$($version)_*.sig", "$bundle/msi/*_$($version)_*.sig" -ErrorAction SilentlyContinue |
  Copy-Item -Destination $out

if ($updates) {
  $installer = Get-Item "$bundle/nsis/MossDL_$($version)_x64-setup.exe"
  $signature = Get-Content "$($installer.FullName).sig" -Raw
  $base = if ($env:MOSSDL_DOWNLOAD_BASE_URL) { $env:MOSSDL_DOWNLOAD_BASE_URL.TrimEnd("/") } else { "https://github.com/alecvs3/MossDL/releases/download/v$version" }
  @{
    version = $version
    pub_date = (Get-Date).ToUniversalTime().ToString("yyyy-MM-ddTHH:mm:ssZ")
    platforms = @{ "windows-x86_64" = @{ signature = $signature.Trim(); url = "$base/$($installer.Name)" } }
  } | ConvertTo-Json -Depth 5 | Set-Content -Encoding utf8 (Join-Path $out "latest.json")
  python "$PSScriptRoot/verify_release.py" $out
  if ($LASTEXITCODE -ne 0) { throw "Release signature verification failed." }
}

Write-Host "Release $version is in $out"
