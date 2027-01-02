"""직전 거래일의 종가: 하루 묵은 종가, 50일 공백 뒤 일부만, 연휴 뒤 첫날, 모르는 해, 휴장일 파일, 지수의 빠진 날.

@doc: knowledge/semantic/design/Experiments.md#8-테스트
"""

import json
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path

import pytest

from roboframework.backtest import MissingIndexError, require_stored_indexes
from roboframework.experiments.targets import (
    RefusalReason,
    TargetsRefused,
    find_close_day,
)
from roboframework.experiments.trading_days import (
    CalendarUnknown,
    MarketHolidays,
    read_market_holidays,
)
from roboframework.market import AssetClass, Instrument, Market
from roboframework.storage import IndexCloseStore, RawDailyBarStore

# 저장소의 잠정 휴장일 파일(deploy/market-days-kr.json)과 같은 모양과 날.
HOLIDAYS = {
    "_note": "메모",
    "2026": {"holidays": ["2026-12-25", "2026-12-31"]},
    "2027": {"holidays": ["2027-01-01", "2027-02-08", "2027-02-09"], "late_open": {"2027-01-04": "10:00"}},
}


def _weekdays(start: date, end: date) -> list[date]:
    days = (start + timedelta(days=offset) for offset in range((end - start).days + 1))
    return [day for day in days if day.weekday() < 5]


@pytest.fixture
def calendar(tmp_path: Path) -> MarketHolidays:
    """2026년과 2027년을 아는 달력.

    @doc: knowledge/semantic/design/Experiments.md#8-테스트
    """
    path = tmp_path / "holidays.json"
    path.write_text(json.dumps(HOLIDAYS), encoding="utf-8")
    return read_market_holidays(path)


class TestPreviousTradingDayClose:
    """결정하는 날은 주문할 날의 직전 거래일이어야 한다. 아니면 빠진 날을 적고 거부한다.

    @doc: knowledge/semantic/design/Experiments.md#56-그날의-목표-비중
    """

    def test_after_the_holidays_the_day_before_them_is_right(self, calendar: MarketHolidays) -> None:
        # 2026-12-24 종가로 12월 28일(12-25 휴장, 주말 뒤) 목표를 만든다.
        index = _weekdays(date(2026, 12, 1), date(2026, 12, 24))
        assert calendar.previous_trading_day(date(2026, 12, 28)) == date(2026, 12, 24)
        assert find_close_day(date(2026, 12, 28), index, index, calendar=calendar) == date(2026, 12, 24)
        # 설 연휴(02-08, 02-09) 뒤 첫날과 새해 첫 개장일.
        lunar = _weekdays(date(2027, 1, 25), date(2027, 2, 5))
        assert find_close_day(date(2027, 2, 10), lunar, lunar, calendar=calendar) == date(2027, 2, 5)
        new_year = [date(2026, 12, 29), date(2026, 12, 30)]
        assert find_close_day(date(2027, 1, 4), new_year, new_year, calendar=calendar) == date(2026, 12, 30)

    def test_one_day_old_close_is_refused(self, calendar: MarketHolidays) -> None:
        index = _weekdays(date(2026, 12, 1), date(2026, 12, 23))
        with pytest.raises(TargetsRefused) as refused:
            find_close_day(date(2026, 12, 28), index, index, calendar=calendar)
        assert refused.value.reason is RefusalReason.STALE_CALENDAR
        assert "2026-12-24" in str(refused.value) and "2026-12-23" in str(refused.value)

    def test_a_close_on_a_listed_holiday_asks_to_fix_the_file(self, calendar: MarketHolidays) -> None:
        # 12-25를 쉬는 날로 적었는데 그날 종가가 있다.
        index = [*_weekdays(date(2026, 12, 1), date(2026, 12, 24)), date(2026, 12, 25)]
        with pytest.raises(TargetsRefused) as refused:
            find_close_day(date(2026, 12, 28), index, index, calendar=calendar)
        assert refused.value.reason is RefusalReason.STALE_CALENDAR
        assert "fix 2026-12-25 in the market holidays file" in str(refused.value)
        assert "collect" not in str(refused.value)

    def test_partly_filled_after_a_long_gap_is_refused(self, calendar: MarketHolidays) -> None:
        # 50일 동안 비었다가 앞쪽 며칠만 채워졌다. 예전 검사(10일 안)는 통과시켰다.
        index = _weekdays(date(2026, 9, 1), date(2026, 10, 2)) + _weekdays(date(2026, 11, 23), date(2026, 11, 27))
        with pytest.raises(TargetsRefused) as refused:
            find_close_day(date(2026, 12, 2), index, index, calendar=calendar)
        assert refused.value.reason is RefusalReason.STALE_CALENDAR
        assert "2026-12-01" in str(refused.value)

    def test_unknown_year_or_no_calendar_is_refused(self, calendar: MarketHolidays) -> None:
        index = _weekdays(date(2027, 12, 1), date(2027, 12, 30))
        with pytest.raises(CalendarUnknown):
            calendar.previous_trading_day(date(2028, 1, 3))
        for given in (calendar, None):
            with pytest.raises(TargetsRefused) as refused:
                find_close_day(date(2028, 1, 3), index, index, calendar=given)
            assert refused.value.reason is RefusalReason.UNKNOWN_CALENDAR
            assert not refused.value.reason.is_stale
        # 사람이 결정하는 날을 정하면 달력을 보지 않는다.
        assert find_close_day(date(2028, 1, 3), index, index, close=index[-1]) == index[-1]

    def test_holidays_file_shapes(self, tmp_path: Path) -> None:
        path = tmp_path / "holidays.json"
        path.write_text('{"2026": ["2026-12-25"], "_sources": []}', encoding="utf-8")
        assert not read_market_holidays(path).is_trading_day(date(2026, 12, 25))
        for wrong in ('{"2026": ["2027-01-01"]}', '{"2026": ["x"]}', '{"26": []}', "[", '{"2026": 1}'):
            path.write_text(wrong, encoding="utf-8")
            with pytest.raises(ValueError):
                read_market_holidays(path)
        with pytest.raises(ValueError):
            read_market_holidays(tmp_path / "missing.json")


class TestStoredIndexes:
    """require_stored_indexes: 원주가가 있는 모든 거래일에 지수 종가가 있어야 한다.

    @doc: knowledge/semantic/design/Experiments.md#8-테스트
    """

    def _store(self, folder: Path, days: list[date], index: dict[str, list[date]]) -> None:
        raw = RawDailyBarStore(folder)
        stock = Instrument(market=Market.KR, symbol="000001", asset_class=AssetClass.STOCK)
        for day in days:
            # 거래가 없던 종목 하나로 그날 원주가가 있게 한다.
            raw.replace_day(Market.KR, day, [], [stock], listed_shares={stock: 1000})
        for name, closes in index.items():
            IndexCloseStore(folder).update(Market.KR, name, {day: Decimal(300) for day in closes})

    def test_middle_gap_is_named_and_all_present_passes(self, tmp_path: Path) -> None:
        days = _weekdays(date(2026, 3, 2), date(2026, 3, 31))
        gap = [day for day in days if not date(2026, 3, 10) <= day <= date(2026, 3, 13)]
        self._store(tmp_path, days, {"KOSPI": days, "KOSPI200": gap})
        require_stored_indexes(tmp_path, ["KOSPI"], start=days[0], end=days[-1])
        with pytest.raises(MissingIndexError) as missing:
            require_stored_indexes(tmp_path, ["KOSPI", "KOSPI200"], start=days[0], end=days[-1])
        assert missing.value.name == "KOSPI200"
        assert "4 of the 22 days" in str(missing.value) and "first 2026-03-10" in str(missing.value)
        with pytest.raises(MissingIndexError, match="no close"):
            require_stored_indexes(tmp_path, ["KOSDAQ"], start=days[0], end=days[-1])
