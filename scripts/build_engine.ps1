param(
  [string]$Output = "src-tauri/resources/transfer-engine",
  [string]$TransferCoreOutput = "src-tauri/resources/transfer-core",
  [string]$ArchiveWorkerOutput = "src-tauri/resources/archive-worker"
)

$ErrorActionPreference = "Stop"
if (-not (Get-Command pyinstaller -ErrorAction SilentlyContinue)) {
  throw "Install PyInstaller before building the bundled Python engine."
}
# These imports are optional at runtime, so a build without them would succeed
# and silently ship an engine missing TLS impersonation or media support.
python -c "import curl_cffi, yt_dlp, patchright"
if ($LASTEXITCODE -ne 0) { throw "Install curl_cffi, yt-dlp and patchright before bundling the engine." }

# Provider hooks ship as bundle resources outside the frozen archive and the
# provider worker imports them at runtime, so static analysis never sees the
# engine modules they use. Bundle the worker, the whole provider package, and
# every engine module a shipped hook imports; a missing one only surfaces as a
# ModuleNotFoundError when a user's URL reaches that provider.
$hookImports = @(Get-ChildItem -Path plugins -Recurse -Filter *.py |
  Select-String -Pattern '^\s*(?:from|import)\s+(engine(?:\.\w+)*)(?:\s+import\s+(.+))?' |
  ForEach-Object {
    $module = $_.Matches[0].Groups[1].Value
    if ($module -ne "engine") { return $module }
    # `from engine import a, b`: each name that is a module file is a hidden import.
    foreach ($name in ($_.Matches[0].Groups[2].Value -split ",")) {
      $name = ($name.Trim() -split "\s+")[0]
      if (Test-Path "engine/$name.py") { "engine.$name" } else { Write-Host "Hook import engine.$name is not a module; skipped" }
    }
  } | Sort-Object -Unique)
if ($hookImports.Count -eq 0) { throw "No engine imports found in plugins/*.py; provider hook discovery is broken." }
Write-Host "Bundling $($hookImports.Count) engine modules imported by provider hooks"
$workerArgs = @("--hidden-import", "engine.plugin_worker", "--collect-submodules", "engine.providers")
foreach ($module in $hookImports) { $workerArgs += @("--hidden-import", $module) }

$challengeRules = (Resolve-Path "engine/challenge_rules.json").Path
$tlds = (Resolve-Path "engine/tlds.txt").Path
pyinstaller --clean --onefile --name transfer-engine `
  --add-data "${challengeRules}:engine" `
  --add-data "${tlds}:engine" `
  --collect-all patchright `
  @workerArgs `
  --exclude-module playwright `
  --exclude-module camoufox `
  --exclude-module numpy `
  --exclude-module PIL `
  --exclude-module Pillow `
  --exclude-module onnxruntime `
  --exclude-module ddddocr `
  --exclude-module scipy `
  --exclude-module torch `
  --exclude-module tkinter `
  --distpath $Output --workpath .build/pyinstaller --specpath .build/pyinstaller engine_entrypoint.py
if ($LASTEXITCODE -ne 0) { throw "Engine bundling failed." }

New-Item -ItemType Directory -Force -Path $TransferCoreOutput | Out-Null
cargo build --manifest-path src-tauri/Cargo.toml --release --bin transfer-core
if ($LASTEXITCODE -ne 0) { throw "Transfer core build failed." }
$coreName = if ($env:OS -eq "Windows_NT") { "transfer-core.exe" } else { "transfer-core" }
Copy-Item -Force "src-tauri/target/release/$coreName" (Join-Path $TransferCoreOutput $coreName)

New-Item -ItemType Directory -Force -Path $ArchiveWorkerOutput | Out-Null
cargo build --manifest-path src-tauri/Cargo.toml --release --bin archive-worker
if ($LASTEXITCODE -ne 0) { throw "Archive worker build failed." }
$archiveName = if ($env:OS -eq "Windows_NT") { "archive-worker.exe" } else { "archive-worker" }
Copy-Item -Force "src-tauri/target/release/$archiveName" (Join-Path $ArchiveWorkerOutput $archiveName)
