"""연습(11단계)의 판정과 기록. 주문이 나갔는지는 엔진의 말이 아니라 가짜 증권사가 적은 요청의 장부로 본다.

- 바퀴 하나의 폴더: `requests.jsonl`(가짜 증권사가 적음), `observed.jsonl`(연습을 돌리는 쪽이 적음).
- 판정의 기록: `rehearsal.jsonl`. 바퀴를 처음부터 끝까지 돌 때마다 한 줄을 더한다.

@doc: knowledge/semantic/design/EngineLive.md#827-허가와-연습의-기록
@doc: knowledge/semantic/design/EngineLive.md#829-연습의-판정과-도구의-코드
"""

import fcntl
import hashlib
import json
import os
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, time
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from roboframework.broker.kis_account import BALANCE_PATH, BUYABLE_PATH, ORDERS_PATH
from roboframework.broker.kis_orders import CANCEL_PATH, ORDER_PATH
from roboframework.market import require_aware
from roboframework.trading.live_guard import LivePermitError, PermitLevel
from roboframework.trading.live_permit import PRACTICE_RELEASE, read_own_bytes, without_twins
from roboframework.trading.rehearsal_rows import FREE, LOCKED, LOOK_FAULTS, NOT_SEEN_ROWS, Round, Row, rows_of
from roboframework.trading.runner import RunStatus

REQUESTS_FILE = "requests.jsonl"
OBSERVED_FILE = "observed.jsonl"
REHEARSAL_FILE = "rehearsal.jsonl"
# 가짜 증권사가 적는 답의 갈래. unexpected는 표에 없는 요청이고, 있으면 그 줄은 지나지 못한다.
# @doc: knowledge/semantic/design/EngineLive.md#829-연습의-판정과-도구의-코드
# @doc: knowledge/semantic/design/Connectors.md#57-연습용-가짜-증권사와-가짜-텔레그램
ANSWERS = frozenset(
    {
        "ok", "none", "late", "cut", "server_error", "rate_limited", "broken_json", "missing_field", "page_cut", "token_refused",
        "other_account", "order_rejected", "order_dead", "order_cut", "fills_over", "unexpected",
    }
)  # fmt: skip
PASSED = "passed"
FAILED = "failed"
NOT_SEEN = "not_seen"
_TOKEN_PATH = "/oauth2/tokenP"
_REQUEST_FIELDS = {"number", "at", "method", "path", "code", "order", "answer", "same_key", "same_account"}
_ORDER_FIELDS = {"symbol", "side", "quantity", "price"}
_STARTED = {"type", "format", "format_version", "run", "round", "image", "release", "at"}
_ROW = {"type", "row", "requests_before", "last_request", "status", "lock", "checks"}
# 고장이나 거절을 건 때와 푼 때의 장부의 마지막 번호. 그 줄들(is_quiet_in_fault)에만 적는다.
_FAULT = {"fault_from", "fault_until"}
_NUMBERS = {"requests_before", "last_request", *_FAULT}
# 아침의 승인 조회가 있는 때(서울). 주문 명령은 개장 뒤에 돈다.
_MORNING = (time(7), time(9))
_MORNING_CALLS = {("POST", _TOKEN_PATH), ("GET", BALANCE_PATH), ("GET", BUYABLE_PATH), ("GET", ORDERS_PATH)}
_SEOUL = ZoneInfo("Asia/Seoul")
_RUN_FORMAT = {"format": "roboframework.rehearsal-run", "format_version": 1}
_RECORD_FORMAT = {"format": "roboframework.rehearsal", "format_version": 1}
_RECORD = {*_RECORD_FORMAT, "at", "run", "round", "image", "release", "rows", "requests_sha256"}
_IMAGE = re.compile(r"sha256:[0-9a-f]{64}")
_SHA256 = re.compile(r"[0-9a-f]{64}")
_RUN_NAME = re.compile(r"[A-Za-z0-9_-]{1,64}")
_MAX_BYTES = 64 * 1024 * 1024


class RehearsalError(Exception):
    """판정할 수 없는 바퀴: 처음부터 끝까지 돌지 않았거나 파일이 깨졌다. 기록에 더하지 않는다.

    @doc: knowledge/semantic/design/EngineLive.md#829-연습의-판정과-도구의-코드
    """


@dataclass(frozen=True, slots=True, kw_only=True)
class Request:
    """가짜 증권사가 받은 요청 하나.

    @doc: knowledge/semantic/design/EngineLive.md#829-연습의-판정과-도구의-코드
    """

    number: int
    method: str
    path: str
    answer: str
    side: str | None
    is_ours: bool
    at: datetime

    @property
    def is_morning_look(self) -> bool:
        """아침에 승인에 필요한 조회나 토큰 발급이 성공했는지."""
        return (
            self.answer == "ok"
            and (self.method, self.path) in _MORNING_CALLS
            and _MORNING[0] <= self.at.astimezone(_SEOUL).time() < _MORNING[1]
        )

    @property
    def is_sending(self) -> bool:
        """주문, 취소, 또는 모르는 보내기인지. 주문과 취소는 방법과 상관없이, 나머지는 토큰 말고 GET이 아니면 여기에 든다."""
        return self.path in (ORDER_PATH, CANCEL_PATH) or (self.method != "GET" and self.path != _TOKEN_PATH)


@dataclass(frozen=True, slots=True, kw_only=True)
class Verdict:
    """바퀴 하나의 판정. rows는 줄마다 passed, failed, not_seen이고 problems는 지나지 못한 까닭이다.

    @doc: knowledge/semantic/design/EngineLive.md#829-연습의-판정과-도구의-코드
    """

    run: str
    round: Round
    image: str
    release: int
    rows: Mapping[str, str]
    problems: Mapping[str, tuple[str, ...]]
    requests_sha256: str

    @property
    def is_passed(self) -> bool:
        return _is_passed(self.round, self.rows)


# ---- 판정 ---------------------------------------------------------------------------------


def judge(folder: Path) -> Verdict:
    """바퀴 하나의 두 파일을 정한 것과 견준다. 줄이 빠졌거나 도중에 끝났거나 파일이 깨졌으면 RehearsalError다.

    @doc: knowledge/semantic/design/EngineLive.md#829-연습의-판정과-도구의-코드
    """
    content = _content(folder, REQUESTS_FILE)
    requests = _requests(content)
    started, observed = _observed(_lines(_content(folder, OBSERVED_FILE), OBSERVED_FILE))
    round_ = Round(started["round"])
    expected = rows_of(round_)
    names = [item["row"] for item in observed]
    if len(set(names)) != len(names):
        raise RehearsalError(f"{OBSERVED_FILE}: a row was run twice in one round")
    if unknown := sorted(set(names) - set(expected)):
        raise RehearsalError(f"{OBSERVED_FILE}: these rows are not of the round {round_}: {', '.join(unknown)}")
    if missing := [name for name in expected if name not in names]:
        raise RehearsalError(f"{OBSERVED_FILE}: the round is not whole; not run: {', '.join(missing)}")
    problems, last = {}, 0
    for item in observed:
        if not last <= item["last_request"] <= len(requests):
            raise RehearsalError(f"{OBSERVED_FILE}: {item['row']} has a wrong last_request")
        if item["requests_before"] != last:
            # 줄이 끝난 뒤에 온 요청을 다음 줄의 것으로 넘기지 않는다.
            raise RehearsalError(f"{OBSERVED_FILE}: requests came between {item['row']} and the row before it")
        if "fault_from" in item:
            if not expected[item["row"]].is_quiet_in_fault:
                raise RehearsalError(f"{OBSERVED_FILE}: {item['row']} has no fault to mark")
            if not last <= item["fault_from"] <= item["fault_until"] <= item["last_request"]:
                raise RehearsalError(f"{OBSERVED_FILE}: {item['row']} has a wrong fault_from or fault_until")
        found = _compare(expected[item["row"]], item, requests[last : item["last_request"]])
        last = item["last_request"]
        if found:
            problems[item["row"]] = tuple(found)
    if last != len(requests):
        # 어느 줄에도 들지 않은 요청이 있으면 주문을 놓칠 수 있다.
        raise RehearsalError(f"{OBSERVED_FILE}: {len(requests) - last} requests belong to no row")
    rows = {name: FAILED if name in problems else PASSED for name in expected} | dict.fromkeys(NOT_SEEN_ROWS, NOT_SEEN)
    return Verdict(
        run=started["run"], round=round_, image=started["image"], release=started["release"], rows=rows, problems=problems,
        requests_sha256=hashlib.sha256(content).hexdigest(),
    )  # fmt: skip


def _compare(row: Row, seen: Mapping[str, Any], requests: Sequence[Request]) -> list[str]:
    """줄 하나의 정한 것과 다른 곳들."""
    found = []
    sent = [item for item in requests if item.is_sending]
    orders = [item for item in sent if item.path == ORDER_PATH]
    counted = requests
    if row.is_quiet_in_fault and "fault_from" in seen:
        # 고장이 걸린 동안의 것은 아침이어도 세고, 그 밖은 아침의 조회만 뺀다.
        counted = [item for item in requests if seen["fault_from"] < item.number <= seen["fault_until"] or not item.is_morning_look]
    if not _is_within(len(counted), row.requests):
        found.append(f"requests: {len(counted)}, not {_range(row.requests)}")
    if not _is_within(len(orders), row.orders):
        found.append(f"orders: {len(orders)}, not {_range(row.orders)}")
    if row.orders[1] == 0 and len(sent) > len(orders):
        found.append(f"sent although nothing may be sent: {len(sent) - len(orders)}")
    if any(item.path not in (ORDER_PATH, CANCEL_PATH) for item in sent):
        found.append("an unknown request was sent")
    if row.side is not None and any(item.side != row.side for item in orders):
        found.append(f"an order is not a {row.side}")
    answers = {item.answer for item in requests}
    if "unexpected" in answers:
        found.append("the broker got a request that is not in its table")
    if not all(item.is_ours for item in requests):
        found.append("a request had a key or an account that is not the made up one")
    if lacking := [name for name in row.answers if name not in answers]:
        found.append(f"the fault did not happen: {', '.join(lacking)}")
    if row.has_look_fault:
        after = max((item.number for item in orders), default=0)
        if not any(item.answer in LOOK_FAULTS and not item.is_sending and item.path != _TOKEN_PATH for item in requests if item.number > after):
            found.append("the fault did not happen: no failed look")
    if row.status is not None and seen["status"] != row.status:
        found.append(f"status: {seen['status']}, not {row.status}")
    lock = seen["lock"]
    if row.lock is not None and not (lock is not None if row.lock == LOCKED else lock == (None if row.lock == FREE else row.lock)):
        found.append(f"lock: {lock}, not {row.lock}")
    checks = seen["checks"]
    found += [f"not true: {name}" for name in row.checks if checks.get(name) is not True]
    if extra := sorted(set(checks) - set(row.checks)):
        found.append(f"unknown checks: {', '.join(extra)}")
    return found


def _is_within(count: int, limits: tuple[int, int | None]) -> bool:
    return limits[0] <= count and (limits[1] is None or count <= limits[1])


def _range(limits: tuple[int, int | None]) -> str:
    return str(limits[0]) if limits[0] == limits[1] else f"{limits[0]} or more" if limits[1] is None else f"{limits[0]} to {limits[1]}"


def _is_passed(round_: Round, rows: Mapping[str, str]) -> bool:
    expected = dict.fromkeys(rows_of(round_), PASSED) | dict.fromkeys(NOT_SEEN_ROWS, NOT_SEEN)
    return dict(rows) == expected


# ---- 바퀴의 두 파일 --------------------------------------------------------------------------


def _content(folder: Path, name: str) -> bytes:
    try:
        content = read_own_bytes(folder, name, _MAX_BYTES)
    except LivePermitError as error:
        raise RehearsalError(str(error)) from None
    if content is None:
        raise RehearsalError(f"{name} does not exist")
    return content


def _lines(content: bytes, name: str) -> list[dict[str, Any]]:
    if content and not content.endswith(b"\n"):
        raise RehearsalError(f"{name} ends with a cut line")
    found = []
    for number, line in enumerate(content.split(b"\n")[:-1], start=1):
        try:
            found.append(_object(line))
        except ValueError:
            raise RehearsalError(f"{name} line {number} is broken") from None
    return found


def _object(line: bytes) -> dict[str, Any]:
    try:
        document = json.loads(line.decode("utf-8"), object_pairs_hook=without_twins)
    except RecursionError:
        raise ValueError("nested too deeply") from None
    if not isinstance(document, dict):
        raise ValueError("not an object")
    return document


def _requests(content: bytes) -> list[Request]:
    found = []
    for number, line in enumerate(_lines(content, REQUESTS_FILE), start=1):
        try:
            found.append(_request(line, number))
        except (KeyError, TypeError, ValueError):
            raise RehearsalError(f"{REQUESTS_FILE} line {number} is broken") from None
    return found


def _request(line: Mapping[str, Any], number: int) -> Request:
    if set(line) != _REQUEST_FIELDS or type(line["number"]) is not int or line["number"] != number:
        raise ValueError("fields")
    at = _moment(line["at"])
    texts = (line["method"], line["path"], line["answer"])
    if not all(isinstance(text, str) and text for text in texts) or "?" in line["path"] or line["answer"] not in ANSWERS:
        raise ValueError("texts")
    if line["code"] is not None and not isinstance(line["code"], str):
        raise ValueError("code")
    if any(line[name] is not None and not isinstance(line[name], bool) for name in ("same_key", "same_account")):
        raise ValueError("same")
    order = line["order"]
    if (order is not None) != (line["path"] == ORDER_PATH):
        raise ValueError("order")
    if order is not None and (
        set(order) != _ORDER_FIELDS or not all(isinstance(value, str) for value in order.values()) or order["side"] not in ("buy", "sell")
    ):
        raise ValueError("order")
    return Request(
        number=number, method=line["method"], path=line["path"], answer=line["answer"], side=None if order is None else order["side"],
        is_ours=line["same_key"] is not False and line["same_account"] is not False, at=at,
    )  # fmt: skip


def _observed(lines: Sequence[Mapping[str, Any]]) -> tuple[Mapping[str, Any], Sequence[Mapping[str, Any]]]:
    if not lines or set(lines[0]) != _STARTED or lines[0]["type"] != "started":
        raise RehearsalError(f"{OBSERVED_FILE} does not start with a whole first line")
    started = lines[0]
    if len(lines) < 2 or set(lines[-1]) != {"type", "at"} or lines[-1]["type"] != "finished":
        raise RehearsalError(f"{OBSERVED_FILE}: the round was not run to its end")
    try:
        if any(started[name] != value for name, value in _RUN_FORMAT.items()):
            raise ValueError("format")
        _header(started)
        _moment(lines[-1]["at"])
        rows = lines[1:-1]
        for line in rows:
            if set(line) not in (_ROW, _ROW | _FAULT) or line["type"] != "row" or not isinstance(line["row"], str):
                raise ValueError("row")
            if any(type(line[name]) is not int for name in _NUMBERS & set(line)):
                raise ValueError("requests")
            if line["status"] is not None:
                RunStatus(line["status"])
            if line["lock"] is not None and (not isinstance(line["lock"], str) or not line["lock"]):
                raise ValueError("lock")
            if not isinstance(line["checks"], dict):
                raise ValueError("checks")
    except (TypeError, ValueError):
        raise RehearsalError(f"{OBSERVED_FILE} has a broken line") from None
    return started, rows


def _header(line: Mapping[str, Any]) -> None:
    """바퀴의 이름, 바퀴, 이미지, 번호, 때. 번호는 이미지에서 읽은 것이므로 연습의 번호일 수 없다."""
    _moment(line["at"])
    Round(line["round"])
    if not _RUN_NAME.fullmatch(line["run"]) or not _IMAGE.fullmatch(line["image"]):
        raise ValueError("name")
    if type(line["release"]) is not int or not 1 <= line["release"] < PRACTICE_RELEASE:
        raise ValueError("release")


def _moment(value: object) -> datetime:
    if not isinstance(value, str):
        raise ValueError("time")
    return require_aware(datetime.fromisoformat(value), "at")


# ---- rehearsal.jsonl ------------------------------------------------------------------------


@dataclass(frozen=True, slots=True, kw_only=True)
class _Record:
    run: str
    round: Round
    release: int
    is_passed: bool
    requests_sha256: str


def record(folder: Path, verdict: Verdict, *, at: datetime) -> None:
    """판정을 `rehearsal.jsonl`에 한 줄 더한다. 지나지 못한 것도 더한다. 같은 바퀴나 같은 장부를 두 번 적으면 RehearsalError다.

    @doc: knowledge/semantic/design/EngineLive.md#827-허가와-연습의-기록
    """
    document = {
        **_RECORD_FORMAT, "at": require_aware(at, "at").isoformat(), "run": verdict.run, "round": verdict.round.value,
        "image": verdict.image, "release": verdict.release, "rows": dict(verdict.rows), "requests_sha256": verdict.requests_sha256,
    }  # fmt: skip
    line = json.dumps(document, ensure_ascii=False, sort_keys=True).encode() + b"\n"
    try:
        descriptor = os.open(folder / REHEARSAL_FILE, os.O_RDWR | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        with open(descriptor, "r+b", buffering=0) as stream:
            fcntl.flock(stream, fcntl.LOCK_EX)
            content = _content(folder, REHEARSAL_FILE)
            for item in _records(content):
                if item is not None and (item.run == verdict.run or item.requests_sha256 == verdict.requests_sha256):
                    raise RehearsalError("this round is already recorded; run it again from the start")
            # 쓰다 끊긴 줄은 남기고 새 줄을 다음 줄에 둔다.
            line = line if not content or content.endswith(b"\n") else b"\n" + line
            if stream.write(line) != len(line):
                raise OSError("a part was not written")
            os.fsync(descriptor)
    except OSError as error:
        raise RehearsalError(f"{REHEARSAL_FILE} cannot be written: {type(error).__name__}") from None


def _records(content: bytes) -> list[_Record | None]:
    """줄마다의 기록. 깨졌거나 쓰다 끊긴 줄은 None이다."""
    lines = content.split(b"\n")
    found: list[_Record | None] = []
    for line in lines[:-1]:
        try:
            found.append(_read_record(_object(line)))
        except (KeyError, TypeError, ValueError):
            found.append(None)
    return [*found, None] if lines[-1] else found


def _read_record(line: Mapping[str, Any]) -> _Record:
    if set(line) != _RECORD or any(line[name] != value for name, value in _RECORD_FORMAT.items()):
        raise ValueError("format")
    _header(line)
    if not isinstance(line["rows"], dict) or not _SHA256.fullmatch(line["requests_sha256"]):
        raise ValueError("rows")
    round_ = Round(line["round"])
    return _Record(
        run=line["run"], round=round_, release=line["release"], is_passed=_is_passed(round_, line["rows"]),
        requests_sha256=line["requests_sha256"],
    )  # fmt: skip


@dataclass(frozen=True, slots=True, kw_only=True)
class RehearsalAnswer:
    """허가의 연습 조건의 답. problem이 None이면 지난 것이다. can_override는 `sell`에서 사람이 넘길 수 있는지다.

    @doc: knowledge/semantic/design/EngineLive.md#827-허가와-연습의-기록
    """

    problem: str | None
    can_override: bool = False


def rehearsal_answer(folder: Path, level: PermitLevel, release: int) -> RehearsalAnswer:
    """level의 허가에 필요한 바퀴를 이 번호로 지났는지. 읽을 수 없으면 모름이고 지나지 못한 것이다.

    허가의 명령에는 아직 잇지 않았다(live_commands.NOT_BUILT의 rehearsal).

    @doc: knowledge/semantic/design/EngineLive.md#827-허가와-연습의-기록
    """
    try:
        found = _records(_content(folder, REHEARSAL_FILE))
    except RehearsalError as error:
        return RehearsalAnswer(problem=f"연습의 기록을 알 수 없다: {error}")
    problem = _missing(found, level, release)
    if problem is None:
        return RehearsalAnswer(problem=None)
    # 산 뒤에 이미지를 바꿨다고 모두 파는 길이 막히지 않게 한다. 주문의 연습을 지난 적이 있어야 한다.
    releases = {item.release for item in found if item is not None}
    had = level is PermitLevel.SELL and any(_missing(found, level, number, is_ever=True) is None for number in releases)
    return RehearsalAnswer(problem=problem, can_override=had)


def _missing(found: Sequence[_Record | None], level: PermitLevel, release: int, *, is_ever: bool = False) -> str | None:
    """모자란 바퀴의 까닭. is_ever면 뒤에 지나지 못했어도 한 번 지난 것으로 본다."""
    if found and found[-1] is None and not is_ever:
        return "연습의 기록의 마지막 줄이 깨져 가장 새 결과를 모른다"
    mine = [item for item in found if item is not None and item.release == release and (item.is_passed or not is_ever)]
    off = [item for item in mine if item.round is Round.OFF]
    if not off:
        return f"번호 {release}로 주문 스위치를 끈 연습(가)을 한 기록이 없다"
    if not off[-1].is_passed:
        return f"번호 {release}로 가장 최근에 한 가를 지나지 못했다"
    if level is PermitLevel.READ:
        return None
    # 나는 같은 번호의 가를 지난 뒤의 것만 센다.
    on, is_open = [], False
    for item in mine:
        if item.round is Round.OFF:
            is_open = item.is_passed
        elif is_open:
            on.append(item)
    if not on:
        return f"번호 {release}로 가를 지난 뒤에 주문 스위치를 켠 연습(나)을 한 기록이 없다"
    return None if on[-1].is_passed else f"번호 {release}로 가장 최근에 한 나를 지나지 못했다"
