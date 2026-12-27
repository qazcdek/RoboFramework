"""위험 관리 명령줄: `halt`, `resume`, `status`.

@doc: knowledge/semantic/design/EngineRisk.md#52-명령
"""

import argparse
import logging
import os
import sys
from collections.abc import Mapping, Sequence
from dataclasses import fields
from datetime import UTC, datetime
from pathlib import Path

from roboframework.risk.gate import LOGGER_NAME
from roboframework.risk.emergency import halt, halt_state, read_halt_note, resume
from roboframework.risk.limits import SETTINGS_ENV, RiskSettings, RiskSettingsError, load_settings

EXIT_OK = 0
# @doc: knowledge/semantic/design/EngineRisk.md#52-명령
EXIT_BAD_SETTINGS = 2

_STATE_WORDS = {True: "yes", False: "no", None: "unknown"}

_logger = logging.getLogger(LOGGER_NAME)


def main(
    argv: Sequence[str] | None = None,
    *,
    environ: Mapping[str, str] | None = None,
    now: datetime | None = None,
) -> int:
    """명령을 해석해 실행하고 종료 코드를 돌려준다.

    @doc: knowledge/semantic/design/EngineRisk.md#52-명령
    """
    args = _build_parser().parse_args(sys.argv[1:] if argv is None else argv)
    env = os.environ if environ is None else environ
    path_text = args.settings or env.get(SETTINGS_ENV, "").strip()
    if not path_text:
        print(f"no risk settings: give --settings or {SETTINGS_ENV}", file=sys.stderr)
        return EXIT_BAD_SETTINGS
    try:
        settings = load_settings(Path(path_text))
    except RiskSettingsError as error:
        print(f"{error}\nall orders are rejected until the settings are fixed", file=sys.stderr)
        return EXIT_BAD_SETTINGS
    try:
        if args.command == "halt":
            return _halt(settings, args.reason, now or datetime.now(UTC))
        if args.command == "resume":
            return _resume(settings)
    except OSError as error:
        print(f"cannot change halt file {settings.halt_file}: {error}", file=sys.stderr)
        if args.command == "halt":
            print("the halt is not confirmed; orders may still go out", file=sys.stderr)
        return EXIT_BAD_SETTINGS
    return _status(settings)


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m roboframework.risk")
    parser.add_argument("--settings", help=f"risk settings file (default: ${SETTINGS_ENV})")
    commands = parser.add_subparsers(dest="command", required=True)
    halt_parser = commands.add_parser("halt", help="turn the emergency halt on")
    halt_parser.add_argument("--reason", default="manual")
    commands.add_parser("resume", help="turn the emergency halt off")
    commands.add_parser("status", help="show settings and halt state")
    return parser


def _halt(settings: RiskSettings, reason: str, now: datetime) -> int:
    if halt(settings.halt_file, reason=reason, now=now):
        _logger.warning("emergency halt on file=%s reason=%s", settings.halt_file, reason)
        print(f"halted: {settings.halt_file}")
    else:
        print(f"already halted: {settings.halt_file}")
    return EXIT_OK


def _resume(settings: RiskSettings) -> int:
    if resume(settings.halt_file):
        _logger.warning("emergency halt off file=%s", settings.halt_file)
        print(f"resumed: {settings.halt_file}")
    else:
        print(f"not halted: {settings.halt_file}")
    return EXIT_OK


def _status(settings: RiskSettings) -> int:
    halted = halt_state(settings.halt_file)
    print(f"halt file: {settings.halt_file}")
    print(f"halted: {_STATE_WORDS[halted]}")
    if halted:
        print(f"halt note: {read_halt_note(settings.halt_file)}")
    if settings.account is not None:
        print(f"account: {settings.account.value}")
    for item in fields(settings.limits):
        value = getattr(settings.limits, item.name)
        if value is not None:
            print(f"{item.name}: {value}")
    if halted is None:
        print(f"cannot look at halt file {settings.halt_file}", file=sys.stderr)
        return EXIT_BAD_SETTINGS
    return EXIT_OK
