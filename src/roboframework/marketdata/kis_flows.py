"""한국투자증권 시세분석의 투자자별 매매, 공매도, 신용 잔고, 대차 거래를 엄격히 읽고 끝에서 뒤로 이어 받는다.

@doc: knowledge/semantic/design/Connectors.md#6117-투자자별-매매-공매도-신용-잔고-대차-거래
"""

import enum
import logging
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal
from types import MappingProxyType
from typing import TypeVar

from roboframework.marketdata.source import malformed_error

_LOG = logging.getLogger(__name__)

_BASE = "/uapi/domestic-stock/v1/quotations/"

# 네 조회의 거래 ID와 주소. 모두 시세 조회(quotations) 아래다.
# @doc: knowledge/semantic/design/Connectors.md#6117-투자자별-매매-공매도-신용-잔고-대차-거래
INVESTOR_TR_ID = "FHPTJ04160001"
INVESTOR_PATH = _BASE + "investor-trade-by-stock-daily"
SHORT_TR_ID = "FHPST04830000"
SHORT_PATH = _BASE + "daily-short-sale"
CREDIT_TR_ID = "FHPST04760000"
CREDIT_PATH = _BASE + "daily-credit-balance"
LOAN_TR_ID = "HHPST074500C0"
LOAN_PATH = _BASE + "daily-loan-trans"

# 한 번에 오는 줄 수.
_INVESTOR_PAGE = 30
_SHORT_PAGE = 100
_CREDIT_PAGE = 30
_LOAN_PAGE = 100
# 신용의 첫 끝 결제일은 end + 이만큼이다(결제일은 매매일의 두 거래일 뒤). 10일이면 end가 긴 연휴 바로 앞일 때
# (2017-09-29, 2025-10-02) 마지막 매매일이 빠졌다. 31일이면 30줄 안에 end의 매매일까지 온다.
_CREDIT_LEAD = timedelta(days=31)
_MORE = frozenset({"F", "M"})

_DATE = re.compile(r"[0-9]{8}")
_INTEGER = re.compile(r"-?[0-9]{1,20}")
_DECIMAL = re.compile(r"-?[0-9]{1,15}(?:\.[0-9]{1,8})?")

Query = Callable[[Mapping[str, str]], tuple[dict[str, object], str]]


class KisInvestor(enum.StrEnum):
    """투자자별 매매의 투자자.

    @doc: knowledge/semantic/design/Connectors.md#6117-투자자별-매매-공매도-신용-잔고-대차-거래
    """

    FOREIGN = "foreign"
    FOREIGN_REGISTERED = "foreign_registered"
    FOREIGN_OTHER = "foreign_other"
    INDIVIDUAL = "individual"
    INSTITUTION = "institution"
    SECURITIES = "securities"
    TRUST = "trust"
    PRIVATE_FUND = "private_fund"
    BANK = "bank"
    INSURANCE = "insurance"
    MERCHANT_BANK = "merchant_bank"
    PENSION = "pension"
    OTHER_CORPORATION = "other_corporation"
    OTHER_ORGANIZATION = "other_organization"


def _plain(prefix: str) -> tuple[str, str, str, str, str, str]:
    return (
        f"{prefix}_shnu_vol",
        f"{prefix}_seln_vol",
        f"{prefix}_ntby_qty",
        f"{prefix}_shnu_tr_pbmn",
        f"{prefix}_seln_tr_pbmn",
        f"{prefix}_ntby_tr_pbmn",
    )


def _volume_net(prefix: str) -> tuple[str, str, str, str, str, str]:
    buy, sell, _, buy_value, sell_value, net_value = _plain(prefix)
    return buy, sell, f"{prefix}_ntby_vol", buy_value, sell_value, net_value


def _registered(prefix: str) -> tuple[str, str, str, str, str, str]:
    return (
        f"{prefix}_bidp_qty",
        f"{prefix}_askp_qty",
        f"{prefix}_ntby_qty",
        f"{prefix}_bidp_pbmn",
        f"{prefix}_askp_pbmn",
        f"{prefix}_ntby_pbmn",
    )


# 투자자마다 매수·매도·순매수 수량, 매수·매도·순매수 금액의 칸.
_INVESTOR_FIELDS: dict[KisInvestor, tuple[str, str, str, str, str, str]] = {
    KisInvestor.FOREIGN: _plain("frgn"),
    KisInvestor.FOREIGN_REGISTERED: _registered("frgn_reg"),
    KisInvestor.FOREIGN_OTHER: _registered("frgn_nreg"),
    KisInvestor.INDIVIDUAL: _plain("prsn"),
    KisInvestor.INSTITUTION: _plain("orgn"),
    KisInvestor.SECURITIES: _plain("scrt"),
    KisInvestor.TRUST: _plain("ivtr"),
    KisInvestor.PRIVATE_FUND: _volume_net("pe_fund"),
    KisInvestor.BANK: _plain("bank"),
    KisInvestor.INSURANCE: _plain("insu"),
    KisInvestor.MERCHANT_BANK: _plain("mrbn"),
    KisInvestor.PENSION: _plain("fund"),
    KisInvestor.OTHER_CORPORATION: _volume_net("etc_corp"),
    KisInvestor.OTHER_ORGANIZATION: _volume_net("etc_orgt"),
}


@dataclass(frozen=True, slots=True, kw_only=True)
class KisInvestorFlow:
    """한 투자자의 그날 매수·매도·순매수. 수량은 주(그날의 원래 수량), 금액은 백만 원. 빈칸은 None.

    @doc: knowledge/semantic/design/Connectors.md#6117-투자자별-매매-공매도-신용-잔고-대차-거래
    """

    buy_qty: int | None
    sell_qty: int | None
    net_qty: int | None
    buy_value_mil: int | None
    sell_value_mil: int | None
    net_value_mil: int | None


@dataclass(frozen=True, slots=True, kw_only=True)
class KisInvestorTrades:
    """종목 하나의 하루 투자자별 매매. 그날 장 마감 뒤에 안다.

    @doc: knowledge/semantic/design/Connectors.md#6117-투자자별-매매-공매도-신용-잔고-대차-거래
    """

    symbol: str
    date: date
    groups: Mapping[KisInvestor, KisInvestorFlow]

    @property
    def known_after_close_of(self) -> date:
        """이 날 장 마감 뒤에 알 수 있다."""
        return self.date


@dataclass(frozen=True, slots=True, kw_only=True)
class KisShortSale:
    """종목 하나의 하루 공매도 수량(주)과 금액(원). 그날 장 마감 뒤에 안다.

    @doc: knowledge/semantic/design/Connectors.md#6117-투자자별-매매-공매도-신용-잔고-대차-거래
    """

    symbol: str
    date: date
    quantity: int | None
    value_krw: int | None

    @property
    def known_after_close_of(self) -> date:
        """이 날 장 마감 뒤에 알 수 있다."""
        return self.date


@dataclass(frozen=True, slots=True, kw_only=True)
class KisCreditSide:
    """신용의 한 쪽(융자나 대주). 수량은 주, 금액은 만 원, 잔고율은 %. 빈칸은 None.

    @doc: knowledge/semantic/design/Connectors.md#6117-투자자별-매매-공매도-신용-잔고-대차-거래
    """

    new_qty: int | None
    repaid_qty: int | None
    balance_qty: int | None
    new_amount_10k: int | None
    repaid_amount_10k: int | None
    balance_amount_10k: int | None
    balance_rate_percent: Decimal | None


@dataclass(frozen=True, slots=True, kw_only=True)
class KisCreditBalance:
    """종목 하나의 매매일 하나의 신용 잔고. 결제일 장 마감 뒤에 안다.

    @doc: knowledge/semantic/design/Connectors.md#6117-투자자별-매매-공매도-신용-잔고-대차-거래
    """

    symbol: str
    deal_date: date
    settle_date: date
    loan: KisCreditSide
    lending: KisCreditSide

    @property
    def known_after_close_of(self) -> date:
        """결제일 장 마감 뒤에 알 수 있다."""
        return self.settle_date


@dataclass(frozen=True, slots=True, kw_only=True)
class KisLoanTrade:
    """종목 하나의 하루 대차 거래. 수량은 주, 잔고 금액은 백만 원. 그날 장 마감 뒤에 안다.

    @doc: knowledge/semantic/design/Connectors.md#6117-투자자별-매매-공매도-신용-잔고-대차-거래
    """

    symbol: str
    date: date
    new_qty: int | None
    repaid_qty: int | None
    balance_qty: int | None
    balance_value_mil: int | None

    @property
    def known_after_close_of(self) -> date:
        """이 날 장 마감 뒤에 알 수 있다."""
        return self.date


Row = TypeVar("Row")


def _text(tr_id: str, row: Mapping[str, object], name: str) -> str:
    if name not in row:
        raise malformed_error(f"{tr_id} row has no {name} field")
    value = row[name]
    if value is None:
        return ""
    if not isinstance(value, str):
        raise malformed_error(f"{tr_id} {name} must be a string, got {type(value).__name__}")
    return value.strip()


def _date(tr_id: str, row: Mapping[str, object], name: str) -> date | None:
    text = _text(tr_id, row, name)
    if not text:
        return None
    if _DATE.fullmatch(text):
        try:
            return datetime.strptime(text, "%Y%m%d").date()
        except ValueError:
            pass
    raise malformed_error(f"{tr_id} {name} is not a date: {text!r}")


def _integer(tr_id: str, row: Mapping[str, object], name: str) -> int | None:
    text = _text(tr_id, row, name)
    if not text:
        return None
    if _INTEGER.fullmatch(text) is None:
        raise malformed_error(f"{tr_id} {name} is not a whole number: {text!r}")
    return int(text)


def _decimal(tr_id: str, row: Mapping[str, object], name: str) -> Decimal | None:
    text = _text(tr_id, row, name)
    if not text:
        return None
    if _DECIMAL.fullmatch(text) is None:
        raise malformed_error(f"{tr_id} {name} is not a plain number: {text!r}")
    return Decimal(text)


def _rows(tr_id: str, payload: Mapping[str, object], key: str) -> list[dict[str, object]]:
    rows = payload.get(key)
    if not isinstance(rows, list):
        raise malformed_error(f"{tr_id} {key} must be a list, got {type(rows).__name__}")
    for row in rows:
        if not isinstance(row, dict):
            raise malformed_error(f"{tr_id} row must be an object, got {type(row).__name__}")
    return rows


def _backward(
    tr_id: str,
    symbol: str,
    start: date,
    end: date,
    first_cursor: date,
    last_trading_day: date | None,
    page: int,
    ask: Callable[[date], tuple[list[dict[str, object]], str]],
    read: Callable[[dict[str, object]], tuple[date, date, Row] | None],
    more_marks: bool = False,
) -> tuple[Row, ...]:
    # ask(끝)은 끝에서 뒤로 정해진 수의 줄을 준다. read(줄)은 (기준일, 이어 받을 날, 값)이나 날짜가 빈 줄이면 None. 칸이 없는 줄에는 부르지 않는다.
    found: dict[date, Row] = {}
    cursor = first_cursor
    blank = late = 0
    while True:
        rows, tr_cont = ask(cursor)
        earliest: date | None = None
        for raw in rows:
            # 칸이 하나도 없는 줄 {}은 상장 앞의 날이다(공매도에서 봄). 칸이 있으면 read가 엄격히 본다.
            got = read(raw) if raw else None
            if got is None:
                # 상장 앞의 빈 줄이나 폐지 뒤의 날짜가 빈 가짜 줄.
                blank += 1
                continue
            day, step, value = got
            if step > cursor:
                raise malformed_error(f"{tr_id} returned {step} after the asked end {cursor} for {symbol}")
            earliest = step if earliest is None or step < earliest else earliest
            if not start <= day <= end:
                continue
            if last_trading_day is not None and day > last_trading_day:
                # 마지막 거래일 뒤의 가짜 줄(거래 정지와 답만으로는 가를 수 없어 부르는 쪽이 날을 준다).
                late += 1
                continue
            if day in found:
                if found[day] != value:
                    raise malformed_error(f"{tr_id} returned two different rows for {symbol} on {day}")
                continue
            found[day] = value
        # {}가 든 답은 긴 기간을 물어도 99줄로 왔다. 한 줄 적어도 꽉 찬 답으로 보아 앞의 자료를 잃지 않는다.
        full = page if all(rows) else page - 1
        more = len(rows) >= full or (more_marks and tr_cont in _MORE)
        if earliest is None:
            # 꽉 찬 답이 모두 날짜가 빈 줄이면 이어 받을 날을 모른다. 그 수만큼의 날을 물러나 다시 부른다
            # (거래일보다 달력의 날이 많으므로 빠지지 않고, 겹친 줄은 위에서 하나로 둔다).
            back = cursor - timedelta(days=page)
            if not more or back < start:
                break
            cursor = back
            continue
        if earliest <= start or not more:
            break
        cursor = earliest - timedelta(days=1)
    if blank or late:
        _LOG.debug("%s dropped %d blank and %d after-last-trade rows for %s", tr_id, blank, late, symbol)
    return tuple(found[day] for day in sorted(found))


def fetch_investor_trades(
    query: Query, symbol: str, start: date, end: date, *, last_trading_day: date | None
) -> tuple[KisInvestorTrades, ...]:
    """query(인자)로 투자자별 매매를 끝에서 30거래일씩 뒤로 이어 받아 start~end의 줄을 날짜 차례로 준다.

    @doc: knowledge/semantic/design/Connectors.md#6117-투자자별-매매-공매도-신용-잔고-대차-거래
    """

    def ask(cursor: date) -> tuple[list[dict[str, object]], str]:
        payload, tr_cont = query(
            {
                "FID_COND_MRKT_DIV_CODE": "J",
                "FID_INPUT_ISCD": symbol,
                "FID_INPUT_DATE_1": cursor.strftime("%Y%m%d"),
                "FID_ORG_ADJ_PRC": "",
                "FID_ETC_CLS_CODE": "",
            }
        )
        return _rows(INVESTOR_TR_ID, payload, "output2"), tr_cont

    def read(row: dict[str, object]) -> tuple[date, date, KisInvestorTrades] | None:
        day = _date(INVESTOR_TR_ID, row, "stck_bsop_date")
        if day is None:
            return None
        groups = {}
        for investor, names in _INVESTOR_FIELDS.items():
            buy, sell, net, buy_value, sell_value, net_value = (_integer(INVESTOR_TR_ID, row, name) for name in names)
            groups[investor] = KisInvestorFlow(
                buy_qty=buy,
                sell_qty=sell,
                net_qty=net,
                buy_value_mil=buy_value,
                sell_value_mil=sell_value,
                net_value_mil=net_value,
            )
        value = KisInvestorTrades(symbol=symbol, date=day, groups=MappingProxyType(groups))
        return day, day, value

    return _backward(INVESTOR_TR_ID, symbol, start, end, end, last_trading_day, _INVESTOR_PAGE, ask, read)


def fetch_short_sales(
    query: Query, symbol: str, start: date, end: date, *, last_trading_day: date | None
) -> tuple[KisShortSale, ...]:
    """query(인자)로 공매도를 끝에서 100거래일씩 뒤로 이어 받아 start~end의 줄을 날짜 차례로 준다.

    @doc: knowledge/semantic/design/Connectors.md#6117-투자자별-매매-공매도-신용-잔고-대차-거래
    """

    def ask(cursor: date) -> tuple[list[dict[str, object]], str]:
        payload, tr_cont = query(
            {
                "FID_COND_MRKT_DIV_CODE": "J",
                "FID_INPUT_ISCD": symbol,
                "FID_INPUT_DATE_1": start.strftime("%Y%m%d"),
                "FID_INPUT_DATE_2": cursor.strftime("%Y%m%d"),
            }
        )
        return _rows(SHORT_TR_ID, payload, "output2"), tr_cont

    def read(row: dict[str, object]) -> tuple[date, date, KisShortSale] | None:
        day = _date(SHORT_TR_ID, row, "stck_bsop_date")
        if day is None:
            return None
        value = KisShortSale(
            symbol=symbol,
            date=day,
            quantity=_integer(SHORT_TR_ID, row, "ssts_cntg_qty"),
            value_krw=_integer(SHORT_TR_ID, row, "ssts_tr_pbmn"),
        )
        return day, day, value

    return _backward(SHORT_TR_ID, symbol, start, end, end, last_trading_day, _SHORT_PAGE, ask, read)


def _credit_side(row: Mapping[str, object], prefix: str) -> KisCreditSide:
    tr = CREDIT_TR_ID
    return KisCreditSide(
        new_qty=_integer(tr, row, f"{prefix}_new_stcn"),
        repaid_qty=_integer(tr, row, f"{prefix}_rdmp_stcn"),
        balance_qty=_integer(tr, row, f"{prefix}_rmnd_stcn"),
        new_amount_10k=_integer(tr, row, f"{prefix}_new_amt"),
        repaid_amount_10k=_integer(tr, row, f"{prefix}_rdmp_amt"),
        balance_amount_10k=_integer(tr, row, f"{prefix}_rmnd_amt"),
        balance_rate_percent=_decimal(tr, row, f"{prefix}_rmnd_rate"),
    )


def fetch_credit_balances(
    query: Query, symbol: str, start: date, end: date, *, last_trading_day: date | None
) -> tuple[KisCreditBalance, ...]:
    """query(인자)로 신용 잔고를 끝 결제일에서 30줄씩 뒤로 이어 받아 매매일이 start~end인 줄을 준다.

    @doc: knowledge/semantic/design/Connectors.md#6117-투자자별-매매-공매도-신용-잔고-대차-거래
    """

    def ask(cursor: date) -> tuple[list[dict[str, object]], str]:
        payload, tr_cont = query(
            {
                "FID_COND_MRKT_DIV_CODE": "J",
                "FID_COND_SCR_DIV_CODE": "20476",
                "FID_INPUT_ISCD": symbol,
                "FID_INPUT_DATE_1": cursor.strftime("%Y%m%d"),
            }
        )
        return _rows(CREDIT_TR_ID, payload, "output"), tr_cont

    def read(row: dict[str, object]) -> tuple[date, date, KisCreditBalance] | None:
        deal = _date(CREDIT_TR_ID, row, "deal_date")
        settle = _date(CREDIT_TR_ID, row, "stlm_date")
        if deal is None:
            return None
        if settle is None or settle < deal:
            raise malformed_error(f"{CREDIT_TR_ID} row of {symbol} on {deal} has no usable settlement date")
        value = KisCreditBalance(
            symbol=symbol,
            deal_date=deal,
            settle_date=settle,
            loan=_credit_side(row, "whol_loan"),
            lending=_credit_side(row, "whol_stln"),
        )
        return deal, settle, value

    return _backward(
        CREDIT_TR_ID, symbol, start, end, end + _CREDIT_LEAD, last_trading_day, _CREDIT_PAGE, ask, read
    )


def fetch_loan_trades(
    query: Query, symbol: str, start: date, end: date, *, last_trading_day: date | None
) -> tuple[KisLoanTrade, ...]:
    """query(인자)로 대차 거래를 끝에서 100거래일씩 뒤로 이어 받아 start~end의 줄을 날짜 차례로 준다.

    @doc: knowledge/semantic/design/Connectors.md#6117-투자자별-매매-공매도-신용-잔고-대차-거래
    """

    def ask(cursor: date) -> tuple[list[dict[str, object]], str]:
        payload, tr_cont = query(
            {
                "MRKT_DIV_CLS_CODE": "3",
                "MKSC_SHRN_ISCD": symbol,
                "START_DATE": start.strftime("%Y%m%d"),
                "END_DATE": cursor.strftime("%Y%m%d"),
                "CTS": "",
            }
        )
        return _rows(LOAN_TR_ID, payload, "output1"), tr_cont

    def read(row: dict[str, object]) -> tuple[date, date, KisLoanTrade] | None:
        day = _date(LOAN_TR_ID, row, "bsop_date")
        if day is None:
            return None
        value = KisLoanTrade(
            symbol=symbol,
            date=day,
            new_qty=_integer(LOAN_TR_ID, row, "new_stcn"),
            repaid_qty=_integer(LOAN_TR_ID, row, "rdmp_stcn"),
            balance_qty=_integer(LOAN_TR_ID, row, "rmnd_stcn"),
            balance_value_mil=_integer(LOAN_TR_ID, row, "rmnd_amt"),
        )
        return day, day, value

    return _backward(
        LOAN_TR_ID, symbol, start, end, end, last_trading_day, _LOAN_PAGE, ask, read, more_marks=True
    )
