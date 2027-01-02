"""장치 선택 테스트. NVIDIA GPU는 가짜 환경으로만 본다.

@doc: knowledge/semantic/design/Models.md#128-장치-선택
"""

import importlib
import json
import sys
from collections.abc import Mapping
from typing import Any

import pytest

from roboframework.features import Column, ColumnScope, ExampleDay, FeatureDay, TrainingExamples
from roboframework.models import (
    AcceleratedArchitecture,
    Architecture,
    BoostedTrees,
    Device,
    DeviceError,
    DeviceUse,
    FittedModel,
    Library,
    RankLinear,
    choose_architecture_device,
    choose_device,
)
from roboframework.models.architecture import fit_architecture, load_architecture

backend = importlib.import_module("roboframework.models._xgboost")
COLUMNS = (Column("one", ColumnScope.STOCK),)
EXAMPLES = TrainingExamples(
    columns=COLUMNS,
    horizon_days=2,
    days=tuple(
        ExampleDay(
            features=FeatureDay(
                columns=COLUMNS,
                stock_rows=tuple((float(row),) for row in range(30)),
                universe_values=(),
            ),
            targets=tuple(0.001 * (row > 14) for row in range(30)),
        )
        for _ in range(16)
    ),
)
PARAMS = {
    "depth": 1,
    "feature_share": 1.0,
    "l2": 0.0,
    "learning_rate": 0.1,
    "max_trees": 10,
    "min_rows_per_leaf": 20,
    "row_share": 1.0,
}


@pytest.fixture(autouse=True)
def no_request(monkeypatch: pytest.MonkeyPatch) -> None:
    """테스트를 돌리는 사람의 환경 변수가 섞이지 않게 한다.

    @doc: knowledge/semantic/design/Models.md#128-장치-선택
    """
    monkeypatch.delenv("ROBOFRAMEWORK_DEVICE", raising=False)


def _pretend(monkeypatch: pytest.MonkeyPatch, problem: str | None) -> None:
    """XGBoost가 NVIDIA GPU에 대해 이렇게 답했다고 꾸민다."""
    monkeypatch.setattr(backend, "_find_cuda_problem", lambda: problem)


def _pretend_cuda_build(monkeypatch: pytest.MonkeyPatch) -> Any:
    xgboost = importlib.import_module("xgboost")
    monkeypatch.setattr(xgboost, "build_info", lambda: {"USE_CUDA": True})
    return xgboost


class TestChooseDevice:
    """choose_device: 자동과 사람의 선택.

    @doc: knowledge/semantic/design/Models.md#128-장치-선택
    """

    def test_auto(self, monkeypatch: pytest.MonkeyPatch) -> None:
        _pretend(monkeypatch, None)
        assert choose_device(Library.XGBOOST) == DeviceUse(device=Device.CUDA)
        _pretend(monkeypatch, "no GPU here")
        assert choose_device(Library.XGBOOST) == DeviceUse(
            device=Device.CPU,
            note="cuda: no GPU here; mps: XGBoost does not support Apple GPUs",
        )

    def test_user_choice(self, monkeypatch: pytest.MonkeyPatch) -> None:
        _pretend(monkeypatch, None)
        assert choose_device(Library.XGBOOST, "cpu").device is Device.CPU
        assert choose_device(Library.XGBOOST, "cuda").requested == "cuda"
        monkeypatch.setenv("ROBOFRAMEWORK_DEVICE", "cpu")
        assert choose_device(Library.XGBOOST).requested == "cpu"
        # 함수에 준 값이 환경 변수보다 먼저다.
        assert choose_device(Library.XGBOOST, "auto").device is Device.CUDA
        with pytest.raises(DeviceError, match="Apple"):
            choose_device(Library.XGBOOST, "mps")
        _pretend(monkeypatch, "no GPU here")
        monkeypatch.setenv("ROBOFRAMEWORK_DEVICE", "cuda")
        with pytest.raises(DeviceError, match="no GPU here"):
            choose_device(Library.XGBOOST)
        monkeypatch.setenv("ROBOFRAMEWORK_DEVICE", "gpu")
        with pytest.raises(ValueError, match="must be one of"):
            choose_device(Library.XGBOOST)

    def test_architecture_without_a_gpu_version(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setitem(sys.modules, "xgboost", None)
        use = choose_architecture_device(RankLinear(), "cuda")
        assert use == DeviceUse(
            device=Device.CPU, requested="cuda", note="this architecture has no GPU version"
        )

    @pytest.mark.parametrize("requested", ["auto", "cpu", "cuda"])
    def test_missing_library_is_found_before_training(
        self, monkeypatch: pytest.MonkeyPatch, requested: str
    ) -> None:
        monkeypatch.setitem(sys.modules, "xgboost", None)
        with pytest.raises(ImportError, match="uv sync --extra trees"):
            choose_architecture_device(BoostedTrees(), requested)


@pytest.mark.xgboost_process
class TestXgboostAnswers:
    """XGBoost가 NVIDIA GPU를 쓸 수 있는지 스스로 답한다.

    @doc: knowledge/semantic/design/Models.md#128-장치-선택
    """

    def test_build_without_cuda(self, monkeypatch: pytest.MonkeyPatch) -> None:
        xgboost = importlib.import_module("xgboost")
        monkeypatch.setattr(xgboost, "build_info", lambda: {"USE_CUDA": False})
        assert "built without CUDA" in choose_device(Library.XGBOOST).note

    def test_gpu_that_xgboost_cannot_use(self, monkeypatch: pytest.MonkeyPatch) -> None:
        # CUDA용으로 만든 XGBoost가 GPU를 쓰지 못하는 컴퓨터. 드라이버가 낡은 때도 이렇다.
        xgboost = importlib.import_module("xgboost")
        if xgboost.build_info().get("USE_CUDA"):
            pytest.skip("this XGBoost may really use a GPU")
        _pretend_cuda_build(monkeypatch)
        part = BoostedTrees()
        use = choose_architecture_device(part)
        assert use.device is Device.CPU
        assert "xgboost-cu12" in use.note
        fit_architecture(part, EXAMPLES, part.normalize(PARAMS), 0, use.device)
        with pytest.raises(DeviceError, match="cannot use cuda: .*xgboost-cu12"):
            choose_architecture_device(part, "cuda")

    def test_error_from_cuda(self, monkeypatch: pytest.MonkeyPatch) -> None:
        xgboost = importlib.import_module("xgboost")

        def fail(*args: object, **kwargs: object) -> None:
            raise xgboost.core.XGBoostError("CUDA driver is too old\nStack trace:")

        monkeypatch.setattr(xgboost, "train", fail)
        assert "(CUDA driver is too old)" in str(backend.try_cuda())

    def test_gpu_that_works(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(backend, "_read_device", lambda booster: "cuda")
        assert backend.try_cuda() is None
        _pretend_cuda_build(monkeypatch)
        monkeypatch.setattr(backend, "_try_cuda_in_new_process", lambda: None)
        assert choose_device(Library.XGBOOST) == DeviceUse(device=Device.CUDA)

    def test_trial_run_that_dies(self, monkeypatch: pytest.MonkeyPatch) -> None:
        # 드라이버가 프로세스를 죽여도 묻는 쪽은 살아서 CPU를 고른다.
        _pretend_cuda_build(monkeypatch)
        backend._try_cuda_in_new_process.cache_clear()
        monkeypatch.setattr(sys, "executable", "/usr/bin/false")
        use = choose_device(Library.XGBOOST)
        backend._try_cuda_in_new_process.cache_clear()
        assert use.device is Device.CPU
        assert "trial run of XGBoost on the GPU failed: CalledProcessError" in use.note


class _Recorder(AcceleratedArchitecture):
    """받은 장치를 적어 두는 구조."""

    name = "recorder"
    library = Library.XGBOOST

    def __init__(self) -> None:
        self.seen: list[Device] = []

    def check_columns(self, columns: object, params: object) -> None:
        pass

    def fit_on(self, examples: object, params: object, seed: int, device: Device) -> FittedModel:
        self.seen.append(device)
        return RankLinear().fit(EXAMPLES, {}, 0)

    def load_on(self, files: Mapping[str, bytes], device: Device) -> FittedModel:
        self.seen.append(device)
        return RankLinear().load(files)


class TestArchitectures:
    """구조는 고른 장치를 받는다.

    @doc: knowledge/semantic/design/Models.md#128-장치-선택
    """

    def test_architecture_gets_the_device(self) -> None:
        part = _Recorder()
        fitted = fit_architecture(part, EXAMPLES, {}, 0, Device.MPS)
        load_architecture(part, fitted.to_files(), Device.CUDA)
        part.fit(EXAMPLES, {}, 0)
        part.load(fitted.to_files())
        assert part.seen == [Device.MPS, Device.CUDA, Device.CPU, Device.CPU]
        plain: Architecture = RankLinear()
        files = fit_architecture(plain, EXAMPLES, {}, 0, Device.CPU).to_files()
        assert load_architecture(plain, files, Device.CPU).to_files() == files

    @pytest.mark.xgboost_process
    @pytest.mark.filterwarnings("ignore:.*Device is changed:UserWarning")
    def test_xgboost_is_told_the_device_and_must_use_it(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        xgboost = importlib.import_module("xgboost")
        if xgboost.build_info().get("USE_CUDA"):
            pytest.skip("this XGBoost may really use a GPU, so nothing falls back")
        part = BoostedTrees()
        params = part.normalize(PARAMS)
        files = part.fit(EXAMPLES, params, 0).to_files()
        told = []
        train = xgboost.train

        def spy(options: dict[str, object], *args: Any, **kwargs: Any) -> Any:
            told.append(options["device"])
            return train(options, *args, **kwargs)

        monkeypatch.setattr(xgboost, "train", spy)
        # GPU가 없는 곳에서 cuda를 시키면 XGBoost가 경고만 하고 CPU로 바꾼다.
        with pytest.raises(DeviceError, match="did not use cuda"):
            part.fit_on(EXAMPLES, params, 0, Device.CUDA)
        assert told == ["cuda"] * 4
        with pytest.raises(DeviceError, match="did not use cuda"):
            part.load_on(files, Device.CUDA)


class TestDeviceUse:
    """DeviceUse: 남기는 값의 검사.

    @doc: knowledge/semantic/design/Models.md#128-장치-선택
    """

    def test_values(self) -> None:
        use = DeviceUse(device="cpu", requested="auto", note="why")  # type: ignore[arg-type]
        assert use.device is Device.CPU
        assert json.loads(json.dumps(use.device)) == "cpu"
        with pytest.raises(ValueError):
            DeviceUse(device="tpu")  # type: ignore[arg-type]
        with pytest.raises(ValueError):
            DeviceUse(device=Device.CPU, requested="fast")
        with pytest.raises(TypeError):
            DeviceUse(device=Device.CPU, note=None)  # type: ignore[arg-type]
