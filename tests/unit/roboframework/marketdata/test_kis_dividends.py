"""한국투자증권 배당일정 roboframework.marketdata.kis_dividends를 가짜 HTTP로 검증한다.

@doc: knowledge/semantic/design/Connectors.md#7-테스트
"""

import json
import logging
from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from urllib.parse import parse_qsl, urlsplit

import pytest

from roboframework.market import AssetClass, Instrument, Market
from roboframework.marketdata import FailureKind, MarketDataError
from roboframework.marketdata.http import HttpRequest, HttpResponse
from roboframework.marketdata.kis import KisEnvironment, KisMarketDataSource
from roboframework.marketdata.kis_dividends import (
    KisDividend,
    KisDividendKind,
    KisShareKind,
    fetch_dividends,
    parse_dividend_rows,
)
from roboframework.marketdata.source import UnsupportedRequestError

KST = Market.KR.timezone
APP_KEY = "PSappkeyEXAMPLE0000000000000000000000"
APP_SECRET = "appsecretEXAMPLE+/0000000000000000000000000000"
SAMSUNG = Instrument(market=Market.KR, symbol="005930", asset_class=AssetClass.STOCK)
MERITZ = Instrument(market=Market.KR, symbol="000060", asset_class=AssetClass.STOCK)
NOW = datetime(2026, 12, 26, 9, 0, tzinfo=KST)


def _row(**overrides: object) -> dict[str, object]:
    """삼성전자의 2016년 결산 배당 한 줄(리드가 실제로 본 모양)."""
    row: dict[str, object] = {
        "record_date": "20161231",
        "sht_cd": "005930",
        "isin_name": "삼성전자보통주",
        "divi_kind": "결산",
        "face_val": "5000",
        "per_sto_divi_amt": "27500",
        "divi_rate": "550.00",
        "stk_divi_rate": "",
        "divi_pay_dt": "2017/04/24",
        "stk_div_pay_dt": "",
        "odd_pay_dt": "",
        "stk_kind": "보통",
        "high_divi_gb": "",
    }
    row.update(overrides)
    return row


class FakeDividends:
    """토큰과 배당일정만 답하는 가짜 HTTP. rows의 기준일로 기간을 고르고, limit줄을 넘으면 자른다.

    @doc: knowledge/semantic/design/Connectors.md#7-테스트
    """

    def __init__(self, rows: list[dict[str, object]], limit: int = 100) -> None:
        self.rows = rows
        self.limit = limit
        self.requests: list[HttpRequest] = []
        self.queued: list[HttpResponse] = []
        self.forced_tr_cont: str | None = None
        self.marks: list[str] = []

    def __call__(self, request: HttpRequest) -> HttpResponse:
        self.requests.append(request)
        url = urlsplit(request.url)
        if url.path == "/oauth2/tokenP":
            return _json(
                {
                    "access_token": "TOKEN-1",
                    "access_token_token_expired": "2026-12-27 09:00:00",
                    "token_type": "Bearer",
                    "expires_in": 86400,
                }
            )
        if self.queued:
            return self.queued.pop(0)
        params = dict(parse_qsl(url.query, keep_blank_values=True))
        first, last = params["F_DT"], params["T_DT"]
        picked = [
            row
            for row in self.rows
            if first <= str(row["record_date"]).replace("/", "").replace("-", "") <= last
        ]
        tr_cont = "E"
        if len(picked) > self.limit:
            picked, tr_cont = picked[: self.limit], "F"
        if self.forced_tr_cont is not None:
            tr_cont = self.forced_tr_cont
        self.marks.append(tr_cont)
        return _json({"rt_cd": "0", "msg_cd": "", "msg1": "", "output1": picked}, tr_cont)

    def dividend_queries(self) -> list[dict[str, str]]:
        return [
            dict(parse_qsl(urlsplit(request.url).query, keep_blank_values=True))
            for request in self.requests
            if urlsplit(request.url).path != "/oauth2/tokenP"
        ]


def _json(payload: object, tr_cont: str = "E") -> HttpResponse:
    return HttpResponse(status=200, body=json.dumps(payload).encode(), headers={"tr_cont": tr_cont})


def _source(fake: FakeDividends, tmp_path: Path, **overrides: object) -> KisMarketDataSource:
    ticks = [0.0]

    def sleep(seconds: float) -> None:
        ticks[0] += seconds

    arguments: dict[str, object] = {
        "app_key": APP_KEY,
        "app_secret": APP_SECRET,
        "token_path": tmp_path / "kis" / "token.json",
        "http": fake,
        "clock": lambda: NOW,
        "monotonic": lambda: ticks[0],
        "sleep": sleep,
    }
    arguments.update(overrides)
    return KisMarketDataSource(**arguments)  # type: ignore[arg-type]


def _fixed(payload: dict[str, object], tr_cont: str = "E"):
    calls: list[dict[str, str]] = []

    def query(params):
        calls.append(dict(params))
        return payload, tr_cont

    return query, calls


# 요청과 값


def test_request_path_tr_id_and_params(tmp_path: Path) -> None:
    """배당일정 주소, 거래 ID, 인자를 부르고 키는 주소에 넣지 않는다.

    @doc: knowledge/semantic/design/Connectors.md#6116-배당일정
    """
    fake = FakeDividends([_row()])
    _source(fake, tmp_path).get_dividends(SAMSUNG, date(2016, 1, 1), date(2016, 12, 31))
    request = fake.requests[-1]
    url = urlsplit(request.url)
    assert url.scheme == "https"
    assert url.hostname == "openapi.koreainvestment.com"
    assert url.path == "/uapi/domestic-stock/v1/ksdinfo/dividend"
    assert request.method == "GET"
    assert request.headers["tr_id"] == "HHKDB669102C0"
    assert request.headers["custtype"] == "P"
    assert "tr_cont" not in request.headers
    assert APP_KEY not in request.url
    assert fake.dividend_queries() == [
        {
            "CTS": "",
            "GB1": "0",
            "F_DT": "20160101",
            "T_DT": "20161231",
            "SHT_CD": "005930",
            "HIGH_GB": "",
        }
    ]


def test_fields_become_typed_values(tmp_path: Path) -> None:
    """필드마다 타입이 있는 값이 된다.

    @doc: knowledge/semantic/design/Connectors.md#6116-배당일정
    """
    fake = FakeDividends([_row()])
    (dividend,) = _source(fake, tmp_path).get_dividends(
        SAMSUNG, date(2016, 1, 1), date(2016, 12, 31)
    )
    assert dividend == KisDividend(
        symbol="005930",
        name="삼성전자보통주",
        record_date=date(2016, 12, 31),
        kind=KisDividendKind.YEAR_END,
        share_kind=KisShareKind.COMMON,
        share_kind_text="보통",
        cash_per_share=Decimal(27500),
        cash_rate_percent=Decimal("550.00"),
        face_value=Decimal(5000),
        stock_rate_percent=None,
        pay_date=date(2017, 4, 24),
        stock_pay_date=None,
        odd_pay_date=None,
    )
    assert not dividend.zero_or_undecided
    assert isinstance(dividend.cash_per_share, Decimal)


@pytest.mark.parametrize(
    ("field", "text", "expected"),
    [
        ("divi_pay_dt", "20170424", date(2017, 4, 24)),
        ("divi_pay_dt", "2017/04/24", date(2017, 4, 24)),
        ("divi_pay_dt", "2017-04-24", date(2017, 4, 24)),
        ("divi_pay_dt", " 2017/04/24 ", date(2017, 4, 24)),
        ("divi_pay_dt", "", None),
        ("divi_pay_dt", "   ", None),
        ("divi_pay_dt", None, None),
        ("stk_div_pay_dt", "2017/05/02", date(2017, 5, 2)),
    ],
)
def test_mixed_date_shapes_and_blanks(field: str, text: object, expected: date | None) -> None:
    """섞인 날짜 모양 셋과 빈칸을 읽는다.

    @doc: knowledge/semantic/design/Connectors.md#6116-배당일정
    """
    (dividend,) = parse_dividend_rows({"output1": [_row(**{field: text})]}, "005930")
    attribute = "pay_date" if field == "divi_pay_dt" else "stock_pay_date"
    assert getattr(dividend, attribute) == expected


def test_record_date_in_slash_shape() -> None:
    """기준일도 빗금 모양을 읽는다.

    @doc: knowledge/semantic/design/Connectors.md#6116-배당일정
    """
    (dividend,) = parse_dividend_rows({"output1": [_row(record_date="2016/06/30")]}, "005930")
    assert dividend.record_date == date(2016, 6, 30)


def test_zero_or_undecided_cannot_be_told_apart() -> None:
    """금액 0과 지급일 빈칸은 배당 없음인지 아직 정해지지 않음인지 가릴 수 없다고 드러낸다.

    @doc: knowledge/semantic/design/Connectors.md#6116-배당일정
    """
    undecided, past_none, blank, paid, zero_paid = parse_dividend_rows(
        {
            "output1": [
                _row(record_date="20261231", per_sto_divi_amt="0", divi_rate="", divi_pay_dt=""),
                _row(
                    record_date="20161231", per_sto_divi_amt="0", divi_rate="0.00", divi_pay_dt=""
                ),
                _row(per_sto_divi_amt="", divi_rate="", divi_pay_dt=""),
                _row(),
                _row(per_sto_divi_amt="0", divi_pay_dt="2017/04/24"),
            ]
        },
        "005930",
    )
    assert undecided.cash_per_share == 0
    assert undecided.cash_per_share is not None
    assert undecided.zero_or_undecided
    assert past_none.zero_or_undecided
    assert past_none.cash_rate_percent == 0
    assert blank.cash_per_share is None
    assert blank.zero_or_undecided
    assert blank.cash_rate_percent is None
    assert not paid.zero_or_undecided
    assert not zero_paid.zero_or_undecided
    assert not hasattr(paid, "decided")


@pytest.mark.parametrize(
    ("overrides", "expected"),
    [
        ({"per_sto_divi_amt": "0", "divi_pay_dt": ""}, True),
        ({"per_sto_divi_amt": "0", "divi_pay_dt": "", "stk_divi_rate": "0"}, True),
        ({"per_sto_divi_amt": "0", "divi_pay_dt": "", "stk_divi_rate": "1"}, False),
        ({"per_sto_divi_amt": "0", "divi_pay_dt": "", "stk_div_pay_dt": "2018/04/20"}, False),
        ({"per_sto_divi_amt": "0", "divi_pay_dt": "", "odd_pay_dt": "2018/04/20"}, False),
        ({"per_sto_divi_amt": "0", "divi_pay_dt": "2018/04/20"}, False),
        ({"per_sto_divi_amt": "100", "divi_pay_dt": ""}, False),
    ],
)
def test_stock_dividends_are_not_zero_or_undecided(
    overrides: dict[str, object], expected: bool
) -> None:
    """주식배당률이 0보다 크거나 주식배당·단주대금 지급일이 있으면 zero_or_undecided가 아니다.

    @doc: knowledge/semantic/design/Connectors.md#6116-배당일정
    """
    (dividend,) = parse_dividend_rows({"output1": [_row(**overrides)]}, "005930")
    assert dividend.zero_or_undecided is expected


def test_odd_pay_date_is_returned() -> None:
    """단주대금 지급일을 돌려준다(080010 모양: 주식배당과 단주대금 지급일만 있음).

    @doc: knowledge/semantic/design/Connectors.md#6116-배당일정
    """
    (dividend,) = parse_dividend_rows(
        {
            "output1": [
                _row(
                    per_sto_divi_amt="0",
                    divi_rate="",
                    divi_pay_dt="",
                    stk_divi_rate="22.06",
                    odd_pay_dt="2018/05/10",
                )
            ]
        },
        "005930",
    )
    assert dividend.odd_pay_date == date(2018, 5, 10)
    assert dividend.stock_rate_percent == Decimal("22.06")
    assert not dividend.zero_or_undecided


@pytest.mark.parametrize(
    ("overrides", "expected"),
    [
        ({"per_sto_divi_amt": "0", "divi_rate": "7.52", "divi_pay_dt": "2017/04/24"}, True),
        ({"per_sto_divi_amt": "0", "divi_rate": "0", "divi_pay_dt": "2017/04/24"}, True),
        ({"per_sto_divi_amt": "", "divi_pay_dt": "2017/04/24"}, True),
        ({"per_sto_divi_amt": "0", "divi_pay_dt": ""}, False),
        ({"per_sto_divi_amt": "27500", "divi_pay_dt": "2017/04/24"}, False),
    ],
)
def test_amount_missing_when_paid_without_amount(
    overrides: dict[str, object], expected: bool
) -> None:
    """금액이 0이나 빈칸인데 현금 지급일이 있으면 amount_missing이다. 메우지 않고 받은 값을 준다.

    @doc: knowledge/semantic/design/Connectors.md#6116-배당일정
    """
    (dividend,) = parse_dividend_rows({"output1": [_row(face_val="5000", **overrides)]}, "005930")
    assert dividend.amount_missing is expected
    if expected:
        assert dividend.cash_per_share in (Decimal(0), None)
        assert not dividend.zero_or_undecided


def test_numbers_keep_decimals_and_leading_zeros() -> None:
    """소수는 그대로, 앞의 0은 떼어 읽는다.

    @doc: knowledge/semantic/design/Connectors.md#6116-배당일정
    """
    (dividend,) = parse_dividend_rows(
        {"output1": [_row(face_val="0000000100", per_sto_divi_amt="361.5", stk_divi_rate="2.5")]},
        "005930",
    )
    assert dividend.face_value == Decimal(100)
    assert dividend.cash_per_share == Decimal("361.5")
    assert dividend.stock_rate_percent == Decimal("2.5")


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("결산", KisDividendKind.YEAR_END),
        ("분기", KisDividendKind.QUARTER),
        ("반기", KisDividendKind.HALF_YEAR),
        ("중간", KisDividendKind.INTERIM),
        (" 분기 ", KisDividendKind.QUARTER),
        ("", None),
        ("  ", None),
        (None, None),
    ],
)
def test_dividend_kinds(text: object, expected: KisDividendKind | None) -> None:
    """배당 종류 넷을 읽고, 빈칸은 종류 없음(None)으로 읽는다.

    @doc: knowledge/semantic/design/Connectors.md#6116-배당일정
    """
    (dividend,) = parse_dividend_rows({"output1": [_row(divi_kind=text)]}, "005930")
    assert dividend.kind is expected


@pytest.mark.parametrize(
    ("text", "expected", "kept"),
    [
        ("보통", KisShareKind.COMMON, "보통"),
        ("보통주", KisShareKind.COMMON, "보통주"),
        ("우선", KisShareKind.PREFERRED, "우선"),
        ("우선주", KisShareKind.PREFERRED, "우선주"),
        ("2우선", KisShareKind.PREFERRED, "2우선"),
        ("3우선", KisShareKind.PREFERRED, "3우선"),
        ("9우선", KisShareKind.PREFERRED, "9우선"),
        ("10우선", KisShareKind.PREFERRED, "10우선"),
        (" 2우선 ", KisShareKind.PREFERRED, "2우선"),
        ("", None, ""),
        (None, None, ""),
    ],
)
def test_share_kinds(text: object, expected: KisShareKind | None, kept: str) -> None:
    """보통·우선·2우선~10우선을 읽고 원래 글을 남긴다. 빈칸은 None이다.

    @doc: knowledge/semantic/design/Connectors.md#6116-배당일정
    """
    (dividend,) = parse_dividend_rows({"output1": [_row(stk_kind=text)]}, "005930")
    assert dividend.share_kind is expected
    assert dividend.share_kind_text == kept


def test_preferred_code_returns_preferred_rows(tmp_path: Path) -> None:
    """우선주 코드로 물으면 우선주 줄이 그 코드로 온다.

    @doc: knowledge/semantic/design/Connectors.md#6116-배당일정
    """
    preferred = Instrument(market=Market.KR, symbol="005935", asset_class=AssetClass.STOCK)
    fake = FakeDividends(
        [
            _row(
                sht_cd="005935",
                isin_name="삼성전자우선주",
                stk_kind="우선",
                per_sto_divi_amt="27550",
            )
        ]
    )
    (dividend,) = _source(fake, tmp_path).get_dividends(
        preferred, date(2016, 1, 1), date(2016, 12, 31)
    )
    assert dividend.symbol == "005935"
    assert dividend.share_kind is KisShareKind.PREFERRED
    assert fake.dividend_queries()[0]["SHT_CD"] == "005935"


def test_etf_distributions_come_through(tmp_path: Path) -> None:
    """ETF 분배금도 받는다. 종류 빈칸, 액면가 0, 채권 ETF의 큰 금액을 그대로 돌려준다.

    @doc: knowledge/semantic/design/Connectors.md#6116-배당일정
    """
    kodex = Instrument(market=Market.KR, symbol="069500", asset_class=AssetClass.ETF)
    fake = FakeDividends(
        [
            _row(
                sht_cd="069500",
                isin_name="KODEX 200",
                record_date="20261030",
                divi_kind="",
                face_val="0",
                per_sto_divi_amt="136",
                divi_rate="",
                divi_pay_dt="2026/11/03",
                stk_kind="",
            )
        ]
    )
    (dividend,) = _source(fake, tmp_path).get_dividends(
        kodex, date(2026, 10, 1), date(2026, 10, 31)
    )
    assert dividend.kind is None
    assert dividend.share_kind is None
    assert dividend.face_value == 0
    assert dividend.cash_per_share == 136
    assert dividend.pay_date == date(2026, 11, 3)
    assert not dividend.zero_or_undecided
    (bond,) = parse_dividend_rows(
        {"output1": [_row(sht_cd="0000Y0", divi_kind="", face_val="0", per_sto_divi_amt="102849")]},
        "0000Y0",
    )
    assert bond.cash_per_share == Decimal(102849)


def test_common_and_preferred_rows_on_the_same_record_date(tmp_path: Path) -> None:
    """같은 기준일의 보통주와 우선주 줄을 가려 돌려준다.

    @doc: knowledge/semantic/design/Connectors.md#6116-배당일정
    """
    fake = FakeDividends(
        [
            _row(stk_kind="우선", per_sto_divi_amt="27550"),
            _row(),
        ]
    )
    common, preferred = _source(fake, tmp_path).get_dividends(
        SAMSUNG, date(2016, 1, 1), date(2016, 12, 31)
    )
    assert common.share_kind is KisShareKind.COMMON
    assert common.cash_per_share == 27500
    assert preferred.share_kind is KisShareKind.PREFERRED
    assert preferred.cash_per_share == 27550


def test_delisted_company_is_asked_by_code(tmp_path: Path) -> None:
    """폐지된 종목도 코드로 받는다.

    @doc: knowledge/semantic/design/Connectors.md#6116-배당일정
    """
    fake = FakeDividends(
        [
            _row(sht_cd="000060", isin_name="메리츠화재", record_date="20171231"),
            _row(sht_cd="000060", isin_name="메리츠화재", record_date="20181231"),
        ]
    )
    dividends = _source(fake, tmp_path).get_dividends(MERITZ, date(2017, 1, 1), date(2019, 12, 31))
    assert [d.record_date for d in dividends] == [date(2017, 12, 31), date(2018, 12, 31)]
    assert {d.symbol for d in dividends} == {"000060"}
    assert fake.dividend_queries()[0]["SHT_CD"] == "000060"


def test_order_and_range_ends_are_inclusive() -> None:
    """기간의 양 끝을 넣고 기준일 차례로 돌려준다. 같은 차례면 받은 차례다.

    @doc: knowledge/semantic/design/Connectors.md#6116-배당일정
    """
    rows = [
        _row(record_date="20161231", divi_kind="결산", stk_kind="우선"),
        _row(record_date="20160630", divi_kind="반기"),
        _row(record_date="20161231", divi_kind="결산", stk_kind="보통"),
    ]
    query, _ = _fixed({"output1": rows})
    got = fetch_dividends(query, "005930", date(2016, 6, 30), date(2016, 12, 31))
    assert [(d.record_date, d.share_kind_text) for d in got] == [
        (date(2016, 6, 30), "보통"),
        (date(2016, 12, 31), "보통"),
        (date(2016, 12, 31), "우선"),
    ]


@pytest.mark.parametrize("record_date", ["20160629", "20170101"])
def test_rows_outside_the_asked_range_fail(record_date: str) -> None:
    """물은 기간 밖의 기준일인 줄은 버리지 않고 MALFORMED다.

    @doc: knowledge/semantic/design/Connectors.md#6116-배당일정
    """
    query, _ = _fixed({"output1": [_row(), _row(record_date=record_date)]})
    with pytest.raises(MarketDataError) as caught:
        fetch_dividends(query, "005930", date(2016, 6, 30), date(2016, 12, 31))
    assert caught.value.kind is FailureKind.MALFORMED


def test_rows_outside_a_split_range_fail() -> None:
    """나눠 받은 기간 밖의 줄도 MALFORMED다.

    @doc: knowledge/semantic/design/Connectors.md#6116-배당일정
    """
    answers = iter(
        [
            ({"output1": []}, "F"),
            ({"output1": [_row()]}, "E"),
        ]
    )
    with pytest.raises(MarketDataError):
        fetch_dividends(lambda _: next(answers), "005930", date(2016, 1, 1), date(2016, 12, 31))


def test_empty_answer_is_no_dividends(tmp_path: Path) -> None:
    """빈 답은 배당이 없는 것이다.

    @doc: knowledge/semantic/design/Connectors.md#6116-배당일정
    """
    fake = FakeDividends([])
    assert _source(fake, tmp_path).get_dividends(SAMSUNG, date(2016, 1, 1), date(2016, 1, 1)) == ()


# 잘린 답


def _yearly_rows(count: int, step: int = 1) -> list[dict[str, object]]:
    first = date(2016, 1, 1)
    return [
        _row(
            record_date=(first + timedelta(days=index * step)).strftime("%Y%m%d"),
            divi_kind="분기",
        )
        for index in range(count)
    ]


def test_cut_off_answer_is_split_in_halves(tmp_path: Path) -> None:
    """잘린 답(F)은 기간을 반으로 나눠 다시 받는다.

    @doc: knowledge/semantic/design/Connectors.md#6116-배당일정
    """
    rows = _yearly_rows(150, step=2)
    fake = FakeDividends(rows)
    got = _source(fake, tmp_path).get_dividends(SAMSUNG, date(2016, 1, 1), date(2016, 12, 31))
    assert len(got) == 150
    assert [d.record_date for d in got] == sorted(d.record_date for d in got)
    queries = [(q["F_DT"], q["T_DT"]) for q in fake.dividend_queries()]
    assert queries == [
        ("20160101", "20161231"),
        ("20160101", "20160701"),
        ("20160702", "20161231"),
    ]


def test_cut_off_answer_with_m_is_split_too() -> None:
    """M도 잘린 답이다.

    @doc: knowledge/semantic/design/Connectors.md#6116-배당일정
    """
    answers = iter(
        [
            ({"output1": [_row()]}, "M"),
            ({"output1": [_row(record_date="20160331", divi_kind="분기")]}, "E"),
            ({"output1": [_row()]}, "E"),
        ]
    )
    calls: list[dict[str, str]] = []

    def query(params):
        calls.append(dict(params))
        return next(answers)

    got = fetch_dividends(query, "005930", date(2016, 1, 1), date(2016, 12, 31))
    assert [d.record_date for d in got] == [date(2016, 3, 31), date(2016, 12, 31)]
    assert len(calls) == 3


def test_nested_splits_cover_the_range_once(tmp_path: Path) -> None:
    """거듭 나눠도 다 받은 기간이 겹침과 빈틈 없이 전체를 덮는다.

    @doc: knowledge/semantic/design/Connectors.md#6116-배당일정
    """
    fake = FakeDividends(_yearly_rows(366), limit=40)
    got = _source(fake, tmp_path).get_dividends(SAMSUNG, date(2016, 1, 1), date(2016, 12, 31))
    assert len(got) == 366
    complete = [
        (
            datetime.strptime(q["F_DT"], "%Y%m%d").date(),
            datetime.strptime(q["T_DT"], "%Y%m%d").date(),
        )
        for q, mark in zip(fake.dividend_queries(), fake.marks, strict=True)
        if mark == "E"
    ]
    expected = date(2016, 1, 1)
    for first, last in complete:
        assert first == expected
        expected = last + timedelta(days=1)
    assert expected == date(2017, 1, 1)


def test_one_day_still_cut_off_fails() -> None:
    """하루짜리 기간도 잘리면 실패다.

    @doc: knowledge/semantic/design/Connectors.md#6116-배당일정
    """
    query, calls = _fixed({"output1": [_row()]}, "F")
    with pytest.raises(MarketDataError) as caught:
        fetch_dividends(query, "005930", date(2016, 12, 31), date(2016, 12, 31))
    assert caught.value.kind is FailureKind.MALFORMED
    assert len(calls) == 1


def test_cut_off_never_counts_as_complete() -> None:
    """잘린 답을 다 받은 것으로 하지 않는다.

    @doc: knowledge/semantic/design/Connectors.md#6116-배당일정
    """
    query, calls = _fixed({"output1": [_row()]}, "F")
    with pytest.raises(MarketDataError):
        fetch_dividends(query, "005930", date(2016, 12, 30), date(2016, 12, 31))
    assert [(c["F_DT"], c["T_DT"]) for c in calls] == [
        ("20161230", "20161231"),
        ("20161230", "20161230"),
    ]


@pytest.mark.parametrize("tr_cont", ["", "D", "E"])
def test_complete_marks(tr_cont: str) -> None:
    """빈칸, D, E는 끝이다.

    @doc: knowledge/semantic/design/Connectors.md#6116-배당일정
    """
    query, calls = _fixed({"output1": [_row()]}, tr_cont)
    assert len(fetch_dividends(query, "005930", date(2016, 1, 1), date(2016, 12, 31))) == 1
    assert len(calls) == 1


@pytest.mark.parametrize("tr_cont", ["N", "X", "f"])
def test_unknown_tr_cont_fails(tr_cont: str) -> None:
    """모르는 tr_cont는 실패다.

    @doc: knowledge/semantic/design/Connectors.md#6116-배당일정
    """
    query, _ = _fixed({"output1": [_row()]}, tr_cont)
    with pytest.raises(MarketDataError) as caught:
        fetch_dividends(query, "005930", date(2016, 1, 1), date(2016, 12, 31))
    assert caught.value.kind is FailureKind.MALFORMED


def test_same_row_twice_is_kept_with_a_warning(caplog: pytest.LogCaptureFixture) -> None:
    """똑같은 줄을 말없이 합치지 않고 받은 대로 돌려주며 경고를 남긴다.

    @doc: knowledge/semantic/design/Connectors.md#6116-배당일정
    """
    query, _ = _fixed({"output1": [_row(), _row()]})
    with caplog.at_level(logging.WARNING, logger="roboframework.marketdata.kis_dividends"):
        got = fetch_dividends(query, "005930", date(2016, 1, 1), date(2016, 12, 31))
    assert len(got) == 2 and got[0] == got[1]
    assert "same row twice" in caplog.text


def test_different_rows_give_no_warning(caplog: pytest.LogCaptureFixture) -> None:
    """다른 줄만 오면 경고가 없다.

    @doc: knowledge/semantic/design/Connectors.md#6116-배당일정
    """
    query, _ = _fixed({"output1": [_row(), _row(stk_kind="우선")]})
    with caplog.at_level(logging.WARNING, logger="roboframework.marketdata.kis_dividends"):
        fetch_dividends(query, "005930", date(2016, 1, 1), date(2016, 12, 31))
    assert caplog.text == ""


@pytest.mark.parametrize("tr_cont", ["", "D"])
def test_full_page_without_end_mark_is_split(tr_cont: str) -> None:
    """100줄 이상이고 tr_cont가 E가 아니면(빈칸, D) 잘린 답으로 보고 나눈다.

    @doc: knowledge/semantic/design/Connectors.md#6116-배당일정
    """
    page = [_row(record_date="20160101", stk_kind="우선")] * 100
    answers = iter(
        [
            ({"output1": page}, tr_cont),
            ({"output1": [_row(record_date="20160630", divi_kind="반기")]}, tr_cont),
            ({"output1": [_row()]}, tr_cont),
        ]
    )
    calls: list[dict[str, str]] = []

    def query(params):
        calls.append(dict(params))
        return next(answers)

    got = fetch_dividends(query, "005930", date(2016, 1, 1), date(2016, 12, 31))
    assert [d.record_date for d in got] == [date(2016, 6, 30), date(2016, 12, 31)]
    assert len(calls) == 3


@pytest.mark.parametrize(("count", "tr_cont", "calls"), [(99, "", 1), (99, "D", 1), (100, "E", 1)])
def test_page_that_is_complete(count: int, tr_cont: str, calls: int) -> None:
    """100줄보다 적으면 빈칸과 D도 끝이고, 100줄이라도 E면 끝이다.

    @doc: knowledge/semantic/design/Connectors.md#6116-배당일정
    """
    rows = [
        _row(record_date=(date(2016, 1, 1) + timedelta(days=i)).strftime("%Y%m%d"))
        for i in range(count)
    ]
    query, made = _fixed({"output1": rows}, tr_cont)
    got = fetch_dividends(query, "005930", date(2016, 1, 1), date(2016, 12, 31))
    assert len(got) == count
    assert len(made) == calls


# 엄격히 읽음


@pytest.mark.parametrize(
    "overrides",
    [
        {"record_date": ""},
        {"record_date": "2016.12.31"},
        {"record_date": "20161331"},
        {"record_date": "20230230"},
        {"record_date": "00000000"},
        {"record_date": "161231"},
        {"divi_pay_dt": "2017.04.24"},
        {"divi_pay_dt": "2017/4/24"},
        {"divi_pay_dt": 20170424},
        {"per_sto_divi_amt": "1,000"},
        {"per_sto_divi_amt": "-100"},
        {"per_sto_divi_amt": "+100"},
        {"per_sto_divi_amt": "1e3"},
        {"per_sto_divi_amt": "NaN"},
        {"per_sto_divi_amt": "1.2.3"},
        {"per_sto_divi_amt": 27500},
        {"face_val": "５０００"},
        {"divi_kind": "특별"},
        {"stk_kind": "기타"},
        {"stk_kind": "1우선"},
        {"stk_kind": "11우선"},
        {"stk_kind": "우선우선"},
        {"stk_kind": "보통우선"},
        {"sht_cd": "005935"},
        {"sht_cd": ""},
        {"isin_name": 1},
    ],
)
def test_unknown_shapes_fail(overrides: dict[str, object]) -> None:
    """모르는 날짜·숫자·종류·코드는 버리지 않고 실패다.

    @doc: knowledge/semantic/design/Connectors.md#6116-배당일정
    """
    with pytest.raises(MarketDataError) as caught:
        parse_dividend_rows({"output1": [_row(**overrides)]}, "005930")
    assert caught.value.kind is FailureKind.MALFORMED


@pytest.mark.parametrize(
    "field",
    [
        "record_date",
        "sht_cd",
        "isin_name",
        "divi_kind",
        "face_val",
        "per_sto_divi_amt",
        "divi_rate",
        "stk_divi_rate",
        "divi_pay_dt",
        "stk_div_pay_dt",
        "odd_pay_dt",
        "stk_kind",
    ],
)
def test_missing_field_fails(field: str) -> None:
    """빠진 필드는 실패다.

    @doc: knowledge/semantic/design/Connectors.md#6116-배당일정
    """
    row = _row()
    del row[field]
    with pytest.raises(MarketDataError) as caught:
        parse_dividend_rows({"output1": [row]}, "005930")
    assert caught.value.kind is FailureKind.MALFORMED


@pytest.mark.parametrize("payload", [{}, {"output1": None}, {"output1": {}}, {"output1": [1]}])
def test_bad_output_fails(payload: dict[str, object]) -> None:
    """output1이 목록이 아니거나 줄이 객체가 아니면 실패다.

    @doc: knowledge/semantic/design/Connectors.md#6116-배당일정
    """
    with pytest.raises(MarketDataError) as caught:
        parse_dividend_rows(payload, "005930")
    assert caught.value.kind is FailureKind.MALFORMED


def test_one_bad_row_fails_the_whole_answer(tmp_path: Path) -> None:
    """한 줄이라도 틀리면 값을 반만 주지 않는다.

    @doc: knowledge/semantic/design/Connectors.md#6116-배당일정
    """
    fake = FakeDividends([_row(), _row(record_date="20160630", divi_kind="특별")])
    with pytest.raises(MarketDataError):
        _source(fake, tmp_path).get_dividends(SAMSUNG, date(2016, 1, 1), date(2016, 12, 31))


# 막는 것과 다시 부르기


@pytest.mark.parametrize(
    ("instrument", "overrides"),
    [
        (SAMSUNG, {"environment": KisEnvironment.PAPER}),
        (Instrument(market=Market.US, symbol="AAPL", asset_class=AssetClass.STOCK), {}),
    ],
)
def test_unsupported_before_http(
    tmp_path: Path, instrument: Instrument, overrides: dict[str, object]
) -> None:
    """모의와 외국 종목은 HTTP 전에 거부한다.

    @doc: knowledge/semantic/design/Connectors.md#6116-배당일정
    """
    fake = FakeDividends([_row()])
    source = _source(fake, tmp_path, **overrides)
    with pytest.raises(UnsupportedRequestError):
        source.get_dividends(instrument, date(2016, 1, 1), date(2016, 12, 31))
    assert fake.requests == []


@pytest.mark.parametrize(
    ("arguments", "error"),
    [
        (("005930", date(2016, 1, 1), date(2016, 12, 31)), TypeError),
        ((SAMSUNG, datetime(2016, 1, 1, tzinfo=KST), date(2016, 12, 31)), TypeError),
        ((SAMSUNG, date(2016, 1, 1), "20161231"), TypeError),
        ((SAMSUNG, date(2017, 1, 1), date(2016, 12, 31)), ValueError),
    ],
)
def test_bad_arguments(tmp_path: Path, arguments: tuple[object, ...], error: type) -> None:
    """틀린 인자는 HTTP 전에 TypeError나 ValueError다.

    @doc: knowledge/semantic/design/Connectors.md#6116-배당일정
    """
    fake = FakeDividends([_row()])
    with pytest.raises(error):
        _source(fake, tmp_path).get_dividends(*arguments)  # type: ignore[arg-type]
    assert fake.requests == []


def test_rate_limit_is_retried_by_the_session(tmp_path: Path) -> None:
    """한도 초과는 KisSession이 다시 부른다.

    @doc: knowledge/semantic/design/Connectors.md#6116-배당일정
    """
    fake = FakeDividends([_row()])
    fake.queued.append(
        _json({"rt_cd": "1", "msg_cd": "EGW00201", "msg1": "초당 거래건수를 초과하였습니다."})
    )
    got = _source(fake, tmp_path, max_rate_limit_retries=1).get_dividends(
        SAMSUNG, date(2016, 1, 1), date(2016, 12, 31)
    )
    assert len(got) == 1
    assert len(fake.dividend_queries()) == 2


def test_api_error_is_raised(tmp_path: Path) -> None:
    """응답 오류는 예외가 된다.

    @doc: knowledge/semantic/design/Connectors.md#6116-배당일정
    """
    fake = FakeDividends([_row()])
    fake.queued.append(_json({"rt_cd": "1", "msg_cd": "OPSQ0002", "msg1": "없는 서비스 코드"}))
    with pytest.raises(MarketDataError):
        _source(fake, tmp_path).get_dividends(SAMSUNG, date(2016, 1, 1), date(2016, 12, 31))


def test_only_the_dividend_query_is_called(tmp_path: Path) -> None:
    """토큰과 배당일정 조회만 부른다.

    @doc: knowledge/semantic/design/Connectors.md#6116-배당일정
    """
    fake = FakeDividends(_yearly_rows(150))
    _source(fake, tmp_path).get_dividends(SAMSUNG, date(2016, 1, 1), date(2016, 12, 31))
    paths = {urlsplit(request.url).path for request in fake.requests}
    assert paths == {"/oauth2/tokenP", "/uapi/domestic-stock/v1/ksdinfo/dividend"}
    assert {
        request.headers["tr_id"]
        for request in fake.requests
        if urlsplit(request.url).path != "/oauth2/tokenP"
    } == {"HHKDB669102C0"}
