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
  its own decision judged by it), and the page orders cards by lane (D4);
- "hide decided" (owner decision 2026-12-10): a card that becomes decided
  stays visible for a 4 s grace, an interaction inside it holds it until one
  lands outside, the toggle cancels or holds (the page's nextGrace in node);
- deterministic defaults (topic, project, context, date, lede).
The template here is a minimal skeleton of a page (the owner's page is
private and not shipped): the block, the placeholders and a script that
reads the block, plus traps (the block's tag and a declaration quoted in
an HTML comment).
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess

import pytest
import sqlalchemy as sa

from dct.core.projects import create_project
from dct.db import findings
from dct.workflows import triage_derive
from dct.workflows.triage import (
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


def _decision_text(export: dict, answers: dict, tmp_path, *, stamp="2026-10-21 10:00",
                   preview: bool = False) -> str:
    """The decision text the shipped page (its layout preview with
    `preview`) writes for the form `answers` ({"K-n": {dec, opt, note,
    acc}}) of `export`, run in node."""
    page = _shipped_page(export, preview=preview)
    block = _data(page)
    proposers = ", ".join(p["label"] for p in block["participants"] or []
                          if p["role"] == "counter" and not p["withdrawn"])
    data = {"cards": block["cards"], "answers": answers, "proposals": block["proposals"],
            "participants": block["participants"] or [],
            "dependencies": block["dependencies"] or [], "decided": block["decided"] or {},
            "lanes": block["lanes"], "digest": block["digest"] or "", "proposers": proposers,
            "strings": block["strings"], "rubric": block["rubric"], "stamp": stamp,
            "topic": block["meta"]["topic"], "project": block["meta"]["project"],
            "preview": block["preview"]}
    return _node(page, f"const INPUT = {json.dumps(data)};\n"
                 "process.stdout.write(buildDecisionText(INPUT));\n", tmp_path)


def _sig(position: dict) -> str:
    """The acceptance signature the page stores (positionSig: JSON.stringify)."""
    return json.dumps([position["dec"], position["opt"] or "", position["by"]],
                      separators=(",", ":"), ensure_ascii=False)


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
