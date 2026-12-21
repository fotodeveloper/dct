# dct — Deterministic Context Tracker

[![PyPI version](https://img.shields.io/pypi/v/dctracker.svg)](https://pypi.org/project/dctracker/)
[![Python 3.11+](https://img.shields.io/badge/python-3.11+-blue.svg)](https://www.python.org/downloads/)
[![CI](https://github.com/fotodeveloper/dct/actions/workflows/ci.yml/badge.svg)](https://github.com/fotodeveloper/dct/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](https://github.com/fotodeveloper/dct/blob/main/LICENSE)

**Pick up where you left off, whether it’s been a day or a month.**

DCT keeps tasks, decisions, plans and handoffs in one database across your projects. Ask Claude Code or Codex what was left open, why you made a decision and what to do next. You can start in one assistant and continue in the other.

Start with local SQLite or connect to PostgreSQL. DCT also provides a CLI and 81 MCP tools.

[Install DCT](https://github.com/fotodeveloper/dct#quickstart-for-claude-code-and-codex) · [Compare client features](https://github.com/fotodeveloper/dct/blob/main/docs/integrations.md#capability-matrix) · [Visit dctools.dev](https://dctools.dev)

## Why dct?

When you switch between projects, the details fade. You might remember picking SQLite over PostgreSQL but forget why, how far the migration got or which test you wanted to run before shipping.

The reasoning may be buried in an old conversation. DCT stores the decisions you record alongside your tasks, plans and checkpoints. Your assistant can look them up in a fresh session, even if you’ve switched tools.

| Ask your assistant | What DCT can show or do |
|---|---|
| “What still needs my approval?” | List tasks waiting for approval, including work outside the current sprint. |
| “Why did we choose this database?” | Retrieve a decision, the alternatives considered and any later decision that replaced it. |
| “Which review issues keep coming back?” | Trace recurring findings across reviews and turn an agreed fix into a linked task. |
| “What changed since the last release?” | List unreleased changelog entries and narrow them to a branch or worktree. |
| “Where did we stop?” | Retrieve the handoff, current sprint and pending checkpoints in one request. |

Once you’ve set up DCT, Claude Code and Codex can usually tell from the conversation when to use it. Simple requests like “track this”, “record what changed” or “show the next checkpoint” are often enough. You don’t need to mention DCT or memorize commands.

For a specific workflow such as importing a plan, ask for `dct-import` by name.

## Try it in two sessions

Use the same project and DCT database in both sessions. Here is an example of how the conversation might go.

```text
Claude Code · today

> Add a bug. When I go back from a product, the list jumps to the top.
  Issue #12 added. Restore the scroll position on return.

> Keep it open until I’ve checked it on my phone.
  Added a manual approval checkpoint to #12.

Codex · tomorrow

> What do I still need to check?
  #12 is waiting for you. Open a product on your phone, go back
  and check that the list stays where you left it.
```

You can run both sessions in the same assistant, too.

Claude Code and Codex can both save a handoff, track a task and look up a decision. Claude Code comes with 14 slash-command skills and four automation hooks. Codex supports the same 14 workflows and has experimental native hooks. See the [client comparison](https://github.com/fotodeveloper/dct/blob/main/docs/integrations.md#capability-matrix) for setup requirements.

## Installation

### Quickstart for Claude Code and Codex

**On macOS or Linux**, download [install_dct.sh from the latest DCT release](https://github.com/fotodeveloper/dct/releases/latest/download/install_dct.sh). Installers are available for DCT 1.9.0 and later. For a specific version, choose the asset on that [release's page](https://github.com/fotodeveloper/dct/releases). Each release installer pins fresh installations to its own PyPI version. From the directory you want to track, run:

```sh
sh ~/Downloads/install_dct.sh
```

**Installing through an assistant?** Ask Claude Code or Codex to install DCT in the current project using the downloaded installer. The assistant should run the same command without options first. When no terminal is attached, or when DCT detects an assistant, the default invocation returns a JSON setup plan. The package may be installed at this point, but project and client setup still need your choices. On Windows, run `dct setup` after the package installation below.

**For assistants** — Ask the localized setup questions in the conversation. Keep `--via-assistant` on setup commands and read stdout as one JSON object. For PostgreSQL, confirm the target and use an available service, ask for connection settings without a password, or offer entry outside the chat. The macOS dialog displays the typed value. Never request a connection URL or password in chat. When a statistics question appears, show its summary and wait for a separate, explicit answer. Offer details and the privacy policy on request. If `needs_input` asks about network access, ask that question separately before restart. Only after Yes and a temporary host grant, run the supplied retry command once. Then restart the client and verify a task by ID.

**On Windows**, run `python -m pip install "dctracker[mcp,pg]"` in a persistent Python 3.11+ environment. From the project directory, run `dct setup` in that environment.

**Hook automation** needs `bash`, `git` and `jq` on PATH. On Windows, Git for Windows provides bash. Install jq separately and keep the environment's Scripts directory on PATH. Without these tools, setup installs MCP and skills, reports the missing tools and exits with a nonzero status. Install the tools, run `dct doctor --client <client>` and restart the client.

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

Select Codex during setup and start a fresh session. The adapter installs MCP configuration and the skills DCT for Codex currently packages — `clog`, `commit`, `dct-import`, `dct-init`, `handoff`, `pickup`, `plan-resolve-uncertain`, `plan-status`, `release`, `track`, `track-list`, `track-resolve`, `track-update`, `triage`.

DCT preserves existing settings, adds its instructions to `AGENTS.md` and reports conflicts. The 14 packaged workflows use the same definitions as in Claude Code. Request `dct-init`, `dct-import` and `plan-resolve-uncertain` explicitly.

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

Provide workflow instructions for your assistant to select and combine these tools. Relevant starting points: `/track` → `create_item`, `/track-list` → `list_items`, `/pickup` → `pickup_work`, `/handoff` → `handoff_work`, `/clog` → `add_changelog`, `/release` → the local `dct release` workflow (the ledger tools `release_changelog` / `advance_release` serve a project's own release tool). These tool mappings are not substitutes for complete commit/release workflows. To teach your assistant *when* to reach for them, adapt the [dct reference](https://github.com/fotodeveloper/dct/blob/main/dct/assets/dct-reference.md) for your client and point its rules file at it, as the [CLAUDE.md pointer](https://github.com/fotodeveloper/dct/blob/main/dct/assets/claude-md-snippet.md) does for Claude Code. Complete, client-neutral instructions for all 14 workflows are in [docs/assistant-fallbacks.md](https://github.com/fotodeveloper/dct/blob/main/docs/assistant-fallbacks.md); point your assistant's rules file at the sections you need.

### Troubleshooting

- **`dct: command not found` after install** — the install location isn't on your `PATH`. For `uv tool` / `pipx`, run their `ensurepath` helper (`uv tool update-shell` or `pipx ensurepath`) and restart the shell.
- **PostgreSQL connection fails during `dct setup` (or `dct init`)** — either start your local Postgres and re-run, or choose **SQLite** as the database. It needs no server and works everywhere. If the error mentions `psycopg` or a missing module instead, reinstall with the `pg` extra: `uv tool install 'dctracker[mcp,pg]'`.
- **MCP tools don't show up in your client** — the MCP server is a per-session subprocess, so newly registered tools (or a reinstall) appear only after you **restart the session** — in Claude Code and any other MCP client alike. Start a fresh session and they'll be there.
- **Plans/decisions tools fail with `No module named 'ulid'`** — your installed tool environment predates the `python-ulid` dependency. Run `dct upgrade`, or use the package manager that installed DCT: `uv tool upgrade dctracker`, `pipx upgrade dctracker` or, in its Python environment, `python -m pip install -U dctracker`.

### Updating DCT

DCT checks PyPI in the background and caches the result for 24 hours. When a newer version is available, the CLI and MCP server instructions can show a notice. To disable the check, set `check = false` under `[update]` in the configuration file shown by `dct config path`.

To update DCT itself, run this command between sessions.

```sh
dct upgrade
```

DCT detects uv, pipx or pip and refreshes the installed integrations. This includes the pinned uv installation made by `install_dct.sh`. If DCT can't safely update a customized uv tool, it shows the steps to do it yourself. For an editable checkout it gives instructions for updating the source. Start a new assistant session to load the updated MCP server and skill descriptions.

## What's new in 1.9.0

- **Guided setup in 11 languages.** Configure one or both assistants in the terminal or in your conversation. Run `dct doctor` to check the installation.
- **Markdown plans.** Check how DCT will organize a plan into sections and checkpoints before importing it.
- **Review triage.** See the context and proposed action together. Expand a finding to compare the evidence and see when a reviewer changed their recommendation.
- **Optional usage statistics.** You decide whether to share installation progress and weekly activity counts. Read the [privacy notice](https://dctools.dev/privacy/#en) online or run `dct privacy` offline.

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

To leave work for another session, say “Let’s wrap up for today.” The assistant can draft a handoff with the next step. Review it before saving. Your sprint stays as it is unless you ask to change it.

In the next session, say “Let’s continue.” If one handoff matches, DCT can pick it up directly. If several match, choose one. Asking for a status update leaves the handoffs available.

You can also use `/handoff` and `/pickup` in Claude Code. Here is an example.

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

Two reviewers agree that the product list jumps to the top. One suggests saving the scroll position. The other suggests remembering the last product you opened because the list can change while you are away.

Use `triage` to compare their reasoning and decide what should happen when the filters change.

1. Open the generated HTML page to compare proposals, inspect dependencies and see how a recommendation changed.
2. Choose an action or leave the question open. Return your answers to the assistant so DCT can record them.
3. Turn a finding marked for a fix, verification or backlog into a linked task. When it appears again, ask for earlier reviews of the same finding.

The page renders the saved review. You can rebuild it from DCT and keep it local.
See the [triage tools](https://github.com/fotodeveloper/dct/blob/main/docs/mcp-tools.md#triage-17).

## From changelog to release

Remember the scrolling bug from the two-session example? Once it’s fixed, your assistant can link the changelog entry to issue #12 and describe what changed for users.

> Fixed a bug that sent you back to the top of the list when you returned from a product page.

You usually don’t need to ask for a changelog entry after every fix. With the hooks active, DCT can remind the assistant when application code has changed without an entry. It can also block a recognized commit attempt if the project has no eligible entry and no changelog file is staged. The assistant writes the entry. The hooks check for it.

You can edit or withdraw unreleased entries and filter them by branch or worktree. DCT can export them to a Markdown file grouped by version and type of change, following the [Keep a Changelog](https://keepachangelog.com) format.

### Versioning your project

DCT checks which changes the commits cover and suggests a version based on the selected entries. For example, a set of fixes might take your app from 1.4.0 to 1.4.1. You can choose another version.

Review the changelog, version files and Git destination before approving the release. DCT can then update the configured files, create the release commit and tag, and push to the approved destination. If the process stops partway through, DCT can verify completed steps and resume.

## Plans, roadmaps and decisions in Markdown

If you already keep your plans, specifications, roadmaps or architecture decisions in Markdown, you can keep working in those same files. DCT indexes the headings and checkboxes so you can ask “What’s left in the checkout plan?” or “Which sections are ready for the next sprint?”

The text stays in your files. DCT adds stable identifiers in HTML comments and tracks progress in the database. You can turn a checkpoint into a task or promote a whole section to a task or sprint. The new record links back to the plan.

Use `dct-import` to review the proposed structure before importing a plan. With the relevant hooks active, Claude Code and Codex can rescan the plan after supported edits. You can also run `dct plan rescan <file>`. Local rules classify headings by default. You can resolve ambiguous headings yourself or configure a command to help.

Full guide — concepts, ULID anchors, ingest pipeline, classification rules,
and promotion to items/sprints: **[docs/plans.md](https://github.com/fotodeveloper/dct/blob/main/docs/plans.md)**.

## Features

- **Centralized tracking** — one database for all your projects
- **Session handoffs** — end a session with a stored prompt; `/pickup` resumes the next one mid-work
- **Project changelogs** — choose a Markdown file per project; `dct project changelog <slug> on` or `off` controls both the commit check and the changelog file written at release
- **Plans, specs, roadmaps, ADRs** — index markdown plans with stable ULID anchors; state in DB, content stays in markdown
- **First-class sprints** — a named, goal-scoped *current work* set with persistent membership and completion history
- **Decision records** — ADRs, sprint amendments, inline plan decisions with multi-anchor linkage
- **Plan classification** — deterministic heading rules by default; optional configured-command enrichment
- **Plan rescans** — optional hooks rescan recognized plan files after edits (Claude Code; experimental in Codex after `apply_patch`)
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
dct list --status open                # Open items, all projects (first 50)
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
dct project changelog myproj off      # Turn dct's changelog handling off for this project: no commit check, and releases write no changelog file
dct project changelog-path myproj docs/CHANGELOG.md           # Explicit Markdown changelog path (--detect: detect the tracked one again)

# Plans
dct plan rescan /path/to/docs/plans/2026-04-17-feature.md     # Idempotent rescan; hook entrypoint
dct plan rescan $FILE --quiet --resolve-uncertain             # Hook-mode flags

# Checkpoints (item-level)
dct checkpoint add 42 "Write parser"
dct checkpoint list 42
dct checkpoint done 3                 # Mark CP #3 as done
dct checkpoint reject 4               # Scope-change, keep in ledger

# Sprints (first-class, named units of work; /handoff changes membership only on request)
dct sprint list --status active
dct sprint create "Payments hardening" --code pay-1 --goal "Close the P1 backlog"
dct sprint show 3                     # Sprint details (list its items with the list_items_in_sprint MCP tool)
dct sprint activate 3                 # Shortcuts: activate / complete / defer

# Session edges (same composed ops the /pickup and /handoff skills use)
dct pickup                            # Snapshot: sprint, handoffs, gates, decisions
                                      # (read-only — --consume defaults to never)
dct handoff create --prompt-file - --add-items 22,6   # Sprint change + handoff, one transaction
                                      # --remove-items cuts scope, --items replaces;
                                      # omit all three to leave the sprint untouched
dct handoff update 12 --prompt "Wire the toggle into settings next"

# Triage of review findings (the /triage skill drives these)
# The cycle is opened with the open_triage MCP tool (the /triage skill does it)
dct triage record rev-1 --from-file findings.json          # Consolidated findings into the ledger
dct triage suggest rev-1 --from-file proposals.json --by codex   # A counter-model's proposals
dct triage export rev-1 --blind       # The cards without recommendations, for the counter-model
dct triage page rev-1 --out triage-rev-1/index.html   # The triage page, built from the ledger (create the directory first)
dct triage decide rev-1 --from-text answers.txt --decided-by owner --source chat
dct triage close rev-1 --source chat  # Undecided findings stay recorded as left open

# Review coverage: did the reviewers read every changed file to its end?
dct review coverage --log review.stderr.log --base main

# Config
dct config get integrations.claude.task_mirror   # Read a dotted config key
dct config path                       # Show resolved config/data locations
```

The `dct release` commands above are the step-by-step path. `/release` uses the [one-screen preview](https://github.com/fotodeveloper/dct/blob/main/docs/release-workflow.md#the-preview-dct-release-prepare---preview) (`dct release prepare --preview`, then `dct release apply --consent`), which can also commit your pending work and binds your approval to the content you saw.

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

`dct web` runs a single-user, **read-only** browser dashboard over all registered projects (items, sprints, plans, changelog, decisions, handoffs, plus Radar / Backlog-Health / Velocity analytics) with live SSE refresh. It binds `127.0.0.1` by default and has no authentication; do not change the host on a shared network. Install the optional extra first:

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
| `/release` | One screen, one answer: preview (entries, suggested version, changelog section, version files, push target) → on Release: commit of pending work, stamp, changelog file, version files, release commit, tag, and push when a target is set |
| `/pickup` | Session start — read handoff, show sprint, propose first action |
| `/handoff` | Session end — draft and save a reviewed handoff prompt; the sprint stays as it is unless you change it |
| `/dct-import` | Find existing tracking files, preview the plan structure, import after approval (plans, issue lists, changelogs) |
| `/dct-init` | Bootstrap dct + register the current project (interactive) |
| `/plan-status` | Cross-plan progress dashboard |
| `/plan-resolve-uncertain` | Classify uncertain plan sections with configured rules/command or explicit manual choices |
| `/triage` | Review findings through the triage ledger — record the consolidated findings, build and publish the page from the ledger, take an agent's proposals, close with the owner's answers |

## Global Hooks

`dct setup` (with Claude Code selected) and `dct integrate install claude` install four hooks into `~/.claude/hooks/` and wire them into `~/.claude/settings.json`; the legacy `dct init` asks before wiring. The hooks are **symlinks** to the packaged `dct/hooks/`, so an editable/dev install keeps them live-editable from the repo. The wiring is an idempotent merge: hooks you already have (dct or your own, in any placement) are never touched, and the file is backed up before the first write. Re-run any time:

```bash
dct hooks wire            # idempotent; safe after upgrades or manual edits
```

| Hook | Event | Purpose |
|---|---|---|
| `dct-check-changelog.sh` | PreToolUse (`Bash`) | blocks `git commit` when app code changed but no unreleased changelog entry exists — once the hook is wired, enforcement is **on by default** per project; opt out via `dct project changelog <slug> off`, which also stops releases from writing the changelog file |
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

The `DCT_DATABASE_URL` environment variable overrides `[database].url`. For the full reference (`[classification]`, `[integrations.claude]`, `[integrations.codex]`, `[web]` sections), the database schema, MCP scope precedence, and project auto-detection mechanics, see **[docs/architecture.md](https://github.com/fotodeveloper/dct/blob/main/docs/architecture.md)**.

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

MIT — see [LICENSE](https://github.com/fotodeveloper/dct/blob/main/LICENSE). Bundled third-party components keep their own licenses (htmx: 0BSD, uPlot: MIT).
