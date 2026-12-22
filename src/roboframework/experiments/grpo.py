"""GRPO 운용 시도: 학습 구간에서 정책을 배우고, 평가 구간을 학습한 정책과 기준들로 굴려 견준다.

@doc: knowledge/semantic/design/Experiments.md#55-운용-시도
"""

import json
from collections.abc import Mapping, Sequence
from datetime import date
from pathlib import Path
from typing import Any

from roboframework.backtest import (
    AllocationResult,
    HoldoutSplit,
    PastMarketData,
    PortfolioSpec,
    ResearchSettings,
    TrainingRound,
    estimate_rewards,
    run_allocation,
    train_allocation,
)
from roboframework.models import (
    AllocationPolicy,
    AllocationRule,
    EqualWeightRule,
    GrpoRule,
    InverseVolatilityRule,
)
from roboframework.storage.files import write_atomically

from .allocation import AllocationSetting, line_document, summarize_allocation

ROUNDS_FILE = "rounds.jsonl"
POLICY_FOLDER = "policy"
# 학습과 평가 사이를 띄우는 거래일의 최소(Portfolio.md 11.4).
_MIN_GAP_DAYS = 20


def run_grpo_trial(
    *,
    data: PastMarketData,
    portfolios: Sequence[PortfolioSpec],
    setting: AllocationSetting,
    research: ResearchSettings,
    split: HoldoutSplit,
    start: date,
    end: date,
    horizon_days: int,
    benchmark: Mapping[date, float],
    folder: Path,
) -> tuple[dict[str, object], tuple[dict[str, object], ...]]:
    """학습 구간에서 정책을 배우고(폴더에 바퀴마다 진행과 정책을 남김) 평가 구간의 결과와 줄을 낸다.

    폴더에 앞서 멈춘 학습의 바퀴와 정책이 있으면 다음 바퀴부터 이어 간다.

    @doc: knowledge/semantic/design/Experiments.md#55-운용-시도
    """
    days = [day for day in data.trading_days() if start <= day <= end]
    if len(days) <= research.comparison_days:
        raise ValueError(
            f"the validation period has {len(days)} days, not more than {research.comparison_days}"
        )
    evaluation = days[-research.comparison_days]
    gap = max(_MIN_GAP_DAYS, horizon_days)
    last = days.index(evaluation) - gap
    if last < 2 * setting.rebalance_days:
        raise ValueError(f"the training period is too short: {max(last + 1, 0)} days")
    training_end = days[last]
    settings = setting.grpo_settings()
    seed = 0 if setting.seed is None else setting.seed
    policy, history = _resume(folder, settings, seed)
    common: dict[str, Any] = {
        "initial_cash": research.initial_cash,
        "cost_model": research.cost_model,
        "costs": research.trade_costs,
        "skip_threshold": research.skip_threshold,
        "annualization": research.annualization,
        "rebalance_days": setting.rebalance_days,
        "settings_days": setting.settings_days,
        "risk_aversion": setting.risk_aversion,
        "benchmark": benchmark,
    }

    def save(found: TrainingRound, trained: AllocationPolicy) -> None:
        saved.append(found)
        _save(folder, saved, trained)

    saved = list(history)
    rounds = train_allocation(
        data=PastMarketData(data, training_end),
        portfolios=portfolios,
        policy=policy,
        start=start,
        end=training_end,
        rounds=setting.rounds,
        seed=seed,
        history=history,
        on_round=save,
        **common,
    )
    rules: dict[str, AllocationRule] = {
        "grpo": GrpoRule(policy),
        "initial_policy": GrpoRule(AllocationPolicy(settings, seed=seed)),
        "equal_weight": EqualWeightRule(),
        "inverse_volatility": InverseVolatilityRule(),
    }
    results: dict[str, AllocationResult] = {
        name: run_allocation(
            data=data,
            portfolios=portfolios,
            rule=rule,
            start=start,
            end=end,
            keep_history=False,
            **common,
        )
        for name, rule in rules.items()
    }
    trained = results["grpo"]
    summary = summarize_allocation(
        trained,
        split=split,
        rule=setting.rule,
        block_days=setting.rebalance_days,
        since=evaluation,
        annualization=research.annualization,
    )
    allocation = summary["allocation"]
    assert isinstance(allocation, dict)
    allocation["training"] = {
        "start": start.isoformat(),
        "end": training_end.isoformat(),
        "evaluation_start": evaluation.isoformat(),
        "gap_days": gap,
        "round_count": len(rounds),
        "stopped_early": len(rounds) < setting.rounds,
        "resumed_at": len(history) + 1 if history else None,
        "seed": seed,
        "last_round": rounds[-1].to_document(),
    }
    allocation["baselines"] = {
        name: _rewards(results[name], evaluation, setting.rebalance_days)
        for name in ("initial_policy", "equal_weight", "inverse_volatility")
    }
    lines = tuple(line_document(line) for line in trained.lines if line.day >= evaluation)
    return summary, lines


def read_rounds(folder: Path) -> tuple[TrainingRound, ...]:
    """시도 폴더의 rounds.jsonl. 없으면 빈 것이다.

    @doc: knowledge/semantic/design/Experiments.md#55-운용-시도
    """
    path = Path(folder) / ROUNDS_FILE
    if not path.exists():
        return ()
    return tuple(
        TrainingRound.from_document(json.loads(text))
        for text in path.read_text(encoding="utf-8").splitlines()
        if text.strip()
    )


def require_same_seed(rounds: Sequence[TrainingRound], seed: int) -> None:
    """기록한 바퀴의 씨앗이 seed와 다르면 이어 가지 않도록 ValueError.

    @doc: knowledge/semantic/design/Experiments.md#55-운용-시도
    """
    used = sorted({item.seed for item in rounds} - {seed})
    if used:
        raise ValueError(
            f"the stopped GRPO trial was trained with seed {used[0]}, but the setting has seed {seed}; "
            f"run it with seed {used[0]} to continue"
        )


def _resume(
    folder: Path, settings: Any, seed: int
) -> tuple[AllocationPolicy, tuple[TrainingRound, ...]]:
    """저장한 바퀴와 정책이 있으면 그것을, 없으면 씨앗으로 만든 새 정책을 낸다."""
    history = read_rounds(folder)
    require_same_seed(history, seed)
    policy_folder = Path(folder) / POLICY_FOLDER
    if history and policy_folder.is_dir():
        files = {path.name: path.read_bytes() for path in policy_folder.iterdir() if path.is_file()}
        policy = AllocationPolicy.from_files(files)
        if policy.settings != settings:
            raise ValueError("the saved policy has other settings")
        return policy, history
    return AllocationPolicy(settings, seed=seed), ()


def _save(folder: Path, rounds: Sequence[TrainingRound], policy: AllocationPolicy) -> None:
    """바퀴들과 그 뒤의 정책을 바꿔 쓴다. 정책을 먼저 써서, 바퀴가 있으면 그 정책도 있게 한다."""
    policy_folder = Path(folder) / POLICY_FOLDER
    policy_folder.mkdir(exist_ok=True)
    for name, content in policy.to_files().items():
        write_atomically(policy_folder / name, lambda temporary, content=content: temporary.write_bytes(content))
    text = "".join(
        json.dumps(item.to_document(), ensure_ascii=False, sort_keys=True, allow_nan=False) + "\n"
        for item in rounds
    )
    write_atomically(Path(folder) / ROUNDS_FILE, lambda temporary: temporary.write_text(text, encoding="utf-8"))


def _rewards(result: AllocationResult, since: date, block_days: int) -> dict[str, object]:
    found = estimate_rewards([line for line in result.lines if line.day >= since], block_days=block_days)
    return {"reward": found["reward"], "net_return": found["net_return"]}
