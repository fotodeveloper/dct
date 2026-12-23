"""Drift check for advertised numbers (item #407, scripts/check_numbers.py).

The script is maintainer tooling outside the package, so it is loaded by path.
"""

import importlib.util
import re
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "check_numbers.py"


@pytest.fixture(scope="module")
def checker():
    spec = importlib.util.spec_from_file_location("check_numbers", SCRIPT)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    # @dataclass resolves its module through sys.modules, which a path-loaded
    # module is absent from until registered.
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


DERIVED = {"version": "1.2.1", "tests": "946", "tools": "49", "skills": "13", "hooks": "4"}

STATS_LINE = "Stats: 49 MCP tools · 13 skills · 4 hooks · ~940 tests.\n"

# Every version label llms-full.txt renders: the section heading and the
# client columns of the capability table.
FULL_LABELS = (
    "### dct — Deterministic Context Tracker (v1.2.1, available)\n"
    "| Capability | Claude Code · v1.2.1 | Codex · v1.2.1 | Other MCP clients |\n"
)


@pytest.fixture
def full_page(checker, tmp_path):
    """A llms-full.txt whose every rendered number is correct."""

    def _write(body):
        page = tmp_path / "llms-full.txt"
        page.write_text(body, encoding="utf-8")
        return page, checker.SITE_PATTERNS["public/llms-full.txt"]

    return _write


# --- extraction ---

def test_find_claims_reports_quantity_and_line(checker):
    text = "intro\n\n" + STATS_LINE
    claims = checker.find_claims(text, checker.SITE_COUNTS, Path("llms-full.txt"))

    assert [(c.quantity, c.rendered) for c in claims] == [
        ("hooks", "4"),
        ("skills", "13"),
        ("tools", "49"),
    ]
    assert {c.line for c in claims} == {3}


def test_dcg_naked_tool_count_is_not_read_as_dcts(checker):
    """The site quotes dcg's "17 tools" beside dct's "49 MCP tools"."""
    text = "49 MCP tools, 13 skills, 4 hooks\ndcg: queryable over MCP; 17 tools\n"
    tools = [c.rendered for c in checker.find_claims(text, checker.SITE_COUNTS, Path("x")) if c.quantity == "tools"]

    assert tools == ["49"]


def test_claude_code_labelled_skill_and_hook_counts_still_verify(checker):
    """K-57 renders "13 Claude Code skills · 4 Claude Code hooks" on the site —
    the optional label must not blind the presence assertions."""
    text = "52 MCP tools · 13 Claude Code skills · 4 Claude Code hooks · ~1180 tests\n"
    claims = checker.find_claims(text, checker.SITE_COUNTS, Path("x"))

    assert [(c.quantity, c.rendered) for c in claims] == [
        ("hooks", "4"),
        ("skills", "13"),
        ("tools", "52"),
    ]


# --- exact vs approximate ---

def test_correct_page_produces_no_problems(checker, full_page):
    page, patterns = full_page(FULL_LABELS + STATS_LINE)

    checked, problems = checker.check_file(page, patterns, DERIVED)

    assert problems == []
    assert checked == 7, "3 version labels, tools, skills, hooks, tests"


def test_approximate_test_count_within_tolerance_passes(checker, full_page):
    """The site is deployed once per release; an exact count is stale at once."""
    page, patterns = full_page(FULL_LABELS + STATS_LINE.replace("~940", "~900"))

    _, problems = checker.check_file(page, patterns, DERIVED)

    assert problems == []


def test_approximate_test_count_beyond_tolerance_fails(checker, full_page):
    page, patterns = full_page(FULL_LABELS + STATS_LINE.replace("~940", "~820"))

    _, problems = checker.check_file(page, patterns, DERIVED)

    assert len(problems) == 1
    assert "rendered as 820" in problems[0] and "source says 946" in problems[0]


def test_exact_readme_number_tolerates_nothing(checker, tmp_path):
    """No tilde, no tolerance: an in-repo number is edited with the code."""
    readme = tmp_path / "README.md"
    readme.write_text("Built for Claude Code (skills, hooks, 48 MCP tools).\n", encoding="utf-8")

    _, problems = checker.check_file(readme, checker.README_PATTERNS, DERIVED)

    assert len(problems) == 1
    assert "rendered as 48" in problems[0] and "source says 49" in problems[0]


def test_readme_carries_no_volatile_number(checker):
    """The test count drifts on every commit; keeping it would make CI cry wolf."""
    quantities = {quantity for _, quantity, _ in checker.README_PATTERNS}

    assert "tests" not in quantities


def test_version_drift_is_reported(checker, tmp_path):
    page = tmp_path / "index.html"
    page.write_text(
        '"softwareVersion": "1.1.0",\n<span class="install-version">v1.2.1</span>\n'
        "49 MCP tools 13 skills 4 hooks ~940 tests\n",
        encoding="utf-8",
    )

    _, problems = checker.check_file(page, checker.SITE_PATTERNS["public/index.html"], DERIVED)

    assert len(problems) == 1
    assert "rendered as 1.1.0" in problems[0] and "source says 1.2.1" in problems[0]


# --- the check must never pass by matching nothing ---

def test_missing_tilde_on_the_site_fails(checker, full_page):
    """An exact count published on a rarely-deployed page is a promise we break."""
    page, patterns = full_page(FULL_LABELS + STATS_LINE.replace("~940", "946"))

    _, problems = checker.check_file(page, patterns, DERIVED)

    assert len(problems) == 1
    assert "tests number vanished" in problems[0]


def test_restructured_page_fails_per_missing_number(checker, full_page):
    page, patterns = full_page("<h1>dct</h1>\n")

    checked, problems = checker.check_file(page, patterns, DERIVED)

    assert checked == 0
    assert len(problems) == len(patterns)


def test_missing_file_is_reported(checker, tmp_path):
    checked, problems = checker.check_file(tmp_path / "gone.txt", checker.SITE_COUNTS, DERIVED)

    assert checked == 0
    assert "missing" in problems[0]


# --- --fix rewrites the numbers in place ---

def test_fix_corrects_a_drifted_number(checker, tmp_path):
    page = tmp_path / "llms.txt"
    page.write_text("48 MCP tools, 13 skills, 4 hooks\n", encoding="utf-8")

    rewrites = checker.fix_file(page, checker.SITE_COUNTS, DERIVED)

    assert page.read_text(encoding="utf-8") == "49 MCP tools, 13 skills, 4 hooks\n"
    assert len(rewrites) == 1
    assert "48" in rewrites[0] and "49" in rewrites[0]


def test_fix_touches_nothing_but_the_captured_span(checker, tmp_path):
    page = tmp_path / "llms.txt"
    before = "48 MCP tools, 13 skills, 4 hooks\nunrelated 48 elsewhere · 1948 · dcg: 17 tools\n"
    page.write_text(before, encoding="utf-8")

    checker.fix_file(page, checker.SITE_COUNTS, DERIVED)

    after = page.read_text(encoding="utf-8")
    assert after == before.replace("48 MCP tools", "49 MCP tools", 1)


def test_fix_is_idempotent(checker, tmp_path):
    page = tmp_path / "llms.txt"
    page.write_text("48 MCP tools, 13 skills, 4 hooks\n", encoding="utf-8")

    checker.fix_file(page, checker.SITE_COUNTS, DERIVED)
    settled = page.read_text(encoding="utf-8")
    second = checker.fix_file(page, checker.SITE_COUNTS, DERIVED)

    assert second == []
    assert page.read_text(encoding="utf-8") == settled


def test_fix_refuses_when_a_pattern_matches_nothing(checker, tmp_path):
    page = tmp_path / "llms.txt"
    page.write_text("48 MCP tools, 13 skills\n", encoding="utf-8")

    with pytest.raises(ValueError, match="hooks"):
        checker.fix_file(page, checker.SITE_COUNTS, DERIVED)

    assert page.read_text(encoding="utf-8") == "48 MCP tools, 13 skills\n", "must not write a partial fix"


def test_fix_writes_approximate_targets_with_a_tilde_rounded_down(checker, tmp_path):
    page = tmp_path / "llms-full.txt"
    page.write_text(FULL_LABELS + "49 MCP tools · 13 skills · 4 hooks · ~820 tests\n", encoding="utf-8")

    checker.fix_file(page, checker.SITE_PATTERNS["public/llms-full.txt"], DERIVED)

    assert "~940 tests" in page.read_text(encoding="utf-8"), "946 rounds down to 940, keeps the tilde"


def test_fix_canonicalizes_an_approximation_the_check_tolerates(checker, tmp_path):
    """check() is lenient so CI stays quiet; fix() normalizes to one rendering."""
    page = tmp_path / "llms-full.txt"
    page.write_text(FULL_LABELS + "49 MCP tools · 13 skills · 4 hooks · ~900 tests\n", encoding="utf-8")
    patterns = checker.SITE_PATTERNS["public/llms-full.txt"]

    _, problems = checker.check_file(page, patterns, DERIVED)
    checker.fix_file(page, patterns, DERIVED)

    assert problems == [], "~900 is within tolerance of 946"
    assert "~940 tests" in page.read_text(encoding="utf-8")


@pytest.mark.slow
def test_derived_hook_count_excludes_shared_hook_libs(checker):
    """A sourced *.lib.sh beside the hooks (K-48) is not a hook: the advertised
    hook count must equal the hooks the installer wires, not every *.sh file."""
    repo = SCRIPT.parent.parent
    hooks_dir = repo / "dct" / "hooks"
    wired = [p for p in hooks_dir.glob("*.sh") if not p.name.endswith(".lib.sh")]
    assert any(p.name.endswith(".lib.sh") for p in hooks_dir.glob("*.sh")), (
        "precondition: a shared hook lib exists, otherwise this test proves nothing")
    assert checker.derive(repo)["hooks"] == str(len(wired))


def test_readme_stdio_feature_total_is_checked_with_the_other_tool_claims(checker, tmp_path):
    """The Features claim must not escape the registry-derived numbers gate."""
    readme = tmp_path / 'README.md'
    readme.write_text('49 MCP tools\n- **MCP server** — 48 tools over stdio via the SDK\n')
    count, problems = checker.check_file(readme, checker.README_PATTERNS, DERIVED)
    assert count == 2
    assert len(problems) == 1 and 'rendered as 48' in problems[0]


# --- the release run: every label naming the current version ---

# CURRENT is a version no shipped document quotes.
STALE, CURRENT = "1.9.0", "99.10.0"

# The surfaces a release run covers, with {v} wherever the text names the
# version it currently describes. A version written out is not such a label: a
# minimum requirement or history, which happens to equal the stale version.
RELEASE_FILES = {
    "dct/README.md": "49 MCP tools\n## What's new in 1.9.0\n",
    "dct/docs/integrations.md": (
        "Since **1.6.0** DCT includes both adapters.\n"
        "In 1.9.0, the first successful interactive upgrade offers a choice.\n"
        "For DCT {v}, start with [guided setup](#first-installation).\n"
        "uv tool install 'dctracker[mcp]>=1.9.0'\n"
        "This table describes DCT {v}. Both clients can use the same\n"
    ),
    "site/public/index.html": (
        '"softwareVersion": "{v}",\n'
        '<span class="install-version">v{v}</span>\n'
        "49 MCP tools · 13 Claude Code skills · 4 Claude Code hooks · ~940 tests\n"
    ),
    "site/public/llms.txt": (
        "- dct v{v} — Python 3.11+\n49 MCP tools, 13 Claude Code skills, 4 Claude Code hooks\n"
    ),
    "site/public/llms-full.txt": (
        "### DCT — Deterministic Context Tracker (v{v}, available)\n"
        "49 MCP tools · 13 Claude Code skills · 4 Claude Code hooks · ~940 tests\n"
        "| Capability | Claude Code · v{v} | Codex · v{v} | Other MCP clients |\n"
    ),
}

CURRENT_LABELS = [
    ("dct/docs/integrations.md", "For DCT {v}, start with"),
    ("dct/docs/integrations.md", "This table describes DCT {v}."),
    ("site/public/index.html", '"softwareVersion": "{v}"'),
    ("site/public/index.html", '<span class="install-version">v{v}</span>'),
    ("site/public/llms.txt", "dct v{v} —"),
    ("site/public/llms-full.txt", "(v{v}, available)"),
    ("site/public/llms-full.txt", "| Claude Code · v{v} |"),
    ("site/public/llms-full.txt", "| Codex · v{v} |"),
]


@pytest.fixture
def release(checker, tmp_path, monkeypatch):
    """A dct tree and a site checkout under tmp_path, and the script's own
    main() over them with CURRENT as the version pyproject reports."""
    monkeypatch.setattr(checker, "REPO", tmp_path / "dct")
    monkeypatch.setattr(checker, "derive", lambda repo: {**DERIVED, "version": CURRENT})

    def write(version):
        for name, text in RELEASE_FILES.items():
            path = tmp_path / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text.replace("{v}", version), encoding="utf-8")

    def run(*flags, site=True):
        argv = [str(SCRIPT), *flags, *(["--site", str(tmp_path / "site")] if site else [])]
        monkeypatch.setattr(sys, "argv", argv)
        return checker.main()

    def read():
        return {name: (tmp_path / name).read_text(encoding="utf-8") for name in RELEASE_FILES}

    return SimpleNamespace(root=tmp_path, write=write, run=run, read=read)


def _expected(version):
    return {name: text.replace("{v}", version) for name, text in RELEASE_FILES.items()}


def test_a_release_run_accepts_surfaces_that_all_name_the_current_version(release):
    """Neither the minimum version nor the history is read as a stale label,
    and the period ending a sentence is not part of the version."""
    release.write(CURRENT)

    assert release.run() == 0


def test_setup_guide_version_can_advance_without_advertising_availability(release):
    release.write(STALE)
    pages = [release.root / "site/public" / name for name in ("index.html", "llms-full.txt")]
    for page in pages:
        page.write_text(page.read_text(encoding="utf-8").replace("available", "setup guide"),
                        encoding="utf-8")
    assert release.run("--fix") == 0
    for page in pages:
        assert page.read_text(encoding="utf-8") == RELEASE_FILES[
            f"site/public/{page.name}"
        ].replace("{v}", CURRENT).replace("available", "setup guide")


@pytest.mark.parametrize(("name", "label"), CURRENT_LABELS)
def test_a_release_run_reports_each_label_left_on_the_previous_version(release, capsys, name, label):
    release.write(CURRENT)
    page = release.root / name
    text = page.read_text(encoding="utf-8")
    current = label.replace("{v}", CURRENT)
    assert text.count(current) == 1, "precondition: the label is on the page once"
    page.write_text(text.replace(current, label.replace("{v}", STALE)), encoding="utf-8")

    assert release.run() == 1
    problems = [line for line in capsys.readouterr().err.splitlines() if str(page) in line]
    assert len(problems) == 1
    assert f"rendered as {STALE}" in problems[0] and f"source says {CURRENT}" in problems[0]


@pytest.mark.parametrize(("name", "labels"), [
    ("dct/docs/integrations.md", ["For DCT {v}, start with"]),
    ("dct/docs/integrations.md", ["This table describes DCT {v}."]),
    ("site/public/index.html", ['"softwareVersion": "{v}"']),
    ("site/public/index.html", ['<span class="install-version">v{v}</span>']),
    ("site/public/llms.txt", ["dct v{v} —"]),
    ("site/public/llms-full.txt", ["(v{v}, available)"]),
    ("site/public/llms-full.txt", ["| Claude Code · v{v} | Codex · v{v} |"]),
])
def test_a_release_run_fails_when_a_label_loses_its_version(release, capsys, name, labels):
    """Each label is a presence assertion too: rewording it out of reach must
    not turn the check into one that matches nothing."""
    release.write(CURRENT)
    page = release.root / name
    text = page.read_text(encoding="utf-8")
    for label in labels:
        current = label.replace("{v}", CURRENT)
        assert current in text, "precondition: the label is on the page"
        text = text.replace(current, "reworded")
    page.write_text(text, encoding="utf-8")

    assert release.run() == 1
    assert str(page) in capsys.readouterr().err


def test_fix_moves_every_current_label_and_leaves_minimums_and_history(release):
    release.write(STALE)

    assert release.run("--fix") == 0
    assert release.read() == _expected(CURRENT)


def test_without_site_only_the_readme_is_checked_or_rewritten(release, capsys):
    """CI runs without --site between the docs announcing a release and the
    version sync, so the docs' labels must neither fail it nor be rewritten."""
    release.write(STALE)

    assert release.run(site=False) == 0
    assert release.run("--fix", site=False) == 0
    assert release.read() == _expected(STALE)
    assert "integrations.md" not in "".join(capsys.readouterr())


def test_fix_on_the_shipped_guide_moves_exactly_its_two_current_labels(release):
    """The real docs/integrations.md, whose install command and history quote
    versions beside the labels."""
    release.write(CURRENT)
    guide = release.root / "dct/docs/integrations.md"
    shipped = (SCRIPT.parent.parent / "docs" / "integrations.md").read_text(encoding="utf-8")
    guide.write_text(shipped, encoding="utf-8")

    assert release.run("--fix") == 0

    fixed = guide.read_text(encoding="utf-8")
    changed = [(old, new) for old, new in zip(shipped.splitlines(), fixed.splitlines(), strict=True)
               if old != new]
    assert [new.split(CURRENT)[0] for _, new in changed] == ["For DCT ", "This table describes DCT "]
    for old, new in changed:
        assert new == re.sub(r"(?<=DCT )\d+(\.\d+)*", CURRENT, old), "only the version moves"


def test_release_target_before_stamp_preserves_history_and_minimums(release):
    release.write(STALE)
    target = "100.0.0"
    assert release.run("--release-version", target) == 1
    assert release.read() == _expected(STALE)
    assert release.run("--release-version", target, "--fix") == 0
    assert release.read() == _expected(target)
    assert release.run("--release-version", target) == 0
    assert release.run() == 1


@pytest.mark.parametrize("version", ["", "1.9.0-dev", "1.0.0/extra"])
def test_invalid_release_target_cannot_edit_the_site(release, version):
    release.write(STALE)
    with pytest.raises(SystemExit) as exc:
        release.run("--release-version", version, "--fix")
    assert exc.value.code == 2
    assert release.read() == _expected(STALE)
