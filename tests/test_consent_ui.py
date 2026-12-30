import json
import sys
from string import Formatter
from types import SimpleNamespace

import pytest

from dct import install_stats, privacy
from dct.assets import assets_dir
from dct.integrations import consent_ui as ui
from dct.integrations import stats_consent as consent


@pytest.fixture
def locale_env(monkeypatch):
    for name in ("LANGUAGE", "LC_ALL", "LC_MESSAGES", "LANG"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(sys, "platform", "linux")
    return monkeypatch


@pytest.mark.parametrize("env,expected", [
    ({}, "en"),
    ({"LANG": "pl_PL.UTF-8"}, "pl"),
    ({"LC_ALL": "C.UTF-8", "LANG": "pl_PL"}, "en"),
    ({"LC_MESSAGES": "uk_UA", "LANG": "de_DE"}, "uk"),
    ({"LANGUAGE": "sv:pt_BR:it", "LANG": "fr"}, "pt"),
    ({"LANG": "zh-Hans-CN"}, "zh"),
    ({"LANG": "zz"}, "en"),
])
def test_message_locale(locale_env, env, expected):
    for key, value in env.items():
        locale_env.setenv(key, value)
    assert ui.language() == expected


def test_mac_preference_over_neutral_terminal_and_timeout(locale_env):
    locale_env.setattr(sys, "platform", "darwin")
    locale_env.setenv("LC_ALL", "C.UTF-8")
    locale_env.setattr(ui.subprocess, "run", lambda *a, **k: SimpleNamespace(stdout='(\n "pl-PL",\n "en-US"\n)'))
    assert ui.language() == "pl"

    def timeout(*a, **kw):
        raise ui.subprocess.TimeoutExpired(a[0], kw["timeout"])

    locale_env.setattr(ui.subprocess, "run", timeout)
    assert ui.language() == "en"


def test_windows_ui_language(locale_env):
    import ctypes
    locale_env.setattr(sys, "platform", "win32")
    kernel = SimpleNamespace(GetUserDefaultUILanguage=lambda: 0x0411)
    locale_env.setattr(ctypes, "windll", SimpleNamespace(kernel32=kernel), raising=False)
    assert ui.language() == "ja"


# Yes, No, Details, Privacy policy. The Ukrainian keys are Cyrillic.
LANGUAGES = {
    "en": "YNDP", "pl": "TNSP", "de": "JNDP", "fr": "ONDP", "es": "SNDP",
    "pt": "SNDP", "it": "SNDP", "uk": "ТНДП", "ja": "YNDP", "ko": "YNDP", "zh": "YNDP",
}
CUSTOM = "https://private.example/attempts"


def fields(text):
    return [name for _, name, _, _ in Formatter().parse(text) if name]


def test_language_catalog_is_complete():
    table = json.loads((assets_dir() / "consent-strings.json").read_text(encoding="utf-8"))
    assert set(table) == LANGUAGES.keys()
    for lang, words in table.items():
        assert words.keys() == table["en"].keys()
        assert all(value.strip() for value in words.values())
        assert len(set(LANGUAGES[lang])) == 4
        for key, value in words.items():
            assert fields(value) == fields(table["en"][key]), (lang, key)


@pytest.mark.parametrize("lang,keys", LANGUAGES.items())
def test_every_shortcut_comes_from_the_language_catalog(lang, keys):
    words = ui._catalog()[lang]
    assert [words[key].split(" ", 1)[0] for key in ("yes", "no", "details", "policy")] == list(keys)


@pytest.mark.parametrize("lang", LANGUAGES)
def test_distinct_later_shortcut_and_chat_label(lang, monkeypatch):
    words = ui._catalog()[lang]
    key, label = words["later"].split(" ", 1)
    assert key.casefold() not in set((LANGUAGES[lang] + "NYP<").casefold())
    question = ui.assistant_question(words, CUSTOM, False, False, "review")
    assert {"value": "later", "label": label} in question["options"]
    monkeypatch.setattr("builtins.input", lambda prompt: key.lower())
    assert ui.ask(words, CUSTOM, False) == "later"


@pytest.fixture
def offer(monkeypatch, tmp_path):
    monkeypatch.setattr(install_stats, "_launch_sender", lambda: None)
    monkeypatch.setenv("DCT_STATS_DIR", str(tmp_path / "stats"))
    monkeypatch.setenv(consent.PILOT_ENV, consent.DEFAULT_STATS_ENDPOINT)
    monkeypatch.setattr(consent, "human_terminal", lambda: True)


@pytest.mark.parametrize("lang,keys", LANGUAGES.items())
@pytest.mark.parametrize("page", ["summary", "details"])
@pytest.mark.parametrize("reply", ["", "yes", "no"])
def test_choice_on_either_screen(offer, lang, keys, page, reply, capsys, monkeypatch):
    monkeypatch.setattr(ui, "language", lambda: lang)
    words = ui.strings()
    policy = ui.assistant_question(words, consent.DEFAULT_STATS_ENDPOINT, True, False, "review")["policy_label"]
    prompts = []

    def answer(prompt):
        prompts.append(prompt)
        assert not install_stats.enabled() and not install_stats.rows()
        assert f"[{keys[0]} / Enter]" in prompt and f"[{keys[1]}]" in prompt
        text = capsys.readouterr().out
        assert privacy.controller() not in text and privacy.CONTACT not in text
        flat = " ".join(text.split())
        if len(prompts) == 1:
            assert f"[{keys[2]}]" in prompt and policy not in prompt
            for key in ("heading", "why", "setup", "usage", "clients", "excluded", "identifier", "no_ip", "revoke"):
                assert words[key] in flat
            for field in ("Cloudflare", "stats.dctools.dev", "UTC", words["random_ids"], words["cadence"]):
                assert field not in flat
            assert "Claude Code" in words["clients"] and "Codex" in words["clients"]
            assert len(text) < 580
            if page == "details":
                return keys[2].lower()
        else:
            # The assistant shows the same label without a keyboard shortcut.
            assert len(prompts) == 2 and f"[{keys[3]}] {policy}" in prompt and "[<]" in prompt
            for field in (words["cadence"], words["random_ids"], "Claude Code", "Codex", "Cloudflare",
                          "30", "180", "IP", "dct install-stats off", words["policy_hint"]):
                assert field in flat
            assert "stats.dctools.dev" not in text
            assert flat.index(words["policy_hint"]) > flat.index("dct install-stats off")
        return {"": "", "yes": keys[0].lower(), "no": keys[1].lower()}[reply]

    monkeypatch.setattr("builtins.input", answer)
    consent.configure(None, None, ("codex",))
    assert len(prompts) == (2 if page == "details" else 1)
    assert install_stats.consent_status() == ("declined" if reply == "no" else "enabled")
    assert len(install_stats.rows()) == int(reply != "no")


@pytest.mark.parametrize("lang,reply", [
    *((lang, keys[3].lower()) for lang, keys in LANGUAGES.items()),
    ("uk", " П "),
    # Latin P and the full label worked before the shortcut was localized.
    ("uk", "p"), ("uk", "P"), ("uk", "Політика конфіденційності"), ("en", "privacy policy"),
])
def test_policy_opens_from_details_without_a_decision(offer, lang, reply, capsys, monkeypatch):
    monkeypatch.setattr(ui, "language", lambda: lang)
    keys = LANGUAGES[lang]
    replies = iter([keys[2], reply, "<", "<", keys[1]])
    policy_shown = []

    def answer(_):
        policy_shown.append(privacy.CONTACT in capsys.readouterr().out)
        assert install_stats.consent_status() == "unknown"
        return next(replies)

    monkeypatch.setattr("builtins.input", answer)
    consent.terminal_consent()
    assert policy_shown == [False, False, True, False, False]
    assert install_stats.consent_status() == "declined"


@pytest.mark.parametrize("lang", ["pl", "uk"])
@pytest.mark.parametrize("endpoint,page", [(None, "summary"), (CUSTOM, "details")])
def test_policy_shortcut_where_it_is_not_offered_makes_no_choice(offer, lang, endpoint, page, capsys, monkeypatch):
    monkeypatch.setattr(ui, "language", lambda: lang)
    keys = LANGUAGES[lang]
    replies = iter([keys[2], keys[3]] if page == "details" else [keys[3]])
    monkeypatch.setattr("builtins.input", lambda _: next(replies))
    consent.terminal_consent(endpoint)
    assert list(replies) == []
    assert privacy.CONTACT not in capsys.readouterr().out
    assert install_stats.consent_status() == "unknown" and not install_stats.rows()


@pytest.mark.parametrize("lang,weekly", [
    ("en", "weekly"), ("pl", "tygodn"), ("de", "wochen"), ("fr", "hebdomadaire"), ("es", "semana"),
    ("pt", "semana"), ("it", "settiman"), ("uk", "тижн"), ("ja", "週"), ("ko", "주간"), ("zh", "周"),
])
def test_custom_receiver_address_covers_installation_reports(offer, lang, weekly, capsys, monkeypatch):
    monkeypatch.setattr(ui, "language", lambda: lang)
    monkeypatch.setattr("builtins.input", lambda _: "yes")
    consent.configure(None, CUSTOM, ("codex",))
    # The first report for this address is about the installation, not a week of use.
    report, = install_stats.rows()
    assert report["stage"] == 1 and install_stats.consent_receipt()["endpoint"] == CUSTOM
    disclosure, = [part for part in capsys.readouterr().out.split("\n\n") if CUSTOM in part]
    assert weekly not in disclosure.casefold()


# A profile starts as "first" after every new consent, even if DCT was used before
# (test_revocation_endpoint_change_and_reenable), so the text describes measurement.
@pytest.mark.parametrize("lang,measured", [
    ("en", "measured"), ("pl", "pomiar"), ("de", "mess"), ("fr", "mesur"), ("es", "medi"),
    ("pt", "medi"), ("it", "misura"), ("uk", "вимір"), ("ja", "計測"), ("ko", "측정"), ("zh", "统计周"),
])
def test_first_week_is_described_as_the_first_measured_week(lang, measured):
    dialog = ui._catalog()[lang]
    collection, = [section for section in privacy.languages()[lang]["sections"] if section["key"] == "collection"]
    policy = [line for line in collection["lines"] if line.startswith("- ")][-1]
    for text in (dialog["returns"], dialog["usage_info"], policy):
        assert measured in text.casefold(), text


def test_polish_details_match_the_recorded_stage_and_cohorts(offer, monkeypatch):
    monkeypatch.setattr(ui, "language", lambda: "pl")
    monkeypatch.setattr("builtins.input", lambda _: "tak")
    consent.configure(None, None, ("codex",))
    report, = install_stats.rows()
    assert report["stage"] == 1  # Setup has started. Nothing has succeeded yet.
    words = ui.strings()
    assert "rozpoczęto" in words["milestones"] and "udało" not in words["milestones"]
    assert "z rzędu" in words["returns"] and "regularnie" not in words["returns"]


def test_polish_details_custom_endpoint_then_decline(offer, capsys, monkeypatch):
    monkeypatch.setattr(ui, "language", lambda: "pl")
    replies = iter(["szczegóły", "n"])
    monkeypatch.setattr("builtins.input", lambda _: next(replies))
    consent.terminal_consent("https://private.example/attempts")
    text = " ".join(capsys.readouterr().out.split())
    assert "https://private.example/attempts" in text and "operator" in text and "czas połączenia" in text
    assert "Cloudflare" not in text and "stats.dctools.dev" not in text and "w bazie statystyk" not in text
    assert install_stats.consent_status() == "declined"


def test_newer_decision_during_details_wins(offer, monkeypatch):
    monkeypatch.setattr(ui, "language", lambda: "pl")
    answers = iter(["s", "tak"])

    def answer(_):
        reply = next(answers)
        if reply == "s":
            install_stats.disable()
        return reply

    monkeypatch.setattr("builtins.input", answer)
    consent.terminal_consent()
    assert install_stats.consent_status() == "declined"


def test_ascii_terminal_falls_back_to_readable_english(offer, monkeypatch):
    import io
    stream = io.TextIOWrapper(io.BytesIO(), encoding="ascii")
    monkeypatch.setattr(sys, "stdout", stream)
    monkeypatch.setattr(ui, "language", lambda: "pl")
    replies = iter(["d", "n"])
    monkeypatch.setattr("builtins.input", lambda _: next(replies))
    consent.terminal_consent()
    stream.flush()
    output = stream.buffer.getvalue().decode("ascii")
    assert "Cloudflare" in output and "dct install-stats off" in output
    assert install_stats.consent_status() == "declined"


def test_explicit_statistics_still_requires_personal_confirmation(offer, monkeypatch, capsys):
    monkeypatch.setattr(ui, "language", lambda: "pl")
    replies = iter(["n"])
    monkeypatch.setattr("builtins.input", lambda _: next(replies))
    consent.configure(True, None, ("codex",))
    output = capsys.readouterr().out
    assert ui.strings()["heading"] in output and "Cloudflare" not in output
    assert install_stats.consent_status() == "declined"
