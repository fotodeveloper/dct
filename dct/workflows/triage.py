"""Triage findings ledger (#909) — one implementation for MCP, CLI and skills.

A triage cycle (`triage_cycles`, one review round of a project) owns findings
(`findings`); a finding owns its fix options (`finding_options`). A finding
carries the rubric v2 fields (stored under full names, accepted and exported
under the page's short keys too), the class derived by rubric.classify()
plus an optional coordinator override with its reason, the owner's decision
with the comment VERBATIM and its basis, an optional promotion to an item
and the recurrence link by normalised fingerprint (first_seen_id,
project-wide). Triage lanes (contract 2026-12-09): a cycle's voices are its
participants (`triage_participants`); their positions are proposal
revisions (`finding_proposals` — never decisions); a finding also owns its
verifications (`finding_verifications`) and the cycle its dependencies
(`finding_dependencies`). Everything derived from them (voices, positions,
lanes, the digest) is computed by dct.workflows.triage_derive over one
read of the cycle (cycle_snapshot).

Contracts:
- Core shape: `engine` first, dicts out, EVERY write one transaction — a
  batch with one invalid entry writes nothing.
- Open-cycle contract: every writer of a cycle's findings, proposals,
  participants, verifications, dependencies and annotations requires an open
  cycle and close_triage closes it; all take db.lock_cycle_row, so a write
  lands before the close reads the cycle or is refused after it — never
  written into a closed cycle. Two writers reach a closed cycle on purpose,
  under the same lock: promote_finding_to_item (findings.item_id, cycle →
  finding lock) and the bootstrap's takeover of version 1 proposals
  (db._import_cycle_suggestions: participants and proposal rows).
- Explicit row locks (db.lock_row: FOR NO KEY UPDATE on PostgreSQL, the
  whole database on SQLite), per operation, in the order taken; every
  operation follows the one order project row → cycle row → finding row →
  item row, skipping the rows it does not lock:
    record_findings          project → cycle
    decide_findings          cycle → item of each promoted finding decided
                             reject / note (_refuse_open_promotion); also
                             decide_findings_from_text and
                             accept_suggestions (one shared step,
                             _decide_locked)
    suggest_findings         cycle
    withdraw_participant     cycle
    verify_finding           cycle → finding
    set_dependencies         cycle
    annotate_findings        cycle
    close_triage             cycle (its left-open findings through
                             _decide_locked: a discuss locks no item)
    update_triage            cycle
    promote_finding_to_item  cycle → finding (the cycle id is read first,
                             unlocked, to find which cycle to lock)
  Only record_findings locks the project row (first_seen and the seq
  allocation are project-wide). Implicit FK locks: an INSERT of a finding,
  an option or an item takes FOR KEY SHARE on the rows it references (the
  cycle, first_seen's finding, the project); FOR NO KEY UPDATE does not
  conflict with KEY SHARE (K-21), so a promotion inserting an item of a
  project whose row a recorder holds, or a recorder linking first_seen to a
  finding a promotion holds, waits for neither lock. Every check reads the
  state AFTER its locks, in the transaction that writes.
- Cycle addressing (K-13): every function taking a cycle accepts its id (an
  int, global) or its code (a str, always together with the project) —
  resolve_cycle is the one resolver; a numeric string is a code, never
  re-read as an id.
- Widths: every VARCHAR value goes through ensure_fits (refused, never
  truncated); value domains (rubric enums, decisions, classes) are checked
  here, not by CHECK constraints.
- Export: export_triage's version 2 dict (contract §5) is the page's data;
  a card keeps the page's field names, every addition is an optional key
  present only when set, and an exported card records back unchanged. The
  page itself is built from the export only, by
  dct.workflows.triage_page.build_triage_page. An open cycle holding a
  proposal written by a client older than the participant model is refused
  (refuse_legacy_writes, §9).
- Reviewer identity (#930 §2a): `src` stays the free-text display value;
  the canonical reviewer tokens of a finding live in finding_reviewers and
  are never guessed from `src`. reviewer_precision counts per token.
- Owner decisions arrive as a dict (decide_findings, basis 'own'), as the
  page's pasted decision text (decide_findings_from_text —
  parse_decision_batch is the one parser of it, every language of the
  string table (#991): skipped no-decision cards, K-31, the prefill line
  stored in decision_text_origin, K-40, and in a version 2 text the page
  line binding it to the triage digest with the accepted and automatic
  annotations, triage lanes §6.1) or as the owner's bulk acceptance of the
  agreed positions (accept_suggestions, bound to the digest of the export
  the owner saw, §6.2); close_triage records the findings left undecided
  as 'discuss' (basis 'left_open', §7). All of them validate and write
  through one connection-level step under the cycle lock (_decide_locked,
  which also writes the decision basis), and change only the findings they
  address — except that an automatic note a write ends on another finding
  returns that finding to undecided, listed as auto_reverted
  (_end_auto_notes).
- JSON: every returned value is JSON-serialisable (datetimes as ISO strings);
  page_constants_json is the one serializer of those values into a page.
"""

from __future__ import annotations

import json
import re
import unicodedata
from collections.abc import Mapping
from datetime import UTC, datetime

import sqlalchemy as sa

from dct.core.items import TERMINAL_STATUSES, create_item_conn
from dct.core.limits import ensure_fits
from dct.core.projects import resolve_project_id
from dct.core.provenance import get_provenance
from dct.core.sprint import _json_safe, _parse_since_conn, _to_cols_rows
from dct.db import (
    PARTICIPANT_COORDINATOR,
    PARTICIPANT_COUNTER,
    UPGRADE_COMMAND,
    finding_dependencies,
    finding_options,
    finding_proposals,
    finding_reviewers,
    finding_verifications,
    findings,
    items,
    lock_cycle_row,
    lock_item_row,
    lock_row,
    project_transaction,
    projects,
    triage_cycles,
    triage_participants,
)
from dct.workflows import rubric, triage_derive, triage_strings

# ── input vocabulary ─────────────────────────────────────────────────────────

# record_findings: accepted key → canonical field. Each field has the short
# key of the reviewer output / template CARD and its full (column) name; one
# finding may use either spelling of a field, never both.
_FINDING_SPELLINGS: dict[str, tuple[str, ...]] = {
    "seq": ("seq",),
    "title": ("title",),
    "fingerprint": ("fp", "fingerprint"),
    "impact": ("S", "impact"),
    "reachability": ("O", "reachability"),
    "evidence": ("E", "evidence"),
    "fix_cost": ("K", "fix_cost"),
    "origin": ("origin",),
    "finding_type": ("type", "finding_type"),
    "area": ("area",),
    "source": ("src", "source"),
    "context": ("ctx", "context"),
    "flags": ("flags",),
    "class_override": ("cls", "class_override"),
    "class_reason": ("clsWhy", "class_reason"),
    "options": ("opts", "options"),
    "reviewers": ("reviewers",),
}
_OPTION_SPELLINGS: dict[str, tuple[str, ...]] = {
    "key": ("k", "key"),
    "text": ("t", "text"),
    "why": ("why",),
    "is_root": ("root", "is_root"),
    "is_recommended": ("rec", "is_recommended"),
}
_FLAG_SPELLINGS: dict[str, tuple[str, ...]] = {
    "conflict": ("conflict",),
    "violation": ("violation",),
    "dispute": ("dispute",),
    "open_design": ("openDesign", "open_design"),
}
_DECISION_SPELLINGS: dict[str, tuple[str, ...]] = {
    "dec": ("dec",),
    "opt": ("opt",),
    "note": ("note",),
}

_SEQ_KEY = re.compile(r"[Kk]-([0-9]+)")
# Stripped from the end of a normalised fingerprint, together with spaces,
# until nothing more goes (K-9).
_TRAILING_STRIP = ".,;:!?… "

# record_findings also takes the exported CARD shape (K-13): `id` ('K-<n>')
# for seq and the §4 flags at the top level instead of inside `flags`.
_CARD_FLAG_KEYS = ("conflict", "violation", "dispute", "openDesign")

# Value ranges of the integer columns (K-8), checked before any SQL: SQLite
# stores any int, PostgreSQL refuses with a raw driver error.
INT_MAX = 2_147_483_647  # INTEGER: seq and every id
RUBRIC_VERSION_MAX = 32_767  # SMALLINT: triage_cycles.rubric_version

# The promotion outcomes (K-2 / K-12): only these decisions become items;
# undecided, discuss, reject and note never do.
PROMOTABLE_DECISIONS = ("fix", "verify", "backlog")
# Decisions that keep a finding in the ledger only: refused while the
# finding's promoted item is still open (K-2).
LEDGER_ONLY_DECISIONS = ("reject", "note")

# list_findings brief view (spec #909 §3).
FINDING_COLS = [
    "id", "cycle_code", "seq", "S", "O", "E", "K", "origin", "type", "class",
    "decision", "decision_opt", "item_id", "first_seen_id", "source", "title",
]
HISTORY_COLS = ["id", "cycle_code", "opened_at", "seq", "decision", "decision_opt", "item_id",
                "basis"]
PRECISION_COLS = ["reviewer", "decision", "n"]
UNANSWERED_COLS = ["reviewer", "n"]

# #930 §2a: a canonical reviewer token (lowercased on write, then matched).
REVIEWER_TOKEN = re.compile(r"[a-z0-9][a-z0-9:._-]*")
# reviewer_precision's bucket of decided findings that carry no token — so
# nothing is silently dropped from the count. Not a valid token (parentheses).
UNATTRIBUTED = "(unattributed)"

# Triage lanes value domains (contract 2026-12-09 §2).
PARTICIPANT_ROLES = (PARTICIPANT_COORDINATOR, PARTICIPANT_COUNTER)
VERIFICATION_RESULTS = ("reproduced", "not_reproduced", "confirmed_by_reading", "refuted")
DEPENDENCY_EFFECTS = ("moot", "info")
DECISION_BASES = ("own", "accepted", "auto", "left_open")
# Bases that are not the owner's answer (§5, §7): close_triage needs one
# other answer, reviewer_precision counts them apart as `unanswered`.
UNANSWERED_BASES = ("auto", "left_open")
# decided_by of the findings close_triage records as left open (§7).
CLOSE_DECIDED_BY = "owner"

# Keys an export derives for a card (§3, `baseline` §2.2): an exported card
# records back unchanged, so record_findings drops them.
DERIVED_CARD_KEYS = ("prev", "baseline", "lane", "agreed", "positions", "orig", "verified",
                     "diff", "exchange", "same_fix", "spot", "decided_before")

# The decision columns of an undecided finding: a decision that returns to
# undecided (an automatic note that ends, §2.5 / §6.1) clears every one of
# them, the stamp and the basis included.
UNDECIDED_VALUES: dict = dict.fromkeys((
    "decision", "decision_opt", "decision_note", "decided_at", "decided_by",
    "decision_source", "decision_actor_type", "decision_actor_client",
    "decision_session_id", "decision_actor_source", "decision_text_origin",
    "decision_basis", "decision_basis_ref", "decision_basis_at",
))


def _now() -> datetime:
    return datetime.now(UTC)


# Characters that end or break an inline <script> or an HTML parse when a
# JSON constant is embedded in a page (K-1), and their JSON escapes.
_SCRIPT_UNSAFE = str.maketrans({
    "<": "\\u003c", ">": "\\u003e", "&": "\\u0026",
    "\u2028": "\\u2028", "\u2029": "\\u2029",
})


def page_constants_json(value, *, indent: int | None = 2) -> str:
    """`value` as JSON safe to embed in an inline HTML <script> (K-1) — the
    one serializer of the triage page's data block for the CLI and any page
    generator.

    Non-ASCII stays readable (ensure_ascii=False); `<`, `>`, `&`, U+2028 and
    U+2029 are written as \\uXXXX escapes, so no text (a finding quoting
    `</script>` or `<!--`) can close the script or open markup, and the
    result is valid JSON and JavaScript alike: json.loads gives back `value`
    exactly. Those characters occur in JSON only inside strings, so the
    escape never touches the structure. The data itself is never escaped:
    export_triage and the MCP tools keep the original texts."""
    return json.dumps(value, ensure_ascii=False, indent=indent).translate(_SCRIPT_UNSAFE)


def _normalize_once(text: str) -> str:
    norm = unicodedata.normalize("NFC", unicodedata.normalize("NFC", text).lower())
    return " ".join(norm.split()).rstrip(_TRAILING_STRIP)


def normalize_fingerprint(fingerprint: str) -> str:
    """The recurrence identity of a fingerprint (K-9): Unicode NFC, lower()
    (NOT casefold — 'ß' and 'ss' stay different fingerprints), whitespace
    collapsed to single spaces, trailing punctuation and spaces stripped
    until none is left ('… by Z. .' → '… by z'). Idempotent: applied to its
    own result it returns it unchanged. Wording beyond that is NOT
    normalised — a rephrasing is a different fingerprint. Never truncated:
    record_findings refuses a fingerprint whose normal form outgrows the
    column (lower() can lengthen a text, e.g. 'İ')."""
    norm = _normalize_once(fingerprint)
    while (again := _normalize_once(norm)) != norm:
        norm = again
    return norm


def _canonical(raw: Mapping, spellings: dict[str, tuple[str, ...]], where: str) -> dict:
    """Map `raw` onto canonical field names. Unknown keys are refused naming
    them (#823 rule); two spellings of one field are refused."""
    if not isinstance(raw, Mapping):
        raise ValueError(f"{where}: expected an object, got {type(raw).__name__}")  # noqa: TRY004 — every refusal is a ValueError
    known = {alias: field for field, aliases in spellings.items() for alias in aliases}
    unknown = [str(k) for k in raw if k not in known]
    if unknown:
        raise ValueError(
            f"{where}: unknown keys: {', '.join(sorted(unknown))} "
            f"(accepted: {', '.join(a for aliases in spellings.values() for a in aliases)})"
        )
    out: dict = {}
    for field, aliases in spellings.items():
        present = [a for a in aliases if a in raw]
        if len(present) > 1:
            raise ValueError(
                f"{where}: {' and '.join(present)} name the same field — pass one of them"
            )
        if present:
            out[field] = raw[present[0]]
    return out


def _required_text(value, label: str, where: str, why: str | None = None) -> str:
    """`value` unchanged when it is a string holding more than whitespace;
    refused otherwise, naming `why` it is required when given."""
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{where}: {label} is required — {why}" if why
                         else f"{where}: {label} is required (a non-empty string)")
    return value


def _optional_text(value, label: str, where: str) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError(f"{where}: {label} must be a string")  # noqa: TRY004 — every refusal is a ValueError
    return value


def _level(value, label: str, where: str) -> int:
    """An S / E level 0-3: an int (never a bool) or its one-digit string."""
    if isinstance(value, str) and value in ("0", "1", "2", "3"):
        return int(value)
    if isinstance(value, int) and not isinstance(value, bool) and value in rubric.IMPACT_LEVELS:
        return value
    raise ValueError(f"{where}: {label} must be 0-3, got {value!r}")


def _reachability(value, where: str) -> str:
    """O: 0-3 (int or digit string) or '?' — stored as its one-char string."""
    if isinstance(value, int) and not isinstance(value, bool) and value in (0, 1, 2, 3):
        return str(value)
    if isinstance(value, str) and value in rubric.REACHABILITY_LEVELS:
        return value
    raise ValueError(f"{where}: O (reachability) must be 0-3 or '?', got {value!r}")


def _enum(value, valid, label: str, where: str) -> str:
    if value not in valid:
        raise ValueError(f"{where}: {label} must be one of {', '.join(valid)}, got {value!r}")
    return value


def _flag(value, label: str, where: str) -> bool:
    if not isinstance(value, bool):
        raise ValueError(f"{where}: {label} must be true or false, got {value!r}")  # noqa: TRY004 — every refusal is a ValueError
    return value


def _context(value, where: str) -> str | None:
    """ctx: a string or a list of paragraph strings ("\\n\\n"-joined)."""
    if value is None:
        return None
    if isinstance(value, str):
        return value or None
    if isinstance(value, list) and all(isinstance(p, str) for p in value):
        return "\n\n".join(value) or None
    raise ValueError(f"{where}: ctx must be a string or a list of strings")


def _int_in_range(value, label: str, high: int, where: str = "") -> int:
    """An int (never a bool) in 1..high — the column's range (K-8), checked
    before any SQL; the refusal names the field."""
    if isinstance(value, int) and not isinstance(value, bool) and 1 <= value <= high:
        return value
    prefix = f"{where}: " if where else ""
    raise ValueError(f"{prefix}{label} must be an integer from 1 to {high}, got {value!r}")


def _seq_value(value, where: str) -> int:
    return _int_in_range(value, "seq", INT_MAX, where)


def _card_shape(raw, where: str) -> dict:
    """Accept the exported card shape on input (K-13): `id` 'K-<n>' becomes
    seq; the §4 flags at the top level join `flags`; every key the export
    derives (DERIVED_CARD_KEYS: `prev`, #992, the coordinator's `baseline`
    and the lanes keys of contract §3) is dropped. Each field still
    has one spelling per finding — id with seq, or a flag both at the top
    level and inside flags, is refused. Everything else passes through to
    _canonical (unknown keys are refused there)."""
    if not isinstance(raw, Mapping):
        raise ValueError(f"{where}: expected an object, got {type(raw).__name__}")  # noqa: TRY004 — every refusal is a ValueError
    out = {k: v for k, v in raw.items() if k not in DERIVED_CARD_KEYS}
    if "id" in out:
        if "seq" in out:
            raise ValueError(f"{where}: id and seq name the same field — pass one of them")
        card_id = out.pop("id")
        m = _SEQ_KEY.fullmatch(card_id) if isinstance(card_id, str) else None
        if m is None:
            raise ValueError(f"{where}: id must be 'K-<n>' (the CARD id), got {card_id!r}")
        out["seq"] = int(m.group(1))
    top = {k: out.pop(k) for k in _CARD_FLAG_KEYS if k in out}
    if top:
        nested = {} if out.get("flags") is None else _canonical(
            out["flags"], _FLAG_SPELLINGS, f"{where}.flags")
        both = sorted(set(nested) & set(_canonical(top, _FLAG_SPELLINGS, where)))
        if both:
            raise ValueError(
                f"{where}: {', '.join(both)} given both at the top level and in flags "
                "— pass one of them")
        out["flags"] = {**top, **nested}
    return out


def _parse_options(value, where: str) -> list[dict]:
    if value is None:
        return []
    if not isinstance(value, list):
        raise ValueError(f"{where}: opts must be a list")  # noqa: TRY004 — every refusal is a ValueError
    options: list[dict] = []
    seen: set[str] = set()
    for i, raw in enumerate(value):
        at = f"{where}.opts[{i}]"
        opt = _canonical(raw, _OPTION_SPELLINGS, at)
        key = _required_text(opt.get("key"), "k (option key)", at)
        if key in seen:
            raise ValueError(f"{where}: duplicate option key {key!r}")
        seen.add(key)
        row = {
            "key": key,
            "text": _required_text(opt.get("text"), "t (option text)", at),
            "why": _optional_text(opt.get("why"), "why", at),
            "is_root": _flag(opt.get("is_root", False), "root", at),
            "is_recommended": _flag(opt.get("is_recommended", False), "rec", at),
        }
        ensure_fits(finding_options, row, {"key": f"{at}: k"})
        options.append(row)
    if sum(o["is_recommended"] for o in options) > 1:
        raise ValueError(f"{where}: more than one recommended option (rec) — at most one")
    return options


def reviewer_token(value, where: str = "reviewer") -> str:
    """One canonical reviewer token (#930 §2a): a string, lowercased, then
    matching ^[a-z0-9][a-z0-9:._-]*$ and at most the column's 50 chars —
    refused otherwise (never stripped, never truncated)."""
    if not isinstance(value, str):
        raise ValueError(f"{where}: a reviewer token must be a string, got {value!r}")  # noqa: TRY004 — every refusal is a ValueError
    token = value.lower()
    if REVIEWER_TOKEN.fullmatch(token) is None:
        raise ValueError(
            f"{where}: reviewer token {value!r} is not a token — lowercase letters, "
            "digits and : . _ - , starting with a letter or digit (e.g. 'codex', "
            "'panel:security')")
    ensure_fits(finding_reviewers, {"reviewer": token}, {"reviewer": f"{where}: reviewer"})
    return token


def _reviewer_tokens(value, where: str) -> list[str]:
    """`reviewers` of one finding: absent / None = no tokens; otherwise a
    non-empty list of tokens (reviewer_token), duplicates (after
    lowercasing) refused. Input order is kept."""
    if value is None:
        return []
    if not isinstance(value, list) or not value:
        raise ValueError(f"{where}: reviewers must be a non-empty list of reviewer tokens")
    tokens: list[str] = []
    for i, raw in enumerate(value):
        token = reviewer_token(raw, f"{where}.reviewers[{i}]")
        if token in tokens:
            raise ValueError(f"{where}: reviewer {token!r} is listed twice")
        tokens.append(token)
    return tokens


def _parse_finding(raw, index: int) -> dict:
    """Validate one finding of a batch; returns the column values (seq may be
    None = auto), its options and the card used by classify()."""
    where = f"findings[{index}]"
    f = _canonical(_card_shape(raw, where), _FINDING_SPELLINGS, where)
    fingerprint = _required_text(f.get("fingerprint"), "fp (fingerprint)", where)
    fingerprint_norm = normalize_fingerprint(fingerprint)
    if not fingerprint_norm:
        raise ValueError(f"{where}: fp (fingerprint) is empty after normalisation")
    norm_width = findings.c.fingerprint_norm.type.length
    if len(fingerprint_norm) > norm_width:
        # The identity is never cut (K-9): two findings sharing a prefix
        # would become one recurrence.
        raise ValueError(
            f"{where}: fp (fingerprint) too long after normalisation: "
            f"{len(fingerprint_norm)} chars, max {norm_width} — refused, never truncated")
    for field, short in (("impact", "S"), ("reachability", "O"), ("evidence", "E"),
                         ("fix_cost", "K"), ("origin", "origin"),
                         ("finding_type", "type")):
        if f.get(field) is None:
            label = short if short == field else f"{short} ({field})"
            raise ValueError(f"{where}: {label} is required")
    values = {
        "seq": None if f.get("seq") is None else _seq_value(f["seq"], where),
        "title": _required_text(f.get("title"), "title", where),
        "fingerprint": fingerprint,
        "fingerprint_norm": fingerprint_norm,
        "impact": _level(f["impact"], "S (impact)", where),
        "reachability": _reachability(f["reachability"], where),
        "evidence": _level(f["evidence"], "E (evidence)", where),
        "fix_cost": _enum(f["fix_cost"], rubric.FIX_COSTS, "K (fix_cost)", where),
        "origin": _enum(f["origin"], rubric.ORIGINS, "origin", where),
        "finding_type": _enum(f["finding_type"], rubric.FINDING_TYPES, "type", where),
        "area": _optional_text(f.get("area"), "area", where),
        "reviewer": _required_text(f.get("source"), "src (source)", where),
        "context": _context(f.get("context"), where),
    }
    flags_raw = f.get("flags")
    flags = {} if flags_raw is None else _canonical(flags_raw, _FLAG_SPELLINGS, f"{where}.flags")
    values["conflict"] = _flag(flags.get("conflict", False), "conflict", where)
    values["violation"] = _flag(flags.get("violation", True), "violation", where)
    values["dispute"] = _flag(flags.get("dispute", False), "dispute", where)
    values["open_design"] = _flag(flags.get("open_design", False), "openDesign", where)

    override = f.get("class_override")
    reason = f.get("class_reason")
    if override is not None:
        _enum(override, rubric.CLASS_ORDER, "cls (class override)", where)
        _required_text(reason, "clsWhy (the override's reason)", where)
    elif reason is not None:
        raise ValueError(f"{where}: clsWhy without cls — a reason needs an override")
    values["class_override"] = override
    values["class_reason"] = reason
    values["class_rec"] = rubric.classify(_card_fields(values))
    ensure_fits(findings, values, {k: f"{where}: {k}" for k in values})
    return {"values": values, "options": _parse_options(f.get("options"), where),
            "reviewers": _reviewer_tokens(f.get("reviewers"), where)}


def _card_fields(row: Mapping) -> dict:
    """The rubric fields of a findings row (or its pending values) under the
    template's card keys — the input of classify() / priority()."""
    o = row["reachability"]
    card = {
        "S": row["impact"],
        "O": o if o == "?" else int(o),
        "E": row["evidence"],
        "K": row["fix_cost"],
        "origin": row["origin"],
        "type": row["finding_type"],
    }
    if row["conflict"]:
        card["conflict"] = True
    if not row["violation"]:
        card["violation"] = False
    if row["dispute"]:
        card["dispute"] = True
    if row["open_design"]:
        card["openDesign"] = True
    return card


def _effective_class(row: Mapping) -> str:
    return row["class_override"] or row["class_rec"]


# ── cycle access ─────────────────────────────────────────────────────────────


def _lock_open_cycle(conn: sa.Connection, cycle_id: int) -> sa.RowMapping:
    """Take the cycle row lock (db.lock_cycle_row) and return the cycle;
    refuses a missing or closed cycle. The first explicit lock of decide /
    suggest / close; record_findings takes the project row before it (lock
    order: module docstring). The cycle is resolved (_resolve_cycle) before
    the lock, unlocked — the state checks read it again after the lock."""
    if not lock_cycle_row(conn, cycle_id):
        raise ValueError(f"Triage cycle #{cycle_id} not found")
    cycle = _cycle_row(conn, cycle_id)
    if cycle["closed_at"] is not None:
        raise ValueError(
            f"Triage cycle #{cycle_id} ({cycle['code']}) is closed — "
            "findings, decisions and suggestions are refused after the close"
        )
    return cycle


def _cycle_row(conn: sa.Connection, cycle_id: int) -> sa.RowMapping:
    row = conn.execute(
        sa.select(triage_cycles).where(
            triage_cycles.c.id == cycle_id, triage_cycles.c.deleted_at.is_(None))
    ).mappings().first()
    if row is None:
        raise ValueError(f"Triage cycle #{cycle_id} not found")
    return row


def _live_findings(conn: sa.Connection, cycle_id: int) -> list[sa.RowMapping]:
    return list(conn.execute(
        sa.select(findings).where(
            findings.c.cycle_id == cycle_id, findings.c.deleted_at.is_(None)
        ).order_by(findings.c.seq)
    ).mappings())


def _live_options(conn: sa.Connection, finding_ids: list[int]) -> dict[int, list[dict]]:
    out: dict[int, list[dict]] = {fid: [] for fid in finding_ids}
    if not finding_ids:
        return out
    rows = conn.execute(
        sa.select(finding_options).where(
            finding_options.c.finding_id.in_(finding_ids),
            finding_options.c.deleted_at.is_(None),
        ).order_by(finding_options.c.finding_id, finding_options.c.id)
    ).mappings()
    for r in rows:
        out[r["finding_id"]].append(dict(r))
    return out


def _project_id(conn: sa.Connection, project: str) -> int:
    if not isinstance(project, str) or not project.strip():
        raise ValueError("project is required (a project slug)")
    return resolve_project_id(conn, project)


def _resolve_cycle(conn: sa.Connection, project: str | None, ref) -> tuple[int, int]:
    """resolve_cycle on a connection → (cycle_id, project_id). A plain read
    (no lock): a writer locks the cycle afterwards and re-reads it there."""
    if isinstance(ref, int) and not isinstance(ref, bool):
        cycle_id = _int_in_range(ref, "cycle id", INT_MAX)
        row = conn.execute(
            sa.select(triage_cycles.c.id, triage_cycles.c.project_id).where(
                triage_cycles.c.id == cycle_id, triage_cycles.c.deleted_at.is_(None))
        ).first()
        if row is None:
            raise ValueError(f"Triage cycle #{cycle_id} not found")
        if project is not None and _project_id(conn, project) != row.project_id:
            raise ValueError(f"Triage cycle #{cycle_id} does not belong to project '{project}'")
        return row.id, row.project_id
    if not isinstance(ref, str) or not ref.strip():
        raise ValueError(
            f"cycle must be a cycle id (an integer) or a cycle code (a string), got {ref!r}")
    if project is None:
        raise ValueError(
            f"cycle code '{ref}' needs its project — a code is unique only within a project")
    project_id = _project_id(conn, project)
    cycle_id = conn.execute(
        sa.select(triage_cycles.c.id).where(
            triage_cycles.c.project_id == project_id,
            triage_cycles.c.code == ref,
            triage_cycles.c.deleted_at.is_(None),
        )
    ).scalar()
    if cycle_id is None:
        raise ValueError(f"No triage cycle '{ref}' in project '{project}'")
    return cycle_id, project_id


def resolve_cycle(engine_or_conn: sa.Engine | sa.Connection, project: str | None, ref) -> int:
    """The ONE cycle resolver (K-13) → the id of a live triage cycle.

    `ref` an int = the cycle's global id; with `project` given, the cycle
    must belong to that project (else ValueError). `ref` a str = the cycle's
    code, which is unique only within a project, so `project` is required.
    A numeric string is a code like any other — never re-read as an id (a
    caller holding an id passes the int). Refusals (ValueError): a missing
    or soft-deleted cycle or project, a cycle of another project, a code
    without its project, an id outside 1..2147483647, any other type."""
    if isinstance(engine_or_conn, sa.Connection):
        return _resolve_cycle(engine_or_conn, project, ref)[0]
    with engine_or_conn.connect() as conn:
        return _resolve_cycle(conn, project, ref)[0]


# ── open ─────────────────────────────────────────────────────────────────────


def open_triage(
    engine: sa.Engine,
    project: str,
    code: str,
    topic: str,
    created_by: str,
    *,
    scope: str | None = None,
    base_commit: str | None = None,
    rubric_version: int = 2,
    artifact_url: str | None = None,
    language: str = triage_strings.DEFAULT_LANGUAGE,
) -> dict:
    """Open a triage cycle of `project` → {cycle_id, code, project, language}.

    `code` is unique among the project's live cycles (a duplicate is refused);
    code / topic / created_by are required; every VARCHAR is width-checked.
    `language` (#991) is the page language of the cycle — a code of the
    shipped string table, refused otherwise — fixed for the cycle's life:
    every page build, the lede and accept_suggestions' note prefix use it.
    Adapters resolve an omitted value from `[triage] language`, else `en`.
    The same transaction creates the cycle's coordinator participant
    (triage lanes §2.1, label = `created_by`, never withdrawn) and stamps
    proposals_imported_at: a cycle opened here has no version 1 proposals
    to take over (§9).
    """
    where = "open_triage"
    language = triage_strings.check_language(language, f"{where}: language")
    values = {
        "code": _required_text(code, "code", where),
        "topic": _required_text(topic, "topic", where),
        "created_by": _required_text(created_by, "created_by", where),
        "scope": _optional_text(scope, "scope", where),
        "base_commit": _optional_text(base_commit, "base_commit", where),
        "artifact_url": _optional_text(artifact_url, "artifact_url", where),
    }
    _int_in_range(rubric_version, "rubric_version", RUBRIC_VERSION_MAX, where)
    ensure_fits(triage_cycles, values)
    ensure_fits(triage_participants, {"label": values["created_by"]},
                {"label": f"{where}: created_by"})
    now = _now()
    try:
        with engine.begin() as conn:
            project_id = _project_id(conn, project)
            duplicate = conn.execute(
                sa.select(triage_cycles.c.id).where(
                    triage_cycles.c.project_id == project_id,
                    triage_cycles.c.code == code,
                    triage_cycles.c.deleted_at.is_(None),
                )
            ).first()
            if duplicate is not None:
                raise ValueError(
                    f"Triage cycle '{code}' already exists in project '{project}' "
                    f"(#{duplicate.id})")
            cycle_id = conn.execute(
                triage_cycles.insert().values(
                    project_id=project_id, rubric_version=rubric_version, language=language,
                    opened_at=now, created_at=now, updated_at=now,
                    proposals_imported_at=now, **values,
                )
            ).inserted_primary_key[0]
            conn.execute(triage_participants.insert().values(
                cycle_id=cycle_id, label=values["created_by"], role=PARTICIPANT_COORDINATOR,
                created_at=now))
    except sa.exc.IntegrityError as exc:
        # A concurrent open of the same code won the live-unique index.
        raise ValueError(
            f"Triage cycle '{code}' already exists in project '{project}'") from exc
    return {"cycle_id": cycle_id, "code": code, "project": project, "language": language}


# ── record ───────────────────────────────────────────────────────────────────


def _first_seen_id(conn: sa.Connection, project_id: int, fingerprint_norm: str) -> int | None:
    """The earliest live finding of the project (in a live cycle) with this
    normalised fingerprint; None = the new finding is the first."""
    return conn.execute(
        sa.select(sa.func.min(findings.c.id))
        .select_from(findings.join(triage_cycles, triage_cycles.c.id == findings.c.cycle_id))
        .where(
            triage_cycles.c.project_id == project_id,
            triage_cycles.c.deleted_at.is_(None),
            findings.c.deleted_at.is_(None),
            findings.c.fingerprint_norm == fingerprint_norm,
        )
    ).scalar()


def record_findings(
    engine: sa.Engine, cycle: int | str, findings_in: list[dict], *, project: str | None = None,
) -> dict:
    """Record a batch of findings in an OPEN cycle, atomically →
    {cycle_id, recorded: [{seq, finding_id, first_seen_id}]}.

    `cycle` = the cycle's id, or its code with `project` (resolve_cycle).
    Keys per finding (either spelling of a field, never both): seq|id
    (optional — next free; id is the CARD's 'K-<n>'), title, fp|fingerprint,
    S|impact, O|reachability, E|evidence, K|fix_cost, origin,
    type|finding_type, area, src|source (the reviewer as free display
    text, required), reviewers (optional, #930 §2a: a non-empty list of
    canonical reviewer tokens, lowercased, ^[a-z0-9][a-z0-9:._-]*$, ≤ 50
    chars, no duplicates — never derived from src; absent = no tokens),
    ctx|context (str or list of paragraphs), flags {conflict, violation, dispute,
    openDesign|open_design} — or those flags at the top level, as an
    exported CARD carries them — cls|class_override + clsWhy|class_reason,
    opts|options [{k|key, t|text, why, root|is_root, rec|is_recommended}].
    So an exported CARD records back unchanged (a new finding; decisions
    are never imported). Unknown keys, bad enums, missing fp / title / src /
    S / O / E / K / origin / type, a seq outside 1..2147483647 (explicit or
    auto), a fingerprint whose normal form outgrows its column, two
    recommended options, a duplicate option key or a duplicate seq refuse
    the WHOLE batch (ValueError, nothing written). class_rec =
    rubric.classify(); first_seen_id = the earliest live finding of the
    project with the same normalised fingerprint (earlier entries of the
    same batch included) — writers of one project serialise on the project
    row, so two cycles recording the same new fingerprint at once link the
    second to the first. Locks: the project row, then the cycle row (FOR NO
    KEY UPDATE on PostgreSQL); the inserts take FOR KEY SHARE on the cycle
    and on first_seen's finding, which a promotion's lock on that finding
    does not block (K-21).
    """
    if not isinstance(findings_in, list) or not findings_in:
        raise ValueError("findings must be a non-empty list")
    parsed = [_parse_finding(raw, i) for i, raw in enumerate(findings_in)]
    explicit = [p["values"]["seq"] for p in parsed if p["values"]["seq"] is not None]
    if len(explicit) != len(set(explicit)):
        dupes = sorted({s for s in explicit if explicit.count(s) > 1})
        raise ValueError(f"duplicate seq in the batch: {', '.join(map(str, dupes))}")

    now = _now()
    with engine.begin() as conn:
        cycle_id, project_id = _resolve_cycle(conn, project, cycle)
        # K-6: first_seen is project-wide, so every recorder of the project
        # queues on the project row BEFORE the cycle lock and the lookup.
        # Only recorders take this lock; a promotion inserting an item of
        # this project needs only KEY SHARE on the row, which the NO KEY
        # UPDATE row lock does not block (K-21).
        if not lock_row(conn, projects, project_id):
            raise ValueError(f"Project #{project_id} of triage cycle #{cycle_id} not found")
        cycle_row = _lock_open_cycle(conn, cycle_id)
        taken = set(conn.execute(
            sa.select(findings.c.seq).where(
                findings.c.cycle_id == cycle_id, findings.c.deleted_at.is_(None))
        ).scalars())
        clash = sorted(set(explicit) & taken)
        if clash:
            raise ValueError(
                f"seq already recorded in cycle {cycle_row['code']}: "
                + ", ".join(f"K-{s}" for s in clash))
        next_seq = max(taken | set(explicit), default=0) + 1
        batch = []
        for p in parsed:
            values = dict(p["values"])
            if values["seq"] is None:
                values["seq"] = next_seq
                next_seq += 1
            batch.append((values, p["options"], p["reviewers"]))
        if next_seq - 1 > INT_MAX:
            raise ValueError(
                f"seq exhausted in cycle {cycle_row['code']}: the next free seq passes "
                f"{INT_MAX} — nothing recorded (pass explicit seqs)")
        recorded = []
        for values, options, reviewers in batch:
            values["first_seen_id"] = _first_seen_id(
                conn, project_id, values["fingerprint_norm"])
            finding_id = conn.execute(
                findings.insert().values(
                    cycle_id=cycle_id, created_at=now, updated_at=now, **values)
            ).inserted_primary_key[0]
            if options:
                conn.execute(finding_options.insert(), [
                    {"finding_id": finding_id, "created_at": now, "updated_at": now, **o}
                    for o in options
                ])
            if reviewers:
                conn.execute(finding_reviewers.insert(), [
                    {"finding_id": finding_id, "reviewer": token, "created_at": now}
                    for token in reviewers
                ])
            recorded.append({"seq": values["seq"], "finding_id": finding_id,
                             "first_seen_id": values["first_seen_id"]})
    return {"cycle_id": cycle_id, "recorded": recorded}


# ── decide / suggest ─────────────────────────────────────────────────────────


def _seq_of_key(key) -> int:
    if isinstance(key, int) and not isinstance(key, bool) and key >= 1:
        return key
    if isinstance(key, str):
        m = _SEQ_KEY.fullmatch(key.strip())
        if m:
            return int(m.group(1))
        if key.strip().isdigit() and int(key) >= 1:
            return int(key)
    raise ValueError(f"finding key {key!r}: expected 'K-<n>' or a seq number")


def _resolve_answers(
    conn: sa.Connection, cycle_id: int, answers, label: str,
    spellings: dict[str, tuple[str, ...]] = _DECISION_SPELLINGS,
) -> list[tuple]:
    """Validate a decisions / suggestions map against the cycle's live
    findings → [(finding row, dec, opt, note, entry)], `entry` the
    canonical entry (its other keys of `spellings`, e.g. a proposal's
    `reason`, are the caller's to validate). Atomic by construction: any
    bad entry raises before the caller writes."""
    if not isinstance(answers, Mapping) or not answers:
        raise ValueError(f"{label} must be a non-empty object keyed by 'K-<n>' or seq")
    live = {r["seq"]: r for r in _live_findings(conn, cycle_id)}
    options = _live_options(conn, [r["id"] for r in live.values()])
    resolved: list[tuple] = []
    seen: set[int] = set()
    for key, raw in answers.items():
        where = f"{label}[{key!r}]"
        seq = _seq_of_key(key)
        if seq in seen:
            raise ValueError(f"{where}: K-{seq} is addressed twice")
        seen.add(seq)
        if seq not in live:
            raise ValueError(f"{where}: no live finding K-{seq} in this cycle")
        entry = _canonical(raw, spellings, where)
        dec = _enum(entry.get("dec"), rubric.DECISIONS, "dec", where)
        opt = entry.get("opt")
        if opt == "":
            opt = None
        if opt is not None:
            keys = [o["key"] for o in options[live[seq]["id"]]]
            if opt not in keys:
                raise ValueError(
                    f"{where}: opt {opt!r} is not an option of K-{seq}"
                    + (f" (options: {', '.join(keys)})" if keys else " (it has no options)"))
        note = _optional_text(entry.get("note"), "note", where)
        resolved.append((live[seq], dec, opt, note, entry))
    return resolved


def _undecided(conn: sa.Connection, cycle_id: int) -> list[int]:
    return list(conn.execute(
        sa.select(findings.c.seq).where(
            findings.c.cycle_id == cycle_id,
            findings.c.deleted_at.is_(None),
            findings.c.decision.is_(None),
        ).order_by(findings.c.seq)
    ).scalars())


def _refuse_open_promotion(conn: sa.Connection, row: Mapping, dec: str) -> None:
    """K-2: a finding promoted to a still-open item cannot be re-decided
    reject / note — the owner closes that item first (resolve / wont_fix),
    deliberately; it is never closed here. The item row is locked (lock
    order cycle → item) so a concurrent reopen cannot slip in between. A
    closed or deleted item stays linked as history."""
    if dec not in LEDGER_ONLY_DECISIONS or row["item_id"] is None:
        return
    item_id = row["item_id"]
    if not lock_item_row(conn, item_id):
        return  # soft-deleted: no active work left
    status = conn.execute(sa.select(items.c.status).where(items.c.id == item_id)).scalar_one()
    if status not in TERMINAL_STATUSES:
        raise ValueError(
            f"decisions['K-{row['seq']}']: K-{row['seq']} is promoted to item #{item_id}, "
            f"still {status} — close item #{item_id} first (resolve or wont_fix), "
            f"then decide '{dec}'")


def decide_findings(
    engine: sa.Engine,
    cycle: int | str,
    decisions: dict[str, dict],
    *,
    decided_by: str,
    decision_source: str,
    project: str | None = None,
) -> dict:
    """Record the OWNER's own decisions in an OPEN cycle, atomically →
    {decided: n, undecided: [seq…], auto_reverted: ['K-<n>'…]}.

    `cycle` = the cycle's id, or its code with `project` (resolve_cycle).
    Keys: 'K-<n>' or the seq; values {dec, opt?, note?} — dec one of
    rubric.DECISIONS, opt an option key of that finding ('' / None = none),
    note the owner's comment VERBATIM. `decided_by` (who decided — the
    owner) and `decision_source` (where the owner's words are recorded,
    e.g. 'owner chat 2026-10-13') are required, ≤ 200 chars each, and are
    written with decided_at on every decided finding (K-5). They are an
    audit record of what the caller states, not an authentication of the
    owner's consent; an agent's own proposals go to suggest_findings. The
    same UPDATE writes the provenance of the decision's write (K-23) from
    dct.core.provenance.get_provenance(): decision_actor_type,
    decision_actor_client, decision_session_id, decision_actor_source — the
    last decision's writer, per Q1; audit, not authentication. The
    finding's creation provenance (the client that recorded it) is never
    touched. A decision overwrites a previous one while the cycle is open
    (decided_at, decided_by, decision_source and all four decision_* writer
    fields refreshed — an unknown one becomes NULL, never left from the
    previous client); a closed cycle refuses. 'reject' / 'note' on a
    finding whose promoted item is still open is refused, naming the item
    to close first (K-2). Every decision is recorded with basis 'own'
    (triage lanes §6.1: an acceptance is recorded only through an input
    bound to a digest — a version 2 text or accept_suggestions). decided_at
    is taken under the cycle lock, so the ledger's event order is the order
    of its writes. Locks: the cycle row, then the promoted item of each such
    reject / note (lock order: module docstring). `undecided` lists the
    live findings still without a decision; `auto_reverted` the automatic
    notes this write ended (a decision on one of their sources that stops it
    acting, _end_auto_notes), now undecided.
    """
    stamp = _decision_stamp(decided_by, decision_source, "decide_findings")
    with engine.begin() as conn:
        cycle_id, _project = _resolve_cycle(conn, project, cycle)
        _lock_open_cycle(conn, cycle_id)
        return _decide_locked(conn, cycle_id, decisions, stamp, _now())


def _decision_stamp(decided_by, decision_source, where: str) -> dict:
    """The audit columns written with every owner decision: decided_by /
    decision_source (K-5, required, width-checked), the K-23 writer
    provenance — all four, every time (an unknown field is written as NULL,
    so an overwrite never keeps the previous client's value) — and
    decision_text_origin (K-40), NULL here; decide_findings_from_text puts
    the text's prefill line into it. Never written by suggest_findings."""
    stamp = {
        "decided_by": _required_text(decided_by, "decided_by", where),
        "decision_source": _required_text(decision_source, "decision_source", where),
    }
    ensure_fits(findings, stamp)
    writer = get_provenance()
    stamp.update(
        decision_actor_type=writer.actor_type,
        decision_actor_client=writer.actor_client,
        decision_session_id=writer.session_id,
        decision_actor_source=writer.source,
        # K-40: only decide_findings_from_text sets it (the text's prefill
        # line); every other decision write resets it, so it always
        # describes the write that produced the current decision.
        decision_text_origin=None,
    )
    return stamp


def _decide_locked(
    conn: sa.Connection, cycle_id: int, decisions, stamp: dict, now: datetime, *,
    bases: Mapping[int, tuple[str, str | None]] | None = None, default_basis: str | None = "own",
    end_auto_notes: bool = True,
) -> dict:
    """The ONE connection-level decision step (decide_findings,
    decide_findings_from_text, accept_suggestions, close_triage's
    left-open findings): the caller holds the cycle row lock of an open
    cycle (_lock_open_cycle) in this transaction and took `now`, the
    write's decided_at, after that lock. Reads the live findings
    and options, validates EVERY entry (_resolve_answers, then
    _refuse_open_promotion — which locks the item of each promoted reject /
    note: lock order cycle → item) before the first write, so one bad entry
    writes nothing; then writes each addressed finding's decision with
    `stamp` (_decision_stamp) and, in the same UPDATE, its basis (triage
    lanes §2.3): `bases` {seq: (basis, canonical JSON reference or None)},
    `default_basis` with no reference for a finding it does not name;
    decision_basis_at = decided_at — or all three NULL for a basis None (a
    version 1 text, §6.1: the basis stays unknown). Findings not addressed
    keep their stored state, except
    that with `end_auto_notes` an automatic note this write ended returns to
    undecided (_end_auto_notes). → {decided: n, undecided: [seq…],
    auto_reverted: ['K-<n>'…]} with `undecided` read after the writes."""
    bases = bases or {}
    for basis in {default_basis, *(b for b, _ref in bases.values())} - {None}:
        _enum(basis, DECISION_BASES, "decision basis", "decisions")
    resolved = _resolve_answers(conn, cycle_id, decisions, "decisions")
    for row, dec, _opt, _note, _entry in resolved:
        _refuse_open_promotion(conn, row, dec)
    written: dict[int, tuple[str, str | None]] = {}
    for row, dec, opt, note, _entry in resolved:
        basis, ref = bases.get(row["seq"], (default_basis, None))
        conn.execute(findings.update().where(findings.c.id == row["id"]).values(
            decision=dec, decision_opt=opt, decision_note=note, decided_at=now, updated_at=now,
            decision_basis=basis, decision_basis_ref=ref,
            decision_basis_at=None if basis is None else now, **stamp))
        written[row["id"]] = (dec, opt)
    reverted = _end_auto_notes(conn, cycle_id, now, written=written) if end_auto_notes else []
    return {"decided": len(resolved), "undecided": _undecided(conn, cycle_id),
            "auto_reverted": reverted}


def _end_auto_notes(conn: sa.Connection, cycle_id: int, now: datetime, *,
                    written: Mapping[int, tuple[str, str | None]] | None = None,
                    removed: frozenset[int] | set[int] = frozenset()) -> list[str]:
    """Triage lanes §6.1, §2.5, D3: the one rule that ends an automatic
    note after an event on its sources — a decision WRITE on one of them
    (`written` = {finding id: (decision, variant)} of this write) or
    set_dependencies removing a dependency row it rests on (`removed` = row
    ids, already soft-deleted in this transaction). A note the event touches
    is judged again over its recorded sources whose row is still live; when
    none of them acts any more, the finding returns to undecided →
    ['K-<n>'…]. A source the write did not touch keeps the state its note
    observed (a variant only selected on the page keeps supporting it)
    unless the ledger decided it after the note — then its stored decision
    and variant count. The rule itself is triage_derive.acting_dependencies,
    over the note's own sources."""
    written = written or {}
    if not written and not removed:
        return []
    rows = _live_findings(conn, cycle_id)
    by_id = {r["id"]: r for r in rows}
    live = set(by_id)
    noted = [r for r in rows if r["id"] not in written and known_basis(r) == "auto"]
    refs = {r["id"]: json.loads(r["decision_basis_ref"] or "{}").get("dependencies", [])
            for r in noted}
    ids = {int(s["id"]) for sources in refs.values() for s in sources}
    deps = {d["id"]: d for d in conn.execute(sa.select(finding_dependencies).where(
        finding_dependencies.c.id.in_(ids), finding_dependencies.c.deleted_at.is_(None))
    ).mappings()} if ids else {}
    reverted = []
    for r in noted:
        edges, state = [], {}
        touched = any(int(source["id"]) in removed for source in refs[r["id"]])
        for source in refs[r["id"]]:
            d = deps.get(int(source["id"]))
            if d is None or d["first_finding_id"] not in live or d["then_finding_id"] not in live:
                continue
            first = d["first_finding_id"]
            edges.append({"id": d["id"], "first": first, "opt": d["trigger_opt"],
                          "then": d["then_finding_id"], "effect": d["effect"]})
            stored = by_id[first]
            if first in written:
                touched = True
                dec, opt = written[first]
            elif stored["decided_at"] is not None and stored["decided_at"] > r["decided_at"]:
                dec, opt = stored["decision"], stored["decision_opt"]
            else:
                dec, opt = source.get("decision"), source.get("opt")
            state[first] = {"opt": opt, "decision": dec}
        if not touched:
            continue
        if not triage_derive.acting_dependencies(edges, state).get(r["id"]):
            reverted.append(_return_to_undecided(conn, r, now))
    return reverted


def _return_to_undecided(conn: sa.Connection, row: Mapping, now: datetime) -> str:
    conn.execute(findings.update().where(findings.c.id == row["id"])
                 .values(updated_at=now, **UNDECIDED_VALUES))
    return f"K-{row['seq']}"


# ── participants and proposals (triage lanes §2.1, §2.2) ─────────────────────

_PROPOSAL_SPELLINGS: dict[str, tuple[str, ...]] = {**_DECISION_SPELLINGS, "reason": ("reason",)}


def _participants(conn: sa.Connection, cycle_id: int) -> list[dict]:
    """The cycle's live participants, the coordinator first, then by id."""
    rows = [dict(r) for r in conn.execute(
        sa.select(triage_participants).where(
            triage_participants.c.cycle_id == cycle_id,
            triage_participants.c.deleted_at.is_(None))
    ).mappings()]
    return sorted(rows, key=lambda p: (p["role"] != PARTICIPANT_COORDINATOR, p["id"]))


def _require_imported(cycle: Mapping, where: str) -> None:
    """A cycle without proposals_imported_at was opened by a client older
    than the participant model after the last bootstrap (§9): it has no
    coordinator yet, and its proposals live in suggested_* until a bootstrap
    takes them over. A read-only command never bootstraps, so the remedy is
    one that does."""
    if cycle["proposals_imported_at"] is None:
        raise ValueError(
            f"{where}: triage cycle {cycle['code']} was opened by an older dct client and its "
            f"proposals are not taken over yet — run `{UPGRADE_COMMAND}` (or any dct command "
            "that writes: each takes such a cycle over), then retry")


def _coordinator(participants: list[dict], cycle: Mapping, where: str) -> dict:
    coordinators = [p for p in participants if p["role"] == PARTICIPANT_COORDINATOR]
    if len(coordinators) != 1:
        raise ValueError(
            f"{where}: triage cycle {cycle['code']} has {len(coordinators)} coordinator "
            "participants — exactly one expected")
    return coordinators[0]


def _withdrawn_refusal(participant: Mapping, cycle: Mapping, where: str) -> ValueError:
    when = participant["withdrawn_at"].strftime("%Y-%m-%d")
    return ValueError(
        f"{where}: {participant['label']!r} withdrew from triage cycle {cycle['code']} on "
        f"{when} ({participant['withdrawn_reason']}) — a withdrawn voice does not come back; "
        "a new label is a new participant")


def _participant_for(participants: list[dict], cycle: Mapping, label: str, role: str,
                     where: str) -> dict | None:
    """The participant a submission under (`label`, `role`) writes as (§2.1);
    None = a new counter participant, created by the caller. Refused: role
    'coordinator' under another label than the coordinator's, a NEW counter
    under the coordinator's label (a counter row of that label made by the
    §9 import is accepted), a withdrawn participant's label."""
    coordinator = _coordinator(participants, cycle, where)
    if role == PARTICIPANT_COORDINATOR:
        if coordinator["label"] != label:
            raise ValueError(
                f"{where}: the coordinator of triage cycle {cycle['code']} is "
                f"{coordinator['label']!r} — role 'coordinator' submits under that label only")
        return coordinator
    match = next((p for p in participants
                  if p["role"] == PARTICIPANT_COUNTER and p["label"] == label), None)
    if match is not None:
        if match["withdrawn_at"] is not None:
            raise _withdrawn_refusal(match, cycle, where)
        return match
    if coordinator["label"] == label:
        raise ValueError(
            f"{where}: {label!r} is the coordinator of triage cycle {cycle['code']} — submit "
            "its own position with role 'coordinator', or propose under another label")
    return None


def _position_text(dec: str | None, opt: str | None) -> str:
    return f"{dec} ({opt})" if opt else str(dec)


def _recommended_opt(options: list[dict]) -> str | None:
    return next((o["key"] for o in options if o["is_recommended"]), None)


def _baseline(row: Mapping, options: list[dict]) -> tuple[str, str | None]:
    return rubric.baseline_position(_effective_class(row), _recommended_opt(options))


def suggest_findings(
    engine: sa.Engine,
    cycle: int | str,
    by: str,
    suggestions: dict[str, dict],
    *,
    role: str = PARTICIPANT_COUNTER,
    project: str | None = None,
) -> dict:
    """Record one participant's positions on findings of an OPEN cycle
    (triage lanes §2.2), atomically → {suggested: n new revisions,
    unchanged: ['K-<n>'…] (idempotent retries), participant: {id, label,
    role}}.

    `cycle` = id, or code with `project` (resolve_cycle). `by` = the
    participant's label (≤ 200 chars); `role` = 'counter' (default: an
    agent's proposals) or 'coordinator' (the coordinator's revision of its
    baseline, under the cycle's coordinator label only). A counter is
    resolved by its label, or created by its first submission — refused
    under the coordinator's label and under a withdrawn participant's label;
    another label never overwrites a participant's rows. Keys: 'K-<n>' or
    the seq; values {dec, opt?, note?, reason?} — dec one of
    rubric.DECISIONS, opt an option key of that finding ('' / None = none).
    Per finding: no current row → revision 1 (the coordinator's first row
    requires `reason` and keeps its baseline as was_*); identical (dec, opt,
    note) on a current row that is not stale → unchanged; identical
    position on a stale row → a new revision confirming it; a different
    (dec, opt) → a new revision, `reason` required (a required reason is
    more than whitespace); only the note differs →
    a new revision. A new revision supersedes the current row and stores
    the position it replaced (was_*). Never writes a decision or
    suggested_*; every addressed finding's suggested_imported_at is set to
    its suggested_at, which clears a proposal an older client wrote there
    (§9). Locks: the cycle row."""
    where = "suggest_findings"
    by = _required_text(by, "by", where)
    role = _enum(role, PARTICIPANT_ROLES, "role", where)
    ensure_fits(triage_participants, {"label": by}, {"label": f"{where}: by"})
    now = _now()
    with engine.begin() as conn:
        cycle_id, _project = _resolve_cycle(conn, project, cycle)
        cycle_row = _lock_open_cycle(conn, cycle_id)
        _require_imported(cycle_row, where)
        resolved = _resolve_answers(conn, cycle_id, suggestions, "suggestions",
                                    _PROPOSAL_SPELLINGS)
        participant = _participant_for(_participants(conn, cycle_id), cycle_row, by, role, where)
        ids = [row["id"] for row, *_rest in resolved]
        options = _live_options(conn, ids)
        current: dict[int, Mapping] = {}
        if participant is not None:
            current = {r["finding_id"]: r for r in conn.execute(
                sa.select(finding_proposals).where(
                    finding_proposals.c.finding_id.in_(ids),
                    finding_proposals.c.participant_id == participant["id"],
                    finding_proposals.c.deleted_at.is_(None),
                    finding_proposals.c.superseded_at.is_(None))
            ).mappings()}
        writes, unchanged = [], []
        for row, dec, opt, note, entry in resolved:
            at = f"suggestions['K-{row['seq']}']"
            reason = _optional_text(entry.get("reason"), "reason", at) or None
            note = note or None
            now_row = current.get(row["id"])
            if now_row is None:
                if role == PARTICIPANT_COORDINATOR:
                    was = _baseline(row, options[row["id"]])
                    _required_text(reason, "reason", at, why=(
                        f"the coordinator's first proposal on K-{row['seq']} replaces its "
                        f"baseline {_position_text(*was)}"))
                else:
                    was = (None, None)
                revision = 1
            else:
                was = (now_row["decision"], now_row["opt"])
                if (was == (dec, opt) and now_row["note"] == note
                        and now_row["stale_since"] is None):
                    unchanged.append(f"K-{row['seq']}")
                    continue
                if was != (dec, opt):
                    _required_text(reason, "reason", at, why=(
                        f"the position changes from {_position_text(*was)} to "
                        f"{_position_text(dec, opt)}"))
                revision = now_row["revision"] + 1
            writes.append({"finding_id": row["id"], "decision": dec, "opt": opt, "note": note,
                           "revision": revision, "reason": reason, "was_decision": was[0],
                           "was_opt": was[1], "replaces": None if now_row is None
                           else now_row["id"]})
        if participant is None:
            pid = conn.execute(triage_participants.insert().values(
                cycle_id=cycle_id, label=by, role=PARTICIPANT_COUNTER, created_at=now,
            )).inserted_primary_key[0]
            participant = {"id": pid, "label": by, "role": PARTICIPANT_COUNTER}
        for w in writes:
            replaces = w.pop("replaces")
            if replaces is not None:
                conn.execute(finding_proposals.update().where(finding_proposals.c.id == replaces)
                             .values(superseded_at=now))
            conn.execute(finding_proposals.insert().values(
                participant_id=participant["id"], created_at=now, **w))
        conn.execute(findings.update().where(
            findings.c.id.in_(ids), findings.c.suggested_at.is_not(None),
            findings.c.suggested_at.is_distinct_from(findings.c.suggested_imported_at),
        ).values(suggested_imported_at=findings.c.suggested_at))
    return {"suggested": len(writes), "unchanged": unchanged,
            "participant": {k: participant[k] for k in ("id", "label", "role")}}


def withdraw_participant(
    engine: sa.Engine, cycle: int | str, by: str, reason: str, *, project: str | None = None,
) -> dict:
    """Withdraw a counter participant of an OPEN cycle (triage lanes §2.1) →
    {cycle_id, participant: {id, label, role}, withdrawn_at}.

    `by` = the counter's label, `reason` required. A withdrawn participant
    is no longer a voice (§4.1); its rows stay as history and its label
    stays taken — a later submission under it is refused. The coordinator
    is never withdrawn; an unknown or already withdrawn label is refused.
    Locks: the cycle row."""
    where = "withdraw_participant"
    by = _required_text(by, "by", where)
    reason = _required_text(reason, "reason", where)
    now = _now()
    with engine.begin() as conn:
        cycle_id, _project = _resolve_cycle(conn, project, cycle)
        cycle_row = _lock_open_cycle(conn, cycle_id)
        _require_imported(cycle_row, where)
        participants = _participants(conn, cycle_id)
        match = next((p for p in participants
                      if p["role"] == PARTICIPANT_COUNTER and p["label"] == by), None)
        if match is None:
            if _coordinator(participants, cycle_row, where)["label"] == by:
                raise ValueError(
                    f"{where}: {by!r} is the coordinator of triage cycle {cycle_row['code']} "
                    "— the coordinator is never withdrawn")
            raise ValueError(
                f"{where}: no counter participant {by!r} in triage cycle {cycle_row['code']}")
        if match["withdrawn_at"] is not None:
            raise _withdrawn_refusal(match, cycle_row, where)
        conn.execute(triage_participants.update().where(triage_participants.c.id == match["id"])
                     .values(withdrawn_at=now, withdrawn_reason=reason))
    return {"cycle_id": cycle_id,
            "participant": {k: match[k] for k in ("id", "label", "role")},
            "withdrawn_at": _json_safe(now)}


# ── verifications (triage lanes §2.4) ────────────────────────────────────────

# verify_finding's `changes`: the findings column a field moves → its card
# key and its full name, as record_findings spells them (_FINDING_SPELLINGS).
_VERIFIED_FIELDS: dict[str, tuple[str, ...]] = {
    field: _FINDING_SPELLINGS[field] for field in ("impact", "reachability", "evidence")
}
_CARD_KEY = {"impact": "S", "reachability": "O", "evidence": "E"}


def _card_value(field: str, value):
    return _o_value(value) if field == "reachability" else value


def _live_finding(conn: sa.Connection, cycle_id: int, seq: int) -> sa.RowMapping | None:
    return conn.execute(sa.select(findings).where(
        findings.c.cycle_id == cycle_id, findings.c.seq == seq, findings.c.deleted_at.is_(None))
    ).mappings().first()


def verify_finding(
    engine: sa.Engine,
    cycle: int | str,
    key,
    result: str,
    text: str,
    verified_by: str,
    *,
    evidence: str | None = None,
    changes: Mapping | None = None,
    reason: str | None = None,
    project: str | None = None,
) -> dict:
    """Record a verification of one finding of an OPEN cycle (triage lanes
    §2.4) → {cycle_id, finding: 'K-<n>', verification_id, changed: {S|O|E:
    {from, to}}, class_rec, override_kept: ['K-<n>'] or [], decided_before:
    ['K-<n>'] or [], stale: n}.

    `key` = 'K-<n>' or the seq; `result` one of VERIFICATION_RESULTS; `text`
    (what was checked and found) and `verified_by` (≤ 200) required;
    `evidence` = the red test's path or the code reference (≤ 500);
    `changes` = {S|impact?, O|reachability?, E|evidence?} the values the
    verification establishes (either spelling of a field, never both — as
    record_findings) — a value equal to the current one is not a change;
    `reason` (more than whitespace) is required when any field changes. One
    transaction, its timestamp taken under the cycle lock (so the event
    order of the ledger is the order of its writes): the row is appended (each
    changed field with its _from / _to); the finding's S / O / E are
    updated and class_rec re-derived (rubric.classify) — an override is
    kept and the finding listed under override_kept when the derived class
    changed under it; every live current proposal row of the finding,
    the coordinator's included, becomes stale (`stale` counts the rows
    marked now); a decision already recorded is NOT changed — the finding is
    listed under decided_before and the export marks it. Locks: the cycle
    row, then the finding row."""
    where = "verify_finding"
    seq = _seq_of_key(key)
    result = _enum(result, VERIFICATION_RESULTS, "result", where)
    text = _required_text(text, "text", where)
    verified_by = _required_text(verified_by, "verified_by", where)
    evidence = _optional_text(evidence, "evidence", where) or None
    reason = _optional_text(reason, "reason", where) or None
    wanted = {} if changes is None else _canonical(changes, _VERIFIED_FIELDS, f"{where}: changes")
    targets = {
        field: _reachability(value, where) if field == "reachability"
        else _level(value, f"{_CARD_KEY[field]} ({field})", where)
        for field, value in wanted.items()
    }
    ensure_fits(finding_verifications, {"verified_by": verified_by, "evidence": evidence},
                {"verified_by": f"{where}: verified_by", "evidence": f"{where}: evidence"})
    with engine.begin() as conn:
        cycle_id, _project = _resolve_cycle(conn, project, cycle)
        _lock_open_cycle(conn, cycle_id)
        now = _now()
        found = _live_finding(conn, cycle_id, seq)
        if found is None or not lock_row(conn, findings, found["id"]):
            raise ValueError(f"{where}: no live finding K-{seq} in this cycle")
        row = _live_finding(conn, cycle_id, seq)
        changed = {f: (row[f], v) for f, v in targets.items() if row[f] != v}
        if changed:
            _required_text(reason, "reason", where, why=(
                "the verification changes " + ", ".join(_CARD_KEY[f] for f in changed)
                + f" of K-{seq}"))
        pairs = {}
        for field, (old, new) in changed.items():
            pairs[f"{field}_from"], pairs[f"{field}_to"] = old, new
        verification_id = conn.execute(finding_verifications.insert().values(
            finding_id=row["id"], result=result, text=text, evidence=evidence,
            verified_by=verified_by, change_reason=reason, created_at=now, **pairs,
        )).inserted_primary_key[0]
        class_rec = row["class_rec"]
        if changed:
            values = {f: new for f, (_old, new) in changed.items()}
            class_rec = rubric.classify(_card_fields({**row, **values}))
            conn.execute(findings.update().where(findings.c.id == row["id"]).values(
                class_rec=class_rec, updated_at=now, **values))
        stale = conn.execute(finding_proposals.update().where(
            finding_proposals.c.finding_id == row["id"],
            finding_proposals.c.deleted_at.is_(None),
            finding_proposals.c.superseded_at.is_(None),
            finding_proposals.c.stale_since.is_(None),
        ).values(stale_since=now)).rowcount
    label = f"K-{seq}"
    return {
        "cycle_id": cycle_id, "finding": label, "verification_id": verification_id,
        "changed": {_CARD_KEY[f]: {"from": _card_value(f, old), "to": _card_value(f, new)}
                    for f, (old, new) in changed.items()},
        "class_rec": class_rec,
        "override_kept": [label] if row["class_override"] and class_rec != row["class_rec"]
        else [],
        "decided_before": [label] if row["decision"] is not None else [],
        "stale": stale,
    }


# ── dependencies (triage lanes §2.5) ─────────────────────────────────────────

_DEPENDENCY_SPELLINGS: dict[str, tuple[str, ...]] = {
    "first": ("first",), "opt": ("opt",), "then": ("then",), "effect": ("effect",),
    "why": ("why",), "text": ("text",),
}


def _parse_dependencies(dependencies, where: str) -> list[dict]:
    """The input of set_dependencies expanded to pairs {first, opt, then,
    effect, why, text} (first / then as seqs), checked for everything that
    needs no database: shape, required keys, effect, first ≠ then, a pair
    listed twice, a loop of the moot graph."""
    if not isinstance(dependencies, list):
        raise ValueError(f"{where}: dependencies must be a list ([] clears the cycle's set)")  # noqa: TRY004 — every refusal is a ValueError
    pairs: list[dict] = []
    seen: set[tuple] = set()
    for i, raw in enumerate(dependencies):
        at = f"{where}: dependencies[{i}]"
        d = _canonical(raw, _DEPENDENCY_SPELLINGS, at)
        missing = [k for k in _DEPENDENCY_SPELLINGS if k not in d]
        if missing:
            raise ValueError(f"{at}: {', '.join(missing)} required")
        first = _seq_of_key(d["first"])
        opt = _required_text(d["opt"], "opt (the triggering variant)", at)
        effect = _enum(d["effect"], DEPENDENCY_EFFECTS, "effect", at)
        why = _required_text(d["why"], "why", at)
        text = _required_text(d["text"], "text", at)
        thens = d["then"]
        if not isinstance(thens, list) or not thens:
            raise ValueError(f"{at}: then must be a non-empty list of 'K-<n>'")
        for raw_then in thens:
            then = _seq_of_key(raw_then)
            if then == first:
                raise ValueError(f"{at}: K-{first} cannot depend on itself")
            pair = (first, opt, then)
            if pair in seen:
                raise ValueError(f"{at}: K-{first} ({opt}) → K-{then} is listed twice")
            seen.add(pair)
            pairs.append({"first": first, "opt": opt, "then": then, "effect": effect,
                          "why": why, "text": text})
    loop = triage_derive.moot_cycle(pairs)
    if loop is not None:
        raise ValueError(f"{where}: moot dependencies form a loop: {triage_derive.loop_text(loop)}")
    return pairs


def _auto_dependency_ids(row: Mapping) -> set[int]:
    """The dependency rows an automatic note rests on (its basis reference,
    auto_basis_ref)."""
    ref = json.loads(row["decision_basis_ref"] or "{}")
    return {int(source["id"]) for source in ref.get("dependencies", [])}


def set_dependencies(
    engine: sa.Engine,
    cycle: int | str,
    dependencies: list[dict],
    recorded_by: str,
    *,
    project: str | None = None,
) -> dict:
    """Replace the dependency set of an OPEN cycle (triage lanes §2.5) →
    {cycle_id, dependencies: n live pairs, added: n, removed: n,
    auto_reverted: ['K-<n>'…]}.

    FULL REPLACE: `dependencies` = [{first, opt, then: ['K-<n>'…], effect,
    why, text}] ([] clears), expanded to one pair per `then`; first / then
    'K-<n>' or seqs, opt the triggering variant (a live option of first),
    effect 'moot' | 'info', why (shown before the choice) and text (shown
    once triggered) required; `recorded_by` required (≤ 200). Refused, with
    nothing written: a finding that is not live in this cycle, first =
    then, an option that is not first's, a pair listed twice, a loop of the
    moot graph (named). A live row identical to a wanted pair (first, opt,
    then, effect, why, text) is kept; every other live row of the cycle is
    soft-deleted and the missing pairs inserted. A pair re-sent with the
    same first, opt, then and effect but another why or text is the same
    dependency: its new row replaces the old one in the basis of every
    automatic note resting on it. In the same transaction every automatic
    note (decision basis 'auto') resting on a row this call removes returns
    to undecided when none of its remaining sources still acts
    (_end_auto_notes, D3) — listed in auto_reverted. Locks: the cycle row."""
    where = "set_dependencies"
    recorded_by = _required_text(recorded_by, "recorded_by", where)
    ensure_fits(finding_dependencies, {"recorded_by": recorded_by},
                {"recorded_by": f"{where}: recorded_by"})
    pairs = _parse_dependencies(dependencies, where)
    now = _now()
    with engine.begin() as conn:
        cycle_id, _project = _resolve_cycle(conn, project, cycle)
        _lock_open_cycle(conn, cycle_id)
        rows = _live_findings(conn, cycle_id)
        live = {r["seq"]: r for r in rows}
        options = _live_options(conn, [r["id"] for r in rows])
        wanted = set()
        for p in pairs:
            at = f"{where}: K-{p['first']} ({p['opt']}) → K-{p['then']}"
            for seq in (p["first"], p["then"]):
                if seq not in live:
                    raise ValueError(f"{at}: no live finding K-{seq} in this cycle")
            keys = [o["key"] for o in options[live[p["first"]]["id"]]]
            if p["opt"] not in keys:
                raise ValueError(
                    f"{at}: {p['opt']!r} is not an option of K-{p['first']}"
                    + (f" (options: {', '.join(keys)})" if keys else " (it has no options)"))
            wanted.add((live[p["first"]]["id"], p["opt"], live[p["then"]]["id"], p["effect"],
                        p["why"], p["text"]))
        existing = conn.execute(sa.select(finding_dependencies).where(
            finding_dependencies.c.cycle_id == cycle_id,
            finding_dependencies.c.deleted_at.is_(None))).mappings().all()

        def identity(r: Mapping) -> tuple:
            return (r["first_finding_id"], r["trigger_opt"], r["then_finding_id"], r["effect"],
                    r["why"], r["text"])

        kept = {identity(r): r["id"] for r in existing if identity(r) in wanted}
        removed = [r for r in existing if identity(r) not in kept]
        if removed:
            conn.execute(finding_dependencies.update().where(
                finding_dependencies.c.id.in_([r["id"] for r in removed])).values(deleted_at=now))
        added: dict[tuple, int] = {}
        for first_id, opt, then_id, effect, why, text in sorted(wanted - set(kept)):
            added[(first_id, opt, then_id, effect)] = conn.execute(
                finding_dependencies.insert().values(
                    cycle_id=cycle_id, first_finding_id=first_id, trigger_opt=opt,
                    then_finding_id=then_id, effect=effect, why=why, text=text,
                    recorded_by=recorded_by, created_at=now,
                )).inserted_primary_key[0]
        reworded = {r["id"]: added[identity(r)[:4]] for r in removed if identity(r)[:4] in added}
        _move_auto_sources(conn, rows, reworded, now)
        reverted = _end_auto_notes(
            conn, cycle_id, now, removed={r["id"] for r in removed} - set(reworded))
    return {"cycle_id": cycle_id, "dependencies": len(wanted), "added": len(added),
            "removed": len(removed), "auto_reverted": reverted}


def _move_auto_sources(conn: sa.Connection, rows: list[Mapping], moved: Mapping[int, int],
                       now: datetime) -> None:
    """Point every automatic note of `rows` that rests on a dependency row
    of `moved` {old row id: new row id} at the new row, keeping the source
    state it observed — a reworded pair is the same dependency (§2.5)."""
    if not moved:
        return
    for r in rows:
        if known_basis(r) != "auto" or not _auto_dependency_ids(r) & set(moved):
            continue
        sources = json.loads(r["decision_basis_ref"])["dependencies"]
        ref = auto_basis_ref([{**s, "id": moved.get(int(s["id"]), int(s["id"]))}
                              for s in sources])
        conn.execute(findings.update().where(findings.c.id == r["id"])
                     .values(decision_basis_ref=ref, updated_at=now))


# ── annotations of the exchange round (triage lanes §2.3) ────────────────────

_ANNOTATION_SPELLINGS: dict[str, tuple[str, ...]] = {
    "difference": ("difference",), "exchange": ("exchange",), "same_fix": ("same_fix",),
    "spot": ("spot",),
}
_ANNOTATION_COLUMNS = {"difference": "difference", "exchange": "exchange_note",
                       "same_fix": "same_fix_note"}


def annotate_findings(
    engine: sa.Engine,
    cycle: int | str,
    annotations: dict[str, dict],
    by: str,
    *,
    project: str | None = None,
) -> dict:
    """The coordinator's annotations of findings of an OPEN cycle (triage
    lanes §2.3), atomically → {cycle_id, annotated: n, spot: 'K-<n>' | None
    (the cycle's spot check after the call)}.

    `annotations` = {'K-<n>' | seq: {difference?, exchange?, same_fix?,
    spot?}}: difference (one sentence on what separates the positions; its
    author `by`, required, ≤ 200, is stored with it), exchange (the outcome
    of the exchange round), same_fix (the "same fix as K-n" marker, ≤ 300)
    — each a string, "" clears it — and spot (true / false: the one agreed
    finding shown expanded). An omitted key is unchanged; an entry with no
    key, an unknown key, a finding not live in the cycle, a finding
    addressed twice or a second live spot check in the cycle (clear the
    other one in the same call) refuses the whole call. Locks: the cycle
    row."""
    where = "annotate_findings"
    by = _required_text(by, "by", where)
    ensure_fits(findings, {"difference_by": by}, {"difference_by": f"{where}: by"})
    if not isinstance(annotations, Mapping) or not annotations:
        raise ValueError(f"{where}: annotations must be a non-empty object keyed by 'K-<n>' or seq")
    parsed: dict[int, dict] = {}
    for key, raw in annotations.items():
        at = f"{where}: annotations[{key!r}]"
        seq = _seq_of_key(key)
        if seq in parsed:
            raise ValueError(f"{at}: K-{seq} is addressed twice")
        entry = _canonical(raw, _ANNOTATION_SPELLINGS, at)
        if not entry:
            raise ValueError(f"{at}: nothing to annotate (difference, exchange, same_fix, spot)")
        values: dict = {}
        for name, column in _ANNOTATION_COLUMNS.items():
            if name in entry:
                text = entry[name]
                if not isinstance(text, str):
                    raise ValueError(f"{at}: {name} must be a string (\"\" clears it)")
                values[column] = text or None
        if "difference" in values:
            values["difference_by"] = by if values["difference"] is not None else None
        if "spot" in entry:
            values["spot_check"] = _flag(entry["spot"], "spot", at)
        ensure_fits(findings, values, {"same_fix_note": f"{at}: same_fix"})
        parsed[seq] = values
    now = _now()
    with engine.begin() as conn:
        cycle_id, _project = _resolve_cycle(conn, project, cycle)
        _lock_open_cycle(conn, cycle_id)
        live = {r["seq"]: r for r in _live_findings(conn, cycle_id)}
        missing = sorted(seq for seq in parsed if seq not in live)
        if missing:
            raise ValueError(f"{where}: no live finding {', '.join(f'K-{s}' for s in missing)} "
                             "in this cycle")
        spots = sorted(seq for seq, r in live.items()
                       if parsed.get(seq, {}).get("spot_check", r["spot_check"]))
        if len(spots) > 1:
            raise ValueError(
                f"{where}: at most one spot check per cycle, got "
                + ", ".join(f"K-{s}" for s in spots)
                + " — clear the other one (spot: false) in the same call")
        for seq, values in parsed.items():
            conn.execute(findings.update().where(findings.c.id == live[seq]["id"])
                         .values(updated_at=now, **values))
    return {"cycle_id": cycle_id, "annotated": len(parsed),
            "spot": f"K-{spots[0]}" if spots else None}


# ── decision text / acceptance / cycle update (#930, triage lanes §6) ───────

# The decision text's words come from the string table of every shipped
# language (dct.workflows.triage_strings, #991): decision labels, the
# no-decision label, the prefill prefix, the variant and note words, and the
# version 2 page, accepted and auto words — so a text in any language
# parses, Polish texts written before the table included. The header line
# ("Triage <topic> (<project>) — … (<stamp>), rubric v<n>:") is matched by
# shape; it is skipped before the first card line.
_TEXT_HEADER = re.compile(r"Triage\b.*:")
_TEXT_CARD = re.compile(r"[Kk]-([0-9]+)\s*:\s*(.*)")
_TEXT_SEGMENT = " · "
_TEXT_ANNOTATION = re.compile(r"\s*\[[^\]]*\]")
_TEXT_BRACKET = re.compile(r"\[([^\]]*)\]")
_TEXT_SOURCE = re.compile(r"[Kk]-([0-9]+)\s*\(([^()]*)\)")
# What follows `<page word>:` on the page line of a version 2 text (§6.1).
_PAGE_VERSION = re.compile(r"v([0-9]+)\s+(\S+)", re.IGNORECASE)
_PAGE_DIGEST = re.compile(r"[0-9a-f]{64}")


def _note_split(rest: str) -> tuple[str, str | None]:
    """(head, note) at the EARLIEST ` · <note word>:` of any language; the
    note keeps everything after it (one leading space dropped)."""
    hits = [(rest.find(sep), sep) for sep in
            (f"{_TEXT_SEGMENT}{word}:" for word in triage_strings.text_words("text.notes"))]
    hits = [(at, sep) for at, sep in hits if at >= 0]
    if not hits:
        return rest, None
    at, sep = min(hits)
    return rest[:at], rest[at + len(sep):].removeprefix(" ") or None


def _words(key: str) -> str:
    return "|".join(re.escape(w) for w in triage_strings.text_words(key))


def _variant_pattern() -> re.Pattern:
    return re.compile(rf"({_words('text.variant')}) \(([^()]*)\)", re.IGNORECASE)


def _page_digest(line: str, rest: str, where: str) -> str:
    """The digest of a version 2 page line `<page word>: v2 <digest>`."""
    m = _PAGE_VERSION.fullmatch(rest.strip())
    if m is None:
        raise ValueError(f"{where}: a page line is '<page word>: v2 <digest>', got {line!r}")
    if m.group(1) != "2":
        raise ValueError(f"{where}: page version v{m.group(1)} is not one this dct reads (v2)")
    digest = m.group(2).lower()
    if not _PAGE_DIGEST.fullmatch(digest):
        raise ValueError(f"{where}: {m.group(2)!r} is not a page digest (64 hex digits)")
    return digest


def _auto_sources(listed: str, seq: int, options: Mapping[int, list[str]], mark: str,
                  where: str) -> list[dict]:
    """The sources an automatic note names, [{first: 'K-<a>', opt}] in text
    order — each a card of the cycle other than the line's own, with one of
    its options, named once."""
    items = [item.strip() for item in listed.split(",")] if listed.strip() else []
    if not items:
        raise ValueError(f"{where}: [{mark}] names no source — '[<auto word> K-<n> (<k>), …]'")
    sources: list[dict] = []
    seen: set[tuple[int, str]] = set()
    for item in items:
        m = _TEXT_SOURCE.fullmatch(item)
        if m is None:
            raise ValueError(f"{where}: {item!r} in [{mark}] is not 'K-<n> (<k>)'")
        first, opt = int(m.group(1)), m.group(2)
        if first not in options:
            raise ValueError(f"{where}: [{mark}] names K-{first}, no card of this cycle")
        if first == seq:
            raise ValueError(f"{where}: [{mark}] names K-{seq} itself")
        if opt not in options[first]:
            raise ValueError(f"{where}: [{mark}] names K-{first} ({opt}), not an option of K-{first}")
        if (first, opt) in seen:
            raise ValueError(f"{where}: [{mark}] names K-{first} ({opt}) twice")
        seen.add((first, opt))
        sources.append({"first": f"K-{first}", "opt": opt})
    return sources


def _mark_patterns() -> tuple[frozenset[str], re.Pattern]:
    """(the accepted words case-folded, the automatic-note pattern) of every
    shipped language."""
    return (frozenset(w.casefold() for w in triage_strings.text_words("text.accepted")),
            re.compile(rf"({_words('text.auto')})(?:\s+(.*))?", re.IGNORECASE | re.DOTALL))


def _line_marks(marks: list[str], seq: int, options: Mapping[int, list[str]],
                patterns: tuple[frozenset[str], re.Pattern], where: str) -> dict | None:
    """The version 2 annotations of one card line → {"accepted": True} or
    {"auto": [sources]} or None; every other bracket is display only."""
    accepted_words, auto_re = patterns
    out: dict = {}
    for raw in marks:
        mark = raw.strip()
        if mark.casefold() in accepted_words:
            kind, value = "accepted", True
        elif (auto := auto_re.fullmatch(mark)) is not None:
            kind, value = "auto", _auto_sources(auto.group(2) or "", seq, options, mark, where)
        else:
            continue
        if kind in out:
            raise ValueError(f"{where}: [{mark}] is given twice")
        out[kind] = value
    if len(out) > 1:
        raise ValueError(f"{where}: a line is an accepted position or an automatic note, not both")
    return out or None


def parse_decision_batch(text: str, *, cards: list[dict]) -> dict:
    """Parse the page's generated decision text ("Text to paste") →
    {"decisions": {"K-<n>": {dec, opt, note}}, "skipped": ["K-<n>"…],
    "skipped_opts": {"K-<n>": opt or None}, "prefill_line": str | None,
    "page_digest": str | None, "annotations": {"K-<n>": {line, accepted:
    True} | {line, auto: [{first: 'K-<a>', opt}]}}} — a pure function, the
    one parser of that text (decide_findings_from_text, the CLI and MCP
    adapters; parse_decision_text returns only its decisions).

    Grammar (frozen, #930 §8), line by line (\\n, \\r\\n, \\r or any other
    str.splitlines boundary; trailing whitespace of a line ignored; blank
    lines skipped):
    - before the first card line, a header line `Triage … :` and a line
      starting with a prefill prefix (`Starting point:`, `Punkt wyjścia:` —
      text.prefill_prefix of any language) are skipped (each at most once,
      the header first); the latter is returned verbatim (stripped) as
      `prefill_line` (K-40: it proves the form was seeded from proposals,
      not who wrote each note), None without one;
    - version 2 (triage lanes §6.1): after them, still before the first
      card line, at most one page line `<page word>: v2 <digest>`
      (text.page of any language — `Page`, `Strona` — case-insensitive;
      the digest 64 hex digits, returned lower-cased as `page_digest`).
      Without it the text is version 1: `page_digest` None, `annotations`
      {} — no bracket is interpreted;
    - every other non-blank line is a card line
      `K-<n>: <label>[ · <variant word> (<k>)][ [annotation]…][ · <note word>: <note>]`
      — words of any shipped language (`variant` / `wariant`, `notes` /
      `uwagi`).
      K-<n> is canonicalised (K-01 = K-1) and must name a card of `cards`
      (the export's cards: `id`, `opts[].k`); a card addressed twice is
      refused. <label> is a decision label of any shipped language or a
      canonical token fix / verify / backlog / reject / note / discuss —
      case-insensitive, with → / -> / — / – / "/" interchangeable as
      separators and whitespace collapsed. The variant (optional) must be an
      option key of that card. Bracketed annotations before the note are
      display only, except in a version 2 text `[<accepted word>]` (the
      line takes one of the finding's positions) and `[<auto word> K-<a>
      (<k>), …]` (an automatic note resting on those sources: cards of the
      cycle other than the line's own, each with one of its options, named
      once; the line's decision must be note) — words of any language,
      case-insensitive; one of them per line, each at most once; returned
      in `annotations` with the 1-based line number. The note is
      everything after the EARLIEST note separator of any language with
      one leading space dropped — brackets, `·` and a repeated separator
      inside it kept verbatim; an empty note is None.
    - K-31: a card line whose label is the no-decision label of any
      language ("— (no decision)", "— (brak decyzji)" — the page's
      undecided card) with an empty note is NOT decided: listed in
      `skipped` (in text order) with its variant in `skipped_opts`, absent
      from `decisions` — decide_findings_from_text keeps the card's stored
      state, except an automatic note in a version 2 text, which the line
      ends (§6.1). Its key,
      duplicates and variant are still validated. The same line WITH a
      non-empty note, or with a version 2 annotation, refuses the whole
      text (the owner wrote a comment without choosing a decision).
    - #1150: a line before the first card line that starts with
      `[<preview word>]` (text.preview of any language, case-insensitive —
      the header of a layout preview's text) refuses the whole text, saying
      it comes from a preview.
    Any other non-blank line, a malformed card or page line, an unknown
    K-<n> or option, or a text without a card line (empty, header only) →
    ValueError naming the 1-based line. A text of skipped lines only is
    valid: decisions = {}. A card not mentioned is in neither list.
    #932: when the text's first non-blank line holds a `K-<n>:` after a
    colon, a refusal also names the likely cause (the text lost
    its line breaks — paste it as a chat message); the text is never
    repaired. A text of ONE non-blank line whose card line's note holds
    the `K-<n>:` of ANOTHER card of `cards` (any spelling a card line
    accepts) is refused that way too: it is a joined text whose first
    note swallowed the other cards. A note naming a card outside the
    cycle or the line's own card, and a text of several lines, parse as
    before."""
    try:
        return _parse_decision_lines(text, cards)
    except ValueError as exc:
        if not _lost_line_breaks(text):
            raise
        raise ValueError(f"{exc} {_LOST_LINE_BREAKS_HINT}") from exc


_PREVIEW_REFUSAL = (
    "this text comes from a layout preview of the triage page (`dct triage page "
    "--preview`), which records nothing — build the page without --preview, publish it "
    "and paste the text it generates; nothing was recorded")
_LOST_LINE_BREAKS_HINT = (
    "— the first line holds further 'K-<n>:' entries, so the text probably lost its "
    "line breaks (a dialog's free-text field joins lines): paste the page's text as an "
    "ordinary chat message")
_TEXT_MARKER = re.compile(r"[Kk]-([0-9]+)\s*:")


def _lost_line_breaks(text) -> bool:
    if not isinstance(text, str):
        return False
    first = next((line.strip() for line in text.splitlines() if line.strip()), "")
    # A header line ends in ':' and a card line starts with 'K-<n>:', so a
    # marker after a colon continues an earlier line; one after a bullet does not.
    return any(":" in first[:m.start()] for m in _TEXT_MARKER.finditer(first))


def _parse_decision_lines(text: str, cards: list[dict]) -> dict:
    if not isinstance(text, str):
        raise ValueError(f"decision text must be a string, got {type(text).__name__}")  # noqa: TRY004 — every refusal is a ValueError
    options: dict[int, list[str]] = {}
    for card in cards:
        m = _SEQ_KEY.fullmatch(str(card.get("id", "")))
        if m is None:
            raise ValueError(f"cards: card id {card.get('id')!r} is not 'K-<n>'")
        options[int(m.group(1))] = [o["k"] for o in card.get("opts") or []]
    vocabulary = triage_strings.vocabulary()
    variant_re = _variant_pattern()
    page_re = re.compile(rf"({_words('text.page')})\s*:(.*)", re.IGNORECASE)
    preview_re = re.compile(rf"\[\s*(?:{_words('text.preview')})\s*\]", re.IGNORECASE)
    patterns = _mark_patterns()
    decisions: dict[str, dict] = {}
    skipped: list[str] = []
    skipped_opts: dict[str, str | None] = {}
    annotations: dict[str, dict] = {}
    prefill_line: str | None = None
    page_digest: str | None = None
    header_seen = prefill_seen = False
    one_line = sum(1 for raw in text.splitlines() if raw.strip()) == 1
    for number, raw in enumerate(text.splitlines(), start=1):
        line = raw.rstrip()
        stripped = line.lstrip()
        if not stripped:
            continue
        where = f"line {number}"
        card = _TEXT_CARD.fullmatch(stripped)
        first = not decisions and not skipped
        if card is None:
            if first and preview_re.match(stripped):
                raise ValueError(f"{where}: {_PREVIEW_REFUSAL}")
            if first and page_digest is None:
                if not header_seen and not prefill_seen and _TEXT_HEADER.fullmatch(stripped):
                    header_seen = True
                    continue
                if not prefill_seen and stripped.startswith(
                        triage_strings.text_words("text.prefill_prefix")):
                    prefill_seen = True
                    prefill_line = stripped
                    continue
                if (page := page_re.fullmatch(stripped)) is not None:
                    page_digest = _page_digest(stripped, page.group(2), where)
                    continue
            raise ValueError(
                f"{where}: not a decision line — expected 'K-<n>: <decision>"
                f"[ · variant (<k>)][ · notes: <note>]', got {stripped!r}")
        seq = int(card.group(1))
        key = f"K-{seq}"
        where = f"{where} ({key})"
        if seq not in options:
            raise ValueError(f"{where}: no card {key} in this cycle")
        if key in decisions or key in skipped:
            raise ValueError(f"{where}: {key} is addressed twice")
        rest, note = _note_split(card.group(2))
        segments = _TEXT_ANNOTATION.sub("", rest).strip().split(_TEXT_SEGMENT)
        label = segments[0].strip()
        meaning = vocabulary.get(triage_strings.label_key(label))
        undecided = meaning == triage_strings.NO_DECISION
        dec = None if undecided else meaning
        if dec is None and not undecided:
            raise ValueError(
                f"{where}: unknown decision {label!r} (accepted: "
                + ", ".join(triage_strings.decision_labels()) + ")")
        opt = None
        for segment in segments[1:]:
            variant = variant_re.fullmatch(segment.strip())
            if variant is None or opt is not None:
                raise ValueError(
                    f"{where}: unexpected part {segment.strip()!r} — after the decision "
                    "only ' · variant (<k>)', [annotations] and ' · notes: <note>'")
            opt = variant.group(2)
            if opt not in options[seq]:
                raise ValueError(
                    f"{where}: {variant.group(1)} ({opt}) is not an option of {key}"
                    + (f" (options: {', '.join(options[seq])})" if options[seq]
                       else " (it has no options)"))
        marks = None if page_digest is None else _line_marks(
            _TEXT_BRACKET.findall(rest), seq, options, patterns, where)
        if undecided:
            if note is not None:
                raise ValueError(
                    f"{where}: {key} has a note but no decision ({label!r}) "
                    "— choose a decision for it or remove the note; nothing was recorded")
            if marks is not None:
                raise ValueError(
                    f"{where}: {key} carries [{', '.join(marks)}] but no decision ({label!r}) "
                    "— nothing was recorded")
            skipped.append(key)
            skipped_opts[key] = opt
            continue
        if marks is not None and "auto" in marks and dec != "note":
            raise ValueError(
                f"{where}: an automatic note is decided note, got {label!r} — nothing was recorded")
        if one_line and note is not None:
            swallowed = next((int(m.group(1)) for m in _TEXT_MARKER.finditer(note)
                              if int(m.group(1)) in options and int(m.group(1)) != seq), None)
            # No hint here: the note follows this line's own 'K-<n>:', so
            # _lost_line_breaks holds and parse_decision_batch appends it.
            if swallowed is not None:
                raise ValueError(
                    f"{where}: the note of {key} holds 'K-{swallowed}:', another card of "
                    "this cycle, in a one-line text — nothing was recorded")
        decisions[key] = {"dec": dec, "opt": opt, "note": note}
        if marks is not None:
            annotations[key] = {"line": number, **marks}
    if not decisions and not skipped:
        raise ValueError("decision text has no card line ('K-<n>: <decision> …')")
    return {"decisions": decisions, "skipped": skipped, "skipped_opts": skipped_opts,
            "prefill_line": prefill_line, "page_digest": page_digest,
            "annotations": annotations}


def parse_decision_text(text: str, *, cards: list[dict]) -> dict[str, dict]:
    """The decisions of parse_decision_batch only → {"K-<n>": {dec, opt,
    note}} (skipped no-decision lines, the prefill and page lines and the
    annotations are dropped; an all-skipped text gives {})."""
    return parse_decision_batch(text, cards=cards)["decisions"]


def _parse_cards(conn: sa.Connection, cycle_id: int) -> list[dict]:
    """The cycle's live cards as parse_decision_text needs them (id, opts.k)."""
    rows = _live_findings(conn, cycle_id)
    options = _live_options(conn, [r["id"] for r in rows])
    return [{"id": f"K-{r['seq']}", "opts": [{"k": o["key"]} for o in options[r["id"]]]}
            for r in rows]


def _position_holders(snap: Mapping, seq: int, dec: str, opt: str | None) -> dict | None:
    """Who holds the position (dec, opt) on finding `seq` of a
    cycle_snapshot, as triage_derive.derive found it (§4.1) → {proposals:
    [current, not stale row ids], baseline: the coordinator's baseline {dec,
    opt} when the coordinator holds it without a row of its own, else None,
    labels: [voices, the coordinator first, then counters by id], notes:
    [(label, row note)]}; None when no voice holds it."""
    want = (dec, opt or None)
    for position in snap["derived"]["findings"][seq]["positions"]:
        if (position["dec"], position["opt"]) == want:
            return {**position["holders"], "labels": list(position["by"])}
    return None


def _sources_text(sources) -> str:
    return ", ".join(f"K-{first} ({opt})" for first, opt in sorted(sources)) or "none"


def _text_bases(snap: Mapping, batch: Mapping, where: str) -> tuple[dict, list[str]]:
    """The decision bases of a version 2 text checked against the ledger
    (triage lanes §6.1 items 2-4), under the cycle lock → ({seq: (basis,
    basis reference)} for every accepted line and every automatic note to
    record — any other decided line is 'own'; auto_skipped: ['K-<n>'…],
    the automatic notes not applied because the ledger already holds an
    answer whose basis is not auto). Refuses, naming the line, an accepted
    line that is none of the finding's positions and an automatic note that
    does not name exactly the moot sources acting on its finding — acting
    judged on the state the write leaves: a decided line gives its decision
    and variant, except an automatic note the ledger's answer takes over
    (that answer stays), a no-decision line its variant with the decision
    the ledger holds, a finding absent from the text its ledger state."""
    rows = {r["seq"]: r for r in snap["rows"]}
    derived = snap["derived"]["findings"]
    decisions = batch["decisions"]
    answered = {_seq_of_key(key) for key, mark in batch["annotations"].items()
                if "auto" in mark and _holds_an_answer(rows[_seq_of_key(key)])}
    state = {seq: {"opt": r["decision_opt"], "decision": r["decision"]}
             for seq, r in rows.items()}
    for key, d in decisions.items():
        if _seq_of_key(key) not in answered:
            state[_seq_of_key(key)] = {"opt": d["opt"], "decision": d["dec"]}
    for key, opt in batch["skipped_opts"].items():
        seq = _seq_of_key(key)
        state[seq] = {"opt": opt, "decision": rows[seq]["decision"]}
    acting = triage_derive.acting_dependencies(snap["dependencies"], state)
    bases: dict[int, tuple[str, str | None]] = {}
    auto_skipped: list[str] = []
    for key, mark in batch["annotations"].items():
        seq = _seq_of_key(key)
        at = f"{where}: line {mark['line']} ({key})"
        line = decisions[key]
        if mark.get("accepted"):
            holders = _position_holders(snap, seq, line["dec"], line["opt"])
            if holders is None:
                held = "; ".join(f"{_position_text(p['dec'], p['opt'])} by {', '.join(p['by'])}"
                                 for p in derived[seq]["positions"])
                raise ValueError(
                    f"{at}: accepted {_position_text(line['dec'], line['opt'])}, which is not "
                    f"a position of {key} (positions: {held}) — nothing was recorded")
            bases[seq] = ("accepted", accepted_basis_ref(holders["proposals"],
                                                         holders["baseline"]))
            continue
        named = {(_seq_of_key(s["first"]), s["opt"]) for s in mark["auto"]}
        sources = acting.get(seq, [])
        if named != {(d["first"], d["opt"]) for d in sources}:
            raise ValueError(
                f"{at}: the automatic note names {_sources_text(named)}, but the sources "
                f"acting on {key} are {_sources_text((d['first'], d['opt']) for d in sources)}"
                " — nothing was recorded")
        if seq in answered:
            auto_skipped.append(key)
            continue
        bases[seq] = ("auto", auto_basis_ref([{"id": d["id"], **state[d["first"]]}
                                              for d in sources]))
    return bases, auto_skipped


def _holds_an_answer(row: Mapping) -> bool:
    """A decision an automatic note never replaces (§6.1): any recorded
    decision whose basis is not auto, an unknown basis included."""
    return row["decision"] is not None and known_basis(row) != "auto"


def decide_findings_from_text(
    engine: sa.Engine,
    cycle: int | str,
    text: str,
    *,
    decided_by: str,
    decision_source: str,
    project: str | None = None,
) -> dict:
    """Record the OWNER's decisions pasted as the page's decision text →
    {decided: n, undecided: [seq…], parsed: n, skipped: ['K-<n>'…],
    auto_skipped: ['K-<n>'…], auto_reverted: ['K-<n>'…]}.

    `cycle` = id, or code with `project` (resolve_cycle). The text is parsed
    (parse_decision_batch, against the cycle's live cards read first)
    BEFORE the write transaction — a parse error, a layout preview's text
    included (#1150), writes and locks nothing;
    the entries are then validated again and written in ONE transaction
    under the cycle lock through the step decide_findings uses
    (_decide_locked: same stamp, provenance, K-2 refusal and atomicity —
    the first invalid entry refuses the whole batch). Only the findings the
    text decides are changed: a no-decision line without a note is
    skipped (K-31, listed in `skipped`, its stored decision kept — except
    an automatic note in a version 2 text, below); a text of
    skipped lines only still locks and checks the open cycle, then writes
    nothing (decided 0). The text's starting-point line, when present, is
    stored verbatim in decision_text_origin of every finding it decides
    (K-40 — never in decision_note / decision_source; a later decision
    without it resets the field to NULL). `parsed` counts the decided
    lines, `undecided` is the post-write state. decided_at is taken under
    the cycle lock.

    Version 1 text (no page line) keeps its exact meaning: no annotation is
    read and the basis stays unknown (NULL). Version 2 text (triage lanes §6.1), in
    the same transaction: refused while the cycle holds a proposal an older
    client wrote (refuse_legacy_writes), and unless the page digest equals
    the cycle's current triage digest (decisions are outside it, so a
    second partial paste of one page stays valid); an [accepted] line is
    recorded with basis 'accepted' and the rows (and baseline) of that
    position, refused when it is none of the finding's positions; an
    automatic note with basis 'auto' and, per source, the dependency row
    and the source's observed variant and decision — refused unless it
    names exactly the acting moot sources and is decided note — but never
    over an answer the ledger holds with another basis (listed in
    `auto_skipped`, not written); every other decided line with basis
    'own'. A no-decision line of a version 2 text on a finding holding an
    automatic note addresses that finding (the page writes a line for every
    card, so the page no longer notes it): the note ends, also in a text
    that decides nothing. `auto_reverted`: findings whose automatic note
    this text ended, that way or by a decision on one of their sources
    (_decide_locked), by seq. Locks: as decide_findings."""
    where = "decide_findings_from_text"
    stamp = _decision_stamp(decided_by, decision_source, where)
    with engine.connect() as conn:
        cycle_id, _project = _resolve_cycle(conn, project, cycle)
        cards = _parse_cards(conn, cycle_id)
    batch = parse_decision_batch(text, cards=cards)
    decisions = dict(batch["decisions"])
    stamp["decision_text_origin"] = batch["prefill_line"]
    bases: dict = {}
    auto_skipped: list[str] = []
    unnoted: list[Mapping] = []
    with engine.begin() as conn:
        _lock_open_cycle(conn, cycle_id)
        now = _now()
        if batch["page_digest"] is not None:
            snap = cycle_snapshot(conn, cycle_id, where=where)
            refuse_legacy_writes(snap, where)
            current = snap["export"]["digest"]
            if batch["page_digest"] != current:
                raise ValueError(
                    f"{where}: the cycle changed since this page was built (page digest "
                    f"{batch['page_digest']}, now {current}) — rebuild the page; nothing "
                    "was recorded")
            bases, auto_skipped = _text_bases(snap, batch, where)
            for key in auto_skipped:
                del decisions[key]
            skipped = {_seq_of_key(key) for key in batch["skipped"]}
            unnoted = [r for r in snap["rows"]
                       if r["seq"] in skipped and known_basis(r) == "auto"]
        ended = [_return_to_undecided(conn, r, now) for r in unnoted]
        if decisions:
            out = _decide_locked(conn, cycle_id, decisions, stamp, now, bases=bases,
                                 default_basis="own" if batch["page_digest"] else None)
        else:
            out = {"decided": 0, "undecided": _undecided(conn, cycle_id), "auto_reverted": []}
        out["auto_reverted"] = sorted([*ended, *out["auto_reverted"]], key=_seq_of_key)
    return {**out, "parsed": len(batch["decisions"]), "skipped": batch["skipped"],
            "auto_skipped": auto_skipped}


def accept_suggestions(
    engine: sa.Engine,
    cycle: int | str,
    *,
    expected_digest: str,
    decided_by: str,
    decision_source: str,
    expected_by: str | None = None,
    overwrite: bool = False,
    project: str | None = None,
) -> dict:
    """The OWNER's explicit bulk acceptance of the agreed positions
    (triage lanes §6.2, D1, D8) → {decided: n, undecided: [seq…],
    incomplete: ['K-<n>'…], not_agreed: ['K-<n>'…], already_decided:
    ['K-<n>'…], auto_reverted: ['K-<n>'…]}.

    `cycle` = id, or code with `project` (resolve_cycle). Addresses exactly
    the live findings that are agreed (every voice of the cycle holds the
    one position, §4.1) and writes that position with basis 'accepted' and
    the rows (and baseline) holding it; note = the accepted-proposal prefix
    in the CYCLE's language naming those voices, then each proposer's note
    marked with its label (triage_strings.accepted_note). Every other live
    finding is left alone and listed once: `incomplete` (not every counter
    voice has a current answer) or `not_agreed` (complete, several
    positions). Bound to the page the owner saw: `expected_digest`
    (required — the digest of the export the published page was built
    from) must equal the cycle's triage digest recomputed under the cycle
    lock; `expected_by` (optional extra check) = the label of the cycle's
    one counter voice. Refused, nothing written: an open cycle holding a
    proposal an older client wrote (refuse_legacy_writes), a digest or
    expected_by mismatch, no agreed finding, an agreed finding already
    decided unless `overwrite` (then replaced and still listed in
    already_decided), any decide_findings refusal. One transaction under the
    cycle lock through the decide_findings step (_decide_locked: stamp,
    provenance, K-2 refusal, atomicity, the end of automatic notes),
    decided_at taken under that lock. Locks: as decide_findings."""
    where = "accept_suggestions"
    expected_digest = _required_text(expected_digest, "expected_digest", where)
    if expected_by is not None:
        expected_by = _required_text(expected_by, "expected_by", where)
    if not isinstance(overwrite, bool):
        raise ValueError(f"{where}: overwrite must be true or false, got {overwrite!r}")  # noqa: TRY004 — every refusal is a ValueError
    stamp = _decision_stamp(decided_by, decision_source, where)
    with engine.begin() as conn:
        cycle_id, _project = _resolve_cycle(conn, project, cycle)
        cycle_row = _lock_open_cycle(conn, cycle_id)
        now = _now()
        snap = cycle_snapshot(conn, cycle_id, where=where)
        refuse_legacy_writes(snap, where)
        if expected_by is not None:
            counters = [p["label"] for p in snap["participants"]
                        if p["role"] == PARTICIPANT_COUNTER and p["withdrawn_at"] is None]
            if counters != [expected_by]:
                raise ValueError(
                    f"{where}: expected the proposals of {expected_by!r} alone, but the counter "
                    f"voices of triage cycle {cycle_row['code']} are "
                    + (", ".join(repr(c) for c in counters) or "none")
                    + " — nothing accepted; show the owner the current proposals first")
        current = snap["export"]["digest"]
        if current != expected_digest:
            raise ValueError(
                f"{where}: the proposals or cards of triage cycle {cycle_row['code']} "
                f"changed since the export the owner saw (digest {expected_digest!r}, "
                f"now {current!r}) — nothing accepted; rebuild the page from the "
                "current export and show it to the owner first")
        derived = snap["derived"]["findings"]
        agreed = [r for r in snap["rows"] if derived[r["seq"]]["agreed"]]
        if not agreed:
            raise ValueError(
                f"{where}: no finding of triage cycle {cycle_row['code']} is agreed by every "
                "voice — nothing to accept (a finding without a complete answer is decided "
                "by the owner by hand)")
        already = [f"K-{r['seq']}" for r in agreed if r["decision"] is not None]
        if already and not overwrite:
            raise ValueError(
                f"{where}: {', '.join(already)} already decided — nothing accepted "
                "(overwrite=true replaces those decisions with the agreed positions)")
        decisions, bases = {}, {}
        for r in agreed:
            (position,) = derived[r["seq"]]["positions"]
            holders = _position_holders(snap, r["seq"], position["dec"], position["opt"])
            decisions[f"K-{r['seq']}"] = {
                "dec": position["dec"], "opt": position["opt"],
                "note": triage_strings.accepted_note(cycle_row["language"], holders["labels"],
                                                     holders["notes"]),
            }
            bases[r["seq"]] = ("accepted", accepted_basis_ref(holders["proposals"],
                                                              holders["baseline"]))
        out = _decide_locked(conn, cycle_id, decisions, stamp, now, bases=bases)
    left = [r for r in snap["rows"] if not derived[r["seq"]]["agreed"]]
    return {
        **out,
        "incomplete": [f"K-{r['seq']}" for r in left if not derived[r["seq"]]["complete"]],
        "not_agreed": [f"K-{r['seq']}" for r in left if derived[r["seq"]]["complete"]],
        "already_decided": already,
    }


class _Omitted:
    """The type of OMITTED — an argument the caller did not pass."""

    def __repr__(self) -> str:
        return "OMITTED"


# update_triage: a field passed as OMITTED is left unchanged; None clears it.
OMITTED = _Omitted()


def update_triage(
    engine: sa.Engine,
    cycle: int | str,
    *,
    artifact_url: str | None | _Omitted = OMITTED,
    project: str | None = None,
) -> dict:
    """Update an OPEN cycle's page link → {cycle_id, code, artifact_url}.

    `cycle` = id, or code with `project` (resolve_cycle). `artifact_url`:
    OMITTED (the default) = unchanged, None = cleared, a non-empty string =
    set (≤ 500 chars, refused never truncated). Nothing to change (OMITTED)
    is refused; so is a closed or missing cycle. Locks: the cycle row."""
    where = "update_triage"
    if artifact_url is OMITTED:
        raise ValueError(f"{where}: nothing to update — pass artifact_url (None clears it)")
    if artifact_url is not None:
        artifact_url = _required_text(artifact_url, "artifact_url", where)
        ensure_fits(triage_cycles, {"artifact_url": artifact_url})
    now = _now()
    with engine.begin() as conn:
        cycle_id, _project = _resolve_cycle(conn, project, cycle)
        cycle_row = _lock_open_cycle(conn, cycle_id)
        conn.execute(triage_cycles.update().where(triage_cycles.c.id == cycle_id).values(
            artifact_url=artifact_url, updated_at=now))
    return {"cycle_id": cycle_id, "code": cycle_row["code"], "artifact_url": artifact_url}


# ── close ────────────────────────────────────────────────────────────────────


def _answers(rows: list[Mapping], prefix: str) -> dict:
    return {
        f"K-{r['seq']}": {
            "dec": r[f"{prefix}decision"],
            "opt": r[f"{prefix}opt"] or "",
            "note": r[f"{prefix}note"] or "",
        }
        for r in rows
    }


def _decision_rows(rows: list[Mapping]) -> list[dict]:
    return [{"seq": r["seq"], "decision": r["decision"], "opt": r["decision_opt"],
             "note": r["decision_note"]} for r in rows]


# ── decision basis (triage lanes §2.3, §6) ───────────────────────────────────


def known_basis(row: Mapping) -> str | None:
    """The decision basis of a findings row (own | accepted | auto |
    left_open), or None when it is unknown: undecided, decided before the
    column existed, or — decision_basis_at differing from decided_at — a
    decision an older client overwrote without knowing the basis columns."""
    at = row["decision_basis_at"]
    if row["decision"] is None or at is None or at != row["decided_at"]:
        return None
    return row["decision_basis"]


def _canonical_json(value) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def accepted_basis_ref(proposal_ids: list[int], baseline: Mapping | None) -> str:
    """decision_basis_ref of basis 'accepted' (§2.3) — canonical JSON
    {"proposals": [proposal row ids, ascending], "baseline": {dec, opt} or
    null}: the rows of the accepted position, and the coordinator's
    baseline when the coordinator held that position without a row."""
    return _canonical_json({
        "proposals": sorted(int(i) for i in proposal_ids),
        "baseline": None if baseline is None else {"dec": baseline["dec"],
                                                   "opt": baseline["opt"] or None},
    })


def auto_basis_ref(sources: list[Mapping]) -> str:
    """decision_basis_ref of basis 'auto' (§6.1) — canonical JSON
    {"dependencies": [{id, opt, decision}]}, one entry per acting source,
    ascending by id: `id` the finding_dependencies row, `opt` / `decision`
    the source's state observed when the note was recorded (its variant and
    its decision, null for none)."""
    return _canonical_json({"dependencies": sorted(
        ({"id": int(s["id"]), "opt": s.get("opt") or None, "decision": s.get("decision")}
         for s in sources), key=lambda s: s["id"])})


def _basis_display(conn: sa.Connection, rows: list[Mapping]) -> dict[int, dict]:
    """{finding id: {"accepted": [labels]} | {"auto": ["K-<n> (<k>)"…]}} —
    the basis reference of each finding decided with a known basis
    'accepted' / 'auto', resolved for display (§5). Rows are read by id
    whatever their state: a superseded proposal or a removed dependency
    still names what was accepted or acted. Accepted labels: the
    coordinator first, then by participant id."""
    accepted: dict[int, dict] = {}
    auto: dict[int, list[int]] = {}
    for r in rows:
        basis = known_basis(r)
        if basis == "accepted":
            accepted[r["id"]] = json.loads(r["decision_basis_ref"] or "{}")
        elif basis == "auto":
            auto[r["id"]] = sorted(_auto_dependency_ids(r))
    out: dict[int, dict] = {}
    if accepted:
        cycle_ids = {r["cycle_id"] for r in rows}
        voices = {p["id"]: p for p in conn.execute(sa.select(triage_participants).where(
            triage_participants.c.cycle_id.in_(cycle_ids))).mappings()}
        proposal_ids = {int(i) for ref in accepted.values() for i in ref.get("proposals", [])}
        voice_of = dict(conn.execute(
            sa.select(finding_proposals.c.id, finding_proposals.c.participant_id)
            .where(finding_proposals.c.id.in_(proposal_ids))).all()) if proposal_ids else {}
        coordinator = next((p for p in voices.values()
                            if p["role"] == PARTICIPANT_COORDINATOR and p["deleted_at"] is None),
                           None)
        for fid, ref in accepted.items():
            held = {voices[voice_of[i]]["id"] for i in ref.get("proposals", []) if i in voice_of}
            if ref.get("baseline") is not None and coordinator is not None:
                held.add(coordinator["id"])
            ordered = sorted(held, key=lambda pid: (
                voices[pid]["role"] != PARTICIPANT_COORDINATOR, pid))
            out[fid] = {"accepted": [voices[pid]["label"] for pid in ordered]}
    if auto:
        dep_ids = {i for ids in auto.values() for i in ids}
        sources = {r.id: f"K-{r.seq} ({r.trigger_opt})" for r in conn.execute(
            sa.select(finding_dependencies.c.id, finding_dependencies.c.trigger_opt,
                      findings.c.seq)
            .join(findings, findings.c.id == finding_dependencies.c.first_finding_id)
            .where(finding_dependencies.c.id.in_(dep_ids)))}
        for fid, ids in auto.items():
            out[fid] = {"auto": [sources[i] for i in ids if i in sources]}
    return out


def _closed_payload(cycle: Mapping, rows: list[Mapping],
                    display: Mapping[int, dict] | None = None) -> dict:
    """The closed record of a closed cycle and its findings — the ONE
    builder close_triage and export_triage share. answers[K-n] = {dec, opt,
    note} plus, each ONLY when set (never null or ""): `origin` (#930 K-45)
    = the stored decision_text_origin verbatim — the starting-point line of
    the pasted decision text that decided it; `basis` = the known decision
    basis (known_basis); `accepted` / `auto` = that basis resolved for
    display (`display`, _basis_display). `note` stays decision_note alone."""
    notes = cycle["closed_notes"]
    answers = _answers(_decision_rows(rows), "")
    for r in rows:
        answer = answers[f"K-{r['seq']}"]
        if r["decision_text_origin"] is not None:
            answer["origin"] = r["decision_text_origin"]
        basis = known_basis(r)
        if basis is not None:
            answer["basis"] = basis
            answer.update((display or {}).get(r["id"], {}))
    return {
        "date": cycle["closed_at"].strftime("%Y-%m-%d"),
        "source": cycle["closed_source"],
        "rubric": cycle["rubric_version"],
        "notes": notes.split("\n\n") if notes else [],
        "answers": answers,
    }


def close_triage(
    engine: sa.Engine, cycle: int | str, *, source: str, notes=None, project: str | None = None,
) -> dict:
    """Close an open cycle with the owner's answers (triage lanes §7, D6) →
    {cycle_id, closed_at, closed: the closed record, left_open: [seq…]}
    (answers[K-n] = {dec, opt, note} + `origin`, `basis`, `accepted` /
    `auto` only when set — _closed_payload). `cycle` = id, or code with
    `project` (resolve_cycle).

    In one transaction under the cycle lock: refused while the cycle holds a
    proposal an older client wrote (refuse_legacy_writes), and when the
    cycle has findings but none holds an owner answer (a decision whose
    basis is neither 'auto' nor 'left_open'; a decision of unknown basis
    counts); then every live undecided finding is written as 'discuss',
    note NULL, basis 'left_open', stamped decided_by 'owner' and
    decision_source = `source` (listed in `left_open`) — a write that ends
    no automatic note; then the cycle closes. `source` = where the answers
    are recorded (closed.source); `notes` = a string or a list of
    paragraphs (closed.notes). Locks: the cycle row.
    """
    where = "close_triage"
    source = _required_text(source, "source", where)
    if notes is None:
        notes_text = None
    elif isinstance(notes, str):
        notes_text = notes or None
    elif isinstance(notes, list) and all(isinstance(n, str) for n in notes):
        notes_text = "\n\n".join(notes) or None
    else:
        raise ValueError(f"{where}: notes must be a string or a list of strings")
    ensure_fits(triage_cycles, {"closed_source": source}, {"closed_source": "source"})
    stamp = _decision_stamp(CLOSE_DECIDED_BY, source, where)
    with engine.begin() as conn:
        cycle_id, _project = _resolve_cycle(conn, project, cycle)
        cycle_row = _lock_open_cycle(conn, cycle_id)
        now = _now()
        refuse_legacy_writes(cycle_snapshot(conn, cycle_id, where=where), where)
        rows = _live_findings(conn, cycle_id)
        if rows and not any(r["decision"] is not None and known_basis(r) not in UNANSWERED_BASES
                            for r in rows):
            raise ValueError(
                f"Cannot close triage cycle {cycle_row['code']}: no finding holds an owner "
                "answer — record the owner's decisions first (the close records every finding "
                "still undecided as 'discuss', left open)")
        left_open = [r["seq"] for r in rows if r["decision"] is None]
        if left_open:
            _decide_locked(conn, cycle_id, {f"K-{seq}": {"dec": "discuss"} for seq in left_open},
                           stamp, now, bases=dict.fromkeys(left_open, ("left_open", None)),
                           end_auto_notes=False)
        conn.execute(triage_cycles.update().where(triage_cycles.c.id == cycle_id).values(
            closed_at=now, closed_source=source, closed_notes=notes_text, updated_at=now))
        closed_cycle = _cycle_row(conn, cycle_id)
        rows = _live_findings(conn, cycle_id)
        payload = _closed_payload(closed_cycle, rows, _basis_display(conn, rows))
    return {"cycle_id": cycle_id, "closed_at": _json_safe(closed_cycle["closed_at"]),
            "closed": payload, "left_open": left_open}


# ── promote ──────────────────────────────────────────────────────────────────


def _promotion_priority(row: Mapping) -> str:
    """Rubric §4 outcome table: Fix now unfinished → P1; Verify not
    confirmed → P1 if it is Fix now once confirmed, else P2 (the template's
    prio); Backlog → P2 (S≥2) or P3. Only PROMOTABLE_DECISIONS get here."""
    if row["decision"] == "fix":
        return "P1"
    return rubric.priority(_card_fields(row), row["decision"])


def _promotion_description(
    row: Mapping, cycle_code: str, options: list[dict], unconfirmed: Mapping | None,
) -> str:
    parts = [
        f"Triage {cycle_code} K-{row['seq']} (finding #{row['id']}), source: {row['reviewer']}",
        f"Fingerprint: {row['fingerprint']}",
    ]
    if row["area"]:
        parts.append(f"Where: {row['area']}")
    if row["context"]:
        parts.append(row["context"])
    chosen = next((o for o in options if o["key"] == row["decision_opt"]), None)
    if chosen is not None:
        line = f"Chosen option ({chosen['key']}): {chosen['text']}"
        if chosen["why"]:
            line += f" — {chosen['why']}"
        parts.append(line)
    if row["decision_note"]:
        parts.append(f"Owner's comment: {row['decision_note']}")
    if unconfirmed is not None:
        parts.append("Verification attempted: NOT reproduced (unconfirmed).")
        parts.append(f"Conditions checked: {unconfirmed['checked_conditions']}")
        parts.append(f"Reopen when: {unconfirmed['reopen_condition']}")
    return "\n\n".join(parts)


def _unconfirmed_result(unconfirmed, checked_conditions, reopen_condition) -> dict | None:
    """The explicit result of a failed verification attempt (K-12), or None.
    `unreproduced` is never inferred from the decision: 'verify' orders a
    check, it does not report one."""
    where = "promote_finding_to_item"
    if not isinstance(unconfirmed, bool):
        raise ValueError(f"{where}: unconfirmed must be true or false, got {unconfirmed!r}")  # noqa: TRY004 — every refusal is a ValueError
    if not unconfirmed:
        if checked_conditions is not None or reopen_condition is not None:
            raise ValueError(
                f"{where}: checked_conditions / reopen_condition describe an unconfirmed "
                "verification — pass them with unconfirmed=true")
        return None
    return {
        "checked_conditions": _required_text(
            checked_conditions, "checked_conditions (what the attempt checked)", where),
        "reopen_condition": _required_text(
            reopen_condition, "reopen_condition (when to reopen)", where),
    }


def promote_finding_to_item(
    engine: sa.Engine,
    finding_id: int,
    *,
    item_type: str = "issue",
    priority: str | None = None,
    component: str | None = None,
    unconfirmed: bool = False,
    checked_conditions: str | None = None,
    reopen_condition: str | None = None,
) -> dict:
    """Create an item from a decided finding and back-link it
    (findings.item_id) in ONE transaction → the created item's dict
    (create_item shape).

    Only a finding decided fix / verify / backlog is promoted; undecided,
    discuss, reject and note are refused (K-2), as are a missing finding and
    one already promoted. The item is created through create_item_conn —
    the item-creation path shared with create_item and the plan
    promotions (K-17 / K-20): a soft-deleted project, a bad
    item_type / priority or an over-long component is refused there, with
    no item and no link. Project = the finding's cycle's project; title =
    the finding's title; description = cycle + K-n, fingerprint, where,
    context, the chosen option and the owner's comment. `priority` None =
    the rubric outcome (fix → P1; verify → P1 when Fix now once confirmed,
    else P2; backlog → P2 for S≥2, else P3). Tags (from the tag
    dictionary, no similarity bypass): `security` for a security finding;
    `unreproduced` ONLY with `unconfirmed=True` — the explicit result of a
    verification attempt that did not reproduce a 'verify' finding — which
    requires `checked_conditions` and `reopen_condition` (both go into the
    description). Locks: the finding's cycle id is read unlocked, then the
    cycle row and the finding row are locked (cycle → finding; the cycle is
    decide_findings' first lock too), so a promotion and a re-decision of
    one finding serialise and each checks the other's committed state. The
    project row is NOT locked: the item INSERT takes only FOR KEY SHARE on
    it, which a recorder's NO KEY UPDATE lock on that row does not block
    (K-21). An adapter's optional `project` check runs before this
    transaction, not inside it.
    """
    finding_id = _int_in_range(finding_id, "finding_id", INT_MAX, "promote_finding_to_item")
    unconfirmed_result = _unconfirmed_result(unconfirmed, checked_conditions, reopen_condition)
    now = _now()
    with engine.begin() as conn:
        cycle_id = conn.execute(
            sa.select(findings.c.cycle_id).where(
                findings.c.id == finding_id, findings.c.deleted_at.is_(None))
        ).scalar()
        # Serialises with decide_findings (cycle row) and with a second
        # promotion of the same finding (finding row): one item, never two.
        if (cycle_id is None or not lock_cycle_row(conn, cycle_id)
                or not lock_row(conn, findings, finding_id)):
            raise ValueError(f"Finding #{finding_id} not found")
        row = conn.execute(
            sa.select(findings, triage_cycles.c.code.label("cycle_code"),
                      triage_cycles.c.project_id)
            .select_from(findings.join(triage_cycles, triage_cycles.c.id == findings.c.cycle_id))
            .where(findings.c.id == finding_id, triage_cycles.c.deleted_at.is_(None))
        ).mappings().first()
        if row is None:
            raise ValueError(f"Finding #{finding_id} not found")
        if row["item_id"] is not None:
            raise ValueError(
                f"Finding #{finding_id} is already promoted to item #{row['item_id']}")
        if row["decision"] not in PROMOTABLE_DECISIONS:
            state = "undecided" if row["decision"] is None else f"decided '{row['decision']}'"
            raise ValueError(
                f"Finding #{finding_id} (K-{row['seq']}) is {state} — only a finding decided "
                f"{' / '.join(PROMOTABLE_DECISIONS)} becomes an item")
        if unconfirmed_result is not None and row["decision"] != "verify":
            raise ValueError(
                f"Finding #{finding_id} is decided '{row['decision']}' — unconfirmed "
                "(unreproduced) applies to a 'verify' finding only")
        options = _live_options(conn, [finding_id])[finding_id]
        tags = []
        if row["finding_type"] == "security":
            tags.append("security")
        if unconfirmed_result is not None:
            tags.append("unreproduced")
        item = create_item_conn(
            conn, row["project_id"], item_type, row["title"],
            description=_promotion_description(
                row, row["cycle_code"], options, unconfirmed_result),
            priority=priority or _promotion_priority(row),
            component=component,
            tags=tags,
            now=now,
        )
        conn.execute(findings.update().where(findings.c.id == finding_id).values(
            item_id=item["id"], updated_at=now))
        return item


# ── reads ────────────────────────────────────────────────────────────────────


def _o_value(o: str):
    return o if o == "?" else int(o)


def _brief(row: Mapping) -> dict:
    return {
        "id": row["id"], "cycle_code": row["cycle_code"], "seq": row["seq"],
        "S": row["impact"], "O": _o_value(row["reachability"]), "E": row["evidence"],
        "K": row["fix_cost"], "origin": row["origin"], "type": row["finding_type"],
        "class": _effective_class(row), "decision": row["decision"],
        "decision_opt": row["decision_opt"], "item_id": row["item_id"],
        "first_seen_id": row["first_seen_id"], "source": row["reviewer"],
        "title": row["title"],
    }


_ASCII_UPPER = "ABCDEFGHIJKLMNOPQRSTUVWXYZ"
_ASCII_LOWER = _ASCII_UPPER.lower()
_ASCII_FOLD = str.maketrans(_ASCII_UPPER, _ASCII_LOWER)


def _ascii_lower_sql(expr, dialect_name: str):
    """`expr` with ASCII A-Z folded to a-z and nothing else (K-7) — the same
    fold on both backends: SQLite's built-in lower() folds ASCII only;
    PostgreSQL's lower() would fold all of Unicode, so translate() there."""
    if dialect_name == "postgresql":
        return sa.func.translate(expr, _ASCII_UPPER, _ASCII_LOWER, type_=sa.String())
    return sa.func.lower(expr)


def _project_findings_query(project_id: int):
    return (
        sa.select(findings, triage_cycles.c.code.label("cycle_code"),
                  triage_cycles.c.opened_at)
        .select_from(findings.join(triage_cycles, triage_cycles.c.id == findings.c.cycle_id))
        .where(
            triage_cycles.c.project_id == project_id,
            triage_cycles.c.deleted_at.is_(None),
            findings.c.deleted_at.is_(None),
        )
    )


def list_findings(
    engine: sa.Engine,
    project: str,
    *,
    cycle: str | int | None = None,
    fingerprint: str | None = None,
    file: str | None = None,
    cls: str | None = None,
    decision: str | None = None,
    source: str | None = None,
    reviewer: str | None = None,
    limit: int = 50,
) -> dict:
    """The project's live findings as a brief {cols, rows} table (FINDING_COLS),
    newest cycle first, then by seq. Filters: cycle (resolve_cycle: an int
    id, which must belong to the project, or a code; an unknown cycle is
    refused), fingerprint (matched on the normalised form), file (a
    substring of area, case-insensitive for ASCII letters only — other
    characters match exactly, the same on SQLite and PostgreSQL; % and _
    are literal), cls (effective class: override or derived), decision,
    source (the free-text src, exact), reviewer (#930 §2a: findings
    carrying this canonical reviewer token — lowercased and validated like a
    recorded token, an invalid one refused). limit 0 = no limit."""
    if cls is not None:
        _enum(cls, rubric.CLASS_ORDER, "cls", "list_findings")
    if decision is not None:
        _enum(decision, rubric.DECISIONS, "decision", "list_findings")
    if not isinstance(limit, int) or isinstance(limit, bool) or limit < 0:
        raise ValueError("list_findings: limit must be a non-negative integer")
    if reviewer is not None:
        reviewer = reviewer_token(reviewer, "list_findings")
    with engine.connect() as conn:
        q = _project_findings_query(_project_id(conn, project))
        if cycle is not None:
            q = q.where(triage_cycles.c.id == _resolve_cycle(conn, project, cycle)[0])
        if fingerprint is not None:
            q = q.where(findings.c.fingerprint_norm == normalize_fingerprint(fingerprint))
        if file:
            q = q.where(_ascii_lower_sql(findings.c.area, conn.dialect.name).contains(
                file.translate(_ASCII_FOLD), autoescape=True))
        if cls is not None:
            q = q.where(sa.func.coalesce(findings.c.class_override, findings.c.class_rec) == cls)
        if decision is not None:
            q = q.where(findings.c.decision == decision)
        if source is not None:
            q = q.where(findings.c.reviewer == source)
        if reviewer is not None:
            q = q.where(sa.exists().where(
                finding_reviewers.c.finding_id == findings.c.id,
                finding_reviewers.c.reviewer == reviewer,
                finding_reviewers.c.deleted_at.is_(None),
            ))
        q = q.order_by(triage_cycles.c.id.desc(), findings.c.seq)
        if limit:
            q = q.limit(limit)
        rows = [_brief(r) for r in conn.execute(q).mappings()]
    return _to_cols_rows(rows, FINDING_COLS)


def finding_history(engine: sa.Engine, project: str, fingerprint: str) -> dict:
    """Every live finding of the project with this (normalised) fingerprint,
    chronologically across cycles — the recurrence / regression view →
    {cols: HISTORY_COLS, rows}; `basis` = the decision's known basis
    (known_basis), None when undecided or unknown."""
    fingerprint = _required_text(fingerprint, "fingerprint", "finding_history")
    with engine.connect() as conn:
        q = (_project_findings_query(_project_id(conn, project))
             .where(findings.c.fingerprint_norm == normalize_fingerprint(fingerprint))
             .order_by(triage_cycles.c.opened_at, findings.c.id))
        rows = [{"id": r["id"], "cycle_code": r["cycle_code"], "opened_at": r["opened_at"],
                 "seq": r["seq"], "decision": r["decision"],
                 "decision_opt": r["decision_opt"], "item_id": r["item_id"],
                 "basis": known_basis(r)}
                for r in conn.execute(q).mappings()]
    return _to_cols_rows(rows, HISTORY_COLS)


def reviewer_precision(engine: sa.Engine, project: str, *, since: str | None = None) -> dict:
    """Decided findings counted per reviewer token and decision →
    {cols: [reviewer, decision, n], rows, unanswered: {cols: [reviewer, n],
    rows}} (#930 §2a, triage lanes §5). A finding with two reviewer tokens
    counts once for each; a decided finding without tokens counts under
    UNATTRIBUTED ("(unattributed)"), so nothing is silently dropped — the
    sum of n can therefore exceed the decided findings. `rows` count the
    owner's answers; a finding decided with the known basis 'left_open' or
    'auto' (UNANSWERED_BASES — the close's or the page's, not the owner's
    answer) counts only in `unanswered`, per reviewer, outside the
    per-decision rows. `since` limits the count to the cohort of findings
    RECORDED since an anchor — findings.created_at, not decided_at (the
    snapshot vocabulary: last_release | all | <N>h | ISO date); None = all
    time. Undecided findings are not counted."""
    unanswered = sa.and_(findings.c.decision_basis.in_(UNANSWERED_BASES),
                         findings.c.decision_basis_at == findings.c.decided_at)
    answered = sa.or_(findings.c.decision_basis.is_(None),
                      findings.c.decision_basis.not_in(UNANSWERED_BASES),
                      findings.c.decision_basis_at.is_(None),
                      findings.c.decision_basis_at != findings.c.decided_at)
    with engine.connect() as conn:
        project_id = _project_id(conn, project)
        anchor = None
        if since is not None:
            anchor, _label = _parse_since_conn(conn, project_id, since)

        # Grouped on the raw token (NULL = no reviewer row) and named in
        # Python: a bound literal in a coalesce() would be two different
        # parameters in SELECT and GROUP BY on PostgreSQL; the sort is done
        # here too, so NULL ordering does not differ between backends.
        def counted(condition, *columns):
            q = (
                sa.select(finding_reviewers.c.reviewer, *columns, sa.func.count().label("n"))
                .select_from(
                    findings.join(triage_cycles, triage_cycles.c.id == findings.c.cycle_id)
                    .outerjoin(finding_reviewers, sa.and_(
                        finding_reviewers.c.finding_id == findings.c.id,
                        finding_reviewers.c.deleted_at.is_(None))))
                .where(
                    triage_cycles.c.project_id == project_id,
                    triage_cycles.c.deleted_at.is_(None),
                    findings.c.deleted_at.is_(None),
                    findings.c.decision.is_not(None),
                    condition,
                )
                .group_by(finding_reviewers.c.reviewer, *columns)
            )
            if anchor is not None:
                q = q.where(findings.c.created_at >= anchor)
            return [r._mapping for r in conn.execute(q)]

        rows = sorted(
            ({"reviewer": r["reviewer"] or UNATTRIBUTED, "decision": r["decision"], "n": r["n"]}
             for r in counted(answered, findings.c.decision)),
            key=lambda r: (r["reviewer"], r["decision"]))
        left = sorted(({"reviewer": r["reviewer"] or UNATTRIBUTED, "n": r["n"]}
                       for r in counted(unanswered)), key=lambda r: r["reviewer"])
    return {**_to_cols_rows(rows, PRECISION_COLS),
            "unanswered": _to_cols_rows(left, UNANSWERED_COLS)}


# ── export ───────────────────────────────────────────────────────────────────


def _previous_occurrences(conn: sa.Connection, cycle: Mapping,
                          rows: list[Mapping]) -> dict[int, dict]:
    """{finding id: {cycle, id, dec, opt, basis}} — for each live finding of
    `cycle`, its latest live occurrence (same fingerprint_norm) in an
    EARLIER live cycle of the same project (#992): the code, its K-n, its
    decision, variant and known basis (known_basis; None while undecided or
    unknown). One query for the whole cycle."""
    norms = sorted({r["fingerprint_norm"] for r in rows})
    if not norms:
        return {}
    earlier = conn.execute(
        sa.select(findings.c.fingerprint_norm, findings.c.seq, findings.c.decision,
                  findings.c.decision_opt, findings.c.decided_at, findings.c.decision_basis,
                  findings.c.decision_basis_at, triage_cycles.c.code)
        .join(triage_cycles, triage_cycles.c.id == findings.c.cycle_id)
        .where(
            triage_cycles.c.project_id == cycle["project_id"],
            triage_cycles.c.id < cycle["id"],
            triage_cycles.c.deleted_at.is_(None),
            findings.c.deleted_at.is_(None),
            findings.c.fingerprint_norm.in_(norms),
        )
        .order_by(triage_cycles.c.id, findings.c.seq)
    ).mappings()
    latest = {r["fingerprint_norm"]: {"cycle": r["code"], "id": f"K-{r['seq']}",
                                      "dec": r["decision"], "opt": r["decision_opt"],
                                      "basis": known_basis(r)} for r in earlier}
    return {r["id"]: latest[r["fingerprint_norm"]] for r in rows
            if r["fingerprint_norm"] in latest}


def _live_reviewers(conn: sa.Connection, finding_ids: list[int]) -> dict[int, list[str]]:
    """The live reviewer tokens per finding, in recorded order."""
    out: dict[int, list[str]] = {fid: [] for fid in finding_ids}
    if not finding_ids:
        return out
    rows = conn.execute(
        sa.select(finding_reviewers.c.finding_id, finding_reviewers.c.reviewer).where(
            finding_reviewers.c.finding_id.in_(finding_ids),
            finding_reviewers.c.deleted_at.is_(None),
        ).order_by(finding_reviewers.c.finding_id, finding_reviewers.c.id)
    )
    for r in rows:
        out[r.finding_id].append(r.reviewer)
    return out


def _current_proposals(conn: sa.Connection, finding_ids: list[int]) -> list[dict]:
    if not finding_ids:
        return []
    return [dict(r) for r in conn.execute(
        sa.select(finding_proposals).where(
            finding_proposals.c.finding_id.in_(finding_ids),
            finding_proposals.c.deleted_at.is_(None),
            finding_proposals.c.superseded_at.is_(None),
        ).order_by(finding_proposals.c.id)
    ).mappings()]


def _live_verifications(conn: sa.Connection, finding_ids: list[int]) -> dict[int, list[dict]]:
    """The live verifications per finding, oldest first."""
    out: dict[int, list[dict]] = {fid: [] for fid in finding_ids}
    if not finding_ids:
        return out
    for r in conn.execute(
        sa.select(finding_verifications).where(
            finding_verifications.c.finding_id.in_(finding_ids),
            finding_verifications.c.deleted_at.is_(None),
        ).order_by(finding_verifications.c.id)
    ).mappings():
        out[r["finding_id"]].append(dict(r))
    return out


def _live_dependencies(conn: sa.Connection, cycle_id: int,
                       seq_of: Mapping[int, int]) -> list[dict]:
    """The live dependencies of the cycle as [{id, first, opt, then, effect,
    why, text}] (first / then as seqs), ordered by first, opt, then. A row
    with an endpoint that is not a live finding of the cycle is not live
    (§2.5)."""
    rows = conn.execute(sa.select(finding_dependencies).where(
        finding_dependencies.c.cycle_id == cycle_id,
        finding_dependencies.c.deleted_at.is_(None))).mappings()
    out = [{"id": r["id"], "first": seq_of[r["first_finding_id"]], "opt": r["trigger_opt"],
            "then": seq_of[r["then_finding_id"]], "effect": r["effect"], "why": r["why"],
            "text": r["text"]}
           for r in rows if r["first_finding_id"] in seq_of and r["then_finding_id"] in seq_of]
    return sorted(out, key=lambda d: (d["first"], d["opt"], d["then"], d["id"]))


def _card(row: Mapping, options: list[dict], reviewers: list[str]) -> dict:
    """One exported card from the findings row, its options and its
    reviewer tokens — the page's card field names, plus `reviewers` (#930
    §2a) when the finding has any; like the optional flags it is absent
    otherwise, so an exported card records back unchanged (record_findings
    refuses an empty list). The derived keys are added by the export
    (DERIVED_CARD_KEYS)."""
    card = {
        "id": f"K-{row['seq']}",
        "title": row["title"],
        "area": row["area"] or "",
        "src": row["reviewer"],
        **({"reviewers": list(reviewers)} if reviewers else {}),
        **{k: v for k, v in _card_fields(row).items()
           if k in ("S", "O", "E", "K", "origin", "type")},
        "fp": row["fingerprint"],
        "ctx": row["context"].split("\n\n") if row["context"] else [],
        "opts": [{"k": o["key"], "rec": bool(o["is_recommended"]), "root": bool(o["is_root"]),
                  "t": o["text"], "why": o["why"] or ""} for o in options],
    }
    for flag, value in _card_fields(row).items():
        if flag in ("conflict", "violation", "dispute", "openDesign"):
            card[flag] = value
    if row["class_override"]:
        card["cls"] = row["class_override"]
        card["clsWhy"] = row["class_reason"]
    return card


def _changed_fields(verification: Mapping) -> dict:
    """{S|O|E: {from, to}} — the fields one verification changed."""
    return {_CARD_KEY[f]: {"from": _card_value(f, verification[f"{f}_from"]),
                           "to": _card_value(f, verification[f"{f}_to"])}
            for f in _VERIFIED_FIELDS if verification[f"{f}_to"] is not None}


def _verification_keys(row: Mapping, verifications: list[dict]) -> dict:
    """A card's `orig` (the reviewer's value of each field a verification
    changed: the _from of the earliest one that changed it), `verified`
    (oldest first) and `decided_before` (a verification recorded after the
    current decision) — each only when set."""
    out: dict = {}
    orig = {}
    for v in verifications:
        for key, change in _changed_fields(v).items():
            orig.setdefault(key, change["from"])
    if orig:
        out["orig"] = orig
    if verifications:
        out["verified"] = [
            {"result": v["result"], "text": v["text"], "evidence": v["evidence"],
             "by": v["verified_by"], "date": v["created_at"].strftime("%Y-%m-%d"),
             "changed": _changed_fields(v), "reason": v["change_reason"]}
            for v in verifications]
        if row["decision"] is not None and any(
                v["created_at"] > row["decided_at"] for v in verifications):
            out["decided_before"] = True
    return out


def _annotation_keys(row: Mapping) -> dict:
    out: dict = {}
    if row["difference"] is not None:
        out["diff"] = {"text": row["difference"], "by": row["difference_by"]}
    if row["exchange_note"] is not None:
        out["exchange"] = row["exchange_note"]
    if row["same_fix_note"] is not None:
        out["same_fix"] = row["same_fix_note"]
    if row["spot_check"]:
        out["spot"] = True
    return out


def _proposal_fields(row: Mapping) -> dict:
    return {"dec": row["decision"], "opt": row["opt"], "note": row["note"],
            "rev": row["revision"], "stale": row["stale_since"] is not None,
            "was": {"dec": row["was_decision"], "opt": row["was_opt"]}, "reason": row["reason"]}


def _suggested_payload(rows: list[Mapping], coordinator: Mapping, counters: list[dict],
                       current: Mapping[tuple[int, int], Mapping], digest: str) -> dict | None:
    """The version 1 `suggested` view (§5), kept for one release: {by, date,
    answers: {K-n: {dec, opt, note, by}}, digest} built from the counter
    rows, per-card author, `by` / `date` of the latest row — only while no
    finding has more than one counter proposal and the coordinator has no
    revision; else, or without any counter proposal, None. `digest` is the
    version 2 digest."""
    if any(pid == coordinator["id"] for _seq, pid in current):
        return None
    answers: dict[str, dict] = {}
    latest = None
    for r in rows:
        held = [(p, current[(r["seq"], p["id"])]) for p in counters
                if (r["seq"], p["id"]) in current]
        if len(held) > 1:
            return None
        if held:
            voice, row = held[0]
            answers[f"K-{r['seq']}"] = {"dec": row["decision"], "opt": row["opt"] or "",
                                        "note": row["note"] or "", "by": voice["label"]}
            if latest is None or (row["created_at"], row["id"]) > (
                    latest[1]["created_at"], latest[1]["id"]):
                latest = (voice, row)
    if latest is None:
        return None
    return {"by": latest[0]["label"], "digest": digest,
            "date": latest[1]["created_at"].strftime("%Y-%m-%d"), "answers": answers}


def cycle_snapshot(conn: sa.Connection, cycle_id: int, *, where: str = "cycle_snapshot",
                   blind: bool = False) -> dict:
    """One read of a cycle and everything derived from it (triage lanes §4,
    §5) — the ONE reader behind export_triage and every check made under
    the cycle lock. Call it on the caller's connection: inside a read
    transaction (export_triage) or the write transaction holding the cycle
    lock; it reads, never writes.

    → {cycle (the triage_cycles row), project (slug), rows (live findings
    by seq), options {finding id: [option rows]}, participants (live,
    coordinator first, then by id; dicts of the row), coordinator,
    proposals {(seq, participant id): current proposal row},
    verifications {finding id: [rows, oldest first]}, dependencies [{id,
    first, opt, then, effect, why, text}] (live; first / then as seqs — the
    input of triage_derive.acting_dependencies), derived
    (triage_derive.derive), legacy_writes [seq…] (§9: findings whose
    suggested_at differs from suggested_imported_at — a proposal an older
    client wrote), export (export_triage's version 2 dict, built from this
    read; its `digest` is the cycle's current triage digest)}.

    Refused (ValueError naming `where`): a missing cycle; an OPEN cycle an
    older client opened that no bootstrap has taken over yet (§9) — unless
    `blind`: the caller reads the blind projection only, which shows no
    proposal. A cycle not taken over has no coordinator participant: its
    opener (created_by) stands in for it, with no row id, so a CLOSED one
    exports its recorded decisions and lists the older client's proposals
    under legacy_writes."""
    cycle = _cycle_row(conn, cycle_id)
    if cycle["closed_at"] is None and not blind:
        _require_imported(cycle, where)
    slug = conn.execute(
        sa.select(projects.c.slug).where(projects.c.id == cycle["project_id"])
    ).scalar_one()
    rows = _live_findings(conn, cycle_id)
    ids = [r["id"] for r in rows]
    seq_of = {r["id"]: r["seq"] for r in rows}
    options = _live_options(conn, ids)
    participants = _participants(conn, cycle_id)
    if (cycle["proposals_imported_at"] is None
            and not any(p["role"] == PARTICIPANT_COORDINATOR for p in participants)):
        coordinator = {"id": None, "label": cycle["created_by"],
                       "role": PARTICIPANT_COORDINATOR, "withdrawn_at": None}
    else:
        coordinator = _coordinator(participants, cycle, where)
    current = {(seq_of[p["finding_id"]], p["participant_id"]): p
               for p in _current_proposals(conn, ids)}
    verifications = _live_verifications(conn, ids)
    dependencies = _live_dependencies(conn, cycle_id, seq_of)
    derived = triage_derive.derive(
        [{"seq": r["seq"], "type": r["finding_type"], "conflict": r["conflict"],
          "cls": _effective_class(r), "rec_opt": _recommended_opt(options[r["id"]])}
         for r in rows],
        [{"id": p["id"], "label": p["label"], "role": p["role"],
          "withdrawn": p["withdrawn_at"] is not None}
         for p in [coordinator, *(p for p in participants if p is not coordinator)]],
        [{"seq": seq, "participant_id": pid, "decision": p["decision"], "opt": p["opt"],
          "stale": p["stale_since"] is not None, "id": p["id"], "note": p["note"]}
         for (seq, pid), p in current.items()],
    )
    snapshot = {
        "cycle": cycle, "project": slug, "rows": rows, "options": options,
        "participants": participants, "coordinator": coordinator, "proposals": current,
        "verifications": verifications, "dependencies": dependencies, "derived": derived,
        "legacy_writes": [r["seq"] for r in rows
                          if r["suggested_at"] != r["suggested_imported_at"]],
    }
    snapshot["export"] = _export(conn, snapshot)
    return snapshot


def _export(conn: sa.Connection, snap: Mapping) -> dict:
    """export_triage's version 2 dict from a cycle_snapshot (§5)."""
    cycle, rows, derived = snap["cycle"], snap["rows"], snap["derived"]
    coordinator, current = snap["coordinator"], snap["proposals"]
    counters = [p for p in snap["participants"] if p["role"] == PARTICIPANT_COUNTER]
    closed = cycle["closed_at"] is not None
    participants = [{"id": p["id"], "label": p["label"], "role": p["role"],
                     "withdrawn": p["withdrawn_at"] is not None} for p in snap["participants"]]
    proposals = None
    if current or any(p["withdrawn_at"] is None for p in counters):
        proposals = {}
        for r in rows:
            seq = r["seq"]
            own = {"by": coordinator["label"], "role": PARTICIPANT_COORDINATOR,
                   "baseline": derived["findings"][seq]["baseline"]}
            if (seq, coordinator["id"]) in current:
                own.update(_proposal_fields(current[(seq, coordinator["id"])]))
            proposals[f"K-{seq}"] = [own] + [
                {"by": p["label"], "role": PARTICIPANT_COUNTER,
                 **_proposal_fields(current[(seq, p["id"])])}
                for p in counters if (seq, p["id"]) in current]
    previous = _previous_occurrences(conn, cycle, rows)
    reviewers = _live_reviewers(conn, [r["id"] for r in rows])
    cards = []
    for r in rows:
        found = derived["findings"][r["seq"]]
        card = _card(r, snap["options"][r["id"]], reviewers[r["id"]])
        if r["id"] in previous:
            card["prev"] = previous[r["id"]]
        card["baseline"] = dict(found["baseline"])
        if derived["lanes"]:
            card["lane"] = found["lane"]
        if found["agreed"]:
            card["agreed"] = True
        if proposals is not None:
            card["positions"] = [{k: v for k, v in p.items() if k != "holders"}
                                 for p in found["positions"]]
        card.update(_verification_keys(r, snap["verifications"][r["id"]]))
        card.update(_annotation_keys(r))
        cards.append(card)
    dependencies = [{"first": f"K-{d['first']}", "opt": d["opt"], "then": f"K-{d['then']}",
                     "effect": d["effect"], "why": d["why"], "text": d["text"]}
                    for d in snap["dependencies"]]
    digest = triage_derive.triage_digest(cycle["id"], cards, participants, proposals,
                                         dependencies)
    decided = None
    if not closed:
        decided = {f"K-{r['seq']}": {"dec": r["decision"], "opt": r["decision_opt"],
                                     "basis": known_basis(r)}
                   for r in rows if r["decision"] is not None} or None
    cycle_out = {
        "id": cycle["id"], "project": snap["project"], "code": cycle["code"],
        "topic": cycle["topic"], "scope": cycle["scope"], "base_commit": cycle["base_commit"],
        "rubric_version": cycle["rubric_version"], "language": cycle["language"],
        "artifact_url": cycle["artifact_url"],
        "created_by": cycle["created_by"], "opened_at": cycle["opened_at"],
        "closed_at": cycle["closed_at"], "lanes": derived["lanes"],
    }
    if closed and snap["legacy_writes"]:
        cycle_out["legacy_writes"] = [f"K-{seq}" for seq in snap["legacy_writes"]]
    return {
        "version": 2,
        "cycle": _json_safe(cycle_out),
        "cards": cards,
        "participants": participants,
        "proposals": proposals,
        "dependencies": dependencies,
        "decided": decided,
        "closed": _closed_payload(cycle, rows, _basis_display(conn, rows)) if closed else None,
        "suggested": _suggested_payload(rows, coordinator, counters, current, digest),
        "digest": digest,
    }


def refuse_legacy_writes(snapshot: Mapping, where: str) -> None:
    """Older-client detection (triage lanes §9, D9): raise ValueError naming
    the findings and the remedy when an OPEN cycle of `snapshot`
    (cycle_snapshot) holds a proposal an older client wrote into
    suggested_*. A closed cycle is never refused: its export lists them
    under cycle.legacy_writes. export_triage, accept_suggestions, a version 2
    decision text and close_triage call it."""
    legacy = snapshot["legacy_writes"]
    if not legacy or snapshot["cycle"]["closed_at"] is not None:
        return
    raise ValueError(
        f"{where}: triage cycle {snapshot['cycle']['code']}: "
        + ", ".join(f"K-{seq}" for seq in legacy)
        + " carry a proposal written by an older dct client, which does not know the "
        "participant model — submit those proposals again with the current client "
        "(suggest_findings), then retry")


def _blind_export(snap: Mapping) -> dict:
    """The blind projection of a cycle (§5.1): what both sides of the
    exchange may read — no recommendation, option rationale, §4 flag, class,
    reviewer, earlier occurrence, verification author / reason / previous
    values, participant, proposal, position, lane, annotation, dependency,
    decision, digest or plain layer."""
    cycle = snap["cycle"]
    cards = []
    for r in snap["rows"]:
        full = _card(r, snap["options"][r["id"]], [])
        cards.append({
            **{k: full[k] for k in ("id", "title", "area", "S", "O", "E", "K", "origin",
                                    "type", "fp", "ctx")},
            "opts": [{"k": o["k"], "t": o["t"]} for o in full["opts"]],
            "verified": [{"result": v["result"], "text": v["text"], "evidence": v["evidence"]}
                         for v in snap["verifications"][r["id"]]],
        })
    return {
        "cycle": {"code": cycle["code"], "topic": cycle["topic"], "project": snap["project"],
                  "language": cycle["language"], "rubric_version": cycle["rubric_version"],
                  "scope": cycle["scope"], "base_commit": cycle["base_commit"]},
        "cards": cards,
    }


def export_triage(
    engine: sa.Engine, cycle: int | str, *, project: str | None = None, blind: bool = False,
) -> dict:
    """A cycle's page data (triage lanes §5) → {version: 2, cycle, cards,
    participants, proposals, dependencies, decided, closed, suggested,
    digest}, read in ONE read transaction (project_transaction: REPEATABLE
    READ on PostgreSQL, an explicit BEGIN on SQLite).

    `cycle` = id, or code with `project` (resolve_cycle).
    - cycle: the cycle's fields + `lanes` (true when the cycle has a counter
      voice) + `legacy_writes` ['K-<n>'…] for a CLOSED cycle an older client
      wrote proposals to (absent otherwise).
    - cards (by seq): the page's card fields (`reviewers` when recorded),
      `baseline` {dec, opt} (the coordinator's baseline position, §2.2 —
      rubric.baseline_position, on every card, proposals or not; inside the
      digest like every card key), and only when set: `prev` {cycle, id,
      dec, opt, basis} (#992), `lane`,
      `agreed: true`, `positions` [{dec, opt, by: [labels], coordinator}]
      (whenever proposals is not null), `orig` {S|O|E: the reviewer's
      value}, `verified` [{result, text, evidence, by, date, changed: {S|O|E:
      {from, to}}, reason}] oldest first, `decided_before: true`, `diff`
      {text, by}, `exchange`, `same_fix`, `spot: true` — all of them
      DERIVED_CARD_KEYS, so an exported card records back unchanged.
    - participants [{id, label, role, withdrawn}], coordinator first.
    - proposals {K-n: [coordinator entry {by, role, baseline: {dec, opt}} +
      its current row's {dec, opt, note, rev, stale, was: {dec, opt},
      reason} when it has one; then each counter with a current row, by
      participant id]} when the cycle has any current proposal row or a
      counter voice, else null.
    - dependencies [{first, opt, then, effect, why, text}] (live pairs).
    - decided: an OPEN cycle's recorded decisions {K-n: {dec, opt, basis}}
      (null when none, and for a closed cycle).
    - closed: the closed record of a closed cycle (_closed_payload: answers
      with `origin`, `basis`, `accepted` / `auto` when set), else null.
    - suggested: the version 1 view (_suggested_payload) or null.
    - digest: triage_derive.triage_digest of the cycle id, cards,
      participants, proposals and dependencies exactly as exported.
    The values are the stored texts, unescaped; embed them in a page only
    through page_constants_json (K-1).

    `blind=True` → the blind projection (§5.1) {cycle: {code, topic,
    project, language, rubric_version, scope, base_commit}, cards: [{id,
    title, area, S, O, E, K, origin, type, fp, ctx, opts: [{k, t}],
    verified: [{result, text, evidence}]}]}.

    Refused (ValueError): an OPEN cycle holding a proposal an older client
    wrote (refuse_legacy_writes, §9), and an OPEN cycle an older client
    opened that no bootstrap has taken over yet (the refusal names `dct db
    upgrade`) — neither for the blind projection, which shows no proposal. A
    closed cycle is never refused."""
    if not isinstance(blind, bool):
        raise ValueError(f"export_triage: blind must be true or false, got {blind!r}")  # noqa: TRY004 — every refusal is a ValueError
    snapshot = _read_snapshot(engine, cycle, project, "export_triage", blind=blind)
    if blind:
        return _blind_export(snapshot)
    refuse_legacy_writes(snapshot, "export_triage")
    return snapshot["export"]


def export_triage_pair(engine: sa.Engine, cycle: int | str, *,
                       project: str | None = None) -> dict:
    """Both projections of ONE read of a cycle → {"export": export_triage's
    version 2 dict, "blind": its blind projection} — what `dct triage page`
    writes as the page and cards.json and as cards-blind.json, so the
    counter-model's input never describes another state of the cycle than
    the page. `cycle` and `project` as in export_triage; refused as
    export_triage (without blind) refuses."""
    snapshot = _read_snapshot(engine, cycle, project, "export_triage")
    refuse_legacy_writes(snapshot, "export_triage")
    return {"export": snapshot["export"], "blind": _blind_export(snapshot)}


def _read_snapshot(engine: sa.Engine, cycle: int | str, project: str | None,
                   where: str, *, blind: bool = False) -> dict:
    """cycle_snapshot of the cycle `cycle` (id, or code with `project`) in
    ONE read transaction (project_transaction: REPEATABLE READ on
    PostgreSQL, an explicit BEGIN on SQLite); `blind` as cycle_snapshot."""
    with engine.connect() as conn:
        cycle_id, project_id = _resolve_cycle(conn, project, cycle)
        slug = conn.execute(
            sa.select(projects.c.slug).where(projects.c.id == project_id)).scalar_one()
    with project_transaction(engine, slug) as (conn, _project_id):
        return cycle_snapshot(conn, cycle_id, where=where, blind=blind)
