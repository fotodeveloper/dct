"""#991 — the triage string table and the template dct ships.

Contract under test (spec docs/superpowers/specs/2026-10-21-default-triage-template-design.md):
- the table (dct/assets/triage-strings.json) is validated whole: the same keys
  in every language, no empty text, the required keys, the decision-text
  words consistent, and no spelling that means two things to the parser once
  normalized — across languages, the canonical tokens and the no-decision
  label (R-3); a spelling shared with the SAME meaning is fine;
- the parser reads every language: Polish and English texts give the same
  decisions, lines may mix languages, the note starts at the EARLIEST note
  separator of any language; the version 2 words (the page, accepted and
  auto words, triage lanes §6.1) are read in every language too, and the
  table keeps them apart;
- the shipped template holds no hard-coded user-visible text (text nodes,
  aria-label / placeholder / title, CSS content — R-2), reads the string
  table (the data block's `strings`) only through tx(), names only keys
  the table holds (#1145) — every key literal a tx() / th() / t() call
  names, read from the script (K-41) —, and every text helper escapes a
  hostile table value (R-1);
- the package carries the template and the table (R-6).
"""

from __future__ import annotations

import copy
import fnmatch
import json
import re
import shutil
import subprocess
import sys
import tomllib
import zipfile
from html.parser import HTMLParser
from pathlib import Path

import pytest

from dct.workflows import triage_derive
from dct.workflows import triage_strings as ts
from dct.workflows.triage import (
    DEPENDENCY_EFFECTS,
    VERIFICATION_RESULTS,
    parse_decision_batch,
)
from dct.workflows.triage_page import (
    PLAIN_FILENAME,
    SHIPPED_TEMPLATE,
    build_triage_page,
)

ROOT = Path(__file__).resolve().parent.parent
CARDS = [{"id": "K-1", "opts": [{"k": "a"}, {"k": "b"}]}, {"id": "K-2", "opts": []}]


def _table() -> dict:
    return copy.deepcopy(json.loads(ts.TABLE_PATH.read_text(encoding="utf-8")))


def _write(tmp_path, data) -> Path:
    path = tmp_path / "strings.json"
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    return path


# ── the table ────────────────────────────────────────────────────────────────


def test_the_shipped_table_is_valid_english_first_and_symmetric():
    table = ts.load_table()
    assert ts.languages() == ("en", "pl")
    assert set(table["en"]) == set(table["pl"])
    assert all(k in table["en"] for k in ts.REQUIRED_KEYS)


def _missing_key(t):
    del t["pl"]["card.context"]


def _empty_text(t):
    t["en"]["toast.copied"] = "  "


def _required_key(t):
    for lang in t.values():
        del lang["text.notes"]


def _prefill(t):
    t["en"]["text.prefill"] = "Seeded: …"


def _accept_tag(t):
    t["pl"]["response.accept_tag"] = "[przyjęta]"


def _cross_language(t):
    t["pl"]["decision.note"] = "FIX  now"  # en decision.fix, normalized


def _canonical_token(t):
    t["en"]["decision.note"] = "verify"


def _no_decision(t):
    t["en"]["decision.none"] = "Note"  # en decision.note


def _separator_forms(t):
    t["pl"]["decision.discuss"] = "Fix -> now"
    t["en"]["decision.fix"] = "fix → now"


def _notes_word(t):
    t["en"]["text.notes"] = "notes:"


def _bad_code(t):
    t["EN!"] = t.pop("pl")


def _no_default(t):
    del t["en"]


def _page_word(t):
    t["pl"]["text.page"] = "Strona:"


def _accepted_word(t):
    t["en"]["text.accepted"] = "[accepted]"


def _auto_word(t):
    t["pl"]["text.auto"] = "auto (K)"


def _accepted_reads_as_auto(t):
    t["pl"]["text.accepted"] = "AUTO"  # en text.auto, case-folded


def _accepted_starts_with_auto(t):
    t["en"]["text.accepted"] = "automatycznie przyjęta"  # pl text.auto + a word


def _proposal_note(t):
    t["en"]["text.proposal_note"] = "{by}"


def _required_v2_word(t):
    for lang in t.values():
        del lang["text.auto"]


@pytest.mark.parametrize(("mutate", "message"), [
    (_missing_key, "pl differs from the other languages — missing ['card.context']"),
    (_empty_text, "en: toast.copied is empty"),
    (_required_key, "required keys missing: text.notes"),
    (_prefill, "text.prefill must start with text.prefill_prefix"),
    (_accept_tag, "response.accept_tag needs {by}"),
    (_cross_language, "pl: decision.note"),
    (_canonical_token, "en: decision.note"),
    (_no_decision, "decision.none"),
    (_separator_forms, "means something else"),
    (_notes_word, "text.notes may not contain"),
    (_bad_code, "is not a language code"),
    (_no_default, "default language 'en' is missing"),
    (_page_word, "pl: text.page may not contain"),
    (_accepted_word, "en: text.accepted may not contain"),
    (_auto_word, "pl: text.auto may not contain"),
    (_accepted_reads_as_auto, "pl: text.accepted ('auto') reads as en: text.auto ('auto')"),
    (_accepted_starts_with_auto, "reads as pl: text.auto ('automatycznie')"),
    (_proposal_note, "en: text.proposal_note needs {by} and {note}"),
    (_required_v2_word, "required keys missing: text.auto"),
])
def test_a_malformed_table_is_refused_naming_the_problem(tmp_path, mutate, message):
    data = _table()
    mutate(data)
    with pytest.raises(ts.StringTableError, match=re.escape(message)):
        ts.load_table(_write(tmp_path, data))


def test_a_spelling_shared_with_the_same_meaning_is_allowed(tmp_path):
    data = _table()
    data["pl"]["decision.verify"] = "VERIFY"  # = the en label and the token, same meaning
    assert ts.load_table(_write(tmp_path, data))["pl"]["decision.verify"] == "VERIFY"


@pytest.mark.parametrize("raw", ["en", " PL ", "pl"])
def test_a_shipped_language_is_accepted(raw):
    assert ts.check_language(raw) == raw.strip().lower()


@pytest.mark.parametrize("raw", ["xx", "", None, 5, "en-US"])
def test_an_unknown_language_is_refused_naming_the_shipped_ones(raw):
    with pytest.raises(ValueError, match=r"unknown language .* shipped: en, pl"):
        ts.check_language(raw)


def test_fmt_fills_named_parameters_only():
    assert ts.fmt("{n} of {total} {missing} {0} {a.b}", n=1, total=2) == \
        "1 of 2 {missing} {0} {a.b}"


@pytest.mark.parametrize(("lang", "n", "word"), [
    ("pl", 1, "karta"), ("pl", 2, "karty"), ("pl", 4, "karty"), ("pl", 5, "kart"),
    ("pl", 12, "kart"), ("pl", 14, "kart"), ("pl", 22, "karty"), ("pl", 0, "kart"),
    ("en", 1, "card"), ("en", 2, "cards"), ("en", 0, "cards"),
])
def test_the_lede_counts_cards_in_the_cycles_language(lang, n, word):
    assert ts.lede(lang, n, 2, "rev-1").startswith(f"{n} {word} · rubric v2 · ")


# ── the parser reads every language ──────────────────────────────────────────

POLISH = ("Triage X (p) — decyzje ownera (2026-10-21 10:00), rubric v2:\n"
          "Punkt wyjścia: strona z propozycjami Codex — to nie są decyzje.\n"
          "K-1: Odrzuć / zaakceptuj stan · wariant (b) [inny niż rekomendacja] · uwagi: nie\n"
          "K-2: — (brak decyzji)\n")
ENGLISH = ("Triage X (p) — owner decisions (2026-10-21 10:00), rubric v2:\n"
           "Starting point: a page with proposals by Codex — these are not decisions.\n"
           "K-1: Reject / accept as is · variant (b) [not the recommended variant] · notes: nie\n"
           "K-2: — (no decision)\n")


def test_polish_and_english_texts_give_the_same_decisions():
    pl = parse_decision_batch(POLISH, cards=CARDS)
    en = parse_decision_batch(ENGLISH, cards=CARDS)
    assert pl["decisions"] == en["decisions"] == {
        "K-1": {"dec": "reject", "opt": "b", "note": "nie"}}
    assert pl["skipped"] == en["skipped"] == ["K-2"]
    assert pl["prefill_line"].startswith("Punkt wyjścia:")
    assert en["prefill_line"].startswith("Starting point:")


def test_lines_may_mix_languages_and_the_earliest_note_separator_wins():
    text = ("K-1: Fix now · wariant (a) · notes: a · uwagi: b · notes: c\n"
            "K-2: Do dyskusji · uwagi: x · notes: y\n")
    out = parse_decision_batch(text, cards=CARDS)["decisions"]
    assert out["K-1"] == {"dec": "fix", "opt": "a", "note": "a · uwagi: b · notes: c"}
    assert out["K-2"] == {"dec": "discuss", "opt": None, "note": "x · notes: y"}


@pytest.mark.parametrize(("line", "word"), [("K-1: fix · wariant (z)", "wariant"),
                                            ("K-1: fix · Variant (z)", "Variant")])
def test_an_unknown_variant_is_named_with_the_texts_own_word(line, word):
    with pytest.raises(ValueError, match=rf"{word} \(z\) is not an option of K-1"):
        parse_decision_batch(line, cards=CARDS)


DIGEST = "ab" * 32
V2_CARDS = [{"id": "K-1", "opts": [{"k": "a"}, {"k": "b"}]}, {"id": "K-2", "opts": []},
            {"id": "K-3", "opts": [{"k": "a"}]}]


@pytest.mark.parametrize("lang", ["en", "pl"])
def test_every_language_ships_the_version_2_words(lang):
    texts = ts.table()[lang]
    assert all(texts[k].strip() for k in ("text.page", "text.accepted", "text.auto",
                                          "text.proposal_note"))
    assert ts.text_words("text.page") == tuple(sorted(
        {t["text.page"] for t in ts.table().values()}, key=len, reverse=True))


@pytest.mark.parametrize("lang", ts.languages())
def test_every_language_ships_the_preview_words(lang):
    """#1150: a layout preview's text starts its header with `[<text.preview>]`
    — a word the parser finds between brackets, and no real header starts
    with a bracket."""
    texts = ts.table()[lang]
    assert texts["page.status_preview"].strip()
    assert texts["text.preview"].strip()
    assert not any(ch in texts["text.preview"] for ch in "·:()[]")
    assert not texts["text.header"].lstrip().startswith("[")


def _v2_text(lang: str) -> str:
    t = ts.table()[lang]
    return "\n".join([
        ts.fmt(t["text.header"], topic="X", project="p", stamp="2026-12-09 10:00", rubric=2),
        f"{t['text.page']}: v2 {DIGEST}",
        (f"K-1: {t['decision.fix']} · {t['text.variant']} (a) [{t['text.accepted']}]"
         f" · {t['text.notes']}: ok"),
        f"K-2: {t['decision.note']} [{t['text.auto']} K-1 (a), K-3 (a)]",
        f"K-3: {t['decision.none']} · {t['text.variant']} (a)",
    ])


def test_polish_and_english_version_2_texts_give_the_same_reading():
    pl = parse_decision_batch(_v2_text("pl"), cards=V2_CARDS)
    en = parse_decision_batch(_v2_text("en"), cards=V2_CARDS)
    assert pl == en
    assert en["page_digest"] == DIGEST
    assert en["annotations"] == {
        "K-1": {"line": 3, "accepted": True},
        "K-2": {"line": 4, "auto": [{"first": "K-1", "opt": "a"}, {"first": "K-3", "opt": "a"}]},
    }
    assert en["decisions"]["K-1"] == {"dec": "fix", "opt": "a", "note": "ok"}
    assert en["skipped_opts"] == {"K-3": "a"}


def test_the_version_2_words_may_mix_languages_and_letter_case():
    text = (f"strona: v2 {DIGEST.upper()}\n"
            "K-1: fix · variant (b) [PRZYJĘTA]\n"
            "K-2: note [Auto K-1 (b)]\n")
    out = parse_decision_batch(text, cards=V2_CARDS)
    assert out["page_digest"] == DIGEST
    assert out["annotations"]["K-1"] == {"line": 2, "accepted": True}
    assert out["annotations"]["K-2"]["auto"] == [{"first": "K-1", "opt": "b"}]


@pytest.mark.parametrize("lang", ["en", "pl"])
def test_the_accepted_note_names_the_voices_and_marks_each_proposers_words(lang):
    prefix = ts.accepted_prefix(lang, "claude-code, Codex, Gemini")
    assert ts.accepted_note(lang, ["claude-code", "Codex", "Gemini"],
                            [("Codex", "keep (a)"), ("Gemini", ""), ("Gemini", None)]) == \
        f"{prefix} Codex: keep (a)"
    assert ts.accepted_note(lang, ["claude-code"], []) == ts.accepted_prefix(lang, "claude-code")
    assert ts.accepted_note(lang, ["A", "B"], [("A", "x"), ("B", "y · z")]) == \
        f"{ts.accepted_prefix(lang, 'A, B')} A: x · B: y · z"


def test_an_unknown_label_lists_the_labels_of_every_language():
    with pytest.raises(ValueError, match="Fix now.*Fix teraz.*fix"):
        parse_decision_batch("K-1: Fix maybe", cards=CARDS)


# ── the shipped template ─────────────────────────────────────────────────────


def _shipped() -> str:
    return SHIPPED_TEMPLATE.read_text(encoding="utf-8")


def _script(page: str) -> str:
    start = page.index("<script>\n(function")
    return page[start:page.index("</script>", start)]


class _Visible(HTMLParser):
    """Text nodes and attributes outside <script>, <style> and comments."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.skip = 0
        self.texts: list[str] = []
        self.attrs: list[tuple[str, str, str]] = []

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style"):
            self.skip += 1
        self.attrs.extend((tag, k, v or "") for k, v in attrs)

    def handle_endtag(self, tag):
        if tag in ("script", "style"):
            self.skip -= 1

    def handle_data(self, data):
        if not self.skip and data.strip():
            self.texts.append(data.strip())


def test_the_template_has_no_hard_coded_visible_text():
    """R-2: every visible text comes from STRINGS. Allowed: placeholders,
    punctuation, digits, the product word 'Triage' and the rubric letters."""
    parser = _Visible()
    parser.feed(_shipped())
    for text in parser.texts:
        rest = re.sub(r"\{\{[^{}]*\}\}|\bTriage\b|S O E K", "", text)
        assert not re.search(r"[^\W\d_]", rest), f"hard-coded text: {text!r}"
    for tag, name, value in parser.attrs:
        assert name not in ("aria-label", "placeholder", "title", "alt"), (tag, name, value)
    css = _shipped()[_shipped().index("<style>"):_shipped().index("</style>")]
    for content in re.findall(r"(?<![-\w])content:\s*([^;]+);", css):
        assert content.startswith("attr(") or not re.search(r"[^\W\d_]", content), content


def test_no_table_text_is_copied_into_the_template():
    page = re.sub(r"<!--.*?-->", "", _shipped(), flags=re.DOTALL)  # the contract comment
    page = re.sub(r"^\s*//.*$", "", page, flags=re.MULTILINE)  # script comments
    for lang, texts in ts.table().items():
        for key, text in texts.items():
            if len(text) >= 12 and "{" not in text:
                assert text not in page, f"{lang}:{key} is hard-coded in the template"
    assert not re.search(r"[ąćęłńóśźż]", page, re.IGNORECASE)


def test_every_key_the_template_names_is_in_the_table():
    """#1145: every text of the page comes from the table — each literal key
    of the script and of the data-t* / data-rich attributes, and each key
    the script composes from a family (a lane and its hint, a verification
    result, a dependency effect), exists in every language."""
    page = _shipped()
    table = ts.table()
    spaces = "|".join(sorted({key.split(".")[0] for key in table["en"]}))
    named = {key for key in re.findall(rf"'((?:{spaces})\.[a-z_]+)'", _script(page))
             if key != PLAIN_FILENAME and not key.endswith("_")}  # a family's prefix
    named |= set(re.findall(r'data-(?:t|t-aria|t-placeholder|rich)="([^"]+)"', page))
    named |= {f"lane.{lane}{suffix}" for lane in triage_derive.LANE_ORDER
              for suffix in ("", "_hint", "_short")}
    named |= {f"verify.{result}" for result in VERIFICATION_RESULTS}
    named |= {f"dep.opt_{effect}" for effect in DEPENDENCY_EFFECTS}
    assert len(named) > 100
    for lang, texts in table.items():
        assert not sorted(named - set(texts)), (lang, sorted(named - set(texts)))


_STRING_READERS = re.compile(r"(?<![\w$.])(tx|th|t)\(")
_KEY_LITERAL = re.compile(r"'([a-z][a-z0-9_]*\.[a-z0-9_.]*)'(\s*\+)?")


def _first_argument(script: str, start: int) -> str:
    """The first argument of the call whose '(' ends at `start`, up to its
    top-level ',' or ')' (quoted text skipped)."""
    depth, quote = 0, None
    for i in range(start, len(script)):
        ch = script[i]
        if quote:
            quote = None if ch == quote and script[i - 1] != "\\" else quote
        elif ch in "'\"`":
            quote = ch
        elif ch in "([{":
            depth += 1
        elif ch in ")]}" and depth:
            depth -= 1
        elif ch in ",)":
            return script[start:i]
    raise AssertionError(f"unclosed call at {start}")


def _unknown_keys(page: str, texts: dict) -> list[str]:
    """Every key literal in the first argument of a tx() / th() / t() call
    of the page's script that the table `texts` lacks — read from the
    script, never from the table's own key spaces; a literal followed by
    '+' is a family prefix and must start some key."""
    script = _script(page)
    missing = []
    for call in _STRING_READERS.finditer(script):
        for m in _KEY_LITERAL.finditer(_first_argument(script, call.end())):
            key, prefix = m.group(1), m.group(2)
            if not (any(k.startswith(key) for k in texts) if prefix else key in texts):
                missing.append(key)
    return missing


def test_every_key_a_text_reader_names_is_in_the_table():
    """K-41: a misspelled key space (`progres.details`) is found too."""
    page = _shipped()
    assert len(_STRING_READERS.findall(_script(page))) > 100
    for lang, texts in ts.table().items():
        assert _unknown_keys(page, texts) == [], lang
    for typo, found in (("tx('progres.details')", "progres.details"),
                        ("th('lane.' + ln + '_hint')", None), ("th('lanes.' + ln)", "lanes."),
                        ("tx(on ? 'button.show_done' : 'buton.hide_done')", "buton.hide_done")):
        mutated = page.replace("applyStrings();", f"applyStrings(); {typo};", 1)
        assert _unknown_keys(mutated, ts.table()["en"]) == ([found] if found else []), typo


@pytest.mark.parametrize(("lang", "missing_answer"), [("en", "has not answered"),
                                                      ("pl", "nie odpowiedział")])
def test_the_key_lane_hint_names_both_reasons_a_card_is_there(lang, missing_answer):
    """K-37: a spec-gap card is in `key` when the voices differ OR an answer
    is missing (§4.2 item 1), so the hint names both."""
    hint = ts.strings(lang)["lane.key_hint"]
    assert missing_answer in hint
    assert ("different" if lang == "en" else "różne") in hint


def test_strings_are_read_only_through_tx_and_never_concatenated_raw_into_html():
    """R-1 (static half): STRINGS is read in one place; a line that builds an
    HTML string never calls tx() — it uses th() — and wraps every label it
    takes from decLabel() / classLabel() in escapeHtml() or passes it as a
    th() parameter (escaped with the whole text)."""
    script = _script(_shipped())
    code = [ln for ln in script.splitlines() if not ln.lstrip().startswith("//")]
    reads = [ln for ln in code if re.search(r"STRINGS\s*[\[.,)]", ln)]
    assert len(reads) == 2, reads  # tx()'s lookup and the generate() input
    for line in code:
        if "'<" not in line:
            continue
        assert "tx(" not in line, line
        for m in re.finditer(r"(decLabel|classLabel)\(", line):
            before = line[:m.start()]
            assert before.endswith(("escapeHtml(", "cls: ")), line


HOSTILE = "</script><b onmouseover=\"x\">'&' {n} **bold** `code` <i>"


@pytest.mark.slow
def test_every_text_helper_escapes_a_hostile_table_value(tmp_path):
    """R-1 (dynamic half): the helpers the page uses, run from the shipped
    file with a hostile table, emit no markup but their own."""
    node = shutil.which("node")
    if node is None:
        pytest.skip("node not installed")
    page = _shipped()

    def region(name: str) -> str:
        return page[page.index(f"// <{name}>"):page.index(f"// </{name}>")]

    script = tmp_path / "helpers.js"
    script.write_text(
        region("decision-text") + f"\nconst STRINGS = {json.dumps({'k': HOSTILE})};\n"
        + region("text-helpers") + "\nprocess.stdout.write(JSON.stringify("
        "{tx: tx('k', {n: 1}), th: th('k', {n: '<x>'}), rich: richHtml(tx('k')),"
        " text: textHtml(tx('k')), missing: th('<none>')}));\n", encoding="utf-8")
    run = subprocess.run([node, str(script)], capture_output=True, text=True, check=False)
    assert run.returncode == 0, run.stderr
    out = json.loads(run.stdout)
    assert out["tx"] == HOSTILE.replace("{n}", "1")  # plain text, for textContent only
    for key in ("th", "rich", "text", "missing"):
        markup = re.findall(r"<[^>]*>", out[key])
        assert set(markup) <= {"<b>", "</b>", "<code>", "</code>"}, (key, out[key])
        assert '"' not in out[key] and "'" not in out[key], (key, out[key])
    assert "&lt;x&gt;" in out["th"]  # a parameter is escaped with the text
    assert "<b>bold</b>" in out["rich"] and "<code>code</code>" in out["text"]


@pytest.mark.slow
@pytest.mark.parametrize("lang", ["en", "pl"])
def test_the_shipped_template_builds_and_its_script_parses(tmp_path, lang):
    node = shutil.which("node")
    if node is None:
        pytest.skip("node not installed")
    export = {"cycle": {"id": 3, "project": "proj-a", "code": "rev-1", "topic": "T",
                        "scope": None, "rubric_version": 2, "language": lang,
                        "opened_at": "2026-10-21T08:00:00"},
              "cards": [], "closed": None, "suggested": None}
    page = build_triage_page(export, _shipped())
    assert "triage-proj-a-rev-1-c3-v1" in page
    script = tmp_path / "page.js"
    script.write_text(_script(page).removeprefix("<script>"), encoding="utf-8")
    check = subprocess.run([node, "--check", str(script)], capture_output=True, text=True,
                           check=False)
    assert check.returncode == 0, check.stderr


def test_an_override_written_for_the_js_constants_is_refused_with_the_upgrade_path():
    """R-4 / #931: a template that still has the build fill its constants
    (here the shipped page as it was before the data block) builds no more;
    the refusal names the block and both ways out."""
    old = (_shipped()
           .replace('<script type="application/json" id="triage-data">{}</script>\n', "")
           .replace("const STRINGS = DATA.strings;", "const STRINGS = {};"))
    export = {"cycle": {"id": 1, "project": "p", "code": "c", "topic": "t", "rubric_version": 2,
                        "language": "pl", "opened_at": "2026-10-21"},
              "cards": [], "closed": None, "suggested": None}
    with pytest.raises(ValueError,
                       match=r"const STRINGS.*triage-data.*\[triage\] template.*--template"):
        build_triage_page(export, old)


# ── the package (R-6) ────────────────────────────────────────────────────────


def test_package_data_covers_the_shipped_template_and_table():
    patterns = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))[
        "tool"]["setuptools"]["package-data"]["dct"]
    for asset in (SHIPPED_TEMPLATE, ts.TABLE_PATH):
        relative = asset.relative_to(ROOT / "dct").as_posix()
        assert any(fnmatch.fnmatch(relative, p) for p in patterns), relative


@pytest.mark.slow
def test_a_built_wheel_renders_a_page_outside_the_checkout(tmp_path):
    """The installed package finds its template and table: a wheel is built,
    unpacked away from the checkout and used to build a page there."""
    probe = subprocess.run([sys.executable, "-m", "pip", "--version"], capture_output=True,
                           check=False)
    if probe.returncode != 0:
        pytest.skip("pip not available to build a wheel")
    dist = tmp_path / "dist"
    build = subprocess.run(
        [sys.executable, "-m", "pip", "wheel", "--no-deps", "-w", str(dist), str(ROOT)],
        capture_output=True, text=True, check=False)
    if build.returncode != 0:
        pytest.skip(f"cannot build a wheel here: {build.stderr.strip()[-200:]}")
    wheel = next(dist.glob("*.whl"))
    site = tmp_path / "site"
    with zipfile.ZipFile(wheel) as zf:
        names = set(zf.namelist())
        assert {"dct/assets/triage-page.html", "dct/assets/triage-strings.json"} <= names
        zf.extractall(site)
    code = (
        "from dct.workflows.triage_page import SHIPPED_TEMPLATE, build_triage_page\n"
        "e = {'cycle': {'id': 1, 'project': 'p', 'code': 'c', 'topic': 't',"
        " 'rubric_version': 2, 'language': 'pl', 'opened_at': '2026-10-21'},"
        " 'cards': [], 'closed': None, 'suggested': None}\n"
        "page = build_triage_page(e, SHIPPED_TEMPLATE.read_text(encoding='utf-8'))\n"
        f"assert str(SHIPPED_TEMPLATE).startswith({str(site)!r}), SHIPPED_TEMPLATE\n"
        "assert 'Otwarty' in page\n")
    run = subprocess.run([sys.executable, "-c", code], cwd=tmp_path, capture_output=True,
                         text=True, check=False, env={"PYTHONPATH": str(site), "PATH": ""})
    assert run.returncode == 0, run.stderr
