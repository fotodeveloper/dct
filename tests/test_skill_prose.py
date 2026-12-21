"""Prose contracts of the packaged skills that a later edit could silently
undo (#615 / K-27, rewritten for K-73 (d1) of the #877 dogfood): the draft a
handoff approval is about, and the handoffs /pickup asks about, travel INSIDE
the dialog — as option previews — never as message text before it. Text
written before a dialog can land in the thinking block, which the owner sees
only as a one-line summary; in the dogfood that made every "… shown above?"
an approval of text nobody had seen."""

import re
import shlex
from pathlib import Path

import pytest

from dct.assets import skills_dir
from dct.integrations import codex


def _skill(name: str) -> str:
    return (skills_dir() / name / "SKILL.md").read_text(encoding="utf-8")


def _flat(text: str) -> str:
    return re.sub(r"\s+", " ", text)


def test_handoff_puts_the_draft_in_the_save_preview():
    flat = _flat(_skill("handoff"))
    assert re.search(r'"Save" \(recommended\) — its preview: the screen', flat), \
        "the Save option does not carry the draft as its preview"
    assert "The question text and the option labels and descriptions carry none of the draft" \
        in flat
    assert "Every word of the draft and of the context_summary is on a page" in flat


def test_pickup_puts_each_handoff_in_its_option_preview():
    flat = _flat(_skill("pickup"))
    assert re.search(r"each with that handoff's screen as its preview", flat)
    assert re.search(r"\(at most 15 lines\)", flat), "the fit rule of a handoff preview is gone"


def test_no_skill_points_a_dialog_at_text_above_it():
    for name in ("handoff", "pickup", "commit", "release", "dct-init", "dct-import"):
        text = _skill(name)
        for phrase in ("shown above?", "listed above.", "Turn 1 —", "TWO TURNS",
                       "print the draft as plain message text"):
            assert phrase not in text, f"{name}: {phrase!r}"


def test_no_skill_instructs_embedding_the_draft_in_the_question_text():
    # The draft goes into previews; the question and option labels stay short.
    for name in ("handoff", "pickup"):
        text = _skill(name).lower()
        assert "embed the draft in the question" not in text
        assert "question: \"<draft" not in text


# --- /triage (#930): the ledger is the single source of a triage page --------

TRIAGE_DOCS = ("skill", "codex", "fallback")


def _triage_fallback() -> str:
    text = (Path(__file__).resolve().parent.parent / "docs" / "assistant-fallbacks.md") \
        .read_text(encoding="utf-8")
    start = text.index("## `/triage` fallback")
    end = text.find("\n## ", start + 1)
    end = len(text) if end < 0 else end
    return text[start:end]


def _triage_doc(which: str) -> str:
    if which == "skill":
        return _skill("triage")
    if which == "codex":
        return (codex.ASSETS / "codex-triage.md").read_text(encoding="utf-8")
    return _triage_fallback()


def _calls(text: str) -> list[tuple[str, list[str]]]:
    """Every `name(args…)` call of a snake_case name, with the argument names
    it spells out (`key=value` → key, a bare identifier → itself)."""
    out = []
    for m in re.finditer(r"\b(?:mcp__dct__)?([a-z]+(?:_[a-z]+)+)\(", text):
        depth, i, args, cur = 1, m.end(), [], ""
        while i < len(text) and depth:
            ch = text[i]
            if ch in "([{<":
                depth += 1
            elif ch in ")]}>":
                depth -= 1
            if depth == 1 and ch == ",":
                args.append(cur)
                cur = ""
            elif depth:
                cur += ch
            i += 1
        args.append(cur)
        names = []
        for arg in (a.strip() for a in args):
            key = arg.split("=", 1)[0].strip() if "=" in arg else arg
            if re.fullmatch(r"[a-z_]+", key):
                names.append(key)
        out.append((m.group(1), names))
    return out


def _mcp_tools() -> dict:
    import asyncio

    from dct.mcp import server
    return {t.name: set((t.input_schema or {}).get("properties", {}))
            for t in asyncio.run(server.mcp.list_tools())}


@pytest.mark.parametrize("which", TRIAGE_DOCS)
def test_triage_names_only_real_mcp_tools_and_parameters(which):
    """Every tool call the workflow spells out is a registered MCP tool, and
    every parameter it names is one of that tool's — a renamed parameter would
    otherwise send the model into a refusal it cannot explain."""
    tools = _mcp_tools()
    calls = _calls(_triage_doc(which))
    assert {"open_triage", "record_findings", "suggest_findings", "verify_finding",
            "withdraw_participant", "annotate_findings", "set_dependencies",
            "export_triage", "decide_findings_from_text", "accept_suggestions",
            "close_triage"} <= {name for name, _ in calls}, which
    for name, params in calls:
        assert name in tools, f"{which}: {name} is not an MCP tool"
        unknown = set(params) - tools[name]
        assert not unknown, f"{which}: {name} has no parameter(s) {sorted(unknown)}"


def _cli_commands(text: str) -> list[str]:
    flat = _flat(text)
    # A bare `dct triage page` is a mention; a command carries its arguments.
    return [c for c in re.findall(r"`(dct triage [^`]+)`", flat)
            if "…" not in c and len(c.split()) > 3]


@pytest.mark.parametrize("which", ("skill", "fallback"))
def test_triage_cli_commands_as_written_parse(which):
    """The CLI lines the workflow gives the user (or runs itself) are accepted
    by the real parser once the placeholders are filled in."""
    from dct import cli

    commands = _cli_commands(_triage_doc(which))
    verbs = {c.split()[2] for c in commands}
    assert {"export", "page", "record", "suggest", "verify", "deps", "annotate", "withdraw",
            "decide", "accept", "close"} <= verbs, (which, verbs)
    parser = cli.build_parser()
    for command in commands:
        filled = re.sub(r"<[^>]*>", "x", command).replace("[", "").replace("]", "")
        argv = shlex.split(filled)[1:]
        try:
            parser.parse_args(argv)
        except SystemExit as exc:  # argparse reports an unknown flag this way
            pytest.fail(f"{which}: {command!r} does not parse ({exc})")


def test_triage_skill_keeps_decisions_the_owners_own():
    flat = _flat(_skill("triage"))
    for rule in ("Decisions come only from the owner's own text.",
                 "An agent's proposals never become decisions without the owner's acceptance.",
                 "Note and reject never create items.",
                 "never repair his text yourself"):
        assert rule in flat, rule
    # The audit fields name the owner; proposals are recorded under the
    # proposer, and agreement between voices never stands in for his act.
    assert 'decided_by="owner"' in flat
    assert "by=<proposer>, suggestions=<the map>" in flat
    assert "Record them under the proposer's label, never under the transporter's" in flat
    assert "nothing is ever accepted without the owner's explicit act" in flat
    assert "Agreement between voices is a reading aid, never consent" in flat


def test_triage_skill_never_repeats_a_ledger_write_on_resume():
    flat = _flat(_skill("triage"))
    assert "Every mode starts by reading the cycle" in flat
    assert "never record them again" in flat
    assert "never decide, accept or close it again" in flat
    assert '"ledger closed; publication pending"' in flat


def test_triage_page_is_always_derived_from_the_ledger():
    for which in TRIAGE_DOCS:
        flat = _flat(_triage_doc(which))
        assert "export_triage" in flat and "dct triage page" in flat, which
        assert re.search(r"never publish[^.]*another agent edited|"
                         r"another agent edited is never published", flat), which
    flat = _flat(_skill("triage"))
    assert "never `--force` onto any other path" in flat


def test_triage_close_approves_no_commit_push_or_release():
    for which in TRIAGE_DOCS:
        flat = _flat(_triage_doc(which)).lower()
        assert re.search(r"commit, (a )?push", flat), which
        assert "not approve" in flat or "not approved" in flat, which


def test_triage_promotes_backlog_only_after_the_owners_yes():
    flat = _flat(_skill("triage"))
    assert re.search(r'"Promote to dct" \(recommended\) — its preview: the screen', flat)
    assert "Neither deciding nor closing creates an item by itself" in flat


def _call_args(text: str, tool: str) -> list[str]:
    """The raw argument text of every `tool(…)` call in `text` (flattened)."""
    flat = _flat(text)
    out = []
    for m in re.finditer(r"\b(?:mcp__dct__)?" + tool + r"\(", flat):
        depth, i = 1, m.end()
        while i < len(flat) and depth:
            depth += {"(": 1, ")": -1}.get(flat[i], 0)
            i += 1
        out.append(flat[m.end():i - 1])
    return out


@pytest.mark.parametrize("which", TRIAGE_DOCS)
def test_triage_acceptance_passes_the_digest_of_the_page_the_owner_saw(which):
    """K-32: every acceptance names expected_digest, and the workflow says
    where it comes from — the digest recorded for the published page — and
    that a fresh one is never used."""
    text = _triage_doc(which)
    calls = _call_args(text, "accept_suggestions")
    assert calls, which
    for args in calls:
        assert "expected_digest=" in args and "expected_by=" in args, (which, args)
    flat = _flat(text)
    assert re.search(r"never a fresh one", flat, re.IGNORECASE), which
    assert "digest=<hex>" in flat, which  # the prefill records what the build printed
    for command in _cli_commands(text) if which != "codex" else []:
        if command.startswith("dct triage accept"):
            assert "--expected-digest" in command, (which, command)


@pytest.mark.parametrize("which", TRIAGE_DOCS)
def test_triage_close_promotes_only_the_closing_cycles_unlinked_backlog(which):
    """K-35: the backlog listing at close is scoped to the closing cycle and
    complete (limit=0); a finding already linked to an item is skipped."""
    backlog = [a for a in _call_args(_triage_doc(which), "list_findings")
               if 'decision="backlog"' in a]
    assert backlog, which
    for args in backlog:
        assert re.search(r"\bcycle_id=<[^>]*\bcycl", args), (which, args)
        assert "project=<slug>" in args and "limit=0" in args, (which, args)
    assert "item_id" in _flat(_triage_doc(which)), which


@pytest.mark.parametrize("which", TRIAGE_DOCS)
def test_triage_close_needs_the_owners_answers_and_promises_no_fix(which):
    """K-41: no close without the owner's recorded answers and an empty
    `undecided`; discuss stays open in substance; a closed triage is not a
    done fix; open fix / verify findings get an explicit follow-up; skipped
    cards are reported; descriptions follow the conversation's language."""
    flat = _flat(_triage_doc(which)).lower()
    assert re.search(r"close only after (a real owner step|the owner's recorded)", flat), which
    assert "never close on" in flat or "never on proposals alone" in flat, which
    assert "open in substance" in flat, which
    assert re.search(r"(does not|it does not) mean any fix is done", flat), which
    assert re.search(r"follow-up[^.]*(every|each) open fix / verify finding|"
                     r"every open fix / verify finding[^.]*follow-up", flat), which
    assert "skipped" in flat, which
    assert "language of the conversation" in flat, which


@pytest.mark.parametrize("which", TRIAGE_DOCS)
def test_triage_purpose_check_keeps_the_reviewers_values_visible(which):
    """dogfood-930 K-2 (rubric §3): the purpose and use check may lower O and
    drop `security`, but the card's context keeps the reviewer's original O
    and type and the reason for the change — the owner decides on a card
    whose correction he can see."""
    flat = _flat(_triage_doc(which))
    assert "trust model" in flat, which
    assert "the reviewer's original O and type" in flat, which
    assert "the reason for the change" in flat, which


@pytest.mark.parametrize("which", TRIAGE_DOCS)
def test_triage_page_carries_the_plain_language_layer(which):
    """#988: every version of a triage page (open, prefill, closed) is
    published with `plain.json` beside it when the template reads it — its
    shape, its place and the copy beside the page are named — and the layer
    is a reading aid that changes no card, state or generated text."""
    flat = _flat(_triage_doc(which))
    assert "plain.json" in flat, which
    assert '{by, date, cards: {"K-n": {title, problem | was + fix, opts: {a: …}, codex, amends}}}' \
        in flat, which
    assert "plain-<safe code>.json" in flat, which
    assert re.search(r"`--plain <the cycle's plain file>`[^.]*copies it as `plain\.json`"
                     r" beside the page", flat), which
    assert "writes nothing, the page included" in flat, which
    assert re.search(r"every publish[^.]*\(open, prefill, closed\)", flat), which
    assert "a reading aid, never a decision" in flat.lower(), which
    assert "the ledger stays the source" in flat, which


def test_triage_skill_publishes_the_plain_layer_through_artifact_files():
    """#988, Claude Code host: the layer travels as the Artifact tool's
    `files` parameter, passed again on every publish."""
    flat = _flat(_skill("triage"))
    assert '`files: {"plain.json": <the copy beside the page>}`' in flat


@pytest.mark.parametrize("which", TRIAGE_DOCS)
def test_triage_build_writes_cards_json_beside_the_page(which):
    """Owner decision 2026-10-21 (K-4 a): every build writes cards.json beside
    the page — the bytes `dct triage export` prints (JSON; `--json` no longer
    changes anything, #931); no agent works from the HTML."""
    flat = _flat(_triage_doc(which))
    assert "the bytes `dct triage export` prints" in flat, which
    assert "`dct triage export --json`" not in flat, which
    assert "never the HTML" in flat, which
    assert "One page per directory" in flat, which
    assert "`cards.json` beside the page" in flat, which


@pytest.mark.parametrize("which", TRIAGE_DOCS)
def test_triage_every_proposer_reads_the_blind_export(which):
    """triage-lanes-final K-60 (a): every proposer is a voice counted in
    agreement, so a consultant reads the blind export like the counter-model;
    proposals built from cards.json (recommendation, class, option rationale,
    other voices) are never recorded."""
    flat = _flat(_triage_doc(which))
    assert "`cards.json` is what a consultant reads" not in flat, which
    assert "`cards.json` beside the page (a consultant)" not in flat, which
    assert "Every proposer is a voice counted in agreement, so its input is the blind export" \
        in flat, which
    assert "Proposals an agent built from `cards.json` or the page are never recorded" \
        in flat, which
    assert re.search(r"withdraw its label[^.]*non-blind input", flat), which


@pytest.mark.parametrize("which", TRIAGE_DOCS)
def test_triage_prepare_publishes_the_page_once_after_dependencies(which):
    """triage-lanes-final K-61 (a): inside prepare, prefill only records the
    proposals and hands control back; the page is published once, after the
    dependencies and markers, never in the middle of the preparation."""
    flat = _flat(_triage_doc(which))
    assert "records them through **prefill** under its own label" not in flat, which
    assert "recorded with **prefill** steps 1 and 2 only" in flat, which
    assert "The page is built and published once, after step 4" in flat, which
    assert "Called from **prepare**" in flat and "prefill ends here" in flat, which
    assert "re-submits under its own label through **prefill** steps 1 and 2" in flat, which


@pytest.mark.parametrize("which", TRIAGE_DOCS)
def test_triage_sustained_verify_without_a_new_premise_goes_to_the_page(which):
    """triage-lanes-final K-62 (b): a finding is verified again only when a
    voice names a new premise or a condition not yet checked; a verify kept
    on the same evidence is a position on the page, so verification ends."""
    flat = _flat(_triage_doc(which))
    assert "starts a new verification only when its note names a new premise or a " \
        "condition the recorded verification did not check" in flat, which
    assert "a verify sustained on the same evidence is that voice's position and goes to " \
        "the page as one" in flat, which


@pytest.mark.parametrize("which", TRIAGE_DOCS)
def test_triage_owner_answer_is_required_only_with_a_live_card(which):
    """triage-lanes-final K-63 (b): the core closes a cycle with no live card
    without an owner answer; the workflow requires one only when the cycle
    has at least one live card."""
    flat = _flat(_triage_doc(which))
    assert "never close a cycle no owner answer reached" not in flat, which
    assert "When the cycle has at least one live card" in flat, which
    assert "A cycle with no live card needs no answer to close" in flat, which


@pytest.mark.parametrize("which", TRIAGE_DOCS)
def test_triage_asks_again_only_for_undecided_not_skipped(which):
    """triage-lanes-final K-64 (a): a skipped line may keep a decision
    recorded earlier; only the ack's `undecided` is asked again, the skipped
    lines are reported on their own, and a rebuilt page shows the recorded
    decisions."""
    flat = _flat(_triage_doc(which))
    assert "(they still need the owner's answer)" not in flat, which
    assert "(the skipped ones included)" not in flat, which
    assert "an open page does not show partial decisions" not in flat, which
    assert "`skipped` is not the list of cards still to answer" in flat, which
    assert "ask again only for the K-n in `undecided`" in flat, which
    assert "a rebuilt page marks each card decided in the ledger with its recorded position" \
        in flat, which


# --- /triage lanes (#1152): the flow before the owner sees the page ----------


@pytest.mark.parametrize("which", TRIAGE_DOCS)
def test_triage_prose_names_no_page_constant(which):
    """#931: the page data is one JSON block the build emits; the template's
    JS constants are its own aliases of that block, so the workflow never
    depends on their declarations (nor checks `const CLOSED = null;`) and
    reads the exported data instead."""
    text = _triage_doc(which)
    for name in re.findall(r"\b(?:CARDS|SUGGESTED|CLOSED|STRINGS|STORAGE_KEY)\b", text):
        pytest.fail(f"{which}: names the page constant {name}")
    assert "node --check" not in text, which
    flat = _flat(text)
    assert "its `closed` is null and its `digest` equals the printed one" in flat, which


@pytest.mark.parametrize("which", TRIAGE_DOCS)
def test_triage_page_build_output_is_quoted_as_the_cli_prints_it(which):
    flat = _flat(_triage_doc(which))
    assert "`<out>: <n> cards, closed=<yes|no>, digest=<hex>`" in flat, which
    assert "`<dir>/cards.json: cards export, <n> cards`" in flat, which
    assert "`<dir>/cards-blind.json: blind export, <n> cards`" in flat, which
    assert "suggested=<by>" not in flat, which


@pytest.mark.parametrize("which", TRIAGE_DOCS)
def test_triage_keeps_one_position_per_finding(which):
    """Rubric §3: findings are never grouped into a joint position; only a
    duplicate fingerprint merges; a shared fix site is a marker per card."""
    flat = _flat(_triage_doc(which))
    assert "**One finding = one position:** findings are never grouped" in flat, which
    assert "only duplicates (the same fingerprint) are merged" in flat, which
    assert re.search(r"`same_fix`[^.]*a marker on each card, never a joint decision", flat), which


@pytest.mark.parametrize("which", TRIAGE_DOCS)
def test_triage_verifies_uncertain_findings_before_any_proposal_counts(which):
    flat = _flat(_triage_doc(which))
    assert "is checked BEFORE any proposal counts — read-only" in flat, which
    assert "a time-boxed failing test kept outside the tree" in flat, which
    assert "No production code changes" in flat, which
    assert "makes every current proposal on that finding stale" in flat, which
    assert re.search(r"\*\*When a voice proposes verify\*\*, verify the finding, record the "
                     r"result, then ask every voice again", flat), which


@pytest.mark.parametrize("which", TRIAGE_DOCS)
def test_triage_counter_model_is_another_family_working_blind(which):
    flat = _flat(_triage_doc(which))
    assert "A model of ANOTHER family than the author of the cards" in flat, which
    assert "in a FRESH session" in flat, which
    assert "Its input is the BLIND export" in flat, which
    assert "never `cards.json` and never the page" in flat, which
    assert "Without a counter-model the page shows no lanes and nothing counts as agreed" \
        in flat, which


@pytest.mark.parametrize("which", TRIAGE_DOCS)
def test_triage_runs_one_exchange_round_and_leaves_requirements_to_the_owner(which):
    text = _triage_doc(which)
    flat = _flat(text)
    assert "each side gets the other side's argument ONCE" in flat, which
    assert "A side gives way only by naming the evidence that convinced it" in flat, which
    assert "There is no second round" in flat, which
    assert "A requirement choice (a spec-gap, two requirements in conflict, class decide) " \
        "always goes to the owner, even when every voice agrees" in flat, which
    assert "Omit `reason` when both `dec` and `opt` stay the same" in flat, which
    assert "first proposal against the card’s `baseline`" in flat, which
    assert "card-specific evidence in `note`" in flat, which
    coordinator = [a for a in _call_args(text, "suggest_findings") if 'role="coordinator"' in a]
    assert coordinator and all("reason" in a for a in coordinator), which
    annotations = _call_args(text, "annotate_findings")
    assert any("difference" in a and "exchange" in a for a in annotations), which


@pytest.mark.parametrize("which", TRIAGE_DOCS)
def test_triage_records_dependencies_and_one_spot_check(which):
    flat = _flat(_triage_doc(which))
    assert "A FULL REPLACE: pass the whole set every time" in flat, which
    assert "Exactly one agreed finding (`agreed` in the export) gets `spot: true`" in flat, which


@pytest.mark.parametrize("which", TRIAGE_DOCS)
def test_triage_chat_summary_reports_lanes_not_cards(which):
    flat = _flat(_triage_doc(which))
    assert "the count per lane" in flat, which
    assert "one line per dispute" in flat, which
    assert "one line per requirement choice" in flat, which
    assert "the spot-check position" in flat, which
    assert "Never a second set of cards" in flat, which


@pytest.mark.parametrize("which", TRIAGE_DOCS)
def test_triage_transcribes_files_instead_of_re_emitting_cards(which):
    flat = _flat(_triage_doc(which))
    assert "never transcribed card by card into a tool call" in flat, which
    assert "`dct triage record <code> --project <slug> --from-file <file> --json`" in flat, which
    assert "`dct triage suggest <code> --project <slug> --from-file <file> --by <proposer>`" \
        in flat, which
    assert "Only when the host refuses the CLI call" in flat, which


@pytest.mark.parametrize("which", TRIAGE_DOCS)
def test_triage_decides_and_closes_as_the_ledger_now_does(which):
    """Lanes §6-§7 and D8 / D9: a version 2 text is bound to its page's
    digest, the acceptance takes only fully agreed findings, the close
    records the unanswered as left open, an older client's proposal is
    submitted again, and a silent participant is withdrawn."""
    flat = _flat(_triage_doc(which))
    assert "it is refused when the cycle changed since that page was built — rebuild" in flat, which
    assert "It accepts ONLY the agreed findings" in flat, which
    assert "`incomplete` (a voice has no current position) or `not_agreed`" in flat, which
    assert re.search(r"undecided is recorded as `discuss` with basis `left_open`", flat), which
    assert "submitted again with the current client" in flat, which
    assert "withdrawn with its reason" in flat, which


@pytest.mark.parametrize("which", TRIAGE_DOCS)
def test_triage_paste_arrives_as_a_chat_message(which):
    """#932: a dialog's free-text field joins the lines of the pasted text,
    which the parser then refuses; the dialog asking how to close names the
    chat-message channel."""
    flat = _flat(_triage_doc(which))
    assert "The owner's decision text arrives as an ordinary chat message — never through " \
        "a dialog's free-text field" in flat, which
    assert re.search(r"that asks how to close names that channel[^.]*\"paste the page's "
                     r"decision text as a normal chat message\"", flat), which


@pytest.mark.parametrize("which", TRIAGE_DOCS)
def test_triage_topic_is_a_short_name(which):
    """#933: the topic becomes the page title and the decision text's first
    line; the detail of what was reviewed goes into scope."""
    flat = _flat(_triage_doc(which))
    assert "`topic` a short name of what was reviewed, a few words" in flat, which
    assert "it becomes the page title and the first line of the decision text" in flat, which
    assert "`scope` holds the detail" in flat, which


def test_existence_shortcut_is_available_before_the_listing_workflow():
    from dct.mcp.server import _INSTRUCTIONS

    root = Path(__file__).resolve().parents[1]
    contract = 'get_context_snapshot(include="recent_changes", since="all")'
    for text in (_skill("track-list"),
                 (root / "dct/assets/codex-track-list.md").read_text(encoding="utf-8"),
                 (root / "docs/assistant-fallbacks.md").read_text(encoding="utf-8")
                 .split("## `/track-list` fallback")[1]):
        first = text.split("Step 1: Parse user intent")[0]
        assert contract in first and "recent_changes.items_changed.rows" in first
    assert contract in _INSTRUCTIONS
