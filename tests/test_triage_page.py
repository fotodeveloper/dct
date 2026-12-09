"""#930 / #931 — the triage page builder (dct/workflows/triage_page.py).

Contract under test (spec #930 §2, triage-lanes data contract §8, D7):
- the page data travels in ONE block, <script type="application/json"
  id="triage-data">, holding {meta, storageKey, strings, rubric, version,
  cards, participants, proposals, dependencies, closed, digest} (plus the
  interim `suggested`), written by page_constants_json: it reads back
  exactly (round trip) and no value closes the element or opens markup;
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
  produces the text decide_findings_from_text reads (K-31, K-40);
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
from dct.workflows.triage import (
    close_triage,
    decide_findings,
    decide_findings_from_text,
    export_triage,
    open_triage,
    parse_decision_batch,
    record_findings,
    suggest_findings,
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
             "proposals", "dependencies", "closed", "digest", "suggested"}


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
    """`name` (CARDS / CLOSED / SUGGESTED / STRINGS) → that value of the
    page's triage-data block."""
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
        suggested={"by": "Codex", "date": "2026-10-13",
                   "answers": {"K-1": {"dec": "fix", "opt": "", "note": HOSTILE}}},
    )
    export["cards"][0]["title"] = HOSTILE
    export["cards"][0]["ctx"] = [HOSTILE]
    page = build_triage_page(export, SKELETON, topic=HOSTILE)
    data = _data(page)
    assert data["cards"] == export["cards"]
    assert data["closed"] == export["closed"]
    assert data["suggested"] == export["suggested"]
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
    for key in ("version", "participants", "proposals", "dependencies", "closed", "digest",
                "suggested"):
        assert data[key] is None, key


def test_version_2_keys_pass_through_unchanged():
    extra = {"version": 2, "digest": "ab" * 32,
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
    assert _data(open_page)["cards"] == export["cards"]
    assert _data(open_page)["suggested"] == export["suggested"]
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

# #991 Q1: the producer under test is the SHIPPED template's own pure
# buildDecisionText (the region between its <decision-text> markers), run
# from the built page — never a copy — with the meta and strings of the
# page's own data block.


def _region(page: str) -> str:
    start = page.index("// <decision-text>")
    return page[start:page.index("// </decision-text>")]


def _decision_text(export: dict, answers: dict, tmp_path, *, stamp="2026-10-21 10:00") -> str:
    """The decision text the shipped page writes for the form `answers`
    ({"K-n": {dec, opt, note, resp}}) of `export`, run in node."""
    node = shutil.which("node")
    if node is None:
        pytest.skip("node not installed")
    page = build_triage_page(export, SHIPPED_TEMPLATE.read_text(encoding="utf-8"))
    block = _data(page)
    suggested = (export["suggested"] or {}).get("answers") or {}
    proposals = {k: {"by": a["by"], "note": a["note"] or ""} for k, a in suggested.items()}
    proposers = ", ".join(dict.fromkeys(
        suggested[c["id"]]["by"] for c in export["cards"] if c["id"] in suggested))
    data = {"cards": export["cards"], "answers": answers, "proposals": proposals,
            "proposers": proposers, "proposalsDate": (export["suggested"] or {}).get("date") or "",
            "strings": block["strings"], "rubric": block["rubric"], "stamp": stamp,
            "topic": block["meta"]["topic"], "project": block["meta"]["project"]}
    script = tmp_path / "decision-text.js"
    script.write_text(
        _region(page) + f"\nconst INPUT = {json.dumps(data)};\n"
        "process.stdout.write(buildDecisionText(INPUT));\n", encoding="utf-8")
    run = subprocess.run([node, str(script)], capture_output=True, text=True, check=False)
    assert run.returncode == 0, run.stderr
    return run.stdout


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

    def test_reactions_to_proposals_and_the_origin_line_are_stored_verbatim(
            self, engine, tmp_path, lang):
        """K-40 + #945: the page was seeded from Codex's proposals. K-1 is
        accepted with an owner comment, K-2 accepted with changes and a note
        quoting BOTH languages' note separators, K-3 left blank. The
        starting-point line lands verbatim in decision_text_origin; each note
        is the reaction tag, the proposal text and the owner's words."""
        words = strings(lang)
        cycle_id = _ledger_cycle(engine, topic="review\r\nof X", language=lang)
        suggest_findings(engine, cycle_id, "Codex", {
            "K-1": {"dec": "fix", "opt": "a", "note": "proposal one"},
            "K-2": {"dec": "backlog", "note": "later"}})
        tricky = "Nie — [x] · uwagi: inaczej · notes: also"
        text = _decision_text(export_triage(engine, cycle_id), {
            "K-1": {"dec": "fix", "opt": "a", "note": "mine", "resp": "accept"},
            "K-2": {"dec": "reject", "opt": "", "note": tricky, "resp": "amend"},
            "K-3": EMPTY}, tmp_path)
        lines = text.splitlines()
        assert lines[0].startswith("Triage review of X (proj-a) — ")  # K-33: one header line
        prefill = lines[1]
        assert prefill.startswith(words["text.prefill_prefix"] + " ")

        out = decide_findings_from_text(engine, cycle_id, text, **OWNER)

        assert (out["decided"], out["skipped"]) == (2, ["K-3"])
        stored = _stored(engine, cycle_id)
        accepted = words["response.accept_tag"].replace("{by}", "Codex")
        amended = words["response.amend_tag"].replace("{by}", "Codex")
        assert stored["K-1"] == (
            "fix", "a", f"{accepted} proposal one {words['text.owner_comment']} mine",
            "owner", prefill)
        assert stored["K-2"] == ("reject", None, f"{amended} {tricky}", "owner", prefill)
        assert stored["K-3"] == (None, None, None, None, None)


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
