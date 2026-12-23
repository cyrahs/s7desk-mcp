# For the Windows workflow: waits for the next update log to end, and checks
# the result and that settings, token and logon task are as before (C:\kept.txt).
param([string]$Want)
foreach ($i in 1..130) {
    Start-Sleep 2
    $log = Get-ChildItem "$env:ROOT\logs\update-*.log" -ErrorAction SilentlyContinue | Sort-Object Name | Select-Object -Last 1
    if ($log -and $log.Name -ne $env:SEEN -and @(Get-Content $log.FullName)[-1] -like '*RESULT:*') { break }
}
Get-Content $log.FullName
if ($log.Name -eq $env:SEEN -or @(Get-Content $log.FullName)[-1] -notlike "*RESULT: $Want*") { throw "wanted: $Want" }
$env:SEEN = $log.Name
"SEEN=$($log.Name)" | Out-File -Append -Encoding ascii $env:GITHUB_ENV
Start-Sleep 2
$now = Get-FileHash "$env:ROOT\settings.env", "$env:ROOT\tokens" | ForEach-Object Hash
if (Compare-Object $now (Get-Content C:\kept.txt)) { throw 'settings or token changed' }
if ((Get-ScheduledTask s7desk-mcp).Principal.RunLevel -ne 'Highest') { throw 'logon task changed' }
if (Get-ScheduledTask s7desk-mcp-update -ErrorAction SilentlyContinue) { throw 'update task left behind' }
