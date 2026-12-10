"""Triage lanes — the derived values of a cycle (contract §2.2, §2.5, §4.1-§4.4).

dct/workflows/triage_derive.py is pure: plain dicts in, plain dicts out, so
one read snapshot of the cycle feeds the export, the page build, the digest
and the checks made under the cycle lock. The expectations below come from
the contract's rule text and its example E1, not from the code.
"""

from __future__ import annotations

import copy

import pytest

from dct.workflows import rubric
from dct.workflows.triage_derive import (
    LANE_ORDER,
    acting_dependencies,
    derive,
    moot_cycle,
    triage_digest,
)

COORD = {"id": 1, "label": "Claude Code", "role": "coordinator", "withdrawn": False}
A = {"id": 2, "label": "Codex (a)", "role": "counter", "withdrawn": False}
B = {"id": 3, "label": "Codex (b)", "role": "counter", "withdrawn": False}


def finding(seq=1, cls="fix", rec_opt="a", ftype="correctness", conflict=False):
    return {"seq": seq, "type": ftype, "conflict": conflict, "cls": cls, "rec_opt": rec_opt}


def prop(participant, decision, opt=None, seq=1, stale=False, row_id=None, note=None):
    return {"seq": seq, "participant_id": participant["id"], "decision": decision,
            "opt": opt, "stale": stale, "id": row_id, "note": note}


def one(findings, participants, proposals, seq=1):
    return derive(findings, participants, proposals)["findings"][seq]


def positions(result):
    return [(p["dec"], p["opt"], p["by"], p["coordinator"]) for p in result["positions"]]


# ── §2.2 the coordinator's baseline ─────────────────────────────────────────


@pytest.mark.parametrize(("cls", "rec_opt", "expected"), [
    ("fix", "a", ("fix", "a")),
    ("quick", "b", ("fix", "b")),
    ("verify", "a", ("verify", "a")),
    ("backlog", None, ("backlog", None)),
    ("reject", None, ("reject", None)),
    ("note", "a", ("note", "a")),
    ("decide", "b", ("fix", "b")),
    ("decide", None, ("discuss", None)),
    ("decide", "", ("discuss", None)),
    ("fix", "", ("fix", None)),
])
def test_baseline_position_maps_every_class(cls, rec_opt, expected):
    assert rubric.baseline_position(cls, rec_opt) == expected


def test_baseline_position_covers_every_rubric_class():
    for cls in rubric.CLASS_ORDER:
        dec, _ = rubric.baseline_position(cls, None)
        assert dec in rubric.DECISIONS


@pytest.mark.parametrize("cls", ["", None, "Fix", "discuss"])
def test_baseline_position_refuses_an_unknown_class(cls):
    with pytest.raises(ValueError, match="class"):
        rubric.baseline_position(cls, "a")


# ── §4.1 voices, positions, completeness ────────────────────────────────────


def test_no_counter_voice_means_no_lanes_and_nothing_complete():
    out = derive([finding()], [COORD], [])
    assert out["lanes"] is False
    f = out["findings"][1]
    assert f["baseline"] == {"dec": "fix", "opt": "a"}
    assert positions(f) == [("fix", "a", ["Claude Code"], True)]
    assert (f["complete"], f["agreed"], f["lane"]) == (False, False, None)


def test_a_counter_voice_without_any_proposal_still_turns_lanes_on():
    out = derive([finding()], [COORD, A], [])
    assert out["lanes"] is True
    assert out["findings"][1]["lane"] == "incomplete"


def test_withdrawn_counters_are_not_voices():
    withdrawn = {**A, "withdrawn": True}
    out = derive([finding()], [COORD, withdrawn], [prop(withdrawn, "reject")])
    assert out["lanes"] is False
    f = out["findings"][1]
    assert positions(f) == [("fix", "a", ["Claude Code"], True)]
    assert f["complete"] is False


def test_a_withdrawn_counter_does_not_block_completeness_of_the_others():
    withdrawn = {**B, "withdrawn": True}
    f = one([finding()], [COORD, A, withdrawn], [prop(A, "fix", "a")])
    assert (f["complete"], f["agreed"], f["lane"]) == (True, True, "agreed_fix")


def test_agreement_with_the_baseline_is_one_position_held_by_both_voices():
    f = one([finding()], [COORD, A], [prop(A, "fix", "a")])
    assert positions(f) == [("fix", "a", ["Claude Code", "Codex (a)"], True)]
    assert (f["complete"], f["agreed"]) == (True, True)


def test_a_different_variant_is_a_second_position_and_not_agreed():
    f = one([finding()], [COORD, A], [prop(A, "fix", "b")])
    assert positions(f) == [("fix", "a", ["Claude Code"], True),
                            ("fix", "b", ["Codex (a)"], False)]
    assert (f["complete"], f["agreed"]) == (True, False)


def test_empty_option_and_none_are_the_same_variant():
    f = one([finding(cls="backlog", rec_opt=None)], [COORD, A], [prop(A, "backlog", "")])
    assert positions(f) == [("backlog", None, ["Claude Code", "Codex (a)"], True)]
    assert f["agreed"] is True


def test_positions_list_the_coordinator_first_then_voices_by_participant_id():
    c = {**A, "id": 9, "label": "Gemini"}
    f = one([finding()], [c, B, COORD, A],
            [prop(c, "reject"), prop(B, "reject"), prop(A, "verify", "a")])
    assert positions(f) == [("fix", "a", ["Claude Code"], True),
                            ("verify", "a", ["Codex (a)"], False),
                            ("reject", None, ["Codex (b)", "Gemini"], False)]


def test_each_position_names_the_rows_notes_and_baseline_holding_it():
    """§4: the one implementation of the voices also says who holds each
    position — the current rows (with their notes) and the coordinator's
    baseline when the coordinator holds it without a row of its own — so an
    accepted line and a bulk acceptance never count the voices again."""
    c = {**A, "id": 9, "label": "Gemini"}
    f = one([finding()], [COORD, A, B, c],
            [prop(A, "fix", "a", row_id=11, note="agreed"), prop(B, "verify", row_id=12),
             prop(c, "fix", "a", row_id=13), prop(COORD, "verify", stale=True, row_id=10)])
    assert [p["holders"] for p in f["positions"]] == [
        {"proposals": [11, 13], "baseline": {"dec": "fix", "opt": "a"},
         "notes": [("Codex (a)", "agreed"), ("Gemini", None)]},
        {"proposals": [12], "baseline": None, "notes": [("Codex (b)", None)]},
    ]
    revised = one([finding()], [COORD, A], [prop(COORD, "backlog", row_id=20, note="later"),
                                            prop(A, "backlog", row_id=21)])
    assert [p["holders"] for p in revised["positions"]] == [
        {"proposals": [20, 21], "baseline": None,
         "notes": [("Claude Code", "later"), ("Codex (a)", None)]}]


def test_a_coordinator_revision_replaces_its_baseline():
    f = one([finding()], [COORD, A], [prop(COORD, "backlog"), prop(A, "backlog")])
    assert f["baseline"] == {"dec": "fix", "opt": "a"}
    assert positions(f) == [("backlog", None, ["Claude Code", "Codex (a)"], True)]
    assert f["agreed"] is True


def test_a_stale_coordinator_revision_falls_back_to_the_baseline():
    f = one([finding()], [COORD, A],
            [prop(COORD, "backlog", stale=True), prop(A, "backlog")])
    assert positions(f) == [("fix", "a", ["Claude Code"], True),
                            ("backlog", None, ["Codex (a)"], False)]
    assert f["agreed"] is False


def test_a_stale_counter_row_is_no_position():
    f = one([finding()], [COORD, A], [prop(A, "fix", "a", stale=True)])
    assert positions(f) == [("fix", "a", ["Claude Code"], True)]
    assert (f["complete"], f["agreed"], f["lane"]) == (False, False, "incomplete")


def test_proposals_on_other_findings_do_not_count():
    f = one([finding(1), finding(2)], [COORD, A], [prop(A, "fix", "a", seq=2)])
    assert f["complete"] is False


def test_proposals_of_unknown_findings_and_participants_are_ignored():
    stranger = {**A, "id": 77}
    out = derive([finding()], [COORD, A],
                 [prop(A, "fix", "a"), prop(A, "reject", seq=99), prop(stranger, "reject")])
    assert out["findings"][1]["agreed"] is True
    assert set(out["findings"]) == {1}


def test_two_current_rows_of_one_voice_on_one_finding_are_refused():
    with pytest.raises(ValueError, match="current"):
        derive([finding()], [COORD, A], [prop(A, "fix", "a"), prop(A, "reject")])


@pytest.mark.parametrize("participants", [
    [A],
    [COORD, {**COORD, "id": 5, "label": "other"}],
])
def test_a_cycle_needs_exactly_one_coordinator(participants):
    with pytest.raises(ValueError, match="coordinator"):
        derive([finding()], participants, [])


def test_no_findings_derive_nothing():
    assert derive([], [COORD, A], []) == {"lanes": True, "findings": {}}


def test_derive_does_not_mutate_its_inputs():
    args = ([finding()], [COORD, A], [prop(A, "fix", "b")])
    before = copy.deepcopy(args)
    derive(*args)
    assert args == before


# ── §4.2 lanes, first match ──────────────────────────────────────────────────


@pytest.mark.parametrize(("name", "f", "props", "lane", "agreed"), [
    # rule 1: key findings (spec-gap, conflict, class decide)
    ("spec-gap, same variant and decision", finding(cls="decide", ftype="spec-gap", rec_opt="a"),
     [prop(A, "fix", "a"), prop(B, "fix", "a")], "key_agreed", True),
    ("conflict, variants differ", finding(cls="decide", conflict=True, rec_opt="a"),
     [prop(A, "fix", "b"), prop(B, "fix", "a")], "key", False),
    ("decide by override, same variant", finding(cls="decide", rec_opt="b"),
     [prop(A, "fix", "b"), prop(B, "fix", "b")], "key_agreed", True),
    ("spec-gap overridden to backlog, no conflict",
     finding(cls="backlog", ftype="spec-gap", rec_opt=None),
     [prop(A, "backlog"), prop(B, "backlog")], "key", True),
    ("conflict overridden to fix", finding(cls="fix", conflict=True, rec_opt="a"),
     [prop(A, "fix", "a"), prop(B, "fix", "a")], "key_agreed", True),
    ("key, shared variant but different decisions",
     finding(cls="decide", ftype="spec-gap", rec_opt="a"),
     [prop(A, "verify", "a"), prop(B, "fix", "a")], "key_agreed", False),
    ("key without a recommended variant, all discuss", finding(cls="decide", ftype="spec-gap",
                                                              rec_opt=None),
     [prop(A, "discuss"), prop(B, "discuss")], "key", True),
    ("key, same variant but one voice missing", finding(cls="decide", ftype="spec-gap"),
     [prop(A, "fix", "a")], "key", False),
    ("key, same variant but one row stale", finding(cls="decide", ftype="spec-gap"),
     [prop(A, "fix", "a"), prop(B, "fix", "a", stale=True)], "key", False),
    # rule 2: more than one position
    ("dispute on the decision", finding(cls="fix"),
     [prop(A, "fix", "a"), prop(B, "backlog", "a")], "dispute", False),
    ("dispute while incomplete", finding(cls="fix"),
     [prop(A, "reject")], "dispute", False),
    # rule 3: not complete
    ("incomplete, one counter silent", finding(cls="fix"),
     [prop(A, "fix", "a")], "incomplete", False),
    ("incomplete, nobody answered", finding(cls="note", rec_opt=None),
     [], "incomplete", False),
    # rule 4: one fix position
    ("agreed fix", finding(cls="quick"),
     [prop(A, "fix", "a"), prop(B, "fix", "a")], "agreed_fix", True),
    # rule 5: one other position
    ("agreed backlog", finding(cls="backlog", rec_opt=None),
     [prop(A, "backlog"), prop(B, "backlog")], "agreed_other", True),
    ("agreed verify", finding(cls="verify"),
     [prop(A, "verify", "a"), prop(B, "verify", "a")], "agreed_other", True),
])
def test_lane_first_match(name, f, props, lane, agreed):
    out = one([f], [COORD, A, B], props)
    assert (out["lane"], out["agreed"]) == (lane, agreed), name


def test_every_lane_is_in_the_display_order():
    assert LANE_ORDER == ("key", "dispute", "key_agreed", "agreed_other", "agreed_fix",
                          "incomplete")


def test_agreed_holds_only_for_a_complete_single_position():
    # property over a grid of answers: agreed ⇔ complete ∧ one position
    answers = [None, ("fix", "a"), ("fix", "b"), ("backlog", None), ("fix", "a", True)]
    for a in answers:
        for b in answers:
            props = []
            for who, ans in ((A, a), (B, b)):
                if ans is not None:
                    props.append(prop(who, ans[0], ans[1], stale=len(ans) > 2))
            f = one([finding()], [COORD, A, B], props)
            assert f["agreed"] == (f["complete"] and len(f["positions"]) == 1), (a, b)
            assert f["lane"] in LANE_ORDER


# ── §10 E1, step by step ────────────────────────────────────────────────────


def test_e1_incomplete_agreement_of_three_voices():
    k1, k2 = finding(1, cls="fix", rec_opt="a"), finding(2, cls="backlog", rec_opt=None)
    voices = [COORD, A, B]

    a_agrees_b_elsewhere = [prop(A, "fix", "a", seq=1), prop(B, "backlog", seq=2)]
    f = one([k1, k2], voices, a_agrees_b_elsewhere)
    assert len(f["positions"]) == 1
    assert (f["complete"], f["agreed"], f["lane"]) == (False, False, "incomplete")

    both_agree = [*a_agrees_b_elsewhere, prop(B, "fix", "a", seq=1)]
    f = one([k1, k2], voices, both_agree)
    assert (f["complete"], f["agreed"], f["lane"]) == (True, True, "agreed_fix")

    rows = [{**r, "stale": r["seq"] == 1} for r in both_agree]
    f = one([k1, k2], voices, rows)
    assert (f["complete"], f["agreed"], f["lane"]) == (False, False, "incomplete")
    assert one([k1, k2], voices, rows, seq=2)["agreed"] is False  # A still silent on K-2


# ── §2.5 acyclicity ─────────────────────────────────────────────────────────


def dep(dep_id, first, then, opt="a", effect="moot"):
    return {"id": dep_id, "first": first, "opt": opt, "then": then, "effect": effect}


def test_no_dependencies_have_no_loop():
    assert moot_cycle([]) is None


def test_a_chain_and_a_diamond_have_no_loop():
    assert moot_cycle([dep(1, 1, 2), dep(2, 2, 3), dep(3, 1, 3)]) is None


def test_a_loop_is_named_from_its_smallest_finding():
    assert moot_cycle([dep(1, 3, 1), dep(2, 1, 2), dep(3, 2, 3)]) == [1, 2, 3]


def test_a_self_loop_is_a_loop():
    assert moot_cycle([dep(1, 4, 4)]) == [4]


def test_a_loop_through_different_trigger_variants_is_still_a_loop():
    assert moot_cycle([dep(1, 1, 2, opt="a"), dep(2, 2, 1, opt="b")]) == [1, 2]


def test_info_edges_never_close_a_loop():
    assert moot_cycle([dep(1, 1, 2), dep(2, 2, 1, effect="info")]) is None


def test_the_loop_found_is_a_real_loop_of_the_graph():
    deps = [dep(1, 1, 2), dep(2, 2, 3), dep(3, 3, 4), dep(4, 4, 2), dep(5, 5, 1)]
    loop = moot_cycle(deps)
    edges = {(d["first"], d["then"]) for d in deps}
    assert loop is not None
    assert all((loop[i], loop[(i + 1) % len(loop)]) in edges for i in range(len(loop)))


# ── §4.3 dependencies that act ──────────────────────────────────────────────


def acting(deps, state):
    return {then: [d["id"] for d in ds] for then, ds in acting_dependencies(deps, state).items()}


@pytest.mark.parametrize(("first_state", "acts"), [
    ({"opt": "a", "decision": None}, True),
    ({"opt": "a", "decision": "fix"}, True),
    ({"opt": "a", "decision": "verify"}, True),
    ({"opt": "a", "decision": "reject"}, False),
    ({"opt": "a", "decision": "backlog"}, False),
    ({"opt": "a", "decision": "note"}, False),
    ({"opt": "a", "decision": "discuss"}, False),
    ({"opt": "b", "decision": None}, False),
    ({"opt": None, "decision": "fix"}, False),
    ({"opt": "", "decision": None}, False),
])
def test_an_edge_acts_on_the_trigger_variant_and_an_open_or_fix_or_verify_source(
        first_state, acts):
    assert acting([dep(10, 1, 2)], {1: first_state}) == ({2: [10]} if acts else {})


@pytest.mark.parametrize("trigger", ["", None])
def test_an_edge_without_a_trigger_variant_never_acts(trigger):
    assert acting([dep(10, 1, 2, opt=trigger)], {1: {"opt": None, "decision": None}}) == {}


def test_an_unknown_source_state_does_not_act():
    assert acting([dep(10, 1, 2)], {}) == {}


def test_info_edges_never_act():
    assert acting([dep(10, 1, 2, effect="info")], {1: {"opt": "a", "decision": None}}) == {}


def test_several_sources_act_on_one_dependent():
    deps = [dep(10, 1, 3), dep(11, 2, 3, opt="b"), dep(12, 4, 3)]
    state = {1: {"opt": "a", "decision": None}, 2: {"opt": "b", "decision": "fix"},
             4: {"opt": "b", "decision": None}}
    assert acting(deps, state) == {3: [10, 11]}


def test_a_chain_stops_at_the_automatically_noted_dependent():
    # A -> B -> C: B is noted by A, so B's own edge to C does not act
    deps = [dep(20, 2, 3), dep(10, 1, 2)]
    state = {1: {"opt": "a", "decision": None}, 2: {"opt": "a", "decision": None}}
    assert acting(deps, state) == {2: [10]}


def test_a_chain_acts_further_down_when_its_head_does_not():
    deps = [dep(10, 1, 2), dep(20, 2, 3)]
    state = {1: {"opt": "b", "decision": None}, 2: {"opt": "a", "decision": None}}
    assert acting(deps, state) == {3: [20]}


def test_a_rejected_source_does_not_act_and_its_dependent_keeps_acting_on():
    deps = [dep(10, 1, 2), dep(20, 2, 3)]
    state = {1: {"opt": "a", "decision": "reject"}, 2: {"opt": "a", "decision": "fix"}}
    assert acting(deps, state) == {3: [20]}


def test_a_dependent_decided_by_hand_is_not_noted_and_its_edges_still_act():
    # §6.1: an automatic note never replaces an owner's answer
    deps = [dep(10, 1, 2), dep(20, 2, 3)]
    state = {1: {"opt": "a", "decision": None}, 2: {"opt": "a", "decision": "fix"}}
    assert acting(deps, state) == {2: [10], 3: [20]}


def test_a_loop_is_refused_naming_it():
    deps = [dep(10, 1, 2), dep(20, 2, 1)]
    with pytest.raises(ValueError, match="K-1 → K-2"):
        acting_dependencies(deps, {1: {"opt": "a", "decision": None}})


# ── §4.4 digest ─────────────────────────────────────────────────────────────


def export_parts():
    cards = [{"id": "K-1", "title": "Lost write", "S": 2, "O": 2, "E": 2, "K": "S",
              "origin": "diff", "type": "correctness", "fp": "x violated at y by z",
              "opts": [{"k": "a", "rec": True, "root": True, "t": "fix it", "why": "cause"}],
              "lane": "agreed_fix", "agreed": True,
              "positions": [{"dec": "fix", "opt": "a", "by": ["Claude Code", "Codex"],
                             "coordinator": True}],
              "orig": {"S": 3},
              "verified": [{"result": "reproduced", "text": "red test", "evidence": "t.py",
                            "by": "Claude Code", "date": "2026-12-09",
                            "changed": {"S": {"from": 3, "to": 2}},
                            "reason": "only staff reach it"}],
              "baseline": {"dec": "fix", "opt": "a"},
              "diff": {"text": "the variant", "by": "Claude Code"}, "exchange": "agreed",
              "same_fix": "as K-2", "spot": True}]
    participants = [{"id": 1, "label": "Claude Code", "role": "coordinator", "withdrawn": False},
                    {"id": 2, "label": "Codex", "role": "counter", "withdrawn": False}]
    proposals = {"K-1": [{"by": "Claude Code", "role": "coordinator",
                          "baseline": {"dec": "fix", "opt": "a"}},
                         {"by": "Codex", "role": "counter", "dec": "fix", "opt": "a",
                          "note": "agree", "rev": 1, "stale": False,
                          "was": {"dec": None, "opt": None}, "reason": None}]}
    dependencies = [{"first": "K-1", "opt": "a", "then": "K-2", "effect": "moot",
                     "why": "first", "text": "noted"}]
    return cards, participants, proposals, dependencies


def digest_of(parts, cycle_id=7):
    return triage_digest(cycle_id, *parts)


def test_digest_is_a_sha256_hex():
    d = digest_of(export_parts())
    assert len(d) == 64 and all(ch in "0123456789abcdef" for ch in d)


def test_digest_does_not_depend_on_key_order():
    cards, participants, proposals, dependencies = export_parts()
    shuffled = (
        [dict(reversed(list(c.items()))) for c in cards],
        [dict(reversed(list(p.items()))) for p in participants],
        {k: [dict(reversed(list(e.items()))) for e in v] for k, v in proposals.items()},
        [dict(reversed(list(d.items()))) for d in dependencies],
    )
    assert digest_of(shuffled) == digest_of((cards, participants, proposals, dependencies))


def test_digest_ignores_decided_before():
    parts = export_parts()
    marked = copy.deepcopy(parts)
    marked[0][0]["decided_before"] = True
    assert digest_of(marked) == digest_of(parts)


def test_digest_does_not_mutate_its_inputs():
    parts = export_parts()
    parts[0][0]["decided_before"] = True
    before = copy.deepcopy(parts)
    digest_of(parts)
    assert parts == before


def _leaf_paths(value, path=()):
    if isinstance(value, dict):
        for k, v in value.items():
            yield from _leaf_paths(v, (*path, k))
    elif isinstance(value, list):
        for i, v in enumerate(value):
            yield from _leaf_paths(v, (*path, i))
    else:
        yield path


def _changed(value):
    if isinstance(value, bool):
        return not value
    if isinstance(value, int):
        return value + 1
    if value is None:
        return "set"
    return f"{value}!"


def test_digest_changes_with_every_exported_field():
    parts = export_parts()
    base = digest_of(parts)
    for part_index in range(4):
        for path in _leaf_paths(parts[part_index]):
            changed = copy.deepcopy(parts)
            target = changed[part_index]
            for step in path[:-1]:
                target = target[step]
            target[path[-1]] = _changed(target[path[-1]])
            assert digest_of(changed) != base, (part_index, path)


def test_digest_changes_with_the_cycle_and_with_an_added_or_removed_entry():
    parts = export_parts()
    base = digest_of(parts)
    assert digest_of(parts, cycle_id=8) != base
    no_proposals = (parts[0], parts[1], None, parts[3])
    assert digest_of(no_proposals) != base
    fewer_deps = (parts[0], parts[1], parts[2], [])
    assert digest_of(fewer_deps) != base
    extra_key = copy.deepcopy(parts)
    extra_key[0][0]["prev"] = {"cycle": "rev-1", "id": "K-4", "dec": "fix", "opt": "a"}
    assert digest_of(extra_key) != base


def test_digest_keeps_non_ascii_text_apart():
    parts = export_parts()
    other = copy.deepcopy(parts)
    other[0][0]["title"] = "Zażółć"
    again = copy.deepcopy(parts)
    again[0][0]["title"] = "Zażółć"
    assert digest_of(other) == digest_of(again) != digest_of(parts)
