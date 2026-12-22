# {{host.skill-prefix}}dct-import — Import Existing Tracking Data

## Import paths

Markdown files fall into three buckets; each uses a different tool:

| Bucket       | Files                                                       | Tool                                     |
| ------------ | ----------------------------------------------------------- | ---------------------------------------- |
| **Plan-like**| plans, specs, ADRs, roadmaps, retros, backlogs              | `mcp__dct__ingest_plan_file` (plan pipeline) |
| **Issue-like**| ORCH-N / BUG-N custom-field files, TODOS with inline status | items + checkpoints (item path, see Pattern Catalog below) |
| **Changelog**| CHANGELOG.md, changelog.md, changelog_unreleased.md         | `add_changelog` for unreleased; `import_released_changelog` for history |

The plan pipeline handles ULID injection, `[x]` historical state, and
optional classification of uncertain sections with the configured provider
(local rules by default, or a configured command) in one call — you don't
re-implement Pattern Catalog logic for plan-like files.

## Key principle

The assistant proposes; the user decides through {{host.question-method}}. Never auto-create
without confirmation. Ambiguous entries are flagged and asked one-by-one.

## Workflow

### Step 1: Detect candidate files

Scan project root (and common subdirs) for typical tracking files. Apply
the stale-file skip list FIRST (see below) — do not even offer skipped
paths to the user.

Typical patterns (file name heuristic):
- **Plan-like** (→ `ingest_plan_file`):
  - `docs/plans/*.md`, `docs/specs/*.md`, `docs/adr/*.md`, `docs/retros/*.md`
  - `ROADMAP.md`, `TODOS.md`, `FUTURE.md`, `BACKLOG.md`
  - `SPRINT*.md`, `PLAN*.md`
- **Issue-like** (→ item path):
  - `ISSUES.md`, `BUGS.md`, `*issues*.md`, `*orchestrator*.md`
- **Changelog** (→ `add_changelog` / `import_released_changelog`):
  - `CHANGELOG.md`, `changelog.md`, `changelog_unreleased.md`

### Step 2: Choose one import path per file

Use the filename and content to distinguish plan structure, independent issues and changelog entries. A roadmap, sprint plan or backlog stays on the plan path even if it contains checkboxes or loose bullets. If a TODO or ideas file could represent either a plan or independent items, ask which it represents before preparing its preview.

### Step 3: Prepare the preview without writes

**Plan-like file.** Request `mcp__dct__preview_plan_file(file_path, project, auto_resolve_uncertain=false)` on the same server as the import. For proposed enrichment, preview again with `auto_resolve_uncertain=true` before approval. Preview reads the complete file and existing rows without writing anchors or running a provider. If the tool is missing, returns an error or cannot read the intended project, stop this file before approval.

Show the returned project, resolved absolute path, title, kind, existing plan ID if present, first-import status and whether the file will be rewritten. Use the returned sections and checkpoints in source order. Explain structural updates with their previous values, manual types, retained rows, orphan skips, missing anchors with line numbers (including `plan_anchor_insert_line` after any YAML front matter), warnings and which classifications remain pending. A checkpoint whose parent section has no anchor yet names that parent by its line number. Show the effective provider and the possible external command cost before asking permission. Never invent future identifiers or classification outcomes. Keep the exact `preview_digest` with that proposal.

**Issue-like or changelog file.** Use the applicable Pattern Catalog mapping to preview the proposed rows, duplicates and ambiguities.

### Step 4: Present review — {{host.question}} pipeline

First {{host.question}}:
- question: "Found N files. Which to import? Under Other: name any set of
  files, or cancel." — with more than 3 files it also names the rest ("Also
  found: <file>, <file>.")
- options (at most 4): up to 3 files, one per option, formatted
  `TODOS.md (304 lines) — checkbox TODOs`, plus `"All detected files"` (with
  one file: that file and `"Cancel"`).
- Other names any subset, listed files included ("TODOS.md and BUGS.md");
  "cancel" there, or dismissing the dialog, cancels the import: nothing is
  written.

For a selected plan-like file, collect approval for exactly one `ingest_plan_file` call. Use the complete Step 3 preview with its exact `preview_digest`. Size the presentation by displayed lines after wrapping, including headings and explanations. These plan-specific rules take precedence over the general dialog layout below.

- Up to 15 displayed lines, put the entire preview inside the approval option.
- From 16 through 75 displayed lines, use a first page and up to four Details pages of at most 15 displayed lines each. Make every page available before the decision. When a client needs a minimum number of options, use a separate reading step. Reading a page never approves the import.
- Above 75 displayed lines, or if the whole preview cannot fit, provide the entire readable preview as a private local file outside the repository. Create a fresh file with owner-only access, include the project, path and digest, and give the owner the exact path or link. Ask for explicit approval of that digest only after the owner can read the entire file. If file delivery is unavailable, show the complete preview in successive reading steps before asking. Never approve from a summary or truncated content.

Offer “Import this plan”, “Edit in my own editor”, “Skip this file” and “Cancel import”. For the edit choice, stop without writing and do not edit the file through the assistant. An agent edit may trigger the automatic import hook. Wait for the owner to finish editing outside the client, then repeat Step 3 and ask for fresh approval. Rebuild the entire preview whenever its contents, policy or digest change.

For each selected issue-like or changelog file, ONE {{host.question}} with the proposed table inside
it — the preview of "Import all as listed", on "Details" pages when longer
than 15 lines (Rules: readable decision material):
- question: "Proceed with <file>? (N entries, M ambiguous)"
- options (at most 4):
  - `"Import all as listed"`
  - `"Resolve ambiguities one-by-one"` — one {{host.question}} per flagged row
  - `"Edit first"` — free-text {{host.question}}, parse corrections, ask
    again with the corrected table
  - `"Skip / cancel — I will say which"` — the owner says "skip" (this file
    only, the next selected file follows) or "cancel" (the import ends
    here); neither writes a row of this file, and rows of files already
    imported stay

### Step 5: Execute

For issue-like and changelog files, check existing items/history before importing to avoid a known duplicate. Imports are per operation, not a whole-file transaction; retain every acknowledged id and report partial completion. After an ambiguous write response inspect its result before retrying.

**For plan-like files** (plan pipeline):
- Call `mcp__dct__ingest_plan_file` with separate top-level parameters: the approved absolute `file_path`, `project`, the same boolean `auto_resolve_uncertain` and the exact `preview_digest`. Use true only with approval for the configured strategy. If any input changes or approval is stale, show a fresh preview and obtain approval again. Never drop the digest to bypass a refusal.
- The tool handles ULID injection, DB upsert, first-import `[x]` historical
  state, and optional classification with the configured provider in one
  call.
- This DOES modify the MD file by injecting `<!-- dct:plan/section/cp:<ULID> -->`
  HTML comments — this is intentional; the anchors are the stable cross-cut
  between file and DB. A later database error can leave the source already anchored.

For confirmed items and changelog entries, use the applicable steps below.
1. Items: `mcp__dct__create_item(...)` — **REMEMBER the returned `id`** per entry.
   Pass a `short_title` for every item: a 2-4 word English noun phrase naming
   what it is about (≤ 50 chars, no item number, no project name), derived
   from the title — even when the title itself stays in its source language.
   Every create ack must echo `short_title` (null when none was stored). A
   missing key means the MCP server's contract is outdated: STOP the import
   and report an unsupported server contract (restart / upgrade the server).
   Do NOT retry the create — that item already exists.
2. Parent + sub-tasks: after creating the parent item, loop
   `mcp__dct__add_checkpoint(parent_id, text)` for each sub-task —
   remember each checkpoint id. Mark already-done sub-tasks via
   `complete_checkpoint(cp_id)` in a second pass.
3. Changelog entries: use `mcp__dct__add_changelog` only for unreleased
   entries, including a latest version explicitly approved as unreleased.
   For approved historical rows, use `mcp__dct__import_released_changelog`
   with the original version and approved release date as described in Format D.
   Do not import skipped rows or create items for changelog entries.
4. Provenance: `mcp__dct__add_note(item_id, f"Imported from {filename} on {date}")`
   for every item. This feeds the post-migration audit trail.
5. For issue-like / changelog: NEVER modify or delete the source markdown file.

### Step 6: Report

For a successful plan ingest, report the returned `plan_id`, `is_first_import`, `sections_created`, `sections_updated`, `checkpoints_created`, `ulids_injected`, classification counts and warnings. After a failure inspect the actual file and ledger for partial work before proposing a retry. Summarize confirmed issue-like items, their checkpoints and changelog entries separately.

---

## Pattern Catalog

Use these mappings only on files routed to the issue-like or changelog path in Step 2.

### Format A — Issue-like TODOs (checkbox flat list)

```markdown
## P1 — Blockers
- [ ] Fix parser crash on empty files
- [x] Rotate session tokens  ← already done

## P2 — Important
- [ ] Add progress bar
```

Mapping:
- Section heading `## P1 — ...` → `priority="P1"` for items in that section
- `- [ ]` / `- [x]` → `status="open"` / `status="resolved"`
- `✅` or bare `**DONE**` or `STATUS: DONE` at entry end → equivalent to `[x]`
- Line after dash → `title` (strip bold markers, emoji, leading/trailing whitespace)
- `item_type` defaults to `todo` unless entry text matches type triggers
  ("bug", "crash", "error" → issue; "add X" → feature; etc.)

### Format B — Custom issue format (ORCH-N, BUG-N)

```markdown
## ORCH-3 — Scheduler race on concurrent writes

**Where**: cmd/scheduler/dispatch.go:142
**Problem**: Two workers claim the same job when heartbeat skipped.
**Fix**: Add advisory lock around SELECT FOR UPDATE SKIP LOCKED.
**Severity**: P1
**Status**: open
```

Mapping:
- Heading → `title` (strip the ID prefix or capture it as tag — see the tag note below)
- `**Where**:` → `source_file` (+ `source_lines` if line range present)
- `**Problem**:` + `**Fix**:` → merged into `description`
- `**Severity**:` → `priority` (P1/P2/P3)
- `**Status**:` → `status` (map "open"/"in progress"/"done"/"resolved")
- `item_type="issue"` (that's what this format represents)
- Prefix like `ORCH-3` → `tags=["orch"]` (derive bucket tag from prefix)

**Tag note**: tags come from a global, normalized dictionary. A derived bucket
tag can trip the similarity guard against a name that already exists (`orch` vs
`orchestrator`) — the create is then REFUSED with a suggestion and the item is
rolled back. Default to the suggested existing tag; when the new bucket is
genuinely wanted, call `mcp__dct__add_tag(name=..., force=true)` once, then
re-run the import batch.

### Format C — Keep-a-Changelog with [Unreleased]

Standard format:
```markdown
## [Unreleased]
### Added
- New Python parser support

### Fixed
- Memory leak in watcher
```

Mapping:
- `### Added/Changed/Fixed/Removed` → `category` directly
- Bullet → `entry`
- Only import `[Unreleased]` section by default (past versions already released)

### Format D — Keep-a-Changelog WITHOUT [Unreleased]

Some projects have only historical version sections. Ask whether to import the latest version as explicitly unreleased, import the exact historical rows with their stated versions/dates, or skip. A latest-as-unreleased choice uses `add_changelog` and is explicitly shown as such; it is not a discovered historical release.

Before historical writes, read existing history (`list_changelog(project=<slug>, unreleased_only=false)`) and preview exact category, entry, version, stated date (or import-time default), component/source and supported related item per row. Check duplicates against existing rows; this does not establish automatic deduplication or whole-file atomicity. Import only the approved files and rows.

Historical rows use `import_released_changelog(project=<slug>, category=<category>, entry=<text>, version=<original spelling>, released_at=<stated ISO-8601 or "">, component="", source_file="", source_lines="", related_item_id=0)`. Every field is a separate top-level parameter. CLI equivalent: `dct clog import-released <project> <category> <entry> --version <version> [--released-at <ISO-8601>] [--component ...] [--source-file ...] [--source-lines ...] [--related-item N] --json`.

A stated date-only value becomes 00:00:00 UTC on that day; full timestamps require an offset and normalize to UTC. Malformed timestamps write nothing for that row. An absent date uses current import time, reported as `released_at_source="import_time"`, never as a discovered original release date; supplied dates return `released_at_source="stated"`. The ack carries saved id/project/category/version/released_at/source; retain every returned id. Original version spelling is preserved. Versions with release records or above current_version refuse.

Per-row failure leaves earlier successful rows intact: report exact acknowledged ids, failed/unattempted rows and cause. An ambiguous response is inspected before any retry, never blindly imported again. No automatic branch/worktree attribution is made for historical events. Historical import changes neither current_version, unrelated unreleased entries nor release records. Never use add→release stamping, `release_changelog`, advance, tags, commits, reconstruction or compensating deletion for import. Preserve source Markdown for changelog/issue rows.

### Format E — Empty subsections

```markdown
## [Unreleased]
### Added

### Fixed
- Actually something here
```

Skip empty subsections gracefully — do not create placeholder items. If
ALL subsections under [Unreleased] are empty, treat the file as "no
unreleased content" and move on.

### Format F — Independent ideas (prose or loose bullets)

```markdown
## Maybe someday

Would be cool to support Ruby parsers. The challenge is...

Another idea: plugin system for custom languages.
```

Mapping:
- Each H2/bullet → `item_type="idea"`, `priority="future"`
- Description = the prose underneath (first 500 chars)

### Format G — Conventional-commit style entries

```markdown
- feat(parser): add Python support
- fix(watcher): memory leak on large trees
- refactor(graph): extract schema builder
```

Mapping (useful when importing from git log turned into markdown):
- Prefix `feat:` / `feat(scope):` → `category="added"`, `component=<scope>`
- `fix:` → `category="fixed"`
- `refactor:` / `chore:` / `perf:` / `style:` → `category="changed"`
- `revert:` / `remove:` → `category="removed"`
- Text after `:` → `entry`

### Format H — No-changelog graceful case

If the project has NO changelog file, do NOT error. Report: `"No changelog
file found — skipping changelog import"` and continue with items only.

---

## Stale-file skip list

Skip these paths during Step 1 detection — do NOT offer them to the user.
Common sources of already-migrated / archival / generated content:

- `.cursor/plans/`, `.cursor/chats/` — Cursor working files
- `worktrees/`, `.git/worktrees/` — git worktree dirs
- `old_modules*`, `old-*`, `*-archive`, `archive/` — manual archives
- `node_modules/`, `target/`, `dist/`, `build/` — build outputs
- `.venv/`, `venv/`, `__pycache__/` — Python virtualenvs
- `.claude/`, `.gstack/` — plugin internals
- Any file matching `*.bak`, `*.old`, `*~`

User can override ("include archive/old-bugs.md anyway") via explicit path
in their {{host.skill-prefix}}dct-import invocation.

---

## Edge case handling

### Bilingual / mixed-language titles

Polish, English, mixed — preserve as-is. Do not translate, do not strip
language markers. Example: `"Parser crashes / Parser się wywala"` stays
as the title unchanged.

### Done-status recognition for issue-like items

A sub-task is DONE when ANY of these hold:
- `[x]` or `[X]` prefix
- `✅` marker anywhere in the line
- Literal `**DONE**`, `STATUS: DONE`, `[DONE]`, `(done)`, `— done`
- Line struck through with `~~text~~`

### No sprint / no plan / no checkboxes

If an issue-like file is pure prose without structure, offer to import as a single
`item_type="idea"` with the file content as description (truncated to
~1000 chars with link to full file path).

---

## Rules

{{shared.language}}
{{shared.consent}}
- **Plan-like files → `ingest_plan_file`** — the plan pipeline owns ULID injection
  and first-import state semantics. Do not re-implement these inline.
- **Issue-like / changelog files → items / changelog path** — uses the Pattern
  Catalog above.
- **Plan-like ingest DOES modify source files** — it injects HTML-comment
  ULID anchors. Preview their locations at Step 3.
  Other formats: NEVER modify source files.
- **Provenance notes are mandatory on the item path** — every imported
  item gets `add_note("Imported from <file> on <date>")`. Plan-like entries
  have `plans.source_file` + `plans.imported_at` which serve the same role.
- **Respect stale-file skip list** — do not even offer those to the user.
- **One file, one path** — resolve an ambiguous route before previewing it.
- **Changelog missing is OK** — skip gracefully, never error out.
- **Ambiguities are NEVER silent** — always flag and ask.


{{shared.discovery}}
