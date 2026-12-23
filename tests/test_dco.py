import subprocess
from pathlib import Path

import pytest
from conftest import git, make_git_repo, require_tools

CHECK = Path(__file__).resolve().parents[1] / "scripts" / "check_dco.sh"


def check(repo, base, head):
    return subprocess.run(
        ["bash", str(CHECK), base, head], cwd=repo, text=True, capture_output=True, check=False,
    )


@pytest.mark.slow
def test_dco_checks_the_whole_pr_excluding_base_and_synthetic_merge(tmp_path):
    require_tools("git", "bash")
    repo = make_git_repo(tmp_path / "repo")
    git(repo, "switch", "-c", "topic")
    git(repo, "commit", "--allow-empty", "-s", "-m", "signed")
    git(repo, "commit", "--allow-empty", "-m", "unsigned")
    unsigned = git(repo, "rev-parse", "HEAD")
    git(repo, "commit", "--allow-empty", "-m", "wrong signer", "-m", "Signed-off-by: Other <t@t>")
    wrong = git(repo, "rev-parse", "HEAD")
    git(repo, "commit", "--allow-empty", "-m", "wrong address", "-m",
        "Signed-off-by: t <other@example.com>")
    wrong_address = git(repo, "rev-parse", "HEAD")
    git(repo, "commit", "--allow-empty", "-m", "body", "-m", "Signed-off-by: t <t@t>",
        "-m", "This is not a trailer.")
    body = git(repo, "rev-parse", "HEAD")
    git(repo, "commit", "--allow-empty", "-s", "-m", "signed tip")
    git(repo, "switch", "main")
    git(repo, "commit", "--allow-empty", "-m", "base advanced")
    base = git(repo, "rev-parse", "HEAD")
    git(repo, "merge", "--no-ff", "topic", "-m", "synthetic merge")
    result = check(repo, base, "topic")
    assert result.returncode == 1
    assert set(result.stdout.splitlines()) == {
        f"Missing author DCO sign-off in {sha}" for sha in (unsigned, wrong, wrong_address, body)
    }
    assert check(repo, body, "topic").returncode == 0
    assert check(repo, "missing-base", "topic").returncode != 0
