"""Installation and migration consent UI. All availability checks are local."""

import asyncio
import os
import sqlite3
import sys

from dct import install_stats, paths
from dct.install_collector import endpoint_parts
from dct.integrations import consent_ui

DEFAULT_STATS_ENDPOINT = "https://stats.dctools.dev/attempts"
# The rollout decision requires a verified route, privacy settings, a real 204 and a private report.
OFFICIAL_COLLECTOR_READY = False
PILOT_ENV = "DCT_STATS_PILOT_ENDPOINT"


def collector_available(endpoint):
    parts = endpoint_parts(endpoint)
    if parts.hostname.lower().rstrip(".") != "stats.dctools.dev":
        return True
    return OFFICIAL_COLLECTOR_READY or endpoint == os.environ.get(PILOT_ENV)


def human_terminal():
    try:
        attached = all(stream.isatty() for stream in (sys.stdin, sys.stdout, sys.stderr))
    except (AttributeError, OSError, ValueError):
        return False
    if not attached:
        return False
    return not any(os.environ.get(name) for name in (
        "CI", "GITHUB_ACTIONS", "DCT_NONINTERACTIVE", "DCT_ACTOR_CLIENT", "CLAUDECODE",
        "CLAUDE_CODE_ENTRYPOINT", "CODEX_THREAD_ID", "CODEX_CI", "DCT_HOOK",
    )) and os.environ.get("DCT_ACTOR_TYPE") not in {"agent", "hook"}


def _target(endpoint=None, saved=None):
    if endpoint is not None:
        return endpoint
    return saved if saved is not None else os.environ.get(PILOT_ENV, DEFAULT_STATS_ENDPOINT)


def _preview(target, previous, interactive):
    words = consent_ui.strings()
    official = target == DEFAULT_STATS_ENDPOINT
    if previous is not None and previous != target:
        print(words["change"], end="\n\n")
    if interactive:
        consent_ui.preview(words, target, official)
        return consent_ui.ask(words, target, official)
    consent_ui.details(words, target, official)


def _state_problem(revoking):
    if revoking:
        print("Could not confirm that statistics were switched off. Restore access to the existing "
              "private state directory and retry dct install-stats off there.", file=sys.stderr)
    else:
        print("Statistics preferences could not be updated. Run dct doctor to check storage and verify "
              "the original profile's permissions, schema and any DCT_STATS_DIR override.", file=sys.stderr)


def configure(choice, endpoint, clients, *, revisit=False, passive=False):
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
        status, revision, previous = install_stats.consent_snapshot()
        if choice is None and not revisit and status != "unknown":
            if endpoint and endpoint != previous:
                print("Statistics destination and preference unchanged. To review and change the receiver, "
                      "run dct install-stats consent --stats-endpoint URL.", file=sys.stderr)
            return
        target = _target(endpoint, previous)
        try:
            available = collector_available(target)
        except ValueError:
            if endpoint is not None:
                raise
            if previous is not None:
                if not passive:
                    _state_problem(False)
                return
            if PILOT_ENV not in os.environ:
                raise
            if not passive:
                print(f"Invalid {PILOT_ENV}. Skipping optional statistics. Correct or unset it to retry.",
                      file=sys.stderr)
            return
        if not available:
            if choice or revisit or endpoint:
                print("Statistics sharing with the official receiver is unavailable pending rollout. "
                      "Your choice has been left unchanged.", file=sys.stderr)
            return
        if choice is True:
            _preview(target, previous, False)
            if not install_stats.begin(clients, target, expected_revision=revision):
                print("A newer statistics choice was saved. Keeping that choice.")
            return
        with install_stats.open_consent_prompt() as snapshot:
            if snapshot is None:
                if revisit:
                    print("Another terminal has an open statistics question.")
                return
            if snapshot != (status, revision, previous):
                if revisit:
                    print("A newer statistics choice was saved. Keeping that choice.")
                return
            if not revisit and not install_stats.claim_consent_offer(revision):
                return
            installing = not passive and not revisit
            passive = False
            try:
                answer = _preview(target, previous, True)
            except (EOFError, KeyboardInterrupt) as exc:
                if installing and isinstance(exc, KeyboardInterrupt):
                    raise
                print("\nStatistics preference unchanged. Run dct install-stats consent to choose later.",
                      file=sys.stderr)
                return
            if answer is False:
                revoking = True
                saved = install_stats.disable(expected_revision=revision)
            elif answer is True:
                saved = install_stats.begin(clients, target, expected_revision=revision)
            else:
                print("Statistics preference unchanged. Run dct install-stats consent to choose later.")
                return
            if not saved:
                print("A newer statistics choice was saved while the question was open; keeping that choice.")
    except (OSError, sqlite3.Error):
        if not passive:
            _state_problem(revoking)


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
        return collector_available(_target()) and _existing_profile()
    except (OSError, RuntimeError, ValueError):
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


def passive_notice():
    try:
        if migration_available() and install_stats.claim_migration_notice():
            return ("For the user: optional DCT usage reporting is available. To preview the fields and "
                    "choose in your own terminal, run dct install-stats consent.")
    except (OSError, sqlite3.Error):
        pass
    return None
