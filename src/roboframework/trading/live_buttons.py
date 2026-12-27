"""실전의 버튼 요청: 이긴 다시 배운 모델을 넣기와 되돌리기. 실전 매매 서비스의 고리가 저녁과 밤에 부른다.

버튼은 요청일 뿐이고 무엇으로 바꿀지는 장부와 제안 파일이 정한다. 증권사를 부르지 않고 허가, 잠금, 정지를 만들지도 풀지도 않는다.

@doc: knowledge/semantic/design/EngineLive.md#76-실전의-버튼
"""

import json
import os
import re
import shutil
import stat
import tempfile
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta
from pathlib import Path, PurePosixPath
from typing import Any
from zoneinfo import ZoneInfo

from roboframework.broker import AccountMode
from roboframework.experiments.live_allocation import policy_fingerprint
from roboframework.experiments.live_pointer import (
    POLICIES_FOLDER,
    LivePointer,
    LivePolicy,
    PointerKind,
    read_live_pointer,
)
from roboframework.experiments.policy_pointer import DeployedPolicy, WrongAccount, read_deployed_policy
from roboframework.services.market_days import MarketCalendarError
from roboframework.trading import bundle_month
from roboframework.trading.bundle_month import Bundle, same_bundle
from roboframework.trading.bundle_sources import month_sources, read_target_bundle
from roboframework.trading.live_change import (
    LEAVE_REQUEST_FILE,
    LiveDesk,
    LiveDeskBusy,
    NotChanged,
    _alone,
    _calendar,
    _change,
    _finished,
    _first_day,
    _go_back,
    _is_closed,
    _is_placed,
    _records,
    _require_ready_account,
    _settled,
    _trading_day,
    open_desk,
)
from roboframework.trading.live_guard import LivePermitError
from roboframework.trading.live_ledger import LiveChange, LiveLedger, LiveLedgerError, read_ledger
from roboframework.trading.live_offer import LiveOffer, read_offer
from roboframework.trading.live_permit import sync_folder
from roboframework.trading.live_stop import LiveStop

# 버튼의 동작: 실전에 넣기, 실전을 앞 묶음으로 되돌리기.
# @doc: knowledge/semantic/design/EngineLive.md#76-실전의-버튼
LIVE_REQUESTS = ("enter", "rollback")
# 되돌리기의 버튼을 듣는 거래일의 수. 누른 날 뒤의 이만큼째 거래일까지 듣는다. 넣기는 제안의 기한을 본다.
# @doc: knowledge/semantic/design/EngineLive.md#76-실전의-버튼
ROLLBACK_DAYS = 5
_DONE = {"enter": "entered", "rollback": "rolled_back"}
_NAME = re.compile(r"[A-Za-z0-9_-]{1,64}")
_START = re.compile(r"[0-9a-f]{16}")
_MONTH = re.compile(r"[0-9]{4}-(0[1-9]|1[0-2])")
_MAX_BYTES = 4096
_MOST_REQUESTS = 20
_LEFTOVER = re.compile(r"\.part-[a-z0-9_]{8}")
_SEOUL = ZoneInfo("Asia/Seoul")


@dataclass(frozen=True, slots=True, kw_only=True)
class LiveAnswer:
    """요청 하나의 답. name은 요청 파일의 이름(`.json`을 뺌), code는 `entered`, `rolled_back`, `refused`, `stale`, `broken`,
    `failed`, text는 사람에게 보일 우리말이다.

    @doc: knowledge/semantic/design/EngineLive.md#76-실전의-버튼
    """

    name: str
    action: str | None
    code: str
    text: str

    @property
    def is_final(self) -> bool:
        """끝난 답인가. 거짓이면 요청을 남겨 두고 뒤에 다시 부른다.

        @doc: knowledge/semantic/design/EngineLive.md#76-실전의-버튼
        """
        return self.code != "failed"


class _Stale(Exception):
    """지금의 장부나 제안과 맞지 않는 옛 버튼이다."""


def answer_requests(
    environ: Mapping[str, str], clock: Callable[[], datetime], requests: Path, retrain: Path | None
) -> tuple[LiveAnswer, ...]:
    """requests 폴더의 버튼 요청을 차례로 하고 답을 준다. 요청 파일은 지우지 않는다(답을 남긴 뒤 forget_request). 다시 불러도 두 번
    바꾸지 않고 같은 답이다. 바꾸지 않는 07:00~18:00이거나 요청이 없으면 빈 답이다. 실전의 자리를 알 수 없으면 NotChanged다.

    @doc: knowledge/semantic/design/EngineLive.md#76-실전의-버튼
    """
    if _is_closed(clock()):
        return ()
    found: list[LiveAnswer] = []
    desk = None
    for path in _waiting(requests):
        asked = _read_request(path)
        if asked is None:
            found.append(LiveAnswer(name=path.stem, action=None, code="broken", text="읽을 수 없는 요청이라 아무것도 바꾸지 않았다"))
            continue
        desk = desk or open_desk(environ, clock)
        action, month, start, asked_at = asked
        try:
            code, text = _do(desk, retrain, action, month, start, asked_at)
        except LiveDeskBusy:
            continue  # 다른 명령이 바꾸는 중이다. 다음에 다시 본다.
        except _Stale as error:
            code, text = "stale", str(error) or "지난 버튼이라 듣지 않는다. 실전은 그대로다"
        except (NotChanged, LiveLedgerError, LivePermitError) as error:
            code, text = _outcome(desk, action, month, start, error)
        found.append(LiveAnswer(name=path.stem, action=action, code=code, text=text))
    return tuple(found)


def forget_request(requests: Path, name: str) -> None:
    """답을 남긴 요청을 지운다. 이미 없으면 그대로다.

    @doc: knowledge/semantic/design/EngineLive.md#76-실전의-버튼
    """
    if not _NAME.fullmatch(name):
        raise ValueError(f"wrong name of a request: {name!r}")
    (requests / f"{name}.json").unlink(missing_ok=True)
    sync_folder(requests)


def rollback_button(environ: Mapping[str, str], clock: Callable[[], datetime]) -> tuple[str, str] | None:
    """실전의 되돌리기 버튼에 넣을 달과 16자(돌아갈 장부의 줄의 해시 앞자리). 돌아갈 묶음이 없으면 None, 장부를 모르면
    LiveLedgerError다.

    @doc: knowledge/semantic/design/EngineLive.md#76-실전의-버튼
    """
    entered = read_ledger(open_desk(environ, clock).ledger)
    now = entered.current
    before = entered.entered[-2] if len(entered.entered) > 1 else None
    if now is None or now.month is None or now.by == "rollback" or before is None or before.bundle is None:
        return None
    return now.month, before.sha256[:16]


# ---- 요청 --------------------------------------------------------------------------------


def _waiting(requests: Path) -> list[Path]:
    """이름이 맞는 파일(링크도 듦). 폴더가 없으면 빈 목록이다. 낯선 이름, 폴더, 파이프는 건드리지 않는다."""
    if requests.is_symlink() or not requests.is_dir():
        return []
    found = [
        path for path in requests.iterdir()
        if path.suffix == ".json" and _NAME.fullmatch(path.stem) and (path.is_symlink() or path.is_file())
    ]  # fmt: skip
    return sorted(found)[:_MOST_REQUESTS]


def _read_request(path: Path) -> tuple[str, str, str, datetime] | None:
    try:
        with open(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as stream:
            if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
                return None
            content = stream.read(_MAX_BYTES + 1)
        found = json.loads(content) if len(content) <= _MAX_BYTES else None
        action, month, start = found["action"], found["month"], found["fingerprint"]
        if set(found) != {"action", "month", "fingerprint", "asked_at"} or action not in LIVE_REQUESTS:
            return None
        asked_at = datetime.fromisoformat(found["asked_at"])
        if asked_at.utcoffset() is None:
            return None
        return (action, month, start, asked_at) if _MONTH.fullmatch(month) and _START.fullmatch(start) else None
    except (OSError, KeyError, TypeError, ValueError, OverflowError, RecursionError):
        return None


def _outcome(desk: LiveDesk, action: str, month: str, start: str, error: Exception) -> tuple[str, str]:
    """_reread의 답. 했거나 할 수 있다는 답인데 물러나는 중이면 곧 현금이 된다고 덧붙인다."""
    code, text, is_leaving = _reread(desk, action, month, start, error)
    if code != "refused" and (is_leaving or os.path.lexists(desk.ledger / LEAVE_REQUEST_FILE)):
        text = f"{text}. 물러나는 중이라 실전은 곧 현금이 된다"
    return code, text


def _reread(desk: LiveDesk, action: str, month: str, start: str, error: Exception) -> tuple[str, str, bool]:
    """못 했다는 예외가 난 뒤의 답. 장부를 다시 읽어 정한다. 이미 바뀌었으면 했다는 답이고, 바뀌었는지 모르거나 끝맺지 않았으면
    `failed`다. 바뀌지 않은 것이 확실할 때만 `refused`다. 거절이라 답한 요청이 뒤에 끝맺어지는 일이 없게 한다. 마지막은 장부에 끝맺지 않은 현금이 있는가다."""
    try:
        ledger = read_ledger(desk.ledger)
    except LiveLedgerError as unread:
        return "failed", (
            "실전 장부를 읽을 수 없어 바뀌었는지 모른다. 그동안 주문하지 않는다. 컴퓨터의 터미널에서 live repair를 친다. "
            f"요청은 남아 있어 장부가 고쳐지면 이어서 한다: {unread}"
        ), False
    if ledger.pending is not None:
        # 물러나는 중이면 현금으로 끝난다. 끝맺지 않은 묶음은 뒤에 들어갈 수 있다.
        if ledger.pending.bundle is None and os.path.lexists(desk.ledger / LEAVE_REQUEST_FILE):
            return "refused", str(error), True
        return "failed", f"바꾸기를 끝맺지 못했다. 그동안 주문하지 않는다. 요청은 남아 있어 다시 해 본다: {error}", ledger.pending.bundle is None
    try:
        told = _done(desk, ledger, action, month, start)
    except (NotChanged, OSError, ValueError, WrongAccount) as unread:
        return "failed", (
            "장부에는 버튼의 바꾸기가 들어 있는데 가리키는 파일을 확인할 수 없다. 그동안 주문하지 않는다. "
            f"컴퓨터의 터미널에서 live repair를 친다: {unread}"
        ), False
    if told is not None:
        return _DONE[action], told, False
    return "refused", str(error), False


def _done(desk: LiveDesk, ledger: LiveLedger, action: str, month: str, start: str) -> str | None:
    """이 요청대로 이미 바뀌어 있으면 그 답. 장부가 그렇다는데 파일이 맞지 않으면 예외다."""
    entered = ledger.entered
    if not entered:
        return None
    now = entered[-1]
    if action == "rollback":
        # 되돌리면 장부의 끝이 [돌아갈 것, 버린 것, 되돌린 것]이다.
        is_done = now.by == "rollback" and len(entered) > 2 and entered[-2].month == month and entered[-3].sha256[:16] == start
    else:
        is_done = now.by == "button" and now.month == month
    if not is_done:
        return None
    if not _is_placed(desk, now):
        raise NotChanged("가리키는 파일이 장부의 지금 것이 아니다")
    if action == "rollback":
        return _told_back(now)
    policy = read_live_pointer(desk.pointer).policy
    return _told(now, policy) if policy is not None and policy.fingerprint[:16] == start else None


def _do(
    desk: LiveDesk, retrain: Path | None, action: str, month: str, start: str, asked_at: datetime
) -> tuple[str, str]:
    _first_day(desk.clock())
    with _alone(desk):
        ledger = _whole(desk)
        if action == "rollback":
            return _DONE[action], _roll_back(desk, ledger, month, start, asked_at)
        return _DONE[action], _enter(desk, ledger, retrain, month, start)


def _whole(desk: LiveDesk) -> LiveLedger:
    """끊긴 버튼의 바꾸기를 파일을 보고 끝맺은 장부. 물러나기나 명령으로 넣던 것이 끝나지 않았으면 NotChanged다."""
    if not os.path.lexists(desk.ledger / LEAVE_REQUEST_FILE):
        pending = read_ledger(desk.ledger).pending
        if pending is not None and pending.bundle is not None and pending.by in ("button", "rollback"):
            _settled(desk)
    ledger = _finished(desk)
    if ledger.current is None or ledger.current.bundle is None:
        raise NotChanged("지금 실전에 든 묶음이 없다")
    if not _is_placed(desk, ledger.current):
        raise NotChanged("가리키는 파일이 장부의 지금 것이 아니다. live repair를 친다")
    return ledger


def _roll_back(desk: LiveDesk, ledger: LiveLedger, month: str, start: str, asked_at: datetime) -> str:
    entered = ledger.entered
    told = _done(desk, ledger, "rollback", month, start)  # 되돌린 바로 뒤에 끊긴 요청이다.
    if told is not None:
        return told
    if len(entered) < 2 or entered[-1].month != month or entered[-2].sha256[:16] != start:
        raise _Stale
    _require_fresh(desk, asked_at)
    return _told_back(_go_back(desk, ledger))


def _require_fresh(desk: LiveDesk, asked_at: datetime) -> None:
    """되돌리기를 누른 날 뒤의 다섯째 거래일이 지나지 않았는지 본다. 장부를 고치느라 며칠 남은 요청이 뒤늦게 되지 않게 한다."""
    now = desk.clock()
    if asked_at > now:
        raise _Stale("누른 때가 지금보다 뒤라 언제 누른 것인지 알 수 없어 듣지 않는다. 실전은 그대로다. 되돌리려면 다시 누른다")
    try:
        calendar, last = _calendar(desk.environ), asked_at.astimezone(_SEOUL).date()
        for _ in range(ROLLBACK_DAYS):
            last = _trading_day(calendar, last + timedelta(days=1))
    except (MarketCalendarError, OverflowError) as error:
        raise NotChanged(f"거래일을 알 수 없어 버튼의 기한을 볼 수 없다: {error}") from None
    if now.astimezone(_SEOUL).date() > last:
        raise _Stale(f"누른 지 오래되어({last}까지) 듣지 않는다. 실전은 그대로다. 되돌리려면 다시 누른다")


def _told_back(now: LiveChange) -> str:
    return f"실전을 앞 묶음으로 되돌렸다. {now.first_day}부터 쓰인다. 모의는 그대로다"


# ---- 넣기 --------------------------------------------------------------------------------


def _enter(desk: LiveDesk, ledger: LiveLedger, retrain: Path | None, month: str, start: str) -> str:
    """제안된 모델을 실전에 넣는다. 1층과 운용 설정은 지금 실전의 것 그대로이고 3층의 정책만 바뀐다."""
    now = ledger.entered[-1]
    assert now.bundle is not None
    try:
        pointer = read_live_pointer(desk.pointer)
    except (ValueError, WrongAccount) as error:
        raise NotChanged(f"실전의 가리키는 파일을 읽을 수 없다: {error}") from None
    if pointer.kind is not PointerKind.POLICY or pointer.policy is None:
        raise NotChanged("지금 실전에 든 것이 다시 배운 정책이 아니라서 이 버튼으로는 넣지 못한다")
    told = _done(desk, ledger, "enter", month, start)
    if told is not None:
        return told
    offer = _offer(retrain)
    if offer is None or (offer.month, offer.fingerprint[:16]) != (month, start) or not offer.is_open:
        raise _Stale
    if any(change.by == "button" and change.month == month for change in ledger.entered):
        raise NotChanged("이 판정의 모델은 이미 한 번 넣었다가 되돌린 것이라 다시 넣지 않는다")
    if desk.clock().astimezone(_SEOUL).date().isoformat() > offer.until:
        raise NotChanged(f"넣을 수 있는 날({offer.until}까지)이 지났다. 모의는 실전의 모델로 돌아간다")
    if pointer.policy.fingerprint != offer.live_fingerprint:
        raise NotChanged("판정한 뒤에 실전의 모델이 달라졌다. 다음 달의 판정을 기다린다")
    locked = LiveStop(desk.paths).refusal()
    if locked is not None:
        raise NotChanged(f"실전이 잠겨 있어 넣지 않는다. 까닭을 보고 live clear로 푼 뒤 다시 누른다: {locked}")
    _require_ready_account(desk)
    assert retrain is not None
    source = retrain / "live" / POLICIES_FOLDER / offer.policy
    found, trial = _offered_policy(source, offer, pointer)
    require_qualified(desk, now.bundle, trial, offer.fingerprint, day=_first_day(desk.clock()))
    records = _records(desk.environ)
    _place(desk, source, found, offer)
    policy = LivePolicy(
        name=offer.policy, fingerprint=offer.fingerprint, test_id=found.test_id, setting_id=found.setting.id,
        training_end=found.learned_to, month=_learned_month(found),
    )  # fmt: skip
    change = _change(
        desk, replace(now.bundle, trial=trial), replace(pointer, policy=policy), by="button", month=month, records=records
    )
    return _told(change, policy)


def _told(change: LiveChange, policy: LivePolicy) -> str:
    return (
        f"실전에 새 모델({policy.name})을 넣었다. {change.first_day}부터 쓰인다. "
        "허가가 맡기기(run)여도 바뀐 뒤 세 거래일은 승인을 받는다"
    )


def _offer(retrain: Path | None) -> LiveOffer | None:
    if retrain is None:
        raise NotChanged("다시 학습의 폴더를 알 수 없어 무엇을 넣을지 모른다")
    try:
        return read_offer(retrain)
    except ValueError as error:
        raise NotChanged(f"다시 학습의 제안을 읽을 수 없다: {error}") from None


def _offered_policy(source: Path, offer: LiveOffer, pointer: LivePointer) -> tuple[DeployedPolicy, int]:
    """제안된 정책과 그것이 나온 운용 시도의 번호. 지문이 제안과 같고 1층과 운용 설정이 지금 실전의 것이어야 한다."""
    first, policy = pointer.prediction, pointer.policy
    assert first is not None and policy is not None
    try:
        found = read_deployed_policy(source)
        origin = found.document["source"]
        learned = (origin["prediction"]["attempt"], origin["prediction"]["experiment_id"], origin["settings_id"])
        trial = origin["allocation_trial"]
        _learned_month(found)
        if type(trial) is not int:
            raise ValueError("the allocation attempt must be a number")
    except (KeyError, TypeError, ValueError) as error:
        raise NotChanged(f"제안된 정책을 읽을 수 없다: {type(error).__name__}") from None
    if policy_fingerprint(found.files) != offer.fingerprint:
        raise NotChanged("제안된 정책의 내용이 제안의 지문과 다르다")
    if learned != (first.attempt, first.experiment_id, first.settings_id) or found.setting.id != policy.setting_id:
        raise NotChanged("제안된 정책의 1층이나 운용 설정이 지금 실전의 것과 다르다")
    return found, trial


def _learned_month(found: DeployedPolicy) -> str:
    return f"{datetime.fromisoformat(found.document['finished_at']).astimezone(_SEOUL):%Y-%m}"


def require_qualified(desk: LiveDesk, bundle: Bundle, trial: int, fingerprint: str | None, *, day: date, is_first: bool = False) -> None:
    """실전이 가장 최근에 쓴 목표가 지금 묶음의 것이고, 정책을 trial과 fingerprint의 모델로 둔 그 묶음이 day에 자격이 있는지 본다.

    fingerprint가 None이면 배우지 않는 규칙이라 목표 파일의 것을 그대로 본다. is_first는 실전에 처음 든 묶음인지다. 자격이 없거나
    모르면 NotChanged다.

    @doc: knowledge/semantic/design/EngineLive.md#76-실전의-버튼
    @doc: knowledge/semantic/design/EngineLive.md#34-허가와-실전-연결의-코드
    """
    folder = desk.paths.service_targets_dir
    try:
        newest = max(folder.glob("[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9].json"), default=None)
        if newest is None:
            raise NotChanged("실전이 쓴 목표가 아직 없어 묶음의 자격을 볼 수 없다")
        file: dict[str, Any] = json.loads(newest.read_text(encoding="utf-8"))
        calendar = _calendar(desk.environ)
        if file["account"] != AccountMode.LIVE.value or \
                same_bundle(read_target_bundle(file, desk.paths, calendar), bundle) is not True:
            raise NotChanged(f"실전의 마지막 목표({newest.stem})가 지금 묶음의 것이 아니라 자격을 볼 수 없다")
        shown = file["allocation"].get("fingerprint") if fingerprint is None else fingerprint
        changed = {**file, "allocation": {**file["allocation"], "trial": trial, "fingerprint": shown}}
        answers = month_sources(desk.paths, calendar, desk.environ).qualify
        found = None if answers is None else (answers({day: changed}) or {}).get(day)
    except (AttributeError, KeyError, OSError, TypeError, ValueError, RecursionError, MarketCalendarError) as error:
        raise NotChanged(f"묶음의 자격을 볼 수 없다: {type(error).__name__}: {error}") from None
    if found is not None and is_first and not bundle_month.FIRST_NEEDS_REPLACEMENT:
        found = bundle_month.without_replacement(found)
    if found is None or found.is_qualified is not True:
        why = "모름" if found is None else ", ".join((*found.reasons, *found.unknown)) or "모름"
        raise NotChanged(f"지금의 판으로 보니 묶음에 자격이 없다: {why}")


def _place(desk: LiveDesk, source: Path, found: DeployedPolicy, offer: LiveOffer) -> None:
    """정책의 `deploy.json`과 정책 파일만 실전의 `policies/<이름>/`에 옮겨 적는다. 다 쓴 뒤에 이름을 바꾸므로 반만 있는 폴더는 없다."""
    folder = desk.pointer / POLICIES_FOLDER
    target = folder / offer.policy
    try:
        for item in desk.pointer.iterdir():  # 앞서 끊긴 우리의 임시 폴더
            if _LEFTOVER.fullmatch(item.name) and item.is_dir() and not item.is_symlink():
                shutil.rmtree(item)
        if not os.path.lexists(target):
            folder.mkdir(mode=0o700, exist_ok=True)
            inside = PurePosixPath(found.document["policy"])
            files = {"deploy.json": (source / "deploy.json").read_bytes(),
                     **{str(inside / name): content for name, content in found.files.items()}}  # fmt: skip
            part = Path(tempfile.mkdtemp(prefix=".part-", dir=desk.pointer))
            try:
                for name, content in files.items():
                    (part / name).parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                    with (part / name).open("xb") as stream:
                        stream.write(content)
                        stream.flush()
                        os.fsync(stream.fileno())
                os.rename(part, target)
            finally:
                shutil.rmtree(part, ignore_errors=True)
            sync_folder(folder)
        if target.is_symlink() or policy_fingerprint(read_deployed_policy(target).files) != offer.fingerprint:
            raise NotChanged(f"실전의 정책 폴더 {offer.policy}에 다른 내용이 있다")
    except (OSError, ValueError) as error:
        raise NotChanged(f"정책을 실전의 폴더에 옮기지 못했다: {type(error).__name__}") from None
