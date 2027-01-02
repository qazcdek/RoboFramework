"""한국투자증권 연결이 허용 표의 요청만 보내는지, 실전 주문 코드가 저장소에 없는지 검증한다.

실제 한투는 부르지 않는다. 키는 가짜다.

@doc: knowledge/semantic/design/Connectors.md#7-테스트
"""

import ast
import contextlib
import json
import re
import subprocess
from collections import Counter
from datetime import date, datetime
from pathlib import Path
from urllib.parse import urlsplit

import pytest

from roboframework.broker.kis import PAPER_CALLS
from roboframework.broker.kis_live import LIVE_ACCOUNT_QUERIES, LIVE_ORDER_CALLS
from roboframework.broker.kis_us import US_PAPER_QUERIES
from roboframework.market import AssetClass, BarInterval, Instrument, Market
from roboframework.marketdata import MarketDataError, UnsupportedRequestError
from roboframework.marketdata.http import HttpRequest, HttpResponse
from roboframework.marketdata.kis import (
    MARKET_QUERIES,
    KisEnvironment,
    KisIndex,
    KisIndexSeries,
    KisMarketDataSource,
    KisMasterFile,
    KisSession,
)
from roboframework.marketdata.kis_realtime import RealtimeChannel

ROOT = Path(__file__).resolve().parents[4]
KST = Market.KR.timezone
SAMSUNG = Instrument(market=Market.KR, symbol="005930", asset_class=AssetClass.STOCK)
KODEX200 = Instrument(market=Market.KR, symbol="069500", asset_class=AssetClass.ETF)
DAY = date(2026, 12, 15)
START, END = datetime(2026, 12, 15, tzinfo=KST), datetime(2026, 12, 16, tzinfo=KST)
DAILY = ("GET", "FHKST03010100", "/uapi/domestic-stock/v1/quotations/inquire-daily-itemchartprice")

# 공개 메서드마다의 부르기. HTTP를 부르지 않는 속성은 뺀다.
FLOW = ((SAMSUNG, DAY, DAY), {"last_trading_day": None})
CALLS: dict[str, tuple[tuple[object, ...], dict[str, object]]] = {
    "get_bars": ((SAMSUNG, BarInterval.MINUTE_1, START, END), {}),
    "get_daily_records": ((SAMSUNG, START, END), {}),
    "get_raw_daily_records": ((SAMSUNG, START, END), {}),
    "get_security_group": ((SAMSUNG,), {}),
    "get_trading_status": ((SAMSUNG,), {}),
    "get_dividends": ((SAMSUNG, DAY, DAY), {}),
    "get_investor_trades": FLOW,
    "get_short_sales": FLOW,
    "get_credit_balances": FLOW,
    "get_loan_trades": FLOW,
    "get_etf_components": ((KODEX200,), {}),
    "get_index_closes": ((KisIndexSeries.KOSPI, DAY, DAY), {}),
    "get_kospi_closes": ((DAY, DAY), {}),
    "get_kospi200_closes": ((DAY, DAY), {}),
    "get_cd91_rates": ((DAY, DAY), {}),
    "list_instruments": ((Market.KR,), {}),
    "get_instrument": ((Market.KR, "005930"), {}),
    "list_index_members": ((KisIndex.KOSPI200,), {}),
    "download_master": ((next(iter(KisMasterFile)),), {}),
}
NOT_CALLS = {"environment", "markets", "intervals"}


class Recorder:
    """토큰을 주고 나머지에는 빈 성공 답을 주며 요청을 적는 가짜 HTTP.

    @doc: knowledge/semantic/design/Connectors.md#7-테스트
    """

    def __init__(self) -> None:
        self.requests: list[HttpRequest] = []

    def __call__(self, request: HttpRequest) -> HttpResponse:
        self.requests.append(request)
        payload: dict[str, object] = {"rt_cd": "0", "output": {"tr_stop_yn": "N"}, "output1": {}, "output2": []}
        if urlsplit(request.url).path == "/oauth2/tokenP":
            payload = {
                "access_token": "TOKEN-1",
                "access_token_token_expired": "2026-12-17 09:00:00",
                "token_type": "Bearer",
                "expires_in": 86400,
            }
        return HttpResponse(status=200, body=json.dumps(payload).encode())


def _options(tmp_path: Path, http: Recorder) -> dict[str, object]:
    return {
        "app_key": "PSappkeyEXAMPLE0000000000000000000000",
        "app_secret": "appsecretEXAMPLE+/0000000000000000000000000000",
        "token_path": tmp_path / "token.json",
        "http": http,
        "clock": lambda: datetime(2026, 12, 16, 9, 0, tzinfo=KST),
        "monotonic": lambda: 0.0,
        "sleep": lambda seconds: None,
    }


def test_every_public_method_sends_only_listed_queries_and_the_list_has_no_extra(tmp_path: Path) -> None:
    """공개 메서드를 모두 불러 나간 (방법, 거래 ID, 경로)가 허용 표와 정확히 같다.

    @doc: knowledge/semantic/design/Connectors.md#612-http와-호출-간격
    """
    public = {name for name in dir(KisMarketDataSource) if not name.startswith("_")}
    assert public == set(CALLS) | NOT_CALLS, "새 공개 메서드를 이 시험의 CALLS에 더한다"
    http = Recorder()
    source = KisMarketDataSource(**_options(tmp_path, http))  # type: ignore[arg-type]
    for name, (args, kwargs) in CALLS.items():
        before = len(http.requests)
        try:
            getattr(source, name)(*args, **kwargs)
        except UnsupportedRequestError as error:
            pytest.fail(f"{name}: {error}")
        except MarketDataError:
            pass  # 빈 답을 읽지 못한 것이다. 보낸 요청만 본다.
        assert len(http.requests) > before, name
    sent, others = set(), set()
    for request in http.requests:
        url = urlsplit(request.url)
        if "tr_id" in request.headers:
            assert url.hostname == "openapi.koreainvestment.com"
            sent.add((request.method, request.headers["tr_id"], url.path))
        else:
            others.add((request.method, url.hostname, url.path.rsplit("/", 1)[0]))
    assert sent == MARKET_QUERIES
    assert others == {
        ("POST", "openapi.koreainvestment.com", "/oauth2"),
        ("GET", "new.real.download.dws.co.kr", "/common/master"),
    }


@pytest.mark.parametrize("environment", list(KisEnvironment))
@pytest.mark.parametrize(
    ("method", "tr_id", "path"),
    [
        ("POST", "VTTC0012U", "/uapi/domestic-stock/v1/trading/order-cash"),
        ("GET", "VTTC8434R", "/uapi/domestic-stock/v1/trading/inquire-balance"),
        ("POST", DAILY[1], DAILY[2]),
        ("GET", DAILY[1], "/uapi/domestic-stock/v1/trading/order-cash"),
        ("GET", DAILY[1], "/uapi/domestic-stock/v1/quotations/search-stock-info"),
        ("GET", DAILY[1], DAILY[2] + "/../../trading/order-cash"),
        ("GET", DAILY[1], DAILY[2] + "?x=1"),
        ("GET", DAILY[1].lower(), DAILY[2]),
        ("GET", "FHKST01010100", "/uapi/domestic-stock/v1/quotations/inquire-price"),
        ("POST", "", "/oauth2/tokenP"),
    ],
)
def test_unlisted_requests_end_before_any_http(
    tmp_path: Path, environment: KisEnvironment, method: str, tr_id: str, path: str
) -> None:
    """표에 없는 코드, 짝이 틀린 경로, POST는 토큰도 받지 않고 끝난다.

    @doc: knowledge/semantic/design/Connectors.md#612-http와-호출-간격
    """
    http = Recorder()
    session = KisSession(environment=environment, **_options(tmp_path, http))  # type: ignore[arg-type]
    with pytest.raises(UnsupportedRequestError) as caught:
        session.call(tr_id, path, method=method)
    assert caught.value.code == "not_allowed"
    assert http.requests == [] and not (tmp_path / "token.json").exists()
    session.call(DAILY[1], DAILY[2])
    assert len(http.requests) == 2


def test_a_live_session_cannot_be_widened(tmp_path: Path) -> None:
    """실전 연결에는 시세 표를 벗어난 줄을 넘길 수 없고, 줄이는 것은 된다.

    @doc: knowledge/semantic/design/Connectors.md#612-http와-호출-간격
    """
    options = _options(tmp_path, Recorder())
    for extra in PAPER_CALLS | LIVE_ORDER_CALLS:
        with pytest.raises(ValueError):
            KisSession(environment=KisEnvironment.LIVE, allowed=MARKET_QUERIES | {extra}, **options)  # type: ignore[arg-type]
    narrow = KisSession(environment=KisEnvironment.LIVE, allowed={DAILY}, **options)  # type: ignore[arg-type]
    narrow.call(DAILY[1], DAILY[2])
    with pytest.raises(UnsupportedRequestError):
        narrow.call("CTPF1002R", "/uapi/domestic-stock/v1/quotations/search-stock-info")


def test_a_live_session_checks_the_market_table_again_on_every_call(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """만든 뒤에 표를 바꾸고 주문의 상수를 풀어도 시세의 실전 연결은 시세 표 밖의 요청을 보내지 않는다.

    @doc: knowledge/semantic/design/Connectors.md#612-http와-호출-간격
    """
    http = Recorder()
    session = KisSession(environment=KisEnvironment.LIVE, **_options(tmp_path, http))  # type: ignore[arg-type]
    monkeypatch.setattr("roboframework.trading.live_release.LIVE_ORDERS_RELEASED", True)
    session._allowed = MARKET_QUERIES | PAPER_CALLS | LIVE_ORDER_CALLS
    for method, tr_id, path in PAPER_CALLS | LIVE_ORDER_CALLS:
        with pytest.raises(UnsupportedRequestError) as caught:
            session.call(tr_id, path, method=method)
        assert caught.value.code == "not_allowed"
    assert http.requests == []


def _direct_requests(environment: KisEnvironment) -> list[HttpRequest]:
    """call을 거치지 않고 지어낸, 실전으로 나가면 안 되는 요청들."""
    live = KisEnvironment.LIVE.domain
    made = [
        HttpRequest(method=method, url=live + path, headers={"tr_id": tr_id}, body=b"{}")
        for method, tr_id, path in LIVE_ORDER_CALLS
    ]
    (_, buy, order) = next(call for call in LIVE_ORDER_CALLS if call[1].endswith("0012U"))
    for method, url in (
        ("post", live + order),
        ("PUT", live + order),
        ("POST", live.upper() + order),
        ("POST", live.replace(":9443", "") + order),
        ("POST", live.replace(":9443", ".:9443") + order),
        ("POST", KisEnvironment.PAPER.domain + "@" + live.removeprefix("https://") + order),
        ("POST", live + "/oauth2/tokenP/../.." + order),
        ("POST", live + "/oauth2/tokenP?x=" + order),
        ("POST", "https://elsewhere.example" + order),
    ):
        made.append(HttpRequest(method=method, url=url, headers={"tr_id": buy}, body=b"{}"))
    if environment is KisEnvironment.PAPER:
        made.append(HttpRequest(method="POST", url=live + "/oauth2/tokenP", body=b"{}"))
    return made


@pytest.mark.parametrize("environment", list(KisEnvironment))
@pytest.mark.parametrize("released", [False, True])
def test_a_made_up_live_order_is_stopped_right_before_sending(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, environment: KisEnvironment, released: bool
) -> None:
    """시세와 모의의 연결에 지어낸 실전 주문을 바로 넘겨도, 주문의 상수가 풀려도 나가지 않는다.

    @doc: knowledge/semantic/design/Connectors.md#612-http와-호출-간격
    @doc: knowledge/semantic/design/Connectors.md#566-주문의-자물쇠
    """
    monkeypatch.setattr("roboframework.trading.live_release.LIVE_ORDERS_RELEASED", released)
    http = Recorder()
    allowed = PAPER_CALLS if environment is KisEnvironment.PAPER else MARKET_QUERIES
    session = KisSession(environment=environment, allowed=allowed, **_options(tmp_path, http))  # type: ignore[arg-type]
    for request in _direct_requests(environment):
        with pytest.raises(UnsupportedRequestError) as caught:
            session._exchange(request, "x")
        assert caught.value.code == "not_allowed"
    assert http.requests == []


@pytest.mark.parametrize("environment", list(KisEnvironment))
def test_queries_go_only_to_the_own_server(tmp_path: Path, environment: KisEnvironment) -> None:
    """조회도 주소가 자기 환경의 정해진 서버가 아니면 나가지 않는다.

    @doc: knowledge/semantic/design/Connectors.md#612-http와-호출-간격
    """
    http = Recorder()
    is_paper = environment is KisEnvironment.PAPER
    allowed = PAPER_CALLS if is_paper else MARKET_QUERIES
    session = KisSession(environment=environment, allowed=allowed, **_options(tmp_path, http))  # type: ignore[arg-type]
    home = environment.domain
    host = home.removeprefix("https://")
    name, port = host.split(":")
    (other,) = (each.domain for each in KisEnvironment if each is not environment)
    _, tr_id, path = min(call for call in allowed if call[0] == "GET")
    for wrong in (
        other,
        "https://elsewhere.example",
        f"http://{host}",
        f"https://{name}",
        f"https://{name}.:{port}",
        f"{home}0",
        f"{home}@elsewhere.example",
        f"https://elsewhere.example@{host}",
        f"https://elsewhere.example?{home}",
        home.upper(),
        f" {home}",
        "",
    ):
        with pytest.raises(UnsupportedRequestError) as caught:
            session._exchange(HttpRequest(method="GET", url=f"{wrong}{path}?a=1", headers={"tr_id": tr_id}), "x")
        assert caught.value.code == "not_allowed"
    assert http.requests == []
    session._exchange(HttpRequest(method="GET", url=f"{home}{path}?a=1", headers={"tr_id": tr_id}), "x")
    assert len(http.requests) == 1


def test_normal_posts_still_go(tmp_path: Path) -> None:
    """토큰 발급과 모의의 주문은 그대로 나간다.

    @doc: knowledge/semantic/design/Connectors.md#612-http와-호출-간격
    """
    for environment in KisEnvironment:
        http = Recorder()
        is_paper = environment is KisEnvironment.PAPER
        allowed = PAPER_CALLS if is_paper else MARKET_QUERIES
        options = _options(tmp_path / environment, http)
        session = KisSession(environment=environment, allowed=allowed, **options)  # type: ignore[arg-type]
        calls = PAPER_CALLS if is_paper else {DAILY}
        for method, tr_id, path in sorted(calls):
            session.call(tr_id, path, method=method)
        assert http.requests[0].method == "POST" and http.requests[0].url == environment.domain + "/oauth2/tokenP"
        assert len(http.requests) == 1 + len(calls)


def test_every_post_to_kis_is_known() -> None:
    """src에서 한국투자증권에 POST하는 자리는 토큰, 접속키, 모의와 실전의 주문뿐이다. 새로 더하면 _before_send를 함께 본다.

    @doc: knowledge/semantic/design/Connectors.md#612-http와-호출-간격
    """
    root = ROOT / "src" / "roboframework"
    posts = {}
    for path in _source_files():
        text = path.read_text(encoding="utf-8")
        if re.search(r"koreainvestment|\bKisSession\b|\bKisAccount\b|\bKisEnvironment\b", text):
            # call의 method 검사(in ("GET", "POST"))도 센다.
            count = sum(isinstance(n, ast.Constant) and n.value == "POST" for n in ast.walk(ast.parse(text)))
            if count:
                posts[path.relative_to(root).as_posix()] = count
    assert posts == {
        "marketdata/kis.py": 2,  # call의 검사, 토큰
        "marketdata/kis_realtime.py": 1,  # 접속키. KisSession을 거치지 않는다
        "broker/kis_orders.py": 5,  # 주문의 표 셋, 매수·매도, 취소
        "broker/kis_live.py": 1,  # 토큰을 가려내는 검사
        "broker/kis_us.py": 1,  # 모의 토큰을 가려내는 검사
    }


def test_tables_are_queries_and_paper_calls() -> None:
    """시세 표는 GET뿐이고 계좌 경로가 없으며, 모의 표는 모의 거래 코드뿐이고 둘은 겹치지 않는다.

    @doc: knowledge/semantic/design/Connectors.md#552-모의만-부르기
    """
    assert len(MARKET_QUERIES) == 11 and len(PAPER_CALLS) == 6
    assert all(method == "GET" and "/trading/" not in path for method, _, path in MARKET_QUERIES)
    assert all(tr_id.startswith("V") for _, tr_id, _ in PAPER_CALLS)
    assert {tr_id for method, tr_id, _ in PAPER_CALLS if method == "POST"} == {"VTTC0011U", "VTTC0012U", "VTTC0013U"}
    assert not MARKET_QUERIES & PAPER_CALLS
    assert US_PAPER_QUERIES == {("GET", "VTTS3012R", "/uapi/overseas-stock/v1/trading/inquire-balance")}
    assert not US_PAPER_QUERIES & (MARKET_QUERIES | PAPER_CALLS | LIVE_ACCOUNT_QUERIES | LIVE_ORDER_CALLS)


def _source_files() -> list[Path]:
    return sorted((ROOT / "src").rglob("*.py"))


def test_every_kis_code_and_path_in_src_is_listed() -> None:
    """src의 모든 한국투자증권 거래 ID와 경로가 표에 있고, 연결을 만들거나 부르는 자리가 정해져 있다.

    @doc: knowledge/semantic/design/Connectors.md#612-http와-호출-간격
    """
    table = MARKET_QUERIES | PAPER_CALLS | US_PAPER_QUERIES | LIVE_ACCOUNT_QUERIES | LIVE_ORDER_CALLS
    codes = {tr_id for _, tr_id, _ in table} | {str(channel) for channel in RealtimeChannel}
    paths = {path for _, _, path in table} | {"/oauth2/tokenP", "/oauth2/Approval"}
    # kis_flows의 _BASE처럼 '/'로 끝나는 앞부분은 표의 경로를 만드는 데 쓴다.
    found_codes, users, live_account, widened = set(), set(), set(), set()
    recoverable_paper_queries = set()
    for path in _source_files():
        text = path.read_text(encoding="utf-8")
        name = path.relative_to(ROOT / "src" / "roboframework").as_posix()
        found_codes |= set(re.findall(r"\b(?:FH|HH|CT|TT|JT|VT|ST|OT|H0)[A-Z]{2}[A-Z0-9]{3,9}[0-9][A-Z0-9]?\b", text))
        for found in re.findall(r"/(?:uapi|oauth2)/[\w/\-]+", text):
            assert found in paths or (found.endswith("/") and any(p.startswith(found) for p in paths)), (name, found)
        if re.search(r"\bKisSession\b|_session\.call\b", text):
            users.add(name)
        if "TTTC" in text:
            live_account.add(name)
        if "_live_queries" in text:
            widened.add(name)
        if "_recoverable_paper_queries" in text:
            recoverable_paper_queries.add(name)
    assert found_codes == codes
    assert users == {
        "marketdata/kis.py", "broker/kis_account.py", "broker/kis.py", "broker/kis_live.py", "broker/kis_us.py",
    }
    assert recoverable_paper_queries == {"marketdata/kis.py", "broker/kis.py", "broker/kis_us.py"}
    # 실전 계좌의 거래 코드와, 실전 연결의 표를 바꾸는 자리는 실전 계좌의 모듈 하나뿐이다.
    assert live_account == {"broker/kis_live.py"}
    assert widened == {"marketdata/kis.py", "broker/kis_live.py"}


def _kis_reach(text: str) -> Counter[str]:
    """모듈이 한국투자증권에 닿는 자리: 적은 주소, 환경의 domain, 연결의 http와 그 안쪽."""
    found: Counter[str] = Counter()
    for node in ast.walk(ast.parse(text)):
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and "koreainvestment" in node.value.lower():
            found["address"] += 1
        elif isinstance(node, ast.Attribute):
            own = isinstance(node.value, ast.Name) and node.value.id == "self"
            if node.attr in ("domain", "http") or (node.attr in ("_http", "_exchange") and not own):
                found[node.attr] += 1
        elif (isinstance(node, ast.Name) and node.id in ("_DOMAINS", "_WEBSOCKET_URLS")) or (
            isinstance(node, ast.alias) and node.name in ("_DOMAINS", "_WEBSOCKET_URLS")
        ):
            found["address table"] += 1
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "getattr":
            names = {arg.value for arg in node.args if isinstance(arg, ast.Constant)}
            found.update(f"getattr {name}" for name in names & {"domain", "http", "_http", "_exchange"})
    return found


def test_only_known_places_reach_kis() -> None:
    """주소를 적은 모듈과 domain·http를 쓰는 자리가 정한 곳뿐이다. 거래 코드를 이어 만든 주문도 여기서 걸린다.

    @doc: knowledge/semantic/design/Connectors.md#612-http와-호출-간격
    """
    hidden_order = (
        "def buy(source, body):\n"
        "    url = source.environment.domain + '/uapi/domestic-stock/v1/' + 'trading/order' + '-cash'\n"
        "    return source._session.http(HttpRequest(method='POST', url=url, headers={'tr_id': 'TT' + 'TC0012U'}))\n"
    )
    assert _kis_reach(hidden_order) == {"domain": 1, "http": 1}
    assert _kis_reach("url = f'https://openapi.koreainvestment.com:9443{path}'") == {"address": 1}
    assert _kis_reach("getattr(env, 'domain'); session._http(r)") == {"getattr domain": 1, "_http": 1}

    root = ROOT / "src" / "roboframework"
    reach = {
        path.relative_to(root).as_posix(): dict(found)
        for path in _source_files()
        if (found := _kis_reach(path.read_text(encoding="utf-8")))
    }
    # 자리를 더하면 그것이 주문을 보낼 수 없는지 보고 이 표와 6.1.2를 함께 고친다.
    assert reach == {
        "broker/kis_live.py": {"domain": 1},  # 보내기 앞에 주소를 견주는 데만 쓴다
        "broker/kis_us.py": {"domain": 1},  # 모의 토큰 발급 주소를 견주는 데만 쓴다
        "marketdata/kis.py": {"address": 2, "address table": 2, "domain": 4, "http": 1},
        "marketdata/kis_realtime.py": {"address": 2, "address table": 2, "domain": 1},
    }


# 공식 API 목록의 실전 주문·정정·취소·예약 코드(국내, 해외, 채권, 선물옵션)의 꼴. 모의 코드는 V로 시작한다.
_LIVE_ORDER_CODE = re.compile(r"[TJCSO]T[A-Z]{2}[0-9]{4}U|(?<!V)TTC[0-9]{4}U")
# 실전 주문 코드를 둘 수 있는 하나뿐인 모듈.
_LIVE_ORDER_MODULE = "src/roboframework/broker/kis_live.py"


def _has_live_order_code(text: str) -> bool:
    return _LIVE_ORDER_CODE.search(text) is not None


def test_live_order_codes_are_in_one_module_only() -> None:
    """실전 주문·정정·취소 코드는 정한 한 모듈에만 있다. 문서와 reference/는 뺀다.

    @doc: knowledge/semantic/design/Connectors.md#612-http와-호출-간격
    """
    # 이 파일도 훑으므로 보기의 코드는 나눠 적는다.
    for head, number in (("TTTC", "0012"), ("TTTC", "0013"), ("TTTT", "1002"), ("CTSC", "0008"), ("STTN", "1101"), ("OTFM", "3001")):
        assert _has_live_order_code(f"{head}{number}U")
    assert not any(_has_live_order_code(tr_id) for _, tr_id, _ in MARKET_QUERIES | PAPER_CALLS)

    listed = subprocess.run(
        ["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard"],
        cwd=ROOT, capture_output=True, check=True,
    ).stdout.decode().split("\0")
    names = [
        name
        for name in listed
        if name and not name.startswith(("knowledge/", "reference/", "private/")) and not name.endswith(".md")
    ]
    assert "src/roboframework/broker/kis.py" in names
    holders = []
    for name in names:
        # 지운 파일, 폴더를 가리키는 링크, 글이 아닌 파일은 건너뛴다.
        with contextlib.suppress(OSError, UnicodeDecodeError):
            if _has_live_order_code((ROOT / name).read_text(encoding="utf-8")):
                holders.append(name)
    assert holders == [_LIVE_ORDER_MODULE]
    # 그 모듈의 주문 코드는 표의 셋뿐이고, 공식 문서의 번호와 같다.
    codes = _LIVE_ORDER_CODE.findall((ROOT / _LIVE_ORDER_MODULE).read_text(encoding="utf-8"))
    assert sorted(codes) == sorted(tr_id for _, tr_id, _ in LIVE_ORDER_CALLS)
    assert {(tr_id[4:], path.rsplit("/", 1)[-1]) for _, tr_id, path in LIVE_ORDER_CALLS} == {
        ("0011U", "order-cash"), ("0012U", "order-cash"), ("0013U", "order-rvsecncl")
    }
