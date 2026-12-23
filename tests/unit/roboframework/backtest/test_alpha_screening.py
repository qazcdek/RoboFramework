"""알파 검사의 기간과 입력: 비교 기간 앞에 A일을 띄움, 잠긴 기간과 비교 기간을 읽지 않음, 잘못된 알파,
비교용 알파.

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
from roboframework.features import PairForm, PartChoice
from roboframework.models import ReferenceAlpha

MOMENTUM = PartChoice("momentum", {"days": 9, "skip_days": 1})
FIVE = PartChoice("forward_return", {"horizon_days": 5})
INDEXED = PartChoice("volatility_x_return", {"market_days": 20, "days": 5, "index": "NOWHERE"})
INDEXED_COLUMN = "volatility_nowhere_20d_x_return_5d"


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


def test_references_are_measured_without_changing_the_candidates(
    market_data: Callable, random_walk: Callable, settings: Callable
) -> None:
    """비교용 알파의 열은 따로 계산해 상관만 재고, 후보의 결과를 바꾸지 않으며, 계산할 수 없으면
    그렇게 낸다.

    @doc: knowledge/semantic/design/Backtest.md#614-알파-검사의-기간과-입력
    """
    source = market_data(random_walk(30, 400))
    as_of = source.days[-1] + timedelta(days=100)
    short = PartChoice("momentum", {"days": 4, "skip_days": 1})
    # 창이 시세보다 길어 값이 없다.
    long = PartChoice("momentum", {"days": 390, "skip_days": 1})

    def screen(**options: object) -> object:
        return run_screening(
            data=source,
            as_of=as_of,
            alphas=[MOMENTUM],
            target=FIVE,
            settings=settings(),
            fake_alphas=3,
            fake_answers=3,
            **options,
        )

    plain = screen()
    run = screen(
        references=[
            ReferenceAlpha(name="return_9d_skip_1d", columns=("return_9d_skip_1d",)),
            ReferenceAlpha(name="return_4d_skip_1d", columns=("return_4d_skip_1d",)),
            ReferenceAlpha(
                name="pair",
                columns=("return_4d_skip_1d", "volatility_60d"),
                form=PairForm.TARGET_DISTANCE,
            ),
            ReferenceAlpha(name="return_390d_skip_1d", columns=("return_390d_skip_1d",)),
            ReferenceAlpha(name="indexed", columns=(INDEXED_COLUMN,)),
        ],
        reference_features=[MOMENTUM, short, long, INDEXED],
    )
    assert run.period == plain.period
    assert run.screening.candidates == plain.screening.candidates
    assert run.screening.comparisons == plain.screening.comparisons
    found = {item.name: item for item in run.screening.references}
    # 같은 알파는 값이 같다.
    assert found["return_9d_skip_1d"].correlations["return_9d_skip_1d"] == pytest.approx(1.0)
    assert found["return_4d_skip_1d"].is_computed
    assert found["pair"].is_computed
    assert not found["return_390d_skip_1d"].is_computed
    # 저장소에 없는 지수를 쓰는 열은 비우고 그 오류를 남긴다. 창이 길어 값이 없는 것은 오류가 아니다.
    assert not found["indexed"].is_computed
    assert set(run.reference_errors) == {INDEXED_COLUMN}
    assert run.reference_errors[INDEXED_COLUMN].startswith("MissingIndexError")
    assert plain.reference_errors == {}
    with pytest.raises(TypeError):
        screen(references=["return_4d_skip_1d"])
    with pytest.raises(TypeError):
        screen(reference_features=["momentum"])
