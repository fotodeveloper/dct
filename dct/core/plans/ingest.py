"""Ingest pipeline — glue from markdown file to DB state.

Flow per spec §9.1.3:
  1. Read + parse (parser.parse_plan).
  2. Ensure every parsed element has a ULID; fill missing parents.
  3. If any ULID was generated → write file atomically.
  4. Compute sha256 → source_hash.
  5. first-import (no plans row, or imported_at=NULL) vs re-sync.
  6. Upsert plans + sections + checkpoints (parent FK resolution via ulid→id map).
  7. On first import only: respect MD checkbox `[x]` as `status='done'`.
  8. Optional: resolve uncertain sections via the configured provider.
  9. Stamp imported_at on first import; always update source_hash.

Deliberately keeps no global state — all intermediate maps are local.
"""

from __future__ import annotations

import hashlib
import json
import os
import stat
import sys
import tempfile
from bisect import bisect_left
from copy import deepcopy
from dataclasses import asdict, dataclass, field
from itertools import count
from pathlib import Path

import sqlalchemy as sa

from dct.config import ClassificationConfig, load_config
from dct.core.ids import new_ulid
from dct.core.plans import classify as classify_mod
from dct.core.plans.classification import (
    _validate_config,
    apply_automatic,
    infer,
    manual_owned,
    snapshot_section,
)
from dct.core.plans.crud import (
    add_plan_checkpoint,
    add_plan_section,
    create_plan,
    get_plan,
    get_plan_checkpoint_by_ulid,
    get_plan_section_by_ulid,
    set_plan_imported,
    update_plan,
    update_plan_section,
    validate_checkpoint_text,
    validate_plan_identity,
)
from dct.core.plans.parser import (
    RE_CHECKBOX,
    ParseResult,
    parse_plan,
    slugify,
)
from dct.core.projects import resolve_project_id
from dct.db import plan_checkpoints, plan_sections, plans, row_to_dict


@dataclass
class IngestReport:
    plan_id: int
    plan_ulid: str
    is_first_import: bool
    source_hash: str
    sections_created: int = 0
    sections_updated: int = 0
    checkpoints_created: int = 0
    uncertain_resolved: int = 0
    uncertain_remaining: int = 0
    ulids_injected: bool = False
    warnings: list[str] = field(default_factory=list)

    def as_dict(self) -> dict:
        return {
            "plan_id": self.plan_id,
            "plan_ulid": self.plan_ulid,
            "is_first_import": self.is_first_import,
            "source_hash": self.source_hash,
            "sections_created": self.sections_created,
            "sections_updated": self.sections_updated,
            "checkpoints_created": self.checkpoints_created,
            "uncertain_resolved": self.uncertain_resolved,
            "uncertain_remaining": self.uncertain_remaining,
            "ulids_injected": self.ulids_injected,
            "warnings": self.warnings,
        }


# ── ULID + parent fill ────────────────────────────────────────────────────────

def ensure_ulids_and_parents(result: ParseResult, *, mint=None) -> bool:
    """The preview supplies placeholders so parent links follow the same rules as import."""
    if mint is None:
        mint = new_ulid
    changed = False
    if result.plan_ulid is None:
        result.plan_ulid = mint()
        changed = True

    for s in result.sections:
        if s.ulid is None:
            s.ulid = mint()
            changed = True

    stack: list[tuple[int, str]] = []  # (depth, ulid)
    for s in result.sections:
        while stack and stack[-1][0] >= s.depth:
            stack.pop()
        if s.parent_ulid is None and stack:
            s.parent_ulid = stack[-1][1]
            changed = True
        stack.append((s.depth, s.ulid))  # type: ignore[arg-type]

    sections_in_order = sorted(result.sections, key=lambda s: s.heading_line)
    for cp in result.checkpoints:
        if cp.ulid is None:
            cp.ulid = mint()
            changed = True
        if cp.parent_section_ulid is None:
            preceding = [s for s in sections_in_order if 0 < s.heading_line < cp.checkbox_line]
            if preceding:
                cp.parent_section_ulid = preceding[-1].ulid
                changed = True

    return changed


# ── Write-back ────────────────────────────────────────────────────────────────

def write_back_anchors(content: str, result: ParseResult) -> str:
    """Only insert anchors and their separators, even for mixed line endings."""
    bom = "\ufeff" if content.startswith("\ufeff") else ""
    content = content.removeprefix(bom)
    lines = content.splitlines()
    endings = [raw[len(line):] for line, raw in zip(lines, content.splitlines(keepends=True), strict=True)]

    # splitlines also recognizes Unicode separators that Markdown treats as text.
    standard = [i for i, end in enumerate(endings) if end in ("\r", "\n", "\r\n")]

    def separator_at(idx):
        if not standard:
            return "\n"
        pos = bisect_left(standard, idx)
        nearby = standard[max(0, pos - 1):pos + 1]
        return endings[min(nearby, key=lambda i: abs(i - idx))]

    for cp in result.checkpoints:
        if cp.ulid is None or not 1 <= cp.checkbox_line <= len(lines):
            continue
        idx = cp.checkbox_line - 1
        original = lines[idx]
        match = RE_CHECKBOX.match(original)
        if not match or cp.has_anchor:
            continue
        parent = f" parent={cp.parent_section_ulid}" if cp.parent_section_ulid else ""
        pos = match.start("rest")
        lines[idx] = original[:pos] + f"<!-- dct:cp:{cp.ulid}{parent} --> " + original[pos:]

    for section in result.sections:
        if section.ulid is None or section.anchor_line is not None:
            continue
        idx = section.heading_line - 1
        parent = f" parent={section.parent_ulid}" if section.parent_ulid else ""
        separator = separator_at(idx)
        lines[idx] += separator + f"<!-- dct:section:{section.ulid}{parent} -->"

    rendered = [line + end for line, end in zip(lines, endings, strict=True)]
    if result.plan_anchor_line is None and result.plan_ulid:
        at = result.front_matter_end
        anchor = f"<!-- dct:plan:{result.plan_ulid} -->"
        if at and not endings[at - 1]:
            rendered.append(separator_at(at - 1) + anchor)
        else:
            rendered.insert(at, anchor + (separator_at(max(0, at - 1)) if endings else ""))
    return bom + "".join(rendered)


def _has_extended_acl(path: Path) -> bool:
    if sys.platform == "darwin":
        import ctypes
        import errno

        # Darwin does not expose file ACLs via listxattr. sys/acl.h defines
        # ACL_TYPE_EXTENDED as 0x100. ENOENT on an existing file means no ACL.
        lib = ctypes.CDLL(None, use_errno=True)
        lib.acl_get_file.restype = ctypes.c_void_p
        acl = lib.acl_get_file(os.fsencode(path), 0x100)
        if acl:
            lib.acl_free(ctypes.c_void_p(acl))
            return True
        if ctypes.get_errno() == errno.ENOENT and path.is_file():
            return False
        raise OSError("Cannot verify the plan ACL")
    if not sys.platform.startswith("linux") or not hasattr(os, "listxattr"):
        raise OSError("Cannot verify the plan ACL on this platform")
    return any("acl" in name.lower() for name in os.listxattr(path))


def _windows_access(path: Path) -> bytes:
    import ctypes
    from ctypes import wintypes

    # Compare owner, primary group and DACL before putting content into a file
    # that may have inherited different permissions from its directory.
    security = ctypes.WinDLL("advapi32", use_last_error=True).GetFileSecurityW
    security.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, ctypes.c_void_p,
                         wintypes.DWORD, ctypes.POINTER(wintypes.DWORD)]
    security.restype = wintypes.BOOL
    size = wintypes.DWORD()
    flags = 0x01 | 0x02 | 0x04
    security(str(path), flags, None, 0, ctypes.byref(size))
    if not size.value:
        raise ctypes.WinError(ctypes.get_last_error())
    buf = ctypes.create_string_buffer(size.value)
    if not security(str(path), flags, buf, len(buf), ctypes.byref(size)):
        raise ctypes.WinError(ctypes.get_last_error())
    return buf.raw[:size.value]


def _check_anchor_target(path: Path):
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode):
        raise ValueError("Cannot replace a non-regular plan")
    if info.st_nlink > 1:
        raise ValueError("Cannot replace a plan with multiple hard links. Use a separate copy.")
    if os.name == "posix":
        if _has_extended_acl(path):
            raise PermissionError("Cannot guarantee preservation of an extended plan ACL")
        if info.st_uid != os.geteuid() or info.st_mode & (stat.S_ISUID | stat.S_ISGID):
            raise PermissionError("Cannot safely preserve the plan owner or special permissions")
    return info


def write_file_atomic(path: Path, content: str) -> None:
    original = _check_anchor_target(path)
    fd, name = tempfile.mkstemp(dir=path.parent, prefix=".dct-plan-")
    tmp = Path(name)
    try:
        with os.fdopen(fd, "wb") as stream:
            if os.name == "posix":
                if _has_extended_acl(tmp):
                    raise PermissionError("Temporary plan inherits an ACL")
                if os.fstat(fd).st_gid != original.st_gid:
                    os.fchown(fd, -1, original.st_gid)
                if os.fstat(fd).st_gid != original.st_gid:
                    raise PermissionError("Cannot preserve the plan group")
            elif os.name != "nt" or _windows_access(tmp) != _windows_access(path):
                raise PermissionError("Cannot guarantee preservation of the plan ACL")
            stream.write(content.encode("utf-8"))
            stream.flush()
            if os.name == "posix":
                os.fchmod(fd, stat.S_IMODE(original.st_mode))
            replacement = os.fstat(fd)
        current = _check_anchor_target(path)
        if (not os.path.samestat(original, current) or original.st_ctime_ns != current.st_ctime_ns
                or not os.path.samestat(replacement, tmp.lstat())):
            raise ValueError("Plan file changed during anchor write. Preview again.")
        os.replace(tmp, path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


# ── Kind inference from path ──────────────────────────────────────────────────

def infer_kind_from_path(path: Path) -> str:
    """Map a filesystem path to a plan `kind`.

    Order matters — specific dirs first, then filename-based heuristics, then
    a conservative default of 'plan'.
    """
    parts = [p.lower() for p in path.parts]
    name = path.name.lower()

    if "adr" in parts or name.startswith("adr-"):
        return "adr"
    if "specs" in parts or name.endswith("-design.md") or "design-spec" in name:
        return "spec"
    if "plans" in parts:
        return "plan"
    if "retros" in parts or name.startswith("retro-") or "retrospective" in name:
        return "retro"
    if "roadmap" in name:
        return "roadmap"
    if name in {"todos.md", "future.md"} or "backlog" in name:
        return "backlog"
    return "plan"


def _database_target(conn):
    # The read-only SQLite engine uses a creator, so its URL cannot identify the opened file.
    if conn.dialect.name == "sqlite":
        filename = conn.exec_driver_sql("PRAGMA database_list").first()[2]
        return ("sqlite", os.path.realpath(filename) if filename else id(conn.engine.pool))
    address = conn.exec_driver_sql(
        "SELECT current_database(), current_schema(), inet_server_addr()::text, inet_server_port()"
    ).one()
    return ("postgresql", conn.engine.url.host, conn.engine.url.port, conn.engine.url.query.get("host"), *address)


def _prevalidate_anchors(engine, result: ParseResult, project_slug: str, *, bind_target=False):
    with engine.connect() as conn:
        project_id = resolve_project_id(conn, project_slug)
        existing = None
        if result.plan_ulid is not None:
            row = conn.execute(sa.select(plans).where(plans.c.ulid == result.plan_ulid)).first()
            if row is not None:
                if row.deleted_at is not None or row.project_id != project_id:
                    raise ValueError(f"Plan anchor {result.plan_ulid} is deleted or belongs to another project")
                existing = row_to_dict(row)
        plan_id = existing['id'] if existing is not None else None
        section_ulids = [s.ulid for s in result.sections if s.ulid is not None]
        if section_ulids:
            for row in conn.execute(sa.select(plan_sections).where(plan_sections.c.ulid.in_(section_ulids))):
                if row.plan_id != plan_id:
                    raise ValueError(f"Section anchor {row.ulid} belongs to another plan (#{row.plan_id})")
                if row.deleted_at is not None:
                    raise ValueError(f"Section anchor {row.ulid} is deleted")
        stored_checks = set()
        cp_ulids = [cp.ulid for cp in result.checkpoints if cp.ulid is not None]
        if cp_ulids:
            query = sa.select(plan_checkpoints.c.ulid, plan_checkpoints.c.deleted_at,
                              plan_sections.c.plan_id).join(plan_sections,
                plan_checkpoints.c.plan_section_id == plan_sections.c.id).where(
                    plan_checkpoints.c.ulid.in_(cp_ulids))
            for row in conn.execute(query):
                stored_checks.add(row.ulid)
                if row.plan_id != plan_id:
                    raise ValueError(f"Checkpoint anchor {row.ulid} belongs to another plan (#{row.plan_id})")
                if row.deleted_at is not None:
                    raise ValueError(f"Checkpoint anchor {row.ulid} is deleted")
        parents = set(section_ulids)
        for cp in result.checkpoints:
            if cp.ulid in stored_checks:
                continue
            attached = (cp.parent_section_ulid in parents if cp.parent_section_ulid is not None
                        else result.sections and result.sections[0].heading_line < cp.checkbox_line)
            if attached:
                validate_checkpoint_text(cp.text, line=cp.checkbox_line)
        return existing, project_id, _database_target(conn) if bind_target else None


# ── Main ingest function ─────────────────────────────────────────────────────

@dataclass
class _ImportSource:
    path: Path
    content: str
    parsed: ParseResult
    existing: dict | None
    project: str
    project_id: int
    database_target: tuple | None
    resolve: bool
    classification: ClassificationConfig
    raw_hash: str
    slug: str

    @property
    def first(self):
        return self.existing is None or self.existing["imported_at"] is None


def _read_source(engine, file_path, project_slug, auto_resolve_uncertain, *, bind_target):
    path = Path(file_path).resolve()
    if not path.is_file():
        raise FileNotFoundError(f"Plan file not found: {path}")
    cfg = load_config()
    if auto_resolve_uncertain is None:
        auto_resolve_uncertain = cfg.plans.auto_resolve_uncertain
    resolve = auto_resolve_uncertain and cfg.classification.provider in {"rules", "command"}
    if resolve and cfg.classification.provider == "command":
        _validate_config(cfg.classification)
    raw = path.read_bytes()
    content = raw.decode("utf-8")
    parsed = parse_plan(content)
    existing, project_id, target = _prevalidate_anchors(engine, parsed, project_slug, bind_target=bind_target)
    slug = existing["slug"] if existing else _pick_unique_slug(engine, project_slug, slugify(path.stem))
    if not existing:
        validate_plan_identity(slug, _infer_title(parsed, path), str(path))
    return _ImportSource(path, content, parsed, existing, project_slug, project_id, target, resolve,
                         cfg.classification, hashlib.sha256(raw).hexdigest(), slug)


def _section_fields(section, parent_id):
    return {"heading": section.heading, "depth": section.depth, "sort_order": section.sort_order,
            "parent_section_id": parent_id}


def _checkpoint_status(cp, first):
    return "done" if first and cp.initial_state == "done" else "pending"


def _preview(engine, source):
    # References to unassigned rows must be deterministic and disjoint from real ULIDs.
    parsed = deepcopy(source.parsed)
    placeholders = count()
    write_back = ensure_ulids_and_parents(parsed, mint=lambda: f"new:{next(placeholders)}")
    if write_back:
        _check_anchor_target(source.path)
    plan = get_plan(engine, source.existing["id"]) if source.existing else None
    if source.existing and not plan:
        raise ValueError("Plan changed during preview. Preview again.")
    stored = {r["ulid"]: r for r in plan["sections"]} if plan else {}
    saved_checks = {cp["ulid"]: cp for row in stored.values() for cp in row["checkpoints"]}
    sections, checkpoints = [], []
    parents = {}
    seen = set()
    for section in parsed.sections:
        if section.ulid in parents:
            raise ValueError(f"Duplicate section anchor at line {section.heading_line}")
        old = stored.get(section.ulid)
        parent = parents.get(section.parent_ulid)
        fields = _section_fields(section, parent)
        changes = {key: old[key] for key, value in fields.items() if old and old[key] != value}
        action = "create" if old is None else "update" if changes else "keep"
        manual = bool(old and manual_owned(old))
        sections.append({
            **fields, "id": old["id"] if old else None, "line": section.heading_line,
            "action": action, "before": changes, "add_anchor": section.anchor_line is None,
            "stored_type": old["section_type"] if old else None, "manual": manual,
            "parsed_type": section.section_type,
            "resolve": source.resolve and not manual and section.section_type == "uncertain",
        })
        parents[section.ulid] = old["id"] if old else f"line:{section.heading_line}"
    for cp in parsed.checkpoints:
        if cp.ulid in seen:
            raise ValueError(f"Duplicate checkpoint anchor at line {cp.checkbox_line}")
        seen.add(cp.ulid)
        parent = parents.get(cp.parent_section_ulid)
        old = saved_checks.get(cp.ulid)
        action = "skip" if parent is None else "keep" if old else "create"
        status = old["status"] if old else _checkpoint_status(cp, source.first)
        checkpoints.append({
            "line": cp.checkbox_line, "id": old["id"] if old else None, "action": action,
            "parent_section_id": old["plan_section_id"] if old else parent,
            "text": old["text"] if old else cp.text, "status": None if action == "skip" else status,
            "add_anchor": not cp.has_anchor,
        })
    config = source.classification
    view = {
        "file_path": str(source.path), "file_sha256": source.raw_hash,
        "project": source.project, "project_id": source.project_id,
        "plan_id": plan["id"] if plan else None, "plan_ulid": source.parsed.plan_ulid,
        "is_first_import": source.first, "add_plan_anchor": source.parsed.plan_ulid is None,
        "write_back": write_back, "title": plan["title"] if plan else _infer_title(parsed, source.path),
        "kind": plan["kind"] if plan else infer_kind_from_path(source.path),
        "slug": source.slug,
        "plan_anchor_insert_line": parsed.front_matter_end + 1 if source.parsed.plan_ulid is None else None,
        "auto_resolve_uncertain": source.resolve,
        "provider": config.provider if source.resolve else "disabled",
        "sections": sections, "checkpoints": checkpoints, "warnings": parsed.warnings,
        "retained_section_ids": sorted(r["id"] for k, r in stored.items() if k not in parents),
        "retained_checkpoint_ids": sorted(r["id"] for k, r in saved_checks.items() if k not in seen),
    }
    # Bind the approval to the existing rows and classifier without exposing command arguments.
    basis = [view, source.database_target, plan, asdict(config) if source.resolve else None]
    canonical = json.dumps(basis, sort_keys=True, separators=(",", ":"), default=str)
    view["preview_digest"] = hashlib.sha256(canonical.encode()).hexdigest()
    return view


def preview_file(engine, file_path, project_slug, auto_resolve_uncertain=None):
    source = _read_source(engine, file_path, project_slug, auto_resolve_uncertain, bind_target=True)
    return _preview(engine, source)


def ingest_file(
    engine,
    file_path: str | Path,
    project_slug: str,
    auto_resolve_uncertain: bool | None = None,
    *,
    preview_digest: str | None = None,
) -> dict:
    """Optional preview approval covers the file, plan state and effective resolution policy.

    Older callers and automatic rescans may omit the digest. A supplied
    digest must match before anchor generation or optional classification.
    """
    source = _read_source(engine, file_path, project_slug, auto_resolve_uncertain,
                          bind_target=preview_digest is not None)
    approved = None
    if preview_digest is not None:
        approved = _preview(engine, source)
        if approved["preview_digest"] != preview_digest:
            raise ValueError("Plan preview changed. Preview the file again before importing.")
    path, content, result = source.path, source.content, source.parsed
    existing = source.existing
    auto_resolve_uncertain = source.resolve
    ulids_injected = ensure_ulids_and_parents(result)
    if ulids_injected:
        content = write_back_anchors(content, result)
        if approved and hashlib.sha256(path.read_bytes()).hexdigest() != source.raw_hash:
            raise ValueError("Plan file changed. Preview the file again before importing.")
        write_file_atomic(path, content)
        result.warnings = [w for w in result.warnings if w != "plan_anchor_missing"]

    source_hash = hashlib.sha256(content.encode("utf-8")).hexdigest()
    assert result.plan_ulid is not None
    is_first_import = source.first
    if existing is None:
        title = _infer_title(result, path)
        slug = source.slug
        kind = infer_kind_from_path(path)
        plan = create_plan(
            engine, project_slug, slug=slug, title=title, kind=kind,
            source_file=str(path), source_hash=source_hash, ulid=result.plan_ulid,
        )
    else:
        update_plan(engine, existing["id"], source_hash=source_hash)
        plan = get_plan(engine, existing["id"]) or existing

    report = IngestReport(
        plan_id=plan["id"], plan_ulid=result.plan_ulid,
        is_first_import=is_first_import, source_hash=source_hash,
        ulids_injected=ulids_injected, warnings=list(result.warnings),
    )

    section_ulid_to_id: dict[str, int] = {}
    for s in result.sections:
        assert s.ulid is not None

        parent_id = section_ulid_to_id.get(s.parent_ulid) if s.parent_ulid else None
        existing_section = get_plan_section_by_ulid(engine, s.ulid)
        if existing_section is not None and existing_section['plan_id'] != plan['id']:
            raise ValueError('Section anchor belongs to another plan')
        is_new = existing_section is None
        if is_new:
            # Inference precedes the transaction; the first visible row carries
            # truthful parser/provider provenance together with its type.
            initial_result = classify_mod.ClassificationResult(
                s.section_type, 'rules', 'rules', confidence=s.section_type_confidence)
            if s.section_type == 'uncertain' and auto_resolve_uncertain:
                attempt = infer(s.heading, _find_parent_heading(s, result.sections), source.classification)
                if attempt.section_type is not None:
                    initial_result = attempt
                    report.uncertain_resolved += 1
            existing_section = add_plan_section(
                engine, plan['id'], s.heading, s.depth,
                classification_result=initial_result, ulid=s.ulid,
                parent_section_id=parent_id, sort_order=s.sort_order,
            )
            report.sections_created += 1
        else:
            # Structural writes are separate from classification; never carry
            # parser classifications through the generic CRUD update.
            updates = {key: value for key, value in _section_fields(s, parent_id).items()
                       if existing_section[key] != value}
            if updates:
                update_plan_section(engine, existing_section['id'], **updates)
                report.sections_updated += 1
        section_ulid_to_id[s.ulid] = existing_section['id']
        seen = snapshot_section(engine, project_slug, existing_section['id'])
        if not is_new and not manual_owned(seen) and seen['heading'] == s.heading and seen['parent_section_id'] == parent_id:
            result_type = None
            if s.section_type != 'uncertain':
                result_type = classify_mod.ClassificationResult(
                    s.section_type, 'rules', 'rules', confidence=s.section_type_confidence)
            elif auto_resolve_uncertain:
                result_type = infer(seen['heading'], seen['_parent_heading'], source.classification)
            # A failed inference preserves an already successful classification.
            if result_type is not None and result_type.section_type is not None:
                changed = apply_automatic(engine, seen, result_type)
                if changed and s.section_type == 'uncertain':
                    report.uncertain_resolved += 1
        current = get_plan_section_by_ulid(engine, s.ulid)
        if current and current['section_type'] == 'uncertain':
            report.uncertain_remaining += 1

    for cp in result.checkpoints:
        assert cp.ulid is not None
        if cp.parent_section_ulid is None:
            continue
        section_id = section_ulid_to_id.get(cp.parent_section_ulid)
        if section_id is None:
            continue
        existing_cp = get_plan_checkpoint_by_ulid(engine, cp.ulid)
        # A rescan leaves an existing checkpoint alone on purpose: its state,
        # text, order and parent stay as stored, even when its line changed.
        if existing_cp is None:
            initial_status = _checkpoint_status(cp, is_first_import)
            add_plan_checkpoint(
                engine, section_id, cp.text,
                status=initial_status, ulid=cp.ulid,
                sort_order=cp.sort_order,
            )
            report.checkpoints_created += 1

    if is_first_import:
        set_plan_imported(engine, plan["id"], source_hash=source_hash)

    return report.as_dict()


# ── Small helpers ────────────────────────────────────────────────────────────

def _infer_title(result: ParseResult, path: Path) -> str:
    """Prefer the first H1 heading; fall back to the file stem."""
    for s in result.sections:
        if s.depth == 1:
            return s.heading
    return path.stem.replace("-", " ").replace("_", " ").title()


def _pick_unique_slug(engine, project_slug: str, base_slug: str) -> str:
    """Find a slug not already taken in this project.

    Appends `-2`, `-3`, … if needed. Caller is responsible for the race with
    concurrent ingest (unlikely — importer is typically single-invocation).
    """
    from dct.core.plans.crud import get_plan_by_slug
    if not get_plan_by_slug(engine, project_slug, base_slug):
        return base_slug
    i = 2
    while True:
        candidate = f"{base_slug}-{i}"
        if not get_plan_by_slug(engine, project_slug, candidate):
            return candidate
        i += 1


def _find_parent_heading(
    section, sections: list
) -> str | None:
    """Given a ParsedSection, return the heading text of its structural parent."""
    parent_ulid = section.parent_ulid
    if not parent_ulid:
        return None
    for s in sections:
        if s.ulid == parent_ulid:
            return s.heading
    return None
