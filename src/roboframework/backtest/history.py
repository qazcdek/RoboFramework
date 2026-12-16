"""한 번 읽은 날의 종가, 거래량, 주식 수 배율을 종목별 배열로 보관한다.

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


class QuoteHistory:
    """요청한 날만 원본에서 한 번씩 읽어 통계량 입력을 만든다.

    @doc: knowledge/semantic/design/Backtest.md#43-pastmarketdata
    """

    def __init__(
        self, days: Sequence[date], read: Callable[[date], Mapping[Instrument, DailyQuote]]
    ) -> None:
        self._days = days
        self._read = read
        self._is_read = bytearray(len(days))
        self._columns: dict[Instrument, _Columns] = {}

    def series(self, first: int, stop: int) -> dict[Instrument, DailySeries]:
        """번호가 first 이상 stop 미만인 거래일의 종목별 자료."""
        for position in range(first, stop):
            if not self._is_read[position]:
                self._load(position)
        result = {}
        for instrument, columns in self._columns.items():
            series = columns.series(self._days, first, stop)
            if series is not None:
                result[instrument] = series
        return result

    def _load(self, position: int) -> None:
        for instrument, quote in self._read(self._days[position]).items():
            if quote.bar is None and quote.share_factor == 1:
                continue
            if instrument not in self._columns:
                self._columns[instrument] = _Columns(len(self._days))
            self._columns[instrument].put(position, quote)
        self._is_read[position] = True


class _Columns:
    """한 종목의 모든 거래일 값. 거래가 없던 날은 종가가 0이다."""

    __slots__ = ("closes", "factors", "volumes")

    def __init__(self, count: int) -> None:
        self.closes = array("d", [0.0]) * count
        self.volumes = array("d", [0.0]) * count
        self.factors: dict[int, Fraction] = {}

    def put(self, position: int, quote: DailyQuote) -> None:
        if quote.bar is not None:
            self.closes[position] = float(quote.bar.close)
            self.volumes[position] = float(quote.bar.volume)
        if quote.share_factor != 1:
            self.factors[position] = quote.share_factor

    def series(self, days: Sequence[date], first: int, stop: int) -> DailySeries | None:
        closes = self.closes
        rows = [i for i in range(first, stop) if closes[i] or i in self.factors]
        if not rows:
            return None
        # DailySeries가 다시 float로 바꾼다. float를 Decimal로 옮기는 것은 정확해 값이 그대로다.
        return DailySeries(
            days=[days[i] for i in rows],
            closes=[Decimal(closes[i]) if closes[i] else None for i in rows],
            volumes=[Decimal(self.volumes[i]) if closes[i] else None for i in rows],
            share_factors=[self.factors.get(i, _ONE) for i in rows],
        )
