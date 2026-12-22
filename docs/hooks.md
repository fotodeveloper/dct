# dct hooks — wiring reference

## Optional usage reporting

With [usage reporting enabled](integrations.md#statistics-after-an-update), completed changelog checks, plan rescans and new mirrored checkpoints count toward the originating client’s active day. Configuration checks, skipped events and failed scans contribute nothing. A repeated Codex snapshot that adds no checkpoint does not count. Hooks never ask for consent. The weekly payload contains day totals without hook payloads, commands, paths or task text.

## Native Codex hooks

`dct setup --client codex` and `dct integrate install codex` (or `repair codex`)
add four native definitions to `$CODEX_HOME/hooks.json`, using the Python
environment that installed DCT.
The runtime bridge is packaged as `dct.integrations.codex_hooks`; it reuses the
existing changelog and autoscan policy scripts below.

| Event / matcher | Behavior |
|---|---|
| `PreToolUse` / `^Bash$` | Check a recognized Git commit using the shared changelog policy. Only an explicit policy denial blocks. |
| `Stop` | Convert the shared reminder to nonblocking Codex `systemMessage` JSON. |
| `PostToolUse` / `^apply_patch$` (async) | On successful patches, dispatch existing plan files within the worktree to the shared autoscan script. |
| `PostToolUse` / `^update_plan$` (async) | Record successful native plan snapshots as auxiliary, non-gating DCT checkpoints. |

Codex maps `exec_command` to the canonical hook name `Bash`. `apply_patch`
provides the patch in `tool_input.command`, rather than a single `file_path`.
The bridge handles add/update/move destinations, skips deletions and failed
operations, and prevents autoscan from crossing the worktree boundary. Shell
edits are not an autoscan source; use `dct plan rescan` explicitly for those.

Commit detection supports literal Git commands, `git -C`, and leading literal
`cd ... && git ...`. Dynamic working directories and unsupported shell constructs
are skipped rather than checking a different project. Hooks are workflow
guardrails, not an exhaustive shell-security boundary. The shared policy checks
the index as it exists before the tool runs: stage changes in a separate command
when relying on the check, rather than combining staging and commit or relying
on `git commit -a`. Bash, jq, Git and DCT on
PATH are required by the reused shell policies; missing dependencies degrade
gracefully. Runtime validation currently targets the local POSIX client.

### Review and trust

Installing definitions does **not** trust them. In a fresh Codex CLI session,
open `/hooks`, review the four DCT commands and trust the definitions you intend
to run. Codex skips new or changed non-managed hooks until their current hashes
are trusted. DCT never writes Codex trust storage or enables a trust bypass.
`dct doctor --client codex` checks installation separately and reports that
runtime trust must be checked in Codex. See the
[official hook contract](https://learn.chatgpt.com/docs/hooks).

The installer keeps a separate ownership sidecar. Repair and upgrade refresh
only unchanged owned definitions; other hooks and modified entries are retained.
Explicit repair replaces recognized missing legacy references in place when
the event and single-handler group allow it. Shared or mismatched groups remain
for manual review: removing their positions could invalidate another hook's
trust in the verified Codex client. Existing scripts and custom commands are not
claimed as owned. Upgrade does not introduce hooks into an installation that
never opted in. Uninstall removes unchanged owned definitions and retains
modified or unrelated hooks for review. Empty matcher groups are deliberately
left as position placeholders: in the verified Codex client, deleting a group
can change the keys and invalidate trust of later, unrelated hooks. Do not
compact these groups without reviewing the affected hooks again in Codex.

### Native plan history

`[integrations.codex].task_mirror` is independent of the Claude setting:
`auto` records snapshots; `ask` and `off` skip them. An unknown value counts as
`off`, while the Claude setting falls back to `auto`. Codex records require actual
`session_id` and `turn_id`; no synthetic identity is substituted. Session and
turn together separate plans because subagents may share the parent session ID.

Each changed snapshot appends observations. Equal steps remain distinct rows;
exact event replays are skipped transactionally. Native status is preserved in
the text, while checkpoint status remains pending with the historical non-gating
`cc-task` kind. This is an append-only observation history, not bidirectional
plan synchronization or automatic acceptance of DCT work. Codex mirror writes
carry `actor_client=codex`, the real session and `source=hook`.

Mirroring applies when the client exposes and emits `update_plan`. Its emission
has not yet been demonstrated in the tested noninteractive Sol configuration;
model statements about tool availability are not proof of the exposed catalog.
The decoder and transactional mirror are covered by isolated event/worker tests.

## Claude Code hooks

`dct setup` (with Claude Code selected) and `dct integrate install claude`
install four hooks (plus the shared library the changelog hooks source, see
below) as symlinks in `~/.claude/hooks/` and wire them into
`~/.claude/settings.json`. The legacy `dct init` installs the same hooks and
asks before wiring them. This page is the manual reference for that wiring —
useful when you declined it in `dct init`, manage `settings.json` yourself, or
want to relocate a hook.

## Automatic wiring

```bash
dct hooks wire                      # wire into ~/.claude/settings.json
dct hooks wire --settings <path>    # custom settings file
dct init --wire-hooks               # non-interactive init: wire without prompting
dct init --no-wire-hooks            # non-interactive init: skip wiring
```

Properties of the merge:

- **Idempotent** — a hook already mentioned anywhere in `settings.json`
  (matched by script filename, regardless of path form or event) is skipped.
  Re-running after an upgrade is always safe.
- **Respects your layout** — if you deliberately wired a dct hook under a
  different event or matcher, it stays where you put it.
- **Never destructive** — your own hooks and unrelated settings keys are left
  untouched; the original file is copied to `settings.json.bak-dct-<timestamp>`
  before the first write; malformed JSON aborts with an error and no write.

## The four hooks

| Hook | Event / matcher | Purpose |
|---|---|---|
| `dct-check-changelog.sh` | `PreToolUse` / `Bash` | blocks `git commit` when app code changed but no unreleased changelog entry exists for the current branch (unbranched entries count; see below); **on by default** per project once wired (`dct project changelog <slug> off` disables the check and stops releases from writing the changelog file); bypasses `release:` commits and doc-only changes |
| `dct-check-changelog-on-stop.sh` | `Stop` | session-end reminder if unreleased entries are pending (same per-project gate) |
| `dct-plan-autoscan.sh` | `PostToolUse` / `Edit\|Write\|MultiEdit` | background rescan of plan-like markdown (plans, specs, ADRs, roadmaps); fire-and-forget, never blocks |
| `dct-task-mirror.sh` | `PreToolUse` / `TodoWrite\|TaskCreate` | mirrors Claude Code tasks into dct as non-blocking `cc-task` checkpoints |

The Claude mirror appends: every `TodoWrite` call adds one checkpoint per listed
task, including tasks already mirrored, and mirrored checkpoints stay pending
whatever the task's status in Claude Code. They never block closing an item.

## Manual wiring

Equivalent JSON, if you prefer to edit `~/.claude/settings.json` yourself
(replace `~` with your absolute home path if your setup does not expand it):

```json
{
  "hooks": {
    "PreToolUse": [
      {
        "matcher": "Bash",
        "hooks": [
          {
            "type": "command",
            "command": "bash ~/.claude/hooks/dct-check-changelog.sh",
            "timeout": 10
          }
        ]
      },
      {
        "matcher": "TodoWrite|TaskCreate",
        "hooks": [
          {
            "type": "command",
            "command": "bash ~/.claude/hooks/dct-task-mirror.sh"
          }
        ]
      }
    ],
    "Stop": [
      {
        "hooks": [
          {
            "type": "command",
            "command": "bash ~/.claude/hooks/dct-check-changelog-on-stop.sh",
            "timeout": 5
          }
        ]
      }
    ],
    "PostToolUse": [
      {
        "matcher": "Edit|Write|MultiEdit",
        "hooks": [
          {
            "type": "command",
            "command": "bash ~/.claude/hooks/dct-plan-autoscan.sh"
          }
        ]
      }
    ]
  }
}
```

## Latency design (#354)

Both always-on hooks are structured so the common case spends **zero Python
cold starts** — a synchronous `dct` invocation costs ~200 ms, and firing two
of them on every turn was the whole of the observed latency.

### `dct-task-mirror.sh` — lean shell dispatcher

The shell does the absolute minimum: drain stdin, `jq`-check that
`tool_name` is `TaskCreate`/`TodoWrite`, then `nohup` the backgrounded
`dct _task-mirror` worker and exit. Nothing that reads config or the database
runs in the foreground. The **config gate** (`[integrations.claude].task_mirror` =
`auto`/`ask`/`off`) and the **project autodetect** live inside the worker
(`dct _task-mirror`): it reads config, resolves the project from the CWD, and
exits silently when the mode is not `auto` or the CWD is not a registered
project. `session_id` travels inside the payload, so the shell never parses it
out. Measured fast paths: non-task tool and task dispatch both under ~10 ms.

### `check-changelog-on-stop.sh` — git-first + cached verdict

Ordering is cheapest-first:

1. **git change-detection runs first.** No changed files → `exit 0` with zero
   Python. Only exempt files changed (docs/tests/config/…, see the shared
   exemption policy below) → `exit 0`. The changelog itself changed →
   `exit 0`.
2. Only when un-exempt app files changed without a changelog touch does the
   hook need the project verdict (`dct project detect` + `dct project
   manages-changelog`). That verdict is **cached per project-root path**: cache
   file under `${TMPDIR:-/tmp}`, key = `cksum` of the git top-level path, TTL
   **3600 s** (freshness checked with `find -mmin`). A cached `skip:` verdict
   short-circuits; a cached `manages:<slug>` proceeds to the unreleased-entry
   check. On a miss the two detections run once and the verdict is written.
   Stale (over-TTL) and corrupted cache files are tolerated — both are treated
   as a miss and recomputed, never crashing the hook.

Measured fast paths (`time bash …`): no-changes / exempt-only / changelog-touched
all ~40–50 ms (shell + git forks, no Python); the verdict path drops from
~415 ms on a cache miss (two Python starts) to ~50 ms on a cache hit.

## Per-branch changelog count (#801)

Changelog entries record the git branch they were written on, so both
changelog hooks count only the entries that can belong to the current commit.
The logic lives in ONE place — the shared library
`dct/hooks/dct-changelog-count.lib.sh` (K-48), sourced by both hooks; it is
not a hook and is never wired into `settings.json`:

```bash
dct_changelog_count "$project"   # sets DCT_CL_BRANCH, DCT_CL_COUNT, DCT_CL_FALLBACK
# per-branch:  dct clog count --project="$project" --branch="$b" --include-unbranched
# fallback:    dct clog count --project="$project"          (DCT_CL_FALLBACK=1)
dct_changelog_guidance           # the deny / reminder text for the path taken
```

- **This branch plus uncertain entries.** Entries of other branches describe
  code the commit does not contain and do not satisfy the gate. Entries with
  no recorded branch (written before branch tracking, or outside git) still
  count, and so do entries whose branch was only **server-detected**
  (`branch_source='server'`, K-36): that value is the MCP server process's
  checkout, not proof of where the client worked, so `--include-unbranched`
  treats it as uncertain like a missing branch (the contract lives in core).
  The count is only a gate — it never proves that an entry describes the
  staged change; `/commit` still picks its trailer set from the final staged
  diff.
- **One `--branch=<value>` word, never an empty `--branch`.** Git allows a
  branch named `-x` (`git update-ref refs/heads/-x`); passed as a separate
  word it would be parsed as an option. On a detached HEAD the hook skips
  straight to the project-wide count.
- **Version skew.** An older `dct` rejects `--branch` (non-integer output) →
  the hook falls back to the project-wide count and sets the fallback flag.
- **Guidance follows the path taken (K-33).** Only the per-branch path
  mentions other branches and offers moving an entry — and only an entry that
  describes THIS specific change; otherwise the text points to `/clog` (add a
  new entry). The fallback text says the project-wide count was used (older
  CLI, or no branch checked out) and never mentions other branches.
- **Paste-safe command.** Agents copy the guidance into a shell, and Git
  allows `;`, `$(...)` and backticks in branch names (`feat/x;true`,
  `feat/$(id)`). The offered `dct clog update <ENTRY_ID> --branch=<b>` is a
  template: the text says to replace `<ENTRY_ID>` with the entry's number
  first (pasted unedited, bash refuses the `<` redirection and runs nothing).
  The branch argument is quoted WHOLE with `printf %q`, so the edited line
  runs nothing but `dct`. The deny JSON itself is built by `jq --arg`.
- **One exemption policy (K-59).** Which changed files need an entry at all
  is decided by ONE predicate in the lib, `dct_changelog_app_files` (a stdin
  filter that prints the non-exempt paths): docs, tests, scripts, editor and
  CI config, version/manifest files, and the project instruction files —
  `AGENTS.md` (canonical), plus `CLAUDE.md` and `CLAUDE.local.md` for the
  projects that use them. It is pure shell + `grep`, so the Stop hook still
  takes its exempt-only exit without starting `dct`.
  `tests/test_hook_exemption_parity.py` runs both hooks on the same paths.
- **Own failure.** When even the fallback yields no integer (dct or its
  database is broken), or the lib cannot be found, the two hooks deliberately
  differ — the lib only reports, each hook applies its own policy:
  - `check-changelog.sh` (blocking) **fails open** — `exit 0`, the commit
    goes through. A hook must never block the host operation because of its
    own failure.
  - `check-changelog-on-stop.sh` (non-blocking) **keeps reminding** — the
    generic "Use /clog" reminder, since erring towards a reminder costs
    nothing; without the lib it cannot tell exempt files apart, so every
    changed file counts. A missing `dct` still exits silently in both hooks.

### Where the hooks find the lib

`install_hook` installs the lib into `~/.claude/hooks/` under its own name next
to the hooks (symlink, or a copy where symlinks are unavailable), and
`dct doctor` reports it under `hook_assets`. Each hook looks for the lib next
to its REAL path first — a portable `readlink` walk (no GNU `readlink -f`)
follows a symlinked hook into the package directory — then next to the path
it was invoked by, which is where a copied install keeps its copied lib.
Native Codex hooks run the scripts straight from the package directory, where
the lib sits beside them. Keep the scripts bash 3.2 compatible (macOS
`/bin/bash`: no associative arrays, `${var,,}` or `mapfile`).

## The five rules every dct hook follows

Hooks run in environments that may lack a tty (Claude Code, CI, git
pre-commit) and must never hang or block the host operation:

1. **No interactive prompts** without a tty check.
2. **Consume stdin** — Claude Code supplies JSON there; leaving it unread can
   deadlock downstream commands.
3. **Graceful degradation** when dependencies are missing
   (`command -v dct >/dev/null || exit 0`).
4. **Exit codes carry meaning** — `0` = pass-through, `2` = block with a
   structured reason; other codes avoided.
5. **Strip message content before flag inspection** — commit-message text must
   not produce false flag matches (strip `-m "message"` content before
   inspecting commit flags).

Reference implementation: `dct/hooks/check-changelog.sh`. Logic shared by
several hooks lives in a sourced `dct/hooks/*.lib.sh` (never wired; installed
beside the hooks — `HOOK_LIBS` in `dct/integrations/claude.py`), while each
hook keeps its own failure policy; commands a hook prints for pasting quote
every interpolated argument with `printf %q`.
