"""날짜·종목별 수집 기록.

@doc: knowledge/semantic/design/Data.md#44-수집-기록
"""

import enum
import json
import os
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path

from roboframework.market import Market, require_aware
from roboframework.storage.files import StorageError, day_path, write_atomically

_KIND = "minute_log"
_VERSION = 1


class CollectionStatus(enum.StrEnum):
    """종목 하나의 하루치 수집 결과.

    @doc: knowledge/semantic/design/Data.md#44-수집-기록
    """

    RECEIVED = "received"
    EMPTY = "empty"
    FAILED = "failed"

    @property
    def is_done(self) -> bool:
        """다시 받지 않아도 되면 참."""
        return self is not CollectionStatus.FAILED


@dataclass(frozen=True, slots=True, kw_only=True)
class CollectionRecord:
    """종목 하나의 하루치 수집 기록.

    @doc: knowledge/semantic/design/Data.md#44-수집-기록
    """

    status: CollectionStatus
    collected_at: datetime
    bar_count: int = 0
    error: str | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.status, CollectionStatus):
            raise TypeError(f"status must be CollectionStatus, got {type(self.status).__name__}")
        require_aware(self.collected_at, "collected_at")
        if not isinstance(self.bar_count, int) or isinstance(self.bar_count, bool):
            raise TypeError(f"bar_count must be int, got {type(self.bar_count).__name__}")
        if self.error is not None and not isinstance(self.error, str):
            raise TypeError(f"error must be str, got {type(self.error).__name__}")
        is_received = self.status is CollectionStatus.RECEIVED
        if self.bar_count < 0 or (self.bar_count > 0) is not is_received:
            raise ValueError(f"{self.status} must not have bar_count {self.bar_count}")
        if (self.error is not None) is not (self.status is CollectionStatus.FAILED):
            raise ValueError("error must be given exactly when the status is failed")


class CollectionLog:
    """날짜마다 JSON 파일 하나에 종목별 수집 기록을 둔다.

    @doc: knowledge/semantic/design/Data.md#44-수집-기록
    """

    def __init__(self, data_dir: str | os.PathLike[str]) -> None:
        self._data_dir = Path(data_dir)

    def read(self, market: Market, day: date) -> dict[str, CollectionRecord]:
        """그날의 기록을 종목 코드별로 돌려준다."""
        path = self._path(market, day)
        try:
            content = json.loads(path.read_text(encoding="utf-8"))
            if content["version"] != _VERSION:
                raise ValueError(f"unknown version {content['version']}")
            return {symbol: _from_json(item) for symbol, item in content["records"].items()}
        except FileNotFoundError:
            return {}
        except (OSError, ValueError, KeyError, TypeError, AttributeError) as error:
            raise StorageError(f"cannot read {path}: {error!r}") from error

    def update(self, market: Market, day: date, records: Mapping[str, CollectionRecord]) -> None:
        """준 종목의 기록만 바꾼다."""
        merged = {**self.read(market, day), **records}
        content = {
            "version": _VERSION,
            "records": {symbol: _to_json(merged[symbol]) for symbol in sorted(merged)},
        }
        text = json.dumps(content, ensure_ascii=False, indent=1)
        write_atomically(
            self._path(market, day),
            lambda temporary: temporary.write_text(text, encoding="utf-8"),
        )

    def _path(self, market: Market, day: date) -> Path:
        return day_path(self._data_dir, _KIND, market, day, ".json")


def _to_json(record: CollectionRecord) -> dict[str, object]:
    return {
        "status": record.status.value,
        "bar_count": record.bar_count,
        "collected_at": record.collected_at.astimezone(UTC).isoformat(),
        "error": record.error,
    }


def _from_json(item: Mapping[str, object]) -> CollectionRecord:
    return CollectionRecord(
        status=CollectionStatus(item["status"]),
        bar_count=item["bar_count"],
        collected_at=datetime.fromisoformat(item["collected_at"]),
        error=item["error"],
    )
