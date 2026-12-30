"""Installation and migration consent UI. All availability checks are local."""

import asyncio
import hashlib
import json
import os
import sqlite3
import sys
from dataclasses import dataclass
from uuid import uuid4

from dct import install_stats, paths, privacy
from dct.install_collector import endpoint_parts
from dct.integrations import consent_ui

DEFAULT_STATS_ENDPOINT = privacy.ENDPOINT
# This also changes the consent scope. A private pilot receipt cannot authorize public delivery.
OFFICIAL_COLLECTOR_READY = True
PILOT_ENV = "DCT_STATS_PILOT_ENDPOINT"


def collector_available(endpoint):
    parts = endpoint_parts(endpoint)
    if not privacy.official(parts):
        return True
    return OFFICIAL_COLLECTOR_READY or endpoint == os.environ.get(PILOT_ENV)


def assistant_session():
    return os.environ.get("DCT_ACTOR_TYPE") in {"agent", "hook"} or any(os.environ.get(name) for name in (
        "DCT_ACTOR_CLIENT", "CLAUDECODE", "CLAUDE_CODE_ENTRYPOINT", "CODEX_THREAD_ID", "CODEX_CI", "DCT_HOOK",
    ))


def _unattended():
    # CODEX_CI is also present in interactive Codex shells. It identifies an
    # assistant session, which can still present a question in the conversation.
    return os.getenv("DCT_ACTOR_TYPE") == "hook" or any(os.getenv(name) for name in (
        "DCT_HOOK", "CI", "GITHUB_ACTIONS", "DCT_NONINTERACTIVE",
    ))


def human_terminal():
    try:
        attached = all(stream.isatty() for stream in (sys.stdin, sys.stdout, sys.stderr))
    except (AttributeError, OSError, ValueError):
        return False
    if not attached:
        return False
    return not assistant_session() and not _unattended()


def _target(endpoint=None, saved=None):
    if endpoint is not None:
        return endpoint
    return saved if saved is not None else os.environ.get(PILOT_ENV, DEFAULT_STATS_ENDPOINT)


@dataclass(frozen=True)
class AssistantOffer:
    target: str
    revision: int
    renewal: bool
    locale: str
    review: str

    def question(self):
        return consent_ui.assistant_question(
            consent_ui._catalog()[self.locale], self.target, privacy.official(endpoint_parts(self.target)),
            self.renewal, self.review,
        )


def assistant_offer(clients):
    if _unattended():
        return None
    try:
        status, revision, previous, deferred = install_stats.prompt_snapshot()
        target = _target(deferred, previous)
        if status not in ("unknown", "renewal") or not collector_available(target):
            return None
        locale = consent_ui.language()
        # A stale-answer check across separate commands, not proof of who answered.
        context = [str(install_stats._path()), status, revision, target, install_stats.consent_scope(target),
                   privacy.VERSION, locale, clients]
        review = hashlib.sha256(json.dumps(context).encode()).hexdigest()
        return AssistantOffer(target, revision, status == "renewal", locale, review)
    except (OSError, sqlite3.Error, ValueError):
        return None


def record_assistant_answer(clients, answer, review, words):
    offer = assistant_offer(clients)
    if offer is None or review != offer.review:
        raise ValueError(words["unchanged"])
    if answer == "skip":
        return
    if answer == "yes":
        token = uuid4().hex if offer.target == privacy.ENDPOINT else None
        saved = install_stats.begin(clients, offer.target, expected_revision=offer.revision,
                                    locale=offer.locale, method="assistant", setup_token=token)
        if saved and token:
            return token
    elif answer == "no":
        saved = install_stats.disable(expected_revision=offer.revision)
    elif answer == "later":
        saved = install_stats.defer_consent(offer.target, expected_revision=offer.revision)
        if saved:
            print(consent_ui._catalog()[offer.locale]["deferred"].format(date=saved))
    else:
        raise ValueError(words["invalid"])
    if not saved:
        raise ValueError(words["unchanged"])


def _preview(target, previous, interactive, words, navigation=None, *, allow_later=False):
    official = privacy.official(endpoint_parts(target))
    if previous is not None and previous != target:
        print(words["change"], end="\n\n")
    if interactive:
        consent_ui.preview(words, target, official)
        return consent_ui.ask(words, target, official, navigation, allow_later=allow_later)
    consent_ui.details(words, target, official, full=True)


def _state_problem(revoking, words=None):
    if words:
        print(words["state_error"], "(DCT_STATS_DIR)", file=sys.stderr)
        return
    if revoking:
        print("Could not confirm that statistics were switched off. Restore access to the existing "
              "private state directory and retry dct install-stats off there.", file=sys.stderr)
    else:
        print("Statistics preferences could not be updated. Run dct doctor to check storage and verify "
              "the original profile's permissions, schema and any DCT_STATS_DIR override.", file=sys.stderr)


def configure(choice, endpoint, clients, *, revisit=False, passive=False, navigation=None):
    words = navigation["words"] if navigation else None
    if endpoint is not None:
        endpoint_parts(endpoint)
    if choice is False and endpoint is not None:
        raise ValueError("--stats-endpoint requires statistics to be enabled.")
    revoking = choice is False
    try:
        if revoking:
            install_stats.disable()
            return
        if choice is None and not human_terminal():
            if endpoint:
                raise ValueError("--stats-endpoint does not enable sharing. Use --statistics to opt in.")
            return
        status, revision, previous, deferred = install_stats.prompt_snapshot()
        if choice is None and not revisit and status not in ("unknown", "renewal"):
            if endpoint and endpoint != previous:
                if words:
                    print(words["unchanged"], "dct install-stats consent --stats-endpoint URL", file=sys.stderr)
                    return
                print("Statistics destination and preference unchanged. To review and change the receiver, "
                      "run dct install-stats consent --stats-endpoint URL.", file=sys.stderr)
            return
        target = _target(endpoint if endpoint is not None else deferred, previous)
        try:
            available = collector_available(target)
        except ValueError:
            if endpoint is not None:
                raise
            if previous is not None or deferred is not None:
                if not passive:
                    _state_problem(False, words)
                return
            if PILOT_ENV not in os.environ:
                raise
            if not passive:
                if words:
                    print(words["invalid"], PILOT_ENV, words["unchanged"], file=sys.stderr)
                    return
                print(f"Invalid {PILOT_ENV}. Skipping optional statistics. Correct or unset it to retry.",
                      file=sys.stderr)
            return
        if not available:
            if choice or revisit or endpoint:
                if words:
                    print(words["unavailable"], words["unchanged"], file=sys.stderr)
                    return
                print("Statistics sharing with the official receiver is unavailable pending rollout. "
                      "Your choice has been left unchanged.", file=sys.stderr)
            return
        official = privacy.official(endpoint_parts(target))
        needs_confirmation = official or (deferred is not None and endpoint is None)
        if choice is True and needs_confirmation:
            if not human_terminal():
                print("Run dct install-stats consent in your own terminal to confirm sharing.", file=sys.stderr)
                return
            revisit = True
        dialog = consent_ui.strings()
        locale = consent_ui.language_code(dialog)
        if choice is True and not needs_confirmation:
            _preview(target, previous, False, dialog)
            if not install_stats.begin(clients, target, expected_revision=revision, locale=locale):
                print(words["unchanged"] if words else "A newer statistics choice was saved. Keeping that choice.")
            return
        with install_stats.open_consent_prompt() as snapshot:
            if snapshot is None:
                if words:
                    print(words["busy"])
                elif revisit:
                    print("Another terminal has an open statistics question.")
                return
            if snapshot != (status, revision, previous, deferred):
                if revisit:
                    print("A newer statistics choice was saved. Keeping that choice.")
                return
            returning = navigation and navigation.get("offered_revision") == revision
            if not revisit and not returning and not install_stats.claim_consent_offer(
                revision, setup=navigation is not None
            ):
                return
            if navigation is not None:
                navigation["offered_revision"] = revision
            installing = not passive and not revisit
            passive = False
            try:
                if status == "renewal":
                    print(dialog["renewal"])
                answer = _preview(target, previous, True, dialog, navigation,
                                  allow_later=status in ("unknown", "renewal"))
            except (EOFError, KeyboardInterrupt) as exc:
                if installing and isinstance(exc, KeyboardInterrupt):
                    raise
                print("\n" + (words["unchanged"] + " " + words["manual"] if words else
                              "Statistics preference unchanged. Run dct install-stats consent to choose later."),
                      file=sys.stderr)
                return
            if answer is False:
                revoking = True
                saved = install_stats.disable(expected_revision=revision)
            elif answer is True:
                saved = install_stats.begin(clients, target, expected_revision=revision,
                                            locale=locale, method="terminal")
            elif answer == "later":
                saved = install_stats.defer_consent(target, expected_revision=revision)
                if saved:
                    print(dialog["deferred"].format(date=saved))
            else:
                print("Statistics preference unchanged. Run dct install-stats consent to choose later.")
                return
            if not saved:
                print(words["unchanged"] if words else
                      "A newer statistics choice was saved while the question was open; keeping that choice.")
    except (OSError, sqlite3.Error):
        if not passive:
            _state_problem(revoking, words)


def terminal_consent(endpoint=None):
    if not human_terminal():
        raise ValueError("Run dct install-stats consent in your own interactive terminal.")
    configure(None, endpoint, (), revisit=True)


def _existing_profile():
    if paths.default_config_path().is_file() or paths.default_db_path().is_file() or os.environ.get("DCT_DATABASE_URL"):
        return True
    from dct.integrations.manager import get_integration

    return any(get_integration(name).detect() for name in install_stats.CLIENTS)


def migration_available():
    try:
        _, _, previous, deferred = install_stats.prompt_snapshot()
        return collector_available(_target(deferred, previous)) and _existing_profile()
    except (OSError, RuntimeError, ValueError, sqlite3.Error):
        return False


async def migration_notice_middleware(ctx, call_next):
    result = await call_next(ctx)
    if ctx.method != "initialize" or not isinstance(result, dict):
        return result
    from dct.core.provenance import from_environment
    from dct.integrations.install_measurement import client_name

    info = ctx.params.get("clientInfo", {}) if isinstance(ctx.params, dict) else {}
    if not client_name(from_environment("mcp").actor_client) and not client_name(info.get("name") if isinstance(info, dict) else None):
        return result
    notice = await asyncio.to_thread(passive_notice)
    if notice:
        result["instructions"] = (result.get("instructions") or "") + "\n\n" + notice
    return result


def deferred_notice():
    try:
        if not _unattended() and install_stats.claim_mcp_reminder():
            return "For the user, relay this reminder once: " + consent_ui.strings()["reminder"]
    except (OSError, RuntimeError, sqlite3.Error, ValueError):
        pass
    return None


def passive_notice():
    try:
        if migration_available() and install_stats.claim_migration_notice():
            return ("For the user: optional DCT usage reporting is available. To preview the fields and "
                    "choose in your own terminal, run dct install-stats consent.")
    except (OSError, sqlite3.Error):
        pass
    return None
