<#
.SYNOPSIS
    Installs the silent Deal Hunter local hybrid runner as a Windows Task Scheduler logon task.
.PARAMETER StartNow
    If specified, starts the scheduled task immediately after registration.
#>
[CmdletBinding()]
param(
    [switch]$StartNow
)

$ErrorActionPreference = "Stop"

$TaskName = "DealHunterLocalHybrid"
$RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$PythonW  = Join-Path $RepoRoot ".venv\Scripts\pythonw.exe"
$Runner   = Join-Path $RepoRoot "scripts\run_local_hybrid.pyw"

if (-not (Test-Path $PythonW)) {
    throw "pythonw.exe not found at: $PythonW"
}
if (-not (Test-Path $Runner)) {
    throw "Runner script not found at: $Runner"
}

$Action = New-ScheduledTaskAction `
    -Execute $PythonW `
    -Argument "`"$Runner`"" `
    -WorkingDirectory $RepoRoot

$Trigger = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME

$Settings = New-ScheduledTaskSettingsSet `
    -AllowStartIfOnBatteries `
    -DontStopIfGoingOnBatteries `
    -StartWhenAvailable `
    -ExecutionTimeLimit ([TimeSpan]::Zero) `
    -MultipleInstances IgnoreNew `
    -RestartCount 3 `
    -RestartInterval (New-TimeSpan -Minutes 2)

$Principal = New-ScheduledTaskPrincipal `
    -UserId $env:USERNAME `
    -LogonType Interactive `
    -RunLevel Limited

Register-ScheduledTask `
    -TaskName $TaskName `
    -Action $Action `
    -Trigger $Trigger `
    -Settings $Settings `
    -Principal $Principal `
    -Description "Silent background runner for Deal Hunter local-only Turkish e-commerce scrapers." `
    -Force | Out-Null

Write-Host "Registered scheduled task '$TaskName' (runs invisibly at logon via pythonw.exe)."
Write-Host "Log file: $(Join-Path $RepoRoot 'data\local_hybrid.log')"

if ($StartNow) {
    Start-ScheduledTask -TaskName $TaskName
    Write-Host "Started scheduled task '$TaskName'."
}
