"""Tests for the dct init installer (setup.py)."""

import dct.integrations.claude as setup

_ALL_HOOKS = [
    "dct-check-changelog.sh",
    "dct-check-changelog-on-stop.sh",
    "dct-plan-autoscan.sh",
    "dct-task-mirror.sh",
]


def test_install_hook_creates_symlinks(tmp_path, monkeypatch):
    """install_hook symlinks each dct hook to the repo source (#224) so a fix in
    the repo is live without reinstall (no copy drift — the thing that masked the
    #223 clog-count bug timeline)."""
    dst_dir = tmp_path / "claude-hooks"
    monkeypatch.setattr(setup, "CLAUDE_HOOKS_DIR", dst_dir)

    assert setup.install_hook(config=None) is True

    link = dst_dir / "dct-check-changelog.sh"
    assert link.is_symlink()
    assert link.resolve() == (setup.HOOKS_DIR / "check-changelog.sh").resolve()

    # every installed hook is a symlink, never a copy
    for name in _ALL_HOOKS:
        p = dst_dir / name
        if p.is_symlink() or p.exists():
            assert p.is_symlink(), f"{name} must be a symlink, not a copy"


def test_install_hook_preserves_unproven_copy(tmp_path, monkeypatch, capsys):
    dst_dir = tmp_path / "claude-hooks"
    dst_dir.mkdir(parents=True)
    monkeypatch.setattr(setup, "CLAUDE_HOOKS_DIR", dst_dir)

    stale = dst_dir / "dct-check-changelog.sh"
    stale.write_text("# stale copy from a pre-#224 install\n")
    assert stale.is_file() and not stale.is_symlink()

    setup.install_hook(config=None)

    assert not stale.is_symlink()
    assert stale.read_text() == "# stale copy from a pre-#224 install\n"
    assert str(stale) in capsys.readouterr().out


def test_repair_keeps_retargeted_links(tmp_path, monkeypatch, capsys):
    hooks, skills = tmp_path / "hooks", tmp_path / "skills"
    monkeypatch.setattr(setup, "CLAUDE_HOOKS_DIR", hooks)
    monkeypatch.setattr(setup, "CLAUDE_SKILLS_DIR", skills)
    setup.install_hook()
    setup.install_skills()
    targets = [hooks / "dct-check-changelog.sh", skills / "commit"]
    for entry in targets:
        entry.unlink()
        entry.symlink_to(tmp_path / "custom")
    setup.install_hook()
    setup.install_skills()
    out = capsys.readouterr().out
    for entry in targets:
        assert entry.readlink() == tmp_path / "custom"
        assert str(entry) in out


def test_hook_copy_refreshes_only_if_unchanged(tmp_path, monkeypatch, capsys):
    from pathlib import Path

    source = tmp_path / "source"
    source.mkdir()
    target = tmp_path / "target"
    monkeypatch.setattr(setup, "HOOKS_DIR", source)
    monkeypatch.setattr(setup, "CLAUDE_HOOKS_DIR", target)

    def no_links(*args, **kw):
        raise OSError("no links")

    monkeypatch.setattr(Path, "symlink_to", no_links)
    hook = source / "check-changelog.sh"
    dest = target / "dct-check-changelog.sh"
    hook.write_text("first")
    setup.install_hook()
    hook.write_text("second")
    setup.install_hook()
    assert dest.read_text() == "second"
    dest.write_text("owner edits")
    hook.write_text("third")
    setup.install_hook()
    assert dest.read_text() == "owner edits"
    assert str(dest) in capsys.readouterr().out
