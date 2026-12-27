"""한국투자증권 실전 계좌의 조회 구현과 하루의 주문 읽기를 가짜 HTTP로 검증한다. 진짜 서버는 부르지 않는다.

@doc: knowledge/semantic/design/Connectors.md#7-테스트
"""

import contextlib
import copy
import http.client
import importlib.util
import inspect
import json
import logging
import socket
import traceback
from collections.abc import Callable
from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, urlsplit

import pytest

import roboframework.broker.kis_account as account_module
import roboframework.broker.kis_live as live_module
import roboframework.broker.kis_orders as orders_module
from roboframework.broker import (
    AccountMode,
    BrokerError,
    DayOrder,
    LiveTradingDisabledError,
    OrderRequest,
    OrderSide,
    OrderStatus,
    OrderType,
)
from roboframework.broker.kis import KisPaperBroker
from roboframework.broker.kis_account import KisBrokerError, UnsupportedOrderError
from roboframework.broker.kis_live import LIVE_ACCOUNT_QUERIES, KisLiveBroker
from roboframework.market import AssetClass, Instrument, Market
from roboframework.marketdata.http import HttpRequest, HttpResponse, urllib_http
from roboframework.marketdata.kis import MARKET_QUERIES, KisEnvironment, KisMarketDataSource, KisSession
from roboframework.marketdata.source import FailureKind, MarketDataError

FIXTURES = Path(__file__).parent / "fixtures"
KST = Market.KR.timezone
DAY = date(2026, 12, 24)
NOW = datetime(2026, 12, 24, 15, 0, tzinfo=KST)
LIVE = "https://openapi.koreainvestment.com:9443"
APP_KEY = "PSlivekeyEXAMPLE0000000000000000000000"
APP_SECRET = "livesecretEXAMPLE+/0000000000000000000000000000"
ACCOUNT = "61234567"
TOKEN = "LIVE-TOKEN-1"
SECRETS = (APP_KEY, APP_SECRET, ACCOUNT, TOKEN)
SEMCO = Instrument(market=Market.KR, symbol="009150", asset_class=AssetClass.STOCK)
BUY = OrderRequest(
    instrument=SEMCO, side=OrderSide.BUY, quantity=Decimal(1), order_type=OrderType.MARKET, client_order_id="x"
)


def _fixture(name: str) -> dict[str, Any]:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def _row(order_id: str, **changes: str) -> dict[str, str]:
    row = copy.deepcopy(_fixture("daily_orders.json")["output1"][0])
    row.update({"odno": order_id, **changes})
    return row


def _total(rows: tuple[object, ...]) -> str:
    texts = [row.get("ord_qty", "0") for row in rows if isinstance(row, dict)]
    return str(sum(int(text) for text in texts if text.isdigit()))


def _page(*rows: object, tr_cont: str = "", key: str = "", total: str | None = None) -> HttpResponse:
    payload = {"rt_cd": "0", "output1": list(rows), "output2": {"tot_ord_qty": _total(rows) if total is None else total}, "ctx_area_fk100": f"{ACCOUNT}^01", "ctx_area_nk100": key}
    return HttpResponse(status=200, body=json.dumps(payload).encode(), headers={"tr_cont": tr_cont} if tr_cont else {})


class Fake:
    """거래 ID의 뒤 여덟 글자마다 답을 차례로 주는 가짜 HTTP. 모의와 실전에 같은 답을 준다.

    @doc: knowledge/semantic/design/Connectors.md#7-테스트
    """

    def __init__(self) -> None:
        self.requests: list[HttpRequest] = []
        self.answers = {
            "TTC8434R": [self._ok("balance.json")],
            "TTC8908R": [self._ok("buyable.json")],
            "TTC0081R": [_page(*(dict(row, avg_prvs="150000") for row in _fixture("daily_orders.json")["output1"]))],
        }

    @staticmethod
    def _ok(name: str) -> HttpResponse:
        return HttpResponse(status=200, body=json.dumps(_fixture(name)).encode())

    def __call__(self, request: HttpRequest) -> HttpResponse:
        self.requests.append(request)
        if urlsplit(request.url).path == "/oauth2/tokenP":
            body = {"access_token": TOKEN, "access_token_token_expired": "2026-12-25 15:00:00", "expires_in": 86400}
            return HttpResponse(status=200, body=json.dumps(body).encode())
        queue = self.answers[request.headers["tr_id"][1:]]
        return queue.pop(0) if len(queue) > 1 else queue[0]

    def params(self) -> list[dict[str, str]]:
        return [
            dict(parse_qsl(urlsplit(r.url).query, keep_blank_values=True)) for r in self.requests if "tr_id" in r.headers
        ]


@pytest.fixture
def fake() -> Fake:
    """고정 응답을 주는 가짜 HTTP.

    @doc: knowledge/semantic/design/Connectors.md#7-테스트
    """
    return Fake()


def _options(tmp_path: Path, fake: Fake) -> dict[str, Any]:
    return {
        "app_key": APP_KEY,
        "app_secret": APP_SECRET,
        "account_number": ACCOUNT,
        "token_path": tmp_path / "live_token.json",
        "http": fake,
        "clock": lambda: NOW,
        "monotonic": lambda: 0.0,
        "sleep": lambda seconds: None,
    }


@pytest.fixture
def live(tmp_path: Path, fake: Fake) -> KisLiveBroker:
    """실전 사용을 켠 구현. HTTP는 가짜다.

    @doc: knowledge/semantic/design/Connectors.md#7-테스트
    """
    return KisLiveBroker(allow_live=True, **_options(tmp_path, fake))


@pytest.fixture(params=["live", "paper"])
def account(request: pytest.FixtureRequest, tmp_path: Path, fake: Fake) -> KisLiveBroker | KisPaperBroker:
    """하루의 주문을 읽는 두 구현.

    @doc: knowledge/semantic/design/Connectors.md#7-테스트
    """
    options = _options(tmp_path, fake)
    if request.param == "live":
        return KisLiveBroker(allow_live=True, **options)
    return KisPaperBroker(order_journal_path=tmp_path / "orders.json", **options)


QUERIES: list[Callable[[KisLiveBroker], object]] = [
    lambda b: b.get_balances(),
    lambda b: b.get_positions(),
    lambda b: b.get_open_orders(),
    lambda b: b.snapshot(),
    lambda b: b.get_fill_summaries(DAY),
    lambda b: b.get_day_orders(DAY),
]


@pytest.mark.parametrize("query", QUERIES)
def test_nothing_is_sent_unless_live_is_allowed(tmp_path: Path, fake: Fake, query: Callable[[KisLiveBroker], object]) -> None:
    """실전 사용을 켜지 않으면 조회도 토큰 발급도 하지 않는다. 기본은 꺼짐이고 mode는 LIVE다.

    @doc: knowledge/semantic/design/Connectors.md#562-조회와-주문의-표
    """
    broker = KisLiveBroker(**_options(tmp_path, fake))
    assert broker.mode is AccountMode.LIVE and not broker.allow_live
    with pytest.raises(LiveTradingDisabledError):
        query(broker)
    for inner in (broker._get_balances, lambda: broker._get_day_orders(DAY)):
        with pytest.raises(LiveTradingDisabledError):
            tuple(inner())
    assert fake.requests == [] and not list(tmp_path.iterdir())


@pytest.mark.parametrize("allowed", [False, True])
def test_orders_and_cancels_send_nothing(tmp_path: Path, fake: Fake, allowed: bool) -> None:
    """지금의 코드 그대로면 실전 사용을 켰어도 주문과 취소는 아무것도 보내지 않고 실패한다.

    @doc: knowledge/semantic/design/Connectors.md#566-주문의-자물쇠
    """
    broker = KisLiveBroker(allow_live=allowed, **_options(tmp_path, fake))
    error = UnsupportedOrderError if allowed else LiveTradingDisabledError
    with pytest.raises(error):
        broker.place_order(BUY)
    with pytest.raises(error):
        broker.cancel_order("0001569157")
    for call in (lambda: broker._place_order(BUY), lambda: broker._cancel_order("1")):
        with pytest.raises(UnsupportedOrderError):
            call()
    assert fake.requests == []


def test_every_live_request_is_a_listed_query(live: KisLiveBroker, fake: Fake) -> None:
    """모든 조회가 실전 주소의 허용 표에 있는 GET이고, 표와 정확히 같다. 거래소는 모두(ALL)를 묻는다.

    @doc: knowledge/semantic/design/Connectors.md#562-조회와-주문의-표
    """
    for query in QUERIES:
        query(live)
    sent = {(r.method, r.headers["tr_id"], urlsplit(r.url).path) for r in fake.requests if "tr_id" in r.headers}
    assert sent == LIVE_ACCOUNT_QUERIES
    assert all(r.url.startswith(LIVE + "/") for r in fake.requests)
    assert [r.method for r in fake.requests if "tr_id" not in r.headers] == ["POST"]
    assert {p["EXCG_ID_DVSN_CD"] for p in fake.params() if "EXCG_ID_DVSN_CD" in p} == {"ALL"}
    assert all(p["CANO"] == ACCOUNT for p in fake.params())


def test_the_live_account_connection_cannot_send_anything_else(live: KisLiveBroker, fake: Fake) -> None:
    """만든 뒤 표를 넓혀도 주문 경로, POST, 시세를 보내지 않는다. 보통 연결은 계좌 표를 받지 않는다.

    @doc: knowledge/semantic/design/Connectors.md#562-조회와-주문의-표
    """
    path = "/uapi/domestic-stock/v1/trading/order-cash"
    for asked in (("POST", "TTTC8434R", path), ("GET", "TTTC8434R", path), next(iter(MARKET_QUERIES))):
        live._session._allowed = LIVE_ACCOUNT_QUERIES | {asked}
        with pytest.raises(KisBrokerError) as caught:
            live._call(asked[1], asked[2], method=asked[0])
        assert caught.value.code == "not_allowed"
    assert fake.requests == []


def test_no_post_is_ever_allowed_on_a_live_connection(tmp_path: Path, fake: Fake, monkeypatch: pytest.MonkeyPatch) -> None:
    """실전의 표에 POST 줄을 넣어도 만들 수 없다.

    @doc: knowledge/semantic/design/Connectors.md#612-http와-호출-간격
    """
    row = ("POST", "TTTC8434R", "/uapi/domestic-stock/v1/trading/order-cash")
    monkeypatch.setattr(KisSession, "_live_queries", MARKET_QUERIES | {row})
    options = _options(tmp_path, fake)
    del options["account_number"]
    with pytest.raises(ValueError):
        KisSession(environment=KisEnvironment.LIVE, allowed={row}, **options)


def test_sources_hold_no_order_path() -> None:
    """함께 쓰는 두 모듈에는 거래 코드가 없고, 실전 모듈에는 조회 셋과 주문 셋뿐이다. 조회의 모듈에는 주문 경로가 없다.

    @doc: knowledge/semantic/design/Connectors.md#562-조회와-주문의-표
    """
    shared, own = inspect.getsource(account_module), inspect.getsource(live_module)
    assert "TTC" not in shared + inspect.getsource(orders_module)
    assert own.count("TTTC") == 6 and "VTTC" not in own
    assert "POST" not in shared and "order-cash" not in shared and "rvsecncl" not in shared


def test_balances_and_positions_are_read_like_paper(live: KisLiveBroker, tmp_path: Path) -> None:
    """같은 응답이면 모의와 실전이 같은 현금, 보유, 체결을 읽는다.

    @doc: knowledge/semantic/design/Connectors.md#559-모의와-실전이-함께-쓰는-조회
    """
    options = {**_options(tmp_path, Fake()), "token_path": tmp_path / "paper.json"}
    paper = KisPaperBroker(order_journal_path=tmp_path / "orders.json", **options)
    assert live.get_balances() == paper.get_balances()
    assert live.get_positions() == paper.get_positions() != ()
    filled = _page(_row("1", tot_ccld_qty="3", rmn_qty="0", avg_prvs="150000", tot_ccld_amt="450000"))
    for broker in (live, paper):
        broker._session._http.answers["TTC0081R"] = [filled]  # type: ignore[attr-defined]
    assert live.get_fill_summaries(DAY) == paper.get_fill_summaries(DAY) != ()


# 하루의 주문


def test_day_orders_hold_every_kind(account: KisLiveBroker | KisPaperBroker, fake: Fake) -> None:
    """체결, 일부 체결, 미체결, 취소, 거부, 취소 요청, 앱에서 낸 주문이 모두 나온다.

    @doc: knowledge/semantic/design/Connectors.md#5510-하루의-주문을-모두-읽기
    """
    orders = account.get_day_orders(DAY)
    assert [(o.order.order_id[-3:], o.order.status, o.original_order_id) for o in orders] == [
        ("157", OrderStatus.PENDING, None),
        ("158", OrderStatus.PARTIALLY_FILLED, None),
        ("159", OrderStatus.FILLED, None),
        ("160", OrderStatus.CANCELLED, None),
        ("161", OrderStatus.CANCELLED, "0001569160"),
        ("162", OrderStatus.REJECTED, None),
    ]
    assert orders[0].order.request.client_order_id == "kis:20261224:0001569157"
    (params,) = fake.params()
    assert (params["INQR_STRT_DT"], params["INQR_END_DT"]) == ("20261224", "20261224")
    assert (params["CCLD_DVSN"], params["INQR_DVSN"], params["SLL_BUY_DVSN_CD"]) == ("00", "01", "00")
    assert params["EXCG_ID_DVSN_CD"] == ("ALL" if account.mode is AccountMode.LIVE else "KRX")


def test_day_orders_read_every_page(account: KisLiveBroker | KisPaperBroker, fake: Fake) -> None:
    """여러 쪽이면 끝까지 읽는다. 0건은 빈 튜플이다.

    @doc: knowledge/semantic/design/Connectors.md#5510-하루의-주문을-모두-읽기
    """
    fake.answers["TTC0081R"] = [
        _page(_row("1"), tr_cont="F", key="k1", total="9"),
        _page(_row("2"), tr_cont="M", key="k2", total="9"),
        _page(_row("3"), tr_cont="E", key="k3", total="9"),
    ]
    assert [o.order.order_id for o in account.get_day_orders(DAY)] == ["1", "2", "3"]
    assert [p["CTX_AREA_NK100"] for p in fake.params()] == ["", "k1", "k2"]
    assert [r.headers.get("tr_cont") for r in fake.requests if "tr_id" in r.headers] == [None, "N", "N"]
    fake.answers["TTC0081R"] = [_page()]
    assert account.get_day_orders(DAY) == ()


FULL = [_row(str(number)) for number in range(1, 101)]
def _with(response: HttpResponse, status: int = 200, **changes: object) -> HttpResponse:
    payload = {**json.loads(response.body), **changes}
    return HttpResponse(status=status, body=json.dumps(payload).encode(), headers=response.headers)


UNKNOWN = {
    "빈 목록인데 34주": [_page(total="34")],
    "일부만 온 목록": [_page(_row("1"), total="34")],
    "뒤쪽까지 읽어도 모자란 합": [_page(_row("1"), tr_cont="M", key="k", total="9"), _page(_row("2"), tr_cont="D", total="9")],
    "앞쪽만 많다고 말함": [_page(_row("1"), tr_cont="M", key="k", total="9"), _page(_row("2"), tr_cont="D", total="3")],
    "취소 요청의 수량이 가린 빠진 주문": [
        _page(_row("1", rmn_qty="0", cncl_yn="Y"), _row("2", orgn_odno="1", rmn_qty="0"), total="5")
    ],
    "총수량이 없음": [_with(_page(), output2={})],
    "총수량의 칸이 없음": [_with(_page(), output2=None)],
    "총수량이 빈칸": [_page(total="")],
    "총수량이 수가 아님": [_page(total="many")],
    "총수량이 글이 아님": [_with(_page(), output2={"tot_ord_qty": 0})],
    "HTTP 500인데 성공이라 함": [_with(_page(), status=500)],
    "HTTP 201인데 성공이라 함": [_with(_page(_row("1")), status=201)],
    "tr_cont 없이 열쇠만 옴": [_page(_row("1"), key="k")],
    "지나치게 큰 수": [_page(_row("1", ord_qty="1E+999999999", rmn_qty="1E+999999999"), total="3")],
    "자릿수가 너무 많은 수": [_page(_row("1", ord_qty="9" * 5000), total="3")],
    "지나치게 큰 단가": [_page(_row("1", ord_unpr="1E+999999"))],
    "깊은 JSON": [HttpResponse(status=200, body=b"[" * 200_000 + b"]" * 200_000)],
    "취소확인수량이 줄어든 수량보다 많음": [_page(_row("1", cncl_cfrm_qty="1"))],
    "취소확인수량이 줄어든 수량보다 적음": [_page(_row("1", rmn_qty="0", cncl_cfrm_qty="1", cncl_yn="Y"))],
    "output1이 없음": [HttpResponse(status=200, body=b'{"rt_cd": "0", "msg1": "ok"}')],
    "output1이 빈 글": [HttpResponse(status=200, body=b'{"rt_cd": "0", "output1": ""}')],
    "output1이 객체": [HttpResponse(status=200, body=json.dumps({"rt_cd": "0", "output1": _row("1")}).encode())],
    "모르는 tr_cont": [_page(_row("1"), tr_cont="X")],
    "꽉 찬 쪽인데 끝이라는 말이 없음": [_page(*FULL)],
    "다음 쪽의 열쇠가 없음": [_page(_row("1"), tr_cont="M")],
    "같은 쪽을 되풀이": [_page(_row("1"), tr_cont="M", key="k"), _page(_row("2"), tr_cont="M", key="k")],
    "뒤쪽의 실패": [_page(_row("1"), tr_cont="M", key="k"), HttpResponse(status=500, body=b"")],
    "빈 줄": [_page({})],
    "같은 번호가 둘": [_page(_row("1"), _row("1"))],
    "다른 날": [_page(_row("1", ord_dt="20261223"))],
    "원주문이 목록에 없음": [_page(_row("2", orgn_odno="1"))],
    "모르는 매수매도": [_page(_row("1", sll_buy_dvsn_cd="03"))],
    "모르는 취소 여부": [_page(_row("1", cncl_yn="Q"))],
    "취소 여부가 없음": [_page({k: v for k, v in _row("1").items() if k != "cncl_yn"})],
    "빈 잔여 수량": [_page(_row("1", rmn_qty=""))],
    "빈 거부 수량": [_page(_row("1", rjct_qty=""))],
    "까닭 없이 준 수량": [_page(_row("1", rmn_qty="1"))],
    "주문보다 많은 합": [_page(_row("1", tot_ccld_qty="1"))],
    "음수": [_page(_row("1", rmn_qty="-3"))],
    "소수": [_page(_row("1", rmn_qty="2.5", cncl_cfrm_qty="0.5"))],
    "수량 0": [_page(_row("1", ord_qty="0", rmn_qty="0"))],
    "열렸는데 취소됨": [_page(_row("1", cncl_yn="Y"))],
    "일부 거부": [_page(_row("1", rmn_qty="0", rjct_qty="1", cncl_yn="Y"))],
    "틀린 시각": [_page(_row("1", ord_tmd="999999"))],
}


@pytest.mark.parametrize("name", UNKNOWN)
def test_day_orders_that_are_not_sure_are_an_error(
    account: KisLiveBroker | KisPaperBroker, fake: Fake, name: str
) -> None:
    """다 읽지 못했거나 모르는 꼴이면 0건이나 일부로 돌려주지 않고 실패한다.

    @doc: knowledge/semantic/design/Connectors.md#5510-하루의-주문을-모두-읽기
    """
    fake.answers["TTC0081R"] = list(UNKNOWN[name])
    with pytest.raises(BrokerError) as caught:
        account.get_day_orders(DAY)
    assert ACCOUNT not in str(caught.value)


def test_the_reported_total_may_leave_out_requests(account: KisLiveBroker | KisPaperBroker, fake: Fake) -> None:
    """총주문수량이 정정·취소 요청을 넣은 합이든 뺀 합이든 받고, 읽은 것이 더 많아도 받는다(추정, 5.6.5).

    @doc: knowledge/semantic/design/Connectors.md#5510-하루의-주문을-모두-읽기
    """
    rows = (_row("1", rmn_qty="0", cncl_cfrm_qty="3"), _row("2", orgn_odno="1", rmn_qty="0"))
    for total in ("6", "3", "0"):
        fake.answers["TTC0081R"] = [_page(*rows, total=total)]
        assert len(account.get_day_orders(DAY)) == 2


@pytest.mark.parametrize("answer", ["TTC8434R", "TTC8908R"])
def test_live_refuses_success_with_a_bad_status_or_shape(live: KisLiveBroker, fake: Fake, answer: str) -> None:
    """실전의 잔고와 매수가능도 HTTP 200이 아니거나 깊거나 지나치게 큰 답이면 BrokerError로 끝난다.

    @doc: knowledge/semantic/design/Connectors.md#559-모의와-실전이-함께-쓰는-조회
    """
    good = fake.answers[answer][0]
    huge = json.loads(good.body.replace(b'"135440.2517"', b'"1E+999999999"'))
    huge["output"] = {"nrcvb_buy_amt": "1E+999999999"}
    deep = HttpResponse(status=200, body=b'{"a":' * 200_000)
    for bad in (_with(good, status=500), deep, HttpResponse(status=200, body=json.dumps(huge).encode())):
        fake.answers[answer] = [bad]
        with pytest.raises(BrokerError):
            live.snapshot()


def test_day_orders_of_an_amended_order(live: KisLiveBroker, fake: Fake) -> None:
    """정정으로 줄어든 원주문은 뒤따른 줄로 까닭을 알고, 새 번호의 줄은 실전의 미체결에도 나온다.

    @doc: knowledge/semantic/design/Connectors.md#5510-하루의-주문을-모두-읽기
    """
    fake.answers["TTC0081R"] = [_page(_row("1", rmn_qty="0"), _row("2", orgn_odno="1", ord_unpr="149000"))]
    first, second = live.get_day_orders(DAY)
    assert first.order.status is OrderStatus.CANCELLED and second.original_order_id == "1"
    assert [order.order_id for order in live.get_open_orders()] == ["2"]


def test_live_queries_are_strict_about_the_last_page(live: KisLiveBroker, fake: Fake) -> None:
    """실전은 보유와 체결도 끝까지 읽었는지 모르면 실패한다.

    @doc: knowledge/semantic/design/Connectors.md#559-모의와-실전이-함께-쓰는-조회
    """
    held = _fixture("balance.json")["output1"][0]
    for bad in (_page(*[held] * 50), HttpResponse(status=200, body=b'{"rt_cd": "0"}')):
        fake.answers["TTC8434R"] = [bad]
        with pytest.raises(KisBrokerError):
            live.get_positions()
    fake.answers["TTC0081R"] = [HttpResponse(status=200, body=b'{"rt_cd": "0"}')]
    for query in (live.get_open_orders, lambda: live.get_fill_summaries(DAY)):
        with pytest.raises(KisBrokerError):
            query()


def test_paper_day_orders_use_the_journal(tmp_path: Path, fake: Fake) -> None:
    """모의가 보낸 주문은 주문 기록의 client_order_id로 나와 남이 낸 주문과 가를 수 있다.

    @doc: knowledge/semantic/design/Connectors.md#5510-하루의-주문을-모두-읽기
    """
    entry = {
        "date": "20261224", "order_id": "0001569157", "orgno": None, "client_order_id": "run-1", "symbol": "009150",
        "asset_class": str(AssetClass.STOCK), "side": "buy", "quantity": "3", "order_type": "limit", "limit_price": "150000",
    }
    (tmp_path / "orders.json").write_text(json.dumps({"orders": [entry]}))
    broker = KisPaperBroker(order_journal_path=tmp_path / "orders.json", **_options(tmp_path, fake))
    ids = [o.order.request.client_order_id for o in broker.get_day_orders(DAY)]
    assert ids[0] == "run-1" and all(i.startswith("kis:20261224:") for i in ids[1:])


@pytest.mark.parametrize("day", [DAY + timedelta(days=1), DAY - timedelta(days=91)])
def test_day_orders_refuse_days_out_of_range(live: KisLiveBroker, fake: Fake, day: date) -> None:
    """앞날과 90일보다 앞은 부르지 않는다.

    @doc: knowledge/semantic/design/Connectors.md#5510-하루의-주문을-모두-읽기
    """
    with pytest.raises(ValueError):
        live.get_day_orders(day)
    with pytest.raises(TypeError):
        live.get_day_orders(NOW)
    assert fake.requests == []


def test_day_order_checks_its_fields(live: KisLiveBroker) -> None:
    """DayOrder는 주문과 다른 주문을 가리키는 원주문 번호만 받는다.

    @doc: knowledge/semantic/design/Connectors.md#51-주문과-계좌-타입
    """
    order = live.get_day_orders(DAY)[0].order
    for original, error in (("", ValueError), (order.order_id, ValueError), (5, TypeError)):
        with pytest.raises(error):
            DayOrder(order=order, original_order_id=original)  # type: ignore[arg-type]
    with pytest.raises(TypeError):
        DayOrder(order="1")  # type: ignore[arg-type]


# 키와 토큰


def test_secrets_stay_out_of_text_and_logs(
    live: KisLiveBroker, fake: Fake, caplog: pytest.LogCaptureFixture, capsys: pytest.CaptureFixture[str]
) -> None:
    """계좌 번호, 키, 토큰이 repr, 로그, 예외와 그 자취에 없다.

    @doc: knowledge/semantic/design/Connectors.md#561-만들기
    """
    caplog.set_level(logging.DEBUG)
    texts = [repr(live), str(live), repr(live._session)]
    texts += [repr(query(live)) for query in QUERIES]
    texts += [repr(request) for request in fake.requests]
    assert ACCOUNT in fake.requests[-1].url
    leak = " ".join(SECRETS)
    fake.answers["TTC8434R"] = [
        HttpResponse(status=200, body=json.dumps({"rt_cd": "1", "msg_cd": "X", "msg1": leak}).encode())
    ]
    fake.answers["TTC0081R"] = [_page(_row(ACCOUNT, cncl_yn="Q")), _page(_row("1", pdno=leak, rmn_qty="1"))]
    for query in (live.get_positions, lambda: live.get_day_orders(DAY), lambda: live.get_day_orders(DAY)):
        with pytest.raises(BrokerError) as caught:
            query()
        texts.append("".join(traceback.format_exception(caught.value)))
    output = capsys.readouterr()
    for secret in SECRETS:
        assert all(secret not in text for text in [*texts, caplog.text, output.out, output.err])
    assert repr(live) == "KisLiveBroker(mode=LIVE)"


def test_from_env_reads_only_the_live_order_names(tmp_path: Path, fake: Fake) -> None:
    """from_env는 실전 주문용 이름 셋만 읽고, 없으면 이름만 담은 오류를 낸다. lookup은 꼭 넘겨야 한다.

    @doc: knowledge/semantic/design/Connectors.md#561-만들기
    """
    values = {
        "KIS_LIVE_ORDER_APP_KEY": APP_KEY,
        "KIS_LIVE_ORDER_APP_SECRET": APP_SECRET,
        "KIS_LIVE_ORDER_ACCOUNT_NO": f"{ACCOUNT}-01",
    }
    asked: list[str] = []

    def lookup(name: str) -> str | None:
        asked.append(name)
        return values.get(name)

    options = {k: v for k, v in _options(tmp_path, fake).items() if k not in ("app_key", "app_secret", "account_number")}
    broker = KisLiveBroker.from_env(lookup=lookup, allow_live=True, **options)
    assert set(asked) == set(values) and fake.requests == []
    broker.get_balances()
    assert fake.params()[0]["CANO"] == ACCOUNT
    with pytest.raises(BrokerError, match="KIS_LIVE_ORDER_ACCOUNT_NO is not set"):
        KisLiveBroker.from_env(lookup={}.get, **options)
    with pytest.raises(ValueError) as caught:
        KisLiveBroker.from_env(lookup={**values, "KIS_LIVE_ORDER_ACCOUNT_NO": "6123-4567"}.get, **options)
    assert "6123-4567" not in str(caught.value)
    with pytest.raises(TypeError):
        KisLiveBroker.from_env(**options)  # type: ignore[call-arg]


@pytest.mark.parametrize("other", ["시세", "모의"])
def test_the_token_file_of_another_connection_is_refused(tmp_path: Path, other: str) -> None:
    """시세나 모의의 토큰 파일을 주면 키가 같아도 쓰지도 덮지도 않고, HTTP를 부르기 전에 실패한다.

    @doc: knowledge/semantic/design/Connectors.md#563-토큰
    """
    options = _options(tmp_path, Fake())
    path = options["token_path"]
    if other == "모의":
        KisPaperBroker(order_journal_path=tmp_path / "orders.json", **options).get_balances()
    else:
        market = {k: v for k, v in options.items() if k != "account_number"}
        with pytest.raises(MarketDataError):
            # 토큰을 받은 뒤 가짜에 답이 없어 실패한다. 토큰 파일만 쓴다.
            KisMarketDataSource(**market).get_security_group(SEMCO)
    before = path.read_bytes()
    fake = Fake()
    broker = KisLiveBroker(allow_live=True, **{**options, "http": fake})
    with pytest.raises(KisBrokerError) as caught:
        broker.get_balances()
    assert caught.value.kind is FailureKind.STORAGE
    assert fake.requests == [] and path.read_bytes() == before


def _rejected() -> HttpResponse:
    return HttpResponse(status=200, body=b'{"rt_cd": "1", "msg_cd": "EGW00123", "msg1": "expired"}')


@pytest.mark.parametrize("content", ["시세의 토큰", "", "not json", '{"orders": []}', "[" * 100_000])
def test_a_rejected_live_token_never_touches_a_file_that_is_not_ours(tmp_path: Path, fake: Fake, content: str) -> None:
    """도는 사이에 파일이 남의 것이나 모르는 것으로 바뀌었으면, 토큰이 거부돼도 지우거나 덮지 않는다.

    @doc: knowledge/semantic/design/Connectors.md#563-토큰
    """
    path = tmp_path / "live_token.json"
    broker = KisLiveBroker(allow_live=True, **_options(tmp_path, fake))
    broker.get_balances()
    if content == "시세의 토큰":
        content = json.dumps({"access_token": "M", "expires_at": "2026-12-25T15:00:00+09:00", "key_fingerprint": "f"})
    path.write_text(content)
    fake.answers["TTC8434R"] = [_rejected()]
    issued = sum("tr_id" not in r.headers for r in fake.requests)
    with pytest.raises(KisBrokerError) as caught:
        broker.get_balances()
    assert caught.value.kind is FailureKind.STORAGE and path.read_text() == content
    assert sum("tr_id" not in r.headers for r in fake.requests) == issued


def test_a_rejected_live_token_is_renewed_in_its_own_file(tmp_path: Path, fake: Fake) -> None:
    """자기 파일이면 거부된 토큰을 한 번 새로 받아 덮는다.

    @doc: knowledge/semantic/design/Connectors.md#563-토큰
    """
    KisLiveBroker(allow_live=True, **_options(tmp_path, fake)).get_balances()
    fake.answers["TTC8434R"].insert(0, _rejected())
    KisLiveBroker(allow_live=True, **_options(tmp_path, fake)).get_balances()
    assert sum("tr_id" not in r.headers for r in fake.requests) == 2
    assert json.loads((tmp_path / "live_token.json").read_text())["owner"] == "live-account"


@pytest.mark.parametrize("other", ["시세", "모의"])
@pytest.mark.parametrize("swapped", [False, True])
def test_other_connections_leave_the_live_token_file_alone(tmp_path: Path, other: str, swapped: bool) -> None:
    """시세와 모의에 실전의 토큰 파일을 주면 쓰지도 덮지도 지우지도 않는다. 도는 사이에 바뀌어도 같다.

    @doc: knowledge/semantic/design/Connectors.md#563-토큰
    """
    path = tmp_path / "live_token.json"
    KisLiveBroker(allow_live=True, **_options(tmp_path, Fake())).get_balances()
    owned = path.read_bytes()
    fake = Fake()
    fake.answers["TPF1002R"] = [_page()]
    options = _options(tmp_path, fake)
    if other == "모의":
        call = KisPaperBroker(order_journal_path=tmp_path / "orders.json", **options).get_balances
    else:
        del options["account_number"]
        source = KisMarketDataSource(**options)
        call = lambda: source.get_security_group(SEMCO)  # noqa: E731
    if swapped:
        path.unlink()
        with contextlib.suppress(MarketDataError):
            call()
        path.write_bytes(owned)
        fake.answers = {name: [_rejected()] for name in fake.answers}
    before = len(fake.requests)
    with pytest.raises((KisBrokerError, MarketDataError)) as caught:
        call()
    assert caught.value.kind is FailureKind.STORAGE and path.read_bytes() == owned
    assert len(fake.requests) - before == (1 if swapped else 0)


def test_the_live_token_is_reused_and_private(tmp_path: Path, fake: Fake) -> None:
    """실전 토큰은 자기 파일(권한 0600)에 두고 다시 쓴다.

    @doc: knowledge/semantic/design/Connectors.md#563-토큰
    """
    for _ in range(2):
        KisLiveBroker(allow_live=True, **_options(tmp_path, fake)).get_balances()
    assert sum("tr_id" not in r.headers for r in fake.requests) == 1
    assert (tmp_path / "live_token.json").stat().st_mode & 0o777 == 0o600


# 진짜 서버를 막기


def _guard():  # type: ignore[no-untyped-def]
    spec = importlib.util.spec_from_file_location("kis_guard_test", Path(__file__).with_name("kis_guard.py"))
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize("url", [LIVE, "https://openapivts.koreainvestment.com:29443", "http://ops.koreainvestment.com:21000"])
@pytest.mark.parametrize("proxied", [False, True])
def test_a_test_cannot_reach_the_real_server(monkeypatch: pytest.MonkeyPatch, url: str, proxied: bool) -> None:
    """가짜 HTTP를 넣지 않은 시험은 증권사 주소의 이름도 찾지 못하고 그 자리에서 실패한다. 프록시를 거쳐도 같다.

    @doc: knowledge/semantic/design/Connectors.md#564-진짜-서버를-부르지-않는-시험
    """
    guard = _guard()
    with pytest.raises(pytest.fail.Exception, match="real broker"), guard.no_real_kis() as tried:
        with pytest.raises(guard.RealBrokerCallError):
            if proxied:
                connection = http.client.HTTPConnection("127.0.0.1", 9)
                connection.set_tunnel(urlsplit(url).hostname)
                connection.connect()
            else:
                urllib_http(HttpRequest(method="GET", url=url + "/x"))
        assert len(tried) == 1


@pytest.mark.parametrize(
    "reach",
    [
        lambda host: socket.socket().connect((host, 443)),
        lambda host: socket.socket().connect_ex((host, 443)),
        lambda host: socket.create_connection((host, 443), timeout=1),
        lambda host: socket.gethostbyname(host),
        lambda host: socket.gethostbyname_ex(host),
    ],
)
def test_the_guard_covers_plain_sockets(reach: Callable[[str], object]) -> None:
    """HTTP를 거치지 않고 소켓에 이름을 바로 주어도 막고, 다른 주소는 그대로 된다.

    @doc: knowledge/semantic/design/Connectors.md#564-진짜-서버를-부르지-않는-시험
    """
    guard = _guard()
    with pytest.raises(pytest.fail.Exception), guard.no_real_kis():
        with pytest.raises(guard.RealBrokerCallError):
            reach("openapi.KoreaInvestment.com.")
    with guard.no_real_kis(), socket.create_server(("127.0.0.1", 0)) as server:
        socket.create_connection(server.getsockname(), timeout=1).close()


def test_the_guard_covers_a_broker_made_without_a_fake(tmp_path: Path) -> None:
    """가짜 HTTP를 빠뜨린 실전 구현도 진짜 서버에 닿지 못한다.

    @doc: knowledge/semantic/design/Connectors.md#564-진짜-서버를-부르지-않는-시험
    """
    guard = _guard()
    options = {**_options(tmp_path, Fake()), "http": None}
    with pytest.raises(pytest.fail.Exception), guard.no_real_kis():
        with pytest.raises(guard.RealBrokerCallError):
            KisLiveBroker(allow_live=True, **options).get_balances()
