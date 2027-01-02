"""운용에 쓰는 정책과 1층을 가리키는 파일(current.json)과, 그것이 가리키는 다시 배운 정책의 폴더를 읽는다.

@doc: knowledge/semantic/design/Experiments.md#564-가리키는-파일의-1층과-정책
"""

import json
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import date, datetime
from os import PathLike
from pathlib import Path, PurePosixPath
from typing import Any

from roboframework.market import require_aware
from roboframework.models.allocation_policy import POLICY_FILE, WEIGHTS_FILE

from .allocation import AllocationSetting, is_allocation_document
from .journal import AttemptStatus, ExperimentJournal
from .live_allocation import policy_fingerprint
from .policy_test import DEPLOY_FILE, PolicyTestRequest

# @doc: knowledge/semantic/design/Experiments.md#564-가리키는-파일의-1층과-정책
POINTER_FILE = "current.json"
# @doc: knowledge/semantic/design/Experiments.md#564-가리키는-파일의-1층과-정책
POLICIES_FOLDER = "policies"
_FORMAT = "roboframework.policy-pointer"
_FORMAT_VERSION = 1
_DEPLOY_FORMAT = ("roboframework.deploy-policy", 1)
# 실전 계좌의 가리키는 파일은 live_pointer가 읽는다.
_ACCOUNT = "paper"
_BROKEN = (AttributeError, KeyError, OSError, RecursionError, TypeError, ValueError)


class PointerUnusable(ValueError):
    """가리키는 파일이나 그 정책이 없거나, 깨졌거나, 서로 다르다. 앞의 정책으로 바꾸지 않는다.

    @doc: knowledge/semantic/design/Experiments.md#564-가리키는-파일의-1층과-정책
    """


class WrongAccount(ValueError):
    """가리키는 파일이 다른 계좌의 것이다. 정책의 탈이 아니라 부른 쪽의 설정이 틀린 것이다.

    @doc: knowledge/semantic/design/Experiments.md#56-그날의-목표-비중
    """


@dataclass(frozen=True, slots=True, kw_only=True)
class DeployedPolicy:
    """다시 배운 정책의 폴더(deploy.json과 첫 씨앗의 정책 파일)에서 읽은 것. document는 deploy.json의 내용이다.

    @doc: knowledge/semantic/design/Experiments.md#564-가리키는-파일의-1층과-정책
    """

    document: Mapping[str, Any] = field(repr=False)
    setting: AllocationSetting
    request: PolicyTestRequest
    test_id: str
    learned_to: date
    files: Mapping[str, bytes] = field(repr=False)


def read_deployed_policy(folder: str | PathLike[str]) -> DeployedPolicy:
    """deploy.json과 그것이 가리키는 정책 파일을 읽는다. 읽을 수 없으면 PointerUnusable.

    @doc: knowledge/semantic/design/Experiments.md#564-가리키는-파일의-1층과-정책
    """
    place = Path(folder)
    try:
        document = json.loads((place / DEPLOY_FILE).read_text(encoding="utf-8"))
        setting = AllocationSetting.from_document(document["setting"])
        inside = PurePosixPath(document["policy"])
        if inside.is_absolute() or ".." in inside.parts:
            raise ValueError(f"the policy {inside} is outside the folder")
        return DeployedPolicy(
            document=document,
            setting=setting,
            request=PolicyTestRequest(setting=setting, seed_count=len(document["seeds"])),
            test_id=document["based_on"]["test_id"],
            learned_to=date.fromisoformat(document["training"]["end"]),
            files={name: (place / inside / name).read_bytes() for name in (POLICY_FILE, WEIGHTS_FILE)},
        )
    except _BROKEN as error:
        raise PointerUnusable(f"{place / DEPLOY_FILE} is not a deployed policy: {error!r}") from error


@dataclass(frozen=True, slots=True, kw_only=True)
class PointedPolicy:
    """가리키는 파일이 정한 1층(attempt, experiment_id, roll_start)과 정책. shown은 목표 파일의 deployed 칸이다.

    @doc: knowledge/semantic/design/Experiments.md#564-가리키는-파일의-1층과-정책
    """

    attempt: int
    experiment_id: str
    settings_id: str
    roll_start: date
    trial: int
    setting: AllocationSetting
    files: Mapping[str, bytes] = field(repr=False)
    fingerprint: str
    shown: Mapping[str, str]
    holdout_warm_start: bool = False


def read_policy_pointer(
    folder: str | PathLike[str], allocations: ExperimentJournal, day: date, account: str | None = None
) -> PointedPolicy:
    """live 폴더의 가리키는 파일과 정책을 읽고 서로 맞는지 본다. 하나라도 다르면 PointerUnusable.

    account를 주면 파일의 계좌가 그 이름이어야 하고, 아니면 WrongAccount다.

    @doc: knowledge/semantic/design/Experiments.md#564-가리키는-파일의-1층과-정책
    """
    path = Path(folder) / POINTER_FILE
    try:
        pointer = json.loads(path.read_text(encoding="utf-8"))
        if (pointer["format"], pointer["format_version"]) != (_FORMAT, _FORMAT_VERSION):
            raise ValueError("unknown format")
        if account is not None and pointer["account"] != account:
            raise WrongAccount(f"{path} is for the account {pointer['account']!r}, not {account!r}")
        if pointer["account"] != _ACCOUNT:
            raise ValueError(f"the account must be {_ACCOUNT!r}, got {pointer['account']!r}")
        name = pointer["policy"]
        if not isinstance(name, str) or name in ("", ".", "..") or "/" in name or "\\" in name:
            raise ValueError(f"the policy must be the name of a folder, got {name!r}")
        prediction = pointer["prediction"]
        if type(prediction["attempt"]) is not int:
            raise ValueError("the attempt of the first layer must be a number")
        roll_start = date.fromisoformat(prediction["roll_start"])
        holdout_warm_start = prediction.get("holdout_warm_start", False)
        if not isinstance(holdout_warm_start, bool):
            raise ValueError("holdout_warm_start must be boolean")
        require_aware(datetime.fromisoformat(pointer["changed_at"]), "changed_at")
        date.fromisoformat(f"{pointer['month']}-01")
        first = {key: prediction[key] for key in ("attempt", "experiment_id", "settings_id")}
        named = {key: pointer[key] for key in ("fingerprint", "test_id", "setting_id", "training_end")}
        shown = {
            "account": pointer["account"], "policy": name, "month": pointer["month"], "changed_at": pointer["changed_at"],
            **{key: value for key, value in named.items() if key != "fingerprint"},
        }  # fmt: skip
        if not all(isinstance(value, str) for value in (*shown.values(), *list(first.values())[1:], named["fingerprint"])):
            raise ValueError("a value is not text")
    except WrongAccount:
        raise
    except _BROKEN as error:
        raise PointerUnusable(f"{path} cannot be used: {error!r}") from error
    deployed, trial = read_checked_policy(
        Path(folder) / POLICIES_FOLDER / name, allocations, day, named=named, first=first, said_by=str(path)
    )
    return PointedPolicy(
        **first, roll_start=roll_start, trial=trial, setting=deployed.setting, files=deployed.files,
        fingerprint=named["fingerprint"], shown=shown, holdout_warm_start=holdout_warm_start,
    )  # fmt: skip


def read_checked_policy(
    folder: str | PathLike[str],
    allocations: ExperimentJournal,
    day: date,
    *,
    named: Mapping[str, str],
    first: Mapping[str, Any],
    said_by: str,
) -> tuple[DeployedPolicy, int]:
    """그날의 목표를 낼 수 있는 정책인지 보고, 정책과 그것이 나온 운용 시도의 번호를 낸다. 아니면 PointerUnusable.

    named(fingerprint, test_id, setting_id, training_end 가운데 아는 것)와 first(1층의 attempt, experiment_id,
    settings_id)가 폴더의 것과 같아야 한다. said_by는 그 값을 말한 쪽의 이름이다.

    @doc: knowledge/semantic/design/Experiments.md#564-가리키는-파일의-1층과-정책
    """
    place = Path(folder)
    deployed = read_deployed_policy(place)
    try:
        document, based_on, source = deployed.document, deployed.document["based_on"], deployed.document["source"]
        found = {
            "fingerprint": policy_fingerprint(deployed.files),
            "test_id": deployed.test_id,
            "setting_id": deployed.setting.id,
            "training_end": deployed.learned_to.isoformat(),
        }
        trial = source["allocation_trial"]
        learned = {**source["prediction"], "settings_id": source["settings_id"]}
        if (document["format"], document["format_version"]) != _DEPLOY_FORMAT:
            raise ValueError("unknown format")
        if based_on["early_passed"] is not True or based_on["late_passed"] is not True:
            raise ValueError("it is not based on a passed two-period test")
        if type(trial) is not int:
            raise ValueError("the allocation attempt must be a number")
    except _BROKEN as error:
        raise PointerUnusable(f"{place / DEPLOY_FILE} cannot be used: {error!r}") from error
    differing = [key for key in named if named[key] != found[key]] + [key for key in first if first[key] != learned.get(key)]
    if deployed.test_id != deployed.request.id(first["experiment_id"], first["settings_id"]):
        differing.append("the two-period test of this setting and first layer")
    if differing:
        raise PointerUnusable(f"{said_by} and {place} differ in {', '.join(differing)}")
    if deployed.learned_to >= day:
        raise PointerUnusable(f"the policy learned up to {deployed.learned_to}, so it cannot decide for {day}")
    _require_trial(allocations, trial, deployed.setting, first)
    return deployed, trial


def _require_trial(
    allocations: ExperimentJournal, trial: int, setting: AllocationSetting, first: Mapping[str, object]
) -> None:
    """정책이 나온 운용 시도의 설정과 1층이 정책의 것과 같은지 본다. 시도의 정책 파일은 보지 않는다."""
    if trial not in {attempt.number for attempt in allocations.attempts()}:
        raise PointerUnusable(f"no allocation attempt with the number {trial}, which the policy was learned from")
    attempt = allocations.read(trial)
    if attempt.status is not AttemptStatus.SUCCEEDED or not is_allocation_document(attempt.experiment):
        raise PointerUnusable(f"attempt {trial} is not an allocation attempt that succeeded")
    predictions = attempt.experiment["predictions"]
    learned = (predictions["number"], predictions["experiment_id"], attempt.settings_id)
    if learned != (first["attempt"], first["experiment_id"], first["settings_id"]):
        raise PointerUnusable(f"allocation attempt {trial} learned from another first layer than the policy")
    if AllocationSetting.from_document(attempt.experiment["setting"]).id != setting.id:
        raise PointerUnusable(f"allocation attempt {trial} has another setting than the policy")
