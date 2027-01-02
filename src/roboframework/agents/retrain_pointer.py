"""운용하는 정책을 가리키는 파일(`live/current.json`)을 쓰는 곳과 정책의 폴더, 등록 대기. 바꿔 넣는 것은 파일 하나의 이름
바꾸기라 반만 바뀌지 않고, 바꾼 까닭을 그 파일에 함께 적어 두 번 바꾸지 않는다.

@doc: knowledge/semantic/design/EngineRetrain.md#95-바꾸기와-되돌리기의-코드
"""

import datetime as dt
import os
import re
import shutil
import tempfile
from collections.abc import Collection, Mapping
from dataclasses import asdict, dataclass, fields, replace
from pathlib import Path, PurePosixPath
from typing import Any

from roboframework.agents.compute import is_market_day
from roboframework.agents.errors import AgentFileError
from roboframework.agents.files import read_json, remove_temporaries, write_json
from roboframework.agents.retrain_state import RetrainPlaces

# 가리키는 파일을 바꾼 까닭: 등록, 후보를 더함, 더해진 모델이 굳음, 판정에 져 돌아감, 사람이 되돌림, 사람이 막음.
# @doc: knowledge/semantic/design/EngineRetrain.md#95-바꾸기와-되돌리기의-코드
CHANGES = ("register", "add", "settle", "rule_back", "rollback", "block")
# 되돌리기의 상대로 `previous`에 두는 것은 한 걸음뿐이다.
_FORMAT = "roboframework.policy-pointer"
_VERSION = 1
_MAX_BYTES = 1024 * 1024
_NAME = re.compile(r"(base|[0-9]{4}-[0-9]{2})-[0-9a-f]{12}")
_MONTH = re.compile(r"[0-9]{4}-(0[1-9]|1[0-2])")
# tempfile.mkdtemp가 붙이는 여덟 글자까지 맞는 것만 우리 것이다.
_LEFTOVER = re.compile(r"\.(part|try)-[a-z0-9_]{8}")
_HEX = re.compile(r"[0-9a-f]{64}")
_PREDICTION = {"attempt", "experiment_id", "settings_id", "roll_start"}


@dataclass(frozen=True, kw_only=True)
class Pointer:
    """가리키는 파일 하나. policy는 `policies/` 아래의 이름, month는 배운 달, stage는 `added`(한 달 돌려 보는 중)나 `settled`,
    used_from은 처음 쓰인 날, registered_from은 이 정책의 설정을 사람이 등록해 처음 쓴 날, base는 사람이 마지막으로 등록한
    정책의 이름이다. judged_month와 request는 이 파일로 바꾸게 한 판정의 달과 요청의 이름이라, 같은 것을 다시 하지 않게 한다.

    @doc: knowledge/semantic/design/EngineRetrain.md#95-바꾸기와-되돌리기의-코드
    """

    policy: str
    fingerprint: str
    test_id: str
    setting_id: str
    training_end: str
    month: str
    prediction: Mapping[str, Any]
    stage: str
    changed_at: str
    changed_by: str
    used_from: str
    registered_from: str
    base: str
    judged_month: str | None = None
    request: str | None = None
    previous: "Pointer | None" = None

    def __post_init__(self) -> None:
        texts = (self.policy, self.fingerprint, self.test_id, self.setting_id, self.month, self.base)
        if not all(isinstance(item, str) for item in texts) or not _NAME.fullmatch(self.policy) or \
                not _NAME.fullmatch(self.base) or not _HEX.fullmatch(self.fingerprint) or not _MONTH.fullmatch(self.month):
            raise ValueError("wrong text")
        if self.stage not in ("added", "settled") or self.changed_by not in CHANGES:
            raise ValueError("unknown stage or change")
        if (not isinstance(self.prediction, Mapping) or set(self.prediction) - {"holdout_warm_start"} != _PREDICTION
                or not isinstance(self.prediction.get("holdout_warm_start", False), bool)):
            raise ValueError("wrong first layer")
        for day in (self.training_end, self.used_from, self.registered_from, self.prediction["roll_start"]):
            dt.date.fromisoformat(day)
        if dt.datetime.fromisoformat(self.changed_at).tzinfo is None:
            raise ValueError("changed_at needs a time zone")
        if self.judged_month is not None and not _MONTH.fullmatch(self.judged_month):
            raise ValueError("wrong judged month")
        if self.request is not None and not isinstance(self.request, str):
            raise ValueError("wrong request")
        if self.previous is not None and (not isinstance(self.previous, Pointer) or self.previous.previous is not None):
            raise ValueError("only one earlier policy is kept")
        if self.stage == "added" and self.previous is None:
            raise ValueError("a policy on trial needs the one before it")

    def to_document(self) -> dict[str, Any]:
        """파일의 내용. 운용하는 계좌는 모의 계좌뿐이다."""
        return {"format": _FORMAT, "format_version": _VERSION, "account": "paper", **asdict(self)}

    @classmethod
    def from_document(cls, document: Any) -> "Pointer":
        """to_document의 내용에서. 칸이 다르거나 값이 틀리면 ValueError."""
        try:
            content = dict(document)
            if (content.pop("format"), content.pop("format_version"), content.pop("account")) != (_FORMAT, _VERSION, "paper"):
                raise ValueError("unknown format or account")
            names = {item.name for item in fields(cls)}
            earlier = content.pop("previous")
            if set(content) != names - {"previous"}:
                raise ValueError("wrong fields")
            if earlier is not None:
                if set(earlier) != names or earlier["previous"] is not None:
                    raise ValueError("wrong earlier policy")
                earlier = cls(**earlier)
            return cls(**content, previous=earlier)
        except (AttributeError, KeyError, TypeError) as error:
            raise ValueError(f"not a policy pointer: {type(error).__name__}") from None

    @property
    def alone(self) -> "Pointer":
        """`previous`에 둘 모양."""
        return replace(self, previous=None, stage="settled")


def read_pointer(places: RetrainPlaces) -> Pointer | None:
    """지금 가리키는 파일. 없으면 None, 깨졌으면 ValueError나 AgentFileError. 정책의 폴더와 맞는지는 보지 않는다.

    @doc: knowledge/semantic/design/EngineRetrain.md#95-바꾸기와-되돌리기의-코드
    """
    found = read_json(places.live / "current.json", _MAX_BYTES)
    return None if found is None else Pointer.from_document(found)


def read_pending(places: RetrainPlaces) -> Pointer | None:
    """바뀌어 들어갈 때를 기다리는 등록(`pending.json`). 없으면 None, 깨졌으면 ValueError나 AgentFileError.

    @doc: knowledge/semantic/design/EngineRetrain.md#95-바꾸기와-되돌리기의-코드
    """
    found = read_json(places.root / "pending.json", _MAX_BYTES)
    return None if found is None else Pointer.from_document(found)


def write_pending(places: RetrainPlaces, pointer: Pointer) -> None:
    """다음 살핌에 바뀌어 들어갈 등록을 적는다.

    @doc: knowledge/semantic/design/EngineRetrain.md#95-바꾸기와-되돌리기의-코드
    """
    write_json(places.root / "pending.json", pointer.to_document())


def policy_name(kind: str, fingerprint: str) -> str:
    """정책의 폴더 이름: 배운 달이나 `base`(사람이 등록)와 지문의 앞 12자.

    @doc: knowledge/semantic/design/EngineRetrain.md#95-바꾸기와-되돌리기의-코드
    """
    return f"{kind}-{fingerprint[:12]}"


def set_aside_pending(places: RetrainPlaces) -> None:
    """읽을 수 없는 `pending.json`을 `pending.broken.json`으로 치운다. 사람이 보게 남기고 다시 등록되지는 않는다.

    @doc: knowledge/semantic/design/EngineRetrain.md#95-바꾸기와-되돌리기의-코드
    """
    os.replace(places.root / "pending.json", places.root / "pending.broken.json")


def drop_leftovers(places: RetrainPlaces) -> None:
    """쓰다가 끊긴 우리의 임시 폴더(`.part-…`, `.try-…`)와 임시 파일을 지운다. 다른 이름, 링크, `requests/`는 건드리지 않는다.
    `run.lock`을 쥔 채로만 부른다.

    @doc: knowledge/semantic/design/EngineRetrain.md#95-바꾸기와-되돌리기의-코드
    """
    for item in places.root.iterdir():
        if _LEFTOVER.fullmatch(item.name) and item.is_dir() and not item.is_symlink():
            shutil.rmtree(item, ignore_errors=True)
    for folder in (places.root, places.live, places.root / "reports"):
        remove_temporaries(folder)


def place_policy(places: RetrainPlaces, source: Path, name: str, fingerprint: str) -> None:
    """source의 `deploy.json`과 그것이 적은 자리의 정책 파일만 `live/policies/<name>/`에 같은 자리로 옮겨 적는다. 다 쓴 뒤에
    이름을 바꾸므로 반만 있는 폴더는 보이지 않는다. 이미 있으면 지문만 본다. 지문이 다르면 ValueError.

    @doc: knowledge/semantic/design/EngineRetrain.md#95-바꾸기와-되돌리기의-코드
    """
    from roboframework.experiments.policy_pointer import read_deployed_policy

    target = places.live / "policies" / name
    if not target.exists():
        content = (source / "deploy.json").read_bytes()
        policy = read_deployed_policy(source)
        inside = PurePosixPath(policy.document["policy"])
        target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        part = Path(tempfile.mkdtemp(prefix=".part-", dir=places.root))
        try:
            for path, data in (("deploy.json", content), *((str(inside / key), data) for key, data in policy.files.items())):
                file = part / path
                file.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                with file.open("xb") as stream:
                    stream.write(data)
                    stream.flush()
                    os.fsync(stream.fileno())
            if _fingerprint(part) != fingerprint:
                raise ValueError(f"the policy in {source.name} changed")
            os.rename(part, target)
        finally:
            shutil.rmtree(part, ignore_errors=True)
    if _fingerprint(target) != fingerprint:
        raise ValueError(f"the policy {name} has another fingerprint")


def _fingerprint(folder: Path) -> str:
    from roboframework.experiments.live_allocation import policy_fingerprint
    from roboframework.experiments.policy_pointer import read_deployed_policy

    return policy_fingerprint(read_deployed_policy(folder).files)


def describe_policy(folder: Path) -> dict[str, Any]:
    """배운 정책의 폴더에서 가리키는 파일에 적을 칸(지문, 시험과 설정의 ID, 배운 끝, 1층)과 배운 달. 읽지 못하면 ValueError.

    @doc: knowledge/semantic/design/EngineRetrain.md#95-바꾸기와-되돌리기의-코드
    """
    from roboframework.experiments.live_allocation import policy_fingerprint
    from roboframework.experiments.policy_pointer import read_deployed_policy

    found = read_deployed_policy(folder)
    try:
        source = found.document["source"]
        made = dt.datetime.fromisoformat(found.document["finished_at"]).astimezone(dt.timezone(dt.timedelta(hours=9)))
        return {
            "fingerprint": policy_fingerprint(found.files), "test_id": found.test_id, "setting_id": found.setting.id,
            "training_end": found.learned_to.isoformat(), "month": f"{made:%Y-%m}",
            "prediction": {**{name: source["prediction"][name] for name in ("attempt", "experiment_id")},
                           "settings_id": source["settings_id"]},
        }
    except (KeyError, TypeError) as error:
        raise ValueError(f"the learned policy lacks {error}") from None


def write_pointer(places: RetrainPlaces, pointer: Pointer) -> None:
    """가리키는 파일을 바꿔 넣는다. 먼저 옆 자리에 써서 아침의 목표와 같은 함수로 읽어 보고, 어긋나면 ValueError로 두고 쓰던
    것을 건드리지 않는다. 그 뒤 더는 쓰지 않는 정책의 폴더를 지운다.

    @doc: knowledge/semantic/design/EngineRetrain.md#95-바꾸기와-되돌리기의-코드
    """
    check_pointer(places, pointer)
    write_json(places.live / "current.json", pointer.to_document())
    drop_old_policies(places, pointer)


def check_pointer(places: RetrainPlaces, pointer: Pointer) -> None:
    """그 가리키는 파일이면 아침의 목표가 처음 쓰는 날에 읽을 수 있는지 본다. 아니면 ValueError.

    @doc: knowledge/semantic/design/EngineRetrain.md#95-바꾸기와-되돌리기의-코드
    """
    from roboframework.experiments.journal import ExperimentJournal
    from roboframework.experiments.policy_pointer import read_policy_pointer

    with tempfile.TemporaryDirectory(prefix=".try-", dir=places.root) as folder:
        (Path(folder) / "policies").symlink_to(places.live.resolve() / "policies")
        write_json(Path(folder) / "current.json", pointer.to_document())
        read_policy_pointer(folder, ExperimentJournal(places.allocation_dir), dt.date.fromisoformat(pointer.used_from))


def drop_old_policies(places: RetrainPlaces, pointer: Pointer) -> None:
    """지금 것, 바로 앞 것, 사람이 마지막으로 등록한 것, 등록을 기다리는 것, 실전에 넣자고 열어 둔 것 밖의 정책 폴더를 지운다.
    기다리는 등록이나 제안을 읽을 수 없으면 아무것도 지우지 않는다.

    @doc: knowledge/semantic/design/EngineRetrain.md#95-바꾸기와-되돌리기의-코드
    """
    from roboframework.agents.retrain_live import current_offer

    try:
        waiting, offer = read_pending(places), current_offer(places)
    except (AgentFileError, ValueError):
        return
    kept: Collection[str] = {item for one in (pointer, pointer.previous, waiting) if one is not None
                             for item in (one.policy, one.base)} | ({offer.policy} if offer is not None and offer.is_open else set())
    for folder in (places.live / "policies").iterdir():
        if _NAME.fullmatch(folder.name) and folder.name not in kept and folder.is_dir() and not folder.is_symlink():
            shutil.rmtree(folder, ignore_errors=True)


def next_market_day(day: dt.date, holidays: Mapping[int, frozenset[dt.date]]) -> dt.date:
    """day 다음의 첫 거래일. 그해를 모르는 평일은 거래일로 센다.

    @doc: knowledge/semantic/design/EngineRetrain.md#95-바꾸기와-되돌리기의-코드
    """
    day += dt.timedelta(days=1)
    while is_market_day(day, holidays) is False:
        day += dt.timedelta(days=1)
    return day


def swapped_back(pointer: Pointer, *, by: str, at: dt.datetime, used_from: dt.date, judged_month: str | None = None,
                 request: str | None = None) -> Pointer:
    """앞 모델로 돌아간 가리키는 파일. 돌아온 모델은 굳은 것이고, 지금 모델이 `previous`가 된다. 1층과 굴리기의 첫날도 함께
    돌아간다. 앞 모델이 없으면 ValueError.

    @doc: knowledge/semantic/design/EngineRetrain.md#95-바꾸기와-되돌리기의-코드
    """
    if pointer.previous is None:
        raise ValueError("there is no earlier policy")
    return replace(pointer.previous, previous=pointer.alone, stage="settled", changed_at=at.isoformat(), changed_by=by,
                   used_from=used_from.isoformat(), judged_month=judged_month or pointer.judged_month, request=request)
