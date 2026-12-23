# Updates the installed server to this checkout, also when it is started through
# that same server. It keeps settings, token, address, tunnel and the logon task.
#
#   update.ps1             returns at once; the work goes on in the scheduled task
#                          s7desk-mcp-update, outside the server it replaces
#   update.ps1 -Rollback   goes back to the version before the last update
#
# The last line of the log says how it ended: "RESULT: updated", "RESULT: rolled
# back ..." (the new version did not work, the old one runs again) or "RESULT:
# failed ...". Running jobs are not touched.
param([switch]$Rollback, [string]$WorkerLog)
. "$PSScriptRoot\common.ps1"
Assert-Admin
$Previous = "$Root\previous"

if (-not $WorkerLog) {
    if (-not (Test-Path "$Root\settings.env")) { throw 'Not installed. Use install.ps1.' }
    if ((Resolve-Path $PSScriptRoot).Path -eq (Resolve-Path $Root).Path) { throw 'Run this from a checkout, not from the install folder.' }
    if ($Rollback -and -not (Test-Path "$Previous\wrap.py")) { throw 'There is no previous version.' }
    $log = "$Root\logs\update-$(Get-Date -Format yyyyMMdd-HHmmss).log"
    $arguments = "-NoProfile -ExecutionPolicy Bypass -WindowStyle Minimized -File `"$PSCommandPath`" -WorkerLog `"$log`""
    if ($Rollback) { $arguments += ' -Rollback' }
    $user = [Security.Principal.WindowsIdentity]::GetCurrent().Name
    Register-ScheduledTask -Force -TaskName "$Task-update" `
        -Action (New-ScheduledTaskAction -Execute powershell.exe -Argument $arguments) `
        -Settings (New-ScheduledTaskSettingsSet -ExecutionTimeLimit (New-TimeSpan -Minutes 20) -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries) `
        -Principal (New-ScheduledTaskPrincipal -UserId $user -LogonType Interactive -RunLevel Highest) | Out-Null
    Start-ScheduledTask -TaskName "$Task-update"
    Write-Host "Started. The server restarts in a few seconds. Result: last line of $log"
    return
}

function Log([string]$Text) { Add-Content -Encoding UTF8 -LiteralPath $WorkerLog "$(Get-Date -Format 'HH:mm:ss') $Text" }

function Copy-Program([string]$From, [string]$To) {
    New-Item -ItemType Directory -Force $To | Out-Null
    Remove-Item -Force "$To\*.ps1", "$To\*.py", "$To\requirements.txt" -ErrorAction SilentlyContinue
    if (Test-Path "$To\skills") { Remove-Item -Recurse -Force "$To\skills" }
    Copy-Item -Force "$From\*.ps1", "$From\*.py", "$From\requirements.txt" $To
    Copy-Item -Force -Recurse "$From\skills" $To
}

function Restore-Previous {
    Stop-Server
    Start-Sleep 2
    Copy-Program $Previous $Root
    if (Test-Path "$Previous\venv") {
        if (Test-Path "$Root\venv") { Remove-Item -Recurse -Force "$Root\venv" }
        Move-Item "$Previous\venv" "$Root\venv"
    }
}

# Starts the server and waits until the wanted ports answer.
function Start-Server([int[]]$Ports) {
    Start-ScheduledTask -TaskName $Task
    foreach ($i in 1..45) {
        Start-Sleep 2
        $up = @(Get-NetTCPConnection -State Listen -LocalPort $Ports -ErrorAction SilentlyContinue | Select-Object -ExpandProperty LocalPort -Unique)
        if ($up.Count -eq $Ports.Count) { return }
    }
    throw "ports $($Ports -join ', ') did not all open within 90 s"
}

$changed = $false
try {
    Start-Sleep 5  # let the call that started this return its answer
    $wasOn = @(Get-ServerProcess).Count -gt 0
    # Windows-MCP cannot start while the screen is locked: ask for it only if it is up now.
    $desktopUp = [bool](Get-NetTCPConnection -State Listen -LocalPort 8000 -ErrorAction SilentlyContinue)
    $ports = if ($desktopUp) { 8000, 8001 } else { , 8001 }
    if ($Rollback) {
        Log 'Going back to the previous version'
        Restore-Previous
        Start-Server $ports
        if (-not $wasOn) { Stop-Server }
        Log 'RESULT: rolled back on request'
        return
    }

    foreach ($name in 'wrap.py', 'serve.py', 'jobs.py', 'check.py', 'requirements.txt', 'skills\desktop\SKILL.md') {
        if (-not (Test-Path "$PSScriptRoot\$name")) { throw "$name is missing in $PSScriptRoot" }
    }
    $newPackages = [bool](Compare-Object (Get-Content "$PSScriptRoot\requirements.txt") (Get-Content "$Root\requirements.txt"))
    if ($newPackages) { Get-Command uv | Out-Null }

    Log "Updating from $PSScriptRoot (packages changed: $newPackages)"
    if (Test-Path $Previous) { Remove-Item -Recurse -Force $Previous }
    Copy-Program $Root $Previous
    $changed = $true
    Stop-Server
    Start-Sleep 2
    Copy-Program $PSScriptRoot $Root
    if ($newPackages) {
        Move-Item "$Root\venv" "$Previous\venv"
        Install-Packages
    }
    Start-Server $ports
    $ErrorActionPreference = 'Continue'  # text on stderr is not an error by itself
    $arguments = @("$Root\check.py", '--health') + $(if ($desktopUp) { '--desktop' })
    $said = & $Python $arguments 2>&1 | ForEach-Object { "$_" }
    $code = $LASTEXITCODE
    $ErrorActionPreference = 'Stop'
    Log "check: $($said | Select-Object -Last 1)"
    if ($code) { throw 'the new version did not pass its check' }
    if (-not $wasOn) { Stop-Server }
    Log 'RESULT: updated'
} catch {
    $why = "$_"
    if (-not $changed) { Log "RESULT: failed, nothing changed: $why"; return }
    Log "Problem: $why"
    try {
        Restore-Previous
        Start-Server $ports
        if (-not $wasOn) { Stop-Server }
        Log "RESULT: rolled back, the old version is running again: $why"
    } catch {
        Log "RESULT: failed, and the old version did not start either: $_"
    }
} finally {
    Unregister-ScheduledTask -TaskName "$Task-update" -Confirm:$false -ErrorAction SilentlyContinue
}
