"""Run against the non-editable wheel inside a fresh virtual environment."""

import asyncio
import json
import os
import shutil
import subprocess
import sys
import tempfile
import tomllib
from importlib.metadata import version
from pathlib import Path

from mcp.client.session import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client


async def call(entry, project, name, args):
    params = StdioServerParameters(command=entry["command"], args=entry["args"], cwd=project,
                                   env={**os.environ, **entry.get("env", {})})
    async with stdio_client(params) as streams, ClientSession(*streams) as session:
        await session.initialize()
        result = await session.call_tool(name, args)
        assert not result.is_error, result
        data = json.loads(result.content[0].text)
        assert "error" not in data, data
        return data


async def exercise(home):
    from dct import paths
    from dct.integrations.base import installed_executable

    # Windows known folders may ignore HOME. Never configure a developer's real clients.
    if not paths.config_dir().is_relative_to(home) and os.environ.get("RUNNER_ENVIRONMENT") != "github-hosted":
        raise RuntimeError("The test requires an isolated client home or a disposable hosted runner.")
    command = installed_executable()
    assert command and Path(command).is_relative_to(sys.prefix), command
    if os.name == "nt":
        assert Path(command).name.lower() == "dct.exe"
    project = home / "demo"
    project.mkdir()
    os.environ["DCT_DATABASE_URL"] = paths.sqlite_url(home / "test.sqlite")
    os.environ["DCT_CONFIG_PATH"] = str(home / "test.toml")
    (home / "test.toml").write_text("[update]\ncheck = false\n", encoding="utf-8")
    os.environ["DCT_STATS_DIR"] = str(home / "stats")

    def run(*args):
        return subprocess.run([command, *args], cwd=project, check=True, timeout=90,
                              stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                              text=True, encoding="utf-8").stdout

    assert version("dctracker") in run("--version")
    assert run("setup", "--check-runtime").strip() == "DCT setup runtime ready"
    configs = (home / ".claude.json", home / ".codex/config.toml")
    run("setup", "--quick", "--client", "both", "--no-statistics")
    before = [f.read_bytes() for f in configs]
    run("setup", "--quick", "--client", "both")
    assert before == [f.read_bytes() for f in configs]
    claude = json.loads(before[0])["mcpServers"]["dct"]
    codex = tomllib.loads(before[1].decode())["mcp_servers"]["dct"]
    for entry, client in ((claude, "claude"), (codex, "codex")):
        assert Path(entry["command"]) == Path(command) and entry["args"] == ["server"]
        assert json.loads(run("doctor", "--client", client, "--json"))["ok"]
    for location in (".claude", ".agents"):
        assert (home / location / "skills/triage/SKILL.md").is_file()
    assert json.loads(run("install-stats", "export")) == []
    item = await call(codex, project, "create_item", {"title": "Wheel test", "item_type": "todo"})
    found = await call(claude, project, "get_item", {"item_id": item["id"]})
    assert found["id"] == item["id"] and found["title"] == "Wheel test" and item["project"] == project.name
    print(f"PASS {sys.platform} {version('dctracker')} / {Path(command).name} / two registrations, "
          "retry, diagnostics and cross-client MCP round trip")


if __name__ == "__main__":
    if sys.prefix == sys.base_prefix or not sys.flags.isolated or not __debug__:
        raise SystemExit("Run with a fresh virtual environment's python -I and assertions enabled.")
    with tempfile.TemporaryDirectory(prefix="DCT wheel ") as work:
        root = Path(work).resolve()
        os.environ.update(HOME=str(root), USERPROFILE=str(root), CODEX_HOME=str(root / ".codex"),
                          LOCALAPPDATA=str(root / "Local"), APPDATA=str(root / "Roaming"),
                          DCT_DATA_DIR=str(root / "data"), DCT_NONINTERACTIVE="1", PYTHONUTF8="1")
        for key in ("XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_STATE_HOME", "CLAUDE_CONFIG_DIR",
                    "DCT_STATS_PILOT_ENDPOINT", "PYTHONPATH", "PYTHONHOME"):
            os.environ.pop(key, None)
        if shutil.which("claude"):
            raise SystemExit("Use a clean PATH. The test only uses the offline Claude registration fallback.")
        for tool in ("git", "bash", "jq", "dct"):
            if not shutil.which(tool):
                raise SystemExit(f"Test dependency missing from PATH: {tool}")
        asyncio.run(exercise(root))
