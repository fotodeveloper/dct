# {{host.skill-prefix}}commit — Git Commit (dct-aware)

Universal commit workflow. Auto-detects the project from CWD and mirrors the
global hook's exemption rules so the first attempt passes. The owner sees ONE
screen — the files, the message and the entries the commit marks as done —
and answers it once (Step 6).

## Tool discovery

{{shared.discovery}}

Load `list_projects`, `count_unreleased_changelog`, `list_changelog` and `update_changelog` before preflight when deferred.

The trailer format and the range / proof rules are implemented ONCE by the
release workflow (`dct clog candidates --json`, `dct release plan --json`;
schemas in `docs/release-workflow.md`) and described in
`docs/assistant-fallbacks.md` ("Changelog proof: trailers and range") — on
divergence the code and that doc win.

## Workflow

### Step 1: Preflight (ONE parallel message)

Run all probes in a single parallel message:
- `git status`
- `git diff --cached --stat`
- `git diff --stat`
- `git log --oneline -5`
- `git branch --show-current` (empty = detached HEAD) and `git rev-parse --show-toplevel`
- `mcp__dct__list_projects()` — match longest path prefix → `slug`, `current_version`
  and the stored trailer preferences `commit_co_authored_by` /
  `commit_session_link` (no row = not a dct project)
- `dct clog candidates --json` (dct project only) — its `secret_like` list
  names the changed files whose path looks like a secret (Step 4); the
  trailer candidates are read again in Step 5, after the staging
- `mcp__dct__count_unreleased_changelog(project, branch=<current>, include_unbranched=true)`
  — changelog count for this branch (uncertain entries — no branch, or
  server-detected — count too); detached HEAD → omit `branch`
  (project-wide count — a gate only, never a candidate list)

If nothing changed AND nothing staged → "Clean tree, nothing to commit", stop.
New (untracked) files are changes like any other: Step 4 applies the same
rules to them — no question of their own (a commit of new files only, such
as a new module or a first commit, gets the one screen too).

### Step 2: Version-bump redirect to {{host.skill-prefix}}release

If staged changes look like a version bump, STOP and suggest `{{host.skill-prefix}}release`:
- `changelog.md` / `CHANGELOG.md` staged AND contains a new `## [X.Y.Z]` heading
- A staged `version = "..."` change in `pyproject.toml`, `Cargo.toml`, `package.json`, `tauri.conf.json`, `plugin.json`

Only a STAGED version bump redirects here. The number of unreleased entries
is never a reason to suggest `{{host.skill-prefix}}release` — when to release is the owner's
call.

Ask via {{host.question-method}}: "Staged changes look like a version bump. Prefer {{host.skill-prefix}}release?"
→ `"Run {{host.skill-prefix}}release instead"` / `"No — regular commit"` / `"Cancel"`. Release commits
use the literal `release: vX.Y.Z` format (no scope, no version suffix).

### Step 3: Changelog guard

If a project was detected and `count == 0` (per branch, see Step 1) AND the
files to commit contain non-exempt code, ask via {{host.question-method}}: "No unreleased changelog entry. Add one now?"
→ "Yes, via {{host.skill-prefix}}clog" (invoke `{{host.skill-prefix}}clog` or `add_changelog` inline) / "Skip (warn: may
hit the hook)" / "Cancel".

The count is ONLY this gate (are there entries at all?) — never proof that an
entry belongs to this commit. Which entries the commit carries is decided in
Step 5, from the final staged diff.

**Exempt patterns** (no changelog required if ALL staged files match). They
decide only whether an entry is REQUIRED — attaching an existing matching entry
(Step 5) is always allowed, exempt paths or not:
- `.claude/`, `.github/`, `.cursor/`, `.vscode/`, `.gstack/`
- `docs/`, `scripts/`, `tests/`, `test_*` at the repository root, `conftest.py`
- `AGENTS.md`, `CLAUDE.md`, `CLAUDE.local.md`, `README.md`, `LICENSE*`
- `changelog*`, `CHANGELOG*`, `VERSION`, `.gitignore`
- Config files: `pyproject.toml`, `Cargo.toml`, `package.json`, `biome.json`, `Dockerfile*`, `docker-compose*`

**Paths that look like a secret** — ONE predicate, shared with `{{host.skill-prefix}}release`:
the `secret_like` list of `dct clog candidates --json` (`{path, staged,
unstage}` for every changed file — staged, unstaged and untracked). It judges
a path by its file name only and is never a content scanner: `.env`,
`.env.*`, `*.pem`, `*.key`, `id_rsa*`, `*.p12`, `credentials*.json`; the
templates `*.example` / `*.sample` (`.env.example`, `.env.sample`) are
ordinary files, like any other configuration. Without the CLI (not a dct
project, CLI missing) apply exactly these name patterns by hand.

**Blacklist — NEVER stage:** every secret-like path above, binaries,
generated artifacts (`dist/`, `build/`, `target/`, `*.pyc`).

### Step 4: Stage (explicit paths) — BEFORE selecting the trailer

The order is fixed: **stage (Step 4) → select (Step 5) → commit (Step 6)**.
The trailer attests what the commit CONTAINS, so the index must hold exactly
the commit's content before any entry is chosen, and nothing is staged after
the choice.

Stage path by path — never `git add -A`, `git add .`, or globs:

```bash
git add -- dct/core/items.py tests/test_items.py
```

- A path that is ALREADY partially staged (it shows in both
  `git diff --cached` and `git diff`) is a deliberate choice: leave it as it
  is — never re-add the whole file unless the user asks to include its
  unstaged hunks too.
- When the user staged everything themselves, there is nothing to add — the
  index is the plan (but see the secret-like stop below).
- A secret-like path that is unstaged or untracked is never offered for
  staging and never staged: it stays out, and the Step 6 screen names it
  under "Not included (looks like a secret)".
- **A secret-like path that is already staged STOPS the commit** before the
  screen. Say it in one plain sentence — "`.env` is staged and looks like a
  secret, so I stop here" — and show its `unstage` command exactly as the
  candidates give it (quoted, with the `--` separator: `git restore --staged
  -- .env`; before the first commit `git rm --cached -q -- .env`). Never run
  that command yourself and never change the user's index — the user decides.
  If the file really belongs in the repository, the user commits it with git
  directly; `{{host.skill-prefix}}commit` never does.

Stage without a question when the choice is clear: the changed files are the
work the entries describe. Ask via {{host.question-method}} only when there is a real
choice — several changed files that do not all belong to the entries (which of
them go into this commit?). A blacklisted path (secret-like, a binary, a
generated artifact) is never an option of that question: it stays out and the
screen lists it. The files staged here are shown on the Step 6 screen, where
"Change" can still alter them.

### Step 5: Select the `Changelog:` trailer from the FINAL staged diff

The trailer is the proof the release workflow reads later: an entry no
commit names is released only after an explicit attestation. The rules are
computed by the workflow, not by this skill (`dct/workflows/release/`,
schema `docs/release-workflow.md`):

1. **Candidates** — Step 4 is done, the index is final. Run
   `dct clog candidates --json` in the current checkout. It returns
   `confirmed` (client-recorded entries of THIS branch and checkout),
   `uncertain` (server-detected or without provenance, whatever branch they
   store; on a detached HEAD every entry of this checkout), `other_branch`,
   `already_proven` (ids a commit of the range already names — never cited
   again) and `staged_files`. Show its `warnings` (detached HEAD, approximate
   range). **CLI missing or too old:** retrieve the unreleased rows with
   `mcp__dct__list_changelog(project=<selected slug>, unreleased_only=true)`
   and classify them by hand against the current branch and actual toplevel.
   `branch_source="client"` plus this branch AND checkout is confirmed;
   server-detected or absent provenance is uncertain regardless of its stored
   branch/worktree. A client row of this branch with no worktree is uncertain;
   client rows proven to belong to another checkout are excluded. On detached
   HEAD no row is confirmed: this checkout's candidates remain uncertain.
   Client rows from another branch remain `other_branch`, never a confirmed
   list of every branch. Exclude `already_proven` ids under the same release
   range, trailer, revert and squash rules of "Changelog proof: trailers and
   range" (Tool discovery); disclose an
   approximate or unverifiable range, never treat the raw list as proof.
   Then apply Steps 2–5 below: compare the complete staged diff and obtain
   consent before confirming an uncertain row against the actual checkout.
2. **Match against the complete `git diff --cached`** (and `staged_files`):
   keep the `confirmed` candidates whose entry text / `source_file` describe
   what is staged. Ask via {{host.question-method}} when unsure.
3. **`uncertain` candidates are matched too, but never attached
   automatically.** When one matches the staged diff, ask; only on
   "yes" confirm it against the ACTUAL checkout first —
   `mcp__dct__update_changelog(entry_id, branch=<current>, worktree=<toplevel>)`
   (both fields) — then attach it. A candidate that describes another change
   is left alone.
4. **Detached HEAD** (`checkout.detached`): a soft presence check only.
   There are no confirmed candidates; every entry of this checkout is
   `uncertain` (`detached_head`) — ask which (if any) the commit carries.
   Confirm a server-detected one with
   `mcp__dct__update_changelog(entry_id, worktree=<toplevel>)` (no branch
   exists; its unconfirmed branch is cleared). Never fall back to an
   unfiltered list of every branch.
5. **No match, but `other_branch` entries describe the staged change**
   (recorded before a branch rename or switch) → offer
   `mcp__dct__update_changelog(entry_id, branch=<current>)`, then re-select.
6. Format: ONE line `Changelog: <id>, <id>` — ids ascending, comma + space —
   in the final trailer block, before `Co-Authored-By:`. No selected ids → no
   `Changelog:` line.
7. **The strict format is reserved**: a column-0 line
   `Changelog: <ids>` ANYWHERE in the message counts as proof. When a body
   shows the format as an example, quote or indent it (`> Changelog: 12`) so
   it proves nothing.

### Step 6: Commit — one screen, then `git commit` WITHOUT another `git add`

The screen — the staged files, the full message and the entries the trailer
marks as done — travels inside the dialog, as the preview of the "Commit"
option (Rules: "The screen travels inside the dialog"):

```
Commit on feat/x — 2 files
  dct/core/items.py
  tests/test_items.py
Message:
  feat(core): add checkpoint CRUD (v0.1.0)

  Changelog: 12, 15
  Co-Authored-By: {{host.coauthor}}
Entries marked as done: #12 [added] Checkpoint CRUD · #15 [fixed] Empty title crash
```

ONE {{host.question}} — "Commit 2 files on feat/x?" → "Commit" (its preview:
the screen) / "Change — I will say what" / "Stop". A screen longer than 15
lines (many files, a long body) continues on the "Details" pages of the same
dialog. NEVER commit without the owner's "Commit" on this screen.

- **"Commit"** → run the commit below, exactly what Step 4 staged.
- **"Change"** → apply what the owner says. A change of the message only
  (wording, type, scope, a trailer dropped or added for this one commit) is
  applied and the dialog is asked again with the new screen. A change that
  touches the files (add or drop a path, re-stage) changes the index, so the
  selection is stale: stage it by the Step 4 rules, redo Step 5 against the
  new `git diff --cached`, then ask the dialog again with the new screen.
- **"Stop"** → nothing is committed; the index stays as it is.

{{shared.trailer-preferences}}

{{shared.project-trailers}}
- Not a dct project (no row): nothing can be stored — `Co-Authored-By` by
  default, never a session link.

{{host.identity}}

"Change" can drop or add a trailer for this one commit; the stored preference
changes only through `dct project trailers`.

```bash
git commit -m "$(cat <<'EOF'
<type>(<scope>): <description> (v<current_version>)

Optional body paragraph explaining WHY (not what).

Changelog: 12, 15
Co-Authored-By: {{host.coauthor}}
EOF
)"
```

- No `git add` here and no `git commit -a` / `git commit <paths>` — any of
  them would change the content after the trailer was chosen.
- `type` ∈ {feat, fix, refactor, chore, docs, test, perf, style, revert};
  `scope` = component (`core`, `cli`, `server`, …);
  `description` = imperative, lowercase, no trailing period, ≤ 72 chars.
- `(v<version>)` suffix — OMIT if `current_version` is null or this IS the release commit.
- Release commits use the literal `release: vX.Y.Z` format instead, and carry
  NO `Changelog:` trailer.
- **Reverts** keep git's standard message so the release workflow
  sees the revert: `git revert --no-commit <sha>` stages it (Step 4), then
  the subject is exactly `Revert "<original subject>"` and the body holds the
  column-0 line `This reverts commit <full sha>.` (git's own wording; no
  conventional type, no version suffix). The entries the reverted commit
  proved lose that proof — never cite them in the revert's trailer.
- The `Changelog:` line is the Step 5 selection; omit it when nothing was selected.

### Step 7: Hook-reject recovery

If a hook rejects the commit:
1. Read the error — it says exactly what's missing.
2. Fix the underlying issue (usually: add a changelog entry via `{{host.skill-prefix}}clog`).
3. Stage the files of the fix explicitly (Step 4 rules).
4. ANY change to the index — re-staging, a new file — makes the selection
   stale: redo Step 5 against the new `git diff --cached` (a new `{{host.skill-prefix}}clog`
   entry is now a candidate).
5. Create a **NEW** commit (Step 6) — never `--amend` (the rejected commit never happened).
6. Never bypass with `--no-verify`, `--no-gpg-sign`, or similar.

### Step 8: Verify (ONE command)

```bash
git log --oneline -3 && git status
```

Report: `✓ Committed abc1234 — feat(core): add checkpoint CRUD (v0.1.0) · Changelog: 12, 15`
(or `· no Changelog trailer`).

## Rules (hard)

{{shared.language}}
{{shared.consent}}
- NEVER commit without the owner's "Commit" on the Step 6 screen (files,
  message, entries); "Stop" commits nothing.
- NEVER select the `Changelog:` trailer before the staging is final, and NEVER
  stage anything after selecting it (Step 4 → Step 5 → Step 6).
- NEVER replace a deliberate partial staging with the whole file.
- NEVER stage `.env`, any other secret-like path (`secret_like`), binaries, or
  anything matching the blacklist; a staged secret-like path stops the commit
  with its quoted `unstage` command, and the index stays as the user left it.
- NEVER use `git add -A`, `git add .`, or broad globs.
- NEVER use `--amend` unless the user explicitly asks (to edit a successful commit).
- NEVER use `--no-verify`. Hooks exist for reasons — if blocked, fix and re-commit.
- NEVER force-push to main/master branches.
- Trailers follow the project's stored preferences without a question (one
  question, once, while they are not answered yet); the project's own rules
  forbidding a trailer win — never a session link in dct's own repository.
- Release commits use literal `release: vX.Y.Z` format — no scope, no description,
  no `Changelog:` trailer.
- NEVER attach an `uncertain` candidate (null `branch`, `branch_source='server'`,
  detached HEAD) without asking and confirming it via `update_changelog`.
- Reverts keep git's standard `Revert "…"` / `This reverts commit <sha>.`
  message; examples of the trailer format in a body are quoted.
