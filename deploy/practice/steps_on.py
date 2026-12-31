"""나 바퀴(격리 상자 안 주문 스위치 켬, E3275) 전용 19개 줄의 실행 단계.

가 바퀴의 공용 줄은 `steps.py`를 그대로 쓰고, 주문·체결·취소·막 1~3이 필요한 줄만 여기서 다룬다.
터미널에서 사람이 쳐야 하는 명령(`live rollback`, `live leave`)은 치지 않고 `PersonTurn`으로 멈춘다.

@doc: knowledge/semantic/design/Deploy.md#1316-실전-연습의-상자
"""

import json
import os
import re
import subprocess
from collections.abc import Callable, Mapping, Sequence
from datetime import date, datetime, time
from decimal import Decimal
from pathlib import Path
from typing import Any

import orders as practice_orders
from box import SEOUL, BoxRefused
from rows import Faults, PersonTurn, Play, Step, _lines
from steps import _approved, _broker, _faults, _halts, _press, _run_day, _say

from roboframework.trading.journal import OrderJournal
from roboframework.trading.live_guard import LivePermitError, PermitLevel
from roboframework.trading.live_permit import PRACTICE_RELEASE, read_permit
from roboframework.trading.practice import PERMIT_FOLDER, make_permit
from roboframework.trading.rehearsal_rows import Round

_CLOSE_FILLS = time(16, 0)
_NEXT_DAY_CHECK = time(9, 5)
_TOOL = "python -m roboframework.trading"
_RUN_ORDER_FAULT = "order"
_FULL_DISK_DURING = """set -u
cp -a /seed /small/account
avail=$(df -Pk /small | awk 'NR==2 {print $4}')
leave=4
if [ "$avail" -gt "$leave" ]; then
  dd if=/dev/zero of=/small/fill bs=1024 count=$((avail - leave)) 2>/dev/null || true
fi
df -k /small | tail -1
python -m roboframework.trading run --targets "$1"
echo "RUN $?"
ls -l /small/account/stopped.json 2>&1
cat /small/account/stopped.json 2>&1
echo
python -m roboframework.trading run --targets "$1"
echo "SECOND $?"
"""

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
    """첫날만 승인하고 둘째 날은 답하지 않는다. 첫날만 주문하고 엔진의 승인일 수도 1일인지 본다."""
    day0, day1 = play.days[0], play.days[1]
    play.permit(PermitLevel.ASK)
    _approved(play)
    _run_day(play)
    orders_day0 = _order_count(play)
    play.permit(PermitLevel.ASK)
    asked_day1 = play.morning(day1)
    play.ordered(day1)
    orders_day1 = _order_count(play)
    probe = play.box.execute(
        "trading",
        "python",
        "-c",
        (
            "import os; from datetime import datetime; "
            "from roboframework.trading.accounts import AccountPaths; "
            "from roboframework.trading.live_days import approved_days; "
            f"now = datetime.fromisoformat({play.box.now().isoformat()!r}); "
            "found = approved_days(AccountPaths.from_env(os.environ), os.environ, now); "
            "print(len(found.releases), sorted(d.isoformat() for d in found.releases))"
        ),
    )
    counted = probe.stdout.strip()
    play.notes.append(f"orders day0={orders_day0} day1={orders_day1} asked_day1={asked_day1} approved_days={counted}")
    return {
        "only_approved_days": orders_day0 > 0 and orders_day1 == orders_day0 and asked_day1,
        "count_matches": counted.startswith("1 "),
    }


def _run_without_answer(play: Play) -> dict[str, bool]:
    """묶음 넷째 거래일의 `run` 허가에서 서비스가 묻는지와 엔진이 답 없이 주문하는지 본다."""
    day = play.days[-1]
    play.permit(PermitLevel.RUN)
    service_asked = play.morning(day)
    before = _order_count(play)
    play.clock(day, time(9, 1))
    done = play.order_now(day)
    after = _order_count(play)
    play.notes.append(
        f"day={day} service_asked={service_asked} order_now_rc={done.returncode} orders_added={after - before}"
    )
    return {"not_asked": (not service_asked) and done.returncode == 0 and after > before}


def _run_changed_bundle(play: Play) -> dict[str, bool]:
    """묶음이 바뀐 뒤 세 거래일은 `run` 허가라도 다시 승인을 묻고 답 없으면 주문하지 않는지 본다."""
    play.permit(PermitLevel.RUN)
    asked_days = 0
    for day in play.days:
        asked = play.morning(day)
        asked_days += int(asked)
        play.ordered(day)
    orders = _order_count(play)
    play.notes.append(f"asked_days={asked_days} of {len(play.days)}, orders={orders}")
    return {"asked_three_days": asked_days == len(play.days) and orders == 0}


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
    """첫 주문을 보낸 뒤 답을 기다릴 때(둘째 주문 앞) 매매 컨테이너를 죽이고 재시작 뒤 잠금·재주문 0건을 본다."""
    day = play.days[0]
    play.permit(PermitLevel.ASK)
    _approved(play)
    ledger = play.record / "requests.jsonl"
    before = len(_lines(ledger))
    container = play.box.container("trading")
    play.clock(day, time(9, 1))
    play.box.wait(
        lambda: any(
            "order-cash" in str(line.get("path", "")) and line.get("answer") == "late"
            for line in _lines(ledger)[before:]
        ),
        "첫 주문 요청이 가짜 증권사에 닿지 않았다",
    )
    play.notes.append(f"죽일 때 돌던 것: {play.box.busy()}")
    play.box.docker("kill", container)
    lock_after_kill = play.lock()
    play.notes.append(f"죽인 뒤의 잠금: {lock_after_kill}")
    play.box.docker("start", container)
    play.box.wait(
        lambda: (play.state(day).get("order") or {}).get("status") in ("done", "skipped"),
        "다시 켠 뒤 그날이 끝나지 않았다",
        180,
    )
    clear = play.call("live", "clear", "--reason", "practice")
    unfinished = bool(OrderJournal(play.box.account.folder).view().unfinished)
    before_retry = _order_count(play)
    retry = play.order_now(day)
    after_retry = _order_count(play)
    retry_status = play.status(is_trial=False)
    play.notes.append(
        f"unfinished={unfinished} clear_rc={clear.returncode} retry_rc={retry.returncode} "
        f"retry_status={retry_status} orders_total={after_retry} added={after_retry - before_retry}"
    )
    return {
        "clear_needs_adopt": lock_after_kill == "running" and unfinished and clear.returncode != 0,
        "no_order_after_restart": after_retry == before_retry and retry_status in ("already_ran", "live_refused"),
    }


def _look_fails_after_run(play: Play) -> dict[str, bool]:
    _approved_order(play, PermitLevel.ASK)
    stopped = [str(item.get("stopped") or "") for item in play.results]
    play.notes.append(f"stopped={stopped} lock={play.lock()}")
    seen = any("unknown" in text for text in stopped)
    return {"unknown_order_seen": seen and play.lock() is not None}


def _full_disk_during(play: Play) -> dict[str, bool]:
    """승인한 날 계좌 폴더를 작은 tmpfs에 옮겨 여유를 몇 KB만 남기고 회차를 돌려 디스크 가득 참 뒤 잠금·재주문 거절을 본다."""
    day = play.days[0]
    _approved(play)
    container = play.box.container("trading")
    play.box.docker("stop", "--timeout", "20", container)
    play.box.set_clock(datetime.combine(day, time(9, 1), tzinfo=SEOUL))
    overlay = play.box.inner / "full-disk-during.yaml"
    account = play.box.account.folder
    small = {"type": "tmpfs", "target": "/small", "tmpfs": {"size": 2_000_000, "mode": 0o1777}}
    seed = {"type": "bind", "source": str(account), "target": "/seed", "read_only": True}
    volumes: list[dict[str, Any]] = [small, seed]
    if play.box._orders_overlay is not None:
        text = play.box._orders_overlay.read_text(encoding="utf-8")
        source = re.search(r"^\s*source:\s*(\S+)\s*$", text, re.MULTILINE)
        target = re.search(r"^\s*target:\s*(\S+)\s*$", text, re.MULTILINE)
        if source is None or target is None:
            raise BoxRefused("나 바퀴 orders 오버레이에서 source/target을 읽지 못했다")
        volumes.append(
            {
                "type": "bind",
                "source": source[1],
                "target": target[1],
                "read_only": True,
                "bind": {"create_host_path": False},
            }
        )
    overlay.write_text(json.dumps({"services": {"trading": {"volumes": volumes}}}), encoding="utf-8")
    before_orders = _order_count(play)
    done = play.box.once(
        "trading", "sh", "-c", _FULL_DISK_DURING, "sh", f"/targets/{day}.json",
        overlay=overlay, options=("--env", "ROBOFRAMEWORK_TRADING_DIR=/small/account"),
    )  # fmt: skip
    after_orders = _order_count(play)
    said = done.stdout + done.stderr
    play.notes.append(f"orders_before={before_orders} orders_after={after_orders} | " + said[-1400:])

    first_code = re.search(r"^RUN (\d+)", said, re.MULTILINE)
    second_code = re.search(r"^SECOND (\d+)", said, re.MULTILINE)
    has_enospc = "No space left on device" in said
    has_lock = "stopped.json" in said and "No such file" not in said
    play.box.set_clock(datetime.combine(day, time(23), tzinfo=SEOUL))
    play.box.docker("start", container)
    return {
        "no_order_next_day": (
            first_code is not None and first_code[1] != "0"
            and second_code is not None and second_code[1] != "0"
            and has_enospc and has_lock
        )
    }


def _halt_during_run(play: Play) -> dict[str, bool]:
    paper, live = _halts(play)
    day = play.days[0]
    play.permit(PermitLevel.ASK)
    _approved(play)
    ledger = play.record / "requests.jsonl"
    before = len(_lines(ledger))
    play.clock(day, time(9, 1))
    play.box.wait(
        lambda: any(
            "order-cash" in str(line.get("path", "")) and line.get("answer") == "late"
            for line in _lines(ledger)[before:]
        ),
        "첫 주문 요청이 가짜 증권사에 닿지 않았다",
    )
    # 첫 주문 답을 기다리는 동안 시계를 09:02로 밀어 /halt 주문 중 정지를 봇이 받게 한다.
    play.box.set_clock(datetime.combine(day, time(9, 2), tzinfo=SEOUL))
    play.box.wait(
        lambda: (play.state(day).get("order") or {}).get("status") in ("done", "skipped"),
        "정지 뒤 주문 단계가 끝나지 않았다",
        180,
    )
    play.gather()
    orders = _order_count(play)
    status = play.status(is_trial=False)
    play.notes.append(f"status={status} orders={orders} paper_halt={paper.is_file()} live_halt={live.is_file()}")
    return {"rest_refused": status == "halted" and orders == 1 and paper.is_file() and live.is_file()}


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
        "run_without_answer": Step(play=_run_without_answer, days=4),
        "run_changed_bundle": Step(play=_run_changed_bundle, days=3),
        "run_ended": Step(play=_run_ended, days=2),
        "rollback": Step(play=_person_rollback),
        "leave_at_night": Step(play=_person_leave_night),
        "leave_by_day": Step(play=_person_leave_day),
        "halt_during_run": Step(
            play=_halt_during_run,
            faults=_faults(
                lambda day: [_press(day), _say(day, "/halt 주문 중 정지", "09:02")],
                lambda day: [
                    {
                        "name": f"{day}-late-first-buy-halt",
                        "when": {"call": "buy", "date": day.isoformat(), "not_before": "09:00", "nth": 1, "times": 1},
                        "do": "late",
                        "seconds": 20,
                    }
                ],
            ),
        ),
        "order_rejected": Step(
            play=_order_rejected,
            days=2,
            faults=_buy_fault("refuse", code="APBK0400", message="주문 거부", status=200),
        ),
        "order_cut": Step(play=_order_cut, days=2, faults=_buy_fault("accepted_then_cut")),
        "order_dead": Step(play=_order_dead, faults=_buy_fault("outcome", result="rejected")),
        "killed_before_second": Step(
            play=_killed_before_second,
            faults=_faults(
                lambda day: [_press(day)],
                lambda day: [
                    {
                        "name": f"{day}-late-first-buy-kill",
                        "when": {"call": "buy", "date": day.isoformat(), "not_before": "09:00", "nth": 1, "times": 1},
                        "do": "late",
                        "seconds": 30,
                    }
                ],
            ),
        ),
        "look_fails_after_run": Step(
            play=_look_fails_after_run,
            faults=_faults(
                kis=lambda day: [
                    {
                        "name": f"{day}-look-fails-after-run",
                        "when": {
                            "call": "balance",
                            "date": day.isoformat(),
                            "not_before": "09:00",
                            "times": 1,
                            "after": {"call": "order", "count": 1},
                        },
                        "do": "http_error",
                    }
                ]
            ),
        ),
        "full_disk_during": Step(play=_full_disk_during, faults=_faults(lambda day: [_press(day)])),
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
