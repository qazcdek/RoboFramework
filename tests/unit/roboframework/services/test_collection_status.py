"""수집 상태 보기의 단위 테스트.

@doc: knowledge/semantic/design/Deploy.md#71-단위-테스트
"""

import io
import zipfile
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path

from roboframework.market import Market
from roboframework.marketdata.kis import KisMasterFile
from roboframework.services.collection_settings import CollectionJob
from roboframework.services.collection_state import CollectionState, DataFolderLock, JobState
from roboframework.services.collection_status import describe_status
from roboframework.storage import (
    CollectionLog,
    CollectionRecord,
    CollectionStatus,
    EtfComponentStore,
    EtfSnapshot,
    IndexCloseStore,
    MasterFileStore,
    StopLog,
    StopRecord,
)

KR = Market.KR


def _kst(day: int, hour: int) -> datetime:
    return datetime(2026, 12, day, hour, tzinfo=KR.timezone)


def _archive(content: bytes, packed_day: int) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        info = zipfile.ZipInfo("theme_code.mst", (2026, 12, packed_day, 0, 0, 0))
        archive.writestr(info, content)
    return buffer.getvalue()


def _section(text: str, title: str) -> str:
    return text.split(f"[{title}]")[1].split("\n\n")[0]


def _put_closes(data_dir: Path, *days: int) -> None:
    closes = {date(2026, 12, day): Decimal(2500) for day in days}
    IndexCloseStore(data_dir).update(KR, "KOSPI", closes)


def test_empty_folder(tmp_path: Path) -> None:
    """아무것도 받지 않았어도 글을 만든다.

    @doc: knowledge/semantic/design/Deploy.md#86-상태-보기
    """
    text = describe_status(tmp_path, [CollectionJob.MASTER_FILES], _kst(17, 13))

    assert "수집 서비스: 꺼져 있음" in text
    assert "[테마·업종 파일] 켬" in text and "[1분봉] 끔" in text
    assert "마지막 성공: 없음" in text
    assert "아직 받은 적이 없음" in text


def test_master_files_show_missing_days_and_theme_change(tmp_path: Path) -> None:
    """휴장일을 뺀 빠진 날과, 압축만 달라진 날을 뺀 테마의 바뀐 날을 적는다.

    @doc: knowledge/semantic/design/Deploy.md#86-상태-보기
    """
    store = MasterFileStore(tmp_path)
    # 9일(수)은 빠졌고 11일(금)은 휴장일이다. 10일에 내용이, 14일에 압축만 바뀌었다.
    themes = {8: b"old", 10: b"new", 14: b"new", 15: b"new"}
    for day, content in themes.items():
        for file in KisMasterFile:
            store.write(KR, file.value, _archive(content, day), _kst(day, 12))
    _put_closes(tmp_path, 8, 9, 10, 14, 15)

    section = _section(
        describe_status(tmp_path, list(CollectionJob), _kst(16, 9)), "테마·업종 파일"
    )

    assert "모두 받은 마지막 날: 2026-12-15" in section
    assert "2026-12-10에 받은 것부터 바뀜. 그 앞에 받은 날은 2026-12-08" in section
    assert "파일에 적힌 날짜 2026-12-15" in section
    assert "빠진 날(되살릴 수 없음): 1일. 최근: 2026-12-09" in section
    assert "오늘 아직 받지 않음: theme_code.mst" in section


def test_days_since_first_attempt_count_as_missing(tmp_path: Path) -> None:
    """한 번도 받지 못했어도 처음 시도한 날부터 빠진 날로 센다.

    @doc: knowledge/semantic/design/Deploy.md#86-상태-보기
    """
    CollectionState(tmp_path).put(
        CollectionJob.MASTER_FILES,
        JobState(
            first_attempt_at=_kst(14, 12),
            last_attempt_at=_kst(15, 12),
            problem="master_theme TRANSIENT",
            retry_at=_kst(15, 14),
        ),
    )

    text = describe_status(tmp_path, list(CollectionJob), _kst(16, 9))

    assert "2일. 최근: 2026-12-14, 2026-12-15" in text
    assert "마지막 시도: 2026-12-15 12:00 (한국 시각), master_theme TRANSIENT" in text


def test_etf_components_show_lost_and_partial_days(tmp_path: Path) -> None:
    """시작하지 못한 날은 빠진 날로, 일부만 받은 날은 못 받은 수와 함께 적는다.

    @doc: knowledge/semantic/design/Deploy.md#86-상태-보기
    """
    store = EtfComponentStore(tmp_path)
    for day, answered in ((14, ("E1", "E2")), (16, ("E1",)), (17, ("E1", "E2"))):
        store.start_day(KR, date(2026, 12, day), {"E1": "하나", "E2": "둘"})
        snapshot = EtfSnapshot(received_at=_kst(day, 12), component_count=3)
        store.add(KR, date(2026, 12, day), dict.fromkeys(answered, snapshot))

    section = _section(describe_status(tmp_path, list(CollectionJob), _kst(17, 13)), "ETF 구성")

    assert "받은 마지막 날: 2026-12-17" in section
    assert "오늘: 받음 0개, 목록이 안 옴 2개, 남음 0개" in section
    assert "일부 ETF를 못 받은 날: 2026-12-16 1개" in section
    assert "빠진 날(되살릴 수 없음): 1일. 최근: 2026-12-15" in section


def test_open_stop_tells_what_to_do(tmp_path: Path) -> None:
    """풀리지 않은 멈춤은 할 일과 함께 적고, 파일 서버가 막혔으면 다른 네트워크를 권한다.

    @doc: knowledge/semantic/design/Deploy.md#86-상태-보기
    """
    stops = StopLog(tmp_path)
    for collector, kind, resolved in (
        ("master_theme", "TRANSIENT", None),
        ("daily_raw", "AUTH", None),
        ("index_close", "TRANSIENT", _kst(17, 9)),
    ):
        stops.write(
            KR,
            StopRecord(
                collector=collector,
                kind=kind,
                action="확인한다.",
                stopped_at=_kst(16, 12),
                resolved_at=resolved,
            ),
        )

    with DataFolderLock(tmp_path):
        text = describe_status(tmp_path, list(CollectionJob), _kst(17, 13))

    assert "수집 서비스: 켜져 있음" in text
    assert "핫스팟" in _section(text, "테마·업종 파일")
    daily = _section(text, "일봉")
    assert "일봉 원주가 멈춤: AUTH. 사용자가 할 일: 확인한다." in daily
    assert "핫스팟" not in daily and "KOSPI 종가" not in daily


def test_kospi200_close_stop_is_shown_under_daily_bars(tmp_path: Path) -> None:
    """일봉의 코스피200 종가 단계가 멈추면 일봉 아래에 그 이름과 할 일로 보인다.

    @doc: knowledge/semantic/design/Deploy.md#86-상태-보기
    """
    StopLog(tmp_path).write(
        KR,
        StopRecord(
            collector="kospi200_close",
            kind="TRANSIENT",
            action="확인한다.",
            stopped_at=_kst(16, 13),
        ),
    )

    text = describe_status(tmp_path, list(CollectionJob), _kst(17, 13))

    daily = _section(text, "일봉")
    assert "코스피200 종가 멈춤: TRANSIENT. 사용자가 할 일: 확인한다." in daily
    assert "kospi200_close" not in daily


def test_minute_days_need_every_member(tmp_path: Path) -> None:
    """구성 종목 하나라도 받지 못한 날은 빠진 날이고, 장이 끝나지 않은 오늘은 세지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#86-상태-보기
    """
    CollectionState(tmp_path).put_members(["005930", "000660"])
    _put_closes(tmp_path, 14, 15, 16)
    log = CollectionLog(tmp_path)
    done = CollectionRecord(status=CollectionStatus.EMPTY, collected_at=_kst(16, 21))
    for day, symbols in ((14, ("005930", "000660")), (15, ("005930",)), (16, ("005930", "000660"))):
        log.update(KR, date(2026, 12, day), {symbol: done for symbol in symbols})

    section = _section(describe_status(tmp_path, list(CollectionJob), _kst(17, 13)), "1분봉")

    assert section.rstrip().endswith("2026-12-15")


def test_broken_file_does_not_hide_the_rest(tmp_path: Path) -> None:
    """한 수집의 파일이 깨졌으면 경로를 적고 나머지를 계속 적는다.

    @doc: knowledge/semantic/design/Deploy.md#86-상태-보기
    """
    folder = tmp_path / "marketdata" / "collection_stop" / "KR"
    folder.mkdir(parents=True)
    (folder / "daily_raw.json").write_text("{")

    text = describe_status(tmp_path, list(CollectionJob), _kst(17, 13))

    assert "daily_raw.json" in _section(text, "일봉")
    assert "받은 마지막 날(원주가): 없음" in text
    assert "셀 수 없음" in _section(text, "1분봉")
