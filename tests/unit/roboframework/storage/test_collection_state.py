"""멈춤 기록, API 호출 수, 수정주가 진행의 저장 테스트.

@doc: knowledge/semantic/design/Data.md#83-멈춤-기록
"""

from dataclasses import replace
from datetime import UTC, date, datetime
from pathlib import Path

import pytest

from roboframework.market import Market
from roboframework.storage import (
    AdjustedProgress,
    AdjustedProgressLog,
    CallCountLog,
    FailureLog,
    FailureRecord,
    RawDayDiff,
    RawDiffLog,
    RawValueDiff,
    StopLog,
    StopRecord,
    StorageError,
)

KR = Market.KR
DAY = date(2026, 12, 15)
AT = datetime(2026, 12, 15, 21, 0, tzinfo=KR.timezone)
STOP = StopRecord(
    collector="minute_bars",
    kind="DAILY_LIMIT",
    code="22",
    day=DAY,
    symbol="005930",
    action="할 일 없음.",
    stopped_at=AT,
    resume_at=datetime(2026, 12, 16, tzinfo=KR.timezone),
)


def test_stop_is_kept_per_collector(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#83-멈춤-기록"""
    log = StopLog(tmp_path)
    assert log.read(KR, "minute_bars") is None
    assert log.read_all(KR) == ()
    plain = StopRecord(collector="daily_raw", kind="AUTH", action="확인한다.", stopped_at=AT)
    log.write(KR, STOP)
    log.write(KR, plain)
    resolved = replace(STOP, resolved_at=AT)
    log.write(KR, resolved)
    assert StopLog(tmp_path).read(KR, "minute_bars") == resolved
    assert log.read_all(KR) == (plain, resolved)
    assert (plain.is_open, resolved.is_open) == (True, False)


def test_wrong_stop_is_rejected(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#83-멈춤-기록"""
    for fields in ({"action": ""}, {"stopped_at": datetime(2026, 12, 15)}):
        with pytest.raises(ValueError):
            replace(STOP, **fields)
    with pytest.raises(TypeError):
        replace(STOP, code=22)
    with pytest.raises(ValueError):
        StopLog(tmp_path).read(KR, "../minute_bars")


def test_calls_are_counted_per_day_and_survive_a_restart(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#92-원주가"""
    log = CallCountLog(tmp_path)
    assert log.read(KR, "data_go_kr", DAY) == 0
    log.add(KR, "data_go_kr", DAY, 2)
    log.add(KR, "data_go_kr", date(2026, 12, 16), 1)
    CallCountLog(tmp_path).add(KR, "data_go_kr", DAY, 2)
    assert log.read(KR, "data_go_kr", DAY) == 4
    assert log.read(KR, "data_go_kr", date(2026, 12, 16)) == 1
    assert log.read(KR, "kis", DAY) == 0
    with pytest.raises(ValueError):
        log.add(KR, "data_go_kr", DAY, 0)


def test_progress_merges_by_symbol(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#94-수정주가"""
    log = AdjustedProgressLog(tmp_path)
    done = AdjustedProgress(since=DAY, through=DAY, shares_through=DAY)
    started = replace(done, through=date(2026, 12, 16))
    empty = replace(done, is_empty=True)
    log.update(KR, {"005930": started, "000660": done})
    log.update(KR, {"005930": empty})
    log.update(KR, {})
    assert AdjustedProgressLog(tmp_path).read(KR) == {"000660": done, "005930": empty}
    for wrong in (None, datetime.now(UTC)):
        with pytest.raises(TypeError):
            replace(done, through=wrong)


def test_failures_are_put_and_removed_by_key(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#86-실패한-것의-차례"""
    log = FailureLog(tmp_path)
    record = FailureRecord(failed_at=AT, reason="INSTRUMENT E1")
    log.put(KR, "daily_raw", "2026-12-15", record)
    log.put(KR, "security_group", "005930", record)
    assert FailureLog(tmp_path).read(KR, "daily_raw") == {"2026-12-15": record}
    log.put(KR, "daily_raw", "2026-12-15", None)
    log.put(KR, "daily_raw", "2026-12-16", None)
    assert log.read(KR, "daily_raw") == {}
    assert log.read(KR, "security_group") == {"005930": record}
    with pytest.raises(ValueError):
        FailureRecord(failed_at=datetime(2026, 12, 15), reason="E1")


def test_broken_files_are_errors(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#3-파일"""
    StopLog(tmp_path).write(KR, STOP)
    CallCountLog(tmp_path).add(KR, "data_go_kr", DAY, 2)
    AdjustedProgressLog(tmp_path).update(
        KR, {"005930": AdjustedProgress(since=DAY, through=DAY, shares_through=DAY)}
    )
    record = FailureRecord(failed_at=AT, reason="E1")
    FailureLog(tmp_path).put(KR, "daily_raw", "2026-12-15", record)
    paths = [path for path in tmp_path.rglob("*.json")]
    assert len(paths) == 4
    for text in ("{", '{"version": 2}', '{"version": 1}'):
        for path in paths:
            path.write_text(text, encoding="utf-8")
        with pytest.raises(StorageError):
            StopLog(tmp_path).read(KR, "minute_bars")
        with pytest.raises(StorageError):
            CallCountLog(tmp_path).add(KR, "data_go_kr", DAY, 2)
        with pytest.raises(StorageError):
            AdjustedProgressLog(tmp_path).read(KR)
        with pytest.raises(StorageError):
            FailureLog(tmp_path).read(KR, "daily_raw")


def test_raw_diff_is_kept_per_day(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#67-임시-원주가"""
    log = RawDiffLog(tmp_path)
    assert log.read(KR, DAY) is None
    diff = RawDayDiff(
        day=DAY,
        provisional_source="kis",
        final_source="data_go_kr",
        compared=2,
        only_provisional=("000003",),
        only_final=("000004", "000005"),
        differences=(
            RawValueDiff(symbol="005930", field="close", provisional="100", final="101"),
            RawValueDiff(symbol="000660", field="traded", provisional="true", final="false"),
        ),
    )
    log.write(KR, diff)
    assert log.read(KR, DAY) == diff
    assert log.read(KR, date(2026, 12, 16)) is None
    path = tmp_path / "marketdata" / "daily_raw_diff" / "KR" / "2026" / "2026-12-15.json"
    assert path.exists()
    path.write_text('{"version": 1, "day": "x"}', encoding="utf-8")
    with pytest.raises(StorageError):
        log.read(KR, DAY)


def test_raw_diff_checks_its_fields() -> None:
    """@doc: knowledge/semantic/design/Data.md#67-임시-원주가"""
    with pytest.raises(ValueError):
        RawValueDiff(symbol="005930", field="price", provisional="1", final="2")
    with pytest.raises(TypeError):
        RawValueDiff(symbol="005930", field="close", provisional=1, final="2")
    with pytest.raises(ValueError):
        RawDayDiff(day=DAY, provisional_source="kis", final_source="data_go_kr", compared=-1)
    with pytest.raises(TypeError):
        RawDayDiff(
            day=DAY, provisional_source="kis", final_source="data_go_kr", compared=0,
            only_final=["000001"],
        )
    with pytest.raises(TypeError):
        RawDiffLog(Path(".")).write(KR, "diff")
