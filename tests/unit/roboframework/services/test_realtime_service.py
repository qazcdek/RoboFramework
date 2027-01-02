"""실시간 호가 서비스의 단위 테스트. 세션과 시계는 가짜이고 외부를 부르지 않는다.

@doc: knowledge/semantic/design/Deploy.md#71-단위-테스트
"""

import json
import threading
from dataclasses import replace
from datetime import date, datetime, time, timedelta
from pathlib import Path

import pytest

from roboframework.collector.realtime import RealtimeQuoteCollector, RealtimeSessions
from roboframework.market import Market
from roboframework.marketdata.kis import KisEnvironment
from roboframework.services.cli import main
from roboframework.services.realtime import (
    RealtimeInUseError,
    RealtimeLock,
    RealtimeLoop,
    RealtimeServiceSettings,
    check_keys,
)
from roboframework.services.telegram_folder import TelegramFolder
from roboframework.storage import RealtimeDayLog, RealtimeDayRecord

KST = Market.KR.timezone
DAY = date(2027, 1, 5)  # 화요일, 09:00에 연다
LATE = date(2027, 1, 4)  # 월요일, 10:00에 연다
HOLIDAY = date(2027, 1, 6)


def _kst(day: date, hour: int, minute: int = 0) -> datetime:
    return datetime.combine(day, time(hour, minute), KST)


class FakeClient:
    """아무 사건도 주지 않고, 받을 때마다 가짜 시계를 옮기는 세션.

    @doc: knowledge/semantic/design/Deploy.md#71-단위-테스트
    """

    def __init__(self, world: "World") -> None:
        self.world = world
        self.subscribed: list[tuple[object, object]] = []
        self.closed = False

    def subscribe(self, channel: object, key: object) -> None:
        self.subscribed.append((channel, key))

    def unsubscribe(self, channel: object, key: object) -> None:
        self.subscribed.remove((channel, key))

    def receive(self, timeout: float = 1.0) -> tuple:
        self.world.now += self.world.receive_step
        if self.world.stop_at is not None and self.world.now >= self.world.stop_at:
            self.world.stop.set()
        return ()

    def close(self) -> None:
        self.closed = True


class World:
    """임시 데이터 폴더, 가짜 시계, 가짜 세션으로 만든 실시간 호가 서비스 하나. 수집기는 진짜다.

    @doc: knowledge/semantic/design/Deploy.md#71-단위-테스트
    """

    def __init__(self, tmp_path: Path, *, telegram: bool = True, watch: bool = False) -> None:
        for name in ("data", "targets", "telegram"):
            (tmp_path / name).mkdir(exist_ok=True)
        holidays = tmp_path / "holidays.json"
        holidays.write_text(json.dumps({"2027": {"holidays": [HOLIDAY.isoformat()], "late_open": {LATE.isoformat(): "10:00"}}}))
        self.settings = RealtimeServiceSettings(
            data_dir=tmp_path / "data",
            holidays_file=holidays,
            environments=(KisEnvironment.LIVE,),
            targets_dir=tmp_path / "targets",
            telegram_dir=tmp_path / "telegram" if telegram else None,
            watch=watch,
        )
        self.now = _kst(DAY, 8)
        self.receive_step = timedelta(minutes=30)
        self.stop = threading.Event()
        self.stop_at: datetime | None = None
        self.fail: Exception | None = None
        self.calls: list[tuple[datetime, tuple[str, ...], tuple[str, ...]]] = []
        self.clients: list[FakeClient] = []
        self.loop = RealtimeLoop(self.settings, self._sessions, self._collector, self.stop, clock=lambda: self.now)
        self.log = RealtimeDayLog(self.settings.data_dir)
        self.folder = TelegramFolder(tmp_path / "telegram")

    def _sessions(self) -> RealtimeSessions:
        def make(**_: object) -> FakeClient:
            client = FakeClient(self)
            self.clients.append(client)
            return client

        return RealtimeSessions(environments=self.settings.environments, make_client=make, clock=lambda: self.now, sleep=lambda _: None)

    def _collector(self, sessions: RealtimeSessions, clock, sleep, **watch) -> "Recording":  # type: ignore[no-untyped-def]
        return Recording(
            self,
            RealtimeQuoteCollector(sessions=sessions, data_dir=self.settings.data_dir, clock=clock, sleep=sleep, **watch),
        )

    def at(self, moment: datetime) -> None:
        self.now = moment
        self.loop.tick()

    def texts(self) -> list[str]:
        return [item.content["text"] for item in self.folder.outbox()]  # type: ignore[index]


class Recording:
    """부른 때와 넘긴 종목을 적고 진짜 수집기를 부른다.

    @doc: knowledge/semantic/design/Deploy.md#71-단위-테스트
    """

    def __init__(self, world: World, inner: RealtimeQuoteCollector) -> None:
        self.world, self.inner = world, inner

    def collect_day(self, *, holdings: tuple[str, ...], targets: tuple[str, ...]) -> RealtimeDayRecord:
        self.world.calls.append((self.world.now, holdings, targets))
        if self.world.fail is not None:
            raise self.world.fail
        return self.inner.collect_day(holdings=holdings, targets=targets)


def test_trading_day_runs_once_from_0830_to_the_close(tmp_path: Path) -> None:
    """거래일 08:30에 시작해 15:40에 끝나고, 그날 기록을 끝낸 뒤 그날은 다시 하지 않으며 세션을 닫는다. 목표 종목을 넘긴다.

    @doc: knowledge/semantic/design/Deploy.md#152-때와-끝
    """
    world = World(tmp_path)
    (tmp_path / "targets" / f"{DAY}.json").write_text(json.dumps({"target": {"weights": [{"symbol": "005930"}, {"symbol": "000660"}]}}))
    world.at(_kst(DAY, 8, 29))
    assert world.calls == []

    world.at(_kst(DAY, 8, 30))

    assert world.calls == [(_kst(DAY, 8, 30), (), ("005930", "000660"))]
    assert world.now >= _kst(DAY, 15, 40)
    record = world.log.read(Market.KR, DAY)
    assert record is not None and record.finished_at is not None
    assert world.clients[0].closed and world.clients[0].subscribed == []
    world.at(_kst(DAY, 15, 39))
    assert len(world.calls) == 1


def test_holidays_weekends_and_after_the_close_do_nothing(tmp_path: Path) -> None:
    """휴장일, 주말, 15:40 뒤, 휴장일 파일에 없는 해에는 세션을 열지 않는다. 해를 모르면 한 번 알린다.

    @doc: knowledge/semantic/design/Deploy.md#152-때와-끝
    """
    world = World(tmp_path)
    world.at(_kst(HOLIDAY, 9))
    world.at(_kst(date(2027, 1, 9), 9))
    world.at(_kst(DAY, 15, 40))
    world.at(_kst(date(2028, 1, 4), 9))
    world.at(_kst(date(2028, 1, 4), 9, 1))
    assert world.calls == [] and world.clients == []
    assert len(world.texts()) == 1 and "휴장일을 알 수 없어" in world.texts()[0]


def test_late_opening_day_starts_30_minutes_before_the_open(tmp_path: Path) -> None:
    """10:00에 여는 날은 09:30에 시작한다.

    @doc: knowledge/semantic/design/Deploy.md#152-때와-끝
    """
    world = World(tmp_path)
    world.at(_kst(LATE, 8, 30))
    world.at(_kst(LATE, 9, 29))
    assert world.calls == []
    world.at(_kst(LATE, 9, 30))
    assert [call[0] for call in world.calls] == [_kst(LATE, 9, 30)]


@pytest.mark.parametrize(("day", "opening_hour"), [(DAY, 9), (LATE, 10)], ids=["regular", "late"])
def test_intraday_feed_stale_waits_for_the_calendar_opening(
    tmp_path: Path, day: date, opening_hour: int
) -> None:
    """개장 전부터 받아도 개장 유예와 무응답 시간이 모두 지난 뒤 처음 알린다.

    @doc: knowledge/semantic/design/Deploy.md#157-장중-감시-알림
    """
    world = World(tmp_path, watch=True)
    world.receive_step = timedelta(minutes=1)
    start = _kst(day, opening_hour) - timedelta(minutes=30)

    world.at(start)

    assert [call[0] for call in world.calls] == [start]
    (alert,) = [text for text in world.texts() if "실시간 시세가" in text]
    assert f"장중 알림 {opening_hour:02d}:07\n" in alert


def test_stop_signal_pauses_the_day_and_a_restart_continues_it(tmp_path: Path) -> None:
    """멈춤 신호가 오면 수집기가 바로 끝나고 그날은 끝나지 않은 채 남는다. 다시 켜면 이어 받고 꺼진 구간을 restart로 적는다.

    @doc: knowledge/semantic/design/Deploy.md#153-다시-켜짐
    """
    world = World(tmp_path)
    world.stop_at = _kst(DAY, 10)
    world.at(_kst(DAY, 8, 30))
    paused = world.log.read(Market.KR, DAY)
    assert paused is not None and paused.finished_at is None
    assert paused.saved_at is not None and paused.saved_at < _kst(DAY, 15, 40)
    assert world.now < _kst(DAY, 11)

    again = World(tmp_path)
    again.at(_kst(DAY, 11))
    record = again.log.read(Market.KR, DAY)
    assert record is not None and record.finished_at is not None
    assert any(gap.reason == "restart" for gap in record.gaps)
    assert again.texts()[-1].startswith(f"[실시간] {DAY} 호가 수집을 마쳤다: 행 없음, 빈 구간")


def test_finished_day_is_not_collected_again_after_a_restart(tmp_path: Path) -> None:
    """그날 기록에 finished_at이 있으면 다시 켜도 부르지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#153-다시-켜짐
    """
    world = World(tmp_path)
    world.log.write(Market.KR, RealtimeDayRecord(day=DAY, started_at=_kst(DAY, 8, 30), finished_at=_kst(DAY, 15, 40)))
    world.at(_kst(DAY, 10))
    assert world.calls == [] and world.clients == []


def test_failure_retries_after_a_minute_and_is_told_once(tmp_path: Path) -> None:
    """수집기가 예외를 내면 세션을 닫고 1분 뒤 다시 부르며, 알림은 그날 한 번이고 예외의 글은 넣지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#154-실패와-알림
    """
    world = World(tmp_path)
    world.fail = OSError("secret-ish detail")
    world.at(_kst(DAY, 9))
    world.at(_kst(DAY, 9, 0))
    world.at(_kst(DAY, 9, 1))
    assert [call[0] for call in world.calls] == [_kst(DAY, 9), _kst(DAY, 9, 1)]
    assert all(client.closed for client in world.clients)
    assert world.texts() == [f"[실시간] {DAY} 호가 수집이 멈췄다: OSError. 1분 뒤 다시 붙는다."]

    world.fail = None
    world.at(_kst(DAY, 9, 2))
    record = world.log.read(Market.KR, DAY)
    assert record is not None and record.finished_at is not None


def test_holdings_come_from_the_order_journal(tmp_path: Path) -> None:
    """계좌 폴더가 있으면 주문 기록이 아는 보유 종목을 넘기고, 읽지 못하면 비운다.

    @doc: knowledge/semantic/design/Deploy.md#151-설정
    """
    from roboframework.trading.journal import OrderJournal

    world = World(tmp_path)
    (tmp_path / "trading").mkdir()
    (tmp_path / "trading" / OrderJournal(tmp_path / "trading").path.name).write_text("not json\n")
    settings = replace(world.settings, trading_dir=tmp_path / "trading")
    loop = RealtimeLoop(settings, world._sessions, world._collector, world.stop, clock=lambda: world.now)
    world.now = _kst(DAY, 9)
    loop.tick()
    assert world.calls[0][1] == ()


def test_settings_keys_and_lock(tmp_path: Path) -> None:
    """설정의 기본 세션은 live,paper이고, 키 이름이 없으면 이름만 담은 오류, 두 번째 잠금은 RealtimeInUseError, `run realtime`은 설정 오류 `2`다.

    @doc: knowledge/semantic/design/Deploy.md#151-설정
    """
    world = World(tmp_path)
    environ = {
        "ROBOFRAMEWORK_DATA_DIR": str(world.settings.data_dir),
        "ROBOFRAMEWORK_MARKET_HOLIDAYS": str(world.settings.holidays_file),
    }
    read = RealtimeServiceSettings.from_env(environ)
    assert read.environments == (KisEnvironment.LIVE, KisEnvironment.PAPER)
    assert read.key_names() == ("KIS_APP_KEY", "KIS_APP_SECRET", "KIS_PAPER_APP_KEY", "KIS_PAPER_APP_SECRET")
    assert RealtimeServiceSettings.from_env({**environ, "ROBOFRAMEWORK_REALTIME_SESSIONS": "live"}).environments == (KisEnvironment.LIVE,)
    for value in ("real", "live,live"):
        with pytest.raises(ValueError, match="ROBOFRAMEWORK_REALTIME_SESSIONS"):
            RealtimeServiceSettings.from_env({**environ, "ROBOFRAMEWORK_REALTIME_SESSIONS": value})

    values = {"KIS_APP_KEY": "real-key-value", "KIS_APP_SECRET": "real-secret-value"}
    with pytest.raises(ValueError, match="KIS_PAPER_APP_KEY") as raised:
        check_keys(read, values.get)
    assert "real-key-value" not in str(raised.value)

    with RealtimeLock(world.settings.data_dir), pytest.raises(RealtimeInUseError):
        with RealtimeLock(world.settings.data_dir):
            pass

    stop = threading.Event()
    stop.set()
    assert main(["run", "realtime"], environ={**environ, "ROBOFRAMEWORK_REALTIME_SESSIONS": "live"}, stop=stop) == 2

