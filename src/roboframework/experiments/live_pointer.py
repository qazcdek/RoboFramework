"""실전 계좌가 무엇으로 운용하는지 가리키는 파일(live-account/current.json): 모양, 읽기, 정책의 폴더에 링크가 없는지 보기.

@doc: knowledge/semantic/design/Experiments.md#566-실전-계좌의-목표
"""

from __future__ import annotations

import enum
import json
import os
import re
import stat
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import date, datetime
from os import PathLike
from pathlib import Path
from typing import TYPE_CHECKING, Any

from roboframework.market import require_aware

from .journal import ExperimentJournal
from .policy_pointer import (
    POINTER_FILE,
    POLICIES_FOLDER,
    DeployedPolicy,
    PointerUnusable,
    WrongAccount,
    read_checked_policy,
)

if TYPE_CHECKING:
    from roboframework.trading.soft_live_evidence import SoftLiveEvidence

# 바꾸기 앞의 파일을 남기는 폴더.
# @doc: knowledge/semantic/design/Experiments.md#566-실전-계좌의-목표
PREVIOUS_FOLDER = "previous"
# @doc: knowledge/semantic/design/Experiments.md#566-실전-계좌의-목표
SOFT_PILOTS_FOLDER = "soft-pilots"
# 배우지 않고 쓸 수 있는 3층의 규칙 하나.
# @doc: knowledge/semantic/design/Experiments.md#566-실전-계좌의-목표
LIVE_RULE = "equal_weight"
_FORMAT = "roboframework.policy-pointer"
_FORMAT_VERSION = 2
_PILOT_FORMAT_VERSION = 3
_ACCOUNT = "live"
_SIZE_LIMIT = 64 * 1024
_HASH = re.compile(r"[0-9a-f]{64}")
_KEYS = {"format", "format_version", "account", "kind", "planned", "changed_at", "prediction", "policy", "rule"}


class PointerKind(enum.StrEnum):
    """가리키는 것: 다시 배운 정책, 완화 후보, 배우지 않는 규칙, 현금.

    @doc: knowledge/semantic/design/Experiments.md#566-실전-계좌의-목표
    """

    POLICY = "policy"
    PILOT = "pilot"
    RULE = "rule"
    CASH = "cash"


@dataclass(frozen=True, slots=True, kw_only=True)
class LivePrediction:
    """실전의 1층: 굳힌 시도와 굴리기의 첫날, 모든 날로 다시 배우는지.

    @doc: knowledge/semantic/design/Experiments.md#566-실전-계좌의-목표
    """

    attempt: int
    experiment_id: str
    settings_id: str
    roll_start: date
    full_history: bool

    def __post_init__(self) -> None:
        _number(self.attempt, "attempt")
        _hash(self.experiment_id, "experiment_id")
        _hash(self.settings_id, "settings_id")
        _day(self.roll_start, "roll_start")
        if type(self.full_history) is not bool:
            raise ValueError("full_history must be true or false")


@dataclass(frozen=True, slots=True, kw_only=True)
class LivePolicy:
    """실전의 다시 배운 정책: policies/ 아래의 폴더 이름과 그 정책이 맞는지 볼 값.

    @doc: knowledge/semantic/design/Experiments.md#566-실전-계좌의-목표
    """

    name: str
    fingerprint: str
    test_id: str
    setting_id: str
    training_end: date
    month: str

    def __post_init__(self) -> None:
        name = self.name
        if not isinstance(name, str) or name in ("", ".", "..") or "/" in name or "\\" in name or "\0" in name:
            raise ValueError(f"the policy must be the name of a folder, got {name!r}")
        for key in ("fingerprint", "test_id", "setting_id"):
            _hash(getattr(self, key), key)
        _day(self.training_end, "training_end")
        if not isinstance(self.month, str) or not re.fullmatch(r"[0-9]{4}-(0[1-9]|1[0-2])", self.month):
            raise ValueError(f"month must be YYYY-MM, got {self.month!r}")


@dataclass(frozen=True, slots=True, kw_only=True)
class LiveRule:
    """실전의 배우지 않는 규칙: equal_weight 운용 시도의 번호와 그 설정의 ID.

    @doc: knowledge/semantic/design/Experiments.md#566-실전-계좌의-목표
    """

    allocation_trial: int
    setting_id: str
    name: str = LIVE_RULE

    def __post_init__(self) -> None:
        if self.name != LIVE_RULE:
            raise ValueError(f"the rule must be {LIVE_RULE}, got {self.name!r}")
        _number(self.allocation_trial, "allocation_trial")
        _hash(self.setting_id, "setting_id")


@dataclass(frozen=True, slots=True, kw_only=True)
class LivePilot:
    """완화 모의 검증 증거의 해시. 다시 배운 정식 정책과 다른 종류다.

    @doc: knowledge/semantic/design/Experiments.md#566-실전-계좌의-목표
    """

    evidence_id: str

    def __post_init__(self) -> None:
        _hash(self.evidence_id, "evidence_id")


@dataclass(frozen=True, slots=True, kw_only=True)
class LivePointer:
    """실전의 가리키는 파일의 내용. 1층이 없으면 현금이고, 있으면 정책, 규칙, 완화 후보 가운데 꼭 하나다.

    planned는 이 파일을 넣은 장부의 줄의 해시다. 장부에 적기 앞에는 비워 둘 수 있지만 파일로 쓰지는 못한다.

    @doc: knowledge/semantic/design/Experiments.md#566-실전-계좌의-목표
    """

    changed_at: datetime
    planned: str | None = None
    prediction: LivePrediction | None = None
    policy: LivePolicy | None = None
    rule: LiveRule | None = None
    pilot: LivePilot | None = None

    def __post_init__(self) -> None:
        require_aware(self.changed_at, "changed_at")
        if self.planned is not None:
            _hash(self.planned, "planned")
        for name, kind in (("prediction", LivePrediction), ("policy", LivePolicy), ("rule", LiveRule), ("pilot", LivePilot)):
            value = getattr(self, name)
            if value is not None and not isinstance(value, kind):
                raise TypeError(f"{name} must be {kind.__name__}, got {type(value).__name__}")
        layers = sum(item is not None for item in (self.policy, self.rule, self.pilot))
        if layers != (0 if self.prediction is None else 1):
            raise ValueError("give a first layer with one policy, rule or pilot, or none of them for cash")
        if self.pilot is not None and self.prediction is not None and self.prediction.full_history:
            raise ValueError("the pilot uses the tested forecasting length from the paper sessions")

    @property
    def kind(self) -> PointerKind:
        """무엇을 가리키는지."""
        if self.prediction is None:
            return PointerKind.CASH
        if self.pilot is not None:
            return PointerKind.PILOT
        return PointerKind.RULE if self.policy is None else PointerKind.POLICY

    def to_document(self) -> dict[str, Any]:
        """파일에 적는 JSON 값."""
        first, policy, rule = self.prediction, self.policy, self.rule
        document = {
            "format": _FORMAT, "format_version": _FORMAT_VERSION, "account": _ACCOUNT, "kind": self.kind.value,
            "planned": self.planned, "changed_at": self.changed_at.isoformat(),
            "prediction": None if first is None else {
                "attempt": first.attempt, "experiment_id": first.experiment_id, "settings_id": first.settings_id,
                "roll_start": first.roll_start.isoformat(), "full_history": first.full_history,
            },
            "policy": None if policy is None else {
                "name": policy.name, "fingerprint": policy.fingerprint, "test_id": policy.test_id,
                "setting_id": policy.setting_id, "training_end": policy.training_end.isoformat(), "month": policy.month,
            },
            "rule": None if rule is None else {
                "name": rule.name, "allocation_trial": rule.allocation_trial, "setting_id": rule.setting_id,
            },
        }  # fmt: skip
        if self.pilot is not None:
            document["format_version"] = _PILOT_FORMAT_VERSION
            document["pilot"] = {"evidence_id": self.pilot.evidence_id}
        return document

    @classmethod
    def from_document(cls, document: object) -> "LivePointer":
        """to_document의 값을 읽는다. 다른 계좌의 것이면 WrongAccount, 한 칸이라도 다르면 ValueError."""
        if not isinstance(document, dict):
            raise ValueError("it is not an object")
        if isinstance(document.get("account"), str) and document["account"] != _ACCOUNT:
            raise WrongAccount(f"it is for the account {document['account']!r}, not {_ACCOUNT!r}")
        version = document.get("format_version")
        if (
            document.get("format") != _FORMAT or type(version) is not int
            or version not in (_FORMAT_VERSION, _PILOT_FORMAT_VERSION)
        ):
            raise ValueError("unknown format")
        keys = _KEYS | {"pilot"} if version == _PILOT_FORMAT_VERSION else _KEYS
        if set(document) != keys:
            raise ValueError(f"the keys must be {sorted(keys)}, got {sorted(document)}")
        first = _part(document["prediction"], "prediction", LivePrediction, "roll_start")
        found = cls(
            changed_at=datetime.fromisoformat(document["changed_at"]),
            planned=_hash(document["planned"], "planned"),
            prediction=first,
            policy=_part(document["policy"], "policy", LivePolicy, "training_end"),
            rule=_part(document["rule"], "rule", LiveRule),
            pilot=_part(document.get("pilot"), "pilot", LivePilot),
        )
        # 값이 같아 보이는 다른 모양(2.0, true, 다른 꼴의 날짜)과 틀린 kind를 받지 않는다.
        if json.dumps(found.to_document(), sort_keys=True) != json.dumps(document, sort_keys=True):
            raise ValueError("a value is not written as it should be")
        return found


def _part[T](value: object, name: str, kind: type[T], day: str | None = None) -> T | None:
    if value is None:
        return None
    if not isinstance(value, dict):
        raise ValueError(f"{name} must be an object or null")
    given = dict(value)
    if set(given) != set(kind.__dataclass_fields__):  # type: ignore[attr-defined]
        raise ValueError(f"the keys of {name} must be {sorted(kind.__dataclass_fields__)}, got {sorted(given)}")  # type: ignore[attr-defined]
    if day is not None:
        given[day] = date.fromisoformat(given[day])
    return kind(**given)


def _number(value: object, name: str) -> None:
    if type(value) is not int or value < 1:
        raise ValueError(f"{name} must be a positive integer, got {value!r}")


def _hash(value: object, name: str) -> str:
    if not isinstance(value, str) or not _HASH.fullmatch(value):
        raise ValueError(f"{name} must be 64 lowercase hexadecimal digits, got {value!r}")
    return value


def _day(value: object, name: str) -> None:
    if type(value) is not date:
        raise ValueError(f"{name} must be a date, got {value!r}")


def read_live_pointer(folder: str | PathLike[str]) -> LivePointer:
    """실전의 폴더의 가리키는 파일을 읽는다. 읽을 수 없으면 PointerUnusable, 다른 계좌의 것이면 WrongAccount.

    @doc: knowledge/semantic/design/Experiments.md#566-실전-계좌의-목표
    """
    path = Path(folder) / POINTER_FILE
    try:
        _require_real(Path(folder), ())
        handle = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
        with os.fdopen(handle, "rb") as stream:
            if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
                raise ValueError("it is not a regular file")
            content = stream.read(_SIZE_LIMIT + 1)
        if len(content) > _SIZE_LIMIT:
            raise ValueError(f"it is larger than {_SIZE_LIMIT} bytes")
        return LivePointer.from_document(json.loads(content.decode("utf-8"), object_pairs_hook=_no_repeats))
    except WrongAccount as wrong:
        raise WrongAccount(f"{path}: {wrong}") from None
    except (AttributeError, KeyError, OSError, RecursionError, TypeError, ValueError) as error:
        raise PointerUnusable(f"{path} cannot be used: {error!r}") from error


def _no_repeats(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    found = dict(pairs)
    if len(found) != len(pairs):
        raise ValueError("a key is repeated")
    return found


@dataclass(frozen=True, slots=True, kw_only=True)
class PointedLivePolicy:
    """실전이 가리키는 정책과 그것이 나온 운용 시도의 번호, 목표 파일의 deployed 칸.

    @doc: knowledge/semantic/design/Experiments.md#566-실전-계좌의-목표
    """

    trial: int
    deployed: DeployedPolicy = field(repr=False)
    shown: Mapping[str, str]


def read_live_policy(
    folder: str | PathLike[str], pointer: LivePointer, allocations: ExperimentJournal, day: date
) -> PointedLivePolicy:
    """실전이 가리키는 다시 배운 정책을 읽고 서로 맞는지 본다. 하나라도 다르거나 링크가 있으면 PointerUnusable.

    @doc: knowledge/semantic/design/Experiments.md#566-실전-계좌의-목표
    """
    policy, first = pointer.policy, pointer.prediction
    if policy is None or first is None:
        raise ValueError("the live pointer has no policy")
    place = Path(folder) / POLICIES_FOLDER / policy.name
    try:
        _require_real(Path(folder), (POLICIES_FOLDER, policy.name))
        for parent, folders, files in os.walk(place, onerror=_raise):
            for name in (*folders, *files):
                if (Path(parent) / name).is_symlink():
                    raise ValueError(f"{Path(parent) / name} is a link")
    except (OSError, ValueError) as error:
        raise PointerUnusable(f"{place} cannot be used: {error}") from error
    named = {
        "fingerprint": policy.fingerprint, "test_id": policy.test_id, "setting_id": policy.setting_id,
        "training_end": policy.training_end.isoformat(),
    }  # fmt: skip
    deployed, trial = read_checked_policy(
        place, allocations, day, named=named, said_by=str(Path(folder) / POINTER_FILE),
        first={"attempt": first.attempt, "experiment_id": first.experiment_id, "settings_id": first.settings_id},
    )  # fmt: skip
    shown = {
        "account": _ACCOUNT, "policy": policy.name, "month": policy.month, "changed_at": pointer.changed_at.isoformat(),
        **{key: value for key, value in named.items() if key != "fingerprint"},
    }  # fmt: skip
    return PointedLivePolicy(trial=trial, deployed=deployed, shown=shown)


def read_live_pilot(folder: str | PathLike[str], pointer: LivePointer) -> SoftLiveEvidence:
    """완화 후보의 증거를 읽고 동결한 예측과 굴리기의 첫날이 포인터와 같은지 확인한다.

    @doc: knowledge/semantic/design/Experiments.md#566-실전-계좌의-목표
    """
    from roboframework.storage.files import StorageError
    from roboframework.trading.live_guard import LivePermitError
    from roboframework.trading.soft_live_evidence import read_soft_live_evidence

    first, pilot = pointer.prediction, pointer.pilot
    if first is None or pilot is None:
        raise ValueError("the live pointer has no pilot")
    place = Path(folder)
    try:
        _require_real(place, (SOFT_PILOTS_FOLDER, pilot.evidence_id))
        evidence = read_soft_live_evidence(place / SOFT_PILOTS_FOLDER, pilot.evidence_id)
        chosen = evidence.manifest["candidate"]
        if (first.attempt, first.experiment_id, first.settings_id, first.roll_start.isoformat()) != (
            chosen["prediction_attempt"], chosen["prediction_experiment_id"], chosen["settings_id"], chosen["roll_start"],
        ):
            raise ValueError("the pilot evidence does not match the first-layer pointer")
        if require_aware(datetime.fromisoformat(evidence.manifest["checked_at"]), "checked_at") > pointer.changed_at:
            raise ValueError("pilot evidence was checked after the pointer was selected")
    except (OSError, ValueError, KeyError, StorageError, LivePermitError) as error:
        raise PointerUnusable(f"the live pilot evidence cannot be used: {error}") from error
    return evidence


def require_pilot_target(pointer: LivePointer, evidence: SoftLiveEvidence, file: Mapping[str, object]) -> None:
    """실전 목표에 같은 완화 후보와 동결한 예측 및 정책이 기록되었는지 본다.

    @doc: knowledge/semantic/design/Experiments.md#566-실전-계좌의-목표
    """
    from .allocation import AllocationSetting
    from .targets import ChosenPolicy, _learned_on, _rule_setting

    first, pilot = pointer.prediction, pointer.pilot
    if first is None or pilot is None or pilot.evidence_id != evidence.id:
        raise ValueError("the target verification has no matching live pilot evidence")
    candidate = evidence.manifest["candidate"]
    setting = AllocationSetting.from_document(candidate["setting"])
    learned = _learned_on(first)
    policy = ChosenPolicy(trial=candidate["trial"], setting=setting, learned_on=learned)
    wanted = {
        "account": _ACCOUNT, "pointer": pointer.to_document(),
        "attempt": first.attempt, "experiment_id": first.experiment_id, "settings_id": first.settings_id,
    }
    allocation = file.get("allocation")
    origin = {
        "source": "soft_pilot", "soft_live_evidence": evidence.id, "trial": candidate["trial"],
        "fingerprint": candidate["policy_fingerprint"], "fold": candidate["fold"],
        "roll_start": candidate["roll_start"], "rule": setting.rule, "choices": setting.choices(),
        "trial_count": candidate["prediction_trial_count"], "retrain_days": candidate["retrain_days"],
        "learned_on": learned, "rule_setting": _rule_setting(policy),
    }
    if (
        any(not _same_value(file.get(key), value) for key, value in wanted.items())
        or not isinstance(allocation, Mapping) or "deployed" in allocation or "exploration" in allocation
        or any(not _same_value(allocation.get(key), value) for key, value in origin.items())
    ):
        raise ValueError("the targets were not made with the evidence, prediction and policy of the live pilot")


def _same_value(given: Any, wanted: Any) -> bool:
    return json.dumps(given, sort_keys=True) == json.dumps(wanted, sort_keys=True)


def _require_real(folder: Path, inside: tuple[str, ...]) -> None:
    """folder와 그 안의 폴더들이 링크가 아닌 폴더인지 본다."""
    for place in (folder, *(folder.joinpath(*inside[: count + 1]) for count in range(len(inside)))):
        if not stat.S_ISDIR(os.lstat(place).st_mode):
            raise ValueError(f"{place} is not a folder (links are not followed)")


def _raise(error: OSError) -> None:
    raise error
