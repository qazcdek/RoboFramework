"""확인과 잠근 시험의 명령을 모델 에이전트의 계산 창에 시작하지 않게 한다.

창에 돌리면 그날 돈 실험의 수가 줄어, 확인을 돌렸다는 것이 에이전트에게 드러난다.

@doc: knowledge/semantic/design/Experiments.md#919-새어-나간-횟수의-장부와-확인-명령의-시간
"""

import argparse
import sys
from collections.abc import Mapping
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING

from roboframework.market import Market

from .cli_common import read_environment
from .trading_days import MARKET_HOLIDAYS_VARIABLE, read_market_holidays

if TYPE_CHECKING:
    # 에이전트의 모듈은 창을 셈할 때만 가져온다. 다른 명령(목표 만들기 등)이 그것에 기대지 않게 한다.
    from roboframework.agents.schedule import Window
    from roboframework.agents.settings import AgentSettings

# 명령마다 끝날 때까지의 어림. 실제 자료로 재지 않은 값이다.
# @doc: knowledge/semantic/design/Experiments.md#919-새어-나간-횟수의-장부와-확인-명령의-시간
ESTIMATED_TIME: Mapping[str, timedelta] = {
    "confirm": timedelta(minutes=90),
    "confirm-portfolio": timedelta(minutes=60),
    "holdout-prediction": timedelta(minutes=30),
    "holdout-portfolio": timedelta(minutes=30),
}
_STEP = timedelta(minutes=5)


class AgentWindowError(ValueError):
    """모델 에이전트의 계산 창이라 확인을 시작하지 않는다. 세지 않는다.

    @doc: knowledge/semantic/design/Experiments.md#919-새어-나간-횟수의-장부와-확인-명령의-시간
    """


def add_window_arguments(parser: argparse.ArgumentParser) -> None:
    """창을 셈하는 데 쓰는 인자를 더한다.

    @doc: knowledge/semantic/design/Experiments.md#6-명령줄
    """
    parser.add_argument("--agents-dir", type=Path, help="the agent folder (default: $ROBOFRAMEWORK_AGENTS_DIR)")
    parser.add_argument("--market-holidays", type=Path, help=f"default: ${MARKET_HOLIDAYS_VARIABLE}")


def require_outside_window(options: argparse.Namespace, now: datetime | None = None) -> None:
    """모델 에이전트가 켜져 있거나 켜졌는지 모르는데 지금이 계산 창이면 AgentWindowError. 끝날 어림이 창에 걸치면 알린다.

    @doc: knowledge/semantic/design/Experiments.md#919-새어-나간-횟수의-장부와-확인-명령의-시간
    """
    from roboframework.agents.paths import AGENTS_DIR_ENV

    now = now or datetime.now(UTC)
    settings, unknown = _agent_settings(options.agents_dir or read_environment(AGENTS_DIR_ENV, Path))
    if not (settings.model_agent or unknown):
        return
    file = options.market_holidays or read_environment(MARKET_HOLIDAYS_VARIABLE, Path)
    holidays = {} if file is None else read_market_holidays(file).years
    window = _window(now, holidays, settings)
    why = f" ({unknown}; if the agent is off, give its folder with --agents-dir)" if unknown else ""
    if window is not None:
        raise AgentWindowError(
            f"the model agent computes until {window.end:%Y-%m-%d %H:%M} (KST){why}; a confirmation started now would "
            "show in its number of experiments. Start it after that. Nothing was recorded"
        )
    end = now + ESTIMATED_TIME[options.command]
    moment = now
    while window is None and moment < end:
        moment = min(moment + _STEP, end)
        window = _window(moment, holidays, settings)
    if window is not None:
        print(
            f"warning: this may take about {ESTIMATED_TIME[options.command].seconds // 60} minutes and run into the "
            f"compute window of the model agent, {window.start:%Y-%m-%d %H:%M} (KST){why}",
            file=sys.stderr,
        )


def _agent_settings(folder: Path | None) -> "tuple[AgentSettings, str | None]":
    """에이전트의 설정과, 켜졌는지 알 수 없으면 그 까닭."""
    from roboframework.agents.errors import AgentError
    from roboframework.agents.paths import AGENTS_DIR_ENV, AgentPaths
    from roboframework.agents.settings import AgentSettings, load_settings

    if folder is None:
        return AgentSettings(), f"{AGENTS_DIR_ENV} is not set, so it is not known whether the agent is on"
    if not folder.is_dir():
        return AgentSettings(), f"the agent folder {folder} does not exist"
    try:
        return load_settings(AgentPaths(folder).settings_file), None
    except (AgentError, RecursionError) as error:
        return AgentSettings(), f"agents.toml cannot be read: {type(error).__name__}"


def _window(moment: datetime, holidays: Mapping[int, frozenset[date]], settings: "AgentSettings") -> "Window | None":
    from roboframework.agents.schedule import compute_window

    # 주말의 창은 숙제가 돌면 열리지 않지만, 숙제가 언제 끝날지 모르므로 창으로 본다.
    found = compute_window(moment, holidays, settings, homework_idle=lambda: True)
    day = moment.astimezone(Market.KR.timezone).date()
    if found is None and day.year not in holidays:
        # 그해의 휴장일을 모른다. 오늘이 휴장일이면 열릴 창도 본다.
        found = compute_window(moment, {**holidays, day.year: frozenset({day})}, settings, homework_idle=lambda: True)
    return found
