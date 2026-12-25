"""장중 감시가 낸 사건의 기록 테스트.

@doc: knowledge/semantic/design/Data.md#154-중복-막기
"""

from datetime import date
from pathlib import Path

import pytest

from roboframework.market import Market
from roboframework.storage import AlertRecord, IntradayAlertLog, StorageError

KR = Market.KR
DAY = date(2026, 12, 24)


def test_record_acknowledge_and_unsent(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#154-중복-막기"""
    log = IntradayAlertLog(tmp_path)
    assert log.read(KR, DAY) == {} and log.unsent(KR, DAY) == ()
    log.record(KR, DAY, "stock_day_drop|000001", 1, "a", {"kind": "x"})
    log.record(KR, DAY, "stock_day_drop|000001", 2, "b", {"kind": "y"})
    log.record(KR, DAY, "feed_stale|feed", 1, "c", {"kind": "z"})
    assert log.read(KR, DAY) == {"feed_stale|feed": 1, "stock_day_drop|000001": 2}
    assert [item.event_id for item in log.unsent(KR, DAY)] == ["a", "b", "c"]
    assert log.acknowledge(KR, DAY, ["a", "c", "unknown"]) == 2
    assert log.acknowledge(KR, DAY, ["a"]) == 0
    assert log.unsent(KR, DAY) == (AlertRecord(event_id="b", content={"kind": "y"}),)
    # 보낸 것까지 모두 적은 차례로.
    assert [(item.event_id, item.sent) for item in log.events(KR, DAY)] == [
        ("a", True),
        ("b", False),
        ("c", True),
    ]
    assert log.read(KR, date(2026, 12, 23)) == {}
    assert (tmp_path / "marketdata/intraday_alert/KR/2026/2026-12-24.json").exists()


def test_bad_values(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#154-중복-막기"""
    log = IntradayAlertLog(tmp_path)
    with pytest.raises(ValueError):
        log.record(KR, DAY, "x", 0, "a", {})
    with pytest.raises(TypeError):
        log.record(KR, DAY, "x", True, "a", {})  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        log.record(KR, DAY, "", 1, "a", {})
    log.record(KR, DAY, "x", 1, "a", {})
    with pytest.raises(ValueError):
        log.record(KR, DAY, "x", 2, "a", {})  # 같은 번호를 두 번 적지 않는다.
    path = tmp_path / "marketdata/intraday_alert/KR/2026/2026-12-24.json"
    path.write_text('{"version": 1, "alerts": {"x": -1}}', encoding="utf-8")
    with pytest.raises(StorageError):
        log.read(KR, DAY)
    path.write_text('{"version": 1, "alerts": {}, "events": [{"id": 1}]}', encoding="utf-8")
    with pytest.raises(StorageError):
        log.unsent(KR, DAY)
