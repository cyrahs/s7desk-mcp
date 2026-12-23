# Starts the server now, with administrator rights.
# The server runs with administrator rights, so this script needs them too.
if (-not ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
    Start-Process powershell.exe -Verb RunAs -ArgumentList "-NoProfile -ExecutionPolicy Bypass -File `"$PSCommandPath`""
    exit
}
. "$PSScriptRoot\common.ps1"
if (@(Get-ServerProcess).Count) { Write-Host 'Claude access is already ON.' }
else {
    Start-Process (Join-Path $Root 'venv\Scripts\pythonw.exe') -ArgumentList "`"$Root\serve.py`"" -WorkingDirectory $Root
    Write-Host 'Claude access is ON.'
}
Start-Sleep 3
