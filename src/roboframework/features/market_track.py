"""종목 사이의 순위가 든 식을 시장 전체의 자료로 계산한다.

@doc: knowledge/semantic/design/Features.md#96-종목-사이의-순위
"""

import heapq
import math
from array import array
from bisect import bisect_left, bisect_right
from collections import OrderedDict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from itertools import accumulate

from .formula_text import Formula, Node
from .formula_values import TOLERANCE, FormulaValues
from .history import StockTrack
from .windows import RANK_DAYS, RANK_SIZE

# 누적합의 끝자리 오차로 빠지는 종목이 없게, 어림으로 고를 때는 이만큼 넉넉히 남긴다.
_ROUGH_SHARE = 1 - 1e-6
# 여러 날의 흐름은 종목마다 지난 날들을 되짚는다. 그때마다 다시 계산하지 않게 분할 몇 번의 값을 남긴다.
_KEPT_EVENTS = 32


@dataclass(slots=True)
class _LevelMemory:
    """마지막 분할이 같은 날들이 함께 쓰는, 가격 크기의 순위가 든 값."""

    ordered: dict[tuple[Node, int], array[float]] = field(default_factory=dict)
    known: dict[tuple[Node, int, int], dict[int, float | None]] = field(default_factory=dict)


class MarketTrack:
    """한 시장의 모든 주식. 날마다의 순위 종목과 순위를 한 번만 계산한다.

    @doc: knowledge/semantic/design/Features.md#96-종목-사이의-순위
    """

    def __init__(
        self,
        tracks: Sequence[StockTrack],
        *,
        size: int = RANK_SIZE,
        indexes: Mapping[str, Sequence[float | None]] | None = None,
    ) -> None:
        """tracks는 종목 코드 순서의 모든 주식이다. 거래대금이 같으면 앞의 것이 먼저다.

        indexes는 지수 이름마다 종목과 같은 거래일 순서의 종가다. 그날 값이 없으면 None이다.
        """
        self.tracks = tuple(tracks)
        self.indexes: Mapping[str, Sequence[float | None]] = {} if indexes is None else indexes
        self._size = size
        for index, track in enumerate(self.tracks):
            track.market = self
            track.market_index = index
        self._totals: list[array[float]] | None = None
        self._members: list[tuple[int, ...]] = []
        self._seen: set[int] = set()
        self._last_events: list[int] = []
        self._own_events: dict[int, list[int]] = {}
        self._sorted: dict[tuple[Node, int], array[float]] = {}
        self._known: dict[tuple[Node, int], dict[int, float | None]] = {}
        # 계산하는 날까지의 마지막 분할마다 따로 둔다.
        self._levels: OrderedDict[int, _LevelMemory] = OrderedDict()
        self._level = _LevelMemory()
        # 장세 지표가 쓰는 날마다의 요약 값. 종목마다 다시 계산하지 않게 한 번만 계산해 둔다.
        self.statistics: dict[tuple, object] = {}

    def value(self, formula: Formula, index: int, position: int) -> float | None:
        """index번째 종목의 그날 값. 계산할 수 없으면 None."""
        if formula.root.ranks_levels:
            self._read_members(position)
            event = self._last_events[position]
            self._level = self._levels.setdefault(event, _LevelMemory())
            self._levels.move_to_end(event)
            if len(self._levels) > _KEPT_EVENTS:
                self._levels.popitem(last=False)
        return _DayView(self, index, position).value(formula, position)

    def release(self) -> None:
        """종목과의 연결을 끊는다. 서로 가리킨 채로 두면 다 쓴 시세가 메모리에 한동안 남는다."""
        for track in self.tracks:
            track.market = None

    def members(self, position: int) -> tuple[int, ...]:
        """그날의 순위 종목. 그날까지의 자료로만 고른다."""
        self._read_members(position)
        return self._members[position]

    def _read_members(self, position: int) -> None:
        """순위 종목과, 그때까지 순위 종목이었던 것에 마지막으로 분할이 있던 날을 채운다."""
        if self._totals is None:
            self._totals = [
                array("d", accumulate(track.aligned.trading_values, initial=0.0))
                for track in self.tracks
            ]
            for index, track in enumerate(self.tracks):
                for day in track.aligned.share_event_days:
                    self._own_events.setdefault(day, []).append(index)
        while len(self._members) <= position:
            day = len(self._members)
            members = self._choose(day, self._totals)
            self._members.append(members)
            self._seen.update(members)
            has_event = not self._seen.isdisjoint(self._own_events.get(day, ()))
            before = self._last_events[-1] if self._last_events else -1
            self._last_events.append(day if has_event else before)

    def _choose(self, day: int, totals: Sequence[array[float]]) -> tuple[int, ...]:
        first = max(day + 1 - RANK_DAYS, 0)
        rough = {
            index: totals[index][day + 1] - totals[index][first]
            for index, track in enumerate(self.tracks)
            if track.aligned.closes[day] is not None
        }
        if len(rough) > self._size:
            least = heapq.nlargest(self._size, rough.values())[-1] * _ROUGH_SHARE
            rough = {index: total for index, total in rough.items() if total >= least}
        # 누적합은 자료가 시작한 날에 따라 끝자리가 달라져, 순서는 그 기간만 더한 값으로 정한다.
        exact = {
            index: math.fsum(self.tracks[index].aligned.trading_values[first : day + 1])
            for index in rough
        }
        return tuple(sorted(exact, key=lambda index: (-exact[index], index))[: self._size])


class _DayView(FormulaValues):
    """종목 하나를 어느 날에서 본 값. rank가 없는 가지는 종목의 것을 그대로 쓴다."""

    def __init__(self, market: MarketTrack, index: int, today: int) -> None:
        track = market.tracks[index]
        self._aligned = track.aligned
        self._plain = track.formula_values
        self._market = market
        self._index = index
        self._today = today

    def _at(self, node: Node, position: int) -> float | None:
        if not node.uses_market:
            return self._plain._at(node, position)
        if position < 0:
            return None
        if not node.is_revisited:
            return self._compute(node, position)
        known = self._remembered(node)
        if position not in known:
            known[position] = self._compute(node, position)
        return known[position]

    def _remembered(self, node: Node) -> dict[int, float | None]:
        if not node.ranks_levels:
            return self._market._known.setdefault((node, self._index), {})
        # 순위 종목이 아니었던 종목의 분할은 시장의 마지막 분할에 들지 않아 따로 본다.
        events = self._aligned.share_event_days
        own = bisect_right(events, self._today)
        return self._market._level.known.setdefault((node, self._index, own), {})

    def _compute(self, node: Node, position: int) -> float | None:
        if node.operator != "rank":
            return super()._compute(node, position)
        value = self._level(node.children[0], position)
        if value is None:
            return None
        ordered = self._ordered(node, position)
        if not ordered:
            return None
        margin = TOLERANCE * abs(value)
        lower, upper = bisect_left(ordered, value - margin), bisect_right(ordered, value + margin)
        return (lower + upper) / 2 / len(ordered)

    def _level(self, node: Node, position: int) -> float | None:
        """순위를 매길 값. 크기가 남는 값은 계산하는 날의 주식 수에 맞춘다."""
        value = self._at(node, position)
        if value is None or not node.scale_power:
            return value
        return value * self._plain.share_scales()[self._today] ** node.scale_power

    def _ordered(self, node: Node, position: int) -> array[float]:
        """그날 순위 종목들의 값을 작은 것부터. 값이 모자라면 비어 있다."""
        market = self._market
        stored = market._level.ordered if node.ranks_levels else market._sorted
        key = (node, position)
        if key not in stored:
            members = market.members(position)
            values = [
                value
                for index in members
                if (value := _DayView(market, index, self._today)._level(node.children[0], position))
                is not None
            ]
            is_enough = len(values) > 1 and 3 * len(values) >= 2 * len(members)
            stored[key] = array("d", sorted(values) if is_enough else ())
        return stored[key]
