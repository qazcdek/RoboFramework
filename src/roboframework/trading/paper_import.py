"""사전 등록한 완화 후보의 연구 목표를 모의 계좌에만 받는다.

@doc: knowledge/semantic/design/EngineTrading.md#93-목표-파일
"""

import hashlib
import json
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

from roboframework.market import Market, require_aware
from roboframework.services.market_days import MarketCalendar

from .accounts import AccountPaths
from .live_permit import read_own_bytes, read_own_file, without_twins, write_own_file
from .paper_pilot import PilotPlan, Tier, _folder, _verify_origin, read_plan
from .targets import validate_target_header

_MAX_TARGET_BYTES = 2 * 1024 * 1024
_PREVIEW_FORMAT = "roboframework.paper-research-targets"
_TARGET_FORMAT = "roboframework.daily-targets"
_RECEIPT_FORMAT = "roboframework.paper-pilot-admission"


def admit(
    paths: AccountPaths, pilot_id: str, preview: Path, *,
    expected_sha256: str, calendar: MarketCalendar, now: datetime,
) -> str:
    """계좌와 분리된 연구 목표를 사전에 등록한 모의 검증에 한 번만 받는다.

    @doc: knowledge/semantic/design/EngineTrading.md#93-목표-파일
    @doc: knowledge/semantic/design/Experiments.md#9161-완화-심사의-연구용-강화학습
    """
    plan = read_plan(paths, pilot_id)
    if plan.tier is not Tier.SOFT or plan.research_allocations is None:
        raise ValueError("only a soft paper pilot can admit a research preview")
    day = date.fromisoformat(preview.stem)
    if day not in plan.days(calendar) or _active_pilot(paths, day, calendar) != plan.id:
        raise ValueError("the preview date does not have this active paper pilot")
    now = require_aware(now, "now").astimezone(Market.KR.timezone)
    if now >= datetime.combine(day, calendar.open_time(day), tzinfo=Market.KR.timezone):
        raise ValueError("admit the research paper target before that market opens")
    state = read_own_file(paths.service_days_dir, f"{day}.json")
    if state is not None and state.get("targets") is not None:
        raise ValueError("the paper service has already acquired a target for this day")
    expected = plan.research_allocations.parent / "paper-targets" / f"{day}.json"
    if preview.is_symlink() or expected.parent.is_symlink() or preview.resolve() != expected:
        raise ValueError("only the preview from the registered research journal can be admitted")
    _, raw, document = _read(expected.parent, day)
    if document is None or raw is None:
        raise ValueError("the registered research preview is missing")
    preview_sha256 = hashlib.sha256(raw).hexdigest()
    if preview_sha256 != expected_sha256:
        raise ValueError("the research preview checksum has changed")
    close = day - timedelta(days=1)
    while not calendar.is_trading_day(close):
        close -= timedelta(days=1)
    if document.get("close_day") != close.isoformat():
        raise ValueError("the research preview must use the preceding market close")
    origin = _verify_origin(plan)
    allocation = _matching_allocation(document, plan, day, _PREVIEW_FORMAT)
    if (
        (document.get("attempt"), document.get("settings_id"))
        != (origin["prediction_attempt"], origin["settings_id"])
        or allocation.get("research_allocation_id") != origin["allocation_id"]
    ):
        raise ValueError("research preview does not match the verified research allocation and prediction")
    target = document | {
        "format": _TARGET_FORMAT, "paper_pilot": plan.id,
        "research_preview_sha256": preview_sha256,
    }
    validate_target_header(target)
    destination = _target_folder(paths, plan.id)
    destination.parent.mkdir(mode=0o700, exist_ok=True)
    destination.mkdir(mode=0o700, exist_ok=True)
    target_digest = hashlib.sha256((json.dumps(target, ensure_ascii=False, indent=2) + "\n").encode()).hexdigest()
    receipt_name = f"receipt-{day}.json"
    receipt = {
        "format": _RECEIPT_FORMAT, "pilot": plan.id, "day": day.isoformat(),
        "preview_sha256": preview_sha256, "target_sha256": target_digest,
    }
    previous = read_own_file(destination, receipt_name)
    if previous is None:
        if (destination / f"{day}.json").exists():
            raise ValueError("an existing paper target has no admission receipt")
        write_own_file(destination, receipt_name, receipt, is_replacing=False)
    elif previous != receipt:
        raise ValueError("another research target is already admitted for that day")
    if not (destination / f"{day}.json").exists():
        write_own_file(destination, f"{day}.json", target, is_replacing=False)
    result = admitted_target(paths, plan.id, day)
    if result is None:
        raise ValueError("the admitted paper target could not be read")
    return result[1]


def admitted_target(paths: AccountPaths, pilot_id: str, day: date) -> tuple[Path, str] | None:
    """받은 모의 목표와 그 정확한 사본의 지문을 읽는다.

    @doc: knowledge/semantic/design/EngineTrading.md#93-목표-파일
    """
    plan = read_plan(paths, pilot_id)
    if plan.tier is not Tier.SOFT or day not in plan.registered_days:
        raise ValueError("the requested date is outside the registered soft paper pilot")
    folder = _target_folder(paths, plan.id)
    receipt = read_own_file(folder, f"receipt-{day}.json")
    if receipt is None:
        return None
    path, raw, document = _read(folder, day)
    if document is None or raw is None:
        return None
    digest = hashlib.sha256(raw).hexdigest()
    if receipt != {
        "format": _RECEIPT_FORMAT, "pilot": plan.id, "day": day.isoformat(),
        "preview_sha256": document.get("research_preview_sha256"), "target_sha256": digest,
    }:
        raise ValueError("the admitted paper target has changed since the admission receipt")
    _matching_allocation(document, plan, day, _TARGET_FORMAT)
    if document.get("paper_pilot") != plan.id:
        raise ValueError("admitted paper target belongs to another pilot")
    validate_target_header(document)
    return path, digest


def scheduled_target(
    paths: AccountPaths, day: date, calendar: MarketCalendar,
) -> tuple[str, tuple[Path, str] | None] | None:
    """등록일의 목표를 읽는다. 검증일에 받은 목표가 없으면 빈 결과를 함께 돌려준다.

    @doc: knowledge/semantic/design/EngineTrading.md#93-목표-파일
    """
    pilot_id = _active_pilot(paths, day, calendar)
    if pilot_id is None:
        return None
    return pilot_id, admitted_target(paths, pilot_id, day)


def _active_pilot(paths: AccountPaths, day: date, calendar: MarketCalendar) -> str | None:
    active = []
    for file in sorted(_folder(paths).glob("*.json")):
        if len(file.stem) != 64 or not all(character in "0123456789abcdef" for character in file.stem):
            continue
        plan = read_plan(paths, file.stem)
        if plan.tier is Tier.SOFT and day in plan.registered_days:
            plan.days(calendar)
            active.append(plan.id)
    if len(active) > 1:
        raise ValueError("overlapping soft paper pilots")
    return active[0] if active else None


def _target_folder(paths: AccountPaths, pilot_id: str) -> Path:
    pilot = _folder(paths) / pilot_id
    target = pilot / "targets"
    if pilot.is_symlink() or target.is_symlink():
        raise ValueError("paper admission folders cannot be symbolic links")
    return target


def _read(folder: Path, day: date) -> tuple[Path, bytes | None, dict[str, Any] | None]:
    path = folder / f"{day}.json"
    raw = read_own_bytes(folder, path.name, _MAX_TARGET_BYTES)
    if raw is None:
        return path, None, None
    try:
        document = json.loads(raw.decode("utf-8"), object_pairs_hook=without_twins)
    except (UnicodeError, ValueError, RecursionError):
        raise ValueError("paper target is unreadable") from None
    if not isinstance(document, dict):
        raise ValueError("paper target is not an object")
    return path, raw, document


def _matching_allocation(document: dict[str, Any], plan: PilotPlan, day: date, format_name: str) -> dict[str, Any]:
    allocation = document.get("allocation")
    if (
        document.get("format") != format_name or type(document.get("format_version")) is not int
        or document["format_version"] != 1 or document.get("account") != "paper"
        or document.get("day") != day.isoformat() or document.get("experiment_id") != plan.experiment_id
        or not isinstance(allocation, dict) or type(allocation.get("trial")) is not int
        or (allocation.get("trial"), allocation.get("fingerprint"), allocation.get("paper_research_gate"))
        != (plan.trial, plan.fingerprint, plan.research_gate)
    ):
        raise ValueError("paper target does not match the registered research candidate")
    return allocation
