"""Local check of the endpoint, as the portal would call it.

  python check.py                        tools, annotations, skill, token and host checks, a screenshot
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


async def check() -> None:
    def status(**headers: str) -> int:
        return httpx.post(f"{BASE}/mcp", json={}, headers=headers, trust_env=False).status_code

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
    await call("PowerShell", ["command=whoami; (whoami /groups | Select-String 'S-1-16-').ToString().Trim()"])
    await call("Screenshot", [])


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    asyncio.run(call(sys.argv[1], sys.argv[2:]) if len(sys.argv) > 1 else check())
