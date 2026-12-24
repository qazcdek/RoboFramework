"""GRPO 운용 시도: 워크포워드 구간마다 앞의 날로 정책을 배우고 고르고, 시험 구간을 그 정책과 기준들로 굴려 견준다.

@doc: knowledge/semantic/design/Experiments.md#55-운용-시도
"""

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any

from roboframework.backtest import (
    AccountLine,
    AllocationResult,
    HoldoutSplit,
    PastMarketData,
    PortfolioSpec,
    ResearchSettings,
    TrainingRound,
    best_round,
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

from .allocation import AllocationSetting, add_fill_spread, line_document, summarize_allocation

ROUNDS_FILE = "rounds.jsonl"
POLICY_FOLDER = "policy"
LATEST_FOLDER = "latest"
FOLDS_FOLDER = "folds"
# 학습·검증·시험 사이를 띄우는 거래일의 최소(Portfolio.md 11.4).
_MIN_GAP_DAYS = 20
_BASELINES = ("initial_policy", "equal_weight", "inverse_volatility")


@dataclass(frozen=True, slots=True)
class _Fold:
    number: int
    training: tuple[date, date]
    validation: tuple[date, date]
    test: tuple[date, date]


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
    """워크포워드 구간마다 앞의 날로 배우고 고른 정책을 시험 구간에서 기준들과 견주고, 이은 결과와 줄을 낸다.

    구간마다 폴더에 바퀴마다 진행과 정책을 남기고, 앞서 멈춘 학습이 있으면 다음 바퀴부터 이어 간다.

    @doc: knowledge/semantic/design/Experiments.md#55-운용-시도
    """
    counts = setting.training_counts()
    gap = max(_MIN_GAP_DAYS, horizon_days)
    days = [day for day in data.trading_days() if start <= day <= end]
    folds = _split_folds(
        days,
        test_days=research.comparison_days,
        count=counts["folds"],
        gap=gap,
        validation_days=counts["validation_days"],
        least_training_days=2 * setting.rebalance_days,
    )
    settings = setting.grpo_settings()
    seed = 0 if setting.seed is None else setting.seed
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
    # 학습과 검증은 첫 체결 씨앗으로, 시험은 씨앗마다 굴린다(E799).
    fills = research.fills()
    reports: list[dict[str, object]] = []
    joined: list[dict[str, list[AccountLine]]] = [{name: [] for name in ("grpo", *_BASELINES)} for _ in fills]
    summaries: list[dict[str, Any]] = []
    for fold in folds:
        place = fold_folder(folder, fold.number)
        place.mkdir(parents=True, exist_ok=True)
        policy, history = _resume(place, settings, seed)

        def save(found: TrainingRound, trained: AllocationPolicy, place: Path = place) -> None:
            saved.append(found)
            _save(place, saved, trained, is_best=found.is_best)

        saved = list(history)
        rounds = train_allocation(
            data=PastMarketData(data, fold.validation[1]),
            portfolios=portfolios,
            policy=policy,
            start=fold.training[0],
            end=fold.training[1],
            validation_start=fold.validation[0],
            validation_end=fold.validation[1],
            rounds=counts["rounds"],
            seed=seed,
            episode_days=counts["episode_days"],
            validation_starts=counts["validation_starts"],
            patience=counts["patience"],
            history=history,
            on_round=save,
            fill=fills[0],
            **setting.long_reward(),
            **common,
        )
        rules: dict[str, AllocationRule] = {
            "grpo": GrpoRule(_read_policy(place / POLICY_FOLDER, settings)),
            "initial_policy": GrpoRule(AllocationPolicy(settings, seed=seed)),
            "equal_weight": EqualWeightRule(),
            "inverse_volatility": InverseVolatilityRule(),
        }
        seen = PastMarketData(data, fold.test[1])
        tests: list[dict[str, AllocationResult]] = [
            {
                name: run_allocation(
                    data=seen,
                    portfolios=portfolios,
                    rule=rule,
                    start=start,
                    end=fold.test[1],
                    keep_history=False,
                    fill=fill,
                    **common,
                )
                for name, rule in rules.items()
            }
            for fill in fills
        ]
        for found, tested_runs in zip(joined, tests, strict=True):
            for name, result in tested_runs.items():
                found[name].extend(line for line in result.lines if line.day >= fold.test[0])
        results = tests[0]
        summary = summarize_allocation(
            results["grpo"],
            split=split,
            rule=setting.rule,
            block_days=setting.rebalance_days,
            since=fold.test[0],
            annualization=research.annualization,
        )
        tested = summary["allocation"]
        split_document = summary["split"]
        summaries.append(tested)
        best = best_round(rounds)
        assert best is not None
        reports.append(
            {
                "number": fold.number,
                "seed": seed,
                **{
                    name: {"start": first.isoformat(), "end": last.isoformat()}
                    for name, (first, last) in (
                        ("training", fold.training), ("validation", fold.validation), ("test", fold.test)
                    )
                },  # fmt: skip
                "round_count": len(rounds),
                "best_round": best.to_document(),
                "stopped_early": len(rounds) < counts["rounds"],
                "resumed_at": len(history) + 1 if history else None,
                "rewards": {
                    name: _rewards(results[name].lines, fold.test[0], setting.rebalance_days)
                    for name in results
                },
                "metrics": tested["metrics"],
                "portfolios": tested["portfolios"],
            }
        )
    first, last = summaries[0], summaries[-1]
    lines = joined[0]["grpo"]
    rewards = estimate_rewards(lines, block_days=setting.rebalance_days)
    allocation: dict[str, object] = {
        "rule": setting.rule,
        "start": first["start"],
        "end": last["end"],
        "day_count": len(lines),
        "decision_count": sum(item["decision_count"] for item in summaries),
        "reward": rewards["reward"],
        "net_return": rewards["net_return"],
        # 계좌가 구간마다 따로라 이은 성과 지표는 없다. 구간마다 folds에 있다.
        "metrics": None,
        **{
            name: str(sum((Decimal(item[name]) for item in summaries), Decimal(0)))
            for name in ("cost", "cost_before_netting", "saved_cost")
        },
        "weights": last["weights"],
        "cash_weight": last["cash_weight"],
        "market": last["market"],
        "portfolios": None,
        "training": {
            "seed": seed,
            "gap_days": gap,
            "fold_count": len(folds),
            **{name: counts[name] for name in ("episode_days", "validation_days", "validation_starts", "patience")},
        },
        "folds": reports,
        "baselines": {name: _joined_rewards(fills, [found[name] for found in joined], setting) for name in _BASELINES},
    }
    add_fill_spread(allocation, fills, [found["grpo"] for found in joined], block_days=setting.rebalance_days)
    summary = {
        "split": split_document,
        "comparison": None,
        "whole": None,
        "folds": [],
        "allocation": allocation,
    }
    return summary, tuple(line_document(line) for line in lines)


def fold_folder(folder: Path, number: int) -> Path:
    """워크포워드 구간 number(1부터)의 폴더.

    @doc: knowledge/semantic/design/Experiments.md#55-운용-시도
    """
    return Path(folder) / FOLDS_FOLDER / str(number)


def check_resumable(folder: Path, seed: int) -> None:
    """시도 폴더의 구간마다 기록한 바퀴의 씨앗이 seed와 다르면 이어 가지 않도록 ValueError.

    @doc: knowledge/semantic/design/Experiments.md#55-운용-시도
    """
    root = Path(folder) / FOLDS_FOLDER
    if not root.is_dir():
        return
    for place in sorted(root.iterdir()):
        if place.is_dir():
            require_same_seed(read_rounds(place), seed)


def _split_folds(
    days: Sequence[date],
    *,
    test_days: int,
    count: int,
    gap: int,
    validation_days: int,
    least_training_days: int,
) -> list[_Fold]:
    """마지막 test_days일을 count개의 시험 구간으로 나누고, 구간마다 앞에 간격·검증·간격·학습을 둔다."""
    if test_days < count:
        raise ValueError(f"cannot split {test_days} comparison days into {count} folds")
    tail = len(days) - test_days
    sizes = [test_days // count + (1 if number < test_days % count else 0) for number in range(count)]
    found = []
    first = tail
    for number, size in enumerate(sizes, start=1):
        validation_last = first - gap - 1
        validation_first = validation_last - validation_days + 1
        training_last = validation_first - gap - 1
        if training_last + 1 < least_training_days:
            raise ValueError(
                f"fold {number}: the training period has {max(training_last + 1, 0)} days, "
                f"less than {least_training_days}; it needs {least_training_days} training days, "
                f"{validation_days} validation days, two gaps of {gap} days and {size} test days "
                f"before the end, but the period from the first day has {len(days)} days"
            )
        found.append(
            _Fold(
                number=number,
                training=(days[0], days[training_last]),
                validation=(days[validation_first], days[validation_last]),
                test=(days[first], days[first + size - 1]),
            )
        )
        first += size
    return found


def read_rounds(folder: Path) -> tuple[TrainingRound, ...]:
    """구간 폴더의 rounds.jsonl. 없으면 빈 것이다.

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
    """구간 폴더에 저장한 바퀴와 마지막 정책이 있으면 그것을, 없으면 씨앗으로 만든 새 정책을 낸다."""
    history = read_rounds(folder)
    require_same_seed(history, seed)
    latest = Path(folder) / LATEST_FOLDER
    if history and latest.is_dir() and (Path(folder) / POLICY_FOLDER).is_dir():
        return _read_policy(latest, settings), history
    return AllocationPolicy(settings, seed=seed), ()


def _read_policy(place: Path, settings: Any) -> AllocationPolicy:
    files = {path.name: path.read_bytes() for path in place.iterdir() if path.is_file()}
    policy = AllocationPolicy.from_files(files)
    if policy.settings != settings:
        raise ValueError("the saved policy has other settings")
    return policy


def _save(folder: Path, rounds: Sequence[TrainingRound], policy: AllocationPolicy, *, is_best: bool) -> None:
    """마지막 정책(최선이면 최선 정책도)과 바퀴들을 바꿔 쓴다. 정책을 먼저 써서, 바퀴가 있으면 그 정책도 있게 한다."""
    files = policy.to_files()
    for name in (LATEST_FOLDER, POLICY_FOLDER) if is_best else (LATEST_FOLDER,):
        place = Path(folder) / name
        place.mkdir(exist_ok=True)
        for file, content in files.items():
            write_atomically(place / file, lambda temporary, content=content: temporary.write_bytes(content))
    text = "".join(
        json.dumps(item.to_document(), ensure_ascii=False, sort_keys=True, allow_nan=False) + "\n"
        for item in rounds
    )
    write_atomically(Path(folder) / ROUNDS_FILE, lambda temporary: temporary.write_text(text, encoding="utf-8"))


def _joined_rewards(
    fills: Sequence[Any], line_sets: Sequence[Sequence[AccountLine]], setting: AllocationSetting
) -> dict[str, object]:
    """이은 줄의 보상과 net_return. 체결 씨앗이 여럿이면 mean은 씨앗의 평균, error는 첫 씨앗의 것이다."""
    found: dict[str, object] = _rewards(line_sets[0], line_sets[0][0].day, setting.rebalance_days)
    add_fill_spread(found, fills, line_sets, block_days=setting.rebalance_days)
    del found["fills"]
    return found


def _rewards(lines: Sequence[AccountLine], since: date, block_days: int) -> dict[str, object]:
    found = estimate_rewards([line for line in lines if line.day >= since], block_days=block_days)
    return {"reward": found["reward"], "net_return": found["net_return"]}
