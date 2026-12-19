<#
.SYNOPSIS
Schedules the weekly pulse: every Monday at 09:00 IST, as you, while you are signed in.

  scripts\schedule_weekly.ps1            register (or update) the task
  scripts\schedule_weekly.ps1 -Preview   print the task as JSON; changes nothing
  scripts\schedule_weekly.ps1 -Status    last and next run
  scripts\schedule_weekly.ps1 -Remove    delete the task

If the PC is off or asleep on Monday morning, the run starts as soon as it can (OPS-01).
#>
param([switch]$Preview, [switch]$Status, [switch]$Remove)

$ErrorActionPreference = 'Stop'
$name = 'Groww Weekly Pulse'
$runner = Join-Path $PSScriptRoot 'run_weekly.ps1'

if ($Remove) {
    Unregister-ScheduledTask -TaskName $name -Confirm:$false
    "Removed '$name'."
    return
}
if ($Status) {
    $task = Get-ScheduledTask -TaskName $name
    $info = $task | Get-ScheduledTaskInfo
    "{0}: {1}; last run {2} (exit code {3}); next run {4}" -f `
        $name, $task.State, $info.LastRunTime, $info.LastTaskResult, $info.NextRunTime
    return
}

# Next Monday 09:00 IST, converted to this PC's time zone (the day can differ).
$ist = [TimeZoneInfo]::FindSystemTimeZoneById('India Standard Time')
$nowIst = [TimeZoneInfo]::ConvertTimeFromUtc([DateTime]::UtcNow, $ist)
$monday = $nowIst.Date.AddDays((8 - [int]$nowIst.DayOfWeek) % 7).AddHours(9)
if ($monday -le $nowIst) { $monday = $monday.AddDays(7) }
$utc = [TimeZoneInfo]::ConvertTimeToUtc($monday, $ist)
$local = $utc.ToLocalTime()

$action = New-ScheduledTaskAction -Execute 'powershell.exe' -WorkingDirectory (Split-Path -Parent $PSScriptRoot) `
    -Argument "-NoProfile -NonInteractive -WindowStyle Hidden -ExecutionPolicy Bypass -File `"$runner`""
$trigger = New-ScheduledTaskTrigger -Weekly -DaysOfWeek $local.DayOfWeek -At $local
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -MultipleInstances IgnoreNew `
    -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -RunOnlyIfNetworkAvailable `
    -ExecutionTimeLimit (New-TimeSpan -Hours 6)

if ($Preview) {
    [ordered]@{
        Name               = $name
        FirstRunUtc        = $utc.ToString("yyyy-MM-dd'T'HH:mm:ss'Z'")
        FirstRunLocal      = $local.ToString('yyyy-MM-dd HH:mm')
        Execute            = $action.Execute
        Arguments          = $action.Arguments
        StartWhenAvailable = $settings.StartWhenAvailable
        MultipleInstances  = "$($settings.MultipleInstances)"
    } | ConvertTo-Json
    return
}
Register-ScheduledTask -TaskName $name -Action $action -Trigger $trigger -Settings $settings `
    -Description 'Groww weekly review pulse: Google Doc + Gmail draft. Never sends email.' -Force | Out-Null
"Scheduled '$name' every {0} at {1:HH:mm} local time (Monday 09:00 IST). First run: {1:yyyy-MM-dd HH:mm}." -f $local.DayOfWeek, $local
