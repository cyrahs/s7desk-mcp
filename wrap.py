"""mcp-wrap: one MCP endpoint = an upstream MCP server + our skills for it.

Many third-party MCP servers serve no skills. This wrapper sits next to such a
server (here Windows-MCP) and serves, on one endpoint:

- everything the upstream serves, forwarded as is: tools (with their
  annotations and schemas), prompts, resources, and the upstream's server
  instructions;
- the skills in SKILLS_DIR through the MCP Skills extension
  (io.modelcontextprotocol/skills: skills/list, skills/get, resources/read of
  skill://<name>/SKILL.md).

It adds five tools of its own, in jobs.py: run_command, get_job, read_output,
list_jobs and kill_job.

So a portal server gets its tools and its skill together, and switching the
server off in the portal switches off both. It keeps no state and holds no
credentials: it does not forward the caller's headers to the upstream.

Built on FastMCP (ProxyProvider + SkillsDirectoryProvider +
ProxyMetadataMiddleware). Upstream lists are cached for UPSTREAM_CACHE_SECONDS
so a call can resolve its tool without a second backend round trip.

Env:
  WRAP_NAME               server name (default: mcp-wrap)
  UPSTREAM_URL            upstream Streamable HTTP endpoint, e.g. http://127.0.0.1:8080/mcp
  UPSTREAM_MODE           protocol era towards the upstream: legacy (default), auto, or a version
  UPSTREAM_CACHE_SECONDS  cache for upstream lists (default 30; 0 = none)
  UPSTREAM_TIMEOUT        per-request timeout towards the upstream, seconds (default 300;
                          longer than the portal's 60 s so the portal, not the wrapper, cuts a call)
  SKILLS_DIR              directory with one folder per skill (default: /skills)
  MCP_HOST, MCP_PORT      listen address (default 0.0.0.0:8081)
  MCP_PATH                endpoint path (default /mcp)

Optional, all off by default. For a wrapper that listens on a machine's own
address:
  MCP_TOKENS_FILE         require `Authorization: Bearer <token>`, one accepted token per line
                          (401 otherwise; /healthz stays open)
  MCP_ALLOWED_HOSTS       comma-separated Host headers to accept, "name" or "name:*" (421 otherwise)
  IMAGE_FORMAT            re-encode image results, e.g. WEBP: same pixels, about a tenth of the
                          PNG size. MCP clients refuse a message above 1 MiB, which a full
                          screen PNG exceeds. Needs Pillow.
  IMAGE_QUALITY           default 85
  LOG_CALLS               1 = one JSON line per tool call on stderr, with its arguments

`python wrap.py --check` prints what the wrapper serves and exits.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

NAME = os.environ.get("WRAP_NAME", "mcp-wrap")
UPSTREAM_URL = os.environ.get("UPSTREAM_URL", "http://127.0.0.1:8080/mcp")
UPSTREAM_MODE = os.environ.get("UPSTREAM_MODE", "legacy")
CACHE_SECONDS = float(os.environ.get("UPSTREAM_CACHE_SECONDS", "30"))
TIMEOUT = float(os.environ.get("UPSTREAM_TIMEOUT", "300"))
SKILLS_DIR = Path(os.environ.get("SKILLS_DIR", "/skills"))
HOST = os.environ.get("MCP_HOST", "0.0.0.0")
PORT = int(os.environ.get("MCP_PORT", "8081"))
PATH = os.environ.get("MCP_PATH", "/mcp")
TOKENS_FILE = os.environ.get("MCP_TOKENS_FILE", "")
ALLOWED_HOSTS = [h.strip() for h in os.environ.get("MCP_ALLOWED_HOSTS", "").split(",") if h.strip()]
IMAGE_FORMAT = os.environ.get("IMAGE_FORMAT", "").upper()
IMAGE_QUALITY = int(os.environ.get("IMAGE_QUALITY", "85"))
LOG_CALLS = os.environ.get("LOG_CALLS", "") == "1"


class BearerGate:
    """ASGI middleware: 401 unless the request carries a token from TOKENS_FILE."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http" and scope["path"] != "/healthz":
            import hmac

            tokens = [t.strip().encode() for t in Path(TOKENS_FILE).read_text().splitlines() if t.strip()]
            got = dict(scope["headers"]).get(b"authorization", b"")
            if not any(hmac.compare_digest(got, b"Bearer " + t) for t in tokens):
                headers = [(b"www-authenticate", b"Bearer")]
                await send({"type": "http.response.start", "status": 401, "headers": headers})
                await send({"type": "http.response.body", "body": b""})
                return
        await self.app(scope, receive, send)


def shrink_images():
    import base64
    import io

    from fastmcp.server.middleware import Middleware
    from PIL import Image

    class ShrinkImages(Middleware):
        async def on_call_tool(self, context, call_next):
            result = await call_next(context)
            for i, item in enumerate(result.content):
                if getattr(item, "type", None) != "image":
                    continue
                out = io.BytesIO()
                image = Image.open(io.BytesIO(base64.b64decode(item.data))).convert("RGB")
                image.save(out, IMAGE_FORMAT, quality=IMAGE_QUALITY)
                mime = "mime_type" if "mime_type" in type(item).model_fields else "mimeType"
                data = base64.b64encode(out.getvalue()).decode()
                result.content[i] = item.model_copy(update={"data": data, mime: f"image/{IMAGE_FORMAT.lower()}"})
            return result

    return ShrinkImages()


def log_calls():
    import json
    import time

    from fastmcp.server.middleware import Middleware

    class LogCalls(Middleware):
        async def on_call_tool(self, context, call_next):
            start, outcome = time.time(), "error"
            try:
                result = await call_next(context)
                outcome = "tool error" if getattr(result, "is_error", False) else "ok"
                return result
            finally:
                line = {
                    "time": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(start)),
                    "tool": context.message.name,
                    "args": context.message.arguments or {},
                    "outcome": outcome,
                    "ms": round((time.time() - start) * 1000),
                }
                print(json.dumps(line, default=str), file=sys.stderr, flush=True)

    return LogCalls()


def build():
    from fastmcp import FastMCP
    from fastmcp.server.providers.proxy import ProxyClient, ProxyMetadataMiddleware, ProxyProvider
    from fastmcp.skills.provider import SkillsDirectoryProvider

    from jobs import add_tools

    def upstream() -> ProxyClient:
        client = ProxyClient(
            UPSTREAM_URL,
            forward_incoming_headers=False,
            mode=UPSTREAM_MODE,
            timeout=TIMEOUT,
        )
        if IMAGE_FORMAT:  # let the full-size image in; shrink_images() makes it small before it leaves
            client.transport.max_sse_event_size = 32 * 1024 * 1024
        return client

    proxy = ProxyProvider(upstream, cache_ttl=CACHE_SECONDS)
    mcp = FastMCP(name=NAME)
    add_tools(mcp)  # shell commands as jobs, served here and not by the upstream
    mcp.add_provider(proxy)
    mcp.add_provider(SkillsDirectoryProvider(SKILLS_DIR))
    # Forwards the upstream's server instructions (they reach the portal and,
    # through it, the client's connector notes).
    mcp.add_middleware(ProxyMetadataMiddleware(proxy))
    if LOG_CALLS:
        mcp.add_middleware(log_calls())
    if IMAGE_FORMAT:
        mcp.add_middleware(shrink_images())

    from starlette.responses import JSONResponse

    @mcp.custom_route("/healthz", methods=["GET"])
    async def healthz(request):  # liveness of the wrapper itself, not of the upstream
        return JSONResponse({"ok": True, "name": NAME})

    return mcp


async def describe() -> None:
    from fastmcp import Client

    async with Client(build()) as c:
        tools = await c.list_tools()
        prompts = await c.list_prompts()
        print("tools", len(tools), sorted(t.name for t in tools))
        print("prompts", sorted(p.name for p in prompts))
        print("instructions", (c.initialize_result.instructions or "")[:200] if c.initialize_result else None)


def main() -> None:
    if "--check" in sys.argv:
        import asyncio

        asyncio.run(describe())
        return
    options = {}
    if ALLOWED_HOSTS:
        options |= {"host_origin_protection": True, "allowed_hosts": ALLOWED_HOSTS}
    if TOKENS_FILE:
        from starlette.middleware import Middleware

        options["middleware"] = [Middleware(BearerGate)]
    build().run(
        transport="http", host=HOST, port=PORT, path=PATH, stateless_http=True, show_banner=False, **options
    )


if __name__ == "__main__":
    main()
