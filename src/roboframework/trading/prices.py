"""저장된 원주가 일봉에서 최근가와 종목(주식·ETF)을 읽는다.

@doc: knowledge/semantic/design/EngineTrading.md#92-최근가와-종목
"""

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path
from types import MappingProxyType

from roboframework.market import AssetClass, Instrument, Market
from roboframework.storage import RawDailyBarStore

# @doc: knowledge/semantic/design/EngineTrading.md#92-최근가와-종목
MAX_PRICE_AGE_DAYS = 7
_LOOKBACK_DAYS = 14


class StalePricesError(Exception):
    """저장된 가격이 없거나 너무 오래됐다.

    @doc: knowledge/semantic/design/EngineTrading.md#92-최근가와-종목
    """


@dataclass(frozen=True, slots=True, kw_only=True)
class MarketView:
    """최근가, 종목 코드에서 종목으로의 표, 가장 늦은 봉의 날.

    @doc: knowledge/semantic/design/EngineTrading.md#92-최근가와-종목
    """

    prices: Mapping[Instrument, Decimal] = field(default_factory=dict)
    instruments: Mapping[str, Instrument] = field(default_factory=dict)
    last_day: date

    def __post_init__(self) -> None:
        object.__setattr__(self, "prices", MappingProxyType(dict(self.prices)))
        object.__setattr__(self, "instruments", MappingProxyType(dict(self.instruments)))

    def instrument_for(self, symbol: str) -> Instrument:
        """종목 코드의 종목. 표에 없으면 국내 주식으로 본다.

        @doc: knowledge/semantic/design/EngineTrading.md#92-최근가와-종목
        """
        found = self.instruments.get(symbol)
        if found is not None:
            return found
        return Instrument(market=Market.KR, symbol=symbol, asset_class=AssetClass.STOCK)


def read_market(data_dir: Path, today: date) -> MarketView:
    """today 앞 14일의 원주가 일봉에서 종목마다 마지막 종가를 읽는다.

    @doc: knowledge/semantic/design/EngineTrading.md#92-최근가와-종목
    """
    bars = RawDailyBarStore(data_dir).read_bars(Market.KR, today - timedelta(days=_LOOKBACK_DAYS), today)
    prices: dict[Instrument, Decimal] = {}
    last_day: date | None = None
    for instrument, series in bars.items():
        usable = [bar for bar in series if bar.close > 0]
        if not usable:
            continue
        bar = usable[-1]
        prices[instrument] = bar.close
        day = bar.start.astimezone(Market.KR.timezone).date()
        last_day = day if last_day is None or day > last_day else last_day
    if last_day is None:
        raise StalePricesError(f"no stored daily bars from {today - timedelta(days=_LOOKBACK_DAYS)} to {today}")
    if (today - last_day).days > MAX_PRICE_AGE_DAYS:
        raise StalePricesError(f"latest stored daily bar is {last_day}, older than {MAX_PRICE_AGE_DAYS} days")
    return MarketView(
        prices=prices,
        instruments={instrument.symbol: instrument for instrument in prices},
        last_day=last_day,
    )
