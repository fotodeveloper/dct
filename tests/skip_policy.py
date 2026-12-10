"""Expected skips per test lane, enforced under CI.

A skip is how a test says "not in this environment". Unwatched, the same
mechanism lets a test stop running in EVERY environment: a runner image loses
node or git, a condition goes stale, and the run stays green. Under CI
(GitHub Actions sets CI=true) a skip that no entry below expects fails the
run; locally a skip stays a skip.

An entry expected on one lane is covered by the other lane. An entry expected
on every lane must name, in `gap`, where the test still runs.
"""

from __future__ import annotations

import os
import sys
from collections.abc import Callable, Iterable
from dataclasses import dataclass

from pytest import ExitCode

LANES = ("sqlite", "pg")


def _always() -> bool:
    return True


@dataclass(frozen=True)
class ExpectedSkip:
    file: str
    reason: str
    lanes: tuple[str, ...]
    when: Callable[[], bool] = _always
    gap: str = ""


def _not_macos() -> bool:
    return sys.platform != "darwin"


def _no_bundled_setuptools() -> bool:
    return sys.version_info >= (3, 12)


def _root() -> bool:
    return hasattr(os, "geteuid") and os.geteuid() == 0


def _not_the_floor_lane() -> bool:
    return not os.environ.get("DCT_EXPECT_SQLITE")


MACOS_ONLY = "macOS developer machines only; CI has no macOS lane (owner decision 2026-12-10)"

EXPECTED_SKIPS: tuple[ExpectedSkip, ...] = (
    # PostgreSQL-only guarantees: they run on the PostgreSQL lane.
    ExpectedSkip("test_triage_schema.py", "the NOT NULL heal is PostgreSQL-only", ("sqlite",)),
    ExpectedSkip("test_triage_schema.py", "row-level lock modes exist on PostgreSQL only",
                 ("sqlite",)),
    ExpectedSkip("test_triage_ledger.py", "SQLite reserves the whole database", ("sqlite",)),
    ExpectedSkip("test_changelog_integrity.py", "excludes every other writer", ("sqlite",)),
    ExpectedSkip("test_pg_lane.py", "sentinel for the PostgreSQL lane only", ("sqlite",)),
    ExpectedSkip("test_context_readonly.py", "requires the guarded PostgreSQL test lane",
                 ("sqlite",)),
    ExpectedSkip("test_session_concurrency.py", "PostgreSQL session advisory lock cleanup",
                 ("sqlite",)),
    ExpectedSkip("test_session_concurrency.py",
                 "PostgreSQL repeatable-read serialization conflict", ("sqlite",)),
    ExpectedSkip("test_migration_guarantees.py", "PostgreSQL-only guarantee", ("sqlite",)),
    ExpectedSkip("test_readonly_engine.py", "PostgreSQL read-only transaction mode",
                 ("sqlite",)),
    ExpectedSkip("test_release_conflict.py", "a genuine 40001 needs PostgreSQL", ("sqlite",)),
    # SQLite-only behaviour: it runs on the SQLite lanes.
    ExpectedSkip("test_adversarial.py", "PG lane:", ("pg",)),
    ExpectedSkip("test_cli_workflows.py", "PG lane:", ("pg",)),
    ExpectedSkip("test_migration_guarantees.py",
                 "PostgreSQL creates a table and its indexes in ONE transaction", ("pg",)),
    ExpectedSkip("test_release_ledger_round3.py", "PostgreSQL enforces VARCHAR(50)", ("pg",)),
    ExpectedSkip("test_release_reconstruct.py", "PostgreSQL enforces VARCHAR(50)", ("pg",)),
    ExpectedSkip("test_short_title_migration.py", "SQLite race path", ("pg",)),
    ExpectedSkip("test_triage_migration.py", "V170_TRIAGE_DDL is the schema v1.7.0", ("pg",)),
    # Environment of one lane: the test runs on the lanes where `when` is false.
    ExpectedSkip("test_skill_render.py", "An existing setuptools build runtime is required",
                 ("sqlite",), when=_no_bundled_setuptools),
    ExpectedSkip("test_gitinfo_strict.py", "POSIX permissions, non-root only",
                 ("sqlite",), when=_root),
    ExpectedSkip("test_reference_install.py", "POSIX permissions, non-root only",
                 ("sqlite",), when=_root),
    ExpectedSkip("test_sqlite_floor.py", "sentinel for the SQLite floor lane only",
                 LANES, when=_not_the_floor_lane, gap="the tests-sqlite-floor CI job"),
    # Platform: no CI lane runs these.
    ExpectedSkip("test_home_isolation.py", "the xcrun git shim exists only on macOS",
                 LANES, when=_not_macos, gap=MACOS_ONLY),
    ExpectedSkip("test_release_changelog_file_round4.py",
                 "needs a case-insensitive file system",
                 LANES, when=_not_macos, gap=MACOS_ONLY),
)


def unexpected_skips(
    skips: Iterable[tuple[str, str]],
    lane: str,
    expected: Iterable[ExpectedSkip] = EXPECTED_SKIPS,
) -> list[tuple[str, str]]:
    """The (nodeid, reason) pairs of `skips` that no entry expects on `lane`."""
    active = [e for e in expected if lane in e.lanes and e.when()]

    def is_expected(nodeid: str, reason: str) -> bool:
        file = nodeid.split("::", 1)[0].replace("\\", "/").rsplit("/", 1)[-1]
        return any(e.file == file and e.reason in reason for e in active)

    return [(nodeid, reason) for nodeid, reason in skips if not is_expected(nodeid, reason)]


def _skip_reason(report) -> str:
    longrepr = report.longrepr
    text = longrepr[2] if isinstance(longrepr, tuple) and len(longrepr) == 3 else str(longrepr)
    return text.removeprefix("Skipped: ")


class SkipPolicy:
    """Collects every skip of the session and fails it on an unexpected one."""

    def __init__(self, lane: str, expected: Iterable[ExpectedSkip]):
        self.lane = lane
        self.expected = tuple(expected)
        self.skips: list[tuple[str, str]] = []

    def _record(self, report) -> None:
        if report.skipped and not hasattr(report, "wasxfail"):
            self.skips.append((report.nodeid, _skip_reason(report)))

    def pytest_runtest_logreport(self, report) -> None:
        self._record(report)

    def pytest_collectreport(self, report) -> None:
        self._record(report)

    def unexpected(self) -> list[tuple[str, str]]:
        return unexpected_skips(self.skips, self.lane, self.expected)

    def pytest_sessionfinish(self, session) -> None:
        if session.exitstatus in (ExitCode.OK, ExitCode.NO_TESTS_COLLECTED) and self.unexpected():
            session.exitstatus = ExitCode.TESTS_FAILED

    def pytest_terminal_summary(self, terminalreporter) -> None:
        unexpected = self.unexpected()
        if not unexpected:
            return
        terminalreporter.section("skips outside the expected-skip list", sep="=", red=True)
        for nodeid, reason in unexpected:
            terminalreporter.line(f"UNEXPECTED SKIP {nodeid}: {reason}")
        terminalreporter.line(
            f"{len(unexpected)} skip(s) on the {self.lane} lane that tests/skip_policy.py "
            "does not expect. Under CI a skipped test must be listed there with the lane "
            "it still runs on; a missing tool is a broken runner, not a skip.")


def install(config, *, lane: str, expected: Iterable[ExpectedSkip] = EXPECTED_SKIPS) -> None:
    """Arm the policy for this session: under CI only, on the xdist controller
    only (workers forward their reports to it). `workerinput` marks a worker;
    the PYTEST_XDIST_WORKER variable would also mark every pytest a worker's
    test starts as a child process."""
    if not os.environ.get("CI") or hasattr(config, "workerinput"):
        return
    config.pluginmanager.register(SkipPolicy(lane, expected), "dct-skip-policy")
