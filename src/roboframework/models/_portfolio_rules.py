"""비용을 넘는 매매만 하는 하루의 순서. 포트폴리오 전략들이 함께 쓴다.

@doc: knowledge/semantic/design/Portfolio.md#32-하루의-순서
"""

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from decimal import ROUND_CEILING, ROUND_DOWN, Decimal

from roboframework.market import Currency, Instrument

from .hyperparameters import Rebalance
from .portfolio import DecisionReason, Moving, PortfolioDecision, PortfolioInputs
from .values import TargetWeights

_PLACE = Decimal("0.000001")


@dataclass(frozen=True, slots=True, kw_only=True)
class Selection:
    """전략이 정한 것: 종목을 세우는 점수, 새로 살 수 있는 것, 계속 들 수 있는 것.

    `buyable`은 3절의 `p > c`, `holdable`은 `p > 0`을 전략에 맞게 바꿔 읽은 것이다(p는 3.5의 종목의 몫).
    점수가 클수록 앞선다. `buyable`과 `holdable`의 종목은 모두 점수가 있다.

    @doc: knowledge/semantic/design/Portfolio.md#32-하루의-순서
    """

    scores: Mapping[Instrument, float]
    buyable: frozenset[Instrument]
    holdable: frozenset[Instrument]
    switch_margin: float | None
    slots: int | None


@dataclass(frozen=True, slots=True, kw_only=True)
class Band:
    """비중을 맞추는 기준과 옮기는 속도(하이퍼파라미터 rebalance, band_upper, band_lower, speed).

    @doc: knowledge/semantic/design/Portfolio.md#25-하이퍼파라미터
    """

    rebalance: Rebalance
    upper: Decimal
    lower: Decimal
    # 1이면 남은 차이 전부를 한 번에 옮긴다(3절만 쓴 것과 같다).
    speed: Decimal = Decimal(1)
    # 참이면 정지한 보유 종목(PortfolioInputs.halted)에 새 결정을 내리지 않고 지금 비중 그대로 둔다(13.8).
    hold_halted: bool = False


type Intended = Callable[[Sequence[Instrument]], Mapping[Instrument, Decimal]]


def equal_share(count: int) -> Decimal:
    """1/count를 소수 여섯째 자리에서 내린 비중.

    @doc: knowledge/semantic/design/Portfolio.md#24-공개-메서드와-검사
    """
    return (Decimal(1) / Decimal(count)).quantize(_PLACE, rounding=ROUND_DOWN)


def to_share(value: float) -> Decimal:
    """float 비중을 가장 짧은 십진수로 옮겨 소수 여섯째 자리에서 내린다.

    @doc: knowledge/semantic/design/Portfolio.md#24-공개-메서드와-검사
    """
    return Decimal(repr(value)).quantize(_PLACE, rounding=ROUND_DOWN)


def apply_rules(
    inputs: PortfolioInputs, selection: Selection, intended: Intended, band: Band
) -> PortfolioDecision:
    """3.2의 하루의 순서를 걸음이 남은 차이 전부인 첫 단계로 따른다.

    @doc: knowledge/semantic/design/Portfolio.md#32-하루의-순서
    """
    return _Day(inputs, selection, intended, band).run()


def hold_all(inputs: PortfolioInputs) -> PortfolioDecision:
    """새로 사지도 팔지도 않고 지금 비중을 그대로 둔다. 옮기는 중인 표시는 그대로 돌려준다.

    @doc: knowledge/semantic/design/Portfolio.md#55-크기를-맞추지-않은-예측
    """
    held = {item: weight for item, weight in inputs.holdings.weights.items() if weight > 0}
    return PortfolioDecision(
        target=TargetWeights(
            as_of=inputs.observation.as_of,
            weights=held,
            cash={Currency.KRW: inputs.holdings.cash},
        ),
        kept=frozenset(held),
        moving={item: mark for item, mark in inputs.moving.items() if item in held},
        reasons=dict.fromkeys(held, DecisionReason.KEEP),
    )


class _Day:
    def __init__(
        self, inputs: PortfolioInputs, selection: Selection, intended: Intended, band: Band
    ) -> None:
        self._inputs = inputs
        self._selection = selection
        self._intended = intended
        self._band = band
        self._held = {item: weight for item, weight in inputs.holdings.weights.items() if weight > 0}
        # 정지한 보유 종목은 사지도 팔지도 않고 자리 하나를 차지한다. 옮기던 표시도 지워 풀린 날 새로 정한다.
        self._frozen = (
            frozenset(item for item in self._held if item in inputs.halted) if band.hold_halted else frozenset()
        )
        # 보유에서 사라진 종목의 표시는 지운다(4.1).
        self._prior = {
            item: mark
            for item, mark in inputs.moving.items()
            if item in self._held and item not in self._frozen
        }
        self._selling: set[Instrument] = set()
        self._seated: list[Instrument] = []
        self._picked: set[Instrument] = set()
        self._switched_in: set[Instrument] = set()

    def _order(self, instrument: Instrument) -> tuple[float, str]:
        return (-self._selection.scores[instrument], instrument.symbol)

    def run(self) -> PortfolioDecision:
        queue = self._mark_sales()
        queue = self._fill(queue)
        self._switch(queue)
        goals = dict(self._intended(tuple(self._seated)))
        moving = self._mark_moves(goals)
        target, cash = self._trade(goals, moving)
        kept = frozenset(item for item in self._held if item not in target and item not in self._selling)
        target.update({item: self._held[item] for item in kept})
        return PortfolioDecision(
            target=TargetWeights(
                as_of=self._inputs.observation.as_of, weights=target, cash={Currency.KRW: cash}
            ),
            kept=kept,
            moving=moving,
            reasons=self._reasons(target, kept),
        )

    def _mark_sales(self) -> list[Instrument]:
        # 1. 팔 것. 나머지 든 종목이 자리를 차지한다.
        for item in self._held:
            if item in self._frozen:
                continue
            if item not in self._selection.holdable or self._prior.get(item) is Moving.SELLING:
                self._selling.add(item)
            else:
                self._seated.append(item)
        self._seated.sort(key=self._order)
        candidates = [
            item
            for item in self._selection.buyable
            if (item not in self._held or item in self._selling) and item not in self._frozen
        ]
        return sorted(candidates, key=self._order)

    def _seat(self, item: Instrument) -> None:
        self._selling.discard(item)
        self._seated.append(item)
        self._picked.add(item)

    def _fill(self, queue: list[Instrument]) -> list[Instrument]:
        # 2. 빈자리 채우기.
        slots = self._selection.slots
        if slots is None:
            for item in queue:
                self._seat(item)
            return []
        vacancies = max(0, slots - len(self._seated) - len(self._frozen))
        for item in queue[:vacancies]:
            self._seat(item)
        return queue[vacancies:]

    def _switch(self, queue: list[Instrument]) -> None:
        # 3. 갈아타기. 오늘 자리에 든 것은 바꾸는 대상이 아니다.
        margin = self._selection.switch_margin
        if margin is None:
            return
        scores = self._selection.scores
        for new in queue:
            pool = [item for item in self._seated if item not in self._picked]
            if not pool:
                return
            lowest = max(pool, key=self._order)
            if scores[new] - scores[lowest] <= margin:
                return
            self._seated.remove(lowest)
            self._selling.add(lowest)
            self._seat(new)
            self._switched_in.add(new)

    def _mark_moves(self, goals: Mapping[Instrument, Decimal]) -> dict[Instrument, Moving]:
        # 4. 비중 고치기와 옮기는 중인 종목의 표시(4.1).
        moving = dict.fromkeys(self._selling, Moving.SELLING)
        for item in self._seated:
            weight = self._held.get(item, Decimal(0))
            goal = goals[item]
            step = self._inputs.smallest_step(item)
            mark = self._prior.get(item)
            if item in self._picked:
                mark = Moving.BUYING if weight == 0 else _keep_mark(Moving.BUYING, weight, goal, step)
            else:
                mark = _keep_mark(mark, weight, goal, step)
            if mark is None:
                mark = self._band_mark(item, weight, goal, step)
            if mark is not None:
                moving[item] = mark
        return moving

    def _band_mark(
        self, item: Instrument, weight: Decimal, goal: Decimal, step: Decimal
    ) -> Moving | None:
        band = self._band
        above = weight - goal
        if above > 0 and above >= step:
            if band.rebalance is Rebalance.ALWAYS or (
                band.rebalance is Rebalance.BAND and weight > band.upper * goal
            ):
                return Moving.REDUCING
        below = goal - weight
        if below > 0 and below >= step and item in self._selection.buyable:
            if band.rebalance is Rebalance.ALWAYS or weight < band.lower * goal:
                return Moving.BUYING
        return None

    def _trade(
        self, goals: Mapping[Instrument, Decimal], moving: dict[Instrument, Moving]
    ) -> tuple[dict[Instrument, Decimal], Decimal]:
        # 5. 팔고 줄인다. 6. 산다. 7. 남은 쓸 돈이 현금이다.
        target: dict[Instrument, Decimal] = {}
        money = self._inputs.holdings.cash
        for item in self._selling:
            amount = self._step(item, self._held[item])
            money += amount
            if amount < self._held[item]:
                target[item] = self._held[item] - amount
        for item, mark in list(moving.items()):
            if mark is Moving.REDUCING:
                gap = self._held[item] - goals[item]
                amount = self._step(item, gap)
                target[item] = self._held[item] - amount
                money += amount
                if amount == gap:
                    del moving[item]
        buyers = sorted((item for item, mark in moving.items() if mark is Moving.BUYING), key=self._order)
        for item in buyers:
            weight = self._held.get(item, Decimal(0))
            if item not in self._selection.buyable:
                continue
            gap = goals[item] - weight
            amount = min(self._step(item, gap), money)
            if amount <= 0 or amount < self._inputs.smallest_step(item):
                if weight == 0:
                    del moving[item]
                continue
            target[item] = weight + amount
            money -= amount
            if amount == gap:
                del moving[item]
        return target, money

    def _step(self, item: Instrument, gap: Decimal) -> Decimal:
        """4절의 걸음: 속도 × 남은 차이. 가장 작은 걸음보다 작으면 그만큼, 남을 차이가 그보다 작으면 전부."""
        speed = self._band.speed
        if speed >= 1:
            return gap
        # 가장 작은 걸음(한 주의 비중)은 소수 자리가 길 수 있다. 여섯째 자리로 올려 써야
        # 비중과 현금이 모두 여섯째 자리에 머물러 합이 정확히 1이다.
        smallest = self._inputs.smallest_step(item).quantize(_PLACE, rounding=ROUND_CEILING)
        step = max((speed * gap).quantize(_PLACE, rounding=ROUND_DOWN), smallest)
        if step <= 0 or gap - step < smallest:
            return gap
        return min(step, gap)

    def _reasons(
        self, target: Mapping[Instrument, Decimal], kept: frozenset[Instrument]
    ) -> dict[Instrument, DecisionReason]:
        reasons = dict.fromkeys(self._selling, DecisionReason.SELL)
        for item, weight in target.items():
            held = self._held.get(item, Decimal(0))
            if item in self._selling:
                continue
            if item in kept:
                reasons[item] = DecisionReason.KEEP
            elif held == 0:
                reasons[item] = (
                    DecisionReason.SWITCH if item in self._switched_in else DecisionReason.NEW
                )
            elif weight > held:
                reasons[item] = DecisionReason.ADD
            else:
                reasons[item] = DecisionReason.REDUCE
        return reasons


def _keep_mark(mark: Moving | None, weight: Decimal, goal: Decimal, step: Decimal) -> Moving | None:
    """어제의 사는 중·줄이는 중 표시를 남길지 정한다. 차이가 가장 작은 걸음보다 작으면 지운다."""
    if mark is Moving.BUYING and goal - weight > 0 and goal - weight >= step:
        return mark
    if mark is Moving.REDUCING and weight - goal > 0 and weight - goal >= step:
        return mark
    return None
