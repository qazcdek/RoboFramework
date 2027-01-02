"""살핌마다의 바꾸기(8절): 버튼의 요청, 기다리는 등록, 앞 살핌의 판정을 가리키는 파일에 옮기고, 지난달을 판정하고, 사람의 등록을
받는다. 모의 계좌의 정책만 바꾼다.

어디서 끊겨도 바꾸는 것은 `current.json` 하나를 바꿔 넣는 순간이고, 그 파일에 어느 판정과 요청으로 바꿨는지 있어 다음 부름이
다시 바꾸지 않고 나머지(보고, 요청 지우기)만 마저 한다.

@doc: knowledge/semantic/design/EngineRetrain.md#95-바꾸기와-되돌리기의-코드
"""

import datetime as dt
import json
import os
import re
import shutil
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from roboframework.agents.errors import AgentFileError, AgentRefused
from roboframework.agents.execute import ChildResult
from roboframework.agents.files import read_json, write_json
from roboframework.agents.retrain_child import Learner, call_child, child_env, hold_compute
from roboframework.agents.retrain_judge import (
    Report,
    account_month,
    judge,
    month_days,
    read_report,
    write_report,
)
from roboframework.agents.retrain_live import (
    LiveModel,
    LiveUnknown,
    as_pointer,
    current_offer,
    earlier_model,
    end_offer,
    is_alone,
    live_model,
    offer_to_live,
)
from roboframework.agents.retrain_pointer import (
    Pointer,
    check_pointer,
    describe_policy,
    drop_leftovers,
    next_market_day,
    place_policy,
    policy_name,
    read_pending,
    read_pointer,
    set_aside_pending,
    swapped_back,
    write_pending,
    write_pointer,
)
from roboframework.agents.retrain_state import (
    LAST_DATA_NIGHT,
    Registered,
    RetrainPlaces,
    closed_gate,
    end_month,
    gate_was_open,
    last_told,
    read_month,
    read_registered,
    tell_again,
    tell_change,
    tell_later,
    tell_once,
    tell_untold,
)

# 버튼의 동작: 이번에는 바꾸지 않기, 이전 모델로 되돌리기.
# @doc: knowledge/semantic/design/EngineRetrain.md#95-바꾸기와-되돌리기의-코드
REQUESTS = ("block", "rollback")
# 견줌 하나를 부르기 앞에 남아 있어야 하는 시간(초). 잰 값은 약 130초다(Experiments.md 5.7.3).
# @doc: knowledge/semantic/design/EngineRetrain.md#96-판정의-코드
COMPARE_SECONDS = 10 * 60
# 실전에 무엇이 들었는지 몰라 미룬 까닭. 알림에는 뒤에 `:<까닭>`이 붙는다.
# @doc: knowledge/semantic/design/EngineRetrain.md#98-실전과-함께-도는-달의-코드
LIVE_UNKNOWN = "live_unknown"
# 모름이 이어질 때 다시 알리는 간격.
# @doc: knowledge/semantic/design/EngineRetrain.md#98-실전과-함께-도는-달의-코드
UNKNOWN_AGAIN = dt.timedelta(days=7)
_KST = dt.timezone(dt.timedelta(hours=9))
_NIGHT = dt.time(20, 55)
_REQUEST_NAME = re.compile(r"[A-Za-z0-9_-]{1,64}\.json")
_REQUEST_MAX_BYTES = 4096
_MOST_REQUESTS = 100
_DEFAULT_ROLL_START = dt.date(2026, 10, 1)


@dataclass(frozen=True)
class Check:
    """살핌 하나: 그날(자정을 넘겼으면 앞날)과 이름(`<날> evening`은 18:10, `<날> night`은 20:55).

    @doc: knowledge/semantic/design/EngineRetrain.md#95-바꾸기와-되돌리기의-코드
    """

    day: dt.date
    slot: str


def check_at(moment: dt.datetime) -> Check | None:
    """moment가 든 살핌. 18:00~20:55는 저녁, 20:55~다음 날 01:00은 밤이고, 그 밖에는 바꾸지 않으므로 None이다.

    @doc: knowledge/semantic/design/EngineRetrain.md#95-바꾸기와-되돌리기의-코드
    """
    local = moment.astimezone(_KST)
    if local.time() < dt.time(1):
        day = local.date() - dt.timedelta(days=1)
        return Check(day, f"{day} night")
    if local.time() < dt.time(18):
        return None
    return Check(local.date(), f"{local.date()} {'evening' if local.time() < _NIGHT else 'night'}")


# 요청에 등록의 이름이 없다(버튼).
_UNNAMED: Any = object()


@dataclass(frozen=True)
class _Asked:
    """되돌리라고 한 때와, 그때 기다리던 등록의 이름(명령만 적는다. 없었으면 None)."""

    at: dt.datetime
    registration: Any


class Changes:
    """살핌 하나에서 하는 바꾸기. `run.lock`을 쥔 채로만 부른다.

    @doc: knowledge/semantic/design/EngineRetrain.md#95-바꾸기와-되돌리기의-코드
    """

    def __init__(self, places: RetrainPlaces, check: Check, *, holidays: Mapping[int, frozenset[dt.date]],
                 now: Callable[[], dt.datetime]) -> None:
        self.places, self.check, self.holidays, self.now = places, check, holidays, now
        self.month = f"{check.day:%Y-%m}"
        self.last_month = f"{check.day.replace(day=1) - dt.timedelta(days=1):%Y-%m}"

    def run(self) -> None:
        """앞의 바꾸기를 마저 적고, 요청, 기다리는 등록, 앞 살핌의 판정의 차례로 한다. 가리키는 파일이 깨졌으면 아무것도 바꾸지
        않는다(등록을 읽는 쪽이 `registration_broken`으로 알림). 요청 앞에서 하는 일은 깨진 보고, 상태, 알림에 멈추지 않는다."""
        drop_leftovers(self.places)
        tell_untold(self.places, self.now())
        if not self._is_readable():
            return
        self._finish_registered()
        self._finish_applied()
        self._take_requests()
        self._take_pending()
        self._tend_offer()
        self._drop_lost()
        self._apply()
        self._judge_again()
        self._settle_entered()
        self._close_candidates()

    def _is_readable(self) -> bool:
        try:
            read_pointer(self.places)
        except (AgentFileError, ValueError):
            return False
        return True

    @property
    def _used_from(self) -> dt.date:
        return next_market_day(self.check.day, self.holidays)

    def _report(self) -> Report | None:
        return read_report(self.places, self.last_month)

    def _end_report(self, report: Report, stage: str, reason: str | None = None) -> None:
        # 알릴 일을 먼저 적어, 사이에 끊겨도 알림을 잃지 않는다. 다시 해도 같은 줄이라 한 번이다.
        tell_later(self.places, f"{stage}:{report.month}:{report.slot}", reason or report.action, self.now())
        write_report(self.places, replace(report, stage=stage, reason=reason))

    def _finish_applied(self) -> None:
        """가리키는 파일은 바꿨는데 보고에 적기 앞에 끊긴 판정을 마저 적는다."""
        try:
            report, pointer = self._report(), read_pointer(self.places)
        except AgentFileError:  # 깨진 보고. 요청을 먼저 듣고, 앞 살핌의 판정을 옮길 때 다시 보아 알린다.
            return
        if report is not None and pointer is not None and report.stage == "judged" and pointer.judged_month == report.month:
            self._end_report(report, "blocked" if pointer.changed_by == "block" else "applied")

    # 버튼의 요청(8.3). 봇이 쓰는 것이라 동작, 달, 지문의 앞자리만 읽고, 무엇으로 바꿀지는 우리 상태가 정한다.

    def _take_requests(self) -> None:
        folder = self.places.root / "requests"
        if folder.is_symlink() or not folder.is_dir():
            return
        pointer = read_pointer(self.places)
        done = None if pointer is None else pointer.request
        good, broken = [], []
        for path in folder.iterdir():
            # 낯선 이름, 폴더, 파이프는 세지 않고 건드리지 않는다.
            if not _REQUEST_NAME.fullmatch(path.name) or not (path.is_symlink() or path.is_file()):
                continue
            try:
                found = read_json(path, _REQUEST_MAX_BYTES)
                action, month, start = found["action"], found["month"], found["fingerprint"]
                if action not in REQUESTS or not isinstance(month, str) or not re.fullmatch(r"[0-9a-f]{16}", start):
                    raise ValueError("wrong request")
                # 명령은 그때 기다리던 등록의 이름(없으면 None)을 적는다. 버튼에는 없어 요청 파일의 시각으로 가린다.
                named = found.get("registration", _UNNAMED)
                if named is not _UNNAMED and named is not None and not isinstance(named, str):
                    raise ValueError("wrong registration")
            except (AgentFileError, KeyError, TypeError, ValueError):
                broken.append(path)
            else:
                good.append((path, action, month, start, named))
        # 바꾼 바로 뒤에 끊긴 요청의 답이 먼저다. 다른 요청이 가리키는 파일을 또 바꾸면 그 답을 알 수 없다.
        good.sort(key=lambda item: (item[0].stem != done, item[0].name))
        for path, action, month, start, named in good[:_MOST_REQUESTS]:
            asked = _Asked(dt.datetime.fromtimestamp(path.lstat().st_mtime, dt.UTC), named)
            tell_later(self.places, f"request:{path.stem}", self._answer(path.stem, action, month, start, asked), self.now())
            path.unlink(missing_ok=True)
        for path in sorted(broken)[:_MOST_REQUESTS]:
            tell_later(self.places, f"request:{path.stem}", "broken", self.now())
            path.unlink(missing_ok=True)

    def _answer(self, name: str, action: str, month: str, start: str, asked: "_Asked") -> str:
        pointer = read_pointer(self.places)
        if pointer is None:
            return "stale"
        if pointer.request == name:  # 바꾼 바로 뒤에 끊겼다.
            if pointer.changed_by != "block":
                return f"rolled_back:{pointer.policy}"
            self._finish_block(pointer)
            return "blocked"
        if action == "block":
            try:
                report = read_report(self.places, month) if re.fullmatch(r"[0-9]{4}-(0[1-9]|1[0-2])", month) else None
            except AgentFileError:
                return self._block_unread(pointer, name, month, start, asked)
            if report is None or report.next is None or report.next[:16] != start or report.action not in ("add", "rollback",
                                                                                                           "settle"):
                return "stale"
            if report.stage == "blocked":
                return "blocked"
            if report.stage == "judged" and self._is_unchanged(report, pointer):
                self._stay(pointer, name, report.month)
                self._end_report(report, "blocked")
                return "blocked"
            # 이미 그 판정대로 바뀌었으면 되돌리기로 다룬다.
            if report.stage != "applied" or report.action == "settle" or pointer.judged_month != report.month or \
                    pointer.fingerprint != report.next or pointer.previous is None:
                return "stale"
        elif pointer.previous is None or pointer.month != month or pointer.previous.fingerprint[:16] != start:
            return "stale"
        return self._roll_back(pointer, name, asked)

    def _roll_back(self, pointer: Pointer, name: str, asked: "_Asked") -> str:
        self._drop_earlier_registration(asked)
        back = swapped_back(pointer, by="rollback", at=self.now(), used_from=self._used_from, request=name)
        write_pointer(self.places, back)
        return f"rolled_back:{back.policy}"

    def _drop_earlier_registration(self, asked: "_Asked") -> None:
        """되돌리라고 하기 앞에 한 등록은 넣지 않는다. 넣으면 사람이 방금 되돌린 것이 뒤집힌다. 읽을 수 없는 등록도 치운다."""
        try:
            waiting = read_pending(self.places)
        except (AgentFileError, ValueError):
            tell_later(self.places, f"registration_dropped:{self.check.slot}", "broken", self.now())
            set_aside_pending(self.places)
            return
        if waiting is None:
            return
        is_earlier = dt.datetime.fromisoformat(waiting.changed_at) <= asked.at if asked.registration is _UNNAMED else \
            waiting.request == asked.registration
        if is_earlier:
            tell_later(self.places, f"registration_dropped:{waiting.request}", "rolled_back", self.now())
            (self.places.root / "pending.json").unlink()

    def _stay(self, pointer: Pointer, name: str, month: str) -> None:
        """막기: 쓰던 모델이 그대로 남는다. 돌려 보던 것이면 굳는다."""
        if pointer.stage == "added":
            write_pointer(self.places, replace(
                pointer, stage="settled", changed_at=self.now().isoformat(), changed_by="block", judged_month=month,
                request=name))

    def _block_unread(self, pointer: Pointer, name: str, month: str, start: str, asked: "_Asked") -> str:
        """보고가 깨진 달의 막기. 이미 그 판정대로 바뀌었으면 가리키는 파일로 알아 되돌리고, 지난달의 판정이면 막힌 것으로 새로
        적어 뒤에 보고가 고쳐져도 그 판정대로 바뀌지 않게 한다. 깨진 보고는 옆에 남긴다."""
        if pointer.judged_month == month:
            is_undone = pointer.changed_by in ("add", "rule_back") and pointer.previous is not None
            return self._roll_back(pointer, name, asked) if is_undone and pointer.fingerprint[:16] == start else "stale"
        if month != self.last_month:
            return "stale"
        self._set_aside_report(month)
        self._stay(pointer, name, month)
        self._report_unread(pointer, month)
        return "blocked"

    def _finish_block(self, pointer: Pointer) -> None:
        """굳힌 바로 뒤에 끊긴 막기의 보고를 마저 적는다. 읽히는 보고는 끊긴 바꾸기를 마저 적을 때 이미 적었다."""
        month = str(pointer.judged_month)
        try:
            report = read_report(self.places, month)
        except AgentFileError:
            self._set_aside_report(month)
            report = None
        if report is None:
            self._report_unread(replace(pointer, stage="added"), month)  # 막아서 굳은 것은 돌려 보던 것뿐이다.

    def _set_aside_report(self, month: str) -> None:
        path = self.places.root / "reports" / f"{month}.json"
        aside = path.with_suffix(".broken.json")
        if path.is_file() and not path.is_symlink():  # 새로 적기 앞에 끊겨도 깨진 보고가 그 자리에 있어 다시 막는다.
            shutil.copyfile(path, aside)
        else:
            os.replace(path, aside)

    def _report_unread(self, pointer: Pointer, month: str) -> None:
        report = Report(month=month, stage="judged", slot=self.check.slot, at=self.now().isoformat(), used=pointer.fingerprint,
                        used_stage=pointer.stage, trial_count=0)
        self._end_report(report, "blocked", "report_broken")

    @staticmethod
    def _is_unchanged(report: Report, pointer: Pointer) -> bool:
        return (pointer.fingerprint, pointer.stage) == (report.used, report.used_stage)

    # 두 번째부터의 등록(8.3)

    def _take_pending(self) -> None:
        waiting = read_pending(self.places)
        if waiting is None:
            return
        pointer = read_pointer(self.places)
        if pointer is None or pointer.request != waiting.request:
            folder = self.places.live / "policies" / waiting.policy
            closed = closed_gate(self.places, _to_judge(folder), self.now())
            tell_change(self.places, "pending", closed, self.now())
            if closed is not None:
                return
            day = self._used_from.isoformat()
            write_pointer(self.places, replace(
                waiting, previous=None if pointer is None else pointer.alone, changed_at=self.now().isoformat(),
                used_from=day, registered_from=day))
        self._finish_registered()

    def _finish_registered(self) -> None:
        """기다리던 등록이 가리키는 파일에 들어갔으면 끝난 것으로 적고 `pending.json`을 지운다. 요청을 듣기 앞에 하므로, 뒤에 사람이
        되돌려도 같은 등록이 다시 들어가지 않는다. 깨진 상태와 보고는 사람이 보게 두고 지나간다."""
        try:
            waiting = read_pending(self.places)
        except (AgentFileError, ValueError):
            return
        pointer = read_pointer(self.places)
        if waiting is None or pointer is None or pointer.request != waiting.request:
            return
        # 열려 있던 학습과 후보, 판정은 앞의 등록의 것이라 닫는다.
        for month in (self.last_month, self.month):
            try:
                state = read_month(self.places, month)
            except AgentFileError:
                continue
            if state is not None and not state.ended:
                end_month(self.places, state, "closed", "registration_changed", self.now())
        try:
            report = self._report()
        except AgentFileError:
            report = None
        if report is not None and not report.ended:
            self._end_report(report, "dropped", "registration_changed")
        tell_later(self.places, f"registered:{waiting.request}", str(waiting.policy), self.now())
        (self.places.root / "pending.json").unlink()

    # 앞 살핌의 판정(5.3, 5.4)

    def _apply(self) -> None:
        report, pointer = self._report(), read_pointer(self.places)
        if report is None or report.stage != "judged" or report.slot == self.check.slot:
            return
        if pointer is None or not self._is_unchanged(report, pointer):
            self._end_report(report, "dropped", "policy_changed")
            return
        if report.action == "keep":  # 바꿀 것이 없다. 판정의 알림으로 이미 말했다.
            write_report(self.places, replace(report, stage="applied"))
            return
        try:
            earlier = self._earlier(pointer)
        except LiveUnknown:  # 실전에 무엇이 들었는지 알 때까지 미룬다. 까닭을 남겨, 달이 지나면 잃은 것으로 닫는다.
            write_report(self.places, replace(report, reason=LIVE_UNKNOWN))
            return
        closed = self._closed_gate()
        if closed is not None:
            self._end_report(report, "dropped", closed)
            return
        if not self.places.is_auto:
            self._end_report(report, "held")
            return
        common = {"changed_at": self.now().isoformat(), "judged_month": report.month, "request": None}
        if report.action == "settle":
            after = replace(pointer, stage="settled", changed_by="settle", **common)
        elif report.action == "rollback":
            if earlier is None or earlier.fingerprint != report.next:
                self._end_report(report, "dropped", "live_changed")
                return
            after = self._back_to(pointer, earlier, judged_month=report.month)
        else:
            winner = self._winner(report, pointer, earlier)
            if winner is None:
                self._end_report(report, "dropped", "live_changed")
                return
            after = self._added(report, pointer, winner, common)
        if after.fingerprint != report.next:
            raise ValueError("the change does not lead to the judged policy")
        write_pointer(self.places, after)
        self._end_report(report, "applied")

    def _back_to(self, pointer: Pointer, earlier: Pointer, judged_month: str | None = None) -> Pointer:
        """이전 모델로 돌아간 가리키는 파일. 실전의 모델이면 `previous`에 없던 것일 수 있다."""
        return swapped_back(replace(pointer, previous=earlier.alone), by="rule_back", at=self.now(), used_from=self._used_from,
                            judged_month=judged_month)

    @staticmethod
    def _winner(report: Report, pointer: Pointer, earlier: Pointer | None) -> Pointer | None:
        """후보가 견준 상대(이긴 쪽)이자 새 `previous`. 판정한 뒤에 실전의 모델이 달라져 그 상대를 더는 모르면 None."""
        # 더해진 모델이 졌고 후보가 이겼으면 상대는 진 모델이 아니라 이전 모델이다.
        beaten = (report.candidate or {}).get("first")
        return next((one for one in (pointer, earlier, pointer.previous) if one is not None and one.fingerprint == beaten), None)

    def _added(self, report: Report, pointer: Pointer, winner: Pointer, common: Mapping[str, Any]) -> Pointer:
        source = self.places.work(report.month) / "deploy"
        found = describe_policy(source)
        name = policy_name(report.month, found["fingerprint"])
        place_policy(self.places, source, name, str(report.next))
        # 1층은 등록할 때 굳힌 것 그대로다. 배운 1층이 다르면 write_pointer가 거절한다.
        return replace(
            pointer, policy=name, **{key: found[key] for key in ("fingerprint", "test_id", "setting_id", "training_end")},
            month=report.month, stage="added", changed_by="add", used_from=self._used_from.isoformat(),
            previous=winner.alone, **common)

    def _judge_again(self) -> None:
        """꺼 둔 사이에 미뤄진 돌려 본 달의 판정을 켠 뒤에 되살린다. 알리고 다음 살핌에 바꾼다. 후보는 이미 닫혔다."""
        report, pointer = self._report(), read_pointer(self.places)
        if not self.places.is_auto or report is None or report.stage != "held" or report.trial is None or pointer is None or \
                pointer.stage != "added" or not self._is_unchanged(report, pointer):
            return
        try:
            live = self._live(pointer)
            earlier = self._earlier(pointer)
        except LiveUnknown:
            return
        if earlier is None or ((live is not None or "live" in report.notes) and report.trial["first"] != earlier.fingerprint):
            return  # 견준 상대가 지금의 이전 모델이 아니다. 다음 달에 다시 견준다.
        won = report.trial["won"]
        again = replace(report, stage="judged", slot=self.check.slot, at=self.now().isoformat(), candidate=None,
                        action="settle" if won else "rollback", reason=None,
                        next=pointer.fingerprint if won else earlier.fingerprint)
        if won and live is not None:
            self._offer(pointer, live, again.month)
        tell_once(self.places, f"judged:{again.month}:{again.slot}", again.action, self.now())
        write_report(self.places, again)

    # 실전과 함께 도는 달(9.8)

    def _live(self, pointer: Pointer) -> LiveModel | None:
        """지금 실전에 든, 모의와 1층과 운용 설정이 같은 다시 배운 모델. 모르면 까닭이 달라질 때 한 번 알리고 LiveUnknown."""
        if is_alone(self.places):
            return None
        try:
            found = live_model(self.places, pointer)
            if found is not None:  # 정책까지 읽혀야 아는 것이다.
                as_pointer(self.places, pointer, found, at=self.now(), used_from=self._used_from)
        except LiveUnknown as unknown:
            self._tell_unknown(f"{LIVE_UNKNOWN}:{unknown.why}")
            raise
        tell_change(self.places, "live", None, self.now())
        return found

    def _tell_unknown(self, code: str) -> None:
        """모르게 되었거나 까닭이 달라지면 알리고, 이어지면 UNKNOWN_AGAIN마다와 판정할 달의 첫 거래일에 다시 알린다."""
        if tell_change(self.places, "live", code, self.now()):
            return
        last = last_told(self.places, "live")
        assert last is not None
        mine = month_days(self.month, self.holidays)
        is_new_month = f"{last.astimezone(_KST):%Y-%m}" < self.month and bool(mine) and self.check.day >= mine[0]
        if is_new_month or self.now() - last >= UNKNOWN_AGAIN:
            tell_again(self.places, "live", code, self.now())

    def _drop_lost(self) -> None:
        """실전을 몰라 미루다 달이 지나 때를 놓친 판정을 닫고 알린다. 그달의 후보도 닫는다. 돌려 보던 모델은 그대로 돌고, 다음에 할 수
        있는 판정에서 그달의 날로 견준다."""
        folder = self.places.root / "reports"
        for path in sorted(folder.glob("[0-9][0-9][0-9][0-9]-[0-9][0-9].json")) if folder.is_dir() else ():
            if path.stem >= self.last_month:
                break
            try:
                report, state = read_report(self.places, path.stem), read_month(self.places, path.stem)
            except AgentFileError:  # 깨진 것은 사람이 보게 둔다.
                continue
            if report is None or report.ended or report.reason != LIVE_UNKNOWN:
                continue
            if state is not None and not state.ended:
                end_month(self.places, state, "closed", LIVE_UNKNOWN, self.now(), tell=False)
            self._end_report(report, "dropped", LIVE_UNKNOWN)

    def _earlier(self, pointer: Pointer) -> Pointer | None:
        return earlier_model(self.places, pointer, self._live(pointer), at=self.now(), used_from=self._used_from)

    def _offer(self, pointer: Pointer, live: LiveModel, month: str) -> None:
        offer_to_live(self.places, pointer, live, month=month, day=self.check.day, at=self.now(), holidays=self.holidays)

    def _tend_offer(self) -> None:
        """열린 제안을 본다. 실전에 들어갔으면 끝난 것으로 적고, 기한이 지났거나 실전의 모델이 달라졌으면 닫는다. 닫을 때 모의가 아직 그
        모델을 돌리면 실전의 모델로 돌아간다. 가리키는 파일을 먼저 바꾸므로, 사이에 끊겨도 다음 살핌이 닫기만 한다."""
        pointer = read_pointer(self.places)
        if pointer is None:
            return
        try:
            live = self._live(pointer)  # 제안이 없어도 살핌마다 본다. 장부를 모르게 된 것을 그날 알린다.
            try:
                offer = current_offer(self.places)
            except (AgentFileError, ValueError):
                tell_change(self.places, "live_offer_file", "broken", self.now())
                return
            if offer is None or not offer.is_open:
                return
            if live is not None and live.fingerprint == offer.fingerprint:
                self._end_offer(offer, "entered")
                return
            is_over = self.check.day.isoformat() > offer.until
            if not is_over and live is not None and live.fingerprint == offer.live_fingerprint:
                return
            if live is not None and pointer.fingerprint == offer.fingerprint:
                # 돌아가는 것도 저절로 하는 바꿈이다. 꺼져 있거나 관문이 닫혔으면 제안을 열어 둔 채 기다린다(기한이 지난 제안은 실전이
                # 받지 않는다).
                if not self.places.is_auto or self._closed_gate() is not None:
                    return
                earlier = as_pointer(self.places, pointer, live, at=self.now(), used_from=self._used_from)
                write_pointer(self.places, self._back_to(pointer, earlier))
        except LiveUnknown:
            return
        self._end_offer(offer, "expired" if is_over else "closed")

    def _end_offer(self, offer: Any, stage: str) -> None:
        tell_later(self.places, f"live_offer:{offer.month}", stage, self.now())
        end_offer(self.places, offer, stage)

    def _settle_entered(self) -> None:
        """돌려 보던 모델이 그사이 실전에 들어갔으면 굳힌다. 판정할 것이 없다."""
        pointer = read_pointer(self.places)
        if pointer is None or pointer.stage != "added" or not self.places.is_auto or is_alone(self.places):
            return
        try:
            live = self._live(pointer)
            report = self._report()
        except (AgentFileError, LiveUnknown):
            return
        if live is None or live.fingerprint != pointer.fingerprint or (report is not None and report.stage == "judged"):
            return
        write_pointer(self.places, replace(pointer, stage="settled", changed_by="settle", changed_at=self.now().isoformat(),
                                           request=None))
        tell_later(self.places, f"settled_live:{pointer.policy}", "settle", self.now())

    def _close_candidates(self) -> None:
        """판정이 끝난 달의 후보를 닫는다. 더해진 것은 이미 `live/`에 옮겨 적었다."""
        report, state = self._report(), read_month(self.places, self.last_month)
        if report is not None and report.ended and state is not None and not state.ended:
            end_month(self.places, state, "closed", "judged", self.now(), tell=False)

    def _top_attempt(self, pointer: Pointer) -> int | None:
        """지금 분기의 1층 순위 1위의 번호. 참고라, 읽을 수 없으면 판정을 막지 않고 None이다."""
        from roboframework.experiments.journal import ExperimentJournal, quarter_at
        from roboframework.storage.files import StorageError

        try:
            ranked = ExperimentJournal(self.places.journal_dir).ranking(pointer.prediction["settings_id"], quarter_at(self.now()))
            return ranked.attempts[0].number if ranked.attempts else None
        except (ArithmeticError, AttributeError, LookupError, OSError, StorageError, TypeError, ValueError):
            return None

    def _closed_gate(self) -> str | None:
        closed = closed_gate(self.places, read_registered(self.places, self._used_from), self.now())
        tell_change(self.places, "gate", closed, self.now())
        return closed

    # 지난달의 판정

    def judge(self, *, environ: Mapping[str, str], learner: Learner, sleep: Callable[[float], None],
              until: dt.datetime, memory: Callable[[], int], least_memory: int) -> Report | None:
        """지난달을 아직 판정하지 않았고 이번 달의 첫 거래일이 되었으면 판정하고 알릴 일을 적는다. 견줄 것이 없거나 이미
        판정했으면 None. 답을 얻지 못하면 `asking`으로 남아 다음 살핌에 다시 한다.

        @doc: knowledge/semantic/design/EngineRetrain.md#96-판정의-코드
        """
        if not self._is_readable():
            return None
        pointer, report = read_pointer(self.places), self._report()
        days, mine = month_days(self.last_month, self.holidays), month_days(self.month, self.holidays)
        if pointer is None or (report is not None and report.stage != "asking"):
            return None
        passed = [day for day in mine or () if day <= self.check.day]
        if mine is not None and not passed:
            return None
        state = read_month(self.places, self.last_month)
        has_candidate = state is not None and state.stage in ("trained", "checked")
        try:
            live = self._live(pointer)
            against = None if live is None else self._earlier(pointer)
        except LiveUnknown:
            # 판정할 것이 있는데 미룬 것을 적어 둔다. 달이 지나면 잃은 것으로 닫는다.
            if has_candidate or (pointer.stage == "added" and pointer.used_from[:7] <= self.last_month):
                write_report(self.places, replace(self._new_report(pointer, 0) if report is None else report, reason=LIVE_UNKNOWN))
            elif report is not None:
                self._end_report(report, "dropped", "policy_changed")
            return None
        has_trial = pointer.stage == "added" and pointer.used_from[:7] <= self.last_month and \
            (live is None or live.fingerprint != pointer.fingerprint)
        if not has_candidate and not has_trial:
            if report is not None and report.reason == LIVE_UNKNOWN:  # 미룬 사이 사람이 되돌렸거나 실전에 들어가 판정할 것이 없어졌다.
                self._end_report(report, "dropped", "policy_changed")
            return None
        if report is not None and report.reason == LIVE_UNKNOWN and report.trial_count == 0:
            report = None  # 미루기만 했고 아직 시작하지 않았다.
        if not days or mine is None:
            tell_once(self.places, f"holidays_unknown:{self.check.day}", "holidays_unknown", self.now())
            return None
        if has_candidate and state is not None and state.test_id != pointer.test_id:
            end_month(self.places, state, "closed", "registration_changed", self.now())
            state = None
            if not has_trial:
                return None
        if report is None or not self._is_unchanged(report, pointer):
            from roboframework.experiments.journal import ExperimentJournal

            # 시도 수는 판정을 시작할 때의 값 하나로 굳힌다.
            count = ExperimentJournal(self.places.journal_dir).count() if report is None else report.trial_count
            report = self._new_report(pointer, count)
        else:
            report = replace(report, attempts=report.attempts + 1, reason=None, slot=self.check.slot, at=self.now().isoformat())
        closed = self._closed_gate()
        if closed is None and not gate_was_open(self.places, self.last_month):
            closed = "gate_was_closed"
        if closed is not None:
            self._end_report(report, "dropped", closed)
            self._close_candidates()
            return self._report()
        write_report(self.places, report)
        # 셋째 거래일의 밤이 지나도 셈하지 못하면 셈할 수 없는 달이다. 늦게 켠 때에는 두 번은 물어본다.
        is_night = self.check.slot.endswith("night")
        is_last = report.attempts >= 2 and (len(passed), is_night) >= (LAST_DATA_NIGHT, True)
        env, held = child_env(environ), hold_compute(self.places, until, self.now, sleep)

        def ask(argv: Sequence[str]) -> ChildResult | str:
            if isinstance(held, str):
                return held
            if self.now() + dt.timedelta(seconds=COMPARE_SECONDS) > until:
                return "no_compute_lock"
            if memory() < least_memory:
                return "low_memory"
            return call_child(self.places, self.last_month, learner, argv, env, held, until, self.now) or "child_running"

        try:
            account = account_month(self.places, self.last_month, self.check.day, self.holidays)
            found = judge(report, pointer, state, places=self.places, account=account, days=days, holidays=self.holidays,
                          is_last_try=is_last, ask=ask, live=against)
            if found.stage == "judged":
                found = replace(found, notes={**found.notes, "top_attempt": self._top_attempt(pointer)})
        finally:
            if isinstance(held, int):
                os.close(held)
        if found.stage == "judged" and check_at(self.now()) != self.check:
            # 셈하는 사이 컴퓨터가 잠들어 살핌이 지났다. 지금 알리면 막을 틈이 없으므로 다음 살핌이 다시 판정한다(답은 남아 있음).
            found = replace(report, reason="overslept")
        # 알리지 못한 판정은 바꾸지 않도록 알릴 일을 먼저 적는다. 사이에 끊기면 다음 살핌이 다시 판정해 새로 알린다.
        if found.stage == "judged":
            if live is not None and self.places.is_auto and found.trial is not None and found.trial["won"]:
                self._offer(pointer, live, found.month)  # 버튼이 붙은 알림보다 먼저 둔다.
            tell_once(self.places, f"judged:{found.month}:{found.slot}", found.action, self.now())
        elif found.reason is not None:
            tell_once(self.places, f"waiting:{found.month}:{self.check.day}", found.reason, self.now())
        write_report(self.places, found)
        return found


    def _new_report(self, pointer: Pointer, trial_count: int) -> Report:
        return Report(month=self.last_month, stage="asking", slot=self.check.slot, at=self.now().isoformat(),
                      used=pointer.fingerprint, used_stage=pointer.stage, trial_count=trial_count)


def _to_judge(folder: Path) -> Registered:
    """등록하려는 정책의 폴더에서 관문이 볼 것(시험의 ID와 폴더)을 읽는다."""
    from roboframework.experiments.policy_pointer import read_deployed_policy

    found = read_deployed_policy(folder)
    source = found.document["source"]
    return Registered(trial=source["allocation_trial"], attempt=source["prediction"]["attempt"], test_id=found.test_id,
                      test_folder=Path(found.document["based_on"]["test_folder"]), rounds=found.document["rounds"],
                      seeds=tuple(found.document["seeds"]), setting_id=found.setting.id, settings_id=source["settings_id"],
                      early_start=dt.date.min, folder=folder)


def ask_rollback(places: RetrainPlaces, name: str) -> str:
    """사람의 명령으로 되돌리기의 요청을 쓴다(버튼과 같은 길). 다음 살핌에 바뀐다. 지금 기다리는 등록의 이름을 함께 적어, 시계와
    관계없이 그 등록이 버려지게 한다. 돌아갈 정책의 이름을 준다. 앞 모델이 없으면 AgentRefused.

    @doc: knowledge/semantic/design/EngineRetrain.md#95-바꾸기와-되돌리기의-코드
    """
    pointer = read_pointer(places)
    if pointer is None or pointer.previous is None:
        raise AgentRefused("there is no earlier policy to go back to")
    try:
        waiting = read_pending(places)
        named = {"registration": None if waiting is None else waiting.request}
    except (AgentFileError, ValueError):  # 읽을 수 없는 등록은 되돌릴 때 치운다.
        named = {}
    write_json(places.root / "requests" / f"{name}.json", {
        "action": "rollback", "month": pointer.month, "fingerprint": pointer.previous.fingerprint[:16], **named})
    return pointer.previous.policy


def register(places: RetrainPlaces, folder: Path, *, holidays: Mapping[int, frozenset[dt.date]], now: dt.datetime,
             confirm: str | None, load: Callable[[Path], str | None], holdout_warm_start: bool = False) -> dict[str, Any]:
    """사람이 만든 `deploy/`를 운용에 등록한다(9.2, 8.3). confirm이 없으면 무엇이 될지만 준다. confirm이 지문의 앞 16자면 첫
    등록은 바로 가리키는 파일을 쓰고, 두 번째부터는 `pending.json`만 쓴다. 관문이 닫혔거나, 정책을 읽을 수 없거나, 아직 목표를
    낼 수 없으면 AgentRefused.

    @doc: knowledge/semantic/design/EngineRetrain.md#95-바꾸기와-되돌리기의-코드
    """
    from roboframework.backtest import ResearchSettings
    from roboframework.experiments.journal import ExperimentJournal, quarter_at
    from roboframework.market import Market
    from roboframework.models import experiment_from_json
    from roboframework.storage.daily_bars import RawDailyBarStore

    found = describe_policy(folder)
    current = read_pointer(places)
    if read_pending(places) is not None:
        raise AgentRefused("another registration is waiting for the next check")
    first_layer = found.pop("prediction")
    journal = ExperimentJournal(places.journal_dir)
    attempt = journal.read(first_layer["attempt"])
    settings = ResearchSettings.from_json(places.settings_file.read_text(encoding="utf-8"))
    if attempt.experiment_id != first_layer["experiment_id"] or settings.id != first_layer["settings_id"]:
        raise AgentRefused("the first layer or the research settings are not those the policy learned from")
    try:
        holdout_end = dt.date.fromisoformat(attempt.result["split"]["holdout_end"])  # type: ignore[index]
    except (KeyError, TypeError, ValueError):
        raise AgentRefused(f"attempt {first_layer['attempt']} has no end of its holdout") from None
    roll_start = _DEFAULT_ROLL_START if _DEFAULT_ROLL_START > holdout_end else next_market_day(holdout_end, holidays)
    warm = holdout_warm_start and _DEFAULT_ROLL_START <= holdout_end
    if warm:
        try:
            holdout_start = dt.date.fromisoformat(attempt.result["split"]["holdout_start"])
        except (KeyError, TypeError, ValueError):
            raise AgentRefused(f"attempt {first_layer['attempt']} has no start of its holdout") from None
        if holdout_start > holdout_end:
            raise AgentRefused(f"attempt {first_layer['attempt']} has reversed holdout dates")
        roll_start = max(_DEFAULT_ROLL_START, holdout_start)
    # 저장된 마지막 종가의 날이 굴리기의 첫날에서 예측 기간 뒤에 이르러야 목표를 낼 수 있다.
    horizon = experiment_from_json(json.dumps(attempt.experiment)).horizon_days
    ready = roll_start if _is_market(roll_start, holidays) else next_market_day(roll_start, holidays)
    for _ in range(horizon):
        ready = next_market_day(ready, holidays)
    if warm:
        ready = max(ready, holdout_end)
    today = now.astimezone(_KST).date()
    stored = ready <= today and list(RawDailyBarStore(places.data_dir).stored_days(Market.KR, ready, today))
    ranked = journal.ranking(settings.id, quarter_at(now)).attempts
    prediction = {**first_layer, "roll_start": roll_start.isoformat()}
    if warm:
        prediction["holdout_warm_start"] = True
    shown = {
        "policy": policy_name("base", found["fingerprint"]), **found, "prediction": prediction,
        "top_attempt": ranked[0].number if ranked else None, "now_used": None if current is None else current.policy,
        "confirm": found["fingerprint"][:16],
    }
    if not stored:
        raise AgentRefused(f"no targets can be made yet; register after the close of {ready} is stored")
    if current is not None and current.fingerprint == found["fingerprint"]:
        raise AgentRefused("this policy is already in use")
    closed = closed_gate(places, _to_judge(folder), now)
    if closed is not None:
        raise AgentRefused(f"the gate is closed: {closed}")
    if confirm is None:
        return {"result": "to_confirm", **shown}
    if confirm != shown["confirm"]:
        raise AgentRefused("the confirmation does not match the policy")
    problem = load(folder)
    if problem is not None:
        raise AgentRefused(f"the policy cannot be used: {problem}")
    place_policy(places, folder, shown["policy"], found["fingerprint"])
    used_from = next_market_day(today, holidays).isoformat()
    pointer = Pointer(
        policy=shown["policy"], **found, prediction=shown["prediction"], stage="settled", changed_at=now.isoformat(),
        changed_by="register", used_from=used_from, registered_from=used_from, base=shown["policy"],
        request=f"register-{now.astimezone(dt.UTC):%Y%m%dT%H%M%S}-{found['fingerprint'][:12]}")
    check_pointer(places, pointer)
    if current is None:
        write_pointer(places, pointer)
        return {"result": "registered", **shown, "used_from": used_from}
    write_pending(places, pointer)
    return {"result": "waiting", **shown}


def _is_market(day: dt.date, holidays: Mapping[int, frozenset[dt.date]]) -> bool:
    return next_market_day(day - dt.timedelta(days=1), holidays) == day
