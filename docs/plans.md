# dct — Plans, Roadmaps & Decisions

How dct indexes markdown plans, specs, roadmaps, ADRs, and retros: stable ULID anchors, DB-owned state, the ingest pipeline, and LLM-assisted classification. ← back to the [README](../README.md).

dct extends the flat items model with **hierarchical plans** — plan markdown files stay the source of truth for content, while dct indexes their structure (sections, checkpoints, decisions) and owns their state (done/pending/rejected, resolved/superseded).

## Concepts

| Entity | What it is | Content source | State source |
|---|---|---|---|
| **plan** | Markdown document indexed by dct (plan/spec/roadmap/ADR/retro/backlog) | MD file + DB index | DB |
| **plan_section** | Heading (H1-H6) within a plan, ULID-anchored | MD (heading text) | DB (section_type, status) |
| **plan_checkpoint** | `- [ ]` checkbox under a section | MD (text) | DB (pending/done/rejected) |
| **sprint** | Named lifecycle-tracked unit of work | DB (first-class) | DB |
| **decision** | ADR, sprint amendment, inline plan decision | DB (first-class) | DB |
| **item** | tracked unit (issue/todo/feature/…) — can be promoted from a plan_section or plan_checkpoint | DB | DB |

## ULID anchors

Every indexed element gets a stable Crockford base32 ULID in an HTML comment. Markdown renderers ignore the comment — the file looks clean but is linkable:

```markdown
<!-- dct:plan:01ARZ3NDEKTSV4RRFFQ69G5FA1 -->
# v0.18 Traversal Semantics Refresh
<!-- dct:section:01ARZ3NDEKTSV4RRFFQ69G5FA0 -->

## Sprint 1: Hub Redesign
<!-- dct:section:01ARZ3NDEKTSV4RRFFQ69G5FA2 parent=01ARZ3NDEKTSV4RRFFQ69G5FA0 -->

- [ ] <!-- dct:cp:01ARZ3NDEKTSV4RRFFQ69G5FA3 parent=01ARZ3NDEKTSV4RRFFQ69G5FA2 --> Write NodeType struct
- [ ] <!-- dct:cp:01ARZ3NDEKTSV4RRFFQ69G5FA4 parent=01ARZ3NDEKTSV4RRFFQ69G5FA2 --> Add unit tests
```

An initial YAML front matter block stays byte-for-byte intact. Its opening delimiter is `---` at the start of the file, optionally after a UTF-8 BOM. A top-level `---` or `...` closes it. DCT leaves arbitrary YAML content opaque, including comments, lists, and multiline values. An unclosed block stops import. The plan anchor goes immediately after the block. The preview gives its insertion line and keeps the original line numbers for headings and tasks.

Outside fenced code and front matter, HTML comments beginning with the reserved word `dct` must use the plan, section or checkpoint syntax shown above. A damaged marker stops the import at the affected line. Use fenced examples to quote marker syntax literally.

**Properties**: stable across heading rename and reorder. Before ingest writes anchors or database rows, it validates the plan's project and every existing section/checkpoint anchor's plan ownership. Copying an existing section or checkpoint anchor into another plan is refused with its ULID and owning plan; remove the copied identity to import it as a new element. A malformed or repeated checkpoint marker on a checkbox line stops preview and import with a line number. Correct the marker before retrying. Existing parent-reference mismatch warnings and missing-parent handling remain unchanged.

## State semantics

- **MD file defines WHAT** the checkpoints and sections are.
- **DB owns WHEN** they are done (checkpoint status, section status, sprint assignment, decision lifecycle).
- User edits `- [ ]` → `[x]` in MD **are NOT** read after first import — state is DB-only (use `complete_plan_checkpoint` MCP tool or CLI).
- **First-import gate** (`plans.imported_at IS NULL`) reads `[x]` as `status='done'` once to capture pre-dct history; subsequent rescans ignore MD brackets.

## Discovery patterns

`/dct-import` and the autoscan hook detect these paths (relative to project root):

| Pattern | `kind` |
|---|---|
| `docs/plans/**/*.md`, `**/plans/*.md` | `plan` |
| `docs/specs/**/*.md`, `**/specs/*.md` | `spec` |
| `docs/adr/**/*.md`, `**/adr/*.md` | `adr` |
| `ROADMAP.md`, `*/ROADMAP.md`, `roadmaps/**/*.md` | `roadmap` |
| `TODOS.md`, `*/TODOS.md` | `backlog` |
| `FUTURE.md`, `*/FUTURE.md` | `backlog` (kind-hint=future) |
| `docs/retros/*.md`, `retros/*.md` | `retro` |

**Hardcoded exclusions**: `node_modules/`, `.venv/`, `venv/`, `.git/`, `target/`, `dist/`, `build/`, `.next/`, `coverage/`, `*.min.md` (fixed list — the once-documented `[plans].discovery_include/exclude` overrides never had a code consumer and were removed in the ADR #52 key audit).

## Approval before ingest

Plan previews fit the presentation to the rendered length. Up to 15 lines stay in the approval option, up to 75 lines use pages, and longer previews use a private local file with the same digest. The edit option returns control to the owner for editing outside the assistant, so the file-edit hook cannot silently approve the import.

The import skill requests `preview_plan_file` from the DCT server and passes its `preview_digest` to `ingest_plan_file` alongside the same path, project and enrichment choice. Preview checks anchor ownership and shows structural changes, retained rows and skipped checkboxes. It never writes the file or invokes the classifier. A changed input causes a refusal before anchor injection. Repeat preview and approval after a refusal. The digest checks the observed inputs at import time; it does not lock the file or database against concurrent edits. Automatic rescans and legacy callers retain their existing unguarded behavior.

## Ingest pipeline

When `/dct-import` or the hook ingests a file:

1. **Parse and prevalidate** (mechanical, code-fence-aware) → sections, checkpoints, existing ULID anchors, warnings. Refuse foreign/deleted plan, section or checkpoint identities before source-file or database effects.
2. **Ensure ULIDs** — missing plan/section/checkpoint ULIDs are generated + structurally-derived parents filled.
3. **Write-back** (atomic, `os.replace` via a private temporary file beside the plan) — insert missing ULID HTML comments while preserving original text, mixed line endings and the presence or absence of a final newline. DCT checks file identity and preserves POSIX mode bits and group ownership. It refuses to replace multiply linked files, files with unsupported ACLs, or files whose access controls cannot be safely preserved. New anchor lines use a nearby CR, LF or CRLF separator. If a database write fails after insertion, preview the anchored file again before retrying.
4. **Hash** → `sha256(file)` stored as `plans.source_hash`. Rescans match rows by ULID, including when the file hash is unchanged.
5. **Upsert** plans/sections/checkpoints. On first import reads `[x]` as historical done-state. On rescan, MD brackets are ignored (DB owns state).
6. **Classify uncertain sections** (when enabled) — apply the configured provider. Local rules are the default; unknown headings remain `uncertain`. An explicitly configured command can enrich them.
7. **Manual precedence**: `classification_source="manual"` with a resolved type survives all later rescans, including changed headings and positive automatic inference, until explicitly reset to `uncertain` or another manual type. Heading/order/content still update normally. Automatic results use primary key, observed classification revision and unchanged inference input; stale results never overwrite an owner decision.

## Rules-first classification

New configurations use `[classification].provider = "rules"`, reusing the parser's deterministic rules without invoking a model. Unknown headings remain `uncertain` with `needs_llm_review=true`. Set `provider = "disabled"` to skip enrichment entirely.

To retain optional Claude enrichment, explicitly set `provider = "command"` and `command = ["claude", "--print"]`. Existing configurations with an explicit command/model/timeout or legacy `[plans].classify_*` values continue to select the command provider unless a provider is explicitly specified.

Commands run as argv without a shell, with the classification prompt appended as one argument. Only a Claude executable receives the legacy `--model` option. A custom command receives its configured arguments unchanged plus the prompt. Before an ingest with effectively enabled command classification or an explicit batch begins, the known effective Claude model (explicit `--model` / `--model=` overrides the legacy default) is validated against the metadata storage limit. Invalid configuration on those paths runs no command and writes nothing. An explicit false ingest flag or false configuration default still imports structure without validating unused command configuration or invoking a provider; custom-command models remain unknown. A later command failure preserves and reports successful earlier batch sections. Missing executables, timeouts, errors and ambiguous output leave the section uncertain. Remote provider implementations remain future work. Successful classifications record actual rules/command/manual source, provider, known model, UTC classification time and a monotonic revision. Unknown legacy provenance stays null; prompt bodies, credentials and argv are never stored. A rules hit under command configuration is recorded as rules.

`[plans].auto_resolve_uncertain` and the existing CLI/MCP switches still control whether the configured provider is consulted. Enabling resolution does not implicitly enable a network model.

## Explicit resolution of indexed sections

MCP uses integer primary keys: `set_plan_section_type(section_id, section_type, project)` applies a manual type or revokes it with `uncertain`; `resolve_uncertain_sections(plan_id, project)` processes the selected plan's indexed uncertain sections. Every argument is a separate top-level parameter. The project guards the live parent plan and section. No replacement sections, anchor injection, full-file rescan or checkpoint mutation is involved.

CLI aliases are explicit ULIDs, with a mandatory project guard:

```sh
dct plan set-section-type <section-ulid> prose --project <slug> --json
dct plan set-section-type <section-ulid> uncertain --project <slug> --json
dct plan resolve-uncertain <plan-ulid> --project <slug> --json
```

The setter returns `{id, ulid, section_type, classification_source, changed}`; same-value replay leaves revision/time unchanged. Revocation writes manual origin with uncertain type/confidence and review=true, permitting later automation while retaining the owner's origin. Batch returns `{plan_id, plan_ulid, resolved:[ids], unresolved:[{id,reason}], skipped:[{id,reason}], remaining_uncertain:n}` from actual post-operation state. Obtain strategy consent before running a configured external command. Disabled/missing/failed commands leave unresolved rows; successful rows remain saved if a later invocation fails. Rerunning targets only remaining uncertainty. Provider work holds no write transaction; unchanged row/input/revision guards prevent stale writes.

## Classification rules

The parser first applies regex patterns (high confidence, instant, no cost):

- `sprint` — `^Sprint \d+:?`
- `phase` — `^Phase \d+\b` or `^Phase [A-Z]\b`
- `task` — `^Task \d[\d.-]*`
- `block` — `^Block [A-Z]\d*`
- `milestone` — `^Milestone [MA-Z]\d+`
- `decision` — `^ADR[- ]\d+`
- `changelog` — `^(Added|Changed|Fixed|Removed)$` (as H3 inside a plan)
- `adr_section` — `^(Context|Decision|Consequences|Alternatives)$` (inside an ADR)
- `reference` — `^(Appendix|References?|Open questions?)\b`
- `prose` — numbered spec/plan headings: `^\d+(\.\d+)*\.?\s+\S` (covers `1. Problem`, `4.1 Glossary`, etc.)
- **fallback** → `uncertain` with `needs_llm_review=true` → the LLM classifier picks up the slack.

## Hook-driven passive sync

`dct/hooks/dct-plan-autoscan.sh` is a PostToolUse hook installed by `dct init`. It fires after `Edit`/`Write`/`MultiEdit` on files matching the discovery patterns.

```bash
# ~/.claude/settings.json — wire the hook
{
  "hooks": {
    "PostToolUse": [
      {
        "matcher": "Edit|Write|MultiEdit",
        "hooks": [
          {"type": "command", "command": "bash ~/.claude/hooks/dct-plan-autoscan.sh"}
        ]
      }
    ]
  }
}
```

`dct init` wires this automatically (with your consent) — see [docs/hooks.md](hooks.md).

**Fire-and-forget**: the hook spawns `nohup dct plan rescan <file> --quiet --resolve-uncertain & disown` so the user never waits. The log lands in `$TMPDIR/dct-rescan-<ts>-<pid>.log`.

**Handles two cases**:
- Brand-new plan file without ULIDs → full ingest + ULID injection on first save.
- Already-tracked plan edit → hash compare → re-parse → upsert changed rows.

## Promote section/checkpoint → item or sprint

Plan fragments that deserve their own lifecycle can be promoted:

```
mcp__dct__promote_section_to_item(section_id, item_type, priority?, title?)
mcp__dct__promote_checkpoint_to_item(checkpoint_id, item_type, priority?, title?)
mcp__dct__promote_section_to_sprint(section_id, code, name?, goal?, kind?)
```

**`promote_section_to_sprint`** is the opt-in materialization of a `## Sprint N` plan heading into a first-class `sprints` row with a unique project-scoped `code`, lifecycle, and optional goal. Sections labeled `section_type='sprint'` are **not** auto-materialized — automatic promotion would cause namespace collisions (plan A's "Sprint 1" vs plan B's "Sprint 1" vs DB sprint "v0.2-ship"). The user picks `code` explicitly (e.g. `v0.2-hub`).

The original section/checkpoint stays in the plan; the new item/sprint is back-linked via `converted_to_item_id` or `plan_sections.sprint_id`.
