"""예측 합치기: 손으로 계산한 순서와 값, 살 종목, 맞추기, 견준 값, 잘못된 입력.

@doc: knowledge/semantic/design/Backtest.md#10-테스트
"""

import pickle
from collections.abc import Callable, Mapping
from datetime import date, timedelta

import pytest

from roboframework.backtest import (
    PastMarketData,
    PredictionTable,
    combine_predictions,
    compare_predictions,
)
from roboframework.backtest.validation import make_strategies
from roboframework.features import risk_premium_name
from roboframework.market import AssetClass, Instrument, Market

A, B, C, D = (
    Instrument(market=Market.KR, symbol=f"{number:06d}", asset_class=AssetClass.STOCK)
    for number in range(4)
)
DAYS = [date(2026, 1, 5) + timedelta(days=offset) for offset in range(4)]


def _table(*rows: Mapping[Instrument, float], start: int = 0, name: str = "x") -> PredictionTable:
    return PredictionTable(
        prediction_name=name, days=dict(zip(DAYS[start:], rows, strict=False))
    )


def test_order_is_the_mean_rank_and_value_is_the_mean_prediction() -> None:
    """순서 점수는 크기에 끌려가지 않는 순위의 평균이고, 값은 그 종목의 예측의 평균이다.

    @doc: knowledge/semantic/design/Backtest.md#611-예측-합치기
    """
    # 첫 표의 순위는 A > B > C > D, 둘째 표는 B > D > A > C다. 평균은 B, A, D, C 순서다.
    one = _table({A: 9.0, B: 0.03, C: 0.02, D: 0.01})
    other = _table({D: 0.03, C: -0.05, B: 0.05, A: 0.01})
    combined = combine_predictions([one, other])
    assert dict(combined.on(DAYS[0])) == pytest.approx(
        {A: 9.01 / 2, B: 0.04, C: -0.015, D: 0.02}
    )
    assert dict(combined.order_on(DAYS[0])) == pytest.approx(
        {A: 1 / 6, B: 1 / 3, C: -1 / 3, D: -1 / 6}
    )
    # 값은 A가 훨씬 크지만 순위의 평균이 높은 B를 먼저 산다. 값은 그대로 넘긴다.
    assert dict(combined.shortlist(1).on(DAYS[0])) == pytest.approx({B: 0.04})
    assert set(combined.shortlist(4).on(DAYS[0])) == {A, B, D}
    assert one.shortlist(1) is one
    with pytest.raises(ValueError, match="cannot be combined again"):
        combine_predictions([one, combined])


def test_only_expected_gains_are_bought() -> None:
    """순위가 가장 높아도 평균 예측이 0 이하면 사지 않고, 다음 순서의 종목을 산다.

    @doc: knowledge/semantic/design/Backtest.md#611-예측-합치기
    """
    # 평균 순위는 A, B, C 순서지만 평균 예측은 A가 -0.0025, B가 0.01, C가 -0.01이다.
    one = _table({A: -0.01, C: -0.02, B: -0.03}, {A: -0.1, B: -0.2})
    other = _table({B: 0.05, A: 0.005, C: 0.0}, {A: -0.3, B: -0.4})
    combined = combine_predictions([one, other])
    scores = combined.order_on(DAYS[0])
    assert scores[A] > scores[B] > scores[C]
    assert set(combined.shortlist(2).on(DAYS[0])) == {B}
    # 모두 나쁘게 보는 날에는 아무것도 사지 않는다.
    assert combined.shortlist(2).on(DAYS[1]) == {}

    # 순서 점수가 같으면 값이 큰 것을, 값도 같으면 종목 코드가 앞선 것을 고른다.
    tied = combine_predictions([_table({A: 2.0, B: 1.0}), _table({A: 3.0, B: 5.0})])
    assert set(tied.shortlist(1).on(DAYS[0])) == {B}
    same = combine_predictions([_table({B: 2.0, A: 1.0}), _table({A: 2.0, B: 1.0})])
    assert set(same.shortlist(1).on(DAYS[0])) == {A}


def test_equal_mean_ranks_stay_equal_in_any_universe_size() -> None:
    """나누어떨어지지 않는 점수도 순위의 평균이 같으면 정확히 같아, 예측이 큰 것을 고른다.

    @doc: knowledge/semantic/design/Backtest.md#611-예측-합치기
    """
    for size in (7, 50, 200):
        items = [
            Instrument(market=Market.KR, symbol=f"{number:06d}", asset_class=AssetClass.STOCK)
            for number in range(size)
        ]
        # 둘째 표는 첫째의 거꾸로라 모든 종목의 평균 순위가 같고, 셋째는 순위가 다르다.
        up = {item: float(number + 1) for number, item in enumerate(items)}
        down = {item: 2.0 * (size - number) for number, item in enumerate(items)}
        turned = {item: float((number + 3) % size + 1) for number, item in enumerate(items)}
        both = combine_predictions([_table(up), _table(down)])
        assert set(both.order_on(DAYS[0]).values()) == {0.0}
        assert set(both.shortlist(1).on(DAYS[0])) == {items[0]}

        rows = [up, down, turned]
        found = combine_predictions([_table(row) for row in rows]).order_on(DAYS[0])
        places = [sorted(row, key=row.__getitem__) for row in rows]
        totals = {item: sum(place.index(item) for place in places) for item in items}
        assert len(set(found.values())) == len(set(totals.values()))
        for one, other in zip(items, items[1:], strict=False):
            assert (found[one] < found[other]) == (totals[one] < totals[other])

    # 세 순위를 서로 바꿔 가져 평균이 같다. 반올림하지 않으면 A와 C의 평균이 달라진다.
    rows = ({A: 1.0, B: 2.0, C: 3.0, D: 4.0}, {B: 1.0, C: 2.0, A: 3.0, D: 4.0})
    last = {C: 1.0, A: 2.0, B: 3.0, D: 4.0}
    scores = combine_predictions([_table(row) for row in (*rows, last)]).order_on(DAYS[0])
    assert scores[A] == scores[B] == scores[C] < scores[D]


def test_strategies_buy_in_the_mean_rank_order(
    market_data: Callable, settings: Callable
) -> None:
    """연구 설정의 정책이 값이 아니라 순서 점수대로, 정한 수만 산다.

    @doc: knowledge/semantic/design/Backtest.md#611-예측-합치기
    """
    name = risk_premium_name(1)
    one = _table({A: 9.0, B: 0.03, C: 0.02, D: 0.01}, name=name)
    other = _table({D: 0.03, C: -0.05, B: 0.05, A: 0.01}, name=name)
    (strategy,) = make_strategies(
        combine_predictions([one, other]), 1, settings(holding_count=1)
    )
    market = PastMarketData(market_data({A: [(100, 100)] * 2}), DAYS[0])
    assert dict(strategy.decide(market).weights) == {B: 1}


def test_order_survives_pickling_and_changes_the_fingerprint() -> None:
    """새 프로세스로 넘겨도 같고, 순서만 달라도 지문이 다르다.

    @doc: knowledge/semantic/design/Backtest.md#64-predictiontable
    """
    days = {DAYS[0]: {A: 1.0, B: 2.0}}
    plain = PredictionTable(prediction_name="x", days=days)
    first = PredictionTable(prediction_name="x", days=days, order={DAYS[0]: {A: 0.5, B: 0.1}})
    second = PredictionTable(prediction_name="x", days=days, order={DAYS[0]: {A: 0.1, B: 0.5}})
    assert len({table.fingerprint for table in (plain, first, second)}) == 3
    for table in (plain, first):
        assert pickle.loads(pickle.dumps(table)) == table
    for order in ({}, {DAYS[0]: {A: 1.0}}, {DAYS[1]: {A: 1.0, B: 1.0}}):
        with pytest.raises(ValueError, match="same days and instruments"):
            PredictionTable(prediction_name="x", days=days, order=order)


def test_only_shared_days_and_instruments_are_combined() -> None:
    """모든 표에 있는 날과 종목만 쓰고, 종목군이 없던 날은 빈 채로 남는다.

    @doc: knowledge/semantic/design/Backtest.md#611-예측-합치기
    """
    one = _table({A: 1.0}, {A: 1.0, B: 2.0, C: 3.0}, {}, {A: 1.0})
    other = _table({B: 1.0, A: 2.0, D: 9.0}, {A: 1.0}, {B: 1.0}, start=1)
    combined = combine_predictions([one, other])
    assert {day: set(row) for day, row in combined.days.items()} == {
        DAYS[1]: {A, B},
        DAYS[2]: set(),
        DAYS[3]: set(),
    }
    found = compare_predictions(
        [one, other],
        [{DAYS[1]: {A: 0.1, B: 0.2, C: 0.3}}, {DAYS[1]: {A: 0.1, B: 0.2, D: 0.3}}],
    )
    assert found.day_count == 1
    assert found.shared_universe == pytest.approx(2 / 3)
    assert found.rank_correlations == (1.0, -1.0)
    # 하루로는 함께 오르내리는지 알 수 없다.
    assert found.pairs[0].co_movement is None


def test_agreement_of_models() -> None:
    """예측 순위의 상관과, 날마다의 순위 상관이 함께 오르내리는 정도.

    @doc: knowledge/semantic/design/Backtest.md#611-예측-합치기
    """
    up, down, mixed = (
        {A: 1.0, B: 2.0, C: 3.0},
        {A: 3.0, B: 2.0, C: 1.0},
        {A: 1.0, B: 3.0, C: 2.0},
    )
    actual = dict.fromkeys(DAYS, {A: 0.1, B: 0.2, C: 0.3})
    # 날마다의 순위 상관은 첫째 1, −1, 0.5, 1이고 둘째는 그 반대, 셋째는 첫째와 같다.
    first = _table(up, down, mixed, up)
    second = _table(down, up, {A: 3.0, B: 1.0, C: 2.0}, down)
    found = compare_predictions([first, second, first], [actual] * 3)
    assert found.day_count == 4
    assert found.shared_universe == 1
    assert found.rank_correlations == pytest.approx((0.375, -0.375, 0.375))
    assert [(pair.first, pair.second) for pair in found.pairs] == [(0, 1), (0, 2), (1, 2)]
    assert [pair.prediction_correlation for pair in found.pairs] == pytest.approx([-1, 1, -1])
    assert [pair.co_movement for pair in found.pairs] == pytest.approx([-1, 1, -1])


def test_tables_that_cannot_be_combined_are_rejected() -> None:
    """표 하나, 다른 예측, 함께 있는 날이 없음, 바뀐 실제 수익률.

    @doc: knowledge/semantic/design/Backtest.md#611-예측-합치기
    """
    one = _table({A: 1.0, B: 2.0})
    for tables, message in (
        ([one], "at least two"),
        ([one, _table({A: 1.0}, name="y")], "same thing"),
        ([one, _table({A: 1.0}, start=1)], "no day in common"),
    ):
        with pytest.raises(ValueError, match=message):
            combine_predictions(tables)
    with pytest.raises(TypeError, match="PredictionTable"):
        combine_predictions([one, None])
    returns = {DAYS[0]: {A: 0.1, B: 0.2}}
    with pytest.raises(ValueError, match="every table"):
        compare_predictions([one, one], [returns])
    with pytest.raises(ValueError, match="market data has changed"):
        compare_predictions([one, one], [returns, {DAYS[0]: {A: 0.1, B: 0.21}}])
