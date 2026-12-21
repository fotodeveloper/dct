import json
import re
import sqlite3
import sys
from datetime import UTC, date, datetime, timedelta

import pytest

from dct import cli, install_collector, privacy
from dct import install_stats as stats
from dct.integrations import consent_ui
from dct.integrations import stats_consent as consent


@pytest.fixture
def local(monkeypatch, tmp_path):
    day = [date(2026, 12, 14)]
    monkeypatch.setenv("DCT_STATS_DIR", str(tmp_path / "stats"))
    monkeypatch.delenv(consent.PILOT_ENV, raising=False)
    monkeypatch.setattr(consent, "human_terminal", lambda: True)
    monkeypatch.setattr(consent_ui, "language", lambda: "pl")
    monkeypatch.setattr(stats, "_utcnow", lambda: datetime.combine(day[0], datetime.min.time(), UTC))
    monkeypatch.setattr(stats, "_launch_sender", lambda: None)
    monkeypatch.setattr(install_collector, "post", lambda *_: pytest.fail("unwanted delivery"))
    return day


def replies(monkeypatch, *values):
    answers = iter(values)
    monkeypatch.setattr("builtins.input", lambda _: next(answers))


def test_identity_only_in_policy_and_back_never_grants_consent(local, monkeypatch, capsys):
    answers = iter(["s", "p", "<", "<", "tak"])

    def respond(prompt):
        text = capsys.readouterr().out
        assert not stats.enabled() and not stats.rows()
        answer = next(answers)
        if "RODO" in text:
            assert privacy.controller() in text and privacy.CONTACT in text
            assert "dct privacy" in text and "[<]" in prompt
        else:
            assert privacy.controller() not in text and privacy.CONTACT not in text
        assert ("[P]" in prompt) == ("Cloudflare" in text and "RODO" not in text)
        return answer

    monkeypatch.setattr("builtins.input", respond)
    consent.configure(None, None, ("codex",))
    assert list(answers) == []
    assert stats.enabled()
    receipt = stats.consent_receipt()
    assert receipt["locale"] == "pl" and receipt["method"] == "terminal"
    assert receipt["scope"] == "public-" + privacy.SCOPE and receipt["notice"] == privacy.VERSION
    assert receipt["granted_at"] and receipt["endpoint"] == consent.DEFAULT_STATS_ENDPOINT
    assert set(stats.rows()[0]) == {"week", "client", "attempt", "stage"}
    stats.disable()
    assert stats.consent_receipt() is None and not stats.rows()


@pytest.mark.parametrize("last", ["   ", "n", "later", EOFError, KeyboardInterrupt])
def test_interrupt_and_invalid_input_do_not_grant_consent(local, last, monkeypatch):
    answers = iter(["s", last])

    def respond(_):
        value = next(answers)
        if isinstance(value, str):
            return value
        raise value

    monkeypatch.setattr("builtins.input", respond)
    consent.terminal_consent()
    assert not stats.enabled() and not stats.rows()


def test_explicit_flag_cannot_grant_official_consent_without_human(local, monkeypatch):
    monkeypatch.setattr(consent, "human_terminal", lambda: False)
    monkeypatch.setattr("builtins.input", lambda _: pytest.fail("unwanted prompt"))
    consent.configure(True, None, ("codex",))
    assert not stats.enabled() and not stats.rows()


def test_scope_change_blocks_all_capture_and_old_queue_until_new_choice(local, monkeypatch):
    replies(monkeypatch, "s", "t")
    consent.configure(None, None, ("codex",))
    key = stats.current("codex")
    stats.activity("codex")
    before = stats.rows()
    monkeypatch.setattr(privacy, "VERSION", "reworded")
    assert stats.enabled()
    monkeypatch.setattr(privacy, "SCOPE", "changed")
    monkeypatch.setattr(stats, "_launch_sender", lambda: pytest.fail("obsolete consent"))
    assert not stats.enabled() and stats.current("codex") is None
    stats.reached(key, 3)
    stats.activity("claude")
    assert stats.rows() == before
    local[0] += timedelta(days=7)
    stats.activity("cli")
    stats._schedule_if_due()
    assert not stats.sync().delivered and stats.rows() == before
    replies(monkeypatch, "t")
    consent.configure(None, None, (), passive=True)
    assert stats.enabled() and not stats.rows()
    assert stats.consent_receipt()["scope"] == "public-changed"


def test_scope_change_never_reprompts_refusal(local, monkeypatch):
    replies(monkeypatch, "n")
    consent.configure(None, None, ())
    monkeypatch.setattr(privacy, "SCOPE", "changed")
    consent.configure(None, None, (), passive=True)
    assert stats.consent_status() == "declined"


def test_notice_offline_never_touches_storage_or_network(local, monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["dct", "privacy", "--lang", "pl"])
    monkeypatch.setattr(cli, "bootstrap_engine", lambda: pytest.fail("database"))
    monkeypatch.setattr(cli, "load_config", lambda: pytest.fail("update probe"))
    cli.main()
    out = capsys.readouterr().out
    for part in (privacy.CONTACT, privacy.controller(), "30", "180", "bezterminowo", "31", "7", "RODO", "PyPI", "dct install-stats off"):
        assert part in out
    assert not stats._path().exists()


def test_version_five_has_no_assumed_consent(local, monkeypatch):
    replies(monkeypatch, "s", "t")
    consent.configure(None, None, ("claude",))
    with sqlite3.connect(stats._path()) as db:
        db.executescript("""
            ALTER TABLE consent RENAME TO new_consent;
            CREATE TABLE consent(singleton INTEGER PRIMARY KEY, endpoint TEXT NOT NULL, last_week TEXT);
            INSERT INTO consent SELECT singleton,endpoint,last_week FROM new_consent;
            DROP TABLE new_consent;
            ALTER TABLE snapshots DROP COLUMN milestone_until;
            ALTER TABLE snapshots DROP COLUMN setup_token;
            ALTER TABLE snapshots DROP COLUMN retry_until;
            ALTER TABLE snapshots DROP COLUMN offered_day;
            ALTER TABLE snapshots DROP COLUMN offered_revision;
            ALTER TABLE snapshots DROP COLUMN offered_claude;
            ALTER TABLE snapshots DROP COLUMN offered_codex;
            PRAGMA user_version=5;
        """)
    local[0] += timedelta(days=7)
    for _ in range(3):
        assert stats.consent_status() == "renewal"
        assert not stats.sync().delivered
    replies(monkeypatch, "n")
    consent.configure(None, None, (), passive=True)
    assert stats.consent_status() == "declined" and not stats.rows()


def test_policy_is_complete_in_every_dialog_language():
    assert privacy.languages().keys() == consent_ui._catalog().keys()
    for lang, words in privacy.languages().items():
        assert words.keys() == privacy.languages()["en"].keys()
        assert words["title"].strip() and words["updated"].strip()
        assert [section["key"] for section in words["sections"]] == [
            "controller", "purpose", "collection", "exclusions", "identifiers", "delivery",
            "network_address", "retention", "providers", "basis", "controls", "rights",
            "correspondence", "connections",
        ]
        for section in words["sections"]:
            assert section["title"].strip() and section["lines"] and all(line.strip() for line in section["lines"])
        for section in words["sections"]:
            count = {"collection": 7, "exclusions": 9, "retention": 4, "providers": 2,
                     "basis": 4, "controls": 5, "rights": 8}.get(section["key"], 0)
            assert sum(line.startswith("- ") for line in section["lines"]) == count, (lang, section["key"])
        delivery = " ".join(words["sections"][5]["lines"])
        assert "168" in delivery and "7" in delivery, lang
        for key in ("milestones", "setup_info"):
            assert "7" in consent_ui._catalog()[lang][key], (lang, key)
        text = privacy.notice(lang)
        assert re.findall(r"^(\d+)\. ", text, re.MULTILINE) == [str(i) for i in range(1, 15)], lang
        assert text.index(privacy.ENDPOINT) > text.index("6. ")
        assert "[update]\ncheck = false" in text
        for command in ("export", "receipt", "consent", "off"):
            assert f"dct install-stats {command}" in text
        flat = " ".join(text.split())
        for field in (privacy.controller(), privacy.CONTACT, privacy.ENDPOINT, "Cloudflare",
                      "Google Workspace", "Data Privacy Framework", "PyPI", "GitHub", "Claude Code",
                      "Codex", "24", "30", "180", "31", "7", "[update]",
                      "check = false", "dct install-stats receipt", "dct install-stats off"):
            assert field in flat, (lang, field)


def test_receipt_is_local_and_custom_disclosure_is_separate(local, monkeypatch, capsys):
    target = "https://example.org/attempts"
    consent.configure(True, target, ("codex",))
    shown = capsys.readouterr().out
    assert target in shown and privacy.controller() not in shown and "Cloudflare" not in shown
    monkeypatch.setattr(sys, "argv", ["dct", "install-stats", "receipt"])
    cli.main()
    receipt = json.loads(capsys.readouterr().out)
    assert receipt["method"] == "flag" and receipt["endpoint"] == target
    assert set(receipt).isdisjoint(stats.rows()[0])


def test_renewal_offer_once_after_interrupt_and_manual_resume(local, monkeypatch):
    replies(monkeypatch, "t")
    consent.configure(None, None, ())
    monkeypatch.setattr(privacy, "SCOPE", "next")
    replies(monkeypatch, "later")
    consent.configure(None, None, (), passive=True)
    consent.configure(None, None, (), passive=True)
    assert stats.consent_status() == "renewal"
    replies(monkeypatch, "s", "t")
    consent.terminal_consent()
    assert stats.enabled()


def test_pilot_permission_does_not_authorize_public_rollout(local, monkeypatch):
    with monkeypatch.context() as pilot:
        pilot.setattr(consent, "OFFICIAL_COLLECTOR_READY", False)
        pilot.setenv(consent.PILOT_ENV, consent.DEFAULT_STATS_ENDPOINT)
        replies(pilot, "s", "t")
        consent.configure(None, None, ("claude",))
        assert stats.enabled() and stats.consent_receipt()["scope"] == privacy.SCOPE
    assert stats.consent_status() == "renewal"
    local[0] += timedelta(days=7)
    assert stats.sync().renewal


@pytest.mark.parametrize("target", ["https://STATS.dctools.dev./attempts", "https://stats.dctools.dev:443/attempts"])
def test_official_host_variants_require_a_terminal(local, monkeypatch, target):
    monkeypatch.setattr(consent, "OFFICIAL_COLLECTOR_READY", True)
    monkeypatch.setattr(consent, "human_terminal", lambda: False)
    consent.configure(True, target, ())
    assert not stats.enabled()


@pytest.mark.parametrize("lang,weekday", [
    ("pl", "poniedział"), ("en", "monday"), ("de", "montag"), ("fr", "lundi"),
    ("es", "lunes"), ("pt", "segunda-feira"), ("it", "lunedì"), ("uk", "понеділ"),
    ("ja", "月曜"), ("ko", "월요일"), ("zh", "星期一"),
])
def test_plain_language_notice_and_custom_receiver(lang, weekday, capsys):
    text = privacy.notice(lang)
    dialog = consent_ui._catalog()[lang]
    assert weekday not in text.casefold() and "周一" not in text
    assert "D1" not in text
    assert all(value in text for value in ("Cloudflare", "Google Workspace", "IP", "30", "180"))
    consent_ui.details(dialog, "https://example.org/attempts", False, full=True)
    custom = " ".join(capsys.readouterr().out.split())
    assert "IP" in custom and "30" in custom
    assert "Cloudflare" not in custom and "Google Workspace" not in custom
    assert "180" not in custom and weekday not in custom.casefold()


def test_closed_week_consent_never_enables_immediate_updates(local, monkeypatch):
    assert privacy.SCOPE != "usage-1"
    with monkeypatch.context() as old:
        old.setattr(privacy, "SCOPE", "usage-1")
        replies(old, "s", "t")
        consent.configure(None, None, ("codex",))
        stats.activity("codex")
    with sqlite3.connect(stats._path()) as db:
        db.executescript("""
            ALTER TABLE snapshots DROP COLUMN milestone_until;
            ALTER TABLE snapshots DROP COLUMN setup_token;
            ALTER TABLE snapshots DROP COLUMN retry_until;
            ALTER TABLE snapshots DROP COLUMN offered_day;
            ALTER TABLE snapshots DROP COLUMN offered_revision;
            ALTER TABLE snapshots DROP COLUMN offered_claude;
            ALTER TABLE snapshots DROP COLUMN offered_codex;
            PRAGMA user_version=6;
        """)
    assert len(stats.rows()) == 2
    for _ in range(3):
        assert stats.sync().renewal and not stats.enabled()
    replies(monkeypatch, "s", "t")
    consent.configure(None, None, (), passive=True)
    assert stats.enabled() and not stats.rows()
    assert stats.consent_receipt()["scope"] == "public-" + privacy.SCOPE
