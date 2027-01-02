"""거래일 달력: 휴장일 파일을 읽어 주문할 날의 직전 거래일을 구한다.

@doc: knowledge/semantic/design/Experiments.md#56-그날의-목표-비중
"""

import json
import os
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path
from typing import Protocol

# 휴장일 파일을 가리키는 환경 변수. 목표 서비스와 매매 서비스가 쓰는 것과 같다.
# @doc: knowledge/semantic/design/Experiments.md#56-그날의-목표-비중
MARKET_HOLIDAYS_VARIABLE = "ROBOFRAMEWORK_MARKET_HOLIDAYS"


class CalendarUnknown(Exception):
    """달력이 그해의 휴장일을 모른다. 짐작하지 않는다.

    @doc: knowledge/semantic/design/Experiments.md#56-그날의-목표-비중
    """


class TradingCalendar(Protocol):
    """직전 거래일을 주는 달력. 그해를 모르면 CalendarUnknown을 낸다.

    @doc: knowledge/semantic/design/Experiments.md#56-그날의-목표-비중
    """

    def previous_trading_day(self, day: date) -> date:
        """day 앞의 가장 늦은 거래일."""
        ...


@dataclass(frozen=True, slots=True)
class MarketHolidays:
    """해마다의 평일 휴장일. 거래일은 평일이면서 그해의 휴장일이 아닌 날이다.

    @doc: knowledge/semantic/design/Experiments.md#56-그날의-목표-비중
    """

    years: Mapping[int, frozenset[date]]

    def is_trading_day(self, day: date) -> bool:
        """그날이 거래일이면 참. 그해를 모르면 CalendarUnknown."""
        if day.year not in self.years:
            raise CalendarUnknown(f"the market holidays of {day.year} are not known")
        return day.weekday() < 5 and day not in self.years[day.year]

    def previous_trading_day(self, day: date) -> date:
        """day 앞의 가장 늦은 거래일. 거슬러 가다 모르는 해를 만나면 CalendarUnknown."""
        found = day - timedelta(days=1)
        while not self.is_trading_day(found):
            found -= timedelta(days=1)
        return found


def read_market_holidays(path: str | os.PathLike[str]) -> MarketHolidays:
    """휴장일 파일(Deploy.md 13.2의 JSON)을 읽는다. 읽을 수 없거나 모양이 틀리면 ValueError.

    @doc: knowledge/semantic/design/Experiments.md#56-그날의-목표-비중
    """
    try:
        content = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise ValueError(f"cannot read the market holidays {path}: {error}") from None
    if not isinstance(content, dict):
        raise ValueError(f"the market holidays {path} must be a JSON object")
    years: dict[int, frozenset[date]] = {}
    for key, value in content.items():
        if key.startswith("_"):
            continue
        if not (len(key) == 4 and key.isdecimal()):
            raise ValueError(f"{path}: {key!r} is not a year")
        year = int(key)
        listed = value.get("holidays", []) if isinstance(value, dict) else value
        if not isinstance(listed, list):
            raise ValueError(f"{path}: the holidays of {year} must be a list")
        days = set()
        for item in listed:
            try:
                day = date.fromisoformat(item)
            except (TypeError, ValueError):
                raise ValueError(f"{path}: {item!r} in {year} is not a date") from None
            if day.year != year:
                raise ValueError(f"{path}: {day} is not in {year}")
            days.add(day)
        years[year] = frozenset(days)
    return MarketHolidays(years)
