"""3층 운용 층의 상태: 명세와 맡긴 비중, 하이퍼파라미터, 시장 상태, 놀람을 숫자 묶음으로 바꾼다.

표준 라이브러리만 쓴다. 포트폴리오의 이름과 자리는 묶음에 들지 않는다.

@doc: knowledge/semantic/design/Portfolio.md#1111-숫자-묶음과-정책의-코드
"""

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from .allocation_layer import AllocationInputs, PortfolioInput
from .hyperparameters import (
    BAND_LOWER,
    BAND_UPPER,
    EXIT_RANK_MULTIPLE,
    REBALANCE,
    SPEED,
    UNCALIBRATED,
    ChoiceHyperparameter,
    Hyperparameter,
    RangeHyperparameter,
)

# 공용 어휘(2.5). 묶음의 자리는 이 순서로 정한다.
VOCABULARY: tuple[Hyperparameter, ...] = (
    REBALANCE,
    BAND_UPPER,
    BAND_LOWER,
    UNCALIBRATED,
    EXIT_RANK_MULTIPLE,
    SPEED,
)
_YEAR = 252
_LOCK_DAYS = 20
_EQUITY_UNIT = 1e8
# 상태 판(11.11). 판마다 overall의 길이가 다르다. 1은 운용 시도 3의 정책이 읽는 판이다.
STATE_VERSIONS = (1, 2)
_OVERALL_SIZES = {1: 10, 2: 16}
_WINDOWS = (("after_choice", "recent_60"), ("after_choice", "all"), ("before_choice", "all"))

type _Value = float | None


def _number(value: object) -> _Value:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    number = float(value)
    return number if math.isfinite(number) else None


def _scaled(value: object, factor: float) -> _Value:
    number = _number(value)
    return None if number is None else number * factor


def _log_count(value: object) -> _Value:
    number = _number(value)
    return None if number is None or number < 0 else math.log1p(number)


def _get(document: object, *keys: str) -> object:
    for key in keys:
        if not isinstance(document, Mapping):
            return None
        document = document.get(key)
    return document


def shaved_mean(mean: object, error: object, trials: object) -> float | None:
    """고르기 전의 평균에서 운으로 설명되는 만큼을 뺀다(11.5의 학습 자료 1).

    평균이 0 이하이면 그대로, 양수이면 max(0, 평균 − 오차 × √(2 ln 시도 수)). 시도 수가 1 이하이거나
    오차를 모르면 깎지 않는다. 평균을 모르면 None.

    @doc: knowledge/semantic/design/Portfolio.md#1111-숫자-묶음과-정책의-코드
    """
    value = _number(mean)
    if value is None or value <= 0:
        return value
    spread, count = _number(error), _number(trials)
    if spread is None or count is None or count <= 1:
        return value
    return max(0.0, value - spread * math.sqrt(2 * math.log(count)))


def _window(report: Mapping[str, Any] | None, period: str, window: str) -> list[_Value]:
    stats = _get(report, period, window)
    net, adjusted = _get(stats, "net_return"), _get(stats, "market_adjusted")
    if period == "before_choice":
        trials = _get(report, "trial_count")
        net_kept = shaved_mean(_get(net, "mean"), _get(net, "error"), trials)
        adjusted_kept = shaved_mean(_get(adjusted, "mean"), _get(adjusted, "error"), trials)
    else:
        net_kept, adjusted_kept = _number(_get(net, "kept_mean")), _number(_get(adjusted, "kept_mean"))
    turnover = _number(_get(stats, "annual_turnover"))
    return [
        None if net_kept is None else net_kept * _YEAR,
        _scaled(_get(net, "error"), _YEAR),
        None if adjusted_kept is None else adjusted_kept * _YEAR,
        _scaled(_get(stats, "volatility"), math.sqrt(_YEAR)),
        _number(_get(stats, "annual_cost")),
        None if turnover is None or turnover < 0 else math.log1p(turnover),
        _number(_get(stats, "max_drawdown")),
        _number(_get(stats, "rank_correlation", "mean")),
        _number(_get(stats, "rank_correlation", "error")),
        _log_count(_get(stats, "day_count")),
    ]


def _shared_correlation(
    item: PortfolioInput, others: Sequence[PortfolioInput]
) -> _Value:
    """다른 포트폴리오와의 상관을 그 맡긴 비중으로 평균한다. 모르면 None."""
    known = {}
    for entry in _get(item.report, "correlations") or ():
        portfolio, value = _get(entry, "portfolio"), _number(_get(entry, "value"))
        if isinstance(portfolio, str) and value is not None:
            known[portfolio] = value
    total = weighted = 0.0
    for other in others:
        portfolio = _get(other.report, "portfolio")
        if isinstance(portfolio, str) and portfolio in known and other.weight > 0:
            weight = float(other.weight)
            total += weight
            weighted += weight * known[portfolio]
    return weighted / total if total > 0 else None


def _hyperparameter_numbers(item: PortfolioInput) -> list[float]:
    declared = {entry.name: entry for entry in item.hyperparameters}
    numbers: list[float] = []
    for word in VOCABULARY:
        entry = declared.get(word.name)
        known = entry is not None and type(entry) is type(word)
        numbers.append(0.0 if known else 1.0)
        value = item.settings.get(word.name) if known else None
        if isinstance(word, ChoiceHyperparameter):
            numbers.extend(1.0 if value == option else 0.0 for option in word.options)
        else:
            if known and isinstance(entry, RangeHyperparameter) and value is not None:
                numbers.append((float(value) - entry.low) / (entry.high - entry.low))
            else:
                numbers.append(0.0)
    return numbers


def _pairs(values: Sequence[_Value]) -> list[float]:
    """값마다 숫자 둘: 값(없으면 0)과 없음 표시."""
    numbers: list[float] = []
    for value in values:
        numbers.extend((0.0, 1.0) if value is None else (value, 0.0))
    return numbers


def portfolio_numbers(item: PortfolioInput, others: Sequence[PortfolioInput] = ()) -> tuple[float, ...]:
    """포트폴리오 하나의 숫자 묶음. others는 같은 결정의 다른 포트폴리오들이다(상관에만 씀).

    @doc: knowledge/semantic/design/Portfolio.md#1111-숫자-묶음과-정책의-코드
    """
    report = item.report
    values: list[_Value] = []
    for period, window in _WINDOWS:
        values.extend(_window(report, period, window))
    outlook = _get(report, "outlook")
    values.extend(
        [
            _scaled(_get(outlook, "premium_per_day"), _YEAR),
            _scaled(_get(outlook, "error_per_day"), _YEAR),
            _number(_get(outlook, "kept_periods")),
        ]
    )
    surprise = item.surprise
    values.extend([None, None] if surprise is None else [surprise[0] * _YEAR, surprise[1] * _YEAR])
    is_new = _get(report, "is_new")
    values.extend(
        [
            float(is_new) if isinstance(is_new, bool) else None,
            _log_count(_get(report, "trial_count")),
            _number(_get(report, "holdings", "stock_share")),
            _log_count(_get(report, "holdings", "count")),
            _number(_get(report, "holdings", "largest_weight")),
            float(item.weight),
            _shared_correlation(item, others),
            item.settings_locked_days / _LOCK_DAYS,
        ]
    )
    return tuple(_pairs(values) + _hyperparameter_numbers(item))


def _require_version(version: object) -> int:
    if isinstance(version, bool) or not isinstance(version, int):
        raise TypeError(f"version must be int, got {type(version).__name__}")
    if version not in STATE_VERSIONS:
        raise ValueError(f"version must be one of {list(STATE_VERSIONS)}, got {version}")
    return version


def overall_numbers(inputs: AllocationInputs, *, version: int = 1) -> tuple[float, ...]:
    """모두에 하나인 숫자 묶음. 판 1: 시장 상태 셋, 무위험, 현금, 포트폴리오 수, 왕복 비용.

    판 2는 그 뒤에 계좌 금액의 로그(1억 원이 0), 실제로 든 현금 비중, 못 산 비중을 값과 없음 표시로 더한다.

    @doc: knowledge/semantic/design/Portfolio.md#1111-숫자-묶음과-정책의-코드
    """
    _require_version(version)
    market = inputs.market
    numbers = _pairs([market.index_volatility, market.trend, market.average_correlation]) + [
        inputs.risk_free * _YEAR,
        float(inputs.cash),
        math.log(len(inputs.portfolios)),
        inputs.costs.round_trip,
    ]
    if version >= 2:
        equity = inputs.equity
        numbers += _pairs(
            [
                None if equity is None else math.log(float(equity) / _EQUITY_UNIT),
                None if inputs.held_cash is None else float(inputs.held_cash),
                None if inputs.unbought is None else float(inputs.unbought),
            ]
        )
    return tuple(numbers)


def overall_size(version: int = 1) -> int:
    """상태 판의 overall 길이.

    @doc: knowledge/semantic/design/Portfolio.md#1111-숫자-묶음과-정책의-코드
    """
    return _OVERALL_SIZES[_require_version(version)]


@dataclass(frozen=True, slots=True, kw_only=True)
class AllocationState:
    """정책이 읽는 숫자 묶음. portfolios의 순서는 묶음의 숫자로 정하고, names가 그 이름이다.

    @doc: knowledge/semantic/design/Portfolio.md#1111-숫자-묶음과-정책의-코드
    """

    names: tuple[str, ...]
    portfolios: tuple[tuple[float, ...], ...]
    overall: tuple[float, ...]


def allocation_state(inputs: AllocationInputs, *, version: int = 1) -> AllocationState:
    """입력을 숫자 묶음으로 바꾼다. 이름과 넘긴 자리를 바꿔도 같은 묶음이 같은 자리에 온다.

    @doc: knowledge/semantic/design/Portfolio.md#1111-숫자-묶음과-정책의-코드
    """
    if not isinstance(inputs, AllocationInputs):
        raise TypeError(f"inputs must be AllocationInputs, got {type(inputs).__name__}")
    _require_version(version)
    items = list(inputs.portfolios.items())
    rows = []
    for number, (name, item) in enumerate(items):
        others = [other for index, (_, other) in enumerate(items) if index != number]
        rows.append((portfolio_numbers(item, others), name))
    # 같은 묶음은 같은 결과를 받으므로 그 사이의 순서는 상관없다. 이름으로 마저 정해 늘 같게 한다.
    rows.sort()
    return AllocationState(
        names=tuple(name for _, name in rows),
        portfolios=tuple(numbers for numbers, _ in rows),
        overall=overall_numbers(inputs, version=version),
    )


# 묶음의 길이. 명세가 없는 포트폴리오로 재면 모든 자리가 든다.
PORTFOLIO_SIZE = len(portfolio_numbers(PortfolioInput(report=None, weight=Decimal(0), settings={})))
OVERALL_SIZE = _OVERALL_SIZES[1]
