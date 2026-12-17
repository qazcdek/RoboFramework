"""부품이 받는 종목 하나의 지난 자료.

@doc: knowledge/semantic/design/Features.md#81-통계량
"""

from itertools import islice
from typing import TYPE_CHECKING

from .formula_text import Formula
from .formula_values import FormulaValues
from .series import AlignedSeries
from .windows import MAX_STALE_DAYS

if TYPE_CHECKING:
    from .market_track import MarketTrack


class StockTrack:
    """종목 하나의 전체 자료와, 날마다 다시 계산하지 않게 미리 구한 일수익률.

    @doc: knowledge/semantic/design/Features.md#81-통계량
    """

    def __init__(self, aligned: AlignedSeries) -> None:
        self.aligned = aligned
        self.formula_values = FormulaValues(aligned)
        # 종목 사이의 순위를 매길 시장과 그 안의 자리. MarketTrack이 채운다.
        self.market: MarketTrack | None = None
        self.market_index = 0
        self.returns: list[float | None] = []
        for position, close in enumerate(aligned.closes):
            previous = self.reference(position - 1)
            self.returns.append(
                None
                if close is None or previous is None
                else aligned.return_between(previous, position)
            )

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
        if not start >= end >= 0:
            raise ValueError(f"need start >= end >= 0 days ago, got {start} and {end}")
        before, after = self._reference(start), self._reference(end)
        if before is None or after is None:
            return None
        return self._track.aligned.return_between(before, after)

    def daily_returns(self, days: int) -> list[float]:
        """마지막 days일 가운데 계산할 수 있는 일수익률."""
        if days < 1:
            raise ValueError(f"days must be at least 1, got {days}")
        self._require_window(days)
        end = self._position + 1
        window = islice(self._track.returns, max(end - days, 0), end)
        return [value for value in window if value is not None]

    def evaluate(self, formula: Formula) -> float | None:
        """식의 그날 값. 계산할 수 없으면 None."""
        if formula.window > self.window:
            raise ValueError(
                f"a window of {self.window} days is too short for a formula of {formula.window}"
            )
        if not formula.root.uses_market:
            return self._track.formula_values.value(formula, self._position)
        if self._track.market is None:
            raise ValueError("a formula with rank needs all stocks of the market")
        return self._track.market.value(formula, self._track.market_index, self._position)

    def _reference(self, days_ago: int) -> int | None:
        self._require_window(days_ago)
        return self._track.reference(self._position - days_ago)

    def _require_window(self, days_ago: int) -> None:
        # 기준 가격을 창 밖에서 찾으면, 넣어 준 자료의 길이에 따라 값이 달라진다.
        if days_ago + MAX_STALE_DAYS + 1 > self.window:
            raise ValueError(
                f"a window of {self.window} days is too short to look {days_ago} days back"
            )
