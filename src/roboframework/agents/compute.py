"""하루에 에이전트 제안의 계산에 쓸 수 있는 시간(S69, 11절의 결정 7): 개장일 밤과 휴장일의 두 칸.

휴장일은 매매와 목표 서비스가 쓰는 휴장일 파일(`ROBOFRAMEWORK_MARKET_HOLIDAYS`)과 같은 것을 읽는다. 그 파일을 읽는
실험 모듈은 홀드아웃을 함께 가져오므로 가져오지 않고, 같은 모양을 여기서 읽는다.

@doc: knowledge/semantic/design/EngineAgents.md#133-설정
"""

import datetime as dt
import json
from collections.abc import Mapping
from pathlib import Path

from roboframework.agents.settings import AgentSettings

# 휴장일 파일을 가리키는 환경 변수(매매와 목표 서비스와 같은 이름).
# @doc: knowledge/semantic/design/EngineAgents.md#133-설정
MARKET_HOLIDAYS_ENV = "ROBOFRAMEWORK_MARKET_HOLIDAYS"
_MAX_BYTES = 1024 * 1024


def read_holidays(path: Path) -> Mapping[int, frozenset[dt.date]]:
    """휴장일 파일(해 → 평일 휴장일의 목록, 또는 `{"holidays": [...]}`, `_`로 시작하는 칸은 설명)을 읽는다.
    읽을 수 없거나 모양이 틀리면 ValueError.

    @doc: knowledge/semantic/design/EngineAgents.md#133-설정
    """
    try:
        raw = path.read_bytes()
        if len(raw) > _MAX_BYTES:
            raise ValueError("too large")
        content = json.loads(raw.decode("utf-8"))
    except (OSError, ValueError) as error:
        raise ValueError(f"cannot read the market holidays: {type(error).__name__}") from None
    if not isinstance(content, dict):
        raise ValueError("the market holidays must be a JSON object")
    years: dict[int, frozenset[dt.date]] = {}
    for key, value in content.items():
        if key.startswith("_"):
            continue
        if not (len(key) == 4 and key.isdecimal()):
            raise ValueError(f"{key!r} is not a year")
        listed = value.get("holidays", []) if isinstance(value, dict) else value
        if not isinstance(listed, list):
            raise ValueError(f"the holidays of {key} must be a list")
        days = set()
        for item in listed:
            try:
                day = dt.date.fromisoformat(item)
            except (TypeError, ValueError):
                raise ValueError(f"{item!r} in {key} is not a date") from None
            if day.year != int(key):
                raise ValueError(f"{day} is not in {key}")
            days.add(day)
        years[int(key)] = frozenset(days)
    return years


def is_market_day(day: dt.date, holidays: Mapping[int, frozenset[dt.date]]) -> bool | None:
    """평일이고 그해의 휴장일이 아니면 참, 주말이나 휴장일이면 거짓. 평일인데 그해를 모르면 None(짐작하지 않음).

    @doc: knowledge/semantic/design/EngineAgents.md#133-설정
    """
    if day.weekday() >= 5:
        return False
    if day.year not in holidays:
        return None
    return day not in holidays[day.year]


def compute_hours(day: dt.date, holidays: Mapping[int, frozenset[dt.date]], settings: AgentSettings) -> float:
    """그날 밤부터 다음 개장 전까지 제안의 계산에 쓸 수 있는 시간의 상한. 개장일이면 compute_hours_trading_night(4),
    휴장일(주말 포함)이면 compute_hours_holiday(12). 그해의 휴장일을 모르면 짧은 쪽(개장일)으로 본다.
    상한이지 채울 목표가 아니다.

    @doc: knowledge/semantic/design/EngineAgents.md#133-설정
    """
    if is_market_day(day, holidays) is False:
        return float(settings.compute_hours_holiday)
    return float(settings.compute_hours_trading_night)
