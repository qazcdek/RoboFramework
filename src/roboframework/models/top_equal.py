"""예측값이 0보다 크고 높은 종목을 같은 비중으로 사는 매매 정책.

@doc: knowledge/semantic/design/Models.md#106-topequalweightpolicy
"""

from collections.abc import Mapping
from datetime import timedelta

from roboframework.features import PREDICTION_DAYS, calendar_days, risk_premium_name
from roboframework.market import AssetClass, Currency, Instrument, Market

from .base import TradingPolicy
from .manifest import HoldingPeriod, ModelKind, ModelManifest
from .values import Forecast, Observation


class TopEqualWeightPolicy(TradingPolicy):
    """예측값이 0보다 큰 종목 가운데 높은 count개에 1/count씩 주고 나머지를 원화 현금으로 둔다.

    @doc: knowledge/semantic/design/Models.md#106-topequalweightpolicy
    """

    def __init__(self, *, count: int = 20, horizon_days: int = PREDICTION_DAYS) -> None:
        _require_count(count, "count")
        _require_count(horizon_days, "horizon_days")
        self._count = count
        holding = timedelta(days=calendar_days(horizon_days))
        # 기본 기간의 이름은 앞서 기록한 결과와 이어지게 그대로 둔다.
        horizon = "" if horizon_days == PREDICTION_DAYS else f"-{horizon_days}d"
        self._manifest = ModelManifest(
            name=f"top-{count}-equal-weight{horizon}-kr",
            version="2.0.0",
            kind=ModelKind.POLICY,
            features=(),
            prediction_name=risk_premium_name(horizon_days),
            markets=frozenset({Market.KR}),
            asset_classes=frozenset({AssetClass.STOCK}),
            holding_period=HoldingPeriod(minimum=holding, maximum=holding),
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


def _require_count(value: object, name: str) -> None:
    # bool은 int의 하위 클래스라서 따로 막아야 참·거짓이 수로 섞이지 않는다.
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError(f"{name} must be int, got {type(value).__name__}")
    if value < 1:
        raise ValueError(f"{name} must be at least 1, got {value}")
