"""한 번 읽은 날의 가격, 거래량, 주식 수 배율을 종목별 배열로 보관한다.

@doc: knowledge/semantic/design/Backtest.md#43-pastmarketdata
"""

from __future__ import annotations

from array import array
from collections.abc import Callable, Mapping, Sequence
from datetime import date
from decimal import Decimal
from fractions import Fraction
from typing import TYPE_CHECKING

from roboframework.features import DailySeries
from roboframework.market import Instrument

if TYPE_CHECKING:
    from .market_data import DailyQuote

_ONE = Fraction(1)
_NOT_READ, _CLOSES_READ, _FULL_BARS_READ = range(3)


class QuoteHistory:
    """요청한 날만 원본에서 한 번씩 읽어 통계량 입력을 만든다.

    @doc: knowledge/semantic/design/Backtest.md#43-pastmarketdata
    """

    def __init__(
        self, days: Sequence[date], read: Callable[[date], Mapping[Instrument, DailyQuote]]
    ) -> None:
        self._days = days
        self._read = read
        self._progress = bytearray([_NOT_READ]) * len(days)
        self._columns: dict[Instrument, _Columns] = {}

    def series(
        self, first: int, stop: int, *, full_bars: bool = False
    ) -> dict[Instrument, DailySeries]:
        """번호가 first 이상 stop 미만인 거래일의 종목별 자료. full_bars면 시가·고가·저가도."""
        needed = _FULL_BARS_READ if full_bars else _CLOSES_READ
        for position in range(first, stop):
            if self._progress[position] < needed:
                self._load(position, full_bars=full_bars)
                self._progress[position] = needed
        result = {}
        for instrument, columns in self._columns.items():
            series = columns.series(self._days, first, stop, full_bars=full_bars)
            if series is not None:
                result[instrument] = series
        return result

    def _load(self, position: int, *, full_bars: bool) -> None:
        for instrument, quote in self._read(self._days[position]).items():
            if quote.bar is None and quote.share_factor == 1:
                continue
            if instrument not in self._columns:
                self._columns[instrument] = _Columns(len(self._days))
            self._columns[instrument].put(position, quote, full_bars=full_bars)


class _Columns:
    """한 종목의 모든 거래일 값. 거래가 없던 날은 종가가 0이다."""

    __slots__ = ("closes", "factors", "highs", "lows", "opens", "volumes")

    def __init__(self, count: int) -> None:
        self.closes = array("d", [0.0]) * count
        self.volumes = array("d", [0.0]) * count
        # 거의 모든 실험이 쓰지 않으므로 처음 필요할 때 만든다.
        self.opens = self.highs = self.lows = array("d")
        self.factors: dict[int, Fraction] = {}

    def put(self, position: int, quote: DailyQuote, *, full_bars: bool) -> None:
        if quote.bar is not None:
            self.closes[position] = float(quote.bar.close)
            self.volumes[position] = float(quote.bar.volume)
            if full_bars:
                self._make_full_bars()
                self.opens[position] = float(quote.bar.open)
                self.highs[position] = float(quote.bar.high)
                self.lows[position] = float(quote.bar.low)
        if quote.share_factor != 1:
            self.factors[position] = quote.share_factor

    def series(
        self, days: Sequence[date], first: int, stop: int, *, full_bars: bool
    ) -> DailySeries | None:
        closes = self.closes
        rows = [i for i in range(first, stop) if closes[i] or i in self.factors]
        if not rows:
            return None

        def pick(values: array[float]) -> list[Decimal | None]:
            # DailySeries가 다시 float로 바꾼다. float를 Decimal로 옮기는 것은 정확해 값이 그대로다.
            return [Decimal(values[i]) if closes[i] else None for i in rows]

        prices = {}
        if full_bars:
            # 이 기간에 거래가 없었고 배율만 있으면 배열이 아직 없을 수 있다.
            self._make_full_bars()
            prices = {
                "opens": pick(self.opens),
                "highs": pick(self.highs),
                "lows": pick(self.lows),
            }
        return DailySeries(
            days=[days[i] for i in rows],
            closes=pick(closes),
            volumes=pick(self.volumes),
            share_factors=[self.factors.get(i, _ONE) for i in rows],
            **prices,
        )

    def _make_full_bars(self) -> None:
        if not self.opens:
            empty = array("d", [0.0]) * len(self.closes)
            self.opens, self.highs, self.lows = empty, empty[:], empty[:]
