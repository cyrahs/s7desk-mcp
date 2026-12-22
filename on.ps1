# Starts the server now, with the rights of whoever runs this.
. "$PSScriptRoot\common.ps1"
if (@(Get-ServerProcess).Count) { Write-Host 'Claude access is already ON.' }
else {
    Start-Process (Join-Path $Root 'venv\Scripts\pythonw.exe') -ArgumentList "`"$Root\serve.py`"" -WorkingDirectory $Root
    Write-Host 'Claude access is ON.'
}
Start-Sleep 3
