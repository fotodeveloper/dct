"""`dct upgrade` for uv tools: an exact pin recorded in uv-receipt.toml.

`uv tool upgrade` honours the requirement recorded at install time, so an
installation made with `dctracker[...]==V` stays at V while uv exits 0. The
tests drive the real `cmd_upgrade` against `FakeUv`, which models only the uv
rules that decide the outcome, and assert what the user ends up with: the
installed version, the extras and the Python.
"""

import argparse
import json
import os
import re
import subprocess
import sys
import tomllib
from pathlib import Path
from types import SimpleNamespace

import pytest
from packaging.requirements import Requirement
from packaging.specifiers import SpecifierSet

from dct import cli, update
from dct.integrations import manager, stats_consent

ROOT = Path(__file__).resolve().parents[1]
DELEGATED = ["uv", "tool", "upgrade", "dctracker"]
DCT_COMMAND = '{ name = "dct", install-path = "/opt/x/.local/bin/dct", from = "dctracker" }'


def requirement(extras=("mcp", "pg"), specifier="==1.9.0", source=""):
    fields = ['name = "dctracker"']
    if extras:
        fields.append(f"extras = {json.dumps(list(extras))}")
    if specifier:
        fields.append(f"specifier = {json.dumps(specifier)}")
    if source:
        fields.append(source)
    return "{ " + ", ".join(fields) + " }"


def receipt(*requirements, python='"3.13"', commands=(DCT_COMMAND,), tool="", options=""):
    """A receipt in uv's layout; every argument is raw TOML."""
    lines = ["[tool]", f"requirements = [{', '.join(requirements)}]"]
    if tool:
        lines.append(tool)
    if python is not None:
        lines.append(f"python = {python}")
    lines.append(f"entrypoints = [{', '.join(commands)}]")
    if options:
        lines += ["", "[tool.options]", options]
    return "\n".join(lines) + "\n"


class FakeUv:
    """The uv rules behind the bug, with no process and no network.

    - `tool upgrade` resolves within the recorded specifier and exits 0 even
      when that leaves the version unchanged.
    - `tool install` replaces the recorded requirement and Python, but keeps
      an installed version that satisfies the request unless told to upgrade
      or reinstall.
    """

    def __init__(self, tool_dir):
        self.path = tool_dir / "uv-receipt.toml"
        self.installed = None
        self.releases = ["1.9.0"]
        self.returncode = 0
        self.calls = []
        self.refreshes = 0

    def given(self, text):
        """An existing 1.9.0 installation with this receipt; 1.9.1 is out."""
        self.path.write_text(text, encoding="utf-8")
        self.installed = "1.9.0"
        self.releases = ["1.9.0", "1.9.1"]

    def tool(self):
        return tomllib.loads(self.path.read_text(encoding="utf-8"))["tool"]

    def run(self, cmd, **_kwargs):
        self.calls.append(list(cmd))
        if self.returncode:
            return SimpleNamespace(returncode=self.returncode)
        if cmd[:3] == ["uv", "tool", "install"]:
            wanted = Requirement(cmd[-1])
            assert wanted.name == "dctracker"
            python = json.dumps(cmd[cmd.index("--python") + 1]) if "--python" in cmd else None
            self.path.write_text(receipt(
                requirement(sorted(wanted.extras), str(wanted.specifier)), python=python),
                encoding="utf-8")
            resolve = self.installed is None or {"--upgrade", "-U", "--reinstall"} & set(cmd)
        else:
            assert cmd == DELEGATED
            resolve = True
        if resolve:
            try:
                allowed = SpecifierSet(self.tool()["requirements"][0].get("specifier", ""))
            except (OSError, ValueError, LookupError, TypeError, AttributeError):
                return SimpleNamespace(returncode=1)  # uv reports an invalid receipt
            self.installed = [v for v in self.releases if v in allowed][-1]
        return SimpleNamespace(returncode=0)


@pytest.fixture
def uv(monkeypatch):
    """This process runs from uv's default tool directory in the fake home."""
    for var in ("UV_TOOL_DIR", "UV_TOOL_BIN_DIR", "XDG_DATA_HOME", "XDG_BIN_HOME"):
        monkeypatch.delenv(var, raising=False)
    fake = FakeUv(run_from(monkeypatch, Path.home() / ".local/share/uv/tools"))

    def refresh():
        fake.refreshes += 1
        return []

    monkeypatch.setattr(update, "_read_direct_url", lambda *a: None)
    monkeypatch.setattr(subprocess, "run", fake.run)
    monkeypatch.setattr(manager, "refresh_integrations", refresh)
    monkeypatch.setattr(stats_consent, "human_terminal", lambda: False)
    return fake


def run_from(monkeypatch, tools):
    tool_dir = tools / "dctracker"
    tool_dir.mkdir(parents=True)
    monkeypatch.setattr(sys, "prefix", str(tool_dir))
    monkeypatch.setattr(sys, "executable", str(tool_dir / "bin" / "python"))
    return tool_dir


def upgrade():
    cli.cmd_upgrade(argparse.Namespace())


def refused(uv, capsys):
    """Run a refused upgrade: non-zero exit, nothing started or changed, and
    guidance that names the receipt and a manual command. Returns the text."""
    before = uv.path.read_bytes() if uv.path.is_file() else None
    with pytest.raises(SystemExit) as failure:
        upgrade()
    code = failure.value.code
    assert code not in (None, 0)
    assert uv.calls == [] and uv.refreshes == 0
    assert (uv.path.read_bytes() if uv.path.is_file() else None) == before
    text = capsys.readouterr().err + (code if isinstance(code, str) else "")
    assert str(uv.path) in text and "uv tool install" in text
    return text


# ── an exact pin no longer holds the installation back ───────────────────────

def test_quickstart_installation_reaches_every_later_release(uv):
    """The release installer's own command, then two releases in a row."""
    uv.run(["uv", "tool", "install", "--quiet", "--python", "3.13", "dctracker[mcp,pg]==1.9.0"])
    assert uv.installed == "1.9.0"
    for release in ("1.9.1", "1.10.0"):
        uv.releases.append(release)
        upgrade()
        assert uv.installed == release
        assert uv.tool()["requirements"][0]["extras"] == ["mcp", "pg"]
        assert uv.tool()["python"] == "3.13"
    assert uv.refreshes == 2


@pytest.mark.parametrize("specifier", ["==1.9.0", "== 1.9.0", "===1.9.0"])
@pytest.mark.parametrize("extras", [(), ("mcp",), ("mcp", "pg", "web")])
def test_reinstall_keeps_exactly_the_recorded_extras(uv, specifier, extras):
    uv.given(receipt(requirement(extras, specifier)))
    upgrade()
    assert uv.installed == "1.9.1"
    assert uv.tool()["requirements"][0].get("extras", []) == list(extras)


@pytest.mark.parametrize("python", [
    "3.12", "cpython-3.13-macos-aarch64-none", "/opt/python builds/bin/python3.13"])
def test_reinstall_keeps_the_recorded_python(uv, python):
    uv.given(receipt(requirement(), python=json.dumps(python)))
    upgrade()
    assert uv.installed == "1.9.1"
    assert uv.tool()["python"] == python


@pytest.mark.parametrize("variable", ["UV_TOOL_DIR", "XDG_DATA_HOME"])
def test_reinstall_follows_a_relocated_tool_directory(uv, monkeypatch, tmp_path, variable):
    tools = tmp_path / "data" / "uv" / "tools"
    monkeypatch.setenv(variable, str(tools if variable == "UV_TOOL_DIR" else tmp_path / "data"))
    uv.path = run_from(monkeypatch, tools) / "uv-receipt.toml"
    uv.given(receipt(requirement()))
    upgrade()
    assert uv.installed == "1.9.1"


def test_failed_reinstall_reports_uv_exit_code_without_a_second_attempt(uv):
    uv.given(receipt(requirement()))
    uv.returncode = 2
    with pytest.raises(SystemExit) as failure:
        upgrade()
    assert failure.value.code == 2
    assert [call[:3] for call in uv.calls] == [["uv", "tool", "install"]]
    assert uv.refreshes == 0


# ── nothing holds the version: uv reads its own receipt and keeps it all ─────

@pytest.mark.parametrize("text", [
    pytest.param(receipt(requirement(specifier="")), id="unpinned"),
    pytest.param(receipt(requirement(specifier=">=1.9.0")), id="lower-bound"),
    pytest.param(receipt(requirement(specifier=">=1.9, <2")), id="range"),
    pytest.param(receipt(requirement(specifier="==1.*")), id="wildcard-is-a-range"),
    pytest.param(receipt(requirement(specifier=""), python=None), id="default-python"),
    pytest.param(receipt(requirement(specifier=""), '{ name = "plugin-a", specifier = "==1.0" }'),
                 id="another-package-is-pinned"),
    pytest.param(receipt(requirement(specifier=""),
                         tool='constraints = [{ name = "sqlalchemy", specifier = "==2.0.52" }]'),
                 id="constraint-on-another-package"),
    pytest.param(receipt(requirement(specifier=""), options='prerelease = "allow"'), id="options"),
    pytest.param(receipt(requirement(specifier="", source='directory = "/opt/x/dct"')), id="checkout"),
    pytest.param(receipt(requirement(specifier="", source='git = "https://example.invalid/dct"')),
                 id="git"),
])
def test_unpinned_receipt_is_left_to_uv_tool_upgrade(uv, text):
    uv.given(text)
    upgrade()
    assert uv.calls == [DELEGATED]
    assert uv.path.read_text(encoding="utf-8") == text
    assert uv.installed == "1.9.1"


# ── a pin that a plain reinstall would not carry over: refuse, change nothing ─

@pytest.mark.parametrize("text", [
    pytest.param(receipt(requirement(), '{ name = "plugin-a" }'), id="additional-requirement"),
    pytest.param(receipt(requirement(), requirement(("web",))), id="package-listed-twice"),
    pytest.param(receipt(requirement(), tool='constraints = [{ name = "sqlalchemy", specifier = "<2.1" }]'),
                 id="constraints"),
    pytest.param(receipt(requirement(), tool='overrides = [{ name = "sqlalchemy", specifier = "<2.1" }]'),
                 id="overrides"),
    pytest.param(receipt(requirement(), tool='build-constraint-dependencies = [{ name = "setuptools" }]'),
                 id="build-constraints"),
    pytest.param(receipt(requirement(), tool="setting-from-a-newer-uv = true"), id="unknown-setting"),
    pytest.param(receipt(requirement()) + "\n[future]\nsetting = true\n", id="unknown-table"),
    pytest.param(receipt(requirement(), options='prerelease = "allow"'), id="options"),
    pytest.param(receipt(requirement(source='index = "https://example.invalid/simple"')), id="index"),
    pytest.param(receipt(requirement(source="marker = \"sys_platform == 'darwin'\"")), id="marker"),
    pytest.param(receipt(requirement(), commands=(
        DCT_COMMAND, '{ name = "plug", install-path = "/opt/x/.local/bin/plug", from = "plugin-a" }')),
        id="command-of-another-package"),
    pytest.param(receipt(requirement(specifier="==1.9.0, >=1.0")), id="pin-with-another-clause"),
    pytest.param(receipt(requirement(), python=None), id="no-recorded-python"),
    pytest.param(receipt(requirement(), python="3.13"), id="python-is-a-number"),
    pytest.param(receipt(requirement(), python='""'), id="python-is-empty"),
    pytest.param(receipt(requirement(), python='"--index=https://example.invalid"'),
                 id="python-reads-as-an-option"),
    pytest.param(receipt('{ name = "dctracker", extras = "mcp", specifier = "==1.9.0" }'),
                 id="extras-is-a-string"),
    pytest.param(receipt(requirement(("mcp", "pg] @ https://example.invalid/x"))), id="extra-is-no-name"),
])
def test_pinned_receipt_with_more_than_extras_and_python_is_refused(uv, capsys, text):
    uv.given(text)
    refused(uv, capsys)


@pytest.mark.parametrize("text", [
    pytest.param(receipt(requirement(specifier=""),
                         tool='constraints = [{ name = "dctracker", specifier = "==1.9.0" }]'),
                 id="constraint"),
    pytest.param(receipt(requirement(specifier=""),
                         tool='overrides = [{ name = "dctracker", specifier = "==1.9.0" }]'),
                 id="override"),
    pytest.param(receipt(requirement(
        specifier="", source='url = "https://example.invalid/dctracker-1.9.0-py3-none-any.whl"')),
        id="archive-url"),
    pytest.param(receipt(requirement(
        specifier="", source='path = "/opt/x/dctracker-1.9.0-py3-none-any.whl"')), id="archive-path"),
])
def test_version_held_outside_the_requirement_is_not_a_silent_success(uv, capsys, text):
    """uv would exit 0 at the old version here too, without any `==` in the
    requirement itself."""
    uv.given(text)
    refused(uv, capsys)


@pytest.mark.parametrize("content", [
    pytest.param(None, id="missing"),
    pytest.param(b"", id="empty"),
    pytest.param(b"[tool\n", id="not-toml"),
    pytest.param(b"\xff\xfe\x00", id="not-utf8"),
    pytest.param(b'tool = "dctracker"\n', id="tool-is-no-table"),
    pytest.param(b"[tool]\nrequirements = []\n", id="no-requirement"),
    pytest.param(b'[tool]\nrequirements = "dctracker==1.9.0"\n', id="requirements-is-a-string"),
    pytest.param(b'[tool]\nrequirements = ["dctracker==1.9.0"]\n', id="requirement-is-a-string"),
    pytest.param(b'[tool]\nrequirements = [{ specifier = "==1.9.0" }]\n', id="requirement-without-name"),
    pytest.param(b'[tool]\nrequirements = [{ name = "dctracker", specifier = 1.9 }]\n',
                 id="specifier-is-a-number"),
])
def test_unrecognised_receipt_is_refused_with_manual_instructions(uv, capsys, content):
    if content is not None:
        uv.path.write_bytes(content)
    refused(uv, capsys)


def test_refusal_does_not_print_index_credentials(uv, capsys):
    uv.given(receipt(requirement(), options=(
        'index = [{ url = "https://user:s3cret@example.invalid/simple", default = true }]')))
    assert "s3cret" not in refused(uv, capsys)


def test_pin_outside_the_directory_uv_manages_now_is_refused(uv, capsys, monkeypatch, tmp_path):
    """`uv tool install` would create a SECOND installation there and leave
    the running one at the old version."""
    uv.given(receipt(requirement()))
    monkeypatch.setenv("UV_TOOL_DIR", str(tmp_path / "elsewhere"))
    assert f"UV_TOOL_DIR to {uv.path.parent.parent}" in refused(uv, capsys)


@pytest.mark.parametrize("running_from_legacy", [False, True])
def test_existing_legacy_macos_directory_is_the_one_uv_manages(
        uv, capsys, monkeypatch, running_from_legacy):
    """uv prefers ~/Library/Application Support/uv to XDG while it exists."""
    tools = Path.home() / "Library/Application Support/uv/tools"
    if running_from_legacy:
        uv.path = run_from(monkeypatch, tools) / "uv-receipt.toml"
    else:
        tools.mkdir(parents=True)
    uv.given(receipt(requirement()))
    if running_from_legacy:
        upgrade()
        assert uv.installed == "1.9.1"
    else:
        refused(uv, capsys)


# ── the source installer's guidance for an incompatible installation ─────────

@pytest.mark.slow
def test_installer_guidance_gives_a_command_that_leaves_the_pin(tmp_path):
    tool_bin = tmp_path / "bin"
    tool_bin.mkdir()
    with os.fdopen(os.open(tool_bin / "dct", os.O_CREAT | os.O_WRONLY, 0o755), "w") as stream:
        stream.write("#!/bin/sh\nexit 2\n")
    result = subprocess.run(
        ["sh", str(ROOT / "scripts/install.sh"), "--quick"], stdin=subprocess.DEVNULL,
        env={"HOME": str(tmp_path), "PATH": "/usr/bin:/bin", "UV_TOOL_BIN_DIR": str(tool_bin)},
        capture_output=True, text=True, check=False)
    assert result.returncode == 1
    command = re.search(r"uv tool install .*dctracker\[.*", result.stderr)
    assert command, result.stderr
    assert "--upgrade" in command[0] and "--python" in command[0]
    assert "==" not in command[0]
