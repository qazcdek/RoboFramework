"""장중 감시가 그날 낸 사건의 기록. 보내기 전에 적고, 확인을 받아야 보냄이 된다.

@doc: knowledge/semantic/design/Data.md#154-중복-막기
"""

import os
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import date
from pathlib import Path

from roboframework.market import Market
from roboframework.storage.files import day_path, read_json, require_day, write_json

_KIND = "intraday_alert"
_VERSION = 1


@dataclass(frozen=True, slots=True, kw_only=True)
class AlertRecord:
    """기록된 사건 하나. content는 부르는 쪽이 정한 JSON 값이다.

    @doc: knowledge/semantic/design/Data.md#154-중복-막기
    """

    event_id: str
    content: Mapping[str, object]
    sent: bool = False


@dataclass(frozen=True, slots=True, kw_only=True)
class _Day:
    alerts: dict[str, int]
    events: list[AlertRecord]


class IntradayAlertLog:
    """그날 알린 열쇠별 수와 사건(보냄 여부 포함)을 JSON 파일 하나에 둔다.

    @doc: knowledge/semantic/design/Data.md#154-중복-막기
    """

    def __init__(self, data_dir: str | os.PathLike[str]) -> None:
        self._data_dir = Path(data_dir)

    def read(self, market: Market, day: date) -> dict[str, int]:
        """열쇠별 알린 수. 기록이 없으면 비었다."""
        return dict(self._read(market, day).alerts)

    def record(
        self,
        market: Market,
        day: date,
        key: str,
        count: int,
        event_id: str,
        content: Mapping[str, object],
    ) -> None:
        """열쇠의 수와 아직 보내지 않은 사건을 한 번의 쓰기로 적는다."""
        _require_name(key, "key")
        _require_name(event_id, "event_id")
        if isinstance(count, bool) or not isinstance(count, int):
            raise TypeError(f"count must be int, got {type(count).__name__}")
        if count < 1:
            raise ValueError(f"count must be at least 1, got {count}")
        current = self._read(market, day)
        if any(item.event_id == event_id for item in current.events):
            raise ValueError(f"event {event_id} is already recorded")
        alerts = {**current.alerts, key: count}
        events = [*current.events, AlertRecord(event_id=event_id, content=dict(content))]
        self._write(market, day, _Day(alerts=alerts, events=events))

    def acknowledge(self, market: Market, day: date, event_ids: Iterable[str]) -> int:
        """그 사건들을 보냄으로 바꾸고, 바꾼 수를 돌려준다. 모르는 번호는 넘긴다."""
        wanted = set(event_ids)
        current = self._read(market, day)
        changed = 0
        events: list[AlertRecord] = []
        for item in current.events:
            if item.event_id in wanted and not item.sent:
                item = AlertRecord(event_id=item.event_id, content=item.content, sent=True)
                changed += 1
            events.append(item)
        if changed:
            self._write(market, day, _Day(alerts=current.alerts, events=events))
        return changed

    def events(self, market: Market, day: date) -> tuple[AlertRecord, ...]:
        """그날 적은 사건 모두(보냄 포함)를 적은 차례로."""
        return tuple(self._read(market, day).events)

    def unsent(self, market: Market, day: date) -> tuple[AlertRecord, ...]:
        """아직 보냄이 되지 않은 사건을 적은 차례로."""
        return tuple(item for item in self._read(market, day).events if not item.sent)

    def _read(self, market: Market, day: date) -> _Day:
        require_day(day, "day")
        return read_json(self._path(market, day), _VERSION, _parse, _Day(alerts={}, events=[]))

    def _write(self, market: Market, day: date, content: _Day) -> None:
        write_json(
            self._path(market, day),
            _VERSION,
            {
                "alerts": dict(sorted(content.alerts.items())),
                "events": [
                    {"id": item.event_id, "sent": item.sent, "content": dict(item.content)}
                    for item in content.events
                ],
            },
        )

    def _path(self, market: Market, day: date) -> Path:
        return day_path(self._data_dir, _KIND, market, day, ".json")


def _require_name(value: object, name: str) -> None:
    if not isinstance(value, str) or not value:
        raise ValueError(f"{name} must be a non-empty str")


def _parse(content: dict[str, object]) -> _Day:
    alerts = content["alerts"]
    if not isinstance(alerts, dict):
        raise ValueError("alerts must be an object")
    counts: dict[str, int] = {}
    for key, count in alerts.items():
        if isinstance(count, bool) or not isinstance(count, int) or count < 1:
            raise ValueError(f"count of {key} must be a positive int")
        counts[str(key)] = count
    raw_events = content.get("events", [])
    if not isinstance(raw_events, list):
        raise ValueError("events must be a list")
    events: list[AlertRecord] = []
    for item in raw_events:
        if not isinstance(item, dict):
            raise ValueError("an event must be an object")
        event_id, sent, body = item["id"], item["sent"], item["content"]
        if not isinstance(event_id, str) or not isinstance(sent, bool):
            raise ValueError("event id must be str and sent must be bool")
        if not isinstance(body, dict):
            raise ValueError("event content must be an object")
        events.append(AlertRecord(event_id=event_id, content=body, sent=sent))
    return _Day(alerts=counts, events=events)
