# s7desk-mcp

Shell and full desktop control of one Windows PC over MCP: see the screen, use
mouse and keyboard, PowerShell, files. It installs an existing server,
[CursorTouch/Windows-MCP](https://github.com/CursorTouch/Windows-MCP) 0.9.1
(MIT), and puts a small wrapper in front so that it can be reached through a
Cloudflare Tunnel and an MCP server portal.

```
MCP portal -> Cloudflare Tunnel -> cloudflared (Windows service)
  -> <private address>:8001  wrap.py      bearer, host check, skill, WebP screenshots, call log
  -> 127.0.0.1:8000          Windows-MCP
```

`wrap.py` is needed because Windows-MCP accepts only its own bind address as
Host, serves no skill, and returns PNGs above the 1 MiB message limit of MCP
clients.

## Install

Needs Windows 11, [uv](https://docs.astral.sh/uv/), and a tunnel that routes a
private hostname to a private address of your choice. The address and hostname
are given at install time and are not in this repo.

```powershell
# administrator PowerShell, as the user who logs on to the desktop
.\install.ps1 -Address <private IPv4> -HostName <private hostname>
& "$env:USERPROFILE\s7desk-mcp\venv\Scripts\python.exe" "$env:USERPROFILE\s7desk-mcp\check.py"
.\tunnel.ps1        # asks for the tunnel token, hidden
.\copy-token.ps1    # bearer token to the clipboard, for the portal's server form
```

The portal's server URL is `http://<private hostname>:8001/mcp`.

| File | What it does |
| --- | --- |
| `install.ps1` | Files, Python and packages in `%USERPROFILE%\s7desk-mcp`, a bearer token, the address on the loopback interface, a firewall block for 8000/8001, the logon task `s7desk-mcp`, two desktop shortcuts. |
| `tunnel.ps1` | cloudflared as a Windows service, token in a file that only SYSTEM and Administrators can read. |
| `on.ps1`, `off.ps1` | The desktop shortcuts. They ask for administrator rights if needed. Off lasts until the next logon. |
| `serve.py` | Supervisor that the task starts: runs both servers, restarts them. |
| `check.py` | Calls the endpoint the way the portal does. |
| `uninstall.ps1` | Removes all of the above. |

To update, change `requirements.txt` (command in its header) and run install.ps1 again.

## Rights and limits

- The server runs with administrator rights in the desktop session (a service
  could not see the desktop), so that it can operate administrator windows.
  Nothing works before logon.
- It can do whatever an administrator can, including in signed-in apps, and the
  programs it starts have administrator rights too. A mistake can change the
  system itself.
- Any local program can call 127.0.0.1:8000, which has no token, and any program
  of the same user can change the files in `%USERPROFILE%\s7desk-mcp`. Either way
  it gets administrator rights without a UAC prompt. Do not install this where
  UAC has to hold.
- For ordinary rights, change `-RunLevel Highest` to `Limited` in `install.ps1`,
  remove the elevation block from `on.ps1`, and run `install.ps1` again.
- Every call is logged with its arguments, typed text included, in
  `%USERPROFILE%\s7desk-mcp\logs\wrap.log`.
- Turn it off before playing games: it hooks mouse and keyboard, and nobody has
  shown that anti-cheat software accepts that.
