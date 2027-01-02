"""종목군, 통계량, 예측 대상의 기간 길이와 이름.

@doc: knowledge/semantic/design/Features.md#21-기간-길이와-이름
"""

UNIVERSE_SIZE = 200
MOMENTUM_DAYS = 126
RECENT_DAYS = 21
VOLATILITY_DAYS = 60
TRADING_VALUE_DAYS = 60
PREDICTION_DAYS = 20
# 한 주를 5거래일로 보고 바꾼 달력 날짜다.
PREDICTION_CALENDAR_DAYS = PREDICTION_DAYS * 7 // 5
MAX_STALE_DAYS = 20
MIN_DAILY_RETURNS = 40
# 식의 rank가 순위를 매기는 종목: 최근 60거래일의 평균 거래대금이 큰 200개.
RANK_SIZE = 200
RANK_DAYS = 60

FEATURE_WINDOW = (
    max(MOMENTUM_DAYS, RECENT_DAYS, VOLATILITY_DAYS, TRADING_VALUE_DAYS) + MAX_STALE_DAYS + 1
)

# 길이를 바꾸면 이름도 바뀌어, 옛 길이로 학습한 모델에 새 통계량이 들어가지 않는다.
MOMENTUM_FEATURE = f"return_{MOMENTUM_DAYS}d_skip_{RECENT_DAYS}d"
RECENT_RETURN_FEATURE = f"return_{RECENT_DAYS}d"
VOLATILITY_FEATURE = f"volatility_{VOLATILITY_DAYS}d"
TRADING_VALUE_FEATURE = f"trading_value_{TRADING_VALUE_DAYS}d"
FEATURE_NAMES = (
    MOMENTUM_FEATURE,
    RECENT_RETURN_FEATURE,
    VOLATILITY_FEATURE,
    TRADING_VALUE_FEATURE,
)
# 그날 종목군의 모든 종목에 같은 값으로 들어가는 통계량이다.
UNIVERSE_RETURN_FEATURE = f"universe_return_{MOMENTUM_DAYS}d"
RISK_FREE_FEATURE = f"risk_free_return_{PREDICTION_DAYS}d"
PREDICTION_NAME = f"forward_excess_return_{PREDICTION_DAYS}d"
RISK_PREMIUM_NAME = f"forward_risk_premium_{PREDICTION_DAYS}d"


def calendar_days(horizon_days: int) -> int:
    """거래일 수를 한 주 5거래일로 보고 바꾼 달력 날짜. 하루가 안 되는 몫은 버린다.

    @doc: knowledge/semantic/design/Features.md#85-필요한-변경
    """
    return horizon_days * 7 // 5


def risk_free_name(horizon_days: int) -> str:
    """예측 기간의 무위험 수익률 열의 이름.

    @doc: knowledge/semantic/design/Features.md#85-필요한-변경
    """
    return f"risk_free_return_{horizon_days}d"


def risk_premium_name(horizon_days: int) -> str:
    """무위험 수익률을 뺀 예측의 이름.

    @doc: knowledge/semantic/design/Features.md#85-필요한-변경
    """
    return f"forward_risk_premium_{horizon_days}d"


def require_day_counts(*values: object) -> None:
    """날 수가 모두 진짜 int인지 본다. 아니면 TypeError.

    int를 상속해 뺄셈을 바꾼 값을 받으면 "며칠 전"이 그날 뒤를 가리킬 수 있다.

    @doc: knowledge/semantic/design/Features.md#81-통계량
    """
    for value in values:
        if type(value) is not int:
            raise TypeError(f"a number of days must be int, got {type(value).__name__}")
