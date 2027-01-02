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

from roboframework.features import calendar_days
from roboframework.market import Instrument
from roboframework.models import (
    Hyperparameter,
    Moving,
    PortfolioStrategy,
    RangeHyperparameter,
    correlate_predictions,
)

from .market_data import PastMarketData
from .metrics import DailyRecord
from .running_stats import RunningBlocks, RunningSpread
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
# L을 잴 때 모두 합쳐 보는 거래일(Portfolio.md 3.4).
KEPT_PERIOD_DAYS = 20
# 전망의 오차를 재는 최근 날 수.
OUTLOOK_ERROR_DAYS = 60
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
    trading_days = data.trading_days()
    positions = {day: number for number, day in enumerate(trading_days)}
    rates = data.risk_free_rates()
    lines = []
    previous_equity = backtest.initial_equity
    for record in backtest.records:
        position = positions[record.day]
        before = trading_days[position - 1] if position else None
        lines.append(
            make_line(
                record,
                previous_equity=previous_equity,
                cost=backtest.costs.get(record.day, Decimal(0)),
                rate=rates[record.day],
                moving=[marks.get(record.day, {}) for marks in backtest.moving],
                settings=settings,
                training_end=None if model_days is None else model_days.get(before),  # type: ignore[arg-type]
            )
        )
        previous_equity = record.equity
    return tuple(lines)


def make_line(
    record: DailyRecord,
    *,
    previous_equity: Decimal,
    cost: Decimal,
    rate: Decimal,
    moving: Sequence[Mapping[Instrument, Moving]],
    settings: Mapping[str, str | float],
    training_end: date | None,
) -> dict[str, object]:
    """하루의 줄 하나. 전날 장 마감의 총자산과 그날의 값만 쓴다.

    @doc: knowledge/semantic/design/Backtest.md#613-포트폴리오의-날마다의-줄과-명세
    """
    daily_return = float(record.equity / previous_equity - 1)
    risk_free = daily_risk_free(rate)
    return {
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
            _key(item): float(weight)
            for item, weight in sorted(record.weights.items(), key=lambda pair: _key(pair[0]))
        },
        "moving": [
            {_key(item): mark.value for item, mark in sorted(marks.items(), key=lambda pair: _key(pair[0]))}
            for marks in moving
        ],
        "settings": dict(settings),
        "training_end": None if training_end is None else training_end.isoformat(),
    }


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
    rank_correlations: Mapping[date, float] | None = None,
    error_per_day: float | None = None,
    kept_periods: float | None = None,
) -> dict[str, object]:
    """줄들에서 마지막 날의 명세를 계산한다. 같은 줄이면 늘 같은 명세다.

    `premium`은 마지막 날의 종목마다의 예측(무위험 수익률을 넘는 몫)이고, 예측을 쓰지 않으면
    None이다. `rank_correlations`는 정답이 나온 날마다의 예측의 순위 상관(known_rank_correlations),
    `error_per_day`와 `kept_periods`는 전망의 오차와 L이다. 모르면 None이다.

    @doc: knowledge/semantic/design/Backtest.md#613-포트폴리오의-날마다의-줄과-명세
    """
    if not lines:
        raise ValueError("lines must not be empty")
    horizon_days = int(recipe["horizon_days"])
    before = [line for line in lines if chosen_on is None or _day(line) <= chosen_on]
    after = [line for line in lines if chosen_on is not None and _day(line) > chosen_on]
    return _document(
        lines[-1],
        recipe=recipe,
        trial_count=trial_count,
        chosen_on=chosen_on,
        premium=premium,
        correlations=correlations,
        error_per_day=error_per_day,
        kept_periods=kept_periods,
        after_count=len(after),
        after=_periods(after, benchmark, horizon_days, annualization, rank_correlations),
        before=_periods(before, benchmark, horizon_days, annualization, rank_correlations),
    )


class RunningReport:
    """줄을 하나씩 더하며, 그때까지의 줄로 make_report와 바이트까지 같은 명세를 낸다.

    인자는 make_report와 같다. 전체 기간의 값은 지난 줄을 다시 보지 않고 이어 셈한다. 더한 줄만 알므로 뒤의 날은
    앞의 명세에 들지 않는다.

    @doc: knowledge/semantic/design/Backtest.md#613-포트폴리오의-날마다의-줄과-명세
    """

    def __init__(
        self,
        *,
        recipe: Mapping[str, object],
        benchmark: Mapping[date, float],
        annualization: int,
        trial_count: int,
        chosen_on: date | None = None,
        premium: Mapping[str, float] | None = None,
        correlations: Sequence[Mapping[str, object]] = (),
        rank_correlations: Mapping[date, float] | None = None,
        error_per_day: float | None = None,
        kept_periods: float | None = None,
    ) -> None:
        self._premium = premium
        self._chosen_on = chosen_on
        self._values = {
            "recipe": recipe,
            "trial_count": trial_count,
            "chosen_on": chosen_on,
            "correlations": correlations,
            "error_per_day": error_per_day,
            "kept_periods": kept_periods,
        }
        options = (benchmark, int(recipe["horizon_days"]), annualization, rank_correlations)  # type: ignore[call-overload]
        self._before = _RunningPeriod(*options)
        self._after = _RunningPeriod(*options)
        self._last: Line | None = None

    def add(self, line: Line) -> None:
        """다음 날의 줄을 더한다."""
        is_before = self._chosen_on is None or _day(line) <= self._chosen_on
        (self._before if is_before else self._after).add(line)
        self._last = line

    def make(self, premium: Mapping[str, float] | None = None) -> dict[str, object]:
        """지금까지의 줄로 만든 명세. premium을 주면 처음에 준 것 대신 쓴다."""
        if self._last is None:
            raise ValueError("lines must not be empty")
        return _document(
            self._last,
            premium=self._premium if premium is None else premium,
            after_count=len(self._after.lines),
            after=self._after.periods(),
            before=self._before.periods(),
            **self._values,  # type: ignore[arg-type]
        )


class _RunningPeriod:
    """고르기 앞이나 뒤의 줄들. 전체 창의 _stats를 이어 셈하고, 길이가 정해진 창은 그 줄만 다시 센다."""

    def __init__(
        self,
        benchmark: Mapping[date, float],
        horizon_days: int,
        annualization: int,
        rank_correlations: Mapping[date, float] | None,
    ) -> None:
        self.lines: list[Line] = []
        self._options = (benchmark, horizon_days, annualization, rank_correlations)
        size = _block_days(horizon_days)
        self._net = RunningBlocks(size)
        self._ranks = RunningBlocks(size)
        self._returns = RunningSpread()
        self._costs = RunningSpread()
        self._turnovers = RunningSpread()
        self._shared: tuple[list[float], list[float]] = ([], [])
        self._peak = self._worst = 0.0

    def add(self, line: Line) -> None:
        benchmark, _, _, ranks = self._options
        day = _day(line)
        daily_return = float(line["return"])  # type: ignore[arg-type]
        self._net.add(float(line["net_return"]))  # type: ignore[arg-type]
        self._returns.add(daily_return)
        self._costs.add(float(line["cost_share"]))  # type: ignore[arg-type]
        self._turnovers.add(float(line["turnover"]))  # type: ignore[arg-type]
        if day in benchmark:
            self._shared[0].append(daily_return)
            self._shared[1].append(benchmark[day])
        if ranks is not None and day in ranks:
            self._ranks.add(ranks[day])
        if not self.lines:
            self._peak = _first_peak(line)
        self._peak, self._worst = _drawdown_step(self._peak, self._worst, line)
        self.lines.append(line)

    def periods(self) -> dict[str, object] | None:
        """_periods와 같은 값."""
        if not self.lines:
            return None
        return {
            name: self._whole() if size is None else _stats(self.lines[-size:], *self._options)
            for name, size in _WINDOWS
        }

    def _whole(self) -> dict[str, object]:
        """_stats(모든 줄)과 바이트까지 같은 값."""
        _, _, annualization, ranks = self._options
        rank = None
        if ranks is not None:
            count = self._ranks.count
            rank = {
                "mean": self._ranks.mean() if count else None,
                "error": self._ranks.error() if count else None,
                "day_count": count,
            }
        return {
            "day_count": len(self.lines),
            "net_return": _estimate(self._net.mean(), self._net.error()),
            # α의 나머지는 평균이 바뀔 때마다 날마다 새로 반올림해야 앞과 같은 값이라, 이것만 모든 날을 다시 본다.
            "market_adjusted": _estimate(*_alpha(*self._shared)),
            "volatility": self._returns.stdev() if len(self.lines) > 1 else None,
            "annual_cost": self._costs.mean() * annualization,
            "annual_turnover": self._turnovers.mean() * annualization,
            "max_drawdown": self._worst,
            "rank_correlation": rank,
        }


def _document(
    last: Line,
    *,
    recipe: Mapping[str, object],
    trial_count: int,
    chosen_on: date | None,
    premium: Mapping[str, float] | None,
    correlations: Sequence[Mapping[str, object]],
    error_per_day: float | None,
    kept_periods: float | None,
    after_count: int,
    after: dict[str, object] | None,
    before: dict[str, object] | None,
) -> dict[str, object]:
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
        "is_new": after_count < NEW_DAYS,
        "holdings": {
            "stock_share": 1 - float(last["cash_share"]),
            "count": len(held),
            "largest_weight": max(held.values(), default=0.0),
        },
        "outlook": None
        if premium is None
        else _outlook(held, premium, int(recipe["horizon_days"])) | {
            "error_per_day": error_per_day,
            "kept_periods": kept_periods,
        },
        "after_choice": after,
        "before_choice": before,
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
    lines: Sequence[Line],
    benchmark: Mapping[date, float],
    horizon_days: int,
    annualization: int,
    rank_correlations: Mapping[date, float] | None,
) -> dict[str, object] | None:
    if not lines:
        return None
    return {
        name: _stats(
            lines if size is None else lines[-size:],
            benchmark,
            horizon_days,
            annualization,
            rank_correlations,
        )
        for name, size in _WINDOWS
    }


def _stats(
    lines: Sequence[Line],
    benchmark: Mapping[date, float],
    horizon_days: int,
    annualization: int,
    rank_correlations: Mapping[date, float] | None = None,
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
        "rank_correlation": None
        if rank_correlations is None
        else _rank_stats(lines, rank_correlations, horizon_days),
    }


def _rank_stats(
    lines: Sequence[Line], rank_correlations: Mapping[date, float], horizon_days: int
) -> dict[str, object]:
    """기간의 날에 정답이 나온 예측의 순위 상관: 평균, 묶음으로 잰 오차, 날 수."""
    days = {_day(line) for line in lines}
    values = [value for day, value in sorted(rank_correlations.items()) if day in days]
    if not values:
        return {"mean": None, "error": None, "day_count": 0}
    return {
        "mean": statistics.fmean(values),
        "error": _block_error(values, horizon_days),
        "day_count": len(values),
    }


def known_rank_correlations(
    predictions: Mapping[date, Mapping[Instrument, float]],
    returns: Mapping[date, Mapping[Instrument, float]],
    *,
    trading_days: Sequence[date],
    answer_days: int,
    last_day: date,
) -> dict[date, float]:
    """예측한 날마다 예측과 실제의 순위 상관을, 정답이 나온 날(예측한 날 + A거래일)로 적는다.

    정답이 last_day까지 나온 날만 쓴다. 두 쪽에 모두 있는 종목으로 잰다.

    @doc: knowledge/semantic/design/Backtest.md#613-포트폴리오의-날마다의-줄과-명세
    """
    positions = {day: number for number, day in enumerate(trading_days)}
    found: dict[date, float] = {}
    for day, row in predictions.items():
        known = _known_day(day, answer_days, trading_days, positions)
        if known is None or known > last_day or day not in returns:
            continue
        shared = [item for item in row if item in returns[day]]
        if len(shared) < 3:
            continue
        measured = correlate_predictions(
            {day: {item: row[item] for item in shared}},
            {day: {item: returns[day][item] for item in shared}},
        )
        if day in measured.daily:
            found[known] = measured.daily[day]
    return found


def measure_kept_periods(
    predictions: Mapping[date, Mapping[Instrument, float]],
    returns: Mapping[date, Mapping[Instrument, float]],
    *,
    trading_days: Sequence[date],
    horizon_days: int,
    answer_days: int,
    last_day: date,
    limit_days: int = KEPT_PERIOD_DAYS,
) -> float | None:
    """L: k번째 뒤 기간의 수익을 설명하는 기울기 ÷ 첫 기간의 기울기를 0 이하가 처음 나오기 전까지 더한 값.

    k번째 기간의 수익은 (k−1)×H거래일 뒤에 예측한 날의 실제 수익률이다. 날마다 종목 사이의
    최소제곱 기울기를 평균하고, 정답이 last_day까지 나온 것만 쓴다. 모두 합쳐 limit_days까지
    본다. 첫 기간의 기울기가 0 이하면 1이고, 잴 날이 없으면 None이다.

    @doc: knowledge/semantic/design/Backtest.md#613-포트폴리오의-날마다의-줄과-명세
    """
    positions = {day: number for number, day in enumerate(trading_days)}
    end = positions.get(last_day)
    if end is None:
        return None
    periods = max(1, limit_days // horizon_days)
    slopes: list[float | None] = []
    for k in range(1, periods + 1):
        offset = (k - 1) * horizon_days
        daily = []
        for day, row in predictions.items():
            start = positions.get(day)
            if start is None or start + offset + answer_days > end:
                continue
            later = trading_days[start + offset]
            actual = returns.get(later)
            if actual is None:
                continue
            slope = _slope([row[item] for item in row if item in actual], [actual[item] for item in row if item in actual])
            if slope is not None:
                daily.append(slope)
        slopes.append(statistics.fmean(daily) if daily else None)
    first = slopes[0]
    if first is None:
        return None
    if first <= 0:
        return 1.0
    total = 1.0
    for slope in slopes[1:]:
        if slope is None or slope <= 0:
            break
        total += slope / first
    return total


def measure_outlook_error(
    predictions: Mapping[date, Mapping[Instrument, float]],
    returns: Mapping[date, Mapping[Instrument, float]],
    weights: Mapping[date, Mapping[Instrument, Decimal]],
    rates: Mapping[date, Decimal],
    *,
    trading_days: Sequence[date],
    horizon_days: int,
    answer_days: int,
    last_day: date,
    days: int = OUTLOOK_ERROR_DAYS,
) -> float | None:
    """전망의 오차: 정답이 나온 마지막 days일 동안, 그날 장 마감에 든 종목의 예측을 비중으로 평균한
    값과 같은 비중의 실제 초과수익(실제 − 무위험)의 차이의 제곱평균제곱근을 H로 나눈 값.

    무위험은 연이율 ÷ 100 × 달력일(H) ÷ 365다. 잴 날이 없으면 None이다.

    @doc: knowledge/semantic/design/Backtest.md#613-포트폴리오의-날마다의-줄과-명세
    """
    positions = {day: number for number, day in enumerate(trading_days)}
    errors = []
    for day in sorted(weights):
        known = _known_day(day, answer_days, trading_days, positions)
        if known is None or known > last_day or day not in predictions or day not in returns:
            continue
        held = {
            item: float(weight)
            for item, weight in weights[day].items()
            if item in predictions[day] and item in returns[day]
        }
        total = math.fsum(held.values())
        if total <= 0 or day not in rates:
            continue
        risk_free = float(rates[day]) / 100 * calendar_days(horizon_days) / 365
        expected = math.fsum(weight * predictions[day][item] for item, weight in held.items()) / total
        actual = math.fsum(weight * returns[day][item] for item, weight in held.items()) / total
        errors.append(actual - risk_free - expected)
    errors = errors[-days:]
    if not errors:
        return None
    return math.sqrt(math.fsum(error * error for error in errors) / len(errors)) / horizon_days


def _known_day(
    day: date, answer_days: int, trading_days: Sequence[date], positions: Mapping[date, int]
) -> date | None:
    position = positions.get(day)
    if position is None or position + answer_days >= len(trading_days):
        return None
    return trading_days[position + answer_days]


def _slope(xs: Sequence[float], ys: Sequence[float]) -> float | None:
    if len(xs) < 3:
        return None
    x_mean, y_mean = statistics.fmean(xs), statistics.fmean(ys)
    spread = math.fsum((x - x_mean) ** 2 for x in xs)
    if spread <= _TINY**2:
        return None
    return math.fsum((x - x_mean) * (y - y_mean) for x, y in zip(xs, ys, strict=True)) / spread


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


def _block_days(horizon_days: int) -> int:
    return max(horizon_days, _MIN_BLOCK_DAYS)


def _block_error(values: Sequence[float], horizon_days: int) -> float | None:
    """H일과 5일 가운데 긴 쪽의 묶음 평균이 흩어진 정도로 잰 평균의 표준오차."""
    size = _block_days(horizon_days)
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
    peak, worst = _first_peak(lines[0]), 0.0
    for line in lines:
        peak, worst = _drawdown_step(peak, worst, line)
    return worst


def _first_peak(line: Line) -> float:
    """첫 줄의 전날 총자산."""
    return float(Decimal(line["equity"])) / (1 + float(line["return"]))


def _drawdown_step(peak: float, worst: float, line: Line) -> tuple[float, float]:
    equity = float(Decimal(line["equity"]))
    peak = max(peak, equity)
    return peak, max(worst, (peak - equity) / peak)


def _outlook(
    held: Mapping[str, float], premium: Mapping[str, float], horizon_days: int
) -> dict[str, float | None]:
    """지금 담은 종목의 예측을 비중으로 평균해 하루로 나눈 값. 오차와 L은 부른 쪽이 채운다."""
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
