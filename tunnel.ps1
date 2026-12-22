# Installs cloudflared as a Windows service for an existing tunnel.
# The owner runs this: it asks for the tunnel token without showing it and
# writes it to a file that only SYSTEM and Administrators can read. (cloudflared's
# own `service install <token>` would put the token on a command line.)
param([switch]$PublicDns)  # only if this PC's resolver hides private addresses
. "$PSScriptRoot\common.ps1"
Assert-Admin

$version = '2026.12.2'
$sha256 = '6957105acaf646bd45a85f651057bde93738a7124dc41d6324f8abfe530a7264'
$dir = Join-Path $env:ProgramFiles 'cloudflared'
$exe = Join-Path $dir 'cloudflared.exe'
$tokenFile = Join-Path $dir 's7desk-tunnel-token'
$log = Join-Path $dir 's7desk.log'

if (Get-Service Cloudflared -ErrorAction SilentlyContinue) {
    throw 'A Cloudflared service already exists. Run uninstall.ps1 first, or check what it is for.'
}
New-Item -ItemType Directory -Force $dir | Out-Null
if (-not (Test-Path $exe) -or (Get-FileHash $exe).Hash -ne $sha256) {
    Write-Host "Downloading cloudflared $version"
    $ProgressPreference = 'SilentlyContinue'
    [Net.ServicePointManager]::SecurityProtocol = 'Tls12'
    Invoke-WebRequest -UseBasicParsing -OutFile "$exe.new" "https://github.com/cloudflare/cloudflared/releases/download/$version/cloudflared-windows-amd64.exe"
    if ((Get-FileHash "$exe.new").Hash -ne $sha256) { Remove-Item "$exe.new"; throw 'cloudflared: checksum mismatch' }
    Move-Item -Force "$exe.new" $exe
}

$secure = Read-Host 'Tunnel token (input is hidden)' -AsSecureString
$token = [Net.NetworkCredential]::new('', $secure).Password
# The dashboard also offers a whole install command; keep only its token.
if ($token -match '(eyJ[A-Za-z0-9+/=_-]+)') { $token = $Matches[1] } else { throw 'That is not a tunnel token.' }
[IO.File]::WriteAllText($tokenFile, '')
Protect-File $tokenFile
[IO.File]::WriteAllText($tokenFile, $token)
Remove-Variable token, secure

$dns = if ($PublicDns) { ' --dns-resolver-addrs 1.1.1.1:53 --dns-resolver-addrs 1.0.0.1:53' } else { '' }
$command = "`"$exe`" --no-autoupdate tunnel --logfile `"$log`" run$dns --token-file `"$tokenFile`""
New-Service -Name Cloudflared -DisplayName 'cloudflared (s7desk)' -BinaryPathName $command -StartupType Automatic | Out-Null
sc.exe failure Cloudflared reset= 86400 actions= restart/20000/restart/20000/restart/60000 | Out-Null
Start-Service Cloudflared

foreach ($i in 1..15) {
    Start-Sleep 2
    if ((Test-Path $log) -and (Select-String -Quiet 'Registered tunnel connection' $log)) { Write-Host 'Tunnel is up.'; return }
}
Write-Warning "No connection after 30 s. Service: $((Get-Service Cloudflared).Status). Log: $log"
