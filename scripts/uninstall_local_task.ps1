<#
.SYNOPSIS
    Stops and removes the Deal Hunter local hybrid Windows Task Scheduler task.
#>
[CmdletBinding()]
param()

$ErrorActionPreference = "Stop"

$TaskName = "DealHunterLocalHybrid"

$existing = Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
if ($existing) {
    try {
        Stop-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
    } catch {
        # Ignore if already stopped
    }
    Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false
    Write-Host "Unregistered scheduled task '$TaskName'."
} else {
    Write-Host "Scheduled task '$TaskName' is not registered."
}

# Stop any lingering run_local_hybrid.pyw pythonw process
$procs = Get-CimInstance Win32_Process -Filter "Name = 'pythonw.exe' OR Name = 'python.exe'" -ErrorAction SilentlyContinue |
    Where-Object { $_.CommandLine -like "*run_local_hybrid.pyw*" -or $_.CommandLine -like "*deal_hunter_local.db*" }

foreach ($proc in $procs) {
    try {
        Stop-Process -Id $proc.ProcessId -Force -ErrorAction SilentlyContinue
        Write-Host "Stopped local runner process PID $($proc.ProcessId)."
    } catch {
        # Ignore already exited
    }
}
