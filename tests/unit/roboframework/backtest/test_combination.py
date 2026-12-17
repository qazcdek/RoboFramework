"""예측 합치기: 손으로 계산한 순서와 크기, 맞추기, 견준 값, 잘못된 입력.

@doc: knowledge/semantic/design/Backtest.md#10-테스트
"""

from collections.abc import Mapping
from datetime import date, timedelta

import pytest

from roboframework.backtest import PredictionTable, combine_predictions, compare_predictions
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


def test_order_is_the_mean_rank_and_size_is_the_mean_of_each_place() -> None:
    """순서는 크기가 아니라 순위의 평균이 정하고, 값은 그 자리의 예측의 평균이다.

    @doc: knowledge/semantic/design/Backtest.md#611-예측-합치기
    """
    # 첫 표의 순위는 A > B > C > D, 둘째 표는 B > D > A > C다. 평균은 B, A, D, C 순서다.
    one = _table({A: 9.0, B: 0.03, C: 0.02, D: 0.01})
    other = _table({D: 0.03, C: -0.05, B: 0.05, A: 0.01})
    combined = combine_predictions([one, other]).on(DAYS[0])
    assert dict(combined) == pytest.approx(
        {B: (9 + 0.05) / 2, A: (0.03 + 0.03) / 2, D: (0.02 + 0.01) / 2, C: (0.01 - 0.05) / 2}
    )

    # 평균 순위가 같으면 그 자리들의 값을 똑같이 나눈다.
    tied = combine_predictions([_table({A: 2.0, B: 1.0}), _table({A: 3.0, B: 4.0})])
    assert dict(tied.on(DAYS[0])) == {A: 2.5, B: 2.5}
    # 모두 나쁘게 보면 가장 나은 종목도 0보다 작아 사지 않는다.
    bad = combine_predictions([_table({A: -0.1, B: -0.2}), _table({A: -0.3, B: -0.4})])
    assert max(bad.on(DAYS[0]).values()) == pytest.approx(-0.2)
    # 같은 예측끼리 합치면 그대로다.
    assert combine_predictions([one, one]) == one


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
