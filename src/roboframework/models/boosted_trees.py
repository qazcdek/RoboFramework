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
        market_names: Sequence[str] = (),
    ) -> None:
        self.names = tuple(names)
        self.market_names = tuple(market_names)
        self.average_return = average_return
        self.models = tuple(models)
        self.library = library

    def predict(self, day: FeatureDay) -> Sequence[float]:
        """줄마다의 예측."""
        names = _stock_names(day.columns)
        if names != self.names:
            raise ValueError(f"model needs columns {list(self.names)}, got {list(names)}")
        market = _market_names(day.columns)
        if market != self.market_names:
            raise ValueError(
                f"model needs market columns {list(self.market_names)}, got {list(market)}"
            )
        rows = _score_rows(day)
        return [
            self.average_return + statistics.fmean(values)
            for values in zip(*(model.predict(rows) for model in self.models), strict=True)
        ]

    def to_files(self) -> Mapping[str, bytes]:
        """모델마다의 JSON과 학습 정보."""
        document: dict[str, object] = {
            "features": list(self.names),
            "average_return": self.average_return,
            "xgboost_version": self.library,
        }
        # 시장 지표가 없으면 적지 않아, 그 전에 저장한 모델과 파일이 같다.
        if self.market_names:
            document["market_features"] = list(self.market_names)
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
    # 시장 지표는 그날 모든 줄에 같은 값으로 붙고 정답은 종목군 평균을 뺀 것이다.
    market_features_for_stocks = True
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
        """종목마다의 통계량이 하나 이상 있어야 한다. 시장 전체의 통계량은 받고 흐름은 받지 않는다."""
        if not any(column.scope is ColumnScope.STOCK for column in columns) or any(
            column.scope is ColumnScope.SEQUENCE for column in columns
        ):
            raise ValueError(
                f"{self.name} needs one or more features per stock, may take features of the "
                "whole universe, and takes no sequences"
            )

    def fit_on(
        self, examples: TrainingExamples, params: Parameters, seed: int, device: Device
    ) -> FittedModel:
        """네 토막을 하나씩 빼고 배운 모델 넷을 만든다."""
        blocks = split_time_blocks(len(examples.days), examples.answer_days)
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
            market_names=_market_names(examples.columns),
        )

    def load_on(self, files: Mapping[str, bytes], device: Device) -> FittedModel:
        """저장한 파일에서 다시 만든다."""
        expected = {_TRAINING_FILE, *_TREE_FILES}
        if set(files) != expected:
            raise ValueError(f"files must be {sorted(expected)}, got {sorted(files)}")
        document = json.loads(files[_TRAINING_FILE].decode("utf-8"))
        keys = {"features", "average_return", "xgboost_version"}
        has_market = isinstance(document, dict) and "market_features" in document
        if not isinstance(document, dict) or set(document) != keys | (
            {"market_features"} if has_market else set()
        ):
            raise ValueError(f"{_TRAINING_FILE} must have keys {sorted(keys)}")
        names, library = document["features"], document["xgboost_version"]
        market = document.get("market_features", [])
        if (
            not isinstance(names, list)
            or not names
            or not isinstance(library, str)
            or not isinstance(market, list)
            or (has_market and not market)
        ):
            raise ValueError(f"{_TRAINING_FILE} has wrong values")
        count = len(names) + len(market)
        models = [load_trees(files[name], count, device) for name in _TREE_FILES]
        _require_device(models, device)
        return BoostedTreesFit(
            names=[require_name(name, "feature") for name in names],
            average_return=require_real(document["average_return"], "average_return"),
            models=models,
            library=library,
            market_names=[require_name(name, "market feature") for name in market],
        )


def _require_device(models: Sequence[TreeModel], device: Device) -> None:
    if any(model.is_moved for model in models):
        raise DeviceError(f"XGBoost did not use {device}; it fell back to another device")


def _stock_names(columns: Sequence[Column]) -> tuple[str, ...]:
    return tuple(column.name for column in columns if column.scope is ColumnScope.STOCK)


def _market_names(columns: Sequence[Column]) -> tuple[str, ...]:
    return tuple(column.name for column in columns if column.scope is ColumnScope.UNIVERSE)


def _score_rows(day: FeatureDay) -> list[tuple[float, ...]]:
    """종목 통계량마다 종목군 안의 순위 점수로 바꾸고, 그날의 시장 지표를 값 그대로 줄마다 붙인다."""
    columns = [rank_scores(column) for column in zip(*day.stock_rows, strict=True)]
    rows = list(zip(*columns, strict=True))
    if not day.universe_values:
        return rows
    market = tuple(day.universe_values)
    return [row + market for row in rows]


register_part(BoostedTrees())
