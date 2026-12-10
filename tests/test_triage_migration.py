"""Triage lanes — migration of a v1.7.0 triage ledger (contract 2026-12-09 §9).

A database bootstrapped by v1.7.0 keeps an agent's proposals in the
findings.suggested_* columns. The first bootstrap of this change creates the
participant / proposal / verification / dependency tables and the new
columns, then takes every live cycle without `proposals_imported_at` over
under that cycle's row lock: the cycle's opener becomes its coordinator
participant, every proposer a counter participant (the opener too, as a
separate row, when it also proposed) and every proposal revision 1 of its
proposer, dated when it was suggested. A cycle an older client opens after
the upgrade is taken over by the next bootstrap. Bootstraps after the one
that did the work issue no DDL, write nothing and print nothing (AGENTS.md
three-bootstrap invariant), also when two run at once or one was
interrupted.
"""

from __future__ import annotations

import re
import threading
from datetime import datetime, timedelta

import pytest
import sqlalchemy as sa
import test_migration_guarantees as guarantees
from sqlalchemy import event

from dct import db
from dct.core.projects import create_project
from dct.db import (
    check_schema_ready,
    create_tables,
    finding_options,
    finding_proposals,
    findings,
    metadata,
    triage_cycles,
    triage_participants,
)

two_engines = guarantees.two_engines

# The schema this change adds — a frozen copy of the contract (§2), so the
# downgrade below reproduces v1.7.0 whatever dct.db lists today.
NEW_TABLES = ("triage_participants", "finding_proposals", "finding_verifications",
              "finding_dependencies")
NEW_FINDING_COLUMNS = (
    "difference", "difference_by", "exchange_note", "same_fix_note", "spot_check",
    "decision_basis", "decision_basis_ref", "decision_basis_at", "suggested_imported_at",
)

_DDL = re.compile(r"^\s*(ALTER|CREATE|DROP)\b", re.IGNORECASE)
_DML = re.compile(r"^\s*(INSERT|UPDATE|DELETE)\b", re.IGNORECASE)
_LEDGER = re.compile(r"\b(triage_cycles|findings|finding_options|finding_reviewers|"
                     + "|".join(NEW_TABLES) + r")\b", re.IGNORECASE)

# Naive on purpose: the timestamps are TIMESTAMP WITHOUT TIME ZONE, and an
# aware value is shifted by the PostgreSQL session time zone.
T0 = datetime(2026, 11, 2, 9, 0)  # noqa: DTZ001


# ── a v1.7.0 database ────────────────────────────────────────────────────────


def _downgrade_to_v170(engine) -> None:
    """Reconstruct the v1.7.0 schema from the current one by dropping what
    this change added (NEW_TABLES, NEW_FINDING_COLUMNS, the cycle marker).
    It follows the current schema; V170_TRIAGE_DDL below is the schema
    v1.7.0 itself created."""
    for name in reversed(NEW_TABLES):  # FK order
        with engine.begin() as conn:
            conn.execute(sa.text(f"DROP TABLE {name}"))
    for column in NEW_FINDING_COLUMNS:
        with engine.begin() as conn:
            conn.execute(sa.text(f"ALTER TABLE findings DROP COLUMN {column}"))
    with engine.begin() as conn:
        conn.execute(sa.text("ALTER TABLE triage_cycles DROP COLUMN proposals_imported_at"))


def _v170_cycle(conn, project_id, code, *, by="Claude Code", closed=False, deleted=False) -> int:
    values = {"project_id": project_id, "code": code, "topic": f"review {code}",
              "created_by": by, "opened_at": T0, "created_at": T0, "updated_at": T0}
    if closed:
        values.update(closed_at=T0 + timedelta(days=1), closed_source="owner paste")
    if deleted:
        values.update(deleted_at=T0 + timedelta(days=2))
    return conn.execute(triage_cycles.insert().values(**values)).inserted_primary_key[0]


def _v170_finding(conn, cycle_id, seq, *, suggested=None, decided=None, deleted=False) -> int:
    """A finding as v1.7.0 stored it, with its options (a) recommended and
    (b), as every v1.7.0 card carried them — v1.7.0 refused a variant the
    card did not have. `suggested` = (dec, opt, note, by, minutes after T0);
    `decided` = (dec, opt, note)."""
    values = {
        "cycle_id": cycle_id, "seq": seq, "fingerprint": f"Inv {seq} violated at B by T.",
        "fingerprint_norm": f"inv {seq} violated at b by t", "title": f"Finding {seq}",
        "impact": 2, "reachability": "2", "evidence": 2, "fix_cost": "S",
        "origin": "diff", "finding_type": "correctness", "reviewer": "codex",
        "class_rec": "fix",
    }
    if suggested:
        dec, opt, note, by, minutes = suggested
        values.update(suggested_decision=dec, suggested_opt=opt, suggested_note=note,
                      suggested_by=by, suggested_at=T0 + timedelta(minutes=minutes))
    if decided:
        dec, opt, note = decided
        values.update(decision=dec, decision_opt=opt, decision_note=note,
                      decided_at=T0 + timedelta(hours=5), decided_by="owner",
                      decision_source="owner paste")
    if deleted:
        values["deleted_at"] = T0 + timedelta(hours=1)
    finding_id = conn.execute(findings.insert().values(**values)).inserted_primary_key[0]
    conn.execute(finding_options.insert(), [
        {"finding_id": finding_id, "key": "a", "text": "root fix", "is_root": True,
         "is_recommended": True, "created_at": T0, "updated_at": T0},
        {"finding_id": finding_id, "key": "b", "text": "workaround", "is_root": False,
         "is_recommended": False, "created_at": T0, "updated_at": T0},
    ])
    return finding_id


def _seed_v170(engine) -> dict:
    """Cycles of every shape §9 names, written the way v1.7.0 wrote them."""
    pid = create_project(engine, "proj-a", "Project A", path="/tmp/proj-a")["id"]
    with engine.begin() as conn:
        one = _v170_cycle(conn, pid, "rev-one")  # open, one proposer
        two = _v170_cycle(conn, pid, "rev-two", closed=True)  # closed, two proposers
        own = _v170_cycle(conn, pid, "rev-own", by="Codex")  # the opener also proposes
        none = _v170_cycle(conn, pid, "rev-none")  # nothing proposed
        gone = _v170_cycle(conn, pid, "rev-gone", deleted=True)
        f = {
            "one-1": _v170_finding(conn, one, 1, suggested=("fix", "a", "root cause", "Codex", 3),
                                   decided=("fix", "a", "agreed")),
            "one-2": _v170_finding(conn, one, 2, suggested=("reject", None, None, "Codex", 3)),
            "one-3": _v170_finding(conn, one, 3),
            # A soft-deleted finding is not part of the cycle: its proposer
            # does not become a voice of it.
            "one-4": _v170_finding(conn, one, 4, suggested=("note", None, None, "Ghost", 1),
                                   deleted=True),
            "two-1": _v170_finding(conn, two, 1, suggested=("verify", None, "run it", "Gemini", 9),
                                   decided=("verify", None, None)),
            "two-2": _v170_finding(conn, two, 2, suggested=("backlog", None, None, "Codex", 7),
                                   decided=("backlog", None, "later")),
            "own-1": _v170_finding(conn, own, 1, suggested=("fix", "b", None, "Codex", 2)),
            "own-2": _v170_finding(conn, own, 2, suggested=("discuss", None, "why?", "Gemini", 4)),
            "none-1": _v170_finding(conn, none, 1),
            "gone-1": _v170_finding(conn, gone, 1, suggested=("fix", None, None, "Codex", 1)),
        }
    return {"cycles": {"one": one, "two": two, "own": own, "none": none, "gone": gone},
            "findings": f}


# ── reading the result ───────────────────────────────────────────────────────


def _participants(engine, cycle_id) -> list[tuple]:
    with engine.connect() as conn:
        return [tuple(r) for r in conn.execute(
            sa.select(triage_participants.c.role, triage_participants.c.label,
                      triage_participants.c.withdrawn_at)
            .where(triage_participants.c.cycle_id == cycle_id,
                   triage_participants.c.deleted_at.is_(None))
            .order_by(triage_participants.c.id))]


def _proposals_of(engine, finding_id) -> list:
    with engine.connect() as conn:
        return conn.execute(
            sa.select(finding_proposals, triage_participants.c.role, triage_participants.c.label)
            .join(triage_participants,
                  triage_participants.c.id == finding_proposals.c.participant_id)
            .where(finding_proposals.c.finding_id == finding_id)
            .order_by(finding_proposals.c.id)).all()


def _finding(engine, finding_id):
    with engine.connect() as conn:
        return conn.execute(sa.select(findings).where(findings.c.id == finding_id)).one()


def _marker(engine, cycle_id):
    with engine.connect() as conn:
        return conn.execute(sa.select(triage_cycles.c.proposals_imported_at)
                            .where(triage_cycles.c.id == cycle_id)).scalar_one()


def _record_all(engine) -> list[str]:
    seen: list[str] = []

    def _listener(conn, cursor, statement, parameters, context, executemany):
        seen.append(statement.strip())

    event.listen(engine, "before_cursor_execute", _listener)
    return seen


def _assert_quiet_bootstraps(engine, capsys) -> None:
    seen = _record_all(engine)
    for n in (2, 3):
        seen.clear()
        create_tables(engine)
        ddl = [s for s in seen if _DDL.match(s)]
        writes = [s for s in seen if _DML.match(s) and _LEDGER.search(s)]
        assert ddl == [], f"bootstrap {n} issued DDL: {ddl}"
        assert writes == [], f"bootstrap {n} wrote: {writes}"
        out = capsys.readouterr()
        assert out.out == "" and out.err == "", f"bootstrap {n} printed output"


def _assert_imported(engine, seeded) -> None:
    """The participants and proposal rows §9 step 3 derives from _seed_v170."""
    cycles, f = seeded["cycles"], seeded["findings"]
    assert _participants(engine, cycles["one"]) == [
        ("coordinator", "Claude Code", None), ("counter", "Codex", None)]
    # Counter participants in the order of their first proposal.
    assert _participants(engine, cycles["two"]) == [
        ("coordinator", "Claude Code", None), ("counter", "Codex", None),
        ("counter", "Gemini", None)]
    assert _participants(engine, cycles["own"]) == [
        ("coordinator", "Codex", None), ("counter", "Codex", None),
        ("counter", "Gemini", None)]
    assert _participants(engine, cycles["none"]) == [("coordinator", "Claude Code", None)]
    assert _participants(engine, cycles["gone"]) == []

    for key in ("one-1", "one-2", "two-1", "two-2", "own-1", "own-2"):
        finding = _finding(engine, f[key])
        [row] = _proposals_of(engine, f[key])
        assert (row.role, row.label) == ("counter", finding.suggested_by), key
        assert (row.decision, row.opt, row.note) == (
            finding.suggested_decision, finding.suggested_opt, finding.suggested_note), key
        assert row.revision == 1 and row.created_at == finding.suggested_at, key
        assert (row.reason, row.was_decision, row.was_opt) == (None, None, None), key
        assert (row.superseded_at, row.stale_since, row.deleted_at) == (None, None, None), key
        assert finding.suggested_imported_at == finding.suggested_at, key
    for key in ("one-3", "one-4", "none-1", "gone-1"):
        assert _proposals_of(engine, f[key]) == [], key
        assert _finding(engine, f[key]).suggested_imported_at is None, key

    for name in ("one", "two", "own", "none"):
        assert _marker(engine, cycles[name]) is not None, name
    assert _marker(engine, cycles["gone"]) is None


# ── the upgrade ──────────────────────────────────────────────────────────────


def test_a_v170_ledger_upgrades_to_participants_and_proposals_once(engine, capsys):
    _downgrade_to_v170(engine)
    seeded = _seed_v170(engine)
    with engine.connect() as conn:
        before = {r.id: r for r in conn.execute(sa.select(
            *[c for c in findings.c if c.name not in NEW_FINDING_COLUMNS]))}
    with pytest.raises(db.SchemaNotReady, match="triage_participants"):
        check_schema_ready(engine)
    capsys.readouterr()

    create_tables(engine)  # bootstrap 1

    out = capsys.readouterr()
    assert out.out == "" and out.err == ""
    check_schema_ready(engine)
    _assert_imported(engine, seeded)
    with engine.connect() as conn:
        after = {r.id: r for r in conn.execute(sa.select(
            *[c for c in findings.c if c.name not in NEW_FINDING_COLUMNS]))}
    # Decisions, the v1 columns and updated_at stay as they were: the
    # import is bookkeeping, not an edit of a finding.
    assert after == before
    with engine.connect() as conn:
        lanes = conn.execute(sa.select(findings.c.spot_check, findings.c.decision_basis,
                                       findings.c.decision_basis_at)).all()
    assert set(lanes) == {(False, None, None)}

    _assert_quiet_bootstraps(engine, capsys)
    _assert_imported(engine, seeded)


def test_imported_rows_are_not_attributed_to_the_client_that_migrated(engine):
    from dct.core import provenance

    _downgrade_to_v170(engine)
    seeded = _seed_v170(engine)
    provenance.set_provenance(provenance.Provenance(
        actor_type="agent", actor_client="claude-code", session_id="s-9", source="cli"))
    try:
        create_tables(engine)
    finally:
        provenance.set_provenance(provenance.Provenance())
    with engine.connect() as conn:
        rows = conn.execute(sa.select(
            triage_participants.c.actor_client, triage_participants.c.source)).all()
        rows += conn.execute(sa.select(
            finding_proposals.c.actor_client, finding_proposals.c.source)).all()
    assert rows and set(rows) == {(None, None)}
    [proposal] = _proposals_of(engine, seeded["findings"]["one-1"])
    assert proposal.created_at == T0 + timedelta(minutes=3)


def test_a_cycle_an_older_client_opens_after_the_upgrade_is_taken_over_next_time(
        engine, capsys):
    """§9: the marker NULL means nothing of the new model existed for the
    cycle — an older client opened it and wrote its proposals into
    suggested_*. The next bootstrap takes it over like a v1.7.0 cycle."""
    pid = create_project(engine, "proj-a", "Project A", path="/tmp/proj-a")["id"]
    with engine.begin() as conn:  # what a v1.7.0 client writes on the new schema
        cid = _v170_cycle(conn, pid, "rev-late", closed=True)
        fid = _v170_finding(conn, cid, 1, suggested=("fix", None, "do it", "Claude Code", 5),
                            decided=("fix", None, None))
        quiet = _v170_finding(conn, cid, 2)
    assert _marker(engine, cid) is None
    capsys.readouterr()

    create_tables(engine)

    assert capsys.readouterr().err == ""
    assert _participants(engine, cid) == [
        ("coordinator", "Claude Code", None), ("counter", "Claude Code", None)]
    [row] = _proposals_of(engine, fid)
    assert (row.role, row.decision, row.note, row.revision) == ("counter", "fix", "do it", 1)
    assert _finding(engine, fid).suggested_imported_at == T0 + timedelta(minutes=5)
    assert _proposals_of(engine, quiet) == []
    assert _marker(engine, cid) is not None
    _assert_quiet_bootstraps(engine, capsys)


def test_a_cycle_whose_voices_exist_already_gains_no_second_row(engine, capsys):
    """A cycle with the marker NULL into which the current client already
    wrote (an older client opened it while a current server was running):
    the import resolves the existing participants and never adds a second
    current proposal of the same voice on a finding."""
    pid = create_project(engine, "proj-a", "Project A", path="/tmp/proj-a")["id"]
    with engine.begin() as conn:
        cid = _v170_cycle(conn, pid, "rev-mixed")
        fid = _v170_finding(conn, cid, 1, suggested=("fix", None, None, "Codex", 5))
        coordinator = conn.execute(triage_participants.insert().values(
            cycle_id=cid, label="Claude Code", role="coordinator")).inserted_primary_key[0]
        codex = conn.execute(triage_participants.insert().values(
            cycle_id=cid, label="Codex", role="counter")).inserted_primary_key[0]
        current = conn.execute(finding_proposals.insert().values(
            finding_id=fid, participant_id=codex, decision="verify", revision=1,
        )).inserted_primary_key[0]
    capsys.readouterr()

    create_tables(engine)

    assert capsys.readouterr().err == ""
    with engine.connect() as conn:
        ids = sorted(conn.execute(sa.select(triage_participants.c.id)
                                  .where(triage_participants.c.cycle_id == cid)).scalars())
    assert ids == [coordinator, codex]
    assert [r.id for r in _proposals_of(engine, fid)] == [current]
    assert _marker(engine, cid) is not None
    _assert_quiet_bootstraps(engine, capsys)


# ── concurrency and interruption ─────────────────────────────────────────────


def _first_new_table() -> str:
    return next(t.name for t in metadata.sorted_tables if t.name in NEW_TABLES)


def test_two_bootstraps_started_together_upgrade_a_v170_ledger_once(two_engines, capsys):
    """Both bootstraps pass their existence checks and meet right before the
    first CREATE TABLE of the new schema, and again right before each reads
    the cycles still to take over; the run checks the outcome only (one
    import, quiet bootstraps after it). That both then try to take over the
    same cycle is forced and observed by the next test."""
    first, _ = two_engines
    _downgrade_to_v170(first)
    seeded = _seed_v170(first)
    guarantees._hold_both_at(
        two_engines, re.compile(rf"CREATE TABLE {_first_new_table()}\b", re.IGNORECASE))
    guarantees._hold_both_at(
        two_engines, re.compile(r"proposals_imported_at IS NULL", re.IGNORECASE))

    errors = guarantees._bootstrap_concurrently(two_engines)

    assert errors == [None, None], errors
    _assert_imported(first, seeded)
    capsys.readouterr()
    for eng in two_engines:
        _assert_quiet_bootstraps(eng, capsys)


# ── the triage tables v1.7.0 created ─────────────────────────────────────────

# sqlite_master of a database bootstrapped and seeded by the released v1.7.0
# (statements in creation order), frozen: unlike _downgrade_to_v170 it does
# not follow the current schema. SQLite only.
V170_TRIAGE_DDL = (
    """CREATE TABLE triage_cycles (
    id INTEGER NOT NULL,
    project_id INTEGER NOT NULL,
    code VARCHAR(100) NOT NULL,
    topic VARCHAR(200) NOT NULL,
    scope TEXT,
    base_commit VARCHAR(64),
    rubric_version SMALLINT DEFAULT 2 NOT NULL,
    language VARCHAR(8) DEFAULT 'pl' NOT NULL,
    artifact_url VARCHAR(500),
    created_by VARCHAR(200) NOT NULL,
    opened_at DATETIME DEFAULT CURRENT_TIMESTAMP NOT NULL,
    closed_at DATETIME,
    closed_source VARCHAR(200),
    closed_notes TEXT,
    created_at DATETIME DEFAULT CURRENT_TIMESTAMP NOT NULL,
    updated_at DATETIME DEFAULT CURRENT_TIMESTAMP NOT NULL,
    deleted_at DATETIME,
    actor_type VARCHAR(16),
    actor_client VARCHAR(64),
    session_id VARCHAR(128),
    source VARCHAR(16),
    PRIMARY KEY (id),
    FOREIGN KEY(project_id) REFERENCES projects (id)
)""",
    ("CREATE UNIQUE INDEX ix_triage_cycles_project_code_live ON triage_cycles (project_id, code) "
     "WHERE deleted_at IS NULL"),
    """CREATE TABLE findings (
    id INTEGER NOT NULL,
    cycle_id INTEGER NOT NULL,
    seq INTEGER NOT NULL,
    fingerprint VARCHAR(500) NOT NULL,
    fingerprint_norm VARCHAR(500) NOT NULL,
    title VARCHAR(500) NOT NULL,
    impact SMALLINT NOT NULL,
    reachability VARCHAR(1) NOT NULL,
    evidence SMALLINT NOT NULL,
    fix_cost VARCHAR(1) NOT NULL,
    origin VARCHAR(8) NOT NULL,
    finding_type VARCHAR(16) NOT NULL,
    suggested_decision VARCHAR(16),
    suggested_opt VARCHAR(4),
    suggested_note TEXT,
    suggested_by VARCHAR(100),
    suggested_at DATETIME,
    "conflict" BOOLEAN DEFAULT 0 NOT NULL,
    violation BOOLEAN DEFAULT 1 NOT NULL,
    dispute BOOLEAN DEFAULT 0 NOT NULL,
    open_design BOOLEAN DEFAULT 0 NOT NULL,
    area VARCHAR(500),
    reviewer VARCHAR(100) NOT NULL,
    context TEXT,
    class_rec VARCHAR(16) NOT NULL,
    class_override VARCHAR(16),
    class_reason TEXT,
    decision VARCHAR(16),
    decision_opt VARCHAR(4),
    decision_note TEXT,
    decided_at DATETIME,
    decided_by VARCHAR(200),
    decision_source VARCHAR(200),
    decision_actor_type VARCHAR(16),
    decision_actor_client VARCHAR(64),
    decision_session_id VARCHAR(128),
    decision_actor_source VARCHAR(16),
    decision_text_origin TEXT,
    item_id INTEGER,
    first_seen_id INTEGER,
    created_at DATETIME DEFAULT CURRENT_TIMESTAMP NOT NULL,
    updated_at DATETIME DEFAULT CURRENT_TIMESTAMP NOT NULL,
    deleted_at DATETIME,
    actor_type VARCHAR(16),
    actor_client VARCHAR(64),
    session_id VARCHAR(128),
    source VARCHAR(16),
    PRIMARY KEY (id),
    FOREIGN KEY(cycle_id) REFERENCES triage_cycles (id),
    FOREIGN KEY(item_id) REFERENCES items (id),
    FOREIGN KEY(first_seen_id) REFERENCES findings (id)
)""",
    'CREATE INDEX ix_findings_cycle ON findings (cycle_id)',
    ("CREATE UNIQUE INDEX ix_findings_cycle_seq_live ON findings (cycle_id, seq) "
     "WHERE deleted_at IS NULL"),
    'CREATE INDEX ix_findings_fingerprint_norm ON findings (fingerprint_norm)',
    """CREATE TABLE finding_options (
    id INTEGER NOT NULL,
    finding_id INTEGER NOT NULL,
    "key" VARCHAR(4) NOT NULL,
    text TEXT NOT NULL,
    why TEXT,
    is_root BOOLEAN DEFAULT 0 NOT NULL,
    is_recommended BOOLEAN DEFAULT 0 NOT NULL,
    created_at DATETIME DEFAULT CURRENT_TIMESTAMP NOT NULL,
    updated_at DATETIME DEFAULT CURRENT_TIMESTAMP NOT NULL,
    deleted_at DATETIME,
    actor_type VARCHAR(16),
    actor_client VARCHAR(64),
    session_id VARCHAR(128),
    source VARCHAR(16),
    PRIMARY KEY (id),
    FOREIGN KEY(finding_id) REFERENCES findings (id)
)""",
    ('CREATE UNIQUE INDEX ix_finding_options_finding_key_live ON finding_options (finding_id, "key") '
     "WHERE deleted_at IS NULL"),
    """CREATE TABLE finding_reviewers (
    id INTEGER NOT NULL,
    finding_id INTEGER NOT NULL,
    reviewer VARCHAR(50) NOT NULL,
    created_at DATETIME DEFAULT CURRENT_TIMESTAMP NOT NULL,
    deleted_at DATETIME,
    actor_type VARCHAR(16),
    actor_client VARCHAR(64),
    session_id VARCHAR(128),
    source VARCHAR(16),
    PRIMARY KEY (id),
    FOREIGN KEY(finding_id) REFERENCES findings (id)
)""",
    ("CREATE UNIQUE INDEX ix_finding_reviewers_finding_reviewer_live ON finding_reviewers "
     "(finding_id, reviewer) WHERE deleted_at IS NULL"),
)
# Dropped child first; the triage tables of a current bootstrap.
_CURRENT_TRIAGE_TABLES = (*reversed(NEW_TABLES), "finding_reviewers", "finding_options",
                          "findings", "triage_cycles")


def _install_v170_triage_tables(engine) -> None:
    """Replace the triage tables of a current SQLite bootstrap by the ones
    v1.7.0 created (V170_TRIAGE_DDL); every other table stays current."""
    with engine.begin() as conn:
        for name in _CURRENT_TRIAGE_TABLES:
            conn.execute(sa.text(f"DROP TABLE {name}"))
        for statement in V170_TRIAGE_DDL:
            conn.execute(sa.text(statement))


def test_two_bootstraps_both_try_to_take_over_every_cycle_of_the_v170_tables(
        two_engines, monkeypatch, capsys):
    """§9 acceptance, two bootstraps started in parallel on the triage tables
    v1.7.0 created: each is held right before its first takeover until the
    other has read the same cycles still to take over, so both attempt every
    cycle. The cycle row lock lets one import it; the other finds the marker
    set and writes nothing."""
    first, _ = two_engines
    if first.dialect.name != "sqlite":
        pytest.skip("V170_TRIAGE_DDL is the schema v1.7.0 created on SQLite")
    _install_v170_triage_tables(first)
    seeded = _seed_v170(first)
    take_over = db._import_cycle_suggestions
    both_read = threading.Barrier(2, timeout=15)
    attempts: dict[int, list[int]] = {}
    guard = threading.Lock()

    def observed(conn, cycle_id):
        with guard:
            mine = attempts.setdefault(threading.get_ident(), [])
            mine.append(cycle_id)
        if len(mine) == 1:
            both_read.wait()
        return take_over(conn, cycle_id)

    monkeypatch.setattr(db, "_import_cycle_suggestions", observed)
    errors = guarantees._bootstrap_concurrently(two_engines)
    monkeypatch.setattr(db, "_import_cycle_suggestions", take_over)

    assert errors == [None, None], errors
    pending = sorted(seeded["cycles"][name] for name in ("one", "two", "own", "none"))
    assert sorted(attempts.values()) == [pending, pending]
    _assert_imported(first, seeded)
    capsys.readouterr()
    for eng in two_engines:
        _assert_quiet_bootstraps(eng, capsys)


@pytest.mark.parametrize("table", NEW_TABLES)
def test_a_bootstrap_interrupted_after_creating_a_table_is_finished_by_the_next(
        engine, capsys, monkeypatch, table):
    """SQLite commits CREATE TABLE and CREATE INDEX separately: a process
    that dies in between leaves the table without its indexes. The next
    bootstrap completes the indexes, the remaining tables and the import."""
    _downgrade_to_v170(engine)
    seeded = _seed_v170(engine)
    real = db._create_table_objects

    def die_after_the_bare_table(eng, tbl):
        if tbl.name == table:
            with eng.begin() as conn:
                conn.execute(sa.schema.CreateTable(tbl))
            raise RuntimeError("process killed")
        return real(eng, tbl)

    monkeypatch.setattr(db, "_create_table_objects", die_after_the_bare_table)
    with pytest.raises(RuntimeError, match="process killed"):
        create_tables(engine)
    monkeypatch.setattr(db, "_create_table_objects", real)
    assert {ix["name"] for ix in sa.inspect(engine).get_indexes(table)} == set()

    create_tables(engine)

    expected = {ix.name for ix in metadata.tables[table].indexes}
    assert {ix["name"] for ix in sa.inspect(engine).get_indexes(table)} == expected
    check_schema_ready(engine)
    _assert_imported(engine, seeded)
    capsys.readouterr()
    _assert_quiet_bootstraps(engine, capsys)
