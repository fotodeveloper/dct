import json
import os
import sqlite3
import stat
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, date, datetime, timedelta

import pytest

from dct import install_collector, install_stats


@pytest.fixture
def setup(monkeypatch):
    today = [date(2026, 11, 16)]
    sent = []
    monkeypatch.setattr(install_stats, "_utcnow", lambda: datetime.combine(today[0], datetime.min.time(), UTC))
    monkeypatch.setattr(install_stats, "_launch_sender", lambda: None)
    monkeypatch.setattr(install_collector, "post", lambda url, body: sent.append((url, body)) or (204, None))
    return today, sent


URL = "https://collect.example/attempts"


def weekly():
    return [r for r in install_stats.rows() if "report" in r]


def test_concurrent_clients_distinct_days_and_cohort_rotation(setup):
    today, _ = setup
    install_stats.begin(["claude", "codex"], URL)
    with ThreadPoolExecutor(6) as pool:
        list(pool.map(install_stats.activity, ["cli", "claude", "codex"] * 8))
    first, = weekly()
    assert first == {"report": first["report"], "week": "2026-11-16", "cohort": "first",
                     "claude_days": 1, "codex_days": 1}
    today[0] += timedelta(days=2)
    install_stats.activity("codex")
    today[0] += timedelta(days=5)
    install_stats.activity("cli")
    first, second = weekly()
    assert first["codex_days"] == 2
    assert second["report"] != first["report"]
    assert (second["cohort"], second["claude_days"], second["codex_days"]) == ("consecutive", 0, 0)
    today[0] += timedelta(weeks=9)
    install_stats.activity("cli")
    last, = weekly()
    assert last["cohort"] == "returning"
    assert set(last) == {"report", "week", "cohort", "claude_days", "codex_days"}


def test_legacy_consent_never_authorizes_new_transmission(setup):
    _, sent = setup
    path = install_stats._path()
    path.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(path) as db:
        db.executescript("""
            CREATE TABLE attempts(attempt TEXT, client TEXT, stage INTEGER, active INTEGER);
            INSERT INTO attempts VALUES ('old','codex',1,1);
            CREATE TABLE sharing(attempt TEXT, endpoint TEXT, sent_stage INTEGER);
            INSERT INTO sharing VALUES ('old','https://old.example/attempts',0);
        """)
    install_stats.activity("codex")
    assert not install_stats.enabled()
    assert install_stats.current("codex") is None
    assert install_stats.sync()
    assert install_stats.rows() == []
    assert sent == []


def test_revocation_endpoint_change_and_reenable(setup):
    today, sent = setup
    install_stats.begin(["codex"], URL)
    install_stats.activity("cli")
    old_tokens = {r.get("attempt") or r.get("report") for r in install_stats.rows()}
    old_attempt = install_stats.current("codex")
    install_stats.disable()
    install_stats.activity("cli")
    install_stats.reached(old_attempt, 3)
    assert not install_stats.enabled()
    assert install_stats.rows() == []
    other = "https://other.example/attempts"
    install_stats.begin(["codex"], other)
    install_stats.activity("cli")
    new = install_stats.rows()
    new_tokens = {r.get("attempt") or r.get("report") for r in new}
    assert len(new_tokens) == len(old_tokens) == 2 and old_tokens.isdisjoint(new_tokens)
    assert weekly()[0]["cohort"] == "first"
    today[0] += timedelta(days=7)
    assert install_stats.sync().delivered == 2
    assert sent == [(other, row) for row in new]


def test_expired_queue_rejected_at_exact_30_day_boundary(setup, monkeypatch):
    today, _ = setup
    monkeypatch.setattr(install_collector, "post", lambda *args: (503, None))
    install_stats.begin(["codex"], URL)
    install_stats.activity("cli")
    pending = install_stats.rows()
    today[0] += timedelta(days=29)
    assert not install_stats.sync()
    today[0] += timedelta(days=1)
    assert install_stats.rows() == []
    assert install_stats.sync()
    for body in pending:
        with pytest.raises(ValueError):
            install_stats.validate(body)


@pytest.mark.parametrize("client", ["claude", "codex"])
def test_friday_installation_can_finish_on_monday_without_moving_the_install_week(setup, client):
    today, sent = setup
    today[0] = date(2026, 12, 18)
    install_stats.begin([client], URL)
    attempt = install_stats.current(client)
    assert attempt
    install_stats.reached(attempt, 2)
    assert install_stats.sync().delivered == 1
    today[0] = date(2026, 12, 21)
    install_stats.activity(client)
    assert install_stats.current(client) == attempt
    install_stats.reached(attempt, 3)
    assert install_stats.sync().delivered == 2
    assert [row for _, row in sent if "attempt" in row] == [
        {"attempt": attempt, "week": "2026-12-14", "client": client, "stage": stage} for stage in (2, 3)
    ]
    report, = weekly()
    assert report["week"] == "2026-12-21" and report["report"] != attempt
    assert report[client + "_days"] == 1 and report["cohort"] == "first"


@pytest.mark.parametrize("elapsed, highest", [(604799, 3), (604800, 2), (604801, 2)])
def test_installation_deadline_also_applies_to_cached_attempts(setup, monkeypatch, elapsed, highest):
    _, sent = setup
    start = datetime(2026, 12, 20, 23, 59, 59, 123456, tzinfo=UTC)
    now = [start]
    monkeypatch.setattr(install_stats, "_utcnow", lambda: now[0])
    install_stats.begin(["codex"], URL)
    attempt = install_stats.current("codex")
    assert attempt
    now[0] = start + timedelta(seconds=1)
    install_stats.reached(attempt, 2)
    now[0] = start + timedelta(seconds=elapsed)
    assert install_stats.current("codex") == (attempt if highest == 3 else None)
    install_stats.reached(attempt, 3)
    now[0] = start + timedelta(days=9)
    assert install_stats.sync().delivered == 1
    assert sent == [(URL, {"attempt": attempt, "week": "2026-12-14", "client": "codex", "stage": highest})]
    assert install_stats.current("codex") is None


def test_new_setup_does_not_extend_another_client_or_revive_a_replaced_attempt(setup):
    today, _ = setup
    today[0] = date(2026, 12, 31)
    install_stats.begin(["claude", "codex"], URL)
    first, other = (install_stats.current(client) for client in ("codex", "claude"))
    assert first and other and first != other
    today[0] += timedelta(days=5)
    install_stats.begin(["codex"], URL)
    replacement = install_stats.current("codex")
    assert replacement and replacement != first
    assert install_stats.current("claude") == other
    install_stats.reached(first, 3)
    today[0] += timedelta(days=2)
    assert install_stats.current("claude") is None
    install_stats.reached(other, 3)
    install_stats.reached(replacement, 3)
    assert {r["attempt"]: r["stage"] for r in install_stats.rows()} == {first: 1, other: 1, replacement: 3}


def test_v8_attempt_keeps_original_monday_cutoff_and_can_still_send(setup):
    today, sent = setup
    today[0] = date(2026, 12, 18)
    install_stats.begin(["codex"], URL)
    attempt = install_stats.current("codex")
    install_stats.reached(attempt, 2)
    with sqlite3.connect(install_stats._path()) as db:
        db.executescript("""
            ALTER TABLE snapshots DROP COLUMN milestone_until;
            PRAGMA user_version=8;
        """)
    today[0] += timedelta(days=2)
    for _ in range(3):
        assert install_stats.current("codex") == attempt
    today[0] += timedelta(days=1)
    assert install_stats.current("codex") is None
    install_stats.reached(attempt, 3)
    assert install_stats.sync().delivered == 1
    assert sent == [(URL, {"attempt": attempt, "client": "codex", "week": "2026-12-14", "stage": 2})]


def test_cross_week_first_task_from_an_open_mcp_session(setup, monkeypatch):
    import asyncio
    from types import SimpleNamespace

    from dct.integrations.install_measurement import installation_middleware

    today, sent = setup
    today[0] = date(2026, 12, 18)
    monkeypatch.setenv("DCT_ACTOR_CLIENT", "codex")
    install_stats.begin(["codex"], URL)
    attempt = install_stats.current("codex")

    async def exercise():
        async def handler(ctx):
            return {"content": [{"text": '{"id":1}'}]}

        measure = installation_middleware()
        await measure(SimpleNamespace(method="initialize", params={}), handler)
        assert install_stats.sync().delivered == 1
        today[0] += timedelta(days=3)
        await measure(SimpleNamespace(method="tools/call", params={"name": "create_item"}), handler)

    asyncio.run(exercise())
    assert install_stats.sync().delivered == 2
    stages = [row for _, row in sent if row.get("attempt") == attempt]
    assert [row["stage"] for row in stages] == [2, 3]
    assert {row["week"] for row in stages} == {"2026-12-14"}
    assert weekly()[0]["week"] == "2026-12-21"


def test_freeze_and_status_specific_retries(setup, monkeypatch):
    today, sent = setup
    clock = [1000]
    monkeypatch.setattr(install_stats, "_now", lambda: clock[0])
    install_stats.begin(["claude"], URL)
    attempt = install_stats.current("claude")
    install_stats.reached(attempt, 2)
    install_stats.activity("claude")
    today[0] += timedelta(days=6)
    install_stats.activity("claude")
    assert sent == []
    today[0] += timedelta(days=1)
    install_stats.reached(attempt, 3)
    assert install_stats.current("claude") is None
    receipts = [(429, 420), (409, None), (204, None)]

    def post(url, body):
        sent.append(body)
        return receipts.pop(0)

    monkeypatch.setattr(install_collector, "post", post)
    assert not install_stats.sync()
    assert [r.get("stage", r.get("claude_days")) for r in sent] == [2, 2]
    clock[0] += 419
    assert not install_stats.sync()
    assert len(sent) == 2
    clock[0] += 1
    install_stats.sync()
    assert sent[0] == sent[-1] and len(sent) == 3
    assert not install_stats.sync() and len(sent) == 3


def test_offline_merge_counts_valid_expired_rows_without_revival(setup, tmp_path):
    today, _ = setup
    install_stats.begin(["codex"], URL)
    install_stats.activity("cli")
    old = install_stats.rows()
    today[0] += timedelta(weeks=5)
    install_stats.activity("cli")
    fresh = install_stats.rows()
    filename = tmp_path / "report.json"
    for records, expected in ((old, []), (old + fresh + fresh, fresh)):
        filename.write_text(json.dumps(records))
        assert install_stats.merge_with_summary([filename]) == (expected, len(old))
    filename.write_text(json.dumps([{**old[0], "client": "invalid"}]))
    with pytest.raises(ValueError):
        install_stats.merge_with_summary([filename])


def test_durable_refusal_and_migration_notice(setup):
    assert install_stats.consent_status() == "unknown"
    assert not install_stats._path().exists()
    assert install_stats.claim_migration_notice()
    assert not install_stats.claim_migration_notice()
    install_stats.disable()
    assert install_stats.consent_status() == "declined"
    install_stats.begin([], URL)
    assert install_stats.enabled() and install_stats.rows() == []
    assert install_stats.consent_status() == "enabled"
    install_stats.activity("cli")
    install_stats.disable()
    assert install_stats.consent_status() == "declined"
    assert install_stats.rows() == []
    assert not install_stats.claim_migration_notice()


@pytest.mark.skipif(os.name != "posix", reason="POSIX directory ownership")
def test_group_writable_ancestor_refused_before_creating_subdirectory(setup, tmp_path, monkeypatch):
    shared = tmp_path / "shared"
    original = os.umask(0)
    try:
        shared.mkdir(mode=0o770)
    finally:
        os.umask(original)
    target = shared / "private" / "nested"
    monkeypatch.setenv("DCT_STATS_DIR", str(target))
    with pytest.raises(PermissionError):
        install_stats.begin(["claude"], URL)
    assert not (shared / "private").exists()
    with pytest.raises(PermissionError):
        install_stats.disable()
    assert stat.S_IMODE(shared.stat().st_mode) == 0o770


@pytest.mark.skipif(os.name != "posix", reason="POSIX file permissions")
def test_state_permissions_new_and_preexisting(setup, tmp_path, monkeypatch):
    shared = tmp_path / "existing"
    shared.mkdir(mode=0o755)
    shared_mode = stat.S_IMODE(shared.stat().st_mode)
    path = shared / "new" / "private" / "installation-stats.sqlite3"
    monkeypatch.setattr(install_stats, "_path", lambda: path)
    previous_mask = os.umask(0o022)
    try:
        install_stats.begin(["codex"], URL)
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
        assert stat.S_IMODE(path.parent.stat().st_mode) == 0o700
        assert stat.S_IMODE(path.parent.parent.stat().st_mode) == 0o700
        assert stat.S_IMODE(shared.stat().st_mode) == shared_mode
        legacy = shared / "old.sqlite3"
        with os.fdopen(os.open(legacy, os.O_CREAT | os.O_EXCL | os.O_RDWR, 0o644), "wb"):
            pass
        monkeypatch.setattr(install_stats, "_path", lambda: legacy)
        install_stats.begin(["claude"], URL)
        assert stat.S_IMODE(legacy.stat().st_mode) == 0o600
        assert stat.S_IMODE(shared.stat().st_mode) == shared_mode
    finally:
        os.umask(previous_mask)


@pytest.mark.skipif(os.name != "posix", reason="POSIX file permissions")
@pytest.mark.parametrize("link", ["symlink", "hardlink"])
def test_state_refuses_linked_legacy_files(setup, tmp_path, monkeypatch, link):
    other = tmp_path / "other"
    other.write_bytes(b"owner data")
    mode = stat.S_IMODE(other.stat().st_mode)
    path = tmp_path / "installation-stats.sqlite3"
    if link == "symlink":
        path.symlink_to(other)
    else:
        os.link(other, path)
    monkeypatch.setattr(install_stats, "_path", lambda: path)
    with pytest.raises(OSError):
        install_stats.begin(["codex"], URL)
    assert other.read_bytes() == b"owner data"
    assert stat.S_IMODE(other.stat().st_mode) == mode


def test_unknown_schema_is_preserved_when_declining(setup):
    path = install_stats._path()
    path.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(path) as db:
        db.execute("CREATE TABLE attempts(owner_setting TEXT)")
        db.execute("INSERT INTO attempts VALUES('keep')")
    for action in (install_stats.consent_status, install_stats.disable):
        with pytest.raises(sqlite3.DatabaseError, match="Unknown"):
            action()
    with sqlite3.connect(path) as db:
        assert db.execute("SELECT * FROM attempts").fetchall() == [("keep",)]
        assert db.execute("PRAGMA user_version").fetchone()[0] == 0


@pytest.mark.parametrize("prior,expected", [(False, "unknown"), (True, "renewal")])
def test_v2_consent_migration_preserves_evidence_only(prior, expected, setup):
    today, sent = setup
    path = install_stats._path()
    path.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(path) as db:
        db.executescript("""
            CREATE TABLE consent(singleton INTEGER PRIMARY KEY, endpoint TEXT NOT NULL, last_week TEXT);
            CREATE TABLE snapshots(id TEXT PRIMARY KEY, week TEXT NOT NULL, client TEXT, stage INTEGER,
                active INTEGER, cohort TEXT, claude_mask INTEGER DEFAULT 0, codex_mask INTEGER DEFAULT 0,
                revision INTEGER NOT NULL DEFAULT 1, sent INTEGER NOT NULL DEFAULT 0, due INTEGER NOT NULL DEFAULT 0);
            CREATE UNIQUE INDEX weekly ON snapshots(week) WHERE cohort IS NOT NULL;
            CREATE UNIQUE INDEX current_attempt ON snapshots(client) WHERE active=1;
            PRAGMA user_version=2;
        """)
        if prior:
            db.execute("INSERT INTO consent VALUES(1,?,?)", (URL, "2026-11-16"))
            db.execute("INSERT INTO snapshots(id,week,client,stage,active) VALUES('old','2026-11-16','codex',1,1)")
    assert install_stats.consent_status() == expected
    today[0] += timedelta(days=7)
    assert install_stats.sync().renewal is prior
    assert sent == []


@pytest.mark.parametrize("url", [
    "http://example.org/attempts", "https://u:p@example.org/attempts",
    "https://example.org/attempts?client=codex", "https://example.org/attempts#unused",
    "https://example.org:99999/attempts", "https://example.org/other",
])
def test_invalid_destination_refused_before_consent(setup, url):
    with pytest.raises(ValueError):
        install_stats.begin([], url)
    assert install_stats.consent_status() == "unknown"


def test_retry_after_seconds_or_http_date():
    from email.utils import format_datetime

    assert install_collector._retry_after("120") == 120
    assert install_collector._retry_after("999999999") == 999999999
    assert install_collector._retry_after("1000000000") == 30 * 86400
    assert install_collector._retry_after("not-a-delay") is None
    assert install_collector._retry_after("-1") is None
    assert install_collector._retry_after("Sun, 06 Nov 1994 08:49:37 GMT") == 0
    assert install_collector._retry_after("Sun, 06 Nov 1994 08:49:37") is None
    value = format_datetime(datetime.now(UTC) + timedelta(minutes=10), usegmt=True)
    assert 598 <= install_collector._retry_after(value) <= 600


@pytest.mark.slow
def test_detached_sender_delivers_closed_week_after_short_lived_cli_exits(setup):
    import subprocess
    import sys
    from http.server import BaseHTTPRequestHandler, HTTPServer
    from pathlib import Path
    from threading import Event, Thread

    arrived, release = Event(), Event()
    received = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            received.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
            if len(received) == 2:
                arrived.set()
                release.wait(5)
            self.send_response(204)
            self.end_headers()

        def log_message(self, *args):
            pass

    fake_day, _ = setup
    fake_day[0] = datetime.now(UTC).date() - timedelta(days=7)
    with HTTPServer(("127.0.0.1", 0), Handler) as server:
        server_thread = Thread(target=server.serve_forever, daemon=True)
        server_thread.start()
        try:
            endpoint = f"http://127.0.0.1:{server.server_port}/attempts"
            install_stats.begin([], endpoint)
            install_stats.activity("codex")
            expected, = weekly()
            with sqlite3.connect(install_stats._path()) as db:
                db.execute("UPDATE preference SET sender_after=0")
            root = Path(__file__).resolve().parents[1]
            env = {**os.environ, "PYTHONPATH": str(root), "DCT_STATS_DIR": str(install_stats._path().parent)}
            subprocess.run([sys.executable, "-c", "from dct.install_stats import activity; activity('cli')"],
                           cwd=root, env=env, timeout=4, check=True)
            assert arrived.wait(4)
            assert received[1] == expected and received[0]["cohort"] == "consecutive"
        finally:
            release.set()
            server.shutdown()
            server_thread.join()


@pytest.mark.parametrize("status", [301, 302, 307, 401, 403, 404])
def test_proxy_refusal_retries_same_record_after_a_long_delay(setup, monkeypatch, status):
    today, requests = setup
    clock = [1000]
    monkeypatch.setattr(install_stats, "_now", lambda: clock[0])
    install_stats.begin(["codex"], URL)
    today[0] += timedelta(days=7)

    def edge(url, record):
        requests.append((url, record))
        return (status, None) if len(requests) == 1 else (204, None)

    monkeypatch.setattr(install_collector, "post", edge)
    assert not install_stats.sync()
    clock[0] += 3599
    assert not install_stats.sync()
    assert len(requests) == 1
    clock[0] += 1
    assert install_stats.sync()
    assert len(requests) == 2 and requests[0] == requests[1]
    assert requests[0][0] == URL


@pytest.mark.parametrize("status", [400, 409, 413, 415])
def test_protocol_refusals_retire_a_record(setup, monkeypatch, status):
    today, requests = setup
    install_stats.begin(["claude"], URL)
    today[0] += timedelta(days=7)
    monkeypatch.setattr(install_collector, "post", lambda url, body: requests.append(body) or (status, None))
    assert not install_stats.sync()
    monkeypatch.setattr(install_stats, "_now", lambda: 5_000_000_000)
    assert not install_stats.sync()
    assert len(requests) == 1


def test_official_gate_blocks_transport_before_connect(monkeypatch):
    from dct.integrations import stats_consent

    monkeypatch.delenv(stats_consent.PILOT_ENV, raising=False)
    monkeypatch.setattr(stats_consent, "OFFICIAL_COLLECTOR_READY", False)
    monkeypatch.setattr(install_collector.http.client, "HTTPSConnection",
                        lambda *a, **kw: pytest.fail("connection attempted"))
    assert install_collector.post(stats_consent.DEFAULT_STATS_ENDPOINT, {}) == (503, 86400)


def test_too_early_respects_retry_after(setup, monkeypatch):
    today, sent = setup
    clock = [1000]
    monkeypatch.setattr(install_stats, "_now", lambda: clock[0])
    install_stats.begin(["codex"], URL)
    today[0] += timedelta(days=7)

    def post(url, body):
        sent.append((url, body))
        return (425, 120) if len(sent) == 1 else (204, None)

    monkeypatch.setattr(install_collector, "post", post)
    assert not install_stats.sync()
    clock[0] += 119
    assert not install_stats.sync() and len(sent) == 1
    clock[0] += 1
    assert install_stats.sync() and len(sent) == 2 and sent[0] == sent[1]


def test_sync_reports_mixed_queue_and_persistent_refusal(setup, monkeypatch, capsys):
    from types import SimpleNamespace

    from dct import cli

    today, sent = setup
    clock = [1000]
    monkeypatch.setattr(install_stats, "_now", lambda: clock[0])
    install_stats.begin(["claude", "codex"], URL)
    install_stats.activity("cli")
    today[0] += timedelta(days=7)
    statuses = iter([204, 409, 425, 204])

    def post(url, row):
        sent.append(row)
        return next(statuses), 120

    monkeypatch.setattr(install_collector, "post", post)
    for elapsed, delivered, waiting in [(0, 1, 1), (119, 0, 1), (1, 1, 0)]:
        clock[0] += elapsed
        with pytest.raises(SystemExit) as exc:
            cli.cmd_install_stats(SimpleNamespace(action="sync"))
        output = capsys.readouterr().out + str(exc.value)
        assert f"Delivered: {delivered}" in output and f"waiting: {waiting}" in output
        assert "refused: 1" in output and "will not be retried" in output
    assert len(sent) == 4 and sent[-1] == sent[2]
    today[0] += timedelta(days=30)
    cli.cmd_install_stats(SimpleNamespace(action="sync"))
    assert "refused: 0" in capsys.readouterr().out


def test_sync_identifies_local_failure(setup, monkeypatch):
    from types import SimpleNamespace

    from dct import cli

    monkeypatch.setenv("DCT_STATS_DIR", "relative")
    with pytest.raises(SystemExit, match="local statistics storage"):
        cli.cmd_install_stats(SimpleNamespace(action="sync"))


def test_local_gate_neither_schedules_nor_consumes_a_delivery_attempt(setup, monkeypatch):
    from dct.integrations import stats_consent as consent

    today, sent = setup
    launches = []
    monkeypatch.setattr(install_stats, "_launch_sender", lambda: launches.append(True))
    monkeypatch.setattr(consent, "OFFICIAL_COLLECTOR_READY", False)
    monkeypatch.delenv(consent.PILOT_ENV, raising=False)
    install_stats.begin(["codex"], consent.DEFAULT_STATS_ENDPOINT, method="terminal")
    today[0] += timedelta(days=7)
    install_stats._schedule_if_due()
    assert not launches
    assert install_stats.sync().waiting == 1
    assert sent == []
    with sqlite3.connect(install_stats._path()) as db:
        assert db.execute("SELECT failures,due FROM snapshots").fetchone() == (0, 0)
    monkeypatch.setenv(consent.PILOT_ENV, consent.DEFAULT_STATS_ENDPOINT)
    assert install_stats.sync().delivered == 1 and len(sent) == 1


@pytest.mark.parametrize("url,host,port", [
    ("http://[::1]/attempts", "::1", 80),
    ("https://[2001:db8::1:443]/attempts", "2001:db8::1:443", 443),
    ("http://[::1]:8080/attempts", "::1", 8080),
])
def test_transport_preserves_ipv6_host_and_port(url, host, port, monkeypatch):
    import http.client

    def inspect(conn, *args, **kwargs):
        assert (conn.host, conn.port) == (host, port)
        raise OSError("no network")

    monkeypatch.setattr(http.client.HTTPConnection, "request", inspect)
    with pytest.raises(OSError, match="no network"):
        install_collector.post(url, {})


@pytest.mark.parametrize("status", [425, 429])
def test_real_retry_header_delays_frozen_report(monkeypatch, status):
    from http.server import BaseHTTPRequestHandler, HTTPServer
    from threading import Thread

    received = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            received.append(self.rfile.read(int(self.headers["Content-Length"])))
            self.send_response(status if len(received) == 1 else 204)
            self.send_header("Retry-After", "305")
            self.end_headers()

    clock = [1000]
    day = [date(2026, 11, 16)]
    monkeypatch.setattr(install_stats, "_utcnow", lambda: datetime.combine(day[0], datetime.min.time(), UTC))
    monkeypatch.setattr(install_stats, "_now", lambda: clock[0])
    monkeypatch.setattr(install_stats, "_launch_sender", lambda: None)
    with HTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            install_stats.begin(["codex"], f"http://127.0.0.1:{server.server_port}/attempts")
            day[0] += timedelta(days=7)
            assert install_stats.sync().waiting == 1
            clock[0] += 304
            assert install_stats.sync().waiting == 1 and len(received) == 1
            clock[0] += 1
            assert install_stats.sync().delivered == 1
            assert len(received) == 2 and received[0] == received[1]
        finally:
            server.shutdown()
            thread.join()


def test_cli_expires_stored_ids_even_without_new_activity_bits(setup):
    today, _ = setup
    install_stats.begin([], URL)
    install_stats.activity("cli")
    old = weekly()[0]["report"]
    today[0] += timedelta(days=28)
    install_stats.activity("cli")
    assert install_stats.sync().delivered == 2
    today[0] += timedelta(days=2)
    install_stats.activity("cli")
    with sqlite3.connect(install_stats._path()) as db:
        assert db.execute("SELECT id FROM snapshots WHERE id=?", (old,)).fetchall() == []
        assert db.execute("SELECT count(*) FROM snapshots").fetchone()[0] == 1


@pytest.mark.parametrize("url", [
    "", " https://a.example/attempts", "https://my host.example/attempts", "https://a\tb.example/attempts",
    "https://a.example:/attempts", "https://a.example:0/attempts", "http://[::1]other/attempts",
    "https://a%20b.example/attempts", "https://-label.example/attempts", "https://a..b.example/attempts",
    "https://a.example/attempts?", "https://a.example/attempts#", "https://a.example\\evil/attempts",
    "https://999.0.0.1/attempts", "https://a.example/\nattempts", "https://[::1%25zone]/attempts",
])
def test_bad_address_cannot_drop_queue_or_reach_http(url, monkeypatch):
    monkeypatch.setattr(install_stats, "_launch_sender", lambda: None)
    from dct.integrations import stats_consent as consent

    install_stats.begin(["codex"], URL)
    before = install_stats.consent_snapshot(), install_stats.rows()
    monkeypatch.setenv(consent.PILOT_ENV, "http://localhost/attempts")
    monkeypatch.setattr(install_collector.http.client, "HTTPConnection",
                        lambda *a, **k: pytest.fail("connection attempted"))
    monkeypatch.setattr(install_collector.http.client, "HTTPSConnection",
                        lambda *a, **k: pytest.fail("connection attempted"))
    with pytest.raises(ValueError):
        consent.configure(True, url, ())
    with pytest.raises(ValueError):
        install_stats.begin([], url)
    assert before == (install_stats.consent_snapshot(), install_stats.rows())
    with pytest.raises(ValueError):
        install_collector.post(url, {})


def test_milestones_and_weekly_updates_trigger_without_waiting_for_rollover(setup, monkeypatch):
    today, requests = setup
    monkeypatch.setattr(install_stats, "_launch_sender", install_stats.sync)
    install_stats.begin(["codex"], URL)
    attempt = install_stats.current("codex")
    assert [r["stage"] for _, r in requests] == [1]
    install_stats.reached(attempt, 2)
    install_stats.reached(attempt, 2)
    install_stats.reached(attempt, 3)
    assert [r["stage"] for _, r in requests] == [1, 2, 3]
    assert all(r["attempt"] == attempt for _, r in requests)
    install_stats.activity("cli")
    first = requests[-1][1]
    assert first["cohort"] == "first" and first["codex_days"] == 0
    install_stats.activity("codex")
    install_stats.activity("claude")
    assert install_stats.sync().delivered == 0 and len(requests) == 4
    today[0] += timedelta(days=1)
    install_stats.activity("codex")
    assert requests[-1][1] == {**first, "claude_days": 1, "codex_days": 2}
    assert len(requests) == 5
    today[0] += timedelta(days=13)
    install_stats.activity("claude")
    assert requests[-1][1]["cohort"] == "returning"
    assert requests[-1][1]["report"] != first["report"]


def test_usage_retry_freezes_only_the_transmitted_revision_and_carries_late_days(setup, monkeypatch):
    today, sent = setup
    today[0] += timedelta(days=6)
    clock = [1000]
    monkeypatch.setattr(install_stats, "_now", lambda: clock[0])

    def post(url, body):
        sent.append(body)
        if len(sent) == 1:
            install_stats.activity("codex")
            return 429, 120
        return 204, None

    monkeypatch.setattr(install_collector, "post", post)
    install_stats.begin([], URL)
    install_stats.activity("cli")
    assert install_stats.sync().waiting == 1
    install_stats.activity("claude")
    clock[0] += 119
    assert install_stats.sync().waiting == 1 and len(sent) == 1
    clock[0] += 1
    assert install_stats.sync().delivered == 1
    assert sent[0] == sent[1]
    assert install_stats.sync().delivered == 0
    today[0] += timedelta(days=1)
    install_stats.activity("cli")
    assert install_stats.sync().delivered == 2
    older, newer = sorted(sent[2:], key=lambda row: row["week"])
    assert older == {**sent[0], "codex_days": 1, "claude_days": 1}
    assert newer["cohort"] == "consecutive" and newer["report"] != older["report"]


def test_inflight_milestone_cannot_acknowledge_newer_stage(setup, monkeypatch):
    _, sent = setup
    install_stats.begin(["claude"], URL)
    attempt = install_stats.current("claude")

    def post(url, body):
        sent.append(body["stage"])
        if body["stage"] == 1:
            install_stats.reached(attempt, 3)
            assert not install_stats.sync().delivered
        return 204, None

    monkeypatch.setattr(install_collector, "post", post)
    install_stats.sync()
    assert sent == [1, 3]
    assert install_stats.sync().delivered == 0


def test_simultaneous_sync_claims_one_usage_snapshot(setup):
    _, sent = setup
    install_stats.begin([], URL)
    install_stats.activity("codex")
    with ThreadPoolExecutor(5) as pool:
        results = list(pool.map(lambda _: install_stats.sync(), range(10)))
    assert sum(result.delivered for result in results) == len(sent) == 1


def test_new_milestone_honors_retry_after_and_revocation_in_flight(setup, monkeypatch):
    _, sent = setup
    clock = [1000]
    monkeypatch.setattr(install_stats, "_now", lambda: clock[0])
    install_stats.begin(["codex"], URL)
    attempt = install_stats.current("codex")

    def post(url, body):
        sent.append(body["stage"])
        if len(sent) == 1:
            return 429, 300
        install_stats.disable()
        return 204, None

    monkeypatch.setattr(install_collector, "post", post)
    assert install_stats.sync().waiting == 1
    install_stats.reached(attempt, 2)
    clock[0] += 299
    assert install_stats.sync().waiting == 1 and sent == [1]
    clock[0] += 1
    assert install_stats.sync().delivered == 1 and sent == [1, 2]
    assert not install_stats.rows() and not install_stats.enabled()
