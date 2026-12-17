"""일봉에서 종목군과 통계량을 계산한다.

미래 자료를 쓰는 예측 대상은 여기서 내보내지 않고 roboframework.features.future에만 둔다.

@doc: knowledge/semantic/design/Features.md#2-패키지-구조
"""

from .past import compute_features
from .series import DailySeries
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
    "DailySeries",
    "compute_features",
]
