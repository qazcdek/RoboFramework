"""XGBoost를 부르는 곳. 라이브러리가 없어도 패키지는 가져올 수 있다.

@doc: knowledge/semantic/design/Models.md#123-부스팅-트리
"""

import json
import subprocess
import sys
import warnings
from collections.abc import Mapping, Sequence
from functools import lru_cache
from types import ModuleType
from typing import Any

_OBJECTIVE = "reg:squarederror"
_PATIENCE = 30
_PROBE_SECONDS = 120

type Rows = Sequence[Sequence[float]]


class TreeModel:
    """학습된 트리 묶음 하나.

    @doc: knowledge/semantic/design/Models.md#123-부스팅-트리
    """

    def __init__(self, booster: Any, device: str) -> None:
        booster.set_param({"nthread": 1, "device": device})
        self._booster = booster
        self.is_moved = _read_device(booster) != device

    @property
    def tree_count(self) -> int:
        """남은 트리의 수."""
        return self._booster.num_boosted_rounds()

    @property
    def has_split(self) -> bool:
        """한 번이라도 줄을 나눈 트리가 있으면 참."""
        return bool(self._booster.get_score(importance_type="weight"))

    def predict(self, rows: Rows) -> list[float]:
        """줄마다의 예측."""
        return self._booster.predict(_to_matrix(_load_library(), rows)).tolist()

    def to_bytes(self) -> bytes:
        """XGBoost의 JSON."""
        return bytes(self._booster.save_raw("json"))


def train_trees(
    learning: tuple[Rows, Sequence[float]],
    stopping: tuple[Rows, Sequence[float]],
    *,
    params: Mapping[str, float],
    max_trees: int,
    seed: int,
    device: str,
) -> TreeModel:
    """learning으로 배우고, stopping의 오차가 줄지 않으면 가장 좋았던 수에서 멈춘다.

    @doc: knowledge/semantic/design/Models.md#123-부스팅-트리
    """
    xgboost = _load_library()
    booster = xgboost.train(
        {
            **params,
            "objective": _OBJECTIVE,
            # 정답의 평균이 0이라 0에서 시작한다. 버전마다 다를 수 있는 자동 값을 쓰지 않는다.
            "base_score": 0.0,
            "tree_method": "hist",
            "grow_policy": "depthwise",
            "device": device,
            # 여러 스레드는 더하는 순서가 달라 같은 모델이 나온다고 할 수 없다.
            "nthread": 1,
            "seed": seed,
            "verbosity": 0,
        },
        _to_matrix(xgboost, *learning),
        max_trees,
        evals=[(_to_matrix(xgboost, *stopping), "stopping")],
        early_stopping_rounds=_PATIENCE,
        verbose_eval=False,
    )
    return TreeModel(booster[: booster.best_iteration + 1], device)


def load_trees(content: bytes, feature_count: int, device: str) -> TreeModel:
    """to_bytes가 준 JSON에서 다시 만든다. 틀리면 ValueError.

    @doc: knowledge/semantic/design/Models.md#123-부스팅-트리
    """
    # 빈 내용을 그대로 넘기면 XGBoost가 예외를 내지 않고 프로세스를 끝낸다.
    document = json.loads(content.decode("utf-8"))
    try:
        learner = document["learner"]
        found = (learner["objective"]["name"], learner["learner_model_param"]["num_feature"])
    except (KeyError, TypeError) as error:
        raise ValueError("not an XGBoost model") from error
    if found != (_OBJECTIVE, str(feature_count)):
        raise ValueError(f"trees must be {_OBJECTIVE} with {feature_count} features, got {found}")
    booster = _load_library().Booster()
    booster.load_model(bytearray(content))
    return TreeModel(booster, device)


def library_version() -> str:
    """XGBoost의 버전.

    @doc: knowledge/semantic/design/Models.md#123-부스팅-트리
    """
    return _load_library().__version__


def check_library() -> None:
    """XGBoost를 열어 본다. 설치되지 않았거나 열 수 없으면 ImportError.

    @doc: knowledge/semantic/design/Models.md#128-장치-선택
    """
    _load_library()


def find_gpu_problems() -> dict[str, str]:
    """쓸 수 없는 GPU의 종류와 그 까닭. 쓸 수 있는 것은 들어 있지 않다.

    @doc: knowledge/semantic/design/Models.md#128-장치-선택
    """
    problems = {}
    cuda = _find_cuda_problem()
    if cuda is not None:
        problems["cuda"] = cuda
    problems["mps"] = "XGBoost does not support Apple GPUs"
    return problems


def _find_cuda_problem() -> str | None:
    if not _load_library().build_info().get("USE_CUDA"):
        return "this XGBoost is built without CUDA"
    return _try_cuda_in_new_process()


@lru_cache(maxsize=1)
def _try_cuda_in_new_process() -> str | None:
    """PyTorch를 가져온 프로세스에서 XGBoost가 계산하면 프로그램이 죽으므로 새 프로세스에 시킨다."""
    code = f"import json; from {__name__} import try_cuda; print(json.dumps(try_cuda()))"
    try:
        run = subprocess.run(
            [sys.executable, "-c", code],
            capture_output=True,
            text=True,
            timeout=_PROBE_SECONDS,
            check=True,
        )
        return json.loads(run.stdout.strip().splitlines()[-1])
    except (subprocess.SubprocessError, IndexError, ValueError) as error:
        return f"the trial run of XGBoost on the GPU failed: {type(error).__name__}"


def try_cuda() -> str | None:
    """이 프로세스에서 작은 학습을 GPU에 시켜 본다. 쓸 수 없으면 그 까닭을 준다.

    @doc: knowledge/semantic/design/Models.md#128-장치-선택
    """
    xgboost = _load_library()
    # 드라이버에 GPU가 보여도 XGBoost의 CUDA 버전과 맞지 않으면 쓰지 못하므로 직접 시켜 본다.
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            booster = xgboost.train(
                {"device": "cuda", "tree_method": "hist", "verbosity": 0},
                _to_matrix(xgboost, [[0.0], [1.0]], [0.0, 1.0]),
                1,
            )
        if _read_device(booster) == "cuda":
            return None
        detail = "it found no GPU that it can use"
    except xgboost.core.XGBoostError as error:
        detail = str(error).strip().partition("\n")[0]
    return (
        f"XGBoost could not run on an NVIDIA GPU ({detail}); if the driver supports CUDA 12 "
        "but not 13, install xgboost-cu12 instead of xgboost"
    )


def _read_device(booster: Any) -> str:
    """실제로 쓴 장치. GPU를 찾지 못하면 XGBoost는 경고만 하고 CPU로 바꾼다."""
    used = json.loads(booster.save_config())["learner"]["generic_param"]["device"]
    return used.partition(":")[0]


def _load_library() -> ModuleType:
    # 맨 위에서 가져오면 트리를 쓰지 않는 프로세스에도 OpenMP가 올라온다.
    try:
        import xgboost
    except ModuleNotFoundError as error:
        raise ImportError(
            "boosted trees need XGBoost; install it with `uv sync --extra trees`"
        ) from error
    except ValueError as error:
        # 가져오다 난 XGBoostError는 이름으로 잡을 수 없어 그 부모인 ValueError로 잡는다.
        # 그대로 두면 저장한 모델을 읽는 쪽이 깨진 파일로 잘못 알린다.
        raise ImportError(
            "XGBoost is installed but its library could not be loaded; "
            f"on macOS run `brew install libomp`: {error}"
        ) from error
    return xgboost


def _to_matrix(xgboost: ModuleType, rows: Rows, targets: Sequence[float] | None = None) -> Any:
    import numpy

    return xgboost.DMatrix(
        numpy.asarray(rows, dtype=numpy.float32),
        None if targets is None else numpy.asarray(targets, dtype=numpy.float32),
        nthread=1,
    )
