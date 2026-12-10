"""The skip policy: under CI a test skipped outside the lane's expected list
fails the run, so a test can never stop running everywhere without a signal."""

import os
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest
import skip_policy
from skip_policy import EXPECTED_SKIPS, ExpectedSkip, unexpected_skips

TESTS_DIR = Path(__file__).resolve().parent

pytestmark = pytest.mark.slow

KNOWN = (
    ExpectedSkip("test_a.py", "needs PostgreSQL", lanes=("sqlite",)),
    ExpectedSkip("test_a.py", "root only", lanes=("sqlite", "pg"), when=lambda: False,
                 gap="never"),
)


class TestUnexpectedSkips:
    def test_a_listed_skip_of_this_lane_is_expected(self):
        assert unexpected_skips([("tests/test_a.py::t", "needs PostgreSQL here")],
                                "sqlite", KNOWN) == []

    def test_the_same_skip_on_another_lane_is_unexpected(self):
        skips = [("tests/test_a.py::t", "needs PostgreSQL here")]
        assert unexpected_skips(skips, "pg", KNOWN) == skips

    def test_a_listed_reason_in_another_file_is_unexpected(self):
        skips = [("tests/test_b.py::t", "needs PostgreSQL here")]
        assert unexpected_skips(skips, "sqlite", KNOWN) == skips

    def test_a_file_name_that_only_ends_alike_is_another_file(self):
        skips = [("tests/other_test_a.py::t", "needs PostgreSQL here")]
        assert unexpected_skips(skips, "sqlite", KNOWN) == skips

    def test_an_entry_whose_condition_does_not_hold_expects_nothing(self):
        skips = [("tests/test_a.py::t", "root only")]
        assert unexpected_skips(skips, "sqlite", KNOWN) == skips

    def test_an_unlisted_reason_is_unexpected(self):
        skips = [("tests/test_a.py::t", "git not installed")]
        assert unexpected_skips(skips, "sqlite", KNOWN) == skips

    def test_no_skips_no_findings(self):
        assert unexpected_skips([], "sqlite", KNOWN) == []


class TestTheShippedList:
    def test_a_skip_expected_on_every_lane_names_where_the_test_still_runs(self):
        """Lane-specific entries are covered by the other lane; an entry that
        holds on both must say where the test runs, or it runs nowhere."""
        everywhere = [e for e in EXPECTED_SKIPS
                      if set(e.lanes) == set(skip_policy.LANES) and not e.gap]
        assert everywhere == []

    def test_every_entry_names_a_known_lane(self):
        assert all(set(e.lanes) <= set(skip_policy.LANES) and e.lanes
                   for e in EXPECTED_SKIPS)

    def test_every_entry_points_at_an_existing_test_file(self):
        missing = [e.file for e in EXPECTED_SKIPS if not (TESTS_DIR / e.file).is_file()]
        assert missing == []

    def test_every_reason_fragment_still_occurs_in_its_file(self):
        """A reworded or removed skip must take its entry with it. PG_LANE_SKIPS
        reasons live in conftest.py, which adds the 'PG lane:' prefix."""
        conftest = (TESTS_DIR / "conftest.py").read_text(encoding="utf-8")
        stale = [
            (e.file, e.reason) for e in EXPECTED_SKIPS
            if e.reason not in (TESTS_DIR / e.file).read_text(encoding="utf-8")
            and not (e.reason.startswith("PG lane:") and e.file.removesuffix(".py") in conftest)
        ]
        assert stale == []


CONFTEST = """
import sys
sys.path.insert(0, {tests_dir!r})
import skip_policy
from skip_policy import ExpectedSkip

def pytest_configure(config):
    skip_policy.install(config, lane="sqlite", expected=(
        ExpectedSkip("test_sample.py", "known reason", lanes=("sqlite",)),
    ))
"""


def run_pytest(tmp_path, body, *, ci, extra=()):
    (tmp_path / "conftest.py").write_text(
        CONFTEST.format(tests_dir=str(TESTS_DIR)), encoding="utf-8")
    (tmp_path / "test_sample.py").write_text(textwrap.dedent(body), encoding="utf-8")
    env = {k: v for k, v in os.environ.items() if k not in ("CI", "PYTEST_ADDOPTS")}
    if ci:
        env["CI"] = "true"
    return subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider",
         "--rootdir", str(tmp_path), "-c", os.devnull, *extra, str(tmp_path)],
        capture_output=True, text=True, env=env, cwd=tmp_path, timeout=120, check=False)


MODES = pytest.mark.parametrize("extra", [(), ("-n", "2")], ids=["serial", "xdist"])

UNKNOWN_SKIP = """
    import pytest
    def test_passes(): pass
    def test_skipped(): pytest.skip("mystery tool missing")
"""


@MODES
def test_an_unlisted_skip_fails_the_run_under_ci_and_is_named(tmp_path, extra):
    run = run_pytest(tmp_path, UNKNOWN_SKIP, ci=True, extra=extra)
    assert run.returncode == 1, run.stdout + run.stderr
    assert "test_sample.py::test_skipped" in run.stdout
    assert "mystery tool missing" in run.stdout
    assert "expected-skip list" in run.stdout


@MODES
def test_a_listed_skip_keeps_the_run_green_under_ci(tmp_path, extra):
    run = run_pytest(tmp_path, """
        import pytest
        def test_passes(): pass
        def test_skipped(): pytest.skip("known reason: PostgreSQL only")
    """, ci=True, extra=extra)
    assert run.returncode == 0, run.stdout + run.stderr


def test_outside_ci_an_unlisted_skip_stays_a_skip(tmp_path):
    run = run_pytest(tmp_path, UNKNOWN_SKIP, ci=False)
    assert run.returncode == 0, run.stdout + run.stderr


@MODES
def test_a_skipif_marker_counts_like_a_runtime_skip(tmp_path, extra):
    run = run_pytest(tmp_path, """
        import pytest
        @pytest.mark.skipif(True, reason="git not installed")
        def test_marked(): pass
    """, ci=True, extra=extra)
    assert run.returncode == 1, run.stdout + run.stderr
    assert "git not installed" in run.stdout


@MODES
def test_a_module_skipped_at_import_counts(tmp_path, extra):
    run = run_pytest(tmp_path, """
        import pytest
        pytest.importorskip("no_such_module_for_the_skip_policy")
        def test_never_collected(): pass
    """, ci=True, extra=extra)
    assert run.returncode == 1, run.stdout + run.stderr
    assert "test_sample.py" in run.stdout


def test_an_expected_failure_is_not_a_skip(tmp_path):
    run = run_pytest(tmp_path, """
        import pytest
        @pytest.mark.xfail(reason="known defect")
        def test_xfail(): assert False
    """, ci=True)
    assert run.returncode == 0, run.stdout + run.stderr


def test_a_failing_test_still_fails_the_run_with_only_listed_skips(tmp_path):
    run = run_pytest(tmp_path, """
        import pytest
        def test_fails(): assert False
        def test_skipped(): pytest.skip("known reason")
    """, ci=True)
    assert run.returncode == 1, run.stdout + run.stderr
    assert "expected-skip list" not in run.stdout
