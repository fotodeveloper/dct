import asyncio
import os
import sqlite3
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

from dct import cli, install_stats
from dct.integrations import stats_consent as consent


@pytest.fixture(autouse=True)
def no_background_http(monkeypatch):
    monkeypatch.setattr(install_stats, "_launch_sender", lambda: None)


@pytest.fixture
def pilot(monkeypatch, tmp_path):
    monkeypatch.setattr(consent.consent_ui, "language", lambda: "en")
    monkeypatch.setenv("DCT_STATS_DIR", str(tmp_path / "stats"))
    monkeypatch.setenv(consent.PILOT_ENV, "http://127.0.0.1:12345/attempts")
    monkeypatch.setattr(consent, "human_terminal", lambda: True)
    return os.environ[consent.PILOT_ENV]


def test_unverified_default_is_never_offered(pilot, monkeypatch, capsys):
    monkeypatch.setattr(consent, "OFFICIAL_COLLECTOR_READY", False)
    monkeypatch.delenv(consent.PILOT_ENV)
    monkeypatch.setattr("builtins.input", lambda *_: pytest.fail("unverified offer"))
    consent.configure(None, None, ())
    consent.configure(True, consent.DEFAULT_STATS_ENDPOINT, ())
    assert install_stats.consent_status() == "unknown"
    assert "pending rollout" in capsys.readouterr().err
    assert not consent.collector_available("https://STATS.DCTOOLS.DEV./attempts")


def test_deferred_choice_has_independent_daily_reminders_and_no_activity(pilot, monkeypatch):
    day = date(2026, 12, 30)
    monkeypatch.setattr(install_stats, "_local_day", lambda: day)
    assert install_stats.defer_consent(pilot, expected_revision=0) == "2027-01-06"
    for _ in range(3):
        with install_stats._state() as db:
            assert db.total_changes == 0
            row = db.execute("SELECT revision, terminal_on, mcp_on FROM consent_reminder").fetchone()
            assert tuple(row) == (1, "2027-01-06", "2027-01-06")
    assert install_stats.consent_snapshot() == ("unknown", 1, None)
    assert not install_stats.claim_migration_notice()
    day += timedelta(days=6)
    assert not install_stats.claim_consent_offer(1)
    assert not install_stats.claim_mcp_reminder()
    assert not install_stats.defer_consent(pilot, expected_revision=0)
    day += timedelta(days=1)
    for _ in range(2):
        with ThreadPoolExecutor(4) as pool:
            assert sum(pool.map(lambda _: install_stats.claim_mcp_reminder(), range(4))) == 1
        assert install_stats.claim_consent_offer(1)
        assert not install_stats.claim_consent_offer(1)
        assert not install_stats.rows() and not install_stats.consent_receipt()
        day += timedelta(days=1)
    assert install_stats.defer_consent(pilot, expected_revision=1) == "2027-01-15"
    assert not install_stats.claim_mcp_reminder()
    assert not install_stats.claim_consent_offer(2)


def test_live_mcp_session_reminder_preserves_first_result_and_never_prompts_in_ci(pilot, monkeypatch):
    from dct.integrations.install_measurement import installation_middleware

    for key in ("CI", "GITHUB_ACTIONS", "DCT_NONINTERACTIVE", "DCT_HOOK"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("DCT_ACTOR_CLIENT", "codex")
    monkeypatch.setenv("DCT_ACTOR_TYPE", "agent")
    day = date(2026, 1, 1)
    monkeypatch.setattr(install_stats, "_local_day", lambda: day)
    install_stats.defer_consent(pilot, expected_revision=0)
    measure = installation_middleware()
    call = SimpleNamespace(method="tools/call", params={"name": "list_projects"})

    async def invoke(text):
        async def handler(_):
            return {"content": [{"type": "text", "text": text}]}
        result = await measure(call, handler)
        assert result["content"][0] == {"type": "text", "text": text}
        return result["content"][1:]

    assert not asyncio.run(invoke("{}"))
    day = date(2026, 1, 8)
    monkeypatch.setenv("CI", "true")
    assert not asyncio.run(invoke("{}"))
    monkeypatch.delenv("CI")
    assert not asyncio.run(invoke('{"error":"missing"}'))
    reminder, = asyncio.run(invoke("{}"))
    assert "dct install-stats consent" in reminder["text"]
    assert not asyncio.run(invoke("{}"))
    assert install_stats.claim_consent_offer(1)
    assert not install_stats.rows() and not install_stats.enabled()


@pytest.mark.parametrize("answer", ["yes", "no", "legacy"])
def test_newer_decision_invalidates_both_reminders(pilot, monkeypatch, answer):
    day = date(2026, 1, 1)
    monkeypatch.setattr(install_stats, "_local_day", lambda: day)
    assert install_stats.defer_consent(pilot, expected_revision=0)
    if answer == "legacy":
        with sqlite3.connect(install_stats._path()) as db:
            assert db.execute("PRAGMA user_version").fetchone()[0] == 9
            db.execute("UPDATE preference SET declined=1, decision_revision=decision_revision+1")
    elif answer == "no":
        install_stats.disable()
    else:
        install_stats.begin([], pilot)
    day += timedelta(days=10)
    assert not install_stats.defer_consent(pilot, expected_revision=1)
    assert not install_stats.claim_mcp_reminder()
    assert not install_stats.claim_consent_offer(2)
    assert install_stats.consent_status() == ("enabled" if answer == "yes" else "declined")


def test_first_human_command_prompts_once_and_decline_survives_retry(pilot, monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["dct", "list"])
    answers = iter(["n"])
    monkeypatch.setattr("builtins.input", lambda *_: next(answers))
    cli.main()
    assert "Installation progress" in capsys.readouterr().out
    assert install_stats.consent_status() == "declined"
    cli.main()
    assert "Installation progress" not in capsys.readouterr().out


@pytest.mark.parametrize("interrupt", [KeyboardInterrupt, EOFError])
def test_interrupted_offer_leaves_unknown(pilot, monkeypatch, interrupt):
    def stop(*_):
        raise interrupt
    monkeypatch.setattr("builtins.input", stop)
    consent.terminal_consent()
    assert install_stats.consent_status() == "unknown"


@pytest.mark.parametrize("flag", ["CI", "DCT_ACTOR_CLIENT", "DCT_NONINTERACTIVE", "CODEX_THREAD_ID", "CLAUDECODE",
                                  "GITHUB_ACTIONS", "CLAUDE_CODE_ENTRYPOINT", "CODEX_CI", "DCT_HOOK", "agent", "hook"])
def test_automation_context_on_a_tty_still_never_prompts(monkeypatch, flag):
    for stream in (sys.stdin, sys.stdout, sys.stderr):
        monkeypatch.setattr(stream, "isatty", lambda: True)
    for env in ("CI", "GITHUB_ACTIONS", "DCT_NONINTERACTIVE", "DCT_ACTOR_CLIENT", "CLAUDECODE",
                "CLAUDE_CODE_ENTRYPOINT", "CODEX_THREAD_ID", "CODEX_CI", "DCT_HOOK", "DCT_ACTOR_TYPE"):
        monkeypatch.delenv(env, raising=False)
    assert consent.human_terminal()
    if flag in ("agent", "hook"):
        monkeypatch.setenv("DCT_ACTOR_TYPE", flag)
    else:
        monkeypatch.setenv(flag, "1")
    assert not consent.human_terminal()


@pytest.mark.skipif(os.name != "posix", reason="POSIX directory ownership and permissions")
def test_group_writable_parent_keeps_original_permissions_and_names_safe_recovery(tmp_path, monkeypatch, capsys):
    shared = tmp_path / "shared"
    mask = os.umask(0)
    try:
        shared.mkdir(mode=0o770)
    finally:
        os.umask(mask)
    dest = shared / "private"
    monkeypatch.setenv("DCT_STATS_DIR", str(dest))
    consent.configure(True, "http://127.0.0.1:8765/attempts", ("codex",))
    assert "DCT_STATS_DIR" in capsys.readouterr().err
    assert shared.stat().st_mode & 0o777 == 0o770
    assert not (dest / "installation-stats.sqlite3").exists()


@pytest.mark.slow
@pytest.mark.parametrize("choice", ["--statistics", "--no-statistics"])
def test_actual_setup_continues_with_unknown_statistics_schema(tmp_path, choice):
    from dct import paths
    work = tmp_path / "work"
    work.mkdir()
    private = tmp_path / "private"
    private.mkdir(mode=0o700)
    state = private / "installation-stats.sqlite3"
    with sqlite3.connect(state) as db:
        db.execute("PRAGMA user_version=99")
    src = Path(__file__).resolve().parents[1]
    env = {**os.environ, "DCT_DATABASE_URL": paths.sqlite_url(tmp_path / "setup.db"),
           "DCT_STATS_DIR": str(private), "PYTHONPATH": str(src),
           "PATH": os.pathsep.join((str(Path(sys.executable).parent), "/usr/bin", "/bin"))}
    args = [sys.executable, "-m", "dct.cli", "setup", "--quick", "--client", "codex", choice]
    for key in ("DCT_ACTOR_CLIENT", "DCT_ACTOR_TYPE", "CLAUDECODE", "CODEX_THREAD_ID",
                "CLAUDE_CODE_ENTRYPOINT", "CODEX_CI", "DCT_HOOK"):
        env.pop(key, None)
    if choice == "--statistics":
        args.extend(["--stats-endpoint", "http://127.0.0.1:12345/attempts"])
    proc = subprocess.run(args, cwd=work, env=env, capture_output=True, text=True, check=True)
    assert "codex: installed" in proc.stdout
    assert ("DCT_STATS_DIR" if choice == "--statistics" else "Could not confirm") in proc.stderr
    with sqlite3.connect(state) as db:
        assert db.execute("PRAGMA user_version").fetchone()[0] == 99


def test_concurrent_shell_skips_open_consent_prompt(pilot, monkeypatch):
    waiting = threading.Event()
    release = threading.Event()
    prompts = []

    def answer(prompt):
        prompts.append(prompt)
        if len(prompts) == 1:
            waiting.set()
            assert release.wait(timeout=5)
        return "no"

    monkeypatch.setattr("builtins.input", answer)
    with ThreadPoolExecutor(max_workers=1) as pool:
        first = pool.submit(consent.configure, None, None, ())
        try:
            assert waiting.wait(timeout=5)
            consent.configure(None, None, ())
            assert len(prompts) == 1
        finally:
            release.set()
        first.result()
    assert install_stats.consent_status() == "declined"


@pytest.mark.slow
def test_crashed_prompt_process_releases_guard_without_a_decision(pilot, monkeypatch):
    script = """import os, sys
from dct import install_stats
with install_stats.open_consent_prompt() as decision:
    print(decision[0], flush=True)
    sys.stdin.readline()
    os._exit(23)
"""
    with (
        subprocess.Popen([sys.executable, "-c", script], stdin=subprocess.PIPE,
                         stdout=subprocess.PIPE, text=True) as child,
        ThreadPoolExecutor(max_workers=1) as reader,
    ):
        try:
            assert reader.submit(child.stdout.readline).result(timeout=10).strip() == "unknown"
            with install_stats.open_consent_prompt() as competing:
                assert competing is None
            child.stdin.write("exit\n")
            child.stdin.flush()
            assert child.wait(timeout=10) == 23
        finally:
            if child.poll() is None:
                child.kill()
                child.wait(timeout=10)
    monkeypatch.setattr("builtins.input", lambda *_: "no")
    consent.configure(None, None, ())
    assert install_stats.consent_status() == "declined"


@pytest.mark.parametrize("cycle", [False, True])
def test_prompt_answer_cannot_replace_a_newer_decision(pilot, monkeypatch, cycle):
    if cycle:
        install_stats.begin((), pilot)

    def answer(_prompt):
        install_stats.disable()
        if cycle:
            install_stats.begin((), pilot)
        return "no" if cycle else "yes"

    monkeypatch.setattr("builtins.input", answer)
    consent.configure(None, None, (), revisit=cycle)
    assert install_stats.consent_status() == ("enabled" if cycle else "declined")


def test_migration_opt_in_has_no_setup_stage_or_history(pilot, monkeypatch):
    monkeypatch.setattr("builtins.input", lambda *_: "yes")
    consent.terminal_consent()
    assert install_stats.consent_status() == "enabled"
    assert install_stats.rows() == []


def test_successful_upgrade_prompts_after_refresh_only(pilot, monkeypatch):
    from dct import update
    from dct.integrations import manager
    monkeypatch.setattr(update, "detect_install_method", lambda: "pip")
    monkeypatch.setattr(update, "upgrade_command", lambda _: ["test-upgrade"])
    events = []
    monkeypatch.setattr("subprocess.run", lambda *_args, **_kwargs: SimpleNamespace(returncode=0))

    def refresh():
        events.append("refresh")
        return []

    def answer(*_):
        events.append("prompt")
        return "no"

    monkeypatch.setattr(manager, "refresh_integrations", refresh)
    monkeypatch.setattr("builtins.input", answer)
    cli.cmd_upgrade(SimpleNamespace())
    cli.cmd_upgrade(SimpleNamespace())
    assert events == ["refresh", "prompt", "refresh"]


@pytest.mark.parametrize("argv", [("server",), ("project", "detect"), ("clog", "count"), ("pickup", "--json"),
                                  ("triage", "export", "r1"), ("plan", "rescan", "file.md", "--quiet"),
                                  ("handoff", "create", "--project", "proj-a", "--prompt-file", "-")])
def test_machine_operations_never_get_migration_prompt(pilot, argv):
    args = cli.build_parser().parse_args(argv)
    assert not cli._migration_prompt_candidate(args)


def test_telemetry_failures_preserve_setup_and_failed_off_is_explicit(pilot, monkeypatch, capsys):
    def fail(*_, **kwargs):
        raise sqlite3.DatabaseError("unsupported schema")
    monkeypatch.setattr(install_stats, "begin", fail)
    consent.configure(True, pilot, ("claude",))
    error = capsys.readouterr().err
    assert "DCT_STATS_DIR" in error and "schema" in error
    monkeypatch.setattr(install_stats, "disable", fail)
    consent.configure(False, None, ("claude",))
    error = capsys.readouterr().err
    assert "Could not confirm" in error and "existing" in error


@pytest.mark.slow
def test_eligible_mcp_handshake_gives_single_terminal_notice(pilot, tmp_path):
    from mcp.client.session import ClientSession
    from mcp.client.stdio import StdioServerParameters, stdio_client
    from mcp.types import Implementation
    project = tmp_path / "project"
    project.mkdir()
    root = Path(__file__).resolve().parents[1]
    params = StdioServerParameters(command=sys.executable, args=["-m", "dct.cli", "server"], cwd=project,
                                   env={**os.environ, "PYTHONPATH": str(root), "DCT_ACTOR_CLIENT": "codex"})

    async def initialize():
        async with stdio_client(params) as streams, ClientSession(
            *streams, client_info=Implementation(name="codex", version="1")
        ) as session:
            reply = await session.initialize()
            return reply.instructions

    assert "run dct install-stats consent" in asyncio.run(initialize())
    assert "run dct install-stats consent" not in asyncio.run(initialize())
    assert install_stats.consent_status() == "unknown"
    assert install_stats.rows() == []


def test_missing_terminal_capability_skips_consent(monkeypatch):
    monkeypatch.setattr(consent.sys, "stdin", object())
    assert not consent.human_terminal()


def test_automatic_offer_silently_skips_unreadable_state_but_setup_reports_it(pilot, monkeypatch, capsys):
    state = install_stats._path()
    state.parent.mkdir(mode=0o700, parents=True)
    with sqlite3.connect(state) as db:
        db.execute("PRAGMA user_version=99")
    monkeypatch.setattr("builtins.input", lambda *_: pytest.fail("unavailable consent state"))
    monkeypatch.setattr(sys, "argv", ["dct", "list"])
    for _ in range(2):
        cli.main()
        assert "DCT_STATS_DIR" not in capsys.readouterr().err
    consent.configure(None, None, ("codex",))
    assert "DCT_STATS_DIR" in capsys.readouterr().err
    consent.terminal_consent()
    assert "DCT_STATS_DIR" in capsys.readouterr().err


def test_measurement_and_passive_notice_keep_sqlite_off_mcp_loop(pilot, monkeypatch):
    from dct.integrations.install_measurement import installation_middleware

    monkeypatch.setenv("DCT_ACTOR_CLIENT", "codex")
    install_stats.begin(["codex"], pilot)
    loop_thread = threading.get_ident()
    calls = []
    original = sqlite3.connect

    def observe(*args, **kwargs):
        calls.append(threading.get_ident())
        return original(*args, **kwargs)

    monkeypatch.setattr(sqlite3, "connect", observe)

    async def exercise():
        async def handler(ctx):
            return {"content": [{"text": '{"id":1}'}]}

        measure = installation_middleware()
        hello = SimpleNamespace(method="initialize", params={})
        await consent.migration_notice_middleware(hello, handler)
        await measure(hello, handler)
        assert calls and loop_thread not in calls
        calls.clear()
        create = SimpleNamespace(method="tools/call", params={"name": "create_item"})
        await asyncio.gather(measure(create, handler), measure(create, handler))
        assert calls and loop_thread not in calls

    asyncio.run(exercise())
    rows = install_stats.rows()
    assert [row["stage"] for row in rows if "attempt" in row] == [3]
    assert [row["codex_days"] for row in rows if "report" in row] == [1]


@pytest.mark.skipif(os.name != "posix", reason="POSIX directory ownership and permissions")
def test_unsafe_default_uses_private_home_and_keeps_refusal_after_repair(tmp_path, monkeypatch):
    from dct.integrations import doctor

    monkeypatch.delenv("DCT_STATS_DIR", raising=False)
    state = tmp_path / "shared"
    mask = os.umask(0o002)
    try:
        state.mkdir()
    finally:
        os.umask(mask)
    monkeypatch.setenv("XDG_STATE_HOME", str(state))
    monkeypatch.setattr(doctor, "configured_runtimes", lambda *_: ([], []))
    monkeypatch.setattr(doctor, "discover_pythons", lambda *_: [])
    assert install_stats._path().is_relative_to(Path.home())
    result = doctor.doctor()
    row = next(c for c in result["checks"] if c["check"] == "statistics_storage")
    assert row["location"] == "fallback"
    assert not install_stats._path().exists()
    install_stats.disable()
    private = install_stats._path()
    assert private.is_relative_to(Path.home())
    assert private.stat().st_mode & 0o777 == 0o600
    assert private.parent.stat().st_mode & 0o777 == 0o700
    assert not list(state.iterdir())
    state.rename(tmp_path / "old")
    state.mkdir(mode=0o700)
    assert install_stats._path() == private
    assert install_stats.consent_status() == "declined"


@pytest.mark.skipif(os.name != "posix", reason="POSIX directory ownership and permissions")
def test_an_existing_unsafe_profile_never_falls_through_to_fresh_consent(tmp_path, monkeypatch):
    monkeypatch.delenv("DCT_STATS_DIR", raising=False)
    state = tmp_path / "state"
    monkeypatch.setenv("XDG_STATE_HOME", str(state))
    install_stats.disable()
    old = install_stats._path()
    original = old.read_bytes()
    state.rename(tmp_path / "previous")
    mask = os.umask(0o002)
    try:
        state.mkdir()
    finally:
        os.umask(mask)
    (tmp_path / "previous/dctools").rename(state / "dctools")
    with pytest.raises(PermissionError):
        install_stats.begin(["codex"], "http://127.0.0.1:8080/attempts")
    assert old.read_bytes() == original
    assert not install_stats.enabled()


def test_tracking_hooks_count_only_actual_successes(cli_engine, monkeypatch, tmp_path):
    import io
    import json

    from conftest import run_cli

    from dct.core.projects import create_project

    monkeypatch.setenv("DCT_HOOK", "1")
    monkeypatch.setenv("DCT_ACTOR_CLIENT", "codex")
    seen = []
    monkeypatch.setattr(install_stats, "activity", seen.append)
    probe = cli.build_parser().parse_args(["project", "manages-changelog", "proj-a"])
    assert not cli._counts_as_cli_activity(probe)
    with pytest.raises(SystemExit) as check:
        run_cli(monkeypatch, ["project", "manages-changelog", "proj-a"])
    assert check.value.code == 0
    assert seen == []
    run_cli(monkeypatch, ["clog", "count", "--project", "proj-a"])
    assert seen == ["codex"]
    create_project(cli_engine, "probe", "Probe", str(tmp_path))
    path = tmp_path / "plan.md"
    with pytest.raises(SystemExit) as error:
        run_cli(monkeypatch, ["plan", "rescan", str(path), "--quiet"])
    assert error.value.code == 0
    assert seen == ["codex"]
    path.write_text("# Plan\n- [x] A task\n")
    run_cli(monkeypatch, ["plan", "rescan", str(path), "--quiet"])
    assert seen == ["codex", "codex"]
    payload = {"session_id": "s", "turn_id": "t", "tool_input": {"plan": [{"step": "step", "status": "pending"}]}}
    for _ in range(2):
        monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(payload)))
        run_cli(monkeypatch, ["_task-mirror", "--project", "proj-a", "--client", "codex"])
    assert seen == ["codex"] * 3
    monkeypatch.setattr(sys, "stdin", io.StringIO('{"session_id":"s","tool_input":{"subject":"action"}}'))
    run_cli(monkeypatch, ["_task-mirror", "--project", "proj-a", "--client", "claude"])
    assert seen[-1] == "claude" and len(seen) == 4


@pytest.mark.skipif(os.name != "posix", reason="POSIX directory ownership and permissions")
def test_no_trusted_location_skips_measurement_and_leaves_existing_directories_alone(tmp_path, monkeypatch, capsys):
    monkeypatch.delenv("DCT_STATS_DIR", raising=False)
    mask = os.umask(0o002)
    try:
        for directory in (tmp_path / "shared", Path.home() / ".dctools"):
            directory.mkdir()
    finally:
        os.umask(mask)
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "shared"))
    consent.configure(True, "http://127.0.0.1:8080/attempts", ("codex",))
    assert "dct doctor" in capsys.readouterr().err
    assert install_stats.storage_diagnostic()["location"] == "unavailable"
    assert not install_stats.enabled()
    assert not list((tmp_path / "shared").iterdir())
    assert not list((Path.home() / ".dctools").iterdir())


@pytest.mark.slow
@pytest.mark.skipif(os.name != "posix", reason="POSIX directory ownership and permissions")
def test_shared_hook_and_cli_use_the_same_fallback_profile(tmp_path, monkeypatch):
    from dct import paths
    from dct.core.engine import bootstrap_engine
    from dct.core.projects import create_project

    monkeypatch.delenv("DCT_STATS_DIR", raising=False)
    monkeypatch.delenv("DCT_ACTOR_CLIENT", raising=False)
    monkeypatch.delenv("CLAUDECODE", raising=False)
    state = tmp_path / "state"
    previous = os.umask(0o002)
    try:
        state.mkdir()
    finally:
        os.umask(previous)
    monkeypatch.setenv("XDG_STATE_HOME", str(state))
    monkeypatch.setenv("DCT_DATABASE_URL", paths.sqlite_url(tmp_path / "tracker.db"))
    monkeypatch.setenv("PATH", str(Path(sys.executable).parent) + os.pathsep + os.environ["PATH"])
    engine = bootstrap_engine()
    try:
        create_project(engine, "probe", "Probe", str(tmp_path))
    finally:
        engine.dispose()
    install_stats.begin([], "http://127.0.0.1:8080/attempts")
    lib = Path(__file__).resolve().parents[1] / "dct/hooks/dct-changelog-count.lib.sh"
    for client in ("claude", "codex"):
        if client == "codex":
            monkeypatch.setenv("DCT_ACTOR_CLIENT", client)
        subprocess.run(["bash", "-c", '. "$1" && dct_changelog_count probe && test "$DCT_CL_COUNT" = 0',
                        "_", str(lib)], cwd=tmp_path, check=True)
        row, = install_stats.rows()
        assert row[client + "_days"] == 1
    assert row["claude_days"] == row["codex_days"] == 1
    subprocess.run([sys.executable, "-m", "dct.cli", "install-stats", "off"], check=True)
    assert install_stats.consent_status() == "declined"
    assert install_stats.rows() == []


def test_missing_home_skips_optional_statistics(monkeypatch):
    def missing():
        raise RuntimeError("Could not determine home directory")

    monkeypatch.delenv("DCT_STATS_DIR", raising=False)
    monkeypatch.setattr(Path, "home", missing)
    monkeypatch.setenv(consent.PILOT_ENV, "https://example.org/attempts")
    install_stats.activity("cli")
    assert install_stats.current("codex") is None
    install_stats.reached("attempt", 2)
    assert not install_stats.sync()
    assert consent.passive_notice() is None
    assert install_stats.storage_diagnostic()["status"] == "warning"


@pytest.mark.parametrize("interactive", [True, False])
def test_renewal_keeps_recipient_and_queue_despite_pilot(pilot, monkeypatch, capsys, interactive):
    original = "https://private.example/attempts"
    install_stats.begin(["codex"], original)
    install_stats.activity("codex")
    before = install_stats.rows()
    assert len(before) == 2
    monkeypatch.setattr("builtins.input", lambda *_: "yes")
    if interactive:
        consent.terminal_consent()
    else:
        consent.configure(True, None, ())
    output = capsys.readouterr().out
    assert original in output and pilot not in output
    assert install_stats.rows() == before
    with sqlite3.connect(install_stats._path()) as db:
        assert db.execute("SELECT endpoint FROM consent").fetchone()[0] == original


def test_change_warns_before_replacing_queue(pilot, monkeypatch, capsys):
    install_stats.begin(["codex"], pilot)

    def confirm(_):
        output = capsys.readouterr().out
        assert "https://new.example/attempts" in output and "discard" in output and "queued" in output
        assert install_stats.current("codex")
        return "yes"

    monkeypatch.setattr("builtins.input", confirm)
    consent.terminal_consent("https://new.example/attempts")
    assert not install_stats.rows()


def test_explicit_opt_in_cannot_override_concurrent_choice(pilot, monkeypatch):
    install_stats.begin(["claude"], pilot)
    monkeypatch.setattr(consent, "_preview", lambda *_: install_stats.disable())
    consent.configure(True, None, ())
    assert install_stats.consent_status() == "declined"


@pytest.mark.parametrize("enabled", [True, False])
def test_setup_reports_ignored_endpoint_without_reprompting(enabled, pilot, monkeypatch, capsys):
    if enabled:
        install_stats.begin(["codex"], pilot)
    else:
        install_stats.disable()
    before = install_stats.consent_snapshot(), install_stats.rows()
    monkeypatch.setattr("builtins.input", lambda *_: pytest.fail("unrequested consent prompt"))
    consent.configure(None, "https://new.example/attempts", ["claude"])
    err = capsys.readouterr().err
    assert "unchanged" in err and "dct install-stats consent --stats-endpoint" in err
    assert before == (install_stats.consent_snapshot(), install_stats.rows())


def test_noninteractive_switch_warns_before_replacing_queue(pilot, monkeypatch, capsys):
    install_stats.begin(["claude"], pilot)
    monkeypatch.setattr(consent, "human_terminal", lambda: False)
    consent.configure(True, "https://new.example/attempts", ())
    assert "queued reports" in capsys.readouterr().out
    assert install_stats.rows() == []
    assert install_stats.consent_snapshot()[2] == "https://new.example/attempts"


@pytest.mark.parametrize("choice", [None, True])
def test_invalid_pilot_skips_optional_statistics_without_redirect(pilot, monkeypatch, capsys, choice):
    monkeypatch.setenv(consent.PILOT_ENV, "https://user:private@example.invalid/")
    monkeypatch.setattr(consent, "OFFICIAL_COLLECTOR_READY", True)
    monkeypatch.setattr("builtins.input", lambda *_: pytest.fail("unexpected redirect"))
    consent.configure(choice, None, ("codex",))
    err = capsys.readouterr().err
    assert consent.PILOT_ENV in err and "private" not in err
    assert install_stats.consent_status() == "unknown"
    with pytest.raises(ValueError):
        consent.configure(True, "https://bad.example/", ())


def test_missing_home_does_not_break_cli_or_mcp_success(cli_engine, monkeypatch, capsys):
    from conftest import run_cli

    from dct.integrations.install_measurement import installation_middleware

    def missing():
        raise RuntimeError("no home")

    monkeypatch.delenv("DCT_STATS_DIR", raising=False)
    monkeypatch.setenv("DCT_ACTOR_CLIENT", "codex")
    monkeypatch.setenv(consent.PILOT_ENV, "https://private.example/attempts")
    monkeypatch.setattr(Path, "home", missing)
    run_cli(monkeypatch, ["clog", "count", "--project", "proj-a"])
    assert capsys.readouterr().out.strip() == "0"
    consent.configure(True, None, ())
    assert "DCT_STATS_DIR" in capsys.readouterr().err

    async def exercise():
        response = {"content": [{"text": '{"id":1}'}]}

        async def handler(ctx):
            return response

        measure = installation_middleware()
        for ctx in (SimpleNamespace(method="initialize", params={}),
                    SimpleNamespace(method="tools/call", params={"name": "create_item"})):
            assert await measure(ctx, handler) is response

    asyncio.run(exercise())


@pytest.mark.parametrize("bad", ["", "http://other.example/attempts", "https://my host/attempts"])
def test_validate_explicit_argument_even_when_already_decided(pilot, bad):
    install_stats.disable()
    before = install_stats.consent_snapshot()
    with pytest.raises(ValueError):
        consent.configure(None, bad, ())
    assert install_stats.consent_snapshot() == before


@pytest.mark.parametrize("invalid", ["", "https://broken host/attempts", "https://example.test:0/attempts"])
def test_malformed_pilot_never_falls_back_to_public(pilot, invalid, monkeypatch, capsys):
    monkeypatch.setattr(consent, "OFFICIAL_COLLECTOR_READY", True)
    monkeypatch.setenv(consent.PILOT_ENV, invalid)
    consent.configure(True, None, ())
    assert consent.PILOT_ENV in capsys.readouterr().err
    assert install_stats.consent_status() == "unknown"


@pytest.mark.parametrize("answer", [KeyboardInterrupt, EOFError, "not-a-choice"])
def test_interrupted_automatic_offer_is_not_repeated_and_can_be_revisited(pilot, monkeypatch, answer):
    calls = []

    def prompt(_):
        calls.append(True)
        if isinstance(answer, str):
            return answer
        raise answer

    monkeypatch.setattr("builtins.input", prompt)
    monkeypatch.setattr(sys, "argv", ["dct", "list"])
    cli.main()
    cli.main()
    assert len(calls) == 1 and install_stats.consent_status() == "unknown"
    assert install_stats.consent_snapshot()[1] == 0
    assert not install_stats.enabled() and not install_stats.rows()
    monkeypatch.setattr("builtins.input", lambda *_: "yes")
    consent.terminal_consent()
    assert install_stats.enabled()


@pytest.mark.parametrize("channel", ["automatic", "manual", "chat"])
def test_reminder_preserves_explicit_receiver_until_consent(pilot, monkeypatch, capsys, channel):
    day = date(2026, 12, 30)
    monkeypatch.setattr(install_stats, "_local_day", lambda: day)
    monkeypatch.delenv(consent.PILOT_ENV)
    monkeypatch.setattr(consent, "_unattended", lambda: False)
    target = "https://team.example/attempts"
    answers = iter(["later", "yes"])
    monkeypatch.setattr("builtins.input", lambda _: next(answers))
    consent.terminal_consent(target)
    capsys.readouterr()
    assert not install_stats.consent_receipt() and not install_stats.rows()
    if channel == "chat":
        offer = consent.assistant_offer(["codex"])
        assert offer.target == target and target in offer.question()["summary"]
        consent.record_assistant_answer(["codex"], "later", offer.review, {})
        assert consent.assistant_offer(["codex"]).target == target
    elif channel == "automatic":
        day += timedelta(days=7)
        consent.configure(None, None, (), passive=True)
    else:
        consent.terminal_consent()
    if channel != "chat":
        assert target in capsys.readouterr().out
        assert install_stats.consent_receipt()["endpoint"] == target
        with install_stats._state() as db:
            assert db.execute("SELECT count(*) FROM consent_reminder").fetchone()[0] == 0


def test_deferred_receiver_is_not_consent_for_unattended_flag(pilot, monkeypatch):
    monkeypatch.delenv(consent.PILOT_ENV)
    monkeypatch.setattr("builtins.input", lambda _: "later")
    consent.terminal_consent(pilot)
    monkeypatch.setattr(consent, "human_terminal", lambda: False)
    consent.configure(True, None, ["codex"])
    assert not install_stats.enabled() and not install_stats.rows()


def test_replacing_a_deferred_receiver_invalidates_the_old_assistant_reply(pilot, monkeypatch):
    monkeypatch.setattr(consent, "_unattended", lambda: False)
    monkeypatch.setattr("builtins.input", lambda _: "later")
    clients = ["codex"]
    consent.terminal_consent(pilot)
    first = consent.assistant_offer(clients)
    replacement = "https://new.example/attempts"
    consent.terminal_consent(replacement)
    assert consent.assistant_offer(clients).target == replacement
    with pytest.raises(ValueError, match="stale"):
        consent.record_assistant_answer(clients, "yes", first.review, {"unchanged": "stale"})
    assert not install_stats.enabled() and install_stats.rows() == []
    install_stats.disable()
    assert install_stats.prompt_snapshot()[3] is None


def test_deferred_renewal_keeps_old_queue_paused_and_reminds_both_channels(pilot, monkeypatch, capsys):
    from dct import privacy

    day = date(2026, 12, 30)
    monkeypatch.setattr(install_stats, "_local_day", lambda: day)
    install_stats.begin(["codex"], pilot, method="terminal")
    before = install_stats.consent_receipt(), install_stats.rows()
    assert before[0] and before[1]
    monkeypatch.setattr(privacy, "SCOPE", "revised")
    new = "https://new.example/attempts"
    monkeypatch.setattr("builtins.input", lambda _: "later")
    consent.terminal_consent(new)
    capsys.readouterr()
    status, revision, original = install_stats.consent_snapshot()
    assert status == "renewal" and original == pilot
    assert not install_stats.enabled()
    assert not install_stats.claim_consent_offer(revision)
    assert not install_stats.claim_mcp_reminder()
    day += timedelta(days=7)
    assert install_stats.claim_mcp_reminder()
    monkeypatch.setattr("builtins.input", lambda _: "not-a-choice")
    consent.configure(None, None, (), passive=True)
    assert new in capsys.readouterr().out
    assert not install_stats.claim_consent_offer(revision)
    assert not install_stats.enabled()
    assert (install_stats.consent_receipt(), install_stats.rows()) == before


@pytest.mark.skipif(not hasattr(time, "tzset"), reason="POSIX timezone control")
def test_reminder_uses_local_calendar_across_utc_midnight(pilot, monkeypatch, capsys):
    instant = datetime(2026, 12, 31, 23, 30, tzinfo=UTC)
    monkeypatch.setattr(install_stats, "_utcnow", lambda: instant)
    monkeypatch.setattr("builtins.input", lambda _: "later")
    try:
        with monkeypatch.context() as zone:
            zone.setenv("TZ", "UTC-2")
            time.tzset()
            consent.terminal_consent(pilot)
            assert "2027-01-08" in capsys.readouterr().out
            instant = datetime(2027, 1, 7, 21, 59, tzinfo=UTC)
            assert not install_stats.claim_mcp_reminder()
            instant += timedelta(minutes=1)
            assert install_stats.claim_mcp_reminder()
    finally:
        time.tzset()


def test_setup_interrupt_stops_before_database_configuration(pilot, monkeypatch):
    from dct.integrations import first_run

    def stop(_):
        raise KeyboardInterrupt

    monkeypatch.setattr("builtins.input", stop)
    monkeypatch.setattr(first_run, "installed_executable", lambda: sys.executable)
    monkeypatch.setattr(first_run, "assistant_session", lambda: False)
    monkeypatch.setattr(first_run, "bootstrap_engine", lambda: pytest.fail("continued setup"))
    args = cli.build_parser().parse_args(["setup", "--quick", "--client", "codex"])
    with pytest.raises(KeyboardInterrupt):
        first_run.setup(args)
    assert install_stats.consent_status() == "unknown"


@pytest.mark.parametrize("method,success", [("editable", True), ("pip", False)])
def test_no_offer_on_editable_or_failed_refresh(pilot, monkeypatch, method, success):
    from dct import update
    from dct.integrations import manager

    monkeypatch.setattr(update, "detect_install_method", lambda: method)
    monkeypatch.setattr(update, "upgrade_command", lambda _: ["test-upgrade"])
    monkeypatch.setattr(subprocess, "run", lambda *a, **kw: SimpleNamespace(returncode=0))
    monkeypatch.setattr(manager, "refresh_integrations", lambda: [
        {"client": "codex", "ok": success, "removed": [], "error": "failed"}])
    monkeypatch.setattr("builtins.input", lambda *_: pytest.fail("unwanted offer"))
    cli.cmd_upgrade(SimpleNamespace())
    assert cli._migration_prompt_candidate(cli.build_parser().parse_args(["list"]))
    assert install_stats.consent_status() == "unknown"
