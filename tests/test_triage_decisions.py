"""Triage lanes — decisions and the close (contract 2026-12-09 §6, §7, §5's
reviewer_precision line, examples E1-E5; #1146, #1148, #1068).

Contract under test:
- the one decision step writes the decision basis with the decision stamp:
  a dict decision is the owner's own ('own'); a version 1 text keeps its
  exact meaning (no annotation read, basis unknown); a version 2 text is
  bound to the page's digest by its page line and records each decided
  line as 'own', an [accepted] line as 'accepted' with the rows (and
  baseline) of that position, and an automatic note as 'auto' with, per
  source, the dependency row and the source's observed state;
- an automatic note never replaces an answer and ends only by an event: a
  decision write on a source that stops it acting (no other recorded
  source acting), or a later text deciding the finding itself;
- accept_suggestions takes the agreed findings only (D1, D8);
- close_triage needs one owner answer and records every finding left
  undecided as discuss, basis left_open (D6);
- reviewer_precision counts left_open and auto apart, as unanswered.
Expectations come from the contract, not from reading the code.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

import pytest
import sqlalchemy as sa
from test_triage_migration import T0, _downgrade_to_v170, _seed_v170

from dct.core.projects import create_project
from dct.db import (
    create_tables,
    finding_dependencies,
    finding_proposals,
    findings,
    triage_participants,
)
from dct.workflows.triage import (
    accept_suggestions,
    close_triage,
    decide_findings,
    decide_findings_from_text,
    export_triage,
    open_triage,
    parse_decision_batch,
    record_findings,
    reviewer_precision,
    set_dependencies,
    suggest_findings,
    verify_finding,
)

OWNER = {"decided_by": "owner", "decision_source": "owner chat 2026-12-09"}
OPTS = [{"k": "a", "t": "rewrite", "why": "", "root": True, "rec": True},
        {"k": "b", "t": "patch", "why": "", "root": False, "rec": False}]
HEADER = "Triage review (proj-a) — owner decisions (2026-12-09 10:00), rubric v2:"
NONE = "— (no decision)"


def finding(n, **over):
    """Class fix, recommended variant a: the coordinator's baseline is fix (a)."""
    base = {"title": f"Finding {n}", "fp": f"inv {n} violated at b by t",
            "S": 2, "O": 2, "E": 2, "K": "S", "origin": "diff", "type": "correctness",
            "src": "codex", "reviewers": ["codex"], "opts": OPTS}
    base.update(over)
    return base


@pytest.fixture
def cycle(engine):
    """K-1 … K-4, each with variants a / b; the coordinator is claude-code."""
    create_project(engine, "proj-a", "A")
    cycle_id = open_triage(engine, "proj-a", "rev-1", "review", "claude-code")["cycle_id"]
    record_findings(engine, cycle_id, [finding(n) for n in (1, 2, 3, 4)])
    return engine, cycle_id


def dep(first, then, *, opt="a", effect="moot"):
    return {"first": first, "opt": opt, "then": then, "effect": effect,
            "why": "only if the source changes", "text": "moot now"}


def page(eng, cycle_id, *card_lines, digest=None):
    """A version 2 text as the page writes it: header, page line, card lines.
    `digest` = the page's digest; default: the export as it is now."""
    digest = digest or export_triage(eng, cycle_id)["digest"]
    return "\n".join([HEADER, f"Page: v2 {digest}", *card_lines])


def lines(*texts):
    return "\n".join(texts)


def from_text(eng, cycle_id, text):
    return decide_findings_from_text(eng, cycle_id, text, **OWNER)


def row(eng, seq, cycle_id=None):
    """Finding K-<seq>; `cycle_id` where the database holds several cycles."""
    q = sa.select(findings).where(findings.c.seq == seq, findings.c.deleted_at.is_(None))
    if cycle_id is not None:
        q = q.where(findings.c.cycle_id == cycle_id)
    with eng.connect() as conn:
        return conn.execute(q).mappings().one()


def basis(eng, seq):
    r = row(eng, seq)
    ref = json.loads(r["decision_basis_ref"]) if r["decision_basis_ref"] else None
    return r["decision_basis"], ref


def dependency_ids(eng):
    """{(first seq, opt, then seq): live dependency row id}."""
    first, then = findings.alias("first"), findings.alias("then")
    with eng.connect() as conn:
        return {(r[0], r[1], r[2]): r[3] for r in conn.execute(
            sa.select(first.c.seq, finding_dependencies.c.trigger_opt, then.c.seq,
                      finding_dependencies.c.id)
            .join(first, first.c.id == finding_dependencies.c.first_finding_id)
            .join(then, then.c.id == finding_dependencies.c.then_finding_id)
            .where(finding_dependencies.c.deleted_at.is_(None)))}


def proposal_id(eng, seq, by):
    with eng.connect() as conn:
        return conn.execute(
            sa.select(finding_proposals.c.id)
            .join(findings, findings.c.id == finding_proposals.c.finding_id)
            .join(triage_participants,
                  triage_participants.c.id == finding_proposals.c.participant_id)
            .where(findings.c.seq == seq, triage_participants.c.label == by,
                   finding_proposals.c.superseded_at.is_(None))).scalar_one()


# Every decision column an undecided finding leaves empty, the stamp and the
# basis included — listed here, independent of the code under test.
DECISION_COLUMNS = (
    "decision", "decision_opt", "decision_note", "decided_at", "decided_by",
    "decision_source", "decision_actor_type", "decision_actor_client",
    "decision_session_id", "decision_actor_source", "decision_text_origin",
    "decision_basis", "decision_basis_ref", "decision_basis_at",
)


def undecided(eng, seq):
    r = row(eng, seq)
    return all(r[c] is None for c in DECISION_COLUMNS)


# ── the page line and the annotations (parse_decision_batch, pure) ───────────

CARDS = [{"id": f"K-{n}", "opts": [{"k": "a"}, {"k": "b"}]} for n in (1, 2, 3)]
DIGEST = "0123456789abcdef" * 4


class TestPageLine:
    def test_a_text_without_a_page_line_reads_no_bracket(self):
        text = lines(HEADER, "K-1: Note [auto K-2 (a)] · notes: x",
                     "K-2: Fix now · variant (a) [accepted]")
        out = parse_decision_batch(text, cards=CARDS)
        assert (out["page_digest"], out["annotations"]) == (None, {})
        assert out["decisions"] == {"K-1": {"dec": "note", "opt": None, "note": "x"},
                                    "K-2": {"dec": "fix", "opt": "a", "note": None}}

    def test_the_page_line_follows_the_header_and_the_prefill_line(self):
        text = lines(HEADER, "Starting point: a page with proposals by Codex.",
                     f"  page :v2   {DIGEST.upper()}  ", "K-1: fix")
        out = parse_decision_batch(text, cards=CARDS)
        assert (out["page_digest"], out["prefill_line"]) == (
            DIGEST, "Starting point: a page with proposals by Codex.")
        assert parse_decision_batch(f"Page: v2 {DIGEST}\nK-1: fix",
                                    cards=CARDS)["page_digest"] == DIGEST

    @pytest.mark.parametrize(("text", "match"), [
        (f"Page: v2 {DIGEST}\n{HEADER}\nK-1: fix", "line 2: not a decision line"),
        (f"Page: v2 {DIGEST}\nStarting point: x\nK-1: fix", "line 2: not a decision line"),
        (f"Page: v2 {DIGEST}\nPage: v2 {DIGEST}\nK-1: fix", "line 2: not a decision line"),
        (f"K-1: fix\nPage: v2 {DIGEST}", "line 2: not a decision line"),
        (f"Page: v3 {DIGEST}\nK-1: fix", "line 1: page version v3 is not one this dct reads"),
        ("Page: v2 abc\nK-1: fix", "line 1: 'abc' is not a page digest"),
        (f"Page: v2 {DIGEST}0\nK-1: fix", "is not a page digest"),
        ("Page: v2\nK-1: fix", "line 1: a page line is '<page word>: v2 <digest>'"),
        (f"Page: {DIGEST}\nK-1: fix", "a page line is"),
        (f"Page: v2 {DIGEST}", "no card line"),
    ])
    def test_a_misplaced_or_malformed_page_line_is_refused(self, text, match):
        with pytest.raises(ValueError, match=match):
            parse_decision_batch(text, cards=CARDS)

    def test_other_brackets_stay_display_only_in_a_version_2_text(self):
        text = (f"Page: v2 {DIGEST}\n"
                "K-1: Fix now · variant (b) [not the recommended variant] [differs from class "
                "Verify] · notes: [accepted] stays in the note")
        out = parse_decision_batch(text, cards=CARDS)
        assert out["annotations"] == {}
        assert out["decisions"]["K-1"] == {"dec": "fix", "opt": "b",
                                           "note": "[accepted] stays in the note"}

    def test_an_automatic_note_lists_its_sources_in_text_order(self):
        text = f"Page: v2 {DIGEST}\nK-3: Note [auto K-2 (b),K-1 (a)]"
        assert parse_decision_batch(text, cards=CARDS)["annotations"] == {
            "K-3": {"line": 2, "auto": [{"first": "K-2", "opt": "b"},
                                        {"first": "K-1", "opt": "a"}]}}

    @pytest.mark.parametrize(("line", "match"), [
        ("K-1: Fix now [auto K-2 (a)]", r"line 2 \(K-1\): an automatic note is decided note"),
        (f"K-1: {NONE} [auto K-2 (a)]", r"line 2 \(K-1\): K-1 carries \[auto\] but no decision"),
        (f"K-1: {NONE} · variant (a) [accepted]", "K-1 carries \\[accepted\\] but no decision"),
        ("K-1: Note [auto K-9 (a)]", "names K-9, no card of this cycle"),
        ("K-1: Note [auto K-1 (a)]", "names K-1 itself"),
        ("K-1: Note [auto K-2 (z)]", r"names K-2 \(z\), not an option of K-2"),
        ("K-1: Note [auto K-2 (a), K-2 (a)]", r"names K-2 \(a\) twice"),
        ("K-1: Note [auto]", "names no source"),
        ("K-1: Note [auto K-2]", "'K-2' in \\[auto K-2\\] is not 'K-<n> \\(<k>\\)'"),
        ("K-1: Note [auto K-2 (a)] [accepted]", "an accepted position or an automatic note"),
        ("K-1: Fix now [accepted] [ACCEPTED]", "is given twice"),
    ])
    def test_a_bad_annotation_refuses_the_whole_text_naming_its_line(self, line, match):
        with pytest.raises(ValueError, match=match):
            parse_decision_batch(f"Page: v2 {DIGEST}\n{line}", cards=CARDS)

    def test_a_no_decision_line_returns_its_variant(self):
        text = f"Page: v2 {DIGEST}\nK-1: {NONE} · variant (b)\nK-2: {NONE}"
        out = parse_decision_batch(text, cards=CARDS)
        assert out["skipped_opts"] == {"K-1": "b", "K-2": None}
        assert out["skipped"] == ["K-1", "K-2"]


# ── the decision basis and the version 2 text ────────────────────────────────


class TestBasis:
    def test_a_dict_decision_is_the_owners_own(self, cycle):
        eng, cycle_id = cycle
        decide_findings(eng, cycle_id, {"K-1": {"dec": "fix", "opt": "a"}}, **OWNER)
        r = row(eng, 1)
        assert (r["decision_basis"], r["decision_basis_ref"]) == ("own", None)
        assert r["decision_basis_at"] == r["decided_at"]

    def test_a_version_1_text_leaves_the_basis_unknown_and_reads_no_bracket(self, cycle):
        eng, cycle_id = cycle
        decide_findings(eng, cycle_id, {"K-1": {"dec": "fix"}}, **OWNER)
        out = from_text(eng, cycle_id, lines(
            HEADER, "K-1: Note [accepted] · notes: [accepted proposal Codex] fine"))
        assert out["decided"] == 1
        r = row(eng, 1)
        assert (r["decision"], r["decision_note"]) == ("note", "[accepted proposal Codex] fine")
        assert (r["decision_basis"], r["decision_basis_ref"], r["decision_basis_at"]) == (
            None, None, None)
        assert export_triage(eng, cycle_id)["decided"]["K-1"]["basis"] is None

    def test_every_decided_line_of_a_version_2_text_is_own(self, cycle):
        eng, cycle_id = cycle
        out = from_text(eng, cycle_id, page(eng, cycle_id, "K-1: Fix now · variant (b)",
                                            f"K-2: {NONE}", "K-3: Discuss · notes: why?"))
        assert (out["decided"], out["skipped"], out["auto_skipped"]) == (2, ["K-2"], [])
        assert basis(eng, 1) == basis(eng, 3) == ("own", None)
        assert undecided(eng, 2)


class TestPageDigest:
    def test_a_cycle_changed_since_the_page_was_built_refuses_the_text(self, cycle):
        eng, cycle_id = cycle
        text = page(eng, cycle_id, "K-1: Fix now · variant (a)")
        suggest_findings(eng, cycle_id, "Codex", {"K-2": {"dec": "note"}})
        with pytest.raises(ValueError, match="the cycle changed since this page was built"
                                             ".*rebuild the page"):
            from_text(eng, cycle_id, text)
        assert undecided(eng, 1)

    def test_a_second_partial_paste_from_the_same_page_stays_valid(self, cycle):
        """Decisions are outside the digest (§4.4, §6.1 item 1)."""
        eng, cycle_id = cycle
        digest = export_triage(eng, cycle_id)["digest"]
        from_text(eng, cycle_id, page(eng, cycle_id, "K-1: Fix now · variant (a)",
                                      f"K-2: {NONE}", digest=digest))
        out = from_text(eng, cycle_id, page(eng, cycle_id, f"K-1: {NONE} · variant (a)",
                                            "K-2: Backlog → dct", digest=digest))
        assert (out["decided"], out["skipped"]) == (1, ["K-1"])
        assert (row(eng, 1)["decision"], row(eng, 2)["decision"]) == ("fix", "backlog")

    def test_an_older_clients_write_refuses_a_version_2_text_but_not_a_version_1_text(
        self, cycle,
    ):
        """§9: the open cycle holds a proposal only an older client knows."""
        eng, cycle_id = cycle
        text = page(eng, cycle_id, "K-1: Fix now")
        with eng.begin() as conn:
            conn.execute(findings.update().where(findings.c.seq == 2).values(
                suggested_decision="note", suggested_by="Codex", suggested_at=T0))
        with pytest.raises(ValueError, match="K-2 carry a proposal written by an older dct"):
            from_text(eng, cycle_id, text)
        assert undecided(eng, 1)
        assert from_text(eng, cycle_id, "K-1: Fix now")["decided"] == 1


class TestAcceptedLine:
    @pytest.fixture
    def proposed(self, cycle):
        eng, cycle_id = cycle
        suggest_findings(eng, cycle_id, "Codex", {"K-1": {"dec": "fix", "opt": "a", "note": "c"}})
        suggest_findings(eng, cycle_id, "Gemini", {"K-1": {"dec": "verify", "note": "run"}})
        return eng, cycle_id

    def test_an_accepted_line_records_the_rows_and_the_baseline_of_its_position(self, proposed):
        eng, cycle_id = proposed
        note = "[accepted proposal claude-code, Codex] c | Owner's comment: also (b) later"
        out = from_text(eng, cycle_id, page(
            eng, cycle_id, f"K-1: Fix now · variant (a) [accepted] · notes: {note}"))
        assert out["decided"] == 1
        assert row(eng, 1)["decision_note"] == note
        assert basis(eng, 1) == ("accepted", {"proposals": [proposal_id(eng, 1, "Codex")],
                                              "baseline": {"dec": "fix", "opt": "a"}})

    def test_a_counter_position_alone_has_no_baseline(self, proposed):
        eng, cycle_id = proposed
        from_text(eng, cycle_id, page(eng, cycle_id, "K-1: Verify [accepted]"))
        assert basis(eng, 1) == ("accepted", {"proposals": [proposal_id(eng, 1, "Gemini")],
                                              "baseline": None})

    def test_the_baseline_alone_is_a_position_too(self, proposed):
        eng, cycle_id = proposed
        from_text(eng, cycle_id, page(eng, cycle_id, "K-2: Fix now · variant (a) [accepted]"))
        assert basis(eng, 2) == ("accepted", {"proposals": [],
                                              "baseline": {"dec": "fix", "opt": "a"}})

    @pytest.mark.parametrize("line", ["K-1: Fix now · variant (b) [accepted]",
                                      "K-1: Fix now [accepted]",
                                      "K-1: Note [accepted]"])
    def test_an_accepted_line_that_is_no_position_is_refused_naming_it(self, proposed, line):
        eng, cycle_id = proposed
        with pytest.raises(ValueError, match=r"line 4 \(K-1\): accepted .* which is not a "
                                             r"position of K-1 \(positions: fix \(a\) by "
                                             r"claude-code, Codex; verify by Gemini\)"):
            from_text(eng, cycle_id, page(eng, cycle_id, "K-2: Note", line))
        assert undecided(eng, 1) and undecided(eng, 2)

    def test_a_stale_row_is_no_position(self, proposed):
        """§2.4 / §4.1: after a verification the rows are stale; the
        coordinator's baseline applies again, Gemini holds no position."""
        eng, cycle_id = proposed
        verify_finding(eng, cycle_id, "K-1", "reproduced", "red test", "claude-code")
        with pytest.raises(ValueError, match="not a position of K-1"):
            from_text(eng, cycle_id, page(eng, cycle_id, "K-1: Verify [accepted]"))
        from_text(eng, cycle_id, page(eng, cycle_id, "K-1: Fix now · variant (a) [accepted]"))
        assert basis(eng, 1) == ("accepted", {"proposals": [],
                                              "baseline": {"dec": "fix", "opt": "a"}})


# ── automatic notes (§6.1, D2, D3) ───────────────────────────────────────────


class TestAutomaticNote:
    def test_e2_a_partial_paste_after_an_earlier_decision(self, cycle):
        """§10 E2: K-1 decided fix (a); the text skips K-1 with variant (a)
        and notes K-2 automatically — the effective state of K-1 is (a),
        fix, so the dependency acts."""
        eng, cycle_id = cycle
        set_dependencies(eng, cycle_id, [dep("K-1", ["K-2"])], "claude-code")
        decide_findings(eng, cycle_id, {"K-1": {"dec": "fix", "opt": "a"}}, **OWNER)
        out = from_text(eng, cycle_id, page(eng, cycle_id, f"K-1: {NONE} · variant (a)",
                                            "K-2: Note [auto K-1 (a)]"))
        assert (out["decided"], out["skipped"], out["auto_skipped"]) == (1, ["K-1"], [])
        assert (row(eng, 1)["decision"], row(eng, 1)["decision_opt"]) == ("fix", "a")
        assert row(eng, 2)["decision"] == "note"
        [dep_id] = dependency_ids(eng).values()
        assert basis(eng, 2) == ("auto", {"dependencies": [
            {"id": dep_id, "opt": "a", "decision": "fix"}]})

    def test_e2_with_the_source_held_as_reject_the_text_is_refused(self, cycle):
        eng, cycle_id = cycle
        set_dependencies(eng, cycle_id, [dep("K-1", ["K-2"])], "claude-code")
        decide_findings(eng, cycle_id, {"K-1": {"dec": "reject", "opt": "a"}}, **OWNER)
        with pytest.raises(ValueError, match=r"line 4 \(K-2\): the automatic note names "
                                             r"K-1 \(a\), but the sources acting on K-2 "
                                             "are none"):
            from_text(eng, cycle_id, page(eng, cycle_id, f"K-1: {NONE} · variant (a)",
                                          "K-2: Note [auto K-1 (a)]"))
        assert undecided(eng, 2)

    def test_e4_a_variant_selected_without_a_decision(self, cycle):
        """§10 E4: the note observes K-1 (a) with no decision; a text about
        K-3 only leaves it; a text deciding K-1 reject ends it."""
        eng, cycle_id = cycle
        set_dependencies(eng, cycle_id, [dep("K-1", ["K-2"])], "claude-code")
        digest = export_triage(eng, cycle_id)["digest"]
        from_text(eng, cycle_id, page(eng, cycle_id, f"K-1: {NONE} · variant (a)",
                                      "K-2: Note [auto K-1 (a)]", digest=digest))
        [dep_id] = dependency_ids(eng).values()
        assert basis(eng, 2) == ("auto", {"dependencies": [
            {"id": dep_id, "opt": "a", "decision": None}]})
        assert undecided(eng, 1)

        out = from_text(eng, cycle_id, page(eng, cycle_id, "K-3: Fix now · variant (a)",
                                            digest=digest))
        assert out["auto_reverted"] == [] and row(eng, 2)["decision"] == "note"

        out = from_text(eng, cycle_id, page(eng, cycle_id, "K-1: Reject / accept as is",
                                            digest=digest))
        assert out["auto_reverted"] == ["K-2"]
        assert undecided(eng, 2)
        assert out["undecided"] == [2, 4]

    def test_e5_an_automatic_note_never_replaces_an_owner_answer(self, cycle):
        """§10 E5: K-2 holds the owner's backlog with a comment."""
        eng, cycle_id = cycle
        set_dependencies(eng, cycle_id, [dep("K-1", ["K-2"])], "claude-code")
        decide_findings(eng, cycle_id, {"K-2": {"dec": "backlog", "note": "after the release"}},
                        **OWNER)
        before = row(eng, 2)
        out = from_text(eng, cycle_id, page(eng, cycle_id, f"K-1: {NONE} · variant (a)",
                                            "K-2: Note [auto K-1 (a)]", "K-3: Note"))
        assert (out["decided"], out["parsed"], out["auto_skipped"]) == (1, 2, ["K-2"])
        assert row(eng, 2) == before

    def test_a_skipped_automatic_note_keeps_the_ledger_answer_in_the_effective_state(self,
                                                                                    cycle):
        """§6.1 item 3 and E5: K-2 holds the owner's fix (a), so its line
        noting it automatically is skipped — and what the text checks K-3's
        note against is that stored fix (a), which keeps K-2 → K-3 acting,
        not the note the skipped line carried."""
        eng, cycle_id = cycle
        set_dependencies(eng, cycle_id, [dep("K-1", ["K-2"]), dep("K-2", ["K-3"]),
                                         dep("K-4", ["K-3"])], "me")
        decide_findings(eng, cycle_id, {"K-2": {"dec": "fix", "opt": "a"}}, **OWNER)
        before = row(eng, 2)
        out = from_text(eng, cycle_id, page(eng, cycle_id, f"K-1: {NONE} · variant (a)",
                                            "K-2: Note · variant (b) [auto K-1 (a)]",
                                            "K-3: Note [auto K-2 (a), K-4 (a)]",
                                            f"K-4: {NONE} · variant (a)"))
        assert (out["decided"], out["auto_skipped"], out["auto_reverted"]) == (1, ["K-2"], [])
        assert row(eng, 2) == before
        ids = dependency_ids(eng)
        assert basis(eng, 3) == ("auto", {"dependencies": [
            {"id": ids[(2, "a", 3)], "opt": "a", "decision": "fix"},
            {"id": ids[(4, "a", 3)], "opt": "a", "decision": None}]})

    def test_an_answer_of_unknown_basis_is_never_replaced_either(self, cycle):
        eng, cycle_id = cycle
        set_dependencies(eng, cycle_id, [dep("K-1", ["K-2"])], "claude-code")
        from_text(eng, cycle_id, "K-2: Discuss · notes: version 1 paste")
        out = from_text(eng, cycle_id, page(eng, cycle_id, f"K-1: {NONE} · variant (a)",
                                            "K-2: Note [auto K-1 (a)]"))
        assert out["auto_skipped"] == ["K-2"]
        assert row(eng, 2)["decision_note"] == "version 1 paste"

    def test_an_automatic_note_is_recorded_again_over_an_automatic_note(self, cycle):
        """A finding with basis auto was undecided before: the next text's
        automatic note replaces it with the state it observes now."""
        eng, cycle_id = cycle
        set_dependencies(eng, cycle_id, [dep("K-1", ["K-2"])], "claude-code")
        digest = export_triage(eng, cycle_id)["digest"]
        noting = (f"K-1: {NONE} · variant (a)", "K-2: Note [auto K-1 (a)]")
        from_text(eng, cycle_id, page(eng, cycle_id, *noting, digest=digest))
        out = from_text(eng, cycle_id, page(eng, cycle_id, "K-1: Verify · variant (a)",
                                            noting[1], digest=digest))
        assert (out["decided"], out["auto_skipped"], out["auto_reverted"]) == (2, [], [])
        assert basis(eng, 2)[1]["dependencies"][0]["decision"] == "verify"

    def test_the_note_names_exactly_every_acting_source(self, cycle):
        eng, cycle_id = cycle
        set_dependencies(eng, cycle_id, [dep("K-1", ["K-3"]), dep("K-2", ["K-3"])], "me")
        sources = (f"K-1: {NONE} · variant (a)", f"K-2: {NONE} · variant (a)")
        for annotation, acting in [("[auto K-1 (a)]", "K-1 \\(a\\), K-2 \\(a\\)"),
                                   ("[auto K-1 (a), K-2 (b)]", "K-1 \\(a\\), K-2 \\(a\\)")]:
            with pytest.raises(ValueError, match=f"the sources acting on K-3 are {acting}"):
                from_text(eng, cycle_id, page(eng, cycle_id, *sources, f"K-3: Note {annotation}"))
        from_text(eng, cycle_id, page(eng, cycle_id, *sources, "K-3: Note [auto K-2 (a), K-1 (a)]"))
        ids = dependency_ids(eng)
        assert basis(eng, 3) == ("auto", {"dependencies": [
            {"id": ids[(1, "a", 3)], "opt": "a", "decision": None},
            {"id": ids[(2, "a", 3)], "opt": "a", "decision": None}]})

    def test_a_finding_absent_from_the_text_keeps_its_ledger_state(self, cycle):
        """§6.1 item 3: K-1 is not in the text; its stored variant (a) and
        decision verify make the edge act."""
        eng, cycle_id = cycle
        set_dependencies(eng, cycle_id, [dep("K-1", ["K-2"])], "me")
        decide_findings(eng, cycle_id, {"K-1": {"dec": "verify", "opt": "a"}}, **OWNER)
        from_text(eng, cycle_id, page(eng, cycle_id, "K-2: Note [auto K-1 (a)]"))
        assert basis(eng, 2)[0] == "auto"

    def test_a_no_decision_line_without_a_variant_selects_none(self, cycle):
        """The line's variant replaces the stored one: no variant → no act."""
        eng, cycle_id = cycle
        set_dependencies(eng, cycle_id, [dep("K-1", ["K-2"])], "me")
        decide_findings(eng, cycle_id, {"K-1": {"dec": "fix", "opt": "a"}}, **OWNER)
        with pytest.raises(ValueError, match="acting on K-2 are none"):
            from_text(eng, cycle_id, page(eng, cycle_id, f"K-1: {NONE}",
                                          "K-2: Note [auto K-1 (a)]"))

    def test_an_info_dependency_never_supports_a_note(self, cycle):
        eng, cycle_id = cycle
        set_dependencies(eng, cycle_id, [dep("K-1", ["K-2"], effect="info")], "me")
        with pytest.raises(ValueError, match="acting on K-2 are none"):
            from_text(eng, cycle_id, page(eng, cycle_id, f"K-1: {NONE} · variant (a)",
                                          "K-2: Note [auto K-1 (a)]"))

    def test_a_noted_dependent_does_not_act_on_its_own_dependents(self, cycle):
        eng, cycle_id = cycle
        set_dependencies(eng, cycle_id, [dep("K-1", ["K-2"]), dep("K-2", ["K-3"])], "me")
        with pytest.raises(ValueError, match=r"line 5 \(K-3\).*acting on K-3 are none"):
            from_text(eng, cycle_id, page(eng, cycle_id, f"K-1: {NONE} · variant (a)",
                                          "K-2: Note · variant (a) [auto K-1 (a)]",
                                          "K-3: Note [auto K-2 (a)]"))

    def test_a_later_text_deciding_the_noted_finding_replaces_the_note(self, cycle):
        eng, cycle_id = cycle
        set_dependencies(eng, cycle_id, [dep("K-1", ["K-2"])], "me")
        digest = export_triage(eng, cycle_id)["digest"]
        from_text(eng, cycle_id, page(eng, cycle_id, f"K-1: {NONE} · variant (a)",
                                      "K-2: Note [auto K-1 (a)]", digest=digest))
        out = from_text(eng, cycle_id, page(eng, cycle_id, "K-2: Backlog → dct", digest=digest))
        assert out["auto_reverted"] == []
        assert (row(eng, 2)["decision"], basis(eng, 2)) == ("backlog", ("own", None))


class TestAutomaticNoteEnds:
    @pytest.fixture
    def noted(self, cycle):
        """K-2 noted automatically: K-1 variant (a) selected on the page,
        no decision."""
        eng, cycle_id = cycle
        set_dependencies(eng, cycle_id, [dep("K-1", ["K-2"])], "me")
        from_text(eng, cycle_id, page(eng, cycle_id, f"K-1: {NONE} · variant (a)",
                                      "K-2: Note [auto K-1 (a)]"))
        return eng, cycle_id

    @pytest.mark.parametrize(("dec", "opt"), [
        ("fix", "b"), ("verify", None), ("reject", "a"), ("backlog", "a"), ("note", "a"),
        ("discuss", "a"),
    ])
    def test_a_decision_on_the_source_that_stops_it_acting_ends_the_note(self, noted, dec, opt):
        eng, cycle_id = noted
        out = decide_findings(eng, cycle_id, {"K-1": {"dec": dec, "opt": opt}}, **OWNER)
        assert out["auto_reverted"] == ["K-2"]
        assert undecided(eng, 2)

    @pytest.mark.parametrize("dec", ["fix", "verify"])
    def test_a_decision_on_the_source_that_keeps_it_acting_leaves_the_note(self, noted, dec):
        eng, cycle_id = noted
        out = decide_findings(eng, cycle_id, {"K-1": {"dec": dec, "opt": "a"}}, **OWNER)
        assert out["auto_reverted"] == []
        assert basis(eng, 2)[0] == "auto"

    def test_a_write_that_touches_no_source_leaves_the_note(self, noted):
        eng, cycle_id = noted
        out = decide_findings(eng, cycle_id, {"K-3": {"dec": "reject"}}, **OWNER)
        assert out["auto_reverted"] == [] and row(eng, 2)["decision"] == "note"

    def test_another_source_still_acting_keeps_the_note(self, cycle):
        eng, cycle_id = cycle
        set_dependencies(eng, cycle_id, [dep("K-1", ["K-3"]), dep("K-2", ["K-3"])], "me")
        from_text(eng, cycle_id, page(eng, cycle_id, f"K-1: {NONE} · variant (a)",
                                      f"K-2: {NONE} · variant (a)",
                                      "K-3: Note [auto K-1 (a), K-2 (a)]"))
        assert decide_findings(eng, cycle_id, {"K-1": {"dec": "reject"}},
                               **OWNER)["auto_reverted"] == []
        assert decide_findings(eng, cycle_id, {"K-2": {"dec": "fix", "opt": "b"}},
                               **OWNER)["auto_reverted"] == ["K-3"]
        assert undecided(eng, 3)

    def test_the_acceptance_of_a_source_ends_the_note(self, noted):
        eng, cycle_id = noted
        suggest_findings(eng, cycle_id, "claude-code", {
            "K-1": {"dec": "fix", "opt": "b", "reason": "patch is enough"}}, role="coordinator")
        suggest_findings(eng, cycle_id, "Codex", {"K-1": {"dec": "fix", "opt": "b"}})
        out = accept_suggestions(eng, cycle_id, expected_digest=export_triage(
            eng, cycle_id)["digest"], **OWNER)
        assert (out["decided"], out["auto_reverted"]) == (1, ["K-2"])
        assert undecided(eng, 2)

    def test_a_version_2_line_without_a_decision_on_the_noted_finding_ends_the_note(
        self, noted,
    ):
        """§6.1, a later text addressing the finding itself: the page writes a
        line for every card, so a re-paste whose K-2 line carries no decision
        is the page no longer noting K-2 — the note ends though the text
        decides nothing."""
        eng, cycle_id = noted
        out = from_text(eng, cycle_id, page(eng, cycle_id, f"K-1: {NONE} · variant (b)",
                                            f"K-2: {NONE}", f"K-3: {NONE}", f"K-4: {NONE}"))
        assert (out["decided"], out["skipped"], out["auto_reverted"]) == (
            0, ["K-1", "K-2", "K-3", "K-4"], ["K-2"])
        assert out["undecided"] == [1, 2, 3, 4]
        assert undecided(eng, 2)
        assert export_triage(eng, cycle_id)["decided"] is None

    def test_the_note_ends_beside_the_decisions_of_the_same_text(self, noted):
        eng, cycle_id = noted
        out = from_text(eng, cycle_id, page(eng, cycle_id, f"K-2: {NONE}", "K-3: Fix now"))
        assert (out["decided"], out["auto_reverted"]) == (1, ["K-2"])
        assert undecided(eng, 2) and row(eng, 3)["decision"] == "fix"

    def test_a_version_1_line_without_a_decision_keeps_the_note(self, noted):
        """A version 1 text keeps its exact meaning (§6.1): a no-decision line
        is not addressed."""
        eng, cycle_id = noted
        out = from_text(eng, cycle_id, lines(HEADER, f"K-2: {NONE}", "K-3: Fix now"))
        assert (out["decided"], out["skipped"], out["auto_reverted"]) == (1, ["K-2"], [])
        assert basis(eng, 2)[0] == "auto"

    def test_the_close_ends_no_automatic_note(self, noted):
        """The close's left-open writes are not the owner's decisions: K-1
        becomes discuss, K-2 stays noted (§7)."""
        eng, cycle_id = noted
        decide_findings(eng, cycle_id, {"K-3": {"dec": "fix"}}, **OWNER)
        out = close_triage(eng, cycle_id, source="chat")
        assert out["left_open"] == [1, 4]
        assert out["closed"]["answers"]["K-2"] == {"dec": "note", "opt": "", "note": "",
                                                   "basis": "auto", "auto": ["K-1 (a)"]}


# ── accept_suggestions: E1 and E3 ────────────────────────────────────────────


def accept(eng, cycle_id, **kw):
    kw.setdefault("expected_digest", export_triage(eng, cycle_id)["digest"])
    return accept_suggestions(eng, cycle_id, **{**OWNER, **kw})


class TestAcceptanceExamples:
    def test_e1_an_incomplete_agreement_is_left_and_listed(self, cycle):
        """§10 E1: coordinator baseline fix (a); A proposes fix (a) on K-1;
        B has proposals on other findings only."""
        eng, cycle_id = cycle
        suggest_findings(eng, cycle_id, "A", {"K-1": {"dec": "fix", "opt": "a"},
                                              "K-3": {"dec": "fix", "opt": "a"}})
        suggest_findings(eng, cycle_id, "B", {"K-2": {"dec": "backlog"},
                                              "K-3": {"dec": "fix", "opt": "a"}})
        out = accept(eng, cycle_id)
        assert (out["decided"], out["incomplete"], out["not_agreed"]) == (
            1, ["K-1", "K-2", "K-4"], [])
        assert undecided(eng, 1)

        suggest_findings(eng, cycle_id, "B", {"K-1": {"dec": "fix", "opt": "a"}})
        verify_finding(eng, cycle_id, "K-1", "reproduced", "red test", "claude-code")
        out = accept(eng, cycle_id, overwrite=True)
        assert "K-1" in out["incomplete"] and undecided(eng, 1)  # both rows stale

        suggest_findings(eng, cycle_id, "A", {"K-1": {"dec": "fix", "opt": "a"}})
        suggest_findings(eng, cycle_id, "B", {"K-1": {"dec": "fix", "opt": "a"}})
        accept(eng, cycle_id, overwrite=True)
        assert (row(eng, 1)["decision"], basis(eng, 1)[0]) == ("fix", "accepted")

    def test_e3_an_older_clients_overwrite_refuses_the_acceptance(self, engine):
        """§10 E3: the import took Codex's proposal on K-1; an older client
        then overwrites suggested_* on K-1 with Gemini's."""
        _downgrade_to_v170(engine)
        seeded = _seed_v170(engine)
        create_tables(engine)
        one = seeded["cycles"]["one"]
        digest = export_triage(engine, one)["digest"]
        with engine.begin() as conn:
            conn.execute(findings.update().where(findings.c.id == seeded["findings"]["one-1"])
                         .values(suggested_decision="fix", suggested_opt=None,
                                 suggested_by="Gemini",
                                 suggested_at=T0 + timedelta(days=3)))
        with pytest.raises(ValueError, match="rev-one: K-1 carry a proposal written by an "
                                             "older dct client"):
            accept_suggestions(engine, one, expected_digest=digest, overwrite=True, **OWNER)

        suggest_findings(engine, one, "Gemini", {"K-1": {"dec": "fix"}})
        # the older write is cleared; Gemini's fix without a variant is not the
        # fix (a) the coordinator's baseline and Codex hold
        with pytest.raises(ValueError, match="no finding of triage cycle rev-one is agreed"):
            accept(engine, one, overwrite=True)
        assert row(engine, 1, one)["decision_note"] == "agreed"  # the decision v1.7.0 recorded

    def test_e3_once_every_voice_holds_one_position_it_is_accepted(self, engine):
        _downgrade_to_v170(engine)
        seeded = _seed_v170(engine)
        create_tables(engine)
        one = seeded["cycles"]["one"]
        suggest_findings(engine, one, "Gemini", {"K-1": {"dec": "fix", "opt": "a"}})
        out = accept(engine, one, overwrite=True)
        assert (out["decided"], out["already_decided"]) == (1, ["K-1"])
        r = row(engine, 1, one)
        assert (r["decision"], r["decision_opt"], r["decision_note"]) == (
            "fix", "a", "[zaakceptowana propozycja Claude Code, Codex, Gemini] Codex: root cause")


# ── a version 1 text in an upgraded ledger ───────────────────────────────────


class TestVersion1TextAfterTheUpgrade:
    @pytest.fixture
    def upgraded(self, engine):
        _downgrade_to_v170(engine)
        seeded = _seed_v170(engine)
        create_tables(engine)
        return engine, seeded["cycles"]["one"]

    def test_a_version_1_text_decides_as_before(self, upgraded):
        eng, one = upgraded
        text = lines(
            "Triage review rev-one (proj-a) — decyzje ownera (2026-11-03 10:00), rubric v2:",
            "Punkt wyjścia: strona z propozycjami Codex — to nie są decyzje.",
            ("K-2: Odrzuć / zaakceptuj stan [inna niż klasa Fix now] · uwagi: "
             "[zaakceptowana propozycja Codex] [x] · y"),
            "K-3: — (brak decyzji)",
        )
        out = decide_findings_from_text(eng, one, text, **OWNER)
        assert (out["decided"], out["skipped"], out["auto_skipped"]) == (1, ["K-3"], [])
        r = row(eng, 2, one)
        assert (r["decision"], r["decision_note"], r["decision_basis"]) == (
            "reject", "[zaakceptowana propozycja Codex] [x] · y", None)
        assert r["decision_text_origin"].startswith("Punkt wyjścia:")
        assert (row(eng, 1, one)["decision"], row(eng, 1, one)["decision_opt"]) == ("fix", "a")

    def test_a_note_without_a_decision_still_refuses_the_whole_text(self, upgraded):
        eng, one = upgraded
        with pytest.raises(ValueError, match="K-3 has a note but no decision"):
            decide_findings_from_text(eng, one, "K-2: note\nK-3: — (brak decyzji) · uwagi: ?",
                                      **OWNER)
        assert row(eng, 2, one)["decision"] is None


# ── close (§7) ───────────────────────────────────────────────────────────────


class TestClose:
    def test_a_cycle_without_an_owner_answer_is_refused(self, cycle):
        eng, cycle_id = cycle
        with pytest.raises(ValueError, match="no finding holds an owner answer"):
            close_triage(eng, cycle_id, source="chat")
        set_dependencies(eng, cycle_id, [dep("K-1", ["K-2"])], "me")
        from_text(eng, cycle_id, page(eng, cycle_id, f"K-1: {NONE} · variant (a)",
                                      "K-2: Note [auto K-1 (a)]"))
        with pytest.raises(ValueError, match="no finding holds an owner answer"):
            close_triage(eng, cycle_id, source="chat")
        assert export_triage(eng, cycle_id)["closed"] is None

    def test_a_decision_of_unknown_basis_counts_as_an_answer(self, cycle):
        eng, cycle_id = cycle
        from_text(eng, cycle_id, "K-4: Backlog → dct")  # version 1: basis unknown
        out = close_triage(eng, cycle_id, source="chat")
        assert out["left_open"] == [1, 2, 3]
        assert out["closed"]["answers"]["K-4"] == {"dec": "backlog", "opt": "", "note": ""}

    def test_every_finding_left_undecided_becomes_discuss_left_open(self, cycle):
        eng, cycle_id = cycle
        suggest_findings(eng, cycle_id, "Codex", {"K-1": {"dec": "fix", "opt": "a"}})
        accept(eng, cycle_id)
        decide_findings(eng, cycle_id, {"K-3": {"dec": "reject", "note": "no"}}, **OWNER)
        out = close_triage(eng, cycle_id, source="owner chat 2026-12-09 18:00")
        assert out["left_open"] == [2, 4]
        answers = out["closed"]["answers"]
        assert answers["K-1"]["basis"] == "accepted"
        assert answers["K-1"]["accepted"] == ["claude-code", "Codex"]
        assert answers["K-3"] == {"dec": "reject", "opt": "", "note": "no", "basis": "own"}
        for seq in (2, 4):
            assert answers[f"K-{seq}"] == {"dec": "discuss", "opt": "", "note": "",
                                           "basis": "left_open"}
            r = row(eng, seq)
            assert (r["decided_by"], r["decision_source"], r["decision_note"],
                    r["decision_basis_ref"]) == ("owner", "owner chat 2026-12-09 18:00", None,
                                                 None)
            assert r["decision_basis_at"] == r["decided_at"]
        assert export_triage(eng, cycle_id)["closed"] == out["closed"]

    def test_an_older_clients_write_refuses_the_close(self, cycle):
        eng, cycle_id = cycle
        decide_findings(eng, cycle_id, {"K-1": {"dec": "fix"}}, **OWNER)
        with eng.begin() as conn:
            conn.execute(findings.update().where(findings.c.seq == 3).values(
                suggested_decision="note", suggested_by="Codex", suggested_at=T0))
        with pytest.raises(ValueError, match="K-3 carry a proposal written by an older"):
            close_triage(eng, cycle_id, source="chat")
        assert undecided(eng, 2)
        suggest_findings(eng, cycle_id, "Codex", {"K-3": {"dec": "note"}})
        assert close_triage(eng, cycle_id, source="chat")["left_open"] == [2, 3, 4]


# ── reviewer_precision (§5) ──────────────────────────────────────────────────


class TestReviewerPrecision:
    def test_left_open_and_automatic_notes_are_counted_apart_as_unanswered(self, cycle):
        eng, cycle_id = cycle
        set_dependencies(eng, cycle_id, [dep("K-1", ["K-2"])], "me")
        from_text(eng, cycle_id, page(eng, cycle_id, f"K-1: {NONE} · variant (a)",
                                      "K-2: Note [auto K-1 (a)]"))
        decide_findings(eng, cycle_id, {"K-3": {"dec": "fix"}}, **OWNER)
        from_text(eng, cycle_id, "K-4: Note")  # version 1: unknown basis, the owner's answer
        close_triage(eng, cycle_id, source="chat")  # K-1 left open
        out = reviewer_precision(eng, "proj-a")
        assert out["rows"] == [["codex", "fix", 1], ["codex", "note", 1]]
        assert out["unanswered"] == {"cols": ["reviewer", "n"], "rows": [["codex", 2]]}
        json.dumps(out)

    def test_an_automatic_note_an_older_client_overwrote_counts_as_an_answer(self, cycle):
        eng, cycle_id = cycle
        set_dependencies(eng, cycle_id, [dep("K-1", ["K-2"])], "me")
        from_text(eng, cycle_id, page(eng, cycle_id, f"K-1: {NONE} · variant (a)",
                                      "K-2: Note [auto K-1 (a)]"))
        with eng.begin() as conn:  # an older client rewrites the decision, not the basis
            conn.execute(findings.update().where(findings.c.seq == 2).values(
                decision="backlog", decided_at=datetime.now(UTC) + timedelta(minutes=1)))
        out = reviewer_precision(eng, "proj-a")
        assert out["rows"] == [["codex", "backlog", 1]]
        assert out["unanswered"]["rows"] == []
