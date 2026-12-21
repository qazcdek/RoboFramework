"""일 단위 백테스트와 성과 지표, 검증 구간과 홀드아웃 잠금.

@doc: knowledge/semantic/design/Backtest.md#2-패키지-구조
"""

from .alpha_screening import (
    ScreeningPeriod,
    ScreeningRun,
    alpha_columns,
    find_screening_period,
    required_indexes,
    run_screening,
)
from .base_universe import BASE_FEATURES, BASE_UNIVERSE
from .combination import (
    PairAgreement,
    PredictionAgreement,
    combine_predictions,
    compare_predictions,
)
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
from .kelly import KellyReference
from .market_data import (
    DailyMarketData,
    DailyQuote,
    LockedDataError,
    MissingIndexError,
    PastMarketData,
    estimate_share_factor,
)
from .metrics import (
    CostEffect,
    DailyRecord,
    PerformanceMetrics,
    compute_metrics,
    compute_yearly_metrics,
    daily_returns,
    excess_correlation,
    excess_returns,
    measure_costs,
)
from .model_strategy import ModelStrategy, PortfolioModelStrategy, strategy_feature_choices
from .portfolio_report import (
    daily_risk_free,
    describe_hyperparameter,
    instrument_key,
    make_daily_lines,
    make_recipe,
    make_report,
    portfolio_id,
    recent_correlation,
)
from .predictions import PredictedDay, PredictionTable, fingerprint_returns, predict_days
from .references import ReferencePerformance, References
from .research import ResearchSettings
from .runner import (
    Account,
    BacktestResult,
    HoldingStrategy,
    Strategy,
    UniverseCheck,
    check_universe,
    run_backtest,
    run_tranches,
)
from .scoring import PredictionScore, SelectionScore, UniverseScore
from .splits import (
    HoldoutSplit,
    WalkForwardFold,
    quarter_of,
    split_holdout,
    walk_forward,
)
from .strategy_comparison import (
    POLICY,
    ComparedPeriod,
    StrategyComparison,
    StrategyRun,
    compare_strategies,
    make_portfolio_strategies,
)
from .stored_data import MissingMarketDataError, StoredDailyMarketData, require_stored_indexes
from .tranches import TrancheSchedule
from .validation import (
    FoldResult,
    PeriodResult,
    PredictionRun,
    WalkForwardResult,
    run_predictions,
    run_walk_forward,
    train_final_model,
)

__all__ = [
    "BASE_FEATURES",
    "BASE_UNIVERSE",
    "POLICY",
    "Account",
    "BacktestResult",
    "ComparedPeriod",
    "CostEffect",
    "DailyMarketData",
    "DailyQuote",
    "DailyRecord",
    "FoldResult",
    "HoldingStrategy",
    "HoldoutAlreadyUsedError",
    "HoldoutAttempt",
    "HoldoutEvaluationError",
    "HoldoutEvaluator",
    "HoldoutLedger",
    "HoldoutLimitError",
    "HoldoutSplit",
    "HoldoutVerdict",
    "KellyReference",
    "LockedDataError",
    "MissingIndexError",
    "MissingMarketDataError",
    "ModelStrategy",
    "PairAgreement",
    "PastMarketData",
    "PerformanceMetrics",
    "PeriodResult",
    "PortfolioModelStrategy",
    "PredictedDay",
    "PredictionAgreement",
    "PredictionRun",
    "PredictionScore",
    "PredictionTable",
    "ReferencePerformance",
    "References",
    "ResearchSettings",
    "ScreeningPeriod",
    "ScreeningRun",
    "SelectionScore",
    "StoredDailyMarketData",
    "Strategy",
    "StrategyComparison",
    "StrategyRun",
    "TrancheSchedule",
    "UniverseCheck",
    "UniverseScore",
    "WalkForwardFold",
    "WalkForwardResult",
    "adjusted_sharpe",
    "alpha_columns",
    "chance_threshold",
    "check_universe",
    "combine_predictions",
    "compare_predictions",
    "compare_strategies",
    "compute_metrics",
    "compute_yearly_metrics",
    "daily_returns",
    "daily_risk_free",
    "describe_hyperparameter",
    "estimate_share_factor",
    "excess_correlation",
    "excess_returns",
    "find_screening_period",
    "required_indexes",
    "require_stored_indexes",
    "fingerprint_returns",
    "instrument_key",
    "make_daily_lines",
    "make_portfolio_strategies",
    "make_recipe",
    "make_report",
    "measure_costs",
    "portfolio_id",
    "predict_days",
    "quarter_of",
    "recent_correlation",
    "run_backtest",
    "run_benchmark",
    "run_predictions",
    "run_screening",
    "run_tranches",
    "run_walk_forward",
    "split_holdout",
    "strategy_feature_choices",
    "train_final_model",
    "walk_forward",
]
