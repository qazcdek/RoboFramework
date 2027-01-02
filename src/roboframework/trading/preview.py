"""시험 회차의 주문 미리 보기 파일(roboframework.order-preview 판 1).

@doc: knowledge/semantic/design/EngineTrading.md#98-주문-미리-보기-파일
"""

import json
import os
import tempfile
from collections.abc import Mapping
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any

from roboframework.allocation import CostModel, TradeSide
from roboframework.broker import OrderSide
from roboframework.market import AssetClass, Currency, Instrument, Market
from roboframework.trading.cash_check import CashCheck
from roboframework.trading.runner import RunResult
from roboframework.trading.split import parent_order_id
from roboframework.trading.targets import TargetFile

_FORMAT = "roboframework.order-preview"
_FORMAT_VERSION = 1
_ZERO = Decimal(0)


def preview_record(
    result: RunResult,
    *,
    target: TargetFile,
    day: date,
    price_day: date,
    prices: Mapping[Instrument, Decimal],
    cost_model: CostModel,
    skip_threshold: Decimal = Decimal("0.005"),
) -> dict[str, Any] | None:
    """시험 회차의 결과로 미리 보기 JSON을 만든다. 판정까지 가지 못했으면 None이다.

    @doc: knowledge/semantic/design/EngineTrading.md#98-주문-미리-보기-파일
    """
    state, allocation = result.account, result.allocation
    if state is None or allocation is None:
        return None
    costs = cost_model.on(day)
    weights = target.target.weights
    review_holdings = getattr(result, "review_holdings", frozenset())
    cash_after = state.cash
    orders: list[dict[str, Any]] = []
    # 나눈 매도는 (나누기 앞의 이름, 통과)마다 한 항목으로 합친다(6.4).
    merged: dict[tuple[str, bool], dict[str, Any]] = {}
    # 조정 파일로 돈 회차면 주문마다 조정 전 수량을 붙인다(9.10).
    original = None if result.adjusted is None else allocation.trades
    for decision in result.decisions:
        request = decision.request
        instrument = request.instrument
        price = prices[instrument]
        amount = request.quantity * price * instrument.multiplier
        if decision.approved:
            selling = request.side is OrderSide.SELL
            cost = costs.estimate(
                side=TradeSide.SELL if selling else TradeSide.BUY,
                instrument=instrument,
                quantity=int(request.quantity),
                price=price,
            )
            cash_after += amount - cost if selling else -(amount + cost)
        entry: dict[str, Any] = {
            "symbol": instrument.symbol,
            "side": request.side.value,
            "quantity": _text(request.quantity),
            "price": _text(price),
            "amount": _text(amount),
            "held_before": _text(state.holdings.get(instrument, _ZERO)),
            "target_weight": _text(weights.get(instrument, _ZERO)),
            "approved": decision.approved,
            "reasons": [rejection.reason.value for rejection in decision.rejections],
        }
        if original is not None:
            # 조정은 매수만 바꾼다. 나눈 매도의 항목은 그 항목의 수량이다.
            entry["original_quantity"] = (
                entry["quantity"] if request.side is OrderSide.SELL else _text(abs(original.get(instrument, 0)))
            )
        if request.client_order_id in result.unsplittable:
            entry["unsplittable"] = True
        parent = parent_order_id(request.client_order_id)
        if parent != request.client_order_id:
            whole = merged.setdefault((parent, decision.approved), entry)
            if whole is not entry:
                _merge_piece(whole, entry)
                continue
            entry["pieces"] = 1
        orders.append(entry)
    value = state.cash + sum(
        (
            quantity * prices[instrument]
            for instrument, quantity in state.holdings.items()
            if _allocated(instrument) and instrument in prices
        ),
        _ZERO,
    )
    unfilled = []
    for instrument, weight in sorted(weights.items(), key=lambda item: item[0].symbol):
        if (
            weight <= 0
            or allocation.target_shares.get(instrument, 0) > 0
            or (
                instrument.market is Market.KR
                and instrument.asset_class is AssetClass.STOCK
                and instrument.symbol in review_holdings
            )
        ):
            continue
        price = prices[instrument]
        allotted = weight * value
        if weight < skip_threshold:
            reason = "below_skip_threshold"
        elif price * instrument.multiplier > allotted:
            reason = "below_one_share"
        else:
            reason = "budget_short"
        unfilled.append(
            {
                "symbol": instrument.symbol,
                "target_weight": _text(weight),
                "price": _text(price),
                "allotted": _text(allotted),
                "reason": reason,
            }
        )
    return {
        "format": _FORMAT,
        "format_version": _FORMAT_VERSION,
        "day": day.isoformat(),
        "price_day": price_day.isoformat(),
        "attempt": target.attempt,
        "equity": _text(state.equity),
        "cash_before": _text(state.cash),
        "cash_after": _text(cash_after),
        "target_cash": _text(target.cash),
        "orders": orders,
        "unfilled": unfilled,
        "issues": [
            {
                "kind": issue.kind.value,
                "symbol": None if issue.instrument is None else issue.instrument.symbol,
                "detail": issue.detail,
            }
            for issue in result.issues
        ],
        **({"review_holdings": sorted(review_holdings)} if review_holdings else {}),
        **({} if (cash := getattr(result, "cash", None)) is None else {"cash_check": _cash(cash)}),  # 칸이 없는 옛 결과도 받는다
    }


def write_preview(path: Path, record: Mapping[str, Any]) -> None:
    """미리 보기를 같은 폴더의 임시 파일에 권한 600으로 써서 이름을 바꾼다.

    @doc: knowledge/semantic/design/EngineTrading.md#98-주문-미리-보기-파일
    """
    text = json.dumps(record, ensure_ascii=False, indent=2) + "\n"
    descriptor, temporary = tempfile.mkstemp(dir=path.parent, prefix=".preview-")
    try:
        os.chmod(temporary, 0o600)
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            stream.write(text)
        os.replace(temporary, path)
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise


def _cash(found: CashCheck) -> dict[str, Any]:
    if found.recorded is None:
        return {"actual": _text(found.actual), "text": None, "problem": found.problem}
    return {
        "actual": _text(found.actual),
        "recorded": _text(found.recorded),
        "allowance": _text(found.allowance),
        "text": found.text,
        "problem": None,
    }


def _merge_piece(whole: dict[str, Any], piece: Mapping[str, Any]) -> None:
    for name in ("quantity", "amount", "original_quantity"):
        if name in whole:
            whole[name] = _text(Decimal(whole[name]) + Decimal(piece[name]))
    whole["reasons"] += [reason for reason in piece["reasons"] if reason not in whole["reasons"]]
    whole["pieces"] += 1


def _allocated(instrument: Instrument) -> bool:
    return instrument.currency is Currency.KRW and instrument.asset_class in (AssetClass.STOCK, AssetClass.ETF)


def _text(value: Decimal | int) -> str:
    # 저장 일봉의 소수 넷째 자리(10000.0000) 같은 꼬리 0을 떼고 지수 표기를 쓰지 않는다.
    text = format(Decimal(value), "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return text or "0"
