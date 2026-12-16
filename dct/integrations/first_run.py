"""First installation for an existing host, with shared project configuration."""

import getpass
import json
import os
import re
import shutil
import sys
import tomllib
import warnings
from importlib.util import find_spec
from pathlib import Path

import sqlalchemy as sa

from dct import install_stats, paths
from dct.config import load_config
from dct.core.engine import bootstrap_engine
from dct.core.gitinfo import git_common_dir, git_toplevel
from dct.core.projects import create_project, get_project_by_path
from dct.db import ensure_sqlite_dir, get_engine
from dct.integrations.base import (
    atomic_write,
    insert_toml_fields,
    installed_executable,
    read_exact_text,
)
from dct.integrations.doctor import configured_runtimes, runtime_checks, setup_extras
from dct.integrations.manager import get_integration, install_integration
from dct.integrations.stats_consent import configure as _configure_statistics


def select_clients(choice):
    if choice == "both":
        return install_stats.CLIENTS
    if choice:
        return (choice,)
    homes = {"claude": Path(os.environ.get("CLAUDE_CONFIG_DIR", Path.home() / ".claude")),
             "codex": Path(os.environ.get("CODEX_HOME", Path.home() / ".codex"))}
    detected = [name for name in install_stats.CLIENTS if shutil.which(name) or homes[name].is_dir()]
    if len(detected) == 1:
        return detected
    if not sys.stdin.isatty():
        raise ValueError("Choose --client claude, codex or both")
    print("Configure Claude Code, Codex or both? [claude/codex/both]")
    choice = input().strip().lower()
    if choice not in (*install_stats.CLIENTS, "both"):
        raise ValueError("Choose --client claude, codex or both")
    return select_clients(choice)


def register_directory(engine, directory, slug):
    existing = get_project_by_path(engine, os.fspath(directory))
    if not existing:
        common = git_common_dir(directory)
        top = git_toplevel(directory) if common else None
        if top and Path(common).name == ".git" and Path(top) != Path(common).parent:
            main_directory = Path(common).parent / directory.relative_to(top)
            existing = get_project_by_path(engine, str(main_directory))
            if not existing:
                raise ValueError(f"Register this project from its main checkout at {main_directory}.")
            print(f"Use the explicit project slug {existing['slug']} from this linked worktree.")
    if existing:
        if slug and slug != existing["slug"]:
            raise ValueError(f"This directory already belongs to '{existing['slug']}'")
        return existing
    slug = slug or directory.name
    return create_project(engine, slug=slug, name=slug, path=str(directory), restore_deleted=False)


def _database_text(original, url):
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
    raise ValueError("Cannot safely edit this TOML layout. Set [database].url in the config file and rerun quick setup.")


def _database_summary(raw):
    if raw.lower().startswith("postgresql") and "://" in raw:
        address = raw.split("://", 1)[1]
        credentials, separator, _ = address.rpartition("@")
        if separator and any(c in credentials for c in "@/\\?#"):
            return "PostgreSQL (ambiguous address, percent-encode special characters in credentials)"
    try:
        url = sa.engine.make_url(raw)
        if url.get_backend_name() == "sqlite":
            return f"SQLite ({paths.sqlite_database_path(raw) or 'memory'})"
        if url.get_backend_name() == "postgresql":
            return f"PostgreSQL ({url.host or 'local socket'}, database {url.database or 'default'})"
    except (ValueError, sa.exc.ArgumentError):
        pass
    return "configured database"


def _postgres_url():
    print("Enter the PostgreSQL URL, e.g. postgresql://user:password@host/database. Input is hidden.")
    with warnings.catch_warnings():
        warnings.simplefilter("error", getpass.GetPassWarning)
        try:
            raw = getpass.getpass("PostgreSQL URL: ")
        except getpass.GetPassWarning:
            raise ValueError("A terminal with hidden input is required for PostgreSQL credentials.") from None
    try:
        url = sa.engine.make_url(raw)
        if url.drivername not in ("postgresql", "postgresql+psycopg"):
            raise ValueError
        return url.set(drivername="postgresql+psycopg").render_as_string(hide_password=False)
    except (ValueError, sa.exc.ArgumentError):
        raise ValueError("Enter a valid postgresql:// or postgresql+psycopg:// connection URL.") from None


def _configure_database(advanced):
    current = load_config().database_url
    summary = _database_summary(current)
    if os.environ.get("DCT_DATABASE_URL"):
        print(f"Using {summary} from DCT_DATABASE_URL. Unset it to change the saved database in advanced setup.")
        return
    print(f"Current database: {summary}")
    if not advanced:
        return
    if not sys.stdin.isatty():
        raise ValueError("Advanced database configuration needs an interactive terminal. Use --quick with an existing configuration.")
    backend = input("Database [keep/sqlite/postgresql, default keep]: ").strip().lower()
    if backend in ("", "keep"):
        return
    if backend == "postgresql":
        setup_extras("postgresql+psycopg://")
        url = _postgres_url()
    elif backend == "sqlite":
        default = paths.sqlite_database_path(current) or paths.default_db_path()
        selected = input(f"SQLite file [{default}]: ").strip()
        url = paths.sqlite_url(Path(selected or default).expanduser().resolve())
    else:
        raise ValueError("Choose keep, sqlite or postgresql.")
    path = paths.default_config_path()
    before = read_exact_text(path) if path.exists() else ""
    updated = _database_text(before, url)
    if backend == "postgresql" and path.exists() and os.name == "posix" and path.stat().st_mode & 0o077:
        raise ValueError("Make the DCT config file accessible only to your account before saving PostgreSQL connection details.")
    engine = None
    try:
        ensure_sqlite_dir(url)
        engine = get_engine(url)
        with engine.connect() as conn:
            conn.exec_driver_sql("SELECT 1")
    except (sa.exc.SQLAlchemyError, ValueError, ImportError, OSError):
        raise ValueError("Database connection failed. Check the address, credentials and database access. The saved configuration is unchanged.") from None
    finally:
        if engine is not None:
            engine.dispose()
    if (read_exact_text(path) if path.exists() else "") != before:
        raise ValueError("The DCT config changed during setup. Rerun setup to use the new settings.")
    atomic_write(path, updated)
    print(f"Verified database connection. Configuration: {path}")


def setup(args):
    advanced = args.advanced
    if advanced is None and sys.stdin.isatty():
        mode = input("Installation [quick/advanced, default quick]: ").strip().lower()
        if mode not in ("", "quick", "advanced"):
            raise ValueError("Choose quick or advanced.")
        advanced = mode == "advanced"
    clients = select_clients(args.client)
    if "claude" in clients:
        from dct.integrations.claude import require_default_profile

        require_default_profile()
    directory = Path.cwd().resolve()
    executable = installed_executable()
    if not executable:
        raise ValueError("Cannot find dct. Restore the launcher or add the installation's scripts directory to PATH.")
    if find_spec("mcp") is None:
        raise ValueError("The MCP runtime is missing. Install the mcp extra in this Python environment.")
    if not shutil.which("dct"):
        print("The dct command is missing from PATH. Restore the public launcher with your package manager.",
              file=sys.stderr)
    _configure_statistics(args.statistics, args.stats_endpoint, clients)
    _configure_database(advanced)
    extras = setup_extras(load_config().database_url)
    try:
        engine = bootstrap_engine()
    except (sa.exc.SQLAlchemyError, ImportError, ValueError):
        raise ValueError("Could not open or initialize the configured database. Check the DCT database settings and access permissions.") from None
    try:
        project = register_directory(engine, directory, args.slug)
    finally:
        engine.dispose()
    print(f"Using project {project['slug']} at {project['path']}")
    incomplete = []
    for client in clients:
        try:
            problem = _setup_client(client, executable, extras)
        except (OSError, ValueError) as exc:
            print(f"{client}: {exc}", file=sys.stderr)
            problem = client
        if problem:
            incomplete.append(problem)
    if incomplete:
        raise ValueError(f"Setup incomplete for {', '.join(incomplete)}. Correct the diagnostics and rerun setup.")
    print("Ask your assistant to add a task, then look it up by its returned ID.")


def _setup_client(client, executable, extras):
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
        if check["check"] == "hook_dependencies" and check["status"] == "error":
            print(f"{client}: hook warning. {check['message']}")
            print(f"Install the missing tools or repair the hook runtime, then run dct doctor --client {client}.")
        else:
            print(f"{client}: {check['message']}")
        if check.get("remedy"):
            print(check["remedy"])
    if errors == {"hook_dependencies"}:
        print(f"{client}: MCP and skills installed. Some hooks require attention.")
        return f"{client} (hooks)"
    if errors:
        return client
    print(f"{client}: installed. Reopen the client in the project directory.")
    if client == "codex":
        print("Review hook trust in /hooks before relying on automation.")
    return None
