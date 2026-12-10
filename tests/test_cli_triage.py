"""`dct triage export / page / record / suggest / verify / deps / annotate /
withdraw / decide / accept / close` — the triage CLI (#909, #930, #1140,
triage lanes).

Driven through `cli.main()` on a patched argv (parser wiring + dispatch end to
end) against the fixture engine (`cli_engine`, project 'proj-a'). Expectations:
`export` prints the workflow export as JSON with the texts as recorded (D7: the
JS constant declarations it printed before match no template any more;
`--json` stays accepted and changes nothing), `--blind` the blind projection;
the positional cycle is always a code within the project, an id goes through
--cycle-id (K-13).

#930: `page` builds the page from the export into a copy of the template
(test_triage_page.SKELETON), keeps every value inert inside the page's data
block (K-1), never loses an existing file, prints the digest of the export it
built from and writes cards.json and cards-blind.json beside it, both from
one read of the cycle (export_triage_pair); `decide` /
`accept` / `close` are CLI writers over the same workflow functions as the MCP
tools; every command shares one addressing matrix (code with the CWD's project
or --project, --cycle-id, both / neither refused, a digit code is a code).

#1140, triage lanes: `record` / `suggest` / `verify` / `deps` / `annotate` take
the MCP tool's own argument from a file (or stdin) and hand it to the same core
function — a refused file (bad JSON, a duplicate key, one invalid entry, a
closed cycle) writes nothing.
"""

from __future__ import annotations

import io
import json
import os
import stat
from html.parser import HTMLParser

import pytest
import sqlalchemy as sa
from conftest import run_cli
from test_triage_page import SKELETON  # the one template fixture (a minimal copy)
from test_triage_page import _constant as _page_constant

from dct import cli
from dct.core.projects import create_project
from dct.db import findings as findings_table
from dct.workflows.triage import (
    close_triage,
    decide_findings,
    export_triage,
    export_triage_pair,
    open_triage,
    record_findings,
    suggest_findings,
    verify_finding,
)


def _finding(**over):
    base = {"title": "Lost update on concurrent edit", "fp": "last write wins at save by a race",
            "S": 2, "O": 1, "E": 2, "K": "M", "origin": "pre", "type": "correctness",
            "src": "codex", "ctx": ["Zażółć gęślą jaźń."],
            "opts": [{"k": "a", "t": "Row lock", "rec": True, "root": True}]}
    base.update(over)
    return base


# _finding()'s class is backlog with option (a) recommended, so the
# coordinator's baseline is backlog (a): a counter voice proposing the same
# agrees with it.
AGREED = {"dec": "backlog", "opt": "a"}


@pytest.fixture
def cycle(cli_engine):
    cycle_id = open_triage(cli_engine, "proj-a", "rev-1", "review", "claude-code")["cycle_id"]
    record_findings(cli_engine, cycle_id, [_finding()])
    return cycle_id


def _export(monkeypatch, capsys, *argv):
    run_cli(monkeypatch, ["triage", "export", *argv])
    return capsys.readouterr().out


def test_parser_wiring():
    args = cli.build_parser().parse_args(["triage", "export", "rev-1", "--project", "p", "--json"])
    assert (args.command, args.triage_command, args.cycle, args.project, args.json) == (
        "triage", "export", "rev-1", "p", True)


def test_json_output_equals_the_workflow_export(monkeypatch, capsys, cli_engine, cycle):
    decide_findings(cli_engine, cycle, {"K-1": {"dec": "fix", "opt": "a", "note": "ok"}},
                    decided_by="owner", decision_source="chat 2026-10-13")
    close_triage(cli_engine, cycle, source="chat")
    out = json.loads(_export(monkeypatch, capsys, "rev-1", "--project", "proj-a", "--json"))
    assert out == json.loads(json.dumps(export_triage(cli_engine, cycle)))
    assert out["closed"]["answers"]["K-1"]["dec"] == "fix"


def test_default_output_is_the_json_export(monkeypatch, capsys, cli_engine, cycle):
    """D7: the JS constant declarations match no template any more — the
    export prints as JSON, and --json is accepted and changes nothing."""
    text = _export(monkeypatch, capsys, "rev-1", "--project", "proj-a")
    assert text == _export(monkeypatch, capsys, "rev-1", "--project", "proj-a", "--json")
    assert json.loads(text) == json.loads(json.dumps(export_triage(cli_engine, cycle)))
    assert "const " not in text
    assert "Zażółć gęślą jaźń." in text  # readable, not \\u-escaped


def test_blind_output_is_the_blind_projection(monkeypatch, capsys, cli_engine, cycle):
    suggest_findings(cli_engine, cycle, "Codex", {"K-1": AGREED})
    verify_finding(cli_engine, cycle, "K-1", "reproduced", "red test", "claude-code",
                   changes={"E": 3}, reason="a test reproduces it")
    out = json.loads(_export(monkeypatch, capsys, "rev-1", "--project", "proj-a", "--blind"))
    assert out == json.loads(json.dumps(export_triage(cli_engine, cycle, blind=True)))
    assert set(out) == {"cycle", "cards"}
    assert out["cards"][0]["verified"] == [{"result": "reproduced", "text": "red test",
                                            "evidence": None}]
    assert "Codex" not in json.dumps(out) and "claude-code" not in json.dumps(out)


def test_cycle_id_is_accepted_with_or_without_project(monkeypatch, capsys, cycle):
    for extra in ((), ("--project", "proj-a")):
        out = json.loads(_export(monkeypatch, capsys, "--cycle-id", str(cycle), *extra, "--json"))
        assert out["cycle"]["code"] == "rev-1"


def test_a_digit_only_cycle_is_a_code_never_an_id(monkeypatch, capsys, cli_engine, cycle):
    """Cycle #1 exists; the positional "1" is a code — found when a cycle is
    CODED "1", refused when none is, never guessed to mean id #1."""
    assert cycle == 1
    with pytest.raises(SystemExit):
        _export(monkeypatch, capsys, "1", "--project", "proj-a")
    assert "No triage cycle '1'" in capsys.readouterr().err
    coded = open_triage(cli_engine, "proj-a", "1", "digit code", "me")["cycle_id"]
    out = json.loads(_export(monkeypatch, capsys, "1", "--project", "proj-a", "--json"))
    assert out["cycle"]["id"] == coded


@pytest.mark.parametrize(("ref", "message"), [
    (("rev-1",), "No triage cycle 'rev-1' in project 'proj-b'"),
    (("--cycle-id", "1"), "does not belong to project 'proj-b'"),
])
def test_another_projects_cycle_is_refused(monkeypatch, capsys, cli_engine, cycle, ref, message):
    create_project(cli_engine, slug="proj-b", name="B", path="/tmp/proj-b")
    with pytest.raises(SystemExit) as exc:
        _export(monkeypatch, capsys, *ref, "--project", "proj-b")
    assert exc.value.code == 1
    assert message in capsys.readouterr().err


@pytest.mark.parametrize("argv", [
    ("nope", "--project", "proj-a"),
    ("rev-1", "--project", "zzz"),
    ("--cycle-id", "999"),
    ("--cycle-id", "0"),
    ("rev-1", "--cycle-id", "1", "--project", "proj-a"),   # both
    ("--project", "proj-a"),                               # neither
])
def test_unknown_cycle_or_project_exits_1(monkeypatch, capsys, cycle, argv):
    with pytest.raises(SystemExit) as exc:
        _export(monkeypatch, capsys, *argv)
    assert exc.value.code == 1
    assert capsys.readouterr().err.startswith("✗ Error:")


def test_group_without_subcommand_prints_help(monkeypatch, capsys):
    with pytest.raises(SystemExit) as exc:
        run_cli(monkeypatch, ["triage"])
    assert exc.value.code == 0
    assert "export" in capsys.readouterr().out


# ── K-1: the texts are inert inside the built page ──────────────────────────
# The export is data (texts as recorded); the page build is what embeds them,
# in its one JSON data block (#931).

HOSTILE = {
    "title": "Closes the page: </script><script>alert(1)</script>",
    "ctx": ["<!-- opens a comment", "a & b < c > d", "line\u2028separator\u2029para"],
    "opt": "</SCRIPT >&lt;",
}


class _ScriptCounter(HTMLParser):
    def __init__(self):
        super().__init__()
        self.starts: list[str] = []
        self.comments = 0

    def handle_starttag(self, tag, attrs):
        self.starts.append(tag)

    def handle_comment(self, data):
        self.comments += 1


def _structure(html_text: str) -> tuple[list[str], int]:
    parser = _ScriptCounter()
    parser.feed(html_text)
    parser.close()
    return parser.starts, parser.comments


@pytest.fixture
def hostile_cycle(cli_engine):
    cycle_id = open_triage(cli_engine, "proj-a", "rev-h", "review", "claude-code")["cycle_id"]
    record_findings(cli_engine, cycle_id, [_finding(
        title=HOSTILE["title"], ctx=HOSTILE["ctx"],
        opts=[{"k": "a", "t": HOSTILE["opt"], "why": "<b>bold</b>", "rec": True}])])
    decide_findings(cli_engine, cycle_id, {"K-1": {"dec": "fix", "opt": "a",
                                                   "note": "</script> verbatim"}},
                    decided_by="owner", decision_source="chat")
    close_triage(cli_engine, cycle_id, source="chat </script>", notes=["<!-- n -->"])
    return cycle_id


def _hostile_page(monkeypatch, capsys, template, tmp_path) -> str:
    out = tmp_path / "hostile.html"
    code, _o, err = _run(monkeypatch, capsys, "page", "rev-h", "--project", "proj-a",
                         "--template", str(template), "--out", str(out))
    assert code == 0, err
    return out.read_text(encoding="utf-8")


def test_hostile_texts_cannot_leave_the_page_data_block(monkeypatch, capsys, hostile_cycle,
                                                        template, tmp_path):
    page = _hostile_page(monkeypatch, capsys, template, tmp_path)
    assert "\u2028" not in page and "\u2029" not in page
    assert _structure(page) == _structure(SKELETON)  # no element or comment added


def test_hostile_texts_parse_back_to_the_recorded_originals(
        monkeypatch, capsys, cli_engine, hostile_cycle, template, tmp_path):
    page = _hostile_page(monkeypatch, capsys, template, tmp_path)
    expected = export_triage(cli_engine, hostile_cycle)
    for name in ("CLOSED", "DECIDED", "CARDS"):
        assert _page_constant(page, name) == expected[name.lower()], name
    (card,) = _page_constant(page, "CARDS")
    assert card["title"] == HOSTILE["title"] and card["ctx"] == HOSTILE["ctx"]
    assert card["opts"][0]["t"] == HOSTILE["opt"]
    assert _page_constant(page, "CLOSED")["answers"]["K-1"]["note"] == "</script> verbatim"


def test_json_output_keeps_the_texts_as_recorded(monkeypatch, capsys, hostile_cycle):
    """The export is data, not a page fragment: the owner's condition — no
    literal escape sequences written into the data."""
    for extra in ((), ("--json",)):
        out = json.loads(_export(monkeypatch, capsys, "rev-h", "--project", "proj-a", *extra))
        assert out["cards"][0]["title"] == HOSTILE["title"]
        assert out["closed"]["source"] == "chat </script>"


# ── #930: page / decide / accept / close ─────────────────────────────────────
# One addressing contract for every triage command (spec #930 §8): the code
# within --project, else the CWD's project; --cycle-id checked against
# --project only when given; both / neither refused; a numeric code is a code.

OWNER_ARGS = ("--decided-by", "owner", "--source", "chat 2026-10-14")


def _digest_args(engine, cycle_id):
    """`--expected-digest <digest>` of the cycle's export now — the page the
    owner is taken to have seen."""
    return ("--expected-digest", export_triage(engine, cycle_id)["digest"])


def _decisions(engine, cycle_id):
    """{seq: (decision, opt, note, decided_by, decision_source)} as stored."""
    with engine.connect() as conn:
        rows = conn.execute(
            sa.select(findings_table.c.seq, findings_table.c.decision,
                      findings_table.c.decision_opt, findings_table.c.decision_note,
                      findings_table.c.decided_by, findings_table.c.decision_source)
            .where(findings_table.c.cycle_id == cycle_id)).all()
    return {r[0]: tuple(r[1:]) for r in rows}


@pytest.fixture
def two_cards(cli_engine):
    """Cycle 'rev-2' with K-1 (options a, b) and K-2 (option a)."""
    cycle_id = open_triage(cli_engine, "proj-a", "rev-2", "review two", "claude-code")["cycle_id"]
    record_findings(cli_engine, cycle_id, [
        _finding(opts=[{"k": "a", "t": "Row lock", "rec": True}, {"k": "b", "t": "Retry"}]),
        _finding(fp="second fp", title="Second")])
    return cycle_id


@pytest.fixture
def template(tmp_path):
    path = tmp_path / "tpl" / "triage-template.html"
    path.parent.mkdir()
    path.write_text(SKELETON, encoding="utf-8")
    return path


def _run(monkeypatch, capsys, *argv):
    """(exit code, stdout, stderr) of `dct triage <argv>`."""
    code = 0
    try:
        run_cli(monkeypatch, ["triage", *argv])
    except SystemExit as exc:
        code = exc.code
    captured = capsys.readouterr()
    return code, captured.out, captured.err




def test_new_subcommands_are_wired():
    parser = cli.build_parser()
    page = parser.parse_args(["triage", "page", "rev-1", "--out", "o.html", "--force"])
    assert (page.triage_command, page.cycle, page.out, page.force) == ("page", "rev-1",
                                                                      "o.html", True)
    close = parser.parse_args(["triage", "close", "--cycle-id", "3", "--source", "s",
                               "--note", "one", "--note", "two"])
    assert (close.cycle_id, close.note) == (3, ["one", "two"])
    accept = parser.parse_args(["triage", "accept", "r", "--expected-by", "Codex",
                                "--expected-digest", "ab12", *OWNER_ARGS])
    assert (accept.expected_by, accept.expected_digest, accept.overwrite) == (
        "Codex", "ab12", False)
    assert parser.parse_args(["triage", "accept", "r", "--expected-digest", "ab12",
                              *OWNER_ARGS]).expected_by is None  # §6.2: optional
    suggest = parser.parse_args(["triage", "suggest", "r", "--from-file", "-", "--by", "C"])
    assert suggest.role == "counter"
    export = parser.parse_args(["triage", "export", "r", "--blind"])
    assert (export.blind, export.json) == (True, False)
    withdraw = parser.parse_args(["triage", "withdraw", "r", "--by", "C", "--reason", "x"])
    assert (withdraw.by, withdraw.reason) == ("C", "x")


@pytest.mark.parametrize("argv", [
    ("decide", "--from-text", "-", "--source", "s"),          # --decided-by missing
    ("accept", "--expected-by", "C", "--decided-by", "o", "--source", "s"),  # --expected-digest
    ("close",),                                              # --source missing
    ("page",),                                               # --out missing
    ("record",),                                             # --from-file missing
    ("suggest", "--from-file", "-"),                         # --by missing
    ("suggest", "--by", "Codex"),                            # --from-file missing
    ("suggest", "--from-file", "-", "--by", "C", "--role", "owner"),  # not a role
    ("verify", "--from-file", "-"),                          # --by missing
    ("verify", "--by", "C"),                                 # --from-file missing
    ("deps", "--from-file", "-"),                            # --by missing
    ("deps", "--by", "C"),                                   # --from-file missing
    ("annotate", "--from-file", "-"),                        # --by missing
    ("annotate", "--by", "C"),                               # --from-file missing
    ("withdraw", "--by", "C"),                               # --reason missing
    ("withdraw", "--reason", "x"),                           # --by missing
])
def test_required_flags_are_enforced_by_the_parser(argv):
    with pytest.raises(SystemExit) as exc:
        cli.build_parser().parse_args(["triage", *argv[:1], "rev-1", *argv[1:]])
    assert exc.value.code == 2


# ── page ─────────────────────────────────────────────────────────────────────


def test_page_writes_the_export_into_the_template(monkeypatch, capsys, cli_engine, two_cards,
                                                  template, tmp_path):
    out = tmp_path / "rev-2.html"
    code, stdout, _err = _run(monkeypatch, capsys, "page", "rev-2", "--project", "proj-a",
                              "--template", str(template), "--out", str(out))
    assert code == 0
    expected = export_triage(cli_engine, two_cards)
    assert stdout.splitlines() == [
        f"{out}: 2 cards, closed=no, digest={expected['digest']}",
        f"{tmp_path / 'cards.json'}: cards export, 2 cards",
        f"{tmp_path / 'cards-blind.json'}: blind export, 2 cards"]
    page = out.read_text(encoding="utf-8")
    assert _page_constant(page, "CARDS") == expected["cards"]
    assert _page_constant(page, "DIGEST") == expected["digest"]
    assert _page_constant(page, "CLOSED") is None and _page_constant(page, "DECIDED") is None
    assert _page_constant(page, "PREVIEW") is False
    assert "<title>Triage review two</title>" in page
    assert f"triage-proj-a-rev-2-c{two_cards}-v1" in page  # K-34


def _counting_snapshots(monkeypatch) -> list[int]:
    """Count the reads of a cycle: every export goes through
    triage.cycle_snapshot once."""
    from dct.workflows import triage

    reads: list[int] = []
    real = triage.cycle_snapshot

    def counted(conn, cycle_id, **kwargs):
        reads.append(cycle_id)
        return real(conn, cycle_id, **kwargs)

    monkeypatch.setattr(triage, "cycle_snapshot", counted)
    return reads


def _write_after_the_snapshot(monkeypatch, engine, cycle_id) -> dict:
    """Commit a verification of K-1 from another connection right after the
    read transaction that ran cycle_snapshot ends: a projection read
    anywhere outside that transaction would show it, the snapshot does not.
    Returns the probe's state ({"written": bool})."""
    import contextlib

    from dct.workflows import triage

    state = {"snapshot": False, "written": False}
    real_snapshot, real_transaction = triage.cycle_snapshot, triage.project_transaction

    def snapshot(conn, cycle, **kwargs):
        state["snapshot"] = True
        return real_snapshot(conn, cycle, **kwargs)

    @contextlib.contextmanager
    def transaction(engine_, slug, **kwargs):
        with real_transaction(engine_, slug, **kwargs) as pair:
            yield pair
        if state["snapshot"] and not state["written"]:
            state["written"] = True
            verify_finding(engine, cycle_id, "K-1", "reproduced", "concurrent", "another-client")

    monkeypatch.setattr(triage, "cycle_snapshot", snapshot)
    monkeypatch.setattr(triage, "project_transaction", transaction)
    return state


def _verified_counts(cards) -> dict:
    return {c["id"]: len(c.get("verified", [])) for c in cards}


def test_the_export_pair_is_both_projections_of_one_read(monkeypatch, cli_engine, two_cards):
    suggest_findings(cli_engine, two_cards, "Codex", {"K-1": {"dec": "fix", "opt": "a"}})
    verify_finding(cli_engine, two_cards, "K-2", "reproduced", "red test", "claude-code")
    full, blind = (export_triage(cli_engine, two_cards),
                   export_triage(cli_engine, two_cards, blind=True))
    reads = _counting_snapshots(monkeypatch)
    probe = _write_after_the_snapshot(monkeypatch, cli_engine, two_cards)
    pair = export_triage_pair(cli_engine, "rev-2", project="proj-a")
    assert probe["written"] and reads == [two_cards]
    assert pair == {"export": full, "blind": blind}
    assert _verified_counts(export_triage(cli_engine, two_cards)["cards"]) == {"K-1": 1, "K-2": 1}


def test_the_page_and_its_blind_export_come_from_one_read(monkeypatch, capsys, cli_engine,
                                                          two_cards, template, tmp_path):
    """A write landing between two reads could make cards-blind.json
    describe another cycle state than the page: the page, cards.json and
    cards-blind.json all show the state the one read saw."""
    suggest_findings(cli_engine, two_cards, "Codex", {"K-1": {"dec": "fix", "opt": "a"}})
    before = export_triage(cli_engine, two_cards)
    blind_before = export_triage(cli_engine, two_cards, blind=True)
    reads = _counting_snapshots(monkeypatch)
    probe = _write_after_the_snapshot(monkeypatch, cli_engine, two_cards)
    out = tmp_path / "rev-2.html"
    code, _o, err = _run(monkeypatch, capsys, "page", "rev-2", "--project", "proj-a",
                         "--template", str(template), "--out", str(out))
    assert code == 0, err
    assert probe["written"] and reads == [two_cards]
    page_cards = _page_constant(out.read_text(encoding="utf-8"), "CARDS")
    cards = json.loads((tmp_path / "cards.json").read_text(encoding="utf-8"))
    blind = json.loads((tmp_path / "cards-blind.json").read_text(encoding="utf-8"))
    assert page_cards == cards["cards"] == json.loads(json.dumps(before["cards"]))
    assert blind == json.loads(json.dumps(blind_before))
    assert _verified_counts(blind["cards"]) == _verified_counts(cards["cards"]) == {
        "K-1": 0, "K-2": 0}
    assert _verified_counts(export_triage(cli_engine, two_cards)["cards"])["K-1"] == 1


def test_page_metadata_flags_override_the_defaults(monkeypatch, capsys, two_cards, template,
                                                   tmp_path):
    out = tmp_path / "p.html"
    code, _o, _e = _run(monkeypatch, capsys, "page", "rev-2", "--project", "proj-a",
                        "--template", str(template), "--out", str(out),
                        "--topic", "A <b> topic", "--context", "ctx-x", "--lede", "My lede")
    assert code == 0
    page = out.read_text(encoding="utf-8")
    assert "<h1>Triage A &lt;b&gt; topic</h1>" in page
    assert "ctx-x" in page and '<p class="lede">My lede</p>' in page


def test_page_reports_a_closed_cycle_and_its_digest(monkeypatch, capsys, cli_engine,
                                                    two_cards, template, tmp_path):
    suggest_findings(cli_engine, two_cards, "Codex", {"K-1": {"dec": "fix", "opt": "a"}})
    decide_findings(cli_engine, two_cards, {"K-1": {"dec": "fix"}, "K-2": {"dec": "note"}},
                    decided_by="owner", decision_source="chat")
    close_triage(cli_engine, two_cards, source="chat 2026-10-14")
    out = tmp_path / "closed.html"
    code, stdout, _e = _run(monkeypatch, capsys, "page", "--cycle-id", str(two_cards),
                            "--template", str(template), "--out", str(out))
    assert code == 0
    digest = export_triage(cli_engine, two_cards)["digest"]
    assert stdout.splitlines()[0].endswith(f"2 cards, closed=yes, digest={digest}")
    assert _page_constant(out.read_text(encoding="utf-8"), "CLOSED")["source"] == \
        "chat 2026-10-14"


def test_page_template_comes_from_the_config_with_tilde_expanded(
        monkeypatch, capsys, two_cards, template, tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    (home / "tpl.html").write_text(SKELETON.replace("<h1>", "<h1 id=cfg>"), encoding="utf-8")
    monkeypatch.setenv("HOME", str(home))
    config = tmp_path / "dct.toml"
    config.write_text('[triage]\ntemplate = "~/tpl.html"\n', encoding="utf-8")
    monkeypatch.setenv("DCT_CONFIG_PATH", str(config))

    (tmp_path / "cfg").mkdir()
    (tmp_path / "flag").mkdir()  # one page per directory: cards.json sits beside it
    out = tmp_path / "cfg" / "from-config.html"
    assert _run(monkeypatch, capsys, "page", "rev-2", "--project", "proj-a",
                "--out", str(out))[0] == 0
    assert "<h1 id=cfg>" in out.read_text(encoding="utf-8")

    explicit = tmp_path / "flag" / "from-flag.html"
    assert _run(monkeypatch, capsys, "page", "rev-2", "--project", "proj-a",
                "--template", str(template), "--out", str(explicit))[0] == 0
    assert "<h1 id=cfg>" not in explicit.read_text(encoding="utf-8")  # --template wins


def test_page_without_any_template_uses_the_shipped_one(
        monkeypatch, capsys, cli_engine, two_cards, tmp_path):
    """#991: no --template and no [triage] template → the template dct ships,
    in the cycle's language (en by default)."""
    monkeypatch.setenv("DCT_CONFIG_PATH", str(tmp_path / "absent.toml"))
    out = tmp_path / "p.html"
    code, _o, err = _run(monkeypatch, capsys, "page", "rev-2", "--project", "proj-a",
                         "--out", str(out))
    assert code == 0, err
    page = out.read_text(encoding="utf-8")
    assert "<title>Triage review two</title>" in page
    assert _page_constant(page, "STRINGS")["page.status_open"] == "Open — awaiting decisions"
    assert _page_constant(page, "CARDS") == export_triage(cli_engine, two_cards)["cards"]


def test_page_refuses_an_existing_out_without_force(monkeypatch, capsys, two_cards, template,
                                                    tmp_path):
    out = tmp_path / "published.html"
    out.write_text("the published page", encoding="utf-8")
    argv = ("page", "rev-2", "--project", "proj-a", "--template", str(template),
            "--out", str(out))
    code, _o, err = _run(monkeypatch, capsys, *argv)
    assert code == 1 and "--force" in err
    assert out.read_text(encoding="utf-8") == "the published page"

    assert _run(monkeypatch, capsys, *argv, "--force")[0] == 0
    assert _page_constant(out.read_text(encoding="utf-8"), "CARDS")


def test_a_failed_build_keeps_the_existing_page(monkeypatch, capsys, two_cards, tmp_path):
    broken = tmp_path / "broken.html"
    broken.write_text(SKELETON.replace('id="triage-data"', 'id="other-data"'), encoding="utf-8")
    out_dir = tmp_path / "pages"
    out_dir.mkdir()
    out = out_dir / "rev-2.html"
    out.write_bytes(b"old page \xc5\xbc")
    code, _o, err = _run(monkeypatch, capsys, "page", "rev-2", "--project", "proj-a",
                         "--template", str(broken), "--out", str(out), "--force")
    assert code == 1 and "triage-data" in err
    assert out.read_bytes() == b"old page \xc5\xbc"
    assert sorted(p.name for p in out_dir.iterdir()) == ["rev-2.html"]  # no temp file left


def test_page_refuses_a_missing_parent_directory(monkeypatch, capsys, two_cards, template,
                                                 tmp_path):
    out = tmp_path / "no-such-dir" / "p.html"
    code, _o, err = _run(monkeypatch, capsys, "page", "rev-2", "--project", "proj-a",
                         "--template", str(template), "--out", str(out), "--force")
    assert code == 1 and "no such directory" in err
    assert not out.parent.exists()


def test_page_refuses_to_overwrite_its_template(monkeypatch, capsys, two_cards, template,
                                                tmp_path):
    link = tmp_path / "link.html"
    link.symlink_to(template)
    for target in (template, link):
        code, _o, err = _run(monkeypatch, capsys, "page", "rev-2", "--project", "proj-a",
                             "--template", str(template), "--out", str(target), "--force")
        assert code == 1 and "template itself" in err, target
    assert template.read_text(encoding="utf-8") == SKELETON


def test_page_into_a_directory_uses_a_safe_file_name(monkeypatch, capsys, cli_engine,
                                                     template, tmp_path):
    cycle_id = open_triage(cli_engine, "proj-a", "../rev 2/ü", "t", "me")["cycle_id"]
    record_findings(cli_engine, cycle_id, [_finding()])
    out_dir = tmp_path / "pages"
    out_dir.mkdir()
    code, stdout, _e = _run(monkeypatch, capsys, "page", "--cycle-id", str(cycle_id),
                            "--template", str(template), "--out", str(out_dir))
    assert code == 0
    assert sorted(p.name for p in out_dir.iterdir()) == [
        "-rev-2--.html", "cards-blind.json", "cards.json"]
    assert stdout.startswith(str(out_dir / "-rev-2--.html"))


def test_page_never_writes_through_a_symlink(monkeypatch, capsys, two_cards, template,
                                             tmp_path):
    """A (dangling) symlink at --out counts as existing; --force replaces the
    link itself and never creates or changes its target."""
    target = tmp_path / "elsewhere.html"
    out = tmp_path / "p.html"
    out.symlink_to(target)
    argv = ("page", "rev-2", "--project", "proj-a", "--template", str(template),
            "--out", str(out))
    assert _run(monkeypatch, capsys, *argv)[0] == 1
    assert _run(monkeypatch, capsys, *argv, "--force")[0] == 0
    assert not out.is_symlink() and not target.exists()


@pytest.mark.parametrize("empty", ["", "   "])
def test_page_with_an_empty_out_is_refused_before_anything_is_read(
        monkeypatch, capsys, two_cards, tmp_path, empty):
    """K-41: `--out ""` would resolve to the CWD (a directory) and write
    `<code>.html` there; it is refused first — before the template (absent
    here) or the database is read."""
    monkeypatch.chdir(tmp_path)
    code, _o, err = _run(monkeypatch, capsys, "page", "rev-2", "--project", "proj-a",
                         "--template", str(tmp_path / "absent.html"), "--out", empty)
    assert code == 1 and "--out is empty" in err
    assert list(tmp_path.iterdir()) == []


# ── page --force: permissions of the replaced file (K-36) ────────────────────


def _mode(path):
    return stat.S_IMODE(os.lstat(path).st_mode)


@pytest.fixture
def umask_027():
    """A known process umask for the creation-policy tests (restored after)."""
    old = os.umask(0o027)
    yield 0o027
    os.umask(old)


def _page(monkeypatch, capsys, template, out, *extra):
    return _run(monkeypatch, capsys, "page", "rev-2", "--project", "proj-a",
                "--template", str(template), "--out", str(out), *extra)


@pytest.mark.parametrize("mode", [0o600, 0o644, 0o640, 0o755])
def test_force_keeps_the_replaced_files_permission_bits(monkeypatch, capsys, two_cards,
                                                        template, tmp_path, umask_027, mode):
    out = tmp_path / "page.html"
    out.write_text("old", encoding="utf-8")
    out.chmod(mode)
    assert _page(monkeypatch, capsys, template, out, "--force")[0] == 0
    assert _page_constant(out.read_text(encoding="utf-8"), "CARDS")
    assert _mode(out) == mode  # neither the umask nor the temp file's 0600 leaks in


def test_force_drops_special_bits_of_the_replaced_file(monkeypatch, capsys, two_cards,
                                                       template, tmp_path):
    """Only the rwx bits travel: a setuid / setgid / sticky page (reported by
    lstat — many filesystems refuse to set them for a user) is replaced by a
    plain 0755 file."""
    out = tmp_path / "page.html"
    out.write_text("old", encoding="utf-8")
    out.chmod(0o755)
    real_lstat = os.lstat

    def lstat_with_special_bits(path, *args, **kwargs):
        st = real_lstat(path, *args, **kwargs)
        if os.fspath(path) != os.fspath(out) or not stat.S_ISREG(st.st_mode):
            return st
        fields = list(st)
        fields[stat.ST_MODE] = st.st_mode | stat.S_ISUID | stat.S_ISGID | stat.S_ISVTX
        return os.stat_result(fields)

    with monkeypatch.context() as patch:
        patch.setattr(os, "lstat", lstat_with_special_bits)
        assert _page(monkeypatch, capsys, template, out, "--force")[0] == 0
    assert _mode(out) == 0o755


def test_a_new_file_gets_the_same_mode_with_or_without_force(monkeypatch, capsys, two_cards,
                                                             template, tmp_path, umask_027):
    plain, forced = tmp_path / "plain.html", tmp_path / "forced.html"
    assert _page(monkeypatch, capsys, template, plain)[0] == 0
    assert _page(monkeypatch, capsys, template, forced, "--force")[0] == 0
    assert _mode(plain) == _mode(forced) == 0o666 & ~umask_027
    assert os.umask(umask_027) == umask_027  # the CLI left the process umask alone


def test_force_onto_a_symlink_uses_the_creation_policy_not_the_targets_mode(
        monkeypatch, capsys, two_cards, template, tmp_path, umask_027):
    target = tmp_path / "secret.html"
    target.write_text("target", encoding="utf-8")
    target.chmod(0o600)
    out = tmp_path / "link.html"
    out.symlink_to(target)
    assert _page(monkeypatch, capsys, template, out, "--force")[0] == 0
    assert not out.is_symlink() and _mode(out) == 0o666 & ~umask_027
    assert target.read_text(encoding="utf-8") == "target" and _mode(target) == 0o600


def test_a_failed_chmod_leaves_the_old_page(monkeypatch, capsys, two_cards, template,
                                            tmp_path):
    pages = tmp_path / "pages"
    pages.mkdir()
    out = pages / "page.html"
    out.write_bytes(b"old page")
    out.chmod(0o640)

    def refuse(*_args, **_kwargs):
        raise PermissionError("chmod refused")

    monkeypatch.setattr(os, "chmod", refuse)
    code, _o, err = _page(monkeypatch, capsys, template, out, "--force")
    assert code == 1 and "chmod refused" in err
    assert out.read_bytes() == b"old page" and _mode(out) == 0o640
    assert [p.name for p in pages.iterdir()] == ["page.html"]  # no temp file left


# ── decide --from-text ───────────────────────────────────────────────────────

DECISION_TEXT = (
    "Triage review two (proj-a) — decyzje ownera (2026-10-14 10:00), rubric v2:\r\n"
    "K-1: Fix teraz · wariant (b) [inny niż rekomendacja] · uwagi: Zażółć · gęślą [jaźń]\r\n"
)


def test_decide_from_a_file_changes_only_the_named_cards(monkeypatch, capsys, cli_engine,
                                                         two_cards, tmp_path):
    text = tmp_path / "answers.txt"
    text.write_text(DECISION_TEXT, encoding="utf-8")
    code, stdout, _e = _run(monkeypatch, capsys, "decide", "rev-2", "--project", "proj-a",
                            "--from-text", str(text), *OWNER_ARGS)
    assert code == 0
    assert "Parsed 1, decided 1" in stdout and "undecided: K-2" in stdout
    assert _decisions(cli_engine, two_cards) == {
        1: ("fix", "b", "Zażółć · gęślą [jaźń]", "owner", "chat 2026-10-14"),
        2: (None, None, None, None, None)}


def test_decide_reads_utf8_from_stdin(monkeypatch, capsys, cli_engine, two_cards):
    monkeypatch.setattr("sys.stdin", io.TextIOWrapper(
        io.BytesIO("K-2: Do dyskusji · uwagi: ąę\nk-01: odnotuj\n".encode()),
        encoding="ascii"))  # a C-locale stdin: the CLI must decode UTF-8 itself
    code, stdout, _e = _run(monkeypatch, capsys, "decide", "--cycle-id", str(two_cards),
                            "--from-text", "-", *OWNER_ARGS)
    assert code == 0 and "undecided: none" in stdout
    stored = _decisions(cli_engine, two_cards)
    assert stored[1][:3] == ("note", None, None)
    assert stored[2][:3] == ("discuss", None, "ąę")


@pytest.mark.parametrize("text", [
    "",                                                       # nothing
    "K-1: Fix teraz\nK-2: — (brak decyzji) · uwagi: później\n",  # a note with no decision
    "K-1: Fix teraz\nK-9: Odnotuj\n",                         # unknown card
    "K-1: Fix teraz · wariant (z)\n",                         # unknown option
    "K-1: fix\nK-01: note\n",                                 # the same card twice
    "K-1: fix\nsome prose\n",                                 # not a card line
])
def test_decide_with_an_invalid_text_writes_nothing(monkeypatch, capsys, cli_engine,
                                                    two_cards, tmp_path, text):
    path = tmp_path / "bad.txt"
    path.write_text(text, encoding="utf-8")
    before = _decisions(cli_engine, two_cards)
    code, _o, err = _run(monkeypatch, capsys, "decide", "rev-2", "--project", "proj-a",
                         "--from-text", str(path), *OWNER_ARGS)
    assert code == 1 and err.startswith("✗ Error:")
    assert _decisions(cli_engine, two_cards) == before


def test_decide_skips_a_card_left_without_a_decision_and_reports_it(
        monkeypatch, capsys, cli_engine, two_cards, tmp_path):
    """K-31: the page emits "— (brak decyzji)" for a card the owner did not
    answer; it is skipped (stored state kept) and named in the output."""
    decide_findings(cli_engine, two_cards, {"K-2": {"dec": "backlog", "note": "earlier"}},
                    decided_by="owner", decision_source="chat 1")
    path = tmp_path / "partial.txt"
    path.write_text("K-1: Odnotuj\nK-2: — (brak decyzji)\n", encoding="utf-8")
    code, stdout, _e = _run(monkeypatch, capsys, "decide", "rev-2", "--project", "proj-a",
                            "--from-text", str(path), *OWNER_ARGS)
    assert code == 0, _e
    assert "decided 1" in stdout
    assert "skipped (no decision on the page, unchanged): K-2" in stdout
    stored = _decisions(cli_engine, two_cards)
    assert stored[1][0] == "note"
    assert stored[2] == ("backlog", None, "earlier", "owner", "chat 1")


def test_decide_from_a_missing_file_is_an_error(monkeypatch, capsys, two_cards, tmp_path):
    code, _o, err = _run(monkeypatch, capsys, "decide", "rev-2", "--project", "proj-a",
                         "--from-text", str(tmp_path / "absent.txt"), *OWNER_ARGS)
    assert code == 1 and err.startswith("✗ Error:")


def test_decide_on_a_closed_cycle_is_refused(monkeypatch, capsys, cli_engine, two_cards,
                                            tmp_path):
    decide_findings(cli_engine, two_cards, {"K-1": {"dec": "fix"}, "K-2": {"dec": "note"}},
                    decided_by="owner", decision_source="chat")
    close_triage(cli_engine, two_cards, source="chat")
    path = tmp_path / "late.txt"
    path.write_text("K-1: Odrzuć / zaakceptuj stan\n", encoding="utf-8")
    code, _o, err = _run(monkeypatch, capsys, "decide", "rev-2", "--project", "proj-a",
                         "--from-text", str(path), *OWNER_ARGS)
    assert code == 1 and "closed" in err
    assert _decisions(cli_engine, two_cards)[1][0] == "fix"


# ── accept ───────────────────────────────────────────────────────────────────
# §6.2: only findings every voice agrees on are accepted, and only from the
# digest of the page the owner saw.


def test_accept_takes_the_agreed_positions_and_reports_the_rest(monkeypatch, capsys,
                                                               cli_engine, two_cards):
    suggest_findings(cli_engine, two_cards, "Codex", {"K-1": {**AGREED, "note": "go"},
                                                      "K-2": {"dec": "reject"}})
    code, stdout, err = _run(monkeypatch, capsys, "accept", "rev-2", "--project", "proj-a",
                             "--expected-by", "Codex", *_digest_args(cli_engine, two_cards),
                             *OWNER_ARGS)
    assert code == 0, err
    assert stdout.splitlines() == [
        "✓ Accepted 1 agreed position(s) — undecided: K-2",
        "  not agreed (several positions — the owner decides by hand): K-2"]
    assert _decisions(cli_engine, two_cards)[1] == (
        "backlog", "a", "[accepted proposal claude-code, Codex] Codex: go", "owner",
        "chat 2026-10-14")


def test_accept_without_expected_by_and_with_an_unanswered_finding(monkeypatch, capsys,
                                                                   cli_engine, two_cards):
    suggest_findings(cli_engine, two_cards, "Codex", {"K-1": AGREED})
    code, stdout, err = _run(monkeypatch, capsys, "accept", "rev-2", "--project", "proj-a",
                             *_digest_args(cli_engine, two_cards), *OWNER_ARGS)
    assert code == 0, err
    assert "  incomplete (not every voice answered — the owner decides by hand): K-2" \
        in stdout.splitlines()


def test_accept_refuses_proposals_the_owner_did_not_see(monkeypatch, capsys, cli_engine,
                                                        two_cards):
    suggest_findings(cli_engine, two_cards, "Codex", {"K-1": AGREED})
    suggest_findings(cli_engine, two_cards, "panel", {"K-2": {"dec": "reject"}})
    before = _decisions(cli_engine, two_cards)
    code, _o, err = _run(monkeypatch, capsys, "accept", "rev-2", "--project", "proj-a",
                         "--expected-by", "Codex", *_digest_args(cli_engine, two_cards),
                         *OWNER_ARGS)
    assert code == 1 and "panel" in err
    assert _decisions(cli_engine, two_cards) == before


def test_accept_refuses_a_proposal_revised_since_the_page_was_built(
        monkeypatch, capsys, cli_engine, two_cards):
    """K-32: the same author revising a proposal after the owner's page was
    built changes the digest — accepting with the digest he saw is refused."""
    suggest_findings(cli_engine, two_cards, "Codex", {"K-1": {**AGREED, "note": "v1"}})
    seen = _digest_args(cli_engine, two_cards)
    suggest_findings(cli_engine, two_cards, "Codex", {"K-1": {**AGREED, "note": "v2"}})
    before = _decisions(cli_engine, two_cards)
    code, _o, err = _run(monkeypatch, capsys, "accept", "rev-2", "--project", "proj-a",
                         "--expected-by", "Codex", *seen, *OWNER_ARGS)
    assert code == 1 and "digest" in err
    assert _decisions(cli_engine, two_cards) == before


def test_accept_refuses_when_nothing_is_agreed(monkeypatch, capsys, cli_engine, two_cards):
    suggest_findings(cli_engine, two_cards, "Codex", {"K-1": {"dec": "fix", "opt": "b"}})
    before = _decisions(cli_engine, two_cards)
    code, _o, err = _run(monkeypatch, capsys, "accept", "rev-2", "--project", "proj-a",
                         *_digest_args(cli_engine, two_cards), *OWNER_ARGS)
    assert code == 1 and "nothing to accept" in err
    assert _decisions(cli_engine, two_cards) == before


def test_accept_refuses_an_empty_digest(monkeypatch, capsys, cli_engine, two_cards):
    suggest_findings(cli_engine, two_cards, "Codex", {"K-1": AGREED})
    before = _decisions(cli_engine, two_cards)
    code, _o, err = _run(monkeypatch, capsys, "accept", "rev-2", "--project", "proj-a",
                         "--expected-by", "Codex", "--expected-digest", " ", *OWNER_ARGS)
    assert code == 1 and "expected_digest" in err
    assert _decisions(cli_engine, two_cards) == before


def test_accept_replaces_a_decision_only_with_overwrite(monkeypatch, capsys, cli_engine,
                                                        two_cards):
    suggest_findings(cli_engine, two_cards, "Codex", {"K-1": AGREED})
    decide_findings(cli_engine, two_cards, {"K-1": {"dec": "fix"}},
                    decided_by="owner", decision_source="earlier")
    argv = ("accept", "rev-2", "--project", "proj-a", "--expected-by", "Codex",
            *_digest_args(cli_engine, two_cards), *OWNER_ARGS)
    code, _o, err = _run(monkeypatch, capsys, *argv)
    assert code == 1 and "K-1" in err
    assert _decisions(cli_engine, two_cards)[1][0] == "fix"

    code, stdout, _e = _run(monkeypatch, capsys, *argv, "--overwrite")
    assert code == 0 and "replaced earlier decisions: K-1" in stdout
    assert _decisions(cli_engine, two_cards)[1][:3] == (
        "backlog", "a", "[accepted proposal claude-code, Codex]")


# ── close ────────────────────────────────────────────────────────────────────


def test_close_takes_repeatable_notes(monkeypatch, capsys, cli_engine, two_cards):
    decide_findings(cli_engine, two_cards, {"K-1": {"dec": "fix"}, "K-2": {"dec": "discuss"}},
                    decided_by="owner", decision_source="chat")
    code, stdout, _e = _run(monkeypatch, capsys, "close", "rev-2", "--project", "proj-a",
                            "--source", "chat 2026-10-14", "--note", "Executed: K-1.",
                            "--note", "Commit NOT approved.")
    assert code == 0 and "2 answer(s)" in stdout and "left open" not in stdout
    closed = export_triage(cli_engine, two_cards)["closed"]
    assert closed["source"] == "chat 2026-10-14"
    assert closed["notes"] == ["Executed: K-1.", "Commit NOT approved."]


def test_close_records_undecided_cards_as_left_open(monkeypatch, capsys, cli_engine,
                                                    two_cards):
    """§7 / D6: an undecided finding becomes discuss at the close, basis
    left_open, and the output names it."""
    decide_findings(cli_engine, two_cards, {"K-1": {"dec": "fix"}},
                    decided_by="owner", decision_source="chat")
    code, stdout, err = _run(monkeypatch, capsys, "close", "rev-2", "--project", "proj-a",
                             "--source", "chat")
    assert code == 0, err
    assert "  left open (recorded as discuss): K-2" in stdout.splitlines()
    answer = export_triage(cli_engine, two_cards)["closed"]["answers"]["K-2"]
    assert (answer["dec"], answer["basis"]) == ("discuss", "left_open")


def test_close_without_any_owner_answer_is_refused(monkeypatch, capsys, cli_engine,
                                                  two_cards):
    code, _o, err = _run(monkeypatch, capsys, "close", "rev-2", "--project", "proj-a",
                         "--source", "chat")
    assert code == 1 and "owner answer" in err
    assert export_triage(cli_engine, two_cards)["closed"] is None


# ── record / suggest --from-file (#1140) ─────────────────────────────────────
# The file holds exactly the argument the MCP tool takes (the findings array /
# the suggestions map), handed to the same core function.


@pytest.fixture
def empty_cycle(cli_engine):
    """Open cycle 'rev-r' of proj-a without findings."""
    return open_triage(cli_engine, "proj-a", "rev-r", "record", "claude-code")["cycle_id"]


def _json_file(tmp_path, payload, name="payload.json"):
    """`payload` written as a UTF-8 file: a str verbatim, anything else as JSON."""
    path = tmp_path / name
    text = payload if isinstance(payload, str) else json.dumps(payload, ensure_ascii=False)
    path.write_text(text, encoding="utf-8")
    return path


def _finding_ids(engine, cycle_id):
    """{seq: finding id} of the cycle's live findings."""
    with engine.connect() as conn:
        rows = conn.execute(
            sa.select(findings_table.c.seq, findings_table.c.id).where(
                findings_table.c.cycle_id == cycle_id,
                findings_table.c.deleted_at.is_(None))).all()
    return dict(rows)


def _links(recorded):
    """[(seq, index of the batch entry it recurs from | None)] — the shape of a
    recorded list independent of the database ids."""
    index = {r["finding_id"]: i for i, r in enumerate(recorded)}
    return [(r["seq"], index.get(r["first_seen_id"])) for r in recorded]


# An explicit seq, an auto seq around it, a fingerprint that recurs within the
# batch only after normalisation (case, whitespace, trailing dot), reviewer
# tokens, a one-paragraph context and a finding without options.
BATCH = [
    _finding(),
    _finding(title="Same invariant, louder", fp="  Last write WINS at save  by a race. ", seq=5,
             reviewers=["codex", "panel:security"]),
    _finding(title="Third", fp="third fp", ctx="One paragraph.", opts=[]),
]


def test_record_from_a_file_equals_the_core_record_of_the_same_findings(
        monkeypatch, capsys, cli_engine, empty_cycle, tmp_path):
    create_project(cli_engine, slug="proj-b", name="B", path="/tmp/proj-b")
    twin = open_triage(cli_engine, "proj-b", "rev-r", "record", "claude-code")["cycle_id"]
    path = _json_file(tmp_path, BATCH)
    code, stdout, err = _run(monkeypatch, capsys, "record", "rev-r", "--project", "proj-a",
                             "--from-file", str(path), "--json")
    assert code == 0, err
    via_core = record_findings(cli_engine, twin, BATCH)["recorded"]
    assert export_triage(cli_engine, empty_cycle)["cards"] == export_triage(cli_engine, twin)["cards"]
    via_cli = json.loads(stdout)
    assert _links(via_cli) == _links(via_core)
    assert [i for _seq, i in _links(via_cli)] == [None, 0, None]  # the variant fp recurs


def test_record_json_output_is_the_recorded_list_of_the_stored_rows(
        monkeypatch, capsys, cli_engine, empty_cycle, tmp_path):
    earlier = open_triage(cli_engine, "proj-a", "rev-0", "earlier", "me")["cycle_id"]
    first = record_findings(cli_engine, earlier, [_finding()])["recorded"][0]["finding_id"]
    path = _json_file(tmp_path, [_finding(title="Again"), _finding(fp="new fp", title="New")])
    code, stdout, err = _run(monkeypatch, capsys, "record", "--cycle-id", str(empty_cycle),
                             "--from-file", str(path), "--json")
    assert code == 0, err
    ids = _finding_ids(cli_engine, empty_cycle)
    assert json.loads(stdout) == [
        {"seq": 1, "finding_id": ids[1], "first_seen_id": first},
        {"seq": 2, "finding_id": ids[2], "first_seen_id": None}]


def test_record_prints_one_line_per_finding_naming_a_recurrence(
        monkeypatch, capsys, cli_engine, empty_cycle, tmp_path):
    earlier = open_triage(cli_engine, "proj-a", "rev-0", "earlier", "me")["cycle_id"]
    first = record_findings(cli_engine, earlier, [_finding()])["recorded"][0]["finding_id"]
    path = _json_file(tmp_path, [_finding(title="Again"), _finding(fp="new fp", title="New")])
    code, stdout, err = _run(monkeypatch, capsys, "record", "rev-r", "--project", "proj-a",
                             "--from-file", str(path))
    assert code == 0, err
    ids = _finding_ids(cli_engine, empty_cycle)
    assert stdout.splitlines() == [
        f"✓ Recorded 2 finding(s) in triage cycle #{empty_cycle}",
        f"  K-1: finding #{ids[1]} (recurring — first seen as finding #{first})",
        f"  K-2: finding #{ids[2]} (new)"]


def test_record_reads_utf8_json_from_stdin(monkeypatch, capsys, cli_engine, empty_cycle):
    payload = json.dumps([_finding(title="Zażółć gęślą jaźń")], ensure_ascii=False)
    monkeypatch.setattr("sys.stdin", io.TextIOWrapper(io.BytesIO(payload.encode()),
                                                      encoding="ascii"))  # a C-locale stdin
    code, _o, err = _run(monkeypatch, capsys, "record", "--cycle-id", str(empty_cycle),
                         "--from-file", "-")
    assert code == 0, err
    assert [c["title"] for c in export_triage(cli_engine, empty_cycle)["cards"]] == [
        "Zażółć gęślą jaźń"]


# A duplicate key json.loads would resolve silently (the last value wins).
_DUPLICATE_TITLE = '[{"title": "shadowed", ' + json.dumps(_finding())[1:] + "]"


@pytest.mark.parametrize(("payload", "message"), [
    ('[{"title": "cut', "not valid JSON"),
    ("", "not valid JSON"),
    ('{"findings": []}', "findings must be a non-empty list"),
    ('"one finding"', "findings must be a non-empty list"),
    ("[]", "findings must be a non-empty list"),
    (_DUPLICATE_TITLE, "duplicate key 'title'"),
    (json.dumps([_finding(), _finding(fp="other", bogus=1)]), "unknown keys: bogus"),
    (json.dumps([_finding(seq=1), _finding(seq=1, fp="other")]), "duplicate seq"),
    (json.dumps([_finding(), _finding(fp="other", S=7)]), "findings[1]"),
    # A derived key record_findings drops before validation: only the strict
    # read stands between a Python-dumped NaN and a successful write.
    (json.dumps([_finding(prev=float("nan"))]), "NaN is not JSON"),
    (json.dumps([_finding(ctx=[float("inf")])]), "Infinity is not JSON"),
    (json.dumps([_finding(prev={"id": float("-inf")})]), "-Infinity is not JSON"),
], ids=["truncated", "empty", "object", "string", "empty-array", "duplicate-key",
        "unknown-key", "duplicate-seq", "bad-level", "nan", "infinity", "minus-infinity"])
def test_record_refuses_an_invalid_file_and_writes_nothing(
        monkeypatch, capsys, cli_engine, empty_cycle, tmp_path, payload, message):
    path = _json_file(tmp_path, payload)
    code, _o, err = _run(monkeypatch, capsys, "record", "rev-r", "--project", "proj-a",
                         "--from-file", str(path))
    assert code == 1 and err.startswith("✗ Error:")
    assert message in err
    assert export_triage(cli_engine, empty_cycle)["cards"] == []


@pytest.mark.parametrize(("source", "message"), [
    ("absent", "cannot read"),
    ("directory", "cannot read"),
    ("latin-1", "not UTF-8"),
    ("blank", "--from-file is empty"),
])
def test_record_from_an_unreadable_source_writes_nothing(
        monkeypatch, capsys, cli_engine, empty_cycle, tmp_path, source, message):
    latin1 = tmp_path / "latin1.json"
    latin1.write_bytes(json.dumps([_finding(title="café", ctx=["Crème brûlée."])],
                                  ensure_ascii=False).encode("latin-1"))
    target = {"absent": str(tmp_path / "absent.json"), "directory": str(tmp_path),
              "latin-1": str(latin1), "blank": " "}[source]
    code, _o, err = _run(monkeypatch, capsys, "record", "rev-r", "--project", "proj-a",
                         "--from-file", target)
    assert code == 1 and err.startswith("✗ Error:")
    assert message in err
    assert export_triage(cli_engine, empty_cycle)["cards"] == []


@pytest.mark.parametrize("command", [("record",), ("suggest", "--by", "Codex"),
                                     ("verify", "--by", "C"), ("deps", "--by", "C"),
                                     ("annotate", "--by", "C")],
                         ids=["record", "suggest", "verify", "deps", "annotate"])
@pytest.mark.parametrize("payload", ['[{"title": "cut', '{"K-1": {}, "K-1": {}}',
                                     '{"finding": "K-1", "changes": {"E": NaN}}',
                                     '{"finding": "K-1", "changes": {"S": -Infinity}}', None],
                         ids=["truncated", "duplicate-key", "nan", "minus-infinity", "absent"])
def test_a_file_refused_by_the_read_never_opens_the_database(
        monkeypatch, capsys, cli_engine, two_cards, tmp_path, command, payload):
    def no_engine():
        pytest.fail("the database was opened for a file the read refuses")

    monkeypatch.setattr(cli, "_get_engine", no_engine)
    path = tmp_path / "absent.json" if payload is None else _json_file(tmp_path, payload)
    code, _o, err = _run(monkeypatch, capsys, command[0], "rev-2", "--project", "proj-a",
                         "--from-file", str(path), *command[1:])
    assert code == 1 and err.startswith("✗ Error:")


def test_record_into_a_closed_cycle_is_refused(monkeypatch, capsys, cli_engine, two_cards,
                                              tmp_path):
    decide_findings(cli_engine, two_cards, {"K-1": {"dec": "fix"}, "K-2": {"dec": "note"}},
                    decided_by="owner", decision_source="chat")
    close_triage(cli_engine, two_cards, source="chat")
    before = export_triage(cli_engine, two_cards)["cards"]
    path = _json_file(tmp_path, [_finding(fp="late fp")])
    code, _o, err = _run(monkeypatch, capsys, "record", "rev-2", "--project", "proj-a",
                         "--from-file", str(path))
    assert code == 1 and "is closed" in err
    assert export_triage(cli_engine, two_cards)["cards"] == before


PROPOSALS = {"K-1": {"dec": "fix", "opt": "b", "note": "Zażółć"}, "2": {"dec": "discuss"}}


def test_suggest_from_a_file_equals_the_core_suggest_and_keeps_decisions(
        monkeypatch, capsys, cli_engine, two_cards, tmp_path):
    create_project(cli_engine, slug="proj-b", name="B", path="/tmp/proj-b")
    twin = open_triage(cli_engine, "proj-b", "rev-2", "review two", "claude-code")["cycle_id"]
    record_findings(cli_engine, twin, export_triage(cli_engine, two_cards)["cards"])
    for cycle_id in (two_cards, twin):
        decide_findings(cli_engine, cycle_id, {"K-2": {"dec": "backlog", "note": "owner's"}},
                        decided_by="owner", decision_source="chat 1")
    before = _decisions(cli_engine, two_cards)
    path = _json_file(tmp_path, PROPOSALS)
    code, stdout, err = _run(monkeypatch, capsys, "suggest", "rev-2", "--project", "proj-a",
                             "--from-file", str(path), "--by", "Codex (gpt-5.5)")
    assert code == 0, err
    assert "Recorded 2 proposal(s) by Codex (gpt-5.5)" in stdout
    suggest_findings(cli_engine, twin, "Codex (gpt-5.5)", PROPOSALS)
    via_cli = export_triage(cli_engine, two_cards)["suggested"]
    via_core = export_triage(cli_engine, twin)["suggested"]
    assert (via_cli["by"], via_cli["answers"]) == (via_core["by"], via_core["answers"])
    assert via_cli["answers"]["K-1"] == {"dec": "fix", "opt": "b", "note": "Zażółć",
                                         "by": "Codex (gpt-5.5)"}
    assert _decisions(cli_engine, two_cards) == before


def test_suggest_reads_utf8_json_from_stdin(monkeypatch, capsys, cli_engine, two_cards):
    payload = json.dumps({"K-2": {"dec": "note", "note": "ąę"}}, ensure_ascii=False)
    monkeypatch.setattr("sys.stdin", io.TextIOWrapper(io.BytesIO(payload.encode()),
                                                      encoding="ascii"))
    code, _o, err = _run(monkeypatch, capsys, "suggest", "--cycle-id", str(two_cards),
                         "--from-file", "-", "--by", "Codex")
    assert code == 0, err
    assert export_triage(cli_engine, two_cards)["suggested"]["answers"] == {
        "K-2": {"dec": "note", "opt": "", "note": "ąę", "by": "Codex"}}


@pytest.mark.parametrize(("payload", "by", "message"), [
    ('{"K-1": ', "Codex", "not valid JSON"),
    ('[{"dec": "fix"}]', "Codex", "suggestions must be a non-empty object"),
    ("{}", "Codex", "suggestions must be a non-empty object"),
    ('{"K-1": {"dec": "fix"}, "K-1": {"dec": "reject"}}', "Codex", "duplicate key 'K-1'"),
    ('{"K-1": {"dec": "fix", "opt": "a", "opt": "b"}}', "Codex", "duplicate key 'opt'"),
    ('{"by": "Codex", "date": "2026-12-09", "answers": {"K-1": {"dec": "fix"}}}', "Codex",
     "finding key 'by'"),
    ('{"K-1": {"dec": "fix", "by": "Codex"}}', "Codex", "unknown keys: by"),
    ('{"K-1": {"dec": "fix"}, "K-9": {"dec": "note"}}', "Codex", "no live finding K-9"),
    ('{"K-1": {"dec": "fix"}}', " ", "by is required"),
], ids=["truncated", "array", "empty-object", "duplicate-card", "duplicate-field",
        "suggested-envelope", "exported-answer", "unknown-card", "blank-by"])
def test_suggest_refuses_an_invalid_file_and_writes_nothing(
        monkeypatch, capsys, cli_engine, two_cards, tmp_path, payload, by, message):
    before = export_triage(cli_engine, two_cards)
    path = _json_file(tmp_path, payload)
    code, _o, err = _run(monkeypatch, capsys, "suggest", "rev-2", "--project", "proj-a",
                         "--from-file", str(path), "--by", by)
    assert code == 1 and err.startswith("✗ Error:")
    assert message in err
    assert export_triage(cli_engine, two_cards) == before


def test_suggest_on_a_closed_cycle_is_refused(monkeypatch, capsys, cli_engine, two_cards,
                                             tmp_path):
    decide_findings(cli_engine, two_cards, {"K-1": {"dec": "fix"}, "K-2": {"dec": "note"}},
                    decided_by="owner", decision_source="chat")
    close_triage(cli_engine, two_cards, source="chat")
    path = _json_file(tmp_path, {"K-1": {"dec": "reject"}})
    code, _o, err = _run(monkeypatch, capsys, "suggest", "rev-2", "--project", "proj-a",
                         "--from-file", str(path), "--by", "Codex")
    assert code == 1 and "is closed" in err
    assert export_triage(cli_engine, two_cards)["suggested"] is None


# ── the addressing matrix, every command ─────────────────────────────────────


def _command(name, tmp_path, template, digest="0" * 64):
    """argv tail of one triage command, run against whatever cycle the matrix
    addresses (the cycle has K-1 with option a, proposed by Codex); `digest` =
    the addressed cycle's export digest for `accept`."""
    text = tmp_path / "text.txt"
    text.write_text("K-1: note\n", encoding="utf-8")
    findings_file = _json_file(tmp_path, [_finding(fp="matrix fp")], "findings.json")
    proposals = _json_file(tmp_path, {"K-1": AGREED}, "proposals.json")
    verification = _json_file(tmp_path, {"finding": "K-1", "result": "confirmed_by_reading",
                                         "text": "read the save path"}, "verify.json")
    dependencies = _json_file(tmp_path, [], "deps.json")
    annotations = _json_file(tmp_path, {"K-1": {"exchange": "agreed"}}, "annotate.json")
    return {
        "export": ("--json",),
        "blind": ("--blind",),
        "page": ("--template", str(template), "--out", str(tmp_path / "out.html"), "--force"),
        "record": ("--from-file", str(findings_file)),
        "suggest": ("--from-file", str(proposals), "--by", "Codex"),
        "verify": ("--from-file", str(verification), "--by", "claude-code"),
        "deps": ("--from-file", str(dependencies), "--by", "claude-code"),
        "annotate": ("--from-file", str(annotations), "--by", "claude-code"),
        "withdraw": ("--by", "Codex", "--reason", "replaced"),
        "decide": ("--from-text", str(text), *OWNER_ARGS),
        "accept": ("--expected-by", "Codex", "--expected-digest", digest, *OWNER_ARGS),
        "close": ("--source", "chat"),
    }[name]


def _subcommand(name):
    """The subcommand a matrix entry runs (`blind` is `export --blind`)."""
    return "export" if name == "blind" else name


@pytest.fixture
def matrix(cli_engine, tmp_path, monkeypatch):
    """Project 'proj-c' registered at a real directory (the CWD), with cycle
    'rev-m' — K-1 proposed by Codex and decided, so every command succeeds —
    and, in 'proj-a', cycle id 1 next to a cycle CODED '1'."""
    create_project(cli_engine, slug="proj-c", name="C", path=str(tmp_path))
    first = open_triage(cli_engine, "proj-a", "rev-first", "t", "me")["cycle_id"]
    cycle_id = open_triage(cli_engine, "proj-c", "rev-m", "t", "me")["cycle_id"]
    record_findings(cli_engine, cycle_id, [_finding()])
    suggest_findings(cli_engine, cycle_id, "Codex", {"K-1": AGREED})
    decide_findings(cli_engine, cycle_id, {"K-1": {"dec": "note"}},
                    decided_by="owner", decision_source="chat")
    monkeypatch.chdir(tmp_path)
    return {"first": first, "cycle_id": cycle_id}


COMMANDS = ["export", "blind", "page", "record", "suggest", "verify", "deps", "annotate",
            "withdraw", "decide", "accept", "close"]


@pytest.mark.parametrize("name", COMMANDS)
@pytest.mark.parametrize("selector", ["code-cwd", "code-project", "id", "id-project"])
def test_every_command_addresses_a_cycle_by_code_or_id(monkeypatch, capsys, cli_engine,
                                                       matrix, template, tmp_path, name,
                                                       selector):
    cycle_id = matrix["cycle_id"]
    ref = {"code-cwd": ("rev-m",), "code-project": ("rev-m", "--project", "proj-c"),
           "id": ("--cycle-id", str(cycle_id)),
           "id-project": ("--cycle-id", str(cycle_id), "--project", "proj-c")}[selector]
    digest = export_triage(cli_engine, cycle_id)["digest"]
    argv = _command(name, tmp_path, template, digest)
    if name == "accept":  # the proposal is accepted over the existing decision
        argv = (*argv, "--overwrite")
    code, _o, err = _run(monkeypatch, capsys, _subcommand(name), *ref, *argv)
    assert code == 0, err
    if name == "close":
        assert export_triage(cli_engine, cycle_id)["closed"] is not None


@pytest.mark.parametrize("name", COMMANDS)
@pytest.mark.parametrize("ref", [
    ("rev-m", "--cycle-id", "2"),          # both
    (),                                    # neither
    ("rev-m", "--project", "proj-a"),      # the code exists only in proj-c
    ("--cycle-id", "2", "--project", "proj-a"),
    ("--cycle-id", "999"),
], ids=["both", "neither", "code-other-project", "id-other-project", "unknown-id"])
def test_every_command_refuses_a_bad_target_and_changes_nothing(
        monkeypatch, capsys, cli_engine, matrix, template, tmp_path, name, ref):
    assert matrix["cycle_id"] == 2
    before = (_decisions(cli_engine, 2), export_triage(cli_engine, 2))
    # The real cycle's digest: the target alone is what is wrong.
    argv = _command(name, tmp_path, template, before[1]["digest"])
    code, _o, err = _run(monkeypatch, capsys, _subcommand(name), *ref, *argv)
    assert code == 1 and err.startswith("✗ Error:")
    assert (_decisions(cli_engine, 2), export_triage(cli_engine, 2)) == before
    assert not (tmp_path / "out.html").exists()


@pytest.mark.parametrize("name", COMMANDS)
def test_every_command_reads_a_digit_code_as_a_code(monkeypatch, capsys, cli_engine, matrix,
                                                    template, tmp_path, name):
    """Cycle id 1 exists in proj-a: the positional '1' must find the cycle
    CODED '1', never id #1."""
    coded = open_triage(cli_engine, "proj-a", "1", "digit", "me")["cycle_id"]
    record_findings(cli_engine, coded, [_finding()])
    suggest_findings(cli_engine, coded, "Codex", {"K-1": AGREED})
    decide_findings(cli_engine, coded, {"K-1": {"dec": "note"}},
                    decided_by="owner", decision_source="chat")
    argv = _command(name, tmp_path, template, export_triage(cli_engine, coded)["digest"])
    if name == "accept":
        argv = (*argv, "--overwrite")
    code, stdout, err = _run(monkeypatch, capsys, _subcommand(name), "1", "--project", "proj-a",
                             *argv)
    assert code == 0, err
    if name == "export":
        assert json.loads(stdout)["cycle"]["id"] == coded
    assert export_triage(cli_engine, matrix["first"])["cards"] == []


@pytest.mark.parametrize("name", COMMANDS)
def test_a_code_outside_a_registered_project_needs_project(monkeypatch, capsys, matrix,
                                                           template, tmp_path, name):
    elsewhere = tmp_path.parent / f"{tmp_path.name}-unregistered"
    elsewhere.mkdir()
    monkeypatch.chdir(elsewhere)
    code, _o, err = _run(monkeypatch, capsys, _subcommand(name), "rev-m",
                         *_command(name, tmp_path, template))
    assert code == 1 and "Cannot detect project" in err


def test_config_get_prints_an_unset_template_as_empty(monkeypatch, capsys, tmp_path):
    monkeypatch.setenv("DCT_CONFIG_PATH", str(tmp_path / "absent.toml"))
    run_cli(monkeypatch, ["config", "get", "triage.template"])
    assert capsys.readouterr().out == "\n"


# ── page --plain (#988): the plain-language layer beside the page ────────────

# Valid for `two_cards` (K-1 options a, b; K-2 option a). Extra top-level keys
# (cycle, note) are the author's own metadata and stay allowed; the text keeps
# odd spacing and Polish letters so a re-serialisation would show.
PLAIN_OK = ('{"by": "Claude Code", "date": "2026-10-21", "cycle": "rev-2",  "note": "aid",\n'
            ' "cards": {"K-1": {"title": "Zażółć: utrata zapisu", "problem": "Dwie edycje…",\n'
            '   "opts": {"a": "Blokada wiersza", "b": "Ponów"}, "codex": "a", "amends": ""},\n'
            '  "K-2": {"title": "Drugi", "was": "x", "fix": "y"}}}\n')


def _plain_page(monkeypatch, capsys, template, out, plain, *extra):
    return _run(monkeypatch, capsys, "page", "rev-2", "--project", "proj-a",
                "--template", str(template), "--out", str(out), "--plain", str(plain), *extra)


@pytest.fixture
def pages(tmp_path):
    path = tmp_path / "pages"
    path.mkdir()
    return path


def _write_plain(tmp_path, text: str):
    path = tmp_path / "plain-rev-2.json"
    path.write_text(text, encoding="utf-8")
    return path


def test_plain_is_copied_verbatim_beside_the_page(monkeypatch, capsys, two_cards, template,
                                                  tmp_path, pages):
    source = _write_plain(tmp_path, PLAIN_OK)
    out = pages / "rev-2.html"
    code, stdout, err = _plain_page(monkeypatch, capsys, template, out, source)
    assert code == 0, err
    assert (pages / "plain.json").read_bytes() == source.read_bytes()
    first, _cards, _blind, plain = stdout.strip().splitlines()
    assert first.startswith(f"{out}: 2 cards, closed=no, digest=")  # the parsed line unchanged
    assert plain == f"{pages / 'plain.json'}: plain layer, 2 cards"
    assert out.exists()


def test_plain_with_a_directory_out_lands_beside_the_page(monkeypatch, capsys, two_cards,
                                                          template, tmp_path, pages):
    source = _write_plain(tmp_path, PLAIN_OK)
    code, _o, err = _plain_page(monkeypatch, capsys, template, pages, source)
    assert code == 0, err
    assert sorted(p.name for p in pages.iterdir()) == [
        "cards-blind.json", "cards.json", "plain.json", "rev-2.html"]


def _card(text_k1: str) -> str:
    return '{"cards": {"K-1": ' + text_k1 + "}}"


@pytest.mark.parametrize(("text", "named"), [
    ('{"cards": {"K-3": {"title": "t"}}}', "K-3"),                 # no such card
    ('{"cards": {"K-1": {"title": "t"}, "k-2": {"title": "t"}}}', "k-2"),  # key spelling
    ('{"cards": {"1": {"title": "t"}}}', "'1'"),                   # bare seq is not a card id
    (_card('{"problme": "typo"}'), "problme"),                     # unknown card field
    (_card('{"opts": {"c": "x"}}'), "'c'"),                        # K-1 has a, b only
    (_card('{"title": 5}'), "title"),                              # not a string
    (_card('{"opts": ["a"]}'), "opts"),                            # opts not an object
    (_card('{"opts": {"a": {"t": "x"}}}'), "opts"),                # option text not a string
    ('{"cards": {"K-1": "plain text"}}', "K-1"),                   # card not an object
    ('{"by": 7, "cards": {"K-1": {"title": "t"}}}', "by"),         # by not a string
    ('{"date": null, "cards": {"K-1": {"title": "t"}}}', "date"),
    ('{"cards": {}}', "cards"),                                    # names no card
    ('{"by": "x"}', "cards"),                                      # no cards at all
    ('{"cards": []}', "cards"),
    ('["K-1"]', "object"),                                         # not an object
    ('{"cards": {"K-1": {"title": "a"}, "K-1": {"title": "b"}}}', "K-1"),  # duplicate key
    (_card('{"title": "a", "title": "b"}'), "title"),              # duplicate field
    ('{"cards": {"K-1": {"title": "t"}}', "JSON"),                 # broken JSON
    ("", "JSON"),
])
def test_an_invalid_plain_file_writes_nothing(monkeypatch, capsys, two_cards, template,
                                              tmp_path, pages, text, named):
    source = _write_plain(tmp_path, text)
    code, _o, err = _plain_page(monkeypatch, capsys, template, pages / "rev-2.html", source)
    assert code == 1
    assert "plain" in err and named in err, err
    assert list(pages.iterdir()) == []  # neither the page nor plain.json


def test_a_plain_file_that_is_not_utf8_writes_nothing(monkeypatch, capsys, two_cards,
                                                      template, tmp_path, pages):
    source = tmp_path / "plain.json"
    source.write_bytes(b'{"cards": {"K-1": {"title": "\xff"}}}')
    code, _o, err = _plain_page(monkeypatch, capsys, template, pages / "rev-2.html", source)
    assert code == 1 and "UTF-8" in err
    assert list(pages.iterdir()) == []


def test_a_missing_plain_file_writes_nothing(monkeypatch, capsys, two_cards, template,
                                             tmp_path, pages):
    code, _o, err = _plain_page(monkeypatch, capsys, template, pages / "rev-2.html",
                                tmp_path / "nope.json")
    assert code == 1 and "nope.json" in err
    assert list(pages.iterdir()) == []


def test_an_existing_plain_json_needs_force_like_the_page(monkeypatch, capsys, two_cards,
                                                          template, tmp_path, pages):
    source = _write_plain(tmp_path, PLAIN_OK)
    published = pages / "plain.json"
    published.write_text('{"cards": {"K-1": {"title": "old"}}}', encoding="utf-8")
    out = pages / "rev-2.html"
    code, _o, err = _plain_page(monkeypatch, capsys, template, out, source)
    assert code == 1 and "--force" in err and "plain.json" in err
    assert "old" in published.read_text(encoding="utf-8")
    assert not out.exists()  # refused before the page was written

    assert _plain_page(monkeypatch, capsys, template, out, source, "--force")[0] == 0
    assert published.read_bytes() == source.read_bytes()


def test_a_plain_json_already_beside_the_page_is_validated_not_rewritten(
        monkeypatch, capsys, two_cards, template, pages):
    beside = pages / "plain.json"
    beside.write_text(PLAIN_OK, encoding="utf-8")
    before = os.stat(beside).st_mtime_ns
    code, stdout, err = _plain_page(monkeypatch, capsys, template, pages / "rev-2.html", beside)
    assert code == 0, err
    assert os.stat(beside).st_mtime_ns == before
    assert "plain layer, 2 cards" in stdout


def test_a_directory_named_plain_json_beside_the_page_is_refused(
        monkeypatch, capsys, two_cards, template, tmp_path, pages):
    (pages / "plain.json").mkdir()
    source = _write_plain(tmp_path, PLAIN_OK)
    code, _o, err = _plain_page(monkeypatch, capsys, template, pages / "rev-2.html", source,
                                "--force")
    assert code == 1 and "directory" in err
    assert not (pages / "rev-2.html").exists()


def test_a_page_without_plain_writes_no_plain_json(monkeypatch, capsys, two_cards, template,
                                                   pages):
    code, stdout, _e = _run(monkeypatch, capsys, "page", "rev-2", "--project", "proj-a",
                            "--template", str(template), "--out", str(pages))
    assert code == 0 and "plain layer" not in stdout
    assert sorted(p.name for p in pages.iterdir()) == [
        "cards-blind.json", "cards.json", "rev-2.html"]


# ── page: cards.json beside the page (owner decision K-4 (a), 2026-10-21) ────


def _page_into(monkeypatch, capsys, template, out, *extra):
    return _run(monkeypatch, capsys, "page", "rev-2", "--project", "proj-a",
                "--template", str(template), "--out", str(out), *extra)


def test_cards_json_is_the_export_command_output_byte_for_byte(
        monkeypatch, capsys, cli_engine, two_cards, template, pages):
    """The consultation file and `dct triage export --json` are one serialisation:
    whatever a consultant reads beside the page is what the export prints, and
    it parses back to the ledger's export."""
    suggest_findings(cli_engine, two_cards, "Codex", {"K-1": {"dec": "fix", "opt": "b",
                                                              "note": "`api` <b>retry</b>"}})
    code, stdout, err = _page_into(monkeypatch, capsys, template, pages)
    assert code == 0, err
    assert stdout.splitlines()[1] == f"{pages / 'cards.json'}: cards export, 2 cards"
    written = (pages / "cards.json").read_text(encoding="utf-8")
    run_cli(monkeypatch, ["triage", "export", "rev-2", "--project", "proj-a", "--json"])
    assert written == capsys.readouterr().out
    assert json.loads(written) == json.loads(json.dumps(export_triage(cli_engine, two_cards)))
    assert "`api` <b>retry</b>" in written  # texts as recorded, not page-escaped


def test_an_existing_cards_json_needs_force_and_blocks_the_page(
        monkeypatch, capsys, two_cards, template, pages):
    cards = pages / "cards.json"
    cards.write_text("an older cycle's export", encoding="utf-8")
    out = pages / "rev-2.html"
    code, _o, err = _page_into(monkeypatch, capsys, template, out)
    assert code == 1 and "--force" in err and "cards.json" in err
    assert cards.read_text(encoding="utf-8") == "an older cycle's export"
    assert not out.exists()  # checked before the page was written

    assert _page_into(monkeypatch, capsys, template, out, "--force")[0] == 0
    assert json.loads(cards.read_text(encoding="utf-8"))["cycle"]["code"] == "rev-2"


def test_a_directory_named_cards_json_is_refused_before_any_write(
        monkeypatch, capsys, two_cards, template, pages):
    (pages / "cards.json").mkdir()
    code, _o, err = _page_into(monkeypatch, capsys, template, pages / "rev-2.html", "--force")
    assert code == 1 and "cards.json" in err and "directory" in err
    assert sorted(p.name for p in pages.iterdir()) == ["cards.json"]


@pytest.mark.parametrize("name", ["cards.json", "cards-blind.json", "plain.json"])
def test_out_may_not_take_a_companion_files_name(monkeypatch, capsys, two_cards, template,
                                                 pages, name):
    code, _o, err = _page_into(monkeypatch, capsys, template, pages / name, "--force")
    assert code == 1 and name in err
    assert list(pages.iterdir()) == []


@pytest.mark.parametrize("name", ["CARDS-BLIND.JSON", "Cards.json", "plain.JSON"])
@pytest.mark.parametrize("force", [(), ("--force",)], ids=["plain", "force"])
def test_out_may_not_take_a_companion_files_name_in_another_letter_case(
        monkeypatch, capsys, two_cards, template, pages, name, force):
    """On a case-insensitive volume (macOS by default) `CARDS-BLIND.JSON` is
    the directory entry the blind export is written to last: the page would
    be replaced by JSON, or the build would fail after its first writes."""
    code, _o, err = _page_into(monkeypatch, capsys, template, pages / name, *force)
    assert code == 1 and name in err and "kept beside the page" in err
    assert list(pages.iterdir()) == []


def test_out_naming_the_plain_source_is_refused_and_the_source_kept(
        monkeypatch, capsys, two_cards, template, pages):
    """The source is not named plain.json, so with --force only this guard
    stands between the build and the layer's own source."""
    source = pages / "plain-rev-2.json"
    source.write_text(PLAIN_OK, encoding="utf-8")
    code, _o, err = _plain_page(monkeypatch, capsys, template, source, source, "--force")
    assert code == 1 and "--out is the --plain file" in err
    assert source.read_text(encoding="utf-8") == PLAIN_OK
    assert sorted(p.name for p in pages.iterdir()) == ["plain-rev-2.json"]


def test_a_template_named_like_a_companion_is_refused_and_kept(
        monkeypatch, capsys, two_cards, pages):
    """A template that sits where cards.json is about to be written is an
    input of the build: refused before any write, its bytes untouched."""
    template = pages / "cards.json"
    template.write_text(SKELETON, encoding="utf-8")
    code, _o, err = _page_into(monkeypatch, capsys, template, pages / "rev-2.html", "--force")
    assert code == 1 and "is an input of this build" in err
    assert template.read_text(encoding="utf-8") == SKELETON
    assert sorted(p.name for p in pages.iterdir()) == ["cards.json"]


def test_a_failed_build_writes_no_cards_json(monkeypatch, capsys, two_cards, tmp_path, pages):
    broken = tmp_path / "broken.html"
    broken.write_text(SKELETON.replace('id="triage-data"', 'id="other-data"'), encoding="utf-8")
    code, _o, _e = _page_into(monkeypatch, capsys, broken, pages / "rev-2.html")
    assert code == 1
    assert list(pages.iterdir()) == []


# ── page: cards-blind.json beside the page (triage lanes §5.1) ───────────────


def test_cards_blind_json_is_the_blind_export_byte_for_byte(
        monkeypatch, capsys, cli_engine, two_cards, template, pages):
    """The counter-model's input: what `dct triage export --blind` prints, with
    no position, author or digest in it."""
    suggest_findings(cli_engine, two_cards, "Codex", {"K-1": AGREED})
    code, stdout, err = _page_into(monkeypatch, capsys, template, pages)
    assert code == 0, err
    assert stdout.splitlines()[2] == f"{pages / 'cards-blind.json'}: blind export, 2 cards"
    written = (pages / "cards-blind.json").read_text(encoding="utf-8")
    run_cli(monkeypatch, ["triage", "export", "rev-2", "--project", "proj-a", "--blind"])
    assert written == capsys.readouterr().out
    assert json.loads(written) == json.loads(json.dumps(
        export_triage(cli_engine, two_cards, blind=True)))
    assert "Codex" not in written and "digest" not in written


def test_the_printed_digest_is_the_one_inside_the_page_and_cards_json(
        monkeypatch, capsys, cli_engine, two_cards, template, pages):
    suggest_findings(cli_engine, two_cards, "Codex", {"K-1": AGREED})
    code, stdout, err = _page_into(monkeypatch, capsys, template, pages)
    assert code == 0, err
    printed = stdout.splitlines()[0].rsplit("digest=", 1)[1]
    page = (pages / "rev-2.html").read_text(encoding="utf-8")
    cards = json.loads((pages / "cards.json").read_text(encoding="utf-8"))
    assert printed == _page_constant(page, "DIGEST") == cards["digest"]
    assert printed == export_triage(cli_engine, two_cards)["digest"]


def test_an_existing_cards_blind_json_needs_force_and_blocks_every_write(
        monkeypatch, capsys, two_cards, template, pages):
    blind = pages / "cards-blind.json"
    blind.write_text("an older cycle's blind export", encoding="utf-8")
    out = pages / "rev-2.html"
    code, _o, err = _page_into(monkeypatch, capsys, template, out)
    assert code == 1 and "--force" in err and "cards-blind.json" in err
    assert blind.read_text(encoding="utf-8") == "an older cycle's blind export"
    assert sorted(p.name for p in pages.iterdir()) == ["cards-blind.json"]

    assert _page_into(monkeypatch, capsys, template, out, "--force")[0] == 0
    assert json.loads(blind.read_text(encoding="utf-8"))["cycle"]["code"] == "rev-2"


def test_a_directory_named_cards_blind_json_is_refused_before_any_write(
        monkeypatch, capsys, two_cards, template, pages):
    (pages / "cards-blind.json").mkdir()
    code, _o, err = _page_into(monkeypatch, capsys, template, pages / "rev-2.html", "--force")
    assert code == 1 and "cards-blind.json" in err and "directory" in err
    assert sorted(p.name for p in pages.iterdir()) == ["cards-blind.json"]


def test_a_plain_source_named_like_a_companion_is_refused_before_any_write(
        monkeypatch, capsys, two_cards, template, pages):
    """--plain naming the cards.json the build is about to write beside the
    page would replace the layer's own source: refused, nothing written."""
    source = pages / "cards.json"
    source.write_text(PLAIN_OK, encoding="utf-8")
    code, _o, err = _plain_page(monkeypatch, capsys, template, pages / "rev-2.html", source,
                                "--force")
    assert code == 1 and "cards.json" in err
    assert sorted(p.name for p in pages.iterdir()) == ["cards.json"]
    assert source.read_text(encoding="utf-8") == PLAIN_OK


# ── verify / deps / annotate / withdraw (triage lanes §3) ────────────────────
# Each takes the MCP tool's own argument from a file (withdraw: two flags)
# and hands it to the same core function.


def test_verify_from_a_file_records_the_verification(monkeypatch, capsys, cli_engine,
                                                     two_cards, tmp_path):
    suggest_findings(cli_engine, two_cards, "Codex", {"K-1": AGREED})
    path = _json_file(tmp_path, {"finding": "K-1", "result": "reproduced", "text": "red test",
                                 "evidence": "tests/test_save.py::test_race",
                                 "changes": {"E": 3}, "reason": "reproduced by a test"})
    code, stdout, err = _run(monkeypatch, capsys, "verify", "rev-2", "--project", "proj-a",
                             "--from-file", str(path), "--by", "claude-code")
    assert code == 0, err
    lines = stdout.splitlines()
    assert lines[0].startswith("✓ Verification #") and "of K-1 recorded" in lines[0]
    assert "changed: E 2 → 3" in lines[0] and "stale proposals: 1" in lines[0]
    card = export_triage(cli_engine, two_cards)["cards"][0]
    assert (card["E"], card["orig"]) == (3, {"E": 2})
    assert card["verified"][0]["by"] == "claude-code"


def test_verify_names_a_decision_recorded_before_it(monkeypatch, capsys, cli_engine,
                                                   two_cards, tmp_path):
    decide_findings(cli_engine, two_cards, {"K-1": {"dec": "fix"}},
                    decided_by="owner", decision_source="chat")
    path = _json_file(tmp_path, {"finding": "K-1", "result": "refuted", "text": "no race"})
    code, stdout, err = _run(monkeypatch, capsys, "verify", "rev-2", "--project", "proj-a",
                             "--from-file", str(path), "--by", "claude-code")
    assert code == 0, err
    assert "  decided before this verification (re-decide if it matters): K-1" \
        in stdout.splitlines()


@pytest.mark.parametrize(("payload", "message"), [
    ('["K-1"]', "must be a JSON object"),
    ('{"result": "reproduced", "text": "t"}', "finding is required"),
    ('{"finding": "K-1", "result": "reproduced", "text": "t", "by": "x"}', "unknown keys: by"),
    ('{"finding": "K-1", "result": "maybe", "text": "t"}', "result"),
    ('{"finding": "K-1", "result": "reproduced", "text": "t", "changes": {"E": 3}}',
     "reason is required"),
    ('{"finding": "K-9", "result": "reproduced", "text": "t"}', "K-9"),
    ('{"finding": "K-1", "finding": "K-2", "result": "reproduced", "text": "t"}',
     "duplicate key 'finding'"),
], ids=["array", "no-finding", "unknown-key", "bad-result", "no-reason", "unknown-card",
        "duplicate-key"])
def test_verify_refuses_an_invalid_file_and_writes_nothing(
        monkeypatch, capsys, cli_engine, two_cards, tmp_path, payload, message):
    before = export_triage(cli_engine, two_cards)
    path = _json_file(tmp_path, payload)
    code, _o, err = _run(monkeypatch, capsys, "verify", "rev-2", "--project", "proj-a",
                         "--from-file", str(path), "--by", "claude-code")
    assert code == 1 and err.startswith("✗ Error:")
    assert message in err
    assert export_triage(cli_engine, two_cards) == before


DEPENDENCIES = [{"first": "K-1", "opt": "a", "then": ["K-2"], "effect": "moot",
                 "why": "the lock removes the second race", "text": "moot after the lock"}]


def test_deps_from_a_file_replaces_the_set(monkeypatch, capsys, cli_engine, two_cards,
                                           tmp_path):
    path = _json_file(tmp_path, DEPENDENCIES)
    code, stdout, err = _run(monkeypatch, capsys, "deps", "rev-2", "--project", "proj-a",
                             "--from-file", str(path), "--by", "claude-code")
    assert code == 0, err
    assert stdout.splitlines() == [
        f"✓ Dependencies of triage cycle #{two_cards}: 1 pair(s) (added 1, removed 0)"]
    assert export_triage(cli_engine, two_cards)["dependencies"] == [
        {**DEPENDENCIES[0], "then": "K-2"}]
    cleared = _json_file(tmp_path, [], "empty.json")
    code, stdout, _e = _run(monkeypatch, capsys, "deps", "rev-2", "--project", "proj-a",
                            "--from-file", str(cleared), "--by", "claude-code")
    assert code == 0 and "0 pair(s) (added 0, removed 1)" in stdout
    assert export_triage(cli_engine, two_cards)["dependencies"] == []


@pytest.mark.parametrize(("payload", "message"), [
    ('{"first": "K-1"}', "dependencies must be a list"),
    (json.dumps([{**DEPENDENCIES[0], "opt": "z"}]), "'z'"),
    (json.dumps([{**DEPENDENCIES[0], "then": ["K-1"]}]), "itself"),
    (json.dumps(DEPENDENCIES + [{**DEPENDENCIES[0], "first": "K-2", "then": ["K-1"]}]), "loop"),
], ids=["object", "foreign-option", "self", "loop"])
def test_deps_refuses_an_invalid_file_and_writes_nothing(
        monkeypatch, capsys, cli_engine, two_cards, tmp_path, payload, message):
    before = export_triage(cli_engine, two_cards)
    path = _json_file(tmp_path, payload)
    code, _o, err = _run(monkeypatch, capsys, "deps", "rev-2", "--project", "proj-a",
                         "--from-file", str(path), "--by", "claude-code")
    assert code == 1 and message in err
    assert export_triage(cli_engine, two_cards) == before


def test_annotate_from_a_file_sets_the_annotations(monkeypatch, capsys, cli_engine, two_cards,
                                                   tmp_path):
    path = _json_file(tmp_path, {"K-1": {"difference": "lock or retry", "spot": True},
                                 "K-2": {"same_fix": "same fix as K-1"}})
    code, stdout, err = _run(monkeypatch, capsys, "annotate", "rev-2", "--project", "proj-a",
                             "--from-file", str(path), "--by", "claude-code")
    assert code == 0, err
    assert stdout.splitlines() == ["✓ Annotated 2 finding(s) — spot check: K-1"]
    cards = export_triage(cli_engine, two_cards)["cards"]
    assert cards[0]["diff"] == {"text": "lock or retry", "by": "claude-code"}
    assert cards[1]["same_fix"] == "same fix as K-1"


def test_annotate_refuses_a_second_spot_check_and_writes_nothing(
        monkeypatch, capsys, cli_engine, two_cards, tmp_path):
    path = _json_file(tmp_path, {"K-1": {"spot": True}, "K-2": {"spot": True}})
    before = export_triage(cli_engine, two_cards)
    code, _o, err = _run(monkeypatch, capsys, "annotate", "rev-2", "--project", "proj-a",
                         "--from-file", str(path), "--by", "claude-code")
    assert code == 1 and "spot check" in err
    assert export_triage(cli_engine, two_cards) == before


def test_withdraw_takes_the_voice_out_and_keeps_its_rows(monkeypatch, capsys, cli_engine,
                                                         two_cards):
    suggest_findings(cli_engine, two_cards, "Codex", {"K-1": AGREED})
    code, stdout, err = _run(monkeypatch, capsys, "withdraw", "rev-2", "--project", "proj-a",
                             "--by", "Codex", "--reason", "replaced by another model")
    assert code == 0, err
    assert stdout.splitlines() == [
        f"✓ Withdrew Codex from triage cycle #{two_cards} — its proposals stay as history"]
    export = export_triage(cli_engine, two_cards)
    assert [p["withdrawn"] for p in export["participants"]] == [False, True]
    assert export["proposals"]["K-1"][1]["by"] == "Codex"


@pytest.mark.parametrize(("by", "reason", "message"), [
    ("claude-code", "x", "never withdrawn"),
    ("nobody", "x", "no counter participant"),
    ("Codex", " ", "reason is required"),
])
def test_withdraw_refusals_change_nothing(monkeypatch, capsys, cli_engine, two_cards, by,
                                          reason, message):
    suggest_findings(cli_engine, two_cards, "Codex", {"K-1": AGREED})
    before = export_triage(cli_engine, two_cards)
    code, _o, err = _run(monkeypatch, capsys, "withdraw", "rev-2", "--project", "proj-a",
                         "--by", by, "--reason", reason)
    assert code == 1 and message in err
    assert export_triage(cli_engine, two_cards) == before


def test_suggest_role_coordinator_revises_the_baseline(monkeypatch, capsys, cli_engine,
                                                       two_cards, tmp_path):
    path = _json_file(tmp_path, {"K-1": {"dec": "fix", "opt": "a", "reason": "a real race"}})
    code, stdout, err = _run(monkeypatch, capsys, "suggest", "rev-2", "--project", "proj-a",
                             "--from-file", str(path), "--by", "claude-code",
                             "--role", "coordinator")
    assert code == 0, err
    assert "Recorded 1 proposal(s) by claude-code as coordinator" in stdout
    own = export_triage(cli_engine, two_cards)["proposals"]["K-1"][0]
    assert (own["role"], own["dec"], own["reason"]) == ("coordinator", "fix", "a real race")
    code, _o, err = _run(monkeypatch, capsys, "suggest", "rev-2", "--project", "proj-a",
                         "--from-file", str(path), "--by", "claude-code")
    assert code == 1 and "coordinator" in err


def test_suggest_reports_identical_resubmissions(monkeypatch, capsys, cli_engine, two_cards,
                                                 tmp_path):
    path = _json_file(tmp_path, {"K-1": AGREED})
    argv = ("suggest", "rev-2", "--project", "proj-a", "--from-file", str(path), "--by", "Codex")
    assert _run(monkeypatch, capsys, *argv)[0] == 0
    code, stdout, _e = _run(monkeypatch, capsys, *argv)
    assert code == 0
    assert stdout.splitlines() == [
        "✓ Recorded 0 proposal(s) by Codex as counter — proposals, not decisions",
        "  unchanged (the same position is already recorded): K-1"]


# ── decide: the version 2 result keys ────────────────────────────────────────


def test_decide_reports_a_skipped_automatic_note(monkeypatch, capsys, cli_engine, two_cards,
                                                 tmp_path):
    """§6.1 E5: an automatic note never replaces an earlier answer — the
    output names the line it did not apply."""
    from dct.workflows.triage import set_dependencies

    set_dependencies(cli_engine, two_cards, DEPENDENCIES, "claude-code")
    decide_findings(cli_engine, two_cards, {"K-2": {"dec": "backlog", "note": "owner's"}},
                    decided_by="owner", decision_source="chat 1")
    digest = export_triage(cli_engine, two_cards)["digest"]
    path = tmp_path / "v2.txt"
    path.write_text(f"Page: v2 {digest}\nK-1: fix · variant (a)\n"
                    "K-2: note [auto K-1 (a)]\n", encoding="utf-8")
    code, stdout, err = _run(monkeypatch, capsys, "decide", "rev-2", "--project", "proj-a",
                             "--from-text", str(path), *OWNER_ARGS)
    assert code == 0, err
    assert ("  automatic notes not applied over an earlier answer: K-2"
            in stdout.splitlines())
    assert _decisions(cli_engine, two_cards)[2][:3] == ("backlog", None, "owner's")

