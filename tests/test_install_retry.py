import json
import os
import subprocess
from pathlib import Path

import pytest

from dct.integrations import codex

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def adapter(tmp_path, monkeypatch):
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "codex"))
    return codex.CodexIntegration()


def test_receipt_survives_relocation_and_repair_then_uninstall(adapter, monkeypatch):
    adapter.server_command = "/old folder/dct"
    adapter.install_mcp()
    monkeypatch.setattr(codex, "installed_executable", lambda: "/new folder/dct")
    moved = codex.CodexIntegration()
    before = moved.config_path.read_bytes()
    result = moved.install_mcp()
    assert Path(result["backup"]).read_bytes() == before
    assert 'command = "/new folder/dct"' in moved.config_path.read_text()
    monkeypatch.setattr(codex, "installed_executable", lambda: "/third folder/dct")
    assert "mcp" in moved.uninstall()["removed"]
    receipt = moved.mcp_ownership_path
    assert not receipt.exists()
    assert not list(receipt.parent.glob(receipt.name + ".bak-dct-*"))


def test_inline_parent_table_cannot_receive_a_managed_block(adapter):
    adapter.home.mkdir()
    owner = 'mcp_servers = { other = { command = "example" } }\n'
    adapter.config_path.write_text(owner)
    with pytest.raises(ValueError, match="inline"):
        adapter.install_mcp()
    assert adapter.config_path.read_text() == owner
    assert not adapter.mcp_ownership_path.exists()


def test_legacy_marked_matching_registration_has_no_ownership(adapter):
    adapter.home.mkdir()
    original = codex.MCP_BLOCK + "\n"
    adapter.config_path.write_text(original)
    adapter.install_mcp()
    result = adapter.uninstall()
    assert "mcp" not in result["removed"]
    assert "remove" in result["message"] and "repair" not in result["message"]
    assert adapter.config_path.read_text() == original


def test_edited_owned_registration_survives_repair_and_uninstall(adapter):
    adapter.install_mcp()
    edited = adapter.config_path.read_text().replace('DCT_ACTOR_TYPE = "agent"', '# owner choice')
    adapter.config_path.write_text(edited)
    adapter.install_mcp()
    assert adapter.config_path.read_text() == edited
    assert "mcp" not in adapter.uninstall()["removed"]
    assert adapter.config_path.read_text() == edited
    assert not adapter.mcp_ownership_path.exists()
    assert adapter.install_mcp()["status"] == "preserved"
    warning = next(check for check in adapter.doctor() if check["check"] == "mcp_ownership")
    assert warning["status"] == "warning"
    assert str(adapter.config_path) in warning["message"]
    assert adapter.config_path.read_text() == edited
    assert not adapter.mcp_ownership_path.exists()


def test_interrupted_relocation_can_resume_from_the_previous_block(adapter, monkeypatch):
    adapter.server_command = "/old/dct"
    adapter.install_mcp()
    before = adapter.config_path.read_bytes()
    adapter.server_command = "/new/dct"
    write = codex.atomic_write

    def interrupted(path, content, **kwargs):
        if path == adapter.config_path:
            raise OSError("disk full")
        return write(path, content, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(codex, "atomic_write", interrupted)
        with pytest.raises(OSError, match="disk full"):
            adapter.install_mcp()
    assert adapter.config_path.read_bytes() == before
    adapter.install_mcp()
    assert 'command = "/new/dct"' in adapter.config_path.read_text()
    assert "mcp" in adapter.uninstall()["removed"]


def test_duplicate_block_inside_multiline_value_is_preserved(adapter):
    adapter.install_mcp()
    block = adapter.config_path.read_text()
    raw = 'fixture = """\n' + block + '"""\n' + block
    adapter.config_path.write_text(raw)
    assert "mcp" not in adapter.uninstall()["removed"]
    assert adapter.config_path.read_text() == raw


@pytest.mark.parametrize("postgres", [False, True])
def test_existing_runtime_requires_only_its_configured_database_driver(postgres, tmp_path, monkeypatch):
    import sys

    from dct.integrations import doctor

    config = tmp_path / "dct.toml"
    url = "postgresql+psycopg://owner:private@example.invalid/project" if postgres else "sqlite://"
    config.write_text(f'[database]\nurl = "{url}"\n')
    monkeypatch.delenv("DCT_DATABASE_URL", raising=False)
    monkeypatch.setenv("DCT_CONFIG_PATH", str(config))
    monkeypatch.setitem(sys.modules, "psycopg", None)
    probes = []
    monkeypatch.setattr(doctor, "runtime_checks", lambda *args, **kw: probes.append(kw["extras"]) or [])
    if postgres:
        with pytest.raises(SystemExit, match="pg extra") as failure:
            doctor.require_setup_runtime()
        assert "private" not in str(failure.value)
        assert not probes
    else:
        doctor.require_setup_runtime()
        assert probes == [("", "mcp")]


def test_advanced_postgres_without_driver_names_remedy_and_preserves_config(tmp_path, monkeypatch):
    import sys

    from dct.integrations import first_run

    path = tmp_path / "dct.toml"
    with os.fdopen(os.open(path, os.O_CREAT | os.O_WRONLY, 0o600), "w") as file:
        file.write('[database]\nurl = "sqlite://"\n')
    original = path.read_bytes()
    monkeypatch.delenv("DCT_DATABASE_URL", raising=False)
    monkeypatch.setenv("DCT_CONFIG_PATH", str(path))
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr("builtins.input", lambda prompt: "postgresql")
    monkeypatch.setattr(first_run.getpass, "getpass", lambda prompt: "postgresql://user:private@db.invalid/proj")
    monkeypatch.setitem(sys.modules, "psycopg", None)
    with pytest.raises(ValueError, match="pg extra") as failure:
        first_run._configure_database(True)
    assert "private" not in str(failure.value)
    assert path.read_bytes() == original


def executable(path, contents):
    with os.fdopen(os.open(path, os.O_CREAT | os.O_WRONLY, 0o755), "w") as stream:
        stream.write("#!/bin/sh\n" + contents)


@pytest.mark.slow
@pytest.mark.parametrize("compatible", [False, True])
@pytest.mark.parametrize("on_path", [False, True])
def test_launcher_preserves_existing_environments(tmp_path, compatible, on_path):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    tool_bin = tmp_path / "tools with spaces"
    tool_bin.mkdir()
    target = bin_dir if on_path else tool_bin
    executable(bin_dir / "uv", """
case "$*" in
  "tool dir --bin") printf '%s\\n' "$UV_TOOL_BIN_DIR";;
  "tool dir") printf '%s\\n' "$HOME/uv/tools";;
  *) printf '%s\\n' "$*" >> "$HOME/mutations"; exit 20;;
esac
""")
    executable(target / "dct", """
printf '%s\\n' "$*" >> "$HOME/dct-calls"
if [ "$*" = "setup --check-runtime" ]; then
    if [ "$COMPATIBLE" != 1 ]; then exit 2; fi
    echo "DCT setup runtime ready"
fi
""")
    env = {"PATH": f"{bin_dir}:/usr/bin:/bin", "HOME": str(tmp_path), "UV_TOOL_BIN_DIR": str(tool_bin),
           "COMPATIBLE": str(int(compatible))}
    proc = subprocess.run(["sh", str(ROOT / "scripts/install.sh"), "--from-checkout", "--quick",
                           "--client", "codex"], stdin=subprocess.DEVNULL, capture_output=True, text=True, env=env, check=False)
    assert not (tmp_path / "mutations").exists()
    expected = ["setup --check-runtime"]
    if compatible:
        assert proc.returncode == 0, proc.stderr
        expected.append("setup --quick --client codex")
        assert (f"Add {tool_bin} to your shell PATH" in proc.stderr) == (not on_path)
    else:
        assert proc.returncode != 0
        assert "editable" in proc.stderr and "extras" in proc.stderr
    assert (tmp_path / "dct-calls").read_text().splitlines() == expected


@pytest.mark.slow
def test_broken_managed_launcher_is_not_replaced(tmp_path):
    tool_bin = tmp_path / "bin"
    tool_bin.mkdir()
    (tool_bin / "dct").symlink_to(tmp_path / "missing")
    env = {"HOME": str(tmp_path), "PATH": "/usr/bin:/bin", "UV_TOOL_BIN_DIR": str(tool_bin)}
    proc = subprocess.run(["sh", str(ROOT / "scripts/install.sh"), "--quick"], env=env,
                          stdin=subprocess.DEVNULL, text=True, capture_output=True, check=False)
    assert proc.returncode == 1
    assert str(tool_bin / "dct") in proc.stderr and "editable" in proc.stderr
    assert (tool_bin / "dct").is_symlink()


@pytest.mark.slow
def test_runtime_probe_does_not_configure_clients_or_open_database(tmp_path):
    import sys

    env = {**os.environ, "HOME": str(tmp_path), "DCT_DATABASE_URL": "invalid://unused",
           "PYTHONPATH": str(ROOT), "XDG_STATE_HOME": str(tmp_path / "stats"),
           "CODEX_HOME": str(tmp_path / "codex"), "XDG_CONFIG_HOME": str(tmp_path / "config")}
    result = subprocess.run([sys.executable, "-m", "dct.cli", "setup", "--check-runtime"],
                            cwd=tmp_path, env=env, text=True, capture_output=True, check=True)
    assert result.stdout.strip() == "DCT setup runtime ready"
    assert not list(tmp_path.iterdir())


@pytest.mark.slow
@pytest.mark.parametrize("manager", ["uv", "pipx", "discovered-uv", "default-pipx", "legacy-pipx", "mac-pipx", "discovered-pipx"])
@pytest.mark.parametrize("runtime", ["orphan", "ready", "incompatible"])
def test_managed_environment_without_public_launcher(tmp_path, manager, runtime):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    tool = tmp_path / "tool dir"
    env = {"HOME": str(tmp_path), "PATH": f"{bin_dir}:/usr/bin:/bin"}
    if manager == "uv":
        env["UV_TOOL_DIR"] = str(tool)
    elif manager == "pipx":
        env["PIPX_HOME"] = str(tool)
        tool = tool / "venvs"
    elif manager == "default-pipx":
        tool = tmp_path / ".local/share/pipx/venvs"
    elif manager == "legacy-pipx":
        tool = tmp_path / ".local/pipx/venvs"
    elif manager == "mac-pipx":
        tool = tmp_path / "Library/Application Support/pipx/venvs"
    elif manager == "discovered-pipx":
        tool = tmp_path / "custom venvs"
        executable(bin_dir / "pipx", """
[ "$*" = "environment --value PIPX_LOCAL_VENVS" ] || exit 1
echo "$HOME/custom venvs"
""")
    executable(bin_dir / "uv", """
case "$*" in
  "tool dir --bin") printf '%s\\n' "$HOME/bin";;
  "tool dir") printf '%s\\n' "$HOME/tool dir";;
  *) printf '%s\\n' "$*" >> "$HOME/mutations"; exit 20;;
esac
""")
    tool = tool / "dctracker"
    tool.mkdir(parents=True)
    (tool / "owner-file").write_text("keep")
    if runtime != "orphan":
        (tool / "bin").mkdir()
        env["READY"] = runtime
        executable(tool / "bin/dct", """
echo "$PATH" > "$HOME/setup-path"
printf '%s\\n' "$*" >> "$HOME/calls"
if [ "$*" = "setup --check-runtime" ]; then
    [ "$READY" = ready ] || exit 2
    echo "DCT setup runtime ready"
fi
""")
    result = subprocess.run(["sh", str(ROOT / "scripts/install.sh"), "--from-checkout", "--quick",
                             "--client", "codex"], env=env,
                            stdin=subprocess.DEVNULL, capture_output=True, text=True, check=False)
    if runtime == "ready":
        assert result.returncode == 0, result.stderr
        assert (tmp_path / "calls").read_text().splitlines() == ["setup --check-runtime", "setup --quick --client codex"]
        assert "Add " not in result.stdout and "shell PATH" not in result.stdout
        assert "public launcher" in result.stderr and "package manager" in result.stderr
        assert (tmp_path / "setup-path").read_text().strip() == env["PATH"]
    elif runtime == "incompatible":
        assert result.returncode == 1 and "original package manager" in result.stderr
        assert (tmp_path / "calls").read_text().splitlines() == ["setup --check-runtime"]
    else:
        assert result.returncode == 1
        assert "incomplete" in result.stderr and str(tool) in result.stderr
        assert "move" in result.stderr and "rerun" in result.stderr
        assert "uv tool upgrade" not in result.stderr
    assert (tool / "owner-file").read_text() == "keep"
    assert not (tmp_path / "mutations").exists()


@pytest.mark.parametrize("linked", [False, True])
def test_bad_proof_never_authorizes_repair_or_uninstall(adapter, linked):
    adapter.install_mcp()
    before = adapter.config_path.read_bytes()
    receipt = adapter.mcp_ownership_path
    if linked:
        target = receipt.rename(adapter.home / "other.json")
        receipt.symlink_to(target)
        message = "expected a regular DCT ownership file"
    else:
        invalid = json.loads(receipt.read_text())
        invalid["token"] = "broken"
        receipt.write_text(json.dumps(invalid))
        message = "invalid DCT MCP ownership record"
    original = receipt.read_bytes()
    checks = adapter.doctor()
    assert [r["status"] for r in checks if r["check"] == "mcp"] == ["ok"]
    proof = next(r for r in checks if r["check"] == "mcp_ownership")
    assert proof["status"] == "error" and "backup" in proof["message"]
    assert {"command", "actor"} <= {r["check"] for r in checks}
    adapter.server_command = "/new/dct"
    for operation in (adapter.install_mcp, adapter.uninstall):
        with pytest.raises(ValueError, match=message):
            operation()
        assert adapter.config_path.read_bytes() == before
        assert receipt.read_bytes() == original
        assert receipt.is_symlink() == linked


def test_relocation_preserves_crlf_and_unrelated_config(adapter):
    adapter.home.mkdir()
    original = b'owner = "keep"\r\n'
    adapter.config_path.write_bytes(original)
    adapter.install_mcp()
    adapter.server_command = "/moved/dct"
    adapter.install_mcp()
    updated = adapter.config_path.read_bytes()
    assert updated.startswith(original)
    assert b'command = "/moved/dct"\r\n' in updated
    assert b"\n" not in updated.replace(b"\r\n", b"")
    assert "mcp" in adapter.uninstall()["removed"]
    assert adapter.config_path.read_bytes().rstrip(b"\r\n") == original.rstrip(b"\r\n")


def test_interrupted_relocation_can_resume_after_config_replacement(adapter, monkeypatch):
    adapter.server_command = "/old/dct"
    adapter.install_mcp()
    adapter.server_command = "/new/dct"
    write = codex.atomic_write

    def interrupted(path, content, **kwargs):
        if path == adapter.mcp_ownership_path and len(json.loads(content)["blocks"]) == 1:
            raise OSError("disk full")
        return write(path, content, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(codex, "atomic_write", interrupted)
        with pytest.raises(OSError, match="disk full"):
            adapter.install_mcp()
    after_swap = adapter.config_path.read_bytes()
    assert b'command = "/new/dct"' in after_swap
    adapter.install_mcp()
    assert adapter.config_path.read_bytes() == after_swap
    assert len(json.loads(adapter.mcp_ownership_path.read_text())["blocks"]) == 1
    assert "mcp" in adapter.uninstall()["removed"]


@pytest.mark.parametrize("own", [False, True])
@pytest.mark.parametrize("user_site", [False, True])
def test_probe_binary_launcher_without_executing_it(adapter, monkeypatch, tmp_path, own, user_site):
    import site
    import sys
    import sysconfig

    from dct.integrations import doctor

    adapter.home.mkdir()
    target = tmp_path / "dct.exe"
    target.write_bytes(b"MZ\x90\x00\x03\x00\x00\x00")
    adapter.config_path.write_text('[mcp_servers.dct]\ncommand = "dct.exe"\n')
    monkeypatch.setattr(doctor.shutil, "which", lambda *args, **kwargs: str(target))
    monkeypatch.setattr(site, "ENABLE_USER_SITE", user_site)
    monkeypatch.setattr(sysconfig, "get_path", lambda name, scheme=None: str(
        tmp_path if own and bool(scheme) == user_site else tmp_path / "other"))
    monkeypatch.setattr(subprocess, "run", lambda *args, **kwargs: pytest.fail("unexpected launch"))
    runtimes, checks = doctor.configured_runtimes("codex")
    if own:
        assert runtimes == [(sys.executable, {})] and not checks
    else:
        assert not runtimes and [row["status"] for row in checks] == ["warning"]


def test_runtime_probe_user_site_only_for_current_interpreter(monkeypatch):
    import site
    import sys

    from dct.integrations import doctor

    calls = []

    def probe(args, **kw):
        calls.append(args[1:args.index("-c")])
        return subprocess.CompletedProcess(args, 1)

    monkeypatch.setattr(site, "ENABLE_USER_SITE", True)
    monkeypatch.setattr(subprocess, "run", probe)
    doctor.runtime_checks(sys.executable)
    doctor.runtime_checks("/other/venv/bin/python")
    monkeypatch.setattr(site, "ENABLE_USER_SITE", False)
    doctor.runtime_checks(sys.executable)
    assert calls == [["-E", "-P"], ["-I"], ["-I"]]


def test_configured_psycopg_requests_pg_extra(monkeypatch):
    from types import SimpleNamespace

    import sqlalchemy as sa

    from dct.integrations import doctor

    url = "postgresql+psycopg://localhost/test"
    monkeypatch.setenv("DCT_DATABASE_URL", url)
    monkeypatch.setattr(sa.engine.make_url(url).get_dialect(), "import_dbapi",
                        lambda: SimpleNamespace(__name__="psycopg"))
    probes = []
    monkeypatch.setattr(doctor, "runtime_checks", lambda *a, **kw: probes.append(kw["extras"]) or [])
    doctor.require_setup_runtime()
    assert probes == [("", "mcp", "pg")]


@pytest.mark.slow
@pytest.mark.parametrize("active,shadow", [("2.0", "1.0"), ("1.0", "2.0")])
def test_real_probe_checks_first_distribution_in_import_order(tmp_path, monkeypatch, active, shadow):
    from dct.integrations import doctor

    roots = [tmp_path / "user", tmp_path / "system"]
    for root, name, version in [(roots[0], "audit_dep", active), (roots[1], "audit_dep", shadow),
                                (roots[0], "dctracker", "1.0")]:
        folder = root / f"{name}-{version}.dist-info"
        folder.mkdir(parents=True)
        dep = "Requires-Dist: audit-dep>=2\n" if name == "dctracker" else ""
        (folder / "METADATA").write_text(f"Metadata-Version: 2.1\nName: {name}\nVersion: {version}\n{dep}")
    inject = f"import sys; sys.path[:0] = {[str(p) for p in roots]!r}\n"
    monkeypatch.setattr(doctor, "_PROBE", inject + doctor._PROBE)
    monkeypatch.setenv("DCT_DATABASE_URL", "sqlite://")
    if active == "2.0":
        doctor.require_setup_runtime()
    else:
        with pytest.raises(SystemExit, match="audit-dep 1.0"):
            doctor.require_setup_runtime()


@pytest.mark.parametrize("name", ["python-wrapper", "python3", "python.exe", "script"])
def test_unknown_interpreter_never_runs(adapter, monkeypatch, tmp_path, name):
    from dct.integrations import doctor

    adapter.home.mkdir()
    path = tmp_path / name
    path.write_text("#!/tmp/python-wrapper\n")
    adapter.config_path.write_text(f'[mcp_servers.dct]\ncommand = "{name}"\n')
    monkeypatch.setattr(doctor.shutil, "which", lambda *args, **kwargs: str(path))
    monkeypatch.setattr(subprocess, "run", lambda *args, **kwargs: pytest.fail("unknown command"))
    runtimes, rows = doctor.configured_runtimes("codex")
    assert not runtimes and rows[0]["status"] == "warning"


def test_current_user_script_discovered_even_when_missing_from_path(monkeypatch, tmp_path):
    import site
    import sysconfig

    from dct.integrations import base

    user = tmp_path / "user"
    user.mkdir()
    exe = user / ("dct.exe" if os.name == "nt" else "dct")
    executable(exe, "exit 0")
    monkeypatch.setattr(site, "ENABLE_USER_SITE", True)
    monkeypatch.setattr(sysconfig, "get_path", lambda name, scheme=None: str(user if scheme else tmp_path))
    monkeypatch.setattr(base.shutil, "which", lambda *args: None)
    assert base.installed_executable() == str(exe)


@pytest.mark.slow
@pytest.mark.parametrize("failure", [0, 2])
def test_checkout_install_finishes_setup_even_if_shell_update_fails(tmp_path, failure):
    tools = tmp_path / "bin"
    tools.mkdir()
    (tmp_path / "public").mkdir()
    executable(tools / "uv", """
case "$*" in
    "tool dir --bin") echo "$HOME/public";;
    "tool dir") echo "$HOME/tools";;
    "tool install "*) echo "$*" > "$HOME/install"; ln -s "$HOME/start" "$HOME/public/dct";;
    "tool update-shell") echo updated > "$HOME/update"; exit "$FAILURE";;
    *) exit 99;;
esac
""")
    executable(tmp_path / "start", 'echo "$*" > "$HOME/args"')
    env = {"HOME": str(tmp_path), "PATH": f"{tools}:/usr/bin:/bin", "FAILURE": str(failure)}
    run = subprocess.run(["sh", str(ROOT / "scripts/install.sh"), "--from-checkout", "--quick", "--client", "both"],
                         env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True, check=False)
    assert run.returncode == 0, run.stderr
    assert (tmp_path / "install").read_text().strip() == f"tool install --quiet --python 3.13 {ROOT}[mcp,pg]"
    assert (tmp_path / "update").exists()
    assert (tmp_path / "args").read_text().strip() == "setup --quick --client both"
    if failure:
        assert "PATH" in run.stderr and str(tmp_path / "public") in run.stderr


def test_uninstall_cli_prints_manual_removal_guidance(adapter, capsys):
    from dct import cli

    adapter.home.mkdir()
    adapter.config_path.write_text(codex.MCP_BLOCK + "\n")
    cli.cmd_integrate(cli.build_parser().parse_args(["integrate", "uninstall", "codex"]))
    output = capsys.readouterr().out
    assert "manually remove" in output and "repair codex" not in output
