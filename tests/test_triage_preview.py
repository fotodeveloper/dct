"""#1150 — the layout preview of a triage page (`dct triage page --preview`).

Contract under test:
- build_triage_page(..., preview=True) builds the page of ANY cycle, open
  or closed, as if it were open: `closed` is null in the data block while
  the cards, participants, proposals, verifications, dependencies and the
  digest stay as exported; the block says `preview: true`; its storage key
  is one no real page of any cycle uses, so a preview never shares a
  browser draft with a real page; the status line is page.status_preview
  of the cycle's language;
- the preview's decision text — the shipped page's own buildDecisionText —
  starts its header line with `[<text.preview>]`; parse_decision_batch and
  decide_findings_from_text refuse such a text naming the preview and
  write nothing, while a real page's text of the same form still parses;
- `dct triage page --preview` writes the page (and plain.json with
  --plain) but neither cards.json nor cards-blind.json, names a directory
  target `<safe code>-preview.html` (never the real page's name), keeps
  the --force rule and records nothing — on the read-only engine too.
"""

from __future__ import annotations

import re
import sqlite3

import pytest
from conftest import run_cli
from test_readonly_engine import _cli, _rollback_journal_db, _state
from test_triage_page import (
    SKELETON,
    _data,
    _decision_text,
    _export,
    _ledger_cycle,
    _run_page,
    _shipped_page,
    _stored,
)

from dct import cli
from dct.db import get_engine
from dct.workflows import triage_strings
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
from dct.workflows.triage_page import build_triage_page
from dct.workflows.triage_strings import fmt, strings

OWNER = {"decided_by": "owner", "decision_source": "chat 2026-12-10"}
PREVIEW_REFUSAL = r"layout preview.*records nothing.*nothing was recorded"


# ── the page data ────────────────────────────────────────────────────────────


def _rich_export(**over):
    """A version 2 export of a CLOSED cycle with a proposal, a verification
    and a dependency."""
    export = _export(
        version=2, digest="cd" * 32,
        participants=[{"id": 1, "label": "me", "role": "coordinator", "withdrawn": False},
                      {"id": 2, "label": "Codex", "role": "counter", "withdrawn": False}],
        proposals={"K-1": [{"by": "me", "role": "coordinator",
                            "baseline": {"dec": "fix", "opt": "a"}},
                           {"by": "Codex", "role": "counter", "dec": "fix", "opt": "a",
                            "note": "n", "rev": 1, "stale": False,
                            "was": {"dec": None, "opt": None}, "reason": None}]},
        dependencies=[{"first": "K-1", "opt": "a", "then": "K-2", "effect": "moot",
                       "why": "w", "text": "t"}],
        decided=None,
        closed={"date": "2026-10-14", "source": "chat", "rubric": 2, "notes": [],
                "answers": {"K-1": {"dec": "fix", "opt": "a", "note": None, "basis": "own"}}},
        cycle={"closed_at": "2026-10-14T09:00:00", "lanes": True})
    export["cards"][0]["verified"] = [{"result": "reproduced", "text": "red test",
                                       "evidence": None, "by": "me", "date": "2026-10-13",
                                       "changed": {}, "reason": None}]
    export.update(over)
    return export


def test_a_preview_of_a_closed_cycle_is_built_as_if_it_were_open():
    export = _rich_export()
    page = build_triage_page(export, SKELETON, preview=True)
    data = _data(page)
    assert data["closed"] is None and data["preview"] is True
    for key in ("cards", "participants", "proposals", "dependencies", "digest", "decided"):
        assert data[key] == export[key], key
    assert data["lanes"] is True
    assert "2026-10-12" in page and "2026-10-14" not in page  # dated like an open cycle


def test_a_preview_differs_from_the_real_page_only_by_its_mark_and_storage_key():
    export = _rich_export(closed=None)
    real = _data(build_triage_page(export, SKELETON))
    preview = _data(build_triage_page(export, SKELETON, preview=True))
    assert (real["preview"], preview["preview"]) == (False, True)
    assert real["storageKey"] == "triage-proj-a-rev-1-c7-v1"
    assert preview["storageKey"] == "triage-proj-a-rev-1-c7-preview-v1"
    same = {"preview", "storageKey"}
    assert {k: v for k, v in real.items() if k not in same} == \
        {k: v for k, v in preview.items() if k not in same}


# (project, cycle id, code) — cycle ids are global, so each is used once.
CYCLES = [("proj-a", 7, "rev-1"), ("proj-a", 8, "preview"), ("proj-a", 1, "c7-preview"),
          ("proj-a-c7", 2, "preview"), ("p", 3, "c1-preview-v1"), ("p", 4, "!!!")]


def test_no_preview_shares_a_storage_key_with_any_real_page():
    """The real key ends in `-c<id>-v1`, the preview's in
    `-c<id>-preview-v1`: codes and projects that spell `preview` or
    `c<digits>` cannot make the two meet."""
    def key(project, cycle_id, code, preview):
        export = _export(cycle={"project": project, "id": cycle_id, "code": code})
        return _data(build_triage_page(export, SKELETON, preview=preview))["storageKey"]

    real = {key(*c, False) for c in CYCLES}
    previews = {key(*c, True) for c in CYCLES}
    assert len(real) == len(previews) == len(CYCLES)
    assert not real & previews
    assert all(re.fullmatch(r"triage-[a-z0-9-]+-c[0-9]+-preview-v1", k) for k in previews)


@pytest.mark.parametrize("value", ["yes", 1, None])
def test_preview_must_be_true_or_false(value):
    with pytest.raises(ValueError, match="preview must be true or false"):
        build_triage_page(_export(), SKELETON, preview=value)


@pytest.mark.slow
@pytest.mark.parametrize("lang", triage_strings.languages())
@pytest.mark.parametrize("proposals", [False, True], ids=["alone", "with-proposals"])
def test_the_status_line_says_preview_in_the_cycles_language(tmp_path, lang, proposals):
    """K-42: the shipped page, run whole (test_triage_page._run_page), ends
    its start-up with page.status_preview of the cycle's language in the
    status element — also when the proposals' status line came first."""
    over = {"participants": [{"id": 1, "label": "me", "role": "coordinator", "withdrawn": False},
                             {"id": 2, "label": "Codex", "role": "counter", "withdrawn": False}]
            } if proposals else {}
    page = _shipped_page(_export(cycle={"language": lang}, **over), preview=True)
    status = _run_page(page, "report(function () { return view(BY_ID.status); });", tmp_path)
    assert status["text"] == strings(lang)["page.status_preview"] != ""
    assert status["cls"] == "status preview"
    real = _run_page(_shipped_page(_export(cycle={"language": lang}, **over)),
                     "report(function () { return view(BY_ID.status); });", tmp_path)
    assert real["text"] != status["text"] and "preview" not in real["cls"]


def test_the_status_line_differs_per_language():
    texts = {strings(lang)["page.status_preview"] for lang in triage_strings.languages()}
    assert len(texts) == len(triage_strings.languages())


# ── the parser ───────────────────────────────────────────────────────────────

CARDS = [{"id": "K-1", "opts": [{"k": "a"}]}, {"id": "K-2", "opts": []}]


def _header(lang: str) -> str:
    return fmt(strings(lang)["text.header"], topic="X", project="p",
               stamp="2026-12-10 10:00", rubric=2)


@pytest.mark.parametrize("lang", triage_strings.languages())
@pytest.mark.parametrize("spell", [str, str.upper, lambda w: f"  {w}  "])
def test_a_text_from_a_preview_is_refused_naming_the_preview(lang, spell):
    word = spell(strings(lang)["text.preview"])
    text = f"[{word}] {_header(lang)}\nK-1: fix · variant (a)\n"
    with pytest.raises(ValueError, match=rf"^line 1: .*{PREVIEW_REFUSAL}"):
        parse_decision_batch(text, cards=CARDS)


def test_the_preview_word_of_another_language_is_refused_too():
    other = strings("pl")["text.preview"]
    with pytest.raises(ValueError, match=PREVIEW_REFUSAL):
        parse_decision_batch(f"[{other}] {_header('en')}\nK-2: note\n", cards=CARDS)


def test_a_preview_text_that_lost_its_line_breaks_is_refused_as_a_preview_first():
    word = strings("en")["text.preview"]
    with pytest.raises(ValueError, match=rf"^line 1: .*{PREVIEW_REFUSAL}.*line breaks"):
        parse_decision_batch(f"[{word}] {_header('en')} K-1: fix", cards=CARDS)


def test_a_real_header_quoting_the_preview_word_in_its_topic_still_parses():
    """Only a header STARTING with the bracketed word is a preview's: a
    real header starts with `Triage`."""
    word = strings("en")["text.preview"]
    header = fmt(strings("en")["text.header"], topic=f"[{word}] X", project="p",
                 stamp="2026-12-10 10:00", rubric=2)
    out = parse_decision_batch(f"{header}\nK-1: fix · notes: [{word}]\n", cards=CARDS)
    assert out["decisions"] == {"K-1": {"dec": "fix", "opt": None, "note": f"[{word}]"}}


# ── the shipped page's text, through the ledger ──────────────────────────────


@pytest.mark.slow
@pytest.mark.parametrize("lang", ["en", "pl"])
def test_the_previews_text_is_refused_and_the_real_pages_text_is_decided(engine, tmp_path,
                                                                         lang):
    words = strings(lang)
    cycle_id = _ledger_cycle(engine, language=lang)
    suggest_findings(engine, cycle_id, "Codex", {"K-1": {"dec": "fix", "opt": "a"}})
    export = export_triage(engine, cycle_id)
    form = {"K-1": {"dec": "fix", "opt": "a", "note": "ok"},
            "K-2": {"dec": "backlog", "opt": "", "note": ""}}

    text = _decision_text(export, form, tmp_path, preview=True)
    assert text.splitlines()[0].startswith(f"[{words['text.preview']}] Triage ")
    with pytest.raises(ValueError, match=PREVIEW_REFUSAL):
        decide_findings_from_text(engine, cycle_id, text, **OWNER)
    assert all(v[0] is None for v in _stored(engine, cycle_id).values())
    assert export_triage(engine, cycle_id) == export

    real = _decision_text(export, form, tmp_path)
    assert real.splitlines()[0].startswith("Triage ")
    assert real.splitlines()[1:] == text.splitlines()[1:]
    out = decide_findings_from_text(engine, cycle_id, real, **OWNER)
    assert out["decided"] == 2
    assert _stored(engine, cycle_id)["K-1"][:3] == ("fix", "a", "ok")


@pytest.mark.slow
def test_a_closed_cycles_preview_text_is_refused_as_a_preview(engine, tmp_path):
    """The parse runs before the cycle is even locked: the refusal names the
    preview, not the close."""
    cycle_id = _ledger_cycle(engine, language="en")
    decide_findings(engine, cycle_id, {"K-1": {"dec": "fix", "opt": "a"}}, **OWNER)
    close_triage(engine, cycle_id, source="chat")
    before = _stored(engine, cycle_id)
    text = _decision_text(export_triage(engine, cycle_id),
                          {"K-2": {"dec": "note", "opt": "", "note": ""}}, tmp_path, preview=True)
    with pytest.raises(ValueError, match=PREVIEW_REFUSAL):
        decide_findings_from_text(engine, cycle_id, text, **OWNER)
    assert _stored(engine, cycle_id) == before


# ── the command ──────────────────────────────────────────────────────────────


def _finding(**over):
    base = {"title": "Lost update", "fp": "last write wins at save by a race", "S": 2,
            "O": 1, "E": 2, "K": "M", "origin": "pre", "type": "correctness", "src": "codex",
            "opts": [{"k": "a", "t": "Row lock", "rec": True}, {"k": "b", "t": "Retry"}]}
    base.update(over)
    return base


@pytest.fixture
def rev(cli_engine):
    """Cycle 'rev-2' of proj-a: K-1 (options a, b), K-2 (option a) and a
    counter voice."""
    cycle_id = open_triage(cli_engine, "proj-a", "rev-2", "review two", "claude-code")["cycle_id"]
    record_findings(cli_engine, cycle_id, [
        _finding(), _finding(fp="second fp", title="Second", opts=[{"k": "a", "t": "x"}])])
    suggest_findings(cli_engine, cycle_id, "Codex", {"K-1": {"dec": "fix", "opt": "a"}})
    return cycle_id


@pytest.fixture
def template(tmp_path):
    path = tmp_path / "tpl" / "triage-template.html"
    path.parent.mkdir()
    path.write_text(SKELETON, encoding="utf-8")
    return path


def _page(monkeypatch, capsys, template, out, *extra):
    """(exit code, stdout, stderr) of `dct triage page rev-2 … --out <out>`."""
    code = 0
    try:
        run_cli(monkeypatch, ["triage", "page", "rev-2", "--project", "proj-a",
                              "--template", str(template), "--out", str(out), *extra])
    except SystemExit as exc:
        code = exc.code
    captured = capsys.readouterr()
    return code, captured.out, captured.err


def _files(directory) -> list[str]:
    return sorted(p.name for p in directory.iterdir() if p.is_file())


def test_preview_requires_out():
    with pytest.raises(SystemExit) as exc:
        cli.build_parser().parse_args(["triage", "page", "rev-2", "--preview"])
    assert exc.value.code == 2
    args = cli.build_parser().parse_args(["triage", "page", "rev-2", "--preview", "--out", "o"])
    assert args.preview is True


def test_a_preview_of_an_open_cycle_writes_only_the_page(monkeypatch, capsys, cli_engine, rev,
                                                        template, tmp_path):
    out = tmp_path / "site" / "p.html"
    out.parent.mkdir()
    code, stdout, err = _page(monkeypatch, capsys, template, out, "--preview")
    assert code == 0, err
    assert stdout == f"{out}: layout preview, 2 cards, cycle closed=no, records nothing\n"
    assert _files(out.parent) == ["p.html"]
    data = _data(out.read_text(encoding="utf-8"))
    export = export_triage(cli_engine, rev)
    assert data["preview"] is True and data["closed"] is None
    assert data["storageKey"] == f"triage-proj-a-rev-2-c{rev}-preview-v1"
    for key in ("cards", "proposals", "participants", "digest"):
        assert data[key] == export[key], key


def test_a_preview_of_a_closed_cycle_is_open_and_the_ledger_stays_as_it_was(
        monkeypatch, capsys, cli_engine, rev, template, tmp_path):
    verify_finding(cli_engine, rev, "K-2", "reproduced", "red test", "claude-code")
    set_dependencies(cli_engine, rev, [{"first": "K-1", "opt": "a", "then": ["K-2"],
                                        "effect": "moot", "why": "w", "text": "t"}],
                     "claude-code")
    decide_findings(cli_engine, rev, {"K-1": {"dec": "fix", "opt": "a"}}, **OWNER)
    close_triage(cli_engine, rev, source="chat")
    before = export_triage(cli_engine, rev)
    out = tmp_path / "closed-preview.html"

    code, stdout, err = _page(monkeypatch, capsys, template, out, "--preview")

    assert code == 0, err
    assert stdout == f"{out}: layout preview, 2 cards, cycle closed=yes, records nothing\n"
    data = _data(out.read_text(encoding="utf-8"))
    assert data["closed"] is None and data["preview"] is True
    for key in ("cards", "participants", "proposals", "dependencies", "digest"):
        assert data[key] == before[key], key
    assert data["cards"][1]["verified"][0]["text"] == "red test"
    assert export_triage(cli_engine, rev) == before


def test_a_preview_into_a_directory_never_takes_the_real_pages_name(
        monkeypatch, capsys, rev, template, tmp_path):
    site = tmp_path / "site"
    site.mkdir()
    assert _page(monkeypatch, capsys, template, site)[0] == 0
    real = (site / "rev-2.html").read_bytes()
    code, stdout, err = _page(monkeypatch, capsys, template, site, "--preview")
    assert code == 0, err
    assert stdout.startswith(f"{site / 'rev-2-preview.html'}: layout preview")
    assert (site / "rev-2.html").read_bytes() == real
    assert _data((site / "rev-2-preview.html").read_text(encoding="utf-8"))["preview"] is True


def test_a_preview_keeps_the_force_rule(monkeypatch, capsys, rev, template, tmp_path):
    out = tmp_path / "rev-2.html"
    out.write_text("published", encoding="utf-8")
    code, _o, err = _page(monkeypatch, capsys, template, out, "--preview")
    assert code == 1 and "already exists — pass --force" in err
    assert out.read_text(encoding="utf-8") == "published"
    assert _page(monkeypatch, capsys, template, out, "--preview", "--force")[0] == 0
    assert _data(out.read_text(encoding="utf-8"))["preview"] is True


def test_a_preview_takes_the_plain_layer_beside_it(monkeypatch, capsys, rev, template,
                                                  tmp_path):
    source = tmp_path / "src" / "plain-src.json"
    source.parent.mkdir()
    source.write_text('{"cards": {"K-1": {"title": "Plain"}}}', encoding="utf-8")
    site = tmp_path / "site"
    site.mkdir()
    code, stdout, err = _page(monkeypatch, capsys, template, site / "p.html", "--preview",
                              "--plain", str(source))
    assert code == 0, err
    assert _files(site) == ["p.html", "plain.json"]
    assert (site / "plain.json").read_bytes() == source.read_bytes()
    assert stdout.splitlines()[1] == f"{site / 'plain.json'}: plain layer, 1 cards"


@pytest.mark.slow
def test_a_preview_of_a_closed_cycle_on_the_read_only_engine_changes_nothing(tmp_path):
    db_path = tmp_path / "triage.db"
    _rollback_journal_db(db_path)
    eng = get_engine(f"sqlite:///{db_path}")
    cycle_id = open_triage(eng, "proj-a", "rev-1", "review", "me")["cycle_id"]
    record_findings(eng, cycle_id, [_finding()])
    suggest_findings(eng, cycle_id, "Codex", {"K-1": {"dec": "fix", "opt": "a"}})
    decide_findings(eng, cycle_id, {"K-1": {"dec": "fix", "opt": "a"}}, **OWNER)
    close_triage(eng, cycle_id, source="chat")
    eng.dispose()
    with sqlite3.connect(db_path) as conn:
        assert conn.execute("PRAGMA journal_mode=DELETE").fetchone()[0] == "delete"
    conn.close()
    before = _state(db_path)

    run = _cli(db_path, ["triage", "page", "rev-1", "--project", "proj-a", "--template",
                         "triage-template.html", "--out", "rev-1-preview.html", "--preview"],
               tmp_path)

    assert run.returncode == 0, run.stdout + run.stderr
    assert "layout preview, 1 cards, cycle closed=yes, records nothing" in run.stdout
    data = _data((tmp_path / "rev-1-preview.html").read_text(encoding="utf-8"))
    assert data["closed"] is None and data["preview"] is True
    assert not [p for p in tmp_path.iterdir() if p.suffix == ".json"]
    assert _state(db_path) == before
