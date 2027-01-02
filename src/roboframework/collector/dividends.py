"""배당 채우기와 하루 갱신, 일봉의 락 구분과 견주기, 그 명령.

@doc: knowledge/semantic/design/Data.md#175-채우기와-하루-갱신
"""

import argparse
import json
import logging
import os
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Protocol

from roboframework.collector.failures import CollectionStopped, FailureGuard, storage_failure
from roboframework.market import Instrument, Market
from roboframework.marketdata import FailureKind, MarketDataError
from roboframework.marketdata.kis_dividends import KisDividend
from roboframework.storage import (
    AdjustedDailyBarStore,
    FailureLog,
    RawDailyBarStore,
    StopLog,
    StopRecord,
)
from roboframework.storage.backfill import DelistedList
from roboframework.storage.dividends import (
    UNDECIDED_DAYS,
    DividendFetch,
    DividendProgress,
    DividendProgressLog,
    DividendRow,
    DividendStatus,
    DividendStore,
    ex_dividend_date,
)

_LOG = logging.getLogger(__name__)
_COLLECTOR = "dividend"
# 배당을 받는 첫날. 공급원이 2016년부터 준다.
# @doc: knowledge/semantic/design/Data.md#175-채우기와-하루-갱신
DIVIDEND_FIRST_DAY = date(2016, 1, 1)
# 정해지기 전의 다음 기준일도 오므로 오늘부터 이만큼 앞날까지 묻는다.
# @doc: knowledge/semantic/design/Data.md#175-채우기와-하루-갱신
FUTURE_DAYS = 366
# 배당이 낀 락 구분 코드(배당락, 분배락, 권배락, 중간·분기배당락, 권리중간·권리분기배당락).
_DIVIDEND_EX_CODES = frozenset({"02", "03", "04", "05", "06", "07"})
_CONFLICT = "DIVIDEND_CONFLICT"
_EXIT_FINISHED = 0
_EXIT_STOPPED = 1
_EXIT_UNABLE = 2


class DividendSource(Protocol):
    """배당을 주는 공급원.

    @doc: knowledge/semantic/design/Data.md#175-채우기와-하루-갱신
    """

    def get_dividends(
        self, instrument: Instrument, start: date, end: date
    ) -> Sequence[KisDividend]:
        """기준일이 start~end(양 끝 포함)인 배당과 분배금."""
        ...


@dataclass(frozen=True, slots=True, kw_only=True)
class DividendResult:
    """채우기나 갱신 한 번의 결과.

    @doc: knowledge/semantic/design/Data.md#175-채우기와-하루-갱신
    """

    done: int = 0
    failed: tuple[str, ...] = ()
    empty_replies: tuple[str, ...] = ()
    added: int = 0
    confirmed: int = 0
    withdrawn: int = 0
    pending: int = 0
    universe_partial: bool = False


@dataclass(frozen=True, slots=True, kw_only=True)
class ExCodeCheck:
    """셈한 배당락일과 일봉의 락 구분을 견준 결과.

    @doc: knowledge/semantic/design/Data.md#176-배당락일
    """

    matched: int = 0
    mismatched: tuple[tuple[str, date, date, str | None], ...] = ()
    unexplained: tuple[tuple[str, date, str], ...] = ()
    uncovered: int = 0


@dataclass(slots=True)
class _Batch:
    fetches: list[DividendFetch] = field(default_factory=list)
    progress: dict[str, DividendProgress] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class _Ask:
    instrument: Instrument
    start: date


def dividend_universe(
    data_dir: str | os.PathLike[str], market: Market
) -> tuple[tuple[Instrument, ...], bool]:
    """원주가에 있던 종목과 2016년 뒤의 폐지 목록 종목, 그리고 폐지 종목이 빠졌을 수 있는지.

    @doc: knowledge/semantic/design/Data.md#175-채우기와-하루-갱신
    """
    ranges = RawDailyBarStore(data_dir).listed_ranges(market)
    found = {item.symbol: item for item in ranges}
    listed = DelistedList(data_dir).read(market)
    for entry in listed.entries if listed is not None else ():
        if entry.delisted_on >= DIVIDEND_FIRST_DAY and entry.symbol not in found:
            found[entry.symbol] = Instrument(
                market=market, symbol=entry.symbol, asset_class=entry.asset_class
            )
    # 2020년부터의 원주가에는 그 앞에 폐지된 종목이 없다. 다 덮은 폐지 목록이 있어야 빠짐이 없다.
    partial = listed is None or listed.coverage.partial
    return tuple(found[symbol] for symbol in sorted(found)), partial


class DividendCollector:
    """배당을 2016년부터 채우고, 가까운 기준일을 날마다 다시 받는다.

    @doc: knowledge/semantic/design/Data.md#175-채우기와-하루-갱신
    """

    def __init__(
        self,
        *,
        data_dir: str | os.PathLike[str],
        clock: Callable[[], datetime] | None = None,
        sleep: Callable[[float], None] | None = None,
        on_stop: Callable[[StopRecord], None] | None = None,
        flush_every: int = 100,
        market: Market = Market.KR,
    ) -> None:
        if flush_every < 1:
            raise ValueError(f"flush_every must be at least 1, got {flush_every}")
        self._data_dir = data_dir
        self._market = market
        self._flush_every = flush_every
        self._clock = clock if clock is not None else lambda: datetime.now(UTC)
        self._store = DividendStore(data_dir)
        self._progress = DividendProgressLog(data_dir)
        self._raw = RawDailyBarStore(data_dir)
        self._failed: list[str] = []
        self._guard = FailureGuard(
            collector=_COLLECTOR,
            stops=StopLog(data_dir),
            clock=self._clock,
            sleep=sleep,
            on_stop=on_stop,
            failures=FailureLog(data_dir),
        )

    @property
    def failed_so_far(self) -> tuple[str, ...]:
        """마지막 실행에서 지금까지 실패한 종목. 멈춤(CollectionStopped) 뒤에도 남는다."""
        return tuple(self._failed)

    def backfill(self, source: DividendSource) -> DividendResult:
        """다 받지 않은 종목마다 2016-01-01부터 오늘 + FUTURE_DAYS까지를 한 번 받는다."""
        guard = self._guard
        guard.start()
        universe, partial = guard.storage(lambda: dividend_universe(self._data_dir, self._market))
        progress = guard.storage(lambda: self._progress.read(self._market))
        asks = [
            _Ask(instrument=item, start=DIVIDEND_FIRST_DAY)
            for item in universe
            if item.symbol not in progress or progress[item.symbol].start > DIVIDEND_FIRST_DAY
        ]
        return self._run(source, asks, remember=True, partial=partial)

    def update(self, source: DividendSource) -> DividendResult:
        """지금 있는 종목과 다시 받을 종목의 가까운 기준일만 다시 받는다."""
        guard = self._guard
        guard.start()
        today = self._today()
        near = today - timedelta(days=UNDECIDED_DAYS)
        ranges = guard.storage(lambda: self._raw.listed_ranges(self._market))
        last_day = max((last for _, last in ranges.values()), default=None)
        pending = guard.storage(lambda: self._store.pending(self._market))
        starts: dict[str, date] = {
            item.symbol: near for item, (_, last) in ranges.items() if last == last_day
        }
        for symbol, day in pending.items():
            starts[symbol] = min(day, starts.get(symbol, near))
        known = {item.symbol: item for item in ranges}
        missing = [symbol for symbol in starts if symbol not in known]
        if missing:
            universe, _ = guard.storage(lambda: dividend_universe(self._data_dir, self._market))
            known |= {item.symbol: item for item in universe if item.symbol in missing}
        asks = [
            _Ask(instrument=known[symbol], start=start)
            for symbol, start in sorted(starts.items())
            if symbol in known
        ]
        return self._run(source, asks, remember=False, partial=False)

    def _run(
        self, source: DividendSource, asks: list[_Ask], *, remember: bool, partial: bool
    ) -> DividendResult:
        guard = self._guard
        ordered = guard.in_turn(asks, lambda ask: ask.instrument.symbol)
        end = self._today() + timedelta(days=FUTURE_DAYS)
        failed: list[str] = []
        self._failed = failed
        totals = {"done": 0, "added": 0, "confirmed": 0, "withdrawn": 0}
        empty: list[str] = []
        batch = _Batch()
        try:
            for ask in ordered:
                try:
                    fetch = self._fetch(source, ask, end)
                except MarketDataError as error:
                    if error.kind is not FailureKind.NOT_READY:
                        failed.append(ask.instrument.symbol)
                        if error.code == _CONFLICT:
                            _LOG.warning(
                                "dividend %s returned a key twice with different values",
                                ask.instrument.symbol,
                            )
                    continue
                batch.fetches.append(fetch)
                if remember:
                    batch.progress[fetch.symbol] = DividendProgress(
                        start=fetch.start, end=fetch.end, fetched_at=fetch.received_at
                    )
                if len(batch.fetches) >= self._flush_every:
                    self._flush(batch, totals, empty)
                    batch = _Batch()
        finally:
            self._flush(batch, totals, empty)
        pending = guard.storage(lambda: self._store.pending(self._market))
        if not failed:
            guard.finish()
        if failed:
            _LOG.warning("dividend failed for %d symbols", len(failed))
        _LOG.info(
            "dividend done=%d failed=%d added=%d confirmed=%d withdrawn=%d pending=%d",
            totals["done"],
            len(failed),
            totals["added"],
            totals["confirmed"],
            totals["withdrawn"],
            len(pending),
        )
        return DividendResult(
            done=totals["done"],
            failed=tuple(failed),
            empty_replies=tuple(empty),
            added=totals["added"],
            confirmed=totals["confirmed"],
            withdrawn=totals["withdrawn"],
            pending=len(pending),
            universe_partial=partial,
        )

    def _fetch(self, source: DividendSource, ask: _Ask, end: date) -> DividendFetch:
        instrument = ask.instrument

        def fetch() -> tuple[tuple[DividendRow, ...], datetime]:
            found = source.get_dividends(instrument, ask.start, end)
            received_at = self._clock()
            try:
                return tuple(_row(item) for item in found), received_at
            except (ValueError, TypeError) as error:
                raise storage_failure(error) from error

        rows, received_at = self._guard.call(
            fetch, symbol=instrument.symbol, key=instrument.symbol, skippable=True
        )
        # 원천이 고장 난 것이 아니므로 FailureGuard의 잇단 실패에 세지 않는다.
        _require_one_value_per_key(instrument.symbol, rows)
        return DividendFetch(
            symbol=instrument.symbol, start=ask.start, end=end, rows=rows, received_at=received_at
        )

    def _flush(self, batch: _Batch, totals: dict[str, int], empty: list[str]) -> None:
        if not batch.fetches:
            return
        result = self._guard.storage(lambda: self._store.record(self._market, batch.fetches))
        # 진행을 나중에 써야, 사이에 멈춰도 적지 않은 것을 받았다고 남기지 않는다.
        progress = {
            symbol: record
            for symbol, record in batch.progress.items()
            if symbol not in result.empty_replies
        }
        if progress:
            self._guard.storage(lambda: self._progress.put(self._market, progress))
        totals["done"] += len(batch.fetches) - len(result.empty_replies)
        totals["added"] += result.added
        totals["confirmed"] += result.confirmed
        totals["withdrawn"] += result.withdrawn
        empty.extend(result.empty_replies)
        for symbol in result.empty_replies:
            _LOG.warning("dividend %s came back empty, stored rows are kept", symbol)

    def _today(self) -> date:
        return self._clock().astimezone(self._market.timezone).date()


def compare_ex_codes(
    data_dir: str | os.PathLike[str], market: Market, start: date, end: date
) -> ExCodeCheck:
    """기준일이 start~end인 정해진 현금배당의 셈한 배당락일을 수정주가의 락 구분과 견준다.

    @doc: knowledge/semantic/design/Data.md#176-배당락일
    """
    dividends = [
        item
        for item in DividendStore(data_dir).read(market, start, end)
        if item.status is DividendStatus.DECLARED
        and (item.row.cash_per_share or item.row.cash_rate_percent)
    ]
    raw = RawDailyBarStore(data_dir)
    first = start - timedelta(days=14)
    last = end + timedelta(days=14)
    trading = sorted(raw.stored_days(market, first, last))
    adjusted = AdjustedDailyBarStore(data_dir)
    blocked = adjusted.incomplete_symbols(market)
    # 배당이 없다고 읽힌 종목의 배당 락도 세려고 저장된 모든 종목의 락 구분을 본다.
    listed = {item.symbol for item in raw.listed_ranges(market, first)}
    symbols = sorted((listed | {item.row.symbol for item in dividends}) - blocked)
    days = adjusted.read_days(market, first, last, symbols) if symbols else {}
    codes: dict[str, dict[date, str | None]] = {
        instrument.symbol: {
            day.day: (None if day.ex_code in (None, "00") else day.ex_code) for day in items
        }
        for instrument, items in days.items()
    }
    matched = uncovered = 0
    mismatched: list[tuple[str, date, date, str | None]] = []
    expected: set[tuple[str, date]] = set()
    for item in dividends:
        symbol, record_date = item.row.symbol, item.row.record_date
        ex_day = ex_dividend_date(record_date, trading)
        stored = codes.get(symbol, {})
        if ex_day is None or ex_day not in stored:
            uncovered += 1
            continue
        expected.add((symbol, ex_day))
        if stored[ex_day] in _DIVIDEND_EX_CODES:
            matched += 1
        else:
            mismatched.append((symbol, record_date, ex_day, stored[ex_day]))
    unexplained = [
        (symbol, day, code)
        for symbol, stored in sorted(codes.items())
        for day, code in sorted(stored.items())
        if start <= day <= end and code in _DIVIDEND_EX_CODES and (symbol, day) not in expected
    ]
    return ExCodeCheck(
        matched=matched,
        mismatched=tuple(mismatched),
        unexplained=tuple(unexplained),
        uncovered=uncovered,
    )


def _require_one_value_per_key(symbol: str, rows: Sequence[DividendRow]) -> None:
    """한 답에 같은 열쇠가 다른 값으로 두 번 오면 그 종목만의 실패(INSTRUMENT)로 낸다."""
    seen: dict[object, DividendRow] = {}
    for item in rows:
        if seen.setdefault(item.key, item) != item:
            raise MarketDataError(
                f"{symbol} returned {item.key} twice with different values",
                kind=FailureKind.INSTRUMENT,
                code=_CONFLICT,
            )


def _row(item: KisDividend) -> DividendRow:
    """공급원의 배당을 저장소의 행으로 바꾼다."""
    return DividendRow(
        symbol=item.symbol,
        name=item.name,
        record_date=item.record_date,
        kind=None if item.kind is None else str(item.kind),
        share_kind=None if item.share_kind is None else str(item.share_kind),
        share_kind_text=item.share_kind_text,
        cash_per_share=item.cash_per_share,
        cash_rate_percent=item.cash_rate_percent,
        face_value=item.face_value,
        stock_rate_percent=item.stock_rate_percent,
        pay_date=item.pay_date,
        stock_pay_date=item.stock_pay_date,
        odd_lot_pay_date=item.odd_pay_date,
    )


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m roboframework.collector.dividends",
        description="국내 배당을 2016년부터 채우거나 가까운 기준일을 다시 받는다(Data.md 17절).",
    )
    parser.add_argument("target", choices=("backfill", "update", "check-ex"))
    parser.add_argument("--data-dir", required=True, type=Path)
    parser.add_argument("--token-path", type=Path)
    parser.add_argument("--call-interval", type=float, default=0.07)
    parser.add_argument("--start", type=date.fromisoformat, default=DIVIDEND_FIRST_DAY)
    parser.add_argument("--end", type=date.fromisoformat)
    return parser


def main(
    argv: Sequence[str] | None = None,
    *,
    source_factory: Callable[[Path, float], object] | None = None,
    clock: Callable[[], datetime] | None = None,
) -> int:
    """명령을 실행하고 종료 코드를 돌려준다. source_factory와 clock은 시험에서 바꾼다.

    @doc: knowledge/semantic/design/Data.md#178-명령
    """
    from roboframework.collector.backfill import _live_source, _MissingKey

    parser = _parser()
    args = parser.parse_args(argv)
    now = (clock if clock is not None else lambda: datetime.now(UTC))()
    market = Market.KR
    if args.target == "check-ex":
        end = args.end if args.end is not None else now.astimezone(market.timezone).date()
        check = compare_ex_codes(args.data_dir, market, args.start, end)
        print(
            json.dumps(
                {
                    "matched": check.matched,
                    "mismatched": len(check.mismatched),
                    "unexplained": len(check.unexplained),
                    "uncovered": check.uncovered,
                    "mismatched_first": [
                        f"{symbol} {record.isoformat()} {ex.isoformat()} {code}"
                        for symbol, record, ex, code in check.mismatched[:50]
                    ],
                },
                ensure_ascii=False,
            )
        )
        return _EXIT_FINISHED
    if args.token_path is None:
        parser.error(f"{args.target} needs --token-path")
    factory = source_factory if source_factory is not None else _live_source
    try:
        source = factory(args.token_path, args.call_interval)
    except _MissingKey as missing:
        print(json.dumps({"missing_key": missing.args[0]}))
        return _EXIT_UNABLE
    if not callable(getattr(source, "get_dividends", None)):
        print(json.dumps({"error": "the source has no get_dividends"}))
        return _EXIT_UNABLE
    collector = DividendCollector(data_dir=args.data_dir, clock=clock)
    run = collector.backfill if args.target == "backfill" else collector.update
    try:
        result = run(source)  # type: ignore[arg-type]
    except CollectionStopped as stop:
        summary_on_stop = {"stopped": stop.reason, "failed": list(collector.failed_so_far)}
        print(json.dumps(summary_on_stop, ensure_ascii=False))
        return _EXIT_STOPPED
    summary = {
        "done": result.done,
        "failed": list(result.failed),
        "empty_replies": list(result.empty_replies),
        "added": result.added,
        "confirmed": result.confirmed,
        "withdrawn": result.withdrawn,
        "pending": result.pending,
        "universe_partial": result.universe_partial,
    }
    print(json.dumps(summary, ensure_ascii=False))
    return _EXIT_STOPPED if result.failed else _EXIT_FINISHED


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, stream=sys.stderr)
    sys.exit(main())
