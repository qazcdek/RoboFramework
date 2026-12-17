"""시세 입력: 거래가 없는 봉, 주식 수 배율 추정, 늦은 날 막기, 원본 값 검사.

@doc: knowledge/semantic/design/Backtest.md#10-테스트
"""

from collections.abc import Callable
from dataclasses import replace
from datetime import date, datetime, timedelta
from decimal import Decimal
from fractions import Fraction

import pytest

from roboframework.backtest import (
    DailyQuote,
    LockedDataError,
    PastMarketData,
    estimate_share_factor,
)
from roboframework.market import AssetClass, BarInterval, Instrument, Market

A = Instrument(market=Market.KR, symbol="000001", asset_class=AssetClass.STOCK)
DAY0 = date(2026, 1, 5)
B = Instrument(market=Market.KR, symbol="000002", asset_class=AssetClass.ETF)


class TestDailyQuote:
    """DailyQuote: 가짜 가격으로 채운 봉을 받지 않는다.

    @doc: knowledge/semantic/design/Backtest.md#42-dailyquote와-주식-수-배율
    """

    @pytest.mark.parametrize(
        "change",
        [
            {"volume": Decimal(0)},
            {"open": Decimal(0), "low": Decimal(0)},
            {"interval": BarInterval.MINUTE_1},
        ],
    )
    def test_bar_without_trading_is_rejected(self, market_data: Callable, change: dict) -> None:
        data = market_data({A: [(100, 110)]})
        bar = data.quotes(data.days[0])[A].bar

        with pytest.raises(ValueError):
            DailyQuote(bar=replace(bar, **change))

    @pytest.mark.parametrize(
        ("factor", "error"), [(Fraction(0), ValueError), (2, TypeError), (Decimal(2), TypeError)]
    )
    def test_invalid_share_factor_is_rejected(self, factor: object, error: type) -> None:
        with pytest.raises(error):
            DailyQuote(bar=None, share_factor=factor)  # type: ignore[arg-type]


def _factor(previous: tuple[int, int, int], current: tuple[int, int, int]) -> Fraction:
    """(원주가, 수정주가, 상장주식수) 두 날의 값으로 배율을 추정한다."""
    return estimate_share_factor(
        previous_raw=Decimal(previous[0]),
        previous_adjusted=Decimal(previous[1]),
        previous_shares=previous[2],
        raw=Decimal(current[0]),
        adjusted=Decimal(current[1]),
        shares=current[2],
    )


class TestEstimateShareFactor:
    """estimate_share_factor: 가격으로 가리고 상장주식수로 배율을 정한다.

    @doc: knowledge/semantic/design/Backtest.md#421-배율-추정
    """

    def test_kakao_split_is_exactly_five(self) -> None:
        # 2021-04-09와 2021-04-15의 실제 값. 기준가를 호가 단위로 올려 가격 비율은 4.982다.
        factor = _factor((558000, 112000, 88761861), (120500, 120500, 443809305))

        assert factor == 5

    @pytest.mark.parametrize(
        ("previous", "current", "expected"),
        [
            # 주식 수가 쉬운 비율이 아닌 감자
            ((1000, 7340, 7340000), (7400, 7400, 1000000), Fraction(1000, 7340)),
            # 10대 1 병합에서 단주가 없어져 주식 수가 조금 모자란다.
            ((1000, 10000, 10000009), (9900, 9900, 1000000), Fraction(1, 10)),
            # 분할과 같은 날 전환사채 주식이 상장됐다. 실제 주식 수 비율을 그대로 쓴다.
            ((50000, 10000, 1000000), (10100, 10100, 5010000), Fraction(501, 100)),
            # 3/5에서 0.3% 떨어진 인적분할
            ((6018, 10000, 1000000), (10000, 10000, 601800), Fraction(6018, 10000)),
            # ETF 분할일에 환매가 겹쳐 좌수가 2% 줄었다.
            ((50000, 5000, 1000000), (5010, 5010, 9800000), Fraction(10)),
        ],
    )
    def test_share_count_change_with_price_change(
        self, previous: tuple, current: tuple, expected: Fraction
    ) -> None:
        assert _factor(previous, current) == expected

    def test_real_share_ratio_moves_by_at_most_one_basis_point(self) -> None:
        # 0.5~0.9의 인적분할 비율을 고르게 훑는다. 0.5%를 허용하면 절반 가까이 바뀐다.
        changed = 0
        ratios = [Fraction(shares, 1000003) for shares in range(500000, 900000, 997)]
        for ratio in ratios:
            factor = _factor(
                (ratio.numerator, 1000003, 1000003), (1000003, 1000003, ratio.numerator)
            )
            assert abs(factor / ratio - 1) <= Fraction(1, 9999)
            changed += factor != ratio
        assert changed / len(ratios) < 0.03

    @pytest.mark.parametrize(
        ("previous", "current"),
        [
            ((70000, 70000, 1000), (71000, 71000, 1000)),
            # 전환사채 전환, 소각, 무상증자의 신주 상장일
            ((70000, 70000, 1000000), (71000, 71000, 1050000)),
            ((70000, 70000, 1000000), (71000, 71000, 970000)),
            ((70000, 70000, 1000000), (71000, 71000, 2000000)),
            # 나중의 분할 때문에 앞 가격이 원 단위로 끊겨 있다.
            ((70150, 1403, 1000), (70190, 1404, 1000)),
        ],
    )
    def test_no_price_adjustment_keeps_one(self, previous: tuple, current: tuple) -> None:
        assert _factor(previous, current) == 1

    @pytest.mark.parametrize("raw", range(900, 1300, 7))
    @pytest.mark.parametrize("divisor", [10, 50])
    @pytest.mark.parametrize("shares", [1000000, 1100000])
    def test_cheap_stock_without_event_keeps_one(
        self, raw: int, divisor: int, shares: int
    ) -> None:
        # 나중의 분할로 수정주가가 수십 원으로 끊겼다. 버림이든 반올림이든 1이다.
        for adjust in (lambda price: price // divisor, lambda price: round(price / divisor)):
            following = raw * 13 // 10
            factor = _factor(
                (raw, adjust(raw), 1000000), (following, adjust(following), shares)
            )
            assert factor == 1

    @pytest.mark.parametrize("shares", [1000000, 1003000, 1100000])
    def test_tick_rounded_adjusted_price_keeps_one(self, shares: int) -> None:
        # 수정주가가 날마다 호가 단위(5원)로 올라가도 사건으로 보지 않는다.
        assert _factor((5000, 1000, 1000000), (5010, 1005, shares)) == 1

    def test_bonus_issue_is_counted_once(self) -> None:
        # 권리락일에는 주식 수가 그대로이고 기준가는 올림 때문에 절반보다 조금 높다.
        assert _factor((30050, 15050, 1000000), (15500, 15500, 1000000)) == 2
        assert _factor((16000, 16000, 1000000), (16100, 16100, 2000000)) == 1

    def test_paid_rights_issue_keeps_the_price_ratio(self) -> None:
        factor = _factor((100000, 96300, 1000000), (96000, 96000, 1000000))

        assert factor == Fraction(100000, 96300)

    @pytest.mark.parametrize(
        ("change", "error"),
        [
            ({"previous_raw": Decimal(0)}, ValueError),
            ({"adjusted": 1.0}, TypeError),
            ({"shares": 0}, ValueError),
            ({"previous_shares": Decimal(1)}, TypeError),
            ({"shares": True}, TypeError),
        ],
    )
    def test_invalid_input_is_rejected(self, change: dict, error: type) -> None:
        arguments = {
            "previous_raw": Decimal(1),
            "previous_adjusted": Decimal(1),
            "previous_shares": 1,
            "raw": Decimal(1),
            "adjusted": Decimal(1),
            "shares": 1,
        }
        with pytest.raises(error):
            estimate_share_factor(**(arguments | change))


class TestPastMarketData:
    """PastMarketData: 정한 날 뒤를 막고 원본 값을 검사한다.

    @doc: knowledge/semantic/design/Backtest.md#43-pastmarketdata
    """

    def test_later_days_are_locked_without_calling_the_source(self, market_data: Callable) -> None:
        source = market_data({A: [(100, 110)] * 4})
        past = PastMarketData(source, source.days[1])

        assert past.trading_days() == source.days[:2]
        assert past.quotes(source.days[1])[A].bar.close == 110
        source.requested.clear()
        for read in (past.quotes, past.index_close):
            with pytest.raises(LockedDataError):
                read(source.days[2])
        assert source.requested == []

    def test_wrapping_again_cannot_open_later_days(self, market_data: Callable) -> None:
        source = market_data({A: [(100, 110)] * 4})
        again = PastMarketData(PastMarketData(source, source.days[1]), source.days[3])

        assert again.trading_days() == source.days[:2]
        with pytest.raises(LockedDataError):
            PastMarketData(source, source.days[1]).quotes(source.days[3])
        with pytest.raises(ValueError):
            again.quotes(source.days[3])

    def test_as_of_is_when_the_collector_settles(self, market_data: Callable) -> None:
        source = market_data({A: [(100, 110)]})

        expected = datetime(2026, 1, 5, 20, 30, tzinfo=Market.KR.timezone)
        assert PastMarketData(source, source.days[0]).as_of == expected

    def test_quotes_are_read_only_and_holiday_is_rejected(self, market_data: Callable) -> None:
        source = market_data({A: [(100, 110)]})
        past = PastMarketData(source, source.days[0])

        with pytest.raises(TypeError):
            past.quotes(source.days[0])[B] = None  # type: ignore[index]
        with pytest.raises(ValueError):
            past.quotes(source.days[0] - timedelta(days=1))
        with pytest.raises(TypeError):
            past.quotes(datetime(2026, 1, 5))

    def test_wrong_source_values_are_rejected(self, market_data: Callable) -> None:
        source = market_data({A: [(100, 110)] * 2}, index=[100, 0])
        first, second = source.days
        past = PastMarketData(source, second)
        with pytest.raises(ValueError):
            past.index_close(second)

        tomorrow = source.quotes(second)
        source.quotes = lambda day: tomorrow
        with pytest.raises(ValueError, match="not 2026-01-05"):
            past.quotes(first)
        source.quotes = lambda day: {B: tomorrow[A]}
        with pytest.raises(ValueError):
            past.quotes(second)

        source.days = (second, first)
        with pytest.raises(ValueError):
            PastMarketData(source, second)


class TestDailySeries:
    """PastMarketData.daily_series: 한 번만 읽고, 보관한 미래를 보여 주지 않는다.

    @doc: knowledge/semantic/design/Backtest.md#43-pastmarketdata
    """

    def test_kept_later_days_are_not_shown(self, market_data: Callable) -> None:
        source = market_data(
            {A: [(10, 10), (20, 20), None, (40, 40), (50, 50)]},
            factors={(A, 2): Fraction(2), (A, 3): Fraction(3)},
        )
        whole = PastMarketData(source, source.days[-1])
        assert whole.daily_series()[A].closes == (10, 20, None, 40, 50)

        past = PastMarketData(whole, source.days[2])
        series = past.daily_series()[A]
        assert series.days == source.days[:3]
        assert series.closes == (10, 20, None)
        assert series.volumes == (1000, 1000, None)
        assert series.share_factors == (1, 1, 2)
        assert past.daily_series(2)[A].days == source.days[1:3]
        assert past.origin is whole.origin
        assert past.origin is not PastMarketData(source, source.days[2]).origin

    def test_only_needed_days_are_read_once(self, market_data: Callable) -> None:
        source = market_data({A: [(10, 10)] * 6})
        whole = PastMarketData(source, source.days[-1])

        PastMarketData(whole, source.days[3]).daily_series(2)
        assert source.requested == list(source.days[2:4])
        PastMarketData(whole, source.days[4]).daily_series(3)
        assert source.requested == list(source.days[2:5])

    def test_full_bars_are_given_only_when_asked(self, market_data: Callable) -> None:
        source = market_data(
            {A: [(10, 12), (25, 20), None, (40, 44)], B: [(10, 10), None, None, None]},
            factors={(A, 2): Fraction(2), (B, 2): Fraction(3)},
        )
        whole = PastMarketData(source, source.days[-1])
        plain = whole.daily_series()[A]
        assert (plain.opens, plain.highs, plain.lows) == (None, None, None)

        # 종가만 읽어 둔 날도 세 값이 맞게 나오고, 그 뒤에는 다시 읽지 않는다.
        source.requested.clear()
        past = PastMarketData(whole, source.days[2])
        full = past.daily_series(full_bars=True)[A]
        assert (full.opens, full.highs, full.lows) == (
            (10, 25, None),
            (12, 25, None),
            (10, 20, None),
        )
        assert (full.closes, full.volumes) == ((12, 20, None), (1000, 1000, None))
        assert full.share_factors == (1, 1, 2)
        assert source.requested == list(source.days[:3])
        assert past.daily_series(full_bars=True)[A] == full
        assert whole.daily_series()[A] == plain
        assert source.requested == list(source.days[:3])
        # 거래 없이 배율만 있는 기간.
        assert past.daily_series(1, full_bars=True)[B].highs == (None,)
        with pytest.raises(TypeError, match="full_bars"):
            past.daily_series(full_bars=1)

    def test_bar_outside_its_range_cannot_reach_a_series(self, market_data: Callable) -> None:
        bar = market_data({A: [(10, 12)]}).quotes(DAY0)[A].bar
        for change in ({"high": Decimal(11)}, {"low": Decimal(11)}):
            with pytest.raises(ValueError, match="low <= open, close <= high"):
                replace(bar, **change)

    def test_instrument_without_trading_is_absent(self, market_data: Callable) -> None:
        source = market_data({A: [(10, 10)] * 3, B: [(10, 10), None, None]})
        past = PastMarketData(source, source.days[-1])

        assert past.daily_series(2).keys() == {A}
        assert past.daily_series(99).keys() == {A, B}

    @pytest.mark.parametrize(("count", "error"), [(0, ValueError), (1.0, TypeError)])
    def test_invalid_count_is_rejected(
        self, market_data: Callable, count: object, error: type
    ) -> None:
        source = market_data({A: [(10, 10)]})
        with pytest.raises(error):
            PastMarketData(source, source.days[0]).daily_series(count)


class TestRiskFreeRate:
    """PastMarketData의 금리: 그날까지만 주고 값을 검사한다.

    @doc: knowledge/semantic/design/Backtest.md#43-pastmarketdata
    """

    def test_later_rates_are_locked(self, market_data: Callable) -> None:
        source = market_data({A: [(10, 10)] * 4}, rates=["3.42", "0", "-0.1", "9"])
        past = PastMarketData(PastMarketData(source, source.days[3]), source.days[2])

        expected = [Decimal("3.42"), Decimal(0), Decimal("-0.1")]
        assert dict(past.risk_free_rates()) == dict(zip(source.days[:3], expected, strict=True))
        assert list(past.risk_free_rates(2)) == list(source.days[1:3])
        assert past.risk_free_rate(source.days[0]) == expected[0]
        source.requested.clear()
        with pytest.raises(LockedDataError):
            past.risk_free_rate(source.days[3])
        assert source.requested == []
        with pytest.raises(TypeError):
            past.risk_free_rates()[source.days[3]] = Decimal(1)  # type: ignore[index]

    def test_invalid_rate_is_rejected(self, market_data: Callable) -> None:
        source = market_data({A: [(10, 10)]})
        past = PastMarketData(source, source.days[0])
        with pytest.raises(ValueError):
            past.risk_free_rates(0)
        source.risk_free_rate = lambda day: 3.5
        with pytest.raises(TypeError):
            past.risk_free_rate(source.days[0])
