"""한국투자증권 Open API와 종목 마스터 파일로 국내 시세를 주는 시장 데이터 구현.

@doc: knowledge/semantic/design/Connectors.md#61-한국투자증권-시장-데이터
"""

import enum
import hashlib
import io
import json
import logging
import os
import re
import time as _time
import urllib.parse
import zipfile
from collections.abc import Callable, Iterable, Iterator, Mapping
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from datetime import time as clock_time
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import ClassVar

from roboframework.market import (
    AssetClass,
    Bar,
    BarInterval,
    Instrument,
    InstrumentInfo,
    Market,
    require_aware,
    require_decimal,
    require_text,
)
from roboframework.marketdata.files import write_private_file
from roboframework.marketdata.http import (
    LARGE_TOTAL_SECONDS,
    STOPPED_CODE,
    HttpRequest,
    HttpResponse,
    http_failure_kind,
    require_callable,
    require_secret,
    send_request,
    urllib_http,
)
from roboframework.marketdata.kis_dividends import (
    DIVIDEND_PATH,
    DIVIDEND_TR_ID,
    KisDividend,
    fetch_dividends,
)
from roboframework.marketdata.kis_flows import (
    CREDIT_PATH,
    CREDIT_TR_ID,
    INVESTOR_PATH,
    INVESTOR_TR_ID,
    LOAN_PATH,
    LOAN_TR_ID,
    SHORT_PATH,
    SHORT_TR_ID,
    KisCreditBalance,
    KisInvestorTrades,
    KisLoanTrade,
    KisShortSale,
    fetch_credit_balances,
    fetch_investor_trades,
    fetch_loan_trades,
    fetch_short_sales,
)
from roboframework.marketdata.pacing import CallPacer, require_duration
from roboframework.marketdata.source import (
    FailureKind,
    InstrumentNotFoundError,
    MarketDataError,
    MarketDataSource,
    UnsupportedRequestError,
    malformed_error,
)

_LOG = logging.getLogger(__name__)
_KST = Market.KR.timezone

_RATE_LIMIT_CODE = "EGW00201"
_LEDGER_RATE_LIMIT_CODE = "EGW00215"
# 키나 권한 문제인 다른 AUTH 코드는 토큰을 새로 받아도 풀리지 않는다.
_TOKEN_REJECTED_CODES = frozenset({"EGW00121", "EGW00122", "EGW00123"})
# 설계의 코드표와 같다. 없는 코드는 UNKNOWN이다.
_FAILURE_KINDS = {
    "EGW00001": FailureKind.TRANSIENT,
    "EGW00002": FailureKind.TRANSIENT,
    "EGW00003": FailureKind.AUTH,
    "EGW00004": FailureKind.AUTH,
    "EGW00102": FailureKind.AUTH,
    "EGW00103": FailureKind.AUTH,
    "EGW00104": FailureKind.AUTH,
    "EGW00105": FailureKind.AUTH,
    "EGW00121": FailureKind.AUTH,
    "EGW00122": FailureKind.AUTH,
    "EGW00123": FailureKind.AUTH,
    "EGW00133": FailureKind.RATE_LIMIT,
    "EGW00201": FailureKind.RATE_LIMIT,
    "EGW00202": FailureKind.TRANSIENT,
    "EGW00203": FailureKind.TRANSIENT,
    "EGW00205": FailureKind.AUTH,
    "EGW00206": FailureKind.AUTH,
    "EGW00207": FailureKind.AUTH,
    "EGW00215": FailureKind.RATE_LIMIT,
    "EGW00300": FailureKind.TRANSIENT,
    "EGW00301": FailureKind.TRANSIENT,
    "EGW00302": FailureKind.TRANSIENT,
    "EGW00304": FailureKind.AUTH,
    "EGW00316": FailureKind.TRANSIENT,
    "OPSQ0001": FailureKind.TRANSIENT,
    "OPSQ0010": FailureKind.TRANSIENT,
    "OPSQ0011": FailureKind.TRANSIENT,
    "OPSQ2003": FailureKind.TRANSIENT,
    "OPSQ3001": FailureKind.TRANSIENT,
    "OPSQ3002": FailureKind.TRANSIENT,
    "OPSQ3004": FailureKind.TRANSIENT,
    "KIER2620": FailureKind.INSTRUMENT,
}
_TOKEN_PATH = "/oauth2/tokenP"
_TOKEN_REFRESH_MARGIN = timedelta(minutes=5)
# 토큰 파일에서 주인을 적는 칸. 시세와 모의의 파일에는 없다.
_TOKEN_OWNER = "owner"

_MINUTE_TR_ID = "FHKST03010230"
_MINUTE_PATH = "/uapi/domestic-stock/v1/quotations/inquire-time-dailychartprice"
# 장이 끝나는 시각을 쓰면 거래 시간이 늘었을 때 뒤쪽 봉이 조용히 빠진다.
_MINUTE_FIRST_CURSOR = clock_time(23, 59)

_DAILY_TR_ID = "FHKST03010100"
_DAILY_PATH = "/uapi/domestic-stock/v1/quotations/inquire-daily-itemchartprice"
# 달력 100일 안의 거래일은 100일을 넘지 않으므로, 한 번에 100건인 응답이 잘리지 않는다.
_DAILY_WINDOW_DAYS = 100
_NO_EX_CODE = "00"
_SPLIT_PERCENT_UNIT = Decimal("1E-8")
_MAX_SPLIT_PERCENT = Decimal("1E+11")

_STOCK_INFO_TR_ID = "CTPF1002R"
_STOCK_INFO_PATH = "/uapi/domestic-stock/v1/quotations/search-stock-info"
_SECURITY_GROUP = re.compile(r"[A-Z]{2}")

_ETF_TR_ID = "FHKST121600C0"
_ETF_PATH = "/uapi/etfetn/v1/quotations/inquire-component-stock-price"
_ETF_SCREEN_CODE = "11216"

_INDEX_TR_ID = "FHKUP03500100"
_INDEX_PATH = "/uapi/domestic-stock/v1/quotations/inquire-daily-indexchartprice"
# 달력 50일 안의 거래일은 50일을 넘지 않으므로, 한 번에 50건인 응답이 잘리지 않는다.
_INDEX_WINDOW_DAYS = 50

_RATE_TR_ID = "FHKST03030100"
_RATE_PATH = "/uapi/overseas-price/v1/quotations/inquire-daily-chartprice"
_CD91_CODE = "Y0112"
_CD91_NAME = "CD(91일)"  # 응답의 이름에서 공백을 뺀 것
# 한 번에 오는 건수의 한도를 모른다. 확인한 62건을 넘지 않게 나눈다.
_RATE_WINDOW_DAYS = 60

# 시세 연결이 보낼 수 있는 요청(방법, 거래 ID, 경로) 전부. 여기 없는 것은 HTTP를 부르기 전에 막는다.
# @doc: knowledge/semantic/design/Connectors.md#612-http와-호출-간격
MARKET_QUERIES: frozenset[tuple[str, str, str]] = frozenset(
    {
        ("GET", _MINUTE_TR_ID, _MINUTE_PATH),
        ("GET", _DAILY_TR_ID, _DAILY_PATH),
        ("GET", _STOCK_INFO_TR_ID, _STOCK_INFO_PATH),
        ("GET", _ETF_TR_ID, _ETF_PATH),
        ("GET", _INDEX_TR_ID, _INDEX_PATH),
        ("GET", _RATE_TR_ID, _RATE_PATH),
        ("GET", DIVIDEND_TR_ID, DIVIDEND_PATH),
        ("GET", INVESTOR_TR_ID, INVESTOR_PATH),
        ("GET", SHORT_TR_ID, SHORT_PATH),
        ("GET", CREDIT_TR_ID, CREDIT_PATH),
        ("GET", LOAN_TR_ID, LOAN_PATH),
    }
)
# 표에 없는 요청을 막은 예외의 code.
# @doc: knowledge/semantic/design/Connectors.md#612-http와-호출-간격
NOT_ALLOWED_CODE = "not_allowed"

_MASTER_BASE_URL = "https://new.real.download.dws.co.kr/common/master/"
_GROUP_ASSET_CLASSES = {"ST": AssetClass.STOCK, "EF": AssetClass.ETF}
_TRADABLE_ASSET_CLASSES = frozenset({AssetClass.STOCK, AssetClass.ETF})


class KisEnvironment(enum.StrEnum):
    """실전·모의 환경. domain 속성이 그 환경의 API 주소다.

    @doc: knowledge/semantic/design/Connectors.md#611-만들기
    """

    LIVE = "LIVE"
    PAPER = "PAPER"

    @property
    def domain(self) -> str:
        """환경의 API 주소."""
        return _DOMAINS[self]


class KisChangeSign(enum.StrEnum):
    """전일 대비 부호. 한국투자증권의 한 글자 코드다.

    @doc: knowledge/semantic/design/Connectors.md#645-돌려주는-값
    """

    UPPER_LIMIT = "1"
    RISE = "2"
    FLAT = "3"
    LOWER_LIMIT = "4"
    FALL = "5"


def change_sign_or_none(value: object) -> KisChangeSign | None:
    """부호 코드를 읽는다. 비었거나 모르는 값은 None이다(정상으로 여기지 않는다).

    @doc: knowledge/semantic/design/Connectors.md#645-돌려주는-값
    """
    if not isinstance(value, str):
        return None
    try:
        return KisChangeSign(value.strip())
    except ValueError:
        return None


def halted_or_none(value: object) -> bool | None:
    """거래정지 여부 Y/N을 읽는다. 그 밖의 값은 None(모름)이다.

    @doc: knowledge/semantic/design/Connectors.md#645-돌려주는-값
    """
    text = value.strip() if isinstance(value, str) else None
    return {"Y": True, "N": False}.get(text or "")


@dataclass(frozen=True, slots=True, kw_only=True)
class KisTradingStatus:
    """종목 하나의 거래정지 여부와 그날의 가격 제한폭. 모르는 값은 None이다.

    @doc: knowledge/semantic/design/Connectors.md#6115-거래정지와-가격-제한폭
    """

    symbol: str
    checked_at: datetime
    halted: bool | None
    upper_limit: Decimal | None
    lower_limit: Decimal | None
    previous_close: Decimal | None
    change_sign: KisChangeSign | None

    def __post_init__(self) -> None:
        require_text(self.symbol, "symbol")
        require_aware(self.checked_at, "checked_at")
        if self.halted is not None and not isinstance(self.halted, bool):
            raise TypeError(f"halted must be bool or None, got {type(self.halted).__name__}")
        for name in ("upper_limit", "lower_limit", "previous_close"):
            value = getattr(self, name)
            if value is not None and require_decimal(value, name) <= 0:
                raise ValueError(f"{name} must be positive, got {value}")
        if self.change_sign is not None and not isinstance(self.change_sign, KisChangeSign):
            raise TypeError("change_sign must be KisChangeSign or None")


_DOMAINS = {
    KisEnvironment.LIVE: "https://openapi.koreainvestment.com:9443",
    KisEnvironment.PAPER: "https://openapivts.koreainvestment.com:29443",
}
_DEFAULT_CALL_INTERVALS = {
    KisEnvironment.LIVE: timedelta(milliseconds=60),
    KisEnvironment.PAPER: timedelta(milliseconds=1100),
}


class KisIndex(enum.StrEnum):
    """마스터 파일로 구성 종목을 알 수 있는 지수.

    @doc: knowledge/semantic/design/Connectors.md#618-지수-구성-종목
    """

    KOSPI200 = "KOSPI200"
    KOSDAQ150 = "KOSDAQ150"


class KisIndexSeries(enum.StrEnum):
    """일별 종가를 받을 수 있는 지수. code 속성이 업종 코드다.

    @doc: knowledge/semantic/design/Connectors.md#6111-지수-일별-종가
    """

    KOSPI = "KOSPI"
    KOSPI200 = "KOSPI200"

    @property
    def code(self) -> str:
        """국내주식업종기간별시세에 넣는 업종 코드."""
        return _INDEX_CODES[self]


_INDEX_CODES = {
    KisIndexSeries.KOSPI: "0001",
    # 공식 예제의 업종 코드 설명(2001:코스피200)에서 왔고, 실전 키로 불러 확인했다(실제응답확인.md).
    KisIndexSeries.KOSPI200: "2001",
}


class KisMasterFile(enum.StrEnum):
    """받을 수 있는 마스터 파일. 값은 압축 안의 파일 이름이다.

    @doc: knowledge/semantic/design/Connectors.md#6113-마스터-파일-원본
    """

    THEME = "theme_code.mst"
    SECTOR = "idxcode.mst"
    KOSPI = "kospi_code.mst"
    KOSDAQ = "kosdaq_code.mst"


class KisApiError(MarketDataError):
    """한국투자증권 API가 실패를 알렸다. code는 응답 코드다.

    @doc: knowledge/semantic/design/Connectors.md#612-http와-호출-간격
    """


@dataclass(frozen=True, slots=True, kw_only=True)
class _Token:
    access_token: str = field(repr=False)
    expires_at: datetime
    fingerprint: str

    @classmethod
    def from_json(cls, data: object) -> "_Token":
        if not isinstance(data, dict):
            raise ValueError("token file must hold a JSON object")
        access_token = data.get("access_token")
        expires_at = data.get("expires_at")
        fingerprint = data.get("key_fingerprint")
        if not isinstance(access_token, str) or not access_token:
            raise ValueError("token file has no access token")
        if not isinstance(expires_at, str) or not isinstance(fingerprint, str):
            raise ValueError("token file has no expiry or fingerprint")
        expiry = datetime.fromisoformat(expires_at)
        if expiry.utcoffset() is None:
            raise ValueError("token expiry has no time zone")
        return cls(access_token=access_token, expires_at=expiry, fingerprint=fingerprint)

    def to_json(self) -> str:
        return json.dumps(
            {
                "access_token": self.access_token,
                "expires_at": self.expires_at.isoformat(),
                "key_fingerprint": self.fingerprint,
            }
        )


@dataclass(frozen=True, slots=True, kw_only=True)
class _MasterLayout:
    file: KisMasterFile
    exchange: str
    index: KisIndex
    tail_length: int
    index_column: int
    lot_columns: tuple[int, int]
    member_flags: Callable[[str], bool]


_KOSPI_MASTER = _MasterLayout(
    file=KisMasterFile.KOSPI,
    exchange="KOSPI",
    index=KisIndex.KOSPI200,
    tail_length=227,
    index_column=18,
    lot_columns=(50, 55),
    member_flags=lambda flag: flag not in ("", "0"),
)
_KOSDAQ_MASTER = _MasterLayout(
    file=KisMasterFile.KOSDAQ,
    exchange="KOSDAQ",
    index=KisIndex.KOSDAQ150,
    tail_length=221,
    index_column=35,
    lot_columns=(45, 50),
    member_flags=lambda flag: flag == "Y",
)
_MASTERS = (_KOSPI_MASTER, _KOSDAQ_MASTER)
# 단축 코드 9자와 표준 코드 12자 뒤에 한글 이름이 온다.
_MASTER_NAME_START = 21


@dataclass(frozen=True, slots=True, kw_only=True)
class _MasterEntry:
    info: InstrumentInfo
    in_index: bool


@dataclass(frozen=True, slots=True, kw_only=True)
class KisDailyRecord:
    """하루의 수정주가 일봉과 락 구분, 분할 비율. 체결이 없던 날은 bar가 None이다.

    @doc: knowledge/semantic/design/Connectors.md#619-일봉과-락-구분분할-비율
    """

    day: date
    bar: Bar | None
    ex_code: str | None
    split_rate: Decimal | None
    # 봉이 수정주가면 참, 원주가(get_raw_daily_records)면 거짓.
    adjusted: bool = True

    def __post_init__(self) -> None:
        if not isinstance(self.adjusted, bool):
            raise TypeError(f"adjusted must be bool, got {type(self.adjusted).__name__}")
        if not isinstance(self.day, date) or isinstance(self.day, datetime):
            raise TypeError(f"day must be date, got {type(self.day).__name__}")
        if self.bar is not None:
            if not isinstance(self.bar, Bar):
                raise TypeError(f"bar must be Bar or None, got {type(self.bar).__name__}")
            if self.bar.interval is not BarInterval.DAY:
                raise ValueError(f"bar must be a daily bar, got {self.bar.interval}")
            bar_day = self.bar.start.astimezone(self.bar.instrument.market.timezone).date()
            if bar_day != self.day:
                raise ValueError(f"bar is of {bar_day}, not {self.day}")
        if self.ex_code is not None:
            if not isinstance(self.ex_code, str):
                raise TypeError(f"ex_code must be str or None, got {type(self.ex_code).__name__}")
            if not (len(self.ex_code) == 2 and self.ex_code.isascii() and self.ex_code.isdigit()):
                raise ValueError(f"ex_code must be two digits, got {self.ex_code!r}")
        if self.split_rate is not None and require_decimal(self.split_rate, "split_rate") <= 0:
            raise ValueError(f"split_rate must be positive, got {self.split_rate}")


@dataclass(frozen=True, slots=True, kw_only=True)
class EtfComponent:
    """ETF가 담은 종목 하나와 공급원이 준 비중(0~1).

    해외 종목이 섞인 ETF는 국내 종목만 오고, 비중은 국내 종목끼리 100%로 맞춘 값이다.

    @doc: knowledge/semantic/design/Connectors.md#6114-etf-구성-종목
    """

    symbol: str
    name: str
    weight: Decimal

    def __post_init__(self) -> None:
        require_text(self.symbol, "symbol")
        require_text(self.name, "name")
        if not 0 <= require_decimal(self.weight, "weight") <= 1:
            raise ValueError(f"weight must be between 0 and 1, got {self.weight}")


@dataclass(frozen=True, slots=True, kw_only=True)
class EtfComponents:
    """공급원이 준 ETF 구성. 목록은 비중이 큰 종목만 있거나 비어 있을 수 있다.

    @doc: knowledge/semantic/design/Connectors.md#6114-etf-구성-종목
    """

    component_count: int
    components: tuple[EtfComponent, ...]

    def __post_init__(self) -> None:
        if isinstance(self.component_count, bool) or not isinstance(self.component_count, int):
            raise TypeError(
                f"component_count must be int, got {type(self.component_count).__name__}"
            )
        if self.component_count < 0:
            raise ValueError(f"component_count must not be negative, got {self.component_count}")
        if not isinstance(self.components, tuple) or not all(
            isinstance(component, EtfComponent) for component in self.components
        ):
            raise TypeError("components must be a tuple of EtfComponent")
        if len({component.symbol for component in self.components}) != len(self.components):
            raise ValueError("components must not repeat a symbol")
        if list(self.components) != sorted(self.components, key=_component_order):
            raise ValueError("components must be ordered by weight, largest first")

    @property
    def components_withheld(self) -> bool:
        """구성을 알 수 없으면 참. 담은 것이 없다는 뜻이 아니다."""
        return not self.components

    @property
    def missing_count(self) -> int:
        """공급원이 말한 구성 종목 수 가운데 목록에 없는 수."""
        return max(self.component_count - len(self.components), 0)

    @property
    def weight_sum(self) -> Decimal:
        """받은 종목의 비중 합. 1이어도 다 받은 것이 아닐 수 있어 missing_count를 함께 본다."""
        return sum((component.weight for component in self.components), Decimal(0))


def _component_order(component: EtfComponent) -> tuple[Decimal, str]:
    return -component.weight, component.symbol


@dataclass(frozen=True, slots=True, kw_only=True)
class KisReply:
    """성공한 응답 하나. payload는 본문 JSON, tr_cont는 응답 헤더의 연속 조회 표시다.

    @doc: knowledge/semantic/design/Connectors.md#612-http와-호출-간격
    """

    payload: dict[str, object] = field(repr=False)
    tr_cont: str = ""
    status: int = field(default=200, repr=False)


class KisSession:
    """한국투자증권 API의 토큰, 호출 간격, 응답 검사, 다시 부르기. 시세와 계좌 구현이 함께 쓴다.

    @doc: knowledge/semantic/design/Connectors.md#612-http와-호출-간격
    @doc: knowledge/semantic/design/Connectors.md#613-접근-토큰
    """

    # 실전 환경에서 보낼 수 있는 요청의 끝. 실전 계좌 조회의 연결(broker/kis_live.py)만 다른 표로 바꾼다.
    _live_queries: ClassVar[frozenset[tuple[str, str, str]]] = MARKET_QUERIES
    # 모의 계좌 연결만 기존 재시도 외의 일시 오류를 다시 조회한다.
    _recoverable_paper_queries: ClassVar[frozenset[tuple[str, str, str]]] = frozenset()

    def __init__(
        self,
        *,
        app_key: str,
        app_secret: str,
        token_path: str | os.PathLike[str],
        environment: KisEnvironment,
        call_interval: timedelta | None = None,
        rate_limit_wait: timedelta = timedelta(seconds=1),
        max_rate_limit_retries: int = 0,
        http: Callable[[HttpRequest], HttpResponse] | None = None,
        clock: Callable[[], datetime] | None = None,
        monotonic: Callable[[], float] | None = None,
        sleep: Callable[[float], None] | None = None,
        hidden: Iterable[str] = (),
        allowed: Iterable[tuple[str, str, str]] = MARKET_QUERIES,
        logger: logging.Logger | None = None,
    ) -> None:
        self._app_key = require_secret(app_key, "app_key")
        self._app_secret = require_secret(app_secret, "app_secret")
        if not isinstance(token_path, str | os.PathLike):
            raise TypeError(f"token_path must be a path, got {type(token_path).__name__}")
        self._token_path = Path(token_path)
        if not isinstance(environment, KisEnvironment):
            raise TypeError(f"environment must be KisEnvironment, got {type(environment).__name__}")
        self._environment = environment
        self._allowed = frozenset(allowed)
        if environment is KisEnvironment.LIVE and not all(map(self._is_live_query, self._allowed)):
            raise ValueError("a LIVE session may only send its listed queries")
        if call_interval is None:
            call_interval = _DEFAULT_CALL_INTERVALS[environment]
        self._rate_limit_wait = require_duration(rate_limit_wait, "rate_limit_wait")
        if isinstance(max_rate_limit_retries, bool) or not isinstance(max_rate_limit_retries, int):
            raise TypeError(
                f"max_rate_limit_retries must be int, got {type(max_rate_limit_retries).__name__}"
            )
        if max_rate_limit_retries < 0:
            raise ValueError(
                f"max_rate_limit_retries must not be negative, got {max_rate_limit_retries}"
            )
        self._max_rate_limit_retries = max_rate_limit_retries
        self._http = require_callable(http, "http") or urllib_http
        self._clock = require_callable(clock, "clock") or _utc_now
        self._sleep = require_callable(sleep, "sleep") or _time.sleep
        self._hidden = tuple(require_secret(text, "hidden item") for text in hidden)
        if logger is not None and not isinstance(logger, logging.Logger):
            raise TypeError(f"logger must be logging.Logger, got {type(logger).__name__}")
        self._log = logger or _LOG
        self._fingerprint = hashlib.sha256(f"{environment}:{self._app_key}".encode()).hexdigest()
        self._token: _Token | None = None
        self._pacer = CallPacer(call_interval, monotonic=monotonic, sleep=sleep)

    def __repr__(self) -> str:
        return f"KisSession(environment={self._environment})"

    @property
    def environment(self) -> KisEnvironment:
        """연결한 환경."""
        return self._environment

    @property
    def http(self) -> Callable[[HttpRequest], HttpResponse]:
        """HTTP를 보내는 함수. 키를 쓰지 않는 파일 받기에 쓴다."""
        return self._http

    def call(
        self,
        tr_id: str,
        path: str,
        *,
        method: str = "GET",
        params: Mapping[str, str] | None = None,
        body: Mapping[str, str] | None = None,
        tr_cont: str = "",
    ) -> KisReply:
        """허용 표의 요청을 보내고 성공 응답을 돌려준다. 정해진 실패만 다시 시도한다."""
        if method not in ("GET", "POST"):
            raise ValueError(f"method must be GET or POST, got {method!r}")
        asked = (method, tr_id, path)
        if not self._is_allowed(asked):
            raise UnsupportedRequestError(
                self.hide(f"{method} {tr_id} {path} is not an allowed KIS request"), code=NOT_ALLOWED_CODE
            )
        recoverable_query = (
            method == "GET" and self._environment is KisEnvironment.PAPER and asked in self._recoverable_paper_queries
        )
        if method == "GET":
            url = f"{self._environment.domain}{path}?{urllib.parse.urlencode(params or {})}"
            data = None
            described = self.hide(" ".join(f"{k}={v}" for k, v in (params or {}).items()))
        else:
            url = f"{self._environment.domain}{path}"
            data = json.dumps(dict(body or {})).encode()
            described = ""
        retries = 0
        token_is_new = False
        while True:
            token, issued = self._access_token()
            token_is_new = token_is_new or issued
            headers = {
                "content-type": "application/json; charset=utf-8",
                "authorization": f"Bearer {token}",
                "appkey": self._app_key,
                "appsecret": self._app_secret,
                "tr_id": tr_id,
                "custtype": "P",
            }
            if tr_cont:
                headers["tr_cont"] = tr_cont
            self._log.debug("%s %s", tr_id, described)
            code, status = None, None
            try:
                response, payload = self._exchange(
                    HttpRequest(method=method, url=url, headers=headers, body=data), tr_id
                )
            except MarketDataError as error:
                failure = error
            else:
                status = response.status
                if isinstance(payload, dict):
                    if payload.get("rt_cd") == "0":
                        return KisReply(payload=payload, tr_cont=_reply_tr_cont(response), status=status)
                    code = _text_or_none(payload.get("msg_cd"))
                    # 토큰을 버리기 전에 응답에 든 값을 가린다.
                    failure = self._api_error(tr_id, status, code, _text_or_none(payload.get("msg1")))
                else:
                    failure = KisApiError(
                        f"{tr_id} returned HTTP {status} without a JSON object",
                        kind=http_failure_kind(status),
                    )
            legacy_limit = code == _RATE_LIMIT_CODE
            retry_query = recoverable_query and (
                code == _LEDGER_RATE_LIMIT_CODE
                or (code is None and status == 429)
                or (failure.kind is FailureKind.TRANSIENT and failure.code != STOPPED_CODE)
            )
            if retries < self._max_rate_limit_retries and (legacy_limit or retry_query):
                retries += 1
                problem = "rate limited" if legacy_limit else "read failed temporarily"
                self._log.warning(
                    "%s %s, retry %d of %d", tr_id, problem, retries, self._max_rate_limit_retries
                )
                self._sleep(self._rate_limit_wait.total_seconds() * (1 if legacy_limit else retries))
                continue
            if code in _TOKEN_REJECTED_CODES:
                self._discard_token()
                if not token_is_new:
                    self._log.warning("%s token rejected (%s), issuing a new one", tr_id, code)
                    self._renew_token()
                    token_is_new = True
                    continue
            raise failure

    def _is_allowed(self, asked: tuple[str, str, str]) -> bool:
        # 실전이면 만들 때 받은 표와 상관없이 다시 본다.
        live = self._environment is KisEnvironment.LIVE
        return asked in self._allowed and (not live or self._is_live_query(asked))

    def _is_live_query(self, asked: tuple[str, str, str]) -> bool:
        # 실전으로는 어떤 표로도 POST를 보내지 않는다. 토큰 발급은 이 길을 지나지 않는다.
        # 주문은 실전 계좌의 연결(broker/kis_live.py)이 _is_allowed와 _before_send에서 따로 본다.
        return asked[0] == "GET" and asked in self._live_queries

    def _before_send(self, request: HttpRequest) -> None:
        """요청마다 간격을 기다린 뒤, 보내기 바로 앞에 부른다. 예외를 내면 보내지 않는다.

        자기 환경의 서버로만 보낸다. GET이 아닌 것은 토큰 발급과 모의의 요청만 보낸다. call을 거치지 않은 실전 주문도 여기서 막힌다.
        """
        home = self._environment.domain
        is_open = request.method == "GET" or self._environment is KisEnvironment.PAPER
        if request.url == home + _TOKEN_PATH or (is_open and request.url.startswith(home + "/")):
            return
        path = urllib.parse.urlsplit(request.url).path
        raise UnsupportedRequestError(
            self.hide(f"{request.method} {path} is not an allowed KIS request"), code=NOT_ALLOWED_CODE
        )

    def hide(self, text: str) -> str:
        """키, 접근 토큰, 가릴 문자열을 ***로 가린다."""
        secrets = [self._app_key, self._app_secret, *self._hidden]
        if self._token is not None:
            secrets.append(self._token.access_token)
        for secret in sorted(secrets, key=len, reverse=True):
            text = text.replace(secret, "***")
        return text

    def _api_error(
        self, label: str, status: int, code: str | None, message: str | None
    ) -> KisApiError:
        if code is None:
            kind = http_failure_kind(status)
        else:
            kind = _FAILURE_KINDS.get(code, FailureKind.UNKNOWN)
            code = self.hide(code)
        details = self.hide(message or "")
        return KisApiError(f"{label} failed: {code} {details}".rstrip(), kind=kind, code=code)

    def _exchange(self, request: HttpRequest, label: str) -> tuple[HttpResponse, object]:
        self._pacer.wait()
        self._before_send(request)
        response = send_request(self._http, request, label=label, hide=self.hide)
        try:
            payload: object = json.loads(response.body.decode("utf-8"))
        except (UnicodeDecodeError, ValueError, RecursionError):
            payload = None
        return response, payload

    def _access_token(self) -> tuple[str, bool]:
        """쓸 토큰과, 그것을 지금 새로 받았는지."""
        now = require_aware(self._clock(), "clock()")
        if self._token is None or not self._is_usable(self._token, now):
            stored = self._read_token_file()
            if stored is not None and self._is_usable(stored, now):
                self._token = stored
            else:
                return self._renew_token(), True
        return self._token.access_token, False

    def _renew_token(self) -> str:
        token = self._issue_token(require_aware(self._clock(), "clock()"))
        self._token = token
        self._write_token_file(token)
        return token.access_token

    def _is_foreign_token(self, stored: object) -> bool:
        """토큰 파일의 내용이 건드리면 안 되는 다른 연결의 것이면 참. 읽지 못한 파일은 None이다."""
        # 주인을 적은 파일은 실전 계좌의 연결(broker/kis_live.py)만 쓴다.
        return isinstance(stored, dict) and stored.get(_TOKEN_OWNER) is not None

    def _guard_token_file(self) -> None:
        # 읽기, 덮기, 지우기 앞마다 본다. 도는 사이에 파일이 바뀌었을 수 있다.
        try:
            stored: object = json.loads(self._token_path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return
        except (OSError, UnicodeDecodeError, ValueError, RecursionError):
            stored = None
        if self._is_foreign_token(stored):
            raise MarketDataError(
                "the KIS token file belongs to another connection or an old app key and was left untouched; "
                "use a separate file, or delete it if the live account key was changed",
                kind=FailureKind.STORAGE,
            )

    def _token_text(self, token: _Token) -> str:
        return token.to_json()

    def _discard_token(self) -> None:
        self._token = None
        self._guard_token_file()
        try:
            self._token_path.unlink(missing_ok=True)
        except OSError as error:
            self._log.warning("cannot delete the KIS token file: %s", type(error).__name__)

    def _is_usable(self, token: _Token, now: datetime) -> bool:
        return (
            token.fingerprint == self._fingerprint
            and now < token.expires_at - _TOKEN_REFRESH_MARGIN
        )

    def _read_token_file(self) -> _Token | None:
        self._guard_token_file()
        try:
            return _Token.from_json(json.loads(self._token_path.read_text(encoding="utf-8")))
        except FileNotFoundError:
            return None
        except (OSError, UnicodeDecodeError, ValueError, RecursionError) as error:
            self._log.warning("ignoring unreadable KIS token file: %s", type(error).__name__)
            return None

    def _write_token_file(self, token: _Token) -> None:
        self._guard_token_file()
        try:
            write_private_file(self._token_path, self._token_text(token))
        except OSError as error:
            raise MarketDataError(
                f"cannot save the KIS token file: {type(error).__name__}",
                kind=FailureKind.STORAGE,
            ) from None

    def _issue_token(self, now: datetime) -> _Token:
        body = json.dumps(
            {
                "grant_type": "client_credentials",
                "appkey": self._app_key,
                "appsecret": self._app_secret,
            }
        ).encode()
        request = HttpRequest(
            method="POST",
            url=f"{self._environment.domain}{_TOKEN_PATH}",
            headers={"content-type": "application/json; charset=utf-8"},
            body=body,
        )
        response, payload = self._exchange(request, "token")
        status = response.status
        if not isinstance(payload, dict):
            raise KisApiError(
                f"token request returned HTTP {status} without a JSON object",
                kind=http_failure_kind(status),
            )
        access_token = payload.get("access_token")
        if not isinstance(access_token, str) or not access_token:
            code = _text_or_none(payload.get("error_code"))
            description = _text_or_none(payload.get("error_description"))
            raise self._api_error("token request", status, code, description)
        token = _Token(
            access_token=access_token,
            expires_at=_token_expiry(payload, now),
            fingerprint=self._fingerprint,
        )
        self._log.info("issued a KIS access token valid until %s", token.expires_at.isoformat())
        return token


class KisMarketDataSource(MarketDataSource):
    """한국투자증권 시장 데이터 공급원. 국내 주식·ETF의 종목 목록과 시세, 지수 종가, 금리를 준다.

    @doc: knowledge/semantic/design/Connectors.md#611-만들기
    """

    def __init__(
        self,
        *,
        app_key: str,
        app_secret: str,
        token_path: str | os.PathLike[str],
        environment: KisEnvironment = KisEnvironment.LIVE,
        call_interval: timedelta | None = None,
        rate_limit_wait: timedelta = timedelta(seconds=1),
        max_rate_limit_retries: int = 0,
        http: Callable[[HttpRequest], HttpResponse] | None = None,
        clock: Callable[[], datetime] | None = None,
        monotonic: Callable[[], float] | None = None,
        sleep: Callable[[float], None] | None = None,
    ) -> None:
        self._session = KisSession(
            app_key=app_key,
            app_secret=app_secret,
            token_path=token_path,
            environment=environment,
            call_interval=call_interval,
            rate_limit_wait=rate_limit_wait,
            max_rate_limit_retries=max_rate_limit_retries,
            http=http,
            clock=clock,
            monotonic=monotonic,
            sleep=sleep,
            logger=_LOG,
        )
        self._environment = environment
        self._clock = require_callable(clock, "clock") or _utc_now

    def __repr__(self) -> str:
        return f"KisMarketDataSource(environment={self._environment})"

    @property
    def environment(self) -> KisEnvironment:
        """연결한 환경."""
        return self._environment

    @property
    def markets(self) -> frozenset[Market]:
        """국내 시장만 다룬다."""
        return frozenset({Market.KR})

    @property
    def intervals(self) -> frozenset[BarInterval]:
        """실전은 1분봉과 일봉, 모의는 일봉만 준다. 과거 분봉 조회는 모의투자 미지원이다."""
        if self._environment is KisEnvironment.PAPER:
            return frozenset({BarInterval.DAY})
        return frozenset({BarInterval.MINUTE_1, BarInterval.DAY})

    def list_index_members(self, index: KisIndex) -> tuple[InstrumentInfo, ...]:
        """지수 구성 종목을 종목 코드 순서로 돌려준다.

        @doc: knowledge/semantic/design/Connectors.md#618-지수-구성-종목
        """
        if not isinstance(index, KisIndex):
            raise TypeError(f"index must be KisIndex, got {type(index).__name__}")
        layout = next(layout for layout in _MASTERS if layout.index is index)
        members = [entry.info for entry in self._load_master(layout) if entry.in_index]
        return tuple(sorted(members, key=lambda info: info.instrument.symbol))

    def download_master(self, file: KisMasterFile) -> bytes:
        """마스터 파일의 압축 파일을 서버가 준 바이트 그대로 돌려준다. 키와 토큰을 쓰지 않는다.

        @doc: knowledge/semantic/design/Connectors.md#6113-마스터-파일-원본
        """
        if not isinstance(file, KisMasterFile):
            raise TypeError(f"file must be KisMasterFile, got {type(file).__name__}")
        body, _ = self._fetch_master(file)
        return body

    def get_daily_records(
        self, instrument: Instrument, start: datetime, end: datetime
    ) -> tuple[KisDailyRecord, ...]:
        """수정주가 일봉과 락 구분, 분할 비율을 한 번의 조회로 날짜 순서로 돌려준다.

        @doc: knowledge/semantic/design/Connectors.md#619-일봉과-락-구분분할-비율
        """
        return self._daily_records(instrument, start, end, adjusted=True)

    def get_raw_daily_records(
        self, instrument: Instrument, start: datetime, end: datetime
    ) -> tuple[KisDailyRecord, ...]:
        """원주가 일봉과 락 구분, 분할 비율을 날짜 순서로 돌려준다. 기록의 adjusted는 거짓이다.

        @doc: knowledge/semantic/design/Connectors.md#619-일봉과-락-구분분할-비율
        """
        return self._daily_records(instrument, start, end, adjusted=False)

    def _daily_records(
        self, instrument: Instrument, start: datetime, end: datetime, *, adjusted: bool
    ) -> tuple[KisDailyRecord, ...]:
        self._check_bar_request(instrument, BarInterval.DAY, start, end)
        _require_tradable(instrument)
        records: dict[date, KisDailyRecord] = {}
        for moment, row in self._daily_rows(instrument, start, end, adjusted=adjusted):
            if not start <= moment < end:
                continue
            record = _daily_record(instrument, moment, row, adjusted=adjusted)
            if records.setdefault(record.day, record) != record:
                raise malformed_error(
                    f"two different daily records of {instrument.symbol} on {record.day}"
                )
        return tuple(records[day] for day in sorted(records))

    def get_security_group(self, instrument: Instrument) -> str:
        """종목의 증권그룹 두 글자 코드를 돌려준다. 상장폐지된 종목도 된다.

        @doc: knowledge/semantic/design/Connectors.md#6110-증권그룹
        """
        if not isinstance(instrument, Instrument):
            raise TypeError(f"instrument must be Instrument, got {type(instrument).__name__}")
        self._require_live("security groups")
        self._check_market(instrument.market)
        _require_tradable(instrument)
        payload = self._query(
            _STOCK_INFO_TR_ID,
            _STOCK_INFO_PATH,
            {"PRDT_TYPE_CD": "300", "PDNO": instrument.symbol},
        )
        output = payload.get("output")
        group = output.get("scty_grp_id_cd") if isinstance(output, dict) else None
        if not isinstance(group, str):
            raise malformed_error(f"{_STOCK_INFO_TR_ID} has no security group field")
        group = group.strip()
        if not group:
            raise MarketDataError(
                f"{instrument.symbol} has no security group", kind=FailureKind.INSTRUMENT
            )
        if _SECURITY_GROUP.fullmatch(group) is None:
            raise malformed_error(f"invalid security group of {instrument.symbol}: {group!r}")
        return group

    def get_trading_status(self, instrument: Instrument) -> KisTradingStatus:
        """종목 하나가 지금 거래정지인지와 그날의 상한가·하한가를 돌려준다. 시세 조회만 부른다.

        @doc: knowledge/semantic/design/Connectors.md#6115-거래정지와-가격-제한폭
        """
        if not isinstance(instrument, Instrument):
            raise TypeError(f"instrument must be Instrument, got {type(instrument).__name__}")
        self._require_live("trading status queries")
        self._check_market(instrument.market)
        _require_tradable(instrument)
        checked_at = require_aware(self._clock(), "clock()")
        info = self._query(
            _STOCK_INFO_TR_ID,
            _STOCK_INFO_PATH,
            {"PRDT_TYPE_CD": "300", "PDNO": instrument.symbol},
        ).get("output")
        if not isinstance(info, dict):
            raise malformed_error(f"{_STOCK_INFO_TR_ID} has no output")
        today = checked_at.astimezone(_KST).date()
        prices = self._query(
            _DAILY_TR_ID,
            _DAILY_PATH,
            {
                "FID_COND_MRKT_DIV_CODE": "J",
                "FID_INPUT_ISCD": instrument.symbol,
                "FID_INPUT_DATE_1": (today - timedelta(days=7)).strftime("%Y%m%d"),
                "FID_INPUT_DATE_2": today.strftime("%Y%m%d"),
                "FID_PERIOD_DIV_CODE": "D",
                "FID_ORG_ADJ_PRC": "0",
            },
        ).get("output1")
        if not isinstance(prices, dict):
            raise malformed_error(f"{_DAILY_TR_ID} has no output1")
        return KisTradingStatus(
            symbol=instrument.symbol,
            checked_at=checked_at,
            halted=halted_or_none(info.get("tr_stop_yn")),
            upper_limit=_price_or_none(prices, "stck_mxpr"),
            lower_limit=_price_or_none(prices, "stck_llam"),
            previous_close=_price_or_none(prices, "stck_prdy_clpr"),
            change_sign=change_sign_or_none(prices.get("prdy_vrss_sign")),
        )

    def get_dividends(
        self, instrument: Instrument, start: date, end: date
    ) -> tuple[KisDividend, ...]:
        """주식·ETF 하나의 기준일이 start~end(양 끝 포함)인 배당과 분배금을 돌려준다. 폐지된 종목도 된다.

        @doc: knowledge/semantic/design/Connectors.md#6116-배당일정
        """
        if not isinstance(instrument, Instrument):
            raise TypeError(f"instrument must be Instrument, got {type(instrument).__name__}")
        _require_day_range(start, end)
        self._require_live("dividend schedules")
        self._check_market(instrument.market)
        _require_tradable(instrument)

        def query(params: Mapping[str, str]) -> tuple[dict[str, object], str]:
            reply = self._session.call(DIVIDEND_TR_ID, DIVIDEND_PATH, params=params)
            return reply.payload, reply.tr_cont

        return fetch_dividends(query, instrument.symbol, start, end)

    def _flow_query(
        self, instrument: Instrument, start: date, end: date, last_trading_day: date | None, what: str
    ) -> None:
        # 네 새 자료의 공통 검사. HTTP를 부르기 전에 한다.
        if not isinstance(instrument, Instrument):
            raise TypeError(f"instrument must be Instrument, got {type(instrument).__name__}")
        _require_day_range(start, end)
        if last_trading_day is not None and (
            isinstance(last_trading_day, datetime) or not isinstance(last_trading_day, date)
        ):
            raise TypeError("last_trading_day must be a date or None")
        self._require_live(what)
        self._check_market(instrument.market)
        _require_tradable(instrument)

    def _flow_caller(self, tr_id: str, path: str) -> Callable[[Mapping[str, str]], tuple[dict[str, object], str]]:
        def query(params: Mapping[str, str]) -> tuple[dict[str, object], str]:
            reply = self._session.call(tr_id, path, params=params)
            return reply.payload, reply.tr_cont

        return query

    def get_investor_trades(
        self, instrument: Instrument, start: date, end: date, *, last_trading_day: date | None
    ) -> tuple[KisInvestorTrades, ...]:
        """기준일이 start~end인 투자자별 매매(그날의 원래 수량, 백만 원)를 날짜 차례로 준다.

        last_trading_day(마지막 거래일, 상장 중이면 None)보다 늦은 폐지 뒤의 가짜 줄은 버린다.

        @doc: knowledge/semantic/design/Connectors.md#6117-투자자별-매매-공매도-신용-잔고-대차-거래
        """
        self._flow_query(instrument, start, end, last_trading_day, "investor trades")
        query = self._flow_caller(INVESTOR_TR_ID, INVESTOR_PATH)
        return fetch_investor_trades(query, instrument.symbol, start, end, last_trading_day=last_trading_day)

    def get_short_sales(
        self, instrument: Instrument, start: date, end: date, *, last_trading_day: date | None
    ) -> tuple[KisShortSale, ...]:
        """기준일이 start~end인 공매도 수량(주)과 금액(원)을 날짜 차례로 준다.

        @doc: knowledge/semantic/design/Connectors.md#6117-투자자별-매매-공매도-신용-잔고-대차-거래
        """
        self._flow_query(instrument, start, end, last_trading_day, "short sales")
        query = self._flow_caller(SHORT_TR_ID, SHORT_PATH)
        return fetch_short_sales(query, instrument.symbol, start, end, last_trading_day=last_trading_day)

    def get_credit_balances(
        self, instrument: Instrument, start: date, end: date, *, last_trading_day: date | None
    ) -> tuple[KisCreditBalance, ...]:
        """매매일이 start~end인 신용 잔고(융자와 대주, 만 원)를 매매일 차례로 준다.

        @doc: knowledge/semantic/design/Connectors.md#6117-투자자별-매매-공매도-신용-잔고-대차-거래
        """
        self._flow_query(instrument, start, end, last_trading_day, "credit balances")
        query = self._flow_caller(CREDIT_TR_ID, CREDIT_PATH)
        return fetch_credit_balances(query, instrument.symbol, start, end, last_trading_day=last_trading_day)

    def get_loan_trades(
        self, instrument: Instrument, start: date, end: date, *, last_trading_day: date | None
    ) -> tuple[KisLoanTrade, ...]:
        """기준일이 start~end인 대차 거래(주, 잔고 금액 백만 원)를 날짜 차례로 준다.

        @doc: knowledge/semantic/design/Connectors.md#6117-투자자별-매매-공매도-신용-잔고-대차-거래
        """
        self._flow_query(instrument, start, end, last_trading_day, "loan trades")
        query = self._flow_caller(LOAN_TR_ID, LOAN_PATH)
        return fetch_loan_trades(query, instrument.symbol, start, end, last_trading_day=last_trading_day)

    def get_etf_components(self, instrument: Instrument) -> EtfComponents:
        """국내 상장 ETF가 지금 담은 종목과 비중을 돌려준다. 목록이 전부가 아닐 수 있다.

        @doc: knowledge/semantic/design/Connectors.md#6114-etf-구성-종목
        """
        if not isinstance(instrument, Instrument):
            raise TypeError(f"instrument must be Instrument, got {type(instrument).__name__}")
        self._require_live("ETF components")
        self._check_market(instrument.market)
        if instrument.asset_class is not AssetClass.ETF:
            raise UnsupportedRequestError(f"{instrument.symbol} is not an ETF")
        payload = self._query(
            _ETF_TR_ID,
            _ETF_PATH,
            {
                "FID_COND_MRKT_DIV_CODE": "J",
                "FID_INPUT_ISCD": instrument.symbol,
                "FID_COND_SCR_DIV_CODE": _ETF_SCREEN_CODE,
            },
        )
        return _etf_components(instrument.symbol, payload)

    def get_index_closes(
        self, index: KisIndexSeries, start: date, end: date
    ) -> dict[date, Decimal]:
        """start부터 end까지(양 끝 포함) 지수 하나의 일별 종가를 날짜 순서로 돌려준다.

        @doc: knowledge/semantic/design/Connectors.md#6111-지수-일별-종가
        """
        if not isinstance(index, KisIndexSeries):
            raise TypeError(f"index must be KisIndexSeries, got {type(index).__name__}")
        _require_day_range(start, end)
        self._require_live("index closes")
        closes: dict[date, Decimal] = {}
        params = {"FID_COND_MRKT_DIV_CODE": "U", "FID_INPUT_ISCD": index.code}
        for _, rows in self._dated_rows(
            _INDEX_TR_ID, _INDEX_PATH, params, start, end, _INDEX_WINDOW_DAYS
        ):
            for day, row in rows:
                close = _decimal_field(row, "bstp_nmix_prpr")
                if close <= 0:
                    raise malformed_error(f"{index} close on {day} must be positive, got {close}")
                if closes.setdefault(day, close) != close:
                    raise malformed_error(f"two different {index} closes on {day}")
        return {day: closes[day] for day in sorted(closes)}

    def get_kospi_closes(self, start: date, end: date) -> dict[date, Decimal]:
        """start부터 end까지(양 끝 포함) KOSPI 종합 일별 종가를 날짜 순서로 돌려준다.

        @doc: knowledge/semantic/design/Connectors.md#6111-지수-일별-종가
        """
        return self.get_index_closes(KisIndexSeries.KOSPI, start, end)

    def get_kospi200_closes(self, start: date, end: date) -> dict[date, Decimal]:
        """start부터 end까지(양 끝 포함) KOSPI200 일별 종가를 날짜 순서로 돌려준다.

        @doc: knowledge/semantic/design/Connectors.md#6111-지수-일별-종가
        """
        return self.get_index_closes(KisIndexSeries.KOSPI200, start, end)

    def get_cd91_rates(self, start: date, end: date) -> dict[date, Decimal]:
        """start부터 end까지(양 끝 포함) CD 91일 금리(연이율, %)를 날짜 순서로 돌려준다.

        @doc: knowledge/semantic/design/Connectors.md#6112-cd-91일-금리
        """
        _require_day_range(start, end)
        self._require_live("interest rates")
        rates: dict[date, Decimal] = {}
        params = {"FID_COND_MRKT_DIV_CODE": "I", "FID_INPUT_ISCD": _CD91_CODE}
        for payload, rows in self._dated_rows(
            _RATE_TR_ID, _RATE_PATH, params, start, end, _RATE_WINDOW_DAYS
        ):
            output = payload.get("output1")
            name = output.get("hts_kor_isnm") if isinstance(output, dict) else None
            compact = "".join(name.split()) if isinstance(name, str) else ""
            if compact != _CD91_NAME and (compact or rows):
                raise malformed_error(f"{_CD91_CODE} is not the 91-day CD rate: {name!r}")
            for day, row in rows:
                rate = _decimal_field(row, "ovrs_nmix_prpr")
                if rates.setdefault(day, rate) != rate:
                    raise malformed_error(f"two different 91-day CD rates on {day}")
        return {day: rates[day] for day in sorted(rates)}

    def _dated_rows(
        self,
        tr_id: str,
        path: str,
        params: Mapping[str, str],
        start: date,
        end: date,
        window_days: int,
    ) -> Iterator[tuple[dict[str, object], list[tuple[date, dict[str, object]]]]]:
        """기간을 나눠 부르고, 응답마다 기간 안의 날짜가 있는 행을 함께 낸다."""
        for window_start, window_end in _date_windows(start, end, window_days):
            payload = self._query(
                tr_id,
                path,
                {
                    **params,
                    "FID_INPUT_DATE_1": window_start.strftime("%Y%m%d"),
                    "FID_INPUT_DATE_2": window_end.strftime("%Y%m%d"),
                    "FID_PERIOD_DIV_CODE": "D",
                },
            )
            if payload.get("output2") is None:
                raise malformed_error(f"{tr_id} has no output2")
            rows = []
            for row in _output_rows(payload):
                day = _row_date(row)
                if day is not None and start <= day <= end:
                    rows.append((day, row))
            yield payload, rows

    def _require_live(self, what: str) -> None:
        if self._environment is not KisEnvironment.LIVE:
            raise UnsupportedRequestError(f"{what} are not supported in {self._environment}")

    def _list_instruments(self, market: Market) -> Iterable[InstrumentInfo]:
        return [entry.info for layout in _MASTERS for entry in self._load_master(layout)]

    def _get_instrument(self, market: Market, symbol: str) -> InstrumentInfo:
        for layout in _MASTERS:
            for entry in self._load_master(layout):
                if entry.info.instrument.symbol == symbol:
                    return entry.info
        raise InstrumentNotFoundError(f"{market}:{symbol} is not in the KIS master files")

    def _get_bars(
        self, instrument: Instrument, interval: BarInterval, start: datetime, end: datetime
    ) -> Iterable[Bar]:
        _require_tradable(instrument)
        bars: dict[datetime, Bar] = {}
        if interval is BarInterval.MINUTE_1:
            self._collect_minute_bars(instrument, start, end, bars)
        elif interval is BarInterval.DAY:
            for moment, row in self._daily_rows(instrument, start, end):
                _add_bar(bars, _daily_bar(instrument, moment, row))
        else:
            raise UnsupportedRequestError(f"interval {interval} is not supported")
        return [bars[moment] for moment in sorted(bars) if start <= moment < end]

    def _collect_minute_bars(
        self, instrument: Instrument, start: datetime, end: datetime, bars: dict[datetime, Bar]
    ) -> None:
        start_local = start.astimezone(_KST)
        last_minute = (end.astimezone(_KST) - timedelta(microseconds=1)).replace(
            second=0, microsecond=0
        )
        day = last_minute.date()
        while day >= start_local.date():
            lower = max(start_local, datetime.combine(day, clock_time(0), _KST))
            cursor = min(datetime.combine(day, _MINUTE_FIRST_CURSOR, _KST), last_minute)
            if cursor >= lower:
                self._collect_minute_day(instrument, day, lower, cursor, bars)
            day -= timedelta(days=1)

    def _collect_minute_day(
        self,
        instrument: Instrument,
        day: date,
        lower: datetime,
        cursor: datetime,
        bars: dict[datetime, Bar],
    ) -> None:
        while True:
            payload = self._query(
                _MINUTE_TR_ID,
                _MINUTE_PATH,
                {
                    "FID_COND_MRKT_DIV_CODE": "J",
                    "FID_INPUT_ISCD": instrument.symbol,
                    "FID_INPUT_DATE_1": day.strftime("%Y%m%d"),
                    "FID_INPUT_HOUR_1": cursor.strftime("%H%M%S"),
                    "FID_PW_DATA_INCU_YN": "Y",
                    "FID_FAKE_TICK_INCU_YN": "",
                },
            )
            earliest: datetime | None = None
            reached_other_day = False
            for row in _output_rows(payload):
                row_day = _row_date(row)
                if row_day is None:
                    continue
                if row_day != day:
                    reached_other_day = True
                    continue
                moment = _minute_start(row, day)
                earliest = moment if earliest is None else min(earliest, moment)
                _add_bar(
                    bars,
                    _make_bar(
                        instrument, BarInterval.MINUTE_1, moment, row, "stck_prpr", "cntg_vol"
                    ),
                )
            if earliest is None or reached_other_day or earliest <= lower:
                return
            next_cursor = earliest - timedelta(minutes=1)
            if next_cursor >= cursor:
                raise malformed_error(
                    f"{_MINUTE_TR_ID} for {instrument.symbol} on {day} "
                    f"did not move before {cursor:%H%M%S}"
                )
            if next_cursor.date() != day:
                return
            cursor = next_cursor

    def _daily_rows(
        self, instrument: Instrument, start: datetime, end: datetime, *, adjusted: bool = True
    ) -> Iterator[tuple[datetime, dict[str, object]]]:
        first = start.astimezone(_KST).date()
        last = (end.astimezone(_KST) - timedelta(microseconds=1)).date()
        for window_start, window_end in _date_windows(first, last, _DAILY_WINDOW_DAYS):
            payload = self._query(
                _DAILY_TR_ID,
                _DAILY_PATH,
                {
                    "FID_COND_MRKT_DIV_CODE": "J",
                    "FID_INPUT_ISCD": instrument.symbol,
                    "FID_INPUT_DATE_1": window_start.strftime("%Y%m%d"),
                    "FID_INPUT_DATE_2": window_end.strftime("%Y%m%d"),
                    "FID_PERIOD_DIV_CODE": "D",
                    # 0: 수정주가, 1: 원주가(전체문서 발췌의 FHKST03010100 요청 표).
                    "FID_ORG_ADJ_PRC": "0" if adjusted else "1",
                },
            )
            for row in _output_rows(payload):
                row_day = _row_date(row)
                if row_day is None:
                    continue
                yield datetime.combine(row_day, clock_time(0), _KST), row

    def _query(self, tr_id: str, path: str, params: Mapping[str, str]) -> dict[str, object]:
        return self._session.call(tr_id, path, params=params).payload


    def _fetch_master(self, file: KisMasterFile) -> tuple[bytes, bytes]:
        """받은 압축 파일의 바이트와, 그 안에 든 파일의 내용."""
        request = HttpRequest(
            method="GET", url=f"{_MASTER_BASE_URL}{file}.zip", total_seconds=LARGE_TOTAL_SECONDS
        )
        response = send_request(
            self._session.http, request, label=file, hide=self._session.hide
        )
        if response.status != 200:
            # 키를 쓰지 않는 파일이므로 4xx를 인증 실패로 보지 않는다.
            raise MarketDataError(
                f"downloading {file} failed: HTTP {response.status}",
                kind=FailureKind.TRANSIENT if response.status >= 500 else FailureKind.UNKNOWN,
            )
        try:
            with zipfile.ZipFile(io.BytesIO(response.body)) as archive:
                content = archive.read(file)
        except Exception as error:
            # 깨진 압축, 암호, 모르는 압축 방식마다 zipfile이 내는 예외가 다르다.
            raise malformed_error(f"{file} is malformed: {error}") from None
        if not content.strip():
            raise malformed_error(f"{file} is empty")
        return response.body, content

    def _load_master(self, layout: _MasterLayout) -> list[_MasterEntry]:
        _, content = self._fetch_master(layout.file)
        try:
            text = content.decode("cp949")
        except UnicodeDecodeError as error:
            raise malformed_error(f"{layout.file} is malformed: {error}") from None
        entries = []
        for line in text.split("\n"):
            line = line.rstrip("\r")
            if line.strip():
                entry = _parse_master_line(line, layout)
                if entry is not None:
                    entries.append(entry)
        return entries


def _require_tradable(instrument: Instrument) -> None:
    if instrument.asset_class not in _TRADABLE_ASSET_CLASSES:
        raise UnsupportedRequestError(f"{instrument.asset_class} bars are not supported")


def _parse_master_line(line: str, layout: _MasterLayout) -> _MasterEntry | None:
    if len(line) <= layout.tail_length + _MASTER_NAME_START:
        raise malformed_error(f"{layout.file} has a line shorter than its layout")
    head, tail = line[: -layout.tail_length], line[-layout.tail_length :]
    asset_class = _GROUP_ASSET_CLASSES.get(tail[0:2])
    if asset_class is None:
        return None
    symbol = head[0:9].rstrip()
    lot_text = tail[layout.lot_columns[0] : layout.lot_columns[1]].strip()
    if lot_text and not (lot_text.isascii() and lot_text.isdigit()):
        raise malformed_error(f"{layout.file} has a non-numeric lot size for {symbol!r}")
    lot_size = int(lot_text) if lot_text else 0
    try:
        info = InstrumentInfo(
            instrument=Instrument(market=Market.KR, symbol=symbol, asset_class=asset_class),
            name=head[_MASTER_NAME_START:].strip(),
            lot_size=Decimal(lot_size or 1),
            exchange=layout.exchange,
        )
    except (TypeError, ValueError) as error:
        raise malformed_error(f"{layout.file} has an invalid row for {symbol!r}: {error}") from None
    flag = tail[layout.index_column].strip()
    return _MasterEntry(info=info, in_index=layout.member_flags(flag))


def _require_day_range(start: date, end: date) -> None:
    for value, name in ((start, "start"), (end, "end")):
        if not isinstance(value, date) or isinstance(value, datetime):
            raise TypeError(f"{name} must be date, got {type(value).__name__}")
    if start > end:
        raise ValueError(f"start {start} must not be after end {end}")


def _date_windows(first: date, last: date, days: int) -> Iterator[tuple[date, date]]:
    """first부터 last까지(양 끝 포함)를 days일씩 나눈 구간을 오랜 것부터 낸다."""
    start = first
    while start <= last:
        end = min(start + timedelta(days=days - 1), last)
        yield start, end
        start = end + timedelta(days=1)


def _output_rows(payload: Mapping[str, object]) -> list[object]:
    rows = payload.get("output2")
    if rows is None:
        return []
    if not isinstance(rows, list):
        raise malformed_error(f"output2 must be a list, got {type(rows).__name__}")
    return rows


def _row_date(row: object) -> date | None:
    if not isinstance(row, dict):
        raise malformed_error(f"response row must be an object, got {type(row).__name__}")
    value = row.get("stck_bsop_date")
    if value is None or value == "":
        return None
    try:
        return datetime.strptime(str(value), "%Y%m%d").date()
    except ValueError:
        raise malformed_error(f"invalid business date {value!r}") from None


def _minute_start(row: dict[str, object], day: date) -> datetime:
    value = row.get("stck_cntg_hour")
    try:
        moment = datetime.strptime(str(value), "%H%M%S").time()
    except ValueError:
        raise malformed_error(f"invalid minute bar time {value!r}") from None
    if moment.second != 0:
        raise malformed_error(f"minute bar time {value!r} is not on a minute")
    return datetime.combine(day, moment, _KST)


def _make_bar(
    instrument: Instrument,
    interval: BarInterval,
    start: datetime,
    row: dict[str, object],
    close_field: str,
    volume_field: str,
) -> Bar | None:
    prices = {
        "open": _decimal_field(row, "stck_oprc"),
        "high": _decimal_field(row, "stck_hgpr"),
        "low": _decimal_field(row, "stck_lwpr"),
        "close": _decimal_field(row, close_field),
    }
    if any(price == 0 for price in prices.values()):
        return None
    volume = _decimal_field(row, volume_field)
    try:
        return Bar(instrument=instrument, interval=interval, start=start, volume=volume, **prices)
    except (TypeError, ValueError) as error:
        if volume == 0:
            return None  # 체결이 없던 구간은 가격이 서로 맞지 않게 오기도 한다.
        raise malformed_error(
            f"invalid {interval} bar of {instrument.symbol} at {start.isoformat()}: {error}"
        ) from None


def _daily_bar(instrument: Instrument, start: datetime, row: dict[str, object]) -> Bar | None:
    """거래량이 0인 날은 None. 그런 날은 종가가 고가보다 높을 수도 있어 가격을 검사하지 않는다."""
    if _decimal_field(row, "acml_vol") == 0:
        return None
    return _make_bar(instrument, BarInterval.DAY, start, row, "stck_clpr", "acml_vol")


def _daily_record(
    instrument: Instrument, start: datetime, row: dict[str, object], *, adjusted: bool = True
) -> KisDailyRecord:
    ex_code = row.get("flng_cls_code")
    if not isinstance(ex_code, str):
        raise malformed_error(f"flng_cls_code must be a string, got {type(ex_code).__name__}")
    ex_code = ex_code.strip()
    split_rate = None
    if row.get("prtt_rate") != "":
        split_rate = _split_rate(_decimal_field(row, "prtt_rate"))
    bar = _daily_bar(instrument, start, row)
    try:
        return KisDailyRecord(
            day=start.date(),
            bar=bar,
            ex_code=None if ex_code in ("", _NO_EX_CODE) else ex_code,
            split_rate=split_rate,
            adjusted=adjusted,
        )
    except ValueError as error:
        raise malformed_error(
            f"invalid daily record of {instrument.symbol} on {start.date()}: {error}"
        ) from None


def _split_rate(percent: Decimal) -> Decimal | None:
    """기준가가 바뀐 백분율을 기준가 ÷ 전일 종가인 비율로 바꾼다. 바뀌지 않았으면 None."""
    if percent == 0:
        return None
    # 비율은 소수 10자리로 저장하므로 백분율은 8자리까지만 정확히 담긴다.
    if abs(percent) >= _MAX_SPLIT_PERCENT or percent != percent.quantize(_SPLIT_PERCENT_UNIT):
        raise malformed_error(f"prtt_rate cannot be stored exactly: {percent}")
    ratio = 1 + percent / 100
    if ratio <= 0:
        raise malformed_error(f"prtt_rate leaves no positive price: {percent}")
    return ratio


def _etf_components(symbol: str, payload: Mapping[str, object]) -> EtfComponents:
    output = payload.get("output1")
    count = output.get("etf_cnfg_issu_cnt") if isinstance(output, dict) else None
    count = count.strip() if isinstance(count, str) else ""
    if not (count.isascii() and count.isdigit()):
        raise malformed_error(f"{_ETF_TR_ID} has no component count for {symbol}")
    if payload.get("output2") is None:
        raise malformed_error(f"{_ETF_TR_ID} has no output2")
    # 같은 종목의 같은 행은 하나로 합친다. 값이 다르면 아래의 검사가 거부한다.
    components: set[EtfComponent] = set()
    try:
        for row in _output_rows(payload):
            component = _etf_component(row)
            if component is not None:
                components.add(component)
        return EtfComponents(
            component_count=int(count),
            components=tuple(sorted(components, key=_component_order)),
        )
    except (TypeError, ValueError) as error:
        raise malformed_error(f"invalid components of {symbol}: {error}") from None


def _etf_component(row: object) -> EtfComponent | None:
    """종목 코드가 빈 행은 종목에 이을 수 없으므로 None."""
    if not isinstance(row, dict):
        raise malformed_error(f"response row must be an object, got {type(row).__name__}")
    symbol, name = row.get("stck_shrn_iscd"), row.get("hts_kor_isnm")
    if not isinstance(symbol, str) or not isinstance(name, str):
        raise malformed_error("ETF component has no symbol or name field")
    if not symbol.strip():
        return None
    return EtfComponent(
        symbol=symbol.strip(),
        name=name.strip(),
        weight=_decimal_field(row, "etf_cnfg_issu_rlim") / 100,
    )


def _decimal_field(row: dict[str, object], name: str) -> Decimal:
    value = row.get(name)
    if not isinstance(value, str):
        raise malformed_error(f"{name} must be a numeric string, got {type(value).__name__}")
    try:
        number = Decimal(value.strip())
    except InvalidOperation:
        raise malformed_error(f"{name} is not a number: {value!r}") from None
    if not number.is_finite():
        raise malformed_error(f"{name} is not finite: {value!r}")
    return number


def _price_or_none(row: dict[str, object], name: str) -> Decimal | None:
    """가격 칸. 비었거나 0이면 None, 숫자가 아니거나 음수면 MALFORMED."""
    value = row.get(name)
    if value is None or (isinstance(value, str) and not value.strip()):
        return None
    number = _decimal_field(row, name)
    if number < 0:
        raise malformed_error(f"{name} is negative: {value!r}")
    return number if number > 0 else None


def _add_bar(bars: dict[datetime, Bar], bar: Bar | None) -> None:
    if bar is None:
        return
    existing = bars.get(bar.start)
    if existing is None:
        bars[bar.start] = bar
    elif existing != bar:
        raise malformed_error(f"two different bars at {bar.start.isoformat()}")


def _token_expiry(payload: Mapping[str, object], now: datetime) -> datetime:
    expired = payload.get("access_token_token_expired")
    if isinstance(expired, str):
        try:
            return datetime.strptime(expired, "%Y-%m-%d %H:%M:%S").replace(tzinfo=_KST)
        except ValueError:
            pass
    seconds = payload.get("expires_in")
    try:
        if isinstance(seconds, str) and seconds.isascii() and seconds.isdigit():
            seconds = int(seconds)
        if isinstance(seconds, int) and not isinstance(seconds, bool) and seconds > 0:
            return now + timedelta(seconds=seconds)
    except (OverflowError, ValueError):
        pass  # 날짜로 나타낼 수 없이 큰 값
    raise KisApiError("token response has no usable expiry", kind=FailureKind.MALFORMED)


def _text_or_none(value: object) -> str | None:
    if isinstance(value, str) and value.strip():
        return value.strip()
    return None


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _reply_tr_cont(response: HttpResponse) -> str:
    value = response.headers.get("tr_cont", "") if isinstance(response.headers, Mapping) else ""
    return value.strip() if isinstance(value, str) else ""
