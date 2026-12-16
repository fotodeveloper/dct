"""Local language selection and presentation for the consent dialog."""

import json
import locale
import os
import re
import subprocess
import sys
import textwrap
from functools import cache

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


def _paragraphs(*lines):
    for line in lines:
        wrapped = textwrap.fill(line, width=76, break_long_words=False, break_on_hyphens=False)
        print(wrapped.replace("\u00a0", " "))


def preview(words, endpoint, official):
    print(words["heading"], end="\n\n")
    _paragraphs(words["why"])
    print("\n" + words["question"] + "\n")
    marks = "✓✗" if _printable("✓✗") else "+-"
    for key in ("setup", "usage", "clients"):
        print(f"  {marks[0]} {words[key]}")
    print()
    excluded = ("excluded", "identifier", "no_ip") if official else ("excluded", "identifier")
    for key in excluded:
        print(f"  {marks[1]} {words[key]}")
    print()
    _paragraphs(words["random_ids"],
                words["destination"].format(destination="stats.dctools.dev" if official else endpoint),
                words["logging" if official else "custom"])
    print("\n" + words["revoke"] + "\n")


def details(words, endpoint, official):
    separator = "·" if _printable("·") else "-"
    print(f"\n{words['details'].split(' ', 1)[1]} {separator} {endpoint}")
    policies = ("retention", "provider") if official else ("operator",)
    for key in ("setup_info", "usage_info", "counts", "timing", "retry", "privacy", *policies):
        print()
        _paragraphs(words[key])
    print()
    # Keep the revocation command copyable across line wraps.
    _paragraphs(words["off"].format(off="dct\u00a0install-stats\u00a0off"))
    print()


def ask(words, endpoint, official):
    choices = [words[key].split(" ", 1) for key in ("yes", "no", "details")]
    labels = [f"[{key}] {label}" for key, label in choices]
    labels[1] += f" ({words['default']})"
    prompt = "    ".join(labels) + "  "
    answers = {"": False, "n": False, "no": False, "y": True, "yes": True}
    for choice, tokens in zip((True, False, "details"), choices, strict=True):
        for token in tokens:
            answers[token.casefold()] = choice
    while True:
        action = answers.get(input(prompt).strip().casefold())
        if action != "details":
            return action
        details(words, endpoint, official)
