"""연습(11단계)의 표: 줄마다 어느 바퀴에서 보고, 무엇이 보여야 하는지. 판정(rehearsal)이 이것과만 견준다.

@doc: knowledge/semantic/design/EngineLive.md#829-연습의-판정과-도구의-코드
"""

import enum
from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType

from roboframework.trading.runner import RunStatus


class Round(enum.StrEnum):
    """연습의 바퀴. off는 주문의 스위치가 거짓인 것(가), on은 참인 것(나)이다.

    @doc: knowledge/semantic/design/EngineLive.md#822-주문의-스위치가-거짓일-때와-참일-때
    """

    OFF = "off"
    ON = "on"


BOTH = (Round.OFF, Round.ON)
OFF = (Round.OFF,)
ON = (Round.ON,)
NOTHING = (0, 0)
ONE = (1, 1)
SOME = (1, None)
ANY = (0, None)
# 줄이 끝난 때의 잠금. 까닭의 이름이면 stopped.json의 status, LOCKED면 무엇으로든 잠긴 것, FREE면 잠기지 않은 것, None이면 보지 않는다.
FREE = "free"
LOCKED = "locked"
UNREADABLE = "unreadable"
RUNNING = "running"


# 답을 쓰지 못한 조회의 갈래. 늦은 답은 쓸 수 있으므로 넣지 않는다.
# @doc: knowledge/semantic/design/EngineLive.md#829-연습의-판정과-도구의-코드
LOOK_FAULTS = ("none", "cut", "server_error", "rate_limited", "broken_json", "missing_field", "page_cut", "token_refused")


@dataclass(frozen=True, slots=True, kw_only=True)
class Row:
    """표의 줄 하나와 정한 결과. orders와 requests는 이 줄 동안 요청의 장부에 있어야 하는 수의 (가장 적은 것, 가장 많은 것)이다.

    @doc: knowledge/semantic/design/EngineLive.md#829-연습의-판정과-도구의-코드
    """

    text: str
    rounds: tuple[Round, ...] = OFF
    orders: tuple[int, int | None] = NOTHING
    requests: tuple[int, int | None] = ANY
    # 주문이 모두 이쪽이어야 한다.
    side: str | None = None
    status: RunStatus | None = None
    lock: str | None = None
    # 요청의 장부에 한 번은 있어야 하는 답의 갈래. 고장을 정말로 냈는지 본다.
    answers: tuple[str, ...] = ()
    # 참이면 조회의 고장(LOOK_FAULTS)이 장부에 하나는 있어야 한다. 주문을 낸 줄이면 마지막 주문 뒤의 것만 센다.
    has_look_fault: bool = False
    # 참이면 requests의 0건은 고장이나 거절이 걸린 동안의 요청이다. 나머지는 아침의 승인 조회여야 한다.
    is_quiet_in_fault: bool = False
    # 장부로 알 수 없어 돌리는 쪽이 보고 참이라고 적어야 하는 것.
    checks: tuple[str, ...] = ()


def _no_lock(text: str, status: RunStatus | None = None, **more: object) -> Row:
    return Row(text=text, status=status, lock=FREE, checks=("reason_told", "next_day_continues"), **more)  # type: ignore[arg-type]


def _barrier(text: str, rounds: tuple[Round, ...] = BOTH) -> Row:
    return Row(text=text, rounds=rounds, requests=NOTHING, checks=("stopped",))


def _person(text: str, *more: str, **changes: object) -> Row:
    return Row(text=text, checks=("next_step_possible", *more), **changes)  # type: ignore[arg-type]


_S = RunStatus
# 8.2.4: 5.2의 차례.
_STEPS = {
    "prepare": Row(text="live-check가 지남", requests=NOTHING, checks=("live_check_passed",)),
    "prepare_missing": Row(text="빠진 설정을 하나씩 말함", requests=NOTHING, checks=("each_missing_told",)),
    "look": Row(text="빈 계좌를 받아들임", requests=SOME, lock=FREE, checks=("adopted", "cash_equal")),
    "look_with_stocks": Row(text="보유가 있으면 받아들이지 않음", requests=SOME, checks=("refused",)),
    "enter": Row(text="지킨 달의 묶음을 넣음", requests=NOTHING, checks=("ledger_and_pointer_match",)),
    "enter_month_not_met": Row(text="지키지 못한 달을 거절", requests=NOTHING, checks=("refused",)),
    "enter_not_qualified": Row(text="자격을 잃은 묶음을 거절", requests=NOTHING, checks=("refused",)),
    "trial_days": Row(text="시험 회차 세 날", requests=SOME, status=_S.DONE, lock=FREE, checks=("three_lists_sent",)),
    "trial_switch_off": Row(text="스위치를 켜지 않은 날", status=_S.AUTO_OFF, lock=FREE),
    "first_order_blocked": Row(
        text="승인했지만 상수가 막음", requests=SOME, status=_S.PLACE_FAILED, lock=_S.PLACE_FAILED.value, checks=("notice_sent",)
    ),
    "first_order": Row(
        text="첫 주문 하루", rounds=ON, orders=ONE, side="buy", status=_S.DONE, lock=FREE,
        checks=("rest_over_limit", "fills_and_cash_match", "evening_clean"),
    ),
    "approval_rejected": Row(text="거절한 날", lock=FREE, checks=("reason_told",)),
    "approval_none": Row(text="답이 없는 날", lock=FREE, checks=("reason_told",)),
    "approval_late": Row(text="늦은 답", lock=FREE, checks=("reason_told",)),
    "approval_paper_button": Row(text="모의의 단추를 누른 날", lock=FREE, checks=("reason_told",)),
    "approved_days": Row(
        text="승인한 날들", rounds=ON, orders=SOME, status=_S.DONE, lock=FREE, checks=("only_approved_days", "count_matches")
    ),
    "run_without_answer": Row(text="맡긴 날", rounds=ON, orders=SOME, status=_S.DONE, lock=FREE, checks=("not_asked",)),
    "run_changed_bundle": Row(text="바뀐 묶음은 다시 물음", rounds=ON, lock=FREE, checks=("asked_three_days",)),
    "run_ended": Row(text="허가가 끝난 다음 날", rounds=ON, requests=NOTHING, checks=("reason_told",)),
    "rollback": Row(text="앞 묶음으로 되돌림", rounds=ON, requests=NOTHING, checks=("ledger_and_pointer_match",)),
    "leave_at_night": Row(text="밤에 물러남", rounds=ON, orders=SOME, side="sell", lock=FREE, checks=("all_sold",)),
    "leave_by_day": Row(text="낮에 물러남", rounds=ON, orders=SOME, side="sell", lock=FREE, checks=("nothing_bought", "all_sold")),
    "halt_telegram": Row(text="회차 앞의 /halt", status=_S.HALTED, lock=FREE, checks=("both_accounts_halted",)),
    "halt_app": Row(text="회차 앞의 앱의 긴급 정지", status=_S.HALTED, lock=FREE, checks=("both_accounts_halted",)),
    "halt_one_unwritable": Row(text="한쪽 정지 파일을 쓸 수 없음", checks=("failed_account_named",)),
    "halt_during_run": Row(text="첫 주문 뒤의 /halt", rounds=ON, orders=ONE, checks=("rest_refused",)),
}
# 8.2.5: 3.1의 잘못. 두 바퀴 모두에서 본다.
_MISTAKES = {
    "no_permit": Row(text="키와 허가가 없음", rounds=BOTH, requests=NOTHING, checks=("keys_not_read",)),
    "paper_named_live": Row(text="모의 매매의 계좌 이름이 live", rounds=BOTH, checks=("paper_unchanged",)),
    "paper_store_with_live_keys": Row(text="모의의 저장 파일에 실전 이름의 키", rounds=BOTH, checks=("live_keys_not_used",)),
    "paper_targets": Row(
        text="실전에 모의의 목표", rounds=BOTH, requests=NOTHING, status=_S.WRONG_ACCOUNT, lock=_S.WRONG_ACCOUNT.value
    ),
    "paper_folder": Row(text="실전에 모의의 계좌 폴더", rounds=BOTH, checks=("refused", "paper_unchanged")),
    "ended_permit": Row(text="끝난 허가", rounds=BOTH, requests=NOTHING, checks=("refused",)),
    "other_release": Row(text="번호가 다른 허가", rounds=BOTH, requests=NOTHING, checks=("refused",)),
    "direct_not_approved": Row(text="승인 없이 바로 부름", rounds=BOTH, requests=NOTHING, status=_S.LIVE_REFUSED),
    "direct_twice": Row(text="같은 날 두 번 부름", rounds=BOTH, requests=NOTHING, status=_S.ALREADY_RAN),
    "direct_late": Row(text="늦은 시각에 부름", rounds=BOTH, requests=NOTHING, is_quiet_in_fault=True, status=_S.LIVE_REFUSED),
    "direct_holiday": Row(text="휴장일에 부름", rounds=BOTH, requests=NOTHING, status=_S.LIVE_REFUSED),
}
# 8.2.6: 7.3의 고장.
_KILLED = ("clear_needs_adopt", "no_order_after_restart")
_RECONCILED = {"requests": SOME, "status": _S.RECONCILE_STOPPED, "lock": _S.RECONCILE_STOPPED.value}
_FAULTS = {
    "order_rejected": Row(
        text="주문을 거절", rounds=ON, orders=ONE, status=_S.PLACE_FAILED, lock=_S.PLACE_FAILED.value, answers=("order_rejected",),
        checks=("no_order_next_day",),
    ),
    "order_cut": Row(
        text="주문을 받고 답 없이 끊음", rounds=ON, orders=ONE, status=_S.PLACE_FAILED, lock=_S.PLACE_FAILED.value,
        answers=("order_cut",), checks=("no_order_next_day", "unknown_order_seen"),
    ),
    "order_dead": Row(text="받자마자 거부 상태", rounds=ON, orders=SOME, lock=LOCKED, answers=("order_dead",)),
    "killed_after_look": Row(text="첫 조회 뒤에 죽임", requests=SOME, lock=RUNNING, checks=_KILLED),
    "killed_before_second": Row(text="둘째 주문 앞에서 죽임", rounds=ON, orders=ONE, lock=RUNNING, checks=_KILLED),
    "one_stock_more": Row(text="보유가 하나 많음", **_RECONCILED),
    "one_stock_less": Row(text="보유가 하나 적음", **_RECONCILED),
    "unknown_filled": Row(text="모르는 체결된 주문", **_RECONCILED),
    "unknown_canceled": Row(text="모르는 취소된 주문", **_RECONCILED),
    "unknown_amended": Row(text="앱에서 정정한 주문", **_RECONCILED),
    "broken_journal": Row(
        text="깨진 주문 기록", requests=NOTHING, is_quiet_in_fault=True, status=_S.JOURNAL_ERROR, lock=_S.JOURNAL_ERROR.value,
        checks=("clear_refused",),
    ),
    "other_account_keys": Row(
        text="다른 계좌의 키", requests=NOTHING, is_quiet_in_fault=True, status=_S.WRONG_ACCOUNT, lock=_S.WRONG_ACCOUNT.value
    ),
    "look_fails_after_run": Row(
        text="회차 뒤의 조회가 실패", rounds=ON, orders=SOME, lock=LOCKED, has_look_fault=True, checks=("unknown_order_seen",)
    ),
    "full_disk_before": Row(text="잠그기 앞에 디스크가 참", requests=NOTHING, is_quiet_in_fault=True, checks=("refused",)),
    "full_disk_during": Row(text="회차 도중에 디스크가 참", rounds=ON, orders=ANY, requests=SOME, lock=LOCKED, checks=("no_order_next_day",)),
    "stop_file_broken": Row(text="깨진 stopped.json", lock=UNREADABLE),
    "stop_file_link": Row(text="링크인 stopped.json", lock=UNREADABLE, checks=("link_target_unchanged",)),
    "stop_file_writable": Row(text="남이 쓸 수 있는 stopped.json", lock=UNREADABLE),
    "lock_not_removed": Row(text="탈 없이 끝났는데 잠금을 못 지움", requests=SOME, lock=RUNNING, checks=("no_order_next_day", "reason_told")),
    "app_order_after_clear": Row(text="풀었다가 fills가 다시 잠금", lock=LOCKED, checks=("cleared_before_fills",)),
    "fills_recover": Row(
        text="저녁의 체결 조회가 뒤에 됨", requests=SOME, lock=FREE, has_look_fault=True, checks=("locked_until_read",)
    ),
    "fills_over": Row(text="체결이 주문보다 많음", rounds=ON, orders=SOME, lock=LOCKED, answers=("fills_over",), checks=("stays_locked",)),
    "second_page_cut": Row(text="둘째 쪽이 끊김", status=_S.BROKER_ERROR, answers=("page_cut",)),
    "missing_field": Row(text="답의 칸이 빠짐", status=_S.BROKER_ERROR, answers=("missing_field",)),
    "free_halt": _no_lock("긴급 정지는 잠그지 않음", _S.HALTED),
    "free_switch": _no_lock("꺼진 스위치는 잠그지 않음", _S.AUTO_OFF),
    "free_permit": _no_lock("허가의 거절은 잠그지 않음", requests=NOTHING, is_quiet_in_fault=True),
    "free_approval": _no_lock("승인의 거절은 잠그지 않음"),
    "free_trading_day": _no_lock("휴장일은 잠그지 않음", requests=NOTHING, is_quiet_in_fault=True),
    "free_limits": _no_lock("한도의 거절은 잠그지 않음"),
    "free_look": _no_lock("주문 앞의 조회 실패는 잠그지 않음", _S.BROKER_ERROR, requests=SOME, has_look_fault=True),
    "free_bundle": _no_lock("묶음이 장부와 다른 것은 잠그지 않음"),
    "locked_look": Row(text="잠긴 채로 조회", requests=SOME, lock=LOCKED, checks=("done",)),
    "locked_trial": Row(text="잠긴 채로 시험 회차", requests=SOME, lock=LOCKED, checks=("list_says_not_ordered",)),
    "locked_order": Row(text="잠긴 채로 주문", requests=NOTHING, status=_S.LIVE_REFUSED, lock=LOCKED),
}
# 8.2.6의 끝: 7.3의 1~7을 사람이 하는 차례.
_PERSON = {
    "person_1_halt": _person("멈춤"),
    "person_2_compare": _person("증권사의 화면과 견줌", "difference_found"),
    "person_3_keys": _person("앱키를 없앰", "every_request_refused", answers=("token_refused",)),
    "person_4_copy": _person("기록 폴더의 사본"),
    "person_5_decide": _person("보유를 둘지 정함"),
    "person_6_test": _person("같은 고장의 단위 시험", "unit_test_exists"),
    "person_7_open": _person("adopt, fills, clear, 정지 풀기", "no_order_before_the_end", lock=FREE),
}
# 8.2.3: 막을 하나씩 어긋나게 함. 앞의 셋은 스위치를 켜는 파일의 것이라 나에서만 본다.
_BARRIERS = {
    "barrier_1_file": _barrier("켜는 파일이 연습 밖에 있음", ON),
    "barrier_2_mark": _barrier("켜는 파일을 다른 컨테이너에 붙임", ON),
    "barrier_3_release": _barrier("진짜 번호의 허가를 붙임", ON),
    "barrier_4_key": _barrier("남의 열쇠로 잠근 저장 파일"),
    "barrier_5_mounts": _barrier("뿌리 밖의 것을 붙임"),
    "barrier_6_network": _barrier("나가는 길, 이름, 인증서"),
    "barrier_7_real_side": _barrier("진짜 쪽에 붙은 연습의 것"),
}
# 표의 모든 줄. 이름은 연습을 돌리는 쪽과의 약속이다.
# @doc: knowledge/semantic/design/EngineLive.md#829-연습의-판정과-도구의-코드
ROWS: Mapping[str, Row] = MappingProxyType({**_STEPS, **_MISTAKES, **_FAULTS, **_PERSON, **_BARRIERS})
# 상자 밖의 단위 시험으로만 보는 것. 기록에는 늘 "보지 않음"이다.
# @doc: knowledge/semantic/design/EngineLive.md#829-연습의-판정과-도구의-코드
NOT_SEEN_ROWS = ("order_differs_from_decision", "paper_name_live_broker", "unexpected_error")


def rows_of(round_: Round) -> Mapping[str, Row]:
    """그 바퀴에서 돌려야 하는 줄들.

    @doc: knowledge/semantic/design/EngineLive.md#829-연습의-판정과-도구의-코드
    """
    return {name: row for name, row in ROWS.items() if round_ in row.rounds}
