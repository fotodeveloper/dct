"""Bounds of the core writers of projects, sprints and decisions.

- A project path is stored canonically (os.path.realpath) by EVERY writer. A
  relative path kept as given is re-read against the directory of whichever
  process asks later, so "." would claim every directory on the machine.
- A value longer than its VARCHAR column is refused with a readable ValueError
  and nothing of the call is written (core.limits.ensure_fits; its own unit
  contract is in test_limits.py). Limits are read from the schema here too.
- What dct tells its reader exists: the config reference covers every key dct
  writes, and a refusal does not send the reader to a file dct does not ship.
"""

import os
import re
import tomllib

import pytest
import sqlalchemy as sa
from conftest import REPO_ROOT, run_cli
from test_limits import _assert_clean_refusal

from dct.config import Config, TriageConfig, save_config
from dct.core.decisions import create_decision, update_decision
from dct.core.items import create_item, get_item, update_item
from dct.core.plans.crud import (
    add_plan_section,
    create_plan,
    get_plan_section,
    promote_section_to_sprint,
)
from dct.core.projects import (
    create_project,
    delete_project,
    get_project,
    get_project_by_path,
    set_changelog_path,
    update_project,
)
from dct.core.sprints import create_sprint, ensure_current_sprint, update_sprint
from dct.db import decisions, items, projects, sprints

PROJECT_FIELDS = ["slug", "name", "path"]
SPRINT_FIELDS = ["name", "code"]
DECISION_FIELDS = ["title", "ref_code", "source_file", "source_lines"]


@pytest.fixture
def project(engine):
    return create_project(engine, slug="proj-a", name="Project A", path="/tmp/proj-a")


@pytest.fixture
def dirs(tmp_path):
    """Two unrelated directories; the first one has a subdirectory `src`."""
    here, elsewhere = tmp_path / "checkout-a", tmp_path / "checkout-b"
    (here / "src").mkdir(parents=True)
    elsewhere.mkdir()
    return here, elsewhere


def _rows(engine, table) -> list[dict]:
    """Every row with every column, soft-deleted ones included: equal before
    and after a refused call means the call wrote nothing at all."""
    with engine.connect() as conn:
        return [dict(r._mapping) for r in conn.execute(sa.select(table).order_by(table.c.id))]


def _canonical_path(length: int) -> str:
    """An absolute path of exactly `length` characters that does not exist;
    each component is short enough for any file system (NAME_MAX)."""
    path = "/" + (("d" * 99 + "/") * (length // 100 + 1))[: length - 1]
    path = path[:-1] + "d"  # never ends in a separator
    assert len(path) == length and os.path.realpath(path) == path
    return path


def _value(field: str, length: int) -> str:
    """`length` characters for the column; free text is multibyte, because the
    limit counts characters and not bytes."""
    return _canonical_path(length) if field == "path" else "ż" * length


def _refusal(field: str, limit: int) -> str:
    return rf"{field} too long: {limit + 1} chars, max {limit}\b"


# ── a project path is stored canonically ─────────────────────────────────────


@pytest.mark.parametrize("relative", [".", "./", "src/..", "../checkout-a"])
def test_relative_path_means_the_directory_it_was_given_in(
        engine, project, dirs, monkeypatch, relative):
    here, elsewhere = dirs
    monkeypatch.chdir(here)
    after = update_project(engine, "proj-a", new_path=relative)
    assert after["path"] == os.path.realpath(here)

    monkeypatch.chdir(elsewhere)
    assert get_project_by_path(engine, os.getcwd()) is None
    assert get_project_by_path(engine, str(here / "src"))["slug"] == "proj-a"


def test_work_of_another_directory_never_lands_in_the_project(srv, engine, dirs, monkeypatch):
    """The damage itself: an MCP call without `project` from an unrelated
    directory was filed silently under the project whose path was "."."""
    here, elsewhere = dirs
    monkeypatch.chdir(here)
    update_project(engine, "test", new_path=".")

    monkeypatch.chdir(elsewhere)
    out = srv.create_item("todo", "Work of another directory")
    assert "not a registered project" in out.get("error", ""), out
    assert _rows(engine, items) == []

    monkeypatch.chdir(here / "src")
    assert srv.create_item("todo", "Work of the project")["project"] == "test"


def test_symlinked_path_is_resolved_when_it_is_stored(engine, project, dirs, tmp_path):
    """Pointing the link somewhere else later must not move the project."""
    here, elsewhere = dirs
    link = tmp_path / "current"
    link.symlink_to(here)
    after = update_project(engine, "proj-a", new_path=str(link))
    assert after["path"] == os.path.realpath(here)

    link.unlink()
    link.symlink_to(elsewhere)
    assert get_project_by_path(engine, str(elsewhere)) is None
    assert get_project_by_path(engine, str(here))["slug"] == "proj-a"


@pytest.mark.parametrize("blank", ["", "   ", "\t\n"])
def test_blank_path_is_refused_and_nothing_is_written(engine, project, blank):
    """realpath("") is the current directory, so a blank path must be refused,
    not canonicalized; the valid name of the same call is not written either."""
    before = _rows(engine, projects)
    with pytest.raises(ValueError, match="new_path cannot be empty"):
        update_project(engine, "proj-a", new_name="Renamed", new_path=blank)
    assert _rows(engine, projects) == before


def test_update_without_a_path_keeps_the_stored_one(engine, project, dirs, monkeypatch):
    monkeypatch.chdir(dirs[0])
    after = update_project(engine, "proj-a", new_name="Renamed")
    assert (after["name"], after["path"]) == ("Renamed", project["path"])


def test_cli_rename_path_dot_stores_and_reports_the_directory(
        cli_engine, dirs, monkeypatch, capsys):
    here, _ = dirs
    monkeypatch.chdir(here)
    run_cli(monkeypatch, ["project", "rename", "proj-a", "--path", "."])
    assert get_project(cli_engine, "proj-a")["path"] == os.path.realpath(here)
    assert os.path.realpath(here) in capsys.readouterr().out


def test_cli_rename_blank_path_exits_nonzero(cli_engine, monkeypatch, capsys):
    before = _rows(cli_engine, projects)
    with pytest.raises(SystemExit) as exc:
        run_cli(monkeypatch, ["project", "rename", "proj-a", "--path", ""])
    assert exc.value.code == 1
    assert "path cannot be empty" in capsys.readouterr().err
    assert _rows(cli_engine, projects) == before


# ── projects: column widths ──────────────────────────────────────────────────


@pytest.mark.parametrize("field", PROJECT_FIELDS)
def test_create_project_refuses_an_overlong_value(engine, field):
    limit = projects.c[field].type.length
    given = {"slug": "proj-b", "name": "Project B", field: _value(field, limit + 1)}
    with pytest.raises(ValueError, match=_refusal(field, limit)):
        create_project(engine, **given)
    assert _rows(engine, projects) == []


@pytest.mark.parametrize("field", PROJECT_FIELDS)
def test_create_project_accepts_a_value_at_the_limit(engine, field):
    value = _value(field, projects.c[field].type.length)
    created = create_project(engine, **{"slug": "proj-b", "name": "Project B", field: value})
    assert created[field] == value


@pytest.mark.parametrize("field", ["name", "path"])
def test_restoring_a_deleted_project_refuses_an_overlong_value(engine, project, field):
    """The restore is an UPDATE of the deleted row, a write path of its own."""
    delete_project(engine, "proj-a")
    before = _rows(engine, projects)
    limit = projects.c[field].type.length
    given = {"slug": "proj-a", "name": "Project A", field: _value(field, limit + 1)}
    with pytest.raises(ValueError, match=_refusal(field, limit)):
        create_project(engine, **given)
    assert _rows(engine, projects) == before


@pytest.mark.parametrize("field", PROJECT_FIELDS)
def test_update_project_refuses_an_overlong_value_and_writes_nothing(engine, project, field):
    before = _rows(engine, projects)
    limit = projects.c[field].type.length
    with pytest.raises(ValueError, match=_refusal(field, limit)):
        update_project(engine, "proj-a", new_description="changed",
                       **{f"new_{field}": _value(field, limit + 1)})
    assert _rows(engine, projects) == before


@pytest.mark.parametrize("field", PROJECT_FIELDS)
def test_update_project_accepts_a_value_at_the_limit(engine, project, field):
    value = _value(field, projects.c[field].type.length)
    after = update_project(engine, "proj-a", **{f"new_{field}": value})
    assert (after["id"], after[field]) == (project["id"], value)


@pytest.mark.parametrize("write", [
    lambda e: create_project(e, slug="proj-b", name="Project B", path="short"),
    lambda e: update_project(e, "proj-a", new_path="short"),
], ids=["create", "update"])
def test_the_canonical_path_is_measured_not_the_argument(
        engine, project, tmp_path, monkeypatch, write):
    """A 5-character argument can resolve to a path the column cannot hold."""
    limit = projects.c.path.type.length
    (tmp_path / "short").symlink_to(_canonical_path(limit + 1))
    monkeypatch.chdir(tmp_path)
    before = _rows(engine, projects)
    with pytest.raises(ValueError, match=_refusal("path", limit)):
        write(engine)
    assert _rows(engine, projects) == before


def test_set_changelog_path_refuses_an_overlong_value(engine, project):
    before = _rows(engine, projects)
    limit = projects.c.changelog_path.type.length
    with pytest.raises(ValueError, match=_refusal("changelog_path", limit)):
        set_changelog_path(engine, "proj-a", "x" * (limit + 1))
    assert _rows(engine, projects) == before


def test_set_changelog_path_measures_the_normalized_value(engine, project):
    value = "x" * projects.c.changelog_path.type.length
    assert set_changelog_path(engine, "proj-a", "/" + value)["changelog_path"] == value


# ── sprints: column widths ───────────────────────────────────────────────────


@pytest.mark.parametrize("field", SPRINT_FIELDS)
def test_create_sprint_refuses_an_overlong_value(engine, project, field):
    limit = sprints.c[field].type.length
    with pytest.raises(ValueError, match=_refusal(field, limit)):
        create_sprint(engine, "proj-a", **{"name": "Sprint", field: _value(field, limit + 1)})
    assert _rows(engine, sprints) == []


@pytest.mark.parametrize("field", SPRINT_FIELDS)
def test_update_sprint_refuses_an_overlong_value_and_writes_nothing(engine, project, field):
    sprint = create_sprint(engine, "proj-a", "Sprint", code="s1")
    before = _rows(engine, sprints)
    limit = sprints.c[field].type.length
    with pytest.raises(ValueError, match=_refusal(field, limit)):
        update_sprint(engine, sprint["id"], status="active", goal="changed",
                      **{field: _value(field, limit + 1)})
    assert _rows(engine, sprints) == before


@pytest.mark.parametrize("field", SPRINT_FIELDS)
def test_sprint_writers_accept_a_value_at_the_limit(engine, project, field):
    value = _value(field, sprints.c[field].type.length)
    created = create_sprint(engine, "proj-a", **{"name": "Sprint", field: value})
    assert created[field] == value
    other = create_sprint(engine, "proj-a", "Other")
    update_sprint(engine, created["id"], **{field: "freed"})  # `code` is unique per project
    assert update_sprint(engine, other["id"], **{field: value})[field] == value


def test_ensure_current_sprint_refuses_an_overlong_name(engine, project):
    """The auto-creating writer inserts its own row, past create_sprint."""
    limit = sprints.c.name.type.length
    with pytest.raises(ValueError, match=_refusal("name", limit)):
        ensure_current_sprint(engine, "proj-a", name="x" * (limit + 1))
    assert _rows(engine, sprints) == []


def test_section_heading_too_long_for_a_sprint_name_is_refused(engine, project):
    """A heading is unbounded text and the default sprint name, so an overlong
    name arrives without anybody typing one; an explicit name is the way out."""
    limit = sprints.c.name.type.length
    plan = create_plan(engine, "proj-a", slug="p", title="P", kind="plan")
    section = add_plan_section(engine, plan["id"], "h" * (limit + 1), depth=2)

    with pytest.raises(ValueError, match=_refusal("name", limit)):
        promote_section_to_sprint(engine, section["id"], code="s1")
    assert _rows(engine, sprints) == []
    assert get_plan_section(engine, section["id"])["sprint_id"] is None

    sprint = promote_section_to_sprint(engine, section["id"], code="s1", name="Short")
    assert get_plan_section(engine, section["id"])["sprint_id"] == sprint["id"]


# ── decisions: column widths ─────────────────────────────────────────────────


@pytest.mark.parametrize("field", [*DECISION_FIELDS, "ulid"])
def test_create_decision_refuses_an_overlong_value(engine, project, field):
    limit = decisions.c[field].type.length
    given = {"kind": "adr", "title": "Decision", field: _value(field, limit + 1)}
    with pytest.raises(ValueError, match=_refusal(field, limit)):
        create_decision(engine, "proj-a", **given)
    assert _rows(engine, decisions) == []


@pytest.mark.parametrize("field", DECISION_FIELDS)
def test_update_decision_refuses_an_overlong_value_and_writes_nothing(engine, project, field):
    decision = create_decision(engine, "proj-a", "adr", "Decision")
    before = _rows(engine, decisions)
    limit = decisions.c[field].type.length
    with pytest.raises(ValueError, match=_refusal(field, limit)):
        update_decision(engine, decision["id"], status="accepted", context="changed",
                        **{field: _value(field, limit + 1)})
    assert _rows(engine, decisions) == before


@pytest.mark.parametrize("field", DECISION_FIELDS)
def test_decision_writers_accept_a_value_at_the_limit(engine, project, field):
    value = _value(field, decisions.c[field].type.length)
    created = create_decision(engine, "proj-a", **{"kind": "adr", "title": "Decision", field: value})
    assert created[field] == value
    other = create_decision(engine, "proj-a", "adr", "Other")
    update_decision(engine, created["id"], **{field: "freed"})  # `ref_code` is unique per project
    assert update_decision(engine, other["id"], **{field: value})[field] == value


def test_padding_that_is_stripped_does_not_count(engine, project):
    """These writers store the stripped value, so that is what has to fit."""
    name = "n" * sprints.c.name.type.length
    title = "t" * decisions.c.title.type.length
    sprint = create_sprint(engine, "proj-a", f"  {name}  ")
    assert sprint["name"] == name
    assert update_sprint(engine, sprint["id"], name=f"\t{name}\n")["name"] == name
    assert create_decision(engine, "proj-a", "adr", f"  {title}  ")["title"] == title


# ── the same refusals through MCP: readable, no driver text ──────────────────


@pytest.mark.parametrize("field", SPRINT_FIELDS)
def test_mcp_sprint_tools_answer_with_a_clean_refusal(srv, engine, field):
    sprint = create_sprint(engine, "test", "Sprint", code="s1")
    before = _rows(engine, sprints)
    limit = sprints.c[field].type.length
    given = {field: "x" * (limit + 1)}
    _assert_clean_refusal(
        srv.create_sprint(**{"name": "Second", "project": "test", **given}), field, limit)
    _assert_clean_refusal(srv.update_sprint(sprint["id"], **given), field, limit)
    assert _rows(engine, sprints) == before


@pytest.mark.parametrize("field", ["title", "ref_code"])
def test_mcp_decision_tools_answer_with_a_clean_refusal(srv, engine, field):
    decision = create_decision(engine, "test", "adr", "Decision")
    before = _rows(engine, decisions)
    limit = decisions.c[field].type.length
    given = {field: "x" * (limit + 1)}
    _assert_clean_refusal(
        srv.create_decision(**{"kind": "adr", "title": "Second", "project": "test", **given}),
        field, limit)
    _assert_clean_refusal(srv.update_decision(decision["id"], **given), field, limit)
    assert _rows(engine, decisions) == before


# ── what dct points its reader at exists ─────────────────────────────────────


def _key_paths(table: dict, prefix: tuple = ()) -> set[tuple]:
    paths: set[tuple] = set()
    for key, value in table.items():
        here = (*prefix, key)
        paths |= _key_paths(value, here) if isinstance(value, dict) else {here}
    return paths


def test_config_reference_covers_every_key_dct_writes(tmp_path):
    """docs/architecture.md calls its dct.toml block the full reference: every
    key save_config can write appears in it, and the block is valid TOML."""
    path = tmp_path / "dct.toml"
    save_config(Config(database_url="sqlite:///x.db",
                       triage=TriageConfig(template="/path/to/page.html", language="en")), path)
    written = _key_paths(tomllib.loads(path.read_text(encoding="utf-8")))

    with open(os.path.join(REPO_ROOT, "docs", "architecture.md"), encoding="utf-8") as fh:
        section = fh.read().split("### The dct config file", 1)[1]
    block = re.search(r"^```toml\n(.*?)^```$", section, re.DOTALL | re.MULTILINE)
    assert block is not None, "the config reference has no toml block"
    documented = _key_paths(tomllib.loads(block.group(1)))

    assert sorted(".".join(p) for p in written - documented) == []


def test_in_current_sprint_refusal_names_the_replacements_and_no_document(engine, project):
    """An installed package carries no docs/, so the message has to be enough
    on its own; the refused call writes none of its other fields."""
    item = create_item(engine, "proj-a", "todo", "T")
    with pytest.raises(ValueError) as exc:
        update_item(engine, item["id"], in_current_sprint=True, priority="P1")
    message = str(exc.value)
    assert "assign_item_to_sprint" in message and "remove_item_from_sprint" in message
    assert re.findall(r"[\w./-]+\.md\b", message) == []
    assert get_item(engine, item["id"])["priority"] == "P2"


@pytest.mark.parametrize("legacy", [".", "", "subdir", "../checkout-b"])
def test_detection_skips_legacy_relative_paths_without_rewriting_them(engine, tmp_path, monkeypatch, legacy):
    monkeypatch.chdir(tmp_path)
    create_project(engine, "legacy", "Legacy")
    with engine.begin() as conn:
        conn.execute(projects.update().where(projects.c.slug == "legacy").values(path=legacy))
    target = os.path.realpath(legacy)
    assert get_project_by_path(engine, target) is None
    assert get_project(engine, "legacy")["path"] == legacy
    create_project(engine, "current", "Current", path=target)
    assert get_project_by_path(engine, target)["slug"] == "current"
