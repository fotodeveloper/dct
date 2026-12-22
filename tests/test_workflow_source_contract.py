"""Observable workflow boundaries that must survive both host renderings.

These checks protect actionable prose contracts; they do not prove model obedience
or universal semantic equivalence. All rendering is in memory, without live assets.
"""
import re
import shutil
from pathlib import Path

import pytest

from dct.skill_render import _expand

SOURCES = Path(__file__).resolve().parents[1] / "dct/skill_sources"
WORKFLOWS = tuple(sorted(p.stem for p in (SOURCES / "workflows").glob("*.md")))


def workflow(name, host="codex", sources=SOURCES):
    return _expand((sources / "workflows" / f"{name}.md").read_text(encoding="utf-8"), sources, host)


@pytest.mark.parametrize("host", ("claude", "codex", "fallback"))
@pytest.mark.parametrize("name", WORKFLOWS)
def test_domain_language_change_reaches_every_host_without_another_authored_copy(tmp_path, host, name):
    """A shared policy edit must reach every workflow rather than a host summary."""
    sources = tmp_path / "sources"
    shutil.copytree(SOURCES, sources)
    language = sources / "shared/language.md"
    language.write_text(language.read_text(encoding="utf-8") + "\nKeep the newly approved language boundary.\n", encoding="utf-8")
    assert "Keep the newly approved language boundary." in workflow(name, host, sources)


@pytest.mark.parametrize("name", ("commit", "handoff", "pickup", "release", "dct-init", "dct-import", "plan-resolve-uncertain"))
def test_codex_consent_never_requires_a_claude_or_plan_only_permission_tool(name):
    """An ineligible UI cannot turn a readable preview into permission."""
    text = workflow(name)
    assert "AskUserQuestion" not in text
    assert "Never use a Plan-only or optional-question-only tool for permission" in text
    assert "visible assistant text" in text
    assert "explicit reply" in text


def test_codex_init_repairs_only_codex_and_omits_claude_allowlist_writes():
    """Explicit setup on Codex must not mutate another client's integration."""
    text = workflow("dct-init")
    assert "dct doctor --client codex --json" in text
    assert "dct integrate repair codex" in text
    assert "dct integrate repair claude" not in text
    assert "permissions.allow" not in text
    assert "~/.claude/settings.json" not in text
    assert "No Q4 allowlist question on Codex" in text
    assert "Instruction-file conflicts are report-only" in text


def test_pickup_accepts_all_three_commands_but_status_and_quotes_do_not_consume():
    """Accepted AUTO scope cannot regress to the prior proposed-resume rule."""
    text = workflow("pickup")
    assert "All three commands have the same accepted consume behavior" in text
    assert "proposed refinement" not in text
    assert 'consume="false"' in text
    assert "merely quotes or mentions" in text
    assert "Never auto-pick among several handoffs" in text


def test_manual_and_batch_plan_classification_have_real_typed_writers():
    """No claimed native plan workflow may fall back to an absent write path."""
    text = workflow("plan-resolve-uncertain")
    assert "set_plan_section_type(section_id=<integer>" in text
    assert "resolve_uncertain_sections(plan_id=<integer>" in text
    assert "<section-ulid> <type> --project <slug> --json" in text
    assert "<plan-ulid> --project <slug> --json" in text
    for retired in ("if available", "if present", "claude --print", "Auto-classify all via Claude Haiku", "add_plan_section("):
        assert retired not in text
    assert "until explicitly revoked" in text
    assert "partial failure keep acknowledged ids" in text


def test_historical_import_preserves_history_without_a_release_workflow():
    """A history row cannot stamp unrelated unreleased entries or advance a version."""
    text = workflow("dct-import")
    section = text[text.index("### Format D"):text.index("### Format E")]
    assert "import_released_changelog(project=<slug>" in section
    assert 'released_at_source="import_time"' in section
    assert "neither current_version, unrelated unreleased entries nor release records" in section
    assert "Never use add→release stamping" in section
    assert "Per-row failure leaves earlier successful rows intact" in section
    assert "whole-file atomicity" in section
    assert "then `release_changelog" not in section


def test_cross_project_listing_enumerates_explicit_slugs_and_source_hotspots_require_full_rows():
    """Empty project from a registered checkout cannot accidentally narrow an all-project request."""
    text = workflow("track-list")
    assert "NOT cross-project" in text
    assert "list_items(project=<each slug>" in text
    assert "source_file`, absent from brief structured rows" in text
    assert 'format="dict", view="full"' in text
    assert "disclose when the result is capped" in text


def test_release_keeps_rare_refusal_and_recovery_keys_across_hosts():
    """A host conversion must retain every named refusal branch, not only the happy path."""
    source = (SOURCES / "workflows/release.md").read_text(encoding="utf-8")
    keys = set(re.findall(r"`details\.[a-z_]+`", source))
    assert len(keys) >= 70
    for host in ("claude", "codex", "fallback"):
        rendered = workflow("release", host)
        assert keys <= set(re.findall(r"`details\.[a-z_]+`", rendered))
        for boundary in ("## Resume path", "## Legacy path", "The one automatic re-run", "resume.blocked", "pending_consent.adoptable", "consent_digest of the variant whose content the screen rendered"):
            assert boundary in rendered


@pytest.mark.parametrize("name", ("pickup", "handoff"))
def test_shared_read_schema_refusal_never_triggers_an_unrelated_writer(name):
    """An old-schema read is a visible migration decision, not hidden bootstrap."""
    text = workflow(name)
    assert "SchemaNotReady" in text
    assert "Propose `dct db upgrade` with explicit consent" in text
    assert "Never invoke an unrelated writer to trigger a hidden migration" in text


@pytest.mark.parametrize("host,prefix", [("claude", "/"), ("codex", "$"), ("fallback", "")])
def test_skill_invocation_uses_the_native_host_prefix_without_rewriting_cli_or_paths(host, prefix):
    """Corrections/resume use real native invocation; CLI commands stay literal."""
    release = workflow("release", host)
    listing = workflow("track-list", host)
    assert f"run {prefix}release again" in release
    assert f"`{prefix}track-list --all`" in listing
    assert "`dct release plan --json`" in release
    assert "docs/release-workflow.md" in release
    if host == "codex":
        assert "run /release again" not in release
        assert "`/track-list --all`" not in listing


@pytest.mark.parametrize("host", ("claude", "codex", "fallback"))
def test_triage_acceptance_keeps_saved_digest_proof_and_conditional_text_origin(host):
    """K45: a current URL cannot prove which proposals were actually displayed."""
    text = " ".join(workflow("triage", host).split())
    assert "never a read of the page's current URL as the only proof" in text
    assert "local file exactly as published in this session" in text
    assert "closed.answers[K-n].origin" in text
    assert "only when the decision came from a prefilled paste" in text
    assert "later decisions without that origin reset it" in text


@pytest.mark.parametrize("host", ("claude", "codex", "fallback"))
@pytest.mark.parametrize("name", ("pickup", "handoff", "triage"))
def test_actor_identity_omits_unverified_project_and_time_without_auto_preflight(host, name):
    """Initial AUTO cannot invent a slug/time merely to satisfy an actor example."""
    text = " ".join(workflow(name, host).split())
    assert "Only the true client is mandatory" in text
    assert "prior successful DCT response or an explicit user-supplied slug" in text
    assert "never a directory, worktree or task-title guess" in text
    assert "an actual provided clock, known host time context or a time tool" in text
    assert "omit unknown components entirely" in text
    assert "no approximate time" in text
    assert "No mandatory extra lookup" in text
    if name in ("pickup", "handoff"):
        assert '<known_actor_identity>' in text
        assert not re.search(r'(?:created_by|consumed_by)="<client> @ <project_slug> <iso_utc>Z"', text)


def test_handoff_tool_descriptions_do_not_require_optional_actor_components():
    """Always-visible tool text must not reintroduce invented model/slug/clock facts."""
    from dct.mcp import server
    for tool in (server.create_handoff, server.consume_handoff, server.pickup_work, server.handoff_work):
        text = " ".join(tool.__doc__.split())
        assert "true client" in text
        assert "project suffix only" in text
        assert "UTC only" in text
        assert "omit unknown components" in text.lower()
        assert "model + timestamp" not in text


@pytest.mark.parametrize('host', ('claude', 'codex', 'fallback'))
def test_commit_without_cli_has_actionable_manual_candidates_and_preserves_guards(host):
    """Missing CLI must retrieve rows, not point back to its own generated section."""
    text = workflow('commit', host)
    assert 'list_changelog(project=<selected slug>, unreleased_only=true)' in text
    assert 'branch_source' in text and 'already_proven' in text
    assert 'git diff --cached' in text
    assert 'Never fall back to an' in text
    assert 'select by hand with the' not in text


@pytest.mark.parametrize('host', ('claude', 'codex', 'fallback'))
def test_plan_import_consent_maps_to_a_real_boolean(host):
    """A strategy label cannot become a bool API argument or authorize a provider."""
    text = workflow('dct-import', host)
    assert 'auto_resolve_uncertain=true' in text
    assert 'auto_resolve_uncertain=false' in text
    assert '<the approved configured strategy>' not in text


HOSTS = ("claude", "codex", "fallback")
ROOT = SOURCES.parents[1]


def flat(name, host):
    return " ".join(workflow(name, host).split())


@pytest.mark.parametrize("host", HOSTS)
def test_first_setup_on_a_machine_is_the_guided_setup(host):
    """`dct init` covers Claude Code only: a Codex user sent there stays without DCT."""
    from dct.cli import build_parser

    text = flat("dct-init", host)
    assert "never set up on this machine, run `dct setup` in the project directory" in text
    assert "The legacy `dct init` still installs Claude Code only" in text
    assert "run `dct init`" not in text
    assert build_parser().parse_args(["setup"]).command == "setup"


@pytest.mark.parametrize("host", HOSTS)
def test_version_probe_lists_the_files_in_the_order_the_code_reads_them(host):
    """The version the preview shows is the one `dct project add` would detect."""
    from dct.core.version import VERSION_FILES

    text = flat("dct-init", host)
    start = text.index("read the version from the first of")
    probe = text[start:text.index("the same order `dct project add` uses", start)]
    assert tuple(re.findall(r"`([^`]+)`", probe)) == VERSION_FILES
    assert "malformed" in text[start:start + 500]
    assert "detect_version(" not in text  # no command or tool exposes the function


@pytest.mark.parametrize("host", HOSTS)
def test_import_questions_fit_four_options_and_keep_subset_and_cancel(host):
    """A question dialog holds at most four options; a fifth cannot be shown."""
    text = workflow("dct-import", host)
    step = text[text.index("### Step 4"):text.index("### Step 5")]
    _, files, entries = step.split("- options (at most 4):")
    files = " ".join(files.split())
    assert "up to 3 files" in files and '"All detected files"' in files
    assert "names any subset" in files and "cancels the import" in files
    options = re.findall(r'(?m)^  - `"([^"]+)"`', entries)
    assert len(options) <= 4 and "Import all as listed" in options
    assert any("skip" in o.lower() and "cancel" in o.lower() for o in options)


@pytest.mark.parametrize("host", HOSTS)
def test_import_catalog_is_contiguous_and_names_the_configured_provider(host):
    """Local rules are the default classifier; the text must not promise a model."""
    text = workflow("dct-import", host)
    assert "".join(re.findall(r"(?m)^### Format ([A-Z]) ", text)) == "ABCDEFGH"
    assert "configured provider (local rules by default, or a configured command)" in " ".join(text.split())
    for stale in ("LLM classification", "v0.1", "v0.2"):
        assert stale not in text


@pytest.mark.parametrize("host", HOSTS)
def test_triage_close_offers_one_promotion_question_for_every_promotable_decision(host):
    """Fix and verify findings reach the ledger too; a failed check keeps its conditions."""
    import inspect

    from dct.mcp import server
    from dct.workflows.triage import VERIFICATION_RESULTS

    text = flat("triage", host)
    step = text[text.index("6. **Findings → dct.**"):text.index("7. **Closure note.**")]
    assert step.count("Create dct items for") == 1
    for option in ('"Promote to dct"', '"Promote fix/verify too"', '"Not now"'):
        assert option in step
    calls = re.findall(r"promote_finding_to_item\(([^()]*)\)", step)
    names = [set(re.findall(r"(\w+)=", call)) for call in calls]
    assert names == [{"finding_id", "project"},
                     {"finding_id", "project", "unconfirmed", "checked_conditions", "reopen_condition"}]
    assert names[1] <= set(inspect.signature(server.promote_finding_to_item).parameters)
    assert "not_reproduced" in VERIFICATION_RESULTS and "is `not_reproduced`" in step


@pytest.mark.parametrize("host", HOSTS)
def test_listing_can_ask_for_items_waiting_on_a_gate(host):
    """"What waits for my approval?" has a filter; the listing must offer it."""
    import inspect

    from dct.mcp import server

    text = flat("track-list", host)
    call = re.search(r"Call `mcp__dct__list_items\(([^)]*)\)`", text).group(1)
    names = {arg.split("=")[0].strip() for arg in call.split(",")}
    assert {"gate", "tag"} <= names <= set(inspect.signature(server.list_items).parameters)
    assert "track-list --gates`" in text
    assert 'pass `status=""` and show the `open` and `in_progress` rows' in text


def test_a_waiting_item_in_progress_is_found_only_with_the_widened_status(srv):
    """The reason for the `status=""` rule above, on the real tool."""
    item = srv.create_item("feature", "Awaiting approval", project="test")
    srv.add_checkpoint(item["id"], "Owner approves", kind="approval")
    srv.update_item(item["id"], status="in_progress")
    assert srv.list_items(project="test", gate="any")["rows"] == []
    rows = srv.list_items(project="test", status="", gate="any")["rows"]
    assert [row[0] for row in rows] == [item["id"]]


@pytest.mark.parametrize("host", HOSTS)
def test_commit_carries_the_proof_rules_once(host):
    """An installed skill has no docs/ beside it: the rules it cites travel with it."""
    text = workflow("commit", host)
    assert text.count("## Changelog proof: trailers and range") == 1
    assert text.index("## Changelog proof") < text.index("## Workflow")


def test_fallback_document_carries_the_proof_rules_once():
    from dct.skill_render import render_all

    text = render_all(ROOT)["docs/assistant-fallbacks.md"]
    assert text.count("Changelog proof: trailers and range") == 1


@pytest.mark.parametrize("host", HOSTS)
@pytest.mark.parametrize("name", WORKFLOWS)
def test_repository_docs_are_linked_by_a_full_url_with_a_real_anchor(host, name):
    """A repo-relative path is dead once the skill is installed elsewhere."""
    text = workflow(name, host)
    assert not re.findall(r"(?<!/blob/main/)docs/(?:release-workflow|assistant-fallbacks)\.md", text)
    assert "](release-workflow.md" not in text
    doc = (ROOT / "docs/release-workflow.md").read_text(encoding="utf-8")
    anchors = {re.sub(r"[^\w\- ]", "", heading.strip().lower()).replace(" ", "-")
               for heading in re.findall(r"(?m)^#{1,6} (.+)$", doc)}
    assert set(re.findall(r"docs/release-workflow\.md#([\w-]+)", text)) <= anchors


@pytest.mark.parametrize("host", HOSTS)
def test_every_cited_rule_exists_in_the_same_rendering(host):
    """A citation of another client's rule leaves the reader without the rule."""
    cited = 0
    for name in WORKFLOWS:
        text = flat(name, host).lower()
        rules = text[text.index("## rules"):]
        for rule in re.findall(r"\(rules: ([^)]+)\)", text):
            cited += 1
            assert f"**{rule.strip(chr(34))}.**" in rules, (name, rule)
        if host != "claude":
            assert "thinking block" not in text, name
    assert cited >= 3


def test_proposal_transport_is_the_same_rule_for_every_client():
    """How an agent runs does not prove whether it may call the MCP tools."""
    texts = {(SOURCES / "hosts" / host / "proposal-transport.md").read_text(encoding="utf-8")
             for host in HOSTS}
    assert len(texts) == 1
    assert "neither proves nor disproves MCP availability" in texts.pop()


def test_handoff_probe_cites_a_line_the_draft_has():
    text = workflow("handoff", "claude")
    label = re.search(r"see the `([^`]+)` line in Step 2", text).group(1)
    assert label in text[text.index("### Step 2"):text.index("### Step 3")]


@pytest.mark.parametrize("host", HOSTS)
def test_handoff_report_is_english_and_counts_the_probe_only_when_it_runs(host):
    text = flat("handoff", host)
    assert "✓ Handoff #N saved" in text and "3 items (#22, #21, #6)" in text
    assert "2 only when the Step 1 mirror probe runs" in text


@pytest.mark.parametrize("host", HOSTS)
def test_pickup_header_tells_a_waiting_handoff_from_a_consumed_one(host):
    """An option preview shows a handoff nobody has consumed yet."""
    assert "by <created_by> — consumed | waiting" in workflow("pickup", host)


def test_trailer_preferences_name_no_step_of_another_workflow():
    """The fragment is shared by /commit and the reference, which has no Step 1."""
    text = " ".join((SOURCES / "shared/trailer-preferences.md").read_text(encoding="utf-8").split())
    assert "the project's `list_projects` row" in text and "before the commit screen" in text
    assert "Step" not in text


@pytest.mark.parametrize("host", HOSTS)
def test_release_promises_one_screen_not_one_question(host):
    """The dialog asks for the action and the version: two answers on one screen."""
    from dct.skill_render import load_manifest

    text = flat("release", host)
    assert text.count("the hand-over explanation (Rare cases)") == 2
    assert "hand-over sentence" not in text
    [entry] = [e for e in load_manifest(ROOT)["skills"] if e["name"] == "release"]
    assert "ONE question" not in entry["description"]
    assert "answers it once (the action and the version)" in entry["description"]


def test_claude_md_snippet_names_the_place_the_installer_uses():
    from dct import assets, paths

    intro = " ".join(assets.claude_snippet_path().read_text(encoding="utf-8").split("\n---\n")[0].split())
    installed = paths.dct_reference_path()
    assert (f"places as `{installed.name}` in the platform config directory "
            f"(normally `~/.config/{paths.FAMILY}/`)") in intro


@pytest.mark.parametrize("host", HOSTS)
def test_version_probe_names_only_the_fields_used_by_detect_version(host):
    from dct.core.version import read_version_field

    init = flat("dct-init", host)
    guidance = init[init.index("read the version from the first of"):init.index("5. **Tracking files**")]
    for filename, field, content in (
        ("pyproject.toml", "[project].version", b'[tool.poetry]\nversion="0"\n[project]\nversion="1"'),
        ("Cargo.toml", "[package].version", b'[package]\nversion="1"'),
        ("package.json", ".version", b'{"version":"1"}'),
        ("src-tauri/tauri.conf.json", ".version", b'{"version":"1","package":{"version":"2"}}'),
        ("src-tauri/tauri.conf.json", ".package.version", b'{"package":{"version":"1"}}'),
    ):
        assert read_version_field(filename, content) == "1"
        assert field in guidance
    assert read_version_field("VERSION", b"  1\n") == "1"
    assert "once, in an isolated temporary worktree" not in init


@pytest.mark.parametrize("host", HOSTS)
def test_import_and_resume_actions_survive_rendering(host):
    imported = flat("dct-import", host)
    action = imported.split("3. Changelog entries:", 1)[1].split("4. Provenance:", 1)[0]
    assert "add_changelog" in action and "import_released_changelog" in action
    resume = flat("triage", host).split("A closed cycle", 1)[1].split("A refusal naming", 1)[0]
    assert "item_id" in resume and "step 6" in resume and "approval" in resume
