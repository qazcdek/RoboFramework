"""RankLinearModel의 예측과 값 검사 테스트.

@doc: knowledge/semantic/design/Models.md#102-ranklinearmodel
"""

import math
from collections.abc import Callable
from datetime import datetime

import pytest

from roboframework.market import AssetClass, Instrument, Market
from roboframework.models import ModelKind, ModelManifest, Observation, RankLinearModel

MakeManifest = Callable[..., ModelManifest]


def _stock(symbol: str) -> Instrument:
    return Instrument(market=Market.KR, symbol=symbol, asset_class=AssetClass.STOCK)


class TestRankLinearModel:
    """RankLinearModel: 순위 점수에 계수를 곱해 더한다.

    @doc: knowledge/semantic/design/Models.md#102-ranklinearmodel
    """

    def test_matches_hand_calculation(
        self, as_of: datetime, make_manifest: MakeManifest
    ) -> None:
        model = RankLinearModel(
            manifest=make_manifest(features=("a", "b")), coefficients={"b": -0.04, "a": 0.02}
        )
        assert list(model.coefficients) == ["a", "b"]
        # 점수는 a가 (0.5, 0, -0.5), b가 (0, -0.5, 0.5)다.
        rows = {
            _stock("1"): {"a": 9.0, "b": 2e10},
            _stock("2"): {"a": 0.2, "b": 1e10},
            _stock("3"): {"a": 0.1, "b": 9e12},
        }
        forecast = model.predict(Observation(as_of=as_of, features=rows))
        assert [item.value for item in forecast.predictions.values()] == pytest.approx(
            [0.01, 0.02, -0.03]
        )
        assert {item.confidence for item in forecast.predictions.values()} == {0.5}
        assert forecast.prediction_name == "forward_return_5d"

    def test_rejects_wrong_values(self, make_manifest: MakeManifest) -> None:
        manifest = make_manifest(features=("a", "b"))
        for coefficients in ({"a": 1.0}, {"a": 1.0, "b": 1.0, "c": 1.0}, {"a": 1.0, "b": math.nan}):
            with pytest.raises(ValueError):
                RankLinearModel(manifest=manifest, coefficients=coefficients)
        with pytest.raises(ValueError, match="kind"):
            RankLinearModel(
                manifest=make_manifest(features=("a",), kind=ModelKind.POLICY),
                coefficients={"a": 1.0},
            )
        with pytest.raises(ValueError, match="at least one"):
            RankLinearModel(manifest=make_manifest(features=()), coefficients={})

    def test_rejects_wrong_types(self, make_manifest: MakeManifest) -> None:
        manifest = make_manifest(features=("a",))
        with pytest.raises(TypeError):
            RankLinearModel(manifest=manifest, coefficients=[1.0])  # type: ignore[arg-type]
        with pytest.raises(TypeError):
            RankLinearModel(manifest=manifest, coefficients={"a": "1"})  # type: ignore[dict-item]
        with pytest.raises(TypeError):
            RankLinearModel(manifest=None, coefficients={"a": 1.0})  # type: ignore[arg-type]
