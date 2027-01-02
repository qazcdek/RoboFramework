"""제안 실행기의 계산 창(7절, 16.6): 언제 새 제안을 시작해도 되는지와 끝날 어림.

창은 개장일 밤 21:00부터(늦어도 다음 날 01:00까지), 휴장일 10:00부터(늦어도 22:00까지)이고 길이는 결정 7의 시간
(`compute_hours_trading_night`, `compute_hours_holiday`)이다. 주말 창은 숙제가 돌지 않을 때만이고, 숙제가 도는지는
숙제의 계산 잠금(HOMEWORK_LOCK_NAME)으로 본다. 실행기는 어느 창이든 그 잠금을 쥐어야 열고, 사람이 건 숙제가 기다리면
(HOMEWORK_WANTED_NAME) 일 하나를 마친 뒤 닫는다. 개장일의 08:00~18:00에는 어떤 창도 시작하지 않는다.

@doc: knowledge/semantic/design/EngineAgents.md#166-계산-창
"""

import datetime as dt
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path

from roboframework.agents.compute import is_market_day
from roboframework.agents.settings import AgentSettings

# 제안의 종류마다 끝날 어림(초). 실험은 2026-12에 잰 약 16분에 넉넉히 더한 값이다.
# @doc: knowledge/semantic/design/EngineAgents.md#166-계산-창
ESTIMATE_SECONDS: Mapping[str, int] = {"screening": 15 * 60, "experiment": 25 * 60, "allocation": 40 * 60,
                                        "tool_check": 10 * 60, "column": 30 * 60}
# 숙제의 계산 잠금 파일의 이름. 기록 폴더(`ROBOFRAMEWORK_JOURNAL_DIR`) 옆의 `homework/` 안에 둔다(숙제의 폴더).
# @doc: knowledge/semantic/design/EngineAgents.md#166-계산-창
HOMEWORK_LOCK_NAME = "compute.lock"
# 사람이 건 숙제가 잠금을 기다린다는 표시 파일(같은 폴더). 숙제가 기다리는 동안 새로 고치고 얻으면 지운다.
# @doc: knowledge/semantic/design/EngineAgents.md#166-계산-창
HOMEWORK_WANTED_NAME = "compute.wanted"
# 한 달마다의 다시 학습이 계산 잠금을 기다린다는 표시 파일(기록 폴더 옆의 `retrain/` 안). 제안 실행기가 비켜 준다.
# @doc: knowledge/semantic/design/EngineAgents.md#166-계산-창
RETRAIN_WANTED_NAME = "retrain.wanted"
# 표시 파일의 고친 시각이 지금에서 이만큼 안이면 숙제가 기다리는 것으로 본다(오래된 것은 죽은 숙제가 남긴 것).
# @doc: knowledge/semantic/design/EngineAgents.md#166-계산-창
WANTED_FRESH = dt.timedelta(minutes=10)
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


def homework_wanted(path: Path, moment: dt.datetime) -> bool:
    """사람이 건 숙제(또는 path가 RETRAIN_WANTED_NAME이면 다시 학습)가 잠금을 기다리는가: 표시 파일(path, 링크가 아닌 파일)의 고친 시각이 moment에서 WANTED_FRESH
    안(앞뒤로)이면 참. 없거나 읽지 못하면 거짓.

    @doc: knowledge/semantic/design/EngineAgents.md#166-계산-창
    """
    try:
        if path.is_symlink() or not path.is_file():
            return False
        changed = dt.datetime.fromtimestamp(path.stat().st_mtime, dt.UTC)
    except OSError:
        return False
    return abs(moment - changed) <= WANTED_FRESH
