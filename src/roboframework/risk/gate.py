"""주문 구성 요소가 부르는 위험 관리 단계. 설정과 긴급 정지 파일을 읽고 판정한다.

@doc: knowledge/semantic/design/EngineRisk.md#6-riskgate
"""

import logging
from collections.abc import Iterable, Mapping
from dataclasses import replace
from decimal import Decimal
from pathlib import Path

from roboframework.broker import AccountMode, OrderRequest
from roboframework.risk.emergency import halt_state, is_halted
from roboframework.risk.limits import SETTINGS_ENV, RiskLimits, RiskSettings, RiskSettingsError, load_settings
from roboframework.risk.live_halt import LIVE_HALT_DIR_ENV, LiveHalt, look_at_live_halt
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

    live_halt_dir는 실전의 정지 파일의 폴더다. 실전인데 없으면 정지를 볼 수 없어 막는다. 모의에는 쓰지 않는다.

    @doc: knowledge/semantic/design/EngineRisk.md#6-riskgate
    """

    def __init__(
        self, settings_path: Path, account: AccountMode = AccountMode.PAPER, *, live_halt_dir: str | None = None
    ) -> None:
        if not isinstance(settings_path, Path):
            raise TypeError(f"settings_path must be Path, got {type(settings_path).__name__}")
        if not isinstance(account, AccountMode):
            raise TypeError(f"account must be AccountMode, got {type(account).__name__}")
        self._settings_path = settings_path
        self._account = account
        self._live_halt_dir = live_halt_dir

    @property
    def account(self) -> AccountMode:
        return self._account

    @property
    def settings_path(self) -> Path:
        return self._settings_path

    @classmethod
    def from_env(cls, environ: Mapping[str, str], account: AccountMode = AccountMode.PAPER) -> "RiskGate":
        """환경 변수의 설정 파일 경로로 만든다. 없으면 RiskSettingsError다.

        @doc: knowledge/semantic/design/EngineRisk.md#6-riskgate
        """
        value = environ.get(SETTINGS_ENV, "").strip()
        if not value:
            raise RiskSettingsError(f"{SETTINGS_ENV} is not set")
        return cls(Path(value), account, live_halt_dir=environ.get(LIVE_HALT_DIR_ENV))

    def review(
        self, state: AccountState, orders: Iterable[OrderRequest], *, account_cap: Decimal | None = None
    ) -> tuple[RiskDecision, ...]:
        """주문마다 판정한다. 설정이 망가졌으면 모두 거부한다. account_cap은 max_account_value를 낮추기만 한다.

        @doc: knowledge/semantic/design/EngineRisk.md#6-riskgate
        @doc: knowledge/semantic/design/EngineRisk.md#7-기록
        """
        if not isinstance(state, AccountState):
            raise TypeError(f"state must be AccountState, got {type(state).__name__}")
        try:
            settings = load_settings(self._settings_path, self._account)
        except RiskSettingsError as error:
            decisions = reject_all(orders, RejectReason.BAD_SETTINGS, str(error))
        else:
            limits = settings.limits
            if account_cap is not None:
                own = limits.max_account_value
                limits = replace(limits, max_account_value=account_cap if own is None else min(own, account_cap))
            decisions = review_orders(
                limits, state, orders, halted=self._is_halted(settings)
            )
        _log(decisions)
        return decisions

    def limits(self) -> RiskLimits | None:
        """지금 설정의 한도. 설정이 망가졌으면 None이다. 통과 여부는 review가 정한다.

        @doc: knowledge/semantic/design/EngineRisk.md#6-riskgate
        """
        try:
            return load_settings(self._settings_path, self._account).limits
        except RiskSettingsError:
            return None

    def settings_problem(self) -> str | None:
        """설정을 읽을 수 없거나 이 계좌의 것이 아니면 그 까닭. 멀쩡하면 None이다.

        @doc: knowledge/semantic/design/EngineRisk.md#6-riskgate
        """
        try:
            load_settings(self._settings_path, self._account)
        except (RiskSettingsError, RecursionError) as error:
            return str(error)
        return None

    def is_halted(self) -> bool:
        """긴급 정지가 켜져 있거나 설정이 망가졌으면 참.

        @doc: knowledge/semantic/design/EngineRisk.md#6-riskgate
        """
        try:
            settings = load_settings(self._settings_path, self._account)
        except RiskSettingsError:
            return True
        return self._is_halted(settings)

    def _is_halted(self, settings: RiskSettings) -> bool:
        if self._account is AccountMode.LIVE:
            return look_at_live_halt(self._live_halt_dir, settings.halt_file).state is not False
        return is_halted(settings.halt_file)

    def halt_state(self) -> bool | None:
        """사람에게 알릴 긴급 정지. 정지 파일을 볼 수 없으면 None이고 그 밖은 is_halted와 같다.

        @doc: knowledge/semantic/design/EngineRisk.md#6-riskgate
        """
        if self._account is AccountMode.LIVE:
            return self.live_halt().state
        try:
            settings = load_settings(self._settings_path, self._account)
        except RiskSettingsError:
            return True
        return halt_state(settings.halt_file)

    def live_halt(self) -> LiveHalt:
        """실전의 긴급 정지와, 모르면 그 까닭. 한도 파일이 망가졌어도 정지 파일의 폴더는 본다.

        @doc: knowledge/semantic/design/EngineRisk.md#54-실전의-정지를-보는-자리
        """
        try:
            halt_file = load_settings(self._settings_path, self._account).halt_file
        except (RiskSettingsError, RecursionError):
            halt_file = None
        return look_at_live_halt(self._live_halt_dir, halt_file)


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
