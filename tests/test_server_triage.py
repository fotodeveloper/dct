"""MCP-layer contract tests for the triage findings ledger tools (#909, #930).

dct/workflows/triage.py is covered by tests/test_triage_ledger.py; what is
tested HERE is the thin MCP marshalling layer in dct/mcp/server.py — what the
calling model drives:
  (a) every refusal comes back as {"error": ...} and writes NOTHING,
  (b) the '' / 0 "not given" sentinels of the string / int parameters,
  (c) the tool-call markup guard reaching INTO the batch payloads (a mangled
      call can fold siblings into a nested option text as easily as into a
      top-level field),
  (d) the slim acks — every write names its target: cycle_id / finding_id
      and the project slug, read from the cycle, never from the CWD (K-11),
  (e) the seventeen tools are registered, deferred (no alwaysLoad) and named in
      the server instructions' TRIAGE LEDGER paragraph without typos,
  (f) the cycle given as cycle_id OR its code with project, one shape for
      every cycle-taking tool (K-13), and the decision's audit fields (K-5),
  (g) triage lanes: the participant, verification, dependency and annotation
      writes, the blind export and the version 2 result shapes of the
      decision tools.

Tools are called directly (the SDK's @mcp.tool() returns the function
unchanged) with server._get_engine patched onto the fixture engine (`srv`).
"""

from __future__ import annotations

import asyncio
import re

import pytest

from dct.core.items import get_item
from dct.core.projects import create_project

TRIAGE_TOOLS = {
    "open_triage", "record_findings", "decide_findings", "suggest_findings",
    "close_triage", "list_findings", "finding_history", "reviewer_precision",
    "export_triage", "promote_finding_to_item",
    # #930
    "decide_findings_from_text", "accept_suggestions", "update_triage",
    # triage lanes
    "withdraw_participant", "verify_finding", "set_dependencies", "annotate_findings",
}


def finding(**over):
    base = {
        "title": "Orders of other customers are readable",
        "fp": "owner filter violated at order detail by a foreign pk",
        "S": 3, "O": 2, "E": 2, "K": "S", "origin": "diff", "type": "security",
        "area": "shop/views.py:42", "src": "codex",
        "ctx": ["Any logged-in user reads any order."],
        "opts": [
            {"k": "a", "t": "Filter by owner", "why": "removes the cause", "root": True, "rec": True},
            {"k": "b", "t": "Hide the URL", "why": "obscurity"},
        ],
    }
    base.update(over)
    return base


# K-5: who decided and where the owner's words are — required on every decide.
OWNER = {"decided_by": "owner", "decision_source": "owner paste 2026-10-13"}


def _open(srv, code="rev-1", project="test"):
    ack = srv.open_triage(code=code, topic="review of X", created_by="claude-test",
                          project=project)
    assert "error" not in ack, ack
    return ack["cycle_id"]


def _rows(table):
    return [dict(zip(table["cols"], r, strict=True)) for r in table["rows"]]


# ── registration / instructions ──────────────────────────────────────────────


def _wire_tools(srv):
    return {t.name: t for t in asyncio.run(srv.mcp.list_tools())}


def test_all_triage_tools_are_registered_and_deferred(srv):
    tools = _wire_tools(srv)
    assert TRIAGE_TOOLS <= set(tools)
    for name in TRIAGE_TOOLS:
        meta = tools[name].model_dump(by_alias=True, exclude_none=True).get("_meta") or {}
        assert meta.get("anthropic/alwaysLoad") is not True, name
    assert not TRIAGE_TOOLS & srv._ALWAYS_LOAD_TOOLS


def test_batch_parameters_are_typed_json_structures_on_the_wire(srv):
    """The model fills the schema: `findings` must be an array of objects and
    `decisions` / `suggestions` objects — never a string to stuff JSON into."""
    tools = _wire_tools(srv)
    assert tools["record_findings"].input_schema["properties"]["findings"]["type"] == "array"
    assert tools["decide_findings"].input_schema["properties"]["decisions"]["type"] == "object"
    assert tools["suggest_findings"].input_schema["properties"]["suggestions"]["type"] == "object"
    assert tools["set_dependencies"].input_schema["properties"]["dependencies"]["type"] == "array"
    assert tools["annotate_findings"].input_schema["properties"]["annotations"]["type"] == "object"
    changes = tools["verify_finding"].input_schema["properties"]["changes"]
    assert "object" in [branch["type"] for branch in changes["anyOf"]]


def test_instructions_paragraph_names_only_real_triage_tools(srv):
    text = srv._INSTRUCTIONS
    start = text.index("TRIAGE LEDGER")
    paragraph = text[start:text.index("\n\n", start)]
    named = set(re.findall(r"\b([a-z]+(?:_[a-z]+)+)\b", paragraph))
    assert named, paragraph
    assert named <= TRIAGE_TOOLS, sorted(named - TRIAGE_TOOLS)
    assert {"open_triage", "record_findings", "decide_findings", "suggest_findings",
            "close_triage", "export_triage", "decide_findings_from_text",
            "accept_suggestions", "update_triage", "withdraw_participant", "verify_finding",
            "set_dependencies", "annotate_findings"} <= named


def test_the_instructions_no_longer_name_the_pages_js_constants(srv):
    """#931 / D7: the page data travels in one JSON block; the instructions
    describe the export, not the retired CARDS / CLOSED / SUGGESTED constants."""
    text = srv._INSTRUCTIONS
    start = text.index("TRIAGE LEDGER")
    paragraph = text[start:text.index("\n\n", start)]
    assert not {"CARDS", "CLOSED", "SUGGESTED"} & set(re.findall(r"\b[A-Z]{4,}\b", paragraph))


# ── open_triage ──────────────────────────────────────────────────────────────


def test_open_triage_ack_and_empty_optionals_stored_as_null(srv):
    ack = srv.open_triage(code="rev-1", topic="t", created_by="me", project="test")
    assert set(ack) == {"cycle_id", "code", "project", "language"}
    assert ack["project"] == "test" and ack["language"] == "en"  # no [triage] language set
    cycle = srv.export_triage(cycle_id=ack["cycle_id"])["cycle"]
    assert cycle["scope"] is None and cycle["base_commit"] is None
    assert cycle["artifact_url"] is None and cycle["rubric_version"] == 2


def test_open_triage_stores_an_explicit_language_and_refuses_an_unknown_one(srv):
    """#991: the page language belongs to the cycle — stored, exported, and
    an unknown code is refused naming the shipped ones, nothing written."""
    ack = srv.open_triage(code="rev-pl", topic="t", created_by="me", project="test",
                          language=" PL ")
    assert ack["language"] == "pl"
    assert srv.export_triage(cycle_id=ack["cycle_id"])["cycle"]["language"] == "pl"
    out = srv.open_triage(code="rev-xx", topic="t", created_by="me", project="test",
                          language="xx")
    assert "unknown language 'xx'" in out["error"] and "en, pl" in out["error"]
    assert "error" in srv.export_triage(cycle="rev-xx", project="test")


def test_open_triage_takes_the_configured_language_when_none_is_given(
        srv, tmp_path, monkeypatch):
    config = tmp_path / "dct.toml"
    config.write_text('[triage]\nlanguage = "pl"\n', encoding="utf-8")
    monkeypatch.setenv("DCT_CONFIG_PATH", str(config))
    assert srv.open_triage(code="rev-cfg", topic="t", created_by="me",
                           project="test")["language"] == "pl"
    assert srv.open_triage(code="rev-arg", topic="t", created_by="me", project="test",
                           language="en")["language"] == "en"  # an explicit value wins


def test_open_triage_duplicate_code_is_an_error(srv):
    _open(srv)
    out = srv.open_triage(code="rev-1", topic="again", created_by="me", project="test")
    assert set(out) == {"error"} and "already exists" in out["error"]


def test_open_triage_markup_is_refused_before_any_write(srv):
    out = srv.open_triage(code="rev-1", topic='x <parameter name="scope">y', created_by="me",
                          project="test")
    assert set(out) == {"error"} and "markup" in out["error"]
    missing = srv.export_triage(cycle="rev-1", project="test")
    assert set(missing) == {"error"} and "No triage cycle 'rev-1'" in missing["error"]
    assert "error" not in srv.open_triage(code="rev-1", topic="t", created_by="me", project="test")


def test_open_triage_unknown_project_is_an_error(srv):
    out = srv.open_triage(code="rev-1", topic="t", created_by="me", project="zzz")
    assert set(out) == {"error"}


# ── record_findings ──────────────────────────────────────────────────────────


def test_record_findings_numbers_the_batch_and_links_recurrence(srv):
    c1 = _open(srv, "rev-1")
    out = srv.record_findings(cycle_id=c1, findings=[finding(), finding(fp="other fp", title="Other")])
    assert out["cycle_id"] == c1
    assert [r["seq"] for r in out["recorded"]] == [1, 2]
    assert [r["first_seen_id"] for r in out["recorded"]] == [None, None]

    c2 = _open(srv, "rev-2")
    again = srv.record_findings(cycle_id=c2, findings=[finding(fp="  Owner filter VIOLATED at order detail by a foreign pk.")])
    assert again["recorded"][0]["first_seen_id"] == out["recorded"][0]["finding_id"]


def test_record_findings_unknown_key_refuses_the_whole_batch(srv):
    cycle_id = _open(srv)
    out = srv.record_findings(cycle_id=cycle_id, findings=[finding(), finding(severity="HIGH")])
    assert set(out) == {"error"} and "severity" in out["error"]
    assert srv.list_findings(project="test")["rows"] == []


def test_record_findings_markup_nested_in_an_option_is_refused(srv):
    """The guard walks the nested payload and names the offending path."""
    cycle_id = _open(srv)
    bad = finding(opts=[{"k": "a", "t": "fix it</parameter><parameter name=\"x\">", "rec": True}])
    out = srv.record_findings(cycle_id=cycle_id, findings=[bad])
    assert set(out) == {"error"}
    assert "findings[0].opts[0].t" in out["error"]
    assert srv.list_findings(project="test")["rows"] == []


def test_record_findings_into_a_missing_cycle_is_an_error(srv):
    out = srv.record_findings(cycle_id=999, findings=[finding()])
    assert set(out) == {"error"} and "not found" in out["error"]


# ── suggest / decide / close ─────────────────────────────────────────────────


def test_suggestions_never_become_decisions(srv, engine):
    import sqlalchemy as sa

    from dct.db import triage_participants

    cycle_id = _open(srv)
    srv.record_findings(cycle_id=cycle_id, findings=[finding()])
    out = srv.suggest_findings(cycle_id=cycle_id, by="Codex",
                               suggestions={"K-1": {"dec": "fix", "opt": "a"}})
    with engine.connect() as conn:
        (stored_id,) = conn.execute(
            sa.select(triage_participants.c.id).where(
                triage_participants.c.cycle_id == cycle_id,
                triage_participants.c.label == "Codex")).scalars().all()
    assert out == {"cycle_id": cycle_id, "project": "test", "suggested": 1, "unchanged": [],
                   "participant": {"id": stored_id, "label": "Codex", "role": "counter"}}
    export = srv.export_triage(cycle_id=cycle_id)
    assert [p["by"] for p in export["proposals"]["K-1"]] == ["claude-test", "Codex"]
    assert export["proposals"]["K-1"][1]["dec"] == "fix"
    assert _rows(srv.list_findings(project="test"))[0]["decision"] is None
    out = srv.close_triage(cycle_id=cycle_id, source="chat")
    assert set(out) == {"error"} and "owner answer" in out["error"]


def test_suggest_resubmitting_the_same_position_is_unchanged(srv):
    cycle_id = _open(srv)
    srv.record_findings(cycle_id=cycle_id, findings=[finding()])
    srv.suggest_findings(cycle_id=cycle_id, by="Codex", suggestions={"K-1": {"dec": "fix"}})
    again = srv.suggest_findings(cycle_id=cycle_id, by="Codex", suggestions={"K-1": {"dec": "fix"}})
    assert (again["suggested"], again["unchanged"]) == (0, ["K-1"])


def test_a_changed_position_needs_its_reason_in_the_entry(srv):
    """§2.2: a different (dec, opt) is a new revision with `reason` — the
    reason travels inside the entry, next to dec / opt / note."""
    cycle_id = _open(srv)
    srv.record_findings(cycle_id=cycle_id, findings=[finding()])
    srv.suggest_findings(cycle_id=cycle_id, by="Codex", suggestions={"K-1": {"dec": "fix"}})
    before = srv.export_triage(cycle_id=cycle_id)
    bare = srv.suggest_findings(cycle_id=cycle_id, by="Codex",
                                suggestions={"K-1": {"dec": "backlog"}})
    assert set(bare) == {"error"} and "reason is required" in bare["error"]
    assert srv.export_triage(cycle_id=cycle_id) == before
    ok = srv.suggest_findings(cycle_id=cycle_id, by="Codex", suggestions={
        "K-1": {"dec": "backlog", "reason": "the verification lowered E"}})
    assert ok["suggested"] == 1
    row = srv.export_triage(cycle_id=cycle_id)["proposals"]["K-1"][1]
    assert (row["dec"], row["rev"], row["reason"], row["was"]) == (
        "backlog", 2, "the verification lowered E", {"dec": "fix", "opt": None})


def test_mcp_coordinator_can_confirm_the_baseline_without_a_reason(srv):
    cycle_id = _open(srv)
    srv.record_findings(cycle_id=cycle_id, findings=[finding()])
    result = srv.suggest_findings(cycle_id=cycle_id, by="claude-test", role="coordinator",
                                  suggestions={"K-1": {"dec": "fix", "opt": "a", "note": "Evidence"}})
    assert result["suggested"] == 1
    row = srv.export_triage(cycle_id=cycle_id)["proposals"]["K-1"][0]
    assert row["note"] == "Evidence" and row["reason"] is None


def test_the_coordinator_revises_its_baseline_with_role_coordinator(srv):
    cycle_id = _open(srv)
    srv.record_findings(cycle_id=cycle_id, findings=[finding()])
    as_counter = srv.suggest_findings(cycle_id=cycle_id, by="claude-test",
                                      suggestions={"K-1": {"dec": "backlog", "reason": "r"}})
    assert set(as_counter) == {"error"} and "coordinator" in as_counter["error"]
    wrong = srv.suggest_findings(cycle_id=cycle_id, by="Codex", role="coordinator",
                                 suggestions={"K-1": {"dec": "backlog", "reason": "r"}})
    assert set(wrong) == {"error"} and "'claude-test'" in wrong["error"]
    bad_role = srv.suggest_findings(cycle_id=cycle_id, by="claude-test", role="owner",
                                    suggestions={"K-1": {"dec": "backlog", "reason": "r"}})
    assert set(bad_role) == {"error"} and "role" in bad_role["error"]
    out = srv.suggest_findings(cycle_id=cycle_id, by="claude-test", role="coordinator",
                               suggestions={"K-1": {"dec": "backlog", "reason": "r"}})
    assert out["participant"]["role"] == "coordinator"
    own = srv.export_triage(cycle_id=cycle_id)["proposals"]["K-1"][0]
    assert (own["role"], own["dec"], own["reason"]) == ("coordinator", "backlog", "r")


def test_decide_reports_the_undecided_and_refuses_an_unknown_option(srv):
    cycle_id = _open(srv)
    srv.record_findings(cycle_id=cycle_id, findings=[finding(), finding(fp="fp two", title="Two")])
    bad = srv.decide_findings(cycle_id=cycle_id, **OWNER, decisions={"K-1": {"dec": "fix", "opt": "z"}})
    assert set(bad) == {"error"} and "'z'" in bad["error"]
    assert _rows(srv.list_findings(project="test"))[0]["decision"] is None

    ok = srv.decide_findings(cycle_id=cycle_id, **OWNER, decisions={"K-1": {"dec": "fix", "opt": "a", "note": "Tak, (a)."}})
    assert ok == {"cycle_id": cycle_id, "project": "test", "decided": 1, "undecided": [2],
                  "auto_reverted": []}


def test_decide_unknown_entry_key_is_an_error(srv):
    cycle_id = _open(srv)
    srv.record_findings(cycle_id=cycle_id, findings=[finding()])
    out = srv.decide_findings(cycle_id=cycle_id, **OWNER, decisions={"K-1": {"dec": "fix", "decision": "fix"}})
    assert set(out) == {"error"} and "decision" in out["error"]


def test_close_returns_the_closed_constant_and_locks_the_cycle(srv):
    cycle_id = _open(srv)
    srv.record_findings(cycle_id=cycle_id, findings=[finding(), finding(fp="fp two", title="Two")])
    srv.decide_findings(cycle_id=cycle_id, **OWNER, decisions={"K-1": {"dec": "fix", "opt": "a", "note": "ok"},
                                   "K-2": {"dec": "discuss", "note": "talk"}})
    out = srv.close_triage(cycle_id=cycle_id, source="chat 2026-10-13", notes=["Executed: K-1."])
    assert set(out) == {"cycle_id", "project", "closed_at", "closed", "left_open"}
    assert (out["cycle_id"], out["project"], out["left_open"]) == (cycle_id, "test", [])
    closed = out["closed"]
    assert closed["source"] == "chat 2026-10-13" and closed["notes"] == ["Executed: K-1."]
    assert closed["answers"]["K-2"] == {"dec": "discuss", "opt": "", "note": "talk",
                                        "basis": "own"}

    late = srv.decide_findings(cycle_id=cycle_id, **OWNER, decisions={"K-1": {"dec": "reject"}})
    assert set(late) == {"error"} and "closed" in late["error"]
    assert set(srv.record_findings(cycle_id=cycle_id, findings=[finding(fp="new")])) == {"error"}
    assert set(srv.suggest_findings(cycle_id=cycle_id, by="Codex", suggestions={"K-1": {"dec": "note"}})) == {"error"}
    assert set(srv.close_triage(cycle_id=cycle_id, source="again")) == {"error"}


def test_close_records_the_undecided_findings_as_left_open(srv):
    """§7 / D6: the close writes every still undecided finding as discuss,
    basis left_open, and names them; a cycle without any owner answer is
    refused with nothing written."""
    cycle_id = _open(srv)
    srv.record_findings(cycle_id=cycle_id, findings=[finding(), finding(fp="fp two", title="Two")])
    refused = srv.close_triage(cycle_id=cycle_id, source="chat")
    assert set(refused) == {"error"} and "owner answer" in refused["error"]
    assert srv.export_triage(cycle_id=cycle_id)["closed"] is None
    srv.decide_findings(cycle_id=cycle_id, **OWNER, decisions={"K-1": {"dec": "fix"}})
    out = srv.close_triage(cycle_id=cycle_id, source="chat")
    assert out["left_open"] == [2]
    assert out["closed"]["answers"]["K-2"] == {"dec": "discuss", "opt": "", "note": "",
                                               "basis": "left_open"}


def test_close_notes_omitted_means_none(srv):
    cycle_id = _open(srv)
    srv.record_findings(cycle_id=cycle_id, findings=[finding()])
    srv.decide_findings(cycle_id=cycle_id, **OWNER, decisions={"K-1": {"dec": "note"}})
    assert srv.close_triage(cycle_id=cycle_id, source="chat")["closed"]["notes"] == []


def test_close_markup_in_notes_is_refused(srv):
    cycle_id = _open(srv)
    srv.record_findings(cycle_id=cycle_id, findings=[finding()])
    srv.decide_findings(cycle_id=cycle_id, **OWNER, decisions={"K-1": {"dec": "note"}})
    out = srv.close_triage(cycle_id=cycle_id, source="chat", notes=["ok", "</invoke>"])
    assert set(out) == {"error"} and "notes[1]" in out["error"]
    assert srv.export_triage(cycle_id=cycle_id)["closed"] is None


# ── reads ────────────────────────────────────────────────────────────────────


def test_list_findings_filters_and_sentinels(srv):
    c1 = _open(srv, "rev-1")
    c2 = _open(srv, "rev-2")
    srv.record_findings(cycle_id=c1, findings=[finding()])
    srv.record_findings(cycle_id=c2, findings=[finding(fp="opinion fp", type="opinion", src="panel:style",
                                       area="docs/readme.md:1")])

    everything = srv.list_findings(project="test")
    assert len(everything["rows"]) == 2
    assert everything["cols"][:3] == ["id", "cycle_code", "seq"]
    assert [r["cycle_code"] for r in _rows(srv.list_findings(project="test", cycle="rev-1"))] == ["rev-1"]
    assert [r["cycle_code"] for r in _rows(srv.list_findings(project="test", cycle_id=c2))] == ["rev-2"]
    assert [r["class"] for r in _rows(srv.list_findings(project="test", cls="note"))] == ["note"]
    assert len(srv.list_findings(project="test", file="views.py")["rows"]) == 1
    assert len(srv.list_findings(project="test", source="panel:style")["rows"]) == 1
    assert len(srv.list_findings(project="test", limit=1)["rows"]) == 1


@pytest.mark.parametrize("kwargs", [
    {"cycle": "rev-1", "cycle_id": 1},
    {"cls": "urgent"},
    {"decision": "maybe"},
    {"limit": -1},
    {"project": "zzz"},
])
def test_list_findings_refusals(srv, kwargs):
    _open(srv)
    out = srv.list_findings(**{"project": "test", **kwargs})
    assert set(out) == {"error"}


def test_finding_history_spans_cycles_chronologically(srv):
    c1 = _open(srv, "rev-1")
    c2 = _open(srv, "rev-2")
    srv.record_findings(cycle_id=c1, findings=[finding()])
    srv.record_findings(cycle_id=c2, findings=[finding(fp="OWNER filter violated at order detail by a foreign pk")])
    hist = srv.finding_history("owner filter violated at order detail by a foreign pk",
                               project="test")
    assert [r["cycle_code"] for r in _rows(hist)] == ["rev-1", "rev-2"]
    assert set(srv.finding_history("", project="test")) == {"error"}


def test_reviewer_precision_counts_only_decided_findings(srv):
    cycle_id = _open(srv)
    srv.record_findings(cycle_id=cycle_id, findings=[
        finding(reviewers=["codex", "Panel:Security"]), finding(fp="b", reviewers=["codex"]),
        finding(fp="c", src="panel", reviewers=["panel:security"]), finding(fp="d")])
    srv.decide_findings(cycle_id=cycle_id, **OWNER, decisions={
        "K-1": {"dec": "fix"}, "K-2": {"dec": "reject"}, "K-4": {"dec": "note"}})
    out = srv.reviewer_precision(project="test")
    assert out["cols"] == ["reviewer", "decision", "n"]
    # K-1 counts for both of its reviewers; K-3 is undecided; K-4 has no token.
    assert out["rows"] == [["(unattributed)", "note", 1], ["codex", "fix", 1],
                           ["codex", "reject", 1], ["panel:security", "fix", 1]]
    assert set(srv.reviewer_precision(project="test", since="yesterday-ish")) == {"error"}


def test_list_findings_filters_by_a_reviewer_token(srv):
    cycle_id = _open(srv)
    srv.record_findings(cycle_id=cycle_id, findings=[
        finding(reviewers=["codex", "panel:security"]), finding(fp="b", reviewers=["codex"]),
        finding(fp="c")])
    seqs = [r["seq"] for r in _rows(srv.list_findings(project="test", reviewer="PANEL:Security"))]
    assert seqs == [1]
    assert len(srv.list_findings(project="test", reviewer="codex")["rows"]) == 2
    assert set(srv.list_findings(project="test", reviewer="not a token!")) == {"error"}


def test_record_findings_refuses_an_invalid_reviewer_token_and_writes_nothing(srv):
    cycle_id = _open(srv)
    for bad in ([], ["codex", "codex"], ["has space"], ["-lead"]):
        out = srv.record_findings(cycle_id=cycle_id, findings=[finding(), finding(
            fp="b", reviewers=bad)])
        assert set(out) == {"error"}, bad
    assert srv.list_findings(project="test")["rows"] == []


def test_export_missing_cycle_is_an_error(srv):
    assert set(srv.export_triage(cycle_id=12345)) == {"error"}


# ── promote_finding_to_item ──────────────────────────────────────────────────


def test_promote_ack_back_link_and_refusals(srv):
    cycle_id = _open(srv)
    rec = srv.record_findings(cycle_id=cycle_id, findings=[finding(), finding(fp="b", type="opinion")])["recorded"]
    srv.decide_findings(cycle_id=cycle_id, **OWNER, decisions={"K-1": {"dec": "fix", "opt": "a"}, "K-2": {"dec": "reject"}})
    fid = rec[0]["finding_id"]

    ack = srv.promote_finding_to_item(fid)
    assert set(ack) == {"id", "project", "item_type", "priority", "status", "title",
                        "short_title", "tags", "finding_id"}
    assert ack["finding_id"] == fid and ack["item_type"] == "issue" and ack["project"] == "test"
    assert ack["priority"] == "P1" and ack["tags"] == ["security"]
    assert get_item(srv._get_engine(), ack["id"])["title"] == finding()["title"]
    assert _rows(srv.list_findings(project="test"))[0]["item_id"] == ack["id"]

    twice = srv.promote_finding_to_item(fid)
    assert set(twice) == {"error"} and f"#{ack['id']}" in twice["error"]
    rejected = srv.promote_finding_to_item(rec[1]["finding_id"])
    assert set(rejected) == {"error"} and "reject" in rejected["error"]


def test_promote_explicit_priority_and_invalid_enum(srv):
    cycle_id = _open(srv)
    fid = srv.record_findings(cycle_id=cycle_id, findings=[finding()])["recorded"][0]["finding_id"]
    srv.decide_findings(cycle_id=cycle_id, **OWNER, decisions={"K-1": {"dec": "fix"}})
    assert set(srv.promote_finding_to_item(fid, item_type="bug")) == {"error"}
    ack = srv.promote_finding_to_item(fid, item_type="todo", priority="P3", component="shop")
    assert (ack["item_type"], ack["priority"]) == ("todo", "P3")


def test_promote_missing_finding_is_an_error(srv):
    assert set(srv.promote_finding_to_item(4242)) == {"error"}


def test_cycles_are_project_scoped_for_reads(srv):
    create_project(srv._get_engine(), slug="other", name="Other", path="/tmp/other")
    c_other = _open(srv, "rev-1", project="other")
    srv.record_findings(cycle_id=c_other, findings=[finding()])
    assert srv.list_findings(project="test")["rows"] == []
    assert len(srv.list_findings(project="other")["rows"]) == 1


# ── decision provenance (K-5) ────────────────────────────────────────────────


def _finding_row(srv, finding_id):
    import sqlalchemy as sa

    from dct.db import findings

    with srv._get_engine().connect() as conn:
        return conn.execute(
            sa.select(findings).where(findings.c.id == finding_id)).mappings().one()


def test_decide_requires_who_decided_and_where_on_the_wire(srv):
    """The model fills the schema: both audit fields are required parameters,
    not optional ones it may silently leave out."""
    schema = _wire_tools(srv)["decide_findings"].input_schema
    assert {"decisions", "decided_by", "decision_source"} <= set(schema["required"])
    assert not {"cycle_id", "cycle", "project"} & set(schema["required"])


@pytest.mark.parametrize("override", [
    {"decided_by": ""},
    {"decision_source": "   "},
    {"decided_by": "x" * 201},
    {"decision_source": "y" * 201},
    {"decision_source": 'chat <parameter name="decided_by">owner'},
])
def test_decide_refuses_a_missing_or_bad_audit_field_and_writes_nothing(srv, override):
    cycle_id = _open(srv)
    fid = srv.record_findings(cycle_id=cycle_id, findings=[finding()])["recorded"][0]["finding_id"]
    out = srv.decide_findings(cycle_id=cycle_id, decisions={"K-1": {"dec": "fix"}},
                              **{**OWNER, **override})
    assert set(out) == {"error"}
    row = _finding_row(srv, fid)
    assert (row["decision"], row["decided_by"], row["decision_source"]) == (None, None, None)


def test_decide_stores_the_audit_fields_and_a_redecision_replaces_them(srv):
    cycle_id = _open(srv)
    fid = srv.record_findings(cycle_id=cycle_id, findings=[finding()])["recorded"][0]["finding_id"]
    srv.decide_findings(cycle_id=cycle_id, decisions={"K-1": {"dec": "backlog"}},
                        decided_by="owner", decision_source="chat 2026-10-13 10:00")
    srv.decide_findings(cycle_id=cycle_id, decisions={"K-1": {"dec": "fix", "opt": "a"}},
                        decided_by="owner", decision_source="answers.txt line 3")
    row = _finding_row(srv, fid)
    assert (row["decision"], row["decided_by"], row["decision_source"]) == (
        "fix", "owner", "answers.txt line 3")


def test_suggestions_carry_no_decision_provenance(srv):
    cycle_id = _open(srv)
    fid = srv.record_findings(cycle_id=cycle_id, findings=[finding()])["recorded"][0]["finding_id"]
    srv.suggest_findings(cycle_id=cycle_id, by="Codex", suggestions={"K-1": {"dec": "fix"}})
    row = _finding_row(srv, fid)
    assert (row["decision"], row["decided_by"], row["decision_source"]) == (None, None, None)


# ── cycle by id or code, expected project (K-13 / K-11) ──────────────────────


def _digest(srv, cycle_id):
    """The digest of the cycle's export now — the page the owner saw."""
    return srv.export_triage(cycle_id=cycle_id)["digest"]


# finding()'s class is Fix now with option (a) recommended, so the
# coordinator's baseline is fix (a): a counter voice proposing the same agrees.
AGREED = {"dec": "fix", "opt": "a"}


def _writes(srv, target: dict, digest=None):
    """One call of every cycle-taking tool against `target` (cycle_id / cycle
    / project kwargs) — each must accept or refuse it the same way. `digest`
    () → the expected_digest accept passes, read when it is called."""
    digest = digest or (lambda: _digest(srv, srv.export_triage(**target)["cycle"]["id"]))
    return {
        "record": lambda: srv.record_findings(findings=[finding(fp="via target")], **target),
        "decide": lambda: srv.decide_findings(decisions={"K-1": {"dec": "note"}}, **OWNER, **target),
        "suggest": lambda: srv.suggest_findings(by="Codex", suggestions={"K-1": AGREED},
                                                **target),
        "close": lambda: srv.close_triage(source="chat", **target),
        "export": lambda: srv.export_triage(**target),
        "blind": lambda: srv.export_triage(blind=True, **target),
        "decide_text": lambda: srv.decide_findings_from_text(text="K-1: Odnotuj", **OWNER,
                                                             **target),
        "accept": lambda: srv.accept_suggestions(expected_by="Codex", overwrite=True,
                                                 expected_digest=digest(), **OWNER, **target),
        "update": lambda: srv.update_triage(artifact_url="https://example.com/t", **target),
        "verify": lambda: srv.verify_finding(finding="K-1", result="confirmed_by_reading",
                                             text="read the view", verified_by="claude-test",
                                             **target),
        "deps": lambda: srv.set_dependencies(dependencies=[], recorded_by="claude-test",
                                             **target),
        "annotate": lambda: srv.annotate_findings(annotations={"K-1": {"exchange": "agreed"}},
                                                  by="claude-test", **target),
        "withdraw": lambda: srv.withdraw_participant(by="Codex", reason="replaced", **target),
    }


def _ledger_state(srv, cycle_id):
    """Everything a refused call must leave untouched: the whole export and
    the stored decisions."""
    return srv.export_triage(cycle_id=cycle_id), _rows(srv.list_findings(project="test"))


@pytest.mark.parametrize("target", [
    {"cycle_id": "ID", "cycle": "rev-1"},          # both
    {},                                            # neither
    {"cycle": "rev-1"},                            # a code without its project
    {"cycle": "rev-9", "project": "test"},         # an unknown code
    {"cycle_id": "ID", "project": "other"},        # an id of another project
    {"cycle": "rev-1", "project": "other"},        # the code exists only in 'test'
    {"cycle_id": -1},                              # out of range
    {"cycle_id": 2_147_483_648},
    {"cycle": "1", "project": "test"},             # a numeric code is a code, not id #1
], ids=["both", "neither", "code-no-project", "unknown-code", "id-other-project",
        "code-other-project", "negative-id", "id-past-int", "digit-code"])
@pytest.mark.parametrize("tool", ["record", "decide", "suggest", "close", "export", "blind",
                                  "decide_text", "accept", "update", "verify", "deps",
                                  "annotate", "withdraw"])
def test_every_cycle_tool_refuses_a_bad_target_and_writes_nothing(srv, target, tool):
    create_project(srv._get_engine(), slug="other", name="Other", path="/tmp/other")
    _open(srv, "rev-x", project="other")
    cycle_id = _open(srv, "rev-1")
    assert cycle_id == 2  # cycle #1 exists (in 'other'): "1" must not reach it
    srv.record_findings(cycle_id=cycle_id, findings=[finding()])
    srv.suggest_findings(cycle_id=cycle_id, by="Codex", suggestions={"K-1": AGREED})
    before = _ledger_state(srv, cycle_id)
    target = {k: (cycle_id if v == "ID" else v) for k, v in target.items()}
    seen = before[0]["digest"]  # the real cycle's digest: only the target is wrong

    out = _writes(srv, target, digest=lambda: seen)[tool]()
    assert set(out) == {"error"}, out
    assert _ledger_state(srv, cycle_id) == before


@pytest.mark.parametrize("target", [
    {"cycle_id": "ID"},
    {"cycle_id": "ID", "project": "test"},
    {"cycle": "rev-1", "project": "test"},
], ids=["id", "id-and-project", "code-and-project"])
def test_every_cycle_tool_accepts_an_id_or_a_code_and_acks_the_target(srv, target):
    cycle_id = _open(srv, "rev-1")
    srv.record_findings(cycle_id=cycle_id, findings=[finding()])
    target = {k: (cycle_id if v == "ID" else v) for k, v in target.items()}
    calls = _writes(srv, target)

    # The accept comes before the verification, which makes every proposal stale.
    for name in ("record", "suggest", "decide", "decide_text", "accept", "verify", "deps",
                 "annotate", "update", "withdraw", "close"):
        ack = calls[name]()
        assert "error" not in ack, (name, ack)
        assert (ack["cycle_id"], ack["project"]) == (cycle_id, "test"), name
    exported = calls["export"]()
    assert (exported["cycle"]["id"], exported["cycle"]["project"]) == (cycle_id, "test")
    assert exported["closed"]["answers"]["K-1"]["basis"] == "accepted"
    assert exported["closed"]["answers"]["K-2"]["basis"] == "left_open"
    assert calls["blind"]()["cycle"]["code"] == "rev-1"


def test_the_ack_names_the_cycles_project_not_the_servers(srv, monkeypatch, tmp_path):
    """K-11: without `project` the ack still names where the write went — the
    cycle's project, read from the cycle, whatever directory the server runs in."""
    create_project(srv._get_engine(), slug="other", name="Other", path=str(tmp_path))
    monkeypatch.chdir("/tmp")  # 'test' is registered at /tmp/test, 'other' elsewhere
    c_other = _open(srv, "rev-1", project="other")
    ack = srv.record_findings(cycle_id=c_other, findings=[finding()])
    assert (ack["cycle_id"], ack["project"]) == (c_other, "other")


def test_a_numeric_code_is_found_as_a_code(srv):
    first = _open(srv, "rev-1")
    coded = _open(srv, str(first))  # a cycle CODED with the other cycle's id
    srv.record_findings(cycle=str(first), project="test", findings=[finding()])
    assert len(srv.export_triage(cycle_id=coded)["cards"]) == 1
    assert srv.export_triage(cycle_id=first)["cards"] == []


def test_list_findings_refuses_an_unknown_cycle(srv):
    _open(srv)
    for kwargs in ({"cycle": "nope"}, {"cycle_id": 999}):
        out = srv.list_findings(project="test", **kwargs)
        assert set(out) == {"error"}, kwargs


# ── promote: expected project, explicit verification result (K-11 / K-12) ────


def _decided_finding(srv, dec="fix", **over):
    cycle_id = _open(srv)
    fid = srv.record_findings(cycle_id=cycle_id, findings=[finding(**over)])["recorded"][0][
        "finding_id"]
    srv.decide_findings(cycle_id=cycle_id, **OWNER, decisions={"K-1": {"dec": dec}})
    return fid


def test_promote_of_another_projects_finding_is_refused_with_no_item(srv):
    create_project(srv._get_engine(), slug="other", name="Other", path="/tmp/other")
    fid = _decided_finding(srv)
    out = srv.promote_finding_to_item(fid, project="other")
    assert set(out) == {"error"} and "other" in out["error"]
    assert _finding_row(srv, fid)["item_id"] is None
    ack = srv.promote_finding_to_item(fid, project="test")
    assert ack["project"] == "test" and _finding_row(srv, fid)["item_id"] == ack["id"]


def test_promote_undecided_is_refused(srv):
    cycle_id = _open(srv)
    fid = srv.record_findings(cycle_id=cycle_id, findings=[finding()])["recorded"][0]["finding_id"]
    out = srv.promote_finding_to_item(fid)
    assert set(out) == {"error"} and "undecided" in out["error"]
    assert _finding_row(srv, fid)["item_id"] is None


def test_promote_unconfirmed_verify_is_tagged_and_explained(srv):
    fid = _decided_finding(srv, dec="verify", type="correctness")
    ack = srv.promote_finding_to_item(
        fid, unconfirmed=True, checked_conditions="ran the race test 50x on PG",
        reopen_condition="a CI failure on the same assert")
    assert ack["tags"] == ["unreproduced"]
    description = get_item(srv._get_engine(), ack["id"])["description"]
    assert "ran the race test 50x on PG" in description
    assert "a CI failure on the same assert" in description


def test_promote_plain_verify_is_not_called_unreproduced(srv):
    """'verify' orders a check; it reports none — no tag without the result."""
    fid = _decided_finding(srv, dec="verify", type="correctness")
    assert srv.promote_finding_to_item(fid)["tags"] == []


@pytest.mark.parametrize("kwargs", [
    {"unconfirmed": True},                                         # texts missing
    {"unconfirmed": True, "checked_conditions": "x"},              # one text missing
    {"checked_conditions": "x", "reopen_condition": "y"},          # texts without the flag
], ids=["no-texts", "one-text", "texts-without-flag"])
def test_promote_unconfirmed_needs_both_texts_and_the_flag(srv, kwargs):
    fid = _decided_finding(srv, dec="verify", type="correctness")
    out = srv.promote_finding_to_item(fid, **kwargs)
    assert set(out) == {"error"}
    assert _finding_row(srv, fid)["item_id"] is None


def test_promote_unconfirmed_on_a_fix_finding_is_refused(srv):
    fid = _decided_finding(srv, dec="fix")
    out = srv.promote_finding_to_item(fid, unconfirmed=True, checked_conditions="x",
                                      reopen_condition="y")
    assert set(out) == {"error"} and "verify" in out["error"]


# ── #930: decide_findings_from_text / accept_suggestions / update_triage ─────


def _two_findings(srv):
    cycle_id = _open(srv)
    srv.record_findings(cycle_id=cycle_id, findings=[finding(), finding(fp="fp two", title="Two")])
    return cycle_id


PAGE_TEXT = (
    "Triage review of X (test) — decyzje ownera (2026-10-14 10:00), rubric v2:\n"
    "Punkt wyjścia: propozycje Codex (2026-10-14)\n"
    "K-1: Fix teraz · wariant (b) [inna niż klasa Decide] · uwagi: OK · ale [później] uwagi: x\n"
)


def test_decide_from_text_records_the_named_cards_verbatim(srv):
    cycle_id = _two_findings(srv)
    out = srv.decide_findings_from_text(text=PAGE_TEXT, cycle="rev-1", project="test", **OWNER)
    assert out == {"cycle_id": cycle_id, "project": "test", "decided": 1, "undecided": [2],
                   "parsed": 1, "skipped": [], "auto_skipped": [], "auto_reverted": []}
    row = _rows(srv.list_findings(project="test"))[0]
    assert (row["decision"], row["decision_opt"]) == ("fix", "b")
    fid = row["id"]
    stored = _finding_row(srv, fid)
    assert stored["decision_note"] == "OK · ale [później] uwagi: x"
    assert (stored["decided_by"], stored["decision_source"]) == (
        "owner", "owner paste 2026-10-13")
    # K-40: the prefill line is kept verbatim in its own field, not in the note.
    assert stored["decision_text_origin"] == "Punkt wyjścia: propozycje Codex (2026-10-14)"


def test_decide_from_text_skips_cards_left_without_a_decision(srv):
    """K-31: a "— (brak decyzji)" line with no note is not addressed — its
    stored decision stays and the ack lists it; a text of only such lines
    decides nothing."""
    cycle_id = _two_findings(srv)
    srv.decide_findings(cycle_id=cycle_id, **OWNER, decisions={"K-2": {"dec": "backlog"}})
    out = srv.decide_findings_from_text(
        text="K-1: Odnotuj\nK-2: — (brak decyzji)", cycle_id=cycle_id, **OWNER)
    assert (out["decided"], out["skipped"], out["undecided"]) == (1, ["K-2"], [])
    assert [r["decision"] for r in _rows(srv.list_findings(project="test"))] == [
        "note", "backlog"]

    before = _ledger_state(srv, cycle_id)
    only = srv.decide_findings_from_text(text="K-1: — (brak decyzji)\nK-2: — (brak decyzji)",
                                         cycle_id=cycle_id, **OWNER)
    assert (only["decided"], only["parsed"], only["skipped"]) == (0, 0, ["K-1", "K-2"])
    assert _ledger_state(srv, cycle_id) == before


def test_decide_from_text_keeps_earlier_decisions_of_cards_it_omits(srv):
    cycle_id = _two_findings(srv)
    srv.decide_findings(cycle_id=cycle_id, **OWNER, decisions={"K-2": {"dec": "backlog"}})
    out = srv.decide_findings_from_text(text="K-1: reject", cycle_id=cycle_id, **OWNER)
    assert out["undecided"] == []
    assert [r["decision"] for r in _rows(srv.list_findings(project="test"))] == [
        "reject", "backlog"]


@pytest.mark.parametrize(("text", "needle"), [
    ("", "no card line"),
    ("K-1: fix\nK-2: — (brak decyzji) · uwagi: później", "line 2"),  # a note, no decision
    ("K-1: fix\nK-7: note", "K-7"),
    ("K-1: fix · wariant (z)", "wariant (z)"),
    ("K-1: fix\nK-01: note", "twice"),
    ("Proszę o fix", "line 1"),
])
def test_decide_from_text_parse_errors_name_the_line_and_write_nothing(srv, text, needle):
    cycle_id = _two_findings(srv)
    before = _ledger_state(srv, cycle_id)
    out = srv.decide_findings_from_text(text=text, cycle_id=cycle_id, **OWNER)
    assert set(out) == {"error"} and needle in out["error"], out
    assert _ledger_state(srv, cycle_id) == before


def test_decide_from_text_refuses_reject_of_a_promoted_open_finding(srv):
    cycle_id = _two_findings(srv)
    srv.decide_findings(cycle_id=cycle_id, **OWNER, decisions={"K-1": {"dec": "fix"}})
    fid = _rows(srv.list_findings(project="test"))[0]["id"]
    assert "error" not in srv.promote_finding_to_item(fid)
    before = _ledger_state(srv, cycle_id)
    out = srv.decide_findings_from_text(text="K-2: note\nK-1: reject", cycle_id=cycle_id,
                                        **OWNER)
    assert set(out) == {"error"}
    assert _ledger_state(srv, cycle_id) == before  # K-2's valid entry is not written either


@pytest.mark.parametrize("override", [
    {"decided_by": ""}, {"decision_source": "  "}, {"text": 'K-1: fix <parameter name="x">'},
])
def test_decide_from_text_refuses_bad_audit_fields_and_markup(srv, override):
    cycle_id = _two_findings(srv)
    out = srv.decide_findings_from_text(cycle_id=cycle_id,
                                        **{"text": "K-1: fix", **OWNER, **override})
    assert set(out) == {"error"}
    assert _rows(srv.list_findings(project="test"))[0]["decision"] is None


def test_decide_from_text_requires_the_text_and_both_audit_fields_on_the_wire(srv):
    schema = _wire_tools(srv)["decide_findings_from_text"].input_schema
    assert {"text", "decided_by", "decision_source"} <= set(schema["required"])
    accept = _wire_tools(srv)["accept_suggestions"].input_schema
    assert {"expected_digest", "decided_by", "decision_source"} <= set(accept["required"])
    assert "expected_by" not in accept["required"]  # §6.2: an optional extra check
    assert accept["properties"]["overwrite"]["default"] is False


def test_a_version_2_text_is_bound_to_the_page_digest(srv):
    """§6.1: the page line binds the text to the export it was built from;
    an [accepted] line is recorded with basis 'accepted'."""
    cycle_id = _two_findings(srv)
    srv.suggest_findings(cycle_id=cycle_id, by="Codex", suggestions={"K-1": AGREED})
    digest = _digest(srv, cycle_id)
    text = f"Page: v2 {digest}\nK-1: fix · variant (a) [accepted]\n"
    stale = srv.decide_findings_from_text(text=text.replace(digest, "0" * 64),
                                          cycle_id=cycle_id, **OWNER)
    assert set(stale) == {"error"} and "rebuild the page" in stale["error"]
    out = srv.decide_findings_from_text(text=text, cycle_id=cycle_id, **OWNER)
    assert out["decided"] == 1
    assert srv.export_triage(cycle_id=cycle_id)["decided"] == {
        "K-1": {"dec": "fix", "opt": "a", "basis": "accepted"}}


def test_accept_suggestions_takes_each_agreed_position_with_its_voices_prefix(srv):
    cycle_id = _two_findings(srv)
    srv.suggest_findings(cycle_id=cycle_id, by="Codex",
                         suggestions={"K-1": {**AGREED, "note": "go"}})
    out = srv.accept_suggestions(cycle_id=cycle_id, expected_by="Codex",
                                 expected_digest=_digest(srv, cycle_id), **OWNER)
    assert out == {"cycle_id": cycle_id, "project": "test", "decided": 1, "undecided": [2],
                   "incomplete": ["K-2"], "not_agreed": [], "already_decided": [],
                   "auto_reverted": []}
    stored = _finding_row(srv, _rows(srv.list_findings(project="test"))[0]["id"])
    assert (stored["decision"], stored["decision_opt"], stored["decision_note"]) == (
        "fix", "a", "[accepted proposal claude-test, Codex] Codex: go")
    assert (stored["decided_by"], stored["decision_source"]) == ("owner", "owner paste 2026-10-13")


def test_accept_suggestions_without_expected_by_accepts_every_voice(srv):
    cycle_id = _two_findings(srv)
    for by in ("Codex", "panel"):
        srv.suggest_findings(cycle_id=cycle_id, by=by, suggestions={"K-1": AGREED})
    out = srv.accept_suggestions(cycle_id=cycle_id, expected_digest=_digest(srv, cycle_id),
                                 **OWNER)
    assert (out["decided"], out["incomplete"]) == (1, ["K-2"])


@pytest.mark.parametrize("setup", ["none", "other-author", "mixed-authors", "not-agreed",
                                   "decided", "revised-same-author", "card-added",
                                   "empty-digest"])
def test_accept_suggestions_refusals_write_nothing(srv, setup):
    cycle_id = _two_findings(srv)
    if setup in ("other-author", "mixed-authors"):
        srv.suggest_findings(cycle_id=cycle_id, by="panel", suggestions={"K-2": {"dec": "note"}})
    if setup not in ("none", "other-author"):
        proposal = {"dec": "backlog"} if setup == "not-agreed" else AGREED
        srv.suggest_findings(cycle_id=cycle_id, by="Codex", suggestions={"K-1": proposal})
    if setup == "decided":
        srv.decide_findings(cycle_id=cycle_id, **OWNER, decisions={"K-1": {"dec": "backlog"}})
    seen = _digest(srv, cycle_id)
    # K-32: what changed after the owner's page was built.
    if setup == "revised-same-author":
        srv.suggest_findings(cycle_id=cycle_id, by="Codex",
                             suggestions={"K-1": {**AGREED, "note": "revised"}})
    if setup == "card-added":
        srv.record_findings(cycle_id=cycle_id, findings=[finding(fp="late fp", title="Late")])
    if setup == "empty-digest":
        seen = ""
    before = _ledger_state(srv, cycle_id)
    out = srv.accept_suggestions(cycle_id=cycle_id, expected_by="Codex",
                                 expected_digest=seen, **OWNER)
    assert set(out) == {"error"}, out
    if setup in ("revised-same-author", "card-added"):
        assert "digest" in out["error"]
    if setup == "not-agreed":
        assert "nothing to accept" in out["error"]
    assert _ledger_state(srv, cycle_id) == before


def test_accept_suggestions_with_overwrite_replaces_and_reports_the_decision(srv):
    cycle_id = _two_findings(srv)
    srv.suggest_findings(cycle_id=cycle_id, by="Codex", suggestions={"K-1": AGREED})
    srv.decide_findings(cycle_id=cycle_id, **OWNER, decisions={"K-1": {"dec": "backlog"}})
    out = srv.accept_suggestions(cycle_id=cycle_id, expected_by="Codex", overwrite=True,
                                 expected_digest=_digest(srv, cycle_id), **OWNER)
    assert out["already_decided"] == ["K-1"]
    stored = _finding_row(srv, _rows(srv.list_findings(project="test"))[0]["id"])
    assert (stored["decision"], stored["decision_note"]) == (
        "fix", "[accepted proposal claude-test, Codex]")


def test_update_triage_sets_and_clears_the_page_link(srv):
    cycle_id = _open(srv)
    url = "https://example.com/artifact/abc"
    assert srv.update_triage(artifact_url=url, cycle="rev-1", project="test") == {
        "cycle_id": cycle_id, "project": "test", "code": "rev-1", "artifact_url": url}
    assert srv.export_triage(cycle_id=cycle_id)["cycle"]["artifact_url"] == url
    cleared = srv.update_triage(artifact_url="__clear__", cycle_id=cycle_id)
    assert cleared["artifact_url"] is None
    assert srv.export_triage(cycle_id=cycle_id)["cycle"]["artifact_url"] is None


@pytest.mark.parametrize("url", ["", "x" * 501, 'u <parameter name="cycle">2'],
                         ids=["omitted", "too-long", "markup"])
def test_update_triage_refusals_write_nothing(srv, url):
    cycle_id = _open(srv)
    srv.update_triage(artifact_url="https://example.com/kept", cycle_id=cycle_id)
    out = srv.update_triage(artifact_url=url, cycle_id=cycle_id)
    assert set(out) == {"error"}
    assert srv.export_triage(cycle_id=cycle_id)["cycle"]["artifact_url"] == \
        "https://example.com/kept"


def test_the_new_writes_refuse_a_closed_cycle(srv):
    cycle_id = _two_findings(srv)
    srv.suggest_findings(cycle_id=cycle_id, by="Codex", suggestions={"K-1": {"dec": "fix"}})
    srv.decide_findings(cycle_id=cycle_id, **OWNER,
                        decisions={"K-1": {"dec": "fix"}, "K-2": {"dec": "note"}})
    srv.close_triage(cycle_id=cycle_id, source="chat")
    before = _ledger_state(srv, cycle_id)
    for out in (
        srv.decide_findings_from_text(text="K-1: reject", cycle_id=cycle_id, **OWNER),
        srv.accept_suggestions(cycle_id=cycle_id, expected_by="Codex", overwrite=True,
                               expected_digest=_digest(srv, cycle_id), **OWNER),
        srv.update_triage(artifact_url="https://example.com/late", cycle_id=cycle_id),
        *(call() for name, call in _writes(srv, {"cycle_id": cycle_id}).items()
          if name in ("verify", "deps", "annotate", "withdraw")),
    ):
        assert set(out) == {"error"} and "closed" in out["error"], out
    assert _ledger_state(srv, cycle_id) == before


# ── triage lanes: participants, verifications, dependencies, annotations ─────


def test_withdraw_participant_ack_and_refusals(srv):
    cycle_id = _two_findings(srv)
    srv.suggest_findings(cycle_id=cycle_id, by="Codex", suggestions={"K-1": AGREED})
    for by, reason, needle in (("claude-test", "r", "never withdrawn"),
                               ("nobody", "r", "no counter participant"),
                               ("Codex", " ", "reason")):
        before = _ledger_state(srv, cycle_id)
        out = srv.withdraw_participant(by=by, reason=reason, cycle_id=cycle_id)
        assert set(out) == {"error"} and needle in out["error"], out
        assert _ledger_state(srv, cycle_id) == before
    ack = srv.withdraw_participant(by="Codex", reason="replaced by panel", cycle_id=cycle_id)
    assert set(ack) == {"cycle_id", "project", "participant", "withdrawn_at"}
    assert ack["participant"]["label"] == "Codex"
    export = srv.export_triage(cycle_id=cycle_id)
    assert [p["withdrawn"] for p in export["participants"]] == [False, True]
    again = srv.suggest_findings(cycle_id=cycle_id, by="Codex", suggestions={"K-2": AGREED})
    assert set(again) == {"error"} and "withdrew" in again["error"]


def _stored_verification(engine, cycle_id, seq):
    """(the finding's verification row ids, its stored class_rec), read from
    the tables rather than from any tool's answer."""
    import sqlalchemy as sa

    from dct.db import finding_verifications, findings

    with engine.connect() as conn:
        finding_id, class_rec = conn.execute(
            sa.select(findings.c.id, findings.c.class_rec)
            .where(findings.c.cycle_id == cycle_id, findings.c.seq == seq)).one()
        ids = conn.execute(
            sa.select(finding_verifications.c.id)
            .where(finding_verifications.c.finding_id == finding_id)
            .order_by(finding_verifications.c.id)).scalars().all()
    return ids, class_rec


def test_verify_finding_moves_the_fields_and_makes_proposals_stale(srv, engine):
    cycle_id = _two_findings(srv)
    srv.suggest_findings(cycle_id=cycle_id, by="Codex", suggestions={"K-1": AGREED})
    ack = srv.verify_finding(finding="K-1", result="reproduced", text="red test fails",
                             verified_by="claude-test", evidence="tests/test_x.py::test_y",
                             changes={"E": 3}, reason="reproduced by a test", cycle_id=cycle_id)
    (stored_id,), stored_class = _stored_verification(engine, cycle_id, 1)
    assert ack == {"cycle_id": cycle_id, "project": "test", "finding": "K-1",
                   "verification_id": stored_id,
                   "changed": {"E": {"from": 2, "to": 3}}, "class_rec": "fix",
                   "override_kept": [], "decided_before": [], "stale": 1}
    assert stored_class == "fix"
    card = srv.export_triage(cycle_id=cycle_id)["cards"][0]
    assert (card["E"], card["orig"]) == (3, {"E": 2})
    assert card["verified"][0]["evidence"] == "tests/test_x.py::test_y"


@pytest.mark.parametrize(("changes", "field", "value", "cls"), [
    ({"impact": 1}, "S", 1, "quick"),
    ({"reachability": 0}, "O", 0, "reject"),
    ({"evidence": 1}, "E", 1, "verify"),
], ids=["impact", "reachability", "evidence"])
def test_verify_finding_takes_the_full_field_names_its_schema_names(srv, engine, changes, field,
                                                                     value, cls):
    """The docstring promises `S | impact`, `O | reachability`, `E |
    evidence`: a full name moves its field and re-derives the class."""
    cycle_id = _two_findings(srv)
    ack = srv.verify_finding(finding="K-1", result="confirmed_by_reading", text="read it",
                             verified_by="claude-test", changes=changes,
                             reason="the reading shows otherwise", cycle_id=cycle_id)
    assert "error" not in ack, ack
    before = {"S": 3, "O": 2, "E": 2}[field]
    assert ack["changed"] == {field: {"from": before, "to": value}}
    (stored_id,), stored_class = _stored_verification(engine, cycle_id, 1)
    assert (ack["verification_id"], ack["class_rec"], stored_class) == (stored_id, cls, cls)
    assert srv.export_triage(cycle_id=cycle_id)["cards"][0][field] == value


@pytest.mark.parametrize(("kwargs", "needle"), [
    ({"changes": {"E": 3}}, "reason is required"),
    ({"result": "maybe"}, "result"),
    ({"finding": "K-9"}, "K-9"),
    ({"changes": {"S": 2, "impact": 2}, "reason": "r"}, "S and impact name the same field"),
    ({"text": "read <invoke name=\"x\">"}, "markup"),
    ({"verified_by": ""}, "verified_by"),
], ids=["no-reason", "bad-result", "unknown-finding", "both-spellings", "markup", "no-author"])
def test_verify_finding_refusals_write_nothing(srv, kwargs, needle):
    cycle_id = _two_findings(srv)
    before = _ledger_state(srv, cycle_id)
    call = {"finding": "K-1", "result": "confirmed_by_reading", "text": "read it",
            "verified_by": "claude-test", **kwargs}
    out = srv.verify_finding(cycle_id=cycle_id, **call)
    assert set(out) == {"error"} and needle in out["error"], out
    assert _ledger_state(srv, cycle_id) == before


DEPENDENCY = {"first": "K-1", "opt": "a", "then": ["K-2"], "effect": "moot",
              "why": "K-1 (a) removes K-2's cause", "text": "moot once K-1 (a) is fixed"}


def test_set_dependencies_replaces_the_set_and_exports_it(srv):
    cycle_id = _two_findings(srv)
    ack = srv.set_dependencies(dependencies=[DEPENDENCY], recorded_by="claude-test",
                               cycle_id=cycle_id)
    assert ack == {"cycle_id": cycle_id, "project": "test", "dependencies": 1, "added": 1,
                   "removed": 0, "auto_reverted": []}
    assert srv.export_triage(cycle_id=cycle_id)["dependencies"] == [
        {"first": "K-1", "opt": "a", "then": "K-2", "effect": "moot",
         "why": DEPENDENCY["why"], "text": DEPENDENCY["text"]}]
    cleared = srv.set_dependencies(dependencies=[], recorded_by="claude-test", cycle_id=cycle_id)
    assert (cleared["dependencies"], cleared["removed"]) == (0, 1)
    assert srv.export_triage(cycle_id=cycle_id)["dependencies"] == []


@pytest.mark.parametrize(("dependencies", "needle"), [
    ([{**DEPENDENCY, "opt": "z"}], "'z'"),
    ([{**DEPENDENCY, "then": ["K-1"]}], "itself"),
    ([DEPENDENCY, {**DEPENDENCY, "first": "K-2", "opt": "a", "then": ["K-1"]}], "loop"),
    ([{**DEPENDENCY, "effect": "block"}], "effect"),
    ([{**DEPENDENCY, "why": "x </parameter>"}], "markup"),
], ids=["foreign-option", "self", "loop", "bad-effect", "markup"])
def test_set_dependencies_refusals_write_nothing(srv, dependencies, needle):
    cycle_id = _two_findings(srv)
    srv.set_dependencies(dependencies=[DEPENDENCY], recorded_by="claude-test", cycle_id=cycle_id)
    before = _ledger_state(srv, cycle_id)
    out = srv.set_dependencies(dependencies=dependencies, recorded_by="claude-test",
                               cycle_id=cycle_id)
    assert set(out) == {"error"} and needle in out["error"], out
    assert _ledger_state(srv, cycle_id) == before


def test_annotate_findings_sets_clears_and_keeps_one_spot_check(srv):
    cycle_id = _two_findings(srv)
    ack = srv.annotate_findings(annotations={
        "K-1": {"difference": "a vs b", "spot": True}, "K-2": {"same_fix": "same fix as K-1"}},
        by="claude-test", cycle_id=cycle_id)
    assert ack == {"cycle_id": cycle_id, "project": "test", "annotated": 2, "spot": "K-1"}
    cards = srv.export_triage(cycle_id=cycle_id)["cards"]
    assert (cards[0]["diff"], cards[0]["spot"]) == ({"text": "a vs b", "by": "claude-test"}, True)
    assert cards[1]["same_fix"] == "same fix as K-1"
    before = _ledger_state(srv, cycle_id)
    second = srv.annotate_findings(annotations={"K-2": {"spot": True}}, by="claude-test",
                                   cycle_id=cycle_id)
    assert set(second) == {"error"} and "spot check" in second["error"]
    assert _ledger_state(srv, cycle_id) == before
    moved = srv.annotate_findings(annotations={"K-1": {"spot": False, "difference": ""},
                                               "K-2": {"spot": True}},
                                  by="claude-test", cycle_id=cycle_id)
    assert moved["spot"] == "K-2"
    assert "diff" not in srv.export_triage(cycle_id=cycle_id)["cards"][0]


def test_annotate_findings_refuses_markup_in_a_nested_text(srv):
    cycle_id = _two_findings(srv)
    out = srv.annotate_findings(annotations={"K-1": {"exchange": "ok <parameter>"}},
                                by="claude-test", cycle_id=cycle_id)
    assert set(out) == {"error"} and "annotations" in out["error"]


def test_export_blind_leaves_out_every_position_and_author(srv):
    cycle_id = _two_findings(srv)
    srv.suggest_findings(cycle_id=cycle_id, by="Codex", suggestions={"K-1": AGREED})
    srv.verify_finding(finding="K-1", result="reproduced", text="red", verified_by="claude-test",
                       cycle_id=cycle_id)
    blind = srv.export_triage(cycle_id=cycle_id, blind=True)
    assert set(blind) == {"cycle", "cards"}
    assert set(blind["cycle"]) == {"code", "topic", "project", "language", "rubric_version",
                                   "scope", "base_commit"}
    card = blind["cards"][0]
    assert set(card) == {"id", "title", "area", "S", "O", "E", "K", "origin", "type", "fp",
                         "ctx", "opts", "verified"}
    assert card["opts"] == [{"k": "a", "t": "Filter by owner"}, {"k": "b", "t": "Hide the URL"}]
    assert card["verified"] == [{"result": "reproduced", "text": "red", "evidence": None}]
    assert "Codex" not in str(blind) and "claude-test" not in str(blind)
