"""Derived values of a triage cycle (triage lanes contract §4, #1146, #1148).

Pure: plain dicts and lists in and out, no database and no I/O. The ledger
reads one snapshot of a cycle and feeds it here, so the export, the page
build, the blind export, the digest and every check made under the cycle
lock compute the same voices, positions, lanes, acting dependencies and
digest from the same code.

Findings are identified by their seq (the n of K-n) throughout; an option
key '' and None both mean "no variant".
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable, Mapping

from dct.workflows import rubric

LANE_ORDER: tuple[str, ...] = (
    "key", "dispute", "key_agreed", "agreed_other", "agreed_fix", "incomplete",
)

# A source still open, or decided toward its variant, makes its moot edges act (D2).
_ACTING_SOURCE_DECISIONS = (None, "fix", "verify")


def _opt(value: str | None) -> str | None:
    return value or None


def _voices(participants: Iterable[Mapping]) -> tuple[Mapping, list[Mapping]]:
    """(the coordinator, the counter voices by id); withdrawn counters are not voices."""
    coordinators = [p for p in participants if p["role"] == "coordinator"]
    if len(coordinators) != 1:
        raise ValueError(f"a triage cycle has exactly one coordinator, got {len(coordinators)}")
    counters = sorted((p for p in participants if p["role"] == "counter" and not p["withdrawn"]),
                      key=lambda p: p["id"])
    return coordinators[0], counters


def derive(findings: list[Mapping], participants: list[Mapping],
           proposals: list[Mapping]) -> dict:
    """Voices, positions, completeness, agreement and lanes of a cycle (§4.1, §4.2).

    findings: the live findings, [{seq, type, conflict, cls, rec_opt}] — cls
    the effective class, rec_opt the recommended option's key or None.
    participants: the live participants, [{id, label, role, withdrawn}],
    exactly one with role 'coordinator'. proposals: the CURRENT proposal rows
    only (superseded ones left out), [{seq, participant_id, decision, opt,
    stale, id?, note?}] — id and note only feed `holders`; a row of a
    finding or participant that is not given, or of a withdrawn counter, is
    ignored.

    Returns {"lanes": bool, "findings": {seq: {"baseline": {dec, opt},
    "positions": [{dec, opt, by: [labels], coordinator: bool, holders:
    {proposals: [row ids], baseline: {dec, opt} | None, notes: [(label,
    note)]}}], "complete", "agreed", "lane"}}}. positions are the distinct
    (decision, opt) pairs of the voices, the coordinator's first, then in
    order of the first voice holding each (counters by participant id);
    `holders` names what holds each — the voices' current rows and notes in
    the order of `by`, and the baseline when the coordinator holds it
    without a row — and is not exported (the accepted line and
    accept_suggestions read it). lanes is False when the cycle has no
    counter voice; every lane is then None.

    Raises ValueError when the coordinator is missing or not unique, or a
    voice has two current rows on one finding.
    """
    coordinator, counters = _voices(participants)
    voices = [coordinator, *counters]
    voice_ids = {p["id"] for p in voices}
    seqs = {f["seq"] for f in findings}
    current: dict[tuple[int, int], Mapping] = {}
    for row in proposals:
        key = (row["seq"], row["participant_id"])
        if key[0] not in seqs or key[1] not in voice_ids:
            continue
        if key in current:
            raise ValueError(f"participant {key[1]} has two current proposals on K-{key[0]}")
        current[key] = row

    lanes = bool(counters)
    out: dict[int, dict] = {}
    for f in findings:
        seq = f["seq"]
        dec, opt = rubric.baseline_position(f["cls"], f.get("rec_opt"))
        baseline = {"dec": dec, "opt": opt}
        held: dict[tuple[str, str | None], dict] = {}
        coordinator_pos = None
        answered = 0
        for voice in voices:
            row = current.get((seq, voice["id"]))
            if row is not None and not row["stale"]:
                pos = (row["decision"], _opt(row["opt"]))
            elif voice is coordinator:
                pos = (dec, opt)
            else:
                continue
            if voice is coordinator:
                coordinator_pos = pos
            else:
                answered += 1
            holding = held.setdefault(pos, {"by": [], "proposals": [], "baseline": None,
                                            "notes": []})
            holding["by"].append(voice["label"])
            if row is not None and not row["stale"]:
                holding["proposals"].append(row.get("id"))
                holding["notes"].append((voice["label"], row.get("note")))
            else:
                holding["baseline"] = dict(baseline)
        positions = [{"dec": p[0], "opt": p[1], "by": h["by"], "coordinator": p == coordinator_pos,
                      "holders": {k: h[k] for k in ("proposals", "baseline", "notes")}}
                     for p, h in held.items()]
        complete = lanes and answered == len(counters)
        agreed = complete and len(positions) == 1
        out[seq] = {"baseline": baseline, "positions": positions, "complete": complete,
                    "agreed": agreed, "lane": _lane(f, positions, complete) if lanes else None}
    return {"lanes": lanes, "findings": out}


def _lane(finding: Mapping, positions: list[dict], complete: bool) -> str:
    """The first matching lane of §4.2 (D4)."""
    if (finding["type"] == "spec-gap" or finding.get("conflict")
            or finding["cls"] == "decide"):
        variants = {p["opt"] for p in positions}
        shared = len(variants) == 1 and None not in variants
        return "key_agreed" if complete and shared else "key"
    if len(positions) > 1:
        return "dispute"
    if not complete:
        return "incomplete"
    return "agreed_fix" if positions[0]["dec"] == "fix" else "agreed_other"


def _moot_edges(dependencies: Iterable[Mapping]) -> list[Mapping]:
    return [d for d in dependencies if d["effect"] == "moot"]


def moot_cycle(dependencies: list[Mapping]) -> list[int] | None:
    """A loop of the directed `moot` graph (§2.5) → its seqs, or None.

    dependencies: [{first, then, effect, ...}] with first / then as seqs;
    `info` edges are not part of the graph. The loop [a, b, …, z] means
    a → b → … → z → a, starting at its smallest seq; a self-dependency is
    [a]. Deterministic for a given edge set.
    """
    graph: dict[int, list[int]] = {}
    for d in _moot_edges(dependencies):
        graph.setdefault(d["first"], []).append(d["then"])
        graph.setdefault(d["then"], [])
    done: set[int] = set()
    for start in sorted(graph):
        if start in done:
            continue
        path: list[int] = [start]
        on_path = {start}
        stack = [iter(sorted(set(graph[start])))]
        while stack:
            nxt = next(stack[-1], None)
            if nxt is None:
                stack.pop()
                finished = path.pop()
                on_path.discard(finished)
                done.add(finished)
                continue
            if nxt in on_path:
                loop = path[path.index(nxt):]
                low = loop.index(min(loop))
                return loop[low:] + loop[:low]
            if nxt in done:
                continue
            path.append(nxt)
            on_path.add(nxt)
            stack.append(iter(sorted(set(graph[nxt]))))
    return None


def loop_text(loop: list[int]) -> str:
    """A loop of moot_cycle as the refusals name it: 'K-1 → K-2 → K-1'."""
    return " → ".join(f"K-{seq}" for seq in [*loop, loop[0]])


def acting_dependencies(dependencies: list[Mapping],
                        state: Mapping[int, Mapping]) -> dict[int, list[Mapping]]:
    """The `moot` dependencies that ACT, by dependent (§4.3, D2, D3).

    dependencies: the live ones, [{id, first, opt, then, effect}] with first /
    then as seqs. state: {seq: {opt, decision}} — the selected variant and
    the decision of a finding (None for none; a finding missing from state
    has neither). An edge acts when its source's selected variant is the
    trigger and the source's effective decision is none, fix or verify.

    Sources are evaluated in topological order of the moot graph. A dependent
    with an acting edge and no decision of its own in `state` is noted
    automatically, so its own outgoing edges do not act; one that holds a
    decision keeps it (an automatic note never replaces an answer, §6.1) and
    its edges are judged by that decision. `info` edges never act.

    Returns {then seq: [the acting dependency mappings, in input order]},
    only for dependents with at least one. Raises ValueError naming the loop
    when the moot graph has one.
    """
    moot = _moot_edges(dependencies)
    loop = moot_cycle(moot)
    if loop is not None:
        raise ValueError(f"moot dependencies form a loop: {loop_text(loop)}")
    incoming: dict[int, list[Mapping]] = {}
    indegree: dict[int, int] = {}
    for d in moot:
        incoming.setdefault(d["then"], []).append(d)
        indegree[d["then"]] = indegree.get(d["then"], 0) + 1
        indegree.setdefault(d["first"], 0)
    outgoing: dict[int, list[int]] = {}
    for d in moot:
        outgoing.setdefault(d["first"], []).append(d["then"])

    def selected(seq: int) -> str | None:
        return _opt((state.get(seq) or {}).get("opt"))

    decision: dict[int, str | None] = {}
    acting: dict[int, list[Mapping]] = {}
    ready = sorted(seq for seq, n in indegree.items() if n == 0)
    while ready:
        seq = ready.pop(0)
        hits = [d for d in incoming.get(seq, [])
                if _opt(d["opt"]) is not None and selected(d["first"]) == d["opt"]
                and decision[d["first"]] in _ACTING_SOURCE_DECISIONS]
        decision[seq] = (state.get(seq) or {}).get("decision") or None
        if hits:
            acting[seq] = hits
            if decision[seq] is None:
                decision[seq] = "note"
        for nxt in outgoing.get(seq, []):
            indegree[nxt] -= 1
            if indegree[nxt] == 0:
                ready.append(nxt)
        ready.sort()
    return acting


# Keys of an exported card that describe a decision, left out of the digest (§4.4).
_DECISION_CARD_KEYS = frozenset({"decided_before"})
# The decision of a card's earlier occurrence (`prev`, #992): a decision
# recorded in an earlier cycle is decision data too, so it never invalidates
# a page of this cycle; prev's cycle and K-n stay covered.
_PREV_DECISION_KEYS = frozenset({"dec", "opt", "basis"})


def _digest_card(card: Mapping) -> dict:
    out = {k: v for k, v in card.items() if k not in _DECISION_CARD_KEYS}
    if isinstance(out.get("prev"), Mapping):
        out["prev"] = {k: v for k, v in out["prev"].items() if k not in _PREV_DECISION_KEYS}
    return out


def triage_digest(cycle_id: int, cards: list[Mapping], participants: list[Mapping],
                  proposals: Mapping | None, dependencies: list[Mapping]) -> str:
    """The digest of what a page shows of a cycle (§4.4) → sha256 hex.

    The four values exactly as export_triage exports them (cards, the
    participants, the proposals map or None, the dependencies) and the cycle
    id; the decision data are not inputs: a card's decided_before and the
    decision of its earlier occurrence (prev's dec / opt / basis) are
    dropped, so a decision written meanwhile, in this cycle or an earlier
    one, leaves the digest unchanged. Canonical JSON: sorted keys, compact
    separators, UTF-8 without ASCII escaping; values must be JSON-native.
    Inputs are not mutated.
    """
    payload = {
        "cycle": int(cycle_id),
        "cards": [_digest_card(card) for card in cards],
        "participants": participants,
        "proposals": proposals,
        "dependencies": dependencies,
    }
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()
