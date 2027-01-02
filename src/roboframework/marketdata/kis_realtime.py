"""한국투자증권 실시간 웹소켓으로 국내 주식의 호가·체결과 국내 지수의 체결을 받는 연결과 시험 명령.

주문과 체결통보 TR은 받을 수 있는 목록에 없다.

@doc: knowledge/semantic/design/Connectors.md#64-한국투자증권-실시간-시세
"""

import argparse
import base64
import enum
import hashlib
import json
import logging
import os
import re
import socket
import ssl
import struct
import sys
import time as _time
import urllib.parse
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal, InvalidOperation
from typing import NoReturn, Protocol

from roboframework.market import Market, require_aware
from roboframework.marketdata.http import (
    HttpRequest,
    HttpResponse,
    http_failure_kind,
    require_callable,
    require_secret,
    send_request,
    urllib_http,
)
from roboframework.marketdata.kis import (
    KisApiError,
    KisChangeSign,
    KisEnvironment,
    KisIndexSeries,
    change_sign_or_none,
    halted_or_none,
)
from roboframework.marketdata.pacing import CallPacer, require_duration
from roboframework.marketdata.source import (
    FailureKind,
    MarketDataError,
    UnsupportedRequestError,
    malformed_error,
)

_LOG = logging.getLogger(__name__)
_KST = Market.KR.timezone

_WEBSOCKET_URLS = {
    KisEnvironment.LIVE: "ws://ops.koreainvestment.com:21000",
    KisEnvironment.PAPER: "ws://ops.koreainvestment.com:31000",
}
_APPROVAL_PATH = "/oauth2/Approval"
_APPROVAL_INTERVAL = timedelta(milliseconds=1100)
_APPROVAL_REUSE = timedelta(hours=23)
# 받은 접속키의 모양. 공식 문서가 정하지 않아 넉넉히 받고, 빈칸이나 제어 문자가 든 것만 거른다.
_APPROVAL_KEY = re.compile(r"[A-Za-z0-9._~+/=:-]{8,512}")
# 접속키 거절로 보는 등록 응답(공식 문서에서 찾지 못했고 실측 글에서 본 것).
_REFUSED_KEY_CODE = "OPSP0011"
_REFUSED_KEY_TEXT = "invalid approval"
# 거절된 접속키를 빠르게 새로 받는 수와 거듭 거절된 뒤의 쉼, 그 수를 다 쓴 뒤의 쉼, 객체 하나(하루)가 받는 키의 한도.
_QUICK_KEY_RENEWALS = 3
_REFUSED_KEY_WAIT = timedelta(minutes=10)
_SLOW_KEY_WAIT = timedelta(minutes=60)
_MAX_KEYS_ISSUED = 12
# 성공 답 뒤 이만큼 이어진 연결이 끊겨야 연이은 실패와 거절의 횟수를 0으로 되돌린다.
_ALIVE_RESET = timedelta(minutes=1)
_MAX_SUBSCRIPTIONS = 41
_PINGPONG = "PINGPONG"
_SYMBOL = re.compile(r"[0-9A-Z]{6}")
_CLOCK = re.compile(r"[0-9]{6}")
_DAY = re.compile(r"[0-9]{8}")
_LEVELS = 10
_INDEX_BY_CODE = {series.code: series for series in KisIndexSeries}

_HANDSHAKE_TIMEOUT = 10.0
_FRAME_TIMEOUT = 30.0
_WEBSOCKET_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"


class RealtimeChannel(enum.StrEnum):
    """받을 수 있는 실시간 시세. 값은 TR_ID다.

    @doc: knowledge/semantic/design/Connectors.md#641-받는-시세와-받지-않는-것
    """

    ORDER_BOOK = "H0STASP0"
    TRADE = "H0STCNT0"
    INDEX = "H0UPCNT0"


_FIELD_COUNTS = {
    RealtimeChannel.ORDER_BOOK: 45,
    RealtimeChannel.TRADE: 34,
    RealtimeChannel.INDEX: 7,
}


class RealtimeLimitError(MarketDataError):
    """등록 한도를 넘기려 했다.

    @doc: knowledge/semantic/design/Connectors.md#643-접속-등록-받기
    """


@dataclass(frozen=True, slots=True, kw_only=True)
class OrderBookLevel:
    """호가 한 단계.

    @doc: knowledge/semantic/design/Connectors.md#645-돌려주는-값
    """

    price: Decimal
    quantity: Decimal


@dataclass(frozen=True, slots=True, kw_only=True)
class OrderBook:
    """종목 하나의 10단계 호가.

    @doc: knowledge/semantic/design/Connectors.md#645-돌려주는-값
    """

    symbol: str
    at: datetime
    asks: tuple[OrderBookLevel, ...]
    bids: tuple[OrderBookLevel, ...]
    total_ask_quantity: Decimal
    total_bid_quantity: Decimal
    hour_class: str


@dataclass(frozen=True, slots=True, kw_only=True)
class Trade:
    """종목 하나의 체결 한 건.

    @doc: knowledge/semantic/design/Connectors.md#645-돌려주는-값
    """

    symbol: str
    at: datetime
    price: Decimal
    change: Decimal
    volume: Decimal
    cumulative_volume: Decimal
    best_ask: Decimal
    best_bid: Decimal
    side: str
    # 기본값은 옛 자료와 옛 코드가 깨지지 않게 하려는 것이다. None은 정상이 아니라 모름이다.
    change_sign: KisChangeSign | None = None
    halted: bool | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class IndexTick:
    """국내 지수 하나의 체결.

    @doc: knowledge/semantic/design/Connectors.md#645-돌려주는-값
    """

    index: KisIndexSeries
    at: datetime
    value: Decimal
    change: Decimal
    cumulative_volume: Decimal
    cumulative_amount: Decimal


# receive가 돌려주는 사건이다.
RealtimeEvent = OrderBook | Trade | IndexTick


class WebSocketConnection(Protocol):
    """글 메시지를 주고받는 웹소켓 연결 하나.

    @doc: knowledge/semantic/design/Connectors.md#644-웹소켓
    """

    def send_text(self, text: str) -> None:
        """글 메시지 하나를 보낸다."""

    def receive_text(self, timeout: float) -> str | None:
        """timeout초 안에 온 글 메시지 하나. 없으면 None."""

    def close(self) -> None:
        """연결을 닫는다."""


class KisRealtimeClient:
    """한국투자증권 실시간 웹소켓 세션 하나. 시세 등록·해제와 받기, 끊긴 뒤 다시 붙기를 한다.

    @doc: knowledge/semantic/design/Connectors.md#642-만들기
    @doc: knowledge/semantic/design/Connectors.md#643-접속-등록-받기
    @doc: knowledge/semantic/design/Data.md#13-실시간-호가체결지수
    """

    def __init__(
        self,
        *,
        app_key: str,
        app_secret: str,
        environment: KisEnvironment = KisEnvironment.LIVE,
        max_subscriptions: int = _MAX_SUBSCRIPTIONS,
        reconnect_wait: timedelta = timedelta(seconds=5),
        max_reconnect_wait: timedelta = timedelta(seconds=60),
        http: Callable[[HttpRequest], HttpResponse] | None = None,
        connect: Callable[[str], WebSocketConnection] | None = None,
        clock: Callable[[], datetime] | None = None,
        monotonic: Callable[[], float] | None = None,
        sleep: Callable[[float], None] | None = None,
    ) -> None:
        self._app_key = require_secret(app_key, "app_key")
        self._app_secret = require_secret(app_secret, "app_secret")
        if not isinstance(environment, KisEnvironment):
            raise TypeError(f"environment must be KisEnvironment, got {type(environment).__name__}")
        if isinstance(max_subscriptions, bool) or not isinstance(max_subscriptions, int):
            raise TypeError(
                f"max_subscriptions must be int, got {type(max_subscriptions).__name__}"
            )
        if not 1 <= max_subscriptions <= _MAX_SUBSCRIPTIONS:
            raise ValueError(f"max_subscriptions must be 1-{_MAX_SUBSCRIPTIONS}")
        self._environment = environment
        self._max_subscriptions = max_subscriptions
        self._reconnect_wait = require_duration(reconnect_wait, "reconnect_wait")
        self._max_reconnect_wait = require_duration(max_reconnect_wait, "max_reconnect_wait")
        if self._max_reconnect_wait < self._reconnect_wait:
            raise ValueError("max_reconnect_wait must not be shorter than reconnect_wait")
        self._http = require_callable(http, "http") or urllib_http
        self._connect = require_callable(connect, "connect") or open_websocket
        self._clock = require_callable(clock, "clock") or _utc_now
        self._sleep = require_callable(sleep, "sleep") or _time.sleep
        self._pacer = CallPacer(_APPROVAL_INTERVAL, monotonic=monotonic, sleep=sleep)
        self._approval_key: str | None = None
        self._approval_at: datetime | None = None
        self._connection: WebSocketConnection | None = None
        # 연이은 실패 횟수와 다음 시도 때, 그때까지 다시 낼 앞의 실패.
        self._failures = 0
        self._retry_at: datetime | None = None
        self._last_error: MarketDataError | None = None
        # 붙은 뒤 처음 성공 답(시세나 등록 성공)을 받은 때.
        self._alive_since: datetime | None = None
        self._subscriptions: dict[tuple[RealtimeChannel, str], None] = {}
        # 이어진 접속키 거절의 수, 거절로 새로 받기로 한 수와 받은 키의 수(되돌리지 않음), 그만둔 뒤 늘 다시 낼 실패.
        self._key_refusals = 0
        self._key_renewals = 0
        self._keys_issued = 0
        self._refused: KisApiError | None = None

    @classmethod
    def from_env(
        cls,
        *,
        environment: KisEnvironment = KisEnvironment.LIVE,
        lookup: Callable[[str], str | None] | None = None,
        **options: object,
    ) -> "KisRealtimeClient":
        """환경에 맞는 앱키와 앱시크릿을 이름으로 읽어 만든다.

        @doc: knowledge/semantic/design/Connectors.md#642-만들기
        """
        if lookup is None:
            from roboframework.secrets import get_secret

            lookup = get_secret
        require_callable(lookup, "lookup")
        prefix = "KIS_PAPER" if environment is KisEnvironment.PAPER else "KIS"
        return cls(
            app_key=_read_named(lookup, f"{prefix}_APP_KEY"),
            app_secret=_read_named(lookup, f"{prefix}_APP_SECRET"),
            environment=environment,
            **options,  # type: ignore[arg-type]
        )

    def __repr__(self) -> str:
        return f"KisRealtimeClient(environment={self._environment})"

    @property
    def environment(self) -> KisEnvironment:
        """연결하는 환경."""
        return self._environment

    @property
    def retry_at(self) -> datetime | None:
        """다음 시도 때. 연결의 clock으로 잰 시간대가 있는 시각이고, 기다릴 것이 없으면 None이다.

        @doc: knowledge/semantic/design/Connectors.md#643-접속-등록-받기
        """
        return self._retry_at

    @property
    def subscriptions(self) -> tuple[tuple[RealtimeChannel, str], ...]:
        """등록 목록(채널과 등록 키)."""
        return tuple(self._subscriptions)

    def subscribe(self, channel: RealtimeChannel, key: str | KisIndexSeries) -> None:
        """등록 목록에 더하고, 연결되어 있으면 바로 등록 요청을 보낸다."""
        entry = self._entry(channel, key)
        if entry in self._subscriptions:
            return
        if len(self._subscriptions) >= self._max_subscriptions:
            raise RealtimeLimitError(
                f"cannot subscribe more than {self._max_subscriptions} realtime feeds"
            )
        self._subscriptions[entry] = None
        self._register_now(entry, register=True)

    def unsubscribe(self, channel: RealtimeChannel, key: str | KisIndexSeries) -> None:
        """등록 목록에서 빼고, 연결되어 있으면 해제 요청을 보낸다."""
        entry = self._entry(channel, key)
        if entry not in self._subscriptions:
            return
        del self._subscriptions[entry]
        self._register_now(entry, register=False)

    def receive(self, timeout: float = 1.0) -> tuple[RealtimeEvent, ...]:
        """메시지 하나를 기다려 사건으로 바꾼다. 연결이 없으면 다시 붙어 다시 등록한다.

        다음 시도 때가 되기 전이면 외부를 부르지 않고 길어야 timeout만 쉰 뒤 앞의 실패를 다시 낸다.
        """
        if isinstance(timeout, bool) or not isinstance(timeout, int | float) or timeout < 0:
            raise ValueError("timeout must be a non-negative number of seconds")
        if self._refused is not None:
            # 하루에 받을 키를 다 썼다. 더 받지 않고, 부르는 쪽이 자주 부르지 않게 다음 때만 미룬다.
            now = self._now()
            if self._retry_at is None or self._retry_at <= now:
                self._retry_at = now + _SLOW_KEY_WAIT
            self._sleep(float(timeout))
            raise self._refused.with_traceback(None)
        if self._connection is None:
            if self._retry_at is not None and self._last_error is not None:
                remaining = (self._retry_at - self._now()).total_seconds()
                if remaining > 0:
                    self._sleep(min(float(timeout), remaining))
                    raise self._last_error.with_traceback(None)
            self._open()
            return ()
        try:
            text = self._connection.receive_text(timeout)
        except MarketDataError as error:
            raise self._lost(error) from None
        if text is None:
            return ()
        return self._handle(text)

    def close(self) -> None:
        """연결을 닫는다. 등록 목록은 남는다."""
        connection, self._connection = self._connection, None
        if connection is not None:
            try:
                connection.close()
            except MarketDataError as error:
                _LOG.warning("closing the realtime connection failed: %s", error.kind)

    def _entry(
        self, channel: RealtimeChannel, key: str | KisIndexSeries
    ) -> tuple[RealtimeChannel, str]:
        if not isinstance(channel, RealtimeChannel):
            raise TypeError(f"channel must be RealtimeChannel, got {type(channel).__name__}")
        if channel is RealtimeChannel.INDEX:
            if not isinstance(key, KisIndexSeries):
                raise TypeError(f"index key must be KisIndexSeries, got {type(key).__name__}")
            if self._environment is KisEnvironment.PAPER:
                raise UnsupportedRequestError("realtime index feeds are not supported in PAPER")
            return channel, key.code
        if not isinstance(key, str) or isinstance(key, KisIndexSeries):
            raise TypeError(f"symbol must be str, got {type(key).__name__}")
        if not _SYMBOL.fullmatch(key):
            raise ValueError(f"symbol must be 6 letters or digits, got {key!r}")
        return channel, key

    def _open(self) -> None:
        """접속키를 준비해 붙고 목록을 모두 등록한다. 실패하면 다음 시도 때를 정하고 그 실패를 낸다."""
        try:
            self._approval()
            url = _WEBSOCKET_URLS[self._environment]
            try:
                connection = self._connect(url)
            except MarketDataError as error:
                raise MarketDataError(
                    f"realtime connection failed: {self._hide(str(error))}",
                    kind=FailureKind.TRANSIENT,
                ) from None
            self._connection = connection
            self._alive_since = None
            _LOG.info("connected to the %s realtime feed", self._environment)
            for entry in list(self._subscriptions):
                try:
                    self._send_registration(entry, register=True)
                except MarketDataError as error:
                    raise MarketDataError(
                        f"realtime connection dropped while subscribing: {self._hide(str(error))}",
                        kind=FailureKind.TRANSIENT,
                    ) from None
        except MarketDataError as error:
            self._fail(error)
            raise
        self._retry_at, self._last_error = None, None

    def _now(self) -> datetime:
        return require_aware(self._clock(), "clock()")

    def _backoff(self) -> timedelta:
        """연이은 실패 n번 뒤의 기다림 min(reconnect_wait × 2^(n-1), max_reconnect_wait)."""
        wait = self._reconnect_wait
        for _ in range(min(self._failures, 32) - 1):
            wait *= 2
            if wait >= self._max_reconnect_wait:
                return self._max_reconnect_wait
        return min(wait, self._max_reconnect_wait)

    def _fail(self, error: MarketDataError) -> None:
        """연결을 닫고 연이은 실패를 세어 다음 시도 때를 정한다."""
        self.close()
        now = self._now()
        self._end_alive(now)
        self._failures += 1
        wait = self._backoff()
        self._retry_at, self._last_error = now + wait, error
        _LOG.warning(
            "realtime connection failed (%s); next attempt in %.0f s",
            error.kind,
            wait.total_seconds(),
        )

    def _end_alive(self, now: datetime) -> None:
        """닫힌 연결이 성공 답 뒤 충분히 이어졌으면 연이은 실패와 거절의 횟수를 되돌린다."""
        if self._alive_since is not None and now - self._alive_since >= _ALIVE_RESET:
            self._failures = 0
            self._key_refusals = 0
        self._alive_since = None

    def _lost(self, error: MarketDataError) -> MarketDataError:
        lost = MarketDataError(
            f"realtime connection lost: {self._hide(str(error))}", kind=error.kind
        )
        self._fail(lost)
        return lost

    def _mark_alive(self) -> None:
        if self._alive_since is None:
            self._alive_since = self._now()

    def _register_now(self, entry: tuple[RealtimeChannel, str], *, register: bool) -> None:
        if self._connection is None:
            return
        try:
            self._send_registration(entry, register=register)
        except MarketDataError as error:
            self._lost(error)

    def _send_registration(self, entry: tuple[RealtimeChannel, str], *, register: bool) -> None:
        channel, key = entry
        if self._connection is None or self._approval_key is None:
            return
        message = {
            "header": {
                # 붙을 때 받은 접속키다. 붙은 뒤에는 새로 받지 않는다.
                "approval_key": self._approval_key,
                "custtype": "P",
                "tr_type": "1" if register else "2",
                "content-type": "utf-8",
            },
            "body": {"input": {"tr_id": str(channel), "tr_key": key}},
        }
        self._connection.send_text(json.dumps(message))
        _LOG.debug("%s %s %s", "subscribe" if register else "unsubscribe", channel, key)

    def _handle(self, text: str) -> tuple[RealtimeEvent, ...]:
        if text[:1] in ("0", "1"):
            return self._feed(text)
        try:
            message = json.loads(text)
        except ValueError:
            raise malformed_error("realtime message is neither a feed nor JSON") from None
        header = message.get("header") if isinstance(message, dict) else None
        tr_id = header.get("tr_id") if isinstance(header, dict) else None
        if tr_id == _PINGPONG:
            if self._connection is None:
                return ()
            try:
                self._connection.send_text(text)
            except MarketDataError as error:
                raise self._lost(error) from None
            return ()
        self._acknowledge(tr_id, header, message.get("body"))
        return ()

    def _acknowledge(self, tr_id: object, header: object, body: object) -> None:
        if not isinstance(body, dict):
            raise malformed_error("realtime response has no body")
        if body.get("rt_cd") == "0":
            _LOG.debug("%s %s", tr_id, body.get("msg1"))
            self._mark_alive()
            return
        key = header.get("tr_key") if isinstance(header, dict) else None
        raw_code, raw_message = body.get("msg_cd"), body.get("msg1")
        # 다른 코드가 있으면 코드를 믿는다. 글은 코드가 없을 때만 본다.
        code_text = "" if raw_code is None else str(raw_code).strip()
        if code_text == _REFUSED_KEY_CODE or (
            not code_text
            and isinstance(raw_message, str)
            and _REFUSED_KEY_TEXT in raw_message.lower()
        ):
            self._key_refused()
        if isinstance(tr_id, str) and tr_id in RealtimeChannel._value2member_map_:
            self._subscriptions.pop((RealtimeChannel(tr_id), str(key)), None)
        code = body.get("msg_cd") if isinstance(body.get("msg_cd"), str) else None
        message = body.get("msg1") if isinstance(body.get("msg1"), str) else ""
        # 웹소켓 등록 응답 코드는 아직 확인한 것이 없어 종류를 정하지 않는다.
        raise KisApiError(
            self._hide(f"{tr_id} {key} registration failed: {code} {message}".rstrip()),
            kind=FailureKind.UNKNOWN,
            code=None if code is None else self._hide(code),
        )

    def _key_refused(self) -> NoReturn:
        """접속키가 거절되었다. 키를 버리고 새로 받을 때를 정한다: 처음이면 바로, 거듭이면 10분 뒤, 빠른 다시 받기를
        다 썼으면 60분 뒤. 하루에 받을 키를 다 썼으면 그만둔다."""
        # 거절 글에 키가 들어 있을 수 있어 글은 쓰지 않는다.
        self._approval_key, self._approval_at = None, None
        self.close()
        now = self._now()
        self._end_alive(now)
        self._key_refusals += 1
        gives_up = self._keys_issued >= _MAX_KEYS_ISSUED
        slow = gives_up or self._key_renewals >= _QUICK_KEY_RENEWALS
        if gives_up:
            text, wait = "refused again; not issuing another", _SLOW_KEY_WAIT
        elif slow:
            text, wait = "refused again; a new one is issued in an hour", _SLOW_KEY_WAIT
        elif self._key_refusals == 1:
            text, wait = "refused; a new one is issued on the next receive", timedelta(0)
        else:
            text, wait = "refused again; a new one is issued after a pause", _REFUSED_KEY_WAIT
        error = KisApiError(
            f"realtime approval key was {text}", kind=FailureKind.AUTH, code=_REFUSED_KEY_CODE
        )
        self._retry_at, self._last_error = now + wait, error
        if gives_up:
            self._refused = error
        else:
            self._key_renewals += 1
        _LOG.log(
            logging.ERROR if slow else logging.WARNING,
            "realtime approval key was %s (%d of %d keys issued)",
            text,
            self._keys_issued,
            _MAX_KEYS_ISSUED,
        )
        raise error

    def _feed(self, text: str) -> tuple[RealtimeEvent, ...]:
        parts = text.split("|", 3)
        if len(parts) != 4:
            raise malformed_error("realtime feed must have 4 parts")
        encrypted, tr_id, count_text, data = parts
        if encrypted == "1":
            _LOG.warning("dropped an encrypted realtime message for %s", tr_id)
            return ()
        if tr_id not in RealtimeChannel._value2member_map_:
            _LOG.warning("dropped a realtime message for unknown %s", tr_id)
            return ()
        channel = RealtimeChannel(tr_id)
        if not count_text.isdigit() or int(count_text) < 1:
            raise malformed_error(f"{tr_id} has a bad record count")
        count = int(count_text)
        values = data.split("^")
        width, remainder = divmod(len(values), count)
        if remainder or width < _FIELD_COUNTS[channel]:
            raise malformed_error(f"{tr_id} has {len(values)} values for {count} records")
        today = require_aware(self._clock(), "clock()").astimezone(_KST).date()
        parse = _PARSERS[channel]
        events = tuple(parse(values[i * width : (i + 1) * width], today) for i in range(count))
        self._mark_alive()
        return events

    def _approval(self) -> str:
        now = require_aware(self._clock(), "clock()")
        if (
            self._approval_key is not None
            and self._approval_at is not None
            and timedelta(0) <= now - self._approval_at < _APPROVAL_REUSE
        ):
            return self._approval_key
        body = json.dumps(
            {
                "grant_type": "client_credentials",
                "appkey": self._app_key,
                "secretkey": self._app_secret,
            }
        ).encode()
        request = HttpRequest(
            method="POST",
            url=f"{self._environment.domain}{_APPROVAL_PATH}",
            headers={"content-type": "application/json; charset=utf-8"},
            body=body,
        )
        self._pacer.wait()
        response = send_request(self._http, request, label="approval", hide=self._hide)
        try:
            payload: object = json.loads(response.body.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            payload = None
        key = payload.get("approval_key") if isinstance(payload, dict) else None
        if not isinstance(key, str) or not key.strip():
            details = payload if isinstance(payload, dict) else {}
            code = details.get("error_code") or details.get("msg_cd")
            message = details.get("error_description") or details.get("msg1") or ""
            text = f"approval request failed: HTTP {response.status} {code or ''} {message}"
            raise KisApiError(
                self._hide(text).rstrip(),
                kind=http_failure_kind(response.status) if code is None else FailureKind.AUTH,
                code=None if not isinstance(code, str) else self._hide(code),
            )
        if not _APPROVAL_KEY.fullmatch(key.strip()):
            # 값은 글에 넣지 않는다.
            raise KisApiError(
                "approval response has a malformed approval_key", kind=FailureKind.MALFORMED
            )
        self._approval_key, self._approval_at = key.strip(), now
        self._keys_issued += 1
        _LOG.info("issued a realtime approval key")
        return self._approval_key

    def _hide(self, text: str) -> str:
        secrets = [self._app_key, self._app_secret]
        if self._approval_key is not None:
            secrets.append(self._approval_key)
        for secret in sorted(secrets, key=len, reverse=True):
            text = text.replace(secret, "***")
        return text


def _read_named(lookup: Callable[[str], str | None], name: str) -> str:
    try:
        value = lookup(name)
    except Exception as error:
        # 원인 예외의 글에 값이 있을 수 있으므로 이름만 넣는다.
        raise MarketDataError(
            f"cannot read {name}: {type(error).__name__}", kind=FailureKind.AUTH
        ) from None
    if not isinstance(value, str) or not value.strip():
        raise MarketDataError(f"{name} is not set", kind=FailureKind.AUTH)
    return value.strip()


def _number(values: Sequence[str], index: int) -> Decimal:
    try:
        number = Decimal(values[index].strip())
    except InvalidOperation:
        raise malformed_error(f"realtime field {index} is not a number") from None
    if not number.is_finite():
        raise malformed_error(f"realtime field {index} is not finite")
    return number


def _at(day: date, clock: str) -> datetime:
    if not _CLOCK.fullmatch(clock):
        raise malformed_error(f"realtime time {clock!r} is not HHMMSS")
    try:
        moment = time(int(clock[:2]), int(clock[2:4]), int(clock[4:]))
    except ValueError:
        raise malformed_error(f"realtime time {clock!r} is not HHMMSS") from None
    return datetime.combine(day, moment, tzinfo=_KST)


def _order_book(values: Sequence[str], today: date) -> OrderBook:
    def levels(price_start: int, quantity_start: int) -> tuple[OrderBookLevel, ...]:
        return tuple(
            OrderBookLevel(
                price=_number(values, price_start + i), quantity=_number(values, quantity_start + i)
            )
            for i in range(_LEVELS)
        )

    return OrderBook(
        symbol=values[0],
        at=_at(today, values[1]),
        asks=levels(3, 23),
        bids=levels(13, 33),
        total_ask_quantity=_number(values, 43),
        total_bid_quantity=_number(values, 44),
        hour_class=values[2],
    )


def _trade(values: Sequence[str], today: date) -> Trade:
    day = values[33]
    if not _DAY.fullmatch(day):
        raise malformed_error(f"realtime date {day!r} is not YYYYMMDD")
    try:
        trading_day = date(int(day[:4]), int(day[4:6]), int(day[6:]))
    except ValueError:
        raise malformed_error(f"realtime date {day!r} is not YYYYMMDD") from None
    return Trade(
        symbol=values[0],
        at=_at(trading_day, values[1]),
        price=_number(values, 2),
        change=_number(values, 4),
        volume=_number(values, 12),
        cumulative_volume=_number(values, 13),
        best_ask=_number(values, 10),
        best_bid=_number(values, 11),
        side=values[21],
        change_sign=change_sign_or_none(values[3]),
        halted=halted_or_none(values[35]) if len(values) > 35 else None,
    )


def _index_tick(values: Sequence[str], today: date) -> IndexTick:
    index = _INDEX_BY_CODE.get(values[0])
    if index is None:
        raise malformed_error(f"realtime index code {values[0]!r} is unknown")
    return IndexTick(
        index=index,
        at=_at(today, values[1]),
        value=_number(values, 2),
        change=_number(values, 4),
        cumulative_volume=_number(values, 5),
        cumulative_amount=_number(values, 6),
    )


_PARSERS: Mapping[RealtimeChannel, Callable[[Sequence[str], date], RealtimeEvent]] = {
    RealtimeChannel.ORDER_BOOK: _order_book,
    RealtimeChannel.TRADE: _trade,
    RealtimeChannel.INDEX: _index_tick,
}


class _SocketWebSocket:
    """RFC 6455 클라이언트에서 글 메시지에 필요한 만큼만 구현한 연결."""

    def __init__(self, sock: socket.socket, leftover: bytes) -> None:
        self._sock = sock
        self._buffer = leftover

    def send_text(self, text: str) -> None:
        self._send_frame(0x1, text.encode("utf-8"))

    def receive_text(self, timeout: float) -> str | None:
        pieces: list[bytes] = []
        while True:
            if not self._buffer and not pieces and not self._wait(timeout):
                return None
            first, second = self._read(2)
            opcode, final = first & 0x0F, bool(first & 0x80)
            length = second & 0x7F
            if length == 126:
                (length,) = struct.unpack("!H", self._read(2))
            elif length == 127:
                (length,) = struct.unpack("!Q", self._read(8))
            mask = self._read(4) if second & 0x80 else b""
            payload = self._read(length)
            if mask:
                payload = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
            if opcode == 0x8:
                raise MarketDataError("realtime connection was closed", kind=FailureKind.TRANSIENT)
            if opcode == 0x9:
                self._send_frame(0xA, payload)
                continue
            if opcode == 0xA:
                continue
            pieces.append(payload)
            if final:
                try:
                    return b"".join(pieces).decode("utf-8")
                except UnicodeDecodeError:
                    raise malformed_error("realtime message is not UTF-8") from None

    def close(self) -> None:
        try:
            self._send_frame(0x8, b"")
        except MarketDataError:
            pass
        try:
            self._sock.close()
        except OSError:
            pass

    def _wait(self, timeout: float) -> bool:
        """timeout초 안에 읽을 바이트가 오면 참."""
        self._sock.settimeout(timeout)
        try:
            chunk = self._sock.recv(65536)
        except TimeoutError:
            return False
        except OSError as error:
            raise MarketDataError(
                f"realtime receive failed: {type(error).__name__}", kind=FailureKind.TRANSIENT
            ) from None
        if not chunk:
            raise MarketDataError("realtime connection was closed", kind=FailureKind.TRANSIENT)
        self._buffer += chunk
        return True

    def _read(self, size: int) -> bytes:
        self._sock.settimeout(_FRAME_TIMEOUT)
        while len(self._buffer) < size:
            try:
                chunk = self._sock.recv(65536)
            except OSError as error:
                raise MarketDataError(
                    f"realtime receive failed: {type(error).__name__}", kind=FailureKind.TRANSIENT
                ) from None
            if not chunk:
                raise MarketDataError("realtime connection was closed", kind=FailureKind.TRANSIENT)
            self._buffer += chunk
        data, self._buffer = self._buffer[:size], self._buffer[size:]
        return data

    def _send_frame(self, opcode: int, payload: bytes) -> None:
        header = bytes([0x80 | opcode])
        length = len(payload)
        if length < 126:
            header += bytes([0x80 | length])
        elif length < 65536:
            header += bytes([0x80 | 126]) + struct.pack("!H", length)
        else:
            header += bytes([0x80 | 127]) + struct.pack("!Q", length)
        mask = os.urandom(4)
        masked = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
        try:
            self._sock.settimeout(_FRAME_TIMEOUT)
            self._sock.sendall(header + mask + masked)
        except OSError as error:
            raise MarketDataError(
                f"realtime send failed: {type(error).__name__}", kind=FailureKind.TRANSIENT
            ) from None


def open_websocket(url: str) -> WebSocketConnection:
    """ws:// 또는 wss:// 주소로 웹소켓을 열고 핸드셰이크를 마친 연결을 돌려준다.

    @doc: knowledge/semantic/design/Connectors.md#644-웹소켓
    """
    parts = urllib.parse.urlsplit(url)
    if parts.scheme not in ("ws", "wss") or not parts.hostname:
        raise ValueError("url must be a ws:// or wss:// address")
    port = parts.port or (443 if parts.scheme == "wss" else 80)
    path = (parts.path or "/") + (f"?{parts.query}" if parts.query else "")
    try:
        sock = socket.create_connection((parts.hostname, port), timeout=_HANDSHAKE_TIMEOUT)
        if parts.scheme == "wss":
            sock = ssl.create_default_context().wrap_socket(sock, server_hostname=parts.hostname)
    except OSError as error:
        raise MarketDataError(
            f"cannot connect to {parts.hostname}:{port}: {type(error).__name__}",
            kind=FailureKind.TRANSIENT,
        ) from None
    key = base64.b64encode(os.urandom(16)).decode()
    request = (
        f"GET {path} HTTP/1.1\r\nHost: {parts.hostname}:{port}\r\nUpgrade: websocket\r\n"
        f"Connection: Upgrade\r\nSec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n"
    )
    try:
        # 한 바이트씩 천천히 오는 답에 붙들리지 않게 전체로 센다.
        deadline = _time.monotonic() + _HANDSHAKE_TIMEOUT
        sock.settimeout(_HANDSHAKE_TIMEOUT)
        sock.sendall(request.encode())
        response = b""
        while b"\r\n\r\n" not in response:
            left = deadline - _time.monotonic()
            if left <= 0:
                raise TimeoutError("handshake took too long")
            sock.settimeout(left)
            chunk = sock.recv(4096)
            if not chunk or len(response) > 65536:
                raise malformed_error("websocket handshake response is incomplete")
            response += chunk
    except OSError as error:
        sock.close()
        raise MarketDataError(
            f"websocket handshake failed: {type(error).__name__}", kind=FailureKind.TRANSIENT
        ) from None
    except MarketDataError:
        sock.close()
        raise
    head, _, leftover = response.partition(b"\r\n\r\n")
    lines = head.decode("latin-1").split("\r\n")
    headers = {
        name.strip().lower(): value.strip()
        for name, _, value in (line.partition(":") for line in lines[1:])
    }
    expected = base64.b64encode(hashlib.sha1((key + _WEBSOCKET_GUID).encode()).digest()).decode()
    status = lines[0].split(" ")
    if len(status) < 2 or status[1] != "101" or headers.get("sec-websocket-accept") != expected:
        sock.close()
        raise malformed_error(f"websocket handshake was refused: {lines[0]}")
    return _SocketWebSocket(sock, leftover)


def _utc_now() -> datetime:
    return datetime.now(UTC)


def main(
    argv: Sequence[str] | None = None,
    *,
    lookup: Callable[[str], str | None] | None = None,
    http: Callable[[HttpRequest], HttpResponse] | None = None,
    connect: Callable[[str], WebSocketConnection] | None = None,
) -> int:
    """시험 명령. 종목 하나의 호가와 체결(과 지수)을 정한 초 동안 받아 찍는다.

    @doc: knowledge/semantic/design/Connectors.md#646-시험-명령
    """
    parser = argparse.ArgumentParser(prog="python -m roboframework.marketdata.kis_realtime")
    commands = parser.add_subparsers(dest="command", required=True)
    watch = commands.add_parser("watch", help="print realtime events for a while")
    watch.add_argument("--symbol", required=True)
    watch.add_argument("--seconds", type=float, default=30.0)
    watch.add_argument("--paper", action="store_true")
    watch.add_argument("--index", choices=[series.name for series in KisIndexSeries])
    arguments = parser.parse_args(argv)
    environment = KisEnvironment.PAPER if arguments.paper else KisEnvironment.LIVE
    client: KisRealtimeClient | None = None
    try:
        client = KisRealtimeClient.from_env(
            environment=environment, lookup=lookup, http=http, connect=connect
        )
        client.subscribe(RealtimeChannel.ORDER_BOOK, arguments.symbol)
        client.subscribe(RealtimeChannel.TRADE, arguments.symbol)
        if arguments.index:
            client.subscribe(RealtimeChannel.INDEX, KisIndexSeries[arguments.index])
        deadline = _time.monotonic() + arguments.seconds
        while _time.monotonic() < deadline:
            for event in client.receive(timeout=min(1.0, max(0.0, deadline - _time.monotonic()))):
                print(_describe(event), flush=True)
    except (MarketDataError, ValueError) as error:
        kind = getattr(error, "kind", None)
        label = type(error).__name__ if kind is None else f"{type(error).__name__} {kind}"
        print(f"error: {label}: {error}", file=sys.stderr)
        return 1
    finally:
        if client is not None:
            client.close()
    return 0


def _describe(event: RealtimeEvent) -> str:
    if isinstance(event, OrderBook):
        ask, bid = event.asks[0], event.bids[0]
        return (
            f"book {event.symbol} {event.at.isoformat()} ask {ask.price}x{ask.quantity} "
            f"bid {bid.price}x{bid.quantity}"
        )
    if isinstance(event, Trade):
        return f"trade {event.symbol} {event.at.isoformat()} {event.price} x{event.volume} {event.side}"
    return f"index {event.index.name} {event.at.isoformat()} {event.value} ({event.change})"


if __name__ == "__main__":
    raise SystemExit(main())
