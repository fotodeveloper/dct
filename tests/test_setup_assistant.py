import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from dct import cli, install_stats, paths
from dct.integrations import first_run

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def clean(monkeypatch, tmp_path):
    monkeypatch.setattr(first_run.consent_ui, "language", lambda: "en")
    for flag in ("DCT_ACTOR_TYPE", "DCT_ACTOR_CLIENT", "CLAUDECODE", "CODEX_THREAD_ID",
                 "CLAUDE_CODE_ENTRYPOINT", "CODEX_CI", "DCT_HOOK", "DCT_DATABASE_URL",
                 "CI", "GITHUB_ACTIONS", "DCT_NONINTERACTIVE"):
        monkeypatch.delenv(flag, raising=False)
    monkeypatch.setenv("DCT_STATS_DIR", str(tmp_path / "stats"))
    monkeypatch.setenv("DCT_CONFIG_PATH", str(tmp_path / "dct.toml"))
    monkeypatch.setenv("DCT_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setattr("builtins.input", lambda *_: pytest.fail("unexpected prompt"))


@pytest.mark.parametrize("tty,flag,options", [
    (True, None, ["--assistant"]), (False, None, []),
    (True, "CLAUDECODE", []), (True, "CODEX_THREAD_ID", []),
    (False, "CLAUDECODE", ["--advanced", "--client", "claude"]),
])
def test_discovery_does_not_apply_or_disclose(clean, tty, flag, options, monkeypatch, capsys):
    monkeypatch.setattr(sys.stdin, "isatty", lambda: tty)
    if flag:
        monkeypatch.setenv(flag, "1")
    monkeypatch.setenv("DCT_DATABASE_URL", "postgresql://user:secret@private.invalid/database")
    monkeypatch.setattr(first_run.shutil, "which", lambda name: "/bin/claude" if name == "claude" else None)
    monkeypatch.setattr(first_run, "bootstrap_engine", lambda: pytest.fail("opened project DB"))
    first_run.setup(cli.build_parser().parse_args(["setup", *options]))
    output = capsys.readouterr().out
    data = json.loads(output)
    assert data["status"] == "needs_input"
    assert data["detected_clients"] == ["claude"]
    assert data["database"]["backend"] == "postgresql"
    assert data["database"]["source"] == "environment"
    assert data["commands"]["quick"]["claude"] == ["dct", "setup", "--via-assistant", "--quick", "--client", "claude"]
    assert "secret" not in output and "private.invalid" not in output and "--statistics" not in output
    assert not paths.default_config_path().exists() and not install_stats._path().exists()


@pytest.mark.parametrize("flag", ["--statistics", "--no-statistics", "--stats-endpoint=https://example.com/attempts"])
def test_agent_cannot_decide_consent(clean, monkeypatch, flag):
    monkeypatch.setenv("DCT_ACTOR_TYPE", "agent")
    with pytest.raises(ValueError, match="consent"):
        first_run.setup(cli.build_parser().parse_args(["setup", "--quick", "--client", "both", flag]))
    assert not install_stats._path().exists()
    assert not paths.default_db_path().exists()


@pytest.mark.slow
def test_cli_plan_with_no_tty_is_json_and_no_setup(clean, tmp_path):
    env = dict(os.environ, PYTHONPATH=str(ROOT))
    result = subprocess.run([sys.executable, "-m", "dct.cli", "setup"], cwd=tmp_path, env=env,
                            stdin=subprocess.DEVNULL, capture_output=True, text=True, check=True)
    data = json.loads(result.stdout)
    assert data["database"]["backend"] == "sqlite"
    assert data["commands"]["advanced"]["both"] == ["dct", "setup", "--via-assistant", "--advanced", "--client", "both"]
    assert not paths.default_db_path().exists()
    assert not install_stats._path().exists()


@pytest.mark.parametrize("language", ["en", "pl", "de", "fr", "es", "pt", "it", "uk", "ja", "ko", "zh"])
def test_agent_offers_localized_choices_without_consent_or_db_access(clean, language, monkeypatch):
    monkeypatch.setattr(first_run.consent_ui, "language", lambda: language)
    monkeypatch.setattr(first_run, "detected_clients", lambda: ["claude", "codex"])
    data = first_run._assistant_plan(cli.build_parser().parse_args(["setup", "--assistant"]))
    assert data["language"] == language
    words = first_run.setup_ui.catalog()[language]
    mode, clients = data["questions"]
    assert mode["prompt"] == words["mode"]
    assert clients["prompt"] == words["clients"]
    assert [o["value"] for o in mode["options"]] == ["quick", "advanced"]
    assert [o["value"] for o in clients["options"]] == ["claude", "codex", "both"]
    assert mode["options"][0]["description"] == words["quick_hint"]
    assert mode["options"][1]["description"] == words["advanced_hint"]
    assert not paths.default_db_path().exists() and not install_stats._path().exists()


def test_agent_plan_skips_explicit_answers_and_explains_environment(clean, monkeypatch):
    monkeypatch.setattr(first_run.consent_ui, "language", lambda: "pl")
    monkeypatch.setenv("DCT_DATABASE_URL", "postgresql://test:secret@private.invalid/example")
    plan = first_run._assistant_plan(cli.build_parser().parse_args(["setup", "--assistant", "--client", "codex"]))
    assert [item["field"] for item in plan["questions"]] == ["mode"]
    assert "secret" not in str(plan) and "private.invalid" not in str(plan)
    assert "DCT_DATABASE_URL" in plan["database"]["message"]
    plan = first_run._assistant_plan(cli.build_parser().parse_args(["setup", "--assistant", "--client", "codex", "--advanced"]))
    assert [o["flag"] for o in plan["questions"][0]["options"]] == ["--keep-database"]


def parse_advanced(*options, client="claude"):
    return cli.build_parser().parse_args(["setup", "--advanced", "--client", client, *options])


def skip_statistics(args):
    offer = first_run.assistant_offer((args.client,))
    assert offer is not None
    args.stats_answer = "skip"
    args.stats_review = offer.review
    return args


@pytest.mark.parametrize("language", ["en", "pl", "de", "fr", "es", "pt", "it", "uk", "ja", "ko", "zh"])
@pytest.mark.parametrize("client,marker", [("claude", "CLAUDECODE"), ("codex", "CODEX_THREAD_ID")])
def test_advanced_agent_stays_in_conversation_and_waits_for_database(clean, monkeypatch, capsys, language, client, marker):
    monkeypatch.setenv(marker, "1")
    monkeypatch.setattr(first_run.consent_ui, "language", lambda: language)
    monkeypatch.setattr(first_run, "_dialog_available", lambda: True)
    first_run.setup(parse_advanced(client=client))
    plan = json.loads(capsys.readouterr().out)
    assert plan["status"] == "needs_input" and plan["selected_client"] == client
    assert "personal_terminal_only" not in plan and "statistics" not in plan["next_steps"]
    question, = plan["questions"]
    assert question["prompt"] == first_run.setup_ui.catalog()[language]["backend"]
    assert question["field"] == "database"
    assert [o["value"] for o in question["options"]] == ["sqlite", "postgresql"]
    assert [o["flag"] for o in question["options"][0]["options"]] == ["--sqlite-default", "--sqlite-file"]
    assert [o["flag"] for o in question["options"][1]["options"]] == ["--pg-service", "--pg-database", "--pg-dialog"]
    assert not paths.default_db_path().exists() and not paths.default_config_path().exists()


@pytest.mark.slow
@pytest.mark.parametrize("flags", [("--sqlite-default",), ("--sqlite-file", "db dir/notes #1.sqlite")])
def test_agent_can_apply_sqlite_in_project_without_tty(clean, monkeypatch, tmp_path, flags, capsys):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("CLAUDECODE", "1")
    monkeypatch.setattr(sys.stdin, "isatty", lambda: False)
    monkeypatch.setattr(first_run, "installed_executable", lambda: "/bin/dct")
    configured = []
    monkeypatch.setattr(first_run, "_setup_client", lambda client, *args: configured.append(client))
    first_run.setup(skip_statistics(parse_advanced(*flags)))
    expected = paths.default_db_path() if len(flags) == 1 else tmp_path / flags[1]
    assert Path(paths.sqlite_database_path(first_run.load_config().database_url)) == expected.resolve()
    assert expected.is_file() and configured == ["claude"]
    assert not install_stats._path().exists()
    assert "needs_input" not in capsys.readouterr().out


@pytest.mark.parametrize("args", [
    ["--quick", "--sqlite-default"], ["--sqlite-default"], ["--advanced", "--sqlite-file", ""],
    ["--advanced", "--pg-service", "postgresql://user:secret@example.invalid/db"],
    ["--advanced", "--sqlite-file", "postgresql://user:secret@example.invalid/db"],
    ["--advanced", "--pg-service", "main?password=secret"],
])
def test_invalid_agent_database_flags_have_no_side_effects(clean, monkeypatch, args, capsys):
    monkeypatch.setenv("CLAUDECODE", "1")
    with pytest.raises(ValueError) as error:
        first_run.setup(skip_statistics(cli.build_parser().parse_args(["setup", "--client", "claude", *args])))
    assert "secret" not in str(error.value) + str(capsys.readouterr())
    assert not paths.default_config_path().exists() and not paths.default_db_path().exists()


def test_environment_blocks_switch_and_never_opens_dialog(clean, monkeypatch):
    monkeypatch.setenv("CLAUDECODE", "1")
    monkeypatch.setenv("DCT_DATABASE_URL", "postgresql://user:secret@example.invalid/db")
    monkeypatch.setattr(first_run, "_dialog_url", lambda *_: pytest.fail("unexpected dialog"))
    with pytest.raises(ValueError, match="DCT_DATABASE_URL") as error:
        first_run.setup(skip_statistics(parse_advanced("--pg-dialog")))
    assert "secret" not in str(error.value) and not paths.default_config_path().exists()
    plan = first_run._assistant_plan(parse_advanced())
    assert [o["flag"] for o in plan["questions"][0]["options"]] == ["--keep-database"]


def test_pg_service_uses_only_libpq_service_name(clean, monkeypatch):
    from sqlalchemy.dialects.postgresql.psycopg import PGDialect_psycopg

    monkeypatch.setattr(first_run, "setup_extras", lambda *_: ("pg",))
    args = parse_advanced("--pg-service", "team-db")
    change = first_run._selected_database(args, first_run.setup_ui.catalog()["en"])
    assert "postgresql+psycopg://?service=team-db" in change[2]
    assert PGDialect_psycopg().create_connect_args(first_run.sa.engine.make_url(change[3])) == ([], {"service": "team-db"})
    assert not paths.default_config_path().exists()


def test_agent_can_reuse_database_without_rewriting_config(clean, monkeypatch):
    path = paths.default_config_path()
    original = '[database]\nurl = "postgresql+psycopg://user:secret@example.invalid/db"\n'
    first_run.atomic_write(path, original)
    monkeypatch.setattr(first_run, "_dialog_url", lambda *_: pytest.fail("unexpected dialog"))
    plan = first_run._assistant_plan(parse_advanced())
    assert "secret" not in str(plan) and "example.invalid" not in str(plan)
    assert [o["value"] for o in plan["questions"][0]["options"]] == ["keep", "sqlite", "postgresql"]
    assert first_run._selected_database(parse_advanced("--keep-database"), first_run.setup_ui.catalog()["en"]) is None
    assert path.read_text() == original


def test_visible_dialog_keeps_url_out_of_arguments_output_and_errors(clean, monkeypatch, capsys):
    from types import SimpleNamespace
    words = first_run.setup_ui.catalog()["en"]
    raw = "postgresql://user:secret@example.invalid/demo"

    def run(command, **kw):
        assert "secret" not in str(command) + str(kw)
        assert "hidden answer" not in command[2] and kw["capture_output"]
        assert words["pg_visible"] in command[-1]
        return SimpleNamespace(returncode=0, stdout=raw + "\n")

    monkeypatch.setattr(first_run, "_dialog_available", lambda: True)
    monkeypatch.setattr(first_run.subprocess, "run", run)
    assert first_run._dialog_url(words) == raw.replace("postgresql:", "postgresql+psycopg:")
    assert "secret" not in str(capsys.readouterr())
    for status, value in [(1, raw), (0, "postgresql://user:secret@host:bad/db"), (0, "")]:
        response = SimpleNamespace(returncode=status, stdout=value)
        monkeypatch.setattr(first_run.subprocess, "run", lambda *a, result=response, **k: result)
        with pytest.raises(ValueError) as error:
            first_run._dialog_url(words)
        assert "secret" not in str(error.value) + str(capsys.readouterr())
    assert not paths.default_config_path().exists()


@pytest.mark.parametrize("client,marker", [("claude", "CLAUDECODE"), ("codex", "CODEX_THREAD_ID")])
def test_agent_private_postgres_failure_preserves_config(clean, monkeypatch, client, marker, capsys):
    monkeypatch.setenv(marker, "1")
    monkeypatch.setattr(first_run, "installed_executable", lambda: sys.executable)
    monkeypatch.setattr(first_run, "setup_extras", lambda *_: ("pg",))
    path = paths.default_config_path()
    first_run.atomic_write(path, "# original\n")
    secret = "postgresql+psycopg://user:secret@example.invalid/demo"
    seen = []

    def fail(url):
        seen.append(url)
        raise first_run.sa.exc.OperationalError(None, None, Exception(secret))

    monkeypatch.setattr(first_run, "_dialog_url", lambda *_: secret)
    monkeypatch.setattr(first_run, "get_engine", fail)
    with pytest.raises(ValueError, match="connection failed") as error:
        first_run.setup(skip_statistics(parse_advanced("--pg-dialog", client=client)))
    assert seen == [secret] and path.read_text() == "# original\n"
    assert "secret" not in str(error.value) + str(capsys.readouterr())
    assert not install_stats._path().exists()


def test_dialog_not_offered_elsewhere_or_opened_during_discovery(clean, monkeypatch, capsys):
    monkeypatch.setattr(first_run, "_dialog_available", lambda: False)
    assert "--pg-dialog" not in str(first_run._assistant_plan(parse_advanced()))
    monkeypatch.setattr(first_run, "_dialog_url", lambda *_: pytest.fail("unexpected dialog"))
    first_run.setup(parse_advanced("--assistant", "--pg-dialog", client="codex"))
    assert json.loads(capsys.readouterr().out)["questions"] == []
    assert not paths.default_config_path().exists()


@pytest.mark.parametrize("client", ["claude", "codex"])
def test_agent_uses_requested_postgres_parameters_without_reading_password(clean, monkeypatch, client):
    monkeypatch.setattr(first_run, "setup_extras", lambda *_: ("pg",))
    monkeypatch.setenv("PGPASSWORD", "private-password")
    monkeypatch.setattr(first_run.getpass, "getpass", lambda *_: pytest.fail("unexpected password prompt"))
    args = parse_advanced("--pg-database", "demo", "--pg-host", "localhost",
                          "--pg-user", "user", "--pg-port", "5433", client=client)
    change = first_run._selected_database(args, first_run.setup_ui.catalog()["en"])
    url = first_run.sa.engine.make_url(change[-1])
    assert (url.username, url.host, url.port, url.database) == ("user", "localhost", 5433, "demo")
    assert url.password is None and "private-password" not in change[2]
    assert not paths.default_config_path().exists()


@pytest.mark.parametrize("field,value", [
    ("--pg-host", "user:secret@host"), ("--pg-host", "host?password=secret"), ("--pg-user", "user:secret"),
    ("--pg-database", "host/db?password=secret"), ("--pg-database", "postgresql://user:secret@example.invalid/db"),
    ("--pg-port", "65536"), ("--pg-port", "0"), ("--pg-port", "secret"),
])
def test_agent_rejects_mixed_credentials_before_password_prompt(clean, field, value, monkeypatch):
    monkeypatch.setattr(first_run, "_dialog_value", lambda *_: pytest.fail("unexpected prompt"))
    flags = [] if field == "--pg-database" else ["--pg-database", "demo"]
    with pytest.raises(ValueError) as error:
        first_run._selected_database(parse_advanced(*flags, field, value, "--pg-prompt-password"),
                                     first_run.setup_ui.catalog()["en"])
    assert "secret" not in str(error.value)
    assert not paths.default_config_path().exists()


def test_mac_password_is_visible_only_in_dialog_and_encoded_once(clean, monkeypatch, capsys):
    words = first_run.setup_ui.catalog()["en"]

    def run(command, **kw):
        assert "hidden answer" not in command[2] and kw["capture_output"]
        assert words["pg_visible"] in command[-1] and words["pg_secret"] in command[-1]
        assert "secret:@%#/" not in str(command)
        return subprocess.CompletedProcess(command, 0, stdout="secret:@%#/\n")

    monkeypatch.setattr(first_run, "setup_extras", lambda *_: ("pg",))
    monkeypatch.setattr(first_run, "_dialog_available", lambda: True)
    monkeypatch.setattr(first_run.subprocess, "run", run)
    args = parse_advanced("--pg-database", "demo", "--pg-user", "tester", "--pg-prompt-password")
    change = first_run._selected_database(args, first_run.setup_ui.catalog()["en"])
    assert first_run.sa.engine.make_url(change[-1]).password == "secret:@%#/"
    assert "secret" not in str(capsys.readouterr())
    assert not paths.default_config_path().exists()


@pytest.mark.parametrize("agent", [True, False])
def test_no_gui_requires_user_terminal_for_password(clean, monkeypatch, agent):
    monkeypatch.setattr(first_run, "setup_extras", lambda *_: ("pg",))
    monkeypatch.setattr(first_run, "_dialog_available", lambda: False)
    monkeypatch.setattr(first_run, "human_terminal", lambda: not agent)
    monkeypatch.setattr(first_run.getpass, "getpass", lambda *_: pytest.fail("chat password") if agent else "test-secret")
    args = parse_advanced("--pg-database", "demo", "--pg-user", "tester", "--pg-prompt-password")
    if agent:
        with pytest.raises(ValueError):
            first_run._selected_database(args, first_run.setup_ui.catalog()["en"])
    else:
        change = first_run._selected_database(args, first_run.setup_ui.catalog()["en"])
        assert first_run.sa.engine.make_url(change[-1]).password == "test-secret"


def test_unmarked_non_tty_plan_keeps_agent_questions_through_install(clean, monkeypatch, capsys):
    monkeypatch.setattr(first_run, "installed_executable", lambda: sys.executable)
    monkeypatch.setattr(first_run, "bootstrap_engine", lambda: pytest.fail("unconfirmed installation"))
    monkeypatch.setattr(sys.stdin, "isatty", lambda: False)
    first_run.setup(cli.build_parser().parse_args(["setup"]))
    plan = json.loads(capsys.readouterr().out)
    first_run.setup(cli.build_parser().parse_args(plan["commands"]["quick"]["codex"][1:]))
    question, = json.loads(capsys.readouterr().out)["questions"]
    assert question["field"] == "statistics" and not install_stats._path().exists()


@pytest.mark.slow
@pytest.mark.parametrize("options,code", [
    ([], 0),
    (["--quick", "--client", "codex", "--stats-answer", "yes"], 1),
    (["--client", "invalid-private-value"], 2),
])
def test_assistant_cli_stdout_is_one_document_including_errors(clean, tmp_path, options, code):
    import io

    result = subprocess.run(
        [sys.executable, "-m", "dct.cli", "setup", "--via-assistant", *options],
        cwd=tmp_path, env=dict(os.environ, PYTHONPATH=str(ROOT)), stdin=subprocess.DEVNULL,
        text=True, capture_output=True, timeout=30, check=False,
    )
    assert result.returncode == code
    response = json.load(io.StringIO(result.stdout))
    assert response["status"] == ("error" if code else "needs_input")
    if code:
        assert response["error"] and "invalid-private-value" not in result.stdout + result.stderr
    assert not paths.default_db_path().exists() and not install_stats._path().exists()
