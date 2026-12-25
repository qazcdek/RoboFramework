"""강화학습에 쓰는 지수 평균: 과거 평균을 0 쪽으로 당긴 규칙 하나.

당기는 정도는 정한 날(기본 2021-01-01) 앞의 종가로만 고르고, 늘 0%보다 나아지지 않으면 0을 쓴다.
명령은 `python -m roboframework.models.index_baseline`이다.

@doc: knowledge/semantic/design/Models.md#168-강화학습에-쓰는-지수-평균
"""

import argparse
import datetime
import json
import math
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .index_forecast import (
    HOLDOUT_START,
    HORIZONS,
    IndexForecast,
    IndexForecaster,
    PeekingError,
    _require_horizons,
    baseline_std,
    evaluate_forecasters,
    format_table,
    read_closes,
    require_before_holdout,
)

# 당기는 정도를 고르는 데 쓰는 자료의 끝(이 날 앞만 쓴다).
# @doc: knowledge/semantic/design/Models.md#168-강화학습에-쓰는-지수-평균
SHRINK_CUTOFF = datetime.date(2021, 1, 1)
# 당기는 정도의 후보: 0, 0.1, …, 1.0.
# @doc: knowledge/semantic/design/Models.md#168-강화학습에-쓰는-지수-평균
SHRINK_GRID = tuple(round(0.1 * step, 1) for step in range(11))
_SKIP = 252


def _returns(closes: Sequence[float]) -> list[float]:
    return [math.log(later / earlier) for earlier, later in zip(closes, closes[1:], strict=False)]


class ShrunkHistoryMeanForecaster(IndexForecaster):
    """그날까지 모든 하루 로그 수익률의 평균 × weight × h. 표준편차는 견줄 대상 셋과 같다.

    @doc: knowledge/semantic/design/Models.md#168-강화학습에-쓰는-지수-평균
    """

    name = "history_mean_shrunk"

    def __init__(self, weight: float) -> None:
        if isinstance(weight, bool) or not isinstance(weight, int | float) or not 0 <= weight <= 1:
            raise ValueError(f"weight must be between 0 and 1, got {weight!r}")
        self.weight = float(weight)

    def _forecast_many(
        self, histories: Sequence[tuple[float, ...]], horizons: tuple[int, ...]
    ) -> list[dict[int, IndexForecast]]:
        results = []
        for history in histories:
            returns = _returns(history)
            mean = self.weight * (math.fsum(returns) / len(returns) if returns else 0.0)
            spread = baseline_std(returns)
            results.append({h: IndexForecast(mean=mean * h, std=spread * math.sqrt(h)) for h in horizons})
        return results


@dataclass(frozen=True, slots=True, kw_only=True)
class ShrinkChoice:
    """고른 당기는 정도와 후보마다의 점수(기간마다 MSE(w) ÷ MSE(늘 0%)의 평균).

    @doc: knowledge/semantic/design/Models.md#168-강화학습에-쓰는-지수-평균
    """

    weight: float
    scores: tuple[tuple[float, float], ...]
    cutoff: datetime.date
    last_day: datetime.date | None
    days: int
    note: str = ""

    def to_json(self) -> dict[str, Any]:
        """JSON에 쓸 값."""
        return {
            "weight": self.weight,
            "scores": [{"weight": w, "score": None if math.isinf(v) else v} for w, v in self.scores],
            "cutoff": self.cutoff.isoformat(),
            "last_day": None if self.last_day is None else self.last_day.isoformat(),
            "days": self.days,
            "note": self.note,
        }


def choose_shrink(
    days: Sequence[datetime.date],
    closes: Sequence[float],
    *,
    cutoff: datetime.date = SHRINK_CUTOFF,
    skip: int = _SKIP,
    horizons: Sequence[int] = HORIZONS,
    grid: Sequence[float] = SHRINK_GRID,
) -> ShrinkChoice:
    """cutoff 앞의 종가만으로 당기는 정도를 고른다. 같으면 작은 쪽, 늘 0%보다 나아지지 않으면 0.

    앞의 skip거래일을 뺀 날마다 예측하고, 정답이 cutoff 앞에 있는 날만 잰다.

    @doc: knowledge/semantic/design/Models.md#168-강화학습에-쓰는-지수-평균
    """
    wanted = _require_horizons(horizons)
    if len(days) != len(closes):
        raise ValueError("days and closes must have the same length")
    if not grid or any(not 0 <= w <= 1 for w in grid):
        raise ValueError("grid must hold weights between 0 and 1")
    kept = [float(close) for day, close in zip(days, closes, strict=True) if day < cutoff]
    last_day = max((day for day in days if day < cutoff), default=None)
    returns = _returns(kept)
    prefix = [0.0]
    for value in returns:
        prefix.append(prefix[-1] + value)
    ordered = sorted(set(float(w) for w in grid))
    sums = {w: {h: 0.0 for h in wanted} for w in ordered}
    zero = {h: 0.0 for h in wanted}
    counted = 0
    for index in range(max(skip, 1), len(kept)):
        mean = prefix[index] / index  # 그날까지의 수익률 index개의 평균
        used = False
        for horizon in wanted:
            if index + horizon >= len(kept):
                continue
            used = True
            actual = math.log(kept[index + horizon] / kept[index])
            zero[horizon] += actual * actual
            for w in ordered:
                sums[w][horizon] += (actual - w * mean * horizon) ** 2
        counted += used
    if counted == 0 or any(zero[h] <= 0 for h in wanted):
        return ShrinkChoice(
            weight=0.0, scores=(), cutoff=cutoff, last_day=last_day, days=counted,
            note="not enough days before the cutoff; using 0",
        )
    scores = tuple((w, math.fsum(sums[w][h] / zero[h] for h in wanted) / len(wanted)) for w in ordered)
    best_weight, best_score = min(scores, key=lambda item: (item[1], item[0]))
    note = ""
    if not best_score < 1.0 - 1e-12:
        best_weight, note = 0.0, "no improvement over always 0% before the cutoff; using 0"
    return ShrinkChoice(
        weight=best_weight, scores=scores, cutoff=cutoff, last_day=last_day, days=counted, note=note
    )


def check_cutoff(cutoff: datetime.date, start: datetime.date) -> None:
    """고르기의 끝(cutoff)이 홀드아웃에 닿거나 재는 첫날(start)보다 늦으면 ValueError.

    그래야 홀드아웃의 종가나 재는 구간의 종가로 당기는 정도를 고르지 않는다.

    @doc: knowledge/semantic/design/Models.md#168-강화학습에-쓰는-지수-평균
    """
    if cutoff > HOLDOUT_START:
        raise ValueError(f"cutoff {cutoff} reaches the holdout starting {HOLDOUT_START}")
    if cutoff > start:
        raise ValueError(f"cutoff {cutoff} is after the first measured day {start}; choose with earlier days only")


def _date(text: str) -> datetime.date:
    try:
        return datetime.date.fromisoformat(text)
    except ValueError as error:
        raise argparse.ArgumentTypeError(f"not a date: {text}") from error


def _parse(arguments: Sequence[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="python -m roboframework.models.index_baseline")
    parser.add_argument("--closes", type=Path, required=True)
    parser.add_argument("--end", type=_date, required=True)
    parser.add_argument("--cutoff", type=_date, default=SHRINK_CUTOFF)
    parser.add_argument("--skip", type=int, default=_SKIP)
    parser.add_argument("--start", type=_date, default=None)
    parser.add_argument("--every", type=int, default=1)
    parser.add_argument("--output", type=Path, default=None)
    return parser.parse_args(arguments)


def main(arguments: Sequence[str] | None = None) -> int:
    """명령. 홀드아웃에 닿거나 입력이 틀리면 2, 엿보기 검사에 걸리면 3으로 끝낸다.

    @doc: knowledge/semantic/design/Models.md#168-강화학습에-쓰는-지수-평균
    """
    options = _parse(arguments)
    try:
        require_before_holdout(options.end)
        start = options.start if options.start is not None else options.cutoff
        check_cutoff(options.cutoff, start)
        days, closes = read_closes(options.closes)
        # 끝 날짜 뒤의 종가는 고르기에도 넘기지 않는다.
        kept = [(day, close) for day, close in zip(days, closes, strict=True) if day <= options.end]
        choice = choose_shrink(
            [day for day, _ in kept], [close for _, close in kept], cutoff=options.cutoff, skip=options.skip
        )
        evaluation = evaluate_forecasters(
            days,
            closes,
            [ShrunkHistoryMeanForecaster(choice.weight)],
            end=options.end,
            start=start,
            skip=options.skip,
            every=options.every,
        )
    except PeekingError as error:
        print(f"error: {error}", file=sys.stderr)
        return 3
    except (ValueError, TypeError, OSError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 2
    print(f"weight={choice.weight:g} cutoff={choice.cutoff} last_day={choice.last_day} days={choice.days}")
    if choice.note:
        print(f"note: {choice.note}")
    print(format_table(evaluation))
    if options.output is not None:
        document = evaluation.to_json()
        document["shrink"] = choice.to_json()
        options.output.write_text(json.dumps(document, ensure_ascii=False, indent=2) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
