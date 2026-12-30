# DCT command examples

Use these examples individually in a registered project. Replace sample IDs, paths and digests before running a command. Release examples can create commits, tags and remote changes. See the [release guide](release-workflow.md) before applying a proposal.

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
dct plan rescan "$FILE" --quiet --resolve-uncertain             # Hook-mode flags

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

The `dct release` examples above are the step-by-step path. `/release` uses the [one-screen preview](https://github.com/fotodeveloper/dct/blob/main/docs/release-workflow.md#the-preview-dct-release-prepare---preview) (`dct release prepare --preview`, then `dct release apply --consent`), which can also commit your pending work and binds your approval to the content you saw.

## MCP Tools

Claude Code and Codex use the same MCP server.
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

## Installation alternatives

**From a source checkout on macOS or Linux**, run `sh /path/to/dct/scripts/install.sh --from-checkout` from the directory you want to track. A fresh installation copies that checkout. Rerunning the script reuses a compatible installation, including after a source update. To refresh a copy originally installed by uv, run `uv tool install --reinstall "/path/to/dct[mcp,pg]"` with the same Python and any other extras you selected.

For development on any platform, open the DCT checkout in a persistent virtual environment and run `python -m pip install -e ".[mcp,pg]"`. For a source snapshot on Windows, omit `-e`. Repeat the pip command when dependencies change or to refresh a snapshot. From the project you want to track, run `dct setup` in that same environment.

### Troubleshooting

- **`dct: command not found` after install** — the install location isn't on your `PATH`. For `uv tool` / `pipx`, run their `ensurepath` helper (`uv tool update-shell` or `pipx ensurepath`) and restart the shell.
- **PostgreSQL connection fails during `dct setup` (or `dct init`)** — either start your local Postgres and re-run, or choose **SQLite** as the database. It needs no server and works everywhere. If the error mentions `psycopg` or a missing module instead, reinstall with the `pg` extra: `uv tool install 'dctracker[mcp,pg]'`.
- **MCP tools don't show up in your client** — the MCP server is a per-session subprocess, so newly registered tools (or a reinstall) appear only after you **restart the session** — in Claude Code and any other MCP client alike. Start a fresh session and they'll be there.
- **Plans/decisions tools fail with `No module named 'ulid'`** — your installed tool environment predates the `python-ulid` dependency. Run `dct upgrade`, or use the package manager that installed DCT: `uv tool upgrade dctracker`, `pipx upgrade dctracker` or, in its Python environment, `python -m pip install -U dctracker`.

### Updating DCT

Interactive CLI commands and successful MCP tool calls can trigger a background check for new versions on PyPI. Both use the same local result for 24 hours. Starting the MCP server and listing tools only read local state. A newer release can appear in the next server session's instructions or on a later terminal command. To disable both the check and notices, set `check = false` under `[update]` in the configuration file shown by `dct config path`.

To update DCT itself, run this command between sessions.

```sh
dct upgrade
```

DCT detects uv, pipx or pip and refreshes the installed integrations. This includes the pinned uv installation made by `install_dct.sh`. DCT checks `uv tool dir` before updating a uv tool. If the directory is unavailable or points to a different installation, DCT stops. Check the directory, set `UV_TOOL_DIR` to the parent of the running tool directory if needed, and retry `dct upgrade`. For editable installs, update the source checkout directly. Start a new assistant session to load the updated MCP server and skill descriptions.

## Configuration

dct reads its config from the platform config dir — `~/.config/dctools/dct.toml` on Linux and macOS, `%LOCALAPPDATA%\dctools\dct.toml` on Windows — with a permanent fallback to a legacy `~/.claude/dct.toml` (run `dct migrate-home` to move an old install). The minimal config is just the database URL:

```toml
[database]
url = "sqlite:////path/to/dct.db"
# or: url = "postgresql+psycopg://localhost:5432/dct"
```

The `DCT_DATABASE_URL` environment variable overrides `[database].url`. For the full reference (`[classification]`, `[integrations.claude]`, `[integrations.codex]`, `[web]` sections), the database schema, MCP scope precedence, and project auto-detection mechanics, see **[docs/architecture.md](https://github.com/fotodeveloper/dct/blob/main/docs/architecture.md)**.
