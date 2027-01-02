"""평가 보기(3.5): 믿는 코드가 시도 기록과 검사 기록의 자료에서 허락한 칸만 옮겨 만든다.

빼는 목록이 아니라 넣는 목록이다. 그래도 넣는 칸 아래에 빼야 할 이름이 섞여 오면 그 칸을 버린다.

@doc: knowledge/semantic/design/EngineAgents.md#137-평가-보기
"""

import datetime as dt
from collections.abc import Iterable, Mapping
from typing import Any

from roboframework.agents.files import write_json
from roboframework.agents.paths import AgentPaths

# @doc: knowledge/semantic/design/EngineAgents.md#137-평가-보기
VIEW_FORMAT = "roboframework.agent-view"
# 보기에 나오면 안 되는 이름: 홀드아웃, 확인 장부, 지금 매매에 쓰는 것과 배포한 것. 칸 이름(대소문자 무시)이
# 이 가운데 하나를 담으면 버린다.
# @doc: knowledge/semantic/design/EngineAgents.md#137-평가-보기
EXCLUDED_NAMES = (
    "holdout",
    "confirmation",
    "current_models",
    "configured_allocation",
    "allocation_trial",
    "roboframework_allocation_trial",
    "policy_test",
    "deploy",
)
# 넘겨받은 폴더 안에 있어도 열지 않는 파일 이름.
# @doc: knowledge/semantic/design/EngineAgents.md#137-평가-보기
EXCLUDED_FILES = ("policy_test.json", "deploy.json")
# 예측·운용 시도의 목록 항목과 자세히(Experiments.md 5.7)에서 옮기는 칸. True면 그 아래를 통째로(빼는 이름은 버림).
# @doc: knowledge/semantic/design/EngineAgents.md#137-평가-보기
ATTEMPT_FIELDS: Mapping[str, bool] = {
    name: True for name in (
        "number", "kind", "model", "created_at", "finished_at", "status", "reason", "proposed_by", "quarter",
        "settings_id", "error", "validation", "early_data", "experiment", "parent", "seconds", "whole", "folds",
        "references", "multiple_testing",
    )
}
# 알파 검사 기록에서 옮기는 칸.
# @doc: knowledge/semantic/design/EngineAgents.md#137-평가-보기
SCREENING_FIELDS: Mapping[str, bool] = {
    name: True for name in (
        "request_id", "reason", "proposed_by", "started_at", "settings_id", "quarter", "first_day", "last_day",
        "day_count", "answer_days", "candidates", "comparisons",
    )
}


def is_excluded_name(name: str) -> bool:
    """칸이나 파일의 이름이 EXCLUDED_NAMES의 하나를 담는가(대소문자 무시).

    @doc: knowledge/semantic/design/EngineAgents.md#137-평가-보기
    """
    lowered = name.lower()
    return lowered in EXCLUDED_FILES or any(part in lowered for part in EXCLUDED_NAMES)


def copy_allowed(record: Mapping[str, Any], fields: Mapping[str, bool]) -> dict[str, Any]:
    """record에서 fields의 칸만 옮긴다. 옮긴 값 아래의 칸도 빼는 이름이면 버린다.

    @doc: knowledge/semantic/design/EngineAgents.md#137-평가-보기
    """
    return {name: _clean(record[name]) for name in fields if name in record and not is_excluded_name(name)}


def build_view(
    *,
    attempts: Iterable[Mapping[str, Any]],
    screenings: Iterable[Mapping[str, Any]],
    links: Mapping[str, Iterable[str]] | None = None,
    created_at: dt.datetime,
) -> dict[str, Any]:
    """평가 보기 하나: 시도(ATTEMPT_FIELDS), 검사 기록(SCREENING_FIELDS), 카드·툴과 시도의 이음(links).

    attempts는 `list_attempts`·`show_attempt`의 항목을 홀드아웃·목표 폴더·운용 시도 번호 없이 낸 것이어야 한다.

    @doc: knowledge/semantic/design/EngineAgents.md#137-평가-보기
    """
    if not isinstance(created_at, dt.datetime) or created_at.utcoffset() is None:
        raise ValueError("created_at must be an aware datetime")
    return {
        "format": VIEW_FORMAT,
        "format_version": 1,
        "created_at": created_at.isoformat(),
        "attempts": [copy_allowed(item, ATTEMPT_FIELDS) for item in attempts],
        "screenings": [copy_allowed(item, SCREENING_FIELDS) for item in screenings],
        "links": {str(key): sorted(str(value) for value in values) for key, values in (links or {}).items()
                  if not is_excluded_name(str(key))},
    }


def write_view(paths: AgentPaths, name: str, view: Mapping[str, Any]) -> None:
    """보기를 `views/<name>.json`에 쓴다. 이름이 빼는 이름을 담으면 ValueError.

    @doc: knowledge/semantic/design/EngineAgents.md#137-평가-보기
    """
    if not name.isidentifier() or is_excluded_name(name):
        raise ValueError("a view name must be a plain identifier and not an excluded name")
    write_json(paths.views_dir / f"{name}.json", view)


def clean_value(value: Any) -> Any:
    """값 아래의 칸 가운데 빼는 이름(EXCLUDED_NAMES)을 모두 버린 것.

    @doc: knowledge/semantic/design/EngineAgents.md#137-평가-보기
    """
    return _clean(value)


def _clean(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {str(key): _clean(item) for key, item in value.items() if not is_excluded_name(str(key))}
    if isinstance(value, (list, tuple)):
        return [_clean(item) for item in value]
    return value
