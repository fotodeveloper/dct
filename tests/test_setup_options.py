import json
import os
import shutil
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest
from conftest import git, make_git_repo

from dct import paths
from dct.cli import build_parser
from dct.config import load_config
from dct.integrations import first_run, stats_consent


@pytest.fixture
def interactive(monkeypatch):
    monkeypatch.setattr(first_run.sys.stdin, "isatty", lambda: True)
    monkeypatch.delenv("DCT_DATABASE_URL", raising=False)

    def answers(*values):
        replies = iter(values)
        monkeypatch.setattr("builtins.input", lambda _: next(replies))

    return answers


def test_quick_reuses_config_and_advanced_updates_only_legacy_url(interactive, monkeypatch, tmp_path):
    monkeypatch.delenv("DCT_CONFIG_PATH", raising=False)
    legacy = paths.legacy_dir() / "dct.toml"
    legacy.parent.mkdir(parents=True, exist_ok=True)
    old_file = tmp_path / "old.sqlite"
    new_file = tmp_path / "nested" / "new.sqlite"
    old_url = paths.sqlite_url(old_file)
    old = (f'custom = "{old_url}"\r\n[database]\r\nurl = "{old_url}" # database\r\n'
           '[private]\r\nsetting = "owner"\r\n').encode()
    legacy.write_bytes(old)
    permissions = legacy.stat().st_mode & 0o777
    first_run._configure_database(False)
    assert legacy.read_bytes() == old
    interactive("sqlite", str(new_file))
    first_run._configure_database(True)
    expected = old.replace(f'url = "{old_url}"'.encode(), f'url = "{paths.sqlite_url(new_file)}"'.encode())
    assert legacy.read_bytes() == expected
    assert legacy.stat().st_mode & 0o777 == permissions
    assert load_config().database_url == paths.sqlite_url(new_file)
    assert new_file.exists()
    assert not (paths.config_dir() / "dct.toml").exists()


def test_postgres_env_override_does_not_prompt_or_disclose_password(interactive, monkeypatch, capsys, tmp_path):
    config = tmp_path / "config.toml"
    config.write_text('[private]\nsetting = "owner"\n')
    before = config.read_bytes()
    monkeypatch.setenv("DCT_CONFIG_PATH", str(config))
    monkeypatch.setenv("DCT_DATABASE_URL", "postgresql://dbuser:private-value@localhost/example?token=hidden-value")
    interactive()
    first_run._configure_database(True)
    message = capsys.readouterr().out
    assert "DCT_DATABASE_URL" in message and "PostgreSQL" in message
    assert not any(secret in message for secret in ("dbuser", "private-value", "hidden-value"))
    assert config.read_bytes() == before


def test_failed_postgres_probe_keeps_config_and_redacts_driver_error(interactive, monkeypatch, capsys, tmp_path):
    config = tmp_path / "private.toml"
    fd = os.open(config, os.O_CREAT | os.O_WRONLY, 0o600)
    with os.fdopen(fd, "w") as stream:
        stream.write('[private]\nvalue = "keep"\n')
    before = config.read_bytes()
    monkeypatch.setenv("DCT_CONFIG_PATH", str(config))
    interactive("postgresql")
    monkeypatch.setattr(first_run.getpass, "getpass", lambda prompt: "postgresql://dbuser:secret@example.invalid/dev")

    def fail(url):
        assert url.startswith("postgresql+psycopg://")
        raise OSError("connection failed with secret")

    monkeypatch.setattr(first_run, "get_engine", fail)
    with pytest.raises(ValueError, match="Database connection failed") as failure:
        first_run._configure_database(True)
    assert "secret" not in str(failure.value) + capsys.readouterr().out
    assert config.read_bytes() == before


def test_consent_prompt_preview_precedes_enable_and_rejects_implicit_endpoint(interactive, monkeypatch, capsys):
    monkeypatch.setattr(stats_consent.consent_ui, "language", lambda: "en")
    endpoint = "http://127.0.0.1:8765/attempts"
    monkeypatch.setattr(stats_consent, "human_terminal", lambda: True)
    started = []
    monkeypatch.setattr(first_run.install_stats, "begin", lambda *args, **kwargs: started.append(args) or True)
    interactive("d", "n")
    first_run._configure_statistics(None, endpoint, ("claude",))
    assert started == []
    preview = " ".join(capsys.readouterr().out.split())
    for field in (endpoint, "active days", "30 days", "IP", "dct install-stats off"):
        assert field in preview
    interactive("yes")
    stats_consent.terminal_consent(endpoint)
    assert started == [((), endpoint)]
    monkeypatch.setattr(stats_consent, "human_terminal", lambda: False)
    with pytest.raises(ValueError, match="opt in"):
        first_run._configure_statistics(None, endpoint, ("claude",))


def test_noninteractive_repair_preserves_opt_in_and_explicit_off_clears_it(monkeypatch):
    monkeypatch.setattr(first_run.sys.stdin, "isatty", lambda: False)
    monkeypatch.setattr(stats_consent, "human_terminal", lambda: False)
    stats = first_run.install_stats
    monkeypatch.setattr(stats, "_launch_sender", lambda: None)
    stats.begin(["codex"], "https://private.example/attempts")
    before = stats.consent_snapshot(), stats.rows()
    assert before[0][0] == "enabled" and before[0][2] == "https://private.example/attempts"
    assert len(before[1]) == 1 and before[1][0]["client"] == "codex"
    first_run._configure_statistics(None, None, ("codex",))
    assert (stats.consent_snapshot(), stats.rows()) == before
    first_run._configure_statistics(False, None, ("codex",))
    assert stats.consent_status() == "declined" and not stats.rows()


def test_new_setup_flags_keep_consent_separate_from_client_and_mode():
    default = build_parser().parse_args(["setup", "--client", "both"])
    assert default.statistics is None and default.advanced is None
    options = build_parser().parse_args(["setup", "--advanced", "--no-statistics", "--client", "codex"])
    assert options.statistics is False and options.advanced and options.client == "codex"


@pytest.mark.slow
@pytest.mark.parametrize("claude_state", ["healthy", "disabled", "malformed"])
def test_both_clients_are_attempted_and_missing_jq_is_reported_separately(tmp_path, claude_state):
    home = tmp_path / "home"
    home.mkdir()
    project = tmp_path / "project"
    project.mkdir()
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for tool in ("git", "bash"):
        (bin_dir / tool).symlink_to(shutil.which(tool))
    claude = home / ".claude.json"
    if claude_state == "malformed":
        claude.write_text("{")
    elif claude_state == "disabled":
        claude.write_text(json.dumps({"mcpServers": {"dct": {"enabled": False, "command": sys.executable}}}))

    env = {**os.environ, "HOME": str(home), "PATH": str(bin_dir), "CODEX_HOME": str(home / ".codex"),
           "DCT_DATABASE_URL": paths.sqlite_url(tmp_path / "db.sqlite"),
           "DCT_CONFIG_PATH": str(home / "dct.toml"),
           "PYTHONPATH": str(Path(__file__).resolve().parents[1])}
    for key in ("DCT_ACTOR_TYPE", "DCT_ACTOR_CLIENT", "CLAUDECODE", "CODEX_THREAD_ID",
                "CLAUDE_CODE_ENTRYPOINT", "CODEX_CI", "DCT_HOOK"):
        env.pop(key, None)
    result = subprocess.run([sys.executable, "-m", "dct.cli", "setup", "--client", "both", "--quick"],
                            cwd=project, env=env, text=True, capture_output=True, check=False)
    assert result.returncode == 1, result
    assert (home / ".codex" / "config.toml").is_file(), result
    assert "codex: MCP and skills installed" in result.stdout
    assert "Missing: jq" in result.stdout and "dct doctor --client codex" in result.stdout
    assert "codex (hooks)" in result.stderr
    if claude_state == "healthy":
        assert "claude: MCP and skills installed" in result.stdout
        assert "claude (hooks)" in result.stderr and "dct doctor --client claude" in result.stdout
        assert result.stdout.count("Missing: jq") >= 2
    else:
        assert "claude: MCP and skills installed" not in result.stdout
        assert "claude: installed" not in result.stdout
        # Claude itself is incomplete, not only its hooks (the healthy case).
        assert "dct doctor (claude, codex (hooks))" in result.stderr
        if claude_state == "malformed":
            assert "claude: Client setup incomplete" in result.stderr
            assert claude.read_text() == "{"
        else:
            assert "claude: DCT MCP disabled" in result.stdout


@pytest.mark.skipif(os.name != "posix", reason="POSIX file permissions")
def test_new_postgres_config_uses_private_file_and_adds_database_section(interactive, monkeypatch, tmp_path):
    path = tmp_path / "config.toml"
    monkeypatch.setenv("DCT_CONFIG_PATH", str(path))
    monkeypatch.setattr(first_run.getpass, "getpass", lambda _: "postgresql://user:private@example.invalid/db")
    monkeypatch.setattr(first_run, "get_engine", lambda _: first_run.sa.create_engine("sqlite://"))
    interactive("postgresql")
    first_run._configure_database(True)
    assert path.stat().st_mode & 0o777 == 0o600
    assert tomllib.loads(path.read_text())["database"]["url"] == "postgresql+psycopg://user:private@example.invalid/db"


@pytest.mark.skipif(os.name != "posix", reason="POSIX file permissions")
def test_postgres_credentials_cannot_be_saved_in_readable_file(interactive, monkeypatch, tmp_path):
    path = tmp_path / "config.toml"
    mask = os.umask(0)
    try:
        with os.fdopen(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o644), "w") as stream:
            stream.write('unrelated = true\n')
    finally:
        os.umask(mask)
    monkeypatch.setenv("DCT_CONFIG_PATH", str(path))
    monkeypatch.setattr(first_run.getpass, "getpass", lambda _: "postgresql://user:private@example.invalid/db")
    monkeypatch.setattr(first_run, "get_engine", lambda _: pytest.fail("unsafe destination must fail before probe"))
    interactive("postgresql")
    with pytest.raises(ValueError, match="only to your account"):
        first_run._configure_database(True)
    assert path.read_text() == "unrelated = true\n"
    assert path.stat().st_mode & 0o777 == 0o644


def test_concurrent_config_edit_survives_database_probe(interactive, monkeypatch, tmp_path):
    path = tmp_path / "dct.toml"
    path.write_text("unrelated = true\n")
    monkeypatch.setenv("DCT_CONFIG_PATH", str(path))

    def probe(url):
        path.write_text("unrelated = false\n")
        return first_run.sa.create_engine(url)

    monkeypatch.setattr(first_run, "get_engine", probe)
    interactive("sqlite", str(tmp_path / "db.sqlite"))
    with pytest.raises(ValueError, match="changed during setup"):
        first_run._configure_database(True)
    assert path.read_text() == "unrelated = false\n"


@pytest.mark.parametrize("detected", [(), ("claude",), ("codex",), ("claude", "codex")])
def test_unattended_client_selection_requires_one_detected_client(monkeypatch, detected):
    monkeypatch.setattr(first_run.sys.stdin, "isatty", lambda: False)
    monkeypatch.setattr(first_run.shutil, "which", lambda name: name in detected)
    if len(detected) == 1:
        assert tuple(first_run.select_clients(None)) == detected
    else:
        with pytest.raises(ValueError, match="--client"):
            first_run.select_clients(None)
    assert first_run.select_clients("both") == ("claude", "codex")


def test_interactive_client_selection_retries_unknown_answer(monkeypatch):
    monkeypatch.setattr(first_run.sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr(first_run.shutil, "which", lambda name: True)
    monkeypatch.setattr(stats_consent.consent_ui, "language", lambda: "en")
    answers = iter(["invalid", "2"])
    monkeypatch.setattr("builtins.input", lambda _: next(answers))
    assert first_run.select_clients(None) == ("codex",)


@pytest.mark.slow
def test_linked_worktree_reuses_main_registration_without_duplicate(engine, tmp_path):
    from dct.core.projects import list_projects

    main = Path(make_git_repo(tmp_path / "main"))
    linked = (tmp_path / "linked").resolve()
    git(main, "worktree", "add", "-q", "--detach", str(linked))
    with pytest.raises(ValueError, match="main checkout"):
        first_run.register_directory(engine, linked, None)
    assert list_projects(engine) == []
    project = first_run.register_directory(engine, main, "example")
    assert first_run.register_directory(engine, linked, None)["id"] == project["id"]
    assert len(list_projects(engine)) == 1


@pytest.mark.parametrize("client", ["both", "claude", None])
def test_custom_claude_home_refused_before_any_setup_write(tmp_path, monkeypatch, client):
    monkeypatch.setattr(first_run, "assistant_session", lambda: False)
    alt = tmp_path / "alternative"
    alt.mkdir()
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(alt))
    monkeypatch.setattr(first_run.shutil, "which", lambda *_: None)
    monkeypatch.setattr(first_run, "installed_executable", lambda: sys.executable)
    monkeypatch.setattr(first_run, "_configure_statistics", lambda *_: pytest.fail("profile change"))
    args = build_parser().parse_args(["setup", "--quick"] + (["--client", client] if client else []))
    with pytest.raises(ValueError, match="CLAUDE_CONFIG_DIR"):
        first_run.setup(args)
    assert not list(alt.iterdir())


@pytest.mark.parametrize("url", ["postgresql://test:a@private-part@host/example",
                                 "postgresql+psycopg://test:a/private-part@db/app",
                                 "postgresql://test:a@private-part:5432@db/app"])
def test_ambiguous_postgres_authority_never_discloses_password_fragments(url):
    message = first_run._database_summary(url)
    assert "private-part" not in message and "encode" in message.lower()


@pytest.mark.parametrize("invalid", [{}, ["group"], [{"hooks": {}}], [{"hooks": [None]}]])
def test_invalid_claude_group_does_not_change_settings(tmp_path, invalid):
    from dct.integrations.claude import wire_hooks_into_settings

    settings = tmp_path / "settings.json"
    initial = json.dumps({"hooks": {"PreToolUse": invalid}})
    settings.write_text(initial)
    with pytest.raises(ValueError, match="PreToolUse"):
        wire_hooks_into_settings(settings)
    assert settings.read_text() == initial


def test_claude_requires_public_dct_for_hooks(monkeypatch):
    from dct.integrations.claude import ClaudeIntegration

    monkeypatch.setattr(shutil, "which", lambda name, **kwargs: None if name == "dct" else "/bin/tool")
    row = next(r for r in ClaudeIntegration().doctor() if r["check"] == "hook_dependencies")
    assert row["status"] == "error" and "dct" in row["message"] and "PATH" in row["message"]
