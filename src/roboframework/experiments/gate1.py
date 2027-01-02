"""모델 에이전트가 읽는 1단계의 값(마지막 504일의 관문 1 값, 통계량 상관)과 휴장일에 다시 재는 셋.

열린 구간의 시세와 저장한 예측만 쓴다. 확인 구간(2016~2019)과 홀드아웃의 날은 쓰지 않는다.

@doc: knowledge/semantic/design/Experiments.md#915-에이전트가-읽는-1단계의-값
"""

import itertools
import json
import logging
import math
import os
import statistics
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any

from roboframework.backtest import DailyMarketData, FillModel, PastMarketData, PredictionTable, ResearchSettings
from roboframework.backtest.feature_correlation import correlatable_features, measure_feature_correlations
from roboframework.backtest.gate_measure import (
    NULL_SCALE_COUNT,
    GateMeasure,
    estimate_null_scale,
    excess_mean,
    measure_table,
)
from roboframework.backtest.base_universe import BASE_UNIVERSE
from roboframework.features import PartChoice, PartKind, ToolColumn
from roboframework.features.tool_columns import find_tool_column, is_tool_column
from roboframework.market import Instrument
from roboframework.storage.files import write_atomically

from .acceptance import combined_t, ic_t, money_t, seed_sharpes, yearly_ic_t
from .choosing import attempt_periods
from .journal import Attempt, AttemptStatus, ExperimentJournal, refuse_early_data

# @doc: knowledge/semantic/design/Experiments.md#915-에이전트가-읽는-1단계의-값
GATE1_FILE = "gate1_common.json"
# @doc: knowledge/semantic/design/Experiments.md#915-에이전트가-읽는-1단계의-값
FEATURE_CORRELATION_FILE = "feature_correlations.json"
_GATE1_FORMAT = "roboframework.gate1-common"
_CORRELATION_FORMAT = "roboframework.feature-correlations"
_REMEASURE_FORMAT = "roboframework.remeasure"
_FORMAT_VERSION = 1
# 시도를 서로 견줄 함께 있는 마지막 날 수와, 쓸 수 있는 첫날(그 앞은 2020년과 확인 구간이다).
# @doc: knowledge/semantic/design/Experiments.md#915-에이전트가-읽는-1단계의-값
GATE1_DAYS = 504
# @doc: knowledge/semantic/design/Experiments.md#915-에이전트가-읽는-1단계의-값
FIRST_OPEN_DAY = date(2021, 1, 4)
# 휴장일에 다시 재는 것의 이름(EngineAgents.md 17.11).
# @doc: knowledge/semantic/design/Experiments.md#915-에이전트가-읽는-1단계의-값
REMEASURES = ("fill_seeds", "yearly_m", "cscv")
# CSCV에서 504일을 나누는 묶음의 수. 반을 고르는 방법은 12,870가지다.
# @doc: knowledge/semantic/design/Experiments.md#915-에이전트가-읽는-1단계의-값
CSCV_BLOCKS = 16

# fill_seeds가 더 돌리는 체결 씨앗의 수.
# @doc: knowledge/semantic/design/Experiments.md#915-에이전트가-읽는-1단계의-값
MORE_SEEDS = 5

_LOG = logging.getLogger(__name__)

type Returns = Mapping[date, Mapping[Instrument, float]]


def common_period(
    data: PastMarketData, start: date, *, days: int = GATE1_DAYS, first_open: date = FIRST_OPEN_DAY
) -> tuple[date, date] | None:
    """시세의 끝(열린 구간의 끝)까지의 마지막 days거래일. start(첫 검증일)나 first_open 앞에 걸치면 None.

    @doc: knowledge/semantic/design/Experiments.md#915-에이전트가-읽는-1단계의-값
    """
    trading_days = data.trading_days()
    if len(trading_days) < days:
        return None
    first = trading_days[-days]
    return None if first < max(start, first_open) else (first, trading_days[-1])


def gate1_common(
    *,
    data: PastMarketData,
    table: PredictionTable,
    returns: Returns,
    horizon_days: int,
    answer_days: int,
    start: date,
    settings: ResearchSettings,
    days: int = GATE1_DAYS,
    first_open: date = FIRST_OPEN_DAY,
    null_scale_count: int = NULL_SCALE_COUNT,
) -> dict[str, object] | None:
    """함께 있는 마지막 days일의 관문 1 값(EngineAgents.md 17.9의 모양). 잴 수 없으면 None.

    그 첫날에 새 현금으로 시작해 연구 설정의 체결 씨앗마다 돌린다. data는 열린 구간까지만 보이는 시세다.

    @doc: knowledge/semantic/design/Experiments.md#915-에이전트가-읽는-1단계의-값
    """
    period = common_period(data, start, days=days, first_open=first_open)
    if period is None:
        return None
    first, last = period
    measure = _measure(data, table, returns, horizon_days, answer_days, first, last, settings, null_scale_count)
    if not measure.daily_ic:
        return None
    sharpe = seed_sharpes(measure.seed_returns, measure.benchmark).mean
    t_ic = ic_t(measure.daily_ic, answer_days=answer_days, null_scale=measure.null_scale or 1.0)
    t_money = money_t(sharpe, len(measure.benchmark))
    excess = excess_mean(measure)
    return {
        "format": _GATE1_FORMAT,
        "format_version": _FORMAT_VERSION,
        "first_day": first.isoformat(),
        "last_day": last.isoformat(),
        "day_count": len(excess),
        "sharpe": sharpe,
        "t_ic": t_ic,
        "t_money": t_money,
        "m": combined_t(t_ic, t_money),
        "annual_cost": statistics.fmean(measure.annual_costs),
        "excess_returns": [excess[day] for day in sorted(excess)],
    }


def feature_correlations(
    *,
    data: PastMarketData,
    features: Sequence[PartChoice],
    known: Mapping[str, object] | None = None,
    days: int = GATE1_DAYS,
    first_open: date = FIRST_OPEN_DAY,
    tool_columns: Mapping[str, ToolColumn] | None = None,
) -> dict[str, object] | None:
    """통계량 짝마다의 순위 상관(EngineAgents.md 17.10의 모양). 새로 잰 짝이 없으면 None.

    짝의 둘은 실험 파일의 통계량과 같은 `{"name", "params"}`이고, 열 이름의 순서로 앞이 first다.

    에이전트의 코드가 계산한 열을 tool_columns에서 빠뜨리면 ToolColumnError다. 넘긴 열이 이 기간이나 기본 종목군의
    것이 아니면 그 통계량을 빼고 알린다.

    known이 같은 기간의 것이면 그 값을 그대로 두고 없는 짝만 더한다. 기간이 다르면 모두 새로 잰다.

    @doc: knowledge/semantic/design/Experiments.md#915-에이전트가-읽는-1단계의-값
    """
    period = common_period(data, first_open, days=days, first_open=first_open)
    if period is None:
        return None
    first, last = period
    features = _measurable(features, tool_columns, [day for day in data.trading_days() if first <= day <= last])
    names = correlatable_features(features)
    pairs: dict[tuple[str, str], float] = {}
    documents = {name: _document(choice) for name, choice in names.items()}
    if known is not None and (known["first_day"], known["last_day"]) == (first.isoformat(), last.isoformat()):
        for item in known["pairs"]:  # type: ignore[attr-defined]
            one, other = _column(item["first"]), _column(item["second"])
            # 지금은 없는 통계량의 짝은 옮기지 않는다.
            if one is not None and other is not None:
                pairs[one, other] = item["rank_correlation"]
                documents |= {one: item["first"], other: item["second"]}
    found = measure_feature_correlations(data, features, start=first, end=last, known=pairs.keys(), tool_columns=tool_columns)
    if not found:
        return None
    return {
        "format": _CORRELATION_FORMAT,
        "format_version": _FORMAT_VERSION,
        "first_day": first.isoformat(),
        "last_day": last.isoformat(),
        "pairs": [
            {"first": documents[one], "second": documents[other], "rank_correlation": value}
            for (one, other), value in sorted({**pairs, **found}.items())
        ],
    }


def _measurable(
    features: Sequence[PartChoice], tool_columns: Mapping[str, ToolColumn] | None, days: Sequence[date]
) -> list[PartChoice]:
    """그 날들의 기본 종목군에서 잴 수 있는 통계량. 넘기지 않은 열이 있으면 빼지 않고 ToolColumnError."""
    found = []
    for choice in features:
        if is_tool_column(choice):
            column = find_tool_column(tool_columns, choice)
            why = None
            if column.info.universe.normalized(PartKind.UNIVERSE) != BASE_UNIVERSE.normalized(PartKind.UNIVERSE):
                why = "was computed for another universe than the base universe"
            elif missing := sorted(set(days) - set(column.days)):
                why = f"has no day {missing[0]}"
            if why is not None:
                _LOG.warning("no correlations for the tool column %s: it %s", column.sha256[:12], why)
                continue
        found.append(choice)
    return found


def read_feature_correlations(directory: str | os.PathLike[str]) -> dict[str, object] | None:
    """시도 기록 폴더의 통계량 상관 파일. 없거나 읽을 수 없으면 None(모두 새로 잰다).

    @doc: knowledge/semantic/design/Experiments.md#915-에이전트가-읽는-1단계의-값
    """
    try:
        content = json.loads((Path(directory) / FEATURE_CORRELATION_FILE).read_text(encoding="utf-8"))
        if (content["format"], content["format_version"]) != (_CORRELATION_FORMAT, _FORMAT_VERSION):
            return None
        for item in content["pairs"]:
            if not math.isfinite(item["rank_correlation"]):
                raise ValueError("a correlation must be a finite number")
            for name in ("first", "second"):
                if item[name].keys() != {"name", "params"} or not isinstance(item[name]["params"], dict):
                    raise ValueError("a feature must be its name and params")
        str(content["first_day"]), str(content["last_day"])
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return None
    return content


def _document(choice: PartChoice) -> dict[str, object]:
    return {"name": choice.name, "params": dict(choice.params)}


def _column(document: Mapping[str, Any]) -> str | None:
    """통계량의 열 이름. 지금은 없는 통계량이면 None."""
    try:
        choice = PartChoice(document["name"], document["params"]).normalized(PartKind.FEATURE)
        return next(iter(correlatable_features([choice])), None)
    except (ValueError, TypeError, KeyError):
        return None


def write_feature_correlations(directory: str | os.PathLike[str], document: Mapping[str, object]) -> None:
    """통계량 상관 파일을 바꿔치기로 쓴다.

    @doc: knowledge/semantic/design/Experiments.md#915-에이전트가-읽는-1단계의-값
    """
    text = json.dumps(document, ensure_ascii=False, indent=1, sort_keys=True, allow_nan=False) + "\n"
    write_atomically(
        Path(directory) / FEATURE_CORRELATION_FILE, lambda temporary: temporary.write_text(text, encoding="utf-8")
    )


def journal_features(journal: ExperimentJournal) -> list[PartChoice]:
    """성공한 실험들의 통계량(2020년 앞의 날을 쓴 시도는 뺌). 겹치는 것은 한 번만 둔다.

    @doc: knowledge/semantic/design/Experiments.md#915-에이전트가-읽는-1단계의-값
    """
    found: dict[str, PartChoice] = {}
    for attempt in journal.attempts():
        if not _is_experiment(attempt) or attempt.early_data is not None:
            continue
        for item in attempt.experiment["features"]:  # type: ignore[attr-defined]
            try:
                choice = PartChoice(item["name"], item["params"]).normalized(PartKind.FEATURE)
            except (ValueError, TypeError, KeyError):
                # 지금은 없는 통계량이다.
                continue
            found[json.dumps(item, sort_keys=True)] = choice
    return [found[key] for key in sorted(found)]


@dataclass(frozen=True, slots=True, kw_only=True)
class _Source:
    attempt: Attempt
    table: PredictionTable
    returns: Returns
    horizon_days: int
    answer_days: int
    start: date
    end: date


def fill_gate1(
    journal: ExperimentJournal,
    number: int,
    data: DailyMarketData,
    settings: ResearchSettings,
    *,
    open_end: date,
    days: int = GATE1_DAYS,
    first_open: date = FIRST_OPEN_DAY,
) -> dict[str, object] | None:
    """이미 끝난 실험의 저장 예측으로 gate1_common.json을 만든다. 있으면 그것을 돌려주고, 잴 수 없으면 None.

    @doc: knowledge/semantic/design/Experiments.md#915-에이전트가-읽는-1단계의-값
    """
    saved = journal.read_file(number, GATE1_FILE)
    if saved is not None:
        return saved
    source = _load(journal, number, settings, open_end)
    found = gate1_common(
        data=PastMarketData(data, source.end),
        table=source.table,
        returns=source.returns,
        horizon_days=source.horizon_days,
        answer_days=source.answer_days,
        start=source.start,
        settings=settings,
        days=days,
        first_open=first_open,
    )
    if found is not None:
        journal.add_file(number, GATE1_FILE, found)
    return found


def remeasure(
    journal: ExperimentJournal,
    number: int,
    what: str,
    data: DailyMarketData | None,
    settings: ResearchSettings,
    *,
    open_end: date,
    seed_count: int = MORE_SEEDS,
    first_open: date = FIRST_OPEN_DAY,
    null_scale_count: int = NULL_SCALE_COUNT,
) -> dict[str, object]:
    """휴장일의 셋 가운데 하나를 재어 시도 폴더의 remeasure/에 새 파일로 더한다. 이미 있으면 그것을 돌려준다.

    앞 결과와 순위, 시도의 수는 바꾸지 않는다.

    @doc: knowledge/semantic/design/Experiments.md#915-에이전트가-읽는-1단계의-값
    """
    if what not in REMEASURES:
        raise ValueError(f"what must be one of {REMEASURES}, got {what!r}")
    if isinstance(seed_count, bool) or not isinstance(seed_count, int) or seed_count < 1:
        raise ValueError(f"seed_count must be a positive integer, got {seed_count!r}")
    if what == "cscv":
        content = _cscv(journal, number, settings.id)
        key = f"{content['last_day']}-{content['attempt_count']}"
    else:
        attempt = _open_attempt(journal, number, settings)
        if date.fromisoformat(attempt.result["whole"]["start"]) < first_open:  # type: ignore[index]
            raise ValueError(f"attempt {number} was validated before {first_open}")
        key = f"{attempt.result['whole']['end']}-{seed_count}" if what == "fill_seeds" else attempt.result["whole"]["end"]  # type: ignore[index]
    name = f"remeasure/{what}-{key}.json"
    saved = journal.read_file(number, name)
    if saved is not None:
        return saved
    if what != "cscv":
        if data is None:
            raise ValueError(f"{what} needs the market data")
        source = _load(journal, number, settings, open_end)
        visible = PastMarketData(data, open_end)
        content = (
            _more_seeds(source, visible, settings, seed_count, null_scale_count)
            if what == "fill_seeds"
            else _yearly(source, visible, settings, null_scale_count)
        )
    document = {
        "format": _REMEASURE_FORMAT,
        "format_version": _FORMAT_VERSION,
        "what": what,
        "number": number,
        "settings_id": settings.id,
        **content,
    }
    journal.add_file(number, name, document)
    return document


def _more_seeds(
    source: _Source, data: PastMarketData, settings: ResearchSettings, count: int, null_scale_count: int
) -> dict[str, object]:
    """시도가 쓰지 않은 다음 체결 씨앗 count개로 검증 구간 전체를 다시 돌린다."""
    used = settings.fills()
    kind = "triangular" if used[0].is_open else used[0].kind
    first = 0 if used[0].is_open else len(used)
    fills = tuple(FillModel(kind=kind, seed=first + number) for number in range(count))
    measure = _measure(
        data, source.table, source.returns, source.horizon_days, source.answer_days, source.start, source.end,
        settings, null_scale_count, fills=fills,
    )  # fmt: skip
    values = seed_sharpes(measure.seed_returns, measure.benchmark).values
    whole = source.attempt.result["whole"]  # type: ignore[index]
    recorded = whole.get("fills")
    before = [whole["adjusted_sharpe"]] if recorded is None else list(recorded["adjusted_sharpe"]["values"])
    # 시가로만 돌린 시도의 값은 체결 모델이 달라 새 씨앗과 섞지 않는다.
    together = [*values] if used[0].is_open else [*before, *values]
    return {
        "first_day": source.start.isoformat(),
        "last_day": source.end.isoformat(),
        "fill_model": kind,
        "seeds": [item.seed for item in fills],
        "sharpe": list(values),
        "recorded_sharpe": before,
        "mean": statistics.fmean(together),
        "spread": statistics.stdev(together) if len(together) > 1 else 0.0,
        "seed_count": len(together),
    }


def _yearly(
    source: _Source, data: PastMarketData, settings: ResearchSettings, null_scale_count: int
) -> dict[str, object]:
    """검증 구간 전체를 한 번 돌리고 해마다의 날로 나눠 S, t_IC, t_돈, m을 낸다."""
    measure = _measure(
        data, source.table, source.returns, source.horizon_days, source.answer_days, source.start, source.end,
        settings, null_scale_count,
    )  # fmt: skip
    ics = {} if not measure.daily_ic else yearly_ic_t(
        measure.daily_ic, answer_days=source.answer_days, null_scale=measure.null_scale or 1.0
    )
    years = []
    for year in sorted({day.year for day in measure.benchmark}):
        benchmark = {day: value for day, value in measure.benchmark.items() if day.year == year}
        item: dict[str, object] = {"year": year, "day_count": len(benchmark)}
        try:
            sharpe = seed_sharpes(
                [{day: seed[day] for day in benchmark} for seed in measure.seed_returns], benchmark
            ).mean
        except ValueError:
            # 며칠뿐인 해는 잴 수 없다.
            years.append({**item, "sharpe": None, "t_ic": ics.get(year), "t_money": None, "m": None})
            continue
        t_money = money_t(sharpe, len(benchmark))
        t_ic = ics.get(year)
        m = None if t_ic is None else combined_t(t_ic, t_money)
        years.append({**item, "sharpe": sharpe, "t_ic": t_ic, "t_money": t_money, "m": m})
    return {"first_day": source.start.isoformat(), "last_day": source.end.isoformat(), "years": years}


def _cscv(journal: ExperimentJournal, number: int, settings_id: str) -> dict[str, object]:
    """같은 마지막 504일의 값이 있는 시도들로 고르기의 과최적화 확률을 잰다."""
    if number not in {item.number for item in journal.attempts()} or journal.read(number).settings_id != settings_id:
        raise ValueError(f"attempt {number} was not run with these research settings")
    own = journal.read_file(number, GATE1_FILE)
    if own is None:
        raise ValueError(f"attempt {number} has no {GATE1_FILE}; make it first")
    period = (own["first_day"], own["last_day"])
    series: dict[int, Sequence[float]] = {}
    for attempt in journal.attempts():
        # 다른 연구 설정(비용, 체결)의 시도는 같은 자로 잰 것이 아니라 섞지 않는다.
        if attempt.status is not AttemptStatus.SUCCEEDED or attempt.settings_id != settings_id:
            continue
        found = own if attempt.number == number else journal.read_file(attempt.number, GATE1_FILE)
        if found is not None and (found["first_day"], found["last_day"]) == period:
            series[attempt.number] = found["excess_returns"]  # type: ignore[assignment]
    result = backtest_overfitting(series, blocks=CSCV_BLOCKS)
    return {
        "first_day": period[0],
        "last_day": period[1],
        "attempt_count": len(series),
        "attempts": sorted(series),
        "blocks": CSCV_BLOCKS,
        "split_count": result.split_count,
        "probability": result.probability,
        "chosen_share": result.chosen_share[number],
        "below_median_when_chosen": result.below_median[number],
    }


@dataclass(frozen=True, slots=True, kw_only=True)
class Overfitting:
    """CSCV의 결과: 나눈 수, 고른 것이 나머지에서 가운데 이하인 몫, 시도마다 골라진 몫과 그때 가운데 이하인 몫.

    @doc: knowledge/semantic/design/Experiments.md#915-에이전트가-읽는-1단계의-값
    """

    split_count: int
    probability: float
    chosen_share: Mapping[int, float]
    below_median: Mapping[int, float | None]


def backtest_overfitting(series: Mapping[int, Sequence[float]], *, blocks: int = CSCV_BLOCKS) -> Overfitting:
    """날마다의 초과수익 여럿을 묶음으로 나눠, 반에서 Sharpe가 가장 높은 것의 나머지 반의 순위를 모든 나눔에서 본다.

    나머지 반에서의 상대 순위 ω = 순위 ÷ (N + 1)이 0.5 이하면 가운데 이하로 센다(Bailey 외의 PBO).

    @doc: knowledge/semantic/design/Experiments.md#915-에이전트가-읽는-1단계의-값
    """
    if blocks < 2 or blocks % 2:
        raise ValueError(f"blocks must be an even number of at least 2, got {blocks}")
    names = sorted(series)
    if len(names) < 2:
        raise ValueError(f"at least two attempts with the same days are needed, got {len(names)}")
    if len({len(series[name]) for name in names}) != 1:
        raise ValueError("every series must have the same number of days")
    import numpy as np  # 무거운 패키지는 쓸 때 가져온다

    values = np.array([series[name] for name in names], dtype=float)
    size = values.shape[1] // blocks
    if size < 2:
        raise ValueError(f"{values.shape[1]} days are too few for {blocks} blocks")
    # 나누어떨어지지 않으면 가장 이른 날을 버린다.
    cut = values[:, values.shape[1] - size * blocks :].reshape(len(names), blocks, size)
    sums, squares = cut.sum(axis=2), (cut**2).sum(axis=2)
    halves = list(itertools.combinations(range(blocks), blocks // 2))
    picked = np.zeros((len(halves), blocks))
    for row, half in enumerate(halves):
        picked[row, list(half)] = 1.0
    count = size * blocks // 2

    def sharpes(mask: np.ndarray) -> np.ndarray:
        mean = mask @ sums.T / count
        variance = np.maximum(mask @ squares.T / count - mean**2, 0.0)
        with np.errstate(divide="ignore", invalid="ignore"):
            return np.where(variance > 1e-24, mean / np.sqrt(variance), 0.0)

    inside, outside = sharpes(picked), sharpes(1.0 - picked)
    best = inside.argmax(axis=1)
    chosen = outside[np.arange(len(halves)), best]
    # 같은 값은 가운데 순위를 받는다.
    lower = (outside < chosen[:, None]).sum(axis=1)
    equal = (outside == chosen[:, None]).sum(axis=1)
    relative = (lower + (equal + 1) / 2) / (len(names) + 1)
    below = relative <= 0.5
    shares, conditional = {}, {}
    for position, name in enumerate(names):
        mine = best == position
        shares[name] = float(mine.mean())
        conditional[name] = float(below[mine].mean()) if mine.any() else None
    return Overfitting(
        split_count=len(halves), probability=float(below.mean()), chosen_share=shares, below_median=conditional
    )


def _measure(
    data: PastMarketData,
    table: PredictionTable,
    returns: Returns,
    horizon_days: int,
    answer_days: int,
    start: date,
    end: date,
    settings: ResearchSettings,
    null_scale_count: int,
    *,
    fills: Sequence[FillModel] | None = None,
) -> GateMeasure:
    inside = {day: dict(values) for day, values in returns.items() if start <= day <= end}
    scale = estimate_null_scale(table, inside, lag=2 * answer_days, count=null_scale_count)
    return measure_table(
        data, table, horizon_days=horizon_days, settings=settings, start=start, end=end, returns=inside,
        null_scale=scale, fills=fills,
    )  # fmt: skip


def _is_experiment(attempt: Attempt) -> bool:
    return (
        attempt.status is AttemptStatus.SUCCEEDED
        and not attempt.members
        and not attempt.is_portfolio_trial
        and not attempt.is_allocation_trial
    )


def _open_attempt(journal: ExperimentJournal, number: int, settings: ResearchSettings) -> Attempt:
    if number not in {item.number for item in journal.attempts()}:
        raise ValueError(f"no attempt with the number {number}")
    attempt = journal.read(number)
    refuse_early_data(attempt, "for the common gate values")
    if not _is_experiment(attempt) or attempt.result is None or not attempt.result.get("whole"):
        raise ValueError(f"attempt {number} is not a successful tradable experiment")
    if attempt.settings_id != settings.id:
        raise ValueError(f"attempt {number} was run with other research settings")
    return attempt


def _load(journal: ExperimentJournal, number: int, settings: ResearchSettings, open_end: date) -> _Source:
    attempt = _open_attempt(journal, number, settings)
    whole = attempt.result["whole"]  # type: ignore[index]
    start, end = date.fromisoformat(whole["start"]), date.fromisoformat(whole["end"])
    if end > open_end:
        raise ValueError(f"attempt {number} ends on {end}, after the open period ends on {open_end}")
    saved = journal.read_predictions(number)
    horizon, answer = attempt_periods(journal, attempt)
    return _Source(
        attempt=attempt, table=saved.table, returns=saved.returns, horizon_days=horizon, answer_days=answer,
        start=start, end=end,
    )  # fmt: skip
