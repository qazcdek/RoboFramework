"""상장폐지된 보유: 현금이 되는 날과 값, 긴 정지 뒤의 0, 다시 나타남, 자른 가격, 전략에 보이지 않음.

@doc: knowledge/semantic/design/Backtest.md#10-테스트
"""

from collections.abc import Callable, Mapping
from datetime import date
from decimal import Decimal
from fractions import Fraction

import pytest

from roboframework.allocation import ZeroCostModel
from roboframework.backtest import (
    DELISTED_HALT_DAYS,
    CappedJump,
    DailyQuote,
    Delisting,
    FillModel,
    LockedDataError,
    PastMarketData,
    PortfolioSpec,
    Strategy,
    delisting_document,
    run_allocation,
    run_backtest,
    run_tranches,
)
from roboframework.backtest import runner as runner_module
from roboframework.market import AssetClass, Currency, Instrument, Market
from roboframework.models import (
    AllocationDecision,
    AllocationInputs,
    AllocationRule,
    TargetWeights,
)

from .conftest import FakeMarketData, make_quote

A = Instrument(market=Market.KR, symbol="000001", asset_class=AssetClass.STOCK)
C = Instrument(market=Market.KR, symbol="000003", asset_class=AssetClass.STOCK)
# 그날 그 종목의 행이 없다(상장되지 않음). None은 행이 있고 거래가 없던 날이다.
GONE = "gone"
FLAT = (100, 100)

type Day = tuple[int, int] | None | str


class _Rows(FakeMarketData):
    """GONE인 날에는 종목의 행이 없는 시세. dropped의 날은 거래됐지만 수정주가가 없어 봉을 버린 날이다."""

    def __init__(
        self,
        prices: Mapping[Instrument, list[Day]],
        factors: Mapping[tuple[Instrument, int], Fraction] | None = None,
        dropped: Mapping[Instrument, set[int]] | None = None,
    ) -> None:
        super().__init__(prices, factors)  # type: ignore[arg-type]
        self.dropped = dropped or {}

    def quotes(self, day: date) -> dict[Instrument, DailyQuote]:
        offset = self.days.index(day)
        return {
            instrument: make_quote(
                instrument, day, series[offset], self.factors.get((instrument, offset), Fraction(1))  # type: ignore[arg-type]
            )
            for instrument, series in self.prices.items()
            if series[offset] != GONE
        }

    def last_traded_day(self, instrument: Instrument, day: date) -> date | None:
        found = super().last_traded_day(instrument, day)
        dropped = [self.days[n] for n in self.dropped.get(instrument, ()) if self.days[n] <= day]
        if dropped and (found is None or max(dropped) > found):
            return max(dropped)
        return found


class _Plan(Strategy):
    """날 번호마다 정한 비중을 내고, trade_days의 날에만 매매하는 전략. 본 것을 적는다."""

    def __init__(self, weights: Callable[[int], dict[Instrument, str]], trade_days: set[int] | None = None) -> None:
        self.weights = weights
        self.trade_days = trade_days
        self.seen: list[tuple[date, dict, date | None, date | None]] = []

    def decide(self, market: PastMarketData) -> TargetWeights:
        number = len(market.trading_days()) - 1
        chosen = {i: Decimal(w) for i, w in self.weights(number).items()}
        first = market.trading_days()[0]
        # 전략이 볼 수 있는 행의 사실은 그날까지뿐이다.
        self.seen.append(
            (market.last_day, chosen, market.next_listed_day(A, first), market.next_listed_day(A, market.last_day))
        )
        cash = 1 - sum(chosen.values(), Decimal(0))
        return TargetWeights(as_of=market.as_of, weights=chosen, cash={Currency.KRW: cash})

    def trades_after(self, market: PastMarketData) -> bool:
        return self.trade_days is None or len(market.trading_days()) - 1 in self.trade_days


def _buy_once(weight: str = "0.5") -> _Plan:
    return _Plan(lambda number: {A: weight}, {0})


def _run(data: FakeMarketData, strategy: Strategy, **overrides: object):  # type: ignore[no-untyped-def]
    arguments = {
        "data": data, "strategy": strategy, "start": data.trading_days()[1], "end": data.trading_days()[-1],
        "initial_cash": Decimal(10000), "cost_model": ZeroCostModel(),
    } | overrides  # fmt: skip
    return run_backtest(**arguments)


def _with_other(series: list[Day]) -> dict[Instrument, list[Day]]:
    return {A: series, C: [FLAT] * len(series)}


def _equities(result) -> dict[date, Decimal]:  # type: ignore[no-untyped-def]
    return {record.day: record.equity for record in result.records}


class TestEndings:
    """끝나는 모양마다 현금이 되는 날과 값.

    @doc: knowledge/semantic/design/Backtest.md#522-상장폐지된-보유
    """

    def test_liquidation_trading_ends_in_cash_at_the_last_close(self) -> None:
        data = _Rows(_with_other([FLAT, FLAT, None, None, (20, 10), (10, 5), (5, 2), GONE, GONE]))
        result = _run(data, _buy_once())

        # 줄이 끝난 날(6)이 아니라 다음 거래일(7)에 마지막 종가 2로 현금이 된다.
        assert result.delisted == (
            Delisting(
                instrument=A, day=data.days[7], last_traded=data.days[6], halted_days=0, quantity=50,
                price=Decimal(2), value=Decimal(100), is_zeroed=False, unpriced_day=None,
            ),
        )  # fmt: skip
        equities = _equities(result)
        assert equities[data.days[6]] == equities[data.days[7]] == 5100
        assert result.records[-1].cash == 5100 and result.records[-1].weights == {}
        # 매매로 세지 않고 비용도 없다.
        assert list(result.trades) == [data.days[1]] and result.total_cost == 0
        assert result.records[-2].sell_amount == 0
        assert result.holdings == {}
        assert set(result.halted) == {data.days[2], data.days[3]}

    @pytest.mark.parametrize(("halted", "value"), [(DELISTED_HALT_DAYS, 5000), (DELISTED_HALT_DAYS + 1, 0)])
    def test_halt_before_the_end_decides_cash_or_zero(self, halted: int, value: int) -> None:
        data = _Rows(_with_other([FLAT, FLAT, FLAT, *[None] * halted, GONE, GONE]))
        result = _run(data, _buy_once())

        (ending,) = result.delisted
        cash_day = data.days[3 + halted]
        assert (ending.day, ending.last_traded, ending.halted_days) == (cash_day, data.days[2], halted)
        assert (ending.value, ending.is_zeroed) == (value, value == 0)
        equities = _equities(result)
        assert equities[data.days[2 + halted]] == 10000
        assert equities[cash_day] == 5000 + value

    def test_reverse_split_before_liquidation_is_not_a_gain(self) -> None:
        # 정지 중 10주를 1주로 합치고(배율 1/10) 정리매매로 내린다.
        series: list[Day] = [FLAT, FLAT, FLAT, None, None, (600, 500), (300, 200), GONE]
        data = _Rows(_with_other(series), factors={(A, 5): Fraction(1, 10)})
        result = _run(data, _buy_once())

        (ending,) = result.delisted
        assert (ending.quantity, ending.price, ending.value) == (5, 200, 1000)
        assert max(_equities(result).values()) == 10000
        assert result.capped == ()

    def test_a_row_ending_on_the_last_day_of_the_data_is_not_delisted(self) -> None:
        data = _Rows(_with_other([FLAT, FLAT, FLAT, FLAT]))
        assert _run(data, _buy_once()).holdings == {A: 50}

    def test_the_end_of_the_given_data_decides_not_the_end_of_the_run(self) -> None:
        series: list[Day] = [FLAT, FLAT, FLAT, FLAT, GONE, GONE, (120, 120)]
        full = _Rows(_with_other(series))

        # 받은 시세 전체에서 다시 나오므로, 실행이 GONE인 날에 끝나도 폐지가 아니다.
        kept = _run(full, _buy_once(), end=full.days[5])
        assert kept.delisted == () and kept.reappeared == frozenset({A})
        # 받은 시세가 그 앞에서 끝나면(열린 구간처럼) 다시 나오는지 모르므로 폐지다.
        bounded = _run(PastMarketData(full, full.days[5]), _buy_once(), start=full.days[1], end=full.days[5])
        assert [item.day for item in bounded.delisted] == [full.days[4]]
        # 실행이 다시 나오는 날 앞에서 끝나도 같다(실행의 끝에는 매이지 않는다).
        short = _run(_Rows(_with_other([FLAT] * 4 + [GONE] * 3)), _buy_once(), end=full.days[4])
        assert [item.day for item in short.delisted] == [full.days[4]]

    def test_a_reappearing_row_is_not_delisted_and_is_counted(self) -> None:
        data = _Rows(_with_other([FLAT, FLAT, FLAT, GONE, GONE, (120, 120), (120, 120)]))
        result = _run(data, _buy_once())

        assert result.delisted == ()
        assert result.reappeared == frozenset({A}) and result.reappeared_count == 1
        assert {data.days[3], data.days[4]} <= set(result.halted)
        assert result.holdings == {A: 50}
        assert result.records[-1].equity == 5000 + 50 * 120
        assert delisting_document(result) == {"reappeared_count": 1}

    def test_a_dropped_last_bar_is_shown_and_counts_as_the_last_trade(self) -> None:
        # 3일째는 원주가로 거래됐지만 수정주가가 없어 봉을 버렸다. 정지는 그날부터 센다.
        series: list[Day] = [FLAT, FLAT, FLAT, *[None] * (DELISTED_HALT_DAYS + 1), GONE]
        without = _run(_Rows(_with_other(series)), _buy_once())
        assert without.delisted[0].is_zeroed

        data = _Rows(_with_other(series), dropped={A: {3}})
        (ending,) = _run(data, _buy_once()).delisted
        assert (ending.last_traded, ending.unpriced_day) == (data.days[3], data.days[3])
        assert (ending.halted_days, ending.is_zeroed, ending.price) == (DELISTED_HALT_DAYS, False, 100)
        assert ending.to_document()["unpriced_day"] == data.days[3].isoformat()


class TestFuture:
    """폐지되리라는 것과 폐지일은 전략에 보이지 않는다.

    @doc: knowledge/semantic/design/Backtest.md#522-상장폐지된-보유
    """

    def test_changing_the_future_keeps_decisions_up_to_the_end_of_the_row(self) -> None:
        ending = _Rows(_with_other([FLAT] * 4 + [GONE] * 3))
        going_on = _Rows(_with_other([FLAT] * 4 + [(150, 160)] * 3))
        plans = {}
        results = {}
        for name, data in (("ending", ending), ("going_on", going_on)):
            plans[name] = _Plan(lambda number: {A: "0.5"})
            results[name] = _run(data, plans[name])

        last_row = ending.days[3]

        def until(items: list, day: Callable) -> list:
            return [item for item in items if day(item) <= last_row]

        assert until(plans["ending"].seen, lambda item: item[0]) == until(
            plans["going_on"].seen, lambda item: item[0]
        )
        # 전략은 그날 뒤에 행이 있는지 볼 수 없다.
        assert all(item[3] is None for item in plans["ending"].seen + plans["going_on"].seen)
        assert until(list(results["ending"].records), lambda r: r.day) == until(
            list(results["going_on"].records), lambda r: r.day
        )
        assert [item.day for item in results["ending"].delisted] == [ending.days[4]]

    def test_past_data_gives_only_facts_up_to_its_last_day(self) -> None:
        data = _Rows(_with_other([FLAT, (100, 100), None, GONE, GONE, FLAT]), dropped={A: {2}})
        assert data.next_listed_day(A, data.days[2]) == data.days[5]
        assert data.next_listed_day(A, data.days[5]) is None
        assert data.last_traded_day(A, data.days[4]) == data.days[2]
        assert data.last_traded_day(C, data.days[0]) == data.days[0]

        past = PastMarketData(data, data.days[4])
        assert past.next_listed_day(A, data.days[1]) == data.days[2]
        assert past.next_listed_day(A, data.days[2]) is None
        assert past.last_traded_day(A, data.days[4]) == data.days[2]
        with pytest.raises(LockedDataError):
            past.last_traded_day(A, data.days[5])


class TestCap:
    """긴 정지 뒤 다섯 배 넘게 뛴 보유는 정지 앞의 가격으로 자른다.

    @doc: knowledge/semantic/design/Backtest.md#522-상장폐지된-보유
    """

    def _series(self, halted: int, jump: tuple[int, int]) -> list[Day]:
        return [FLAT, FLAT, FLAT, *[None] * halted, jump, (650, 650), (650, 650)]

    @pytest.mark.parametrize("fill", [FillModel(), FillModel(kind="uniform", seed=3)])
    def test_a_jump_after_a_long_halt_is_capped_until_sold(self, fill: FillModel) -> None:
        halted = DELISTED_HALT_DAYS + 1
        data = _Rows(_with_other(self._series(halted, (600, 700))))
        back = 3 + halted
        sell_on = back + 1
        result = _run(data, _Plan(lambda n: {} if n == sell_on else {A: "0.5"}, {0, sell_on}), fill=fill)

        assert result.capped == (
            CappedJump(instrument=A, day=data.days[back], halted_days=halted, before=Decimal(100),
                       open=Decimal(600), close=Decimal(700)),
        )  # fmt: skip
        assert max(_equities(result).values()) == 10000
        # 파는 값도 자른 가격이다.
        assert result.trades[data.days[sell_on + 1]] == {A: -50}
        assert result.records[-1].sell_amount == 5000 and result.records[-1].equity == 10000
        assert delisting_document(result)["capped"][0]["before"] == 100.0

    @pytest.mark.parametrize(
        ("halted", "jump"), [(DELISTED_HALT_DAYS + 1, (500, 500)), (DELISTED_HALT_DAYS, (1000, 1000))]
    )
    def test_a_smaller_jump_or_a_shorter_halt_is_not_capped(self, halted: int, jump: tuple[int, int]) -> None:
        data = _Rows(_with_other(self._series(halted, jump)))
        result = _run(data, _buy_once())
        assert result.capped == ()
        assert result.records[-1].equity == 5000 + 50 * 650


class TestAccounts:
    """몫 여럿과 운용 층의 굴리기, 폐지 종목이 없는 백테스트.

    @doc: knowledge/semantic/design/Backtest.md#522-상장폐지된-보유
    """

    def test_each_tranche_records_its_own_delisting(self) -> None:
        data = _Rows(_with_other([FLAT, FLAT, (5, 2), GONE]))
        result = run_tranches(
            data=data, strategies=[_buy_once(), _buy_once("1")], start=data.days[1], end=data.days[-1],
            initial_cash=Decimal(10000), cost_model=ZeroCostModel(),
        )  # fmt: skip
        assert [(item.day, item.quantity) for item in result.delisted] == [(data.days[3], 25), (data.days[3], 50)]
        assert result.records[-1].cash == 10000 - 2500 - 5000 + 25 * 2 + 50 * 2

    def test_allocation_accounts_count_delistings_too(self) -> None:
        data = _Rows(_with_other([FLAT, FLAT, FLAT, (5, 2), GONE, GONE]))

        class _All(AllocationRule):
            @property
            def name(self) -> str:
                return "all"

            def _decide(self, inputs: AllocationInputs) -> AllocationDecision:
                return AllocationDecision.from_shares({"a": 1.0})

        result = run_allocation(
            data=PastMarketData(data, data.days[-1]),
            portfolios=[PortfolioSpec(name="a", make=lambda settings: [_Plan(lambda n: {A: "0.5"})])],
            rule=_All(), start=data.days[1], end=data.days[-1], initial_cash=Decimal(10000),
            cost_model=ZeroCostModel(),
        )  # fmt: skip
        assert [item.day for item in result.account.delisted] == [data.days[4]]
        assert [item.day for item in result.portfolios["a"].delisted] == [data.days[4]]

    def test_without_a_delisted_holding_the_result_is_the_same_as_before(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # 들지 않은 C의 행이 끝나도 결과는 폐지 셈이 없던 때와 같다.
        data = _Rows({A: [FLAT, (100, 110), (110, 120), (120, 90), (90, 95)], C: [FLAT, FLAT, GONE, GONE, GONE]})
        now = _run(data, _Plan(lambda n: {A: "0.7"}))
        monkeypatch.setattr(runner_module, "_Listings", lambda source: None)
        before = _run(data, _Plan(lambda n: {A: "0.7"}))

        assert now == before
        assert (now.delisted, now.capped, now.reappeared) == ((), (), frozenset())
        assert delisting_document(now) == {}
