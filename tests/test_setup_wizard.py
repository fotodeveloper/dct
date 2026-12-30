import json
from datetime import date
from string import Formatter

import pytest

from dct import cli, install_stats, paths
from dct.assets import assets_dir
from dct.integrations import consent_ui, first_run, setup_ui, stats_consent


def test_catalog_covers_consent_languages_and_fields():
    table = json.loads((assets_dir() / "setup-strings.json").read_text(encoding="utf-8"))
    assert table.keys() == consent_ui._catalog().keys()
    for lang, words in table.items():
        assert words.keys() == table["en"].keys()
        for key, value in words.items():
            assert value.strip(), (lang, key)
            assert [k for _, k, _, _ in Formatter().parse(value) if k] == [
                k for _, k, _, _ in Formatter().parse(table["en"][key]) if k
            ], (lang, key)
        assert len(set(words["keys"])) == len(words["keys"]) == 2


@pytest.fixture
def wizard(monkeypatch, tmp_path):
    for flag in ("CI", "GITHUB_ACTIONS", "DCT_NONINTERACTIVE", "CODEX_CI", "DCT_HOOK", "DCT_ACTOR_TYPE"):
        monkeypatch.delenv(flag, raising=False)
    monkeypatch.setattr(install_stats, "_launch_sender", lambda *args: None)
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("DCT_DATABASE_URL", raising=False)
    monkeypatch.setenv("DCT_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("DCT_CONFIG_PATH", str(tmp_path / "test.toml"))
    monkeypatch.setenv("DCT_STATS_DIR", str(tmp_path / "stats"))
    monkeypatch.delenv(stats_consent.PILOT_ENV, raising=False)
    monkeypatch.setattr(first_run, "assistant_session", lambda: False)
    monkeypatch.setattr(stats_consent, "human_terminal", lambda: True)
    monkeypatch.setattr(first_run.sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr(first_run, "detected_clients", lambda: ["claude", "codex"])
    monkeypatch.setattr(first_run, "installed_executable", lambda: "/bin/dct")
    monkeypatch.setattr(first_run.shutil, "which", lambda *_: "/bin/dct")
    monkeypatch.setattr(first_run, "_setup_client", lambda *_: None)
    monkeypatch.setattr(first_run, "bootstrap_engine", lambda: first_run.sa.create_engine("sqlite://"))
    monkeypatch.setattr(first_run, "register_directory", lambda *_: {"slug": "example", "path": str(tmp_path)})
    monkeypatch.setattr(consent_ui, "language", lambda: "pl")

    def run(*answers):
        replies = iter(answers)

        def respond(prompt):
            print(prompt)
            return next(replies)

        monkeypatch.setattr("builtins.input", respond)
        first_run.setup(cli.build_parser().parse_args(["setup"]))
        assert list(replies) == []

    return run


def test_polish_back_from_consent_and_retry_before_write(wizard, capsys, tmp_path):
    discarded = tmp_path / "discard.sqlite"
    wizard("?", "z", "x", "2", "s", str(discarded), "<", "<", "1", "s", "", "?", "s", "t")
    assert not discarded.exists()
    assert paths.default_db_path().is_file()
    assert [r["client"] for r in install_stats.rows()] == ["claude"]
    out = capsys.readouterr().out
    assert "PostgreSQL" in out and "SQLite" in out and "Szczegóły" in out
    assert out.index("PostgreSQL") < out.index("Czy chcesz udostępniać")
    assert "example" in out and "włączone" in out


def test_defaults_and_decline(wizard, capsys):
    wizard("", "", "n")
    out = capsys.readouterr().out
    assert "Claude Code" in out and "Codex" in out and "wyłączone" in out
    assert not paths.default_config_path().exists()
    assert install_stats.consent_status() == "declined"


def test_first_setup_can_defer_without_a_single_usage_record(wizard, monkeypatch, capsys):
    monkeypatch.setattr(install_stats, "_local_day", lambda: date(2026, 12, 30))
    wizard("", "", "s", "j")
    output = capsys.readouterr().out
    assert "Jeszcze nie wiem, zapytaj później" in output
    assert "2027-01-06" in output
    assert not install_stats.enabled() and not install_stats.consent_receipt()
    for client in ("claude", "codex", "cli"):
        install_stats.activity(client)
    assert install_stats.rows() == []


def test_sqlite_path_is_a_separate_line_and_enter_is_explicit(wizard, capsys):
    wizard("z", "3", "s", "", "n")
    out = capsys.readouterr().out
    before_consent = out.split("Czy chcesz udostępniać")[0]
    assert "Obecna baza danych" not in before_consent
    assert f"\n  {paths.default_db_path()}\n" in before_consent
    assert "[Enter] Użyj tej lokalizacji" in before_consent
    assert "Wpisz inną ścieżkę lub naciśnij Enter" in before_consent
    assert paths.default_db_path().is_file()


@pytest.mark.parametrize("language", ["en", "pl", "de", "fr", "es", "pt", "it", "uk", "ja", "ko", "zh"])
def test_wizard_in_every_language(wizard, monkeypatch, capsys, language):
    table = json.loads((assets_dir() / "setup-strings.json").read_text(encoding="utf-8"))
    monkeypatch.setattr(consent_ui, "language", lambda: language)
    wizard(table[language]["keys"][1].lower(), "3", "S", "", "n")
    out = capsys.readouterr().out
    for key in ("mode", "clients", "backend", "file_hint", "file_prompt", "project", "off"):
        assert table[language][key] in out
    assert install_stats.consent_status() == "declined"


@pytest.mark.parametrize("language", ["en", "pl", "de", "fr", "es", "pt", "it", "uk", "ja", "ko", "zh"])
@pytest.mark.parametrize("advanced", [False, True])
def test_environment_explains_which_database_without_credentials(wizard, monkeypatch, capsys, language, advanced):
    words = setup_ui.catalog()[language]
    monkeypatch.setenv("DCT_DATABASE_URL", "postgresql://dbuser:secret@private.invalid/database")
    monkeypatch.setattr(first_run, "setup_extras", lambda _: ())
    monkeypatch.setattr(consent_ui, "language", lambda: language)
    wizard(words["keys"][int(advanced)], "2", "n")
    out = " ".join(capsys.readouterr().out.split())
    assert words["env"] in out and "PostgreSQL" in out
    assert (words["env_change"] in out) == advanced
    assert all(value not in out for value in ("private.invalid", "secret", "dbuser"))


@pytest.mark.parametrize("language", ["en", "pl", "de", "fr", "es", "pt", "it", "uk", "ja", "ko", "zh"])
def test_agent_quick_asks_in_plan_language_before_applying(wizard, monkeypatch, capsys, language):
    words = setup_ui.catalog()[language]
    monkeypatch.setattr(first_run, "assistant_session", lambda: True)
    monkeypatch.setattr(stats_consent, "human_terminal", lambda: False)
    monkeypatch.setattr(first_run.sys.stdin, "isatty", lambda: False)
    monkeypatch.setattr(consent_ui, "language", lambda: language)
    monkeypatch.setattr(install_stats, "consent_status", lambda: pytest.fail("read consent"))
    monkeypatch.setattr("builtins.input", lambda *_: pytest.fail("unexpected prompt"))
    first_run.setup(cli.build_parser().parse_args(["setup", "--quick", "--client", "codex"]))
    question, = json.loads(capsys.readouterr().out)["questions"]
    copy = consent_ui._catalog()[language]
    assert copy["heading"] in question["summary"]
    assert copy["what_q"] in question["details"]
    assert question["policy"][-1] == language
    assert not install_stats._path().exists()
    agent_setup(monkeypatch, "--quick", "--client", "codex", "--stats-answer", "skip", "--stats-review", question["review"])
    output = " ".join(json.loads(capsys.readouterr().out)["summary"].split())
    assert words["ready"] in output and words["manual"] not in output
    assert words["hooks"] in output and words["installed"] in output
    assert words["stats"] not in output
    assert not install_stats._path().exists()


def agent_setup(monkeypatch, *flags):
    monkeypatch.setattr(first_run, "assistant_session", lambda: True)
    monkeypatch.setattr(stats_consent, "human_terminal", lambda: False)
    monkeypatch.setattr(first_run.sys.stdin, "isatty", lambda: False)
    first_run.setup(cli.build_parser().parse_args(["setup", *flags]))


def test_agent_deferral_rejects_replay_and_new_setup_reoffers(wizard, monkeypatch, capsys):
    day = date(2026, 12, 30)
    monkeypatch.setattr(install_stats, "_local_day", lambda: day)
    flags = ["--via-assistant", "--quick", "--client", "both"]
    agent_setup(monkeypatch, *flags)
    question, = json.loads(capsys.readouterr().out)["questions"]
    assert "Jeszcze nie wiem, zapytaj później" in str(question)
    reply = ["--stats-answer", "later", "--stats-review", question["review"]]
    agent_setup(monkeypatch, *flags, *reply)
    result = json.loads(capsys.readouterr().out)
    assert result["statistics"] == "off" and "2027-01-06" in result["summary"]
    assert not install_stats.rows() and "setup_delivery" not in result
    day = date(2027, 1, 2)
    with pytest.raises(ValueError):
        agent_setup(monkeypatch, *flags, *reply)
    capsys.readouterr()
    agent_setup(monkeypatch, *flags)
    second, = json.loads(capsys.readouterr().out)["questions"]
    assert second["review"] != question["review"]
    day = date(2027, 1, 6)
    assert install_stats.claim_mcp_reminder()
    agent_setup(monkeypatch, *flags, "--stats-answer", "no", "--stats-review", second["review"])
    assert install_stats.consent_status() == "declined"


def test_repeat_setup_offers_again_before_deadline_and_respects_no(wizard, capsys):
    wizard("", "", "j")
    capsys.readouterr()
    wizard("", "", "n")
    assert "zapytaj później" in capsys.readouterr().out
    wizard("", "")
    assert "zapytaj później" not in capsys.readouterr().out
    assert install_stats.consent_status() == "declined"


@pytest.mark.parametrize("client", ["claude", "codex"])
@pytest.mark.parametrize("answer", ["yes", "no", "skip"])
def test_public_setup_without_pilot_sends_only_after_explicit_yes(wizard, monkeypatch, capsys, client, answer):
    from dct import install_collector, privacy

    monkeypatch.delenv(stats_consent.PILOT_ENV, raising=False)
    calls = []
    monkeypatch.setattr(install_collector, "post", lambda url, body: calls.append((url, body)) or (204, None))
    monkeypatch.setattr(install_stats, "_launch_sender", install_stats._send_setup)
    flags = ["--via-assistant", "--quick", "--client", client]
    agent_setup(monkeypatch, *flags)
    offer = json.loads(capsys.readouterr().out)
    assert offer["status"] == "needs_input" and not calls and not install_stats._path().exists()
    question, = offer["questions"]
    assert question["field"] == "statistics"
    agent_setup(monkeypatch, *flags, "--stats-answer", answer, "--stats-review", question["review"])
    result = json.loads(capsys.readouterr().out)
    assert result["status"] == "completed"
    if answer == "yes":
        assert result["setup_delivery"] == "confirmed" and result["http_status"] == 204
        assert install_stats.consent_receipt()["scope"] == "public-" + privacy.SCOPE
        row, = install_stats.rows()
        assert row["client"] == client and row["stage"] == 1
        assert calls == [(privacy.ENDPOINT, row)]
    else:
        assert "setup_delivery" not in result and not calls and not install_stats.rows()
        assert install_stats.consent_status() == ("declined" if answer == "no" else "unknown")


@pytest.mark.parametrize("client", ["claude", "codex", "both"])
@pytest.mark.parametrize("answer", ["yes", "no", "skip"])
def test_agent_statistics_requires_specific_answer_and_remembers_it(wizard, monkeypatch, capsys, client, answer):
    from dct import privacy

    flags = ["--quick", "--client", client]
    agent_setup(monkeypatch, *flags)
    question, = json.loads(capsys.readouterr().out)["questions"]
    assert question["field"] == "statistics"
    assert [o["value"] for o in question["options"]] == ["yes", "no", "later", "details"]
    assert question["policy"] == ["dct", "privacy", "--lang", "pl"]
    assert not install_stats._path().exists()
    agent_setup(monkeypatch, *flags, "--stats-answer", answer, "--stats-review", question["review"])
    assert setup_ui.catalog()["pl"]["ready"] in json.loads(capsys.readouterr().out)["summary"]
    assert install_stats.consent_status() == {"yes": "enabled", "no": "declined", "skip": "unknown"}[answer]
    if answer == "yes":
        receipt = install_stats.consent_receipt()
        assert receipt["locale"] == "pl" and receipt["notice"] == privacy.VERSION
        assert receipt["method"] == "assistant" and receipt["granted_at"]
        assert {r["client"] for r in install_stats.rows()} == ({"claude", "codex"} if client == "both" else {client})
    else:
        assert not install_stats.rows()
    if answer != "skip":
        agent_setup(monkeypatch, *flags)
        assert setup_ui.catalog()["pl"]["ready"] in capsys.readouterr().out


@pytest.mark.parametrize("changed", ["receiver", "locale", "scope", "revision", "notice", "client", "profile"])
def test_agent_never_applies_an_outdated_choice(wizard, monkeypatch, capsys, changed, tmp_path):
    from dct import privacy

    if changed == "scope":
        monkeypatch.setattr(stats_consent, "OFFICIAL_COLLECTOR_READY", False)
        monkeypatch.setenv(stats_consent.PILOT_ENV, stats_consent.DEFAULT_STATS_ENDPOINT)
    flags = ["--advanced", "--client", "codex", "--sqlite-default"]
    agent_setup(monkeypatch, *flags)
    question, = json.loads(capsys.readouterr().out)["questions"]
    if changed == "receiver":
        monkeypatch.setenv(stats_consent.PILOT_ENV, "https://example.org/attempts")
    elif changed == "locale":
        monkeypatch.setattr(consent_ui, "language", lambda: "de")
    elif changed == "scope":
        monkeypatch.setattr(stats_consent, "OFFICIAL_COLLECTOR_READY", True)
    elif changed == "notice":
        monkeypatch.setattr(privacy, "VERSION", "changed")
    elif changed == "client":
        flags[2] = "claude"
    elif changed == "profile":
        monkeypatch.setenv("DCT_STATS_DIR", str(tmp_path / "another"))
    else:
        install_stats.disable()
    with pytest.raises(ValueError):
        agent_setup(monkeypatch, *flags, "--stats-answer", "yes", "--stats-review", question["review"])
    assert not install_stats.enabled() and not install_stats.rows()
    assert not paths.default_config_path().exists()


def test_agent_custom_disclosure_and_explicit_withdrawal(wizard, monkeypatch, capsys):
    target = "https://example.org/attempts"
    monkeypatch.setenv(stats_consent.PILOT_ENV, target)
    flags = ["--quick", "--client", "codex"]
    agent_setup(monkeypatch, *flags)
    question, = json.loads(capsys.readouterr().out)["questions"]
    assert target in question["summary"] and "policy" not in question
    assert "Cloudflare" not in question["details"]
    agent_setup(monkeypatch, *flags, "--stats-answer", "yes", "--stats-review", question["review"])
    assert install_stats.consent_receipt()["endpoint"] == target
    cli.cmd_install_stats(cli.build_parser().parse_args(["install-stats", "off"]))
    assert install_stats.consent_status() == "declined" and not install_stats.rows()
    with pytest.raises(ValueError):
        agent_setup(monkeypatch, *flags, "--stats-answer", "yes", "--stats-review", question["review"])
    assert not install_stats.enabled()


@pytest.mark.parametrize("answer", ["yes", "no", "skip"])
def test_codex_shell_marker_allows_the_conversational_question_only(wizard, monkeypatch, capsys, answer):
    monkeypatch.setenv("CODEX_CI", "1")
    monkeypatch.setenv("CODEX_THREAD_ID", "test-thread")
    monkeypatch.setenv("DCT_ACTOR_TYPE", "agent")
    monkeypatch.setattr(first_run.sys.stdin, "isatty", lambda: False)
    monkeypatch.setattr("builtins.input", lambda *_: pytest.fail("unexpected terminal prompt"))
    flags = ["setup", "--via-assistant", "--quick", "--client", "codex"]
    first_run.setup(cli.build_parser().parse_args(flags))
    result = capsys.readouterr().out
    assert "needs_input" in result and not install_stats._path().exists()
    question, = json.loads(result)["questions"]
    assert question["field"] == "statistics"
    first_run.setup(cli.build_parser().parse_args([*flags, "--stats-answer", answer, "--stats-review", question["review"]]))
    result = json.loads(capsys.readouterr().out)
    assert result["status"] == "completed" and result["clients"] == ["codex"]
    assert "questions" not in result
    assert result["statistics"] == {"yes": "on", "no": "off", "skip": None}[answer]
    assert "command" not in result
    assert ("setup_delivery" in result) == (answer == "yes")
    assert install_stats.consent_status() == {"yes": "enabled", "no": "declined", "skip": "unknown"}[answer]
    if answer == "yes":
        assert install_stats.consent_receipt()["method"] == "assistant"
        assert [row["client"] for row in install_stats.rows()] == ["codex"]
    else:
        assert not install_stats.rows()


@pytest.mark.parametrize("env", ["DCT_HOOK", "CI", "GITHUB_ACTIONS", "DCT_NONINTERACTIVE"])
def test_agent_answer_fails_closed_outside_conversation(wizard, monkeypatch, capsys, env):
    monkeypatch.setenv("CODEX_CI", "1")
    flags = ["--via-assistant", "--quick", "--client", "codex"]
    agent_setup(monkeypatch, *flags)
    question, = json.loads(capsys.readouterr().out)["questions"]
    monkeypatch.setenv(env, "1")
    with pytest.raises(ValueError):
        agent_setup(monkeypatch, *flags, "--stats-answer", "yes", "--stats-review", question["review"])
    assert not install_stats._path().exists()


def assistant_delivery(monkeypatch, capsys, post, client="codex"):
    from dct import install_collector

    monkeypatch.setattr(install_collector, "post", post)
    monkeypatch.setattr(install_stats, "_launch_sender", install_stats._send_setup)
    flags = ["--via-assistant", "--quick", "--client", client]
    agent_setup(monkeypatch, *flags)
    question, = json.loads(capsys.readouterr().out)["questions"]
    agent_setup(monkeypatch, *flags, "--stats-answer", "yes", "--stats-review", question["review"])
    out = capsys.readouterr().out
    result = json.loads(out)
    assert result["project"] == "example" and result["statistics"] == "on"
    assert all(row["attempt"] not in out for row in install_stats.rows())
    return result


def retry_command(result):
    assert result["status"] == "needs_input" and result["configured"] is True
    question, = result["questions"]
    assert question["field"] == "network_permission"
    assert result["endpoint"] in question["prompt"]
    assert [option["value"] for option in question["options"]] == ["no", "yes"]
    assert "default" not in question and "review" not in question
    assert result["command"][-1] not in json.dumps(question, ensure_ascii=False)
    assert result["setup_delivery"] == "network_permission"
    assert result["endpoint"] == stats_consent.DEFAULT_STATS_ENDPOINT
    assert result["instructions"] and 0 < result["expires_in_seconds"] <= 600
    assert result["command"][:3] == ["dct", "install-stats", "retry-setup"]
    return cli.build_parser().parse_args(result["command"][1:])


def test_blocked_setup_delivers_before_restart_without_flushing_usage(wizard, monkeypatch, capsys):
    import socket

    calls = []

    def post(url, body):
        assert url == stats_consent.DEFAULT_STATS_ENDPOINT
        calls.append(body)
        if len(calls) == 1:
            raise socket.gaierror("DNS unavailable")
        return 204, None

    args = retry_command(assistant_delivery(monkeypatch, capsys, post))
    attempt, = install_stats.rows()
    assert attempt["stage"] == 1 and calls == [attempt]
    monkeypatch.setattr(install_stats, "_schedule_if_due", lambda: None)
    install_stats.activity("codex")
    cli.cmd_install_stats(args)
    assert "204" in capsys.readouterr().out and calls == [attempt, attempt]
    cli.cmd_install_stats(args)
    assert calls == [attempt, attempt]
    assert install_stats.sync().delivered == 1 and "report" in calls[-1]


@pytest.mark.parametrize("response", [(204, None), (429, 300), (503, None), (403, None), (400, None), None])
def test_setup_does_not_escalate_http_or_timeout(wizard, monkeypatch, capsys, response):
    calls = []

    def post(url, body):
        calls.append(body)
        if response is None:
            raise TimeoutError
        return response

    result = assistant_delivery(monkeypatch, capsys, post)
    assert result["status"] == "completed" and "questions" not in result and "command" not in result
    assert setup_ui.catalog()["pl"]["ready"] in result["summary"]
    assert result["setup_delivery"] == ("confirmed" if response == (204, None) else "unconfirmed")
    assert result.get("http_status") == (204 if response == (204, None) else None)
    assert not install_stats.sync().delivered and len(calls) == 1


@pytest.mark.parametrize("action", ["decline", "offline", "withdraw", "wrong_token", "renewal", "disabled"])
def test_setup_retry_is_optional_and_single_use(wizard, monkeypatch, capsys, action):
    from dct import privacy

    now = [1000]
    monkeypatch.setattr(install_stats, "_now", lambda: now[0])
    calls = []

    def post(url, body):
        calls.append(body)
        if now[0] == 1000:
            raise PermissionError
        return 204, None

    args = retry_command(assistant_delivery(monkeypatch, capsys, post))
    if action == "withdraw":
        install_stats.disable()
    elif action == "wrong_token":
        args.token = "0" * 32
    elif action == "renewal":
        monkeypatch.setattr(privacy, "SCOPE", "changed")
    elif action == "disabled":
        monkeypatch.setattr(stats_consent, "OFFICIAL_COLLECTOR_READY", False)
    if action != "decline":
        cli.cmd_install_stats(args)
        cli.cmd_install_stats(args)
        assert "204" not in capsys.readouterr().out
    assert len(calls) == (2 if action == "offline" else 1)
    if action in ("decline", "offline", "wrong_token"):
        assert not install_stats.sync().delivered
        now[0] += 120
        assert install_stats.sync().delivered == 1 and calls[-1] == calls[0]


def test_retry_for_both_clients_respects_server_backoff(wizard, monkeypatch, capsys):
    calls = []

    def post(url, body):
        calls.append(body["client"])
        if body["client"] == "claude":
            return 429, 300
        if calls.count("codex") == 1:
            raise PermissionError
        return 204, None

    args = retry_command(assistant_delivery(monkeypatch, capsys, post, "both"))
    cli.cmd_install_stats(args)
    assert calls.count("claude") == 1 and calls.count("codex") == 2
    assert "204" not in capsys.readouterr().out


def test_setup_retry_expires_without_discarding_the_queue(wizard, monkeypatch, capsys):
    from dct import install_collector

    now = [1000]
    monkeypatch.setattr(install_stats, "_now", lambda: now[0])

    def blocked(url, body):
        raise PermissionError

    args = retry_command(assistant_delivery(monkeypatch, capsys, blocked))
    now[0] += 600
    calls = []
    monkeypatch.setattr(install_collector, "post", lambda url, body: calls.append(body) or (204, None))
    cli.cmd_install_stats(args)
    assert not calls
    assert install_stats.sync().delivered == 1 and calls == install_stats.rows()


def test_concurrent_network_grants_can_only_retry_once(wizard, monkeypatch, capsys):
    from concurrent.futures import ThreadPoolExecutor

    calls = []

    def blocked(url, body):
        calls.append(body)
        raise PermissionError

    args = retry_command(assistant_delivery(monkeypatch, capsys, blocked))
    with ThreadPoolExecutor(4) as pool:
        list(pool.map(cli.cmd_install_stats, [args] * 4))
    attempt, = install_stats.rows()
    assert calls == [attempt, attempt]


def test_upgrade_preserves_the_queue_without_granting_a_retry(wizard, monkeypatch):
    import sqlite3

    from dct import install_collector

    install_stats.begin(["codex"], stats_consent.DEFAULT_STATS_ENDPOINT, method="terminal")
    attempt, = install_stats.rows()
    with sqlite3.connect(install_stats._path()) as db:
        db.executescript("""
            ALTER TABLE snapshots DROP COLUMN milestone_until;
            ALTER TABLE snapshots DROP COLUMN setup_token;
            ALTER TABLE snapshots DROP COLUMN retry_until;
            PRAGMA user_version=7;
        """)
    calls = []
    monkeypatch.setattr(install_collector, "post", lambda url, body: calls.append(body) or (204, None))
    monkeypatch.setattr(install_stats, "_launch_sender", install_stats._send_setup)
    for _ in range(3):
        assert install_stats.setup_delivery("0" * 32, retry=True) == "unconfirmed"
        assert install_stats.rows() == [attempt]
    assert not calls
    assert install_stats.sync().delivered == 1 and calls == [attempt]


def test_assistant_json_includes_database_and_client_messages(wizard, monkeypatch, capsys):
    install_stats.disable()
    monkeypatch.setattr(first_run, "_setup_client", lambda client, *args: print(f"{client} diagnostic"))
    agent_setup(monkeypatch, "--via-assistant", "--advanced", "--client", "both", "--sqlite-default")
    result = json.loads(capsys.readouterr().out)
    assert result["status"] == "completed" and result["language"] == "pl"
    assert result["clients"] == ["claude", "codex"] and result["database"].startswith("SQLite")
    assert setup_ui.catalog()["pl"]["confirmed"] in result["summary"]
    assert "codex diagnostic" in result["summary"] and "claude diagnostic" in result["summary"]
    assert "setup_delivery" not in result and "command" not in result


def test_assistant_error_is_one_json_after_consent(wizard, monkeypatch, capsys):
    flags = ["setup", "--via-assistant", "--quick", "--client", "codex"]
    cli.cmd_setup(cli.build_parser().parse_args(flags))
    question, = json.loads(capsys.readouterr().out)["questions"]
    monkeypatch.setattr(first_run, "_setup_client", lambda *args: "codex")
    with pytest.raises(SystemExit) as failure:
        cli.cmd_setup(cli.build_parser().parse_args([*flags, "--stats-answer", "yes", "--stats-review", question["review"]]))
    assert failure.value.code != 0
    result = json.loads(capsys.readouterr().out)
    assert result["status"] == "error" and "dct doctor" in result["error"]
    assert result["setup_delivery"] == "unconfirmed"
    assert setup_ui.catalog()["pl"]["ready"] not in str(result)


def test_assistant_json_environment_summary_omits_connection_details(wizard, monkeypatch, capsys):
    install_stats.disable()
    monkeypatch.setenv("DCT_DATABASE_URL", "postgresql://test:secret@private.invalid/example")
    monkeypatch.setattr(first_run, "setup_extras", lambda *_: ("pg",))
    agent_setup(monkeypatch, "--via-assistant", "--quick", "--client", "codex")
    out = capsys.readouterr().out
    result = json.loads(out)
    assert result["database"] == "PostgreSQL" and "DCT_DATABASE_URL" in result["summary"]
    assert "secret" not in out and "private.invalid" not in out


@pytest.mark.parametrize("language", list(setup_ui.catalog()))
def test_permission_is_a_separate_localized_question_before_restart(wizard, monkeypatch, capsys, language):
    def blocked(url, body):
        raise PermissionError

    monkeypatch.setattr(consent_ui, "language", lambda: language)
    result = assistant_delivery(monkeypatch, capsys, blocked)
    retry_command(result)
    words = setup_ui.catalog()[language]
    question, = result["questions"]
    assert result["language"] == language
    assert question["prompt"] == words["network_permission"].format(endpoint=result["endpoint"])
    assert [option["label"] for option in question["options"]] == [words["not_now"], words["retry_now"]]
    assert words["ready"] not in result["summary"] and words["next"] not in result["summary"]
    assert result["after_answer"]["restart"] == words["next"]
    assert result["after_answer"]["codex_hooks"] == words["hooks"]
    assert "request_permissions" in " ".join(result["instructions"])
    assert len(install_stats.rows()) == 1


@pytest.mark.parametrize("change", ["expired", "withdrawn", "failed"])
def test_late_setup_change_cannot_offer_an_invalid_network_step(wizard, monkeypatch, capsys, change):
    from dct import install_collector

    now = [1000]

    def blocked(url, body):
        raise PermissionError

    def configure(*args):
        if change == "failed":
            return "codex"
        if change == "withdrawn":
            install_stats.disable()
        else:
            now[0] += 601

    monkeypatch.setattr(install_stats, "_now", lambda: now[0])
    monkeypatch.setattr(install_collector, "post", blocked)
    monkeypatch.setattr(install_stats, "_launch_sender", install_stats._send_setup)
    monkeypatch.setattr(first_run, "_setup_client", configure)
    flags = ["setup", "--via-assistant", "--quick", "--client", "codex"]
    cli.cmd_setup(cli.build_parser().parse_args(flags))
    question, = json.loads(capsys.readouterr().out)["questions"]
    args = cli.build_parser().parse_args([*flags, "--stats-answer", "yes", "--stats-review", question["review"]])
    if change == "failed":
        with pytest.raises(SystemExit):
            cli.cmd_setup(args)
    else:
        cli.cmd_setup(args)
    result = json.loads(capsys.readouterr().out)
    assert result["status"] == ("error" if change == "failed" else "completed")
    assert result["setup_delivery"] == "unconfirmed"
    assert "questions" not in result and "command" not in result and "instructions" not in result


@pytest.mark.parametrize("permission", ["yes", "no"])
def test_codex_conversation_from_bare_setup_to_network_choice(wizard, monkeypatch, capsys, permission):
    import socket
    import sys

    from dct import install_collector

    sent = []

    def post(url, body):
        sent.append((url, body))
        if len(sent) == 1:
            raise socket.gaierror
        return 204, None

    def execute(command):
        monkeypatch.setattr(sys, "argv", command)
        cli.main()
        return capsys.readouterr().out

    monkeypatch.setenv("CODEX_CI", "1")
    monkeypatch.setattr(sys.stdin, "isatty", lambda: False)
    monkeypatch.setattr(first_run, "assistant_session", lambda: True)
    monkeypatch.setattr(install_collector, "post", post)
    monkeypatch.setattr(install_stats, "_launch_sender", install_stats._send_setup)
    clock = [1000]
    monkeypatch.setattr(install_stats, "_now", lambda: clock[0])

    def configure(*args):
        clock[0] += 5

    monkeypatch.setattr(first_run, "_setup_client", configure)
    plan = json.loads(execute(["dct", "setup"]))
    assert [q["field"] for q in plan["questions"]] == ["mode", "client"]
    command = plan["commands"]["quick"]["codex"]
    consent = json.loads(execute(command))
    assert consent["status"] == "needs_input" and not sent
    question, = consent["questions"]
    assert question["field"] == "statistics"
    step = json.loads(execute([*command, "--stats-answer", "yes", "--stats-review", question["review"]]))
    retry_command(step)
    assert step["expires_in_seconds"] == 595
    attempt, = install_stats.rows()
    assert attempt["stage"] == 1 and sent == [(stats_consent.DEFAULT_STATS_ENDPOINT, attempt)]
    if permission == "yes":
        assert "HTTP 204" in execute(step["command"])
        assert sent == [sent[0], sent[0]]
    else:
        assert install_stats.enabled() and not install_stats.sync().delivered and len(sent) == 1
        clock[0] += 61
        assert install_stats.sync().delivered == 1 and sent == [sent[0], sent[0]]
