"""매매 서비스의 거래일(평일이면서 휴장일 파일에 없는 날)과 그날의 개장 시각.

@doc: knowledge/semantic/design/Deploy.md#132-거래일과-휴장일
"""

import json
from dataclasses import dataclass
from datetime import date, time
from pathlib import Path

HOLIDAYS_ENV = "ROBOFRAMEWORK_MARKET_HOLIDAYS"
# 늦게 여는 날이 아닌 날의 정규장 개장 시각.
REGULAR_OPEN = time(9, 0)


@dataclass(frozen=True, slots=True)
class _Year:
    holidays: frozenset[date]
    late_open: dict[date, time]


class MarketCalendarError(Exception):
    """휴장일 파일을 읽을 수 없거나, 모양이 틀리거나, 그해가 없다. 그날은 거래일로 보지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#132-거래일과-휴장일
    """


class MarketCalendar:
    """휴장일 파일 하나. 물을 때마다 파일을 다시 읽는다.

    @doc: knowledge/semantic/design/Deploy.md#132-거래일과-휴장일
    """

    def __init__(self, path: Path) -> None:
        self._path = Path(path)

    @property
    def path(self) -> Path:
        return self._path

    def is_trading_day(self, day: date) -> bool:
        """평일이면서 휴장일이 아니면 참. 그해를 모르면 MarketCalendarError다.

        @doc: knowledge/semantic/design/Deploy.md#132-거래일과-휴장일
        """
        return day.weekday() < 5 and day not in self._year(day).holidays

    def open_time(self, day: date) -> time:
        """그날 정규장의 개장 시각. 늦게 여는 날이 아니면 09:00이다. 그해를 모르면 MarketCalendarError다.

        @doc: knowledge/semantic/design/Deploy.md#132-거래일과-휴장일
        """
        return self._year(day).late_open.get(day, REGULAR_OPEN)

    def _year(self, day: date) -> _Year:
        years = self._read()
        year = str(day.year)
        if year not in years:
            raise MarketCalendarError(f"the holiday file {self._path} has no year {year}")
        return years[year]

    def _read(self) -> dict[str, _Year]:
        try:
            data = json.loads(self._path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            raise MarketCalendarError(f"the holiday file {self._path} does not exist") from None
        except (OSError, UnicodeDecodeError) as error:
            raise MarketCalendarError(
                f"cannot read the holiday file {self._path}: {type(error).__name__}"
            ) from None
        except json.JSONDecodeError:
            raise MarketCalendarError(f"the holiday file {self._path} is not JSON") from None
        if not isinstance(data, dict):
            raise MarketCalendarError(f"the holiday file {self._path} must be an object of years")
        years: dict[str, _Year] = {}
        for year, value in data.items():
            # 밑줄로 시작하는 이름은 사람이 읽는 메모다.
            if isinstance(year, str) and year.startswith("_"):
                continue
            if not (isinstance(year, str) and len(year) == 4 and year.isdigit()):
                raise MarketCalendarError(f"{year!r} in {self._path} is not a year")
            years[year] = self._parse_year(year, value)
        return years

    def _parse_year(self, year: str, value: object) -> _Year:
        if isinstance(value, list):
            return _Year(frozenset(self._day(year, text) for text in value), {})
        if not isinstance(value, dict) or set(value) - {"holidays", "late_open"}:
            raise MarketCalendarError(
                f"the year {year} in {self._path} must list days or hold holidays and late_open"
            )
        days = value.get("holidays", [])
        late = value.get("late_open", {})
        if not isinstance(days, list) or not isinstance(late, dict):
            raise MarketCalendarError(f"the year {year} in {self._path} has a wrong shape")
        opens: dict[date, time] = {}
        for text, clock in late.items():
            try:
                at = time.fromisoformat(clock)
            except (TypeError, ValueError):
                raise MarketCalendarError(f"{clock!r} in {self._path} is not a time") from None
            if not REGULAR_OPEN < at < time(15, 30):
                raise MarketCalendarError(f"late opening {clock} in {self._path} must be after 09:00")
            opens[self._day(year, text)] = at
        return _Year(frozenset(self._day(year, text) for text in days), opens)

    def _day(self, year: str, text: object) -> date:
        try:
            day = date.fromisoformat(text)  # type: ignore[arg-type]
        except (TypeError, ValueError):
            raise MarketCalendarError(f"{text!r} in {self._path} is not a date") from None
        if str(day.year) != year:
            raise MarketCalendarError(f"{text} in {self._path} is not in {year}")
        return day
