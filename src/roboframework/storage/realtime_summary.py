"""실시간 수집의 하루를 읽기만 하며 요약하고, 다음 판의 배포를 막는 것을 가린다.

@doc: knowledge/semantic/design/Data.md#139-하루-기록-읽기
"""

import argparse
import json
import os
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path
from typing import Any

import pyarrow as pa
import pyarrow.compute as pc

from roboframework.market import Market, require_aware
from roboframework.storage.files import StorageError, day_path, require_day
from roboframework.storage.realtime import (
    _KEY_COLUMN,
    _KIND,
    _SCHEMAS,
    KINDS,
    RealtimeDayLog,
    RealtimeDayRecord,
    RealtimeGap,
    _parts,
)
from roboframework.storage.tables import read_table

# 알고 있고 배포를 막지 않는 오류의 종류. 그 밖의 종류는 모르는 것까지 한 건이라도 있으면 막는다.
# UNKNOWN과 AUTH만은 기록과 시세의 줄로 까닭과 회복이 증명되면 넘긴다(_explain).
# @doc: knowledge/semantic/design/Data.md#139-하루-기록-읽기
TOLERATED_ERRORS = ("TRANSIENT", "RATE_LIMIT", "INSTRUMENT")
# 배포를 막는 오류 가운데 이름을 아는 것. 이름을 모르는 종류는 이 뒤에 이름 차례로 온다.
# @doc: knowledge/semantic/design/Data.md#139-하루-기록-읽기
BLOCKING_ERRORS = (
    "MALFORMED",
    "UNKNOWN",
    "AUTH",
    "STORAGE",
    "DAILY_LIMIT",
    "NOT_READY",
    "invalid",
    "other_day",
    "watch",
)
# 배포를 막는 것의 이름. 요약의 blocking은 이 차례다.
# @doc: knowledge/semantic/design/Data.md#139-하루-기록-읽기
BLOCKING = (
    "no_record",
    "unreadable",
    "not_finished",
    *BLOCKING_ERRORS,
    "no_stocks",
    "no_rows",
    "stopped",
    "rows_lost",
)

_UNKNOWN_SESSION = "?"
_REJECTED = "REJECTED "
_RESTART = "restart"
_UNKNOWN = "UNKNOWN"
_AUTH = "AUTH"
# 기록은 장 마감 10분 뒤(end_at)에 닫힌다. 조각을 합치는 동안 늦어진 분은 _END_STEP으로 내려 버린다.
_END_STEP = timedelta(minutes=10)
# 끝까지 받은 것으로 보려면 줄이 있어야 하는 때(닫은 때부터 거꾸로). 체결은 종가 단일가의 체결(마감 시각)이
# 있어야 한다. 동시호가 동안 체결이 없으므로 이것이 마감 바로 앞의 끊김을 드러낸다. 30초는 시계의 어긋남이다.
_TAIL = timedelta(minutes=15)
_TRADE_TAIL = timedelta(minutes=10, seconds=30)
_READ_ATTEMPTS = 3
_QUIET_FROM = time(9, 0)
_QUIET_TO = time(15, 20)
_EXIT_OK = 0
_EXIT_BLOCKED = 1
_MICRO = 1_000_000
_CHANNEL_ORDER = ("trade", "order_book", "index")


@dataclass(frozen=True, slots=True, kw_only=True)
class ChannelSummary:
    """종목(지수) 하나의 수신 통계와 마감 체결의 마지막 수신 시각.

    @doc: knowledge/semantic/design/Data.md#139-하루-기록-읽기
    """

    rows: int = 0
    first_received: datetime | None = None
    last_received: datetime | None = None
    quiet_seconds: float | None = None
    quiet_from: datetime | None = None
    last_closing_trade_received: datetime | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class KeySummary:
    """종목(지수) 하나. channels의 키는 종류 이름이다.

    @doc: knowledge/semantic/design/Data.md#139-하루-기록-읽기
    """

    session: str
    key: str
    reason: str
    channels: dict[str, ChannelSummary]


@dataclass(frozen=True, slots=True, kw_only=True)
class SessionSummary:
    """세션 하나의 등록 수, 줄 수, 처음과 마지막 받은 시각, 빈 구간.

    @doc: knowledge/semantic/design/Data.md#139-하루-기록-읽기
    """

    session: str
    selected: int
    rows: dict[str, int]
    first_received: datetime | None
    last_received: datetime | None
    gaps: int
    gap_seconds: float


@dataclass(frozen=True, slots=True, kw_only=True)
class RealtimeDaySummary:
    """하루 실시간 수집의 요약과 배포를 막는 것.

    @doc: knowledge/semantic/design/Data.md#139-하루-기록-읽기
    """

    day: date
    market: Market
    record: RealtimeDayRecord | None
    saved_age_seconds: float | None
    stored_rows: dict[str, int]
    sessions: tuple[SessionSummary, ...]
    keys: tuple[KeySummary, ...]
    gaps: tuple[tuple[RealtimeGap, float], ...]
    rejections: tuple[tuple[str, str, str, datetime], ...]
    silent: tuple[tuple[str, str, str], ...]
    blocking: tuple[str, ...]
    notes: tuple[str, ...]
    problems: tuple[str, ...] = field(default=())

    @property
    def deploy_ok(self) -> bool:
        """막는 것이 없는가."""
        return not self.blocking

    def to_json(self) -> dict[str, object]:
        """JSON으로 쓸 수 있는 꼴. 시각은 시장 시간대의 ISO 글이다."""
        zone = self.market.timezone

        def moment(value: datetime | None) -> str | None:
            return None if value is None else value.astimezone(zone).isoformat()

        record = None
        if self.record is not None:
            record = {
                "started_at": moment(self.record.started_at),
                "finished_at": moment(self.record.finished_at),
                "saved_at": moment(self.record.saved_at),
                "closed": self.record.finished_at is not None,
                "saved_age_seconds": self.saved_age_seconds,
                "rows": dict(sorted(self.record.rows.items())),
                "errors": dict(sorted(self.record.errors.items())),
            }
        return {
            "day": self.day.isoformat(),
            "market": self.market.value,
            "record": record,
            "stored_rows": dict(self.stored_rows),
            "sessions": [
                {
                    "session": item.session,
                    "selected": item.selected,
                    "rows": dict(item.rows),
                    "first_received": moment(item.first_received),
                    "last_received": moment(item.last_received),
                    "gaps": item.gaps,
                    "gap_seconds": item.gap_seconds,
                }
                for item in self.sessions
            ],
            "keys": [
                {
                    "session": item.session,
                    "key": item.key,
                    "reason": item.reason,
                    **{
                        kind: {
                            "rows": channel.rows,
                            "first_received": moment(channel.first_received),
                            "last_received": moment(channel.last_received),
                            "quiet_seconds": channel.quiet_seconds,
                            "quiet_from": moment(channel.quiet_from),
                        }
                        for kind, channel in item.channels.items()
                    },
                }
                for item in self.keys
            ],
            "gaps": [
                {
                    "session": gap.session,
                    "start": moment(gap.start),
                    "end": moment(gap.end),
                    "seconds": seconds,
                    "reason": gap.reason,
                }
                for gap, seconds in self.gaps
            ],
            "rejections": [
                {"session": session, "channel": channel, "key": key, "at": moment(at)}
                for session, channel, key, at in self.rejections
            ],
            "silent": [
                {"session": session, "channel": channel, "key": key}
                for session, channel, key in self.silent
            ],
            "blocking": list(self.blocking),
            "deploy_ok": self.deploy_ok,
            "notes": list(self.notes),
            "problems": list(self.problems),
        }


def summarize_realtime_day(
    data_dir: str | os.PathLike[str],
    market: Market,
    day: date,
    *,
    now: datetime | None = None,
    quiet_from: time = _QUIET_FROM,
    quiet_to: time = _QUIET_TO,
) -> RealtimeDaySummary:
    """그날 기록과 시세 파일을 읽어 요약한다. 아무것도 쓰지 않는다.

    @doc: knowledge/semantic/design/Data.md#139-하루-기록-읽기
    """
    require_day(day, "day")
    if quiet_from >= quiet_to:
        raise ValueError(f"quiet_from {quiet_from} must be before quiet_to {quiet_to}")
    now = require_aware(now if now is not None else datetime.now(UTC), "now")
    problems: list[str] = []
    # 수집기는 조각을 쓴 뒤에 기록을 쓴다. 기록을 먼저 읽어야 파일의 줄이 기록보다 적게 보이지 않는다.
    record: RealtimeDayRecord | None = None
    record_missing = False
    try:
        record = RealtimeDayLog(data_dir).read(market, day)
        record_missing = record is None
    except StorageError as error:
        problems.append(str(error))
    if record is not None and record.day != day:
        # 다른 날의 기록으로는 이날을 판단하지 않는다.
        problems.append(f"the record of {day} says it is for {record.day}")
        record = None
    folder = day_path(data_dir, _KIND, market, day, "")
    zone = market.timezone
    window = _quiet_window(record, day, zone, quiet_from, quiet_to)
    end = None if record is None else (record.finished_at or record.saved_at)
    trade_cutoff = None if end is None else _expected_until(end, "trade", market)
    sessions_of = {} if record is None else {(s.channel, s.key): s for s in record.selections}
    stored_rows: dict[str, int] = {}
    found: dict[tuple[str, str], ChannelSummary] = {}
    for kind in KINDS:
        try:
            keys, received, exchange = _load(folder, kind)
        except StorageError as error:
            problems.append(str(error))
            continue
        stored_rows[kind] = len(received)
        for key, summary in _per_key(keys, received, window, exchange, trade_cutoff).items():
            found[(kind, key)] = summary
    empty = _empty_channel(window)
    entries = sorted({*sessions_of, *found}, key=lambda entry: (entry[1], entry[0]))
    by_key: dict[tuple[str, str], KeySummary] = {}
    for kind, key in entries:
        selection = sessions_of.get((kind, key))
        session = selection.session if selection is not None else _UNKNOWN_SESSION
        item = by_key.setdefault(
            (session, key),
            KeySummary(
                session=session,
                key=key,
                reason=selection.reason if selection is not None else "",
                channels={},
            ),
        )
        item.channels[kind] = found.get((kind, key), empty)
    key_items = tuple(
        KeySummary(
            session=item.session,
            key=item.key,
            reason=item.reason,
            channels={
                kind: item.channels[kind] for kind in _CHANNEL_ORDER if kind in item.channels
            },
        )
        for _, item in sorted(by_key.items())
    )
    gaps = _gaps(record)
    silent = tuple(
        (selection.session, kind, key)
        for (kind, key), selection in sorted(
            sessions_of.items(), key=lambda entry: (entry[1].session, entry[0][1], entry[0][0])
        )
        if kind in stored_rows and found.get((kind, key), empty).rows == 0
    )
    rejections = tuple(
        (gap.session, *_rejected(gap.reason), gap.start)
        for gap, _ in gaps
        if gap.reason.startswith(_REJECTED)
    )
    saved_age = None
    if record is not None and record.finished_at is None and record.saved_at is not None:
        saved_age = (now - record.saved_at).total_seconds()
    last_rows = _last_rows(record, key_items)
    last_close_rows = _last_rows(record, key_items, closing_trades=True)
    explained, explanations = _explain(record, last_close_rows, market)
    empty_channels = tuple(
        (session, kind)
        for (session, kind), last in last_rows.items()
        if kind in stored_rows and last is None
    )
    stopped: list[str] = []
    if record is not None and record.finished_at is not None:
        for (session, kind), last in last_rows.items():
            if last is None:
                continue
            cutoff = _expected_until(record.finished_at, kind, market)
            last_close = last_close_rows[(session, kind)]
            if last_close is None or last_close < cutoff:
                note = f"stopped: {session} {kind} last {last.astimezone(zone):%H:%M:%S}"
                if kind == "trade" and last >= cutoff:
                    note += " (no closing trade received)"
                stopped.append(note)
    blocking = _blocking(
        record, record_missing, problems, stored_rows, explained, bool(empty_channels), len(stopped)
    )
    return RealtimeDaySummary(
        day=day,
        market=market,
        record=record,
        saved_age_seconds=saved_age,
        stored_rows=stored_rows,
        sessions=_sessions(record, key_items, gaps),
        keys=key_items,
        gaps=gaps,
        rejections=rejections,
        silent=silent,
        blocking=blocking,
        notes=(
            *explanations,
            *stopped,
            *_notes(record, stored_rows, key_items, gaps, rejections, silent, empty_channels),
        ),
        problems=tuple(problems),
    )


def render_summary(summary: RealtimeDaySummary) -> str:
    """요약을 사람이 읽는 표로 바꾼다. 마지막 줄이 판단이다.

    @doc: knowledge/semantic/design/Data.md#139-하루-기록-읽기
    """
    zone = summary.market.timezone

    def clock(value: datetime | None) -> str:
        return "-" if value is None else value.astimezone(zone).strftime("%H:%M:%S")

    def quiet(channel: ChannelSummary) -> str:
        if channel.quiet_seconds is None:
            return "-"
        return f"{channel.quiet_seconds:.0f}s@{clock(channel.quiet_from)}"

    lines = [f"realtime {summary.day.isoformat()} {summary.market.value}"]
    record = summary.record
    if record is None:
        lines.append("record: none")
    else:
        state = f"closed {clock(record.finished_at)}" if record.finished_at else "NOT CLOSED"
        age = ""
        if summary.saved_age_seconds is not None:
            age = f", {summary.saved_age_seconds:.0f}s ago"
        lines.append(
            f"record: {state} (started {clock(record.started_at)}, saved {clock(record.saved_at)}{age})"
        )
        errors = ", ".join(f"{kind} {count}" for kind, count in sorted(record.errors.items()))
        lines.append(f"errors: {errors or 'none'}")
    logged = {} if record is None else record.rows
    lines.append(
        "rows: "
        + ", ".join(
            f"{kind} {summary.stored_rows.get(kind, 0):,} (logged {logged.get(kind, 0):,})"
            for kind in KINDS
        )
    )
    lines.append("")
    lines.append("sessions")
    lines.extend(
        _table(
            (
                "session",
                "selected",
                "trade",
                "order_book",
                "index",
                "first",
                "last",
                "gaps",
                "gap_s",
            ),
            [
                (
                    item.session,
                    str(item.selected),
                    *(f"{item.rows.get(kind, 0):,}" for kind in _CHANNEL_ORDER),
                    clock(item.first_received),
                    clock(item.last_received),
                    str(item.gaps),
                    f"{item.gap_seconds:.0f}",
                )
                for item in summary.sessions
            ],
        )
    )
    lines.append("")
    lines.append("keys (quiet = longest silence inside the quiet window, seconds@start)")
    rows = []
    for item in summary.keys:
        for kind, channel in item.channels.items():
            rows.append(
                (
                    item.session,
                    item.key,
                    item.reason or "-",
                    kind,
                    f"{channel.rows:,}",
                    clock(channel.first_received),
                    clock(channel.last_received),
                    quiet(channel),
                )
            )
    lines.extend(
        _table(("session", "key", "reason", "channel", "rows", "first", "last", "quiet"), rows)
    )
    lines.append("")
    lines.append("gaps")
    lines.extend(
        _table(
            ("session", "start", "end", "seconds", "reason"),
            [
                (gap.session, clock(gap.start), clock(gap.end), f"{seconds:.0f}", gap.reason)
                for gap, seconds in summary.gaps
            ],
        )
    )
    lines.append("")
    lines.append("rejections")
    lines.extend(
        _table(
            ("session", "channel", "key", "at"),
            [
                (session, channel, key, clock(at))
                for session, channel, key, at in summary.rejections
            ],
        )
    )
    lines.append("")
    for note in summary.notes:
        lines.append(f"note: {note}")
    for problem in summary.problems:
        lines.append(f"problem: {problem}")
    if summary.deploy_ok:
        lines.append("deploy: OK")
    else:
        lines.append(f"deploy: BLOCKED {', '.join(summary.blocking)}")
    return "\n".join(lines)


def main(argv: Sequence[str] | None = None, *, clock: Callable[[], datetime] | None = None) -> int:
    """명령을 실행하고 종료 코드를 돌려준다. clock은 시험에서 바꾼다.

    @doc: knowledge/semantic/design/Data.md#139-하루-기록-읽기
    """
    parser = argparse.ArgumentParser(
        prog="python -m roboframework.storage.realtime_summary",
        description="Read one day of realtime collection and say whether anything blocks a deploy.",
    )
    parser.add_argument("--data-dir", type=Path, required=True)
    parser.add_argument("--day", type=date.fromisoformat, default=None)
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--quiet-from", type=_clock_time, default=_QUIET_FROM)
    parser.add_argument("--quiet-to", type=_clock_time, default=_QUIET_TO)
    args = parser.parse_args(argv)
    if args.quiet_from >= args.quiet_to:
        parser.error("--quiet-from must be before --quiet-to")
    market = Market.KR
    now = (clock if clock is not None else lambda: datetime.now(UTC))()
    day = args.day if args.day is not None else now.astimezone(market.timezone).date()
    summary = summarize_realtime_day(
        args.data_dir, market, day, now=now, quiet_from=args.quiet_from, quiet_to=args.quiet_to
    )
    if args.json:
        print(json.dumps(summary.to_json(), ensure_ascii=False))
    else:
        print(render_summary(summary))
    return _EXIT_OK if summary.deploy_ok else _EXIT_BLOCKED


def _clock_time(text: str) -> time:
    return datetime.strptime(text, "%H:%M").time()


def _load(folder: Path, kind: str) -> tuple[list[str], Any, Any | None]:
    """키와 받은 시각을, 체결이면 거래소 시각도 마이크로초 배열로 돌려준다.

    조각의 목록을 먼저 얻고 하루 파일을 읽는다. merge_day는 하루 파일을 바꿔 넣은 뒤에 조각을
    지우므로, 목록의 조각이 읽을 때 없으면 그 사이 합쳐진 것이라 처음부터 다시 읽는다.
    """
    import numpy as np

    schema = _SCHEMAS[kind]
    columns = [_KEY_COLUMN[kind], "received_at", "part"]
    if kind == "trade":
        columns.append("at")
    target = folder / f"{kind}.parquet"
    for attempt in range(_READ_ATTEMPTS):
        parts = _parts(folder, kind)
        tables: list[pa.Table] = []
        merged: set[int] = set()
        try:
            if target.exists():
                table = read_table(target, schema, columns=columns)
                merged = set(pc.unique(table["part"]).to_pylist())
                tables.append(table)
            for number, path in parts:
                if number not in merged:
                    tables.append(read_table(path, schema, columns=columns))
        except StorageError:
            vanished = any(not path.exists() for _, path in parts)
            if vanished and attempt + 1 < _READ_ATTEMPTS:
                continue
            raise
        if not tables:
            return [], np.empty(0, dtype=np.int64), None
        table = pa.concat_tables(tables)
        keys = table[_KEY_COLUMN[kind]].to_pylist()
        received = table["received_at"].cast(pa.int64()).to_numpy()
        exchange = table["at"].cast(pa.int64()).to_numpy() if kind == "trade" else None
        return keys, received, exchange
    raise AssertionError("unreachable")


def _quiet_window(
    record: RealtimeDayRecord | None, day: date, zone: object, quiet_from: time, quiet_to: time
) -> tuple[datetime, datetime, bool]:
    """조용한 구간을 재는 창의 처음, 끝, 가장자리도 재는지(기록이 있을 때만)."""
    start = datetime.combine(day, quiet_from, zone)
    end = datetime.combine(day, quiet_to, zone)
    if record is None:
        return start, end, False
    if record.started_at is not None:
        start = max(start, record.started_at)
    last = record.finished_at if record.finished_at is not None else record.saved_at
    if last is not None:
        end = min(end, last)
    return start, end, True


def _empty_channel(window: tuple[datetime, datetime, bool]) -> ChannelSummary:
    start, end, edges = window
    if edges and end > start:
        return ChannelSummary(quiet_seconds=(end - start).total_seconds(), quiet_from=start)
    return ChannelSummary()


def _per_key(
    keys: list[str],
    received: Any,
    window: tuple[datetime, datetime, bool],
    exchange: Any | None,
    trade_cutoff: datetime | None,
) -> dict[str, ChannelSummary]:
    import numpy as np

    if not keys:
        return {}
    start, end, edges = window
    low, high = _micros(start), _micros(end)
    cutoff = None if trade_cutoff is None else _micros(trade_cutoff)
    names, codes = np.unique(np.array(keys, dtype=object), return_inverse=True)
    order = np.lexsort((received, codes))
    sorted_codes = codes[order]
    sorted_times = received[order]
    closing_trades = exchange[order] >= cutoff if exchange is not None and cutoff is not None else None
    bounds = np.searchsorted(sorted_codes, np.arange(len(names) + 1))
    result: dict[str, ChannelSummary] = {}
    for index, name in enumerate(names):
        group = slice(bounds[index], bounds[index + 1])
        times = sorted_times[group]
        inside = times[(times >= low) & (times <= high)]
        points = inside
        if edges and high > low:
            points = np.concatenate(([low], inside, [high]))
        quiet_seconds = quiet_from = None
        if len(points) >= 2:
            steps = np.diff(points)
            longest = int(np.argmax(steps))
            quiet_seconds = float(steps[longest]) / _MICRO
            quiet_from = _moment(int(points[longest]))
        last_closing_trade_received = None
        if closing_trades is not None:
            closing_receipts = times[closing_trades[group]]
            if len(closing_receipts):
                last_closing_trade_received = _moment(int(closing_receipts[-1]))
        result[str(name)] = ChannelSummary(
            rows=len(times),
            first_received=_moment(int(times[0])),
            last_received=_moment(int(times[-1])),
            quiet_seconds=quiet_seconds,
            quiet_from=quiet_from,
            last_closing_trade_received=last_closing_trade_received,
        )
    return result


def _micros(value: datetime) -> int:
    delta = value - datetime(1970, 1, 1, tzinfo=UTC)
    return (delta.days * 86_400 + delta.seconds) * _MICRO + delta.microseconds


def _moment(micros: int) -> datetime:
    return datetime(1970, 1, 1, tzinfo=UTC) + timedelta(microseconds=micros)


def _gaps(record: RealtimeDayRecord | None) -> tuple[tuple[RealtimeGap, float], ...]:
    if record is None:
        return ()
    last = record.finished_at if record.finished_at is not None else record.saved_at
    found = []
    for gap in record.gaps:
        end = gap.end if gap.end is not None else last
        seconds = 0.0 if end is None else max((end - gap.start).total_seconds(), 0.0)
        found.append((gap, seconds))
    return tuple(found)


def _rejected(reason: str) -> tuple[str, str]:
    """`REJECTED <채널> <키>[, closed]`에서 채널과 키를 뽑는다."""
    words = reason[len(_REJECTED) :].split(",")[0].split(" ", 1)
    return words[0], words[1] if len(words) > 1 else ""


def _sessions(
    record: RealtimeDayRecord | None,
    keys: tuple[KeySummary, ...],
    gaps: tuple[tuple[RealtimeGap, float], ...],
) -> tuple[SessionSummary, ...]:
    names = {item.session for item in keys} | {gap.session for gap, _ in gaps}
    selections = () if record is None else record.selections
    names |= {selection.session for selection in selections}
    found = []
    for name in sorted(names):
        channels = [
            (kind, channel)
            for item in keys
            if item.session == name
            for kind, channel in item.channels.items()
        ]
        firsts = [c.first_received for _, c in channels if c.first_received is not None]
        lasts = [c.last_received for _, c in channels if c.last_received is not None]
        rows = {kind: 0 for kind in _CHANNEL_ORDER}
        for kind, channel in channels:
            rows[kind] += channel.rows
        own = [seconds for gap, seconds in gaps if gap.session == name]
        found.append(
            SessionSummary(
                session=name,
                selected=sum(1 for selection in selections if selection.session == name),
                rows=rows,
                first_received=min(firsts, default=None),
                last_received=max(lasts, default=None),
                gaps=len(own),
                gap_seconds=sum(own),
            )
        )
    return tuple(found)


def _last_rows(
    record: RealtimeDayRecord | None, keys: tuple[KeySummary, ...], *, closing_trades: bool = False
) -> dict[tuple[str, str], datetime | None]:
    """등록한 (세션, 종류)별 마지막 수신 시각. 판정용 체결은 마감 시세만 센다."""
    if record is None:
        return {}
    found: dict[tuple[str, str], datetime | None] = {
        entry: None for entry in sorted({(s.session, s.channel) for s in record.selections})
    }
    for item in keys:
        for kind, channel in item.channels.items():
            entry = (item.session, kind)
            received = channel.last_closing_trade_received if closing_trades and kind == "trade" else channel.last_received
            if entry not in found or received is None:
                continue
            last = found[entry]
            found[entry] = received if last is None else max(last, received)
    return found


def _expected_until(closed: datetime, kind: str, market: Market) -> datetime:
    """closed에 닫힌 기록에서 그 종류의 줄이 적어도 이때까지는 있어야 끝까지 받은 것이다."""
    local = closed.astimezone(market.timezone)
    end = local.replace(minute=0, second=0, microsecond=0)
    end += (local - end) // _END_STEP * _END_STEP
    return end - (_TRADE_TAIL if kind == "trade" else _TAIL)


def _explain(
    record: RealtimeDayRecord | None,
    last_rows: dict[tuple[str, str], datetime | None],
    market: Market,
) -> tuple[dict[str, int], tuple[str, ...]]:
    """막는 오류 가운데 까닭과 회복이 증명된 수와, 그것을 적을 글."""
    closed = None
    if record is not None:
        closed = record.finished_at if record.finished_at is not None else record.saved_at
    if record is None or closed is None:
        return {}, ()

    def continued(entry: tuple[str, str], after: datetime | None = None) -> bool:
        last = last_rows.get(entry)
        return (
            last is not None
            and last >= _expected_until(closed, entry[1], market)
            and (after is None or last > after)
        )

    explained: dict[str, int] = {}
    notes: list[str] = []
    unknown = record.errors.get(_UNKNOWN, 0)
    proven = unproven = 0
    for gap in record.gaps:
        if gap.reason.startswith(_REJECTED):
            # 접속 키가 거절되면 옛 연결은 그 세션의 등록을 모두 거부로 적는다. 거부 뒤에 같은 종류의
            # 다른 등록이 계속 받았어야 그 등록 하나만의 거부다.
            if continued((gap.session, _rejected(gap.reason)[0]), gap.start):
                proven += 1
            else:
                unproven += 1
    count = max(0, min(proven, unknown - unproven))
    if count:
        explained[_UNKNOWN] = count
        notes.append(f"{_UNKNOWN} {count} explained by rejected registrations")
    auth = record.errors.get(_AUTH, 0)
    if auth:
        refused = [gap for gap in record.gaps if _AUTH in gap.reason.split(", ")]
        # 다른 까닭으로 이미 열린 구간 안의 AUTH는 구간에 적히지 않아 어느 세션인지 모른다. 그래서 모든
        # 세션이 끝까지 받았는지 본다.
        if (
            refused
            and all(continued(entry) for entry in last_rows)
            and all(_recovered(gap, record.gaps, last_rows, continued) for gap in refused)
        ):
            explained[_AUTH] = auth
            sessions = ", ".join(sorted({gap.session for gap in refused}))
            notes.append(f"{_AUTH} {auth} recovered, rows continued ({sessions})")
    return explained, tuple(notes)


def _recovered(
    gap: RealtimeGap,
    gaps: tuple[RealtimeGap, ...],
    last_rows: dict[tuple[str, str], datetime | None],
    continued: Callable[[tuple[str, str], datetime], bool],
) -> bool:
    """구간이 끝난 뒤 그 세션이 등록한 모든 종류의 줄이 이어졌는가."""
    end = gap.end
    if end is None:
        # 프로세스가 죽어 닫지 못한 구간은 그 뒤 다시 뜬 때에 끝난 것으로 본다.
        end = min(
            (
                other.end
                for other in gaps
                if other.session == gap.session
                and other.reason == _RESTART
                and other.end is not None
                and other.start >= gap.start
            ),
            default=None,
        )
    entries = [entry for entry in last_rows if entry[0] == gap.session]
    return end is not None and bool(entries) and all(continued(entry, end) for entry in entries)


def _blocking(
    record: RealtimeDayRecord | None,
    record_missing: bool,
    problems: list[str],
    stored_rows: dict[str, int],
    explained: dict[str, int],
    has_empty_channel: bool,
    stopped: int,
) -> tuple[str, ...]:
    found: list[str] = []
    if record_missing:
        found.append("no_record")
    if problems:
        found.append("unreadable")
    if record is None:
        return tuple(found)
    if record.finished_at is None:
        found.append("not_finished")
    unnamed = sorted(set(record.errors) - {*BLOCKING_ERRORS, *TOLERATED_ERRORS})
    for kind in (*BLOCKING_ERRORS, *unnamed):
        count = record.errors.get(kind, 0) - explained.get(kind, 0)
        if count >= 1:
            found.append(f"{kind}={count}")
    if record.finished_at is not None:
        stocks = {s.channel for s in record.selections if s.channel != "index"}
        if not stocks:
            found.append("no_stocks")
        if has_empty_channel or not (problems or any(stored_rows.values())):
            found.append("no_rows")
        if stopped:
            found.append(f"stopped={stopped}")
        # 읽지 못한 종류는 unreadable로 이미 막았다. 모르는 종류의 줄은 파일에 없으므로 잃은 것이다.
        if any(
            stored_rows.get(kind, 0) < count
            for kind, count in record.rows.items()
            if kind in stored_rows or kind not in KINDS
        ):
            found.append("rows_lost")
    return tuple(found)


def _notes(
    record: RealtimeDayRecord | None,
    stored_rows: dict[str, int],
    keys: tuple[KeySummary, ...],
    gaps: tuple[tuple[RealtimeGap, float], ...],
    rejections: tuple[tuple[str, str, str, datetime], ...],
    silent: tuple[tuple[str, str, str], ...],
    empty_channels: tuple[tuple[str, str], ...],
) -> tuple[str, ...]:
    notes: list[str] = []
    if record is not None:
        others = {k: v for k, v in sorted(record.errors.items()) if k in TOLERATED_ERRORS and v}
        if others:
            notes.append("other errors: " + ", ".join(f"{k} {v}" for k, v in others.items()))
        extra = {
            kind: stored_rows[kind] - record.rows.get(kind, 0)
            for kind in KINDS
            if kind in stored_rows and stored_rows[kind] > record.rows.get(kind, 0)
        }
        if extra:
            notes.append(
                "files hold more rows than the record: "
                + ", ".join(f"{kind} +{count}" for kind, count in extra.items())
            )
    if gaps:
        opened = sum(1 for gap, _ in gaps if gap.end is None)
        notes.append(f"gaps: {len(gaps)} ({opened} never closed)")
    restarts = {gap.start for gap, _ in gaps if gap.reason == _RESTART}
    if restarts:
        notes.append(f"restarts: {len(restarts)}")
    if rejections:
        notes.append(
            "rejected: "
            + ", ".join(f"{session} {channel} {key}" for session, channel, key, _ in rejections)
        )
    if empty_channels:
        notes.append(
            "sessions without rows: "
            + ", ".join(f"{session} {channel}" for session, channel in empty_channels)
        )
    if silent:
        notes.append(
            "selected but no rows: "
            + ", ".join(f"{session} {channel} {key}" for session, channel, key in silent)
        )
    unknown = sum(
        channel.rows
        for item in keys
        if item.session == _UNKNOWN_SESSION
        for channel in item.channels.values()
    )
    if unknown:
        notes.append(f"rows of keys the record does not list (session ?): {unknown}")
    return tuple(notes)


def _table(header: tuple[str, ...], rows: list[tuple[str, ...]]) -> list[str]:
    if not rows:
        return ["  (none)"]
    widths = [max(len(header[n]), *(len(row[n]) for row in rows)) for n in range(len(header))]
    lines = []
    for row in (header, *rows):
        lines.append("  " + "  ".join(cell.ljust(widths[n]) for n, cell in enumerate(row)).rstrip())
    return lines


if __name__ == "__main__":
    sys.exit(main())
