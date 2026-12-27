"""실전 주문의 자물쇠를 가짜 HTTP로 검증한다. 상수는 이 시험 안에서만 풀고 진짜 서버는 부르지 않는다.

주문의 본문, 주문 기록, 실패의 다룸은 test_kis가 모의와 실전을 함께 본다.

@doc: knowledge/semantic/design/Connectors.md#7-테스트
"""

import ast
import json
import sys
from collections.abc import Callable
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from types import ModuleType
from typing import Any
from urllib.parse import urlsplit

import pytest

from roboframework.broker import LiveTradingDisabledError, OrderRequest, OrderSide, OrderStatus, OrderType
from roboframework.broker.kis import PAPER_CALLS, KisPaperBroker
from roboframework.broker.kis_account import KisBrokerError, UnsupportedOrderError
from roboframework.broker.kis_live import LIVE_ACCOUNT_QUERIES, LIVE_ORDER_CALLS, KisLiveBroker, LiveOrderRefusedError
from roboframework.market import AssetClass, Instrument, Market
from roboframework.marketdata.http import HttpRequest, HttpResponse
from roboframework.marketdata.kis import KisEnvironment
from roboframework.trading import live_release
from roboframework.trading.live_guard import PermitLevel

MODULE = "roboframework.trading.live_release"
CONSTANT = MODULE + ".LIVE_ORDERS_RELEASED"
FIXTURES = Path(__file__).parent / "fixtures"
NOW = datetime(2026, 12, 24, 15, 0, tzinfo=Market.KR.timezone)
LIVE = "https://openapi.koreainvestment.com:9443"
ORDER_ID = "0001569157"
CODES = {tr_id[4:]: (tr_id, path) for _, tr_id, path in LIVE_ORDER_CALLS}
BUY_ID, ORDER_PATH = CODES["0012U"]
CANCEL_PATH = CODES["0013U"][1]


def _request(side: OrderSide, name: str = "x") -> OrderRequest:
    stock = Instrument(market=Market.KR, symbol="009150", asset_class=AssetClass.STOCK)
    return OrderRequest(instrument=stock, side=side, quantity=Decimal(1), order_type=OrderType.MARKET, client_order_id=name)


ACTIONS: dict[str, Callable[[KisLiveBroker], object]] = {
    "buy": lambda b: b.place_order(_request(OrderSide.BUY)),
    "sell": lambda b: b.place_order(_request(OrderSide.SELL)),
    "cancel": lambda b: b.cancel_order(ORDER_ID),
}


def _fixture(name: str) -> dict[str, Any]:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def _answer(payload: object, status: int = 200) -> HttpResponse:
    return HttpResponse(status=status, body=json.dumps(payload).encode())


class Fake:
    """요청을 적는 가짜 HTTP. before가 답을 주면 그것을 쓴다.

    @doc: knowledge/semantic/design/Connectors.md#7-테스트
    """

    def __init__(self) -> None:
        self.requests: list[HttpRequest] = []
        self.before: Callable[[HttpRequest], HttpResponse | None] = lambda request: None
        self.orders = _fixture("daily_orders.json")
        for row in self.orders["output1"]:
            row["excg_id_dvsn_Cd"] = "KRX"  # 공식 문서가 적은 글자 그대로다.

    def __call__(self, request: HttpRequest) -> HttpResponse:
        self.requests.append(request)
        early = self.before(request)
        if early is not None:
            return early
        path = urlsplit(request.url).path
        if path == "/oauth2/tokenP":
            return _answer({"access_token": "TOKEN-1", "access_token_token_expired": "2026-12-25 15:00:00"})
        if request.method == "GET":
            return _answer(self.orders)
        return _answer(_fixture("order_cancel.json" if path == CANCEL_PATH else "order_cash.json"))

    def orders_sent(self) -> list[HttpRequest]:
        return [r for r in self.requests if r.method == "POST" and "tr_id" in r.headers]


@pytest.fixture
def fake() -> Fake:
    """가짜 HTTP.

    @doc: knowledge/semantic/design/Connectors.md#7-테스트
    """
    return Fake()


@pytest.fixture
def options(tmp_path: Path, fake: Fake) -> dict[str, Any]:
    """실전 구현의 인자. 상수는 풀지 않는다.

    @doc: knowledge/semantic/design/Connectors.md#7-테스트
    """
    return {
        "app_key": "PSlivekeyEXAMPLE0000000000000000000000",
        "app_secret": "livesecretEXAMPLE+/0000000000000000000000000000",
        "account_number": "61234567",
        "token_path": tmp_path / "token.json",
        "order_journal_path": tmp_path / "orders.json",
        "order_permit": lambda: "run",
        "allow_live": True,
        "http": fake,
        "clock": lambda: NOW,
        "monotonic": lambda: 0.0,
        "sleep": lambda seconds: None,
    }


@pytest.fixture
def released(monkeypatch: pytest.MonkeyPatch) -> None:
    """이 시험 동안만 상수를 푼다. 끝나면 되돌아온다.

    @doc: knowledge/semantic/design/Connectors.md#7-테스트
    """
    monkeypatch.setattr(CONSTANT, True)


class _Yes:
    """True와 같다고 하는 값."""

    def __eq__(self, other: object) -> bool:
        return True

    __hash__ = None  # type: ignore[assignment]


class _Broken(ModuleType):
    def __getattr__(self, name: str) -> object:
        raise RuntimeError("broken")


@pytest.mark.parametrize("action", ACTIONS)
@pytest.mark.parametrize("value", [False, None, 1, 1.0, "True", [True], _Yes()])
def test_nothing_is_sent_unless_the_constant_is_exactly_true(
    options: dict[str, Any], fake: Fake, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, action: str, value: object
) -> None:
    """상수가 정확히 True가 아니면 허가가 있어도 토큰조차 받지 않는다.

    @doc: knowledge/semantic/design/Connectors.md#566-주문의-자물쇠
    """
    monkeypatch.setattr(CONSTANT, value)
    with pytest.raises(LiveOrderRefusedError):
        ACTIONS[action](KisLiveBroker(**options))
    assert fake.requests == [] and not list(tmp_path.iterdir())


@pytest.mark.parametrize("action", ACTIONS)
@pytest.mark.parametrize("problem", ["없는 모듈", "깨진 모듈", "없는 상수"])
def test_nothing_is_sent_when_the_constant_cannot_be_read(
    options: dict[str, Any], fake: Fake, monkeypatch: pytest.MonkeyPatch, action: str, problem: str
) -> None:
    """상수를 불러오지 못하면 거절이다.

    @doc: knowledge/semantic/design/Connectors.md#566-주문의-자물쇠
    """
    if problem == "없는 상수":
        monkeypatch.delattr(CONSTANT)
    else:
        monkeypatch.setitem(sys.modules, MODULE, None if problem == "없는 모듈" else _Broken(MODULE))
    with pytest.raises(LiveOrderRefusedError):
        ACTIONS[action](KisLiveBroker(**options))
    assert fake.requests == []


def test_the_constant_is_false_and_nothing_else_opens_the_lock(
    options: dict[str, Any], fake: Fake, monkeypatch: pytest.MonkeyPatch
) -> None:
    """저장소의 상수는 거짓이다. 같은 이름의 환경 변수와 인자로는 풀리지 않는다.

    @doc: knowledge/semantic/design/Connectors.md#566-주문의-자물쇠
    """
    assert live_release.LIVE_ORDERS_RELEASED is False
    monkeypatch.setenv("LIVE_ORDERS_RELEASED", "True")
    monkeypatch.setenv("ROBOFRAMEWORK_LIVE_ORDERS_RELEASED", "1")
    for name in ("LIVE_ORDERS_RELEASED", "live_orders_released", "released"):
        with pytest.raises(TypeError):
            KisLiveBroker(**options, **{name: True})
    for action in ACTIONS.values():
        with pytest.raises(LiveOrderRefusedError):
            action(KisLiveBroker(**options))
    assert fake.requests == []


def test_no_source_changes_the_constant() -> None:
    """src에서 상수에 값을 넣거나 이름을 글자로 적은 모듈은 상수의 모듈 하나뿐이고, 거기에는 거짓이라고 적혀 있다.

    @doc: knowledge/semantic/design/Connectors.md#566-주문의-자물쇠
    """
    name = "LIVE_ORDERS_RELEASED"
    source = Path(live_release.__file__).parents[1]
    writers = set()
    for path in source.rglob("*.py"):
        text = path.read_text(encoding="utf-8")
        for node in ast.walk(ast.parse(text)) if name in text else ():
            named = name in (getattr(node, "id", None), getattr(node, "attr", None))
            is_stored = named and isinstance(getattr(node, "ctx", None), ast.Store | ast.Del)
            if is_stored or (isinstance(node, ast.Constant) and node.value == name):
                writers.add(path.relative_to(source).as_posix())
    assert writers == {"trading/live_release.py"}
    lines = Path(live_release.__file__).read_text(encoding="utf-8").splitlines()
    assert [line for line in lines if line.startswith(name)] == [f"{name} = False"]


def _raise() -> str:
    raise RuntimeError("SECRET-PERMIT-TEXT")


@pytest.mark.usefixtures("released")
@pytest.mark.parametrize("action", ACTIONS)
@pytest.mark.parametrize(
    "permit", [None, lambda: None, lambda: "read", lambda: "", lambda: "RUN", lambda: True, lambda: ["run"], _raise]
)
def test_nothing_is_sent_without_a_permit(options: dict[str, Any], fake: Fake, action: str, permit: Any) -> None:
    """허가를 묻는 함수가 없거나, 주문하는 단계가 아니거나, 예외를 내면 보내지 않는다. 예외의 글은 옮기지 않는다.

    @doc: knowledge/semantic/design/Connectors.md#566-주문의-자물쇠
    """
    with pytest.raises(LiveOrderRefusedError) as caught:
        ACTIONS[action](KisLiveBroker(**options | {"order_permit": permit}))
    assert fake.requests == []
    assert "SECRET" not in str(caught.value) and caught.value.__cause__ is None


@pytest.mark.usefixtures("released")
@pytest.mark.parametrize("level", list(PermitLevel))
def test_each_permit_level_allows_only_its_orders(options: dict[str, Any], fake: Fake, level: PermitLevel) -> None:
    """read는 아무것도, sell은 매도와 취소만, ask와 run은 모두 보낸다.

    @doc: knowledge/semantic/design/Connectors.md#566-주문의-자물쇠
    """
    allowed = {"read": set(), "sell": {"sell", "cancel"}}.get(level, set(ACTIONS))
    for name, action in ACTIONS.items():
        options["order_journal_path"].unlink(missing_ok=True)
        broker = KisLiveBroker(**options | {"order_permit": lambda: level})
        before = len(fake.orders_sent())
        if name in allowed:
            action(broker)
        else:
            with pytest.raises(LiveOrderRefusedError):
                action(broker)
        assert len(fake.orders_sent()) - before == (name in allowed), name


@pytest.mark.usefixtures("released")
def test_the_permit_is_asked_again_for_every_order(options: dict[str, Any], fake: Fake) -> None:
    """한 연결에서도 주문마다 묻는다. 거두면 다음 주문부터 나가지 않는다.

    @doc: knowledge/semantic/design/Connectors.md#566-주문의-자물쇠
    """
    levels = ["run"]
    broker = KisLiveBroker(**options | {"order_permit": lambda: levels[0]})
    broker.place_order(_request(OrderSide.BUY, "first"))
    levels[0] = "read"
    with pytest.raises(LiveOrderRefusedError):
        broker.place_order(_request(OrderSide.SELL, "second"))
    assert [r.headers["tr_id"] for r in fake.orders_sent()] == [BUY_ID]


@pytest.mark.parametrize("action", ACTIONS)
@pytest.mark.parametrize("closing", ["상수", "허가"])
def test_the_lock_is_checked_right_before_sending(
    options: dict[str, Any], fake: Fake, monkeypatch: pytest.MonkeyPatch, action: str, closing: str
) -> None:
    """토큰을 받는 사이에 잠기면 주문은 나가지 않고 주문 기록도 쓰지 않는다.

    @doc: knowledge/semantic/design/Connectors.md#566-주문의-자물쇠
    """
    monkeypatch.setattr(CONSTANT, True)
    levels = ["run"]

    def close(request: HttpRequest) -> None:
        if closing == "상수":
            monkeypatch.setattr(CONSTANT, False)
        else:
            levels[0] = "read"

    fake.before = close
    # 취소는 토큰 뒤에 조회를 거치므로 표에서 먼저 걸릴 수 있다(KisBrokerError).
    with pytest.raises((LiveOrderRefusedError, KisBrokerError)):
        ACTIONS[action](KisLiveBroker(**options | {"order_permit": lambda: levels[0]}))
    assert fake.requests and fake.orders_sent() == []
    assert not options["order_journal_path"].exists()


@pytest.mark.parametrize("place", ["간격", "다시 보내기"])
def test_waiting_does_not_carry_an_old_answer(
    options: dict[str, Any], fake: Fake, monkeypatch: pytest.MonkeyPatch, place: str
) -> None:
    """호출 간격이나 한도 초과 뒤의 기다림 사이에 잠기면 그 뒤로는 보내지 않는다.

    @doc: knowledge/semantic/design/Connectors.md#566-주문의-자물쇠
    """
    monkeypatch.setattr(CONSTANT, True)
    waited: list[float] = []

    def sleep(seconds: float) -> None:
        waited.append(seconds)
        # 한도 초과 뒤에는 1초를 기다린다. 호출 간격은 그보다 짧다.
        if place == "간격" or seconds == 1.0:
            monkeypatch.setattr(CONSTANT, False)

    broker = KisLiveBroker(**options | {"sleep": sleep})
    if place == "간격":
        broker.get_day_orders(NOW.date())
        monkeypatch.setattr(CONSTANT, True)
    else:
        limited = _answer({"rt_cd": "1", "msg_cd": "EGW00201"}, status=500)
        fake.before = lambda request: limited if "tr_id" in request.headers else None
    with pytest.raises(LiveOrderRefusedError):
        broker.place_order(_request(OrderSide.BUY))
    assert waited and len(fake.orders_sent()) == (0 if place == "간격" else 1)


def test_orders_cannot_go_around_the_lock(options: dict[str, Any], fake: Fake, monkeypatch: pytest.MonkeyPatch) -> None:
    """공개 메서드를 거치지 않고 연결을 바로 써도, 표를 넓혀도 잠겨 있으면 나가지 않는다.

    @doc: knowledge/semantic/design/Connectors.md#566-주문의-자물쇠
    """
    broker = KisLiveBroker(**options)
    session = broker._session
    for table in (session._allowed, LIVE_ACCOUNT_QUERIES | LIVE_ORDER_CALLS):
        session._allowed = table
        for method, tr_id, path in LIVE_ORDER_CALLS:
            with pytest.raises(KisBrokerError):
                broker._call(tr_id, path, method=method, body={})
            with pytest.raises(LiveOrderRefusedError):
                session._exchange(HttpRequest(method=method, url=LIVE + path, headers={"tr_id": tr_id}, body=b"{}"), "x")
    assert fake.requests == []
    # 상수를 풀어도 허가가 없으면 보내기 바로 앞에서 막힌다.
    monkeypatch.setattr(CONSTANT, True)
    bare = KisLiveBroker(**options | {"order_permit": None})
    for method, tr_id, path in LIVE_ORDER_CALLS:
        with pytest.raises(LiveOrderRefusedError):
            bare._call(tr_id, path, method=method, body={})
    assert fake.orders_sent() == []


@pytest.mark.usefixtures("released")
def test_a_released_connection_sends_only_the_tables(options: dict[str, Any], fake: Fake) -> None:
    """상수가 풀려도 표에 없는 코드, 모의 코드, 짝이 틀린 경로, 다른 방법은 보내지 않는다. 모의는 실전 코드를 보내지 않는다.

    @doc: knowledge/semantic/design/Connectors.md#562-조회와-주문의-표
    """
    broker = KisLiveBroker(**options)
    wrong = [
        *PAPER_CALLS,
        ("POST", BUY_ID, CANCEL_PATH),
        ("GET", BUY_ID, ORDER_PATH),
        ("POST", BUY_ID, ORDER_PATH + "/"),
        ("POST", BUY_ID.lower(), ORDER_PATH),
        ("POST", BUY_ID, "/uapi/domestic-stock/v1/trading/order-credit"),
        ("POST", BUY_ID[:4] + "0802U", ORDER_PATH),
    ]
    for method, tr_id, path in wrong:
        with pytest.raises(KisBrokerError) as caught:
            broker._call(tr_id, path, method=method, body={})
        assert caught.value.code == "not_allowed"
        with pytest.raises(LiveOrderRefusedError):
            broker._session._exchange(HttpRequest(method=method, url=LIVE + path, headers={"tr_id": tr_id}), "x")
    paper = KisPaperBroker(**{name: value for name, value in options.items() if name not in ("allow_live", "order_permit")})
    for method, tr_id, path in LIVE_ORDER_CALLS:
        with pytest.raises(KisBrokerError) as caught:
            paper._call(tr_id, path, method=method, body={})
        assert caught.value.code == "not_allowed"
    assert fake.requests == []


@pytest.mark.usefixtures("released")
def test_a_released_connection_sends_only_to_the_live_server(options: dict[str, Any], fake: Fake) -> None:
    """상수와 허가가 맞아도 주소가 정해진 실전 서버의 것과 글자까지 같지 않으면 조회도 주문도 토큰 발급도 나가지 않는다.

    @doc: knowledge/semantic/design/Connectors.md#566-주문의-자물쇠
    """
    session = KisLiveBroker(**options)._session
    host = LIVE.removeprefix("https://")
    name, port = host.split(":")
    homes = [
        KisEnvironment.PAPER.domain,
        "https://elsewhere.example",
        f"http://{host}",
        f"https://{name}",
        f"https://{name}:443",
        f"https://{name}.:{port}",
        f"https://{name}.elsewhere.example:{port}",
        f"{LIVE}0",
        f"{LIVE}@elsewhere.example",
        f"https://elsewhere.example@{host}",
        f"https://elsewhere.example?{LIVE}",
        LIVE.upper(),
        f" {LIVE}",
        f"{LIVE}/..",
        f"{LIVE}/",
        "",
    ]
    calls = [*sorted(LIVE_ACCOUNT_QUERIES | LIVE_ORDER_CALLS), ("POST", None, "/oauth2/tokenP")]
    for method, tr_id, path in calls:
        headers = {} if tr_id is None else {"tr_id": tr_id}
        urls = [home + path for home in homes]
        urls += [LIVE + path + end for end in ("/", "#x", ";x", "\n", "/../x")]
        urls += [LIVE + path + "?a=1"] if method == "POST" else []
        for url in urls:
            with pytest.raises(LiveOrderRefusedError):
                session._exchange(HttpRequest(method=method, url=url, headers=headers), "x")
    assert fake.requests == []
    # 정해진 주소면 나간다. 조회에는 인자가 붙는다.
    for method, tr_id, path in calls:
        headers = {} if tr_id is None else {"tr_id": tr_id}
        end = "?a=1" if method == "GET" else ""
        session._before_send(HttpRequest(method=method, url=LIVE + path + end, headers=headers))


@pytest.mark.usefixtures("released")
def test_released_orders_match_the_table(options: dict[str, Any], fake: Fake) -> None:
    """나간 주문과 취소가 표와 정확히 같고 실전 주소로 간다. 조회의 표에는 주문이 없다.

    @doc: knowledge/semantic/design/Connectors.md#562-조회와-주문의-표
    """
    broker = KisLiveBroker(**options)
    broker.place_order(_request(OrderSide.BUY, "b"))
    broker.place_order(_request(OrderSide.SELL, "s"))
    assert broker.cancel_order(ORDER_ID).status is OrderStatus.PENDING
    sent = {(r.method, r.headers["tr_id"], urlsplit(r.url).path) for r in fake.orders_sent()}
    assert sent == LIVE_ORDER_CALLS and len(fake.orders_sent()) == 3
    assert all(r.url.startswith(LIVE + "/") and "hashkey" not in r.headers for r in fake.requests)
    assert all(method == "GET" for method, _, _ in LIVE_ACCOUNT_QUERIES)


@pytest.mark.usefixtures("released")
def test_other_locks_stay(options: dict[str, Any], fake: Fake) -> None:
    """상수가 풀려도 allow_live가 거짓이거나 주문 기록의 자리가 없으면 보내지 않는다.

    @doc: knowledge/semantic/design/Connectors.md#566-주문의-자물쇠
    """
    for action in ACTIONS.values():
        with pytest.raises(LiveTradingDisabledError):
            action(KisLiveBroker(**options | {"allow_live": False}))
        with pytest.raises(LiveOrderRefusedError):
            action(KisLiveBroker(**options | {"order_journal_path": None}))
    assert fake.requests == []


@pytest.mark.usefixtures("released")
@pytest.mark.parametrize("exchange", ["NXT", "SOR", "", None])
def test_only_our_orders_and_krx_orders_are_cancelled(options: dict[str, Any], fake: Fake, exchange: str | None) -> None:
    """앱에서 낸 주문이 KRX의 것인지 모르면 취소하지 않는다. 우리가 낸 주문은 KRX의 것이다.

    @doc: knowledge/semantic/design/Connectors.md#565-실전의-주문과-취소
    """
    for row in fake.orders["output1"]:
        row["excg_id_dvsn_Cd"] = exchange
    broker = KisLiveBroker(**options)
    with pytest.raises(UnsupportedOrderError):
        broker.cancel_order(ORDER_ID)
    assert fake.orders_sent() == []
    broker.place_order(_request(OrderSide.BUY))
    broker.cancel_order(ORDER_ID)
    body = json.loads(fake.orders_sent()[-1].body or b"")
    assert (body["ORGN_ODNO"], body["EXCG_ID_DVSN_CD"], body["RVSE_CNCL_DVSN_CD"]) == (ORDER_ID, "KRX", "02")


@pytest.mark.usefixtures("released")
@pytest.mark.parametrize("problem", ["timeout", "http", "no number"])
def test_an_order_without_a_clear_answer_is_sent_once(options: dict[str, Any], fake: Fake, problem: str) -> None:
    """답이 없거나 알아볼 수 없으면 모름이고 다시 보내지 않는다.

    @doc: knowledge/semantic/design/Connectors.md#565-실전의-주문과-취소
    """

    def answer(request: HttpRequest) -> HttpResponse | None:
        if "tr_id" not in request.headers:
            return None
        if problem == "timeout":
            raise TimeoutError
        if problem == "http":
            return _answer(_fixture("order_cash.json"), status=500)
        return _answer({"rt_cd": "0", "output": {}})

    fake.before = answer
    with pytest.raises(KisBrokerError):
        KisLiveBroker(**options).place_order(_request(OrderSide.BUY))
    assert len(fake.orders_sent()) == 1 and not options["order_journal_path"].exists()
