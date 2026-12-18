# {{host.skill-prefix}}plan-status — Cross-plan Progress Dashboard

## Workflow

### Step 1: Resolve project

Auto-detect from CWD via `mcp__dct__list_projects()` + longest-prefix match.
If not registered, ask via {{host.question-method}}.

### Step 2: Fetch plans

`mcp__dct__list_plans(project=<slug>, status="active")` — returns `{cols, rows}`.

### Step 3: Enrich each plan with progress

For each plan row, call `mcp__dct__get_plan(plan_id=<integer primary key>)` to get the `progress`
sub-dict and sections needing review.

### Step 4: Render table

Count the rows returned in Step 2 and label the count “Active plans”.
Each row shows `id`, `kind`, `status` and `title` from `list_plans`. Use the
matching `get_plan` response to calculate progress and uncertainty.

- `progress`: `progress.done/progress.active` (rejected checkpoints excluded
  from the denominator). Show `—` when `progress.active` is zero.
- `uncertain`: count entries in `sections` with `needs_llm_review=true`.

Omit the last-scan time because neither response supplies it. `imported_at`
records the first import. `updated_at` also changes for other edits.

```
Active plans: 3

#   kind   status  progress  uncertain  title
12  plan   active  8/10      2          Packaging work
17  spec   active  3/3       0          Import format
23  adr    active  —         0          Storage decision
```

### Step 5: Optional drill-down

The table is the final text of the turn — a report with no decision attached,
so no dialog follows it: text written before a dialog can land in the
thinking block, which the user sees only as a one-line summary. End it with one line: "Name a plan to see its sections." When the
user names one: `mcp__dct__get_plan(plan_id=<integer primary key>)` full dump + structured section
tree.

## Rules

{{shared.language}}
- Read-only — never modify plans / sections / checkpoints from this skill.
- Respect `format="structured"` default — pretty-print only at the final
  rendering step, not in the MCP calls themselves.
- When Step 2 returns no rows, emit a one-liner (`"No active plans in <project>"`)
  and stop — do not suggest creating one unprompted.

{{shared.consent}}


{{shared.discovery}}
