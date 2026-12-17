"""한국투자증권의 테마·업종 파일을 날마다 원본 그대로 받아 쌓는 수집기.

@doc: knowledge/semantic/design/Data.md#113-수집기
"""

import logging
import os
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from typing import Protocol

from roboframework.collector.failures import CollectionStopped, FailureGuard
from roboframework.market import Market
from roboframework.marketdata import FailureKind, MarketDataError
from roboframework.marketdata.kis import KisMasterFile
from roboframework.storage import MasterFileStore, StopLog, StopRecord

_LOG = logging.getLogger(__name__)
_MARKET = Market.KR
# 실행할 때마다 빠진 날을 알릴 기간.
_MISSED_LOOKBACK = timedelta(days=14)


class MasterFileSource(Protocol):
    """테마·업종 파일의 원본을 주는 공급원.

    @doc: knowledge/semantic/design/Data.md#113-수집기
    """

    def download_master(self, file: KisMasterFile) -> bytes:
        """서버가 준 압축 파일의 바이트를 그대로 돌려준다."""


@dataclass(frozen=True, slots=True, kw_only=True)
class MasterCollection:
    """원본 받기의 결과. missed에는 빠진 날이 있는 파일만 넣는다.

    @doc: knowledge/semantic/design/Data.md#113-수집기
    """

    collected: tuple[KisMasterFile, ...] = ()
    kept: tuple[KisMasterFile, ...] = ()
    not_ready: tuple[KisMasterFile, ...] = ()
    missed: Mapping[KisMasterFile, tuple[date, ...]] = field(default_factory=dict)


class MasterFileCollector:
    """오늘의 원본 가운데 없는 것만 받는다. 파일마다 따로 성공하고 실패한다.

    @doc: knowledge/semantic/design/Data.md#113-수집기
    @doc: knowledge/semantic/design/Data.md#114-실패
    """

    def __init__(
        self,
        *,
        source: MasterFileSource,
        data_dir: str | os.PathLike[str],
        clock: Callable[[], datetime] | None = None,
        sleep: Callable[[float], None] | None = None,
        on_stop: Callable[[StopRecord], None] | None = None,
    ) -> None:
        self._source = source
        self._store = MasterFileStore(data_dir)
        self._clock = clock if clock is not None else lambda: datetime.now(UTC)
        stops = StopLog(data_dir)
        self._guards = {
            file: FailureGuard(
                collector=f"master_{file.name.lower()}",
                stops=stops,
                clock=self._clock,
                sleep=sleep,
                on_stop=on_stop,
            )
            for file in KisMasterFile
        }

    def collect(self) -> MasterCollection:
        """오늘 것을 받는다. 멈춘 파일이 있으면 나머지를 마친 뒤 알린다."""
        first_stop: CollectionStopped | None = None
        collected: list[KisMasterFile] = []
        kept: list[KisMasterFile] = []
        not_ready: list[KisMasterFile] = []
        for file, guard in self._guards.items():
            try:
                # or의 오른쪽에 두면 앞 파일이 멈춘 뒤로 불리지 않는다.
                start_stop = _start(guard)
                first_stop = first_stop or start_stop
                today = self._today()
                stored = guard.storage(
                    lambda name=file.value, day=today: self._store.read(_MARKET, name, day),
                    day=today,
                )
                if stored is not None:
                    kept.append(file)
                elif self._receive(file, guard, today):
                    collected.append(file)
                else:
                    not_ready.append(file)
                guard.finish()
            except CollectionStopped as stop:
                # 오늘 못 받으면 되살릴 수 없으므로 종류와 관계없이 나머지를 해 본다.
                first_stop = first_stop or stop
        _LOG.info(
            "master_files collected=%d kept=%d not_ready=%d",
            len(collected),
            len(kept),
            len(not_ready),
        )
        missed = self._recently_missed()
        if first_stop is not None:
            raise first_stop
        return MasterCollection(
            collected=tuple(collected),
            kept=tuple(kept),
            not_ready=tuple(not_ready),
            missed=missed,
        )

    def find_missed(self, start: date, end: date) -> dict[KisMasterFile, tuple[date, ...]]:
        """오늘보다 앞의 평일 가운데 원본이 없는 날을 파일마다 돌려준다."""
        last = self._today() - timedelta(days=1)
        return {
            file: _absent_weekdays(
                self._store.stored_days(_MARKET, file.value, start, end), start, min(end, last)
            )
            for file in KisMasterFile
        }

    def _recently_missed(self) -> dict[KisMasterFile, tuple[date, ...]]:
        """최근 14일에서 빠진 날이 있는 파일을 찾아 알린다. 실패해도 예외를 내지 않는다."""
        missed: dict[KisMasterFile, tuple[date, ...]] = {}
        for file in KisMasterFile:
            try:
                today = self._today()
                stored = self._store.stored_days(_MARKET, file.value, date.min, today)
                start = max(min(stored, default=today), today - _MISSED_LOOKBACK)
                absent = _absent_weekdays(stored, start, today - timedelta(days=1))
            except Exception as error:
                # 알려 주는 기능이라, 어떤 까닭으로 실패해도 받은 결과를 바꾸지 않는다.
                _LOG.error("cannot look for missed days of %s: %r", file.value, error)
                continue
            if absent:
                missed[file] = absent
                days = ", ".join(day.isoformat() for day in absent)
                _LOG.warning("%s was not received on %s and cannot be", file.value, days)
        return missed

    def _receive(self, file: KisMasterFile, guard: FailureGuard, today: date) -> bool:
        """받아서 저장했으면 참, 아직 올라오지 않았으면 거짓."""
        try:
            content = guard.call(lambda: self._source.download_master(file), day=today)
        except MarketDataError:
            return False
        # 받는 사이에 자정이 지날 수 있어, 날짜는 다 받은 시각으로 정한다.
        received_at = self._clock()
        guard.storage(
            lambda: self._store.write(_MARKET, file.value, content, received_at), day=today
        )
        return True

    def _today(self) -> date:
        return self._clock().astimezone(_MARKET.timezone).date()


def _start(guard: FailureGuard) -> CollectionStopped | None:
    """실행을 시작한다. 멈춤 기록이 깨졌으면 그 멈춤을 돌려주고 계속하게 한다."""
    try:
        guard.start()
    except CollectionStopped as stop:
        if stop.record.kind != FailureKind.STORAGE:
            raise
        # 멈춤 기록은 잃어도 되지만 오늘의 파일은 되살릴 수 없다.
        return stop
    return None


def _absent_weekdays(stored: Iterable[date], start: date, end: date) -> tuple[date, ...]:
    days = (start + timedelta(days=offset) for offset in range((end - start).days + 1))
    return tuple(day for day in days if day.weekday() < 5 and day not in stored)
