<#
    Study scaffold for the Hermes timeline reconstruction project.

    Creates the directory structure for the study in the folder you run it from.
    Safe to re-run: existing folders and files are left alone.

    Usage, from your project folder in the VS Code terminal:
        .\scaffold.ps1

    If PowerShell blocks the script, run this once in the same terminal:
        Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass
#>

$ErrorActionPreference = "Stop"
$root = Get-Location

Write-Host "Scaffolding study structure in: $root" -ForegroundColor Cyan
Write-Host ""

# ── Directory structure ────────────────────────────────────────────────
# Organised by pipeline stage, not by file type, so the corpus stays
# navigable a year from now.

$dirs = @{
    "harness"                = "Capture harness code. Built once acquisition method is confirmed."
    "harness/profiles"       = "Per-agent target profiles. One file per agent. Hermes first."
    "scenarios"              = "Authored scenario definitions. Each activity carries a canary string."
    "provenance"             = "Environment records, version pins, tool versions, AI-assistance log."
    "provenance/acquisition" = "Output of acquisition_test.py. First provenance record."
    "groundtruth"            = "Activity logs from phase one. SEALED before reconstruction begins."
    "groundtruth/predictions"= "Prediction register. Written and sealed BEFORE any collection."
    "captures"               = "Raw captures. One subfolder per run."
    "captures/baseline"      = "Idle baseline captures. The noise floor."
    "captures/probes"        = "Instrumentation probe captures."
    "filelayer"              = "Git repository over the Hermes home. Never pushed."
    "evidence"               = "Phase two input. Disk state only, ground truth stripped out."
    "reconstruction"         = "Phase two workspace. Must never reference groundtruth/."
    "scoring"                = "Comparison of reconstructed timelines against the sealed log."
    "notes"                  = "Verification tracker, negative space log, reading notes."
    "workdir"                = "Hermes launch directory. Keep this empty of personal files."
}

foreach ($d in $dirs.Keys | Sort-Object) {
    $path = Join-Path $root $d
    if (Test-Path $path) {
        Write-Host "  exists  $d"
    } else {
        New-Item -ItemType Directory -Path $path -Force | Out-Null
        Write-Host "  created $d" -ForegroundColor Green
    }
    # Drop a README stub so every folder explains itself.
    $readme = Join-Path $path "README.md"
    if (-not (Test-Path $readme)) {
        Set-Content -Path $readme -Value "# $d`n`n$($dirs[$d])`n" -Encoding UTF8
    }
}

# ── Git ignore, to keep credentials and bulk data out of any repo ──────
# The filelayer repo is separate and strictly local. This .gitignore is
# for the STUDY repo, if you version the harness code.

$gitignore = Join-Path $root ".gitignore"
if (-not (Test-Path $gitignore)) {
    $content = @"
# Captured evidence and ground truth never belong in a shared repo.
captures/
filelayer/
evidence/
groundtruth/
reconstruction/
scoring/
workdir/

# Credentials. Hermes config carries API keys.
*.env
.env
auth.json
**/config.yaml

# Acquisition test output contains full paths and hashes.
provenance/acquisition/*/

# Python
__pycache__/
*.pyc
.venv/
venv/
"@
    Set-Content -Path $gitignore -Value $content -Encoding UTF8
    Write-Host "  created .gitignore" -ForegroundColor Green
}

# ── Environment record, captured now, before anything drifts ───────────

$envFile = Join-Path $root "provenance\environment_at_setup.txt"
if (-not (Test-Path $envFile)) {
    $lines = @(
        "Study environment record",
        "Captured: $(Get-Date -Format 'yyyy-MM-ddTHH:mm:ssK')",
        "",
        "Machine",
        "  OS            : $((Get-CimInstance Win32_OperatingSystem).Caption)",
        "  OS build      : $([System.Environment]::OSVersion.Version.ToString())",
        "  Architecture  : $env:PROCESSOR_ARCHITECTURE",
        "  PowerShell    : $($PSVersionTable.PSVersion.ToString())",
        "",
        "Paths",
        "  Study root    : $root",
        "  LOCALAPPDATA  : $env:LOCALAPPDATA",
        "  Expected home : $env:LOCALAPPDATA\hermes",
        "",
        "To be filled in after Hermes is installed and configured:",
        "  Hermes version:",
        "  Release tag   :",
        "  Model         :",
        "  Provider      :",
        "  Python        :",
        "  SQLite        :"
    )
    Set-Content -Path $envFile -Value $lines -Encoding UTF8
    Write-Host "  created provenance\environment_at_setup.txt" -ForegroundColor Green
}

Write-Host ""
Write-Host "Done." -ForegroundColor Cyan
Write-Host ""
Write-Host "Next: install Hermes, then configure it, then run acquisition_test.py."
Write-Host "Put acquisition_test.py in this folder before running it."
