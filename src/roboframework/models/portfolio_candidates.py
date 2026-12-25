"""2층의 첫 후보 전략 셋: 느린 옮김(C), 예측 상위의 역변동성 비중(A), 낮은 베타(G).

지금 운용하는 전략의 파일(portfolio_strategies)은 바꾸지 않고 그 틀을 가져다 쓴다.

@doc: knowledge/semantic/design/Portfolio.md#13-첫-후보-전략-셋
"""

import dataclasses
from collections.abc import Sequence
from decimal import Decimal

from roboframework.features import PREDICTION_DAYS, VOLATILITY_FEATURE, PartKind, find_part
from roboframework.features.beta_parts import BETA_DAYS, BETA_INDEX
from roboframework.market import Instrument

from ._portfolio_rules import Band, apply_rules, equal_share, hold_all, to_share
from .hyperparameters import (
    BAND_LOWER,
    BAND_UPPER,
    EXIT_RANK_MULTIPLE,
    REBALANCE,
    SPEED,
    Hyperparameter,
    Rebalance,
)
from .portfolio import PortfolioDecision, PortfolioInputs
from .portfolio_strategies import (
    CostAwareTopEqualStrategy,
    ForecastSizeWeightStrategy,
    _BuiltinStrategy,
    _horizon_suffix,
    _manifest,
    _percent,
    _rank_selection,
    _require_count,
    capped_shares,
)

_BAND_PARAMETERS = (REBALANCE, BAND_UPPER, BAND_LOWER, SPEED)

# 전략 G가 쓰는 통계량의 열 이름: beta_kospi200_252d(Features.md 10.5).
BETA_FEATURE = find_part(PartKind.FEATURE, "beta").column(  # type: ignore[attr-defined]
    {"days": BETA_DAYS, "index": BETA_INDEX}
)


def _require_cap(cap: object) -> Decimal:
    if not isinstance(cap, Decimal):
        raise TypeError(f"cap must be Decimal, got {type(cap).__name__}")
    if not 0 < cap <= 1:
        raise ValueError(f"cap must be in (0, 1], got {cap}")
    return cap


class SlowTradeStrategy(ForecastSizeWeightStrategy):
    """C. 느린 옮김(Gârleanu·Pedersen): 겨냥은 5.4의 p ÷ σ², 하루에 남은 차이의 1 ÷ H만 늘 옮긴다.

    @doc: knowledge/semantic/design/Portfolio.md#131-c-느린-옮김
    """

    def __init__(
        self,
        *,
        slots: int = 20,
        cap: Decimal = Decimal("0.1"),
        horizon_days: int = PREDICTION_DAYS,
    ) -> None:
        super().__init__(slots=slots, cap=cap, horizon_days=horizon_days)
        self._speed = to_share(1 / horizon_days)
        self._manifest_value = _manifest(
            f"slow-trade-{slots}-cap-{_percent(cap)}{_horizon_suffix(horizon_days)}-kr",
            horizon_days,
            (VOLATILITY_FEATURE,),
            f"p ÷ 분산에 비례한 겨냥(상위 {slots}개, 한 종목 {cap} 까지)으로 하루에 남은 차이의 "
            f"1/{horizon_days}씩 옮긴다",
        )

    @property
    def hyperparameters(self) -> tuple[Hyperparameter, ...]:
        """없음. 옮기는 법은 논문의 규칙으로 고정한다."""
        return ()

    def _band(self) -> Band:
        # 여유 폭이 없고 늘 겨냥 쪽으로 간다. upper와 lower는 always에서 쓰이지 않는다.
        return Band(
            rebalance=Rebalance.ALWAYS,
            upper=to_share(BAND_UPPER.default),
            lower=to_share(BAND_LOWER.default),
            speed=self._speed,
        )


class InverseVolatilityTopStrategy(CostAwareTopEqualStrategy):
    """A. 예측 상위의 역변동성 비중: 5.1처럼 고르고 자리에 든 n종목에 (n ÷ slots)를 1 ÷ σ에 비례해 나눈다.

    @doc: knowledge/semantic/design/Portfolio.md#132-a-예측-상위의-역변동성-비중
    """

    def __init__(
        self,
        *,
        slots: int = 20,
        cap: Decimal = Decimal("0.1"),
        horizon_days: int = PREDICTION_DAYS,
    ) -> None:
        super().__init__(slots=slots, horizon_days=horizon_days)
        self._cap = _require_cap(cap)
        self._manifest_value = _manifest(
            f"top-{slots}-inverse-volatility-cap-{_percent(cap)}{_horizon_suffix(horizon_days)}-kr",
            horizon_days,
            (VOLATILITY_FEATURE,),
            f"비용을 넘는 예측의 상위 {slots}개를 1 ÷ {VOLATILITY_FEATURE}에 비례해 담는다"
            f"(한 종목 {cap} 까지)",
        )

    @property
    def cap(self) -> Decimal:
        """한 종목의 상한 비중."""
        return self._cap

    def _decide(self, inputs: PortfolioInputs) -> PortfolioDecision:
        if not inputs.is_calibrated and self._skips():
            return hold_all(inputs)
        volatility = {
            item: float(values[VOLATILITY_FEATURE])
            for item, values in inputs.observation.features.items()
        }
        # 변동성이 0인 종목은 비중을 정할 수 없어 사지도 들지도 않는다.
        usable = frozenset(item for item, value in volatility.items() if value > 0)
        selection = self._selection(inputs)
        selection = dataclasses.replace(
            selection, buyable=selection.buyable & usable, holdable=selection.holdable & usable
        )
        slots = self.slots
        cap = float(self._cap)

        def intended(seated: Sequence[Instrument]) -> dict[Instrument, Decimal]:
            if not seated:
                return {}
            total = len(seated) / slots
            raw = {item: 1 / volatility[item] for item in seated}
            shares = capped_shares(raw, min(1.0, cap / total))
            return {item: to_share(share * total) for item, share in shares.items()}

        return apply_rules(inputs, selection, intended, self._band())


class LowBetaStrategy(_BuiltinStrategy):
    """G. 낮은 베타: KOSPI200에 대한 252일 베타가 낮은 slots개를 같은 비중으로 담고 순위에 여유를 둔다.

    @doc: knowledge/semantic/design/Portfolio.md#133-g-낮은-베타
    """

    def __init__(self, *, slots: int = 20, horizon_days: int = PREDICTION_DAYS) -> None:
        self._slots = _require_count(slots, "slots")
        _require_count(horizon_days, "horizon_days")
        self._manifest_value = _manifest(
            f"low-beta-{slots}{_horizon_suffix(horizon_days)}-kr",
            horizon_days,
            (BETA_FEATURE,),
            f"{BETA_FEATURE}가 낮은 {slots}개를 같은 비중으로 담는다",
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
        scores = {item: -float(values[BETA_FEATURE]) for item, values in features.items()}
        selection = _rank_selection(
            scores, frozenset(scores), self._slots, self._exit_rank(self._slots)
        )
        share = equal_share(self._slots)
        return apply_rules(inputs, selection, lambda seated: dict.fromkeys(seated, share), self._band())

