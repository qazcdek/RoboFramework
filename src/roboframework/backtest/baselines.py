"""1층 후보를 견주는 대상: 늘 같은 순위와 간단한 규칙 넷을 예측 표로 만든다.

@doc: knowledge/semantic/design/Backtest.md#616-1층의-견줄-대상
"""

import math
from bisect import bisect_left
from collections.abc import Sequence
from datetime import date
from itertools import pairwise

from roboframework.features import (
    FEATURE_WINDOW,
    PartKind,
    compute_selected_features,
    find_part,
    risk_premium_name,
)
from roboframework.market import Instrument

from .base_universe import BASE_FEATURES, BASE_UNIVERSE
from .market_data import DailyMarketData, PastMarketData, require_day
from .predictions import PredictionTable
from .research import ResearchSettings
from .splits import split_holdout
from .validation import PredictionRun, make_schedule, run_predictions

# 다섯 대상의 이름. 결과와 장부에 이 이름으로 적는다. 표의 prediction_name은 정책이 읽는 예측 대상 이름이다.
# @doc: knowledge/semantic/design/Backtest.md#616-1층의-견줄-대상
BASELINE_NAMES = (
    "baseline:constant_rank",
    "baseline:momentum",
    "baseline:reversal",
    "baseline:low_volatility",
    "baseline:trading_value",
)


def _column(choice_index: int) -> str:
    choice = BASE_FEATURES[choice_index]
    return find_part(PartKind.FEATURE, choice.name).column(choice.params)


# BASE_FEATURES의 차례: 6개월 모멘텀, 1개월 수익률, 거래대금, 변동성. 규칙마다 (열, 부호).
_MOMENTUM, _RECENT, _VALUE, _VOLATILITY = (_column(index) for index in range(4))
_RULES = {
    "baseline:momentum": (_MOMENTUM, 1.0),
    "baseline:reversal": (_RECENT, -1.0),
    "baseline:low_volatility": (_VOLATILITY, -1.0),
    "baseline:trading_value": (_VALUE, 1.0),
}


def baseline_tables(
    data: DailyMarketData, days: Sequence[date], *, horizon_days: int
) -> dict[str, PredictionTable]:
    """이른 날부터인 days마다 기본 종목군으로 다섯 표를 만든다. 마지막 날 뒤의 시세는 읽지 않는다.

    @doc: knowledge/semantic/design/Backtest.md#616-1층의-견줄-대상
    """
    if not isinstance(data, DailyMarketData):
        raise TypeError(f"data must be DailyMarketData, got {type(data).__name__}")
    prediction_name = risk_premium_name(horizon_days)
    days = list(days)
    if not days:
        raise ValueError("days must not be empty")
    for day in days:
        require_day(day, "days")
    if any(later <= earlier for earlier, later in pairwise(days)):
        raise ValueError("days must be strictly increasing")
    past = PastMarketData(data, days[-1])
    trading_days = past.trading_days()
    missing = sorted(set(days) - set(trading_days))
    if missing:
        raise ValueError(f"days must be trading days, got {missing[0]}")
    length = len(trading_days) - bisect_left(trading_days, days[0]) + FEATURE_WINDOW - 1
    length = min(length, len(trading_days))
    rows = compute_selected_features(
        trading_days[-length:],
        past.daily_series(length),
        days,
        universe=BASE_UNIVERSE,
        features=BASE_FEATURES,
        horizon_days=1,
    )
    tables = {name: {} for name in BASELINE_NAMES}
    fixed: dict[Instrument, float] | None = None
    for day in days:
        row = rows[day]
        for name, (column, sign) in _RULES.items():
            tables[name][day] = _ranks({item: sign * _number(values[column]) for item, values in row.items()})
        # 늘 같은 순위: 종목군이 처음 비지 않은 날의 거래대금 순위를 끝까지 쓴다. 상장된 종목은 남기므로
        # 폐지로만 준다.
        if fixed is None and row:
            fixed = {item: _number(values[_VALUE]) for item, values in row.items()}
        if fixed is None:
            tables["baseline:constant_rank"][day] = {}
        else:
            listed = past.quotes(day)
            tables["baseline:constant_rank"][day] = _ranks({item: value for item, value in fixed.items() if item in listed})
    return {name: PredictionTable(prediction_name=prediction_name, days=tables[name]) for name in BASELINE_NAMES}


def run_baselines(
    *, data: DailyMarketData, as_of: date, start: date, horizon_days: int, settings: ResearchSettings
) -> dict[str, PredictionRun]:
    """고르기 구간: start부터 열린 구간의 끝까지의 다섯 표를 run_predictions로 돌린다.

    @doc: knowledge/semantic/design/Backtest.md#616-1층의-견줄-대상
    """
    split = split_holdout(data.trading_days(), as_of=as_of, gap_days=settings.gap_days)
    open_data = PastMarketData(data, split.open_end)
    trading_days = open_data.trading_days()
    # 워크포워드의 첫 구간처럼, start에 물려받을 몫마다의 고르는 날을 앞에 더한다.
    first = bisect_left(trading_days, require_day(start, "start"))
    schedule = make_schedule(horizon_days, settings)
    days = schedule.choice_days(trading_days[:first]) + list(trading_days[first:])
    tables = baseline_tables(open_data, days, horizon_days=horizon_days)
    return {
        name: run_predictions(
            data=data,
            as_of=as_of,
            predictions=table,
            horizon_days=horizon_days,
            start=start,
            settings=settings,
        )
        for name, table in tables.items()
    }


def _ranks(scores: dict[Instrument, float]) -> dict[Instrument, float]:
    """점수가 작은 것부터 1, 2, …를 준다. 매매 정책은 값이 0보다 큰 종목만 사므로 모두 양수로 둔다.

    점수가 같으면 종목 코드 순서다.
    """
    ordered = sorted(scores, key=lambda item: (scores[item], item.symbol))
    return {item: float(position) for position, item in enumerate(ordered, start=1)}


def _number(value: object) -> float:
    if not isinstance(value, int | float) or isinstance(value, bool) or not math.isfinite(value):
        raise ValueError(f"baseline feature must be a finite number, got {value!r}")
    return float(value)
