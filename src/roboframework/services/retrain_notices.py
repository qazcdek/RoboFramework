"""다시 학습의 알릴 일을 사람에게 보낼 글과 버튼으로 바꾼다. 읽기만 하고 텔레그램도 에이전트의 코드도 모른다.

판정의 보고에는 수익률이 있다. 여기서 만든 글은 사람에게만 가고 에이전트와 LLM에는 넘기지 않는다.

@doc: knowledge/semantic/design/Deploy.md#148-다시-학습의-알림과-버튼켤-때만
"""

import json
import math
import os
import re
import stat
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from hashlib import sha256
from pathlib import Path
from typing import Any

from roboframework.services.agent_failures import RETRAIN_FAILURES_FILE, retrain_failure_text

# 다시 학습의 코드가 적는 알릴 일의 파일.
# @doc: knowledge/semantic/design/Deploy.md#1482-알릴-일을-글로
NOTICES_FILE = "notices.jsonl"
# 읽는 파일 모두. 가운데 것은 `notices.jsonl`이 깨져 코드가 따로 둔 답이고, 뒤에 같은 줄로 옮겨진다(id가 같다).
_FILES = (NOTICES_FILE, "untold.jsonl", RETRAIN_FAILURES_FILE)
# 버튼의 앞말. 값은 `rt:<동작>:<달>:<지문 앞 16자>`다.
# @doc: knowledge/semantic/design/Deploy.md#1483-버튼과-요청-파일
PREFIX = "rt"
# 버튼의 동작의 글자와 요청 파일의 동작.
# @doc: knowledge/semantic/design/Deploy.md#1483-버튼과-요청-파일
BUTTON_ACTIONS = {"n": "block", "b": "rollback"}
BLOCK_LABEL = "이번에는 바꾸지 않기"
ROLLBACK_LABEL = "이전 모델로 되돌리기"
_MAX_BYTES = 16 * 1024 * 1024
_BUTTON = re.compile(rf"{PREFIX}:([nb]):([0-9]{{4}}-(?:0[1-9]|1[0-2])):([0-9a-f]{{16}})")
_MONTH = re.compile(r"[0-9]{4}-(0[1-9]|1[0-2])")
_HEX = re.compile(r"[0-9a-f]{64}")
_POLICY = re.compile(r"[A-Za-z0-9-]{1,64}")
# 알릴 일의 이름과 까닭에서 글에 싣는 글자. 나머지는 `?`로 바꾼다.
_ODD = re.compile(r"[^A-Za-z0-9가-힣 _:.+-]")
_LONGEST = 200
_TAG = "[다시 학습]"

_ACTIONS = {
    "keep": "쓰던 모델을 그대로 둔다",
    "settle": "돌려 본 새 모델을 굳힌다",
    "rollback": "이전 모델로 돌아간다",
    "add": "새로 배운 모델을 더한다",
}
_DONE = {
    "keep": "쓰던 모델을 그대로 두었다",
    "settle": "돌려 본 새 모델을 굳혔다",
    "rollback": "이전 모델로 돌아갔다",
    "add": "새로 배운 모델로 바꿨다",
}
# 까닭의 이름을 사람의 말로. 없는 것은 이름 그대로 보인다.
_REASONS = {
    "gate_missing": "관문의 통과 표시가 없음",
    "gate_broken": "관문의 표시를 읽을 수 없음",
    "gate_was_closed": "그달에 관문이 닫힌 적이 있음",
    "layer1_not_passed": "1층이 관문을 통과하지 못함",
    "layer2_not_passed": "2층이 관문을 통과하지 못함",
    "test_missing": "정책의 두 구간 시험이 없음",
    "test_not_passed": "정책의 두 구간 시험을 통과하지 못함",
    "settings_changed": "연구 설정 파일이 등록한 때와 다름",
    "registration_broken": "등록된 정책을 읽을 수 없음",
    "registration_changed": "그 사이 다른 정책이 등록됨",
    "report_broken": "판정의 보고를 읽을 수 없었음",
    "policy_changed": "그 사이 쓰는 모델이 바뀜",
    "holidays_unknown": "휴장일 파일에 그해가 없음",
    "data_late": "자료가 제때 갖춰지지 않음",
    "calendar_changed": "휴장일이 바뀜",
    "not_finished": "정한 밤 안에 다 배우지 못함",
    "copy_changed": "떠 둔 자료가 바뀜",
    "disk": "남은 디스크가 모자람",
    "died": "배우다 거듭 죽음",
    "wrong_policy": "배운 정책의 모양이 틀림",
    "refused": "배우기가 거절됨",
    "no_retrain_lock": "다시 학습의 잠금을 쥐지 못함",
    "no_compute_lock": "계산 잠금을 쥐지 못함",
    "homework_lock_missing": "계산 잠금의 파일이 없음",
    "homework_lock_unusable": "계산 잠금의 파일을 쓸 수 없음",
    "low_memory": "남은 메모리가 모자람",
    "ledgers_missing": "확인 장부나 홀드아웃 장부의 폴더를 모름",
    "missing_data": "견줄 자료가 모자람",
    "not_final": "자료가 아직 확정되지 않음",
    "overslept": "셈하는 사이 살핌의 때가 지남",
    "few_days": "견준 날이 모자람",
    "few_traded_days": "새 모델로 매매한 날이 모자람",
    "not_larger": "순수익이 더 크지 않음",
    "first_month": "등록한 뒤의 첫 달이라 더하지 않음",
    "not_shadowed": "함께 굴린 기록이 없음",
    "shadow_missed": "함께 굴린 날이 모자람",
    "only_candidate_refused": "후보만 거부된 날이 있음",
    "few_decisions": "함께 굴리며 정한 날이 모자람",
    "bad_weights": "후보의 비중이 틀림",
    "not_checked": "후보의 검사를 마치지 못함",
}
_STAGES = ("asking", "judged", "applied", "blocked", "held", "dropped")
_FLAGS = {"wide_seeds": "씨앗마다 답이 많이 갈린다", "big_change": "비중이 많이 바뀐다"}


@dataclass(frozen=True, slots=True)
class Notice:
    """알릴 일 한 줄. id는 key, code, 적은 때에서 나와, 같은 줄이면 다시 읽어도 같다.

    @doc: knowledge/semantic/design/Deploy.md#1482-알릴-일을-글로
    """

    key: str
    code: str
    at: datetime

    @property
    def id(self) -> str:
        return sha256(f"{self.key}\n{self.code}\n{self.at.isoformat()}".encode()).hexdigest()[:24]


@dataclass(frozen=True, slots=True)
class Pointed:
    """가리키는 파일에서 버튼과 글에 쓰는 것: 배운 달, 지금과 앞의 정책의 이름과 지문.

    @doc: knowledge/semantic/design/Deploy.md#1483-버튼과-요청-파일
    """

    month: str
    policy: str
    fingerprint: str
    judged_month: str | None
    previous_policy: str | None
    previous_fingerprint: str | None


@dataclass(frozen=True, slots=True)
class Button:
    """눌린 버튼의 값을 가른 것.

    @doc: knowledge/semantic/design/Deploy.md#1483-버튼과-요청-파일
    """

    action: str
    month: str
    fingerprint: str


Rows = list[list[list[str]]]


def read_notices(root: Path) -> list[Notice]:
    """알릴 일과 단위의 실패의 줄을 적은 때의 차례로. 쓰다 만 마지막 줄과 깨진 줄은 건너뛴다. 파일을 읽지 못하면 OSError.

    @doc: knowledge/semantic/design/Deploy.md#1482-알릴-일을-글로
    """
    found = []
    for name in _FILES:
        for piece in (_read(root / name) or b"").split(b"\n")[:-1]:
            try:
                row = json.loads(piece)
                at = datetime.fromisoformat(row["at"])
                key, code = (_ODD.sub("?", row[item])[:_LONGEST] for item in ("key", "code"))
            except (KeyError, TypeError, ValueError, RecursionError):
                continue
            if at.tzinfo is not None:
                found.append(Notice(key, code, at))
    return sorted(found, key=lambda notice: notice.at)


def file_marks(root: Path) -> tuple[object, ...]:
    """읽는 파일들이 바뀌었는지 볼 표시(크기, 고친 때, inode). 없는 파일은 None이다.

    @doc: knowledge/semantic/design/Deploy.md#1482-알릴-일을-글로
    """
    marks: list[object] = []
    for name in _FILES:
        try:
            info = os.lstat(root / name)
        except FileNotFoundError:
            marks.append(None)
        else:
            marks.append((info.st_size, info.st_mtime_ns, info.st_ino))
    return tuple(marks)


def read_pointed(root: Path) -> Pointed | None:
    """지금 가리키는 파일(`live/current.json`). 없거나 읽을 수 없으면 None이다.

    @doc: knowledge/semantic/design/Deploy.md#1483-버튼과-요청-파일
    """
    try:
        found = _read_object(root / "live" / "current.json")
        if found is None:
            return None
        used = [found, *([] if found["previous"] is None else [found["previous"]])]
        if not _MONTH.fullmatch(found["month"]) or not all(
                _HEX.fullmatch(item["fingerprint"]) and _POLICY.fullmatch(item["policy"]) for item in used):
            return None
        return Pointed(
            month=found["month"], policy=found["policy"], fingerprint=found["fingerprint"],
            judged_month=found["judged_month"],
            previous_policy=used[1]["policy"] if len(used) > 1 else None,
            previous_fingerprint=used[1]["fingerprint"] if len(used) > 1 else None,
        )
    except (OSError, KeyError, TypeError, ValueError, RecursionError):
        return None


def read_judged(root: Path, month: str) -> Mapping[str, Any] | None:
    """그달의 판정(`reports/<달>.json`). 없거나 읽을 수 없으면 None이다.

    @doc: knowledge/semantic/design/Deploy.md#1482-알릴-일을-글로
    """
    if not _MONTH.fullmatch(month):
        return None
    try:
        found = _read_object(root / "reports" / f"{month}.json")
    except (OSError, ValueError, RecursionError):
        return None
    return found if found is not None and found.get("month") == month else None


def parse_button(data: str) -> Button | None:
    """버튼의 값. 모양이 틀리면 None이다.

    @doc: knowledge/semantic/design/Deploy.md#1483-버튼과-요청-파일
    """
    found = _BUTTON.fullmatch(data)
    return None if found is None else Button(BUTTON_ACTIONS[found[1]], found[2], found[3])


def is_stale(root: Path, button: Button) -> bool:
    """지금의 상태와 맞지 않는 지난 버튼인가. 상태를 읽지 못하면 거짓이다(믿는 코드가 살핌에서 다시 본다).

    @doc: knowledge/semantic/design/Deploy.md#1483-버튼과-요청-파일
    """
    pointed = read_pointed(root)
    if button.action == "rollback":
        return pointed is not None and (pointed.month, (pointed.previous_fingerprint or "")[:16]) != (
            button.month, button.fingerprint)
    report = read_judged(root, button.month)
    if report is None:
        return False
    following, action, stage = report.get("next"), report.get("action"), report.get("stage")
    if not isinstance(following, str) or action not in _ACTIONS or stage not in _STAGES:
        return False
    if following[:16] != button.fingerprint or action == "keep":
        return True
    if stage == "applied":  # 바뀐 뒤의 막기는 되돌리기로 다뤄진다.
        return pointed is not None and (pointed.judged_month, pointed.fingerprint) != (button.month, following)
    return stage not in ("judged", "blocked")


def rollback_row(root: Path) -> list[list[str]] | None:
    """이전 모델로 되돌리기 버튼 한 줄. 돌아갈 모델이 없으면 None이다.

    @doc: knowledge/semantic/design/Deploy.md#1483-버튼과-요청-파일
    """
    pointed = read_pointed(root)
    if pointed is None or pointed.previous_fingerprint is None:
        return None
    return [[ROLLBACK_LABEL, f"{PREFIX}:b:{pointed.month}:{pointed.previous_fingerprint[:16]}"]]


def refusal_line(root: Path) -> str:
    """아침의 거부 알림에 버튼과 함께 붙이는 말.

    @doc: knowledge/semantic/design/Deploy.md#1484-아침의-거부-알림
    """
    pointed = read_pointed(root)
    name = "" if pointed is None else f"({pointed.previous_policy})"
    return (f"\n아래를 누르면 다음 살핌(보통 오늘 18:10)에 앞 모델{name}로 되돌리고 다음 거래일부터 쓴다. "
            "누르지 않으면 지금 모델 그대로다.")


def is_early(notice: Notice, root: Path) -> bool:
    """판정의 알릴 일인데 그 보고가 아직 쓰이지 않았는가. 코드는 알릴 일을 보고보다 먼저 적는다.

    @doc: knowledge/semantic/design/Deploy.md#1482-알릴-일을-글로
    """
    parts = notice.key.split(":")
    return parts[0] == "judged" and _report_of(root, parts) is None


def write_up(notice: Notice, root: Path, *, is_auto: bool) -> tuple[str, Rows]:
    """알릴 일 하나의 글과 버튼. 모르는 것도 이름 그대로 보인다(잃지 않게).

    @doc: knowledge/semantic/design/Deploy.md#1482-알릴-일을-글로
    """
    parts, code = notice.key.split(":"), notice.code
    kind, about = parts[0], parts[1] if len(parts) > 1 else ""
    why, row = reason_text(code), rollback_row(root)
    back: Rows = [] if row is None else [row]
    if kind == "judged":
        return _judged(parts, code, root, is_auto=is_auto, back=back)
    if kind == "applied":
        pointed = read_pointed(root)
        used = "" if pointed is None else f" 지금 모델은 {pointed.policy}다."
        return (f"{_TAG} 모의 계좌를 {about}의 판정대로 했다: {_DONE.get(code, code)}. "
                f"다음 거래일의 목표부터 쓴다.{used}", back)
    if kind == "held":
        return (f"{_TAG} {about}의 판정은 '{_ACTIONS.get(code, code)}'였으나 저절로 바꾸기가 꺼져 있어 바꾸지 않았다. "
                "켜 두었다면 바꿨을 것이다.", back)
    if kind == "registered":
        return f"{_TAG} 등록한 정책 {code}로 바꿨다. 다음 거래일의 목표부터 쓴다.", back
    if kind == "request":
        return _answer(code, back)
    kept = "쓰던 모델을 그대로 쓴다."
    plain = {
        "blocked": f"{about}의 판정대로 바꾸는 것을 막았다{f'({why})' if code == 'report_broken' else ''}. {kept}",
        "registration_dropped": "기다리던 등록을 버렸다: " + {
            "rolled_back": "그 뒤에 이전 모델로 되돌리라고 했다. 그 정책을 쓰려면 다시 등록한다.",
            "broken": "등록의 파일을 읽을 수 없었다. 그 정책을 쓰려면 다시 등록한다."}.get(code, why),
        "dropped": f"{about}의 판정을 버렸다: {why}. {kept}",
        "waiting": f"{about}의 판정을 아직 하지 못했다: {why}. 다음 살핌에 다시 한다.",
        "skipped": f"{about}의 다시 학습을 건너뛰었다: {why}. {kept}",
        "closed": f"{about}의 다시 학습을 닫았다: {why}. {kept}",
        "gate": "관문이 다시 열렸다." if code == "ok" else f"관문이 닫혔다: {why}. 새로 배우거나 바꾸지 않고 {kept}",
        "registration": "등록된 정책의 탈이 풀렸다." if code == "ok" else
                        f"등록된 정책으로 다시 배울 수 없다: {why}. 사람이 고쳐야 한다.",
        "pending": "기다리는 등록을 막던 것이 풀렸다." if code == "ok" else f"기다리는 등록을 아직 쓰지 못한다: {why}.",
        "unit": retrain_failure_text(about, code),
        "error": f"{about}의 살핌에서 탈이 났다: {code.removeprefix('error:')}. 까닭은 서버의 저널로 본다.",
    }
    if kind in plain:
        return f"{_TAG} {plain[kind]}", []
    return f"{_TAG} {about}: {why}." if kind in (code, "") else f"{_TAG} {notice.key}: {why}", []


def reason_text(code: str) -> str:
    """까닭의 이름을 사람의 말로. 모르는 이름은 그대로다.

    @doc: knowledge/semantic/design/Deploy.md#1482-알릴-일을-글로
    """
    if code in _REASONS:
        return _REASONS[code]
    head, _, tail = code.partition(":")
    if head == "uncountable":
        return f"셈할 수 없음({_REASONS.get(tail, tail)})"
    if head == "check":
        return f"검사를 지나지 못함({tail})"
    return code


def _answer(code: str, back: Rows) -> tuple[str, Rows]:
    head, _, policy = code.partition(":")
    if head == "rolled_back":
        return (f"{_TAG} 누른 대로 {policy}로 되돌렸다. 다음 거래일의 목표부터 쓴다. "
                "다시 되돌리면 방금까지 쓰던 모델로 돌아간다."), back
    texts = {
        "blocked": "누른 대로 이번에는 바꾸지 않는다. 쓰던 모델을 그대로 쓴다.",
        "stale": "지난 버튼이라 듣지 않는다. 아무것도 바꾸지 않았다.",
        "broken": "요청을 읽을 수 없어 아무것도 바꾸지 않았다. 다시 누른다.",
    }
    return f"{_TAG} {texts.get(head, f'요청의 답: {code}')}", []


def _report_of(root: Path, parts: Sequence[str]) -> Mapping[str, Any] | None:
    # 그 살핌의 판정이어야 한다. 되살린 판정은 같은 달의 보고를 덮는다.
    report = read_judged(root, parts[1]) if len(parts) > 2 else None  # noqa: PLR2004
    if report is None or report.get("slot") != ":".join(parts[2:]) or report.get("stage") == "asking":
        return None
    return report


def _judged(parts: Sequence[str], code: str, root: Path, *, is_auto: bool, back: Rows) -> tuple[str, Rows]:
    month, report = parts[1] if len(parts) > 1 else "", _report_of(root, parts)
    lines = [f"{_TAG} {month} 모의 계좌의 판정: {_ACTIONS.get(code, code)}."]
    rows: Rows = []
    if code != "keep" and not is_auto:
        lines.append("저절로 바꾸기가 꺼져 있어 바꾸지 않는다. 켜 두었다면 바꿨을 것이다.")
    elif code != "keep" and report is not None and report.get("stage") == "judged":
        when = "오늘 20:55" if parts[-1].endswith("evening") else "다음 날 18:10"
        lines.append(f"다음 살핌(보통 {when})에 바꾸고 그다음 거래일부터 쓴다. 막으려면 그 전에 누른다.")
        following = report.get("next")
        if isinstance(following, str) and _HEX.fullmatch(following):
            rows.append([[BLOCK_LABEL, f"{PREFIX}:n:{month}:{following[:16]}"]])
    if report is None:
        lines.append("판정의 보고를 읽지 못해 수익은 싣지 못한다.")
        return "\n".join(lines), [*rows, *back]
    for name, title in (("trial", "돌려 본 모델"), ("candidate", "새로 배운 후보")):
        verdict = report.get(name)
        if isinstance(verdict, Mapping):
            lines += _verdict(title, verdict)
    notes = report.get("notes")
    lines += _notes(notes if isinstance(notes, Mapping) else {})
    return "\n".join(lines), [*rows, *back]


def _verdict(title: str, verdict: Mapping[str, Any]) -> list[str]:
    reason = reason_text(_ODD.sub("?", str(verdict.get("reason")))[:_LONGEST])
    ending = "새 모델이 이겼다" if verdict.get("won") is True else f"새 모델이 이기지 못했다({reason})"
    days = [f"{text} {verdict[name]}일" for name, text in (("days", "견준 날"), ("traded_days", "새 모델로 매매한 날"))
            if type(verdict.get(name)) is int]
    lines = [f"- {title}: {ending}." + (f" {', '.join(days)}." if days else "")]
    numbers = [_number(verdict.get(name)) for name in ("second_return", "first_return", "difference", "luck_width")]
    if None not in numbers:
        new, old, gap, luck = numbers
        lines.append(f"  새 모델 {new:+.1f}%, 이전 모델 {old:+.1f}%, 차이 {gap:+.1f}%. 두 모델의 실력이 같아도 "
                     f"한 달에 ±{luck:.1f}%쯤은 우연으로 난다(세 번에 두 번은 이 안).")
    return lines


def _notes(notes: Mapping[str, Any]) -> list[str]:
    lines = []
    if type(notes.get("days_off")) is int:
        lines.append(f"- 매매하지 않은 날 {notes['days_off']}일")
    for name, text in (("mean_difference", "쓰던 모델과의 비중 차이의 평균"),
                       ("max_weight_gap", "씨앗끼리 비중이 가장 크게 갈린 정도")):
        value = _number(notes.get(name))
        if value is not None:
            lines.append(f"- {text} {value:.1f}%")
    flags = notes.get("flags")
    if isinstance(flags, list):
        lines += [f"- 주의: {text}" for name, text in _FLAGS.items() if name in flags]
    if type(notes.get("attempt")) is int:
        lines.append(f"- 1층은 시도 {notes['attempt']}번")
    return lines


def _number(value: object) -> float | None:
    """비율을 백분율로. 유한한 수가 아니면 None."""
    return value * 100 if type(value) in (int, float) and math.isfinite(value) else None  # type: ignore[arg-type, operator]


def _read_object(path: Path) -> dict[str, Any] | None:
    raw = _read(path)
    found = None if raw is None else json.loads(raw)
    return found if isinstance(found, dict) else None


def _read(path: Path) -> bytes | None:
    """보통 파일의 내용. 없으면 None. 링크, 파이프, 너무 큰 파일은 OSError다."""
    try:
        descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return None
    with os.fdopen(descriptor, "rb") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_size > _MAX_BYTES:
            raise OSError(f"{path.name} is not a small regular file")
        return stream.read(_MAX_BYTES)
