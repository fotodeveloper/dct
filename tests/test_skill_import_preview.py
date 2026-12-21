import os
import stat
from pathlib import Path

import pytest

from dct.core.plans import ingest
from dct.skill_render import render_all


def test_plan_preview_precedes_approval_and_excludes_item_mappings():
    outputs = render_all(Path(__file__).resolve().parents[1])
    for path in ("dct/skills/dct-import/SKILL.md", "dct/assets/codex-dct-import.md", "docs/assistant-fallbacks.md"):
        text = outputs[path].split("dct-import — Import Existing Tracking Data", 1)[1]
        preview = text.split("Step 3:", 1)[1].split("Step 4:", 1)[0]
        assert "preview_plan_file" in preview
        assert "_prevalidate_anchors" not in preview
        approval = text.split("Step 4:", 1)[1].split("Step 5:", 1)[0]
        assert "ingest_plan_file" in approval
        assert "Edit in my own editor" in approval and "do not edit" in approval
        assert "15 displayed lines" in approval and "75 displayed lines" in approval
        assert "private local file" in approval and "preview_digest" in approval
        assert "preview_digest" in text.split("Step 5:", 1)[1]
        assert "plan-as-parent" not in text.split("Stale-file skip list", 1)[0]


def test_preview_matches_first_import_and_rescan(srv, tmp_path, monkeypatch):
    folder = tmp_path / "specs" / "repo"
    folder.mkdir(parents=True)
    monkeypatch.chdir(folder)
    path = folder / "roadmap.md"
    original = "- [ ] orphan\n# Project\n## Phase 1\n- [x] ship\n"
    path.write_text(original)
    with monkeypatch.context() as guard:
        guard.setattr(srv, "_get_engine", lambda: pytest.fail("preview opened writer"))
        guard.setattr(ingest, "new_ulid", lambda: pytest.fail("preview generated an anchor"))
        guard.setattr(ingest, "infer", lambda *a: pytest.fail("preview invoked a provider"))
        view = srv.preview_plan_file("roadmap.md", "test")
        assert view == srv.preview_plan_file(str(path), "test")
    assert path.read_text() == original
    assert srv.list_plans("test")["rows"] == []
    assert view["kind"] == "spec"
    assert view["file_path"] == str(path.resolve())
    assert [cp["action"] for cp in view["checkpoints"]] == ["skip", "create"]
    assert view["checkpoints"][1]["status"] == "done"
    ack = srv.ingest_plan_file("roadmap.md", "test", preview_digest=view["preview_digest"])
    assert ack["is_first_import"] and ack["ulids_injected"]
    assert ack["sections_created"] == len(view["sections"]) == 2
    assert ack["checkpoints_created"] == 1
    assert srv.get_plan(ack["plan_id"])["kind"] == view["kind"]
    path.write_text(path.read_text().replace("Phase 1", "Phase 2").replace("ship", "edited") + "- [x] new\n")
    again = srv.preview_plan_file(str(path), "test", False)
    assert again["sections"][1]["action"] == "update"
    assert again["checkpoints"][1]["text"] == "ship"
    assert again["checkpoints"][-1]["status"] == "pending"
    updated = srv.ingest_plan_file(str(path), "test", False, preview_digest=again["preview_digest"])
    assert updated["sections_updated"] == updated["checkpoints_created"] == 1
    assert srv.get_plan(ack["plan_id"])["progress"]["done"] == 1


def test_changed_file_policy_or_plan_refuses_before_write(srv, tmp_path):
    p = tmp_path / "input.md"
    p.write_text("# First\n")
    view = srv.preview_plan_file(str(p), "test", False)
    assert "error" in srv.ingest_plan_file(str(p), "test", True, preview_digest=view["preview_digest"])
    p.write_text("# Edited\n")
    assert "error" in srv.ingest_plan_file(str(p), "test", False, preview_digest=view["preview_digest"])
    assert p.read_text() == "# Edited\n"
    assert srv.list_plans("test")["rows"] == []
    original = srv.ingest_plan_file(str(p), "test", False)
    p.write_text(p.read_text() + "## Added\n")
    before = p.read_bytes()
    view = srv.preview_plan_file(str(p), "test", False)
    section = srv.get_plan(original["plan_id"])["sections"][0]
    srv.set_plan_section_type(section["id"], "task", "test")
    refused = srv.ingest_plan_file(str(p), "test", False, preview_digest=view["preview_digest"])
    assert "error" in refused
    assert p.read_bytes() == before
    assert len(srv.get_plan(original["plan_id"])["sections"]) == 1


def test_changed_classifier_fails_before_side_effects(srv, monkeypatch, tmp_path):
    from dct.config import load_config

    config = load_config()
    config.classification.provider = "command"
    config.classification.command = ["example-classifier", "private-argument"]
    monkeypatch.setattr(ingest, "load_config", lambda: config)
    monkeypatch.setattr(ingest, "infer", lambda *args: pytest.fail("No classification before approval"))
    path = tmp_path / "input.md"
    path.write_text("# Unclassified\n")
    view = srv.preview_plan_file(str(path), "test")
    assert view["provider"] == "command"
    assert "private-argument" not in str(view)
    config.classification.command = ["another-classifier"]
    assert "error" in srv.ingest_plan_file(str(path), "test", preview_digest=view["preview_digest"])
    assert path.read_text() == "# Unclassified\n"
    assert srv.list_plans("test")["rows"] == []


@pytest.mark.slow
def test_preview_over_stdio_uses_server_database_and_refuses_missing_schema(tmp_path, monkeypatch):
    import asyncio
    import json
    import os
    import sys

    from mcp.client.session import ClientSession
    from mcp.client.stdio import StdioServerParameters, stdio_client

    from dct import paths
    from dct.core.engine import bootstrap_engine
    from dct.core.projects import create_project

    path = tmp_path / "new-plan.md"
    path.write_text("# Test\n- [x] first\n")
    database = tmp_path / "server.sqlite"
    url = paths.sqlite_url(database)
    monkeypatch.setenv("DCT_DATABASE_URL", url)
    engine = bootstrap_engine()
    create_project(engine, "server", "Server", str(tmp_path))
    engine.dispose()
    shell_db = tmp_path / "unused-shell.sqlite"
    monkeypatch.setenv("DCT_DATABASE_URL", paths.sqlite_url(shell_db))
    root = Path(__file__).resolve().parents[1]

    async def exercise(database_url, missing=False):
        params = StdioServerParameters(command=sys.executable, args=["-m", "dct.cli", "server"],
                                       cwd=tmp_path, env={**os.environ, "PYTHONPATH": str(root),
                                                         "DCT_DATABASE_URL": database_url})
        async with stdio_client(params) as streams, ClientSession(*streams) as session:
            await session.initialize()
            args = {"file_path": path.name, "auto_resolve_uncertain": False}
            result = await session.call_tool("preview_plan_file", args)
            view = json.loads(result.content[0].text)
            if missing:
                assert "error" in view
                return
            assert view["project"] == "server"
            assert path.read_text() == "# Test\n- [x] first\n"
            args["preview_digest"] = view["preview_digest"]
            written = await session.call_tool("ingest_plan_file", args)
            assert json.loads(written.content[0].text)["checkpoints_created"] == 1

    asyncio.run(exercise(paths.sqlite_url(shell_db), missing=True))
    asyncio.run(exercise(url))
    assert not shell_db.exists()


def test_digest_rejects_another_database_with_matching_project_ids(tmp_path):
    from dct import paths
    from dct.core.projects import create_project
    from dct.db import create_tables, get_engine

    path = tmp_path / "input.md"
    path.write_text("# Plan\n")
    engines = [get_engine(paths.sqlite_url(tmp_path / name)) for name in ("first.db", "second.db")]
    try:
        for engine in engines:
            create_tables(engine)
            create_project(engine, "test", "Project", str(tmp_path))
        view = ingest.preview_file(engines[0], path, "test")
        with pytest.raises(ValueError, match="preview changed"):
            ingest.ingest_file(engines[1], path, "test", True, preview_digest=view["preview_digest"])
        assert path.read_text() == "# Plan\n"
    finally:
        for engine in engines:
            engine.dispose()


@pytest.mark.parametrize("first,second,last", [
    (b"\r\n", b"\r\n", b"\r\n"), (b"\n", b"\n", b""),
    (b"\r\n", b"\n", b""), (b"\n", b"\r\n", b"\r"), (b"\r", b"\r", b""),
])
def test_approved_import_preserves_line_endings(srv, tmp_path, first, second, last):
    import hashlib
    import re

    path = tmp_path / "input.md"
    path.write_bytes(b"# Plan  " + first + b"- [x]  done  " + second + b"## Next" + last)
    view = srv.preview_plan_file(str(path), "test", False)
    result = srv.ingest_plan_file(str(path), "test", False, preview_digest=view["preview_digest"])
    written = path.read_bytes()
    simplified = re.sub(rb"<!-- dct:(plan|section|cp):[^>]+-->", rb"<\1>", written)
    assert simplified == (b"<plan>" + first + b"# Plan  " + first + b"<section>" + first
                          + b"- [x]  <cp> done  " + second + b"## Next" + (last or second) + b"<section>" + last)
    assert result["source_hash"] == hashlib.sha256(written).hexdigest()
    again = srv.preview_plan_file(str(path), "test", False)
    assert not again["write_back"]
    retry = srv.ingest_plan_file(str(path), "test", False, preview_digest=again["preview_digest"])
    assert retry["source_hash"] == result["source_hash"] and path.read_bytes() == written


def test_edit_during_anchor_generation_refuses_overwrite(srv, tmp_path, monkeypatch):
    path = tmp_path / "input.md"
    path.write_bytes(b"# Plan\n")
    view = srv.preview_plan_file(str(path), "test")
    write = ingest.write_back_anchors

    def concurrent_edit(content, parsed):
        result = write(content, parsed)
        path.write_bytes(b"# Plan\r\n")
        return result

    monkeypatch.setattr(ingest, "write_back_anchors", concurrent_edit)
    result = srv.ingest_plan_file(str(path), "test", preview_digest=view["preview_digest"])
    assert "Plan file changed" in result["error"]
    assert path.read_bytes() == b"# Plan\r\n"
    assert srv.list_plans("test")["rows"] == []


@pytest.mark.parametrize("kind", ["section", "checkpoint"])
def test_duplicate_anchors_refused_in_preview(srv, tmp_path, kind):
    path = tmp_path / "input.md"
    key = "01ARZ3NDEKTSV4RRFFQ69G5FAV"
    if kind == "section":
        raw = f"# One\n<!-- dct:section:{key} -->\n## Two\n<!-- dct:section:{key} -->\n"
    else:
        raw = f"# Plan\n- [ ] <!-- dct:cp:{key} --> first\n- [x] <!-- dct:cp:{key} --> second\n"
    path.write_bytes(raw.encode())
    view = srv.preview_plan_file(str(path), "test")
    assert f"Duplicate {kind} anchor at line 3" in view["error"]
    refused = srv.ingest_plan_file(str(path), "test", preview_digest="0" * 64)
    assert refused["error"] == view["error"]
    assert path.read_bytes() == raw.encode()
    assert srv.list_plans("test")["rows"] == []


def test_repreview_after_partial_import_reuses_anchors_and_plan(srv, tmp_path, monkeypatch):
    path = tmp_path / "input.md"
    path.write_bytes(b"# Plan\n- [x] first\n")
    view = srv.preview_plan_file(str(path), "test", False)

    def interrupted(*args, **kwargs):
        raise RuntimeError("interrupted section write")

    with monkeypatch.context() as patch:
        patch.setattr(ingest, "add_plan_section", interrupted)
        failed = srv.ingest_plan_file(str(path), "test", False, preview_digest=view["preview_digest"])
    assert "interrupted section write" in failed["error"]
    anchored = path.read_bytes()
    assert anchored.count(b"<!-- dct:") == 3
    plans = srv.list_plans("test")["rows"]
    assert len(plans) == 1
    stale = srv.ingest_plan_file(str(path), "test", False, preview_digest=view["preview_digest"])
    assert "preview changed" in stale["error"]
    retry = srv.preview_plan_file(str(path), "test", False)
    assert retry["is_first_import"] and not retry["write_back"]
    assert retry["plan_id"] == plans[0][0]
    done = srv.ingest_plan_file(str(path), "test", False, preview_digest=retry["preview_digest"])
    assert done["plan_id"] == retry["plan_id"] and done["is_first_import"]
    assert done["sections_created"] == done["checkpoints_created"] == 1
    assert srv.get_plan(done["plan_id"])["progress"]["done"] == 1
    assert len(srv.list_plans("test")["rows"]) == 1
    assert path.read_bytes() == anchored


@pytest.mark.parametrize("anchor", ["<!-- dct:cp:<ULID> -->", "<!--dct:cp:BAD-->", "<!-- dct:cp:01ARZ3NDEKTSV4RRFFQ69G5FAV",
                                    "<!-- dct:cp:01ARZ3NDEKTSV4RRFFQ69G5FAV --> <!--dct:cp:broken-->"])
def test_broken_checkpoint_anchor_is_refused_before_any_effect(srv, tmp_path, anchor):
    path = tmp_path / "input.md"
    original = f"# Phase 1\n- [ ] example {anchor}\n".encode()
    path.write_bytes(original)
    for result in (srv.preview_plan_file(str(path), "test"),
                   srv.ingest_plan_file(str(path), "test"),
                   srv.ingest_plan_file(str(path), "test", preview_digest="0" * 64)):
        assert "checkpoint anchor at line 2" in result["error"]
    assert path.read_bytes() == original and srv.list_plans("test")["rows"] == []


def test_compact_checkpoint_anchor_survives_section_write_and_rescan(srv, tmp_path):
    path = tmp_path / "input.md"
    anchor = "<!--dct:cp:01ARZ3NDEKTSV4RRFFQ69G5FAV-->"
    path.write_text(f"# Phase 1\n- [ ] {anchor} task\n")
    preview = srv.preview_plan_file(str(path), "test", False)
    assert not preview["checkpoints"][0]["add_anchor"]
    imported = srv.ingest_plan_file(str(path), "test", False, preview_digest=preview["preview_digest"])
    assert imported["checkpoints_created"] == 1
    assert path.read_text().count("dct:cp:") == 1
    assert anchor in path.read_text()
    assert srv.ingest_plan_file(str(path), "test", False)["checkpoints_created"] == 0


@pytest.mark.parametrize("boundary", ["\x0c", "\u2028", "\x85"])
def test_new_anchor_lines_use_markdown_separators(boundary):
    content = "# Title" + boundary + "\r\n"
    parsed = ingest.parse_plan(content)
    ingest.ensure_ulids_and_parents(parsed)
    assert ingest.write_back_anchors(content, parsed) == (
        f"<!-- dct:plan:{parsed.plan_ulid} -->\r\n# Title\r\n"
        f"<!-- dct:section:{parsed.sections[0].ulid} -->{boundary}\r\n"
    )


@pytest.mark.parametrize("body", ["", "# Heading", "# Heading\r\n- [ ] ", "# Heading\n- [x] ship"])
def test_small_plans_keep_exact_anchor_identity_and_trailing_text(body):
    from dct.core.plans.parser import RE_CP_ANCHOR, RE_PLAN_ANCHOR, RE_SECTION_ANCHOR

    parsed = ingest.parse_plan(body)
    ingest.ensure_ulids_and_parents(parsed)
    updated = ingest.write_back_anchors(body, parsed)
    assert RE_PLAN_ANCHOR.search(updated)["ulid"] == parsed.plan_ulid
    assert not updated.endswith(("\n", "\r"))
    assert len(parsed.sections) == int(body.startswith("#"))
    assert len(parsed.checkpoints) == int("- [" in body)
    if parsed.sections:
        assert RE_SECTION_ANCHOR.search(updated)["ulid"] == parsed.sections[0].ulid
    if parsed.checkpoints:
        cp = RE_CP_ANCHOR.search(updated)
        assert cp["ulid"] == parsed.checkpoints[0].ulid
        assert cp["parent"] == parsed.sections[0].ulid
        assert updated[cp.end():] == " " + parsed.checkpoints[0].text
    again = ingest.parse_plan(updated)
    assert not ingest.ensure_ulids_and_parents(again)


@pytest.mark.parametrize("operation,stop_at", [("create_plan", 1), ("add_plan_section", 2),
                                                ("add_plan_checkpoint", 2), ("set_plan_imported", 1)])
def test_retry_after_each_partial_database_write(srv, tmp_path, monkeypatch, operation, stop_at):
    path = tmp_path / "input.md"
    path.write_bytes(b"# Plan\r\n- [x] done\n## Phase 2\n- [ ] pending")
    original = getattr(ingest, operation)
    calls = 0

    def interrupt(*args, **kwargs):
        nonlocal calls
        calls += 1
        if calls == stop_at:
            raise RuntimeError("interrupted import")
        return original(*args, **kwargs)

    view = srv.preview_plan_file(str(path), "test", False)
    with monkeypatch.context() as patch:
        patch.setattr(ingest, operation, interrupt)
        failed = srv.ingest_plan_file(str(path), "test", False, preview_digest=view["preview_digest"])
    assert failed["error"] == "interrupted import"
    anchored = path.read_bytes()
    assert anchored.count(b"<!-- dct:") == 5
    assert "error" in srv.ingest_plan_file(str(path), "test", False, preview_digest=view["preview_digest"])
    retry = srv.preview_plan_file(str(path), "test", False)
    assert not retry["write_back"] and retry["is_first_import"]
    done = srv.ingest_plan_file(str(path), "test", False, preview_digest=retry["preview_digest"])
    plan = srv.get_plan(done["plan_id"])
    assert len(srv.list_plans("test")["rows"]) == 1 and len(plan["sections"]) == 2
    checks = [cp for section in plan["sections"] for cp in section["checkpoints"]]
    assert [(cp["text"], cp["status"]) for cp in checks] == [("done", "done"), ("pending", "pending")]
    parsed = ingest.parse_plan(anchored.decode())
    assert len(parsed.checkpoints) == len(parsed.sections) == 2
    for cp, sec, stored in zip(parsed.checkpoints, plan["sections"], checks, strict=True):
        assert (cp.ulid, cp.text, cp.parent_section_ulid) == (stored["ulid"], stored["text"], sec["ulid"])
        assert stored["plan_section_id"] == sec["id"]
        assert cp.ulid in anchored.decode().splitlines()[cp.checkbox_line - 1]
    assert path.read_bytes() == anchored


def test_preview_read_connection_and_separate_writer(engine, tmp_path):
    from dct import paths
    from dct.core.projects import create_project
    from dct.db import create_tables, get_engine, get_readonly_engine

    if engine.dialect.name == "sqlite":
        url = paths.sqlite_url(tmp_path / "plans.sqlite")
        writer = get_engine(url)
        create_tables(writer)
    else:
        writer = engine
        url = engine.url.render_as_string(hide_password=False)
    reader = get_readonly_engine(url)
    try:
        create_project(writer, "demo", "Demo", str(tmp_path))
        path = tmp_path / "plan.md"
        path.write_bytes(b"# Test\r\n- [x] first")
        view = ingest.preview_file(reader, path, "demo", False)
        done = ingest.ingest_file(writer, path, "demo", False, preview_digest=view["preview_digest"])
        assert done["checkpoints_created"] == 1
        assert ingest.preview_file(reader, path, "demo", False)["plan_id"] == done["plan_id"]
    finally:
        reader.dispose()
        if writer is not engine:
            writer.dispose()


@pytest.mark.skipif(os.name != "posix", reason="POSIX file permissions")
@pytest.mark.parametrize("mode", [0o600, 0o640])
def test_anchor_write_preserves_permissions_and_avoids_predictable_temp(srv, tmp_path, monkeypatch, mode):
    path = tmp_path / "input.md"
    with os.fdopen(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, mode), "w") as stream:
        stream.write("# Plan\n")
    permissions = stat.S_IMODE(path.stat().st_mode)
    group = path.stat().st_gid
    reserved = tmp_path / "input.md.dct-tmp"
    reserved.write_bytes(b"keep")
    replace = os.replace
    observed = []

    def observe(source, target):
        if Path(target) == path:
            observed.append(stat.S_IMODE(Path(source).stat().st_mode))
        return replace(source, target)

    monkeypatch.setattr(ingest.os, "replace", observe)
    result = srv.ingest_plan_file(str(path), "test", False)
    assert result["ulids_injected"]
    assert observed == [permissions] and stat.S_IMODE(path.stat().st_mode) == permissions
    assert path.stat().st_gid == group
    assert reserved.read_bytes() == b"keep"


def test_linked_source_refused_before_anchor_replacement(srv, tmp_path):
    path = tmp_path / "input.md"
    path.write_bytes(b"# Plan\n")
    alias = tmp_path / "other.md"
    alias.hardlink_to(path)
    for result in (srv.preview_plan_file(str(path), "test", False),
                   srv.ingest_plan_file(str(path), "test", False)):
        assert "hard link" in result["error"]
    assert alias.samefile(path) and alias.read_bytes() == b"# Plan\n"
    assert srv.list_plans("test")["rows"] == []


def test_atomic_write_failure_keeps_original_and_cleans_temp(tmp_path, monkeypatch):
    path = tmp_path / "input.md"
    path.write_bytes(b"original")

    def fail(*args):
        raise OSError("replacement failed")

    monkeypatch.setattr(ingest.os, "replace", fail)
    with pytest.raises(OSError, match="replacement failed"):
        ingest.write_file_atomic(path, "replacement")
    assert path.read_bytes() == b"original" and list(tmp_path.iterdir()) == [path]


@pytest.mark.parametrize("filename,body,message", [
    ("plan.md", "# Start\n- [ ] ", "line 2"),
    ("計画.md", "# Plan\n", "slug"),
    ("empty.md", "# " + "x" * 501, "title"),
])
def test_uncreatable_plan_refuses_before_writes(srv, tmp_path, filename, body, message):
    path = tmp_path / filename
    path.write_bytes(body.encode())
    for result in (srv.preview_plan_file(str(path), "test", False),
                   srv.ingest_plan_file(str(path), "test", False),
                   srv.ingest_plan_file(str(path), "test", False, preview_digest="0" * 64)):
        assert message in result["error"]
    assert path.read_bytes() == body.encode()
    assert srv.list_plans("test")["rows"] == []


@pytest.mark.parametrize("body", ["", "# Heading", "- [ ] \n# Later"])
def test_preview_matches_import_at_file_boundaries(srv, tmp_path, body):
    path = tmp_path / "input.md"
    path.write_bytes(body.encode())
    view = srv.preview_plan_file(str(path), "test", False)
    assert len(view["sections"]) == int("#" in body)
    assert [cp["action"] for cp in view["checkpoints"]] == (["skip"] if body.startswith("-") else [])
    result = srv.ingest_plan_file(str(path), "test", False, preview_digest=view["preview_digest"])
    assert result["sections_created"] == len(view["sections"]) and result["checkpoints_created"] == 0


@pytest.mark.parametrize("marker", [
    "<!-- dct:cp 01ARZ3NDEKTSV4RRFFQ69G5FAV -->", "<!--dct:cp-->", "<!-- DCT:cp:bad -->",
    "<!-- dct :cp:bad -->", "<!-- dct:plan bad -->", "<!-- dct:section:bad -->",
    "<!-- dct:unknown:abc -->", "<!--dct:cp:01ARZ3NDEKTSV4RRFFQ69G5FAV --> <!--dct:cp:bad-->",
])
def test_reserved_comments_fail_before_new_identities(srv, tmp_path, marker):
    path = tmp_path / "input.md"
    path.write_bytes(b"# Plan\n- [ ] task")
    original = srv.ingest_plan_file(str(path), "test", False)
    raw = path.read_text().splitlines()
    raw[-1] = "- [ ] " + marker + " task"
    before = "\n".join(raw).encode()
    path.write_bytes(before)
    for result in (srv.preview_plan_file(str(path), "test", False), srv.ingest_plan_file(str(path), "test", False)):
        assert f"line {len(raw)}" in result["error"]
    assert path.read_bytes() == before
    assert srv.get_plan(original["plan_id"])["progress"]["total"] == 1


@pytest.mark.parametrize("end", ["---", "..."])
@pytest.mark.parametrize("eol", ["\n", "\r\n", "\r"])
@pytest.mark.parametrize("bom", ["", "\ufeff"])
def test_yaml_front_matter_preserved_outside_plan_grammar(srv, tmp_path, end, eol, bom):
    path = tmp_path / "plan.md"
    meta = bom + eol.join(["---", "# Not a section", "sample: |", "  ---", "  - [ ] YAML",
                           "  <!-- dct:cp:bad -->", "tags: [x, y]", end, ""])
    body = "# Plan" + eol + "- [x] ship"
    path.write_bytes((meta + body).encode())
    view = srv.preview_plan_file(str(path), "test", False)
    assert [s["line"] for s in view["sections"]] == [9]
    assert [cp["line"] for cp in view["checkpoints"]] == [10]
    assert view["plan_anchor_insert_line"] == 9
    imported = srv.ingest_plan_file(str(path), "test", False, preview_digest=view["preview_digest"])
    assert imported["checkpoints_created"] == 1
    written = path.read_bytes()
    assert written.startswith((meta + "<!-- dct:plan:").encode())
    assert written.endswith(b"ship")
    assert srv.ingest_plan_file(str(path), "test", False)["checkpoints_created"] == 0
    assert path.read_bytes() == written


def test_unclosed_front_matter_refused_and_fenced_markers_ignored(srv, tmp_path):
    p = tmp_path / "input.md"
    p.write_bytes(b"---\ntitle: metadata\n# Task\n")
    assert "line 1" in srv.preview_plan_file(str(p), "test")["error"]
    assert "line 1" in srv.ingest_plan_file(str(p), "test")["error"]
    assert p.read_bytes() == b"---\ntitle: metadata\n# Task\n"
    p.write_bytes(b"~~~md\n<!-- dct:cp:ignored -->\n~~~\n# Body")
    assert len(srv.preview_plan_file(str(p), "test")["sections"]) == 1


def test_yaml_only_without_final_newline():
    original = "---\r\ntitle: sample\r\n---"
    parsed = ingest.parse_plan(original)
    ingest.ensure_ulids_and_parents(parsed)
    assert ingest.write_back_anchors(original, parsed) == original + "\r\n<!-- dct:plan:" + parsed.plan_ulid + " -->"


@pytest.mark.parametrize("operation", ["update_plan", "update_plan_section", "add_plan_checkpoint"])
def test_interrupted_rescan_preserves_the_original_and_new_task_identities(srv, tmp_path, monkeypatch, operation):
    p = tmp_path / "plan.md"
    p.write_bytes(b"# Initial\n- [x] original")
    initial = srv.ingest_plan_file(str(p), "test", False)
    p.write_text(p.read_text().replace("# Initial", "# Renamed") + "\n- [x] fresh\n")
    view = srv.preview_plan_file(str(p), "test", False)

    def stop(*args, **kwargs):
        raise RuntimeError("interrupted rescan")

    with monkeypatch.context() as patch:
        patch.setattr(ingest, operation, stop)
        failed = srv.ingest_plan_file(str(p), "test", False, preview_digest=view["preview_digest"])
    assert failed["error"] == "interrupted rescan"
    anchored = p.read_bytes()
    again = srv.preview_plan_file(str(p), "test", False)
    assert not again["is_first_import"]
    result = srv.ingest_plan_file(str(p), "test", False, preview_digest=again["preview_digest"])
    assert result["plan_id"] == initial["plan_id"] and p.read_bytes() == anchored
    section, = srv.get_plan(initial["plan_id"])["sections"]
    assert section["heading"] == "Renamed"
    assert [(cp["text"], cp["status"]) for cp in section["checkpoints"]] == [
        ("original", "done"), ("fresh", "pending")]
    assert [(c.ulid, c.text) for c in ingest.parse_plan(anchored.decode()).checkpoints] == [
        (c["ulid"], c["text"]) for c in section["checkpoints"]]


@pytest.mark.skipif(os.name != "posix", reason="POSIX access checks")
def test_unverifiable_plan_access_fails_closed(srv, tmp_path, monkeypatch):
    p = tmp_path / "plan.md"
    p.write_text("# Plan")
    monkeypatch.setattr(ingest, "_has_extended_acl", lambda _: True, raising=False)
    assert "ACL" in srv.preview_plan_file(str(p), "test")["error"]
    assert "ACL" in srv.ingest_plan_file(str(p), "test")["error"]
    assert p.read_text() == "# Plan" and srv.list_plans("test")["rows"] == []
