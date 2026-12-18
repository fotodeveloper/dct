# dct — Deterministic Context Tracker

[![PyPI version](https://img.shields.io/pypi/v/dctracker.svg)](https://pypi.org/project/dctracker/)
[![Python 3.11+](https://img.shields.io/badge/python-3.11+-blue.svg)](https://www.python.org/downloads/)
[![CI](https://github.com/fotodeveloper/dct/actions/workflows/ci.yml/badge.svg)](https://github.com/fotodeveloper/dct/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](https://github.com/fotodeveloper/dct/blob/main/LICENSE)

**Pick up a project in Claude Code or Codex where the last session left off.** DCT keeps tasks, decisions, plans and handoffs in one database across your projects. Start with local SQLite or connect to PostgreSQL. You can also use the CLI or connect another client through 81 MCP tools.

[Install DCT](https://github.com/fotodeveloper/dct#quickstart-for-claude-code-and-codex) · [Compare client features](https://github.com/fotodeveloper/dct/blob/main/docs/integrations.md#capability-matrix) · [Visit dctools.dev](https://dctools.dev)

## What's new in 1.9.0

- **Guided setup in 11 languages.** Configure one or both assistants in the terminal or in your conversation. Run `dct doctor` to check the installation.
- **Preview a Markdown plan before importing it.** See which headings become sections, which checkboxes become checkpoints and where DCT will add invisible markers.
- **Review triage.** See the context and proposed action together. Expand a finding to compare the evidence and see when a reviewer changed their recommendation.
- **Optional usage statistics.** You decide whether to share installation progress and weekly activity counts. Read the [privacy notice](https://dctools.dev/privacy/#en) online or run `dct privacy` offline.

## Why dct?

Suppose a release is waiting for a manual check. Record the decision, add an approval checkpoint and save a handoff. In the next session, either assistant can look up the issue, explain why it is still open and show what needs to happen next. DCT blocks resolution until the required check passes.

| Ask your assistant | What DCT can show or do |
|---|---|
| “What still needs my approval?” | List tasks waiting for approval, including work outside the current sprint. |
| “Why did we choose this database?” | Retrieve a decision, the alternatives considered and any later decision that replaced it. |
| “Which review issues keep coming back?” | Trace recurring findings across reviews and turn an agreed fix into a linked task. |
| “What changed since the last release?” | List unreleased changelog entries and narrow them to a branch or worktree. |
| “Where did we stop?” | Retrieve the handoff, current sprint and pending checkpoints in one request. |

Ask your assistant to "track this", "record what changed" or "show the next checkpoint". The Claude Code integration comes with 14 slash-command skills and four automation hooks. The Codex integration includes the same 14 workflows and experimental native hooks. Other MCP clients need their own workflow instructions.

## What a session looks like

Tracking happens in the conversation you're already having — one working session, and the morning after:

```text
> track this: parser crashes on empty frontmatter
Created issue #12 in myproj (P2, open)

> I fixed the frontmatter crash
Changelog entry added (unreleased) — issue #12 resolved

> /handoff
Sprint preserved; handoff prompt stored for the next session

# next morning, new session
> /pickup
Handoff: "Frontmatter crash is fixed; release when CI is green."
Proposed first action: /release
```

No forms, no context switch. Handoff and pickup workflows are packaged as skills for Claude Code and Codex; other MCP clients can use the `handoff_work` and `pickup_work` tools directly. The example uses Claude Code skills, including `/release`; Codex currently packages `clog`, `commit`, `dct-import`, `dct-init`, `handoff`, `pickup`, `plan-resolve-uncertain`, `plan-status`, `release`, `track`, `track-list`, `track-resolve`, `track-update`, `triage`. The tracking, session, and release workflows are described below.

## Installation

### Quickstart for Claude Code and Codex

**On macOS or Linux**, download [install_dct.sh from the latest DCT release](https://github.com/fotodeveloper/dct/releases/latest/download/install_dct.sh). For an earlier version, choose the asset on that [release's page](https://github.com/fotodeveloper/dct/releases). Each release installer pins fresh installations to its own PyPI version. From the directory you want to track, run:

```sh
sh ~/Downloads/install_dct.sh
```

**Installing through an assistant?** Ask Claude Code or Codex to install DCT in the current project using the downloaded installer. The assistant should run the same command without options first. When no terminal is attached, or when DCT detects an assistant, the default invocation returns a JSON setup plan. The package may be installed at this point, but project and client setup still need your choices. On Windows, run `dct setup` after the package installation below.

**For assistants** — Ask the localized setup questions in the conversation. Keep `--via-assistant` on setup commands and read stdout as one JSON object. For PostgreSQL, confirm the target and use an available service, ask for connection settings without a password, or offer entry outside the chat. The macOS dialog displays the typed value. Never request a connection URL or password in chat. When a statistics question appears, show its summary and wait for a separate, explicit answer. Offer details and the privacy policy on request. If `needs_input` asks about network access, ask that question separately before restart. Only after Yes and a temporary host grant, run the supplied retry command once. Then restart the client and verify a task by ID.

**On Windows**, run `python -m pip install "dctracker[mcp,pg]"` in a persistent Python 3.11+ environment. From the project directory, run `dct setup` in that environment.

**From a source checkout on macOS or Linux**, run `sh /path/to/dct/scripts/install.sh --from-checkout` from the directory you want to track. A fresh installation copies that checkout. Rerunning the script reuses a compatible installation, including after a source update. To refresh a copy originally installed by uv, run `uv tool install --reinstall "/path/to/dct[mcp,pg]"` with the same Python and any other extras you selected.

For development on any platform, open the DCT checkout in a persistent virtual environment and run `python -m pip install -e ".[mcp,pg]"`. For a source snapshot on Windows, omit `-e`. Repeat the pip command when dependencies change or to refresh a snapshot. From the project you want to track, run `dct setup` in that same environment.

### Choose your setup

The shell installer obtains uv and Python if needed and installs DCT with MCP and PostgreSQL support. It reuses a compatible installation at its current version. Run the same command again to resume a partial setup.

- **Quick setup** keeps your existing database or creates local SQLite on first use.
- **Advanced setup** lets you select a SQLite file or connect to PostgreSQL.
- **Client selection** installs skills, MCP registration, hooks and managed instructions at user scope for the clients you choose.

### Optional statistics

All features work if you decline. In the terminal, **Enter means Yes** and starts sharing immediately. Choose **No** to decline. In chat, the assistant waits for your explicit answer. If the network blocks the first report, the assistant may ask separately for a single retry.

Open **Details** and then **Privacy Policy** to see the full notice and reporting address. Run `dct install-stats off` to stop sharing and discard pending reports.

### Verify the integration

Open a fresh terminal, start the selected client in the project directory and ask it to add a task. Open a second session and ask for the task by its returned ID. In Codex, review the installed hook commands in `/hooks` to enable the automation you want. See the [setup options and optional usage statistics](https://github.com/fotodeveloper/dct/blob/main/docs/integrations.md#first-installation) for noninteractive setup, advanced installations, diagnostics and the exact measurement fields.

The PyPI package is `dctracker` and the command is `dct`. If you manage your own runtime, use Python 3.11+ with SQLite 3.35+ for local storage. The CLI and MCP server also work independently of either client.

### Codex integration

Select Codex during setup and start a fresh Codex session to load the integration. The adapter installs MCP configuration,
`clog`, `commit`, `dct-import`, `dct-init`, `handoff`, `pickup`, `plan-resolve-uncertain`, `plan-status`, `release`, `track`, `track-list`, `track-resolve`, `track-update`, `triage` skills, and managed `AGENTS.md`
instructions. It preserves existing configuration and reports conflicting
files. The 14 packaged workflows share complete contracts; their availability is separate from client/runtime acceptance evidence. `dct-init`, `dct-import` and `plan-resolve-uncertain` require explicit invocation. Both clients receive their complete workflow contracts from one authored source.

Native hooks are **experimental**: changelog checks, stop reminders and
apply-patch autoscan require the supported host events, runtime dependencies,
and review/trust through `/hooks`. Plan mirroring additionally requires the
client to expose and emit `update_plan`; it records observed snapshots rather
than synchronizing task status. It is not available merely because the assistant
describes a plan in chat. Current runtime validation targets the local POSIX client.
See the [integration guide and capability matrix](https://github.com/fotodeveloper/dct/blob/main/docs/integrations.md)
for repair, upgrade, uninstall, runtime diagnostics and limitations.

Fresh Claude → Codex handoff and the installed pickup skill were exercised on
an isolated database without passing the previous transcript. A controlled
nine-session comparison measured median main-model input of 24,926 tokens for
one DCT pickup tool versus 23,006 for exactly the same response bytes read from a
file, an increase of approximately 8.35%. All trials returned the correct answer;
cache behavior varied, and separate guardian work means these main-task figures
are not complete billing totals. DCT's demonstrated benefit here is recovering
structured work state, not token savings. See the [acceptance evidence](https://github.com/fotodeveloper/dct/blob/main/docs/codex-acceptance.md) and [controlled benchmark results](https://github.com/fotodeveloper/dct/blob/main/docs/benchmark-codex.md#controlled-results).

### Other MCP clients: manual setup

The 14 Claude Code skills, 4 Claude hooks and 14 Codex skills are host integrations. The 81 MCP tools and CLI provide the common tracking surface. Other clients use **generic MCP support with manual setup**; no client-specific skills, hook parity or acceptance test is implied. Register `dct server` as a stdio server using the configuration format required by your client. A common JSON shape is:

```json
{ "mcpServers": { "dct": { "command": "dct", "args": ["server"] } } }
```

Provide workflow instructions for your assistant to select and combine these tools. Relevant starting points: `/track` → `create_item`, `/track-list` → `list_items`, `/pickup` → `pickup_work`, `/handoff` → `handoff_work`, `/clog` → `add_changelog`, `/release` → the local `dct release` workflow (the ledger tools `release_changelog` / `advance_release` serve a project's own release tool). These tool mappings are not substitutes for complete commit/release workflows. To teach your assistant *when* to reach for them, adapt the [dct reference](https://github.com/fotodeveloper/dct/blob/main/dct/assets/dct-reference.md) for your client and point its rules file at it, as the [CLAUDE.md pointer](https://github.com/fotodeveloper/dct/blob/main/dct/assets/claude-md-snippet.md) does for Claude Code.

### Troubleshooting

- **`dct: command not found` after install** — the install location isn't on your `PATH`. For `uv tool` / `pipx`, run their `ensurepath` helper (`uv tool update-shell` or `pipx ensurepath`) and restart the shell.
- **PostgreSQL connection fails at `dct init`** — either start your local Postgres and re-run, or just pick the **SQLite** default (the answer to the backend prompt) — it needs no server and works everywhere. If the error mentions `psycopg` or a missing module instead, reinstall with the `pg` extra: `uv tool install 'dctracker[mcp,pg]'`.
- **MCP tools don't show up in your client** — the MCP server is a per-session subprocess, so newly registered tools (or a reinstall) appear only after you **restart the session** — in Claude Code and any other MCP client alike. Start a fresh session and they'll be there.
- **Plans/decisions tools fail with `No module named 'ulid'`** — your installed tool environment predates the `python-ulid` dependency. Upgrade it: `uv tool upgrade dctracker` (or reinstall via your chosen option above).

### Updating

dct runs a passive, offline-safe update check — a cached PyPI probe (refreshed at most once a day, never blocking) surfaces a one-line "newer release available" nudge on the CLI and in the MCP server instructions. Opt out with `[update] check = false` in the dct config file (`dct config path` shows where it lives). When a newer version exists:

```bash
dct upgrade    # detects install method (uv tool / pipx / pip), upgrades, re-links skills + hooks
```

`dct upgrade` refreshes the skill/hook symlinks and prunes any that the new package dropped. Editable/dev checkouts print `git pull` guidance instead (no package to upgrade). Run it at a session boundary — skill descriptions and the MCP server pick up the new code on the next session, migrations on the next engine bootstrap.

## The tracking loop: `/track` → work → `/track-resolve`

The foundation everything else builds on. An **item** is one unit of work —
an `issue`, `todo`, `feature`, `idea`, or `improvement` — with a priority
(`P1`–`P3`, `future`), notes added over time, and **checkpoints**: acceptance
criteria your assistant sketches before coding and checks off in real time
as it works. Say "track this: parser crashes on empty frontmatter" and the
item exists; say "done with #12" and it resolves, with a resolution note in
the ledger. Because every project writes to the same database, "what's open
everywhere?" is one query, not a tour of a dozen TODO.md files. Illustrative
cross-project view:

```text
> /track-list P1
myproj   #12 issue P1 in_progress [2/4]  parser crashes on empty frontmatter
website  #31 todo  P1 open               rotate API keys before launch
```

Checkpoints can also be **gates** — `dogfood`, `security`, `review`,
`approval`, or any custom kind you invent — that block an item from
resolving until each is done or consciously rejected: a feature is finished
when the database says so, not when the conversation has moved on.

## The session loop: `/handoff` → `/pickup`

AI coding sessions end; your context shouldn't.

**Ending a session — `/handoff`** stores a short prompt for whoever comes next
(usually you, tomorrow). Sprint membership changes only when explicitly
requested; otherwise it is preserved. **Starting a session — `/pickup`** reads the newest unconsumed
handoff, shows the sprint with checkpoint progress, and proposes the first
action, so the session starts in the middle of the work rather than from a
cold "what were we doing?" The sprint is the durable set of what's in flight
right now: it survives between sessions. Resolving an item removes it from the open-work
view while retaining its sprint membership as completion history. Illustrative session start:

```text
> /pickup
Handoff (2026-07-05, scope: sprint-15):
  "Theme tokens are merged; wire the toggle into settings next.
   The Safari session fix (#12) still awaits review."
Sprint: 3 items — #12 in_progress [2/4], #31 open, #7 open
Proposed first action: #12 — wire the theme toggle into settings.
```

Handoffs live in the database: several can coexist per project
(`scope` tags disambiguate parallel workstreams), consuming one preserves it
in the ledger, and an unconsumed one can be amended in place. Available as
skills in Claude Code and the Codex integration, MCP tools, and
the CLI — full catalogue in
[docs/mcp-tools.md](https://github.com/fotodeveloper/dct/blob/main/docs/mcp-tools.md).

## Review triage

Suppose two reviewers flag the same rounding error. One recommends an immediate
fix and the other wants a failing test first. Ask the assistant to use `triage`
to record the finding, collect both proposals and show the evidence side by side.

1. Open the generated HTML page to compare proposals, inspect dependencies and see how a recommendation changed.
2. Choose an action or leave the question open. Return your answers to the assistant so DCT can record them.
3. Turn a finding marked for a fix, verification or backlog into a linked task. When it appears again, ask for earlier reviews of the same finding.

The page renders the saved review. You can rebuild it from DCT and keep it local.
See the [triage tools](https://github.com/fotodeveloper/dct/blob/main/docs/mcp-tools.md#triage-17).

## From changelog to release

Use `/clog` in Claude Code or ask your assistant to record a changelog entry while the change is fresh. For example, ask the
assistant to add “Fix rounding on invoices with partial refunds” and link it to
the issue. You can edit or withdraw unreleased entries, filter them by branch
or worktree and export a [Keep a Changelog](https://keepachangelog.com) file.

With the relevant hook active, DCT can block a recognized agent commit if a
tracked project has no matching unreleased entry. The `/release` workflow checks
which entries the commits actually cover. Review the proposed version, changes,
files and push destination before approving the release. If a step is interrupted,
the workflow can verify what finished and resume.

## Plans: your markdown, indexed

Ask your assistant to use `dct-import` to preview a Markdown plan. For example,
a heading called “Refunds” and a checkbox called “Test partial refunds” appear
as a section and a checkpoint. The preview shows which lines will get HTML comments. It leaves the file and database unchanged.
You can edit the file yourself and request another preview. On import, DCT
adds stable ULID anchors to the file and keeps progress in the database.
If the inputs change, the approval from the previous preview no longer applies.

With the Claude Code autoscan hook enabled, edits to plan files trigger a rescan.
You can also run
`dct plan rescan <file>`. Local classification rules are the default and leave unknown headings
unresolved; a configured command can optionally enrich them. A plan checkpoint
can be promoted to a tracked item, a section to an item or a whole sprint —
planning and tracking stay one system.

Full guide — concepts, ULID anchors, ingest pipeline, classification rules,
and promotion to items/sprints: **[docs/plans.md](https://github.com/fotodeveloper/dct/blob/main/docs/plans.md)**.

## Features

- **Centralized tracking** — one database for all your projects
- **Session handoffs** — end a session with a stored prompt; `/pickup` resumes the next one mid-work
- **Project changelogs** — choose a Markdown file per project and control the commit check with `dct project changelog <slug> on` or `off`
- **Plans, specs, roadmaps, ADRs** — index markdown plans with stable ULID anchors; state in DB, content stays in markdown
- **First-class sprints** — a named, goal-scoped *current work* set with persistent membership and completion history
- **Decision records** — ADRs, sprint amendments, inline plan decisions with multi-anchor linkage
- **Plan classification** — deterministic heading rules by default; optional configured-command enrichment
- **Plan rescans** — the optional Claude Code hook checks edits to recognized plan files
- **MCP server** — 81 tools over stdio via the official MCP SDK 2.x; client configuration and supported workflow features vary
- **CLI** — fast `dct` command for hooks and scripts
- **Skills** — Claude Code slash commands (`/track`, `/clog`, `/triage`, `/dct-import`, `/plan-status`, …); 14 Codex workflows
- **Record history** — notes accumulate, unconsumed handoffs can be edited and a new decision can supersede an earlier one
- **DB portable** — SQLite (zero setup) or PostgreSQL

## Usage

### CLI

```bash
# Items
dct add myproj todo "Fix parser crash" --priority P1 --tags "parser,crash"
dct list                              # All open items, all projects
dct list myproj --priority P1         # P1 items in myproj
dct list myproj --tag parser          # Items carrying the "parser" tag
dct show 42                           # Full item details with notes
dct update 42 --status in_progress
dct update 42 --tags "perf,arch"      # Full replace of the tag set (--tags "" clears)
dct note 42 "Found root cause in tokenizer"
dct resolve 42 --resolution "Fixed in commit abc123"

# Tags (global dictionary, shared by every project)
dct tags list
dct tags add perf --description "performance work"
dct tags merge test tests             # Fold "test" into "tests"

# Changelog (project auto-detected from CWD; --project overrides)
dct clog add added "New Python parser support" --project myproj
dct clog list --project myproj --unreleased
dct clog count --project myproj       # Used by hooks
dct clog count --branch feat/x --include-unbranched   # This branch + unbranched/server-detected
dct clog release 1.1 --project myproj --proposal-digest <p> --push-remote origin --push-branch main --push-url <url> --confirm  # Alias of `dct release apply` that derives the plan itself (after `dct release prepare`): commit, tag, push to the approved target (run from a checkout)
dct clog release --patch --entries 12,15 --proposal-digest <p> --confirm --no-push   # Only these (proven) entries; a local release
dct clog update 12 --branch feat/x    # Amend an unreleased entry
dct clog delete 12                    # Soft-delete an unreleased entry
dct clog export --project myproj --output changelog.md

# Release workflow (each subcommand also takes --json)
dct release plan --patch              # Read-only: proven / unproven entries, range, index state
dct release attest --entries 16 --confirm             # Empty attestation commit for unproven entries
dct release plan --patch --entries 12,15 --json       # The snapshot to approve (snapshot_digest)
dct release prepare --patch --entries 12,15 --plan-digest <digest>         # Isolated version sync → the file list and the push target to approve
dct release apply --patch --entries 12,15 --plan-digest <digest> --proposal-digest <p> --push-remote origin --push-branch main --push-url <url> --confirm  # Stamp, changelog, files, commit, tag, push to the approved target (or --no-push: local)
dct release resume                    # Finish an interrupted release (verifies every effect; the stored consent, no new approval)
dct release abandon --version 1.1 --reason "broken build" --confirm
dct release reconstruct --version 1.0 --confirm       # Record a release made before release records
dct release takeover --version 1.0 --no-push          # Preview: hand a record without consent to dct (then --takeover-digest <d> --confirm, resume)
dct release version-files                             # Show the version-file contract (--set a,b | --none, --confirm)

# Projects
dct project add myproj /path/to/myproj --name "My Project"    # Version auto-detected
dct project list
dct project detect                                            # Print current project slug (for hooks)
dct project rename myproj --slug myproj2 --name "Rebranded"   # Rename in-place, project_id stable
dct project set-version myproj 1.1                            # Post-factum version fix
dct project changelog myproj off      # Opt out of changelog enforcement (on by default)
dct project changelog-path myproj docs/CHANGELOG.md           # Explicit Markdown changelog path (--detect: detect the tracked one again)

# Plans
dct plan rescan /path/to/docs/plans/2026-04-17-feature.md     # Idempotent rescan; hook entrypoint
dct plan rescan $FILE --quiet --resolve-uncertain             # Hook-mode flags

# Checkpoints (item-level)
dct checkpoint add 42 "Write parser"
dct checkpoint list 42
dct checkpoint done 3                 # Mark CP #3 as done
dct checkpoint reject 4               # Scope-change, keep in ledger

# Sprints (first-class, named units of work; /handoff manages the current-sprint set)
dct sprint list --status active
dct sprint create "Payments hardening" --code pay-1 --goal "Close the P1 backlog"
dct sprint show 3                     # Details + linked items
dct sprint activate 3                 # Shortcuts: activate / complete / defer

# Session edges (same composed ops the /pickup and /handoff skills use)
dct pickup                            # Snapshot: sprint, handoffs, gates, decisions
                                      # (read-only — --consume defaults to never)
dct handoff create --prompt-file - --add-items 22,6   # Sprint change + handoff, one transaction
                                      # --remove-items cuts scope, --items replaces;
                                      # omit all three to leave the sprint untouched
dct handoff update 12 --prompt "Wire the toggle into settings next"

# Triage of review findings (the /triage skill drives these)
dct triage record rev-1 --from-file findings.json          # Consolidated findings into the ledger
dct triage suggest rev-1 --from-file proposals.json --by codex   # A counter-model's proposals
dct triage export rev-1 --blind       # The cards without recommendations, for the counter-model
dct triage page rev-1 --out page/index.html   # The triage page, built from the ledger
dct triage decide rev-1 --from-text answers.txt --decided-by owner --source chat
dct triage close rev-1 --source chat  # Undecided findings stay recorded as left open

# Review coverage: did the reviewers read every changed file to its end?
dct review coverage --log review.stderr.log --base main

# Config
dct config get integrations.claude.task_mirror   # Read a dotted config key
dct config path                       # Show resolved config/data locations
```

## MCP Tools

DCT exposes **81 MCP tools**. Claude Code and Codex use the same server.
A project-scoped call can usually infer the project from the working directory.
Use an explicit project when working across repositories.

| Workflow | Tools | Examples of what you can do |
|---|---:|---|
| Projects and tags | 4 | Discover registered projects, inspect tag usage and merge duplicate tags. |
| Tasks and checkpoints | 11 | Search by priority or pending gate, add notes and reopen a check when a test fails. |
| Sprints | 11 | Plan a sprint, change its scope and find work that has stalled. |
| Handoffs and session context | 9 | Inspect current work, save next steps and resume a specific handoff in another client. |
| Plans | 14 | Preview a file, classify sections and turn a checkpoint into a task or a section into a sprint. |
| Decisions | 4 | Record alternatives, edit a decision or link it to a replacement. |
| Review triage | 17 | Collect proposals, record verification, inspect recurring findings and create linked tasks. |
| Changelog and releases | 11 | Draft and export entries, inspect a release and record verified progress. |

The [full tool reference](https://github.com/fotodeveloper/dct/blob/main/docs/mcp-tools.md)
lists every operation. Use the CLI to register projects, generate the triage
page and run the Git steps of a release.

## Web viewer

`dct web` runs a localhost-only, **read-only** browser dashboard over all registered projects (items, sprints, plans, changelog, decisions, handoffs, plus Radar / Backlog-Health / Velocity analytics) with live SSE refresh. It binds `127.0.0.1` only — no auth, single-user. Install the optional extra first:

```bash
uv tool install 'dctracker[web,mcp,pg]'   # or: pipx install 'dctracker[web]' — adds flask + markdown
dct web start               # start the daemon → prints http://localhost:8787
dct web start --open        # open the browser after starting
dct web status              # show pid + URL
dct web stop                # SIGTERM the daemon
```

If the preferred port (default `8787`) is busy, the daemon auto-selects the next free port (disable with `--no-fallback`). Configure defaults under `[web]` in the dct config file.

![dct web viewer — read-only dashboard over all registered projects](https://raw.githubusercontent.com/fotodeveloper/dct/main/docs/assets/web-viewer.png)

## Integration with Claude Code

Claude Code has the established packaged integration. Since 1.6.0 DCT generates both clients' 14 skills, the full fallback and the concise reference from `dct/skill_sources`, with freshness checks in CI and package builds. `dct init` installs the shared reference and offers a short pointer in `~/.claude/CLAUDE.md`; the pointer names the actual resolved platform config path. Claude's owned legacy alias remains usable. Use the installer to render [the pointer template](https://github.com/fotodeveloper/dct/blob/main/dct/assets/claude-md-snippet.md); its `{{reference_path}}` slot is filled at installation. Both clients read the [reference](https://github.com/fotodeveloper/dct/blob/main/dct/assets/dct-reference.md) on demand, and per-client uninstall retains it for other clients. See [reference lifecycle details](https://github.com/fotodeveloper/dct/blob/main/docs/integrations.md#shared-reference-and-managed-pointers).

### Skills

| Skill | Purpose |
|---|---|
| `/track` | Create a tracked item |
| `/track-list` | List/search items |
| `/track-update` | Update item fields |
| `/track-resolve` | Resolve/close items |
| `/clog` | Add changelog entry |
| `/commit` | Conventional commit with version suffix + changelog gate |
| `/release` | One workflow: proof plan → version files + push target approved → stamp, `changelog.md` section, version bump, commit, tag, push |
| `/pickup` | Session start — read handoff, show sprint, propose first action |
| `/handoff` | Session end — flag sprint items, write handoff prompt |
| `/dct-import` | Discover + multi-select + ingest plan-like markdown files |
| `/dct-init` | Bootstrap dct + register the current project (interactive) |
| `/plan-status` | Cross-plan progress dashboard |
| `/plan-resolve-uncertain` | Classify uncertain plan sections with configured rules/command or explicit manual choices |
| `/triage` | Review findings through the triage ledger — record the consolidated findings, build and publish the page from the ledger, take an agent's proposals, close with the owner's answers |

## Global Hooks

`dct init` **symlinks** four hooks into `~/.claude/hooks/` (→ the packaged `dct/hooks/`; an editable/dev install keeps them live-editable from the repo) and — with your consent — **wires them into `~/.claude/settings.json` automatically**. The wiring is an idempotent merge: hooks you already have (dct or your own, in any placement) are never touched, and the file is backed up before the first write. Re-run any time:

```bash
dct hooks wire            # idempotent; safe after upgrades or manual edits
```

| Hook | Event | Purpose |
|---|---|---|
| `dct-check-changelog.sh` | PreToolUse (`Bash`) | blocks `git commit` when app code changed but no unreleased changelog entry exists — once the hook is wired, enforcement is **on by default** per project; opt out via `dct project changelog <slug> off` |
| `dct-check-changelog-on-stop.sh` | Stop | session-end reminder about pending unreleased entries (same per-project gate) |
| `dct-plan-autoscan.sh` | PostToolUse (`Edit\|Write\|MultiEdit`) | background rescan of plan-like MD files; fire-and-forget |
| `dct-task-mirror.sh` | PreToolUse (`TodoWrite\|TaskCreate`) | mirrors Claude Code tasks into dct as `cc-task` checkpoints |

Manual wiring reference (full JSON) and the five rules every dct hook follows: [docs/hooks.md](https://github.com/fotodeveloper/dct/blob/main/docs/hooks.md).

## Configuration

dct reads its config from the platform config dir — `~/.config/dctools/dct.toml` on Linux and macOS, `%LOCALAPPDATA%\dctools\dct.toml` on Windows — with a permanent fallback to a legacy `~/.claude/dct.toml` (run `dct migrate-home` to move an old install). The minimal config is just the database URL:

```toml
[database]
url = "sqlite:////path/to/dct.db"
# or: url = "postgresql+psycopg://localhost:5432/dct"
```

The `DCT_DATABASE_URL` environment variable overrides `[database].url`. For the full reference (`[classification]`, `[integrations.claude]`, `[web]` sections), the database schema, MCP scope precedence, and project auto-detection mechanics, see **[docs/architecture.md](https://github.com/fotodeveloper/dct/blob/main/docs/architecture.md)**.

## Testing

```bash
.venv/bin/pytest -q                    # All tests
.venv/bin/pytest tests/test_plan_parser.py -v          # Parser only
.venv/bin/pytest tests/test_plan_ingest.py -v          # Ingest + sticky-resolved semantics

# MCP server smoke (boot + tool list)
uv run --no-project --with 'mcp' --with sqlalchemy --with 'psycopg[binary]' \
  python -c "import asyncio; from dct.mcp.server import mcp; \
  print(len(asyncio.run(mcp.list_tools())), 'tools')"
```

## Contributing

Bug reports, feature ideas, and PRs are welcome — see
[CONTRIBUTING.md](https://github.com/fotodeveloper/dct/blob/main/CONTRIBUTING.md)
for dev setup (uv venv + pytest), commit conventions, and how to add MCP
tools or skills.

## License

MIT — see [LICENSE](https://github.com/fotodeveloper/dct/blob/main/LICENSE).
