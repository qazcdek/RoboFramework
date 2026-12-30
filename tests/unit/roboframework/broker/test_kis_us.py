"""한국투자증권 미국 모의 보유 조회 시험.

@doc: knowledge/semantic/design/Connectors.md#58-한국투자증권-미국-모의-보유-조회
"""

import json
import logging
from collections import deque
from datetime import UTC, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from urllib.parse import parse_qsl, urlsplit

import pytest

from roboframework.broker.kis_account import KisBrokerError
from roboframework.broker.kis_us import KisUsHolding, KisUsPaperHoldings
from roboframework.marketdata.http import HttpRequest, HttpResponse
from roboframework.marketdata.source import FailureKind, UnsupportedRequestError

_PAPER_HOST = "openapivts.koreainvestment.com:29443"
_PATH = "/uapi/overseas-stock/v1/trading/inquire-balance"
_EXCHANGES = ("NASD", "NYSE", "AMEX")
_APP_KEY = "test-us-paper-key"
_APP_SECRET = "test-us-paper-secret"
_ACCOUNT = "50012345"
_TOKEN = "test-us-paper-token"
_START = datetime(2027, 1, 4, 23, 0, tzinfo=timezone(timedelta(hours=9)))


def _json(payload: object, *, status: int = 200, continuation: str | None = None) -> HttpResponse:
    headers = {} if continuation is None else {"tr_cont": continuation}
    return HttpResponse(status=status, body=json.dumps(payload).encode(), headers=headers)


def _page(
    *rows: dict[str, str], continuation: str = "D", fk: str = "", nk: str = ""
) -> HttpResponse:
    return _json(
        {"rt_cd": "0", "output1": list(rows), "ctx_area_fk200": fk, "ctx_area_nk200": nk},
        continuation=continuation,
    )


def _row(symbol: str, exchange: str = "NASD", **changes: str) -> dict[str, str]:
    return {
        "cano": _ACCOUNT,
        "ovrs_pdno": symbol,
        "ovrs_item_name": f"{symbol} name",
        "ovrs_excg_cd": exchange,
        "tr_crcy_cd": "USD",
        "ovrs_cblc_qty": "1.25000",
        "ord_psbl_qty": "0",
        "pchs_avg_pric": "17.12345678",
        "now_pric2": "18.87654321",
        "ovrs_stck_evlu_amt": "23.5956790125",
    } | changes


class _PaperHttp:
    def __init__(self) -> None:
        self.now = _START
        self.waits: list[float] = []
        self.tokens: list[HttpRequest] = []
        self.token_response = _json(
            {"access_token": _TOKEN, "token_type": "Bearer", "expires_in": 86400},
        )
        self.reads: dict[str, list[tuple[HttpRequest, dict[str, str]]]] = {
            exchange: [] for exchange in _EXCHANGES
        }
        self.responses: dict[str, deque[HttpResponse | Exception]] = {
            exchange: deque([_page()]) for exchange in _EXCHANGES
        }

    def __call__(self, request: HttpRequest) -> HttpResponse:
        url = urlsplit(request.url)
        assert (url.scheme, url.netloc) == ("https", _PAPER_HOST)
        self.now += timedelta(seconds=1)
        if url.path == "/oauth2/tokenP":
            assert request.method == "POST"
            assert json.loads(request.body or b"") == {
                "grant_type": "client_credentials", "appkey": _APP_KEY, "appsecret": _APP_SECRET,
            }
            self.tokens.append(request)
            return self.token_response
        assert (request.method, url.path, request.headers["tr_id"]) == ("GET", _PATH, "VTTS3012R")
        assert request.body is None
        assert request.headers["authorization"] == f"Bearer {_TOKEN}"
        query = dict(parse_qsl(url.query, keep_blank_values=True))
        assert query["CANO"] == _ACCOUNT
        assert query["TR_CRCY_CD"] == "USD"
        exchange = query["OVRS_EXCG_CD"]
        self.reads[exchange].append((request, query))
        response = self.responses[exchange].popleft()
        if isinstance(response, Exception):
            raise response
        return response

    def options(self) -> dict[str, object]:
        return {
            "http": self,
            "call_interval": timedelta(0),
            "clock": lambda: self.now,
            "monotonic": lambda: 0.0,
            "sleep": self.waits.append,
        }

    def broker(self, tmp_path: Path, **overrides: object) -> KisUsPaperHoldings:
        options = self.options() | overrides
        return KisUsPaperHoldings(
            app_key=_APP_KEY,
            app_secret=_APP_SECRET,
            account_number=_ACCOUNT,
            token_path=tmp_path / "us-token.json",
            **options,  # type: ignore[arg-type]
        )


def test_paper_us_holdings_follow_each_exchange_and_keep_decimal_values(tmp_path: Path) -> None:
    """미국 거래소별 페이지를 모두 읽고 보유수량, USD 값, 조회 시각을 보존한다.

    @doc: knowledge/semantic/design/Connectors.md#58-한국투자증권-미국-모의-보유-조회
    """
    http = _PaperHttp()
    http.responses["NASD"] = deque([
        _page(_row("ZZZ"), continuation="F", fk="first-f", nk="first-n"),
        _page(
            _row("AAA", ovrs_item_name="", pchs_avg_pric="", now_pric2="0", ovrs_stck_evlu_amt=""),
            continuation="M", nk="second-n",
        ),
        _page(_row("SOLD", ovrs_cblc_qty="0.00000"), continuation="E"),
    ])
    http.responses["NYSE"] = deque([_page(_row("BBB", "NYSE"))])
    http.responses["AMEX"] = deque([_page(_row("CCC", "AMEX"), continuation="E")])
    snapshot = http.broker(tmp_path).read_snapshot()

    assert len(http.tokens) == 1
    assert snapshot.started_at == _START.astimezone(UTC)
    assert snapshot.finished_at == (_START + timedelta(seconds=6)).astimezone(UTC)
    assert snapshot.started_at.utcoffset() == snapshot.finished_at.utcoffset() == timedelta(0)
    assert [(p.exchange, p.symbol) for p in snapshot.positions] == [
        ("AMEX", "CCC"), ("NASD", "AAA"), ("NASD", "ZZZ"), ("NYSE", "BBB"),
    ]
    assert snapshot.positions[1] == KisUsHolding(
        symbol="AAA", name=None, exchange="NASD", quantity=Decimal("1.25000"),
        average_price_usd=None, price_usd=Decimal("0"), value_usd=None,
    )
    assert snapshot.positions[2] == KisUsHolding(
        symbol="ZZZ", name="ZZZ name", exchange="NASD", quantity=Decimal("1.25000"),
        average_price_usd=Decimal("17.12345678"), price_usd=Decimal("18.87654321"),
        value_usd=Decimal("23.5956790125"),
    )
    assert [len(http.reads[exchange]) for exchange in _EXCHANGES] == [3, 1, 1]
    assert all(not remaining for remaining in http.responses.values())
    for exchange in _EXCHANGES:
        request, query = http.reads[exchange][0]
        assert request.headers.get("tr_cont", "") == ""
        assert query["CTX_AREA_FK200"] == query["CTX_AREA_NK200"] == ""
    assert [
        (request.headers["tr_cont"], query["CTX_AREA_FK200"], query["CTX_AREA_NK200"])
        for request, query in http.reads["NASD"][1:]
    ] == [("N", "first-f", "first-n"), ("N", "", "second-n")]


def test_paper_us_holdings_accept_explicit_empty_pages_and_read_only_paper_env(tmp_path: Path) -> None:
    """명시적 빈 목록은 성공이고 모의 환경 변수와 조회용 토큰 경로를 쓴다.

    @doc: knowledge/semantic/design/Connectors.md#58-한국투자증권-미국-모의-보유-조회
    """
    http = _PaperHttp()
    values = {
        "KIS_PAPER_APP_KEY": _APP_KEY,
        "KIS_PAPER_APP_SECRET": _APP_SECRET,
        "KIS_PAPER_ACCOUNT_NO": f"{_ACCOUNT}-07",
    }
    token_path = tmp_path / "read-only" / "us-token.json"
    broker = KisUsPaperHoldings.from_env(
        token_path=token_path, lookup=values.__getitem__, **http.options(),
    )
    assert broker.read_snapshot().positions == ()
    assert token_path.is_file()
    assert [query["ACNT_PRDT_CD"] for calls in http.reads.values() for _, query in calls] == ["07"] * 3


@pytest.mark.parametrize(
    "payload",
    [
        _page(_row("AAA", "NYSE")),
        _page(_row("AAA", "TKSE")),
        _page(_row("AAA", tr_crcy_cd="JPY")),
        _page(_row("AAA", ovrs_cblc_qty="")),
        _page(_row("AAA", ovrs_cblc_qty="not-a-quantity")),
        _page(_row("AAA", pchs_avg_pric="NaN")),
        _page(_row("AAA", now_pric2="Infinity")),
        _page(_row("AAA", ovrs_stck_evlu_amt="not-a-value")),
    ],
    ids=["other-us-exchange", "other-country", "other-currency", "empty-quantity", "bad-quantity",
         "bad-average-price", "bad-current-price", "bad-market-value"],
)
def test_paper_us_holdings_reject_malformed_rows(tmp_path: Path, payload: HttpResponse) -> None:
    """행의 거래소, 통화 또는 숫자 계약이 어긋나면 전체 조회가 실패한다.

    @doc: knowledge/semantic/design/Connectors.md#58-한국투자증권-미국-모의-보유-조회
    """
    http = _PaperHttp()
    http.responses["NASD"] = deque([payload])
    with pytest.raises(KisBrokerError) as raised:
        http.broker(tmp_path).read_snapshot()
    assert raised.value.kind is FailureKind.MALFORMED
    assert len(http.reads["NASD"]) == 1
    assert not http.waits


@pytest.mark.parametrize(
    "pages",
    [
        [_json({"rt_cd": "0"}, continuation="E")],
        [_json({"rt_cd": "0", "output1": None}, continuation="E")],
        [_json({"rt_cd": "0", "output1": []})],
        [_page(continuation="U")],
        [_page(continuation="M", fk="a")],
        [_json({"rt_cd": "0", "output1": [], "ctx_area_nk200": "b"}, continuation="M")],
        [_page(continuation="F", fk="a", nk="b"), _page(continuation="M", fk="a", nk="b")],
        [_page(_row("AAA"), continuation="M", nk="page2"), _page(_row("AAA"))],
        [_page(continuation="M", nk=str(index)) for index in range(100)],
    ],
    ids=["missing-output", "null-output", "missing-header", "unknown-header", "empty-nk", "missing-fk",
         "repeated-cursor", "repeated-symbol", "too-many-pages"],
)
def test_paper_us_holdings_do_not_return_partial_pages(tmp_path: Path, pages: list[HttpResponse]) -> None:
    """누락·반복이 있거나 페이지 제한에 닿으면 불완전한 잔고를 돌려주지 않는다.

    @doc: knowledge/semantic/design/Connectors.md#58-한국투자증권-미국-모의-보유-조회
    """
    http = _PaperHttp()
    http.responses["NASD"] = deque(pages)
    with pytest.raises(KisBrokerError) as raised:
        http.broker(tmp_path).read_snapshot()
    assert raised.value.kind is FailureKind.MALFORMED
    assert len(http.reads["NASD"]) == len(pages)


def test_paper_us_holdings_stop_on_mid_page_error_without_revealing_secrets(
    tmp_path: Path, caplog: pytest.LogCaptureFixture,
) -> None:
    """중간 HTTP 오류는 부분 성공으로 바꾸지 않고 계좌·키·토큰을 감춘다.

    @doc: knowledge/semantic/design/Connectors.md#58-한국투자증권-미국-모의-보유-조회
    """
    http = _PaperHttp()
    fk, nk = "unique continuation token", "next-page-token"
    secrets = (_APP_KEY, _APP_SECRET, _ACCOUNT, _TOKEN, fk, nk)
    http.responses["NASD"] = deque([
        _page(_row("AAA"), continuation="M", fk=fk, nk=nk),
        _json({"rt_cd": "1", "msg_cd": "APBK1234", "msg1": " ".join(secrets)}, status=400),
    ])
    broker = http.broker(tmp_path)
    with caplog.at_level(logging.DEBUG), pytest.raises(KisBrokerError) as raised:
        broker.read_snapshot()

    assert raised.value.code == "APBK1234"
    assert len(http.reads["NASD"]) == 2
    assert not http.waits
    displayed = f"{broker!r} {raised.value!r} {caplog.text} {http.reads['NASD'][0][0]!r}"
    assert all(secret not in displayed for secret in secrets)


def test_paper_us_holdings_reject_a_prior_cursor_as_an_error_code(tmp_path: Path) -> None:
    """앞 페이지 키를 오류 코드에 반향해도 비밀을 노출하지 않는다.

    @doc: knowledge/semantic/design/Connectors.md#58-한국투자증권-미국-모의-보유-조회
    """
    http = _PaperHttp()
    prior = "ZZZ1024"
    http.responses["NASD"] = deque([
        _page(_row("AAA"), continuation="M", nk=prior),
        _page(_row("BBB"), continuation="M", nk="next-page"),
        _json({"rt_cd": "1", "msg_cd": prior}, status=400),
    ])
    with pytest.raises(KisBrokerError) as raised:
        http.broker(tmp_path).read_snapshot()
    assert len(http.reads["NASD"]) == 3
    assert raised.value.code is None and prior not in str(raised.value)


def test_us_paper_session_rejects_unlisted_requests_before_a_token(tmp_path: Path) -> None:
    """다른 환경의 코드, 다른 경로와 매매 요청을 인증 전에 거절한다.

    @doc: knowledge/semantic/design/Connectors.md#58-한국투자증권-미국-모의-보유-조회
    """
    http = _PaperHttp()
    session = http.broker(tmp_path)._session
    blocked = [
        ("GET", "TTTS3012R", _PATH),
        ("GET", "VTTS3012R", "/uapi/domestic-stock/v1/trading/inquire-balance"),
        ("POST", "VTTS3012R", _PATH),
        ("POST", "VTTT1002U", "/uapi/overseas-stock/v1/trading/order"),
    ]
    for method, tr_id, path in blocked:
        with pytest.raises(UnsupportedRequestError):
            session.call(tr_id, path, method=method)
    assert not http.tokens and not any(http.reads.values())
    assert not (tmp_path / "us-token.json").exists()


def test_paper_us_holdings_retries_only_the_same_pending_get(tmp_path: Path) -> None:
    """일시 오류 뒤에는 같은 거래소·커서의 읽기 요청만 다시 보낸다.

    @doc: knowledge/semantic/design/Connectors.md#58-한국투자증권-미국-모의-보유-조회
    """
    http = _PaperHttp()
    http.responses["NASD"] = deque([
        _page(_row("AAA"), continuation="F", fk="first-f", nk="first-n"),
        _json({"rt_cd": "1", "msg_cd": "EGW00215"}, status=500),
        TimeoutError("temporary timeout"),
        _page(_row("BBB"), continuation="E"),
    ])
    snapshot = http.broker(tmp_path).read_snapshot()
    assert [position.symbol for position in snapshot.positions] == ["AAA", "BBB"]
    first, second, third, fourth = [request for request, _ in http.reads["NASD"]]
    assert first != second == third == fourth
    assert http.waits == [1.0, 2.0]
    assert len(http.tokens) == 1


def test_paper_us_holdings_retries_have_a_shared_limit(tmp_path: Path) -> None:
    """서로 다른 일시 오류라도 한 번의 조회 요청에 같은 재시도 한도를 쓴다.

    @doc: knowledge/semantic/design/Connectors.md#58-한국투자증권-미국-모의-보유-조회
    """
    http = _PaperHttp()
    http.responses["NASD"] = deque([
        TimeoutError("temporary timeout"),
        _json({"rt_cd": "1", "msg_cd": "EGW00215"}, status=500),
        _page(_row("AAA")),
    ])
    with pytest.raises(KisBrokerError) as raised:
        http.broker(tmp_path, max_rate_limit_retries=1).read_snapshot()
    assert (raised.value.kind, raised.value.code) == (FailureKind.RATE_LIMIT, "EGW00215")
    assert len(http.reads["NASD"]) == 2
    assert http.waits == [1.0]


def test_paper_us_holdings_do_not_retry_post_for_an_oauth_failure(tmp_path: Path) -> None:
    """보유 GET의 재시도 정책을 인증 POST에 적용하지 않는다.

    @doc: knowledge/semantic/design/Connectors.md#58-한국투자증권-미국-모의-보유-조회
    """
    http = _PaperHttp()
    http.token_response = _json({"error_code": "EGW00215"}, status=500)
    with pytest.raises(KisBrokerError):
        http.broker(tmp_path).read_snapshot()
    assert len(http.tokens) == 1
    assert not any(http.reads.values())
    assert not http.waits


@pytest.mark.parametrize(
    ("status", "kind"), [(302, FailureKind.UNKNOWN), (503, FailureKind.MALFORMED)],
)
def test_paper_us_holdings_reject_success_body_from_wrong_http_status(
    tmp_path: Path, status: int, kind: FailureKind,
) -> None:
    """리다이렉트와 서버 오류는 성공처럼 보이는 본문이 있더라도 거절한다.

    @doc: knowledge/semantic/design/Connectors.md#58-한국투자증권-미국-모의-보유-조회
    """
    http = _PaperHttp()
    http.responses["NASD"] = deque([
        HttpResponse(
            status=status,
            body=_page().body,
            headers={"tr_cont": "D", "location": "https://openapi.koreainvestment.com:9443/"},
        ),
    ])
    with pytest.raises(KisBrokerError) as raised:
        http.broker(tmp_path).read_snapshot()
    assert raised.value.kind is kind
    assert len(http.reads["NASD"]) == 1
    assert not http.waits
