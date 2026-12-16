"""일 단위 백테스트와 성과 지표, 검증 구간과 홀드아웃 잠금.

@doc: knowledge/semantic/design/Backtest.md#2-패키지-구조
"""

from .holdout import (
    HoldoutAlreadyUsedError,
    HoldoutAttempt,
    HoldoutEvaluationError,
    HoldoutEvaluator,
    HoldoutLedger,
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
    excess_correlation,
    excess_returns,
)
from .model_strategy import ModelStrategy
from .runner import (
    BacktestResult,
    Strategy,
    UniverseCheck,
    check_universe,
    run_backtest,
)
from .splits import (
    HoldoutSplit,
    WalkForwardFold,
    split_holdout,
    walk_forward,
)
from .stored_data import MissingMarketDataError, StoredDailyMarketData
from .validation import FoldResult, TrainModel, WalkForwardResult, run_walk_forward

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
    "HoldoutSplit",
    "HoldoutVerdict",
    "LockedDataError",
    "MissingMarketDataError",
    "ModelStrategy",
    "PastMarketData",
    "PerformanceMetrics",
    "StoredDailyMarketData",
    "Strategy",
    "TrainModel",
    "UniverseCheck",
    "WalkForwardFold",
    "WalkForwardResult",
    "check_universe",
    "compute_metrics",
    "compute_yearly_metrics",
    "estimate_share_factor",
    "excess_correlation",
    "excess_returns",
    "run_backtest",
    "run_walk_forward",
    "split_holdout",
    "walk_forward",
]
