"""GRPO 학습 고리: 최선 바퀴와 멈춤, 바퀴의 기록, 틀린 인자. PyTorch가 드는 것은 새 프로세스에서 돌린다.

@doc: knowledge/semantic/design/Backtest.md#10-테스트
"""

import importlib.util
import subprocess
import sys
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest

from roboframework.allocation import ZeroCostModel
from roboframework.backtest import TrainingRound, best_round, should_stop, train_allocation


def _round(number: int, validation: float, *, is_best: bool = False) -> TrainingRound:
    return TrainingRound(
        number=number, seed=0, start=date(2026, 1, 6), end=date(2026, 2, 6), portfolios=("a",),
        decision_count=3, loss=0.1, kl=0.0, entropy=1.0, clipped_share=0.0, reward=0.2, rule_reward=0.0,
        path_reward=0.0, validation_reward=validation, validation_error=0.01, is_best=is_best, seconds=0.5,
    )  # fmt: skip


def test_stopping_by_the_best_round_and_round_documents() -> None:
    """최선이 patience바퀴 동안 바뀌지 않으면 멈추고, 바퀴는 JSON으로 오간다.

    @doc: knowledge/semantic/design/Backtest.md#6152-grpo-학습-고리
    """
    assert best_round([]) is None and not should_stop([], 1)
    rounds = [_round(1, 0.1, is_best=True), _round(2, 0.3, is_best=True)]
    rounds += [_round(number, 0.2) for number in range(3, 12)]
    assert best_round(rounds) == rounds[1]
    # 최선(2번) 뒤로 9바퀴가 지났다.
    assert not should_stop(rounds, 10) and should_stop(rounds, 9)
    assert should_stop([*rounds, _round(12, 0.2)], 10)
    with pytest.raises(ValueError):
        should_stop(rounds, 0)
    item = rounds[1]
    assert TrainingRound.from_document(item.to_document()) == item
    with pytest.raises(ValueError):
        TrainingRound.from_document({"number": 1})
    # 씨앗이나 최선 표시가 없는 바퀴 기록은 이어 갈 수 없다.
    for name in ("seed", "is_best", "validation_reward"):
        document = item.to_document()
        del document[name]
        with pytest.raises(ValueError):
            TrainingRound.from_document(document)


def test_a_policy_is_required() -> None:
    """정책이 AllocationPolicy가 아니면 시세를 굴리기 전에 TypeError다.

    @doc: knowledge/semantic/design/Backtest.md#6152-grpo-학습-고리
    """
    with pytest.raises(TypeError, match="policy"):
        train_allocation(
            data=None, portfolios=[], policy=object(), start=date(2026, 1, 5), end=date(2026, 1, 9),
            validation_start=date(2026, 1, 12), validation_end=date(2026, 1, 16), rounds=1, seed=0,
            initial_cash=Decimal(10**6), cost_model=ZeroCostModel(),
        )  # type: ignore[arg-type]  # fmt: skip


@pytest.mark.skipif(importlib.util.find_spec("torch") is None, reason="PyTorch is not installed")
def test_cases_with_torch_pass_in_a_new_process() -> None:
    """XGBoost가 계산한 프로세스에 PyTorch를 가져오면 프로그램이 죽으므로 나눠 돌린다.

    @doc: knowledge/semantic/design/Backtest.md#6152-grpo-학습-고리
    """
    cases = Path(__file__).with_name("allocation_training_cases.py")
    run = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", str(cases)],
        capture_output=True,
        text=True,
        cwd=Path(__file__).parents[4],
    )
    assert run.returncode == 0, run.stdout + run.stderr
