"""실전 회차가 증권사를 부르기 앞과 주문마다 스스로 보는 검사. 하나라도 모르면 까닭을 돌려주고 주문하지 않는다.

@doc: knowledge/semantic/design/EngineTrading.md#82-실전에서만-보는-것
"""

import enum
import json
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import TYPE_CHECKING
from zoneinfo import ZoneInfo

from roboframework.broker import AccountMode, OrderSide
from roboframework.market import require_aware, require_decimal
from roboframework.services.market_days import HOLIDAYS_ENV, MarketCalendar, MarketCalendarError
from roboframework.services.telegram_folder import TELEGRAM_DIR_ENV, TelegramFolder
from roboframework.trading.accounts import AccountPaths

if TYPE_CHECKING:
    from roboframework.trading.live_stop import LiveStop

_SEOUL = ZoneInfo("Asia/Seoul")
# @doc: knowledge/semantic/design/EngineTrading.md#82-실전에서만-보는-것
START_WITHIN = timedelta(minutes=30)
# @doc: knowledge/semantic/design/EngineTrading.md#82-실전에서만-보는-것
ORDER_WITHIN = timedelta(minutes=45)
# 묶음이나 정책이 바뀐 뒤 `run` 허가도 승인을 받는 거래일 수.
# @doc: knowledge/semantic/design/EngineTrading.md#82-실전에서만-보는-것
ASK_DAYS_AFTER_CHANGE = 3
# 허가 때문에 멈춘 글. 텔레그램에 그대로 가므로 할 일까지 적는다. 까닭은 뒤에 붙는다.
# @doc: knowledge/semantic/design/EngineTrading.md#82-실전에서만-보는-것
NO_PERMIT = "쓸 수 있는 실전 허가가 없어 멈췄어요. 이어 가려면 컴퓨터의 터미널에서 `live permit`으로 허가를 만드세요"
_REQUEST_FORMAT = ("roboframework.live-request", 1)


class LivePermitError(Exception):
    """쓸 수 있는 허가나 계좌의 짝이 없다. 까닭의 글에는 값이 없다.

    @doc: knowledge/semantic/design/EngineLive.md#34-허가와-실전-연결의-코드
    @doc: knowledge/semantic/design/EngineTrading.md#82-실전에서만-보는-것
    """


class PermitLevel(enum.StrEnum):
    """허가의 단계.

    @doc: knowledge/semantic/design/EngineTrading.md#82-실전에서만-보는-것
    """

    READ = "read"
    ASK = "ask"
    RUN = "run"
    SELL = "sell"


@dataclass(frozen=True, slots=True, kw_only=True)
class LivePermit:
    """유효한지 확인된 허가에서 회차가 쓰는 값. 파일은 live_permit이 읽고 확인한다.

    @doc: knowledge/semantic/design/EngineTrading.md#82-실전에서만-보는-것
    """

    level: PermitLevel
    max_account_value: Decimal
    first: date
    until: date

    def __post_init__(self) -> None:
        if not isinstance(self.level, PermitLevel):
            raise TypeError(f"level must be PermitLevel, got {type(self.level).__name__}")
        if require_decimal(self.max_account_value, "max_account_value") <= 0:
            raise ValueError("max_account_value must be positive")


def _unknown() -> None:
    return None


def _account_unknown() -> str:
    return "the live account is unknown"


def _targets_unknown(path: Path, sha256: str | None, day: date) -> str:
    return "the live bundle is unknown"


def _leaving_unknown() -> str:
    return "whether the live bundle is being left is unknown"


def _cannot_record() -> None:
    raise LivePermitError("the live account is unknown")


@dataclass(frozen=True, slots=True, kw_only=True)
class LiveInputs:
    """밖에서 받는 답. 기본은 모두 모름이라 주지 않으면 언제나 거절된다. 명령은 LiveAccess.inputs를 준다.

    @doc: knowledge/semantic/design/EngineTrading.md#82-실전에서만-보는-것
    """

    permit: Callable[[], LivePermit | None] = _unknown
    bundle_since: Callable[[], date | None] = _unknown
    # 허가, account.json, 연결을 만든 키가 한 계좌의 것이 아니면 까닭.
    wrong_account: Callable[[], str | None] = _account_unknown
    # (목표 파일, 읽은 바이트의 해시, 날) → 목표의 묶음이 장부의 지금 것이 아니면 까닭.
    wrong_targets: Callable[[Path, str | None, date], str | None] = _targets_unknown
    # 물러나기의 요청이 끝나지 않았거나 있는지 볼 수 없으면 까닭. 앞 묶음으로 사지 않게 한다.
    leaving: Callable[[], str | None] = _leaving_unknown
    # 첫 받아들이기가 첫 줄을 쓰기 앞에 부른다.
    record_account: Callable[[], None] = _cannot_record
    # 연결과 회차가 함께 쓰는 잠금. 회차가 건 표로 연결도 주문을 보내게 한다. 없으면 LiveGuard가 만든다.
    stop: "LiveStop | None" = None


class LiveGuard:
    """실전 계좌 하나의 검사. 물을 때마다 허가, 휴장일, 요청, 답을 새로 읽는다.

    @doc: knowledge/semantic/design/EngineTrading.md#82-실전에서만-보는-것
    """

    def __init__(
        self, *, paths: AccountPaths, inputs: LiveInputs, holidays: Path | None, telegram: Path | None
    ) -> None:
        # live_stop은 이 모듈의 예외를 쓴다.
        from roboframework.trading.live_stop import LiveStop

        self.stop = inputs.stop or LiveStop(paths)
        self._paths = paths
        self._inputs = inputs
        self._calendar = None if holidays is None else MarketCalendar(holidays)
        self._telegram = None if telegram is None else TelegramFolder(telegram)

    @classmethod
    def from_env(cls, paths: AccountPaths, inputs: LiveInputs, environ: Mapping[str, str]) -> "LiveGuard":
        """휴장일 파일과 텔레그램 폴더를 환경 변수에서 읽는다. 없으면 모름이다.

        @doc: knowledge/semantic/design/EngineTrading.md#82-실전에서만-보는-것
        """
        holidays, telegram = (environ.get(name, "").strip() for name in (HOLIDAYS_ENV, TELEGRAM_DIR_ENV))
        return cls(
            paths=paths,
            inputs=inputs,
            holidays=Path(holidays) if holidays else None,
            telegram=Path(telegram) if telegram else None,
        )

    def permit_refusal(self, day: date) -> str | None:
        """그날 쓸 수 있는 허가가 없으면 까닭. 조회만 하는 명령도 본다.

        @doc: knowledge/semantic/design/EngineTrading.md#82-실전에서만-보는-것
        """
        permit, problem = self._permit()
        return problem or _period_refusal(permit, day)

    def account_cap(self) -> Decimal | None:
        """허가의 max_account_value. 허가가 없으면 None이다.

        @doc: knowledge/semantic/design/EngineTrading.md#82-실전에서만-보는-것
        """
        permit, _ = self._permit()
        return None if permit is None else permit.max_account_value

    def wrong_account(self) -> str | None:
        """허가, account.json, 연결을 만든 키가 한 계좌의 것이 아니면 까닭.

        @doc: knowledge/semantic/design/EngineTrading.md#82-실전에서만-보는-것
        """
        return self._inputs.wrong_account()

    def wrong_targets(self, path: Path, sha256: str | None, day: date) -> str | None:
        """목표 파일의 묶음이 실전 장부의 지금 것이 아니면 까닭.

        @doc: knowledge/semantic/design/EngineTrading.md#82-실전에서만-보는-것
        """
        return self._inputs.wrong_targets(path, sha256, day)

    def record_account(self) -> None:
        """첫 받아들이기의 account.json을 만든다.

        @doc: knowledge/semantic/design/EngineTrading.md#82-실전에서만-보는-것
        """
        self._inputs.record_account()

    def _permit(self) -> tuple[LivePermit | None, str | None]:
        try:
            return self._inputs.permit(), None
        except LivePermitError as error:
            return None, f"{NO_PERMIT}. 까닭: {error}"

    def refusal(
        self,
        *,
        now: datetime,
        targets_sha256: str | None,
        cash_only: bool,
        dry_run: bool,
        placing: OrderSide | None = None,
    ) -> str | None:
        """회차를 시작하거나(placing이 None) 주문 하나를 내면 안 되는 까닭. 되면 None이다.

        @doc: knowledge/semantic/design/EngineTrading.md#82-실전에서만-보는-것
        """
        day = require_aware(now, "now").astimezone(_SEOUL).date()
        permit, problem = self._permit()
        problem = problem or _period_refusal(permit, day)
        if problem is not None or permit is None:
            return problem
        wrong = self._inputs.wrong_account()
        if wrong is not None:
            return wrong
        if permit.level is PermitLevel.READ and not dry_run:
            return "지금 실전 허가는 보기만 하는 것(read)이라 주문하지 않아요. 주문하려면 컴퓨터의 터미널에서 `live permit`으로 새로 만드세요"
        if permit.level is PermitLevel.SELL and (not cash_only or placing is OrderSide.BUY):
            return "지금 실전 허가는 모두 팔기만 하는 것(sell)이라 이 주문은 하지 않아요. 다시 사려면 `live permit`으로 새로 만드세요"
        is_buying = placing is OrderSide.BUY or (placing is None and not cash_only)
        if is_buying and permit.level is not PermitLevel.SELL and not dry_run:
            leaving = self._inputs.leaving()
            if leaving is not None:
                return leaving
        if self._calendar is None:
            return f"{HOLIDAYS_ENV} is not set, so the trading day is unknown"
        try:
            if not self._calendar.is_trading_day(day):
                return f"{day} is not a trading day"
            opening = datetime.combine(day, self._calendar.open_time(day), tzinfo=_SEOUL)
            if dry_run:
                return None
            window = START_WITHIN if placing is None else ORDER_WITHIN
            if not opening <= now <= opening + window:
                return f"{now.astimezone(_SEOUL):%H:%M:%S} is not within {window} after the opening {opening:%H:%M}"
            return self._approval_refusal(permit.level, day, targets_sha256, now)
        except MarketCalendarError as error:
            return f"the trading day is unknown: {error}"
        except RecursionError:
            return "the trading day is unknown: the holiday file is nested too deeply"

    def _approval_refusal(self, level: PermitLevel, day: date, digest: str | None, now: datetime) -> str | None:
        if level is PermitLevel.SELL:
            return None
        if level is PermitLevel.RUN:
            since = self._inputs.bundle_since()
            if since is None or since > day:
                return "the first day of the current bundle is unknown"
            if not self._is_new(since, day):
                return None
        if not digest:
            return "the hash of the targets is unknown"
        request_id = live_request_id(day, digest)
        request = _read_request(self._paths.live_request_file(request_id))
        if request is None:
            return f"no readable approval request {request_id}"
        named = (request["request_id"], request["account"], request["day"], request["targets_sha256"])
        if named != (request_id, AccountMode.LIVE.value, day.isoformat(), digest):
            return f"the approval request {request_id} is for other targets, day or account"
        try:
            answer = None if self._telegram is None else self._telegram.read_answer(request_id)
        except RecursionError:
            return f"the answer to {request_id} is nested too deeply"
        if answer is None:
            return f"no answer to {request_id}"
        if answer.decision != "approved":
            return f"{request_id} was rejected"
        if answer.expired or not request["asked_at"] <= answer.answered_at < request["expires_at"]:
            return f"the answer to {request_id} is not between the request and its expiry"
        if answer.answered_at > now:
            return f"the answer to {request_id} is in the future"
        return None

    def _is_new(self, since: date, day: date) -> bool:
        # since부터 day까지의 거래일이 셋 이하인가. since가 멀어도 거래일 셋을 찾으면 멈춘다.
        assert self._calendar is not None
        count = 0
        while day >= since:
            count += self._calendar.is_trading_day(day)
            if count > ASK_DAYS_AFTER_CHANGE:
                return False
            day -= timedelta(days=1)
        return True


def live_request_id(day: date, targets_sha256: str) -> str:
    """실전 승인 요청의 이름. 매매 서비스와 주문 명령이 같은 이름을 쓴다.

    @doc: knowledge/semantic/design/EngineTrading.md#82-실전에서만-보는-것
    """
    return f"live-trade-{day.isoformat()}-{targets_sha256[:8]}"


def _period_refusal(permit: LivePermit | None, day: date) -> str | None:
    if permit is None:
        return NO_PERMIT
    if day > permit.until:
        return f"실전 허가의 기간이 {permit.until}에 끝나 멈췄어요. 이어 가려면 컴퓨터의 터미널에서 `live permit`으로 다시 만드세요"
    if day < permit.first:
        return f"실전 허가는 {permit.first}부터라 멈췄어요. 그날까지 기다리거나 `live permit`으로 다시 만드세요"
    return None


def _read_request(path: Path) -> dict | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if (data["format"], data["format_version"]) != _REQUEST_FORMAT:
            return None
        times = {
            name: require_aware(datetime.fromisoformat(data[name]), name) for name in ("asked_at", "expires_at")
        }
        return {name: data[name] for name in ("request_id", "account", "day", "targets_sha256")} | times
    except (OSError, ValueError, KeyError, TypeError, RecursionError):
        return None
