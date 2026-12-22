"""기본 제공 포트폴리오 전략: 예측 상위 같은 비중, 저변동성, 시장 전체, 예측 크기에 따른 비중.

@doc: knowledge/semantic/design/Portfolio.md#5-전략-후보-넷
"""

import math
from collections.abc import Mapping, Sequence
from datetime import timedelta
from decimal import Decimal

from roboframework.features import (
    PREDICTION_DAYS,
    VOLATILITY_FEATURE,
    calendar_days,
    risk_premium_name,
)
from roboframework.market import AssetClass, Instrument, Market

from ._portfolio_rules import Band, Selection, apply_rules, equal_share, hold_all, to_share
from .hyperparameters import (
    BAND_LOWER,
    BAND_UPPER,
    EXIT_RANK_MULTIPLE,
    REBALANCE,
    SPEED,
    UNCALIBRATED,
    Hyperparameter,
    Rebalance,
    UncalibratedUse,
)
from .manifest import HoldingPeriod, ModelKind, ModelManifest
from .portfolio import PortfolioDecision, PortfolioInputs, PortfolioStrategy

_BAND_PARAMETERS = (REBALANCE, BAND_UPPER, BAND_LOWER, SPEED)


# 2층 규칙의 판(3.6). 같은 설정과 입력에서 전략의 결정이 바뀌는 변경이면 1 올린다.
# 1: 예측 그대로로 판단, 2: 시장의 몫을 뺀 종목의 몫으로 판단(E777, E783). 설명서의 version은 "<판>.0.0"이다.
# @doc: knowledge/semantic/design/Portfolio.md#36-2층-규칙의-판
PORTFOLIO_RULES_VERSION = 2


def _require_count(value: object, name: str) -> int:
    # bool은 int의 하위 클래스라서 따로 막아야 참·거짓이 수로 섞이지 않는다.
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError(f"{name} must be int, got {type(value).__name__}")
    if value < 1:
        raise ValueError(f"{name} must be at least 1, got {value}")
    return value


def _manifest(
    name: str, horizon_days: int, features: tuple[str, ...], description: str
) -> ModelManifest:
    holding = timedelta(days=calendar_days(horizon_days))
    return ModelManifest(
        name=name,
        version=f"{PORTFOLIO_RULES_VERSION}.0.0",
        kind=ModelKind.POLICY,
        features=features,
        prediction_name=risk_premium_name(horizon_days),
        markets=frozenset({Market.KR}),
        asset_classes=frozenset({AssetClass.STOCK}),
        holding_period=HoldingPeriod(minimum=holding, maximum=holding),
        data=(),
        description=description,
    )


def _percent(share: Decimal) -> str:
    return f"{(share * 100).normalize():f}".replace(".", "_")


def _horizon_suffix(horizon_days: int) -> str:
    return "" if horizon_days == PREDICTION_DAYS else f"-{horizon_days}d"


class _BuiltinStrategy(PortfolioStrategy):
    """기본 제공 전략이 함께 쓰는 설명서와 비중 맞추기 기준."""

    _manifest_value: ModelManifest

    @property
    def manifest(self) -> ModelManifest:
        """이 전략의 설명서."""
        return self._manifest_value

    def _band(self) -> Band:
        settings = self.settings
        return Band(
            rebalance=Rebalance(settings[REBALANCE.name]),
            upper=to_share(float(settings[BAND_UPPER.name])),
            lower=to_share(float(settings[BAND_LOWER.name])),
            speed=to_share(float(settings[SPEED.name])),
        )

    def _exit_rank(self, slots: int) -> int:
        return math.floor(slots * float(self.settings[EXIT_RANK_MULTIPLE.name]))


def _ranked(scores: Mapping[Instrument, float]) -> list[Instrument]:
    return sorted(scores, key=lambda item: (-scores[item], item.symbol))


def _rank_selection(
    scores: Mapping[Instrument, float], allowed: frozenset[Instrument], slots: int, exit_rank: int
) -> Selection:
    """5.2의 순위 여유: slots위 안이면 사고 exit_rank위 밖이면 판다. 갈아타기는 없다."""
    ranked = _ranked(scores)
    return Selection(
        scores=scores,
        buyable=frozenset(item for item in ranked[:slots] if item in allowed),
        holdable=frozenset(item for item in ranked[:exit_rank] if item in allowed),
        switch_margin=None,
        slots=slots,
    )


def market_relative(predictions: Mapping[Instrument, float]) -> dict[Instrument, float]:
    """종목의 몫: 예측마다 그날 받은 예측 전체의 단순 평균을 뺀다(3.5, E777).

    크기 맞춤의 시장의 몫은 그날 모든 종목에 같고 종목의 몫은 평균이 0이라, 이것이 종목의 몫이다.

    @doc: knowledge/semantic/design/Portfolio.md#35-시장의-몫을-뺀-종목의-몫
    """
    if not predictions:
        return {}
    mean = math.fsum(predictions.values()) / len(predictions)
    return {item: value - mean for item, value in predictions.items()}


def _shares(inputs: PortfolioInputs) -> dict[Instrument, float]:
    predictions = inputs.forecast.predictions if inputs.forecast is not None else {}
    return market_relative({item: prediction.value for item, prediction in predictions.items()})


def _cost_selection(inputs: PortfolioInputs, allowed: frozenset[Instrument], slots: int) -> Selection:
    """3절의 비용 기준: 종목의 몫 p가 c를 넘으면 새로 사고, 0을 넘으면 계속 들며, 갈아탈 때는 차이가 c를 넘어야 한다."""
    values = _shares(inputs)
    cost = inputs.costs.round_trip
    return Selection(
        scores=values,
        buyable=frozenset(item for item, p in values.items() if p > cost and item in allowed),
        holdable=frozenset(item for item, p in values.items() if p > 0 and item in allowed),
        switch_margin=cost,
        slots=slots,
    )


class CostAwareTopEqualStrategy(_BuiltinStrategy):
    """예측 상위 같은 비중: 종목의 몫(시장의 몫을 뺀 예측)이 비용을 넘는 상위 slots개에 1/slots씩 준다.

    @doc: knowledge/semantic/design/Portfolio.md#51-예측-상위-같은-비중
    """

    def __init__(self, *, slots: int = 20, horizon_days: int = PREDICTION_DAYS) -> None:
        self._slots = _require_count(slots, "slots")
        _require_count(horizon_days, "horizon_days")
        self._manifest_value = _manifest(
            f"top-{slots}-cost-aware{_horizon_suffix(horizon_days)}-kr",
            horizon_days,
            (),
            f"비용을 넘는 예측의 상위 {slots}개를 같은 비중으로 담는다",
        )

    @property
    def slots(self) -> int:
        """자리 수."""
        return self._slots

    @property
    def uses_forecast(self) -> bool:
        """예측을 쓴다."""
        return True

    @property
    def hyperparameters(self) -> tuple[Hyperparameter, ...]:
        """비중 맞추기, 맞추지 않은 예측을 쓰는 법, 순위의 여유."""
        return (*_BAND_PARAMETERS, UNCALIBRATED, EXIT_RANK_MULTIPLE)

    def _decide(self, inputs: PortfolioInputs) -> PortfolioDecision:
        if not inputs.is_calibrated and self._skips():
            return hold_all(inputs)
        share = equal_share(self._slots)
        return apply_rules(
            inputs, self._selection(inputs), lambda seated: dict.fromkeys(seated, share), self._band()
        )

    def _skips(self) -> bool:
        return UncalibratedUse(self.settings[UNCALIBRATED.name]) is UncalibratedUse.SKIP

    def _selection(self, inputs: PortfolioInputs) -> Selection:
        allowed = frozenset(inputs.observation.features)
        if inputs.is_calibrated:
            return _cost_selection(inputs, allowed, self._slots)
        predictions = inputs.forecast.predictions if inputs.forecast is not None else {}
        shares = _shares(inputs)
        # 맞추지 않은 값의 부호는 시장을 알려 주지 않는다. 그날 평균보다 큰 것만 든다(3.5).
        positive = frozenset(item for item in allowed if shares.get(item, 0.0) > 0)
        # 합친 예측은 순서와 값이 다를 수 있어, 순위의 여유에는 합친 순서를 쓴다(5.5).
        if inputs.order_scores is not None:
            scores = dict(inputs.order_scores)
        else:
            scores = {item: prediction.value for item, prediction in predictions.items()}
        return _rank_selection(scores, positive, self._slots, self._exit_rank(self._slots))


class LowVolatilityStrategy(_BuiltinStrategy):
    """저변동성: 60일 변동성이 낮은 slots개를 같은 비중으로 담고 순위에 여유를 둔다.

    @doc: knowledge/semantic/design/Portfolio.md#52-저변동성
    """

    def __init__(self, *, slots: int = 20, horizon_days: int = PREDICTION_DAYS) -> None:
        self._slots = _require_count(slots, "slots")
        _require_count(horizon_days, "horizon_days")
        self._manifest_value = _manifest(
            f"low-volatility-{slots}{_horizon_suffix(horizon_days)}-kr",
            horizon_days,
            (VOLATILITY_FEATURE,),
            f"{VOLATILITY_FEATURE}가 낮은 {slots}개를 같은 비중으로 담는다",
        )

    @property
    def slots(self) -> int:
        """자리 수."""
        return self._slots

    @property
    def uses_forecast(self) -> bool:
        """예측을 쓰지 않는다."""
        return False

    @property
    def hyperparameters(self) -> tuple[Hyperparameter, ...]:
        """비중 맞추기와 순위의 여유."""
        return (*_BAND_PARAMETERS, EXIT_RANK_MULTIPLE)

    def _decide(self, inputs: PortfolioInputs) -> PortfolioDecision:
        features = inputs.observation.features
        scores = {item: -float(values[VOLATILITY_FEATURE]) for item, values in features.items()}
        selection = _rank_selection(
            scores, frozenset(scores), self._slots, self._exit_rank(self._slots)
        )
        share = equal_share(self._slots)
        return apply_rules(inputs, selection, lambda seated: dict.fromkeys(seated, share), self._band())


class MarketWideStrategy(_BuiltinStrategy):
    """시장 전체: 종목군의 모든 종목을 같은 비중으로 늘 담는다. 현금은 3층이 정한다.

    @doc: knowledge/semantic/design/Portfolio.md#53-시장-전체
    """

    def __init__(self, *, horizon_days: int = PREDICTION_DAYS) -> None:
        _require_count(horizon_days, "horizon_days")
        self._manifest_value = _manifest(
            f"market-wide-equal{_horizon_suffix(horizon_days)}-kr",
            horizon_days,
            (),
            "종목군의 모든 종목을 같은 비중으로 담는다",
        )

    @property
    def uses_forecast(self) -> bool:
        """예측을 쓰지 않는다."""
        return False

    @property
    def hyperparameters(self) -> tuple[Hyperparameter, ...]:
        """비중 맞추기."""
        return _BAND_PARAMETERS

    def _decide(self, inputs: PortfolioInputs) -> PortfolioDecision:
        universe = frozenset(inputs.observation.features)
        selection = Selection(
            scores=dict.fromkeys(universe, 0.0),
            buyable=universe,
            holdable=universe,
            switch_margin=None,
            slots=None,
        )
        share = equal_share(len(universe))
        return apply_rules(inputs, selection, lambda seated: dict.fromkeys(seated, share), self._band())


class ForecastSizeWeightStrategy(_BuiltinStrategy):
    """예측 크기에 따른 비중: 고르기는 예측 상위와 같고 비중은 p ÷ σ²에 비례한다.

    @doc: knowledge/semantic/design/Portfolio.md#54-예측-크기에-따른-비중
    """

    def __init__(
        self,
        *,
        slots: int = 20,
        cap: Decimal = Decimal("0.1"),
        horizon_days: int = PREDICTION_DAYS,
    ) -> None:
        self._slots = _require_count(slots, "slots")
        _require_count(horizon_days, "horizon_days")
        if not isinstance(cap, Decimal):
            raise TypeError(f"cap must be Decimal, got {type(cap).__name__}")
        if not 0 < cap <= 1:
            raise ValueError(f"cap must be in (0, 1], got {cap}")
        self._cap = cap
        self._manifest_value = _manifest(
            f"forecast-size-{slots}-cap-{_percent(cap)}{_horizon_suffix(horizon_days)}-kr",
            horizon_days,
            (VOLATILITY_FEATURE,),
            f"비용을 넘는 예측의 상위 {slots}개를 p ÷ 분산에 비례해 담는다(한 종목 {cap} 까지)",
        )

    @property
    def slots(self) -> int:
        """자리 수."""
        return self._slots

    @property
    def cap(self) -> Decimal:
        """한 종목의 상한 비중."""
        return self._cap

    @property
    def uses_forecast(self) -> bool:
        """예측을 쓴다."""
        return True

    @property
    def requires_calibrated(self) -> bool:
        """크기를 맞춘 예측만 받는다."""
        return True

    @property
    def hyperparameters(self) -> tuple[Hyperparameter, ...]:
        """비중 맞추기."""
        return _BAND_PARAMETERS

    def _decide(self, inputs: PortfolioInputs) -> PortfolioDecision:
        features = inputs.observation.features
        # 변동성이 0인 종목은 비중을 정할 수 없어 사지도 들지도 않는다.
        variances = {
            item: float(values[VOLATILITY_FEATURE]) ** 2 * inputs.horizon_days
            for item, values in features.items()
            if float(values[VOLATILITY_FEATURE]) > 0
        }
        selection = _cost_selection(inputs, frozenset(variances), self._slots)
        values = selection.scores

        def intended(seated: Sequence[Instrument]) -> dict[Instrument, Decimal]:
            raw = {item: values[item] / variances[item] for item in seated}
            return {item: to_share(share) for item, share in capped_shares(raw, float(self._cap)).items()}

        return apply_rules(inputs, selection, intended, self._band())


def capped_shares(raw: Mapping[Instrument, float], cap: float) -> dict[Instrument, float]:
    """양수 값에 비례해 합이 1이 되게 나누되, 한 종목은 cap을 넘지 않게 넘는 몫을 다시 나눈다.

    모두 상한에 걸리면 남는 몫은 나누지 않는다(현금이 된다).

    @doc: knowledge/semantic/design/Portfolio.md#54-예측-크기에-따른-비중
    """
    free = dict(raw)
    shares: dict[Instrument, float] = {}
    remaining = 1.0
    while free:
        total = math.fsum(free.values())
        proposed = {item: remaining * value / total for item, value in free.items()}
        over = [item for item, share in proposed.items() if share > cap]
        if not over:
            shares.update(proposed)
            break
        for item in over:
            shares[item] = cap
            remaining -= cap
            del free[item]
    return shares
