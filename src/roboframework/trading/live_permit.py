"""실전 허가 파일과 계좌의 짝(`account.json`)을 읽고 쓴다. 하나라도 어긋나면 허가가 없는 것이다.

글에는 어긋난 칸의 이름만 담고 값은 담지 않는다. 계좌번호는 어디에도 적지 않고 확인값만 적는다.

@doc: knowledge/semantic/design/EngineLive.md#34-허가와-실전-연결의-코드
"""

import hashlib
import hmac
import json
import os
import re
import stat
import tempfile
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from roboframework.broker import AccountMode
from roboframework.broker.kis_account import split_account
from roboframework.market import require_aware
from roboframework.trading.live_guard import LivePermit, LivePermitError, PermitLevel
from roboframework.trading.live_release import LIVE_RELEASE

# @doc: knowledge/semantic/design/EngineLive.md#32-허가-파일
PERMIT_DIR_ENV = "ROBOFRAMEWORK_LIVE_PERMIT_DIR"
# @doc: knowledge/semantic/design/EngineLive.md#32-허가-파일
PERMIT_FILE_NAME = "live-permit.json"
# 주문의 스위치를 켠 연습(나)의 번호. 진짜 이미지의 번호는 여기까지 오르지 않는다.
# @doc: knowledge/semantic/design/EngineLive.md#823-연습의-스위치가-진짜-키와-만나지-못하게
PRACTICE_RELEASE = 900_001
# 양 끝 날을 넣어 센 가장 긴 기간.
# @doc: knowledge/semantic/design/EngineLive.md#34-허가와-실전-연결의-코드
MAX_DAYS = {PermitLevel.READ: 45, PermitLevel.ASK: 45, PermitLevel.RUN: 92, PermitLevel.SELL: 30}
# 단계마다 사람이 확인했다고 적는 것의 이름과 물음(EngineLive.md 3.2의 표, 5.1, 10절의 "켜기 앞에").
# @doc: knowledge/semantic/design/EngineLive.md#34-허가와-실전-연결의-코드
CONFIRMATIONS: Mapping[PermitLevel, Mapping[str, str]] = {
    PermitLevel.READ: {
        "rehearsal": "가짜 증권사로 한 연습에서 고장마다 정한 대로 멈췄고, 모의 계좌에서 긴급 정지와 허가 없애기를 해 보았다",
        "decisions": "켜기 앞에 정할 것(계좌, 금액, 손실 한도, 승인 기간 등)을 모두 정했다",
        "terms_of_use": "자동 주문을 증권사 약관이 허락하는지 확인했다",
        "algorithm_registration": "거래소에 알고리즘 거래로 등록해야 하는지 확인했다",
        "key_revocation": "앱키를 없애면 얼마나 빨리 듣는지 확인했다",
        "capital_gains_tax": "양도소득세의 대상인지 확인했다",
        "etf_tax": "ETF의 매매차익과 분배금, 배당의 세금을 확인했다",
        "dedicated_account": "이 계좌는 엔진만 쓰는 전용 계좌다",
    },
    PermitLevel.ASK: {
        "trial_lists": "시험 회차 세 날의 주문 목록을 보았다",
        "amount_and_limits": "넣은 금액과 한도 파일을 다시 보았다",
    },
    PermitLevel.RUN: {"fills_compared": "승인해서 매매한 날의 체결과 비용을 증권사 앱과 견주었다"},
    PermitLevel.SELL: {"sell_everything": "이 계좌의 주식을 모두 팔겠다"},
}
_PERMIT_FORMAT = {"format": "roboframework.live-permit", "format_version": 1}
_ACCOUNT_FORMAT = {"format": "roboframework.live-account", "format_version": 1}
_ACCOUNT_FIELDS = {*_ACCOUNT_FORMAT, "account", "account_check"}
_PERMIT_FIELDS = {
    *_PERMIT_FORMAT, "account", "account_check", "level", "max_account_value", "from", "until", "release", "image",
    "confirmed", "created_at", "reason",
}  # fmt: skip
_CHECK = re.compile(r"[0-9a-f]{64}")
_AMOUNT = re.compile(r"[0-9]{1,15}(\.[0-9]{1,4})?")
_IMAGE = re.compile(r"sha256:[0-9a-f]{64}")
_MAX_BYTES = 64 * 1024
_CHECK_LABEL = b"roboframework-live-account:"
_SEOUL = ZoneInfo("Asia/Seoul")


@dataclass(frozen=True, slots=True, kw_only=True)
class PermitFile:
    """온전히 읽은 허가 파일. 오늘이 기간 안인지와 계좌의 짝은 보지 않은 것이다.

    @doc: knowledge/semantic/design/EngineLive.md#34-허가와-실전-연결의-코드
    """

    permit: LivePermit
    account_check: str
    release: int


def account_check(account_number: str, key: bytes) -> str:
    """계좌번호를 열쇠 파일의 열쇠로 셈한 확인값. 번호의 꼴이 틀리면 번호를 담지 않은 ValueError다.

    @doc: knowledge/semantic/design/EngineLive.md#34-허가와-실전-연결의-코드
    """
    number, product = split_account(account_number.strip(), "the live account number")
    return hmac.new(key, _CHECK_LABEL + f"{number}-{product}".encode(), hashlib.sha256).hexdigest()


# ---- 허가 --------------------------------------------------------------------------------


def permit_folder(environ: Mapping[str, str]) -> Path:
    """허가 폴더. 정하지 않았거나 절대 경로가 아니면 LivePermitError다.

    @doc: knowledge/semantic/design/EngineLive.md#34-허가와-실전-연결의-코드
    """
    value = environ.get(PERMIT_DIR_ENV, "").strip()
    if not value:
        raise LivePermitError(f"{PERMIT_DIR_ENV} is not set")
    folder = Path(value).expanduser()
    if not folder.is_absolute():
        raise LivePermitError(f"{PERMIT_DIR_ENV} must be an absolute path")
    return folder


def read_permit(folder: Path, *, now: datetime, release: int = LIVE_RELEASE) -> PermitFile:
    """허가 파일을 읽어 칸마다 본다. 없거나 하나라도 어긋나면 LivePermitError다.

    @doc: knowledge/semantic/design/EngineLive.md#34-허가와-실전-연결의-코드
    """
    document = read_own_file(folder, PERMIT_FILE_NAME)
    if document is None:
        raise LivePermitError(f"허가 파일({PERMIT_FILE_NAME})이 없다")
    return _permit(document, now, release)


def previous_release(folder: Path) -> int | None:
    """지금 있는 허가 파일에 적힌 번호. 사람에게 보이는 데만 쓰고, 읽을 수 없으면 None이다.

    @doc: knowledge/semantic/design/EngineLive.md#34-허가와-실전-연결의-코드
    """
    try:
        found = (read_own_file(folder, PERMIT_FILE_NAME) or {}).get("release")
    except LivePermitError:
        return None
    return found if type(found) is int else None


def write_permit(
    folder: Path,
    *,
    level: PermitLevel,
    check: str,
    max_account_value: Decimal,
    until: date,
    release: int,
    image: str,
    confirmed: Sequence[Mapping[str, str]],
    reason: str,
    at: datetime,
) -> PermitFile:
    """오늘부터 쓰는 허가를 쓴다. 읽을 때와 같은 규칙으로 먼저 보고, 어긋나면 아무것도 쓰지 않는다.

    @doc: knowledge/semantic/design/EngineLive.md#34-허가와-실전-연결의-코드
    """
    document = {
        **_PERMIT_FORMAT,
        "account": AccountMode.LIVE.value,
        "account_check": check,
        "level": level.value,
        "max_account_value": str(max_account_value),
        "from": require_aware(at, "at").astimezone(_SEOUL).date().isoformat(),
        "until": until.isoformat(),
        "release": release,
        "image": image,
        "confirmed": [dict(item) for item in confirmed],
        "created_at": at.isoformat(),
        "reason": reason,
    }
    _permit(document, at, release)
    write_own_file(folder, PERMIT_FILE_NAME, document, is_replacing=True)
    return read_permit(folder, now=at, release=release)


def remove_permit(folder: Path) -> bool:
    """허가 파일을 지우고 참을, 없었으면 거짓을 돌려준다. 내용은 보지 않고, 링크면 링크만 지운다.

    @doc: knowledge/semantic/design/EngineLive.md#34-허가와-실전-연결의-코드
    """
    try:
        os.unlink(folder / PERMIT_FILE_NAME)
        sync_folder(folder)
    except FileNotFoundError:
        return False
    except OSError as error:
        raise LivePermitError(f"{PERMIT_FILE_NAME} cannot be removed: {type(error).__name__}") from None
    return True


def _permit(document: Mapping[str, Any], now: datetime, release: int) -> PermitFile:
    _require_shape(document, _PERMIT_FIELDS, _PERMIT_FORMAT, PERMIT_FILE_NAME)
    name = "level"
    try:
        level = PermitLevel(_text(document["level"]))
        name = "max_account_value"
        if not _AMOUNT.fullmatch(_text(document[name])) or (value := Decimal(document[name])) <= 0:
            raise ValueError
        name = "release"
        if type(document[name]) is not int or document[name] != release:
            raise LivePermitError(f"허가({PERMIT_FILE_NAME})를 만든 뒤 프로그램(이미지)의 주문 코드가 바뀌었다. 새 이미지로 다시 허가한다")
        name = "image"
        if not _IMAGE.fullmatch(_text(document[name])):
            raise ValueError
        name = "created_at"
        created = require_aware(datetime.fromisoformat(_text(document[name])), name)
        if created > now:
            raise ValueError
        name = "from"
        first = _day(document[name])
        if first < created.astimezone(_SEOUL).date():
            raise ValueError
        name = "until"
        until = _day(document[name])
        if not 1 <= (until - first).days + 1 <= MAX_DAYS[level]:
            raise ValueError
        name = "reason"
        _line(document[name])
        name = "confirmed"
        _check_confirmed(document[name], level, created)
    except (ValueError, TypeError, KeyError, OverflowError):
        raise LivePermitError(f"{PERMIT_FILE_NAME} has a wrong {name}") from None
    permit = LivePermit(level=level, max_account_value=value, first=first, until=until)
    return PermitFile(permit=permit, account_check=document["account_check"], release=release)


def _check_confirmed(value: object, level: PermitLevel, created: datetime) -> None:
    if not isinstance(value, list) or [set(item) for item in value] != [{"name", "at", "note"}] * len(value):
        raise ValueError
    if [item["name"] for item in value] != list(CONFIRMATIONS[level]):
        raise ValueError
    for item in value:
        _line(item["note"])
        if require_aware(datetime.fromisoformat(_text(item["at"])), "at") > created:
            raise ValueError


# ---- 계좌의 짝 ---------------------------------------------------------------------------


def read_account(path: Path) -> str | None:
    """`account.json`의 확인값. 파일이 없으면 None이고, 어긋나면 LivePermitError다.

    @doc: knowledge/semantic/design/EngineLive.md#34-허가와-실전-연결의-코드
    """
    document = read_own_file(path.parent, path.name)
    if document is None:
        return None
    _require_shape(document, _ACCOUNT_FIELDS, _ACCOUNT_FORMAT, path.name)
    return document["account_check"]


def record_account(path: Path, check: str) -> None:
    """`account.json`을 새로 만든다. 같은 확인값이 이미 있으면 그대로 두고, 다르면 LivePermitError다.

    @doc: knowledge/semantic/design/EngineLive.md#34-허가와-실전-연결의-코드
    """
    document = {**_ACCOUNT_FORMAT, "account": AccountMode.LIVE.value, "account_check": check}
    _require_shape(document, _ACCOUNT_FIELDS, _ACCOUNT_FORMAT, path.name)
    if read_account(path) is None:
        write_own_file(path.parent, path.name, document, is_replacing=False)
    if read_account(path) != check:
        raise LivePermitError(f"{path.name} is of another account")


# ---- 파일 --------------------------------------------------------------------------------


def _require_shape(document: Mapping[str, Any], fields: set[str], kind: Mapping[str, object], name: str) -> None:
    if set(document) != fields:
        raise LivePermitError(f"{name} has missing or unknown fields")
    if document["format"] != kind["format"] or type(document["format_version"]) is not int:
        raise LivePermitError(f"{name} has another format")
    if document["format_version"] != kind["format_version"]:
        raise LivePermitError(f"{name} has another format")
    if document["account"] != AccountMode.LIVE.value:
        raise LivePermitError(f"{name} is not for the live account")
    check = document["account_check"]
    if not isinstance(check, str) or not _CHECK.fullmatch(check):
        raise LivePermitError(f"{name} has a wrong account_check")


def read_own_file(folder: Path, name: str) -> dict[str, Any] | None:
    """폴더 안의 JSON 파일을 링크를 따라가지 않고 읽는다. 폴더나 파일이 없으면 None, 주인이나 권한이 틀리면 LivePermitError다.

    @doc: knowledge/semantic/design/EngineLive.md#34-허가와-실전-연결의-코드
    """
    content = read_own_bytes(folder, name, _MAX_BYTES)
    if content is None:
        return None
    try:
        document = json.loads(content.decode("utf-8"), object_pairs_hook=without_twins)
    except (ValueError, RecursionError):
        raise LivePermitError(f"{name} is not readable JSON") from None
    if not isinstance(document, dict):
        raise LivePermitError(f"{name} must be a JSON object")
    return document


def read_own_bytes(folder: Path, name: str, limit: int) -> bytes | None:
    """폴더 안의 보통 파일의 내용. 링크를 따라가지 않는다. 폴더나 파일이 없으면 None, 주인이나 권한이 틀리거나 limit보다 크면
    LivePermitError다.

    @doc: knowledge/semantic/design/EngineLive.md#34-허가와-실전-연결의-코드
    """
    try:
        place = os.open(folder, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    except FileNotFoundError:
        return None
    except OSError as error:
        raise LivePermitError(f"the folder of {name} cannot be opened: {type(error).__name__}") from None
    try:
        _require_mine(os.fstat(place), f"the folder of {name}")
        # 이름 있는 파이프에서 기다리지 않게 한다.
        descriptor = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=place)
        with open(descriptor, "rb") as stream:
            found = os.fstat(descriptor)
            if not stat.S_ISREG(found.st_mode) or found.st_nlink != 1:
                raise LivePermitError(f"{name} must be one plain file, not a link")
            _require_mine(found, name)
            content = stream.read(limit + 1)
    except FileNotFoundError:
        return None
    except OSError as error:
        raise LivePermitError(f"{name} cannot be read: {type(error).__name__}") from None
    finally:
        os.close(place)
    if len(content) > limit:
        raise LivePermitError(f"{name} is too large")
    return content


def _require_mine(found: os.stat_result, name: str) -> None:
    if found.st_uid not in (os.geteuid(), 0):
        raise LivePermitError(f"{name} belongs to another user")
    if stat.S_IMODE(found.st_mode) & 0o022:
        raise LivePermitError(f"{name} can be written by others; run chmod go-w")


def without_twins(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    """JSON의 칸이 겹치면 ValueError다. json.loads의 object_pairs_hook으로 쓴다.

    @doc: knowledge/semantic/design/EngineLive.md#34-허가와-실전-연결의-코드
    """
    found = dict(pairs)
    if len(found) != len(pairs):
        raise ValueError("a field appears twice")
    return found


def write_own_file(folder: Path, name: str, document: Mapping[str, Any], *, is_replacing: bool) -> None:
    """600의 임시 파일에 다 쓴 뒤 제자리로 옮긴다. 바꾸는 것이 아니면 있는 파일을 덮지 않는다.

    @doc: knowledge/semantic/design/EngineLive.md#34-허가와-실전-연결의-코드
    """
    temporary = None
    try:
        descriptor, temporary = tempfile.mkstemp(dir=folder, prefix=f".{name}-")
        with open(descriptor, "wb") as stream:
            stream.write(json.dumps(document, ensure_ascii=False, indent=2).encode() + b"\n")
            stream.flush()
            os.fsync(descriptor)
        if is_replacing:
            os.replace(temporary, folder / name)
        else:
            os.link(temporary, folder / name)
            os.unlink(temporary)
        temporary = None
        sync_folder(folder)
    except OSError as error:
        raise LivePermitError(f"{name} cannot be written: {type(error).__name__}") from None
    finally:
        if temporary is not None:
            Path(temporary).unlink(missing_ok=True)


def sync_folder(folder: Path) -> None:
    """폴더의 이름 바뀜과 지움을 디스크에 내린다.

    @doc: knowledge/semantic/design/EngineLive.md#34-허가와-실전-연결의-코드
    """
    descriptor = os.open(folder, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def _text(value: object) -> str:
    if not isinstance(value, str):
        raise TypeError
    return value


def _line(value: object) -> str:
    if not _text(value).strip() or len(value) > 200 or not value.isprintable():  # type: ignore[arg-type, union-attr]
        raise ValueError
    return value  # type: ignore[return-value]


def _day(value: object) -> date:
    found = date.fromisoformat(_text(value))
    if found.isoformat() != value:
        raise ValueError
    return found
