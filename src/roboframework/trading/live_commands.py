"""`live`의 명령: 실전 허가를 만들고 없애고, 스스로 잠근 것을 풀고, 실전의 묶음을 바꾼다. 터미널에서 사람만 한다.

볼 수 없는 조건이 하나라도 있으면 만들지 않는다. 아직 만들지 않은 것을 보는 조건(NOT_BUILT)이 모든 단계에 들어 있으므로 지금은 어떤
허가도 만들어지지 않는다. 묶음을 바꾸는 일은 live_change가 하고, 그 모듈은 그 명령이 부를 때만 올린다.

@doc: knowledge/semantic/design/EngineLive.md#34-허가와-실전-연결의-코드
@doc: knowledge/semantic/design/EngineLive.md#75-묶음을-바꾸는-명령
"""

import argparse
import os
import re
import subprocess
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import TYPE_CHECKING
from zoneinfo import ZoneInfo

from roboframework.broker import AccountMode
from roboframework.risk import RiskGate, RiskSettingsError
from roboframework.secrets import SecretError, SecretPaths, load_key, read_live_order_keys
from roboframework.trading import terminal
from roboframework.trading.accounts import AccountPaths, named_account
from roboframework.trading.journal import JournalError, OrderJournal, other_account
from roboframework.trading.live_guard import LivePermitError, PermitLevel
from roboframework.trading.live_permit import (
    CONFIRMATIONS,
    MAX_DAYS,
    PERMIT_FILE_NAME,
    account_check,
    permit_folder,
    previous_release,
    read_account,
    read_own_file,
    read_permit,
    remove_permit,
    write_permit,
)

if TYPE_CHECKING:
    from roboframework.trading.live_change import LiveDesk

# 아직 볼 수 없는 조건과, 그것을 보는 코드를 만들 단계(EngineLive.md 8절). 조건을 보는 코드와 시험을 함께 넣을 때만 뺀다.
# @doc: knowledge/semantic/design/EngineLive.md#34-허가와-실전-연결의-코드
NOT_BUILT: Mapping[str, str] = {
    "rehearsal": "가짜 증권사로 한 연습을 모두 지났다(11단계)",
    "trial_runs": "read 허가로 시험 회차를 세 거래일 마쳤다",
    "bundle_qualified": "장부의 묶음이 오늘도 자격이 있다(9단계)",
    "approved_days": "승인해서 탈 없이 매매한 날이 정한 수를 채웠다",
    "release_days": "그 가운데 지금의 번호로 매매한 날이 세 거래일 이상이다",
}
_CONDITIONS: Mapping[PermitLevel, tuple[str, ...]] = {
    PermitLevel.READ: ("rehearsal", "live_check", "keys", "ledger", "limits"),
    PermitLevel.ASK: (
        "rehearsal", "live_check", "keys", "ledger", "limits", "adopted", "bundle_qualified", "trial_runs",
    ),  # fmt: skip
    PermitLevel.RUN: (
        "rehearsal", "live_check", "keys", "ledger", "limits", "adopted", "bundle_qualified", "trial_runs", "approved_days",
        "release_days",
    ),  # fmt: skip
    PermitLevel.SELL: ("rehearsal", "live_check", "keys", "adopted"),
}
# 모두 파는 길은 설정이 어긋난 날에 가장 필요하므로 sell만 live-check를 사람이 넘길 수 있다.
_CAN_OVERRIDE = {(PermitLevel.SELL, "live_check")}
_SELL_ANYWAY = "sell anyway"
_IMAGE_ID = re.compile(r"sha256:[0-9a-f]{64}")
_PRINT_RELEASE = "from roboframework.trading.live_release import LIVE_RELEASE; print(LIVE_RELEASE)"
_DOCKER_SECONDS = 60
_SEOUL = ZoneInfo("Asia/Seoul")


class _NotMade(Exception):
    pass


@dataclass(frozen=True, slots=True)
class Condition:
    """허가의 조건 하나. problem이 None이면 지난 것이고, 글이면 어긋나거나 모르는 까닭이다.

    can_override가 참이면 지나지 못해도 사람이 `sell anyway`를 쳐서 넘길 수 있다.

    @doc: knowledge/semantic/design/EngineLive.md#34-허가와-실전-연결의-코드
    """

    text: str
    problem: str | None
    can_override: bool = False


def add_parser(commands: argparse._SubParsersAction) -> None:
    """`live`의 인자를 더한다. 사람의 확인과 계좌번호를 넘기는 인자는 없다.

    @doc: knowledge/semantic/design/EngineLive.md#34-허가와-실전-연결의-코드
    """
    live = commands.add_parser("live", help="make or remove the live permit (only in a terminal, only by a person)")
    actions = live.add_subparsers(dest="action", required=True)
    permit = actions.add_parser("permit", help="make a live permit after checking every condition")
    permit.add_argument("--level", required=True, choices=[level.value for level in PermitLevel])
    permit.add_argument("--max-account-value", required=True, help="total account value in won the engine may run")
    permit.add_argument("--until", required=True, help="last day YYYY-MM-DD; the permit starts today")
    permit.add_argument("--image", required=True, help="the image that will run; its order code release is read from it")
    permit.add_argument("--reason", required=True, help="why (up to 200 characters)")
    actions.add_parser("revoke", help="remove the live permit")
    clear = actions.add_parser("clear", help="open the lock the engine put on itself after a trouble")
    clear.add_argument("--reason", required=True, help="what was found and done (up to 200 characters)")
    actions.add_parser("open", help="open the live ledger (once)")
    enter = actions.add_parser("enter", help="put the bundle that met a paper month into the live account; places no order")
    enter.add_argument("--month", required=True, help="the paper month YYYY-MM that was met; the last month that ended")
    enter.add_argument("--paper-trading-dir", required=True, type=Path, help="the account folder of the paper account")
    actions.add_parser("rollback", help="put the bundle before this one back")
    leave = actions.add_parser("leave", help="turn the live bundle to cash and make a permit that only sells")
    leave.add_argument("--reason", required=True, help="why (up to 200 characters)")
    leave.add_argument("--image", help="the image that will sell; by default the one of the last permit")
    leave.add_argument("--max-account-value", help="total account value in won; by default the one of the last permit")
    leave.add_argument("--until", help="last day YYYY-MM-DD of the selling permit; by default as long as it may be")
    actions.add_parser("repair", help="finish a change of the bundle that was cut short")


def run(args: argparse.Namespace, environ: Mapping[str, str], clock: Callable[[], datetime]) -> int:
    """`live` 명령을 돌리고 종료 코드를 돌려준다. 하지 못하면 1이다. 사람이 답하는 동안 시간이 지나므로 시계를 받는다.

    @doc: knowledge/semantic/design/EngineLive.md#34-허가와-실전-연결의-코드
    @doc: knowledge/semantic/design/EngineLive.md#75-묶음을-바꾸는-명령
    """
    try:
        if not terminal.is_terminal():
            raise _NotMade("live 명령은 터미널에서 사람이 친다")
        if args.action == "revoke":
            is_removed = remove_permit(permit_folder(environ))
            print("실전 허가를 없앴다." if is_removed else "실전 허가가 없다.")
            return 0
        if args.action == "clear":
            _clear(args.reason, environ, clock())
            return 0
        if args.action != "permit":
            return _change_bundle(args, environ, clock)
        _make(args, environ, clock())
    except (_NotMade, LivePermitError, SecretError) as error:
        print(f"멈춤: {error}")
        return 1
    return 0


def _change_bundle(args: argparse.Namespace, environ: Mapping[str, str], clock: Callable[[], datetime]) -> int:
    """장부와 가리키는 파일을 바꾸는 명령들. 끝에 아직 주문을 막는 것을 말한다.

    @doc: knowledge/semantic/design/EngineLive.md#75-묶음을-바꾸는-명령
    """
    from roboframework.trading import live_change
    from roboframework.trading.live_ledger import LiveLedgerError, open_ledger

    try:
        if args.action == "open":
            open_ledger(live_change.ledger_folder(environ), at=clock())
            print("실전 장부를 열었다. 실전에 든 묶음은 아직 없다.")
            return 0
        if args.action == "leave":
            _require_line(args.reason)
        desk = live_change.open_desk(environ, clock)
        code = 0
        if args.action == "leave":
            code = _leave(args, desk)
        elif args.action == "repair":
            print(f"{live_change.repair(desk)}.")
        elif args.action == "rollback":
            print(f"앞 묶음을 다시 넣었다. {live_change.roll_back(desk).first_day}부터 쓰인다.")
        else:
            change = live_change.enter(desk, args.month, args.paper_trading_dir)
            print(f"{args.month}의 묶음을 실전에 넣었다. {change.first_day}부터 쓰인다. 주문을 켠 것은 아니다.")
    except (live_change.NotChanged, LiveLedgerError) as error:
        raise _NotMade(str(error)) from None
    for text in _still_blocking(desk.paths, environ, clock()):
        print(f"- 아직 막는 것: {text}")
    return code


def _leave(args: argparse.Namespace, desk: "LiveDesk") -> int:
    from roboframework.trading import live_change

    if problem := _keys_problem(desk.environ):
        raise _NotMade(f"{problem}. 장부에 아무것도 적지 않았다")
    keys = read_live_order_keys(desk.environ)
    check = account_check(keys.account_number, load_key(SecretPaths.from_env(desk.environ).key_file))
    if read_account(desk.paths.account_file) != check:
        raise _NotMade("저장된 키가 이 계좌 폴더의 것이 아니다. 장부에 아무것도 적지 않았다")
    _ask_number(keys.account_number, "장부에 아무것도 적지 않았다")
    if live_change.leave(desk, args.reason):
        print("장부와 가리키는 파일을 현금으로 바꿨다. 다음 거래일의 목표부터 현금이다.")
    else:
        print("07:00~18:00이라 물러나기의 요청만 남겼다. 18:10 뒤에 실전 매매 서비스가 현금으로 바꾼다. 그 서비스가 꺼져 있으면 18:00 뒤에 다시 친다.")
        day = desk.clock().astimezone(_SEOUL).date()
        if not _has_run(desk.paths, day):
            print("오늘 아침의 주문이 아직이다. 막으려면 텔레그램으로 /halt를 먼저 보낸다.")
    now = desk.clock()
    try:
        try:
            before = read_own_file(permit_folder(desk.environ), PERMIT_FILE_NAME) or {}
        except LivePermitError:
            before = {}
        image, amount = args.image or before.get("image"), args.max_account_value or before.get("max_account_value")
        if not isinstance(image, str) or not isinstance(amount, str):
            raise _NotMade("앞 허가를 읽을 수 없다. --image와 --max-account-value를 주고 live leave를 다시 친다")
        until = args.until or (now.astimezone(_SEOUL).date() + timedelta(days=MAX_DAYS[PermitLevel.SELL] - 1)).isoformat()
        given = {"level": PermitLevel.SELL.value, "image": image, "max_account_value": amount, "until": until, "reason": args.reason}
        _make(argparse.Namespace(**given), desk.environ, now, is_number_asked=True)
    except (_NotMade, LivePermitError, SecretError) as error:
        # 물러나기는 이미 적었다. 허가만 남았다고 말한다.
        print(f"팔기만 하는 허가(sell)는 만들지 못했다: {error}")
        return 1
    return 0


def _has_run(paths: AccountPaths, day: date) -> bool:
    try:
        return any(record.get("day") == day.isoformat() for record in OrderJournal(paths.folder).records() if record["type"] == "run_started")
    except JournalError:
        return False


def _require_line(reason: str) -> None:
    if not reason.strip() or len(reason) > 200 or not reason.isprintable():
        raise _NotMade("--reason은 200자까지의 한 줄이다")


def _ask_number(account_number: str, refused: str) -> None:
    if terminal.ask("이 계좌번호 여덟 자리의 끝 네 자리를 친다: ") != account_number.strip()[4:8]:
        raise _NotMade(f"끝 네 자리가 다르다. {refused}")


def _clear(reason: str, environ: Mapping[str, str], now: datetime) -> None:
    """스스로 잠근 것만 푼다. 정지, 스위치, 허가는 바꾸지 않고 무엇이 아직 막는지 말한다.

    @doc: knowledge/semantic/design/EngineLive.md#73-이상이-났을-때
    """
    from roboframework.trading.live_access import LEDGER_DIR_ENV
    from roboframework.trading.live_stop import LiveStop

    if named_account(environ) is not AccountMode.LIVE:
        raise _NotMade("ROBOFRAMEWORK_ACCOUNT가 live일 때만 푼다")
    _require_line(reason)
    if not environ.get(LEDGER_DIR_ENV, "").strip():
        raise _NotMade(f"{LEDGER_DIR_ENV}가 없다")
    try:
        paths = AccountPaths.from_env(environ)
    except ValueError as error:
        raise _NotMade(str(error)) from None
    if not os.path.lexists(paths.account_file) and not os.path.lexists(paths.live_stop_file):
        raise _NotMade("실전 계좌의 폴더가 아니다(account.json이 없다)")
    stop, journal = LiveStop(paths), OrderJournal(paths.folder)
    if stop.refusal() is None:
        print("잠겨 있지 않다.")
    else:
        with journal.lock():
            try:
                wrong, view = other_account(journal.records(), AccountMode.LIVE), journal.view()
            except JournalError as error:
                raise _NotMade(f"주문 기록을 읽을 수 없다. 고친 뒤에 푼다: {error}") from None
            if wrong is not None:
                raise _NotMade(wrong)
            if view.unfinished:
                raise _NotMade(f"끝나지 않은 회차({', '.join(view.unfinished)})가 있다. 계좌를 다시 받아들인(adopt) 뒤에 푼다")
            print(stop.refusal())
            stop.clear(reason, now)
        print("잠금을 풀었다. 계좌를 다시 받아들이지 않았으면 adopt를 먼저 한다.")
    for text in _still_blocking(paths, environ, now):
        print(f"- 아직 막는 것: {text}")


def _still_blocking(paths: AccountPaths, environ: Mapping[str, str], now: datetime) -> Sequence[str]:
    """실전의 주문을 막는 것."""
    from roboframework.trading.auto_switch import read_auto_switch
    from roboframework.trading.live_stop import LiveStop

    locked = LiveStop(paths).refusal()
    found = [] if locked is None else [locked]
    try:
        halted = RiskGate.from_env(environ, AccountMode.LIVE).halt_state()
    except RiskSettingsError:
        halted = None
    if halted is not False:
        found.append("긴급 정지가 켜져 있다" if halted else "긴급 정지를 볼 수 없다")
    if not read_auto_switch(paths, AccountMode.LIVE).enabled:
        found.append("자동 투자 스위치가 꺼져 있다")
    try:
        permit = read_permit(permit_folder(environ), now=now).permit
        if not permit.first <= now.astimezone(_SEOUL).date() <= permit.until or permit.level is PermitLevel.READ:
            found.append("오늘 주문할 수 있는 허가가 없다")
    except LivePermitError as error:
        found.append(f"쓸 수 있는 허가가 없다: {error}")
    return found


def conditions(level: PermitLevel, environ: Mapping[str, str]) -> tuple[Condition, ...]:
    """그 단계의 허가에 앞서 기계가 보는 조건 모두.

    @doc: knowledge/semantic/design/EngineLive.md#34-허가와-실전-연결의-코드
    """
    checks: Mapping[str, tuple[str, Callable[[Mapping[str, str]], str | None]]] = {
        "live_check": ("모의와 실전의 설정이 겹치지 않는다(live-check)", _live_check_problem),
        "keys": ("실전 주문용 키 셋을 읽고 계좌의 확인값을 셈할 수 있다", _keys_problem),
        "ledger": ("실전 장부가 열려 있다", _ledger_problem),
        "limits": ("실전 한도 파일에 빠진 것이 없다", _limits_problem),
        "adopted": ("첫 받아들이기를 마쳤다", _adopted_problem),
    }
    found = []
    for name in _CONDITIONS[level]:
        if name in NOT_BUILT:
            found.append(Condition(NOT_BUILT[name], "아직 볼 수 없어 모른다"))
        else:
            text, check = checks[name]
            found.append(Condition(text, check(environ), (level, name) in _CAN_OVERRIDE))
    return tuple(found)


def read_image_release(
    image: str, *, call: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run
) -> tuple[str, int]:
    """이미지의 ID와 그 안의 LIVE_RELEASE. 네트워크, 키, 붙인 폴더 없이 한 번 띄운다. 읽지 못하면 LivePermitError다.

    @doc: knowledge/semantic/design/EngineLive.md#34-허가와-실전-연결의-코드
    """
    if not image or image.startswith("-"):
        raise LivePermitError("the image name is wrong")

    def docker(*args: str) -> str:
        try:
            done = call(["docker", *args], capture_output=True, text=True, timeout=_DOCKER_SECONDS, check=True, stdin=subprocess.DEVNULL)
        except (OSError, subprocess.SubprocessError, UnicodeDecodeError) as error:
            raise LivePermitError(f"the release cannot be read from the image: {type(error).__name__}") from None
        return done.stdout.strip()

    # 이름이 그 사이에 다른 이미지를 가리키게 되어도 읽은 번호와 적은 ID가 같은 이미지의 것이게 한다.
    found = docker("image", "inspect", "--format", "{{.Id}}", image)
    if not _IMAGE_ID.fullmatch(found):
        raise LivePermitError("the image has no ID")
    printed = docker(
        "run", "--rm", "--pull", "never", "--network", "none", "--read-only", "--cap-drop", "ALL",
        "--security-opt", "no-new-privileges", "--entrypoint", "python", found, "-c", _PRINT_RELEASE,
    )  # fmt: skip
    if not re.fullmatch(r"[1-9][0-9]{0,5}", printed):
        raise LivePermitError("the image did not print its release")
    return found, int(printed)


def _make(args: argparse.Namespace, environ: Mapping[str, str], now: datetime, *, is_number_asked: bool = False) -> None:
    if named_account(environ) is not AccountMode.LIVE:
        raise _NotMade("ROBOFRAMEWORK_ACCOUNT가 live일 때만 만든다")
    level, amount, until = PermitLevel(args.level), _amount(args.max_account_value), _until(args.until)
    found = conditions(level, environ)
    for item in found:
        print(f"[{'지남' if item.problem is None else '안 됨'}] {item.text}" + (f": {item.problem}" if item.problem else ""))
    failed = [item for item in found if item.problem is not None]
    if any(not item.can_override for item in failed):
        raise _NotMade("지나지 못했거나 모르는 조건이 있어 허가를 만들지 않았다")
    if failed and terminal.ask(f"위의 문제를 두고도 모두 팔려면 '{_SELL_ANYWAY}'라고 친다: ") != _SELL_ANYWAY:
        raise _NotMade("문제를 두고 팔겠다고 하지 않아 허가를 만들지 않았다")
    folder = permit_folder(environ)
    previous = previous_release(folder)
    image, release = read_image_release(args.image)
    print(f"이미지의 주문 코드 번호: {release}. 앞 허가의 번호: {'없거나 읽을 수 없음' if previous is None else previous}")
    keys = read_live_order_keys(environ)
    check = account_check(keys.account_number, load_key(SecretPaths.from_env(environ).key_file))
    print(f"단계 {level.value}, 굴려도 되는 총자산 {amount}원, 오늘부터 {until}까지. 까닭: {args.reason}")
    if not is_number_asked:
        _ask_number(keys.account_number, "허가를 만들지 않았다")
    confirmed = _confirm_each(CONFIRMATIONS[level], now)
    write_permit(
        folder, level=level, check=check, max_account_value=amount, until=until,
        release=release, image=image, confirmed=confirmed, reason=args.reason, at=now,
    )  # fmt: skip
    print(f"실전 허가({level.value})를 만들었다.")


def _confirm_each(questions: Mapping[str, str], now: datetime) -> Sequence[Mapping[str, str]]:
    confirmed = []
    for name, text in questions.items():
        print(f"- {text}")
        if terminal.ask("  맞으면 '확인'이라고 친다: ") != "확인":
            raise _NotMade("확인하지 않은 것이 있어 허가를 만들지 않았다")
        note = terminal.ask("  무엇을 보았는지 한 줄로 적는다: ")
        if not note:
            raise _NotMade("무엇을 보았는지 적지 않아 허가를 만들지 않았다")
        confirmed.append({"name": name, "at": now.isoformat(), "note": note})
    return confirmed


def _amount(text: str) -> Decimal:
    if not re.fullmatch(r"[1-9][0-9]{0,14}", text):
        raise _NotMade("--max-account-value는 원 단위의 자연수다")
    return Decimal(text)


def _until(text: str) -> date:
    try:
        return date.fromisoformat(text)
    except ValueError:
        raise _NotMade("--until은 YYYY-MM-DD다") from None


def _live_check_problem(environ: Mapping[str, str]) -> str | None:
    # 모의 명령은 이 모듈을 올리지 않는다. 답이 None일 때만 지난 것이고, 나머지는 불러오기 실패까지 모두 거절이다.
    try:
        from roboframework.services.live_check import live_check_problem

        problem = live_check_problem(environ)
    except Exception as error:
        return f"live-check를 돌리지 못했다: {type(error).__name__}"
    if problem is None:
        return None
    return problem if isinstance(problem, str) and problem.strip() else "live-check의 답을 알 수 없다"


def _keys_problem(environ: Mapping[str, str]) -> str | None:
    try:
        keys = read_live_order_keys(environ)
        account_check(keys.account_number, load_key(SecretPaths.from_env(environ).key_file))
    except (SecretError, ValueError) as error:
        return str(error)
    return None


def _ledger_problem(environ: Mapping[str, str]) -> str | None:
    # 모의 명령은 장부와 묶음의 모듈을 올리지 않는다.
    from roboframework.trading.live_access import LEDGER_DIR_ENV
    from roboframework.trading.live_ledger import LiveLedgerError, read_ledger

    folder = environ.get(LEDGER_DIR_ENV, "").strip()
    if not folder:
        return f"{LEDGER_DIR_ENV} is not set"
    try:
        read_ledger(Path(folder))
    except LiveLedgerError as error:
        return str(error)
    return None


def _limits_problem(environ: Mapping[str, str]) -> str | None:
    try:
        return RiskGate.from_env(environ, AccountMode.LIVE).settings_problem()
    except RiskSettingsError as error:
        return str(error)


def _adopted_problem(environ: Mapping[str, str]) -> str | None:
    try:
        paths = AccountPaths.from_env(environ)
        if read_account(paths.account_file) is None:
            return "account.json does not exist"
        view = OrderJournal(paths.folder).view()
    except (LivePermitError, JournalError, ValueError) as error:
        return str(error)
    return None if view.adopted_mode == AccountMode.LIVE.value else "the live account was not adopted"
