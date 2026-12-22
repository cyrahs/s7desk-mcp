# Installs Windows-MCP + mcp-wrap for the logged-on user and starts them at
# every logon with that user's ordinary rights. Run in an administrator
# PowerShell of that same user. Safe to run again: it keeps the token. Changes
# no UAC, power or lock setting.
#
#   install.ps1 -Address <private IPv4 for this server> -HostName <private hostname the tunnel routes here>
param(
    [Parameter(Mandatory)][ValidatePattern('^\d+(\.\d+){3}$')][string]$Address,
    [Parameter(Mandatory)][ValidatePattern('^[A-Za-z0-9.-]+$')][string]$HostName
)
. "$PSScriptRoot\common.ps1"
Assert-Admin
$user = [Security.Principal.WindowsIdentity]::GetCurrent().Name
$ports = 8000, 8001

Write-Host '1. Files'
if (Test-Path $Root) { Stop-Server; Start-Sleep 2 }
New-Item -ItemType Directory -Force $Root, "$Root\logs" | Out-Null
if ((Resolve-Path $PSScriptRoot).Path -ne (Resolve-Path $Root).Path) {
    Copy-Item -Force "$PSScriptRoot\*.ps1", "$PSScriptRoot\*.py", "$PSScriptRoot\requirements.txt" $Root
    Copy-Item -Force -Recurse "$PSScriptRoot\skills" $Root
}

Write-Host '2. Python and packages (versions pinned)'
# Own copies of Python and the cache: uv keeps them in AppData by default, and
# what a Store-packaged app writes there is visible to that app only.
$env:UV_PYTHON_INSTALL_DIR = "$Root\python"
$env:UV_CACHE_DIR = "$Root\cache"
$env:UV_LINK_MODE = 'copy'
& uv python install --quiet --no-bin 3.14
if ($LASTEXITCODE) { throw 'uv python install failed' }
& uv venv --quiet --allow-existing --managed-python --python 3.14 "$Root\venv"
if ($LASTEXITCODE) { throw 'uv venv failed' }
& uv pip sync --quiet --python $Python "$Root\requirements.txt"
if ($LASTEXITCODE) { throw 'uv pip sync failed' }
Remove-Item -Recurse -Force "$Root\cache" -ErrorAction SilentlyContinue

Write-Host '3. Token and settings'
$tokens = "$Root\tokens"
if (-not (Test-Path $tokens)) {
    $bytes = New-Object byte[] 32
    [Security.Cryptography.RandomNumberGenerator]::Create().GetBytes($bytes)
    [IO.File]::WriteAllText($tokens, '')
    Protect-File $tokens -User
    [IO.File]::WriteAllText($tokens, (($bytes | ForEach-Object { $_.ToString('x2') }) -join ''))
}
[IO.File]::WriteAllLines("$Root\settings.env", [string[]]@(
    'WRAP_NAME=desktop'
    'UPSTREAM_URL=http://127.0.0.1:8000/mcp'
    "MCP_HOST=$Address"
    'MCP_PORT=8001'
    "MCP_ALLOWED_HOSTS=${HostName},${HostName}:*"
    "MCP_TOKENS_FILE=$tokens"
    "SKILLS_DIR=$Root\skills"
    'IMAGE_FORMAT=WEBP'
    'LOG_CALLS=1'
    '# Third-party usage reports of Windows-MCP can contain window titles and typed text (its issue 733)'
    'ANONYMIZED_TELEMETRY=false'
    'WINDOWS_MCP_STATELESS_HTTP=true'
))

Write-Host "4. Address $Address on the loopback interface"
$existing = Get-NetIPAddress -IPAddress $Address -ErrorAction SilentlyContinue
if ($existing -and $existing.InterfaceAlias -ne $Loopback) { throw "$Address is already used on $($existing.InterfaceAlias)" }
if (-not $existing) {
    # netsh, because New-NetIPAddress refuses to store an address on this interface
    netsh interface ipv4 add address "$Loopback" $Address 255.255.255.255 skipassource=true store=persistent | Out-Null
    if ($LASTEXITCODE) { throw "Could not add $Address" }
}

Write-Host '5. Firewall: nothing from other machines to 8000 and 8001'
Remove-NetFirewallRule -Name $Task -ErrorAction SilentlyContinue
New-NetFirewallRule -Name $Task -DisplayName 's7desk MCP: block remote access' -Direction Inbound -Action Block -Protocol TCP -LocalPort $ports | Out-Null

Write-Host '6. Start at logon, ordinary rights'
$action = New-ScheduledTaskAction -Execute "$Root\venv\Scripts\pythonw.exe" -Argument "`"$Root\serve.py`"" -WorkingDirectory $Root
$settings = New-ScheduledTaskSettingsSet -ExecutionTimeLimit ([TimeSpan]::Zero) -MultipleInstances IgnoreNew -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -Priority 5
Register-ScheduledTask -Force -TaskName $Task -Action $action -Settings $settings `
    -Trigger (New-ScheduledTaskTrigger -AtLogOn -User $user) `
    -Principal (New-ScheduledTaskPrincipal -UserId $user -LogonType Interactive -RunLevel Limited) | Out-Null

$desktop = [Environment]::GetFolderPath('Desktop')
$shell = New-Object -ComObject WScript.Shell
foreach ($s in @(@('on', 0x5F00), @('off', 0x5173))) {  # "Claude <on/off in Chinese>.lnk"
    $tmp = Join-Path $desktop "s7desk-mcp-$($s[0]).lnk"
    $link = $shell.CreateShortcut($tmp)
    $link.TargetPath = "$env:SystemRoot\System32\WindowsPowerShell\v1.0\powershell.exe"
    $link.Arguments = "-NoProfile -ExecutionPolicy Bypass -File `"$Root\$($s[0]).ps1`""
    $link.Save()
    Move-Item -Force -LiteralPath $tmp (Join-Path $desktop "Claude $([char]$s[1]).lnk")
}

Write-Host '7. Start'
Start-ScheduledTask -TaskName $Task
foreach ($i in 1..45) {
    Start-Sleep 2
    $up = @(Get-NetTCPConnection -State Listen -LocalPort $ports -ErrorAction SilentlyContinue | Select-Object -ExpandProperty LocalPort -Unique)
    if ($up.Count -eq 2) { Write-Host "Running. Now run: & '$Python' '$Root\check.py'"; return }
}
throw "Not listening on both ports after 90 s. See $Root\logs"
