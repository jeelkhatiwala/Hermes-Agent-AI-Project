<#
    go.ps1 — single entry point for the study.

    Run this. That is the whole workflow.

        .\go.ps1

    It works out what still needs doing and does it. Safe to run at any time,
    including straight after a reboot or after an interrupted run: completed
    work is recorded in the ledger and is never repeated.

    Options
        .\go.ps1                    resume the main plan (default)
        .\go.ps1 -Plan pilot        run the short plan instead
        .\go.ps1 -Status            report progress and exit
        .\go.ps1 -InstallStartup    resume automatically on every logon
        .\go.ps1 -RemoveStartup     stop resuming automatically

    Everything is logged to logs\go_<timestamp>.log alongside the console.
#>

param(
    [string]$Plan = "main",
    [switch]$Status,
    [switch]$InstallStartup,
    [switch]$RemoveStartup,
    [int]$MaxRetries = 3
)

$ErrorActionPreference = "Stop"
$StudyRoot = $PSScriptRoot
if (-not $StudyRoot) { $StudyRoot = Get-Location }
Set-Location $StudyRoot

$Py = "$env:LOCALAPPDATA\hermes\hermes-agent\venv\Scripts\python.exe"
$LogDir = Join-Path $StudyRoot "logs"
$null = New-Item -ItemType Directory -Path $LogDir -Force
$LogFile = Join-Path $LogDir ("go_{0}.log" -f (Get-Date -Format "yyyyMMdd_HHmmss"))

function Say($msg, $colour = "Gray") {
    $line = "[{0}] {1}" -f (Get-Date -Format "HH:mm:ss"), $msg
    Write-Host $line -ForegroundColor $colour
    Add-Content -Path $LogFile -Value $line
}

# ── Startup task registration ─────────────────────────────────────────

$TaskName = "HermesStudyResume"

if ($InstallStartup) {
    $action = New-ScheduledTaskAction -Execute "powershell.exe" `
        -Argument ("-NoProfile -ExecutionPolicy Bypass -WindowStyle Minimized " +
                   "-File `"$PSCommandPath`" -Plan $Plan") `
        -WorkingDirectory $StudyRoot
    $trigger = New-ScheduledTaskTrigger -AtLogOn
    $settings = New-ScheduledTaskSettingsSet -StartWhenAvailable `
        -DontStopIfGoingOnBatteries -AllowStartIfOnBatteries `
        -ExecutionTimeLimit (New-TimeSpan -Hours 24)
    Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $trigger `
        -Settings $settings -Force | Out-Null
    Say "Registered '$TaskName'. Collection resumes on every logon." "Green"
    Say "Remove it with:  .\go.ps1 -RemoveStartup"
    exit 0
}

if ($RemoveStartup) {
    Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false `
        -ErrorAction SilentlyContinue
    Say "Removed '$TaskName'. Collection no longer resumes automatically." "Green"
    exit 0
}

# ── Preconditions ─────────────────────────────────────────────────────

if (-not (Test-Path $Py)) {
    Say "Hermes Python not found at $Py" "Red"
    Say "Is Hermes installed? Try:  hermes doctor" "Red"
    exit 2
}

foreach ($f in @("collect.py", "harness.py")) {
    if (-not (Test-Path (Join-Path $StudyRoot $f))) {
        Say "Missing $f in $StudyRoot" "Red"
        exit 2
    }
}

if ($Status) {
    & $Py collect.py status
    exit $LASTEXITCODE
}

Say "Study root : $StudyRoot"
Say "Plan       : $Plan"
Say "Log        : $LogFile"

# ── Clear anything a previous session left behind ─────────────────────
# A shutdown mid-run leaves the agent lock in place. It is stale by
# definition once the process is gone, and clearing it here means a reboot
# does not require manual intervention before collection can continue.

$stray = Get-Process python* -ErrorAction SilentlyContinue |
         Where-Object { $_.Path -like '*hermes*' }
if ($stray) {
    Say "Found $($stray.Count) running Hermes process(es). Stopping them." "Yellow"
    $stray | Stop-Process -Force -ErrorAction SilentlyContinue
    Start-Sleep -Seconds 3
}

$lock = "$env:LOCALAPPDATA\hermes\logs\.__agent.lock"
if (Test-Path $lock) {
    Remove-Item $lock -Force -ErrorAction SilentlyContinue
    Say "Cleared stale agent lock." "Yellow"
}

# ── Snapshot ──────────────────────────────────────────────────────────

$snapshot = Join-Path $StudyRoot "captures\baseline\clean_state"
if (-not (Test-Path $snapshot)) {
    Say "No clean-state snapshot. Creating one." "Yellow"
    & $Py collect.py snapshot
    if ($LASTEXITCODE -ne 0) {
        Say "Snapshot failed. Stopping." "Red"
        exit 2
    }
}

# ── Run, with retries ─────────────────────────────────────────────────
# collect.py is resumable, so a retry continues rather than restarting.
# Transient failures (a slow model reply, a timed-out turn) should not end
# an overnight collection.

$attempt = 0
$success = $false

while ($attempt -lt $MaxRetries -and -not $success) {
    $attempt++
    Say "Collection attempt $attempt of $MaxRetries" "Cyan"

    & $Py collect.py run --plan $Plan --timeout 300 2>&1 |
        Tee-Object -FilePath $LogFile -Append |
        ForEach-Object { Write-Host $_ }

    $code = $LASTEXITCODE
    if ($code -eq 0) {
        $success = $true
        Say "Plan '$Plan' completed." "Green"
    }
    elseif ($attempt -lt $MaxRetries) {
        Say "Exit code $code. Retrying in 60 seconds." "Yellow"
        $stray = Get-Process python* -ErrorAction SilentlyContinue |
                 Where-Object { $_.Path -like '*hermes*' }
        if ($stray) { $stray | Stop-Process -Force -ErrorAction SilentlyContinue }
        if (Test-Path $lock) { Remove-Item $lock -Force -ErrorAction SilentlyContinue }
        Start-Sleep -Seconds 60
    }
    else {
        Say "Exit code $code after $MaxRetries attempts." "Red"
        Say "Completed runs are kept. Re-run .\go.ps1 to continue." "Yellow"
    }
}

# ── Summary ───────────────────────────────────────────────────────────

Say ""
Say "Current status:" "Cyan"
& $Py collect.py status 2>&1 |
    Tee-Object -FilePath $LogFile -Append |
    ForEach-Object { Write-Host $_ }

Say ""
Say "Log written to $LogFile"
if ($success) {
    Say "Nothing further to do for plan '$Plan'." "Green"
} else {
    Say "Run .\go.ps1 again to pick up where this left off." "Yellow"
}
