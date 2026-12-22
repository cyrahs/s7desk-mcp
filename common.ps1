# Shared by the other scripts. ASCII only: Windows PowerShell 5.1 reads a file
# without a BOM in the system code page.
$ErrorActionPreference = 'Stop'
# Not in AppData: folders that a Store-packaged app (the Claude desktop app, say)
# creates there are private to it, and the logon task would not find them.
$Root = Join-Path $env:USERPROFILE 's7desk-mcp'
$Task = 's7desk-mcp'
$Loopback = 'Loopback Pseudo-Interface 1'
$Python = Join-Path $Root 'venv\Scripts\python.exe'

function Assert-Admin {
    $id = [Security.Principal.WindowsIdentity]::GetCurrent()
    if (-not ([Security.Principal.WindowsPrincipal]$id).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
        throw 'Run this in an administrator PowerShell window.'
    }
}

# Our processes, supervisor first. Programs that Claude opened are not in this list.
function Get-ServerProcess {
    $all = Get-CimInstance Win32_Process -Filter "Name like 'python%'"
    foreach ($pattern in "$Root\serve.py", '-m windows_mcp serve', "$Root\wrap.py") {
        $all | Where-Object { $_.CommandLine -and $_.CommandLine.Contains($pattern) }
    }
}

function Stop-Server {
    foreach ($p in @(Get-ServerProcess)) { Stop-Process -Id $p.ProcessId -Force -ErrorAction SilentlyContinue }
}

# Give the file to SYSTEM and Administrators, and to the current user with -User.
function Protect-File([string]$Path, [switch]$User) {
    $acl = New-Object Security.AccessControl.FileSecurity
    $acl.SetAccessRuleProtection($true, $false)
    $sids = @('S-1-5-18', 'S-1-5-32-544')
    if ($User) { $sids += [Security.Principal.WindowsIdentity]::GetCurrent().User.Value }
    foreach ($sid in $sids) {
        $who = New-Object Security.Principal.SecurityIdentifier $sid
        $acl.AddAccessRule((New-Object Security.AccessControl.FileSystemAccessRule $who, 'FullControl', 'Allow'))
    }
    [IO.File]::SetAccessControl($Path, $acl)
}
