"""휴장일 파일과 거래일의 단위 테스트.

@doc: knowledge/semantic/design/Deploy.md#71-단위-테스트
"""

import json
from datetime import date, time
from pathlib import Path

import pytest

from roboframework.services.market_days import MarketCalendar, MarketCalendarError


def _calendar(tmp_path: Path, content: object) -> MarketCalendar:
    path = tmp_path / "holidays.json"
    path.write_text(content if isinstance(content, str) else json.dumps(content))
    return MarketCalendar(path)


def test_weekdays_outside_the_list_are_trading_days(tmp_path: Path) -> None:
    """평일이면서 목록에 없으면 거래일이고, 주말과 목록의 날(연말 휴장 등)은 아니다.

    @doc: knowledge/semantic/design/Deploy.md#132-거래일과-휴장일
    """
    calendar = _calendar(tmp_path, {"2027": ["2027-01-01", "2027-12-31"]})

    assert calendar.is_trading_day(date(2027, 1, 4))
    assert not calendar.is_trading_day(date(2027, 1, 1))
    assert not calendar.is_trading_day(date(2027, 12, 31))
    assert not calendar.is_trading_day(date(2027, 1, 2))


def test_unknown_year_is_never_a_trading_day(tmp_path: Path) -> None:
    """파일에 없는 해는 거래일인지 모르므로 MarketCalendarError다.

    @doc: knowledge/semantic/design/Deploy.md#132-거래일과-휴장일
    """
    calendar = _calendar(tmp_path, {"2026": []})

    with pytest.raises(MarketCalendarError, match="no year 2027"):
        calendar.is_trading_day(date(2027, 1, 4))


@pytest.mark.parametrize(
    "content",
    ["not json", ["2027-01-01"], {"27": []}, {"2027": "2027-01-01"}, {"2027": ["01/01"]}, {"2027": ["2026-12-31"]}],
)
def test_broken_file_is_an_error(tmp_path: Path, content: object) -> None:
    """모양이 틀린 파일은 MarketCalendarError다.

    @doc: knowledge/semantic/design/Deploy.md#132-거래일과-휴장일
    """
    with pytest.raises(MarketCalendarError):
        _calendar(tmp_path, content).is_trading_day(date(2027, 1, 4))


def test_missing_file_is_an_error(tmp_path: Path) -> None:
    """파일이 없으면 MarketCalendarError다.

    @doc: knowledge/semantic/design/Deploy.md#132-거래일과-휴장일
    """
    with pytest.raises(MarketCalendarError, match="does not exist"):
        MarketCalendar(tmp_path / "none.json").is_trading_day(date(2027, 1, 4))


def test_late_opening_days_move_the_open_time(tmp_path: Path) -> None:
    """늦게 여는 날은 그 개장 시각, 다른 날은 09:00이다. 밑줄로 시작하는 이름은 메모로 건너뛴다.

    @doc: knowledge/semantic/design/Deploy.md#132-거래일과-휴장일
    """
    calendar = _calendar(
        tmp_path,
        {"_note": "x", "2027": {"holidays": ["2027-01-01"], "late_open": {"2027-01-04": "10:00"}}},
    )

    assert calendar.open_time(date(2027, 1, 4)) == time(10)
    assert calendar.open_time(date(2027, 1, 5)) == time(9)
    assert not calendar.is_trading_day(date(2027, 1, 1))
    assert calendar.is_trading_day(date(2027, 1, 4))


@pytest.mark.parametrize(
    "year",
    [{"late_open": {"2027-01-04": "8:00"}}, {"late_open": {"2027-01-04": "soon"}}, {"other": []}, {"holidays": "x"}],
)
def test_bad_late_opening_is_an_error(tmp_path: Path, year: object) -> None:
    """09:00보다 이르거나 시각이 아닌 개장, 모르는 이름은 MarketCalendarError다.

    @doc: knowledge/semantic/design/Deploy.md#132-거래일과-휴장일
    """
    with pytest.raises(MarketCalendarError):
        _calendar(tmp_path, {"2027": year}).open_time(date(2027, 1, 4))


def test_the_provisional_file_in_the_repository_reads(tmp_path: Path) -> None:
    """저장소의 잠정 파일을 읽을 수 있고, 2027-01-04는 10시에 연다.

    @doc: knowledge/semantic/design/Deploy.md#132-거래일과-휴장일
    """
    calendar = MarketCalendar(Path(__file__).resolve().parents[4] / "deploy" / "market-days-kr.json")

    assert not calendar.is_trading_day(date(2026, 10, 5))
    assert calendar.is_trading_day(date(2026, 10, 6))
    assert calendar.open_time(date(2026, 10, 6)) == time(9)
    assert not calendar.is_trading_day(date(2026, 10, 9))
    assert not calendar.is_trading_day(date(2026, 12, 31))
    assert calendar.open_time(date(2027, 1, 4)) == time(10)
    assert not calendar.is_trading_day(date(2027, 9, 15))
    assert calendar.is_trading_day(date(2027, 1, 5))
