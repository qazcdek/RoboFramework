"""한국투자증권 모의투자 계좌 구현 roboframework.broker.kis를 가짜 HTTP와 고정 응답으로 검증한다.

@doc: knowledge/semantic/design/Connectors.md#7-테스트
"""

import inspect
import json
import logging
import stat
from collections.abc import Callable
from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, urlsplit

import pytest

import roboframework.broker.kis as kis_module
import roboframework.broker.kis_orders as orders_module
from roboframework.broker import (
    AccountMode,
    BrokerError,
    OrderFillSummary,
    OrderRequest,
    OrderSide,
    OrderStatus,
    OrderType,
)
from roboframework.broker.kis import (
    DuplicateOrderError,
    KisBrokerError,
    KisPaperBroker,
    UnsupportedOrderError,
    main,
)
from roboframework.broker.kis_live import KisLiveBroker
from roboframework.market import AssetClass, Instrument, Market, OptionRight
from roboframework.marketdata.http import STOPPED_CODE, HttpRequest, HttpResponse
from roboframework.marketdata.source import FailureKind, MarketDataError

FIXTURES = Path(__file__).parent / "fixtures"
KST = Market.KR.timezone
NOW = datetime(2026, 12, 24, 15, 0, tzinfo=KST)
PAPER = "https://openapivts.koreainvestment.com:29443"
APP_KEY = "PSpaperkeyEXAMPLE000000000000000000000"
APP_SECRET = "papersecretEXAMPLE+/000000000000000000000000000"
ACCOUNT = "50012345"
TOKEN = "PAPER-TOKEN-1"
SECRETS = (APP_KEY, APP_SECRET, ACCOUNT, TOKEN)
SEMCO = Instrument(market=Market.KR, symbol="009150", asset_class=AssetClass.STOCK)
RATE_LIMITED = {"rt_cd": "1", "msg_cd": "EGW00201", "msg1": "초당 거래건수를 초과하였습니다."}


def _fixture(name: str) -> dict[str, Any]:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def _json(payload: object, status: int = 200, tr_cont: str = "") -> HttpResponse:
    headers = {"tr_cont": tr_cont} if tr_cont else {}
    return HttpResponse(status=status, body=json.dumps(payload).encode(), headers=headers)


def _token(token: str = TOKEN) -> HttpResponse:
    return _json(
        {
            "access_token": token,
            "access_token_token_expired": "2026-12-25 15:00:00",
            "token_type": "Bearer",
            "expires_in": 86400,
        }
    )


class FakeKis:
    """계좌 API를 흉내 내는 가짜 HTTP. 거래 ID마다 응답을 차례로 준다. live면 실전의 거래 ID를 모의의 이름으로 바꿔 본다.

    @doc: knowledge/semantic/design/Connectors.md#7-테스트
    """

    def __init__(self) -> None:
        self.live = False
        self.requests: list[HttpRequest] = []
        self.tokens: list[HttpResponse] = [_token()]
        self.responses: dict[str, list[HttpResponse | Exception]] = {
            "VTTC8434R": [_json(_fixture("balance.json"))],
            "VTTC8908R": [_json(_fixture("buyable.json"))],
            "VTTC0081R": [_json(_fixture("daily_orders.json"))],
            "VTTC0011U": [_json(_fixture("order_cash.json"))],
            "VTTC0012U": [_json(_fixture("order_cash.json"))],
            "VTTC0013U": [_json(_fixture("order_cancel.json"))],
        }

    def __call__(self, request: HttpRequest) -> HttpResponse:
        self.requests.append(request)
        if urlsplit(request.url).path == "/oauth2/tokenP":
            return self.tokens.pop(0) if len(self.tokens) > 1 else self.tokens[0]
        tr_id = self._paper_name(request.headers["tr_id"])
        queue = self.responses[tr_id]
        response = queue.pop(0) if len(queue) > 1 else queue[0]
        if isinstance(response, Exception):
            raise response
        if self.live and tr_id == "VTTC0081R":
            payload = json.loads(response.body)
            for row in payload.get("output1", []):
                row["excg_id_dvsn_cd"] = "KRX"
            return _json(payload)
        return response

    def _paper_name(self, tr_id: str) -> str:
        assert tr_id[0] == ("T" if self.live else "V")
        return "V" + tr_id[1:]

    def calls(self, tr_id: str) -> list[HttpRequest]:
        return [r for r in self.requests if "tr_id" in r.headers and self._paper_name(r.headers["tr_id"]) == tr_id]

    def params(self, tr_id: str) -> list[dict[str, str]]:
        return [
            dict(parse_qsl(urlsplit(r.url).query, keep_blank_values=True))
            for r in self.calls(tr_id)
        ]

    def bodies(self, tr_id: str) -> list[dict[str, str]]:
        return [json.loads(r.body or b"") for r in self.calls(tr_id)]


@pytest.fixture
def fake() -> FakeKis:
    """고정 응답을 주는 가짜 HTTP.

    @doc: knowledge/semantic/design/Connectors.md#7-테스트
    """
    return FakeKis()


@pytest.fixture
def sleeps() -> list[float]:
    """가짜 sleep이 받은 기다린 시간.

    @doc: knowledge/semantic/design/Connectors.md#7-테스트
    """
    return []


@pytest.fixture
def make_broker(
    tmp_path: Path, fake: FakeKis, sleeps: list[float]
) -> Callable[..., KisPaperBroker]:
    """가짜 HTTP·시계·기다리기로 모의 계좌 구현을 만드는 함수.

    @doc: knowledge/semantic/design/Connectors.md#7-테스트
    """
    def make(**overrides: object) -> KisPaperBroker:
        arguments: dict[str, object] = {
            "app_key": APP_KEY,
            "app_secret": APP_SECRET,
            "account_number": ACCOUNT,
            "token_path": tmp_path / "kis" / "paper_token.json",
            "order_journal_path": tmp_path / "kis" / "paper_orders.json",
            "http": fake,
            "clock": lambda: NOW,
            "monotonic": lambda: 0.0,
            "sleep": sleeps.append,
        }
        arguments.update(overrides)
        return KisPaperBroker(**arguments)  # type: ignore[arg-type]

    return make


@pytest.fixture(params=["paper", "live"])
def make_order_broker(
    request: pytest.FixtureRequest,
    make_broker: Callable[..., KisPaperBroker],
    fake: FakeKis,
    monkeypatch: pytest.MonkeyPatch,
) -> Callable[..., KisPaperBroker | KisLiveBroker]:
    """주문하는 두 구현. 실전은 가짜 HTTP에서만 상수를 풀고, 시험이 끝나면 monkeypatch가 되돌린다.

    @doc: knowledge/semantic/design/Connectors.md#5511-모의와-실전이-함께-쓰는-주문
    """
    if request.param == "paper":
        return make_broker
    fake.live = True
    monkeypatch.setattr("roboframework.trading.live_release.LIVE_ORDERS_RELEASED", True)
    paper = make_broker()

    def make(**overrides: object) -> KisLiveBroker:
        arguments: dict[str, object] = {
            "app_key": APP_KEY,
            "app_secret": APP_SECRET,
            "account_number": ACCOUNT,
            "token_path": paper._session._token_path,
            "order_journal_path": paper._journal_path,
            "http": fake,
            "clock": lambda: NOW,
            "monotonic": lambda: 0.0,
            "sleep": paper._session._sleep,
            "order_permit": lambda: "run",
        }
        return KisLiveBroker(allow_live=True, **arguments | overrides)

    return make


def _limit_buy(client_order_id: str = "run-1-buy-009150") -> OrderRequest:
    return OrderRequest(
        instrument=SEMCO,
        side=OrderSide.BUY,
        quantity=Decimal(3),
        order_type=OrderType.LIMIT,
        limit_price=Decimal(150000),
        client_order_id=client_order_id,
    )


def _orders_with(**changes: dict[str, str]) -> HttpResponse:
    payload = _fixture("daily_orders.json")
    for row in payload["output1"]:
        row.update(changes.get(row["odno"], {}))
    return _json(payload)


@pytest.mark.parametrize(
    ("overrides", "error"),
    [
        ({"account_number": 50012345}, TypeError),
        ({"account_number": "5001234"}, ValueError),
        ({"account_number": "50012345-01"}, ValueError),
        ({"product_code": 1}, TypeError),
        ({"product_code": "1"}, ValueError),
        ({"order_journal_path": 5}, TypeError),
        ({"app_key": ""}, ValueError),
        ({"instrument_for": "stock"}, TypeError),
        ({"max_rate_limit_retries": -1}, ValueError),
    ],
)
def test_constructor_checks_arguments(
    make_broker: Callable[..., KisPaperBroker], overrides: dict[str, object], error: type
) -> None:
    """만들기의 인자 검사. 계좌 번호와 키 값은 메시지에 넣지 않는다.

    @doc: knowledge/semantic/design/Connectors.md#551-만들기
    """
    with pytest.raises(error) as raised:
        make_broker(**overrides)
    for secret in (*SECRETS, "5001234"):
        assert secret not in str(raised.value)


def test_mode_is_paper_and_repr_hides_secrets(
    make_broker: Callable[..., KisPaperBroker],
) -> None:
    """계좌 종류는 늘 모의이고 repr에는 키와 계좌 번호가 없다.

    @doc: knowledge/semantic/design/Connectors.md#551-만들기
    """
    broker = make_broker()
    assert broker.mode is AccountMode.PAPER
    assert repr(broker) == "KisPaperBroker(mode=PAPER)"
    for secret in SECRETS:
        assert secret not in repr(broker)


@pytest.mark.parametrize(
    ("setting", "account", "product"),
    [("50012345", "50012345", "01"), ("50012345-22", "50012345", "22"), ("5001234522", "50012345", "22")],
)
def test_from_env_reads_named_keys(
    tmp_path: Path, fake: FakeKis, setting: str, account: str, product: str
) -> None:
    """from_env는 정한 이름으로 키를 읽고 계좌 번호의 세 모양을 받는다.

    @doc: knowledge/semantic/design/Connectors.md#551-만들기
    """
    values = {
        "KIS_PAPER_APP_KEY": APP_KEY,
        "KIS_PAPER_APP_SECRET": APP_SECRET,
        "KIS_PAPER_ACCOUNT_NO": setting,
    }
    broker = KisPaperBroker.from_env(
        token_path=tmp_path / "token.json",
        order_journal_path=tmp_path / "orders.json",
        lookup=values.get,
        http=fake,
        clock=lambda: NOW,
        monotonic=lambda: 0.0,
        sleep=lambda seconds: None,
    )
    broker.get_balances()
    query = fake.params("VTTC8434R")[0]
    assert (query["CANO"], query["ACNT_PRDT_CD"]) == (account, product)
    assert fake.calls("VTTC8434R")[0].headers["appkey"] == APP_KEY


def test_from_env_failures_name_the_key_without_values(tmp_path: Path) -> None:
    """키가 없거나 읽기가 실패하면 이름만 담은 BrokerError다.

    @doc: knowledge/semantic/design/Connectors.md#551-만들기
    """
    paths = {"token_path": tmp_path / "t.json", "order_journal_path": tmp_path / "o.json"}
    with pytest.raises(BrokerError, match="KIS_PAPER_ACCOUNT_NO is not set"):
        KisPaperBroker.from_env(lookup={"KIS_PAPER_APP_KEY": APP_KEY}.get, **paths)

    def leaky(name: str) -> str:
        raise RuntimeError(f"bad value {APP_SECRET}")

    with pytest.raises(BrokerError) as raised:
        KisPaperBroker.from_env(lookup=leaky, **paths)
    assert "KIS_PAPER_ACCOUNT_NO" in str(raised.value)
    assert APP_SECRET not in str(raised.value)
    assert raised.value.__cause__ is None and raised.value.__suppress_context__
    with pytest.raises(ValueError) as bad_account:
        KisPaperBroker.from_env(
            lookup={"KIS_PAPER_ACCOUNT_NO": "5001-2345"}.get, **paths
        )
    assert "5001-2345" not in str(bad_account.value)


def test_source_has_no_live_trading_path() -> None:
    """모듈 소스에 실전 거래 코드, 실전 주소, 실전 환경이 없다.

    @doc: knowledge/semantic/design/Connectors.md#552-모의만-부르기
    """
    source = inspect.getsource(kis_module) + inspect.getsource(orders_module)
    assert "TTTC" not in source
    assert "openapi.koreainvestment.com" not in source
    assert "KisEnvironment.LIVE" not in source


def test_every_request_goes_to_paper_with_paper_codes(
    make_broker: Callable[..., KisPaperBroker], fake: FakeKis
) -> None:
    """조회, 주문, 취소의 모든 요청이 모의 주소와 V로 시작하는 거래 ID로 간다.

    @doc: knowledge/semantic/design/Connectors.md#552-모의만-부르기
    """
    broker = make_broker()
    broker.snapshot()
    broker.place_order(_limit_buy())
    sell = OrderRequest(
        instrument=SEMCO,
        side=OrderSide.SELL,
        quantity=Decimal(1),
        order_type=OrderType.MARKET,
        client_order_id="run-1-sell",
    )
    fake.responses["VTTC0011U"] = [
        _json({**_fixture("order_cash.json"), "output": {"ODNO": "0001569999", "ORD_TMD": "150001"}})
    ]
    broker.place_order(sell)
    broker.cancel_order("0001569157")
    assert {r.headers.get("tr_id") for r in fake.requests} >= {
        "VTTC8434R",
        "VTTC8908R",
        "VTTC0081R",
        "VTTC0011U",
        "VTTC0012U",
        "VTTC0013U",
    }
    for request in fake.requests:
        assert request.url.startswith(PAPER + "/")
        if urlsplit(request.url).path != "/oauth2/tokenP":
            assert request.headers["tr_id"].startswith("V")


def test_balances_use_settled_cash_and_buyable_amount(
    make_broker: Callable[..., KisPaperBroker], fake: FakeKis
) -> None:
    """현금은 D+2 예수금, 주문 가능 금액은 미수 없는 매수 금액이다.

    @doc: knowledge/semantic/design/Connectors.md#553-조회
    """
    (balance,) = make_broker().get_balances()
    assert balance.cash == Decimal(346455)
    assert balance.available == Decimal(107177377)
    buyable = fake.params("VTTC8908R")[0]
    assert buyable == {
        "CANO": ACCOUNT,
        "ACNT_PRDT_CD": "01",
        "PDNO": "",
        "ORD_UNPR": "",
        "ORD_DVSN": "00",
        "CMA_EVLU_AMT_ICLD_YN": "N",
        "OVRS_ICLD_YN": "N",
    }
    assert fake.params("VTTC8434R")[0]["INQR_DVSN"] == "02"


def test_balances_without_summary_are_malformed(
    make_broker: Callable[..., KisPaperBroker], fake: FakeKis
) -> None:
    """잔고 응답에 요약이 없으면 MALFORMED다.

    @doc: knowledge/semantic/design/Connectors.md#553-조회
    """
    payload = _fixture("balance.json")
    payload["output2"] = []
    fake.responses["VTTC8434R"] = [_json(payload)]
    with pytest.raises(KisBrokerError) as raised:
        make_broker().get_balances()
    assert raised.value.kind is FailureKind.MALFORMED


@pytest.mark.parametrize("export", [False, True], ids=["order-snapshot", "holdings-export"])
def test_positions_merge_rows_skip_empty_and_follow_pages(
    make_broker: Callable[..., KisPaperBroker], fake: FakeKis, export: bool,
) -> None:
    """보유는 여러 쪽을 끝까지 받고, 같은 종목은 합치며, 수량 0은 뺀다.

    @doc: knowledge/semantic/design/Connectors.md#553-조회
    """
    first = _fixture("balance.json")
    first["ctx_area_nk100"] = "NEXT-KEY"
    fake.responses["VTTC8434R"] = [
        _json(first, tr_cont="M"),
        _json(_fixture("balance_page2.json"), tr_cont="D"),
    ]
    broker = make_broker()
    rows = broker.get_positions_for_export() if export else broker.get_positions()
    positions = {p.instrument.symbol: p for p in rows}
    assert set(positions) == {"009150", "005930"}
    semco = positions["009150"]
    assert semco.quantity == Decimal(1660)
    expected = (Decimal("135440.2517") * 1657 + Decimal("123000") * 3) / 1660
    assert semco.average_price == expected
    assert positions["005930"].average_price == Decimal("70000.0000")
    first_call, second_call = fake.calls("VTTC8434R")
    assert "tr_cont" not in first_call.headers
    assert second_call.headers["tr_cont"] == "N"
    second = fake.params("VTTC8434R")[1]
    assert second["CTX_AREA_NK100"] == "NEXT-KEY"
    assert second["CTX_AREA_FK100"] == first["ctx_area_fk100"]


def test_paper_export_requires_explicit_empty_positions(
    make_broker: Callable[..., KisPaperBroker], fake: FakeKis, tmp_path: Path,
) -> None:
    """보유 내보내기는 읽지 못한 쪽을 빈 계좌로 남기지 않는다.

    @doc: knowledge/semantic/design/Connectors.md#553-조회
    @doc: knowledge/semantic/design/Deploy.md#1377-모의-보유-종목의-분석-자료
    """
    from roboframework.trading.paper_holdings import publish_paper_holdings, read_paper_holdings

    path = tmp_path / "paper_holdings.json"
    broker = make_broker()
    fake.responses["VTTC8434R"] = [_json({"rt_cd": "0"})]
    assert broker.get_positions() == ()
    with pytest.raises(KisBrokerError) as failure:
        publish_paper_holdings(path, broker, clock=lambda: NOW)
    assert failure.value.kind is FailureKind.MALFORMED
    assert read_paper_holdings(path) is None

    fake.responses["VTTC8434R"] = [_json({"rt_cd": "0", "output1": []}, tr_cont="M")]
    with pytest.raises(KisBrokerError) as failure:
        publish_paper_holdings(path, broker, clock=lambda: NOW)
    assert failure.value.kind is FailureKind.MALFORMED
    assert read_paper_holdings(path) is None

    fake.responses["VTTC8434R"] = [_json({"rt_cd": "0", "output1": []})]
    publish_paper_holdings(path, broker, clock=lambda: NOW)
    saved = read_paper_holdings(path)
    assert saved is not None and saved.stocks == ()
    assert all(request.method == "GET" for request in fake.calls("VTTC8434R"))
    assert len(fake.calls("VTTC8434R")) == 4


def test_positions_use_instrument_for(
    make_broker: Callable[..., KisPaperBroker],
) -> None:
    """instrument_for가 종목 코드를 종목으로 바꾼다(ETF 등).

    @doc: knowledge/semantic/design/Connectors.md#551-만들기
    """

    def etf(symbol: str) -> Instrument:
        return Instrument(market=Market.KR, symbol=symbol, asset_class=AssetClass.ETF)

    (position,) = make_broker(instrument_for=etf).get_positions()
    assert position.instrument.asset_class is AssetClass.ETF


def test_endless_pages_are_malformed(
    make_broker: Callable[..., KisPaperBroker], fake: FakeKis
) -> None:
    """연속 조회가 100쪽을 넘으면 MALFORMED다.

    @doc: knowledge/semantic/design/Connectors.md#553-조회
    """
    fake.responses["VTTC8434R"] = [_json(_fixture("balance.json"), tr_cont="F")]
    with pytest.raises(KisBrokerError) as raised:
        make_broker().get_positions()
    assert raised.value.kind is FailureKind.MALFORMED
    assert len(fake.calls("VTTC8434R")) == 100


def test_open_orders_states_and_requests_from_rows(
    make_broker: Callable[..., KisPaperBroker], fake: FakeKis
) -> None:
    """오늘의 주문에서 열린 주문만 오고, 기록에 없는 주문은 행에서 요청을 만든다.

    @doc: knowledge/semantic/design/Connectors.md#553-조회
    """
    orders = {o.order_id: o for o in make_broker().get_open_orders()}
    assert set(orders) == {"0001569157", "0001569158"}
    pending = orders["0001569157"]
    assert pending.status is OrderStatus.PENDING
    assert pending.request.order_type is OrderType.LIMIT
    assert pending.request.limit_price == Decimal(150000)
    assert pending.request.client_order_id == "kis:20261224:0001569157"
    assert pending.submitted_at == datetime(2026, 12, 24, 9, 1, 5, tzinfo=KST)
    partial = orders["0001569158"]
    assert partial.status is OrderStatus.PARTIALLY_FILLED
    assert partial.filled_quantity == Decimal(4)
    assert partial.request.side is OrderSide.SELL
    assert partial.request.order_type is OrderType.MARKET
    assert partial.request.limit_price is None
    query = fake.params("VTTC0081R")[0]
    assert query["INQR_STRT_DT"] == query["INQR_END_DT"] == "20261224"
    assert query["CCLD_DVSN"] == "00"


@pytest.mark.parametrize(
    ("order_id", "status"),
    [
        ("0001569159", OrderStatus.FILLED),
        ("0001569160", OrderStatus.CANCELLED),
        ("0001569162", OrderStatus.REJECTED),
    ],
)
def test_closed_orders_cannot_be_cancelled(
    make_order_broker: Callable[..., KisPaperBroker],
    fake: FakeKis,
    order_id: str,
    status: OrderStatus,
) -> None:
    """체결, 취소, 거부된 주문은 상태를 알리고 취소를 보내지 않는다.

    @doc: knowledge/semantic/design/Connectors.md#553-조회
    @doc: knowledge/semantic/design/Connectors.md#554-주문과-취소
    """
    with pytest.raises(BrokerError, match=str(status)):
        make_order_broker().cancel_order(order_id)
    assert fake.calls("VTTC0013U") == []


def test_cancel_or_modify_rows_are_not_orders(
    make_broker: Callable[..., KisPaperBroker],
) -> None:
    """원주문번호가 있는 행(정정·취소 주문)은 주문으로 세지 않는다.

    @doc: knowledge/semantic/design/Connectors.md#553-조회
    """
    with pytest.raises(KisBrokerError, match="not among today's orders"):
        make_broker().cancel_order("0001569161")


def test_inconsistent_order_rows_are_malformed(
    make_broker: Callable[..., KisPaperBroker], fake: FakeKis
) -> None:
    """체결 수량이 주문 수량보다 크면 MALFORMED다.

    @doc: knowledge/semantic/design/Connectors.md#553-조회
    """
    fake.responses["VTTC0081R"] = [_orders_with(**{"0001569157": {"tot_ccld_qty": "4"}})]
    with pytest.raises(KisBrokerError) as raised:
        make_broker().get_open_orders()
    assert raised.value.kind is FailureKind.MALFORMED


def test_place_limit_buy_sends_body_and_journals(
    make_order_broker: Callable[..., KisPaperBroker], fake: FakeKis, tmp_path: Path
) -> None:
    """지정가 매수의 본문, 돌려준 주문, 주문 기록, 조회에서 되살린 요청.

    @doc: knowledge/semantic/design/Connectors.md#554-주문과-취소
    @doc: knowledge/semantic/design/Connectors.md#555-주문-기록과-client_order_id
    """
    broker = make_order_broker()
    request = _limit_buy()
    order = broker.place_order(request)
    assert fake.bodies("VTTC0012U") == [
        {
            "CANO": ACCOUNT,
            "ACNT_PRDT_CD": "01",
            "PDNO": "009150",
            "ORD_DVSN": "00",
            "ORD_QTY": "3",
            "ORD_UNPR": "150000",
            "EXCG_ID_DVSN_CD": "KRX",
        }
    ]
    assert order.order_id == "0001569157"
    assert order.status is OrderStatus.PENDING
    assert order.filled_quantity == 0
    assert order.submitted_at == datetime(2026, 12, 24, 15, 52, 11, tzinfo=KST)
    journal_path = tmp_path / "kis" / "paper_orders.json"
    assert stat.S_IMODE(journal_path.stat().st_mode) == 0o600
    (entry,) = json.loads(journal_path.read_text(encoding="utf-8"))["orders"]
    assert entry == {
        "date": "20261224",
        "order_id": "0001569157",
        "orgno": "06010",
        "client_order_id": "run-1-buy-009150",
        "symbol": "009150",
        "asset_class": "stock",
        "side": "buy",
        "quantity": "3",
        "order_type": "limit",
        "limit_price": "150000",
    }
    (reloaded,) = [o for o in broker.get_open_orders() if o.order_id == "0001569157"]
    assert reloaded.request == request


def test_place_market_sell_body(make_order_broker: Callable[..., KisPaperBroker], fake: FakeKis) -> None:
    """시장가 매도는 단가 0, 주문구분 01, 일반 매도 유형으로 보낸다.

    @doc: knowledge/semantic/design/Connectors.md#554-주문과-취소
    """
    request = OrderRequest(
        instrument=SEMCO,
        side=OrderSide.SELL,
        quantity=Decimal("2.000"),
        order_type=OrderType.MARKET,
        client_order_id="run-1-sell",
    )
    order = make_order_broker().place_order(request)
    (body,) = fake.bodies("VTTC0011U")
    assert (body["ORD_DVSN"], body["ORD_QTY"], body["ORD_UNPR"], body["SLL_TYPE"]) == (
        "01",
        "2",
        "0",
        "01",
    )
    assert order.request == request


def test_duplicate_client_order_id_is_not_sent(
    make_order_broker: Callable[..., KisPaperBroker], fake: FakeKis
) -> None:
    """같은 client_order_id는 두 번째에 증권사를 부르지 않고 막는다.

    @doc: knowledge/semantic/design/Connectors.md#554-주문과-취소
    """
    broker = make_order_broker()
    broker.place_order(_limit_buy())
    with pytest.raises(DuplicateOrderError):
        make_order_broker().place_order(_limit_buy())
    assert len(fake.calls("VTTC0012U")) == 1


@pytest.mark.parametrize(
    "request_",
    [
        OrderRequest(
            instrument=SEMCO,
            side=OrderSide.BUY,
            quantity=Decimal("1.5"),
            order_type=OrderType.MARKET,
            client_order_id="a",
        ),
        OrderRequest(
            instrument=SEMCO,
            side=OrderSide.BUY,
            quantity=Decimal(1),
            order_type=OrderType.LIMIT,
            limit_price=Decimal("150000.5"),
            client_order_id="b",
        ),
        OrderRequest(
            instrument=Instrument(market=Market.US, symbol="AAPL", asset_class=AssetClass.STOCK),
            side=OrderSide.BUY,
            quantity=Decimal(1),
            order_type=OrderType.MARKET,
            client_order_id="c",
        ),
        OrderRequest(
            instrument=Instrument(
                market=Market.KR,
                symbol="201W1340",
                asset_class=AssetClass.OPTION,
                underlying="KOSPI200",
                expiry=datetime(2027, 1, 14).date(),
                strike=Decimal(340),
                right=OptionRight.CALL,
                multiplier=Decimal(250000),
            ),
            side=OrderSide.BUY,
            quantity=Decimal(1),
            order_type=OrderType.MARKET,
            client_order_id="d",
        ),
    ],
)
def test_unsupported_orders_are_refused_before_http(
    make_order_broker: Callable[..., KisPaperBroker], fake: FakeKis, request_: OrderRequest
) -> None:
    """국내 주식·ETF가 아니거나 정수가 아닌 수량·가격은 HTTP 전에 막는다.

    @doc: knowledge/semantic/design/Connectors.md#554-주문과-취소
    """
    with pytest.raises(UnsupportedOrderError):
        make_order_broker().place_order(request_)
    assert fake.requests == []


def test_journal_failure_after_order_reports_storage(
    make_order_broker: Callable[..., KisPaperBroker],
    fake: FakeKis,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """주문은 접수됐는데 기록을 못 쓰면 주문 번호를 담은 STORAGE 오류다.

    @doc: knowledge/semantic/design/Connectors.md#554-주문과-취소
    """

    def fail(path: Path, text: str) -> None:
        raise PermissionError("read-only")

    monkeypatch.setattr(orders_module, "write_private_file", fail)
    broker = make_order_broker()
    with pytest.raises(KisBrokerError) as raised:
        broker.place_order(_limit_buy())
    assert raised.value.kind is FailureKind.STORAGE
    assert "0001569157" in str(raised.value)
    assert len(fake.calls("VTTC0012U")) == 1


def test_unreadable_journal_stops_before_order(
    make_order_broker: Callable[..., KisPaperBroker], fake: FakeKis, tmp_path: Path
) -> None:
    """주문 기록을 읽지 못하면 STORAGE 오류이고 주문을 보내지 않는다.

    @doc: knowledge/semantic/design/Connectors.md#555-주문-기록과-client_order_id
    """
    blocker = tmp_path / "blocker"
    blocker.write_text("not a folder", encoding="utf-8")
    with pytest.raises(KisBrokerError) as raised:
        make_order_broker(order_journal_path=blocker / "orders.json").place_order(_limit_buy())
    assert raised.value.kind is FailureKind.STORAGE
    assert fake.calls("VTTC0012U") == []


def test_malformed_journal_stops_before_order(
    make_order_broker: Callable[..., KisPaperBroker], fake: FakeKis, tmp_path: Path
) -> None:
    """읽지 못하는 주문 기록은 STORAGE 오류이고 주문을 보내지 않는다.

    @doc: knowledge/semantic/design/Connectors.md#555-주문-기록과-client_order_id
    """
    journal = tmp_path / "orders.json"
    journal.write_text('{"orders": [{"date": "x"}]}', encoding="utf-8")
    with pytest.raises(KisBrokerError) as raised:
        make_order_broker(order_journal_path=journal).place_order(_limit_buy())
    assert raised.value.kind is FailureKind.STORAGE
    assert fake.calls("VTTC0012U") == []


@pytest.mark.parametrize("live", [False, True])
@pytest.mark.parametrize(
    "content",
    [
        b"\xff\xfe{}",
        b'{"orders": [], "memo": "\xb0\xa1"}',
        b"[" * 100_000,
        b'{"orders": ' + b"[" * 100_000 + b"]" * 100_000 + b"}",
        b'{"orders": [], "memo": ' + b'{"a": ' * 100_000 + b"1" + b"}" * 100_001,
        b'{"orders": [], "memo": "\\ud800"}',
        b"",
    ],
    ids=["utf16", "cp949", "deep-open", "deep-list", "deep-object", "surrogate", "empty"],
)
def test_strange_journal_is_refused_like_a_malformed_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, content: bytes, live: bool
) -> None:
    """UTF-8이 아니거나 너무 깊은 기록도 STORAGE 오류이고, 모의도 실전도 주문의 요청이 하나도 나가지 않는다.

    @doc: knowledge/semantic/design/Connectors.md#555-주문-기록과-client_order_id
    """
    monkeypatch.setattr("roboframework.trading.live_release.LIVE_ORDERS_RELEASED", True)
    journal = tmp_path / "orders.json"
    journal.write_bytes(content)
    sent: list[HttpRequest] = []

    def http(request: HttpRequest) -> HttpResponse:
        sent.append(request)
        raise AssertionError("no request is expected")

    options: dict[str, Any] = {
        "app_key": "PSjournalkeyEXAMPLE00000000000000000",
        "app_secret": "journalsecretEXAMPLE+/00000000000000000000000",
        "account_number": "61234567",
        "token_path": tmp_path / "token.json",
        "order_journal_path": journal,
        "http": http,
    }
    broker = KisLiveBroker(**options, allow_live=True, order_permit=lambda: "run") if live else KisPaperBroker(**options)
    with pytest.raises(KisBrokerError, match="order journal is malformed") as raised:
        broker.place_order(_limit_buy())
    assert raised.value.kind is FailureKind.STORAGE
    assert sent == [] and journal.read_bytes() == content


def test_journal_drops_entries_older_than_30_days(
    make_order_broker: Callable[..., KisPaperBroker], tmp_path: Path
) -> None:
    """기록을 쓸 때 30일보다 오래된 항목은 버린다.

    @doc: knowledge/semantic/design/Connectors.md#555-주문-기록과-client_order_id
    """
    journal = tmp_path / "orders.json"
    old = {
        "date": "20261123",
        "order_id": "0000000001",
        "orgno": None,
        "client_order_id": "old",
        "symbol": "009150",
        "asset_class": "stock",
        "side": "buy",
        "quantity": "1",
        "order_type": "market",
        "limit_price": None,
    }
    kept = {**old, "date": "20261124", "order_id": "0000000002", "client_order_id": "kept"}
    journal.write_text(json.dumps({"orders": [old, kept]}), encoding="utf-8")
    make_order_broker(order_journal_path=journal).place_order(_limit_buy())
    ids = [e["client_order_id"] for e in json.loads(journal.read_text())["orders"]]
    assert ids == ["kept", "run-1-buy-009150"]


def test_cancel_sends_body_and_returns_new_state(
    make_order_broker: Callable[..., KisPaperBroker], fake: FakeKis
) -> None:
    """취소 본문을 보내고 다시 조회한 주문 상태를 돌려준다.

    @doc: knowledge/semantic/design/Connectors.md#554-주문과-취소
    """
    fake.responses["VTTC0081R"] = [
        _json(_fixture("daily_orders.json")),
        _orders_with(**{"0001569157": {"rmn_qty": "0", "cncl_yn": "Y"}}),
    ]
    order = make_order_broker().cancel_order("0001569157")
    assert order.status is OrderStatus.CANCELLED
    assert fake.bodies("VTTC0013U") == [
        {
            "CANO": ACCOUNT,
            "ACNT_PRDT_CD": "01",
            "KRX_FWDG_ORD_ORGNO": "06010",
            "ORGN_ODNO": "0001569157",
            "ORD_DVSN": "00",
            "RVSE_CNCL_DVSN_CD": "02",
            "ORD_QTY": "3",
            "ORD_UNPR": "0",
            "QTY_ALL_ORD_YN": "Y",
            "EXCG_ID_DVSN_CD": "KRX",
        }
    ]


def test_cancel_unknown_order_is_refused(
    make_order_broker: Callable[..., KisPaperBroker], fake: FakeKis
) -> None:
    """오늘의 주문에 없는 번호는 취소를 보내지 않고 실패한다.

    @doc: knowledge/semantic/design/Connectors.md#554-주문과-취소
    """
    with pytest.raises(KisBrokerError) as raised:
        make_order_broker().cancel_order("9999999999")
    assert raised.value.kind is FailureKind.UNKNOWN
    assert fake.calls("VTTC0013U") == []


def test_rate_limit_is_retried_then_reported(
    make_order_broker: Callable[..., KisPaperBroker], fake: FakeKis, sleeps: list[float]
) -> None:
    """EGW00201은 기다렸다 다시 보내고, 횟수를 넘으면 RATE_LIMIT 오류다.

    @doc: knowledge/semantic/design/Connectors.md#552-모의만-부르기
    """
    fake.responses["VTTC0012U"] = [
        _json(RATE_LIMITED, status=500),
        _json(_fixture("order_cash.json")),
    ]
    make_order_broker().place_order(_limit_buy())
    assert len(fake.calls("VTTC0012U")) == 2
    assert 1.0 in sleeps
    fake.responses["VTTC8908R"] = [_json(RATE_LIMITED, status=500)]
    with pytest.raises(KisBrokerError) as raised:
        make_order_broker(max_rate_limit_retries=2).get_balances()
    assert raised.value.kind is FailureKind.RATE_LIMIT
    assert raised.value.code == "EGW00201"
    assert len(fake.calls("VTTC8908R")) == 3


@pytest.mark.parametrize(
    ("tr_id", "read"),
    [
        ("VTTC8434R", KisPaperBroker.get_positions),
        ("VTTC8908R", KisPaperBroker.get_balances),
        ("VTTC0081R", KisPaperBroker.get_open_orders),
    ],
)
def test_paper_account_reads_recover_from_ledger_limit(
    make_broker: Callable[..., KisPaperBroker], fake: FakeKis, sleeps: list[float],
    tr_id: str, read: Callable[[KisPaperBroker], object],
) -> None:
    """원장 한도 뒤에는 같은 모의 계좌 조회를 다시 보내고 주문은 보내지 않는다.

    @doc: knowledge/semantic/design/Connectors.md#552-모의만-부르기
    """
    success = fake.responses[tr_id][0]
    fake.responses[tr_id] = [_json({"rt_cd": "1", "msg_cd": "EGW00215"}, status=500), success]
    assert read(make_broker(call_interval=timedelta(0)))
    first, second = fake.calls(tr_id)
    assert first == second and first.method == "GET"
    assert sleeps == [1.0]
    assert all(request.method == "GET" for request in fake.requests if "tr_id" in request.headers)


@pytest.mark.parametrize(
    ("failures", "expected_waits"),
    [
        ([_json({"rt_cd": "1", "msg_cd": "EGW00215"}, status=500)], [1.0, 2.0, 3.0]),
        (
            [
                _json({"rt_cd": "1", "msg_cd": "EGW00215"}, status=500),
                _json(RATE_LIMITED, status=500),
                TimeoutError("timed out"),
                _json({"rt_cd": "1", "msg_cd": "EGW00215"}, status=500),
            ],
            [1.0, 1.0, 3.0],
        ),
    ],
    ids=["ledger-limit-only", "mixed-failures"],
)
def test_paper_read_failures_share_a_bounded_retry_budget(
    make_broker: Callable[..., KisPaperBroker], fake: FakeKis, sleeps: list[float],
    failures: list[HttpResponse | Exception], expected_waits: list[float],
) -> None:
    """다른 오류가 섞여도 한도를 공유하고 EGW00201은 기존 시간을 기다린다.

    @doc: knowledge/semantic/design/Connectors.md#552-모의만-부르기
    """
    fake.responses["VTTC8908R"] = failures
    with pytest.raises(KisBrokerError) as raised:
        make_broker(call_interval=timedelta(0)).get_balances()
    assert (raised.value.kind, raised.value.code) == (FailureKind.RATE_LIMIT, "EGW00215")
    assert len(fake.calls("VTTC8908R")) == 4
    assert sleeps == expected_waits


@pytest.mark.parametrize(
    "failure",
    [
        ConnectionResetError("connection reset"),
        TimeoutError("timed out"),
        _json({"rt_cd": "1", "msg_cd": "EGW00202"}, status=500),
        HttpResponse(status=503, body=b"temporarily unavailable"),
        _json({"rt_cd": "1"}, status=429),
    ],
    ids=["connection-reset", "timeout", "gateway-code", "http-503", "http-429-without-code"],
)
def test_paper_account_read_recovers_from_temporary_failure(
    make_broker: Callable[..., KisPaperBroker], fake: FakeKis, sleeps: list[float],
    failure: HttpResponse | Exception,
) -> None:
    """모의 계좌 조회는 일시 오류와 코드 없는 HTTP 429 뒤 다시 시도한다.

    @doc: knowledge/semantic/design/Connectors.md#552-모의만-부르기
    """
    fake.responses["VTTC8908R"].insert(0, failure)
    assert make_broker(call_interval=timedelta(0)).get_balances()
    assert len(fake.calls("VTTC8908R")) == 2 and sleeps == [1.0]


@pytest.mark.parametrize(
    ("failure", "kind", "code"),
    [
        (MarketDataError("stopped", kind=FailureKind.TRANSIENT, code=STOPPED_CODE), FailureKind.TRANSIENT, STOPPED_CODE),
        (_json({"rt_cd": "1", "msg_cd": "EGW00133"}, status=429), FailureKind.RATE_LIMIT, "EGW00133"),
        (_json({"rt_cd": "1", "msg_cd": "EGW00206"}, status=500), FailureKind.AUTH, "EGW00206"),
        (_json({"rt_cd": "1", "msg_cd": "EGW99999"}, status=503), FailureKind.UNKNOWN, "EGW99999"),
        (HttpResponse(status=200, body=b"bad json"), FailureKind.MALFORMED, None),
        (HttpResponse(status=302, body=b""), FailureKind.UNKNOWN, None),
    ],
    ids=["stopped", "token-quota", "auth", "unknown", "malformed", "redirect"],
)
def test_paper_account_read_does_not_retry_other_failures(
    make_broker: Callable[..., KisPaperBroker], fake: FakeKis, sleeps: list[float],
    failure: HttpResponse | Exception, kind: FailureKind, code: str | None,
) -> None:
    """중지와 일시 오류가 아닌 응답은 다시 보내지 않는다.

    @doc: knowledge/semantic/design/Connectors.md#552-모의만-부르기
    """
    fake.responses["VTTC8908R"].insert(0, failure)
    with pytest.raises(KisBrokerError) as raised:
        make_broker(call_interval=timedelta(0)).get_balances()
    assert (raised.value.kind, raised.value.code) == (kind, code)
    assert len(fake.calls("VTTC8908R")) == 1 and sleeps == []


@pytest.mark.parametrize(
    ("tr_id", "send"),
    [("VTTC0012U", lambda b: b.place_order(_limit_buy())), ("VTTC0013U", lambda b: b.cancel_order("0001569157"))],
    ids=["order", "cancel"],
)
@pytest.mark.parametrize(
    "failure",
    [_json({"rt_cd": "1", "msg_cd": "EGW00215"}, status=500), HttpResponse(status=503, body=b"bad gateway")],
    ids=["ledger-limit", "http-503"],
)
def test_paper_writes_do_not_inherit_read_retries(
    make_broker: Callable[..., KisPaperBroker], fake: FakeKis, sleeps: list[float],
    tr_id: str, send: Callable[[KisPaperBroker], object], failure: HttpResponse,
) -> None:
    """모의 주문과 취소는 조회의 재시도를 쓰지 않는다.

    @doc: knowledge/semantic/design/Connectors.md#552-모의만-부르기
    """
    fake.responses[tr_id].insert(0, failure)
    with pytest.raises(KisBrokerError):
        send(make_broker(call_interval=timedelta(0)))
    assert len(fake.calls(tr_id)) == 1 and sleeps == []


def test_live_read_does_not_inherit_paper_account_retries(fake: FakeKis, tmp_path: Path) -> None:
    """실전 계좌의 조회는 모의 계좌의 원장 제한 재시도를 쓰지 않는다.

    @doc: knowledge/semantic/design/Connectors.md#552-모의만-부르기
    """
    fake.live = True
    fake.responses["VTTC8434R"].insert(0, _json({"rt_cd": "1", "msg_cd": "EGW00215"}, status=500))
    broker = KisLiveBroker(
        allow_live=True, app_key=APP_KEY, app_secret=APP_SECRET, account_number=ACCOUNT,
        token_path=tmp_path / "token.json", http=fake, clock=lambda: NOW,
        call_interval=timedelta(0), max_rate_limit_retries=3,
    )
    with pytest.raises(KisBrokerError) as raised:
        broker.get_balances()
    assert raised.value.code == "EGW00215" and len(fake.calls("VTTC8434R")) == 1


def test_rejected_token_is_renewed_once(
    make_broker: Callable[..., KisPaperBroker], fake: FakeKis
) -> None:
    """거부된 토큰은 한 번 새로 받아 같은 요청을 다시 보낸다.

    @doc: knowledge/semantic/design/Connectors.md#552-모의만-부르기
    """
    make_broker().get_open_orders()
    fake.tokens = [_token("PAPER-TOKEN-2")]
    fake.responses["VTTC0081R"] = [
        _json({"rt_cd": "1", "msg_cd": "EGW00123", "msg1": "기간이 만료된 token 입니다."}),
        _json(_fixture("daily_orders.json")),
    ]
    make_broker().get_open_orders()
    last = fake.calls("VTTC0081R")[-1]
    assert last.headers["authorization"] == "Bearer PAPER-TOKEN-2"


def test_network_failure_on_order_is_not_resent(
    make_order_broker: Callable[..., KisPaperBroker], fake: FakeKis
) -> None:
    """주문의 연결 실패는 접수 여부를 모르므로 다시 보내지 않고 TRANSIENT로 알린다.

    @doc: knowledge/semantic/design/Connectors.md#552-모의만-부르기
    """
    fake.responses["VTTC0012U"] = [TimeoutError("timed out")]
    with pytest.raises(KisBrokerError) as raised:
        make_order_broker().place_order(_limit_buy())
    assert raised.value.kind is FailureKind.TRANSIENT
    assert not isinstance(raised.value, MarketDataError)
    assert raised.value.__cause__ is None
    assert len(fake.calls("VTTC0012U")) == 1


def test_token_file_is_saved_and_reused(
    make_broker: Callable[..., KisPaperBroker], fake: FakeKis, tmp_path: Path
) -> None:
    """접근 토큰은 파일에 보관해 새 객체도 다시 쓴다.

    @doc: knowledge/semantic/design/Connectors.md#551-만들기
    """
    make_broker().get_balances()
    make_broker().get_balances()
    tokens = [r for r in fake.requests if urlsplit(r.url).path == "/oauth2/tokenP"]
    assert len(tokens) == 1
    token_path = tmp_path / "kis" / "paper_token.json"
    assert stat.S_IMODE(token_path.stat().st_mode) == 0o600
    assert json.loads(token_path.read_text())["access_token"] == TOKEN


def test_logs_and_errors_hide_keys_account_and_token(
    make_broker: Callable[..., KisPaperBroker],
    fake: FakeKis,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """로그와 예외 글에 키, 계좌 번호, 접근 토큰이 나오지 않는다.

    @doc: knowledge/semantic/design/Connectors.md#551-만들기
    """
    caplog.set_level(logging.DEBUG)
    broker = make_broker()
    broker.snapshot()
    broker.place_order(_limit_buy())
    message = f"bad {APP_KEY} {APP_SECRET} {ACCOUNT} {TOKEN}"
    fake.responses["VTTC8908R"] = [_json({"rt_cd": "1", "msg_cd": "APBK0919", "msg1": message})]
    with pytest.raises(KisBrokerError) as raised:
        broker.get_balances()
    assert raised.value.code == "APBK0919"
    assert raised.value.kind is FailureKind.UNKNOWN
    assert "VTTC8434R" in caplog.text
    for secret in SECRETS:
        assert secret not in caplog.text
        assert secret not in str(raised.value)


def test_check_command_queries_without_ordering(
    fake: FakeKis,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """확인 명령은 잔고·보유·미체결만 조회해 찍고 주문을 내지 않는다.

    @doc: knowledge/semantic/design/Connectors.md#556-확인-명령
    """
    # 확인 명령은 실제 호출 간격(1.1초)을 쓰므로 기다리기를 막는다.
    monkeypatch.setattr("time.sleep", lambda seconds: None)
    values = {
        "KIS_PAPER_APP_KEY": APP_KEY,
        "KIS_PAPER_APP_SECRET": APP_SECRET,
        "KIS_PAPER_ACCOUNT_NO": ACCOUNT,
    }
    argv = [
        "check",
        "--token-path",
        str(tmp_path / "token.json"),
        "--journal-path",
        str(tmp_path / "orders.json"),
    ]
    assert main(argv, lookup=values.get, http=fake) == 0
    output = capsys.readouterr().out
    assert "mode: PAPER" in output
    assert "cash KRW: 346455 (available 107177377)" in output
    assert "open orders: 2" in output
    assert {r.method for r in fake.requests if r.headers.get("tr_id")} == {"GET"}
    for secret in SECRETS:
        assert secret not in output
    fake.responses["VTTC8434R"] = [
        _json({"rt_cd": "1", "msg_cd": "EGW00103", "msg1": f"유효하지 않은 AppKey {APP_KEY}"})
    ]
    assert main(argv, lookup=values.get, http=fake) == 1
    error = capsys.readouterr().err
    assert "AUTH" in error and APP_KEY not in error


def _fill_row(order_id: str, **changes: str) -> dict[str, str]:
    row = {
        "ord_dt": "20261224",
        "ord_gno_brno": "06010",
        "odno": order_id,
        "orgn_odno": "",
        "sll_buy_dvsn_cd": "02",
        "pdno": "009150",
        "ord_qty": "10",
        "ord_unpr": "150000",
        "ord_tmd": "090105",
        "tot_ccld_qty": "10",
        "avg_prvs": "149850",
        "tot_ccld_amt": "1498500",
        "cncl_yn": "",
        "rmn_qty": "0",
        "rjct_qty": "0",
        "infm_tmd": "090233",
    }
    row.update(changes)
    return row


def _fills(*rows: dict[str, str], tr_cont: str = "", key: str = "") -> HttpResponse:
    payload = {
        "rt_cd": "0",
        "msg_cd": "KIOK0460",
        "msg1": "조회 되었습니다.",
        "ctx_area_fk100": key,
        "ctx_area_nk100": key,
        "output1": list(rows),
        "output2": {"tot_ord_qty": "0", "tot_ccld_qty": "0", "tot_ccld_amt": "0"},
    }
    return _json(payload, tr_cont=tr_cont)


DAY = date(2026, 12, 24)


def test_fill_summaries_merge_per_order_with_unknown_costs(
    make_broker: Callable[..., KisPaperBroker], fake: FakeKis
) -> None:
    """하루 체결은 주문마다 합친 값이고, 일부 체결도 담고, 체결 없는 행은 빼며 수수료·세금은 None이다.

    @doc: knowledge/semantic/design/Connectors.md#558-하루-체결-내역
    """
    fake.responses["VTTC0081R"] = [
        _fills(
            _fill_row("0001569157"),
            _fill_row(
                "0001569158",
                sll_buy_dvsn_cd="01",
                pdno="005930",
                ord_qty="10",
                tot_ccld_qty="4",
                avg_prvs="70100",
                tot_ccld_amt="",
                infm_tmd="",
                ord_tmd="090210",
            ),
            _fill_row("0001569159", tot_ccld_qty="0", avg_prvs="0", tot_ccld_amt="0"),
            _fill_row("0001569160", orgn_odno="0001569150", tot_ccld_qty="2", avg_prvs="150000",
                      tot_ccld_amt="300000"),
        )
    ]
    summaries = make_broker().get_fill_summaries(DAY)
    assert summaries[0] == OrderFillSummary(
        order_id="0001569157",
        instrument=SEMCO,
        side=OrderSide.BUY,
        filled_quantity=Decimal(10),
        average_price=Decimal(149850),
        filled_amount=Decimal(1498500),
        ordered_at=datetime(2026, 12, 24, 9, 1, 5, tzinfo=KST),
        notified_at=datetime(2026, 12, 24, 9, 2, 33, tzinfo=KST),
    )
    partial = summaries[1]
    assert (partial.side, partial.filled_quantity, partial.average_price) == (
        OrderSide.SELL,
        Decimal(4),
        Decimal(70100),
    )
    assert (partial.filled_amount, partial.notified_at) == (None, None)
    assert [s.order_id for s in summaries] == ["0001569157", "0001569158", "0001569160"]
    assert summaries[2].original_order_id == "0001569150"
    assert summaries[0].original_order_id is None
    assert all(s.fee is None and s.tax is None for s in summaries)
    (params,) = fake.params("VTTC0081R")
    assert params["INQR_STRT_DT"] == params["INQR_END_DT"] == "20261224"
    assert (params["CCLD_DVSN"], params["INQR_DVSN"], params["CANO"]) == ("01", "01", ACCOUNT)
    for request in fake.requests:
        assert request.url.startswith(PAPER + "/")


def test_fill_summaries_empty_day_and_pages(
    make_broker: Callable[..., KisPaperBroker], fake: FakeKis
) -> None:
    """체결이 없으면 빈 튜플이고, 여러 쪽은 연속 조회로 끝까지 읽는다.

    @doc: knowledge/semantic/design/Connectors.md#558-하루-체결-내역
    """
    fake.responses["VTTC0081R"] = [_fills()]
    assert make_broker().get_fill_summaries(DAY) == ()
    fake.responses["VTTC0081R"] = [
        _fills(_fill_row("0001569157"), tr_cont="M", key="next-page"),
        _fills(_fill_row("0001569158"), tr_cont="D"),
    ]
    summaries = make_broker().get_fill_summaries(DAY)
    assert [s.order_id for s in summaries] == ["0001569157", "0001569158"]
    second = fake.params("VTTC0081R")[-1]
    assert second["CTX_AREA_FK100"] == second["CTX_AREA_NK100"] == "next-page"
    assert fake.calls("VTTC0081R")[-1].headers["tr_cont"] == "N"


def test_fill_summaries_check_the_day_before_calling(
    make_broker: Callable[..., KisPaperBroker], fake: FakeKis
) -> None:
    """미래의 날과 90일보다 앞선 날은 부르기 전에 막는다.

    @doc: knowledge/semantic/design/Connectors.md#558-하루-체결-내역
    """
    broker = make_broker()
    for day in (date(2026, 12, 25), date(2026, 9, 24)):
        with pytest.raises(ValueError):
            broker.get_fill_summaries(day)
    assert fake.calls("VTTC0081R") == []
    fake.responses["VTTC0081R"] = [_fills()]
    assert broker.get_fill_summaries(date(2026, 9, 25)) == ()


@pytest.mark.parametrize(
    "rows",
    [
        [_fill_row("0001569157", avg_prvs="0")],
        [_fill_row("0001569157", avg_prvs="")],
        [_fill_row("0001569157", tot_ccld_qty="many")],
        [_fill_row("0001569157", tot_ccld_qty="-1")],
        [_fill_row("0001569157", sll_buy_dvsn_cd="03")],
        [_fill_row("0001569157", ord_dt="20261223")],
        [_fill_row("0001569157", ord_tmd="9")],
        [_fill_row("")],
        [_fill_row("0001569157"), _fill_row("0001569157")],
    ],
)
def test_bad_fill_rows_are_malformed(
    make_broker: Callable[..., KisPaperBroker], fake: FakeKis, rows: list[dict[str, str]]
) -> None:
    """평균가·수량·매매 구분·날짜·시각이 틀리거나 빠지거나 주문이 두 번 나오면 MALFORMED다.

    @doc: knowledge/semantic/design/Connectors.md#558-하루-체결-내역
    """
    fake.responses["VTTC0081R"] = [_fills(*rows)]
    with pytest.raises(KisBrokerError) as raised:
        make_broker().get_fill_summaries(DAY)
    assert raised.value.kind is FailureKind.MALFORMED


def test_fill_summary_errors_hide_secrets(
    make_broker: Callable[..., KisPaperBroker],
    fake: FakeKis,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """오류 응답은 KisBrokerError이고, 로그와 예외 글에 키·계좌 번호·토큰이 없다.

    @doc: knowledge/semantic/design/Connectors.md#558-하루-체결-내역
    """
    caplog.set_level(logging.DEBUG)
    message = f"bad {APP_KEY} {APP_SECRET} {ACCOUNT} {TOKEN}"
    fake.responses["VTTC0081R"] = [
        _fills(_fill_row("0001569157")),
        _json({"rt_cd": "1", "msg_cd": "OPSQ0001", "msg1": message}),
    ]
    broker = make_broker()
    broker.get_fill_summaries(DAY)
    with pytest.raises(KisBrokerError) as raised:
        broker.get_fill_summaries(DAY)
    assert raised.value.code == "OPSQ0001"
    assert raised.value.kind is FailureKind.TRANSIENT
    for secret in SECRETS:
        assert secret not in caplog.text
        assert secret not in str(raised.value)


def test_fill_summaries_are_blocked_for_a_live_account() -> None:
    """실전 계좌로 보이면 실전 보호가 막고 증권사를 부르지 않는다.

    @doc: knowledge/semantic/design/Connectors.md#552-모의만-부르기
    """
    from roboframework.broker import LiveTradingDisabledError

    class LiveLooking(KisPaperBroker):
        @property
        def mode(self) -> AccountMode:
            return AccountMode.LIVE

    broker = LiveLooking.__new__(LiveLooking)
    broker._allow_live = False  # noqa: SLF001
    with pytest.raises(LiveTradingDisabledError):
        broker.get_fill_summaries(DAY)


@pytest.mark.parametrize("status", [301, 302, 303, 307, 308])
def test_redirect_on_order_is_unknown_and_not_resent(
    make_order_broker: Callable[..., KisPaperBroker], fake: FakeKis, tmp_path: Path, status: int
) -> None:
    """주문이 3xx로 답을 받으면 따라가지 않고 결과를 모르는 실패로 알린다. 다시 보내지 않고 주문 기록에도 쓰지 않는다.

    @doc: knowledge/semantic/design/Connectors.md#552-모의만-부르기
    """
    fake.responses["VTTC0012U"] = [
        HttpResponse(status=status, body=b"", headers={"location": f"https://elsewhere.example/?k={APP_KEY}"})
    ]
    with pytest.raises(KisBrokerError) as raised:
        make_order_broker().place_order(_limit_buy())
    assert raised.value.kind is FailureKind.UNKNOWN
    assert "elsewhere" not in str(raised.value) and APP_KEY not in str(raised.value)
    assert len(fake.calls("VTTC0012U")) == 1
    assert not (tmp_path / "kis" / "paper_orders.json").exists()


def test_redirect_on_query_is_not_success(
    make_broker: Callable[..., KisPaperBroker], fake: FakeKis
) -> None:
    """조회가 3xx를 받으면 성공으로 보지 않고 한 번만 부른다.

    @doc: knowledge/semantic/design/Connectors.md#553-조회
    """
    fake.responses["VTTC8434R"] = [HttpResponse(status=302, body=b'{"rt_cd": "0"}')]
    with pytest.raises(KisBrokerError) as raised:
        make_broker().get_balances()
    assert raised.value.kind is FailureKind.UNKNOWN
    assert len(fake.calls("VTTC8434R")) == 1
