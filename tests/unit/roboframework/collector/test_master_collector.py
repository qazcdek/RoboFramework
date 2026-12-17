"""테마·업종 원본 수집기 테스트. 공급원은 가짜다.

@doc: knowledge/semantic/design/Data.md#113-수집기
"""

import errno
import io
import zipfile
from collections.abc import Callable
from datetime import date, datetime, timedelta
from pathlib import Path

import pytest

from roboframework.collector import CollectionStopped, MasterCollection, MasterFileCollector
from roboframework.market import Market
from roboframework.marketdata import FailureKind, MarketDataError
from roboframework.marketdata.http import HttpRequest, HttpResponse
from roboframework.marketdata.kis import KisMarketDataSource, KisMasterFile
from roboframework.storage import MasterFileStore, StopLog, StopRecord

KR = Market.KR
THEME, SECTOR = KisMasterFile.THEME, KisMasterFile.SECTOR
KOSPI, KOSDAQ = KisMasterFile.KOSPI, KisMasterFile.KOSDAQ
ALL = (THEME, SECTOR, KOSPI, KOSDAQ)
# 목요일 저녁.
NOW = datetime(2026, 12, 17, 20, 40, tzinfo=KR.timezone)
TODAY = NOW.date()


class Setup:
    """가짜 공급원과 시계, 그 위의 수집기.

    @doc: knowledge/semantic/design/Data.md#10-테스트
    """

    def __init__(self, root: Path) -> None:
        self.root = root
        self.now = NOW
        self.asked: list[KisMasterFile] = []
        self.failures: dict[KisMasterFile, MarketDataError] = {}
        self.on_download: Callable[[], None] = lambda: None
        self.waits: list[float] = []
        self.notified: list[StopRecord] = []
        self.store = MasterFileStore(root)

    def download_master(self, file: KisMasterFile) -> bytes:
        """서버가 준 바이트를 흉내 낸다."""
        self.asked.append(file)
        self.on_download()
        if file in self.failures:
            raise self.failures[file]
        return self.content(file)

    def content(self, file: KisMasterFile) -> bytes:
        return f"{file.value} {self.now.date()}".encode()

    def build(self) -> MasterFileCollector:
        return MasterFileCollector(
            source=self,
            data_dir=self.root,
            clock=lambda: self.now,
            sleep=self.waits.append,
            on_stop=self.notified.append,
        )

    def stop(self) -> StopRecord:
        with pytest.raises(CollectionStopped) as caught:
            self.build().collect()
        return caught.value.record

    def has(self, file: KisMasterFile, day: date) -> bool:
        return self.store.read(KR, file.value, day) is not None


@pytest.fixture
def setup(tmp_path: Path) -> Setup:
    """@doc: knowledge/semantic/design/Data.md#10-테스트"""
    return Setup(tmp_path)


def failure(kind: FailureKind) -> MarketDataError:
    """@doc: knowledge/semantic/design/Data.md#10-테스트"""
    return MarketDataError("failed", kind=kind)


def test_each_day_is_received_once(setup: Setup) -> None:
    """@doc: knowledge/semantic/design/Data.md#113-수집기"""
    assert setup.build().collect() == MasterCollection(collected=ALL)
    stored = setup.store.read(KR, THEME.value, TODAY)
    assert (stored.content, stored.received_at) == (b"theme_code.mst 2026-12-17", NOW)
    setup.now += timedelta(hours=1)
    assert setup.build().collect() == MasterCollection(kept=ALL)
    assert setup.asked == list(ALL)
    assert setup.store.read(KR, THEME.value, TODAY).received_at == NOW
    setup.now = NOW + timedelta(days=1)
    assert setup.build().collect() == MasterCollection(collected=ALL)
    assert setup.has(KOSDAQ, TODAY + timedelta(days=1))


@pytest.mark.parametrize(
    ("kind", "calls"),
    [
        (FailureKind.TRANSIENT, 3),
        (FailureKind.UNKNOWN, 3),
        (FailureKind.RATE_LIMIT, 3),
        (FailureKind.AUTH, 1),
        (FailureKind.MALFORMED, 1),
        (FailureKind.INSTRUMENT, 1),
    ],
)
def test_one_failure_does_not_block_the_others(setup: Setup, kind: FailureKind, calls: int) -> None:
    """@doc: knowledge/semantic/design/Data.md#114-실패"""
    setup.failures = {THEME: failure(kind)}
    record = setup.stop()
    assert (record.collector, record.kind, record.day) == ("master_theme", kind.value, TODAY)
    assert setup.asked == [THEME] * calls + [SECTOR, KOSPI, KOSDAQ]
    assert len(setup.waits) == calls - 1
    assert setup.notified == [record]
    assert [setup.has(file, TODAY) for file in ALL] == [False, True, True, True]
    # 같은 날 다시 하면 없는 것만 받고 멈춤이 풀린다.
    setup.failures, setup.asked = {}, []
    assert setup.build().collect() == MasterCollection(
        collected=(THEME,), kept=(SECTOR, KOSPI, KOSDAQ)
    )
    assert setup.asked == [THEME]
    assert not StopLog(setup.root).read(KR, "master_theme").is_open


def test_every_stopped_file_is_recorded(setup: Setup) -> None:
    """@doc: knowledge/semantic/design/Data.md#114-실패"""
    setup.failures = {file: failure(FailureKind.TRANSIENT) for file in (SECTOR, KOSDAQ)}
    assert setup.stop().collector == "master_sector"
    stopped = [record.collector for record in StopLog(setup.root).read_all(KR)]
    assert stopped == ["master_kosdaq", "master_sector"]
    assert setup.has(THEME, TODAY) and setup.has(KOSPI, TODAY)


def test_not_ready_is_not_a_failure(setup: Setup) -> None:
    """@doc: knowledge/semantic/design/Data.md#113-수집기"""
    setup.failures = {SECTOR: failure(FailureKind.NOT_READY)}
    assert setup.build().collect() == MasterCollection(
        collected=(THEME, KOSPI, KOSDAQ), not_ready=(SECTOR,)
    )
    assert setup.notified == []


def test_daily_limit_waits_for_the_next_day(setup: Setup) -> None:
    """@doc: knowledge/semantic/design/Data.md#114-실패"""
    setup.failures = {THEME: failure(FailureKind.DAILY_LIMIT)}
    setup.stop()
    setup.failures, setup.asked = {}, []
    assert setup.stop().kind == FailureKind.DAILY_LIMIT
    assert setup.asked == []
    setup.now += timedelta(days=1)
    assert setup.build().collect().collected == ALL


def test_damaged_file_of_today_is_reported_not_replaced(setup: Setup) -> None:
    """@doc: knowledge/semantic/design/Data.md#113-수집기"""
    setup.build().collect()
    path = setup.root / "marketdata/master_file/KR/2026/2026-12-17/theme_code.mst.zip"
    path.write_bytes(b"broken")
    (path.parent / "idxcode.mst.zip").unlink()
    setup.asked = []
    record = setup.stop()
    assert (record.collector, record.kind) == ("master_theme", FailureKind.STORAGE)
    assert path.read_bytes() == b"broken"
    assert setup.asked == [SECTOR]
    path.unlink()
    assert setup.build().collect().collected == (THEME,)
    assert not StopLog(setup.root).read(KR, "master_theme").is_open


def test_write_failure_of_one_file_keeps_the_others(
    setup: Setup, monkeypatch: pytest.MonkeyPatch
) -> None:
    """@doc: knowledge/semantic/design/Data.md#114-실패"""
    original = MasterFileStore.write

    def write(
        store: MasterFileStore, market: Market, name: str, content: bytes, received_at: datetime
    ) -> date:
        if name == KOSPI.value:
            raise OSError(errno.ENOSPC, "no space")
        return original(store, market, name, content, received_at)

    monkeypatch.setattr(MasterFileStore, "write", write)
    record = setup.stop()
    assert (record.collector, record.code) == ("master_kospi", "ENOSPC")
    assert [setup.has(file, TODAY) for file in ALL] == [True, True, False, True]


def test_file_received_after_midnight_belongs_to_the_new_day(setup: Setup) -> None:
    """@doc: knowledge/semantic/design/Data.md#113-수집기"""
    setup.build().collect()
    friday, saturday = TODAY + timedelta(days=1), TODAY + timedelta(days=2)
    midnight = datetime(2026, 12, 19, tzinfo=KR.timezone)
    setup.now = midnight - timedelta(seconds=1)

    def pass_midnight() -> None:
        setup.now = midnight

    setup.on_download = pass_midnight
    assert setup.build().collect().collected == ALL
    assert not setup.has(THEME, friday) and setup.has(THEME, saturday)
    assert setup.store.read(KR, THEME.value, saturday).received_at == midnight
    assert setup.build().collect() == MasterCollection(
        kept=ALL, missed={file: (friday,) for file in ALL}
    )


def test_missed_days_are_reported_without_stopping(
    setup: Setup, caplog: pytest.LogCaptureFixture
) -> None:
    """@doc: knowledge/semantic/design/Data.md#113-수집기"""
    setup.failures = {THEME: failure(FailureKind.MALFORMED)}
    setup.stop()
    setup.failures = {}
    # 금요일과 월요일을 빠뜨리고 화요일에 다시 실행한다. 주말은 넣지 않는다.
    setup.now = NOW + timedelta(days=5)
    friday, monday = date(2026, 12, 18), date(2026, 12, 21)
    collector = setup.build()
    with caplog.at_level("WARNING"):
        result = collector.collect()
    assert result.collected == ALL
    # 테마는 저장한 적이 없어 언제부터 빠졌는지 실행만으로는 모른다.
    assert result.missed == {file: (friday, monday) for file in (SECTOR, KOSPI, KOSDAQ)}
    assert "idxcode.mst was not received" in caplog.text
    setup.asked = []
    found = collector.find_missed(TODAY, date(2026, 12, 31))
    assert found[THEME] == (TODAY, friday, monday)
    assert found[SECTOR] == (friday, monday)
    assert setup.asked == []
    with pytest.raises(ValueError):
        collector.find_missed(monday, friday)


def test_other_stages_do_not_block_it(setup: Setup) -> None:
    """@doc: knowledge/semantic/design/Data.md#114-실패"""
    stops = StopLog(setup.root)
    for name in ("daily_raw", "minute_bars"):
        limit = StopRecord(
            collector=name,
            kind=FailureKind.DAILY_LIMIT.value,
            action="기다린다.",
            stopped_at=NOW,
            resume_at=NOW + timedelta(hours=4),
        )
        stops.write(KR, limit)
    assert setup.build().collect().collected == ALL
    assert stops.read(KR, "daily_raw").is_open


def test_kis_archive_is_stored_unchanged(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/Data.md#113-수집기"""
    served: dict[str, bytes] = {}

    def http(request: HttpRequest) -> HttpResponse:
        name = request.url.rsplit("/", 1)[1]
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
            archive.writestr(name.removesuffix(".zip"), "001반도체\r\n".encode("cp949"))
        served[name] = buffer.getvalue()
        return HttpResponse(status=200, body=served[name])

    source = KisMarketDataSource(
        app_key="key", app_secret="secret", token_path=tmp_path / "token.json", http=http
    )
    collector = MasterFileCollector(source=source, data_dir=tmp_path, clock=lambda: NOW)
    assert collector.collect().collected == ALL
    store = MasterFileStore(tmp_path)
    for file in ALL:
        assert store.read(KR, file.value, TODAY).content == served[f"{file.value}.zip"]


def test_copied_folder_does_not_block_today(setup: Setup) -> None:
    """@doc: knowledge/semantic/design/Data.md#113-수집기"""
    copied = setup.root / "marketdata/master_file/KR/2026/2026-12-16 copy"
    copied.mkdir(parents=True)
    (copied / "theme_code.mst.zip").write_bytes(b"copy")
    assert setup.build().collect() == MasterCollection(collected=ALL)


def test_search_for_missed_days_never_blocks_today(
    setup: Setup, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """@doc: knowledge/semantic/design/Data.md#113-수집기"""

    def fail(*_: object) -> frozenset[date]:
        raise RuntimeError("unexpected")

    monkeypatch.setattr(MasterFileStore, "stored_days", fail)
    assert setup.build().collect() == MasterCollection(collected=ALL)
    assert "cannot look for missed days" in caplog.text
    assert setup.notified == []


def test_broken_stop_record_does_not_block_today(setup: Setup) -> None:
    """@doc: knowledge/semantic/design/Data.md#114-실패"""
    path = setup.root / "marketdata/collection_stop/KR/master_theme.json"
    path.parent.mkdir(parents=True)
    path.write_text("{", encoding="utf-8")
    record = setup.stop()
    assert (record.collector, record.kind) == ("master_theme", FailureKind.STORAGE)
    assert setup.notified == [record]
    assert all(setup.has(file, TODAY) for file in ALL)
    assert not StopLog(setup.root).read(KR, "master_theme").is_open
    assert setup.build().collect() == MasterCollection(kept=ALL)


def test_stopped_file_does_not_hide_the_daily_limit_of_a_later_file(setup: Setup) -> None:
    """@doc: knowledge/semantic/design/Data.md#114-실패"""
    setup.failures = {KOSPI: failure(FailureKind.DAILY_LIMIT)}
    setup.stop()
    setup.failures, setup.asked = {THEME: failure(FailureKind.MALFORMED)}, []
    (setup.root / "marketdata/master_file/KR/2026/2026-12-17/theme_code.mst.zip").unlink()
    assert setup.stop().collector == "master_theme"
    assert setup.asked == [THEME]
    assert StopLog(setup.root).read(KR, "master_kospi").is_open


def test_stopped_file_does_not_keep_the_stop_of_a_later_file_open(setup: Setup) -> None:
    """@doc: knowledge/semantic/design/Data.md#114-실패"""
    setup.failures = {KOSPI: failure(FailureKind.MALFORMED)}
    setup.stop()
    setup.now += timedelta(days=1)
    setup.failures = {THEME: failure(FailureKind.MALFORMED)}
    assert setup.stop().collector == "master_theme"
    assert setup.has(KOSPI, setup.now.date())
    assert not StopLog(setup.root).read(KR, "master_kospi").is_open


def test_every_broken_stop_record_is_reported_in_one_run(setup: Setup) -> None:
    """@doc: knowledge/semantic/design/Data.md#114-실패"""
    folder = setup.root / "marketdata/collection_stop/KR"
    folder.mkdir(parents=True)
    for name in ("master_theme", "master_kospi"):
        (folder / f"{name}.json").write_text("{", encoding="utf-8")
    assert setup.stop().collector == "master_theme"
    assert [item.collector for item in setup.notified] == ["master_theme", "master_kospi"]
    assert setup.build().collect() == MasterCollection(kept=ALL)
