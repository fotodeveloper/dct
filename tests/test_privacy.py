import json
import re
import sqlite3
import sys
from datetime import UTC, date, datetime, timedelta
from string import Formatter

import pytest

from dct import cli, install_collector, privacy, update
from dct import install_stats as stats
from dct.integrations import consent_ui
from dct.integrations import stats_consent as consent

WINDOW_DAYS = stats._MILESTONE_WINDOW.days
WINDOW_HOURS = int(stats._MILESTONE_WINDOW.total_seconds() // 3600)
# Promises kept outside the client: server retention, provider log history and backup recovery.
SERVER_DAYS, PROVIDER_LOG_DAYS, BACKUP_DAYS = 180, 31, 7
NOTICE_NUMBERS = {stats.RETENTION_DAYS, WINDOW_DAYS, WINDOW_HOURS, SERVER_DAYS, PROVIDER_LOG_DAYS,
                  BACKUP_DAYS, update.TTL_SECONDS // 3600}


def numbers(text):
    """Whole numbers, so that 7 is never found inside 17 or 2027."""
    return {int(number) for number in re.findall(r"\d+", text)}


def policy_lines(lang, key):
    section, = [section for section in privacy.languages()[lang]["sections"] if section["key"] == key]
    return section["lines"]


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
    for part in (privacy.CONTACT, privacy.controller(), "bezterminowo", "RODO", "PyPI", "dct install-stats off"):
        assert part in out
    assert numbers(out) >= NOTICE_NUMBERS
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
            assert [name for line in section["lines"] for _, name, _, _ in Formatter().parse(line) if name] == [
                name for line in policy_lines("en", section["key"]) for _, name, _, _ in Formatter().parse(line) if name
            ], (lang, section["key"])
        text = privacy.notice(lang)
        assert re.findall(r"^(\d+)\. ", text, re.MULTILINE) == [str(i) for i in range(1, 15)], lang
        assert text.index(privacy.ENDPOINT) > text.index("6. ")
        assert "[update]\ncheck = false" in text
        for command in ("export", "receipt", "consent", "off"):
            assert f"dct install-stats {command}" in text
        flat = " ".join(text.split())
        for field in (privacy.controller(), privacy.CONTACT, privacy.ENDPOINT, "Cloudflare",
                      "Google Workspace", "Data Privacy Framework", "PyPI", "GitHub", "Claude Code",
                      "Codex", "[update]",
                      "check = false", "dct install-stats receipt", "dct install-stats off"):
            assert field in flat, (lang, field)
        assert numbers(flat) >= NOTICE_NUMBERS, lang


def test_promised_periods_change_only_with_a_new_notice():
    # Independent of the texts: changing either value needs a revised notice in every language.
    assert stats.RETENTION_DAYS == 30
    assert stats._MILESTONE_WINDOW == timedelta(days=7)


@pytest.mark.parametrize("lang", privacy.languages())
def test_stated_periods_match_the_code(lang):
    dialog = consent_ui._catalog()[lang]
    assert numbers(" ".join(policy_lines(lang, "delivery"))) >= {WINDOW_DAYS, WINDOW_HOURS}
    for key in ("milestones", "setup_info"):
        assert numbers(dialog[key]) == {WINDOW_DAYS}, key
    for key in ("device", "custom_keep"):
        assert numbers(dialog[key]) == {stats.RETENTION_DAYS}, key
    assert numbers(dialog["server"]) == {SERVER_DAYS}
    retention = policy_lines(lang, "retention")
    assert numbers(retention[0]) == {stats.RETENTION_DAYS} and numbers(retention[1]) == {SERVER_DAYS}
    assert numbers(" ".join(retention)) == {stats.RETENTION_DAYS, SERVER_DAYS, BACKUP_DAYS}


MONTHS = {
    "pl": "stycznia lutego marca kwietnia maja czerwca lipca sierpnia września października listopada grudnia",
    "en": "january february march april may june july august september october november december",
    "de": "januar februar märz april mai juni juli august september oktober november dezember",
    "fr": "janvier février mars avril mai juin juillet août septembre octobre novembre décembre",
    "es": "enero febrero marzo abril mayo junio julio agosto septiembre octubre noviembre diciembre",
    "pt": "janeiro fevereiro março abril maio junho julho agosto setembro outubro novembro dezembro",
    "it": "gennaio febbraio marzo aprile maggio giugno luglio agosto settembre ottobre novembre dicembre",
    "uk": "січня лютого березня квітня травня червня липня серпня вересня жовтня листопада грудня",
}


@pytest.mark.parametrize("lang", privacy.languages())
def test_displayed_date_is_the_date_of_the_revision(lang):
    updated = privacy.languages()[lang]["updated"].casefold()
    values = [int(number) for number in re.findall(r"\d+", updated)]
    if lang in MONTHS:
        day, year = sorted(values)
        month, = [number for number, name in enumerate(MONTHS[lang].split(), 1)
                  if name in re.findall(r"[^\W\d]+", updated)]
    else:
        year, month, day = values
    revised, _, revision = privacy.VERSION.partition(".")
    assert date(year, month, day) == date.fromisoformat(revised)
    assert int(revision) >= 1


def test_declined_profile_can_opt_in_again_only_in_a_personal_terminal(local, monkeypatch):
    monkeypatch.setattr(consent, "_unattended", lambda: False)
    monkeypatch.setattr(consent, "human_terminal", lambda: False)
    offer = consent.assistant_offer(("codex",))
    consent.record_assistant_answer(("codex",), "no", offer.review, {})
    assert consent.assistant_offer(("codex",)) is None
    with pytest.raises(ValueError, match="your own interactive terminal"):
        consent.terminal_consent()
    assert stats.consent_status() == "declined"
    monkeypatch.setattr(consent, "human_terminal", lambda: True)
    replies(monkeypatch, "t")
    consent.terminal_consent()
    assert stats.enabled()


@pytest.mark.parametrize("lang,terminal,history", [
    ("en", "terminal", "chat history"), ("pl", "terminal", "historii rozmowy"), ("de", "terminal", "chatverlauf"),
    ("fr", "terminal", "historique"), ("es", "terminal", "historial"), ("pt", "terminal", "histórico"),
    ("it", "terminal", "cronologia"), ("uk", "термінал", "історії"), ("ja", "ターミナル", "チャット履歴"),
    ("ko", "터미널", "대화 기록"), ("zh", "终端", "聊天记录"),
])
def test_policy_sends_a_changed_mind_to_a_personal_terminal(lang, terminal, history):
    lines = [line.casefold() for line in policy_lines(lang, "controls")]
    first_command = next(index for index, line in enumerate(lines) if line.startswith("- "))
    conversation = " ".join(lines[:first_command])
    assert history in conversation
    assert "{consent}" in conversation and terminal in conversation
    command, = [line for line in lines if line.startswith("- {consent}")]
    assert terminal in command


@pytest.mark.parametrize("lang", privacy.languages())
def test_command_list_has_uniform_punctuation(lang):
    commands = [line for line in policy_lines(lang, "controls") if line.startswith("- ")]
    assert len({line.endswith((".", "。")) for line in commands}) == 1


def test_portuguese_texts_keep_the_european_variant():
    text = " ".join([*consent_ui._catalog()["pt"].values(), *privacy.notice("pt").split()]).casefold()
    brazilian = r"\b(?:você|usuári\w+|banco de|registrar|conex\w+|controle)\b"
    # European Portuguese puts an article before a possessive: "o seu", "da sua", "aos seus".
    bare_possessive = r"\w*(?<![oaà])(?<![oaà]s) (?:seus?|suas?)\b"
    assert re.findall(brazilian, text) == []
    assert re.findall(bare_possessive, text) == []


def test_chinese_texts_use_one_form_of_address():
    assert "您" not in privacy.notice("zh") + "".join(consent_ui._catalog()["zh"].values())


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
    assert all(value in text for value in ("Cloudflare", "Google Workspace", "IP"))
    assert numbers(text) >= {stats.RETENTION_DAYS, SERVER_DAYS}
    consent_ui.details(dialog, "https://example.org/attempts", False, full=True)
    custom = " ".join(capsys.readouterr().out.split())
    assert "IP" in custom and stats.RETENTION_DAYS in numbers(custom)
    assert "Cloudflare" not in custom and "Google Workspace" not in custom
    assert SERVER_DAYS not in numbers(custom) and weekday not in custom.casefold()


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
