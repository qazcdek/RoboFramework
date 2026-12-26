"""모의 체결과 백테스트의 체결·비용 모델을 견주기(M6-T5).

주문 기록과 저장된 원주가 일봉만 읽는다. 주문하지 않고 계좌나 증권사 API를 부르지 않는다. 날마다 주문 하나에
한 줄을 만들고, 한 달의 줄을 묶어 백테스트의 체결 모델이 실제보다 후한지 박한지를 말한다. 바꾸기는 사람에게
권하기만 한다.

@doc: knowledge/semantic/design/EngineTrading.md#911-모의-체결과-백테스트의-견줌
"""

import math
import statistics
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Any

from roboframework.allocation import CostModel
from roboframework.allocation.costs import TradeSide
from roboframework.market import Bar, Market
from roboframework.trading.records import decode_request
from roboframework.trading.split import parent_order_id

# 견줌 줄의 판(결과에 적음).
# @doc: knowledge/semantic/design/EngineTrading.md#911-모의-체결과-백테스트의-견줌
COMPARE_FORMAT_VERSION = 1
# 백테스트가 상한가·하한가로 잠겼다고 보는 전날 종가 대비 움직임(backtest의 find_locked와 같은 값).
# @doc: knowledge/semantic/design/EngineTrading.md#911-모의-체결과-백테스트의-견줌
LOCK_MOVE = Decimal("0.29")
# 한 달의 보정을 권하려면 있어야 하는 체결된 주문 수와 날 수.
# @doc: knowledge/semantic/design/EngineTrading.md#911-모의-체결과-백테스트의-견줌
MIN_FILLED_ORDERS = 200
# @doc: knowledge/semantic/design/EngineTrading.md#911-모의-체결과-백테스트의-견줌
MIN_DAYS = 15
# 차이가 날 묶음 오차의 이만큼 배를 넘고(우연이 아님), 미끄러짐이면 이만큼(bp) 넘을 때만(쓸모 있는 크기) 권한다.
# @doc: knowledge/semantic/design/EngineTrading.md#911-모의-체결과-백테스트의-견줌
Z_TO_RECOMMEND = 2.0
# @doc: knowledge/semantic/design/EngineTrading.md#911-모의-체결과-백테스트의-견줌
MATERIAL_BP = 5.0


@dataclass(frozen=True, slots=True)
class CompareRow:
    """주문 하나의 견줌.

    `status`는 `filled`, `partial`, `unfilled`(낸 주문인데 체결 줄이 없음), `rejected`(위험 관리), `not_placed`
    (통과했는데 내지 않음), `place_failed`다. 값은 모르면 None이다. `slippage`는 시가와의 차이를 방향에 맞춰 잰
    것(양수면 시가보다 나쁘게 체결, 비율), `model_slippage`는 같은 봉에서 백테스트의 삼각 분포가 기대하는 값,
    `quantile`은 삼각 분포(저가, 시가, 고가)의 누적분포로 잰 체결 가격의 자리를 나쁜 쪽이 1이 되게 바꾼 것이다
    (백테스트가 맞으면 0~1에 고르게 퍼진다).

    @doc: knowledge/semantic/design/EngineTrading.md#911-모의-체결과-백테스트의-견줌
    """

    day: date
    client_order_id: str
    symbol: str
    side: str
    ordered_quantity: int
    status: str
    reason: str | None = None
    filled_quantity: int = 0
    average_price: Decimal | None = None
    open: Decimal | None = None
    high: Decimal | None = None
    low: Decimal | None = None
    slippage: float | None = None
    model_slippage: float | None = None
    range_position: float | None = None
    quantile: float | None = None
    backtest_fills: bool | None = None
    backtest_cost: Decimal | None = None
    estimated_cost: Decimal | None = None
    fee: Decimal | None = None
    tax: Decimal | None = None
    seconds_to_fill: float | None = None
    missing: str | None = None

    def to_document(self) -> dict[str, Any]:
        """JSON으로 적을 모양(수는 글, 날짜는 ISO).

        @doc: knowledge/semantic/design/EngineTrading.md#911-모의-체결과-백테스트의-견줌
        """
        document: dict[str, Any] = {}
        for name in self.__slots__:  # type: ignore[attr-defined]
            value = getattr(self, name)
            if isinstance(value, Decimal):
                value = str(value)
            elif isinstance(value, date):
                value = value.isoformat()
            elif isinstance(value, float):
                value = round(value, 8)
            document[name] = value
        return document


@dataclass(frozen=True)
class DayComparison:
    """하루의 견줌: 주문마다의 줄. 그날을 견줄 수 없으면 `missing`에 까닭(`no_run`, `no_orders`, `no_bars`,
    `no_fills`)이 있고 줄은 비었다.

    @doc: knowledge/semantic/design/EngineTrading.md#911-모의-체결과-백테스트의-견줌
    """

    day: date
    rows: tuple[CompareRow, ...] = ()
    missing: str | None = None

    def to_document(self) -> dict[str, Any]:
        """JSON으로 적을 모양.

        @doc: knowledge/semantic/design/EngineTrading.md#911-모의-체결과-백테스트의-견줌
        """
        return {"format": "roboframework.fill-compare", "format_version": COMPARE_FORMAT_VERSION,
                "day": self.day.isoformat(), "missing": self.missing,
                "rows": [row.to_document() for row in self.rows]}


def triangular_cdf(price: Decimal, low: Decimal, mode: Decimal, high: Decimal) -> float | None:
    """저가 low, 시가 mode, 고가 high의 삼각 분포에서 price 이하일 확률. 고가가 저가보다 크지 않으면 None.

    @doc: knowledge/semantic/design/EngineTrading.md#911-모의-체결과-백테스트의-견줌
    """
    a, c, b, x = float(low), float(mode), float(high), float(price)
    if b <= a:
        return None
    if x <= a:
        return 0.0
    if x >= b:
        return 1.0
    if x <= c:
        return (x - a) ** 2 / ((b - a) * (c - a)) if c > a else 0.0
    return 1.0 - (b - x) ** 2 / ((b - a) * (b - c)) if b > c else 1.0


def compare_day(records: Iterable[Mapping[str, Any]], bars: Mapping[str, Sequence[Bar]], day: date,
                cost_model: CostModel) -> DayComparison:
    """그날(서울 날짜) 회차의 주문마다 견줌 줄을 만든다. records는 주문 기록의 줄, bars는 종목 코드마다 그날과
    그 앞 며칠의 원주가 일봉(전날 종가로 잠긴 날을 가림)이다. 회차가 없으면 `no_run`, 회차는 있는데 `decision` 줄이
    하나도 없으면 `no_orders`(낸 주문 없음, 일봉을 보지 않음), 그날의 봉이 하나도 없으면 `no_bars`, 낸 주문이 있는데 그날의 `fill` 줄이 하나도 없으면(체결 기록을 아직 안 함) `no_fills`로 비운다. 종목의
    봉이 없으면 그 줄의 `missing`이 `no_bar`다.

    @doc: knowledge/semantic/design/EngineTrading.md#911-모의-체결과-백테스트의-견줌
    """
    lines = list(records)
    runs = {line["run"] for line in lines if line.get("type") == "run_started" and line.get("day") == day.isoformat()}
    if not runs:
        return DayComparison(day, missing="no_run")
    if not any(line.get("type") == "decision" and line.get("run") in runs for line in lines):
        # 회차가 판단 전에 멈춘 날(휴장, 자동 투자 끔, 오류): 일봉과 관계없이 낸 주문이 없다.
        return DayComparison(day, missing="no_orders")
    today_bars = {symbol: _bar_on(series, day) for symbol, series in bars.items()}
    if not any(bar is not None for bar in today_bars.values()):
        return DayComparison(day, missing="no_bars")
    submitted: dict[str, datetime] = {}
    placed: set[str] = set()
    failed: dict[str, str] = {}
    finished: dict[str, str] = {}
    decisions: list[Mapping[str, Any]] = []
    for line in lines:
        kind = line.get("type")
        if kind in ("decision", "submitting", "placed", "place_failed", "run_finished") and line.get("run") not in runs:
            continue
        if kind == "run_finished":
            finished[line["run"]] = str(line.get("status"))
        elif kind == "decision":
            decisions.append(line)
        elif kind == "submitting":
            submitted[line["request"]["client_order_id"]] = datetime.fromisoformat(line["at"])
        elif kind == "placed":
            placed.add(line["client_order_id"])
        elif kind == "place_failed":
            failed[line["client_order_id"]] = str(line.get("error") or "error").split(":", 1)[0]
    # 증권사 주문 번호마다 뒤의 줄이 그 번호의 합친 체결이다. 정정하면 한 주문에 번호가 여럿이다.
    by_number: dict[str, dict[str, Mapping[str, Any]]] = {}
    for line in lines:
        if line.get("type") == "fill" and line.get("day") == day.isoformat():
            by_number.setdefault(line["client_order_id"], {})[str(line.get("order_id"))] = line
    fills = {order_id: _merge_fills(tuple(numbers.values())) for order_id, numbers in by_number.items()}
    if placed and not fills:
        return DayComparison(day, missing="no_fills")
    costs = cost_model.on(day)
    stop = next(iter(finished.values()), None) if len(finished) == 1 else None
    rows = [_row(decision, day, bars, submitted, placed, failed, fills, costs, stop) for decision in decisions]
    return DayComparison(day, tuple(rows))


@dataclass(frozen=True)
class Estimate:
    """묶은 값 하나: 평균, 날로 묶은 오차, 주문 수, 날 수. 날이 둘보다 적으면 오차는 None.

    @doc: knowledge/semantic/design/EngineTrading.md#911-모의-체결과-백테스트의-견줌
    """

    mean: float | None
    error: float | None
    orders: int
    days: int

    def to_document(self) -> dict[str, Any]:
        """JSON으로 적을 모양.

        @doc: knowledge/semantic/design/EngineTrading.md#911-모의-체결과-백테스트의-견줌
        """
        return {"mean": None if self.mean is None else round(self.mean, 8),
                "error": None if self.error is None else round(self.error, 8),
                "orders": self.orders, "days": self.days}


@dataclass(frozen=True)
class MonthSummary:
    """한 달의 보정 판단. 값마다 Estimate이고, `quantile_spread`는 주문들의 `quantile`의 표준편차(백테스트가 맞으면
    약 0.289, 1/√12), `statuses`는 주문 상태마다의 수, `no_fills_days`는 `no_fills`로 비운 날의 수, `verdict`는 한
    줄의 말, `recommend`는 사람에게 권하는 바꾸기(없으면 빈 목록), `reasons`는 권하지 않는 까닭이다.

    @doc: knowledge/semantic/design/EngineTrading.md#911-모의-체결과-백테스트의-견줌
    """

    first_day: date
    last_day: date
    slippage: Estimate
    excess_over_triangular: Estimate
    quantile: Estimate
    shortfall: Estimate
    verdict: str
    quantile_spread: float | None = None
    statuses: Mapping[str, int] = field(default_factory=dict)
    no_fills_days: int = 0
    recommend: tuple[str, ...] = ()
    reasons: tuple[str, ...] = ()
    missing_days: Mapping[str, str] = field(default_factory=dict)

    def to_document(self) -> dict[str, Any]:
        """JSON으로 적을 모양.

        @doc: knowledge/semantic/design/EngineTrading.md#911-모의-체결과-백테스트의-견줌
        """
        return {"format": "roboframework.fill-calibration", "format_version": COMPARE_FORMAT_VERSION,
                "first_day": self.first_day.isoformat(), "last_day": self.last_day.isoformat(),
                "slippage": self.slippage.to_document(),
                "excess_over_triangular": self.excess_over_triangular.to_document(),
                "quantile": self.quantile.to_document(), "shortfall": self.shortfall.to_document(),
                "quantile_spread": None if self.quantile_spread is None else round(self.quantile_spread, 8),
                "statuses": dict(self.statuses), "no_fills_days": self.no_fills_days,
                "verdict": self.verdict, "recommend": list(self.recommend), "reasons": list(self.reasons),
                "missing_days": dict(self.missing_days)}


def summarize(days: Sequence[DayComparison]) -> MonthSummary:
    """여러 날(보통 한 달)의 견줌을 묶는다. 같은 날의 주문은 함께 움직이므로 값마다 먼저 날의 평균을 내고, 날
    평균들의 평균과 그 표준오차(날의 표준편차 ÷ √날 수)로 잰다.

    - `slippage`: 시가 대비 미끄러짐(양수가 나쁨). 백테스트 `open` 모델의 가정은 0이다.
    - `excess_over_triangular`: 미끄러짐 − 같은 봉의 삼각 분포 기대값. `triangular` 모델이 맞으면 0이다.
    - `quantile`: 삼각 분포의 자리(나쁜 쪽이 1). 맞으면 0.5다.
    - `shortfall`: 백테스트라면 다 체결됐을 주문 가운데 다 체결되지 않은 몫(1 − 체결된 몫). 백테스트는 0이다.

    나눠 판 매도의 조각은 수량으로 가중 평균해 주문 하나로 센다(6.4). `statuses`는 조각마다다.

    판단: 체결된 주문이 MIN_FILLED_ORDERS, 날이 MIN_DAYS 이상일 때만 권한다. 차이가 오차의 Z_TO_RECOMMEND배를
    넘고, 미끄러짐이면 MATERIAL_BP도 넘어야 한다. 자동으로 바꾸지 않는다.

    @doc: knowledge/semantic/design/EngineTrading.md#911-모의-체결과-백테스트의-견줌
    """
    if not days:
        raise ValueError("days must not be empty")
    filled = [row for comparison in days for row in comparison.rows
              if row.status in ("filled", "partial") and row.missing is None and row.slippage is not None]
    fillable = [row for comparison in days for row in comparison.rows
                if row.backtest_fills and row.status in ("filled", "partial", "unfilled") and row.missing is None]
    slippage = _clustered(filled, lambda row: row.slippage, _filled)
    excess = _clustered([row for row in filled if row.model_slippage is not None],
                        lambda row: row.slippage - row.model_slippage, _filled)  # type: ignore[operator]
    quantile = _clustered([row for row in filled if row.quantile is not None], lambda row: row.quantile, _filled)
    shortfall = _clustered(fillable, lambda row: 1.0 - row.filled_quantity / row.ordered_quantity,
                           lambda row: row.ordered_quantity)
    quantiles = [_pooled(group, lambda row: row.quantile, _filled)
                 for group in _by_order([row for row in filled if row.quantile is not None])]
    spread = statistics.pstdev(quantiles) if len(quantiles) >= 2 else None
    statuses: dict[str, int] = {}
    for comparison in days:
        for row in comparison.rows:
            statuses[row.status] = statuses.get(row.status, 0) + 1
    no_fills = sum(1 for comparison in days if comparison.missing == "no_fills")
    reasons: list[str] = []
    if slippage.orders < MIN_FILLED_ORDERS:
        reasons.append(f"filled orders {slippage.orders} < {MIN_FILLED_ORDERS}")
    if slippage.days < MIN_DAYS:
        reasons.append(f"days {slippage.days} < {MIN_DAYS}")
    recommend: list[str] = []
    if not reasons:
        if _beyond(excess, MATERIAL_BP / 10000):
            recommend.append(f"triangular fills are {'generous' if excess.mean > 0 else 'harsh'} by "  # type: ignore[operator]
                             f"{abs(excess.mean) * 10000:.1f}bp per order; review the fill model")  # type: ignore[operator]
        if _beyond(slippage, MATERIAL_BP / 10000):
            recommend.append(f"actual fills are {abs(slippage.mean) * 10000:.1f}bp per order "  # type: ignore[operator]
                             f"{'worse' if slippage.mean > 0 else 'better'} than the open fill model")  # type: ignore[operator]
        if _beyond(shortfall, 0.0) and shortfall.mean > 0:  # type: ignore[operator]
            recommend.append(f"{shortfall.mean:.2%} of fillable quantity was not filled on the mock server; "
                             "find the cause before adding a fill failure rate")  # type: ignore[operator]
    return MonthSummary(
        first_day=min(comparison.day for comparison in days), last_day=max(comparison.day for comparison in days),
        slippage=slippage, excess_over_triangular=excess, quantile=quantile, shortfall=shortfall,
        verdict=_verdict(excess, shortfall, bool(reasons), statuses, no_fills), quantile_spread=spread,
        statuses=statuses, no_fills_days=no_fills, recommend=tuple(recommend), reasons=tuple(reasons),
        missing_days={comparison.day.isoformat(): comparison.missing for comparison in days
                      if comparison.missing is not None})


def _verdict(excess: Estimate, shortfall: Estimate, too_few: bool, statuses: Mapping[str, int], no_fills: int) -> str:
    # 평균만 본다. 고루 퍼졌는지는 quantile과 quantile_spread를 따로 본다.
    lost = ", ".join(f"{name} {statuses[name]}" for name in ("rejected", "not_placed", "place_failed")
                     if statuses.get(name))
    tail = (f"; not traded: {lost}" if lost else "") + (f"; days without fills {no_fills}" if no_fills else "")
    if excess.mean is None or excess.error is None:
        return "not enough fills to say" + tail
    side = "generous" if excess.mean > 0 else "harsh"
    sure = abs(excess.mean) > Z_TO_RECOMMEND * excess.error
    word = f"backtest fills look {side}" if sure else "backtest fills match within error"
    text = (f"{word}: actual minus triangular {excess.mean * 10000:+.1f}bp ± {excess.error * 10000:.1f}bp "
            f"over {excess.days} days, {excess.orders} orders")
    if shortfall.mean:
        text += f"; unfilled {shortfall.mean:.2%} where backtest fills all"
    return text + tail + (" (too few to recommend)" if too_few else "")


def _beyond(estimate: Estimate, material: float) -> bool:
    if estimate.mean is None or estimate.error is None:
        return False
    return abs(estimate.mean) > Z_TO_RECOMMEND * estimate.error and abs(estimate.mean) > material


def _filled(row: CompareRow) -> int:
    return row.filled_quantity


def _by_order(rows: Sequence[CompareRow]) -> list[list[CompareRow]]:
    """나눠 판 매도의 조각을 주문 하나로 묶는다. 조각이 아닌 줄은 저마다 하나다."""
    groups: dict[tuple[Any, ...], list[CompareRow]] = {}
    for index, row in enumerate(rows):
        parent = parent_order_id(row.client_order_id)
        key = (index,) if parent == row.client_order_id else (row.day, parent)
        groups.setdefault(key, []).append(row)
    return list(groups.values())


def _pooled(rows: Sequence[CompareRow], value: Any, weight: Any) -> float:
    total = sum(weight(row) for row in rows)
    if len(rows) == 1 or total <= 0:
        return statistics.fmean(float(value(row)) for row in rows)
    return math.fsum(float(value(row)) * weight(row) for row in rows) / total


def _clustered(rows: Sequence[CompareRow], value: Any, weight: Any) -> Estimate:
    by_day: dict[date, list[float]] = {}
    orders = _by_order(rows)
    for group in orders:
        by_day.setdefault(group[0].day, []).append(_pooled(group, value, weight))
    means = [statistics.fmean(values) for values in by_day.values()]
    if not means:
        return Estimate(None, None, 0, 0)
    error = statistics.stdev(means) / math.sqrt(len(means)) if len(means) >= 2 else None
    return Estimate(statistics.fmean(means), error, len(orders), len(means))


def _row(decision: Mapping[str, Any], day: date, bars: Mapping[str, Sequence[Bar]], submitted: Mapping[str, datetime],
         placed: set[str], failed: Mapping[str, str], fills: Mapping[str, Mapping[str, Any]],
         costs: CostModel, run_status: str | None) -> CompareRow:
    request = decode_request(decision["request"])
    order_id = request.client_order_id
    symbol = request.instrument.symbol
    side = request.side.value
    quantity = int(request.quantity)
    base = {"day": day, "client_order_id": order_id, "symbol": symbol, "side": side, "ordered_quantity": quantity}
    series = bars.get(symbol, ())
    bar = _bar_on(series, day)
    locked = _locked(series, day, bar)
    shape: dict[str, Any] = {}
    if bar is not None:
        backtest_fills = not ((side == "buy" and locked == "up") or (side == "sell" and locked == "down"))
        shape = {"open": bar.open, "high": bar.high, "low": bar.low, "backtest_fills": backtest_fills}
        if bar.open > 0:
            shape["backtest_cost"] = costs.estimate(side=TradeSide(side), instrument=request.instrument,
                                                    quantity=quantity, price=bar.open)
    missing = None if bar is not None else "no_bar"
    if not decision.get("approved"):
        reasons = ",".join(str(item.get("reason")) for item in decision.get("rejections") or [])
        return CompareRow(**base, status="rejected", reason=reasons or "rejected", missing=missing, **shape)
    if order_id in failed:
        return CompareRow(**base, status="place_failed", reason=failed[order_id], missing=missing, **shape)
    if order_id not in placed:
        # 내지 않은 까닭은 회차의 끝 상태로 적는다(앞 주문의 실패, 긴급 정지, 자동 투자 끔, 멈춤).
        reason = (f"not_submitted:{run_status}" if run_status else "not_submitted") if order_id not in submitted \
            else "unknown_result"
        return CompareRow(**base, status="not_placed", reason=reason, missing=missing, **shape)
    fill = fills.get(order_id)
    if fill is None:
        reason = f"locked_{locked}" if locked else "no_fill_record"
        return CompareRow(**base, status="unfilled", reason=reason, missing=missing, **shape)
    filled = int(Decimal(fill["filled_quantity"]))
    price = Decimal(fill["average_price"])
    status = "filled" if filled >= quantity else "partial"
    measured: dict[str, Any] = {}
    if bar is not None and bar.open > 0:
        sign = 1 if side == "buy" else -1
        measured["slippage"] = sign * float((price - bar.open) / bar.open)
        mean = (bar.low + bar.open + bar.high) / 3
        measured["model_slippage"] = sign * float((mean - bar.open) / bar.open)
        if bar.high > bar.low:
            measured["range_position"] = float((price - bar.low) / (bar.high - bar.low))
        cdf = triangular_cdf(price, bar.low, bar.open, bar.high)
        if cdf is not None:
            measured["quantile"] = cdf if side == "buy" else 1.0 - cdf
    notified = fill.get("notified_at")
    seconds = None
    if notified and order_id in submitted:
        seconds = (datetime.fromisoformat(notified) - submitted[order_id]).total_seconds()
    return CompareRow(
        **base, status=status, reason=None if status == "filled" else "partial_fill", filled_quantity=filled,
        average_price=price, estimated_cost=_decimal(fill.get("estimated_cost")), fee=_decimal(fill.get("fee")),
        tax=_decimal(fill.get("tax")), seconds_to_fill=seconds, missing=missing, **shape, **measured)


def _bar_on(series: Sequence[Bar], day: date) -> Bar | None:
    for bar in series:
        if bar.start.astimezone(Market.KR.timezone).date() == day:
            return bar
    return None


def _locked(series: Sequence[Bar], day: date, bar: Bar | None) -> str | None:
    if bar is None or bar.high != bar.low:
        return None
    before = [item for item in series if item.start.astimezone(Market.KR.timezone).date() < day and item.close > 0]
    if not before:
        return None
    move = (bar.open - before[-1].close) / before[-1].close
    if move >= LOCK_MOVE:
        return "up"
    if move <= -LOCK_MOVE:
        return "down"
    return None


def _merge_fills(lines: Sequence[Mapping[str, Any]]) -> Mapping[str, Any]:
    """한 주문의 증권사 주문 번호마다의 마지막 `fill` 줄을 합친다: 수량과 비용은 더하고(하나라도 모르면 None),
    가격은 수량으로 가중 평균, 통보 시각은 가장 늦은 것."""
    if len(lines) == 1:
        return lines[0]
    quantities = [Decimal(str(line["filled_quantity"])) for line in lines]
    total = sum(quantities, Decimal(0))
    amount = sum((quantity * Decimal(str(line["average_price"])) for quantity, line in zip(quantities, lines,
                                                                                         strict=True)), Decimal(0))
    merged: dict[str, Any] = {"filled_quantity": str(total),
                              "average_price": str(amount / total) if total > 0 else str(lines[-1]["average_price"])}
    for name in ("fee", "tax", "estimated_cost"):
        values = [line.get(name) for line in lines]
        merged[name] = None if any(value is None for value in values) else \
            str(sum((Decimal(str(value)) for value in values), Decimal(0)))
    notified = [line["notified_at"] for line in lines if line.get("notified_at")]
    merged["notified_at"] = max(notified, key=datetime.fromisoformat) if len(notified) == len(lines) else None
    return merged


def _decimal(value: object) -> Decimal | None:
    return None if value is None else Decimal(str(value))


class CompareDateError(Exception):
    """견줄 날이 날짜 셈의 끝(앞 14일이나 다음 날이 없는 0001-01-14 앞, 9999-12-31)에 걸림. 기록의 탓이 아니므로
    ValueError가 아니다(명령은 2, API는 400).

    @doc: knowledge/semantic/design/EngineTrading.md#911-모의-체결과-백테스트의-견줌
    """


def run_days(records: Iterable[Mapping[str, Any]]) -> list[date]:
    """주문 기록에서 회차(`run_started`)가 있는 날들(이른 차례).

    @doc: knowledge/semantic/design/EngineTrading.md#911-모의-체결과-백테스트의-견줌
    """
    return sorted({date.fromisoformat(line["day"]) for line in records
                   if line.get("type") == "run_started" and isinstance(line.get("day"), str)})


def comparison_document(records: Sequence[Mapping[str, Any]], data_dir: Any, *, day: date | None = None,
                        month: tuple[int, int] | None = None,
                        names: Mapping[str, str] | None = None) -> dict[str, Any]:
    """`compare`의 출력: day를 주면 하루 문서(DayComparison.to_document), month(해, 달)를 주면
    `{"month", "days", "summary"}`(그달에 회차가 없으면 `"summary": null, "missing": "no_run"`). 저장된 원주가
    일봉(`RawDailyBarStore(data_dir)`)을 그 날들과 앞 14일만 읽는다. names를 주면 줄마다 종목 이름 `name`(모르면
    None)을 더한다(엔진 API, EngineApi.md 2.28). 일봉을 읽지 못하면 storage의 DailyBarError·StorageError가, 줄의
    모양이 틀리면(회차 날짜가 깨진 것 포함, 날을 주었어도) KeyError·TypeError·ValueError·ArithmeticError가 그대로
    난다. 날이 날짜 셈의 끝에 걸리면 CompareDateError다. 아무것도 쓰지 않는다.

    @doc: knowledge/semantic/design/EngineTrading.md#911-모의-체결과-백테스트의-견줌
    @doc: knowledge/semantic/design/EngineApi.md#228-체결-견줌
    """
    from roboframework.allocation import KisCostModel
    from roboframework.storage import RawDailyBarStore

    if (day is None) == (month is None):
        raise TypeError("give exactly one of day and month")
    label = None if month is None else f"{month[0]:04d}-{month[1]:02d}"
    known = run_days(records)  # 회차 날짜가 깨진 기록은 날을 주어도 여기서 ValueError로 멈춘다.
    if day is not None:
        days = [day]
    else:
        days = [item for item in known if (item.year, item.month) == month]
        if not days:
            return {"month": label, "days": [], "summary": None, "missing": "no_run"}
    if days[0] < date.min + timedelta(days=14) or days[-1] >= date.max:
        raise CompareDateError(f"{days[0].isoformat()}..{days[-1].isoformat()} is at the end of the calendar")
    symbols = sorted({line["request"]["instrument"]["symbol"] for line in records
                      if line.get("type") == "decision" and isinstance(line.get("request"), dict)})
    store = RawDailyBarStore(data_dir)
    found = store.read_bars(Market.KR, days[0] - timedelta(days=14), days[-1], symbols) if symbols else {}
    bars = {instrument.symbol: series for instrument, series in found.items()}
    cost_model = KisCostModel.bankis()
    comparisons = [compare_day(records, bars, item, cost_model) for item in days]
    documents = [item.to_document() for item in comparisons]
    if names is not None:
        for document in documents:
            document["rows"] = [{**row, "name": names.get(str(row.get("symbol")))} for row in document["rows"]]
    if day is not None:
        return documents[0]
    return {"month": label, "days": documents, "summary": summarize(comparisons).to_document()}
