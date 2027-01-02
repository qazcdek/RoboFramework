"""우리 실전 연결과 텔레그램 연결을 고치지 않고 가짜 서버에 붙여 본다. 시험이 따로 띄우는 프로세스다.

두 이름을 이 컴퓨터의 가짜 서버로 돌리고, 그 밖의 곳으로 가려 하면 바로 끝낸다. 인증서와 이름의 검사는 그대로다.

@doc: knowledge/semantic/design/Connectors.md#57-연습용-가짜-증권사와-가짜-텔레그램
"""

import json
import os
import socket
import sys
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

_REAL_CONNECT = socket.create_connection


def _route(ports: dict[str, int]) -> None:
    """이름과 문이 맞는 연결만 가짜 서버로 보낸다."""

    def connect(address: tuple[str, int], *args: Any, **options: Any) -> socket.socket:
        port = ports.get(f"{address[0]}:{address[1]}")
        if port is None:
            print(f"tried to reach {address[0]}", file=sys.stderr, flush=True)
            os._exit(9)
        return _REAL_CONNECT(("127.0.0.1", port), *args, **options)

    def refuse(*args: Any, **options: Any) -> Any:
        if args and args[0] == "127.0.0.1":
            return real_lookup(*args, **options)
        print("tried to look a name up", file=sys.stderr, flush=True)
        os._exit(9)

    real_lookup = socket.getaddrinfo
    socket.create_connection = connect  # type: ignore[assignment]
    socket.getaddrinfo = refuse  # type: ignore[assignment]


def main(argv: list[str]) -> int:
    """설정 파일대로 조회하고, 주문해 보고, 텔레그램에 묻는다. 본 것을 JSON 한 줄로 찍는다.

    @doc: knowledge/semantic/design/Connectors.md#57-연습용-가짜-증권사와-가짜-텔레그램
    """
    config = json.loads(Path(argv[0]).read_text(encoding="utf-8"))
    _route(config["ports"])

    from roboframework.broker import OrderRequest, OrderSide, OrderType
    from roboframework.broker.client import BrokerError
    from roboframework.broker.kis_live import KisLiveBroker
    from roboframework.market import AssetClass, Instrument, Market
    from roboframework.notify import LIVE_BUTTONS, LiveOrder, TelegramBot, TelegramError, live_approval

    folder = Path(argv[0]).parent
    seen: dict[str, Any] = {}
    today = datetime.now(Market.KR.timezone).date()
    broker = KisLiveBroker(
        app_key=config["app_key"],
        app_secret=config["app_secret"],
        account_number=config["account_number"],
        token_path=folder / "token.json",
        order_journal_path=folder / "orders.json",
        # 허가는 있다고 답한다. 주문을 막는 것은 코드 안의 상수다.
        order_permit=lambda: "run",
        allow_live=True,
        call_interval=timedelta(0),
    )
    instrument = Instrument(market=Market.KR, symbol="005930", asset_class=AssetClass.STOCK)
    try:
        (balance,) = broker.get_balances()
        seen["cash"], seen["available"] = str(balance.cash), str(balance.available)
        seen["positions"] = {each.instrument.symbol: str(each.quantity) for each in broker.get_positions()}
        seen["orders"] = [each.order.order_id for each in broker.get_day_orders(today)]
        order = OrderRequest(
            instrument=instrument,
            side=OrderSide.BUY,
            quantity=Decimal(1),
            order_type=OrderType.MARKET,
            client_order_id="practice-1",
        )
        for name, act in (("place", lambda: broker.place_order(order)), ("cancel", lambda: broker.cancel_order("0005000001"))):
            try:
                act()
                seen[name] = "sent"
            except BrokerError as error:
                seen[name] = type(error).__name__
    except BrokerError as error:
        seen["broker_error"] = f"{type(error).__name__}: {error}"

    bot = TelegramBot(
        token=config["bot_token"], chat_id=config["chat_id"], state_path=folder / "bot.json", call_interval=timedelta(0)
    )
    try:
        bot.poll(timeout=0)
        until = datetime.now(UTC) + timedelta(minutes=30)
        buy = LiveOrder(name="가나전자", side=OrderSide.BUY, quantity=Decimal(1), amount=Decimal(70000))
        bot.send_confirmation(
            config["request_id"], live_approval(today, until, [buy]), expires_at=until, buttons=LIVE_BUTTONS
        )
        events = [event for _ in range(2) for event in bot.poll(timeout=2)]
        seen["events"] = [str(getattr(event, "decision", None) or getattr(event, "name", None)) for event in events]
    except TelegramError as error:
        seen["telegram_error"] = f"{type(error).__name__}: {error}"
    print(json.dumps(seen, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
