"""Local language selection and presentation for the consent dialog."""

import io
import json
import locale
import os
import re
import subprocess
import sys
import textwrap
from contextlib import redirect_stdout
from functools import cache

from dct import privacy
from dct.assets import assets_dir


def _preferences():
    if sys.platform == "darwin":
        try:
            result = subprocess.run(
                ["/usr/bin/defaults", "read", "-g", "AppleLanguages"],
                capture_output=True, check=True, text=True, timeout=1,
            )
            yield from re.findall(r"[a-zA-Z][a-zA-Z0-9_-]*", result.stdout)
        except (OSError, UnicodeError, subprocess.SubprocessError):
            pass
    elif sys.platform == "win32":
        try:
            import ctypes
            yield locale.windows_locale.get(ctypes.windll.kernel32.GetUserDefaultUILanguage(), "")
        except (AttributeError, OSError):
            pass
    messages = os.getenv("LC_ALL") or os.getenv("LC_MESSAGES") or os.getenv("LANG") or ""
    if messages.split(".")[0] in ("C", "POSIX"):
        return
    yield from os.getenv("LANGUAGE", "").split(":")
    yield messages


def language():
    for preference in _preferences():
        code = re.split(r"[-_.@]", preference.strip(), maxsplit=1)[0].lower()
        if code in _catalog():
            return code
    return "en"


@cache
def _catalog():
    return json.loads((assets_dir() / "consent-strings.json").read_text(encoding="utf-8"))


def _printable(value):
    try:
        value.encode(getattr(sys.stdout, "encoding", None) or "utf-8")
        return True
    except (UnicodeEncodeError, LookupError):
        return False


def strings():
    words = _catalog()[language()]
    return words if _printable("".join(words.values())) else _catalog()["en"]


def language_code(words):
    return next(lang for lang, entry in _catalog().items() if entry is words)


def _display(text):
    if not _printable(text):
        text = text.replace("ł", "l")
    print(text)


def show_notice(lang=None):
    lang = lang or language_code(strings())
    if lang not in privacy.languages():
        raise SystemExit("Available languages: " + ", ".join(privacy.languages()))
    text = privacy.notice(lang)
    if not _printable(text.replace("ł", "l")):
        text = privacy.notice("en")
    _display(text)


def _paragraphs(*lines):
    for line in lines:
        wrapped = textwrap.fill(line, width=76, break_long_words=False, break_on_hyphens=False)
        print(wrapped.replace("\u00a0", " "))


def preview(words, endpoint, official):
    print(words["heading"], end="\n\n")
    _paragraphs(words["why"])
    print()
    marks = "✓✗" if _printable("✓✗") else "+-"
    for key in ("setup", "usage", "clients"):
        print(f"  {marks[0]} {words[key]}")
    print()
    excluded = ("excluded", "identifier", "no_ip") if official else ("excluded", "identifier")
    for key in excluded:
        print(f"  {marks[1]} {words[key]}")
    if not official:
        print()
        _paragraphs(words["destination"].format(destination=endpoint), words["custom"])
    print("\n" + words["revoke"] + "\n")


def _bullets(words, keys):
    for key in keys:
        print(textwrap.fill(words[key], width=76, initial_indent="  • " if _printable("•") else "  - ",
                            subsequent_indent="    ", break_long_words=False, break_on_hyphens=False))


def details(words, endpoint, official, *, full=False):
    if full and official:
        show_notice(language_code(words))
        return
    print("\n" + words["detail_title"] + "\n")
    if not official:
        print(endpoint)
    if full:
        for key in ("setup_info", "usage_info", "counts", "timing", "retry", "work_q", "work",
                    "privacy", "custom_ip", "custom_keep"):
            _paragraphs(words[key])
            print()
        _paragraphs(words["off"].format(off="dct\u00a0install-stats\u00a0off"))
        print()
        return
    _paragraphs(words["boundary"])
    print("\n" + words["what_q"] + "\n")
    _bullets(words, ("milestones", "days", "returns"))
    for title, answers in (
        ("identify_q", ("random_ids", "no_stable")),
        ("when_q", ("cadence",)),
        ("ip_q", ("ip" if official else "custom_ip",)),
    ):
        print("\n" + words[title] + "\n")
        _paragraphs(*(words[key] for key in answers))
    print("\n" + words["retention_q"] + "\n")
    if official:
        _bullets(words, ("device", "server", "totals"))
        print()
        _paragraphs(words["origin"])
    else:
        _paragraphs(words["custom_keep"])
    print("\n" + words["off_q"] + "\n")
    _paragraphs(words["control"].format(off="dct\u00a0install-stats\u00a0off"))
    if official:
        print()
        _paragraphs(words["policy_hint"])
    print()


def assistant_question(words, endpoint, official, renewal, review):
    with redirect_stdout(io.StringIO()) as summary:
        if renewal:
            print(words["renewal"])
        preview(words, endpoint, official)
    with redirect_stdout(io.StringIO()) as more:
        details(words, endpoint, official)
    question = {
        "field": "statistics", "review": review, "prompt": words["confirm"],
        "summary": summary.getvalue().strip(), "details": more.getvalue().strip(),
        "options": [{"value": key, "label": words[key].split(" ", 1)[1]}
                    for key in ("yes", "no", "later", "details")],
    }
    if official:
        question.update(policy=["dct", "privacy", "--lang", language_code(words)],
                        policy_label=words["policy"].split(" ", 1)[1])
    return question


class Back(Exception):
    """Return to the previous prompt without accepting or declining."""


def ask(words, endpoint, official, navigation=None, *, allow_later=True):
    yes, no, more, policy = [words[key].split(" ", 1) for key in ("yes", "no", "details", "policy")]
    labels = [f"[{yes[0]} / Enter] {yes[1]}", f"[{no[0]}] {no[1]}"]
    answers = {"n": False, "no": False, "y": True, "yes": True}
    if allow_later:
        key, label = words["later"].split(" ", 1)
        labels.append(f"[{key}] {label}")
        answers.update({key.casefold(): "later", label.casefold(): "later", "later": "later"})
    for choice, tokens in ((True, yes), (False, no), ("details", more)):
        for token in tokens:
            answers[token.casefold()] = choice
    # Latin P stays valid in every language, like the English yes and no.
    policy_replies = {"p", *(token.casefold() for token in policy)}
    page = "summary"
    while True:
        buttons = labels.copy()
        if page == "summary":
            buttons.append(f"[{more[0]}] {more[1]}")
        elif page == "details" and official:
            buttons.append(f"[{policy[0]}] {policy[1]}")
        can_go_back = page != "summary" or (navigation and navigation["back"])
        if can_go_back:
            buttons.append(f"[<] {words['back']}")
        if page != "summary":
            print(words["confirm"])
        raw = input("    ".join(buttons) + "  ")
        if raw == "":
            return True
        reply = raw.strip().casefold()
        if can_go_back and reply in ("<", "back", words["back"].casefold()):
            if page == "summary":
                raise Back
            if page == "policy":
                page = "details"
                details(words, endpoint, official)
            else:
                page = "summary"
                preview(words, endpoint, official)
            continue
        if page == "details" and official and reply in policy_replies:
            show_notice(language_code(words))
            page = "policy"
            continue
        action = answers.get(reply)
        if action == "details":
            details(words, endpoint, official)
            page = "details"
            continue
        if action is None and navigation:
            print(words["invalid"])
            continue
        return action
