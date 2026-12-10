"""Triage page builder (#930, #931) — the page is derived from export_triage only.

build_triage_page fills a COPY of a triage template — the one dct ships
(dct/assets/triage-page.html, #991) unless `dct triage page` gets
--template or the config's [triage] template — with a cycle's export: no
database, no I/O, a pure function of (export, template, metadata).

Contracts (spec #930 §2, triage-lanes data contract §8 / D7, K-33 / K-34):
- The page data travels in ONE element of the ORIGINAL template,
  `<script type="application/json" id="triage-data">…</script>` (an element
  inside an HTML comment never counts). Its text is replaced whole by
  page_constants_json of an object with the keys meta, storageKey,
  strings, rubric, version, cards, participants, proposals, dependencies,
  decided, closed, digest (the export's keys of those names), lanes (the
  export's cycle.lanes, false when absent), legacy_writes (the export's
  cycle.legacy_writes) and preview (bool). A key the export does not carry
  is null. The export's version 1 `suggested` view is not page data: the
  page reads proposals. No value can close the element, and JSON.parse of
  the element's text gives every value back exactly.
- Layout preview (#1150, `dct triage page --preview`): the page of any
  cycle, open or closed, as if it were open — closed is null (so the date
  default is the opening date) while every other key is the export's —
  with preview true and its own storage key (below). The page then shows
  page.status_preview and starts its decision text's header with
  `[<text.preview>]`, which parse_decision_batch refuses: a preview never
  records anything.
- Refused with ValueError naming the block: a template without it, with
  more than one, with one of another type, or one that still declares a
  constant for the build to fill — `const CARDS | CLOSED | SUGGESTED |
  STRINGS =` followed by `null`, `[` or `{` in a <script>. That search is
  plain text, no lexer: the declaration quoted in a script string or
  comment refuses the template too.
- Placeholders are validated in the ORIGINAL template, outside the block:
  {{TOPIC}}, {{PROJECT}}, {{CONTEXT}}, {{DATE}}, the whole {{LEDE …}}
  token, {{project}} and {{topic}} — plus, permanently, their pre-#991
  Polish names {{TEMAT}}, {{PROJEKT}}, {{KONTEKST}}, {{DATA}}, {{projekt}},
  {{temat}} (PLACEHOLDER_ALIASES); any other {{…}} is refused naming it,
  and so is any placeholder inside a <script>: scripts read the block.
  Every span of the template is substituted ONCE and the inserted data is
  never re-scanned: a finding quoting `{{TOPIC}}` or `const CLOSED` stays
  literal. Metadata is plain text, HTML-escaped (& < > " ') and kept as
  given, line breaks included; {{project}} / {{topic}} are the storage-key
  slugs.
- meta = {topic, project}: the topic the page's decision text puts on its
  one header line, with every run of whitespace — line separators included
  (\\n, \\r, U+2028, U+2029, U+0085, …: everything str.split() and
  str.splitlines() break on) — collapsed to one space and the ends trimmed
  AT BUILD TIME (K-33), so the parser (parse_decision_batch) never meets a
  topic split over lines; project = the project slug. The cycle's topic and
  a --topic override alike; the stored topic and the HTML context are
  untouched.
- storageKey (K-34) = `triage-<project slug>-<code slug>-c<cycle id>-v1`
  (`…-c<cycle id>-v1` when the code folds to nothing) — the immutable cycle
  id at the unambiguous end makes the key injective (slugs may contain '-'
  and 'c<digits>', so with the id in the middle `p`/1/"c2-x" and `p-c1`/2/
  "x" collided), the slugs only make it readable. A layout preview's key
  ends `-c<cycle id>-preview-v1` instead: a real key's last segment before
  `-v1` is always `c<digits>`, so no preview ever reads or overwrites a
  real page's draft. A draft kept in the browser under an older key is not
  migrated and may be lost — the ledger's decisions and proposals are not
  affected.
- rubric = the cycle's rubric_version; strings = the string table of the
  cycle's language (#991, triage_strings.strings).
- Defaults (deterministic — no clock): topic = the cycle's topic, project =
  the cycle's project, context = the cycle's scope, else its code, date =
  the close date of a closed cycle, else the cycle's opening date, lede =
  default_lede(export) — in the cycle's language (#991), like strings.
"""

from __future__ import annotations

import html
import re
import unicodedata
from collections.abc import Mapping
from html.parser import HTMLParser
from pathlib import Path

from dct.workflows import triage_strings
from dct.workflows.triage import page_constants_json

# The template dct ships (#991): used when neither --template nor the
# config's [triage] template names another.
SHIPPED_TEMPLATE = Path(__file__).resolve().parent.parent / "assets" / "triage-page.html"

DATA_BLOCK_ID = "triage-data"
PREVIEW_KEY_SUFFIX = "-preview"
DATA_BLOCK_TYPE = "application/json"
_DATA_BLOCK_TAG = f'<script type="{DATA_BLOCK_TYPE}" id="{DATA_BLOCK_ID}">'
# Metadata placeholders (plain text) and the storage-key slug placeholders;
# {{LEDE …}} is matched as a whole token (_LEDE). The Polish names of the
# templates written before #991 stay accepted as permanent aliases.
TEXT_PLACEHOLDERS = ("TOPIC", "PROJECT", "CONTEXT", "DATE")
SLUG_PLACEHOLDERS = ("project", "topic")
PLACEHOLDER_ALIASES = {"TEMAT": "TOPIC", "PROJEKT": "PROJECT", "KONTEKST": "CONTEXT",
                       "DATA": "DATE", "projekt": "project", "temat": "topic"}
_PLACEHOLDER = re.compile(r"\{\{([^{}]*)\}\}")
_LEDE = re.compile(r"LEDE(?:\s.*)?", re.DOTALL)

_SCRIPT_OPEN = re.compile(r"<script\b[^>]*>", re.IGNORECASE)
_SCRIPT_CLOSE = re.compile(r"</script", re.IGNORECASE)
# The JS-constant transport required these initializers, so every template
# written for it matches.
_CONSTANT_DECLARATION = re.compile(
    r"(?<![A-Za-z0-9_$])const\s+(CARDS|CLOSED|SUGGESTED|STRINGS)\s*=\s*"
    r"(?:null(?![A-Za-z0-9_$])|[\[{])")


def default_lede(export: Mapping) -> str:
    """The lede when none is given, in the cycle's language: card count,
    rubric version, cycle code and one sentence of legend (#991, from the
    string table — triage_strings.lede)."""
    cycle = export["cycle"]
    return triage_strings.lede(cycle_language(export), len(export["cards"]),
                               cycle["rubric_version"], cycle["code"])


def cycle_language(export: Mapping) -> str:
    """The page language of the exported cycle (#991) — a shipped code."""
    return triage_strings.check_language(export["cycle"].get("language"),
                                         "export: cycle.language")


def storage_slug(text: str) -> str:
    """`text` as a storage-key slug: accents folded (NFKD → ASCII), lowercase,
    every run of other characters one '-', no leading / trailing '-'; may be
    empty."""
    folded = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode("ascii")
    return re.sub(r"[^a-z0-9]+", "-", folded.lower()).strip("-")


def storage_key_parts(export: Mapping) -> dict[str, str]:
    """The storage-key slugs of a cycle (K-34): project = the project slug
    ('project' when it folds to nothing), topic = '<code slug>-' (when the
    code folds to something) + 'c<cycle id>' — the id last. The cycle's
    language never changes (#991), so the key needs no language part."""
    cycle = export["cycle"]
    code = storage_slug(str(cycle["code"]))
    return {
        "project": storage_slug(str(cycle["project"])) or "project",
        "topic": (f"{code}-" if code else "") + f"c{cycle['id']}",
    }


# ── template scan ────────────────────────────────────────────────────────────


class _StartTag(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.attrs: dict[str, str] = {}

    def handle_starttag(self, tag, attrs):
        self.attrs = {name: value or "" for name, value in attrs}


def _attributes(start_tag: str) -> dict[str, str]:
    parser = _StartTag()
    parser.feed(start_tag)
    return parser.attrs


def _script_elements(template: str) -> list[tuple[dict[str, str], int, int]]:
    """(attributes, body start, body end) of every <script> element, HTML
    comments skipped."""
    elements = []
    i = 0
    while True:
        comment = template.find("<!--", i)
        opening = _SCRIPT_OPEN.search(template, i)
        if opening is None:
            return elements
        if 0 <= comment < opening.start():
            end = template.find("-->", comment + 4)
            if end < 0:
                raise ValueError("template: an HTML comment is never closed (<!-- without -->)")
            i = end + 3
            continue
        closing = _SCRIPT_CLOSE.search(template, opening.end())
        if closing is None:
            raise ValueError("template: a <script> element is never closed")
        elements.append((_attributes(opening.group(0)), opening.end(), closing.start()))
        i = closing.end()


def _data_block(template: str) -> tuple[tuple[int, int], list[tuple[int, int]]]:
    """→ ((start, end) of the data block's text, [(start, end)] of every
    other script body); ValueError on a template the module docstring's
    contract refuses."""
    elements = _script_elements(template)
    blocks = [e for e in elements if e[0].get("id") == DATA_BLOCK_ID]
    others = [(start, end) for attrs, start, end in elements
              if attrs.get("id") != DATA_BLOCK_ID]
    for start, end in others:
        declaration = _CONSTANT_DECLARATION.search(template, start, end)
        if declaration is not None:
            raise ValueError(
                f"template: a <script> declares 'const {declaration.group(1)}' for the build "
                f"to fill — dct writes the page data into one {_DATA_BLOCK_TAG} block "
                "instead, read with JSON.parse (#931): drop the [triage] template setting / "
                "--template to use the shipped template, or port the template to the block")
    if not blocks:
        raise ValueError(f"template: no {_DATA_BLOCK_TAG} block — the page data travels "
                         "in that one element")
    if len(blocks) > 1:
        raise ValueError(f"template: the {DATA_BLOCK_ID} block occurs {len(blocks)} times — "
                         f"exactly one {_DATA_BLOCK_TAG} expected")
    attrs, start, end = blocks[0]
    kind = attrs.get("type", "")
    if kind.strip().lower() != DATA_BLOCK_TYPE:
        raise ValueError(f"template: the {DATA_BLOCK_ID} block must be {_DATA_BLOCK_TAG}, "
                         f"got type={kind!r}")
    return (start, end), others


# ── plain-language layer (#988) ──────────────────────────────────────────────

PLAIN_FILENAME = "plain.json"
# The fields a template's PLAIN slot reads per card; `opts` maps option keys
# to text, every other field is text.
_PLAIN_CARD_TEXT_FIELDS = ("title", "problem", "was", "fix", "codex", "amends")


def no_duplicate_keys(pairs: list) -> dict:
    """json.loads' object_pairs_hook that refuses a duplicate key at any
    level (ValueError naming it): json.loads alone keeps the last value
    silently, so a caller would validate something other than the file."""
    out: dict = {}
    for key, value in pairs:
        if key in out:
            raise ValueError(f"duplicate key {key!r} in a JSON object")
        out[key] = value
    return out


def no_json_constants(name: str):
    """json.loads' parse_constant that refuses NaN, Infinity and -Infinity
    (ValueError naming it): Python reads them, but they are not JSON, so a
    strict reader of the same file would refuse it."""
    raise ValueError(f"{name} is not JSON (no number has that spelling)")


def strict_json_loads(text: str):
    """json.loads of a file dct reads (`dct triage --from-file`, the plain
    layer) refusing what json.loads alone lets through: a duplicate key at
    any level (no_duplicate_keys) and NaN / Infinity / -Infinity
    (no_json_constants), both as ValueError naming the culprit; invalid JSON
    raises json.JSONDecodeError (itself a ValueError)."""
    import json

    return json.loads(text, object_pairs_hook=no_duplicate_keys, parse_constant=no_json_constants)


def validate_plain_layer(text: str, export: Mapping) -> int:
    """Check a plain-language layer (`plain.json`, #988) against a cycle's
    export → the number of cards it names. Pure: no I/O.

    Shape: a JSON object with `cards` — a non-empty object keyed by the
    export's card ids (`K-<n>`, exactly as its cards spell them) — and optional
    `by` / `date` strings; any other top-level key is the author's metadata
    and is kept. Per card an object of optional fields: title, problem, was,
    fix, codex, amends (strings) and opts (an object mapping that card's own
    option keys to strings). ValueError, naming the culprit, on invalid JSON
    (strict_json_loads: a duplicate key at any level, NaN or ±Infinity
    included), a key no card carries, an unknown field, an
    option key the card does not have or a non-string text — a typo would
    otherwise make the page silently show the full text instead."""
    import json

    try:
        data = strict_json_loads(text)
    except json.JSONDecodeError as exc:
        raise ValueError(f"plain: not valid JSON — {exc}") from None
    except ValueError as exc:
        raise ValueError(f"plain: {exc}") from None
    if not isinstance(data, dict):
        raise ValueError("plain: the file must be a JSON object {by, date, cards}")  # noqa: TRY004 — every refusal is a ValueError
    for key in ("by", "date"):
        if key in data and not isinstance(data[key], str):
            raise ValueError(f"plain: {key} must be a string")
    cards = data.get("cards")
    if not isinstance(cards, dict) or not cards:
        raise ValueError("plain: cards must be a non-empty object keyed by K-<n>")
    options = {c["id"]: {o["k"] for o in c.get("opts", [])} for c in export["cards"]}
    unknown = [k for k in cards if k not in options]
    if unknown:
        raise ValueError(f"plain: no card {', '.join(map(repr, unknown))} in cycle "
                         f"{export['cycle']['code']!r} (cards: {', '.join(options) or 'none'})")
    for key, card in cards.items():
        if not isinstance(card, dict):
            raise ValueError(f"plain: {key} must be an object of texts")  # noqa: TRY004 — every refusal is a ValueError
        for field, value in card.items():
            if field == "opts":
                if not isinstance(value, dict):
                    raise ValueError(f"plain: {key}.opts must be an object {{option key: text}}")
                for opt, opt_text in value.items():
                    if opt not in options[key]:
                        raise ValueError(
                            f"plain: {key}.opts names option {opt!r}, the card has "
                            f"{', '.join(sorted(options[key])) or 'none'}")
                    if not isinstance(opt_text, str):
                        raise ValueError(f"plain: {key}.opts[{opt!r}] must be a string")  # noqa: TRY004 — every refusal is a ValueError
            elif field in _PLAIN_CARD_TEXT_FIELDS:
                if not isinstance(value, str):
                    raise ValueError(f"plain: {key}.{field} must be a string")
            else:
                raise ValueError(
                    f"plain: {key} has unknown field {field!r} (known: "
                    f"{', '.join((*_PLAIN_CARD_TEXT_FIELDS, 'opts'))})")
    return len(cards)


# ── build ────────────────────────────────────────────────────────────────────


def _text(value, label: str) -> str:
    if not isinstance(value, str):
        raise ValueError(f"build_triage_page: {label} must be a string, got {value!r}")  # noqa: TRY004 — every refusal is a ValueError
    return value


def build_triage_page(
    export: Mapping,
    template_html: str,
    *,
    topic: str | None = None,
    project_slug: str | None = None,
    context: str | None = None,
    lede: str | None = None,
    date: str | None = None,
    preview: bool = False,
) -> str:
    """The triage page of one cycle: `template_html` with its data block and
    its placeholders filled from `export` (export_triage's dict) → the page
    HTML; with `preview` its layout preview (module docstring). None
    metadata takes the defaults of the module docstring; every given value
    must be a string (shown as plain text). ValueError on a template the
    module docstring's contract refuses, an export without its cycle /
    cards, or a `preview` that is not a bool."""
    if not isinstance(preview, bool):
        raise ValueError(f"build_triage_page: preview must be true or false, got {preview!r}")  # noqa: TRY004 — every refusal is a ValueError
    if not isinstance(template_html, str):
        raise ValueError("build_triage_page: the template must be a string")  # noqa: TRY004 — every refusal is a ValueError
    if not isinstance(export, Mapping) or not isinstance(export.get("cycle"), Mapping) \
            or not isinstance(export.get("cards"), list):
        raise ValueError("build_triage_page: export must be export_triage's dict "  # noqa: TRY004 — every refusal is a ValueError
                         "(cycle, cards, …)")
    cycle = export["cycle"]
    closed = None if preview else export.get("closed")
    language = cycle_language(export)
    values = {
        "TOPIC": _text(cycle["topic"] if topic is None else topic, "topic"),
        "PROJECT": _text(cycle["project"] if project_slug is None else project_slug,
                         "project_slug"),
        "CONTEXT": _text((cycle.get("scope") or cycle["code"]) if context is None else context,
                         "context"),
        "DATE": _text((closed["date"] if closed else str(cycle["opened_at"])[:10])
                      if date is None else date, "date"),
        "LEDE": _text(default_lede(export) if lede is None else lede, "lede"),
    }
    slugs = storage_key_parts(export)
    (block_start, block_end), scripts = _data_block(template_html)
    data = {
        "meta": {"topic": " ".join(values["TOPIC"].split()), "project": slugs["project"]},
        "storageKey": f"triage-{slugs['project']}-{slugs['topic']}"
                      f"{PREVIEW_KEY_SUFFIX if preview else ''}-v1",
        "strings": triage_strings.strings(language),
        "rubric": cycle["rubric_version"],
        "version": export.get("version"),
        "cards": export["cards"],
        "participants": export.get("participants"),
        "proposals": export.get("proposals"),
        "dependencies": export.get("dependencies"),
        "decided": export.get("decided"),
        "closed": closed,
        "digest": export.get("digest"),
        "lanes": bool(cycle.get("lanes")),
        "legacy_writes": cycle.get("legacy_writes"),
        "preview": preview,
    }

    def placeholder(m: re.Match, offset: int) -> str:
        """The replacement of one placeholder of the ORIGINAL template."""
        pos = offset + m.start()
        if any(start <= pos < end for start, end in scripts):
            raise ValueError(
                f"template: placeholder {m.group(0)!r} sits inside a <script> — scripts read "
                f"the page data from the {DATA_BLOCK_ID} block (meta, storageKey)")
        inner = PLACEHOLDER_ALIASES.get(m.group(1), m.group(1))
        if inner in SLUG_PLACEHOLDERS:
            return slugs[inner]
        key = "LEDE" if _LEDE.fullmatch(inner) else inner
        if key not in values:
            raise ValueError(f"template: unknown placeholder {m.group(0)!r}")
        return html.escape(values[key], quote=True)

    head = template_html[:block_start]
    tail = template_html[block_end:]
    return "".join((
        _PLACEHOLDER.sub(lambda m: placeholder(m, 0), head),
        page_constants_json(data),
        _PLACEHOLDER.sub(lambda m: placeholder(m, block_end), tail),
    ))
