"""CLI messages and files a user acts on: the missing-extra hints, the
PostgreSQL default of `dct init`, the exported changelog, the hint outside a
registered project and the top-level help."""

import builtins
import io
import os
import re
import sys
import tomllib
from argparse import Namespace

import pytest
import sqlalchemy as sa
from conftest import run_cli

from dct import cli, paths
from dct.core.changelog import add_entry
from dct.core.provenance import get_provenance, set_provenance
from dct.export import export_changelog_md
from dct.integrations import claude

# ── Missing extras: `dct server` and `dct web` ───────────────────────────────


class _NotInstalled:
    """Import finder that reports one module the way Python reports a package
    that is not installed (ModuleNotFoundError carrying its name)."""

    def __init__(self, name):
        self.name = name

    def find_spec(self, name, path=None, target=None):
        if name == self.name:
            raise ModuleNotFoundError(f"No module named {name!r}", name=name)


def _uninstall(monkeypatch, name, *importers):
    """Make `name` unavailable and forget the loaded modules that import it."""
    for loaded in list(sys.modules):
        if loaded in importers or loaded == name or loaded.startswith(f"{name}."):
            monkeypatch.delitem(sys.modules, loaded)
    monkeypatch.setattr(sys, "meta_path", [_NotInstalled(name), *sys.meta_path])


@pytest.fixture
def entry_point(monkeypatch):
    """`dct server` / `dct web` may set the process provenance (restored here)
    and must stop at the failed import: nothing is ever served."""
    def forbidden(*_args, **_kwargs):
        pytest.fail("a server was started although its import failed")

    monkeypatch.setattr(cli.os, "fork", forbidden, raising=False)
    monkeypatch.setattr(cli, "_spawn_windows_daemon", forbidden)
    previous = get_provenance()
    yield
    set_provenance(previous)


def test_server_without_the_mcp_library_names_this_distribution(entry_point, monkeypatch, capsys):
    """`dct` on PyPI is somebody else's package: following the hint must
    install dctracker, never a foreign distribution over the `dct` package."""
    _uninstall(monkeypatch, "mcp", "dct.mcp.server")
    with pytest.raises(SystemExit) as stop:
        run_cli(monkeypatch, ["server"])
    err = capsys.readouterr().err
    assert stop.value.code == 1
    assert "dctracker[mcp]" in err
    assert "dct[" not in err


@pytest.mark.parametrize("package", ["flask", "markdown"])
def test_web_start_without_the_web_extra_names_the_install_command(
        entry_point, monkeypatch, capsys, package):
    """The quickstart installs the mcp and pg extras only. The command keeps
    both: a tool reinstall with `web` alone would drop them."""
    _uninstall(monkeypatch, package, "dct.web.app", "dct.web.serializers")
    with pytest.raises(SystemExit) as stop:
        run_cli(monkeypatch, ["web", "start"])
    err = capsys.readouterr().err
    assert stop.value.code == 1
    assert "dctracker[web,mcp,pg]" in err
    assert cli._read_pidfile() is None


@pytest.mark.parametrize("missing", ["module", "name"])
@pytest.mark.parametrize(("argv", "importer", "module", "name"), [
    (["server"], "dct.mcp.server", "dct.integrations.install_measurement",
     "installation_middleware"),
    (["web", "start"], "dct.web.app", "dct.web.serializers", "to_iso"),
], ids=["server", "web"])
def test_an_unrelated_import_error_is_not_reported_as_a_missing_extra(
        entry_point, monkeypatch, capsys, argv, importer, module, name, missing):
    """A broken dct installation is no missing extra: the real cause surfaces
    and no reinstall that cannot help is recommended."""
    if missing == "module":
        _uninstall(monkeypatch, module, importer)
    else:
        monkeypatch.delattr(f"{module}.{name}")
        monkeypatch.delitem(sys.modules, importer)
    with pytest.raises(ImportError) as failure:
        run_cli(monkeypatch, argv)
    assert failure.value.name == module
    assert "dctracker[" not in capsys.readouterr().err


# ── `dct init`: the PostgreSQL default ───────────────────────────────────────


def _init_postgres(monkeypatch, engine, answer):
    """Run the wizard with the PostgreSQL backend and `answer` at the URL
    prompt; returns (the URL prompt, the URLs opened, the URL saved)."""
    answers = iter(["postgresql", answer, "n"])  # backend, URL, no project
    prompts, opened = [], []

    def reply(prompt=""):
        prompts.append(prompt)
        return next(answers)

    def open_engine(url):
        opened.append(url)
        return engine

    monkeypatch.setattr(cli.sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr(builtins, "input", reply)
    monkeypatch.setattr(cli, "get_engine", open_engine)
    monkeypatch.setattr(claude, "register_mcp", lambda _config: (True, "stubbed"))
    monkeypatch.setattr(claude, "install_hook", lambda _config=None: False)
    monkeypatch.setattr(claude, "install_skills", lambda _config=None: False)
    monkeypatch.setattr(claude, "install_reference",
                        lambda _config=None: {"status": "installed", "message": "stubbed"})
    cli.cmd_init(Namespace(wire_hooks=False, attach_snippet=False))
    config = tomllib.loads((paths.config_dir() / "dct.toml").read_text(encoding="utf-8"))
    return prompts[1], opened, config["database"]["url"]


def test_init_default_postgres_url_names_the_driver_the_pg_extra_installs(engine, monkeypatch):
    """A bare postgresql:// leaves the driver to SQLAlchemy, whose 2.0 line
    picks psycopg2; the pg extra ships psycopg 3. An explicit driver means the
    same database on every supported SQLAlchemy."""
    prompt, opened, saved = _init_postgres(monkeypatch, engine, "")
    url = sa.engine.make_url(saved)
    assert url.drivername == "postgresql+psycopg"
    assert url.get_dialect().driver == "psycopg"
    assert (url.host, url.port, url.database) == ("localhost", 5432, "dct")
    assert opened == [saved], "the tested connection is not the saved one"
    assert f"[{saved}]" in prompt, "the prompt offers another default than it uses"


def test_init_keeps_a_typed_postgres_url(engine, monkeypatch):
    typed = "postgresql+psycopg://db.example:5433/team"
    _prompt, opened, saved = _init_postgres(monkeypatch, engine, typed)
    assert (opened, saved) == ([typed], typed)


# ── `dct clog export --output` ───────────────────────────────────────────────


def _windows_text_defaults(monkeypatch):
    """Text files opened without an explicit encoding / newline behave as on a
    western Windows: cp1252, and "\\n" written as "\\r\\n"."""
    real_open = open

    def windows_open(file, mode="r", buffering=-1, encoding=None, errors=None, newline=None,
                     closefd=True, opener=None):
        if "b" not in mode:
            if encoding in (None, "locale"):
                encoding = "cp1252"
            if newline is None and "r" not in mode:
                newline = "\r\n"
        return real_open(file, mode, buffering, encoding, errors, newline, closefd, opener)

    monkeypatch.setattr(builtins, "open", windows_open)
    monkeypatch.setattr(io, "open", windows_open)  # pathlib opens through io


@pytest.mark.parametrize("entry", ["Zażółć gęślą jaźń → 🚀", "café", "plain ascii"],
                         ids=["outside-the-code-page", "inside-the-code-page", "ascii"])
def test_export_writes_the_same_utf8_file_on_every_platform(
        cli_engine, monkeypatch, tmp_path, entry):
    add_entry(cli_engine, "proj-a", "added", entry)
    expected = export_changelog_md(cli_engine, "proj-a")
    assert entry in expected
    target = tmp_path / "changelog.md"
    with monkeypatch.context() as patch:
        _windows_text_defaults(patch)
        run_cli(patch, ["clog", "export", "--project", "proj-a", "--output", str(target)])
    assert target.read_bytes() == expected.encode("utf-8")


# ── Outside a registered project ─────────────────────────────────────────────


@pytest.mark.parametrize(("argv", "flags"), [
    (["clog", "count"], ["--project", "-P"]),
    (["clog", "add", "fixed", "x"], ["--project", "-P"]),
    (["release", "status"], ["--project", "-P"]),
    (["sprint", "list"], ["--project"]),
    (["pickup"], ["--project"]),
    (["handoff", "create", "--prompt", "next"], ["--project"]),
], ids=["clog-count", "clog-add", "release-status", "sprint-list", "pickup", "handoff-create"])
def test_the_hint_outside_a_project_is_accepted_by_the_command(
        cli_engine, monkeypatch, capsys, tmp_path, argv, flags):
    """The refusal names the directory and a way out that the refused command
    really parses (`dct triage …` is covered in test_cli_triage)."""
    monkeypatch.chdir(tmp_path)
    with pytest.raises(SystemExit) as stop:
        run_cli(monkeypatch, argv)
    err = capsys.readouterr().err
    assert stop.value.code == 1
    assert os.getcwd() in err
    assert "--project <slug>" in err and "dct setup" in err
    for flag in flags:
        assert flag in err
        assert cli.build_parser().parse_args([*argv, flag, "proj-a"]).project == "proj-a"


# ── Help ─────────────────────────────────────────────────────────────────────


def test_top_level_help_carries_no_release_markers():
    """A command's help describes the installed version, not the release that
    introduced it."""
    assert re.findall(r"\bv\d+\.\d+[.\d]*", cli.build_parser().format_help()) == []
