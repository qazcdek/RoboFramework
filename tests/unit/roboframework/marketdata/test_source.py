"""시장 데이터 연결 roboframework.marketdata를 가짜 구현으로 검증한다.

@doc: knowledge/semantic/design/Connectors.md#7-테스트
"""

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

import pytest

from roboframework.market import (
    AssetClass,
    Bar,
    BarInterval,
    Instrument,
    InstrumentInfo,
    Market,
)
from roboframework.marketdata import (
    FailureKind,
    InstrumentNotFoundError,
    MarketDataError,
    MarketDataSource,
    UnsupportedRequestError,
)

NEW_YORK = ZoneInfo("America/New_York")
APPLE = Instrument(market=Market.US, symbol="AAPL", asset_class=AssetClass.STOCK)
SPY = Instrument(market=Market.US, symbol="SPY", asset_class=AssetClass.ETF)
SAMSUNG = Instrument(market=Market.KR, symbol="005930", asset_class=AssetClass.STOCK)
APPLE_INFO = InstrumentInfo(instrument=APPLE, name="Apple Inc.", exchange="NASDAQ")
SPY_INFO = InstrumentInfo(instrument=SPY, name="SPDR S&P 500 ETF")
OPEN = datetime(2026, 1, 2, 9, 30, tzinfo=NEW_YORK)


def _bar(start: datetime, instrument: Instrument = APPLE) -> Bar:
    return Bar(
        instrument=instrument,
        interval=BarInterval.MINUTE_1,
        start=start,
        open=Decimal("150"),
        high=Decimal("151"),
        low=Decimal("149"),
        close=Decimal("150.5"),
        volume=Decimal("1200"),
    )


class FakeSource(MarketDataSource):
    """미국 시장의 분봉만 메모리에서 주는 가짜 공급원.

    @doc: knowledge/semantic/design/Connectors.md#7-테스트
    """

    def __init__(self) -> None:
        self.infos: list[object] = [APPLE_INFO, SPY_INFO]
        self.bars: list[object] = [_bar(OPEN + timedelta(minutes=i)) for i in range(3)]
        self.calls = 0

    @property
    def markets(self) -> frozenset[Market]:
        return frozenset({Market.US})

    @property
    def intervals(self) -> frozenset[BarInterval]:
        return frozenset({BarInterval.MINUTE_1})

    def _list_instruments(self, market: Market) -> list[InstrumentInfo]:
        self.calls += 1
        return self.infos  # type: ignore[return-value]

    def _get_instrument(self, market: Market, symbol: str) -> InstrumentInfo:
        self.calls += 1
        for info in self.infos:
            if info.instrument.symbol == symbol:  # type: ignore[attr-defined]
                return info  # type: ignore[return-value]
        if symbol == "WRONG":
            return APPLE_INFO
        raise InstrumentNotFoundError(symbol)

    def _get_bars(
        self, instrument: Instrument, interval: BarInterval, start: datetime, end: datetime
    ) -> list[Bar]:
        self.calls += 1
        return self.bars  # type: ignore[return-value]


def test_list_instruments_returns_market_listing() -> None:
    """다루는 시장의 종목 목록을 튜플로 돌려준다.

    @doc: knowledge/semantic/design/Connectors.md#6-시장-데이터-연결
    """
    assert FakeSource().list_instruments(Market.US) == (APPLE_INFO, SPY_INFO)


def test_list_instruments_rejects_bad_market() -> None:
    """Market이 아니면 TypeError, 다루지 않는 시장이면 공급원을 부르지 않고 UnsupportedRequestError다.

    @doc: knowledge/semantic/design/Connectors.md#6-시장-데이터-연결
    """
    source = FakeSource()
    with pytest.raises(TypeError):
        source.list_instruments("US")  # type: ignore[arg-type]
    with pytest.raises(UnsupportedRequestError):
        source.list_instruments(Market.KR)
    assert source.calls == 0


@pytest.mark.parametrize(
    "infos",
    [
        [APPLE_INFO, APPLE_INFO],
        [InstrumentInfo(instrument=SAMSUNG, name="삼성전자")],
        ["AAPL"],
    ],
)
def test_list_instruments_rejects_wrong_listing(infos: list[object]) -> None:
    """같은 종목이 두 번, 다른 시장의 종목, InstrumentInfo가 아닌 값이 오면 MarketDataError다.

    @doc: knowledge/semantic/design/Connectors.md#6-시장-데이터-연결
    """
    source = FakeSource()
    source.infos = infos
    with pytest.raises(MarketDataError):
        source.list_instruments(Market.US)


def test_get_instrument_returns_info() -> None:
    """종목 코드로 종목 정보를 돌려준다.

    @doc: knowledge/semantic/design/Connectors.md#6-시장-데이터-연결
    """
    assert FakeSource().get_instrument(Market.US, "AAPL").exchange == "NASDAQ"


def test_get_instrument_failures() -> None:
    """빈 코드는 ValueError, 없는 종목은 InstrumentNotFoundError, 다른 종목이 오면 MarketDataError다.

    @doc: knowledge/semantic/design/Connectors.md#6-시장-데이터-연결
    """
    source = FakeSource()
    with pytest.raises(ValueError):
        source.get_instrument(Market.US, "")
    with pytest.raises(InstrumentNotFoundError):
        source.get_instrument(Market.US, "MSFT")
    with pytest.raises(MarketDataError):
        source.get_instrument(Market.US, "WRONG")
    with pytest.raises(UnsupportedRequestError):
        source.get_instrument(Market.KR, "005930")


def test_get_bars_returns_ordered_bars() -> None:
    """범위 안의 봉을 시각 순서로 돌려주고, 빈 결과도 받는다.

    @doc: knowledge/semantic/design/Connectors.md#6-시장-데이터-연결
    """
    source = FakeSource()
    end = OPEN + timedelta(minutes=3)

    bars = source.get_bars(APPLE, BarInterval.MINUTE_1, OPEN, end)
    assert [bar.start for bar in bars] == [OPEN + timedelta(minutes=i) for i in range(3)]

    source.bars = []
    assert source.get_bars(APPLE, BarInterval.MINUTE_1, OPEN, end) == ()


@pytest.mark.parametrize(
    ("args", "error"),
    [
        ((SPY.symbol, BarInterval.MINUTE_1, OPEN, OPEN + timedelta(1)), TypeError),
        ((APPLE, "1m", OPEN, OPEN + timedelta(1)), TypeError),
        ((APPLE, BarInterval.MINUTE_1, datetime(2026, 1, 2), OPEN), ValueError),
        ((APPLE, BarInterval.MINUTE_1, OPEN, OPEN), ValueError),
        ((SAMSUNG, BarInterval.MINUTE_1, OPEN, OPEN + timedelta(1)), UnsupportedRequestError),
        ((APPLE, BarInterval.DAY, OPEN, OPEN + timedelta(1)), UnsupportedRequestError),
    ],
)
def test_get_bars_rejects_bad_request(args: tuple[object, ...], error: type) -> None:
    """틀린 타입, 시간대 없는 시각, 빈 범위, 다루지 않는 시장·주기를 공급원을 부르기 전에 막는다.

    @doc: knowledge/semantic/design/Connectors.md#6-시장-데이터-연결
    """
    source = FakeSource()
    with pytest.raises(error):
        source.get_bars(*args)  # type: ignore[arg-type]
    assert source.calls == 0


@pytest.mark.parametrize(
    "bars",
    [
        [_bar(OPEN + timedelta(minutes=1)), _bar(OPEN)],
        [_bar(OPEN), _bar(OPEN)],
        [_bar(OPEN - timedelta(minutes=1))],
        [_bar(OPEN + timedelta(minutes=3))],
        [_bar(OPEN, instrument=SPY)],
        [replace(_bar(OPEN), interval=BarInterval.MINUTE_5)],
        ["bar"],
    ],
)
def test_get_bars_rejects_wrong_result(bars: list[object]) -> None:
    """순서가 틀리거나 겹치는 봉, 범위 밖의 봉, 다른 종목·주기의 봉, Bar가 아닌 값은 MarketDataError다.

    @doc: knowledge/semantic/design/Connectors.md#6-시장-데이터-연결
    """
    source = FakeSource()
    source.bars = bars
    with pytest.raises(MarketDataError) as raised:
        source.get_bars(APPLE, BarInterval.MINUTE_1, OPEN, OPEN + timedelta(minutes=3))
    assert raised.value.kind is FailureKind.MALFORMED


def test_bar_times_compare_across_time_zones() -> None:
    """범위 검사는 시각을 시간대와 함께 비교하므로 UTC로 준 범위에도 뉴욕 시각의 봉이 맞는다.

    @doc: knowledge/semantic/design/Connectors.md#6-시장-데이터-연결
    """
    start = OPEN.astimezone(UTC)
    bars = FakeSource().get_bars(APPLE, BarInterval.MINUTE_1, start, start + timedelta(hours=1))
    assert len(bars) == 3


def test_failures_carry_kind_and_code() -> None:
    """주지 않은 종류는 UNKNOWN, 없는 종목은 INSTRUMENT이고, 종류와 코드는 바꿀 수 없다.

    @doc: knowledge/semantic/design/Connectors.md#63-에러-종류
    """
    plain = MarketDataError("failed")
    assert (plain.kind, plain.code, str(plain)) == (FailureKind.UNKNOWN, None, "failed")
    limited = MarketDataError("slow down", kind=FailureKind.RATE_LIMIT, code="23")
    assert (limited.kind, limited.code) == (FailureKind.RATE_LIMIT, "23")
    assert InstrumentNotFoundError("X").kind is FailureKind.INSTRUMENT
    assert UnsupportedRequestError("X").kind is FailureKind.UNKNOWN
    with pytest.raises(AttributeError):
        limited.kind = FailureKind.AUTH  # type: ignore[misc]
    with pytest.raises(AttributeError):
        limited.code = "22"  # type: ignore[misc]


@pytest.mark.parametrize("arguments", [{"kind": "AUTH"}, {"code": 23}])
def test_failures_reject_wrong_kind_and_code(arguments: dict[str, object]) -> None:
    """종류가 FailureKind가 아니거나 코드가 문자열이 아니면 TypeError다.

    @doc: knowledge/semantic/design/Connectors.md#63-에러-종류
    """
    with pytest.raises(TypeError):
        MarketDataError("failed", **arguments)  # type: ignore[arg-type]
