"""증권사의 현금을 주문 기록에서 셈한 것과 견준다. 알리기만 하고 회차를 멈추거나 잠그지 않는다.

@doc: knowledge/semantic/design/EngineTrading.md#53-현금의-견줌
"""

from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from roboframework.broker import AccountSnapshot
from roboframework.market import Currency, Instrument
from roboframework.trading.records import decode_instrument, decode_request, decode_snapshot

# 비용의 어림과 반올림으로 생기는 차이. 이보다 크면 보인다. 잰 것은 문서에 있다.
# @doc: knowledge/semantic/design/EngineTrading.md#53-현금의-견줌
ALLOWANCE = Decimal(1_000)
# @doc: knowledge/semantic/design/EngineTrading.md#53-현금의-견줌
ALLOWANCE_PER_ORDER = Decimal(50)
# @doc: knowledge/semantic/design/EngineTrading.md#53-현금의-견줌
ALLOWANCE_RATE = Decimal("0.0002")
# 실전 회차에서 큰 현금 불일치로 멈출 기록 현금 대비 비율(다른 계좌 응답·미기록 큰 입출금 차단).
# @doc: knowledge/semantic/design/EngineTrading.md#53-현금의-견줌
LIVE_CASH_STOP_RATE = Decimal("0.05")
_ZERO = Decimal(0)


@dataclass(frozen=True, slots=True, kw_only=True)
class CashCheck:
    """견준 것. problem이 있으면 기록에서 셈할 수 없었던 것이고 recorded는 None이다.

    @doc: knowledge/semantic/design/EngineTrading.md#53-현금의-견줌
    """

    actual: Decimal
    recorded: Decimal | None = None
    allowance: Decimal = ALLOWANCE
    problem: str | None = None

    @property
    def difference(self) -> Decimal | None:
        """증권사의 현금에서 기록의 현금을 뺀 것. 셈할 수 없었으면 None이다.

        @doc: knowledge/semantic/design/EngineTrading.md#53-현금의-견줌
        """
        return None if self.recorded is None else self.actual - self.recorded

    @property
    def text(self) -> str | None:
        """사람에게 보일 한 줄. 까닭은 짐작하지 않는다. 다르지 않거나 셈할 수 없었으면 None이다.

        @doc: knowledge/semantic/design/EngineTrading.md#53-현금의-견줌
        """
        found = self.difference
        if found is None or abs(found) <= self.allowance:
            return None
        return f"현금이 기록보다 {abs(found):,.0f}원 {'많음' if found > 0 else '적음'}"

    @property
    def live_stop_allowance(self) -> Decimal | None:
        """실전 회차가 멈추지 않는 현금 차이 한도. 기록에서 셈할 수 없었으면 None이다.

        @doc: knowledge/semantic/design/EngineTrading.md#53-현금의-견줌
        """
        if self.recorded is None:
            return None
        return max(self.allowance, abs(self.recorded) * LIVE_CASH_STOP_RATE)

    @property
    def exceeds_live_stop(self) -> bool:
        """실전 회차에서 멈출 만큼 기록의 현금과 크게 다른지.

        @doc: knowledge/semantic/design/EngineTrading.md#53-현금의-견줌
        """
        found, limit = self.difference, self.live_stop_allowance
        return found is not None and limit is not None and abs(found) > limit


def check_cash(records: Iterable[dict[str, Any]], snapshot: AccountSnapshot) -> CashCheck:
    """마지막으로 받아들인 때의 현금에 그 뒤의 입출금과 체결을 더해 지금의 현금과 견준다. 예외를 내지 않는다.

    @doc: knowledge/semantic/design/EngineTrading.md#53-현금의-견줌
    """
    actual = _won(snapshot)
    try:
        return _check(list(records), snapshot, actual)
    except (KeyError, TypeError, ValueError, ArithmeticError, AttributeError, IndexError) as error:
        return CashCheck(actual=actual, problem=f"기록을 읽을 수 없음({type(error).__name__})")


def _check(records: list[dict[str, Any]], snapshot: AccountSnapshot, actual: Decimal) -> CashCheck:
    start = max(number for number, record in enumerate(records) if record["type"] == "adopted")
    adopted, later = decode_snapshot(records[start]["snapshot"]), records[start + 1 :]
    cash = _won(adopted) + sum((Decimal(record["amount"]) for record in later if record["type"] == "transfer"), _ZERO)
    held: dict[Instrument, Decimal] = defaultdict(lambda: _ZERO, {item.instrument: item.quantity for item in adopted.positions})
    ours = {decode_request(record["request"]).client_order_id for record in later if record["type"] == "submitting"}
    # 줄마다 그 주문의 합친 체결이라 마지막 줄만 센다. 받아들이기 앞에 낸 주문의 체결은 받아들인 현금에 이미 들었다.
    fills = {
        (record["day"], record["order_id"]): record
        for record in later
        if record["type"] == "fill" and record["client_order_id"] in ours
    }
    turnover = _ZERO
    for record in fills.values():
        quantity, is_buy = Decimal(record["filled_quantity"]), record["side"] == "buy"
        amount = quantity * Decimal(record["average_price"]) if record["filled_amount"] is None else Decimal(record["filled_amount"])
        cost = _cost(record, is_buy)
        cash -= amount + cost if is_buy else cost - amount
        held[decode_instrument(record["instrument"])] += quantity if is_buy else -quantity
        turnover += amount
    now = {item.instrument: item.quantity for item in snapshot.positions if item.quantity}
    if {instrument: quantity for instrument, quantity in held.items() if quantity} != now:
        # 적지 않은 체결이 있으면 그만큼 현금도 다르다. 틀린 수를 보이지 않는다.
        return CashCheck(actual=actual, problem="기록의 체결이 지금의 보유와 맞지 않음")
    allowance = ALLOWANCE + ALLOWANCE_PER_ORDER * len(fills) + ALLOWANCE_RATE * turnover
    if not (actual.is_finite() and cash.is_finite() and allowance.is_finite()):
        return CashCheck(actual=actual, problem="현금이나 비용이 유한한 수가 아님")
    return CashCheck(actual=actual, recorded=cash, allowance=allowance)


def _cost(record: dict[str, Any], is_buy: bool) -> Decimal:
    """증권사가 준 수수료와 세금. 하나라도 주지 않았으면 기록할 때 어림한 것이다."""
    if record["fee"] is None or (record["tax"] is None and not is_buy):
        return Decimal(record["estimated_cost"])
    return Decimal(record["fee"]) + Decimal(record["tax"] or 0)


def _won(snapshot: AccountSnapshot) -> Decimal:
    return sum((item.cash for item in snapshot.balances if item.currency is Currency.KRW), _ZERO)


# @doc: knowledge/semantic/design/EngineTrading.md#53-현금의-견줌
AUTO_ADJUST_PREFIX = "[자동보정]"


def reconcile_small_cash_diff(
    journal: Any,
    snapshot: AccountSnapshot,
    *,
    at: Any,
    account: Any,
) -> tuple[CashCheck, str | None]:
    """저녁 조회에서 작은 현금 차이(5% 이하)만 장부 `transfer` 줄로 자동 보정하고 보고 문구를 돌려준다.

    큰 차이(5% 초과)는 자동 보정하지 않고 경고 문구만 돌려준다. 미체결 주문이 있거나 다른 계좌면 건너뛴다.

    @doc: knowledge/semantic/design/EngineTrading.md#53-현금의-견줌
    """
    from datetime import datetime

    from roboframework.trading.journal import other_account

    actual = _won(snapshot)
    if snapshot.mode is not account:
        return CashCheck(actual=actual, problem="wrong account mode"), None
    if snapshot.open_orders:
        return CashCheck(actual=actual, problem="open orders present"), None
    with journal.lock():
        records = journal.records()
        if other_account(records, account) is not None:
            return CashCheck(actual=actual, problem="journal belongs to another account"), None
        # 스냅샷 조회 시각 이후에 적힌 입출금이 있으면 오래된 잔고로 보정해 지우지 않는다.
        for record in records:
            if record.get("type") == "transfer":
                try:
                    recorded_at = datetime.fromisoformat(record["at"])
                    if recorded_at.utcoffset() is None:
                        raise ValueError("naive timestamp")
                    if recorded_at >= snapshot.taken_at:
                        return CashCheck(actual=actual, problem="concurrent transfer after snapshot"), None
                except (KeyError, TypeError, ValueError):
                    return CashCheck(actual=actual, problem="invalid transfer timestamp"), None
        found = check_cash(records, snapshot)
        diff = found.difference
        if diff is None or abs(diff) <= found.allowance:
            return found, None
        direction = "많음" if diff > 0 else "적음"
        if found.exceeds_live_stop:
            return (
                found,
                f"[현금 경고] 저녁 조회 현금이 기록보다 {abs(diff):,.0f}원 {direction} (5% 초과라 자동 보정하지 않음)",
            )
        note = f"{AUTO_ADJUST_PREFIX} 저녁 조회 차액: 기록보다 {abs(diff):,.0f}원 {direction}"
        journal.append("transfer", at=at, amount=str(diff), note=note)
        return (
            found,
            f"{AUTO_ADJUST_PREFIX} 저녁 조회 결과로 장부 현금을 {diff:+,.0f}원 조정했습니다(기록보다 {abs(diff):,.0f}원 {direction}).",
        )
