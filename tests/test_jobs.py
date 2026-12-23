"""Tests the job tools through the endpoint of an installed server. Run with its venv's Python:

  python tests/test_jobs.py              all but the parts below (about a minute)
  python tests/test_jobs.py start        start a 75 s job and print its id
  python tests/test_jobs.py finish ID    wait for that job and check it
"""

import asyncio
import os
import sys
import time
from pathlib import Path

ROOT = Path(os.environ["USERPROFILE"], "s7desk-mcp")
sys.path.insert(0, str(ROOT))
from check import client  # noqa: E402

failed = 0
LONG = "1..25 | ForEach-Object { \"tick $_ 你好\"; Start-Sleep 3 }; exit 7"


def ok(name: str, good: object, detail: object = "") -> None:
    global failed
    failed += not good
    print(("PASS " if good else "FAIL ") + name + ("" if good else f"  -> {str(detail)[:900]}"), flush=True)


async def call(c, tool: str, **args):
    result = await c.call_tool(tool, args, raise_on_error=False)
    if result.is_error:
        return {"error": result.content[0].text}
    return result.structured_content


async def main() -> None:
    async with client() as c:
        if sys.argv[1:2] == ["start"]:
            print((await call(c, "run_command", command=LONG, wait_seconds=1))["job_id"])
            return
        if sys.argv[1:2] == ["finish"]:
            r = {"status": "running"}
            while r["status"] == "running":
                r = await call(c, "get_job", job_id=sys.argv[2], wait_seconds=20, tail_bytes=32768)
            ok("job outlived the server", r["status"] == "exited" and r["exit_code"] == 7 and "tick 1 你好" in r["stdout"] and "tick 25 你好" in r["stdout"], r)
            return

        tools = {t.name: t.annotations.model_dump() for t in await c.list_tools()}
        read = {n for n, a in tools.items() if a.get("read_only_hint") or a.get("readOnlyHint")}
        ok("26 tools", len(tools) == 26, sorted(tools))
        ok("read-only tools", read == {"DisplayInventory", "Scrape", "Screenshot", "Snapshot", "Wait", "WaitFor", "get_job", "read_output", "list_jobs"}, read)

        r = await call(c, "run_command", command="'hello'; [Console]::Error.WriteLine('oops'); exit 3")
        ok("result, stderr, exit code", (r.get("status"), r.get("exit_code"), r.get("stdout"), r.get("stderr")) == ("exited", 3, "hello\r\n", "oops\r\n"), r)
        for name, command, code in (
            ("plain success", "1 + 1", 0),
            ("native program fails", "cmd /c exit 5", 5),
            ("failure earlier, last statement works", "cmd /c exit 5; 'fine'", 0),
            ("cmdlet fails", "Get-Item C:\\no-such-file", 1),
            ("throw", "throw 'bad'", 1),
            ("negative exit code", "exit -1", -1),
            ("ends in a comment", "'x' # comment", 0),
        ):
            r = await call(c, "run_command", command=command)
            ok(f"exit code: {name}", r.get("status") == "exited" and r.get("exit_code") == code, r)
        r = await call(c, "run_command", command="if (1) { 'never'")
        ok("syntax error is a failure", r.get("exit_code") == 1 and "line 1" in r["stderr"] and not r["stdout"], r)

        r = await call(c, "run_command", command="Write-Output '中文输出'; cmd /c echo 命令行; $env:FOO; (Get-Location).Path; [Console]::In.ReadToEnd()",
                       cwd="C:\\Windows", env={"FOO": "变量"}, stdin="标准输入")
        ok("Chinese, env, cwd, stdin", r.get("stdout", "").split("\r\n")[:5] == ["中文输出", "命令行", "变量", "C:\\Windows", "标准输入"], r)
        r = await call(c, "run_command", command="'管道' | & \"$env:USERPROFILE\\s7desk-mcp\\venv\\Scripts\\python.exe\" -X utf8 -c \"import sys; print(sys.stdin.read().strip(), '好')\"")
        ok("Chinese through a pipe to a program", r.get("stdout", "").strip() == "管道 好", r)
        r = await call(c, "run_command", command="Get-ChildItem env: | Where-Object Name -match '^(MCP_|WRAP_|UPSTREAM|WINDOWS_MCP)' | ForEach-Object Name")
        ok("server settings are not passed on", r.get("stdout") == "", r)

        r = await call(c, "run_command", command="'你好世界' * 5000")
        text, offset = "", 0
        ok("long output is cut to its end", "stdout_truncated" in r and "\ufffd" not in r["stdout"], r)
        while True:
            page = await call(c, "read_output", job_id=r["job_id"], offset=offset, limit=10000)
            text, offset = text + page["text"], page["next_offset"]
            if offset >= page["total_bytes"]:
                break
        ok("read_output pages add up", text == "你好世界" * 5000 + "\r\n" and page["finished"], page)

        start = time.monotonic()
        r = await call(c, "run_command", command="1..8 | % { \"tick $_\"; Start-Sleep 1 }", wait_seconds=3)
        ok("goes to the background", r.get("status") == "running" and 2.5 < time.monotonic() - start < 6 and "tick 1" in r["stdout"], r)
        jobs = (await call(c, "list_jobs", status="running"))["jobs"]
        ok("list_jobs shows it", [j["job_id"] for j in jobs] == [r["job_id"]], jobs)
        r = await call(c, "get_job", job_id=r["job_id"], wait_seconds=30)
        ok("get_job waits for the end", r.get("status") == "exited" and r["exit_code"] == 0 and r["stdout"].endswith("tick 8\r\n"), r)

        # A tree whose middle process is gone: PowerShell -> cmd (ends) -> ping.
        tree = "Start-Process cmd -ArgumentList '/c start /b ping -n 300 127.0.0.77' -WindowStyle Hidden; Start-Process ping -ArgumentList '-n 300 127.0.0.77' -WindowStyle Hidden; Start-Sleep 300"
        count = "@(Get-CimInstance Win32_Process -Filter \"Name='ping.exe'\" | ? CommandLine -like '*127.0.0.77*').Count"
        r = await call(c, "run_command", command=tree, wait_seconds=6)
        before = (await call(c, "run_command", command=count))["stdout"].strip()
        start = time.monotonic()
        k = await call(c, "kill_job", job_id=r["job_id"])
        after = (await call(c, "run_command", command=count))["stdout"].strip()
        ok("kill_job ends the whole tree", k.get("status") == "killed" and (before, after) == ("2", "0") and time.monotonic() - start < 8, (before, after, k))
        ok("killing it again is refused", "not running" in (await call(c, "kill_job", job_id=r["job_id"])).get("error", ""))
        r = await call(c, "run_command", command="Start-Sleep 60", max_runtime_seconds=2)
        ok("max_runtime_seconds", r.get("status") == "timed_out" and r["duration_seconds"] < 6, r)

        r = await call(c, "run_command", command="Start-Process ping -ArgumentList '-n 20 127.0.0.78' -WindowStyle Hidden; 'left it running'")
        n = await call(c, "run_command", command=count.replace("77", "78"))
        ok("a started program outlives its command", r.get("status") == "exited" and n["stdout"].strip() == "1", (r, n))

        for name, args in (("empty command", {"command": " "}), ("bad cwd", {"command": "1", "cwd": "C:\\nope"})):
            ok(f"refused: {name}", "error" in await call(c, "run_command", **args))
        ok("refused: job id with a path", "not a job id" in (await call(c, "get_job", job_id="..\\..\\x")).get("error", ""))

        old = ROOT / "jobs" / "20200101-000000-abcdef"
        old.mkdir()
        (old / "job.json").write_text('{"command": "old", "created_at": 1577836800}')
        await call(c, "run_command", command="1")
        ok("old jobs are deleted", not old.exists())
        log = (ROOT / "logs" / "wrap.log").read_text(encoding="utf-8", errors="replace")
        ok("calls are logged", '"tool": "run_command"' in log and '"tool": "kill_job"' in log)

        start = time.monotonic()
        r = await call(c, "run_command", command="Start-Sleep 50; 'end'")
        ok("default wait is about 45 s", r.get("status") == "running" and 44 < time.monotonic() - start < 49, (time.monotonic() - start, r))
        r = await call(c, "get_job", job_id=r["job_id"], wait_seconds=20)
        ok("and the command finishes", r.get("exit_code") == 0 and r["stdout"] == "end\r\n", r)


sys.stdout.reconfigure(encoding="utf-8")
asyncio.run(main())
sys.exit(bool(failed))
