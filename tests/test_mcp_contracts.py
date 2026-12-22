"""Contracts every MCP client relies on across tools: output formats, the error
payload, the tool-call markup guard, configured defaults and read-only promises.

The per-tool suites (test_server_*.py) cover one tool family each; this module
covers the rules the server instructions and docs/mcp-tools.md state for ALL
tools, so a tool that drifts from a shared rule fails here. Where a rule spans a
set of tools, the set is compared with the registry: a new list tool cannot skip
the sweep.
"""

import asyncio
import json
import re
import sqlite3
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest
from conftest import REPO_ROOT
from test_readonly_engine import _rollback_journal_db, _state
from test_server_protocol import _call

from dct import cli, install_stats, paths
from dct.core.changelog import add_entry
from dct.core.plans import classify, ingest
from dct.db import UPGRADE_COMMAND
from dct.mcp import server


def _tools() -> dict:
    return {tool.name: tool for tool in asyncio.run(server.mcp.list_tools())}


def _parameters(tool) -> set[str]:
    return set((tool.input_schema or {}).get("properties", {}))


def _description(name: str) -> str:
    return " ".join(_tools()[name].description.split())


# ── Output formats of the list tools ──────────────────────────────────────────

TITLE = "Alpha | Beta"  # the pipe must not add a cell to a markdown row

# Documented columns of the plan / sprint / decision lists.
DOCUMENTED_COLS = {
    "list_plans": ["id", "ulid", "kind", "status", "slug", "title"],
    "list_plan_sections": ["id", "ulid", "depth", "status", "section_type", "sort_order",
                           "heading"],
    "list_sprints": ["id", "code", "kind", "status", "started_at", "ended_at", "name"],
    "list_items_in_sprint": ["id", "item_type", "priority", "status", "short_title", "title"],
    "list_decisions": ["id", "kind", "status", "ref_code", "created_at", "title"],
}
FORMAT_LISTS = ("list_projects", "list_items", "list_tags", "list_checkpoints",
                "list_changelog", "list_handoffs", *DOCUMENTED_COLS)
PROJECT_LISTS = ("list_items", "list_changelog", "list_handoffs", "list_plans",
                 "list_sprints", "list_decisions", "list_findings")
# Tabular triage reads: {cols, rows} only, by design.
TRIAGE_READS = ("list_findings", "finding_history", "reviewer_precision")


@pytest.fixture
def one_of_each(srv):
    """One row for every list tool; returns the arguments that select it."""
    item = srv.create_item("todo", TITLE, project="test", tags=["oss"])["id"]
    srv.add_checkpoint(item, TITLE)
    add_entry(srv._get_engine(), "test", "added", TITLE)
    srv.create_handoff(TITLE, "tester", project="test")
    plan = srv.create_plan("plan-1", TITLE, "plan", project="test")["id"]
    srv.add_plan_section(plan, TITLE, depth=2)
    sprint = srv.create_sprint(TITLE, project="test", status="active")["id"]
    srv.assign_item_to_sprint(item, sprint)
    srv.create_decision("adr", TITLE, project="test")
    project = {"project": "test"}
    return {
        "list_projects": {}, "list_tags": {}, "list_items": project,
        "list_checkpoints": {"item_id": item}, "list_changelog": project,
        "list_handoffs": project, "list_plans": project,
        "list_plan_sections": {"plan_id": plan}, "list_sprints": project,
        "list_items_in_sprint": {"sprint_id": sprint}, "list_decisions": project,
    }


def _cells(line: str) -> list[str]:
    """Cells of one markdown table line; an escaped pipe is content."""
    return [cell.strip() for cell in re.split(r"(?<!\\)\|", line)[1:-1]]


def test_the_sweeps_below_cover_every_registered_list_tool():
    lists = {name: _parameters(tool) for name, tool in _tools().items()
             if name.startswith("list_")}
    assert {name for name, params in lists.items() if "format" in params} == set(FORMAT_LISTS)
    assert {name for name, params in lists.items() if "project" in params} == set(PROJECT_LISTS)


@pytest.mark.parametrize("name", FORMAT_LISTS)
def test_markdown_renders_the_structured_table(srv, one_of_each, name):
    tool, args = getattr(srv, name), one_of_each[name]
    table = tool(**args)
    text = tool(**args, format="markdown")

    assert isinstance(text, str), f"{name} ignored format='markdown': {text!r}"
    header, _separator, *body = text.split("\n")
    assert _cells(header) == table["cols"]
    assert len(body) == len(table["rows"]) == 1
    cells, row = _cells(body[0]), table["rows"][0]
    assert len(cells) == len(table["cols"])
    assert cells[0] == str(row[0])
    assert cells[-1] == ("" if row[-1] is None else str(row[-1]).replace("|", "\\|"))


@pytest.mark.parametrize("name, args", [
    ("list_plans", {"project": "test"}),
    ("list_plan_sections", {"plan_id": 1}),
    ("list_sprints", {"project": "test"}),
    ("list_items_in_sprint", {"sprint_id": 1}),
    ("list_decisions", {"project": "test"}),
])
def test_markdown_of_an_empty_list_is_still_a_table(srv, name, args):
    text = getattr(srv, name)(**args, format="markdown")
    assert isinstance(text, str), f"{name} ignored format='markdown': {text!r}"
    assert _cells(text.split("\n")[0]) == DOCUMENTED_COLS[name]
    assert text.endswith("_(empty)_")


@pytest.mark.parametrize("name", DOCUMENTED_COLS)
def test_structured_and_dict_formats_keep_their_documented_shape(srv, one_of_each, name):
    tool, args = getattr(srv, name), one_of_each[name]
    table = tool(**args)
    assert set(table) == {"cols", "rows"}
    assert table["cols"] == DOCUMENTED_COLS[name]

    records = tool(**args, format="dict")
    assert isinstance(records, list) and len(records) == len(table["rows"]) == 1
    # Full records: every column of the table and more.
    assert set(records[0]) > set(table["cols"])
    assert records[0]["id"] == table["rows"][0][0]


def test_formats_survive_the_wire(srv, one_of_each):
    """Markdown arrives as plain text, never JSON-quoted; the timestamps of the
    structured view arrive as ISO 8601."""
    text = _call(srv, "list_sprints", {"project": "test", "format": "markdown"}).content[0].text
    table = json.loads(_call(srv, "list_sprints", {"project": "test"}).content[0].text)
    sprint = dict(zip(table["cols"], table["rows"][0], strict=True))
    assert datetime.fromisoformat(sprint["started_at"]) and sprint["ended_at"] is None
    assert text.startswith("| id | code |")


@pytest.mark.parametrize("name, core, column", [
    ("list_sprints", "dct.core.sprints.list_sprints", "started_at"),
    ("list_decisions", "dct.core.decisions.list_decisions", "created_at"),
])
def test_a_zoned_timestamp_reads_the_same_in_both_structured_views(
        srv, monkeypatch, name, core, column):
    """PostgreSQL can return zoned timestamps, which SQLite never does. A client
    that compares the two views must not see one instant spelled two ways."""
    row = dict.fromkeys(DOCUMENTED_COLS[name])
    row[column] = datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC)
    monkeypatch.setattr(core, lambda *args, **kwargs: [row])

    def wire(**arguments):
        return json.loads(_call(srv, name, {"project": "test", **arguments}).content[0].text)

    table, record = wire(), wire(format="dict")
    # The SDK may send a list as one text block or as one block per record.
    record = record[0] if isinstance(record, list) else record
    cell = table["rows"][0][table["cols"].index(column)]
    assert cell == record[column]
    assert datetime.fromisoformat(cell) == row[column]


@pytest.mark.parametrize("surface, promised", [
    ("instructions", ("list_findings",)),  # the only `list_*` name without `format`
    ("reference", TRIAGE_READS),
])
def test_reads_without_format_are_named_where_the_format_rule_is_stated(surface, promised):
    tools = _tools()
    assert all("format" not in _parameters(tools[name]) for name in TRIAGE_READS)
    if surface == "instructions":
        rule = server._INSTRUCTIONS.split("RESPONSE FORMAT:", 1)[1]
        rule = rule.split("PROJECT RESOLUTION", 1)[0]
    else:
        rule = Path(REPO_ROOT, "docs", "mcp-tools.md").read_text(encoding="utf-8")
        rule = rule.split("**Response shapes**", 1)[1].split("\n---\n", 1)[0]
    assert [name for name in promised if name not in rule] == []


# ── Failures come back as {"error": ...} ──────────────────────────────────────


@pytest.mark.parametrize("name", PROJECT_LISTS)
def test_unknown_project_is_an_error_payload(srv, name):
    out = getattr(srv, name)(project="nope")
    assert set(out) == {"error"} and "nope" in out["error"]


@pytest.mark.parametrize("slug", ["nope", " ", "TEST"])
@pytest.mark.parametrize("name", ["list_sprints", "list_decisions"])
def test_unresolved_slug_is_a_normal_result_on_the_wire(srv, name, slug):
    """A mistyped slug is dct's payload, not a protocol error; slugs match
    exactly, so another case or a blank one does not resolve either."""
    result = _call(srv, name, {"project": slug})
    assert result.is_error is False, result.content
    assert set(json.loads(result.content[0].text)) == {"error"}


@pytest.mark.parametrize("name, core", [
    ("list_sprints", "dct.core.sprints.list_sprints"),
    ("list_decisions", "dct.core.decisions.list_decisions"),
])
def test_unexpected_core_failures_use_the_error_contract(srv, monkeypatch, name, core):
    def broken(*args, **kwargs):
        raise RuntimeError("internal detail")

    monkeypatch.setattr(core, broken)
    result = getattr(srv, name)(project="test")
    assert set(result) == {"error"} and name in result["error"]
    assert "internal detail" not in result["error"]


@pytest.mark.parametrize("name, args", [
    ("list_projects", {}), ("list_sprints", {}), ("list_decisions", {}),
    ("get_plan", {"plan_id": 1}), ("list_plan_sections", {"plan_id": 1}),
    ("list_items_in_sprint", {"sprint_id": 1}),
    ("remove_item_from_sprint", {"item_id": 1, "sprint_id": 1}),
])
def test_database_failure_never_exposes_sql_or_parameters_on_the_wire(
        srv, monkeypatch, caplog, name, args):
    from sqlalchemy.exc import OperationalError

    def unavailable():
        raise OperationalError("SELECT secret_column", ("private-parameter",), OSError("internal-host"))

    monkeypatch.setattr(srv, "_get_engine", unavailable)
    response = _call(srv, name, args)
    assert not response.is_error
    payload = json.loads(response.content[0].text)
    assert set(payload) == {"error"} and name in payload["error"]
    assert "OperationalError" in caplog.text
    for secret in ("secret_column", "private-parameter", "internal-host"):
        assert secret not in str(payload) and secret not in caplog.text


@pytest.mark.parametrize("name", ["list_sprints", "list_decisions"])
def test_failed_project_resolution_also_uses_the_error_contract(srv, monkeypatch, name):
    def unavailable(*args, **kwargs):
        raise OSError("hidden project details")

    monkeypatch.setattr(srv, "_resolve_project", unavailable)
    result = getattr(srv, name)()
    assert set(result) == {"error"} and "hidden project details" not in result["error"]


def test_server_discloses_write_limits_and_extra_precision_table():
    from dct.db import decisions, sprints

    for entity, table, fields in [
        ("sprint", sprints, ["name", "code"]),
        ("decision", decisions, ["title", "ref_code"]),
    ]:
        for verb in ["create", "update"]:
            desc = _description(f"{verb}_{entity}")
            for field in fields:
                assert str(table.c[field].type.length) in desc
    assert "unanswered" in server._INSTRUCTIONS.split("RESPONSE FORMAT:")[1].split("PROJECT RESOLUTION")[0]


def test_an_unregistered_cwd_still_lists_all_projects(srv, tmp_path, monkeypatch):
    """No project given and none detected is a valid read, not a refusal."""
    srv.create_sprint("Sprint", project="test")
    srv.create_decision("adr", "Decision", project="test")
    monkeypatch.chdir(tmp_path)
    assert len(srv.list_sprints()["rows"]) == 1
    assert len(srv.list_decisions()["rows"]) == 1


# ── Tool-call markup guard on the write tools ─────────────────────────────────

MARKUP = "Ready</parameter>"  # short enough for every length-limited column
VALID_CALLS = {
    "add_checkpoint": {"item_id": 1, "text": "Step"},
    "create_sprint": {"name": "Sprint", "project": "test"},
    "create_plan": {"slug": "plan-1", "title": "Plan", "kind": "plan", "project": "test"},
    "create_handoff": {"prompt": "Next", "created_by": "tester", "project": "test"},
}


@pytest.mark.parametrize("name, field", [
    ("add_checkpoint", "text"), ("add_checkpoint", "kind"),
    ("create_sprint", "name"), ("create_sprint", "code"), ("create_sprint", "goal"),
    ("create_plan", "slug"), ("create_plan", "title"), ("create_plan", "source_file"),
    ("create_handoff", "prompt"), ("create_handoff", "context_summary"),
    ("create_handoff", "created_by"), ("create_handoff", "scope"),
])
def test_markup_in_a_stored_text_field_is_refused_before_the_database(monkeypatch, name, field):
    """Every field stored as given is guarded; fields checked against a fixed
    list of values refuse markup on their own."""
    monkeypatch.setattr(server, "_get_engine",
                        lambda: pytest.fail(f"{name} opened the database with a mangled {field}"))
    out = getattr(server, name)(**{**VALID_CALLS[name], field: MARKUP})
    assert set(out) == {"error"}
    assert "Malformed MCP tool call" in out["error"] and f"field '{field}'" in out["error"]


def test_a_mangled_write_leaves_no_row(srv):
    item = srv.create_item("todo", "Host", project="test")["id"]
    srv.add_checkpoint(item, MARKUP)
    srv.create_sprint(MARKUP, project="test")
    srv.create_plan("plan-1", MARKUP, "plan", project="test")
    srv.create_handoff("Next", MARKUP, project="test")
    stored = {
        "checkpoints": srv.list_checkpoints(item)["rows"],
        "sprints": srv.list_sprints(project="test")["rows"],
        "plans": srv.list_plans(project="test")["rows"],
        "handoffs": srv.list_handoffs(project="test")["rows"],
    }
    assert stored == {"checkpoints": [], "sprints": [], "plans": [], "handoffs": []}


def test_ordinary_prose_about_parameters_and_html_is_stored_verbatim(srv):
    text = "Invoke it with one <p>parameter</p> name"
    item = srv.create_item("todo", "Host", project="test")["id"]
    srv.add_checkpoint(item, text)
    srv.create_sprint(text, project="test", goal=text)
    srv.create_plan("plan-1", text, "plan", project="test")
    handoff = srv.create_handoff(text, text, project="test", scope=text)["id"]

    assert srv.list_checkpoints(item, format="dict")[0]["text"] == text
    sprint, = srv.list_sprints(project="test", format="dict")
    assert (sprint["name"], sprint["goal"]) == (text, text)
    assert srv.list_plans(project="test", format="dict")[0]["title"] == text
    saved = srv.get_handoff(handoff)
    assert (saved["prompt"], saved["created_by"], saved["scope"]) == (text, text, text)


# ── [plans].auto_resolve_uncertain through the plan tools ─────────────────────


@pytest.fixture
def classifier(monkeypatch, tmp_path):
    """A user who configured an external classifier: `configure(default)` writes
    dct.toml, `calls` records each command that would have been started."""
    calls = []

    def run(argv, **kwargs):
        calls.append(argv)
        return SimpleNamespace(returncode=0, stdout="reference")

    def configure(default: bool) -> None:
        config.write_text(
            f"[plans]\nauto_resolve_uncertain = {str(default).lower()}\n\n"
            '[classification]\nprovider = "command"\ncommand = ["example-classifier"]\n',
            encoding="utf-8")

    config = tmp_path / "dct.toml"
    monkeypatch.setenv("DCT_CONFIG_PATH", str(config))
    monkeypatch.setattr(classify.shutil, "which", lambda command, *args, **kwargs: command)
    monkeypatch.setattr(classify.subprocess, "run", run)
    return SimpleNamespace(calls=calls, configure=configure)


@pytest.fixture
def uncertain_plan(tmp_path):
    """One heading the parser rules know, one they do not."""
    path = tmp_path / "plan.md"
    path.write_text("# 1. Plan\n\n## Unfamiliar topic\n", encoding="utf-8")
    return path


@pytest.mark.parametrize("default, arguments, consulted", [
    (False, {}, False),
    (True, {}, True),
    (False, {"auto_resolve_uncertain": None}, False),
    (True, {"auto_resolve_uncertain": None}, True),
    (False, {"auto_resolve_uncertain": True}, True),
    (True, {"auto_resolve_uncertain": False}, False),
])
def test_configuration_decides_unless_the_caller_does(
        srv, classifier, uncertain_plan, default, arguments, consulted):
    classifier.configure(default)

    view = srv.preview_plan_file(str(uncertain_plan), "test", **arguments)
    assert "error" not in view, view
    assert view["auto_resolve_uncertain"] is consulted
    assert view["provider"] == ("command" if consulted else "disabled")
    assert classifier.calls == []  # a preview never starts the command

    ack = srv.ingest_plan_file(str(uncertain_plan), "test",
                               preview_digest=view["preview_digest"], **arguments)
    assert "error" not in ack, ack
    assert len(classifier.calls) == int(consulted)
    assert (ack["uncertain_resolved"], ack["uncertain_remaining"]) == (
        (1, 0) if consulted else (0, 1))


@pytest.mark.parametrize("arguments", [{}, {"auto_resolve_uncertain": None}],
                         ids=["omitted", "null"])
def test_omitted_and_null_reach_the_configuration_over_the_wire(
        srv, classifier, uncertain_plan, arguments):
    classifier.configure(False)
    args = {"file_path": str(uncertain_plan), "project": "test", **arguments}

    preview = _call(srv, "preview_plan_file", args)
    assert preview.is_error is False, preview.content
    assert json.loads(preview.content[0].text)["provider"] == "disabled"

    imported = _call(srv, "ingest_plan_file", args)
    assert imported.is_error is False, imported.content
    assert json.loads(imported.content[0].text)["uncertain_remaining"] == 1
    assert classifier.calls == []


def test_core_preview_and_import_share_the_configured_default(
        engine, seed_project, classifier, uncertain_plan):
    """Without the argument both must follow the same policy, or an approved
    preview could never be imported."""
    classifier.configure(False)
    view = ingest.preview_file(engine, uncertain_plan, "test")
    assert view["provider"] == "disabled"
    report = ingest.ingest_file(engine, uncertain_plan, "test",
                                preview_digest=view["preview_digest"])
    assert report["uncertain_remaining"] == 1 and classifier.calls == []


# ── Read-only promises ────────────────────────────────────────────────────────


@pytest.fixture
def file_db(monkeypatch, tmp_path):
    """A file-backed ledger path the server opens itself, with empty caches."""
    db = tmp_path / "ledger.db"
    monkeypatch.setenv("DCT_DATABASE_URL", paths.sqlite_url(db))
    monkeypatch.setattr(server, "_engine", None)
    monkeypatch.setattr(server, "_readonly_engine", None)
    yield db
    for cached in (server._engine, server._readonly_engine):
        if cached is not None:
            cached.dispose()


def _hinted_tools() -> set[str]:
    wire = {name: tool.model_dump(by_alias=True, exclude_none=True)
            for name, tool in _tools().items()}
    return {name for name, tool in wire.items()
            if tool.get("annotations", {}).get("readOnlyHint") is True}


def test_only_the_reads_on_the_readonly_engine_carry_the_hint():
    assert _hinted_tools() == {"get_context_snapshot", "preview_plan_file"}


def test_the_reference_names_every_tool_with_the_readonly_hint():
    text = Path(REPO_ROOT, "docs", "mcp-tools.md").read_text(encoding="utf-8")
    stated = "\n".join(line for line in text.splitlines() if "readOnlyHint" in line)
    assert {name for name in _hinted_tools() if name not in stated} == set()


def test_plan_preview_refuses_an_unready_database_without_bootstrap(file_db, tmp_path, monkeypatch):
    plan = tmp_path / "plan.md"
    plan.write_text("# Plan\n", encoding="utf-8")
    monkeypatch.setattr(server, "_get_engine", lambda: pytest.fail("preview opened the writer"))

    absent = tmp_path / "absent" / "missing.db"
    monkeypatch.setenv("DCT_DATABASE_URL", paths.sqlite_url(absent))
    assert UPGRADE_COMMAND in server.preview_plan_file(str(plan), "proj-a")["error"]
    assert not absent.parent.exists()

    monkeypatch.setenv("DCT_DATABASE_URL", paths.sqlite_url(file_db))
    _rollback_journal_db(file_db)
    with closing(sqlite3.connect(file_db)) as conn, conn:
        conn.execute("ALTER TABLE releases DROP COLUMN proof")
    before = _state(file_db)
    assert UPGRADE_COMMAND in server.preview_plan_file(str(plan), "proj-a")["error"]
    assert _state(file_db) == before


@pytest.mark.parametrize("consent", [True, False], ids=["statistics-on", "statistics-off"])
def test_a_measured_read_changes_only_the_statistics_store(file_db, tmp_path, monkeypatch, consent):
    """The read-only promise is about the ledger. The usage measurement around a
    successful call writes its own store, and only after consent."""
    from dct.integrations.install_measurement import installation_middleware

    store = tmp_path / "stats"
    monkeypatch.setenv("DCT_STATS_DIR", str(store))
    monkeypatch.setenv("DCT_ACTOR_CLIENT", "codex")
    monkeypatch.setattr(install_stats, "_launch_sender", lambda *args: None)
    if consent:
        install_stats.begin(["codex"], "https://collect.example/attempts")
    _rollback_journal_db(file_db)
    before = _state(file_db)

    async def read():
        async def handler(ctx):
            view = server.get_context_snapshot(project="proj-a")
            return {"content": [{"type": "text", "text": json.dumps(view, default=str)}]}

        call = SimpleNamespace(method="tools/call", params={"name": "get_context_snapshot"})
        return await installation_middleware()(call, handler)

    view = json.loads(asyncio.run(read())["content"][0]["text"])
    assert view["project"] == "proj-a"
    assert _state(file_db) == before
    days = [row["codex_days"] for row in install_stats.rows() if "report" in row]
    assert days == ([1] if consent else [])
    assert store.exists() is consent


# ── Descriptions the calling model acts on ────────────────────────────────────


def test_clear_sprint_removes_open_members_and_refuses_to_guess(srv):
    sprint = srv.create_sprint("One", project="test", status="active")["id"]
    still_open = srv.create_item("todo", "Open", project="test")["id"]
    finished = srv.create_item("todo", "Finished", project="test")["id"]
    for item in (still_open, finished):
        srv.assign_item_to_sprint(item, sprint)
    srv.resolve_item(finished)

    def members():
        return {row[0] for row in srv.list_items_in_sprint(sprint)["rows"]}

    assert srv.clear_sprint(project="test") == {"project": "test", "cleared": 1}
    assert members() == {finished}
    assert [row["status"] for row in srv.list_sprints(project="test", format="dict")] == ["active"]

    srv.assign_item_to_sprint(still_open, sprint)
    srv.create_sprint("Two", project="test", status="active")
    assert set(srv.clear_sprint(project="test")) == {"error"}
    assert members() == {still_open, finished}


def test_clear_sprint_description_states_what_stays_and_when_it_refuses():
    text = _description("clear_sprint")
    assert "every member" not in text
    assert "terminal members stay" in text
    assert "several sprints are active" in text


def test_list_projects_description_points_at_a_command_that_exists():
    text = _description("list_projects")
    assert "get_project_by_path" not in text  # a Python helper, never a command
    assert "dct project detect" in text
    assert cli.build_parser().parse_args(["project", "detect"]).command == "project"


def test_accept_suggestions_description_is_in_english():
    """The model reads the condition for this irreversible call in the language
    of the rest of the description, whatever language the owner writes in."""
    text = _description("accept_suggestions")
    assert "przyjmij" not in text
    assert "Call ONLY when the owner" in text
