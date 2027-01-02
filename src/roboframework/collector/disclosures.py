"""DART 공시 목록을 날마다 이어 받아 쌓고, 고유번호 목록을 가끔 받는 수집기.

@doc: knowledge/semantic/design/Data.md#145-수집기
"""

import logging
import os
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Protocol

from roboframework.collector.failures import FailureGuard
from roboframework.market import Market
from roboframework.marketdata import FailureKind, MarketDataError
from roboframework.marketdata.dart import DartCorpCode, DartDisclosureSource, Disclosure
from roboframework.storage import (
    CallCountLog,
    CorpCodeRow,
    CorpCodeStore,
    DisclosureDay,
    DisclosureDayLog,
    DisclosureRow,
    DisclosureStore,
    StopLog,
    StopRecord,
)
from roboframework.storage.files import require_day

_LOG = logging.getLogger(__name__)
_MARKET = Market.KR
_SOURCE = "dart"
_LIST_STEP = "dart_disclosure"
_CORP_STEP = "dart_corp_code"
_MAX_DAYS = 90

# 첫 실행의 기본 시작일. 백테스트 자료(원주가 일봉)가 시작하는 날이다.
# @doc: knowledge/semantic/design/Data.md#146-수집-서비스가-부를-함수
DISCLOSURE_FIRST_DAY = date(2020, 1, 2)


class DisclosureSource(Protocol):
    """공시 목록과 고유번호 목록을 주는 공급원.

    @doc: knowledge/semantic/design/Data.md#145-수집기
    """

    @property
    def calls(self) -> int:
        """지금까지 보낸 HTTP 요청 수."""

    def list_disclosures(self, start: date, end: date) -> tuple[Disclosure, ...]:
        """접수일이 start~end인 공시 모두."""

    def get_corp_codes(self) -> tuple[DartCorpCode, ...]:
        """고유번호 목록 전체."""


@dataclass(frozen=True, slots=True, kw_only=True)
class DisclosureCollection:
    """한 번 실행의 결과.

    @doc: knowledge/semantic/design/Data.md#145-수집기
    """

    start: date | None = None
    end: date | None = None
    days: tuple[DisclosureDay, ...] = ()
    received: int = 0
    added: int = 0
    requests: int = 0
    corp_codes: int | None = None
    not_ready: bool = False


class DisclosureCollector:
    """받은 기록의 다음 날부터 어제까지 공시 목록을 구간으로 나눠 받는다.

    @doc: knowledge/semantic/design/Data.md#145-수집기
    """

    def __init__(
        self,
        *,
        source: DisclosureSource,
        data_dir: str | os.PathLike[str],
        first_day: date = DISCLOSURE_FIRST_DAY,
        max_days: int = _MAX_DAYS,
        corp_code_every: timedelta | None = timedelta(days=7),
        clock: Callable[[], datetime] | None = None,
        sleep: Callable[[float], None] | None = None,
        on_stop: Callable[[StopRecord], None] | None = None,
    ) -> None:
        require_day(first_day, "first_day")
        if isinstance(max_days, bool) or not isinstance(max_days, int):
            raise TypeError(f"max_days must be int, got {type(max_days).__name__}")
        if not 1 <= max_days <= _MAX_DAYS:
            raise ValueError(f"max_days must be 1 to {_MAX_DAYS}, got {max_days}")
        if corp_code_every is not None and not isinstance(corp_code_every, timedelta):
            raise TypeError("corp_code_every must be timedelta or None")
        self._source = source
        self._first_day = first_day
        self._max_days = max_days
        self._corp_code_every = corp_code_every
        self._clock = clock if clock is not None else lambda: datetime.now(UTC)
        self._store = DisclosureStore(data_dir)
        self._log = DisclosureDayLog(data_dir)
        self._corp_codes = CorpCodeStore(data_dir)
        self._calls = CallCountLog(data_dir)
        stops = StopLog(data_dir)
        self._list_guard = FailureGuard(
            collector=_LIST_STEP, stops=stops, clock=self._clock, sleep=sleep, on_stop=on_stop
        )
        self._corp_guard = FailureGuard(
            collector=_CORP_STEP, stops=stops, clock=self._clock, sleep=sleep, on_stop=on_stop
        )

    def collect(self, today: date) -> DisclosureCollection:
        """어제까지의 공시 목록을 받고, 오래되었으면 고유번호 목록을 받는다."""
        require_day(today, "today")
        calls_before = self._source.calls
        try:
            return self._collect(today)
        finally:
            used = self._source.calls - calls_before
            if used > 0:
                try:
                    self._calls.add(_MARKET, _SOURCE, today, used)
                except (OSError, ValueError) as error:
                    _LOG.error("cannot count the dart calls: %r", error)

    def _collect(self, today: date) -> DisclosureCollection:
        calls_before = self._source.calls
        guard = self._list_guard
        guard.start()
        last = guard.storage(lambda: self._log.last_day(_MARKET))
        start = self._first_day if last is None else last + timedelta(days=1)
        end = today - timedelta(days=1)
        written: list[DisclosureDay] = []
        not_ready = False
        span = (start, end) if start <= end else (None, None)
        for first, final in _spans(start, end, self._max_days):
            items = self._fetch(first, final)
            if items is None:
                not_ready = True
                break
            written.extend(self._save(first, final, items))
        guard.finish()
        corp_codes = None if not_ready else self._collect_corp_codes(today)
        result = DisclosureCollection(
            start=span[0],
            end=span[1],
            days=tuple(written),
            received=sum(day.received for day in written),
            added=sum(day.added for day in written),
            requests=self._source.calls - calls_before,
            corp_codes=corp_codes,
            not_ready=not_ready,
        )
        _LOG.info(
            "disclosures start=%s end=%s days=%d received=%d added=%d requests=%d",
            result.start,
            result.end,
            len(result.days),
            result.received,
            result.added,
            result.requests,
        )
        return result

    def _fetch(self, first: date, final: date) -> tuple[Disclosure, ...] | None:
        """구간 하나를 받는다. 받는 동안 건수가 두 번 바뀌면 None이다."""
        for _ in range(2):
            try:
                return self._list_guard.call(
                    lambda: self._source.list_disclosures(first, final), day=first
                )
            except MarketDataError as error:
                if error.kind is not FailureKind.NOT_READY:
                    raise
        _LOG.warning("disclosures %s~%s kept changing; next run continues", first, final)
        return None

    def _save(
        self, first: date, final: date, items: tuple[Disclosure, ...]
    ) -> list[DisclosureDay]:
        """받은 구간을 저장하고, 그다음 구간의 모든 날을 기록한다."""
        received_at = self._clock()
        guard = self._list_guard
        by_day: dict[date, list[Disclosure]] = {}
        for item in items:
            by_day.setdefault(item.receipt_date, []).append(item)
        received = {day: len(day_items) for day, day_items in by_day.items()}
        added: dict[date, int] = {}
        for day, day_items in sorted(by_day.items()):
            added[day] = guard.storage(
                lambda day_items=day_items: self._store.add(
                    _MARKET, [disclosure_row(item, received_at) for item in day_items]
                ),
                day=day,
            )
        records = [
            DisclosureDay(
                day=day,
                received=received.get(day, 0),
                added=added.get(day, 0),
                received_at=received_at,
            )
            for day in _each_day(first, final)
        ]
        guard.storage(lambda: self._log.put(_MARKET, records), day=first)
        return records

    def _collect_corp_codes(self, today: date) -> int | None:
        every = self._corp_code_every
        if every is None:
            return None
        guard = self._corp_guard
        guard.start()
        latest = guard.storage(lambda: self._corp_codes.days(_MARKET))
        if latest and today - max(latest) < every:
            guard.finish()
            return None
        codes = guard.call(self._source.get_corp_codes, day=today)
        rows = [corp_code_row(code) for code in codes]
        guard.storage(lambda: self._corp_codes.write(_MARKET, today, rows), day=today)
        guard.finish()
        return len(codes)


def collect_disclosures(
    data_dir: str | os.PathLike[str],
    today: date,
    *,
    source: DisclosureSource | None = None,
    start: date | None = None,
    on_stop: Callable[[StopRecord], None] | None = None,
    corp_code_every: timedelta | None = timedelta(days=7),
) -> DisclosureCollection:
    """수집 서비스가 하루 한 번 부르는 함수. 어제까지의 공시 목록을 이어 받는다.

    @doc: knowledge/semantic/design/Data.md#146-수집-서비스가-부를-함수
    """
    collector = DisclosureCollector(
        source=source if source is not None else DartDisclosureSource.from_env(),
        data_dir=data_dir,
        first_day=start if start is not None else DISCLOSURE_FIRST_DAY,
        corp_code_every=corp_code_every,
        on_stop=on_stop,
    )
    return collector.collect(today)


def disclosure_row(item: Disclosure, received_at: datetime) -> DisclosureRow:
    """공급원의 공시를 저장소의 행으로 바꾼다.

    @doc: knowledge/semantic/design/Data.md#145-수집기
    """
    return DisclosureRow(
        receipt_no=item.receipt_no,
        corp_code=item.corp_code,
        stock_code=item.stock_code,
        corp_name=item.corp_name,
        report_name=item.report_name,
        filer_name=item.filer_name,
        receipt_date=item.receipt_date,
        remarks=item.remarks,
        market=item.corp_class.name,
        available_at=item.available_at,
        received_at=received_at,
    )


def corp_code_row(code: DartCorpCode) -> CorpCodeRow:
    """공급원의 고유번호 하나를 저장소의 행으로 바꾼다.

    @doc: knowledge/semantic/design/Data.md#145-수집기
    """
    return CorpCodeRow(
        corp_code=code.corp_code,
        corp_name=code.corp_name,
        english_name=code.english_name,
        stock_code=code.stock_code,
        modify_date=code.modify_date,
    )


def _spans(start: date, end: date, size: int) -> list[tuple[date, date]]:
    spans: list[tuple[date, date]] = []
    first = start
    while first <= end:
        final = min(end, first + timedelta(days=size - 1))
        spans.append((first, final))
        first = final + timedelta(days=1)
    return spans


def _each_day(first: date, final: date) -> list[date]:
    return [first + timedelta(days=n) for n in range((final - first).days + 1)]
