"""제안 실행기의 계산 창(7절, 16.6): 언제 새 제안을 시작해도 되는지와 끝날 어림.

창은 개장일 밤 21:00부터(늦어도 다음 날 01:00까지), 휴장일 10:00부터(늦어도 22:00까지)이고 길이는 결정 7의 시간
(`compute_hours_trading_night`, `compute_hours_holiday`)이다. 주말 창은 숙제가 돌지 않을 때만이고, 숙제가 도는지는
숙제의 계산 잠금(HOMEWORK_LOCK_NAME)으로 본다. 개장일의 08:00~18:00에는 어떤 창도 시작하지 않는다.

@doc: knowledge/semantic/design/EngineAgents.md#166-계산-창
"""

import datetime as dt
from collections.abc import Callable, Mapping
from dataclasses import dataclass

from roboframework.agents.compute import is_market_day
from roboframework.agents.settings import AgentSettings

# 제안의 종류마다 끝날 어림(초). 실험은 2026-12에 잰 약 16분에 넉넉히 더한 값이다.
# @doc: knowledge/semantic/design/EngineAgents.md#166-계산-창
ESTIMATE_SECONDS: Mapping[str, int] = {"screening": 15 * 60, "experiment": 25 * 60, "allocation": 40 * 60}
# 숙제의 계산 잠금 파일의 이름. 기록 폴더(`ROBOFRAMEWORK_JOURNAL_DIR`) 옆의 `homework/` 안에 둔다(숙제의 폴더).
# @doc: knowledge/semantic/design/EngineAgents.md#166-계산-창
HOMEWORK_LOCK_NAME = "compute.lock"
_KST = dt.timezone(dt.timedelta(hours=9))


@dataclass(frozen=True)
class Window:
    """계산 창 하나: 시작과 끝(KST), 종류(`trading_night`, `holiday`, `weekend`).

    @doc: knowledge/semantic/design/EngineAgents.md#166-계산-창
    """

    start: dt.datetime
    end: dt.datetime
    kind: str


def quiet_hours(moment: dt.datetime, holidays: Mapping[int, frozenset[dt.date]]) -> bool:
    """어떤 창도 시작하지 않는 때: 개장일(그해를 모르는 평일도 개장일로 봄)의 08:00~18:00. 시장이 열리는 시간과
    08:00~16:00(늦게 여는 날, 시간 외 거래, 하루 매매의 일)을 넉넉히 덮는다. 휴장일과 주말은 시장이 열리지 않으므로
    창(10:00~22:00)이 정한다(사용자의 "휴장일에 12시간까지").

    @doc: knowledge/semantic/design/EngineAgents.md#166-계산-창
    """
    local = moment.astimezone(_KST)
    hour = local.hour + local.minute / 60
    return is_market_day(local.date(), holidays) is not False and 8 <= hour < 18


def compute_window(moment: dt.datetime, holidays: Mapping[int, frozenset[dt.date]], settings: AgentSettings, *,
                   homework_idle: Callable[[], bool]) -> Window | None:
    """moment가 든 계산 창. 없으면 None. 개장일 D의 창은 D 21:00부터 compute_hours_trading_night시간(늦어도 D+1
    01:00), 휴장일의 창은 10:00부터 compute_hours_holiday시간(늦어도 22:00)이다. 그해의 휴장일을 모르면 개장일로 본다.
    토·일의 창은 homework_idle()이 참일 때만 연다. 개장일의 08:00~18:00(quiet_hours)에는 창이 없다.

    @doc: knowledge/semantic/design/EngineAgents.md#166-계산-창
    """
    local = moment.astimezone(_KST)
    if quiet_hours(local, holidays):
        return None
    today = local.date()
    for day in (today - dt.timedelta(days=1), today):
        market = is_market_day(day, holidays) is not False
        if market:
            start = dt.datetime.combine(day, dt.time(21), _KST)
            cap = dt.datetime.combine(day + dt.timedelta(days=1), dt.time(1), _KST)
            end = min(start + dt.timedelta(hours=settings.compute_hours_trading_night), cap)
            kind = "trading_night"
        else:
            start = dt.datetime.combine(day, dt.time(10), _KST)
            end = min(start + dt.timedelta(hours=settings.compute_hours_holiday),
                      dt.datetime.combine(day, dt.time(22), _KST))
            kind = "weekend" if day.weekday() >= 5 else "holiday"
        if start <= local < end:
            if kind == "weekend" and not homework_idle():
                return None
            return Window(start, end, kind)
    return None


def fits(window: Window | None, moment: dt.datetime, kind: str) -> bool:
    """그 종류의 제안을 지금 시작하면 끝날 어림(ESTIMATE_SECONDS)이 창의 끝 안인지.

    @doc: knowledge/semantic/design/EngineAgents.md#166-계산-창
    """
    if window is None:
        return False
    return moment + dt.timedelta(seconds=ESTIMATE_SECONDS[kind]) <= window.end
