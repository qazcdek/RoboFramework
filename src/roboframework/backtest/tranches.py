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
        if self.count > self.horizon_days:
            raise ValueError(
                f"a horizon of {self.horizon_days} days cannot be split into "
                f"{self.count} tranches"
            )

    @property
    def step_days(self) -> int:
        """한 몫이 고른 뒤 다음 몫이 고를 때까지의 거래일 수."""
        return self.horizon_days // self.count

    @property
    def holding_days(self) -> int:
        """몫 하나가 다시 고르는 주기."""
        return self.step_days * self.count

    @property
    def offsets(self) -> tuple[int, ...]:
        """몫마다 고르는 날의 번호를 주기로 나눈 나머지."""
        return tuple(range(0, self.holding_days, self.step_days))

    def choice_days(self, trading_days: Sequence[date]) -> list[date]:
        """마지막 거래일까지 몫마다 마지막으로 고른 날. 이른 날부터다."""
        return sorted(
            find_choice_day(trading_days, self.holding_days, offset) for offset in self.offsets
        )
