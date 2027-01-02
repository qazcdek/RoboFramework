"""일봉에서 종목군과 통계량을 계산한다.

미래 자료를 쓰는 예측 대상은 여기서 내보내지 않고 roboframework.features.future에만 둔다.

@doc: knowledge/semantic/design/Features.md#2-패키지-구조
"""

from . import builtin_parts as _builtin_parts  # 가져오는 것만으로 부품이 등록된다.
from . import regime_parts as _regime_parts  # 가져오는 것만으로 부품이 등록된다.
# 베타는 등록의 마지막에 둔다. 앞의 부품의 차례와 목록을 바꾸지 않기 위해서다.
from . import beta_parts as _beta_parts  # noqa: E402, I001
# 분기 재무(12.8)는 베타 뒤에 둔다. 같은 까닭이다.
from . import fundamental_parts as _fundamental_parts  # noqa: E402, I001
from .formula_text import Formula, FormulaError, parse_formula
from .history import StockHistory
from .parts import (
    DataKind,
    Feature,
    FittedFeature,
    Parameters,
    ParameterSpec,
    Part,
    PartChoice,
    PartKind,
    SequenceFeature,
    StockFeature,
    TablePart,
    Target,
    UniverseFeature,
    UniverseRule,
    find_part,
    register_part,
)
from .pairs import PairForm, daily_slope, pair_values, standard_ranks
from .past import compute_features
from .selected import compute_selected_features, universe_candidates
from .sequence import FeatureValue, FloatSequence
from .series import DailySeries
from .table import Column, ColumnScope, ExampleDay, FeatureDay, TrainingExamples
from .tool_columns import (
    ToolColumn,
    ToolColumnDay,
    ToolColumnError,
    ToolColumnInfo,
    ToolColumnTooLarge,
    read_tool_column,
    read_tool_columns,
    required_tool_columns,
    write_tool_column,
)
from .windows import (
    FEATURE_NAMES,
    FEATURE_WINDOW,
    MAX_STALE_DAYS,
    MIN_DAILY_RETURNS,
    MOMENTUM_DAYS,
    MOMENTUM_FEATURE,
    PREDICTION_CALENDAR_DAYS,
    PREDICTION_DAYS,
    PREDICTION_NAME,
    RECENT_DAYS,
    RECENT_RETURN_FEATURE,
    RISK_FREE_FEATURE,
    RISK_PREMIUM_NAME,
    TRADING_VALUE_DAYS,
    TRADING_VALUE_FEATURE,
    UNIVERSE_RETURN_FEATURE,
    UNIVERSE_SIZE,
    VOLATILITY_DAYS,
    VOLATILITY_FEATURE,
    calendar_days,
    risk_free_name,
    risk_premium_name,
)

__all__ = [
    "FEATURE_NAMES",
    "FEATURE_WINDOW",
    "MAX_STALE_DAYS",
    "MIN_DAILY_RETURNS",
    "MOMENTUM_DAYS",
    "MOMENTUM_FEATURE",
    "PREDICTION_CALENDAR_DAYS",
    "PREDICTION_DAYS",
    "PREDICTION_NAME",
    "RECENT_DAYS",
    "RECENT_RETURN_FEATURE",
    "RISK_FREE_FEATURE",
    "RISK_PREMIUM_NAME",
    "TRADING_VALUE_DAYS",
    "TRADING_VALUE_FEATURE",
    "UNIVERSE_RETURN_FEATURE",
    "UNIVERSE_SIZE",
    "VOLATILITY_DAYS",
    "VOLATILITY_FEATURE",
    "Column",
    "ColumnScope",
    "DailySeries",
    "DataKind",
    "ExampleDay",
    "Feature",
    "FeatureDay",
    "FeatureValue",
    "FittedFeature",
    "FloatSequence",
    "Formula",
    "FormulaError",
    "PairForm",
    "ParameterSpec",
    "Parameters",
    "Part",
    "PartChoice",
    "PartKind",
    "SequenceFeature",
    "StockFeature",
    "StockHistory",
    "TablePart",
    "Target",
    "ToolColumn",
    "ToolColumnDay",
    "ToolColumnError",
    "ToolColumnInfo",
    "ToolColumnTooLarge",
    "TrainingExamples",
    "UniverseFeature",
    "UniverseRule",
    "calendar_days",
    "compute_features",
    "compute_selected_features",
    "daily_slope",
    "find_part",
    "pair_values",
    "parse_formula",
    "read_tool_column",
    "read_tool_columns",
    "register_part",
    "required_tool_columns",
    "risk_free_name",
    "risk_premium_name",
    "standard_ranks",
    "universe_candidates",
    "write_tool_column",
]
