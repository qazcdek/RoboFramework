"""수집 넷을 실제 공급원·수집기와 가짜 HTTP 서버로 돌리는 테스트. 외부를 부르지 않는다.

@doc: knowledge/semantic/design/Deploy.md#71-단위-테스트
"""

import io
import json
import logging
import threading
import urllib.parse
import zipfile
from datetime import date, datetime, timedelta
from pathlib import Path

import pytest

from roboframework.backtest import MissingMarketDataError, StoredDailyMarketData

from roboframework.collector import CollectionStopped
from roboframework.market import Market
from roboframework.marketdata import FailureKind, MarketDataError
from roboframework.marketdata.http import HttpRequest, HttpResponse
from roboframework.services.collection import BreakPoint, CollectionInterrupted, RetrySoon
from roboframework.services.collection_jobs import build_jobs
from roboframework.services.collection_settings import CollectionJob, CollectionSettings
from roboframework.services.collection_state import CollectionState
from roboframework.storage import (
    CollectionLog,
    CollectionStatus,
    EtfComponentStore,
    EtfStatus,
    IndexCloseStore,
    MasterFileStore,
    RawDailyBarStore,
)

KR = Market.KR
SECRETS = {"app": "app-key-value", "secret": "app-secret-value", "portal": "portal-key-value"}
MASTER = CollectionJob.MASTER_FILES
ETF = CollectionJob.ETF_COMPONENTS
DAILY = CollectionJob.DAILY_BARS
MINUTE = CollectionJob.MINUTE_BARS


class FakeServer:
    """한국투자증권, 파일 서버, 공공데이터포털의 응답을 흉내 낸다. 3일(금)은 휴장일이다.

    @doc: knowledge/semantic/design/Deploy.md#71-단위-테스트
    """

    def __init__(self) -> None:
        self.trading_days = [date(2020, 1, 2), date(2020, 1, 6), date(2020, 1, 7)]
        self.raw_days = {date(2020, 1, 2), date(2020, 1, 6)}
        self.paths: list[str] = []
        self.blocks_files = False
        self.broken_etf = False
        self.etfs = ["069500"]
        self.down_etfs: set[str] = set()
        self.down_kind = FailureKind.TRANSIENT

    def __call__(self, request: HttpRequest) -> HttpResponse:
        url = urllib.parse.urlsplit(request.url)
        query = dict(urllib.parse.parse_qsl(url.query))
        name = url.path.rsplit("/", 1)[-1]
        self.paths.append(name)
        if name.endswith(".zip"):
            if self.blocks_files:
                raise MarketDataError("timed out", kind=FailureKind.TRANSIENT)
            return HttpResponse(status=200, body=_archive(name.removesuffix(".zip"), self.etfs))
        return HttpResponse(status=200, body=json.dumps(self._answer(name, query)).encode())

    def count(self, name: str) -> int:
        """그 경로를 부른 횟수."""
        return self.paths.count(name)

    def _answer(self, name: str, query: dict[str, str]) -> dict[str, object]:
        if name == "tokenP":
            return {"access_token": "access-token-value", "expires_in": 86400}
        if name.startswith("get"):
            return self._raw(name, query)
        if name == "inquire-component-stock-price":
            if query["FID_INPUT_ISCD"] in self.down_etfs:
                raise MarketDataError("down", kind=self.down_kind)
            row = {
                "stck_shrn_iscd": "005930",
                "hts_kor_isnm": "삼성전자",
                "etf_cnfg_issu_rlim": "30.00",
            }
            count = "" if self.broken_etf else "201"
            return {"rt_cd": "0", "output1": {"etf_cnfg_issu_cnt": count}, "output2": [row]}
        if name == "search-stock-info":
            return {"rt_cd": "0", "output": {"scty_grp_id_cd": "ST"}}
        if name == "inquire-time-dailychartprice":
            row = {**_prices(query["FID_INPUT_DATE_1"]), "stck_prpr": "100", "cntg_vol": "5"}
            return {"rt_cd": "0", "output2": [{**row, "stck_cntg_hour": "000000"}]}
        start, end = query["FID_INPUT_DATE_1"], query["FID_INPUT_DATE_2"]
        days = [f"{day:%Y%m%d}" for day in self.trading_days]
        rows = [_prices(day) for day in days if start <= day <= end]
        return {"rt_cd": "0", "output1": {"hts_kor_isnm": "CD(91일)"}, "output2": rows}

    def _raw(self, name: str, query: dict[str, str]) -> dict[str, object]:
        day = query["basDt"]
        is_stock = name.startswith("getStock")
        row = {
            "srtnCd": "005930" if is_stock else "069500",
            "basDt": day,
            "mrktCtg": "KOSPI",
            "lstgStCnt": "10",
            "stLstgCnt": "10",
            "trqu": "5",
            **dict.fromkeys(("mkp", "hipr", "lopr", "clpr"), "100"),
        }
        rows = [row] if datetime.strptime(day, "%Y%m%d").date() in self.raw_days else []
        body = {"totalCount": str(len(rows)), "pageNo": "1", "items": {"item": rows}}
        return {"response": {"header": {"resultCode": "00"}, "body": body}}


def _prices(day: str) -> dict[str, str]:
    prices = dict.fromkeys(("stck_oprc", "stck_hgpr", "stck_lwpr", "stck_clpr"), "100")
    extra = {"flng_cls_code": "00", "prtt_rate": "0.00", "acml_vol": "5"}
    values = {"bstp_nmix_prpr": "2500", "ovrs_nmix_prpr": "1.5"}
    return {"stck_bsop_date": day, **values, **prices, **extra}


def _archive(name: str, etfs: list[str]) -> bytes:
    """구성 종목이 하나씩 든 종목 파일. 코스피에는 ETF도 있다. 나머지 파일의 내용은 아무 글이다."""
    layouts = {
        "kospi_code.mst": ("005930", 227, 18, "1"),
        "kosdaq_code.mst": ("247540", 221, 35, "Y"),
    }
    content = b"theme"
    if name in layouts:
        symbol, length, column, flag = layouts[name]
        tail = list("ST".ljust(length))
        tail[column] = flag
        content = f"{symbol:<9}{'KR7':<12}{'이름':<40}{''.join(tail)}\n".encode("cp949")
        if name == "kospi_code.mst":
            for etf in etfs:
                row = f"{etf:<9}{'KR7':<12}{'KODEX 200':<40}{'EF'.ljust(length)}\n"
                content += row.encode("cp949")
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr(name, content)
    return buffer.getvalue()


class Service:
    """켠 수집 넷과 가짜 서버, 바꿀 수 있는 시계.

    @doc: knowledge/semantic/design/Deploy.md#71-단위-테스트
    """

    def __init__(self, data_dir: Path) -> None:
        self.data_dir = data_dir
        self.server = FakeServer()
        self.now = datetime(2020, 1, 7, 21, tzinfo=KR.timezone)
        self.start()

    def start(self) -> None:
        """서비스를 새로 켠다."""
        self.break_point = BreakPoint(threading.Event())
        # 다시 시도하기 전의 기다림은 시계만 옮긴다.
        self.break_point.stop.wait = self._wait
        self.state = CollectionState(self.data_dir)
        settings = CollectionSettings(
            data_dir=self.data_dir,
            jobs=tuple(job for job in CollectionJob if job is not CollectionJob.DISCLOSURES),
            kis_app_key=SECRETS["app"],
            kis_app_secret=SECRETS["secret"],
            data_go_kr_key=SECRETS["portal"],
            kis_call_interval=timedelta(0),
        )
        self.jobs = build_jobs(
            settings, self.break_point, self.state, http=self.server, clock=lambda: self.now
        )

    def _wait(self, timeout: float | None = None) -> bool:
        self.now += timedelta(seconds=timeout or 0)
        return self.break_point.stop.is_set()


@pytest.fixture
def service(tmp_path: Path) -> Service:
    """빈 데이터 폴더로 켠 서비스.

    @doc: knowledge/semantic/design/Deploy.md#71-단위-테스트
    """
    return Service(tmp_path)


def test_all_jobs_share_one_token_and_do_not_repeat(service: Service) -> None:
    """다섯을 모두 받고, 다시 켜서 불러도 토큰과 이미 받은 시세를 다시 부르지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#83-수집-하나의-실행
    """
    assert [job() for job in service.jobs.values()] == [None] * 5

    assert service.server.count("tokenP") == 1
    raw = RawDailyBarStore(service.data_dir)
    days = raw.stored_days(KR, date(2020, 1, 1), date(2020, 1, 7))
    # 저녁 일봉이 공공데이터포털에 아직 없는 마지막 날을 임시로 더한다.
    provisional = raw.provisional_days(KR, date(2020, 1, 1), date(2020, 1, 7))
    assert days - provisional.keys() == service.server.raw_days
    assert service.state.members == ("005930", "247540")
    records = CollectionLog(service.data_dir).read(KR, date(2020, 1, 7))
    assert {symbol: item.status for symbol, item in records.items()} == dict.fromkeys(
        service.state.members, CollectionStatus.RECEIVED
    )

    service.server.paths.clear()
    service.start()
    assert [job() for job in service.jobs.values()] == [None] * 5
    for path in (
        "tokenP",
        "theme_code.mst.zip",
        "inquire-component-stock-price",
        "inquire-time-dailychartprice",
    ):
        assert service.server.count(path) == 0


def test_holiday_is_not_waited_for_but_late_prices_are(service: Service) -> None:
    """종가가 있는데 원주가가 없으면 늦은 것이고, 둘 다 없으면 휴장일이다.

    @doc: knowledge/semantic/design/Deploy.md#83-수집-하나의-실행
    """
    service.server.raw_days.remove(date(2020, 1, 6))

    assert service.jobs[DAILY]() == "아직 올라오지 않음: 2020-01-06"

    service.server.raw_days.add(date(2020, 1, 6))
    assert service.jobs[DAILY]() is None
    closes = IndexCloseStore(service.data_dir).read(KR, "KOSPI", date(2020, 1, 1), date(2020, 1, 7))
    assert date(2020, 1, 3) not in closes


def test_holiday_minute_bars_are_not_requested(service: Service) -> None:
    """거래일이 하나도 없으면 1분봉을 부르지 않고 마친다.

    @doc: knowledge/semantic/design/Deploy.md#83-수집-하나의-실행
    """
    service.server.trading_days = []

    assert service.jobs[MINUTE]() is None
    assert service.server.count("inquire-time-dailychartprice") == 0


def test_blocked_file_server_stops_only_what_needs_it(
    service: Service, caplog: pytest.LogCaptureFixture
) -> None:
    """파일 서버가 막히면 할 일을 로그에 남기고, 1분봉은 마지막 종목 목록으로 계속한다.

    @doc: knowledge/semantic/design/Deploy.md#83-수집-하나의-실행
    """
    service.server.blocks_files = True
    with pytest.raises(CollectionStopped):
        service.jobs[MASTER]()
    assert "테마 파일 멈춤: TRANSIENT" in caplog.text
    assert "핫스팟" in caplog.text
    with pytest.raises(CollectionStopped) as stopped:
        service.jobs[MINUTE]()
    assert stopped.value.record.collector == "index_members"
    assert service.jobs[DAILY]() is None

    service.state.put_members(["005930"])
    assert service.jobs[MINUTE]() is None
    assert set(CollectionLog(service.data_dir).read(KR, date(2020, 1, 6))) == {"005930"}


def test_etf_components_use_the_last_list_when_the_file_server_is_blocked(
    service: Service, caplog: pytest.LogCaptureFixture
) -> None:
    """목록을 받은 적이 없으면 멈추고, 있으면 파일 서버가 막혀도 오늘의 구성을 받는다.

    @doc: knowledge/semantic/design/Deploy.md#83-수집-하나의-실행
    """
    store = EtfComponentStore(service.data_dir)
    service.server.blocks_files = True
    with pytest.raises(CollectionStopped) as stopped:
        service.jobs[ETF]()
    assert stopped.value.record.collector == "etf_list"
    assert "ETF 목록 멈춤: TRANSIENT" in caplog.text and "핫스팟" in caplog.text

    service.server.blocks_files = False
    assert service.jobs[ETF]() is None
    service.server.blocks_files = True
    service.now += timedelta(days=1)
    assert service.jobs[ETF]() is None

    assert "2020-01-07에 받은 1개를 쓴다" in caplog.text
    assert store.read_etfs(KR, date(2020, 1, 8)) == {"069500": "KODEX 200"}
    assert store.read_day(KR, date(2020, 1, 8))["069500"].status is EtfStatus.RECEIVED


def test_etf_without_components_is_asked_again(service: Service) -> None:
    """못 받은 ETF가 남으면 그 수를 알리고, 다시 부르면 그것만 받는다.

    @doc: knowledge/semantic/design/Deploy.md#83-수집-하나의-실행
    """
    service.server.broken_etf = True
    assert service.jobs[ETF]() == "2020-01-07에 받지 못한 ETF: 1개"

    service.server.broken_etf = False
    assert service.jobs[ETF]() is None


def test_etfs_left_by_a_stop_are_received_by_the_next_run(service: Service) -> None:
    """둘이 실패해 멈추면 나머지가 남아 곧 다시 하고, 다시 부르면 실패한 것보다 먼저 받는다.

    실패한 것만 남으면 곧 다시 하지 않고 멈춤을 그대로 알린다.

    @doc: knowledge/semantic/design/Deploy.md#83-수집-하나의-실행
    """
    service.server.etfs = ["E1", "E2", "E3", "E4"]
    service.server.down_etfs = {"E1", "E2"}
    store, today = EtfComponentStore(service.data_dir), date(2020, 1, 7)

    with pytest.raises(RetrySoon) as soon:
        service.jobs[ETF]()
    assert soon.value.problem == "etf_component TRANSIENT"
    assert isinstance(soon.value.__cause__, CollectionStopped)
    assert store.pending(KR, today) == ("E1", "E2", "E3", "E4")

    with pytest.raises(CollectionStopped):
        service.jobs[ETF]()
    assert store.pending(KR, today) == ("E1", "E2")

    service.server.down_etfs = set()
    assert service.jobs[ETF]() is None


def test_stop_that_the_user_must_fix_is_not_retried_soon(service: Service) -> None:
    """묻지 않은 ETF가 남아도 키 오류처럼 사용자가 고칠 멈춤이면 곧 다시 하지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#84-순서와-실패
    """
    service.server.etfs = ["E1", "E2", "E3"]
    service.server.down_etfs = {"E1"}
    service.server.down_kind = FailureKind.AUTH

    with pytest.raises(CollectionStopped) as stopped:
        service.jobs[ETF]()

    assert stopped.value.record.kind == FailureKind.AUTH
    assert EtfComponentStore(service.data_dir).pending(KR, date(2020, 1, 7)) == ("E1", "E2", "E3")


def test_etf_list_answered_after_midnight_is_dropped(
    service: Service, monkeypatch: pytest.MonkeyPatch
) -> None:
    """자정 전에 물은 ETF 목록이 자정 뒤에 오면 새 날의 목록으로 남기지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#82-때
    """
    service.now = datetime(2020, 1, 7, 23, 59, 50, tzinfo=KR.timezone)
    answer = FakeServer.__call__

    def slow(server: FakeServer, request: HttpRequest) -> HttpResponse:
        service.now += timedelta(seconds=15)
        return answer(server, request)

    monkeypatch.setattr(FakeServer, "__call__", slow)

    with pytest.raises(CollectionInterrupted):
        service.jobs[ETF]()

    store = EtfComponentStore(service.data_dir)
    assert store.stored_days(KR, date(2020, 1, 1), date(2020, 1, 31)) == frozenset()


def test_stop_sends_no_more_requests(service: Service) -> None:
    """종료하면 요청을 보내지 않고 끊으며, 실패로 적지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#84-순서와-실패
    """
    service.break_point.stop.set()

    for job in service.jobs.values():
        with pytest.raises(CollectionInterrupted):
            job()

    assert service.server.paths == []
    assert not list(service.data_dir.rglob("collection_stop/**/*.json"))


def test_master_file_answered_after_midnight_is_dropped(
    service: Service, monkeypatch: pytest.MonkeyPatch
) -> None:
    """자정 전에 물은 파일이 자정 뒤에 오면 저장하지 않고, 그 앞에 받은 것은 남는다.

    @doc: knowledge/semantic/design/Deploy.md#82-때
    """
    service.now = datetime(2020, 1, 7, 23, 59, 50, tzinfo=KR.timezone)
    answer = FakeServer.__call__

    def slow_sector(server: FakeServer, request: HttpRequest) -> HttpResponse:
        if "idxcode" in request.url:
            service.now += timedelta(seconds=15)
        return answer(server, request)

    monkeypatch.setattr(FakeServer, "__call__", slow_sector)

    with pytest.raises(CollectionInterrupted):
        service.jobs[MASTER]()

    files = [path.name for path in service.data_dir.rglob("*.zip")]
    assert files == ["theme_code.mst.zip"]
    assert service.server.count("kospi_code.mst.zip") == 0
    stored = MasterFileStore(service.data_dir).read(KR, "theme_code.mst", date(2020, 1, 7))
    assert stored is not None


def test_stop_in_the_middle_keeps_finished_files(service: Service) -> None:
    """받다가 종료해도 그때까지 받은 파일은 읽을 수 있고 쓰다 만 파일이 없다.

    @doc: knowledge/semantic/design/Deploy.md#84-순서와-실패
    """
    service.break_point.must_yield = lambda: service.server.count("idxcode.mst.zip") > 0

    with pytest.raises(CollectionInterrupted):
        service.jobs[MASTER]()

    store = MasterFileStore(service.data_dir)
    assert store.read(KR, "theme_code.mst", date(2020, 1, 7)) is not None
    assert not list(service.data_dir.rglob("*.tmp"))


def test_keys_stay_out_of_logs_and_files(
    service: Service, caplog: pytest.LogCaptureFixture
) -> None:
    """키는 로그와 어떤 파일에도 없고, 토큰은 토큰 파일에만 있다.

    @doc: knowledge/semantic/design/Deploy.md#85-상태-파일과-잠금
    """
    caplog.set_level(logging.DEBUG)
    for job in service.jobs.values():
        job()

    files = {path.name: path.read_bytes() for path in service.data_dir.rglob("*") if path.is_file()}
    for secret in SECRETS.values():
        assert secret not in caplog.text
        assert not any(secret.encode() in content for content in files.values())
    assert "access-token-value" not in caplog.text
    holders = [name for name, content in files.items() if b"access-token-value" in content]
    assert holders == ["kis_token.json"]


def test_evening_bars_let_the_next_morning_read_the_settled_day(service: Service) -> None:
    """일봉만으로는 장이 끝난 날의 원주가가 없어 그날까지 읽지 못하고, 저녁 일봉 뒤에는 읽는다.

    @doc: knowledge/semantic/design/Deploy.md#83-수집-하나의-실행
    """
    settled = date(2020, 1, 7)
    assert settled not in service.server.raw_days
    assert service.jobs[DAILY]() is None
    closes = IndexCloseStore(service.data_dir).read(KR, "KOSPI", settled, settled)
    assert settled in closes
    assert StoredDailyMarketData(service.data_dir, end=settled).trading_days()[-1] < settled

    assert service.jobs[CollectionJob.DAILY_RAW_KIS]() is None

    data = StoredDailyMarketData(service.data_dir, end=settled)
    assert data.trading_days()[-1] == settled
    provisional = RawDailyBarStore(service.data_dir).provisional_days(KR, settled, settled)
    assert set(provisional) == {settled}


def test_evening_bars_stop_before_the_index_when_the_raw_prices_stop(service: Service) -> None:
    """임시 원주가가 멈추면 그날의 지수 종가를 받지 않고 멈춤을 낸다.

    @doc: knowledge/semantic/design/Deploy.md#83-수집-하나의-실행
    """
    assert service.jobs[DAILY]() is None
    service.server.paths.clear()
    original = service.server._answer

    def broken(name: str, query: dict[str, str]) -> dict[str, object]:
        if name == "inquire-daily-itemchartprice":
            raise MarketDataError("down", kind=FailureKind.AUTH)
        return original(name, query)

    service.server._answer = broken  # type: ignore[method-assign]

    with pytest.raises(CollectionStopped) as stopped:
        service.jobs[CollectionJob.DAILY_RAW_KIS]()

    assert stopped.value.record.collector == "daily_raw_kis"
    assert service.server.count("inquire-daily-indexchartprice") == 0


class FakeDart:
    """공시를 주는 가짜 DART 공급원. limit_until 전에는 한도 오류를 낸다.

    @doc: knowledge/semantic/design/Deploy.md#71-단위-테스트
    """

    def __init__(self) -> None:
        self.calls = 0
        self.asked: list[tuple[date, date]] = []
        self.limited = True

    def list_disclosures(self, start: date, end: date) -> tuple:
        from roboframework.marketdata.dart import DartLimitError

        self.calls += 1
        if self.limited:
            raise DartLimitError("limit", status=200, code="020", kind=FailureKind.DAILY_LIMIT)
        self.asked.append((start, end))
        return ()

    def get_corp_codes(self) -> tuple:
        self.calls += 1
        return ()


def test_disclosures_stop_at_the_limit_and_continue_the_next_day(tmp_path: Path) -> None:
    """한도에 걸리면 멈추고 그날은 DART를 다시 부르지 않으며, 다음 날 멈춘 구간부터 어제까지 잇는다.

    @doc: knowledge/semantic/design/Deploy.md#83-수집-하나의-실행
    """
    from roboframework.services.collection_jobs import collect_disclosures_today

    source = FakeDart()
    moment = [datetime(2027, 1, 5, 6, tzinfo=Market.KR.timezone)]
    options = {"clock": lambda: moment[0], "sleep": lambda _: None, "first_day": date(2027, 1, 1), "corp_code_every": None}

    with pytest.raises(CollectionStopped):
        collect_disclosures_today(source, tmp_path, date(2027, 1, 5), **options)
    assert source.calls == 1

    source.limited = False
    moment[0] = datetime(2027, 1, 5, 8, tzinfo=Market.KR.timezone)
    with pytest.raises(CollectionStopped):
        collect_disclosures_today(source, tmp_path, date(2027, 1, 5), **options)
    assert source.calls == 1

    moment[0] = datetime(2027, 1, 6, 6, tzinfo=Market.KR.timezone)
    assert collect_disclosures_today(source, tmp_path, date(2027, 1, 6), **options) is None
    assert source.asked == [(date(2027, 1, 1), date(2027, 1, 5))]
