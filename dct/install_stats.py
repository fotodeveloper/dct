"""Consent, local distinct-day counters and pending cumulative telemetry snapshots."""

import http.client
import json
import os
import socket
import sqlite3
import stat
import subprocess
import sys
import threading
import time
from contextlib import closing, contextmanager
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from uuid import UUID, uuid4

from dct import paths, privacy

CLIENTS = ("claude", "codex")
COHORTS = ("first", "consecutive", "returning")
RETENTION_DAYS = 30
_MILESTONE_WINDOW = timedelta(days=7)
_SCHEMA_VERSION = 9
_RETRY_SECONDS = 60
_EDGE_RETRY_SECONDS = 3600
_RETIRED_STATUSES = frozenset({400, 409, 413, 415})
_day_cache = {}
_SENDER_LIFETIME = 12
_SETUP_WAIT = 4
SETUP_RETRY_WINDOW = 600
_SEND_BATCH = 3


def _utcnow():
    return datetime.now(UTC)


def _today():
    return _utcnow().date()


def _now():
    return int(time.time())


def _week(day):
    return (day - timedelta(days=day.weekday())).isoformat()


def _cutoff(day):
    return (day - timedelta(days=RETENTION_DAYS)).isoformat()


def _present(path):
    try:
        path.lstat()
    except (FileNotFoundError, NotADirectoryError):
        return False
    return True


def _check_location(path):
    if not path.is_absolute():
        raise OSError("Statistics storage requires an absolute path")
    directory = path.parent
    if os.name == "posix":
        _check_ancestors(directory)
    existing = directory
    while not _present(existing):
        existing = existing.parent
    if not existing.is_dir() or not os.access(existing, os.W_OK | os.X_OK):
        raise PermissionError("Statistics directory is unavailable")
    if os.name == "posix" and existing == directory:
        info = existing.stat()
        if info.st_uid != os.geteuid() or info.st_mode & 0o022:
            raise PermissionError("Statistics directory must be private")
    if _present(path):
        info = path.lstat()
        if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
                or (os.name == "posix" and info.st_uid != os.geteuid())
                or not os.access(path, os.R_OK | os.W_OK)):
            raise PermissionError("Statistics file is unavailable")


def _storage():
    filename = "installation-stats.sqlite3"
    override = os.environ.get("DCT_STATS_DIR")
    try:
        if override:
            path = Path(override).expanduser() / filename
            if not path.is_absolute():
                raise OSError("DCT_STATS_DIR must be an absolute private directory")
            return path, "custom"
        standard = paths.state_dir() / filename
        fallback = Path.home() / ".dctools" / "statistics" / filename
    except RuntimeError as exc:
        raise OSError("Cannot locate the home directory for statistics") from exc
    # A previous refusal can live in either location. Never shadow it after
    # a permissions change or silently choose between two profiles.
    if _present(standard):
        if standard != fallback and _present(fallback):
            raise PermissionError("Conflicting statistics state files")
        return standard, "default"
    if _present(fallback):
        return fallback, "fallback"
    try:
        _check_location(standard)
    except OSError:
        _check_location(fallback)
        return fallback, "fallback"
    return standard, "default"


def _path():
    return _storage()[0]


def storage_diagnostic():
    """Inspect path safety without opening SQLite, provisioning storage or changing modes."""
    try:
        path, location = _storage()
        _check_location(path)
    except (OSError, RuntimeError, ValueError) as exc:
        return {"check": "statistics_storage", "status": "warning", "location": "unavailable",
                "message": f"Optional statistics unavailable ({exc}). Check ownership of the original profile."}
    return {"check": "statistics_storage", "status": "ok", "location": location,
            "message": f"Statistics storage ({location}): {path}"}


def _check_ancestors(parent):
    # A private leaf below a replaceable ancestor is itself replaceable. Sticky
    # system temp roots protect entries owned by this user (including test homes).
    pending = [parent.absolute()]
    visited = set()
    while pending:
        root = pending.pop()
        if root in visited:
            continue
        visited.add(root)
        for directory in (*reversed(root.parents), root):
            try:
                link = directory.lstat()
                info = directory.stat()
            except FileNotFoundError:
                break
            trusted = (0, os.geteuid())
            if (link.st_uid not in trusted or info.st_uid not in trusted
                    or (info.st_mode & 0o022 and not info.st_mode & stat.S_ISVTX)):
                raise PermissionError("Use DCT_STATS_DIR under a private, user-controlled directory")
            if stat.S_ISLNK(link.st_mode):
                pending.append(directory.parent / directory.readlink())


def _prepare_state_file(path, create):
    if os.name == "posix":
        _check_ancestors(path.parent)
    if create:
        missing = []
        parent = path.parent
        while not parent.exists():
            missing.append(parent)
            parent = parent.parent
        for directory in reversed(missing):
            directory.mkdir(mode=0o700, exist_ok=True)
        if missing and os.name == "posix":
            _check_ancestors(path.parent)
    elif not path.exists() and not path.is_symlink():
        return False
    if os.name != "posix":
        return True
    directory = path.parent.stat()
    if directory.st_uid != os.geteuid() or directory.st_mode & 0o022:
        raise PermissionError("Use DCT_STATS_DIR under a private, user-controlled directory")
    flags = os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK
    fd = os.open(path, flags | (os.O_CREAT if create else 0), 0o600)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or info.st_nlink != 1:
            raise PermissionError("Statistics state must be a user-owned regular file with a single link")
        if stat.S_IMODE(info.st_mode) & ~0o600:
            os.fchmod(fd, info.st_mode & 0o600)
    finally:
        os.close(fd)
    return True


@contextmanager
def _state(create=False, path=None):
    path = _path() if path is None else path
    if not _prepare_state_file(path, create):
        yield None
        return
    mode = "rwc" if create and os.name != "posix" else "rw"
    uri = path.absolute().as_uri() + "?mode=" + mode
    with closing(sqlite3.connect(uri, uri=True, timeout=1)) as db:
        db.row_factory = sqlite3.Row
        if db.execute("PRAGMA user_version").fetchone()[0] != _SCHEMA_VERSION:
            with db:
                db.execute("BEGIN IMMEDIATE")
                version = db.execute("PRAGMA user_version").fetchone()[0]
                if version == 0:
                    tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
                    legacy = {"attempts": ["attempt", "client", "stage", "active"],
                              "sharing": ["attempt", "endpoint", "sent_stage"]}
                    if tables - legacy.keys() or any(
                        [r["name"] for r in db.execute("SELECT name FROM pragma_table_info(?)", (table,))]
                        != legacy[table] for table in tables
                    ):
                        raise sqlite3.DatabaseError("Unknown installation statistics schema")
                    # V1 consent covered installation stages only. Its unaged IDs cannot be replayed.
                    db.execute("DROP TABLE IF EXISTS sharing")
                    db.execute("DROP TABLE IF EXISTS attempts")
                    db.execute("""CREATE TABLE consent (
                        singleton INTEGER PRIMARY KEY CHECK(singleton=1), endpoint TEXT NOT NULL, last_week TEXT)""")
                    db.execute("""CREATE TABLE snapshots (
                        id TEXT PRIMARY KEY, week TEXT NOT NULL, client TEXT, stage INTEGER, active INTEGER,
                        cohort TEXT, claude_mask INTEGER DEFAULT 0, codex_mask INTEGER DEFAULT 0,
                        revision INTEGER NOT NULL DEFAULT 1, sent INTEGER NOT NULL DEFAULT 0,
                        due INTEGER NOT NULL DEFAULT 0)""")
                    db.execute("CREATE UNIQUE INDEX weekly ON snapshots(week) WHERE cohort IS NOT NULL")
                    db.execute("CREATE UNIQUE INDEX current_attempt ON snapshots(client) WHERE active=1")
                    version = 2
                if version == 2:
                    db.execute("""CREATE TABLE preference (
                        singleton INTEGER PRIMARY KEY CHECK(singleton=1), declined INTEGER NOT NULL DEFAULT 0,
                        notice INTEGER NOT NULL DEFAULT 0, sender_after INTEGER NOT NULL DEFAULT 0)""")
                    db.execute("INSERT INTO preference(singleton) VALUES(1)")
                    db.execute("ALTER TABLE snapshots ADD COLUMN frozen INTEGER NOT NULL DEFAULT 0")
                    db.execute("ALTER TABLE snapshots ADD COLUMN failures INTEGER NOT NULL DEFAULT 0")
                    db.execute("ALTER TABLE snapshots ADD COLUMN refused INTEGER NOT NULL DEFAULT 0")
                    # The immediate-upload protocol may already have disclosed these
                    # IDs. Keep their local previews and never replay them.
                    db.execute("UPDATE snapshots SET frozen=1, refused=1, active=0")
                    version = 3
                if version == 3:
                    db.execute("ALTER TABLE preference ADD COLUMN decision_revision INTEGER NOT NULL DEFAULT 0")
                    version = 4
                if version == 4:
                    db.execute("ALTER TABLE preference ADD COLUMN asked INTEGER NOT NULL DEFAULT 0")
                    version = 5
                if version == 5:
                    for field in ("granted_at", "locale", "method", "notice", "scope", "offered_scope"):
                        db.execute(f"ALTER TABLE consent ADD COLUMN {field} TEXT")
                    version = 6
                if version == 6:
                    db.execute("ALTER TABLE snapshots ADD COLUMN offered_day TEXT")
                    db.execute("ALTER TABLE snapshots ADD COLUMN offered_revision INTEGER NOT NULL DEFAULT 0")
                    db.execute("ALTER TABLE snapshots ADD COLUMN offered_claude INTEGER")
                    db.execute("ALTER TABLE snapshots ADD COLUMN offered_codex INTEGER")
                    version = 7
                if version == 7:
                    db.execute("ALTER TABLE snapshots ADD COLUMN setup_token TEXT")
                    db.execute("ALTER TABLE snapshots ADD COLUMN retry_until INTEGER NOT NULL DEFAULT 0")
                    version = 8
                if version == 8:
                    db.execute("ALTER TABLE snapshots ADD COLUMN milestone_until REAL")
                    # An older profile has no per-attempt start time. Its latest
                    # consent may belong to another client. Keep its original cutoff.
                    db.execute("""UPDATE snapshots SET milestone_until=CAST(strftime('%s', week, '+7 days') AS INTEGER)
                                  WHERE client IS NOT NULL AND active=1 AND frozen=0""")
                    db.execute(f"PRAGMA user_version={_SCHEMA_VERSION}")
                elif version != _SCHEMA_VERSION:
                    raise sqlite3.DatabaseError("Unknown installation statistics schema")
        yield db


def _maintain(db):
    now = _utcnow()
    db.execute("DELETE FROM snapshots WHERE week<=?", (_cutoff(now.date()),))
    db.execute("""UPDATE snapshots SET frozen=1, active=0, milestone_until=NULL
                  WHERE frozen=0 AND ((client IS NULL AND week<?) OR milestone_until<=?)""",
               (_week(now.date()), now.timestamp()))


def consent_scope(endpoint):
    from dct.install_collector import endpoint_parts
    from dct.integrations.stats_consent import OFFICIAL_COLLECTOR_READY

    if OFFICIAL_COLLECTOR_READY and privacy.official(endpoint_parts(endpoint)):
        return "public-" + privacy.SCOPE
    return privacy.SCOPE


def _decision(db):
    row = db.execute("""SELECT decision_revision, declined, consent.*
                        FROM preference LEFT JOIN consent USING(singleton) WHERE preference.singleton=1""").fetchone()
    if row is None or row["declined"] not in (0, 1) or (row["endpoint"] is not None and row["declined"]):
        raise sqlite3.DatabaseError("Invalid statistics consent state")
    status = "enabled" if row["endpoint"] is not None else "declined" if row["declined"] else "unknown"
    if status == "enabled" and (row["scope"] != consent_scope(row["endpoint"]) or not all(
        row[key] for key in ("granted_at", "notice", "method", "locale")
    )):
        status = "renewal"
    return status, row["decision_revision"], row["endpoint"]


def consent_receipt():
    with _state() as db:
        if db is None:
            return None
        row = db.execute("SELECT endpoint,granted_at,locale,method,notice,scope FROM consent").fetchone()
        return dict(row) if row and row["granted_at"] else None


def consent_snapshot():
    with _state() as db:
        return ("unknown", 0, None) if db is None else _decision(db)


def consent_status():
    return consent_snapshot()[0]


def _prompt_snapshot(db):
    # A deferred receiver belongs to the question, never to the active consent.
    db.execute("BEGIN")
    status, revision, previous = _decision(db)
    reminder = _reminder(db, revision) if status in ("unknown", "renewal") else None
    return status, revision, previous, reminder["endpoint"] if reminder else None


def prompt_snapshot():
    with _state() as db:
        return ("unknown", 0, None, None) if db is None else _prompt_snapshot(db)


@contextmanager
def open_consent_prompt():
    """A separate SQLite reservation releases on process exit and never locks usage or consent writes."""
    path = _path().with_name("statistics-consent-prompt.lock")
    _prepare_state_file(path, create=True)
    with closing(sqlite3.connect(path, timeout=0)) as guard:
        try:
            guard.execute("BEGIN IMMEDIATE")
        except sqlite3.OperationalError as exc:
            if exc.sqlite_errorcode not in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
                raise
            yield None
            return
        with _state(create=True) as db:
            snapshot = _prompt_snapshot(db)
        yield snapshot


def _local_day():
    return _utcnow().astimezone().date()


def _has_reminder_table(db):
    return db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='consent_reminder'").fetchone()


def _advance_decision(db, expected_revision, *, defer=False):
    db.execute("BEGIN IMMEDIATE")
    if expected_revision is not None or defer:
        status, revision, _ = _decision(db)
        if revision != expected_revision or (defer and status not in ("unknown", "renewal")):
            return False
    if db.execute("UPDATE preference SET decision_revision=decision_revision+1 WHERE singleton=1").rowcount != 1:
        raise sqlite3.DatabaseError("Invalid statistics consent state")
    if _has_reminder_table(db):
        db.execute("DELETE FROM consent_reminder")
    return True


def defer_consent(endpoint, *, expected_revision):
    from dct.install_collector import endpoint_parts

    endpoint_parts(endpoint)
    with _state(create=True) as db, db:
        if not _advance_decision(db, expected_revision, defer=True):
            return None
        due = (_local_day() + timedelta(days=7)).isoformat()
        # Keep v9 readable by running clients. Their decisions also advance
        # the revision, so they invalidate reminders without knowing this table.
        db.execute("""CREATE TABLE IF NOT EXISTS consent_reminder(
                       revision INTEGER PRIMARY KEY, terminal_on TEXT NOT NULL,
                       mcp_on TEXT NOT NULL, endpoint TEXT NOT NULL)""")
        db.execute("INSERT INTO consent_reminder(revision,terminal_on,mcp_on,endpoint) VALUES(?,?,?,?)",
                   (expected_revision + 1, due, due, endpoint))
        db.execute("UPDATE preference SET asked=1, notice=1")
        return due


def _reminder(db, revision):
    if _has_reminder_table(db):
        return db.execute("SELECT terminal_on, endpoint FROM consent_reminder WHERE revision=?", (revision,)).fetchone()


def claim_mcp_reminder():
    with _state() as db:
        if db is None or not _has_reminder_table(db):
            return False
        today = _local_day()
        row = db.execute("SELECT revision FROM consent_reminder WHERE mcp_on<=?", (today.isoformat(),)).fetchone()
        if not row:
            return False
        status, revision, _ = _decision(db)
        if revision != row["revision"] or status not in ("unknown", "renewal"):
            return False
        with db:
            return bool(db.execute("""UPDATE consent_reminder SET mcp_on=?
                                    WHERE revision=? AND mcp_on<=?
                                    AND revision=(SELECT decision_revision FROM preference WHERE singleton=1)""",
                                   ((today + timedelta(days=1)).isoformat(), revision, today.isoformat())).rowcount)


def claim_consent_offer(revision, *, setup=False):
    with _state(create=True) as db, db:
        db.execute("BEGIN IMMEDIATE")
        status, current_revision, endpoint = _decision(db)
        if current_revision != revision or status not in ("unknown", "renewal"):
            return False
        row = _reminder(db, revision)
        if row:
            today = _local_day()
            if row["terminal_on"] > today.isoformat():
                return setup
            db.execute("UPDATE consent_reminder SET terminal_on=? WHERE revision=?",
                       ((today + timedelta(days=1)).isoformat(), revision))
            return True
        if status == "renewal":
            scope = consent_scope(endpoint)
            return bool(db.execute("UPDATE consent SET offered_scope=? WHERE offered_scope IS NOT ?",
                                   (scope, scope)).rowcount) or setup
        return bool(db.execute("""UPDATE preference SET asked=1
                                  WHERE decision_revision=? AND asked=0 AND declined=0
                                  AND NOT EXISTS(SELECT 1 FROM consent)""", (revision,)).rowcount) or setup


def claim_migration_notice():
    with _state(create=True) as db, db:
        return bool(db.execute("""UPDATE preference SET notice=1
                                  WHERE declined=0 AND notice=0 AND NOT EXISTS(SELECT 1 FROM consent)""").rowcount)



def begin(clients, endpoint, *, expected_revision=None, locale="en", method="flag", setup_token=None):
    from dct.install_collector import endpoint_parts

    if privacy.official(endpoint_parts(endpoint)) and method != "terminal" and not (
        method == "assistant" and expected_revision is not None
    ):
        raise ValueError("Confirm statistics in a personal terminal using dct install-stats consent.")
    clients = tuple(dict.fromkeys(clients))
    if any(client not in CLIENTS for client in clients):
        raise ValueError("Unknown client")
    with _state(create=True) as db, db:
        if not _advance_decision(db, expected_revision):
            return False
        status, _, previous = _decision(db)
        if previous and (previous != endpoint or status == "renewal"):
            db.execute("DELETE FROM snapshots")
            db.execute("DELETE FROM consent")
        started = _utcnow()
        db.execute("""INSERT INTO consent(singleton,endpoint,granted_at,locale,method,notice,scope)
                      VALUES(1,?,?,?,?,?,?) ON CONFLICT(singleton) DO UPDATE SET
                      granted_at=excluded.granted_at, locale=excluded.locale, method=excluded.method,
                      notice=excluded.notice, scope=excluded.scope, offered_scope=NULL""",
                   (endpoint, started.isoformat(timespec="seconds"), locale, method,
                    privacy.VERSION, consent_scope(endpoint)))
        _maintain(db)
        db.execute("UPDATE preference SET declined=0, notice=1, sender_after=0")
        db.execute("UPDATE snapshots SET setup_token=NULL, retry_until=0 WHERE setup_token IS NOT NULL")
        for client in clients:
            db.execute("UPDATE snapshots SET active=0, milestone_until=NULL WHERE client=? AND active=1", (client,))
            db.execute("""INSERT INTO snapshots(id,week,client,stage,active,setup_token,milestone_until)
                          VALUES(?,?,?,1,1,?,?)""",
                       (uuid4().hex, _week(started.date()), client, setup_token,
                        (started + _MILESTONE_WINDOW).timestamp()))
    if setup_token is None:
        _schedule_if_due()
    return True


def disable(*, expected_revision=None):
    with _state(create=True) as db, db:
        if not _advance_decision(db, expected_revision):
            return False
        db.execute("DELETE FROM consent")
        db.execute("DELETE FROM snapshots")
        db.execute("UPDATE preference SET declined=1, notice=1, sender_after=0")
    _day_cache.clear()
    return True


def enabled():
    try:
        return consent_status() == "enabled"
    except (OSError, ValueError, sqlite3.Error):
        return False


# An MCP server can keep an attempt ID across the deadline. The write
# must enforce the same half-open interval as the initial lookup.
_OPEN_ATTEMPT = """active=1 AND frozen=0 AND milestone_until>:now AND milestone_until<=:latest"""


def _milestone_bounds():
    now = _utcnow()
    return {"now": now.timestamp(), "latest": (now + _MILESTONE_WINDOW).timestamp()}


def current(client):
    if client in CLIENTS:
        try:
            with _state() as db:
                if db is not None and _decision(db)[0] == "enabled":
                    row = db.execute(f"SELECT id FROM snapshots WHERE client=:client AND {_OPEN_ATTEMPT}",
                                     dict(_milestone_bounds(), client=client)).fetchone()
                    if row:
                        return row["id"]
        except (OSError, ValueError, sqlite3.Error):
            pass
    return None


def reached(attempt, stage):
    if not attempt or stage not in (2, 3):
        return
    try:
        with _state() as db:
            if db is None:
                return
            with db:
                db.execute("BEGIN IMMEDIATE")
                if _decision(db)[0] != "enabled":
                    return
                changed = db.execute(f"""UPDATE snapshots SET stage=:stage, revision=:stage
                                         WHERE id=:id AND stage<:stage AND {_OPEN_ATTEMPT}""",
                                     dict(_milestone_bounds(), id=attempt, stage=stage)).rowcount
                if changed:
                    db.execute("UPDATE preference SET sender_after=0")
        _schedule_if_due()
    except (OSError, ValueError, sqlite3.Error):
        pass


def activity(client):
    if client not in (*CLIENTS, "cli"):
        return
    day = _today()
    week = _week(day)
    bit = 1 << day.weekday()
    claude = bit if client == "claude" else 0
    codex = bit if client == "codex" else 0
    try:
        path = _path()
        info = path.stat()
        stamp = (path, info.st_ino, info.st_mtime_ns, day)
        cached = _day_cache.get(client)
        now = _now()
        if cached and cached[0] == stamp and now < cached[1]:
            return
        with _state(path=path) as db:
            if db is None or _decision(db)[0] != "enabled":
                _day_cache[client] = (stamp, now + _RETRY_SECONDS)
                return
            row = db.execute("""SELECT claude_mask, codex_mask,
                                       EXISTS(SELECT 1 FROM snapshots WHERE week<=?) AS expired
                                FROM snapshots WHERE cohort IS NOT NULL AND week=?""",
                             (_cutoff(day), week)).fetchone()
            if not row or row["expired"] or (row[0] & claude) != claude or (row[1] & codex) != codex:
                with db:
                    db.execute("BEGIN IMMEDIATE")
                    policy = db.execute("SELECT last_week FROM consent").fetchone()
                    if _decision(db)[0] != "enabled" or not policy or (policy[0] and week < policy[0]):
                        return
                    _maintain(db)
                    last = policy["last_week"]
                    cohort = "first" if last is None else "returning"
                    if last == _week(day - timedelta(weeks=1)):
                        cohort = "consecutive"
                    changed = db.execute("""INSERT INTO snapshots(id,week,cohort,claude_mask,codex_mask)
                                  VALUES(?,?,?,?,?) ON CONFLICT(week) WHERE cohort IS NOT NULL DO UPDATE SET
                                  claude_mask=claude_mask | excluded.claude_mask,
                                  codex_mask=codex_mask | excluded.codex_mask, revision=revision+1
                                  WHERE frozen=0 AND ((claude_mask | excluded.claude_mask)!=claude_mask
                                     OR (codex_mask | excluded.codex_mask)!=codex_mask)""",
                               (uuid4().hex, week, cohort, claude, codex)).rowcount
                    if last != week:
                        db.execute("UPDATE consent SET last_week=?", (week,))
                    if changed:
                        db.execute("UPDATE preference SET sender_after=0")
            due = _next_due(db)
        if due is not None and due <= now:
            _schedule_if_due()
        else:
            deadline = now + _RETRY_SECONDS
            _day_cache[client] = (stamp, min(deadline, due) if due is not None else deadline)
    except (OSError, ValueError, sqlite3.Error):
        pass


def _payload(row):
    if row["client"]:
        return {"attempt": row["id"], "week": row["week"], "client": row["client"], "stage": row["stage"]}
    return {"report": row["id"], "week": row["week"], "cohort": row["cohort"],
            "claude_days": row["claude_mask"].bit_count(), "codex_days": row["codex_mask"].bit_count()}


# A retry can repeat today's frozen copy. Later local changes become eligible
# on the next UTC day, even when the week has rolled over in the meantime.
_ELIGIBLE = """revision>sent AND refused=0 AND week>:cutoff AND week<=:week
               AND (client IS NOT NULL OR offered_day IS NULL OR offered_day<:day
                    OR (offered_day=:day AND offered_revision>sent))"""


def _window():
    day = _today()
    return {"day": day.isoformat(), "week": _week(day),
            "cutoff": _cutoff(day), "now": _now()}


def _next_due(db):
    return db.execute(f"""SELECT min(max(due,sender_after)) FROM snapshots CROSS JOIN preference
                          WHERE {_ELIGIBLE}""", _window()).fetchone()[0]


def _setup_retry_allowed(row, token, now):
    return (row["setup_token"] == token and row["endpoint"] == privacy.ENDPOINT
            and row["active"] and row["stage"] == 1 and row["failures"] == 1
            and row["retry_until"] > now)


def _deliver(db, key, *, retry_token=None):
    from dct.install_collector import post
    from dct.integrations.stats_consent import collector_available

    with db:
        db.execute("BEGIN IMMEDIATE")
        if _decision(db)[0] != "enabled":
            return 0
        window = _window()
        row = db.execute(f"""SELECT snapshots.*,endpoint FROM snapshots CROSS JOIN consent
                        WHERE id=:key AND {_ELIGIBLE}""",
                         dict(window, key=key)).fetchone()
        if not row or not collector_available(row["endpoint"]):
            return 0
        if retry_token is None:
            if row["due"] > window["now"]:
                return 0
        elif not _setup_retry_allowed(row, retry_token, window["now"]):
            return 0
        revision, body = row["revision"], _payload(row)
        if row["cohort"] and row["offered_day"] == window["day"]:
            revision = row["offered_revision"]
            body.update(claude_days=row["offered_claude"], codex_days=row["offered_codex"])
        failures = row["failures"] + 1
        backoff = min(86400, _RETRY_SECONDS * 2 ** min(11, failures - 1))
        db.execute("""UPDATE snapshots SET due=?,failures=?,retry_until=0,offered_day=?,offered_revision=?,
                      offered_claude=?, offered_codex=? WHERE id=?""",
                   (window["now"] + backoff, failures, window["day"], revision,
                    body.get("claude_days"), body.get("codex_days"), key))
    try:
        status, retry_after = post(row["endpoint"], body)
    except (socket.gaierror, PermissionError):
        if row["setup_token"] and failures == 1 and revision == 1:
            with db:
                db.execute("""UPDATE snapshots SET retry_until=?
                              WHERE id=? AND failures=1 AND revision=1 AND sent=0""",
                           (_now() + SETUP_RETRY_WINDOW, key))
        return 0
    except (OSError, ValueError, http.client.HTTPException):
        return 0
    with db:
        # A late response cannot release a newer reservation or acknowledge an
        # update that was still local when the HTTP request started.
        reservation = (key, failures, revision)
        if status == 204:
            acknowledged = db.execute("""UPDATE snapshots SET sent=?,due=0,failures=0
                                        WHERE id=? AND failures=? AND offered_revision=?
                                        RETURNING revision""", (revision, *reservation)).fetchone()
        elif status in _RETIRED_STATUSES:
            db.execute("UPDATE snapshots SET refused=1 WHERE id=? AND failures=? AND offered_revision=?",
                       reservation)
            return 0
        else:
            if status not in (408, 425, 429) and not 500 <= status < 600:
                backoff = min(86400, _EDGE_RETRY_SECONDS * 2 ** min(5, failures - 1))
            delay = max(backoff, min(RETENTION_DAYS * 86400, retry_after or 0))
            db.execute("""UPDATE snapshots SET due=max(due,?)
                          WHERE id=? AND failures=? AND offered_revision=?""", (_now() + delay, *reservation))
            return 0
    # An MCP milestone may have arrived while this attempt was in flight.
    if retry_token is None and row["client"] and acknowledged and acknowledged[0] > revision:
        return 1 + _deliver(db, key)
    return 1


@dataclass(frozen=True)
class SyncResult:
    delivered: int = 0
    waiting: int = 0
    refused: int = 0
    storage_error: bool = False
    renewal: bool = False
    deferred: int = 0

    def __bool__(self):
        return not (self.waiting or self.refused or self.storage_error or self.renewal)


def _flush(attempt=None, limit=-1):
    delivered = 0
    try:
        with _state() as db:
            if db is None:
                return SyncResult()
            with db:
                _maintain(db)
            if _decision(db)[0] == "renewal":
                return SyncResult(renewal=True)
            pending = db.execute(f"""SELECT id FROM snapshots WHERE {_ELIGIBLE}
                                      AND due<=:now AND (:attempt IS NULL OR id=:attempt)
                                      ORDER BY week DESC,due,rowid LIMIT :limit""",
                                 dict(_window(), attempt=attempt, limit=limit)).fetchall()
            for row in pending:
                delivered += _deliver(db, row["id"])
            # Migrated preview-only records had no delivery attempt.
            waiting, refused, deferred = db.execute(f"""
                SELECT count(*) FILTER (WHERE {_ELIGIBLE}),
                       count(*) FILTER (WHERE refused=1 AND failures>0),
                       count(*) FILTER (WHERE refused=0 AND NOT ({_ELIGIBLE}))
                FROM snapshots WHERE revision>sent AND week>:cutoff AND week<=:week
                AND (:attempt IS NULL OR id=:attempt)
            """, dict(_window(), attempt=attempt)).fetchone()
            return SyncResult(delivered, waiting, refused, deferred=deferred)
    except (OSError, ValueError, sqlite3.Error):
        return SyncResult(delivered, storage_error=True)


def _launch_sender(setup_token="", retry=False):
    # Keep editable and installed packages tied to the caller's runtime. An
    # isolated interpreter never resolves the module from the project's cwd.
    script = ("import sys;sys.path.insert(0,sys.argv[1]);"
              "from dct.install_stats import _send_once;_send_once(sys.argv[2], sys.argv[3]=='1')")
    env = {k: os.environ[k] for k in (
        "HOME", "USERPROFILE", "LOCALAPPDATA", "SYSTEMROOT", "TEMP", "TMP",
        "SSL_CERT_FILE", "SSL_CERT_DIR", "DCT_STATS_PILOT_ENDPOINT") if k in os.environ}
    env["DCT_STATS_DIR"] = str(_path().absolute().parent)
    options = ({"creationflags": subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP}
               if os.name == "nt" else {"start_new_session": True})
    return subprocess.Popen(
        [sys.executable, "-I", "-c", script, str(Path(__file__).resolve().parents[1]), setup_token, str(int(retry))],
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        cwd=str(_path().parent), env=env, close_fds=True, **options,
    )


def _send_setup(setup_token, retry):
    with _state() as db:
        if db is None:
            return
        attempts = db.execute("SELECT id FROM snapshots WHERE setup_token=? AND active=1",
                              (setup_token,)).fetchall()
        for attempt in attempts:
            _deliver(db, attempt["id"], retry_token=setup_token if retry else None)


def _send_once(setup_token="", retry=False):
    # Socket timeouts alone do not bound DNS resolution. This process owns no
    # host work; unacknowledged snapshots remain durable after the deadline.
    watchdog = threading.Timer(_SENDER_LIFETIME, os._exit, args=(1,))
    watchdog.daemon = True
    watchdog.start()
    try:
        if setup_token:
            _send_setup(setup_token, retry)
        elif not retry:
            _flush(limit=_SEND_BATCH)
    finally:
        watchdog.cancel()


def setup_delivery_state(token):
    from dct.integrations.stats_consent import collector_available

    try:
        with _state() as db:
            if db is None or _decision(db)[0] != "enabled":
                return "unconfirmed", 0
            window = _window()
            rows = db.execute(f"""SELECT snapshots.*, endpoint, ({_ELIGIBLE}) AS eligible
                                  FROM snapshots CROSS JOIN consent WHERE setup_token=:token""",
                              dict(window, token=token)).fetchall()
            if rows and all(row["sent"] for row in rows):
                return "confirmed", 0
            deadlines = [row["retry_until"] for row in rows if row["eligible"]
                         and _setup_retry_allowed(row, token, window["now"])]
            if deadlines and collector_available(privacy.ENDPOINT):
                return "network_permission", min(deadlines) - window["now"]
    except (OSError, ValueError, sqlite3.Error):
        pass
    return "unconfirmed", 0


def setup_delivery(token, *, retry=False):
    if not token or len(token) != 32 or any(ch not in "0123456789abcdef" for ch in token):
        return "unconfirmed"
    try:
        sender = _launch_sender(token, retry)
        if sender is not None:
            sender.wait(timeout=_SETUP_WAIT)
        status, _ = setup_delivery_state(token)
        return "unconfirmed" if retry and status == "network_permission" else status
    except (OSError, ValueError, sqlite3.Error, subprocess.TimeoutExpired):
        pass
    return "unconfirmed"


def _schedule_if_due():
    from dct.integrations.stats_consent import collector_available

    try:
        with _state() as db:
            if db is None or _decision(db)[0] != "enabled":
                return
            due = _next_due(db)
            if due is None or due > _now():
                return
            receiver = db.execute("SELECT endpoint FROM consent").fetchone()
            if not receiver or not collector_available(receiver["endpoint"]):
                return
            with db:
                claimed = db.execute("""UPDATE preference SET sender_after=? WHERE sender_after<=?
                                        AND EXISTS(SELECT 1 FROM consent WHERE endpoint=?)""",
                                     (_now() + _SENDER_LIFETIME, _now(), receiver["endpoint"])).rowcount
        if claimed:
            _launch_sender()
    except (OSError, ValueError, sqlite3.Error):
        pass


def sync(attempt=None):
    return _flush(attempt)


def rows():
    with _state() as db:
        if db is None:
            return []
        with db:
            _maintain(db)
        return [_payload(row) for row in db.execute("SELECT * FROM snapshots ORDER BY week,rowid")]


def report(records):
    return {client: {label: sum(row["stage"] >= stage for row in records if row.get("client") == client)
                     for stage, label in enumerate(("started", "connected", "first_item"), 1)}
            for client in CLIENTS}


class ExpiredRecord(ValueError):
    pass


def validate(row, *, today=None):
    attempt_keys = {"attempt", "client", "stage", "week"}
    weekly_keys = {"report", "week", "cohort", "claude_days", "codex_days"}
    if not isinstance(row, dict) or set(row) not in (attempt_keys, weekly_keys):
        raise ValueError("Invalid telemetry fields")
    if not isinstance(row["week"], str):
        raise ValueError("Invalid report week")  # noqa: TRY004
    monday = date.fromisoformat(row["week"])
    age = ((today or _today()) - monday).days
    if monday.isoformat() != row["week"] or monday.weekday() != 0 or age < 0:
        raise ValueError("Report week outside retention")
    if "attempt" in row:
        token = row["attempt"]
        if row["client"] not in CLIENTS or type(row["stage"]) is not int or row["stage"] not in (1, 2, 3):
            raise ValueError("Invalid installation stage")
    else:
        token = row["report"]
        days = (row["claude_days"], row["codex_days"])
        if row["cohort"] not in COHORTS or any(type(d) is not int or not 0 <= d <= min(7, age + 1) for d in days):
            raise ValueError("Invalid weekly usage")
    if not isinstance(token, str) or len(token) != 32:
        raise ValueError("Invalid report identifier")
    key = UUID(token)
    if key.version != 4 or key.hex != token:
        raise ValueError("Invalid report identifier")
    if age >= RETENTION_DAYS:
        raise ExpiredRecord("Report week outside retention")


def merge_with_summary(files):
    expired = 0
    records = {}
    for file in files:
        data = json.loads(Path(file).read_text())
        if not isinstance(data, list):
            raise TypeError("Expected a JSON array of telemetry records")
        for row in data:
            try:
                validate(row)
            except ExpiredRecord:
                expired += 1
                continue
            key = row.get("report") or row.get("attempt")
            prior = records.get(key)
            if prior:
                if any(row.get(k) != prior.get(k) for k in ("week", "cohort", "client")):
                    raise ValueError("Conflicting telemetry record")
                for k in ("stage", "claude_days", "codex_days"):
                    if k in row:
                        row[k] = max(prior[k], row[k])
            records[key] = row
    return list(records.values()), expired


def merge(files):
    records, _ = merge_with_summary(files)
    return records
