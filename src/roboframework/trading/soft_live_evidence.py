"""완화 경로의 검증과 후보를 함께 동결한다. 실전 포인터나 허가는 쓰지 않는다.

@doc: knowledge/semantic/design/EngineLive.md#781-완화-후보의-실전-심사-자료
"""

import hashlib
import json
import os
import re
import stat
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

from roboframework.experiments.allocation import AllocationSetting
from roboframework.experiments.journal import AttemptStatus, ExperimentJournal
from roboframework.experiments.live_allocation import DEFAULT_RETRAIN_DAYS, policy_fingerprint
from roboframework.experiments.replay_inputs import _read_manifest
from roboframework.experiments.research_gate import _local_read, _verify_research
from roboframework.market import Market, require_aware
from roboframework.models.allocation_policy import POLICY_FILE, WEIGHTS_FILE
from roboframework.services.market_days import MarketCalendar
from roboframework.trading.accounts import AccountPaths
from roboframework.trading.live_permit import read_own_bytes, sync_folder, without_twins
from roboframework.trading.paper_pilot import Tier, _evaluate_pilot, read_plan

_FORMAT = "roboframework.soft-live-evidence"
_MANIFEST = "evidence.json"
_SHA = re.compile(r"[0-9a-f]{64}")
_POLICY = (POLICY_FILE, WEIGHTS_FILE)
_PREDICTION = ("proposal.json", "result.json", "predictions.parquet")


@dataclass(frozen=True, slots=True)
class SoftLiveEvidence:
    """완화 모의 검증과 같은 예측·정책을 묶어 확인한 실전 심사용 자료.

    @doc: knowledge/semantic/design/EngineLive.md#781-완화-후보의-실전-심사-자료
    """

    id: str
    folder: Path
    manifest: dict[str, Any]
    policy: dict[str, bytes]


def export_soft_live_evidence(
    paths: AccountPaths, pilot_id: str, calendar: MarketCalendar, output: Path, *, now: datetime,
) -> SoftLiveEvidence:
    """증거와 후보를 검증하고 별도 폴더에 넣는다. 실행 상태와 허가는 바꾸지 않는다.

    @doc: knowledge/semantic/design/EngineLive.md#781-완화-후보의-실전-심사-자료
    """
    now = require_aware(now, "now").astimezone(Market.KR.timezone)
    plan = read_plan(paths, pilot_id)
    if plan.tier is not Tier.SOFT or plan.research_allocations is None:
        raise ValueError("a soft pilot is required to export research evidence")
    report, completed = _evaluate_pilot(paths, plan, calendar, today=now.date())
    if not report["paper_requirements_met"]:
        raise ValueError("twenty reconciled paper sessions and the registered performance must pass")
    sessions = [row["evidence"] for row in completed]
    if any(require_aware(datetime.fromisoformat(row["settled_at"]), "settled_at") > now for row in sessions):
        raise ValueError("a paper settlement is later than the evidence export")

    saved = _verify_research(ExperimentJournal(plan.research_allocations), plan.trial)
    proof = saved.proof
    number = proof["prediction_attempt"]
    setting = saved.setting
    roll = completed[0]["target"]["allocation"]["roll_start"]
    if not isinstance(roll, str) or date.fromisoformat(roll) > plan.start:
        raise ValueError("the paper pilot has no usable rolling start")
    expected_target = (
        plan.experiment_id, number, proof["settings_id"], plan.trial, plan.fingerprint,
        plan.research_gate, proof["allocation_id"], saved.fold, roll,
    )
    trial_count = saved.journal.count()
    if (
        proof["gate1_evidence"] != plan.research_gate
        or proof["policy_fingerprint"] != plan.fingerprint
        or proof["prediction_experiment_id"] != plan.experiment_id
        or any(_target_origin(row["target"]) != expected_target for row in completed)
        or not _same_settings(completed, setting, proof, trial_count)
    ):
        raise ValueError("the paper sessions and the verified research candidate differ")

    assets = {f"policy/{name}": saved.files[name] for name in _POLICY}
    assets.update(_forecast_files(saved.journal, number))
    manifest = {
        "format": _FORMAT,
        "format_version": 1,
        "pilot": plan.id,
        "plan": plan.to_document(),
        "sessions": sessions,
        "net_return": report["net_return"],
        "checked_at": now.isoformat(),
        "candidate": proof | {
            "fold": saved.fold, "roll_start": roll, "setting": setting.to_document(),
            "prediction_trial_count": trial_count, "retrain_days": DEFAULT_RETRAIN_DAYS,
        },
        "files": {name: _sha256(content) for name, content in assets.items()},
    }
    return _publish(output, manifest, assets, forbid=(paths.folder, plan.research_allocations.parent))


def read_soft_live_evidence(output: Path, evidence_id: str) -> SoftLiveEvidence:
    """동결한 내용의 해시와 후보의 짝을 다시 확인한다.

    @doc: knowledge/semantic/design/EngineLive.md#781-완화-후보의-실전-심사-자료
    """
    _directory(output)
    folder = output / _hash(evidence_id)
    _directory(folder)
    raw = _read(folder, _MANIFEST)
    if _sha256(raw) != evidence_id:
        raise ValueError("the soft-live evidence manifest does not match its ID")
    try:
        manifest = json.loads(raw, object_pairs_hook=without_twins)
        return _read_verified(folder, evidence_id, manifest)
    except (ArithmeticError, AttributeError, KeyError, RecursionError, TypeError) as error:
        raise ValueError("invalid soft-live evidence") from error


def _read_verified(folder: Path, evidence_id: str, manifest: dict[str, Any]) -> SoftLiveEvidence:
    if (
        manifest["format"] != _FORMAT or type(manifest["format_version"]) is not int
        or manifest["format_version"] != 1
    ):
        raise ValueError("unexpected soft-live evidence format")
    plan, candidate = manifest["plan"], manifest["candidate"]
    setting = AllocationSetting.from_document(candidate["setting"])
    dates = [date.fromisoformat(day) for day in plan["days"]]
    checked_at = require_aware(datetime.fromisoformat(manifest["checked_at"]), "checked_at")
    returns, benchmark = Decimal(manifest["net_return"]), Decimal(plan["benchmark"])
    if (
        manifest["pilot"] != _sha256(_canonical(plan))
        or plan["tier"] != "soft" or len(dates) != Tier.SOFT.sessions
        or dates != sorted(set(dates)) or dates[0].isoformat() != plan["start"]
        or date.fromisoformat(candidate["roll_start"]) > dates[0]
        or not returns.is_finite() or not benchmark.is_finite() or returns <= benchmark
        or setting.rule != "grpo" or setting.trial is not None or setting.id != candidate["allocation_setting_id"]
    ):
        raise ValueError("the soft-live plan, performance or allocation does not qualify")
    for name in ("allocation_id", "settings_id", "gate1_evidence", "policy_fingerprint", "prediction_experiment_id"):
        _hash(candidate[name])
    if (
        (candidate["trial"], candidate["prediction_experiment_id"], candidate["gate1_evidence"], candidate["policy_fingerprint"])
        != (plan["trial"], plan["experiment_id"], plan["research_gate"], plan["fingerprint"])
    ):
        raise ValueError("the soft-live candidate differs from the paper plan")
    _sessions(manifest["sessions"], dates, checked_at)
    number = candidate["prediction_attempt"]
    if any(type(value) is not int or value < 1 for value in (
        number, candidate["fold"], candidate["prediction_trial_count"], candidate["retrain_days"],
    )):
        raise ValueError("invalid soft-live prediction, allocation fold or rolling settings")
    files = manifest["files"]
    if set(files) != {
        *(f"policy/{name}" for name in _POLICY),
        *(f"journal/{number:06d}/{name}" for name in _PREDICTION),
    }:
        raise ValueError("the soft-live evidence does not contain exactly the expected files")
    policy: dict[str, bytes] = {}
    for name, digest in files.items():
        path = folder / name
        for parent in path.parents:
            if parent == folder:
                break
            _directory(parent)
        content = _read(path.parent, path.name)
        if _sha256(content) != _hash(digest):
            raise ValueError(f"the frozen soft-live file {name} has changed")
        if name.startswith("policy/"):
            policy[path.name] = content
    if policy_fingerprint(policy) != candidate["policy_fingerprint"]:
        raise ValueError("the frozen weights differ from the paper policy")
    journal = ExperimentJournal(folder / "journal")
    forecast = journal.read(number)
    if (
        forecast.status is not AttemptStatus.SUCCEEDED
        or journal.count() != candidate["prediction_trial_count"]
        or forecast.members or forecast.is_portfolio_trial or forecast.is_allocation_trial
        or (forecast.experiment_id, forecast.settings_id)
        != (candidate["prediction_experiment_id"], candidate["settings_id"])
    ):
        raise ValueError("the frozen prediction differs from the paper policy")
    return SoftLiveEvidence(evidence_id, folder, manifest, policy)


def _sessions(sessions: list[dict[str, str]], days: list[date], checked_at: datetime) -> None:
    if [date.fromisoformat(row["day"]) for row in sessions] != days:
        raise ValueError("the evidence does not cover the registered twenty sessions in order")
    for day, row in zip(days, sessions, strict=True):
        for name in ("target_sha256", "journal_sha256", "close_sha256"):
            _hash(row[name])
        at = require_aware(datetime.fromisoformat(row["settled_at"]), "settled_at")
        if at.astimezone(Market.KR.timezone).date() != day or at > checked_at:
            raise ValueError("the soft-live evidence has an invalid settlement date")


def _same_settings(
    completed: tuple[dict[str, Any], ...], setting: AllocationSetting, proof: dict[str, object], trial_count: int,
) -> bool:
    from roboframework.experiments.targets import ChosenPolicy, _rule_setting

    policy = ChosenPolicy(trial=proof["trial"], setting=setting,
                          learned_on={"experiment_id": proof["prediction_experiment_id"]})
    chosen = setting.choices()
    rule = _rule_setting(policy)
    return all(
        row["target"]["allocation"].get("rule") == setting.rule
        and row["target"]["allocation"].get("choices") == chosen
        and row["target"]["allocation"].get("rule_setting") == rule
        and row["target"]["allocation"].get("trial_count") == trial_count
        and row["target"]["allocation"].get("retrain_days") == DEFAULT_RETRAIN_DAYS
        for row in completed
    )


def _forecast_files(journal: ExperimentJournal, number: int) -> dict[str, bytes]:
    snapshot = journal.directory.parent
    expected = _read_manifest(snapshot, snapshot.name)
    source = journal.finished_folder(number)
    found = {}
    for name in _PREDICTION:
        path = source / name
        relative = path.relative_to(snapshot).as_posix()
        content = _local_read(snapshot, path)
        if _sha256(content) != expected.get(relative):
            raise ValueError(f"the Gate1 prediction file {name} changed during export")
        found[relative] = content
    return found


def _target_origin(target: dict[str, Any]) -> tuple[object, ...]:
    allocation = target["allocation"]
    return (
        target["experiment_id"], target["attempt"], target["settings_id"], allocation["trial"],
        allocation["fingerprint"], allocation["paper_research_gate"], allocation["research_allocation_id"],
        allocation["fold"], allocation["roll_start"],
    )


def _publish(
    output: Path, manifest: dict[str, Any], assets: dict[str, bytes], *, forbid: tuple[Path, ...],
) -> SoftLiveEvidence:
    if not output.is_absolute() or output.resolve() != output:
        raise ValueError("the evidence output must be an absolute path without links")
    if any(output.is_relative_to(path.resolve()) or path.resolve().is_relative_to(output) for path in forbid):
        raise ValueError("the evidence output must be separate from the paper account and research journal")
    output.mkdir(mode=0o700, exist_ok=True)
    _directory(output)
    raw = _canonical(manifest) + b"\n"
    evidence_id = _sha256(raw)
    final = output / evidence_id
    if os.path.lexists(final):
        return read_soft_live_evidence(output, evidence_id)
    with TemporaryDirectory(prefix=".soft-evidence-", dir=output) as scratch:
        stage_root = Path(scratch)
        stage = stage_root / evidence_id
        stage.mkdir(mode=0o700)
        for name, content in assets.items():
            _put(stage, name, content)
        _put(stage, _MANIFEST, raw)
        read_soft_live_evidence(stage_root, evidence_id)
        if os.path.lexists(final):
            return read_soft_live_evidence(output, evidence_id)
        stage.rename(final)
        sync_folder(output)
    return read_soft_live_evidence(output, evidence_id)


def _put(root: Path, name: str, content: bytes) -> None:
    path = root / name
    folder = root
    for part in Path(name).parts[:-1]:
        folder /= part
        folder.mkdir(mode=0o700, exist_ok=True)
        _directory(folder)
    with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as stream:
        stream.write(content)
        stream.flush()
        os.fsync(stream.fileno())
    sync_folder(path.parent)


def _directory(path: Path) -> None:
    info = path.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid not in (0, os.geteuid()) or info.st_mode & 0o022:
        raise ValueError(f"{path} must be a directory writable only by its owner")


def _read(folder: Path, name: str) -> bytes:
    found = read_own_bytes(folder, name, (folder / name).lstat().st_size)
    if found is None:
        raise ValueError(f"missing soft-live file {name}")
    return found


def _canonical(document: Any) -> bytes:
    return json.dumps(document, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _hash(value: object) -> str:
    if not isinstance(value, str) or _SHA.fullmatch(value) is None:
        raise ValueError("the soft-live evidence needs a SHA-256 identifier")
    return value
