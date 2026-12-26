"""주문 구성 요소가 부르는 위험 관리 단계. 설정과 긴급 정지 파일을 읽고 판정한다.

@doc: knowledge/semantic/design/EngineRisk.md#6-riskgate
"""

import logging
from collections.abc import Iterable, Mapping
from pathlib import Path

from roboframework.broker import OrderRequest
from roboframework.risk.emergency import is_halted
from roboframework.risk.limits import SETTINGS_ENV, RiskLimits, RiskSettingsError, load_settings
from roboframework.risk.review import (
    AccountState,
    RejectReason,
    RiskDecision,
    reject_all,
    review_orders,
)

# @doc: knowledge/semantic/design/EngineRisk.md#7-기록
LOGGER_NAME = "roboframework.risk"

_logger = logging.getLogger(LOGGER_NAME)


class RiskGate:
    """설정 파일 하나를 보는 위험 관리 단계. 판정할 때마다 설정을 새로 읽는다.

    @doc: knowledge/semantic/design/EngineRisk.md#6-riskgate
    """

    def __init__(self, settings_path: Path) -> None:
        if not isinstance(settings_path, Path):
            raise TypeError(f"settings_path must be Path, got {type(settings_path).__name__}")
        self._settings_path = settings_path

    @property
    def settings_path(self) -> Path:
        return self._settings_path

    @classmethod
    def from_env(cls, environ: Mapping[str, str]) -> "RiskGate":
        """환경 변수의 설정 파일 경로로 만든다. 없으면 RiskSettingsError다.

        @doc: knowledge/semantic/design/EngineRisk.md#6-riskgate
        """
        value = environ.get(SETTINGS_ENV, "").strip()
        if not value:
            raise RiskSettingsError(f"{SETTINGS_ENV} is not set")
        return cls(Path(value))

    def review(self, state: AccountState, orders: Iterable[OrderRequest]) -> tuple[RiskDecision, ...]:
        """주문마다 판정한다. 설정이 망가졌으면 모두 거부한다.

        @doc: knowledge/semantic/design/EngineRisk.md#6-riskgate
        @doc: knowledge/semantic/design/EngineRisk.md#7-기록
        """
        if not isinstance(state, AccountState):
            raise TypeError(f"state must be AccountState, got {type(state).__name__}")
        try:
            settings = load_settings(self._settings_path)
        except RiskSettingsError as error:
            decisions = reject_all(orders, RejectReason.BAD_SETTINGS, str(error))
        else:
            decisions = review_orders(
                settings.limits, state, orders, halted=is_halted(settings.halt_file)
            )
        _log(decisions)
        return decisions

    def limits(self) -> RiskLimits | None:
        """지금 설정의 한도. 설정이 망가졌으면 None이다. 통과 여부는 review가 정한다.

        @doc: knowledge/semantic/design/EngineRisk.md#6-riskgate
        """
        try:
            return load_settings(self._settings_path).limits
        except RiskSettingsError:
            return None

    def is_halted(self) -> bool:
        """긴급 정지가 켜져 있거나 설정이 망가졌으면 참.

        @doc: knowledge/semantic/design/EngineRisk.md#6-riskgate
        """
        try:
            settings = load_settings(self._settings_path)
        except RiskSettingsError:
            return True
        return is_halted(settings.halt_file)


def _log(decisions: tuple[RiskDecision, ...]) -> None:
    rejected = [decision for decision in decisions if not decision.approved]
    for decision in rejected:
        request = decision.request
        _logger.warning(
            "risk rejected order client_order_id=%s symbol=%s side=%s quantity=%s "
            "order_type=%s limit_price=%s reasons=%s details=%s",
            request.client_order_id,
            request.instrument.symbol,
            request.side,
            request.quantity,
            request.order_type,
            request.limit_price,
            ",".join(rejection.reason for rejection in decision.rejections),
            "; ".join(rejection.detail for rejection in decision.rejections),
        )
    _logger.info(
        "risk review approved=%d rejected=%d", len(decisions) - len(rejected), len(rejected)
    )
