"""#932: a decision text that lost its line breaks.

A dialog's free-text field joins the lines of the page's decision text, so
the whole text arrives as one line and is refused. The refusal must name the
likely cause (paste it as an ordinary chat message), write nothing and never
repair the text. A text of several lines parses exactly as before; so does a
one-line text, except one whose note holds the 'K-<n>:' of another card of
the cycle — refused by the owner's decision, as a joined text whose first
note swallowed the other cards.
"""
from __future__ import annotations

import pytest
from test_triage_ledger import (  # noqa: F401
    HEADER,
    OWNER,
    PREFILL,
    _row,
    card_line,
    triaged,
)

from dct.workflows.triage import decide_findings_from_text, parse_decision_batch

CARDS = [{"id": f"K-{n}", "opts": [{"k": "a"}, {"k": "b"}]} for n in (1, 2, 3)]
HINT = "lost its line breaks"
LINES = [card_line("K-1", "Fix teraz", opt="a"),
         card_line("K-2", "Odnotuj", note="see K-1"),
         card_line("K-3", "Odrzuć / zaakceptuj stan")]


def _refusal(text: str) -> str:
    with pytest.raises(ValueError) as exc:
        parse_decision_batch(text, cards=CARDS)
    return str(exc.value)


@pytest.mark.parametrize("joint", ["", " ", "  "], ids=["no-separator", "space", "two-spaces"])
@pytest.mark.parametrize("head", [[HEADER, PREFILL], [HEADER], []], ids=["prefill", "header", "bare"])
def test_a_text_joined_into_one_line_is_refused_naming_the_chat_channel(joint, head):
    message = _refusal(joint.join([*head, *LINES]))
    assert HINT in message
    assert "chat message" in message
    assert "line 1" in message


def test_a_header_joined_with_its_only_card_line_gets_the_hint():
    assert HINT in _refusal(f"{HEADER} {card_line('K-1', 'Fix teraz', opt='a')}")


def test_the_hint_keeps_the_original_refusal():
    """The cause the parser found stays in the message; the hint only adds the
    likely reason, so a joined text and a plain malformed line stay
    distinguishable."""
    message = _refusal(" ".join([HEADER, *LINES]))
    assert message.startswith("line 1: not a decision line")


def test_a_header_that_swallows_the_joined_cards_still_gets_the_hint():
    """A joined text whose last note ends with ':' reads as one long header
    line: the refusal is 'no card line', and it still names the cause."""
    message = _refusal(" ".join([HEADER, card_line("K-1", "Odnotuj", note="see:")]))
    assert "no card line" in message
    assert HINT in message


@pytest.mark.parametrize("text", [
    "- K-1: fix",
    "Q-1: fix",
    "K-1: approve",
    f"{HEADER}\n{card_line('K-1', 'Fix teraz', opt='z')}",
    f"{HEADER}\nK-1: fix\nK-2: fix K-3: note",
], ids=["bullet", "unknown-prefix", "unknown-label", "bad-variant-on-line-2",
        "marker-on-a-later-line"])
def test_a_refusal_without_further_markers_on_the_first_line_gets_no_hint(text):
    assert HINT not in _refusal(text)


def test_a_marker_inside_a_note_of_a_valid_first_line_is_not_refused():
    """A text of several lines whose first note holds another card's marker
    parses as before, the note verbatim."""
    text = "K-1: fix · uwagi: same fix as K-2: share it\nK-2: note"
    out = parse_decision_batch(text, cards=CARDS)
    assert out["decisions"]["K-1"]["note"] == "same fix as K-2: share it"
    assert out["decisions"]["K-2"]["dec"] == "note"


def test_a_joined_text_writes_nothing(triaged):  # noqa: F811
    eng, cycle_id = triaged
    joined = "".join([HEADER, PREFILL, card_line("K-1", "Fix teraz", opt="a"),
                      card_line("K-2", "Odnotuj")])
    with pytest.raises(ValueError, match=HINT):
        decide_findings_from_text(eng, cycle_id, joined, **OWNER)
    assert (_row(eng, 1)["decision"], _row(eng, 2)["decision"]) == (None, None)


# ── a joined text without a header: the first card's note swallows the rest ──

DIGEST = "0123456789abcdef" * 4


@pytest.mark.parametrize("notes", ["notes", "uwagi"])
@pytest.mark.parametrize("joint", ["", " "], ids=["no-separator", "space"])
def test_a_one_line_text_whose_note_swallows_other_cards_is_refused(notes, joint):
    """Parsed as is, K-1 would be decided with the rest of the text as its
    note and K-2, K-3 silently left undecided."""
    text = joint.join([f"K-1: fix · {notes}: x", "K-2: note", "K-3: backlog"])
    message = _refusal(text)
    assert HINT in message
    assert "chat message" in message
    assert "line 1" in message


def test_the_swallowed_card_refusal_carries_the_hint_once():
    assert _refusal("K-1: fix · notes: x K-2: note").count(HINT) == 1


@pytest.mark.parametrize("marker", ["K-02:", "k-2:", "K-2 :"],
                         ids=["zero-padded", "lower-case", "space-before-colon"])
def test_a_swallowed_card_is_recognised_in_every_spelling_a_card_line_accepts(marker):
    assert HINT in _refusal(f"K-1: fix · notes: x {marker} note")


@pytest.mark.parametrize("text", ["\n\nK-1: fix · uwagi: x K-2: note\n  \n",
                                  "   K-1: fix · uwagi: x K-2: note   "],
                         ids=["blank-lines-around", "padded"])
def test_blank_lines_around_the_one_line_do_not_hide_it(text):
    assert HINT in _refusal(text)


@pytest.mark.parametrize("label", ["Fix teraz · wariant (a)", "Odnotuj", "backlog"])
def test_the_swallowed_card_refusal_holds_for_every_decision(label):
    assert HINT in _refusal(f"K-3: {label} · uwagi: x K-1: Fix teraz")


@pytest.mark.parametrize("text, note", [
    ("K-1: fix · notes: see K-9: elsewhere", "see K-9: elsewhere"),
    ("K-1: fix · uwagi: same as K-1: before", "same as K-1: before"),
    ("K-1: fix · notes: see K-2 and K-3", "see K-2 and K-3"),
    ("K-1: fix · notes: plain words", "plain words"),
    ("K-1: fix", None),
], ids=["card-not-in-cycle", "own-marker", "marker-without-colon", "no-marker", "no-note"])
def test_a_one_line_text_without_another_cards_marker_in_its_note_parses(text, note):
    out = parse_decision_batch(text, cards=CARDS)
    assert out["decisions"] == {"K-1": {"dec": "fix", "opt": None, "note": note}}


def test_a_multi_line_text_whose_note_names_another_card_parses():
    out = parse_decision_batch("K-1: fix · notes: x K-2: note\nK-3: backlog", cards=CARDS)
    assert out["decisions"]["K-1"]["note"] == "x K-2: note"
    assert set(out["decisions"]) == {"K-1", "K-3"}


def test_a_version_2_text_whose_note_names_another_card_parses():
    text = f"Page: v2 {DIGEST}\nK-1: fix [accepted] · notes: x K-2: note"
    out = parse_decision_batch(text, cards=CARDS)
    assert out["decisions"]["K-1"]["note"] == "x K-2: note"
    assert out["page_digest"] == DIGEST
    assert out["annotations"] == {"K-1": {"line": 2, "accepted": True}}


def test_a_version_1_one_line_text_keeps_a_bracket_as_display_text():
    """Without a page line the bracket is not read: a version 1 text."""
    out = parse_decision_batch("K-3: note [auto K-2 (b)] · notes: rests on K-2", cards=CARDS)
    assert out["decisions"]["K-3"] == {"dec": "note", "opt": None, "note": "rests on K-2"}
    assert out["annotations"] == {}


def test_a_version_2_text_with_one_card_line_holding_an_automatic_note_parses():
    """An automatic note names its sources as 'K-<n> (<k>)' in a bracket, not
    as a card line's start — only the note is read for swallowed cards."""
    text = f"Page: v2 {DIGEST}\nK-3: note [auto K-2 (b)] · notes: rests on K-2"
    out = parse_decision_batch(text, cards=CARDS)
    assert out["decisions"]["K-3"] == {"dec": "note", "opt": None, "note": "rests on K-2"}
    assert out["annotations"] == {"K-3": {"line": 2, "auto": [{"first": "K-2", "opt": "b"}]}}


def test_a_one_line_text_whose_note_swallows_a_card_writes_nothing(triaged):  # noqa: F811
    eng, cycle_id = triaged
    text = card_line("K-1", "Fix teraz", opt="a", note="x") + " " + card_line("K-2", "Odnotuj")
    with pytest.raises(ValueError, match=HINT):
        decide_findings_from_text(eng, cycle_id, text, **OWNER)
    assert (_row(eng, 1)["decision"], _row(eng, 2)["decision"]) == (None, None)
