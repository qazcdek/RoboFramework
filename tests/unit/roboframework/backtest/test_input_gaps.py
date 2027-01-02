"""시세 밖의 입력이 빈 비율: 검사의 길과 같은 빈 자리, 까닭, 해마다의 값, 거절.

@doc: knowledge/semantic/design/Backtest.md#10-테스트
"""

import shutil
from collections.abc import Callable, Mapping
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from pathlib import Path

import pytest

from roboframework.backtest import EarlyDataError, PastMarketData, StoredDailyMarketData
from roboframework.backtest import input_gaps as module
from roboframework.backtest.base_universe import find_base_universes
from roboframework.backtest.input_gaps import MEASURED_INPUTS, GapReason, measure_input_gaps
from roboframework.market import AssetClass, Bar, BarInterval, Instrument, Market
from roboframework.storage import AdjustedDailyBarStore, AdjustedDay, IndexCloseStore, RawDailyBarStore, SecurityGroupStore
from roboframework.storage.backfill import BackfillStatus, BackfillStatusLog
from roboframework.storage.flows import FlowDataset, FlowFetch, FlowProgressLog, FlowRow, FlowStore, flow_value_names

KR = Market.KR
INVESTOR, CREDIT, LOAN = FlowDataset.INVESTOR, FlowDataset.CREDIT, FlowDataset.LOAN
STOCKS = [Instrument(market=KR, symbol=f"{number:06d}", asset_class=AssetClass.STOCK) for number in range(1, 11)]
FULL, NO_LOAN, NO_DAY, HALTED, NOT_ASKED, LATE, NO_VALUE, DELISTED, HOLE, LAST = STOCKS
# 거래대금이 가장 크지만 증권그룹이 저장되지 않은 주식.
UNKNOWN = Instrument(market=KR, symbol="000011", asset_class=AssetClass.STOCK)
STOCKS.append(UNKNOWN)
BACKFILLED = datetime(2025, 6, 1, tzinfo=UTC)
# 기준일이 이날부터면 그때 알던 판을 쓴다.
SINCE = date(2024, 12, 20)
# 해가 바뀌는 곳의 휴장일. 12월 30일의 줄이 휴장일에 와도 다음 거래일 아침에는 안다.
CLOSED = {date(2025, 1, 1), date(2025, 1, 2), date(2025, 1, 3)}
BEFORE_HOLIDAY = date(2024, 12, 30)


def _weekdays(first: date, last: date) -> list[date]:
    days = [first + timedelta(days=step) for step in range((last - first).days + 1)]
    return [day for day in days if day.weekday() < 5 and day not in CLOSED]


DAYS = _weekdays(date(2024, 6, 3), date(2025, 2, 14))
GONE = date(2025, 1, 15)
HALT = date(2024, 12, 18)
START, END = date(2024, 12, 16), date(2025, 2, 12)


def _bar(item: Instrument, day: date, close: int) -> Bar:
    price = Decimal(close)
    return Bar(
        instrument=item, interval=BarInterval.DAY, start=datetime.combine(day, time(0), tzinfo=KR.timezone), open=price,
        high=price, low=price, close=price, volume=Decimal(1000 + item.symbol.count("0")),
    )  # fmt: skip


def _write_prices(folder: Path, days: list[date], close: int = 1000) -> None:
    raw = RawDailyBarStore(folder)
    adjusted: dict[Instrument, list[AdjustedDay]] = {item: [] for item in STOCKS}
    for day in days:
        listed = [item for item in STOCKS if item != DELISTED or day <= GONE]
        halted = [HALTED] if day == HALT else []
        bars = {item: _bar(item, day, close + days.index(day)) for item in listed if item not in halted}
        raw.replace_day(KR, day, list(bars.values()), halted, listed_shares=dict.fromkeys(listed, 1000))
        for item in listed:
            adjusted[item].append(AdjustedDay(day=day, bar=bars.get(item)))
    AdjustedDailyBarStore(folder).replace(KR, adjusted)
    IndexCloseStore(folder).update(KR, "KOSPI", dict.fromkeys(days, Decimal(2600)))
    IndexCloseStore(folder).update(KR, "CD91", dict.fromkeys(days, Decimal("3.5")))
    SecurityGroupStore(folder).update(KR, {item.symbol: "ST" for item in STOCKS if item != UNKNOWN})


def _fetch(
    dataset: FlowDataset, item: Instrument, days: list[date], moment: datetime, blank: Mapping[date, str]
) -> FlowFetch:
    rows = []
    for day in days:
        values: dict[str, object] = {
            name: Decimal(0) if name.endswith("percent") else 0 for name in flow_value_names(dataset)
        }
        if day in blank:
            values[blank[day]] = None
        rows.append(FlowRow(dataset=dataset, symbol=item.symbol, day=day, known_on=day, values=values))
    return FlowFetch(dataset=dataset, symbol=item.symbol, start=days[0], end=days[-1], rows=tuple(rows), received_at=moment)


# 까닭마다의 기준일.
MISSING, EMPTY, DELAYED = date(2025, 1, 7), date(2025, 1, 8), date(2025, 1, 22)


def _write_flows(folder: Path, days: list[date]) -> None:
    store, log = FlowStore(folder), FlowProgressLog(folder)
    for dataset in (INVESTOR, CREDIT, LOAN):
        fetches = []
        asked = {}
        for item in STOCKS:
            own = [day for day in days if item != DELISTED or day <= GONE]
            if dataset is CREDIT and item == NOT_ASKED:
                continue
            asked[item.symbol] = [(own[0], own[-1])]
            if dataset is LOAN and item == NO_LOAN:
                continue
            gone = {MISSING} if dataset is INVESTOR and item == NO_DAY else set()
            late = {DELAYED} if dataset is INVESTOR and item == LATE else set()
            blank = {EMPTY: "pension_net_qty"} if dataset is INVESTOR and item == NO_VALUE else {}
            # 모으기 시작한 날 앞은 한꺼번에 채웠고, 그 뒤는 그날 저녁에 받았다.
            filled = [day for day in own if day < SINCE and day not in gone]
            fetches.append(_fetch(dataset, item, filled, BACKFILLED, blank))
            for day in own:
                if day >= SINCE and day not in gone:
                    wait = 5 if day in late else 3 if day == BEFORE_HOLIDAY else 0
                    moment = datetime.combine(day, time(19), tzinfo=KR.timezone) + timedelta(days=wait)
                    fetches.append(_fetch(dataset, item, [day], moment, blank))
        store.record(KR, dataset, fetches)
        log.add(KR, dataset, asked, BACKFILLED)
        if days[-1] > SINCE:
            log.start_daily(KR, dataset, SINCE)


@pytest.fixture(scope="module")
def folder(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """종목마다 까닭이 하나씩 다른 저장소.

    @doc: knowledge/semantic/design/Backtest.md#10-테스트
    """
    path = tmp_path_factory.mktemp("data")
    _write_prices(path, DAYS)
    _write_flows(path, DAYS)
    return path


def _tree(folder: Path) -> dict[str, tuple[bytes, int]]:
    return {str(path): (path.read_bytes(), path.stat().st_mtime_ns) for path in sorted(folder.rglob("*")) if path.is_file()}


def test_the_blanks_are_those_of_the_screening(folder: Path) -> None:
    """한 번에 모든 종목과 날을 읽은 검사의 길과 날마다 빈 종목의 수가 같고, 저장소를 바꾸지 않으며 다시 재면 같다.

    @doc: knowledge/semantic/design/Backtest.md#620-시세-밖의-입력이-빈-비율
    """
    before = _tree(folder)
    gaps = measure_input_gaps(folder, START, END)
    assert _tree(folder) == before
    assert gaps.unknown_groups == (UNKNOWN.symbol,)
    assert measure_input_gaps(folder, START, END) == gaps
    past = PastMarketData(StoredDailyMarketData(folder, end=END), END)
    days = [day for day in DAYS if START <= day <= END]
    universes = find_base_universes(past, days)
    series = past.daily_series(external=MEASURED_INPUTS)
    assert set(gaps.inputs) == set(MEASURED_INPUTS) and len(MEASURED_INPUTS) == 7 and "short_volume" not in gaps.inputs
    assert gaps.universe_sizes == {day: len(universes[day]) for day in days}
    for name, gap in gaps.inputs.items():
        for day in days:
            values = [dict(series[item].external)[name][series[item].days.index(day)] for item in universes[day]]
            assert gap.days[day] == values.count(None) / len(values), (name, day)


def _where(folder: Path, name: str, reason: GapReason) -> list[date]:
    """그 까닭이 있는 날들. 하루씩 재어 찾지 않도록 날마다의 비율과 기간의 까닭을 함께 본다."""
    gap = measure_input_gaps(folder, START, END, inputs=[name]).inputs[name]
    assert gap.total.reasons[reason] > 0
    return [day for day, share in gap.days.items() if share]


def _after(day: date, delay: int) -> date:
    return DAYS[DAYS.index(day) + delay]


def test_reasons(folder: Path) -> None:
    """까닭마다 늦춤만큼 뒤의 날에 비고, 까닭의 몫을 더하면 비율이다.

    @doc: knowledge/semantic/design/Backtest.md#620-시세-밖의-입력이-빈-비율
    """
    gaps = measure_input_gaps(folder, START, END)
    # 거래정지, 그날만 없음, 늦게 옴은 하루 뒤에 하루씩이다.
    foreign = _where(folder, "foreign_net", GapReason.LATE)
    assert foreign == [_after(HALT, 1), _after(MISSING, 1), _after(DELAYED, 1)]
    pension = _where(folder, "pension_net", GapReason.EMPTY_VALUE)
    assert pension == [_after(HALT, 1), _after(MISSING, 1), _after(EMPTY, 1), _after(DELAYED, 1)]

    def reasons(name: str) -> set[GapReason]:
        return {reason for reason, share in gaps.inputs[name].total.reasons.items() if share}

    assert reasons("foreign_net") == {GapReason.HALTED, GapReason.MISSING_DAY, GapReason.LATE}
    assert reasons("pension_net") == {GapReason.HALTED, GapReason.MISSING_DAY, GapReason.LATE, GapReason.EMPTY_VALUE}
    assert reasons("lending_balance") == {GapReason.HALTED, GapReason.NO_ROW_EVER}
    assert reasons("credit_ratio") == reasons("credit_balance") == {GapReason.HALTED, GapReason.NOT_COLLECTED}
    # 거래정지는 한 종목의 하루뿐이다. 해의 첫 며칠도 앞 해의 거래를 보고 가른다.
    halted = gaps.inputs["lending_balance"].total.reasons[GapReason.HALTED]
    assert halted == pytest.approx(0.1 / len(gaps.universe_sizes))
    # 줄이 없는 종목은 날마다 비고 0으로 읽히지 않는다. 줄이 있고 값이 0인 종목은 비지 않는다.
    assert all(share >= 0.1 for share in gaps.inputs["lending_balance"].days.values())
    assert gaps.inputs["lending_balance"].without_any_row == (NO_LOAN.symbol,)
    assert all(not gap.without_any_row for name, gap in gaps.inputs.items() if name != "lending_balance")
    # 폐지된 종목은 마지막 날까지 들고 그 뒤로는 종목군에 없다.
    assert gaps.universe_sizes[GONE] == 10 and gaps.universe_sizes[_after(GONE, 1)] == 9
    for gap in gaps.inputs.values():
        assert list(gap.years) == [2024, 2025]
        assert gap.total.share == pytest.approx(sum(gap.days.values()) / len(gap.days))
        for year, share in gap.years.items():
            own = [value for day, value in gap.days.items() if day.year == year]
            assert share.share == pytest.approx(sum(own) / len(own))
        for share in (gap.total, *gap.years.values()):
            assert sum(share.reasons.values()) == pytest.approx(share.share)


def test_the_data_begins_later_than_the_prices(folder: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """자료의 첫날보다 앞이 기준일이면 창이 모자란 것이고 종목의 탓이 아니다.

    @doc: knowledge/semantic/design/Backtest.md#620-시세-밖의-입력이-빈-비율
    """
    monkeypatch.setattr(module, "FLOW_FIRST_DAY", date(2099, 1, 1))
    gap = measure_input_gaps(folder, START, END, inputs=["lending_balance"]).inputs["lending_balance"]
    assert {reason for reason, share in gap.total.reasons.items() if share} == {GapReason.BEFORE_START}


def test_days_without_a_universe(folder: Path) -> None:
    """창이 차기 앞의 날은 재지 않고 따로 적는다. 모두 그러면 거절한다.

    @doc: knowledge/semantic/design/Backtest.md#620-시세-밖의-입력이-빈-비율
    """
    said: list[str] = []
    gaps = measure_input_gaps(folder, date(2024, 11, 1), END, inputs=["foreign_net"], on_progress=said.append)
    assert gaps.days_without_universe and gaps.universe_sizes
    assert max(gaps.days_without_universe) < min(gaps.universe_sizes)
    assert gaps.inputs["foreign_net"].days.keys() == gaps.universe_sizes.keys()
    assert any("2025: foreign_net" in line for line in said)
    with pytest.raises(ValueError, match="has a universe"):
        measure_input_gaps(folder, DAYS[0], DAYS[5])


def test_later_prices_are_not_read(folder: Path, tmp_path: Path) -> None:
    """기간 뒤의 시세를 바꿔도 같다. 앞으로의 수익률이 들지 않는다.

    @doc: knowledge/semantic/design/Backtest.md#620-시세-밖의-입력이-빈-비율
    """
    end = date(2025, 1, 31)
    other = tmp_path / "other"
    shutil.copytree(folder, other)
    raw = RawDailyBarStore(other)
    for day in DAYS:
        if day > end:
            raw.replace_day(KR, day, [_bar(FULL, day, 9000)], [], listed_shares={FULL: 1000})
    assert measure_input_gaps(other, START, end) == measure_input_gaps(folder, START, end)


def test_early_days(tmp_path: Path) -> None:
    """2020년 앞의 기간은 채우기 표시가 있어야 하고, 살아남은 종목뿐이면 알고 켜야 한다.

    @doc: knowledge/semantic/design/Backtest.md#620-시세-밖의-입력이-빈-비율
    """
    days = _weekdays(date(2019, 6, 3), date(2020, 1, 10))
    _write_prices(tmp_path, days)
    _write_flows(tmp_path, days)

    def measure(start: date = date(2019, 12, 23), **options: bool) -> module.InputGaps:
        return measure_input_gaps(tmp_path, start, days[-1], inputs=["lending_balance"], **options)

    with pytest.raises(EarlyDataError, match="no backfill status"):
        measure()
    BackfillStatusLog(tmp_path).write(KR, BackfillStatus(first_day=days[0], survivors_only=True))
    with pytest.raises(EarlyDataError, match="only the survivors"):
        measure()
    gaps = measure(accept_survivors_only=True)
    assert list(gaps.inputs["lending_balance"].years) == [2019, 2020]
    assert gaps.early_data is not None and gaps.early_data.survivors_only
    # 2020년부터의 기간은 검사처럼 그 앞을 읽지 않아 창이 차지 않는다.
    with pytest.raises(ValueError, match="has a universe"):
        measure(date(2020, 1, 2))


@pytest.mark.parametrize(
    ("options", "message"),
    [
        ({"start": END, "end": START}, "must not be after"),
        ({"inputs": []}, "at least one"),
        ({"inputs": ["close"]}, "unknown external inputs"),
        ({"inputs": ["short_volume"]}, "no short_sale data"),
        ({"start": date(2025, 3, 3), "end": date(2025, 3, 7)}, "no prices are stored"),
    ],
)
def test_refusals(folder: Path, options: Mapping[str, object], message: str) -> None:
    """잴 수 없는 요청은 까닭을 말한다.

    @doc: knowledge/semantic/design/Backtest.md#620-시세-밖의-입력이-빈-비율
    """
    measure: Callable = measure_input_gaps
    given = {"start": START, "end": END, **options}
    with pytest.raises(ValueError, match=message):
        measure(folder, given.pop("start"), given.pop("end"), **given)
