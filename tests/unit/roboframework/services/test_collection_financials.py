"""분기 재무의 날마다 수집(8.10)을 가짜 시계와 가짜 공급원으로 본다. 실제 DART는 부르지 않는다.

@doc: knowledge/semantic/design/Deploy.md#810-분기-재무의-날마다-수집
"""

import shutil
import threading
from collections.abc import Callable, Mapping, Sequence
from dataclasses import replace
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from roboframework.collector.disclosures import disclosure_row
from roboframework.collector.financials import FIRST_YEAR, FinancialCollector
from roboframework.market import Market
from roboframework.marketdata.dart import DartCompany, DartCorpClass, Disclosure
from roboframework.marketdata.dart_financials import DartAccount, DartReport, DartStatement, DartStatementBasis
from roboframework.marketdata.http import HttpRequest, HttpResponse
from roboframework.services.collection import BreakPoint, CollectionInterrupted, CollectionLoop
from roboframework.services.collection_financials import (
    DART_STAGES,
    FINANCIALS_FILE,
    TRIES_PER_SLOT,
    DailyFinancials,
    dart_rest,
    fill_gap,
    financials_from_env,
    financials_status_lines,
)
from roboframework.services.collection_flows import DailyFlows, FlowsState, flows_state_file, read_flows_state
from roboframework.services.collection_jobs import build_daily_financials, describe_stop
from roboframework.services.collection_settings import CollectionJob, CollectionSettings
from roboframework.services.collection_state import CollectionState
from roboframework.services.telegram_folder import TelegramFolder
from roboframework.storage import (
    CorpCodeRow,
    CorpCodeStore,
    DisclosureDay,
    DisclosureDayLog,
    DisclosureStore,
    StopLog,
    StopRecord,
)
from roboframework.storage.financials import FinancialStateLog

KR = Market.KR
EVENING = CollectionJob.DAILY_RAW_KIS
MASTER = CollectionJob.MASTER_FILES
NOTICE = CollectionJob.DISCLOSURES
JOBS = (MASTER, EVENING)
KEY = "k" * 40
CORP, OTHER = "00000001", "00000002"
FIRST, AMENDED = "20150515000001", "20150620000002"
# 고장 난 고리를 떨어뜨리는 한도. 시험은 수집을 스무 번 넘게 부르지 않고, 한 시각에 시계를 백 번 넘게 읽지 않는다.
CALL_LIMIT = 40
READ_LIMIT = 300
DONE = {"enabled": True, "result": {"finished": True, "days": 1, "added": 3, "behind": 0, "calls": 9}}
LIMIT = {"enabled": True, "stopped": "DAILY_LIMIT 020"}


def kst(day: int, hour: int, minute: int = 0) -> datetime:
    """2026년 12월의 한국 시각. 14일이 월요일이다.

    @doc: knowledge/semantic/design/Deploy.md#810-분기-재무의-날마다-수집
    """
    return datetime(2026, 12, day, hour, minute, tzinfo=KR.timezone)


class Killed(BaseException):
    """서비스가 도중에 죽음(SIGKILL, 정전). 뒤처리 없이 끝난다.

    @doc: knowledge/semantic/design/Deploy.md#810-분기-재무의-날마다-수집
    """


class Dart:
    """채우기에 쓰는 가짜 공급원. 회사 하나의 2015년 1분기 보고서가 정정되었다.

    @doc: knowledge/semantic/design/Deploy.md#810-분기-재무의-날마다-수집
    """

    def __init__(self) -> None:
        self.calls = 0

    def list_disclosures(self, start: date, end: date, **_: object) -> tuple[Disclosure, ...]:
        """기간 안의 정기공시.

        @doc: knowledge/semantic/design/Deploy.md#810-분기-재무의-날마다-수집
        """
        self.calls += 1
        rows = [(FIRST, "분기보고서 (2015.03)"), (AMENDED, "[기재정정]분기보고서 (2015.03)")]
        days = {receipt: date(int(receipt[:4]), int(receipt[4:6]), int(receipt[6:8])) for receipt, _ in rows}
        return tuple(
            Disclosure(receipt_no=receipt, corp_code=CORP, corp_class=DartCorpClass.KOSPI, corp_name="회사",
                       stock_code="000001", report_name=name, filer_name="회사", receipt_date=days[receipt])
            for receipt, name in rows if start <= days[receipt] <= end
        )

    def get_multi_accounts(self, corps: Sequence[str], year: int, report: DartReport) -> tuple[DartAccount, ...]:
        """2015년 1분기에만 정정판의 줄이 있다.

        @doc: knowledge/semantic/design/Deploy.md#810-분기-재무의-날마다-수집
        """
        self.calls += 1
        if CORP not in corps or (year, report) != (2015, DartReport.Q1):
            return ()
        return (DartAccount(
            corp_code=CORP, stock_code="000001", receipt_no=AMENDED, receipt_no_date=date(2015, 6, 20),
            business_year=year, report=report, basis=DartStatementBasis.CONSOLIDATED,
            statement=DartStatement.INCOME_STATEMENT, account_name="매출액", current_name="당기", current_period="",
            current_amount=1, current_cumulative_amount=1, prior_name="전기", prior_period="", prior_amount=None,
            prior_cumulative_amount=None, before_prior_name="", before_prior_period="", before_prior_amount=None,
            order=1, currency="KRW"),)

    def get_xbrl_accounts(self, receipt_no: str, report: DartReport) -> tuple[()]:
        """처음 판의 파일은 없다.

        @doc: knowledge/semantic/design/Deploy.md#810-분기-재무의-날마다-수집
        """
        self.calls += 1
        return ()

    def get_company(self, corp_code: str) -> DartCompany | None:
        """둘째 회사의 개황은 없다고 답한다.

        @doc: knowledge/semantic/design/Deploy.md#810-분기-재무의-날마다-수집
        """
        self.calls += 1
        if corp_code == OTHER:
            return None
        return DartCompany(corp_code=corp_code, corp_name="회사", stock_name="회사", stock_code="000001",
                           corp_class=DartCorpClass.KOSPI, industry_code="264", fiscal_month=12, established=None)


def corp_codes(data_dir: Path, corps: Sequence[str] = (CORP, OTHER)) -> None:
    """고유번호 목록을 적는다.

    @doc: knowledge/semantic/design/Deploy.md#810-분기-재무의-날마다-수집
    """
    CorpCodeStore(data_dir).write(KR, date(2026, 12, 1), [
        CorpCodeRow(corp_code=corp, corp_name="회사", english_name=None, stock_code=corp[-6:],
                    modify_date=date(2026, 1, 1)) for corp in corps])


def filler(data_dir: Path, now: datetime | None = None) -> FinancialCollector:
    """가짜 공급원으로 채우는 진짜 수집기.

    @doc: knowledge/semantic/design/Deploy.md#810-분기-재무의-날마다-수집
    """
    moment = now if now is not None else kst(10, 10)
    return FinancialCollector(source=Dart(), data_dir=data_dir, clock=lambda: moment, sleep=lambda _: None)


def fill(data_dir: Path) -> None:
    """채우기 명령(`all`)의 차례대로 끝까지 채운다.

    @doc: knowledge/semantic/design/Deploy.md#810-분기-재무의-날마다-수집
    """
    corp_codes(data_dir)
    worker = filler(data_dir)
    for step in (worker.backfill_disclosures, worker.collect_companies, worker.backfill_accounts,
                 worker.backfill_xbrl):
        assert step().finished


class World:
    """시계와, 부른 수집의 기록. 기다리면 시계가 가고 끝 시각이 되면 멈춘다.

    @doc: knowledge/semantic/design/Deploy.md#810-분기-재무의-날마다-수집
    """

    def __init__(self, tmp_path: Path, now: datetime, *, on: bool = True, filled: bool = True) -> None:
        self.data_dir = tmp_path / "data"
        self.data_dir.mkdir()
        self.telegram_dir = tmp_path / "telegram"
        self.telegram_dir.mkdir()
        self.now = now
        self.on = on
        self.calls: list[tuple[str, datetime]] = []
        self.reports: list[Mapping[str, Any] | Exception] = []
        self.minutes = 5
        self.crashes = 0
        self._reads = (now, 0)
        if filled:
            fill(self.data_dir)

    def run(self, until: datetime, jobs: tuple[CollectionJob, ...] = JOBS, *, flows: bool = False,
            build: Callable[..., DailyFinancials] | None = None) -> None:
        """서비스를 새로 켜서 until까지 돌린다.

        @doc: knowledge/semantic/design/Deploy.md#810-분기-재무의-날마다-수집
        """
        world = self

        class Stop(threading.Event):
            def wait(self, timeout: float | None = None) -> bool:
                world.now += timedelta(seconds=timeout or 0)
                if world.now >= until:
                    self.set()
                return self.is_set()

        stop = Stop()
        break_point = BreakPoint(stop)

        def spend(name: str) -> None:
            self.calls.append((name, self.now))
            if len(self.calls) > CALL_LIMIT:
                pytest.fail(f"called {CALL_LIMIT} times; it is looping")
            for _ in range(self.minutes):
                break_point.check()
                self.now += timedelta(minutes=1)

        def collect() -> Mapping[str, Any]:
            spend("financials")
            if self.crashes:
                self.crashes -= 1
                raise Killed
            report = self.reports.pop(0) if self.reports else DONE
            if isinstance(report, Exception):
                raise report
            return report

        def run_flows() -> Mapping[str, Any]:
            spend("flows")
            return {"results": {}}

        state = CollectionState(self.data_dir)
        options = {"telegram_dir": self.telegram_dir, "clock": self.tick}
        financials = None
        if build is not None:
            financials = build(break_point, state, **options)
        elif self.on:
            financials = DailyFinancials(self.data_dir, collect, state, jobs, **options)
        extra = DailyFlows(self.data_dir, ("investor",), run_flows, state, jobs, **options) if flows else None

        def collected(job: CollectionJob) -> None:
            self.calls.append((job.value, self.now))
            if len(self.calls) > CALL_LIMIT:
                pytest.fail(f"called {CALL_LIMIT} times; it is looping")

        work = {job: lambda job=job: collected(job) for job in jobs}
        CollectionLoop(work, state, break_point, clock=self.tick, flows=extra, financials=financials).run()

    def tick(self) -> datetime:
        """시계. 시계가 가지 않은 채 끝없이 읽으면(기다리지 않고 도는 고장) 바로 떨어뜨린다.

        @doc: knowledge/semantic/design/Deploy.md#810-분기-재무의-날마다-수집
        """
        at, count = self._reads
        self._reads = (self.now, count + 1 if at == self.now else 0)
        if self._reads[1] > READ_LIMIT:
            pytest.fail(f"the clock was read {READ_LIMIT} times without waiting; it is looping")
        return self.now

    def caught_up(self, evening: datetime, master: datetime) -> None:
        """그 예정 시각들까지는 이미 마쳤다고 적는다.

        @doc: knowledge/semantic/design/Deploy.md#810-분기-재무의-날마다-수집
        """
        state = CollectionState(self.data_dir)
        state.put(EVENING, replace(state.job(EVENING), completed_slot=evening))
        state.put(MASTER, replace(state.job(MASTER), completed_slot=master))
        data = DailyFinancials(self.data_dir, lambda: DONE, state, JOBS, clock=lambda: self.now)
        if self.on:
            data._put(replace(data.state, completed_slot=evening))
        flows = DailyFlows(self.data_dir, ("investor",), lambda: DONE, state, JOBS, clock=lambda: self.now)
        flows._put(replace(flows.state, completed_slot=evening))

    def times(self, name: str) -> list[datetime]:
        """그 이름을 부른 때들.

        @doc: knowledge/semantic/design/Deploy.md#810-분기-재무의-날마다-수집
        """
        return [moment for called, moment in self.calls if called == name]


def test_setting_needs_the_disclosures() -> None:
    """비었거나 끔이면 거짓, 켬이면 참. 틀린 글과, 공시 수집(그 키)이 없는데 켠 것은 ValueError다.

    @doc: knowledge/semantic/design/Deploy.md#810-분기-재무의-날마다-수집
    """
    name = "ROBOFRAMEWORK_DAILY_FINANCIALS"
    assert [financials_from_env({name: text}, (NOTICE,)) for text in ("", " ", "off", "on")] == [
        False, False, False, True]
    assert financials_from_env({name: "off"}, ()) is False
    with pytest.raises(ValueError, match="must be on or off"):
        financials_from_env({name: "all"}, (NOTICE,))
    with pytest.raises(ValueError, match="disclosures"):
        financials_from_env({name: "on"}, (EVENING,))


def test_off_is_the_same_as_before(tmp_path: Path) -> None:
    """켠 것과 끈 것의 `state.json`이 바이트까지 같고, 끄면 상태 파일이 없다.

    @doc: knowledge/semantic/design/Deploy.md#810-분기-재무의-날마다-수집
    """
    (tmp_path / "off").mkdir()
    (tmp_path / "on").mkdir()
    off = World(tmp_path / "off", kst(14, 11), on=False)
    on = World(tmp_path / "on", kst(14, 11))
    on.minutes = 0
    for world in (off, on):
        world.caught_up(kst(11, 20, 30), kst(13, 12))
        world.run(kst(16, 12))
    state = "services/collection/state.json"
    assert (off.data_dir / state).read_bytes() == (on.data_dir / state).read_bytes()
    assert [call for call in on.calls if call[0] != "financials"] == off.calls
    assert flows_state_file(on.data_dir, FINANCIALS_FILE).exists()
    assert not flows_state_file(off.data_dir, FINANCIALS_FILE).exists()


def test_runs_after_the_evening_bars_and_the_flows(tmp_path: Path) -> None:
    """저녁 일봉, 수급, 분기 재무의 차례로 예정 시각마다 한 번이고, 다시 켜도 마친 것은 하지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#810-분기-재무의-날마다-수집
    """
    world = World(tmp_path, kst(14, 20, 29))
    world.caught_up(kst(11, 20, 30), kst(14, 12))
    world.run(kst(14, 23), flows=True)
    world.run(kst(15, 5), flows=True)
    assert [name for name, _ in world.calls] == [EVENING.value, "flows", "financials"]
    lines = financials_status_lines(world.data_dir, enabled_jobs=JOBS, now=world.now)
    assert "[분기 재무] 켬" in lines
    assert "  받은 것: 본 날 1, 더한 판 3, 늦은 판을 기다리는 보고서 0, DART 호출 9" in lines


@pytest.mark.parametrize("report", [
    LIMIT, {"enabled": True, "stopped": "TRANSIENT"}, {"enabled": True, "error": "OSError"}, RuntimeError("x"),
    {"enabled": True, "stopped": "UNKNOWN error1.html"},
    {"enabled": True, "result": {"finished": False, "calls": 5000, "refused": 0, "out_of_budget": True}},
])
def test_a_blocked_dart_waits_for_the_next_day(tmp_path: Path, report: Any) -> None:
    """하루 한도, 끊김, 오류, 잇따른 거절, 하루 몫을 다 쓴 날은 다시 켜도 그날 더 부르지 않는다. 일봉과 수급의 성공은 그대로다.

    @doc: knowledge/semantic/design/Deploy.md#810-분기-재무의-날마다-수집
    """
    world = World(tmp_path, kst(14, 20, 29))
    world.caught_up(kst(11, 20, 30), kst(14, 12))
    world.reports = [report, report]
    world.run(kst(14, 23, 30), flows=True)
    world.run(kst(15, 20), flows=True)
    assert len(world.times("financials")) == 1
    collected = CollectionState(world.data_dir).job(EVENING)
    assert collected.completed_slot == kst(14, 20, 30) and collected.problem is None
    assert read_flows_state(world.data_dir).problem is None
    state = read_flows_state(world.data_dir, FINANCIALS_FILE)
    assert state.problem is not None and state.last_success_at is None
    assert "  다시 할 때: 다음 저녁 일봉 뒤" in financials_status_lines(world.data_dir)
    # 이어서 두 번째면 알린다. 셋째 날에 되면 까닭이 지워진다.
    world.run(kst(16, 20), flows=True)
    (notice,) = [item.content["text"] for item in TelegramFolder(world.telegram_dir).outbox()]
    assert notice.startswith("[수집] 분기 재무를 2번 이어서 받지 못했다: ")
    world.run(kst(16, 23), flows=True)
    assert len(world.times("financials")) == 3
    assert read_flows_state(world.data_dir, FINANCIALS_FILE).problem is None


def test_a_cut_run_is_done_again(tmp_path: Path) -> None:
    """다른 수집이 할 때가 되어 끊긴 것은 실패가 아니다. 그것을 먼저 하고 다시 한다.

    @doc: knowledge/semantic/design/Deploy.md#810-분기-재무의-날마다-수집
    """
    world = World(tmp_path, kst(15, 11, 58))
    world.caught_up(kst(14, 20, 30), kst(14, 12))
    data = DailyFinancials(world.data_dir, lambda: DONE, CollectionState(world.data_dir), JOBS)
    data._put(replace(data.state, completed_slot=kst(11, 20, 30)))
    world.run(kst(15, 13))
    assert [name for name, _ in world.calls] == ["financials", MASTER.value, "financials"]
    assert read_flows_state(world.data_dir, FINANCIALS_FILE).failures == 0


@pytest.mark.parametrize(("result", "problem"), [
    ({"finished": False, "refused": 0, "out_of_budget": True}, "하루에 부를 만큼 불러 남음"),
    ({"finished": False, "refused": 1, "out_of_budget": True},
     "DART가 거절한 요청 1개(다음 실행이 다시 물음), 하루에 부를 만큼 불러 남음"),
    # 모르는 까닭을 호출 한도로 적지 않는다.
    ({"finished": False}, "까닭을 알 수 없이 끝나지 않음"),
])
def test_an_unfinished_result_names_its_reason(tmp_path: Path, result: dict[str, Any], problem: str) -> None:
    """호출 한도는 그 표시가 참일 때만 적고, 함께 거절된 요청은 수를 따로 적는다. 다음 예정 시각에 다시 부른다.

    @doc: knowledge/semantic/design/Deploy.md#810-분기-재무의-날마다-수집
    """
    world = World(tmp_path, kst(14, 20, 29))
    world.caught_up(kst(11, 20, 30), kst(14, 12))
    world.reports = [{"enabled": True, "result": {**DONE["result"], **result}}]
    world.run(kst(15, 20))
    state = read_flows_state(world.data_dir, FINANCIALS_FILE)
    assert state.problem == problem and state.last_success_at is None
    world.run(kst(15, 23))
    assert len(world.times("financials")) == 2
    assert read_flows_state(world.data_dir, FINANCIALS_FILE).problem is None


def test_refused_requests_fail_only_when_the_days_do_not_move(tmp_path: Path, caplog) -> None:
    """거절만 남은 날은 실패가 아니고 알리지도 않는다. 다 본 날이 사흘 넘게 그대로면 실패로 세고, 나아가면 다시 센다.

    @doc: knowledge/semantic/design/Deploy.md#810-분기-재무의-날마다-수집
    """
    world = World(tmp_path, kst(11, 20, 29))
    world.caught_up(kst(10, 20, 30), kst(11, 12))
    refused = {"enabled": True, "result": {**DONE["result"], "finished": False, "refused": 2, "out_of_budget": False}}

    def day(number: int, through: int | None = None) -> FlowsState:
        if through is not None:
            FinancialStateLog(world.data_dir).put(KR, "daily_through", date(2026, 12, through))
        world.reports = [refused]
        world.run(kst(number, 23))
        state = read_flows_state(world.data_dir, FINANCIALS_FILE)
        assert state.last_success_at is None and state.completed_slot == kst(number, 20, 30)
        return state

    # 금요일에 처음 거절되고 월요일까지는 사흘이다. 주말 탓에 실패가 되지 않는다.
    for number, through in ((11, 10), (14, None)):
        state = day(number, through)
        assert (state.problem, state.failures) == (None, 0)
    assert "요청 2개를 거절했다" in caplog.text
    assert "거절된 요청 2(다음 실행이 다시 물음)" in financials_status_lines(world.data_dir)[-1]
    state = day(15)
    assert state.failures == 1
    assert state.problem == "DART가 거절한 요청 2개(다음 실행이 다시 물음), 그 탓에 2026-12-11부터 다 본 날이 나아가지 못함"
    assert list(TelegramFolder(world.telegram_dir).outbox()) == []
    assert day(16).failures == 2
    assert len(list(TelegramFolder(world.telegram_dir).outbox())) == 1
    # 다시 나아가도 다 받은 것은 아니므로 실패 수는 그대로다.
    assert (day(17, 16).problem, day(18).failures) == (None, 2)
    world.reports = [DONE]
    world.run(kst(21, 23))
    state = read_flows_state(world.data_dir, FINANCIALS_FILE)
    assert state.last_success_at is not None and "stalled" not in state.results and "refusal" not in state.results
    assert state.failures == 0
    assert len(world.times("financials")) == 7


ERROR_PAGE = {"enabled": True, "stopped": "UNKNOWN error1.html"}


def refused(*requests: str) -> dict[str, Any]:
    """거절된 요청만 남은 결과.

    @doc: knowledge/semantic/design/Deploy.md#810-분기-재무의-날마다-수집
    """
    return {"enabled": True, "result": {**DONE["result"], "finished": False, "refused": len(requests),
                                        "refused_requests": list(requests)}}


def december(first: date, days: int, world: World, report: Callable[[date], Mapping[str, Any]],
             *, moves: bool) -> list[tuple[date, str]]:
    """평일마다 저녁에 한 번 돌리고, 알림이 간 날과 글을 돌려준다. moves면 다 본 날이 날마다 나아간다.

    @doc: knowledge/semantic/design/Deploy.md#810-분기-재무의-날마다-수집
    """
    alerts: list[tuple[date, str]] = []
    folder = TelegramFolder(world.telegram_dir)
    for day in (first + timedelta(days=n) for n in range(days)):
        if day.weekday() >= 5:
            continue
        if moves:
            FinancialStateLog(world.data_dir).put(KR, "daily_through", day - timedelta(days=1))
        world.calls.clear()
        world.reports = [report(day)]
        world.run(datetime(day.year, day.month, day.day, 23, tzinfo=KR.timezone))
        assert len(world.times("financials")) == 1
        texts = [item.content["text"] for item in folder.outbox()]
        alerts += [(day, text) for text in texts[len(alerts):]]
    return alerts


def test_a_batch_blocked_since_friday_is_told_on_tuesday(tmp_path: Path) -> None:
    """금요일에 잇따른 거절로 멈추고 다음 날부터 거절만 남으면, 실패 수가 지워지지 않아 다 본 날이 사흘을 넘긴 화요일에 알린다.

    이어지면 이레마다 한 번이다.

    @doc: knowledge/semantic/design/Deploy.md#810-분기-재무의-날마다-수집
    """
    world = World(tmp_path, kst(11, 20, 29))
    world.caught_up(kst(10, 20, 30), kst(11, 12))
    FinancialStateLog(world.data_dir).put(KR, "daily_through", date(2026, 12, 9))
    batch = refused("accounts 2026-11014 00100000~00199999 (100)")
    friday = date(2026, 12, 11)
    alerts = december(friday, 20, world, lambda day: ERROR_PAGE if day == friday else batch, moves=False)
    assert [day.day for day, _ in alerts] == [15, 22, 29]
    assert alerts[0][1] == (
        "[수집] 분기 재무: DART가 요청 1개를 거절해 다 받지 못하고 있다(주요계정 1). 2026-12-11부터 이어졌고 "
        "마지막 성공은 없다. 그 탓에 2026-12-11부터 새 보고서를 다 본 날이 나아가지 못한다. 다음 실행이 다시 묻는다. "
        "할 일은 설계 문서 Deploy.md 8.10에 있다.")


@pytest.mark.parametrize(("succeeded", "days"), [(True, [18, 25, 1]), (False, [21, 28])])
def test_only_xbrl_refused_is_told_after_a_week(tmp_path: Path, succeeded: bool, days: list[int]) -> None:
    """XBRL만 막히고 정정이 날마다 한 건이면 다 본 날은 나아간다. 마지막 성공(없으면 처음 거절된 날)에서 이레를 넘기면 알린다.

    @doc: knowledge/semantic/design/Deploy.md#810-분기-재무의-날마다-수집
    """
    world = World(tmp_path, kst(10, 20, 29))
    world.caught_up(kst(9, 20, 30), kst(10, 12))
    if succeeded:
        world.run(kst(10, 23))
    else:
        world.caught_up(kst(10, 20, 30), kst(10, 12))
        world.now = kst(11, 9)

    def report(day: date) -> dict[str, Any]:
        receipts = [f"xbrl 202612{n:02}000001" for n in range(11, 11 + (day - date(2026, 12, 11)).days + 1)]
        return refused(*receipts, "company 00000001")

    alerts = december(date(2026, 12, 11), 22, world, report, moves=True)
    assert [day.day for day, _ in alerts] == days
    count = days[0] - 10
    last = "마지막 성공은 2026-12-10이다" if succeeded else "마지막 성공은 없다"
    assert alerts[0][1] == (
        f"[수집] 분기 재무: DART가 요청 {count + 1}개를 거절해 다 받지 못하고 있다(XBRL 원본 {count}, 기업개황 1). "
        f"2026-12-11부터 이어졌고 {last}. 다음 실행이 다시 묻는다. 할 일은 설계 문서 Deploy.md 8.10에 있다.")
    state = read_flows_state(world.data_dir, FINANCIALS_FILE)
    assert (state.problem, state.failures) == (None, 0)


def test_a_new_stall_does_not_wait_for_the_week(tmp_path: Path) -> None:
    """XBRL의 거절을 알린 뒤 새 보고서의 묶음이 막히면 이레를 기다리지 않고 알린다. 다 받으면 처음부터 다시 센다.

    @doc: knowledge/semantic/design/Deploy.md#810-분기-재무의-날마다-수집
    """
    world = World(tmp_path, kst(10, 20, 29))
    world.caught_up(kst(9, 20, 30), kst(10, 12))
    world.run(kst(10, 23))
    xbrl = refused("xbrl 20261211000001")
    assert [day.day for day, _ in december(date(2026, 12, 11), 8, world, lambda _: xbrl, moves=True)] == [18]
    both = refused("xbrl 20261211000001", "accounts 2026-11014 00100000~00199999 (100)")
    # 다 본 날은 18일 저녁부터 그대로다. 22일과 23일이 실패 두 번이다.
    alerts = december(date(2026, 12, 21), 4, world, lambda _: both, moves=False)
    assert [day.day for day, _ in alerts[1:]] == [23]
    assert "2026-12-18부터 새 보고서를 다 본 날이" in alerts[1][1]
    world.reports = [DONE]
    world.run(kst(25, 23))
    assert "refusal" not in read_flows_state(world.data_dir, FINANCIALS_FILE).results


def test_a_refusal_found_at_dawn_is_told_at_seven(tmp_path: Path) -> None:
    """새벽에 끝난 실행의 알림은 07시에 간다. 보낼 함에 두지 못했으면 알린 날을 적지 않아 다음 실행이 알린다.

    @doc: knowledge/semantic/design/Deploy.md#810-분기-재무의-날마다-수집
    """
    world = World(tmp_path, kst(10, 20, 29))
    world.caught_up(kst(9, 20, 30), kst(10, 12))
    world.run(kst(10, 23))
    folder = TelegramFolder(world.telegram_dir)
    world.caught_up(kst(17, 20, 30), kst(18, 12))
    state = CollectionState(world.data_dir)
    now = kst(19, 2)
    service = DailyFinancials(world.data_dir, lambda: refused("company 00000001"), state, JOBS,
                              telegram_dir=world.telegram_dir, clock=lambda: now)
    service.run(kst(18, 20, 30))
    service.due()
    assert list(folder.outbox()) == [] and service.state.problem is None and service.state.pending_alert
    now = kst(19, 7)
    service.due()
    service.due()
    assert ["기업개황 1" in item.content["text"] for item in folder.outbox()] == [True]

    now = kst(28, 21)
    service._telegram_dir = tmp_path / "file"
    service._telegram_dir.write_text("", encoding="utf-8")
    service.run(kst(28, 20, 30))
    assert service.state.results["refusal"]["alerted_on"] == "2026-12-19"
    service._telegram_dir = world.telegram_dir
    now = kst(29, 21)
    service.run(kst(29, 20, 30))
    assert service.state.results["refusal"]["alerted_on"] == "2026-12-29"
    assert len(list(folder.outbox())) == 2


def test_a_deferred_refusal_survives_a_failed_outbox_and_restart(tmp_path: Path) -> None:
    """아침에 보낼 함을 못 쓰면, 재시작하고 다음 저녁에 다시 받아도 알림이 사라지지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#810-분기-재무의-날마다-수집
    """
    world = World(tmp_path, kst(10, 20, 29))
    world.caught_up(kst(9, 20, 30), kst(10, 12))
    world.run(kst(10, 23))
    blocked = tmp_path / "file"
    blocked.touch()
    now = kst(19, 2)

    def service(outbox: Path) -> DailyFinancials:
        return DailyFinancials(world.data_dir, lambda: refused("xbrl 20261211000001"),
                               CollectionState(world.data_dir), JOBS, telegram_dir=outbox, clock=lambda: now)

    service(blocked).run(kst(18, 20, 30))
    now = kst(19, 7)
    unavailable = service(blocked)
    unavailable.due()
    assert unavailable.state.pending_alert
    assert "alerted_on" not in unavailable.state.results["refusal"]

    now = kst(20, 21)
    recovered = service(world.telegram_dir)
    recovered.run(kst(20, 20, 30))
    service(world.telegram_dir).due()
    assert recovered.state.pending_alert is None
    assert recovered.state.results["refusal"]["alerted_on"] == "2026-12-20"
    assert ["XBRL 원본 1" in item.content["text"] for item in TelegramFolder(world.telegram_dir).outbox()] == [True]


@pytest.mark.parametrize(("reports", "problem"), [
    (["분기보고서 (2026.09)"], None),
    # 서로 다른 요청 셋이 잇따라 거절되면 수집기가 멈춘다.
    (["분기보고서 (2026.03)", "반기보고서 (2026.06)", "분기보고서 (2026.09)"], "DART 멈춤 UNKNOWN error1.html"),
])
def test_real_wiring_asks_a_blocked_dart_once(tmp_path: Path, reports: list[str], problem: str | None) -> None:
    """진짜 수집기와 연결로: DART가 302 오류 쪽을 주면 같은 요청을 되풀이하지 않고, 그날은 다시 켜도 부르지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#810-분기-재무의-날마다-수집
    """
    world = World(tmp_path, kst(14, 20, 29))
    world.caught_up(kst(11, 20, 30), kst(14, 12))
    # 채운 뒤 새로 접수된 보고서가 있다. 보고서마다 묻는 요청이 다르다.
    row = Dart().list_disclosures(date(2015, 5, 1), date(2015, 5, 31))[0]
    DisclosureStore(world.data_dir).add(KR, [
        disclosure_row(
            replace(row, receipt_no=f"2026121200000{n}", report_name=name, receipt_date=date(2026, 12, 12)), kst(13, 6)
        ) for n, name in enumerate(reports)
    ])
    DisclosureDayLog(world.data_dir).put(KR, [
        DisclosureDay(day=date(2026, 12, 13), received=1, added=1, received_at=kst(14, 6))])
    sent: list[str] = []

    def http(request: HttpRequest) -> HttpResponse:
        sent.append(request.url)
        return HttpResponse(status=302, body=b"", headers={"location": "https://opendart.fss.or.kr/error1.html"})

    settings = CollectionSettings(data_dir=world.data_dir, jobs=(*JOBS, NOTICE), kis_app_key="a", kis_app_secret="b",
                                  dart_key=KEY)

    def build(break_point: BreakPoint, state: CollectionState, **options: Any) -> DailyFinancials:
        return build_daily_financials(replace(settings, jobs=JOBS), break_point, state, http=http, **options)

    world.run(kst(14, 23), build=build)
    world.run(kst(15, 20), build=build)
    assert len(sent) == len(set(sent)) == len(reports)
    state = read_flows_state(world.data_dir, FINANCIALS_FILE)
    assert state.problem == problem and state.last_success_at is None
    if problem is None:
        assert state.results["dart"]["refused"] == 1 and not state.results["dart"].get("out_of_budget")
        assert state.results["dart"]["refused_requests"][0].startswith("accounts ")
    # 잇따른 거절로 멈춘 날도 거절이 시작된 날로 센다.
    assert state.results["stalled"]["since"] == state.results["refusal"]["since"] == "2026-12-14"
    assert KEY not in flows_state_file(world.data_dir, FINANCIALS_FILE).read_text(encoding="utf-8")
    with pytest.raises(ValueError, match="DART key"):
        build_daily_financials(replace(settings, dart_key=None), BreakPoint(threading.Event()),
                               CollectionState(world.data_dir))


@pytest.mark.parametrize("stage", DART_STAGES)
def test_any_resting_dart_stage_stops_the_call(tmp_path: Path, stage: str) -> None:
    """DART의 다른 단계가 쉬는 중이면 부르지 않는다. 쉬는 때가 지났거나 풀렸으면 부른다.

    @doc: knowledge/semantic/design/Deploy.md#810-분기-재무의-날마다-수집
    """
    record = StopRecord(collector=stage, kind="DAILY_LIMIT", code="020", action="기다린다.",
                        stopped_at=kst(14, 6), resume_at=kst(15, 0))
    StopLog(tmp_path).write(KR, record)
    text = dart_rest(tmp_path, kst(14, 20, 30))
    assert text == f"DART의 앞선 멈춤으로 2026-12-15 00:00 KST까지 쉼({stage} DAILY_LIMIT 020)"
    assert dart_rest(tmp_path, kst(15, 0)) is None


def test_an_unfinished_fill_is_named(tmp_path: Path) -> None:
    """채우기의 단계마다 남은 것을 말하고, 네 단계를 마치면 None이다. 새로 상장된 회사는 남은 것이 아니다.

    @doc: knowledge/semantic/design/Deploy.md#810-분기-재무의-날마다-수집
    """
    corp_codes(tmp_path)
    worker = filler(tmp_path)
    assert "정기공시 목록" in str(fill_gap(tmp_path))
    worker.backfill_disclosures()
    assert "주요계정" in str(fill_gap(tmp_path))
    # 채우기의 처음 돈 날은 첫 묶음을 묻기 전에 적힌다. 그것만으로 마쳤다고 보지 않는다.
    FinancialStateLog(tmp_path).put(KR, "accounts_asked_since", date(2026, 12, 10))
    assert "주요계정" in str(fill_gap(tmp_path))
    worker.backfill_accounts(last_year=FIRST_YEAR)
    assert "주요계정 2016년 Q1" in str(fill_gap(tmp_path))
    worker.backfill_accounts()
    assert "기업개황" in str(fill_gap(tmp_path))
    worker.collect_companies()
    assert "앞 판(XBRL)" in str(fill_gap(tmp_path))
    worker.backfill_xbrl()
    assert fill_gap(tmp_path) is None
    corp_codes(tmp_path, (CORP, OTHER, "00000003"))
    assert fill_gap(tmp_path) is None


def test_an_unfinished_store_is_not_asked(tmp_path: Path) -> None:
    """채우기를 마치지 않은 저장소에서는 부르지 않고 까닭을 상태와 `status`에 남긴다. 마치면 다음 저녁부터 한다.

    @doc: knowledge/semantic/design/Deploy.md#810-분기-재무의-날마다-수집
    """
    world = World(tmp_path, kst(14, 20, 29), filled=False)
    world.caught_up(kst(11, 20, 30), kst(14, 12))
    world.run(kst(15, 20))
    assert world.times("financials") == []
    assert "채우기가 끝나지 않아 하지 않음(정기공시 목록이 남음)" in "\n".join(financials_status_lines(world.data_dir))
    fill(world.data_dir)
    world.run(kst(15, 23))
    assert len(world.times("financials")) == 1


def test_a_stop_after_a_new_amendment_does_not_look_unfilled(tmp_path: Path, monkeypatch) -> None:
    """마친 적이 없어도 채운 것을 한 번 확인했으면, 날마다의 수집이 앞 판을 남기고 멈춰도 다음 날 다시 한다.

    @doc: knowledge/semantic/design/Deploy.md#810-분기-재무의-날마다-수집
    """
    world = World(tmp_path, kst(14, 20, 29))
    world.caught_up(kst(11, 20, 30), kst(14, 12))
    world.reports = [LIMIT]
    world.run(kst(15, 5))
    monkeypatch.setattr("roboframework.storage.financials.FinancialStore.xbrl_outcomes", lambda *_: {})
    assert fill_gap(world.data_dir) is not None
    world.run(kst(15, 23))
    assert len(world.times("financials")) == 2
    assert read_flows_state(world.data_dir, FINANCIALS_FILE).last_success_at is not None


def test_dying_midway_does_not_ask_forever(tmp_path: Path) -> None:
    """도중에 죽은 뒤 되풀이해 켜도 그 예정 시각에는 세 번까지만 시작하고 다음 날로 넘긴다. 다음 날은 처음부터 센다.

    @doc: knowledge/semantic/design/Deploy.md#810-분기-재무의-날마다-수집
    """
    world = World(tmp_path, kst(14, 20, 29))
    world.caught_up(kst(11, 20, 30), kst(14, 12))
    world.crashes = TRIES_PER_SLOT
    for _ in range(TRIES_PER_SLOT):
        with pytest.raises(Killed):
            world.run(kst(14, 23))
    for _ in range(3):
        world.run(kst(14, 23, 30))
    assert len(world.times("financials")) == TRIES_PER_SLOT
    problem = str(read_flows_state(world.data_dir, FINANCIALS_FILE).problem)
    assert problem == "이 예정 시각에 3번 시작했으나 도중에 죽어 끝내지 못함"
    world.run(kst(15, 23))
    assert len(world.times("financials")) == TRIES_PER_SLOT + 1
    assert read_flows_state(world.data_dir, FINANCIALS_FILE).problem is None


def test_an_interrupted_run_is_not_a_try(tmp_path: Path) -> None:
    """자리를 내주거나 종료 신호로 끊긴 것은 몇 번이든 한도에 넣지 않아, 다시 켜면 그날 이어서 받는다.

    @doc: knowledge/semantic/design/Deploy.md#810-분기-재무의-날마다-수집
    """
    counts = []

    def collect() -> Mapping[str, Any]:
        counts.append(1)
        if len(counts) <= TRIES_PER_SLOT + 2:
            raise CollectionInterrupted
        return DONE

    fill(tmp_path)
    slot = kst(14, 20, 30)

    def service() -> DailyFinancials:
        return DailyFinancials(tmp_path, collect, CollectionState(tmp_path), JOBS, clock=lambda: kst(14, 21))

    for _ in range(TRIES_PER_SLOT + 2):
        with pytest.raises(CollectionInterrupted):
            service().run(slot)
    kept = service().state
    assert kept.results["tries"] == {"slot": slot.isoformat(), "started": 5, "yielded": 5}
    assert (kept.problem, kept.failures, kept.completed_slot) == (None, 0, None)
    last = service()
    last.run(slot)
    assert len(counts) == TRIES_PER_SLOT + 3
    assert last.state.last_success_at == kst(14, 21)


def test_an_unwritable_count_is_not_a_reason_to_ask(tmp_path: Path, monkeypatch) -> None:
    """시작한 수를 적지 못하면 부르지 않는다. 적지 못한 채 되풀이해 켜면 끝없이 부르게 되기 때문이다.

    @doc: knowledge/semantic/design/Deploy.md#810-분기-재무의-날마다-수집
    """
    def full(*_: object) -> None:
        raise OSError(28, "no space")

    fill(tmp_path)
    monkeypatch.setattr("roboframework.services.collection_flows.write_json", full)
    data = DailyFinancials(tmp_path, lambda: pytest.fail("asked"), CollectionState(tmp_path), JOBS,
                           clock=lambda: kst(14, 21))
    data.run(kst(14, 20, 30))
    assert "적지 못해" in str(data.state.problem)


@pytest.mark.parametrize("seen", [True, False])
def test_a_store_filled_again_is_checked_again(tmp_path: Path, seen: bool) -> None:
    """마친 적이 있어도 분기 재무를 지우고 다시 채우는 중이면 하지 않는다. 지운 것을 그사이 보았든 못 보았든 같다.

    @doc: knowledge/semantic/design/Deploy.md#810-분기-재무의-날마다-수집
    """
    world = World(tmp_path, kst(14, 20, 29))
    world.caught_up(kst(11, 20, 30), kst(14, 12))
    world.run(kst(15, 5))
    kept = read_flows_state(world.data_dir, FINANCIALS_FILE)
    assert kept.last_success_at is not None and kept.results["filled"] == "2026-12-10"
    folder = FinancialStateLog(world.data_dir)._path(KR).parent
    shutil.rmtree(folder)
    if seen:
        world.run(kst(16, 5))
        assert "filled" not in read_flows_state(world.data_dir, FINANCIALS_FILE).results
    # 다시 채우기를 시작해 표시만 있고 나머지는 남았다. 처음 돈 날은 앞과 다르다.
    again = filler(world.data_dir, kst(15, 12))
    again.backfill_disclosures()
    again.collect_companies()
    again.backfill_accounts(last_year=FIRST_YEAR)
    world.run(kst(17, 5))
    assert len(world.times("financials")) == 1
    assert "주요계정 2016년" in str(read_flows_state(world.data_dir, FINANCIALS_FILE).problem)
    again.backfill_accounts()
    again.backfill_xbrl()
    world.run(kst(18, 5))
    assert len(world.times("financials")) == 2


def test_a_receipt_number_is_not_called_a_symbol() -> None:
    """XBRL 단계의 멈춘 곳은 접수번호로, 시세 단계는 종목으로 적는다.

    @doc: knowledge/semantic/design/Deploy.md#83-수집-하나의-실행
    """
    stop = StopRecord(collector="dart_xbrl", kind="MALFORMED", action="확인한다.", stopped_at=kst(14, 6), symbol=FIRST)
    assert describe_stop(stop) == f"정정 앞의 분기 재무 멈춤: MALFORMED (접수번호 {FIRST}). 사용자가 할 일: 확인한다."
    assert "(종목 005930)" in describe_stop(replace(stop, collector="kis_daily_raw", symbol="005930"))


def test_the_dart_key_goes_only_to_the_collection() -> None:
    """compose 파일 가운데 DART 키를 말하는 것은 수집의 것뿐이다.

    @doc: knowledge/semantic/design/Deploy.md#810-분기-재무의-날마다-수집
    """
    deploy = Path(__file__).parents[4] / "deploy"
    files = {path.name: path.read_text(encoding="utf-8") for path in deploy.glob("*.yaml")}
    names = ("DART_API_KEY", "secrets-collection", "ROBOFRAMEWORK_DAILY_FINANCIALS")
    found = {name: {file for file, text in files.items() if name in text} for name in names}
    assert found["DART_API_KEY"] == {"compose.collection.yaml", "compose.collection.secrets.yaml"}
    assert found["secrets-collection"] == {"compose.collection.secrets.yaml"}
    assert found["ROBOFRAMEWORK_DAILY_FINANCIALS"] == {"compose.collection.yaml"}
