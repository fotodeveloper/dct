# Client integrations

DCT lets a session query the work left to do, its acceptance checkpoints,
recorded decisions and the next handoff. The database is the shared execution
ledger; a client integration supplies installation, workflow instructions and,
where supported, hooks. A working MCP connection does not establish all three.

## First installation

Start the quickstart installer in the directory to track. Quick setup uses the existing database configuration or creates local SQLite storage. Advanced setup offers SQLite or PostgreSQL, masks credentials and checks the connection before saving a change. Client selection is independent of database selection. A single detected client is selected automatically. When both are available you can choose Claude Code, Codex or both; both clients use the same project data.

Use `--quick` or `--advanced` to select the setup mode explicitly. For unattended initial setup, use `--quick --client codex` (or `claude` / `both`). Use `--slug <name>` when the directory name is already registered elsewhere. New MCP registrations bind to the installed executable. Open a fresh terminal so shell hooks can also find it. Run `dct doctor --client <client>` to diagnose dependency or integration problems. On Windows, install `dctracker[mcp,pg]` in a persistent Python environment and run `dct setup` from the project directory.

### Reusing an existing installation

Rerunning the installer checks whether the existing DCT executable and its environment can run the complete setup. A compatible installation keeps its Python, original source (including editable installs), extras and dashboard. For an incompatible environment the installer reports its location and requests an explicit same-manager migration. The read-only probe is `dct setup --check-runtime`. If an abandoned tool directory has neither launcher nor installation receipt, inspect it and move it aside as a backup before retrying. Setup never deletes it. A private executable can finish setup when the public launcher is missing. Restore the public launcher with your original package manager so new terminals and shell hooks can find `dct`. Keep the tool environment’s private bin directory out of your shell profile.

Setup stops before writing if a selected Claude Code profile uses a non-default `CLAUDE_CONFIG_DIR`. Use the default profile explicitly or select only Codex. Claude hooks also require a public `dct` launcher on PATH. The installer preserves modified hook copies and unverified links, reporting conflicts for manual review.

Setup checks all selected clients before returning the combined result. A missing hook dependency such as jq is reported separately from installed MCP and skills. Install the named tools and rerun diagnostics for the affected client. The exit code stays nonzero while any selected client needs attention.

For new Codex registrations DCT keeps a receipt in `.dct-mcp-managed.json` alongside the client's configuration. It records the exact registration DCT wrote. Repair can move an unchanged owned registration to the current executable; uninstall can recognize the old launcher after relocation. Edited blocks and legacy marked blocks without proof stay in place with manual guidance. If the receipt is corrupted, inspect both files and restore a matching backup or move the receipt aside. DCT cannot remove the registration without proof. To finish uninstalling, manually remove only the confirmed DCT block, including its environment table and markers. Unmarked custom registrations never become owned.

### Statistics after an update

The consent dialog opens with a short summary. Choose **Details** to read the full disclosure and return to the same question. Viewing details never grants consent. Pressing Enter declines. The prompt shows the local shortcuts and also accepts the displayed words. For example, in Polish use **T** for yes, **N** for no or **S** for details. Explicit `--statistics` prints the full disclosure without prompting.

The dialog follows macOS language preferences, the Windows display language or the message locale on Linux. It supports English, Polish, German, French, Spanish, Portuguese, Italian, Ukrainian, Japanese, Korean and Simplified Chinese. English is the fallback. Language detection is local and reports never include the language.

Each installation attempt and each weekly report has its own random ID. Retries reuse it to prevent duplicate counts. The DCT collector uses the connection IP for rate limiting and omits it from the statistics database. Cloudflare may retain IP addresses in security and traffic analytics data for [up to 31 days on the current plan](https://developers.cloudflare.com/waf/analytics/security-events/#limits). A custom receiver has its own logging and retention policies.

Statistics are optional. Once the release's first-party collector is enabled, the first successful interactive upgrade or ordinary human tracking command in an existing profile offers a choice. A version installed by another package manager, or an update executed by an older DCT process, can show the question on the next interactive use. Answering No (the default) saves the refusal for the whole profile, including future upgrades. Yes starts measurement from that moment. Earlier project history is never counted. The automatic question is marked as shown independently of the answer. Interrupting it or giving an unrecognized reply leaves the decision unchanged and stops automatic questions. Use `dct install-stats consent` to review it later. Ctrl-C during setup stops setup.

Scripts, hooks, CI, machine-readable commands and MCP never ask for input. An existing Claude Code or Codex profile can receive one informational hint in its MCP session instructions. A human can change the preference in a terminal with `dct install-stats consent`, or revoke it with `dct install-stats off`. A fresh setup accepts explicit `--statistics` or `--no-statistics`. An automatic offer quietly skips an inaccessible state file. Explicit setup, consent and revocation show how to recover. If revocation fails, restore access to the original state and retry there until DCT confirms success. For a new profile DCT checks the default state directory and automatically uses `~/.dctools/statistics` if the default is unsafe. The CLI, hooks, MCP and sender share this choice. The existing file takes precedence even after permissions change. If an existing decision cannot be read safely, two profiles conflict, or neither location is safe, measurement stops and setup can continue. Check the storage path and safety warning in `dct doctor`. An explicit `DCT_STATS_DIR` selects a private directory for that profile and must be consistent across processes.

The first-party route is `https://stats.dctools.dev/attempts`. Until the production pilot passes, normal installations do not offer it. A deliberate pilot may set `DCT_STATS_PILOT_ENDPOINT` in the profile and use explicit consent. Self-hosting also supports `--stats-endpoint URL`. Configuring a destination alone grants no consent. All explicit addresses are validated before considering the saved choice. Only HTTPS destinations or local HTTP on localhost, 127.0.0.1 and ::1 are supported. Include the exact path `/attempts` without credentials, whitespace, query or fragment. Invalid addresses never replace the saved destination. Setup reports when it ignores an address because a choice is already stored. To review a change, run `dct install-stats consent --stats-endpoint URL`. An invalid pilot setting skips optional reporting without silently choosing another receiver. Renewing consent without an address keeps the saved receiver even when the pilot setting changes. An explicit switch of receiver discards local history and queued reports after a warning.

| Report | Fields | Measurement |
|---|---|---|
| Installation | `attempt`, `week`, `client`, `stage` | Random ID per setup attempt and client, UTC Monday, client, and the highest stage reached in its starting week (started, connected, first task). |
| Usage | `report`, `week`, `cohort`, `claude_days`, `codex_days` | New random ID per profile per UTC week, its Monday, first / consecutive / returning week, and active days per client. Both counts zero represents CLI-only activity. |

A successful tracking read or write counts, including a hook checking the changelog, rescanning a plan or recording new checkpoints. Empty or replayed task events, configuration probes, client startup and failed operations do not count. One profile using both clients contributes one weekly report. Delivery of **both** report types starts after the UTC week closes. DCT sends a frozen payload on a later opportunity and drops records 30 days after the report Monday. Even manual sync leaves the current week local. A user who never opens DCT again may never send the last week's report. The receiver observes the delivery time and source IP. Payloads omit individual operation dates, paths, task contents, database URLs and a permanent profile ID.

Short-lived CLI programs can start a bounded one-shot sender when a closed week is due. An unavailable collector does not make the tracking command wait for HTTP. A locally disabled receiver consumes no delivery attempt and leaves the retry time unchanged. Transient failures use backoff and respect Retry-After. A temporary edge block, missing route or redirect is retried at the original address after at least an hour. HTTP 425 means the reporting week is still open at the receiver. Only 400, 409, 413 and 415 retire a refused record. `dct install-stats sync` reports deliveries from this run, records waiting for retry and permanently refused records still in local retention. It returns a nonzero exit status while records are waiting or refused, or when local storage is unavailable. `dct install-stats export` shows the locally held data, including the open week. `dct install-stats report files…` combines eligible installation records and reports expired inputs separately. For historical trends use aggregated D1 reports. Turning sharing off discards local measurements, history and pending deliveries; an already in-flight request can complete.

Package downloads and the separately configured PyPI update check use their own network traffic. The [Worker guide](../worker/README.md) covers private reporting, rate limits, live retention, and the additional backup recovery window.

## Release availability

Since **1.6.0** DCT includes the common CLI/MCP tools, Claude Code and Codex
integration installers, `dct integrate`, `dct doctor`, and packaged workflow
skills for both clients. Native Codex hooks remain experimental and require
the host capabilities and explicit trust described below.

Install DCT 1.6.0 or later, then configure the integration:

```sh
uv tool install 'dctracker[mcp]>=1.6.0'
dct integrate install codex
dct integrate status codex --json
dct doctor --client codex --json
```

Use `dct init` for the Claude setup or register `dct server` manually in
another client's MCP configuration. The capability matrix below distinguishes
packaged integrations from experimental hooks and generic MCP support.

Integration commands never initialize or migrate the database. Use the default
SQLite configuration or create `dct.toml` as described in the
[configuration reference](architecture.md). Register a project if it is not
already tracked with `dct project add myproj /path/to/myproj`; normal tracking
operations bootstrap the database as usual. The existing interactive `dct init` remains compatible and
installs Claude Code. `dct integrate install claude` explicitly installs its
MCP, skills, hooks and managed instructions.

### Shared reference and managed pointers

Since 1.6.0 DCT installs `dct/assets/dct-reference.md` at the canonical
`paths.config_dir() / "dct-reference.md"`: on POSIX this is normally
`~/.config/dctools/dct-reference.md`, honoring `XDG_CONFIG_HOME`; Windows uses
the existing platform directory policy. `DCT_CONFIG_PATH` selects the database
configuration file and does not relocate this integration asset. Either client
installs or refreshes the guide without a database bootstrap. The reference is a
concise generated catalog with shared operating rules; the complete workflow
fallback is generated from the same authored contracts.

The Claude `CLAUDE.md` and Codex `AGENTS.md` blocks are short pointers rendered
with that actual resolved path. Install, refresh and doctor use the same body
renderer. After an XDG change, an owned block naming the old path is outdated;
repair installs the current reference and refreshes the block while preserving
outside-marker bytes. A foreign canonical reference blocks pointer rewrites,
so a failed repair does not claim an available guide at the new location.
Canonical and Claude's legacy alias are handled and reported independently:
a conflict at the canonical path still permits refreshing a proven-owned old
alias, while preserving the earlier pointer and the foreign canonical file.

Ownership is proven by the established current-package link contract, an exact
symlink target recorded beside the file, or an unchanged marked copy. Recorded
links follow package relocations. Edited copies and foreign links, including
arbitrary links into another package directory, remain untouched and receive a
path-specific remedy. Creation is exclusive: a path appearing during install
is preserved. Repeating current content is a no-op. Doctor reports
current, missing, outdated and foreign states without writing.

Claude retains and refreshes its proven-owned `~/.claude/dct-reference.md`
compatibility alias; a Codex-only installation creates no Claude alias.
Each client's uninstall removes
only its owned assets, pointer block and any owned client-specific alias. It
retains the shared canonical reference and reports retention in both plain CLI
and JSON output. Plain output lists `retained` separately from `preserved`,
making shared-reference lifetime visible. Both uninstall
orders preserve the other client's guide. Upgrade touches only detected
clients and existing instruction blocks, introducing no new hook trust or
instruction opt-in. Installation has separately reported steps and is retryable;
it does not promise an all-file transaction.

## Codex: supported explicit workflows

The adapter configures `dct server` in `$CODEX_HOME/config.toml` (default
`~/.codex/config.toml`), installs `clog`, `commit`, `dct-import`, `dct-init`, `handoff`, `pickup`, `plan-resolve-uncertain`, `plan-status`, `release`, `track`, `track-list`, `track-resolve`, `track-update`, `triage`
in `~/.agents/skills`, and maintains a bounded block in `$CODEX_HOME/AGENTS.md`.
It sets `DCT_ACTOR_CLIENT=codex` and `DCT_ACTOR_TYPE=agent`. A session identifier
must come from the host; the installer never invents or persists one globally.

Existing MCP command, arguments, environment values, unrelated tables and
comments are preserved. Unsupported inline/dotted TOML layouts are rejected
before writing; use explicit `[mcp_servers.dct]` and `[mcp_servers.dct.env]`
tables. Existing remote MCP registrations require server-side identity setup.
Diagnostics flag conflicts, stale assets, disabled MCP and missing executables.

Restart/reconnect the client after installation. File diagnostics do not prove
that a running client has connected or loaded new instructions.
A nonempty `AGENTS.override.md` takes precedence over `AGENTS.md`; doctor
reports this as an error. Merge needed override instructions manually before
removing or emptying the override. Repair does not modify that user-owned file.

The 14 packaged skills (`clog`, `commit`, `dct-import`, `dct-init`, `handoff`, `pickup`, `plan-resolve-uncertain`, `plan-status`, `release`, `track`, `track-list`, `track-resolve`, `track-update`, `triage`) are the shared workflow inventory since DCT 1.6.0.
Each contains its complete contract, with native `agents/openai.yaml` metadata.
`dct-init`, `dct-import` and `plan-resolve-uncertain` are explicit-only. Both
adapters derive their inventory from the canonical manifest; renderer and build
checks reject stale or missing generated assets. `triage` uses the findings
ledger, publishes only when the host provides that capability, and preserves
owner-only decisions. Its proposals and scoped backlog follow the same contract
in both clients. Packaged availability is separate from client/runtime
acceptance evidence; see the [session-resumption acceptance evidence](codex-acceptance.md).

### Experimental native hooks

Native hook definitions cover changelog checks, stop reminders, apply-patch
autoscan and conditional plan-snapshot mirroring. The runtime
bridge translates Codex payloads and reuses shared DCT policies. After explicit
installation, review and trust the definitions through Codex `/hooks`; files
alone do not establish active hooks. Runtime validation currently targets the
local POSIX client. Plan mirroring also requires the host to expose and emit
`update_plan`; its emission has not been demonstrated in the tested
noninteractive Sol configuration. A plan written in conversation is not a native
plan event. Mirroring keeps an append-only history of observed steps and source
statuses, not live or bidirectional checkpoint synchronization. See the [hook guide](hooks.md) for platform
dependencies, supported events, ownership and limitations. Official host documentation:
[MCP](https://learn.chatgpt.com/docs/extend/mcp?surface=cli) and
[skills](https://learn.chatgpt.com/docs/build-skills).

## Repair, upgrade and uninstall

```sh
dct integrate repair codex
dct upgrade
dct integrate uninstall codex --json
```

Repair repeats installation. Only unchanged managed copies and managed
instruction blocks are refreshed. Unknown or modified skill directories remain
untouched and are errors in diagnostics. Pre-existing unmarked copies cannot
reliably be distinguished from user content; move conflicts aside yourself
before reinstalling if desired.

Config and instruction changes use atomic writes with backups. Identical writes
are no-ops. Installation has multiple steps: a later failure may leave earlier
steps installed. Fix the reported problem and repeat repair. Do not run concurrent
installers on the same configuration file.

Upgrade refreshes detected integrations without introducing new instruction
blocks or hook opt-ins. Native Codex hook definitions are refreshed only when
their ownership sidecar already exists. Uninstall removes proven-owned assets
and unchanged native definitions, never database state. Customized or pre-existing
MCP entries remain. Legacy Claude hook settings and MCP registrations lack
ownership metadata and require manual review.

## Runtime diagnostics

Doctor parses configuration without opening the database and validates Python
and package requirements. It probes its own interpreter and the interpreter in
the PATH `dct` entrypoint and configured MCP executables when readable Python
shebangs are available. Probes exclude the working directory and Python environment overrides. The current interpreter can see its enabled user site for per-user installs. Explicitly selected other interpreters run in isolated mode. Automatic discovery accepts the current interpreter and aliases of its known binaries. The first matching installed distribution wins in Python search order. On Windows a recognized DCT launcher uses the current interpreter. Unknown binary wrappers receive a warning and are never executed for discovery. Editable
installs are compared against current `pyproject.toml` requirements, rather than
only potentially stale installed metadata. For custom launch wrappers:

```sh
dct doctor --python /path/to/other-venv/bin/python --json
```

Errors return exit status 1. Warnings identify unsupported capabilities or
checks needing a real client session. Doctor performs no migrations, package
upgrades, model calls or network requests.

## Capability matrix

This matrix describes DCT 1.6.0 and later. **Established** is the existing
Claude integration; **packaged** denotes the shared Codex workflow inventory;
**experimental** requires the stated native-host conditions; **generic** denotes
manual protocol integration, without a claim of client-specific acceptance.

| Capability | Claude Code — established | Codex — packaged | Other clients — generic MCP |
|---|---|---|---|
| Shared tracking/session MCP tools | Available | Available | Manual stdio registration; host-dependent discovery |
| Integration installer | `init`; `integrate install/repair` | `integrate install/repair` | Manual |
| Managed workflow skills | Existing collection of 14, including triage | Packaged: clog, commit, dct-import, dct-init, handoff, pickup, plan-resolve-uncertain, plan-status, release, track, track-list, track-resolve, track-update, triage | Supply client-specific instructions manually |
| Changelog checks / stop reminders | Claude hooks | Experimental native hooks; review/trust and dependencies required | No packaged adapter |
| Plan-file autoscan | Claude edit/write events | Experimental `apply_patch` events; shell edits need explicit rescan | CLI rescan or MCP `ingest_plan_file` |
| Native plan mirroring | Claude TaskCreate/TodoWrite | Experimental and conditional on actual `update_plan` events | No packaged mirror |
| Managed instructions | CLAUDE.md pointer + shared reference; owned legacy alias retained | AGENTS.md pointer + shared reference; conflicts reported | Manual |
| Integration diagnostics | `doctor` | `doctor`; runtime trust checked separately | Core runtime checks only |

Hook installation and trust are separate from explicit skills. Treat each
client/host version as its own integration surface; do not infer hook parity
from a successful MCP call.

Record real-client acceptance and benchmarks separately from unit/protocol
tests. A working MCP connection alone does not establish skill or hook behavior.
