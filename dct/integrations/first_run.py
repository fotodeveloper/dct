"""First installation for an existing host, with shared project configuration."""

import getpass
import io
import ipaddress
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import tomllib
import warnings
from contextlib import redirect_stdout
from importlib.util import find_spec
from pathlib import Path

import sqlalchemy as sa

from dct import __version__, install_stats, paths, privacy
from dct.config import load_config
from dct.core.engine import bootstrap_engine
from dct.core.gitinfo import git_common_dir, git_toplevel
from dct.core.projects import create_project, get_project_by_path
from dct.db import UnsupportedSQLite, ensure_sqlite_dir, get_engine
from dct.integrations import consent_ui, setup_ui
from dct.integrations.base import (
    atomic_write,
    insert_toml_fields,
    installed_executable,
    missing_hook_tools,
    read_exact_text,
)
from dct.integrations.doctor import configured_runtimes, runtime_checks, setup_extras
from dct.integrations.manager import get_integration, install_integration
from dct.integrations.stats_consent import (
    assistant_offer,
    assistant_session,
    human_terminal,
    record_assistant_answer,
)
from dct.integrations.stats_consent import configure as _configure_statistics

SETUP_ERRORS = (OSError, ValueError, sa.exc.SQLAlchemyError, sqlite3.Error, UnsupportedSQLite, EOFError)


def detected_clients():
    homes = {"claude": Path(os.environ.get("CLAUDE_CONFIG_DIR", Path.home() / ".claude")),
             "codex": Path(os.environ.get("CODEX_HOME", Path.home() / ".codex"))}
    return [name for name in install_stats.CLIENTS if shutil.which(name) or homes[name].is_dir()]


def _database_selected(args):
    return (args.keep_database or args.sqlite_default or args.sqlite_file is not None
            or args.pg_service is not None or args.pg_database is not None or args.pg_dialog)


def _assistant_plan(args):
    source = "environment" if os.environ.get("DCT_DATABASE_URL") else (
        "config" if paths.default_config_path().is_file() else "default")
    try:
        backend = sa.engine.make_url(load_config().database_url).get_backend_name()
    except (ValueError, sa.exc.ArgumentError, TypeError):
        backend = "invalid"
    detected = detected_clients()
    language = consent_ui.language()
    words = setup_ui.catalog()[language]
    selected_mode = None if args.advanced is None else ("advanced" if args.advanced else "quick")
    database = {"backend": backend if backend in ("sqlite", "postgresql", "invalid") else "other", "source": source}
    if source == "environment":
        database["message"] = words["env"]
    existing = source != "default" or paths.default_db_path().exists()
    questions = setup_ui.assistant_questions(words, selected_mode, args.client, existing)
    if args.advanced and args.client and not _database_selected(args):
        questions.append(setup_ui.assistant_database(words, existing, source == "environment", _dialog_available(), args.client))
    return {
        "status": "needs_input",
        "language": language,
        "questions": questions,
        "next_steps": setup_ui.next_steps(words, install_stats.CLIENTS),
        "detected_clients": detected,
        "clients": [*install_stats.CLIENTS, "both"],
        "selected_client": args.client,
        "selected_mode": selected_mode,
        "database": database,
        "instructions": [
            "Ask the missing mode and client questions together in the user's language. Preserve explicit choices.",
            "If database.message is present, explain it. Never unset an override or read its value.",
            "Quick keeps the existing database or creates local SQLite. Both integrations share the same project data.",
            "Advanced lets the user choose a SQLite file or their own PostgreSQL server. DCT_DATABASE_URL overrides saved settings.",
            "Run the matching command yourself in the project directory. Reuse the installer with the same flags if dct is not on PATH.",
            "Keep advanced setup in this conversation. Run commands.advanced for the chosen client to get the database question.",
            "When field=database is present, ask it, then ask only the chosen option's nested choices. Never guess a database.",
            "Run commands.advanced again with the selected flag and any required argument as a separate, safely quoted value.",
            "For PostgreSQL, offer existing access, parameters without a password or private entry. Never request a URL or password in chat.",
            ("With existing access, propose a known service or database and confirm the exact target before setup creates tables. "
            "Never scan servers, print environment variables, inspect credential files or assume that a separate MCP connection is available to DCT."),
            ("Use --pg-service NAME or --pg-database NAME with optional --pg-host HOST, --pg-user USER and --pg-port PORT. "
            "Unspecified fields use PostgreSQL defaults. Prefer existing authentication. Never put passwords in arguments."),
            ("If needed, offer private password entry with --pg-user and --pg-prompt-password, or private URL entry when listed. "
            "If the option says personal_terminal, let the user run the command in their own terminal. Stop on cancellation."),
            "The dialog needs macOS desktop access. If sandboxed, request access for this setup command in the conversation.",
            "Confirm any database switch first. Switching does not move existing data.",
            "If the command returns a statistics question, ask it separately in this conversation. Never answer for the user.",
            "Only on an explicit request to withdraw consent run dct install-stats off.",
            "Read each --via-assistant response as one JSON object. Ask every needs_input question before restarting.",
            "After successful setup restart the client and verify a task by ID in a fresh session. Check Codex hook trust in /hooks.",
        ],
        "commands": {mode: {name: ["dct", "setup", "--via-assistant", f"--{mode}", "--client", name]
                            for name in (*install_stats.CLIENTS, "both")} for mode in ("quick", "advanced")},
    }


def select_clients(choice, *, words=None, back=False):
    if choice == "both":
        return install_stats.CLIENTS
    if choice:
        return (choice,)
    detected = detected_clients()
    if len(detected) == 1:
        return detected
    if not sys.stdin.isatty():
        raise ValueError("Choose --client claude, codex or both")
    return select_clients(setup_ui.client(words or setup_ui.strings(), detected, back))


def register_directory(engine, directory, slug, words=None):
    words = words or setup_ui.catalog()["en"]
    existing = get_project_by_path(engine, os.fspath(directory))
    if not existing:
        common = git_common_dir(directory)
        top = git_toplevel(directory) if common else None
        if top and Path(common).name == ".git" and Path(top) != Path(common).parent:
            main_directory = Path(common).parent / directory.relative_to(top)
            existing = get_project_by_path(engine, str(main_directory))
            if not existing:
                raise ValueError(f"{words['main']} {main_directory}")
            print(words["worktree"].format(slug=existing["slug"]))
    if existing:
        if slug and slug != existing["slug"]:
            raise ValueError(f"{words['slug']} ({existing['slug']})")
        return existing
    slug = slug or directory.name
    return create_project(engine, slug=slug, name=slug, path=str(directory), restore_deleted=False)


def _database_text(original, url, words):
    data = tomllib.loads(original)
    section = data.setdefault("database", {})
    old_url = section.get("url")
    if old_url == url:
        return original
    section["url"] = url
    value = json.dumps(url, ensure_ascii=False)
    if old_url is None:
        candidate = insert_toml_fields(original, ("database",), {"url": url})
        try:
            if tomllib.loads(candidate) == data:
                return candidate
        except tomllib.TOMLDecodeError:
            pass
    else:
        # A candidate may come from an unrelated key, a comment or a multiline
        # string. Accept it only when the parsed document differs at database.url alone.
        for match in re.finditer(r'''"(?:\\.|[^"\\\r\n])*"|'[^'\r\n]*' ''', original, re.VERBOSE):
            try:
                if tomllib.loads("v=" + match[0])["v"] == old_url:
                    candidate = original[:match.start()] + value + original[match.end():]
                    if tomllib.loads(candidate) == data:
                        return candidate
            except tomllib.TOMLDecodeError:
                continue
    raise ValueError(words["config_error"])


def _database_summary(raw, words=None):
    if raw.lower().startswith("postgresql") and "://" in raw:
        address = raw.split("://", 1)[1]
        credentials, separator, _ = address.rpartition("@")
        if separator and any(c in credentials for c in "@/\\?#"):
            return words["bad_url"] if words else "PostgreSQL (ambiguous address, percent-encode special characters in credentials)"
    try:
        url = sa.engine.make_url(raw)
        if url.get_backend_name() == "sqlite":
            return f"SQLite ({paths.sqlite_database_path(raw) or 'memory'})"
        if url.get_backend_name() == "postgresql":
            return "PostgreSQL" if words else f"PostgreSQL ({url.host or 'local socket'}, database {url.database or 'default'})"
    except (ValueError, sa.exc.ArgumentError):
        pass
    return words["config_error"] if words else "configured database"


def _hidden_input(prompt, words):
    with warnings.catch_warnings():
        warnings.simplefilter("error", getpass.GetPassWarning)
        try:
            return getpass.getpass(prompt)
        except getpass.GetPassWarning:
            raise ValueError(words["private"]) from None


def _postgres_url(words):
    print(words["hidden"])
    raw = _hidden_input(f"{words['password']} [<] {words['back']}: ", words)
    if raw.strip() == "<":
        raise consent_ui.Back
    try:
        return _normalize_postgres_url(raw, words)
    except ValueError:
        print(words["bad_url"])
        return None


def _normalize_postgres_url(raw, words):
    try:
        if not raw.isprintable():
            raise ValueError
        url = sa.engine.make_url(raw)
        if url.drivername not in ("postgresql", "postgresql+psycopg"):
            raise ValueError
        return url.set(drivername="postgresql+psycopg").render_as_string(hide_password=False)
    except (ValueError, TypeError, sa.exc.ArgumentError):
        raise ValueError(words["bad_url"]) from None


_DIALOG_SCRIPT = '''
on run argv
    set reply to display dialog (item 1 of argv) default answer "" with title "DCT — PostgreSQL" giving up after 240
    if gave up of reply then return ""
    return text returned of reply
end run
'''


def _dialog_available():
    return sys.platform == "darwin" and os.path.isfile("/usr/bin/osascript")


def _dialog_value(prompt, words):
    if not _dialog_available():
        raise ValueError(words["dialog_failed"])
    try:
        result = subprocess.run(
            ["/usr/bin/osascript", "-e", _DIALOG_SCRIPT, f"{prompt}\n\n{words['pg_visible']}"],
            stdin=subprocess.DEVNULL, capture_output=True, encoding="utf-8", timeout=250, check=False,
        )
    except (OSError, UnicodeError, subprocess.SubprocessError):
        raise ValueError(words["dialog_failed"]) from None
    if result.returncode or not result.stdout.strip():
        raise ValueError(words["dialog_failed"])
    return result.stdout.removesuffix("\n")


def _dialog_url(words):
    return _normalize_postgres_url(_dialog_value(words["pg_dialog_prompt"], words), words)


def _postgres_parameters(args, words):
    for name in (args.pg_database, args.pg_user):
        if name is not None and not re.fullmatch(r"[\w.\-]+", name):
            raise ValueError(words["pg_invalid"])
    host = args.pg_host
    if host is not None and not re.fullmatch(r"[a-zA-Z0-9._-]+", host):
        try:
            if "%" in host:
                raise ValueError
            ipaddress.IPv6Address(host)
        except ValueError:
            raise ValueError(words["pg_invalid"]) from None
    port = args.pg_port
    if port is not None and not (re.fullmatch(r"[0-9]{1,5}", port) and 1 <= int(port) <= 65535):
        raise ValueError(words["pg_invalid"])
    password = None
    if args.pg_prompt_password:
        if not args.pg_user:
            raise ValueError(words["pg_invalid"])
        if _dialog_available():
            password = _dialog_value(words["pg_secret"], words)
        elif not args.via_assistant and human_terminal():
            password = _hidden_input(words["pg_secret"] + " ", words)
        if not password or not password.isprintable():
            raise ValueError(words["pg_terminal"])
    url = sa.URL.create("postgresql+psycopg", username=args.pg_user, password=password, host=host,
                        port=int(port) if port else None, database=args.pg_database)
    return url.render_as_string(hide_password=False)


def _selected_database(args, words):
    if args.keep_database:
        return None
    if os.environ.get("DCT_DATABASE_URL"):
        raise ValueError(words["env"])
    if args.pg_database is not None:
        return _prepare_database(_postgres_parameters(args, words), "postgresql", words)
    if args.pg_service is not None:
        if not re.fullmatch(r"[a-zA-Z0-9_][a-zA-Z0-9_.-]{0,62}", args.pg_service):
            raise ValueError(words["invalid_service"])
        url = sa.URL.create("postgresql+psycopg", query={"service": args.pg_service})
        return _prepare_database(url.render_as_string(), "postgresql", words)
    if args.pg_dialog:
        return _prepare_database(_dialog_url(words), "postgresql", words)
    if args.sqlite_default:
        path = paths.default_db_path()
    elif args.sqlite_file and args.sqlite_file.strip() and args.sqlite_file.isprintable() and "://" not in args.sqlite_file:
        path = Path(args.sqlite_file)
    else:
        raise ValueError(words["invalid_file"])
    try:
        url = paths.sqlite_url(path.expanduser().resolve())
    except (ValueError, RuntimeError, OSError):
        raise ValueError(words["invalid_file"]) from None
    return _prepare_database(url, "sqlite", words)


def _database_change(current, backend, words):
    if backend == "postgresql":
        while not (url := _postgres_url(words)):
            pass
    else:
        default = paths.sqlite_database_path(current) or paths.default_db_path()
        print(f"\n{words['file']}\n  {default}\n")
        print(f"  [Enter] {words['file_hint']}\n  [<] {words['back']}")
        selected = input(f"\n{words['file_prompt']}: ").strip()
        if selected == "<":
            raise consent_ui.Back
        url = paths.sqlite_url(Path(selected or default).expanduser().resolve())
    return _prepare_database(url, backend, words)


def _prepare_database(url, backend, words):
    path = paths.default_config_path()
    before = read_exact_text(path) if path.exists() else ""
    updated = _database_text(before, url, words)
    if backend == "postgresql" and path.exists() and os.name == "posix" and path.stat().st_mode & 0o077:
        raise ValueError(words["private"])
    if backend == "postgresql":
        try:
            setup_extras(url)
        except ValueError:
            raise ValueError(words["extra"]) from None
    return path, before, updated, url


def _save_database(change, words):
    path, before, updated, url = change
    engine = None
    try:
        ensure_sqlite_dir(url)
        engine = get_engine(url)
        with engine.connect() as conn:
            conn.exec_driver_sql("SELECT 1")
    except (sa.exc.SQLAlchemyError, ValueError, ImportError, OSError):
        raise ValueError(words["connection"]) from None
    finally:
        if engine is not None:
            engine.dispose()
    if (read_exact_text(path) if path.exists() else "") != before:
        raise ValueError(words["changed"])
    atomic_write(path, updated)
    print(f"{words['confirmed']} - {path}")


def _explain_database_override(words, advanced):
    setup_ui.explain(words["env"])
    if advanced:
        setup_ui.explain(words["env_change"])
    print()


def _configure_database(advanced, *, words=None, back=False, defer=False):
    words = words or setup_ui.catalog()["en"]
    current = load_config().database_url
    existing = paths.default_config_path().is_file() or paths.default_db_path().exists()
    if existing or os.environ.get("DCT_DATABASE_URL"):
        print(f"\n{words['current']} - {_database_summary(current, words)}")
    if os.environ.get("DCT_DATABASE_URL"):
        _explain_database_override(words, advanced)
        return None
    if not advanced:
        return None
    if not sys.stdin.isatty():
        raise ValueError("Advanced database configuration needs an interactive terminal. Use --quick with an existing configuration.")
    while True:
        backend = setup_ui.backend(words, existing, back)
        if backend == "keep":
            return None
        try:
            change = _database_change(current, backend, words)
        except consent_ui.Back:
            continue
        if defer:
            return change
        return _save_database(change, words)


def _agent_statistics_question(clients):
    offer = assistant_offer(clients)
    if not offer:
        return None
    return {
        "status": "needs_input", "language": offer.locale,
        "questions": [offer.question()],
        "instructions": [
            "Show the complete summary. Ask the supplied choices separately in this conversation.",
            "For details show the details text and offer the policy command when listed. Then ask again.",
            ("Only after an explicit answer repeat the same setup command with --stats-answer yes, no or later "
             "and --stats-review followed by the review value. Later defers for seven calendar days. "
             "For an explicit skip use skip without scheduling a reminder."),
            "Never infer consent, default to yes, or pass conversation text to DCT.",
            "After yes, ask any network_permission question separately. Wait for the answer before finishing.",
            "If the user requests withdrawal later, run dct install-stats off.",
        ],
    }


def _network_step(words, clients, token, remaining):
    return {
        "status": "needs_input",
        "configured": True,
        "questions": [setup_ui.network_question(words, privacy.ENDPOINT)],
        "instructions": [
            "Ask questions[0] separately now in the conversation. Wait for an explicit answer before restart or diagnostics.",
            "No, skip or silence means no command. Leave consent and automatic retries unchanged.",
            ("Only after Yes, use the host's temporary network permission prompt (request_permissions when available). "
             "Explain the actual scope. Prefer a single command. If limited to a turn, use it only for this retry. "
             "Never request session or permanent access or disable the sandbox."),
            ("Only if granted, run command once in this profile. Do not rerun setup or sync. "
             "If unavailable, denied or expired, leave the report queued. Report success only on HTTP 204."),
            "After the decision, give the steps in after_answer. Do not display the local retry token in chat.",
        ],
        "setup_delivery": "network_permission",
        "endpoint": privacy.ENDPOINT,
        "expires_in_seconds": remaining,
        "command": ["dct", "install-stats", "retry-setup", token],
        "after_answer": setup_ui.next_steps(words, clients),
    }


def _settings(args, words, interactive, agent, response):
    current = load_config().database_url
    existing = bool(os.getenv("DCT_DATABASE_URL")) or paths.default_config_path().is_file() or paths.default_db_path().exists()
    ask_mode = interactive and args.advanced is None
    ask_client = interactive and not args.client and len(detected_clients()) != 1
    advanced = args.advanced
    step = "mode"
    history = []
    navigation = {"words": words, "invalid": words["invalid"]} if interactive else None
    while True:
        try:
            if step == "mode":
                if ask_mode:
                    advanced = setup_ui.mode(words, existing)
                    history.append(step)
                step = "clients"
            if step == "clients":
                clients = select_clients(args.client, words=words, back=bool(history))
                if "claude" in clients:
                    from dct.integrations.claude import require_default_profile
                    try:
                        require_default_profile()
                    except ValueError:
                        if not interactive:
                            raise
                        raise ValueError(words["claude_profile"]) from None
                if ask_client:
                    history.append(step)
                step = "database"
            if step == "database":
                change = None
                if agent and not args.stats_answer:
                    question = _agent_statistics_question(clients)
                    if question:
                        response.update(question)
                        return None
                if _database_selected(args):
                    change = _selected_database(args, words)
                elif advanced:
                    change = _configure_database(advanced, words=words, back=bool(history), defer=True)
                    if not os.getenv("DCT_DATABASE_URL"):
                        history.append(step)
                elif os.getenv("DCT_DATABASE_URL"):
                    _explain_database_override(words, False)
                step = "statistics"
            if navigation is not None:
                navigation["back"] = words["back"] if history else ""
            token = None
            if args.stats_answer:
                token = record_assistant_answer(clients, args.stats_answer, args.stats_review, words)
                if token:
                    delivery = install_stats.setup_delivery(token)
                    if delivery == "confirmed":
                        response.update(setup_delivery=delivery, http_status=204)
                    else:
                        response["setup_delivery"] = "unconfirmed"
            elif not agent:
                _configure_statistics(args.statistics, args.stats_endpoint, clients, navigation=navigation)
            if change:
                _save_database(change, words)
                current = change[-1]
            return clients, current, token
        except consent_ui.Back:
            step = history.pop()


def setup(args):
    response = {}
    if not args.via_assistant and not (args.stats_answer and assistant_session()):
        _setup(args, response)
        if response:
            print(json.dumps(response, indent=2))
        return

    # Database setup and client adapters can emit localized diagnostics before the final summary.
    output = io.StringIO()
    try:
        with redirect_stdout(output):
            _setup(args, response)
    except SETUP_ERRORS as exc:
        words = setup_ui.strings(agent=True)
        message = str(exc) if isinstance(exc, ValueError) else words["stopped"]
        response.update(status="error", error=message)
        raise
    finally:
        if response.get("status"):
            if summary := output.getvalue().strip():
                response["summary"] = summary
            print(json.dumps(response))


def _setup(args, response):
    agent = args.via_assistant or assistant_session()
    if (agent or args.assistant) and (args.statistics is not None or args.stats_endpoint is not None):
        raise ValueError("Use the separate statistics question for consent. Do not set statistics flags or a destination.")
    selected = _database_selected(args)
    if args.pg_database is None and (args.pg_prompt_password or any(
        value is not None for value in (args.pg_user, args.pg_port, args.pg_host)
    )):
        raise ValueError("PostgreSQL connection parameters require --pg-database.")
    if selected and not (args.advanced and args.client):
        raise ValueError("Database selection requires --advanced and --client.")
    needs_database = args.advanced and not selected
    responding = args.stats_answer is not None or args.stats_review is not None
    if responding and not (agent and not args.assistant and args.stats_answer and args.stats_review
                           and args.client and args.advanced is not None and not needs_database):
        raise ValueError("Answer the current assistant statistics question with its review value.")
    if args.assistant or (agent and (args.advanced is None or not args.client or needs_database)) or (
        needs_database and not sys.stdin.isatty() and args.statistics is None and args.stats_endpoint is None
    ) or (
        not sys.stdin.isatty() and args.advanced is None and not args.client and not args.slug
        and args.statistics is None and args.stats_endpoint is None
    ):
        response.update(_assistant_plan(args))
        return
    interactive = sys.stdin.isatty() and not agent
    localized = interactive or agent
    words = setup_ui.strings(agent=agent) if localized else setup_ui.catalog()["en"]
    if interactive:
        print(f"\nDCT {__version__}\n")
        setup_ui.explain(words["intro"])
    directory = Path.cwd().resolve()
    executable = installed_executable()
    if not executable or find_spec("mcp") is None:
        raise ValueError(words["runtime"])
    if not shutil.which("dct"):
        print(words["path_failed"], file=sys.stderr)
    settings = _settings(args, words, interactive, agent, response)
    if not settings:
        return
    clients, database, token = settings
    try:
        extras = setup_extras(database)
    except ValueError:
        if not interactive:
            raise
        raise ValueError(words["extra" if database.startswith("postgresql") else "config_error"]) from None
    try:
        engine = bootstrap_engine()
    except (sa.exc.SQLAlchemyError, ImportError, OSError):
        raise ValueError(words["connection"]) from None
    try:
        project = register_directory(engine, directory, args.slug, words)
    finally:
        engine.dispose()
    if not localized:
        print(f"Using project {project['slug']} at {project['path']}")
    incomplete = []
    for client in clients:
        try:
            problem = _setup_client(client, executable, extras, words, localized)
        except (OSError, ValueError) as exc:
            print(f"{client}: {words['client_error']} dct doctor --client {client}", file=sys.stderr)
            if not localized:
                print(str(exc), file=sys.stderr)
            problem = client
        if problem:
            incomplete.append(problem)
    if incomplete:
        raise ValueError(f"{words['client_error']} dct doctor ({', '.join(incomplete)})")
    if not localized:
        print("Ask your assistant to add a task, then look it up by its returned ID.")
        return
    status = None
    if interactive or args.stats_answer in ("yes", "no", "later"):
        try:
            status = "on" if install_stats.consent_status() == "enabled" else "off"
        except (OSError, sqlite3.Error):
            status = "unknown"
    database_label = _database_summary(database, words)
    if token and status == "on" and response["setup_delivery"] != "confirmed":
        delivery, remaining = install_stats.setup_delivery_state(token)
        if delivery == "network_permission":
            response.update(_network_step(words, clients, token, remaining))
        elif delivery == "confirmed":
            response.update(setup_delivery=delivery, http_status=204)
    pending = response.get("status") == "needs_input"
    setup_ui.summary(words, project["slug"], database_label, clients, status, pending_network=pending)
    if args.via_assistant or args.stats_answer:
        response.setdefault("status", "completed")
        response.update(language=consent_ui.language(), project=project["slug"],
                        database=database_label, clients=list(clients), statistics=status)


def _setup_client(client, executable, extras, words, localized):
    adapter = get_integration(client)
    adapter.server_command = executable
    result = install_integration(adapter)
    runtimes, diagnostics = configured_runtimes(client)
    for interpreter, environment in runtimes:
        diagnostics.extend(runtime_checks(interpreter, environment, extras=extras))
    errors = set()
    for check in [*result["checks"], *diagnostics]:
        if check["status"] == "ok":
            continue
        if check["status"] == "error":
            errors.add(check["check"])
        if localized:
            if check["check"] == "hooks_trust" and check["status"] == "warning":
                continue
            if check["check"] == "hook_dependencies":
                missing = missing_hook_tools()
                if client == "claude" and not shutil.which("dct"):
                    missing.append("dct")
                if missing:
                    print(words["missing"], ", ".join(missing))
            print(f"{client} - {words['warning']} ({check['check']}) - dct doctor --client {client}")
        elif check["check"] == "hook_dependencies" and check["status"] == "error":
            print(f"{client}: hook warning. {check['message']}")
            print(f"Install the missing tools or repair the hook runtime, then run dct doctor --client {client}.")
        else:
            print(f"{client}: {check['message']}")
        if not localized and check.get("remedy"):
            print(check["remedy"])
    if errors == {"hook_dependencies"}:
        print(f"{client}: {words['partial']}")
        return f"{client} (hooks)"
    if errors:
        return client
    if localized:
        return None
    print(f"{client}: installed. Reopen the client in the project directory.")
    if client == "codex":
        print("Review hook trust in /hooks before relying on automation.")
    return None
