"""실전 계좌가 무엇으로 운용하는지 가리키는 파일(live-account/current.json): 모양, 읽기, 정책의 폴더에 링크가 없는지 보기.

@doc: knowledge/semantic/design/Experiments.md#566-실전-계좌의-목표
"""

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
from typing import Any

from roboframework.market import require_aware

from .policy_pointer import (
    POINTER_FILE,
    POLICIES_FOLDER,
    DeployedPolicy,
    PointerUnusable,
    WrongAccount,
    read_checked_policy,
)
from .journal import ExperimentJournal

# 바꾸기 앞의 파일을 남기는 폴더.
# @doc: knowledge/semantic/design/Experiments.md#566-실전-계좌의-목표
PREVIOUS_FOLDER = "previous"
# 배우지 않고 쓸 수 있는 3층의 규칙 하나.
# @doc: knowledge/semantic/design/Experiments.md#566-실전-계좌의-목표
LIVE_RULE = "equal_weight"
_FORMAT = "roboframework.policy-pointer"
_FORMAT_VERSION = 2
_ACCOUNT = "live"
_SIZE_LIMIT = 64 * 1024
_HASH = re.compile(r"[0-9a-f]{64}")
_KEYS = {"format", "format_version", "account", "kind", "planned", "changed_at", "prediction", "policy", "rule"}


class PointerKind(enum.StrEnum):
    """가리키는 것: 다시 배운 정책, 배우지 않는 규칙, 현금.

    @doc: knowledge/semantic/design/Experiments.md#566-실전-계좌의-목표
    """

    POLICY = "policy"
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
class LivePointer:
    """실전의 가리키는 파일의 내용. 1층이 없으면 현금이고, 있으면 정책과 규칙 가운데 꼭 하나다.

    planned는 이 파일을 넣은 장부의 줄의 해시다. 장부에 적기 앞에는 비워 둘 수 있지만 파일로 쓰지는 못한다.

    @doc: knowledge/semantic/design/Experiments.md#566-실전-계좌의-목표
    """

    changed_at: datetime
    planned: str | None = None
    prediction: LivePrediction | None = None
    policy: LivePolicy | None = None
    rule: LiveRule | None = None

    def __post_init__(self) -> None:
        require_aware(self.changed_at, "changed_at")
        if self.planned is not None:
            _hash(self.planned, "planned")
        for name, kind in (("prediction", LivePrediction), ("policy", LivePolicy), ("rule", LiveRule)):
            value = getattr(self, name)
            if value is not None and not isinstance(value, kind):
                raise TypeError(f"{name} must be {kind.__name__}, got {type(value).__name__}")
        layers = (self.policy is not None) + (self.rule is not None)
        if layers != (0 if self.prediction is None else 1):
            raise ValueError("give a first layer with one policy or one rule, or none of them for cash")

    @property
    def kind(self) -> PointerKind:
        """무엇을 가리키는지."""
        if self.prediction is None:
            return PointerKind.CASH
        return PointerKind.RULE if self.policy is None else PointerKind.POLICY

    def to_document(self) -> dict[str, Any]:
        """파일에 적는 JSON 값."""
        first, policy, rule = self.prediction, self.policy, self.rule
        return {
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

    @classmethod
    def from_document(cls, document: object) -> "LivePointer":
        """to_document의 값을 읽는다. 다른 계좌의 것이면 WrongAccount, 한 칸이라도 다르면 ValueError."""
        if not isinstance(document, dict):
            raise ValueError("it is not an object")
        if isinstance(document.get("account"), str) and document["account"] != _ACCOUNT:
            raise WrongAccount(f"it is for the account {document['account']!r}, not {_ACCOUNT!r}")
        if document.get("format") != _FORMAT or document.get("format_version") != _FORMAT_VERSION:
            raise ValueError("unknown format")
        if set(document) != _KEYS:
            raise ValueError(f"the keys must be {sorted(_KEYS)}, got {sorted(document)}")
        first = _part(document["prediction"], "prediction", LivePrediction, "roll_start")
        found = cls(
            changed_at=datetime.fromisoformat(document["changed_at"]),
            planned=_hash(document["planned"], "planned"),
            prediction=first,
            policy=_part(document["policy"], "policy", LivePolicy, "training_end"),
            rule=_part(document["rule"], "rule", LiveRule),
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


def _require_real(folder: Path, inside: tuple[str, ...]) -> None:
    """folder와 그 안의 폴더들이 링크가 아닌 폴더인지 본다."""
    for place in (folder, *(folder.joinpath(*inside[: count + 1]) for count in range(len(inside)))):
        if not stat.S_ISDIR(os.lstat(place).st_mode):
            raise ValueError(f"{place} is not a folder (links are not followed)")


def _raise(error: OSError) -> None:
    raise error
