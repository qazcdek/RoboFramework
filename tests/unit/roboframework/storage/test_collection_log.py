"""수집 기록 테스트.

@doc: knowledge/semantic/design/Data.md#44-수집-기록
"""

import json
from datetime import date, datetime
from pathlib import Path

import pytest

from roboframework.market import Market
from roboframework.storage import CollectionLog, CollectionRecord, CollectionStatus, StorageError

DAY = date(2026, 12, 15)
AT = datetime(2026, 12, 15, 18, 10, tzinfo=Market.KR.timezone)
RECEIVED = CollectionRecord(status=CollectionStatus.RECEIVED, collected_at=AT, bar_count=381)
EMPTY = CollectionRecord(status=CollectionStatus.EMPTY, collected_at=AT)
FAILED = CollectionRecord(status=CollectionStatus.FAILED, collected_at=AT, error="끊김")


def file_of(root: Path) -> Path:
    """@doc: knowledge/semantic/design/Data.md#44-수집-기록"""
    return root / "marketdata" / "minute_log" / "KR" / "2026" / "2026-12-15.json"


def test_update_merges_records(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#44-수집-기록"""
    log = CollectionLog(tmp_path)
    assert log.read(Market.KR, DAY) == {}
    log.update(Market.KR, DAY, {"005930": RECEIVED, "000660": FAILED})
    log.update(Market.KR, DAY, {"000660": EMPTY})
    assert log.read(Market.KR, DAY) == {"005930": RECEIVED, "000660": EMPTY}


def test_file_format(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#44-수집-기록"""
    CollectionLog(tmp_path).update(Market.KR, DAY, {"000660": FAILED})
    assert json.loads(file_of(tmp_path).read_text(encoding="utf-8")) == {
        "version": 1,
        "records": {
            "000660": {
                "status": "failed",
                "bar_count": 0,
                "collected_at": "2026-12-15T09:10:00+00:00",
                "error": "끊김",
            }
        },
    }


def test_only_failed_is_not_done() -> None:
    """@doc: knowledge/semantic/design/Data.md#44-수집-기록"""
    assert [status for status in CollectionStatus if not status.is_done] == [
        CollectionStatus.FAILED
    ]


@pytest.mark.parametrize(
    "fields",
    [
        {"status": CollectionStatus.RECEIVED},
        {"status": CollectionStatus.EMPTY, "bar_count": 1},
        {"status": CollectionStatus.FAILED},
        {"status": CollectionStatus.EMPTY, "error": "x"},
    ],
)
def test_record_rejects_contradictions(fields: dict[str, object]) -> None:
    """@doc: knowledge/semantic/design/Data.md#44-수집-기록"""
    with pytest.raises(ValueError):
        CollectionRecord(collected_at=AT, **fields)


@pytest.mark.parametrize(
    "text",
    [
        "{",
        "[]",
        '{"version": 2, "records": {}}',
        '{"version": 1, "records": {"005930": {"status": "received"}}}',
    ],
)
def test_unreadable_log_is_an_error(tmp_path: Path, text: str) -> None:
    """@doc: knowledge/semantic/design/Data.md#44-수집-기록"""
    path = file_of(tmp_path)
    path.parent.mkdir(parents=True)
    path.write_text(text)
    with pytest.raises(StorageError, match="2026-12-15.json"):
        CollectionLog(tmp_path).read(Market.KR, DAY)
