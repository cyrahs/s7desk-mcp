"""Local check of the endpoint, as the portal would call it.

  python check.py                        tools, annotations, skill, token and host checks, a screenshot
  python check.py --health [--desktop]   quick yes or no for update.ps1: the endpoint and run_command work
                                         (--desktop: the Windows-MCP tools are there too); exit code 0 or 1
  python check.py Click loc=[100,200]    one tool call; values are JSON where they parse as JSON

Reads the address and token from settings.env. Never prints the token.
"""

import asyncio
import base64
import json
import sys
import time
from pathlib import Path

import httpx2 as httpx
from fastmcp import Client
from fastmcp.client.transports import StreamableHttpTransport

from serve import ROOT, settings

S = settings()
BASE = f"http://{S['MCP_HOST']}:{S['MCP_PORT']}"
HOST = S["MCP_ALLOWED_HOSTS"].split(",")[0]
TOKEN = Path(S["MCP_TOKENS_FILE"]).read_text().split()[0]


def client() -> Client:
    headers = {"Authorization": f"Bearer {TOKEN}", "Host": f"{HOST}:{S['MCP_PORT']}"}
    return Client(StreamableHttpTransport(f"{BASE}/mcp", headers=headers))


def show(result) -> None:
    for item in result.content:
        if item.type == "image":
            mime = getattr(item, "mime_type", None) or item.mimeType
            data = base64.b64decode(item.data)
            path = ROOT / "logs" / f"check.{mime.split('/')[-1]}"
            path.write_bytes(data)
            print(f"image {mime} {len(data) // 1024} KB -> {path}")
        else:
            print(getattr(item, "text", item))


async def call(name: str, pairs: list[str]) -> None:
    args = {}
    for pair in pairs:
        key, value = pair.split("=", 1)
        try:
            args[key] = json.loads(value)
        except ValueError:
            args[key] = value
    async with client() as c:
        start = time.monotonic()
        show(await c.call_tool(name, args))
        print(f"{name}: {time.monotonic() - start:.1f} s")


def status(**headers: str) -> int:
    return httpx.post(f"{BASE}/mcp", json={}, headers=headers, trust_env=False).status_code


async def health(desktop: bool) -> None:
    assert status(Host=HOST) == 401, "a call without a token was not refused"
    async with client() as c:
        tools = {t.name for t in await c.list_tools()}
        assert {"run_command", "get_job", "read_output", "list_jobs", "kill_job"} <= tools, "job tools missing"
        assert not desktop or "Screenshot" in tools, "Windows-MCP tools missing"
        done = (await c.call_tool("run_command", {"command": "'healthy'"})).structured_content
        assert (done["status"], done["exit_code"], done["stdout"].strip()) == ("exited", 0, "healthy"), done
    print("healthy,", len(tools), "tools")


async def check() -> None:
    print("no token (want 401):", status(Host=HOST))
    print("wrong host (want 421):", status(Host="wrong.example", Authorization=f"Bearer {TOKEN}"))
    async with client() as c:
        tools = await c.list_tools()
        hints = {t.name: t.annotations.model_dump() if t.annotations else {} for t in tools}
        read = sorted(n for n, a in hints.items() if a.get("read_only_hint") or a.get("readOnlyHint"))
        print(f"tools {len(tools)}; read-only: {', '.join(read)}")
        print("other:", ", ".join(sorted(set(hints) - set(read))))
        print("skills:", [str(r.uri) for r in await c.list_resources() if str(r.uri).startswith("skill://")])
    print("rights (want S-1-16-12288, administrator):")
    await call("run_command", ["command=whoami; (whoami /groups | Select-String 'S-1-16-').ToString().Trim()"])
    await call("Screenshot", [])


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    if "--health" in sys.argv:
        asyncio.run(health("--desktop" in sys.argv))
    else:
        asyncio.run(call(sys.argv[1], sys.argv[2:]) if len(sys.argv) > 1 else check())
