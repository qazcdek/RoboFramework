"""한 번 읽은 날의 가격, 거래량, 주식 수 배율을 종목별 배열로 보관한다.

@doc: knowledge/semantic/design/Backtest.md#43-pastmarketdata
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from datetime import date
from fractions import Fraction
from typing import TYPE_CHECKING

from roboframework._native import QuoteColumns, quote_window_labels
from roboframework.features import MAX_STALE_DAYS, DailySeries
from roboframework.market import Instrument

if TYPE_CHECKING:
    from .market_data import DailyQuote, HistoryRow

_NOT_READ, _CLOSES_READ, _FULL_BARS_READ = range(3)
_UNIT_SHARE_FACTOR = Fraction(1)


class QuoteHistory:
    """요청한 날만 원본에서 한 번씩 읽어 통계량 입력을 만든다.

    값은 모든 종목의 열을 하나의 QuoteColumns에 float로 한 번 담고, 구간을 요청받으면
    그 구간을 한 번에 잘라 검사하고 거래일에 맞춘 값으로 DailySeries를 만든다. 같은 날의
    값을 날마다 Decimal로 다시 바꾸거나 다시 검사하지 않고, 통계량 계산은 맞춘 결과를 쓴다.

    @doc: knowledge/semantic/design/Backtest.md#43-pastmarketdata
    """

    def __init__(
        self,
        days: Sequence[date],
        read: Callable[[date], Mapping[Instrument, DailyQuote]],
        *,
        rows: Callable[[date], Sequence[HistoryRow] | None] | None = None,
    ) -> None:
        self._days = tuple(days)
        self._read = read
        # 원본이 Bar 없이 주는 그날의 행(DailyMarketData.history_rows). None을 주면 read를 쓴다.
        self._rows = rows
        self._progress = bytearray([_NOT_READ]) * len(days)
        self._table = QuoteColumns(len(days))
        # 열 번호 순서의 종목과, 종목마다 날 번호별 배율(1이 아닌 날만).
        self._instruments: list[Instrument] = []
        self._numbers: dict[Instrument, int] = {}
        self._factors: list[dict[int, Fraction]] = []

    @property
    def trading_days(self) -> Sequence[date]:
        """보관하는 거래일 목록. 날 번호가 이 목록의 번호다."""
        return self._days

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
        # 열 번호 순서이고 행은 늘어나는 날 번호이며 [first, stop) 안이다. 항목마다 잘라 검사한
        # 값 7개 뒤에 맞춘 값 9개가 붙어 있다.
        aligned = self._table.window_aligned(
            first, stop, max_stale_days=MAX_STALE_DAYS, full_bars=full_bars
        )
        for item in aligned:
            number, rows = item[:2]
            factors = self._factors[number] or None
            result[self._instruments[number]] = DailySeries._from_window_aligned(
                item,
                trading_days=self._days,
                first=first,
                stop=stop,
                max_stale_days=MAX_STALE_DAYS,
                share_factors=factors,
                labels=quote_window_labels(rows, self._days, _UNIT_SHARE_FACTOR, factors),
            )
        return result

    def _load(self, position: int, *, full_bars: bool) -> None:
        day = self._days[position]
        rows = None if self._rows is None else self._rows(day)
        if rows is not None:
            self._load_rows(position, rows, full_bars=full_bars)
            return
        table = self._table
        for instrument, quote in self._read(day).items():
            if quote.bar is None and quote.share_factor == 1:
                continue
            number = self._numbers.get(instrument)
            if number is None:
                number = table.add_column()
                self._numbers[instrument] = number
                self._instruments.append(instrument)
                self._factors.append({})
            bar = quote.bar
            if bar is not None:
                table.put(number, position, float(bar.close), float(bar.volume))
                if full_bars:
                    table.put_bars(number, position, float(bar.open), float(bar.high), float(bar.low))
            factor = quote.share_factor
            if factor != 1:
                table.put_factor(number, position, factor.numerator, factor.denominator)
                self._factors[number][position] = factor

    def _load_rows(self, position: int, rows: Sequence[HistoryRow], *, full_bars: bool) -> None:
        """_load와 같되 quotes 대신 history_rows의 float 값을 그대로 넣는다."""
        table = self._table
        numbers = self._numbers
        for instrument, close, volume, open_, high, low, factor in rows:
            number = numbers.get(instrument)
            if number is None:
                number = table.add_column()
                numbers[instrument] = number
                self._instruments.append(instrument)
                self._factors.append({})
            table.put(number, position, close, volume)
            if full_bars:
                table.put_bars(number, position, open_, high, low)
            if factor != 1:
                table.put_factor(number, position, factor.numerator, factor.denominator)
                self._factors[number][position] = factor
