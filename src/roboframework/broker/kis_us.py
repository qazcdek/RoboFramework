"""한국투자증권 미국 모의 보유 조회.

@doc: knowledge/semantic/design/Connectors.md#58-한국투자증권-미국-모의-보유-조회
"""

import os
import re
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from threading import Lock
from urllib.parse import urlsplit

from roboframework.broker.kis_account import KisBrokerError, read_named, split_account, utc_now
from roboframework.market import Currency, require_aware, require_decimal, require_text
from roboframework.marketdata.http import HttpRequest, HttpResponse, require_callable, require_secret
from roboframework.marketdata.kis import KisEnvironment, KisSession
from roboframework.marketdata.source import FailureKind, MarketDataError, UnsupportedRequestError

_EXCHANGES = ("NASD", "NYSE", "AMEX")
_BALANCE_TR = "VTTS3012R"
_BALANCE_PATH = "/uapi/overseas-stock/v1/trading/inquire-balance"
_TOKEN_PATH = "/oauth2/tokenP"
# @doc: knowledge/semantic/design/Connectors.md#58-한국투자증권-미국-모의-보유-조회
US_PAPER_QUERIES = frozenset({("GET", _BALANCE_TR, _BALANCE_PATH)})
_MORE_PAGES = frozenset({"F", "M"})
_LAST_PAGES = frozenset({"D", "E"})
_MAX_PAGES = 100
_ACCOUNT_NAME = "KIS_PAPER_ACCOUNT_NO"
_ERROR_CODE = re.compile(r"[A-Z]{3,4}[0-9]{4,5}|not_allowed|stopped")
_AMOUNT = re.compile(r"[+-]?[0-9]+(?:\.[0-9]+)?")


@dataclass(frozen=True, slots=True, kw_only=True)
class KisUsHolding:
    """미국 모의 계좌의 보유 종목 하나.

    @doc: knowledge/semantic/design/Connectors.md#58-한국투자증권-미국-모의-보유-조회
    """

    symbol: str
    name: str | None
    exchange: str
    quantity: Decimal
    average_price_usd: Decimal | None
    price_usd: Decimal | None
    value_usd: Decimal | None

    def __post_init__(self) -> None:
        symbol = require_text(self.symbol, "symbol")
        if len(symbol) > 12 or any(character.isspace() for character in symbol):
            raise ValueError("invalid US ticker")
        if self.name is not None:
            require_text(self.name, "name")
        if self.exchange not in _EXCHANGES:
            raise ValueError("invalid US exchange")
        if require_decimal(self.quantity, "quantity") <= 0:
            raise ValueError("quantity must be positive")
        for field in ("average_price_usd", "price_usd", "value_usd"):
            value = getattr(self, field)
            if value is not None and require_decimal(value, field) < 0:
                raise ValueError(f"{field} must not be negative")


@dataclass(frozen=True, slots=True, kw_only=True)
class KisUsHoldingsSnapshot:
    """미국 보유 조회의 시작·완료 시각과 보유 내역.

    @doc: knowledge/semantic/design/Connectors.md#58-한국투자증권-미국-모의-보유-조회
    """

    started_at: datetime
    finished_at: datetime
    positions: tuple[KisUsHolding, ...]

    def __post_init__(self) -> None:
        started = require_aware(self.started_at, "started_at").astimezone(UTC)
        finished = require_aware(self.finished_at, "finished_at").astimezone(UTC)
        if finished < started:
            raise ValueError("finished_at must not precede started_at")
        if not isinstance(self.positions, tuple) or any(
            not isinstance(position, KisUsHolding) for position in self.positions
        ):
            raise TypeError("positions must be a tuple of KisUsHolding values")
        keys = {(position.exchange, position.symbol) for position in self.positions}
        if len(keys) != len(self.positions):
            raise ValueError("positions must not repeat an exchange and ticker")
        object.__setattr__(self, "started_at", started)
        object.__setattr__(self, "finished_at", finished)


class _UsPaperSession(KisSession):
    _recoverable_paper_queries = US_PAPER_QUERIES

    def hide(self, text: str) -> str:
        # 연속조회 키는 불투명하며 공백을 포함할 수 있으므로 인자 문자열 전체를 가린다.
        if "CTX_AREA_" in text.upper():
            return "[US holdings request details omitted]"
        return super().hide(text)

    def _before_send(self, request: HttpRequest) -> None:
        super()._before_send(request)
        if self.environment is KisEnvironment.PAPER:
            if request.method == "POST" and request.url == KisEnvironment.PAPER.domain + _TOKEN_PATH:
                return
            asked = (request.method, request.headers.get("tr_id"), urlsplit(request.url).path)
            if asked in US_PAPER_QUERIES:
                return
        raise UnsupportedRequestError("only the US paper holdings request and its authentication are allowed")


class KisUsPaperHoldings:
    """모의 도메인에서 미국 보유만 읽는다.

    @doc: knowledge/semantic/design/Connectors.md#58-한국투자증권-미국-모의-보유-조회
    """

    def __init__(
        self,
        *,
        app_key: str,
        app_secret: str,
        account_number: str,
        product_code: str = "01",
        token_path: str | os.PathLike[str],
        call_interval: timedelta | None = None,
        rate_limit_wait: timedelta = timedelta(seconds=1),
        max_rate_limit_retries: int = 3,
        http: Callable[[HttpRequest], HttpResponse] | None = None,
        clock: Callable[[], datetime] | None = None,
        monotonic: Callable[[], float] | None = None,
        sleep: Callable[[float], None] | None = None,
    ) -> None:
        account_number = require_secret(account_number, "account_number")
        product_code = require_secret(product_code, "product_code")
        if len(account_number) != 8 or len(product_code) != 2:
            raise ValueError("account number and product code must be 8 and 2 digits")
        combined = f"{account_number}-{product_code}"
        self._account_number, self._product_code = split_account(combined, _ACCOUNT_NAME)
        self._clock = require_callable(clock, "clock") or utc_now
        self._lock = Lock()
        self._session = _UsPaperSession(
            app_key=app_key,
            app_secret=app_secret,
            token_path=token_path,
            environment=KisEnvironment.PAPER,
            call_interval=call_interval,
            rate_limit_wait=rate_limit_wait,
            max_rate_limit_retries=max_rate_limit_retries,
            http=http,
            clock=self._clock,
            monotonic=monotonic,
            sleep=sleep,
            hidden=(account_number, combined, account_number + product_code),
            allowed=US_PAPER_QUERIES,
        )

    @classmethod
    def from_env(
        cls,
        *,
        token_path: str | os.PathLike[str],
        lookup: Callable[[str], str | None] | None = None,
        **options: object,
    ) -> "KisUsPaperHoldings":
        """모의 계좌와 키를 읽어 만든다."""
        if lookup is None:
            from roboframework.secrets import get_secret

            lookup = get_secret
        require_callable(lookup, "lookup")
        account, product = split_account(read_named(lookup, _ACCOUNT_NAME), _ACCOUNT_NAME)
        return cls(
            app_key=read_named(lookup, "KIS_PAPER_APP_KEY"),
            app_secret=read_named(lookup, "KIS_PAPER_APP_SECRET"),
            account_number=account,
            product_code=product,
            token_path=token_path,
            **options,  # type: ignore[arg-type]
        )

    def read_snapshot(self) -> KisUsHoldingsSnapshot:
        """세 거래소의 조회가 끝나면 보유를 돌려준다."""
        with self._lock:
            started = require_aware(self._clock(), "clock()").astimezone(UTC)
            positions = {}
            for exchange in _EXCHANGES:
                for row in self._rows(exchange):
                    holding = _parse_holding(row, exchange)
                    if holding is None:
                        continue
                    key = (holding.exchange, holding.symbol)
                    if key in positions:
                        raise _malformed("US holdings repeated an exchange and ticker")
                    positions[key] = holding
            finished = require_aware(self._clock(), "clock()").astimezone(UTC)
            return KisUsHoldingsSnapshot(
                started_at=started,
                finished_at=finished,
                positions=tuple(positions[key] for key in sorted(positions)),
            )

    def _rows(self, exchange: str) -> Iterator[dict[str, object]]:
        params = {
            "CANO": self._account_number,
            "ACNT_PRDT_CD": self._product_code,
            "OVRS_EXCG_CD": exchange,
            "TR_CRCY_CD": Currency.USD.value,
            "CTX_AREA_FK200": "",
            "CTX_AREA_NK200": "",
        }
        continuation = ""
        seen = set()
        for _ in range(_MAX_PAGES):
            try:
                reply = self._session.call(_BALANCE_TR, _BALANCE_PATH, params=params, tr_cont=continuation)
            except MarketDataError as error:
                code = error.code
                if code is not None and (
                    not _ERROR_CODE.fullmatch(code)
                    or any(key and key in code for pair in seen for key in pair)
                ):
                    code = None
                raise KisBrokerError("US paper holdings request failed", kind=error.kind, code=code) from None
            if reply.status != 200:
                raise _malformed("US holdings returned a success body with an unexpected HTTP status")
            rows = reply.payload.get("output1")
            if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
                raise _malformed("US holdings response has no valid output1 list")
            yield from rows
            if reply.tr_cont in _LAST_PAGES:
                return
            if reply.tr_cont not in _MORE_PAGES:
                raise _malformed("US holdings page did not indicate whether the exchange is complete")
            fk = _cursor(reply.payload, "ctx_area_fk200")
            nk = _cursor(reply.payload, "ctx_area_nk200")
            key = (fk.strip(), nk.strip())
            if not key[1] or key in seen:
                raise _malformed("US holdings page has no new continuation key")
            seen.add(key)
            params = {**params, "CTX_AREA_FK200": fk, "CTX_AREA_NK200": nk}
            continuation = "N"
        raise _malformed("US holdings exceeded the page limit")


def _malformed(message: str) -> KisBrokerError:
    return KisBrokerError(message, kind=FailureKind.MALFORMED)


def _cursor(payload: Mapping[str, object], key: str) -> str:
    text = payload.get(key)
    if not isinstance(text, str) or len(text) > 200:
        raise _malformed("US holdings returned an invalid continuation key")
    return text


def _text(row: Mapping[str, object], field: str) -> str | None:
    raw = row.get(field)
    if raw is None:
        return None
    if not isinstance(raw, str):
        raise _malformed(f"US holdings {field} must be a string")
    return raw.strip() or None


def _amount(row: Mapping[str, object], field: str) -> Decimal | None:
    value = _text(row, field)
    if value is None:
        return None
    if len(value) > 32 or not _AMOUNT.fullmatch(value):
        raise _malformed(f"US holdings {field} is not a valid decimal amount")
    return Decimal(value)


def _parse_holding(row: Mapping[str, object], exchange: str) -> KisUsHolding | None:
    if _text(row, "ovrs_excg_cd") != exchange or _text(row, "tr_crcy_cd") != Currency.USD:
        raise _malformed("US holdings returned a different exchange or currency")
    quantity = _amount(row, "ovrs_cblc_qty")
    if quantity is None or quantity < 0:
        raise _malformed("US holdings has no valid quantity")
    if quantity == 0:
        return None
    symbol = _text(row, "ovrs_pdno")
    if symbol is None:
        raise _malformed("US holdings has no ticker")
    try:
        return KisUsHolding(
            symbol=symbol,
            name=_text(row, "ovrs_item_name"),
            exchange=exchange,
            quantity=quantity,
            average_price_usd=_amount(row, "pchs_avg_pric"),
            price_usd=_amount(row, "now_pric2"),
            value_usd=_amount(row, "ovrs_stck_evlu_amt"),
        )
    except (ValueError, TypeError):
        raise _malformed("US holdings has an invalid ticker, quantity or USD value") from None
