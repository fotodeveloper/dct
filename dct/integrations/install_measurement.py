"""Measure completed DCT operations in an identified client session."""

import asyncio
import json
import re

from dct import install_stats
from dct.core.provenance import from_environment

_CLIENT_NAMES = {"claude-code": "claude", "claude code": "claude", "claude": "claude",
                 "codex": "codex", "codex-mcp-client": "codex"}
_FAILURE_ROW = re.compile(r'^\s*\{\s*"(?:error|deleted)"\s*:')


def client_name(name):
    return _CLIENT_NAMES.get(name.lower()) if isinstance(name, str) else None


def _successful(result):
    if not isinstance(result, dict) or result.get("isError") or result.get("resultType", "complete") != "complete":
        return False
    # DCT's domain refusals are ordinary MCP text results with a JSON error row.
    for part in result.get("content", ()):
        value = part.get("text")
        if isinstance(value, str) and _FAILURE_ROW.match(value):
            try:
                row = json.loads(value)
            except ValueError:
                continue
            if "error" in row or row.get("deleted") is False:
                return False
    return True


def installation_middleware():
    client = client_name(from_environment("mcp").actor_client)
    attempt = None
    connected = False
    milestones = asyncio.Lock()

    async def measure(ctx, call_next):
        nonlocal client, attempt, connected
        result = await call_next(ctx)
        if not client and ctx.method == "initialize" and isinstance(ctx.params, dict):
            info = ctx.params.get("clientInfo")
            if isinstance(info, dict):
                client = client_name(info.get("name"))
        if not client or ctx.method not in ("initialize", "tools/list", "tools/call"):
            return result
        tracked = ctx.method == "tools/call" and _successful(result)
        created = tracked and ctx.params.get("name") == "create_item"
        # Concurrent first requests can interleave while SQLite waits for a
        # writer. Commit the connection milestone before the first item.
        if not connected or (created and attempt):
            async with milestones:
                if not connected:
                    attempt = await asyncio.to_thread(install_stats.current, client)
                    if attempt:
                        await asyncio.to_thread(install_stats.reached, attempt, 2)
                    connected = True
                if created and attempt:
                    await asyncio.to_thread(install_stats.reached, attempt, 3)
                    attempt = None
        if tracked:
            await asyncio.to_thread(install_stats.activity, client)
        return result

    return measure
