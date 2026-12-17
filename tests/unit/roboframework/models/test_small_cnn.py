"""작은 CNN 구조 테스트 가운데 PyTorch를 가져오지 않는 것과, 가져오는 것을 새 프로세스에서 돌리기.

@doc: knowledge/semantic/design/Models.md#124-작은-cnn
"""

import importlib.util
import json
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from roboframework.features import Column, ColumnScope
from roboframework.models import (
    BoostedTrees,
    ExperimentError,
    RankLinear,
    SmallCnn,
    choose_architecture_device,
    experiment_from_json,
)

PARAMS: dict[str, int | float] = {
    "dropout": 0.5,
    "filters": 8,
    "learning_rate": 0.001,
    "max_epochs": 20,
    "weight_decay": 0.01,
    "width": 5,
}
needs_torch = pytest.mark.skipif(
    importlib.util.find_spec("torch") is None, reason="PyTorch is not installed"
)


def _columns(count: int = 2, length: int = 60) -> tuple[Column, ...]:
    return tuple(Column(f"path_{n}", ColumnScope.SEQUENCE, length) for n in range(count))


@needs_torch
def test_cases_with_torch_pass_in_a_new_process() -> None:
    """XGBoost가 계산한 프로세스에 PyTorch를 가져오면 프로그램이 죽으므로 나눠 돌린다.

    @doc: knowledge/semantic/design/Models.md#126-라이브러리
    """
    cases = Path(__file__).with_name("small_cnn_cases.py")
    run = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", str(cases)],
        capture_output=True,
        text=True,
        cwd=Path(__file__).parents[4],
    )
    assert run.returncode == 0, run.stdout + run.stderr


class TestChecks:
    """SmallCnn: 받는 열과 설정값.

    @doc: knowledge/semantic/design/Models.md#124-작은-cnn
    """

    def test_columns(self) -> None:
        part = SmallCnn()
        stock = Column("stock", ColumnScope.STOCK)
        for columns, message in [
            ((), "many days"),
            ((stock,), "many days"),
            ((*_columns(), stock), "many days"),
            ((*_columns(1), Column("other", ColumnScope.SEQUENCE, 20)), "same length"),
            (_columns(length=13), "too short for a width of 5; need at least 14"),
        ]:
            with pytest.raises(ValueError, match=message):
                part.check_columns(columns, PARAMS)
        for count in (1, 2, 30):
            part.check_columns(_columns(count, length=14), PARAMS)

    def test_params(self) -> None:
        part = SmallCnn()
        assert part.normalize(PARAMS) == PARAMS
        for change in ({"width": 4}, {"dropout": 0.9}, {"filters": 1}):
            with pytest.raises(ValueError):
                part.normalize(PARAMS | change)

    def test_other_architectures_reject_sequences(self) -> None:
        stock = Column("stock", ColumnScope.STOCK)
        for part in (RankLinear(), BoostedTrees()):
            with pytest.raises(ValueError):
                part.check_columns((stock, *_columns(1)), {})

    def test_experiment_files(self, experiment_document: dict[str, Any]) -> None:
        experiment_document["features"] = [
            {"name": "trading_value_path", "params": {"days": 60}},
            {"name": "price_path", "params": {"days": 60}},
        ]
        experiment_document["architecture"] = {"name": "small_cnn", "params": PARAMS}
        experiment = experiment_from_json(json.dumps(experiment_document))
        assert experiment.window == 80
        assert [(column.name, column.length) for column in experiment.columns] == [
            ("price_path_60d", 60),
            ("trading_value_path_60d", 60),
        ]
        experiment_document["features"].append({"name": "volatility", "params": {"days": 60}})
        with pytest.raises(ExperimentError, match="no others"):
            experiment_from_json(json.dumps(experiment_document))
        experiment_document["architecture"] = {
            "name": "rank_linear_with_average",
            "params": {"uses_market_trend": False},
        }
        with pytest.raises(ExperimentError, match="many days"):
            experiment_from_json(json.dumps(experiment_document))


    def test_alpha_channels(self, experiment_document: dict[str, Any]) -> None:
        experiment_document["features"] = [
            {"name": "price_path", "params": {"days": 60}},
            {"name": "formula_path", "params": {"days": 60, "text": "rank(returns)"}},
            {"name": "formula_path", "params": {"days": 60, "text": "close/ts_max(high,120)"}},
        ]
        experiment_document["architecture"] = {"name": "small_cnn", "params": PARAMS}
        experiment = experiment_from_json(json.dumps(experiment_document))
        assert (experiment.window, experiment.uses_full_bars) == (179, True)
        # 순위와 기간에 맞춘 흐름은 이미 크기가 정해져 있다.
        assert [column.needs_scaling for column in experiment.columns].count(True) == 1
        assert not experiment.columns[-1].needs_scaling


class TestDevices:
    """PyTorch가 없을 때. 이 프로세스에는 PyTorch를 가져오지도 않는다.

    @doc: knowledge/semantic/design/Models.md#128-장치-선택
    """

    @pytest.mark.parametrize("missing", ["torch", "safetensors"])
    @pytest.mark.parametrize("requested", ["auto", "cpu"])
    def test_missing_library(
        self, monkeypatch: pytest.MonkeyPatch, missing: str, requested: str
    ) -> None:
        monkeypatch.setitem(sys.modules, missing, None)
        with pytest.raises(ImportError, match="uv sync --extra cnn`, or --extra cnn-cpu"):
            choose_architecture_device(SmallCnn(), requested)
