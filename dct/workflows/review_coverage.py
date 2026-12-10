"""Review coverage: prove from a reviewer's log that every changed line was read (#1155).

The coverage contract of a review: the reviewer reads the diff of every
changed file (of an untracked file of the work tree: the file itself) to its
end, in windows of at most WINDOW_MAX_LINES lines, and never cuts output.
Only the log counts: a command quoted in the reviewer's prose or in its own
coverage table is not a read. A window counts only when

  - an EXECUTED command printed it: an `exec` block of a `codex exec` stderr
    log, or a Bash / Read tool call of a Claude Code transcript (JSONL);
  - it is a window form: for a diff, `git diff <revisions> -- <path>` alone
    or piped into `sed -n 'A,Bp'` / `awk 'NR>=A && NR<=B'` (optionally
    through `nl` / `cat -n`); for a file, `sed` / `awk` / `cat` / `nl` or a
    Read tool call (offset / limit);
  - the command succeeded and its output CONTAINS the expected lines of the
    window. The content itself is compared (for a diff: what git prints for
    the range now), so a failed, cut or different read (another base, other
    diff options) never counts, whatever revision syntax the reviewer used;
  - it is at most WINDOW_MAX_LINES lines long (an explicit end as asked).

A target whose content a command cut (`head`, `tail`, `cut`) is not covered,
however much of it was read: the contract forbids cutting output.

Commands a Codex session runs in parallel print their results in completion
order without naming the command: such an output counts for a window only
when the window's command can have printed it and no other command of the
group can (judged by what each prints: its windows' lines, at most its
windows' size). Any other output is not assignable to a window: re-read it
in a command of its own.

Coverage proves what was read, not that it was understood.
"""

from __future__ import annotations

import json
import os
import posixpath
import re
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass, field

from dct.core import gitinfo
from dct.core.text import preview

WINDOW_MAX_LINES = 400
# The Read tool's own default when a call gives no `limit`.
READ_TOOL_DEFAULT_LIMIT = 2000

EXIT_PROVEN = 0
EXIT_NOT_PROVEN = 1
EXIT_USAGE = 2

NOTE = "Coverage proves what was read, not that it was understood."

_COMMAND_PREVIEW_CHARS = 160


class CoverageInputError(ValueError):
    """The check cannot run: a log that cannot be read or is in an unsupported
    format, a failing git read, an invalid revision, or a range that holds no
    (or not the requested) changed files."""


@dataclass(frozen=True)
class Target:
    """One unit the reviewer must read to its end: the diff git prints for
    `path` over the range (kind "diff") or the file itself (kind "file").
    `path` is repository-relative with forward slashes."""

    path: str
    kind: str
    lines: tuple[str, ...]
    binary: bool = False

    @property
    def total(self) -> int:
        return len(self.lines)


@dataclass(eq=False)
class Output:
    """What one executed command printed, as the log shows it. `candidates`:
    the executions that can have printed it — one when the log pairs them,
    the commands of its parallel group started before it otherwise."""

    exit_code: int
    lines: list[str]
    source: str
    position: int
    candidates: list[Execution] = field(default_factory=list)


@dataclass(eq=False)
class Execution:
    """One executed tool call — a shell `command` or a Read tool call
    (`read_tool`: path, offset, limit) — with the outputs that can be its
    own: one when the log pairs them, several for a command that ran in
    parallel with others. Neither `command` nor `read_tool` is set when the
    log holds no complete call (a log cut inside it)."""

    source: str
    position: int
    workdir: str | None
    command: str | None = None
    read_tool: dict | None = None
    outputs: list[Output] = field(default_factory=list)

    @property
    def incomplete(self) -> bool:
        return self.command is None and self.read_tool is None


# ── log parsing ──────────────────────────────────────────────────────────────

_CODEX_RESULT_RE = re.compile(r"^ (?:succeeded|exited (-?\d+)) in \d[\w.]*(?: \d[\w.]*)*:$")
_CODEX_HOOK_RE = re.compile(r"^hook: [A-Z][A-Za-z]*(?: (?:Completed|Failed|Blocked))?$")
# Codex's own diagnostics interleave with everything else on stderr.
_CODEX_DIAGNOSTIC_RE = re.compile(r"^\d{4}-\d\d-\d\dT\S+\s+(?:ERROR|WARN|INFO|DEBUG|TRACE)\b")
_CODEX_BLOCKS = frozenset({"exec", "codex", "thinking", "tokens used"})
_CODEX_SHELL_RE = re.compile(r"^\S+ -l?c (?P<quoted>.*) in (?P<workdir>/.*)$", re.DOTALL)
_CODEX_PLAIN_RE = re.compile(r"^(?P<command>.+) in (?P<workdir>/.*)$", re.DOTALL)
_CLAUDE_EXIT_RE = re.compile(r"^Exit code (-?\d+)")


def parse_log(text: str, name: str = "log") -> dict:
    """The executed commands of one reviewer log.

    Recognised: the stderr log of `codex exec` and a Claude Code transcript
    (JSONL, e.g. a subagent's `agent-<id>.jsonl`). Returns {"name", "format":
    "codex-exec" | "claude-transcript", "executions": [Execution]} in log
    order; `source` of each execution and output is "<name>:<line>".
    CoverageInputError for a Codex session rollout or a `codex exec --json`
    event stream (both JSONL, not supported)."""
    first = next((line.strip() for line in text.split("\n") if line.strip()), "")
    if first.startswith("{"):
        try:
            probe = json.loads(first)
        except ValueError:
            probe = None
        if isinstance(probe, dict):
            kind = str(probe.get("type") or "")
            if "payload" in probe or kind in ("session_meta", "response_item", "event_msg"):
                raise CoverageInputError(
                    f"{name}: a Codex session rollout is not supported; pass the stderr "
                    f"log of `codex exec`")
            if kind.startswith(("thread.", "turn.", "item.")):
                raise CoverageInputError(
                    f"{name}: a `codex exec --json` event stream is not supported; pass "
                    f"the stderr log of `codex exec`")
            return {"name": name, "format": "claude-transcript",
                    "executions": _parse_claude(text, name)}
    return {"name": name, "format": "codex-exec", "executions": _parse_codex(text, name)}


def _codex_marker(line: str, header_done: bool) -> bool:
    return (line in _CODEX_BLOCKS or (not header_done and line == "user")
            or bool(_CODEX_HOOK_RE.match(line)) or line.startswith("web search:"))


def _codex_command(lines: list[str]) -> tuple[str, str] | None:
    """(command, workdir) once `lines` hold the whole `<shell> -lc <quoted> in
    <workdir>` line; None while the quoted command is still open."""
    match = _CODEX_SHELL_RE.match("\n".join(lines))
    if not match:
        return None
    try:
        tokens = _tokenize(match.group("quoted"))
    except ValueError:
        return None
    if len(tokens) != 1 or tokens[0][0] != "word":
        return None
    return tokens[0][1], match.group("workdir")


def _parse_codex(text: str, name: str) -> list[Execution]:
    executions: list[Execution] = []
    waiting: list[Execution] = []
    floating: list[Output] = []
    state = "idle"
    header_done = False
    execution: Execution | None = None
    command_lines: list[str] = []
    output: Output | None = None
    for number, line in enumerate(text.split("\n"), 1):
        if _CODEX_DIAGNOSTIC_RE.match(line):
            continue
        if state == "command":
            if not (_CODEX_RESULT_RE.match(line) or _codex_marker(line, True)):
                command_lines.append(line)
                parsed = _codex_command(command_lines)
                if parsed:
                    execution.command, execution.workdir = parsed
                    state = "idle"
                continue
            plain = _CODEX_PLAIN_RE.match("\n".join(command_lines))
            if plain and not _CODEX_SHELL_RE.match(plain.group(0)):
                execution.command, execution.workdir = plain.group("command"), plain.group("workdir")
            state = "idle"
        result = _CODEX_RESULT_RE.match(line)
        if result:
            output = Output(int(result.group(1) or 0), [], f"{name}:{number}", number)
            _attach(output, waiting, floating)
            state = "output"
            continue
        if _codex_marker(line, header_done):
            if line == "exec":
                execution = Execution(f"{name}:{number}", number, None)
                executions.append(execution)
                waiting.append(execution)
                command_lines = []
                state = "command"
            else:
                state = "idle"
            header_done = header_done or line in ("exec", "codex")
            continue
        if state == "output":
            output.lines.append(line)
    _close_group(waiting, floating)
    return executions


def _attach(output: Output, waiting: list[Execution], floating: list[Output]) -> None:
    """Pair an output with its command. Certain only while one command is
    running; otherwise the output floats among the running commands until as
    many outputs as commands arrived (a closed parallel group)."""
    if len(waiting) == 1:
        _pair(waiting.pop(), output)
        return
    if not waiting:
        return
    floating.append(output)
    if len(floating) == len(waiting):
        _close_group(waiting, floating)


def _pair(execution: Execution, output: Output) -> None:
    output.candidates = [execution]
    execution.outputs.append(output)


def _close_group(waiting: list[Execution], floating: list[Output]) -> None:
    for output in floating:
        output.candidates = [e for e in waiting if e.position < output.position]
    for execution in waiting:
        execution.outputs = [o for o in floating if o.position > execution.position]
    waiting.clear()
    floating.clear()


def _parse_claude(text: str, name: str) -> list[Execution]:
    calls: dict[str, Execution] = {}
    executions: list[Execution] = []
    for number, raw in enumerate(text.split("\n"), 1):
        if not raw.strip():
            continue
        try:
            entry = json.loads(raw)
        except ValueError:
            continue
        if not isinstance(entry, dict):
            continue
        role = entry.get("type")
        message = entry.get("message")
        content = message.get("content") if isinstance(message, dict) else None
        # Only the conversation entries: a transcript repeats tool calls in
        # bookkeeping entries (e.g. request blobs) that ran nothing new.
        if role not in ("assistant", "user") or not isinstance(content, list):
            continue
        for block in content:
            if not isinstance(block, dict):
                continue
            if role == "assistant" and block.get("type") == "tool_use":
                call_id = block.get("id")
                execution = _claude_call(block, entry, f"{name}:{number}", number)
                if isinstance(call_id, str) and execution is not None and call_id not in calls:
                    calls[call_id] = execution
                    executions.append(execution)
            elif role == "user" and block.get("type") == "tool_result":
                execution = calls.get(block.get("tool_use_id"))
                if execution is None or execution.outputs:
                    continue
                body = _result_text(block.get("content"))
                exit_code = 0
                if block.get("is_error"):
                    match = _CLAUDE_EXIT_RE.match(body)
                    exit_code = int(match.group(1)) if match else 1
                _pair(execution, Output(exit_code, body.split("\n"), f"{name}:{number}", number))
    return executions


def _claude_call(block: dict, entry: dict, source: str, position: int) -> Execution | None:
    payload = block.get("input")
    if not isinstance(payload, dict):
        return None
    workdir = entry.get("cwd") if isinstance(entry.get("cwd"), str) else None
    if block.get("name") == "Bash" and isinstance(payload.get("command"), str):
        return Execution(source, position, workdir, command=payload["command"])
    if block.get("name") == "Read" and isinstance(payload.get("file_path"), str):
        return Execution(source, position, workdir, read_tool={
            "path": payload["file_path"], "offset": payload.get("offset"),
            "limit": payload.get("limit")})
    return None


def _result_text(content: object) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(part["text"] for part in content
                         if isinstance(part, dict) and isinstance(part.get("text"), str))
    return ""


# ── shell commands ───────────────────────────────────────────────────────────

_OPERATORS = ("&&", "||", "|&", ";;", "|", "&", ";", "(", ")", "\n")
_REDIRECTS = ("&>>", "&>", "<<<", "<<-", "<<", ">>", ">&", ">|", "<&", "<>", ">", "<")


def _tokenize(command: str) -> list[tuple]:
    """Shell tokens: ("word", text without its quotes), ("op", operator) and
    ("redir", operator, target). A redirection never becomes an argument (the
    `2` of `2>/dev/null` included) and heredoc bodies are skipped. Variables,
    globs and substitutions stay unexpanded. ValueError on an unterminated
    quote or substitution."""
    tokens: list[tuple] = []
    buf: list[str] = []
    started = quoted = False
    redirect: str | None = None
    heredocs: list[tuple[str, bool]] = []

    def flush() -> None:
        nonlocal buf, started, quoted, redirect
        if started:
            text = "".join(buf)
            if redirect is None:
                tokens.append(("word", text))
            else:
                tokens.append(("redir", redirect, text))
                if redirect in ("<<", "<<-"):
                    heredocs.append((text, redirect == "<<-"))
                redirect = None
        buf, started, quoted = [], False, False

    i, n = 0, len(command)
    while i < n:
        c = command[i]
        if c in " \t":
            flush()
            i += 1
        elif c == "\\":
            if command.startswith("\\\n", i):
                i += 2
                continue
            buf.append(command[i + 1:i + 2])
            started = quoted = True
            i += 2
        elif c == "'":
            end = command.find("'", i + 1)
            if end < 0:
                raise ValueError("unterminated single quote")
            buf.append(command[i + 1:end])
            started = quoted = True
            i = end + 1
        elif c == '"':
            i = _double_quoted(command, i + 1, buf)
            started = quoted = True
        elif command.startswith("$(", i) or c == "`":
            end = _substitution_end(command, i)
            buf.append(command[i:end])
            started = True
            i = end
        elif c == "#" and not started:
            end = command.find("\n", i)
            i = n if end < 0 else end
        elif redirect_op := next((r for r in _REDIRECTS if command.startswith(r, i)), None):
            if started and not quoted and "".join(buf).isdigit():
                buf, started = [], False
            flush()
            redirect = redirect_op
            i += len(redirect_op)
        elif operator := next((o for o in _OPERATORS if command.startswith(o, i)), None):
            flush()
            tokens.append(("op", operator))
            i += len(operator)
            if operator == "\n" and heredocs:
                i = _skip_heredocs(command, i, heredocs)
                heredocs.clear()
        else:
            buf.append(c)
            started = True
            i += 1
    flush()
    return tokens


def _double_quoted(command: str, i: int, buf: list[str]) -> int:
    while i < len(command):
        c = command[i]
        if c == '"':
            return i + 1
        if c == "\\" and command[i + 1:i + 2] in ('$', '`', '"', "\\", "\n"):
            if command[i + 1] != "\n":
                buf.append(command[i + 1])
            i += 2
            continue
        buf.append(c)
        i += 1
    raise ValueError("unterminated double quote")


def _substitution_end(command: str, i: int) -> int:
    """Index just past the `$(...)` or backtick substitution starting at i."""
    if command[i] == "`":
        end = command.find("`", i + 1)
        if end < 0:
            raise ValueError("unterminated substitution")
        return end + 1
    depth, j, quote = 0, i + 1, None
    while j < len(command):
        c = command[j]
        if quote:
            if c == quote:
                quote = None
        elif c in "'\"":
            quote = c
        elif c == "(":
            depth += 1
        elif c == ")":
            depth -= 1
            if depth == 0:
                return j + 1
        j += 1
    raise ValueError("unterminated substitution")


def _skip_heredocs(command: str, i: int, heredocs: list[tuple[str, bool]]) -> int:
    for delimiter, strip_tabs in heredocs:
        while i < len(command):
            end = command.find("\n", i)
            line = command[i:] if end < 0 else command[i:end]
            i = len(command) if end < 0 else end + 1
            if (line.lstrip("\t") if strip_tabs else line) == delimiter:
                break
    return i


@dataclass
class _Stage:
    argv: list[str]
    redirects: list[tuple[str, str]]

    @property
    def name(self) -> str:
        return posixpath.basename(self.argv[0]) if self.argv else ""


_ASSIGNMENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")
_PREFIX_WORDS = frozenset({"do", "then", "else", "{", "!", "time", "command", "exec",
                           "nohup", "builtin"})


def _command_words(words: list[str]) -> list[str]:
    """`words` without what only prefixes the command: environment
    assignments (`PATH=… git`), `env`, compound-command keywords."""
    i = 0
    while i < len(words):
        word = words[i]
        if _ASSIGNMENT_RE.match(word) or word in _PREFIX_WORDS:
            i += 1
        elif word == "env":
            i += 1
            while i < len(words) and (words[i].startswith("-") or _ASSIGNMENT_RE.match(words[i])):
                i += 2 if words[i] == "-u" else 1
        else:
            break
    return words[i:]


def _pipelines(tokens: list[tuple]) -> list[list[_Stage]]:
    pipelines: list[list[_Stage]] = []
    stages: list[_Stage] = []
    words: list[str] = []
    redirects: list[tuple[str, str]] = []

    def end_stage() -> None:
        nonlocal words, redirects
        if words or redirects:
            stages.append(_Stage(_command_words(words), redirects))
        words, redirects = [], []

    for token in tokens:
        if token[0] == "word":
            words.append(token[1])
        elif token[0] == "redir":
            redirects.append((token[1], token[2]))
        elif token[1] in ("|", "|&"):
            end_stage()
        else:
            end_stage()
            if stages:
                pipelines.append(stages)
            stages = []
    end_stage()
    if stages:
        pipelines.append(stages)
    return pipelines


# ── read forms ───────────────────────────────────────────────────────────────

_SED_PIECE_RE = re.compile(r"^\s*(\d+)(?:\s*,\s*(\d+|\$))?\s*([pq])\s*$")
_AWK_TERM_RE = re.compile(r"^\s*F?NR\s*(>=|<=|==|>|<)\s*(\d+)\s*$")
_AWK_ACTION_RE = re.compile(r"\{\s*print(?:\s+\$0)?\s*;?\s*\}\s*$")
_NL_VALUE_OPTIONS = frozenset({"-b", "-w", "-s", "-n", "-v", "-i", "-h", "-f", "-d", "-l"})
_CUT_TOOLS = frozenset({"head", "tail", "cut"})
# Tools whose output is the content of the file they name (cutting it breaks
# the rule); `git log -- <file> | head` cuts history, not the file.
_CONTENT_TOOLS = _CUT_TOOLS | {"sed", "awk", "cat", "nl", "grep", "egrep", "fgrep", "rg",
                               "less", "more", "bat"}
_DIFF_SUMMARIES = ("--stat", "--numstat", "--shortstat", "--name-only", "--name-status",
                   "--summary", "--dirstat", "--compact-summary", "--raw", "--no-patch",
                   "--check", "--quiet")
_GIT_OPTIONS_WITH_VALUE = frozenset({"-C", "-c", "--git-dir", "--work-tree", "--namespace"})

# A window: (first line, last line or None for "to the end").
Window = tuple[int, int | None]


@dataclass
class _Reader:
    windows: list[Window]
    files: list[str]
    numbered: bool
    whole: bool


def _sed_reader(args: list[str]) -> _Reader | None:
    quiet, scripts, files, i = False, [], [], 0
    while i < len(args):
        arg = args[i]
        if arg in ("-n", "--quiet", "--silent"):
            quiet = True
        elif arg in ("-e", "--expression", "-ne", "-en"):
            quiet = quiet or arg in ("-ne", "-en")
            i += 1
            if i < len(args):
                scripts.append(args[i])
        elif arg in ("-E", "-r", "-u", "--posix"):
            pass
        elif arg.startswith("-") and arg != "-":
            return None
        else:
            files.append(arg)
        i += 1
    if not scripts and files:
        scripts.append(files.pop(0))
    if not quiet or not scripts:
        return None
    windows: list[Window] = []
    for script in scripts:
        for piece in re.split(r"[;\n]", script):
            if not piece.strip():
                continue
            match = _SED_PIECE_RE.match(piece)
            if not match:
                return None
            if match.group(3) == "q":
                continue
            first = int(match.group(1))
            last = match.group(2)
            # sed prints only the first line of a range whose end precedes it.
            end = None if last == "$" else max(first, int(last)) if last else first
            windows.append((first, end))
    return _Reader(windows, files, False, False) if windows else None


def _awk_window(script: str) -> Window | None:
    body = _AWK_ACTION_RE.sub("", script).strip()
    if "," in body:
        parts = [_AWK_TERM_RE.match(part) for part in body.split(",")]
        if len(parts) == 2 and all(p and p.group(1) == "==" for p in parts):
            return int(parts[0].group(2)), int(parts[1].group(2))
        return None
    low, high = 1, None
    for part in body.split("&&"):
        match = _AWK_TERM_RE.match(part)
        if not match:
            return None
        op, value = match.group(1), int(match.group(2))
        if op in (">=", ">"):
            low = max(low, value + (op == ">"))
        elif op in ("<=", "<"):
            limit = value - (op == "<")
            high = limit if high is None else min(high, limit)
        else:
            low, high = max(low, value), value if high is None else min(high, value)
    if high is None:
        return None
    return low, high


def _awk_reader(args: list[str]) -> _Reader | None:
    i = 0
    while i < len(args) and args[i].startswith("-") and args[i] != "-":
        if args[i] == "-F":
            i += 2
        elif args[i].startswith("-F"):
            i += 1
        else:
            return None
    if i >= len(args):
        return None
    window = _awk_window(args[i])
    return _Reader([window], args[i + 1:], False, False) if window else None


def _cat_reader(args: list[str]) -> _Reader | None:
    options = [a for a in args if a.startswith("-") and a != "-"]
    if not set(options) <= {"-n", "-b", "-u"}:
        return None
    return _Reader([(1, None)], [a for a in args if a not in options],
                   bool(set(options) & {"-n", "-b"}), True)


def _nl_reader(args: list[str]) -> _Reader:
    files, i = [], 0
    while i < len(args):
        if args[i] in _NL_VALUE_OPTIONS:
            i += 1
        elif not (args[i].startswith("-") and args[i] != "-"):
            files.append(args[i])
        i += 1
    return _Reader([(1, None)], files, True, True)


def _reader(stage: _Stage) -> _Reader | None:
    args = stage.argv[1:]
    if stage.name == "sed":
        return _sed_reader(args)
    if stage.name == "awk":
        return _awk_reader(args)
    if stage.name == "cat":
        return _cat_reader(args)
    if stage.name == "nl":
        return _nl_reader(args)
    return None


def _git_args(argv: list[str], cwd: str | None) -> tuple[str | None, str, list[str]] | None:
    """(the directory git runs in, the subcommand, its arguments) of a `git
    …` command, else None."""
    i, gitcwd = 1, cwd
    while i < len(argv):
        arg = argv[i]
        if arg in _GIT_OPTIONS_WITH_VALUE and i + 1 < len(argv):
            if arg == "-C":
                gitcwd = _resolve(argv[i + 1], gitcwd)
            i += 2
        elif arg.startswith("-"):
            i += 1
        else:
            break
    if i >= len(argv):
        return None
    return gitcwd, argv[i], argv[i + 1:]


def _git_prints_content(subcommand: str, args: list[str]) -> bool:
    """Whether `git show` / `git log` prints file content or a diff (so that
    cutting its output cuts the file) rather than only a summary."""
    patch = any(a in ("-p", "-u", "--patch") or a.startswith("-L") for a in args)
    summary = any(a.startswith(_DIFF_SUMMARIES) or a == "-s" for a in args)
    if subcommand == "show":
        return patch or not summary
    return subcommand == "log" and patch


def _revision_path(arg: str) -> str:
    """The path of a `<revision>:<path>` argument (`HEAD:src/app.py`)."""
    _revision, colon, path = arg.partition(":")
    return path if colon and path and not arg.startswith(":(") else arg


# ── targets and paths ────────────────────────────────────────────────────────


def _resolve(arg: str, cwd: str | None) -> str:
    if arg.startswith(":/"):
        return posixpath.normpath(arg[2:] or ".")
    if arg.startswith(":(") and ")" in arg:
        arg = arg[arg.index(")") + 1:]
    if arg.startswith("~"):
        arg = os.path.expanduser(arg)
    if posixpath.isabs(arg) or not cwd:
        return posixpath.normpath(arg)
    return posixpath.normpath(posixpath.join(cwd, arg))


class _TargetIndex:
    """Finds the target a path in the log names. A log may come from another
    checkout of the same repository (a linked worktree, another clone), so a
    path matches a target whose repository-relative path is its tail — the
    longest such target wins. The content proof keeps this safe: a read
    counts only when its output is the target's own lines."""

    def __init__(self, targets: Sequence[Target]):
        self._by_name: dict[str, list[Target]] = defaultdict(list)
        for target in targets:
            self._by_name[posixpath.basename(target.path)].append(target)

    def match(self, path: str, kind: str) -> Target | None:
        parts = [p for p in path.split("/") if p not in ("", ".")]
        if not parts:
            return None
        best = None
        for target in self._by_name.get(parts[-1], ()):
            target_parts = target.path.split("/")
            if (target.kind == kind and parts[-len(target_parts):] == target_parts
                    and (best is None or len(target_parts) > len(best.path.split("/")))):
                best = target
        return best


@dataclass
class _Attempt:
    """A read (or a non-read reference) of one target by one execution.
    `voids`: the command cut the target's output, which the coverage
    contract forbids — the target is not covered whatever else was read."""

    target: Target
    windows: list[Window]
    numbered: bool
    reason: str | None
    voids: bool = False


@dataclass
class _Shape:
    """What a command can print, which tells the commands of a parallel group
    apart: at most `bound` non-blank lines (None: no bound known), each
    `known` window's lines (attempt, first, last) whenever it succeeds, and
    no file content at all unless `prints_content`."""

    bound: int | None
    known: list[tuple[_Attempt, int, int]]
    prints_content: bool


_ANY_OUTPUT = _Shape(None, [], True)
# Single commands that print nothing; `set` / `export` without arguments
# print every variable.
_SILENT_COMMANDS = frozenset({"cd", "true", ":"})
_SILENT_WITH_ARGUMENTS = frozenset({"set", "export"})
# With these a command's output no longer follows from its pipelines in
# order: a branch, a background job or a subshell may run instead.
_BRANCHING_OPERATORS = frozenset({"||", "&", "(", ")"})
_BRANCHING_WORDS = frozenset({"if", "elif", "while", "until", "case", "for", "select"})


def _attempts(execution: Execution, index: _TargetIndex) -> tuple[list[_Attempt], _Shape]:
    if execution.read_tool is not None:
        return _read_tool_attempts(execution, index), _ANY_OUTPUT
    if not execution.command:
        return [], _ANY_OUTPUT
    try:
        tokens = _tokenize(execution.command)
    except ValueError:
        return [], _ANY_OUTPUT
    pipelines = _pipelines(tokens)
    cwd = execution.workdir
    attempts: list[_Attempt] = []
    bound: int | None = 0
    known: list[tuple[_Attempt, int, int]] = []
    prints_content = False
    for stages in pipelines:
        argv = stages[0].argv
        if len(stages) == 1 and argv and argv[0] in ("cd", "pushd"):
            target = argv[1] if len(argv) > 1 else "~"
            cwd = None if target == "-" else _resolve(target, cwd)
            if argv[0] == "pushd":
                bound = None
            continue
        found = _pipeline_attempts(stages, cwd, index)
        attempts.extend(found)
        most, content = _pipeline_output(stages)
        bound = None if bound is None or most is None else bound + most
        prints_content = prints_content or content
        known += [(a, first, last) for a in found if a.reason is None
                  for first, last in _printed_windows(a)]
    branching = (any(t[0] == "op" and t[1] in _BRANCHING_OPERATORS for t in tokens)
                 or any(s.name in _BRANCHING_WORDS for stages in pipelines for s in stages))
    return attempts, (_ANY_OUTPUT if branching else _Shape(bound, known, prints_content))


def _pipeline_output(stages: list[_Stage]) -> tuple[int | None, bool]:
    """(the most non-blank lines the pipeline prints, None when unknown;
    whether it can print file content)."""
    last = stages[-1]
    if len(stages) == 1 and (last.name in _SILENT_COMMANDS or (
            last.name in _SILENT_WITH_ARGUMENTS and len(last.argv) > 1)):
        return 0, False
    if last.name == "wc":
        files = [a for a in last.argv[1:] if not a.startswith("-")]
        return max(1, len(files) + (len(files) > 1)), False
    reader = _reader(last) if last.name in ("sed", "awk") else None
    if reader is not None and all(end is not None for _first, end in reader.windows):
        return sum(end - first + 1 for first, end in reader.windows), True
    return None, True


def _printed_windows(attempt: _Attempt) -> list[tuple[int, int]]:
    """The windows of a read as the target's lines they print."""
    total = attempt.target.total
    spans = [(max(first, 1), total if last is None else min(last, total))
             for first, last in attempt.windows]
    return [(first, last) for first, last in spans if first <= last]


def _read_tool_attempts(execution: Execution, index: _TargetIndex) -> list[_Attempt]:
    request = execution.read_tool
    path = _resolve(request["path"], execution.workdir)
    target = index.match(path, "file")
    if target is None:
        diff = index.match(path, "diff")
        return [_Attempt(diff, [], False, "the Read tool reads the file, not its diff")] if diff else []
    offset, limit = request.get("offset"), request.get("limit")
    first = offset if isinstance(offset, int) and offset >= 1 else 1
    if isinstance(limit, int) and limit >= 1:
        return [_Attempt(target, [(first, first + limit - 1)], True, None)]
    # No limit asked: the tool prints up to its default, measured as printed.
    last = None if first + READ_TOOL_DEFAULT_LIMIT - 1 >= target.total else (
        first + READ_TOOL_DEFAULT_LIMIT - 1)
    return [_Attempt(target, [(first, last)], True, None)]


def _pipeline_attempts(stages: list[_Stage], cwd: str | None,
                       index: _TargetIndex) -> list[_Attempt]:
    source = stages[0]
    targets: list[Target] = []
    others: list[_Attempt] = []
    reason: str | None = None
    summary: str | None = None
    git = _git_args(source.argv, cwd) if source.name == "git" else None
    if git is not None and git[1] == "diff":
        gitcwd, _subcommand, args = git
        windows: list[Window] = [(1, None)]
        numbered = False
        if "--" in args:
            split = args.index("--")
            options, paths = args[:split], args[split + 1:]
        else:
            options = args
            paths = [a for a in args if not a.startswith("-")
                     and index.match(_resolve(a, gitcwd), "diff")]
        targets = [t for p in paths if (t := index.match(_resolve(p, gitcwd), "diff"))]
        summary = next((o for o in options if o.startswith(_DIFF_SUMMARIES) or o == "-s"), None)
        if summary:
            reason = f"`git diff {summary}` is a summary, not a read"
        elif len(paths) > 1:
            reason = "several paths in one diff: its windows cannot be told apart"
    elif (reader := _reader(source)) is not None and reader.files:
        windows, numbered = reader.windows, reader.numbered
        if len(reader.files) > 1 and not reader.whole:
            reason = f"`{source.name}` over several files numbers the lines across them"
        for path in (_resolve(f, cwd) for f in reader.files):
            target = index.match(path, "file")
            if target is not None:
                targets.append(target)
            elif (diff_target := index.match(path, "diff")) is not None:
                others.append(_Attempt(diff_target, [], False,
                                       f"`{source.name}` reads the file, not its diff"))
    else:
        return _mentions(stages, cwd, index)
    cut = next((s.name for s in stages[1:] if s.name in _CUT_TOOLS), None)
    voids = cut is not None and summary is None
    if voids:
        others = [_Attempt(a.target, [], False, f"output cut by `{cut}`", True) for a in others]
    if not targets:
        return others
    window_stage = None
    for stage in stages[1:]:
        if stage.name == "nl" or (stage.name == "cat" and stage.argv[1:]
                                  and set(stage.argv[1:]) <= {"-n", "-b"}):
            numbered = True
            continue
        if stage.name == "cat" and not stage.argv[1:]:
            continue
        stage_reader = _reader(stage) if stage.name in ("sed", "awk") else None
        if stage_reader is not None and not stage_reader.files and window_stage is None:
            window_stage = stage_reader
            continue
        if reason is None:
            reason = (f"output cut by `{stage.name}`" if stage.name in _CUT_TOOLS
                      else f"output piped through `{' '.join(stage.argv)}`")
        break
    if window_stage is not None:
        if windows != [(1, None)] and reason is None:
            reason = "a window piped into another window"
        windows = window_stage.windows
    if voids:
        reason = f"output cut by `{cut}`"
    return [_Attempt(t, windows, numbered, reason, voids) for t in targets] + others


def _mentions(stages: list[_Stage], cwd: str | None, index: _TargetIndex) -> list[_Attempt]:
    """A pipeline that is no read form but names a target: recorded so the
    report can show why it did not count, and whether it cut the target's
    content (a stage printing it — a content tool, `git show`, `git log -p`
    — with a cut tool at or after that stage)."""
    found: list[_Attempt] = []
    for position, stage in enumerate(stages):
        args, argcwd, content = stage.argv[1:], cwd, stage.name in _CONTENT_TOOLS
        git = _git_args(stage.argv, cwd) if stage.name == "git" else None
        if git is not None:
            argcwd, subcommand, args = git
            content = _git_prints_content(subcommand, args)
            if subcommand == "show":
                args = [_revision_path(a) for a in args]
        for arg in args:
            if arg.startswith("-"):
                continue
            path = _resolve(arg, argcwd)
            target = index.match(path, "file") or index.match(path, "diff")
            if target is None or any(a.target is target for a in found):
                continue
            cut = next((s.name for s in stages[position:] if s.name in _CUT_TOOLS), None)
            if cut is not None and content:
                found.append(_Attempt(target, [], False, f"output cut by `{cut}`", True))
            else:
                found.append(_Attempt(target, [], False, f"`{stage.name}` is not a window read"))
    return found


# ── proof ────────────────────────────────────────────────────────────────────

_NUMBER_PREFIX_RE = re.compile(r"^\s*\d+(?:\t|→)")


def _norm(line: str) -> str:
    """Whitespace-only lines compare equal; a trailing CR is ignored."""
    return "" if not line.strip() else line.rstrip("\r")


def _shown(output: Output, numbered: bool) -> list[str]:
    lines = output.lines
    if numbered:
        lines = [line[m.end():] if (m := _NUMBER_PREFIX_RE.match(line)) else line
                 for line in lines]
    return [_norm(line) for line in lines]


def _expected(target: Target, first: int, last: int) -> list[str]:
    # Logs drop blank lines at the edges of an output; they carry no content.
    core = [_norm(line) for line in target.lines[first - 1:last]]
    while core and not core[-1]:
        core.pop()
    start = 0
    while start < len(core) and not core[start]:
        start += 1
    return core[start:]


def _contains(haystack: list[str], needle: list[str]) -> bool:
    if not needle:
        return True
    head, size = needle[0], len(needle)
    return any(haystack[i] == head and haystack[i:i + size] == needle
               for i in range(len(haystack) - size + 1))


def _longest_prefix(haystack: list[str], needle: list[str]) -> int:
    best = 0
    for i, line in enumerate(haystack):
        if needle and line == needle[0]:
            k = 0
            while k < len(needle) and i + k < len(haystack) and haystack[i + k] == needle[k]:
                k += 1
            best = max(best, k)
    return best


def _failure(output: Output, shown: list[str], expected: list[str]) -> str:
    if output.exit_code != 0:
        return f"the command failed (exit {output.exit_code})"
    if any(line.startswith("<persisted-output>") for line in output.lines):
        return "the output went to a file; the log shows only a preview"
    prefix = _longest_prefix(shown, expected)
    if prefix:
        return f"the output stops after {prefix} of the window's {len(expected)} lines"
    return "the output does not contain the window's lines"


@dataclass
class _Check:
    """One window of one attempt; `reason` is None once it counts."""

    attempt: _Attempt
    first: int
    last: int
    reason: str | None
    source: str = ""
    command: str = ""


def _checks(attempt: _Attempt) -> list[_Check]:
    """One check per window, with the reason it cannot count before any
    output is looked at (form, size, position). A window with an explicit
    end is as long as it asks (`1,500p` is 500 lines on any file); an open
    one (`401,$p`, a whole file) as long as what the target has."""
    total = attempt.target.total
    if not attempt.windows:
        return [_Check(attempt, 0, 0, attempt.reason)]
    checks = []
    for first, last in attempt.windows:
        first = max(first, 1)
        end = total if last is None else min(last, total)
        size = (end if last is None else last) - first + 1
        reason = attempt.reason
        if reason is None and first > total:
            reason = f"the window starts after the last line ({total})"
        elif reason is None and end < first:
            reason = "the window is empty"
        elif reason is None and size > WINDOW_MAX_LINES:
            reason = f"a window of {size} lines exceeds {WINDOW_MAX_LINES}"
        checks.append(_Check(attempt, first, max(end, first), reason))
    return checks


_NOT_ASSIGNABLE = ("not assignable: an output of the commands run in parallel with it holds "
                   "the window's lines, but it is not certainly this command's (another of "
                   "them can have printed it, or it does not fit this command's windows); "
                   "re-read the window in a command of its own")


def _could_print(shape: _Shape, output: Output, shown) -> bool:
    """Whether a command of this shape can have printed the successful
    `output` that holds a window's lines."""
    if not shape.prints_content:
        return False
    if shape.bound is not None and sum(1 for line in output.lines if line.strip()) > shape.bound:
        return False
    return all(_contains(shown(output, attempt.numbered), _expected(attempt.target, first, last))
               for attempt, first, last in shape.known)


def _prove(execution: Execution, checks: list[_Check], shapes: dict[int, _Shape]) -> None:
    """Settle the open checks of one execution against its output. The
    output the log pairs with it is its own. An output of its parallel group
    counts only when this command can have printed it and no other command
    of the group can (`shapes`: each execution's _Shape by id); a window
    whose lines only an ambiguous output holds is not assignable."""
    open_checks = [c for c in checks if c.reason is None]
    if not open_checks:
        return
    expected = [_expected(c.attempt.target, c.first, c.last) for c in open_checks]
    if not execution.outputs:
        for check in open_checks:
            check.reason = "the log holds no output of this command"
        return
    shown_cache: dict[tuple[int, bool], list[str]] = {}

    def shown(output: Output, numbered: bool) -> list[str]:
        key = (id(output), numbered)
        if key not in shown_cache:
            shown_cache[key] = _shown(output, numbered)
        return shown_cache[key]

    paired = next((o for o in execution.outputs if o.candidates == [execution]), None)
    if paired is not None:
        for check, lines in zip(open_checks, expected):
            text = shown(paired, check.attempt.numbered)
            if paired.exit_code != 0 or not _contains(text, lines):
                check.reason = _failure(paired, text, lines)
        return
    successful = [o for o in execution.outputs if o.exit_code == 0]
    own = next((o for o in successful
                if all(_could_print(shapes[id(c)], o, shown) == (c is execution)
                       for c in o.candidates)), None)
    for check, lines in zip(open_checks, expected):
        numbered = check.attempt.numbered
        if own is not None and _contains(shown(own, numbered), lines):
            continue
        if any(_contains(shown(o, numbered), lines) for o in successful):
            check.reason = _NOT_ASSIGNABLE
        else:
            check.reason = ("no successful output of the commands run in parallel with it "
                            "contains the window's lines")


def _merge(ranges: list[tuple[int, int]]) -> list[list[int]]:
    merged: list[list[int]] = []
    for first, last in sorted(ranges):
        if merged and first <= merged[-1][1] + 1:
            merged[-1][1] = max(merged[-1][1], last)
        else:
            merged.append([first, last])
    return merged


def _gaps(total: int, covered: list[list[int]]) -> list[list[int]]:
    gaps, line = [], 1
    for first, last in covered:
        if first > line:
            gaps.append([line, first - 1])
        line = max(line, last + 1)
    if line <= total:
        gaps.append([line, total])
    return gaps


def check_coverage(logs: Sequence[dict], targets: Sequence[Target]) -> dict:
    """The coverage verdict of `targets` from parsed logs (parse_log results).

    Returns {"proven", "window_max", "logs": [{name, format, commands}],
    "targets": [{path, kind, total, binary, read, missing, cut, covered,
    attempts: [{window, counted, reason, voids, source, command}]}],
    "not_covered": [path], "incomplete": [source]}. `read` / `missing` are
    merged [first, last] line ranges; `cut` is true when a command cut the
    target's output, which leaves it not covered however much was read; a
    target with 0 lines and no cut is covered. `incomplete` lists where a
    log holds a call that is not complete (a log cut inside it): it counts
    for nothing. `proven` needs at least one target, all covered, and no
    incomplete call. Reads from several logs add up."""
    index = _TargetIndex(targets)
    per_target: dict[int, list[_Check]] = defaultdict(list)
    incomplete: list[str] = []
    for log in logs:
        analysed = [(execution, *_attempts(execution, index)) for execution in log["executions"]]
        shapes = {id(execution): shape for execution, _found, shape in analysed}
        for execution, found, _shape in analysed:
            if execution.incomplete:
                incomplete.append(execution.source)
                continue
            checks = [c for a in found for c in _checks(a)]
            _prove(execution, checks, shapes)
            label = execution.command if execution.command is not None else (
                f"Read {execution.read_tool['path']}")
            for check in checks:
                check.source = execution.source
                check.command = preview(label, _COMMAND_PREVIEW_CHARS)
                per_target[id(check.attempt.target)].append(check)
    rows = []
    for target in targets:
        checks = per_target.get(id(target), [])
        covered = _merge([(c.first, c.last) for c in checks if c.reason is None])
        missing = _gaps(target.total, covered)
        cut = any(c.attempt.voids for c in checks)
        rows.append({
            "path": target.path, "kind": target.kind, "total": target.total,
            "binary": target.binary, "read": covered, "missing": missing, "cut": cut,
            "covered": not missing and not cut,
            "attempts": [{
                "window": [c.first, c.last] if c.first else None,
                "counted": c.reason is None, "reason": c.reason, "voids": c.attempt.voids,
                "source": c.source, "command": c.command,
            } for c in checks],
        })
    not_covered = [row["path"] for row in rows if not row["covered"]]
    return {
        "proven": bool(rows) and not not_covered and not incomplete,
        "window_max": WINDOW_MAX_LINES,
        "logs": [{"name": log["name"], "format": log["format"],
                  "commands": len(log["executions"])} for log in logs],
        "targets": rows,
        "not_covered": not_covered,
        "incomplete": incomplete,
    }


# ── rendering ────────────────────────────────────────────────────────────────


def _ranges(ranges: list[list[int]]) -> str:
    return ", ".join(f"{a}-{b}" if a != b else str(a) for a, b in ranges) or "none"


def render_table(result: dict) -> str:
    """The per-file table the coverage contract requires (markdown), the
    reasons reads of a NOT COVERED file did not count, the incomplete calls
    of the logs, and the verdict."""
    out = []
    span = result.get("range")
    if span:
        head = span.get("head") or "the working tree"
        out.append(f"Review coverage of {span['base']}..{head}")
    for log in result["logs"]:
        note = "" if log["commands"] else " — no executed command found"
        out.append(f"log {log['name']}: {log['format']}, {log['commands']} command(s){note}")
    out += ["", "| file | lines read | total | status |", "|---|---|---|---|"]
    for row in result["targets"]:
        problems = ([f"missing {_ranges(row['missing'])}"] if row["missing"] else []) + (
            ["its output was cut"] if row["cut"] else [])
        status = "COVERED" if row["covered"] else "NOT COVERED: " + "; ".join(problems)
        label = f"`{row['path']}`" + (" (binary)" if row["binary"] else "")
        if row["kind"] == "file":
            label += " (file)"
        out.append(f"| {label} | {_ranges(row['read'])} | {row['total']} | {status} |")
    rejected = [(row["path"], a) for row in result["targets"] if not row["covered"]
                for a in row["attempts"] if not a["counted"]]
    if rejected:
        out += ["", "Not counted (NOT COVERED files only):"]
        for path, attempt in rejected:
            window = f" lines {attempt['window'][0]}-{attempt['window'][1]}" if attempt["window"] else ""
            out.append(f"- `{path}`{window}, {attempt['source']}: {attempt['reason']} "
                       f"— `{attempt['command']}`")
    incomplete = result["incomplete"]
    if incomplete:
        out += ["", ("Incomplete calls (no complete call at that place, e.g. a log cut "
                     "inside it; they count for nothing):")]
        out += [f"- {source}" for source in incomplete]
    out.append("")
    if result["proven"]:
        out.append("RESULT: PROVEN: every line of every file was read in the log.")
    elif not result["targets"]:
        out.append("RESULT: NOT PROVEN: no file to check.")
    else:
        problems = ([f"re-run the review for: {', '.join(result['not_covered'])}"]
                    if result["not_covered"] else []) + (
            [f"the log holds an incomplete call at {', '.join(incomplete)}"] if incomplete else [])
        out.append("RESULT: NOT PROVEN: " + "; ".join(problems))
    out.append(NOTE)
    return "\n".join(out)


# ── targets from git ─────────────────────────────────────────────────────────


def _literal(path: str) -> str:
    return f":(literal){path}"


def derive_targets(root: str, base: str, head: str | None = None,
                   files: Sequence[str] | None = None) -> list[Target]:
    """One "diff" Target per file changed between `base` and `head` (the work
    tree when `head` is None), with the lines `git diff <base> [<head>] --
    <path>` prints — what a reviewer's per-file read shows. Renames are not
    paired (a per-path diff never pairs them): a renamed file is its deleted
    old path and its added new path. Against the work tree, each untracked
    file git does not ignore is a "file" Target too (`git diff` cannot show
    it), with the file's own lines; a binary one has none to read. `files`
    (relative to `root`, or absolute) narrows the targets; a file or
    directory in `files` with no change in it is a CoverageInputError, as
    are an empty range, a revision that is not one, an untracked file that
    cannot be read and any git failure."""
    for revision in (base, head):
        if revision is not None and (not revision or revision.startswith("-")):
            raise CoverageInputError(f"not a revision: {revision!r}")
    revisions = (base, head) if head else (base,)
    try:
        _, top = gitinfo.git_read(root, "rev-parse", "--show-toplevel")
        top = os.path.realpath(top.strip())
        wanted = [p for p in (_repo_path(top, root, f) for f in files or ()) if p != "."]
        _, listing = gitinfo.git_read(top, "diff", "--numstat", "-z", "--no-renames",
                                      *revisions, "--", *map(_literal, wanted))
        changed = []
        for record in listing.split("\0"):
            if not record:
                continue
            fields = record.split("\t", 2)
            if len(fields) != 3:
                raise CoverageInputError(f"unexpected `git diff --numstat` record {record!r}")
            changed.append((fields[2], fields[0] == "-"))
        untracked: list[str] = []
        if head is None:
            _, listing = gitinfo.git_read(top, "ls-files", "--others", "--exclude-standard",
                                          "-z", "--", *map(_literal, wanted))
            # A trailing slash marks a nested repository, not a file of this one.
            untracked = [p for p in listing.split("\0") if p and not p.endswith("/")]
        paths = [c for c, _ in changed] + untracked
        for path in wanted:
            if not any(c == path or c.startswith(path.rstrip("/") + "/") for c in paths):
                raise CoverageInputError(f"{path} has no change in {'..'.join(revisions)}")
        if not paths:
            raise CoverageInputError(f"no changed file in {'..'.join(revisions)}")
        targets = []
        for path, binary in changed:
            _, text = gitinfo.git_read(top, "diff", *revisions, "--", _literal(path))
            targets.append(Target(path, "diff", _lines(text), binary))
        return targets + [_untracked_target(top, path) for path in untracked]
    except gitinfo.CheckoutVerificationError as exc:
        raise CoverageInputError(str(exc)) from exc


# git's own test for a binary file: a NUL byte among the first 8000 bytes.
_BINARY_PROBE_BYTES = 8000


def _untracked_target(top: str, path: str) -> Target:
    try:
        with open(os.path.join(top, path), "rb") as handle:
            data = handle.read()
    except OSError as exc:
        raise CoverageInputError(f"cannot read the untracked file {path}: {exc}") from exc
    if b"\0" in data[:_BINARY_PROBE_BYTES]:
        return Target(path, "file", (), binary=True)
    return Target(path, "file", _lines(data.decode("utf-8", errors="replace")))


def _lines(text: str) -> tuple[str, ...]:
    lines = text.split("\n")
    if lines and lines[-1] == "":
        lines.pop()
    return tuple(lines)


def _repo_path(top: str, root: str, path: str) -> str:
    """`path` (relative to `root`, or absolute) as a path of the repository at
    `top`. Only the directories are resolved: a symlink the path ends in is
    the git entry named, never the file it points to."""
    joined = os.path.join(root, path)
    parent, name = os.path.split(joined.rstrip(os.sep) or os.sep)
    absolute = (os.path.realpath(joined) if name in ("", ".", "..")
                else os.path.join(os.path.realpath(parent), name))
    relative = os.path.relpath(absolute, top)
    if relative == ".." or relative.startswith(".." + os.sep):
        raise CoverageInputError(f"{path} is outside the repository {top}")
    return "." if relative == "." else relative.replace(os.sep, "/")


# ── entry point ──────────────────────────────────────────────────────────────


def run(*, logs: Sequence[str], base: str, head: str | None = None,
        files: Sequence[str] | None = None, root: str | None = None,
        as_json: bool = False) -> tuple[int, str]:
    """(exit code, text to print) of one coverage check: EXIT_PROVEN (0),
    EXIT_NOT_PROVEN (1, re-run the review), or EXIT_USAGE (2) with an
    "error: …" line for stderr. `logs` are the reviewer log paths (several
    add up); `root` defaults to the current directory; `as_json` prints the
    check_coverage dict (plus "range") instead of the table."""
    if not logs:
        return EXIT_USAGE, "error: give at least one log"
    try:
        targets = derive_targets(root or _current_directory(), base, head, files)
        parsed = [parse_log(_read_log(path), name=path) for path in logs]
    except CoverageInputError as exc:
        return EXIT_USAGE, f"error: {exc}"
    result = check_coverage(parsed, targets)
    result["range"] = {"base": base, "head": head}
    text = json.dumps(result, indent=2, ensure_ascii=False) if as_json else render_table(result)
    return (EXIT_PROVEN if result["proven"] else EXIT_NOT_PROVEN), text


def _current_directory() -> str:
    try:
        return os.getcwd()
    except OSError as exc:
        raise CoverageInputError(f"the current directory is gone: {exc}") from exc


def _read_log(path: str) -> str:
    try:
        with open(path, encoding="utf-8", errors="replace") as handle:
            return handle.read()
    except OSError as exc:
        raise CoverageInputError(f"cannot read the log {path}: {exc}") from exc
