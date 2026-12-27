"""에이전트 설정 `agents.toml`(사람만 고침): 한 주 상한, 밀림 규칙, 실행 하나의 한도, 사용자가 정할 것.

무리의 몫(2.6, 결정 4)은 여기 두지 않고 LLM 설정의 `caller_group_limits` 한곳에 둔다.

파일이 없으면 처음 값이다. 처음 값은 11절의 추천이고, 사용자의 답에 따라 이 파일만 바꾼다.

@doc: knowledge/semantic/design/EngineAgents.md#133-설정
"""

import datetime as dt
import math
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from roboframework.agents.errors import AgentRefused
from roboframework.agents.paths import AGENT_NAMES

_MAX_BYTES = 64 * 1024
# 11절의 선택지 값.
# @doc: knowledge/semantic/design/EngineAgents.md#133-설정
READING_TIERS = ("free", "paid", "paid_first_month")
# @doc: knowledge/semantic/design/EngineAgents.md#133-설정
SOURCES = ("alpha_list", "arxiv", "openalex", "pdf")
# @doc: knowledge/semantic/design/EngineAgents.md#133-설정
APPROVALS = ("first_weeks", "always", "never")
# @doc: knowledge/semantic/design/EngineAgents.md#133-설정
NOTIFY = ("weekly", "none", "each")


@dataclass(frozen=True)
class AgentSettings:
    """`agents.toml`의 값. 처음 값은 3.4.1, 3.4.2, 2.6의 것과 11절의 추천이다.

    @doc: knowledge/semantic/design/EngineAgents.md#133-설정
    """

    # [weekly]: 에이전트 제안의 한 주(KST 월~일) 상한.
    weekly_new_candidates: int = 30
    weekly_runs: int = 35
    weekly_allocations: int = 15
    weekly_per_source: int = 10
    # 한 주 `run` 가운데 모델 에이전트와 무작위 제안기를 합친 몫(17.3). weekly_runs와 함께 지킨다(둘 가운데 먼저 닿는 것).
    weekly_model_runs: int = 25
    # 그 가운데 무작위 제안기의 것(S74). 모델 에이전트는 나머지(model_share)다.
    weekly_random_runs: int = 12
    # [backlog]: 밀림 막기.
    tools_stop: int = 60
    tools_resume: int = 30
    cards_stop: int = 40
    cards_resume: int = 20
    tool_expire_days: int = 56
    card_expire_days: int = 28
    # 모델 에이전트의 실험 제안이 표시 없이 이만큼 지나면 expired(17.6).
    model_expire_days: int = 7
    # [run]: 실행 하나의 한도.
    items_per_run: Mapping[str, int] = field(
        default_factory=lambda: {"collect": 75, "convert": 20, "model": 4, "trade": 2, "execute": 40}
    )
    wall_seconds: int = 1800
    calls_per_item: int = 2
    # 변환이 계산 코드를 받는 수와 고치게 하는 수의 하루 한도. 무료의 하루 몫을 식과 나눠 쓴다(19.8.2).
    code_per_day: int = 5
    code_repairs_per_day: int = 5
    # [choices]: 11절의 사용자 결정(S69의 답이 처음 값).
    reading_tier: str = "free"
    sources: tuple[str, ...] = ("alpha_list", "arxiv")
    raw_keep_days: int | None = None
    human_approval: str = "never"
    human_approval_weeks: int = 4
    notify: str = "weekly"
    compute_hours_trading_night: float = 4.0
    compute_hours_holiday: float = 12.0
    # [enable]: 켜는 값. 모델 에이전트(유료 LLM, 17.6)는 처음에 끔이다.
    model_agent: bool = False
    trade_agent: bool = False
    # 코드 툴의 검사와 열 만들기(19.8.1). 처음에 끔이다.
    code_tools: bool = False

    def __post_init__(self) -> None:
        for name in ("weekly_new_candidates", "weekly_runs", "weekly_allocations", "weekly_per_source",
                     "weekly_model_runs", "weekly_random_runs", "model_expire_days", "tools_stop", "tools_resume", "cards_stop", "cards_resume", "tool_expire_days",
                     "card_expire_days", "wall_seconds", "calls_per_item", "code_per_day", "code_repairs_per_day", "human_approval_weeks"):
            _count(getattr(self, name), name)
        if not isinstance(self.model_agent, bool):
            raise TypeError("model_agent must be true or false")
        if not isinstance(self.trade_agent, bool):
            raise TypeError("trade_agent must be true or false")
        if not isinstance(self.code_tools, bool):
            raise TypeError("code_tools must be true or false")
        if self.model_agent and self.weekly_random_runs > self.weekly_model_runs:
            raise ValueError("weekly random_runs must not be above model_runs, which holds both")
        if self.tools_resume > self.tools_stop or self.cards_resume > self.cards_stop:
            raise ValueError("a resume level must not be above its stop level")
        if set(self.items_per_run) != set(AGENT_NAMES):
            raise ValueError(f"items_per_run must name {AGENT_NAMES}")
        for name, value in self.items_per_run.items():
            if _count(value, f"items_per_run.{name}") == 0:
                raise ValueError(f"items_per_run.{name} must be positive")
        _choice(self.reading_tier, READING_TIERS, "reading_tier")
        if not self.sources or len(set(self.sources)) != len(self.sources):
            raise ValueError("sources must be a non-empty list without repeats")
        for source in self.sources:
            _choice(source, SOURCES, "sources")
        if self.raw_keep_days is not None:
            _count(self.raw_keep_days, "raw_keep_days")
        _choice(self.human_approval, APPROVALS, "human_approval")
        _choice(self.notify, NOTIFY, "notify")
        for name in ("compute_hours_trading_night", "compute_hours_holiday"):
            hours = getattr(self, name)
            if isinstance(hours, bool) or not isinstance(hours, (int, float)) or not math.isfinite(hours) \
                    or not 0 < hours <= 24:
                raise ValueError(f"{name} must be above 0 and at most 24")

    @property
    def model_share(self) -> int:
        """한 주에 모델 에이전트가 쓸 수 있는 `run`: 합친 몫에서 무작위 제안기의 것을 뺀 것.

        @doc: knowledge/semantic/design/EngineEvolution.md#22-무작위-제안기
        """
        return max(0, self.weekly_model_runs - self.weekly_random_runs)

    def approval_needed(self, started_at: dt.datetime, now: dt.datetime) -> bool:
        """변환이 카드를 집기 전에 사람의 approve가 필요한가(결정 5): never면 아니고(처음 값, S69), always면 늘,
        first_weeks면 에이전트를 처음 돌린 때(started_at)부터 human_approval_weeks주 동안. 사람의 거절과 보류는
        이것과 상관없이 늘 듣는다(check_transition).

        @doc: knowledge/semantic/design/EngineAgents.md#133-설정
        """
        if self.human_approval == "never":
            return False
        if self.human_approval == "always":
            return True
        return now - started_at < dt.timedelta(weeks=self.human_approval_weeks)


# 파일의 [절] → 칸 이름 → AgentSettings의 칸.
_SECTIONS: Mapping[str, Mapping[str, str]] = {
    "weekly": {"new_candidates": "weekly_new_candidates", "runs": "weekly_runs",
               "allocations": "weekly_allocations", "per_source": "weekly_per_source",
               "model_runs": "weekly_model_runs", "random_runs": "weekly_random_runs"},
    "backlog": {name: name for name in ("tools_stop", "tools_resume", "cards_stop", "cards_resume",
                                        "tool_expire_days", "card_expire_days", "model_expire_days")},
    "run": {"items": "items_per_run", "wall_seconds": "wall_seconds", "calls_per_item": "calls_per_item",
            "code_per_day": "code_per_day", "code_repairs_per_day": "code_repairs_per_day"},
    "choices": {name: name for name in ("reading_tier", "sources", "raw_keep_days", "human_approval", "human_approval_weeks",
                                        "notify", "compute_hours_trading_night", "compute_hours_holiday")},
    "enable": {"model_agent": "model_agent", "trade_agent": "trade_agent", "code_tools": "code_tools"},
}


def load_settings(path: Path) -> AgentSettings:
    """`agents.toml`을 읽는다. 없으면 처음 값. 모르는 절이나 칸, 틀린 값, 64 KiB 초과, TOML이 아니면 AgentRefused.

    `raw_keep_days = "forever"`는 계속 남김(11절 결정 3의 (다))이다.

    @doc: knowledge/semantic/design/EngineAgents.md#133-설정
    """
    try:
        raw = path.read_bytes()
    except FileNotFoundError:
        return AgentSettings()
    except OSError as error:
        raise AgentRefused(f"{path.name} cannot be read: {type(error).__name__}") from None
    if len(raw) > _MAX_BYTES:
        raise AgentRefused(f"{path.name} is larger than {_MAX_BYTES} bytes")
    try:
        document = tomllib.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, tomllib.TOMLDecodeError, RecursionError) as error:
        raise AgentRefused(f"{path.name} is not TOML: {type(error).__name__}") from None
    try:
        return AgentSettings(**_values(document))
    except (TypeError, ValueError) as error:
        raise AgentRefused(f"{path.name}: {error}") from None


def _values(document: Mapping[str, Any]) -> dict[str, Any]:
    values: dict[str, Any] = {}
    for section, table in document.items():
        names = _SECTIONS.get(section)
        if names is None or not isinstance(table, dict):
            raise ValueError(f"unknown section [{section}]")
        for key, value in table.items():
            if key not in names:
                raise ValueError(f"unknown key {section}.{key}")
            target = names[key]
            values[target] = _convert(target, value)
    if "items_per_run" in values:
        values["items_per_run"] = {**AgentSettings().items_per_run, **values["items_per_run"]}
    return values


def _convert(target: str, value: Any) -> Any:
    if target == "sources":
        if not isinstance(value, list):
            raise ValueError("sources must be a list")
        return tuple(value)
    if target == "raw_keep_days" and value == "forever":
        return None
    if target == "items_per_run":
        if not isinstance(value, dict):
            raise ValueError("run.items must be a table")
        return dict(value)
    return value


def _count(value: object, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError(f"{name} must be a non-negative integer")
    return value


def _choice(value: object, allowed: tuple[str, ...], name: str) -> None:
    if value not in allowed:
        raise ValueError(f"{name} must be one of {allowed}")


def free_options(tier: str) -> dict[str, bool]:
    """공개 글을 무료로 읽는 쪽(수집의 읽기, 변환)이 `create_llm`에 더 넘길 값. 무료면 분 한도에서 기다리기와 무료
    한도에서 같은 모델의 유료로 잇기(사용자 결정 S73, Connectors.md 4.8.1)를 켜고, 유료면 아무것도 넘기지 않는다.

    @doc: knowledge/semantic/design/EngineAgents.md#26-비용과-부르는-수의-한도
    """
    return {"wait_for_minute_limit": True, "paid_backup": True} if tier == "free" else {}
