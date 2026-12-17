"""예측값이 0보다 크고 높은 종목을 같은 비중으로 사는 매매 정책.

@doc: knowledge/semantic/design/Models.md#106-topequalweightpolicy
"""

from collections.abc import Mapping

from roboframework.features import RISK_PREMIUM_NAME
from roboframework.market import AssetClass, Currency, Instrument, Market

from .base import TradingPolicy
from .manifest import HoldingPeriod, ModelKind, ModelManifest
from .training import HOLDING_PERIOD
from .values import Forecast, Observation


class TopEqualWeightPolicy(TradingPolicy):
    """예측값이 0보다 큰 종목 가운데 높은 count개에 1/count씩 주고 나머지를 원화 현금으로 둔다.

    @doc: knowledge/semantic/design/Models.md#106-topequalweightpolicy
    """

    def __init__(self, *, count: int = 20) -> None:
        # bool은 int의 하위 클래스라서 따로 막아야 참·거짓이 종목 수로 섞이지 않는다.
        if isinstance(count, bool) or not isinstance(count, int):
            raise TypeError(f"count must be int, got {type(count).__name__}")
        if count < 1:
            raise ValueError(f"count must be at least 1, got {count}")
        self._count = count
        self._manifest = ModelManifest(
            name=f"top-{count}-equal-weight-kr",
            version="2.0.0",
            kind=ModelKind.POLICY,
            features=(),
            prediction_name=RISK_PREMIUM_NAME,
            markets=frozenset({Market.KR}),
            asset_classes=frozenset({AssetClass.STOCK}),
            holding_period=HoldingPeriod(minimum=HOLDING_PERIOD, maximum=HOLDING_PERIOD),
            data=(),
            description=f"예측값이 0보다 큰 종목 가운데 높은 {count}개를 같은 비중으로 산다",
        )

    @property
    def manifest(self) -> ModelManifest:
        """이 정책의 설명서."""
        return self._manifest

    @property
    def count(self) -> int:
        """사는 종목 수."""
        return self._count

    def _decide(
        self, observation: Observation, forecast: Forecast
    ) -> Mapping[Instrument | Currency, float]:
        predictions = forecast.predictions
        positive = [item for item, prediction in predictions.items() if prediction.value > 0]
        positive.sort(key=lambda item: (-predictions[item].value, item.symbol))
        chosen = positive[: self._count]
        weights: dict[Instrument | Currency, float] = dict.fromkeys(chosen, 1 / self._count)
        weights[Currency.KRW] = (self._count - len(chosen)) / self._count
        return weights
