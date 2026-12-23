"""수집기들이 함께 쓰는 실패 처리 테스트. 기다리기는 가짜다.

@doc: knowledge/semantic/design/Data.md#8-실패-처리
"""

import errno
from collections.abc import Callable
from datetime import date, datetime, timedelta
from pathlib import Path

import pytest

from roboframework.collector import CollectionStopped
from roboframework.collector.failures import FailureGuard
from roboframework.market import Market
from roboframework.marketdata import FailureKind, MarketDataError
from roboframework.storage import DailyBarError, StopLog, StopRecord, StorageError

KR = Market.KR
DAY = date(2026, 12, 15)
NOW = datetime(2026, 12, 15, 21, 0, tzinfo=KR.timezone)
MIDNIGHT = datetime(2026, 12, 16, tzinfo=KR.timezone)


def failure(kind: FailureKind, code: str | None = None) -> MarketDataError:
    """@doc: knowledge/semantic/design/Data.md#10-테스트"""
    return MarketDataError("appkey=SECRET", kind=kind, code=code)


class Script:
    """정한 순서대로 실패하거나 성공하는 공급원 호출.

    @doc: knowledge/semantic/design/Data.md#10-테스트
    """

    def __init__(self, *steps: object) -> None:
        self.steps = list(steps)
        self.calls = 0

    def __call__(self) -> object:
        self.calls += 1
        step = self.steps.pop(0) if len(self.steps) > 1 else self.steps[0]
        if isinstance(step, Exception):
            raise step
        return step


class Setup:
    """실패 처리와 그 주변.

    @doc: knowledge/semantic/design/Data.md#10-테스트
    """

    def __init__(self, root: Path) -> None:
        self.stops = StopLog(root)
        self.now = NOW
        self.waits: list[float] = []
        self.notified: list[StopRecord] = []
        self.guard = self.build("minute_bars")

    def build(self, name: str, on_stop: Callable[[StopRecord], None] | None = None) -> FailureGuard:
        return FailureGuard(
            collector=name,
            stops=self.stops,
            clock=lambda: self.now,
            sleep=self.waits.append,
            on_stop=on_stop or self.notified.append,
        )

    def stop(self, fetch: Callable[[], object], **place: object) -> StopRecord:
        with pytest.raises(CollectionStopped) as caught:
            self.guard.call(fetch, **place)
        return caught.value.record


@pytest.fixture
def setup(tmp_path: Path) -> Setup:
    """@doc: knowledge/semantic/design/Data.md#10-테스트"""
    return Setup(tmp_path)


@pytest.mark.parametrize(
    ("kind", "calls", "waits", "resume_at"),
    [
        (FailureKind.AUTH, 1, [], None),
        (FailureKind.RATE_LIMIT, 3, [2, 10], NOW),
        (FailureKind.DAILY_LIMIT, 1, [], MIDNIGHT),
        (FailureKind.TRANSIENT, 3, [5, 30], NOW),
        (FailureKind.MALFORMED, 1, [], None),
        (FailureKind.STORAGE, 1, [], None),
        (FailureKind.UNKNOWN, 3, [5, 30], NOW),
    ],
)
def test_each_kind_follows_the_table(
    setup: Setup, kind: FailureKind, calls: int, waits: list[float], resume_at: datetime | None
) -> None:
    """@doc: knowledge/semantic/design/Data.md#81-처리표"""
    fetch = Script(failure(kind, "E1"))
    record = setup.stop(fetch, day=DAY, symbol="005930")
    assert (fetch.calls, setup.waits) == (calls, waits)
    assert (record.kind, record.code, record.day, record.symbol) == (kind, "E1", DAY, "005930")
    assert (record.stopped_at, record.resume_at) == (NOW, resume_at)
    assert record.action
    assert setup.stops.read(KR, "minute_bars") == record
    assert setup.notified == [record]


def test_instrument_failures_stop_only_across_three_instruments(setup: Setup) -> None:
    """@doc: knowledge/semantic/design/Data.md#81-처리표"""

    def fail(symbol: str) -> None:
        setup.guard.call(
            Script(failure(FailureKind.INSTRUMENT, "E1")), symbol=symbol, skippable=True
        )

    for symbol in ("000001", "000002"):
        with pytest.raises(MarketDataError):
            fail(symbol)
    setup.guard.call(Script("정상"), symbol="000003", skippable=True)
    for symbol in ("000004", "000005"):
        with pytest.raises(MarketDataError):
            fail(symbol)
    with pytest.raises(CollectionStopped) as caught:
        fail("000006")
    assert (caught.value.record.symbol, setup.waits) == ("000006", [])


def test_data_that_is_not_ready_is_not_a_failure(setup: Setup) -> None:
    """@doc: knowledge/semantic/design/Data.md#81-처리표"""
    for _ in range(4):
        with pytest.raises(MarketDataError):
            setup.guard.call(Script(failure(FailureKind.NOT_READY)), day=DAY)
    assert (setup.waits, setup.notified) == ([], [])


def test_every_kind_has_a_test() -> None:
    """@doc: knowledge/semantic/design/Data.md#81-처리표"""
    (table,) = (
        mark.args[1]
        for mark in test_each_kind_follows_the_table.pytestmark
        if mark.name == "parametrize"
    )
    others = {FailureKind.INSTRUMENT, FailureKind.NOT_READY}
    assert {row[0] for row in table} | others == set(FailureKind)


def test_needed_instrument_cannot_be_skipped(setup: Setup) -> None:
    """@doc: knowledge/semantic/design/Data.md#85-failureguard"""
    fetch = Script(failure(FailureKind.INSTRUMENT))
    assert setup.stop(fetch, symbol="005930").kind == "INSTRUMENT"
    assert fetch.calls == 1


def test_retry_succeeds_and_resets_every_count(setup: Setup) -> None:
    """@doc: knowledge/semantic/design/Data.md#82-횟수-세기"""
    transient, limited = failure(FailureKind.TRANSIENT), failure(FailureKind.RATE_LIMIT)
    for _ in range(2):
        fetch = Script(transient, limited, transient, limited, "정상")
        assert setup.guard.call(fetch) == "정상"
    assert setup.waits == [5, 2, 30, 10] * 2
    assert setup.notified == []


def test_alternating_reasons_still_stop(setup: Setup) -> None:
    """@doc: knowledge/semantic/design/Data.md#82-횟수-세기"""
    first, second = failure(FailureKind.UNKNOWN, "E1"), failure(FailureKind.UNKNOWN, "E2")
    fetch = Script(first, second, first, second, first, second)
    assert setup.stop(fetch).code == "E1"
    assert fetch.calls == 5


def test_token_issue_limit_waits_more_than_a_minute(setup: Setup) -> None:
    """@doc: knowledge/semantic/design/Data.md#81-처리표"""
    setup.guard.call(Script(failure(FailureKind.RATE_LIMIT, "EGW00133"), "정상"))
    assert setup.waits == [61]


@pytest.mark.parametrize(
    ("error", "kind", "code"),
    [
        (OSError(errno.ENOSPC, "full"), "STORAGE", "ENOSPC"),
        (StorageError("broken"), "STORAGE", "StorageError"),
        (DailyBarError("bad price"), "MALFORMED", "DailyBarError"),
    ],
)
def test_storage_failures_stop_at_once(
    setup: Setup, error: Exception, kind: str, code: str
) -> None:
    """@doc: knowledge/semantic/design/Data.md#81-처리표"""
    with pytest.raises(CollectionStopped) as caught:
        setup.guard.storage(Script(error), day=DAY)
    record = caught.value.record
    assert (record.kind, record.code, record.day) == (kind, code, DAY)
    assert caught.value.__cause__ is error


def test_daily_limit_blocks_until_the_reset_and_notifies_once(setup: Setup) -> None:
    """@doc: knowledge/semantic/design/Data.md#84-알림"""
    setup.guard.start()
    setup.stop(Script(failure(FailureKind.DAILY_LIMIT, "22")), day=DAY)
    # 프로그램을 다시 켜도 파일에서 이어진다.
    again = setup.build("minute_bars")
    setup.now = MIDNIGHT - timedelta(seconds=1)
    with pytest.raises(CollectionStopped):
        again.start()
    # 같은 한도에 걸린 다른 단계도 그날은 다시 알리지 않는다.
    setup.guard = setup.build("daily_adjusted")
    setup.stop(Script(failure(FailureKind.DAILY_LIMIT, "22")))
    assert len(setup.notified) == 1

    setup.now = MIDNIGHT
    again.start()
    setup.guard = again
    setup.stop(Script(failure(FailureKind.DAILY_LIMIT, "22")), day=DAY)
    assert len(setup.notified) == 2


def test_stop_is_resolved_by_success_at_the_same_place(setup: Setup) -> None:
    """@doc: knowledge/semantic/design/Data.md#83-멈춤-기록"""
    setup.stop(Script(failure(FailureKind.AUTH)), day=DAY, symbol="000002")
    setup.now += timedelta(hours=1)
    guard = setup.build("minute_bars")
    guard.start()
    guard.call(Script("정상"), day=DAY, symbol="000001")
    assert setup.stops.read(KR, "minute_bars").is_open
    guard.call(Script("정상"), day=DAY, symbol="000002")
    record = setup.stops.read(KR, "minute_bars")
    assert (record.kind, record.resolved_at) == ("AUTH", setup.now)


def test_storage_stop_is_resolved_only_at_the_end(setup: Setup) -> None:
    """@doc: knowledge/semantic/design/Data.md#83-멈춤-기록"""
    with pytest.raises(CollectionStopped):
        setup.guard.storage(Script(OSError(errno.ENOSPC, "full")))
    setup.guard.start()
    setup.guard.call(Script("정상"))
    assert setup.stops.read(KR, "minute_bars").is_open
    setup.guard.finish()
    assert not setup.stops.read(KR, "minute_bars").is_open


def test_finish_without_any_call_proves_nothing(setup: Setup) -> None:
    """@doc: knowledge/semantic/design/Data.md#85-failureguard"""
    setup.stop(Script(failure(FailureKind.AUTH)), day=DAY)
    setup.guard.start()
    setup.guard.finish()
    assert setup.stops.read(KR, "minute_bars").is_open


def test_failing_receiver_does_not_lose_the_record(
    setup: Setup, caplog: pytest.LogCaptureFixture
) -> None:
    """@doc: knowledge/semantic/design/Data.md#84-알림"""

    def fail(_: StopRecord) -> None:
        raise RuntimeError("bot token SECRET")

    setup.guard = setup.build("minute_bars", fail)
    record = setup.stop(Script(failure(FailureKind.AUTH, "E1")))
    assert setup.stops.read(KR, "minute_bars") == record
    assert "RuntimeError" in caplog.text
    assert "SECRET" not in caplog.text


def test_unwritable_record_still_notifies_and_raises(
    setup: Setup, monkeypatch: pytest.MonkeyPatch
) -> None:
    """@doc: knowledge/semantic/design/Data.md#83-멈춤-기록"""
    full = Script(OSError(errno.ENOSPC, "full"))
    monkeypatch.setattr(setup.stops, "write", lambda *_: full())
    with pytest.raises(CollectionStopped):
        setup.guard.storage(Script(OSError(errno.ENOSPC, "full")))
    assert [record.code for record in setup.notified] == ["ENOSPC"]


def test_broken_record_stops_once_and_is_replaced(setup: Setup, tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#83-멈춤-기록"""
    setup.stop(Script(failure(FailureKind.AUTH)))
    (path,) = tmp_path.rglob("minute_bars.json")
    path.write_text("{", encoding="utf-8")
    with pytest.raises(CollectionStopped):
        setup.guard.start()
    setup.guard.start()
    assert setup.stops.read(KR, "minute_bars").kind == "STORAGE"


def test_source_message_stays_out_of_logs_files_and_the_exception(
    setup: Setup, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """@doc: knowledge/semantic/design/Data.md#83-멈춤-기록"""
    caplog.set_level("DEBUG")
    with pytest.raises(CollectionStopped) as caught:
        setup.guard.call(Script(failure(FailureKind.TRANSIENT, "E1")), symbol="005930")
    assert "SECRET" not in caplog.text + str(caught.value)
    assert not any(b"SECRET" in path.read_bytes() for path in tmp_path.rglob("*.json"))
    for text in ("TRANSIENT", "E1", "minute_bars", "005930", "stopped_at", "resume_at", "action"):
        assert text in caplog.text
