"""#930 / #931 / #1145 — the triage page builder (dct/workflows/triage_page.py)
and the shipped page's pure decision-text region.

Contract under test (spec #930 §2, triage-lanes data contract §4.3, §6.1,
§8, D2, D3, D7):
- the page data travels in ONE block, <script type="application/json"
  id="triage-data">, holding {meta, storageKey, strings, rubric, version,
  cards, participants, proposals, dependencies, decided, closed, digest,
  lanes, legacy_writes, preview} — never the version 1 `suggested` view — written
  by page_constants_json: it reads back exactly (round trip) and no value
  closes the element or opens markup;
- a template without the block, with two, with a block of another type, or
  one that still declares the build-filled constants of the JS-constant
  contract (const CARDS / CLOSED / SUGGESTED / STRINGS = null | [ | {) is
  refused naming the block;
- placeholders are validated in the original template only: an unknown one
  is refused, one inside a <script> is refused (scripts read the block),
  while ledger data quoting `{{TEMAT}}`, `{{UNKNOWN}}` or `const CLOSED = …`
  stays literal (inserted data is never re-scanned);
- metadata in markup is HTML-escaped plain text kept as given; meta.topic
  (the decision-text header) has its whitespace collapsed (K-33);
- storageKey = triage-<project slug>-<code slug>-c<cycle id>-v1 (K-34);
- the shipped page's buildDecisionText (run in node from the built page)
  produces the version 2 text decide_findings_from_text reads, in both
  languages (K-31, K-40, §6.1): the page line with the digest, [accepted]
  on a position taken through an accept action with the accepted note,
  [auto …] naming every acting moot source of an automatic note;
- the page's actingDependencies and triage_derive.acting_dependencies give
  the same result on one table of cases (§4.3, D2, D3, a dependent holding
  its own decision judged by it), and the page orders cards by lane (D4),
  a chain of sources included;
- "hide decided" (owner decision 2026-12-10): a card that becomes decided
  stays visible for a 4 s grace, an interaction inside it holds it until one
  lands outside, the toggle cancels or holds (the page's nextGrace in node);
- the page's state rules in node: the bulk action takes only untouched
  agreed cards (D8, K-28), a stored draft of every shape is read back
  (K-32), an acceptance outlives no change of what it accepted (K-29), an
  accepted baseline quotes no stale note (K-30), a label or note never
  splits a line of the text (K-18);
- the whole page in node over a stand-in DOM (STUB_DOM): the coordinator's
  baseline marks the decision (K-21), a ledger decision counts as decided
  (K-38), no bulk button without a counter voice (K-31), no working tally on
  a closed page (K-34), a lane heading counts what it shows and a dependent
  links to its source (K-39), the plain summary is the card's own (K-35);
- the shared strict JSON reader refuses NaN and ±Infinity (K-52);
- deterministic defaults (topic, project, context, date, lede).
The template here is a minimal skeleton of a page (the owner's page is
private and not shipped): the block, the placeholders and a script that
reads the block, plus traps (the block's tag and a declaration quoted in
an HTML comment).
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from html.parser import HTMLParser
from pathlib import Path

import pytest
import sqlalchemy as sa

from dct.core.projects import create_project
from dct.db import create_tables, findings, get_engine
from dct.workflows import triage_derive
from dct.workflows.triage import (
    accept_suggestions,
    close_triage,
    decide_findings,
    decide_findings_from_text,
    export_triage,
    open_triage,
    parse_decision_batch,
    record_findings,
    set_dependencies,
    suggest_findings,
    verify_finding,
)
from dct.workflows.triage_page import (
    SHIPPED_TEMPLATE,
    build_triage_page,
    default_lede,
    no_duplicate_keys,
    storage_key_parts,
    strict_json_loads,
    validate_plain_layer,
)
from dct.workflows.triage_strings import fmt, strings

SKELETON = """<!doctype html>
<meta charset="utf-8">
<!--
  Skeleton of the triage page. A <script type="application/json" id="triage-data">
  mentioned here and const CLOSED = null; in this comment are not code.
-->
<title>Triage {{TEMAT}}</title>
<div class="eyebrow">{{PROJEKT}} · {{KONTEKST}} · {{DATA}}</div>
<h1>Triage {{TEMAT}}</h1>
<p class="lede">{{LEDE — co było sprawdzane, ile punktów}}</p>
<!-- optional: <section> sources </section> -->
<script type="application/json" id="triage-data">{"hint": "{{Tytuł = skutek}}"}</script>
<script>
'use strict';
const DATA = JSON.parse(document.getElementById('triage-data').textContent);
const CARDS = DATA.cards;
function escapeHtml(t) { return String(t || '').replace(/[&<>"']/g, function (ch) { return ch; }); }
function ratio(a, b) { return Math.round(100 * a / b) + '%'; }
</script>
"""

HOSTILE = "</script><script>alert(1)</script> <!-- &     {{TEMAT}} const CLOSED = 1;"
BLOCK_OPEN = '<script type="application/json" id="triage-data">'
DATA_KEYS = {"meta", "storageKey", "strings", "rubric", "version", "cards", "participants",
             "proposals", "dependencies", "decided", "closed", "digest", "lanes",
             "legacy_writes", "preview"}


def _export(**over):
    cycle = {"id": 7, "project": "proj-a", "code": "rev-1", "topic": "review of X",
             "scope": None, "base_commit": None, "rubric_version": 2, "language": "pl",
             "artifact_url": None,
             "created_by": "me", "opened_at": "2026-10-12T08:00:00", "closed_at": None}
    cycle.update(over.pop("cycle", {}))
    card = {"id": "K-1", "title": "T", "area": "", "src": "codex", "S": 2, "O": 1, "E": 2,
            "K": "S", "origin": "diff", "type": "correctness", "fp": "fp", "ctx": [],
            "opts": [{"k": "a", "rec": True, "root": True, "t": "fix it", "why": ""}]}
    out = {"cycle": cycle, "cards": [card], "closed": None, "suggested": None}
    out.update(over)
    return out


def _block(page: str) -> str:
    """The text of the page's one triage-data block (HTML comments skipped)."""
    page = re.sub(r"<!--.*?-->", "", page, flags=re.DOTALL)
    starts = [m.end() for m in re.finditer(re.escape(BLOCK_OPEN), page)]
    assert len(starts) == 1, len(starts)
    return page[starts[0]:page.index("</script>", starts[0])]


def _data(page: str) -> dict:
    """The page data as the page reads it: the block text, parsed."""
    return json.loads(_block(page))


def _constant(page: str, name: str):
    """The value of the page's triage-data block under the key
    `name.lower()` (CARDS → cards, DECIDED → decided, …)."""
    return _data(page)[name.lower()]


def _script(page: str) -> str:
    start = page.rindex("<script>") + len("<script>")
    return page[start:page.rindex("</script>")]


# ── the data block ───────────────────────────────────────────────────────────


def test_the_block_carries_the_export_and_reads_back_exactly():
    """A hostile value in a title, a recorded note, a proposal and the topic
    survives the round trip and never closes the element."""
    export = _export(
        closed={"date": "2026-10-14", "source": "chat", "rubric": 2, "notes": [HOSTILE],
                "answers": {"K-1": {"dec": "fix", "opt": "a", "note": HOSTILE}}},
        proposals={"K-1": [{"by": "Codex", "role": "counter", "dec": "fix", "opt": None,
                            "note": HOSTILE, "rev": 1, "stale": False,
                            "was": {"dec": None, "opt": None}, "reason": HOSTILE}]},
    )
    export["cards"][0]["title"] = HOSTILE
    export["cards"][0]["ctx"] = [HOSTILE]
    page = build_triage_page(export, SKELETON, topic=HOSTILE)
    data = _data(page)
    assert data["cards"] == export["cards"]
    assert data["closed"] == export["closed"]
    assert data["proposals"] == export["proposals"]
    assert data["meta"] == {"topic": " ".join(HOSTILE.split()), "project": "proj-a"}
    assert "<" not in _block(page) and ">" not in _block(page)
    assert page.count("</script>") == SKELETON.count("</script>")


def test_the_block_holds_exactly_the_page_data_keys():
    data = _data(build_triage_page(_export(), SKELETON))
    assert set(data) == DATA_KEYS
    assert data["storageKey"] == "triage-proj-a-rev-1-c7-v1"
    assert data["rubric"] == 2
    assert data["strings"] == strings("pl")


def test_keys_a_version_1_export_lacks_are_null():
    data = _data(build_triage_page(_export(), SKELETON))
    for key in ("version", "participants", "proposals", "dependencies", "decided", "closed",
                "digest", "legacy_writes"):
        assert data[key] is None, key
    assert data["lanes"] is False
    assert data["preview"] is False


def test_the_version_1_suggested_view_is_not_page_data():
    """#1145: the page reads proposals; the export's interim `suggested`
    view stays out of the block."""
    export = _export(suggested={"by": "Codex", "date": "2026-10-13", "digest": "ab" * 32,
                                "answers": {"K-1": {"dec": "fix", "opt": "", "note": "x",
                                                    "by": "Codex"}}})
    assert "suggested" not in _data(build_triage_page(export, SKELETON))
    assert "suggested" not in SHIPPED_TEMPLATE.read_text(encoding="utf-8").lower()


def test_the_cycles_lanes_flag_and_legacy_writes_reach_the_block():
    data = _data(build_triage_page(
        _export(cycle={"lanes": True, "legacy_writes": ["K-1"]}), SKELETON))
    assert (data["lanes"], data["legacy_writes"]) == (True, ["K-1"])


def test_version_2_keys_pass_through_unchanged():
    extra = {"version": 2, "digest": "ab" * 32,
             "decided": {"K-1": {"dec": "fix", "opt": "a", "basis": "own"}},
             "participants": [{"id": 1, "label": "me", "role": "coordinator",
                               "withdrawn": False}],
             "proposals": {"K-1": [{"by": "me", "role": "coordinator",
                                    "baseline": {"dec": "fix", "opt": "a"}}]},
             "dependencies": [{"first": "K-1", "opt": "a", "then": "K-2", "effect": "moot",
                               "why": HOSTILE, "text": "t"}]}
    data = _data(build_triage_page(_export(**extra), SKELETON))
    for key, value in extra.items():
        assert data[key] == value, key


def test_the_rubric_is_the_cycles():
    data = _data(build_triage_page(_export(cycle={"rubric_version": 3}), SKELETON))
    assert data["rubric"] == 3


def test_ledger_text_quoting_placeholders_or_declarations_stays_literal():
    """K-3: inserted data is never re-scanned — not as a placeholder (a
    {{TEMAT}} or an unknown {{…}} in a finding is NOT substituted or
    refused) and not as a declaration (a finding quoting `const CLOSED`)."""
    export = _export()
    export["cards"][0]["title"] = "{{TEMAT}} {{UNKNOWN}} {{LEDE x}}"
    export["cards"][0]["why"] = "const CLOSED = null; const CARDS = [];"
    page = build_triage_page(export, SKELETON, topic="REPLACED")
    assert _data(page)["cards"][0]["title"] == "{{TEMAT}} {{UNKNOWN}} {{LEDE x}}"
    assert _data(page)["cards"][0]["why"] == "const CLOSED = null; const CARDS = [];"


def test_the_templates_block_text_is_replaced_whole():
    """The template's own block text (hints, placeholders) is neither
    validated nor left in the page."""
    page = build_triage_page(_export(), SKELETON)
    assert "Tytuł = skutek" not in page
    assert "{{" not in page


def test_text_around_the_block_is_kept_verbatim():
    page = build_triage_page(_export(), SKELETON)
    for kept in ("const CLOSED = null; in this comment are not code",
                 'A <script type="application/json" id="triage-data">\n  mentioned here',
                 "const DATA = JSON.parse(document.getElementById('triage-data').textContent);",
                 "const CARDS = DATA.cards;",
                 "replace(/[&<>\"']/g", "Math.round(100 * a / b)"):
        assert kept in page, kept


# ── refusals: the template ───────────────────────────────────────────────────

_BLOCK_LINE = BLOCK_OPEN + '{"hint": "{{Tytuł = skutek}}"}</script>\n'


def _without(text: str, needle: str, replacement: str = "") -> str:
    assert needle in text, needle
    return text.replace(needle, replacement, 1)


@pytest.mark.parametrize(("template", "match"), [
    (_without(SKELETON, _BLOCK_LINE), "no <script type=\"application/json\" id=\"triage-data\">"),
    # mentioned only inside an HTML comment → not a block
    (_without(SKELETON, _BLOCK_LINE, f"<!-- {_BLOCK_LINE} -->\n"), "no <script type="),
    (_without(SKELETON, _BLOCK_LINE, _BLOCK_LINE * 2), "triage-data.* 2 times"),
    (SKELETON + "<script id='triage-data' type='application/json'>{}</script>\n",
     "triage-data.* 2 times"),
    (_without(SKELETON, _BLOCK_LINE, '<script id="triage-data">{}</script>\n'),
     r'type="application/json".*got type=\'\''),
    (_without(SKELETON, _BLOCK_LINE,
              '<script type="text/javascript" id="triage-data">{}</script>\n'),
     "got type='text/javascript'"),
    (SKELETON.replace("</script>\n", "", 2), "<script> element is never closed"),
    (SKELETON.replace("<!-- optional: <section> sources </section> -->", "<!-- optional", 1),
     "HTML comment is never closed"),
])
def test_a_template_outside_the_contract_is_refused(template, match):
    with pytest.raises(ValueError, match=match):
        build_triage_page(_export(), template)


@pytest.mark.parametrize("declaration", [
    "const CARDS = [];", "const CLOSED = null;", "const SUGGESTED = null;",
    "const STRINGS = {};", "const  CARDS=[\n];",
])
def test_a_template_declaring_a_build_filled_constant_is_refused_naming_the_block(declaration):
    """D7: a page written for the JS-constant transport would read its old
    constants and never the block — refused, with the way out."""
    template = SKELETON.replace("const CARDS = DATA.cards;", declaration, 1)
    with pytest.raises(ValueError, match=r"const .*triage-data.*\[triage\] template.*--template"):
        build_triage_page(_export(), template)


def test_the_declaration_search_is_plain_text_and_also_refuses_a_quoted_one():
    """No lexer: the search does not tell code from a JS string or comment,
    so a declaration quoted in a script refuses the template too."""
    template = SKELETON.replace("'use strict';", "'use strict'; // const CLOSED = null;", 1)
    with pytest.raises(ValueError, match="const CLOSED"):
        build_triage_page(_export(), template)


def test_a_constant_named_like_the_old_ones_but_read_from_the_block_builds():
    page = build_triage_page(_export(), SKELETON.replace(
        "const CARDS = DATA.cards;",
        "const CARDS = DATA.cards; const CLOSED = DATA.closed; const STRINGS = DATA.strings;", 1))
    assert "const CLOSED = DATA.closed;" in page


@pytest.mark.parametrize(("template", "match"), [
    (SKELETON.replace("{{DATA}}", "{{DATUM}}", 1), "unknown placeholder '{{DATUM}}'"),
    (SKELETON.replace("{{KONTEKST}}", "{{ TEMAT }}", 1), "unknown placeholder '{{ TEMAT }}'"),
    (SKELETON.replace("{{LEDE", "{{LEDEX", 1), "unknown placeholder '{{LEDEX"),
    (SKELETON.replace("'use strict';", "'use strict'; const T = '{{TEMAT}}';", 1),
     "placeholder '{{TEMAT}}' sits inside a <script>"),
    (SKELETON.replace("'use strict';", "'use strict'; // {{DATA}}", 1),
     "placeholder '{{DATA}}' sits inside a <script>"),
    (SKELETON.replace("'use strict';", "'use strict'; const Q = '{{x}}';", 1),
     "placeholder '{{x}}' sits inside a <script>"),
])
def test_an_unknown_or_scripted_placeholder_is_refused(template, match):
    with pytest.raises(ValueError, match=re.escape(match)):
        build_triage_page(_export(), template)


def test_an_export_without_its_cycle_or_cards_is_refused():
    for export in ({}, {"cycle": {}}, {"cards": []}, None):
        with pytest.raises(ValueError, match="export must be"):
            build_triage_page(export, SKELETON)


# ── duplicate JSON keys ──────────────────────────────────────────────────────


@pytest.mark.parametrize("text", [
    '{"cards": {"K-1": {"title": "a"}, "K-1": {"title": "b"}}}',
    '{"cards": {"K-1": {"title": "a", "title": "b"}}}',
])
def test_a_plain_layer_with_a_duplicate_key_is_refused_naming_it(text):
    with pytest.raises(ValueError, match=r"^plain: duplicate key '(K-1|title)' in a JSON object$"):
        validate_plain_layer(text, _export())


def test_the_duplicate_key_hook_names_the_key_at_any_depth():
    assert json.loads('{"a": {"b": 1}, "c": [{"d": 2}]}', object_pairs_hook=no_duplicate_keys) \
        == {"a": {"b": 1}, "c": [{"d": 2}]}
    with pytest.raises(ValueError, match=r"duplicate key 'd' in a JSON object"):
        json.loads('{"c": [{"d": 1, "d": 2}]}', object_pairs_hook=no_duplicate_keys)


# ── metadata ─────────────────────────────────────────────────────────────────

TOPIC = "Orders <b>&</b> \"quotes\" 'single' \\ back $x `tick`\nline2"


def test_metadata_is_escaped_as_html_text_in_markup():
    page = build_triage_page(_export(), SKELETON, topic=TOPIC, project_slug="p<1>",
                             context="ctx & more", lede="<i>lede</i>", date="2026-10-14")
    escaped = ("Orders &lt;b&gt;&amp;&lt;/b&gt; &quot;quotes&quot; &#x27;single&#x27; "
               "\\ back $x `tick`\nline2")
    assert f"<title>Triage {escaped}</title>" in page
    assert f"<h1>Triage {escaped}</h1>" in page
    assert '<div class="eyebrow">p&lt;1&gt; · ctx &amp; more · 2026-10-14</div>' in page
    assert '<p class="lede">&lt;i&gt;lede&lt;/i&gt;</p>' in page


def test_the_meta_topic_reads_back_exactly_with_its_whitespace_collapsed():
    meta = _data(build_triage_page(_export(), SKELETON, topic=TOPIC))["meta"]
    assert meta == {"topic": " ".join(TOPIC.split()), "project": "proj-a"}


def _header(page: str, stamp: str = "2026-10-14 09:30") -> str:
    """The header line the page writes: text.header filled from the block."""
    data = _data(page)
    return fmt(data["strings"]["text.header"], topic=data["meta"]["topic"],
               project=data["meta"]["project"], stamp=stamp, rubric=data["rubric"])


SEPARATORS = ["\n", "\r\n", "\r", " ", " ", "\x85", "\x0b", "\x0c", "\x1c",
              "\t \n  "]


@pytest.mark.parametrize("sep", SEPARATORS)
@pytest.mark.parametrize("via", ["cycle topic", "--topic"])
def test_a_topic_over_several_lines_gives_a_one_line_header_the_parser_skips(sep, via):
    """K-33 (b), producer → parser: the header built from the block holds
    the topic on ONE line, so the pasted text parses; HTML keeps the topic
    as given and the export (the stored topic) is untouched."""
    topic = f"review{sep}of X{sep}"
    export = _export(cycle={"topic": topic})
    page = build_triage_page(export, SKELETON, **({"topic": topic} if via == "--topic" else {}))
    header = _header(page)
    assert header == "Triage review of X (proj-a) — decyzje ownera (2026-10-14 09:30), rubric v2:"
    assert len(header.splitlines()) == 1
    batch = parse_decision_batch(f"{header}\nK-1: Fix teraz · wariant (a)", cards=export["cards"])
    assert batch["decisions"] == {"K-1": {"dec": "fix", "opt": "a", "note": None}}
    assert f"<h1>Triage {topic}</h1>" in page  # HTML context: as given
    assert export["cycle"]["topic"] == topic


def test_without_the_collapse_the_header_would_break_the_parser():
    """The guard the collapse removes: a topic line break inside the header
    leaves neither line a header."""
    with pytest.raises(ValueError, match="line 1: not a decision line"):
        parse_decision_batch("Triage review\nof X (proj-a) — decyzje ownera (s), rubric v2:\n"
                             "K-1: fix", cards=_export()["cards"])


@pytest.mark.parametrize("field", ["topic", "project_slug", "context", "lede", "date"])
def test_metadata_must_be_text(field):
    with pytest.raises(ValueError, match=f"{field} must be a string"):
        build_triage_page(_export(), SKELETON, **{field: 5})


def test_defaults_come_from_the_export_not_the_clock():
    page = build_triage_page(_export(cycle={"scope": None}), SKELETON)
    assert "<title>Triage review of X</title>" in page
    assert '<div class="eyebrow">proj-a · rev-1 · 2026-10-12</div>' in page
    assert ('<p class="lede">1 karta · rubric v2 · cykl rev-1. Klasa karty jest rekomendacją '
            'wyliczoną z pól rubryki, nie decyzją; decyzja (Fix teraz / Zweryfikuj / '
            'Backlog → dct / Odrzuć / Odnotuj / Do dyskusji) należy do ownera.</p>') in page
    english = build_triage_page(_export(cycle={"language": "en"}), SKELETON)
    assert '<p class="lede">1 card · rubric v2 · cycle rev-1. A card' in english
    assert _data(english)["strings"] == strings("en")
    scoped = build_triage_page(_export(cycle={"scope": "abc..def"}), SKELETON)
    assert '<div class="eyebrow">proj-a · abc..def · 2026-10-12</div>' in scoped


def test_a_closed_cycle_is_dated_by_its_close():
    export = _export(closed={"date": "2026-10-14", "source": "chat", "rubric": 2,
                             "notes": [], "answers": {}})
    assert "· 2026-10-14</div>" in build_triage_page(export, SKELETON)


@pytest.mark.parametrize(("n", "noun"), [
    (0, "kart"), (1, "karta"), (2, "karty"), (4, "karty"), (5, "kart"), (12, "kart"),
    (14, "kart"), (22, "karty"), (25, "kart"), (112, "kart"),
])
def test_the_default_lede_counts_the_cards(n, noun):
    export = _export(cards=[{}] * n)
    assert default_lede(export).startswith(f"{n} {noun} · rubric v2 · cykl rev-1. ")


# ── storage key (K-5) ────────────────────────────────────────────────────────


def _storage_key(page: str) -> str:
    return _data(page)["storageKey"]


def test_the_storage_key_names_project_cycle_id_and_code():
    assert _storage_key(build_triage_page(_export(), SKELETON)) == "triage-proj-a-rev-1-c7-v1"


def test_codes_that_fold_alike_get_different_keys_through_the_cycle_id():
    a = build_triage_page(_export(cycle={"id": 3, "code": "Rev-A"}), SKELETON)
    b = build_triage_page(_export(cycle={"id": 4, "code": "rev a"}), SKELETON)
    assert (_storage_key(a), _storage_key(b)) == ("triage-proj-a-rev-a-c3-v1",
                                                  "triage-proj-a-rev-a-c4-v1")


@pytest.mark.parametrize(("one", "other"), [
    # (project, cycle id, code): with the id in the middle both pairs gave
    # one key — "triage-p-c1-c2-x-v1" and "triage-p-c1-c2-v1"
    (("p", 1, "c2-x"), ("p-c1", 2, "x")),
    (("p", 1, "c2"), ("p-c1", 2, "!!!")),
])
def test_the_pairs_that_collided_with_the_id_in_the_middle_get_different_keys(one, other):
    """K-34: the immutable id at the unambiguous end — slugs may hold '-'
    and 'c<digits>', the id is always the last segment before -v1."""
    keys = [
        _storage_key(build_triage_page(
            _export(cycle={"project": project, "id": cycle_id, "code": code}), SKELETON))
        for project, cycle_id, code in (one, other)
    ]
    assert keys[0] != keys[1], keys
    for key, (_project, cycle_id, _code) in zip(keys, (one, other), strict=True):
        assert re.fullmatch(rf"triage-[a-z0-9-]+-c{cycle_id}-v1", key), key
    assert keys == (["triage-p-c2-x-c1-v1", "triage-p-c1-x-c2-v1"] if one[2] == "c2-x"
                    else ["triage-p-c2-c1-v1", "triage-p-c1-c2-v1"])


@pytest.mark.parametrize(("project", "code", "parts"), [
    ("proj-a", "Przegląd ŻÓŁW #2", {"project": "proj-a", "topic": "przeglad-zow-2-c7"}),
    ("proj-a", "!!!", {"project": "proj-a", "topic": "c7"}),
    ("My Project", "r1", {"project": "my-project", "topic": "r1-c7"}),
    ("łłł", "r1", {"project": "project", "topic": "r1-c7"}),
])
def test_storage_key_parts_are_slugs(project, code, parts):
    got = storage_key_parts(_export(cycle={"project": project, "code": code}))
    assert got == parts
    assert all(re.fullmatch(r"[a-z0-9-]+", v) for v in got.values())


# ── from the ledger ──────────────────────────────────────────────────────────


def test_a_page_built_from_a_real_export_round_trips_the_ledger(engine):
    """Bidirectional: what export_triage produces, the builder embeds and
    a reader parses back to the same values — open, then closed."""
    create_project(engine, "proj-a", "A")
    cycle_id = open_triage(engine, "proj-a", "rev-1", HOSTILE, "me")["cycle_id"]
    record_findings(engine, cycle_id, [{
        "title": HOSTILE, "fp": "x violated at y by z", "S": 2, "O": 2, "E": 2, "K": "S",
        "origin": "diff", "type": "correctness", "src": "codex", "reviewers": ["codex"],
        "opts": [{"k": "a", "t": "{{TEMAT}}", "rec": True, "root": True}],
    }])
    suggest_findings(engine, cycle_id, "Codex", {"K-1": {"dec": "fix", "note": HOSTILE}})
    open_page = build_triage_page(export_triage(engine, cycle_id), SKELETON)
    export = export_triage(engine, cycle_id)
    for key in ("cards", "participants", "proposals", "dependencies", "decided", "digest"):
        assert _data(open_page)[key] == export[key], key
    assert _data(open_page)["lanes"] is True
    assert _data(open_page)["closed"] is None
    assert _storage_key(open_page) == f"triage-proj-a-rev-1-c{cycle_id}-v1"

    decide_findings(engine, cycle_id, {"K-1": {"dec": "fix", "opt": "a", "note": HOSTILE}},
                    decided_by="owner", decision_source="chat")
    close_triage(engine, cycle_id, source="chat")
    closed = export_triage(engine, cycle_id)
    closed_page = build_triage_page(closed, SKELETON)
    assert _data(closed_page)["closed"] == closed["closed"]
    assert "<" not in _block(closed_page)


# ── producer → parser: the shipped page's buildDecisionText (node) ──────────

# #991 Q1: the producer under test is the SHIPPED template's own pure region
# (between its <decision-text> markers: buildDecisionText, actingDependencies,
# ordered), run from the built page — never a copy — with the page data of
# the page's own block, exactly as the page's generate() passes it.


def _region(page: str, name: str = "decision-text") -> str:
    start = page.index(f"// <{name}>")
    return page[start:page.index(f"// </{name}>")]


def _node(page: str, tail: str, tmp_path, region: str = "decision-text") -> str:
    """Run the page's pure `region` followed by `tail` in node → its stdout."""
    node = shutil.which("node")
    if node is None:
        pytest.skip("node not installed")
    script = tmp_path / "region.js"
    script.write_text(_region(page, region) + "\n" + tail, encoding="utf-8")
    run = subprocess.run([node, str(script)], capture_output=True, text=True, check=False)
    assert run.returncode == 0, run.stderr
    return run.stdout


def _shipped_page(export: dict, *, preview: bool = False) -> str:
    return build_triage_page(export, SHIPPED_TEMPLATE.read_text(encoding="utf-8"),
                             preview=preview)


def _input(page: str, answers: dict, stamp: str = "2026-10-21 10:00") -> dict:
    """buildDecisionText's input as the page's generate() passes it, from the
    page's own block and the form `answers`."""
    block = _data(page)
    proposers = ", ".join(p["label"] for p in block["participants"] or []
                          if p["role"] == "counter" and not p["withdrawn"])
    return {"cards": block["cards"], "answers": answers, "proposals": block["proposals"] or {},
            "participants": block["participants"] or [],
            "dependencies": block["dependencies"] or [], "decided": block["decided"] or {},
            "lanes": block["lanes"], "digest": block["digest"] or "", "proposers": proposers,
            "strings": block["strings"], "rubric": block["rubric"], "stamp": stamp,
            "topic": block["meta"]["topic"], "project": block["meta"]["project"],
            "preview": block["preview"]}


# JS after the region, given INPUT: an answer whose `acc` is a position (see
# _sig) gets the signature the page's own positionSig stores for it.
_SIGN_ACCEPTANCES = """
function signed(input) {
  Object.keys(input.answers).forEach(function (id) {
    const st = input.answers[id]; if (!isMap(st.acc)) return;
    const c = input.cards.find(function (x) { return x.id === id; });
    const p = positions(c).find(function (q) {
      return q.dec === st.acc.dec && (q.opt || '') === (st.acc.opt || '') && JSON.stringify(q.by) === JSON.stringify(st.acc.by);
    });
    st.acc = p ? positionSig(id, p, input.proposals, input.participants) : 'no such position';
  });
  return input;
}
"""


def _decision_text(export: dict, answers: dict, tmp_path, *, stamp="2026-10-21 10:00",
                   preview: bool = False) -> str:
    """The decision text the shipped page (its layout preview with
    `preview`) writes for the form `answers` ({"K-n": {dec, opt, note,
    acc}}, acc as _sig gives it) of `export`, run in node."""
    page = _shipped_page(export, preview=preview)
    data = _input(page, answers, stamp)
    return _node(page, _SIGN_ACCEPTANCES + f"const INPUT = signed({json.dumps(data)});\n"
                 "process.stdout.write(buildDecisionText(INPUT));\n", tmp_path)


def _sig(position: dict) -> dict:
    """The acceptance of `position` in a form answer: _decision_text and the
    region runs below turn it into the page's own positionSig of it."""
    return {"dec": position["dec"], "opt": position["opt"], "by": position["by"]}


def _position(export: dict, key: str, by: str) -> dict:
    card = next(c for c in export["cards"] if c["id"] == key)
    return next(p for p in card["positions"] if by in p["by"])


def _ledger_cycle(engine, topic="review of X", language="pl"):
    """proj-a / rev-1 with K-1 (options a, b), K-2 (option a) and K-3 (none)."""
    create_project(engine, "proj-a", "A")
    cycle_id = open_triage(engine, "proj-a", "rev-1", topic, "me", language=language)["cycle_id"]
    base = {"S": 1, "O": 1, "E": 1, "K": "S", "origin": "diff", "type": "correctness",
            "src": "codex"}
    record_findings(engine, cycle_id, [
        {**base, "title": "one", "fp": "f1",
         "opts": [{"k": "a", "t": "a", "rec": True, "root": True}, {"k": "b", "t": "b"}]},
        {**base, "title": "two", "fp": "f2", "opts": [{"k": "a", "t": "a", "rec": True}]},
        {**base, "title": "three", "fp": "f3"},
    ])
    return cycle_id


def _stored(engine, cycle_id):
    with engine.connect() as conn:
        rows = conn.execute(sa.select(findings).where(findings.c.cycle_id == cycle_id)
                            .order_by(findings.c.seq)).mappings().all()
    return {f"K-{r['seq']}": (r["decision"], r["decision_opt"], r["decision_note"],
                              r["decided_by"], r["decision_text_origin"]) for r in rows}


def _basis(engine, cycle_id):
    with engine.connect() as conn:
        rows = conn.execute(sa.select(findings.c.seq, findings.c.decision_basis)
                            .where(findings.c.cycle_id == cycle_id)).all()
    return {f"K-{seq}": basis for seq, basis in rows}


OWNER = {"decided_by": "owner", "decision_source": "chat 2026-10-14"}
EMPTY = {"dec": "", "opt": "", "note": ""}


@pytest.mark.slow
@pytest.mark.parametrize("lang", ["pl", "en"])
class TestGeneratedTextIsDecided:
    def test_an_untouched_card_is_skipped_and_keeps_its_earlier_decision(
            self, engine, tmp_path, lang):
        """K-31: K-2 was decided earlier; the owner leaves it blank in the
        form — its line carries the no-decision label, it is skipped, its
        stored decision survives; K-1 / K-3 are written."""
        words = strings(lang)
        cycle_id = _ledger_cycle(engine, language=lang)
        decide_findings(engine, cycle_id, {"K-2": {"dec": "backlog", "note": "earlier"}},
                        decided_by="owner", decision_source="chat 2026-10-13")
        text = _decision_text(export_triage(engine, cycle_id),
                              {"K-1": {"dec": "fix", "opt": "b", "note": "  tak,\n (b)  "},
                               "K-2": EMPTY, "K-3": {**EMPTY, "dec": "note"}}, tmp_path)
        assert f"K-2: {words['decision.none']}" in text.splitlines()

        out = decide_findings_from_text(engine, cycle_id, text, **OWNER)

        assert (out["decided"], out["undecided"], out["skipped"]) == (2, [], ["K-2"])
        stored = _stored(engine, cycle_id)
        assert stored["K-1"] == ("fix", "b", "tak, (b)", "owner", None)
        assert stored["K-2"] == ("backlog", None, "earlier", "owner", None)
        assert stored["K-3"][:2] == ("note", None)
        assert _basis(engine, cycle_id) == {"K-1": "own", "K-2": "own", "K-3": "own"}

    @pytest.mark.parametrize("dec", ["fix", "verify", "backlog", "reject", "note", "discuss"])
    def test_every_decision_round_trips(self, engine, tmp_path, lang, dec):
        cycle_id = _ledger_cycle(engine, language=lang)
        text = _decision_text(export_triage(engine, cycle_id),
                              {"K-1": {"dec": dec, "opt": "b", "note": "n"}}, tmp_path)
        assert f"K-1: {strings(lang)['decision.' + dec]}" in text
        out = decide_findings_from_text(engine, cycle_id, text, **OWNER)
        assert out["decided"] == 1
        assert _stored(engine, cycle_id)["K-1"][:3] == (dec, "b", "n")

    def test_a_note_without_a_decision_refuses_the_whole_text(self, engine, tmp_path, lang):
        words = strings(lang)
        cycle_id = _ledger_cycle(engine, language=lang)
        text = _decision_text(export_triage(engine, cycle_id),
                              {"K-1": {"dec": "fix", "opt": "a", "note": ""},
                               "K-2": {**EMPTY, "opt": "a", "note": "jeszcze nie wiem"},
                               "K-3": EMPTY}, tmp_path)
        line = text.splitlines().index(
            f"K-2: {words['decision.none']} · {words['text.variant']} (a) · "
            f"{words['text.notes']}: jeszcze nie wiem") + 1
        with pytest.raises(ValueError, match=rf"line {line} \(K-2\): K-2 has a note but no"):
            decide_findings_from_text(engine, cycle_id, text, **OWNER)
        assert all(v[0] is None for v in _stored(engine, cycle_id).values())

    def test_an_untouched_form_decides_nothing(self, engine, tmp_path, lang):
        cycle_id = _ledger_cycle(engine, language=lang)
        text = _decision_text(export_triage(engine, cycle_id), {}, tmp_path)
        out = decide_findings_from_text(engine, cycle_id, text, **OWNER)
        assert out == {"decided": 0, "undecided": [1, 2, 3], "parsed": 0,
                       "skipped": ["K-1", "K-2", "K-3"],
                       "auto_reverted": [], "auto_skipped": []}

    def test_the_text_is_version_2_bound_to_the_pages_digest(self, engine, tmp_path, lang):
        """§6.1: header, then the page line '<page word>: v2 <digest>' of the
        export the page was built from; a page built before a change of the
        cycle is refused as a whole."""
        words = strings(lang)
        cycle_id = _ledger_cycle(engine, language=lang)
        export = export_triage(engine, cycle_id)
        text = _decision_text(export, {"K-1": {"dec": "fix", "opt": "a", "note": ""}}, tmp_path)
        assert text.splitlines()[1] == f"{words['text.page']}: v2 {export['digest']}"
        verify_finding(engine, cycle_id, "K-1", "reproduced", "red test", "me")
        with pytest.raises(ValueError, match="the cycle changed since this page was built"):
            decide_findings_from_text(engine, cycle_id, text, **OWNER)

    def test_accepted_positions_carry_the_voices_notes_and_the_owners_comment(
            self, engine, tmp_path, lang):
        """D1, §6.1 item 2: three voices (the coordinator `me`, Codex,
        Gemini). K-1 agreed — accepted as is; K-2 disputed — Gemini's
        position accepted with a comment (accepted with changes); K-3 an
        acceptance the owner then changed by hand — his own decision. The
        starting-point line names the counter voices and lands verbatim in
        decision_text_origin."""
        words = strings(lang)
        cycle_id = _ledger_cycle(engine, topic="review\r\nof X", language=lang)
        suggest_findings(engine, cycle_id, "Codex", {
            "K-1": {"dec": "note", "opt": "a", "note": "c1"},
            "K-2": {"dec": "backlog", "note": "later"},
            "K-3": {"dec": "note"}})
        tricky = "Nie — [x] · uwagi: inaczej · notes: also"
        suggest_findings(engine, cycle_id, "Gemini", {
            "K-1": {"dec": "note", "opt": "a"},
            "K-2": {"dec": "fix", "opt": "a", "note": tricky},
            "K-3": {"dec": "note"}})
        export = export_triage(engine, cycle_id)
        k1, k2, k3 = (_position(export, "K-1", "Codex"), _position(export, "K-2", "Gemini"),
                      _position(export, "K-3", "Codex"))
        assert k1["by"] == ["me", "Codex", "Gemini"] and k2["by"] == ["Gemini"]
        text = _decision_text(export, {
            "K-1": {"dec": "note", "opt": "a", "note": "", "acc": _sig(k1)},
            "K-2": {"dec": "fix", "opt": "a", "note": "mine", "acc": _sig(k2)},
            "K-3": {"dec": "reject", "opt": "", "note": "", "acc": _sig(k3)}}, tmp_path)
        lines = text.splitlines()
        assert lines[0].startswith("Triage review of X (proj-a) — ")  # K-33: one header line
        prefill = lines[1]
        assert prefill.startswith(words["text.prefill_prefix"] + " ")
        assert "Codex, Gemini" in prefill
        assert f"[{words['text.accepted']}]" in lines[3] and f"[{words['text.accepted']}]" in lines[4]
        assert f"[{words['text.accepted']}]" not in lines[5]

        out = decide_findings_from_text(engine, cycle_id, text, **OWNER)

        assert out["decided"] == 3
        stored = _stored(engine, cycle_id)
        accept = words["response.accept_tag"]
        assert stored["K-1"] == (
            "note", "a", f"{accept.replace('{by}', 'me, Codex, Gemini')} Codex: c1", "owner",
            prefill)
        assert stored["K-2"] == (
            "fix", "a",
            f"{accept.replace('{by}', 'Gemini')} Gemini: {tricky} {words['text.owner_comment']} mine",
            "owner", prefill)
        assert stored["K-3"] == ("reject", None, None, "owner", prefill)
        assert _basis(engine, cycle_id) == {"K-1": "accepted", "K-2": "accepted", "K-3": "own"}

    def test_an_automatic_note_names_every_acting_source(self, engine, tmp_path, lang):
        """§6.1 item 3, D3, E4: two moot dependencies point at K-3. K-1 has
        variant (a) selected without a decision, K-2 is decided fix (a) on the
        page: both act, so K-3 is noted automatically naming both; K-1 stays
        undecided (its line is skipped)."""
        words = strings(lang)
        cycle_id = _ledger_cycle(engine, language=lang)
        set_dependencies(engine, cycle_id, [
            {"first": "K-1", "opt": "a", "then": ["K-3"], "effect": "moot", "why": "w1",
             "text": "t1"},
            {"first": "K-2", "opt": "a", "then": ["K-3"], "effect": "moot", "why": "w2",
             "text": "t2"}], "me")
        text = _decision_text(export_triage(engine, cycle_id), {
            "K-1": {**EMPTY, "opt": "a"}, "K-2": {"dec": "fix", "opt": "a", "note": ""}},
            tmp_path)
        assert f"K-3: {words['decision.note']} [{words['text.auto']} K-1 (a), K-2 (a)]" \
            in text.splitlines()

        out = decide_findings_from_text(engine, cycle_id, text, **OWNER)

        assert (out["decided"], out["skipped"]) == (2, ["K-1"])
        assert _stored(engine, cycle_id)["K-3"][:2] == ("note", None)
        assert _basis(engine, cycle_id) == {"K-1": None, "K-2": "own", "K-3": "auto"}

    def test_a_source_the_ledger_holds_as_rejected_does_not_act(self, engine, tmp_path, lang):
        """§5 `decided`, E2: K-1 is rejected in the ledger; the owner only
        selects its variant (a) on the page — the dependency does not act,
        so K-2 is not noted and the text is accepted. With K-1 held as fix
        it acts."""
        words = strings(lang)
        cycle_id = _ledger_cycle(engine, language=lang)
        set_dependencies(engine, cycle_id, [
            {"first": "K-1", "opt": "a", "then": ["K-2"], "effect": "moot", "why": "w",
             "text": "t"}], "me")
        decide_findings(engine, cycle_id, {"K-1": {"dec": "reject"}}, **OWNER)
        form = {"K-1": {**EMPTY, "opt": "a"}}
        text = _decision_text(export_triage(engine, cycle_id), form, tmp_path)
        assert f"[{words['text.auto']}" not in text
        decide_findings_from_text(engine, cycle_id, text, **OWNER)
        assert _stored(engine, cycle_id)["K-2"][0] is None

        decide_findings(engine, cycle_id, {"K-1": {"dec": "fix", "opt": "a"}}, **OWNER)
        text = _decision_text(export_triage(engine, cycle_id), form, tmp_path)
        assert f"K-2: {words['decision.note']} [{words['text.auto']} K-1 (a)]" in text
        decide_findings_from_text(engine, cycle_id, text, **OWNER)
        assert _basis(engine, cycle_id)["K-2"] == "auto"
        assert _stored(engine, cycle_id)["K-1"][:2] == ("fix", "a")

    def test_an_automatic_note_never_replaces_an_answer_in_the_ledger(
            self, engine, tmp_path, lang):
        """§6.1, E5: K-2 holds the owner's backlog; the page does not note
        it automatically — its line is skipped and the answer stays."""
        words = strings(lang)
        cycle_id = _ledger_cycle(engine, language=lang)
        set_dependencies(engine, cycle_id, [
            {"first": "K-1", "opt": "a", "then": ["K-2"], "effect": "moot", "why": "w",
             "text": "t"}], "me")
        decide_findings(engine, cycle_id, {"K-2": {"dec": "backlog", "note": "mine"}}, **OWNER)
        text = _decision_text(export_triage(engine, cycle_id),
                              {"K-1": {**EMPTY, "opt": "a"}}, tmp_path)
        assert f"K-2: {words['decision.none']}" in text.splitlines()
        out = decide_findings_from_text(engine, cycle_id, text, **OWNER)
        assert out["auto_skipped"] == []
        assert _stored(engine, cycle_id)["K-2"][:3] == ("backlog", None, "mine")


# ── the dependency rule: one table, both implementations (§4.3) ──────────────

# (name, dependencies as (id, first, opt, then, effect), state {seq: {opt,
# decision}}, acting {then: [dependency ids]}).
DEPENDENCY_CASES = [
    ("an undecided source with the trigger acts", [(1, 1, "a", 2, "moot")],
     {1: {"opt": "a"}}, {2: [1]}),
    ("another variant does not act", [(1, 1, "a", 2, "moot")], {1: {"opt": "b"}}, {}),
    ("no variant selected does not act", [(1, 1, "a", 2, "moot")],
     {1: {"decision": "fix"}}, {}),
    ("a source decided fix acts", [(1, 1, "a", 2, "moot")],
     {1: {"opt": "a", "decision": "fix"}}, {2: [1]}),
    ("a source decided verify acts", [(1, 1, "a", 2, "moot")],
     {1: {"opt": "a", "decision": "verify"}}, {2: [1]}),
    *[(f"a source decided {dec} does not act", [(1, 1, "a", 2, "moot")],
       {1: {"opt": "a", "decision": dec}}, {}) for dec in ("reject", "backlog", "note", "discuss")],
    ("an info dependency never acts", [(1, 1, "a", 2, "info")], {1: {"opt": "a"}}, {}),
    ("two sources on one dependent both act (D3)",
     [(1, 1, "a", 3, "moot"), (2, 2, "b", 3, "moot")], {1: {"opt": "a"}, 2: {"opt": "b"}},
     {3: [1, 2]}),
    ("two sources on one dependent, one triggered",
     [(1, 1, "a", 3, "moot"), (2, 2, "b", 3, "moot")], {1: {"opt": "a"}, 2: {"opt": "a"}},
     {3: [1]}),
    ("a dependent noted automatically does not act on its own dependents",
     [(1, 1, "a", 2, "moot"), (2, 2, "a", 3, "moot")], {1: {"opt": "a"}, 2: {"opt": "a"}},
     {2: [1]}),
    ("a dependent whose source does not act acts itself",
     [(1, 1, "a", 2, "moot"), (2, 2, "a", 3, "moot")], {2: {"opt": "a"}}, {3: [2]}),
    ("a dependent holding fix is judged by it and acts",
     [(1, 1, "a", 2, "moot"), (2, 2, "a", 3, "moot")],
     {1: {"opt": "a"}, 2: {"opt": "a", "decision": "fix"}}, {2: [1], 3: [2]}),
    ("a dependent holding reject is judged by it and does not act",
     [(1, 1, "a", 2, "moot"), (2, 2, "a", 3, "moot")],
     {1: {"opt": "a"}, 2: {"opt": "a", "decision": "reject"}}, {2: [1]}),
    ("topological order, not the order of the seqs or of the input",
     [(1, 3, "a", 2, "moot"), (2, 2, "a", 1, "moot")], {3: {"opt": "a"}, 2: {"opt": "a"}},
     {2: [1]}),
    ("one source with two triggers acts through the selected one",
     [(1, 1, "a", 2, "moot"), (2, 1, "b", 2, "moot")], {1: {"opt": "b"}}, {2: [2]}),
    ("a diamond: both middles decided toward their variant act on the end",
     [(1, 1, "a", 2, "moot"), (2, 1, "a", 3, "moot"), (3, 2, "a", 4, "moot"),
      (4, 3, "b", 4, "moot")],
     {1: {"opt": "a"}, 2: {"opt": "a", "decision": "fix"}, 3: {"opt": "b", "decision": "verify"}},
     {2: [1], 3: [2], 4: [3, 4]}),
    ("a diamond: middles noted automatically leave the end alone",
     [(1, 1, "a", 2, "moot"), (2, 1, "a", 3, "moot"), (3, 2, "a", 4, "moot"),
      (4, 3, "b", 4, "moot")],
     {1: {"opt": "a"}, 2: {"opt": "a"}, 3: {"opt": "b"}}, {2: [1], 3: [2]}),
]


def _python_acting(deps, state) -> dict:
    rows = [{"id": i, "first": f, "opt": o, "then": t, "effect": e} for i, f, o, t, e in deps]
    acting = triage_derive.acting_dependencies(
        rows, {seq: {"opt": s.get("opt"), "decision": s.get("decision")}
               for seq, s in state.items()})
    return {then: [d["id"] for d in ds] for then, ds in acting.items()}


@pytest.mark.slow
def test_the_page_and_the_core_apply_one_dependency_rule(tmp_path):
    """#1145 (7): actingDependencies of the shipped page and
    triage_derive.acting_dependencies give the table's result on every case
    — the page sees K-n ids, the core seqs."""
    cases = [{"deps": [{"id": i, "first": f"K-{f}", "opt": o, "then": f"K-{t}", "effect": e}
                       for i, f, o, t, e in deps],
              "state": {f"K-{seq}": {"opt": s.get("opt"), "decision": s.get("decision")}
                        for seq, s in state.items()}}
             for _name, deps, state, _expected in DEPENDENCY_CASES]
    out = json.loads(_node(_shipped_page(_export()), f"const CASES = {json.dumps(cases)};\n"
                           "process.stdout.write(JSON.stringify(CASES.map(function (c) {\n"
                           "  const a = actingDependencies(c.deps, c.state); const out = {};\n"
                           "  Object.keys(a).forEach(function (k) { out[k] = a[k].map(function (d)"
                           " { return d.id; }); });\n  return out; })));\n", tmp_path))
    for (name, deps, state, expected), page in zip(DEPENDENCY_CASES, out, strict=True):
        assert _python_acting(deps, state) == expected, name
        assert page == {f"K-{then}": ids for then, ids in expected.items()}, name


# ── lane order (D4) ──────────────────────────────────────────────────────────


@pytest.mark.slow
def test_the_page_orders_cards_by_lane_and_tick_rows_by_k_n(tmp_path):
    """D4 order; within a tick-off lane by K-n, elsewhere class order; a
    source pulled in front of its dependent is shown in the dependent's
    lane, its own lane unchanged; without lanes the class order."""
    def card(seq, lane, S=1):
        return {**_export()["cards"][0], "id": f"K-{seq}", "S": S, "O": 2, "E": 2, "lane": lane}
    cards = [card(1, "incomplete"), card(9, "agreed_fix"), card(3, "agreed_fix", S=2),
             card(4, "key"), card(5, "agreed_other"), card(6, "dispute"),
             card(7, "key_agreed"), card(8, "dispute", S=2)]
    deps = [{"first": "K-5", "opt": "a", "then": "K-6", "effect": "moot", "why": "", "text": ""}]
    out = json.loads(_node(_shipped_page(_export()), f"const CARDS = {json.dumps(cards)};\n"
                           f"const DEPS = {json.dumps(deps)};\n"
                           "const a = ordered(CARDS, true, []); const b = ordered(CARDS, true, DEPS);"
                           " const c = ordered(CARDS, false, DEPS);\n"
                           "const ids = function (o) { return o.list.map(function (x) { return x.id; }); };\n"
                           "process.stdout.write(JSON.stringify([ids(a), ids(b), b.shown, ids(c),"
                           " LANE_ORDER]));\n",
                           tmp_path))
    plain, pulled, shown, by_class, lane_order = out
    assert tuple(lane_order) == triage_derive.LANE_ORDER
    assert plain == ["K-4", "K-8", "K-6", "K-7", "K-5", "K-3", "K-9", "K-1"]
    assert pulled == ["K-4", "K-8", "K-5", "K-6", "K-7", "K-3", "K-9", "K-1"]
    assert shown == {"K-5": "dispute"}
    assert by_class == ["K-3", "K-8", "K-1", "K-9", "K-4", "K-5", "K-6", "K-7"]


# ── "hide decided" grace (owner decision 2026-12-10) ─────────────────────────

# Steps: decide / undecide / edit (a change that leaves it decided, e.g.
# typing a comment) as the page's refresh reports them; expire (the 4 s
# countdown ends); inside / outside (a click or focus in or out of the card);
# on / on_focused / off (the toggle, the card holding focus or not). After
# each step: is the card visible? (True = shown.)
GRACE_CASES = [
    (("decided by the owner, a bulk action or a dependency, then left alone: shown through "
      "the grace, hidden when it ends"), True, ["decide", "expire"], [True, False]),
    ("a click inside holds it past the grace while typing; a click outside hides it", True,
     ["decide", "inside", "expire", "edit", "edit", "expire", "outside"],
     [True, True, True, True, True, True, False]),
    ("an interaction elsewhere does not stop the countdown", True,
     ["decide", "outside", "expire"], [True, True, False]),
    ("a change that leaves it decided neither restarts nor stops the countdown", True,
     ["decide", "edit", "expire"], [True, True, False]),
    ("undecided during the grace it just stays", True,
     ["decide", "undecide", "expire", "outside"], [True, True, True, True]),
    ("decided again after that: a new grace", True,
     ["decide", "undecide", "decide", "expire"], [True, True, True, False]),
    ("undecided while held it stays, decided again it counts down anew", True,
     ["decide", "inside", "undecide", "decide", "expire"], [True, True, True, True, False]),
    ("a click inside a card already hidden does not bring it back", True,
     ["decide", "expire", "inside"], [True, False, False]),
    ("the toggle off cancels the pending hide; on again hides it at once", True,
     ["decide", "off", "expire", "on"], [True, True, True, False]),
    ("the toggle off releases a held card; on again hides it", True,
     ["decide", "inside", "off", "on"], [True, True, True, False]),
    ("with hiding off a decision starts no grace: turning it on hides at once", False,
     ["decide", "expire", "on"], [True, True, False]),
    ("turning it on keeps the decided card holding focus until focus leaves", False,
     ["decide", "on_focused", "expire", "edit", "outside"], [True, True, True, True, False]),
    ("turning it on with focus in an undecided card hides nothing and holds nothing", False,
     ["on_focused", "decide", "expire"], [True, True, False]),
]


@pytest.mark.slow
def test_a_card_decided_with_hiding_on_stays_for_the_grace_and_while_held(tmp_path):
    """Owner decision 2026-12-10: the shipped page's nextGrace drives each
    step; a card is hidden exactly when hiding is on, it is decided and it
    has no grace — the CSS rule asserted below — and a grace (the "about to
    be hidden" mark) exists only on a decided card while hiding is on."""
    page = _shipped_page(_export())
    assert "body.hide-done .card.decided:not([data-grace]) { display: none; }" in page
    runs = [{"hide": hide, "steps": steps} for _name, hide, steps, _expected in GRACE_CASES]
    out = json.loads(_node(page, f"const RUNS = {json.dumps(runs)};\n"
                           "process.stdout.write(JSON.stringify({ ms: HIDE_GRACE_MS, runs: RUNS.map(function (r) {\n"
                           "  let g = ''; let d = false; let hide = r.hide;\n"
                           "  return r.steps.map(function (step) {\n"
                           "    if (['decide', 'undecide', 'edit'].indexOf(step) >= 0) {\n"
                           "      const was = d; d = step === 'edit' ? d : step === 'decide';\n"
                           "      g = nextGrace(g, { type: 'sync', was: was, decided: d, hide: hide });\n"
                           "    } else if (['on', 'on_focused', 'off'].indexOf(step) >= 0) {\n"
                           "      hide = step !== 'off';\n"
                           "      g = nextGrace(g, { type: 'toggle', hide: hide, decided: d,"
                           " focused: step === 'on_focused' });\n"
                           "    } else g = nextGrace(g, { type: step });\n"
                           "    return [g, d, hide];\n"
                           "  }); }) }));\n", tmp_path, region="hide-grace"))
    assert out["ms"] == 4000
    for (name, _hide, _steps, expected), run in zip(GRACE_CASES, out["runs"], strict=True):
        visible = [not (hide and decided and not grace) for grace, decided, hide in run]
        assert visible == expected, (name, run)
        assert all(hide and decided for grace, decided, hide in run if grace), (name, run)


# ── the shipped template ─────────────────────────────────────────────────────


def test_a_page_built_from_the_shipped_template_starts_with_the_html_doctype():
    """Artifact publishers sniff the first bytes: without the doctype the
    built file is classified text/plain and refused (#1151)."""
    page = build_triage_page(_export(), SHIPPED_TEMPLATE.read_text(encoding="utf-8"))
    assert page.startswith("<!DOCTYPE html>\n")


def test_the_shipped_page_carries_the_export_in_its_block():
    export = _export()
    export["cards"][0]["title"] = HOSTILE
    page = build_triage_page(export, SHIPPED_TEMPLATE.read_text(encoding="utf-8"))
    assert _data(page)["cards"] == export["cards"]
    assert "<" not in _block(page)


class _Loads(HTMLParser):
    """What a browser requests for the markup alone, before any script runs:
    (tag, URL) of every resource attribute and of every url() / @import in CSS.
    A link the reader follows (a href) and a data: URI request nothing."""

    ATTRIBUTES = ("src", "srcset", "poster", "data", "background")

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.found: list[tuple[str, str]] = []
        self._style = False

    def _css(self, tag, css):
        for quoted, bare in re.findall(r"@import\s+[\"']([^\"']+)|url\(\s*[\"']?([^\"')]+)", css):
            self._add(tag, quoted or bare)

    def _add(self, tag, url):
        if not url.strip().lower().startswith("data:"):
            self.found.append((tag, url))

    def handle_starttag(self, tag, attrs):
        self._style = tag == "style"
        for name, value in attrs:
            if name in self.ATTRIBUTES or (tag == "link" and name == "href"):
                self._add(tag, value or "")
            elif name == "style":
                self._css(tag, value or "")

    def handle_endtag(self, tag):
        self._style = False

    def handle_data(self, data):
        if self._style:
            self._css("style", data)


def _loads(page: str) -> list[tuple[str, str]]:
    parser = _Loads()
    parser.feed(page)
    parser.close()
    return parser.found


@pytest.mark.parametrize(("markup", "expected"), [
    ('<link rel="stylesheet" href="https://fonts.example/css">', [("link", "https://fonts.example/css")]),
    ('<script src="//cdn.example/x.js"></script>', [("script", "//cdn.example/x.js")]),
    ("<style>@import 'https://a.example/x.css';</style>", [("style", "https://a.example/x.css")]),
    ("<style>@font-face { src: url(https://a.example/f.woff2) }</style>",
     [("style", "https://a.example/f.woff2")]),
    ('<p style="background: url(\'x.png\')">', [("p", "x.png")]),
    (('<!-- <link href="https://a.example"> --><a href="https://a.example">x</a>'
      '<img src="data:image/png;base64,AA">'), []),
])
def test_the_load_scan_sees_every_way_markup_requests_a_file(markup, expected):
    """Guards the scan the next test relies on: it must not pass by seeing nothing."""
    assert _loads(markup) == expected


@pytest.mark.parametrize("closed", [False, True], ids=["open", "closed"])
def test_opening_the_shipped_page_requests_no_file_through_its_markup(closed):
    """The page is described as local, so opening it tells no third party (a
    font host included) who reads a review and when."""
    assert _loads(_shipped_page(_closed_export() if closed else _export())) == []


@pytest.mark.slow
def test_the_shipped_page_fetches_only_the_plain_layer_beside_it(tmp_path):
    """The other half of a local page: what its script requests on opening."""
    fetched = _run_page(_shipped_page(_export()), "report(function () { return FETCHED; });",
                        tmp_path, plain={"cards": {"K-1": {"problem": "Brief"}}})
    assert fetched == ["plain.json"]


def test_every_font_of_the_shipped_page_falls_back_to_a_generic_family():
    """Without a font host the named fonts are there only when installed."""
    css = SHIPPED_TEMPLATE.read_text(encoding="utf-8").split("<style>", 1)[1].split("</style>", 1)[0]
    stacks = re.findall(r"font-family:\s*([^;}]+)", css)
    assert stacks
    for stack in stacks:
        assert stack.split(",")[-1].strip() in {"serif", "sans-serif", "monospace"}, stack


# ── strict JSON (K-52) ───────────────────────────────────────────────────────


@pytest.mark.parametrize("constant", ["NaN", "Infinity", "-Infinity"])
def test_the_strict_reader_refuses_the_non_json_constants_at_any_depth(constant):
    for text in (constant, f'{{"a": {constant}}}', f'{{"a": [1, {{"b": {constant}}}]}}'):
        with pytest.raises(ValueError, match=rf"{re.escape(constant)} is not JSON"):
            strict_json_loads(text)


def test_the_strict_reader_keeps_the_duplicate_key_refusal_and_reads_plain_json():
    with pytest.raises(ValueError, match="duplicate key 'a'"):
        strict_json_loads('{"a": 1, "a": 2}')
    with pytest.raises(json.JSONDecodeError):
        strict_json_loads("{")
    assert strict_json_loads('{"a": [1.5, -2e3, "NaN"], "b": null}') == \
        {"a": [1.5, -2e3, "NaN"], "b": None}


@pytest.mark.parametrize("constant", ["NaN", "Infinity", "-Infinity"])
def test_a_plain_layer_with_a_non_json_constant_is_refused(constant):
    """The author's own top-level keys are kept, so nothing else would
    refuse the file."""
    with pytest.raises(ValueError, match=rf"^plain: {re.escape(constant)} is not JSON"):
        validate_plain_layer(f'{{"by": "x", "n": {constant}, "cards": {{"K-1": {{}}}}}}', _export())


# ── labels and notes the parser would split (K-18) ───────────────────────────


@pytest.mark.slow
@pytest.mark.parametrize("label", ["Codex\nGPT-5", "Codex GPT-5", "Codex\x85GPT-5",
                                   "Codex\x1eGPT-5"])
def test_a_participant_label_with_a_line_break_keeps_the_text_one_line_per_card(
        engine, tmp_path, label):
    """The prefill line and the accepted note name the label on one line;
    the ledger keeps the label as written."""
    cycle_id = _ledger_cycle(engine)
    suggest_findings(engine, cycle_id, label, {"K-1": {"dec": "note", "opt": "a", "note": "c1"}})
    export = export_triage(engine, cycle_id)
    assert label in [p["label"] for p in export["participants"]]
    text = _decision_text(export, {
        "K-1": {"dec": "note", "opt": "a", "note": "", "acc": _sig(_position(export, "K-1", label))},
        "K-2": {"dec": "backlog", "opt": "", "note": ""}}, tmp_path)
    assert "Codex GPT-5" in text.splitlines()[1]

    out = decide_findings_from_text(engine, cycle_id, text, **OWNER)

    assert out["decided"] == 2
    assert "me, Codex GPT-5] Codex GPT-5: c1" in _stored(engine, cycle_id)["K-1"][2]


@pytest.mark.slow
@pytest.mark.parametrize("ch", ["\x85", "\x1c", "\x1d", "\x1e", " "])
@pytest.mark.parametrize("whose", ["owner", "proposer"])
def test_a_note_with_a_line_separator_of_the_parser_stays_on_its_line(
        engine, tmp_path, ch, whose):
    cycle_id = _ledger_cycle(engine)
    suggest_findings(engine, cycle_id, "Codex", {
        "K-1": {"dec": "note", "opt": "a", "note": f"x{ch}y" if whose == "proposer" else "c"}})
    export = export_triage(engine, cycle_id)
    form = {"K-1": {"dec": "note", "opt": "a", "note": f"tak{ch}potem" if whose == "owner" else "",
                    "acc": _sig(_position(export, "K-1", "Codex"))}}
    text = _decision_text(export, form, tmp_path)
    assert ch not in text

    out = decide_findings_from_text(engine, cycle_id, text, **OWNER)

    assert out["decided"] == 1
    assert ("tak potem" if whose == "owner" else "Codex: x y") in _stored(engine, cycle_id)["K-1"][2]


# ── the page's state rules in node (K-40) ────────────────────────────────────


def _region_run(page: str, js: str, tmp_path):
    """Run the page's pure decision-text region, then `js`, which leaves its
    result in `result` → that result."""
    return json.loads(_node(page, _SIGN_ACCEPTANCES + js +
                            "\nprocess.stdout.write(JSON.stringify(result));\n", tmp_path))


AGREED = {"S": 1, "O": 1, "E": 1, "K": "S", "origin": "diff", "type": "correctness",
          "src": "codex", "fp": "f", "ctx": [], "lane": "agreed_other", "agreed": True,
          "opts": [{"k": "a", "t": "a", "rec": True, "root": True, "why": ""},
                   {"k": "b", "t": "b", "why": ""}],
          "positions": [{"dec": "note", "opt": "a", "by": ["me", "Codex"], "coordinator": True}]}

# (name, card over AGREED, form, ledger decision, automatic note, taken).
BULK_CASES = [
    ("an untouched agreed card", {}, {}, None, False, True),
    ("a blank form and a whitespace comment", {}, {"opt": "", "dec": "", "note": " \n "}, None,
     False, True),
    ("a variant chosen without a decision", {}, {"opt": "b"}, None, False, False),
    ("the agreed variant chosen without a decision", {}, {"opt": "a"}, None, False, False),
    ("a comment typed without a decision", {}, {"note": "draft q"}, None, False, False),
    ("a decision of the owner's", {}, {"dec": "fix"}, None, False, False),
    ("an acceptance", {}, {"dec": "note", "opt": "a", "acc": "x"}, None, False, False),
    ("a decision in the ledger", {}, {}, {"dec": "fix", "opt": "a", "basis": "own"}, False,
     False),
    ("an automatic note", {}, {}, None, True, False),
    ("a card not agreed", {"agreed": False}, {}, None, False, False),
    ("a card of another lane", {"lane": "agreed_fix"}, {}, None, False, False),
    ("a card without a position", {"positions": []}, {}, None, False, False),
]


@pytest.mark.slow
def test_the_bulk_action_takes_only_untouched_agreed_cards_of_its_lane(tmp_path):
    """D8: one table, the page's own laneTargets."""
    cards = [{**AGREED, **card, "id": f"K-{i}", "title": name}
             for i, (name, card, *_rest) in enumerate(BULK_CASES, 1)]
    answers = {f"K-{i}": {"opt": "", "dec": "", "note": "", "acc": "", **form}
               for i, (_n, _c, form, *_rest) in enumerate(BULK_CASES, 1)}
    decided = {f"K-{i}": d for i, (*_a, d, _auto, _t) in enumerate(BULK_CASES, 1) if d}
    auto = {f"K-{i}": [1] for i, (*_a, a, _t) in enumerate(BULK_CASES, 1) if a}
    taken = _region_run(_shipped_page(_export()), (
        f"const result = laneTargets({json.dumps(cards)}, 'agreed_other', {json.dumps(answers)}, "
        f"{json.dumps(decided)}, {json.dumps(auto)}).map(function (c) {{ return c.title; }});"),
        tmp_path)
    assert taken == [name for name, *_rest, take in BULK_CASES if take]


def _agreed_cycle(engine, typ: str) -> int:
    """K-1 (options a, b) agreed between the coordinator `me` and Codex."""
    create_project(engine, "proj-a", "A")
    cycle_id = open_triage(engine, "proj-a", "rev-1", "review", "me", language="pl")["cycle_id"]
    record_findings(engine, cycle_id, [{
        "S": 1, "O": 1, "E": 1, "K": "S", "origin": "diff", "type": typ, "src": "codex",
        "title": "one", "fp": "f1",
        "opts": [{"k": "a", "t": "a", "rec": True, "root": True}, {"k": "b", "t": "b"}]}])
    baseline = export_triage(engine, cycle_id)["cards"][0]["baseline"]
    suggest_findings(engine, cycle_id, "Codex", {"K-1": {"dec": baseline["dec"], "opt": "a"}})
    return cycle_id


@pytest.mark.slow
@pytest.mark.parametrize(("typ", "lane"), [("correctness", "agreed_other"),
                                           ("spec-gap", "key_agreed")])
@pytest.mark.parametrize("form", [{"opt": "b"}, {"note": "draft q"}], ids=["variant", "comment"])
def test_a_lanes_bulk_action_leaves_a_card_with_the_owners_variant_or_comment(
        engine, tmp_path, typ, lane, form):
    """K-28, producer → parser: the page's bulk rule, then its text, then
    the ledger — the owner's choice stays in the form and nothing is
    recorded as accepted."""
    cycle_id = _agreed_cycle(engine, typ)
    export = export_triage(engine, cycle_id)
    assert (export["cards"][0]["lane"], export["cards"][0]["agreed"]) == (lane, True)
    page = _shipped_page(export)
    answers = {"K-1": {"opt": "", "dec": "", "note": "", "acc": "", **form}}
    out = _region_run(page, (
        f"const INPUT = {json.dumps(_input(page, answers))};\n"
        f"laneTargets(INPUT.cards, {json.dumps(lane)}, INPUT.answers, INPUT.decided, {{}})"
        ".forEach(function (c) { const p = positions(c)[0]; const st = INPUT.answers[c.id];"
        " st.acc = positionSig(c.id, p, INPUT.proposals, INPUT.participants); st.dec = p.dec;"
        " st.opt = p.opt || ''; });\n"
        "const result = { form: INPUT.answers['K-1'], text: buildDecisionText(INPUT) };"),
        tmp_path)
    assert out["form"] == answers["K-1"]
    if "note" in form:
        with pytest.raises(ValueError, match="K-1 has a note but no"):
            decide_findings_from_text(engine, cycle_id, out["text"], **OWNER)
    else:
        decide_findings_from_text(engine, cycle_id, out["text"], **OWNER)
    assert _stored(engine, cycle_id)["K-1"][0] is None


def _read(page: str, raw, tmp_path) -> dict:
    """The page's readState of the stored draft `raw` over the page's block."""
    return _region_run(page, (
        f"const INPUT = {json.dumps(_input(page, {}))};\n"
        f"const result = readState({json.dumps(raw)}, INPUT.cards, INPUT.proposals,"
        " INPUT.participants);"), tmp_path)


@pytest.mark.slow
def test_a_draft_of_every_stored_shape_is_read_back(engine, tmp_path):
    """K-32: v4, and the older pages' bare map and v3 — opt, dec and note
    kept, an invalid value dropped; a v3 'accept' reaction gives up its
    decision and variant (a new acceptance is needed), any other reaction
    keeps them; an unknown shape reads as no draft."""
    cycle_id = _ledger_cycle(engine)
    suggest_findings(engine, cycle_id, "Codex", {"K-1": {"dec": "note", "opt": "a", "note": "c1"}})
    page = _shipped_page(export_triage(engine, cycle_id))
    blank = {"opt": "", "dec": "", "note": "", "acc": ""}
    bare = {"K-1": {"opt": "b", "dec": "fix", "note": "mine"},
            "K-2": {"opt": "z", "dec": "nope", "note": 5}, "K-9": {"dec": "fix"}}
    expected = {"K-1": {**blank, "opt": "b", "dec": "fix", "note": "mine"}, "K-2": blank}
    assert _read(page, bare, tmp_path) == {"state": expected, "revised": {}}
    assert _read(page, {"v": 3, "state": bare}, tmp_path) == {"state": expected, "revised": {}}
    v3 = {"v": 3, "state": {
        "K-1": {"opt": "a", "dec": "note", "note": "ok", "resp": "accept", "seen": "s"},
        "K-2": {"opt": "", "dec": "fix", "note": "", "resp": "amend", "seen": "s"},
        "K-3": {"opt": "", "dec": "discuss", "note": "?", "resp": "ask", "seen": "s"}}}
    assert _read(page, v3, tmp_path) == {
        "state": {"K-1": {**blank, "note": "ok"}, "K-2": {**blank, "dec": "fix"},
                  "K-3": {**blank, "dec": "discuss", "note": "?"}},
        "revised": {"K-1": True}}
    for unknown in (None, [], "x", {"v": 2, "state": bare}, {"v": 5, "state": bare}):
        assert _read(page, unknown, tmp_path) == {"state": {}, "revised": {}}, unknown


@pytest.mark.slow
def test_a_stored_acceptance_survives_only_an_unchanged_position_and_notes(engine, tmp_path):
    """K-29: an acceptance stored on one page; the page rebuilt after a
    change elsewhere keeps it; rebuilt after the proposer revised only the
    note of the accepted position, it is dropped and the card says so."""
    cycle_id = _ledger_cycle(engine)
    suggest_findings(engine, cycle_id, "Codex", {"K-1": {"dec": "note", "opt": "a", "note": "c1"}})
    first = _shipped_page(export_triage(engine, cycle_id))
    position = _position(export_triage(engine, cycle_id), "K-1", "Codex")
    stored = _region_run(first, (
        f"const INPUT = signed({json.dumps(_input(first, {'K-1': {'dec': 'note', 'opt': 'a', 'note': '', 'acc': _sig(position)}}))});\n"
        "const result = { v: 4, state: INPUT.answers };"), tmp_path)

    decide_findings(engine, cycle_id, {"K-2": {"dec": "backlog"}}, **OWNER)
    kept = _read(_shipped_page(export_triage(engine, cycle_id)), stored, tmp_path)
    assert kept == {"state": stored["state"], "revised": {}}

    suggest_findings(engine, cycle_id, "Codex", {"K-1": {"dec": "note", "opt": "a", "note": "c2"}})
    assert _position(export_triage(engine, cycle_id), "K-1", "Codex") == position
    dropped = _read(_shipped_page(export_triage(engine, cycle_id)), stored, tmp_path)
    assert dropped == {"state": {"K-1": {"opt": "", "dec": "", "note": "", "acc": ""}},
                       "revised": {"K-1": True}}


@pytest.mark.slow
@pytest.mark.parametrize("lang", ["en", "pl"])
def test_an_accepted_baseline_quotes_no_stale_note_of_the_coordinator(engine, tmp_path, lang):
    """K-30: the coordinator revised to backlog with a note, a verification
    made every row stale, Codex confirmed fix (a) again; the coordinator
    holds fix (a) through its baseline. Accepting it on the page records the
    note accept_suggestions records — Codex's words only."""
    def scenario(eng):
        create_project(eng, "proj-a", "A")
        cid = open_triage(eng, "proj-a", "rev-1", "review", "me", language=lang)["cycle_id"]
        record_findings(eng, cid, [{
            "title": "one", "fp": "f1", "S": 2, "O": 2, "E": 2, "K": "S", "origin": "diff",
            "type": "correctness", "src": "codex",
            "opts": [{"k": "a", "t": "a", "rec": True, "root": True}, {"k": "b", "t": "b"}]}])
        suggest_findings(eng, cid, "me", {"K-1": {"dec": "backlog", "note": "defer it, too costly",
                                                  "reason": "cost"}}, role="coordinator")
        suggest_findings(eng, cid, "Codex", {"K-1": {"dec": "fix", "opt": "a", "note": "do it"}})
        verify_finding(eng, cid, "K-1", "confirmed_by_reading", "checked", "verifier")
        suggest_findings(eng, cid, "Codex", {"K-1": {"dec": "fix", "opt": "a", "note": "do it"}})
        return cid

    cycle_id = scenario(engine)
    export = export_triage(engine, cycle_id)
    position = next(p for p in export["cards"][0]["positions"] if p["dec"] == "fix")
    text = _decision_text(export, {"K-1": {"dec": "fix", "opt": "a", "note": "",
                                           "acc": _sig(position)}}, tmp_path)
    decide_findings_from_text(engine, cycle_id, text, **OWNER)

    other = get_engine("sqlite://")
    create_tables(other)
    other_cycle = scenario(other)
    accept_suggestions(other, other_cycle, expected_digest=export_triage(other, other_cycle)["digest"],
                       **OWNER)
    assert _basis(engine, cycle_id)["K-1"] == "accepted"
    page_note = _stored(engine, cycle_id)["K-1"][2]
    assert "defer it, too costly" not in page_note
    assert page_note == _stored(other, other_cycle)["K-1"][2]


@pytest.mark.slow
def test_a_chain_of_dependencies_pulls_each_source_in_front_of_its_dependent(tmp_path):
    """D4 with a chain K-7 → K-5 → K-4 in the export's order (by source):
    each source stands before its dependent, shown in the lane of the card
    at the head of the chain, counted in its own."""
    def card(seq, lane):
        return {**_export()["cards"][0], "id": f"K-{seq}", "lane": lane}
    cards = [card(4, "key"), card(5, "agreed_other"), card(6, "dispute"), card(7, "agreed_fix")]
    deps = [{"first": "K-5", "opt": "a", "then": "K-4", "effect": "moot", "why": "", "text": ""},
            {"first": "K-7", "opt": "a", "then": "K-5", "effect": "moot", "why": "", "text": ""}]
    out = _region_run(_shipped_page(_export()), (
        f"const o = ordered({json.dumps(cards)}, true, {json.dumps(deps)});\n"
        "const result = [o.list.map(function (c) { return c.id + ':' + c.lane; }), o.shown];"),
        tmp_path)
    assert out == [["K-7:agreed_fix", "K-5:agreed_other", "K-4:key", "K-6:dispute"],
                   {"K-5": "key", "K-7": "key"}]


# ── the whole page in node: a recording stand-in for the DOM ────────────────

# Enough of a browser to run the shipped page's whole script in node: the
# template's elements by id (with their `hidden`), the elements the script
# creates (ALL, in creation order), each one's innerHTML, classes,
# attributes, listeners and scrollIntoView call. A querySelector finds an
# element only when its innerHTML names the selector's last tag, classes and
# attributes, and returns a stand-in holding that same innerHTML;
# querySelectorAll finds nothing. Timers never fire.
STUB_DOM = r"""
'use strict';
const ALL = []; const BY_ID = {}; const DOC_LISTENERS = {};
function inert() {
  const cache = {};
  return new Proxy(function () {}, {
    get: function (t, k) {
      if (k === Symbol.toPrimitive) return function () { return ''; };
      if (k === 'then') return undefined;
      if (!(k in cache)) cache[k] = inert();
      return cache[k];
    },
    set: function (t, k, v) { cache[k] = v; return true; },
    apply: function () { return inert(); },
  });
}
function mentions(html, selector) {
  const last = selector.trim().split(/\s+/).pop();
  const tag = (last.match(/^[a-z][a-z0-9]*/) || [])[0];
  const lists = []; String(html).replace(/class="([^"]*)"/g, function (m, v) { lists.push(v.split(/\s+/)); return m; });
  return (!tag || html.indexOf('<' + tag) >= 0)
    && (last.match(/\.[\w-]+/g) || []).every(function (c) { return lists.some(function (l) { return l.indexOf(c.slice(1)) >= 0; }); })
    && (last.match(/\[[\w-]+/g) || []).every(function (a) { return html.indexOf(a.slice(1)) >= 0; });
}
function element(tag, id, hidden) {
  const o = { tagName: String(tag).toUpperCase(), id: '', children: [], attributes: {}, listeners: {}, style: {}, found: {},
              textContent: '', innerHTML: '', value: '', hidden: !!hidden, disabled: false, readOnly: false,
              checked: false, scrolled: null };
  const classes = new Set();
  const classList = {
    add: function () { Array.from(arguments).forEach(function (n) { classes.add(n); }); },
    remove: function () { Array.from(arguments).forEach(function (n) { classes.delete(n); }); },
    toggle: function (n, on) { on = on === undefined ? !classes.has(n) : !!on; if (on) classes.add(n); else classes.delete(n); return on; },
    contains: function (n) { return classes.has(n); },
  };
  const methods = {
    setAttribute: function (n, v) { o.attributes[n] = String(v); },
    getAttribute: function (n) { return n in o.attributes ? o.attributes[n] : null; },
    removeAttribute: function (n) { delete o.attributes[n]; },
    addEventListener: function (type, fn) { (o.listeners[type] = o.listeners[type] || []).push(fn); },
    appendChild: function (c) { o.children.push(c); return c; },
    insertAdjacentElement: function (where, c) { o.children.push(c); return c; },
    querySelector: function (sel) {
      if (!mentions(o.innerHTML, sel)) return null;
      if (!o.found[sel]) { o.found[sel] = element('span'); o.found[sel].innerHTML = o.innerHTML; }
      return o.found[sel];
    },
    querySelectorAll: function () { return []; },
    contains: function () { return false; },
    closest: function () { return null; },
    focus: function () {}, select: function () {},
    scrollIntoView: function (opts) { o.scrolled = opts; },
    getBoundingClientRect: function () { return { top: 0, bottom: 0 }; },
  };
  const el = new Proxy(o, {
    get: function (t, k) {
      if (k === 'className') return Array.from(classes).join(' ');
      if (k === 'classList') return classList;
      if (k in methods) return methods[k];
      if (k in t) return t[k];
      if (k === Symbol.toPrimitive) return function () { return ''; };
      if (k === 'then') return undefined;
      return (t[k] = inert());
    },
    set: function (t, k, v) {
      if (k === 'className') { classes.clear(); String(v).split(/\s+/).filter(Boolean).forEach(function (n) { classes.add(n); }); return true; }
      t[k] = v; if (k === 'id') BY_ID[v] = el; return true;
    },
  });
  ALL.push(el);
  if (id) { o.id = id; BY_ID[id] = el; }
  return el;
}
const STORE = Object.assign({}, STUB.storage);
const SIDE = element('aside');
STUB.markup.forEach(function (m) { element(m[0], m[1], m[2]); });
BY_ID['triage-data'].textContent = STUB.block;
globalThis.window = { addEventListener: function () {}, scrollBy: function () {},
  matchMedia: function (q) { return { matches: STUB.reducedMotion && q.indexOf('reduce') >= 0 }; } };
globalThis.document = {
  body: element('body'), activeElement: null, fonts: undefined,
  getElementById: function (id) { return BY_ID[id] || null; },
  querySelector: function (sel) { return sel === '.side' ? SIDE : null; },
  querySelectorAll: function () { return []; },
  createElement: function (tag) { return element(tag); },
  addEventListener: function (type, fn) { (DOC_LISTENERS[type] = DOC_LISTENERS[type] || []).push(fn); },
};
globalThis.localStorage = {
  getItem: function (k) { return k in STORE ? STORE[k] : null; },
  setItem: function (k, v) { STORE[k] = String(v); },
  removeItem: function (k) { delete STORE[k]; },
};
globalThis.setTimeout = function () { return 0; };
globalThis.clearTimeout = function () {};
const FETCHED = [];
globalThis.fetch = STUB.plain === null ? undefined : function (url) {
  FETCHED.push(String(url));
  return Promise.resolve({ ok: true, json: function () { return Promise.resolve(STUB.plain); } });
};
function report(fn) { setImmediate(function () { process.stdout.write(JSON.stringify(fn())); }); }
function view(el) { return el && { tag: el.tagName, id: el.id, cls: el.className, html: el.innerHTML,
  text: el.textContent, hidden: el.hidden, attrs: el.attributes, scrolled: el.scrolled }; }
"""


class _Markup(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.elements: list[list] = []

    def handle_starttag(self, tag, attrs):
        names = dict(attrs)
        if "id" in names:
            self.elements.append([tag, names["id"], "hidden" in names])


def _run_page(page: str, tail: str, tmp_path, *, storage: dict | None = None,
              plain: dict | None = None, reduced_motion: bool = False):
    """Run the built page's whole script in node over STUB_DOM, then `tail`,
    which hands its result to report(() => value) → that value (after the
    page's promises settle). storage seeds localStorage; plain is what
    fetching plain.json gives (none: no fetch)."""
    node = shutil.which("node")
    if node is None:
        pytest.skip("node not installed")
    markup = _Markup()
    markup.feed(re.sub(r"<!--.*?-->", "", page, flags=re.DOTALL))
    stub = {"markup": markup.elements, "block": _block(page), "storage": storage or {},
            "plain": plain, "reducedMotion": reduced_motion}
    script = tmp_path / "page.js"
    script.write_text(f"const STUB = {json.dumps(stub)};\n" + STUB_DOM + _script(page) + "\n" + tail,
                      encoding="utf-8")
    run = subprocess.run([node, str(script)], capture_output=True, text=True, check=False)
    assert run.returncode == 0, run.stderr
    return json.loads(run.stdout)


def _cards_shown(page: str, tmp_path, **kw) -> list[dict]:
    """What the page put under #cards, in order: group titles, cards, lane ends."""
    return _run_page(page, "report(function () { return BY_ID.cards.children.map(view); });",
                     tmp_path, **kw)


@pytest.mark.slow
def test_the_whole_shipped_page_runs_under_the_stand_in(tmp_path):
    shown = _cards_shown(_shipped_page(_export()), tmp_path)
    assert [x["id"] for x in shown if x["tag"] == "ARTICLE"] == ["card-K-1"]


@pytest.mark.slow
@pytest.mark.parametrize("lane", ["key_agreed", "agreed_fix", "agreed_other", "dispute", None])
def test_full_context_precedes_verification_and_choices_in_dom_order(tmp_path, lane):
    card = _export()["cards"][0]
    card.update(ctx=["Original context"], area="source.py:42", verified=[{
        "result": "reproduced", "text": "Observed once", "reason": "Observed once",
        "by": "Reviewer", "date": "2026-01-01", "evidence": "source.py:42",
        "changed": {"E": {"from": 2, "to": 3}},
    }])
    if lane:
        card.update(lane=lane, agreed=lane != "dispute",
                    positions=[{"dec": "fix", "opt": "a", "by": ["Reviewer"]}])
    page = _shipped_page(_export(cards=[card], cycle={"lanes": bool(lane)}, version=2, digest="ab" * 32))
    html = next(x["html"] for x in _cards_shown(page, tmp_path) if x["id"] == "card-K-1")
    assert html.index("Original context") < html.index("Observed once") < html.index("fix it")
    assert html.count("Original context") == html.count("Observed once") == html.count("source.py:42") == 1
    assert "E 2 → 3" in html
    if lane in ("agreed_fix", "agreed_other"):
        assert html.index("Original context") < html.index('class="chosen"') < html.index('class="row-more"')


@pytest.mark.slow
@pytest.mark.parametrize("lane", ["agreed_fix", "agreed_other"])
def test_agreed_rows_limit_summaries_and_open_only_the_spot_check(tmp_path, lane):
    cards = [{**_export()["cards"][0], "id": f"K-{n}", "ctx": ["Original context", "Technical detail"],
              "agreed": True, "lane": lane, "spot": n == 1,
              "positions": [{"dec": "fix", "opt": "a", "by": ["Reviewer"]}]}
             for n in (1, 2, 3)]
    page = _shipped_page(_export(cards=cards, cycle={"lanes": True}, version=2, digest="ab" * 32))
    plain = {"cards": {"K-1": {"problem": "Brief"}, "K-2": {"was": "Before", "fix": "After"}, "K-3": {}}}
    for data in plain["cards"].values():
        data.update(codex="Proposal", opts={"a": "Option"})
    shown = _cards_shown(page, tmp_path, plain=plain)
    rows = [x["html"] for x in shown if x["tag"] == "ARTICLE"]
    assert ['class="row-more" open' in row for row in rows] == [True, False, False]
    briefs = _run_page(page, """report(() => ALL.filter(e => e.className.split(' ').includes('row-brief'))
                              .map(e => [e.className, e.innerHTML]));""", tmp_path, plain=plain)
    if os.environ.get("DCT_TEST_CHROMIUM"):
        runner = Path(__file__).with_name("triage_visibility.cjs")
        result = subprocess.run(["node", str(runner)], text=True, capture_output=True, timeout=60,
                                input=json.dumps({"html": page, "plain": plain}), check=False)
        assert result.returncode == 0, result.stderr
    assert len(briefs) == 2
    assert all("p-plain" in classes.split() and "Proposal" not in text for classes, text in briefs)
    assert briefs[0][1] == "<p>Brief</p>"
    assert "Before" in briefs[1][1] and "After" in briefs[1][1]


@pytest.mark.slow
def test_verification_keeps_distinct_reason_and_evidence(tmp_path):
    card = _export()["cards"][0]
    card.update(area="first.py:1", verified=[{
        "result": "reproduced", "text": "Observation", "reason": "Independent reason",
        "by": "Reviewer", "date": "2026-01-01", "evidence": "second.py:2",
    }])
    shown = _cards_shown(_shipped_page(_export(cards=[card])), tmp_path)
    html = next(x["html"] for x in shown if x["id"] == "card-K-1")
    for value in ("Observation", "Independent reason", "first.py:1", "second.py:2"):
        assert html.count(value) == 1


@pytest.mark.slow
def test_without_proposals_the_coordinators_baseline_is_the_marked_decision(engine, tmp_path):
    """K-21: a decide finding (spec-gap) with a recommended option; its
    class would say discuss, the coordinator's baseline (§2.2) is fix (a)."""
    create_project(engine, "proj-a", "A")
    cycle_id = open_triage(engine, "proj-a", "rev-1", "review", "me")["cycle_id"]
    record_findings(engine, cycle_id, [{
        "S": 1, "O": 1, "E": 1, "K": "S", "origin": "diff", "type": "spec-gap", "src": "codex",
        "title": "one", "fp": "f1",
        "opts": [{"k": "a", "t": "a", "rec": True, "root": True}, {"k": "b", "t": "b"}]}])
    export = export_triage(engine, cycle_id)
    assert export["cards"][0]["baseline"] == {"dec": "fix", "opt": "a"}
    article = next(x for x in _cards_shown(_shipped_page(export), tmp_path)
                   if x["id"] == "card-K-1")
    marked = re.findall(r'<label class="rec"[^>]*><input type="radio" name="dec-K-1" value="(\w+)"',
                        article["html"])
    assert marked == ["fix"]


def _decided_export(**over) -> dict:
    """Three cards without lanes; K-2 decided in the ledger."""
    cards = [{**_export()["cards"][0], "id": f"K-{n}", "title": f"t{n}"} for n in (1, 2, 3)]
    return _export(cards=cards, version=2, digest="ab" * 32,
                   decided={"K-2": {"dec": "backlog", "opt": None, "basis": "own"}}, **over)


@pytest.mark.slow
def test_a_decision_in_the_ledger_counts_as_decided(tmp_path):
    """K-38: one decision in the form, one in the ledger → 2 of 3, and both
    cards carry the decided mark "hide decided" reads."""
    page = _shipped_page(_decided_export())
    key = _data(page)["storageKey"]
    out = _run_page(page, (
        "report(function () { return { progress: BY_ID['progress-text'].textContent,"
        " groups: BY_ID['progress-groups'].innerHTML,"
        " decided: ['K-1', 'K-2', 'K-3'].filter(function (k) {"
        " return BY_ID['card-' + k].classList.contains('decided'); }) }; });"),
        tmp_path, storage={key: json.dumps({"v": 4, "state": {
            "K-1": {"opt": "a", "dec": "fix", "note": "", "acc": ""}}})})
    assert out["progress"] == fmt(strings("pl")["progress.text"], n=2, total=3)
    assert "<b>2 / 3</b>" in out["groups"]
    assert out["decided"] == ["K-1", "K-2"]


def test_no_page_offers_a_bulk_decision_without_a_counter_voice():
    """K-31 (b): "Mark recommendations" and "Note informational cards" are
    gone; the only bulk action is an agreed lane's (lanes come with a
    counter voice)."""
    page = _shipped_page(_export())
    for gone in ("btn-rec", "btn-note-all", "rec-hint"):
        assert gone not in page, gone
    assert _data(page)["lanes"] is False


@pytest.mark.slow
def test_a_page_without_lanes_has_no_lane_end(tmp_path):
    shown = _cards_shown(_shipped_page(_decided_export()), tmp_path)
    assert not [x for x in shown if "lane-end" in x["cls"].split()]


def _closed_export() -> dict:
    card = {**_export()["cards"][0], "lane": "key_agreed", "agreed": True,
            "positions": [{"dec": "fix", "opt": "a", "by": ["me", "Codex"], "coordinator": True}]}
    return _export(
        cards=[card], version=2, digest="ab" * 32, cycle={"lanes": True},
        participants=[{"id": 1, "label": "me", "role": "coordinator", "withdrawn": False},
                      {"id": 2, "label": "Codex", "role": "counter", "withdrawn": False}],
        proposals={"K-1": [{"by": "me", "role": "coordinator", "baseline": {"dec": "fix", "opt": "a"}},
                           {"by": "Codex", "role": "counter", "dec": "fix", "opt": "a", "rev": 1,
                            "stale": False, "note": "do it"}]},
        closed={"date": "2026-12-10", "source": "chat", "rubric": 2, "notes": [],
                "answers": {"K-1": {"dec": "fix", "opt": "a", "note": "", "basis": "accepted",
                                    "accepted": ["me", "Codex"]}}})


@pytest.mark.slow
def test_a_closed_page_shows_no_working_tally_of_reactions(tmp_path):
    """K-34 (b): the closed panel keeps the recorded tally; the counter of
    the form's reactions is off."""
    out = _run_page(_shipped_page(_closed_export()), (
        "report(function () { return { counts: BY_ID['sugg-counts'].hidden,"
        " panel: BY_ID['closed-panel'].hidden, body: BY_ID['closed-body'].innerHTML }; });"),
        tmp_path)
    assert out["counts"] is True
    assert out["panel"] is False and "<b>1 × " in out["body"]


def _pulled_export() -> dict:
    """K-5 (agreed_other) is the source of K-6 (dispute): pulled in front."""
    def card(seq, lane):
        return {**_export()["cards"][0], "id": f"K-{seq}", "title": f"t{seq}", "lane": lane}
    return _export(cards=[card(4, "key"), card(5, "agreed_other"), card(6, "dispute")],
                   cycle={"lanes": True}, version=2, digest="ab" * 32,
                   dependencies=[{"first": "K-5", "opt": "a", "then": "K-6", "effect": "moot",
                                  "why": "w", "text": "t"}])


@pytest.mark.slow
@pytest.mark.parametrize("lang", ["en", "pl"])
def test_a_lane_heading_counts_the_cards_shown_under_it(tmp_path, lang):
    """K-39 (c): K-5 stands under the dispute heading, which counts it; its
    own lane counts it on the progress bars."""
    page = _shipped_page(_pulled_export() | {"cycle": {**_pulled_export()["cycle"],
                                                       "language": lang}})
    words = strings(lang)
    shown = _cards_shown(page, tmp_path)
    order = [re.sub(r"<span class=\"group-hint\">.*", "", x["html"]) if x["tag"] == "DIV"
             else x["id"] for x in shown]
    assert order == [f"<span>{words['lane.key']} · 1</span>", "card-K-4",
                     f"<span>{words['lane.dispute']} · 2</span>", "card-K-5", "card-K-6"]
    groups = _run_page(page, "report(function () { return BY_ID['progress-groups'].innerHTML; });",
                       tmp_path)
    assert f"{words['lane.agreed_other_short']}: <b>0 / 1</b>" in groups
    assert f"{words['lane.dispute_short']}: <b>0 / 1</b>" in groups


@pytest.mark.slow
@pytest.mark.parametrize("reduced", [False, True])
def test_a_dependent_links_to_its_source_card(tmp_path, reduced):
    """K-39, the owner's comment: the dependent's chip is a link to its
    source; following it scrolls the source card into view (smoothly unless
    reduced motion is asked for), focuses and marks it."""
    page = _shipped_page(_pulled_export())
    shown = _cards_shown(page, tmp_path)
    dependent = next(x for x in shown if x["id"] == "card-K-6")
    link = re.search(r'<a href="#card-K-5" class="chip owner jump" data-jump="K-5" '
                     r'aria-label="([^"]+)">([^<]+)</a>', dependent["html"])
    assert link and link.groups() == (fmt(strings("pl")["dep.jump"], first="K-5"),
                                      fmt(strings("pl")["dep.target_chip"], first="K-5"))
    out = _run_page(page, (
        "const link = { getAttribute: function (n) { return n === 'data-jump' ? 'K-5' : null; } };\n"
        "let prevented = false;\n"
        "DOC_LISTENERS.click.forEach(function (fn) { fn({ target: { closest: function (s) {"
        " return s === 'a[data-jump]' ? link : null; } }, preventDefault: function () { prevented = true; } }); });\n"
        "report(function () { const a = BY_ID['card-K-5']; return { prevented: prevented,"
        " scrolled: a.scrolled, marked: a.classList.contains('jump-hit'), tabindex: a.getAttribute('tabindex') }; });"),
        tmp_path, reduced_motion=reduced)
    assert out == {"prevented": True, "scrolled": {"behavior": "auto" if reduced else "smooth",
                                                   "block": "start"},
                   "marked": True, "tabindex": "-1"}


@pytest.mark.slow
def test_the_plain_proposal_summary_is_the_cards_own_line(tmp_path):
    """K-35: plain.json's `codex` sums up the proposals without saying whose
    words; it is one line of the card's plain block (shown in plain and
    both), never set under one voice's label."""
    card = {**_export()["cards"][0], "opts": [
        {"k": "a", "rec": True, "root": True, "t": "a", "why": ""}, {"k": "b", "t": "b", "why": ""}],
        "positions": [{"dec": "fix", "opt": "a", "by": ["Codex"]},
                      {"dec": "fix", "opt": "b", "by": ["Gemini"]}]}
    export = _export(cards=[card], version=2, digest="ab" * 32, proposals={"K-1": [
        {"by": "Codex", "role": "counter", "dec": "fix", "opt": "a", "rev": 1, "stale": False,
         "note": "first words"},
        {"by": "Gemini", "role": "counter", "dec": "fix", "opt": "b", "rev": 1, "stale": False,
         "note": "second words"}]})
    out = _run_page(_shipped_page(export), (
        "report(function () { return ALL.filter(function (e) {"
        " return String(e.innerHTML).indexOf('SUMMARY-X') >= 0; }).map(view); });"),
        tmp_path, plain={"cards": {"K-1": {"codex": "SUMMARY-X"}}})
    assert [x["cls"] for x in out] == ["plain-block p-plain"]
    assert re.search(r'<p><b>[^<]+</b> SUMMARY-X</p>', out[0]["html"])


@pytest.mark.slow
@pytest.mark.parametrize("lang", ["pl", "en"])
def test_note_only_revisions_keep_arguments_without_claiming_movement(tmp_path, lang):
    card = {**_export()["cards"][0], "lane": "dispute", "diff": {"by": "Lead", "text": "Timing only"},
            "positions": [{"dec": "fix", "opt": "a", "by": ["Lead"], "coordinator": True},
                          {"dec": "backlog", "opt": "a", "by": ["Peer"]}]}
    entries = [
        {"by": "Lead", "role": "coordinator", "dec": "fix", "opt": "a", "rev": 1,
         "was": {"dec": "fix", "opt": "a"}, "note": "Act now", "reason": "Generic filler"},
        {"by": "Peer", "role": "counter", "dec": "backlog", "opt": "a", "rev": 2,
         "was": {"dec": "backlog", "opt": "a"}, "note": "Defer until later", "reason": "Repeated rationale"},
        {"by": "Other", "role": "counter", "dec": "note", "rev": 2,
         "was": {"dec": "note", "opt": ""}, "reason": "No variant"},
    ]
    page = _shipped_page(_export(cards=[card], version=2, cycle={"language": lang, "lanes": True},
                                 digest="ab" * 32, proposals={"K-1": entries}))
    html = next(x["html"] for x in _cards_shown(page, tmp_path) if x["id"] == "card-K-1")
    for value in ("Timing only", "Act now", "Defer until later"):
        assert html.count(value) == 1
    for value in ("Generic filler", "Repeated rationale", "No variant",
                  strings(lang)["box.exchange"], strings(lang)["chip.exchange"]):
        assert value not in html


@pytest.mark.slow
@pytest.mark.parametrize("lang", ["pl", "en"])
def test_real_movement_keeps_changes_of_decision_or_option_and_explicit_exchange(tmp_path, lang):
    card = {**_export()["cards"][0], "exchange": "Exchange summary"}
    entries = [
        {"by": "Lead", "role": "coordinator", "dec": "fix", "opt": "b", "rev": 1,
         "was": {"dec": "fix", "opt": "a"}, "reason": "Baseline difference"},
        {"by": "A", "role": "counter", "dec": "fix", "opt": "b", "rev": 2,
         "was": {"dec": "fix", "opt": "a"}, "reason": "New variant"},
        {"by": "B", "role": "counter", "dec": "note", "rev": 3,
         "was": {"dec": "backlog"}, "reason": "New decision"},
        {"by": "C", "role": "counter", "dec": "note", "rev": 2, "stale": True,
         "was": {"dec": "fix"}, "reason": "Obsolete argument"},
    ]
    page = _shipped_page(_export(cards=[card], version=2, cycle={"language": lang},
                                 digest="ab" * 32, proposals={"K-1": entries}))
    html = next(x["html"] for x in _cards_shown(page, tmp_path) if x["id"] == "card-K-1")
    for value in ("New variant", "New decision", "Exchange summary", "Baseline difference"):
        assert html.count(value) == 1
    assert "Obsolete argument" not in html
    assert html.index(strings(lang)["box.exchange"]) < html.index("Baseline difference")
    assert html.count(strings(lang)["box.exchange"]) == 1


@pytest.mark.slow
@pytest.mark.parametrize("lang", ["pl", "en"])
def test_automatic_baseline_stays_in_closed_details_below_current_positions(tmp_path, lang):
    card = {**_export()["cards"][0], "type": "spec-gap", "lane": "key_agreed", "agreed": True,
            "ctx": ["What happened"], "positions": [{"dec": "backlog", "opt": "a",
                                                        "by": ["Lead", "Peer"], "coordinator": True}]}
    proposals = [{"by": "Lead", "role": "coordinator", "dec": "backlog", "opt": "a", "rev": 1,
                  "was": {"dec": "fix", "opt": "a"}, "note": "Wait for pilot", "reason": "Initial reason"},
                 {"by": "Peer", "role": "counter", "dec": "backlog", "opt": "a", "rev": 1,
                  "note": "Still collecting"}]
    page = _shipped_page(_export(cards=[card], version=2, cycle={"language": lang, "lanes": True},
                                 digest="ab" * 32, proposals={"K-1": proposals}))
    html = next(x["html"] for x in _cards_shown(page, tmp_path) if x["id"] == "card-K-1")
    assert html.index("What happened") < html.index("Wait for pilot") < html.index("Initial reason")
    details = re.search(r'<details class="baseline"><summary>(.*?)</summary>(.*?)</details>', html, re.DOTALL)
    assert details and "DCT" in details[1] and "Initial reason" in details[2]
    assert strings(lang)["decision.fix"] in details[2]
    assert strings(lang)["box.exchange"] not in html


@pytest.mark.slow
@pytest.mark.parametrize("voice", [
    {"by": "Peer", "role": "counter", "rev": 2},
    {"by": "Lead", "role": "coordinator", "rev": 1},
    {"by": "Lead", "role": "coordinator", "rev": 2},
], ids=["counter", "coordinator's first", "coordinator's later"])
def test_only_a_current_move_with_a_reason_is_shown_as_a_change(tmp_path, voice):
    """The rule an author of a custom template has to follow: a revision that
    is current, changes the decision or the variant and carries a reason is a
    change; each other card here misses one of those conditions. The
    coordinator's first departure from the baseline goes to the collapsed
    baseline block and never counts as "after the exchange"."""
    moved = {**voice, "dec": "backlog", "opt": "a", "stale": False,
             "was": {"dec": "fix", "opt": "a"}, "reason": "Because-X"}
    cases = [
        ("decision moved", moved, True),
        ("variant moved", {**moved, "was": {"dec": "backlog", "opt": "b"}}, True),
        ("stale", {**moved, "stale": True}, False),
        ("same position", {**moved, "was": {"dec": "backlog", "opt": "a"}}, False),
        ("no reason", {**moved, "reason": None}, False),
        ("blank reason", {**moved, "reason": " \n "}, False),
    ]
    cards = [{**_export()["cards"][0], "id": f"K-{n}"} for n in range(1, len(cases) + 1)]
    page = _shipped_page(_export(
        cards=cards, version=2, digest="ab" * 32, cycle={"language": "en"},
        proposals={card["id"]: [entry] for card, (_, entry, _) in zip(cards, cases, strict=True)}))
    html = {x["id"]: x["html"] for x in _cards_shown(page, tmp_path) if x["tag"] == "ARTICLE"}
    first = voice["role"] == "coordinator" and voice["rev"] == 1
    words = strings("en")
    for card, (name, _, counted) in zip(cards, cases, strict=True):
        shown = html[f"card-{card['id']}"]
        assert ("Because-X" in shown) == counted, name
        assert ('<details class="baseline">' in shown) == (counted and first), name
        for mark in ("chip.exchange", "box.exchange"):
            assert (words[mark] in shown) == (counted and not first), (name, mark)
