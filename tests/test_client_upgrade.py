"""Claude hook files and links carried over from an earlier dct release.

Contract:
- A hook copy without an ownership record is replaced only when its bytes are
  exactly what a release shipped under that name. A familiar name or location
  proves nothing; edited files and hard links stay untouched.
- A current file or direct link without a record is adopted, so the next
  release or a package move can refresh it.
- An unproven file is reported with a manual step that ends the repair loop:
  a repair alone would preserve it again.
"""

import hashlib
import json
import os
import re
import shutil
from pathlib import Path

import pytest

from dct import assets
from dct.integrations import claude, manager

AUTOSCAN = "dct-plan-autoscan.sh"
LIBRARY = "dct-changelog-count.lib.sh"

# The exact bytes v1.8.1 shipped. Kept as literals: deriving them from the
# current package would stop testing the upgrade at the next hook change.
AUTOSCAN_1_8_1 = r"""#!/usr/bin/env bash
# dct-plan-autoscan.sh — PostToolUse hook for Claude Code.
#
# Rescans plan-like markdown files (plans, specs, ADRs, roadmaps, backlogs,
# retros) after an Edit/Write/MultiEdit. Runs in the background so the user
# never waits. Handles brand-new plans (ULID injection on first save) and
# re-sync of already-tracked plans.
#
# Follows the five hook rules from dct docs/hooks.md:
#   1. No interactive prompts (non-interactive only).
#   2. Consume stdin (Claude Code hooks supply JSON there).
#   3. Graceful when deps missing (command -v dct / jq).
#   4. Exit codes meaningful: 0 = pass-through, non-zero avoided.
#   5. No message-content inspection needed here (not a commit hook).
set -euo pipefail

# Rule 2: consume stdin even if we partially inspect it.
input=$(cat)

# Rule 3: graceful on missing deps — dct or jq absent means no-op.
command -v dct >/dev/null || exit 0
command -v jq  >/dev/null || exit 0

# Extract tool name + file path from the JSON payload CC hooks pass.
tool=$(echo "$input" | jq -r '.tool_name // empty' 2>/dev/null || true)
file=$(echo "$input" | jq -r '.tool_input.file_path // empty' 2>/dev/null || true)

# Only trigger on edit/write-style tools.
case "$tool" in
    Edit|Write|MultiEdit) ;;
    *) exit 0 ;;
esac

# Only act on .md files matching our discovery patterns.
case "$file" in
    */docs/plans/*.md|*/docs/specs/*.md|*/docs/adr/*.md|*/docs/retros/*.md) ;;
    */ROADMAP.md|*ROADMAP.md|*/TODOS.md|*TODOS.md|*/FUTURE.md|*FUTURE.md) ;;
    */BACKLOG.md|*BACKLOG.md) ;;
    *) exit 0 ;;
esac

# Must exist (edit may have been rejected / the file was deleted).
[ -f "$file" ] || exit 0

# Fire-and-forget: detach a background rescan, log to a unique temp file so
# parallel hook invocations don't clobber each other. The `disown` is key —
# without it, the hook would block until the subprocess exits, defeating the
# whole point of the background pattern.
log_dir="${TMPDIR:-/tmp}"
log="${log_dir%/}/dct-rescan-$(date +%s)-$$.log"
nohup dct plan rescan "$file" --quiet --resolve-uncertain >"$log" 2>&1 &
disown

exit 0
""".encode()

LIBRARY_1_8_1 = r"""# dct shared hook library — NOT a hook (never wired into settings).
# Sourced by check-changelog.sh (blocking PreToolUse guard) and
# check-changelog-on-stop.sh (non-blocking Stop reminder): ONE source of the
# branch detection, the per-branch changelog count with its older-CLI
# fallback, and the guidance text (#801, K-33, K-48). Each hook keeps its OWN
# failure policy — this file only reports what happened, it never exits.
#
# It also holds the ONE changelog-exemption policy of both hooks (K-59), so a
# doc/meta file can never be exempt in one hook and not in the other.
#
# Installed next to the hooks under the same name (symlink, or a copy where
# symlinks are unavailable); a symlinked hook also finds it next to its real
# path inside the package. Bash 3.2 compatible (macOS /bin/bash).

# dct_changelog_app_files
#   Filter: reads changed repo-relative paths (one per line) on stdin and
#   prints those that need a changelog entry — everything except the
#   docs/tests/config/meta files below. Pure shell + grep: no dct, no Python,
#   so a hook can take its exempt-only fast exit before any cold start.
#   AGENTS.md is the canonical project instruction file; CLAUDE.md and
#   CLAUDE.local.md stay exempt for the dct users' projects that use them.
#   Empty lines are dropped; the exit status is always 0.
dct_changelog_app_files() {
  grep -vE '^$|^\.(claude|github|cursor|vscode|gstack)/|^docs/|^scripts/|^tests/|^test_|conftest\.py$|AGENTS\.md$|CLAUDE\.md$|CLAUDE\.local\.md$|README\.md$|LICENSE|\.gitignore$|^changelog|^CHANGELOG|^VERSION$|pyproject\.toml$|Cargo\.toml$|package\.json$|biome\.json$|Dockerfile|docker-compose' || true
}

# dct_changelog_count PROJECT
#   Counts unreleased changelog entries that may satisfy a commit on the
#   current branch. Sets three globals:
#     DCT_CL_BRANCH   — current branch name, empty on detached HEAD / no git
#     DCT_CL_COUNT    — non-negative integer, or EMPTY when no count could be
#                       obtained (dct or its database broken) — the caller
#                       applies its own failure policy
#     DCT_CL_FALLBACK — 0: per-branch count (`--branch=<b> --include-unbranched`:
#                       this branch + unbranched + server-detected entries,
#                       the K-36 contract lives in core); 1: project-wide count
#                       (detached HEAD, or an older CLI rejected --branch)
#   The count is a gate, never proof that an entry describes the staged
#   change — trailer selection works from the final staged diff (K-36).
#   The branch is passed as ONE `--branch=<value>` word, so a name starting
#   with `-` can never be parsed as an option, and an empty --branch is never
#   passed (K-33).
dct_changelog_count() {
  local project="$1" count=""
  DCT_CL_BRANCH=$(git branch --show-current 2>/dev/null)
  DCT_CL_FALLBACK=0
  if [ -n "$DCT_CL_BRANCH" ]; then
    count=$(dct clog count --project="$project" --branch="$DCT_CL_BRANCH" --include-unbranched 2>/dev/null)
  fi
  case "$count" in
    ''|*[!0-9]*)
      DCT_CL_FALLBACK=1
      count=$(dct clog count --project="$project" 2>/dev/null)
      ;;
  esac
  case "$count" in ''|*[!0-9]*) count="" ;; esac
  DCT_CL_COUNT=$count
}

# dct_changelog_guidance
#   Prints (no trailing newline) what to do about a missing entry, worded for
#   the path dct_changelog_count actually took. Only the per-branch path
#   mentions other branches and offers the metadata move. The command is a
#   TEMPLATE: `<ENTRY_ID>` is explicitly marked as text to replace (pasted
#   unedited, bash refuses the `<` redirection and runs nothing, K-65); its
#   branch argument is quoted WHOLE with `printf %q`, because agents paste
#   this text into a shell and Git allows `;`, `$(...)` and backticks in
#   branch names (K-33).
dct_changelog_guidance() {
  local arg
  if [ "$DCT_CL_FALLBACK" = 0 ] && [ -n "$DCT_CL_BRANCH" ]; then
    arg=$(printf '%q' "--branch=$DCT_CL_BRANCH")
    printf '%s' "No unreleased entry on branch '$DCT_CL_BRANCH' (this branch, unbranched and server-detected entries count; entries written on other branches do not). Only if an existing entry describes THIS specific change, move it here — replace <ENTRY_ID> with the number of that entry first (the line does not run as is): dct clog update <ENTRY_ID> $arg — otherwise add a new entry with /clog."
  elif [ -n "$DCT_CL_BRANCH" ]; then
    printf '%s' "No unreleased entry in the whole project (this dct CLI could not count per branch, so the project-wide count was used). Add a new entry with /clog."
  else
    printf '%s' "No unreleased entry in the whole project (no branch is checked out, so the project-wide count was used). Add a new entry with /clog."
  fi
}
""".encode()

RELEASED = {AUTOSCAN: AUTOSCAN_1_8_1, LIBRARY: LIBRARY_1_8_1}


@pytest.fixture
def hooks():
    """The hooks directory of this test's fake home, without any dct record."""
    claude.CLAUDE_HOOKS_DIR.mkdir(parents=True)
    return claude.CLAUDE_HOOKS_DIR


@pytest.fixture
def no_symlinks(monkeypatch):
    def refuse(self, *args, **kwargs):
        raise OSError(1314, "A required privilege is not held by the client")

    monkeypatch.setattr(Path, "symlink_to", refuse)


def install_released_copies(hooks):
    for name, content in RELEASED.items():
        (hooks / name).write_bytes(content)


def package_at(monkeypatch, root):
    """Make the running package live at ``root``."""
    shutil.copytree(assets.hooks_dir(), root / "hooks")
    shutil.copytree(assets.skills_dir(), root / "skills")
    monkeypatch.setattr(claude, "HOOKS_DIR", root / "hooks")
    monkeypatch.setattr(claude, "SKILLS_DIR", root / "skills")


def contents(directory):
    return {entry.name: entry.read_bytes() for entry in directory.iterdir()}


def doctor_row(check):
    return next(row for row in claude.ClaudeIntegration().doctor() if row["check"] == check)


def hook_assets():
    return doctor_row("hook_assets")


# ── copies from an earlier release ───────────────────────────────────────────


@pytest.mark.parametrize("name, digest", [
    (AUTOSCAN, "ca689763a3ff5c7b3e4767e0c1ec74009e55a1e772fb51fbc98155611c6eec13"),
    (LIBRARY, "be4668d7324c669f833f5b1806e2d0e61710aeffcae4ac92519fe7417cd7c9f2"),
])
def test_fixtures_are_the_released_bytes(name, digest):
    """Digests of the shipped files, not of the literals above."""
    assert hashlib.sha256(RELEASED[name]).hexdigest() == digest


@pytest.mark.parametrize("symlinks_available", [True, False])
def test_released_copies_without_a_record_are_refreshed_once(hooks, request, symlinks_available):
    if not symlinks_available:
        request.getfixturevalue("no_symlinks")
    install_released_copies(hooks)

    claude.install_hook()

    for name in RELEASED:
        assert (hooks / name).read_bytes() == (assets.hooks_dir() / name).read_bytes(), name
    assert hook_assets()["status"] == "ok"
    settled = contents(hooks)
    claude.install_hook()
    assert contents(hooks) == settled


def test_repair_wires_every_hook_over_released_copies(hooks, no_symlinks):
    install_released_copies(hooks)

    result = claude.ClaudeIntegration().install_skills()

    assert set(result["wiring"]["added"]) == {spec["script"] for spec in claude.HOOK_WIRING}
    assert hook_assets()["status"] == "ok"


def test_upgrade_leaves_no_failing_asset_over_released_copies(hooks, no_symlinks):
    install_released_copies(hooks)
    claude.CLAUDE_JSON.write_text(json.dumps({"mcpServers": {"dct": {"command": "dct", "args": ["server"]}}}))

    result, = manager.refresh_integrations()

    assert result["client"] == "claude" and result["ok"], result


def test_current_copy_without_a_record_is_refreshed_by_the_next_release(
        hooks, no_symlinks, tmp_path, monkeypatch):
    package_at(monkeypatch, tmp_path / "package")
    source = claude.HOOKS_DIR / AUTOSCAN
    (hooks / AUTOSCAN).write_bytes(source.read_bytes())
    claude.install_hook()

    source.write_bytes(source.read_bytes() + b"# next release\n")
    claude.install_hook()

    assert (hooks / AUTOSCAN).read_bytes() == source.read_bytes()


@pytest.mark.parametrize("content", [
    AUTOSCAN_1_8_1 + b"# local change\n",
    AUTOSCAN_1_8_1[:-1],
    LIBRARY_1_8_1,
], ids=["edited", "no-final-newline", "another-released-file"])
def test_only_exact_bytes_released_under_that_name_are_replaced(hooks, content):
    (hooks / AUTOSCAN).write_bytes(content)

    claude.install_hook()

    assert not (hooks / AUTOSCAN).is_symlink()
    assert (hooks / AUTOSCAN).read_bytes() == content


def test_hard_linked_released_copy_is_preserved(hooks, tmp_path):
    shared = tmp_path / "shared.sh"
    shared.write_bytes(AUTOSCAN_1_8_1)
    os.link(shared, hooks / AUTOSCAN)

    claude.install_hook()

    assert (hooks / AUTOSCAN).samefile(shared)
    assert shared.read_bytes() == AUTOSCAN_1_8_1


def test_hard_link_with_current_bytes_is_kept_without_advice_or_a_record(
        hooks, no_symlinks, tmp_path, monkeypatch, capsys):
    package_at(monkeypatch, tmp_path / "package")
    source = claude.HOOKS_DIR / AUTOSCAN
    shared = tmp_path / "shared.sh"
    shared.write_bytes(source.read_bytes())
    os.link(shared, hooks / AUTOSCAN)

    claude.install_hook()

    assert (hooks / AUTOSCAN).samefile(shared)
    assert str(hooks / AUTOSCAN) not in capsys.readouterr().out
    # Unlinking the other name later must not turn it into dct's own copy.
    shared.unlink()
    current = source.read_bytes()
    source.write_bytes(current + b"# next release\n")
    claude.install_hook()
    assert (hooks / AUTOSCAN).read_bytes() == current


# ── links after a package move ───────────────────────────────────────────────


@pytest.mark.parametrize("old_location_removed", [False, True])
@pytest.mark.parametrize("recorded", [False, True])
@pytest.mark.parametrize("kind", ["hook", "skill"])
def test_link_refreshed_before_a_package_move_follows_it(
        hooks, tmp_path, monkeypatch, kind, recorded, old_location_removed):
    if kind == "hook":
        refresh, link, relative = claude.install_hook, hooks / AUTOSCAN, Path("hooks", AUTOSCAN)
    else:
        refresh, link, relative = claude.install_skills, claude.CLAUDE_SKILLS_DIR / "track", Path("skills", "track")
    old, new = tmp_path / "old", tmp_path / "new"
    package_at(monkeypatch, old)
    if not recorded:  # as an installer without link records left it
        link.parent.mkdir(parents=True, exist_ok=True)
        link.symlink_to(old / relative)
    refresh()

    package_at(monkeypatch, new)
    if old_location_removed:
        shutil.rmtree(old)
    refresh()

    assert os.readlink(link) == str(new / relative)


def test_link_through_the_users_own_path_is_never_adopted(hooks, tmp_path, monkeypatch):
    package_at(monkeypatch, tmp_path / "old")
    own = tmp_path / "my-hook.sh"
    own.symlink_to(claude.HOOKS_DIR / AUTOSCAN)
    (hooks / AUTOSCAN).symlink_to(own)
    claude.install_hook()

    package_at(monkeypatch, tmp_path / "new")
    claude.install_hook()

    assert os.readlink(hooks / AUTOSCAN) == str(own)


# ── advice that changes the state ────────────────────────────────────────────


@pytest.mark.parametrize("kind", ["file", "hard-link", "link", "dangling-link"])
def test_unproven_hook_gets_a_manual_step_that_ends_the_repair_loop(hooks, tmp_path, capsys, kind):
    hook = hooks / AUTOSCAN
    elsewhere = tmp_path / "elsewhere.sh"
    if kind != "dangling-link":
        elsewhere.write_bytes(AUTOSCAN_1_8_1)
    if kind == "file":
        hook.write_bytes(AUTOSCAN_1_8_1 + b"# local change\n")
    elif kind == "hard-link":
        os.link(elsewhere, hook)
    else:
        hook.symlink_to(elsewhere)

    claude.install_hook()
    printed = capsys.readouterr().out
    row = hook_assets()

    assert row["status"] == "error"
    for advice in (printed, row.get("remedy") or ""):
        assert str(hook) in advice
        assert re.search(r"\bmove\b", advice)
        assert "dct integrate repair claude" in advice
    hook.rename(tmp_path / "kept.sh")
    claude.install_hook()
    assert hook_assets()["status"] == "ok"


def test_skill_link_already_broken_by_a_move_gets_a_manual_step(tmp_path, capsys):
    link = claude.CLAUDE_SKILLS_DIR / "track"
    link.parent.mkdir(parents=True)
    target = tmp_path / "old" / "skills" / "track"
    link.symlink_to(target)

    claude.install_skills()
    printed = capsys.readouterr().out
    row = doctor_row("skills")

    assert os.readlink(link) == str(target)
    assert row["status"] == "error"
    for advice in (printed, row.get("remedy") or ""):
        assert str(link) in advice and str(target) in advice
        assert re.search(r"\bmove\b", advice)
        assert "dct integrate repair claude" in advice
    link.rename(tmp_path / "kept")
    claude.install_skills()
    assert doctor_row("skills")["status"] == "ok"


@pytest.mark.parametrize("state", ["missing", "released"])
def test_repairable_hook_is_not_sent_to_a_manual_step(hooks, state):
    claude.install_hook()
    (hooks / AUTOSCAN).unlink()
    if state == "released":
        (hooks / AUTOSCAN).write_bytes(AUTOSCAN_1_8_1)

    row = hook_assets()
    assert row["status"] == "error" and AUTOSCAN in row["message"]
    assert not re.search(r"\bmove\b", row.get("remedy") or "")

    claude.install_hook()
    assert hook_assets()["status"] == "ok"


# ── documented limits of wiring and uninstall ────────────────────────────────


def test_modified_hook_stops_wiring_before_any_write(hooks, tmp_path):
    (hooks / claude.HOOK_WIRING[-1]["script"]).write_text("# mine\n")
    settings = tmp_path / "settings.json"
    original = json.dumps({"hooks": {}})
    settings.write_text(original)

    with pytest.raises(ValueError, match=re.escape(claude.HOOK_WIRING[-1]["script"])):
        claude.wire_hooks_into_settings(settings)

    assert settings.read_text() == original
    assert list(tmp_path.iterdir()) == [settings]


def test_group_without_a_hooks_field_is_accepted(tmp_path):
    settings = tmp_path / "settings.json"
    settings.write_text(json.dumps({"hooks": {"Stop": [{}]}}))

    result = claude.wire_hooks_into_settings(settings)

    assert set(result["added"]) == {spec["script"] for spec in claude.HOOK_WIRING}


def test_uninstall_leaves_copied_hooks_and_their_record(hooks, no_symlinks):
    claude.install_hook()
    installed = contents(hooks)

    claude.ClaudeIntegration().uninstall()

    assert contents(hooks) == installed


@pytest.mark.parametrize("surface", ["skills", "hook_assets"])
def test_diagnostic_keeps_reporting_when_checking_ownership_fails(monkeypatch, surface):
    def inaccessible(path, copies=None):
        raise PermissionError("no access")

    monkeypatch.setattr(claude, "_unproven", inaccessible)
    rows = {r["check"]: r for r in claude.ClaudeIntegration().doctor()}
    assert {"skills", "hook_assets"} <= rows.keys()
    assert rows[surface]["status"] == "error"
    assert "remedy" not in rows[surface]


def test_diagnostic_skips_unreadable_link_but_keeps_other_advice(hooks, monkeypatch):
    broken = hooks / AUTOSCAN
    broken.symlink_to(hooks / "absent")
    other = hooks / LIBRARY
    other.write_text("custom", encoding="utf-8")
    original = os.readlink

    def inaccessible(path, *args, **kwargs):
        if Path(path) == broken:
            raise PermissionError("link changed")
        return original(path, *args, **kwargs)

    monkeypatch.setattr(os, "readlink", inaccessible)
    row = hook_assets()
    assert row["status"] == "error"
    assert str(other) in row["remedy"]
    assert str(broken) not in row["remedy"]
    assert other.read_text(encoding="utf-8") == "custom"
