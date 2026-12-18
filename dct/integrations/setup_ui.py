"""Language and navigation shared by the terminal setup steps."""

import json
import sys
import textwrap
from functools import cache

from dct.assets import assets_dir
from dct.integrations import consent_ui

NAMES = {"claude": "Claude Code", "codex": "Codex"}


@cache
def catalog():
    return json.loads((assets_dir() / "setup-strings.json").read_text(encoding="utf-8"))


def strings(*, agent=False):
    table = catalog()
    if agent or sys.stdin.isatty():
        selected = table.get(consent_ui.language(), table["en"])
        if consent_ui._printable("".join(selected.values())):
            return selected
    return table["en"]


def explain(text, indent=""):
    print(textwrap.fill(text, width=76, initial_indent=indent, subsequent_indent=indent,
                        break_long_words=False, break_on_hyphens=False))


def choose(words, question, options, default=None, *, back=False):
    print(f"\n{words[question]}\n")
    answers = {}
    shortcut = ""
    for value, key, label, hint in options:
        selected = value == default
        if selected:
            shortcut = f" [Enter = {key}]"
        print(f"  [{key}] {label}" + (f" ({words['recommended']})" if selected else ""))
        if hint:
            explain(hint, "      ")
        for alias in (value, label, key):
            answers[alias.casefold()] = value
    if back:
        print(f"  [<] {words['back']}")
    if default:
        answers[""] = default
    if question == "mode":
        answers.update(q="quick", a="advanced")
    if question == "backend":
        answers["keep"] = "keep"
    while True:
        reply = input(f"\n{words['choice']}{shortcut}: ").strip().casefold()
        if back and reply in ("<", "back", words["back"].casefold()):
            raise consent_ui.Back
        if reply in answers:
            return answers[reply]
        print(words["invalid"])


def mode_options(words, existing):
    quick, advanced = words["keys"]
    return [
        ("quick", quick, words["quick"], words["reuse" if existing else "quick_hint"]),
        ("advanced", advanced, words["advanced"], words["advanced_hint"]),
    ]


def client_options(words):
    return [
        ("claude", "1", NAMES["claude"], ""),
        ("codex", "2", NAMES["codex"], ""),
        ("both", "3", words["both"], ""),
    ]


def mode(words, existing):
    return choose(words, "mode", mode_options(words, existing), "quick") == "advanced"


def client(words, detected, back):
    if detected:
        print(f"\n{words['detected']} - " + ", ".join(NAMES[c] for c in detected))
    explain(words["shared"])
    return choose(words, "clients", client_options(words), "both" if len(detected) == 2 else None, back=back)


def assistant_questions(words, selected_mode, selected_client, existing):
    questions = []
    for field, selected, title, options in (
        ("mode", selected_mode, "mode", mode_options(words, existing)),
        ("client", selected_client, "clients", client_options(words)),
    ):
        if selected is None:
            questions.append({
                "field": field, "prompt": words[title],
                "options": [
                    {"value": value, "shortcut": key, "label": label, "description": hint}
                    for value, key, label, hint in options
                ],
            })
    return questions


def backend_options(words, existing):
    options = [
        ("sqlite", "S", "SQLite", words["local"]),
        ("postgresql", "P", "PostgreSQL", words["remote"]),
    ]
    if existing:
        options.insert(0, ("keep", "K", words["keep"], ""))
    return options


def backend(words, existing, back):
    return choose(words, "backend", backend_options(words, existing), "keep" if existing else "sqlite", back=back)


def assistant_database(words, existing, locked, allow_dialog, client_name):
    choices = []
    for value, _, label, hint in backend_options(words, existing):
        if locked and value != "keep":
            continue
        choice = {"value": value, "label": label, "description": hint}
        if value == "keep":
            choice["flag"] = "--keep-database"
        elif value == "sqlite":
            choice["options"] = [
                {"label": words["sqlite_default"], "flag": "--sqlite-default"},
                {"label": words["sqlite_other"], "flag": "--sqlite-file", "argument": "path"},
            ]
        else:
            choice["options"] = [
                {"label": words["pg_existing"], "flag": "--pg-service", "argument": "service_name",
                 "description": words["pg_service"], "alternative": "--pg-database"},
                {"label": words["pg_parameters"], "flag": "--pg-database", "argument": "database_name",
                 "optional": ["--pg-host", "--pg-port", "--pg-user"],
                 "password": {"flag": "--pg-prompt-password", "personal_terminal": not allow_dialog}},
            ]
            if allow_dialog:
                choice["options"].append({"label": words["pg_dialog"], "flag": "--pg-dialog"})
            else:
                choice["options"].append({"label": words["pg_terminal"], "personal_terminal": True,
                                          "command": ["dct", "setup", "--advanced", "--client", client_name]})
        choices.append(choice)
    return {"field": "database", "prompt": words["backend"], "options": choices}


def network_question(words, endpoint):
    return {
        "field": "network_permission",
        "prompt": words["network_permission"].format(endpoint=endpoint),
        "options": [
            {"value": "no", "label": words["not_now"]},
            {"value": "yes", "label": words["retry_now"]},
        ],
    }


def next_steps(words, clients):
    steps = {"restart": words["next"], "example": words["example"], "verify": words["end"]}
    if "codex" in clients:
        steps["codex_hooks"] = words["hooks"]
    return steps


def summary(words, project, database, clients, status, *, pending_network=False):
    if not pending_network:
        print(f"\n{words['ready']}\n")
    fields = [(words["project"], project), (words["current"], database)]
    fields.extend((NAMES[c], words["installed"]) for c in clients)
    if status is not None:
        fields.append((words["stats"], words[status]))
    width = max(len(label) for label, _ in fields)
    for label, value in fields:
        print(f"  {label:<{width}}  {value}")
    if pending_network:
        return
    if "codex" in clients:
        print()
        explain(words["hooks"])
    print()
    explain(words["next"])
    print(f"\n  {words['example']}\n")
    explain(words["end"])
