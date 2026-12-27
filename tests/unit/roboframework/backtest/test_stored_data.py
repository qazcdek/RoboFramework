"""저장소로 채운 시세: 값과 배율, 종목 고르기, 빠진 자료, 실행기와 잇기.

@doc: knowledge/semantic/design/Backtest.md#10-테스트
"""

from collections.abc import Mapping
from datetime import date, datetime, time
from decimal import Decimal
from fractions import Fraction
from pathlib import Path

import pyarrow.compute as pc
import pyarrow.parquet as pq
import pytest

from roboframework.allocation import ZeroCostModel
from roboframework.backtest import (
    MissingAdjustedError,
    MissingMarketDataError,
    PastMarketData,
    StoredDailyMarketData,
    run_backtest,
    stored_trading_days,
)
from roboframework.market import AssetClass, Bar, BarInterval, Instrument, Market
from roboframework.storage import (
    AdjustedDailyBarStore,
    AdjustedDay,
    IndexCloseStore,
    RawDailyBarStore,
    SecurityGroupStore,
    StorageError,
)

KR = Market.KR
KAKAO = Instrument(market=KR, symbol="035720", asset_class=AssetClass.STOCK)
OTHER = Instrument(market=KR, symbol="000001", asset_class=AssetClass.STOCK)
REIT = Instrument(market=KR, symbol="000002", asset_class=AssetClass.STOCK)
FUND = Instrument(market=KR, symbol="000003", asset_class=AssetClass.STOCK)
ETF = Instrument(market=KR, symbol="000004", asset_class=AssetClass.ETF)
DAYS = (date(2021, 4, 9), date(2021, 4, 12), date(2021, 4, 13), date(2021, 4, 15))
END = DAYS[-1]

Row = tuple[int | None, int | None, int]
"""(원주가 종가, 수정주가 종가, 상장주식수). 원주가가 None이면 거래가 없던 날이다."""

# 2021-04-12부터 사흘 멈춘 카카오 5대 1 분할의 실제 값이다.
SPLIT: list[Row] = [
    (558000, 112000, 88761861),
    (None, None, 88761861),
    (None, None, 88761861),
    (120500, 120500, 443809305),
]
FLAT: list[Row] = [(1000, 1000, 5000)] * 4


def _bar(instrument: Instrument, day: date, close: int) -> Bar:
    price = Decimal(close)
    return Bar(
        instrument=instrument,
        interval=BarInterval.DAY,
        start=datetime.combine(day, time(0), tzinfo=KR.timezone),
        open=price,
        high=price + 5,
        low=price,
        close=price,
        volume=Decimal(10),
    )


def _store(
    folder: Path,
    rows: Mapping[Instrument, list[Row]],
    *,
    days: tuple[date, ...] = DAYS,
    index_days: tuple[date, ...] | None = None,
    groups: Mapping[str, str] | None = None,
    rates: Mapping[date, str] | None = None,
) -> None:
    raw = RawDailyBarStore(folder)
    for offset, day in enumerate(days):
        values = {instrument: series[offset] for instrument, series in rows.items()}
        raw.replace_day(
            KR,
            day,
            [_bar(i, day, close) for i, (close, _, _) in values.items() if close is not None],
            [i for i, (close, _, _) in values.items() if close is None],
            listed_shares={i: shares for i, (_, _, shares) in values.items()},
        )
    AdjustedDailyBarStore(folder).replace(
        KR,
        {
            instrument: [
                AdjustedDay(day=day, bar=None if close is None else _bar(instrument, day, close))
                for day, (_, close, _) in zip(days, series, strict=True)
            ]
            for instrument, series in rows.items()
        },
    )
    IndexCloseStore(folder).update(
        KR,
        "KOSPI",
        {
            day: Decimal(3000) + offset
            for offset, day in enumerate(days if index_days is None else index_days)
        },
    )
    if rates is None:
        rates = {days[0]: "3.42"}
    IndexCloseStore(folder).update(
        KR, "CD91", {day: Decimal(rate) for day, rate in rates.items()}
    )
    if groups is None:
        groups = {i.symbol: "ST" for i in rows}
    SecurityGroupStore(folder).update(KR, groups)


class TestValues:
    """저장된 값이 그대로 나오고 배율은 바로 앞에 거래된 날과 견준다.

    @doc: knowledge/semantic/design/Backtest.md#44-storeddailymarketdata
    """

    def test_raw_bars_split_factor_and_index(self, tmp_path: Path) -> None:
        _store(tmp_path, {KAKAO: SPLIT, OTHER: FLAT})
        data = StoredDailyMarketData(tmp_path, end=END)

        assert data.trading_days() == DAYS
        assert data.index_close(DAYS[1]) == 3001
        assert data.quotes(DAYS[0])[KAKAO].bar == _bar(KAKAO, DAYS[0], 558000)
        assert data.quotes(DAYS[0])[KAKAO].share_factor == 1
        for day in DAYS[1:3]:
            assert data.quotes(day)[KAKAO].bar is None
            assert data.quotes(day)[KAKAO].share_factor == 1
        resumed = data.quotes(END)[KAKAO]
        assert resumed.bar.close == 120500
        assert resumed.share_factor == 5
        assert all(data.quotes(day)[OTHER].share_factor == 1 for day in DAYS)
        assert not data.unknown_groups
        assert not data.missing_adjusted

    def test_quotes_stay_correct_after_the_cache_is_full(self, tmp_path: Path) -> None:
        days = tuple(date(2020, 12, 24 + offset) for offset in range(8))
        rows = [(1000 + offset, 1000 + offset, 5000) for offset in range(8)]
        _store(tmp_path, {OTHER: rows}, days=days)
        data = StoredDailyMarketData(tmp_path, end=days[-1])

        for _ in range(2):
            assert [data.quotes(day)[OTHER].bar.close for day in days] == list(range(1000, 1008))

    def test_instrument_without_a_row_is_absent_that_day(self, tmp_path: Path) -> None:
        _store(tmp_path, {OTHER: FLAT, KAKAO: SPLIT})
        RawDailyBarStore(tmp_path).replace_day(
            KR, END, [_bar(OTHER, END, 1000)], listed_shares={OTHER: 5000}
        )
        data = StoredDailyMarketData(tmp_path, end=END)

        assert data.quotes(DAYS[0]).keys() == {OTHER, KAKAO}
        assert data.quotes(END).keys() == {OTHER}

    def test_stored_bar_without_volume_is_not_traded(self, tmp_path: Path) -> None:
        _store(tmp_path, {OTHER: FLAT})
        empty = Bar(
            instrument=OTHER,
            interval=BarInterval.DAY,
            start=datetime.combine(END, time(0), tzinfo=KR.timezone),
            **dict.fromkeys(("open", "high", "low", "close"), Decimal(1000)),
            volume=Decimal(0),
        )
        RawDailyBarStore(tmp_path).replace_day(KR, END, [empty], listed_shares={OTHER: 5000})

        data = StoredDailyMarketData(tmp_path, end=END)
        assert data.quotes(END)[OTHER].bar is None
        assert not data.missing_adjusted

    def test_period_is_limited_and_holiday_is_rejected(self, tmp_path: Path) -> None:
        _store(tmp_path, {OTHER: FLAT})
        data = StoredDailyMarketData(tmp_path, start=DAYS[1], end=DAYS[2])

        assert data.trading_days() == DAYS[1:3]
        for read in (data.quotes, data.index_close):
            with pytest.raises(ValueError):
                read(DAYS[0])

    def test_days_before_2020_are_not_given(self, tmp_path: Path) -> None:
        days = (date(2019, 12, 30), date(2020, 1, 2))
        _store(tmp_path, {OTHER: FLAT[:2]}, days=days, rates={days[1]: "1.5"})

        assert StoredDailyMarketData(tmp_path, end=END).trading_days() == days[1:]
        assert stored_trading_days(tmp_path, end=END) == tuple(days[1:])
        with pytest.raises(ValueError):
            StoredDailyMarketData(tmp_path, start=date(2020, 1, 1), end=END)

    def test_invalid_arguments_are_rejected(self, tmp_path: Path) -> None:
        _store(tmp_path, {OTHER: FLAT})
        with pytest.raises(ValueError):
            StoredDailyMarketData(tmp_path, start=DAYS[1], end=DAYS[0])
        with pytest.raises(TypeError):
            StoredDailyMarketData(tmp_path, end=datetime(2021, 4, 15))
        with pytest.raises(TypeError):
            StoredDailyMarketData(tmp_path, end=END, include_etf=1)  # type: ignore[arg-type]


class TestRates:
    """금리는 그날까지 나온 가장 최근 값이고, 없거나 오래되면 멈춘다.

    @doc: knowledge/semantic/design/Backtest.md#44-storeddailymarketdata
    """

    def test_missing_day_uses_the_latest_earlier_rate(self, tmp_path: Path) -> None:
        # 첫 거래일 앞에 나온 값도 쓰고, 나중에 나온 값은 앞날에 쓰지 않는다.
        rates = {date(2021, 4, 2): "0.75", DAYS[2]: "0.76", date(2021, 4, 16): "9"}
        _store(tmp_path, {OTHER: FLAT}, rates=rates)

        data = StoredDailyMarketData(tmp_path, end=date(2021, 4, 16))
        found = [data.risk_free_rate(day) for day in DAYS]
        assert found == [Decimal(rate) for rate in ("0.75", "0.75", "0.76", "0.76")]
        with pytest.raises(ValueError):
            data.risk_free_rate(date(2021, 4, 16))

    def test_no_stored_rate_tells_what_to_run(self, tmp_path: Path) -> None:
        _store(tmp_path, {OTHER: FLAT}, rates={})
        with pytest.raises(MissingMarketDataError, match="collect_interest_rates"):
            StoredDailyMarketData(tmp_path, end=END)

    @pytest.mark.parametrize(
        ("published", "missing"),
        [(DAYS[2], DAYS[:2]), (date(2021, 3, 13), DAYS[2:]), (date(2021, 1, 4), DAYS)],
    )
    def test_day_without_a_recent_rate(
        self, tmp_path: Path, published: date, missing: tuple[date, ...]
    ) -> None:
        _store(tmp_path, {OTHER: FLAT}, rates={published: "0.75"})
        with pytest.raises(MissingMarketDataError) as caught:
            StoredDailyMarketData(tmp_path, end=END)
        assert caught.value.days == missing
        # 금리가 빠진 것은 수정주가가 빠진 것과 다른 예외다.
        assert not isinstance(caught.value, MissingAdjustedError)


class TestInstruments:
    """주권만 넣고 ETF는 고르며, 그룹을 모르는 종목은 드러낸다.

    @doc: knowledge/semantic/design/Backtest.md#44-storeddailymarketdata
    """

    GROUPS = {OTHER.symbol: "ST", REIT.symbol: "RT", FUND.symbol: "IF"}

    def test_only_common_stocks_by_default(self, tmp_path: Path) -> None:
        rows = dict.fromkeys((OTHER, REIT, FUND, ETF, KAKAO), FLAT)
        _store(tmp_path, rows, groups=self.GROUPS)

        data = StoredDailyMarketData(tmp_path, end=END)
        assert data.quotes(END).keys() == {OTHER}
        assert data.unknown_groups == {KAKAO}
        with_etf = StoredDailyMarketData(tmp_path, end=END, include_etf=True)
        assert with_etf.quotes(END).keys() == {OTHER, ETF}
        assert with_etf.unknown_groups == {KAKAO}

    def test_no_known_group_is_an_error(self, tmp_path: Path) -> None:
        _store(tmp_path, {OTHER: FLAT}, groups={})

        with pytest.raises(ValueError, match="1 stocks have no stored security group"):
            StoredDailyMarketData(tmp_path, end=END)


class TestMissingData:
    """빠진 지수, 원주가, 수정주가를 조용히 넘기지 않는다.

    @doc: knowledge/semantic/design/Backtest.md#44-storeddailymarketdata
    """

    def test_nothing_stored(self, tmp_path: Path) -> None:
        with pytest.raises(MissingMarketDataError):
            StoredDailyMarketData(tmp_path, end=END)

    def test_day_without_index(self, tmp_path: Path) -> None:
        _store(tmp_path, {OTHER: FLAT}, index_days=(DAYS[0], DAYS[1], DAYS[3]))

        with pytest.raises(MissingMarketDataError, match="2021-04-13") as caught:
            StoredDailyMarketData(tmp_path, end=END)
        assert caught.value.days == (DAYS[2],)
        assert not isinstance(caught.value, MissingAdjustedError)

    def test_index_day_without_raw_prices(self, tmp_path: Path) -> None:
        # 2021-04-14의 원주가를 받지 못했다. 04-16은 아직 올라오지 않았을 뿐이다.
        skipped = date(2021, 4, 14)
        _store(tmp_path, {OTHER: FLAT}, index_days=(*DAYS, skipped, date(2021, 4, 16)))

        with pytest.raises(MissingMarketDataError) as caught:
            StoredDailyMarketData(tmp_path, end=date(2021, 4, 16))
        assert caught.value.days == (skipped,)

    def test_index_after_the_last_raw_day_is_not_a_gap(self, tmp_path: Path) -> None:
        _store(tmp_path, {OTHER: FLAT}, index_days=(*DAYS, date(2021, 4, 16)))

        data = StoredDailyMarketData(tmp_path, end=date(2021, 4, 16))
        assert data.trading_days() == DAYS

    def test_day_without_any_adjusted_price(self, tmp_path: Path) -> None:
        rows = [*FLAT[:3], (1000, None, 5000)]
        _store(tmp_path, {OTHER: rows, KAKAO: rows})

        with pytest.raises(MissingAdjustedError) as caught:
            StoredDailyMarketData(tmp_path, end=END)
        assert caught.value.days == (END,)
        assert isinstance(caught.value, MissingMarketDataError)

    def test_split_on_a_day_without_adjusted_price_is_found_later(self, tmp_path: Path) -> None:
        rows = [(5000, 1000, 100), (1000, None, 500), (1000, 1000, 500), (1000, 1000, 500)]
        _store(tmp_path, {KAKAO: rows, OTHER: FLAT})

        data = StoredDailyMarketData(tmp_path, end=END)
        assert data.missing_adjusted == {KAKAO: (DAYS[1],)}
        assert data.quotes(DAYS[1])[KAKAO].bar is None
        factors = [data.quotes(day)[KAKAO].share_factor for day in DAYS]
        assert factors == [1, 1, Fraction(5), 1]


def test_backtest_keeps_value_through_a_stored_split(tmp_path: Path, strategy: type) -> None:
    """저장소의 분할을 건너도 총자산이 주가 변화만큼만 바뀐다.

    @doc: knowledge/semantic/design/Backtest.md#44-storeddailymarketdata
    """
    before = date(2021, 4, 8)
    _store(tmp_path, {KAKAO: [SPLIT[0], *SPLIT]}, days=(before, *DAYS))
    data = StoredDailyMarketData(tmp_path, end=END)

    def buy_once(market: PastMarketData) -> dict[Instrument, str]:
        return {KAKAO: "1"}

    result = run_backtest(
        data=data,
        strategy=strategy(buy_once),
        start=DAYS[0],
        end=END,
        initial_cash=Decimal(5580000),
        cost_model=ZeroCostModel(),
    )
    assert result.holdings == {KAKAO: 50}
    assert [record.equity for record in result.records] == [5580000] * 3 + [50 * 120500]
    assert list(result.halted) == list(DAYS[1:3])

    def test_changed_high_below_the_close_stops_loading(self, tmp_path: Path) -> None:
        _store(tmp_path, {OTHER: FLAT})
        (path,) = (tmp_path / "marketdata" / "daily_raw" / "KR").glob("2021.parquet")
        table = pq.read_table(path)
        column = table.schema.get_field_index("high")
        low = table["low"].combine_chunks()
        halved = pc.cast(pc.divide(low, 2), low.type)
        pq.write_table(table.set_column(column, table.schema.field(column), halved), path)

        # 고가를 쓰지 않는 실험도 여기서 멈추고, 거래가 없던 날로 바꾸지 않는다.
        with pytest.raises(StorageError, match="low <= open, close <= high"):
            StoredDailyMarketData(tmp_path, end=END)


class TestListingDays:
    """행이 있는 다음 날과 원주가로 마지막 거래된 날(상장폐지된 보유를 가리는 데 쓴다).

    @doc: knowledge/semantic/design/Backtest.md#44-storeddailymarketdata
    """

    def test_an_ended_row_and_a_dropped_bar(self, tmp_path: Path) -> None:
        # 둘째 날은 원주가로 거래됐지만 수정주가가 없고, 셋째 날부터 행이 없다.
        rows = [(1000, 1000, 500), (900, None, 500), (None, None, 500), (None, None, 500)]
        _store(tmp_path, {KAKAO: rows, OTHER: FLAT})
        raw = RawDailyBarStore(tmp_path)
        for day in DAYS[2:]:
            raw.replace_day(KR, day, [_bar(OTHER, day, 1000)], listed_shares={OTHER: 5000})
        data = StoredDailyMarketData(tmp_path, end=END)

        assert data.missing_adjusted == {KAKAO: (DAYS[1],)}
        assert data.next_listed_day(KAKAO, DAYS[0]) == DAYS[1]
        assert data.next_listed_day(KAKAO, DAYS[1]) is None
        assert data.next_listed_day(OTHER, DAYS[2]) == END
        assert data.last_traded_day(KAKAO, END) == DAYS[1]
        assert data.last_traded_day(KAKAO, DAYS[0]) == DAYS[0]
        assert data.last_traded_day(REIT, END) is None and data.next_listed_day(REIT, DAYS[0]) is None

    def test_a_reappearing_row(self, tmp_path: Path) -> None:
        _store(tmp_path, {KAKAO: FLAT, OTHER: FLAT})
        RawDailyBarStore(tmp_path).replace_day(
            KR, DAYS[1], [_bar(OTHER, DAYS[1], 1000)], listed_shares={OTHER: 5000}
        )
        data = StoredDailyMarketData(tmp_path, end=END)

        assert KAKAO not in data.quotes(DAYS[1])
        assert data.next_listed_day(KAKAO, DAYS[0]) == DAYS[2]
        assert PastMarketData(data, DAYS[1]).next_listed_day(KAKAO, DAYS[0]) is None
        assert data.last_traded_day(KAKAO, DAYS[1]) == DAYS[0]
