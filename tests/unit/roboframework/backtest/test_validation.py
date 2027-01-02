"""워크포워드 실행: 순서, 이어서 잰 비교 기간, 미래 자료의 차단, 채점, 설정 검사.

@doc: knowledge/semantic/design/Backtest.md#10-테스트
"""

import functools
from collections.abc import Callable, Mapping, Sequence
from dataclasses import replace
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path

import pytest

from roboframework.backtest import (
    DailyMarketData,
    DailyQuote,
    PastMarketData,
    PredictionTable,
    WalkForwardResult,
    daily_returns,
    run_predictions,
    run_walk_forward,
    train_final_model,
)
from roboframework.features import (
    Column,
    FeatureDay,
    Parameters,
    PartChoice,
    TrainingExamples,
    register_part,
)
from roboframework.market import Instrument
from roboframework.models import (
    Architecture,
    FittedModel,
    compute_experiment_features,
    load_experiment_model,
    measure_slope,
)

# 홀드아웃 56일과 간격 35일을 떼면 189일이 열린다. 학습과 검증은 예측 기간만 띄우므로
# 30일짜리 검증 구간 다섯이 나온다.
DAYS = 280
OPEN = 189
HORIZON = 5

# 학습 정답과 예측한 날을 프로세스가 끝날 때까지 기억한다.
_memory: dict[tuple[float, ...], float] = {}
_events: list[str] = []


class _Remembering(FittedModel):
    """본 적이 있는 줄이면 기억한 정답을, 아니면 통계량을 그대로 내는 모델."""

    def __init__(self, *, cheats: bool) -> None:
        self._cheats = cheats

    def predict(self, day: FeatureDay) -> Sequence[float]:
        _events.append("predict")
        if not self._cheats:
            return [row[0] for row in day.stock_rows]
        return [_memory.get(_key(row), row[0]) for row in day.stock_rows]

    def to_files(self) -> Mapping[str, bytes]:
        return {"model.txt": b"1" if self._cheats else b"0"}


class _RememberingArchitecture(Architecture):
    """학습 자료의 정답을 모두 기억하는 구조."""

    def __init__(self, name: str, *, cheats: bool) -> None:
        self.name = name
        self._cheats = cheats

    def check_columns(self, columns: Sequence[Column], params: Parameters) -> None:
        pass

    def fit(self, examples: TrainingExamples, params: Parameters, seed: int) -> FittedModel:
        _events.append("fit")
        for day in examples.days:
            _memory.update(zip(map(_key, day.features.stock_rows), day.targets, strict=True))
        return _Remembering(cheats=self._cheats)

    def load(self, files: Mapping[str, bytes]) -> FittedModel:
        _events.append("load")
        return _Remembering(cheats=files["model.txt"] == b"1")


def _key(row: Sequence[float]) -> tuple[float, ...]:
    return tuple(round(value, 9) for value in row)


register_part(_RememberingArchitecture("backtest_test_remembering", cheats=True))
register_part(_RememberingArchitecture("backtest_test_forgetting", cheats=False))


@pytest.fixture
def run(experiment: Callable, settings: Callable) -> Callable[..., WalkForwardResult]:
    """작은 실험과 설정으로 워크포워드를 실행하는 함수.

    @doc: knowledge/semantic/design/Backtest.md#63-run_walk_forward
    """

    def call(source: object, **changes: object) -> WalkForwardResult:
        return run_walk_forward(
            data=source,
            # 마지막 날이 든 분기의 다음 분기라 모든 날이 쓸 수 있는 기간이다.
            as_of=source.days[-1] + timedelta(days=100),
            experiment=experiment(**changes),
            settings=settings(),
        )

    return call


def test_result_is_stitched_over_the_folds(
    market_data: Callable, random_walk: Callable, run: Callable
) -> None:
    """한 번 이어서 실행한 결과를 구간으로 나누고, 홀드아웃은 요청하지 않는다.

    @doc: knowledge/semantic/design/Backtest.md#63-run_walk_forward
    """
    source = market_data(random_walk(12, DAYS), index=[1000 + day for day in range(DAYS)])
    result = run(source)

    assert len(result.folds) == 5
    assert result.split.gap_days == 35
    assert max(source.requested) == result.split.open_end < result.split.holdout_start
    position = source.days.index
    first = position(result.folds[0].fold.validation_start)
    last = position(result.split.open_end)
    # 첫 검증일에 물려받을 고르는 날 하루를 앞에 더 예측한다.
    choice = first - 1 - (first - 1) % HORIZON
    assert [position(day) for day in result.predictions.days] == [
        choice,
        *range(first, last + 1),
    ]

    for period, start, count in (
        (result.whole, first, 150),
        (result.comparison, last - 39, 40),
    ):
        records = period.backtest.records
        assert [position(record.day) for record in records] == list(range(start, start + count))
        traded = {position(day) for day in period.backtest.trades}
        allowed = {start} | {day for day in range(start, last + 1) if (day - 1) % HORIZON == 0}
        assert traded
        assert traded <= allowed
        assert period.choice_count == len({(day - 1) // HORIZON for day in allowed})

    growth = index_growth = 1.0
    for number, item in enumerate(result.folds, start=1):
        assert item.model_version == f"0.0.{number}"
        assert item.training_day_count == len(item.training.correlation.daily) <= 30 - HORIZON
        growth *= 1 + item.total_return
        index_growth *= 1 + item.index_return
        # 정답이 다음 구간에 걸친 날도 채점하고, 열린 구간을 넘는 날만 뺀다.
        scored = 30 - HORIZON if number == 5 else 30
        assert len(item.validation.correlation.daily) == scored
        assert item.validation.universe.day_count == scored
        assert item.training.universe.ratio == pytest.approx(1)
        assert item.training.universe.bias == pytest.approx(0, abs=1e-12)
        # 고르는 날은 5일마다이고, 예상이 0보다 큰 종목을 셋까지 고른다.
        for score, choices in ((item.training, 5), (item.validation, 6)):
            assert 0 < score.selection.pair_count <= 3 * choices
            assert score.selection.gap == pytest.approx(
                score.selection.predicted_return - score.selection.actual_return
            )
            assert score.selection.predicted_return > 0
    whole = result.whole.backtest
    assert growth == pytest.approx(float(whole.records[-1].equity / whole.initial_equity))
    assert index_growth == pytest.approx((1000 + last) / (1000 + first - 1))


def test_memory_of_the_future_is_useless(
    market_data: Callable, random_walk: Callable, run: Callable
) -> None:
    """본 정답을 모두 기억하는 모델이 기억하지 않는 모델과 같은 결과를 낸다.

    @doc: knowledge/semantic/design/Models.md#115-미래-자료를-막는-방법
    """
    source = market_data(random_walk(12, DAYS))
    _memory.clear()
    _events.clear()
    cheating = run(source, architecture=PartChoice("backtest_test_remembering", {}))
    order = list(_events)
    remembered = dict(_memory)
    honest = run(source, architecture=PartChoice("backtest_test_forgetting", {}))

    assert len(cheating.folds) == 5
    assert cheating.predictions == honest.predictions
    assert cheating.comparison == honest.comparison
    # 학습, 새로 읽기, 하루에 한 번씩의 예측을 마친 뒤에 다음 구간을 학습한다.
    assert order[:161] == [
        *["fit", "load", *["predict"] * 31],
        *["fit", "load", *["predict"] * 30] * 4,
    ]
    assert "fit" not in order[161:]
    # 모두 학습한 뒤에 예측했다면 앞 구간의 정답을 알았을 것이다. 그래서 이 검사에 뜻이 있다.
    fold = cheating.folds[0].fold
    rows = compute_experiment_features(
        cheating.experiment,
        source.days,
        PastMarketData(source, source.days[-1]).daily_series(),
        [fold.validation_start],
        rates=dict.fromkeys(source.days, source.risk_free_rate(source.days[0])),
    )[fold.validation_start]
    names = [column.name for column in cheating.experiment.columns]
    assert all(_key([row[name] for name in names]) in remembered for row in rows.values())


@pytest.mark.parametrize("tranche_count", [1, 4])
def test_answers_end_before_the_first_prediction(
    market_data: Callable,
    random_walk: Callable,
    experiment: Callable,
    settings: Callable,
    tranche_count: int,
) -> None:
    """학습의 마지막 정답이, 첫날에 물려받을 종목을 고른 날보다 앞에서 끝난다.

    @doc: knowledge/semantic/design/Backtest.md#62-워크포워드
    """
    prices, other = random_walk(12, DAYS), random_walk(12, DAYS, seed=2)
    source = market_data(prices)

    def call(data: object) -> WalkForwardResult:
        return run_walk_forward(
            data=data,
            as_of=source.days[-1] + timedelta(days=100),
            experiment=experiment(),
            settings=settings(tranche_count=tranche_count),
        )

    result = call(source)
    position = source.days.index
    for item in result.folds:
        assert position(item.fold.validation_start) - position(item.fold.training_end) == 6
    first = result.folds[0].fold
    learned = position(first.training_end)
    early = [day for day in result.predictions.days if day < first.validation_start]
    # 5일은 적어도 네 몫으로 나누면 다섯 몫이다.
    assert len(early) == {1: 1, 4: 5}[tranche_count]
    assert learned < position(early[0])
    # 학습 끝 뒤의 시세를 모두 바꿔도 첫 모델이 같다. 학습 끝의 시세는 정답에 쓰인다.
    for stop, is_same in ((learned + 1, True), (learned, False)):
        changed = {i: series[:stop] + other[i][stop:] for i, series in prices.items()}
        after = call(market_data(changed)).folds[0]
        assert (after.training == result.folds[0].training) is is_same
    # 홀드아웃 앞의 간격과 열린 구간의 끝은 그대로다.
    assert position(result.split.holdout_start) - position(result.split.open_end) == 36
    assert position(result.split.open_end) == OPEN - 1


def test_later_prices_do_not_change_earlier_predictions(
    market_data: Callable, random_walk: Callable, run: Callable
) -> None:
    """정한 날 뒤의 시세와 금리를 모두 바꿔도 그날까지의 예측이 같다.

    @doc: knowledge/semantic/design/Models.md#115-미래-자료를-막는-방법
    """
    prices, other = random_walk(12, DAYS), random_walk(12, DAYS, seed=2)
    before = run(market_data(prices))
    days = list(before.predictions.days)
    for stop_day in (before.folds[0].fold.validation_end, days[70]):
        stop = market_data(prices).days.index(stop_day) + 1
        changed = {i: series[:stop] + other[i][stop:] for i, series in prices.items()}
        rates = ["3.5"] * stop + ["9"] * (DAYS - stop)
        after = run(market_data(changed, rates=rates))
        same = [day for day in days if before.predictions.on(day) == after.predictions.on(day)]
        assert same == [day for day in days if day <= stop_day]


def test_validation_length_does_not_change_the_comparison(
    market_data: Callable, random_walk: Callable, run: Callable
) -> None:
    """검증 길이만 다르고 예측이 같으면 비교 기간의 성과가 같다.

    @doc: knowledge/semantic/design/Models.md#1111-필요한-변경과-만드는-순서
    """
    source = market_data(random_walk(12, DAYS))
    architecture = PartChoice("backtest_test_forgetting", {})
    long = run(source, architecture=architecture)
    short = run(source, architecture=architecture, validation_days=20)

    assert len(short.folds) > len(long.folds)
    assert short.comparison == long.comparison
    returns = daily_returns(
        long.comparison.backtest.records, initial_equity=long.comparison.backtest.initial_equity
    )
    assert len(returns) == 40


def test_rate_above_every_forecast_means_cash(
    market_data: Callable, random_walk: Callable, run: Callable
) -> None:
    """금리가 어떤 주식의 예상보다도 높으면 사지 않고, 성과는 0이며, 예측 오차는 그대로다.

    @doc: knowledge/semantic/design/Backtest.md#66-예측의-채점
    """
    prices = random_walk(12, DAYS)
    normal = run(market_data(prices))
    high = run(market_data(prices, rates=["99999"] * DAYS))

    assert high.comparison.backtest.trades == {}
    assert high.comparison.adjusted_sharpe == 0
    for one, other in zip(normal.folds, high.folds, strict=True):
        assert other.validation.universe.bias == pytest.approx(one.validation.universe.bias)
        assert other.validation.universe.ratio == pytest.approx(one.validation.universe.ratio)


def test_untradable_target_is_only_scored_by_rank(
    market_data: Callable, random_walk: Callable, run: Callable
) -> None:
    """종목군 평균과의 차이를 예측하는 실험은 백테스트하지 않는다.

    @doc: knowledge/semantic/design/Backtest.md#63-run_walk_forward
    """
    result = run(
        market_data(random_walk(12, DAYS)),
        target=PartChoice("forward_excess_return", {"horizon_days": HORIZON}),
        architecture=PartChoice("rank_linear", {}),
    )
    assert (result.comparison, result.whole) == (None, None)
    for item in result.folds:
        assert item.validation.correlation.mean is not None
        assert (item.validation.universe, item.total_return, item.index_return) == (None,) * 3


@pytest.mark.parametrize(("horizon", "tranches"), [(1, 1), (5, 5)])
def test_returns_from_the_next_open(
    market_data: Callable,
    random_walk: Callable,
    experiment: Callable,
    settings: Callable,
    horizon: int,
    tranches: int,
) -> None:
    """다음 날 시가에서 재면 정답에 하루가 더 들고, 들고 있는 날은 그대로다.

    @doc: knowledge/semantic/design/Backtest.md#62-워크포워드
    """
    prices = random_walk(12, DAYS)
    other = random_walk(12, DAYS, seed=2)
    source = market_data(prices)
    target = PartChoice("forward_open_return", {"horizon_days": horizon})
    short = experiment(target=target)
    assert (short.horizon_days, short.answer_days) == (horizon, horizon + 1)

    def call(data: object, **changes: object) -> WalkForwardResult:
        return run_walk_forward(
            data=_WideBars(data),
            as_of=source.days[-1] + timedelta(days=100),
            experiment=short,
            settings=settings(**({"tranche_count": 4, "gap_days": 40} | changes)),
        )

    result = call(source)
    position = source.days.index
    open_end = position(result.split.open_end)
    first = result.folds[0].fold
    learned = position(first.training_end)
    for item in result.folds:
        between = position(item.fold.validation_start) - position(item.fold.training_end)
        assert between == short.answer_days + 1
    early = [day for day in result.predictions.days if day < first.validation_start]
    assert len(early) == tranches
    assert learned < position(early[0])
    # 날마다 고르고, 정답이 열린 구간 안에서 나오는 날까지만 채점한다.
    assert result.comparison.choice_count == 40 + tranches - 1
    assert position(max(result.returns)) == open_end - short.answer_days
    day = max(result.returns)
    for item, value in result.returns[day].items():
        opens = [
            _WideBars(source).quotes(source.days[position(day) + after])[item].bar.open
            for after in (1, 1 + horizon)
        ]
        assert value == pytest.approx(float(opens[1] / opens[0] - 1))
    # 학습 끝 뒤의 시세를 모두 바꿔도 첫 모델이 같다. 학습 끝의 시가는 정답에 쓰인다.
    for stop, is_same in ((learned + 1, True), (learned, False)):
        changed = {i: series[:stop] + other[i][stop:] for i, series in prices.items()}
        after = call(market_data(changed)).folds[0]
        assert (after.training == result.folds[0].training) is is_same
    # 통계량 창과 정답 H + 1일이 간격에 들어가야 한다.
    needed = short.window + horizon + 1
    with pytest.raises(ValueError, match=f"need {needed} days"):
        call(source, gap_days=needed - 1)


def test_saved_predictions_give_the_same_result(
    market_data: Callable, random_walk: Callable, run: Callable, settings: Callable
) -> None:
    """예측 표만으로 실행해도 워크포워드와 같고, 열린 구간을 벗어나거나 모자란 표는 거부한다.

    @doc: knowledge/semantic/design/Backtest.md#63-run_walk_forward
    """
    source = market_data(random_walk(12, DAYS))
    result = run(source)
    source.requested.clear()

    def call(days: Mapping, start: date, **changes: object) -> object:
        return run_predictions(
            data=source,
            as_of=source.days[-1] + timedelta(days=100),
            predictions=PredictionTable(
                prediction_name=result.predictions.prediction_name, days=days
            ),
            horizon_days=HORIZON,
            start=start,
            settings=settings(**changes),
        )

    days = result.predictions.days
    start = result.folds[0].fold.validation_start
    again = call(days, start)
    assert (again.split, again.comparison, again.whole) == (
        result.split,
        result.comparison,
        result.whole,
    )
    assert max(source.requested) == result.split.open_end
    beyond = source.days[source.days.index(result.split.open_end) + 1]
    last = days[result.split.open_end]
    with pytest.raises(ValueError, match="must end on"):
        call({**days, beyond: last}, start)
    with pytest.raises(ValueError, match="must end on"):
        call({}, start)
    with pytest.raises(ValueError, match="no prediction was made"):
        call({day: row for day, row in days.items() if day >= start}, start)
    with pytest.raises(ValueError, match="comparison period"):
        call(days, start, comparison_days=151)
    assert again.comparison.fills is None and again.whole.fills is None


def test_several_fill_seeds_give_the_mean_and_spread(
    market_data: Callable, random_walk: Callable, run: Callable, settings: Callable
) -> None:
    """체결 씨앗마다 돌려 시장 영향을 뺀 Sharpe의 평균을 순위 값으로 내고, 나머지는 첫 씨앗의 실행이다.

    @doc: knowledge/semantic/design/Backtest.md#63-run_walk_forward
    """
    source = market_data(random_walk(12, DAYS))
    result = run(source)

    def call(**changes: object) -> object:
        return run_predictions(
            data=source,
            as_of=source.days[-1] + timedelta(days=100),
            predictions=result.predictions,
            horizon_days=HORIZON,
            start=result.folds[0].fold.validation_start,
            settings=settings(**changes),
        )

    found = call(fill_model="triangular", fill_seeds=3)
    for period in (found.comparison, found.whole):
        spread = period.fills
        assert spread.kind == "triangular" and spread.seeds == (0, 1, 2)
        sharpes = spread.values["adjusted_sharpe"]
        assert len(set(sharpes.values)) == 3 and sharpes.spread > 0
        assert period.adjusted_sharpe == sharpes.mean
        assert spread.values["total_return"].values[0] == period.costs.total_return
    # 같은 설정이면 같고, 시가로 체결한 것과는 다르다.
    assert call(fill_model="triangular", fill_seeds=3).comparison == found.comparison
    assert found.comparison.backtest.records != result.comparison.backtest.records


def test_first_training_day_may_come_before_the_first_choice(
    market_data: Callable, random_walk: Callable, experiment: Callable, settings: Callable
) -> None:
    """첫 구간이 시세의 첫 며칠에서 시작해, 아직 고른 적이 없는 몫이 있어도 돈다.

    @doc: knowledge/semantic/design/Backtest.md#55-modelstrategy
    """
    source = market_data(random_walk(12, DAYS))
    result = run_walk_forward(
        data=source,
        as_of=source.days[-1] + timedelta(days=100),
        experiment=experiment(training_days=34),
        settings=settings(tranche_count=5),
    )
    assert source.days.index(result.folds[0].fold.training_start) == 0


class _WideBars(DailyMarketData):
    """밤사이에도 움직이고 거래량이 날마다 다른 시세. stop번째 날부터 고가와 저가가 달라진다."""

    def __init__(self, source: DailyMarketData, *, stop: int = 10**6) -> None:
        self._source = source
        self._stop = stop
        # 되풀이해 읽는 날의 시세를 한 번만 만든다.
        self.quotes = functools.cache(self.quotes)  # type: ignore[method-assign]

    def trading_days(self) -> Sequence[date]:
        return self._source.trading_days()

    def index_close(self, day: date) -> Decimal:
        return self._source.index_close(day)

    def risk_free_rate(self, day: date) -> Decimal:
        return self._source.risk_free_rate(day)

    def quotes(self, day: date) -> Mapping[Instrument, DailyQuote]:
        position = self._source.days.index(day)
        seed = position + (1000 if position >= self._stop else 0)
        result = {}
        for item, quote in self._source.quotes(day).items():
            number = int(item.symbol)
            up = Decimal((number * 7 + seed * 13) % 29 + 1) / 1000
            down = Decimal((number * 11 + seed * 5) % 23 + 1) / 1000
            if quote.bar is None:
                result[item] = quote
                continue
            opening = quote.bar.open * (1 + Decimal((number * 5 + position * 3) % 19 - 9) / 1000)
            bar = replace(
                quote.bar,
                open=opening,
                high=max(opening, quote.bar.high) * (1 + up),
                low=min(opening, quote.bar.low) * (1 - down),
                volume=Decimal(1000 + (number * 17 + position * 31) % 97),
            )
            result[item] = replace(quote, bar=bar)
        return result


_TRUE_RANGE = "(max(high,delay(close,1)) - min(low,delay(close,1)))"
# 통계량 설계 9.2절의 열 개.
_FORMULAS = (
    "-ts_max(returns, 20)",
    "-mean(open/delay(close,1)-1, 20)",
    "-(delay(close,20)/delay(close,40)-1)",
    "close/ts_max(high,120)",
    "log(mean(volume,5)/mean(volume,60))",
    "ts_rank(volume/mean(volume,20),20) * ts_rank(-(close/delay(close,7)-1),8)",
    "-correlation(close, volume, 10)",
    "-mean((close-low)/(high-low), 5)",
    f"-(mean({_TRUE_RANGE},5)/mean({_TRUE_RANGE},60))",
    "(close-delay(close,60)) / sum(abs(delta(close,1)),60)",
)


def test_formulas_with_full_bars_run_to_the_end(
    market_data: Callable, random_walk: Callable, experiment: Callable, settings: Callable
) -> None:
    """시가·고가·저가를 쓰는 식 열 개로 끝까지 돌고, 그날 뒤의 고가·저가는 예측을 바꾸지 않는다.

    @doc: knowledge/semantic/design/Backtest.md#43-pastmarketdata
    """
    # 홀드아웃 136일과 간격 125일을 떼면 419일이 열린다. 식의 창 120일 뒤에도 배울 날이 남는다.
    prices = random_walk(8, 680)
    for number, series in enumerate(prices.values()):
        series[200 + number] = None
    formulas = experiment(
        training_days=220,
        features=tuple(PartChoice("formula", {"text": text}) for text in _FORMULAS),
    )
    assert formulas.uses_full_bars

    def call(stop: int = 10**6) -> tuple[WalkForwardResult, object]:
        source = market_data(prices)
        result = run_walk_forward(
            data=_WideBars(source, stop=stop),
            as_of=source.days[-1] + timedelta(days=100),
            experiment=formulas,
            settings=settings(gap_days=125),
        )
        return result, source

    result, source = call()
    assert len(result.folds) == 6
    assert len(formulas.columns) == 10
    assert all(item.training_day_count > 0 for item in result.folds)
    assert all(result.predictions.days.values())
    assert result.comparison.backtest.trades
    days = list(result.predictions.days)
    changed, _ = call(stop=source.days.index(days[40]) + 1)
    same = [day for day in days if result.predictions.on(day) == changed.predictions.on(day)]
    assert same == days[:41]


def test_experiment_without_full_bars_ignores_them(
    market_data: Callable, random_walk: Callable, run: Callable, monkeypatch: pytest.MonkeyPatch
) -> None:
    """고가와 저가가 달라도 결과가 같고, 세 값을 달라고 하지 않는다.

    @doc: knowledge/semantic/design/Backtest.md#43-pastmarketdata
    """
    asked = []
    original = PastMarketData.daily_series

    def spy(self: PastMarketData, *arguments: object, **options: object) -> object:
        asked.append(options.get("full_bars", False))
        return original(self, *arguments, **options)

    monkeypatch.setattr(PastMarketData, "daily_series", spy)
    source = market_data(random_walk(12, DAYS))
    results = []
    for stop in (0, DAYS):
        wide = _WideBars(source, stop=stop)
        wide.days = source.days
        results.append(run(wide))
    assert results[0] == results[1]
    assert set(asked) == {False}


def test_calibrated_experiment_keeps_its_sizes(
    market_data: Callable, random_walk: Callable, run: Callable
) -> None:
    """맞춘 값과 검증 구간의 기울기가 남고, 구간 뒤의 시세와 금리는 그 값을 바꾸지 않는다.

    @doc: knowledge/semantic/design/Backtest.md#63-run_walk_forward
    """
    prices, other = random_walk(12, DAYS), random_walk(12, DAYS, seed=2)
    options = {"training_days": 90, "calibration": "evidence"}
    source = market_data(prices)
    result = run(source, **options)
    assert len(result.folds) == 3
    scaled = 0
    for item in result.folds:
        days = [
            day
            for day in result.returns
            if item.fold.validation_start <= day <= item.fold.validation_end
        ]
        slope = measure_slope(
            {day: result.predictions.on(day) for day in days},
            {day: result.returns[day] for day in days},
        )
        stock = item.calibration.stock
        if max(stock.low_scale, stock.high_scale) > 0:
            assert item.calibration_slope == slope
            scaled += 1
        else:
            # 순서를 지키려고 뺀 차이만 남아 그대로 재면 뜻 없이 큰 수가 나온다.
            assert abs(slope) > 1000
            assert item.calibration_slope is None
    assert 0 < scaled < len(result.folds)

    stop = source.days.index(result.folds[0].fold.training_end) + 1
    changed = {i: series[:stop] + other[i][stop:] for i, series in prices.items()}
    after = run(market_data(changed, rates=["3.5"] * stop + ["9"] * (DAYS - stop)), **options)
    assert after.folds[0].calibration == result.folds[0].calibration
    assert after.folds[1].calibration != result.folds[1].calibration
    # 학습한 날의 금리는 시장의 몫에 들어간다.
    high = run(market_data(prices, rates=["9"] * DAYS), **options)
    average = result.folds[0].calibration.market.average
    assert high.folds[0].calibration.market.average == pytest.approx(
        average - 0.055 * 7 / 365, abs=1e-9
    )
    plain = run(source)
    assert [(item.calibration, item.calibration_slope) for item in plain.folds] == [
        (None, None)
    ] * len(plain.folds)


def test_final_model_uses_the_end_of_the_open_period(
    market_data: Callable,
    random_walk: Callable,
    experiment: Callable,
    settings: Callable,
    tmp_path: Path,
) -> None:
    """마지막 학습 길이로 학습한 모델을 저장하고, 있는 폴더는 덮지 않는다.

    @doc: knowledge/semantic/design/Backtest.md#63-run_walk_forward
    """
    source = market_data(random_walk(12, DAYS))
    arguments = {
        "data": source,
        "as_of": source.days[-1] + timedelta(days=100),
        "experiment": experiment(),
        "settings": settings(),
        "folder": tmp_path / "model",
        "version": "1.2.0",
    }
    train_final_model(**arguments)
    model = load_experiment_model(tmp_path / "model")
    assert model.experiment == experiment()
    assert model.manifest.version == "1.2.0"
    period = model.manifest.training_period
    assert period.start.date() == source.days[OPEN - 30]
    assert period.end.date() - timedelta(days=1) == source.days[OPEN - 1] == max(source.requested)
    with pytest.raises(FileExistsError):
        train_final_model(**arguments)


def test_wrong_settings_fail_before_reading_prices(
    market_data: Callable, random_walk: Callable, experiment: Callable, settings: Callable
) -> None:
    """간격보다 긴 창, 비교 기간을 못 덮는 구간, 짧은 시세는 시세를 읽기 전에 거부한다.

    @doc: knowledge/semantic/design/Backtest.md#63-run_walk_forward
    """
    source = market_data(random_walk(1, DAYS))
    arguments = {
        "data": source,
        "as_of": source.days[-1] + timedelta(days=100),
        "experiment": experiment(),
        "settings": settings(),
    }
    for change, message in (
        ({"settings": settings(gap_days=34)}, "gap"),
        ({"settings": settings(comparison_days=151)}, "comparison"),
        ({"experiment": experiment(training_days=DAYS)}, "too short"),
    ):
        with pytest.raises(ValueError, match=message):
            run_walk_forward(**(arguments | change))
    for name in ("experiment", "settings"):
        with pytest.raises(TypeError):
            run_walk_forward(**(arguments | {name: None}))
    assert source.requested == []
