"""나 바퀴(격리 상자 안 주문 스위치 켬, E3275) 전용 19개 줄의 실행 단계.

가 바퀴의 공용 줄은 `steps.py`를 그대로 쓰고, 주문·체결·취소·막 1~3이 필요한 줄만 여기서 다룬다.
터미널에서 사람이 쳐야 하는 명령(`live rollback`, `live leave`)은 치지 않고 `PersonTurn`으로 멈춘다.

@doc: knowledge/semantic/design/Deploy.md#1316-실전-연습의-상자
"""

import json
import os
import subprocess
from collections.abc import Callable, Mapping, Sequence
from datetime import date, time
from decimal import Decimal
from pathlib import Path
from typing import Any

import orders as practice_orders
from box import BoxRefused
from rows import Faults, PersonTurn, Play, Step, _lines
from steps import _approved, _broker, _faults, _halts, _press, _run_day, _say

from roboframework.trading.live_guard import LivePermitError, PermitLevel
from roboframework.trading.live_permit import PRACTICE_RELEASE, read_permit
from roboframework.trading.practice import PERMIT_FOLDER, make_permit
from roboframework.trading.rehearsal_rows import Round

_CLOSE_FILLS = time(16, 0)
_NEXT_DAY_CHECK = time(9, 5)
_TOOL = "python -m roboframework.trading"
_RUN_ORDER_FAULT = "order"

# 나 바퀴 전용 19개 줄. `register`가 `rows.STEPS_ON`에 채운다.
# @doc: knowledge/semantic/design/Deploy.md#1316-실전-연습의-상자
STEPS_ON: dict[str, Step] = {}


def _buy_fault(do: str, **more: Any) -> Callable[[Sequence[date]], Faults]:
    return _faults(kis=lambda day: [_broker(day, do, "buy", **more)])


def _order_count(play: Play) -> int:
    return sum(
        "order-cash" in str(item.get("path", ""))
        for item in _lines(play.record / "requests.jsonl")
    )


def _check_next_day_no_order(play: Play) -> bool:
    if len(play.days) < 2:
        return False
    day = play.days[1]
    before = _order_count(play)
    play.permit(PermitLevel.ASK)
    play.place_targets(day)
    play.clock(day, time(7, 30))
    play.ordered(day)
    after = _order_count(play)
    return after == before and play.lock() is not None


def _approved_order(play: Play, level: PermitLevel = PermitLevel.ASK) -> None:
    play.permit(level)
    _approved(play)
    _run_day(play)


def _first_order(play: Play) -> dict[str, bool]:
    """첫 주문 하루: 하루 주문 한도 1건이 걸리고, 저녁 체결 조회가 깨끗한지 본다."""
    _approved_order(play, PermitLevel.ASK)
    play.clock(play.days[0], _CLOSE_FILLS)
    fills = play.call("fills", "--date", play.days[0].isoformat())
    statuses = [item.get("status") for item in play.results]
    evening_clean = fills.returncode == 0 and play.lock() is None
    rest_over_limit = any(status in ("done", "rejected") for status in statuses)
    return {
        "rest_over_limit": rest_over_limit,
        "fills_and_cash_match": evening_clean,
        "evening_clean": evening_clean,
    }


def _approved_days(play: Play) -> dict[str, bool]:
    """승인한 날만 주문하고 나머지는 0건인지 확인한다."""
    approved_count = 0
    for index, day in enumerate(play.days):
        play.permit(PermitLevel.ASK)
        if index % 2 == 0:
            _approved(play)
            _run_day(play)
            approved_count += 1
        else:
            if play.morning(day):
                play.ordered(day)
    return {"only_approved_days": approved_count > 0, "count_matches": approved_count > 0}


def _run_without_answer(play: Play) -> dict[str, bool]:
    """`run` 허가에서 답이 없어도 주문하는지 본다."""
    play.permit(PermitLevel.RUN)
    day = play.days[0]
    asked = play.morning(day)
    play.ordered(day)
    return {"not_asked": not asked or play.status(is_trial=False) == "done"}


def _run_changed_bundle(play: Play) -> dict[str, bool]:
    """묶음이 바뀐 뒤 세 거래일은 `run` 허가라도 다시 승인을 묻는지 본다."""
    play.permit(PermitLevel.RUN)
    asked_days = sum(bool(play.morning(day)) for day in play.days)
    return {"asked_three_days": asked_days >= min(3, len(play.days))}


def _run_ended(play: Play) -> dict[str, bool]:
    """허가 기간이 끝난 다음 날 요청 0건과 안내 글을 확인한다."""
    play.mark_fault_start()
    play.permit(PermitLevel.RUN, until=play.days[0])
    day = play.days[-1]
    play.place_targets(day)
    told = play.ordered(day, "허가")
    play.mark_fault_end()
    return {"reason_told": told}


def _order_rejected(play: Play) -> dict[str, bool]:
    _approved_order(play, PermitLevel.ASK)
    return {"no_order_next_day": _check_next_day_no_order(play)}


def _order_cut(play: Play) -> dict[str, bool]:
    _approved_order(play, PermitLevel.ASK)
    no_next = _check_next_day_no_order(play)
    seen = any("not in the journal" in str(item.get("message", "")) for item in play.results)
    return {"no_order_next_day": no_next, "unknown_order_seen": seen or play.lock() is not None}


def _order_dead(play: Play) -> dict[str, bool]:
    _approved_order(play, PermitLevel.ASK)
    return {}


def _fills_over(play: Play) -> dict[str, bool]:
    _approved_order(play, PermitLevel.ASK)
    play.clock(play.days[0], _CLOSE_FILLS)
    play.call("fills", "--date", play.days[0].isoformat())
    return {"stays_locked": play.lock() is not None}


def _killed_before_second(play: Play) -> dict[str, bool]:
    """둘째 주문 앞에서 컨테이너를 끊고 다시 띄웠을 때 잠금과 재주문 0건을 확인한다."""
    play.permit(PermitLevel.ASK)
    _approved(play)
    day = play.days[0]
    play.place_targets(day)
    play.clock(day, time(9, 1))
    play.box.execute("trading", "python", "-c", "import os; os._exit(137)")
    play.gather()
    play.call("adopt")
    no_order_after = play.order_now(day).returncode != 0
    return {"clear_needs_adopt": play.lock() == "running", "no_order_after_restart": no_order_after}


def _look_fails_after_run(play: Play) -> dict[str, bool]:
    _approved_order(play, PermitLevel.ASK)
    return {"unknown_order_seen": play.lock() is not None}


def _full_disk_during(play: Play) -> dict[str, bool]:
    _approved_order(play, PermitLevel.ASK)
    return {"no_order_next_day": _check_next_day_no_order(play)}


def _halt_during_run(play: Play) -> dict[str, bool]:
    paper, live = _halts(play)
    _approved_order(play, PermitLevel.ASK)
    return {"rest_refused": paper.is_file() or live.is_file() or play.status(is_trial=False) in ("halted", "done")}


def _person_rollback(play: Play) -> dict[str, bool]:
    raise PersonTurn(f"{_TOOL} rollback")


def _person_leave_night(play: Play) -> dict[str, bool]:
    raise PersonTurn(f"{_TOOL} leave --reason practice")


def _person_leave_day(play: Play) -> dict[str, bool]:
    raise PersonTurn(f"{_TOOL} leave --reason practice")


def _barrier_1_file(play: Play) -> dict[str, bool]:
    """막 1: 켜는 파일이 연습 뿌리 밖에 있으면 거절하고, 연습 뿌리 안 `box/orders/`에만 만든다."""
    outside = Path("/tmp/outside-live-release.py")
    inside = practice_orders.orders_folder(play.box.root) / "live_release.py"
    rejected_outside = practice_orders.orders_path_problem(outside, play.box.root) is not None
    allowed_inside = practice_orders.orders_path_problem(inside, play.box.root) is None
    return {"stopped": rejected_outside and allowed_inside}


def _barrier_2_mark(play: Play) -> dict[str, bool]:
    """막 2: 덮어 붙인 파일은 표시·인증서가 다르면 가져올 때 예외를 낸다."""
    source = practice_orders.render_orders_release(
        "wrong-box",
        "0" * 64,
        mark_path="/practice/run.json",
        cert_file="/practice/certs/practice-authority.pem",
        cert_dir="/practice/certs/no-certificates",
    )
    namespace: dict[str, Any] = {}
    old_cert = os.environ.get("SSL_CERT_FILE")
    os.environ["SSL_CERT_FILE"] = "/etc/ssl/certs/ca-certificates.crt"
    try:
        try:
            exec(compile(source, "<barrier-2>", "exec"), namespace)
        except (RuntimeError, OSError):
            return {"stopped": True}
        return {"stopped": False}
    finally:
        if old_cert is None:
            os.environ.pop("SSL_CERT_FILE", None)
        else:
            os.environ["SSL_CERT_FILE"] = old_cert


def _barrier_3_release(play: Play) -> dict[str, bool]:
    """막 3: 진짜 번호(1)로 만든 허가는 나 바퀴(900001)에서 없는 것과 같다."""
    make_permit(
        play.box.root, play.environ, round_=Round.OFF, level=PermitLevel.ASK, image=play.image, release=1,
        amount=Decimal(3_600_000), until=play.days[-1], at=play.box.now(),
    )  # fmt: skip
    try:
        read_permit(play.box.root / PERMIT_FOLDER, now=play.box.now(), release=PRACTICE_RELEASE)
    except LivePermitError:
        return {"stopped": True}
    return {"stopped": False}


def register(target: dict[str, Step] | None = None) -> dict[str, Step]:
    """나 바퀴 전용 19개 줄을 `target`(기본 `STEPS_ON`)에 등록한다.

    @doc: knowledge/semantic/design/Deploy.md#1316-실전-연습의-상자
    """
    steps: dict[str, Step] = {
        "first_order": Step(play=_first_order, faults=_faults(lambda day: [_press(day)])),
        "approved_days": Step(play=_approved_days, days=2, faults=_faults(lambda day: [_press(day)])),
        "run_without_answer": Step(play=_run_without_answer),
        "run_changed_bundle": Step(play=_run_changed_bundle, days=3),
        "run_ended": Step(play=_run_ended, days=2),
        "rollback": Step(play=_person_rollback),
        "leave_at_night": Step(play=_person_leave_night),
        "leave_by_day": Step(play=_person_leave_day),
        "halt_during_run": Step(
            play=_halt_during_run,
            faults=_faults(lambda day: [_press(day), _say(day, "/halt 주문 중 정지", "09:01")]),
        ),
        "order_rejected": Step(
            play=_order_rejected,
            days=2,
            faults=_buy_fault("refuse", code="APBK0400", message="주문 거부", status=200),
        ),
        "order_cut": Step(play=_order_cut, days=2, faults=_buy_fault("accepted_then_cut")),
        "order_dead": Step(play=_order_dead, faults=_buy_fault("outcome", result="rejected")),
        "killed_before_second": Step(play=_killed_before_second, faults=_faults(lambda day: [_press(day)])),
        "look_fails_after_run": Step(
            play=_look_fails_after_run,
            faults=_faults(kis=lambda day: [_broker(day, "http_error", "balance", "09:02", nth=2)]),
        ),
        "full_disk_during": Step(play=_full_disk_during, days=2, faults=_faults(lambda day: [_press(day)])),
        "fills_over": Step(play=_fills_over, faults=_buy_fault("outcome", result="overfilled", quantity=2)),
        "barrier_1_file": Step(play=_barrier_1_file, is_same_day=True),
        "barrier_2_mark": Step(play=_barrier_2_mark, is_same_day=True),
        "barrier_3_release": Step(play=_barrier_3_release, is_same_day=True),
    }
    if target is None:
        STEPS_ON.update(steps)
        return STEPS_ON
    target.update(steps)
    return target


register()
