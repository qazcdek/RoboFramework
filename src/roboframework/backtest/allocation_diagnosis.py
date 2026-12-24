"""얼린 GRPO 정책으로 기준값 후보를 견주는 진단: 에피소드 계획, 에피소드 하나의 기록, 요약.

@doc: knowledge/semantic/design/Backtest.md#6153-장기-보상-기준값-후보와-진단
"""

import math
import random
import statistics
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from itertools import combinations
from typing import Any

from roboframework.allocation import CostModel
from roboframework.models import (
    AllocationDecision,
    AllocationInputs,
    AllocationPolicy,
    AllocationRule,
    EqualWeightRule,
    GrpoRule,
    InverseVolatilityRule,
    TradeCosts,
)

from .allocation_baselines import (
    BASELINES,
    DEFAULT_PREMIUM_PER_DAY,
    baseline_advantages,
    market_floors,
)
from .allocation_run import (
    DEFAULT_REBALANCE_DAYS,
    DEFAULT_RISK_AVERSION,
    DEFAULT_SETTINGS_DAYS,
    PortfolioSpec,
    Rollout,
    _make_engine,
)
from .allocation_state import DEFAULT_MARKET_INDEX
from .allocation_training import _draw_cash, _seed
from .fills import FillModel
from .market_data import PastMarketData

# 진단의 보상 기간(거래일).
# @doc: knowledge/semantic/design/Backtest.md#6153-장기-보상-기준값-후보와-진단
DEFAULT_HORIZONS = (5, 20, 60)
# 에피소드 기록의 판. 2부터 w_t가 시가의 매매 뒤 비중이다(1은 장 마감 비중). 값이 바뀌면 올린다.
# @doc: knowledge/semantic/design/Backtest.md#6153-장기-보상-기준값-후보와-진단
EPISODE_VERSION = 2
# 신호 없는 기준값을 내는 난수 뽑기의 수와 씨앗. 같은 에피소드면 같은 기준값이다.
# @doc: knowledge/semantic/design/Backtest.md#6153-장기-보상-기준값-후보와-진단
NULL_DRAWS = 200
# @doc: knowledge/semantic/design/Backtest.md#6153-장기-보상-기준값-후보와-진단
NULL_SEED = 0
# 경사의 신호 대 잡음을 내는 데 드는 묶음의 최소 수. 모자라면 None이다.
# @doc: knowledge/semantic/design/Backtest.md#6153-장기-보상-기준값-후보와-진단
LEAST_BLOCKS = 4


@dataclass(frozen=True, slots=True, kw_only=True)
class EpisodePlan:
    """진단의 에피소드 하나: 번호, 시작 날, 마지막 결정 날, 시작 금액, 체결 씨앗.

    @doc: knowledge/semantic/design/Backtest.md#6153-장기-보상-기준값-후보와-진단
    """

    number: int
    start: date
    last: date
    cash: Decimal
    fill_seed: int


def plan_episodes(
    trading_days: Sequence[date],
    *,
    start: date,
    end: date,
    count: int,
    seed: int,
    episode_days: int,
    cash_range: tuple[Decimal, Decimal] | None,
    initial_cash: Decimal,
) -> tuple[EpisodePlan, ...]:
    """학습 구간 안에서 에피소드마다 시작 날, 시작 금액, 체결 씨앗을 씨앗과 번호로 뽑는다.

    @doc: knowledge/semantic/design/Backtest.md#6153-장기-보상-기준값-후보와-진단
    """
    days = [day for day in trading_days if start <= day <= end]
    for value, name in ((count, "count"), (episode_days, "episode_days")):
        if isinstance(value, bool) or not isinstance(value, int) or value < 1:
            raise ValueError(f"{name} must be a positive integer, got {value!r}")
    if len(days) < 2:
        raise ValueError(f"need at least two trading days from {start} to {end}")
    plans = []
    for number in range(1, count + 1):
        chance = random.Random(_seed(seed, "episode", number))
        length = min(episode_days, len(days) - 1)
        first = chance.randrange(len(days) - length)
        cash = initial_cash if cash_range is None else _draw_cash(cash_range, _seed(seed, "cash", number))
        plans.append(
            EpisodePlan(
                number=number,
                start=days[first],
                last=days[first + length - 1],
                cash=cash,
                fill_seed=_seed(seed, "fill", number),
            )
        )
    return tuple(plans)


def diagnose_episode(
    *,
    data: PastMarketData,
    portfolios: Sequence[PortfolioSpec],
    policy: AllocationPolicy,
    plan: EpisodePlan,
    training_start: date,
    training_end: date,
    cost_model: CostModel,
    costs: TradeCosts | None = None,
    horizons: Sequence[int] = DEFAULT_HORIZONS,
    discount: float = 1.0,
    seed: int = 0,
    fill_kind: str = "open",
    skip_threshold: Decimal = Decimal("0.005"),
    annualization: int = 252,
    rebalance_days: int = DEFAULT_REBALANCE_DAYS,
    settings_days: int = DEFAULT_SETTINGS_DAYS,
    risk_aversion: float = DEFAULT_RISK_AVERSION,
    benchmark: Mapping[date, float] | None = None,
    market_index: str | None = DEFAULT_MARKET_INDEX,
) -> dict[str, Any]:
    """얼린 정책으로 에피소드를 굴리며 결정 시점마다 그룹과 규칙 둘을 보상 기간마다 이어 굴린 기록.

    정책은 갱신하지 않는다. 시세는 학습 구간 끝까지만 본다.

    @doc: knowledge/semantic/design/Backtest.md#6153-장기-보상-기준값-후보와-진단
    """
    horizons = tuple(horizons)
    if not horizons or any(isinstance(item, bool) or not isinstance(item, int) or item < 1 for item in horizons):
        raise ValueError(f"horizons must be positive integers, got {horizons!r}")
    seen = PastMarketData(data, training_end)
    floors = market_floors(seen, training_start, training_end)
    fill = FillModel(kind=fill_kind, seed=plan.fill_seed)
    recorder = _Recorder(policy, seed, plan.number, horizons, discount)
    engine = _make_engine(
        data=seen,
        portfolios=portfolios,
        rule=recorder,
        start=plan.start,
        end=training_end,
        initial_cash=plan.cash,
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
        fill=fill,
    )
    recorder.engine = engine
    stop = engine.days.index(plan.last)
    engine.run_days(0, stop + 1 if stop + 1 < len(engine.days) else stop)
    for point in recorder.points:
        for group in (point["samples"], point["rules"]):
            for item in group:
                for rolled in item["rollouts"].values():
                    rolled["floors"] = [floors.get(date.fromisoformat(day), 0.0) for day in rolled["days"]]
    return {
        "format_version": EPISODE_VERSION,
        "rebalance_days": rebalance_days,
        "number": plan.number,
        "start": plan.start.isoformat(),
        "last": plan.last.isoformat(),
        "cash": str(plan.cash),
        "fill_seed": plan.fill_seed,
        "horizons": list(horizons),
        "discount": discount,
        "points": recorder.points,
    }


class _Recorder(AllocationRule):
    """결정 시점마다 그룹과 규칙을 이어 굴려 적고, 계좌는 정책의 가장 그럴듯한 결정을 따라 간다."""

    def __init__(
        self, policy: AllocationPolicy, seed: int, number: int, horizons: tuple[int, ...], discount: float
    ) -> None:
        self.policy = policy
        self.seed = seed
        self.number = number
        self.horizons = horizons
        self.discount = discount
        self.engine: Any = None
        self.points: list[dict[str, Any]] = []

    @property
    def name(self) -> str:
        return "grpo_diagnosis"

    def _decide(self, inputs: AllocationInputs) -> AllocationDecision:
        snapshot = self.engine.snapshots.pop()
        if snapshot.inputs is not inputs:
            raise RuntimeError("the snapshot does not belong to this decision")
        frozen = GrpoRule(self.policy)
        samples = self.policy.sample_group(inputs, seed=_seed(self.seed, "diagnosis", self.number, snapshot.position))

        def roll(decision: AllocationDecision) -> dict[str, dict[str, Any]]:
            return {
                str(days): _rollout_document(
                    snapshot.rollout(decision, days=days, discount=self.discount, follow=frozen)
                )
                for days in self.horizons
            }

        self.points.append(
            {
                "day": snapshot.day.isoformat(),
                "names": list(samples[0].names) if samples else [],
                "samples": [
                    {"logits": list(sample.logits), "cash": float(sample.decision.cash), "rollouts": roll(sample.decision)}
                    for sample in samples
                ],
                "rules": [
                    {"rollouts": roll(rule.decide(inputs))} for rule in (EqualWeightRule(), InverseVolatilityRule())
                ],
            }
        )
        return frozen.decide(inputs)


def _rollout_document(rolled: Rollout) -> dict[str, Any]:
    return {
        "reward": rolled.reward,
        "discount": rolled.discount,
        "days": [day.isoformat() for day in rolled.days],
        "rewards": list(rolled.rewards),
        "stock_shares": list(rolled.stock_shares),
        "market_returns": list(rolled.market_returns),
        "risk_free": list(rolled.risk_free),
        "cash": rolled.cash,
    }


def _rollout(document: Mapping[str, Any]) -> tuple[Rollout, dict[date, float]]:
    days = tuple(date.fromisoformat(day) for day in document["days"])
    return (
        Rollout(
            reward=float(document["reward"]),
            discount=float(document["discount"]),
            days=days,
            rewards=tuple(map(float, document["rewards"])),
            stock_shares=tuple(map(float, document["stock_shares"])),
            market_returns=tuple(map(float, document["market_returns"])),
            risk_free=tuple(map(float, document["risk_free"])),
            cash=float(document["cash"]),
        ),
        dict(zip(days, map(float, document.get("floors", [0.0] * len(days))), strict=True)),
    )


def summarize_diagnosis(
    episodes: Sequence[Mapping[str, Any]], *, premium_per_day: float = DEFAULT_PREMIUM_PER_DAY
) -> dict[str, Any]:
    """후보마다 보상 기간마다 경사의 신호 대 잡음, 시장의 부호를 따르는 비율, 기간 사이의 부호 뒤집힘.

    @doc: knowledge/semantic/design/Backtest.md#6153-장기-보상-기준값-후보와-진단
    """
    versions = {int(episode.get("format_version", 1)) for episode in episodes}
    if len(versions) > 1:
        raise ValueError(f"episodes of different versions {sorted(versions)} must not be mixed")
    points = [point for episode in episodes for point in episode["points"] if point["samples"]]
    horizons = sorted({int(key) for point in points for key in point["samples"][0]["rollouts"]})
    days = {point["day"] for point in points}
    # 날의 차례: 결정 날과 이어 굴린 날을 모두 모은 거래일 순서. 에피소드가 겹치거나 이웃해도 같은 차례다.
    calendar = sorted(
        days | {
            day for point in points for item in point["samples"] for rolled in item["rollouts"].values()
            for day in rolled["days"]
        }
    )  # fmt: skip
    positions = {day: number for number, day in enumerate(calendar)}
    found: dict[str, Any] = {
        "episode_version": versions.pop() if versions else EPISODE_VERSION,
        "rebalance_days": sorted({int(episode.get("rebalance_days", 0)) for episode in episodes}),
        "decision_count": len(points),
        "day_count": len(days),
        "baselines": {},
    }
    references: dict[int, dict[str, Any]] = {}
    for kind in BASELINES:
        advantages: dict[int, list[tuple[float, ...]]] = {horizon: [] for horizon in horizons}
        per_horizon: dict[str, Any] = {}
        for horizon in horizons:
            gradients: dict[str, dict[str, list[float]]] = {}
            agree = total = 0
            for point in points:
                rolled = [_rollout(item["rollouts"][str(horizon)]) for item in point["samples"]]
                ruled = [_rollout(item["rollouts"][str(horizon)]) for item in point["rules"]]
                floors: dict[date, float] = {}
                for _, part in (*rolled, *ruled):
                    floors |= part
                values = baseline_advantages(
                    kind, [item for item, _ in rolled], [item for item, _ in ruled],
                    premium_per_day=premium_per_day, floors=floors,
                )  # fmt: skip
                advantages[horizon].append(values)
                # 출력 공간의 경사: (1/G) Σ A_i (z_i − z̄). 같은 날의 결정은 먼저 평균한다.
                logits = [item["logits"] for item in point["samples"]]
                keys = [*point["names"], "cash"]
                centre = [statistics.fmean(column) for column in zip(*logits, strict=True)]
                for slot, key in enumerate(keys):
                    value = statistics.fmean(
                        advantage * (row[slot] - centre[slot]) for advantage, row in zip(values, logits, strict=True)
                    )
                    gradients.setdefault(key, {}).setdefault(point["day"], []).append(value)
                shares = [1 - item["cash"] for item in point["samples"]]
                mean_share = statistics.fmean(shares)
                for value, share, (item, _) in zip(values, shares, rolled, strict=True):
                    excess = math.fsum(
                        item.discount**number * (market - free)
                        for number, (market, free) in enumerate(zip(item.market_returns, item.risk_free, strict=True))
                    )
                    expected = (share - mean_share) * excess
                    if value != 0 and expected != 0:
                        total += 1
                        agree += (value > 0) == (expected > 0)
            if horizon not in references:
                # 신호 없는 기준값은 날과 결정 수만 보므로 후보마다 같다. 보상 기간마다 한 번 잰다.
                references[horizon] = _null_reference(gradients, positions, horizon)
            per_horizon[str(horizon)] = {
                "snr": _snr(gradients, positions, horizon),
                "block_count": _block_counts(gradients, positions, horizon),
                "null_snr": references[horizon],
                "market_sign_share": agree / total if total else None,
            }
        flips = {}
        for first, second in combinations(horizons, 2):
            changed = counted = 0
            for one, two in zip(advantages[first], advantages[second], strict=True):
                for a, b in zip(one, two, strict=True):
                    if a != 0 and b != 0:
                        counted += 1
                        changed += (a > 0) != (b > 0)
            flips[f"{first}-{second}"] = changed / counted if counted else None
        found["baselines"][kind] = {"horizons": per_horizon, "flips": flips}
    return found


def _snr(
    gradients: Mapping[str, Mapping[str, Sequence[float]]], positions: Mapping[str, int], horizon: int
) -> float | None:
    """자리마다 경사의 평균 ÷ 겹침을 고려한 오차의 절댓값을 내고 그 가운데값.

    결정 날의 값(같은 날은 먼저 평균)을 날의 차례로 보상 기간만큼의 묶음으로 나눠 묶음마다 평균한다. 이웃한 묶음은
    보상 기간이 겹쳐 서로 기대므로, 오차는 묶음 평균의 분산에 바로 이웃한 묶음끼리의 공분산을 더한 값(바틀렛 가중,
    지연 1)으로 잰다. 묶음이 LEAST_BLOCKS보다 적으면 None이다.
    """
    ratios = [
        ratio
        for by_day in gradients.values()
        if (ratio := _ratio({day: statistics.fmean(items) for day, items in by_day.items()}, positions, horizon))
        is not None
    ]
    return statistics.median(ratios) if ratios else None


def _ratio(values: Mapping[str, float], positions: Mapping[str, int], horizon: int) -> float | None:
    """자리 하나의 날마다 값으로 낸 |평균| ÷ 겹침을 고려한 오차. 묶음이 모자라거나 오차가 0이면 None."""
    blocks: dict[int, list[float]] = {}
    for day, value in values.items():
        blocks.setdefault(positions[day] // horizon, []).append(value)
    if len(blocks) < LEAST_BLOCKS:
        return None
    means = {number: statistics.fmean(items) for number, items in blocks.items()}
    count = len(means)
    centre = statistics.fmean(means.values())
    variance = math.fsum((value - centre) ** 2 for value in means.values()) / (count - 1)
    neighbours = math.fsum(
        (value - centre) * (means[number + 1] - centre) for number, value in means.items() if number + 1 in means
    ) / (count - 1)
    spread = variance + neighbours
    return abs(centre) / math.sqrt(spread / count) if spread > 0 else None


def _block_counts(
    gradients: Mapping[str, Mapping[str, Sequence[float]]], positions: Mapping[str, int], horizon: int
) -> dict[str, int]:
    """자리마다 묶음 수."""
    return {key: len({positions[day] // horizon for day in by_day}) for key, by_day in gradients.items()}


def _null_reference(
    gradients: Mapping[str, Mapping[str, Sequence[float]]], positions: Mapping[str, int], horizon: int
) -> dict[str, Any]:
    """같은 날, 같은 결정 수, 같은 묶음에 신호 없는 난수(결정마다 표준정규)를 넣어 낸 snr의 가운데값과 95% 자리.

    묶음이 적으면 신호가 없어도 snr이 0.67보다 커지므로, 읽는 쪽이 이 값과 견준다. 씨앗은 NULL_SEED와 보상 기간으로
    정해 같은 에피소드면 같은 값이다.
    """
    chance = random.Random(_seed(NULL_SEED, "null", horizon))
    found = []
    for _ in range(NULL_DRAWS):
        ratios = []
        for by_day in gradients.values():
            # 그날 결정 k개의 평균은 표준편차 1/√k의 정규분포다.
            noise = {day: chance.gauss(0.0, 1.0) / math.sqrt(len(items)) for day, items in sorted(by_day.items())}
            ratio = _ratio(noise, positions, horizon)
            if ratio is not None:
                ratios.append(ratio)
        if ratios:
            found.append(statistics.median(ratios))
    if not found:
        return {"median": None, "p95": None, "draws": NULL_DRAWS}
    ordered = sorted(found)
    return {
        "median": statistics.median(ordered),
        "p95": ordered[min(len(ordered) - 1, math.ceil(0.95 * len(ordered)) - 1)],
        "draws": NULL_DRAWS,
    }
