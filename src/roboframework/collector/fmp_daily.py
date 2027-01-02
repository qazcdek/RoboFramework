"""지정 미국 종목의 FMP 과거 일봉을 수집한다.

@doc: knowledge/semantic/design/Data.md#68-지정-미국-종목의-일봉
"""

from collections.abc import Sequence
from datetime import date, datetime, time, timedelta
from pathlib import Path

from roboframework.market import BarInterval, Market, require_aware, require_text
from roboframework.marketdata.fmp import FmpMarketDataSource
from roboframework.storage.files import require_day
from roboframework.storage.fmp_daily import FmpDailySeries, FmpDailySnapshot, FmpDailyStore


def collect_fmp_daily(
    source: FmpMarketDataSource,
    store: FmpDailyStore,
    symbols: Sequence[str],
    first_day: date,
    last_day: date,
    *,
    at: datetime,
) -> Path:
    """지정 종목의 두 가격 기준을 모아 같은 파일에 적는다.

    @doc: knowledge/semantic/design/Data.md#68-지정-미국-종목의-일봉
    """
    require_aware(at, "at")
    zone = Market.US.timezone
    first = require_day(first_day, "first_day")
    last = require_day(last_day, "last_day")
    if first > last or last >= at.astimezone(zone).date():
        raise ValueError("requested dates must be ordered and precede the capture day in New York")
    if not isinstance(symbols, Sequence) or isinstance(symbols, (str, bytes)):
        raise TypeError("symbols must be a sequence of ticker strings")
    names = tuple(require_text(symbol, "symbol") for symbol in symbols)
    if not names or len(set(names)) != len(names):
        raise ValueError("symbols must be nonempty and unique")
    start = datetime.combine(first_day, time.min, zone)
    end = datetime.combine(last_day + timedelta(days=1), time.min, zone)
    series = []
    for symbol in names:
        instrument = source.get_instrument(Market.US, symbol).instrument
        series.append(FmpDailySeries(
            instrument=instrument,
            raw=source.get_raw_daily_bars(instrument, start, end),
            split_adjusted=source.get_bars(instrument, BarInterval.DAY, start, end),
        ))
    return store.write(FmpDailySnapshot(
        first_day=first_day, last_day=last_day, captured_at=at, series=tuple(series),
    ))
