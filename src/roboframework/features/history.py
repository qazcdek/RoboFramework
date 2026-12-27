"""부품이 받는 종목 하나의 지난 자료.

@doc: knowledge/semantic/design/Features.md#81-통계량
"""

import math
from array import array
from itertools import islice
from typing import TYPE_CHECKING

from .formula_text import Formula
from .formula_values import FormulaValues
from .market_view import MarketView
from .sequence import FloatSequence
from .series import AlignedSeries
from .windows import MAX_STALE_DAYS, require_day_counts

if TYPE_CHECKING:
    from .market_track import MarketTrack

_NOT_COMPUTED = math.inf


class StockTrack:
    """종목 하나의 전체 자료와, 날마다 다시 계산하지 않게 미리 구한 일수익률.

    @doc: knowledge/semantic/design/Features.md#81-통계량
    """

    def __init__(self, aligned: AlignedSeries) -> None:
        self.aligned = aligned
        self.formula_values = FormulaValues(aligned)
        # 식마다, 날마다 그날 알던 자료로 계산한 값. 여러 날의 흐름이 이것의 일부를 함께 가리킨다.
        self._daily_values: dict[str, array[float]] = {}
        # 종목 사이의 순위를 매길 시장과 그 안의 자리. MarketTrack이 채운다.
        self.market: MarketTrack | None = None
        self.market_index = 0
        self.returns: list[float | None] = []
        if aligned.known_returns is not None:
            # 거래일에 맞출 때 같은 순서로 이미 구한 값이다.
            self.returns = aligned.known_returns
            return
        for position, close in enumerate(aligned.closes):
            previous = self.reference(position - 1)
            self.returns.append(
                None
                if close is None or previous is None
                else aligned.return_between(previous, position)
            )

    def formula_value(self, formula: Formula, position: int) -> float | None:
        """그날까지의 자료로 계산한 식의 값. 계산할 수 없으면 None."""
        if not formula.root.uses_market:
            return self.formula_values.value(formula, position)
        if self.market is None:
            raise ValueError("a formula with rank needs all stocks of the market")
        return self.market.value(formula, self.market_index, position)

    def daily_values(self, formula: Formula, first: int, stop: int) -> array[float]:
        """모든 날의 단정밀도 값. first부터 stop 앞까지는 채워져 있고, 값이 없는 날은 NaN이다."""
        if formula.text not in self._daily_values:
            count = len(self.aligned.closes)
            self._daily_values[formula.text] = array("f", [_NOT_COMPUTED]) * count
        values = self._daily_values[formula.text]
        # 날마다 거의 모든 값이 이미 있으므로 하나씩 보기 전에 한꺼번에 본다.
        if all(map(math.isfinite, values[first:stop])):
            return values
        for position in range(first, stop):
            if values[position] == _NOT_COMPUTED:
                value = self.formula_value(formula, position)
                values[position] = math.nan if value is None else value
                if math.isinf(values[position]):
                    # 단정밀도에 담지 못할 만큼 큰 값이다.
                    values[position] = math.nan
        return values

    def reference(self, position: int) -> int | None:
        """기준 가격이 있는 날의 번호. 너무 오래됐거나 없으면 None."""
        if position < 0:
            return None
        last = self.aligned.last_traded[position]
        return None if last < 0 or position - last > MAX_STALE_DAYS else last


class StockHistory:
    """종목 하나의, 그날에서 끝나는 window거래일. 날은 며칠 전으로만 가리킨다.

    @doc: knowledge/semantic/design/Features.md#81-통계량
    """

    __slots__ = ("_position", "_track", "window")

    def __init__(self, track: StockTrack, position: int, window: int) -> None:
        require_day_counts(window)
        self._track = track
        self._position = position
        self.window = window

    @property
    def closes(self) -> tuple[float | None, ...]:
        """이른 날부터의 종가. 분할을 반영하고 그날 종가를 1로 맞춘다."""
        aligned, last = self._track.aligned, self._position
        return tuple(
            None
            if position < 0 or aligned.closes[position] is None
            else 1 / (1 + aligned.return_between(position, last))
            for position in range(last + 1 - self.window, last + 1)
        )

    @property
    def trading_values(self) -> tuple[float, ...]:
        """이른 날부터의 거래대금. 거래가 없던 날은 0이다."""
        first = self._position + 1 - self.window
        values = self._track.aligned.trading_values[max(first, 0) : self._position + 1]
        return (*(0.0 for _ in range(-first)), *values)

    def return_between(self, start: int, end: int) -> float | None:
        """start일 전부터 end일 전까지의 수익률. 기준 가격이 없으면 None."""
        require_day_counts(start, end)
        if not start >= end >= 0:
            raise ValueError(f"need start >= end >= 0 days ago, got {start} and {end}")
        before, after = self._reference(start), self._reference(end)
        if before is None or after is None:
            return None
        return self._track.aligned.return_between(before, after)

    def daily_returns(self, days: int) -> list[float]:
        """마지막 days일 가운데 계산할 수 있는 일수익률."""
        require_day_counts(days)
        if days < 1:
            raise ValueError(f"days must be at least 1, got {days}")
        self._require_window(days)
        end = self._position + 1
        window = islice(self._track.returns, max(end - days, 0), end)
        return [value for value in window if value is not None]

    @property
    def market(self) -> MarketView:
        """창 안에서 본 시장 전체의 요약 값. 시장의 모든 종목을 넣지 않았으면 ValueError."""
        if self._track.market is None:
            raise ValueError("market values need all stocks of the market")
        return MarketView(self._track.market, self._position, self.window)

    def evaluate(self, formula: Formula) -> float | None:
        """식의 그날 값. 계산할 수 없으면 None."""
        _require_formula(formula)
        if formula.window > self.window:
            raise ValueError(
                f"a window of {self.window} days is too short for a formula of {formula.window}"
            )
        return self._track.formula_value(formula, self._position)

    def external_value(self, name: str) -> float | None:
        """그날의 바깥 입력(Features.md 11.8, 12.8) 값. 빈값은 None이고, 자료에 그 열이 없으면 ValueError.

        채우는 쪽이 이미 그날 알던 값으로 맞춰 넘기므로 앞뒤 날을 보지 않는다.
        """
        values = self._track.aligned.external.get(name)
        if values is None:
            raise ValueError(f"the data has no column {name}; fill it before using this feature")
        return values[self._position]

    def evaluate_path(self, formula: Formula, days: int) -> FloatSequence | None:
        """마지막 days일에 저마다 그날 알던 자료로 계산한 식의 값.

        빈 날은 앞의 값으로, 처음부터 빈 날은 그 뒤의 첫 값으로 채운다. 오늘 값이 없거나 값이 있는 날이
        3분의 2보다 적으면 None이다.
        """
        _require_formula(formula)
        require_day_counts(days)
        if days < 1 or formula.window + days - 1 > self.window:
            raise ValueError(
                f"a window of {self.window} days is too short for {days} days of a formula "
                f"of {formula.window}"
            )
        stop = self._position + 1
        first = stop - days
        if first < 0:
            return None
        values = self._track.daily_values(formula, first, stop)
        path = values[first:stop]
        known = [value for value in path if not math.isnan(value)]
        if len(known) == days:
            return FloatSequence.part_of(values, first, days)
        if math.isnan(path[-1]) or 3 * len(known) < 2 * days:
            return None
        last = known[0]
        filled = []
        for value in path:
            last = last if math.isnan(value) else value
            filled.append(last)
        return FloatSequence(filled)

    def _reference(self, days_ago: int) -> int | None:
        self._require_window(days_ago)
        return self._track.reference(self._position - days_ago)

    def _require_window(self, days_ago: int) -> None:
        # 기준 가격을 창 밖에서 찾으면, 넣어 준 자료의 길이에 따라 값이 달라진다.
        if days_ago + MAX_STALE_DAYS + 1 > self.window:
            raise ValueError(
                f"a window of {self.window} days is too short to look {days_ago} days back"
            )


def _require_formula(formula: object) -> None:
    # 비슷하게 꾸민 객체를 받으면 그 메서드가 종목의 안쪽 자료를 넘겨받는다.
    if type(formula) is not Formula:
        raise TypeError(f"formula must be Formula, got {type(formula).__name__}")
