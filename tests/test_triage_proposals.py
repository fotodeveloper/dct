"""Triage lanes — participants and proposal revisions (contract 2026-12-09
§2.1, §2.2, D8).

A voice has an identity inside its cycle: the coordinator, created with the
cycle, and every counter participant, created by its first proposal under a
new label. One participant's positions on one finding are revisions: a
retry of the same position writes nothing, a changed position needs a
reason and records what it replaced, a position confirmed after a
verification is a new revision. Another label never overwrites a
participant's rows; a withdrawn label never comes back.
Expectations come from the contract, not from reading the code.
"""

from __future__ import annotations

import pytest
import sqlalchemy as sa

from dct.core.projects import create_project
from dct.db import finding_proposals, findings, triage_cycles, triage_participants
from dct.workflows.triage import (
    close_triage,
    decide_findings,
    export_triage,
    open_triage,
    record_findings,
    suggest_findings,
    verify_finding,
    withdraw_participant,
)

COORDINATOR = "Claude Code"
OWNER = {"decided_by": "owner", "decision_source": "owner chat 2026-12-09"}


def finding(**over):
    base = {
        "title": "Orders of other customers are readable",
        "fp": "owner filter violated at order detail by a foreign pk",
        "S": 3, "O": 2, "E": 2, "K": "S", "origin": "diff", "type": "security",
        "area": "shop/views.py:42", "src": "codex",
        "opts": [
            {"k": "a", "t": "Filter by owner", "why": "removes the cause", "root": True, "rec": True},
            {"k": "b", "t": "Hide the URL", "why": "obscurity", "root": False, "rec": False},
        ],
    }
    base.update(over)
    return base


@pytest.fixture
def cycle(engine):
    """K-1 (class fix, recommended a), K-2 (no options, class backlog)."""
    create_project(engine, "proj-a", "A")
    cycle_id = open_triage(engine, "proj-a", "rev-1", "review", COORDINATOR)["cycle_id"]
    record_findings(engine, cycle_id, [
        finding(), finding(fp="second", title="Two", S=2, O=1, E=2, K="M", opts=[]),
    ])
    return engine, cycle_id


def _participants(eng, cycle_id):
    with eng.connect() as conn:
        return [tuple(r) for r in conn.execute(
            sa.select(triage_participants.c.role, triage_participants.c.label,
                      triage_participants.c.withdrawn_at.is_not(None))
            .where(triage_participants.c.cycle_id == cycle_id)
            .order_by(triage_participants.c.id))]


def _rows(eng, cycle_id, seq):
    """Every proposal row of K-<seq>, oldest first, with its voice."""
    with eng.connect() as conn:
        return conn.execute(
            sa.select(finding_proposals, triage_participants.c.label,
                      triage_participants.c.role)
            .join(triage_participants,
                  triage_participants.c.id == finding_proposals.c.participant_id)
            .join(findings, findings.c.id == finding_proposals.c.finding_id)
            .where(findings.c.cycle_id == cycle_id, findings.c.seq == seq)
            .order_by(finding_proposals.c.id)).all()


def _current(eng, cycle_id, seq, label):
    rows = [r for r in _rows(eng, cycle_id, seq) if r.label == label and r.superseded_at is None]
    assert len(rows) <= 1
    return rows[0] if rows else None


def _count(eng, table):
    with eng.connect() as conn:
        return conn.execute(sa.select(sa.func.count()).select_from(table)).scalar_one()


# ── the coordinator, created with the cycle ──────────────────────────────────


def test_open_triage_creates_the_coordinator_and_marks_the_cycle_taken_over(engine):
    create_project(engine, "proj-a", "A")
    cycle_id = open_triage(engine, "proj-a", "rev-1", "review", "Codex (gpt-5.5)")["cycle_id"]
    assert _participants(engine, cycle_id) == [("coordinator", "Codex (gpt-5.5)", False)]
    with engine.connect() as conn:
        assert conn.execute(sa.select(triage_cycles.c.proposals_imported_at)
                            .where(triage_cycles.c.id == cycle_id)).scalar_one() is not None


def test_a_refused_open_creates_no_participant(engine):
    create_project(engine, "proj-a", "A")
    open_triage(engine, "proj-a", "rev-1", "review", COORDINATOR)
    with pytest.raises(ValueError, match="already exists"):
        open_triage(engine, "proj-a", "rev-1", "review", "someone else")
    assert _count(engine, triage_participants) == 1


def test_a_creator_label_wider_than_a_participant_label_is_refused(engine):
    create_project(engine, "proj-a", "A")
    open_triage(engine, "proj-a", "rev-1", "review", "c" * 200)
    with pytest.raises(ValueError, match="never truncated"):
        open_triage(engine, "proj-a", "rev-2", "review", "c" * 201)
    assert _count(engine, triage_cycles) == 1


# ── a counter participant's revisions ────────────────────────────────────────


def test_the_first_proposal_creates_the_counter_and_revision_one(cycle):
    eng, cycle_id = cycle
    out = suggest_findings(eng, cycle_id, "Codex", {"K-1": {"dec": "fix", "opt": "a", "note": "n"}})
    assert out["suggested"] == 1 and out["unchanged"] == []
    assert (out["participant"]["label"], out["participant"]["role"]) == ("Codex", "counter")
    assert _participants(eng, cycle_id) == [("coordinator", COORDINATOR, False),
                                             ("counter", "Codex", False)]
    [row] = _rows(eng, cycle_id, 1)
    assert (row.decision, row.opt, row.note, row.revision) == ("fix", "a", "n", 1)
    assert (row.was_decision, row.was_opt, row.reason) == (None, None, None)
    assert (row.superseded_at, row.stale_since) == (None, None)


def test_a_proposal_never_writes_a_decision_or_the_version_1_columns(cycle):
    eng, cycle_id = cycle
    decide_findings(eng, cycle_id, {"K-1": {"dec": "reject", "note": "owner"}}, **OWNER)
    suggest_findings(eng, cycle_id, "Codex", {"K-1": {"dec": "fix", "opt": "a"}})
    with eng.connect() as conn:
        row = conn.execute(sa.select(findings).where(findings.c.seq == 1)).mappings().one()
    assert (row["decision"], row["decision_note"]) == ("reject", "owner")
    assert (row["suggested_decision"], row["suggested_by"], row["suggested_at"]) == (
        None, None, None)


def test_the_same_position_again_is_an_idempotent_retry(cycle):
    eng, cycle_id = cycle
    batch = {"K-1": {"dec": "fix", "opt": "a", "note": "n"}, "K-2": {"dec": "backlog"}}
    suggest_findings(eng, cycle_id, "Codex", batch)
    out = suggest_findings(eng, cycle_id, "Codex", batch)
    assert (out["suggested"], out["unchanged"]) == (0, ["K-1", "K-2"])
    assert len(_rows(eng, cycle_id, 1)) == 1 and len(_rows(eng, cycle_id, 2)) == 1


@pytest.mark.parametrize("empty", ["", None])
def test_an_empty_note_or_opt_is_the_same_position_as_none(cycle, empty):
    eng, cycle_id = cycle
    suggest_findings(eng, cycle_id, "Codex", {"K-1": {"dec": "verify"}})
    out = suggest_findings(eng, cycle_id, "Codex", {"K-1": {"dec": "verify", "opt": empty,
                                                            "note": empty}})
    assert out["unchanged"] == ["K-1"]


def test_a_changed_position_needs_a_reason_and_records_what_it_replaced(cycle):
    eng, cycle_id = cycle
    suggest_findings(eng, cycle_id, "Codex", {"K-1": {"dec": "fix", "opt": "a"}})
    with pytest.raises(ValueError, match=r"reason is required — the position changes from "
                                         r"fix \(a\) to fix \(b\)"):
        suggest_findings(eng, cycle_id, "Codex", {"K-2": {"dec": "note"},
                                                  "K-1": {"dec": "fix", "opt": "b"}})
    assert len(_rows(eng, cycle_id, 1)) == 1 and _rows(eng, cycle_id, 2) == []  # atomic

    suggest_findings(eng, cycle_id, "Codex", {"K-1": {"dec": "fix", "opt": "b",
                                                      "reason": "(a) breaks the API"}})
    first, second = _rows(eng, cycle_id, 1)
    assert first.superseded_at is not None
    assert (second.decision, second.opt, second.revision) == ("fix", "b", 2)
    assert (second.was_decision, second.was_opt, second.reason) == ("fix", "a",
                                                                     "(a) breaks the API")
    assert second.superseded_at is None


@pytest.mark.parametrize("blank", ["", " ", "\t", " \n "])
def test_a_blank_reason_does_not_count_as_one(cycle, blank):
    eng, cycle_id = cycle
    suggest_findings(eng, cycle_id, "Codex", {"K-1": {"dec": "fix", "opt": "a"}})
    with pytest.raises(ValueError, match="reason is required — the position changes"):
        suggest_findings(eng, cycle_id, "Codex", {"K-1": {"dec": "reject", "reason": blank}})
    with pytest.raises(ValueError, match="reason is required — the coordinator's first"):
        suggest_findings(eng, cycle_id, COORDINATOR, {"K-2": {"dec": "note", "reason": blank}},
                         role="coordinator")
    assert len(_rows(eng, cycle_id, 1)) == 1 and _rows(eng, cycle_id, 2) == []


def test_only_the_note_changing_is_a_revision_without_a_reason(cycle):
    eng, cycle_id = cycle
    suggest_findings(eng, cycle_id, "Codex", {"K-1": {"dec": "fix", "opt": "a", "note": "v1"}})
    out = suggest_findings(eng, cycle_id, "Codex", {"K-1": {"dec": "fix", "opt": "a",
                                                            "note": "v2"}})
    assert out["suggested"] == 1
    current = _current(eng, cycle_id, 1, "Codex")
    assert (current.note, current.revision, current.was_decision, current.was_opt) == (
        "v2", 2, "fix", "a")


def test_a_position_confirmed_after_a_verification_is_a_new_revision(cycle):
    eng, cycle_id = cycle
    suggest_findings(eng, cycle_id, "Codex", {"K-1": {"dec": "fix", "opt": "a"}})
    verify_finding(eng, cycle_id, "K-1", "reproduced", "red test", "Claude Code")
    assert _current(eng, cycle_id, 1, "Codex").stale_since is not None

    out = suggest_findings(eng, cycle_id, "Codex", {"K-1": {"dec": "fix", "opt": "a"}})
    assert out["suggested"] == 1
    current = _current(eng, cycle_id, 1, "Codex")
    assert (current.revision, current.stale_since, current.reason) == (2, None, None)


def test_a_stale_position_changed_still_needs_a_reason(cycle):
    eng, cycle_id = cycle
    suggest_findings(eng, cycle_id, "Codex", {"K-1": {"dec": "fix", "opt": "a"}})
    verify_finding(eng, cycle_id, "K-1", "refuted", "not reachable", "Claude Code")
    with pytest.raises(ValueError, match="reason is required"):
        suggest_findings(eng, cycle_id, "Codex", {"K-1": {"dec": "reject"}})


def test_another_label_is_another_voice_and_never_overwrites(cycle):
    eng, cycle_id = cycle
    suggest_findings(eng, cycle_id, "Codex", {"K-1": {"dec": "fix", "opt": "a"}})
    suggest_findings(eng, cycle_id, "Gemini", {"K-1": {"dec": "reject"}})
    assert [(r.label, r.decision, r.superseded_at) for r in _rows(eng, cycle_id, 1)] == [
        ("Codex", "fix", None), ("Gemini", "reject", None)]
    assert [p[1] for p in _participants(eng, cycle_id)] == [COORDINATOR, "Codex", "Gemini"]


def test_a_label_is_matched_exactly(cycle):
    eng, cycle_id = cycle
    suggest_findings(eng, cycle_id, "Codex", {"K-1": {"dec": "fix"}})
    suggest_findings(eng, cycle_id, "codex", {"K-1": {"dec": "fix"}})
    assert [p[1] for p in _participants(eng, cycle_id)] == [COORDINATOR, "Codex", "codex"]


@pytest.mark.parametrize(("label", "ok"), [("c" * 200, True), ("c" * 201, False)])
def test_a_label_fits_the_participant_column_or_is_refused(cycle, label, ok):
    eng, cycle_id = cycle
    if ok:
        suggest_findings(eng, cycle_id, label, {"K-1": {"dec": "fix"}})
        assert _participants(eng, cycle_id)[-1][1] == label
    else:
        with pytest.raises(ValueError, match="never truncated"):
            suggest_findings(eng, cycle_id, label, {"K-1": {"dec": "fix"}})
        assert len(_participants(eng, cycle_id)) == 1


@pytest.mark.parametrize(("kwargs", "match"), [
    ({"role": "owner"}, "role must be one of coordinator, counter"),
    ({"role": None}, "role must be one of"),
])
def test_an_unknown_role_is_refused(cycle, kwargs, match):
    eng, cycle_id = cycle
    with pytest.raises(ValueError, match=match):
        suggest_findings(eng, cycle_id, "Codex", {"K-1": {"dec": "fix"}}, **kwargs)


@pytest.mark.parametrize(("entry", "match"), [
    ({"dec": "fix", "reason": 5}, "reason must be a string"),
    ({"dec": "fix", "why": "x"}, "unknown keys: why"),
    ({"dec": "fix", "opt": "z"}, "'z' is not an option of K-1"),
])
def test_a_bad_entry_writes_no_row_and_no_participant(cycle, entry, match):
    eng, cycle_id = cycle
    with pytest.raises(ValueError, match=match):
        suggest_findings(eng, cycle_id, "Codex", {"K-2": {"dec": "note"}, "K-1": entry})
    assert _count(eng, finding_proposals) == 0
    assert len(_participants(eng, cycle_id)) == 1


# ── the coordinator's own revision ───────────────────────────────────────────


def test_coordinator_can_explain_the_baseline_without_a_change_reason(cycle):
    eng, cycle_id = cycle
    batch = {"K-1": {"dec": "fix", "opt": "a", "note": "The check runs before the write."},
             "K-2": {"dec": "backlog", "opt": ""}}
    first = suggest_findings(eng, cycle_id, COORDINATOR, batch, role="coordinator")
    assert first["suggested"] == 2
    for seq, expected in [(1, ("fix", "a")), (2, ("backlog", None))]:
        row = _current(eng, cycle_id, seq, COORDINATOR)
        assert (row.was_decision, row.was_opt) == (row.decision, row.opt) == expected
        assert row.reason is None
    again = suggest_findings(eng, cycle_id, COORDINATOR, batch, role="coordinator")
    assert again["unchanged"] == ["K-1", "K-2"]


@pytest.mark.parametrize("proposal", [{"dec": "fix", "opt": "b"}, {"dec": "backlog", "opt": "a"},
                                      {"dec": "fix"}])
def test_first_departure_from_baseline_requires_a_reason(cycle, proposal):
    eng, cycle_id = cycle
    with pytest.raises(ValueError, match=r"reason is required — the coordinator's first "
                                         r"proposal on K-1 replaces its baseline fix \(a\)"):
        suggest_findings(eng, cycle_id, COORDINATOR, {"K-1": proposal}, role="coordinator")
    assert _rows(eng, cycle_id, 1) == []


def test_the_coordinators_changed_first_row_keeps_its_baseline(cycle):
    eng, cycle_id = cycle
    out = suggest_findings(eng, cycle_id, COORDINATOR,
                           {"K-1": {"dec": "fix", "opt": "b", "reason": "after the exchange"}},
                           role="coordinator")
    assert out["participant"]["role"] == "coordinator"
    [row] = _rows(eng, cycle_id, 1)
    assert (row.role, row.decision, row.opt, row.revision) == ("coordinator", "fix", "b", 1)
    assert (row.was_decision, row.was_opt) == ("fix", "a")  # the baseline it replaced
    assert len(_participants(eng, cycle_id)) == 1


def test_the_coordinator_role_is_bound_to_the_coordinators_label(cycle):
    eng, cycle_id = cycle
    with pytest.raises(ValueError, match="the coordinator of triage cycle rev-1 is 'Claude Code'"):
        suggest_findings(eng, cycle_id, "Codex", {"K-1": {"dec": "fix", "reason": "r"}},
                         role="coordinator")
    assert _count(eng, finding_proposals) == 0


def test_a_new_counter_under_the_coordinators_label_is_refused(cycle):
    eng, cycle_id = cycle
    with pytest.raises(ValueError, match="'Claude Code' is the coordinator of triage cycle rev-1"):
        suggest_findings(eng, cycle_id, COORDINATOR, {"K-1": {"dec": "fix"}})
    assert _participants(eng, cycle_id) == [("coordinator", COORDINATOR, False)]


def test_a_counter_the_import_made_under_the_coordinators_label_still_proposes(cycle):
    """§9: version 1 let one name open a cycle and propose in it; the import
    made that name a separate counter row, which keeps proposing."""
    eng, cycle_id = cycle
    with eng.begin() as conn:
        conn.execute(triage_participants.insert().values(
            cycle_id=cycle_id, label=COORDINATOR, role="counter"))
    suggest_findings(eng, cycle_id, COORDINATOR, {"K-1": {"dec": "verify"}})
    assert _current(eng, cycle_id, 1, COORDINATOR).role == "counter"


# ── withdrawal ───────────────────────────────────────────────────────────────


def test_a_withdrawn_participant_keeps_its_rows_and_its_label_is_refused(cycle):
    eng, cycle_id = cycle
    suggest_findings(eng, cycle_id, "Codex", {"K-1": {"dec": "fix", "opt": "a"}})
    out = withdraw_participant(eng, cycle_id, "Codex", "proposed against the wrong diff")
    assert out["participant"]["label"] == "Codex" and out["withdrawn_at"]
    assert _participants(eng, cycle_id)[-1] == ("counter", "Codex", True)
    assert len(_rows(eng, cycle_id, 1)) == 1

    with pytest.raises(ValueError, match=r"'Codex' withdrew from triage cycle rev-1 on "
                                         r"\d{4}-\d{2}-\d{2} \(proposed against the wrong diff\)"):
        suggest_findings(eng, cycle_id, "Codex", {"K-2": {"dec": "note"}})
    assert _rows(eng, cycle_id, 2) == []
    with pytest.raises(ValueError, match="withdrew"):
        withdraw_participant(eng, cycle_id, "Codex", "again")


def test_a_withdrawn_voice_no_longer_counts(cycle):
    eng, cycle_id = cycle
    suggest_findings(eng, cycle_id, "Codex", {"K-1": {"dec": "reject"}})
    suggest_findings(eng, cycle_id, "Gemini", {"K-1": {"dec": "fix", "opt": "a"},
                                               "K-2": {"dec": "backlog"}})
    assert export_triage(eng, cycle_id)["cards"][0]["lane"] == "dispute"
    withdraw_participant(eng, cycle_id, "Codex", "duplicate run")
    export = export_triage(eng, cycle_id)
    k1 = export["cards"][0]
    assert (k1["lane"], k1.get("agreed")) == ("agreed_fix", True)
    assert [p["withdrawn"] for p in export["participants"]] == [False, True, False]


def test_withdrawing_the_last_counter_turns_the_lanes_off(cycle):
    eng, cycle_id = cycle
    suggest_findings(eng, cycle_id, "Codex", {"K-1": {"dec": "fix", "opt": "a"}})
    withdraw_participant(eng, cycle_id, "Codex", "not needed")
    export = export_triage(eng, cycle_id)
    assert export["cycle"]["lanes"] is False
    assert all("lane" not in c and "agreed" not in c for c in export["cards"])


@pytest.mark.parametrize(("by", "reason", "match"), [
    (COORDINATOR, "r", "the coordinator is never withdrawn"),
    ("Nobody", "r", "no counter participant 'Nobody'"),
    ("Codex", "", "reason is required"),
    ("Codex", None, "reason is required"),
    ("", "r", "by is required"),
])
def test_withdrawal_refusals_write_nothing(cycle, by, reason, match):
    eng, cycle_id = cycle
    suggest_findings(eng, cycle_id, "Codex", {"K-1": {"dec": "fix"}})
    with pytest.raises(ValueError, match=match):
        withdraw_participant(eng, cycle_id, by, reason)
    assert all(not withdrawn for _role, _label, withdrawn in _participants(eng, cycle_id))


def test_a_closed_cycle_refuses_proposals_and_withdrawals(cycle):
    eng, cycle_id = cycle
    suggest_findings(eng, cycle_id, "Codex", {"K-1": {"dec": "fix"}})
    decide_findings(eng, cycle_id, {"K-1": {"dec": "fix"}, "K-2": {"dec": "note"}}, **OWNER)
    close_triage(eng, cycle_id, source="chat")
    for call in (lambda: suggest_findings(eng, cycle_id, "Codex", {"K-1": {"dec": "note",
                                                                          "reason": "r"}}),
                 lambda: withdraw_participant(eng, cycle_id, "Codex", "late")):
        with pytest.raises(ValueError, match="is closed"):
            call()
    assert len(_rows(eng, cycle_id, 1)) == 1
