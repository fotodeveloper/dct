# {{host.skill-prefix}}triage — Review findings through the ledger

The ledger is the single source of a triage: findings are recorded right
after the review is consolidated; uncertain findings are verified, a
counter-model answers every finding blind, one exchange round settles what it
can, and only then does the owner see a page. Every version of the page is
DERIVED from `export_triage` by `dct triage page`; proposals go in through
`suggest_findings`, the owner's answers through `decide_findings_from_text` /
`accept_suggestions`, and the closed page is derived from `close_triage`.
Nobody edits a page file or its data by hand.

## Tool discovery

{{shared.discovery}}

Discover only the deferred triage tools the selected mode needs.

A tool missing from the server means the server is older than this skill:
tell the user to restart or upgrade it; never imitate the tool by hand.

## Choose the mode

One mode per request, chosen from the user's words in any language:

| The user says | Mode |
|---|---|
| "record the findings", "open the triage" (after a consolidated review) | **open**, then **prepare**, then **page** |
| "build the page", "publish the triage page", "rebuild it" | **page** |
| "Codex filled in the proposals", "redeploy the triage", an agent's answer file | **prefill**, then **page** |
| the page's generated decision text pasted into the chat, "accept the proposals as final" | **close** |

A word the user merely quotes or mentions is not a command. When the cycle
is unclear (several open cycles fit), ask which one — one option per cycle
code.

**Addressing.** Every MCP triage write takes the cycle as `cycle_id` (the
global id from `open_triage`) OR `cycle` (its code) plus an explicit
`project` — a code needs the project, it is never read as an id, and the MCP
tools never auto-detect it from the working directory. The CLI resolves a
`<code>` from the working directory unless `--project` is given; `--cycle-id
N` needs no project.

**Inspect first (resume rule).** Every mode starts by reading the cycle:
`export_triage(cycle=<code>, project=<slug>)` (or `cycle_id`; the CLI twin
`dct triage export <code> --project <slug>` prints the same JSON). What it
shows decides what is still to do — a mode never repeats a write that
already succeeded:

- No such cycle → only **open** may create it.
- An open cycle without cards (a record that failed) → reuse it: record the
  findings into it; never open a second cycle for the same review.
- An open cycle WITH cards → never record them again (a re-recorded card is a
  NEW finding, a duplicate). Its `verified`, `proposals`, `dependencies` and
  annotations show how far **prepare** got.
- A closed cycle (`closed` is not null) → never decide, accept or close it
  again. Resume unfinished page, publication and closure-note steps only
  within the original authorization. For promotion (close step 6), read the
  findings again and consider only those with no `item_id`. Resume only the
  exact set covered by the owner's approval. If that scope is unclear, ask
  again with the remaining candidates before creating any items. Respect a
  previous refusal. If publication is still pending, report "ledger closed; publication pending".
- A refusal naming findings with a proposal written by an older dct client →
  those proposals are submitted again with the current client (**prefill**,
  from the agent's file); nothing else lifts the refusal.

**Files, not re-emitted cards.** Findings, proposals, verifications,
dependencies and annotations that exist as a file (an agent's output, the
consolidated array) are recorded from the file with the CLI twin (`dct
triage record` / `suggest` / `verify` / `deps` / `annotate … --from-file`) —
the same core function, validation and atomicity — never transcribed card by
card into a tool call. Only when the host refuses the CLI call does the MCP
tool take the file's content. An invalid entry, invalid JSON or a duplicate
key writes nothing: report the error verbatim and fix the file.

## Mode: open

The coordinator has consolidated the reviews (rubric §3: findings merged by
fingerprint, class derived) and every review of the diff has finished — the
review → triage → fix gate below. **One finding = one position:** findings
are never grouped into themes, packages or joint positions for the owner;
only duplicates (the same fingerprint) are merged. Several findings fixed at
one site stay separate cards, each marked "same fix as K-n" in **prepare**.

1. `mcp__dct__open_triage(code, topic, created_by, project, scope,
   base_commit, language)` — `code` a short handle (e.g. `rev-877-r2`), unique among
   the project's live cycles; `topic` a short name of what was reviewed, a
   few words (e.g. "release flow, round 2") — it becomes the page title and
   the first line of the decision text, so the detail never goes there;
   `scope` holds the detail (item, diff range, files);
   `created_by=<known_actor_identity>` follows the shared known-component
   rule below (true client sufficient; no guessed project or UTC time) and
   becomes the cycle's coordinator voice; `base_commit` the cycle's fixed
   base commit; `language` the page language of the cycle (omit it to take
   `[triage] language` of `dct.toml`, else `en`) — fixed for the cycle's
   page, rebuilds and accepted-proposal prefix. REMEMBER the returned
   `cycle_id`.
2. **Purpose and use check** before recording (the class is a recommendation
   and the rubric's threat model is an input to it, not a constant): for every
   card say in its context who supplies the trigger input and whether the
   surface lies within the tool's purpose and trust model — an internal tool
   whose inputs the owner's own process writes, or a surface reached only
   through an artefact the owner authors (a private template), is not
   attacker-controlled. A card reachable only outside that model keeps its
   S but gets O ≤ 1, is not `security`, and gets a class override
   (`cls` backlog or note, `clsWhy` naming the model) instead of fix; its
   context keeps the reviewer's original O and type and the reason for the
   change (rubric §3: a changed field keeps its source value visible). A card
   whose invariant was already fixed in this item and that only adds a new
   trigger of an approximation which cannot be completed case by case (a
   hand-written lexer, parser or sanitizer) is recorded as `cls` decide with
   `clsWhy` "class recurrence: structural change or backlog" — never another
   fix round; the summary says so.
3. Record the whole array in ONE write (atomic: one invalid finding =
   nothing written). Each finding carries `src` — the reviewer(s) as free
   display text (`codex`, `panel:security + codex`) — AND `reviewers`, the
   list of canonical reviewer tokens (lowercase, `^[a-z0-9][a-z0-9:._-]*$`,
   no duplicates, e.g. `["codex", "panel:security"]`). The coordinator knows
   who reported what: always pass `reviewers`; never derive them by guessing
   from `src`. The consolidated array is a file: `dct triage record <code>
   --project <slug> --from-file <file> --json`. Only when the host refuses
   the CLI call: `mcp__dct__record_findings(findings=<the file's array>,
   cycle_id=<id>)`.
4. The ack's `recorded[]` (with `--json`, the list the CLI prints) lists
   `{seq, finding_id, first_seen_id}`: every
   finding with a non-null `first_seen_id` is a RECURRING fingerprint —
   name it in the summary (K-n and the finding it recurs from). K-n numbers
   start at K-1 in every cycle; the page marks a recurring card with the
   earlier round's K-n and decision (the export's `prev`).
5. Continue with **prepare** in the same turn.

## Mode: prepare

Before the page reaches the owner, in this order: verification, the
counter-model, one exchange round, dependencies and markers. Each step
records into the ledger; none of them decides anything.

### 1. Verification of uncertain findings

Every finding of class verify, every one whose facts the reviewers dispute,
and every one a voice proposes to verify is checked BEFORE any proposal
counts — read-only: a time-boxed failing test kept outside the tree (the
session scratchpad), or a complete argument from the code. No production code
changes; this is the one step that needs no owner decision. Record each
result:

`mcp__dct__verify_finding(finding="K-<n>", result=<reproduced |
not_reproduced | confirmed_by_reading | refuted>, text=<what was checked and
found>, verified_by=<known_actor_identity>, evidence=<the test path or
file:line>, changes=<{S, O, E} that move>, reason=<why they move>,
cycle_id=<id>)` — or from a file `{finding, result, text, evidence, changes,
reason}`: `dct triage verify <code> --project <slug> --from-file <file> --by
<who>`. A changed field needs its `reason`; the export keeps the reviewer's
original value visible (`orig`). The ack names `changed`, the new
`class_rec`, `override_kept` (the derived class moved under a class override:
re-check the override) and `decided_before` (a decision the owner already
recorded is kept: tell him, so he re-decides if the result matters).

A verification makes every current proposal on that finding stale, the
coordinator's included: a stale proposal is no position. **When a voice
proposes verify**, verify the finding, record the result, then ask every
voice again on that finding with the result in hand — its earlier proposals
no longer count. A verify proposed again on a finding that already carries a
result starts a new verification only when its note names a new premise or a
condition the recorded verification did not check; a verify sustained on the
same evidence is that voice's position and goes to the page as one — no new
verification and no new round of questions.

### 2. The counter-model

A model of ANOTHER family than the author of the cards (cards consolidated by
a Claude model → a Codex or other non-Claude model, and the reverse) answers
every card in a FRESH session, checking each against the code. Its input is
the BLIND export — `dct triage export <code> --project <slug> --blind`
written to a file, or the `cards-blind.json` every page build writes beside
the page — with the checkout; never `cards.json` and never the page: they
carry the recommendation, the class, the option rationale and the other
voices. It answers every card as `{"K-n": {dec, opt, note}}` — `dec` one of
fix / verify / backlog / reject / note / discuss, `opt` one of that card's
option keys, `note` its argument from the code — and its answers are
recorded with **prefill** steps 1 and 2 only, under its own label (e.g.
"Codex (gpt-5.5)": the model only when known); then continue here with step
3. The page is built and published once, after step 4 — never in the middle
of the preparation. Every counter participant is a voice: a finding is
agreed only when every voice holds the same current position on it.

Without a counter-model the page shows no lanes and nothing counts as agreed;
say so in the summary. A participant that will not answer (a failed run, the
wrong model) is withdrawn with its reason, never left as a silent voice that
keeps every finding incomplete: `mcp__dct__withdraw_participant(by=<its
label>, reason=<why>, cycle_id=<id>)` or `dct triage withdraw <code>
--project <slug> --by <label> --reason "<why>"`. Its rows stay as history and
its label cannot come back: a new run is a new label.

### 3. One exchange round

Where the positions on a finding differ (the export's card `positions` has
more than one entry), each side gets the other side's argument ONCE: the
counter-model in a fresh read of that finding with the other position and its
note; the coordinator reading the counter's note against the code. A side
gives way only by naming the evidence that convinced it:

- the counter-model re-submits under its own label through **prefill** steps
  1 and 2 when revising a proposal or confirming a stale one;
- the coordinator revises its own position (its default is the baseline the
  class gives) with `mcp__dct__suggest_findings(by=<the cycle's created_by>,
  role="coordinator", suggestions=<{"K-n": {dec, opt, note, reason}}>,
  cycle_id=<id>)` or `dct triage suggest <code> --project <slug> --from-file
  <file> --by <the coordinator label> --role coordinator`.

A position is the pair (`dec`, `opt`). Compare the coordinator’s first
proposal against the card’s `baseline`, and later proposals against that
voice’s previous position. A counter’s first proposal has no prior position.
Put card-specific evidence in `note`. Supply `reason` only for a change of
decision or variant, naming the evidence that changed the choice. Omit
`reason` when both `dec` and `opt` stay the same, including when clarifying
a note or confirming after verification. Never fill it with a generic
statement that the code was checked. If nothing changed and the proposal
is current, leave it in place.

Then record what remains with the coordinator's annotations:
`mcp__dct__annotate_findings(annotations=<{"K-n": {difference, exchange}}>,
by=<known_actor_identity>, cycle_id=<id>)` or `dct triage annotate <code>
--project <slug> --from-file <file> --by <who>` — `difference` one sentence
on what still separates the positions, `exchange` the outcome of the round
when no single revision reason says it (texts in the cycle's language; `""`
clears a key). There is no second round: a difference that remains goes to
the owner as a dispute. A requirement choice (a spec-gap, two requirements in
conflict, class decide) always goes to the owner, even when every voice
agrees on it.

### 4. Dependencies, markers, the spot check

- **Dependencies.** Where choosing a variant of one finding makes another
  unnecessary (`moot`) or changes its sensible variant (`info`), record the
  pair: `mcp__dct__set_dependencies(dependencies=<[{first, opt, then:
  ["K-n"…], effect, why, text}]>, recorded_by=<known_actor_identity>,
  cycle_id=<id>)` or `dct triage deps <code> --project <slug> --from-file
  <file> --by <who>` — `why` is shown on the dependent before the choice,
  `text` once it is triggered. A FULL REPLACE: pass the whole set every time
  (`[]` clears it); a loop of moot pairs is refused. The page orders and
  applies them; report `auto_reverted`.
- **Same-fix marker.** Findings fixed at one site each get `same_fix` ("same
  fix as K-n", in the cycle's language) through `annotate_findings` — a
  marker on each card, never a joint decision.
- **Spot check.** Exactly one agreed finding (`agreed` in the export) gets
  `spot: true` through `annotate_findings`, preferably the agreed fix with the
  most at stake: agreement between models depends on how the question was
  put, so the page shows that one expanded. Moving it clears the other in
  the same call (`spot: false`).

Continue with **page**.

## Mode: page

1. The output path: when the project has `.context/artifacts/`, use
   `.context/artifacts/triage-<safe code>/<safe code>.html`; otherwise the
   session scratchpad, `<scratchpad>/triage-<safe code>/<safe code>.html`.
   `<safe code>` is the cycle code with every character outside
   `[A-Za-z0-9._-]` replaced by `-`. Create the directory first (`mkdir -p`)
   — the CLI refuses a missing parent directory. One page per directory: the
   build keeps its companion files (`cards.json`, `cards-blind.json`,
   `plain.json`) beside it.
2. Build from the ledger:
   `dct triage page <code> --project <slug> --out <path>` (dct builds from
   the template it ships, in the cycle's language, unless `--template
   <path>` or `[triage] template` in `dct.toml` names another; a template
   that is refused names what it lacks — pass it on to the user). The CLI is
   read-only on the database and prints `<out>: <n> cards, closed=<yes|no>,
   digest=<hex>` — the digest of the very export the page holds, the one its
   decision text and an acceptance are checked against. It also writes
   `cards.json` beside the page — the export the page was built from, the
   bytes `dct triage export` prints — and prints `<dir>/cards.json: cards
   export, <n> cards`; and `cards-blind.json`, the bytes `dct triage export
   --blind` prints, the counter-model's input, printing `<dir>/cards-blind.json:
   blind export, <n> cards`. `cards.json` holds the cards, their options,
   positions and decisions as recorded — the coordinator's check before
   publishing (step 2c), never an agent's input: every proposer reads
   `cards-blind.json` (**prefill**), never `cards.json` and never the HTML.
   A rebuild of THE SAME cycle onto its own path adds `--force`; never
   `--force` onto any other path — the published or closed page of another
   cycle is never overwritten.
2a. **The plain-language layer** (section below), when the template reads
   it: write the cycle's plain file and add `--plain <the cycle's plain
   file>` to the build — it validates the file against the cycle's cards,
   copies it as `plain.json` beside the page and prints one more line
   `<dir>/plain.json: plain layer, <n> cards` — then publish the two
   together.
2b. **Record the digest** the build printed (`digest=<hex>`) with the page
   you publish: it identifies what the owner sees. Name it in the report.
   Every later write to the cycle — a card, a verification, a proposal, a
   dependency, an annotation — changes it: rebuild and republish before the
   owner answers, and only the digest of the page actually published counts.
   Decisions are outside it.
2c. Before publishing an open page, read the `cards.json` the build wrote:
   publish only when its `closed` is null and its `digest` equals the printed
   one. Name every finding whose `lane` is `incomplete` (a voice has no
   current position on it): it has no bulk action and the owner decides it
   by hand.
{{host.triage-publish}}

7. **The chat summary** carries the status, the link and the digest, then:
   the count per lane (the `lane` values of `cards.json`; per class
   (`mcp__dct__list_findings(project=<slug>, cycle_id=<id>, limit=0)`, column
   `class`) while the cycle has no counter voice, said so); one line per
   dispute (K-n, the positions and the remaining difference); one line per
   requirement choice; the spot-check position; the recurring fingerprints;
   the verifications that moved a field. Never a second set of cards.

## The plain-language layer

A page template may carry a plain-language layer: the page fetches a file
`plain.json` published beside it and shows, per card, the same finding in
plain words, with a toggle between the plain and the full text. When the
template reads it (its header comment describes the slot), every publish of
the page (open, prefill, closed) carries it:

- **Shape:** `{by, date, cards: {"K-n": {title, problem | was + fix, opts:
  {a: …}, codex, amends}}}` — `by` who wrote the texts
  (`<known_actor_identity>`), `date` the day; per card `title`, then
  `problem` for a card the owner decides, or `was` + `fix` for a card whose
  fix is already applied; `opts` the variants in short, keyed by the card's
  own option letters; `codex` one line summarising each agent proposal;
  `amends` the closed decision a choice would change. Every field is
  optional; a card the file does not name keeps its full text.
- **Content:** two to four plain sentences per card in the language of the
  conversation; numbers, step names and values kept; rubric vocabulary
  (field scores, class names) and decision ids left out.
- **Keys:** only the K-n of this cycle's cards, in `opts` only that card's
  own option letters, only the fields above. `--plain` refuses anything else
  (naming it) and then writes nothing, the page included — fix the file,
  never the page.
- **Place:** the file lives with the cycle's records, e.g.
  `.context/review-<item>/plain-<safe code>.json` (without `.context/`, the
  page's directory). Every build of the page passes it with `--plain`, which
  copies it as `plain.json` into the page's directory, beside the page; a
  `plain.json` already there is replaced only with `--force`, like the page.
  **page** writes the file; **prefill** updates its `codex` lines; **close**
  keeps it, refreshed where a decision changed what a text says.
- **A reading aid, never a decision.** The layer changes no card, no state,
  no proposal and no generated decision text; the ledger stays the source,
  and the page's digest does not depend on it (a rebuild leaves it
  unchanged). A changed text means an edited JSON file and a republish; the
  page file is still never hand-edited.
- A template without the slot ignores the file: skip the layer, nothing else
  changes.

## Mode: prefill

An agent (the counter-model, a consultant) proposed answers for an OPEN
cycle. Every proposer is a voice counted in agreement, so its input is the
blind export — the `cards-blind.json` beside the page, the bytes `dct triage
export --blind` prints — never the `cards.json` beside the page and never the
page's HTML: both carry the recommendation, the class, the option rationale
and the other voices. Proposals an agent built from `cards.json` or the page
are never recorded: give it the blind export and ask again. When such an
agent already recorded them itself, withdraw its label (**prepare** step 2)
with a reason naming the non-blind input; its new run on the blind export is
a new label.

1. Read its proposals: a file it left or its answer in the chat, the map
   `{"K-n": {dec, opt, note, reason}}` keyed by the cards it answers. An
   agent that edited a page file instead: take its proposals from what it
   wrote and NEVER publish the edited file — the page is rebuilt from the
   ledger below.
{{host.proposal-transport}}
2. Record them under the proposer's label, never under the transporter's:
   `dct triage suggest <code> --project <slug> --from-file <file> --by
   <proposer>` (role counter). The file holds exactly that map, never the
   whole `{by, date, answers}` envelope an older agent may write (the
   command refuses it) — record its `answers` object alone, written to a
   file of its own (e.g. with `jq .answers`).
   Only when the host refuses the CLI call:
   `mcp__dct__suggest_findings(by=<proposer>, suggestions=<the map>,
   cycle_id=<id>)`. Each label is one voice with its own revisions: another
   label never overwrites it, the same label re-submitting replaces its own
   current position. Follow the position rule in **One exchange round**:
   `note` explains the choice, `reason` explains a changed decision or
   variant. Omit `reason` on a first counter proposal and note-only edits.
   An identical current resubmission comes back in `unchanged`. Refused: a counter under the
   coordinator's label, a withdrawn label. Proposals never touch a decision.
3. Called from **prepare** (the counter-model's answers, a re-submission of
   the exchange round), prefill ends here: return to the prepare step that
   called it; the page is published once, when the preparation ends.
   Otherwise a proposal of verify (on a finding that already carries a
   result, only one naming a new premise or a condition not yet checked —
   **prepare** step 1), or a position that differs from another voice's, is
   not finished here: run **prepare** steps 1 and 3 on those findings (a
   finding whose exchange round already ran gets no second one), then
   build and republish the page (**page**) — same path, `--force`, plus
   `--plain` with its `codex` lines updated when the page carries the
   plain-language layer above — to the same URL, with its `plain.json`, and a
   description saying, in the language of the conversation, that the page is
   open and carries proposals, not decisions ("Open — proposals by <by>, not
   decisions"). Record the new `digest=<hex>`.
4. Report the link, the digest, how many cards each voice answered, every
   finding still `incomplete`, every dispute, and that the owner's answers
   still come back as the page's generated text pasted into the chat (or his
   explicit acceptance of the agreed positions).

## Mode: close

**The channel.** The owner's decision text arrives as an ordinary chat
message — never through a dialog's free-text field, which joins its lines
(the parser then refuses it as text that lost its line breaks). A
{{host.question}} that asks how to close names that channel in the option
for his own answers: "paste the page's decision text as a normal chat
message".

1. **The owner pasted the decision text** →
   `mcp__dct__decide_findings_from_text(text=<the pasted text, verbatim>,
   decided_by="owner", decision_source="chat <YYYY-MM-DD>", cycle_id=<id>)`.
   The text is parsed before anything is written; a parse error (it names
   the line number and the key) writes nothing — report it verbatim and ask
   the owner for the corrected line or a fresh paste; never repair his text
   yourself. The page writes a version 2 text: its page line `Page: v2
   <digest>` binds it to the page it came from, and it is refused when the
   cycle changed since that page was built — rebuild, republish, record the
   new digest and ask him to paste again from the new page (his draft stays
   in his browser). A second partial paste from the same page stays valid.
   A line marked `[accepted]` takes one of the finding's positions; a line
   marked `[auto K-a (k)]` is an automatic note from a dependency, never
   applied over an answer he gave by hand (listed in `auto_skipped`).
   A card the page left without a decision ("— (no decision)", "— (brak
   decyzji)") and with no note is NOT addressed: it keeps its stored state
   and comes back in the ack's `skipped` — report the skipped lines on their
   own: a skipped card may hold a decision recorded earlier, so `skipped` is
   not the list of cards still to answer (step 3). A starting-point line
   ("Starting point:", "Punkt wyjścia:") in the text is stored with the
   decisions as their text origin: it shows the form was seeded from
   proposals, not who wrote each note. Report `auto_reverted` (an automatic
   note his decision ended).
2. **The owner accepts the agreed positions as final** — only on his explicit
   words; nothing is ever accepted without the owner's explicit act →
   `mcp__dct__accept_suggestions(decided_by="owner",
   decision_source="chat <YYYY-MM-DD>", expected_digest=<the digest
   recorded for the published page he saw>, expected_by=<the counter label
   that page showed, only when it showed exactly one>, cycle_id=<id>)`. The
   digest is the one recorded at **page** (the `digest=` line of the build
   that was published, or the `digest` of the `cards.json` beside that
   local file exactly as published in this session) — NEVER a fresh one from
   `export_triage` or a new
   build, and never a read of the page's current URL as the only proof:
   both can carry positions he has not seen. No recorded digest → do not
   accept: rebuild, republish and let him look again. Omit `expected_by`
   when the page showed several counter voices. It accepts ONLY the agreed
   findings (every voice holds the same current position) and lists every
   other finding once: `incomplete` (a voice has no current position) or
   `not_agreed` (several positions) — those need his own text. It refuses
   when the digest differs (rebuild, republish, record the new digest and
   let him look again), when nothing is agreed, and when an agreed finding
   already carries a decision (`already_decided`); `overwrite=true` only
   when the owner said that the accepted positions replace earlier
   decisions. Each accepted note is prefixed with the voices that held the
   position, so a consultant's proposal is never presented as the owner's
   words. When he accepts AND changes some cards, accept first, then decide
   his text: his text wins.
   CLI twins, for a host without the MCP tools (CLI texts are English; the
   parser reads the page's own labels): `dct triage decide <code> --project
   <slug> --from-text <file> --decided-by owner --source "chat <YYYY-MM-DD>"`
   (`--from-text -` reads stdin), `dct triage accept <code> --project <slug>
   --decided-by owner --source "chat <YYYY-MM-DD>" --expected-digest <the
   recorded digest> --expected-by <label>` (drop `--expected-by` with
   several counter voices), and for step 4 `dct triage close <code>
   --project <slug> --source "chat <YYYY-MM-DD>" --note "<paragraph>"`
   (`--note` repeatable).
3. **Partial answers.** Only the addressed cards change; the ack's
   `undecided` is the real state after the write. While it is not empty, do
   not close on your own: ask again only for the K-n in `undecided` — never
   for a skipped card that already holds a decision — name the skipped lines
   separately, and say that the next paste continues. The decisions live in
   the ledger: a page built before they were recorded does not show them; a
   rebuilt page marks each card decided in the ledger with its recorded
   position. Close with findings still undecided only when the owner says to
   close now: the close records each of them as left open, never as his
   answer.
4. **Close.** When the cycle has at least one live card (the export's
   `cards` is not empty), close only after a real owner step in this mode —
   his pasted text recorded or his acceptance recorded; never close on an
   agent's proposals alone, and never close such a cycle when no owner answer
   reached it (the close refuses it). A cycle with no live card needs no
   answer to close. A `discuss` decision counts as decided for the
   ledger, but the card stays open in substance: the report names it as
   still to be discussed. A closed triage records decisions; it does not
   mean any fix is done.
   `mcp__dct__close_triage(source="chat <YYYY-MM-DD>", notes=[…],
   cycle_id=<id>)` — the notes say what was executed, what the answers do
   NOT approve (a commit, a push, a release) and, after an acceptance, the
   owner's words of acceptance quoted verbatim plus one sentence that the
   per-card notes are the accepted proposal text, not his words. Every
   finding still undecided is recorded as `discuss` with basis `left_open`
   and listed in the ack's `left_open`. In the closed record,
   `closed.answers[K-n].origin` is present only when the decision came from
   a prefilled paste (later decisions without that origin reset it); `basis`
   when it is known; `accepted` (the voices whose position he accepted) or
   `auto` (the sources of an automatic note).
5. Rebuild onto the same path with `--force` (plus `--plain` when the page
   carries the plain-language layer above) and republish to the same URL,
   with its `plain.json`, and a description starting with the word "Closed" and the date, in the
   language of the conversation ("Closed <YYYY-MM-DD>" in English,
   "Zamknięty <YYYY-MM-DD>" in Polish).
6. **Findings → dct.** `mcp__dct__list_findings(project=<slug>,
   cycle_id=<the closing cycle's id>, decision="backlog", limit=0)`, and the
   same call for `fix` and for `verify` — only THIS cycle's findings (never
   the project's whole backlog: earlier cycles were handled at their own
   close), and of those only the ones whose `item_id` is still empty (an
   already linked one is skipped). When any are left, ONE optional
   {{host.question}} covers them all: "Create dct items for the findings of
   <code>?" with the options:
   - "Promote to dct" (recommended) — its preview: the screen, one line per
     backlog finding (`K-n · title`, under 60 characters); left out when no
     backlog finding is left;
   - "Promote fix/verify too" — its preview: the same lines plus one per fix /
     verify finding, marked `fix`, `verify` or `verify, not reproduced`; left
     out when there is none;
   - "Not now" — no item is created.

   On a yes, one call per finding the chosen preview listed:
   `mcp__dct__promote_finding_to_item(finding_id=<id>, project=<slug>)`. The
   one exception is a `verify` finding whose latest recorded verification
   (the export's `verified`) is `not_reproduced`:
   `mcp__dct__promote_finding_to_item(finding_id=<id>, project=<slug>,
   unconfirmed=true, checked_conditions=<what that verification checked>,
   reopen_condition=<when to reopen, per the rubric>)` — it tags the item
   `unreproduced`. Never pass `unconfirmed` for a `fix` or `backlog` finding,
   nor for a check that was not run. Neither deciding nor closing creates an
   item by itself; note and reject never create one.
7. **Closure note.** When the review belongs to a tracked item (the item the
   reviewed work was done for), `mcp__dct__add_note(item_id, note="Triage
   <code> closed <YYYY-MM-DD>: <n> fix, <n> verify, <n> backlog, <n> reject,
   <n> note, <n> discuss (<n> left open) — <page url>")`. No item known → say
   so; never pick one by guess.
8. **Report**: the link; which decisions approve fixes (each fix / verify K-n
   with its variant); for every open fix / verify finding one explicit
   follow-up sentence — who does what next (the fix to implement, or the
   check to run and its reopen condition per the rubric), with its item when
   step 6 promoted it, since closing the triage finished none of them; every
   `discuss` card as still open, the left-open ones named as unanswered; the
   skipped cards, if any; the items promoted; and, in plain words, that
   commit, push and release are NOT approved by these answers.

## Rules

{{shared.language}}
{{shared.consent}}
- **Consent.** Decisions come only from the owner's own text. An agent's
  proposals never become decisions without the owner's acceptance.
  Agreement between voices is a reading aid, never consent: nothing turns
  proposals into decisions without his explicit act. Note and reject never
  create items. `decided_by` / `decision_source` are an audit record, never
  filled for a decision the owner did not make.
- **The review → triage → fix gate.** A review stays read-only; the findings
  are recorded only after every parallel review of the diff has finished; no
  fix starts before the owner's answers approve it — and those answers never
  approve a commit, a push or a release. The read-only verification of
  **prepare** is the only step that needs no owner decision.
- **One finding = one position.** Never group findings into a joint
  position; merge duplicates by fingerprint only; a shared fix site is a
  marker.
- **The page is derived, never edited.** Every page version comes from
  `export_triage` through `dct triage page`; never rebuild a page from
  anything else, never hand-edit its data, never publish a file another
  agent edited. A published or closed page file is overwritten only by a
  rebuild of its own cycle from the ledger (`--force` onto its own path).
- **Resume, never repeat.** Inspect the cycle first (above). A failed step is
  retried from the ledger's state: a closed cycle is never decided or closed
  again, and an open cycle with cards is never recorded again.
- Errors from a triage tool are reported verbatim; nothing is retried blindly
  and nothing is "fixed" around a refusal.


{{shared.identity}}
