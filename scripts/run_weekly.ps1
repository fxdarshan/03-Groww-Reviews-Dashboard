<#
Runs the weekly pulse for the last complete week. Task Scheduler calls this (see
schedule_weekly.ps1); you can also run it by hand. Output goes to
data\logs\weekly-<date>.log, which is git-ignored and never holds review text.

Exit codes: 0 done, 1 failed (read the log), 3 still not finished after the retries.
#>
param([string[]]$PulseArgs = @())

$root = Split-Path -Parent $PSScriptRoot
Set-Location -LiteralPath $root
$logs = Join-Path $root 'data\logs'
New-Item -ItemType Directory -Force -Path $logs | Out-Null
$log = Join-Path $logs ("weekly-{0:yyyy-MM-dd}.log" -f (Get-Date))
$env:PYTHONUTF8 = '1'

$tryLater = 3   # another command is running, or Claude is still processing a batch
$attempts = 3
for ($i = 1; $i -le $attempts; $i++) {
    "=== {0:yyyy-MM-dd HH:mm:ss} pulse run, attempt {1}" -f (Get-Date), $i |
        Out-File -FilePath $log -Append -Encoding utf8
    # cmd does the redirection: PowerShell 5.1 would wrap stderr lines in error records.
    cmd /c "uv run --locked pulse run $($PulseArgs -join ' ') >> `"$log`" 2>&1"
    $code = $LASTEXITCODE
    if ($code -ne $tryLater -or $i -eq $attempts) { break }
    Start-Sleep -Seconds 3600
}
exit $code
