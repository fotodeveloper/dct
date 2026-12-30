# DCT — Deterministic Context Tracker

[![PyPI version](https://img.shields.io/pypi/v/dctracker.svg)](https://pypi.org/project/dctracker/)
[![Python 3.11+](https://img.shields.io/badge/python-3.11+-blue.svg)](https://www.python.org/downloads/)
[![CI](https://github.com/fotodeveloper/dct/actions/workflows/ci.yml/badge.svg)](https://github.com/fotodeveloper/dct/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](https://github.com/fotodeveloper/dct/blob/main/LICENSE)

**Take a project from the first idea to the next release with Claude Code and Codex.**

Your tests pass, but you still want to try the fix on your phone. Tell Claude Code to make that check a requirement. Tomorrow, Codex can see what remains and why. DCT keeps the issue open while the check is pending.

Start with a rough idea or an existing Markdown plan. Turn it into tasks, organize a sprint, compare review proposals and decide what ships. Pick up where you left off, whether it’s been a day or a month.

DCT keeps issues, todos, plans, sprints, decisions, handoffs and changelogs across projects in one database. Both assistants read it through MCP. Use local SQLite or your own PostgreSQL server. You can also work through the CLI.

[Install DCT](https://github.com/fotodeveloper/dct#installation) · [Try two sessions](https://github.com/fotodeveloper/dct#try-it-in-two-sessions) · [See the example on dctools.dev](https://dctools.dev/#dct)

## Try it in two sessions

After [setup](https://github.com/fotodeveloper/dct#installation), Claude Code and Codex can usually tell from the conversation when to use DCT. Try this example with the same project and database in both sessions. You can use one assistant for both.

**Today · Claude Code**

> **You** — When I go back from a product page, the list jumps to the top. Track that bug. Keep it open until I’ve checked the fix on my phone.
>
> **Claude Code** — I opened #12 and made your phone test a required check.

*Later, after the fix…*

> **You** — Desktop tests passed. Let’s pick this up tomorrow.
>
> **Claude Code** — Here’s the handoff for #12. “On your phone, open a product and go back after the list changes. Check that you land on the same product.” Save it?
>
> **You** — Yes.

**Tomorrow · Codex**

> **You** — The tests passed. Can we close #12?
>
> **Codex** — It’s still open. The desktop checks passed, but you asked to try the Back button on your phone first.
>
> **You** — Just tried it. I’m back on the same product. Close it and draft a release note.
>
> **Codex** — I marked the phone check complete and closed #12. Draft — “Going back now returns you to the same product, even when the list changes.”

DCT blocks closure while a required checkpoint is pending, including direct status changes. Asking “Where did we stop?” leaves the handoff available. Say “Let’s continue” to pick up a single match. When several handoffs are waiting, you choose. Your sprint stays the same unless you ask to change it.

## Installation

### Quickstart for Claude Code and Codex

**macOS and Linux** — download [install_dct.sh](https://github.com/fotodeveloper/dct/releases/latest/download/install_dct.sh) to your Downloads folder. Open your project in Claude Code or Codex and try this request.

> Install DCT for this project using `~/Downloads/install_dct.sh`. Walk me through the setup choices here.

Prefer the terminal? Run the installer from your project directory.

```sh
sh ~/Downloads/install_dct.sh
```

The installer sets up Python and uv if needed. For a fresh install it gets the matching [dctracker](https://pypi.org/project/dctracker/) release from PyPI, then starts guided setup. It reuses a compatible installation at its current version. See [upgrades](https://github.com/fotodeveloper/dct/blob/main/docs/cli.md#updating-dct) to update an existing copy.

### Direct install from PyPI

Already have [uv](https://docs.astral.sh/uv/)? You can skip the download above. For a fresh installation, run these commands from your project directory on macOS, Linux or Windows. Guided setup requires DCT 1.9.0 or later.

```sh
uv tool install "dctracker[mcp,pg]>=1.9.0"
dct setup
```

### Windows

If you prefer pip, use a persistent Python 3.11+ environment with its Scripts directory on PATH. From your project directory, run both commands in that environment.

```powershell
python -m pip install "dctracker[mcp,pg]>=1.9.0"
dct setup
```

### Finish setup

Choose Claude Code, Codex or both. Quick setup keeps your current database or creates local SQLite. Advanced setup lets you choose a file or connect to PostgreSQL. Keep passwords and connection URLs out of chat. See the [assistant setup guide](https://github.com/fotodeveloper/dct/blob/main/docs/integrations.md#installation-through-claude-code-or-codex).

**Optional statistics** — at the terminal prompt, Enter accepts sharing. Choose No to decline. In chat, give a separate explicit answer. If you opt in and the network blocks the first report, your assistant may ask separately for permission to retry once. All features work either way. See the [privacy notice](https://dctools.dev/privacy/#en).

**Hooks** need Bash, Git and jq on PATH. Git for Windows supplies Bash. Install jq separately. If a tool is missing, setup can install MCP and skills but report a partial installation. Install the missing tools and run `dct doctor`. In Codex, review the experimental hooks in `/hooks`.

**Verify** — restart your assistant in the project. Ask it to add a task, then look up that task by ID in a fresh session.

[Install from source](https://github.com/fotodeveloper/dct/blob/main/docs/cli.md#installation-alternatives) · [Troubleshooting](https://github.com/fotodeveloper/dct/blob/main/docs/cli.md#troubleshooting) · [Upgrades](https://github.com/fotodeveloper/dct/blob/main/docs/cli.md#updating-dct)

## Two reviewers disagree. You decide.

One reviewer wants to save the scroll position. Another points out that the list may change and suggests finding the product by ID. Which behavior should the shopper get?

<picture>
  <source media="(prefers-color-scheme: light)" srcset="https://raw.githubusercontent.com/fotodeveloper/dct/main/docs/assets/triage.png">
  <img src="https://raw.githubusercontent.com/fotodeveloper/dct/main/docs/assets/triage-dark.png" alt="Sample DCT review comparing the scroll position with the product ID, with the second proposal selected">
</picture>

The **triage** workflow puts the evidence and proposals on one page. Select an option, add a condition or leave the question open. Return your answers to the assistant to record them in DCT. A proposal alone does not count as your decision.

Turn an agreed fix into a linked task. If the finding returns, look up its earlier reviews and see why a recommendation changed. You can rebuild the HTML page locally from the saved review.

## From the first idea to the next release

| Stage | Ask your assistant |
|---|---|
| Idea | “Save an idea for the store. Shoppers should land on the last product they viewed.” |
| Plan | “Use dct-import to preview my Markdown plan. Show me the sections before importing.” |
| Build | “Which tasks in this sprint have stalled?” |
| Review | “Show me both proposals and the evidence for each.” |
| Verify | “What still needs my approval across all projects?” |
| Hand off | “Save the next step so I can continue in Codex.” |
| Release | “Show me the unreleased changes and the proposed version. Wait for my approval.” |

The draft for #12 can stay in the changelog until you’re ready to release it. Ask “What changed since the last release?” to review it alongside the other entries.

The release preview shows the changes, version, files and Git destination. Review these before approving any commit, tag or push. Git 2.36+ is required. Updating project version files requires a configured version sync script run by Bash. DCT can verify completed steps before resuming an interrupted release.

[Release workflow](https://github.com/fotodeveloper/dct/blob/main/docs/release-workflow.md) · [Plans and decisions](https://github.com/fotodeveloper/dct/blob/main/docs/plans.md)

## Where DCT fits

| Already using | What DCT adds |
|---|---|
| AI memory tools | Ask which proposed fixes you approved and which checks still block completion. |
| Issue trackers | Save a session handoff with the next step and the checks that matter to your assistant. |
| Markdown plans | Keep the prose in Git. DCT adds stable identifiers in HTML comments and tracks progress in the database. |
| Multiple coding assistants | Switch clients while keeping the same project history, decisions and pending work. |
| Git and GitHub | Trace the reason for a change and review the changelog before tagging a release. |

## Supported assistants

Claude Code comes with 14 slash-command skills. The 14 Codex workflows use the same definitions. Both clients share 81 MCP tools.

### Codex integration

Select Codex during setup and start a fresh session. The adapter installs MCP configuration and all the skills Codex currently packages for DCT — `clog`, `commit`, `dct-import`, `dct-init`, `handoff`, `pickup`, `plan-resolve-uncertain`, `plan-status`, `release`, `track`, `track-list`, `track-resolve`, `track-update`, `triage`.

DCT preserves existing settings, adds its instructions to `AGENTS.md` and reports conflicts. The 14 packaged workflows include three you must request by name — `dct-init`, `dct-import` and `plan-resolve-uncertain`.

Codex hooks are experimental and require host support and trust. Plan mirroring also requires `update_plan` events. See the [client comparison](https://github.com/fotodeveloper/dct/blob/main/docs/integrations.md#capability-matrix) and [benchmark results](https://github.com/fotodeveloper/dct/blob/main/docs/benchmark-codex.md#controlled-results). The measurements do not establish token savings.

### Other MCP clients

Register `dct server` over stdio and supply the [workflow instructions](https://github.com/fotodeveloper/dct/blob/main/docs/assistant-fallbacks.md). The 14 Claude Code skills, 4 Claude hooks and 14 Codex skills are specific to those clients.

### Skills

| Skill | Purpose |
|---|---|
| `/track` | Create a tracked item |
| `/track-list` | List/search items |
| `/track-update` | Update item fields |
| `/track-resolve` | Resolve/close items |
| `/clog` | Add changelog entry |
| `/commit` | Conventional commit with version suffix + changelog gate |
| `/release` | Preview the release and carry out the approved Git operations |
| `/pickup` | Session start — read handoff, show sprint, propose first action |
| `/handoff` | Session end — draft and save a reviewed handoff prompt; the sprint stays as it is unless you change it |
| `/dct-import` | Find existing tracking files, preview the plan structure, import after approval (plans, issue lists, changelogs) |
| `/dct-init` | Bootstrap dct + register the current project (interactive) |
| `/plan-status` | Cross-plan progress dashboard |
| `/plan-resolve-uncertain` | Classify uncertain plan sections with configured rules/command or explicit manual choices |
| `/triage` | Compare review findings and record your decisions |

## Global Hooks

Claude Code hooks can check for missing changelog entries, remind you at session end, rescan plans after edits and mirror tasks into checkpoints. [Hook behavior and configuration](https://github.com/fotodeveloper/dct/blob/main/docs/hooks.md)

## Privacy and data storage

Run `dct config path` to locate your configuration. Local SQLite requires SQLite 3.35+. Both clients must use the same database to share state. Switching databases does not migrate tasks.

DCT can report optional setup milestones and weekly activity counts. Choose **Ask me later** to leave sharing off and get a reminder after seven calendar days. Run `dct privacy` to read the notice offline or `dct install-stats off` to stop sharing and discard pending reports.

DCT can also check PyPI for updates after a successful MCP tool call or an interactive terminal command. This works independently of usage statistics. To disable the daily check and notices, set `check = false` under `[update]` in `dct.toml`.

## Web viewer

The optional read-only dashboard shows project activity, sprint progress and open tasks. Install the `web` extra alongside your other extras, then run `dct web start --open`. Keep it on localhost. The viewer has no authentication.

View the sample storefront dashboard in [light mode](https://raw.githubusercontent.com/fotodeveloper/dct/main/docs/assets/web-viewer.png) or [dark mode](https://raw.githubusercontent.com/fotodeveloper/dct/main/docs/assets/web-viewer-dark.png).

## Documentation

### CLI

Run `dct --help` for commands, `dct pickup` for a read-only snapshot or `dct release plan --patch` to inspect a possible release. After you approve the preview, the release workflow uses `dct release apply --consent <digest> --confirm` to execute that exact choice.

[CLI examples](https://github.com/fotodeveloper/dct/blob/main/docs/cli.md) · [MCP tools](https://github.com/fotodeveloper/dct/blob/main/docs/mcp-tools.md) · [Configuration](https://github.com/fotodeveloper/dct/blob/main/docs/architecture.md) · [Client setup](https://github.com/fotodeveloper/dct/blob/main/docs/integrations.md)

## What's new in 1.9.1

- **Decide later during setup.** Postpone the statistics question in the terminal or in chat. You can revisit it anytime with `dct install-stats consent`.
- **Update checks in MCP sessions.** If you work entirely in your assistant, the next session can pick up a newer release from the local cache.
- **Custom uv directories.** `dct upgrade` checks that uv targets the running installation before updating it.
- **Editable installs.** `dct --version` reports the version of the running code. Update notices point you to the checkout.

### Introduced in 1.9.0

- **Guided setup in 11 languages.** Configure one or both assistants in the terminal or in your conversation. Run `dct doctor` to check the installation.
- **Markdown plans.** Check how DCT will organize a plan into sections and checkpoints before importing it.
- **Review triage.** See the context and proposed action together. Expand a finding to compare the evidence and see when a reviewer changed their recommendation.
- **Optional usage statistics.** You decide whether to share installation progress and weekly activity counts. Read the [privacy notice](https://dctools.dev/privacy/#en) online or run `dct privacy` offline.

## Testing

```bash
.venv/bin/pytest -q                    # All tests
.venv/bin/pytest tests/test_plan_parser.py -v          # Parser only
.venv/bin/pytest tests/test_plan_ingest.py -v          # Ingest + sticky-resolved semantics

# MCP server smoke (boot + tool list)
uv run --no-project --with 'mcp' --with sqlalchemy --with 'psycopg[binary]' --with python-ulid \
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
