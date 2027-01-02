"""연습(11단계)의 도구: 연습의 뿌리와 지어낸 키, 연습의 허가, 지어낸 모의의 한 달, 바퀴의 판정.

진짜 계좌와 만나지 못하게 하는 것: 계좌번호는 이 모듈의 지어낸 것 하나이고 인자로 받지 않는다. 열쇠는 뿌리에서 새로 만든다. 읽고 쓰는
자리는 표시(`run.json`)가 있는 뿌리 안뿐이고, 진짜일 수 있는 것을 하나라도 만나면 시작하지 않는다. 주문의 스위치는 바꾸지 않는다.

@doc: knowledge/semantic/design/EngineLive.md#829-연습의-판정과-도구의-코드
"""

import argparse
import hashlib
import json
import os
import re
import secrets as random
import stat
import sys
from collections.abc import Mapping, Sequence
from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from roboframework.broker import AccountMode, AccountSnapshot, CashBalance
from roboframework.market import Currency, require_aware
from roboframework.secrets import LIVE_ORDER_NAMES, SecretError, SecretPaths, SecretStore, load_key
from roboframework.secrets.envfile import is_secret_name
from roboframework.services.market_days import MarketCalendar, MarketCalendarError
from roboframework.trading import bundle_month, bundle_sources
from roboframework.trading.accounts import AccountPaths
from roboframework.trading.journal import JOURNAL_FILE_NAME, OrderJournal
from roboframework.trading.live_commands import read_image_release
from roboframework.trading.live_guard import LivePermitError, PermitLevel
from roboframework.trading.live_permit import (
    CONFIRMATIONS,
    PERMIT_FILE_NAME,
    PRACTICE_RELEASE,
    account_check,
    read_own_file,
    write_own_file,
    write_permit,
)
from roboframework.trading.records import encode_snapshot
from roboframework.trading.rehearsal import RehearsalError, judge, record
from roboframework.trading.rehearsal_rows import Round
from roboframework.trading.runner import RunStatus

# 연습의 계좌번호. 지어낸 것이고 다른 번호로는 허가를 만들 수 없다.
# @doc: knowledge/semantic/design/EngineLive.md#829-연습의-판정과-도구의-코드
PRACTICE_ACCOUNT = "00000001-01"
# 가짜 증권사는 키에 PRACTICE가 들어 있고 번호가 0000으로 시작해야 뜬다(Connectors.md 5.7).
PRACTICE_APP_KEY = "PRACTICE-app-key"
# 뿌리의 표시. 스위치를 켜는 파일도 이것을 본다(8.2.3의 막 2).
# @doc: knowledge/semantic/design/EngineLive.md#829-연습의-판정과-도구의-코드
MARK_FILE = "run.json"
KEY_FILE = "keys/secrets.key"
STORE_FILE = "keys/secrets.json"
PERMIT_FOLDER = "permit"
PAPER_FOLDER = "paper"
RUNS_FOLDER = "runs"
_MARK = {"format": "roboframework.practice", "format_version": 1}
_NAME = re.compile(r"[A-Za-z0-9_-]{1,64}")
_PROJECT_MARKS = (".git", "pyproject.toml", "projinit.toml")
# 위쪽 폴더에 있으면 진짜 계좌의 자리일 수 있다.
_ACCOUNT_MARKS = ("account.json", JOURNAL_FILE_NAME, PERMIT_FILE_NAME)
# 자리를 받는 환경 변수의 끝. 상대 경로면 부른 폴더에 따라 진짜 자리가 될 수 있다.
_PLACE_ENDS = ("_DIR", "_FILE", "_SETTINGS", "_POINTER", "_HOLIDAYS", "_LOG", "_SESSION")
_SEOUL = ZoneInfo("Asia/Seoul")


class PracticeRefused(Exception):
    """연습의 뿌리가 아니거나 진짜일 수 있는 것을 만났다. 아무것도 쓰지 않는다. 글에는 값이 없다.

    @doc: knowledge/semantic/design/EngineLive.md#829-연습의-판정과-도구의-코드
    """


# ---- 뿌리 ---------------------------------------------------------------------------------


def make_box(root: Path, environ: Mapping[str, str], *, at: datetime) -> None:
    """없거나 빈 폴더를 연습의 뿌리로 만든다: 새 열쇠, 지어낸 실전 키 셋, 빈 폴더들, 표시. 표시는 맨 뒤에 쓴다.

    @doc: knowledge/semantic/design/EngineLive.md#829-연습의-판정과-도구의-코드
    """
    require_aware(at, "at")
    _require_place(root, environ)
    root.mkdir(mode=0o700, exist_ok=True)
    _require_private(root)
    if any(root.iterdir()):
        raise PracticeRefused("연습의 뿌리는 없거나 빈 폴더여야 한다")
    for name in (PERMIT_FOLDER, RUNS_FOLDER, "keys"):
        (root / name).mkdir(mode=0o700)
    paths = SecretPaths(key_file=root / KEY_FILE, store_file=root / STORE_FILE)
    values = (PRACTICE_APP_KEY, "PRACTICE-app-secret", PRACTICE_ACCOUNT)
    SecretStore(paths).replace_all(dict(zip(LIVE_ORDER_NAMES, values, strict=True)))
    check = account_check(PRACTICE_ACCOUNT, load_key(paths.key_file))
    mark = {**_MARK, "id": random.token_hex(8), "made_at": at.isoformat(), "account_check": check}
    write_own_file(root, MARK_FILE, mark, is_replacing=False)


def require_box(root: Path, environ: Mapping[str, str]) -> str:
    """root가 이 도구가 만든 뿌리이고 진짜일 수 있는 것과 닿지 않는지 보고, 지어낸 계좌의 확인값을 돌려준다. 아니면 PracticeRefused다.

    @doc: knowledge/semantic/design/EngineLive.md#829-연습의-판정과-도구의-코드
    """
    _require_place(root, environ)
    try:
        mark = read_own_file(root, MARK_FILE)
        check = account_check(PRACTICE_ACCOUNT, load_key(root / KEY_FILE))
    except (LivePermitError, SecretError, OSError) as error:
        raise PracticeRefused(f"연습의 표시나 열쇠를 읽을 수 없다: {type(error).__name__}") from None
    if mark is None or set(mark) != {*_MARK, "id", "made_at", "account_check"} or any(mark[name] != value for name, value in _MARK.items()):
        raise PracticeRefused(f"연습의 뿌리가 아니다({MARK_FILE}이 없거나 다르다)")
    if mark["account_check"] != check:
        raise PracticeRefused("열쇠 파일이 이 뿌리에서 만든 것이 아니다")
    _require_private(root)
    _require_only_ours(root, check)
    return check


def _require_place(root: Path, environ: Mapping[str, str]) -> None:
    """뿌리의 자리와 환경 변수. 진짜 폴더의 안이거나, 진짜 키나 뿌리 밖의 자리가 환경에 있으면 거절한다."""
    if not root.is_absolute() or root.resolve() != root or len(root.parts) < 3:
        raise PracticeRefused("연습의 뿌리는 링크를 거치지 않는 절대 경로다")
    if any(os.path.lexists(folder / name) for folder in root.parents for name in _PROJECT_MARKS):
        raise PracticeRefused("연습의 뿌리는 저장소 밖에 둔다")
    if any(os.path.lexists(folder / name) for folder in root.parents for name in _ACCOUNT_MARKS):
        raise PracticeRefused("연습의 뿌리의 위쪽 폴더에 계좌나 허가의 파일이 있다")
    # 환경 변수를 정하지 않은 때의 진짜 열쇠와 저장 파일의 자리도 본다.
    places = SecretPaths.from_env({name: value for name, value in environ.items() if name == "HOME" or name.startswith("XDG_")})
    if any(folder.resolve() in (root, *root.parents) for folder in (places.key_file.parent, places.store_file.parent)):
        raise PracticeRefused("연습의 뿌리가 진짜 키의 폴더 안이다")
    for name, value in environ.items():
        value = value.strip()
        if value and is_secret_name(name):
            raise PracticeRefused(f"환경에 키가 있다({name}). 빈 환경에서 부른다")
        is_place = name.endswith(_PLACE_ENDS) or value.startswith(".")
        if name.startswith("ROBOFRAMEWORK_") and value and is_place and not value.startswith(("/", "~")):
            raise PracticeRefused(f"{name}가 절대 경로가 아니다. 빈 환경에서 부른다")
        if name.startswith("ROBOFRAMEWORK_") and value.startswith(("/", "~")) and not Path(value).expanduser().resolve().is_relative_to(root):
            raise PracticeRefused(f"{name}가 연습의 뿌리 밖을 가리킨다. 빈 환경에서 부른다")


def _require_private(root: Path) -> None:
    found = root.stat()
    if found.st_uid != os.geteuid() or stat.S_IMODE(found.st_mode) & 0o077:
        raise PracticeRefused("연습의 뿌리는 주인만 쓰고 읽는 폴더여야 한다(chmod 700)")


def _require_only_ours(root: Path, check: str) -> None:
    """뿌리 안에 밖으로 가는 링크, 밖과 이어진 파일, 붙인 폴더, 다른 계좌의 파일이 없는지 본다."""

    def fail(error: OSError) -> None:
        raise PracticeRefused(f"뿌리 안을 모두 볼 수 없다: {type(error).__name__}")

    for folder, folders, files in os.walk(root, onerror=fail):
        for name in (*folders, *files):
            path = Path(folder) / name
            try:
                found = path.lstat()
                if stat.S_ISLNK(found.st_mode) and not path.resolve().is_relative_to(root):
                    raise PracticeRefused(f"뿌리 밖으로 가는 링크가 있다: {path.relative_to(root)}")
                if stat.S_ISREG(found.st_mode) and found.st_nlink != 1:
                    raise PracticeRefused(f"다른 이름과 이어진 파일이 있다: {path.relative_to(root)}")
                if stat.S_ISDIR(found.st_mode) and path.is_mount():
                    raise PracticeRefused(f"밖에서 붙인 폴더가 있다: {path.relative_to(root)}")
            except (OSError, RuntimeError) as error:
                raise PracticeRefused(f"뿌리 안을 모두 볼 수 없다: {type(error).__name__}") from None
            if name in ("account.json", PERMIT_FILE_NAME) and _check_of(path) not in (None, check):
                raise PracticeRefused(f"지어낸 계좌의 것이 아닌 파일이 있다: {path.relative_to(root)}")


def _check_of(path: Path) -> object:
    """account.json이나 허가에 적힌 확인값. 연습의 고장이 깨뜨린 파일은 None이다."""
    try:
        document = json.loads(path.read_bytes())
    except (OSError, ValueError, RecursionError):
        return None
    return document.get("account_check") if isinstance(document, dict) else None


# ---- 허가 ---------------------------------------------------------------------------------


def make_permit(
    root: Path, environ: Mapping[str, str], *, round_: Round, level: PermitLevel, image: str, release: int, amount: Decimal,
    until: date, at: datetime,
) -> None:  # fmt: skip
    """지어낸 계좌의 허가를 뿌리의 permit 폴더에 쓴다. release는 이미지에서 읽은 번호이고, 나의 허가는 PRACTICE_RELEASE가 된다.

    @doc: knowledge/semantic/design/EngineLive.md#829-연습의-판정과-도구의-코드
    """
    check = require_box(root, environ)
    if not 1 <= release < PRACTICE_RELEASE:
        raise PracticeRefused("이미지의 번호가 진짜 이미지의 것이 아니다")
    confirmed = [{"name": name, "at": at.isoformat(), "note": "연습 도구가 적음"} for name in CONFIRMATIONS[level]]
    write_permit(
        root / PERMIT_FOLDER, level=level, check=check, max_account_value=amount, until=until,
        release=PRACTICE_RELEASE if round_ is Round.ON else release, image=image, confirmed=confirmed, reason="연습", at=at,
    )  # fmt: skip


# ---- 지어낸 모의의 한 달 -----------------------------------------------------------------------


def make_month(root: Path, environ: Mapping[str, str], *, targets: Path, holidays: Path, at: datetime, is_kept: bool = True) -> str:
    """날마다의 목표 파일(targets/<날짜>.json)로 모의의 계좌 폴더(paper)를 지어내고 첫 달을 굳힌다. 그달의 이름을 돌려준다.

    목표가 있는 날은 모두 탈 없이 매매한 날로 적는다. is_kept가 거짓이면 첫 달의 앞 반을 승인이 만료된 날로 적어 지키지 못한 달로 만든다.
    자격은 지어내지 않고 환경 변수가 가리키는 뿌리 안의 기록으로 본다. 결과가 정한 것과 다르면 폴더를 남기고 PracticeRefused다.

    @doc: knowledge/semantic/design/EngineLive.md#829-연습의-판정과-도구의-코드
    """
    require_box(root, environ)
    for place in (targets, holidays):
        if not place.is_absolute() or not place.resolve().is_relative_to(root):
            raise PracticeRefused("목표와 휴장일의 파일은 연습의 뿌리 안에 둔다")
    calendar = MarketCalendar(holidays)
    files = _targets(targets, calendar, at.astimezone(_SEOUL).date())
    days = list(files)
    month = days[0].isoformat()[:7]
    of_month = [day for day in days if day.isoformat()[:7] == month]
    missed = set() if is_kept else set(of_month[: (len(of_month) + 1) // 2])
    folder = root / PAPER_FOLDER
    try:
        folder.mkdir(mode=0o700)
    except FileExistsError:
        raise PracticeRefused(f"{PAPER_FOLDER} 폴더가 이미 있다. 뿌리를 새로 만든다") from None
    paths = AccountPaths(folder)
    paths.service_days_dir.mkdir(mode=0o700, parents=True)
    paths.service_targets_dir.mkdir(mode=0o700)
    journal = OrderJournal(folder)
    won = Decimal(10_000_000)
    first = _moment(days[0], 8, 0)
    empty = AccountSnapshot(
        mode=AccountMode.PAPER, balances=(CashBalance(currency=Currency.KRW, cash=won, available=won),), positions=(), open_orders=(),
        taken_at=first,
    )  # fmt: skip
    journal.append("adopted", at=first, snapshot=encode_snapshot(empty), baseline_equity=str(won), note="연습")
    for day, content in files.items():
        _write_day(paths, journal, day, content, is_missed=day in missed)
    sources = bundle_sources.month_sources(paths, calendar, environ)
    try:
        bundle_month.mark_fills_reviewed(sources, month, at=at)
        bundle_month.settle_month(sources, month, at=at)
        report = bundle_month.count_month(sources, month, today=at.astimezone(_SEOUL).date())
    except bundle_month.BundleMonthError as error:
        raise PracticeRefused(f"지어낸 달을 굳히지 못했다: {error}") from None
    if (report.status is bundle_month.MonthStatus.MET) is not is_kept:
        failed = ", ".join(item.name for item in report.conditions if item.is_met is not True)
        raise PracticeRefused(f"지어낸 달이 정한 결과가 아니다: {report.status.value}({failed})")
    return month


def _targets(folder: Path, calendar: MarketCalendar, today: date) -> dict[date, bytes]:
    """목표 파일들. 첫 달의 첫 거래일부터 빠진 거래일이 없어야 하고, 오늘보다 뒤의 것은 없어야 한다."""
    try:
        found = {date.fromisoformat(path.stem): path.read_bytes() for path in sorted(folder.glob("*.json"))}
        if any(json.loads(content).get("day") != day.isoformat() for day, content in found.items()):
            raise ValueError("day")
    except (OSError, ValueError, AttributeError) as error:
        raise PracticeRefused(f"목표 파일을 읽을 수 없다: {type(error).__name__}") from None
    if not found:
        raise PracticeRefused("목표 파일이 없다")
    day, last = min(found).replace(day=1), max(found)
    if last > today:
        raise PracticeRefused("연습의 오늘보다 뒤의 목표가 있다")
    trading = []
    while day <= last:
        trading += [day] if calendar.is_trading_day(day) else []
        day += timedelta(days=1)
    if trading != list(found):
        raise PracticeRefused("목표 파일이 첫 거래일부터 거래일마다 하나씩이 아니다")
    return found


def _write_day(paths: AccountPaths, journal: OrderJournal, day: date, content: bytes, *, is_missed: bool) -> None:
    copy = paths.service_targets_dir / f"{day.isoformat()}.json"
    copy.write_bytes(content)
    targets = {"status": "done", "sha256": hashlib.sha256(content).hexdigest(), "copy": str(copy), "at": _moment(day, 7, 30).isoformat()}
    order: dict[str, Any] = {"status": "skipped", "detail": "expired"}
    if not is_missed:
        run, at = f"{day.isoformat()}-daily", _moment(day, 9, 1)
        journal.append("run_started", at=at, run=run, day=day.isoformat())
        journal.append("run_finished", at=at, run=run, status=RunStatus.DONE.value, placed=0)
        order = {"status": "done", "exit_code": 0, "at": at.isoformat()}
    state = {
        "day": day.isoformat(), "targets": targets, "approval_needed": True, "confirmation": None,
        "approval": "expired" if is_missed else "approved", "order": order, "notices": [], "after_close": None,
    }  # fmt: skip
    (paths.service_days_dir / f"{day.isoformat()}.json").write_text(json.dumps(state, ensure_ascii=False) + "\n", encoding="utf-8")


def _moment(day: date, hour: int, minute: int) -> datetime:
    return datetime(day.year, day.month, day.day, hour, minute, tzinfo=_SEOUL)


# ---- 명령 ---------------------------------------------------------------------------------


def main(argv: Sequence[str] | None = None, environ: Mapping[str, str] | None = None) -> int:
    """`python -m roboframework.trading.practice box|permit|month|judge`. 하지 못했거나 바퀴를 지나지 못했으면 1이다.

    @doc: knowledge/semantic/design/EngineLive.md#829-연습의-판정과-도구의-코드
    """
    args = _parser().parse_args(argv)
    env = os.environ if environ is None else environ
    try:
        if args.command == "judge":
            return _judge(args, env)
        if args.command == "box":
            make_box(args.root, env, at=args.at)
            print("연습의 뿌리를 만들었다.")
        elif args.command == "permit":
            require_box(args.root, env)
            image, release = read_image_release(args.image)
            make_permit(
                args.root, env, round_=Round(args.round), level=PermitLevel(args.level), image=image, release=release,
                amount=Decimal(args.max_account_value), until=args.until, at=args.at,
            )  # fmt: skip
            print(f"연습의 허가({args.level})를 만들었다.")
        else:
            month = make_month(args.root, env, targets=args.targets, holidays=args.holidays, at=args.at, is_kept=not args.not_kept)
            print(f"지어낸 모의의 한 달({month})을 만들었다: {'지키지 못함' if args.not_kept else '지킴'}.")
    except (PracticeRefused, LivePermitError, RehearsalError, SecretError, MarketCalendarError, ValueError) as error:
        print(f"멈춤: {error}", file=sys.stderr)
        return 1
    except OSError as error:
        print(f"멈춤: {type(error).__name__}", file=sys.stderr)
        return 1
    return 0


def _judge(args: argparse.Namespace, environ: Mapping[str, str]) -> int:
    require_box(args.root, environ)
    if not _NAME.fullmatch(args.run):
        raise PracticeRefused("--run은 runs 아래의 폴더 이름이다")
    verdict = judge(args.root / RUNS_FOLDER / args.run)
    if verdict.run != args.run:
        raise RehearsalError("the folder and observed.jsonl name different rounds")
    if read_image_release(args.image) != (verdict.image, verdict.release):
        raise RehearsalError("the image and its release are not the ones of this round")
    for name, problems in verdict.problems.items():
        print(f"지나지 못함 {name}: {'; '.join(problems)}")
    record(args.root, verdict, at=args.at)
    print(f"{verdict.round.value} 바퀴를 {'지났다' if verdict.is_passed else '지나지 못했다'}. 기록에 더했다.")
    return 0 if verdict.is_passed else 1


def _aware(text: str) -> datetime:
    return require_aware(datetime.fromisoformat(text), "--at")


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m roboframework.trading.practice", description="the rehearsal with a made up broker")
    commands = parser.add_subparsers(dest="command", required=True)
    for name, text in (
        ("box", "make a new rehearsal folder with made up keys"),
        ("permit", "write a permit for the made up account"),
        ("month", "make up a paper month from daily target files"),
        ("judge", "compare a finished round with what is expected and record it"),
    ):
        command = commands.add_parser(name, help=text)
        command.add_argument("--root", required=True, type=Path, help="the rehearsal folder (absolute)")
        command.add_argument("--at", required=True, type=_aware, help="the time of the rehearsal's clock, ISO with a time zone")
        if name in ("permit", "judge"):
            command.add_argument("--image", required=True, help="the image that is rehearsed; its release is read from it")
        if name == "permit":
            command.add_argument("--round", required=True, choices=[item.value for item in Round])
            command.add_argument("--level", required=True, choices=[item.value for item in PermitLevel])
            command.add_argument("--max-account-value", default="3600000")
            command.add_argument("--until", required=True, type=date.fromisoformat)
        elif name == "month":
            command.add_argument("--targets", required=True, type=Path, help="folder with one <YYYY-MM-DD>.json per trading day")
            command.add_argument("--holidays", required=True, type=Path)
            command.add_argument("--not-kept", action="store_true", help="make a month that was not met")
        elif name == "judge":
            command.add_argument("--run", required=True, help="the name of the folder under runs/")
    return parser


if __name__ == "__main__":
    sys.exit(main())
