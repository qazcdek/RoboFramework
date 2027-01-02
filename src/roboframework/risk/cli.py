"""위험 관리 명령줄: `halt`, `resume`, `status`.

@doc: knowledge/semantic/design/EngineRisk.md#52-명령
"""

import argparse
import logging
import os
import sys
from collections.abc import Mapping, Sequence
from dataclasses import fields, replace
from datetime import UTC, datetime
from pathlib import Path

from roboframework.broker import AccountMode
from roboframework.risk.gate import LOGGER_NAME
from roboframework.risk.emergency import halt, halt_state, is_same_file, read_halt_note, resume
from roboframework.risk.limits import SETTINGS_ENV, RiskSettings, RiskSettingsError, load_settings
from roboframework.risk.live_halt import LIVE_HALT_DIR_ENV, foreign_halt_problem, live_halt_file, look_at_live_halt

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
    if args.paper_only and env.get("ROBOFRAMEWORK_ACCOUNT", "").strip() not in ("", "paper"):
        print("모의 전용 명령은 모의 계좌에서만 사용할 수 있어요.", file=sys.stderr)
        return EXIT_BAD_SETTINGS
    settings_path = Path(path_text)
    try:
        settings = load_settings(settings_path, AccountMode.PAPER if args.paper_only else None)
    except RiskSettingsError as error:
        print(f"{error}\nall orders are rejected until the settings are fixed", file=sys.stderr)
        return EXIT_BAD_SETTINGS
    if args.paper_only:
        try:
            inside_paper = settings.halt_file.resolve().is_relative_to(settings_path.absolute().parent.resolve())
        except (OSError, RuntimeError):
            inside_paper = False
        if not inside_paper:
            print("모의 한도 폴더 안의 정지 파일만 변경할 수 있어요.", file=sys.stderr)
            return EXIT_BAD_SETTINGS
        live_folder = env.get(LIVE_HALT_DIR_ENV, "").strip()
        if live_folder or env.get("ROBOFRAMEWORK_LIVE_TELEGRAM_DIR", "").strip():
            place = live_halt_file(live_folder)
            if (
                place is None
                or not place.parent.is_dir()
                or not os.access(place.parent, os.R_OK | os.X_OK)
                or is_same_file(place, settings.halt_file)
            ):
                print("모의와 실전의 정지 파일이 분리된 것을 확인할 수 없어 변경하지 않았어요.", file=sys.stderr)
                return EXIT_BAD_SETTINGS
    if settings.account is AccountMode.LIVE:
        return _live(args, settings_path, settings, env, now or datetime.now(UTC))
    if env.get("ROBOFRAMEWORK_ACCOUNT", "").strip() == "live":
        print("이 한도 파일은 실전의 것이 아니다. 여기서 보고 바꾸는 것은 실전의 긴급 정지가 아니다", file=sys.stderr)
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


def _live(
    args: argparse.Namespace, settings_path: Path, settings: RiskSettings, env: Mapping[str, str], now: datetime
) -> int:
    """실전의 한도 파일을 준 명령. 컨테이너 밖에서도 봇과 매매 서비스가 보는 정지 파일을 다룬다.

    @doc: knowledge/semantic/design/EngineRisk.md#54-실전의-정지를-보는-자리
    """
    folder = env.get(LIVE_HALT_DIR_ENV)
    place = live_halt_file(folder)
    if args.command == "status":
        found = look_at_live_halt(folder, settings.halt_file)
        print(f"halt file: {place or 'unknown'}")
        print(f"halted: {_STATE_WORDS[found.state]}")
        if found.state:
            for path in dict.fromkeys(path for path in (place, settings.halt_file) if path is not None):
                if (note := read_halt_note(path)) is not None:
                    print(f"halt note: {note}")
        _print_limits(settings)
        if found.state is None:
            print(f"긴급 정지를 볼 수 없다: {found.detail}", file=sys.stderr)
        return EXIT_BAD_SETTINGS if found.state is None else EXIT_OK
    if args.command == "halt":
        return _halt_live(settings, place, look_at_live_halt(folder, settings.halt_file).detail, args.reason, now)
    try:
        # 다른 계좌의 정지를 실전의 명령이 풀지 않는다. 하나라도 지우기 앞에 본다.
        if (foreign := foreign_halt_problem(settings_path, settings.halt_file, place)) is not None:
            raise ValueError(foreign)
        if place is None or not place.parent.is_dir():
            raise ValueError(look_at_live_halt(folder, settings.halt_file).detail or "정지 파일의 폴더를 모른다")
        # 한도 파일 옆에 남은 것도 지운다. 하나라도 남으면 켜진 것으로 보인다.
        for path in dict.fromkeys((settings.halt_file, place)):
            _resume(replace(settings, halt_file=path))
        left = look_at_live_halt(folder, settings.halt_file)
        if left.state is not False:
            raise ValueError(left.detail or "지운 뒤 다시 보니 정지 파일이 있다")
    except (OSError, ValueError) as error:
        print(f"실전의 긴급 정지를 풀지 못했다: {error}", file=sys.stderr)
        return EXIT_BAD_SETTINGS
    return EXIT_OK


def _halt_live(settings: RiskSettings, place: Path | None, unseen: str | None, reason: str, now: datetime) -> int:
    """실전의 자리에 켠다. 그 자리에 쓸 수 없으면 한도 파일이 가리키는 자리에라도 쓰되, 확인되지 않은 것으로 끝낸다."""
    why: object = unseen
    if place is not None:
        try:
            return _halt(replace(settings, halt_file=place), reason, now)
        except OSError as error:
            why = error
    print(f"실전의 정지 폴더에 쓰지 못했다: {why}", file=sys.stderr)
    if settings.halt_file != place:
        try:
            _halt(settings, reason, now)
        except OSError as error:
            print(f"{settings.halt_file}에도 쓰지 못했다: {error}", file=sys.stderr)
    print("the halt is not confirmed; orders may still go out. 텔레그램으로 /halt를 보낸다", file=sys.stderr)
    return EXIT_BAD_SETTINGS


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m roboframework.risk")
    parser.add_argument("--settings", help=f"risk settings file (default: ${SETTINGS_ENV})")
    parser.add_argument("--paper-only", action="store_true", help="require separate paper-account risk settings")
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
    _print_limits(settings)
    if halted is None:
        print(f"cannot look at halt file {settings.halt_file}", file=sys.stderr)
        return EXIT_BAD_SETTINGS
    return EXIT_OK


def _print_limits(settings: RiskSettings) -> None:
    if settings.account is not None:
        print(f"account: {settings.account.value}")
    for item in fields(settings.limits):
        value = getattr(settings.limits, item.name)
        if value is not None:
            print(f"{item.name}: {value}")
