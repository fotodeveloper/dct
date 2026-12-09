"""Triage lanes — dependencies between findings (contract 2026-12-09 §2.5,
§4.3, §6.1, #1148).

set_dependencies replaces the cycle's whole set: each `then` of an entry is
one pair, a pair names live findings of the cycle and a variant of its
first, and the moot graph has no loop. An automatic note rests on the
dependency rows its basis names; a call that removes every one of them
returns the finding to undecided in the same transaction.
Expectations come from the contract, not from reading the code.
"""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
import sqlalchemy as sa

from dct.core.projects import create_project
from dct.db import finding_dependencies, findings
from dct.workflows.triage import (
    UNDECIDED_VALUES,
    auto_basis_ref,
    close_triage,
    decide_findings,
    export_triage,
    open_triage,
    record_findings,
    set_dependencies,
)

OWNER = {"decided_by": "owner", "decision_source": "owner chat 2026-12-09"}
OPTS = [{"k": "a", "t": "rewrite", "why": "", "root": True, "rec": True},
        {"k": "b", "t": "patch", "why": "", "root": False, "rec": False}]


def finding(n, **over):
    base = {"title": f"Finding {n}", "fp": f"inv {n} violated at b by t",
            "S": 2, "O": 2, "E": 2, "K": "S", "origin": "diff", "type": "correctness",
            "src": "codex", "opts": OPTS}
    base.update(over)
    return base


@pytest.fixture
def cycle(engine):
    create_project(engine, "proj-a", "A")
    cycle_id = open_triage(engine, "proj-a", "rev-1", "review", "Claude Code")["cycle_id"]
    record_findings(engine, cycle_id, [finding(n) for n in (1, 2, 3, 4)])
    return engine, cycle_id


def dep(first, then, *, opt="a", effect="moot", why="w", text="t"):
    return {"first": first, "opt": opt, "then": then, "effect": effect, "why": why,
            "text": text}


def _live(eng):
    """The live dependency rows as (first seq, opt, then seq, effect), ordered."""
    first = findings.alias("first")
    then = findings.alias("then")
    with eng.connect() as conn:
        return [tuple(r) for r in conn.execute(
            sa.select(first.c.seq, finding_dependencies.c.trigger_opt, then.c.seq,
                      finding_dependencies.c.effect)
            .join(first, first.c.id == finding_dependencies.c.first_finding_id)
            .join(then, then.c.id == finding_dependencies.c.then_finding_id)
            .where(finding_dependencies.c.deleted_at.is_(None))
            .order_by(first.c.seq, then.c.seq))]


def _dep_ids(eng):
    with eng.connect() as conn:
        return list(conn.execute(sa.select(finding_dependencies.c.id).where(
            finding_dependencies.c.deleted_at.is_(None)).order_by(finding_dependencies.c.id)
        ).scalars())


def _auto_note(eng, seq, dependency_ids, *, basis_at_matches=True):
    """An automatic note as the decision step records it (§6.1): decision
    note, basis auto, the dependency rows in its reference, the basis stamp
    equal to decided_at — or, basis_at_matches False, an older client's
    overwrite that left the basis stamp behind."""
    at = datetime(2026, 12, 9, 10, 0, tzinfo=UTC)
    with eng.begin() as conn:
        conn.execute(findings.update().where(findings.c.seq == seq).values(
            decision="note", decided_at=at, decided_by="owner", decision_source="paste",
            decision_basis="auto",
            decision_basis_ref=auto_basis_ref(
                [{"id": i, "opt": "a", "decision": None} for i in dependency_ids]),
            decision_basis_at=at if basis_at_matches else datetime(2026, 1, 1, tzinfo=UTC)))


def _decision(eng, seq):
    with eng.connect() as conn:
        return conn.execute(sa.select(*[findings.c[c] for c in UNDECIDED_VALUES])
                            .where(findings.c.seq == seq)).mappings().one()


def test_each_then_is_one_pair_and_the_export_lists_them(cycle):
    eng, cycle_id = cycle
    out = set_dependencies(eng, cycle_id, [
        dep("K-1", ["K-2", "K-3"], why="only if rewritten", text="moot after the rewrite"),
        dep(2, ["K-4"], opt="b", effect="info"),
    ], "Claude Code")
    assert (out["dependencies"], out["added"], out["removed"], out["auto_reverted"]) == (
        3, 3, 0, [])
    assert _live(eng) == [(1, "a", 2, "moot"), (1, "a", 3, "moot"), (2, "b", 4, "info")]
    assert export_triage(eng, cycle_id)["dependencies"] == [
        {"first": "K-1", "opt": "a", "then": "K-2", "effect": "moot",
         "why": "only if rewritten", "text": "moot after the rewrite"},
        {"first": "K-1", "opt": "a", "then": "K-3", "effect": "moot",
         "why": "only if rewritten", "text": "moot after the rewrite"},
        {"first": "K-2", "opt": "b", "then": "K-4", "effect": "info", "why": "w", "text": "t"},
    ]


def test_the_set_is_replaced_whole_and_an_empty_list_clears_it(cycle):
    eng, cycle_id = cycle
    set_dependencies(eng, cycle_id, [dep("K-1", ["K-2", "K-3"])], "me")
    kept_id = _dep_ids(eng)[0]
    out = set_dependencies(eng, cycle_id, [dep("K-1", ["K-2"]), dep("K-3", ["K-4"])], "me")
    assert (out["added"], out["removed"]) == (1, 1)
    assert _live(eng) == [(1, "a", 2, "moot"), (3, "a", 4, "moot")]
    assert kept_id in _dep_ids(eng)  # an identical pair keeps its row

    again = set_dependencies(eng, cycle_id, [dep("K-1", ["K-2"]), dep("K-3", ["K-4"])], "me")
    assert (again["added"], again["removed"]) == (0, 0)
    out = set_dependencies(eng, cycle_id, [], "me")
    assert (out["dependencies"], out["removed"]) == (0, 2)
    assert _live(eng) == [] and export_triage(eng, cycle_id)["dependencies"] == []


def test_a_changed_text_replaces_the_row(cycle):
    eng, cycle_id = cycle
    set_dependencies(eng, cycle_id, [dep("K-1", ["K-2"])], "me")
    before = _dep_ids(eng)
    out = set_dependencies(eng, cycle_id, [dep("K-1", ["K-2"], text="clearer")], "me")
    assert (out["added"], out["removed"]) == (1, 1)
    assert _dep_ids(eng) != before


@pytest.mark.parametrize(("deps", "match"), [
    ([dep("K-1", ["K-9"])], "no live finding K-9"),
    ([dep("K-9", ["K-1"])], "no live finding K-9"),
    ([dep("K-1", ["K-1"])], "K-1 cannot depend on itself"),
    ([dep("K-1", ["K-2"], opt="z")], "'z' is not an option of K-1"),
    ([dep("K-1", ["K-2"]), dep("K-1", ["K-2"], effect="info")], r"K-1 \(a\) → K-2 is listed twice"),
    ([dep("K-1", ["K-2", "K-2"])], "listed twice"),
    ([dep("K-1", ["K-2"], effect="blocks")], "effect must be one of moot, info"),
    ([dep("K-1", [])], "then must be a non-empty list"),
    ([dep("K-1", "K-2")], "then must be a non-empty list"),
    ([dep("K-1", ["K-2"], why="")], "why is required"),
    ([dep("K-1", ["K-2"], text=" ")], "text is required"),
    ([dep("K-1", ["K-2"], opt="")], "opt .* is required"),
    ([{"first": "K-1", "then": ["K-2"]}], "opt, effect, why, text required"),
    ([{**dep("K-1", ["K-2"]), "when": "x"}], "unknown keys: when"),
    ([dep("K-1", ["K-2"]), dep("K-2", ["K-3"]), dep("K-3", ["K-1"])],
     "moot dependencies form a loop: K-1 → K-2 → K-3 → K-1"),
    ({"K-1": "K-2"}, "dependencies must be a list"),
])
def test_an_invalid_set_is_refused_and_the_old_one_stays(cycle, deps, match):
    eng, cycle_id = cycle
    set_dependencies(eng, cycle_id, [dep("K-4", ["K-3"])], "me")
    with pytest.raises(ValueError, match=match):
        set_dependencies(eng, cycle_id, deps, "me")
    assert _live(eng) == [(4, "a", 3, "moot")]


def test_info_edges_are_not_part_of_the_loop_check(cycle):
    eng, cycle_id = cycle
    set_dependencies(eng, cycle_id, [dep("K-1", ["K-2"]), dep("K-2", ["K-1"], effect="info")],
                     "me")
    assert len(_live(eng)) == 2


@pytest.mark.parametrize(("by", "match"), [("", "recorded_by is required"),
                                           ("r" * 201, "recorded_by too long")])
def test_the_recorder_is_required_and_width_checked(cycle, by, match):
    eng, cycle_id = cycle
    with pytest.raises(ValueError, match=match):
        set_dependencies(eng, cycle_id, [dep("K-1", ["K-2"])], by)
    assert _live(eng) == []


def test_a_pair_with_a_soft_deleted_endpoint_is_not_live(cycle):
    eng, cycle_id = cycle
    set_dependencies(eng, cycle_id, [dep("K-1", ["K-2", "K-3"])], "me")
    with eng.begin() as conn:
        conn.execute(findings.update().where(findings.c.seq == 3)
                     .values(deleted_at=sa.func.current_timestamp()))
    assert [d["then"] for d in export_triage(eng, cycle_id)["dependencies"]] == ["K-2"]
    with pytest.raises(ValueError, match="no live finding K-3"):
        set_dependencies(eng, cycle_id, [dep("K-1", ["K-3"])], "me")


def test_a_closed_cycle_refuses_a_new_set(cycle):
    eng, cycle_id = cycle
    decide_findings(eng, cycle_id, {f"K-{n}": {"dec": "note"} for n in (1, 2, 3, 4)}, **OWNER)
    close_triage(eng, cycle_id, source="chat")
    with pytest.raises(ValueError, match="is closed"):
        set_dependencies(eng, cycle_id, [dep("K-1", ["K-2"])], "me")


# ── an automatic note ends with its dependencies ─────────────────────────────


def test_an_automatic_note_resting_only_on_removed_rows_returns_to_undecided(cycle):
    eng, cycle_id = cycle
    set_dependencies(eng, cycle_id, [dep("K-1", ["K-2"]), dep("K-3", ["K-4"])], "me")
    to_k2, to_k4 = _dep_ids(eng)
    _auto_note(eng, 2, [to_k2])
    _auto_note(eng, 4, [to_k4])
    out = set_dependencies(eng, cycle_id, [dep("K-3", ["K-4"])], "me")
    assert out["auto_reverted"] == ["K-2"]
    assert all(v is None for v in _decision(eng, 2).values())  # undecided, stamp and basis gone
    assert _decision(eng, 4)["decision_basis"] == "auto"  # its row was kept


def test_a_note_that_still_rests_on_a_live_row_stays(cycle):
    eng, cycle_id = cycle
    set_dependencies(eng, cycle_id, [dep("K-1", ["K-3"]), dep("K-2", ["K-3"])], "me")
    _auto_note(eng, 3, _dep_ids(eng))
    out = set_dependencies(eng, cycle_id, [dep("K-2", ["K-3"])], "me")
    assert out["auto_reverted"] == []
    assert _decision(eng, 3)["decision"] == "note"


def test_an_answer_of_the_owner_or_of_unknown_basis_is_never_reverted(cycle):
    eng, cycle_id = cycle
    set_dependencies(eng, cycle_id, [dep("K-1", ["K-2", "K-3"])], "me")
    decide_findings(eng, cycle_id, {"K-2": {"dec": "backlog", "note": "mine"}}, **OWNER)
    _auto_note(eng, 3, _dep_ids(eng), basis_at_matches=False)  # an older client's overwrite
    out = set_dependencies(eng, cycle_id, [], "me")
    assert out["auto_reverted"] == []
    assert _decision(eng, 2)["decision"] == "backlog"
    assert _decision(eng, 3)["decision"] == "note"


def test_a_note_resting_on_rows_removed_earlier_is_reverted_by_the_call_removing_the_last(cycle):
    eng, cycle_id = cycle
    set_dependencies(eng, cycle_id, [dep("K-1", ["K-3"]), dep("K-2", ["K-3"])], "me")
    _auto_note(eng, 3, _dep_ids(eng))
    set_dependencies(eng, cycle_id, [dep("K-2", ["K-3"])], "me")
    assert set_dependencies(eng, cycle_id, [], "me")["auto_reverted"] == ["K-3"]


def test_the_closed_record_names_the_sources_of_an_automatic_note(cycle):
    eng, cycle_id = cycle
    set_dependencies(eng, cycle_id, [dep("K-1", ["K-2"], opt="b")], "me")
    _auto_note(eng, 2, _dep_ids(eng))
    decide_findings(eng, cycle_id, {"K-1": {"dec": "fix", "opt": "b"}, "K-3": {"dec": "note"},
                                    "K-4": {"dec": "note"}}, **OWNER)
    close_triage(eng, cycle_id, source="chat")
    answers = export_triage(eng, cycle_id)["closed"]["answers"]
    assert answers["K-2"] == {"dec": "note", "opt": "", "note": "", "basis": "auto",
                              "auto": ["K-1 (b)"]}
