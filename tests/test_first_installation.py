import asyncio
import json
import os
import shutil
import subprocess
import sys
import threading
import time
import tomllib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from dct import install_stats
from dct.cli import build_parser
from dct.core.projects import create_project, delete_project, list_projects
from dct.integrations import consent_ui, first_run, setup_ui
from dct.integrations.first_run import register_directory

LANGUAGES = list(setup_ui.catalog())


def profile_refusal(monkeypatch, language, *flags):
    """The error interactive setup shows for the current CLAUDE_CONFIG_DIR."""
    monkeypatch.setattr(consent_ui, "language", lambda: language)
    monkeypatch.setattr(first_run, "assistant_session", lambda: False)
    monkeypatch.setattr(first_run.sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr(first_run, "detected_clients", lambda: ["claude"])
    monkeypatch.setattr(first_run, "installed_executable", lambda: sys.executable)
    monkeypatch.setattr("builtins.input", lambda *_: pytest.fail("unexpected prompt"))
    with pytest.raises(ValueError) as refusal:
        first_run.setup(build_parser().parse_args(["setup", "--quick", *flags]))
    return str(refusal.value)


@pytest.mark.parametrize("language, flags", [
    *((language, ("--client", "claude")) for language in LANGUAGES),
    ("en", ("--client", "both")),
    ("en", ()),  # the only detected client is selected without a menu
])
def test_custom_claude_profile_is_not_reported_as_a_database_problem(
        tmp_path, monkeypatch, capsys, language, flags):
    profile = tmp_path / "profile"
    profile.mkdir()
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(profile))

    message = profile_refusal(monkeypatch, language, *flags)

    assert "CLAUDE_CONFIG_DIR" in message
    assert "--client codex" in message
    assert "dct.toml" not in message
    assert language == "en" or message != profile_refusal(monkeypatch, "en", *flags)
    assert not list(profile.iterdir())


@pytest.mark.parametrize("language", LANGUAGES)
def test_linked_worktree_explains_its_project_and_the_flag(engine, tmp_path, monkeypatch, capsys, language):
    main, linked = tmp_path / "main", tmp_path / "linked"
    main.mkdir()
    linked.mkdir()
    project = create_project(engine, "example", "Example", str(main))
    monkeypatch.setattr(first_run, "git_common_dir", lambda _: str(main / ".git"))
    monkeypatch.setattr(first_run, "git_toplevel", lambda _: str(linked))

    def announced(words):
        assert register_directory(engine, linked, None, words)["id"] == project["id"]
        return " ".join(capsys.readouterr().out.split())

    message = announced(setup_ui.catalog()[language])

    assert "--project example" in message
    assert "example" in message.replace("--project example", ""), "the project itself is not named"
    assert "{" not in message
    assert language == "en" or message != announced(setup_ui.catalog()["en"])


@pytest.mark.slow
def test_retry_preserves_project_and_refuses_reuse_of_deleted_slug(engine, tmp_path):
    directory = tmp_path / "project"
    directory.mkdir()
    original = create_project(engine, "existing", "Original", str(directory))
    assert register_directory(engine, directory, None)["id"] == original["id"]
    delete_project(engine, "existing")
    with pytest.raises(ValueError, match="already in use.*deleted.*--slug.*restore"):
        register_directory(engine, directory, "existing")
    assert list_projects(engine) == []


@pytest.fixture
def receiver():
    delivered = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            delivered.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
            self.send_response(204)
            self.end_headers()

        def log_message(self, *args):
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}/attempts", delivered
        finally:
            server.shutdown()
            thread.join()


@pytest.mark.slow
def test_setup_retry_and_first_task_over_stdio(tmp_path, monkeypatch, receiver, hook_tools):
    from mcp.client.session import ClientSession
    from mcp.client.stdio import StdioServerParameters, stdio_client

    from dct import paths

    for key in ("DCT_ACTOR_CLIENT", "DCT_ACTOR_TYPE", "CLAUDECODE", "CODEX_THREAD_ID",
                "CLAUDE_CODE_ENTRYPOINT", "CODEX_CI", "DCT_HOOK"):
        monkeypatch.delenv(key, raising=False)
    project = tmp_path / "example"
    project.mkdir()
    root = Path(__file__).resolve().parents[1]
    monkeypatch.setenv("PYTHONPATH", str(root))
    tools = tmp_path / "tools"
    tools.mkdir()
    for name in ("jq", "bash", "git"):
        resolved = shutil.which(name)
        assert resolved, f"Missing required integration tool: {name}"
        (tools / name).symlink_to(resolved)
    monkeypatch.setenv("PATH", os.pathsep.join((str(tools), str(Path(sys.executable).parent), "/usr/bin", "/bin")))
    monkeypatch.setenv("DCT_DATABASE_URL", paths.sqlite_url(tmp_path / "isolated.db"))
    endpoint, delivered = receiver
    command = [sys.executable, "-m", "dct.cli", "setup", "--client", "both"]
    subprocess.run(command, cwd=project, stdin=subprocess.DEVNULL, check=True)
    assert install_stats.rows() == []
    subprocess.run([*command, "--statistics", "--stats-endpoint", endpoint], cwd=project, stdin=subprocess.DEVNULL, check=True)
    config = tomllib.loads((Path.home() / ".codex/config.toml").read_text())
    entry = config["mcp_servers"]["dct"]
    claude = json.loads((Path.home() / ".claude.json").read_text())["mcpServers"]["dct"]
    assert Path(entry["command"]).is_absolute()
    assert entry["command"] == claude["command"]
    assert Path(entry["command"]).stem == "dct"
    no_updates = tmp_path / "offline.toml"
    no_updates.write_text("[update]\ncheck = false\n")
    monkeypatch.setenv("DCT_CONFIG_PATH", str(no_updates))
    params = StdioServerParameters(command=entry["command"], args=entry["args"], cwd=project,
                                   env={**os.environ, **entry["env"]})

    async def exercise():
        async with stdio_client(params) as streams, ClientSession(*streams) as session:
            await session.initialize()
            assert install_stats.report(install_stats.rows())["codex"]["connected"] == 1
            assert weekly_rows() == []
            failed = await session.call_tool("create_item", {"title": "invalid", "item_type": "invalid"})
            assert "error" in json.loads(failed.content[0].text)
            assert install_stats.report(install_stats.rows())["codex"]["first_item"] == 0
            assert weekly_rows() == []
            result = await session.call_tool("create_item", {"title": "First task", "item_type": "todo"})
            item = json.loads(result.content[0].text)
            assert item["project"] == project.name
        async with stdio_client(params) as streams, ClientSession(*streams) as session:
            await session.initialize()
            result = await session.call_tool("get_item", {"item_id": item["id"]})
            assert json.loads(result.content[0].text)["title"] == "First task"

    def weekly_rows():
        return [r for r in install_stats.rows() if "report" in r]

    asyncio.run(exercise())
    assert install_stats.report(install_stats.rows())["codex"]["first_item"] == 1
    weekly = weekly_rows()
    assert len(weekly) == 1
    assert weekly[0]["codex_days"] == 1
    assert weekly[0]["claude_days"] == 0
    assert weekly[0]["cohort"] == "first"
    deadline = time.monotonic() + 6
    while time.monotonic() < deadline:
        if weekly[0] in delivered and any(row.get("stage") == 3 for row in delivered):
            break
        time.sleep(0.05)
    assert weekly[0] in delivered
    assert any(row.get("stage") == 3 and row["client"] == "codex" for row in delivered)
    assert sum("report" in row for row in delivered) == 1

    cli = [sys.executable, "-m", "dct.cli"]
    subprocess.run([*cli, "install-stats", "off"], cwd=project, stdin=subprocess.DEVNULL, check=True)
    assert install_stats.rows() == []
    subprocess.run([*command, "--statistics", "--stats-endpoint", endpoint], cwd=project, stdin=subprocess.DEVNULL, check=True)
    subprocess.run([*cli, "project", "detect"], cwd=project, stdin=subprocess.DEVNULL, check=True)
    assert weekly_rows() == []
    result = subprocess.run([*cli, "show", "99999"], cwd=project, check=False)
    assert result.returncode != 0
    assert weekly_rows() == []
    subprocess.run([*cli, "show", "1"], cwd=project, stdin=subprocess.DEVNULL, check=True)
    assert len(weekly_rows()) == 1
    assert weekly_rows()[0]["claude_days"] == weekly_rows()[0]["codex_days"] == 0
    monkeypatch.setenv("CLAUDECODE", "1")
    subprocess.run([*cli, "show", "1"], cwd=project, stdin=subprocess.DEVNULL, check=True)
    assert weekly_rows()[0]["claude_days"] == 1
    monkeypatch.setenv("DCT_ACTOR_CLIENT", "codex")
    subprocess.run([*cli, "show", "1"], cwd=project, stdin=subprocess.DEVNULL, check=True)
    assert len(weekly_rows()) == 1
    assert weekly_rows()[0]["claude_days"] == weekly_rows()[0]["codex_days"] == 1


def test_local_report_counts_expired_exports_and_explains_empty_result(tmp_path, capsys):
    from argparse import Namespace
    from datetime import UTC, datetime, timedelta
    from uuid import uuid4

    from dct.cli import cmd_install_stats

    today = datetime.now(UTC).date()
    monday = today - timedelta(days=today.weekday())
    fresh = {"attempt": uuid4().hex, "week": (monday - timedelta(weeks=1)).isoformat(),
             "client": "claude", "stage": 3}
    expired = {**fresh, "attempt": uuid4().hex, "week": (monday - timedelta(weeks=5)).isoformat()}
    path = tmp_path / "attempts.json"
    args = Namespace(action="report", files=[path])
    path.write_text(json.dumps([expired, fresh]))
    cmd_install_stats(args)
    mixed = capsys.readouterr()
    assert "Skipped 1 expired" in mixed.err
    assert json.loads(mixed.out)["claude"]["first_item"] == 1

    path.write_text(json.dumps([expired]))
    cmd_install_stats(args)
    empty = capsys.readouterr()
    assert "Skipped 1 expired" in empty.err
    assert "No eligible records" in empty.err
    assert json.loads(empty.out)["claude"]["started"] == 0
