"""투자 모델의 추상 클래스, 입출력 값, 설명서.

@doc: knowledge/semantic/design/Models.md#2-패키지-구조
"""

from .architecture import (
    AcceleratedArchitecture,
    Architecture,
    FittedModel,
    choose_architecture_device,
)
from .base import ModelError, PredictionModel, TradingPolicy
from .boosted_trees import BoostedTrees, BoostedTreesFit
from .calibration import (
    Calibration,
    CalibrationError,
    MarketShare,
    StockShare,
    compare_errors,
    measure_slope,
)
from .devices import Device, DeviceError, DeviceUse, Library, choose_device
from .experiment import (
    Experiment,
    ExperimentError,
    experiment_from_json,
    experiment_to_json,
    read_experiment,
    write_experiment,
)
from .experiment_folder import load_experiment_model, save_experiment_model
from .experiment_model import (
    ExperimentModel,
    compute_experiment_features,
    compute_experiment_future_returns,
    train_experiment,
)
from .hyperparameters import (
    ChoiceHyperparameter,
    Hyperparameter,
    RangeHyperparameter,
    Rebalance,
    UncalibratedUse,
)
from .homework import (
    CatalogAlpha,
    PastAlpha,
    ProposedAlpha,
    ProposedVariant,
    alpha_catalog,
    alpha_key,
    propose_alphas,
    propose_variants,
)
from .manifest import (
    DataRequirement,
    Evaluation,
    EvaluationSplit,
    HoldingPeriod,
    ModelKind,
    ModelManifest,
    Period,
)
from .manifest_json import (
    ManifestFormatError,
    manifest_from_json,
    manifest_to_json,
    read_manifest,
    write_manifest,
)
from .model_folder import ModelFileError, load_model, save_model
from .part_checks import PartCheckError, add_part, check_part
from .portfolio import (
    DecisionReason,
    ForecastErrors,
    HeldWeights,
    Moving,
    PortfolioDecision,
    PortfolioInputs,
    PortfolioStrategy,
    TradeCosts,
    TradingPolicyStrategy,
)
from .portfolio_strategies import (
    CostAwareTopEqualStrategy,
    ForecastSizeWeightStrategy,
    LowVolatilityStrategy,
    MarketWideStrategy,
    capped_shares,
)
from .rank_architectures import RankLinear, RankLinearFit, RankLinearWithAverage
from .rank_linear import UNMEASURED_CONFIDENCE, RankLinearModel
from .risk_premium import RiskPremiumModel
from .screening import (
    CandidateResult,
    Comparison,
    DailyMean,
    PairLine,
    Screening,
    TwistedCorrelation,
    daily_mean,
    explore_candidates,
    required_z,
    screen_alphas,
)
from .small_cnn import SmallCnn, SmallCnnFit
from .top_equal import TopEqualWeightPolicy
from .training import (
    RankCorrelation,
    correlate_predictions,
    measure_rank_correlation,
    measure_universe_return_error,
    train_rank_linear_model,
    train_risk_premium_model,
)
from .universe_return import UniverseReturnError, UniverseReturnFit
from .values import Forecast, Observation, Prediction, TargetWeights

__all__ = [
    "UNMEASURED_CONFIDENCE",
    "AcceleratedArchitecture",
    "Architecture",
    "BoostedTrees",
    "BoostedTreesFit",
    "Calibration",
    "CalibrationError",
    "CandidateResult",
    "CatalogAlpha",
    "ChoiceHyperparameter",
    "Comparison",
    "CostAwareTopEqualStrategy",
    "DailyMean",
    "DataRequirement",
    "DecisionReason",
    "Device",
    "DeviceError",
    "DeviceUse",
    "Evaluation",
    "EvaluationSplit",
    "Experiment",
    "ExperimentError",
    "ExperimentModel",
    "FittedModel",
    "Forecast",
    "ForecastErrors",
    "ForecastSizeWeightStrategy",
    "HeldWeights",
    "HoldingPeriod",
    "Hyperparameter",
    "Library",
    "LowVolatilityStrategy",
    "ManifestFormatError",
    "MarketShare",
    "MarketWideStrategy",
    "ModelError",
    "ModelFileError",
    "ModelKind",
    "ModelManifest",
    "Moving",
    "Observation",
    "PairLine",
    "PartCheckError",
    "PastAlpha",
    "Period",
    "PortfolioDecision",
    "PortfolioInputs",
    "PortfolioStrategy",
    "Prediction",
    "PredictionModel",
    "ProposedAlpha",
    "ProposedVariant",
    "RangeHyperparameter",
    "RankCorrelation",
    "RankLinear",
    "RankLinearFit",
    "RankLinearModel",
    "RankLinearWithAverage",
    "Rebalance",
    "RiskPremiumModel",
    "Screening",
    "SmallCnn",
    "SmallCnnFit",
    "StockShare",
    "TargetWeights",
    "TopEqualWeightPolicy",
    "TradeCosts",
    "TradingPolicy",
    "TradingPolicyStrategy",
    "TwistedCorrelation",
    "UncalibratedUse",
    "UniverseReturnError",
    "UniverseReturnFit",
    "add_part",
    "alpha_catalog",
    "alpha_key",
    "capped_shares",
    "check_part",
    "choose_architecture_device",
    "choose_device",
    "compare_errors",
    "compute_experiment_features",
    "compute_experiment_future_returns",
    "correlate_predictions",
    "daily_mean",
    "experiment_from_json",
    "experiment_to_json",
    "explore_candidates",
    "load_experiment_model",
    "load_model",
    "manifest_from_json",
    "manifest_to_json",
    "measure_rank_correlation",
    "measure_slope",
    "measure_universe_return_error",
    "propose_alphas",
    "propose_variants",
    "read_experiment",
    "read_manifest",
    "required_z",
    "save_experiment_model",
    "save_model",
    "screen_alphas",
    "train_experiment",
    "train_rank_linear_model",
    "train_risk_premium_model",
    "write_experiment",
    "write_manifest",
]
