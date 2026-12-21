r"""Mechanical markdown parser for dct plans.

Pure — takes file content (str), returns a ParseResult dataclass. No I/O,
no DB, no LLM. Deterministic regex + state machine, code-fence-aware.

Grammar per spec §7:
  1. YAML frontmatter  — skip an initial --- block through its --- or ... delimiter.
  2. Plan ULID anchor  — at most one ``<!-- dct:plan:<ULID> -->`` line (none
                          before the first import); a second one, or one on a
                          checkbox line, stops the parse.
  3. Code fences       — ``` ``` ``` or ``~~~`` open/close; skip rules inside.
  4. Headings          — `^(#{1,6})\s+(.+)$` outside fences.
  5. Section anchor    — a line following a heading may be
                          ``<!-- dct:section:<ULID> parent=<ULID> -->``.
  6. Section type      — regex heuristic on heading text (sprint/task/...).
  7. Checkboxes        — `RE_CHECKBOX` (``x`` in either case).
  8. Checkpoint anchor — ``<!-- dct:cp:<ULID> parent=<ULID> -->`` between
                          ``[x/' ']`` and the text.
  9. Checkpoint state  — reported as 'done' / 'pending' based on
                          ``x`` / ``' '``. Callers decide whether to respect
                          or ignore it (first-import vs rescan, §9.3).

Returns all sections/checkpoints even when they lack ULID anchors — missing
ULIDs are reported as `None`, so callers (ingest.py) can generate and
write-back synchronously (§9.1.3 step 2).
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from typing import Literal

ULID_PATTERN = r"[0-9A-HJKMNP-TV-Z]{26}"

RE_PLAN_ANCHOR = re.compile(
    rf"<!--\s*dct:plan:(?P<ulid>{ULID_PATTERN})\s*-->"
)
RE_SECTION_ANCHOR = re.compile(
    rf"<!--\s*dct:section:(?P<ulid>{ULID_PATTERN})"
    rf"(?:\s+parent=(?P<parent>{ULID_PATTERN}))?\s*-->"
)
RE_RESERVED = re.compile(r"<!--\s*dct\b", re.IGNORECASE)
RE_FRONT_START = re.compile(r"---[ \t]*(?:#.*)?")
RE_FRONT_END = re.compile(r"(?:---|\.\.\.)[ \t]*(?:#.*)?")
RE_CP_MARKER = re.compile(r"<!--\s*dct:cp:")
RE_CP_ANCHOR = re.compile(
    rf"{RE_CP_MARKER.pattern}(?P<ulid>{ULID_PATTERN})"
    rf"(?:\s+parent=(?P<parent>{ULID_PATTERN}))?\s*-->"
)

RE_HEADING = re.compile(r"^(?P<hashes>#{1,6})\s+(?P<text>.+?)\s*$")
RE_CHECKBOX = re.compile(
    r"^(?P<indent>\s*)-\s+\[(?P<state>[ xX])\]\s+(?P<rest>.*)$"
)
RE_FENCE = re.compile(r"^(?P<indent>\s*)(?P<marker>```+|~~~+)(?P<info>.*)$")

# Confidence-high patterns for section_type classification.
# Ordering matters — first match wins. All case-insensitive.
SECTION_TYPE_RULES: list[tuple[str, re.Pattern[str]]] = [
    ("sprint", re.compile(r"^sprint\s+[\d.]+", re.IGNORECASE)),
    ("phase", re.compile(r"^phase\s+([\d]+|[a-z])\b", re.IGNORECASE)),
    ("task", re.compile(r"^task\s+[\w.-]+", re.IGNORECASE)),
    ("block", re.compile(r"^block\s+[a-z]\d*", re.IGNORECASE)),
    ("milestone", re.compile(r"^milestone\s+[ma-z]\d+", re.IGNORECASE)),
    ("decision", re.compile(r"^adr[- ]\d+", re.IGNORECASE)),
    ("changelog", re.compile(r"^(added|changed|fixed|removed)\s*$", re.IGNORECASE)),
    ("adr_section", re.compile(r"^(context|decision|consequences|alternatives)\s*$", re.IGNORECASE)),
    ("reference", re.compile(r"^(appendix|references?|open\s+questions?)\b", re.IGNORECASE)),
    # Numbered spec/plan headings like "1. Problem", "4.1 Glossary",
    # "9.1.1 Discovery", and "9.1 `/dct-import` — discover". These are
    # narrative chapters (prose) — not sprints, not tasks, not references.
    # Placed last so specific patterns above (sprint/phase/task/etc.) still
    # win when the heading starts with e.g. "1. Sprint Foo" (matches sprint
    # pattern via the `Sprint` word). The trailing `\S` (non-whitespace)
    # requirement excludes lone numbers like "1." with no title while
    # accepting titles that start with backticks, brackets, parens, etc.
    ("prose", re.compile(r"^\d+(\.\d+)*\.?\s+\S", re.IGNORECASE)),
]


@dataclass
class ParsedSection:
    """A heading-anchored section in the plan. `ulid`/`parent_ulid`=None → caller must mint."""

    heading: str
    depth: int
    slug: str
    sort_order: int
    section_type: str
    section_type_confidence: Literal["high", "low"] = "high"
    ulid: str | None = None
    parent_ulid: str | None = None
    # Line positions — 1-based, used by writer to inject ULIDs.
    heading_line: int = -1
    anchor_line: int | None = None  # existing anchor line if present
    source_lines: str | None = None  # "5-87" span; filled on finalize


@dataclass
class ParsedCheckpoint:
    """A `- [ ]` / `- [x]` item under a section."""

    text: str
    initial_state: Literal["pending", "done"]
    sort_order: int
    ulid: str | None = None
    parent_section_ulid: str | None = None
    checkbox_line: int = -1
    source_lines: str | None = None
    has_anchor: bool = False


@dataclass
class ParseResult:
    plan_ulid: str | None = None
    plan_anchor_line: int | None = None  # 1-based line where the plan anchor sits, if any
    sections: list[ParsedSection] = field(default_factory=list)
    checkpoints: list[ParsedCheckpoint] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    front_matter_end: int = 0


def slugify(text: str) -> str:
    """Produce a URL-friendly kebab-case slug from heading text.

    - Strip NFKD combining marks (so `Łąka` → `laka`).
    - Lowercase.
    - Replace non-alphanumeric runs with a single hyphen.
    - Trim edge hyphens; clamp to 200 chars.
    """
    normalized = unicodedata.normalize("NFKD", text)
    stripped = "".join(c for c in normalized if not unicodedata.combining(c))
    lower = stripped.lower()
    slug = re.sub(r"[^a-z0-9]+", "-", lower).strip("-")
    return slug[:200]


def classify_heading(text: str) -> tuple[str, Literal["high", "low"]]:
    """Return (section_type, confidence) for a heading text.

    High-confidence patterns in SECTION_TYPE_RULES win first-match.
    Everything else falls back to ('uncertain', 'low') for LLM review
    downstream (or 'generic' if the caller disables classification).
    """
    for kind, pattern in SECTION_TYPE_RULES:
        if pattern.match(text):
            return kind, "high"
    return "uncertain", "low"


def _front_matter_end(lines: list[str]) -> int:
    if not lines or not RE_FRONT_START.fullmatch(lines[0]):
        return 0
    for number, line in enumerate(lines[1:], 2):
        if RE_FRONT_END.fullmatch(line):
            return number
    raise ValueError("Unclosed YAML front matter at line 1")


def _reserved_anchor(line: str, number: int) -> re.Match[str] | None:
    marker = RE_RESERVED.search(line)
    if not marker:
        return None
    for pattern in (RE_PLAN_ANCHOR, RE_SECTION_ANCHOR, RE_CP_ANCHOR):
        match = pattern.match(line, marker.start())
        if match and not RE_RESERVED.search(line, match.end()):
            return match
    kind = "checkpoint" if RE_CHECKBOX.match(line) else "DCT"
    raise ValueError(f"Invalid or repeated {kind} anchor at line {number}")


def parse_plan(content: str) -> ParseResult:
    """Line numbers refer to the unmodified source, starting at one."""
    result = ParseResult()
    lines = content.removeprefix("\ufeff").splitlines()
    result.front_matter_end = _front_matter_end(lines)

    in_fence = False
    fence_marker: str | None = None

    last_heading_index: int | None = None
    heading_stack: list[tuple[int, int]] = []
    # Anchors can follow headings, so parent IDs are resolved after parsing.
    section_parent_index: dict[int, int | None] = {}

    section_counter = 0
    checkpoint_counter = 0

    for i, line in enumerate(lines, start=1):
        if i <= result.front_matter_end:
            continue
        fence_match = RE_FENCE.match(line)
        if fence_match:
            marker = fence_match.group("marker")[:3]
            if not in_fence:
                in_fence = True
                fence_marker = marker
            else:
                if fence_marker and marker == fence_marker:
                    in_fence = False
                    fence_marker = None
            continue

        if in_fence:
            continue

        marker = _reserved_anchor(line, i)
        checkbox_match = RE_CHECKBOX.match(line)
        heading_match = RE_HEADING.match(line)
        if marker and marker.re is RE_PLAN_ANCHOR:
            if result.plan_ulid is not None or checkbox_match:
                raise ValueError(f"Invalid or repeated plan anchor at line {i}")
            result.plan_ulid = marker.group("ulid")
            result.plan_anchor_line = i
        if marker and marker.re is RE_CP_ANCHOR and not checkbox_match:
            raise ValueError(f"Misplaced checkpoint anchor at line {i}")
        if marker and marker.re is RE_SECTION_ANCHOR and (
            last_heading_index is None or heading_match or checkbox_match
        ):
            raise ValueError(f"Misplaced section anchor at line {i}")
        if heading_match:
            hashes = heading_match.group("hashes")
            text = heading_match.group("text").strip()
            depth = len(hashes)
            section_type, confidence = classify_heading(text)
            section = ParsedSection(
                heading=text,
                depth=depth,
                slug=slugify(text),
                sort_order=section_counter * 10,
                section_type=section_type,
                section_type_confidence=confidence,
                heading_line=i,
            )
            section_counter += 1

            while heading_stack and heading_stack[-1][0] >= depth:
                heading_stack.pop()
            parent_section_index = heading_stack[-1][1] if heading_stack else None

            result.sections.append(section)
            current_index = len(result.sections) - 1
            heading_stack.append((depth, current_index))
            last_heading_index = current_index

            section_parent_index[current_index] = parent_section_index
            continue

        section_anchor_match = marker if marker and marker.re is RE_SECTION_ANCHOR else None
        if section_anchor_match and last_heading_index is not None:
            target = result.sections[last_heading_index]
            if target.ulid is None:
                target.ulid = section_anchor_match.group("ulid")
                target.parent_ulid = section_anchor_match.group("parent")
                target.anchor_line = i
            else:
                result.warnings.append(
                    f"duplicate_section_anchor at line {i} for heading "
                    f"'{target.heading}' — first anchor preserved"
                )
            continue

        if checkbox_match:
            state_char = checkbox_match.group("state").lower()
            rest = checkbox_match.group("rest")

            if marker:
                cp_ulid = marker.group("ulid")
                cp_parent = marker.group("parent")
                text = line[marker.end():].strip()
            else:
                cp_ulid = None
                cp_parent = None
                text = rest.strip()

            if last_heading_index is None:
                result.warnings.append(
                    f"orphan_checkpoint at line {i}: no preceding heading"
                )
                # Keep orphans visible so the author can repair the source.
                parent_section_ulid = None
            else:
                parent_section_ulid = result.sections[last_heading_index].ulid

            if (
                cp_parent is not None
                and parent_section_ulid is not None
                and cp_parent != parent_section_ulid
            ):
                result.warnings.append(
                    f"parent_mismatch at line {i}: checkpoint parent={cp_parent} "
                    f"but enclosing section={parent_section_ulid}"
                )

            result.checkpoints.append(ParsedCheckpoint(
                text=text,
                initial_state="done" if state_char == "x" else "pending",
                sort_order=checkpoint_counter * 10,
                ulid=cp_ulid,
                parent_section_ulid=cp_parent or parent_section_ulid,
                checkbox_line=i,
                has_anchor=marker is not None,
            ))
            checkpoint_counter += 1

    for idx, section in enumerate(result.sections):
        parent_idx = section_parent_index.get(idx)
        if parent_idx is not None:
            parent_section = result.sections[parent_idx]
            if section.parent_ulid is None:
                section.parent_ulid = parent_section.ulid

    if result.plan_ulid is None:
        result.warnings.append("plan_anchor_missing")

    return result
