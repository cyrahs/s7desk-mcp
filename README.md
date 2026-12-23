# s7desk-mcp

Shell and full desktop control of one Windows PC over MCP: see the screen, use
mouse and keyboard, PowerShell, files. It installs an existing server,
[CursorTouch/Windows-MCP](https://github.com/CursorTouch/Windows-MCP) 0.9.1
(MIT), and puts a small wrapper in front so that it can be reached through a
Cloudflare Tunnel and an MCP server portal.

```
MCP portal -> Cloudflare Tunnel -> cloudflared (Windows service)
  -> <private address>:8001  wrap.py      bearer, host check, skill, WebP screenshots, call log,
                                          shell commands as jobs (jobs.py)
  -> 127.0.0.1:8000          Windows-MCP
```

`wrap.py` is needed because Windows-MCP accepts only its own bind address as
Host, serves no skill, and returns PNGs above the 1 MiB message limit of MCP
clients.

## Commands as jobs

Windows-MCP's own `PowerShell` tool ends a command at its timeout. `jobs.py`
adds five tools for long work; Windows-MCP itself is unchanged.

| Tool | Group | What it does |
| --- | --- | --- |
| `run_command` | write | Runs PowerShell (`cwd`, `env`, `stdin`, `max_runtime_seconds`). Answers within `wait_seconds` (45, at most 55): the result, or `status: running` and a `job_id` while the command goes on. |
| `get_job` | read | Status, exit code, end of the output; can wait up to 55 s. |
| `read_output` | read | A byte range of stdout or stderr, with `next_offset`. |
| `list_jobs` | read | Recent jobs, newest first. |
| `kill_job` | write | Ends the command and everything it started. |

A job is its own process with its files in `%USERPROFILE%\s7desk-mcp\jobs\<id>`.
It goes on when the server stops, restarts or is updated. Logoff, reboot and
shutdown end it (`status: lost`). At most 16 run at once, output is kept up to
100 MiB per stream, finished jobs are deleted after 72 h.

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
| `update.ps1` | Updates the installed server from a checkout, see below. |
| `serve.py` | Supervisor that the task starts: runs both servers, restarts them. |
| `check.py` | Calls the endpoint the way the portal does. |
| `uninstall.ps1` | Removes all of the above. |

## Update

```powershell
git -C <checkout> fetch; git -C <checkout> checkout <commit>
<checkout>\update.ps1              # administrator; also works through this server's own run_command
Get-ChildItem "$env:USERPROFILE\s7desk-mcp\logs\update-*.log" | Select-Object -Last 1 | Get-Content -Encoding UTF8
```

It returns at once and works in a scheduled task of its own, because the server
is down for about half a minute. It keeps the settings, the token, the address,
the tunnel and the logon task, checks the new version, and puts the old one
back if that fails. The log ends with a `RESULT:` line. `update.ps1 -Rollback`
goes back by hand. For new package versions change `requirements.txt` (command
in its header).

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
- Every call is logged with its arguments, typed text and `run_command`'s `env`
  and `stdin` included, in `%USERPROFILE%\s7desk-mcp\logs\wrap.log`.
- Turn it off before playing games: it hooks mouse and keyboard, and nobody has
  shown that anti-cheat software accepts that.
