# Puts the endpoint's bearer token on the clipboard for the Cloudflare portal
# form and clears it after Enter. The token itself is not shown. If clipboard
# history (Win+V) is on, delete the entry there too.
. "$PSScriptRoot\common.ps1"
Set-Clipboard (Get-Content (Join-Path $Root 'tokens') -TotalCount 1).Trim()
Read-Host 'The token is on the clipboard. Paste it into Cloudflare, then press Enter here to clear it' | Out-Null
Set-Clipboard ' '
