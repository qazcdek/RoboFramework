"""알파 검사의 기간과 입력: 비교 기간 앞에 A일을 띄움, 잠긴 기간과 비교 기간을 읽지 않음, 잘못된 알파.

@doc: knowledge/semantic/design/Backtest.md#10-테스트
"""

from collections.abc import Callable
from datetime import date, timedelta

import pytest

from roboframework.backtest import (
    PastMarketData,
    alpha_columns,
    find_screening_period,
    run_screening,
    split_holdout,
)
from roboframework.features import PartChoice

MOMENTUM = PartChoice("momentum", {"days": 9, "skip_days": 1})
FIVE = PartChoice("forward_return", {"horizon_days": 5})


def test_period_ends_answer_days_before_the_comparison(settings: Callable) -> None:
    """마지막 날의 정답이 비교 기간 첫날 전에 끝나고, 첫날은 통계량 창이 차는 날이다.

    @doc: knowledge/semantic/design/Backtest.md#614-알파-검사의-기간과-입력
    """
    days = [date(2026, 1, 1) + timedelta(days=offset) for offset in range(400)]
    as_of = date(2028, 1, 1)
    used = settings()
    period = find_screening_period(days, as_of=as_of, answer_days=5, window=127, settings=used)
    split = split_holdout(days, as_of=as_of, gap_days=used.gap_days)
    position = days.index
    assert period.split == split
    assert position(period.comparison_start) == position(split.open_end) - used.comparison_days + 1
    assert position(period.data_end) == position(period.comparison_start) - 1
    assert position(period.last_day) + 5 == position(period.data_end)
    assert period.first_day == days[126]
    with pytest.raises(ValueError, match="fewer than"):
        find_screening_period(days, as_of=as_of, answer_days=30, window=127, settings=used)


def test_screening_reads_neither_the_comparison_nor_the_holdout(
    market_data: Callable, random_walk: Callable, settings: Callable
) -> None:
    """검사는 비교 기간 첫날의 전 거래일까지만 시세를 읽고, 그 뒤를 바꿔도 결과가 같다.

    @doc: knowledge/semantic/design/Backtest.md#614-알파-검사의-기간과-입력
    """
    prices = random_walk(30, 400)
    source = market_data(prices)
    as_of = source.days[-1] + timedelta(days=100)

    def screen(data: object) -> object:
        return run_screening(
            data=data,
            as_of=as_of,
            alphas=[MOMENTUM],
            target=FIVE,
            settings=settings(),
            fake_alphas=3,
            fake_answers=3,
        )

    run = screen(source)
    period = run.period
    assert max(source.requested) == period.data_end
    assert run.screening.first_day >= period.first_day
    assert run.screening.last_day <= period.last_day
    assert run.alphas == ("return_9d_skip_1d",)
    assert run.volatility == "volatility_60d"
    names = [item.name for item in run.screening.candidates]
    assert names[0] == "return_9d_skip_1d"
    assert any(name.startswith("pair_prediction_gap_") for name in names)

    later = source.days.index(period.data_end) + 1
    changed = {item: series[:later] + [(1, 1)] * (400 - later) for item, series in prices.items()}
    assert screen(market_data(changed)).screening == run.screening
    # 잠금은 PastMarketData가 지킨다.
    assert PastMarketData(source, period.data_end).last_day < period.comparison_start


def test_wrong_alphas_are_rejected() -> None:
    """종목마다의 숫자가 아닌 통계량이나 겹친 알파는 거부한다.

    @doc: knowledge/semantic/design/Backtest.md#614-알파-검사의-기간과-입력
    """
    assert alpha_columns([MOMENTUM]) == ("return_9d_skip_1d",)
    with pytest.raises(ValueError, match="at least one"):
        alpha_columns([])
    with pytest.raises(ValueError, match="repeat"):
        alpha_columns([MOMENTUM, MOMENTUM])
    with pytest.raises(ValueError, match="one number per stock"):
        alpha_columns([PartChoice("universe_return", {"days": 20})])
    with pytest.raises(TypeError):
        alpha_columns(["momentum"])
