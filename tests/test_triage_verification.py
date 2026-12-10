"""Triage lanes — verifications of a finding (contract 2026-12-09 §2.4, #1147).

A verification is appended, never edited. It may move S / O / E (a reason is
then required, a value equal to the current one is no change); the class is
derived again, an override is kept and reported. Every position taken before
it becomes stale, the coordinator's included, so nobody's earlier answer
counts as an answer to the verified finding. A decision already recorded is
kept and marked, never changed. The export shows the reviewer's original
values and every verification, oldest first.
Expectations come from the contract, not from reading the code.
"""

from __future__ import annotations

import threading
from concurrent.futures import ThreadPoolExecutor

import pytest
import sqlalchemy as sa
import test_migration_guarantees as guarantees

from dct.core.projects import create_project
from dct.db import finding_proposals, finding_verifications, findings
from dct.workflows.triage import (
    close_triage,
    decide_findings,
    export_triage,
    open_triage,
    record_findings,
    suggest_findings,
    verify_finding,
)

OWNER = {"decided_by": "owner", "decision_source": "owner chat 2026-12-09"}
two_engines = guarantees.two_engines


def finding(**over):
    base = {
        "title": "Lost write", "fp": "write kept violated at save by a race",
        "S": 3, "O": 2, "E": 2, "K": "S", "origin": "diff", "type": "correctness",
        "src": "codex",
        "opts": [{"k": "a", "t": "lock the row", "why": "cause", "root": True, "rec": True},
                 {"k": "b", "t": "retry", "why": "", "root": False, "rec": False}],
    }
    base.update(over)
    return base


@pytest.fixture
def cycle(engine):
    """K-1: S3 O2 E2 → class fix; K-2: no options."""
    create_project(engine, "proj-a", "A")
    cycle_id = open_triage(engine, "proj-a", "rev-1", "review", "Claude Code")["cycle_id"]
    record_findings(engine, cycle_id, [finding(), finding(fp="other", title="Other", opts=[])])
    return engine, cycle_id


def _finding(eng, seq):
    with eng.connect() as conn:
        return conn.execute(sa.select(findings).where(findings.c.seq == seq)).mappings().one()


def _verifications(eng):
    with eng.connect() as conn:
        return conn.execute(sa.select(finding_verifications)
                            .order_by(finding_verifications.c.id)).mappings().all()


def _card(eng, cycle_id, seq=1):
    return next(c for c in export_triage(eng, cycle_id)["cards"] if c["id"] == f"K-{seq}")


def test_a_verification_without_a_change_is_appended_and_changes_no_field(cycle):
    eng, cycle_id = cycle
    out = verify_finding(eng, cycle_id, "K-1", "reproduced", "red test fails", "Claude Code",
                         evidence="tests/test_save.py::test_race")
    assert out["changed"] == {} and out["finding"] == "K-1" and out["class_rec"] == "fix"
    [row] = _verifications(eng)
    assert (row["result"], row["text"], row["evidence"], row["verified_by"]) == (
        "reproduced", "red test fails", "tests/test_save.py::test_race", "Claude Code")
    assert all(row[c] is None for c in ("impact_from", "impact_to", "reachability_from",
                                        "reachability_to", "evidence_from", "evidence_to"))
    assert (_finding(eng, 1)["impact"], _finding(eng, 1)["class_rec"]) == (3, "fix")


def test_a_change_moves_the_field_rederives_the_class_and_needs_a_reason(cycle):
    eng, cycle_id = cycle
    with pytest.raises(ValueError, match="reason is required — the verification changes O"):
        verify_finding(eng, cycle_id, "K-1", "confirmed_by_reading", "only staff reach it",
                       "Claude Code", changes={"O": 0})
    assert _verifications(eng) == [] and _finding(eng, 1)["reachability"] == "2"

    out = verify_finding(eng, cycle_id, "K-1", "confirmed_by_reading", "only staff reach it",
                         "Claude Code", changes={"O": 0}, reason="the view is staff-only")
    assert out["changed"] == {"O": {"from": 2, "to": 0}}
    assert out["class_rec"] == "reject"  # rubric rule 3: O = 0
    row = _finding(eng, 1)
    assert (row["reachability"], row["class_rec"]) == ("0", "reject")
    [v] = _verifications(eng)
    assert (v["reachability_from"], v["reachability_to"], v["change_reason"]) == (
        "2", "0", "the view is staff-only")


def test_the_fields_take_their_full_names_too(cycle):
    """The tool schema names S | impact, O | reachability, E | evidence, as
    record_findings accepts them."""
    eng, cycle_id = cycle
    out = verify_finding(eng, cycle_id, "K-1", "confirmed_by_reading", "read", "Claude Code",
                         changes={"impact": 2, "reachability": 1, "evidence": "3"},
                         reason="staff only")
    assert out["changed"] == {"S": {"from": 3, "to": 2}, "O": {"from": 2, "to": 1},
                              "E": {"from": 2, "to": 3}}
    row = _finding(eng, 1)
    assert (row["impact"], row["reachability"], row["evidence"]) == (2, "1", 3)


def test_a_value_equal_to_the_current_one_is_not_a_change(cycle):
    eng, cycle_id = cycle
    out = verify_finding(eng, cycle_id, "K-1", "reproduced", "same", "Claude Code",
                         changes={"S": 3, "O": "2", "E": "2"})
    assert out["changed"] == {}
    [v] = _verifications(eng)
    assert (v["impact_from"], v["impact_to"], v["change_reason"]) == (None, None, None)


def test_o_may_become_unresolved_and_every_change_is_reported(cycle):
    eng, cycle_id = cycle
    out = verify_finding(eng, cycle_id, 1, "not_reproduced", "could not trigger it",
                         "Claude Code", changes={"O": "?", "E": 1, "S": 3}, reason="no repro")
    assert out["changed"] == {"O": {"from": 2, "to": "?"}, "E": {"from": 2, "to": 1}}
    assert out["class_rec"] == "verify"  # rubric rule 5: S≥2 with O unresolved


def test_an_override_is_kept_and_reported_when_the_class_moves_under_it(cycle):
    eng, cycle_id = cycle
    record_findings(eng, cycle_id, [finding(fp="third", title="Third", cls="backlog",
                                            clsWhy="scheduled already")])
    moved = verify_finding(eng, cycle_id, "K-3", "refuted", "unreachable", "Claude Code",
                           changes={"O": 0}, reason="dead code")
    assert moved["override_kept"] == ["K-3"]
    row = _finding(eng, 3)
    assert (row["class_override"], row["class_rec"]) == ("backlog", "reject")

    still = verify_finding(eng, cycle_id, "K-3", "reproduced", "again", "Claude Code",
                           changes={"E": 3}, reason="red test")
    assert still["override_kept"] == []  # reject → reject: the class did not move
    plain = verify_finding(eng, cycle_id, "K-1", "refuted", "x", "Claude Code",
                           changes={"O": 0}, reason="dead code")
    assert plain["override_kept"] == []


def test_every_current_position_becomes_stale_the_coordinators_included(cycle):
    eng, cycle_id = cycle
    suggest_findings(eng, cycle_id, "Codex", {"K-1": {"dec": "fix", "opt": "a"},
                                              "K-2": {"dec": "note"}})
    suggest_findings(eng, cycle_id, "Codex", {"K-1": {"dec": "fix", "opt": "b",
                                                      "reason": "simpler"}})
    suggest_findings(eng, cycle_id, "Claude Code", {"K-1": {"dec": "verify",
                                                            "reason": "unsure"}},
                     role="coordinator")
    out = verify_finding(eng, cycle_id, "K-1", "reproduced", "red", "Claude Code")
    assert out["stale"] == 2  # Codex's current row and the coordinator's
    with eng.connect() as conn:
        rows = conn.execute(sa.select(finding_proposals.c.finding_id,
                                      finding_proposals.c.superseded_at.is_not(None),
                                      finding_proposals.c.stale_since.is_not(None))
                            .order_by(finding_proposals.c.id)).all()
    k1, k2 = _finding(eng, 1)["id"], _finding(eng, 2)["id"]
    assert [tuple(r) for r in rows] == [
        (k1, True, False),   # superseded: history, not marked
        (k2, False, False),
        (k1, False, True),
        (k1, False, True),
    ]

    proposals = export_triage(eng, cycle_id)["proposals"]["K-1"]
    assert proposals[0]["stale"] is True  # the coordinator's stale revision is shown …
    assert proposals[0]["baseline"] == {"dec": "fix", "opt": "a"}  # … and the baseline applies
    card = _card(eng, cycle_id)
    assert card["positions"] == [{"dec": "fix", "opt": "a", "by": ["Claude Code"],
                                  "coordinator": True}]
    assert card["lane"] == "incomplete"


def test_a_second_verification_keeps_the_first_staleness(cycle):
    eng, cycle_id = cycle
    suggest_findings(eng, cycle_id, "Codex", {"K-1": {"dec": "fix", "opt": "a"}})
    verify_finding(eng, cycle_id, "K-1", "reproduced", "first", "Claude Code")
    with eng.connect() as conn:
        first = conn.execute(sa.select(finding_proposals.c.stale_since)).scalar_one()
    assert verify_finding(eng, cycle_id, "K-1", "reproduced", "second", "Claude Code")[
        "stale"] == 0
    with eng.connect() as conn:
        assert conn.execute(sa.select(finding_proposals.c.stale_since)).scalar_one() == first


def test_a_recorded_decision_is_kept_and_marked_until_it_is_made_again(cycle):
    eng, cycle_id = cycle
    decide_findings(eng, cycle_id, {"K-1": {"dec": "fix", "opt": "a", "note": "go"}}, **OWNER)
    assert "decided_before" not in _card(eng, cycle_id)
    out = verify_finding(eng, cycle_id, "K-1", "refuted", "not reachable", "Claude Code",
                         changes={"O": 0}, reason="dead code")
    assert out["decided_before"] == ["K-1"]
    row = _finding(eng, 1)
    assert (row["decision"], row["decision_opt"], row["decision_note"]) == ("fix", "a", "go")
    assert _card(eng, cycle_id)["decided_before"] is True

    decide_findings(eng, cycle_id, {"K-1": {"dec": "reject"}}, **OWNER)
    assert "decided_before" not in _card(eng, cycle_id)
    assert verify_finding(eng, cycle_id, "K-2", "reproduced", "x", "Claude Code")[
        "decided_before"] == []


def test_the_export_shows_the_reviewers_values_and_every_verification(cycle):
    eng, cycle_id = cycle
    assert not {"orig", "verified"} & set(_card(eng, cycle_id))
    verify_finding(eng, cycle_id, "K-1", "confirmed_by_reading", "staff only", "Claude Code",
                   changes={"S": 2}, reason="internal")
    verify_finding(eng, cycle_id, "K-1", "reproduced", "red test", "Codex",
                   evidence="tests/t.py", changes={"S": 1, "E": 3}, reason="smaller")
    card = _card(eng, cycle_id)
    assert card["orig"] == {"S": 3, "E": 2}  # the reviewer's, not the intermediate 2
    assert (card["S"], card["E"]) == (1, 3)
    first, second = card["verified"]
    assert {k: first[k] for k in ("result", "text", "evidence", "by", "changed", "reason")} == {
        "result": "confirmed_by_reading", "text": "staff only", "evidence": None,
        "by": "Claude Code", "changed": {"S": {"from": 3, "to": 2}}, "reason": "internal"}
    assert second["changed"] == {"S": {"from": 2, "to": 1}, "E": {"from": 2, "to": 3}}
    assert len(first["date"]) == 10 and second["by"] == "Codex"


@pytest.mark.parametrize(("args", "kwargs", "match"), [
    (("K-1", "confirmed", "t", "me"), {}, "result must be one of reproduced"),
    (("K-1", "reproduced", "", "me"), {}, "text is required"),
    (("K-1", "reproduced", "t", ""), {}, "verified_by is required"),
    (("K-1", "reproduced", "t", "v" * 201), {}, "verified_by too long"),
    (("K-1", "reproduced", "t", "me"), {"evidence": "e" * 501}, "evidence too long"),
    (("K-1", "reproduced", "t", "me"), {"changes": {"K": "M"}}, "unknown keys: K"),
    (("K-1", "reproduced", "t", "me"), {"changes": {"S": 2, "impact": 2}, "reason": "r"},
     "S and impact name the same field"),
    (("K-1", "reproduced", "t", "me"), {"changes": {"E": 3}}, "reason is required"),
    (("K-1", "reproduced", "t", "me"), {"changes": {"E": 3}, "reason": " "},
     "reason is required — the verification changes E of K-1"),
    (("K-1", "reproduced", "t", "me"), {"changes": {"E": 3}, "reason": "\t\n"},
     "reason is required — the verification changes E of K-1"),
    (("K-1", "reproduced", "t", "me"), {"changes": {"S": 4}, "reason": "r"}, "S .* must be 0-3"),
    (("K-1", "reproduced", "t", "me"), {"changes": {"O": "x"}, "reason": "r"}, "O .* must be"),
    (("K-1", "reproduced", "t", "me"), {"changes": {"E": True}, "reason": "r"}, "E .* must be"),
    (("K-9", "reproduced", "t", "me"), {}, "no live finding K-9"),
    (("Q-1", "reproduced", "t", "me"), {}, "expected 'K-<n>'"),
])
def test_a_refused_verification_writes_nothing(cycle, args, kwargs, match):
    eng, cycle_id = cycle
    suggest_findings(eng, cycle_id, "Codex", {"K-1": {"dec": "fix"}})
    with pytest.raises(ValueError, match=match):
        verify_finding(eng, cycle_id, *args, **kwargs)
    assert _verifications(eng) == []
    with eng.connect() as conn:
        assert conn.execute(sa.select(finding_proposals.c.stale_since)).scalar_one() is None
    assert _finding(eng, 1)["impact"] == 3


def test_a_soft_deleted_finding_or_a_closed_cycle_is_not_verified(cycle):
    eng, cycle_id = cycle
    with eng.begin() as conn:
        conn.execute(findings.update().where(findings.c.seq == 2)
                     .values(deleted_at=sa.func.current_timestamp()))
    with pytest.raises(ValueError, match="no live finding K-2"):
        verify_finding(eng, cycle_id, "K-2", "reproduced", "t", "me")
    decide_findings(eng, cycle_id, {"K-1": {"dec": "fix"}}, **OWNER)
    close_triage(eng, cycle_id, source="chat")
    with pytest.raises(ValueError, match="is closed"):
        verify_finding(eng, cycle_id, "K-1", "reproduced", "t", "me")
    assert _verifications(eng) == []


# ── the order of events is the order of the writes under the cycle lock ──────


def _race(engines, first, second):
    """Run `first` on engines[0] and `second` on engines[1] so that `first`
    reads the clock, then waits (at most a second) for `second` to finish
    before it goes on — the interleaving a timestamp read before the cycle
    lock allows. → (result of first, result of second)."""
    from dct.workflows import triage

    real_now = triage._now
    clock_read, second_done = threading.Event(), threading.Event()
    racer = {}

    def now():
        value = real_now()
        if threading.get_ident() == racer.get("first") and not clock_read.is_set():
            clock_read.set()
            second_done.wait(timeout=1)
        return value

    def run_first():
        racer["first"] = threading.get_ident()
        return first(engines[0])

    def run_second():
        assert clock_read.wait(timeout=15)
        try:
            return second(engines[1])
        finally:
            second_done.set()

    triage._now = now
    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            a, b = pool.submit(run_first), pool.submit(run_second)
            return a.result(timeout=60), b.result(timeout=60)
    finally:
        triage._now = real_now


@pytest.fixture
def raced(two_engines):
    eng = two_engines[0]
    create_project(eng, "proj-a", "A")
    cycle_id = open_triage(eng, "proj-a", "rev-1", "review", "Claude Code")["cycle_id"]
    record_findings(eng, cycle_id, [finding()])
    return two_engines, cycle_id


def test_a_verification_that_saw_a_decision_marks_it_decided_before(raced):
    """§2.4 step 4: the verification that finds a decision under the lock
    reports it under decided_before, and the export marks the card — the
    decision committed first, whenever the verification read the clock."""
    engines, cycle_id = raced
    verified, _ = _race(
        engines,
        lambda eng: verify_finding(eng, cycle_id, "K-1", "reproduced", "red", "Claude Code"),
        lambda eng: decide_findings(eng, cycle_id, {"K-1": {"dec": "fix", "opt": "a"}}, **OWNER))
    marked = _card(engines[0], cycle_id).get("decided_before", False)
    assert marked is bool(verified["decided_before"])


def test_a_decision_made_after_a_verification_is_not_marked_decided_before(raced):
    engines, cycle_id = raced
    _, verified = _race(
        engines,
        lambda eng: decide_findings(eng, cycle_id, {"K-1": {"dec": "fix", "opt": "a"}}, **OWNER),
        lambda eng: verify_finding(eng, cycle_id, "K-1", "reproduced", "red", "Claude Code"))
    marked = _card(engines[0], cycle_id).get("decided_before", False)
    assert marked is bool(verified["decided_before"])
