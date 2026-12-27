"""증권사 연결을 만드는 하나. 실전 모듈을 가져오고 allow_live를 참으로 주는 곳은 저장소에서 여기뿐이다.

@doc: knowledge/semantic/design/EngineLive.md#34-허가와-실전-연결의-코드
"""

from collections.abc import Mapping
from typing import TYPE_CHECKING

from roboframework.broker import AccountMode, BrokerClient, BrokerError
from roboframework.secrets import SecretError, SecretPaths, load_key, read_live_order_keys
from roboframework.trading.accounts import AccountPaths, named_account
from roboframework.trading.live_guard import LiveGuard, LivePermitError
from roboframework.trading.live_permit import account_check
from roboframework.trading.prices import MarketView

if TYPE_CHECKING:
    from roboframework.trading.live_access import LiveAccess


def open_broker(
    paths: AccountPaths, market: MarketView, environ: Mapping[str, str], access: "LiveAccess | None" = None
) -> BrokerClient:
    """정한 계좌의 증권사 연결. 이름이 비었거나 paper면 모의이고, live면 허가와 계좌의 짝이 맞을 때만 만든다.

    허가가 없으면 LivePermitError, 다른 계좌의 키면 WrongAccountError, 키를 읽지 못하면 BrokerError다. 증권사를 부르지 않는다.

    @doc: knowledge/semantic/design/EngineTrading.md#81-정한-계좌
    @doc: knowledge/semantic/design/EngineLive.md#34-허가와-실전-연결의-코드
    """
    if named_account(environ) is not AccountMode.LIVE:
        from roboframework.broker.kis import KisPaperBroker

        return KisPaperBroker.from_env(
            token_path=paths.token_file,
            order_journal_path=paths.broker_orders_file,
            instrument_for=market.instrument_for,
        )
    if access is None:
        raise LivePermitError("there is no live permit")
    guard = LiveGuard.from_env(paths, access.inputs(), environ)
    refusal = guard.permit_refusal(access.today())
    if refusal is not None:
        raise LivePermitError(refusal)
    try:
        keys = read_live_order_keys(environ)
        check = account_check(keys.account_number, load_key(SecretPaths.from_env(environ).key_file))
    except (SecretError, ValueError) as error:
        raise BrokerError(f"cannot read the live order keys: {error}") from None
    access.open_with(check)
    from roboframework.broker.kis_live import KisLiveBroker

    return KisLiveBroker.from_env(
        token_path=paths.token_file,
        lookup=keys.values.get,
        instrument_for=market.instrument_for,
        allow_live=True,
        order_permit=access.order_level,
        order_journal_path=paths.live_orders_file,
    )
