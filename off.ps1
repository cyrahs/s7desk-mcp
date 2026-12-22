# Stops the server until the next logon or on.ps1. Open programs stay open.
. "$PSScriptRoot\common.ps1"
Stop-Server
Start-Sleep 1
if (@(Get-ServerProcess).Count) { Write-Warning 'Still running. Run this script as administrator.'; Start-Sleep 10 }
else { Write-Host 'Claude access is OFF until the next logon.'; Start-Sleep 3 }
