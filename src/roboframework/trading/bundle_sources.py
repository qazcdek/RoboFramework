"""묶음의 한 달이 밖에서 받는 답을 실험 쪽에 잇는다: 목표 파일의 선택과 설정, 날마다의 자격.

실험 쪽은 `bundle` 명령이 부를 때만 올린다. 매매 회차와 매매 서비스는 이 모듈을 가져오지 않는다.

@doc: knowledge/semantic/design/EngineTrading.md#912-묶음의-한-달
"""

from collections.abc import Mapping
from datetime import date
from pathlib import Path
from typing import Any

from roboframework.trading.accounts import AccountPaths
from roboframework.trading.bundle_month import MonthSources, Qualification, TradingDayCalendar

_JOURNAL = "ROBOFRAMEWORK_JOURNAL_DIR"
_ALLOCATIONS = "ROBOFRAMEWORK_ALLOCATION_DIR"
_LEDGERS = {
    "prediction_confirmations": "ROBOFRAMEWORK_CONFIRMATION_DIR",
    "portfolio_confirmations": "ROBOFRAMEWORK_PORTFOLIO_CONFIRMATION_DIR",
    "locked_tests": "ROBOFRAMEWORK_HOLDOUT_DIR",
}


def month_sources(paths: AccountPaths, calendar: TradingDayCalendar, environ: Mapping[str, str]) -> MonthSources:
    """실험 쪽을 이은 자료. 주지 않은 장부는 모름이고, 절대 경로가 아니면 변수의 이름을 담은 ValueError다.

    @doc: knowledge/semantic/design/EngineTrading.md#912-묶음의-한-달
    """
    from roboframework.experiments import candidates

    journal = _folder(environ, _JOURNAL)
    allocations = _folder(environ, _ALLOCATIONS)
    ledgers = {name: _folder(environ, variable) for name, variable in _LEDGERS.items()}

    def choices(file: Mapping[str, Any]) -> Mapping[str, object] | None:
        found = candidates.read_bundle(file).portfolios
        if any(item is None for item in found.values()):
            return None
        # 후보 ID는 이름에 넣지 않는다. 같은 전략을 다시 확인해도 같은 묶음이다.
        return {name: item.resolved for name, item in found.items()}  # type: ignore[union-attr]

    def setting(file: Mapping[str, Any]) -> object | None:
        return candidates.read_bundle(file).rule_setting

    def qualify(files: Mapping[date, Mapping[str, Any]]) -> Mapping[date, Qualification] | None:
        if journal is None:
            return None
        bundles = {}
        for day, file in files.items():
            try:
                bundles[day] = candidates.read_bundle(file)
            except ValueError:
                continue  # 그날만 모름이다
        sources = candidates.CandidateSources(
            journal=journal,
            allocations=allocations or journal.parent / "allocations",
            targets=paths.service_targets_dir,  # 이 판정은 목표 폴더를 읽지 않는다
            policy_tests=journal.parent / "policy_tests",
            **ledgers,
        )
        return {day: _qualification(found) for day, found in candidates.judge_bundles(sources, bundles).items()}

    return MonthSources(paths=paths, calendar=calendar, choices=choices, setting=setting, qualify=qualify)


def _qualification(found: Any) -> Qualification:
    certain = [item for item in found.shortfalls if item.reason != "unknown"]
    return Qualification(
        is_qualified=found.is_qualified,
        reasons=tuple(f"{item.layer}:{item.reason}" for item in certain),
        unknown=tuple(f"{item.layer}:{item.source}" for item in found.shortfalls if item.reason == "unknown"),
    )


def _folder(environ: Mapping[str, str], name: str) -> Path | None:
    value = environ.get(name, "").strip()
    if not value:
        return None
    path = Path(value)
    if not path.is_absolute():
        raise ValueError(f"{name} must be an absolute path")
    return path
