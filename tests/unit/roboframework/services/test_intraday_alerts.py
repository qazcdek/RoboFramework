"""장중 감시 알림(Deploy.md 15.7)의 단위 테스트. 시계와 증권사 조회는 가짜이고 외부를 부르지 않는다.

@doc: knowledge/semantic/design/Deploy.md#71-단위-테스트
"""

import json
import threading
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from pathlib import Path

import pytest

from roboframework.collector.intraday_watch import IntradayWatcher, WatchEvent, WatchKind, WatchRules
from roboframework.market import AssetClass, Instrument, Market
from roboframework.marketdata.kis import KisEnvironment
from roboframework.services.intraday_alerts import (
    STATUS_DAILY_LIMIT,
    AlertPoster,
    IntradayStatusWatch,
    alert_text,
)
from roboframework.services.realtime import RealtimeLoop, RealtimeServiceSettings
from roboframework.services.telegram_folder import TelegramFolder
from roboframework.storage import RealtimeDayRecord

KST = Market.KR.timezone
DAY = date(2027, 1, 5)  # 화요일, 09:00에 연다
NAMES = {"005930": "삼성전자"}
RULES = WatchRules()
NO_ORDER = "알림만 보냈고 주문은 하지 않았다."


def _kst(hour: int, minute: int = 0, day: date = DAY) -> datetime:
    return datetime.combine(day, time(hour, minute), KST)


def _stock(symbol: str) -> Instrument:
    return Instrument(market=Market.KR, symbol=symbol, asset_class=AssetClass.STOCK)


def _event(kind: WatchKind, key: str = "005930", **values: object) -> WatchEvent:
    return WatchEvent(kind=kind, key=key, at=_kst(10, 32), event_id=f"{DAY}|{kind}|{key}|1", **values)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("event", "body"),
    [
        (
            _event(WatchKind.STOCK_DAY_DROP, value=Decimal(64960), reference=Decimal(70000), change=Decimal("-0.072"), level=Decimal("-0.07")),
            "삼성전자(005930)가 오늘 7.2% 떨어졌다. 지금 64,960원, 기준가 70,000원(알림 기준 -7%).",
        ),
        (
            _event(WatchKind.STOCK_FAST_DROP, value=Decimal(67600), reference=Decimal(70000), change=Decimal("-0.0343"), level=Decimal("-0.03")),
            "삼성전자(005930)가 최근 5분 사이 3.4% 떨어졌다. 지금 67,600원, 5분 안 가장 높은 값 70,000원(알림 기준 -3%).",
        ),
        (
            _event(WatchKind.INDEX_DAY_DROP, "KOSPI", value=Decimal("2448.50"), reference=Decimal("2501.00"), change=Decimal("-0.021"), level=Decimal("-0.02")),
            "KOSPI 지수가 전날보다 2.1% 떨어졌다. 지금 2,448.5, 전날 종가 2,501(알림 기준 -2%).",
        ),
        (
            _event(WatchKind.LIMIT_DOWN, value=Decimal(49000), reference=Decimal(49000)),
            "삼성전자(005930)가 하한가에 닿았다. 지금 49,000원, 어림한 하한가(기준가의 70%, 증권사에서 받은 값이 아님) 49,000원.",
        ),
        (_event(WatchKind.HALTED), "삼성전자(005930)의 거래가 정지되었다."),
        (
            _event(WatchKind.FEED_STALE, "feed", since=_kst(10)),
            "실시간 시세가 10:00부터 오지 않는다. 그동안의 급락은 알 수 없다.",
        ),
        (_event(WatchKind.FEED_RESUMED, "feed"), "실시간 시세가 다시 온다."),
        (
            _event(WatchKind.SESSION_STALE, "LIVE", since=_kst(10, 20)),
            "실시간 시세 연결 둘 가운데 지수와 보유 종목을 먼저 받는 연결에서 10:20부터 시세가 오지 않는다. "
            "지수 급락 알림과, 이 연결로 받는 보유 종목의 급락·하한가 알림이 늦거나 빠질 수 있다. 다른 연결은 받고 있다. "
            "저절로 다시 붙으니 지금 할 일은 없고, 다시 받으면 알린다. "
            "다음 거래일에도 같은 알림이 오면 실시간 시세의 키 설정을 확인해 보길 권한다.",
        ),
        (
            _event(WatchKind.SESSION_RESUMED, "LIVE"),
            "지수와 보유 종목을 먼저 받는 실시간 시세 연결이 다시 시세를 받는다. 급락 알림도 다시 제때 간다.",
        ),
        (
            _event(WatchKind.SUBSCRIPTION_REJECTED, "index", since=_kst(8, 31), symbols=("KOSPI", "KOSPI200")),
            "KOSPI, KOSPI200 지수의 실시간 시세 등록이 08:31에 거부되었다. 오늘은 다시 받지 않으므로 "
            "오늘 KOSPI, KOSPI200 지수의 급락 알림은 오지 않는다. 고칠 것은 없고 다음 거래일에 다시 등록한다. 오늘은 증권사 앱에서 직접 보길 권한다.",
        ),
        (
            _event(WatchKind.SYMBOL_STALE, "000660"),
            "000660의 체결이 10분 넘게 없다. 거래정지일 수 있으니 증권사 앱에서 종목 상태를 확인해 보길 권한다.",
        ),
        (
            _event(WatchKind.NO_REFERENCE, value=Decimal(70000)),
            "삼성전자(005930)의 기준가를 몰라 오늘 등락은 볼 수 없다. 5분 급락과 거래정지는 보고, 하한가는 증권사에서 받은 값이 있을 때만 본다.",
        ),
    ],
    ids=[kind.value for kind in WatchKind],
)
def test_every_event_kind_has_a_plain_text(event: WatchEvent, body: str) -> None:
    """사건 종류마다 머리말, 시각, 이름(코드), 무슨 일인지와 값·기준, 주문하지 않았다는 줄을 적는다.

    @doc: knowledge/semantic/design/Deploy.md#157-장중-감시-알림
    """
    assert alert_text(event, tag="[모의매매]", names=NAMES, rules=RULES) == f"[모의매매] 장중 알림 10:32\n{body}\n{NO_ORDER}"


def test_limit_down_says_whether_the_limit_came_from_the_broker() -> None:
    """하한가 사건의 기준이 증권사에서 받은 하한가와 같으면 하한가, 다르거나 받은 값이 없으면 어림이라고 밝힌다.

    @doc: knowledge/semantic/design/Deploy.md#157-장중-감시-알림
    """
    event = _event(WatchKind.LIMIT_DOWN, value=Decimal(49000), reference=Decimal(49100))
    received = alert_text(event, tag="[모의매매]", names=NAMES, rules=RULES, limits={"005930": Decimal(49100)})
    assert "지금 49,000원, 하한가 49,100원." in received and "어림" not in received
    other = alert_text(event, tag="[모의매매]", names=NAMES, rules=RULES, limits={"005930": Decimal(48000)})
    assert "어림한 하한가(기준가의 70%, 증권사에서 받은 값이 아님) 49,100원" in other


def test_unknown_values_are_question_marks() -> None:
    """값이 없으면 그 부분을 ?로 적고 멈추지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#157-장중-감시-알림
    """
    text = alert_text(_event(WatchKind.STOCK_DAY_DROP), tag="[매매]", names={}, rules=RULES)
    assert "005930가 오늘 ? 떨어졌다. 지금 ?, 기준가 ?(알림 기준 ?)." in text and text.startswith("[매매] ")


class Outbox:
    """보낼 함을 흉내 낸다. fail이 있으면 그 수만큼 OSError를 낸다.

    @doc: knowledge/semantic/design/Deploy.md#71-단위-테스트
    """

    def __init__(self) -> None:
        self.texts: list[str] = []
        self.fail = 0

    def post(self, text: str) -> None:
        if self.fail:
            self.fail -= 1
            raise OSError("disk full")
        self.texts.append(text)


def _poster(tmp_path: Path, outbox: Outbox) -> AlertPoster:
    return AlertPoster(data_dir=tmp_path, post=outbox.post, tag=lambda: "[모의매매]", names=NAMES, rules=RULES)


def test_the_same_event_id_is_put_in_the_outbox_once(tmp_path: Path) -> None:
    """같은 event_id는 다시 와도, 다시 켠 뒤에 와도 한 번만 넣는다. 넣은 번호는 주인만 읽는 파일에 남는다.

    @doc: knowledge/semantic/design/Deploy.md#157-장중-감시-알림
    """
    outbox = Outbox()
    event = _event(WatchKind.HALTED)
    _poster(tmp_path, outbox)((event,))
    _poster(tmp_path, outbox)((event, event))
    assert len(outbox.texts) == 1
    ledger = tmp_path / "services" / "realtime" / "alerts" / f"{DAY}.txt"
    assert ledger.read_text() == f"{event.event_id}\n" and ledger.stat().st_mode & 0o777 == 0o600


def test_outbox_file_is_on_disk_before_the_id_is_written(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """보낼 함의 글 파일과 폴더를 fsync한 뒤에 번호를 적어, 전원이 나가도 번호만 남고 글이 사라지지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#157-장중-감시-알림
    """
    import os
    import stat

    if not os.path.exists("/proc/self/fd"):
        pytest.skip("needs /proc to name the synced files")
    steps: list[str] = []
    real_fsync = os.fsync

    def recording(descriptor: int) -> None:
        mode = os.fstat(descriptor).st_mode
        path = os.readlink(f"/proc/self/fd/{descriptor}")
        kind = "folder" if stat.S_ISDIR(mode) else "file"
        steps.append(f"{kind}:{'ledger' if path.endswith('.txt') or path.endswith('alerts') else 'outbox'}")
        real_fsync(descriptor)

    monkeypatch.setattr(os, "fsync", recording)
    folder = TelegramFolder(tmp_path / "telegram")
    poster = AlertPoster(data_dir=tmp_path, post=folder.post_text, tag=lambda: "[모의매매]", names=NAMES, rules=RULES)
    poster((_event(WatchKind.HALTED),))
    assert steps[:2] == ["file:outbox", "folder:outbox"]
    assert "file:ledger" in steps[2:]
    assert len(list(folder.outbox())) == 1


def test_outbox_failure_is_raised_and_the_watcher_resends(tmp_path: Path) -> None:
    """보낼 함에 넣지 못하면 예외를 내어 확인하지 않게 하고, 감시기가 1분 뒤 같은 번호로 다시 내면 그때 넣는다.

    @doc: knowledge/semantic/design/Deploy.md#157-장중-감시-알림
    """
    outbox = Outbox()
    outbox.fail = 1
    poster = _poster(tmp_path, outbox)
    watcher = IntradayWatcher(data_dir=tmp_path, clock=lambda: _kst(8, 50))
    watcher.set_holdings(["005930"], previous_closes={"005930": Decimal(70000)})

    def deliver(now: datetime) -> None:
        # 수집기가 하는 일: check, on_alerts, 예외가 없으면 acknowledge.
        events = watcher.check(now)
        if events:
            try:
                poster(events)
            except OSError:
                return
            watcher.acknowledge(events)

    watcher.observe_trade("005930", _kst(9, 10), Decimal(64000))
    deliver(_kst(9, 10))
    assert outbox.texts == []
    deliver(_kst(9, 10))
    deliver(_kst(9, 11))
    assert len(outbox.texts) == 1 and "삼성전자(005930)가 오늘 8.6% 떨어졌다." in outbox.texts[0]
    deliver(_kst(9, 13))
    assert [text for text in outbox.texts if "오늘" in text] == outbox.texts[:1]


class FakeStatus:
    """get_trading_status를 흉내 낸다. 종목마다 정해 둔 값이나 예외를 준다.

    @doc: knowledge/semantic/design/Deploy.md#71-단위-테스트
    """

    def __init__(self, values: dict[str, object]) -> None:
        self.values = values
        self.asked: list[str] = []

    def get_trading_status(self, instrument: Instrument) -> object:
        self.asked.append(instrument.symbol)
        value = self.values[instrument.symbol]
        if isinstance(value, Exception):
            raise value
        return value


class Status:
    """KisTradingStatus의 필요한 속성만.

    @doc: knowledge/semantic/design/Deploy.md#71-단위-테스트
    """

    def __init__(self, *, halted: bool | None = False, lower: str | None = None, close: str | None = None) -> None:
        self.halted = halted
        self.lower_limit = None if lower is None else Decimal(lower)
        self.previous_close = None if close is None else Decimal(close)
        self.checked_at = _kst(9, 1)


def _status_watch(tmp_path: Path, watcher: IntradayWatcher, holdings: list[str], status: FakeStatus | None, told: list[str]) -> IntradayStatusWatch:
    held = [tuple(_stock(symbol) for symbol in holdings)]
    watch = IntradayStatusWatch(
        watcher=watcher,
        data_dir=tmp_path,
        day=DAY,
        opening=_kst(9),
        holdings=lambda: held[0],
        status=status,
        tell=lambda key, text: told.append(text) if text not in told else None,
    )
    watch.held = held  # type: ignore[attr-defined]
    watch.start(holdings)
    return watch


def test_status_checks_halts_and_limits_only_after_the_open(tmp_path: Path) -> None:
    """개장 1분 뒤부터 10분마다 보유 종목만 묻고, 거래정지는 HALTED, 하한가는 그 값으로 판정한다. 전날 종가가 없으면 조회 값으로 채운다.

    @doc: knowledge/semantic/design/Deploy.md#157-장중-감시-알림
    """
    watcher = IntradayWatcher(data_dir=tmp_path, clock=lambda: _kst(8, 30))
    status = FakeStatus({"005930": Status(lower="49100", close="70000"), "000660": Status(halted=True)})
    told: list[str] = []
    watch = _status_watch(tmp_path, watcher, ["000660", "005930"], status, told)

    watch.step(_kst(9))
    assert status.asked == []
    watch.step(_kst(9, 1))
    assert sorted(status.asked) == ["000660", "005930"]
    watch.step(_kst(9, 10))
    assert len(status.asked) == 2
    watch.step(_kst(9, 11))
    assert len(status.asked) == 4
    watch.step(_kst(15, 30))
    assert len(status.asked) == 4

    watcher.observe_trade("005930", _kst(9, 12), Decimal(49100))
    kinds = {(event.kind, event.key) for event in watcher.check(_kst(9, 12))}
    assert (WatchKind.HALTED, "000660") in kinds
    assert (WatchKind.LIMIT_DOWN, "005930") in kinds
    assert watch.received_limits() == {"005930": Decimal(49100)}
    assert (WatchKind.NO_REFERENCE, "005930") not in kinds
    assert told == []


def test_status_failure_skips_that_symbol_and_is_told_once(tmp_path: Path) -> None:
    """한 종목의 조회가 실패해도 다른 종목을 묻고, 하루 한 번 알리며 다음 확인 때 다시 묻는다.

    @doc: knowledge/semantic/design/Deploy.md#157-장중-감시-알림
    """
    watcher = IntradayWatcher(data_dir=tmp_path, clock=lambda: _kst(8, 30))
    status = FakeStatus({"000660": ConnectionError("down"), "005930": Status(halted=True)})
    told: list[str] = []
    watch = _status_watch(tmp_path, watcher, ["000660", "005930"], status, told)
    watch.step(_kst(9, 1))
    watch.step(_kst(9, 11))
    assert status.asked == ["000660", "005930", "000660", "005930"]
    assert told == [f"[실시간] {DAY} 보유 종목의 거래정지·하한가를 조회하지 못했다: ConnectionError. 실시간 체결 감시는 계속한다."]
    assert any(event.kind is WatchKind.HALTED for event in watcher.check(_kst(9, 12)))


def test_no_holdings_means_no_queries_and_new_holdings_are_watched(tmp_path: Path) -> None:
    """보유 종목이 없으면 묻지 않고, 장중에 보유가 생기면 감시기에 다시 넣고 묻는다.

    @doc: knowledge/semantic/design/Deploy.md#157-장중-감시-알림
    """
    watcher = IntradayWatcher(data_dir=tmp_path, clock=lambda: _kst(8, 30))
    status = FakeStatus({"005930": Status()})
    watch = _status_watch(tmp_path, watcher, [], status, [])
    watch.step(_kst(9, 1))
    assert status.asked == []
    watcher.observe_trade("005930", _kst(9, 2), Decimal(60000))
    assert watcher.check(_kst(9, 2)) == ()

    watch.held[0] = (_stock("005930"),)  # type: ignore[attr-defined]
    watch.step(_kst(9, 11))
    assert status.asked == ["005930"]
    watcher.observe_trade("005930", _kst(9, 12), Decimal(60000))
    assert [event.kind for event in watcher.check(_kst(9, 12))] == [WatchKind.NO_REFERENCE]


def test_missing_previous_values_give_no_reference(tmp_path: Path) -> None:
    """저장소에도 조회에도 전날 종가가 없으면 감시기가 NO_REFERENCE를 내고 그 글을 만든다.

    @doc: knowledge/semantic/design/Deploy.md#157-장중-감시-알림
    """
    watcher = IntradayWatcher(data_dir=tmp_path, clock=lambda: _kst(8, 30))
    watch = _status_watch(tmp_path, watcher, ["005930"], FakeStatus({"005930": Status()}), [])
    watch.step(_kst(9, 1))
    watcher.observe_trade("005930", _kst(9, 2), Decimal(70000))
    (event,) = watcher.check(_kst(9, 2))
    assert event.kind is WatchKind.NO_REFERENCE
    assert "기준가를 몰라 오늘 등락은 볼 수 없다" in alert_text(event, tag="[모의매매]", names=NAMES, rules=RULES)


def test_daily_limit_stops_the_queries(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """하루 조회 한도에 닿으면 그날은 더 묻지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#157-장중-감시-알림
    """
    monkeypatch.setattr("roboframework.services.intraday_alerts.STATUS_DAILY_LIMIT", 3)
    watcher = IntradayWatcher(data_dir=tmp_path, clock=lambda: _kst(8, 30))
    status = FakeStatus({"000660": Status(), "005930": Status()})
    watch = _status_watch(tmp_path, watcher, ["000660", "005930"], status, [])
    watch.step(_kst(9, 1))
    watch.step(_kst(9, 11))
    watch.step(_kst(9, 21))
    assert len(status.asked) == 3 and watch.queries == 3
    assert STATUS_DAILY_LIMIT == 1500


class LoopWorld:
    """장중 감시를 켠 실시간 호가 서비스. 수집기는 받은 인자를 적고 바로 끝내는 가짜다.

    @doc: knowledge/semantic/design/Deploy.md#71-단위-테스트
    """

    def __init__(self, tmp_path: Path, *, watch: bool = True, telegram: bool = True) -> None:
        for name in ("data", "telegram"):
            (tmp_path / name).mkdir(exist_ok=True)
        holidays = tmp_path / "holidays.json"
        holidays.write_text(json.dumps({"2027": {"holidays": []}}))
        self.settings = RealtimeServiceSettings(
            data_dir=tmp_path / "data",
            holidays_file=holidays,
            environments=(KisEnvironment.LIVE,),
            telegram_dir=tmp_path / "telegram" if telegram else None,
            watch=watch,
        )
        self.now = _kst(8, 30)
        self.stop = threading.Event()
        self.made: list[tuple[int, dict]] = []
        self.background: list[object] = []
        self.status_error: Exception | None = None
        self.loop = RealtimeLoop(
            self.settings,
            lambda: _Sessions(),
            self._collector,
            self.stop,
            clock=lambda: self.now,
            make_status=self._status,
            background=self._background,
        )
        self.folder = TelegramFolder(tmp_path / "telegram")

    def _status(self) -> FakeStatus:
        if self.status_error is not None:
            raise self.status_error
        return FakeStatus({})

    def _background(self, work: object) -> object:
        self.background.append(work)
        return lambda: None

    def _collector(self, sessions: object, clock: object, sleep: object, **watch: object) -> "_Collector":
        self.made.append((3, watch))
        return _Collector(self)


class _Sessions:
    def close(self) -> None:
        pass


class _Collector:
    def __init__(self, world: LoopWorld) -> None:
        self.world = world

    def collect_day(self, *, holdings: tuple[str, ...], targets: tuple[str, ...]) -> RealtimeDayRecord:
        return RealtimeDayRecord(day=DAY, started_at=self.world.now, finished_at=self.world.now + timedelta(hours=7))


def test_watch_on_gives_the_collector_a_watcher_and_an_outbox_poster(tmp_path: Path) -> None:
    """감시를 켜면 감시기와 알림 넣기를 수집기에 넘기고 장중 확인을 뒤에서 돌리며, 넣은 글은 보낼 함에 간다.

    @doc: knowledge/semantic/design/Deploy.md#157-장중-감시-알림
    """
    world = LoopWorld(tmp_path)
    world.loop.tick()
    (_, watch), = world.made
    assert isinstance(watch["watcher"], IntradayWatcher) and isinstance(watch["on_alerts"], AlertPoster)
    assert len(world.background) == 1 and world.loop.status_watch is not None

    watch["on_alerts"]((_event(WatchKind.HALTED),))  # type: ignore[operator]
    (item,) = [item for item in world.folder.outbox() if "장중 알림" in item.content["text"]]
    assert item.content["text"].startswith("[매매: 계좌 종류 모름] 장중 알림 10:32\n005930의 거래가 정지되었다.")


@pytest.mark.parametrize(("watch", "telegram"), [(False, True), (True, False)])
def test_watch_off_or_without_telegram_keeps_the_old_collector(tmp_path: Path, watch: bool, telegram: bool) -> None:
    """감시를 끄거나 텔레그램 폴더가 없으면 감시기 없이 옛 방식으로 수집기를 만들고 뒤에서 돌리는 것도 없다.

    @doc: knowledge/semantic/design/Deploy.md#157-장중-감시-알림
    """
    world = LoopWorld(tmp_path, watch=watch, telegram=telegram)
    world.loop.tick()
    assert world.made == [(3, {})] and world.background == []


def test_watch_setup_failure_still_collects(tmp_path: Path) -> None:
    """감시를 만들다 실패하면 한 번 알리고 그날은 감시 없이 수집한다.

    @doc: knowledge/semantic/design/Deploy.md#157-장중-감시-알림
    """
    world = LoopWorld(tmp_path)
    world.status_error = RuntimeError("no token")
    world.loop.tick()
    assert world.made == [(3, {})]
    assert [item.content["text"] for item in world.folder.outbox() if "장중" in item.content["text"]] == [
        f"[실시간] {DAY} 장중 감시를 켜지 못했다: RuntimeError. 호가 수집은 계속한다."
    ]


def test_watch_setting_is_read_from_the_environment(tmp_path: Path) -> None:
    """ROBOFRAMEWORK_INTRADAY_WATCH는 기본 on이고 on·off만 받는다.

    @doc: knowledge/semantic/design/Deploy.md#151-설정
    """
    world = LoopWorld(tmp_path)
    environ = {
        "ROBOFRAMEWORK_DATA_DIR": str(world.settings.data_dir),
        "ROBOFRAMEWORK_MARKET_HOLIDAYS": str(world.settings.holidays_file),
    }
    assert RealtimeServiceSettings.from_env(environ).watch is True
    assert RealtimeServiceSettings.from_env({**environ, "ROBOFRAMEWORK_INTRADAY_WATCH": "OFF"}).watch is False
    with pytest.raises(ValueError, match="ROBOFRAMEWORK_INTRADAY_WATCH"):
        RealtimeServiceSettings.from_env({**environ, "ROBOFRAMEWORK_INTRADAY_WATCH": "maybe"})


_TODO = (
    "저절로 다시 붙으니 지금 할 일은 없고, 다시 받으면 알린다. "
    "다음 거래일에도 같은 알림이 오면 실시간 시세의 키 설정을 확인해 보길 권한다."
)


@pytest.mark.parametrize(
    ("event", "body"),
    [
        (
            _event(WatchKind.SESSION_STALE, "PAPER", since=_kst(9, 5)),
            "실시간 시세 연결 둘 가운데 첫 연결에 다 들어가지 않은 종목을 받는 연결에서 09:05부터 시세가 오지 않는다. "
            "보유 종목이 많아 이 연결로 받는 종목이 있으면 그 종목의 급락·하한가 알림이 늦거나 빠질 수 있다. "
            f"지수와 첫 연결의 보유 종목은 그대로 본다. {_TODO}",
        ),
        (
            _event(WatchKind.SESSION_STALE, "PAPER"),
            "실시간 시세 연결 둘 가운데 첫 연결에 다 들어가지 않은 종목을 받는 연결에서 감시를 켠 뒤로 아직 시세를 받지 못했다. "
            "보유 종목이 많아 이 연결로 받는 종목이 있으면 그 종목의 급락·하한가 알림이 늦거나 빠질 수 있다. "
            f"지수와 첫 연결의 보유 종목은 그대로 본다. {_TODO}",
        ),
        (
            _event(WatchKind.SESSION_STALE, "LIVE"),
            "실시간 시세 연결 둘 가운데 지수와 보유 종목을 먼저 받는 연결에서 감시를 켠 뒤로 아직 시세를 받지 못했다. "
            "지수 급락 알림과, 이 연결로 받는 보유 종목의 급락·하한가 알림이 늦거나 빠질 수 있다. "
            f"다른 연결은 받고 있다. {_TODO}",
        ),
        (
            _event(WatchKind.SESSION_RESUMED, "PAPER"),
            "첫 연결에 다 들어가지 않은 종목을 받는 실시간 시세 연결이 다시 시세를 받는다. 급락 알림도 다시 제때 간다.",
        ),
        (
            _event(WatchKind.SESSION_STALE, "OTHER", since=_kst(11)),
            "실시간 시세 연결 하나에서 11:00부터 시세가 오지 않는다. "
            f"이 연결로 받는 종목의 급락·하한가 알림이 늦거나 빠질 수 있다. 다른 연결은 받고 있다. {_TODO}",
        ),
        (
            _event(WatchKind.SESSION_RESUMED, "OTHER"),
            "실시간 시세 연결 하나가 다시 시세를 받는다. 급락 알림도 다시 제때 간다.",
        ),
    ],
    ids=["paper", "paper-never", "live-never", "paper-resumed", "unknown", "unknown-resumed"],
)
def test_session_texts_name_what_the_connection_carries(event: WatchEvent, body: str) -> None:
    """세션 사건의 글은 앱키 이름이나 상수 없이 무엇을 못 받는지, 어떤 알림이 늦을 수 있는지, 할 일을 쉬운 말로 적는다.

    마지막 수신 시각이 없으면(그날 한 번도 못 받음) 그렇게 적는다.

    @doc: knowledge/semantic/design/Deploy.md#157-장중-감시-알림
    """
    text = alert_text(event, tag="[모의매매]", names=NAMES, rules=RULES)
    assert text == f"[모의매매] 장중 알림 10:32\n{body}\n{NO_ORDER}"
    for word in ("LIVE", "PAPER", "OTHER", "앱키", "실전", "모의 키", "session", "None"):
        assert word not in body


_REJECTED_TODO = "고칠 것은 없고 다음 거래일에 다시 등록한다. 오늘은 증권사 앱에서 직접 보길 권한다."


@pytest.mark.parametrize(
    ("event", "body"),
    [
        (
            _event(WatchKind.SUBSCRIPTION_REJECTED, "holdings", since=_kst(8, 31), symbols=("005930",)),
            "보유 종목 1개(삼성전자(005930))의 실시간 시세 등록이 08:31에 거부되었다. 오늘은 다시 받지 않으므로 "
            f"이 종목의 급락·하한가 알림은 오늘 오지 않는다. {_REJECTED_TODO}",
        ),
        (
            _event(
                WatchKind.SUBSCRIPTION_REJECTED,
                "holdings",
                since=_kst(9, 40),
                symbols=("000270", "000660", "005380", "005930", "035420"),
            ),
            "보유 종목 5개(000270, SK하이닉스(000660), 005380 외 2개)의 실시간 시세 등록이 09:40에 거부되었다. "
            f"오늘은 다시 받지 않으므로 이 종목의 급락·하한가 알림은 오늘 오지 않는다. {_REJECTED_TODO}",
        ),
        (
            _event(WatchKind.SUBSCRIPTION_REJECTED, "index", symbols=("KOSPI",)),
            "KOSPI 지수의 실시간 시세 등록이 거부되었다. 오늘은 다시 받지 않으므로 "
            f"오늘 KOSPI 지수의 급락 알림은 오지 않는다. {_REJECTED_TODO}",
        ),
        (
            _event(WatchKind.SUBSCRIPTION_REJECTED, "index", since=_kst(11, 5), symbols=("KOSPI200",)),
            "KOSPI200 지수의 실시간 시세 등록이 11:05에 거부되었다. 오늘은 다시 받지 않으므로 "
            f"오늘 KOSPI200 지수의 급락 알림은 오지 않는다. {_REJECTED_TODO}",
        ),
        (
            _event(WatchKind.SUBSCRIPTION_REJECTED, "other", since=_kst(10), symbols=("A", "B")),
            "실시간 시세 등록 2건(A, B)이 10:00에 거부되었다. 오늘은 다시 받지 않으므로 "
            f"이 등록의 급락 알림은 오늘 오지 않는다. {_REJECTED_TODO}",
        ),
    ],
    ids=["one-holding", "many-holdings", "index-no-since", "late-second-index", "unknown-group"],
)
def test_rejected_subscriptions_say_which_alerts_will_not_come(event: WatchEvent, body: str) -> None:
    """등록 거부의 글은 오늘 오지 않을 알림과 할 일을 적고, 종목은 이름(코드)로 셋까지 적고 나머지는 수로 줄인다.

    @doc: knowledge/semantic/design/Deploy.md#157-장중-감시-알림
    """
    names = {"005930": "삼성전자", "000660": "SK하이닉스"}
    text = alert_text(event, tag="[모의매매]", names=names, rules=RULES)
    assert text == f"[모의매매] 장중 알림 10:32\n{body}\n{NO_ORDER}"
    assert "holdings" not in text and "index" not in text and "None" not in text
    # 거부되지 않은 지수를 계속 본다고 단정하지 않는다(앞서 거부되었을 수 있다).
    assert "그대로" not in text and "계속" not in text
