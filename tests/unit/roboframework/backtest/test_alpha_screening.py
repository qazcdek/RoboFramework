"""알파 검사의 기간과 입력: 비교 기간 앞에 A일을 띄움, 잠긴 기간과 비교 기간을 읽지 않음, 잘못된 알파,
비교용 알파, 시세 밖의 입력을 읽는 알파.

@doc: knowledge/semantic/design/Backtest.md#10-테스트
"""

from collections.abc import Callable
from datetime import date, timedelta
from decimal import Decimal

import pytest

from roboframework.backtest import (
    PastMarketData,
    alpha_columns,
    find_screening_period,
    required_external_inputs,
    run_screening,
    split_holdout,
)
from roboframework.backtest.external import ExternalSource
from roboframework.features import PairForm, PartChoice, PartKind
from roboframework.models import ReferenceAlpha
from roboframework.storage.flows import FlowDataset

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


class _FlowSource(ExternalSource):
    """종목과 기준일마다 정해진 값을 주는 시세 밖의 자료의 원천. 읽은 자료를 적는다."""

    def __init__(self) -> None:
        self.read_datasets: list[FlowDataset] = []

    def daily_since(self, dataset: FlowDataset) -> date | None:
        return None

    def read(self, dataset: FlowDataset, column: str, points: object) -> dict:
        self.read_datasets.append(dataset)
        return {
            point: Decimal((int(point[0]) * 7919 + point[1].toordinal() * 104729) % 2001 - 1000)
            for point in points
        }


def test_alphas_of_external_inputs_are_read_only_when_used(
    market_data: Callable, random_walk: Callable, settings: Callable
) -> None:
    """시세 밖의 입력을 읽는 알파는 원천에서 그 열을 받아 검사하고, 그런 알파가 없으면 원천을 읽지 않는다.
    비교용 알파만 그 입력을 읽으면 따로 읽고, 원천이 없으면 그 비교용 알파만 계산할 수 없는 것으로 남는다.

    @doc: knowledge/semantic/design/Backtest.md#614-알파-검사의-기간과-입력
    """
    prices = random_walk(30, 400)
    flow = PartChoice("formula", {"text": "sum(foreign_net,5)/sum(delay(volume,1),5)"})
    column = alpha_columns([flow.normalized(PartKind.FEATURE)])[0]
    assert required_external_inputs([MOMENTUM, flow]) == ("foreign_net",)
    assert required_external_inputs([MOMENTUM]) == ()

    class Sourced(market_data):  # type: ignore[misc, valid-type]
        source: ExternalSource | None = None

        def external_source(self) -> ExternalSource | None:
            return self.source

    def screen(source: ExternalSource | None, alphas: list, **options: object) -> object:
        data = Sourced(prices)
        data.source = source
        return run_screening(
            data=data,
            as_of=data.days[-1] + timedelta(days=100),
            alphas=alphas,
            target=FIVE,
            settings=settings(),
            make_pairs=False,
            fake_alphas=3,
            fake_answers=3,
            **options,
        )

    source = _FlowSource()
    run = screen(source, [flow])
    assert run.alphas == (column,)
    assert source.read_datasets == [FlowDataset.INVESTOR]
    assert run.screening.candidates[0].name == column
    # 원천이 없는데 그 입력을 읽는 알파를 검사하면 거부한다.
    with pytest.raises(ValueError, match="no source of the external inputs"):
        screen(None, [flow])

    # 그 입력을 읽지 않는 검사는 원천을 읽지 않고, 원천이 있든 없든 결과가 같다.
    unused = _FlowSource()
    plain = screen(None, [MOMENTUM])
    assert screen(unused, [MOMENTUM]).screening == plain.screening
    assert unused.read_datasets == []

    # 비교용 알파만 그 입력을 읽는다: 후보의 결과는 그대로이고 겹침을 잰다.
    reference = [ReferenceAlpha(name=column, columns=(column,))]
    compared = screen(_FlowSource(), [MOMENTUM], references=reference, reference_features=[flow])
    assert compared.screening.candidates == plain.screening.candidates
    assert compared.screening.references[0].is_computed
    assert compared.reference_errors == {}
    missing = screen(None, [MOMENTUM], references=reference, reference_features=[flow])
    assert missing.screening.candidates == plain.screening.candidates
    assert not missing.screening.references[0].is_computed
    assert missing.reference_errors[column].startswith("ValueError")
