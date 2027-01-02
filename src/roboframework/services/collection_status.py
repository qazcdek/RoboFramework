"""수집 서비스의 상태를 저장된 파일만 읽어 사람이 읽을 글로 쓴다.

@doc: knowledge/semantic/design/Deploy.md#86-상태-보기
"""

import io
import zipfile
from collections.abc import Callable, Collection
from datetime import date, datetime, timedelta
from pathlib import Path

from roboframework.collector import is_raw_day_published, is_session_settled
from roboframework.market import Market
from roboframework.marketdata.kis import KisMasterFile
from roboframework.services.collection import (
    ETF_COMPONENTS_TIME,
    JOB_LABELS,
    MASTER_FILES_TIME,
)
from roboframework.services.collection_jobs import MINUTE_HISTORY, STAGE_LABELS, describe_stop
from roboframework.services.collection_settings import KEYLESS_NOTE, CollectionJob
from roboframework.services.collection_state import CollectionState, is_service_running
from roboframework.storage import (
    CollectionLog,
    DisclosureDayLog,
    EtfComponentStore,
    EtfStatus,
    IndexCloseStore,
    MasterFileStore,
    RawDailyBarStore,
    StopLog,
    StorageError,
)

_MARKET = Market.KR
_FIRST_DAILY_DAY = date(2020, 1, 2)
_SHOWN_DAYS = 10
_PARTIAL_LOOKBACK = timedelta(days=14)


def _disclosure_lines(data_dir: Path) -> list[str]:
    last = DisclosureDayLog(data_dir).last_day(_MARKET)
    return [f"  받은 마지막 날: {last}" if last is not None else "  아직 받은 날이 없음(첫 실행은 2020-01-02부터)"]


def describe_status(
    data_dir: Path,
    enabled: Collection[CollectionJob],
    now: datetime,
    keyless: Collection[CollectionJob] = (),
) -> str:
    """수집마다 마지막 성공, 멈춤, 빠진 날을 적은 글을 돌려준다.

    @doc: knowledge/semantic/design/Deploy.md#86-상태-보기
    """
    state = CollectionState(data_dir)
    reporters: dict[CollectionJob, Callable[[], list[str]]] = {
        CollectionJob.MASTER_FILES: lambda: _master_lines(data_dir, state, now),
        CollectionJob.ETF_COMPONENTS: lambda: _etf_lines(data_dir, state, now),
        CollectionJob.DAILY_BARS: lambda: _daily_lines(data_dir, now),
        # 받은 날은 일봉의 빠진 날에 함께 나온다.
        CollectionJob.DAILY_RAW_KIS: lambda: [],
        CollectionJob.MINUTE_BARS: lambda: _minute_lines(data_dir, state.members, now),
        CollectionJob.DISCLOSURES: lambda: _disclosure_lines(data_dir),
    }
    lines = [
        f"데이터 폴더: {data_dir}",
        f"수집 서비스: {'켜져 있음' if is_service_running(data_dir) else '꺼져 있음'}",
    ]
    if CollectionJob.DISCLOSURES in keyless:
        lines.append(KEYLESS_NOTE)
    enabled = [job for job in enabled if job not in keyless]
    for job in CollectionJob:
        lines += ["", f"[{JOB_LABELS[job]}] {'켬' if job in enabled else '끔'}"]
        lines += _attempt_lines(state, job)
        for report in (lambda job=job: _stop_lines(data_dir, job), reporters[job]):
            try:
                lines += report()
            except (StorageError, OSError, zipfile.BadZipFile) as error:
                lines.append(f"  읽을 수 없음: {error}")
    lines += ["", "빠진 날 가운데 마지막으로 받은 KOSPI 종가보다 뒤의 날은 휴장일일 수 있다."]
    return "\n".join(lines)


def _attempt_lines(state: CollectionState, job: CollectionJob) -> list[str]:
    record = state.job(job)
    lines = [f"  마지막 성공: {_moment(record.last_success_at)}"]
    if record.problem is not None:
        lines.append(f"  마지막 시도: {_moment(record.last_attempt_at)}, {record.problem}")
        lines.append(f"  다시 할 시각: {_moment(record.retry_at)}")
    return lines


def _stop_lines(data_dir: Path, job: CollectionJob) -> list[str]:
    stops = StopLog(data_dir)
    records = (stops.read(_MARKET, name) for name in STAGE_LABELS[job])
    return [f"  {describe_stop(item)}" for item in records if item is not None and item.is_open]


def _master_lines(data_dir: Path, state: CollectionState, now: datetime) -> list[str]:
    today = _local_date(now)
    store = MasterFileStore(data_dir)
    stored = {
        file.value: store.stored_days(_MARKET, file.value, date.min, today)
        for file in KisMasterFile
    }
    absent = [name for name, days in stored.items() if today not in days]
    complete = frozenset.intersection(*stored.values())
    last = max(complete).isoformat() if complete else "없음"
    lines = [f"  네 파일을 모두 받은 마지막 날: {last}"]
    lines += _theme_lines(store, stored[KisMasterFile.THEME.value])
    if absent:
        when = f"{MASTER_FILES_TIME:%H:%M} 뒤에 받는다"
        lines.append(f"  오늘 아직 받지 않음: {', '.join(absent)} ({when})")
    starts = [day for days in stored.values() for day in days]
    missing = _lost_text(data_dir, state, CollectionJob.MASTER_FILES, starts, complete, today)
    return [*lines, missing]


def _lost_text(
    data_dir: Path,
    state: CollectionState,
    job: CollectionJob,
    starts: list[date],
    complete: Collection[date],
    today: date,
) -> str:
    """그날만 받는 수집의 빠진 날. 받은 적이 없으면 처음 시도한 날부터 센다."""
    first_attempt = state.job(job).first_attempt_at
    if first_attempt is not None:
        starts = [*starts, _local_date(first_attempt)]
    if not starts:
        return "  빠진 날: 아직 받은 적이 없음"
    days = _open_weekdays(data_dir, min(starts), today - timedelta(days=1))
    missing = [day for day in days if day not in complete]
    return f"  빠진 날(되살릴 수 없음): {_days_text(missing)}"


def _etf_lines(data_dir: Path, state: CollectionState, now: datetime) -> list[str]:
    today = _local_date(now)
    store = EtfComponentStore(data_dir)
    stored = store.stored_days(_MARKET, date.min, today)
    last = max(stored).isoformat() if stored else "없음"
    lines = [f"  받은 마지막 날: {last}"]
    if today in stored:
        found = [item.status for item in store.read_day(_MARKET, today).values()]
        left = len(store.pending(_MARKET, today) or ())
        lines.append(
            f"  오늘: 받음 {found.count(EtfStatus.RECEIVED)}개,"
            f" 목록이 안 옴 {found.count(EtfStatus.WITHHELD)}개, 남음 {left}개"
        )
    else:
        lines.append(f"  오늘 아직 받지 않음 ({ETF_COMPONENTS_TIME:%H:%M} 뒤에 받는다)")
    recent = sorted(day for day in stored if today - _PARTIAL_LOOKBACK <= day < today)
    left_on = {day: len(store.pending(_MARKET, day) or ()) for day in recent}
    partial = ", ".join(f"{day} {count}개" for day, count in left_on.items() if count)
    if partial:
        lines.append(f"  최근 14일에 일부 ETF를 못 받은 날: {partial}")
    job = CollectionJob.ETF_COMPONENTS
    return [*lines, _lost_text(data_dir, state, job, list(stored), stored, today)]


def _theme_lines(store: MasterFileStore, days: Collection[date]) -> list[str]:
    """테마 파일의 내용이 마지막으로 바뀐 날."""
    newest_first = sorted(days, reverse=True)
    if not newest_first:
        return []
    since = newest_first[0]
    archive = store.read(_MARKET, KisMasterFile.THEME.value, since).content
    content, made_on = _unzip(archive)
    text = f"  테마 파일의 내용: {{}} (파일에 적힌 날짜 {made_on})"
    for day in newest_first[1:]:
        older = store.read(_MARKET, KisMasterFile.THEME.value, day).content
        if older != archive and _unzip(older)[0] != content:
            return [text.format(f"{since}에 받은 것부터 바뀜. 그 앞에 받은 날은 {day}")]
        since = day
    return [text.format(f"처음 받은 {since}부터 바뀌지 않음")]


def _unzip(archive: bytes) -> tuple[bytes, str]:
    """압축 안의 테마 파일 내용과, 압축에 적힌 그 파일의 날짜."""
    with zipfile.ZipFile(io.BytesIO(archive)) as opened:
        info = opened.getinfo(KisMasterFile.THEME.value)
        return opened.read(info), date(*info.date_time[:3]).isoformat()


def _daily_lines(data_dir: Path, now: datetime) -> list[str]:
    today = _local_date(now)
    stored = RawDailyBarStore(data_dir).stored_days(_MARKET, _FIRST_DAILY_DAY, today)
    missing = [
        day
        for day in _open_weekdays(data_dir, _FIRST_DAILY_DAY, today)
        if day not in stored and is_raw_day_published(day, now)
    ]
    last = max(stored).isoformat() if stored else "없음"
    return [f"  받은 마지막 날(원주가): {last}", f"  빠진 날: {_days_text(missing)}"]


def _minute_lines(data_dir: Path, members: Collection[str], now: datetime) -> list[str]:
    if not members:
        return ["  빠진 날: 종목 목록을 받은 적이 없어 셀 수 없음"]
    today = _local_date(now)
    log = CollectionLog(data_dir)
    missing = []
    for day in _open_weekdays(data_dir, today - MINUTE_HISTORY, today):
        if not is_session_settled(day, now):
            continue
        records = log.read(_MARKET, day)
        if any(symbol not in records or not records[symbol].status.is_done for symbol in members):
            missing.append(day)
    return [f"  빠진 날(일부 종목만 빠진 날도 셈): {_days_text(missing)}"]


def _open_weekdays(data_dir: Path, start: date, end: date) -> list[date]:
    """저장된 지수 종가로 휴장일임을 알 수 있는 날을 뺀 평일."""
    if start > end:
        return []
    closes = IndexCloseStore(data_dir).read(_MARKET, "KOSPI", min(start, _FIRST_DAILY_DAY), end)
    first, last = min(closes, default=date.max), max(closes, default=date.min)
    days = (start + timedelta(days=offset) for offset in range((end - start).days + 1))
    return [
        day
        for day in days
        if day.weekday() < 5 and (day in closes or not first <= day <= last)
    ]


def _days_text(days: list[date]) -> str:
    if not days:
        return "없음"
    shown = ", ".join(day.isoformat() for day in days[-_SHOWN_DAYS:])
    return f"{len(days)}일. 최근: {shown}"


def _moment(moment: datetime | None) -> str:
    if moment is None:
        return "없음"
    return f"{moment.astimezone(_MARKET.timezone):%Y-%m-%d %H:%M} (한국 시각)"


def _local_date(moment: datetime) -> date:
    return moment.astimezone(_MARKET.timezone).date()
