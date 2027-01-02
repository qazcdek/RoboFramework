"""1층의 견줄 대상: 규칙 넷과 늘 같은 순위의 값, 같은 입력이면 같은 표, 앞날을 보지 않음, 가짜 앞쪽 날.

@doc: knowledge/semantic/design/Backtest.md#616-1층의-견줄-대상
"""

import random
from collections.abc import Callable
from datetime import date, datetime, time, timedelta

import pytest

from roboframework.backtest import PastMarketData, run_predictions
from roboframework.backtest.base_universe import (
    BASE_FEATURES,
    BASE_UNIVERSE,
    find_base_universes,
)
from roboframework.backtest.baselines import (
    BASELINE_NAMES,
    baseline_tables,
    run_baselines,
)
from roboframework.backtest.validation import make_schedule
from roboframework.features import (
    PartKind,
    compute_selected_features,
    find_part,
    risk_premium_name,
)
from roboframework.market import AssetClass, Instrument, Market

HORIZON = 5


def _columns() -> list[str]:
    return [find_part(PartKind.FEATURE, choice.name).column(choice.params) for choice in BASE_FEATURES]


def _rows(source: object, days: list[date]) -> dict:
    past = PastMarketData(source, days[-1])
    trading_days = past.trading_days()
    return compute_selected_features(
        trading_days,
        past.daily_series(),
        days,
        universe=BASE_UNIVERSE,
        features=BASE_FEATURES,
        horizon_days=1,
    )


def test_rules_rank_by_the_base_features(market_data: Callable, random_walk: Callable) -> None:
    """규칙 넷은 기본 종목군의 통계량의 순위(1부터, 되돌림과 낮은 변동성은 낮은 것이 큰 순위)이고, 종목군이 같다.

    @doc: knowledge/semantic/design/Backtest.md#616-1층의-견줄-대상
    """
    source = market_data(random_walk(12, 260))
    days = list(source.days[150:200])
    tables = baseline_tables(source, days, horizon_days=HORIZON)
    assert list(tables) == list(BASELINE_NAMES)
    assert {table.prediction_name for table in tables.values()} == {risk_premium_name(HORIZON)}
    momentum, recent, value, volatility = _columns()
    rows = _rows(source, days)
    universes = find_base_universes(PastMarketData(source, days[-1]), days)
    for day in days:
        row = rows[day]
        assert set(tables["baseline:momentum"].days[day]) == set(universes[day]) == set(row)
        for name, column, sign in (
            ("baseline:momentum", momentum, 1),
            ("baseline:reversal", recent, -1),
            ("baseline:low_volatility", volatility, -1),
            ("baseline:trading_value", value, 1),
        ):
            scores = {item: sign * values[column] for item, values in row.items()}
            ordered = sorted(scores, key=lambda item: (scores[item], item.symbol))
            assert tables[name].days[day] == {item: float(rank) for rank, item in enumerate(ordered, start=1)}


def test_constant_rank_keeps_the_first_ranking(market_data: Callable, random_walk: Callable) -> None:
    """늘 같은 순위는 처음 종목군이 생긴 날의 거래대금 순위를 끝까지 쓰고, 상장된 종목은 남긴다(폐지로만 준다).

    @doc: knowledge/semantic/design/Backtest.md#616-1층의-견줄-대상
    """
    prices = random_walk(12, 400)
    young = next(iter(prices))
    prices[young][:180] = [None] * 180
    source = market_data(prices)
    # 앞의 날은 이력이 모자라 종목군이 빈다.
    days = list(source.days[60:400])
    table = baseline_tables(source, days, horizon_days=HORIZON)["baseline:constant_rank"]
    value = _columns()[2]
    rows = _rows(source, days)
    first = next(day for day in days if rows[day])
    assert first > days[0] and table.days[days[0]] == {}
    fixed = {item: values[value] for item, values in rows[first].items()}
    assert young not in fixed
    for day in days[days.index(first) :]:
        ordered = sorted(fixed, key=lambda item: (fixed[item], item.symbol))
        assert table.days[day] == {item: float(rank) for rank, item in enumerate(ordered, start=1)}
    assert young in rows[days[-1]] and young not in table.days[days[-1]]


def test_same_input_gives_the_same_tables_and_no_future_is_read(market_data: Callable, random_walk: Callable) -> None:
    """같은 시세와 같은 날이면 늘 같은 표이고, 마지막 날 뒤의 시세를 바꿔도 그날까지의 표가 같다.

    @doc: knowledge/semantic/design/Backtest.md#616-1층의-견줄-대상
    """
    prices = random_walk(10, 260)
    source = market_data(prices)
    days = list(source.days[140:220])
    first = baseline_tables(source, days, horizon_days=HORIZON)
    assert max(source.requested) == days[-1]
    assert baseline_tables(source, days, horizon_days=HORIZON) == first
    # 뒤의 시세를 크게 바꾼 시세에서도 앞 절반의 표는 같다.
    changed = {item: series[:180] + [(9_000_000, 9_000_000)] * 80 for item, series in prices.items()}
    half = [day for day in days if day <= source.days[179]]
    again = baseline_tables(market_data(changed), half, horizon_days=HORIZON)
    for name in BASELINE_NAMES:
        assert dict(again[name].days) == {day: first[name].days[day] for day in half}


def test_fake_days_before_2020_work_like_any_other_period(market_data: Callable, random_walk: Callable) -> None:
    """확인 구간(2016~2019)에도 똑같이 쓴다. 성적은 가짜 시세로만 시험한다.

    @doc: knowledge/semantic/design/Backtest.md#616-1층의-견줄-대상
    """
    source = market_data(random_walk(10, 300))
    source.days = tuple(date(2016, 1, 4) + timedelta(days=offset) for offset in range(300))
    days = [day for day in source.days[150:] if day.year == 2016]
    tables = baseline_tables(source, days, horizon_days=HORIZON)
    assert all(tables["baseline:momentum"].days[day] for day in days)
    assert max(source.requested) == days[-1]


def test_run_baselines_runs_the_open_period_only(
    market_data: Callable, random_walk: Callable, settings: Callable
) -> None:
    """고르기 구간에서 다섯 표를 run_predictions로 돌리고, 열린 구간 밖은 읽지 않는다.

    @doc: knowledge/semantic/design/Backtest.md#616-1층의-견줄-대상
    """
    source = market_data(random_walk(12, 300))
    as_of = source.days[-1] + timedelta(days=100)
    start = source.days[150]
    runs = run_baselines(data=source, as_of=as_of, start=start, horizon_days=HORIZON, settings=settings())
    assert list(runs) == list(BASELINE_NAMES)
    open_end = runs["baseline:momentum"].split.open_end
    assert max(source.requested) == open_end
    open_days = PastMarketData(source, open_end).trading_days()
    position = open_days.index(start)
    days = make_schedule(HORIZON, settings()).choice_days(open_days[:position]) + list(open_days[position:])
    tables = baseline_tables(source, days, horizon_days=HORIZON)
    again = run_predictions(
        data=source,
        as_of=as_of,
        predictions=tables["baseline:reversal"],
        horizon_days=HORIZON,
        start=start,
        settings=settings(),
    )
    assert again == runs["baseline:reversal"]
    assert runs["baseline:reversal"] != runs["baseline:momentum"]


@pytest.mark.parametrize(
    ("pick", "error"),
    [
        (lambda days: [], ValueError),
        (lambda days: [days[5], days[4]], ValueError),
        (lambda days: [days[4], datetime.combine(days[5], time())], TypeError),
        (lambda days: [days[4], days[-1] + timedelta(days=1)], ValueError),
    ],
)
def test_wrong_days_are_rejected(market_data: Callable, random_walk: Callable, pick: Callable, error: type) -> None:
    """빈 날, 늘지 않는 날, 날짜가 아닌 값, 거래일이 아닌 날은 거부한다.

    @doc: knowledge/semantic/design/Backtest.md#616-1층의-견줄-대상
    """
    source = market_data(random_walk(4, 40))
    with pytest.raises(error):
        baseline_tables(source, pick(list(source.days)), horizon_days=HORIZON)


@pytest.mark.parametrize("drift", [0.004, -0.004, 0.0])
def test_every_baseline_holds_stocks_in_rising_falling_and_flat_markets(
    market_data: Callable, settings: Callable, drift: float
) -> None:
    """값이 모두 양수라 매매 정책이 늘 상위 holding_count종목을 산다. 오르는, 내리는, 옆으로 가는 시장 모두.

    @doc: knowledge/semantic/design/Backtest.md#616-1층의-견줄-대상
    """
    prices = {}
    for number in range(12):
        instrument = Instrument(market=Market.KR, symbol=f"{number:06d}", asset_class=AssetClass.STOCK)
        generator = random.Random(number)
        close, series = 100_000, []
        for _ in range(300):
            opening = close
            close = max(1000, round(close * (1 + drift + generator.gauss(0, 0.01))))
            series.append((opening, close))
        prices[instrument] = series
    source = market_data(prices)
    runs = run_baselines(
        data=source, as_of=source.days[-1] + timedelta(days=100), start=source.days[150], horizon_days=HORIZON,
        settings=settings(),
    )  # fmt: skip
    for name, run in runs.items():
        records = run.whole.backtest.records
        holding = [record for record in records if record.weights]
        assert len(holding) >= len(records) - HORIZON, name
        tables = baseline_tables(source, [source.days[200]], horizon_days=HORIZON)
        assert all(value > 0 for value in tables[name].days[source.days[200]].values()), name
