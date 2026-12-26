"""GRPO 운용 시도: 워크포워드 구간마다 앞의 날로 정책을 배우고 고르고, 시험 구간을 그 정책과 기준들로 굴려 견준다.

@doc: knowledge/semantic/design/Experiments.md#55-운용-시도
"""

import hashlib
import json
import math
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

from roboframework.backtest import (
    AccountLine,
    HoldoutSplit,
    PastMarketData,
    PortfolioSpec,
    ResearchSettings,
    TrainingRound,
    best_round,
    estimate_rewards,
    run_allocation,
    should_stop,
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
# 구간마다 시험(체결 씨앗과 규칙마다) 하나의 결과.
# @doc: knowledge/semantic/design/Experiments.md#55-운용-시도
TESTS_FOLDER = "tests"
# latest/ 안의 학습 상태: 가중치, Adam의 상태, 마지막 바퀴.
# @doc: knowledge/semantic/design/Experiments.md#55-운용-시도
STATE_FILE = "training.safetensors"
# 학습·검증·시험 사이를 띄우는 거래일의 최소(Portfolio.md 11.4).
_MIN_GAP_DAYS = 20
_BASELINES = ("initial_policy", "equal_weight", "inverse_volatility")


# 다음 바퀴의 시간은 마지막 몇 바퀴 가운데 가장 긴 것으로 어림한다.
_RECENT_ROUNDS = 3
# 마지막 바퀴의 뽑는 폭이 처음의 이만큼보다 좁으면 탐색이 닫힌 것이다(EngineAgents.md 18.4).
_CLOSED_WIDTH = 0.1


class TrainingPaused(Exception):
    """다음 바퀴나 시험이 정한 시각 안에 끝나지 않을 것 같아 그 앞에서 멈췄다. 마친 것은 모두 저장했다.

    @doc: knowledge/semantic/design/Experiments.md#55-운용-시도
    """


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
    stop_at: datetime | None = None,
) -> tuple[dict[str, object], tuple[dict[str, object], ...]]:
    """워크포워드 구간마다 앞의 날로 배우고 고른 정책을 시험 구간에서 기준들과 견주고, 이은 결과와 줄을 낸다.

    구간마다 폴더에 바퀴마다 진행과 정책을 남기고, 앞서 멈춘 학습이 있으면 다음 바퀴부터 이어 간다.
    stop_at을 주면 다음 바퀴나 시험이 그 시각 안에 끝나지 않을 것 같을 때 그 앞에서 TrainingPaused를 낸다.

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
    widths: list[float] = []
    window = _Window(stop_at)
    for fold in folds:
        place = fold_folder(folder, fold.number)
        place.mkdir(parents=True, exist_ok=True)
        policy, history, restarted_at = _resume(place, settings, seed)

        def save(
            found: TrainingRound, trained: AllocationPolicy, place: Path = place, restarted_at: int | None = restarted_at
        ) -> None:
            saved.append(found)
            _save(place, saved, trained, is_best=found.is_best, restarted_at=restarted_at)
            window.trained(saved)
            if more_rounds(saved):
                window.before_round()

        def more_rounds(done: Sequence[TrainingRound]) -> bool:
            return len(done) < counts["rounds"] and not should_stop(done, counts["patience"])

        saved = list(history)
        window.trained(saved, is_new=False)
        if more_rounds(saved):
            window.before_round()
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
        key = {
            "rounds": len(rounds),
            "policy": hashlib.sha256((place / POLICY_FOLDER / "weights.safetensors").read_bytes()).hexdigest(),
            "seed": seed,
            "start": start.isoformat(),
            "test": [day.isoformat() for day in fold.test],
        }
        tests: list[dict[str, tuple[AccountLine, ...]]] = [{} for _ in fills]
        for number, fill in enumerate(fills):
            for name, rule in rules.items():
                path = place / TESTS_FOLDER / f"{number}-{name}.json"
                document = _read_test(path, key)
                if document is None:
                    window.before_test()
                    began = time.monotonic()
                    result = run_allocation(
                        data=seen,
                        portfolios=portfolios,
                        rule=rule,
                        start=start,
                        end=fold.test[1],
                        keep_history=False,
                        fill=fill,
                        **common,
                    )
                    # 시험 하나마다 적어, 멈췄다 이을 때 다시 굴리지 않는다.
                    document = _write_test(
                        path,
                        {
                            "key": key,
                            "seconds": round(time.monotonic() - began, 3),
                            "lines": [line_document(line) for line in result.lines if line.day >= fold.test[0]],
                            "summary": summarize_allocation(
                                result,
                                split=split,
                                rule=setting.rule,
                                block_days=setting.rebalance_days,
                                since=fold.test[0],
                                annualization=research.annualization,
                            )
                            if number == 0 and name == "grpo"
                            else None,
                        },
                    )
                    window.tested(document["seconds"])
                tests[number][name] = tuple(_line(item) for item in document["lines"])
        for found, tested_runs in zip(joined, tests, strict=True):
            for name, tested_lines in tested_runs.items():
                found[name].extend(tested_lines)
        results = tests[0]
        summary = _read_test(place / TESTS_FOLDER / "0-grpo.json", key)["summary"]  # type: ignore[index]
        tested = summary["allocation"]
        split_document = summary["split"]
        summaries.append(tested)
        best = best_round(rounds)
        assert best is not None
        widths.append(_width_ratio(place / LATEST_FOLDER, settings, seed))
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
                "optimizer_restarted_at": restarted_at,
                "rewards": {
                    name: _rewards(results[name], fold.test[0], setting.rebalance_days)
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
    allocation |= _view_values(joined, folds, setting.rebalance_days)
    allocation |= {
        # 씨앗 하나로 배운다. 씨앗 셋의 차이는 셋을 함께 배우는 일이 생기면 잰다.
        "seed_spread": None,
        "exploration": {
            "entropy_end": _weight_entropy([line for line in lines if line.day >= folds[-1].test[0]]),
            "width_ratio": min(widths),
            "closed": min(widths) < _CLOSED_WIDTH,
        },
        "rounds_done": sum(item["round_count"] for item in reports),  # type: ignore[misc]
        "stopped_early": any(item["stopped_early"] for item in reports),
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


class _Window:
    """정한 시각까지의 남은 시간. 다음 걸음(바퀴 하나나 시험 하나)이 그 안에 끝나지 않을 것 같으면 멈춘다.

    이 실행의 첫 걸음은 시각이 지나지 않았으면 시작한다. 어림이 창보다 길어도 부를 때마다 한 걸음은 나아간다.
    """

    def __init__(self, stop_at: datetime | None) -> None:
        self._stop_at = stop_at
        self._moved = False
        self._round = 0.0
        self._test: float | None = None

    def trained(self, rounds: Sequence[TrainingRound], *, is_new: bool = True) -> None:
        if rounds:
            self._round = max(item.seconds for item in rounds[-_RECENT_ROUNDS:])
        self._moved = self._moved or is_new

    def tested(self, seconds: float) -> None:
        self._test = max(seconds, self._test or 0.0)
        self._moved = True

    def before_round(self) -> None:
        self._check(self._round)

    def before_test(self) -> None:
        # 이 실행에서 아직 시험을 재지 않았으면 한 바퀴의 시간으로 어림한다.
        self._check(self._round if self._test is None else self._test)

    def _check(self, seconds: float) -> None:
        if self._stop_at is None:
            return
        if datetime.now(UTC) + timedelta(seconds=seconds if self._moved else 0.0) >= self._stop_at:
            raise TrainingPaused(f"the next step would not end before {self._stop_at.isoformat()}")


def _read_test(path: Path, key: Mapping[str, object]) -> dict[str, Any] | None:
    """적어 둔 시험 하나. 없거나 다른 정책, 다른 기간의 것이면 None(다시 굴린다)."""
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError):
        return None
    return document if isinstance(document, dict) and document.get("key") == key else None


def _write_test(path: Path, document: Mapping[str, object]) -> dict[str, Any]:
    text = json.dumps(document, ensure_ascii=False, sort_keys=True, allow_nan=False)
    write_atomically(path, lambda temporary: temporary.write_text(text, encoding="utf-8"))
    return json.loads(text)


def _line(document: Mapping[str, Any]) -> AccountLine:
    """line_document의 값을 되돌린다."""
    return AccountLine(
        day=date.fromisoformat(document["day"]),
        weights={name: Decimal(value) for name, value in document["weights"].items()},
        **{name: document[name] for name in ("daily_return", "risk_free", "reward", "decided")},
        **{
            name: Decimal(document[name])
            for name in ("equity", "cost", "cost_before_netting", "saved_cost", "cash_weight")
        },
    )


def _view_values(
    joined: Sequence[Mapping[str, Sequence[AccountLine]]], folds: Sequence[_Fold], block_days: int
) -> dict[str, object]:
    """단순한 규칙 둘과 견준 날마다 보상의 차이. 두 규칙 가운데 차이의 t값이 작은 쪽을 앞에 둔다."""

    def excess(rule: str) -> list[AccountLine]:
        # 체결 씨앗이 여럿이면 날마다의 차이를 씨앗으로 평균한다.
        rows = zip(*(zip(found["grpo"], found[rule], strict=True) for found in joined), strict=True)
        return [
            replace(row[0][0], reward=math.fsum(own.reward - other.reward for own, other in row) / len(row))
            for row in rows
        ]

    def mean(lines: Sequence[AccountLine], fold: _Fold) -> float:
        inside = [line.reward for line in lines if fold.test[0] <= line.day <= fold.test[1]]
        return math.fsum(inside) / len(inside)

    differences = {name: excess(name) for name in ("equal_weight", "inverse_volatility")}
    found = {name: estimate_rewards(lines, block_days=block_days)["reward"] for name, lines in differences.items()}

    def score(name: str) -> float:
        value = found[name]
        return value["mean"] / value["error"] if value["error"] else value["mean"]

    harder = min(found, key=score)
    return {
        "walk_forward": [
            {
                "start": fold.test[0].isoformat(),
                "end": fold.test[1].isoformat(),
                "excess_vs_rules": mean(differences[harder], fold),
                "excess_vs_equal": mean(differences["equal_weight"], fold),
            }
            for fold in folds
        ],
        "excess_rule": harder,
        "mean_excess": found[harder]["mean"],
        "excess_error": found[harder]["error"],
    }


def _weight_entropy(lines: Sequence[AccountLine]) -> float:
    """평균 배분(현금 포함)의 엔트로피 ÷ ln(포트폴리오 수 + 1). 고르게 나누면 1, 하나에 몰면 0이다."""
    names = sorted({name for line in lines for name in line.weights})
    means = [math.fsum(float(line.weights.get(name, 0)) for line in lines) / len(lines) for name in names]
    means.append(math.fsum(float(line.cash_weight) for line in lines) / len(lines))
    total = math.fsum(max(value, 0.0) for value in means)
    if total <= 0:
        return 0.0
    shares = [value / total for value in means if value > 0]
    return -math.fsum(share * math.log(share) for share in shares) / math.log(len(means))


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
) -> tuple[AllocationPolicy, tuple[TrainingRound, ...], int | None]:
    """구간 폴더의 마지막 정책(Adam의 상태까지)과 바퀴들, Adam을 새로 시작한 바퀴. 없으면 씨앗으로 만든 새 정책이다."""
    history = read_rounds(folder)
    require_same_seed(history, seed)
    latest = Path(folder) / LATEST_FOLDER
    state = latest / STATE_FILE
    if state.exists():
        policy, last, restarted_at = _read_state(state, settings)
        require_same_seed([last], seed)
        if last.number == len(history) + 1:
            # 상태를 쓴 뒤 나머지를 쓰다가 죽었다. 그 바퀴는 끝났으므로 나머지를 마저 쓴다.
            history = (*history, last)
            _save(folder, history, policy, is_best=last.is_best, restarted_at=restarted_at)
        if history and last == history[-1]:
            return policy, history, restarted_at
    if history and latest.is_dir() and (Path(folder) / POLICY_FOLDER).is_dir():
        # 상태를 적기 전의 시도다. 정책만 잇고 Adam은 새로 시작한다.
        return _read_policy(latest, settings), history, len(history) + 1
    return AllocationPolicy(settings, seed=seed), (), None


def _write_state(path: Path, policy: AllocationPolicy, last: TrainingRound, restarted_at: int | None) -> None:
    """정책의 가중치와 Adam의 상태, 그 바퀴의 기록을 파일 하나로 쓴다. 반쪽만 앞선 상태가 생기지 않게 한다."""
    from safetensors.torch import load, save

    files = policy.to_files()
    tensors = {f"weight.{name}": value for name, value in load(files["weights.safetensors"]).items()}
    # models의 정책은 Adam의 상태를 내는 메서드가 없어 최적화기를 바로 읽는다. 차례는 가중치를 만든 차례다.
    for number, values in policy._optimizer.state_dict()["state"].items():
        for name, value in values.items():
            tensors[f"adam.{number}.{name}"] = value.detach().cpu().contiguous()
    metadata = {
        "policy": files["policy.json"].decode(),
        "round": json.dumps(last.to_document(), sort_keys=True, allow_nan=False),
        "restarted_at": json.dumps(restarted_at),
    }
    content = save(tensors, metadata=metadata)
    write_atomically(path, lambda temporary: temporary.write_bytes(content))


def _read_state(path: Path, settings: Any) -> tuple[AllocationPolicy, TrainingRound, int | None]:
    from safetensors import SafetensorError, safe_open
    from safetensors.torch import load_file, save

    try:
        with safe_open(path, framework="pt") as opened:
            metadata = opened.metadata()
        tensors = load_file(path)
        last = TrainingRound.from_document(json.loads(metadata["round"]))
        restarted_at = json.loads(metadata["restarted_at"])
        weights = {name.removeprefix("weight."): value for name, value in tensors.items() if name.startswith("weight.")}
        policy = AllocationPolicy.from_files(
            {"policy.json": metadata["policy"].encode(), "weights.safetensors": save(weights)}
        )
    except (SafetensorError, KeyError, TypeError) as error:
        raise ValueError(f"cannot read the training state {path}: {error!r}") from error
    if policy.settings != settings:
        raise ValueError("the saved policy has other settings")
    state: dict[int, dict[str, Any]] = {}
    for name, value in tensors.items():
        if name.startswith("adam."):
            _, number, part = name.split(".")
            state.setdefault(int(number), {})[part] = value
    if state:
        groups = policy._optimizer.state_dict()["param_groups"]
        policy._optimizer.load_state_dict({"state": state, "param_groups": groups})
    return policy, last, restarted_at


def _read_policy(place: Path, settings: Any) -> AllocationPolicy:
    files = {path.name: path.read_bytes() for path in place.iterdir() if path.is_file()}
    policy = AllocationPolicy.from_files(files)
    if policy.settings != settings:
        raise ValueError("the saved policy has other settings")
    return policy


def _width_ratio(latest: Path, settings: Any, seed: int) -> float:
    """마지막 바퀴의 뽑는 폭 σ ÷ 처음 σ. 저장하는 가중치 파일의 log_sigma로 잰다."""
    from safetensors.numpy import load

    def log_sigma(policy: AllocationPolicy) -> float:
        return float(load(bytes(policy.to_files()["weights.safetensors"]))["log_sigma"][0])

    return math.exp(log_sigma(_read_policy(latest, settings)) - log_sigma(AllocationPolicy(settings, seed=seed)))


def _save(
    folder: Path,
    rounds: Sequence[TrainingRound],
    policy: AllocationPolicy,
    *,
    is_best: bool,
    restarted_at: int | None = None,
) -> None:
    """마지막 상태, 마지막 정책(최선이면 최선 정책도), 바퀴들을 차례로 바꿔 쓴다.

    상태 파일에 그 바퀴가 통째로 들어, 사이에서 죽어도 이을 때 나머지를 마저 쓴다.
    """
    files = policy.to_files()
    (Path(folder) / LATEST_FOLDER).mkdir(exist_ok=True)
    _write_state(Path(folder) / LATEST_FOLDER / STATE_FILE, policy, rounds[-1], restarted_at)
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
