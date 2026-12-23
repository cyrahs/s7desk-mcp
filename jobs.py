"""Shell commands as jobs: run_command, get_job, read_output, list_jobs, kill_job.

Same tools, arguments and results as the shell servers on the Linux hosts, with
PowerShell in place of bash. `run_command` waits up to 45 s; a command that is
still running then keeps running and the call returns its job_id. (An MCP
portal in front may cut a call at 60 s.)

Every command is a job with a folder jobs\\<id> next to this file:
  job.json      what to run (names of extra variables, never their values)
  command.ps1   the command, plus one line that turns its outcome into an exit code
  stdin         optional
  stdout, stderr   output, capped at MAX_FILE_BYTES per stream
  runner.json   pid and start time of the runner
  kill.json     written by kill_job; the runner sees it and ends the job
  status.json   written once, when the command has ended

The runner is this file started as `jobs.py --run-job DIR` with the plain
Python, outside the server's process tree. So a job survives a restart or an
update of the server. It does not survive logoff, reboot or shutdown. The
command and everything it starts are in one Windows job object, so kill_job
ends the whole tree, also processes whose parent is gone.
"""

from __future__ import annotations

import asyncio
import ctypes
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any, Literal

JOBS_DIR = Path(__file__).resolve().parent / "jobs"
WAIT_SECONDS = 45.0
MAX_WAIT_SECONDS = 55.0
OUTPUT_LIMIT = 32768
MAX_READ_BYTES = 262144
MAX_FILE_BYTES = 100 * 1024 * 1024
RETENTION_HOURS = 72.0
MAX_RUNNING = 16
KILL_WAIT_SECONDS = 10.0
START_GRACE_SECONDS = 15.0
POLL_SECONDS = 0.2

JOB_ID_RE = re.compile(r"^[0-9]{8}-[0-9]{6}-[0-9a-f]{6}$")

# What the shell runs: check the syntax first (a broken script would otherwise
# end with exit code 0), talk UTF-8 to other programs, then run the command.
RUN_PS1 = r"""param([string]$Script)
$tokens = $null; $problems = $null
[void][Management.Automation.Language.Parser]::ParseFile($Script, [ref]$tokens, [ref]$problems)
if ($problems) {
    foreach ($p in $problems) { [Console]::Error.WriteLine("line $($p.Extent.StartLineNumber): $($p.Message)") }
    exit 1
}
Remove-Variable tokens, problems
$OutputEncoding = New-Object Text.UTF8Encoding $false
[Console]::InputEncoding = $OutputEncoding  # else a pipe to a program starts with a BOM
$ProgressPreference = 'SilentlyContinue'
$global:LASTEXITCODE = 0
. $Script
exit $LASTEXITCODE
"""
EPILOGUE = "\nif ($?) { exit 0 } elseif ($LASTEXITCODE) { exit $LASTEXITCODE } else { exit 1 }\n"


# ---------- Windows calls ----------


def _kernel32() -> Any:
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.OpenProcess.restype = k.CreateJobObjectW.restype = ctypes.c_void_p
    return k


def _started(pid: int) -> int | None:
    """Start time of a running process, None when it is not running. Tells a reused pid apart."""
    k = _kernel32()
    handle = k.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not handle:
        return None
    handle = ctypes.c_void_p(handle)
    try:
        code = ctypes.c_ulong()
        k.GetExitCodeProcess(handle, ctypes.byref(code))
        if code.value != 259:  # STILL_ACTIVE
            return None
        times = [ctypes.c_ulonglong() for _ in range(4)]
        k.GetProcessTimes(handle, *map(ctypes.byref, times))
        return times[0].value
    finally:
        k.CloseHandle(handle)


# ---------- files ----------


def _write_json(path: Path, data: dict[str, Any]) -> None:
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, path)


def _read_json(path: Path) -> dict[str, Any] | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _iso(ts: float | None) -> str | None:
    return None if ts is None else time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(ts))


# ---------- runner (a separate process per job) ----------


def _pump(src: Any, dest: Path, counters: dict[str, int], key: str) -> None:
    """Copy a pipe to a file; past the cap keep reading and counting."""
    with open(dest, "ab", buffering=0) as out:
        while chunk := src.read1(65536):
            room = MAX_FILE_BYTES - counters[key]
            if room > 0:
                out.write(chunk[:room])
            counters[key] += len(chunk)


def run_job(job_dir: Path) -> int:
    """Entry point of `jobs.py --run-job DIR`. Runs one command to the end."""
    job = json.loads((job_dir / "job.json").read_text(encoding="utf-8"))
    k = _kernel32()
    k.SetConsoleOutputCP(65001)  # our own hidden console: PowerShell and most tools follow it
    k.SetConsoleCP(65001)
    started = time.time()
    _write_json(job_dir / "runner.json", {"pid": os.getpid(), "created": _started(os.getpid()), "started_at": started})

    stdin_path = job_dir / "stdin"
    stdin = open(stdin_path, "rb") if stdin_path.exists() else subprocess.DEVNULL  # noqa: SIM115
    proc = subprocess.Popen(
        [job["shell"], "-NoLogo", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
         "-File", str(job_dir / "run.ps1"), str(job_dir / "command.ps1")],
        cwd=job["cwd"], stdin=stdin, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        creationflags=0x4,  # CREATE_SUSPENDED: nothing starts before it is in the job object
    )
    group = ctypes.c_void_p(k.CreateJobObjectW(None, None))
    child = ctypes.c_void_p(int(proc._handle))
    if not k.AssignProcessToJobObject(group, child):
        proc.kill()
        raise ctypes.WinError(ctypes.get_last_error())
    ctypes.WinDLL("ntdll").NtResumeProcess(child)

    counters = {"stdout": 0, "stderr": 0}
    pumps = [
        threading.Thread(target=_pump, args=(getattr(proc, key), job_dir / key, counters, key), daemon=True)
        for key in counters
    ]
    for t in pumps:
        t.start()

    killed = timed_out = False
    deadline = started + job["max_runtime_seconds"] if job.get("max_runtime_seconds") else None
    while True:
        try:
            proc.wait(timeout=POLL_SECONDS)
            break
        except subprocess.TimeoutExpired:
            killed = (job_dir / "kill.json").exists()
            timed_out = not killed and deadline is not None and time.time() >= deadline
            if killed or timed_out:
                k.TerminateJobObject(group, 1)
                proc.wait()
                break

    # Programs the command left running may still hold its output; don't wait for them.
    end = time.monotonic() + 2.0
    for t in pumps:
        t.join(timeout=max(0.0, end - time.monotonic()))
    code = proc.returncode
    _write_json(
        job_dir / "status.json",
        {
            "exit_code": None if killed or timed_out else code - 2**32 if code >= 2**31 else code,
            "killed": killed,
            "timed_out": timed_out,
            "started_at": started,
            "finished_at": time.time(),
            "stdout_bytes": counters["stdout"],
            "stderr_bytes": counters["stderr"],
            "output_still_open": any(t.is_alive() for t in pumps),
        },
    )
    os._exit(0)  # not held up by a pump that is still reading


# ---------- jobs (server side) ----------


def _job_dir(job_id: str) -> Path:
    if not JOB_ID_RE.match(job_id or ""):
        raise ValueError(f"not a job id: {job_id!r}")
    path = JOBS_DIR / job_id
    if not (path / "job.json").exists():
        raise LookupError(f"no such job: {job_id} (finished jobs are deleted after {RETENTION_HOURS:g} h)")
    return path


def _job_dirs() -> list[Path]:
    """Newest first."""
    if not JOBS_DIR.exists():
        return []
    return sorted((d for d in JOBS_DIR.iterdir() if JOB_ID_RE.match(d.name) and (d / "job.json").exists()), reverse=True)


def job_state(job_dir: Path) -> dict[str, Any]:
    job = _read_json(job_dir / "job.json") or {}
    runner = _read_json(job_dir / "runner.json")
    alive = runner is not None and _started(int(runner["pid"])) == runner["created"]
    status = _read_json(job_dir / "status.json")  # after the check above: a runner writes it, then ends
    out: dict[str, Any] = {
        "job_id": job_dir.name,
        "command": job.get("command"),
        "cwd": job.get("cwd"),
        "created_at": _iso(job.get("created_at")),
    }
    if status is not None:
        out.update(
            status="timed_out" if status["timed_out"] else "killed" if status["killed"] else "exited",
            exit_code=status["exit_code"],
            signal=None,
            started_at=_iso(status["started_at"]),
            finished_at=_iso(status["finished_at"]),
            duration_seconds=round(status["finished_at"] - status["started_at"], 2),
        )
        if status["output_still_open"]:
            out["note"] = "Programs started by the command still held its output when it ended; their later output is not captured."
    elif runner is not None:
        out["started_at"] = _iso(runner["started_at"])
        out["running_seconds"] = round(time.time() - runner["started_at"], 1)
        out["status"] = "running" if alive else "lost"
        if not alive:
            out["note"] = "The job ended without recording an exit code (logoff, reboot or a killed runner)."
    elif time.time() - float(job.get("created_at") or 0) < START_GRACE_SECONDS:
        out["status"] = "starting"
    else:
        out["status"] = "lost"
        out["note"] = "The job never started; see runner.log in its folder."
    return out


def _active(job_dir: Path) -> bool:
    return not (job_dir / "status.json").exists() and job_state(job_dir)["status"] in ("running", "starting")


def _utf8_slice(data: bytes, at_start: bool, at_end: bool) -> tuple[bytes, int, int]:
    """Trim partial UTF-8 characters at the edges. Returns (bytes, skipped_front, dropped_back)."""
    front = 0
    if not at_start:
        while front < len(data) and front < 3 and (data[front] & 0xC0) == 0x80:
            front += 1
    back = 0
    if not at_end:
        i = len(data) - 1
        while i >= front and len(data) - i <= 4 and (data[i] & 0xC0) == 0x80:
            i -= 1
        if i >= front:
            lead = data[i]
            need = 1 if lead < 0x80 else 2 if lead >> 5 == 0b110 else 3 if lead >> 4 == 0b1110 else 4 if lead >> 3 == 0b11110 else 1
            if len(data) - i < need:
                back = len(data) - i
    return data[front : len(data) - back], front, back


def read_stream(job_dir: Path, stream: str, offset: int, limit: int) -> dict[str, Any]:
    path = job_dir / stream
    total = path.stat().st_size if path.exists() else 0
    start = max(0, total + offset) if offset < 0 else min(offset, total)
    end = min(total, start + limit)
    data = b""
    if end > start:
        with open(path, "rb") as fh:
            fh.seek(start)
            data = fh.read(end - start)
    data, front, back = _utf8_slice(data, start == 0, end == total)
    return {
        "text": data.decode("utf-8", errors="replace"),
        "offset": start + front,
        "next_offset": end - back,
        "total_bytes": total,
    }


def _tail(job_dir: Path, limit: int) -> dict[str, Any]:
    """Both streams for a tool result: all of each if it fits, else its last `limit` bytes."""
    result: dict[str, Any] = {}
    status = _read_json(job_dir / "status.json") or {}
    for stream in ("stdout", "stderr"):
        part = read_stream(job_dir, stream, -limit, limit)
        result[stream] = part["text"]
        if part["offset"] > 0:
            result[f"{stream}_truncated"] = (
                f"showing the last {part['next_offset'] - part['offset']} of {part['total_bytes']} bytes "
                f"(from offset {part['offset']}); use read_output for the rest"
            )
        if status.get(f"{stream}_bytes", 0) > MAX_FILE_BYTES:
            result[f"{stream}_dropped_bytes"] = status[f"{stream}_bytes"] - MAX_FILE_BYTES
    return result


def cleanup() -> None:
    cutoff = time.time() - RETENTION_HOURS * 3600
    for d in _job_dirs():
        ended = (_read_json(d / "status.json") or _read_json(d / "job.json") or {})
        if (ended.get("finished_at") or ended.get("created_at") or 0) < cutoff and not _active(d):
            shutil.rmtree(d, ignore_errors=True)


def start_job(command: str, cwd: str, env: dict[str, str] | None, stdin: str | None, max_runtime: float | None) -> Path:
    from serve import settings

    job_id = time.strftime("%Y%m%d-%H%M%S", time.gmtime()) + "-" + secrets.token_hex(3)
    job_dir = JOBS_DIR / job_id
    job_dir.mkdir(parents=True)
    (job_dir / "command.ps1").write_text(command + EPILOGUE, encoding="utf-8-sig")
    (job_dir / "run.ps1").write_text(RUN_PS1, encoding="ascii")
    if stdin is not None:
        (job_dir / "stdin").write_bytes(stdin.encode("utf-8"))
    _write_json(
        job_dir / "job.json",
        {
            "command": command,
            "cwd": cwd,
            "env_overrides": sorted(env or {}),
            "shell": str(Path(os.environ["SystemRoot"], "System32", "WindowsPowerShell", "v1.0", "powershell.exe")),
            "max_runtime_seconds": max_runtime,
            "created_at": time.time(),
        },
    )
    ours = {name.upper() for name in (*settings(), "PYTHONUTF8", "__PYVENV_LAUNCHER__", "VIRTUAL_ENV")}
    merged = {name: value for name, value in os.environ.items() if name.upper() not in ours} | (env or {})
    # Not the venv's python.exe: that one is a launcher, and an update may replace it.
    runner = [sys._base_executable, "-I", str(Path(__file__).resolve()), "--run-job", str(job_dir)]
    flags = subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP
    with open(job_dir / "runner.log", "wb") as log:
        options = {"cwd": job_dir, "env": merged, "stdin": subprocess.DEVNULL, "stdout": log, "stderr": log}
        try:
            subprocess.Popen(runner, creationflags=flags | subprocess.CREATE_BREAKAWAY_FROM_JOB, **options)
        except PermissionError:  # the server is in a job object that does not let go
            subprocess.Popen(runner, creationflags=flags, **options)
    return job_dir


async def wait_for_end(job_dir: Path, seconds: float) -> None:
    deadline = time.monotonic() + seconds
    delay = 0.05
    while time.monotonic() < deadline:
        if (job_dir / "status.json").exists():
            return
        if delay >= POLL_SECONDS and job_state(job_dir)["status"] == "lost":
            return
        await asyncio.sleep(min(delay, max(0.0, deadline - time.monotonic())))
        delay = min(0.5, delay * 1.5)


def _clamp_wait(value: float | None, default: float) -> float:
    return default if value is None else max(0.0, min(float(value), MAX_WAIT_SECONDS))


# ---------- MCP tools ----------


async def run_command(
    command: str,
    cwd: str | None = None,
    env: dict[str, str] | None = None,
    stdin: str | None = None,
    wait_seconds: float | None = None,
    max_runtime_seconds: float | None = None,
) -> dict[str, Any]:
    """Run a PowerShell command on this PC, like a line typed in a PowerShell window (Windows PowerShell 5.1, no profile, the server's rights).

    Pipes, native programs and multi-line scripts work. It waits up to
    `wait_seconds` (default 45, at most 55). If the command is still running
    then, the result has status "running" and a job_id, and the command keeps
    running in the background: call get_job (it can wait again) and
    read_output with that id. It keeps running across a restart of this
    server, not across logoff or reboot.

    Args:
      command: PowerShell command line or script. `exit N` sets the exit code; otherwise it is 0 when the last statement worked, else that program's exit code or 1.
      cwd: working directory (default: the user's profile folder).
      env: extra environment variables.
      stdin: text fed to the command's stdin (default: none).
      wait_seconds: how long this call waits before handing back a job id; 0 = return at once.
      max_runtime_seconds: end the command and everything it started after this long; default no limit.
    """
    if not command.strip():
        raise ValueError("command is empty")
    workdir = os.path.expanduser(cwd or "~")
    if not os.path.isdir(workdir):
        raise ValueError(f"cwd does not exist or is not a directory: {workdir}")
    if env and not all(k and "=" not in k for k in env):
        raise ValueError("env must map names (without '=') to strings")
    if max_runtime_seconds is not None and max_runtime_seconds <= 0:
        raise ValueError("max_runtime_seconds must be positive")
    if sum(map(_active, _job_dirs())) >= MAX_RUNNING:
        raise ValueError(f"{MAX_RUNNING} jobs are already running; wait for one or kill one (list_jobs status=running)")
    await asyncio.to_thread(cleanup)
    job_dir = await asyncio.to_thread(start_job, command, workdir, env, stdin, max_runtime_seconds)
    await wait_for_end(job_dir, _clamp_wait(wait_seconds, WAIT_SECONDS))
    result = job_state(job_dir)
    result.update(_tail(job_dir, OUTPUT_LIMIT))
    if result["status"] in ("running", "starting"):
        result["hint"] = "Still running in the background. Use get_job(job_id, wait_seconds=...) to wait for it and read_output to page through output; kill_job stops it."
    return result


async def get_job(job_id: str, wait_seconds: float = 0, tail_bytes: int = 4096) -> dict[str, Any]:
    """Status of a job, with the end of its stdout and stderr.

    Args:
      job_id: id returned by run_command or list_jobs.
      wait_seconds: wait up to this long (max 55) for the job to finish before answering.
      tail_bytes: how much of the end of each stream to include (0-32768).
    """
    job_dir = _job_dir(job_id)
    await wait_for_end(job_dir, _clamp_wait(wait_seconds, 0))
    result = job_state(job_dir)
    tail = max(0, min(int(tail_bytes), OUTPUT_LIMIT))
    if tail:
        result.update(_tail(job_dir, tail))
    else:
        for stream in ("stdout", "stderr"):
            result[f"{stream}_bytes"] = read_stream(job_dir, stream, 0, 0)["total_bytes"]
    return result


async def read_output(
    job_id: str,
    stream: Literal["stdout", "stderr"] = "stdout",
    offset: int = 0,
    limit: int | None = None,
) -> dict[str, Any]:
    """Read part of a job's output by byte offset, for paging through long or still-growing output.

    Args:
      job_id: the job.
      stream: "stdout" or "stderr".
      offset: byte offset to start at; negative counts from the end (-4096 = last 4 KiB).
      limit: bytes to return (default 32768, max 262144).
    Returns text plus next_offset (pass it as offset to continue), total_bytes,
    and finished (true once the job has ended, so total_bytes is final).
    """
    job_dir = _job_dir(job_id)
    status = job_state(job_dir)["status"]  # before the read, so that "finished" is never early
    size = OUTPUT_LIMIT if limit is None else max(1, min(int(limit), MAX_READ_BYTES))
    part = read_stream(job_dir, stream, int(offset), size)
    part["finished"] = status not in ("running", "starting")
    part["job_status"] = status
    return part


async def list_jobs(status: Literal["all", "running", "finished"] = "all", limit: int = 20) -> dict[str, Any]:
    """List recent jobs on this PC, newest first.

    Args:
      status: "running" (running or starting), "finished" (anything that ended), or "all".
      limit: at most this many (1-200).
    """
    rows: list[dict[str, Any]] = []
    for d in _job_dirs():
        state = job_state(d)
        active = state["status"] in ("running", "starting")
        if (status == "running" and not active) or (status == "finished" and active):
            continue
        command = state["command"] or ""
        state["command"] = command if len(command) <= 200 else command[:200] + "…"
        rows.append(state)
        if len(rows) >= max(1, min(int(limit), 200)):
            break
    return {"jobs": rows, "retention_hours": RETENTION_HOURS}


async def kill_job(job_id: str, signal_name: Literal["TERM", "INT", "HUP", "KILL"] = "TERM") -> dict[str, Any]:
    """Stop a running job: ends the command and everything it started, at once. Waits up to 10 seconds and returns its status.

    Args:
      job_id: the job.
      signal_name: accepted so that calls look the same as on the Linux hosts; Windows has no signals, every value does the same.
    """
    job_dir = _job_dir(job_id)
    status = job_state(job_dir)["status"]
    if status not in ("running", "starting"):
        raise ValueError(f"job {job_id} is not running (status {status})")
    if not (job_dir / "kill.json").exists():
        _write_json(job_dir / "kill.json", {"at": time.time()})
    await wait_for_end(job_dir, KILL_WAIT_SECONDS)
    result = job_state(job_dir)
    result.update(_tail(job_dir, 4096))
    return result


def add_tools(mcp: Any) -> None:
    import functools

    from fastmcp.exceptions import ToolError
    from mcp.types import ToolAnnotations

    def plain_errors(fn: Any) -> Any:
        @functools.wraps(fn)
        async def wrapper(*args: Any, **kwargs: Any) -> Any:
            try:
                return await fn(*args, **kwargs)
            except (ValueError, LookupError) as exc:
                raise ToolError(str(exc)) from None

        return wrapper

    for fn in (get_job, read_output, list_jobs):
        mcp.tool(plain_errors(fn), annotations=ToolAnnotations(readOnlyHint=True, openWorldHint=False))
    for fn in (run_command, kill_job):
        mcp.tool(plain_errors(fn), annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=True, openWorldHint=True))


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "--run-job":
        sys.exit(run_job(Path(sys.argv[2])))
