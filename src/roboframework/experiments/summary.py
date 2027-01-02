"""워크포워드 결과를 시도 기록에 적을 값으로 줄인다.

@doc: knowledge/semantic/design/Experiments.md#4-결과의-요약
"""

from collections.abc import Sequence
from dataclasses import asdict
from datetime import date

from roboframework.backtest import (
    POLICY,
    ComparedPeriod,
    FoldResult,
    PeriodResult,
    PredictionAgreement,
    PredictionRun,
    PredictionScore,
    PredictionTable,
    StrategyComparison,
    StrategyRun,
    WalkForwardResult,
    delisting_document,
    fingerprint_returns,
)

from .prediction_file import DailyValues


def summarize(result: WalkForwardResult) -> dict[str, object]:
    """JSON으로 적을 수 있는 값만 남긴다. 날마다의 예측과 매매는 뺀다.

    @doc: knowledge/semantic/design/Experiments.md#4-결과의-요약
    """
    return {
        "split": _days(asdict(result.split)),
        "prediction_fingerprint": result.predictions.fingerprint,
        "return_fingerprint": fingerprint_returns(result.returns),
        "comparison": _period(result.comparison),
        "whole": _period(result.whole),
        "folds": [_fold(fold) for fold in result.folds],
    }


def summarize_predictions(
    run: PredictionRun, predictions: PredictionTable, returns: DailyValues
) -> dict[str, object]:
    """학습 없이 예측 표만으로 실행한 결과. 구간마다의 값은 없다.

    @doc: knowledge/semantic/design/Experiments.md#4-결과의-요약
    """
    return {
        "split": _days(asdict(run.split)),
        "prediction_fingerprint": predictions.fingerprint,
        "return_fingerprint": fingerprint_returns(returns),
        "comparison": _period(run.comparison),
        "whole": _period(run.whole),
        "folds": [],
    }


def summarize_agreement(
    agreement: PredictionAgreement, numbers: Sequence[int]
) -> dict[str, object]:
    """견준 값에 시도 번호를 붙인다.

    @doc: knowledge/semantic/design/Experiments.md#4-결과의-요약
    """
    return {
        "day_count": agreement.day_count,
        "shared_universe": agreement.shared_universe,
        "members": [
            {"number": number, "rank_correlation": value}
            for number, value in zip(numbers, agreement.rank_correlations, strict=True)
        ],
        "pairs": [
            {
                "numbers": [numbers[pair.first], numbers[pair.second]],
                "prediction_correlation": pair.prediction_correlation,
                "co_movement": pair.co_movement,
            }
            for pair in agreement.pairs
        ],
    }


def summarize_strategies(comparison: StrategyComparison, name: str) -> dict[str, object]:
    """전략 시도 하나의 결과: 같은 예측으로 돌린 지금 정책과 그 전략, 그 전략의 명세.

    구간마다의 값이 없고 순위에 서지 않으므로 `comparison`과 `whole`은 비운다.

    @doc: knowledge/semantic/design/Experiments.md#4-결과의-요약
    """
    return {
        "split": _days(asdict(comparison.split)),
        "comparison": None,
        "whole": None,
        "folds": [],
        "strategies": {
            "comparison": _compared(comparison.comparison, name),
            "whole": _compared(comparison.whole, name),
        },
        "report": comparison.reports[name],
        "policy_report": comparison.reports[POLICY],
    }


def _compared(period: ComparedPeriod, name: str) -> dict[str, object]:
    return {
        "start": period.start.isoformat(),
        "end": period.end.isoformat(),
        "policy": _run(period.runs[POLICY]),
        "strategy": _run(period.runs[name]),
    }


def _run(run: StrategyRun) -> dict[str, object]:
    backtest = run.backtest
    records = backtest.records
    return {
        "adjusted_sharpe": run.adjusted_sharpe,
        **asdict(run.costs),
        "blocked_buy_count": backtest.blocked_buy_count,
        "blocked_sell_count": backtest.blocked_sell_count,
        "index_return": float(records[-1].index_value / backtest.initial_index - 1),
        "metrics": asdict(backtest.metrics),
        "fills": None if run.fills is None else run.fills.to_document(),
        # 폐지 셈의 값은 있을 때만 넣어, 없으면 그 전의 기록과 같다.
        **delisting_document(backtest),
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
        **asdict(period.costs),
        "blocked_buy_count": backtest.blocked_buy_count,
        "blocked_sell_count": backtest.blocked_sell_count,
        "index_return": float(records[-1].index_value / backtest.initial_index - 1),
        "metrics": asdict(backtest.metrics),
        "references": {
            "kospi": asdict(references.kospi),
            "equal_weight": asdict(references.equal_weight),
            "low_volatility": asdict(references.low_volatility),
        },
        "fills": None if period.fills is None else period.fills.to_document(),
        **delisting_document(backtest),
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
