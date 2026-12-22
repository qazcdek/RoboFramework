"""운용 층의 GRPO 학습 고리: 결정 시점마다 정책의 그룹과 단순 규칙 둘을 다시 돌려 보상으로 정책을 갱신한다.

@doc: knowledge/semantic/design/Backtest.md#6152-grpo-학습-고리
"""

import hashlib
import math
import random
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Any

from roboframework.allocation import CostModel
from roboframework.models import (
    AllocationDecision,
    AllocationInputs,
    AllocationPolicy,
    AllocationRule,
    EqualWeightRule,
    GroupOutcome,
    InverseVolatilityRule,
    TradeCosts,
)

from .allocation_run import (
    DEFAULT_REBALANCE_DAYS,
    DEFAULT_RISK_AVERSION,
    DEFAULT_SETTINGS_DAYS,
    PortfolioSpec,
    _Engine,
    _make_engine,
)
from .allocation_state import DEFAULT_MARKET_INDEX
from .market_data import PastMarketData

DEFAULT_PATIENCE = 10


@dataclass(frozen=True, slots=True, kw_only=True)
class TrainingRound:
    """학습의 바퀴 하나: 시작 날과 뽑은 포트폴리오, 갱신의 평균값, 보상의 평균.

    @doc: knowledge/semantic/design/Backtest.md#6152-grpo-학습-고리
    """

    number: int
    seed: int
    start: date
    portfolios: tuple[str, ...]
    decision_count: int
    loss: float
    kl: float
    entropy: float
    clipped_share: float
    reward: float
    rule_reward: float
    path_reward: float
    seconds: float

    @property
    def score(self) -> float:
        """일찍 멈춤에 쓰는 값: 같은 상태에서 정책이 뽑은 것이 규칙보다 얼마나 나은가."""
        return self.reward - self.rule_reward

    def to_document(self) -> dict[str, object]:
        """rounds.jsonl의 한 줄."""
        return {
            "number": self.number,
            "seed": self.seed,
            "start": self.start.isoformat(),
            "portfolios": list(self.portfolios),
            "decision_count": self.decision_count,
            "loss": self.loss,
            "kl": self.kl,
            "entropy": self.entropy,
            "clipped_share": self.clipped_share,
            "reward": self.reward,
            "rule_reward": self.rule_reward,
            "path_reward": self.path_reward,
            "seconds": self.seconds,
        }

    @classmethod
    def from_document(cls, document: Mapping[str, Any]) -> "TrainingRound":
        """to_document가 준 값에서 다시 만든다. 틀리면 ValueError."""
        try:
            return cls(
                number=int(document["number"]),
                seed=int(document["seed"]),
                start=date.fromisoformat(document["start"]),
                portfolios=tuple(str(name) for name in document["portfolios"]),
                decision_count=int(document["decision_count"]),
                **{
                    name: float(document[name])
                    for name in (
                        "loss", "kl", "entropy", "clipped_share", "reward", "rule_reward",
                        "path_reward", "seconds",
                    )
                },  # fmt: skip
            )
        except (KeyError, TypeError) as error:
            raise ValueError(f"not a training round: {error!r}") from error


def should_stop(rounds: Sequence[TrainingRound], patience: int = DEFAULT_PATIENCE) -> bool:
    """마지막 patience바퀴의 가장 큰 점수가 그 앞의 가장 큰 점수보다 크지 않으면 참.

    @doc: knowledge/semantic/design/Backtest.md#6152-grpo-학습-고리
    """
    if isinstance(patience, bool) or not isinstance(patience, int) or patience < 1:
        raise ValueError(f"patience must be a positive integer, got {patience!r}")
    if len(rounds) <= patience:
        return False
    earlier = max(item.score for item in rounds[:-patience])
    return max(item.score for item in rounds[-patience:]) <= earlier


def train_allocation(
    *,
    data: PastMarketData,
    portfolios: Sequence[PortfolioSpec],
    policy: AllocationPolicy,
    start: date,
    end: date,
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
    history: Sequence[TrainingRound] = (),
    on_round: Callable[[TrainingRound, AllocationPolicy], None] | None = None,
    patience: int = DEFAULT_PATIENCE,
) -> tuple[TrainingRound, ...]:
    """학습 구간을 바퀴마다 굴리며 결정 시점마다 그룹을 다시 돌려 정책을 갱신한다.

    history는 앞서 끝낸 바퀴들이고 그 다음 바퀴부터 돈다. 끝낸 바퀴를 모두(history 포함) 낸다.

    @doc: knowledge/semantic/design/Backtest.md#6152-grpo-학습-고리
    """
    if not isinstance(policy, AllocationPolicy):
        raise TypeError(f"policy must be AllocationPolicy, got {type(policy).__name__}")
    for value, name in ((rounds, "rounds"), (seed, "seed")):
        if isinstance(value, bool) or not isinstance(value, int):
            raise TypeError(f"{name} must be int, got {type(value).__name__}")
    if rounds < 1:
        raise ValueError(f"rounds must be at least 1, got {rounds}")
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
    days = [day for day in data.trading_days() if start <= day <= end]
    if len(days) < 2:
        raise ValueError(f"need at least two trading days from {start} to {end}")
    done = list(history)
    while len(done) < rounds and not should_stop(done, patience):
        number = len(done) + 1
        chance = random.Random(_seed(seed, "round", number))
        first = days[chance.randrange(min(rebalance_days, len(days) - 1))]
        # 하나만 뽑으면 "현금 대 그 하나"만 배워 흔들리므로 둘 이상을 뽑는다(E768, E770).
        least = min(len(portfolios), max(2, math.ceil(len(portfolios) / 2)))
        count = chance.randint(least, len(portfolios))
        chosen = chance.sample(list(portfolios), count)
        began = time.monotonic()
        policy.begin_round()
        trainer = _Trainer(policy, seed, number)
        engine = _make_engine(
            data=data,
            portfolios=chosen,
            rule=trainer,
            start=first,
            end=end,
            initial_cash=initial_cash,
            cost_model=cost_model,
            costs=costs,
            skip_threshold=skip_threshold,
            annualization=annualization,
            rebalance_days=rebalance_days,
            settings_days=settings_days,
            risk_aversion=risk_aversion,
            benchmark=benchmark,
            keep_snapshots=True,
            market_index=market_index,
        )
        trainer.engine = engine
        lines = engine.run_days(0, len(engine.days) - 1)
        found = TrainingRound(
            number=number,
            seed=seed,
            start=first,
            portfolios=tuple(spec.name for spec in chosen),
            decision_count=len(trainer.reports),
            loss=_mean(item.loss for item in trainer.reports),
            kl=_mean(item.kl for item in trainer.reports),
            entropy=_mean(item.entropy for item in trainer.reports),
            clipped_share=_mean(item.clipped_share for item in trainer.reports),
            reward=_mean(trainer.rewards),
            rule_reward=_mean(trainer.rule_rewards),
            path_reward=_mean(line.reward for line in lines),
            seconds=round(time.monotonic() - began, 3),
        )
        done.append(found)
        if on_round is not None:
            on_round(found, policy)
    return tuple(done)


class _Trainer(AllocationRule):
    """결정 시점마다 그룹을 뽑아 다시 돌리고 갱신한 뒤, 정책이 뽑은 첫째를 따라 간다."""

    def __init__(self, policy: AllocationPolicy, seed: int, number: int) -> None:
        self.policy = policy
        self.seed = seed
        self.number = number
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
        rewards = tuple(snapshot.replay(sample.decision) for sample in samples)
        rules = tuple(
            snapshot.replay(rule.decide(inputs)) for rule in (EqualWeightRule(), InverseVolatilityRule())
        )
        self.reports.append(
            self.policy.update([GroupOutcome(samples=samples, rewards=rewards, rule_rewards=rules)])
        )
        self.rewards.extend(rewards)
        self.rule_rewards.extend(rules)
        # 11.5의 6: 다음 결정 시점의 상태는 정책이 뽑은 G개 가운데 첫째를 따라 이어 간다.
        return samples[0].decision


def _seed(*parts: object) -> int:
    text = ":".join(str(part) for part in parts)
    return int(hashlib.sha256(text.encode("utf-8")).hexdigest()[:15], 16)


def _mean(values: Any) -> float:
    found = list(values)
    return math.fsum(found) / len(found) if found else 0.0
