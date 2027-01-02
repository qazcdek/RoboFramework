"""한국투자증권 예탁원정보(배당일정)의 값과 엄격한 읽기. 잘린 답은 기간을 나눠 다시 받는다.

@doc: knowledge/semantic/design/Connectors.md#6116-배당일정
"""

import enum
import logging
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation

from roboframework.marketdata.source import malformed_error

_LOG = logging.getLogger(__name__)
# 이만큼 왔는데 끝 표시(E)가 아니면 잘린 답으로 본다.
_PAGE_ROWS = 100

# 배당일정 조회의 거래 ID와 주소.
# @doc: knowledge/semantic/design/Connectors.md#6116-배당일정
DIVIDEND_TR_ID = "HHKDB669102C0"
DIVIDEND_PATH = "/uapi/domestic-stock/v1/ksdinfo/dividend"

# 답이 잘렸다는 표시와 끝이라는 표시(응답 머리의 tr_cont).
_TRUNCATED = frozenset({"F", "M"})
_COMPLETE = frozenset({"", "D", "E"})
_DATE_FORMATS = (
    (re.compile(r"[0-9]{8}"), "%Y%m%d"),
    (re.compile(r"[0-9]{4}/[0-9]{2}/[0-9]{2}"), "%Y/%m/%d"),
    (re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}"), "%Y-%m-%d"),
)
_NUMBER = re.compile(r"[0-9]{1,15}(?:\.[0-9]{1,8})?")
# 보통, 우선, 2우선~10우선. 끝에 '주'가 붙은 모양도 받는다.
_SHARE_KIND = re.compile(r"(보통|우선|(?:[2-9]|10)우선)주?")


class KisDividendKind(enum.StrEnum):
    """배당 종류(divi_kind). 빈칸(ETF·리츠·펀드의 분배금에 많음)은 None으로 읽는다.

    @doc: knowledge/semantic/design/Connectors.md#6116-배당일정
    """

    YEAR_END = "결산"
    QUARTER = "분기"
    HALF_YEAR = "반기"
    INTERIM = "중간"


class KisShareKind(enum.StrEnum):
    """주식 종류(stk_kind). 2우선~10우선도 우선주다. 빈칸은 None으로 읽는다.

    @doc: knowledge/semantic/design/Connectors.md#6116-배당일정
    """

    COMMON = "보통"
    PREFERRED = "우선"


@dataclass(frozen=True, slots=True, kw_only=True)
class KisDividend:
    """배당이나 분배금 하나. 금액 0은 배당 없음일 수도, 아직 정해지지 않음일 수도 있다.

    @doc: knowledge/semantic/design/Connectors.md#6116-배당일정
    """

    symbol: str
    name: str
    record_date: date
    kind: KisDividendKind | None
    share_kind: KisShareKind | None
    share_kind_text: str
    cash_per_share: Decimal | None
    cash_rate_percent: Decimal | None
    face_value: Decimal | None
    stock_rate_percent: Decimal | None
    pay_date: date | None
    stock_pay_date: date | None
    odd_pay_date: date | None

    @property
    def zero_or_undecided(self) -> bool:
        """금액이 0이나 빈칸이고 현금 지급일도 주식배당도 없는지. 배당 없음과 미정을 가릴 수 없다.

        언제부터 배당 없음으로 볼지는 쓰는 쪽이 기준일에서 지난 날로 정한다.
        """
        return (
            not self.cash_per_share
            and self.pay_date is None
            and not self.stock_rate_percent
            and self.stock_pay_date is None
            and self.odd_pay_date is None
        )

    @property
    def amount_missing(self) -> bool:
        """금액이 0이나 빈칸인데 현금 지급일이 있는지. 0원으로 읽지 않는다(배당률까지 0인 줄은 뜻을 모른다).

        액면가와 현금배당률로 메울지는 쓰는 쪽이 정한다.
        """
        return not self.cash_per_share and self.pay_date is not None


def fetch_dividends(
    query: Callable[[Mapping[str, str]], tuple[dict[str, object], str]],
    symbol: str,
    start: date,
    end: date,
) -> tuple[KisDividend, ...]:
    """query(인자)로 배당일정을 받아 기준일이 start~end(양 끝 포함)인 배당을 돌려준다.

    query는 응답 본문과 응답 머리의 tr_cont를 돌려준다. 답이 잘리면 기간을 반으로 나눠 다시 받고,
    하루짜리 기간도 잘리면 MALFORMED다.

    @doc: knowledge/semantic/design/Connectors.md#6116-배당일정
    """
    found: list[KisDividend] = []
    pending = [(start, end)]
    while pending:
        first, last = pending.pop()
        payload, tr_cont = query(
            {
                "CTS": "",
                "GB1": "0",
                "F_DT": first.strftime("%Y%m%d"),
                "T_DT": last.strftime("%Y%m%d"),
                "SHT_CD": symbol,
                "HIGH_GB": "",
            }
        )
        if tr_cont not in _TRUNCATED and tr_cont not in _COMPLETE:
            raise malformed_error(f"{DIVIDEND_TR_ID} returned an unknown tr_cont {tr_cont!r}")
        rows = payload.get("output1")
        full_page = isinstance(rows, list) and len(rows) >= _PAGE_ROWS and tr_cont != "E"
        if tr_cont in _TRUNCATED or full_page:
            if first == last:
                raise malformed_error(f"{DIVIDEND_TR_ID} is still cut off for {symbol} on {first}")
            middle = first + timedelta(days=(last - first).days // 2)
            # 뒤쪽을 먼저 쌓아 앞쪽부터 받는다.
            pending.append((middle + timedelta(days=1), last))
            pending.append((first, middle))
            continue
        for dividend in parse_dividend_rows(payload, symbol):
            if not first <= dividend.record_date <= last:
                raise malformed_error(
                    f"{DIVIDEND_TR_ID} returned {dividend.record_date} outside {first}~{last}"
                )
            if dividend in found:
                # 나눈 기간은 겹치지 않으므로 똑같은 줄은 답 안에서 온 것이다. 합치지 않는다.
                _LOG.warning(
                    "%s returned the same row twice for %s on %s",
                    DIVIDEND_TR_ID,
                    symbol,
                    dividend.record_date,
                )
            found.append(dividend)
    return tuple(sorted(found, key=_order))


def parse_dividend_rows(payload: Mapping[str, object], symbol: str) -> list[KisDividend]:
    """응답 본문의 output1을 엄격히 읽는다. 모르는 모양은 버리지 않고 MALFORMED다.

    @doc: knowledge/semantic/design/Connectors.md#6116-배당일정
    """
    rows = payload.get("output1")
    if not isinstance(rows, list):
        raise malformed_error(f"{DIVIDEND_TR_ID} output1 must be a list, got {type(rows).__name__}")
    dividends = []
    for row in rows:
        if not isinstance(row, dict):
            raise malformed_error(
                f"{DIVIDEND_TR_ID} row must be an object, got {type(row).__name__}"
            )
        got = _text(row, "sht_cd")
        if got != symbol:
            raise malformed_error(f"{DIVIDEND_TR_ID} returned {got!r} when asked for {symbol}")
        record_date = _date(row, "record_date")
        if record_date is None:
            raise malformed_error(f"{DIVIDEND_TR_ID} row of {symbol} has no record date")
        dividends.append(
            KisDividend(
                symbol=symbol,
                name=_text(row, "isin_name"),
                record_date=record_date,
                kind=_kind(row),
                share_kind=_share_kind(row),
                share_kind_text=_text(row, "stk_kind"),
                cash_per_share=_number(row, "per_sto_divi_amt"),
                cash_rate_percent=_number(row, "divi_rate"),
                face_value=_number(row, "face_val"),
                stock_rate_percent=_number(row, "stk_divi_rate"),
                pay_date=_date(row, "divi_pay_dt"),
                stock_pay_date=_date(row, "stk_div_pay_dt"),
                odd_pay_date=_date(row, "odd_pay_dt"),
            )
        )
    return dividends


def _order(dividend: KisDividend) -> tuple[date, str, str]:
    kind = dividend.kind.value if dividend.kind is not None else ""
    return dividend.record_date, kind, dividend.share_kind_text


def _text(row: Mapping[str, object], name: str) -> str:
    if name not in row:
        raise malformed_error(f"{DIVIDEND_TR_ID} row has no {name} field")
    value = row[name]
    if value is None:
        return ""
    if not isinstance(value, str):
        raise malformed_error(
            f"{DIVIDEND_TR_ID} {name} must be a string, got {type(value).__name__}"
        )
    return value.strip()


def _date(row: Mapping[str, object], name: str) -> date | None:
    text = _text(row, name)
    if not text:
        return None
    for pattern, layout in _DATE_FORMATS:
        if pattern.fullmatch(text):
            try:
                return datetime.strptime(text, layout).date()
            except ValueError:
                break
    raise malformed_error(f"{DIVIDEND_TR_ID} {name} is not a date: {text!r}")


def _number(row: Mapping[str, object], name: str) -> Decimal | None:
    text = _text(row, name)
    if not text:
        return None
    if _NUMBER.fullmatch(text) is None:
        raise malformed_error(f"{DIVIDEND_TR_ID} {name} is not a plain number: {text!r}")
    try:
        return Decimal(text)
    except InvalidOperation:
        raise malformed_error(f"{DIVIDEND_TR_ID} {name} is not a number: {text!r}") from None


def _kind(row: Mapping[str, object]) -> KisDividendKind | None:
    text = _text(row, "divi_kind")
    if not text:
        return None
    try:
        return KisDividendKind(text)
    except ValueError:
        raise malformed_error(f"{DIVIDEND_TR_ID} has an unknown dividend kind {text!r}") from None


def _share_kind(row: Mapping[str, object]) -> KisShareKind | None:
    text = _text(row, "stk_kind")
    if not text:
        return None
    match = _SHARE_KIND.fullmatch(text)
    if match is None:
        raise malformed_error(f"{DIVIDEND_TR_ID} has an unknown share kind {text!r}")
    return KisShareKind.COMMON if match.group(1) == "보통" else KisShareKind.PREFERRED
