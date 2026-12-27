"""DART 분기 재무의 채우기(공시 목록, 주요계정, 앞 판의 XBRL, 기업개황), 날마다의 수집, 명령.

@doc: knowledge/semantic/design/Data.md#20-dart-분기-재무
"""

import argparse
import json
import logging
import os
import sys
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, fields
from datetime import UTC, date, datetime, timedelta
from itertools import batched
from pathlib import Path
from typing import Any, Protocol

import pyarrow.compute as pc

from roboframework.collector.disclosures import DISCLOSURE_FIRST_DAY, disclosure_row
from roboframework.collector.failures import (
    DART_ERROR_PAGE,
    CollectionStopped,
    FailureGuard,
    failure_reason,
)
from roboframework.market import Market
from roboframework.marketdata import FailureKind, MarketDataError
from roboframework.marketdata.dart import DartDisclosureType
from roboframework.marketdata.dart_financials import DartReport
from roboframework.storage import (
    CallCountLog,
    CorpCodeStore,
    DisclosureDayLog,
    DisclosureStore,
    FailureLog,
    FailureRecord,
    RawDailyBarStore,
    StopLog,
    StopRecord,
)
from roboframework.storage.financials import (
    PERIODIC_REPORT_PATTERN,
    AccountEdition,
    CompanyProfile,
    CompanyStore,
    FinancialAskLog,
    FinancialEdition,
    FinancialStateLog,
    FinancialStore,
    ReportEdition,
    ReportGroup,
    XbrlEdition,
    available_at,
    newest_is_missing,
    next_trading_day,
    parse_report_name,
    period_end_of,
    period_fits,
    receipt_day,
    report_editions,
    report_kind,
    xbrl_comparable,
)

_LOG = logging.getLogger(__name__)
_MARKET = Market.KR

# 재무를 받는 첫 사업연도. 공급원이 2015년부터 준다.
# @doc: knowledge/semantic/design/Data.md#207-채우기와-날마다의-수집
FIRST_YEAR = 2015
# 정기보고서를 가리려고 공시 목록을 채우는 첫날.
# @doc: knowledge/semantic/design/Data.md#204-처음-판과-정정판
DISCLOSURE_BACKFILL_FIRST_DAY = date(2015, 1, 1)
# 한 번의 실행이 쓰는 DART 호출의 기본 한도. 하루 한도(약 2만)에서 날마다의 공시 수집 몫을 남긴다.
# @doc: knowledge/semantic/design/Data.md#207-채우기와-날마다의-수집
DEFAULT_MAX_CALLS = 15_000
# 없음으로 적힌 회사를 다시 묻는 간격.
# @doc: knowledge/semantic/design/Data.md#203-저장
MISSING_RECHECK_DAYS = 30
# 기간의 끝에서 이만큼 지난 뒤에 물어 없음이면 굳은 없음으로 보고 다시 묻지 않는다.
# @doc: knowledge/semantic/design/Data.md#203-저장
MISSING_SETTLE_DAYS = 120
# 기업개황을 다시 받는 간격.
# @doc: knowledge/semantic/design/Data.md#206-기업개황
COMPANY_REFRESH_DAYS = 30
# 날마다의 수집이 하루에 새로 받는 기업개황의 한도. 채운 날이 같은 약 4,000곳이 한 날에 몰리지 않게 나눈다.
# @doc: knowledge/semantic/design/Data.md#206-기업개황
COMPANY_DAILY_REFRESH = 300
# 날마다의 수집을 켜는 값의 이름. 처음 값은 끔이다.
# @doc: knowledge/semantic/design/Data.md#207-채우기와-날마다의-수집
FINANCIAL_SETTING = "ROBOFRAMEWORK_DAILY_FINANCIALS"

# 정기공시만 채운 마지막 날을 FinancialStateLog에 적는 이름.
# @doc: knowledge/semantic/design/Data.md#204-처음-판과-정정판
REGULAR_DISCLOSURES_MARK = "regular_disclosures_through"

# 정기공시 채우기의 고정된 끝날. 14절의 수집이 2020-01-02부터 모든 공시를 받는다.
# @doc: knowledge/semantic/design/Data.md#204-처음-판과-정정판
REGULAR_DISCLOSURES_LAST_DAY = DISCLOSURE_FIRST_DAY - timedelta(days=1)
# 주요계정 채우기가 처음 돈 날을 적는 이름. 첫 날마다의 수집이 그날부터 공시 목록을 본다.
# @doc: knowledge/semantic/design/Data.md#207-채우기와-날마다의-수집
ACCOUNTS_SINCE_MARK = "accounts_asked_since"
# 공시 목록에 더 늦은 판이 있는데 저장되지 않은 보고서를 다시 묻는 날 수(접수일부터).
# @doc: knowledge/semantic/design/Data.md#207-채우기와-날마다의-수집
BEHIND_RETRY_DAYS = 14
# 전에도 거절된 요청이 하루에 또 거절되는 수의 위 끝(단계마다). 정말 막힌 날 요청이 느는 것을 막는다.
# @doc: knowledge/semantic/design/Data.md#207-채우기와-날마다의-수집
REFUSED_RETRY_LIMIT = 20

_REGULAR = DartDisclosureType.REGULAR
_REPORTS = (DartReport.Q1, DartReport.HALF, DartReport.Q3, DartReport.ANNUAL)
_BATCH = 100
_MAX_DAYS = 90
_FIRST_DAILY_LOOKBACK = 7
_ACCOUNT_GUARD = "dart_financial"
_COMPANY_GUARD = "dart_company"
_XBRL_GUARD = "dart_xbrl"
# 기업개황이 이만큼 잇따라 실패하면 회사 탓이 아니라고 보고 그 실행에서 더 묻지 않는다.
_COMPANY_FAILURES = 3
_NO_PROFILE = "no profile"
# 두 날을 멈추게 해 이제 지나가는 접수번호의 까닭 앞에 붙인다.
_DEFERRED = "deferred "
_ON = frozenset({"1", "on", "true", "yes"})
_OFF = frozenset({"", "0", "off", "false", "no"})
_EXIT_FINISHED = 0
_EXIT_STOPPED = 1
_EXIT_UNABLE = 2
_EXIT_BUDGET = 3
_EXIT_REFUSED = 4


class FinancialSource(Protocol):
    """DART 공시 목록, 주요계정, XBRL, 기업개황을 주는 공급원(Connectors.md 6.5~6.8).

    @doc: knowledge/semantic/design/Data.md#207-채우기와-날마다의-수집
    """

    @property
    def calls(self) -> int:
        """지금까지 보낸 HTTP 요청 수."""
        ...

    def list_disclosures(
        self, start: date, end: date, *, disclosure_type: DartDisclosureType | None = None
    ) -> Sequence[Any]:
        """접수일이 start~end인 공시. disclosure_type을 주면 그 유형만(정정 보고서 포함)."""
        ...

    def get_multi_accounts(
        self, corp_codes: Sequence[str], business_year: int, report: DartReport
    ) -> Sequence[Any]:
        """회사 1~100곳의 주요계정."""
        ...

    def get_xbrl_accounts(self, receipt_no: str, report: DartReport) -> Sequence[Any]:
        """접수번호 하나의 XBRL 일곱 계정."""
        ...

    def get_company(self, corp_code: str) -> Any:
        """기업개황."""
        ...


@dataclass(frozen=True, slots=True, kw_only=True)
class FinancialResult:
    """한 단계를 한 번 돈 결과.

    @doc: knowledge/semantic/design/Data.md#207-채우기와-날마다의-수집
    """

    step: str
    finished: bool = True
    calls: int = 0
    asked: int = 0
    added: int = 0
    rows: int = 0
    absent: int = 0
    same_receipt: int = 0
    differed: int = 0
    duplicates: int = 0
    missing: int = 0
    rejected: int = 0
    unknown_receipts: int = 0
    days: int = 0
    behind: int = 0
    dates_filled: int = 0
    odd_periods: int = 0
    companies: int = 0
    relabelled: int = 0
    companies_failed: int = 0
    deferred: int = 0
    refused: int = 0
    refused_requests: tuple[str, ...] = ()
    out_of_budget: bool = False

    def summary(self) -> dict[str, object]:
        """한 줄 JSON에 넣을 값. step, finished, calls 밖의 0인 칸은 뺀다."""
        values = {item.name: getattr(self, item.name) for item in fields(self)}
        return {
            name: value
            for name, value in values.items()
            if value or name in ("step", "finished", "calls")
        }


class _Counts:
    def __init__(self) -> None:
        names = {item.name for item in fields(FinancialResult)}
        names -= {"step", "finished", "calls", "refused_requests", "out_of_budget"}
        self.values = dict.fromkeys(names, 0)
        self.refused_requests: list[str] = []
        # 이번 단계에서 거절된 주요계정 묶음. 같은 요청을 되풀이하지 않는다.
        self.refused_batches: set[tuple[int, str, tuple[str, ...]]] = set()

    def add(self, **values: int) -> None:
        for name, value in values.items():
            self.values[name] += value

    def refuse(self, error: MarketDataError, request: str) -> None:
        """거절된 요청 하나를 못 받은 것으로 적는다. 거절이 아니면 그 예외를 낸다."""
        if error.code != DART_ERROR_PAGE:
            raise error
        _LOG.warning("dart refused %s; the next run asks again", request)
        self.refuse_all([request])

    def refuse_all(self, requests: Sequence[str]) -> None:
        self.add(refused=len(requests))
        self.refused_requests.extend(requests)


class _Budget(Exception):
    """이번 실행의 호출 한도에 이르렀다."""


def _may_be_receipt(stop: CollectionStopped) -> bool:
    """멈춤이 접수번호 하나의 탓일 수 있는지. 틀린 파일(MALFORMED)은 멈추지 않고 거절로 적는다.

    DART_ERROR_PAGE의 멈춤은 여러 요청이 잇따라 거절된 것이라 하나의 탓이 아니다.
    """
    return stop.record.code != DART_ERROR_PAGE and stop.record.kind in (
        FailureKind.TRANSIENT,
        FailureKind.UNKNOWN,
    )


def financials_setting(text: str | None) -> bool:
    """켜는 값의 글을 참·거짓으로. 없거나 빈 글이면 끔이다.

    @doc: knowledge/semantic/design/Data.md#207-채우기와-날마다의-수집
    """
    value = "" if text is None else text.strip().lower()
    if value in _OFF:
        return False
    if value in _ON:
        return True
    raise ValueError(f"{FINANCIAL_SETTING} must be on or off, got {text!r}")


def financial_universe(data_dir: str | os.PathLike[str]) -> tuple[str, ...]:
    """물을 회사의 고유번호.

    가장 늦게 받은 고유번호 목록에서 종목코드가 있는 회사와, 저장된 공시 목록에서 종목코드를 달고
    정기보고서를 낸 회사(지금은 폐지된 회사)를 합친다.

    @doc: knowledge/semantic/design/Data.md#207-채우기와-날마다의-수집
    """
    latest = CorpCodeStore(data_dir).latest(_MARKET)
    if latest is None:
        raise ValueError("no DART corp code list is stored; run the disclosure collector first")
    corps = {row.corp_code for row in latest[1] if row.stock_code is not None}
    store = DisclosureStore(data_dir)
    for row in store.read(
        _MARKET, DISCLOSURE_BACKFILL_FIRST_DAY, date.max, name_pattern=PERIODIC_REPORT_PATTERN
    ):
        if row.stock_code is not None and parse_report_name(row.report_name) is not None:
            corps.add(row.corp_code)
    return tuple(sorted(corps))


class FinancialCollector:
    """DART 분기 재무를 채우고, 날마다 새로 접수된 정기보고서의 회사만 다시 묻는다.

    @doc: knowledge/semantic/design/Data.md#207-채우기와-날마다의-수집
    """

    def __init__(
        self,
        *,
        source: FinancialSource,
        data_dir: str | os.PathLike[str],
        clock: Callable[[], datetime] | None = None,
        sleep: Callable[[float], None] | None = None,
        on_stop: Callable[[StopRecord], None] | None = None,
        max_calls: int = DEFAULT_MAX_CALLS,
        first_year: int = FIRST_YEAR,
    ) -> None:
        if max_calls < 1:
            raise ValueError(f"max_calls must be at least 1, got {max_calls}")
        self._source = source
        self._data_dir = data_dir
        self._clock = clock if clock is not None else lambda: datetime.now(UTC)
        self._sleep = sleep
        self._on_stop = on_stop
        self._max_calls = max_calls
        self._first_year = first_year
        self._start_calls = source.calls
        self._store = FinancialStore(data_dir)
        self._asks = FinancialAskLog(data_dir)
        self._state = FinancialStateLog(data_dir)
        self._companies = CompanyStore(data_dir)
        self._disclosures = DisclosureStore(data_dir)
        self._day_log = DisclosureDayLog(data_dir)
        self._index: dict[str, ReportEdition] | None = None
        self._trading_days: list[date] | None = None
        self._guards: dict[str, FailureGuard] = {}
        self._failures = FailureLog(data_dir)
        self._stops = StopLog(data_dir)
        self._call_counts = CallCountLog(data_dir)

    @property
    def calls(self) -> int:
        """이 수집기를 만든 뒤 보낸 DART 호출 수."""
        return self._source.calls - self._start_calls

    def backfill_disclosures(
        self, first_day: date = DISCLOSURE_BACKFILL_FIRST_DAY
    ) -> FinancialResult:
        """정기공시만 first_day부터 REGULAR_DISCLOSURES_LAST_DAY(14절 수집의 첫날 앞날)까지 채운다.

        끝날은 고정이라 몇 번을 멈춰도 다음 실행이 채운 날의 다음 날부터 끝날까지 잇는다. 거른 목록이라
        공시 목록의 받은 기록(14절)에는 적지 않고, 어디까지 채웠는지를 REGULAR_DISCLOSURES_MARK에 적는다.
        """
        guard = self._guard("dart_disclosure_backfill")
        counts = _Counts()

        def work() -> None:
            end = REGULAR_DISCLOSURES_LAST_DAY
            mark = guard.storage(lambda: self._state.read(_MARKET)).get(REGULAR_DISCLOSURES_MARK)
            start = first_day if mark is None else max(first_day, mark + timedelta(days=1))
            days = [start + timedelta(days=n) for n in range((end - start).days + 1)]
            self._index = None
            for chunk in _chunks(days):
                self._list_chunk(guard, chunk, counts)
            self._index = None
            counts.add(dates_filled=self._fill_dates(guard))

        return self._run("disclosures", guard, counts, work)

    def backfill_accounts(self, last_year: int | None = None) -> FinancialResult:
        """사업연도 first_year~last_year × 보고서 넷을 회사 100곳씩 묻는다.

        물은 회사는 다시 묻지 않는다. 없음은 MISSING_RECHECK_DAYS마다, 기간의 끝에서
        MISSING_SETTLE_DAYS가 지난 뒤에 한 번 물을 때까지 다시 묻는다.
        """
        guard = self._guard(_ACCOUNT_GUARD)
        counts = _Counts()

        def work() -> None:
            universe = financial_universe(self._data_dir)
            now = self._clock()
            today = self._today()
            state = guard.storage(lambda: self._state.read(_MARKET))
            if ACCOUNTS_SINCE_MARK not in state:
                guard.storage(lambda: self._state.put(_MARKET, ACCOUNTS_SINCE_MARK, today))
            counts.add(dates_filled=self._fill_dates(guard))
            fiscal = self._fiscal_months(guard)
            final = today.year if last_year is None else last_year
            requests: list[tuple[int, str, Sequence[str]]] = []
            for year in range(self._first_year, final + 1):
                for report in _REPORTS:
                    asked = guard.storage(
                        lambda year=year, report=report: self._asks.read(
                            _MARKET, year, report.value
                        )
                    )
                    wanted = []
                    for corp in universe:
                        period_end = period_end_of(year, report.value, fiscal.get(corp, 12))
                        if period_end >= today:
                            continue
                        settled = _start_of(period_end + timedelta(days=MISSING_SETTLE_DAYS))
                        if corp not in asked or (
                            not asked[corp][1]
                            and asked[corp][0] < settled
                            and now - asked[corp][0] >= timedelta(days=MISSING_RECHECK_DAYS)
                        ):
                            wanted.append(corp)
                    requests.append((year, report.value, wanted))
            self._ask_batches(guard, requests, counts)
            self._ask_behind(guard, counts)
            self._ask_relabelled(guard, counts)

        return self._run("accounts", guard, counts, work)

    def backfill_xbrl(self) -> FinancialResult:
        """정정판이 저장된 보고서마다 그 앞의 판(처음 판과 사이의 판)을 XBRL로 받는다.

        앞의 판이 이미 주요계정으로 저장되어 있거나 전에 XBRL을 물었으면 묻지 않는다. 전에
        멈추게 한 접수번호는 맨 뒤에 묻고, 두 날을 멈추게 한 것이 또 막히면 멈추지 않고 마친다.
        """
        guard = self._guard(_XBRL_GUARD)
        counts = _Counts()

        def work() -> None:
            stored = guard.storage(lambda: self._store.receipts(_MARKET))
            done = set(guard.storage(lambda: self._store.xbrl_outcomes(_MARKET)))
            index = self._editions(guard)
            groups: dict[tuple[str, str, int, int], list[ReportEdition]] = {}
            for edition in index.values():
                groups.setdefault(edition.group, []).append(edition)
            wanted: dict[str, tuple[ReportEdition, str, int, str]] = {}
            for receipt in sorted(stored):
                edition = index.get(receipt)
                if edition is None:
                    counts.add(unknown_receipts=1)
                    continue
                if not edition.amended:
                    continue
                corp, year, report = stored[receipt]
                earlier = sorted(
                    (item for item in groups[edition.group] if item.sequence < edition.sequence),
                    key=lambda item: item.sequence,
                )
                for item in earlier:
                    if item.receipt_no not in done and item.receipt_no not in stored:
                        wanted.setdefault(item.receipt_no, (item, corp, year, report))
            known = guard.storage(lambda: self._failures.read(_MARKET, _XBRL_GUARD))
            midnight = _start_of(self._today())
            for receipt in guard.in_turn(wanted, lambda receipt: receipt):
                item, corp, year, report = wanted[receipt]
                record = known.get(receipt)
                was_deferred = record is not None and record.reason.startswith(_DEFERRED)
                # 멈추는 날은 모두 알린다. 지나가는 접수번호만 같은 까닭을 다시 알리지 않는다.
                refused = _refused_reason(record)
                if self._is_refused_enough(guard, _XBRL_GUARD, refused):
                    counts.refuse_all([f"xbrl {receipt}"])
                    continue
                reason = record.reason.removeprefix(_DEFERRED) if was_deferred else refused
                try:
                    self._ask_xbrl(guard, item, corp, year, report, counts, known=reason)
                except MarketDataError as error:
                    counts.refuse(error, f"xbrl {receipt}")
                    self._count_refused(guard, _XBRL_GUARD, refused)
                except CollectionStopped as stop:
                    if not _may_be_receipt(stop):
                        raise
                    # 앞선 날에도 이 접수번호에서 멈췄으면(그 뒤로 성공했으면 기록이 없다) 다음부터 지나간다.
                    is_second = record is not None and record.failed_at < midnight
                    mark = _DEFERRED if was_deferred or is_second else ""
                    failed = FailureRecord(failed_at=self._clock(), reason=mark + stop.reason)
                    guard.storage(
                        lambda receipt=receipt, failed=failed: self._failures.put(
                            _MARKET, _XBRL_GUARD, receipt, failed
                        )
                    )
                    if not was_deferred:
                        raise
                    # 실패한 적이 없는 것은 모두 물었다. 정말 막힌 것일 수 있으니 이날은 더 묻지 않는다.
                    counts.add(deferred=1)
                    return

        return self._run("xbrl", guard, counts, work)

    def collect_companies(self) -> FinancialResult:
        """기업개황이 없거나 COMPANY_REFRESH_DAYS보다 오래된 회사의 것을 받는다.

        회사 하나의 실패는 적고 지나간다. 처음 실패하는 회사가 섞여 잇따라 실패하면 멈춘다.
        """
        guard = self._guard(_COMPANY_GUARD)
        counts = _Counts()

        def work() -> None:
            universe = financial_universe(self._data_dir)
            seen = guard.storage(lambda: self._companies.confirmed(_MARKET))
            limit = self._clock() - timedelta(days=COMPANY_REFRESH_DAYS)
            wanted = [corp for corp in universe if corp not in seen or seen[corp] <= limit]
            stop = self._ask_companies(guard, wanted, counts)
            if stop is not None:
                raise stop

        return self._run("companies", guard, counts, work)

    def daily(self) -> FinancialResult:
        """새로 접수된 정기보고서의 회사만 주요계정을 묻고, 정정이면 앞의 판을 XBRL로 받는다.

        기업개황을 모르는 회사는 개황을 먼저 받는다. 끝에 오래된 개황을 COMPANY_DAILY_REFRESH곳까지
        새로 받고, 결산월이 바뀐 회사의 보고서를 다시 묻는다.
        """
        guard = self._guard(_ACCOUNT_GUARD)
        counts = _Counts()

        def work() -> None:
            last_listed = guard.storage(lambda: self._day_log.last_day(_MARKET))
            if last_listed is None:
                return
            end = min(self._today() - timedelta(days=1), last_listed)
            state = guard.storage(lambda: self._state.read(_MARKET))
            mark = state.get("daily_through")
            if mark is not None:
                start = mark + timedelta(days=1)
            elif ACCOUNTS_SINCE_MARK in state:
                # 채우기가 처음 물은 날부터 본다. 그 사이에 접수된 보고서를 놓치지 않는다.
                start = min(state[ACCOUNTS_SINCE_MARK], end)
            else:
                start = end - timedelta(days=_FIRST_DAILY_LOOKBACK - 1)
            if start > end:
                return
            rows = guard.storage(
                lambda: self._disclosures.read(
                    _MARKET, start, end, name_pattern=PERIODIC_REPORT_PATTERN
                )
            )
            reports = report_editions(rows)
            self._learn_companies({item.corp_code for item in reports.values()}, counts)
            fiscal = self._fiscal_months(guard)
            wanted: dict[tuple[int, str], set[str]] = {}
            for item in reports.values():
                code = report_kind(item.kind, item.period_month, fiscal.get(item.corp_code, 12))
                if code is None:
                    # 끝달이 결산월과 맞지 않아 어느 보고서인지 모른다(한 해에 결산이 두 번인 회사 등).
                    counts.add(odd_periods=1)
                    continue
                # 사업연도는 그 보고서의 기간이 끝나는 해다.
                if self._first_year <= item.period_year <= self._today().year:
                    wanted.setdefault((item.period_year, code), set()).add(item.corp_code)
            self._ask_batches(
                guard, [(*key, sorted(corps)) for key, corps in sorted(wanted.items())], counts
            )
            has_refused = bool(counts.refused_batches)
            counts.add(days=(end - start).days + 1)
            self._index = None
            counts.add(dates_filled=self._fill_dates(guard))
            self._ask_behind(guard, counts)
            # 앞 실행이나 companies 단계에서 결산월을 새로 안 회사. 아래의 새로 받기가 멈춰도 묻게 앞에 둔다.
            self._ask_relabelled(guard, counts)
            xbrl = self.backfill_xbrl()
            counts.add(missing=xbrl.missing, rejected=xbrl.rejected, deferred=xbrl.deferred)
            counts.refuse_all(xbrl.refused_requests)
            if xbrl.out_of_budget:
                raise _Budget
            if not has_refused:
                # 거절된 묶음이 있으면 다음 실행이 같은 날들을 다시 본다. 나머지는 저장한 것만으로 다시 묻는다.
                guard.storage(lambda: self._state.put(_MARKET, "daily_through", end))
            if self._refresh_companies(counts):
                self._ask_relabelled(guard, counts)

        return self._run("daily", guard, counts, work)

    def _ask_company(
        self, guard: FailureGuard, corp: str, counts: _Counts, known: str | None
    ) -> None:
        self._budget()
        company = guard.call(
            lambda: self._source.get_company(corp), key=corp, known=known, refusable=True
        )
        counts.add(asked=1)
        if company is None:
            counts.add(absent=1)
            # 없다는 답도 적어 다음 차례를 뒤로 돌린다. 앞에 남으면 날마다 하루 몫을 쓴다.
            record = FailureRecord(failed_at=self._clock(), reason=_NO_PROFILE)
            guard.storage(lambda: self._failures.put(_MARKET, _COMPANY_GUARD, corp, record))
            return

        def store() -> int:
            profile = CompanyProfile(
                corp_code=company.corp_code,
                corp_name=company.corp_name,
                stock_code=company.stock_code,
                corp_class=company.corp_class.name,
                industry_code=company.industry_code,
                fiscal_month=company.fiscal_month,
                established=company.established,
            )
            return self._companies.record(_MARKET, [profile], self._clock())

        counts.add(added=guard.storage(store, key=corp, known=known))

    def _learn_companies(self, corps: Iterable[str], counts: _Counts) -> None:
        """기업개황이 없는 회사의 것을 받는다. 끝내 모르는 회사는 결산월을 12월로 본다."""
        guard = self._guard(_COMPANY_GUARD)
        seen = guard.storage(lambda: self._companies.confirmed(_MARKET))
        self._ask_daily_companies(guard, sorted(set(corps) - set(seen)), None, counts)

    def _refresh_companies(self, counts: _Counts) -> bool:
        """개황이 없는 회사와 COMPANY_REFRESH_DAYS보다 오래된 회사의 것을 하루 몫만 받는다.

        없다고 답한 회사는 COMPANY_REFRESH_DAYS가 지나야 다시 묻는다.
        """
        guard = self._guard(_COMPANY_GUARD)
        seen = guard.storage(lambda: self._companies.confirmed(_MARKET))
        limit = self._clock() - timedelta(days=COMPANY_REFRESH_DAYS)
        old = sorted((moment, corp) for corp, moment in seen.items() if moment <= limit)
        known = guard.storage(lambda: self._failures.read(_MARKET, _COMPANY_GUARD))
        midnight = _start_of(self._today())
        # 오늘 이미 물어 실패한 회사(새 보고서를 낸 회사)와 얼마 전에 없다고 온 회사는 묻지 않는다.
        rested = {
            corp
            for corp, record in known.items()
            if record.failed_at >= midnight
            or (record.reason == _NO_PROFILE and record.failed_at > limit)
        }
        try:
            universe = financial_universe(self._data_dir)
        except ValueError:
            # 고유번호 목록이 아직 없으면 이미 아는 회사만 새로 받는다.
            universe = ()
        missing = [corp for corp in universe if corp not in seen]
        corps = [corp for corp in (*missing, *(corp for _, corp in old)) if corp not in rested]
        self._ask_daily_companies(guard, corps, COMPANY_DAILY_REFRESH, counts)
        return bool(corps)

    def _ask_daily_companies(
        self, guard: FailureGuard, corps: Sequence[str], limit: int | None, counts: _Counts
    ) -> None:
        # 날마다의 수집의 결과에서 asked, added는 주요계정의 것이다. 개황은 물은 수만 따로 센다.
        own = _Counts()
        try:
            self._ask_companies(guard, corps, own, limit)
        finally:
            counts.add(
                companies=own.values["asked"], companies_failed=own.values["companies_failed"]
            )
            counts.refuse_all(own.refused_requests)
        guard.finish()

    def _ask_companies(
        self,
        guard: FailureGuard,
        corps: Sequence[str],
        counts: _Counts,
        limit: int | None = None,
    ) -> CollectionStopped | None:
        """개황을 limit곳까지 묻는다. 전에 실패했거나 없던 회사는 뒤에 묻고, 회사 탓일 수 있는 실패는 지나간다.

        _COMPANY_FAILURES번 잇따라 실패하면 그만두고, 그 가운데 처음 실패한 회사가 있으면 그 멈춤을
        돌려준다. 늘 실패하는 회사만 뒤에 모인 것이면 None이다.
        """
        known = guard.storage(lambda: self._failures.read(_MARKET, _COMPANY_GUARD))
        streak: list[str] = []
        for corp in guard.in_turn(corps, lambda corp: corp)[:limit]:
            refused = _refused_reason(known.get(corp))
            if self._is_refused_enough(guard, _COMPANY_GUARD, refused):
                counts.refuse_all([f"company {corp}"])
                counts.add(companies_failed=1)
                continue
            try:
                reason = known[corp].reason if corp in known else None
                self._ask_company(guard, corp, counts, reason)
            except MarketDataError as error:
                counts.refuse(error, f"company {corp}")
                counts.add(companies_failed=1)
                self._count_refused(guard, _COMPANY_GUARD, refused)
            except CollectionStopped as stop:
                # 거절의 멈춤은 가드가 서로 다른 회사의 잇따른 거절을 이미 센 것이다.
                if not stop.may_be_item or stop.record.code == DART_ERROR_PAGE:
                    raise
                counts.add(companies_failed=1)
                streak.append(corp)
                if len(streak) >= _COMPANY_FAILURES:
                    return stop if any(item not in known for item in streak) else None
            else:
                streak.clear()
        return None

    def _ask_relabelled(self, guard: FailureGuard, counts: _Counts) -> None:
        """결산월을 새로 안 회사의 보고서 가운데 그 뒤로 묻지 않았고 저장되지 않은 것을 묻는다.

        앞의 결산월로는 어느 보고서인지 몰라 건너뛰었거나 다른 보고서로 물은 것이다. 한 번도 묻지 않은
        보고서는 채우기가 처음 돈 날부터 접수된 것만 묻는다. 그 앞의 것은 채우기의 몫이다.
        """
        changes = guard.storage(lambda: self._companies.fiscal_month_changes(_MARKET))
        if not changes:
            return
        fiscal = self._fiscal_months(guard)
        since = guard.storage(lambda: self._state.read(_MARKET)).get(ACCOUNTS_SINCE_MARK, date.max)
        asks: dict[tuple[int, str], dict[str, tuple[datetime, bool]]] = {}
        found: set[tuple[str, int, str]] = set()
        for item in self._editions(guard).values():
            corp, year = item.corp_code, item.period_year
            if corp not in changes or not self._first_year <= year <= self._today().year:
                continue
            code = report_kind(item.kind, item.period_month, fiscal[corp])
            if code is None:
                continue
            if (year, code) not in asks:
                asks[(year, code)] = guard.storage(
                    lambda year=year, code=code: self._asks.read(_MARKET, year, code)
                )
            asked = asks[(year, code)].get(corp)
            if item.receipt_date >= since if asked is None else asked[0] < changes[corp]:
                found.add((corp, year, code))
        if not found:
            return
        stored = guard.storage(lambda: self._store.receipts(_MARKET))
        stored |= guard.storage(lambda: self._store.receipts(_MARKET, "xbrl"))
        have = set(stored.values())
        wanted: dict[tuple[int, str], set[str]] = {}
        for corp, year, code in found:
            if (corp, year, code) not in have:
                wanted.setdefault((year, code), set()).add(corp)
        counts.add(relabelled=sum(len(corps) for corps in wanted.values()))
        self._ask_batches(
            guard, [(*key, sorted(corps)) for key, corps in sorted(wanted.items())], counts
        )

    def _list_chunk(self, guard: FailureGuard, chunk: list[date], counts: _Counts) -> None:
        self._budget()
        first, last = chunk[0], chunk[-1]
        try:
            items = guard.call(
                lambda: self._source.list_disclosures(first, last, disclosure_type=_REGULAR),
                day=first,
                refusable=True,
            )
        except MarketDataError as error:
            counts.refuse(error, f"disclosures {first}~{last}")
            return
        received_at = self._clock()
        rows = [disclosure_row(item, received_at) for item in items]
        added = guard.storage(lambda: self._disclosures.add(_MARKET, rows), day=first)
        # 어디까지 채웠는지는 저장한 뒤에 적는다. 사이에 멈추면 다음 실행이 그 구간을 다시 받는다.
        # 앞에 거절된 구간이 있으면 채운 날을 넘기지 않아, 다음 실행이 그 구간부터 다시 받는다.
        if not counts.refused_requests:
            guard.storage(
                lambda: self._state.put(_MARKET, REGULAR_DISCLOSURES_MARK, last), day=first
            )
        counts.add(asked=1, days=len(chunk), rows=len(rows), added=added)

    def _ask_batches(
        self,
        guard: FailureGuard,
        requests: Iterable[tuple[int, str, Sequence[str]]],
        counts: _Counts,
    ) -> None:
        """(사업연도, 보고서, 회사들)을 100곳씩 묻는다. 전에 실패한 묶음은 뒤에, 거절된 묶음은 지나간다."""
        batches = [
            (year, report, batch)
            for year, report, corps in requests
            for batch in batched(corps, _BATCH)
        ]
        known = guard.storage(lambda: self._failures.read(_MARKET, _ACCOUNT_GUARD))
        for item in guard.in_turn(batches, _batch_key):
            if item in counts.refused_batches:
                continue
            year, report, batch = item
            request = f"accounts {year}-{report} {batch[0]}~{batch[-1]} ({len(batch)})"
            reason = _refused_reason(known.get(_batch_key(item)))
            if self._is_refused_enough(guard, _ACCOUNT_GUARD, reason):
                counts.refuse_all([request])
                counts.refused_batches.add(item)
                continue
            try:
                self._ask_accounts(guard, batch, year, DartReport(report), counts, reason)
            except MarketDataError as error:
                counts.refuse(error, request)
                counts.refused_batches.add(item)
                self._count_refused(guard, _ACCOUNT_GUARD, reason)

    def _is_refused_enough(self, guard: FailureGuard, step: str, reason: str | None) -> bool:
        """전에도 거절된 요청이고, 그런 요청이 오늘 이미 REFUSED_RETRY_LIMIT번 또 거절되었으면 참."""
        if reason is None:
            return False
        name = f"{step}_refused"
        count = guard.storage(lambda: self._call_counts.read(_MARKET, name, self._today()))
        return count >= REFUSED_RETRY_LIMIT

    def _count_refused(self, guard: FailureGuard, step: str, reason: str | None) -> None:
        if reason is not None:
            name = f"{step}_refused"
            guard.storage(lambda: self._call_counts.add(_MARKET, name, self._today(), 1))

    def _ask_accounts(
        self,
        guard: FailureGuard,
        batch: Sequence[str],
        year: int,
        report: DartReport,
        counts: _Counts,
        known: str | None,
    ) -> None:
        self._budget()
        corps = tuple(batch)
        found = guard.call(
            lambda: self._source.get_multi_accounts(corps, year, report),
            key=_batch_key((year, report.value, corps)),
            known=known,
            refusable=True,
        )
        received_at = self._clock()
        index = self._editions(guard)
        grouped: dict[tuple[str, str], list[Any]] = {}
        for item in found:
            grouped.setdefault((item.corp_code, item.receipt_no), []).append(item)
        editions = []
        for (corp, receipt), items in sorted(grouped.items()):
            known = index.get(receipt)
            edition = FinancialEdition(
                corp_code=corp,
                business_year=year,
                report=report.value,
                receipt_no=receipt,
                receipt_date=None if known is None else known.receipt_date,
                received_at=received_at,
                assumed_receipt_date=None if known is not None else self._assumed_date(receipt),
            )
            rows = tuple(_account_row(item) for item in items)
            editions.append(AccountEdition(edition=edition, rows=rows))
        result = guard.storage(lambda: self._store.record_accounts(_MARKET, editions))
        present = {corp for corp, _ in grouped}
        # 물은 기록은 저장한 뒤에 적는다. 사이에 멈추면 다음 실행이 그 묶음을 다시 묻는다.
        guard.storage(
            lambda: self._asks.put(
                _MARKET, year, report.value, {corp: corp in present for corp in corps}, received_at
            )
        )
        counts.add(
            asked=1,
            added=result.added,
            rows=result.rows,
            same_receipt=result.same_receipt,
            differed=result.differed,
            duplicates=result.duplicates,
            absent=len(set(corps) - present),
        )

    def _ask_xbrl(
        self,
        guard: FailureGuard,
        item: ReportEdition,
        corp: str,
        year: int,
        report: str,
        counts: _Counts,
        *,
        retry: bool = False,
        known: str | None = None,
    ) -> None:
        self._budget()

        def fetch() -> tuple[str, str | None, Sequence[Any]]:
            try:
                rows = self._source.get_xbrl_accounts(item.receipt_no, DartReport(report))
            except MarketDataError as error:
                if error.kind is FailureKind.MALFORMED:
                    # 읽기를 거절한 파일은 까닭과 함께 빈값으로 남기고 다음 판으로 간다.
                    return "rejected", failure_reason(error), ()
                raise
            return "found", None, rows

        status, reason, rows = guard.call(
            fetch,
            symbol=item.receipt_no,
            key=item.receipt_no,
            known=known,
            refusable=True,
        )
        if status == "found" and not rows:
            status, reason = "missing", "014: the file does not exist"
        edition = FinancialEdition(
            corp_code=corp,
            business_year=year,
            report=report,
            receipt_no=item.receipt_no,
            receipt_date=item.receipt_date,
            received_at=self._clock(),
        )
        record = XbrlEdition(
            edition=edition,
            status=status,
            reason=reason,
            rows=tuple(_xbrl_row(row, report) for row in rows),
        )
        result = guard.storage(lambda: self._store.record_xbrl(_MARKET, [record], retry=retry))
        counts.add(
            asked=1,
            added=result.added,
            rows=result.rows,
            missing=int(status == "missing"),
            rejected=int(status == "rejected"),
        )

    def retry_xbrl(self, statuses: Iterable[str] = ("rejected",)) -> FinancialResult:
        """전에 거절되었거나(또는 파일이 없던) XBRL 원본을 다시 묻고 결과를 새로 적는다."""
        guard = self._guard(_XBRL_GUARD)
        counts = _Counts()
        wanted = set(statuses)

        def work() -> None:
            outcomes = guard.storage(lambda: self._store.xbrl_outcomes(_MARKET))
            stored = guard.storage(lambda: self._store.receipts(_MARKET))
            index = self._editions(guard)
            keys = {receipt: key for receipt, key in stored.items()}
            groups: dict[tuple[str, str, int, int], tuple[str, int, str]] = {}
            for receipt, key in keys.items():
                if receipt in index:
                    groups[index[receipt].group] = key
            for receipt, (status, _) in sorted(outcomes.items()):
                edition = index.get(receipt)
                if status not in wanted or edition is None or edition.group not in groups:
                    continue
                corp, year, report = groups[edition.group]
                try:
                    self._ask_xbrl(guard, edition, corp, year, report, counts, retry=True)
                except MarketDataError as error:
                    counts.refuse(error, f"xbrl {receipt}")

        return self._run("retry_xbrl", guard, counts, work)

    def _fill_dates(self, guard: FailureGuard) -> int:
        index = self._editions(guard)
        dates = {receipt: item.receipt_date for receipt, item in index.items()}
        return guard.storage(lambda: self._store.fill_receipt_dates(_MARKET, dates))

    def _fiscal_months(self, guard: FailureGuard) -> dict[str, int]:
        profiles = guard.storage(lambda: self._companies.read(_MARKET))
        return {corp: profile.fiscal_month for corp, profile in profiles.items()}

    def _ask_behind(self, guard: FailureGuard, counts: _Counts) -> None:
        """공시 목록의 가장 늦은 판이 저장되지 않은 보고서를 그 회사만 다시 묻는다."""
        index = self._editions(guard)
        stored = guard.storage(lambda: self._store.receipts(_MARKET))
        stored |= guard.storage(lambda: self._store.receipts(_MARKET, "xbrl"))
        latest: dict[ReportGroup, ReportEdition] = {}
        for item in index.values():
            if item.group not in latest or item.sequence > latest[item.group].sequence:
                latest[item.group] = item
        # 저장된 판이 공시 목록에 없어도 (회사, 보고서 이름, 기간)으로 같은 무리의 판을 찾는다.
        listed = {receipt: item.group for receipt, item in index.items()}
        fiscal = self._fiscal_months(guard)
        groups = guard.storage(lambda: self._store.report_groups(_MARKET, listed, fiscal))
        keys: dict[ReportGroup, tuple[str, int, str]] = {}
        members: dict[ReportGroup, list[str]] = {}
        for receipt, group in groups.items():
            if group in latest:
                keys[group] = stored[receipt]
                members.setdefault(group, []).append(receipt)
        now = self._clock()
        wanted: dict[tuple[int, str], list[str]] = {}
        for group, key in sorted(keys.items()):
            item = latest[group]
            if not newest_is_missing(item.receipt_no, members[group], listed):
                continue
            corp, year, report = key
            filed = available_at(item.receipt_date, item.receipt_no)
            asked = guard.storage(
                lambda year=year, report=report: self._asks.read(_MARKET, year, report)
            )
            last = asked.get(corp, (None, False))[0]
            counts.add(behind=1)
            # 접수된 뒤에 묻지 않았거나, 물었는데 앞 판이 왔으면 하루에 한 번씩 BEHIND_RETRY_DAYS까지.
            if (
                last is None
                or last < filed
                or (
                    now - last >= timedelta(days=1)
                    and now < filed + timedelta(days=BEHIND_RETRY_DAYS)
                )
            ):
                wanted.setdefault((year, report), []).append(corp)
        self._ask_batches(
            guard, [(*key, sorted(set(corps))) for key, corps in sorted(wanted.items())], counts
        )

    def _assumed_date(self, receipt: str) -> date | None:
        if self._trading_days is None:
            raw = RawDailyBarStore(self._data_dir)
            first = date(self._first_year - 1, 1, 1)
            self._trading_days = sorted(raw.stored_days(_MARKET, first, self._today()))
        return next_trading_day(receipt_day(receipt), self._trading_days)

    def _editions(self, guard: FailureGuard) -> dict[str, ReportEdition]:
        if self._index is None:
            rows = guard.storage(
                lambda: self._disclosures.read(
                    _MARKET,
                    DISCLOSURE_BACKFILL_FIRST_DAY,
                    date.max,
                    name_pattern=PERIODIC_REPORT_PATTERN,
                )
            )
            self._index = report_editions(rows)
        return self._index

    def _run(
        self, step: str, guard: FailureGuard, counts: _Counts, work: Callable[[], None]
    ) -> FinancialResult:
        before = self.calls
        out_of_budget = False
        try:
            work()
        except _Budget:
            _LOG.info("dart %s reached the call budget of %d", step, self._max_calls)
            out_of_budget = True
        else:
            guard.finish()
        result = FinancialResult(
            step=step,
            finished=not out_of_budget and not counts.refused_requests,
            calls=self.calls - before,
            refused_requests=tuple(counts.refused_requests),
            out_of_budget=out_of_budget,
            **counts.values,  # type: ignore[arg-type]
        )
        _LOG.info("dart %s %s", step, result.summary())
        return result

    def _budget(self) -> None:
        if self.calls >= self._max_calls:
            raise _Budget

    def _guard(self, name: str) -> FailureGuard:
        guard = self._guards.get(name)
        if guard is None:
            guard = FailureGuard(
                collector=name,
                stops=self._stops,
                clock=self._clock,
                sleep=self._sleep,
                on_stop=self._on_stop,
                failures=self._failures,
            )
            self._guards[name] = guard
        guard.start()
        return guard

    def _today(self) -> date:
        return self._clock().astimezone(_MARKET.timezone).date()


def run_daily_financials(
    *,
    data_dir: str | os.PathLike[str],
    enabled: bool,
    source: object | None = None,
    clock: Callable[[], datetime] | None = None,
    sleep: Callable[[float], None] | None = None,
    on_stop: Callable[[StopRecord], None] | None = None,
    max_calls: int = 5_000,
) -> dict[str, object]:
    """날마다의 수집 끝에 부른다. 꺼져 있으면 아무것도 하지 않고, 어떤 실패도 밖으로 내지 않는다.

    @doc: knowledge/semantic/design/Data.md#207-채우기와-날마다의-수집
    """
    if not enabled:
        return {"enabled": False}
    report: dict[str, object] = {"enabled": True}
    try:
        if source is None:
            from roboframework.marketdata.dart import DartDisclosureSource

            source = DartDisclosureSource.from_env()
        collector = FinancialCollector(
            source=source,  # type: ignore[arg-type]
            data_dir=data_dir,
            clock=clock,
            sleep=sleep,
            on_stop=on_stop,
            max_calls=max_calls,
        )
        report["result"] = collector.daily().summary()
    except CollectionStopped as stop:
        report["stopped"] = stop.reason
    except Exception as error:  # noqa: BLE001 - 이 자료의 실패가 다른 수집과 목표 만들기를 막지 않게 한다.
        _LOG.error("daily financials failed: %s", type(error).__name__)
        report["error"] = type(error).__name__
    return report


@dataclass(frozen=True, slots=True, kw_only=True)
class FinancialCheck:
    """채운 분기 재무의 점검 결과. 저장한 것을 바꾸지 않고 읽기만 해서 낸다.

    @doc: knowledge/semantic/design/Data.md#208-명령
    """

    periods: Mapping[tuple[int, str], Mapping[str, int]]
    amended_without_first: tuple[str, ...]
    first_unavailable: tuple[str, ...]
    several_editions: int
    in_both: tuple[str, ...]
    unknown_receipt_date: int
    two_three_month_periods: int
    joined_concepts: int
    quarters_checked: int
    quarters_mismatched: tuple[tuple[str, int, str, str], ...]
    first_not_listed: tuple[str, ...]
    unknown_fiscal_month: tuple[str, ...]
    odd_periods: tuple[tuple[str, int, str], ...]
    attachment_latest: int
    attachment_unasked: int
    attachment_unknown: tuple[str, ...]

    def summary(self) -> dict[str, object]:
        """한 줄 JSON에 넣을 값."""
        return {
            "periods": {
                f"{year}-{report}": dict(values)
                for (year, report), values in sorted(self.periods.items())
            },
            "amended_without_first": list(self.amended_without_first),
            "first_unavailable": list(self.first_unavailable),
            "several_editions": self.several_editions,
            "in_both": list(self.in_both),
            "unknown_receipt_date": self.unknown_receipt_date,
            "two_three_month_periods": self.two_three_month_periods,
            "joined_concepts": self.joined_concepts,
            "quarters_checked": self.quarters_checked,
            "quarters_mismatched": [list(item) for item in self.quarters_mismatched],
            "first_not_listed": list(self.first_not_listed),
            "unknown_fiscal_month": list(self.unknown_fiscal_month),
            "odd_periods": [list(item) for item in self.odd_periods],
            "attachment_latest": self.attachment_latest,
            "attachment_unasked": self.attachment_unasked,
            "attachment_unknown": list(self.attachment_unknown),
        }


def financial_check(
    data_dir: str | os.PathLike[str], first_year: int = FIRST_YEAR, *, today: date | None = None
) -> FinancialCheck:
    """채운 분기 재무를 점검한다. 공급원을 부르지 않고 저장한 것을 바꾸지 않는다.

    today(기본은 시장 시간대의 오늘)의 해까지 물은 기록을 본다.

    @doc: knowledge/semantic/design/Data.md#208-명령
    """
    if today is None:
        today = datetime.now(_MARKET.timezone).date()
    store = FinancialStore(data_dir)
    asks = FinancialAskLog(data_dir)
    accounts = store.read_accounts(_MARKET, all_editions=True)
    xbrl = store.read_xbrl(_MARKET, all_editions=True)
    outcomes = store.xbrl_outcomes(_MARKET)
    stored = store.receipts(_MARKET)
    xbrl_receipts = store.receipts(_MARKET, "xbrl")
    editions: dict[tuple[str, int, str], set[str]] = {}
    for part in (stored, xbrl_receipts):
        for receipt, key in part.items():
            editions.setdefault(key, set()).add(receipt)
    years = {year for _, year, _ in editions} | set(range(first_year, today.year + 1))
    periods: dict[tuple[int, str], dict[str, int]] = {}
    for year in sorted(years):
        for report in _REPORTS:
            asked = asks.read(_MARKET, year, report.value)
            keys = [key for key in editions if key[1] == year and key[2] == report.value]
            if not asked and not keys:
                continue
            periods[(year, report.value)] = {
                "asked": len(asked),
                "found": sum(found for _, found in asked.values()),
                "none": sum(not found for _, found in asked.values()),
                "companies": len(keys),
                "editions": sum(len(editions[key]) for key in keys),
            }
    index = report_editions(
        DisclosureStore(data_dir).read(
            _MARKET, DISCLOSURE_BACKFILL_FIRST_DAY, date.max, name_pattern=PERIODIC_REPORT_PATTERN
        )
    )
    without_first: list[str] = []
    unavailable: list[str] = []
    for receipt in sorted(stored):
        edition = index.get(receipt)
        if edition is None or not edition.amended:
            continue
        first = edition.first_receipt_no
        if first in stored or first in xbrl_receipts:
            continue
        # 처음 판을 물었는데 파일이 없거나 거절된 것과, 아직 묻지 않은 것을 가린다.
        (unavailable if first in outcomes else without_first).append(receipt)
    unknown = len(
        set(accounts.filter(pc.is_null(accounts["receipt_date"]))["receipt_no"].to_pylist())
    )
    unknown += len(set(xbrl.filter(pc.is_null(xbrl["receipt_date"]))["receipt_no"].to_pylist()))
    problems = [text or "" for text in xbrl["problem"].to_pylist()]
    concepts = [text or "" for text in xbrl["concept"].to_pylist()]
    fiscal = {
        corp: profile.fiscal_month for corp, profile in CompanyStore(data_dir).read(_MARKET).items()
    }
    listed = {receipt: item.group for receipt, item in index.items()}
    keys = stored | xbrl_receipts
    odd: set[tuple[str, int, str]] = set()
    ends: dict[tuple[str, int, str], tuple[int, int]] = {}
    groups = store.report_groups(_MARKET, listed, fiscal)
    for receipt, group in groups.items():
        key, period = keys[receipt], (group[2], group[3])
        fits = period_fits(key[1], key[2], period, fiscal.get(key[0]))
        if not fits or ends.setdefault(key, period) != period:
            odd.add(key)
    attached = _attachment_editions(index, groups, keys, asks)
    checked, mismatched = _quarter_sums(store.read_accounts(_MARKET), fiscal, odd)
    return FinancialCheck(
        periods=periods,
        amended_without_first=tuple(without_first),
        first_unavailable=tuple(unavailable),
        several_editions=sum(len(receipts) > 1 for receipts in editions.values()),
        in_both=tuple(sorted(set(stored) & set(xbrl_receipts))),
        unknown_receipt_date=unknown,
        two_three_month_periods=sum("two three-month periods" in text for text in problems),
        joined_concepts=sum("+" in text for text in concepts),
        quarters_checked=checked,
        quarters_mismatched=tuple(mismatched),
        first_not_listed=tuple(
            sorted(
                receipt
                for receipt in stored
                if receipt in index and not index[receipt].first_listed
            )
        ),
        unknown_fiscal_month=tuple(sorted({corp for corp, _, _ in editions} - set(fiscal))),
        odd_periods=tuple(sorted(odd)),
        attachment_latest=attached[0],
        attachment_unasked=attached[1],
        attachment_unknown=attached[2],
    )


def _attachment_editions(
    index: Mapping[str, ReportEdition],
    groups: Mapping[str, ReportGroup],
    keys: Mapping[str, tuple[str, int, str]],
    asks: FinancialAskLog,
) -> tuple[int, int, tuple[str, ...]]:
    """마지막 판이 첨부추가나 첨부정정인 저장된 보고서의 수, 그 판이 없는데 아직 묻지 않은 수, 물었는데도
    앞 판만 와 모름으로 남은 마지막 판의 접수번호."""
    latest: dict[ReportGroup, ReportEdition] = {}
    for item in index.values():
        if item.group not in latest or item.sequence > latest[item.group].sequence:
            latest[item.group] = item
    members: dict[ReportGroup, list[str]] = {}
    for receipt, group in groups.items():
        if group in latest and latest[group].attachment_only:
            members.setdefault(group, []).append(receipt)
    unasked = 0
    unknown: list[str] = []
    for group, receipts in members.items():
        item = latest[group]
        if not newest_is_missing(item.receipt_no, receipts, index):
            continue
        corp, year, report = keys[receipts[0]]
        asked = asks.read(_MARKET, year, report).get(corp)
        if asked is None or asked[0] < available_at(item.receipt_date, item.receipt_no):
            unasked += 1
        else:
            unknown.append(item.receipt_no)
    return len(members), unasked, tuple(sorted(unknown))


def _quarter_sums(
    table: Any, fiscal_months: Mapping[str, int], odd: set[tuple[str, int, str]]
) -> tuple[int, list[tuple[str, int, str, str]]]:
    """1분기, 반기, 3분기의 석 달 값의 합이 3분기 누적과 같은지 손익 계정마다 견준다.

    사업연도는 기간이 끝나는 해라, 결산월이 12월이 아니면 한 회계연도의 분기들이 두 사업연도에 걸친다.
    회계연도가 끝나는 해로 모아 견준다.
    """
    values: dict[tuple[str, int, str, str], dict[str, tuple[int | None, int | None]]] = {}
    for corp, year, report, basis, statement, name, current, cumulative in zip(
        table["corp_code"].to_pylist(),
        table["business_year"].to_pylist(),
        table["report"].to_pylist(),
        table["basis"].to_pylist(),
        table["statement"].to_pylist(),
        table["account_name"].to_pylist(),
        table["current_amount"].to_pylist(),
        table["current_cumulative_amount"].to_pylist(),
        strict=True,
    ):
        if statement != "IS" or (corp, year, report) in odd:
            continue
        month = fiscal_months.get(corp, 12)
        fiscal_year = year + (period_end_of(year, report, month).month > month)
        values.setdefault((corp, fiscal_year, basis, name), {})[report] = (current, cumulative)
    checked = 0
    mismatched: list[tuple[str, int, str, str]] = []
    quarters = (DartReport.Q1.value, DartReport.HALF.value, DartReport.Q3.value)
    for key, found in sorted(values.items()):
        parts = [found.get(report, (None, None))[0] for report in quarters]
        total = found.get(DartReport.Q3.value, (None, None))[1]
        if total is None or any(part is None for part in parts):
            continue
        checked += 1
        if sum(part for part in parts if part is not None) != total:
            mismatched.append(key)
    return checked, mismatched


def _refused_reason(record: FailureRecord | None) -> str | None:
    """전에 거절된 요청이면 그 까닭, 아니면 None."""
    if record is None or not record.reason.endswith(DART_ERROR_PAGE):
        return None
    return record.reason.removeprefix(_DEFERRED)


def _batch_key(item: tuple[int, str, tuple[str, ...]]) -> str:
    year, report, corps = item
    return f"{year}-{report}-{corps[0]}"


def _chunks(days: Sequence[date]) -> list[list[date]]:
    """이어지는 날들을 많아야 90일씩 묶는다."""
    chunks: list[list[date]] = []
    for day in days:
        if (
            chunks
            and (day - chunks[-1][0]).days < _MAX_DAYS
            and day - chunks[-1][-1] == timedelta(days=1)
        ):
            chunks[-1].append(day)
        else:
            chunks.append([day])
    return chunks


def _start_of(day: date) -> datetime:
    return datetime(day.year, day.month, day.day, tzinfo=_MARKET.timezone)


def _account_row(item: Any) -> dict[str, object]:
    return {
        "stock_code": item.stock_code,
        "basis": item.basis.value,
        "statement": item.statement.value,
        "account_name": item.account_name,
        "current_name": item.current_name,
        "current_period": item.current_period,
        "current_amount": item.current_amount,
        "current_cumulative_amount": item.current_cumulative_amount,
        "prior_name": item.prior_name,
        "prior_period": item.prior_period,
        "prior_amount": item.prior_amount,
        "prior_cumulative_amount": item.prior_cumulative_amount,
        "before_prior_name": item.before_prior_name,
        "before_prior_period": item.before_prior_period,
        "before_prior_amount": item.before_prior_amount,
        "order": item.order,
        "currency": item.currency,
    }


def _xbrl_row(item: Any, report: str) -> dict[str, object]:
    current, cumulative = xbrl_comparable(
        report, item.item.name, item.current_days, item.cumulative_days
    )
    return {
        "basis": item.basis.value,
        "item": item.item.name,
        "period_end": item.period_end,
        "current_amount": item.current_amount,
        "current_cumulative_amount": item.current_cumulative_amount,
        "currency": item.currency,
        "concept": item.concept,
        "current_start": item.current_start,
        "current_days": item.current_days,
        "cumulative_start": item.cumulative_start,
        "cumulative_days": item.cumulative_days,
        "report_length_ok": item.report_length_ok,
        "problem": item.problem,
        "current_comparable": current,
        "cumulative_comparable": cumulative,
    }


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m roboframework.collector.financials",
        description="DART 분기 재무를 채우거나 날마다 더한다(Data.md 20절).",
    )
    parser.add_argument(
        "target",
        choices=(
            "disclosures",
            "accounts",
            "xbrl",
            "companies",
            "all",
            "daily",
            "check",
            "retry-xbrl",
        ),
    )
    parser.add_argument("--data-dir", required=True, type=Path)
    parser.add_argument("--max-calls", type=int, default=DEFAULT_MAX_CALLS)
    parser.add_argument("--first-year", type=int, default=FIRST_YEAR)
    parser.add_argument("--last-year", type=int)
    return parser


def main(
    argv: Sequence[str] | None = None,
    *,
    source_factory: Callable[[], object] | None = None,
    clock: Callable[[], datetime] | None = None,
    sleep: Callable[[float], None] | None = None,
) -> int:
    """명령을 실행하고 종료 코드를 돌려준다. source_factory, clock, sleep은 시험에서 바꾼다.

    @doc: knowledge/semantic/design/Data.md#208-명령
    """
    args = _parser().parse_args(argv)
    if args.target == "check":
        print(
            json.dumps(
                financial_check(
                    args.data_dir,
                    args.first_year,
                    today=None if clock is None else clock().astimezone(_MARKET.timezone).date(),
                ).summary(),
                ensure_ascii=False,
            )
        )
        return _EXIT_FINISHED
    try:
        if source_factory is not None:
            source = source_factory()
        else:
            from roboframework.marketdata.dart import DartDisclosureSource

            source = DartDisclosureSource.from_env()
    except MarketDataError as error:
        print(json.dumps({"error": failure_reason(error)}))
        return _EXIT_UNABLE
    collector = FinancialCollector(
        source=source,  # type: ignore[arg-type]
        data_dir=args.data_dir,
        clock=clock,
        sleep=sleep,
        max_calls=args.max_calls,
        first_year=args.first_year,
    )
    steps: dict[str, Callable[[], FinancialResult]] = {
        "disclosures": collector.backfill_disclosures,
        "accounts": lambda: collector.backfill_accounts(args.last_year),
        "xbrl": collector.backfill_xbrl,
        "companies": collector.collect_companies,
        "daily": collector.daily,
        "retry-xbrl": collector.retry_xbrl,
    }
    chosen: Iterable[str] = (
        ("disclosures", "companies", "accounts", "xbrl") if args.target == "all" else (args.target,)
    )
    summary: dict[str, object] = {}
    code = _EXIT_FINISHED
    for name in chosen:
        try:
            result = steps[name]()
        except CollectionStopped as stop:
            summary[name] = {"stopped": stop.reason}
            code = _EXIT_STOPPED
            break
        except ValueError as error:
            summary[name] = {"error": str(error)}
            code = _EXIT_UNABLE
            break
        summary[name] = result.summary()
        if result.out_of_budget:
            code = _EXIT_BUDGET
            break
        if not result.finished:
            # 거절된 요청만 남았다. 다음 단계는 그대로 돈다.
            code = _EXIT_REFUSED
    summary["calls"] = collector.calls
    print(json.dumps(summary, ensure_ascii=False))
    return code


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, stream=sys.stderr)
    sys.exit(main())
