"""GRPO 학습 고리: 일찍 멈춤, 바퀴의 기록, 틀린 인자. PyTorch가 드는 것은 새 프로세스에서 돌린다.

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
from roboframework.backtest import TrainingRound, should_stop, train_allocation


def _round(number: int, score: float) -> TrainingRound:
    return TrainingRound(
        number=number, seed=0, start=date(2026, 1, 6), portfolios=("a",), decision_count=3, loss=0.1, kl=0.0,
        entropy=1.0, clipped_share=0.0, reward=score, rule_reward=0.0, path_reward=0.0, seconds=0.5,
    )  # fmt: skip


def test_early_stop_and_round_documents() -> None:
    """마지막 patience바퀴가 그 앞의 가장 좋은 점수를 넘지 못하면 멈추고, 바퀴는 JSON으로 오간다.

    @doc: knowledge/semantic/design/Backtest.md#6152-grpo-학습-고리
    """
    rising = [_round(number, number / 10) for number in range(1, 13)]
    assert not should_stop(rising, 10)
    flat = [_round(1, 1.0), *(_round(number, 0.5) for number in range(2, 12))]
    assert should_stop(flat, 10) and not should_stop(flat[:10], 10)
    assert should_stop([_round(1, 1.0), _round(2, 1.0)], 1)
    with pytest.raises(ValueError):
        should_stop(flat, 0)
    item = _round(3, 0.25)
    assert item.score == 0.25
    assert TrainingRound.from_document(item.to_document()) == item
    with pytest.raises(ValueError):
        TrainingRound.from_document({"number": 1})
    # 씨앗이 없는 바퀴 기록은 이어 갈 수 없다.
    document = item.to_document()
    del document["seed"]
    with pytest.raises(ValueError):
        TrainingRound.from_document(document)


def test_a_policy_is_required() -> None:
    """정책이 AllocationPolicy가 아니면 시세를 굴리기 전에 TypeError다.

    @doc: knowledge/semantic/design/Backtest.md#6152-grpo-학습-고리
    """
    with pytest.raises(TypeError, match="policy"):
        train_allocation(
            data=None, portfolios=[], policy=object(), start=date(2026, 1, 5), end=date(2026, 1, 9),
            rounds=1, seed=0, initial_cash=Decimal(10**6), cost_model=ZeroCostModel(),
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
