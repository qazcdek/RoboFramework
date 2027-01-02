"""실전 장부와 완화 검증 증거의 짝을 확인한다.

@doc: knowledge/semantic/design/EngineLive.md#781-완화-후보의-실전-심사-자료
"""

from collections.abc import Mapping
from datetime import date
from pathlib import Path
from typing import Any

from roboframework.experiments.live_pointer import LivePointer
from roboframework.trading.live_ledger import LiveChange


def require_soft_live(
    folder: Path, change: LiveChange, pointer: LivePointer, *,
    target: Mapping[str, Any] | None = None, day: date | None = None,
) -> None:
    """장부와 포인터의 증거, 주문할 때는 당일 목표의 같은 후보까지 확인한다.

    @doc: knowledge/semantic/design/EngineLive.md#781-완화-후보의-실전-심사-자료
    """
    from roboframework.experiments.live_pointer import read_live_pilot, require_pilot_target
    from roboframework.experiments.policy_pointer import PointerUnusable

    if change.bundle is None or change.pilot is None or not change.is_pointer(pointer.to_document()):
        raise ValueError("the current live ledger does not authorize the soft pilot pointer")
    try:
        evidence = read_live_pilot(folder, pointer)
    except PointerUnusable as error:
        raise ValueError(str(error)) from None
    candidate = evidence.manifest["candidate"]
    if (
        change.pilot != evidence.manifest["pilot"]
        or (change.bundle.experiment_id, change.bundle.rule, change.bundle.trial)
        != (candidate["prediction_experiment_id"], "grpo", candidate["trial"])
    ):
        raise ValueError("the soft pilot evidence differs from the live ledger bundle")
    if target is None:
        return
    if day is None or target.get("day") != day.isoformat():
        raise ValueError("the live soft pilot target is for another day")
    require_pilot_target(pointer, evidence, target)
