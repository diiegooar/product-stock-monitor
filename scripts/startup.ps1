<#
.SYNOPSIS
    Makes the stock monitor start by itself when you log in to Windows (and removes that again).

.DESCRIPTION
    Creates a Windows "scheduled task" named "Stock monitor" that runs
    "python -m src.main --watch" in the background, with no window.
    It only touches this one task. It does NOT need administrator rights.

    Run it from the project folder:

        powershell -ExecutionPolicy Bypass -File scripts\startup.ps1 -DryRun   (only shows what it would do)
        powershell -ExecutionPolicy Bypass -File scripts\startup.ps1           (installs it)
        powershell -ExecutionPolicy Bypass -File scripts\startup.ps1 -Remove   (uninstalls it)

    "-ExecutionPolicy Bypass" only applies to this one run. Your computer's setting is not changed.

.PARAMETER Interval
    Minutes between checks (default 10, minimum 2, same rule as the monitor itself).

.PARAMETER Remove
    Delete the task instead of creating it.

.PARAMETER DryRun
    Show what would be created or removed, and change nothing.
#>
param(
    [int]$Interval = 10,
    [switch]$Remove,
    [switch]$DryRun
)

# Stop at the first error instead of carrying on after something failed
$ErrorActionPreference = "Stop"

$TaskName = "Stock monitor"
$ProjectRoot = Split-Path -Parent $PSScriptRoot   # this file is in scripts\, so the project is one level up
$Pythonw = Join-Path $ProjectRoot ".venv\Scripts\pythonw.exe"   # pythonw = python without a console window

if ($Interval -lt 2 -or $Interval -gt 1440) {
    Write-Error "-Interval must be between 2 and 1440 minutes."
}

# ---- Uninstall ----
if ($Remove) {
    $existing = Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
    if (-not $existing) {
        Write-Host "There is no task named '$TaskName'. Nothing to remove."
        return
    }
    if ($DryRun) {
        Write-Host "DRY RUN: would stop and delete the task '$TaskName'. Nothing was changed."
        return
    }
    Stop-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
    Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false
    Write-Host "Removed the task '$TaskName'. The monitor no longer starts with Windows."
    return
}

# ---- Install ----
if (-not (Test-Path $Pythonw)) {
    Write-Error "Could not find $Pythonw. Create the virtual environment first (see the README, 'Getting started')."
}

# What to run: the project's own Python (the one in .venv), started in the project folder
$action = New-ScheduledTaskAction `
    -Execute $Pythonw `
    -Argument "-m src.main --watch --interval $Interval" `
    -WorkingDirectory $ProjectRoot

# When: when YOU log in, after a minute, so the network connection is ready
$user = "$env:USERDOMAIN\$env:USERNAME"
$trigger = New-ScheduledTaskTrigger -AtLogOn -User $user
$trigger.Delay = "PT1M"   # a duration in the standard format: PT1M = 1 minute

# How it behaves. Each line fixes a Windows default that would silently stop the monitor:
$settings = New-ScheduledTaskSettingsSet `
    -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries `
    -ExecutionTimeLimit ([TimeSpan]::Zero) `
    -MultipleInstances IgnoreNew `
    -RestartCount 3 `
    -RestartInterval (New-TimeSpan -Minutes 1) `
    -StartWhenAvailable `
    -RunOnlyIfNetworkAvailable
#   AllowStartIfOnBatteries / DontStopIfGoingOnBatteries: laptops on battery keep checking
#   ExecutionTimeLimit zero: by default Windows kills a task after 72 hours; zero means never
#   MultipleInstances IgnoreNew: never start a second copy
#   RestartCount / RestartInterval: if it stops with an error, try again up to 3 times, a minute apart
#   StartWhenAvailable: if the start was missed (computer was off), start as soon as possible
#   RunOnlyIfNetworkAvailable: wait for an internet connection

# Who: you, only when you are logged in, WITHOUT administrator rights
$principal = New-ScheduledTaskPrincipal -UserId $user -LogonType Interactive -RunLevel Limited

if ($DryRun) {
    Write-Host "DRY RUN: this is what would be created. Nothing was changed."
    Write-Host ""
    Write-Host "Task name:         $TaskName"
    Write-Host "Runs:              $($action.Execute) $($action.Arguments)"
    Write-Host "In the folder:     $($action.WorkingDirectory)"
    Write-Host "Starts:            1 minute after $user logs in"
    Write-Host "Checks every:      $Interval minutes"
    Write-Host "Administrator:     no ($($principal.RunLevel) rights)"
    Write-Host "Runs on battery:   $($settings.DisallowStartIfOnBatteries -eq $false)"
    Write-Host "Time limit:        $(if ($settings.ExecutionTimeLimit -eq 'PT0S') { 'none' } else { $settings.ExecutionTimeLimit })"
    Write-Host "Second copy:       $($settings.MultipleInstances)"
    Write-Host "Restart on error:  $($settings.RestartCount) times, every $($settings.RestartInterval)"
    return
}

try {
    # -Force replaces a task with the same name, so running this again updates it (for example a new -Interval)
    Register-ScheduledTask `
        -TaskName $TaskName `
        -Action $action `
        -Trigger $trigger `
        -Settings $settings `
        -Principal $principal `
        -Description "Starts the Product Stock Monitor (python -m src.main --watch) when you log in." `
        -Force | Out-Null
}
catch {
    Write-Host "Could not create the task: $($_.Exception.Message)" -ForegroundColor Red
    Write-Host "If it says 'Access is denied', try again from a PowerShell window opened with 'Run as administrator'."
    exit 1
}

Write-Host "Done. The monitor will start $Interval-minute checks about a minute after you log in."
Write-Host ""
Write-Host "Start it now, without logging out:   Start-ScheduledTask -TaskName '$TaskName'"
Write-Host "See if it is running:                Get-ScheduledTask -TaskName '$TaskName' | Select-Object State"
Write-Host "Stop it:                             Stop-ScheduledTask -TaskName '$TaskName'"
Write-Host "What it is doing:                    logs\stock_monitor.log (it has no window)"
Write-Host "Uninstall:                           powershell -ExecutionPolicy Bypass -File scripts\startup.ps1 -Remove"
