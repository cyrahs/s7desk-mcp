# Stops the server until the next logon or on.ps1. Open programs stay open.
# The server runs with administrator rights, so this script needs them too.
if (-not ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
    Start-Process powershell.exe -Verb RunAs -ArgumentList "-NoProfile -ExecutionPolicy Bypass -File `"$PSCommandPath`""
    exit
}
. "$PSScriptRoot\common.ps1"
Stop-Server
Start-Sleep 1
if (@(Get-ServerProcess).Count) { Write-Warning 'Still running. Run this script as administrator.'; Start-Sleep 10 }
else { Write-Host 'Claude access is OFF until the next logon.'; Start-Sleep 3 }
