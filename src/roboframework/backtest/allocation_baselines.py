"""GRPO의 기준값 후보: 그룹의 어드밴티지(B0~B2)와 시장 몫을 뺀 보상(B3~B6).

@doc: knowledge/semantic/design/Backtest.md#6153-장기-보상-기준값-후보와-진단
"""

import math
from collections.abc import Mapping, Sequence
from datetime import date

from .allocation_run import Rollout
from .market_data import PastMarketData
from .portfolio_report import daily_risk_free

# 진단에서 견주는 후보의 이름.
# @doc: knowledge/semantic/design/Backtest.md#6153-장기-보상-기준값-후보와-진단
# 보상을 바꾸는 후보에 "+B1"을 붙인 것은 바꾼 보상을 표준편차로 나누지 않는 방식(group_mean)과 짝지은 것이다.
BASELINES = (
    "B0", "B1", "B2", "B3", "B4_0.5", "B4_1", "B5", "B6", "B6_0",
    "B3+B1", "B4_0.5+B1", "B4_1+B1", "B6+B1", "B6_0+B1",
)  # fmt: skip
_REWARD_KINDS = ("B0", "B1", "B2", "B3", "B4_0.5", "B4_1", "B5", "B6", "B6_0")
# 학습에서 보상을 바꾸는 후보. B1·B2는 models의 GrpoSettings.advantage로 고른다.
# @doc: knowledge/semantic/design/Backtest.md#6153-장기-보상-기준값-후보와-진단
TRAINING_BASELINES = ("B0", "B3", "B4_0.5", "B4_1", "B6")
# B3의 μ̂: 하루 시장 초과수익의 기대값(한 해 약 5%).
# @doc: knowledge/semantic/design/Backtest.md#6153-장기-보상-기준값-후보와-진단
DEFAULT_PREMIUM_PER_DAY = 0.0002
_MODES = ("B0", "B1", "B2")


def group_advantages(
    rewards: Sequence[float], rule_rewards: Sequence[float], mode: str = "B0"
) -> tuple[float, ...]:
    """조합마다의 어드밴티지. 평균은 규칙을 포함한 모두로 잰다. B0은 모표준편차로 나누고(0이면 모두 0),
    B1은 나누지 않으며, B2는 자기를 뺀 평균을 뺀다.

    @doc: knowledge/semantic/design/Backtest.md#6153-장기-보상-기준값-후보와-진단
    """
    if mode not in _MODES:
        raise ValueError(f"mode must be one of {_MODES}, got {mode!r}")
    everything = (*rewards, *rule_rewards)
    if not rewards:
        raise ValueError("rewards must not be empty")
    total = math.fsum(everything)
    mean = total / len(everything)
    if mode == "B1":
        return tuple(value - mean for value in rewards)
    if mode == "B2":
        if len(everything) < 2:
            return tuple(0.0 for _ in rewards)
        return tuple(value - (total - value) / (len(everything) - 1) for value in rewards)
    spread = math.sqrt(math.fsum((value - mean) ** 2 for value in everything) / len(everything))
    if spread <= 1e-12 * max(1.0, abs(mean)):
        return tuple(0.0 for _ in rewards)
    return tuple((value - mean) / spread for value in rewards)


def adjusted_reward(
    rollout: Rollout,
    kind: str,
    *,
    premium_per_day: float = DEFAULT_PREMIUM_PER_DAY,
    floors: Mapping[date, float] | None = None,
) -> float:
    """후보 kind의 보상: 날마다 r_t에서 시장 몫을 빼고 이어 굴리기와 같은 할인으로 더한다. B0~B2는 그대로다.

    @doc: knowledge/semantic/design/Backtest.md#6153-장기-보상-기준값-후보와-진단
    """
    if kind not in _REWARD_KINDS:
        raise ValueError(f"kind must be one of {_REWARD_KINDS}, got {kind!r}")
    if kind in _MODES:
        return rollout.reward
    if kind == "B6" and floors is None:
        raise ValueError("B6 needs the floors c of the training period")
    values = []
    for day, reward, share, market, free in zip(
        rollout.days, rollout.rewards, rollout.stock_shares, rollout.market_returns, rollout.risk_free, strict=True
    ):
        excess = market - free
        if kind == "B3":
            taken = share * (excess - premium_per_day)
        elif kind == "B4_0.5":
            taken = 0.5 * share * excess
        elif kind == "B4_1":
            taken = share * excess
        elif kind == "B5":
            taken = excess
        elif kind == "B6":
            assert floors is not None
            taken = share * (max(excess, 0.0) - floors.get(day, 0.0))
        else:
            taken = share * max(excess, 0.0)
        values.append(reward - taken)
    if rollout.discount == 1:
        return math.fsum(values)
    return math.fsum(rollout.discount**number * value for number, value in enumerate(values))


def baseline_advantages(
    kind: str,
    samples: Sequence[Rollout],
    rules: Sequence[Rollout],
    *,
    premium_per_day: float = DEFAULT_PREMIUM_PER_DAY,
    floors: Mapping[date, float] | None = None,
) -> tuple[float, ...]:
    """후보 kind의 조합마다 어드밴티지. B0~B2는 그 방식, 나머지는 바꾼 보상(규칙 포함)에 B0이고,
    "+B1"이 붙으면 바꾼 보상에 B1(표준편차로 나누지 않음)이다.

    @doc: knowledge/semantic/design/Backtest.md#6153-장기-보상-기준값-후보와-진단
    """
    if kind not in BASELINES:
        raise ValueError(f"kind must be one of {BASELINES}, got {kind!r}")
    kind, _, paired = kind.partition("+")
    mode = paired or (kind if kind in _MODES else "B0")
    found = [
        [adjusted_reward(item, kind, premium_per_day=premium_per_day, floors=floors) for item in group]
        for group in (samples, rules)
    ]
    return group_advantages(found[0], found[1], mode)


def market_floors(data: PastMarketData, start: date, end: date) -> dict[date, float]:
    """start부터 end까지 날마다 c_t: start부터 t 전날까지의 max(R_m − f, 0)의 평균. 앞선 날이 없으면 0이다.

    @doc: knowledge/semantic/design/Backtest.md#6153-장기-보상-기준값-후보와-진단
    """
    days = [day for day in PastMarketData(data, end).trading_days() if start <= day <= end]
    floors: dict[date, float] = {}
    total, count = 0.0, 0
    for number, day in enumerate(days):
        # 그날의 값은 그 전날까지의 수익률로만 정한다(미래 자료를 쓰지 않음).
        floors[day] = total / count if count else 0.0
        if number == 0:
            continue
        before = data.index_close(days[number - 1])
        market = float(data.index_close(day) / before - 1) if before > 0 else 0.0
        total += max(market - daily_risk_free(data.risk_free_rate(day)), 0.0)
        count += 1
    return floors
