"""Read-only runtime diagnostics, including editable dependency drift.

No engine is bootstrapped: diagnosing an installation must not migrate its
database. Each Python is queried separately rather than assuming the CLI and
the MCP server use the same environment.
"""

from __future__ import annotations

import json
import os
import shutil
import site
import subprocess
import sys
import tomllib
from pathlib import Path

from packaging.markers import default_environment
from packaging.requirements import Requirement
from packaging.specifiers import SpecifierSet
from packaging.utils import canonicalize_name

from dct.integrations.base import script_directories

# Only standard-library modules run in the target interpreter; this probe must
# still diagnose an environment whose dependencies are missing or stale.
_PROBE = r'''
import importlib.metadata as m, json, platform, re, sys, tomllib
from pathlib import Path
from urllib.parse import urlparse, unquote
d = m.distribution("dctracker")
requirements = d.requires or []
python = d.metadata.get("Requires-Python", ">=3.11")
source = "installed metadata"
direct = json.loads(d.read_text("direct_url.json") or "{}")
project = None
if direct.get("dir_info", {}).get("editable"):
    url = urlparse(direct["url"])
    if url.scheme == "file":
        path = unquote(url.path)
        if sys.platform == "win32" and len(path) > 2 and path[0] == "/" and path[2] == ":":
            path = path[1:]
        project = Path(path) / "pyproject.toml"
        if not project.is_file():
            raise RuntimeError("Editable source pyproject.toml is missing")
if project and project.is_file():
    data = tomllib.loads(project.read_text(encoding="utf-8"))["project"]
    if data.get("name") == "dctracker":
        requirements = list(data.get("dependencies", []))
        for extra, deps in data.get("optional-dependencies", {}).items():
            for dep in deps:
                base, sep, marker = dep.partition(";")
                requirements.append(base + "; " + ("(" + marker.strip() + ") and " if sep else "") + "extra == " + repr(extra))
        python = data.get("requires-python", ">=3.11")
        source = str(project)
# Metadata discovery follows sys.path. A later system package can shadow the
# active user version in a last-write-wins dictionary.
versions = {}
for dist in m.distributions():
    name = dist.metadata.get("Name")
    if name:
        versions.setdefault(re.sub(r"[-_.]+", "-", name).lower(), dist.version)
print(json.dumps({"version": d.version, "requirements": requirements,
    "requires_python": python, "source": source, "versions": versions,
    "environment": {"python_version": platform.python_version_tuple()[0] + "." + platform.python_version_tuple()[1],
        "python_full_version": platform.python_version(), "sys_platform": sys.platform,
        "os_name": __import__("os").name, "platform_machine": platform.machine(),
        "platform_system": platform.system(), "platform_release": platform.release(),
        "platform_version": platform.version(), "platform_python_implementation": platform.python_implementation(),
        "implementation_name": sys.implementation.name,
        "implementation_version": platform.python_version()}}))
'''


def evaluate_runtime(data: dict, executable: str, *, extras=None) -> list[dict]:
    """Compare installed versions to the target's current dependency contract."""
    checks = []
    env = {**default_environment(), **data["environment"]}
    version = env["python_full_version"]
    supported = SpecifierSet(data["requires_python"]).contains(version, prereleases=True)
    checks.append({"check": "python", "status": "ok" if supported else "error",
                   "message": f"{executable}: Python {version}; requires {data['requires_python']}"})
    versions = data["versions"]
    normalized_versions = {canonicalize_name(k): v for k, v in versions.items()}
    if extras is None:
        extras = ["", "mcp"]
        if "psycopg" in versions: extras.append("pg")
        if "flask" in versions: extras.append("web")
    for raw in data["requirements"]:
        requirement = Requirement(raw)
        if requirement.marker and not any(
            requirement.marker.evaluate({**env, "extra": extra}) for extra in extras
        ):
            continue
        installed = normalized_versions.get(canonicalize_name(requirement.name))
        ok = installed is not None and requirement.specifier.contains(installed, prereleases=True)
        checks.append({"check": f"dependency:{requirement.name}", "status": "ok" if ok else "error",
                       "message": f"{executable}: {requirement.name} {installed or 'missing'}; requires {requirement.specifier or 'any version'} ({data['source']})"})
    return checks


def runtime_checks(executable: str, environment: dict | None = None, *, extras=None) -> list[dict]:
    try:
        # A user-site installation is invisible to -I. Never enable user packages for another runtime.
        own = os.path.abspath(executable) == os.path.abspath(sys.executable)
        flags = ["-E", "-P"] if own and site.ENABLE_USER_SITE else ["-I"]
        proc = subprocess.run([executable, *flags, "-c", _PROBE], capture_output=True,
                              env={**os.environ, **(environment or {})},
                              text=True, timeout=15, check=False)
        if proc.returncode:
            # Do not echo arbitrary startup stderr (may contain local secrets).
            raise ValueError("runtime probe failed; verify dctracker is installed and its editable source exists")
        return evaluate_runtime(json.loads(proc.stdout), executable, extras=extras)
    except (OSError, subprocess.TimeoutExpired, ValueError, KeyError) as exc:
        return [{"check": "runtime", "status": "error", "message": f"{executable}: {exc}"}]


POSTGRES_DRIVER_REMEDY = (
    "The configured PostgreSQL driver is unavailable. Add DCT's pg extra to this same "
    "Python environment, preserving its current extras and source (including editable mode). "
    "Use postgresql+psycopg:// for the bundled driver, then rerun setup."
)


def setup_extras(database_url):
    import sqlalchemy as sa

    try:
        url = sa.engine.make_url(database_url)
    except (sa.exc.ArgumentError, ValueError) as exc:
        raise ValueError("Check the configured database URL before rerunning setup.") from exc
    if url.get_backend_name() != "postgresql":
        return ("", "mcp")
    try:
        dbapi = url.get_dialect().import_dbapi()
    except (ImportError, OSError, sa.exc.NoSuchModuleError):
        raise ValueError(POSTGRES_DRIVER_REMEDY) from None
    return ("", "mcp", "pg") if dbapi.__name__ == "psycopg" else ("", "mcp")


def require_setup_runtime():
    from importlib import import_module

    from dct.config import load_config

    try:
        extras = setup_extras(load_config().database_url)
    except (ValueError, OSError) as exc:
        raise SystemExit(str(exc)) from None
    errors = [row["message"] for row in runtime_checks(sys.executable, extras=extras) if row["status"] == "error"]
    if errors:
        raise SystemExit("\n".join(errors))
    required = (("mcp.server", "MCPServer"), ("ulid", "ULID"), ("sqlalchemy", "create_engine"),
                ("dct.integrations.first_run", "setup"))
    for module, symbol in required:
        try:
            available = callable(getattr(import_module(module), symbol, None))
        except (ImportError, OSError) as exc:
            raise SystemExit(f"Cannot load the required setup module {module} in this environment.") from exc
        if not available:
            raise SystemExit(f"Setup requires {module}.{symbol} in this environment.")


def _known_python(path: Path) -> bool:
    # Preserve the venv path for the probe, even if its binary links to the base interpreter.
    try:
        return path.samefile(sys.executable) or path.samefile(getattr(sys, "_base_executable", sys.executable))
    except OSError:
        return False


def _entrypoint_python(command: str) -> str | None:
    path = Path(command)
    if path.name.lower() == "dct.exe" and not path.is_symlink() and path.parent in script_directories():
        return sys.executable
    with path.open("rb") as stream:
        first = stream.readline(4096)
    if first.startswith(b"#!"):
        try:
            interpreter = first[2:].decode("utf-8").strip()
        except UnicodeError:
            return None
        if Path(interpreter).is_absolute() and _known_python(Path(interpreter)):
            return interpreter
    return None


def configured_runtimes(client: str | None) -> tuple[list[tuple[str, dict]], list[dict]]:
    """Discover direct Python entrypoints from each client's actual MCP config.

    Shell/package-manager launch wrappers require an explicit --python probe.
    Never execute an arbitrary wrapper just to discover what it would launch.
    """
    from dct.integrations import claude
    from dct.integrations.codex import CodexIntegration

    runtimes, checks = [], []
    for name in ([client] if client else ["claude", "codex"]):
        try:
            if name == "codex":
                path = CodexIntegration().config_path
                data = tomllib.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
                entry = data.get("mcp_servers", {}).get("dct")
            else:
                path = claude.CLAUDE_JSON
                data = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
                entry = data.get("mcpServers", {}).get("dct")
            if not isinstance(entry, dict):
                continue
            env = entry.get("env", {})
            if not isinstance(env, dict) or not all(isinstance(v, str) for v in env.values()):
                raise ValueError("MCP environment must contain strings")
            command = entry.get("command")
            resolved = shutil.which(command, path=env.get("PATH", os.environ.get("PATH"))) if isinstance(command, str) else None
            python = None
            if resolved:
                if _known_python(Path(resolved)):
                    python = resolved
                else:
                    python = _entrypoint_python(resolved)
            if python:
                runtimes.append((python, env))
            else:
                checks.append({"check": f"runtime:{name}", "status": "warning",
                               "message": "Configured MCP runtime cannot be inferred safely; use --python for its environment"})
            if any(key in env for key in ("PYTHONPATH", "PYTHONHOME")):
                checks.append({"check": f"runtime-environment:{name}", "status": "warning",
                               "message": "Custom Python import paths are configured; dependency probes ignore those overrides and do not certify this launch environment"})
        except (OSError, ValueError, AttributeError, TypeError):
            checks.append({"check": f"runtime:{name}", "status": "error",
                           "message": "Cannot inspect configured MCP executable/environment"})
    return runtimes, checks


def discover_pythons(extra: list[str] = ()) -> list[str]:
    """Probe this runtime and a directly readable PATH entrypoint interpreter.

    Custom wrappers cannot safely be guessed. --python provides an explicit
    probe for those environments; no arbitrary wrapper command is executed.
    """
    candidates = [sys.executable, *extra]
    command = shutil.which("dct")
    if command:
        try:
            interpreter = _entrypoint_python(command)
            if interpreter:
                candidates.append(interpreter)
        except OSError:
            pass
    # Do NOT realpath Python symlinks: two venvs share a binary but have distinct
    # site-packages, which is precisely the drift this diagnostic must detect.
    return list(dict.fromkeys(os.path.abspath(p) if Path(p).is_file() else p for p in candidates))


def doctor(client: str | None = None, pythons: list[str] = ()) -> dict:
    from dct.config import load_config
    from dct.install_stats import storage_diagnostic
    from dct.integrations.manager import get_integration, integration_status

    checks = [storage_diagnostic()]
    try:
        load_config()
        checks.append({"check": "config", "status": "ok", "message": "DCT configuration parsed; database was not opened or migrated"})
    except (OSError, ValueError) as exc:
        checks.append({"check": "config", "status": "error", "message": f"Cannot read DCT configuration ({type(exc).__name__})"})
    configured, extra_checks = configured_runtimes(client)
    checks.extend(extra_checks)
    candidates = [(p, {}) for p in discover_pythons(pythons)] + configured
    seen = set()
    for executable, environment in candidates:
        key = (executable, tuple(sorted(environment.items())))
        if key not in seen:
            checks.extend(runtime_checks(executable, environment))
            seen.add(key)
    integrations = []
    for name in ([client] if client else ["claude", "codex"]):
        adapter = get_integration(name)
        if client or adapter.detect():
            integrations.append(integration_status(adapter))
    return {"ok": not any(c["status"] == "error" for c in checks) and all(i["ok"] for i in integrations),
            "checks": checks, "integrations": integrations}
