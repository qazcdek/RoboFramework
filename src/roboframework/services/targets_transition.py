"""목표 서비스의 전환기 반반(50:50) 합산 설정 읽기와 두 목표 문서 합산 실행기.

`ROBOFRAMEWORK_TRANSITION_CONFIG`가 있을 때만 쓴다. 기간이 끝나면 자동으로 100% 전환하거나
되돌리지 않고 실패로 멈춰 사람이 결정하게 한다(E3278, S85).

@doc: knowledge/semantic/design/Deploy.md#1378-전환기-반반-합산-목표-만들기켤-때만
@doc: knowledge/semantic/design/EngineLive.md#77-전환기-반반5050-비중-합산
"""

import hashlib
import json
import os
import shutil
import tempfile
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

from roboframework.services.commands import CommandResult, RunModule
from roboframework.trading.transition_blend import (
    TransitionWindow,
    blend_target_documents,
    small_account_warning,
)

# 전환기 설정 파일 경로 환경 변수. 비어 있으면 단일 모델 100% 기존 동작 그대로다.
# @doc: knowledge/semantic/design/Deploy.md#1378-전환기-반반-합산-목표-만들기켤-때만
TRANSITION_CONFIG_ENV = "ROBOFRAMEWORK_TRANSITION_CONFIG"
_FORMAT = "roboframework.transition-blend"
_FORMAT_VERSION = 1


@dataclass(frozen=True, slots=True, kw_only=True)
class TransitionTargetSpec:
    """전환기 한쪽(기존 또는 새) 모델의 목표 생성 인자.

    @doc: knowledge/semantic/design/Deploy.md#1378-전환기-반반-합산-목표-만들기켤-때만
    """

    attempt: int
    allocation_trial: int | None = None
    allocation_start: date | None = None
    policy_pointer: Path | None = None

    @classmethod
    def from_document(cls, raw: Any, label: str) -> "TransitionTargetSpec":
        """JSON 객체에서 목표 생성 인자를 읽는다."""
        if not isinstance(raw, dict):
            raise ValueError(f"{label} must be an object")
        allowed = {"attempt", "allocation_trial", "allocation_start", "policy_pointer"}
        unknown = set(raw) - allowed
        if unknown:
            raise ValueError(f"{label} has unknown keys: {sorted(unknown)}")
        attempt = raw.get("attempt")
        if type(attempt) is not int or attempt < 1:
            raise ValueError(f"{label}.attempt must be a positive int, got {attempt!r}")
        trial = raw.get("allocation_trial")
        if trial is not None and (type(trial) is not int or trial < 1):
            raise ValueError(f"{label}.allocation_trial must be a positive int, got {trial!r}")
        raw_start = raw.get("allocation_start")
        start = date.fromisoformat(raw_start) if isinstance(raw_start, str) else None
        if raw_start is not None and start is None:
            raise ValueError(f"{label}.allocation_start must be YYYY-MM-DD")
        raw_pointer = raw.get("policy_pointer")
        pointer = None
        if raw_pointer is not None:
            if not isinstance(raw_pointer, str) or not Path(raw_pointer).is_absolute():
                raise ValueError(f"{label}.policy_pointer must be an absolute path")
            pointer = Path(raw_pointer)
        return cls(attempt=attempt, allocation_trial=trial, allocation_start=start, policy_pointer=pointer)

    def args(self, *, allocation_dir: Path | None = None, models_dir: Path | None = None) -> list[str]:
        """`roboframework.experiments targets`에 더할 한쪽 모델 인자."""
        extra = ["--attempt", str(self.attempt)]
        if self.policy_pointer is not None:
            extra += ["--policy-pointer", str(self.policy_pointer)]
        elif self.allocation_trial is not None:
            if allocation_dir is None or models_dir is None:
                raise ValueError("allocation_trial requires allocation_dir and models_dir")
            extra += [
                "--allocation-trial", str(self.allocation_trial),
                "--allocation-dir", str(allocation_dir),
                "--models-dir", str(models_dir),
            ]
            if self.allocation_start is not None:
                extra += ["--allocation-start", self.allocation_start.isoformat()]
        return extra


@dataclass(frozen=True, slots=True, kw_only=True)
class TransitionPlan:
    """전환기 설정 파일 전체.

    @doc: knowledge/semantic/design/Deploy.md#1378-전환기-반반-합산-목표-만들기켤-때만
    """

    window: TransitionWindow
    old: TransitionTargetSpec
    new: TransitionTargetSpec
    account_value_won: Decimal | None = None


def read_transition_plan(path: Path) -> TransitionPlan:
    """링크 없는 전환기 설정 JSON(`roboframework.transition-blend` 판 1)을 읽고 검증한다.

    @doc: knowledge/semantic/design/Deploy.md#1378-전환기-반반-합산-목표-만들기켤-때만
    """
    if path.is_symlink():
        raise ValueError(f"transition config must not be a symlink: {path}")
    raw = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError("transition config must be a JSON object")
    if raw.get("format") != _FORMAT or type(raw.get("format_version")) is not int or raw["format_version"] != _FORMAT_VERSION:
        raise ValueError(f"transition config format must be {_FORMAT} version {_FORMAT_VERSION}")
    start_day = date.fromisoformat(str(raw["start_day"]))
    until_day = date.fromisoformat(str(raw["until_day"]))
    raw_share = raw.get("new_share", "0.5")
    if not isinstance(raw_share, str):
        raise ValueError("new_share must be a decimal string")
    try:
        share = Decimal(raw_share)
    except InvalidOperation:
        raise ValueError(f"invalid new_share: {raw_share!r}") from None
    window = TransitionWindow(start_day=start_day, until_day=until_day, new_share=share)
    old = TransitionTargetSpec.from_document(raw.get("old"), "old")
    new = TransitionTargetSpec.from_document(raw.get("new"), "new")
    value_won = None
    if raw.get("account_value_won") is not None:
        raw_val = raw["account_value_won"]
        if not isinstance(raw_val, str):
            raise ValueError("account_value_won must be a decimal string")
        try:
            value_won = Decimal(raw_val)
        except InvalidOperation:
            raise ValueError(f"invalid account_value_won: {raw_val!r}") from None
        small_account_warning(value_won)  # 음수면 ValueError
    return TransitionPlan(window=window, old=old, new=new, account_value_won=value_won)


@dataclass(frozen=True, slots=True, kw_only=True)
class TransitionResult:
    """전환기 목표 합산 실행 결과.

    @doc: knowledge/semantic/design/Deploy.md#1378-전환기-반반-합산-목표-만들기켤-때만
    """

    status: str  # "done" | "before_window" | "stopped" | "failed"
    detail: str | None = None
    warning: str | None = None
    metadata: dict[str, Any] | None = None


def _write_json_atomic(path: Path, document: dict[str, Any]) -> None:
    text = json.dumps(document, ensure_ascii=False, indent=2) + "\n"
    fd, tmp_name = tempfile.mkstemp(dir=path.parent, prefix=".transition-out-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            stream.write(text)
            stream.flush()
            os.fsync(stream.fileno())
        os.chmod(tmp_name, 0o600)
        os.replace(tmp_name, path)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def run_transition_targets(
    plan: TransitionPlan,
    *,
    day: date,
    base_args: Sequence[str],
    targets_dir: Path,
    allocation_dir: Path | None,
    models_dir: Path | None,
    run_module: RunModule,
    timeout: float,
    is_stopping: object = None,
) -> TransitionResult:
    """전환기 동안 두 임시 폴더에 각각 목표를 만들고 합산해 `<targets_dir>/<day>.json`에 쓴다.

    - `day < start_day`: `before_window`(단일 모델 기존 경로 사용)
    - `day > until_day`: `failed`(자동 100% 전환/되돌리기 금지, 사람이 결정)

    @doc: knowledge/semantic/design/Deploy.md#1378-전환기-반반-합산-목표-만들기켤-때만
    """
    window = plan.window
    if day < window.start_day:
        return TransitionResult(status="before_window")
    if day > window.until_day:
        return TransitionResult(
            status="failed",
            detail=(
                f"전환기({window.start_day}~{window.until_day})가 끝났습니다. "
                "자동으로 100% 전환하거나 되돌리지 않으므로, 사람이 전환기 설정을 갱신하거나 제거해야 합니다"
            ),
        )
    name = f"{day.isoformat()}.json"
    old_dir = Path(tempfile.mkdtemp(dir=targets_dir, prefix=".transition-old-"))
    new_dir = Path(tempfile.mkdtemp(dir=targets_dir, prefix=".transition-new-"))
    try:
        docs: list[tuple[dict[str, Any], str]] = []
        for label, spec, folder in (("old", plan.old, old_dir), ("new", plan.new, new_dir)):
            args = [
                *base_args,
                "--targets-dir", str(folder),
                *spec.args(allocation_dir=allocation_dir, models_dir=models_dir),
            ]
            result: CommandResult = run_module("roboframework.experiments", args, max(1.0, timeout / 2), True)
            if is_stopping is not None and getattr(is_stopping, "is_set", lambda: False)() and result.code is None:
                return TransitionResult(status="stopped")
            path = folder / name
            if result.code != 0 or not path.is_file():
                detail = (result.stderr or "").strip().splitlines()[-1:] or [f"exit code {result.code}"]
                return TransitionResult(status="failed", detail=f"전환기 {label} 목표 생성 실패: {detail[0]}")
            raw = path.read_bytes()
            docs.append((json.loads(raw.decode("utf-8")), hashlib.sha256(raw).hexdigest()))
        (old_doc, old_sha), (new_doc, new_sha) = docs
        blended = blend_target_documents(old_doc, new_doc, window=window, old_sha256=old_sha, new_sha256=new_sha)
        warning = small_account_warning(plan.account_value_won) if plan.account_value_won is not None else None
        _write_json_atomic(targets_dir / name, blended)
        meta: dict[str, Any] = {
            "start_day": window.start_day.isoformat(),
            "until_day": window.until_day.isoformat(),
            "new_share": str(window.new_share),
            "old_share": str(window.old_share),
            "old_attempt": plan.old.attempt,
            "new_attempt": plan.new.attempt,
        }
        if warning is not None:
            meta["warning"] = warning
        return TransitionResult(status="done", warning=warning, metadata=meta)
    except (OSError, UnicodeDecodeError, ValueError, KeyError, TypeError) as error:
        return TransitionResult(status="failed", detail=f"전환기 목표 합산 실패: {error}")
    finally:
        shutil.rmtree(old_dir, ignore_errors=True)
        shutil.rmtree(new_dir, ignore_errors=True)
