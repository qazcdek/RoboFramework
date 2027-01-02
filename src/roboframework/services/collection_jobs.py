"""수집 서비스가 부를 수집 넷을 실제 공급원과 수집기로 만든다.

@doc: knowledge/semantic/design/Deploy.md#83-수집-하나의-실행
"""

import logging
from collections.abc import Callable, Iterable
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING

from roboframework.collector import (
    CollectionStopped,
    DailyBarCollector,
    EtfComponentCollector,
    MasterFileCollector,
    MinuteBarCollector,
)
from roboframework.collector.failures import FailureGuard
from roboframework.market import AssetClass, Instrument, InstrumentInfo, Market
from roboframework.marketdata import FailureKind, MarketDataError
from roboframework.marketdata.datagokr import DataGoKrDailyPriceSource
from roboframework.marketdata.http import STOPPED_CODE, HttpRequest, HttpResponse, stoppable_http
from roboframework.marketdata.kis import (
    EtfComponents,
    KisIndex,
    KisMarketDataSource,
    KisMasterFile,
)
from roboframework.services.collection import (
    BreakPoint,
    CollectionInterrupted,
    EveningRatesStopped,
    RetrySoon,
)
from roboframework.services.collection_settings import CollectionJob, CollectionSettings
from roboframework.services.collection_state import CollectionState, service_folder
from roboframework.services.runner import LOGGER_NAME
from roboframework.storage import (
    CollectionLog,
    EtfComponentStore,
    IndexCloseStore,
    MinuteBarStore,
    StopLog,
    StopRecord,
    StorageError,
)

if TYPE_CHECKING:
    from roboframework.services.collection_financials import DailyFinancials
    from roboframework.services.collection_flows import DailyFlows

_LOG = logging.getLogger(LOGGER_NAME)
_MARKET = Market.KR
MINUTE_HISTORY = timedelta(days=365)
# 늦게 올라오는 것으로 보고 다시 부를 기간.
_LATE_PERIOD = timedelta(days=7)
# 거래가 거의 멈추지 않는 삼성전자와 KODEX 200으로 거래일을 알아낸다.
_CALENDAR = (
    Instrument(market=_MARKET, symbol="005930", asset_class=AssetClass.STOCK),
    Instrument(market=_MARKET, symbol="069500", asset_class=AssetClass.ETF),
)
MEMBERS_STAGE = "index_members"
ETF_LIST_STAGE = "etf_list"
# 수집마다 멈춤 기록에 쓰이는 단계와 사용자에게 보일 이름.
STAGE_LABELS = {
    CollectionJob.MASTER_FILES: {
        "master_theme": "테마 파일",
        "master_sector": "업종 이름 파일",
        "master_kospi": "코스피 종목 파일",
        "master_kosdaq": "코스닥 종목 파일",
    },
    CollectionJob.ETF_COMPONENTS: {
        ETF_LIST_STAGE: "ETF 목록",
        "etf_component": "ETF 구성",
    },
    CollectionJob.DAILY_BARS: {
        "daily_raw": "일봉 원주가",
        "index_close": "KOSPI 종가",
        "kospi200_close": "코스피200 종가",
        "security_group": "증권그룹",
        "daily_adjusted": "일봉 수정주가",
        "interest_rate": "CD 91일 금리",
    },
    # 지수·수정주가·금리 단계의 멈춤은 일봉과 같은 이름이라 일봉에 나온다.
    CollectionJob.DAILY_RAW_KIS: {"daily_raw_kis": "저녁 원주가"},
    CollectionJob.MINUTE_BARS: {
        MEMBERS_STAGE: "코스피200·코스닥150 종목 목록",
        "minute_bars": "1분봉",
    },
    CollectionJob.DISCLOSURES: {
        "dart_disclosure": "공시 목록",
        "dart_corp_code": "고유번호 목록",
    },
}
# 멈춘 곳(`symbol`)이 종목이 아니라 DART의 접수번호인 단계(Data.md 20.7).
_RECEIPT_STAGE = "dart_xbrl"
_LABELS = {name: label for stages in STAGE_LABELS.values() for name, label in stages.items()} | {
    # 분기 재무(8.10)의 단계.
    "dart_financial": "분기 재무",
    "dart_company": "기업개황",
    _RECEIPT_STAGE: "정정 앞의 분기 재무",
}
_FILE_SERVER_STAGES = frozenset(
    {*STAGE_LABELS[CollectionJob.MASTER_FILES], MEMBERS_STAGE, ETF_LIST_STAGE}
)
# 사용자가 고치거나 한도가 풀려야 하는 멈춤. 아직 묻지 않은 ETF가 남아도 곧 다시 하지 않는다.
_WAIT_LONG_KINDS = frozenset({FailureKind.AUTH, FailureKind.DAILY_LIMIT, FailureKind.STORAGE})
_OTHER_NETWORK = (
    " 이 네트워크가 파일 서버를 막고 있을 수 있다."
    " 다른 네트워크(예: 휴대전화 핫스팟)에 연결하고 서비스를 다시 켠다."
)


def describe_stop(record: StopRecord) -> str:
    """멈춤 하나를 사용자가 읽을 한 줄로 쓴다.

    @doc: knowledge/semantic/design/Deploy.md#83-수집-하나의-실행
    """
    reason = record.kind if record.code is None else f"{record.kind} {record.code}"
    place = [f"날짜 {record.day}"] if record.day is not None else []
    kind = "접수번호" if record.collector == _RECEIPT_STAGE else "종목"
    place += [f"{kind} {record.symbol}"] if record.symbol is not None else []
    where = f" ({', '.join(place)})" if place else ""
    label = _LABELS.get(record.collector, record.collector)
    is_blocked = record.collector in _FILE_SERVER_STAGES and record.kind == FailureKind.TRANSIENT
    hint = _OTHER_NETWORK if is_blocked else ""
    return f"{label} 멈춤: {reason}{where}. 사용자가 할 일: {record.action}{hint}"


def build_jobs(
    settings: CollectionSettings,
    break_point: BreakPoint,
    state: CollectionState,
    *,
    http: Callable[[HttpRequest], HttpResponse] | None = None,
    clock: Callable[[], datetime] | None = None,
    kis: KisMarketDataSource | None = None,
) -> dict[CollectionJob, Callable[[], str | None]]:
    """켠 수집마다 부를 함수를 만든다. 한국투자증권 시세 객체 하나를 함께 쓴다.

    `kis`를 주면 그것을 쓴다(시세 밖 자료의 날마다 갱신과 나눠 쓰려고, 8.8). 주지 않으면 만든다.

    @doc: knowledge/semantic/design/Deploy.md#83-수집-하나의-실행
    """
    guarded_http = _guarded_http(break_point, http)
    now = clock if clock is not None else lambda: datetime.now(UTC)
    data_dir = settings.data_dir

    if kis is None:
        kis = kis_source(settings, break_point, http=http, clock=now)
    common = {"clock": now, "sleep": break_point.sleep, "on_stop": _log_stop}

    def today() -> date:
        return now().astimezone(_MARKET.timezone).date()

    def collect_master_files() -> str | None:
        result = MasterFileCollector(
            source=_SameDayFiles(kis, today), data_dir=data_dir, **common
        ).collect()
        return _late_text(result.not_ready)

    def collect_etf_components() -> str | None:
        guard = FailureGuard(collector=ETF_LIST_STAGE, stops=StopLog(data_dir), **common)
        store = EtfComponentStore(data_dir)
        source = _EtfSource(kis, guard, store, today)
        try:
            result = EtfComponentCollector(source=source, data_dir=data_dir, **common).collect()
        except CollectionStopped as stopped:
            if stopped.record.kind not in _WAIT_LONG_KINDS and _has_unasked_etfs(store, today()):
                raise RetrySoon(f"{stopped.record.collector} {stopped.reason}") from stopped
            raise
        count = len(result.remaining)
        return f"{result.day}에 받지 못한 ETF: {count}개" if count else None

    def collect_minute_bars() -> str | None:
        stops = StopLog(data_dir)
        guard = FailureGuard(collector=MEMBERS_STAGE, stops=stops, **common)
        instruments = _index_members(kis, guard, state)
        collector = MinuteBarCollector(
            source=kis,
            bars=MinuteBarStore(data_dir),
            log=CollectionLog(data_dir),
            stops=stops,
            calendar_instruments=_CALENDAR,
            **common,
        )
        end = today()
        results = collector.collect_days(instruments, end - MINUTE_HISTORY, end)
        return _late_text(
            {
                item.day.isoformat()
                for item in results
                if item.unavailable and item.day >= end - _LATE_PERIOD
            }
        )

    jobs = {
        CollectionJob.MASTER_FILES: collect_master_files,
        CollectionJob.ETF_COMPONENTS: collect_etf_components,
        CollectionJob.MINUTE_BARS: collect_minute_bars,
    }
    if settings.data_go_kr_key is not None:
        portal = DataGoKrDailyPriceSource(service_key=settings.data_go_kr_key, http=guarded_http)

        def collect_daily_bars() -> str | None:
            collector = DailyBarCollector(
                raw_source=portal, kis_source=kis, data_dir=data_dir, **common
            )
            result = collector.collect()
            end = today()
            # 빈 날이 휴장일인지 늦은 것인지는 지수 종가가 있는지로 가린다.
            closes = IndexCloseStore(data_dir).read(_MARKET, "KOSPI", end - _LATE_PERIOD, end)
            return _late_text(day.isoformat() for day in result.raw.empty if day in closes)

        def collect_evening_bars() -> str | None:
            collector = DailyBarCollector(
                raw_source=portal, kis_source=kis, data_dir=data_dir, **common
            )
            return collect_evening(collector)

        jobs[CollectionJob.DAILY_BARS] = collect_daily_bars
        jobs[CollectionJob.DAILY_RAW_KIS] = collect_evening_bars
    if settings.dart_key is not None:
        from roboframework.marketdata.dart import DartDisclosureSource

        dart = DartDisclosureSource(api_key=settings.dart_key, http=guarded_http, sleep=break_point.sleep)

        def collect_disclosure_list() -> str | None:
            return collect_disclosures_today(dart, data_dir, today(), **common)

        jobs[CollectionJob.DISCLOSURES] = collect_disclosure_list
    return {job: jobs[job] for job in settings.jobs}


def _guarded_http(
    break_point: BreakPoint, http: Callable[[HttpRequest], HttpResponse] | None
) -> Callable[[HttpRequest], HttpResponse]:
    """수집의 모든 연결이 쓰는 HTTP 함수. 보내기 전에 끊는 곳을 거치고, 종료 신호가 오면 받는 중에도 끊는다(8.4).

    자리를 내줄 때(must_yield)는 받던 답을 끝까지 받는다. 급하지 않은데 끊으면 같은 것을 다시 받아야 한다.
    """
    send = http if http is not None else stoppable_http(break_point.stop.is_set)

    def guarded(request: HttpRequest) -> HttpResponse:
        break_point.check()
        try:
            return send(request)
        except MarketDataError as error:
            if error.code != STOPPED_CODE:
                raise
            # MarketDataError로 두면 공급원과 수집기가 실패로 세고 쉬었다 다시 한다.
            raise CollectionInterrupted from None

    return guarded


def kis_source(
    settings: CollectionSettings,
    break_point: BreakPoint,
    *,
    http: Callable[[HttpRequest], HttpResponse] | None = None,
    clock: Callable[[], datetime] | None = None,
) -> KisMarketDataSource:
    """수집 서비스의 한국투자증권 시세 객체. 요청마다 끊는 곳을 거치고, 토큰은 서비스 폴더의 파일에 둔다.

    @doc: knowledge/semantic/design/Deploy.md#83-수집-하나의-실행
    """
    return KisMarketDataSource(
        app_key=settings.kis_app_key,
        app_secret=settings.kis_app_secret,
        token_path=service_folder(settings.data_dir) / "kis_token.json",
        call_interval=settings.kis_call_interval,
        http=_guarded_http(break_point, http),
        clock=clock if clock is not None else lambda: datetime.now(UTC),
    )


def build_daily_flows(
    settings: CollectionSettings,
    break_point: BreakPoint,
    state: CollectionState,
    kis: KisMarketDataSource,
    datasets: tuple[str, ...],
    *,
    telegram_dir: Path | None = None,
    clock: Callable[[], datetime] | None = None,
) -> "DailyFlows":
    """시세 밖 자료의 날마다 갱신(8.8). 수집과 같은 시세 객체(앱키, 토큰, 호출 간격)를 쓴다.

    @doc: knowledge/semantic/design/Deploy.md#88-시세-밖-자료의-날마다-갱신
    """
    from roboframework.collector.flows import FlowDataset, run_daily_flows
    from roboframework.services.collection_flows import DailyFlows

    now = clock if clock is not None else lambda: datetime.now(UTC)
    chosen = tuple(FlowDataset(name) for name in datasets)

    def run_flows() -> dict[str, object]:
        return run_daily_flows(
            data_dir=settings.data_dir, source=kis, datasets=chosen, clock=now, sleep=break_point.sleep,
            on_stop=_log_stop,
        )

    return DailyFlows(settings.data_dir, datasets, run_flows, state, settings.jobs, telegram_dir=telegram_dir,
                      clock=now)


def build_daily_financials(
    settings: CollectionSettings,
    break_point: BreakPoint,
    state: CollectionState,
    *,
    http: Callable[[HttpRequest], HttpResponse] | None = None,
    telegram_dir: Path | None = None,
    clock: Callable[[], datetime] | None = None,
) -> "DailyFinancials":
    """분기 재무의 날마다 수집(8.10). 키는 공시 수집이 읽은 것을 쓰고, 요청마다 끊는 곳을 거친다.

    @doc: knowledge/semantic/design/Deploy.md#810-분기-재무의-날마다-수집
    """
    from roboframework.collector.financials import run_daily_financials
    from roboframework.marketdata.dart import DartDisclosureSource
    from roboframework.services.collection_financials import DailyFinancials

    if settings.dart_key is None:
        raise ValueError("the daily financials need the disclosures collection and its DART key")
    key = settings.dart_key
    guarded_http = _guarded_http(break_point, http)
    now = clock if clock is not None else lambda: datetime.now(UTC)

    def collect() -> dict[str, object]:
        source = DartDisclosureSource(api_key=key, http=guarded_http, sleep=break_point.sleep)
        return run_daily_financials(
            data_dir=settings.data_dir, enabled=True, source=source, clock=now, sleep=break_point.sleep,
            on_stop=_log_stop,
        )

    return DailyFinancials(
        settings.data_dir, collect, state, settings.jobs, telegram_dir=telegram_dir, clock=now,
    )


def collect_disclosures_today(source: object, data_dir: object, day: date, **options: object) -> str | None:
    """공시: 받은 기록의 다음 날부터 어제까지 받는다. 멈추면 수집기의 멈춤을 그대로 낸다.

    @doc: knowledge/semantic/design/Deploy.md#83-수집-하나의-실행
    """
    from roboframework.collector.disclosures import DisclosureCollector

    collector = DisclosureCollector(source=source, data_dir=data_dir, **options)  # type: ignore[arg-type]
    # 받는 동안 건수가 바뀐 구간(not_ready)은 마친 것으로 보고 다음 날 잇는다(Data.md 14.5).
    collector.collect(day)
    return None


def collect_evening(collector: DailyBarCollector) -> str | None:
    """저녁 일봉: 임시 원주가, 지수 종가, 수정주가, 금리를 차례로 받는다.

    임시 원주가가 멈추면 뒤를 하지 않는다. 원주가 없이 그날의 지수 종가만 쓰면 두 날이 어긋난다.

    @doc: knowledge/semantic/design/Deploy.md#83-수집-하나의-실행
    """
    collector.collect_provisional_raw()
    first_stop: CollectionStopped | None = None
    needed_stopped = False
    # 목표에 필요한 것(지수 종가, 수정주가)이 참, 없어도 목표가 그대로인 것(CD 금리)이 거짓이다.
    steps = (
        (collector.collect_index_closes, True),
        (collector.collect_kospi200_closes, True),
        (collector.collect_adjusted, True),
        (collector.collect_interest_rates, False),
    )
    for step, needed in steps:
        try:
            step()
        except CollectionStopped as stop:
            first_stop = first_stop or stop
            needed_stopped = needed_stopped or needed
            # 공급원 전체가 막혔으면 뒤의 단계도 같은 오류를 낸다.
            if stop.record.kind in _WAIT_LONG_KINDS:
                break
    if first_stop is not None:
        if needed_stopped:
            raise first_stop
        raise EveningRatesStopped(first_stop.record) from first_stop
    return None


class _SameDayFiles:
    """요청한 날에 응답까지 온 파일만 준다. 자정을 넘긴 파일은 새 날의 것으로 너무 일찍 남는다."""

    def __init__(self, kis: KisMarketDataSource, today: Callable[[], date]) -> None:
        self._kis = kis
        self._today = today

    def download_master(self, file: KisMasterFile) -> bytes:
        asked_on = self._today()
        content = self._kis.download_master(file)
        if self._today() != asked_on:
            _LOG.warning("%s 응답이 자정을 넘겨 와서 버린다.", file)
            raise CollectionInterrupted
        return content


class _EtfSource:
    """ETF 목록을 받지 못하면 가장 최근에 받은 날의 목록을 준다. 구성은 파일 서버가 막혀도 온다."""

    def __init__(
        self,
        kis: KisMarketDataSource,
        guard: FailureGuard,
        store: EtfComponentStore,
        today: Callable[[], date],
    ) -> None:
        self._kis = kis
        self._guard = guard
        self._store = store
        self._today = today

    def get_etf_components(self, instrument: Instrument) -> EtfComponents:
        return self._kis.get_etf_components(instrument)

    def list_instruments(self, market: Market) -> tuple[InstrumentInfo, ...]:
        asked_on = self._today()
        try:
            self._guard.start()
            infos = self._guard.call(lambda: self._kis.list_instruments(market))
            self._guard.finish()
        except CollectionStopped:
            infos = self._last_list(market, asked_on)
            if not infos:
                raise
        if self._today() != asked_on:
            _LOG.warning("ETF 목록이 자정을 넘겨 와서 버린다.")
            raise CollectionInterrupted
        return infos

    def _last_list(self, market: Market, today: date) -> tuple[InstrumentInfo, ...]:
        for day in sorted(self._store.stored_days(market, date.min, today), reverse=True):
            try:
                etfs = self._store.read_etfs(market, day) or {}
            except (StorageError, OSError) as error:
                _LOG.warning("%s의 ETF 목록을 읽을 수 없다: %s", day, error)
                continue
            _LOG.warning("ETF 목록을 받지 못해 %s에 받은 %d개를 쓴다.", day, len(etfs))
            return tuple(
                InstrumentInfo(
                    instrument=Instrument(
                        market=market, symbol=symbol, asset_class=AssetClass.ETF
                    ),
                    name=name,
                )
                for symbol, name in etfs.items()
            )
        return ()


def _index_members(
    kis: KisMarketDataSource, guard: FailureGuard, state: CollectionState
) -> list[Instrument]:
    """지금 구성 종목을 받는다. 못 받으면 마지막으로 받은 목록을 쓴다."""
    try:
        guard.start()
        infos = [
            info
            for index in KisIndex
            for info in guard.call(lambda asked=index: kis.list_index_members(asked))
        ]
        guard.finish()
    except CollectionStopped:
        if not state.members:
            raise
        _LOG.warning("종목 목록을 받지 못해 마지막으로 받은 %d종목을 쓴다.", len(state.members))
    else:
        state.put_members(info.instrument.symbol for info in infos)
    return [
        Instrument(market=_MARKET, symbol=symbol, asset_class=AssetClass.STOCK)
        for symbol in state.members
    ]


def _has_unasked_etfs(store: EtfComponentStore, day: date) -> bool:
    """그날 받기로 한 ETF 가운데 아직 한 번도 묻지 않은 것이 있으면 참. 실패한 것은 물은 것이다."""
    try:
        etfs = store.read_etfs(_MARKET, day)
        return bool(etfs) and not set(etfs) <= set(store.read_day(_MARKET, day))
    except (OSError, StorageError, ValueError) as error:
        _LOG.warning("%s의 ETF 기록을 읽을 수 없다: %s", day, type(error).__name__)
        return False


def _late_text(late: Iterable[str]) -> str | None:
    names = ", ".join(sorted(late))
    return f"아직 올라오지 않음: {names}" if names else None


def _log_stop(record: StopRecord) -> None:
    _LOG.error("%s", describe_stop(record))
