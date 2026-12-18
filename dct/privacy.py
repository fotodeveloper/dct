"""Offline information for the DCT-operated statistics endpoint."""

import json
import textwrap
from functools import cache

from dct.assets import assets_dir

# Change SCOPE for material changes to the consent, VERSION for every notice revision.
SCOPE = "usage-2"
VERSION = "2026-12-17.4"
ENDPOINT = "https://stats.dctools.dev/attempts"
CONTACT = "privacy@dctools.dev"


@cache
def catalog():
    return json.loads((assets_dir() / "privacy.json").read_text(encoding="utf-8"))


def official(parts):
    return parts.hostname.lower().rstrip(".") == "stats.dctools.dev"


def controller():
    return catalog()["controller"]


def languages():
    return catalog()["languages"]


def sections(lang):
    fields = {
        "controller": controller(), "contact": CONTACT, "endpoint": ENDPOINT,
        "export": "dct install-stats export", "receipt": "dct install-stats receipt",
        "consent": "dct install-stats consent", "off": "dct install-stats off",
        "notice": "dct privacy", "update": "[update]\ncheck = false",
    }
    for number, section in enumerate(languages()[lang]["sections"], 1):
        yield f"{number}. {section['title']}", [line.format_map(fields) for line in section["lines"]]


def notice(lang):
    words = languages()[lang]
    output = [words["title"], f"{words['updated']}  |  {VERSION}"]
    for title, lines in sections(lang):
        output.extend(("", title, ""))
        for index, line in enumerate(lines):
            if index and not line.startswith("- "):
                output.append("")
            if line.startswith("[update]"):
                output.append(line)
            else:
                indent = "  " if line.startswith("- ") else ""
                output.append(textwrap.fill(line, width=76, break_long_words=False,
                                            break_on_hyphens=False, subsequent_indent=indent))
    return "\n".join(output)
