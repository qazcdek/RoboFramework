"""실전 계좌의 큰 현금 불일치 차단과 허용 범위 시험(`m7-us-market` `120eb58f` 보완).

@doc: knowledge/semantic/design/EngineTrading.md#53-현금의-견줌
"""

from datetime import UTC, datetime
from decimal import Decimal

import pytest

from roboframework.broker import AccountMode, AccountSnapshot, CashBalance
from roboframework.market import Currency
from roboframework.trading import IssueKind, RunStatus
from roboframework.trading.cash_check import LIVE_CASH_STOP_RATE, CashCheck, check_cash
from roboframework.trading.live_stop import LiveStop
from roboframework.trading.records import encode_snapshot

AT = datetime(2027, 3, 3, 0, 5, tzinfo=UTC)
OPEN = datetime.fromisoformat("2026-12-24T09:00:00+09:00")


def _snapshot(cash: int, *, mode: AccountMode = AccountMode.LIVE) -> AccountSnapshot:
    return AccountSnapshot(
        mode=mode,
        balances=[CashBalance(currency=Currency.KRW, cash=Decimal(cash), available=Decimal(cash))],
        positions=[],
        open_orders=[],
        taken_at=AT,
    )


def _live_world(make_world, targets, tmp_path, *, broker_cash: int):
    world = make_world("live", "live", AccountMode.LIVE)
    world.begin()
    world.paths.account_file.write_text("{}", encoding="utf-8")
    world.env["ROBOFRAMEWORK_LIVE_LEDGER_DIR"] = str(tmp_path / "ledger")
    world.stop = LiveStop(world.paths)
    world.file = targets(account="live")
    # world.begin()은 현금 9,000,000원으로 받아들인다.
    world.broker.cash = Decimal(broker_cash)
    return world


def test_cash_check_live_stop_threshold() -> None:
    """실전 현금 정지 기준은 `max(allowance, |recorded| * 5%)`다.

    @doc: knowledge/semantic/design/EngineTrading.md#53-현금의-견줌
    """
    assert LIVE_CASH_STOP_RATE == Decimal("0.05")
    base = [{"type": "adopted", "snapshot": encode_snapshot(_snapshot(3_000_000))}]
    low = check_cash(base, _snapshot(300_000))
    rich = check_cash(base, _snapshot(5_000_000))
    near = check_cash(base, _snapshot(2_950_000))
    exact_limit = check_cash(base, _snapshot(2_850_000))
    assert low.exceeds_live_stop and low.live_stop_allowance == Decimal(150_000)
    assert rich.exceeds_live_stop and rich.live_stop_allowance == Decimal(150_000)
    assert not near.exceeds_live_stop and near.text is not None
    assert not exact_limit.exceeds_live_stop
    assert not CashCheck(actual=Decimal(100), recorded=None, problem="missing").exceeds_live_stop


def test_live_equity_only_account_stops_on_unexpected_cash() -> None:
    """기록 현금이 0원인 계좌에 allowance를 넘는 현금이 나타나면 멈춘다.

    @doc: knowledge/semantic/design/EngineTrading.md#53-현금의-견줌
    """
    base = [{"type": "adopted", "snapshot": encode_snapshot(_snapshot(0))}]
    assert check_cash(base, _snapshot(2_000_000)).exceeds_live_stop
    assert not check_cash(base, _snapshot(500)).exceeds_live_stop


@pytest.mark.parametrize("broker_cash", [900_000, 15_000_000])
def test_live_run_stops_and_locks_on_large_cash_mismatch(make_world, targets, tmp_path, broker_cash: int) -> None:
    """실전 계좌의 큰 현금 불일치(`look_other`, `look_other_rich`)는 멈추고 잠근다.

    @doc: knowledge/semantic/design/EngineTrading.md#42-규칙
    """
    world = _live_world(make_world, targets, tmp_path, broker_cash=broker_cash)
    code = world.run("run", "--targets", world.file, now=OPEN)
    assert code != 0
    last = world.last()
    assert last["status"] == RunStatus.RECONCILE_STOPPED.value
    assert [issue["kind"] for issue in last["issues"]] == [IssueKind.CASH_MISMATCH.value]
    assert world.broker.placed == []
    assert world.stop.refusal() is not None


def test_live_run_allows_small_diff_and_recorded_transfer(make_world, targets, tmp_path, capsys) -> None:
    """작은 차이(`look_other_near`)와 기록된 입출금은 실전 현금 정지에 걸리지 않는다.

    @doc: knowledge/semantic/design/EngineTrading.md#53-현금의-견줌
    """
    world = _live_world(make_world, targets, tmp_path, broker_cash=8_850_000)
    assert world.run("run", "--targets", world.file, "--dry-run", now=OPEN) == 0
    out = capsys.readouterr().out
    assert "done (dry run)" in out
    assert world.broker.placed == []

    # 기록 현금의 5%(450,000원)를 넘는 입금도 transfer로 적으면 통과한다(계좌 한도 12,000,000원 안).
    world.broker.cash = Decimal(10_500_000)
    assert world.run("transfer", "--amount", "1500000", "--note", "입금", now=OPEN) == 0
    assert world.run("run", "--targets", world.file, "--dry-run", now=OPEN) == 0
    assert "done (dry run)" in capsys.readouterr().out


def test_live_run_fails_closed_when_cash_cannot_be_verified(make_world, targets, tmp_path) -> None:
    """깨진 체결 줄 등으로 현금 대조가 불가능해도 실전 회차는 우회하지 않고 멈추고 잠근다.

    @doc: knowledge/semantic/design/EngineTrading.md#42-규칙
    """
    world = _live_world(make_world, targets, tmp_path, broker_cash=9_000_000)
    with (world.paths.folder / "journal.jsonl").open("a", encoding="utf-8") as stream:
        stream.write('{"type":"fill","at":"2026-12-24T00:00:00+00:00","order_id":"BAD","client_order_id":"x"}\n')
    world.broker.cash = Decimal(1_000_000)
    # 깨진 fill 줄 때문에 check_cash가 problem을 반환해도 실전은 멈춰야 한다.
    assert world.run("run", "--targets", world.file, now=OPEN) != 0
    last = world.last()
    assert last["status"] == RunStatus.RECONCILE_STOPPED.value
    assert [issue["kind"] for issue in last["issues"]] == [IssueKind.CASH_MISMATCH.value]
    assert world.broker.placed == []
    assert world.stop.refusal() is not None
