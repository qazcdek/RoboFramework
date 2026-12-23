"""실험이 고른 부품으로 날마다의 종목군과 통계량을 계산한다.

@doc: knowledge/semantic/design/Features.md#82-종목군
"""

import math
from collections.abc import Iterable, Mapping, Sequence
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
) -> dict[date, dict[Instrument, dict[str, FeatureValue]]]:
    """날마다 종목군을 고르고 고른 통계량을 계산한다. 하루의 키가 그날의 종목군이다.

    indexes는 지수 이름마다 날짜별 종가다. 고른 통계량이 밝힌 지수가 없으면 ValueError.

    @doc: knowledge/semantic/design/Features.md#82-종목군
    """
    calendar = Calendar(trading_days)
    positions = {day: calendar.position(day) for day in days}
    name = risk_free_name(horizon_days)
    risk_free = {
        day: {} if rates is None else {name: _risk_free(rates, day, horizon_days)}
        for day in positions
    }
    tracks = [
        (instrument, StockTrack(aligned))
        for instrument, aligned in align_all(calendar, series).items()
        if instrument.asset_class is AssetClass.STOCK
    ]
    # 종목 코드로 먼저 줄을 세워 두면, 안정 정렬이라 점수가 같을 때 코드 순서가 남는다.
    tracks.sort(key=lambda item: item[0].symbol)
    market = MarketTrack(
        [track for _, track in tracks], indexes=_aligned_indexes(calendar, features, indexes)
    )
    selection = _Selection(universe, features)
    try:
        return {
            day: selection.compute_day(tracks, position, risk_free[day])
            for day, position in positions.items()
        }
    finally:
        market.release()


class _Selection:
    """부품을 한 번만 찾아 두고 날마다 쓴다."""

    def __init__(self, universe: PartChoice, features: Sequence[PartChoice]) -> None:
        self._rule = cast(UniverseRule, find_part(PartKind.UNIVERSE, universe.name))
        self._rule_params = universe.params
        self._stock = []
        self._shared = []
        for choice in features:
            feature = cast(Feature, find_part(PartKind.FEATURE, choice.name))
            # 학습 자료로 맞추는 통계량은 시세에서 계산하지 않고 모델이 계산한다.
            if isinstance(feature, FittedFeature):
                continue
            item = (feature, choice.params, feature.column(choice.params), feature.window(choice.params))
            is_stock = isinstance(feature, StockFeature | SequenceFeature)
            (self._stock if is_stock else self._shared).append(item)

    def compute_day(
        self,
        tracks: Sequence[tuple[Instrument, StockTrack]],
        position: int,
        risk_free: Mapping[str, float],
    ) -> dict[Instrument, dict[str, FeatureValue]]:
        window = self._rule.window(self._rule_params)
        candidates = []
        for instrument, track in tracks:
            if track.aligned.closes[position] is None:
                continue
            score = self._rule.score(StockHistory(track, position, window), self._rule_params)
            if score is not None:
                candidates.append((_finite(score, self._rule.name), instrument, track))
        candidates.sort(key=lambda item: item[0], reverse=True)
        size = self._rule.size(self._rule_params)
        rows: dict[Instrument, dict[str, FeatureValue]] = {}
        chosen: list[StockTrack] = []
        # 점수가 높은 순서로 내려가며 채우면, 통계량을 모든 종목에 계산하지 않아도 된다.
        for _, instrument, track in candidates:
            row = self._stock_row(track, position)
            if row is not None:
                rows[instrument] = row
                chosen.append(track)
                if len(chosen) == size:
                    break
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

    def _stock_row(self, track: StockTrack, position: int) -> dict[str, FeatureValue] | None:
        """종목마다의 통계량. 하나라도 계산할 수 없으면 None."""
        row: dict[str, FeatureValue] = {}
        for feature, params, column, window in self._stock:
            value = feature.compute(StockHistory(track, position, window), params)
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
