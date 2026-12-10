"""Review coverage checker (#1155): only executed, complete, successful window
reads of the log prove that a reviewer read every changed line.

Logs are built in the two real formats — the stderr log of `codex exec` and a
Claude Code transcript (JSONL) — with placeholder paths; the recorded-shape
fixtures under tests/fixtures/review_coverage/ pin the surrounding noise
(header, hooks, Codex diagnostics, bookkeeping entries) the parser must skip.
"""

import json
import shlex
from pathlib import Path

import pytest
from conftest import git, make_git_repo

from dct.workflows import review_coverage as rc
from dct.workflows.review_coverage import (
    WINDOW_MAX_LINES,
    CoverageInputError,
    Target,
    check_coverage,
    parse_log,
)

FIXTURES = Path(__file__).parent / "fixtures" / "review_coverage"
WD = "/tmp/proj-a"
RANGE = "1111111..2222222"


def diff_target(path: str, total: int) -> Target:
    """A diff-shaped target of `total` lines whose every line is unique."""
    header = [f"diff --git a/{path} b/{path}", "index 1111111..2222222 100644",
              f"--- a/{path}", f"+++ b/{path}", f"@@ -1,{total} +1,{total} @@"]
    body = [f"+{path} changed line {i}" for i in range(1, total - len(header) + 1)]
    return Target(path, "diff", tuple((header + body)[:total]))


def file_target(path: str, total: int) -> Target:
    return Target(path, "file", tuple(f"{path} text line {i}" for i in range(1, total + 1)))


def window(target: Target, first: int, last: int) -> list[str]:
    return list(target.lines[first - 1:last])


# ── Codex `codex exec` stderr log ────────────────────────────────────────────


def codex_quote(command: str) -> str:
    if "'" in command and not any(c in command for c in '"$`\\'):
        return f'"{command}"'
    return shlex.quote(command)


def start(command: str, wd: str = WD) -> list[str]:
    return ["hook: PreToolUse", "hook: PreToolUse Completed", "exec",
            f"/bin/zsh -lc {codex_quote(command)} in {wd}"]


def finish(output: list[str], exit_code: int = 0) -> list[str]:
    status = "succeeded" if exit_code == 0 else f"exited {exit_code}"
    return [f" {status} in 12ms:", *output, "", "hook: PostToolUse", "hook: PostToolUse Completed"]


def run_cmd(command: str, output: list[str], exit_code: int = 0, wd: str = WD) -> list[str]:
    return [*start(command, wd), *finish(output, exit_code)]


def codex_log(*blocks: list[str], final: str = "Done.") -> str:
    lines = ["OpenAI Codex v0.0.0", "--------", f"workdir: {WD}", "--------", "user",
             "Review the change.", "hook: SessionStart", "hook: SessionStart Completed"]
    for block in blocks:
        lines += block
    lines += ["codex", *final.split("\n"), "tokens used", "1,234", ""]
    return "\n".join(lines)


def sed_diff(target: Target, first: int, last: int, revisions: str = RANGE) -> list[str]:
    return run_cmd(f"git diff {revisions} -- {target.path} | sed -n '{first},{last}p'",
                   window(target, first, last))


def verdict(text: str, targets: list[Target]) -> dict:
    return check_coverage([parse_log(text, "review.log")], targets)


def row(result: dict, path: str, kind: str = "diff") -> dict:
    return next(r for r in result["targets"] if r["path"] == path and r["kind"] == kind)


def reasons(result: dict, path: str, kind: str = "diff") -> list[str]:
    return [a["reason"] for a in row(result, path, kind)["attempts"] if not a["counted"]]


# ── Claude Code transcript ───────────────────────────────────────────────────


class Transcript:
    def __init__(self) -> None:
        self.entries: list[dict] = []
        self.calls = 0

    def _entry(self, kind: str, content) -> None:
        self.entries.append({"type": kind, "message": {"role": kind, "content": content},
                             "cwd": WD, "isSidechain": True})

    def call(self, name: str, payload: dict, result, is_error: bool = False) -> None:
        self.calls += 1
        call_id = f"toolu_{self.calls:02d}"
        self._entry("assistant", [{"type": "tool_use", "id": call_id, "name": name,
                                   "input": payload}])
        self._entry("user", [{"type": "tool_result", "tool_use_id": call_id,
                              "content": result, "is_error": is_error}])

    def bash(self, command: str, output: list[str], is_error: bool = False) -> None:
        self.call("Bash", {"command": command}, "\n".join(output), is_error)

    def read(self, path: str, target: Target, offset: int, limit: int) -> None:
        numbered = "\n".join(f"{n}\t{target.lines[n - 1]}"
                             for n in range(offset, min(offset + limit - 1, target.total) + 1))
        self.call("Read", {"file_path": path, "offset": offset, "limit": limit},
                  [{"type": "text", "text": numbered}])

    def say(self, text: str) -> None:
        self._entry("assistant", [{"type": "text", "text": text}])

    def text(self) -> str:
        return "\n".join(json.dumps(e) for e in self.entries) + "\n"


# ── the contract: every window, to the end ───────────────────────────────────


def test_every_window_read_proves_the_file():
    app = diff_target("src/app.py", 900)
    result = verdict(codex_log(sed_diff(app, 1, 400), sed_diff(app, 401, 800),
                               sed_diff(app, 801, 900)), [app])
    assert result["proven"] is True
    assert row(result, "src/app.py")["read"] == [[1, 900]]


@pytest.mark.parametrize("windows, missing", [
    ([(1, 400), (801, 900)], [[401, 800]]),
    ([(1, 400), (401, 800)], [[801, 900]]),
    ([(401, 800), (801, 900)], [[1, 400]]),
])
def test_a_missing_window_names_the_file_and_the_lines(windows, missing):
    app = diff_target("src/app.py", 900)
    other = diff_target("src/other.py", 20)
    blocks = [sed_diff(app, a, b) for a, b in windows] + [sed_diff(other, 1, 20)]
    result = verdict(codex_log(*blocks), [app, other])
    assert result["proven"] is False
    assert result["not_covered"] == ["src/app.py"]
    assert row(result, "src/app.py")["missing"] == missing
    assert row(result, "src/other.py")["covered"] is True


def test_last_line_off_by_one():
    app = diff_target("src/app.py", 401)
    short = verdict(codex_log(sed_diff(app, 1, 400)), [app])
    assert row(short, "src/app.py")["missing"] == [[401, 401]]
    to_end = verdict(codex_log(sed_diff(app, 1, 400), run_cmd(
        f"git diff {RANGE} -- src/app.py | sed -n '401,$p'", window(app, 401, 401))), [app])
    assert to_end["proven"] is True
    past_end = verdict(codex_log(sed_diff(app, 1, 400), sed_diff(app, 401, 405)), [app])
    assert past_end["proven"] is True


def test_overlapping_windows_merge():
    app = diff_target("src/app.py", 500)
    result = verdict(codex_log(sed_diff(app, 200, 450), sed_diff(app, 1, 250),
                               sed_diff(app, 451, 500)), [app])
    assert row(result, "src/app.py")["read"] == [[1, 500]]
    assert result["proven"] is True


def test_an_empty_diff_is_covered_without_reads_and_no_target_is_not_proven():
    empty = Target("src/empty.py", "diff", ())
    assert verdict(codex_log(), [empty])["proven"] is True
    assert verdict(codex_log(sed_diff(diff_target("x.py", 5), 1, 5)), [])["proven"] is False


# ── window size: "at most 400 lines" ─────────────────────────────────────────


def test_a_window_over_400_lines_does_not_count():
    app = diff_target("src/app.py", WINDOW_MAX_LINES + 1)
    result = verdict(codex_log(sed_diff(app, 1, WINDOW_MAX_LINES + 1)), [app])
    assert result["proven"] is False
    assert reasons(result, "src/app.py") == [
        f"a window of {WINDOW_MAX_LINES + 1} lines exceeds {WINDOW_MAX_LINES}"]


def test_an_explicit_window_end_counts_as_requested_an_open_end_as_printed():
    app = diff_target("src/app.py", 300)
    requested = verdict(codex_log(run_cmd(f"git diff {RANGE} -- src/app.py | sed -n '1,500p'",
                                          window(app, 1, 300))), [app])
    assert reasons(requested, "src/app.py") == [
        f"a window of 500 lines exceeds {WINDOW_MAX_LINES}"]
    open_end = verdict(codex_log(run_cmd(f"git diff {RANGE} -- src/app.py | sed -n '1,$p'",
                                         window(app, 1, 300))), [app])
    assert open_end["proven"] is True


def test_a_whole_diff_without_a_window_counts_only_up_to_400_lines():
    small = diff_target("src/small.py", 40)
    big = diff_target("src/big.py", 401)
    result = verdict(codex_log(
        run_cmd(f"git diff {RANGE} -- src/small.py", list(small.lines)),
        run_cmd(f"git diff {RANGE} -- src/big.py", list(big.lines))), [small, big])
    assert row(result, "src/small.py")["covered"] is True
    assert row(result, "src/big.py")["covered"] is False


# ── command forms ────────────────────────────────────────────────────────────


@pytest.mark.parametrize("command", [
    "git diff 1111111..2222222 -- src/app.py | sed -n '1,30p'",
    "git diff 1111111 2222222 -- src/app.py | sed -n '1,30p'",
    "git diff 1111111 -- src/app.py | sed -n '1,30p'",
    "git diff 1111111...2222222 -- src/app.py | sed -n 1,30p",
    "/usr/bin/git -C /tmp/proj-a diff 1111111..2222222 -- src/app.py | sed -n -e '1,15p' -e '16,30p'",
    "git --no-pager -c color.ui=never diff 1111111..2222222 -- ./src/app.py | sed -n '1,30p'",
    "cd /tmp/proj-a/src && git diff 1111111..2222222 -- app.py | sed -n '1,30p'",
])
def test_range_single_base_and_spelled_out_forms_count(command):
    app = diff_target("src/app.py", 30)
    result = verdict(codex_log(run_cmd(command, list(app.lines))), [app])
    assert result["proven"] is True, reasons(result, "src/app.py")


@pytest.mark.parametrize("prefix", [
    "PATH=/opt/tools/bin:$PATH ",
    "LC_ALL=C GIT_PAGER=cat ",
    "env LC_ALL=C ",
])
def test_an_environment_prefixed_command_counts(prefix):
    app = diff_target("src/app.py", 30)
    command = f"{prefix}git diff {RANGE} -- src/app.py 2>/dev/null | sed -n '1,30p'"
    result = verdict(codex_log(run_cmd(command, list(app.lines))), [app])
    assert result["proven"] is True, reasons(result, "src/app.py")


def test_awk_windows_count_with_strict_bounds_taken_literally():
    doc = file_target("docs/guide.md", 60)
    covered = verdict(codex_log(
        run_cmd("awk 'NR>=1 && NR<=30' docs/guide.md", window(doc, 1, 30)),
        run_cmd("awk 'NR>30&&NR<61{print}' docs/guide.md", window(doc, 31, 60))), [doc])
    assert covered["proven"] is True
    strict = verdict(codex_log(
        run_cmd("awk 'NR>=1 && NR<=30' docs/guide.md", window(doc, 1, 30)),
        run_cmd("awk 'NR>30 && NR<60' docs/guide.md", window(doc, 31, 59))), [doc])
    assert row(strict, "docs/guide.md", "file")["missing"] == [[60, 60]]


def test_numbered_reads_count():
    doc = file_target("docs/guide.md", 40)
    numbered = [f"{n:6d}\t{doc.lines[n - 1]}" for n in range(1, 41)]
    result = verdict(codex_log(
        run_cmd("nl -ba docs/guide.md | sed -n '1,20p'", numbered[:20]),
        run_cmd("cat -n docs/guide.md | sed -n '21,40p'", numbered[20:])), [doc])
    assert result["proven"] is True


def test_reads_batched_in_one_command_each_count():
    doc = file_target("docs/guide.md", 40)
    command = "sed -n '1,20p' docs/guide.md; echo -----; sed -n '21,40p' docs/guide.md"
    output = window(doc, 1, 20) + ["-----"] + window(doc, 21, 40)
    assert verdict(codex_log(run_cmd(command, output)), [doc])["proven"] is True


def test_a_multi_line_command_is_parsed_whole():
    doc = file_target("docs/guide.md", 10)
    block = ["exec", "/bin/zsh -lc \"echo start", "sed -n '1,10p' docs/guide.md\" in /tmp/proj-a",
             *finish(["start", *doc.lines])]
    assert verdict(codex_log(block), [doc])["proven"] is True


def test_a_log_from_another_checkout_matches_by_repository_path():
    app = diff_target("src/app.py", 20)
    command = f"git -C /tmp/proj-a-worktree diff {RANGE} -- src/app.py | sed -n '1,20p'"
    result = verdict(codex_log(run_cmd(command, list(app.lines), wd="/tmp/elsewhere")), [app])
    assert result["proven"] is True


def test_reading_the_file_does_not_cover_its_diff():
    app = diff_target("src/app.py", 20)
    result = verdict(codex_log(run_cmd("sed -n '1,20p' src/app.py", list(app.lines))), [app])
    assert result["proven"] is False
    assert reasons(result, "src/app.py") == ["`sed` reads the file, not its diff"]


# ── only executed commands count ─────────────────────────────────────────────


def test_commands_in_prose_or_a_fabricated_coverage_table_do_not_count():
    app = diff_target("src/app.py", 30)
    final = ("I read it with `git diff 1111111..2222222 -- src/app.py | sed -n '1,30p'`.\n"
             "| file | lines read | total |\n|---|---|---|\n| src/app.py | 1-30 | 30 |\n"
             + "\n".join(app.lines))
    thinking = ["thinking", f"git diff {RANGE} -- src/app.py | sed -n '1,30p'", *app.lines]
    result = verdict(codex_log(thinking, final=final), [app])
    assert result["proven"] is False
    assert row(result, "src/app.py")["read"] == []


def test_claude_prose_and_coverage_table_do_not_count():
    app = diff_target("src/app.py", 30)
    transcript = Transcript()
    transcript.say(f"Ran `git diff {RANGE} -- src/app.py | sed -n '1,30p'`:\n"
                   + "\n".join(app.lines) + "\n| src/app.py | 1-30 | 30 | COVERED |")
    assert verdict(transcript.text(), [app])["proven"] is False


# ── the read must succeed and be complete ────────────────────────────────────


def test_a_failed_read_does_not_count_even_with_the_lines_in_its_output():
    app = diff_target("src/app.py", 30)
    result = verdict(codex_log(run_cmd(f"git diff {RANGE} -- src/app.py | sed -n '1,30p'",
                                       list(app.lines) + ["fatal: bad object"], exit_code=128)),
                     [app])
    assert result["proven"] is False
    assert reasons(result, "src/app.py") == ["the command failed (exit 128)"]


def test_a_claude_tool_error_does_not_count():
    app = diff_target("src/app.py", 30)
    transcript = Transcript()
    transcript.bash(f"git diff {RANGE} -- src/app.py | sed -n '1,30p'",
                    ["Exit code 2", *app.lines], is_error=True)
    doc = file_target("docs/guide.md", 5)
    transcript.call("Read", {"file_path": f"{WD}/docs/guide.md"}, "File does not exist.",
                    is_error=True)
    result = verdict(transcript.text(), [app, doc])
    assert reasons(result, "src/app.py") == ["the command failed (exit 2)"]
    assert reasons(result, "docs/guide.md", "file") == ["the command failed (exit 1)"]


def test_a_truncated_output_does_not_count():
    app = diff_target("src/app.py", 30)
    result = verdict(codex_log(run_cmd(f"git diff {RANGE} -- src/app.py | sed -n '1,30p'",
                                       window(app, 1, 25))), [app])
    assert result["proven"] is False
    assert reasons(result, "src/app.py") == [
        "the output stops after 25 of the window's 30 lines"]


def test_an_output_saved_to_a_file_shows_only_a_preview():
    app = diff_target("src/app.py", 30)
    transcript = Transcript()
    transcript.bash(f"git diff {RANGE} -- src/app.py | sed -n '1,30p'", [
        "<persisted-output>", "Output too large (40KB). Full output saved to: /tmp/proj-a/o.txt",
        "", "Preview (first 2KB):", *window(app, 1, 5), "</persisted-output>"])
    result = verdict(transcript.text(), [app])
    assert reasons(result, "src/app.py") == [
        "the output went to a file; the log shows only a preview"]


def test_an_output_with_other_content_does_not_count():
    app = diff_target("src/app.py", 30)
    stale = [line.replace("changed", "older") for line in app.lines]
    result = verdict(codex_log(run_cmd("git diff 0000000 -- src/app.py | sed -n '1,30p'",
                                       stale)), [app])
    assert result["proven"] is False


@pytest.mark.parametrize("command", [
    "git diff 1111111..2222222 -- src/app.py | head -n 30",
    "git diff 1111111..2222222 -- src/app.py | tail -n 30",
    "git diff 1111111..2222222 -- src/app.py | cut -c1-200",
    "git diff 1111111..2222222 --stat -- src/app.py",
    "git diff --numstat 1111111..2222222 -- src/app.py",
    "git diff --name-only 1111111..2222222 -- src/app.py",
    "git diff 1111111..2222222 -- src/app.py | grep -v '^$'",
    "git diff 1111111..2222222 -- src/app.py src/other.py | sed -n '1,30p'",
    "head -n 30 src/app.py",
])
def test_cut_off_and_summary_forms_never_count(command):
    app = diff_target("src/app.py", 30)
    result = verdict(codex_log(run_cmd(command, list(app.lines))), [app])
    assert result["proven"] is False
    assert reasons(result, "src/app.py")


@pytest.mark.parametrize("command, cut", [
    ("git diff 1111111..2222222 -- src/app.py | head -n 5", "head"),
    ("git diff 1111111..2222222 -- src/app.py | sed -n '1,30p' | tail -n 5", "tail"),
    ("git diff 1111111..2222222 -- src/app.py | cut -c1-80", "cut"),
    ("rg -n main src/app.py | head -n 3", "head"),
    ("tail -n 5 src/app.py", "tail"),
    ("sed -n '1,400p' src/app.py | head", "head"),
    ("cat src/app.py | cut -c1-20", "cut"),
    ("nl -ba src/app.py | tail -n 5", "tail"),
    ("git show HEAD:src/app.py | head", "head"),
    ("git show HEAD -- src/app.py | head", "head"),
    ("git -C /tmp/proj-a log -p -- src/app.py | head -n 20", "head"),
])
def test_cutting_the_output_of_a_file_under_review_voids_it_even_when_fully_read(command, cut):
    app = diff_target("src/app.py", 30)
    result = verdict(codex_log(sed_diff(app, 1, 30), run_cmd(command, window(app, 1, 5))), [app])
    assert row(result, "src/app.py")["read"] == [[1, 30]]
    assert row(result, "src/app.py")["covered"] is False
    assert f"output cut by `{cut}`" in reasons(result, "src/app.py")
    assert f"output cut by `{cut}`" in rc.render_table(result)


@pytest.mark.parametrize("command", [
    "git diff --stat 1111111..2222222 -- src/app.py",
    "git diff --stat 1111111..2222222 | head -n 20",
    "git log --oneline -- src/app.py | head -n 5",
    "git show --stat HEAD -- src/app.py | head -n 5",
    "git diff 1111111..2222222 -- src/app.py | wc -l",
])
def test_an_overview_that_prints_no_content_does_not_void(command):
    app = diff_target("src/app.py", 30)
    result = verdict(codex_log(run_cmd(command, ["2 files changed"]), sed_diff(app, 1, 30)), [app])
    assert result["proven"] is True


def test_a_line_count_is_not_a_read():
    app = diff_target("src/app.py", 30)
    result = verdict(codex_log(run_cmd(f"git diff {RANGE} -- src/app.py | sed -n '$='",
                                       list(app.lines))), [app])
    assert result["proven"] is False


def test_a_heredoc_body_is_not_a_command():
    doc = file_target("docs/guide.md", 10)
    command = ("python3 - <<'EOF'\nprint(open('docs/guide.md').read())\n"
               "sed -n '1,10p' docs/guide.md\nEOF")
    assert verdict(codex_log(run_cmd(command, list(doc.lines))), [doc])["proven"] is False


# ── parallel commands: each output belongs to its own command ────────────────


def test_parallel_outputs_in_completion_order_pair_with_their_own_commands():
    app = diff_target("src/app.py", 900)
    starts = [start(f"git diff {RANGE} -- src/app.py | sed -n '{a},{b}p'")
              for a, b in ((1, 400), (401, 800), (801, 900))]
    outputs = [finish(window(app, a, b)) for a, b in ((801, 900), (401, 800), (1, 400))]
    result = verdict(codex_log(*starts, *outputs), [app])
    assert result["proven"] is True


def test_a_failed_parallel_read_stays_unread_while_its_neighbour_counts():
    app = diff_target("src/app.py", 800)
    result = verdict(codex_log(
        start(f"git diff {RANGE} -- src/app.py | sed -n '1,400p'"),
        start(f"git diff {RANGE} -- src/app.py | sed -n '401,800p'"),
        finish(window(app, 401, 800)),
        finish(["fatal: unable to read 2222222"], exit_code=128)), [app])
    assert row(result, "src/app.py")["read"] == [[401, 800]]
    assert row(result, "src/app.py")["missing"] == [[1, 400]]


NOT_ASSIGNABLE = "not assignable"


def test_an_output_longer_than_every_parallel_window_counts_for_none():
    doc = file_target("docs/guide.md", 60)
    result = verdict(codex_log(
        start("sed -n '1,30p' docs/guide.md"),
        start("sed -n '31,60p' docs/guide.md"),
        finish(list(doc.lines)),
        finish(["sed: docs/guide.md: Permission denied"], exit_code=1)), [doc])
    assert row(result, "docs/guide.md", "file")["read"] == []
    assert all(r.startswith(NOT_ASSIGNABLE) for r in reasons(result, "docs/guide.md", "file"))
    assert result["proven"] is False


def test_an_output_longer_than_every_window_counts_for_none_when_the_log_ends_mid_group():
    doc = file_target("docs/guide.md", 60)
    result = verdict(codex_log(
        start("sed -n '1,30p' docs/guide.md"),
        start("sed -n '31,60p' docs/guide.md"),
        finish(list(doc.lines)),
        start("sed -n '31,60p' docs/guide.md")), [doc])
    assert row(result, "docs/guide.md", "file")["read"] == []


def test_a_failed_window_is_not_credited_with_a_parallel_whole_diff():
    app = diff_target("src/app.py", 800)
    result = verdict(codex_log(
        start(f"git diff {RANGE} -- src/app.py | sed -n '1,400p'"),
        start(f"git diff {RANGE} -- src/app.py"),
        finish(list(app.lines)),
        finish(["fatal: bad revision"], exit_code=128),
        sed_diff(app, 401, 800)), [app])
    assert row(result, "src/app.py")["missing"] == [[1, 400]]
    assert NOT_ASSIGNABLE in " ".join(reasons(result, "src/app.py"))


def test_a_window_without_a_result_is_not_credited_with_a_later_floating_output():
    app = diff_target("src/app.py", 800)
    result = verdict(codex_log(
        start(f"git diff {RANGE} -- src/app.py | sed -n '1,400p'"),
        start(f"git diff {RANGE} -- src/app.py"),
        finish(list(app.lines)),
        sed_diff(app, 401, 800)), [app])
    assert row(result, "src/app.py")["read"] == [[401, 800]]
    assert row(result, "src/app.py")["missing"] == [[1, 400]]


def test_a_window_beside_a_command_that_may_print_anything_is_not_assignable():
    app = diff_target("src/app.py", 30)
    result = verdict(codex_log(
        start(f"git diff {RANGE} -- src/app.py | sed -n '1,30p'"),
        start("python3 tools/dump.py"),
        finish(["done"]),
        finish(list(app.lines))), [app])
    assert result["proven"] is False
    assert reasons(result, "src/app.py")[0].startswith(NOT_ASSIGNABLE)


def test_a_window_beside_a_line_count_or_another_window_counts():
    app = diff_target("src/app.py", 30)
    other = diff_target("src/other.py", 20)
    result = verdict(codex_log(
        start(f"set -o pipefail; git diff {RANGE} -- src/app.py | sed -n '1,30p'"),
        start(f"git diff {RANGE} -- src/app.py | wc -l"),
        start(f"git diff {RANGE} -- src/other.py | sed -n '1,20p'"),
        finish(["30"]), finish(list(other.lines)), finish(list(app.lines))), [app, other])
    assert result["proven"] is True, reasons(result, "src/app.py")


def test_two_parallel_reads_of_the_same_window_are_not_assignable():
    app = diff_target("src/app.py", 30)
    result = verdict(codex_log(
        start(f"git diff {RANGE} -- src/app.py | sed -n '1,30p'"),
        start(f"git diff {RANGE} -- src/app.py | sed -n '1,30p'"),
        finish(list(app.lines)), finish(list(app.lines))), [app])
    assert result["proven"] is False


def test_a_sequential_command_after_a_parallel_group_is_paired_again():
    app = diff_target("src/app.py", 30)
    result = verdict(codex_log(
        start("wc -l src/app.py"), start("git status --short"),
        finish(["?? notes.txt"]), finish(["      30 src/app.py"]),
        run_cmd(f"git diff {RANGE} -- src/app.py | sed -n '1,30p'", ["error"], exit_code=1)),
        [app])
    windows = [a for a in row(result, "src/app.py")["attempts"] if a["window"]]
    assert [a["reason"] for a in windows] == ["the command failed (exit 1)"]


# ── Claude Code transcripts ──────────────────────────────────────────────────


def test_claude_read_tool_windows_count():
    doc = file_target("docs/guide.md", 60)
    transcript = Transcript()
    transcript.read(f"{WD}/docs/guide.md", doc, 1, 30)
    transcript.read(f"{WD}/docs/guide.md", doc, 31, 30)
    assert verdict(transcript.text(), [doc])["proven"] is True


def test_claude_read_tool_without_limit_over_400_lines_does_not_count():
    doc = file_target("docs/guide.md", 450)
    transcript = Transcript()
    numbered = "\n".join(f"{n}\t{line}" for n, line in enumerate(doc.lines, 1))
    transcript.call("Read", {"file_path": f"{WD}/docs/guide.md"},
                    [{"type": "text", "text": numbered}])
    result = verdict(transcript.text(), [doc])
    assert reasons(result, "docs/guide.md", "file") == [
        f"a window of 450 lines exceeds {WINDOW_MAX_LINES}"]


def test_claude_read_of_a_changed_file_does_not_cover_its_diff():
    app = diff_target("src/app.py", 20)
    transcript = Transcript()
    transcript.read(f"{WD}/src/app.py", app, 1, 20)
    result = verdict(transcript.text(), [app])
    assert reasons(result, "src/app.py") == ["the Read tool reads the file, not its diff"]


def test_claude_bash_window_counts_and_trailing_notices_are_ignored():
    app = diff_target("src/app.py", 30)
    transcript = Transcript()
    transcript.bash(f"cd {WD} && git diff {RANGE} -- src/app.py | sed -n '1,30p'",
                    [*app.lines, f"Shell cwd was reset to {WD}"])
    assert verdict(transcript.text(), [app])["proven"] is True


# ── recorded-shape fixtures ──────────────────────────────────────────────────

APP_DIFF = (
    "diff --git a/src/app.py b/src/app.py", "index 1111111..2222222 100644",
    "--- a/src/app.py", "+++ b/src/app.py", "@@ -1,6 +1,7 @@", " import os", "-",
    "+import sys", " ", " def main():", "-    return 0", "+    return run(sys.argv)",
)
UTIL_DIFF = (
    "diff --git a/src/util.py b/src/util.py", "new file mode 100644",
    "index 0000000..3333333", "--- /dev/null", "+++ b/src/util.py", "@@ -0,0 +1,3 @@",
    "+def run(argv):", "+    return len(argv)",
)
GUIDE = tuple(f"Guide line {i}: how proj-a works." for i in range(1, 11))


def test_codex_fixture_proves_executed_reads_and_ignores_the_claimed_table():
    log = parse_log((FIXTURES / "codex-exec.stderr.log").read_text(), "codex.log")
    extra = diff_target("src/extra.py", 20)
    result = check_coverage([log], [Target("src/app.py", "diff", APP_DIFF),
                                    Target("src/util.py", "diff", UTIL_DIFF), extra])
    assert log["format"] == "codex-exec"
    assert len(log["executions"]) == 4
    assert row(result, "src/app.py")["covered"] is True
    assert row(result, "src/util.py")["covered"] is True
    assert result["not_covered"] == ["src/extra.py"]
    assert row(result, "src/extra.py")["attempts"] == []


def test_claude_fixture_counts_reads_and_rejects_the_failed_and_previewed_ones():
    log = parse_log((FIXTURES / "claude-subagent.jsonl").read_text(), "agent.jsonl")
    result = check_coverage([log], [Target("src/app.py", "diff", APP_DIFF),
                                    Target("docs/guide.md", "file", GUIDE),
                                    Target("src/util.py", "diff", UTIL_DIFF)])
    assert log["format"] == "claude-transcript"
    assert len(log["executions"]) == 5
    assert row(result, "src/app.py")["covered"] is True
    assert row(result, "docs/guide.md", "file")["covered"] is True
    assert result["not_covered"] == ["src/util.py"]
    assert reasons(result, "src/util.py") == [
        "the command failed (exit 128)",
        "the output went to a file; the log shows only a preview"]


def test_reads_from_several_logs_add_up():
    app = diff_target("src/app.py", 800)
    first = parse_log(codex_log(sed_diff(app, 1, 400)), "a.log")
    second = parse_log(codex_log(sed_diff(app, 401, 800)), "b.log")
    assert check_coverage([first, second], [app])["proven"] is True


@pytest.mark.parametrize("first_line", [
    {"timestamp": "2026-01-01T00:00:00Z", "type": "session_meta", "payload": {"id": "x"}},
    {"type": "thread.started", "thread_id": "x"},
])
def test_unsupported_codex_jsonl_logs_are_refused(first_line):
    with pytest.raises(CoverageInputError):
        parse_log(json.dumps(first_line) + "\n", "x.jsonl")


@pytest.mark.parametrize("tail", [
    ["exec"],
    ["exec", "/bin/zsh -lc 'git diff 1111111..2222222 -- src/app.py | sed -n 1,30p"],
])
def test_a_log_cut_inside_a_command_is_not_proven_and_names_the_place(tail):
    app = diff_target("src/app.py", 30)
    lines = codex_log(sed_diff(app, 1, 30)).split("\ncodex\n")[0].split("\n") + tail
    where = f"review.log:{len(lines) - len(tail) + 1}"
    result = verdict("\n".join(lines), [app])
    assert row(result, "src/app.py")["covered"] is True
    assert result["proven"] is False
    assert result["incomplete"] == [where]
    rendered = rc.render_table(result)
    assert where in rendered and "RESULT: NOT PROVEN" in rendered


def test_render_table_lists_every_file_and_the_reasons_for_the_uncovered():
    app = diff_target("src/app.py", 30)
    other = diff_target("src/other.py", 10)
    result = verdict(codex_log(sed_diff(app, 1, 30), run_cmd(
        f"git diff {RANGE} -- src/other.py | head -5", window(other, 1, 5))), [app, other])
    text = rc.render_table(result)
    assert "| `src/app.py` | 1-30 | 30 | COVERED |" in text
    assert ("| `src/other.py` | none | 10 | NOT COVERED: missing 1-10; its output was cut |"
            in text)
    assert "output cut by `head`" in text
    assert "re-run the review for: src/other.py" in text
    assert rc.NOTE in text


# ── targets from git and the entry point ─────────────────────────────────────


@pytest.fixture
def repo(tmp_path):
    root = Path(make_git_repo(tmp_path / "proj-a"))
    # The mode change below lives in the index only; the work tree keeps 644.
    git(root, "config", "core.fileMode", "false")
    (root / "src").mkdir()
    (root / "src" / "app.py").write_text("".join(f"line {i}\n" for i in range(1, 501)))
    (root / "src" / "old_name.py").write_text("".join(f"kept {i}\n" for i in range(1, 21)))
    (root / "src" / "gone.py").write_text("bye\n")
    (root / "run.sh").write_text("echo run\n")
    (root / "logo.bin").write_bytes(b"\x00\x01\x02")
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", "base")
    base = git(root, "rev-parse", "HEAD")
    text = (root / "src" / "app.py").read_text().replace("line 250\n", "line 250 changed\n")
    (root / "src" / "app.py").write_text(text + "".join(f"new {i}\n" for i in range(1, 451)))
    git(root, "mv", "src/old_name.py", "src/new_name.py")
    git(root, "rm", "-q", "src/gone.py")
    (root / "logo.bin").write_bytes(b"\x00\x09\x02\x03")
    (root / "src" / "added.py").write_text("print('added')\n")
    git(root, "add", "-A")
    git(root, "update-index", "--chmod=+x", "run.sh")
    git(root, "commit", "-q", "-m", "head")
    return root, base, git(root, "rev-parse", "HEAD")


def full_read_log(targets: list[Target], revisions: str, wd: str) -> str:
    blocks = []
    for target in targets:
        for first in range(1, max(target.total, 1) + 1, WINDOW_MAX_LINES):
            last = first + WINDOW_MAX_LINES - 1
            blocks.append(run_cmd(f"git diff {revisions} -- {target.path} | sed -n '{first},{last}p'",
                                  window(target, first, last), wd=wd))
    return codex_log(*blocks)


@pytest.mark.slow
def test_derive_targets_lists_every_change_with_the_diff_git_prints(repo):
    root, base, head = repo
    targets = {t.path: t for t in rc.derive_targets(str(root), base, head)}
    assert set(targets) == {"logo.bin", "run.sh", "src/added.py", "src/app.py",
                            "src/gone.py", "src/new_name.py", "src/old_name.py"}
    for path, target in targets.items():
        assert target.kind == "diff"
        assert list(target.lines) == git(root, "diff", base, head, "--", path).split("\n")
    assert targets["logo.bin"].binary is True
    assert any(line.startswith("Binary files") for line in targets["logo.bin"].lines)
    assert targets["src/old_name.py"].lines[1] == "deleted file mode 100644"
    assert targets["src/new_name.py"].lines[1] == "new file mode 100644"
    assert targets["run.sh"].lines[1:3] == ("old mode 100644", "new mode 100755")
    assert targets["src/app.py"].total > WINDOW_MAX_LINES


@pytest.mark.slow
def test_run_proves_a_complete_review_and_names_a_skipped_file(repo, tmp_path):
    root, base, head = repo
    targets = rc.derive_targets(str(root), base, head)
    complete = tmp_path / "complete.log"
    complete.write_text(full_read_log(targets, f"{base}..{head}", str(root)))
    code, text = rc.run(logs=[str(complete)], base=base, head=head, root=str(root))
    assert code == rc.EXIT_PROVEN, text
    assert "| `src/app.py` |" in text and "NOT COVERED" not in text
    partial = tmp_path / "partial.log"
    partial.write_text(full_read_log([t for t in targets if t.path != "src/gone.py"],
                                     f"{base} {head}", str(root)))
    code, text = rc.run(logs=[str(partial)], base=base, head=head, root=str(root))
    assert code == rc.EXIT_NOT_PROVEN
    gone = next(t for t in targets if t.path == "src/gone.py").total
    assert f"| `src/gone.py` | none | {gone} | NOT COVERED: missing 1-{gone} |" in text
    assert text.count("NOT COVERED") == 1


@pytest.mark.slow
def test_run_single_base_against_the_work_tree(repo, tmp_path):
    root, _base, head = repo
    (root / "src" / "added.py").write_text("print('edited')\n")
    targets = rc.derive_targets(str(root), head)
    assert [t.path for t in targets] == ["src/added.py"]
    log = tmp_path / "wt.log"
    log.write_text(full_read_log(targets, head, str(root)))
    code, text = rc.run(logs=[str(log)], base=head, root=str(root), as_json=True)
    assert code == rc.EXIT_PROVEN
    payload = json.loads(text)
    assert payload["proven"] is True and payload["range"] == {"base": head, "head": None}


def file_read_log(target: Target, wd: str) -> list[list[str]]:
    return [run_cmd(f"sed -n '{first},{first + WINDOW_MAX_LINES - 1}p' {target.path}",
                    window(target, first, first + WINDOW_MAX_LINES - 1), wd=wd)
            for first in range(1, max(target.total, 1) + 1, WINDOW_MAX_LINES)]


@pytest.mark.slow
def test_an_untracked_file_in_the_work_tree_must_be_read_to_its_end(repo, tmp_path):
    root, _base, head = repo
    (root / "src" / "added.py").write_text("print('edited')\n")
    (root / "src" / "new_module.py").write_text("".join(f"module {i}\n" for i in range(1, 451)))
    (root / ".git" / "info" / "exclude").write_text("*.tmp\n")
    (root / "scratch.tmp").write_text("ignored\n")
    targets = rc.derive_targets(str(root), head)
    assert [(t.path, t.kind) for t in targets] == [("src/added.py", "diff"),
                                                   ("src/new_module.py", "file")]
    module = targets[1]
    assert module.lines == tuple(f"module {i}" for i in range(1, 451))

    diff_only = tmp_path / "diff-only.log"
    diff_only.write_text(full_read_log(targets[:1], head, str(root)))
    code, text = rc.run(logs=[str(diff_only)], base=head, root=str(root))
    assert code == rc.EXIT_NOT_PROVEN
    assert "re-run the review for: src/new_module.py" in text

    both = tmp_path / "both.log"
    blocks = [run_cmd(f"git diff {head} -- src/added.py | sed -n '1,400p'",
                      list(targets[0].lines), wd=str(root)), *file_read_log(module, str(root))]
    both.write_text(codex_log(*blocks))
    code, text = rc.run(logs=[str(both)], base=head, root=str(root))
    assert code == rc.EXIT_PROVEN, text


@pytest.mark.slow
def test_untracked_files_narrow_with_files_and_never_join_a_committed_range(repo):
    root, base, head = repo
    (root / "src" / "new_module.py").write_text("x = 1\n")
    (root / "notes.txt").write_text("draft\n")
    (root / "icon.bin").write_bytes(b"\x89PNG\x00\x01")
    make_git_repo(root / "vendored")
    every = {t.path: t for t in rc.derive_targets(str(root), head)}
    assert set(every) == {"icon.bin", "notes.txt", "src/new_module.py"}
    assert every["icon.bin"].binary is True and every["icon.bin"].total == 0
    narrowed = rc.derive_targets(str(root), head, files=["src/new_module.py"])
    assert [(t.path, t.kind) for t in narrowed] == [("src/new_module.py", "file")]
    by_dir = rc.derive_targets(str(root / "src"), head, files=["."])
    assert [t.path for t in by_dir] == ["src/new_module.py"]
    committed = {t.path for t in rc.derive_targets(str(root), base, head)}
    assert "src/new_module.py" not in committed and "notes.txt" not in committed


@pytest.mark.slow
def test_a_symlink_in_files_names_the_link_not_its_target(tmp_path):
    root = Path(make_git_repo(tmp_path / "proj-a"))
    (root / "target.py").write_text("old target\n")
    (root / "other.py").write_text("other\n")
    (root / "link.py").symlink_to("target.py")
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", "base")
    base = git(root, "rev-parse", "HEAD")
    (root / "target.py").write_text("new target\n")
    (root / "link.py").unlink()
    (root / "link.py").symlink_to("other.py")
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", "head")
    targets = rc.derive_targets(str(root), base, "HEAD", files=["link.py"])
    assert [t.path for t in targets] == ["link.py"]
    assert "+other.py" in targets[0].lines
    through_a_linked_checkout = tmp_path / "checkout-link"
    through_a_linked_checkout.symlink_to(root)
    linked = rc.derive_targets(str(through_a_linked_checkout), base, "HEAD", files=["link.py"])
    assert [t.path for t in linked] == ["link.py"]


@pytest.mark.slow
def test_files_narrow_the_range_relative_to_root(repo):
    root, base, head = repo
    targets = rc.derive_targets(str(root / "src"), base, head, files=["app.py", "../run.sh"])
    assert [t.path for t in targets] == ["run.sh", "src/app.py"]
    by_dir = rc.derive_targets(str(root), base, head, files=["src"])
    assert {t.path for t in by_dir} == {"src/added.py", "src/app.py", "src/gone.py",
                                        "src/new_name.py", "src/old_name.py"}


@pytest.mark.slow
@pytest.mark.parametrize("kwargs, message", [
    ({"files": ["src/unchanged.py"]}, "has no change"),
    ({"files": ["../outside.py"]}, "outside the repository"),
    ({"base": "--output=/tmp/proj-a-x"}, "not a revision"),
    ({"base": "no-such-revision"}, "no-such-revision"),
    ({"head": None, "base": "HEAD"}, "no changed file"),
])
def test_input_errors_exit_2(repo, tmp_path, kwargs, message):
    root, base, head = repo
    log = tmp_path / "r.log"
    log.write_text(codex_log())
    options = {"base": base, "head": head, **kwargs}
    code, text = rc.run(logs=[str(log)], root=str(root), **options)
    assert code == rc.EXIT_USAGE
    assert text.startswith("error: ") and message in text
    assert not Path("/tmp/proj-a-x").exists()


@pytest.mark.slow
def test_an_unreadable_or_unsupported_log_exits_2(repo, tmp_path):
    root, base, head = repo
    code, text = rc.run(logs=[str(tmp_path / "missing.log")], base=base, head=head, root=str(root))
    assert code == rc.EXIT_USAGE and "cannot read the log" in text
    rollout = tmp_path / "rollout.jsonl"
    rollout.write_text(json.dumps({"type": "session_meta", "payload": {}}) + "\n")
    code, text = rc.run(logs=[str(rollout)], base=base, head=head, root=str(root))
    assert code == rc.EXIT_USAGE and "rollout" in text


# ── `dct review coverage` (the CLI adapter) ──────────────────────────────────


def _review_cli(monkeypatch, capsys, *argv):
    from conftest import run_cli

    from dct import cli

    monkeypatch.setattr(cli, "_get_engine",
                        lambda: pytest.fail("review coverage must not open the database"))
    code = 0
    try:
        run_cli(monkeypatch, ["review", "coverage", *argv])
    except SystemExit as exc:
        code = exc.code
    captured = capsys.readouterr()
    return code, captured.out, captured.err


@pytest.mark.slow
def test_the_cli_exits_0_proven_and_1_not_proven_with_the_table_on_stdout(
        repo, tmp_path, monkeypatch, capsys):
    root, base, head = repo
    targets = rc.derive_targets(str(root), base, head)
    complete = tmp_path / "complete.log"
    complete.write_text(full_read_log(targets, f"{base}..{head}", str(root)))
    code, out, err = _review_cli(monkeypatch, capsys, "--log", str(complete), "--base", base,
                                 "--head", head, "--root", str(root))
    assert (code, err) == (rc.EXIT_PROVEN, "")
    assert "| `src/app.py` |" in out and "NOT COVERED" not in out

    partial = tmp_path / "partial.log"
    partial.write_text(full_read_log([t for t in targets if t.path != "src/gone.py"],
                                     f"{base}..{head}", str(root)))
    code, out, _err = _review_cli(monkeypatch, capsys, "--log", str(partial), "--base", base,
                                  "--head", head, "--root", str(root), "--json")
    assert code == rc.EXIT_NOT_PROVEN
    assert json.loads(out)["not_covered"] == ["src/gone.py"]


@pytest.mark.slow
def test_the_cli_exits_2_with_the_error_on_stderr_for_a_missing_log(repo, monkeypatch, capsys):
    root, base, head = repo
    code, out, err = _review_cli(monkeypatch, capsys, "--log", str(root / "no-such.log"),
                                 "--base", base, "--head", head, "--root", str(root))
    assert (code, out) == (rc.EXIT_USAGE, "")
    assert err.startswith("error: ")
