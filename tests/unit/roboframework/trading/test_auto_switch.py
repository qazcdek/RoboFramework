"""자동 투자 스위치의 단위 테스트. 증권사는 가짜이고 외부 API를 부르지 않는다.

@doc: knowledge/semantic/design/EngineTrading.md#63-자동-투자-스위치
"""

import json
import stat
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path

import pytest

from roboframework.allocation import KisCostModel, ZeroCostModel
from roboframework.broker import AccountMode, OrderFillSummary, OrderSide
from roboframework.market import AssetClass, Currency, Instrument, Market
from roboframework.models import TargetWeights
from roboframework.risk import RiskGate
from roboframework.trading import OrderJournal, OrderRunner, RunStatus
from roboframework.trading.accounts import AccountPaths
from roboframework.trading.auto_switch import (
    AutoSwitchError,
    account_mode,
    read_auto_switch,
    set_auto_switch,
)
from roboframework.trading.cli import main
from roboframework.trading.fills import record_fills
from roboframework.trading.results import exit_code_for, result_record

NOW = datetime(2026, 12, 24, 0, 0, tzinfo=UTC)
LATER = datetime(2026, 12, 24, 1, 0, tzinfo=UTC)
ALPHA = Instrument(market=Market.KR, symbol="000001", asset_class=AssetClass.STOCK)
BETA = Instrument(market=Market.KR, symbol="000002", asset_class=AssetClass.STOCK)
PRICES = {ALPHA: Decimal(10_000), BETA: Decimal(10_000)}
TARGET = TargetWeights(as_of=NOW, weights={ALPHA: Decimal("0.3")}, cash={Currency.KRW: Decimal("0.7")})


@pytest.fixture
def account(tmp_path: Path, broker_class):
    """받아들인 계좌(BETA 100주, 현금 900만 원)와 계좌 폴더의 스위치를 읽는 주문 구성 요소.

    @doc: knowledge/semantic/design/EngineTrading.md#11-테스트
    """
    paths = AccountPaths(tmp_path / "account")
    risk_dir = tmp_path / "risk"
    risk_dir.mkdir()
    (risk_dir / "risk.toml").write_text('max_position_weight = "0.5"\n', encoding="utf-8")
    broker = broker_class(cash=Decimal(9_000_000), positions={BETA: Decimal(100)})
    runner = OrderRunner(
        broker=broker,
        gate=RiskGate(risk_dir / "risk.toml"),
        journal=OrderJournal(paths.folder),
        cost_model=ZeroCostModel(),
        clock=lambda: NOW,
        auto_switch=lambda: read_auto_switch(paths),
    )
    runner.adopt(prices=PRICES)
    return {"paths": paths, "broker": broker, "runner": runner, "risk": risk_dir, "journal": OrderJournal(paths.folder)}


def _off(paths: AccountPaths, by: str = "command") -> None:
    set_auto_switch(paths, enabled=False, by=by, reason="쉬는 주", at=NOW)


def test_missing_file_is_on_and_broken_file_is_off(tmp_path: Path) -> None:
    """파일이 없으면 켜짐(나머지 None), 읽지 못하거나 모양이 틀리면 꺼짐과 까닭이다.

    @doc: knowledge/semantic/design/EngineTrading.md#63-자동-투자-스위치
    """
    paths = AccountPaths(tmp_path / "account")
    assert read_auto_switch(paths).as_json() == {
        "enabled": True, "changed_at": None, "changed_by": None, "reason": None, "problem": None}  # fmt: skip
    paths.folder.mkdir()
    good = {"enabled": True, "changed_at": NOW.isoformat(), "changed_by": "app", "reason": None}
    for text in (
        "{", "[]", "null", json.dumps({**good, "enabled": "yes"}), json.dumps({**good, "changed_at": "2026-12-24"}),
        json.dumps({**good, "changed_by": "robot"}), json.dumps({**good, "reason": 3}),
        json.dumps({**good, "extra": 1}), json.dumps({**good, "reason": "x" * 201}),
    ):  # fmt: skip
        paths.auto_trading_file.write_text(text, encoding="utf-8")
        switch = read_auto_switch(paths)
        assert switch.enabled is False and "auto_trading.json" in (switch.problem or ""), text
        assert switch.changed_at is None and switch.changed_by is None and switch.reason is None
    paths.auto_trading_file.write_bytes(b"\xff\xfe")
    assert read_auto_switch(paths).enabled is False
    paths.auto_trading_file.write_text(json.dumps(good), encoding="utf-8")
    assert read_auto_switch(paths).as_json() == {**good, "problem": None}


def test_set_writes_atomically_and_keeps_the_same_state(account) -> None:
    """끄기는 600 파일을 쓰고, 같은 상태면 쓰지 않아 changed_at이 그대로이며, 망가진 파일은 새로 써서 고친다.

    @doc: knowledge/semantic/design/EngineTrading.md#63-자동-투자-스위치
    """
    paths = account["paths"]
    assert set_auto_switch(paths, enabled=True, by="app", reason=None, at=NOW).changed_at is None  # 없는 파일에서 켜기
    assert not paths.auto_trading_file.exists()
    switch = set_auto_switch(paths, enabled=False, by="telegram", reason="연말", at=NOW)
    assert (switch.enabled, switch.changed_by, switch.reason, switch.changed_at) == (False, "telegram", "연말", NOW)
    assert stat.S_IMODE(paths.auto_trading_file.stat().st_mode) == 0o600
    assert [p.name for p in paths.folder.iterdir() if p.name.startswith(".")] == []
    again = set_auto_switch(paths, enabled=False, by="app", reason="다른 까닭", at=LATER)
    assert again.changed_at == NOW and again.changed_by == "telegram"
    paths.auto_trading_file.write_text("{", encoding="utf-8")
    fixed = set_auto_switch(paths, enabled=False, by="app", reason=None, at=LATER)
    assert fixed.changed_at == LATER and read_auto_switch(paths).problem is None
    for wrong in ({"by": "robot"}, {"reason": "x" * 201}, {"reason": "a\x00b"}):
        with pytest.raises(ValueError):
            set_auto_switch(paths, **({"enabled": True, "by": "app", "reason": None, "at": LATER} | wrong))
    with pytest.raises(TypeError):
        set_auto_switch(paths, enabled="on", by="app", reason=None, at=LATER)  # type: ignore[arg-type]


def test_off_asks_nothing_and_places_nothing(account) -> None:
    """꺼져 있으면 시험 회차(승인을 묻기 전)도 계좌를 조회하지 않고 AUTO_OFF(종료 코드 4)이고, 진짜 회차는 그날을 남긴다.

    @doc: knowledge/semantic/design/EngineTrading.md#6-하루-주문-한-회
    """
    broker, journal = account["broker"], account["journal"]
    _off(account["paths"])
    before = len(journal.records())
    snapshots = []
    broker.snapshot = lambda original=broker.snapshot: snapshots.append(1) or original()

    preview = account["runner"].run_once(target=TARGET, prices=PRICES, dry_run=True)
    assert preview.status is RunStatus.AUTO_OFF and preview.decisions == () and exit_code_for(preview) == 4
    assert len(journal.records()) == before and snapshots == []

    result = account["runner"].run_once(target=TARGET, prices=PRICES)
    assert result.status is RunStatus.AUTO_OFF and broker.placed == [] and snapshots == []
    assert result.message == "auto trading is off; no orders today"
    finished = [r for r in journal.records() if r["type"] == "run_finished"]
    assert finished[-1]["status"] == "auto_off" and finished[-1]["placed"] == 0
    assert result_record(result, at=NOW, exit_code=exit_code_for(result))["status"] == "auto_off"
    # 그날 다시 켜도 같은 회차는 다시 돌지 않는다.
    set_auto_switch(account["paths"], enabled=True, by="app", reason=None, at=LATER)
    assert account["runner"].run_once(target=TARGET, prices=PRICES).status is RunStatus.ALREADY_RAN
    assert broker.placed == []


def test_turned_off_after_approval_before_orders(account) -> None:
    """시험 회차(승인 요청) 뒤 진짜 회차 전에 끄면 주문을 내지 않는다.

    @doc: knowledge/semantic/design/EngineTrading.md#63-자동-투자-스위치
    """
    preview = account["runner"].run_once(target=TARGET, prices=PRICES, dry_run=True)
    assert preview.status is RunStatus.DONE and len(preview.decisions) == 2
    _off(account["paths"], by="telegram")

    result = account["runner"].run_once(target=TARGET, prices=PRICES)

    assert result.status is RunStatus.AUTO_OFF and account["broker"].placed == []


def test_turned_off_while_placing(account) -> None:
    """주문 도중에 끄면 남은 주문을 내지 않고, 낸 주문은 그대로 두고 뒤의 계좌 조회를 한다.

    @doc: knowledge/semantic/design/EngineTrading.md#6-하루-주문-한-회
    """
    broker = account["broker"]
    broker.on_place = lambda request: _off(account["paths"], by="app")

    result = account["runner"].run_once(target=TARGET, prices=PRICES)

    assert result.status is RunStatus.AUTO_OFF and result.message == "auto trading turned off while placing"
    assert len(broker.placed) == 1 and len(result.orders) == 1 and exit_code_for(result) == 4
    records = account["journal"].records()
    assert [r.get("phase") for r in records if r["type"] == "snapshot"][-1] == "after"
    assert records[-1]["type"] == "run_finished" and records[-1]["placed"] == 1


def test_turning_on_leaves_the_emergency_halt(account) -> None:
    """켜도 긴급 정지 파일은 그대로이고 회차는 HALTED로 멈춘다.

    @doc: knowledge/semantic/design/EngineTrading.md#63-자동-투자-스위치
    """
    halt = account["risk"] / "HALT"
    halt.write_text("{}", encoding="utf-8")
    _off(account["paths"])
    set_auto_switch(account["paths"], enabled=True, by="command", reason=None, at=LATER)

    assert halt.read_text(encoding="utf-8") == "{}"
    result = account["runner"].run_once(target=TARGET, prices=PRICES)
    assert result.status is RunStatus.HALTED and account["broker"].placed == []


def test_fills_are_still_recorded_when_off(account) -> None:
    """꺼져 있어도 이미 낸 주문의 체결 확인은 그대로 한다.

    @doc: knowledge/semantic/design/EngineTrading.md#63-자동-투자-스위치
    """
    broker = account["broker"]
    broker.on_place = lambda request: _off(account["paths"])
    account["runner"].run_once(target=TARGET, prices=PRICES)
    [request] = broker.placed
    broker.fill_summaries = [
        OrderFillSummary(
            order_id="B1", instrument=request.instrument, side=request.side,
            filled_quantity=request.quantity, average_price=Decimal(10_000),
            filled_amount=request.quantity * 10_000, ordered_at=NOW,
        )
    ]  # fmt: skip

    report = record_fills(account["journal"], broker, day=date(2026, 12, 24), cost_model=KisCostModel.bankis(), at=LATER)

    assert len(report.written) == 1 and read_auto_switch(account["paths"]).enabled is False


def test_refuses_turning_on_a_live_account(account) -> None:
    """마지막 adopted가 실전 계좌면 켜기를 거부하고, 끄기는 받는다. 망가진 기록이면 켜지 않는다.

    @doc: knowledge/semantic/design/EngineTrading.md#63-자동-투자-스위치
    """
    paths = account["paths"]
    assert account_mode(paths) == "paper"
    _off(paths)
    journal = account["journal"]
    [adopted] = [r for r in journal.records() if r["type"] == "adopted"]
    with journal.lock():
        journal.append("adopted", at=LATER, **{k: v for k, v in adopted.items() if k not in ("type", "at")}
                       | {"snapshot": adopted["snapshot"] | {"mode": AccountMode.LIVE.value}})  # fmt: skip
    assert account_mode(paths) == "live"
    with pytest.raises(AutoSwitchError) as refused:
        set_auto_switch(paths, enabled=True, by="app", reason=None, at=LATER)
    assert refused.value.code == "live_account" and read_auto_switch(paths).enabled is False
    assert set_auto_switch(paths, enabled=False, by="app", reason="다시", at=LATER).enabled is False
    with open(journal.path, "a", encoding="utf-8") as stream:
        stream.write("{")
    with pytest.raises(AutoSwitchError) as broken:
        set_auto_switch(paths, enabled=True, by="app", reason=None, at=LATER)
    assert broken.value.code == "unwritable"


def test_auto_command(account, capsys: pytest.CaptureFixture[str]) -> None:
    """auto on|off|status: 바꾼 곳은 command, 실전 계좌의 on은 1, 틀린 까닭은 2, 망가진 파일의 status는 꺼짐과 문제다.

    @doc: knowledge/semantic/design/EngineTrading.md#94-명령
    """
    paths = account["paths"]
    env = {"ROBOFRAMEWORK_TRADING_DIR": str(paths.folder)}

    def run(*argv: str) -> int:
        return main(list(argv), environ=env, clock=lambda: NOW)

    assert run("auto", "status") == 0 and "auto trading: on" in capsys.readouterr().out
    assert run("auto", "off", "--reason", "휴가") == 0
    out = capsys.readouterr().out
    assert "auto trading: off" in out and "changed by: command" in out and "reason: 휴가" in out
    assert read_auto_switch(paths).changed_by == "command"
    assert run("auto", "on", "--reason", "x" * 201) == 2
    assert run("auto", "on") == 0 and read_auto_switch(paths).enabled is True
    assert run("status") == 0 and "auto trading: on" in capsys.readouterr().out
    paths.auto_trading_file.write_text("{", encoding="utf-8")
    assert run("auto", "status") == 0
    out = capsys.readouterr().out
    assert "auto trading: off" in out and "problem: auto_trading.json is not JSON" in out
    with open(account["journal"].path, "a", encoding="utf-8") as stream:
        stream.write("{")
    assert run("auto", "on") == 1 and "unwritable" in capsys.readouterr().err


def test_broken_switch_file_names_the_problem(account) -> None:
    """스위치 파일이 망가져 멈춘 회차의 메시지에 까닭이 붙는다.

    @doc: knowledge/semantic/design/EngineTrading.md#63-자동-투자-스위치
    """
    paths = account["paths"]
    paths.auto_trading_file.write_text("{", encoding="utf-8")

    result = account["runner"].run_once(target=TARGET, prices=PRICES)

    assert result.status is RunStatus.AUTO_OFF and account["broker"].placed == []
    assert result.message == "auto trading is off; no orders today: auto_trading.json is not JSON"
