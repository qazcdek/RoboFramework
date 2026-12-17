"""학습 구간을 시간 순서의 네 토막으로 나누기.

@doc: knowledge/semantic/design/Models.md#122-표본이-적은-문제
"""

from dataclasses import dataclass
from itertools import pairwise

BLOCK_COUNT = 4


@dataclass(frozen=True, slots=True)
class TimeBlock:
    """멈출 때를 정하는 토막 하나와, 그 앞뒤를 띄우고 남은 배우는 날의 번호.

    @doc: knowledge/semantic/design/Models.md#122-표본이-적은-문제
    """

    learning: tuple[int, ...]
    stopping: tuple[int, ...]


def split_time_blocks(day_count: int, answer_days: int) -> tuple[TimeBlock, ...]:
    """날을 이른 순서의 네 토막으로 나눈다. 날이 모자라면 ValueError.

    @doc: knowledge/semantic/design/Models.md#122-표본이-적은-문제
    """
    needed = BLOCK_COUNT * answer_days
    if day_count < needed:
        raise ValueError(
            f"need at least {needed} training days with answers to stop early when an "
            f"answer takes {answer_days} days, got {day_count}; use longer training_days"
        )
    edges = [day_count * number // BLOCK_COUNT for number in range(BLOCK_COUNT + 1)]
    return tuple(
        TimeBlock(
            # 정답이 서로 겹치는 날을 배우면 멈출 때를 정하는 오차가 좋게 나온다.
            learning=(*range(first - answer_days), *range(stop + answer_days, day_count)),
            stopping=tuple(range(first, stop)),
        )
        for first, stop in pairwise(edges)
    )
