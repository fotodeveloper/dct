"""Claude Code integration adapter (ADR #51 §6.3, moved from dct/setup.py
in CP #1235): register the MCP server user-scope, install hook and skill
symlinks into the host's ~/.claude, wire hooks into settings.json."""

import hashlib
import json
import os
import shlex
import shutil
import subprocess
from pathlib import Path

from dct import assets, paths
from dct.config import Config
from dct.integrations import base as integration_base
from dct.integrations import reference
from dct.integrations.base import (
    ClientIntegration,
    _copy_inventory,
    _link_or_copy,
    atomic_write,
    forget_managed_link,
    is_managed_copy,
    managed_instructions,
    read_exact_text,
)

# Compatibility helpers retained for existing installer callers and tests.
_marked_copy_body = integration_base._marked_copy_body
_write_marked_copy = integration_base._write_marked_copy
_create_exclusive = integration_base._create_exclusive

SKILLS_DIR = assets.skills_dir()
HOOKS_DIR = assets.hooks_dir()
CLAUDE_SKILLS_DIR = Path.home() / ".claude" / "skills"
CLAUDE_HOOKS_DIR = Path.home() / ".claude" / "hooks"
CLAUDE_JSON = Path.home() / ".claude.json"
CLAUDE_SETTINGS = Path.home() / ".claude" / "settings.json"
# K-36: the dct reference read on demand — the path the attached CLAUDE.md
# block names (dct/assets/claude-md-snippet.md); one constant for both ends.
CLAUDE_REFERENCE = Path.home() / ".claude" / "dct-reference.md"

# Pre-unlink symlink recheck — a dedicated seam (not a direct os.path.islink
# call) so tests can fake the TOCTOU swap without patching the global
# predicate, which since Python 3.13 also backs Path.is_symlink.
_still_symlink = os.path.islink

# Canonical wiring of the four dct hooks into ~/.claude/settings.json.
# event/matcher come from each hook script's own header (the authoritative
# self-description) — e.g. dct-task-mirror.sh declares PreToolUse on
# TodoWrite|TaskCreate. matcher=None means the event takes no matcher (Stop).
HOOK_WIRING = [
    {"script": "dct-check-changelog.sh", "event": "PreToolUse",
     "matcher": "Bash", "timeout": 10},
    {"script": "dct-check-changelog-on-stop.sh", "event": "Stop",
     "matcher": None, "timeout": 5},
    {"script": "dct-plan-autoscan.sh", "event": "PostToolUse",
     "matcher": "Edit|Write|MultiEdit", "timeout": None},
    {"script": "dct-task-mirror.sh", "event": "PreToolUse",
     "matcher": "TodoWrite|TaskCreate", "timeout": None},
]

# Shared bash libraries the hooks source (K-48) — NOT hooks, never wired into
# settings.json. Installed next to the hooks under the SAME name: a symlinked
# hook finds the lib beside its real path in the package anyway, but a COPIED
# hook (no symlink privilege) only finds the copy installed beside it.
HOOK_LIBS = ["dct-changelog-count.lib.sh"]

# sha256 of hook files dct 1.8.1 shipped and the package has changed since.
# That installer copied hooks without recording it, so these exact bytes under
# their own name are the only proof that such a copy is dct's.
RELEASED_HOOK_COPIES = {
    "dct-changelog-count.lib.sh": ("be4668d7324c669f833f5b1806e2d0e61710aeffcae4ac92519fe7417cd7c9f2",),
    "dct-plan-autoscan.sh": ("ca689763a3ff5c7b3e4767e0c1ec74009e55a1e772fb51fbc98155611c6eec13",),
}


def discover_skills() -> list[str]:
    """Canonical inventory shared with Codex; missing outputs are diagnostics."""
    from dct.skill_render import skill_names
    return list(skill_names())


def require_default_profile():
    override = os.environ.get("CLAUDE_CONFIG_DIR")
    if override and Path(override).expanduser().resolve() != (Path.home() / ".claude").resolve():
        raise ValueError("Custom CLAUDE_CONFIG_DIR profiles are unsupported. No Claude files were changed. "
                         "Select only Codex or use the default Claude profile explicitly.")


def register_mcp(config: Config, command: str = "dct") -> tuple[bool, str]:
    """Register dct MCP server at user scope (~/.claude.json).

    New registrations may bind to the installed executable so desktop clients
    can launch the server independently of their login-shell PATH.

    Direct file editing is a fallback when the CLI is absent, cannot start
    or fails without reporting an existing registration.
    """
    require_default_profile()
    server_cmd = [command, "server"]

    claude_exe = shutil.which("claude")
    if claude_exe:
        cmd = [claude_exe, "mcp", "add", "dct", "--scope", "user", "--"] + server_cmd
        try:
            result = subprocess.run(cmd, capture_output=True, text=True, check=False)
        except OSError:
            # W6: on Windows `which` finds the claude.cmd shim via PATHEXT,
            # but CreateProcess cannot exec a .cmd from an argv list — fall
            # through to the direct edit instead of crashing dct init.
            result = None
        if result is not None:
            if result.returncode == 0:
                return True, "registered via `claude mcp add --scope user`"
            if "already exists" in (result.stderr + result.stdout).lower():
                return True, "already registered"

    # W7: locale encoding can corrupt unrelated entries in the shared file.
    data = {}
    if CLAUDE_JSON.exists():
        with open(CLAUDE_JSON, encoding="utf-8") as f:
            data = json.load(f)
    if not isinstance(data, dict) or not isinstance(data.get("mcpServers", {}), dict):
        raise ValueError("Claude MCP configuration must contain an object; nothing was written")  # noqa: TRY004 — user-file validation contract
    servers = data.setdefault("mcpServers", {})
    if "dct" in servers:
        # Existing entries may use wrappers, extra args, env, or custom fields.
        # Their presence is not ownership permission to normalize them.
        return True, "already registered (existing configuration preserved)"
    servers["dct"] = {
        "type": "stdio", "command": server_cmd[0], "args": server_cmd[1:],
    }
    atomic_write(CLAUDE_JSON, json.dumps(data, indent=2, ensure_ascii=False) + "\n")
    return True, "registered via direct ~/.claude.json edit"


def _hook_copies():
    path = CLAUDE_HOOKS_DIR / ".dct-hook-copies.json"
    if path.is_symlink():
        raise ValueError(f"{path}: refusing a linked hook inventory")
    if not path.exists():
        return path, {}
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or data.get("owner") != "dct" or not isinstance(data.get("files"), dict):
        raise ValueError(f"{path}: cannot verify hook ownership")
    return path, data["files"]


def _digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _unproven(path, copies=None):
    """Whether ``path`` exists but is not provably dct's own unchanged asset.

    Proof is a recorded link target, an unchanged skill inventory
    (``copies=None``), or hook bytes matching the ``copies`` record or a
    release (``RELEASED_HOOK_COPIES``). A familiar name or location proves
    nothing, and a hard-linked file may also be someone else's.
    """
    if path.is_symlink():
        return not integration_base.is_recorded_link(path)
    if not path.exists():
        return False
    if copies is None:
        return not is_managed_copy(path)
    if not path.is_file() or path.stat().st_nlink != 1:
        return True
    digest = _digest(path)
    return digest != copies.get(path.name) and digest not in RELEASED_HOOK_COPIES.get(path.name, ())


def _diagnostic_advice(directory, invalid, copies=None):
    # Failure to inspect one asset must not suppress advice for other assets.
    # Installation still requires positive ownership evidence from _unproven.
    advice = []
    for name in invalid:
        path = directory / name
        try:
            if _unproven(path, copies):
                advice.append(_manual_step([path]))
        except (OSError, ValueError):
            continue
    return {"remedy": "\n".join(advice)} if advice else {}


def _manual_step(unproven):
    """The way out for unproven files: a repair alone would preserve them again."""
    subjects = ", ".join(
        f"{path} (the link itself, to {os.readlink(path)})" if path.is_symlink() else str(path)
        for path in unproven
    )
    return (f"To use the packaged version, first move {subjects} to another directory, keeping anything "
            "you need, then run `dct integrate repair claude`. dct never moves or replaces a file it "
            "cannot prove is its own.")


def _install_asset(src, dst, copies=None):
    """Install or refresh one packaged asset; False when ``dst`` was preserved.

    A current asset without a record is adopted, so the next release or a
    package move can refresh it: a hook copy with the packaged bytes and no
    other hard link, or a link naming the packaged path itself. A link that
    reaches the package through any other path is the user's and stays
    unrecorded.
    """
    if dst.is_symlink():
        if os.path.realpath(dst) == os.path.realpath(src):
            if os.readlink(dst) == os.fspath(src) and not integration_base.is_recorded_link(dst):
                integration_base.record_managed_link(dst)
            return True
    elif copies is not None and dst.is_file() and dst.read_bytes() == src.read_bytes():
        if dst.stat().st_nlink == 1:
            copies[dst.name] = _digest(dst)
        return True
    if _unproven(dst, copies):
        kind = "unverified link" if dst.is_symlink() else "modified or unverified asset"
        print(f"  Preserved {kind}: {dst}\n    {_manual_step([dst])}")
        return False
    if dst.is_symlink():
        dst.unlink()
        forget_managed_link(dst)
    elif dst.is_dir():
        shutil.rmtree(dst)
    elif dst.exists():
        dst.unlink()
    result = _link_or_copy(src, dst)
    if result == "preserved":
        print(_appeared_note(dst))
        return False
    if result == "symlink":
        integration_base.record_managed_link(dst)
    if copies is not None:
        if result == "copy":
            copies[dst.name] = _digest(src)
        else:
            copies.pop(dst.name, None)
    return True


def install_hook(config: Config | None = None) -> bool:
    """Copied scripts need external ownership evidence because their first line is executable."""
    require_default_profile()
    CLAUDE_HOOKS_DIR.mkdir(parents=True, exist_ok=True)
    inventory, copies = _hook_copies()
    previous = copies.copy()
    installed = 0

    for src_name, dst_name in [
        ("check-changelog.sh", "dct-check-changelog.sh"),
        ("check-changelog-on-stop.sh", "dct-check-changelog-on-stop.sh"),
        ("dct-plan-autoscan.sh", "dct-plan-autoscan.sh"),
        ("dct-task-mirror.sh", "dct-task-mirror.sh"),
        *((name, name) for name in HOOK_LIBS),
    ]:
        src = HOOKS_DIR / src_name
        dst = CLAUDE_HOOKS_DIR / dst_name
        if not src.exists():
            continue
        if _install_asset(src, dst, copies):
            installed += 1
    if copies != previous:
        data = {"owner": "dct", "files": copies}
        atomic_write(inventory, json.dumps(data, sort_keys=True), keep_backup=False)
    return installed > 0


def wire_hooks_into_settings(settings_path: Path | None = None) -> dict:
    """Merge the four dct hook entries into ~/.claude/settings.json (idempotent).

    Merge semantics:
    - Missing or empty settings file → treated as ``{}`` and created.
    - Idempotency probe is GLOBAL by script basename: a hook already mentioned
      anywhere in ``hooks`` (any event, any matcher group, any path form —
      absolute, ``~``-relative, with or without ``bash `` prefix) is skipped.
      This deliberately respects a user's custom placement of a dct hook.
    - A missing event list or matcher group is created; an existing group with
      the same matcher gets the entry appended. User-defined hooks and all
      unrelated top-level keys are never modified.
    - Before the first actual write of a pre-existing file, the original is
      copied to ``settings.json.bak-dct-<timestamp>`` next to it.
    - The write is atomic (temp file + ``os.replace``).
    - Malformed JSON, or a top level or ``hooks`` key that is not an object,
      raises ``ValueError`` and NOTHING is written — never destructive.
    - The same applies to an event that is not a list, a group that is not an
      object or whose ``hooks`` is not a list, a hook entry that is not an
      object, and a modified or unverified installed file of a hook that is
      about to be wired. A group without a ``hooks`` field is accepted.

    Returns a summary dict: ``{"added": [script names], "skipped": [...],
    "backup": str | None, "settings_path": str}``.
    """
    if settings_path is None:
        require_default_profile()
        settings_path = CLAUDE_SETTINGS
    settings_path = Path(settings_path)

    raw = settings_path.read_text(encoding="utf-8") if settings_path.exists() else None
    if raw is None or not raw.strip():
        settings = {}
    else:
        try:
            settings = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise ValueError(
                f"{settings_path} is not valid JSON ({exc}) — fix it manually; "
                "nothing was written"
            ) from exc
    if not isinstance(settings, dict):
        # Suppression rationale: user-file schema validation — ValueError is
        # the user-facing contract here, not an API argument type check.
        raise ValueError(  # noqa: TRY004
            f"{settings_path}: top-level JSON must be an object; nothing was written"
        )
    hooks = settings.setdefault("hooks", {})
    if not isinstance(hooks, dict):
        raise ValueError(  # noqa: TRY004 — same user-file validation contract
            f"{settings_path}: 'hooks' must be an object, "
            f"found {type(hooks).__name__}; nothing was written"
        )

    existing_commands = []
    for event, groups in hooks.items():
        field = f"{settings_path}: hooks.{event}"
        if not isinstance(groups, list):
            raise ValueError(f"{field} must be a list of groups")  # noqa: TRY004 — malformed settings
        for index, group in enumerate(groups):
            if not isinstance(group, dict) or not isinstance(group.get("hooks", []), list):
                raise ValueError(f"{field}[{index}] must contain a list of hooks")  # noqa: TRY004 — malformed settings
            for hook in group.get("hooks", []):
                if not isinstance(hook, dict):
                    raise ValueError(f"{field}[{index}].hooks must contain objects")  # noqa: TRY004 — malformed settings
                existing_commands.append(str(hook.get("command", "")))

    added, skipped = [], []
    for spec in HOOK_WIRING:
        name = spec["script"]
        if any(name in cmd for cmd in existing_commands):
            skipped.append(name)
            continue
        path = CLAUDE_HOOKS_DIR / name
        source = HOOKS_DIR / name
        if not source.exists():
            source = HOOKS_DIR / name.removeprefix("dct-")
        if ((path.is_symlink() and os.path.realpath(path) != os.path.realpath(source))
                or (path.exists() and (not path.is_file() or path.read_bytes() != source.read_bytes()))):
            raise ValueError(f"Refusing to wire a modified or unverified hook: {path}")
        entry = {"type": "command", "command": f"bash {shlex.quote(str(path))}"}
        if spec["timeout"] is not None:
            entry["timeout"] = spec["timeout"]
        groups = hooks.setdefault(spec["event"], [])
        target = next(
            (g for g in groups
             if isinstance(g, dict) and g.get("matcher") == spec["matcher"]),
            None,
        )
        if target is None:
            target = {"hooks": []}
            if spec["matcher"] is not None:
                target["matcher"] = spec["matcher"]
            groups.append(target)
        target.setdefault("hooks", []).append(entry)
        added.append(name)

    backup = None
    if added:
        backup = atomic_write(
            settings_path, json.dumps(settings, indent=2, ensure_ascii=False) + "\n"
        )

    return {
        "added": added,
        "skipped": skipped,
        "backup": backup,
        "settings_path": str(settings_path),
    }


def prune_dangling_symlinks() -> list[str]:
    """Remove dangling symlinks under ~/.claude/skills and ~/.claude/hooks whose
    targets point into the dct package but no longer exist (#356).

    Only DANGLING links (``entry.exists()`` is False after following the link)
    whose resolved target lies inside the packaged ``dct/skills`` or ``dct/hooks``
    source tree are removed — a live link, or a broken link to some other tool,
    is left untouched. Complements ``install_skills`` / ``install_hook`` after a
    ``dct upgrade`` that dropped a skill or hook from the package.

    Returns the list of removed link paths (strings), sorted for determinism.
    """
    removed: list[str] = []
    for base, source in ((CLAUDE_SKILLS_DIR, SKILLS_DIR), (CLAUDE_HOOKS_DIR, HOOKS_DIR)):
        if not base.is_dir():
            continue
        source_real = os.path.realpath(source)
        for entry in sorted(base.iterdir()):
            # Only dangling symlinks: a live link resolves and .exists() is True.
            if not entry.is_symlink() or entry.exists():
                continue
            # os.path.realpath resolves a dangling link to its (absent) target,
            # normalizing /var→/private/var symlinks on both sides.
            target_real = os.path.realpath(entry)
            if target_real == source_real or target_real.startswith(source_real + os.sep):
                # Re-verify it is STILL a symlink immediately before unlinking:
                # narrows the TOCTOU window so a path that stopped being a symlink
                # between the scan and here (e.g. a regular file swapped in) is
                # never removed. Tolerate a concurrent unlink (FileNotFoundError).
                try:
                    if _still_symlink(entry):
                        entry.unlink()
                        removed.append(str(entry))
                except FileNotFoundError:
                    pass
    return removed


def install_skills(config: Config | None = None) -> bool:
    """Refresh only recorded links and unchanged directory inventories."""
    require_default_profile()
    CLAUDE_SKILLS_DIR.mkdir(parents=True, exist_ok=True)
    installed = 0
    for name in discover_skills():
        if _install_asset(SKILLS_DIR / name, CLAUDE_SKILLS_DIR / name):
            installed += 1
    return installed > 0


def _appeared_note(dst: Path) -> str:
    return f"  note: {dst} appeared while dct was installing it — left untouched"


def _owned_reference(path: Path) -> bool:
    """Compatibility seam for established reference ownership callers."""
    return reference.owned_reference(path)


def _reference_current(path: Path) -> bool:
    return reference.reference_current(path)


REPAIR_REMEDY = reference.repair_remedy("claude")


def reference_state(path: Path | None = None) -> dict:
    """Compatibility diagnostic for the owned Claude legacy alias."""
    return reference.reference_state(CLAUDE_REFERENCE if path is None else path, client="claude", owned=_owned_reference)


def reference_row() -> dict:
    state = reference_state()
    return {"check": "reference", "status": "ok" if state["state"] == "current" else "error", **state}


def install_reference(config: Config | None = None) -> dict:
    """Install canonical and legacy assets independently; report both results.

    Flat fields preserve the legacy result unless canonical is preserved,
    which remains the blocking primary result. `canonical` and `legacy`
    always report each step. A canonical conflict never permits a pointer
    rewrite, but does not suppress refreshing a proven-owned legacy alias.
    """
    canonical = reference.install_reference(client="claude")
    # These are independent assets: a foreign canonical path must not strand
    # a proven-owned old alias. Pointer installation still checks canonical.
    legacy = reference.install_reference(CLAUDE_REFERENCE, client="claude", create=_link_or_copy, owned=_owned_reference)
    # Preserve the established flat legacy result, except a canonical conflict
    # remains the blocking result callers already recognize as preserved.
    primary = canonical if canonical["status"] == "preserved" else legacy
    return {**primary, "canonical": canonical, "legacy": legacy}


# CLAUDE.md snippet markers — the managed block attach_claude_md_snippet()
# owns inside the user's ~/.claude/CLAUDE.md. Content between them is
# refreshed on re-attach; everything outside is never touched.
SNIPPET_START = (
    "<!-- dct:claude-md-snippet:start "
    "(managed by dct init — edits inside this block are overwritten on refresh) -->"
)
SNIPPET_END = "<!-- dct:claude-md-snippet:end -->"
CLAUDE_MD = Path.home() / ".claude" / "CLAUDE.md"


def attach_claude_md_snippet(claude_md_path: Path | None = None) -> dict:
    """Append (or refresh) the packaged dct pointer in ~/.claude/CLAUDE.md (#443).

    The packaged snippet file opens with a human-facing preamble; everything
    below its FIRST ``---`` separator is the actual instruction block — since
    K-36 a short pointer naming ``CLAUDE_REFERENCE`` (the full reference is
    installed separately by ``install_reference``, never pasted here; a block
    still holding the old full body refreshes to the pointer). That block is
    written between ``SNIPPET_START``/``SNIPPET_END`` markers:

    - target file missing or empty → created with just the managed block;
    - markers absent → block appended at the end (blank-line separated);
    - markers present → content between them replaced (refresh); when the
      refreshed text is byte-identical, nothing is written;
    - user content outside the markers is never modified;
    - before the first actual write of a pre-existing file, the original is
      copied to ``CLAUDE.md.bak-dct-<timestamp>`` next to it; the write is
      atomic (temp file + ``os.replace``) — same contract as
      ``wire_hooks_into_settings``.

    Returns ``{"status": "added" | "refreshed" | "unchanged",
    "backup": str | None, "path": str}``. A canonical reference conflict
    returns its ``preserved`` diagnostic with message/remedy and no guaranteed
    backup field; the pointer is untouched. Raises ``ValueError`` — with nothing
    written — when the packaged snippet is missing or has no ``---``
    separator, or when the target has malformed markers (start without end,
    or a stray end without start).
    """
    if claude_md_path is None:
        claude_md_path = CLAUDE_MD
    claude_md_path = Path(claude_md_path)

    body = reference.instruction_body("claude")
    result = reference.install_reference(client="claude")
    if result["status"] == "preserved":
        return result
    return managed_instructions(claude_md_path, body, SNIPPET_START, SNIPPET_END)


class ClaudeIntegration(ClientIntegration):
    """Claude adapter preserving the legacy installer API and user configuration."""

    name = "claude"

    def detect(self) -> bool:
        try:
            data = json.loads(CLAUDE_JSON.read_text(encoding="utf-8"))
            if isinstance(data, dict) and "dct" in data.get("mcpServers", {}):
                return True
        except (OSError, ValueError, TypeError):
            pass
        if any((CLAUDE_SKILLS_DIR / name).is_symlink()
               or is_managed_copy(CLAUDE_SKILLS_DIR / name) for name in discover_skills()):
            return True
        return CLAUDE_MD.is_file() and SNIPPET_START in CLAUDE_MD.read_text(encoding="utf-8")

    def install_mcp(self) -> dict:
        ok, message = register_mcp(None, command=self.server_command)
        return {"status": "ok" if ok else "error", "message": message}

    def install_skills(self) -> dict:
        installed = install_skills()
        hooks = install_hook()
        wiring = wire_hooks_into_settings()
        reference = install_reference()
        return {"status": "ok", "installed": installed, "hooks": hooks, "wiring": wiring,
                "reference": reference}

    def install_instructions(self) -> dict:
        return attach_claude_md_snippet()

    def doctor(self) -> list[dict]:
        rows = []
        try:
            data = json.loads(CLAUDE_JSON.read_text(encoding="utf-8"))
            entry = data.get("mcpServers", {}).get("dct")
            if not isinstance(entry, dict):
                raise ValueError("DCT MCP missing")  # noqa: TRY004 — user-file validation contract
            command, args, env = entry.get("command"), entry.get("args", []), entry.get("env", {})
            env_valid = isinstance(env, dict) and all(isinstance(k, str) and isinstance(v, str) for k, v in env.items())
            args_valid = isinstance(args, list) and all(isinstance(arg, str) for arg in args)
            found = isinstance(command, str) and bool(command) and env_valid and bool(
                shutil.which(command, path=env.get("PATH"))
            )
            enabled = entry.get("disabled") is not True and entry.get("enabled") is not False
            valid = found and args_valid and enabled
            rows.append({"check": "mcp", "status": "ok" if valid else "error",
                         "message": "DCT MCP executable and configuration present; connection requires a fresh client session"
                         if valid else "DCT MCP disabled, executable missing, or args/env invalid"})
        except (OSError, ValueError, AttributeError, TypeError):
            rows.append({"check": "mcp", "status": "error", "message": "Claude MCP config unavailable or invalid"})
        invalid = []
        for name in discover_skills():
            path = CLAUDE_SKILLS_DIR / name
            try:
                valid = ((path.is_symlink() and path.resolve() == (SKILLS_DIR / name).resolve())
                         or (is_managed_copy(path) and _copy_inventory(path) == _copy_inventory(SKILLS_DIR / name)))
                valid = valid and (path / "SKILL.md").is_file()
            except (OSError, ValueError):
                valid = False
            if not valid:
                invalid.append(name)
        rows.append({"check": "skills", "status": "error" if invalid else "ok",
                     "message": "Missing, modified or unowned skills: " + ", ".join(invalid)
                     if invalid else "Packaged skills present",
                     **_diagnostic_advice(CLAUDE_SKILLS_DIR, invalid)})
        try:
            rows.append(reference.instruction_row(CLAUDE_MD, reference.instruction_body("claude"), SNIPPET_START, SNIPPET_END))
        except (OSError, UnicodeError, ValueError) as exc:
            rows.append({"check": "instructions", "status": "error", "message": str(exc)})
        rows.append(reference_row())
        rows.append(reference.reference_row(client="claude", check="shared_reference"))
        missing_hooks = []
        for script in [spec["script"] for spec in HOOK_WIRING] + HOOK_LIBS:
            path = CLAUDE_HOOKS_DIR / script
            source = HOOKS_DIR / script
            if not source.is_file():
                source = HOOKS_DIR / script.removeprefix("dct-")
            try:
                valid = path.read_bytes() == source.read_bytes()
                if path.is_symlink():
                    valid = valid and path.resolve() == source.resolve()
            except OSError:
                valid = False
            if not valid:
                missing_hooks.append(script)
        try:
            _, copies = _hook_copies()
        except (OSError, ValueError):
            advice = {}
        else:
            advice = _diagnostic_advice(CLAUDE_HOOKS_DIR, missing_hooks, copies)
        rows.append({"check": "hook_assets", "status": "error" if missing_hooks else "ok",
                     "message": "Missing or outdated hook files: " + ", ".join(missing_hooks)
                     if missing_hooks else "Current packaged hook files present",
                     **advice})
        try:
            settings = json.loads(CLAUDE_SETTINGS.read_text(encoding="utf-8"))
            commands = [hook.get("command", "") for groups in settings.get("hooks", {}).values()
                        for group in groups for hook in group.get("hooks", [])
                        if isinstance(hook, dict)]
            for spec in HOOK_WIRING:
                expected = str(CLAUDE_HOOKS_DIR / spec["script"])
                matching = False
                for command in commands:
                    try:
                        parts = shlex.split(command)
                        matching |= expected in parts or any(
                            str(Path(part).expanduser()) == expected for part in parts
                        )
                    except (ValueError, TypeError):
                        continue
                if not matching and spec["script"] not in missing_hooks:
                    missing_hooks.append(spec["script"])
        except (OSError, ValueError, AttributeError, TypeError):
            missing_hooks = [spec["script"] for spec in HOOK_WIRING]
        rows.append({"check": "hooks", "status": "error" if missing_hooks else "ok",
                     "message": "Missing hook files or wiring: " + ", ".join(missing_hooks)
                     if missing_hooks else "Hook files and wiring present"})
        missing = integration_base.missing_hook_tools()
        if not shutil.which("dct"):
            missing.append("dct")
        advice = " Restore the public dct launcher on PATH with your package manager." if "dct" in missing else ""
        rows.append({"check": "hook_dependencies", "status": "error" if missing else "ok",
                     "message": "Missing: " + ", ".join(missing) + advice if missing else "Hook dependencies available"})
        return rows

    def uninstall(self) -> dict:
        """Remove proven-owned assets only; keep MCP and hooks settings for review.

        Removed: links into the packaged skills and hooks, unchanged managed
        skill copies, the owned legacy reference and the managed CLAUDE.md
        block. JSON entries have no ownership record and stay. Copied hook
        files and their record (``.dct-hook-copies.json``) stay too: this
        command does not read the record, even where it proves a copy is dct's.
        Never infer permission to remove those from a familiar name alone.
        """
        require_default_profile()
        removed = []
        for directory, source in ((CLAUDE_SKILLS_DIR, SKILLS_DIR), (CLAUDE_HOOKS_DIR, HOOKS_DIR)):
            if not directory.is_dir():
                continue
            for entry in directory.iterdir():
                owned_link = entry.is_symlink() and entry.resolve().is_relative_to(source.resolve())
                if owned_link:
                    entry.unlink()
                elif directory == CLAUDE_SKILLS_DIR and is_managed_copy(entry):
                    shutil.rmtree(entry)
                else:
                    continue
                removed.append(str(entry))
        if (CLAUDE_REFERENCE.is_symlink() or CLAUDE_REFERENCE.exists()) and _owned_reference(CLAUDE_REFERENCE):
            CLAUDE_REFERENCE.unlink()
            forget_managed_link(CLAUDE_REFERENCE)
            removed.append(str(CLAUDE_REFERENCE))
        if CLAUDE_MD.exists():
            original = read_exact_text(CLAUDE_MD)
            if original.count(SNIPPET_START) == original.count(SNIPPET_END) == 1:
                start, end = original.index(SNIPPET_START), original.index(SNIPPET_END)
                if end > start:
                    atomic_write(CLAUDE_MD, original[:start] + original[end + len(SNIPPET_END):])
                    removed.append(str(CLAUDE_MD) + " (managed block)")
        preserved = []
        canonical = paths.dct_reference_path()
        retained = [str(canonical) + " (shared reference retained)"] if canonical.exists() or canonical.is_symlink() else []
        for path in (CLAUDE_JSON, CLAUDE_SETTINGS):
            if path.is_file():
                preserved.append(str(path))
        return {"status": "partial" if preserved else "ok", "removed": removed,
                "preserved": preserved, "retained": retained,
                "message": "MCP entries and hook settings preserved for manual review; remove DCT references before restarting the client"
                if preserved else "Owned integration assets removed"}
