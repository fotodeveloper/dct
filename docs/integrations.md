# Client integrations

DCT lets a session query the work left to do, its acceptance checkpoints,
recorded decisions and the next handoff. The database is the shared execution
ledger; a client integration supplies installation, workflow instructions and,
where supported, hooks. A working MCP connection does not establish all three.

## First installation

Start the quickstart installer in the directory to track. In a terminal it explains the choices in your system language. Quick setup keeps the configured database or uses local SQLite. Advanced setup offers a SQLite file or your own PostgreSQL server, hides credentials during entry and checks the connection before saving. An existing database has a keep option. An explicit `DCT_DATABASE_URL` takes precedence over saved configuration.

Enter accepts the displayed default. Use a displayed shortcut or the full English option. Choose 1 for Claude Code, 2 for Codex or 3 for both. Both is the default when both are detected. With one detected client DCT selects it automatically. Both integrations access the same project data. Choose S for SQLite or P for PostgreSQL. At a prompt showing <, type `<` to go back. A mistyped menu choice repeats the question. The optional statistics prompt follows database selection. The summary shows the project, database, configured clients, statistics setting and how to verify the first task.

Use `--quick` or `--advanced` to select the setup mode explicitly. For unattended initial setup, use `--quick --client codex` (or `claude` / `both`). Use `--slug <name>` when the directory name is already registered elsewhere. New MCP registrations bind to the installed executable. Open a fresh terminal so shell hooks can also find it. Run `dct doctor --client <client>` to diagnose dependency or integration problems. On Windows, install `dctracker[mcp,pg]` in a persistent Python environment and run `dct setup` from the project directory.

### Installation through Claude Code or Codex

Start with the unmodified installer command. A bare `dct setup` without an interactive input terminal, or in a recognized assistant session, prints a JSON plan. `dct setup --assistant` requests the plan explicitly. A successful response with `status: needs_input` means the conversation has another question. The launcher can install the package first. The plan does not open the project database, register clients or change consent. It exposes the backend and configuration source without connection strings. The plan includes a language code, localized prompts for missing choices, command arrays and localized next steps. Use the user's language if it differs from the system language. An environment-selected database stays in effect until the user runs setup without that override.

Read the entire standard output of each `dct setup --via-assistant` invocation as a single JSON object. Keep standard error separate. A `needs_input` status carries the next questions. A `completed` status includes the project slug, selected clients, database summary, statistics setting (null when omitted) and localized `summary`. Setup diagnostics and next steps appear inside that summary. An `error` status carries an error message and a nonzero exit code. A recorded statistics choice can take effect before a later configuration step fails.

Ask the missing mode and client questions together. Run the matching command in the project directory. Reuse the installer with the same flags if needed. In both Claude Code and Codex, keep advanced setup in the conversation. For example, run `dct setup --via-assistant --advanced --client claude` to get the database question. Ask only the follow-up for the selected backend. Repeat the command with one explicit choice, passing each argument separately.

- `--keep-database` keeps the current settings. This is the only choice with a `DCT_DATABASE_URL` override.
- `--sqlite-default` selects the local default. `--sqlite-file PATH` takes a file path relative to the project or an absolute path.
- `--pg-service NAME` uses a saved [PostgreSQL connection service](https://www.postgresql.org/docs/current/libpq-pgservice.html). Use a profile available to the assistant and the MCP server. DCT saves only the service reference. Ask for the service name only.
- `--pg-database NAME` uses existing PostgreSQL authentication. Ask for the database name and, if needed, `--pg-host HOST`, `--pg-port PORT` and `--pg-user USER`. Omitted parameters use PostgreSQL defaults. The selected client and its MCP server need the same access. A separate database tool in the conversation may have different permissions. Confirm the exact target before DCT creates tables. Do not scan for servers or inspect credentials.
- To enter a password privately, supply `--pg-user USER --pg-prompt-password` with the database parameters. The flag takes no value. On macOS DCT opens a system dialog. Use `--pg-dialog` to enter the full connection URL. Both fields show the text as you type or paste, including any password. DCT keeps the input out of the chat and command arguments. For Windows and Linux, offer the personal terminal only when private input is needed. The user can run the same database command without `--via-assistant` for a hidden password prompt or use the advanced terminal wizard for the full URL. Never request URLs or passwords in chat. Private entry saves the complete URL including the password in the user's private `dct.toml` after the connection check. Processes with the user's permissions can read it. Prefer a service to keep credentials outside DCT.

On macOS and Linux, an existing `dct.toml` must be accessible only to your account before setup saves any PostgreSQL choice, including a service or a database without a password. Otherwise setup stops with “Make the configuration file accessible only to your account before saving credentials.” A file written by `dct init` can have wider permissions. Find the file with `dct config path`, check that it belongs to you, run `chmod 600 /path/to/dct.toml` with that path and repeat the setup command. Keeping the current database or choosing SQLite does not require this step.

Confirm any database switch. Switching does not migrate tasks. Restart each client and verify a saved task by ID in a new session.

#### Statistics in the conversation

Keep `--via-assistant` on all setup calls returned by the plan. The last setup command can return another `needs_input` response for voluntary statistics. Display the entire localized summary separately and wait for the user to choose. Details and the optional offline policy do not change the choice. Repeat the same command with `--stats-answer yes`, `--stats-answer no`, `--stats-answer later` or `--stats-answer skip` and the supplied `--stats-review` value. Never infer consent from defaults, missing input, installation approval or a request for details. Later keeps sharing off and sets a local reminder. Skip leaves the choice and any existing reminder untouched. A refusal persists. On explicit withdrawal, run `dct install-stats off`.

The review value checks for changes to the profile, selected clients, receiver, notice, language, scope or prior decision. DCT trusts the assistant to relay the user's answer. It cannot independently verify a click. DCT does not store the conversation. The chat provider may retain the user's reply. The assistant may not select the receiver, substitute terminal input or use the generic statistics flags.

After an explicit Yes for the DCT receiver, setup waits up to four seconds for the sender and includes `setup_delivery` in the same response. Check this field before restarting. A `confirmed` result means the receiver acknowledged every selected client's initial progress with HTTP 204. An `unconfirmed` result does not interrupt installation. Keep eligible reports queued.

When the first delivery encounters a DNS or permission error and a retry is still available, the response has `status: needs_input`, `configured: true`, and one localized `network_permission` question. The project and clients are already configured. Ask this question separately and wait for an explicit answer before showing `after_answer`. A recognized assistant relaying a statistics answer also gets one JSON object if it omitted `--via-assistant`.

Only after Yes, request temporary network access through the host for the supplied `dct install-stats retry-setup TOKEN` command. Explain the actual scope of the grant. Prefer access for a single command. When Codex offers a turn-scoped grant, use it only for this retry. Run the command once in the same profile only if the host grants access. Never request persistent permission, rerun setup, or run a general sync. A refusal, no answer, expiry or unavailable permission leaves consent and automatic retries unchanged. Report delivery only after HTTP 204.

The local reference expires after ten minutes and is separate from the report IDs. It permits one immediate retry per blocked stage-one record. DCT rechecks consent and destination, excludes weekly activity and other attempts, and preserves server retry delays. Subsequent use of DCT can deliver pending records even if this step was skipped. Without connectivity or another use, a pending report can expire undelivered.

### Reusing an existing installation

Rerunning the installer checks whether the existing DCT executable and its environment can run the complete setup. A compatible installation keeps its Python, original source (including editable installs), extras and dashboard. For an incompatible environment the installer reports its location and requests an explicit same-manager migration. The read-only probe is `dct setup --check-runtime`. If an abandoned tool directory has neither launcher nor installation receipt, inspect it and move it aside as a backup before retrying. Setup never deletes it. A private executable can finish setup when the public launcher is missing. Restore the public launcher with your original package manager so new terminals and shell hooks can find `dct`. Keep the tool environment’s private bin directory out of your shell profile.

Setup stops before writing if a selected Claude Code profile uses a non-default `CLAUDE_CONFIG_DIR`. Use the default profile explicitly or select only Codex. Claude hooks also require a public `dct` launcher on PATH. The installer refreshes recognized, unchanged copies of Claude hooks from DCT 1.8.1. It preserves modified copies and unverified links. If a repair reports a conflict, inspect the named file, move the copy or the link itself aside if you want to keep it, then run `dct integrate repair claude`.

Setup checks all selected clients before returning the combined result. A missing hook dependency such as jq is reported separately from installed MCP and skills. Install the named tools and rerun diagnostics for the affected client. The exit code stays nonzero while any selected client needs attention.

For new Codex registrations DCT keeps a receipt in `.dct-mcp-managed.json` alongside the client's configuration. It records the exact registration DCT wrote. Repair can move an unchanged owned registration to the current executable; uninstall can recognize the old launcher after relocation. Edited blocks and legacy marked blocks without proof stay in place with manual guidance. If the receipt is corrupted, inspect both files and restore a matching backup or move the receipt aside. DCT cannot remove the registration without proof. To finish uninstalling, manually remove only the confirmed DCT block, including its environment table and markers. Unmarked custom registrations never become owned.

### Statistics after an update

The consent dialog starts with a short summary. **Enter or the localized Yes key accepts immediately** on the summary, the details and the full policy screens. No declines immediately. In Polish, T or Enter accepts, N declines and S opens details. Details explains the scope of DCT usage, timing, random identifiers, IP processing, retention and withdrawal. From there P (also П in Ukrainian) opens the full 14-section policy, including the reporting address, controller and contact. Back returns one screen at a time. Custom receivers show their destination up front and have their own policies. Read the official notice offline with `dct privacy` or `dct privacy --lang pl`. Neither command checks for updates.

For the DCT receiver, the terminal flag `--statistics` still requires interactive confirmation. Assistant setup uses the separate question above. A flag alone can enable a custom receiver following its own disclosure. A custom receiver's operator determines its policies.

`dct install-stats receipt` prints the local choice record or JSON null. It contains the time in UTC, language, method, endpoint, notice revision and scope. None of these receipt fields are sent in the payload. A material scope change, migration from unversioned consent or transition from the private pilot to public service pauses measurement and delivery. A new choice discards the previous queue. An editorial notice revision alone keeps the existing choice. Refusals persist. Withdrawal removes the local receipt and measurements.

The dialog follows macOS language preferences, the Windows display language or the message locale on Linux. It supports English, Polish, German, French, Spanish, Portuguese, Italian, Ukrainian, Japanese, Korean and Simplified Chinese. English is the fallback. Language detection is local and reports never include the language.

Each installation attempt and each weekly report has its own random ID. Retries reuse it to prevent duplicate counts. The DCT collector uses the connection IP for rate limiting and omits it from the statistics database. Cloudflare may log traffic. The [security dashboard history](https://developers.cloudflare.com/waf/analytics/security-events/#limits) can cover up to 31 days. Provider logs and backups have separate retention rules. A custom receiver has its own logging and retention policies.

Statistics are optional. Interactive setup asks each time the choice is still open, including during a deferral. In an existing profile, an eligible interactive upgrade or tracking command can offer the choice once. Yes or Enter in the terminal starts measurement from that point. No saves a refusal across clients and upgrades. A chat answer must be explicit. Earlier activity is never backfilled. Interrupting the question or entering whitespace never grants consent. Ctrl-C during setup stops setup.

**Ask me later.** The first reminder is due seven calendar days after the choice, using the device's local date. DCT stores the reminder dates and the proposed receiver locally. It does not count active days or prepare reports before consent. The reminder, assistant setup and manual consent dialog reuse that receiver unless you explicitly supply another address. Deferring a renewal keeps the old consent and queue paused. On or after the due date, a successful interactive tracking command can show the question. A successful tool call in Claude Code or Codex can separately carry a reminder to open `dct install-stats consent`. Delivery to the assistant cannot guarantee that it displays the reminder. If ignored, each channel may remind you again on a later day, at most once per local day per channel. Choosing Later again starts a new seven-day period. A newer decision cancels the previous schedule, including a decision saved by a still-running 1.9.0 client. Restart older clients to load the new prompts.

Scripts, hooks, CI, machine-readable commands and MCP never ask for terminal input automatically. An existing Claude Code or Codex profile can receive one informational hint in its MCP session instructions before choosing. A human can change the preference in a terminal with `dct install-stats consent`, or revoke it with `dct install-stats off`. A fresh setup accepts explicit `--statistics` or `--no-statistics`. An automatic offer quietly skips an inaccessible state file. Explicit setup, consent and revocation show how to recover. If revocation fails, restore access to the original state and retry there until DCT confirms success. For a new profile DCT checks the default state directory and automatically uses `~/.dctools/statistics` if the default is unsafe. The CLI, hooks, MCP and sender share this choice. The existing file takes precedence even after permissions change. If an existing decision cannot be read safely, two profiles conflict, or neither location is safe, measurement stops and setup can continue. Check the storage path and safety warning in `dct doctor`. An explicit `DCT_STATS_DIR` selects a private directory for that profile and must be consistent across processes.

The default destination for users who opt in is `https://stats.dctools.dev/attempts`. No environment variable is needed. A private pilot receipt requires a new choice before public reporting. The [privacy notice](https://dctools.dev/privacy/#en) is also available offline through `dct privacy`. Self-hosting also supports `--stats-endpoint URL`. Configuring a destination alone grants no consent. All explicit addresses are validated before considering the saved choice. Only HTTPS destinations or local HTTP on localhost, 127.0.0.1 and ::1 are supported. Include the exact path `/attempts` without credentials, whitespace, query or fragment. Invalid addresses never replace the saved destination. Setup reports when it ignores an address because a choice is already stored. To review a change, run `dct install-stats consent --stats-endpoint URL`. An invalid pilot setting skips optional reporting without silently choosing another receiver. Without a deferred choice or an explicit address, renewal keeps the saved receiver even when the pilot setting changes. An explicit switch of receiver discards local history and queued reports after a warning.

| Report | Fields | Measurement |
|---|---|---|
| Installation | `attempt`, `week`, `client`, `stage` | Random ID per setup attempt and client, UTC Monday of the starting week, client, and the highest stage reached within 7 days (168 hours) of starting setup (started, connected, first task). |
| Usage | `report`, `week`, `cohort`, `claude_days`, `codex_days` | New random ID per profile per UTC week, its Monday, first measured / consecutive / returning week, and active days per client. Both counts zero represents CLI-only activity. |

For a new consenting installation, the local clock starts when DCT creates the first setup report. A Sunday setup can reach the connection and first-task milestones on Monday. It keeps its original attempt ID and starting week. At exactly 168 hours progress stops, including for an already open session. The deadline stays on the device. Earlier installations without a per-attempt deadline keep their original end-of-week cutoff. DCT never reconstructs past milestones from tasks.

Weekly activity still uses the week of the actual operation. A first task on Monday can update the previous week’s installation and count as activity for the new week. An offline milestone recorded in time can still be delivered during the usual 30-day delivery window.

A successful tracking read or write counts, including a hook checking the changelog, rescanning a plan or recording new checkpoints. Empty or replayed task events, configuration probes, client startup and failed operations do not count. One profile using both clients contributes one weekly report under the same consent. “First measured week” means the first week recorded under that consent. Turning sharing off and on again in one week can give the same profile two weekly report IDs. After a fresh opt-in, DCT schedules setup milestones immediately, combining rapid changes into the highest stage reached. First use each week schedules the initial usage report, including returns. Each weekly ID gets at most one new usage snapshot per UTC day, including the first one. Later activity remains local until another opportunity on a later day and can be missed if DCT is never used again. The previous week's final changes may arrive alongside the new week's first report. Retries can repeat an update. Connection times can reveal usage timing. The new scope pauses earlier grants until renewed and preserves refusals. Hybrid POSTs use `X-DCT-Delivery: hybrid-1`. Self-hosted receivers must support cumulative updates. The previous receiver protocol cannot handle them. The receiver observes the delivery time and source IP. Payloads omit individual operation dates, paths, task contents, database URLs and a permanent profile ID.

Short-lived CLI programs can start a bounded one-shot sender when a report is due. An unavailable collector does not make the tracking command wait for HTTP. A locally disabled receiver consumes no delivery attempt and leaves the retry time unchanged. Transient failures use backoff and respect Retry-After. A temporary edge block, missing route or redirect is retried at the original address after at least an hour. HTTP 425 can indicate a clock difference or an older receiver. Only 400, 409, 413 and 415 retire a refused record. `dct install-stats sync` honors the daily limit and reports deliveries from this run, deferred changes, records waiting for retry and permanently refused records still in local retention. It returns a nonzero exit status while records are waiting or refused, or when local storage is unavailable. `dct install-stats export` shows the locally held data, including the open week. `dct install-stats report files…` combines eligible installation records and reports expired inputs separately. For historical trends use aggregated D1 reports. Turning sharing off discards local measurements, history and pending deliveries; an already in-flight request can complete.

The DCT service accepts reports through day 29 from their UTC Monday. Daily cleanup removes individual reports after 180 days from that Monday. Weekly totals remain indefinitely for trend comparisons. An aggregate can still describe a small group. Keep operator reports private.

Package downloads and the PyPI update check use separate network traffic even with statistics off. Interactive terminal commands and successful MCP tool calls can trigger a background request for the latest dctracker version. The request contains no tool arguments or results. A successful response caches the running version, latest version and check time locally. The result is fresh for 24 hours and the cache file may persist longer. A new MCP server session can include a cached notice in its instructions. Set `check = false` under `[update]` in `dct.toml` to opt out. The [Worker guide](../worker/README.md) covers private reporting, rate limits, live retention, and the additional backup recovery window.

## Release availability

Since **1.6.0** DCT includes the common CLI/MCP tools, Claude Code and Codex
integration installers, `dct integrate`, `dct doctor`, and packaged workflow
skills for both clients. Native Codex hooks remain experimental and require
the host capabilities and explicit trust described below.

For DCT 1.9.1, start with [guided setup](#first-installation). For a manual
installation with Codex, use the commands below. If DCT already has MCP support,
skip the first command.

```sh
uv tool install 'dctracker[mcp]>=1.9.0'
dct integrate install codex
dct integrate status codex --json
dct doctor --client codex --json
```

Use `dct setup` to configure Claude Code, Codex or both. For other MCP clients,
register `dct server` manually. The capability matrix below distinguishes
packaged integrations from experimental hooks and generic MCP support.

The `dct integrate` commands do not initialize or migrate the database. Use the default
SQLite configuration or create `dct.toml` as described in the
[configuration reference](architecture.md). Register a project if it is not
already tracked with `dct project add myproj /path/to/myproj`; normal tracking
operations bootstrap the database as usual. The existing interactive `dct init` remains compatible and
installs Claude Code. It asks before wiring the hooks into
`~/.claude/settings.json`. `dct integrate install claude` explicitly installs its
MCP, skills, hooks and managed instructions. Like `dct setup`, it wires the hooks
as part of the installation.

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

This table describes DCT 1.9.1. Claude Code and Codex can use the same
database and the same 14 workflows. A handoff saved in one client is
available to the other when both use the same project and database.
Hook support depends on the client and the events it exposes.

| Capability | Claude Code | Codex | Other MCP clients |
|---|---|---|---|
| Shared tracking and session tools | 81 MCP tools | The same 81 MCP tools | Register the server over stdio. Discovery depends on the host. |
| Guided setup | `dct setup` in the terminal or conversation | `dct setup` in the terminal or conversation | Manual registration |
| Add or repair an integration | `dct integrate install claude` or `dct integrate repair claude` | `dct integrate install codex` or `dct integrate repair codex` | Client-specific configuration |
| Managed workflow skills | Shared collection of 14, including triage | Packaged: clog, commit, dct-import, dct-init, handoff, pickup, plan-resolve-uncertain, plan-status, release, track, track-list, track-resolve, track-update, triage | Supply client-specific instructions manually |
| Changelog checks and reminders | Claude Code hooks | Experimental native hooks. Review and trust them in `/hooks`. | No packaged adapter |
| Plan-file autoscan | Claude edit/write events | Experimental `apply_patch` events; shell edits need explicit rescan | CLI rescan or MCP `ingest_plan_file` |
| Native plan mirroring | Claude TaskCreate/TodoWrite | Experimental and conditional on actual `update_plan` events | No packaged mirror |
| Managed instructions | CLAUDE.md pointer + shared reference; owned legacy alias retained | AGENTS.md pointer + shared reference; conflicts reported | Manual |
| Integration diagnostics | `dct doctor --client claude` | `dct doctor --client codex`. Check hook trust separately. | Core runtime checks only |

Hook installation and trust are separate from explicit skills. Treat each
client/host version as its own integration surface; do not infer hook parity
from a successful MCP call.

Record real-client acceptance and benchmarks separately from unit/protocol
tests. A working MCP connection alone does not establish skill or hook behavior.
