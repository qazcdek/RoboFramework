"""일 단위 실행기: 체결 시점, 미래 정보 차단, 분할, 거래정지, 작은 종목군, 입력 검사.

@doc: knowledge/semantic/design/Backtest.md#10-테스트
"""

import hashlib
import subprocess
import sys
from collections.abc import Callable
from datetime import date, timedelta
from decimal import Decimal
from fractions import Fraction

import pytest

from roboframework.allocation import KisCostModel, RateCostModel, ZeroCostModel
from roboframework.backtest import (
    LockedDataError,
    check_universe,
    compute_metrics,
    estimate_share_factor,
    run_backtest,
)
from roboframework.market import AssetClass, Currency, Instrument, Market
from roboframework.models import TargetWeights

A = Instrument(market=Market.KR, symbol="000001", asset_class=AssetClass.STOCK)
B = Instrument(market=Market.KR, symbol="000002", asset_class=AssetClass.ETF)
APPLE = Instrument(market=Market.US, symbol="AAPL", asset_class=AssetClass.STOCK)


def _run(data: object, strategy: object, **overrides: object) -> object:
    arguments = {
        "data": data,
        "strategy": strategy,
        "start": data.days[1],
        "end": data.days[-1],
        "initial_cash": Decimal(10000),
        "cost_model": ZeroCostModel(),
    }
    return run_backtest(**(arguments | overrides))


class TestRunBacktest:
    """run_backtest: 결정, 체결, 평가.

    @doc: knowledge/semantic/design/Backtest.md#52-run_backtest
    """

    def test_decision_is_filled_at_next_open_with_costs(
        self, market_data: Callable, strategy: Callable
    ) -> None:
        data = market_data({A: [(90, 100), (125, 150), (200, 180)]}, index=[100, 110, 121])
        targets = {data.days[0]: {A: "0.5"}, data.days[1]: {}}
        costs = RateCostModel(
            buy_fee_rate=Decimal("0.01"),
            sell_fee_rate=Decimal("0.01"),
            sell_tax_rate=Decimal("0.02"),
        )

        result = _run(data, strategy(lambda m: targets[m.last_day]), cost_model=costs)

        # 5000 / 125 = 40주를 첫날 종가 100이 아니라 다음 날 시가 125에 산다.
        assert result.trades == {data.days[1]: {A: 40}, data.days[2]: {A: -40}}
        first, second = result.records
        assert (first.cash, first.equity) == (4950, 4950 + 40 * 150)
        assert (first.buy_amount, first.sell_amount) == (5000, 0)
        assert float(first.weights[A]) == pytest.approx(6000 / 10950)
        assert second.cash == second.equity == 4950 + 8000 - 240
        assert (second.buy_amount, second.sell_amount) == (0, 8000)
        assert result.total_cost == 50 + 240
        assert list(result.costs.values()) == [50, 240]
        assert result.costs.keys() == result.trades.keys()
        assert result.holdings == {}
        assert result.initial_index == 100
        assert result.metrics == compute_metrics(
            result.records, initial_equity=Decimal(10000), initial_index=Decimal(100)
        )

    def test_strategy_cannot_read_the_fill_day(
        self, market_data: Callable, strategy: Callable
    ) -> None:
        data = market_data({A: [(100, 100)] * 4})
        seen = []

        def peek(market: object) -> dict:
            seen.append((market.last_day, market.trading_days()[-1]))
            with pytest.raises(LockedDataError):
                market.quotes(market.last_day + timedelta(days=1))
            with pytest.raises(LockedDataError):
                market.index_close(market.last_day + timedelta(days=1))
            return {}

        _run(data, strategy(peek))

        # 마지막 날의 종가로는 체결할 날이 없어 결정하지 않는다.
        assert seen == [(day, day) for day in data.days[:3]]

    def test_future_prices_do_not_change_earlier_results(
        self, market_data: Callable, strategy: Callable
    ) -> None:
        def momentum(market: object) -> dict:
            bar = market.quotes(market.last_day)[A].bar
            return {A: "0.9"} if bar.close > bar.open else {A: "0.1"}

        past = [(100, 110), (111, 105), (104, 120)]
        calm = _run(market_data({A: [*past, (121, 122), (122, 123)]}), strategy(momentum))
        crash = _run(market_data({A: [*past, (60, 30), (20, 10)]}), strategy(momentum))

        assert calm.records[:2] == crash.records[:2]
        assert calm.records[2] != crash.records[2]

    @pytest.mark.parametrize(
        ("prices", "factor", "shares", "cash"),
        [
            ([(1000, 1000), (1000, 1000), (20, 20)], Fraction(50), 450, Decimal(1000)),
            # 9주 ÷ 2 = 4.5주: 4주와 0.5주 값(2000원 × 0.5)
            ([(1000, 1000), (1000, 1000), (2000, 2000)], Fraction(1, 2), 4, Decimal(2000)),
            # 9주 ÷ 3은 딱 3주다.
            ([(1000, 1000), (1000, 1000), (3000, 3000)], Fraction(1, 3), 3, Decimal(1000)),
        ],
    )
    def test_split_keeps_equity(
        self,
        market_data: Callable,
        strategy: Callable,
        prices: list,
        factor: Fraction,
        shares: int,
        cash: Decimal,
    ) -> None:
        data = market_data({A: prices}, {(A, 2): factor})

        # 기준을 크게 두어 첫 매수 뒤에는 사고팔지 않게 한다.
        result = _run(data, strategy(lambda m: {A: "0.9"}), skip_threshold=Decimal("0.2"))

        assert result.trades == {data.days[1]: {A: 9}}
        assert result.holdings == {A: shares}
        assert result.records[-1].cash == cash
        assert [record.equity for record in result.records] == [10000, 10000]

    def test_kakao_split_turns_100_shares_into_500(
        self, market_data: Callable, strategy: Callable
    ) -> None:
        factor = estimate_share_factor(
            previous_raw=Decimal(558000),
            previous_adjusted=Decimal(112000),
            previous_shares=88761861,
            raw=Decimal(120500),
            adjusted=Decimal(120500),
            shares=443809305,
        )
        data = market_data(
            {A: [(558000, 558000), (558000, 558000), None, (120500, 120500)]}, {(A, 3): factor}
        )

        result = _run(
            data,
            strategy(lambda m: {A: "1"}),
            initial_cash=Decimal(55800000),
            skip_threshold=Decimal("0.5"),
        )

        assert result.trades == {data.days[1]: {A: 100}}
        assert result.holdings == {A: 500}
        assert result.records[-1].cash == 0

    def test_halted_holding_is_kept_and_split_during_halt(
        self, market_data: Callable, strategy: Callable
    ) -> None:
        data = market_data(
            {A: [(1000, 1000), (1000, 1200), None, None, (130, 140)]}, {(A, 3): Fraction(10)}
        )
        targets = {data.days[0]: {A: "0.5"}}

        result = _run(data, strategy(lambda m: targets.get(m.last_day, {})))

        # 정지된 동안 팔지 못하고 마지막 종가로 평가하다가, 다시 열린 날 시가에 판다.
        assert [record.equity for record in result.records] == [11000, 11000, 11000, 11500]
        assert result.trades == {data.days[1]: {A: 5}, data.days[4]: {A: -50}}
        assert result.halted == {data.days[2]: {A}, data.days[3]: {A}}

    def test_weights_keep_total_equity_base_while_a_holding_is_halted(
        self, market_data: Callable, strategy: Callable
    ) -> None:
        data = market_data({A: [(100, 100), (100, 100), None], B: [(100, 100)] * 3})
        targets = {data.days[0]: {A: "0.5"}, data.days[1]: {B: "0.3"}}

        result = _run(data, strategy(lambda m: targets[m.last_day]))

        # 총자산 10000의 30%다. 남은 현금 5000의 30%가 아니다.
        assert result.trades[data.days[2]] == {B: 30}
        assert result.holdings[A] == 50

    def test_weights_shrink_when_halted_holding_leaves_too_little_cash(
        self, market_data: Callable, strategy: Callable
    ) -> None:
        data = market_data({A: [(100, 100), (100, 100), None], B: [(100, 100)] * 3})
        targets = {data.days[0]: {A: "0.5"}, data.days[1]: {B: "1"}}

        result = _run(data, strategy(lambda m: targets[m.last_day]))

        assert result.holdings == {A: 50, B: 50}
        assert result.records[-1].cash == 0

    def test_target_without_price_stays_in_cash(
        self, market_data: Callable, strategy: Callable
    ) -> None:
        data = market_data({A: [(100, 100), None], B: [(100, 100)] * 2})

        result = _run(data, strategy(lambda m: {A: "0.5", B: "0.2"}))

        assert result.holdings == {B: 20}
        assert result.records[0].cash == 8000
        assert result.halted == {}

    def test_wrong_targets_are_rejected(self, market_data: Callable, strategy: Callable) -> None:
        data = market_data({A: [(100, 100)] * 2})
        with pytest.raises(ValueError, match="AAPL"):
            _run(data, strategy(lambda m: {APPLE: "0.5"}))

        stale = strategy(lambda m: {})
        stale.decide = lambda m: TargetWeights(
            as_of=m.as_of + timedelta(days=1), weights={}, cash={Currency.KRW: Decimal(1)}
        )
        with pytest.raises(ValueError, match="as_of"):
            _run(data, stale)
        stale.decide = lambda m: TargetWeights(
            as_of=m.as_of, weights={}, cash={Currency.USD: Decimal(1)}
        )
        with pytest.raises(ValueError, match="KRW"):
            _run(data, stale)
        stale.decide = lambda m: {A: 1}
        with pytest.raises(TypeError):
            _run(data, stale)

    @pytest.mark.parametrize(
        ("overrides", "error"),
        [
            ({"strategy": object()}, TypeError),
            ({"cost_model": None}, TypeError),
            ({"initial_cash": 10000}, TypeError),
            ({"initial_cash": Decimal(0)}, ValueError),
            ({"skip_threshold": Decimal(2)}, ValueError),
            ({"annualization": 0}, ValueError),
            ({"universe": []}, ValueError),
            ({"universe": ["000001"]}, TypeError),
        ],
    )
    def test_invalid_settings_are_rejected(
        self, market_data: Callable, strategy: Callable, overrides: dict, error: type
    ) -> None:
        data = market_data({A: [(100, 100)] * 2})
        with pytest.raises(error):
            _run(data, **({"strategy": strategy(lambda m: {})} | overrides))

    def test_invalid_periods_are_rejected(self, market_data: Callable, strategy: Callable) -> None:
        data = market_data({A: [(100, 100)] * 3})
        idle = strategy(lambda m: {})
        first, last = data.days[0], data.days[-1]

        with pytest.raises(ValueError, match="before"):
            _run(data, idle, start=first)
        with pytest.raises(ValueError, match="after"):
            _run(data, idle, start=last, end=first)
        later = last + timedelta(days=1)
        with pytest.raises(ValueError, match="no trading day"):
            _run(data, idle, start=later, end=later)

    def test_backtest_does_not_import_broker_or_llm(self) -> None:
        code = (
            "import sys, roboframework.backtest;"
            "bad = [m for m in sys.modules if m.startswith(('roboframework.broker',"
            " 'roboframework.llm', 'roboframework.marketdata'))];"
            "sys.exit(str(bad) if bad else 0)"
        )
        subprocess.run([sys.executable, "-c", code], check=True)


class TestTradingDays:
    """Strategy.trades_after: 정한 날에만 매매하고, 못 사고판 종목은 다음 매매일까지 둔다.

    @doc: knowledge/semantic/design/Backtest.md#52-run_backtest
    """

    @staticmethod
    def _weekly(strategy: Callable, choose: Callable, positions: set[int]) -> object:
        """번호가 positions에 든 날의 결정으로만 매매하는 전략. 결정한 날을 decided에 적는다."""

        class Weekly(strategy):
            def __init__(self) -> None:
                super().__init__(choose)
                self.decided: list[int] = []

            def decide(self, market: object) -> TargetWeights:
                self.decided.append(len(market.trading_days()) - 1)
                return super().decide(market)

            def trades_after(self, market: object) -> bool:
                return len(market.trading_days()) - 1 in positions

        return Weekly()

    def test_no_trade_between_trading_days(self, market_data: Callable, strategy: Callable) -> None:
        # 값이 크게 움직여 날마다 매매하는 전략이면 매일 비중을 되돌린다.
        prices = [(100, 100), (100, 200), (200, 100), (100, 300), (300, 100), (100, 100)]
        data = market_data({A: prices, B: [(100, 100)] * 6})

        def half(market: object) -> dict:
            return {A: "0.5", B: "0.5"}

        weekly = self._weekly(strategy, half, {3})
        result = _run(data, weekly)
        assert list(result.trades) == [data.days[1], data.days[4]]
        assert weekly.decided == [0, 3]
        assert len(result.records) == 5
        assert len(_run(data, strategy(half)).trades) > 2

    def test_halted_instruments_wait_for_the_next_trading_day(
        self, market_data: Callable, strategy: Callable
    ) -> None:
        # 2일의 시가로 A를 팔고 B를 사려 했지만 둘 다 멈췄고, 3일에 다시 거래된다.
        data = market_data(
            {
                A: [(100, 100), (100, 100), None, (100, 100), (100, 100), (100, 100)],
                B: [(100, 100), (100, 100), None, (100, 100), (100, 100), (100, 100)],
            }
        )
        swap = self._weekly(
            strategy, lambda m: {A: "0.5"} if len(m.trading_days()) == 1 else {B: "0.5"}, {1, 4}
        )
        result = _run(data, swap)
        assert dict(result.trades) == {data.days[1]: {A: 50}, data.days[5]: {A: -50, B: 50}}
        assert [record.cash / record.equity for record in result.records] == [Decimal("0.5")] * 5

    def test_split_between_trading_days_keeps_the_value(
        self, market_data: Callable, strategy: Callable
    ) -> None:
        data = market_data(
            {A: [(100, 100), (100, 100), (20, 20)]}, factors={(A, 2): Fraction(5)}
        )
        result = _run(data, self._weekly(strategy, lambda m: {A: "1"}, set()))
        assert result.holdings == {A: 500}
        assert result.records[-1].equity == 10000
        assert list(result.trades) == [data.days[1]]

    def test_answer_must_be_bool(self, market_data: Callable, strategy: Callable) -> None:
        data = market_data({A: [(100, 100)] * 3})
        broken = strategy(lambda m: {})
        broken.trades_after = lambda market: None
        with pytest.raises(TypeError, match="trades_after"):
            _run(data, broken)


class TestCheckUniverse:
    """check_universe: 작은 종목군만 보이고 살 수 있다.

    @doc: knowledge/semantic/design/Backtest.md#54-작은-종목군-검사
    """

    def test_same_strategy_runs_on_both_universes(
        self, market_data: Callable, strategy: Callable
    ) -> None:
        data = market_data({A: [(100, 100), (100, 100)], B: [(100, 100), (100, 200)]})
        equal = strategy(
            lambda m: dict.fromkeys(
                m.quotes(m.last_day), str(Decimal(1) / len(m.quotes(m.last_day)))
            )
        )

        check = check_universe(
            data=data,
            strategy=equal,
            universe=[A],
            start=data.days[1],
            end=data.days[1],
            initial_cash=Decimal(10000),
            cost_model=ZeroCostModel(),
        )

        assert check.full.holdings == {A: 50, B: 50}
        assert check.restricted.holdings == {A: 100}
        assert check.full.metrics.annual_return > check.restricted.metrics.annual_return == 0

    def test_target_outside_universe_is_rejected(
        self, market_data: Callable, strategy: Callable
    ) -> None:
        data = market_data({A: [(100, 100)] * 2, B: [(100, 100)] * 2})
        with pytest.raises(ValueError, match="outside"):
            _run(data, strategy(lambda m: {B: "0.5"}), universe={A})


class TestDailyCostModel:
    """날마다의 비용 모델: 비율 모델은 앞과 같고, 한국투자증권 모델은 그날의 세율을 쓴다.

    @doc: knowledge/semantic/design/Backtest.md#52-run_backtest
    """

    def test_rate_costs_give_the_results_from_before_the_cost_kinds(
        self, market_data: Callable, strategy: Callable, random_walk: Callable
    ) -> None:
        from roboframework.backtest import FillModel

        data = market_data(random_walk(6, 40, seed=7))
        names = sorted(data.prices, key=lambda i: i.symbol)

        def choose(market: object) -> dict:
            count = data.days.index(market.last_day) + 1  # type: ignore[attr-defined]
            return {i: "0.3" for i in names[count % 3 : count % 3 + 3]}

        cost = RateCostModel(
            buy_fee_rate=Decimal("0.00015"), sell_fee_rate=Decimal("0.00015"), sell_tax_rate=Decimal("0.002")
        )
        # 비용 모델의 종류가 생기기 전(M3-T7 앞)에 같은 시세와 전략으로 낸 값.
        expected = {
            None: ("3538297.07795", "99084587.92205", "ef99b67c5466f8d2f16bc81f98b1dfa9e02d60cda0afb60051f1cd02d9d16530"),
            3: ("3429379.02640", "93221326.97360", "29ffd0559d9e090b1f37db1ea25194eb10eb2086cff9617f347e86e7a4dcdf7b"),
        }
        for seed, (total, equity, digest) in expected.items():
            fill = {} if seed is None else {"fill": FillModel(kind="triangular", seed=seed)}
            result = _run(
                data, strategy(choose), initial_cash=Decimal(100_000_000), cost_model=cost, **fill
            )
            text = repr([(r.day, r.cash, r.equity) for r in result.records]) + repr(
                sorted((d, str(c)) for d, c in result.costs.items())
            )
            assert (str(result.total_cost), str(result.records[-1].equity)) == (total, equity)
            assert hashlib.sha256(text.encode()).hexdigest() == digest

    def _year_end(self, market_data: Callable, instrument: Instrument) -> object:
        data = market_data({instrument: [(10000, 10000)] * 5})
        data.days = (
            date(2025, 12, 26),
            date(2025, 12, 29),
            date(2025, 12, 30),
            date(2026, 1, 2),
            date(2026, 1, 5),
        )
        return data

    def test_the_sell_tax_changes_on_the_first_trading_day_of_2026(
        self, market_data: Callable, strategy: Callable
    ) -> None:
        # 시장 정보가 없는 주식이라 코스피·코스닥 합계(2025년 0.15%, 2026년 0.20%)로 잰다.
        data = self._year_end(market_data, A)
        model = KisCostModel.bankis()
        costs = {}
        for held in (1, 2):
            hold = set(data.days[:held])
            result = _run(
                data,
                strategy(lambda m, hold=hold: {A: "0.5"} if m.last_day in hold else {}),
                initial_cash=Decimal(10_000_000),
                cost_model=model,
            )
            assert list(result.trades.values()) == [{A: 500}, {A: -500}]
            costs[held] = list(result.costs.items())
        # 5,000,000원의 수수료 702원(0.0140527%), 매도세 7,500원(2025)과 10,000원(2026).
        assert costs[1] == [(date(2025, 12, 29), 702), (date(2025, 12, 30), 702 + 7500)]
        assert costs[2] == [(date(2025, 12, 29), 702), (date(2026, 1, 2), 702 + 10000)]

    def test_an_etf_sell_pays_no_tax(self, market_data: Callable, strategy: Callable) -> None:
        data = self._year_end(market_data, B)
        hold = {data.days[0]}
        result = _run(
            data,
            strategy(lambda m: {B: "0.5"} if m.last_day in hold else {}),
            initial_cash=Decimal(10_000_000),
            cost_model=KisCostModel.bankis(),
        )
        # ETF 수수료 0.0146527%: 5,000,000원에 732원, 매도에도 732원만.
        assert list(result.costs.values()) == [732, 732]
