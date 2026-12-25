"""변경 목록을 종목마다의 매수 수량 상한으로 바꾼다. 조정 파일(adjust_record)의 max_quantities가 된다.

@doc: knowledge/semantic/design/EngineFeedback.md#125-조정-파일에-줄-값
"""

from collections.abc import Mapping, Sequence
from decimal import ROUND_FLOOR, Decimal
from typing import Any

from roboframework.feedback.change import ChangeError, Interpretation, PlanOrder


def approved_buys(preview: Mapping[str, Any]) -> dict[str, int]:
    """원래 미리 보기에서 위험 관리를 통과한 매수의 종목 코드 → 수량.

    @doc: knowledge/semantic/design/EngineFeedback.md#125-조정-파일에-줄-값
    """
    orders = preview.get("orders") if isinstance(preview, Mapping) else None
    if not isinstance(orders, list):
        raise ChangeError("preview orders must be a list")
    buys: dict[str, int] = {}
    for order in orders:
        if not isinstance(order, Mapping) or order.get("side") != "buy" or order.get("approved") is not True:
            continue
        symbol, quantity = order.get("symbol"), order.get("quantity")
        if not isinstance(symbol, str) or not isinstance(quantity, str) or not quantity.isdigit():
            raise ChangeError("approved buy must have a symbol and a whole quantity")
        if symbol in buys:
            raise ChangeError(f"preview lists the buy of {symbol} twice")
        buys[symbol] = int(quantity)
    return buys


def buy_caps(
    interpretation: Interpretation, orders: Sequence[PlanOrder], approved: Mapping[str, int]
) -> dict[str, int] | None:
    """원래 통과한 매수 수량을 바탕으로 변경을 적용한 상한 가운데 줄어든 것만 돌려준다.

    오늘 쉬기면 None이다. 상한은 늘 0 이상, 통과한 수량 이하다. 같은 종목에 여러 변경이 있으면
    가장 작은 것을 쓴다. 돌려준 값은 adjust_record(preview, max_quantities=...)에 그대로 넘긴다.

    @doc: knowledge/semantic/design/EngineFeedback.md#125-조정-파일에-줄-값
    """
    if interpretation.skip_day:
        return None
    by_ref = {order.ref: order for order in orders}
    caps = dict(approved)
    for change in interpretation.changes:
        if change.op == "scale_all_buys":
            targets = list(approved)
        else:
            order = by_ref.get(change.ref or "")
            if order is None or order.side != "buy":
                raise ChangeError("change points to an order that is not a buy in the list")
            if order.symbol not in approved:
                raise ChangeError(f"{order.symbol} is not an approved buy")
            targets = [order.symbol]
        for symbol in targets:
            base = approved[symbol]
            if change.op == "drop":
                value = 0
            elif change.op == "cap_quantity":
                value = min(base, change.max_quantity or 0)
            else:
                keep = change.keep if change.keep is not None else Decimal(1)
                value = int((Decimal(base) * keep).to_integral_value(rounding=ROUND_FLOOR))
            caps[symbol] = max(0, min(caps[symbol], value, base))
    return {symbol: cap for symbol, cap in sorted(caps.items()) if cap < approved[symbol]}
