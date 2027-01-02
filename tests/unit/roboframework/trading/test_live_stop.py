"""실전이 스스로 잠그기와 `live clear`의 단위 테스트. 증권사는 가짜이고 폴더는 지어낸 것이다.

@doc: knowledge/semantic/design/EngineLive.md#73-이상이-났을-때
"""

import json
import os
from dataclasses import replace
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest

from roboframework.broker import AccountMode, BrokerClient, OrderFillSummary, OrderStatus
from roboframework.trading import OrderJournal
from roboframework.trading.fills import WrongAccountError, _overfilled
from roboframework.trading.live_guard import LivePermitError
from roboframework.trading.live_stop import LiveStop

OPEN = datetime.fromisoformat("2026-12-24T09:00:00+09:00")
EVENING = OPEN + timedelta(hours=9)
NEXT = datetime.fromisoformat("2026-12-28T09:00:00+09:00")


@pytest.fixture
def live(make_world, targets, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """받아들이기를 마친 실전 계좌, 승인이 필요 없는 허가, 사람이 앉은 터미널.

    @doc: knowledge/semantic/design/EngineTrading.md#11-테스트
    """
    world = make_world("live", "live", AccountMode.LIVE)
    world.begin()
    world.paths.account_file.write_text("{}", encoding="utf-8")
    world.env["ROBOFRAMEWORK_LIVE_LEDGER_DIR"] = str(tmp_path / "ledger")
    world.stop = LiveStop(world.paths)
    monkeypatch.setattr("roboframework.trading.terminal.is_terminal", lambda: True)

    def go(now: datetime = OPEN, *extra: str) -> int:
        day = world.file if now is OPEN else targets(account="live", day="2026-12-28")
        return world.run("run", "--targets", day, *extra, now=now)

    world.file = targets(account="live")
    world.go = go
    world.locked = lambda: json.loads(world.paths.live_stop_file.read_text(encoding="utf-8"))
    return world


def _refused_the_next_day(live) -> None:
    placed, reads = len(live.broker.placed), live.broker.reads
    assert live.go(NEXT) == 1
    assert "live trading is locked" in live.last()["message"] and live.last()["status"] == "live_refused"
    assert (len(live.broker.placed), live.broker.reads) == (placed, reads)


def test_a_run_without_trouble_leaves_no_lock(live) -> None:
    """탈 없는 회차는 주문하는 동안 잠겨 있다가 스스로 푼다. 체결 적기도 같다. 결과에 새 칸이 없다.

    @doc: knowledge/semantic/design/EngineLive.md#73-이상이-났을-때
    """
    seen = []
    live.broker.on_place = lambda request: seen.append(live.locked()["status"])
    assert live.go() == 0 and seen == ["running"] * len(live.broker.placed) and seen
    assert live.stop.refusal() is None and "stopped" not in live.last()
    assert live.run("fills", now=EVENING) == 0 and not live.paths.live_stop_file.exists()
    assert live.go() == 0  # 이미 돈 날


def _unknown_order(live) -> None:
    place = live.broker._place_order

    def with_another(request):
        order = place(request)
        _add_an_order_of_the_app(live)
        return order

    live.broker._place_order = with_another


def _add_an_order_of_the_app(live) -> None:
    ours = live.broker.day_orders[0]
    live.broker.day_orders.append(replace(ours, order=replace(ours.order, order_id=f"APP{len(live.broker.day_orders)}")))


def _rejected(live) -> None:
    place = live.broker._place_order
    live.broker._place_order = lambda request: replace(place(request), status=OrderStatus.REJECTED)


def _other_quantity(live) -> None:
    place = live.broker._place_order
    live.broker._place_order = lambda request: replace(place(request), request=replace(request, quantity=request.quantity + 1))


def _fails_after(name: str):
    def make(live) -> None:
        live.broker.on_place = lambda request: setattr(live.broker, name, True)

    return make


def _crash(live) -> None:
    def fail(request) -> None:
        raise RuntimeError("비밀 글")

    live.broker.on_place = fail


TROUBLES = {
    "place_failed": ("place_failed", lambda live: setattr(live.broker, "fail_place_at", 1)),
    "reconcile": ("reconcile_stopped", lambda live: live.broker.positions.clear()),
    "unknown_order": ("done", _unknown_order),
    "rejected": ("done", _rejected),
    "after_snapshot": ("done", _fails_after("fail_snapshot")),
    "after_orders": ("done", _fails_after("fail_day_orders")),
    "wrong_account": ("wrong_account", lambda live: setattr(live.live, "wrong_account", "other keys")),
    "journal": ("journal_error", lambda live: live.paths.journal_file.write_bytes(live.journal() + b"{")),
    "crash": ("crashed", _crash),
    "other_quantity": ("place_failed", _other_quantity),  # 증권사 연결이 받은 답을 거절한다
}


@pytest.mark.parametrize("name", list(TROUBLES))
def test_each_trouble_locks_until_a_person_clears(live, name: str, capsys) -> None:
    """7.3의 이상마다 잠그고, 까닭이 사라져도 다음 날의 회차가 증권사를 부르지 않는다. 첫 까닭이 남는다.

    @doc: knowledge/semantic/design/EngineLive.md#73-이상이-났을-때
    """
    status, make = TROUBLES[name]
    kept, place = live.journal(), live.broker._place_order
    make(live)
    if name == "crash":
        with pytest.raises(RuntimeError):
            live.go()
    else:
        assert live.go() == 1
        assert live.last()["status"] == status and live.last()["stopped"] and "live clear" in capsys.readouterr().out
    first = live.locked()
    assert first["status"] == status and "비밀 글" not in json.dumps(first, ensure_ascii=False)
    # 까닭을 모두 없앤다. 그래도 잠겨 있다.
    live.broker._place_order, live.broker.on_place, live.broker.fail_place_at = place, None, None
    live.broker.fail_snapshot = live.broker.fail_day_orders = False
    live.live.wrong_account = None
    if name == "journal":
        live.paths.journal_file.write_bytes(kept)
    _refused_the_next_day(live)
    assert live.locked() == first


def test_fewer_orders_than_approved_lock(live, monkeypatch) -> None:
    """다 냈다고 끝났는데 낸 주문이 판정을 지난 것과 다르면 잠근다.

    @doc: knowledge/semantic/design/EngineLive.md#73-이상이-났을-때
    """
    monkeypatch.setattr("roboframework.trading.runner.OrderRunner._place", lambda *args: None)
    assert live.go() == 1 and live.last()["status"] == "done" and "approved" in live.locked()["message"]


def test_an_order_rejected_in_day_orders_locks_after_the_run(live) -> None:
    """제출 응답은 정상인데 회차 뒤 get_day_orders에서 거부 상태로 내려온 주문도 즉시 잠근다.

    @doc: knowledge/semantic/design/EngineLive.md#73-이상이-났을-때
    """
    place = live.broker._place_order

    def accept_then_mark_rejected(request):
        order = place(request)
        live.broker.day_orders[-1] = replace(
            live.broker.day_orders[-1],
            order=replace(live.broker.day_orders[-1].order, status=OrderStatus.REJECTED),
        )
        return order

    live.broker._place_order = accept_then_mark_rejected
    assert live.go() == 1
    assert live.last()["status"] == "done" and "rejected by the broker" in live.last()["stopped"]
    assert live.locked()["status"] == "done"
    _refused_the_next_day(live)


def test_a_killed_run_stays_locked(live) -> None:
    """주문하다 갑자기 죽으면 적을 틈이 없어도 미리 건 잠금이 남는다. 다시 받아들이기 앞에는 풀지도 못한다.

    @doc: knowledge/semantic/design/EngineLive.md#73-이상이-났을-때
    """
    live.broker.on_place = lambda request: os._exit(9)
    child = os.fork()
    if child == 0:
        live.go()
        os._exit(0)
    assert os.waitstatus_to_exitcode(os.waitpid(child, 0)[1]) == 9
    assert live.locked()["status"] == "running" and "2026-12-24-daily" in live.stop.refusal()
    live.broker.on_place = None
    assert live.go() == 0 and live.broker.placed == []  # 그날의 한 번을 썼다. 잠금은 그대로다
    _refused_the_next_day(live)
    assert live.run("live", "clear", "--reason", "전원이 나감", now=NEXT) == 1 and live.stop.refusal() is not None
    assert live.run("adopt", now=NEXT) == 0
    assert live.run("live", "clear", "--reason", "전원이 나감", now=NEXT) == 0
    assert live.go(NEXT) == 0


def test_no_order_when_the_lock_cannot_be_written(live) -> None:
    """미리 잠그지 못하면 시작하지 않고, 까닭을 적지 못하거나 풀지 못하면 미리 건 잠금이 남는다.

    @doc: knowledge/semantic/design/EngineLive.md#73-이상이-났을-때
    """
    before = live.journal()
    live.paths.folder.chmod(0o500)
    try:
        with pytest.raises(OSError):  # 결과 파일도 쓰지 못한다
            live.go()
        assert live.broker.placed == [] and live.journal() == before
        live.paths.folder.chmod(0o700)
        live.broker.on_place = lambda request: live.paths.folder.chmod(0o500)
        with pytest.raises(OSError):
            live.go()
    finally:
        live.paths.folder.chmod(0o700)
    assert live.locked()["status"] == "running" and live.broker.placed
    _refused_the_next_day(live)


@pytest.mark.parametrize("content", [b"", b"{", b"{}", b"[]", b'{"status": "running"}', "folder", "link", "open"])
def test_a_lock_that_cannot_be_read_is_a_lock(live, content: bytes | str) -> None:
    """깨졌거나, 링크거나, 남이 쓸 수 있어도 잠긴 것이다. 사람은 풀 수 있다.

    @doc: knowledge/semantic/design/EngineLive.md#73-이상이-났을-때
    """
    path = live.paths.live_stop_file
    if content == "folder":
        path.mkdir()
    elif content == "link":
        path.symlink_to(path.parent / "missing")
    else:
        path.write_bytes(b"{}" if content == "open" else content)
        path.chmod(0o666 if content == "open" else 0o600)
    assert live.go() == 1 and live.broker.placed == [] and "live trading is locked" in live.last()["message"]
    if content != "folder":
        assert live.run("live", "clear", "--reason", "깨진 파일을 보았다") == 0 and live.go() == 0


@pytest.mark.parametrize("why", ["halted", "auto_off", "read", "bundle", "snapshot"])
def test_a_stop_by_a_person_or_a_rule_is_not_a_trouble(live, why: str) -> None:
    """정지, 꺼진 스위치, 허가의 거절, 장부와 다른 묶음, 주문 앞의 조회 실패는 주문이 나가지 않았고 다음 날 다시 보므로 잠그지 않는다.

    @doc: knowledge/semantic/design/EngineLive.md#73-이상이-났을-때
    """
    if why == "halted":
        (Path(live.env["ROBOFRAMEWORK_RISK_SETTINGS"]).parent / "HALT").touch()
    elif why == "auto_off":
        live.paths.auto_trading_file.unlink()
    elif why == "read":
        live.live.permit = None
    elif why == "bundle":
        live.live.wrong_targets = "the live ledger is unknown"
    else:
        live.broker.fail_snapshot = True
    assert live.go() != 0
    assert live.stop.refusal() is None and live.broker.placed == []


@pytest.mark.parametrize("halt", ["on", "unset", "gone"])
def test_a_halt_of_the_bot_is_seen_outside_the_container(live, halt: str, tmp_path, capsys) -> None:
    """한도 파일이 가리키는 자리가 비어 있어도 봇의 정지를 보고 멈춘다. 볼 자리를 모르면 모른다고 말하고, 켜진 것으로 보고 멈춘다.

    @doc: knowledge/semantic/design/EngineLive.md#34-허가와-실전-연결의-코드
    """
    halts = tmp_path / "halts"
    halts.mkdir()
    live.env["ROBOFRAMEWORK_LIVE_HALT_DIR"] = "" if halt == "unset" else str(halts)
    if halt == "on":
        (halts / "HALT").touch()
    elif halt == "gone":
        halts.rmdir()
    told = {"unset": "ROBOFRAMEWORK_LIVE_HALT_DIR", "gone": f"정지 파일이나 그 폴더를 볼 수 없다: {halts}"}.get(halt, "")
    assert live.run("status") == 0
    out = capsys.readouterr().out
    assert ("emergency halt: yes" in out) if halt == "on" else (f"emergency halt: unknown ({told}" in out)
    assert live.go() != 0 and live.broker.placed == [] and live.stop.refusal() is None
    last = live.last()
    assert last["status"] == "halted"
    assert last["message"] == "emergency halt is on" if halt == "on" else "볼 수 없어" in last["message"]
    assert "/" not in last["message"]  # 텔레그램으로 가는 글이다
    capsys.readouterr()
    live.stop.lock("x", "place_failed", "까닭", OPEN)
    assert live.run("live", "clear", "--reason", "봄") == 0
    assert ("긴급 정지가 켜져 있다" if halt == "on" else f"긴급 정지를 볼 수 없다: {told}") in capsys.readouterr().out


def test_a_dry_run_never_locks(live) -> None:
    """시험 회차는 이상을 말하지만 아무것도 쓰지 않는다.

    @doc: knowledge/semantic/design/EngineLive.md#73-이상이-났을-때
    """
    live.broker.positions.clear()
    assert live.go(OPEN, "--dry-run") == 1 and not live.paths.live_stop_file.exists()


def test_targets_of_another_account_lock(live, targets) -> None:
    """목표 파일이 다른 계좌의 것이면 잠근다.

    @doc: knowledge/semantic/design/EngineLive.md#73-이상이-났을-때
    """
    assert live.run("run", "--targets", targets(account="paper"), "--dry-run", now=OPEN) == 1
    assert live.stop.refusal() is None
    assert live.run("run", "--targets", targets(account="paper"), now=OPEN) == 1
    assert live.locked()["status"] == "wrong_account" and live.last()["stopped"]


@pytest.mark.parametrize("trouble", ["unknown", "missing", "journal", "account"])
def test_fills_with_trouble_lock(live, trouble: str, monkeypatch) -> None:
    """장 마감 뒤 체결 적기의 문제: 모르는 주문, 증권사에 없는 우리 주문, 깨진 기록, 다른 계좌의 키.

    @doc: knowledge/semantic/design/EngineLive.md#73-이상이-났을-때
    """
    assert live.go() == 0
    kept = live.journal()
    if trouble == "unknown":
        _add_an_order_of_the_app(live)
    elif trouble == "missing":
        live.broker.day_orders.pop()
    elif trouble == "journal":
        live.paths.journal_file.write_bytes(kept + b"{")
    else:
        monkeypatch.setattr("roboframework.trading.cli.LiveGuard.permit_refusal", lambda self, day: None)
        monkeypatch.setattr("roboframework.trading.cli.open_broker", _other_keys)
    assert live.run("fills", now=EVENING, own_broker=trouble != "account") == 1
    assert live.locked()["status"] == "fills"
    if trouble in ("unknown", "missing"):
        assert f"{trouble}_order" in live.locked()["message"]
    live.paths.journal_file.write_bytes(kept)
    live.broker.day_orders = live.broker.day_orders[: len(live.broker.placed)]
    assert live.stop.refusal() is not None
    _refused_the_next_day(live)


def _other_keys(*args: object) -> BrokerClient:
    raise WrongAccountError("the live order keys are not of the permitted account")


@pytest.mark.parametrize("what", ["fail_fills", "fail_day_orders"])
def test_fills_that_could_not_be_read_are_tried_again(live, what: str) -> None:
    """체결을 읽지 못한 동안은 잠겨 있고, 다시 해서 문제 없이 끝나면 풀린다. 다른 날의 것이 풀지는 못한다.

    @doc: knowledge/semantic/design/EngineLive.md#73-이상이-났을-때
    """
    assert live.go() == 0
    setattr(live.broker, what, True)
    assert live.run("fills", now=EVENING) == 1 and live.locked()["status"] == "running"
    _refused_the_next_day(live)
    setattr(live.broker, what, False)
    orders, live.broker.day_orders = live.broker.day_orders, []
    assert live.run("fills", "--date", "2026-12-23", now=EVENING) == 0 and live.stop.refusal() is not None
    live.broker.day_orders = orders
    assert live.run("fills", now=EVENING) == 0 and live.stop.refusal() is None


def test_fills_do_not_open_the_lock_of_the_run(live) -> None:
    """회차가 잠근 것은 그 뒤의 체결 적기가 탈 없이 끝나도 남고, 까닭도 그대로다.

    @doc: knowledge/semantic/design/EngineLive.md#73-이상이-났을-때
    """
    live.broker.fail_place_at = 1
    assert live.go() == 1
    first = live.locked()
    assert live.run("fills", now=EVENING) == 0 and live.locked() == first
    live.broker.day_orders.clear()
    live.broker.fail_fills = True
    assert live.run("fills", now=EVENING) == 1 and live.locked() == first


@pytest.mark.parametrize("trouble", ["unknown", "targets"])
def test_a_trouble_replaces_an_unfinished_mark(live, targets, trouble: str) -> None:
    """읽지 못한 24일의 `fills`가 남아 있어도 28일의 진짜 이상을 적고, 24일의 것을 다시 해도 풀리지 않는다.

    @doc: knowledge/semantic/design/EngineLive.md#73-이상이-났을-때
    """
    assert live.go() == 0
    live.broker.fail_fills = True
    assert live.run("fills", now=EVENING) == 1 and live.locked()["status"] == "running"
    live.broker.fail_fills = False
    kept = list(live.broker.day_orders)
    if trouble == "unknown":
        assert live.run("fills", now=NEXT) == 1 and "unknown_order" in live.locked()["message"]
    else:
        assert live.run("run", "--targets", targets(account="paper", day="2026-12-28"), now=NEXT) == 1
        assert live.locked()["status"] == "wrong_account"
    first = live.locked()
    assert "unfinished: fills-2026-12-24" in first["message"]
    live.broker.day_orders = kept
    assert live.run("fills", "--date", "2026-12-24", now=NEXT) == 0 and live.locked() == first
    _refused_the_next_day(live)


def test_two_unread_days_need_both(live) -> None:
    """읽지 못한 날이 둘이면 둘을 모두 다시 해야 풀린다. 다시 읽지 못해도 이름이 겹치지 않는다.

    @doc: knowledge/semantic/design/EngineLive.md#73-이상이-났을-때
    """
    assert live.go() == 0
    live.broker.fail_fills = True
    for now in (EVENING, NEXT, NEXT):
        assert live.run("fills", now=now) == 1
    assert live.locked()["run_id"] == "fills-2026-12-24 fills-2026-12-28" and live.locked()["at"] == EVENING.isoformat()
    live.broker.fail_fills = False
    assert live.run("fills", "--date", "2026-12-24", now=NEXT) == 0
    assert live.locked()["run_id"] == "fills-2026-12-28" and live.locked()["status"] == "running"
    _refused_the_next_day(live)
    live.broker.day_orders = []
    assert live.run("fills", now=NEXT) == 0 and live.stop.refusal() is None


def _too_many_fills(live) -> None:
    order = live.broker.day_orders[0].order
    live.broker.fill_summaries = [OrderFillSummary(
        order_id=order.order_id, instrument=order.request.instrument, side=order.request.side,
        filled_quantity=order.request.quantity + 1, average_price=Decimal(100), filled_amount=None, ordered_at=OPEN)]


@pytest.mark.parametrize("cut", ["killed", "orders"])
def test_an_overfill_written_by_an_unfinished_try_is_found(live, cut: str, monkeypatch) -> None:
    """앞의 시도가 `fill` 줄만 적고 끊겼어도 다시 한 `fills`가 넘친 체결을 찾아 잠근다.

    @doc: knowledge/semantic/design/EngineLive.md#73-이상이-났을-때
    """
    assert live.go() == 0
    _too_many_fills(live)
    if cut == "killed":
        with monkeypatch.context() as patch:
            patch.setattr("roboframework.trading.fills._overfilled", _killed)
            with pytest.raises(KeyboardInterrupt):
                live.run("fills", now=EVENING)
        assert live.locked()["status"] == "running" and b"filled_quantity" in live.journal()
    else:  # 찾은 문제는 나머지를 읽지 못했어도 적는다
        live.broker.fail_day_orders = True
        assert live.run("fills", now=EVENING) == 1 and "overfilled" in live.locked()["message"]
        live.broker.fail_day_orders = False
    assert live.run("fills", now=EVENING) == 1
    assert live.locked()["message"].count("overfilled") == 1
    _refused_the_next_day(live)


def _killed(*args: object) -> None:
    raise KeyboardInterrupt


def test_an_exact_fill_is_not_an_overfill(live) -> None:
    """주문한 만큼 체결된 것과, 다른 날의 같은 주문 번호는 넘친 것이 아니다.

    @doc: knowledge/semantic/design/EngineLive.md#73-이상이-났을-때
    """
    assert live.go() == 0
    _too_many_fills(live)
    (over,) = live.broker.fill_summaries
    live.broker.fill_summaries = [replace(over, filled_quantity=over.filled_quantity - 1)]
    for _ in range(2):
        assert live.run("fills", now=EVENING) == 0 and live.stop.refusal() is None
    assert _overfilled(OrderJournal(live.paths.folder).records(), NEXT.date()) == []


@pytest.mark.parametrize("why", ["trouble", "unread", "broken"])
def test_a_lock_leaves_reading_open(live, why: str, capsys) -> None:
    """잠겨 있어도 시험 회차, 체결 적기, 받아들이기는 증권사를 읽는다. 시험 회차는 까닭을 말하고, 어느 것도 이상을 풀지 않는다.

    @doc: knowledge/semantic/design/EngineLive.md#73-이상이-났을-때
    """
    if why == "broken":
        live.paths.live_stop_file.write_bytes(b"{")
        live.paths.live_stop_file.chmod(0o600)
    else:
        live.stop.lock("2026-12-24-daily", "running" if why == "unread" else "place_failed", "첫 까닭", OPEN)
    kept = live.paths.live_stop_file.read_bytes()
    reads = live.broker.reads
    capsys.readouterr()
    assert live.go(OPEN, "--dry-run") == 0 and live.broker.reads > reads
    shown = capsys.readouterr().out
    assert "live trading is locked" in shown and "no order goes out" in shown and "approved" in shown
    assert live.run("fills", now=EVENING) == 0
    assert live.run("adopt", now=EVENING) == 0
    assert live.paths.live_stop_file.read_bytes() == kept and live.broker.placed == []
    _refused_the_next_day(live)


def test_a_lock_made_while_placing_stops_the_rest(live) -> None:
    """도는 회차의 표가 이상이나 다른 일의 이름으로 바뀌면 남은 주문을 내지 않는다.

    @doc: knowledge/semantic/design/EngineLive.md#73-이상이-났을-때
    """
    live.broker.on_place = lambda request: LiveStop(live.paths).lock("x", "wrong_account", "다른 목표", OPEN)
    assert live.go() == 1 and len(live.broker.placed) == 1
    assert live.last()["status"] == "live_refused" and live.locked()["status"] == "wrong_account"


def test_only_the_run_that_made_the_mark_may_order(live) -> None:
    """표를 만든 회차만 주문한다. 죽은 회차가 남긴 표, 체결 적기의 표, 이름이 더해진 표로는 하지 못한다.

    @doc: knowledge/semantic/design/EngineLive.md#73-이상이-났을-때
    """
    stop, other = live.stop, LiveStop(live.paths)
    assert stop.order_refusal() is None
    assert stop.arm("2026-12-24-daily", OPEN, is_ordering=True) and stop.order_refusal() is None
    assert other.order_refusal() is not None
    assert other.arm("fills-2026-12-24", OPEN) and stop.order_refusal() is not None
    other.disarm("fills-2026-12-24")
    assert stop.order_refusal() is None
    stop.disarm("2026-12-24-daily")
    assert stop.arm("fills-2026-12-24", OPEN) and stop.order_refusal() is not None
    assert other.arm("fills-2026-12-24", OPEN, is_ordering=True) and other.order_refusal() is not None


def test_the_first_reason_stays(live) -> None:
    """이미 잠긴 뒤의 다른 이상은 까닭을 덮지 않고, 다른 일이 끝났다고 풀리지도 않는다.

    @doc: knowledge/semantic/design/EngineLive.md#73-이상이-났을-때
    """
    live.stop.lock("2026-12-24-daily", "place_failed", "첫 까닭", OPEN)
    first = live.locked()
    live.stop.lock("fills-2026-12-24", "fills", "뒤의 것", EVENING)
    assert live.stop.arm("fills-2026-12-24", EVENING) is False
    live.stop.disarm("fills-2026-12-24")
    live.stop.disarm("2026-12-24-daily")
    assert live.locked() == first


def test_clear_opens_only_the_lock(live, capsys) -> None:
    """정지, 스위치, 허가는 바이트까지 그대로이고, 무엇이 아직 막는지 말한다. 푼 까닭이 남는다. 다시 이상이 나면 다시 잠근다.

    @doc: knowledge/semantic/design/EngineLive.md#73-이상이-났을-때
    """
    live.broker.fail_place_at = 1
    assert live.go() == 1
    halt = Path(live.env["ROBOFRAMEWORK_RISK_SETTINGS"]).parent / "HALT"
    halt.write_text("까닭", encoding="utf-8")
    live.paths.auto_trading_file.unlink()
    first, before = live.locked(), live.journal()
    capsys.readouterr()
    assert live.run("status") == 0 and "live stop: live trading is locked" in capsys.readouterr().out
    assert live.run("live", "clear", "--reason", "주문 거절의 까닭을 고쳤다", now=EVENING) == 0
    shown = capsys.readouterr().out
    assert all(text in shown for text in ("긴급 정지가 켜져 있다", "스위치가 꺼져 있다", "쓸 수 있는 허가가 없다"))
    assert halt.read_text(encoding="utf-8") == "까닭" and not live.paths.auto_trading_file.exists() and live.journal() == before
    (line,) = live.paths.live_clears_file.read_text(encoding="utf-8").splitlines()
    assert json.loads(line) == {"at": EVENING.isoformat(), "reason": "주문 거절의 까닭을 고쳤다", "stopped": first}
    assert live.paths.live_clears_file.stat().st_mode & 0o777 == 0o600
    assert live.run("live", "clear", "--reason", "또") == 0 and "잠겨 있지 않다" in capsys.readouterr().out
    assert len(live.paths.live_clears_file.read_text(encoding="utf-8").splitlines()) == 1
    assert live.run("status") == 0 and "live stop: no" in capsys.readouterr().out


def test_clear_does_not_say_it_opened_a_lock_that_stays(live, capsys) -> None:
    """폴더를 남이 쓸 수 있으면 파일을 지워도 잠긴 것이므로 풀었다고 하지 않는다.

    @doc: knowledge/semantic/design/EngineLive.md#73-이상이-났을-때
    """
    live.broker.fail_place_at = 1
    assert live.go() == 1
    capsys.readouterr()
    live.paths.folder.chmod(0o770)
    try:
        assert live.run("live", "clear", "--reason", "고쳤다") == 1
        shown = "".join(capsys.readouterr())
        assert "잠금을 풀었다" not in shown and "locked" in shown and live.stop.refusal() is not None
    finally:
        live.paths.folder.chmod(0o700)


@pytest.mark.parametrize("why", ["terminal", "paper", "folder", "ledger", "reason", "empty", "journal", "locked", "record"])
def test_clear_refuses_without_making_anything(live, why: str, monkeypatch, tmp_path: Path) -> None:
    """터미널, 계좌, 폴더, 장부, 까닭, 기록 가운데 하나라도 없으면 풀지 않고 아무것도 만들지 않는다.

    @doc: knowledge/semantic/design/EngineLive.md#73-이상이-났을-때
    """
    live.broker.fail_place_at = 1
    assert live.go() == 1
    reason, lock = "고쳤다", OrderJournal(live.paths.folder).lock()
    if why == "terminal":
        monkeypatch.setattr("roboframework.trading.terminal.is_terminal", lambda: False)
    elif why == "paper":
        live.env["ROBOFRAMEWORK_ACCOUNT"] = "paper"
    elif why == "folder":
        live.env["ROBOFRAMEWORK_TRADING_DIR"] = str(tmp_path / "none")
    elif why == "ledger":
        del live.env["ROBOFRAMEWORK_LIVE_LEDGER_DIR"]
    elif why in ("reason", "empty"):
        reason = "가" * 201 if why == "reason" else " "
    elif why == "journal":
        live.paths.journal_file.write_bytes(live.journal() + b"{")
    elif why == "record":
        live.paths.live_clears_file.mkdir()
    else:
        lock.__enter__()
    before = sorted(tmp_path.rglob("*"))
    assert live.run("live", "clear", "--reason", reason) == 1
    if why == "locked":
        lock.__exit__(None, None, None)
    assert live.locked()["status"] == "place_failed" and sorted(tmp_path.rglob("*")) == before


def test_a_paper_account_never_locks(make_world, targets) -> None:
    """모의는 주문이 실패하거나 문제가 있어도 이 파일을 만들지 않고, 있어도 보지 않는다.

    @doc: knowledge/semantic/design/EngineLive.md#73-이상이-났을-때
    """
    world = make_world("paper")
    world.begin()
    world.broker.fail_place_at = 1
    assert world.run("run", "--targets", targets()) == 1 and "stopped" not in world.last()
    world.broker.fail_fills = True
    assert world.run("fills") == 1 and not world.paths.live_stop_file.exists()
    world.broker.fail_place_at = None
    world.paths.live_stop_file.write_text("{", encoding="utf-8")
    assert world.run("run", "--targets", targets(), "--name", "second") in (0, 3)


def test_a_live_run_in_the_folder_of_paper_writes_no_lock(make_world, targets) -> None:
    """실전으로 잘못 부른 모의의 폴더에는 아무것도 만들지 않는다.

    @doc: knowledge/semantic/design/EngineLive.md#73-이상이-났을-때
    """
    world = make_world("paper", "live", AccountMode.LIVE)
    stop = LiveStop(world.paths)
    stop.lock("2026-12-24-daily", "wrong_account", "x", OPEN)
    assert not world.paths.live_stop_file.exists()


def test_a_lock_that_cannot_be_removed_stays(live, monkeypatch) -> None:
    """탈 없이 끝났어도 지우지 못하면 잠긴 것으로 끝난다.

    @doc: knowledge/semantic/design/EngineLive.md#73-이상이-났을-때
    """

    def fail(self: LiveStop) -> None:
        raise LivePermitError("stopped.json cannot be removed: OSError")

    monkeypatch.setattr(LiveStop, "_remove", fail)
    assert live.go() == 1 and live.last()["status"] == "done" and "cannot be removed" in live.last()["stopped"]
    _refused_the_next_day(live)




@pytest.mark.parametrize("command", ["run", "fills"])
def test_a_wrong_account_waits_for_the_journal(live, monkeypatch, command: str) -> None:
    """회차 앞의 틀린 계좌는 다른 프로세스가 주문 기록의 잠금을 놓은 뒤에 적는다. 끝내 놓지 않으면 그대로라도 적는다.

    @doc: knowledge/semantic/design/EngineLive.md#73-이상이-났을-때
    """
    monkeypatch.setattr("roboframework.trading.cli.LiveGuard.permit_refusal", lambda self, day: None)
    monkeypatch.setattr("roboframework.trading.cli.open_broker", _other_keys)
    other = LiveStop(live.paths)
    held = OrderJournal(live.paths.folder).lock()
    held.__enter__()
    assert other.arm("other", OPEN)
    waited: list[bool] = []

    def pause(_: float) -> None:
        # 기다리는 동안에는 적지 않는다. 그 사이에 다른 회차가 탈 없이 끝나 자기 표를 지운다.
        waited.append(live.locked()["run_id"] == "other")
        other.disarm("other")
        held.__exit__(None, None, None)

    monkeypatch.setattr("roboframework.trading.live_stop.time.sleep", pause)
    words = ("run", "--targets", live.file) if command == "run" else ("fills",)
    assert live.run(*words, now=OPEN, own_broker=False) == 1 and waited == [True]
    assert live.locked()["status"] == ("wrong_account" if command == "run" else "fills")
    live.paths.live_stop_file.unlink()
    monkeypatch.setattr("roboframework.trading.live_stop.LOCK_WAIT_SECONDS", 0.0)
    with OrderJournal(live.paths.folder).lock():
        other.lock_waiting("x", "wrong_account", "다른 열쇠", OPEN)
    assert live.locked()["message"] == "다른 열쇠"


def test_a_run_that_ended_orders_no_more(live) -> None:
    """어떻게 끝나든, 남은 표를 자기 것으로 보고 주문을 잇지 않는다.

    @doc: knowledge/semantic/design/EngineLive.md#73-이상이-났을-때
    """
    stops: list[LiveStop] = []
    real = LiveStop.arm

    def arm(self: LiveStop, *args: object, **options: object) -> bool:
        stops.append(self)
        return real(self, *args, **options)

    def die(request: object) -> None:
        raise KeyboardInterrupt

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(LiveStop, "arm", arm)
        patch.setattr(LiveStop, "lock", lambda *_: (_ for _ in ()).throw(LivePermitError("the disk is full")))
        live.broker.on_place = die
        with pytest.raises(KeyboardInterrupt):
            live.go()
    # 까닭을 적지 못해 자기 표가 그대로 남았다.
    assert live.locked()["status"] == "running" and stops[0].order_refusal() is not None
