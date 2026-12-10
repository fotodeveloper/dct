"""K-84: the read-only commands never change the database.

`dct release plan`, `dct clog candidates`, `dct release status` /
`dct clog release-status`, the `dct release reconstruct` preview and
`dct triage export` / `dct triage page` (#930) and the MCP tool
`export_triage` open the
database through ONE genuinely read-only engine path (db.get_readonly_engine +
db.check_schema_ready): no database file or directory is created, no table or
index, no journal-mode change, no row. A missing or older schema is a clear
refusal naming the explicit upgrade command.

The CLI tests run the REAL entry point in a subprocess (no `_get_engine`
substitution) against a throwaway SQLite file and compare the file's bytes,
mtime, schema dump and journal mode before and after; the MCP tests call the
tool in-process with the server's engine caches emptied, so it opens the
configured file itself.
"""

import hashlib
import os
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest
import sqlalchemy as sa
from test_triage_page import SKELETON

from dct import paths
from dct.core.projects import create_project
from dct.db import (
    UPGRADE_COMMAND,
    SchemaNotReady,
    check_schema_ready,
    create_tables,
    get_engine,
    get_readonly_engine,
)
from dct.workflows.triage import open_triage, record_findings

pytestmark = pytest.mark.slow

READ_ONLY_COMMANDS = [
    ["release", "plan", "--project", "proj-a"],
    ["release", "plan", "--project", "proj-a", "--json"],
    ["clog", "candidates", "--project", "proj-a"],
    ["release", "status", "--project", "proj-a"],
    ["release", "status", "--project", "proj-a", "--version", "1.0.0"],
    ["clog", "release-status", "--project", "proj-a"],
    ["release", "reconstruct", "--project", "proj-a", "--version", "1.0.0"],
    # R8d: the previews of the takeover and of the version-file contract.
    ["release", "takeover", "--project", "proj-a", "--version", "1.0.0", "--no-push"],
    ["release", "version-files", "--project", "proj-a"],
    ["release", "version-files", "--project", "proj-a", "--none"],
    # #930: the triage export, its blind projection (triage lanes §5.1) and
    # the page build (template written by _cli).
    ["triage", "export", "rev-1", "--project", "proj-a"],
    ["triage", "export", "rev-1", "--project", "proj-a", "--blind"],
    ["triage", "page", "rev-1", "--project", "proj-a", "--template", "triage-template.html",
     "--out", "rev-1.html"],
]


def _cli(db_path: Path, args: list[str], cwd: Path) -> subprocess.CompletedProcess:
    if args[:2] == ["triage", "page"]:  # the page needs a template to reach the database
        (cwd / "triage-template.html").write_text(SKELETON, encoding="utf-8")
    env = {**os.environ, "DCT_DATABASE_URL": f"sqlite:///{db_path}"}
    return subprocess.run(
        [sys.executable, "-m", "dct.cli", *args],
        capture_output=True, text=True, timeout=60, cwd=cwd, env=env, check=False,
    )


def _state(db_path: Path) -> dict:
    """Everything a read-only command must leave untouched."""
    data = db_path.read_bytes()
    with sqlite3.connect(f"file:{db_path}?mode=ro", uri=True) as conn:
        schema = conn.execute(
            "SELECT type, name, tbl_name, sql FROM sqlite_master ORDER BY type, name"
        ).fetchall()
        journal = conn.execute("PRAGMA journal_mode").fetchone()[0]
        rows = {
            name: conn.execute(f'SELECT * FROM "{name}" ORDER BY 1').fetchall()
            for (kind, name, _tbl, _sql) in schema if kind == "table"
        }
    conn.close()
    return {
        "sha256": hashlib.sha256(data).hexdigest(),
        "mtime_ns": db_path.stat().st_mtime_ns,
        "schema": schema,
        "journal": journal,
        "rows": rows,
    }


def _rollback_journal_db(path: Path) -> None:
    """A current-schema database in rollback-journal mode — so a stray
    `PRAGMA journal_mode=WAL` would be visible in the state dump."""
    eng = get_engine(f"sqlite:///{path}")
    create_tables(eng)
    create_project(eng, "proj-a", "Project A", path=str(path.parent / "repo"))
    eng.dispose()
    with sqlite3.connect(path) as conn:
        assert conn.execute("PRAGMA journal_mode=DELETE").fetchone()[0] == "delete"
    conn.close()


@pytest.mark.parametrize("args", READ_ONLY_COMMANDS, ids=lambda a: " ".join(a[:2]))
def test_missing_database_is_refused_without_creating_anything(tmp_path, args):
    db_dir = tmp_path / "never-created"
    db_path = db_dir / "dct.db"
    out = _cli(db_path, args, tmp_path)
    assert out.returncode == 1, out.stdout + out.stderr
    assert UPGRADE_COMMAND in out.stderr
    assert "does not exist" in out.stderr
    assert not db_path.exists()
    assert not db_dir.exists()


@pytest.mark.parametrize("args", READ_ONLY_COMMANDS, ids=lambda a: " ".join(a[:2]))
def test_older_schema_is_refused_and_left_unchanged(tmp_path, args):
    db_path = tmp_path / "old.db"
    _rollback_journal_db(db_path)
    with sqlite3.connect(db_path) as conn:
        # An older release ledger: no proof column, no live-version index.
        conn.execute("DROP INDEX ix_releases_project_version_live")
        conn.execute("ALTER TABLE releases DROP COLUMN proof")
    conn.close()
    before = _state(db_path)
    out = _cli(db_path, args, tmp_path)
    assert out.returncode == 1, out.stdout + out.stderr
    assert UPGRADE_COMMAND in out.stderr
    assert "releases.proof" in out.stderr
    assert _state(db_path) == before
    assert not Path(f"{db_path}-journal").exists()


@pytest.mark.parametrize("args, shown", [
    (["release", "status", "--project", "proj-a"], "No "),
    (["clog", "release-status", "--project", "proj-a", "--version", "1.0.0"], "No "),
    # K-110: showing the contract, and a proposal for it, writes nothing.
    (["release", "version-files", "--project", "proj-a"], "UNKNOWN"),
    (["release", "version-files", "--project", "proj-a", "--none"], "preview"),
], ids=lambda a: " ".join(a[:2]) if isinstance(a, list) else a)
def test_current_schema_reads_and_changes_nothing(tmp_path, args, shown):
    db_path = tmp_path / "current.db"
    _rollback_journal_db(db_path)
    before = _state(db_path)
    out = _cli(db_path, args, tmp_path)
    assert out.returncode == 0, out.stdout + out.stderr
    assert shown in out.stdout
    assert _state(db_path) == before


def test_triage_page_builds_from_a_current_schema_and_changes_nothing(tmp_path):
    """#930: `dct triage page` reads the cycle through the read-only engine —
    the page and the files beside it are written, the database stays
    byte-identical."""
    db_path = tmp_path / "triage.db"
    _rollback_journal_db(db_path)
    eng = get_engine(f"sqlite:///{db_path}")
    cycle_id = open_triage(eng, "proj-a", "rev-1", "review", "me")["cycle_id"]
    record_findings(eng, cycle_id, [{
        "title": "T", "fp": "fp", "src": "codex", "S": 1, "O": 1, "E": 1, "K": "S",
        "origin": "diff", "type": "correctness"}])
    eng.dispose()
    with sqlite3.connect(db_path) as conn:
        assert conn.execute("PRAGMA journal_mode=DELETE").fetchone()[0] == "delete"
    conn.close()
    before = _state(db_path)
    out = _cli(db_path, READ_ONLY_COMMANDS[-1], tmp_path)
    assert out.returncode == 0, out.stdout + out.stderr
    assert "1 cards, closed=no, digest=" in out.stdout
    assert 'id="triage-data"' in (tmp_path / "rev-1.html").read_text(encoding="utf-8")
    assert sorted(p.name for p in tmp_path.iterdir() if p.suffix == ".json") == [
        "cards-blind.json", "cards.json"]
    assert _state(db_path) == before


# ── MCP export_triage: a read never migrates ─────────────────────────────────


@pytest.fixture
def mcp_db(monkeypatch, tmp_path):
    """The MCP server pointed at a throwaway SQLite file, both engine caches
    empty — the tool opens whatever engine it asks for, as a fresh server
    process would."""
    from dct.mcp import server

    db_path = tmp_path / "mcp.db"
    monkeypatch.setenv("DCT_DATABASE_URL", paths.sqlite_url(db_path))
    monkeypatch.setattr(server, "_engine", None)
    monkeypatch.setattr(server, "_readonly_engine", None)
    yield server, db_path
    for name in ("_engine", "_readonly_engine"):
        engine = getattr(server, name)
        if engine is not None:
            engine.dispose()


def _triage_db(db_path: Path) -> None:
    """A current-schema database (rollback-journal mode) with cycle rev-1,
    taken over, and cycle rev-old an older client opened: no participant,
    proposals_imported_at NULL — a bootstrap would take it over, a write."""
    _rollback_journal_db(db_path)
    eng = get_engine(paths.sqlite_url(db_path))
    finding = {"title": "T", "fp": "fp", "src": "codex", "S": 1, "O": 1, "E": 1, "K": "S",
               "origin": "diff", "type": "correctness"}
    for code in ("rev-1", "rev-old"):
        cycle_id = open_triage(eng, "proj-a", code, "review", "me")["cycle_id"]
        record_findings(eng, cycle_id, [finding])
    eng.dispose()
    with sqlite3.connect(db_path) as conn:
        conn.execute("DELETE FROM triage_participants WHERE cycle_id = "
                     "(SELECT id FROM triage_cycles WHERE code = 'rev-old')")
        conn.execute("UPDATE triage_cycles SET proposals_imported_at = NULL "
                     "WHERE code = 'rev-old'")
    conn.close()
    with sqlite3.connect(db_path) as conn:
        assert conn.execute("PRAGMA journal_mode=DELETE").fetchone()[0] == "delete"
    conn.close()


@pytest.mark.parametrize(("code", "blind"), [("rev-1", False), ("rev-1", True),
                                             ("rev-old", True)],
                         ids=["full", "blind", "blind-not-taken-over"])
def test_mcp_export_reads_a_current_schema_and_changes_nothing(mcp_db, code, blind):
    server, db_path = mcp_db
    _triage_db(db_path)
    before = _state(db_path)
    out = server.export_triage(cycle=code, project="proj-a", blind=blind)
    assert "error" not in out, out
    assert [c["id"] for c in out["cards"]] == ["K-1"]
    assert out["cycle"]["code"] == code
    assert _state(db_path) == before


def test_mcp_export_of_a_cycle_not_taken_over_names_the_upgrade_and_writes_nothing(mcp_db):
    server, db_path = mcp_db
    _triage_db(db_path)
    before = _state(db_path)
    out = server.export_triage(cycle="rev-old", project="proj-a")
    assert set(out) == {"error"} and UPGRADE_COMMAND in out["error"], out
    assert _state(db_path) == before


def test_mcp_export_refuses_an_older_schema_and_leaves_it_unchanged(mcp_db):
    server, db_path = mcp_db
    _triage_db(db_path)
    with sqlite3.connect(db_path) as conn:
        conn.execute("ALTER TABLE releases DROP COLUMN proof")
    conn.close()
    before = _state(db_path)
    for blind in (False, True):
        out = server.export_triage(cycle="rev-1", project="proj-a", blind=blind)
        assert set(out) == {"error"} and UPGRADE_COMMAND in out["error"], out
        assert "releases.proof" in out["error"]
    assert _state(db_path) == before
    assert not Path(f"{db_path}-journal").exists()


def test_mcp_export_of_a_missing_database_creates_nothing(mcp_db):
    server, db_path = mcp_db
    out = server.export_triage(cycle_id=1)
    assert set(out) == {"error"} and UPGRADE_COMMAND in out["error"], out
    assert "does not exist" in out["error"]
    assert not db_path.exists()


def test_db_upgrade_bootstraps_explicitly(tmp_path):
    """The command the refusal names really creates/upgrades the schema."""
    db_path = tmp_path / "fresh" / "dct.db"
    out = _cli(db_path, ["db", "upgrade"], tmp_path)
    assert out.returncode == 0, out.stdout + out.stderr
    eng = get_readonly_engine(f"sqlite:///{db_path}")
    try:
        check_schema_ready(eng)
    finally:
        eng.dispose()
    again = _cli(db_path, ["release", "status", "--project", "proj-a"], tmp_path)
    assert again.returncode == 1  # the schema is there; the project is not
    assert UPGRADE_COMMAND not in again.stderr


# ── the engine itself ────────────────────────────────────────────────────────


def test_sqlite_readonly_engine_refuses_writes(tmp_path):
    db_path = tmp_path / "ro.db"
    _rollback_journal_db(db_path)
    before = _state(db_path)
    eng = get_readonly_engine(f"sqlite:///{db_path}")
    try:
        check_schema_ready(eng)
        with eng.connect() as conn:
            assert conn.execute(sa.text("SELECT slug FROM projects")).scalar_one() == "proj-a"
            with pytest.raises(sa.exc.OperationalError, match="readonly|read-only"):
                conn.execute(sa.text("UPDATE projects SET name = 'x'"))
    finally:
        eng.dispose()
    assert _state(db_path) == before


def test_readonly_engine_opens_a_path_with_uri_metacharacters(tmp_path):
    """'#' and '%' in the file name must not be read as a URI fragment or an
    escape — the engine opens exactly that file (and creates no other)."""
    plain = tmp_path / "plain.db"
    _rollback_journal_db(plain)
    db_path = tmp_path / "we#ird%20name.db"
    plain.rename(db_path)
    # K-99: the URL comes from the ONE builder (paths.sqlite_url), so the
    # test holds on every supported SQLAlchemy (2.1 percent-decodes the
    # database part of a URL, 2.0 does not).
    eng = get_readonly_engine(paths.sqlite_url(db_path))
    try:
        check_schema_ready(eng)
    finally:
        eng.dispose()
    assert sorted(p.name for p in tmp_path.iterdir()) == ["we#ird%20name.db"]


def test_in_memory_database_is_not_ready():
    with pytest.raises(SchemaNotReady, match="in-memory"):
        get_readonly_engine("sqlite://")


def test_postgres_readonly_engine_uses_read_only_transactions(engine):
    """PG lane: every transaction of the read-only engine is READ ONLY."""
    if engine.dialect.name != "postgresql":
        pytest.skip("PostgreSQL read-only transaction mode")
    create_tables(engine)
    ro = get_readonly_engine(engine.url.render_as_string(hide_password=False))
    try:
        check_schema_ready(ro)
        with ro.connect() as conn:
            assert conn.execute(sa.text("SHOW transaction_read_only")).scalar_one() == "on"
            with pytest.raises(sa.exc.DBAPIError, match="read-only transaction"):
                conn.execute(sa.text(
                    "INSERT INTO projects (slug, name) VALUES ('ro-probe', 'x')"
                ))
    finally:
        ro.dispose()


def test_schema_check_names_missing_tables_and_columns(engine):
    """Missing table and missing column are both reported (both lanes)."""
    create_tables(engine)
    with engine.begin() as conn:
        conn.execute(sa.text("DROP TABLE item_tags"))
    with pytest.raises(SchemaNotReady) as raised:
        check_schema_ready(engine)
    assert "item_tags" in str(raised.value)
    assert UPGRADE_COMMAND in str(raised.value)
