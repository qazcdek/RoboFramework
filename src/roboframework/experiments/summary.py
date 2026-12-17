"""워크포워드 결과를 시도 기록에 적을 값으로 줄인다.

@doc: knowledge/semantic/design/Experiments.md#4-결과의-요약
"""

from dataclasses import asdict
from datetime import date

from roboframework.backtest import (
    FoldResult,
    PeriodResult,
    PredictionScore,
    WalkForwardResult,
)


def summarize(result: WalkForwardResult) -> dict[str, object]:
    """JSON으로 적을 수 있는 값만 남긴다. 날마다의 예측과 매매는 뺀다.

    @doc: knowledge/semantic/design/Experiments.md#4-결과의-요약
    """
    return {
        "split": _days(asdict(result.split)),
        "prediction_fingerprint": result.predictions.fingerprint,
        "comparison": _period(result.comparison),
        "whole": _period(result.whole),
        "folds": [_fold(fold) for fold in result.folds],
    }


def _period(period: PeriodResult | None) -> dict[str, object] | None:
    if period is None:
        return None
    backtest, references = period.backtest, period.references
    records = backtest.records
    return {
        "start": records[0].day.isoformat(),
        "end": records[-1].day.isoformat(),
        "adjusted_sharpe": period.adjusted_sharpe,
        "choice_count": period.choice_count,
        "total_return": float(records[-1].equity / backtest.initial_equity - 1),
        "index_return": float(records[-1].index_value / backtest.initial_index - 1),
        "metrics": asdict(backtest.metrics),
        "references": {
            "kospi": asdict(references.kospi),
            "equal_weight": asdict(references.equal_weight),
            "low_volatility": asdict(references.low_volatility),
        },
    }


def _fold(result: FoldResult) -> dict[str, object]:
    return {
        **_days(asdict(result.fold)),
        "training_day_count": result.training_day_count,
        "training": _score(result.training),
        "validation": _score(result.validation),
        "total_return": result.total_return,
        "index_return": result.index_return,
        "training_device": asdict(result.training_device),
        "inference_device": asdict(result.inference_device),
        "calibration": None
        if result.calibration is None
        else {**result.calibration.to_document(), "slope": result.calibration_slope},
        "base_universe_share": result.base_universe_share,
        "is_universe_changed": result.is_universe_changed,
        "kelly": None if result.kelly is None else [_days(asdict(item)) for item in result.kelly],
    }


def _score(score: PredictionScore) -> dict[str, object]:
    universe, selection = score.universe, score.selection
    return {
        "rank_correlation": score.correlation.mean,
        "error_ratio": None if universe is None else universe.ratio,
        "bias": None if universe is None else universe.bias,
        "selection": None
        if selection is None
        else {**asdict(selection), "gap": selection.gap},
    }


def _days(values: dict[str, object]) -> dict[str, object]:
    return {
        name: value.isoformat() if isinstance(value, date) else value
        for name, value in values.items()
    }
