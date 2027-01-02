"""통계량끼리의 순위 상관: 시세만으로 계산하는 종목 통계량을 기본 종목군에서 짝마다 잰다.

@doc: knowledge/semantic/design/Backtest.md#618-통계량끼리의-순위-상관
"""

import statistics
from bisect import bisect_left
from collections.abc import Collection, Mapping, Sequence
from datetime import date
from typing import cast

from roboframework.features import (
    Feature,
    PartChoice,
    PartKind,
    StockFeature,
    ToolColumn,
    ToolColumnError,
    compute_selected_features,
    find_part,
)
from roboframework.market import Instrument

from .alpha_screening import required_external_inputs, required_indexes
from .base_universe import BASE_UNIVERSE, FEATURE_WINDOW
from .gate_measure import _spearman
from .market_data import PastMarketData
from .predictions import require_tool_columns

# 이만큼 떨어진 거래일마다 잰다. 이웃한 날의 순위는 거의 같아 날마다 재지 않는다.
# @doc: knowledge/semantic/design/Backtest.md#618-통계량끼리의-순위-상관
CORRELATION_STEP = 5
_MIN_STOCKS = 3


def correlatable_features(features: Sequence[PartChoice]) -> dict[str, PartChoice]:
    """열 이름마다의 통계량. 종목마다 숫자 하나인 것만 남긴다(시장 공통, 흐름, 맞추는 통계량은 뺀다).

    @doc: knowledge/semantic/design/Backtest.md#618-통계량끼리의-순위-상관
    """
    found = {}
    for choice in features:
        part = cast(Feature, find_part(PartKind.FEATURE, choice.name))
        if isinstance(part, StockFeature):
            found[part.column(choice.params)] = choice
    return dict(sorted(found.items()))


def measure_feature_correlations(
    data: PastMarketData,
    features: Sequence[PartChoice],
    *,
    start: date,
    end: date,
    known: Collection[tuple[str, str]] = (),
    tool_columns: Mapping[str, ToolColumn] | None = None,
) -> dict[tuple[str, str], float]:
    """start부터 end까지 CORRELATION_STEP거래일마다의 순위 상관의 평균. 짝의 이름은 열 이름의 순서다.

    known에 든 짝은 다시 재지 않는다. 계산할 수 없는 통계량(자료 없음)이나 잴 날이 없는 짝은 뺀다.
    에이전트의 코드가 계산한 열은 다르다. 재야 할 짝의 열이 tool_columns에 없거나 날이나 종목이 모자라면 ToolColumnError.

    @doc: knowledge/semantic/design/Backtest.md#618-통계량끼리의-순위-상관
    """
    visible = PastMarketData(data, end)
    trading_days = visible.trading_days()
    days = [day for day in trading_days if start <= day][::CORRELATION_STEP]
    choices = correlatable_features(features)
    names = list(choices)
    skipped = set(known)
    wanted = [
        (first, second) for i, first in enumerate(names) for second in names[i + 1 :] if (first, second) not in skipped
    ]
    needed = {name for pair in wanted for name in pair}
    if not days or not needed:
        return {}
    require_tool_columns([choices[name] for name in needed], tool_columns)
    # 재는 첫날의 창까지만 읽는다. 시세 밖의 자료를 읽지 않는 통계량은 시세를 한 번만 읽는다.
    plain = [name for name in needed if not required_external_inputs([choices[name]])]
    groups = [sorted(plain)] if plain else []
    groups += [[name] for name in sorted(needed - set(plain))]
    values: dict[str, Mapping[date, Mapping[Instrument, float]]] = {}
    for group in groups:
        values |= _columns(visible, {name: choices[name] for name in group}, days, tool_columns)
    measured = {}
    for first, second in wanted:
        if first not in values or second not in values:
            continue
        found = []
        for day in days:
            one, other = values[first].get(day, {}), values[second].get(day, {})
            common = [item for item in one if item in other]
            if len(common) < _MIN_STOCKS:
                continue
            value = _spearman([one[item] for item in common], [other[item] for item in common])
            if value is not None:
                found.append(value)
        if found:
            measured[first, second] = statistics.fmean(found)
    return measured


def _columns(
    data: PastMarketData,
    choices: Mapping[str, PartChoice],
    days: Sequence[date],
    tool_columns: Mapping[str, ToolColumn] | None,
) -> dict[str, dict[date, dict[Instrument, float]]]:
    """통계량마다의 날마다의 값. 하나씩 계산해, 다른 통계량이 비어도 종목이 빠지지 않게 한다."""
    trading_days = data.trading_days()
    windows = [
        find_part(PartKind.FEATURE, choice.name).window(choice.params)  # type: ignore[attr-defined]
        for choice in choices.values()
    ]
    needed = len(trading_days) - bisect_left(trading_days, days[0]) + max(*windows, FEATURE_WINDOW) - 1
    length = min(needed, len(trading_days))
    try:
        series = data.daily_series(
            length, full_bars=True, external=required_external_inputs(list(choices.values()))
        )
    except (ValueError, OSError):
        # 시세 밖의 자료가 없다.
        return {}
    found = {}
    for name, choice in choices.items():
        try:
            names = required_indexes([choice])
            rows = compute_selected_features(
                trading_days[-length:],
                series,
                days,
                universe=BASE_UNIVERSE,
                features=[choice],
                horizon_days=1,
                indexes=data.index_closes(names, length) if names else None,
                tool_columns=tool_columns,
            )
        except ToolColumnError:
            raise
        except (ValueError, OSError):
            # 지수의 종가가 없다.
            continue
        found[name] = {
            day: {item: float(cast(float, row[name])) for item, row in items.items()} for day, items in rows.items()
        }
    return found
