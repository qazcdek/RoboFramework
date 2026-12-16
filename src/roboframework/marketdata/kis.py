"""한국투자증권 Open API와 종목 마스터 파일로 국내 시세를 주는 시장 데이터 구현.

@doc: knowledge/semantic/design/Connectors.md#61-한국투자증권-시장-데이터
"""

import contextlib
import enum
import hashlib
import io
import json
import logging
import os
import tempfile
import time as _time
import urllib.parse
import zipfile
from collections.abc import Callable, Iterable, Iterator, Mapping
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from datetime import time as clock_time
from decimal import Decimal, InvalidOperation
from pathlib import Path

from roboframework.market import (
    AssetClass,
    Bar,
    BarInterval,
    Instrument,
    InstrumentInfo,
    Market,
    require_aware,
    require_decimal,
)
from roboframework.marketdata.http import (
    HttpRequest,
    HttpResponse,
    require_callable,
    require_secret,
    urllib_http,
)
from roboframework.marketdata.pacing import CallPacer, require_duration
from roboframework.marketdata.source import (
    InstrumentNotFoundError,
    MarketDataError,
    MarketDataSource,
    UnsupportedRequestError,
)

_LOG = logging.getLogger(__name__)
_KST = Market.KR.timezone

_RATE_LIMIT_CODE = "EGW00201"
_TOKEN_PATH = "/oauth2/tokenP"
_TOKEN_REFRESH_MARGIN = timedelta(minutes=5)

_MINUTE_TR_ID = "FHKST03010230"
_MINUTE_PATH = "/uapi/domestic-stock/v1/quotations/inquire-time-dailychartprice"
# 장이 끝나는 시각을 쓰면 거래 시간이 늘었을 때 뒤쪽 봉이 조용히 빠진다.
_MINUTE_FIRST_CURSOR = clock_time(23, 59)

_DAILY_TR_ID = "FHKST03010100"
_DAILY_PATH = "/uapi/domestic-stock/v1/quotations/inquire-daily-itemchartprice"
# 달력 100일 안의 거래일은 100일을 넘지 않으므로, 한 번에 100건인 응답이 잘리지 않는다.
_DAILY_WINDOW_DAYS = 100
_NO_EX_CODE = "00"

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


class KisApiError(MarketDataError):
    """한국투자증권 API가 실패를 알렸다. code는 응답 코드다.

    @doc: knowledge/semantic/design/Connectors.md#612-http와-호출-간격
    """

    def __init__(self, message: str, *, code: str | None = None) -> None:
        super().__init__(message)
        self.code = code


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
    file_name: str
    exchange: str
    index: KisIndex
    tail_length: int
    index_column: int
    lot_columns: tuple[int, int]
    member_flags: Callable[[str], bool]

    @property
    def url(self) -> str:
        return f"{_MASTER_BASE_URL}{self.file_name}.zip"


_KOSPI_MASTER = _MasterLayout(
    file_name="kospi_code.mst",
    exchange="KOSPI",
    index=KisIndex.KOSPI200,
    tail_length=227,
    index_column=18,
    lot_columns=(50, 55),
    member_flags=lambda flag: flag not in ("", "0"),
)
_KOSDAQ_MASTER = _MasterLayout(
    file_name="kosdaq_code.mst",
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

    def __post_init__(self) -> None:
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


class KisMarketDataSource(MarketDataSource):
    """한국투자증권 시장 데이터 공급원. 국내 주식·ETF의 종목 목록, 1분봉, 수정주가 일봉을 준다.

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
        max_rate_limit_retries: int = 5,
        http: Callable[[HttpRequest], HttpResponse] | None = None,
        clock: Callable[[], datetime] | None = None,
        monotonic: Callable[[], float] | None = None,
        sleep: Callable[[float], None] | None = None,
    ) -> None:
        self._app_key = require_secret(app_key, "app_key")
        self._app_secret = require_secret(app_secret, "app_secret")
        if not isinstance(token_path, str | os.PathLike):
            raise TypeError(f"token_path must be a path, got {type(token_path).__name__}")
        self._token_path = Path(token_path)
        if not isinstance(environment, KisEnvironment):
            raise TypeError(f"environment must be KisEnvironment, got {type(environment).__name__}")
        self._environment = environment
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
        self._fingerprint = hashlib.sha256(f"{environment}:{self._app_key}".encode()).hexdigest()
        self._token: _Token | None = None
        self._pacer = CallPacer(call_interval, monotonic=monotonic, sleep=sleep)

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

    def get_daily_records(
        self, instrument: Instrument, start: datetime, end: datetime
    ) -> tuple[KisDailyRecord, ...]:
        """수정주가 일봉과 락 구분, 분할 비율을 한 번의 조회로 날짜 순서로 돌려준다.

        @doc: knowledge/semantic/design/Connectors.md#619-일봉과-락-구분분할-비율
        """
        self._check_bar_request(instrument, BarInterval.DAY, start, end)
        _require_tradable(instrument)
        records: dict[date, KisDailyRecord] = {}
        for moment, row in self._daily_rows(instrument, start, end):
            if not start <= moment < end:
                continue
            record = _daily_record(instrument, moment, row)
            if records.setdefault(record.day, record) != record:
                raise MarketDataError(
                    f"two different daily records of {instrument.symbol} on {record.day}"
                )
        return tuple(records[day] for day in sorted(records))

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
                raise MarketDataError(
                    f"{_MINUTE_TR_ID} for {instrument.symbol} on {day} "
                    f"did not move before {cursor:%H%M%S}"
                )
            if next_cursor.date() != day:
                return
            cursor = next_cursor

    def _daily_rows(
        self, instrument: Instrument, start: datetime, end: datetime
    ) -> Iterator[tuple[datetime, dict[str, object]]]:
        first = start.astimezone(_KST).date()
        last = (end.astimezone(_KST) - timedelta(microseconds=1)).date()
        window_start = first
        while window_start <= last:
            window_end = min(window_start + timedelta(days=_DAILY_WINDOW_DAYS - 1), last)
            payload = self._query(
                _DAILY_TR_ID,
                _DAILY_PATH,
                {
                    "FID_COND_MRKT_DIV_CODE": "J",
                    "FID_INPUT_ISCD": instrument.symbol,
                    "FID_INPUT_DATE_1": window_start.strftime("%Y%m%d"),
                    "FID_INPUT_DATE_2": window_end.strftime("%Y%m%d"),
                    "FID_PERIOD_DIV_CODE": "D",
                    "FID_ORG_ADJ_PRC": "0",
                },
            )
            for row in _output_rows(payload):
                row_day = _row_date(row)
                if row_day is None:
                    continue
                yield datetime.combine(row_day, clock_time(0), _KST), row
            window_start = window_end + timedelta(days=1)

    def _query(self, tr_id: str, path: str, params: Mapping[str, str]) -> dict[str, object]:
        url = f"{self._environment.domain}{path}?{urllib.parse.urlencode(params)}"
        retries = 0
        while True:
            headers = {
                "content-type": "application/json; charset=utf-8",
                "authorization": f"Bearer {self._access_token()}",
                "appkey": self._app_key,
                "appsecret": self._app_secret,
                "tr_id": tr_id,
                "custtype": "P",
            }
            _LOG.debug("%s %s", tr_id, " ".join(f"{k}={v}" for k, v in params.items()))
            status, payload = self._exchange(HttpRequest(method="GET", url=url, headers=headers))
            if not isinstance(payload, dict):
                raise KisApiError(f"{tr_id} returned HTTP {status} without a JSON object")
            if payload.get("rt_cd") == "0":
                return payload
            code = _text_or_none(payload.get("msg_cd"))
            if code == _RATE_LIMIT_CODE and retries < self._max_rate_limit_retries:
                retries += 1
                _LOG.warning(
                    "%s rate limited, retry %d of %d", tr_id, retries, self._max_rate_limit_retries
                )
                self._sleep(self._rate_limit_wait.total_seconds())
                continue
            message = _text_or_none(payload.get("msg1")) or ""
            raise KisApiError(f"{tr_id} failed: {code} {message}".rstrip(), code=code)

    def _exchange(self, request: HttpRequest) -> tuple[int, object]:
        self._pacer.wait()
        response = self._http(request)
        if not isinstance(response, HttpResponse):
            raise MarketDataError(f"http returned {type(response).__name__}, not HttpResponse")
        try:
            payload: object = json.loads(response.body.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            payload = None
        return response.status, payload

    def _access_token(self) -> str:
        now = require_aware(self._clock(), "clock()")
        if self._token is None or not self._is_usable(self._token, now):
            stored = self._read_token_file()
            if stored is not None and self._is_usable(stored, now):
                self._token = stored
            else:
                self._token = self._issue_token(now)
                self._write_token_file(self._token)
        return self._token.access_token

    def _is_usable(self, token: _Token, now: datetime) -> bool:
        return (
            token.fingerprint == self._fingerprint
            and now < token.expires_at - _TOKEN_REFRESH_MARGIN
        )

    def _read_token_file(self) -> _Token | None:
        try:
            return _Token.from_json(json.loads(self._token_path.read_text(encoding="utf-8")))
        except FileNotFoundError:
            return None
        except (OSError, UnicodeDecodeError, ValueError) as error:
            _LOG.warning("ignoring unreadable KIS token file: %s", type(error).__name__)
            return None

    def _write_token_file(self, token: _Token) -> None:
        directory = self._token_path.parent
        try:
            directory.mkdir(mode=0o700, parents=True, exist_ok=True)
            # mkstemp은 사용자만 읽고 쓰는 권한으로 만든다.
            # 그래서 토큰이 다른 사용자에게 보이는 순간이 없다.
            descriptor, temporary = tempfile.mkstemp(
                dir=directory, prefix=f".{self._token_path.name}.", suffix=".tmp"
            )
            try:
                with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
                    handle.write(token.to_json())
                os.chmod(temporary, 0o600)
                os.replace(temporary, self._token_path)
            except BaseException:
                with contextlib.suppress(OSError):
                    os.unlink(temporary)
                raise
        except OSError as error:
            raise MarketDataError(
                f"cannot save the KIS token file: {type(error).__name__}"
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
        status, payload = self._exchange(request)
        if not isinstance(payload, dict):
            raise KisApiError(f"token request returned HTTP {status} without a JSON object")
        access_token = payload.get("access_token")
        if not isinstance(access_token, str) or not access_token:
            code = _text_or_none(payload.get("error_code"))
            description = _text_or_none(payload.get("error_description")) or ""
            raise KisApiError(f"token request failed: {code} {description}".rstrip(), code=code)
        token = _Token(
            access_token=access_token,
            expires_at=_token_expiry(payload, now),
            fingerprint=self._fingerprint,
        )
        _LOG.info("issued a KIS access token valid until %s", token.expires_at.isoformat())
        return token

    def _load_master(self, layout: _MasterLayout) -> list[_MasterEntry]:
        response = self._http(HttpRequest(method="GET", url=layout.url))
        if not isinstance(response, HttpResponse):
            raise MarketDataError(f"http returned {type(response).__name__}, not HttpResponse")
        if response.status != 200:
            raise MarketDataError(f"downloading {layout.file_name} failed: HTTP {response.status}")
        try:
            with zipfile.ZipFile(io.BytesIO(response.body)) as archive:
                text = archive.read(layout.file_name).decode("cp949")
        except (zipfile.BadZipFile, KeyError, UnicodeDecodeError) as error:
            raise MarketDataError(f"{layout.file_name} is malformed: {error}") from None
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
        raise MarketDataError(f"{layout.file_name} has a line shorter than its layout")
    head, tail = line[: -layout.tail_length], line[-layout.tail_length :]
    asset_class = _GROUP_ASSET_CLASSES.get(tail[0:2])
    if asset_class is None:
        return None
    symbol = head[0:9].rstrip()
    lot_text = tail[layout.lot_columns[0] : layout.lot_columns[1]].strip()
    if lot_text and not (lot_text.isascii() and lot_text.isdigit()):
        raise MarketDataError(f"{layout.file_name} has a non-numeric lot size for {symbol!r}")
    lot_size = int(lot_text) if lot_text else 0
    try:
        info = InstrumentInfo(
            instrument=Instrument(market=Market.KR, symbol=symbol, asset_class=asset_class),
            name=head[_MASTER_NAME_START:].strip(),
            lot_size=Decimal(lot_size or 1),
            exchange=layout.exchange,
        )
    except (TypeError, ValueError) as error:
        raise MarketDataError(
            f"{layout.file_name} has an invalid row for {symbol!r}: {error}"
        ) from None
    flag = tail[layout.index_column].strip()
    return _MasterEntry(info=info, in_index=layout.member_flags(flag))


def _output_rows(payload: Mapping[str, object]) -> list[object]:
    rows = payload.get("output2")
    if rows is None:
        return []
    if not isinstance(rows, list):
        raise MarketDataError(f"output2 must be a list, got {type(rows).__name__}")
    return rows


def _row_date(row: object) -> date | None:
    if not isinstance(row, dict):
        raise MarketDataError(f"response row must be an object, got {type(row).__name__}")
    value = row.get("stck_bsop_date")
    if value is None or value == "":
        return None
    try:
        return datetime.strptime(str(value), "%Y%m%d").date()
    except ValueError:
        raise MarketDataError(f"invalid business date {value!r}") from None


def _minute_start(row: dict[str, object], day: date) -> datetime:
    value = row.get("stck_cntg_hour")
    try:
        moment = datetime.strptime(str(value), "%H%M%S").time()
    except ValueError:
        raise MarketDataError(f"invalid minute bar time {value!r}") from None
    if moment.second != 0:
        raise MarketDataError(f"minute bar time {value!r} is not on a minute")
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
    try:
        return Bar(
            instrument=instrument,
            interval=interval,
            start=start,
            volume=_decimal_field(row, volume_field),
            **prices,
        )
    except (TypeError, ValueError) as error:
        raise MarketDataError(
            f"invalid {interval} bar of {instrument.symbol} at {start.isoformat()}: {error}"
        ) from None


def _daily_bar(instrument: Instrument, start: datetime, row: dict[str, object]) -> Bar | None:
    return _make_bar(instrument, BarInterval.DAY, start, row, "stck_clpr", "acml_vol")


def _daily_record(
    instrument: Instrument, start: datetime, row: dict[str, object]
) -> KisDailyRecord:
    ex_code = row.get("flng_cls_code")
    if not isinstance(ex_code, str):
        raise MarketDataError(f"flng_cls_code must be a string, got {type(ex_code).__name__}")
    ex_code = ex_code.strip()
    split_rate = None
    if row.get("prtt_rate") != "":
        split_rate = _decimal_field(row, "prtt_rate") or None
    bar = _daily_bar(instrument, start, row)
    try:
        return KisDailyRecord(
            day=start.date(),
            bar=bar,
            ex_code=None if ex_code in ("", _NO_EX_CODE) else ex_code,
            split_rate=split_rate,
        )
    except ValueError as error:
        raise MarketDataError(
            f"invalid daily record of {instrument.symbol} on {start.date()}: {error}"
        ) from None


def _decimal_field(row: dict[str, object], name: str) -> Decimal:
    value = row.get(name)
    if not isinstance(value, str):
        raise MarketDataError(f"{name} must be a numeric string, got {type(value).__name__}")
    try:
        number = Decimal(value.strip())
    except InvalidOperation:
        raise MarketDataError(f"{name} is not a number: {value!r}") from None
    if not number.is_finite():
        raise MarketDataError(f"{name} is not finite: {value!r}")
    return number


def _add_bar(bars: dict[datetime, Bar], bar: Bar | None) -> None:
    if bar is None:
        return
    existing = bars.get(bar.start)
    if existing is None:
        bars[bar.start] = bar
    elif existing != bar:
        raise MarketDataError(f"two different bars at {bar.start.isoformat()}")


def _token_expiry(payload: Mapping[str, object], now: datetime) -> datetime:
    expired = payload.get("access_token_token_expired")
    if isinstance(expired, str):
        try:
            return datetime.strptime(expired, "%Y-%m-%d %H:%M:%S").replace(tzinfo=_KST)
        except ValueError:
            pass
    seconds = payload.get("expires_in")
    if isinstance(seconds, str) and seconds.isascii() and seconds.isdigit():
        seconds = int(seconds)
    if isinstance(seconds, bool) or not isinstance(seconds, int) or seconds <= 0:
        raise KisApiError("token response has no expiry")
    return now + timedelta(seconds=seconds)


def _text_or_none(value: object) -> str | None:
    if isinstance(value, str) and value.strip():
        return value.strip()
    return None


def _utc_now() -> datetime:
    return datetime.now(UTC)
