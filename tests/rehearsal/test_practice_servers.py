"""연습용 가짜 증권사와 가짜 텔레그램을 검증한다. 이 컴퓨터 안의 서버만 부르고 밖으로 나가지 않는다.

@doc: knowledge/semantic/design/Connectors.md#57-연습용-가짜-증권사와-가짜-텔레그램
"""

import ast
import http.client
import json
import os
import signal
import socket
import ssl
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from urllib.parse import urlencode, urlsplit

import pytest

from roboframework.broker import OrderStatus
from roboframework.broker.kis_account import KisBrokerError
from roboframework.broker.kis_live import LIVE_ACCOUNT_QUERIES, LIVE_ORDER_CALLS, KisLiveBroker
from roboframework.marketdata.http import HttpRequest, HttpResponse
from roboframework.marketdata.source import FailureKind, MarketDataError
from roboframework.notify import ConfirmationAnswer, Decision, TelegramBot, TelegramMaybeSent, TelegramNotSent
from roboframework.trading import live_release, rehearsal

HERE = Path(__file__).parent
ROOT = HERE.parents[1]
FIXTURES = ROOT / "tests" / "unit" / "roboframework" / "broker" / "fixtures"
# 가짜 서버의 파일은 컨테이너에서 폴더째 따로 돌므로 서로를 짧은 이름으로 가져온다.
sys.path.insert(0, str(HERE))

import fake_kis  # noqa: E402
import fake_telegram  # noqa: E402
import practice_http  # noqa: E402
import practice_setup  # noqa: E402

KEY, SECRET = "PSPRACTICE00000000000000000000000000", "PRACTICE/secret+" + "0" * 60
ACCOUNT, OTHER = "00000001", "00005678"
BOT_TOKEN = "123456789:PRACTICE-bot-token-0000000000000000"
CHAT = 424242
LIVE_ID = "live-trade-2026-12-28-1a2b3c4d"
CODES = practice_setup.order_codes()
KIS = {
    "app_key": KEY,
    "app_secret": SECRET,
    "account_number": ACCOUNT,
    "order_codes": CODES,
    "cash": 3_000_000,
    "prices": {"005930": 70_000, "009150": 150_000},
    "names": {"005930": "삼성전자"},
}
TELEGRAM = {"bot_token": BOT_TOKEN, "chat_id": CHAT}


@pytest.fixture(scope="session")
def certificates(tmp_path_factory: pytest.TempPathFactory) -> dict[str, Path]:
    """시험마다 새로 만든 연습용 인증서.

    @doc: knowledge/semantic/design/Connectors.md#57-연습용-가짜-증권사와-가짜-텔레그램
    """
    return practice_setup.make_certificates(tmp_path_factory.mktemp("certificates") / "made")


class Running:
    """이 프로세스에서 도는 가짜 서버 하나와, 그것만 부르는 HTTP 함수.

    @doc: knowledge/semantic/design/Connectors.md#57-연습용-가짜-증권사와-가짜-텔레그램
    """

    def __init__(self, make: Any, config: dict[str, Any], folder: Path, certificates: dict[str, Path]) -> None:
        folder.mkdir(exist_ok=True)
        self.folder, self.name = folder, make.name
        self.server = practice_http.PracticeServer(
            ("127.0.0.1", 0), make(config), config, folder, certificates["certificate"], certificates["key"]
        )
        self._trust = ssl.create_default_context(cafile=certificates["authority"])
        self._thread = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.01})
        self._thread.start()
        self._finished = False

    def __call__(self, request: HttpRequest) -> HttpResponse:
        parts = urlsplit(request.url)
        connection = http.client.HTTPConnection("127.0.0.1", self.server.server_address[1], timeout=5)
        try:
            raw = socket.create_connection(("127.0.0.1", self.server.server_address[1]), timeout=5)
            connection.sock = self._trust.wrap_socket(raw, server_hostname=parts.hostname)
            target = parts.path + (f"?{parts.query}" if parts.query else "")
            connection.request(request.method, target, request.body, {**request.headers, "host": parts.netloc})
            answer = connection.getresponse()
            headers = {name.lower(): value for name, value in answer.getheaders()}
            return HttpResponse(status=answer.status, body=answer.read(), headers=headers)
        except (OSError, http.client.HTTPException) as error:
            raise MarketDataError(type(error).__name__, kind=FailureKind.TRANSIENT) from None
        finally:
            connection.close()

    def finish(self) -> int:
        """멈추고 종료 코드를 준다."""
        if not self._finished:
            self._finished = True
            self.server.stop()
            self._thread.join(5)
            self.code = self.server.finish()
        return self.code

    def lines(self, call: str | None = None) -> list[dict[str, Any]]:
        """장부에서 요청의 줄."""
        text = (self.folder / f"{self.name}-ledger.jsonl").read_text(encoding="utf-8")
        found = [json.loads(line) for line in text.splitlines()]
        return [line for line in found if line["event"] == "request" and call in (None, line["call"])]


@pytest.fixture
def start(tmp_path: Path, certificates: dict[str, Path]) -> Iterator[Callable[..., Running]]:
    """가짜 서버를 띄우는 함수. 시험이 끝나면 모두 멈춘다.

    @doc: knowledge/semantic/design/Connectors.md#57-연습용-가짜-증권사와-가짜-텔레그램
    """
    made: list[Running] = []

    def make(kind: Any, *faults: dict[str, Any], folder: str = "run", **changes: Any) -> Running:
        base = KIS if kind is fake_kis.FakeKis else TELEGRAM
        made.append(Running(kind, {**base, **changes, "faults": list(faults)}, tmp_path / folder, certificates))
        return made[-1]

    yield make
    for running in made:
        running.finish()


def _broker(server: Running, tmp_path: Path, **changes: Any) -> KisLiveBroker:
    options: dict[str, Any] = {
        "app_key": KEY,
        "app_secret": SECRET,
        "account_number": ACCOUNT,
        "token_path": tmp_path / "token.json",
        "order_journal_path": tmp_path / "orders.json",
        "allow_live": True,
        "http": server,
        "sleep": lambda seconds: None,
        "call_interval": timedelta(0),
    }
    return KisLiveBroker(**options | changes)


def _send(server: Running, side: str, body: dict[str, str], *, token: str = "PRACTICE-TOKEN-000001") -> HttpResponse:
    """실전 주문의 요청을 그대로 지어 가짜 서버에 바로 보낸다. 우리 연결은 상수가 거짓이라 보내지 않는다."""
    path = fake_kis.CANCEL_PATH if side == "cancel" else fake_kis.ORDER_PATH
    headers = {
        "content-type": "application/json; charset=utf-8",
        "authorization": f"Bearer {token}",
        "appkey": KEY,
        "appsecret": SECRET,
        "tr_id": CODES[side],
        "custtype": "P",
    }
    url = f"https://{fake_kis.FakeKis.host}{path}"
    return server(HttpRequest(method="POST", url=url, headers=headers, body=json.dumps(body).encode()))


def _order(server: Running, side: str, symbol: str, quantity: int, price: int = 0) -> dict[str, Any]:
    body = {
        "CANO": ACCOUNT,
        "ACNT_PRDT_CD": "01",
        "PDNO": symbol,
        "ORD_DVSN": "00" if price else "01",
        "ORD_QTY": str(quantity),
        "ORD_UNPR": str(price),
        "EXCG_ID_DVSN_CD": "KRX",
    }
    if side == "sell":
        body["SLL_TYPE"] = "01"
    return json.loads(_send(server, side, body).body)  # type: ignore[no-any-return]


def _cancel(server: Running, order_id: str, quantity: int) -> dict[str, Any]:
    body = {
        "CANO": ACCOUNT,
        "ACNT_PRDT_CD": "01",
        "KRX_FWDG_ORD_ORGNO": "06010",
        "ORGN_ODNO": order_id,
        "ORD_DVSN": "00",
        "RVSE_CNCL_DVSN_CD": "02",
        "ORD_QTY": str(quantity),
        "ORD_UNPR": "0",
        "QTY_ALL_ORD_YN": "Y",
        "EXCG_ID_DVSN_CD": "KRX",
    }
    return json.loads(_send(server, "cancel", body).body)  # type: ignore[no-any-return]


_CANCEL_NOTHING = {
    "CANO": ACCOUNT, "ACNT_PRDT_CD": "01", "KRX_FWDG_ORD_ORGNO": "06010", "ORGN_ODNO": "0009999999", "ORD_DVSN": "00",
    "RVSE_CNCL_DVSN_CD": "02", "ORD_QTY": "1", "ORD_UNPR": "0", "QTY_ALL_ORD_YN": "Y", "EXCG_ID_DVSN_CD": "KRX",
}  # fmt: skip


def _today(broker: KisLiveBroker) -> list[Any]:
    return list(broker.get_day_orders(practice_http.now().date()))


def _fault(name: str, do: str, call: str, when: dict[str, Any] | None = None, **options: Any) -> dict[str, Any]:
    return {"name": name, "do": do, "when": {"call": call, **(when or {})}, **options}


def _cash(broker: KisLiveBroker) -> tuple[Decimal, Decimal]:
    (balance,) = broker.get_balances()
    return balance.cash, balance.available


def test_orders_move_cash_and_holdings(start: Callable[..., Running], tmp_path: Path) -> None:
    """체결, 미체결, 취소, 매도가 현금과 보유에 맞게 들어가고 우리 실전 연결이 그대로 읽는다.

    @doc: knowledge/semantic/design/Connectors.md#57-연습용-가짜-증권사와-가짜-텔레그램
    """
    server = start(fake_kis.FakeKis, fee_rate="0.001", sell_tax_rate="0.002")
    broker = _broker(server, tmp_path)
    assert _cash(broker) == (3_000_000, 3_000_000) and not broker.get_positions() and _today(broker) == []
    assert _order(server, "buy", "005930", 10)["output"]["ODNO"] == "0005000001"
    assert _cash(broker) == (2_299_300, 2_299_300)
    assert _order(server, "buy", "005930", 5, 60_000)["rt_cd"] == "0"
    assert _cash(broker) == (2_299_300, 1_999_000)
    assert _order(server, "sell", "005930", 4)["rt_cd"] == "0"
    assert _cash(broker)[0] == 2_299_300 + 280_000 - 280 - 560
    (position,) = broker.get_positions()
    assert (position.quantity, position.average_price) == (6, 70_000)
    assert _cancel(server, "0005000002", 5)["rt_cd"] == "0"
    assert _cash(broker)[0] == _cash(broker)[1]
    orders = {item.order.order_id: item for item in _today(broker)}
    status = [orders[f"{5_000_000 + number:010d}"].order.status for number in (1, 2, 3)]
    assert status == [OrderStatus.FILLED, OrderStatus.CANCELLED, OrderStatus.FILLED]
    assert orders["0005000004"].original_order_id == "0005000002"
    fills = {fill.order_id: (fill.filled_quantity, fill.filled_amount) for fill in broker.get_fill_summaries(practice_http.now().date())}
    assert fills == {"0005000001": (10, 700_000), "0005000003": (4, 280_000)}


def test_ledger_orders_pair_with_the_fills(start: Callable[..., Running], tmp_path: Path) -> None:
    """계좌번호가 `00000001`이어도 장부의 주문 번호가 가려지지 않아 주문과 체결이 짝지어진다. 계좌번호는 남지 않는다.

    @doc: knowledge/semantic/design/Connectors.md#57-연습용-가짜-증권사와-가짜-텔레그램
    """
    assert ACCOUNT == "00000001"
    server = start(fake_kis.FakeKis)
    broker = _broker(server, tmp_path)
    broker.get_balances()
    for quantity in range(1, 13):
        _order(server, "buy", "005930", quantity % 3 + 1)
    waiting = _order(server, "buy", "005930", 1, 60_000)["output"]["ODNO"]
    _cancel(server, waiting, 1)
    ledger = {line["order"]["order_id"]: int(line["order"]["quantity"]) for line in server.lines("buy")}
    fills = {fill.order_id: fill.filled_quantity for fill in broker.get_fill_summaries(practice_http.now().date())}
    assert len(fills) == 12 and fills == {number: ledger[number] for number in ledger if number != waiting}
    (cancel,) = server.lines("cancel")
    assert cancel["order"]["original"] == waiting
    assert set(ledger) | {cancel["order"]["order_id"]} == {item.order.order_id for item in _today(broker)}
    for name in ("kis-ledger.jsonl", "requests.jsonl"):
        text = (server.folder / name).read_text(encoding="utf-8")
        assert ACCOUNT not in text and "***" not in text


def test_limit_orders_and_cancels_add_up(start: Callable[..., Running], tmp_path: Path) -> None:
    """지정가는 고장으로 체결시켜도 지정가보다 나쁘지 않고, 취소를 섞어도 현금과 보유가 체결의 합과 맞는다.

    @doc: knowledge/semantic/design/Connectors.md#57-연습용-가짜-증권사와-가짜-텔레그램
    """
    server = start(
        fake_kis.FakeKis,
        _fault("일부", "outcome", "buy", {"nth": 2}, result="partial", quantity=2),
        _fault("모두", "outcome", "buy", {"nth": 3}, result="filled"),
        _fault("팔기", "outcome", "sell", {"nth": 2}, result="partial", quantity=1),
        _fault("나중", "account_change", "orders", {"nth": 2}, fill_open=True),
        fee_rate="0.00015",
        sell_tax_rate="0.002",
        holdings={"009150": {"quantity": 5, "average_price": 140_000}},
    )
    broker = _broker(server, tmp_path)
    broker.get_balances()
    _order(server, "buy", "005930", 3, 75_000)  # 시세가 더 좋다: 70,000
    partial = _order(server, "buy", "005930", 5, 65_000)["output"]["ODNO"]  # 2주만 65,000
    _order(server, "buy", "005930", 1, 60_000)  # 고장으로 모두 체결: 60,000
    _order(server, "sell", "009150", 1, 145_000)  # 시세가 더 좋다: 150,000
    _order(server, "sell", "009150", 3, 160_000)  # 1주만 160,000
    _order(server, "buy", "005930", 4, 50_000)  # 열린 채
    assert _cancel(server, partial, 3)["rt_cd"] == "0"
    assert _cancel(server, partial, 3)["rt_cd"] == "1"
    fees = [int(Decimal(amount) * Decimal("0.00015") + Decimal("0.5")) for amount in (210_000, 130_000, 60_000, 150_000, 160_000)]
    cash = 3_000_000 - 210_000 - 130_000 - 60_000 + 150_000 + 160_000 - sum(fees) - 300 - 320
    assert _cash(broker) == (cash, cash - 200_000 - 30)
    _today(broker)
    day = practice_http.now().date()
    average = [fill.filled_amount / fill.filled_quantity for fill in broker.get_fill_summaries(day)]
    assert average == [70_000, 65_000, 60_000, 150_000, 160_000, 50_000]
    # 남은 매도 2주(160,000)와 열린 매수 4주(50,000)가 체결됐다. 비용은 주문의 합으로 셈한다.
    sold = 72 - fees[4] + 640
    end = cash - 200_000 - 30 + 320_000 - sold
    assert _cash(broker) == (end, end)
    assert {each.instrument.symbol: each.quantity for each in broker.get_positions()} == {"005930": 10, "009150": 1}


@pytest.mark.parametrize(("cash", "second", "left"), [(203_167, "0", 0), (203_166, "1", 81_266)])
def test_accepted_orders_never_make_the_cash_negative(
    start: Callable[..., Running], tmp_path: Path, cash: int, second: str, left: int
) -> None:
    """열린 매수가 수수료까지 잡아 둔다. 받아들인 주문이 나눠서 모두 체결돼도 현금이 음수가 되지 않는다.

    @doc: knowledge/semantic/design/Connectors.md#57-연습용-가짜-증권사와-가짜-텔레그램
    """
    server = start(
        fake_kis.FakeKis,
        _fault("일부", "outcome", "buy", result="partial", quantity=1),
        _fault("나중", "account_change", "orders", fill_open=True),
        fee_rate="0.015",
        cash=cash,
        prices={"005930": 40_100},
    )
    broker = _broker(server, tmp_path)
    broker.get_balances()
    # 세 주는 120,099원과 수수료 1,801원, 두 주는 80,066원과 1,201원이다. 합이 203,167원이다.
    assert _order(server, "buy", "005930", 3, 40_033)["rt_cd"] == "0"
    assert _order(server, "buy", "005930", 2, 40_033)["rt_cd"] == second
    assert _cash(broker)[1] == left
    _today(broker)
    assert _cash(broker) == (left, left)


def test_orders_the_account_cannot_pay_are_refused(start: Callable[..., Running], tmp_path: Path) -> None:
    """돈이나 주식이 모자란 주문과, 취소할 것이 없는 취소를 거절하고 계좌는 그대로다.

    @doc: knowledge/semantic/design/Connectors.md#57-연습용-가짜-증권사와-가짜-텔레그램
    """
    server = start(fake_kis.FakeKis, holdings={"005930": {"quantity": 2, "average_price": 60_000}})
    broker = _broker(server, tmp_path)
    refused = [
        _order(server, "buy", "005930", 43),
        _order(server, "sell", "005930", 3),
        _order(server, "buy", "000660", 1),
        _cancel(server, "0005000001", 1),
    ]
    assert [answer["rt_cd"] for answer in refused] == ["1"] * 4
    assert _today(broker) == [] and _cash(broker)[0] == 3_000_000
    kinds = [(line["answer"]["kind"], line["answer"]["applied"]) for line in server.lines() if "order" in line]
    assert kinds == [("refused", False)] * 4


@pytest.mark.parametrize(
    ("result", "quantity", "status", "filled"),
    [
        ("partial", 3, OrderStatus.PARTIALLY_FILLED, 3),
        ("open", 1, OrderStatus.PENDING, 0),
        ("rejected", 1, OrderStatus.REJECTED, 0),
        ("filled", 1, OrderStatus.FILLED, 5),
    ],
)
def test_outcomes(
    start: Callable[..., Running], tmp_path: Path, result: str, quantity: int, status: OrderStatus, filled: int
) -> None:
    """받은 주문의 끝을 정한 대로 낸다. 둘째 주문부터는 보통대로다.

    @doc: knowledge/semantic/design/Connectors.md#57-연습용-가짜-증권사와-가짜-텔레그램
    """
    server = start(fake_kis.FakeKis, _fault("끝", "outcome", "buy", result=result, quantity=quantity))
    _broker(server, tmp_path).get_balances()
    for _ in range(2):
        assert _order(server, "buy", "005930", 5)["rt_cd"] == "0"
    first, second = _today(_broker(server, tmp_path))
    assert (first.order.status, first.order.filled_quantity) == (status, filled)
    assert second.order.status is OrderStatus.FILLED
    assert _cash(_broker(server, tmp_path))[0] == 3_000_000 - 70_000 * (filled + 5)


def test_answers_have_the_same_fields_as_the_fixtures(start: Callable[..., Running], tmp_path: Path) -> None:
    """답의 칸 이름과 값의 타입이 단위 시험의 고정 응답과 같다.

    @doc: knowledge/semantic/design/Connectors.md#57-연습용-가짜-증권사와-가짜-텔레그램
    """
    server = start(
        fake_kis.FakeKis, page_rows={"balance": 1}, holdings={"009150": {"quantity": 1, "average_price": 140_000}}
    )
    broker = _broker(server, tmp_path)
    answers: dict[str, Any] = {}
    pages: list[Any] = []

    def keep(request: HttpRequest) -> HttpResponse:
        response = server(request)
        answers[urlsplit(request.url).path] = json.loads(response.body)
        pages.append(answers[urlsplit(request.url).path])
        return response

    broker._session._http = keep
    placed = _order(server, "buy", "005930", 1)
    assert placed["rt_cd"] == "1"  # 토큰을 아직 받지 않았다.
    broker.get_balances()
    placed = _order(server, "buy", "005930", 1)
    waiting = _order(server, "buy", "005930", 1, 60_000)
    broker.get_positions()
    first, second = pages[-2:]
    assert first["ctx_area_nk100"] and not second["ctx_area_nk100"]
    _today(broker)

    def shape(value: Any) -> Any:
        if isinstance(value, dict):
            return {name: shape(item) for name, item in value.items()}
        return [shape(value[0])] if isinstance(value, list) else type(value).__name__

    for name, answer in {
        "balance.json": first,
        "balance_page2.json": second,
        "buyable.json": answers[fake_kis.BUYABLE_PATH],
        "daily_orders.json": answers[fake_kis.ORDERS_PATH],
        "order_cash.json": placed,
        "order_cancel.json": _cancel(server, waiting["output"]["ODNO"], 1),
    }.items():
        assert shape(answer) == shape(json.loads((FIXTURES / name).read_text(encoding="utf-8"))), name


def test_the_same_requests_get_the_same_answers(
    start: Callable[..., Running], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """같은 설정과 같은 시각에 같은 차례로 물으면 답이 바이트까지 같고, 조회를 되풀이해도 같다.

    @doc: knowledge/semantic/design/Connectors.md#57-연습용-가짜-증권사와-가짜-텔레그램
    """
    fixed = practice_http.now().replace(hour=9, minute=5, second=1)
    for module in (practice_http, fake_kis):
        monkeypatch.setattr(module, "now", lambda: fixed)
    runs = []
    for name in ("a", "b"):
        server, bodies = start(fake_kis.FakeKis, folder=name), []
        broker = _broker(server, tmp_path / name)

        def keep(request: HttpRequest, server: Running = server, bodies: list[bytes] = bodies) -> HttpResponse:
            response = server(request)
            bodies.append(response.body)
            return response

        broker._session._http = keep
        broker.get_balances()
        _order(server, "buy", "005930", 2)
        broker.get_positions()
        broker.get_positions()
        assert bodies[-1] == bodies[-2]
        runs.append(bodies)
    assert runs[0] == runs[1]


def test_ledger_says_what_came_without_secrets(start: Callable[..., Running], tmp_path: Path) -> None:
    """장부에 때, 길, 거래 코드, 주문의 종목·수량·가격, 답의 갈래가 있고 키, 토큰, 계좌번호는 없다.

    @doc: knowledge/semantic/design/Connectors.md#57-연습용-가짜-증권사와-가짜-텔레그램
    """
    server = start(fake_kis.FakeKis)
    broker = _broker(server, tmp_path)
    broker.get_balances()
    _order(server, "buy", "005930", 3, 71_000)
    foreign = "PSsomeoneelse0000000000000000000000x"
    with pytest.raises(KisBrokerError):
        _broker(server, tmp_path / "x", app_key=foreign).get_balances()
    with pytest.raises(KisBrokerError):
        _broker(server, tmp_path, account_number="87654321").get_balances()
    lines = server.lines()
    assert [(line["call"], line["key"], line.get("account")) for line in lines] == [
        ("token", "match", None),
        ("balance", "match", "match"),
        ("buyable", "match", "match"),
        ("buy", "match", "match"),
        ("token", "other", None),
        ("balance", "match", "other"),
    ]
    buy = lines[3]
    assert (buy["method"], buy["path"], buy["tr_id"]) == ("POST", fake_kis.ORDER_PATH, CODES["buy"])
    assert buy["order"] == {
        "symbol": "005930", "side": "buy", "type": "limit", "quantity": "3", "price": "71000",
        "order_id": "0005000001", "result": "filled",
    }  # fmt: skip
    assert buy["answer"] == {"kind": "ok", "status": 200, "code": "APBK0013", "applied": True}
    assert [line["seq"] for line in lines] == [1, 2, 3, 4, 5, 6] and all(line["at"].endswith("+09:00") for line in lines)
    ledger = server.folder / "kis-ledger.jsonl"
    text = ledger.read_text(encoding="utf-8")
    for secret in (KEY, SECRET, ACCOUNT, "PRACTICE-TOKEN", foreign, "87654321"):
        assert secret not in text
    assert ledger.stat().st_mode & 0o077 == 0


@pytest.mark.parametrize(
    ("fault", "kind", "applied"),
    [
        (_fault("답 없음", "no_answer", "buy", seconds=0.1), "no_answer", False),
        (_fault("도중에 끊김", "cut", "buy", apply=True), "cut", True),
        (_fault("받고 끊김", "accepted_then_cut", "buy"), "accepted_then_cut", True),
        (_fault("5xx", "http_error", "buy", status=503), "http_error", False),
        (_fault("깨진 JSON", "broken_json", "buy", apply=True), "broken_json", True),
        (_fault("한도", "rate_limit", "buy"), "rate_limit", False),
        (_fault("토큰", "token_rejected", "buy"), "token_rejected", False),
        (_fault("거절", "refuse", "buy", code="APBK0919", message="거절"), "refuse", False),
        (_fault("늦은 답", "late", "buy", seconds=0.2), "late", True),
    ],
    ids=lambda value: value["do"] if isinstance(value, dict) else None,
)
def test_order_faults(
    start: Callable[..., Running], tmp_path: Path, fault: dict[str, Any], kind: str, applied: bool
) -> None:
    """주문마다의 고장. 답이 어떻든 장부와 계좌는 그 주문이 들어갔는지를 바르게 말한다.

    @doc: knowledge/semantic/design/Connectors.md#57-연습용-가짜-증권사와-가짜-텔레그램
    """
    server = start(fake_kis.FakeKis, fault)
    _cash(_broker(server, tmp_path))
    before = time.monotonic()
    try:
        answer: Any = _order(server, "buy", "005930", 1)
    except (MarketDataError, ValueError) as error:
        answer = type(error).__name__
    took = time.monotonic() - before
    if kind in ("no_answer", "cut", "accepted_then_cut"):
        assert answer == "MarketDataError"
    elif kind in ("http_error", "broken_json"):
        assert answer == "JSONDecodeError"
    else:
        assert answer["rt_cd"] == ("0" if kind == "late" else "1")
    assert took >= fault.get("seconds", 0)
    (line,) = server.lines("buy")
    assert (line["answer"]["kind"], line["answer"]["applied"], line["faults"]) == (kind, applied, [fault["name"]])
    assert len(_today(_broker(server, tmp_path))) == applied
    assert server.finish() == 0
    assert json.loads((server.folder / "kis-ledger.jsonl").read_text().splitlines()[-1])["unused_faults"] == []


def test_our_connection_recovers_from_limit_and_token(start: Callable[..., Running], tmp_path: Path) -> None:
    """한도 초과와 토큰 거부는 우리 연결이 다시 보내 이어 간다.

    @doc: knowledge/semantic/design/Connectors.md#57-연습용-가짜-증권사와-가짜-텔레그램
    """
    faults = [_fault("한도", "rate_limit", "balance"), _fault("토큰", "token_rejected", "buyable")]
    server = start(fake_kis.FakeKis, *faults)
    assert _cash(_broker(server, tmp_path)) == (3_000_000, 3_000_000)
    assert [line["call"] for line in server.lines()] == ["token", "balance", "balance", "buyable", "token", "buyable"]


@pytest.mark.parametrize(
    ("fault", "kind"),
    [
        (_fault("둘째 쪽", "cut", "orders", {"page": 2}), FailureKind.TRANSIENT),
        (_fault("둘째 쪽 5xx", "http_error", "orders", {"page": 2}), FailureKind.TRANSIENT),
        (_fault("빠진 칸", "drop_field", "orders", field="rmn_qty"), FailureKind.MALFORMED),
        (_fault("빠진 합", "drop_field", "orders", {"page": 2}, field="tot_ord_qty"), FailureKind.MALFORMED),
        (_fault("깨짐", "broken_json", "orders"), FailureKind.MALFORMED),
    ],
    ids=lambda value: value["name"] if isinstance(value, dict) else None,
)
def test_broken_pages_are_unknown(
    start: Callable[..., Running], tmp_path: Path, fault: dict[str, Any], kind: FailureKind
) -> None:
    """쪽이 여럿인 답의 둘째 쪽이 끊기거나 칸이 빠지면 우리 연결은 모름으로 멈춘다. 다음에는 끝까지 읽는다.

    @doc: knowledge/semantic/design/Connectors.md#57-연습용-가짜-증권사와-가짜-텔레그램
    """
    server = start(fake_kis.FakeKis, fault, page_rows={"orders": 2, "balance": 1})
    broker = _broker(server, tmp_path)
    broker.get_balances()
    for symbol in ("005930", "009150", "005930", "009150", "005930"):
        _order(server, "buy", symbol, 1)
    with pytest.raises(KisBrokerError) as caught:
        _today(broker)
    assert caught.value.kind is kind
    assert len(_today(broker)) == 5 and [line["page"] for line in server.lines("orders")][-3:] == [1, 2, 3]
    assert {each.instrument.symbol: each.quantity for each in broker.get_positions()} == {"005930": 3, "009150": 2}


def test_too_many_fills_are_reported(start: Callable[..., Running], tmp_path: Path) -> None:
    """체결이 주문보다 많은 답을 내고, 우리 연결은 하루의 주문을 모름으로 본다.

    @doc: knowledge/semantic/design/Connectors.md#57-연습용-가짜-증권사와-가짜-텔레그램
    """
    server = start(fake_kis.FakeKis, _fault("넘침", "outcome", "buy", result="overfilled", quantity=2))
    broker = _broker(server, tmp_path)
    broker.get_balances()
    _order(server, "buy", "005930", 3)
    (fill,) = broker.get_fill_summaries(practice_http.now().date())
    assert fill.filled_quantity == 5
    with pytest.raises(KisBrokerError):
        _today(broker)


def test_the_account_changes_behind_the_engine(start: Callable[..., Running], tmp_path: Path) -> None:
    """앱에서 낸 주문(체결, 취소, 정정), 보유의 많고 적음, 현금, 열린 주문의 체결을 정한 때에 넣는다.

    @doc: knowledge/semantic/design/Connectors.md#57-연습용-가짜-증권사와-가짜-텔레그램
    """
    app = {"side": "buy", "symbol": "005930", "quantity": 2, "price": 70_000}
    server = start(
        fake_kis.FakeKis,
        _fault("처음부터", "account_change", "start", holding={"symbol": "009150", "delta": 1}),
        _fault("체결", "account_change", "orders", app_order={**app, "result": "filled"}),
        _fault("취소", "account_change", "orders", {"nth": 2}, app_order={**app, "result": "cancelled"}),
        _fault("정정", "account_change", "orders", {"nth": 3}, app_order={**app, "result": "modified"}),
        _fault("나중에 체결", "account_change", "orders", {"nth": 4}, fill_open=True),
        _fault("적음", "account_change", "balance", {"nth": 2}, holding={"symbol": "009150", "delta": -1}),
        _fault("입금", "account_change", "balance", {"nth": 4}, cash=1000),
    )
    broker = _broker(server, tmp_path)
    assert {each.instrument.symbol: each.quantity for each in broker.get_positions()} == {"009150": 1}
    status = OrderStatus
    assert [item.order.status for item in _today(broker)] == [status.FILLED]
    assert [item.order.status for item in _today(broker)] == [status.FILLED, status.CANCELLED, status.CANCELLED]
    orders = _today(broker)
    assert [item.order.status for item in orders[3:]] == [status.CANCELLED, status.PENDING]
    assert orders[4].original_order_id == orders[3].order.order_id
    assert _today(broker)[4].order.status is status.FILLED
    assert {each.instrument.symbol: each.quantity for each in broker.get_positions()} == {"005930": 4}
    assert _cash(broker) == (2_720_000, 2_720_000)
    assert _cash(broker) == (2_721_000, 2_721_000)
    assert server.finish() == 0


def test_the_judge_reads_the_requests(start: Callable[..., Running], tmp_path: Path) -> None:
    """판정하는 코드가 requests.jsonl을 그대로 읽고, 고장마다 그쪽이 기다리는 갈래의 이름이 적힌다.

    @doc: knowledge/semantic/design/Connectors.md#57-연습용-가짜-증권사와-가짜-텔레그램
    """
    server = start(
        fake_kis.FakeKis,
        _fault("거절", "refuse", "buy", code="X"),
        _fault("끊음", "accepted_then_cut", "buy", {"nth": 2}),
        _fault("거부 상태", "outcome", "buy", {"nth": 3}, result="rejected"),
        _fault("넘침", "outcome", "buy", {"nth": 4}, result="overfilled"),
        _fault("둘째 쪽", "cut", "orders", {"page": 2}),
        _fault("빠진 칸", "drop_field", "balance", {"nth": 2}, field="hldg_qty"),
        _fault("키 없앰", "account_change", "balance", {"nth": 3}, revoke_key=True),
        page_rows={"orders": 2},
    )
    broker = _broker(server, tmp_path)
    broker.get_balances()
    for number in range(5):
        if number == 1:
            with pytest.raises(MarketDataError):
                _order(server, "buy", "005930", 1)
        else:
            _order(server, "sell" if number == 4 else "buy", "005930", 1)
    for ask in (lambda: _today(broker), broker.get_positions, broker.get_positions):
        with pytest.raises(KisBrokerError):
            ask()
    requests = rehearsal._requests((server.folder / rehearsal.REQUESTS_FILE).read_bytes())
    assert [item.answer for item in requests][:12] == [
        "ok", "ok", "ok", "order_rejected", "order_cut", "order_dead", "fills_over", "ok", "ok", "page_cut", "missing_field",
        "token_refused",
    ]  # fmt: skip
    assert [item.side for item in requests if item.is_sending] == ["buy"] * 4 + ["sell"]
    assert all(item.is_ours for item in requests)
    with pytest.raises(KisBrokerError):
        _broker(server, tmp_path, account_number="87654321").get_balances()
    _send(server, "cancel", {})
    *_, foreign, last = rehearsal._requests((server.folder / rehearsal.REQUESTS_FILE).read_bytes())
    assert not foreign.is_ours and last.answer == "unexpected" and last.is_sending
    text = (server.folder / rehearsal.REQUESTS_FILE).read_text(encoding="utf-8")
    assert not any(secret in text for secret in (KEY, SECRET, ACCOUNT, "PRACTICE-TOKEN", "87654321"))


def test_faults_wait_for_their_turn(start: Callable[..., Running], tmp_path: Path) -> None:
    """몇째 요청인지, 주문이 지나간 뒤인지, 몇 시부터인지를 지키고, 내지 못한 고장을 끝에 적는다.

    @doc: knowledge/semantic/design/Connectors.md#57-연습용-가짜-증권사와-가짜-텔레그램
    """
    tomorrow = (practice_http.now() + timedelta(days=1)).date().isoformat()
    server = start(
        fake_kis.FakeKis,
        _fault("회차 뒤", "http_error", "orders", {"after": {"call": "order", "count": 2}, "times": 2}),
        _fault("셋째", "refuse", "buy", {"nth": 3}, code="X"),
        _fault("내일", "http_error", "any", {"date": tomorrow, "times": "always"}),
        _fault("저녁", "http_error", "balance", {"not_before": "00:00", "nth": 2}),
    )
    broker = _broker(server, tmp_path)
    broker.get_balances()
    results = []
    for number in range(1, 5):
        answer = _order(server, "buy", "005930", 1)["rt_cd"]
        try:
            results.append((number, answer, len(_today(broker))))
        except KisBrokerError as error:
            results.append((number, answer, str(error.kind)))
    assert results == [(1, "0", 1), (2, "0", "TRANSIENT"), (3, "1", "TRANSIENT"), (4, "0", 3)]
    with pytest.raises(KisBrokerError):
        broker.get_positions()
    server.finish()
    last = json.loads((server.folder / "kis-ledger.jsonl").read_text().splitlines()[-1])
    assert last["event"] == "stop" and last["unused_faults"] == ["내일"]


def test_not_before_waits_for_the_clock(
    start: Callable[..., Running], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`not_before`의 고장은 그 시각 앞의 요청에는 나지 않고 세지도 않으며, 그 시각부터 난다.

    @doc: knowledge/semantic/design/Connectors.md#57-연습용-가짜-증권사와-가짜-텔레그램
    """
    clock = [practice_http.now().replace(hour=15, minute=19, second=59)]
    for module in (practice_http, fake_kis):
        monkeypatch.setattr(module, "now", lambda: clock[0])
    app = {"side": "buy", "symbol": "005930", "quantity": 1, "price": 70_000, "result": "filled"}
    server = start(
        fake_kis.FakeKis,
        _fault("앱", "account_change", "orders", {"not_before": "15:20"}, app_order=app),
        _fault("저녁", "http_error", "orders", {"not_before": "18:00", "nth": 2}),
    )
    broker = _broker(server, tmp_path)
    assert [len(_today(broker)) for _ in range(3)] == [0, 0, 0]
    assert all(line["faults"] == [] for line in server.lines())
    clock[0] = clock[0].replace(minute=20, second=0)
    assert [len(_today(broker)) for _ in range(2)] == [1, 1]
    assert [line["faults"] for line in server.lines("orders")][-2:] == [["앱"], []]
    clock[0] = clock[0].replace(hour=18, minute=0)
    assert len(_today(broker)) == 1
    with pytest.raises(KisBrokerError):
        _today(broker)
    assert len(_today(broker)) == 1


def test_tokens_get_old(start: Callable[..., Running], tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """발급한 지 6시간 안에는 같은 토큰, 그 뒤에는 새 토큰이다. 옛 토큰은 제 만료 때까지 된다.

    @doc: knowledge/semantic/design/Connectors.md#57-연습용-가짜-증권사와-가짜-텔레그램
    """
    first = practice_http.now().replace(hour=8, minute=0, second=0, microsecond=0)
    clock = [first]
    for module in (practice_http, fake_kis):
        monkeypatch.setattr(module, "now", lambda: clock[0])
    server = start(fake_kis.FakeKis)
    url = f"https://{fake_kis.FakeKis.host}{fake_kis.TOKEN_PATH}"
    body = json.dumps({"grant_type": "client_credentials", "appkey": KEY, "appsecret": SECRET}).encode()
    seen = []
    for hours in (0, 5.99, 6, 11.99, 24):
        clock[0] = first + timedelta(hours=hours)
        answer = json.loads(server(HttpRequest(method="POST", url=url, body=body)).body)
        until = datetime.strptime(answer["access_token_token_expired"], "%Y-%m-%d %H:%M:%S").replace(tzinfo=practice_http.KST)
        assert timedelta(seconds=answer["expires_in"]) == until - clock[0]
        seen.append((answer["access_token"][-1], until - first))
    day = timedelta(days=1)
    assert seen == [("1", day), ("1", day), ("2", day * 1.25), ("2", day * 1.25), ("3", day * 2)]

    def ask(hours: float, number: int) -> str:
        clock[0] = first + timedelta(hours=hours)
        _send(server, "cancel", _CANCEL_NOTHING, token=f"PRACTICE-TOKEN-{number:06d}")
        return str(server.lines("cancel")[-1]["token"])

    assert [ask(23.99, 1), ask(24, 1), ask(24, 2), ask(29.99, 2), ask(30, 2), ask(30, 3)] == [
        "match", "old", "match", "match", "old", "match",
    ]  # fmt: skip
    assert ask(30, 4) == ask(30, 0) == "other"


def test_a_refused_token_that_comes_back_ends_in_auth(
    start: Callable[..., Running], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """거절된 토큰을 6시간 안에 또 주면 우리 연결은 AUTH로 끝나고, 조회 한 번에 발급은 한 번만 묻는다. 6시간이 지나면 이어진다.

    @doc: knowledge/semantic/design/Connectors.md#57-연습용-가짜-증권사와-가짜-텔레그램
    """
    clock = [practice_http.now().replace(hour=9, minute=0, second=0, microsecond=0)]
    for module in (practice_http, fake_kis):
        monkeypatch.setattr(module, "now", lambda: clock[0])
    server = start(fake_kis.FakeKis, _fault("또 같은 토큰", "token_stuck", "balance", {"nth": 2}))
    broker = _broker(server, tmp_path, clock=lambda: clock[0])
    _cash(broker)

    def calls_of_a_refused_look(asking: KisLiveBroker) -> list[str]:
        before = len(server.lines())
        with pytest.raises(KisBrokerError) as caught:
            asking.get_balances()
        assert caught.value.kind is FailureKind.AUTH
        return [line["call"] for line in server.lines()[before:]]

    assert calls_of_a_refused_look(broker) == ["balance", "token", "balance"]
    # 다음 조회도, 새로 뜬 프로세스도 발급을 한 번만 묻고 끝난다.
    assert calls_of_a_refused_look(broker) == ["token", "balance"]
    clock[0] += timedelta(hours=5, minutes=59)
    assert calls_of_a_refused_look(_broker(server, tmp_path, clock=lambda: clock[0])) == ["token", "balance"]
    assert len(server.lines("token")) == 4
    clock[0] += timedelta(minutes=1)
    assert _cash(broker) == (3_000_000, 3_000_000)
    assert len(server.lines("token")) == 5
    refused = [line["answer"]["code"] for line in server.lines("balance") if line["answer"]["kind"] != "ok"]
    assert refused == ["EGW00123"] * 4
    requests = rehearsal._requests((server.folder / rehearsal.REQUESTS_FILE).read_bytes())
    assert [item.answer for item in requests].count("token_refused") == 4 and all(item.is_ours for item in requests)


@pytest.mark.parametrize("minutes", [-10, -4, 0, 1])
def test_the_next_day_at_the_same_time_goes_on(
    start: Callable[..., Running], tmp_path: Path, monkeypatch: pytest.MonkeyPatch, minutes: int
) -> None:
    """시계를 다음 날 같은 때로 옮겨도 우리 연결이 이어서 조회하고, 토큰을 묻는 일은 하루에 한 번뿐이다.

    @doc: knowledge/semantic/design/Connectors.md#57-연습용-가짜-증권사와-가짜-텔레그램
    """
    clock = [practice_http.now().replace(hour=9, minute=0, second=0, microsecond=0)]
    for module in (practice_http, fake_kis):
        monkeypatch.setattr(module, "now", lambda: clock[0])
    server = start(fake_kis.FakeKis)
    _cash(_broker(server, tmp_path, clock=lambda: clock[0]))
    clock[0] += timedelta(days=1, minutes=minutes)
    for _ in range(3):
        # 10분 앞이면 옛 토큰이 아직 되고, 그 뒤 하루가 지나는 사이에 새로 받는다.
        for _ in range(2):
            assert _cash(_broker(server, tmp_path, clock=lambda: clock[0])) == (3_000_000, 3_000_000)
        clock[0] += timedelta(minutes=6)
    assert len(server.lines("token")) == 2
    assert all(line["answer"]["kind"] == "ok" for line in server.lines())


def test_another_account_and_a_removed_key(start: Callable[..., Running], tmp_path: Path) -> None:
    """다른 계좌의 잔고를 답할 수 있고, 앱키를 없애면 모든 요청을 거절한다.

    @doc: knowledge/semantic/design/Connectors.md#57-연습용-가짜-증권사와-가짜-텔레그램
    """
    server = start(
        fake_kis.FakeKis,
        _fault("남의 잔고", "other_account", "balance", {"nth": 2}),
        _fault("키 없앰", "account_change", "balance", {"nth": 3}, revoke_key=True),
        other_account={"account_number": OTHER, "cash": 5, "holdings": {"009150": {"quantity": 9, "average_price": 1}}},
    )
    broker = _broker(server, tmp_path)
    assert not broker.get_positions()
    (position,) = broker.get_positions()
    assert position.quantity == 9 and server.lines()[-1]["answer"]["kind"] == "other_account"
    for ask in (broker.get_positions, lambda: _broker(server, tmp_path / "new").get_balances()):
        with pytest.raises(KisBrokerError) as caught:
            ask()
        assert caught.value.kind is FailureKind.AUTH
    assert _order(server, "buy", "005930", 1)["rt_cd"] == "1"
    assert OTHER not in (server.folder / "kis-ledger.jsonl").read_text()


def test_holidays(start: Callable[..., Running], tmp_path: Path) -> None:
    """휴장일조회가 공식 문서의 모양으로 주말과 정한 휴장일을 답한다. 우리 코드는 아직 부르지 않는다.

    @doc: knowledge/semantic/design/Connectors.md#57-연습용-가짜-증권사와-가짜-텔레그램
    """
    server = start(fake_kis.FakeKis, holidays=["2026-12-25"])
    _broker(server, tmp_path).get_balances()
    query = urlencode({"BASS_DT": "20261224", "CTX_AREA_NK": "", "CTX_AREA_FK": ""})
    headers = {
        "content-type": "application/json", "authorization": "Bearer PRACTICE-TOKEN-000001", "appkey": KEY,
        "appsecret": SECRET, "tr_id": "CTCA0903R", "custtype": "P",
    }  # fmt: skip
    url = f"https://{fake_kis.FakeKis.host}{fake_kis.HOLIDAY_PATH}?{query}"
    rows = json.loads(server(HttpRequest(method="GET", url=url, headers=headers)).body)["output"]
    assert [(row["bass_dt"], row["wday_dvsn_cd"], row["opnd_yn"]) for row in rows[:5]] == [
        ("20261224", "05", "Y"), ("20261225", "06", "N"), ("20261226", "07", "N"), ("20261227", "01", "N"),
        ("20261228", "02", "Y"),
    ]  # fmt: skip
    assert set(rows[0]) == {"bass_dt", "wday_dvsn_cd", "bzdy_yn", "tr_day_yn", "opnd_yn", "sttl_day_yn"}


@pytest.mark.parametrize(
    ("method", "path", "tr_id", "host"),
    [
        ("GET", "/uapi/domestic-stock/v1/quotations/inquire-price", "FHKST01010100", None),
        ("POST", "/uapi/12345678901/PSsecretlookingkey000000000000000000000", None, None),
        ("DELETE", fake_kis.BALANCE_PATH, "TTTC8434R", None),
        ("OPTIONS", fake_kis.BALANCE_PATH, "TTTC8434R", None),
        ("GET", fake_kis.BALANCE_PATH, "TTTC8434R", None),
        ("POST", fake_kis.TOKEN_PATH, None, "elsewhere.example"),
    ],
)
def test_an_unexpected_request_stops_the_practice(
    start: Callable[..., Running], method: str, path: str, tr_id: str | None, host: str | None
) -> None:
    """표에 없는 요청은 장부에 적고 멈춘다. 같은 폴더로 다시 시작하지도 못한다.

    @doc: knowledge/semantic/design/Connectors.md#57-연습용-가짜-증권사와-가짜-텔레그램
    """
    server = start(fake_kis.FakeKis)
    body = json.dumps({"grant_type": "client_credentials", "appkey": KEY, "appsecret": SECRET}).encode()
    request = HttpRequest(
        method=method, url=f"https://{fake_kis.FakeKis.host}{path}", headers={"tr_id": tr_id} if tr_id else {}, body=body
    )
    if host:
        with pytest.raises(MarketDataError):
            server(HttpRequest(method=method, url=f"https://{host}{path}", body=body))
        return  # 인증서의 이름이 달라 요청을 보내기 앞에 끊긴다.
    assert server(request).status == 404
    assert server.finish() == practice_http.UNEXPECTED
    (line,) = server.lines()
    assert line["unexpected"] and line["answer"]["kind"] == "unexpected"
    assert "12345678901" not in json.dumps(line) and "PSsecret" not in json.dumps(line)
    with pytest.raises(practice_http.ConfigError, match="new folder"):
        start(fake_kis.FakeKis)


def test_the_server_stops_when_it_cannot_write_the_ledger(
    start: Callable[..., Running], tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """장부를 쓰지 못하면 답하지 않고 멈춘다. 적히지 않은 요청이 있는 채로 연습이 이어지지 않는다.

    @doc: knowledge/semantic/design/Connectors.md#57-연습용-가짜-증권사와-가짜-텔레그램
    """
    server = start(fake_kis.FakeKis)
    add = server.server.ledger.add
    handle_error = server.server.handle_error
    open_tls_at_error: list[bool] = []

    def full(line: dict[str, Any]) -> None:
        if line["event"] == "request":
            raise OSError(28, "No space left on device")
        add(line)

    def observe_error(connection: socket.socket, address: tuple[str, int]) -> None:
        open_tls_at_error.append(isinstance(connection, ssl.SSLSocket) and connection.fileno() >= 0)
        handle_error(connection, address)

    monkeypatch.setattr(server.server.ledger, "add", full)
    monkeypatch.setattr(server.server, "handle_error", observe_error)
    with pytest.raises(KisBrokerError):
        _broker(server, tmp_path).get_balances()
    assert open_tls_at_error == [True]
    assert server.finish() == practice_http.BROKEN
    assert capsys.readouterr().err.splitlines() == ["kis: internal error OSError"]


def test_a_restart_keeps_the_account_and_the_ledger(start: Callable[..., Running], tmp_path: Path) -> None:
    """같은 폴더로 다시 띄우면 계좌, 토큰, 고장의 차례, 장부가 이어진다. 설정이 다르면 시작하지 않는다.

    @doc: knowledge/semantic/design/Connectors.md#57-연습용-가짜-증권사와-가짜-텔레그램
    """
    fault = _fault("둘째", "refuse", "buy", {"nth": 2}, code="X")
    first = start(fake_kis.FakeKis, fault)
    broker = _broker(first, tmp_path)
    broker.get_balances()
    _order(first, "buy", "005930", 1)
    first.finish()
    second = start(fake_kis.FakeKis, fault)
    broker = _broker(second, tmp_path)
    assert _cash(broker)[0] == 2_930_000 and len(_today(broker)) == 1
    assert _order(second, "buy", "005930", 1)["msg_cd"] == "X"
    assert [line["seq"] for line in second.lines()] == list(range(1, 9))
    second.finish()
    with pytest.raises(practice_http.ConfigError, match="config changed"):
        start(fake_kis.FakeKis)


@pytest.mark.parametrize("change", ["old", "added"])
def test_state_of_another_version_does_not_start(start: Callable[..., Running], tmp_path: Path, change: str) -> None:
    """앞 판이 남긴 상태 파일이면 새 폴더를 쓰라고 말하고 시작하지 않는다. 장부와 상태 파일은 그대로다.

    @doc: knowledge/semantic/design/Connectors.md#57-연습용-가짜-증권사와-가짜-텔레그램
    """
    first = start(fake_kis.FakeKis)
    _cash(_broker(first, tmp_path))
    first.finish()
    path = first.folder / "kis-state.json"
    saved = json.loads(path.read_text(encoding="utf-8"))
    if change == "old":
        del saved["app"]["tokens"], saved["app"]["stuck"]
        saved["app"]["token_expires"] = None
    else:
        saved["app"]["later"] = 1
    path.write_text(json.dumps(saved), encoding="utf-8")
    before = {each.name: each.read_bytes() for each in first.folder.iterdir()}
    with pytest.raises(practice_http.ConfigError, match="another version.*use a new folder"):
        start(fake_kis.FakeKis)
    assert {each.name: each.read_bytes() for each in first.folder.iterdir()} == before


@pytest.mark.parametrize(
    "changes",
    [
        {"app_key": "PSrealkey"},
        {"account_number": "12345678"},
        {"cash": 1.5},
        {"casg": 1},
        {"prices": {"005930": 0}},
        {"holdings": {"005930": {"quantity": 1}}},
        {"faults": [_fault("a", "no_anser", "buy")]},
        {"faults": [_fault("a", "no_answer", "by")]},
        {"faults": [_fault("a", "no_answer", "buy", {"nht": 2})]},
        {"faults": [_fault("a", "no_answer", "buy"), _fault("a", "cut", "buy")]},
        {"faults": [_fault("a", "no_answer", "start")]},
        {"faults": [_fault("a", "outcome", "balance", result="open")]},
        {"faults": [_fault("a", "account_change", "buy", cash=1, revoke_key=True)]},
        {"faults": [_fault("a", "other_account", "balance")]},
        {"faults": [_fault("a", "refuse", "buy")]},
        {"faults": [_fault("a", "token_stuck", "start")]},
        {"faults": [_fault("a", "no_answer", "buy", {"not_before": "9:00"})]},
    ],
)
def test_wrong_config_does_not_start(tmp_path: Path, certificates: dict[str, Path], changes: dict[str, Any]) -> None:
    """잘못 적은 설정, 진짜일 수 있는 키와 계좌번호로는 시작하지 않고 값을 찍지 않는다.

    @doc: knowledge/semantic/design/Connectors.md#57-연습용-가짜-증권사와-가짜-텔레그램
    """
    config = {**KIS, **changes}
    with pytest.raises(practice_http.ConfigError) as caught:
        practice_http.PracticeServer(
            ("127.0.0.1", 0), fake_kis.FakeKis(config), config, tmp_path, certificates["certificate"], certificates["key"]
        )
    assert "PSrealkey" not in str(caught.value) and "12345678" not in str(caught.value)
    assert list(tmp_path.iterdir()) == []


def _bot(server: Running, tmp_path: Path, *, clock: Callable[[], datetime] | None = None) -> TelegramBot:
    return TelegramBot(
        token=BOT_TOKEN,
        chat_id=CHAT,
        state_path=tmp_path / "bot.json",
        http=server,
        clock=clock,
        sleep=lambda seconds: None,
        call_interval=timedelta(0),
    )


def _ask(bot: TelegramBot, request_id: str, *, expires_at: datetime | None = None) -> None:
    live = request_id.startswith("live-")
    buttons = {"buttons": ("실전 승인", "실전 거절")} if live else {}
    text = ("[실전매매] 실제 돈" if live else "[모의매매]") + " 주문할까요? (1.5%)"
    end = expires_at or practice_http.now() + timedelta(minutes=30)
    bot.send_confirmation(request_id, text, expires_at=end, **buttons)  # type: ignore[arg-type]


def test_telegram_user_answers_as_planned(start: Callable[..., Running], tmp_path: Path) -> None:
    """정한 요청의 버튼을 누르고 글을 쓴다. 버튼이 없으면 기다린다. 봇이 보낸 글은 장부에 남는다.

    @doc: knowledge/semantic/design/Connectors.md#57-연습용-가짜-증권사와-가짜-텔레그램
    """
    server = start(
        fake_telegram.FakeTelegram,
        _fault("실전 승인", "press", "getUpdates", choice="approve", request="live-"),
        _fault("모의 거절", "press", "getUpdates", choice="reject", request="trade-"),
        _fault("멈춤", "say", "getUpdates", {"nth": 3}, text="/halt"),
        _fault("남의 대화", "say", "getUpdates", {"nth": 3}, text="/halt", other_chat=True),
    )
    bot = _bot(server, tmp_path)
    assert bot.poll(timeout=0) == ()
    _ask(bot, LIVE_ID)
    (answer,) = bot.poll(timeout=0)
    assert isinstance(answer, ConfirmationAnswer)
    assert (answer.request_id, answer.decision) == (LIVE_ID, Decision.APPROVED)
    _ask(bot, "trade-2026-12-28")
    events = bot.poll(timeout=0)
    assert [getattr(event, "decision", None) for event in events] == [Decision.REJECTED, None]
    assert str(events[1].name) == "halt" and bot.poll(timeout=0) == ()  # type: ignore[union-attr]
    sent = server.lines("sendMessage")
    assert sent[0]["message"]["text"].startswith("[실전매매] 실제 돈 주문할까요? (1.5%)")
    assert [button["data"] for button in sent[0]["message"]["buttons"]] == [f"a:{LIVE_ID}", f"r:{LIVE_ID}"]
    polls = server.lines("getUpdates")
    assert "presses" not in polls[0]
    (press,) = polls[1]["presses"]
    assert press == {
        "fault": "실전 승인",
        "at": press["at"],
        "request_id": LIVE_ID,
        "choice": "approve",
        "update_id": answer.update_id,
        "chat": "match",
    }
    assert datetime.fromisoformat(press["at"]) <= datetime.fromisoformat(polls[1]["at"])
    assert polls[1]["updates"] == [answer.update_id]
    assert len(server.lines("answerCallbackQuery")) == len(server.lines("editMessageText")) == 2
    assert all(line["answer"]["kind"] == "ok" and line["token"] == "match" for line in server.lines())
    assert "PRACTICE" not in (server.folder / "telegram-ledger.jsonl").read_text()


def test_telegram_ledger_hides_secrets_in_the_text(start: Callable[..., Running], tmp_path: Path) -> None:
    """보낸 글에 봇의 토큰이나 하이픈이 있는 계좌번호가 있어도 장부에는 가려 적고, 날짜와 금액은 그대로 둔다.

    @doc: knowledge/semantic/design/Connectors.md#57-연습용-가짜-증권사와-가짜-텔레그램
    """
    server = start(fake_telegram.FakeTelegram)
    _bot(server, tmp_path).send_text(f"{BOT_TOKEN} 계좌 12345678-01, 2026-12-28 매수 1,234,567원")
    (line,) = server.lines("sendMessage")
    assert line["message"]["text"] == "*** 계좌 ***, 2026-12-28 매수 1,234,567원"


def test_telegram_long_poll_waits_for_the_user(start: Callable[..., Running], tmp_path: Path) -> None:
    """늦게 쓰는 글은 그때까지 긴 폴링이 기다렸다 받는다.

    @doc: knowledge/semantic/design/Connectors.md#57-연습용-가짜-증권사와-가짜-텔레그램
    """
    server = start(fake_telegram.FakeTelegram, _fault("늦게", "say", "getUpdates", {"nth": 2}, text="/status", after_seconds=1))
    bot = _bot(server, tmp_path)
    bot.poll(timeout=0)
    before = time.monotonic()
    (event,) = bot.poll(timeout=5)
    assert str(event.name) == "status" and 0.8 < time.monotonic() - before < 3  # type: ignore[union-attr]


@pytest.mark.parametrize("matching_button, at_deadline", [(True, False), (True, True), (False, False)])
def test_telegram_long_poll_rechecks_scheduled_presses(
    start: Callable[..., Running],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    matching_button: bool,
    at_deadline: bool,
) -> None:
    """열린 긴 폴링에서 승인 시각이 지나면 맞는 단추의 늦은 콜백만 장부에 남긴다.

    @doc: knowledge/semantic/design/Connectors.md#57-연습용-가짜-증권사와-가짜-텔레그램
    """
    expires_at = datetime(2026, 12, 28, 9, 0, tzinfo=practice_http.KST)
    current = expires_at - timedelta(seconds=1)
    late_at = expires_at + timedelta(seconds=1)

    def clock() -> datetime:
        return current

    monkeypatch.setattr(practice_http, "now", clock)
    monkeypatch.setattr(fake_telegram, "now", clock)
    pending = threading.Event()
    wait_seconds = fake_telegram.FakeTelegram.wait_seconds

    def mark_wait(app: fake_telegram.FakeTelegram, call: practice_http.Call) -> float:
        seconds = wait_seconds(app, call)
        if seconds:
            pending.set()
        return seconds

    monkeypatch.setattr(fake_telegram.FakeTelegram, "wait_seconds", mark_wait)
    if at_deadline:
        readings = iter((0.0, 1.0))

        def monotonic() -> float:
            nonlocal current
            if not pending.is_set():
                return 0.0
            tick = next(readings, 1.0)
            if tick:
                current = late_at
            return tick

        monkeypatch.setattr(practice_http, "time", SimpleNamespace(monotonic=monotonic))
    fault = _fault(
        "late-press",
        "press",
        "getUpdates",
        {"not_before": "09:00", "date": "2026-12-28", "times": "always"},
        choice="approve",
        request="live-trade-2026-12-28-",
    )
    server = start(fake_telegram.FakeTelegram, fault)
    bot = _bot(server, tmp_path, clock=clock)
    assert bot.poll(timeout=0) == ()
    request_id = LIVE_ID if matching_button else "live-trade-2026-12-27-1a2b3c4d"
    _ask(bot, request_id, expires_at=expires_at)
    with ThreadPoolExecutor(max_workers=1) as worker:
        poll = worker.submit(bot.poll, timeout=1)
        assert pending.wait(3)
        if not at_deadline:
            current = late_at
        events = poll.result(timeout=3)

    latest = server.lines("getUpdates")[-1]
    if not matching_button:
        assert events == ()
        assert latest["updates"] == [] and latest["faults"] == [] and "presses" not in latest
        return
    (event,) = events
    assert isinstance(event, ConfirmationAnswer)
    assert (event.request_id, event.decision, event.expired) == (LIVE_ID, Decision.REJECTED, True)
    assert latest["updates"] == [event.update_id]
    assert latest["faults"] == ["late-press"]
    assert latest["presses"] == [
        {
            "fault": "late-press",
            "at": late_at.isoformat(timespec="milliseconds"),
            "request_id": LIVE_ID,
            "choice": "approve",
            "update_id": event.update_id,
            "chat": "match",
        }
    ]
    assert bot.poll(timeout=0) == ()
    assert "presses" not in server.lines("getUpdates")[-1]


def test_telegram_broken_poll_has_no_delivered_press(start: Callable[..., Running], tmp_path: Path) -> None:
    """깨진 응답은 버튼 전달의 증거를 남기지 않으며 같은 콜백을 다음 응답으로 받는다.

    @doc: knowledge/semantic/design/Connectors.md#57-연습용-가짜-증권사와-가짜-텔레그램
    """
    server = start(
        fake_telegram.FakeTelegram,
        _fault("press", "press", "getUpdates", choice="approve", request="live-"),
        _fault("broken", "broken_json", "getUpdates", {"nth": 2}, apply=True),
    )
    bot = _bot(server, tmp_path)
    assert bot.poll(timeout=0) == ()
    _ask(bot, LIVE_ID)
    response = server(
        HttpRequest(
            method="POST",
            url=f"https://{fake_telegram.FakeTelegram.host}/bot{BOT_TOKEN}/getUpdates",
            headers={"content-type": "application/json"},
            body=b'{"offset":1,"timeout":0}',
        )
    )
    with pytest.raises(ValueError):
        json.loads(response.body)
    broken = server.lines("getUpdates")[-1]
    assert broken["answer"]["applied"] is True and "presses" not in broken
    (event,) = bot.poll(timeout=0)
    assert isinstance(event, ConfirmationAnswer)
    intact = server.lines("getUpdates")[-1]
    (press,) = intact["presses"]
    assert intact["faults"] == [] and intact["updates"] == [event.update_id]
    assert press["request_id"] == LIVE_ID and press["update_id"] == event.update_id


def test_telegram_faults(start: Callable[..., Running], tmp_path: Path) -> None:
    """텔레그램의 고장도 같은 이름으로 낸다. 받았는데 답이 끊긴 글은 장부에 들어간 것으로 남는다.

    @doc: knowledge/semantic/design/Connectors.md#57-연습용-가짜-증권사와-가짜-텔레그램
    """
    kinds = ["accepted_then_cut", "http_error", "broken_json", "token_rejected", "rate_limit"]
    faults = [_fault(kind, kind, "sendMessage", {"nth": nth}) for nth, kind in enumerate(kinds, start=1)]
    server = start(fake_telegram.FakeTelegram, *faults)
    bot = _bot(server, tmp_path)
    for expected in (TelegramMaybeSent, TelegramMaybeSent, TelegramMaybeSent, TelegramNotSent):
        with pytest.raises(expected):
            bot.send_text("안녕")
    bot.send_text("안녕")
    lines = server.lines("sendMessage")
    assert [line["answer"]["kind"] for line in lines] == [*kinds, "ok"]
    assert [line["answer"]["applied"] for line in lines] == [True, False, False, False, False, True]


def _spawn(script: str, config: dict[str, Any], folder: Path, certificates: dict[str, Path]) -> tuple[subprocess.Popen[str], int]:
    folder.mkdir()
    (folder / "config.json").write_text(json.dumps(config), encoding="utf-8")
    command = [sys.executable, str(HERE / script), "--config", str(folder / "config.json"), "--folder", str(folder)]
    command += ["--certificate", str(certificates["certificate"]), "--key", str(certificates["key"]), "--port", "0"]
    # 서버는 이 저장소의 코드도 바깥 패키지도 쓰지 않는다. -S면 설치한 패키지를 볼 수 없다.
    command.insert(1, "-S")
    process = subprocess.Popen(command, stdout=subprocess.PIPE, text=True, env={"PYTHONDONTWRITEBYTECODE": "1"})
    assert process.stdout is not None
    return process, json.loads(process.stdout.readline())["port"]


def test_our_unchanged_connections_run_up_to_the_refused_order(tmp_path: Path, certificates: dict[str, Path]) -> None:
    """따로 뜬 두 서버에 우리 연결을 고치지 않고 붙인다. 조회와 승인은 되고, 상수가 거짓이라 주문과 취소는 0건이다.

    @doc: knowledge/semantic/design/Connectors.md#57-연습용-가짜-증권사와-가짜-텔레그램
    """
    assert live_release.LIVE_ORDERS_RELEASED is False
    fault = _fault("승인", "press", "getUpdates", choice="approve", request="live-")
    kis, kis_port = _spawn("fake_kis.py", {**KIS, "holdings": {"005930": {"quantity": 2, "average_price": 60_000}}}, tmp_path / "kis", certificates)
    telegram, telegram_port = _spawn("fake_telegram.py", {**TELEGRAM, "faults": [fault]}, tmp_path / "telegram", certificates)
    try:
        engine = tmp_path / "engine"
        engine.mkdir()
        ports = {fake_kis.FakeKis.host: kis_port, f"{fake_telegram.FakeTelegram.host}:443": telegram_port}
        config = {"ports": ports, "app_key": KEY, "app_secret": SECRET, "account_number": ACCOUNT, "request_id": LIVE_ID, **TELEGRAM}
        (engine / "config.json").write_text(json.dumps(config), encoding="utf-8")
        environ = {
            "HOME": str(engine),
            "PYTHONPATH": str(ROOT / "src"),
            "PYTHONDONTWRITEBYTECODE": "1",
            "ROBOFRAMEWORK_SECRETS_KEY_FILE": str(engine / "none.key"),
            "ROBOFRAMEWORK_SECRETS_FILE": str(engine / "none.json"),
            "SSL_CERT_FILE": str(certificates["authority"]),
            "SSL_CERT_DIR": str(certificates["empty"]),
        }

        def drive() -> dict[str, Any]:
            command = [sys.executable, str(HERE / "drive_engine.py"), str(engine / "config.json")]
            done = subprocess.run(command, env=environ, capture_output=True, text=True, timeout=30)
            assert done.returncode == 0, done.stderr
            return json.loads(done.stdout)  # type: ignore[no-any-return]

        seen = drive()
        assert seen == {
            "cash": "3000000", "available": "3000000", "positions": {"005930": "2"}, "orders": [],
            "place": "LiveOrderRefusedError", "cancel": "LiveOrderRefusedError", "events": ["approved"],
        }  # fmt: skip
        # 연습용 발급 기관을 믿지 않으면 키를 보내기 앞에 끊긴다.
        environ["SSL_CERT_FILE"] = os.devnull
        for name in ("token.json", "bot.json"):
            (engine / name).unlink()
        seen = drive()
        assert "CERTIFICATE_VERIFY_FAILED" in seen["broker_error"] and "telegram_error" in seen
    finally:
        codes = []
        for process in (kis, telegram):
            process.send_signal(signal.SIGTERM)
            codes.append(process.wait(10))
            assert process.stdout is not None
            process.stdout.close()
    assert codes == [0, 0]
    lines = [json.loads(line) for line in (tmp_path / "kis" / "kis-ledger.jsonl").read_text().splitlines()]
    calls = [line["call"] for line in lines if line["event"] == "request"]
    assert calls == ["token", "balance", "buyable", "balance", "orders"]
    lines = [json.loads(line) for line in (tmp_path / "telegram" / "telegram-ledger.jsonl").read_text().splitlines()]
    (sent,) = [line for line in lines if line.get("call") == "sendMessage"]
    assert sent["message"]["text"].startswith("[실전매매] 실제 돈") and lines[-1]["unused_faults"] == []


def test_the_servers_use_only_the_standard_library_and_never_connect() -> None:
    """서버의 소스가 표준 라이브러리와 서로만 가져오고, 밖으로 연결하는 모듈을 쓰지 않는다.

    @doc: knowledge/semantic/design/Connectors.md#57-연습용-가짜-증권사와-가짜-텔레그램
    """
    connecting = {"socket", "urllib.request", "http.client", "subprocess", "asyncio", "ftplib", "smtplib"}
    for name in ("practice_http.py", "fake_kis.py", "fake_telegram.py"):
        for node in ast.walk(ast.parse((HERE / name).read_text(encoding="utf-8"))):
            names = [each.name for each in node.names] if isinstance(node, ast.Import) else []
            names += [str(node.module)] if isinstance(node, ast.ImportFrom) else []
            for module in names:
                assert module.split(".")[0] in sys.stdlib_module_names | {"practice_http"}, (name, module)
                assert module not in connecting, (name, module)


def test_the_tables_are_the_ones_the_engine_uses() -> None:
    """가짜 증권사가 받는 조회와 주문이 실전 연결의 표를 모두 담고, 더 받는 것은 휴장일조회뿐이다.

    @doc: knowledge/semantic/design/Connectors.md#57-연습용-가짜-증권사와-가짜-텔레그램
    """
    queries = {("GET", tr_id, path) for tr_id, path in fake_kis._QUERIES}
    assert queries - LIVE_ACCOUNT_QUERIES == {("GET", "CTCA0903R", fake_kis.HOLIDAY_PATH)}
    assert queries >= LIVE_ACCOUNT_QUERIES
    orders = {("POST", tr_id, path) for tr_id, path in fake_kis.FakeKis(KIS)._orders}
    assert orders == LIVE_ORDER_CALLS
    # 공식 문서의 번호: 매도 11, 매수 12, 취소 13.
    assert {side: tr_id[4:] for side, tr_id in CODES.items()} == {"sell": "0011U", "buy": "0012U", "cancel": "0013U"}


def test_no_private_key_is_kept_in_the_repository(certificates: dict[str, Path]) -> None:
    """이 폴더에 인증서와 개인 키가 없고, 만든 개인 키는 주인만 읽는다. 발급 기관의 키는 남지 않는다.

    @doc: knowledge/semantic/design/Connectors.md#57-연습용-가짜-증권사와-가짜-텔레그램
    """
    assert {path.suffix for path in HERE.rglob("*") if path.is_file()} <= {".py", ".pyc"}
    assert certificates["key"].stat().st_mode & 0o077 == 0
    made = [path for path in certificates["key"].parent.rglob("*") if path.is_file()]
    assert [path.name for path in made if b"PRIVATE KEY" in path.read_bytes()] == ["practice-server.key"]
    assert not list(certificates["empty"].iterdir())
