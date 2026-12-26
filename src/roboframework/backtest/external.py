"""시세 밖의 입력(투자자별 매매, 공매도, 신용, 대차)을 늦추고 주식 수로 맞춘 통계량 입력의 열.

@doc: knowledge/semantic/design/Backtest.md#43-pastmarketdata
"""

import abc
import os
from bisect import bisect_right
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from fractions import Fraction

from roboframework.features import DailySeries
from roboframework.features.formula_text import EXTERNAL_INPUTS
from roboframework.features.fundamental_inputs import FUNDAMENTAL_INPUTS
from roboframework.market import Instrument, Market
from roboframework.storage.flows import FlowDataset, FlowProgressLog, FlowStore


@dataclass(frozen=True, slots=True)
class ExternalColumn:
    """입력 하나의 저장소 자리와 늦춤.

    @doc: knowledge/semantic/design/Backtest.md#43-pastmarketdata
    """

    dataset: FlowDataset
    column: str
    delay: int
    # 저장한 값에 나눌 수. 잔고율은 퍼센트라 100으로 나눠 비율로 만든다.
    divisor: int = 1


# 11.1의 여덟 입력이 읽는 저장소의 열과 11.2의 늦춤(시장의 거래일).
# @doc: knowledge/semantic/design/Backtest.md#43-pastmarketdata
EXTERNAL_COLUMNS: Mapping[str, ExternalColumn] = {
    "foreign_net": ExternalColumn(FlowDataset.INVESTOR, "foreign_net_qty", 1),
    "individual_net": ExternalColumn(FlowDataset.INVESTOR, "individual_net_qty", 1),
    "institution_net": ExternalColumn(FlowDataset.INVESTOR, "institution_net_qty", 1),
    "pension_net": ExternalColumn(FlowDataset.INVESTOR, "pension_net_qty", 1),
    "short_volume": ExternalColumn(FlowDataset.SHORT_SALE, "quantity", 1),
    "credit_balance": ExternalColumn(FlowDataset.CREDIT, "loan_balance_qty", 3),
    "credit_ratio": ExternalColumn(FlowDataset.CREDIT, "loan_balance_rate_percent", 3, 100),
    "lending_balance": ExternalColumn(FlowDataset.LOAN, "balance_qty", 3),
}
# 모든 종목을 공매도 금지로 보는 기준일의 구간(양 끝 포함, Features.md 11.3).
# @doc: knowledge/semantic/design/Backtest.md#43-pastmarketdata
SHORT_SALE_BAN = (date(2020, 3, 16), date(2025, 3, 30))
# 자리 d의 정한 시각: d의 다음 거래일 07:00(한국 시각, Features.md 11.2).
_DECISION_TIME = time(7)
# 한꺼번에 채운 구간은 그 줄의 마지막 판을 쓴다.
_LATEST = datetime(9999, 12, 31, tzinfo=UTC)
_MARKET = Market.KR
# 가장 긴 늦춤(거래일). 창 앞쪽으로 이만큼 더 읽는다.
# @doc: knowledge/semantic/design/Backtest.md#43-pastmarketdata
MAX_DELAY = max(item.delay for item in EXTERNAL_COLUMNS.values())

Point = tuple[str, date, datetime]


class ExternalSource(abc.ABC):
    """시세 밖의 자료를 판과 받은 시각으로 읽는 원천.

    @doc: knowledge/semantic/design/Backtest.md#43-pastmarketdata
    """

    @abc.abstractmethod
    def daily_since(self, dataset: FlowDataset) -> date | None:
        """자료를 날마다 모으기 시작한 날. 아직 아니면 None."""

    @abc.abstractmethod
    def read(self, dataset: FlowDataset, column: str, points: Iterable[Point]) -> dict[Point, Decimal | None]:
        """(종목, 기준일, 시각)마다 그 시각까지 받은 마지막 판의 값. 판이 없거나 빈칸이면 None.

        자료를 한 번도 받지 않았으면 ValueError.
        """


class StoredExternalSource(ExternalSource):
    """데이터 폴더의 FlowStore와 FlowProgressLog(Data.md 19절)를 읽는 원천.

    @doc: knowledge/semantic/design/Backtest.md#43-pastmarketdata
    """

    def __init__(self, data_dir: str | os.PathLike[str]) -> None:
        self._store = FlowStore(data_dir)
        self._progress = FlowProgressLog(data_dir)

    def daily_since(self, dataset: FlowDataset) -> date | None:
        return self._progress.read(_MARKET, dataset).daily_since

    def read(self, dataset: FlowDataset, column: str, points: Iterable[Point]) -> dict[Point, Decimal | None]:
        wanted = list(dict.fromkeys(points))
        if not self._progress.read(_MARKET, dataset).symbols:
            raise ValueError(f"no {dataset} data is stored; collect it before using it in an experiment")
        table = self._store.read_points(_MARKET, dataset, wanted, columns=[column])
        found: dict[Point, Decimal | None] = dict.fromkeys(wanted)
        for symbol, day, moment, value in zip(
            table["symbol"].to_pylist(),
            table["day"].to_pylist(),
            table["as_of"].to_pylist(),
            table[column].to_pylist(),
            strict=True,
        ):
            found[(symbol, day, moment)] = None if value is None else Decimal(value)
        return found


def require_stored_external(data_dir: str | os.PathLike[str], names: Sequence[str]) -> None:
    """입력들의 자료가 데이터 폴더에 한 번이라도 모였는지 본다. 아니면 까닭을 담은 ValueError.

    검사나 실험을 번호로 적기 전에 불러, 읽을 자료가 없는 것을 시험한 수에 넣지 않는다.

    @doc: knowledge/semantic/design/Backtest.md#43-pastmarketdata
    """
    later = sorted(set(names) & FUNDAMENTAL_INPUTS)
    if later:
        raise ValueError(f"quarterly financial inputs are not read yet (Features.md 12.8): {later}")
    unknown = sorted(set(names) - EXTERNAL_COLUMNS.keys())
    if unknown:
        raise ValueError(f"unknown external inputs: {unknown}")
    progress = FlowProgressLog(data_dir)
    for dataset in sorted({EXTERNAL_COLUMNS[name].dataset for name in names}, key=str):
        if not progress.read(_MARKET, dataset).symbols:
            raise ValueError(f"no {dataset} data is stored; collect it before using it in an experiment")


def external_columns(
    source: ExternalSource,
    names: Sequence[str],
    series: Mapping[Instrument, DailySeries],
    wider: Mapping[Instrument, DailySeries],
    trading_days: Sequence[date],
) -> dict[Instrument, dict[str, list[Decimal | None]]]:
    """종목마다 series의 날(그 종목의 행이 있는 날)에 맞춘 입력의 값.

    wider는 같은 종목을 MAX_DELAY일 앞부터 읽은 자료로, 기준일의 거래 여부와 배율을 안다.
    trading_days는 시장의 거래일 목록(늦춤과 다음 거래일을 센다)이다.

    @doc: knowledge/semantic/design/Backtest.md#43-pastmarketdata
    """
    later = sorted(set(names) & FUNDAMENTAL_INPUTS)
    if later:
        raise ValueError(f"quarterly financial inputs are not read yet (Features.md 12.8): {later}")
    unknown = sorted(set(names) - EXTERNAL_COLUMNS.keys())
    if unknown:
        raise ValueError(f"unknown external inputs: {unknown}")
    positions = {day: position for position, day in enumerate(trading_days)}
    plans: dict[str, dict[Instrument, list[tuple[Point, Fraction] | None]]] = {}
    for name in names:
        column = EXTERNAL_COLUMNS[name]
        since = source.daily_since(column.dataset)
        plans[name] = {
            instrument: _plan(name, column, since, instrument.symbol, item, wider[instrument], trading_days, positions)
            for instrument, item in series.items()
        }
    result: dict[Instrument, dict[str, list[Decimal | None]]] = {instrument: {} for instrument in series}
    for name, plan in plans.items():
        column = EXTERNAL_COLUMNS[name]
        points = [entry[0] for entries in plan.values() for entry in entries if entry is not None]
        values = source.read(column.dataset, column.column, points)
        exponent = EXTERNAL_INPUTS[name]
        for instrument, entries in plan.items():
            result[instrument][name] = [
                None if entry is None else _scaled(values[entry[0]], entry[1], exponent, column.divisor)
                for entry in entries
            ]
    return result


def _plan(
    name: str,
    column: ExternalColumn,
    since: date | None,
    symbol: str,
    series: DailySeries,
    wider: DailySeries,
    trading_days: Sequence[date],
    positions: Mapping[date, int],
) -> list[tuple[Point, Fraction] | None]:
    """자리마다 읽을 (종목, 기준일, 시각)과 F(t, d). 읽지 않는 자리는 None."""
    traded = {day for day, close in zip(wider.days, wider.closes, strict=True) if close is not None}
    factors = list(zip(wider.days, wider.share_factors, strict=True))
    factor_days = [day for day, _ in factors]
    entries: list[tuple[Point, Fraction] | None] = []
    for day in series.days:
        position = positions[day]
        if position < column.delay:
            entries.append(None)
            continue
        base = trading_days[position - column.delay]
        if base not in traded:
            entries.append(None)
            continue
        if name == "short_volume" and SHORT_SALE_BAN[0] <= base <= SHORT_SALE_BAN[1]:
            entries.append(None)
            continue
        moment = _LATEST if since is None or base < since else _decision_time(day, position, trading_days)
        # 기준일 다음 날부터 d일까지의 배율의 곱.
        product = Fraction(1)
        for _, factor in factors[bisect_right(factor_days, base) : bisect_right(factor_days, day)]:
            product *= factor
        entries.append(((symbol, base, moment), product))
    return entries


def _decision_time(day: date, position: int, trading_days: Sequence[date]) -> datetime:
    if position + 1 < len(trading_days):
        following = trading_days[position + 1]
    else:
        following = day + timedelta(days=1)
        while following.weekday() >= 5:
            following += timedelta(days=1)
    return datetime.combine(following, _DECISION_TIME, tzinfo=_MARKET.timezone).astimezone(UTC)


def _scaled(value: Decimal | None, factor: Fraction, exponent: int, divisor: int) -> Decimal | None:
    if value is None:
        return None
    if divisor != 1:
        value = value / divisor
    if exponent and factor != 1:
        value = value * Decimal(factor.numerator) / Decimal(factor.denominator)
    return value
