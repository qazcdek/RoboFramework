"""수집의 멈춤과 실패 기록, API 호출 수, 수정주가의 진행.

@doc: knowledge/semantic/design/Data.md#83-멈춤-기록
"""

import os
import re
from collections.abc import Mapping
from dataclasses import dataclass, fields
from datetime import UTC, date, datetime
from pathlib import Path

from roboframework.market import Market, require_aware, require_text
from roboframework.storage.files import market_folder, read_json, require_day, write_json

_STOP_KIND = "collection_stop"
_FAILURE_KIND = "collection_failure"
_CALL_KIND = "api_calls"
_PROGRESS_KIND = "daily_adjusted_progress"
_VERSION = 1
_FILE_NAME = re.compile(r"[a-z0-9_]+")


@dataclass(frozen=True, slots=True, kw_only=True)
class StopRecord:
    """수집 단계 하나의 멈춤.

    @doc: knowledge/semantic/design/Data.md#83-멈춤-기록
    """

    collector: str
    kind: str
    code: str | None = None
    day: date | None = None
    symbol: str | None = None
    action: str
    stopped_at: datetime
    resume_at: datetime | None = None
    resolved_at: datetime | None = None

    def __post_init__(self) -> None:
        for name in ("collector", "kind", "action"):
            require_text(getattr(self, name), name)
        for name in ("code", "symbol"):
            if getattr(self, name) is not None and not isinstance(getattr(self, name), str):
                raise TypeError(f"{name} must be str or None")
        if self.day is not None:
            require_day(self.day, "day")
        require_aware(self.stopped_at, "stopped_at")
        for name in ("resume_at", "resolved_at"):
            if getattr(self, name) is not None:
                require_aware(getattr(self, name), name)

    @property
    def is_open(self) -> bool:
        """아직 풀리지 않았으면 참."""
        return self.resolved_at is None


class StopLog:
    """수집 단계마다 마지막 멈춤 하나를 JSON 파일에 둔다.

    @doc: knowledge/semantic/design/Data.md#83-멈춤-기록
    """

    def __init__(self, data_dir: str | os.PathLike[str]) -> None:
        self._data_dir = Path(data_dir)

    def read(self, market: Market, collector: str) -> StopRecord | None:
        """수집 단계의 마지막 멈춤을 돌려준다."""
        return read_json(self._path(market, collector), _VERSION, _parse_stop, None)

    def read_all(self, market: Market) -> tuple[StopRecord, ...]:
        """모든 수집 단계의 마지막 멈춤을 돌려준다."""
        folder = market_folder(self._data_dir, _STOP_KIND, market)
        names = sorted(path.stem for path in folder.glob("[a-z]*.json"))
        records = (self.read(market, name) for name in names)
        return tuple(record for record in records if record is not None)

    def write(self, market: Market, record: StopRecord) -> None:
        """그 수집 단계의 기록을 바꾼다."""
        content = {item.name: _to_json(getattr(record, item.name)) for item in fields(record)}
        write_json(self._path(market, record.collector), _VERSION, {"stop": content})

    def _path(self, market: Market, collector: str) -> Path:
        return _named_path(self._data_dir, _STOP_KIND, market, collector)


@dataclass(frozen=True, slots=True, kw_only=True)
class FailureRecord:
    """날이나 종목 하나의 마지막 실패. reason은 종류와 코드다.

    @doc: knowledge/semantic/design/Data.md#86-실패한-것의-차례
    """

    failed_at: datetime
    reason: str

    def __post_init__(self) -> None:
        require_aware(self.failed_at, "failed_at")
        require_text(self.reason, "reason")


class FailureLog:
    """수집 단계마다 아직 성공하지 못한 날이나 종목의 마지막 실패를 JSON 파일에 둔다.

    @doc: knowledge/semantic/design/Data.md#86-실패한-것의-차례
    """

    def __init__(self, data_dir: str | os.PathLike[str]) -> None:
        self._data_dir = Path(data_dir)

    def read(self, market: Market, collector: str) -> dict[str, FailureRecord]:
        """이름별 마지막 실패를 돌려준다."""
        path = _named_path(self._data_dir, _FAILURE_KIND, market, collector)
        return read_json(path, _VERSION, _parse_failures, {})

    def put(self, market: Market, collector: str, key: str, record: FailureRecord | None) -> None:
        """이름 하나의 실패를 바꾼다. record가 None이면 지운다."""
        records = self.read(market, collector)
        if record is None:
            records.pop(key, None)
        else:
            records[require_text(key, "key")] = record
        content = {
            name: {"failed_at": _to_json(item.failed_at), "reason": item.reason}
            for name, item in sorted(records.items())
        }
        path = _named_path(self._data_dir, _FAILURE_KIND, market, collector)
        write_json(path, _VERSION, {"failures": content})

    def clear(self, market: Market, collector: str) -> None:
        """모든 실패를 지운다. 깨진 파일도 읽지 않고 빈 기록으로 바꾼다."""
        path = _named_path(self._data_dir, _FAILURE_KIND, market, collector)
        write_json(path, _VERSION, {"failures": {}})


class CallCountLog:
    """공급원마다 날짜별 API 호출 수를 JSON 파일에 둔다.

    @doc: knowledge/semantic/design/Data.md#92-원주가
    """

    def __init__(self, data_dir: str | os.PathLike[str]) -> None:
        self._data_dir = Path(data_dir)

    def read(self, market: Market, source: str, day: date) -> int:
        """그날의 호출 수를 돌려준다."""
        return self._read_all(market, source).get(require_day(day, "day").isoformat(), 0)

    def add(self, market: Market, source: str, day: date, count: int) -> None:
        """그날의 호출 수에 count를 더한다."""
        if isinstance(count, bool) or not isinstance(count, int):
            raise TypeError(f"count must be int, got {type(count).__name__}")
        if count < 1:
            raise ValueError(f"count must be at least 1, got {count}")
        counts = self._read_all(market, source)
        key = require_day(day, "day").isoformat()
        counts[key] = counts.get(key, 0) + count
        path = _named_path(self._data_dir, _CALL_KIND, market, source)
        write_json(path, _VERSION, {"counts": dict(sorted(counts.items()))})

    def _read_all(self, market: Market, source: str) -> dict[str, int]:
        path = _named_path(self._data_dir, _CALL_KIND, market, source)
        return read_json(path, _VERSION, _parse_counts, {})


@dataclass(frozen=True, slots=True, kw_only=True)
class AdjustedProgress:
    """종목 하나의 수정주가를 어디까지 받았는지.

    @doc: knowledge/semantic/design/Data.md#94-수정주가
    """

    since: date
    through: date
    shares_through: date
    is_empty: bool = False

    def __post_init__(self) -> None:
        for name in ("since", "through", "shares_through"):
            require_day(getattr(self, name), name)
        if not isinstance(self.is_empty, bool):
            raise TypeError(f"is_empty must be bool, got {type(self.is_empty).__name__}")


class AdjustedProgressLog:
    """종목 코드별 수정주가 진행을 JSON 파일 하나에 둔다.

    @doc: knowledge/semantic/design/Data.md#94-수정주가
    """

    def __init__(self, data_dir: str | os.PathLike[str]) -> None:
        self._data_dir = Path(data_dir)

    def read(self, market: Market) -> dict[str, AdjustedProgress]:
        """종목 코드별 진행을 돌려준다."""
        return read_json(self._path(market), _VERSION, _parse_progress, {})

    def update(self, market: Market, records: Mapping[str, AdjustedProgress]) -> None:
        """준 종목의 진행만 바꾼다."""
        if not records:
            return
        merged = {**self.read(market), **records}
        content = {
            symbol: {
                item.name: _to_json(getattr(merged[symbol], item.name))
                for item in fields(AdjustedProgress)
            }
            for symbol in sorted(merged)
        }
        write_json(self._path(market), _VERSION, {"records": content})

    def _path(self, market: Market) -> Path:
        return market_folder(self._data_dir, _PROGRESS_KIND, market) / "progress.json"


def _named_path(data_dir: Path, kind: str, market: Market, name: str) -> Path:
    # 이름이 파일 이름이 되므로 다른 폴더를 가리킬 수 없게 한다.
    if _FILE_NAME.fullmatch(require_text(name, "name")) is None:
        raise ValueError(f"name must be lowercase letters, digits and underscores, got {name!r}")
    return market_folder(data_dir, kind, market) / f"{name}.json"


def _to_json(value: object) -> object:
    if isinstance(value, datetime):
        return value.astimezone(UTC).isoformat()
    if isinstance(value, date):
        return value.isoformat()
    return value


def _parse_stop(content: dict[str, object]) -> StopRecord:
    values = dict(content["stop"])
    for name in ("stopped_at", "resume_at", "resolved_at"):
        if values[name] is not None:
            values[name] = datetime.fromisoformat(values[name])
    if values["day"] is not None:
        values["day"] = date.fromisoformat(values["day"])
    return StopRecord(**values)


def _parse_failures(content: dict[str, object]) -> dict[str, FailureRecord]:
    return {
        key: FailureRecord(
            failed_at=datetime.fromisoformat(item["failed_at"]), reason=item["reason"]
        )
        for key, item in content["failures"].items()
    }


def _parse_counts(content: dict[str, object]) -> dict[str, int]:
    counts = dict(content["counts"])
    for day, count in counts.items():
        date.fromisoformat(day)
        if isinstance(count, bool) or not isinstance(count, int) or count < 0:
            raise ValueError(f"invalid count {count!r} on {day}")
    return counts


def _parse_progress(content: dict[str, object]) -> dict[str, AdjustedProgress]:
    records = {}
    for symbol, item in content["records"].items():
        values = dict(item)
        for name in ("since", "through", "shares_through"):
            values[name] = date.fromisoformat(values[name])
        records[symbol] = AdjustedProgress(**values)
    return records
