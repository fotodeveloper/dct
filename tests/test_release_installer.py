import io
import os
import subprocess
import tarfile
from pathlib import Path

import pytest

from scripts.build_installer import build_installer

ROOT = Path(__file__).resolve().parents[1]
TAG = "v2.3.4"
VERSION = "2.3.4"
ASSET = "install_dct.sh"


def test_published_installer_matches_quickstart_and_release_instructions():
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    guide = (ROOT / "docs/maintainers.md").read_text(encoding="utf-8")
    assert f"https://github.com/fotodeveloper/dct/releases/latest/download/{ASSET})" in readme
    assert f"sh ~/Downloads/{ASSET}\n" in readme
    assert f'--output "dist/$tag/{ASSET}"' in guide
    assert f'gh release upload "$tag" "dist/$tag/{ASSET}"' in guide


def sdist_fixture(tmp, *, metadata_version=VERSION, project_version=VERSION):
    sdist = tmp / f"dctracker-{VERSION}.tar.gz"
    files = {
        "PKG-INFO": f"Name: dctracker\nVersion: {metadata_version}\n".encode(),
        "pyproject.toml": f'[project]\nname = "dctracker"\nversion = "{project_version}"\n'.encode(),
        "scripts/install.sh": (ROOT / "scripts/install.sh").read_bytes(),
        "dct/assets/setup-strings.json": (ROOT / "dct/assets/setup-strings.json").read_bytes(),
    }
    with tarfile.open(sdist, "w:gz") as archive:
        for path, data in files.items():
            info = tarfile.TarInfo(f"dctracker-{VERSION}/{path}")
            info.size = len(data)
            archive.addfile(info, io.BytesIO(data))
    return sdist


@pytest.mark.slow
def test_release_installer_requests_the_version_verified_in_the_sdist(tmp_path):
    output = tmp_path / "asset" / ASSET
    archive = sdist_fixture(tmp_path)
    build_installer(TAG, archive, output)
    asset = output.read_bytes()
    build_installer(TAG, archive, output)
    assert output.read_bytes() == asset
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    with os.fdopen(os.open(bin_dir / "uv", os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o755), "w") as stub:
        stub.write("""#!/bin/sh
case "$*" in
    'tool dir --bin') printf '%s\\n' "$HOME/tool-bin";;
    'tool dir') printf '%s\\n' "$HOME/tool-dir";;
    'tool install '*) printf '%s\\n' "$@" > "$HOME/resolver-arguments"; exit 75;;
    *) exit 99;;
esac
""")
    env = {"HOME": str(tmp_path), "PATH": f"{bin_dir}:/usr/bin:/bin"}
    result = subprocess.run(["sh", str(output)], cwd=tmp_path, env=env, check=False)
    assert result.returncode == 75
    assert (tmp_path / "resolver-arguments").read_text().splitlines() == [
        "tool", "install", "--quiet", "--python", "3.13", f"dctracker[mcp,pg]=={VERSION}"]


@pytest.mark.parametrize("metadata,project", [("2.3.5", VERSION), (VERSION, "2.3.5")])
def test_rejects_mismatch_before_writing_installer(tmp_path, metadata, project):
    output = tmp_path / ASSET
    archive = sdist_fixture(tmp_path, metadata_version=metadata, project_version=project)
    with pytest.raises(ValueError, match="disagrees"):
        build_installer(TAG, archive, output)
    assert not output.exists()


def test_rejects_tag_that_does_not_identify_the_archive(tmp_path):
    archive = sdist_fixture(tmp_path)
    output = tmp_path / ASSET
    with pytest.raises(ValueError, match="2.3.5/PKG-INFO"):
        build_installer("v2.3.5", archive, output)
    assert not output.exists()


@pytest.mark.slow
def test_release_asset_refuses_checkout_override_before_resolving_tools(tmp_path):
    output = tmp_path / "asset" / ASSET
    build_installer(TAG, sdist_fixture(tmp_path), output)
    result = subprocess.run(["sh", str(output), "--from-checkout"], cwd=tmp_path,
                            env={"HOME": str(tmp_path), "PATH": "/usr/bin:/bin"},
                            text=True, capture_output=True, check=False)
    assert result.returncode == 1
    assert "source checkout" in result.stderr
    assert not (tmp_path / ".local").exists()


@pytest.mark.slow
def test_built_installer_explains_pinned_uv_migration_in_every_locale(tmp_path):
    import json

    output = tmp_path / ASSET
    build_installer(TAG, sdist_fixture(tmp_path), output)
    with os.fdopen(os.open(tmp_path / "dct", os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o755), "w") as stub:
        stub.write("#!/bin/sh\nexit 2\n")
    words = json.loads((ROOT / "dct/assets/setup-strings.json").read_text(encoding="utf-8"))
    assert len(words) == 11
    for language, catalog in words.items():
        result = subprocess.run(
            ["sh", str(output)], cwd=tmp_path, stdin=subprocess.DEVNULL,
            env={"HOME": str(tmp_path), "UV_TOOL_BIN_DIR": str(tmp_path),
                 "PATH": "/usr/bin:/bin", "LC_ALL": language},
            capture_output=True, encoding="utf-8", check=False,
        )
        assert result.returncode == 1
        assert catalog["migrate"] in result.stderr, language
        assert "uv-receipt.toml" in result.stderr and "==" in result.stderr, language
        assert "uv tool install --upgrade" in result.stderr, language
