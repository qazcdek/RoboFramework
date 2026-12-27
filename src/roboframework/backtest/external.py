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
_ONE = Fraction(1)
# 한 번에 늦추고 읽는 종목 수. 자리마다의 계획과 읽은 값은 이만큼만 들고 있다.
_BATCH = 100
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

    def read_columns(
        self, dataset: FlowDataset, columns: Sequence[str], points: Sequence[Point]
    ) -> dict[str, dict[Point, Decimal | None]]:
        """같은 자리들의 여러 열. 열마다 read를 부른 것과 같다. 한 번에 읽을 수 있는 원천이 바꾼다."""
        return {column: self.read(dataset, column, points) for column in columns}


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
        return self.read_columns(dataset, [column], list(points))[column]

    def read_columns(
        self, dataset: FlowDataset, columns: Sequence[str], points: Sequence[Point]
    ) -> dict[str, dict[Point, Decimal | None]]:
        wanted = list(dict.fromkeys(points))
        if not self._progress.read(_MARKET, dataset).symbols:
            raise ValueError(f"no {dataset} data is stored; collect it before using it in an experiment")
        table = self._store.read_points(_MARKET, dataset, wanted, columns=columns)
        keys = [table[name].to_pylist() for name in ("symbol", "day", "as_of")]
        result = {}
        for column in columns:
            found: dict[Point, Decimal | None] = dict.fromkeys(wanted)
            for symbol, day, moment, value in zip(*keys, table[column].to_pylist(), strict=True):
                found[(symbol, day, moment)] = None if value is None else Decimal(value)
            result[column] = found
        return result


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


def add_external(
    source: ExternalSource,
    names: Sequence[str],
    series: Mapping[Instrument, DailySeries],
    wider: Mapping[Instrument, DailySeries],
    trading_days: Sequence[date],
) -> dict[Instrument, DailySeries]:
    """series의 종목마다 입력의 열을 더한 자료. 종목의 차례는 series와 같다.

    종목을 나눠 읽어, 자리마다의 계획과 Decimal 값을 모든 종목만큼 한꺼번에 들지 않는다. 종목마다의 값은
    다른 종목에 매이지 않으므로 어떻게 나눠도 같다. 저장소의 파일이 종목 코드로 나뉘어 있어 코드 차례로 나눈다.
    wider와 trading_days는 external_columns와 같다.

    @doc: knowledge/semantic/design/Backtest.md#43-pastmarketdata
    """
    ordered = sorted(series, key=lambda item: item.symbol)
    result = dict(series)
    # 종목이 하나도 없어도 한 번은 불러, 이름과 자료가 있는지를 앞과 같이 본다.
    for start in range(0, max(len(ordered), 1), _BATCH):
        batch = {item: series[item] for item in ordered[start : start + _BATCH]}
        for instrument, columns in external_columns(source, names, batch, wider, trading_days).items():
            result[instrument] = series[instrument].with_external(columns)
    return result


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
    # 자료와 늦춤이 같은 입력은 읽을 자리도 같다. 계획을 한 번만 세우고 열들을 함께 읽는다.
    groups: dict[tuple[FlowDataset, int], list[str]] = {}
    for name in names:
        groups.setdefault((EXTERNAL_COLUMNS[name].dataset, EXTERNAL_COLUMNS[name].delay), []).append(name)
    result: dict[Instrument, dict[str, list[Decimal | None]]] = {instrument: {} for instrument in series}
    for (dataset, delay), group in groups.items():
        since = source.daily_since(dataset)
        moments: dict[date, datetime] = {}
        plan = {
            instrument: _plan(
                dataset, delay, since, instrument.symbol, item, wider[instrument], trading_days, positions, moments
            )
            for instrument, item in series.items()
        }
        points = [entry[0] for entries in plan.values() for entry in entries if entry is not None]
        read = source.read_columns(dataset, [EXTERNAL_COLUMNS[name].column for name in group], points)
        for name in group:
            column = EXTERNAL_COLUMNS[name]
            values = read[column.column]
            exponent = EXTERNAL_INPUTS[name]
            for instrument, entries in plan.items():
                result[instrument][name] = [
                    None if entry is None else _scaled(values[entry[0]], entry[1], exponent, column.divisor)
                    for entry in entries
                ]
    return result


def _plan(
    dataset: FlowDataset,
    delay: int,
    since: date | None,
    symbol: str,
    series: DailySeries,
    wider: DailySeries,
    trading_days: Sequence[date],
    positions: Mapping[date, int],
    moments: dict[date, datetime],
) -> list[tuple[Point, Fraction] | None]:
    """자리마다 읽을 (종목, 기준일, 시각)과 F(t, d). 읽지 않는 자리는 None."""
    traded = {day for day, close in zip(wider.days, wider.closes, strict=True) if close is not None}
    factors = [(day, factor) for day, factor in zip(wider.days, wider.share_factors, strict=True) if factor != 1]
    factor_days = [day for day, _ in factors]
    entries: list[tuple[Point, Fraction] | None] = []
    for day in series.days:
        position = positions[day]
        if position < delay:
            entries.append(None)
            continue
        base = trading_days[position - delay]
        if base not in traded:
            entries.append(None)
            continue
        if dataset is FlowDataset.SHORT_SALE and SHORT_SALE_BAN[0] <= base <= SHORT_SALE_BAN[1]:
            entries.append(None)
            continue
        if since is None or base < since:
            moment = _LATEST
        else:
            moment = moments.get(day) or moments.setdefault(day, _decision_time(day, position, trading_days))
        # 기준일 다음 날부터 d일까지의 배율의 곱.
        product = _ONE
        if factors:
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
