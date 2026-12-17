"""작은 부스팅 트리 구조.

@doc: knowledge/semantic/design/Models.md#123-부스팅-트리
"""

import json
import statistics
from collections.abc import Mapping, Sequence
from types import MappingProxyType

from roboframework.features import (
    Column,
    ColumnScope,
    FeatureDay,
    Parameters,
    ParameterSpec,
    TrainingExamples,
    register_part,
)

from ._checks import require_name, require_real
from ._ranks import rank_scores
from ._time_blocks import BLOCK_COUNT, split_time_blocks
from ._xgboost import Rows, TreeModel, library_version, load_trees, train_trees
from .architecture import AcceleratedArchitecture, FittedModel
from .devices import Device, DeviceError, Library

_TRAINING_FILE = "training.json"
_TREE_FILES = tuple(f"trees-{number}.json" for number in range(BLOCK_COUNT))


class BoostedTreesFit(FittedModel):
    """트리 모델 넷의 평균에 종목군 평균을 더한다.

    @doc: knowledge/semantic/design/Models.md#123-부스팅-트리
    """

    def __init__(
        self,
        *,
        names: Sequence[str],
        average_return: float,
        models: Sequence[TreeModel],
        library: str,
    ) -> None:
        self.names = tuple(names)
        self.average_return = average_return
        self.models = tuple(models)
        self.library = library

    def predict(self, day: FeatureDay) -> Sequence[float]:
        """줄마다의 예측."""
        names = _stock_names(day.columns)
        if names != self.names:
            raise ValueError(f"model needs columns {list(self.names)}, got {list(names)}")
        rows = _score_rows(day)
        return [
            self.average_return + statistics.fmean(values)
            for values in zip(*(model.predict(rows) for model in self.models), strict=True)
        ]

    def to_files(self) -> Mapping[str, bytes]:
        """모델마다의 JSON과 학습 정보."""
        document = {
            "features": list(self.names),
            "average_return": self.average_return,
            "xgboost_version": self.library,
        }
        text = json.dumps(document, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
        trees = zip(_TREE_FILES, self.models, strict=True)
        return {
            _TRAINING_FILE: text.encode("utf-8"),
            **{name: model.to_bytes() for name, model in trees},
        }


class BoostedTrees(AcceleratedArchitecture):
    """종목의 초과 몫을 작은 트리로, 종목군 평균은 과거 평균으로 배운다.

    @doc: knowledge/semantic/design/Models.md#123-부스팅-트리
    """

    name = "boosted_trees"
    library = Library.XGBOOST
    parameters = MappingProxyType(
        {
            "depth": ParameterSpec(type=int, minimum=1, maximum=6),
            "feature_share": ParameterSpec(type=float, minimum=0.3, maximum=1),
            "l2": ParameterSpec(type=float, minimum=0, maximum=1_000),
            "learning_rate": ParameterSpec(type=float, minimum=0.005, maximum=0.3),
            "max_trees": ParameterSpec(type=int, minimum=10, maximum=2_000),
            "min_rows_per_leaf": ParameterSpec(type=int, minimum=20, maximum=20_000),
            "row_share": ParameterSpec(type=float, minimum=0.3, maximum=1),
        }
    )

    def check_columns(self, columns: Sequence[Column], params: Parameters) -> None:
        """종목마다의 통계량만 하나 이상 있어야 한다."""
        if not columns or any(column.scope is not ColumnScope.STOCK for column in columns):
            raise ValueError(f"{self.name} needs one or more features per stock and no others")

    def fit_on(
        self, examples: TrainingExamples, params: Parameters, seed: int, device: Device
    ) -> FittedModel:
        """네 토막을 하나씩 빼고 배운 모델 넷을 만든다."""
        blocks = split_time_blocks(len(examples.days), examples.horizon_days)
        averages = [statistics.fmean(day.targets) for day in examples.days]
        rows = [_score_rows(day.features) for day in examples.days]
        targets = [
            [value - average for value in day.targets]
            for day, average in zip(examples.days, averages, strict=True)
        ]

        def select(numbers: Sequence[int]) -> tuple[Rows, Sequence[float]]:
            return (
                [row for number in numbers for row in rows[number]],
                [value for number in numbers for value in targets[number]],
            )

        models = [
            train_trees(
                select(block.learning),
                select(block.stopping),
                params={
                    "max_depth": params["depth"],
                    "eta": params["learning_rate"],
                    # 제곱 오차에서는 이 값이 묶음에 든 줄 수와 같다.
                    "min_child_weight": params["min_rows_per_leaf"],
                    "reg_lambda": params["l2"],
                    "subsample": params["row_share"],
                    "colsample_bytree": params["feature_share"],
                },
                max_trees=params["max_trees"],
                # 씨앗이 이웃한 두 실험이 같은 모델을 나눠 갖지 않게 한다.
                seed=seed * BLOCK_COUNT + number,
                device=device,
            )
            for number, block in enumerate(blocks)
        ]
        _require_device(models, device)
        if not any(model.has_split for model in models):
            raise ValueError(
                f"{self.name}: no tree could split the examples; the answers may all be the "
                "same, or min_rows_per_leaf is too large"
            )
        return BoostedTreesFit(
            names=_stock_names(examples.columns),
            average_return=statistics.fmean(averages),
            models=models,
            library=library_version(),
        )

    def load_on(self, files: Mapping[str, bytes], device: Device) -> FittedModel:
        """저장한 파일에서 다시 만든다."""
        expected = {_TRAINING_FILE, *_TREE_FILES}
        if set(files) != expected:
            raise ValueError(f"files must be {sorted(expected)}, got {sorted(files)}")
        document = json.loads(files[_TRAINING_FILE].decode("utf-8"))
        keys = {"features", "average_return", "xgboost_version"}
        if not isinstance(document, dict) or set(document) != keys:
            raise ValueError(f"{_TRAINING_FILE} must have keys {sorted(keys)}")
        names, library = document["features"], document["xgboost_version"]
        if not isinstance(names, list) or not names or not isinstance(library, str):
            raise ValueError(f"{_TRAINING_FILE} has wrong values")
        models = [load_trees(files[name], len(names), device) for name in _TREE_FILES]
        _require_device(models, device)
        return BoostedTreesFit(
            names=[require_name(name, "feature") for name in names],
            average_return=require_real(document["average_return"], "average_return"),
            models=models,
            library=library,
        )


def _require_device(models: Sequence[TreeModel], device: Device) -> None:
    if any(model.is_moved for model in models):
        raise DeviceError(f"XGBoost did not use {device}; it fell back to another device")


def _stock_names(columns: Sequence[Column]) -> tuple[str, ...]:
    return tuple(column.name for column in columns if column.scope is ColumnScope.STOCK)


def _score_rows(day: FeatureDay) -> list[tuple[float, ...]]:
    """통계량마다 종목군 안의 순위 점수로 바꾼 줄."""
    columns = [rank_scores(column) for column in zip(*day.stock_rows, strict=True)]
    return list(zip(*columns, strict=True))


register_part(BoostedTrees())
