"""장중 감시 알림: 감시기의 사건을 텔레그램 보낼 함에 넣고, 장중에 보유 종목의 거래정지와 하한가를 확인한다.

알리기만 하고 주문하지 않는다. 감시 규칙은 감시기(collector/intraday_watch.py)가 정한다.

@doc: knowledge/semantic/design/Deploy.md#157-장중-감시-알림
"""

import logging
import os
from collections.abc import Callable, Iterable, Mapping
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Protocol

from roboframework.collector.intraday_watch import (
    IntradayWatcher,
    WatchEvent,
    WatchKind,
    WatchRules,
    previous_closes,
)
from roboframework.market import Instrument, Market, require_aware
from roboframework.services.runner import LOGGER_NAME
from roboframework.services.telegram_folder import sync_folder

_LOG = logging.getLogger(LOGGER_NAME)
_KST = Market.KR.timezone

NO_ORDER_LINE = "알림만 보냈고 주문은 하지 않았다."
# 장중 확인(거래정지·하한가). 개장 전 값은 앞 거래일 것일 수 있다(E1006).
STATUS_AFTER_OPEN = timedelta(minutes=1)
STATUS_INTERVAL = timedelta(minutes=10)
STATUS_END = time(15, 30)
STATUS_CALL_INTERVAL = timedelta(seconds=1)
STATUS_DAILY_LIMIT = 1500


def alert_text(
    event: WatchEvent,
    *,
    tag: str,
    names: Mapping[str, str],
    rules: WatchRules,
    limits: Mapping[str, Decimal] | None = None,
) -> str:
    """사건 하나의 알림 글. 머리말, 시각, 무슨 일인지와 값·기준, 주문하지 않았다는 줄.

    limits는 증권사에서 받은 종목별 그날 하한가다. 하한가 사건의 기준이 이 값과 다르면 어림이라고 밝힌다.

    @doc: knowledge/semantic/design/Deploy.md#157-장중-감시-알림
    """
    at = event.at.astimezone(_KST)
    return f"{tag} 장중 알림 {at:%H:%M}\n{_body(event, names, rules, limits or {})}\n{NO_ORDER_LINE}"


def _body(event: WatchEvent, names: Mapping[str, str], rules: WatchRules, limits: Mapping[str, Decimal]) -> str:
    kind = event.kind
    who = _who(event.key, names)
    drop = _drop(event.change)
    level = f"(알림 기준 {_level(event.level)})"
    if kind is WatchKind.STOCK_DAY_DROP:
        return (
            f"{who}가 오늘 {drop} 떨어졌다. "
            f"지금 {_won(event.value)}, 기준가 {_won(event.reference)}{level}."
        )
    if kind is WatchKind.STOCK_FAST_DROP:
        window = _minutes(rules.fast_window)
        return (
            f"{who}가 최근 {window}분 사이 {drop} 떨어졌다. "
            f"지금 {_won(event.value)}, {window}분 안 가장 높은 값 {_won(event.reference)}{level}."
        )
    if kind is WatchKind.INDEX_DAY_DROP:
        return (
            f"{event.key} 지수가 전날보다 {drop} 떨어졌다. "
            f"지금 {_index(event.value)}, 전날 종가 {_index(event.reference)}{level}."
        )
    if kind is WatchKind.LIMIT_DOWN:
        received = event.reference is not None and limits.get(event.key) == event.reference
        label = "하한가" if received else "어림한 하한가(기준가의 70%, 증권사에서 받은 값이 아님)"
        return f"{who}가 하한가에 닿았다. 지금 {_won(event.value)}, {label} {_won(event.reference)}."
    if kind is WatchKind.HALTED:
        return f"{who}의 거래가 정지되었다."
    if kind is WatchKind.FEED_STALE:
        since = "?" if event.since is None else f"{event.since.astimezone(_KST):%H:%M}"
        return f"실시간 시세가 {since}부터 오지 않는다. 그동안의 급락은 알 수 없다."
    if kind is WatchKind.FEED_RESUMED:
        return "실시간 시세가 다시 온다."
    if kind is WatchKind.SESSION_STALE:
        return _session_stale(event)
    if kind is WatchKind.SESSION_RESUMED:
        known = _SESSION_WHAT.get(event.key)
        which = f"{known[0]} 실시간 시세 연결이" if known else "실시간 시세 연결 하나가"
        return f"{which} 다시 시세를 받는다. 급락 알림도 다시 제때 간다."
    if kind is WatchKind.SUBSCRIPTION_REJECTED:
        return _rejected(event, names)
    if kind is WatchKind.SYMBOL_STALE:
        return (
            f"{who}의 체결이 {_minutes(rules.symbol_stale_after)}분 넘게 없다. "
            "거래정지일 수 있으니 증권사 앱에서 종목 상태를 확인해 보길 권한다."
        )
    return (
        f"{who}의 기준가를 몰라 오늘 등락은 볼 수 없다. 5분 급락과 거래정지는 보고, "
        "하한가는 증권사에서 받은 값이 있을 때만 본다."
    )


# 세션 사건의 글: 앱키 이름이나 상수 대신 그 연결이 무엇을 받는지로 부른다(Data.md 13.5).
# 값은 (연결을 꾸미는 말, 늦거나 빠질 수 있는 알림, 그대로 보는 것)이다.
_SESSION_WHAT: dict[str, tuple[str, str, str]] = {
    "LIVE": (
        "지수와 보유 종목을 먼저 받는",
        "지수 급락 알림과, 이 연결로 받는 보유 종목의 급락·하한가 알림이 늦거나 빠질 수 있다.",
        "다른 연결은 받고 있다.",
    ),
    "PAPER": (
        "첫 연결에 다 들어가지 않은 종목을 받는",
        "보유 종목이 많아 이 연결로 받는 종목이 있으면 그 종목의 급락·하한가 알림이 늦거나 빠질 수 있다.",
        "지수와 첫 연결의 보유 종목은 그대로 본다.",
    ),
}
_SESSION_OTHER = ("", "이 연결로 받는 종목의 급락·하한가 알림이 늦거나 빠질 수 있다.", "다른 연결은 받고 있다.")
_SESSION_TODO = (
    "저절로 다시 붙으니 지금 할 일은 없고, 다시 받으면 알린다. "
    "다음 거래일에도 같은 알림이 오면 실시간 시세의 키 설정을 확인해 보길 권한다."
)


def _session_stale(event: WatchEvent) -> str:
    known = _SESSION_WHAT.get(event.key)
    which = f"실시간 시세 연결 둘 가운데 {known[0]} 연결" if known else "실시간 시세 연결 하나"
    effect, still = (known or _SESSION_OTHER)[1:]
    if event.since is None:
        # 감시기는 받은 때를 메모리에만 두므로, 장중에 다시 켜면 그 전에 받은 것을 모른다.
        missing = "감시를 켠 뒤로 아직 시세를 받지 못했다."
    else:
        missing = f"{event.since.astimezone(_KST):%H:%M}부터 시세가 오지 않는다."
    return f"{which}에서 {missing} {effect} {still} {_SESSION_TODO}"


REJECTED_SHOWN = 3  # 거부된 종목을 이만큼만 적고 나머지는 수로 줄인다.
_REJECTED_TODO = "고칠 것은 없고 다음 거래일에 다시 등록한다. 오늘은 증권사 앱에서 직접 보길 권한다."


def _rejected(event: WatchEvent, names: Mapping[str, str]) -> str:
    when = "" if event.since is None else f" {event.since.astimezone(_KST):%H:%M}에"
    if event.key == "index":
        what = ", ".join(event.symbols) or "?"
        return (
            # 같은 날 뒤늦게 거부된 지수는 그 이름만 담아 다시 온다. 다른 지수를 계속 본다고는 쓰지 않는다
            # (앞서 거부되었을 수 있다).
            f"{what} 지수의 실시간 시세 등록이{when} 거부되었다. 오늘은 다시 받지 않으므로 "
            f"오늘 {what} 지수의 급락 알림은 오지 않는다. {_REJECTED_TODO}"
        )
    shown = [_who(symbol, names) for symbol in event.symbols[:REJECTED_SHOWN]]
    rest = len(event.symbols) - len(shown)
    listed = ", ".join(shown) + (f" 외 {rest}개" if rest > 0 else "")
    count = len(event.symbols)
    if event.key == "holdings":
        which = f"보유 종목 {count}개({listed})" if count else "보유 종목"
        return (
            f"{which}의 실시간 시세 등록이{when} 거부되었다. 오늘은 다시 받지 않으므로 "
            f"이 종목의 급락·하한가 알림은 오늘 오지 않는다. {_REJECTED_TODO}"
        )
    which = f"실시간 시세 등록 {count}건({listed})이" if count else "실시간 시세 등록 일부가"
    return (
        f"{which}{when} 거부되었다. 오늘은 다시 받지 않으므로 "
        f"이 등록의 급락 알림은 오늘 오지 않는다. {_REJECTED_TODO}"
    )


def _who(symbol: str, names: Mapping[str, str]) -> str:
    name = names.get(symbol)
    return f"{name}({symbol})" if name else symbol


def _drop(ratio: Decimal | None) -> str:
    return "?" if ratio is None else f"{abs(ratio) * 100:.1f}%"


def _level(ratio: Decimal | None) -> str:
    if ratio is None:
        return "?"
    return f"{ratio * 100:.1f}".rstrip("0").rstrip(".") + "%"


def _won(value: Decimal | None) -> str:
    return "?" if value is None else f"{value:,.0f}원"


def _index(value: Decimal | None) -> str:
    return "?" if value is None else f"{value:,.2f}".rstrip("0").rstrip(".")


def _minutes(span: timedelta) -> str:
    return f"{span.total_seconds() / 60:g}"


class AlertPoster:
    """수집기의 on_alerts. 사건마다 글을 보낼 함(파일)에 넣고, 넣은 번호를 적어 같은 번호를 두 번 넣지 않는다.

    시세를 받는 스레드에서 돌므로 파일만 쓰고 네트워크를 부르지 않는다. 넣지 못하면 OSError를 그대로 내어
    수집기가 그 묶음을 확인하지 않게 한다(감시기가 다시 낸다).

    @doc: knowledge/semantic/design/Deploy.md#157-장중-감시-알림
    """

    def __init__(
        self,
        *,
        data_dir: Path,
        post: Callable[[str], None],
        tag: Callable[[], str],
        names: Mapping[str, str],
        rules: WatchRules,
        limits: Callable[[], Mapping[str, Decimal]] = dict,
    ) -> None:
        self._folder = Path(data_dir) / "services" / "realtime" / "alerts"
        self._post = post
        self._tag = tag
        self._names = dict(names)
        self._rules = rules
        self._limits = limits

    def __call__(self, events: tuple[WatchEvent, ...]) -> None:
        """사건들을 넣는다. 이미 넣은 번호는 건너뛴다."""
        for event in events:
            if event.event_id in self._posted(event.event_id):
                continue
            text = alert_text(
                event, tag=self._tag(), names=self._names, rules=self._rules, limits=self._limits()
            )
            # 보낼 함의 파일은 넣을 때 디스크에 내린다(post). 그 뒤에 번호를 적으므로 전원이 나가도
            # 번호만 남고 글이 사라지는 일은 없다(두 번 갈 수는 있다).
            self._post(text)
            self._remember(event.event_id)
            _LOG.info("intraday alert %s", event.event_id)

    def _path(self, event_id: str) -> Path:
        return self._folder / f"{event_id.split('|', 1)[0]}.txt"

    def _posted(self, event_id: str) -> set[str]:
        try:
            return set(self._path(event_id).read_text(encoding="utf-8").splitlines())
        except FileNotFoundError:
            return set()

    def _remember(self, event_id: str) -> None:
        path = self._path(event_id)
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        created = not path.exists()
        descriptor = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
        try:
            os.write(descriptor, (event_id + "\n").encode("utf-8"))
            os.fsync(descriptor)
        finally:
            os.close(descriptor)
        if created:
            sync_folder(path.parent)


class StatusSource(Protocol):
    """거래정지와 가격 제한폭을 주는 것. KisMarketDataSource가 이 모양이다.

    @doc: knowledge/semantic/design/Deploy.md#157-장중-감시-알림
    """

    def get_trading_status(self, instrument: Instrument) -> object:
        """halted, lower_limit, previous_close, checked_at을 가진 값."""


class IntradayStatusWatch:
    """장중에 보유 종목을 다시 읽고, 거래정지와 하한가를 확인해 감시기에 넘긴다. 받는 스레드와 다른 스레드에서 step을 자주 부른다.

    @doc: knowledge/semantic/design/Deploy.md#157-장중-감시-알림
    """

    def __init__(
        self,
        *,
        watcher: IntradayWatcher,
        data_dir: Path,
        day: date,
        opening: datetime,
        holdings: Callable[[], tuple[Instrument, ...]],
        status: StatusSource | None,
        tell: Callable[[str, str], None],
        stopped: Callable[[], bool] = lambda: False,
    ) -> None:
        self._watcher = watcher
        self._data_dir = Path(data_dir)
        self._day = day
        self._start = require_aware(opening, "opening") + STATUS_AFTER_OPEN
        self._end = datetime.combine(day, STATUS_END, _KST)
        self._holdings_of = holdings
        self._status = status
        self._tell = tell
        self._stopped = stopped
        self._last: datetime | None = None
        self._queries = 0
        self._symbols: tuple[str, ...] | None = None
        self._closes: dict[str, Decimal] = {}
        self._limits: dict[str, Decimal] = {}

    def received_limits(self) -> dict[str, Decimal]:
        """증권사에서 받은 종목별 그날 하한가(알림 글이 어림과 가르는 데 쓴다)."""
        return dict(self._limits)

    @property
    def queries(self) -> int:
        """그날 조회한 종목 수."""
        return self._queries

    def start(self, holdings: Iterable[str]) -> None:
        """개장 전에 보유 종목과 전날 종가를 넣는다. 하한가는 묻지 않는다."""
        self._set(tuple(sorted(holdings)))

    def step(self, now: datetime) -> None:
        """할 때가 되었으면 보유 종목을 다시 읽고 상태를 확인한다."""
        now = require_aware(now, "now")
        if now < self._start or now >= self._end:
            return
        if self._last is not None and now < self._last + STATUS_INTERVAL:
            return
        self._last = now
        instruments = self._holdings_of()
        symbols = tuple(sorted(item.symbol for item in instruments))
        if symbols != self._symbols:
            self._set(symbols)
        if self._status is None or not instruments:
            return
        failure: str | None = None
        changed = False
        # 받는 스레드가 received_limits로 읽으므로 고친 사본을 끝에 한 번에 바꿔 끼운다.
        limits = dict(self._limits)
        for instrument in instruments:
            if self._stopped():
                break
            if self._queries >= STATUS_DAILY_LIMIT:
                _LOG.warning("trading status checks of %s reached the daily limit %d", self._day, STATUS_DAILY_LIMIT)
                break
            self._queries += 1
            try:
                status = self._status.get_trading_status(instrument)
            except Exception as error:  # noqa: BLE001 - 한 종목의 실패가 다른 종목과 수집을 막지 않는다.
                failure = failure or type(error).__name__
                _LOG.warning("trading status of %s failed: %s", instrument.symbol, type(error).__name__)
                continue
            symbol = instrument.symbol
            if getattr(status, "halted", None) is True:
                self._watcher.observe_halt(symbol, getattr(status, "checked_at", now), True)
            lower = getattr(status, "lower_limit", None)
            if isinstance(lower, Decimal) and lower > 0 and limits.get(symbol) != lower:
                limits[symbol] = lower
                changed = True
            close = getattr(status, "previous_close", None)
            if symbol not in self._closes and isinstance(close, Decimal) and close > 0:
                self._closes[symbol] = close
                changed = True
        self._limits = limits
        if changed:
            self._push()
        if failure is not None:
            self._tell(
                "status",
                f"[실시간] {self._day} 보유 종목의 거래정지·하한가를 조회하지 못했다: {failure}. "
                "실시간 체결 감시는 계속한다.",
            )

    def _set(self, symbols: tuple[str, ...]) -> None:
        self._symbols = symbols
        stored = previous_closes(self._data_dir, symbols, self._day) if symbols else {}
        self._closes = {**{s: v for s, v in self._closes.items() if s in symbols}, **stored}
        self._limits = {s: v for s, v in self._limits.items() if s in symbols}
        self._push()

    def _push(self) -> None:
        symbols = self._symbols or ()
        self._watcher.set_holdings(
            symbols,
            previous_closes={s: v for s, v in self._closes.items() if s in symbols},
            limit_downs={s: v for s, v in self._limits.items() if s in symbols},
            day=self._day,
        )
