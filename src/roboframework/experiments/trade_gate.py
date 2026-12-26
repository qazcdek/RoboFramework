"""강화학습을 시작해도 되는지의 표시: 1층과 2층의 확인에 모두 통과한 것이 있을 때만 확인 장부의 폴더에 둔다.

@doc: knowledge/semantic/design/Experiments.md#916-강화학습을-시작해도-되는지의-표시
"""

import json
import os
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path

from roboframework.market import require_aware
from roboframework.storage.files import write_atomically

from .acceptance import CRITERIA, PORTFOLIO_CRITERIA, AcceptanceCriteria
from .confirmation import TRADE_GATE_FILE, ConfirmationLedger, PortfolioConfirmationAttempt

_FORMAT = "roboframework.trade-gate"
_FORMAT_VERSION = 1
_KEYS = {"format", "format_version", "layer1", "layer2", "checked_at"}
_MAX_BYTES = 64 * 1024
# 시계가 조금 어긋난 것까지만 받는다(EngineAgents.md 18.9와 같음).
_FUTURE_TOLERANCE = timedelta(minutes=5)
# 표시가 있는 폴더(1층 확인 장부의 폴더)를 주는 환경 변수.
# @doc: knowledge/semantic/design/Experiments.md#916-강화학습을-시작해도-되는지의-표시
TRADE_GATE_DIR_VARIABLE = "ROBOFRAMEWORK_TRADE_GATE_DIR"


class TrainingNotAllowed(ValueError):
    """두 층의 확인을 모두 통과한 표시가 없어 강화학습을 시작하지 않는다(S64).

    @doc: knowledge/semantic/design/Experiments.md#916-강화학습을-시작해도-되는지의-표시
    """


def require_trade_gate(directory: str | os.PathLike[str] | None, *, now: datetime | None = None) -> None:
    """표시가 두 층 모두 통과가 아니면 TrainingNotAllowed. 폴더를 모르거나 표시가 없거나 깨졌을 때도 그렇다.

    @doc: knowledge/semantic/design/Experiments.md#916-강화학습을-시작해도-되는지의-표시
    """
    if directory is None or not str(directory):
        raise _refused(f"no folder of the mark was given (--trade-gate-dir or {TRADE_GATE_DIR_VARIABLE})")
    folder = Path(directory)
    path = folder / TRADE_GATE_FILE
    try:
        linked = folder.is_symlink() or path.is_symlink()
        exists = path.is_file()
    except OSError as error:
        # 폴더의 권한이 없으면 있는지도 알 수 없다.
        raise _refused(f"cannot read {path}: {error}") from error
    if linked:
        raise _refused(f"{path} must not be a symbolic link")
    if not exists:
        raise _refused(f"{path} does not exist")
    try:
        with path.open("rb") as handle:
            content = handle.read(_MAX_BYTES + 1)
        if len(content) > _MAX_BYTES:
            raise ValueError("too large")
        document = json.loads(content)
        if not isinstance(document, dict) or document.keys() != _KEYS:
            raise ValueError("unknown keys")
        if document["format"] != _FORMAT or document["format_version"] != _FORMAT_VERSION:
            raise ValueError("unknown format")
        checked_at = require_aware(datetime.fromisoformat(document["checked_at"]), "checked_at")
        if checked_at > (now or datetime.now(UTC)) + _FUTURE_TOLERANCE:
            raise ValueError("checked_at is in the future")
        passed = {name: _is_pass(document[name]) for name in ("layer1", "layer2")}
    except (OSError, ValueError, TypeError, RecursionError) as error:
        raise _refused(f"cannot read {path}: {error}") from error
    failed = [name for name, value in passed.items() if not value]
    if failed:
        raise _refused(f"{path} has no pass of {', '.join(failed)}")


def _is_pass(value: object) -> bool:
    if not isinstance(value, Mapping) or value.keys() != {"passed", "evidence"}:
        raise ValueError("a layer must have passed and evidence")
    if not isinstance(value["passed"], bool) or not isinstance(value["evidence"], str):
        raise TypeError("passed must be true or false and evidence must be text")
    return value["passed"] and bool(value["evidence"].strip())


def _refused(reason: str) -> TrainingNotAllowed:
    return TrainingNotAllowed(
        f"reinforcement learning does not start before both layers pass their confirmation (S64): {reason}"
    )


def refresh_trade_gate(
    ledger: ConfirmationLedger,
    layer2_passed: Sequence[str],
    *,
    checked_at: datetime,
    criteria: AcceptanceCriteria = CRITERIA,
) -> bool:
    """두 층에 모두 통과가 있으면 표시를 새로 쓰고 참을, 아니면 있던 표시를 지우고 거짓을 돌려준다.

    ledger는 1층의 확인 장부이고 지금 기준의 판(criteria.version)으로 통과한 것만 센다. layer2_passed는 2층의 확인 장부에서 통과한 기록의 이름들이다. 장부가 깨졌으면
    표시를 지우고 그 StorageError를 낸다.

    @doc: knowledge/semantic/design/Experiments.md#916-강화학습을-시작해도-되는지의-표시
    """
    require_aware(checked_at, "checked_at")
    if isinstance(layer2_passed, str) or any(not isinstance(item, str) or not item.strip() for item in layer2_passed):
        raise ValueError("layer2_passed must be a sequence of non-empty record names")
    path = ledger.directory / TRADE_GATE_FILE
    try:
        layer1 = sorted(item.candidate_id for item in ledger.attempts() if item.passed and item.criteria_version == criteria.version)
    except BaseException:
        path.unlink(missing_ok=True)
        raise
    layer2 = sorted(set(layer2_passed))
    if not layer1 or not layer2:
        path.unlink(missing_ok=True)
        return False
    document = {
        "format": _FORMAT,
        "format_version": _FORMAT_VERSION,
        "layer1": {"passed": True, "evidence": ", ".join(layer1)},
        "layer2": {"passed": True, "evidence": ", ".join(layer2)},
        "checked_at": checked_at.isoformat(),
    }
    text = json.dumps(document, ensure_ascii=False, indent=2) + "\n"
    write_atomically(path, lambda temporary: temporary.write_text(text, encoding="utf-8"))
    return True


def refresh_from_ledgers(
    layer1: str | os.PathLike[str],
    layer2: str | os.PathLike[str],
    *,
    checked_at: datetime,
    criteria: AcceptanceCriteria = CRITERIA,
    portfolio_criteria: AcceptanceCriteria = PORTFOLIO_CRITERIA,
) -> bool:
    """두 층의 확인 장부를 읽어 1층 장부의 폴더에 있는 표시를 새로 하고, 두 층에 모두 통과가 있는지 돌려준다.

    두 층 모두 지금 기준의 판으로 통과한 확인만 센다. 2층의 다시 보기는 세지 않는다. 어느 장부든 읽을 수 없으면
    표시를 지우고 그 오류를 낸다.

    @doc: knowledge/semantic/design/Experiments.md#916-강화학습을-시작해도-되는지의-표시
    """
    try:
        passed = [
            item.candidate_id
            for item in ConfirmationLedger(layer2, record=PortfolioConfirmationAttempt).attempts()
            if item.passed and item.is_counted and item.criteria_version == portfolio_criteria.version
        ]
    except BaseException:
        (Path(layer1) / TRADE_GATE_FILE).unlink(missing_ok=True)
        raise
    return refresh_trade_gate(ConfirmationLedger(layer1), passed, checked_at=checked_at, criteria=criteria)
