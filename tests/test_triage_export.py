"""#909 — the triage export speaks the triage page template's language.

The page template (the owner's private triage-artifact.html, not in this
repo) documents its constants in comments; the field lists below are copied
from those comments and FROZEN here. The export must produce exactly these
names — a renamed or missing key makes the page render an empty chip or drop
a card silently, which no Python-side test of the ledger would notice.

Bidirectional: what the export produces must also be what record_findings
accepts (a card re-recorded into a fresh cycle exports identically), so the
producer and the consumer of the shape cannot drift apart.
"""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime, timedelta

import pytest
import sqlalchemy as sa
from test_triage_migration import T0, _downgrade_to_v170, _seed_v170

from dct.core.projects import create_project
from dct.db import (
    create_tables,
    finding_proposals,
    findings,
    triage_cycles,
    triage_participants,
)
from dct.workflows.triage import (
    DERIVED_CARD_KEYS,
    accepted_basis_ref,
    annotate_findings,
    close_triage,
    decide_findings,
    export_triage,
    finding_history,
    open_triage,
    record_findings,
    set_dependencies,
    suggest_findings,
    verify_finding,
    withdraw_participant,
)
from dct.workflows.triage_derive import triage_digest

# ── frozen from the template comments ────────────────────────────────────────
# CARDS: "One entry per K-n. Fields per rubric §1: S, O, E, K, origin, type, fp
# ..." + the example card's keys (id, title, area, src, ctx, opts).
CARD_REQUIRED = {"id", "title", "area", "src", "S", "O", "E", "K", "origin", "type",
                 "fp", "ctx", "opts"}
# "Optional §4 flags: conflict (rule 1), violation:false (rule 3), dispute
# (rule 4), openDesign (rule 7). Coordinator override: cls + clsWhy".
CARD_OPTIONAL = {"conflict", "violation", "dispute", "openDesign", "cls", "clsWhy"}
# Not a template key: dct's own (#930 §2a) — the canonical reviewer tokens,
# exported only when recorded; the template ignores unknown keys.
CARD_DCT_EXTRA = {"reviewers"}
# Triage lanes §2.2: the coordinator's baseline position {dec, opt}, on every
# card whether or not the cycle has proposals; derived, so record_findings
# drops it on input.
CARD_BASELINE = {"baseline"}
# #992: the card's latest earlier occurrence in the project (same fingerprint),
# exported only when one exists; record_findings ignores it on input. Triage
# lanes §5: it carries the earlier decision's basis too.
PREV_KEYS = {"cycle", "id", "dec", "opt", "basis"}
# "opts: k = letter, rec = recommended variant, root = removes the cause" + t, why.
OPTION_KEYS = {"k", "rec", "root", "t", "why"}
# CLOSED: "{ date, source, rubric, notes: [...], answers: { 'K-1': { dec, opt, note } } }"
CLOSED_KEYS = {"date", "source", "rubric", "notes", "answers"}
ANSWER_KEYS = {"dec", "opt", "note"}
# Triage lanes §5: a closed answer carries its known decision basis.
ANSWER_DCT_EXTRA = {"basis"}
# SUGGESTED: "{ by, date, answers: { 'K-1': { dec, opt, note } } }"
SUGGESTED_KEYS = {"by", "date", "answers"}
# Not a template key: dct's own (#930 K-32) — the hash of the cards and
# proposals the page shows, which accept_suggestions(expected_digest=…) checks.
SUGGESTED_DCT_EXTRA = {"digest"}
DECISIONS = {"fix", "verify", "backlog", "reject", "note", "discuss"}


def card_input(**over):
    base = {
        "title": "Orders of other customers are readable",
        "fp": "owner filter violated at order detail by a foreign pk",
        "S": 3, "O": 2, "E": 2, "K": "S", "origin": "diff", "type": "security",
        "area": "shop/views.py:42 · shop/urls.py:7", "src": "codex",
        "ctx": ["First paragraph.", "Second paragraph — with ünïcode."],
        "opts": [
            {"k": "a", "t": "Filter by owner", "why": "removes the cause", "root": True, "rec": True},
            {"k": "b", "t": "Hide the URL", "why": "", "root": False, "rec": False},
        ],
    }
    base.update(over)
    return base


@pytest.fixture
def cycle(engine):
    create_project(engine, "proj-a", "A")
    return open_triage(engine, "proj-a", "rev-1", "review", "claude-code")["cycle_id"]


def test_a_plain_card_has_exactly_the_required_template_keys(engine, cycle):
    record_findings(engine, cycle, [card_input()])
    (card,) = export_triage(engine, cycle)["cards"]
    assert set(card) == CARD_REQUIRED | CARD_BASELINE
    assert all(set(o) == OPTION_KEYS for o in card["opts"])


def test_flags_and_override_use_only_the_template_optional_keys(engine, cycle):
    record_findings(engine, cycle, [card_input(
        flags={"conflict": True, "violation": False, "dispute": True, "openDesign": True},
        cls="backlog", clsWhy="owner already scheduled it",
    )])
    (card,) = export_triage(engine, cycle)["cards"]
    assert set(card) == CARD_REQUIRED | CARD_OPTIONAL | CARD_BASELINE
    assert card["violation"] is False and card["conflict"] is True
    assert (card["cls"], card["clsWhy"]) == ("backlog", "owner already scheduled it")


@pytest.mark.parametrize(("o_in", "o_out"), [(0, 0), ("3", 3), ("?", "?")])
def test_value_types_are_the_template_types(engine, cycle, o_in, o_out):
    """S / E numbers, O a number or '?', K a letter — classify() on the page
    compares numbers (`S >= 2`), so a string '2' would misclassify."""
    record_findings(engine, cycle, [card_input(O=o_in, S="2", E=1)])
    (card,) = export_triage(engine, cycle)["cards"]
    assert card["O"] == o_out and type(card["O"]) is type(o_out)
    assert card["S"] == 2 and isinstance(card["S"], int)
    assert card["E"] == 1 and isinstance(card["E"], int)
    assert card["K"] == "S"


def test_cards_follow_seq_and_carry_the_k_number(engine, cycle):
    record_findings(engine, cycle, [card_input(seq=3), card_input(fp="x", seq=1), card_input(fp="y")])
    assert [c["id"] for c in export_triage(engine, cycle)["cards"]] == ["K-1", "K-3", "K-4"]


def test_open_cycle_exports_null_closed_and_null_suggested(engine, cycle):
    record_findings(engine, cycle, [card_input()])
    out = export_triage(engine, cycle)
    assert out["closed"] is None and out["suggested"] is None


def test_closed_and_suggested_have_the_template_shape(engine, cycle):
    record_findings(engine, cycle, [card_input(), card_input(fp="two", opts=[])])
    suggest_findings(engine, cycle, "Codex", {"K-1": {"dec": "fix", "opt": "a", "note": "proposal"}})
    decide_findings(engine, cycle, {"K-1": {"dec": "fix", "opt": "a", "note": "Tak — (a), zrób."},
                                    "K-2": {"dec": "discuss"}},
                    decided_by="owner", decision_source="chat 2026-10-13")
    close_triage(engine, cycle, source="chat", notes=["Executed K-1.", "Nothing else approved."])
    out = export_triage(engine, cycle)

    closed = out["closed"]
    assert set(closed) == CLOSED_KEYS
    assert set(closed["answers"]) == {"K-1", "K-2"}
    assert all(set(a) == ANSWER_KEYS | ANSWER_DCT_EXTRA and a["dec"] in DECISIONS
               for a in closed["answers"].values())
    assert closed["answers"]["K-1"]["note"] == "Tak — (a), zrób."  # verbatim
    assert closed["answers"]["K-2"] == {"dec": "discuss", "opt": "", "note": "", "basis": "own"}
    sugg = out["suggested"]
    assert closed["notes"] == ["Executed K-1.", "Nothing else approved."]
    assert closed["rubric"] == 2 and len(closed["date"]) == 10

    assert set(sugg) == SUGGESTED_KEYS | SUGGESTED_DCT_EXTRA
    assert sugg["by"] == "Codex" and set(sugg["answers"]) == {"K-1"}
    assert set(sugg["answers"]["K-1"]) == ANSWER_KEYS | {"by"}
    assert sugg["answers"]["K-1"]["by"] == "Codex"


def test_each_suggested_answer_names_its_own_proposer(engine, cycle):
    """#945: the page names the proposer per card — with two agents the
    top-level `by` (the latest) is not the author of every proposal."""
    record_findings(engine, cycle, [card_input(), card_input(fp="two")])
    suggest_findings(engine, cycle, "Codex (gpt-5.5)", {"K-1": {"dec": "fix", "opt": "a", "note": "x"}})
    suggest_findings(engine, cycle, "Claude", {"K-2": {"dec": "note", "opt": "", "note": "y"}})
    sugg = export_triage(engine, cycle)["suggested"]
    assert sugg["by"] == "Claude"
    assert {k: a["by"] for k, a in sugg["answers"].items()} == {"K-1": "Codex (gpt-5.5)", "K-2": "Claude"}


def test_the_digest_names_exactly_the_cards_and_proposals_shown(engine, cycle):
    """K-32: SUGGESTED.digest is a sha256 hex, the same for two exports of an
    unchanged cycle and different after anything the owner would read
    changes — a revision by the SAME author, a new card, an edited option."""
    record_findings(engine, cycle, [card_input()])
    suggest_findings(engine, cycle, "Codex", {"K-1": {"dec": "fix", "opt": "a", "note": "v1"}})
    first = export_triage(engine, cycle)["suggested"]["digest"]
    assert len(first) == 64 and int(first, 16) >= 0
    assert export_triage(engine, cycle)["suggested"]["digest"] == first  # deterministic

    seen = {first}
    suggest_findings(engine, cycle, "Codex", {"K-1": {"dec": "fix", "opt": "a", "note": "v2"}})
    revised = export_triage(engine, cycle)["suggested"]["digest"]
    assert revised not in seen
    seen.add(revised)
    record_findings(engine, cycle, [card_input(fp="late", title="Late card")])
    assert export_triage(engine, cycle)["suggested"]["digest"] not in seen

    # Another cycle with the same cards and proposals is another page.
    other = open_triage(engine, "proj-a", "rev-2", "review", "claude-code")["cycle_id"]
    record_findings(engine, other, [card_input()])
    suggest_findings(engine, other, "Codex", {"K-1": {"dec": "fix", "opt": "a", "note": "v1"}})
    assert export_triage(engine, other)["suggested"]["digest"] != first


def test_the_whole_export_is_json_native(engine, cycle):
    record_findings(engine, cycle, [card_input()])
    suggest_findings(engine, cycle, "Codex", {"K-1": {"dec": "verify"}})
    out = export_triage(engine, cycle)
    assert json.loads(json.dumps(out)) == out  # no datetime / tuple / Decimal leaks


def _card_to_record_input(card: dict) -> dict:
    """The page's CARD shape → record_findings' input (the reviewer §2 shape):
    id carries the seq, the §4 flags travel in `flags`."""
    out = {k: v for k, v in card.items()
           if k not in ("id", "conflict", "violation", "dispute", "openDesign")}
    out["seq"] = int(card["id"].removeprefix("K-"))
    flags = {k: card[k] for k in ("conflict", "violation", "dispute", "openDesign") if k in card}
    if flags:
        out["flags"] = flags
    return out


def test_round_trip_export_rerecord_export_is_identical(engine, cycle):
    record_findings(engine, cycle, [
        card_input(),
        card_input(fp="fp 2", title="Two", O="?", type="spec-gap", ctx="single paragraph",
                   flags={"violation": False, "openDesign": True}),
        card_input(fp="fp 3", title="Three", cls="note", clsWhy="known", opts=[], area=None),
    ])
    first = export_triage(engine, cycle)["cards"]

    other = open_triage(engine, "proj-a", "rev-2", "re-run", "claude-code")["cycle_id"]
    record_findings(engine, other, [_card_to_record_input(c) for c in first])
    again = export_triage(engine, other)["cards"]
    assert [{k: v for k, v in c.items() if k != "prev"} for c in again] == first
    assert [c["prev"]["id"] for c in again] == ["K-1", "K-2", "K-3"]  # #992: rev-1's cards


def test_exported_cards_record_back_as_they_are(engine, cycle):
    """K-13: the CARD shape is an accepted input — no conversion step between
    the page and the ledger (id 'K-n' → seq, flags at the top level)."""
    record_findings(engine, cycle, [
        card_input(),
        card_input(fp="fp 2", title="Two", O="?", flags={"violation": False, "dispute": True}),
    ])
    first = export_triage(engine, cycle)["cards"]

    other = open_triage(engine, "proj-a", "rev-2", "re-run", "claude-code")["cycle_id"]
    record_findings(engine, other, first)
    again = export_triage(engine, other)["cards"]
    assert [{k: v for k, v in c.items() if k != "prev"} for c in again] == first
    assert all(c["prev"]["cycle"] == "rev-1" for c in again)  # #992: same fingerprints


def test_reviewer_tokens_ride_along_only_when_recorded_and_record_back(engine, cycle):
    """#930 §2a: a card gains `reviewers` (lowercased, recorded order) only
    when the finding has tokens — a plain card keeps exactly the template
    keys — and the exported card records back unchanged (K-13 round trip)."""
    record_findings(engine, cycle, [
        card_input(reviewers=["Codex", "panel:security"]),
        card_input(fp="fp 2", title="Two"),
    ])
    first = export_triage(engine, cycle)["cards"]
    assert set(first[0]) == CARD_REQUIRED | CARD_DCT_EXTRA | CARD_BASELINE
    assert first[0]["reviewers"] == ["codex", "panel:security"]
    assert set(first[1]) == CARD_REQUIRED | CARD_BASELINE

    other = open_triage(engine, "proj-a", "rev-2", "re-run", "claude-code")["cycle_id"]
    record_findings(engine, other, first)
    again = export_triage(engine, other)["cards"]
    assert [{k: v for k, v in c.items() if k != "prev"} for c in again] == first
    assert all(c["prev"]["cycle"] == "rev-1" for c in again)  # #992: same fingerprints


# ── #992: a card names its latest earlier occurrence ─────────────────────────


def _cycle_with(engine, code, *cards):
    cycle_id = open_triage(engine, "proj-a", code, "round", "me")["cycle_id"]
    record_findings(engine, cycle_id, list(cards))
    return cycle_id


def test_a_recurring_card_names_its_latest_earlier_round_and_its_decision(engine, cycle):
    record_findings(engine, cycle, [card_input()])
    decide_findings(engine, cycle, {"K-1": {"dec": "note"}}, decided_by="owner",
                    decision_source="chat")
    r2 = _cycle_with(engine, "rev-2", card_input(fp="new one", title="New"),
                     card_input(fp="  OWNER filter violated at order detail by a foreign pk.  "))
    decide_findings(engine, r2, {"K-2": {"dec": "discuss", "opt": "b"}}, decided_by="owner",
                    decision_source="chat")
    r3 = _cycle_with(engine, "rev-3", card_input(), card_input(fp="new one", title="New"),
                     card_input(fp="never seen", title="Fresh"))
    cards = export_triage(engine, r3)["cards"]
    # the latest earlier occurrence (rev-2, matched on the normalised fingerprint)
    assert cards[0]["prev"] == {"cycle": "rev-2", "id": "K-2", "dec": "discuss", "opt": "b",
                                "basis": "own"}
    assert cards[1]["prev"] == {"cycle": "rev-2", "id": "K-1", "dec": None, "opt": None,
                                "basis": None}
    assert "prev" not in cards[2]
    assert set(cards[0]["prev"]) == PREV_KEYS
    # an earlier round's cards never point forward
    assert "prev" not in export_triage(engine, cycle)["cards"][0]


def test_prev_ignores_other_projects_deleted_findings_and_later_rounds(engine, cycle):
    create_project(engine, "proj-b", "B")
    other = open_triage(engine, "proj-b", "rev-x", "b", "me")["cycle_id"]
    record_findings(engine, other, [card_input()])
    record_findings(engine, cycle, [card_input()])
    later = _cycle_with(engine, "rev-2", card_input())
    assert "prev" not in export_triage(engine, cycle)["cards"][0]  # rev-2 is later
    assert export_triage(engine, later)["cards"][0]["prev"]["cycle"] == "rev-1"  # not proj-b
    import sqlalchemy as sa

    from dct.db import findings
    with engine.begin() as conn:
        conn.execute(findings.update().where(findings.c.cycle_id == cycle)
                     .values(deleted_at=sa.func.current_timestamp()))
    assert "prev" not in export_triage(engine, later)["cards"][0]


def test_an_earlier_rounds_decision_never_changes_the_proposal_digest(engine, cycle):
    """accept_suggestions binds to the digest of the page the owner saw; a
    decision recorded meanwhile in an EARLIER cycle changes `prev` on the page
    but must not invalidate that acceptance."""
    record_findings(engine, cycle, [card_input()])
    r2 = _cycle_with(engine, "rev-2", card_input())
    suggest_findings(engine, r2, "Codex", {"K-1": {"dec": "fix", "opt": "a"}})
    before = export_triage(engine, r2)
    decide_findings(engine, cycle, {"K-1": {"dec": "backlog"}}, decided_by="owner",
                    decision_source="chat")
    after = export_triage(engine, r2)
    assert before["cards"][0]["prev"]["dec"] is None and after["cards"][0]["prev"]["dec"] == "backlog"
    assert before["digest"] == after["digest"] == after["suggested"]["digest"]


def test_the_export_finds_every_prev_in_one_query(engine, cycle):
    record_findings(engine, cycle, [card_input(fp=f"fp {i}", title=f"T{i}") for i in range(6)])
    r2 = _cycle_with(engine, "rev-2", *[card_input(fp=f"fp {i}", title=f"T{i}") for i in range(6)])
    import sqlalchemy as sa

    seen: list[str] = []

    def record(conn, cursor, statement, *rest):
        seen.append(statement)

    sa.event.listen(engine, "before_cursor_execute", record)
    try:
        export_triage(engine, r2)
    finally:
        sa.event.remove(engine, "before_cursor_execute", record)
    lookups = [s for s in seen if re.search(r"fingerprint_norm IN \(", s)]
    assert len(lookups) == 1, seen  # one lookup for all six cards, never one per card


# ── triage lanes §5: the version 2 export ────────────────────────────────────

TOP_LEVEL = {"version", "cycle", "cards", "participants", "proposals", "dependencies",
             "decided", "closed", "suggested", "digest"}
OWNER = {"decided_by": "owner", "decision_source": "owner chat 2026-12-09"}


def _two_cards(engine, cycle):
    """K-1 (class fix, recommended a) and K-2 (no options, class fix)."""
    record_findings(engine, cycle, [card_input(), card_input(fp="two", title="Two", opts=[])])


def _card_of(export, key):
    return next(c for c in export["cards"] if c["id"] == key)


def _digest_of(export):
    return triage_digest(export["cycle"]["id"], export["cards"], export["participants"],
                         export["proposals"], export["dependencies"])


def test_a_cycle_without_counter_voices_exports_version_2_without_lanes(engine, cycle):
    _two_cards(engine, cycle)
    out = export_triage(engine, cycle)
    assert set(out) == TOP_LEVEL and out["version"] == 2
    assert out["participants"] == [{"id": out["participants"][0]["id"], "label": "claude-code",
                                    "role": "coordinator", "withdrawn": False}]
    assert (out["proposals"], out["dependencies"], out["decided"]) == (None, [], None)
    assert out["cycle"]["lanes"] is False
    assert all(set(DERIVED_CARD_KEYS) & set(c) == CARD_BASELINE for c in out["cards"])
    assert out["digest"] == _digest_of(out)


@pytest.mark.parametrize(("over", "baseline"), [
    ({}, {"dec": "fix", "opt": "a"}),
    ({"cls": "decide", "clsWhy": "the owner's call"}, {"dec": "fix", "opt": "a"}),
    ({"cls": "decide", "clsWhy": "the owner's call", "opts": []}, {"dec": "discuss", "opt": None}),
    ({"cls": "backlog", "clsWhy": "later"}, {"dec": "backlog", "opt": "a"}),
])
def test_every_card_carries_the_coordinators_baseline_without_proposals(engine, cycle, over,
                                                                        baseline):
    """§2.2: the baseline is defined once, in the core, and exported — also
    for a cycle nobody proposed in, so the page never derives it from the
    class (a decide card with a recommended variant is fix of it)."""
    record_findings(engine, cycle, [card_input(**over)])
    out = export_triage(engine, cycle)
    assert out["proposals"] is None
    assert out["cards"][0]["baseline"] == baseline


def test_the_cards_baseline_is_the_one_in_the_coordinators_proposal_entry(engine, cycle):
    _two_cards(engine, cycle)
    suggest_findings(engine, cycle, "Codex", {"K-1": {"dec": "verify"}})
    out = export_triage(engine, cycle)
    for card in out["cards"]:
        assert card["baseline"] == out["proposals"][card["id"]][0]["baseline"]


def test_proposals_list_the_coordinators_baseline_first_then_counters_by_id(engine, cycle):
    _two_cards(engine, cycle)
    suggest_findings(engine, cycle, "Gemini", {"K-1": {"dec": "verify", "note": "run it"}})
    suggest_findings(engine, cycle, "Codex", {"K-1": {"dec": "fix", "opt": "b"}})
    out = export_triage(engine, cycle)
    coordinator, gemini, codex = out["proposals"]["K-1"]
    assert coordinator == {"by": "claude-code", "role": "coordinator",
                           "baseline": {"dec": "fix", "opt": "a"}}
    assert gemini == {"by": "Gemini", "role": "counter", "dec": "verify", "opt": None,
                      "note": "run it", "rev": 1, "stale": False,
                      "was": {"dec": None, "opt": None}, "reason": None}
    assert codex["by"] == "Codex"
    # a card nobody proposed on still carries the coordinator's baseline
    assert out["proposals"]["K-2"] == [{"by": "claude-code", "role": "coordinator",
                                        "baseline": {"dec": "fix", "opt": None}}]
    assert [p["label"] for p in out["participants"]] == ["claude-code", "Gemini", "Codex"]
    assert out["cycle"]["lanes"] is True
    assert _card_of(out, "K-1")["positions"] == [
        {"dec": "fix", "opt": "a", "by": ["claude-code"], "coordinator": True},
        {"dec": "verify", "opt": None, "by": ["Gemini"], "coordinator": False},
        {"dec": "fix", "opt": "b", "by": ["Codex"], "coordinator": False},
    ]


def test_the_coordinators_revision_rides_next_to_its_baseline(engine, cycle):
    _two_cards(engine, cycle)
    suggest_findings(engine, cycle, "claude-code", {"K-1": {"dec": "fix", "opt": "b",
                                                            "reason": "agreed with Codex"}},
                     role="coordinator")
    [entry] = export_triage(engine, cycle)["proposals"]["K-1"]
    assert entry["baseline"] == {"dec": "fix", "opt": "a"}
    assert (entry["dec"], entry["opt"], entry["was"], entry["reason"]) == (
        "fix", "b", {"dec": "fix", "opt": "a"}, "agreed with Codex")


def test_e1_agreement_needs_every_voice_and_ends_with_a_verification(engine, cycle):
    """Contract §10 E1: coordinator baseline fix (a); A proposes fix (a) on
    K-1; B has proposals on other findings only."""
    _two_cards(engine, cycle)
    suggest_findings(engine, cycle, "A", {"K-1": {"dec": "fix", "opt": "a"}})
    suggest_findings(engine, cycle, "B", {"K-2": {"dec": "backlog"}})
    k1 = _card_of(export_triage(engine, cycle), "K-1")
    assert k1["positions"] == [{"dec": "fix", "opt": "a", "by": ["claude-code", "A"],
                                "coordinator": True}]
    assert (k1["lane"], "agreed" in k1) == ("incomplete", False)

    suggest_findings(engine, cycle, "B", {"K-1": {"dec": "fix", "opt": "a"}})
    k1 = _card_of(export_triage(engine, cycle), "K-1")
    assert (k1["lane"], k1["agreed"]) == ("agreed_fix", True)

    verify_finding(engine, cycle, "K-1", "reproduced", "red test", "claude-code")
    out = export_triage(engine, cycle)
    k1 = _card_of(out, "K-1")
    assert [e.get("stale") for e in out["proposals"]["K-1"][1:]] == [True, True]
    assert (k1["lane"], "agreed" in k1) == ("incomplete", False)


def test_an_open_cycle_exports_its_recorded_decisions_and_a_closed_one_does_not(engine, cycle):
    _two_cards(engine, cycle)
    decide_findings(engine, cycle, {"K-1": {"dec": "fix", "opt": "a"}}, **OWNER)
    assert export_triage(engine, cycle)["decided"] == {
        "K-1": {"dec": "fix", "opt": "a", "basis": "own"}}
    decide_findings(engine, cycle, {"K-2": {"dec": "discuss"}}, **OWNER)
    close_triage(engine, cycle, source="chat")
    out = export_triage(engine, cycle)
    assert out["decided"] is None and set(out["closed"]["answers"]) == {"K-1", "K-2"}


def test_the_digest_ignores_decisions_and_follows_everything_the_page_shows(engine, cycle):
    _two_cards(engine, cycle)
    seen = [export_triage(engine, cycle)["digest"]]
    decide_findings(engine, cycle, {"K-1": {"dec": "fix", "opt": "a"}}, **OWNER)
    assert export_triage(engine, cycle)["digest"] == seen[0]
    for change in (
        lambda: suggest_findings(engine, cycle, "Codex", {"K-1": {"dec": "fix", "opt": "a"}}),
        lambda: suggest_findings(engine, cycle, "Codex", {"K-1": {"dec": "fix", "opt": "a",
                                                                  "note": "same, explained"}}),
        lambda: verify_finding(engine, cycle, "K-2", "reproduced", "red", "claude-code"),
        lambda: annotate_findings(engine, cycle, {"K-1": {"exchange": "Codex agreed"}},
                                  "claude-code"),
        lambda: set_dependencies(engine, cycle, [{"first": "K-1", "opt": "a", "then": ["K-2"],
                                                  "effect": "info", "why": "w", "text": "t"}],
                                 "claude-code"),
        lambda: withdraw_participant(engine, cycle, "Codex", "duplicate"),
    ):
        change()
        export = export_triage(engine, cycle)
        assert export["digest"] not in seen
        assert export["digest"] == _digest_of(export)
        seen.append(export["digest"])
    # the decided_before mark a later verification adds is decision data
    verify_finding(engine, cycle, "K-1", "reproduced", "red", "claude-code")
    marked = export_triage(engine, cycle)
    assert _card_of(marked, "K-1")["decided_before"] is True
    decide_findings(engine, cycle, {"K-1": {"dec": "fix", "opt": "a"}}, **OWNER)
    assert export_triage(engine, cycle)["digest"] == marked["digest"]


# ── the version 1 `suggested` view ───────────────────────────────────────────


def test_the_version_1_view_keeps_one_author_per_card_and_the_version_2_digest(
        engine, cycle, monkeypatch):
    _two_cards(engine, cycle)
    monkeypatch.setattr("dct.workflows.triage._now",
                        lambda: datetime(2026, 12, 9, 23, 59, 59, tzinfo=UTC))
    suggest_findings(engine, cycle, "Codex", {"K-1": {"dec": "fix", "opt": "a", "note": "x"}})
    suggest_findings(engine, cycle, "Gemini", {"K-2": {"dec": "note"}})
    out = export_triage(engine, cycle)
    assert out["suggested"] == {
        "by": "Gemini", "date": "2026-12-09", "digest": out["digest"],
        "answers": {"K-1": {"dec": "fix", "opt": "a", "note": "x", "by": "Codex"},
                    "K-2": {"dec": "note", "opt": "", "note": "", "by": "Gemini"}}}


def test_the_version_1_view_is_null_once_two_counters_answer_one_card(engine, cycle):
    _two_cards(engine, cycle)
    suggest_findings(engine, cycle, "Codex", {"K-1": {"dec": "fix", "opt": "a"}})
    suggest_findings(engine, cycle, "Gemini", {"K-1": {"dec": "fix", "opt": "a"}})
    assert export_triage(engine, cycle)["suggested"] is None


def test_the_version_1_view_is_null_once_the_coordinator_revises(engine, cycle):
    _two_cards(engine, cycle)
    suggest_findings(engine, cycle, "Codex", {"K-1": {"dec": "fix", "opt": "a"}})
    suggest_findings(engine, cycle, "claude-code", {"K-2": {"dec": "note", "reason": "minor"}},
                     role="coordinator")
    assert export_triage(engine, cycle)["suggested"] is None


# ── annotations of the exchange round ────────────────────────────────────────


def test_annotations_ride_on_the_card_and_an_empty_string_clears_them(engine, cycle):
    _two_cards(engine, cycle)
    out = annotate_findings(engine, cycle, {
        "K-1": {"difference": "the variant", "exchange": "Codex gave way",
                "same_fix": "same fix as K-2", "spot": True}}, "claude-code")
    assert (out["annotated"], out["spot"]) == (1, "K-1")
    k1 = _card_of(export_triage(engine, cycle), "K-1")
    assert (k1["diff"], k1["exchange"], k1["same_fix"], k1["spot"]) == (
        {"text": "the variant", "by": "claude-code"}, "Codex gave way", "same fix as K-2", True)

    annotate_findings(engine, cycle, {"K-1": {"difference": "", "spot": False}}, "someone")
    k1 = _card_of(export_triage(engine, cycle), "K-1")
    assert not {"diff", "spot"} & set(k1)
    assert (k1["exchange"], k1["same_fix"]) == ("Codex gave way", "same fix as K-2")


def test_one_spot_check_per_cycle(engine, cycle):
    _two_cards(engine, cycle)
    annotate_findings(engine, cycle, {"K-1": {"spot": True}}, "me")
    with pytest.raises(ValueError, match="at most one spot check per cycle, got K-1, K-2"):
        annotate_findings(engine, cycle, {"K-2": {"spot": True}}, "me")
    with pytest.raises(ValueError, match="at most one spot check"):
        annotate_findings(engine, cycle, {"K-2": {"spot": True}, "K-1": {"exchange": "x"}},
                          "me")
    out = annotate_findings(engine, cycle, {"K-1": {"spot": False}, "K-2": {"spot": True}}, "me")
    assert out["spot"] == "K-2"
    assert [c.get("spot") for c in export_triage(engine, cycle)["cards"]] == [None, True]


@pytest.mark.parametrize(("annotations", "by", "match"), [
    ({"K-1": {}}, "me", "nothing to annotate"),
    ({"K-1": {"note": "x"}}, "me", "unknown keys: note"),
    ({"K-1": {"exchange": None}}, "me", "exchange must be a string"),
    ({"K-1": {"spot": "yes"}}, "me", "spot must be true or false"),
    ({"K-1": {"same_fix": "s" * 301}}, "me", "same_fix too long"),
    ({"K-9": {"exchange": "x"}}, "me", "no live finding K-9"),
    ({"K-1": {"exchange": "x"}, 1: {"spot": True}}, "me", "K-1 is addressed twice"),
    ({}, "me", "non-empty object"),
    ({"K-1": {"difference": "d"}}, "", "by is required"),
    ({"K-1": {"difference": "d"}}, "b" * 201, "by too long"),
])
def test_a_refused_annotation_writes_nothing(engine, cycle, annotations, by, match):
    _two_cards(engine, cycle)
    with pytest.raises(ValueError, match=match):
        annotate_findings(engine, cycle, annotations, by)
    assert all(not {"diff", "exchange", "same_fix", "spot"} & set(c)
               for c in export_triage(engine, cycle)["cards"])


# ── an exported card records back unchanged ──────────────────────────────────


def test_a_card_with_every_derived_key_records_back_unchanged(engine, cycle):
    record_findings(engine, cycle, [card_input()])
    later = open_triage(engine, "proj-a", "rev-2", "again", "claude-code")["cycle_id"]
    record_findings(engine, later, [card_input()])
    suggest_findings(engine, later, "Codex", {"K-1": {"dec": "fix", "opt": "a"}})
    decide_findings(engine, later, {"K-1": {"dec": "fix", "opt": "a"}}, **OWNER)
    verify_finding(engine, later, "K-1", "reproduced", "red", "claude-code", changes={"E": 3},
                   reason="test")
    suggest_findings(engine, later, "Codex", {"K-1": {"dec": "fix", "opt": "a"}})
    annotate_findings(engine, later, {"K-1": {"difference": "d", "exchange": "e",
                                              "same_fix": "s", "spot": True}}, "claude-code")
    [card] = export_triage(engine, later)["cards"]
    assert set(DERIVED_CARD_KEYS) <= set(card)

    third = open_triage(engine, "proj-a", "rev-3", "copy", "claude-code")["cycle_id"]
    record_findings(engine, third, [card])
    [again] = export_triage(engine, third)["cards"]
    plain = {k: v for k, v in card.items() if k not in DERIVED_CARD_KEYS}
    assert {k: v for k, v in again.items() if k not in DERIVED_CARD_KEYS} == plain


# ── §5.1 the blind export ────────────────────────────────────────────────────

BLIND_CYCLE = {"code", "topic", "project", "language", "rubric_version", "scope", "base_commit"}
BLIND_CARD = {"id", "title", "area", "S", "O", "E", "K", "origin", "type", "fp", "ctx", "opts",
              "verified"}
LEFT_OUT_OF_A_CARD = {"rec", "root", "why", "conflict", "violation", "dispute", "openDesign",
                      "cls", "clsWhy", "src", "reviewers", "prev", "orig", "lane", "agreed",
                      "positions", "diff", "exchange", "same_fix", "spot", "decided_before"}


def test_the_blind_export_names_only_what_both_sides_may_read(engine, cycle):
    record_findings(engine, cycle, [card_input()])
    later = open_triage(engine, "proj-a", "rev-2", "again", "claude-code",
                        scope="shop/", base_commit="abc123")["cycle_id"]
    record_findings(engine, later, [card_input(
        reviewers=["codex"], cls="backlog", clsWhy="scheduled",
        flags={"conflict": True, "violation": False, "dispute": True, "openDesign": True})])
    decide_findings(engine, later, {"K-1": {"dec": "fix", "opt": "a"}}, **OWNER)
    verify_finding(engine, later, "K-1", "reproduced", "red test", "claude-code",
                   evidence="tests/t.py", changes={"E": 3}, reason="the test")
    suggest_findings(engine, later, "Codex", {"K-1": {"dec": "backlog", "opt": "a"}})
    annotate_findings(engine, later, {"K-1": {"difference": "d", "exchange": "e",
                                              "same_fix": "s", "spot": True}}, "claude-code")
    set_dependencies(engine, later, [], "claude-code")
    full = export_triage(engine, later)
    assert LEFT_OUT_OF_A_CARD <= set(full["cards"][0]) | {"rec", "root", "why"}

    blind = export_triage(engine, later, blind=True)
    assert set(blind) == {"cycle", "cards"}
    assert blind["cycle"] == {"code": "rev-2", "topic": "again", "project": "proj-a",
                              "language": "en", "rubric_version": 2, "scope": "shop/",
                              "base_commit": "abc123"}
    [card] = blind["cards"]
    assert set(card) == BLIND_CARD and not LEFT_OUT_OF_A_CARD & set(card)
    assert card["opts"] == [{"k": "a", "t": "Filter by owner"}, {"k": "b", "t": "Hide the URL"}]
    assert card["verified"] == [{"result": "reproduced", "text": "red test",
                                 "evidence": "tests/t.py"}]
    assert (card["S"], card["E"], card["ctx"]) == (3, 3, full["cards"][0]["ctx"])
    text = json.dumps(blind)
    for absent in ("codex", "Codex", "claude-code", "the test", "scheduled", "removes the cause",
                   "\"d\"", "digest"):
        assert absent not in text, absent


def test_blind_must_be_a_boolean(engine, cycle):
    with pytest.raises(ValueError, match="blind must be true or false"):
        export_triage(engine, cycle, blind="yes")


# ── the decision basis in the export, the history and prev ───────────────────


def _set_basis(engine, cycle, seq, basis, ref=None, *, overwritten=False):
    """A decision basis as the decision step records it (same stamp as
    decided_at), or — overwritten — a decision an older client rewrote
    afterwards without knowing the basis columns."""
    with engine.begin() as conn:
        decided_at = conn.execute(sa.select(findings.c.decided_at).where(
            findings.c.cycle_id == cycle, findings.c.seq == seq)).scalar_one()
        conn.execute(findings.update().where(findings.c.cycle_id == cycle,
                                             findings.c.seq == seq).values(
            decision_basis=basis, decision_basis_ref=ref, decision_basis_at=decided_at))
        if overwritten:
            conn.execute(findings.update().where(findings.c.cycle_id == cycle,
                                                 findings.c.seq == seq).values(
                decided_at=decided_at + timedelta(minutes=1)))


def test_the_closed_record_names_the_accepted_voices(engine, cycle):
    _two_cards(engine, cycle)
    suggest_findings(engine, cycle, "Gemini", {"K-1": {"dec": "fix", "opt": "a"}})
    suggest_findings(engine, cycle, "Codex", {"K-1": {"dec": "fix", "opt": "a"}})
    with engine.connect() as conn:
        rows = list(conn.execute(sa.select(finding_proposals.c.id)).scalars())
    decide_findings(engine, cycle, {"K-1": {"dec": "fix", "opt": "a"},
                                    "K-2": {"dec": "discuss"}}, **OWNER)
    _set_basis(engine, cycle, 1, "accepted",
               accepted_basis_ref(rows, {"dec": "fix", "opt": "a"}))
    _set_basis(engine, cycle, 2, "own")
    assert export_triage(engine, cycle)["decided"]["K-1"]["basis"] == "accepted"
    closed = close_triage(engine, cycle, source="chat")["closed"]
    assert closed["answers"]["K-1"] == {"dec": "fix", "opt": "a", "note": "",
                                        "basis": "accepted",
                                        "accepted": ["claude-code", "Gemini", "Codex"]}
    assert closed["answers"]["K-2"] == {"dec": "discuss", "opt": "", "note": "", "basis": "own"}
    assert export_triage(engine, cycle)["closed"] == closed


def test_a_basis_an_older_client_overwrote_reads_as_unknown(engine, cycle):
    _two_cards(engine, cycle)
    decide_findings(engine, cycle, {"K-1": {"dec": "fix"}, "K-2": {"dec": "note"}}, **OWNER)
    _set_basis(engine, cycle, 1, "own", overwritten=True)
    assert export_triage(engine, cycle)["decided"]["K-1"]["basis"] is None
    close_triage(engine, cycle, source="chat")
    assert "basis" not in export_triage(engine, cycle)["closed"]["answers"]["K-1"]


def test_the_history_and_prev_carry_the_known_basis(engine, cycle):
    record_findings(engine, cycle, [card_input()])
    decide_findings(engine, cycle, {"K-1": {"dec": "backlog"}}, **OWNER)
    _set_basis(engine, cycle, 1, "own")
    later = _cycle_with(engine, "rev-2", card_input())
    assert export_triage(engine, later)["cards"][0]["prev"]["basis"] == "own"
    history = finding_history(engine, "proj-a", card_input()["fp"])
    basis = history["cols"].index("basis")
    assert [r[basis] for r in history["rows"]] == ["own", None]

    _set_basis(engine, cycle, 1, "own", overwritten=True)
    assert export_triage(engine, later)["cards"][0]["prev"]["basis"] is None
    assert finding_history(engine, "proj-a", card_input()["fp"])["rows"][0][basis] is None


# ── §9: a database upgraded from version 1, and older clients ────────────────


def _v1_view(engine, cycle_id):
    """The version 1 `suggested` view as version 1 built it from the
    suggested_* columns (by / date of the latest, per-card author) — read
    from the v1.7.0 database before the upgrade touches it."""
    columns = [findings.c[name] for name in (
        "id", "seq", "suggested_decision", "suggested_opt", "suggested_note", "suggested_by",
        "suggested_at")]
    with engine.connect() as conn:
        rows = conn.execute(sa.select(*columns).where(
            findings.c.cycle_id == cycle_id, findings.c.deleted_at.is_(None),
            findings.c.suggested_decision.is_not(None)).order_by(findings.c.seq)).mappings().all()
    latest = max(rows, key=lambda r: (r["suggested_at"], r["id"]))
    return {"by": latest["suggested_by"], "date": latest["suggested_at"].strftime("%Y-%m-%d"),
            "answers": {f"K-{r['seq']}": {"dec": r["suggested_decision"],
                                          "opt": r["suggested_opt"] or "",
                                          "note": r["suggested_note"] or "",
                                          "by": r["suggested_by"]} for r in rows}}


def _upgraded(engine):
    _downgrade_to_v170(engine)
    seeded = _seed_v170(engine)
    create_tables(engine)
    return seeded


def _older_client_suggests(engine, finding_id, dec, by, minutes=0):
    """What a client older than the participant model writes: suggested_* only."""
    with engine.begin() as conn:
        conn.execute(findings.update().where(findings.c.id == finding_id).values(
            suggested_decision=dec, suggested_opt=None, suggested_note=None, suggested_by=by,
            suggested_at=T0 + timedelta(days=3, minutes=minutes)))


@pytest.mark.parametrize("name", ["one", "two", "own"])
def test_an_upgraded_ledger_exports_the_version_1_view_it_had(engine, name):
    """One author (open), two authors on different findings (closed), the
    cycle's opener also proposing: by, date and answers as version 1 had
    them; the digest is the version 2 digest."""
    _downgrade_to_v170(engine)
    cycle_id = _seed_v170(engine)["cycles"][name]
    before = _v1_view(engine, cycle_id)
    create_tables(engine)
    out = export_triage(engine, cycle_id)
    assert {k: v for k, v in out["suggested"].items() if k != "digest"} == before
    assert out["suggested"]["digest"] == out["digest"]


def test_older_client_proposals_are_refused_until_submitted_again(engine):
    seeded = _upgraded(engine)
    create_tables(engine)  # a further bootstrap takes nothing over
    one, f = seeded["cycles"]["one"], seeded["findings"]
    recorded = record_findings(engine, one, [card_input(fp="after the upgrade")])["recorded"]
    [new] = recorded
    _older_client_suggests(engine, f["one-1"], "reject", "Codex", 1)  # had one
    _older_client_suggests(engine, f["one-3"], "note", "Codex", 2)  # had none
    _older_client_suggests(engine, new["finding_id"], "fix", "Codex", 3)  # created after
    keys = ["K-1", "K-3", f"K-{new['seq']}"]
    with pytest.raises(ValueError, match=re.escape(", ".join(keys)) + ".*older dct client.*"
                       "submit those proposals again with the current client"):
        export_triage(engine, one)
    assert export_triage(engine, one, blind=True)["cards"]  # the blind copy shows no proposal

    suggest_findings(engine, one, "Codex", {"K-1": {"dec": "reject", "reason": "re-read"},
                                            "K-3": {"dec": "note"}})
    with pytest.raises(ValueError, match=f"rev-one: K-{new['seq']} carry"):
        export_triage(engine, one)
    suggest_findings(engine, one, "Codex", {f"K-{new['seq']}": {"dec": "fix"}})
    assert export_triage(engine, one)["proposals"]["K-1"][1]["dec"] == "reject"


def test_e3_an_older_clients_overwrite_is_refused_until_its_author_resubmits(engine):
    """Contract §10 E3: the import took A's proposal on K-1; an older client
    then overwrites suggested_* with B's."""
    seeded = _upgraded(engine)
    one = seeded["cycles"]["one"]
    _older_client_suggests(engine, seeded["findings"]["one-1"], "fix", "Gemini")
    with pytest.raises(ValueError, match="rev-one: K-1 carry"):
        export_triage(engine, one)

    suggest_findings(engine, one, "Gemini", {"K-1": {"dec": "fix"}})
    out = export_triage(engine, one)
    k1 = out["proposals"]["K-1"]
    assert [(e["by"], e.get("dec"), e.get("opt")) for e in k1] == [
        ("Claude Code", None, None), ("Codex", "fix", "a"), ("Gemini", "fix", None)]
    assert k1[0]["baseline"] == {"dec": "fix", "opt": "a"}
    assert "agreed" not in _card_of(out, "K-1")

    suggest_findings(engine, one, "Gemini", {"K-1": {"dec": "fix", "opt": "a",
                                                     "reason": "the recommended variant"}})
    assert _card_of(export_triage(engine, one), "K-1")["agreed"] is True


def test_a_cycle_an_older_client_wrote_to_and_closed_still_exports(engine):
    seeded = _upgraded(engine)
    one, f = seeded["cycles"]["one"], seeded["findings"]
    _older_client_suggests(engine, f["one-3"], "note", "Gemini")
    with engine.begin() as conn:  # the older client decides and closes
        conn.execute(findings.update().where(findings.c.cycle_id == one,
                                             findings.c.decision.is_(None)).values(
            decision="note", decided_at=T0 + timedelta(days=4), decided_by="owner",
            decision_source="paste"))
        conn.execute(triage_cycles.update().where(triage_cycles.c.id == one).values(
            closed_at=T0 + timedelta(days=4), closed_source="owner paste"))
    out = export_triage(engine, one)
    assert out["cycle"]["legacy_writes"] == ["K-3"]
    assert set(out["closed"]["answers"]) == {"K-1", "K-2", "K-3"}
    assert [e["by"] for e in out["proposals"]["K-3"]] == ["Claude Code"]  # not taken over
    assert "legacy_writes" not in export_triage(engine, seeded["cycles"]["two"])["cycle"]


def _opened_by_an_older_client(engine, *, closed=False):
    """A cycle an older client opened (no coordinator, the marker NULL) with
    K-1 carrying its suggestion; `closed` — it decided and closed it too."""
    create_project(engine, "proj-a", "A")
    cycle_id = open_triage(engine, "proj-a", "rev-1", "review", "claude-code")["cycle_id"]
    record_findings(engine, cycle_id, [card_input(), card_input(fp="two", title="Two")])
    with engine.begin() as conn:
        conn.execute(triage_participants.delete().where(
            triage_participants.c.cycle_id == cycle_id))
        conn.execute(triage_cycles.update().values(proposals_imported_at=None))
        conn.execute(findings.update().where(findings.c.seq == 1).values(
            suggested_decision="fix", suggested_opt="a", suggested_by="Codex", suggested_at=T0))
        if closed:
            conn.execute(findings.update().values(
                decision="fix", decided_at=T0 + timedelta(hours=1), decided_by="owner",
                decision_source="paste"))
            conn.execute(triage_cycles.update().values(
                closed_at=T0 + timedelta(hours=2), closed_source="owner paste"))
    return cycle_id


def test_an_open_cycle_an_older_client_opened_waits_for_the_next_bootstrap(engine):
    """§9: until a bootstrap takes the cycle over, its full export and the
    writers refuse, naming a remedy that bootstraps; the blind projection,
    which shows no proposal, is not refused."""
    cycle_id = _opened_by_an_older_client(engine)
    for call in (lambda: export_triage(engine, cycle_id),
                 lambda: suggest_findings(engine, cycle_id, "Codex", {"K-1": {"dec": "fix"}})):
        with pytest.raises(ValueError, match="opened by an older dct client.*`dct db upgrade`"):
            call()
    blind = export_triage(engine, cycle_id, blind=True)
    assert [c["id"] for c in blind["cards"]] == ["K-1", "K-2"]
    create_tables(engine)
    out = export_triage(engine, cycle_id)
    assert [(p["role"], p["label"]) for p in out["participants"]] == [
        ("coordinator", "claude-code"), ("counter", "Codex")]


def test_a_cycle_an_older_client_opened_and_closed_exports_before_the_next_bootstrap(engine):
    """§9: a closed cycle is never refused — its export shows the recorded
    decisions and names the older client's proposal as not taken over."""
    cycle_id = _opened_by_an_older_client(engine, closed=True)
    out = export_triage(engine, cycle_id)
    assert out["cycle"]["legacy_writes"] == ["K-1"]
    assert set(out["closed"]["answers"]) == {"K-1", "K-2"}
    assert (out["participants"], out["proposals"]) == ([], None)
    assert out["cards"][0]["baseline"] == {"dec": "fix", "opt": "a"}
    assert export_triage(engine, cycle_id, blind=True)["cards"]
