# Removes everything install.ps1 and tunnel.ps1 made. Run as administrator.
. "$PSScriptRoot\common.ps1"
Assert-Admin
$ErrorActionPreference = 'Continue'
Unregister-ScheduledTask -TaskName $Task -Confirm:$false -ErrorAction SilentlyContinue
Stop-Server
Get-CimInstance Win32_Process -Filter "Name like 'python%'" | Where-Object { $_.CommandLine -and $_.CommandLine.Contains("$Root\jobs.py") } |
    ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }  # jobs still running
Remove-NetFirewallRule -Name $Task -ErrorAction SilentlyContinue
$line = Get-Content "$Root\settings.env" -ErrorAction SilentlyContinue | Where-Object { $_ -like 'MCP_HOST=*' }
if ($line) { netsh interface ipv4 delete address "$Loopback" $line.Substring(9) | Out-Null }

$service = Get-CimInstance Win32_Service -Filter "Name='Cloudflared'"
if ($service -and $service.PathName.Contains('s7desk-tunnel-token')) {
    Stop-Service Cloudflared
    sc.exe delete Cloudflared | Out-Null
    Start-Sleep 2
    $dir = Join-Path $env:ProgramFiles 'cloudflared'
    Remove-Item -Force "$dir\cloudflared.exe", "$dir\s7desk-tunnel-token", "$dir\s7desk.log" -ErrorAction SilentlyContinue
}
$desktop = [Environment]::GetFolderPath('Desktop')
foreach ($c in 0x5F00, 0x5173) { Remove-Item -LiteralPath (Join-Path $desktop "Claude $([char]$c).lnk") -ErrorAction SilentlyContinue }
Set-Location $env:TEMP
Start-Sleep 2
if ($Root -like '*\s7desk-mcp') { Remove-Item -Recurse -Force -LiteralPath $Root }
Write-Host 'Removed. Left in Cloudflare: portal server, hostname route, DNS record, tunnel.'
