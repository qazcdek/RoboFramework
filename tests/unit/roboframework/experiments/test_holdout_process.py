"""홀드아웃 평가를 새 프로세스에서: 같은 결과, 그 프로세스의 오류와 죽음을 기회로 세고 기록함.

@doc: knowledge/semantic/design/Experiments.md#8-테스트
"""

import functools
import os
from collections.abc import Callable
from datetime import UTC, date, datetime
from pathlib import Path

import pytest

from roboframework.backtest import (
    HoldoutAlreadyUsedError,
    HoldoutEvaluationError,
    HoldoutEvaluator,
    HoldoutLedger,
    ResearchSettings,
    StoredDailyMarketData,
    train_final_model,
)

NOW = datetime(2025, 1, 10, 3, tzinfo=UTC)
END = date(2025, 1, 10)


def _passes(metrics: object) -> bool:
    return True


@pytest.fixture
def make(data_dir: Path, settings: ResearchSettings) -> Callable[..., HoldoutEvaluator]:
    """시세 폴더를 여는 평가기를 만드는 함수.

    @doc: knowledge/semantic/design/Experiments.md#8-테스트
    """
    data = StoredDailyMarketData(data_dir, end=END)

    def build(directory: Path, **overrides: object) -> HoldoutEvaluator:
        arguments = {
            "data": data,
            "settings": settings,
            "directory": directory,
            "judge": _passes,
            "report": lambda attempt, result: None,
            "clock": lambda: NOW,
        }
        return HoldoutEvaluator(**(arguments | overrides))

    return build


@pytest.fixture
def folder(data_dir: Path, settings: ResearchSettings, experiment: Callable, tmp_path: Path) -> Path:
    """열린 구간의 끝으로 학습해 저장한 모델 폴더.

    @doc: knowledge/semantic/design/Experiments.md#8-테스트
    """
    saved = tmp_path / "model"
    train_final_model(
        data=StoredDailyMarketData(data_dir, end=END),
        as_of=END,
        experiment=experiment(),
        settings=settings,
        folder=saved,
        version="1.0.0",
    )
    return saved


def test_new_process_gives_the_same_result(
    make: Callable, folder: Path, data_dir: Path, tmp_path: Path
) -> None:
    """새 프로세스에서 평가해도 이 프로세스에서 평가한 것과 지표와 결과가 같다.

    @doc: knowledge/semantic/design/Backtest.md#73-새-프로세스에서-평가하기
    """
    reports = []
    here = make(tmp_path / "here").evaluate(folder)
    isolated = make(
        tmp_path / "isolated",
        load_data=functools.partial(StoredDailyMarketData, data_dir, end=END),
        report=lambda attempt, result: reports.append(result),
    ).evaluate(folder)
    assert isolated == here
    ((result,),) = [reports]
    assert result.metrics == here.metrics
    assert result.trades
    (attempt,) = HoldoutLedger(tmp_path / "isolated", limit=3).attempts()
    assert attempt.passed is True and attempt.error is None


@pytest.mark.parametrize(
    ("load", "message"),
    [
        (lambda tmp_path: functools.partial(StoredDailyMarketData, tmp_path / "empty", end=END), "MissingMarketDataError"),
        (lambda tmp_path: functools.partial(os._exit, 9), "ended without a result, exit code 9"),
    ],
    ids=["error", "death"],
)
def test_failure_or_death_uses_up_the_chance(
    make: Callable, folder: Path, tmp_path: Path, load: Callable, message: str
) -> None:
    """새 프로세스가 오류를 내거나 죽어도 부른 쪽은 살아서 장부에 적고, 그 평가를 기회 하나로 센다.

    @doc: knowledge/semantic/design/Backtest.md#73-새-프로세스에서-평가하기
    """
    directory = tmp_path / "ledger"
    with pytest.raises(HoldoutEvaluationError) as caught:
        make(directory, load_data=load(tmp_path)).evaluate(folder)
    assert caught.value.__cause__ is None and caught.value.__context__ is None
    ledger = HoldoutLedger(directory, limit=3)
    (attempt,) = ledger.attempts()
    assert message in attempt.error
    assert attempt.passed is None and attempt.metrics is None
    assert ledger.count() == 1
    with pytest.raises(HoldoutAlreadyUsedError):
        make(directory).evaluate(folder)


def test_loader_must_be_picklable(make: Callable, tmp_path: Path) -> None:
    """새 프로세스로 넘길 수 없는 함수는 시도를 적기 전에, 만들 때 거부한다.

    @doc: knowledge/semantic/design/Backtest.md#73-새-프로세스에서-평가하기
    """
    with pytest.raises(TypeError, match="picklable"):
        make(tmp_path / "ledger", load_data=lambda: None)
    with pytest.raises(TypeError, match="callable"):
        make(tmp_path / "ledger", load_data=3)
    assert HoldoutLedger(tmp_path / "ledger", limit=3).count() == 0
