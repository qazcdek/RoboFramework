"""실험이 고른 부품으로 날마다의 종목군과 통계량을 계산한다.

@doc: knowledge/semantic/design/Features.md#82-종목군
"""

import math
from collections.abc import Collection, Iterable, Mapping, Sequence
from datetime import date
from decimal import Decimal
from typing import cast

from roboframework.market import AssetClass, Instrument, require_decimal

from .history import StockHistory, StockTrack
from .market_track import MarketTrack
from .parts import (
    Feature,
    FittedFeature,
    PartChoice,
    PartKind,
    SequenceFeature,
    StockFeature,
    UniverseRule,
    find_part,
)
from .sequence import FeatureValue, FloatSequence
from .series import Calendar, DailySeries, align_all
from .tool_columns import ToolColumn, find_tool_column, is_tool_column
from .windows import risk_free_name


def compute_selected_features(
    trading_days: Sequence[date],
    series: Mapping[Instrument, DailySeries],
    days: Iterable[date],
    *,
    universe: PartChoice,
    features: Sequence[PartChoice],
    horizon_days: int,
    rates: Mapping[date, Decimal] | None = None,
    indexes: Mapping[str, Mapping[date, Decimal]] | None = None,
    tool_columns: Mapping[str, ToolColumn] | None = None,
    held_by_day: Mapping[date, Collection[Instrument]] | None = None,
) -> dict[date, dict[Instrument, dict[str, FeatureValue]]]:
    """날마다 종목군을 고르고 고른 통계량을 계산한다. 하루의 키가 그날의 종목군이다.

    indexes는 지수 이름마다 날짜별 종가다. 고른 통계량이 밝힌 지수가 없으면 ValueError.
    tool_columns는 격리에서 계산한 열을 파일의 SHA-256마다 담은 것이다. 쓰는 열이나 그 열의 날이 없으면 ToolColumnError.
    held_by_day의 주식은 기본 종목군에 더한다. 그날 종가와 필요한 통계량을 갖춘 주식만 더한다.

    @doc: knowledge/semantic/design/Features.md#82-종목군
    @doc: knowledge/semantic/design/Features.md#132-읽는-부품과-설정-파일
    """
    calendar = Calendar(trading_days)
    positions = {day: calendar.position(day) for day in days}
    name = risk_free_name(horizon_days)
    risk_free = {
        day: {} if rates is None else {name: _risk_free(rates, day, horizon_days)}
        for day in positions
    }
    selection = _Selection(universe, features, tool_columns)
    selection.require_days(positions)
    holdings = {} if held_by_day is None else held_by_day
    tracks = _stock_tracks(calendar, series)
    market = MarketTrack(
        [track for _, track in tracks], indexes=_aligned_indexes(calendar, features, indexes)
    )
    try:
        return {
            day: selection.compute_day(tracks, day, position, risk_free[day], holdings.get(day, ()))
            for day, position in positions.items()
        }
    finally:
        market.release()


def universe_candidates(
    trading_days: Sequence[date],
    series: Mapping[Instrument, DailySeries],
    days: Iterable[date],
    *,
    universe: PartChoice,
    limit: int,
) -> dict[date, tuple[Instrument, ...]]:
    """날마다 종목군 부품의 점수가 높은 차례의 종목. limit개까지이고, 후보가 적으면 모두다.

    종목군은 여기서 통계량이 비는 종목을 건너뛴 것이다. 열 파일을 만들 때 물을 종목을 고르는 데 쓴다.

    @doc: knowledge/semantic/design/Features.md#131-열-파일
    """
    if limit < 1:
        raise ValueError(f"limit must be at least 1, got {limit}")
    calendar = Calendar(trading_days)
    tracks = _stock_tracks(calendar, series)
    market = MarketTrack([track for _, track in tracks], indexes={})
    selection = _Selection(universe, ())
    try:
        return {
            day: tuple(
                instrument
                for _, instrument, _ in selection.candidates(tracks, calendar.position(day))[:limit]
            )
            for day in days
        }
    finally:
        market.release()


def _stock_tracks(
    calendar: Calendar, series: Mapping[Instrument, DailySeries]
) -> list[tuple[Instrument, StockTrack]]:
    tracks = [
        (instrument, StockTrack(aligned))
        for instrument, aligned in align_all(calendar, series).items()
        if instrument.asset_class is AssetClass.STOCK
    ]
    # 종목 코드로 먼저 줄을 세워 두면, 안정 정렬이라 점수가 같을 때 코드 순서가 남는다.
    tracks.sort(key=lambda item: item[0].symbol)
    return tracks


class _Selection:
    """부품을 한 번만 찾아 두고 날마다 쓴다."""

    def __init__(
        self,
        universe: PartChoice,
        features: Sequence[PartChoice],
        tool_columns: Mapping[str, ToolColumn] | None = None,
    ) -> None:
        self._rule = cast(UniverseRule, find_part(PartKind.UNIVERSE, universe.name))
        self._rule_params = universe.params
        self._stock = []
        self._shared = []
        # 열 이름마다, 시세에서 계산하지 않고 값을 꺼내 올 열
        self._stored: dict[str, ToolColumn] = {}
        for choice in features:
            feature = cast(Feature, find_part(PartKind.FEATURE, choice.name))
            # 학습 자료로 맞추는 통계량은 시세에서 계산하지 않고 모델이 계산한다.
            if isinstance(feature, FittedFeature):
                continue
            if is_tool_column(choice):
                self._stored[feature.column(choice.params)] = find_tool_column(tool_columns, choice)
            item = (feature, choice.params, feature.column(choice.params), feature.window(choice.params))
            is_stock = isinstance(feature, StockFeature | SequenceFeature)
            (self._stock if is_stock else self._shared).append(item)

    def require_days(self, days: Iterable[date]) -> None:
        """읽을 열에 없는 날이 있으면 계산을 시작하기 앞에 거절한다."""
        days = tuple(days)
        for stored in self._stored.values():
            for day in days:
                stored.require_day(day)

    def candidates(
        self, tracks: Sequence[tuple[Instrument, StockTrack]], position: int
    ) -> list[tuple[float, Instrument, StockTrack]]:
        """점수를 낼 수 있는 종목. 점수가 높은 것부터다."""
        window = self._rule.window(self._rule_params)
        candidates = []
        for instrument, track in tracks:
            if track.aligned.closes[position] is None:
                continue
            score = self._rule.score(StockHistory(track, position, window), self._rule_params)
            if score is not None:
                candidates.append((_finite(score, self._rule.name), instrument, track))
        candidates.sort(key=lambda item: item[0], reverse=True)
        return candidates

    def compute_day(
        self,
        tracks: Sequence[tuple[Instrument, StockTrack]],
        day: date,
        position: int,
        risk_free: Mapping[str, float],
        held_stocks: Collection[Instrument],
    ) -> dict[Instrument, dict[str, FeatureValue]]:
        """그날의 종목군과 통계량."""
        size = self._rule.size(self._rule_params)
        rows: dict[Instrument, dict[str, FeatureValue]] = {}
        chosen: list[StockTrack] = []
        # 점수가 높은 순서로 내려가며 채우면, 통계량을 모든 종목에 계산하지 않아도 된다.
        for _, instrument, track in self.candidates(tracks, position):
            row = self._stock_row(instrument, track, day, position)
            if row is not None:
                rows[instrument] = row
                chosen.append(track)
                if len(chosen) == size:
                    break
        if held_stocks:
            additional = set(held_stocks).difference(rows)
            for instrument, track in tracks:
                if instrument in additional and track.aligned.closes[position] is not None:
                    row = self._stock_row(instrument, track, day, position)
                    if row is not None:
                        rows[instrument] = row
                        chosen.append(track)
        if not rows:
            return {}
        shared = {
            column: _finite(
                feature.compute([StockHistory(track, position, window) for track in chosen], params),
                column,
            )
            for feature, params, column, window in self._shared
        }
        return {instrument: row | shared | risk_free for instrument, row in rows.items()}

    def _stock_row(
        self, instrument: Instrument, track: StockTrack, day: date, position: int
    ) -> dict[str, FeatureValue] | None:
        """종목마다의 통계량. 하나라도 계산할 수 없으면 None."""
        row: dict[str, FeatureValue] = {}
        for feature, params, column, window in self._stock:
            stored = self._stored.get(column)
            if stored is None:
                value = feature.compute(StockHistory(track, position, window), params)
            else:
                value = stored.value(day, instrument)
            if value is None:
                return None
            if isinstance(feature, SequenceFeature):
                if len(value) != feature.length(params):
                    raise ValueError(
                        f"{column} must have {feature.length(params)} values, got {len(value)}"
                    )
                row[column] = value if isinstance(value, FloatSequence) else FloatSequence(value)
            else:
                row[column] = _finite(value, column)
        for feature, params, _, window in self._shared:
            if not feature.is_ready(StockHistory(track, position, window), params):
                return None
        return row


def _finite(value: float, name: str) -> float:
    if not math.isfinite(value):
        raise ValueError(f"{name} must be finite, got {value}")
    return value


def _risk_free(rates: Mapping[date, Decimal], day: date, horizon_days: int) -> float:
    """그날 알려진 연이율(%)로 예측 기간 동안 얻는 수익률."""
    if not isinstance(rates, Mapping):
        raise TypeError(f"rates must be a mapping, got {type(rates).__name__}")
    if day not in rates:
        raise ValueError(f"no risk-free rate on {day}")
    rate = require_decimal(rates[day], "risk-free rate")
    # 달력 날짜를 정수로 내리면 1거래일의 금리가 실제보다 약 30% 작아진다.
    return float(rate * (horizon_days * 7) / (5 * 100 * 365))


def _aligned_indexes(
    calendar: Calendar,
    features: Sequence[PartChoice],
    indexes: Mapping[str, Mapping[date, Decimal]] | None,
) -> dict[str, tuple[float | None, ...]]:
    """통계량이 밝힌 지수의 종가를 거래일 순서로 맞춘다. 그날 종가가 없으면 None."""
    needed = sorted(
        {
            name
            for choice in features
            for name in cast(Feature, find_part(PartKind.FEATURE, choice.name)).indexes(choice.params)
        }
    )
    given = {} if indexes is None else indexes
    missing = [name for name in needed if name not in given]
    if missing:
        raise ValueError(f"the features need closes of the indexes {missing}")
    aligned = {}
    for name in needed:
        closes = given[name]
        values = []
        for day in calendar.days:
            close = closes.get(day)
            if close is not None:
                close = float(require_decimal(close, f"{name} close on {day}"))
                if close <= 0:
                    raise ValueError(f"{name} close on {day} must be positive, got {close}")
            values.append(close)
        aligned[name] = tuple(values)
    return aligned
