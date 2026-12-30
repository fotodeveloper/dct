"""Passive update checks and explicit upgrades.

``check_for_update()`` refreshes the cache in the background when needed,
without waiting for PyPI or propagating failures. ``get_cached_notice()``
uses local data only. Setting ``[update] check = false`` disables both.
"""

import json
import os
import re
import subprocess
import tempfile
import threading
import time
import tomllib
from pathlib import Path
from urllib.parse import urlsplit
from urllib.request import url2pathname, urlopen

from dct import __version__, paths
from dct.config import load_config

PYPI_URL = "https://pypi.org/pypi/dctracker/json"
TTL_SECONDS = 24 * 60 * 60
NETWORK_TIMEOUT = 2.0


def _cache_path() -> Path:
    return paths.cache_dir() / "dct-update-check.json"


def _parse_version(value: str) -> tuple[int, ...]:
    """Best-effort numeric version tuple (stdlib only, no packaging dep).

    Splits on ``.`` and reads the leading run of digits from each part; stops at
    the first non-numeric part (so ``1.2.3rc1`` → ``(1, 2)``). Unparseable input
    yields ``()``. Deliberately lossy — enough to answer "is A strictly newer
    than B?" for normal semver, and conservative on anything exotic.
    """
    parts: list[int] = []
    for chunk in str(value).split("."):
        digits = ""
        for ch in chunk:
            if ch.isdigit():
                digits += ch
            else:
                break
        if digits == "":
            break
        parts.append(int(digits))
    return tuple(parts)


_PRERELEASE_RE = re.compile(r"(?i)[._-]?(a|alpha|b|beta|c|rc|pre|preview|dev)")


def _is_prerelease(value: str) -> bool:
    """True when ``value`` carries a PEP 440-style pre-release / dev suffix.

    Recognizes ``a``/``alpha``, ``b``/``beta``, ``c``/``rc``, ``pre``/``preview``
    and ``dev`` markers appended to the numeric release (e.g. ``1.2.3rc1``,
    ``1.2.3.dev1``, ``1.2.3-alpha``). Stdlib-only, best-effort: strips the leading
    numeric release then inspects the remainder.
    """
    text = str(value)
    m = re.match(r"\s*v?\d+(?:\.\d+)*", text)
    rest = text[m.end():] if m else text
    return bool(_PRERELEASE_RE.match(rest))


def _is_newer(latest: str, current: str) -> bool:
    """True iff ``latest`` is strictly newer than ``current`` (PEP 440-lite).

    Compares zero-padded numeric release tuples first. When those are EQUAL, a
    bare release outranks a pre-release of the same release: ``1.2.3`` is newer
    than ``1.2.3rc1``, and ``1.2.3rc1`` is NOT newer than ``1.2.3``. Two
    pre-releases of an equal release compare equal (not newer). Stdlib only.
    """
    a = _parse_version(latest)
    b = _parse_version(current)
    if not a:
        return False
    width = max(len(a), len(b))
    a += (0,) * (width - len(a))
    b += (0,) * (width - len(b))
    if a != b:
        return a > b
    # Equal numeric release: latest is newer only if it is a final release while
    # current is a pre-release (a final supersedes its own pre-releases).
    return (not _is_prerelease(latest)) and _is_prerelease(current)


def _read_cache(path: Path) -> dict | None:
    """Parse the JSON cache, or ``None``. A partial/corrupt file (``ValueError``)
    or an unreadable path (``OSError``) is treated as a miss — never raises."""
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return None


def _write_cache(path: Path, data: dict) -> None:
    """Write the JSON cache atomically: a sibling temp file + ``os.replace`` so a
    concurrent reader never observes a partial write (duplicate concurrent probes
    are acceptable — they just overwrite each other's complete file). Silent on an
    unwritable cache dir."""
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=path.name + ".", suffix=".tmp")
        try:
            with os.fdopen(fd, "w") as f:
                f.write(json.dumps(data))
            os.replace(tmp, path)
        except OSError:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise
    except OSError:
        pass  # unwritable cache dir → give up silently


def _fetch_latest_version(url: str = PYPI_URL, timeout: float = NETWORK_TIMEOUT) -> str:
    """Query PyPI JSON and return ``info.version``. Raises on any failure."""
    with urlopen(url, timeout=timeout) as resp:
        payload = json.load(resp)
    return str(payload["info"]["version"])


def _refresh_cache(
    cache_path: Path | None = None,
    *,
    url: str = PYPI_URL,
    timeout: float = NETWORK_TIMEOUT,
    current: str | None = None,
) -> None:
    """Fetch the latest version and rewrite the cache. Silent on any failure.

    This is the daemon-thread body of ``check_for_update``; exposed for direct
    (synchronous) testing.
    """
    path = cache_path or _cache_path()
    try:
        latest = _fetch_latest_version(url=url, timeout=timeout)
    except Exception:
        return  # offline / DNS / HTTP / malformed JSON — stay silent
    _write_cache(
        path,
        {
            "checked_at": time.time(),
            "latest": latest,
            "current": current or __version__,
        },
    )


def _cache_is_fresh(data: dict | None, now: float) -> bool:
    """True when a cache dict exists and its ``checked_at`` is within the TTL."""
    if not data:
        return False
    try:
        checked_at = float(data.get("checked_at", 0))
    except (TypeError, ValueError):
        return False
    return (now - checked_at) < TTL_SECONDS


def _claim_mcp_probe(cache: Path, now: float) -> bool:
    # Concurrent assistants and offline restarts share a retry window without
    # making a failed probe look like a fresh PyPI response.
    marker = cache.with_suffix(".attempt")
    marker.parent.mkdir(parents=True, exist_ok=True)
    try:
        age = now - marker.stat().st_mtime
        if age < TTL_SECONDS:
            return False
        marker.unlink()
    except FileNotFoundError:
        pass
    try:
        marker.touch(exist_ok=False)
    except FileExistsError:
        return False
    return True


def check_for_update(
    config=None,
    *,
    cache_path: Path | None = None,
    now: float | None = None,
    mcp: bool = False,
) -> threading.Thread | None:
    """Only interactive CLI callers join the returned thread at exit.

    MCP also limits failed attempts, since the next tool call can arrive
    immediately or from another server sharing this profile.
    """
    try:
        cfg = config or load_config()
        if not cfg.update.check:
            return None
        path = cache_path or _cache_path()
        current_now = time.time() if now is None else now
        if _cache_is_fresh(_read_cache(path), current_now):
            return None
        if mcp and not _claim_mcp_probe(path, current_now):
            return None
        thread = threading.Thread(
            target=_refresh_cache,
            kwargs={"cache_path": path},
            daemon=True,
        )
        thread.start()
        return thread
    except Exception:
        return None


def get_cached_notice(
    cache_path: Path | None = None,
    *,
    current: str | None = None,
    config=None,
) -> str | None:
    """Return a one-line upgrade notice from cache, or ``None``. No network.

    Honors the ``[update] check`` opt-out (``config`` or ``load_config()``):
    returns ``None`` when disabled, so the opt-out suppresses the notice
    everywhere it is surfaced (CLI nudge and MCP server instructions), matching
    the module docstring. A notice is returned only when the cached ``latest``
    is strictly newer than the installed version (``current``, defaulting to the
    running ``__version__``). Silent on a missing/unreadable cache. Never raises.
    """
    try:
        cfg = config or load_config()
        if not cfg.update.check:
            return None
        data = _read_cache(cache_path or _cache_path())
        if not data:
            return None
        latest = data.get("latest")
        if not latest:
            return None
        cur = current or __version__
        if _is_newer(str(latest), str(cur)):
            if detect_install_method() == "editable":
                return f"dct {latest} is available (running {cur}) — update your editable checkout"
            return f"dct {latest} is available (installed {cur}) — run: dct upgrade"
        return None
    except Exception:
        return None


def detect_install_method(dist_name: str = "dctracker") -> str:
    """Detect how ``dct`` was installed: 'editable' / 'uv' / 'pipx' / 'pip'.

    - ``editable`` — the distribution's ``direct_url.json`` sets
      ``dir_info.editable = true`` (``pip install -e`` / ``uv pip install -e``).
      Upgraded by pulling the repo, not by a package manager. A plain ``file:``
      URL WITHOUT that flag (a local wheel or ``pip install .``) is NOT editable —
      it upgrades like any pip install.
    - ``uv`` — the environment has a tool receipt, matches the configured
      tool directory, or lives under a standard ``uv/tools`` directory.
    - ``pipx`` — the interpreter/prefix lives under a ``pipx`` directory.
    - ``pip`` — fallback; upgraded via ``python -m pip install -U``.

    Editable tools take precedence over their package manager.
    """
    import sys

    du = _read_direct_url(dist_name)
    if du:
        dir_info = du.get("dir_info") or {}
        if not isinstance(dir_info, dict):  # corrupt metadata: degrade, don't crash
            dir_info = {}
        if dir_info.get("editable") is True:
            return "editable"

    sep = os.sep
    prefix = os.path.realpath(sys.prefix)
    executable = os.path.realpath(sys.executable)
    haystack = f"{sep}{prefix}{sep}|{sep}{executable}{sep}".lower()
    override = os.environ.get("UV_TOOL_DIR")
    if ((Path(prefix) / "uv-receipt.toml").is_file()
            or (override and _uv_prefix_matches(Path(prefix), Path(override), dist_name))
            or f"{sep}uv{sep}tools{sep}" in haystack):
        return "uv"
    if f"{sep}pipx{sep}" in haystack:
        return "pipx"
    return "pip"


def _points_to_checkout(url, root: Path) -> bool:
    if not isinstance(url, str):
        return False
    try:
        parts = urlsplit(url)
        if parts.scheme != "file" or parts.netloc.lower() not in ("", "localhost") or parts.query or parts.fragment:
            return False
        path = Path(url2pathname(parts.path))
        return path.is_absolute() and path.samefile(root)
    except (OSError, ValueError):
        return False


def _read_direct_url(dist_name: str = "dctracker") -> dict | None:
    from importlib.metadata import PackageNotFoundError, distribution, distributions

    try:
        dist = distribution(dist_name)
        text = dist.read_text("direct_url.json")
        if text:
            data = json.loads(text)
            return data if isinstance(data, dict) else None
        # python -m in a checkout can see egg-info before the editable install.
        # A second distribution is relevant only if it points to this tree.
        root = Path(__file__).resolve().parents[1]
        if (root / f"{dist_name}.egg-info").is_dir() and Path(dist.locate_file("")).resolve() == root:
            for candidate in distributions(name=dist_name):
                raw = candidate.read_text("direct_url.json")
                if raw:
                    data = json.loads(raw)
                    if isinstance(data, dict) and _points_to_checkout(data.get("url"), root):
                        return data
    except (PackageNotFoundError, OSError, ValueError):
        return None
    return None


_EXTRA_RE = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9._-]*[A-Za-z0-9])?")


def _holds_version(entry: dict) -> bool:
    """True when a uv receipt entry admits one version: an exact pin or an archive."""
    from packaging.specifiers import SpecifierSet

    clauses = SpecifierSet(entry.get("specifier", ""))
    return "url" in entry or "path" in entry or any(
        clause.operator == "===" or (clause.operator == "==" and not clause.version.endswith(".*"))
        for clause in clauses
    )


def _uv_reinstall_command(document: dict) -> list[str] | None:
    """The reinstall that drops the pin from a uv receipt, or ``None`` when the
    extras and Python alone do not reproduce everything the receipt records."""
    tool = document["tool"]
    requirement, python = tool["requirements"][0], tool.get("python")
    extras = requirement.get("extras", [])
    plain = (
        document.keys() == {"tool"}
        and tool.keys() <= {"requirements", "python", "entrypoints"}
        and len(tool["requirements"]) == 1
        and requirement.keys() <= {"name", "extras", "specifier"}
        and "," not in requirement["specifier"]
        and isinstance(extras, list)
        and all(isinstance(extra, str) and _EXTRA_RE.fullmatch(extra) for extra in extras)
        and isinstance(python, str)
        and re.match(r"[^\s-]", python)  # never empty, never read as an option
        and all(command.get("from", dist_pkg()) == dist_pkg()
                for command in tool.get("entrypoints", []))
    )
    if not plain:
        return None
    target = f"{dist_pkg()}[{','.join(extras)}]" if extras else dist_pkg()
    return ["uv", "tool", "install", "--upgrade", "--python", python, target]


def _uv_tool_dir() -> Path:
    # Only an explicit upgrade can start uv. MCP startup must stay local.
    result = subprocess.run(
        ["uv", "tool", "dir"], stdin=subprocess.DEVNULL, capture_output=True,
        encoding="utf-8", timeout=5, check=True, env={**os.environ, "NO_COLOR": "1"},
    )
    lines = result.stdout.splitlines()
    if len(lines) != 1 or not Path(lines[0]).is_absolute():
        raise ValueError("Expected one absolute uv tool directory")
    return Path(lines[0])


def _uv_prefix_matches(prefix: Path, managed: Path, name: str) -> bool:
    return (managed / name).resolve() == prefix.resolve()


def _uv_upgrade_command() -> list[str]:
    """Refuse an unknown or mismatched uv target even for unpinned tools.

    An exact pin can leave uv reporting success at the old version. Reinstall
    only if the receipt can be reproduced without that pin. Never echo the
    receipt or uv diagnostics, which may contain index credentials.
    """
    import sys

    prefix = Path(sys.prefix)
    receipt = prefix / "uv-receipt.toml"
    try:
        managed = _uv_tool_dir()
        matches = _uv_prefix_matches(prefix, managed, dist_pkg())
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError):
        raise SystemExit(
            "✗ DCT was not upgraded: could not verify the output of `uv tool dir`.\n"
            f"  Receipt: {receipt}\n  Check `uv tool dir` and retry `dct upgrade`."
        ) from None
    if not matches:
        raise SystemExit(
            f"✗ DCT was not upgraded: uv would target a different installation in {managed}.\n"
            f"  Receipt: {receipt}\n  Set UV_TOOL_DIR to {prefix.parent} and retry `dct upgrade`."
        )
    reason = "its uv receipt is missing or not in a layout DCT recognises"
    try:
        document = tomllib.loads(receipt.read_text(encoding="utf-8"))
        tool = document["tool"]
        own = [entry for entry in tool["requirements"] if entry.get("name") == dist_pkg()]
        limits = [entry for key in ("constraints", "overrides") for entry in tool.get(key, [])
                  if entry.get("name") == dist_pkg()]
        if own and not any(_holds_version(entry) for entry in own + limits):
            return ["uv", "tool", "upgrade", dist_pkg()]
        if own:
            reason = ("its uv receipt holds DCT at one version, and a reinstall from the "
                      "recorded extras and Python alone could lose or change other settings")
            command = _uv_reinstall_command(document)
            if command:
                return command
    except (OSError, ValueError, LookupError, TypeError, AttributeError):
        pass  # not a receipt in uv's layout — refuse below
    raise SystemExit(
        f"✗ DCT was not upgraded: {reason}.\n"
        f"  Receipt: {receipt}\n"
        "  Reinstall it manually without the recorded version:\n"
        f"    uv tool install --upgrade --python <python> '{dist_pkg()}[<extras>]'\n"
        "  Use the Python and extras from the receipt and repeat its other packages, commands,\n"
        "  constraints, overrides, index and options. Keep its source: for an archive, name\n"
        "  the archive of the new release."
    )


def upgrade_command(method: str) -> list[str] | None:
    """The shell command that upgrades dct for a given install method.

    Returns ``None`` for ``editable`` (no automated upgrade — pull the repo).
    For ``uv`` it depends on the installation's receipt and may raise
    ``SystemExit`` with manual instructions (see ``_uv_upgrade_command``).
    """
    import sys

    if method == "uv":
        return _uv_upgrade_command()
    return {
        "pipx": ["pipx", "upgrade", dist_pkg()],
        "pip": [sys.executable, "-m", "pip", "install", "-U", dist_pkg()],
    }.get(method)


def dist_pkg() -> str:
    """PyPI distribution name for dct."""
    return "dctracker"
