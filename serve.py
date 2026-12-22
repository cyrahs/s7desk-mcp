"""Keep Windows-MCP and mcp-wrap running in the logged-on desktop session.

Started at logon by the scheduled task `s7desk-mcp` (install.ps1), with the
user's ordinary rights. Both children get the variables in settings.env, write
to logs\\<name>.log, and are started again when they exit (after 4 s, up to 60 s
if they keep failing, e.g. while the screen is locked). off.ps1 stops this
process first, then the children.
"""

import os
import subprocess
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent
PYTHON = str(Path(sys.executable).with_name("python.exe" if os.name == "nt" else "python"))
CHILDREN = {
    "windows-mcp": ["-m", "windows_mcp", "serve", "--transport", "streamable-http", "--host", "127.0.0.1", "--port", "8000"],
    "wrap": [str(ROOT / "wrap.py")],
}
MAX_LOG = 20 * 1024 * 1024


def settings() -> dict[str, str]:
    lines = (ROOT / "settings.env").read_text(encoding="utf-8-sig").splitlines()
    pairs = (line.split("=", 1) for line in lines if "=" in line and not line.startswith("#"))
    return {key.strip(): value.strip() for key, value in pairs}


def keep_running(name: str, args: list[str]) -> None:
    log = ROOT / "logs" / f"{name}.log"
    delay = 2
    while True:
        if log.exists() and log.stat().st_size > MAX_LOG:
            log.replace(log.with_suffix(".old.log"))
        started = time.monotonic()
        with log.open("ab") as out:
            out.write(f"--- start {time.strftime('%Y-%m-%d %H:%M:%S')}\n".encode())
            out.flush()
            code = subprocess.run(
                [PYTHON, *args],
                cwd=ROOT,
                env={**os.environ, **settings(), "PYTHONUTF8": "1"},
                stdin=subprocess.DEVNULL,
                stdout=out,
                stderr=subprocess.STDOUT,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            ).returncode
            out.write(f"--- exit code {code}\n".encode())
        delay = 4 if time.monotonic() - started > 60 else min(delay * 2, 60)
        time.sleep(delay)


if __name__ == "__main__":
    (ROOT / "logs").mkdir(exist_ok=True)
    threads = [threading.Thread(target=keep_running, args=item) for item in CHILDREN.items()]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
