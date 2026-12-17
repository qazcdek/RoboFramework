"""일 단위 백테스트와 성과 지표, 검증 구간과 홀드아웃 잠금.

@doc: knowledge/semantic/design/Backtest.md#2-패키지-구조
"""

from .comparison import adjusted_sharpe, chance_threshold, run_benchmark
from .holdout import (
    HoldoutAlreadyUsedError,
    HoldoutAttempt,
    HoldoutEvaluationError,
    HoldoutEvaluator,
    HoldoutLedger,
    HoldoutLimitError,
    HoldoutVerdict,
)
from .market_data import (
    DailyMarketData,
    DailyQuote,
    LockedDataError,
    PastMarketData,
    estimate_share_factor,
)
from .metrics import (
    DailyRecord,
    PerformanceMetrics,
    compute_metrics,
    compute_yearly_metrics,
    daily_returns,
    excess_correlation,
    excess_returns,
)
from .model_strategy import ModelStrategy
from .predictions import PredictedDay, PredictionTable, predict_days
from .references import ReferencePerformance, References
from .research import ResearchSettings
from .runner import (
    BacktestResult,
    Strategy,
    UniverseCheck,
    check_universe,
    run_backtest,
)
from .scoring import PredictionScore, SelectionScore, UniverseScore
from .splits import (
    HoldoutSplit,
    WalkForwardFold,
    quarter_of,
    split_holdout,
    walk_forward,
)
from .stored_data import MissingMarketDataError, StoredDailyMarketData
from .validation import (
    FoldResult,
    PeriodResult,
    WalkForwardResult,
    run_walk_forward,
    train_final_model,
)

__all__ = [
    "BacktestResult",
    "DailyMarketData",
    "DailyQuote",
    "DailyRecord",
    "FoldResult",
    "HoldoutAlreadyUsedError",
    "HoldoutAttempt",
    "HoldoutEvaluationError",
    "HoldoutEvaluator",
    "HoldoutLedger",
    "HoldoutLimitError",
    "HoldoutSplit",
    "HoldoutVerdict",
    "LockedDataError",
    "MissingMarketDataError",
    "ModelStrategy",
    "PastMarketData",
    "PerformanceMetrics",
    "PeriodResult",
    "PredictedDay",
    "PredictionScore",
    "PredictionTable",
    "ReferencePerformance",
    "References",
    "ResearchSettings",
    "SelectionScore",
    "StoredDailyMarketData",
    "Strategy",
    "UniverseCheck",
    "UniverseScore",
    "WalkForwardFold",
    "WalkForwardResult",
    "adjusted_sharpe",
    "chance_threshold",
    "check_universe",
    "compute_metrics",
    "compute_yearly_metrics",
    "daily_returns",
    "estimate_share_factor",
    "excess_correlation",
    "excess_returns",
    "predict_days",
    "quarter_of",
    "run_backtest",
    "run_benchmark",
    "run_walk_forward",
    "split_holdout",
    "train_final_model",
    "walk_forward",
]
