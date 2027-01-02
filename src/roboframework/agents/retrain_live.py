"""실전과 모의가 서로 다른 모델로 함께 도는 달(5.3의 (나)): 지금 실전에 든 모델을 장부와 가리키는 파일에서 읽고, 이긴 모델을 실전에
넣자는 제안을 남긴다. 실전의 장부, 가리키는 파일, 정책은 읽기만 한다. 넣는 것은 사람이 버튼을 누른 뒤 실전 매매 서비스가 한다.

에이전트 패키지에서 실전 장부를 읽는 곳은 이 모듈뿐이고, 다시 학습의 모듈만 이 모듈을 가져온다.

@doc: knowledge/semantic/design/EngineRetrain.md#98-실전과-함께-도는-달의-코드
"""

import datetime as dt
from collections.abc import Mapping
from dataclasses import dataclass, replace
from pathlib import Path
from typing import TYPE_CHECKING

from roboframework.agents.files import read_json, write_json
from roboframework.agents.retrain_pointer import Pointer, describe_policy, next_market_day, place_policy, policy_name
from roboframework.agents.retrain_state import RetrainPlaces

if TYPE_CHECKING:
    from roboframework.trading.live_offer import LiveOffer

# live_offer.OFFER_FILE과 같은 이름이다. 실전이 없으면 매매 패키지를 올리지 않는다.
_OFFER_FILE = "live-offer.json"
_MAX_BYTES = 64 * 1024


class LiveUnknown(Exception):
    """실전에 무엇이 들었는지 모른다. 판정도 저절로 하는 바꿈도 하지 않는다. why는 알림에 적을 까닭의 이름이다: `unset`(설정
    빠짐), `unfinished`(끝맺지 않은 바꾸기), `cut`(쓰다 끊긴 장부), `ledger`(장부가 없거나 깨짐), `pointer`(가리키는 파일이 깨졌거나
    장부의 것이 아님), `policy`(정책을 읽을 수 없음).

    @doc: knowledge/semantic/design/EngineRetrain.md#98-실전과-함께-도는-달의-코드
    """

    def __init__(self, why: str, message: str) -> None:
        super().__init__(message)
        self.why = why


@dataclass(frozen=True, kw_only=True)
class LiveModel:
    """지금 실전에 든 다시 배운 모델: 실전의 `policies/` 아래의 이름, 지문, 배운 달, 정책의 폴더.

    @doc: knowledge/semantic/design/EngineRetrain.md#98-실전과-함께-도는-달의-코드
    """

    name: str
    fingerprint: str
    month: str
    folder: Path


def is_alone(places: RetrainPlaces) -> bool:
    """실전의 자리를 하나도 주지 않았다. 앞과 똑같이 모의만 본다.

    @doc: knowledge/semantic/design/EngineRetrain.md#98-실전과-함께-도는-달의-코드
    """
    return places.live_ledger is None and places.live_pointer is None


def live_model(places: RetrainPlaces, pointer: Pointer) -> LiveModel | None:
    """모의(pointer)와 1층과 운용 설정이 같은, 지금 실전에 든 다시 배운 모델. 실전이 없거나, 현금이거나, 규칙이거나, 1층이나 운용
    설정이 다르면 None((가)대로)이다. 장부나 가리키는 파일을 읽을 수 없거나 둘이 맞지 않으면 LiveUnknown이다. 주문 허가는 보지 않는다.

    @doc: knowledge/semantic/design/EngineRetrain.md#98-실전과-함께-도는-달의-코드
    """
    if is_alone(places):
        return None
    from roboframework.experiments.live_pointer import POLICIES_FOLDER, read_live_pointer
    from roboframework.trading.live_ledger import LiveLedgerCut, LiveLedgerError, read_ledger

    if places.live_ledger is None:  # 장부만 빠뜨린 것을 "실전 없음"으로 보지 않는다.
        raise LiveUnknown("unset", "the live ledger is not set")
    try:
        ledger = read_ledger(places.live_ledger)
    except LiveLedgerCut as error:
        raise LiveUnknown("cut", str(error)) from None
    except (LiveLedgerError, OSError, ValueError) as error:
        raise LiveUnknown("ledger", type(error).__name__) from None
    if ledger.pending is not None:
        raise LiveUnknown("unfinished", "a change of the live bundle is not finished")
    current = ledger.current
    if current is None or current.bundle is None:
        return None
    if places.live_pointer is None:
        raise LiveUnknown("unset", "the live policy pointer is not set")
    try:
        found = read_live_pointer(places.live_pointer)
    except (OSError, ValueError) as error:
        raise LiveUnknown("pointer", type(error).__name__) from None
    if not current.is_pointer(found.to_document()):
        raise LiveUnknown("pointer", "the live policy pointer is not the one in the live ledger")
    first, policy = found.prediction, found.policy
    if first is None or policy is None:
        return None
    mine = pointer.prediction
    if (first.attempt, first.experiment_id, first.settings_id, policy.setting_id) != \
            (mine["attempt"], mine["experiment_id"], mine["settings_id"], pointer.setting_id):
        return None
    return LiveModel(name=policy.name, fingerprint=policy.fingerprint, month=policy.month,
                     folder=places.live_pointer / POLICIES_FOLDER / policy.name)


def as_pointer(places: RetrainPlaces, pointer: Pointer, live: LiveModel, *, at: dt.datetime, used_from: dt.date) -> Pointer:
    """실전의 모델을 모의의 이전 모델로 쓸 모양. 모의가 이미 아는 모델이면 그것이고, 아니면 정책의 폴더를 다시 학습의
    `live/policies/`에 옮겨 적는다. 읽을 수 없거나 지문이 다르면 LiveUnknown이다.

    @doc: knowledge/semantic/design/EngineRetrain.md#98-실전과-함께-도는-달의-코드
    """
    for known in (pointer, pointer.previous):
        if known is not None and known.fingerprint == live.fingerprint:
            return known.alone
    name = policy_name(live.month, live.fingerprint)
    try:
        place_policy(places, live.folder, name, live.fingerprint)
        found = describe_policy(places.live / "policies" / name)
    except (KeyError, OSError, TypeError, ValueError) as error:
        raise LiveUnknown("policy", f"the live policy cannot be read: {type(error).__name__}") from None
    return Pointer(policy=name, **{key: found[key] for key in ("fingerprint", "test_id", "setting_id", "training_end")},
                   month=live.month, prediction=pointer.prediction, stage="settled", changed_at=at.isoformat(),
                   changed_by="rule_back", used_from=used_from.isoformat(), registered_from=pointer.registered_from,
                   base=pointer.base)


def earlier_model(places: RetrainPlaces, pointer: Pointer, live: LiveModel | None, *, at: dt.datetime,
                  used_from: dt.date) -> Pointer | None:
    """돌려 보는 모델의 상대이자 졌을 때 돌아갈 모델: 실전이 함께 돌면 지금 실전의 모델, 아니면 `previous`.

    @doc: knowledge/semantic/design/EngineRetrain.md#98-실전과-함께-도는-달의-코드
    """
    return pointer.previous if live is None else as_pointer(places, pointer, live, at=at, used_from=used_from)


def current_offer(places: RetrainPlaces) -> "LiveOffer | None":
    """마지막 제안. 없으면 None, 깨졌으면 AgentFileError나 ValueError.

    @doc: knowledge/semantic/design/EngineRetrain.md#98-실전과-함께-도는-달의-코드
    """
    found = read_json(places.root / _OFFER_FILE, _MAX_BYTES)
    if found is None:
        return None
    from roboframework.trading.live_offer import LiveOffer

    if not isinstance(found, dict):
        raise ValueError("the offer is not an object")
    return LiveOffer.from_document(found)


def offer_to_live(places: RetrainPlaces, pointer: Pointer, live: LiveModel, *, month: str, day: dt.date, at: dt.datetime,
                  holidays: Mapping[int, frozenset[dt.date]]) -> None:
    """month의 판정에서 이긴 모델(pointer)을 실전에 넣자고 남긴다. 기한은 판정한 날(day) 뒤의 다섯째 거래일까지다.

    @doc: knowledge/semantic/design/EngineRetrain.md#98-실전과-함께-도는-달의-코드
    """
    from roboframework.trading.live_offer import OFFER_DAYS, LiveOffer

    until = day
    for _ in range(OFFER_DAYS):
        until = next_market_day(until, holidays)
    _write(places, LiveOffer(month=month, policy=pointer.policy, fingerprint=pointer.fingerprint,
                             live_fingerprint=live.fingerprint, offered_at=at.isoformat(), until=until.isoformat()))


def end_offer(places: RetrainPlaces, offer: "LiveOffer", stage: str) -> None:
    """제안을 닫는다(`entered`, `expired`, `closed`).

    @doc: knowledge/semantic/design/EngineRetrain.md#98-실전과-함께-도는-달의-코드
    """
    _write(places, replace(offer, stage=stage))


def _write(places: RetrainPlaces, offer: "LiveOffer") -> None:
    write_json(places.root / _OFFER_FILE, offer.to_document())
