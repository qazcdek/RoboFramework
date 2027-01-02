"""다시 배운 모델을 실전에 넣자는 제안 파일. 다시 학습이 쓰고 실전 매매 서비스가 읽기만 한다. 넣는 것은 사람이 버튼을 누른 때뿐이다.

@doc: knowledge/semantic/design/EngineRetrain.md#98-실전과-함께-도는-달의-코드
"""

import re
from collections.abc import Mapping
from dataclasses import asdict, dataclass, fields
from datetime import date, datetime
from pathlib import Path
from typing import Any

from roboframework.trading.live_guard import LivePermitError
from roboframework.trading.live_permit import read_own_file

# 다시 학습의 폴더에 둔다.
# @doc: knowledge/semantic/design/EngineRetrain.md#98-실전과-함께-도는-달의-코드
OFFER_FILE = "live-offer.json"
# 판정한 날 뒤로 이만큼의 거래일까지 넣을 수 있다(잠정, EngineRetrain.md 10.2).
# @doc: knowledge/semantic/design/EngineRetrain.md#98-실전과-함께-도는-달의-코드
OFFER_DAYS = 5
# 열림, 실전에 들어감, 기한이 지남, 실전의 모델이 달라졌거나 실전이 물러나 닫힘.
# @doc: knowledge/semantic/design/EngineRetrain.md#98-실전과-함께-도는-달의-코드
OFFER_STAGES = ("open", "entered", "expired", "closed")
_FORMAT = {"format": "roboframework.live-offer", "format_version": 1}
_NAME = re.compile(r"(base|[0-9]{4}-[0-9]{2})-[0-9a-f]{12}")
_MONTH = re.compile(r"[0-9]{4}-(0[1-9]|1[0-2])")
_HEX = re.compile(r"[0-9a-f]{64}")


@dataclass(frozen=True, kw_only=True)
class LiveOffer:
    """이긴 모델 하나의 제안. month는 판정한 달, policy는 다시 학습의 `live/policies/` 아래의 이름, live_fingerprint는 판정한 때
    실전에 든 모델의 지문, until은 넣을 수 있는 마지막 날이다. 수익률은 없다.

    @doc: knowledge/semantic/design/EngineRetrain.md#98-실전과-함께-도는-달의-코드
    """

    month: str
    policy: str
    fingerprint: str
    live_fingerprint: str
    offered_at: str
    until: str
    stage: str = "open"

    def __post_init__(self) -> None:
        if not all(isinstance(value, str) for value in asdict(self).values()):
            raise ValueError("wrong text")
        if not _MONTH.fullmatch(self.month) or not _NAME.fullmatch(self.policy) or self.stage not in OFFER_STAGES:
            raise ValueError("wrong month, policy or stage")
        if not _HEX.fullmatch(self.fingerprint) or not _HEX.fullmatch(self.live_fingerprint):
            raise ValueError("wrong fingerprint")
        if self.fingerprint == self.live_fingerprint:
            raise ValueError("the offered model is already in the live account")
        date.fromisoformat(self.until)
        if datetime.fromisoformat(self.offered_at).tzinfo is None:
            raise ValueError("offered_at needs a time zone")

    @property
    def is_open(self) -> bool:
        """아직 닫히지 않았는가. 기한은 until로 따로 본다."""
        return self.stage == "open"

    def to_document(self) -> dict[str, Any]:
        """파일의 내용."""
        return {**_FORMAT, **asdict(self)}

    @classmethod
    def from_document(cls, document: Mapping[str, Any]) -> "LiveOffer":
        """to_document의 내용에서. 칸이나 값이 틀리면 ValueError."""
        if set(document) != {*_FORMAT, *(item.name for item in fields(cls))} or \
                any(document[name] != value for name, value in _FORMAT.items()):
            raise ValueError("unknown format")
        return cls(**{name: value for name, value in document.items() if name not in _FORMAT})


def read_offer(folder: Path) -> LiveOffer | None:
    """다시 학습의 폴더에 있는 제안. 없으면 None, 읽을 수 없거나 남이 쓸 수 있는 폴더면 ValueError다. 링크는 따라가지 않는다.

    @doc: knowledge/semantic/design/EngineRetrain.md#98-실전과-함께-도는-달의-코드
    """
    try:
        found = read_own_file(folder, OFFER_FILE)
    except LivePermitError as error:
        raise ValueError(str(error)) from None
    return None if found is None else LiveOffer.from_document(found)
