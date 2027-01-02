"""실시간 수집의 하루 요약과 배포를 막는 것 테스트.

@doc: knowledge/semantic/design/Data.md#139-하루-기록-읽기
"""

import hashlib
import json
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from pathlib import Path

import pytest

from roboframework.market import Market
from roboframework.storage import (
    BookSnapshot,
    IndexValue,
    RealtimeDayLog,
    RealtimeDayRecord,
    RealtimeGap,
    RealtimeSelection,
    RealtimeStore,
    TradeTick,
    realtime_summary,
)
from roboframework.storage.realtime_summary import (
    BLOCKING,
    main,
    render_summary,
    summarize_realtime_day,
)

KR = Market.KR
DAY = date(2026, 12, 28)


def at(hour: int, minute: int = 0, second: int = 0, day: date = DAY) -> datetime:
    """@doc: knowledge/semantic/design/Data.md#10-테스트"""
    return datetime.combine(day, time(hour, minute, second), KR.timezone)


def trade(symbol: str, received: datetime, *, exchange_at: datetime | None = None) -> TradeTick:
    """@doc: knowledge/semantic/design/Data.md#10-테스트"""
    return TradeTick(
        symbol=symbol,
        at=received if exchange_at is None else exchange_at,
        received_at=received,
        price=Decimal("100.5"),
        change=Decimal("-1.5"),
        volume=Decimal(3),
        cumulative_volume=Decimal(1000),
        best_ask=Decimal(101),
        best_bid=Decimal(100),
        side="1",
    )


def book(symbol: str, received: datetime) -> BookSnapshot:
    """@doc: knowledge/semantic/design/Data.md#10-테스트"""
    return BookSnapshot(
        symbol=symbol,
        at=received,
        received_at=received,
        hour_class="0",
        asks=tuple((Decimal(100 + n), Decimal(10)) for n in range(1, 11)),
        bids=tuple((Decimal(100 - n), Decimal(10)) for n in range(1, 11)),
        total_ask_quantity=Decimal(100),
        total_bid_quantity=Decimal(100),
    )


def tick(received: datetime) -> IndexValue:
    """@doc: knowledge/semantic/design/Data.md#10-테스트"""
    return IndexValue(
        index="KOSPI",
        at=received,
        received_at=received,
        value=Decimal("5039.69"),
        change=Decimal("-12.01"),
        cumulative_volume=Decimal(1),
        cumulative_amount=Decimal(1),
    )


SELECTIONS = (
    RealtimeSelection(session="LIVE", channel="index", key="KOSPI", reason="index"),
    RealtimeSelection(session="LIVE", channel="order_book", key="005930", reason="holding"),
    RealtimeSelection(session="LIVE", channel="trade", key="005930", reason="holding"),
    RealtimeSelection(session="PAPER", channel="order_book", key="000660", reason="turnover"),
    RealtimeSelection(session="PAPER", channel="trade", key="000660", reason="turnover"),
)


def fill(data_dir: Path, *, merge: bool = True) -> dict[str, int]:
    """두 조각을 쓰고 종류별 줄 수를 돌려준다.

    @doc: knowledge/semantic/design/Data.md#10-테스트
    """
    store = RealtimeStore(data_dir)
    store.append(
        KR,
        DAY,
        [
            tick(at(8, 59)),
            book("005930", at(8, 40)),
            trade("005930", at(9, 0, 1)),
            trade("005930", at(9, 30)),
            trade("000660", at(9, 0, 2)),
            book("000660", at(9, 0, 2)),
        ],
    )
    store.append(
        KR,
        DAY,
        [
            trade("005930", at(11, 0)),
            trade("005930", at(15, 19)),
            trade("005930", at(15, 30)),
            trade("000660", at(10, 0)),
            trade("000660", at(15, 30)),
            book("000660", at(15, 29)),
            book("005930", at(15, 35)),
            tick(at(15, 31)),
        ],
    )
    if merge:
        store.merge_day(KR, DAY)
    return {"index": 2, "order_book": 4, "trade": 8}


def log(data_dir: Path, **changes: object) -> RealtimeDayRecord:
    """@doc: knowledge/semantic/design/Data.md#10-테스트"""
    values: dict[str, object] = {
        "day": DAY,
        "selections": SELECTIONS,
        "started_at": at(8, 30),
        "finished_at": at(15, 40),
        "saved_at": at(15, 40),
        "rows": {"index": 2, "order_book": 4, "trade": 8},
    }
    values.update(changes)
    record = RealtimeDayRecord(**values)
    RealtimeDayLog(data_dir).write(KR, record)
    return record


def names(blocking: tuple[str, ...]) -> list[str]:
    """@doc: knowledge/semantic/design/Data.md#10-테스트"""
    return [item.split("=")[0] for item in blocking]


def snapshot(data_dir: Path) -> dict[str, str]:
    """@doc: knowledge/semantic/design/Data.md#10-테스트"""
    return {
        str(path.relative_to(data_dir)): hashlib.sha256(path.read_bytes()).hexdigest()
        + str(path.stat().st_mtime_ns)
        for path in sorted(data_dir.rglob("*"))
        if path.is_file()
    }


def test_clean_day_is_ok_and_counts_rows_per_session_and_key(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#139-하루-기록-읽기"""
    rows = fill(tmp_path)
    log(tmp_path)
    before = snapshot(tmp_path)

    summary = summarize_realtime_day(tmp_path, KR, DAY)

    assert snapshot(tmp_path) == before
    assert summary.deploy_ok and summary.blocking == ()
    assert summary.stored_rows == rows
    live, paper = summary.sessions
    assert (live.session, live.selected, live.rows) == (
        "LIVE",
        3,
        {"trade": 5, "order_book": 2, "index": 2},
    )
    assert (live.first_received, live.last_received) == (at(8, 40), at(15, 35))
    assert (paper.session, paper.rows["trade"], paper.first_received, paper.last_received) == (
        "PAPER",
        3,
        at(9, 0, 2),
        at(15, 30),
    )
    by_key = {(item.session, item.key): item for item in summary.keys}
    samsung = by_key[("LIVE", "005930")]
    assert samsung.reason == "holding"
    assert list(samsung.channels) == ["trade", "order_book"]
    assert samsung.channels["trade"].rows == 5
    assert samsung.channels["trade"].first_received == at(9, 0, 1)
    assert samsung.channels["trade"].last_received == at(15, 30)
    assert list(by_key[("LIVE", "KOSPI")].channels) == ["index"]
    assert summary.silent == ()


def test_quiet_is_the_longest_silence_inside_the_window_with_its_edges(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#139-하루-기록-읽기"""
    fill(tmp_path)
    log(tmp_path)

    summary = summarize_realtime_day(tmp_path, KR, DAY)

    by_key = {item.key: item for item in summary.keys}
    # 005930 체결: 09:00:01, 09:30, 11:00, 15:19 → 11:00~15:19가 가장 길다. 15:30은 창 밖이다.
    samsung = by_key["005930"].channels["trade"]
    assert (samsung.quiet_from, samsung.quiet_seconds) == (at(11, 0), (4 * 60 + 19) * 60.0)
    # 000660 체결은 10:00 뒤로 없다. 창의 끝(15:20)까지가 구간이다.
    hynix = by_key["000660"].channels["trade"]
    assert (hynix.quiet_from, hynix.quiet_seconds) == (at(10, 0), (5 * 60 + 20) * 60.0)
    # 창 안에 한 줄도 없으면 창 전체다.
    samsung_book = by_key["005930"].channels["order_book"]
    assert (samsung_book.rows, samsung_book.quiet_from) == (2, at(9, 0))
    assert samsung_book.quiet_seconds == (6 * 60 + 20) * 60.0

    narrow = summarize_realtime_day(tmp_path, KR, DAY, quiet_from=time(9, 0), quiet_to=time(10, 0))
    narrow_trade = {item.key: item for item in narrow.keys}["005930"].channels["trade"]
    assert (narrow_trade.quiet_from, narrow_trade.quiet_seconds) == (at(9, 30), 30 * 60.0)


def test_quiet_window_ends_at_the_last_save_of_an_open_record(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#139-하루-기록-읽기"""
    fill(tmp_path, merge=False)
    log(tmp_path, finished_at=None, saved_at=at(11, 30))

    summary = summarize_realtime_day(tmp_path, KR, DAY, now=at(11, 31))

    hynix = {item.key: item for item in summary.keys}["000660"].channels["trade"]
    assert (hynix.quiet_from, hynix.quiet_seconds) == (at(10, 0), 90 * 60.0)
    assert summary.saved_age_seconds == 60.0
    assert names(summary.blocking) == ["not_finished"]


def test_without_a_record_only_neighbouring_rows_are_measured(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#139-하루-기록-읽기"""
    fill(tmp_path)

    summary = summarize_realtime_day(tmp_path, KR, DAY)

    assert names(summary.blocking) == ["no_record"]
    assert summary.record is None and summary.to_json()["record"] is None
    assert {item.session for item in summary.keys} == {"?"}
    hynix = {item.key: item for item in summary.keys}["000660"].channels["trade"]
    assert (hynix.quiet_from, hynix.quiet_seconds) == (at(9, 0, 2), 59 * 60 + 58.0)
    assert any("session ?" in note for note in summary.notes)


def test_rows_are_the_same_before_during_and_after_merging(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#139-하루-기록-읽기"""
    rows = fill(tmp_path, merge=False)
    log(tmp_path)
    assert summarize_realtime_day(tmp_path, KR, DAY).stored_rows == rows

    # 하루 파일을 쓴 뒤 조각을 지우기 전에 멈춘 꼴: 하루 파일과 같은 번호의 조각이 함께 있다.
    folder = tmp_path / "marketdata" / "realtime" / "KR" / "2026" / DAY.isoformat()
    kept = {path.name: path.read_bytes() for path in (folder / "parts").iterdir()}
    RealtimeStore(tmp_path).merge_day(KR, DAY)
    (folder / "parts").mkdir(exist_ok=True)
    for name, content in kept.items():
        (folder / "parts" / name).write_bytes(content)
    during = summarize_realtime_day(tmp_path, KR, DAY)
    assert during.stored_rows == rows and during.deploy_ok

    RealtimeStore(tmp_path).merge_day(KR, DAY)
    assert summarize_realtime_day(tmp_path, KR, DAY).stored_rows == rows


def test_a_part_merged_away_while_reading_is_read_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """@doc: knowledge/semantic/design/Data.md#139-하루-기록-읽기"""
    rows = fill(tmp_path, merge=False)
    log(tmp_path)
    listed = realtime_summary._parts
    merged = []

    def list_then_merge(folder: Path, kind: str) -> list[tuple[int, Path]]:
        found = listed(folder, kind)
        if not merged:
            # 목록을 얻은 바로 뒤에 수집기가 합친다.
            merged.append(kind)
            real = realtime_summary.read_table

            def read_after_merge(path: Path, *args: object, **kwargs: object) -> object:
                if merged == [kind] and "parts" in path.parts:
                    merged.append("done")
                    RealtimeStore(tmp_path).merge_day(KR, DAY)
                return real(path, *args, **kwargs)

            monkeypatch.setattr(realtime_summary, "read_table", read_after_merge)
        return found

    monkeypatch.setattr(realtime_summary, "_parts", list_then_merge)

    summary = summarize_realtime_day(tmp_path, KR, DAY)

    assert merged[-1] == "done"
    assert summary.stored_rows == rows and summary.problems == () and summary.deploy_ok


def test_gaps_rejections_and_restarts_are_listed_without_blocking(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#139-하루-기록-읽기"""
    fill(tmp_path)
    log(
        tmp_path,
        gaps=(
            RealtimeGap(session="LIVE", start=at(10, 0), end=at(10, 1), reason="TRANSIENT"),
            RealtimeGap(session="LIVE", start=at(12, 0), end=at(12, 5), reason="restart"),
            RealtimeGap(session="PAPER", start=at(12, 0), end=at(12, 5), reason="restart"),
            RealtimeGap(
                session="LIVE", start=at(8, 30), end=None, reason="REJECTED index KOSPI200"
            ),
            RealtimeGap(
                session="PAPER",
                start=at(9, 0),
                end=at(9, 1),
                reason="REJECTED trade 000660, closed",
            ),
        ),
        errors={"TRANSIENT": 2},
    )

    summary = summarize_realtime_day(tmp_path, KR, DAY)

    assert summary.deploy_ok
    assert summary.rejections == (
        ("LIVE", "index", "KOSPI200", at(8, 30)),
        ("PAPER", "trade", "000660", at(9, 0)),
    )
    live = summary.sessions[0]
    # 끝이 없는 구간은 finished_at(15:40)까지다.
    assert (live.gaps, live.gap_seconds) == (3, 60.0 + 300.0 + (7 * 60 + 10) * 60.0)
    notes = "\n".join(summary.notes)
    assert "other errors: TRANSIENT 2" in notes
    assert "gaps: 5 (1 never closed)" in notes
    assert "restarts: 1" in notes
    assert "rejected: LIVE index KOSPI200, PAPER trade 000660" in notes


def test_selected_keys_without_rows_are_silent(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#139-하루-기록-읽기"""
    fill(tmp_path)
    extra = RealtimeSelection(session="PAPER", channel="trade", key="035420", reason="target")
    log(tmp_path, selections=(*SELECTIONS, extra))

    summary = summarize_realtime_day(tmp_path, KR, DAY)

    assert summary.silent == (("PAPER", "trade", "035420"),)
    naver = {item.key: item for item in summary.keys}["035420"].channels["trade"]
    assert (naver.rows, naver.first_received, naver.quiet_from) == (0, None, at(9, 0))
    assert summary.deploy_ok


@pytest.mark.parametrize(
    "kind",
    [
        *["MALFORMED", "UNKNOWN", "AUTH", "STORAGE", "DAILY_LIMIT", "NOT_READY"],
        *["invalid", "other_day", "watch", "a_new_kind"],
    ],
)
def test_one_error_of_a_blocking_kind_blocks(tmp_path: Path, kind: str) -> None:
    """@doc: knowledge/semantic/design/Data.md#139-하루-기록-읽기"""
    fill(tmp_path)
    log(tmp_path, errors={kind: 1, "TRANSIENT": 4})

    summary = summarize_realtime_day(tmp_path, KR, DAY)

    assert summary.blocking == (f"{kind}=1",)
    assert not summary.deploy_ok


def fill_to_the_close(data_dir: Path, *, stops: dict[tuple[str, str], datetime]) -> dict[str, int]:
    """등록한 모든 것이 10분마다 15:30까지 온 날. stops는 (종류, 키)가 끊긴 때다(그때부터 줄이 없음).

    @doc: knowledge/semantic/design/Data.md#10-테스트
    """
    counts = {"index": 0, "order_book": 0, "trade": 0}
    items: list[object] = []
    for minutes in range(0, 391, 10):
        moment = at(9 + minutes // 60, minutes % 60, 5)
        for selection in (*SELECTIONS, OTHER_TRADE):
            kind, key = selection.channel, selection.key
            stop = stops.get((kind, key))
            if stop is not None and moment >= stop:
                continue
            counts[kind] += 1
            if kind == "index":
                items.append(tick(moment))
            else:
                items.append((trade if kind == "trade" else book)(key, moment))
    RealtimeStore(data_dir).append(KR, DAY, items)
    return counts


OTHER_TRADE = RealtimeSelection(session="PAPER", channel="trade", key="035420", reason="turnover")
ALL = (*SELECTIONS, OTHER_TRADE)
NEVER = at(0)


def judge(
    data_dir: Path,
    *,
    errors: dict[str, int],
    gaps: tuple[RealtimeGap, ...] = (),
    stops: dict[tuple[str, str], datetime] | None = None,
) -> realtime_summary.RealtimeDaySummary:
    """@doc: knowledge/semantic/design/Data.md#10-테스트"""
    rows = fill_to_the_close(data_dir, stops=stops or {})
    log(data_dir, selections=ALL, rows=rows, errors=errors, gaps=gaps)
    return summarize_realtime_day(data_dir, KR, DAY)


def gap(session: str, start: datetime, end: datetime | None, reason: str = "AUTH") -> RealtimeGap:
    """@doc: knowledge/semantic/design/Data.md#10-테스트"""
    return RealtimeGap(session=session, start=start, end=end, reason=reason)


def test_unknown_explained_by_one_rejected_registration_is_a_note(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#139-하루-기록-읽기"""
    rejected = (gap("PAPER", at(8, 30, 2), None, "REJECTED trade 000660"),)
    stops = {("trade", "000660"): NEVER}

    summary = judge(tmp_path / "one", errors={"UNKNOWN": 1}, gaps=rejected, stops=stops)
    assert summary.blocking == ()
    assert "UNKNOWN 1 explained by rejected registrations" in summary.notes
    assert "rejected: PAPER trade 000660" in summary.notes

    # 거부보다 많은 UNKNOWN은 남은 수로 막는다.
    more = judge(tmp_path / "more", errors={"UNKNOWN": 3}, gaps=rejected, stops=stops)
    assert more.blocking == ("UNKNOWN=2",)


def test_rejections_of_everything_in_a_channel_do_not_explain_unknown(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#139-하루-기록-읽기"""
    # 지수는 하나뿐인 등록이 거부되었다. 종목의 줄은 모두 온다.
    index = judge(
        tmp_path / "index",
        errors={"UNKNOWN": 1},
        gaps=(gap("LIVE", at(8, 30, 1), None, "REJECTED index KOSPI"),),
        stops={("index", "KOSPI"): NEVER},
    )
    assert index.blocking == ("UNKNOWN=1", "no_rows")

    # 옛 연결: 11시에 다시 붙을 때 접속 키가 거절되어 PAPER의 등록이 모두 거부로 적혔다. 앞의 줄은 있다.
    paper = [item for item in ALL if item.session == "PAPER"]
    old = judge(
        tmp_path / "old",
        errors={"UNKNOWN": 3, "TRANSIENT": 1},
        gaps=tuple(
            gap("PAPER", at(11), None, f"REJECTED {item.channel} {item.key}") for item in paper
        ),
        stops={(item.channel, item.key): at(11) for item in paper},
    )
    assert old.blocking == ("UNKNOWN=3", "stopped=2")


def test_a_session_without_rows_blocks_even_if_the_other_has_them(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#139-하루-기록-읽기"""
    paper = [item for item in ALL if item.session == "PAPER"]
    whole = judge(tmp_path / "whole", errors={}, stops={(s.channel, s.key): NEVER for s in paper})
    assert whole.stored_rows["trade"] > 0 and whole.stored_rows["order_book"] > 0
    assert whole.blocking == ("no_rows",)
    assert "sessions without rows: PAPER order_book, PAPER trade" in whole.notes

    one_kind = judge(tmp_path / "kind", errors={}, stops={("order_book", "000660"): NEVER})
    assert one_kind.blocking == ("no_rows",)
    assert "sessions without rows: PAPER order_book" in one_kind.notes


def test_auth_that_recovered_and_kept_receiving_is_a_note(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#139-하루-기록-읽기"""
    summary = judge(
        tmp_path / "live", errors={"AUTH": 4}, gaps=(gap("LIVE", at(8, 30), at(9, 50)),)
    )
    assert summary.blocking == ()
    assert "AUTH 4 recovered, rows continued (LIVE)" in summary.notes

    # 거절된 채 죽어 구간이 닫히지 않았고, 다시 뜬 뒤 받았다.
    restarted = judge(
        tmp_path / "restart",
        errors={"AUTH": 1},
        gaps=(gap("LIVE", at(8, 30), None), gap("LIVE", at(8, 40), at(8, 50), "restart")),
    )
    assert restarted.blocking == ()


def test_a_session_and_channel_that_stops_before_the_close_blocks(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#139-하루-기록-읽기"""
    # 체결은 종가 단일가(15:30)의 줄이 있어야 한다. 호가와 지수는 15:25 뒤의 줄이면 된다.
    trades = judge(tmp_path / "trade", errors={}, stops={("trade", "005930"): at(15, 26)})
    assert trades.blocking == ("stopped=1",)
    assert "stopped: LIVE trade last 15:20:05" in trades.notes
    index = judge(tmp_path / "index", errors={}, stops={("index", "KOSPI"): at(11)})
    assert index.blocking == ("stopped=1",)
    # 세션의 다른 종목이 끝까지 왔으면 종목 하나의 조용함은 막지 않는다.
    one = judge(tmp_path / "one", errors={}, stops={("trade", "000660"): at(11)})
    assert one.blocking == ()


@pytest.mark.parametrize(
    ("close_hour", "seconds_before_close", "stopped"),
    [(15, 805, True), (15, 31, True), (15, 30, False), (16, 31, True), (16, 30, False)],
)
def test_closing_trade_uses_exchange_time_in_its_own_session(
    tmp_path: Path, close_hour: int, seconds_before_close: int, stopped: bool
) -> None:
    """@doc: knowledge/semantic/design/Data.md#139-하루-기록-읽기"""
    close = at(close_hour, 30)
    received = at(close_hour, 39, 59)
    exchange_at = close - timedelta(seconds=seconds_before_close)
    RealtimeStore(tmp_path).append(
        KR, DAY,
        [trade("005930", received, exchange_at=exchange_at), trade("000660", close), trade("035420", close)],
    )
    selections = tuple(s for s in SELECTIONS if s.channel == "trade")
    finished = at(close_hour, 40)
    log(tmp_path, selections=selections, rows={"trade": 3}, finished_at=finished, saved_at=finished)

    summary = summarize_realtime_day(tmp_path, KR, DAY)

    assert summary.blocking == (("stopped=1",) if stopped else ())
    live = next(session for session in summary.sessions if session.session == "LIVE")
    assert live.last_received == received
    note = f"stopped: LIVE trade last {received:%H:%M:%S} (no closing trade received)"
    assert (note in summary.notes) == stopped


@pytest.mark.parametrize("error", ["AUTH", "UNKNOWN"])
def test_old_trade_received_after_gap_does_not_prove_recovery(tmp_path: Path, error: str) -> None:
    """@doc: knowledge/semantic/design/Data.md#139-하루-기록-읽기"""
    store = RealtimeStore(tmp_path)
    store.append(KR, DAY, [trade("005930", at(15, 30))])
    store.merge_day(KR, DAY)
    store.append(KR, DAY, [trade("005930", at(15, 39), exchange_at=at(15, 16))])
    selections = tuple(s for s in SELECTIONS if s.channel == "trade" and s.session == "LIVE")
    if error == "UNKNOWN":
        selections += (RealtimeSelection(session="LIVE", channel="trade", key="035420", reason="turnover"),)
        gaps = (gap("LIVE", at(15, 33), None, "REJECTED trade 035420"),)
    else:
        gaps = (gap("LIVE", at(15, 33), at(15, 34)),)
    log(tmp_path, selections=selections, rows={"trade": 2}, errors={error: 1}, gaps=gaps)

    assert summarize_realtime_day(tmp_path, KR, DAY).blocking == (f"{error}=1",)

    store.append(KR, DAY, [trade("005930", at(15, 39, 30), exchange_at=at(15, 30, 1))])

    assert summarize_realtime_day(tmp_path, KR, DAY).deploy_ok


@pytest.mark.parametrize(
    ("finished", "blocking"),
    [
        # 합치기가 오래 걸려 늦게 닫혀도 문턱은 15:40에서 센다.
        (at(15, 49), ()),
        # 한 시간 늦은 날(16:40에 닫힘)이면 15:30에 멎은 것이다.
        (at(16, 40), ("stopped=5",)),
    ],
)
def test_the_stop_threshold_follows_the_end_of_the_day(
    tmp_path: Path, finished: datetime, blocking: tuple[str, ...]
) -> None:
    """@doc: knowledge/semantic/design/Data.md#139-하루-기록-읽기"""
    rows = fill_to_the_close(tmp_path, stops={})
    log(tmp_path, selections=ALL, rows=rows, finished_at=finished, saved_at=finished)
    assert summarize_realtime_day(tmp_path, KR, DAY).blocking == blocking


LIVE_KEYS = [(item.channel, item.key) for item in ALL if item.session == "LIVE"]
PAPER_KEYS = [(item.channel, item.key) for item in ALL if item.session == "PAPER"]


@pytest.mark.parametrize(
    ("gaps", "stops"),
    [
        # 끝까지 회복하지 못했다(포기했거나 다음 시도를 기다리다 장이 끝남).
        ((gap("LIVE", at(11), None),), dict.fromkeys(LIVE_KEYS, at(11))),
        # 다시 붙었지만 한 줄도 오지 않았다.
        ((gap("LIVE", at(11), at(12)),), dict.fromkeys(LIVE_KEYS, at(11))),
        # 회복해 조금 받다가 멎었다.
        ((gap("LIVE", at(9), at(9, 50)),), dict.fromkeys(LIVE_KEYS, at(10, 30))),
        # 회복한 뒤 호가만 온다.
        ((gap("LIVE", at(11), at(12)),), {("trade", "005930"): at(11)}),
        # AUTH의 자국이 구간에 없다.
        ((), {}),
        # 끊김으로 열린 구간 안의 AUTH는 이름이 남지 않는다. 다른 세션이 회복했어도 막는다.
        (
            (gap("LIVE", at(8, 30), at(8, 40)), gap("PAPER", at(11), None, "TRANSIENT")),
            dict.fromkeys(PAPER_KEYS, at(11)),
        ),
        # 하나는 회복하고 하나는 거절된 채 끝났다. 마감 바로 앞이라 줄은 늦게까지 있다.
        ((gap("LIVE", at(8, 30), at(8, 40)), gap("LIVE", at(15, 31), None)), {}),
    ],
)
def test_auth_without_a_proven_recovery_blocks(
    tmp_path: Path, gaps: tuple[RealtimeGap, ...], stops: dict[tuple[str, str], datetime]
) -> None:
    """@doc: knowledge/semantic/design/Data.md#139-하루-기록-읽기"""
    summary = judge(tmp_path, errors={"AUTH": 2}, gaps=gaps, stops=stops)

    assert summary.blocking[0] == "AUTH=2"
    assert set(names(summary.blocking)) <= {"AUTH", "stopped"}


def test_only_the_tolerated_errors_are_notes(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#139-하루-기록-읽기"""
    fill(tmp_path)
    log(tmp_path, errors={"TRANSIENT": 4, "RATE_LIMIT": 1, "INSTRUMENT": 2, "AUTH": 0})

    summary = summarize_realtime_day(tmp_path, KR, DAY)

    assert summary.deploy_ok
    assert "other errors: INSTRUMENT 2, RATE_LIMIT 1, TRANSIENT 4" in summary.notes


def test_blocking_follows_the_documented_order(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#139-하루-기록-읽기"""
    fill(tmp_path, merge=False)
    log(tmp_path, finished_at=None, errors={"other_day": 2, "MALFORMED": 3})

    summary = summarize_realtime_day(tmp_path, KR, DAY)

    assert summary.blocking == ("not_finished", "MALFORMED=3", "other_day=2")
    assert names(summary.blocking) == [name for name in BLOCKING if name in names(summary.blocking)]


def test_a_closed_record_without_stock_rows_blocks(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#139-하루-기록-읽기"""
    RealtimeStore(tmp_path).append(KR, DAY, [tick(at(15, 30))])
    log(tmp_path, rows={"index": 1})

    assert names(summarize_realtime_day(tmp_path, KR, DAY).blocking) == ["no_rows"]


def test_a_closed_record_without_stock_selections_blocks(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#139-하루-기록-읽기"""
    # 아무것도 등록하지 않고 닫힌 날.
    log(tmp_path, selections=(), rows={})
    assert summarize_realtime_day(tmp_path, KR, DAY).blocking == ("no_stocks", "no_rows")

    # 지수만 등록한 날은 지수의 줄이 있어도 막는다.
    fill(tmp_path)
    log(tmp_path, selections=SELECTIONS[:1])
    assert summarize_realtime_day(tmp_path, KR, DAY).blocking == ("no_stocks",)


def test_a_closed_record_with_no_rows_at_all_blocks(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#139-하루-기록-읽기"""
    log(tmp_path, rows={})
    assert summarize_realtime_day(tmp_path, KR, DAY).blocking == ("no_rows",)


def test_a_record_of_another_day_blocks_as_unreadable(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#139-하루-기록-읽기"""
    fill(tmp_path)
    log(tmp_path)
    path = tmp_path / "marketdata" / "realtime_log" / "KR" / "2026" / f"{DAY.isoformat()}.json"
    content = path.read_text(encoding="utf-8")
    assert content.count(f'"day": "{DAY}"') == 1
    path.write_text(content.replace(f'"day": "{DAY}"', '"day": "2026-12-24"'), encoding="utf-8")

    summary = summarize_realtime_day(tmp_path, KR, DAY)

    assert summary.blocking == ("unreadable",) and summary.record is None
    assert summary.problems == ("the record of 2026-12-28 says it is for 2026-12-24",)


def test_fewer_rows_in_files_than_the_closed_record_blocks(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#139-하루-기록-읽기"""
    fill(tmp_path)
    log(tmp_path, rows={"index": 2, "order_book": 4, "trade": 9})
    assert names(summarize_realtime_day(tmp_path, KR, DAY).blocking) == ["rows_lost"]

    # 파일에 없는 모르는 종류의 줄도 잃은 것이다.
    log(tmp_path, rows={"index": 2, "order_book": 4, "trade": 8, "new": 1})
    assert names(summarize_realtime_day(tmp_path, KR, DAY).blocking) == ["rows_lost"]

    log(tmp_path, rows={"index": 2, "order_book": 4, "trade": 6})
    more = summarize_realtime_day(tmp_path, KR, DAY)
    assert more.deploy_ok
    assert "files hold more rows than the record: trade +2" in more.notes


def test_broken_files_block_as_unreadable_and_the_rest_is_still_summarized(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#139-하루-기록-읽기"""
    rows = fill(tmp_path)
    log(tmp_path)
    folder = tmp_path / "marketdata" / "realtime" / "KR" / "2026" / DAY.isoformat()
    (folder / "trade.parquet").write_bytes(b"not parquet")

    summary = summarize_realtime_day(tmp_path, KR, DAY)

    assert names(summary.blocking) == ["unreadable"]
    assert len(summary.problems) == 1 and "trade.parquet" in summary.problems[0]
    assert summary.stored_rows == {"index": rows["index"], "order_book": rows["order_book"]}

    log_path = tmp_path / "marketdata" / "realtime_log" / "KR" / "2026" / f"{DAY.isoformat()}.json"
    log_path.write_text("{", encoding="utf-8")
    broken = summarize_realtime_day(tmp_path, KR, DAY)
    assert names(broken.blocking) == ["unreadable"] and len(broken.problems) == 2


def test_an_empty_folder_has_no_record(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#139-하루-기록-읽기"""
    summary = summarize_realtime_day(tmp_path, KR, DAY)

    assert summary.blocking == ("no_record",)
    assert summary.stored_rows == {"order_book": 0, "trade": 0, "index": 0}
    assert list(tmp_path.iterdir()) == []


def test_quiet_window_must_be_ordered(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#139-하루-기록-읽기"""
    with pytest.raises(ValueError, match="quiet_from"):
        summarize_realtime_day(tmp_path, KR, DAY, quiet_from=time(10), quiet_to=time(10))
    with pytest.raises(TypeError):
        summarize_realtime_day(tmp_path, KR, at(9))


def test_command_prints_a_table_ending_with_the_verdict(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """@doc: knowledge/semantic/design/Data.md#139-하루-기록-읽기"""
    fill(tmp_path)
    log(tmp_path)

    code = main(["--data-dir", str(tmp_path), "--day", DAY.isoformat()])

    lines = capsys.readouterr().out.splitlines()
    assert code == 0
    assert lines[0] == "realtime 2026-12-28 KR"
    assert lines[1] == "record: closed 15:40:00 (started 08:30:00, saved 15:40:00)"
    assert lines[-1] == "deploy: OK"
    expected = "LIVE 005930 holding trade 5 09:00:01 15:30:00 15540s@11:00:00".split()
    assert any(line.split() == expected for line in lines)

    log(tmp_path, finished_at=None, errors={"MALFORMED": 3})
    code = main(["--data-dir", str(tmp_path), "--day", DAY.isoformat()], clock=lambda: at(15, 41))
    lines = capsys.readouterr().out.splitlines()
    assert code == 1
    assert lines[1] == "record: NOT CLOSED (started 08:30:00, saved 15:40:00, 60s ago)"
    assert lines[2] == "errors: MALFORMED 3"
    assert lines[-1] == "deploy: BLOCKED not_finished, MALFORMED=3"


def test_command_json_and_default_day(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """@doc: knowledge/semantic/design/Data.md#139-하루-기록-읽기"""
    fill(tmp_path)
    log(tmp_path, errors={"other_day": 1})

    code = main(["--data-dir", str(tmp_path), "--json"], clock=lambda: at(16))

    out = capsys.readouterr().out
    content = json.loads(out)
    assert code == 1 and out.count("\n") == 1
    assert content["day"] == "2026-12-28" and content["market"] == "KR"
    assert content["blocking"] == ["other_day=1"] and content["deploy_ok"] is False
    assert content["record"]["closed"] is True
    assert content["record"]["finished_at"] == "2026-12-28T15:40:00+09:00"
    assert content["record"]["errors"] == {"other_day": 1}
    assert content["stored_rows"] == {"order_book": 4, "trade": 8, "index": 2}
    key = next(item for item in content["keys"] if item["key"] == "005930")
    assert key["trade"]["rows"] == 5 and key["trade"]["quiet_from"] == "2026-12-28T11:00:00+09:00"
    assert render_summary(summarize_realtime_day(tmp_path, KR, DAY)).endswith("BLOCKED other_day=1")


def test_command_rejects_bad_arguments(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#139-하루-기록-읽기"""
    with pytest.raises(SystemExit) as error:
        main(["--data-dir", str(tmp_path), "--quiet-from", "15:00", "--quiet-to", "09:00"])
    assert error.value.code == 2
