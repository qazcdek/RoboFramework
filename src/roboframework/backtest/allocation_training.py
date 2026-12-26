"""운용 층의 GRPO 학습 고리: 에피소드마다 결정 시점의 그룹과 단순 규칙 둘을 다시 돌려 정책을 갱신하고,
검증 구간의 보상으로 최선 정책을 고른다.

@doc: knowledge/semantic/design/Backtest.md#6152-grpo-학습-고리
"""

import hashlib
import math
import random
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from decimal import ROUND_FLOOR, Decimal
from typing import Any

from roboframework.allocation import CostModel
from roboframework.models import (
    AllocationDecision,
    AllocationInputs,
    AllocationPolicy,
    AllocationRule,
    EqualWeightRule,
    GroupOutcome,
    GrpoRule,
    InverseVolatilityRule,
    TradeCosts,
)

from .allocation_baselines import (
    DEFAULT_PREMIUM_PER_DAY,
    TRAINING_BASELINES,
    adjusted_reward,
    market_floors,
)
from .allocation_run import (
    DEFAULT_REBALANCE_DAYS,
    DEFAULT_RISK_AVERSION,
    DEFAULT_SETTINGS_DAYS,
    PortfolioSpec,
    Rollout,
    _Engine,
    _make_engine,
    estimate_rewards,
    run_allocation,
)
from .allocation_state import DEFAULT_MARKET_INDEX
from .fills import OPEN_FILL, FillModel
from .market_data import PastMarketData

DEFAULT_PATIENCE = 10
DEFAULT_EPISODE_DAYS = 120
DEFAULT_VALIDATION_STARTS = 5
_FLOATS = (
    "loss", "kl", "entropy", "clipped_share", "reward", "rule_reward", "path_reward",
    "validation_reward", "validation_error", "seconds",
)  # fmt: skip


@dataclass(frozen=True, slots=True, kw_only=True)
class TrainingRound:
    """학습의 바퀴 하나: 에피소드와 뽑은 포트폴리오, 갱신의 평균값, 학습 보상, 검증 보상, 최선인지.

    @doc: knowledge/semantic/design/Backtest.md#6152-grpo-학습-고리
    """

    number: int
    seed: int
    start: date
    end: date
    portfolios: tuple[str, ...]
    decision_count: int
    loss: float
    kl: float
    entropy: float
    clipped_share: float
    reward: float
    rule_reward: float
    path_reward: float
    validation_reward: float
    validation_error: float
    is_best: bool
    seconds: float

    def to_document(self) -> dict[str, object]:
        """rounds.jsonl의 한 줄."""
        return {
            "number": self.number,
            "seed": self.seed,
            "start": self.start.isoformat(),
            "end": self.end.isoformat(),
            "portfolios": list(self.portfolios),
            "decision_count": self.decision_count,
            "is_best": self.is_best,
            **{name: getattr(self, name) for name in _FLOATS},
        }

    @classmethod
    def from_document(cls, document: Mapping[str, Any]) -> "TrainingRound":
        """to_document가 준 값에서 다시 만든다. 틀리면 ValueError."""
        try:
            if not isinstance(document["is_best"], bool):
                raise TypeError("is_best must be true or false")
            return cls(
                number=int(document["number"]),
                seed=int(document["seed"]),
                start=date.fromisoformat(document["start"]),
                end=date.fromisoformat(document["end"]),
                portfolios=tuple(str(name) for name in document["portfolios"]),
                decision_count=int(document["decision_count"]),
                is_best=document["is_best"],
                **{name: float(document[name]) for name in _FLOATS},
            )
        except (KeyError, TypeError) as error:
            raise ValueError(f"not a training round: {error!r}") from error


def best_round(rounds: Sequence[TrainingRound]) -> TrainingRound | None:
    """마지막 최선 바퀴. 없으면 None.

    @doc: knowledge/semantic/design/Backtest.md#6152-grpo-학습-고리
    """
    found = [item for item in rounds if item.is_best]
    return found[-1] if found else None


def should_stop(rounds: Sequence[TrainingRound], patience: int = DEFAULT_PATIENCE) -> bool:
    """마지막 최선 바퀴 뒤로 patience바퀴가 지났으면 참.

    @doc: knowledge/semantic/design/Backtest.md#6152-grpo-학습-고리
    """
    _require_count(patience, "patience")
    best = best_round(rounds)
    if best is None:
        return False
    return len(rounds) - best.number >= patience


def train_allocation(
    *,
    data: PastMarketData,
    portfolios: Sequence[PortfolioSpec],
    policy: AllocationPolicy,
    start: date,
    end: date,
    validation_start: date | None,
    validation_end: date | None,
    rounds: int,
    seed: int,
    initial_cash: Decimal,
    cost_model: CostModel,
    costs: TradeCosts | None = None,
    skip_threshold: Decimal = Decimal("0.005"),
    annualization: int = 252,
    rebalance_days: int = DEFAULT_REBALANCE_DAYS,
    settings_days: int = DEFAULT_SETTINGS_DAYS,
    risk_aversion: float = DEFAULT_RISK_AVERSION,
    benchmark: Mapping[date, float] | None = None,
    market_index: str | None = DEFAULT_MARKET_INDEX,
    episode_days: int = DEFAULT_EPISODE_DAYS,
    validation_starts: int = DEFAULT_VALIDATION_STARTS,
    patience: int = DEFAULT_PATIENCE,
    history: Sequence[TrainingRound] = (),
    on_round: Callable[[TrainingRound, AllocationPolicy], None] | None = None,
    fill: FillModel = OPEN_FILL,
    reward_days: int | None = None,
    discount: float = 1.0,
    baseline: str = "B0",
    premium_per_day: float = DEFAULT_PREMIUM_PER_DAY,
    cash_range: tuple[Decimal, Decimal] | None = None,
    reward_scale: float = 1.0,
) -> tuple[TrainingRound, ...]:
    """에피소드마다 결정 시점의 그룹을 다시 돌려 정책을 갱신하고, 검증 구간으로 최선을 고른다.

    history는 앞서 끝낸 바퀴들이고 그 다음 바퀴부터 돈다. 끝낸 바퀴를 모두(history 포함) 낸다.
    reward_days, discount, baseline, premium_per_day, cash_range는 6.15.3의 장기 보상과 학습 자료 늘리기이고,
    기본값이면 그 전과 같다. 정책의 설정에 starting_equity가 있으면 바퀴마다 뽑은 그 금액으로 계좌를 시작한다.

    @doc: knowledge/semantic/design/Backtest.md#6152-grpo-학습-고리
    """
    if not isinstance(policy, AllocationPolicy):
        raise TypeError(f"policy must be AllocationPolicy, got {type(policy).__name__}")
    for value, name in ((rounds, "rounds"), (seed, "seed")):
        if isinstance(value, bool) or not isinstance(value, int):
            raise TypeError(f"{name} must be int, got {type(value).__name__}")
    for value, name in (
        (rounds, "rounds"), (episode_days, "episode_days"), (validation_starts, "validation_starts"),
        (patience, "patience"),
    ):  # fmt: skip
        _require_count(value, name)
    if not portfolios:
        raise ValueError("portfolios must not be empty")
    history = tuple(history)
    if any(not isinstance(item, TrainingRound) for item in history):
        raise TypeError("history must hold TrainingRound")
    other = sorted({item.seed for item in history} - {seed})
    if other:
        raise ValueError(f"the rounds so far used seed {other[0]}, not {seed}; they cannot be continued")
    if not isinstance(data, PastMarketData):
        raise TypeError("data must be PastMarketData that ends before the holdout")
    if not isinstance(fill, FillModel):
        raise TypeError(f"fill must be FillModel, got {type(fill).__name__}")
    # 둘 다 None이면 검증하지 않고 rounds바퀴를 그대로 돈다(6.15.4의 모든 구간으로 다시 배우기).
    validating = validation_start is not None or validation_end is not None
    if validating and (
        validation_start is None or validation_end is None or not end < validation_start <= validation_end
    ):
        raise ValueError(
            f"need training end {end} < validation start {validation_start} <= validation end {validation_end}"
        )
    days = [day for day in data.trading_days() if start <= day <= end]
    if len(days) < 2:
        raise ValueError(f"need at least two trading days from {start} to {end}")
    checks = (
        [day for day in data.trading_days() if validation_start <= day <= validation_end]  # type: ignore[operator]
        if validating
        else []
    )
    if validating and len(checks) < 2:
        raise ValueError(f"need at least two validation days from {validation_start} to {validation_end}")
    common: dict[str, Any] = {
        "initial_cash": initial_cash,
        "cost_model": cost_model,
        "costs": costs,
        "skip_threshold": skip_threshold,
        "annualization": annualization,
        "rebalance_days": rebalance_days,
        "settings_days": settings_days,
        "risk_aversion": risk_aversion,
        "benchmark": benchmark,
        "market_index": market_index,
        "fill": fill,
    }
    if reward_days is not None:
        _require_count(reward_days, "reward_days")
    if isinstance(discount, bool) or not isinstance(discount, int | float) or not 0 < discount <= 1:
        raise ValueError(f"discount must be in (0, 1], got {discount!r}")
    if isinstance(reward_scale, bool) or not isinstance(reward_scale, int | float) or not reward_scale > 0:
        raise ValueError(f"reward_scale must be positive, got {reward_scale!r}")
    if baseline not in TRAINING_BASELINES:
        raise ValueError(f"baseline must be one of {TRAINING_BASELINES}, got {baseline!r}")
    if cash_range is not None:
        low, high = cash_range
        if not (isinstance(low, Decimal) and isinstance(high, Decimal) and 0 < low <= high):
            raise ValueError(f"cash_range must be two Decimals with 0 < low <= high, got {cash_range!r}")
        if policy.settings.starting_equity is not None:
            raise ValueError("cash_range and the policy's starting_equity both draw the starting cash; give one")
    seen = PastMarketData(data, end)
    checked = PastMarketData(data, validation_end) if validating else seen
    floors = market_floors(seen, start, end) if baseline == "B6" else None
    starts = _validation_starts(checks, rebalance_days, validation_starts) if validating else []
    done = list(history)
    while len(done) < rounds and (not validating or not should_stop(done, patience)):
        number = len(done) + 1
        chance = random.Random(_seed(seed, "round", number))
        length = min(episode_days, len(days))
        first = chance.randrange(len(days) - length + 1)
        episode = days[first : first + length]
        # 하나만 뽑으면 "현금 대 그 하나"만 배워 흔들리므로 둘 이상을 뽑는다(E768, E770).
        least = min(len(portfolios), max(2, math.ceil(len(portfolios) / 2)))
        count = chance.randint(least, len(portfolios))
        chosen = chance.sample(list(portfolios), count)
        began = time.monotonic()
        policy.begin_round()
        trainer = _Trainer(
            policy, seed, number,
            reward=_Reward(days=reward_days, discount=discount, baseline=baseline,
                           premium_per_day=premium_per_day, floors=floors, scale=float(reward_scale)),
        )  # fmt: skip
        changed: dict[str, Any] = {
            # 바퀴마다 다른 체결 가격을 겪게 한다. 그룹의 다시 돌리기는 같은 씨앗을 쓴다.
            "fill": fill if fill.is_open else fill.with_seed(_seed(fill.seed, "fill", number))
        }
        if cash_range is not None:
            changed["initial_cash"] = _draw_cash(cash_range, _seed(seed, "cash", number))
        equity = policy.settings.draw_starting_equity(_seed(seed, "equity", number))
        if equity is not None:
            changed["initial_cash"] = Decimal(equity)
        engine = _make_engine(
            data=seen,
            portfolios=chosen,
            rule=trainer,
            start=episode[0],
            end=episode[-1],
            keep_snapshots=True,
            **(common | changed),
        )
        trainer.engine = engine
        # 계좌의 날은 시세가 보이는 학습 구간 끝까지다. 지금 방식은 그 끝까지 굴리고(6.15.2), 장기 보상은
        # 에피소드의 날만 굴리며 이어 굴리기가 학습 구간 끝까지 갈 수 있다(6.15.3).
        last = len(engine.days) - 1 if reward_days is None else engine.days.index(episode[-1])
        lines = engine.run_days(0, last)
        mean, error = (
            _validate(checked, portfolios, policy, starts, validation_end, common) if validating else (0.0, 0.0)
        )
        best = best_round(done)
        found = TrainingRound(
            number=number,
            seed=seed,
            start=episode[0],
            end=episode[-1],
            portfolios=tuple(spec.name for spec in chosen),
            decision_count=len(trainer.reports),
            loss=_mean(item.loss for item in trainer.reports),
            kl=_mean(item.kl for item in trainer.reports),
            entropy=_mean(item.entropy for item in trainer.reports),
            clipped_share=_mean(item.clipped_share for item in trainer.reports),
            reward=_mean(trainer.rewards),
            rule_reward=_mean(trainer.rule_rewards),
            path_reward=_mean(line.reward for line in lines),
            validation_reward=mean,
            validation_error=error,
            # 우연히 조금 나은 것으로 바꾸지 않도록 최선의 오차만큼 넘어야 최선이 된다.
            # 검증하지 않으면 마지막 바퀴의 정책이 결과다.
            is_best=not validating or best is None or mean > best.validation_reward + best.validation_error,
            seconds=round(time.monotonic() - began, 3),
        )
        done.append(found)
        if on_round is not None:
            on_round(found, policy)
    return tuple(done)


def _validation_starts(days: Sequence[date], rebalance_days: int, count: int) -> list[date]:
    """검증 구간의 처음 rebalance_days일 안에서 고르게 고른 시작 날. 같은 날은 한 번이다."""
    span = min(rebalance_days, len(days) - 1)
    if count == 1 or span == 1:
        return [days[0]]
    picked = sorted({round(index * (span - 1) / (count - 1)) for index in range(count)})
    return [days[index] for index in picked]


def _validate(
    data: PastMarketData,
    portfolios: Sequence[PortfolioSpec],
    policy: AllocationPolicy,
    starts: Sequence[date],
    end: date,
    common: Mapping[str, Any],
) -> tuple[float, float]:
    """가장 그럴듯한 결정으로 시작 날마다 검증 구간을 굴린 하루 보상의 평균과 오차의 평균."""
    means, errors = [], []
    for first in starts:
        result = run_allocation(
            data=data,
            portfolios=portfolios,
            rule=GrpoRule(policy),
            start=first,
            end=end,
            keep_history=False,
            **common,
        )
        found = estimate_rewards(result.lines, block_days=common["rebalance_days"])["reward"]
        means.append(found["mean"])
        errors.append(found["error"] or 0.0)
    # 굴림들은 거의 같은 날을 겹쳐 보므로 오차를 √K로 나누지 않는다.
    return _mean(means), _mean(errors)


def _require_count(value: object, name: str) -> None:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ValueError(f"{name} must be a positive integer, got {value!r}")


class _Trainer(AllocationRule):
    """결정 시점마다 그룹을 뽑아 다시 돌리고 갱신한 뒤, 정책이 뽑은 첫째를 따라 간다."""

    def __init__(self, policy: AllocationPolicy, seed: int, number: int, reward: "_Reward | None" = None) -> None:
        self.policy = policy
        self.seed = seed
        self.number = number
        self.reward = reward or _Reward()
        self.engine: _Engine | None = None
        self.reports: list[Any] = []
        self.rewards: list[float] = []
        self.rule_rewards: list[float] = []

    @property
    def name(self) -> str:
        return "grpo_training"

    def _decide(self, inputs: AllocationInputs) -> AllocationDecision:
        assert self.engine is not None
        # 계좌는 규칙을 부르기 직전에 그 결정 시점의 상태를 저장한다. 쓰고 나면 버린다.
        snapshot = self.engine.snapshots.pop()
        if snapshot.inputs is not inputs:
            raise RuntimeError("the snapshot does not belong to this decision")
        samples = self.policy.sample_group(
            inputs, seed=_seed(self.seed, "group", self.number, snapshot.position)
        )
        settings = self.reward
        if settings.days is None and settings.discount == 1 and settings.baseline == "B0":
            # 지금 방식: 다음 결정 시점까지의 보상의 합(6.15.2).
            rewards = tuple(snapshot.replay(sample.decision) for sample in samples)
            rules = tuple(
                snapshot.replay(rule.decide(inputs)) for rule in (EqualWeightRule(), InverseVolatilityRule())
            )
            given_rewards, given_rules = rewards, rules
        else:
            follow = GrpoRule(self.policy) if settings.days is not None else None

            def roll(decision: AllocationDecision) -> Rollout:
                return snapshot.rollout(decision, days=settings.days, discount=settings.discount, follow=follow)

            rolled = [roll(sample.decision) for sample in samples]
            ruled = [roll(rule.decide(inputs)) for rule in (EqualWeightRule(), InverseVolatilityRule())]
            rewards = tuple(item.reward for item in rolled)
            rules = tuple(item.reward for item in ruled)
            # B3·B4·B6은 바꾼 보상을 넘긴다(models가 받는 방식).
            given_rewards, given_rules = (
                tuple(
                    adjusted_reward(
                        item, settings.baseline, premium_per_day=settings.premium_per_day, floors=settings.floors
                    )
                    for item in group
                )
                for group in (rolled, ruled)
            )
        if settings.scale != 1:
            # B1·B2의 어드밴티지는 보상 단위라 작으므로 모든 보상에 같은 수를 곱해 넘긴다.
            given_rewards = tuple(settings.scale * value for value in given_rewards)
            given_rules = tuple(settings.scale * value for value in given_rules)
        self.reports.append(
            self.policy.update([GroupOutcome(samples=samples, rewards=given_rewards, rule_rewards=given_rules)])
        )
        self.rewards.extend(rewards)
        self.rule_rewards.extend(rules)
        # 11.5의 6: 다음 결정 시점의 상태는 정책이 뽑은 G개 가운데 첫째를 따라 이어 간다.
        return samples[0].decision


@dataclass(frozen=True, slots=True, kw_only=True)
class _Reward:
    """그룹의 보상을 재는 법: 보상 기간(None이면 다음 결정까지), 할인, 기준값 후보와 그 값."""

    days: int | None = None
    discount: float = 1.0
    baseline: str = "B0"
    premium_per_day: float = DEFAULT_PREMIUM_PER_DAY
    floors: Mapping[date, float] | None = None
    scale: float = 1.0


def _draw_cash(cash_range: tuple[Decimal, Decimal], seed: int) -> Decimal:
    """범위에서 로그 균등으로 뽑은 시작 금액(원 단위로 내림). 바퀴의 다른 뽑기와 따로인 난수를 쓴다."""
    low, high = cash_range
    value = math.exp(random.Random(seed).uniform(math.log(float(low)), math.log(float(high))))
    drawn = Decimal(repr(value)).quantize(Decimal(1), rounding=ROUND_FLOOR)
    return min(max(drawn, low), high)


def _seed(*parts: object) -> int:
    text = ":".join(str(part) for part in parts)
    return int(hashlib.sha256(text.encode("utf-8")).hexdigest()[:15], 16)


def _mean(values: Any) -> float:
    found = list(values)
    return math.fsum(found) / len(found) if found else 0.0
