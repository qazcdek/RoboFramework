"""포트폴리오의 날마다의 줄과, 줄에서 다시 계산하는 명세.

@doc: knowledge/semantic/design/Backtest.md#613-포트폴리오의-날마다의-줄과-명세
"""

import hashlib
import json
import math
import statistics
from collections.abc import Mapping, Sequence
from datetime import date
from decimal import Decimal

from roboframework.market import Instrument
from roboframework.models import Hyperparameter, PortfolioStrategy, RangeHyperparameter

from .market_data import PastMarketData
from .runner import BacktestResult

REPORT_FORMAT = "roboframework.portfolio_report"
REPORT_FORMAT_VERSION = 1
# 고른 뒤의 날이 이보다 적으면 새 포트폴리오다.
NEW_DAYS = 60
# 상관을 재는 최근 날 수.
CORRELATION_DAYS = 60
_WINDOWS = (("all", None), ("recent_252", 252), ("recent_60", 60))
# 오차를 묶음으로 잴 때 묶음의 가장 짧은 길이(거래일).
_MIN_BLOCK_DAYS = 5
_TINY = 1e-12

type Line = Mapping[str, object]


def make_daily_lines(
    backtest: BacktestResult,
    *,
    data: PastMarketData,
    settings: Mapping[str, str | float],
    model_days: Mapping[date, date] | None = None,
) -> tuple[dict[str, object], ...]:
    """백테스트의 날마다 줄 하나: 수익률, 비용, 매매 금액, 보유, 옮기는 중인 종목, 설정, 모델.

    `model_days`는 예측한 날마다 그 예측을 낸 모델의 학습 마지막 날이다. 줄에는 바로 전
    거래일의 것을 적는다. 그날까지의 결정에 쓴 모델 가운데 가장 늦게 학습을 마친 것이다.

    @doc: knowledge/semantic/design/Backtest.md#613-포트폴리오의-날마다의-줄과-명세
    """
    if not isinstance(backtest, BacktestResult):
        raise TypeError(f"backtest must be BacktestResult, got {type(backtest).__name__}")
    trading_days = list(data.trading_days())
    rates = data.risk_free_rates()
    chosen = {name: value for name, value in settings.items()}
    lines = []
    previous_equity = backtest.initial_equity
    for record in backtest.records:
        position = trading_days.index(record.day)
        before = trading_days[position - 1] if position else None
        daily_return = float(record.equity / previous_equity - 1)
        risk_free = daily_risk_free(rates[record.day])
        cost = backtest.costs.get(record.day, Decimal(0))
        lines.append(
            {
                "day": record.day.isoformat(),
                "equity": _amount(record.equity),
                "cash_share": float(record.cash / record.equity),
                "return": daily_return,
                "risk_free": risk_free,
                "net_return": daily_return - risk_free,
                "cost": _amount(cost),
                "cost_share": float(cost / previous_equity),
                "buy_amount": _amount(record.buy_amount),
                "sell_amount": _amount(record.sell_amount),
                "turnover": float((record.buy_amount + record.sell_amount) / 2 / previous_equity),
                "holdings": {
                    _key(item): float(weight) for item, weight in sorted(
                        record.weights.items(), key=lambda pair: _key(pair[0])
                    )
                },
                "moving": [
                    {_key(item): mark.value for item, mark in sorted(
                        marks.get(record.day, {}).items(), key=lambda pair: _key(pair[0])
                    )}
                    for marks in backtest.moving
                ],
                "settings": dict(chosen),
                "training_end": None
                if model_days is None or before not in model_days
                else model_days[before].isoformat(),
            }
        )
        previous_equity = record.equity
    return tuple(lines)


def daily_risk_free(rate: Decimal) -> float:
    """연이율(%)을 거래일 하루의 수익률로 바꾼다. 한 주 5거래일을 7일로 본다.

    @doc: knowledge/semantic/design/Backtest.md#613-포트폴리오의-날마다의-줄과-명세
    """
    return float(rate) / 100 * 7 / 5 / 365


def make_recipe(
    strategy: PortfolioStrategy,
    *,
    experiment: str,
    horizon_days: int,
    is_calibrated: bool,
    parameters: Mapping[str, object],
) -> dict[str, object]:
    """포트폴리오를 만드는 법. 하이퍼파라미터의 값은 들지 않는다.

    @doc: knowledge/semantic/design/Backtest.md#613-포트폴리오의-날마다의-줄과-명세
    """
    return {
        "strategy": strategy.manifest.name,
        "experiment": experiment,
        "horizon_days": horizon_days,
        "uses_forecast": strategy.uses_forecast,
        "is_calibrated": is_calibrated,
        "parameters": dict(parameters),
        "hyperparameters": [describe_hyperparameter(item) for item in strategy.hyperparameters],
    }


def describe_hyperparameter(item: Hyperparameter) -> dict[str, object]:
    """하이퍼파라미터를 전략 코드 없이 읽을 수 있는 JSON 값으로 적는다.

    @doc: knowledge/semantic/design/Backtest.md#613-포트폴리오의-날마다의-줄과-명세
    """
    if isinstance(item, RangeHyperparameter):
        return {
            "name": item.name,
            "kind": "range",
            "low": item.low,
            "high": item.high,
            "default": item.default,
        }
    return {
        "name": item.name,
        "kind": "choice",
        "options": list(item.options),
        "default": item.default,
    }


def portfolio_id(recipe: Mapping[str, object]) -> str:
    """만드는 법의 SHA-256.

    @doc: knowledge/semantic/design/Backtest.md#613-포트폴리오의-날마다의-줄과-명세
    """
    text = json.dumps(recipe, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def make_report(
    lines: Sequence[Line],
    *,
    recipe: Mapping[str, object],
    benchmark: Mapping[date, float],
    annualization: int,
    trial_count: int,
    chosen_on: date | None = None,
    premium: Mapping[str, float] | None = None,
    correlations: Sequence[Mapping[str, object]] = (),
) -> dict[str, object]:
    """줄들에서 마지막 날의 명세를 계산한다. 같은 줄이면 늘 같은 명세다.

    `premium`은 마지막 날의 종목마다의 예측(무위험 수익률을 넘는 몫)이고, 예측을 쓰지 않으면
    None이다.

    @doc: knowledge/semantic/design/Backtest.md#613-포트폴리오의-날마다의-줄과-명세
    """
    if not lines:
        raise ValueError("lines must not be empty")
    horizon_days = int(recipe["horizon_days"])
    before = [line for line in lines if chosen_on is None or _day(line) <= chosen_on]
    after = [line for line in lines if chosen_on is not None and _day(line) > chosen_on]
    last = lines[-1]
    held = last["holdings"]
    return {
        "format": REPORT_FORMAT,
        "format_version": REPORT_FORMAT_VERSION,
        "portfolio": portfolio_id(recipe),
        "as_of": last["day"],
        "recipe": dict(recipe),
        "settings": dict(last["settings"]),
        "chosen_on": None if chosen_on is None else chosen_on.isoformat(),
        "trial_count": trial_count,
        "is_new": len(after) < NEW_DAYS,
        "holdings": {
            "stock_share": 1 - float(last["cash_share"]),
            "count": len(held),
            "largest_weight": max(held.values(), default=0.0),
        },
        "outlook": None if premium is None else _outlook(held, premium, horizon_days),
        "after_choice": _periods(after, benchmark, horizon_days, annualization),
        "before_choice": _periods(before, benchmark, horizon_days, annualization),
        "correlations": [dict(item) for item in correlations],
    }


def recent_correlation(
    first: Sequence[Line], second: Sequence[Line], days: int = CORRELATION_DAYS
) -> tuple[float | None, int]:
    """두 포트폴리오의 최근 `days`일 수익률의 상관과, 견준 날 수. 잴 수 없으면 None.

    @doc: knowledge/semantic/design/Backtest.md#613-포트폴리오의-날마다의-줄과-명세
    """
    theirs = {line["day"]: float(line["return"]) for line in second}
    shared = [line["day"] for line in first if line["day"] in theirs][-days:]
    ours = {line["day"]: float(line["return"]) for line in first}
    xs = [ours[day] for day in shared]
    ys = [theirs[day] for day in shared]
    if len(shared) < 3 or statistics.stdev(xs) <= _TINY or statistics.stdev(ys) <= _TINY:
        return None, len(shared)
    return statistics.correlation(xs, ys), len(shared)


def _periods(
    lines: Sequence[Line], benchmark: Mapping[date, float], horizon_days: int, annualization: int
) -> dict[str, object] | None:
    if not lines:
        return None
    return {
        name: _stats(lines if size is None else lines[-size:], benchmark, horizon_days, annualization)
        for name, size in _WINDOWS
    }


def _stats(
    lines: Sequence[Line], benchmark: Mapping[date, float], horizon_days: int, annualization: int
) -> dict[str, object]:
    returns = [float(line["return"]) for line in lines]
    shared = [line for line in lines if _day(line) in benchmark]
    return {
        "day_count": len(lines),
        "net_return": _estimate(
            statistics.fmean(float(line["net_return"]) for line in lines),
            _block_error([float(line["net_return"]) for line in lines], horizon_days),
        ),
        "market_adjusted": _estimate(
            *_alpha([float(line["return"]) for line in shared], [benchmark[_day(line)] for line in shared])
        ),
        "volatility": statistics.stdev(returns) if len(returns) > 1 else None,
        "annual_cost": statistics.fmean(float(line["cost_share"]) for line in lines) * annualization,
        "annual_turnover": statistics.fmean(float(line["turnover"]) for line in lines)
        * annualization,
        "max_drawdown": _max_drawdown(lines),
        "rank_correlation": None,
    }


def _estimate(mean: float | None, error: float | None) -> dict[str, float | None]:
    return {"mean": mean, "error": error, "kept_mean": _kept_mean(mean, error)}


def _kept_mean(mean: float | None, error: float | None) -> float | None:
    """평균에 증거만큼 남길 비율 max(0, 1 − 1 ÷ t²)를 곱한다."""
    if mean is None or error is None:
        return None
    if mean == 0:
        return 0.0
    if error == 0:
        return mean
    t = mean / error
    return mean * max(0.0, 1 - 1 / (t * t))


def _block_error(values: Sequence[float], horizon_days: int) -> float | None:
    """H일과 5일 가운데 긴 쪽의 묶음 평균이 흩어진 정도로 잰 평균의 표준오차."""
    size = max(horizon_days, _MIN_BLOCK_DAYS)
    count = len(values) // size
    if count >= 2:
        # 최근 날을 버리지 않게 앞에서 남는 날을 버린다.
        rest = values[len(values) - count * size :]
        means = [statistics.fmean(rest[i * size : (i + 1) * size]) for i in range(count)]
        return statistics.stdev(means) / math.sqrt(count)
    if len(values) < 2:
        return None
    return statistics.stdev(values) / math.sqrt(len(values))


def _alpha(returns: Sequence[float], market: Sequence[float]) -> tuple[float | None, float | None]:
    """`수익률 = α + β × 바구니 + 나머지`의 최소제곱 α와 그 표준오차."""
    count = len(returns)
    if count < 3:
        return None, None
    x_mean, y_mean = statistics.fmean(market), statistics.fmean(returns)
    spread = math.fsum((x - x_mean) ** 2 for x in market)
    beta = 0.0 if spread <= _TINY**2 else math.fsum(
        (x - x_mean) * (y - y_mean) for x, y in zip(market, returns, strict=True)
    ) / spread
    alpha = y_mean - beta * x_mean
    residual = math.fsum(
        (y - alpha - beta * x) ** 2 for x, y in zip(market, returns, strict=True)
    ) / (count - 2)
    leverage = 1 / count + (0.0 if spread <= _TINY**2 else x_mean**2 / spread)
    return alpha, math.sqrt(residual * leverage)


def _max_drawdown(lines: Sequence[Line]) -> float:
    first = lines[0]
    peak = float(Decimal(first["equity"])) / (1 + float(first["return"]))
    worst = 0.0
    for line in lines:
        equity = float(Decimal(line["equity"]))
        peak = max(peak, equity)
        worst = max(worst, (peak - equity) / peak)
    return worst


def _outlook(
    held: Mapping[str, float], premium: Mapping[str, float], horizon_days: int
) -> dict[str, float | None]:
    """지금 담은 종목의 예측을 비중으로 평균해 하루로 나눈 값. 오차와 L은 아직 재지 않는다."""
    weights = {key: weight for key, weight in held.items() if key in premium}
    total = math.fsum(weights.values())
    value = (
        None
        if total <= 0
        else math.fsum(weight * premium[key] for key, weight in weights.items())
        / total
        / horizon_days
    )
    return {"premium_per_day": value, "error_per_day": None, "kept_periods": None}


def instrument_key(instrument: Instrument) -> str:
    """줄과 명세에 적는 종목의 이름. M2는 국내만 다뤄 종목 코드다.

    @doc: knowledge/semantic/design/Backtest.md#613-포트폴리오의-날마다의-줄과-명세
    """
    return instrument.symbol


_key = instrument_key


def _amount(value: Decimal) -> str:
    return f"{value:f}"


def _day(line: Line) -> date:
    return date.fromisoformat(str(line["day"]))
