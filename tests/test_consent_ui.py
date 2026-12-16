import json
import sys
from types import SimpleNamespace

import pytest

from dct import install_stats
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


LANGUAGES = {
    "en": "YND", "pl": "TNS", "de": "JND", "fr": "OND", "es": "SND",
    "pt": "SND", "it": "SND", "uk": "ТНД", "ja": "YND", "ko": "YND", "zh": "YND",
}


def test_language_catalog_is_complete():
    table = json.loads((assets_dir() / "consent-strings.json").read_text(encoding="utf-8"))
    assert set(table) == LANGUAGES.keys()
    for lang, words in table.items():
        assert words.keys() == table["en"].keys()
        assert all(value.strip() for value in words.values())
        assert len(set(LANGUAGES[lang])) == 3


@pytest.fixture
def offer(monkeypatch, tmp_path):
    monkeypatch.setenv("DCT_STATS_DIR", str(tmp_path / "stats"))
    monkeypatch.setenv(consent.PILOT_ENV, consent.DEFAULT_STATS_ENDPOINT)
    monkeypatch.setattr(consent, "human_terminal", lambda: True)


@pytest.mark.parametrize("lang,keys", LANGUAGES.items())
@pytest.mark.parametrize("accept", [False, True])
def test_details_repeat_without_consent(offer, lang, keys, accept, capsys, monkeypatch):
    monkeypatch.setattr(ui, "language", lambda: lang)
    prompts = []

    def answer(prompt):
        prompts.append(prompt)
        assert not install_stats.enabled() and not install_stats.rows()
        assert all(f"[{key}]" in prompt for key in keys)
        text = capsys.readouterr().out
        if len(prompts) == 1:
            assert "Cloudflare" in text and "stats.dctools.dev" in text and "IP" in text
            assert "Claude Code" in text and "Codex" in text and "UTC" not in text
            assert ui.strings()["random_ids"] in " ".join(text.split())
            if lang == "pl":
                assert "Czy DCT przydaje Ci się" in text and "dobrowolnych" in text
                assert "trafiają na stats.dctools.dev" in text
                assert "własny losowy identyfikator" in " ".join(text.split())
        else:
            assert ui.strings()["retry"] in " ".join(text.split())
            for field in ("MCP", "UTC", "30", "31", "Cloudflare", "dct install-stats off",
                          consent.DEFAULT_STATS_ENDPOINT):
                assert field in text
        if len(prompts) < 3:
            return keys[2].lower()
        return keys[0].lower() if accept else keys[1]

    monkeypatch.setattr("builtins.input", answer)
    consent.configure(None, None, ("codex",))
    assert len(prompts) == 3
    assert install_stats.consent_status() == ("enabled" if accept else "declined")
    assert len(install_stats.rows()) == int(accept)


def test_polish_details_custom_endpoint_then_default_no(offer, capsys, monkeypatch):
    monkeypatch.setattr(ui, "language", lambda: "pl")
    replies = iter(["szczegóły", ""])
    monkeypatch.setattr("builtins.input", lambda _: next(replies))
    consent.terminal_consent("https://private.example/attempts")
    text = capsys.readouterr().out
    assert "https://private.example/attempts" in text and "operator" in text and "UTC" in text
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
    replies = iter(["d", ""])
    monkeypatch.setattr("builtins.input", lambda _: next(replies))
    consent.terminal_consent()
    stream.flush()
    output = stream.buffer.getvalue().decode("ascii")
    assert "Weekly reports" in output and "dct install-stats off" in output
    assert install_stats.consent_status() == "declined"


def test_explicit_statistics_discloses_without_prompt(offer, monkeypatch, capsys):
    monkeypatch.setattr(ui, "language", lambda: "pl")
    monkeypatch.setattr("builtins.input", lambda _: pytest.fail("unwanted prompt"))
    consent.configure(True, None, ("codex",))
    output = capsys.readouterr().out
    assert "UTC" in output and "Cloudflare" in output and consent.DEFAULT_STATS_ENDPOINT in output
    assert "Czy zgodzisz" not in output and install_stats.enabled()
