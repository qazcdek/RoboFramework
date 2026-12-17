"""성과 지표: 손 계산, empyrical 검산, 계산할 수 없는 경우, 연도별 표, 상관, 입력 검사.

@doc: knowledge/semantic/design/Backtest.md#10-테스트
"""

import math
import random
from datetime import date, datetime, timedelta
from decimal import Decimal

import empyrical
import numpy as np
import pytest

from roboframework.backtest import (
    DailyRecord,
    compute_metrics,
    compute_yearly_metrics,
    excess_correlation,
    excess_returns,
    measure_costs,
)
from roboframework.market import AssetClass, Instrument, Market

A = Instrument(market=Market.KR, symbol="000001", asset_class=AssetClass.STOCK)
B = Instrument(market=Market.KR, symbol="000002", asset_class=AssetClass.ETF)
FIRST_DAY = date(2026, 1, 5)
START = {"initial_equity": Decimal(1000), "initial_index": Decimal(100)}


def _record(offset: int = 0, **overrides: object) -> DailyRecord:
    fields: dict = {
        "day": FIRST_DAY + timedelta(days=offset),
        "equity": Decimal(1000),
        "cash": Decimal(1000),
        "buy_amount": Decimal(0),
        "sell_amount": Decimal(0),
        "weights": {},
        "index_value": Decimal(100),
    }
    return DailyRecord(**(fields | overrides))


def _series(equities: list, indexes: list | None = None) -> list[DailyRecord]:
    indexes = indexes or [100] * len(equities)
    return [
        _record(offset, equity=Decimal(equity), index_value=Decimal(index))
        for offset, (equity, index) in enumerate(zip(equities, indexes, strict=True))
    ]


def _three_days() -> list[DailyRecord]:
    """일수익률 +10%, -10%, +10%와 지수 수익률 +5%, 0%, 0%."""
    return [
        _record(
            0,
            equity=Decimal(1100),
            cash=Decimal(550),
            buy_amount=Decimal(500),
            weights={A: Decimal("0.5")},
            index_value=Decimal(105),
        ),
        _record(
            1,
            equity=Decimal(990),
            cash=Decimal(0),
            buy_amount=Decimal(660),
            sell_amount=Decimal(220),
            weights={A: Decimal("0.3"), B: Decimal("0.7")},
            index_value=Decimal(105),
        ),
        _record(2, equity=Decimal(1089), cash=Decimal(1089), index_value=Decimal(105)),
    ]


class TestComputeMetrics:
    """compute_metrics: 지표 정의와 경계.

    @doc: knowledge/semantic/design/Backtest.md#33-지표-정의
    @doc: knowledge/semantic/design/Backtest.md#34-compute_metrics
    """

    def test_metrics_match_hand_calculation(self) -> None:
        metrics = compute_metrics(_three_days(), **START)

        # r = 0.1, -0.1, 0.1: 평균 1/30, 표본분산 0.04/3
        sharpe = (1 / 30) / math.sqrt(0.04 / 3) * math.sqrt(252)
        # x = 0.05, -0.1, 0.1: 평균 1/60, 표본분산 (0.0225 - 3/3600) / 2
        information_ratio = (1 / 60) / math.sqrt((0.0225 - 3 / 3600) / 2) * math.sqrt(252)
        turnover = (250 / 1000 + 440 / 1100 + 0) / 3
        assert metrics.annual_return == pytest.approx(8.4)
        assert metrics.cagr == pytest.approx(1.089**84 - 1)
        assert metrics.sharpe == pytest.approx(sharpe)
        assert metrics.information_ratio == pytest.approx(information_ratio)
        assert metrics.turnover == pytest.approx(turnover)
        assert metrics.fitness == pytest.approx(sharpe * math.sqrt(8.4 / turnover))
        assert metrics.max_drawdown == pytest.approx(0.1)
        assert metrics.margin_bps == pytest.approx(89 / 1380 * 10000)
        assert metrics.average_holdings == pytest.approx(1)
        assert metrics.average_cash_ratio == pytest.approx(0.5)
        assert metrics.max_weight == pytest.approx(0.7)

    @pytest.mark.parametrize("annualization", [252, 245])
    def test_standard_metrics_agree_with_empyrical(self, annualization: int) -> None:
        generator = random.Random(7)
        equities, indexes = [Decimal(100_000_000)], [Decimal(2500)]
        for _ in range(500):
            equities.append(round(equities[-1] * Decimal(1 + generator.gauss(0.0005, 0.012))))
            indexes.append(
                round(indexes[-1] * Decimal(1 + generator.gauss(0.0003, 0.01)), 2)
            )
        returns = np.diff(np.array(equities, dtype=float)) / np.array(equities[:-1], dtype=float)
        index_returns = np.diff(np.array(indexes, dtype=float)) / np.array(
            indexes[:-1], dtype=float
        )

        metrics = compute_metrics(
            _series(equities[1:], indexes[1:]),
            initial_equity=equities[0],
            initial_index=indexes[0],
            annualization=annualization,
        )

        assert metrics.annual_return == pytest.approx(returns.mean() * annualization)
        assert metrics.cagr == pytest.approx(
            empyrical.annual_return(returns, annualization=annualization)
        )
        assert metrics.sharpe == pytest.approx(
            empyrical.sharpe_ratio(returns, annualization=annualization)
        )
        assert metrics.max_drawdown == pytest.approx(-empyrical.max_drawdown(returns))
        # empyrical의 excess_sharpe는 연환산하지 않는다.
        assert metrics.information_ratio == pytest.approx(
            empyrical.excess_sharpe(returns, index_returns) * math.sqrt(annualization)
        )

    def test_fitness_uses_turnover_floor_and_keeps_sharpe_sign(self) -> None:
        metrics = compute_metrics(_series([900, 990, 891]), **START)

        assert metrics.turnover == 0
        assert metrics.sharpe is not None and metrics.sharpe < 0
        assert metrics.fitness == pytest.approx(
            metrics.sharpe * math.sqrt(abs(metrics.annual_return) / 0.125)
        )

    def test_untouched_cash_has_no_ratio_metrics(self) -> None:
        metrics = compute_metrics(_series([1000, 1000, 1000]), **START)

        assert metrics.annual_return == 0
        assert metrics.cagr == 0
        assert metrics.sharpe is None
        assert metrics.information_ratio is None
        assert metrics.fitness is None
        assert metrics.margin_bps is None
        assert metrics.turnover == 0
        assert metrics.max_drawdown == 0
        assert metrics.average_holdings == 0
        assert metrics.average_cash_ratio == 1
        assert metrics.max_weight == 0

    def test_constant_growth_counts_as_no_variation(self) -> None:
        equities = [Decimal(1000) * Decimal("1.0007") ** day for day in range(1, 40)]

        metrics = compute_metrics(_series(equities), **START)

        assert metrics.annual_return == pytest.approx(0.0007 * 252)
        assert metrics.sharpe is None
        assert metrics.fitness is None

    def test_following_index_exactly_has_no_information_ratio(self) -> None:
        metrics = compute_metrics(_series([1100, 990, 1300], [110, 99, 130]), **START)

        assert metrics.sharpe is not None
        assert metrics.information_ratio is None

    def test_single_day(self) -> None:
        metrics = compute_metrics(_series([990]), **START)

        assert metrics.annual_return == pytest.approx(-2.52)
        assert metrics.cagr == pytest.approx(0.99**252 - 1)
        assert metrics.max_drawdown == pytest.approx(0.01)
        assert metrics.sharpe is None
        assert metrics.information_ratio is None
        assert metrics.fitness is None

    def test_cagr_beyond_float_range_is_none(self) -> None:
        assert compute_metrics(_series([100_000]), **START).cagr is None

    def test_negative_cash_is_allowed(self) -> None:
        metrics = compute_metrics([_record(cash=Decimal(-100))], **START)

        assert metrics.average_cash_ratio == pytest.approx(-0.1)

    @pytest.mark.parametrize(
        ("records", "overrides", "error"),
        [
            ([], {}, ValueError),
            (iter([_record()]), {}, TypeError),
            (["2026-01-05"], {}, TypeError),
            ([_record(1), _record(0)], {}, ValueError),
            ([_record(0), _record(0)], {}, ValueError),
            ([_record()], {"initial_equity": Decimal(0)}, ValueError),
            ([_record()], {"initial_equity": 1000}, TypeError),
            ([_record()], {"initial_index": Decimal(-1)}, ValueError),
            ([_record()], {"annualization": 0}, ValueError),
            ([_record()], {"annualization": True}, TypeError),
            ([_record()], {"annualization": 252.0}, TypeError),
        ],
    )
    @pytest.mark.parametrize("compute", [compute_metrics, compute_yearly_metrics])
    def test_invalid_input_is_rejected(
        self, compute: object, records: object, overrides: dict, error: type[Exception]
    ) -> None:
        with pytest.raises(error):
            compute(records, **(START | overrides))  # type: ignore[operator]


class TestDailyRecord:
    """DailyRecord: 값 검사와 읽기 전용 복사.

    @doc: knowledge/semantic/design/Backtest.md#31-dailyrecord
    """

    def test_weights_are_copied_and_read_only(self) -> None:
        weights = {A: Decimal("0.5")}
        record = _record(weights=weights)
        weights[B] = Decimal("0.5")

        assert dict(record.weights) == {A: Decimal("0.5")}
        with pytest.raises(TypeError):
            record.weights[B] = Decimal(1)  # type: ignore[index]

    @pytest.mark.parametrize(
        ("overrides", "error"),
        [
            ({"day": datetime(2026, 1, 5)}, TypeError),
            ({"equity": 1000.0}, TypeError),
            ({"equity": Decimal(0)}, ValueError),
            ({"cash": Decimal("NaN")}, ValueError),
            ({"buy_amount": Decimal(-1)}, ValueError),
            ({"sell_amount": Decimal(-1)}, ValueError),
            ({"weights": [A]}, TypeError),
            ({"weights": {"000001": Decimal(1)}}, TypeError),
            ({"weights": {A: 0.5}}, TypeError),
            ({"weights": {A: Decimal(0)}}, ValueError),
            ({"index_value": Decimal(0)}, ValueError),
        ],
    )
    def test_invalid_value_is_rejected(self, overrides: dict, error: type[Exception]) -> None:
        with pytest.raises(error):
            _record(**overrides)


class TestComputeYearlyMetrics:
    """compute_yearly_metrics: 연도마다 앞 연도의 마지막 값에서 시작한다.

    @doc: knowledge/semantic/design/Backtest.md#35-compute_yearly_metrics
    """

    def test_each_year_starts_from_previous_year_end(self) -> None:
        days = [date(2024, 12, 27), date(2024, 12, 30), date(2026, 1, 2), date(2026, 1, 5)]
        values = [(1100, 101), (1200, 102), (1080, 103), (1188, 101)]
        records = [
            _record(day=day, equity=Decimal(equity), index_value=Decimal(index))
            for day, (equity, index) in zip(days, values, strict=True)
        ]

        table = compute_yearly_metrics(records, **START, annualization=245)

        assert list(table) == [2024, 2026]
        assert table[2024] == compute_metrics(records[:2], **START, annualization=245)
        assert table[2026] == compute_metrics(
            records[2:],
            initial_equity=Decimal(1200),
            initial_index=Decimal(102),
            annualization=245,
        )
        assert table[2026].max_drawdown == pytest.approx(0.1)


class TestExcessCorrelation:
    """excess_returns, excess_correlation: 지수 몫을 뺀 수익률의 상관.

    @doc: knowledge/semantic/design/Backtest.md#36-채택-전략과의-상관
    """

    def test_excess_returns_subtract_index_returns(self) -> None:
        excess = excess_returns(_three_days(), **START)

        assert list(excess) == [FIRST_DAY + timedelta(days=offset) for offset in range(3)]
        assert list(excess.values()) == pytest.approx([0.05, -0.1, 0.1])

    def test_correlation_uses_only_common_days(self) -> None:
        days = [FIRST_DAY + timedelta(days=offset) for offset in range(6)]
        candidate = dict(zip(days[:5], [0.01, 0.02, -0.01, 0.03, 9.0], strict=True))
        adopted = dict(zip([*days[:4], days[5]], [0.02, 0.01, 0.0, 0.01, -9.0], strict=True))

        expected = np.corrcoef([0.01, 0.02, -0.01, 0.03], [0.02, 0.01, 0.0, 0.01])[0, 1]
        assert excess_correlation(candidate, adopted) == pytest.approx(expected)

    def test_same_and_opposite_strategies(self) -> None:
        excess = excess_returns(_three_days(), **START)
        opposite = {day: -value for day, value in excess.items()}

        assert excess_correlation(excess, excess) == pytest.approx(1)
        assert excess_correlation(excess, opposite) == pytest.approx(-1)

    def test_correlation_is_none_without_enough_days_or_variation(self) -> None:
        days = [FIRST_DAY + timedelta(days=offset) for offset in range(3)]
        moving = dict(zip(days, [0.01, -0.02, 0.03], strict=True))

        assert excess_correlation(moving, dict.fromkeys(days, 0.01)) is None
        assert excess_correlation(moving, {day: moving[day] for day in days[:2]}) is None
        assert excess_correlation(moving, {}) is None

    @pytest.mark.parametrize(
        ("adopted", "error"),
        [
            ([0.1], TypeError),
            ({"2026-01-05": 0.1}, TypeError),
            ({FIRST_DAY: Decimal("0.1")}, TypeError),
            ({FIRST_DAY: math.nan}, ValueError),
        ],
    )
    def test_invalid_series_is_rejected(self, adopted: object, error: type[Exception]) -> None:
        with pytest.raises(error):
            excess_correlation({FIRST_DAY: 0.1}, adopted)  # type: ignore[arg-type]


def test_costs_are_added_back_day_by_day() -> None:
    """손으로 계산한 비용 전 수익과 한 해 비용. 비용이 없으면 두 수익이 같다.

    @doc: knowledge/semantic/design/Backtest.md#37-비용의-크기
    """
    records = _series([1100, 990, 1089])
    costs = {FIRST_DAY: Decimal(10), FIRST_DAY + timedelta(days=1): Decimal(22)}
    found = measure_costs(records, costs, initial_equity=Decimal(1000), annualization=100)
    assert found.total_return == pytest.approx(0.089)
    assert found.gross_return == pytest.approx(1.11 * 0.92 * 1.1 - 1)
    assert found.annual_cost == pytest.approx((0.01 + 0.02) / 3 * 100)

    free = measure_costs(records, {}, initial_equity=Decimal(1000))
    assert free.gross_return == pytest.approx(free.total_return)
    assert free.annual_cost == 0
    for wrong in ({FIRST_DAY - timedelta(days=1): Decimal(1)}, {FIRST_DAY: Decimal(-1)}):
        with pytest.raises(ValueError, match="costs must"):
            measure_costs(records, wrong, initial_equity=Decimal(1000))
