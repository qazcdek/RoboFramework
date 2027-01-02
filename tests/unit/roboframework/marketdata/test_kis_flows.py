"""한국투자증권 투자자별 매매, 공매도, 신용 잔고, 대차 거래 roboframework.marketdata.kis_flows를 가짜 HTTP로 검증한다.

실제 한투는 부르지 않는다. 키는 가짜다.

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
from roboframework.marketdata.kis_flows import (
    KisInvestor,
    fetch_credit_balances,
    fetch_investor_trades,
    fetch_loan_trades,
    fetch_short_sales,
)
from roboframework.marketdata.source import UnsupportedRequestError

KST = Market.KR.timezone
APP_KEY = "PSappkeyEXAMPLE0000000000000000000000"
APP_SECRET = "appsecretEXAMPLE+/0000000000000000000000000000"
SAMSUNG = Instrument(market=Market.KR, symbol="005930", asset_class=AssetClass.STOCK)
NOW = datetime(2026, 12, 26, 9, 0, tzinfo=KST)
# 설날 연휴(2016-02-08~10)를 낀 거래일.
HOLIDAYS = {date(2016, 2, 8), date(2016, 2, 9), date(2016, 2, 10)}
# 2017년 추석과 한글날: 10월 2일부터 9일까지 쉰다. 9월 29일 다음 거래일이 10월 10일이다.
HOLIDAYS |= {date(2017, 10, day) for day in range(2, 10)}


def _trading_days(first: date, last: date) -> list[date]:
    days = []
    day = first
    while day <= last:
        if day.weekday() < 5 and day not in HOLIDAYS:
            days.append(day)
        day += timedelta(days=1)
    return days


def _investor_row(day: date | None, volume: str = "100") -> dict[str, object]:
    row: dict[str, object] = {"stck_bsop_date": "" if day is None else day.strftime("%Y%m%d"), "acml_vol": volume}
    for prefix in ("frgn", "prsn", "orgn", "scrt", "ivtr", "bank", "insu", "mrbn", "fund"):
        row.update({f"{prefix}_shnu_vol": "10", f"{prefix}_seln_vol": "4", f"{prefix}_ntby_qty": "6"})
        row.update({f"{prefix}_shnu_tr_pbmn": "3", f"{prefix}_seln_tr_pbmn": "1", f"{prefix}_ntby_tr_pbmn": "2"})
    for prefix in ("pe_fund", "etc_corp", "etc_orgt"):
        row.update({f"{prefix}_shnu_vol": "10", f"{prefix}_seln_vol": "14", f"{prefix}_ntby_vol": "-4"})
        row.update({f"{prefix}_shnu_tr_pbmn": "1", f"{prefix}_seln_tr_pbmn": "2", f"{prefix}_ntby_tr_pbmn": "-1"})
    for prefix in ("frgn_reg", "frgn_nreg"):
        row.update({f"{prefix}_bidp_qty": "7", f"{prefix}_askp_qty": "2", f"{prefix}_ntby_qty": "5"})
        row.update({f"{prefix}_bidp_pbmn": "2", f"{prefix}_askp_pbmn": "1", f"{prefix}_ntby_pbmn": "1"})
    return row


def _short_row(day: date | None) -> dict[str, object]:
    return {
        "stck_bsop_date": "" if day is None else day.strftime("%Y%m%d"),
        "ssts_cntg_qty": "30596",
        "ssts_tr_pbmn": "5362041500",
        "ssts_vol_rlim": "0.33",
        "stck_clpr": "175000",
    }


def _credit_row(deal: date, settle: date) -> dict[str, object]:
    row: dict[str, object] = {"deal_date": deal.strftime("%Y%m%d"), "stlm_date": settle.strftime("%Y%m%d")}
    for prefix in ("whol_loan", "whol_stln"):
        row.update(
            {
                f"{prefix}_new_stcn": "100",
                f"{prefix}_rdmp_stcn": "50",
                f"{prefix}_rmnd_stcn": "1000",
                f"{prefix}_new_amt": "70",
                f"{prefix}_rdmp_amt": "35",
                f"{prefix}_rmnd_amt": "700",
                f"{prefix}_rmnd_rate": "0.12",
            }
        )
    return row


def _loan_row(day: date) -> dict[str, object]:
    return {
        "bsop_date": day.strftime("%Y%m%d"),
        "new_stcn": "120",
        "rdmp_stcn": "80",
        "rmnd_stcn": "2840769",
        "rmnd_amt": "1585149",
        "stck_prpr": "558000",
    }


class FakeFlows:
    """토큰과 네 조회만 답하는 가짜 HTTP. 끝에서 뒤로 정해진 수의 줄을 실제처럼 최근 것부터 준다.

    @doc: knowledge/semantic/design/Connectors.md#7-테스트
    """

    def __init__(self, days: list[date], *, fake_after: date | None = None, blank_after: int = 0) -> None:
        # days: 줄이 있는 날. fake_after 뒤의 날은 거래량 0의 가짜 줄이다(폐지 뒤).
        self.days = days
        self.fake_after = fake_after
        self.blank_after = blank_after
        self.requests: list[HttpRequest] = []

    def queries(self) -> list[tuple[str, dict[str, str]]]:
        return [
            (urlsplit(r.url).path, dict(parse_qsl(urlsplit(r.url).query, keep_blank_values=True)))
            for r in self.requests
            if urlsplit(r.url).path != "/oauth2/tokenP"
        ]

    def __call__(self, request: HttpRequest) -> HttpResponse:
        self.requests.append(request)
        url = urlsplit(request.url)
        if url.path == "/oauth2/tokenP":
            return _json(
                {"access_token": "TOKEN-1", "access_token_token_expired": "2026-12-27 09:00:00", "token_type": "Bearer", "expires_in": 86400}
            )
        params = dict(parse_qsl(url.query, keep_blank_values=True))
        name = url.path.rsplit("/", 1)[1]

        def parse(text: str) -> date:
            return datetime.strptime(text, "%Y%m%d").date()

        if name == "investor-trade-by-stock-daily":
            last = parse(params["FID_INPUT_DATE_1"])
            picked = [day for day in self.days if day <= last][-30:]
            rows = [_investor_row(day, "0" if self.fake_after and day > self.fake_after else "100") for day in reversed(picked)]
            return _json({"output1": {}, "output2": rows})
        if name == "daily-short-sale":
            first, last = parse(params["FID_INPUT_DATE_1"]), parse(params["FID_INPUT_DATE_2"])
            picked = [day for day in self.days if first <= day <= last][-100:]
            rows = [_short_row(day) for day in reversed(picked)]
            rows = [_short_row(None)] * self.blank_after + rows
            return _json({"output1": {}, "output2": rows[:100]})
        if name == "daily-credit-balance":
            last_settle = parse(params["FID_INPUT_DATE_1"])
            pairs = [(deal, self.days[index + 2]) for index, deal in enumerate(self.days[:-2])]
            picked = [pair for pair in pairs if pair[1] <= last_settle][-30:]
            return _json({"output": [_credit_row(deal, settle) for deal, settle in reversed(picked)]})
        if name == "daily-loan-trans":
            first, last = parse(params["START_DATE"]), parse(params["END_DATE"])
            picked = [day for day in self.days if first <= day <= last]
            more = len(picked) > 100
            rows = [_loan_row(day) for day in reversed(picked[-100:])]
            return _json({"output1": rows}, "F" if more else "")
        raise AssertionError(url.path)


def _json(payload: object, tr_cont: str = "") -> HttpResponse:
    if isinstance(payload, dict) and "access_token" not in payload:
        payload = {"rt_cd": "0", "msg_cd": "", "msg1": "", **payload}
    return HttpResponse(status=200, body=json.dumps(payload).encode(), headers={"tr_cont": tr_cont})


def _source(fake: FakeFlows, tmp_path: Path, **overrides: object) -> KisMarketDataSource:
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


DAYS = _trading_days(date(2016, 1, 4), date(2016, 12, 30))


def test_four_functions_call_only_quotation_paths_with_the_lead_params(tmp_path: Path) -> None:
    """네 함수는 시세 조회 주소와 거래 ID, 리드가 실제로 부른 인자만 쓰고 키를 주소에 넣지 않는다.

    @doc: knowledge/semantic/design/Connectors.md#6117-투자자별-매매-공매도-신용-잔고-대차-거래
    """
    fake = FakeFlows(DAYS)
    source = _source(fake, tmp_path)
    first, last = date(2016, 3, 2), date(2016, 3, 4)
    source.get_investor_trades(SAMSUNG, first, last, last_trading_day=None)
    source.get_short_sales(SAMSUNG, first, last, last_trading_day=None)
    source.get_credit_balances(SAMSUNG, first, last, last_trading_day=None)
    source.get_loan_trades(SAMSUNG, first, last, last_trading_day=None)
    queries = fake.queries()
    assert [path for path, _ in queries] == [
        "/uapi/domestic-stock/v1/quotations/investor-trade-by-stock-daily",
        "/uapi/domestic-stock/v1/quotations/daily-short-sale",
        "/uapi/domestic-stock/v1/quotations/daily-credit-balance",
        "/uapi/domestic-stock/v1/quotations/daily-loan-trans",
    ]
    assert [r.headers["tr_id"] for r in fake.requests[1:]] == ["FHPTJ04160001", "FHPST04830000", "FHPST04760000", "HHPST074500C0"]
    assert all(r.method == "GET" for r in fake.requests[1:]) and all(APP_KEY not in r.url for r in fake.requests)
    assert queries[0][1] == {
        "FID_COND_MRKT_DIV_CODE": "J",
        "FID_INPUT_ISCD": "005930",
        "FID_INPUT_DATE_1": "20160304",
        "FID_ORG_ADJ_PRC": "",
        "FID_ETC_CLS_CODE": "",
    }
    assert queries[1][1] == {"FID_COND_MRKT_DIV_CODE": "J", "FID_INPUT_ISCD": "005930", "FID_INPUT_DATE_1": "20160302", "FID_INPUT_DATE_2": "20160304"}
    assert queries[2][1] == {"FID_COND_MRKT_DIV_CODE": "J", "FID_COND_SCR_DIV_CODE": "20476", "FID_INPUT_ISCD": "005930", "FID_INPUT_DATE_1": "20160404"}
    assert queries[3][1] == {"MRKT_DIV_CLS_CODE": "3", "MKSC_SHRN_ISCD": "005930", "START_DATE": "20160302", "END_DATE": "20160304", "CTS": ""}


def test_long_ranges_are_continued_without_gaps_or_overlaps_across_holidays(tmp_path: Path) -> None:
    """한 번에 오는 줄(30, 100)을 넘는 기간은 뒤로 이어 받아, 연휴를 끼어도 줄이 있는 날을 빠짐없이 한 번씩 준다.

    @doc: knowledge/semantic/design/Connectors.md#6117-투자자별-매매-공매도-신용-잔고-대차-거래
    """
    fake = FakeFlows(DAYS)
    source = _source(fake, tmp_path)
    first, last = date(2016, 1, 4), date(2016, 9, 30)
    expected = [day for day in DAYS if first <= day <= last]
    investor = source.get_investor_trades(SAMSUNG, first, last, last_trading_day=None)
    short = source.get_short_sales(SAMSUNG, first, last, last_trading_day=None)
    credit = source.get_credit_balances(SAMSUNG, first, last, last_trading_day=None)
    loan = source.get_loan_trades(SAMSUNG, first, last, last_trading_day=None)
    assert [row.date for row in investor] == expected
    assert [row.date for row in short] == expected
    assert [row.deal_date for row in credit] == expected
    assert [row.date for row in loan] == expected
    assert not any(day in HOLIDAYS for day in [row.date for row in investor])
    # 30줄씩 9달이면 여러 번 부르고, 가장 이른 날의 앞날을 새 끝으로 준다.
    ends = [q["FID_INPUT_DATE_1"] for path, q in fake.queries() if path.endswith("investor-trade-by-stock-daily")]
    assert len(ends) > 5 and ends == sorted(ends, reverse=True)


def test_values_units_and_known_after(tmp_path: Path) -> None:
    """칸은 투자자마다의 매수·매도·순매수(주, 백만 원), 공매도 수량과 원, 신용의 만 원과 잔고율, 대차의 백만 원이다.

    거래량, 종가, 비중은 넘기지 않고, 언제 알 수 있는지(신용은 결제일)를 준다.

    @doc: knowledge/semantic/design/Connectors.md#6117-투자자별-매매-공매도-신용-잔고-대차-거래
    """
    fake = FakeFlows(DAYS)
    source = _source(fake, tmp_path)
    day = date(2016, 3, 3)
    (investor,) = source.get_investor_trades(SAMSUNG, day, day, last_trading_day=None)
    assert set(investor.groups) == set(KisInvestor)
    foreign = investor.groups[KisInvestor.FOREIGN]
    assert (foreign.buy_qty, foreign.sell_qty, foreign.net_qty) == (10, 4, 6)
    assert (foreign.buy_value_mil, foreign.sell_value_mil, foreign.net_value_mil) == (3, 1, 2)
    assert investor.groups[KisInvestor.PRIVATE_FUND].net_qty == -4
    assert investor.groups[KisInvestor.FOREIGN_OTHER].buy_qty == 7
    assert investor.known_after_close_of == day
    (short,) = source.get_short_sales(SAMSUNG, day, day, last_trading_day=None)
    assert (short.quantity, short.value_krw, short.known_after_close_of) == (30596, 5362041500, day)
    assert not hasattr(short, "volume") and not hasattr(short, "close")
    (credit,) = source.get_credit_balances(SAMSUNG, day, day, last_trading_day=None)
    assert credit.settle_date == date(2016, 3, 7) and credit.known_after_close_of == date(2016, 3, 7)
    assert (credit.loan.balance_qty, credit.loan.balance_amount_10k, credit.lending.balance_rate_percent) == (1000, 700, Decimal("0.12"))
    (loan,) = source.get_loan_trades(SAMSUNG, day, day, last_trading_day=None)
    assert (loan.new_qty, loan.repaid_qty, loan.balance_qty, loan.balance_value_mil) == (120, 80, 2840769, 1585149)


def test_fake_rows_after_delisting_are_dropped_and_halt_days_kept(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    """폐지 뒤의 가짜 줄(날짜가 빈 줄, 마지막 거래일 뒤의 거래량 0인 줄)은 버리고, 상장 중의 거래량 0인 날은 둔다.

    @doc: knowledge/semantic/design/Connectors.md#6117-투자자별-매매-공매도-신용-잔고-대차-거래
    """
    caplog.set_level(logging.DEBUG, logger="roboframework.marketdata.kis_flows")
    last_trade = date(2016, 6, 30)
    fake = FakeFlows(DAYS, fake_after=last_trade, blank_after=3)
    source = _source(fake, tmp_path)
    first, last = date(2016, 6, 1), date(2016, 7, 29)
    investor = source.get_investor_trades(SAMSUNG, first, last, last_trading_day=last_trade)
    assert investor[-1].date == last_trade
    short = source.get_short_sales(SAMSUNG, first, last, last_trading_day=last_trade)
    assert short[-1].date == last_trade and all(row.date is not None for row in short)
    still = source.get_investor_trades(SAMSUNG, first, last, last_trading_day=None)
    assert still[-1].date == date(2016, 7, 29)
    assert "after-last-trade" in caplog.text


def test_empty_answer_and_short_first_page_stop(tmp_path: Path) -> None:
    """줄이 없으면 빈 결과이고, 한 번에 오는 수보다 적게 오면 그 앞에는 자료가 없으므로 더 부르지 않는다. 0으로 채우지 않는다.

    @doc: knowledge/semantic/design/Connectors.md#6117-투자자별-매매-공매도-신용-잔고-대차-거래
    """
    fake = FakeFlows(_trading_days(date(2016, 5, 2), date(2016, 5, 13)))
    source = _source(fake, tmp_path)
    got = source.get_investor_trades(SAMSUNG, date(2016, 1, 4), date(2016, 5, 31), last_trading_day=None)
    assert len(got) == 10 and len(fake.queries()) == 1
    assert source.get_loan_trades(SAMSUNG, date(2016, 1, 4), date(2016, 1, 29), last_trading_day=None) == ()


def _fixed(*pages: tuple[dict[str, object], str]):
    calls: list[dict[str, str]] = []
    left = list(pages)

    def query(params):
        calls.append(dict(params))
        return left.pop(0) if left else ({"output2": [], "output": [], "output1": []}, "")

    return query, calls


def test_overlap_same_row_is_kept_once_and_different_rows_fail() -> None:
    """이어 받은 답끼리 겹친 날은 같은 줄이면 하나로 두고, 다르면 MALFORMED다.

    @doc: knowledge/semantic/design/Connectors.md#6117-투자자별-매매-공매도-신용-잔고-대차-거래
    """
    day = date(2016, 3, 3)
    same = _short_row(day)
    query, _ = _fixed(({"output2": [same, same]}, ""))
    assert len(fetch_short_sales(query, "005930", day, day, last_trading_day=None)) == 1
    other = dict(same, ssts_cntg_qty="1")
    query, _ = _fixed(({"output2": [same, other]}, ""))
    with pytest.raises(MarketDataError) as caught:
        fetch_short_sales(query, "005930", day, day, last_trading_day=None)
    assert caught.value.kind is FailureKind.MALFORMED


def test_rows_after_the_asked_end_fail() -> None:
    """물은 끝보다 늦은 날의 줄이 오면 MALFORMED다(이어 받기가 앞으로 가지 않게).

    @doc: knowledge/semantic/design/Connectors.md#6117-투자자별-매매-공매도-신용-잔고-대차-거래
    """
    query, _ = _fixed(({"output1": [_loan_row(date(2016, 3, 10))]}, ""))
    with pytest.raises(MarketDataError):
        fetch_loan_trades(query, "005930", date(2016, 3, 1), date(2016, 3, 4), last_trading_day=None)


def test_loan_continues_on_tr_cont_f_even_with_a_short_page() -> None:
    """대차는 100줄보다 적어도 tr_cont가 F면 이어 받는다.

    @doc: knowledge/semantic/design/Connectors.md#6117-투자자별-매매-공매도-신용-잔고-대차-거래
    """
    query, calls = _fixed(
        ({"output1": [_loan_row(date(2016, 3, 4))]}, "F"),
        ({"output1": [_loan_row(date(2016, 3, 2))]}, ""),
    )
    got = fetch_loan_trades(query, "005930", date(2016, 3, 1), date(2016, 3, 4), last_trading_day=None)
    assert [row.date for row in got] == [date(2016, 3, 2), date(2016, 3, 4)]
    assert [call["END_DATE"] for call in calls] == ["20160304", "20160303"]


@pytest.mark.parametrize(
    "overrides",
    [
        {"ssts_cntg_qty": "1,000"},
        {"ssts_cntg_qty": "1e3"},
        {"ssts_cntg_qty": 30596},
        {"stck_bsop_date": "2016-03-03"},
        {"stck_bsop_date": "20160230"},
    ],
)
def test_unknown_shapes_fail(overrides: dict[str, object]) -> None:
    """쉼표, 지수, 글이 아닌 값, 다른 날짜 모양, 없는 날은 MALFORMED다.

    @doc: knowledge/semantic/design/Connectors.md#6117-투자자별-매매-공매도-신용-잔고-대차-거래
    """
    day = date(2016, 3, 3)
    query, _ = _fixed(({"output2": [dict(_short_row(day), **overrides)]}, ""))
    with pytest.raises(MarketDataError):
        fetch_short_sales(query, "005930", day, day, last_trading_day=None)


def test_missing_field_or_list_fails_and_blank_is_none() -> None:
    """칸이 없거나 줄 목록이 아니면 MALFORMED이고, 빈칸과 null은 None이다(0으로 읽지 않는다).

    @doc: knowledge/semantic/design/Connectors.md#6117-투자자별-매매-공매도-신용-잔고-대차-거래
    """
    day = date(2016, 3, 3)
    row = _investor_row(day)
    del row["frgn_ntby_qty"]
    query, _ = _fixed(({"output2": [row]}, ""))
    with pytest.raises(MarketDataError):
        fetch_investor_trades(query, "005930", day, day, last_trading_day=None)
    query, _ = _fixed(({"output2": {"x": 1}}, ""))
    with pytest.raises(MarketDataError):
        fetch_investor_trades(query, "005930", day, day, last_trading_day=None)
    query, _ = _fixed(({"output": [dict(_credit_row(day, date(2016, 3, 7)), whol_loan_rmnd_rate="", whol_stln_new_stcn=None)]}, ""))
    (credit,) = fetch_credit_balances(query, "005930", day, day, last_trading_day=None)
    assert credit.loan.balance_rate_percent is None and credit.lending.new_qty is None


def test_mock_environment_and_wrong_arguments_fail_before_http(tmp_path: Path) -> None:
    """모의 환경, 국내가 아닌 종목, 틀린 인자는 HTTP를 부르기 전에 실패한다.

    @doc: knowledge/semantic/design/Connectors.md#6117-투자자별-매매-공매도-신용-잔고-대차-거래
    """
    fake = FakeFlows(DAYS)
    mock = _source(fake, tmp_path, environment=KisEnvironment.PAPER)
    day = date(2016, 3, 3)
    for name in ("get_investor_trades", "get_short_sales", "get_credit_balances", "get_loan_trades"):
        with pytest.raises(UnsupportedRequestError):
            getattr(mock, name)(SAMSUNG, day, day, last_trading_day=None)
    live = _source(fake, tmp_path)
    apple = Instrument(market=Market.US, symbol="AAPL", asset_class=AssetClass.STOCK)
    with pytest.raises(UnsupportedRequestError):
        live.get_short_sales(apple, day, day, last_trading_day=None)
    with pytest.raises(ValueError):
        live.get_loan_trades(SAMSUNG, day, day - timedelta(days=1), last_trading_day=None)
    with pytest.raises(TypeError):
        live.get_loan_trades(SAMSUNG, day, day, last_trading_day=datetime(2016, 3, 3))  # type: ignore[arg-type]
    assert fake.requests == []


def test_credit_end_before_a_long_holiday_keeps_the_last_deal_days(tmp_path: Path) -> None:
    """end가 긴 연휴 바로 앞(2017-09-29, 추석)이어도 신용의 마지막 매매일들이 빠지지 않는다(첫 끝 결제일 end + 31일).

    @doc: knowledge/semantic/design/Connectors.md#6117-투자자별-매매-공매도-신용-잔고-대차-거래
    """
    days = _trading_days(date(2017, 8, 1), date(2017, 11, 30))
    fake = FakeFlows(days)
    got = _source(fake, tmp_path).get_credit_balances(SAMSUNG, date(2017, 9, 1), date(2017, 9, 29), last_trading_day=None)
    assert [row.deal_date for row in got] == [day for day in days if date(2017, 9, 1) <= day <= date(2017, 9, 29)]
    # 9월 28일의 결제일은 연휴 뒤의 10월 10일이다.
    assert got[-2].settle_date == date(2017, 10, 10) and got[-1].settle_date == date(2017, 10, 11)


def test_a_full_page_of_blank_dates_does_not_stop_the_continuation() -> None:
    """꽉 찬 답이 모두 날짜가 빈 줄이어도 그치지 않고, 그 수만큼의 날 앞을 끝으로 다시 부른다.

    @doc: knowledge/semantic/design/Connectors.md#6117-투자자별-매매-공매도-신용-잔고-대차-거래
    """
    query, calls = _fixed(
        ({"output2": [_short_row(None)] * 100}, ""),
        ({"output2": [_short_row(date(2016, 3, 3))]}, ""),
    )
    got = fetch_short_sales(query, "005930", date(2016, 1, 4), date(2016, 12, 30), last_trading_day=None)
    assert [row.date for row in got] == [date(2016, 3, 3)]
    assert [call["FID_INPUT_DATE_2"] for call in calls] == ["20161230", "20160921"]


FLOWS = [
    pytest.param(fetch_investor_trades, "output2", _investor_row, 30, id="investor"),
    pytest.param(fetch_short_sales, "output2", _short_row, 100, id="short"),
    pytest.param(fetch_credit_balances, "output", lambda day: _credit_row(day, day + timedelta(days=2)), 30, id="credit"),
    pytest.param(fetch_loan_trades, "output1", _loan_row, 100, id="loan"),
]


def test_short_sales_before_listing_are_rows_without_fields() -> None:
    """상장 앞의 날은 칸이 없는 줄로 온다(실제 답: 00279K, 2016~2018년은 {} 99줄, 2019년은 진짜 3줄과 {} 96줄).

    @doc: knowledge/semantic/design/Connectors.md#6117-투자자별-매매-공매도-신용-잔고-대차-거래
    """

    def before(params):
        calls.append(params["FID_INPUT_DATE_2"])
        return {"output2": [{}] * 99}, ""

    calls: list[str] = []
    assert fetch_short_sales(before, "00279K", date(2016, 1, 4), date(2018, 12, 31), last_trading_day=None) == ()
    assert len(calls) == 11 and calls == sorted(set(calls), reverse=True)

    listed = [date(2019, 12, 26), date(2019, 12, 27), date(2019, 12, 30)]

    def around(params):
        rows = [_short_row(day) for day in reversed(listed) if day.strftime("%Y%m%d") <= params["FID_INPUT_DATE_2"]]
        return {"output2": rows + [{}] * (99 - len(rows))}, ""

    got = fetch_short_sales(around, "00279K", date(2019, 1, 2), date(2019, 12, 31), last_trading_day=None)
    assert [row.date for row in got] == listed


@pytest.mark.parametrize("short_by", [0, 1])
@pytest.mark.parametrize(("fetch", "key", "row", "page"), FLOWS)
def test_rows_without_fields_are_dropped_and_earlier_rows_are_kept(fetch, key, row, page, short_by) -> None:
    """네 자료 모두 꽉 찬(한 줄 적어도) 답이 {}뿐이거나 {}가 섞여도 앞의 자료를 이어 받고, 적은 답이면 그친다.

    @doc: knowledge/semantic/design/Connectors.md#6117-투자자별-매매-공매도-신용-잔고-대차-거래
    """
    start, end = date(2016, 1, 4), date(2016, 12, 29)
    late, early = date(2016, 6, 2), date(2016, 3, 3)
    query, calls = _fixed(
        ({key: [{}] * (page - short_by)}, ""),
        ({key: [row(late)] + [{}] * (page - 1 - short_by)}, ""),
        ({key: [row(early), {}, {}]}, ""),
    )
    got = fetch(query, "00279K", start, end, last_trading_day=None)
    assert [getattr(one, "deal_date", None) or one.date for one in got] == [early, late]
    assert len(calls) == 3


@pytest.mark.parametrize(("fetch", "key", "row", "page"), FLOWS)
def test_a_row_with_some_fields_is_still_strict(fetch, key, row, page) -> None:
    """칸이 하나라도 있는데 날짜나 수의 칸이 빠진 줄은 {}처럼 버리지 않고 MALFORMED다.

    @doc: knowledge/semantic/design/Connectors.md#6117-투자자별-매매-공매도-신용-잔고-대차-거래
    """
    day = date(2016, 3, 3)
    full = row(day)
    date_name = next(iter(full))
    no_date = {name: value for name, value in full.items() if name != date_name}
    only_dates = {name: value for name, value in full.items() if name in {date_name, "stlm_date"}}
    for broken in (no_date, only_dates):
        query, _ = _fixed(({key: [{}, broken]}, ""))
        with pytest.raises(MarketDataError) as caught:
            fetch(query, "00279K", day, day, last_trading_day=None)
        assert caught.value.kind is FailureKind.MALFORMED
