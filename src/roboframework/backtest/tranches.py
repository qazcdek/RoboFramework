"""돈을 몇 몫으로 나눠 서로 다른 날에 고르는 일정.

@doc: knowledge/semantic/design/Backtest.md#56-몫으로-나눈-매매
"""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date

from .model_strategy import find_choice_day
from .splits import require_length


@dataclass(frozen=True, slots=True, kw_only=True)
class TrancheSchedule:
    """예측 기간 동안 몫들이 같은 간격으로 하나씩 다시 고르는 날.

    @doc: knowledge/semantic/design/Backtest.md#56-몫으로-나눈-매매
    """

    horizon_days: int
    count: int

    def __post_init__(self) -> None:
        require_length(self.horizon_days, "horizon_days")
        require_length(self.count, "count")
        if self.horizon_days % self.count:
            raise ValueError(
                f"a horizon of {self.horizon_days} days cannot be split evenly into "
                f"{self.count} tranches"
            )

    @classmethod
    def at_least(cls, horizon_days: int, count: int) -> "TrancheSchedule":
        """예측 기간을 나누어떨어지게 하는, count 이상의 가장 적은 몫. 기간이 더 짧으면 날마다 하나다."""
        require_length(horizon_days, "horizon_days")
        require_length(count, "count")
        exact = next(
            (number for number in range(count, horizon_days) if horizon_days % number == 0),
            horizon_days,
        )
        return cls(horizon_days=horizon_days, count=exact)

    @property
    def step_days(self) -> int:
        """한 몫이 고른 뒤 다음 몫이 고를 때까지의 거래일 수."""
        return self.horizon_days // self.count

    @property
    def offsets(self) -> tuple[int, ...]:
        """몫마다 고르는 날의 번호를 예측 기간으로 나눈 나머지."""
        return tuple(range(0, self.horizon_days, self.step_days))

    def choice_days(self, trading_days: Sequence[date]) -> list[date]:
        """마지막 거래일까지 몫마다 마지막으로 고른 날. 이른 날부터다."""
        return sorted(
            find_choice_day(trading_days, self.horizon_days, offset) for offset in self.offsets
        )
