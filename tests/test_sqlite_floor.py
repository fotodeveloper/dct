"""The SQLite minimum: dct refuses an older library with a readable message
instead of failing later on the first statement that library cannot parse."""

import os
import sqlite3

import pytest

from dct import cli, db

TOO_OLD = (3, 34, 1)


@pytest.mark.parametrize("version", [(3, 34, 1), (3, 34, 99), (3, 7, 17), (2, 8, 17)])
def test_a_sqlite_below_the_minimum_is_refused_naming_both_versions(version):
    with pytest.raises(db.UnsupportedSQLite) as refusal:
        db.require_supported_sqlite(version)
    message = str(refusal.value)
    assert ".".join(map(str, version)) in message
    assert ".".join(map(str, db.MIN_SQLITE_VERSION)) in message


@pytest.mark.parametrize("version", [db.MIN_SQLITE_VERSION, (3, 35, 1), (3, 40, 1), (4, 0, 0)])
def test_the_minimum_and_everything_newer_is_accepted(version):
    db.require_supported_sqlite(version)


def test_the_minimum_is_the_release_that_brought_returning_and_drop_column():
    assert db.MIN_SQLITE_VERSION == (3, 35, 0)


def test_the_sqlite_this_python_links_is_supported():
    db.require_supported_sqlite()


def test_a_sqlite_engine_is_refused_on_an_old_library(monkeypatch, tmp_path):
    monkeypatch.setattr(sqlite3, "sqlite_version_info", TOO_OLD)
    with pytest.raises(db.UnsupportedSQLite):
        db.get_engine("sqlite://")
    with pytest.raises(db.UnsupportedSQLite):
        db.get_engine(f"sqlite:///{tmp_path / 'dct.db'}")
    assert not (tmp_path / "dct.db").exists()


def test_a_read_only_sqlite_engine_is_refused_on_an_old_library(monkeypatch, tmp_path):
    database = tmp_path / "dct.db"
    engine = db.get_engine(f"sqlite:///{database}")
    db.create_tables(engine)
    engine.dispose()
    monkeypatch.setattr(sqlite3, "sqlite_version_info", TOO_OLD)
    with pytest.raises(db.UnsupportedSQLite):
        db.get_readonly_engine(f"sqlite:///{database}")


def test_a_postgresql_engine_does_not_depend_on_the_linked_sqlite(monkeypatch):
    pytest.importorskip("psycopg")
    monkeypatch.setattr(sqlite3, "sqlite_version_info", TOO_OLD)
    db.get_engine("postgresql+psycopg://u:p@localhost:5432/dct_ci").dispose()


def test_the_cli_reports_an_old_sqlite_in_one_line_and_exits_1(monkeypatch, capsys):
    monkeypatch.setattr(sqlite3, "sqlite_version_info", TOO_OLD)
    with pytest.raises(SystemExit) as stop:
        cli.bootstrap_engine(create=True)
    assert stop.value.code == 1
    err = capsys.readouterr().err
    assert "3.34.1" in err and "Traceback" not in err


def test_a_read_only_cli_command_reports_an_old_sqlite_the_same_way(monkeypatch, capsys):
    cli.bootstrap_engine(create=True).dispose()
    monkeypatch.setattr(sqlite3, "sqlite_version_info", TOO_OLD)
    with pytest.raises(SystemExit) as stop:
        cli._get_readonly_engine()
    assert stop.value.code == 1
    assert "3.34.1" in capsys.readouterr().err


@pytest.mark.skipif(
    not os.environ.get("DCT_EXPECT_SQLITE"),
    reason="sentinel for the SQLite floor lane only; set DCT_EXPECT_SQLITE=<major.minor> to arm it",
)
def test_the_floor_lane_really_runs_on_the_old_sqlite():
    """A floor lane whose image moved to a newer SQLite is a second ordinary
    lane; this fails instead of letting it stay green."""
    expected = os.environ["DCT_EXPECT_SQLITE"]
    assert sqlite3.sqlite_version.startswith(expected + "."), sqlite3.sqlite_version
