"""홀드아웃 경계와 워크포워드 구간을 거래일로 나눈다.

@doc: knowledge/semantic/design/Backtest.md#6-검증-구간
"""

from bisect import bisect_left
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date

from .market_data import require_day, require_trading_days

# 마지막 20%를 잠근다.
_HOLDOUT_DIVISOR = 5
# 홀드아웃의 20%를 세는 첫날. 그 앞의 날(2016~2019)은 1층의 확인 구간이라 경계 계산에 넣지 않는다.
# @doc: knowledge/semantic/design/Backtest.md#61-홀드아웃-경계
HOLDOUT_COUNT_FROM = date(2020, 1, 2)


@dataclass(frozen=True, slots=True, kw_only=True)
class HoldoutSplit:
    """진화에 여는 구간과 잠그는 구간의 경계(양 끝 포함).

    @doc: knowledge/semantic/design/Backtest.md#61-홀드아웃-경계
    """

    open_start: date
    open_end: date
    holdout_start: date
    holdout_end: date
    gap_days: int

    def __post_init__(self) -> None:
        for name in ("open_start", "open_end", "holdout_start", "holdout_end"):
            require_day(getattr(self, name), name)
        if not self.open_start <= self.open_end < self.holdout_start <= self.holdout_end:
            raise ValueError("split days must be in order open < holdout")
        require_length(self.gap_days, "gap_days")


@dataclass(frozen=True, slots=True, kw_only=True)
class WalkForwardFold:
    """워크포워드의 학습 구간과 검증 구간 한 쌍(양 끝 포함).

    @doc: knowledge/semantic/design/Backtest.md#62-워크포워드
    """

    training_start: date
    training_end: date
    validation_start: date
    validation_end: date


def split_holdout(
    trading_days: Sequence[date], *, as_of: date, gap_days: int
) -> HoldoutSplit:
    """지난 분기까지의 거래일에서 마지막 20%를 잠그고 간격을 뗀다.

    @doc: knowledge/semantic/design/Backtest.md#61-홀드아웃-경계
    """
    require_trading_days(trading_days)
    require_day(as_of, "as_of")
    require_length(gap_days, "gap_days")
    quarter_start = date(as_of.year, (as_of.month - 1) // 3 * 3 + 1, 1)
    days = trading_days[: bisect_left(trading_days, quarter_start)]
    # 2020-01-02 앞의 날은 세지 않는다. 시세의 첫날에 따라 같은 분기의 경계가 달라지지 않게 한다.
    # 그날부터의 날이 없는 가짜 자료는 모두 센다.
    counted = len(days) - bisect_left(days, HOLDOUT_COUNT_FROM) or len(days)
    # 나머지가 있으면 올려, 잠그는 구간이 20%보다 짧아지지 않게 한다.
    holdout_count = -(-counted // _HOLDOUT_DIVISOR)
    open_count = len(days) - holdout_count - gap_days
    if open_count < 1:
        raise ValueError(
            f"{len(days)} trading days before {quarter_start} leave no open period "
            f"with a gap of {gap_days} days"
        )
    return HoldoutSplit(
        open_start=days[0],
        open_end=days[open_count - 1],
        holdout_start=days[-holdout_count],
        holdout_end=days[-1],
        gap_days=gap_days,
    )


def quarter_of(day: date) -> str:
    """홀드아웃 경계가 바뀌지 않는 분기의 이름. 예: 2026Q4.

    @doc: knowledge/semantic/design/Backtest.md#61-홀드아웃-경계
    """
    return f"{day.year}Q{(day.month - 1) // 3 + 1}"


def walk_forward(
    trading_days: Sequence[date], *, training_days: int, validation_days: int, gap_days: int
) -> tuple[WalkForwardFold, ...]:
    """거래일을 검증 구간이 이어지는 학습·검증 쌍으로 나눈다.

    @doc: knowledge/semantic/design/Backtest.md#62-워크포워드
    """
    require_trading_days(trading_days)
    require_length(training_days, "training_days")
    require_length(validation_days, "validation_days")
    require_length(gap_days, "gap_days")
    spare = len(trading_days) - (training_days + gap_days + validation_days)
    if spare < 0:
        raise ValueError(f"{len(trading_days)} trading days are too short for one fold")
    folds = []
    for first in range(spare % validation_days, spare + 1, validation_days):
        validation = first + training_days + gap_days
        folds.append(
            WalkForwardFold(
                training_start=trading_days[first],
                training_end=trading_days[first + training_days - 1],
                validation_start=trading_days[validation],
                validation_end=trading_days[validation + validation_days - 1],
            )
        )
    return tuple(folds)


def require_length(value: object, name: str) -> None:
    """거래일 수가 1 이상인 정수인지 검사한다.

    @doc: knowledge/semantic/design/Backtest.md#6-검증-구간
    """
    # bool은 int의 하위 클래스라서 따로 막아야 참·거짓이 길이로 섞이지 않는다.
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError(f"{name} must be int, got {type(value).__name__}")
    if value < 1:
        raise ValueError(f"{name} must be at least 1, got {value}")
