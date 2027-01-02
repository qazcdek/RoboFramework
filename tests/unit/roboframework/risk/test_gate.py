"""RiskGate의 단위 테스트.

@doc: knowledge/semantic/design/EngineRisk.md#6-riskgate
"""

import logging
import subprocess
import sys
from dataclasses import replace
from decimal import Decimal
from pathlib import Path

import pytest

from roboframework.broker import OrderRequest, OrderSide, OrderType
from roboframework.market import AssetClass, Instrument, Market
from roboframework.risk import AccountState, RejectReason, RiskGate, RiskSettingsError

STOCK = Instrument(market=Market.KR, symbol="005930", asset_class=AssetClass.STOCK)
STATE = AccountState(
    cash=Decimal(50_000_000),
    equity=Decimal(100_000_000),
    day_start_equity=Decimal(100_000_000),
    baseline_equity=Decimal(100_000_000),
    last_prices={STOCK: Decimal(10_000)},
)


def _order(quantity: int, order_id: str = "o1") -> OrderRequest:
    return OrderRequest(
        instrument=STOCK,
        side=OrderSide.BUY,
        quantity=Decimal(quantity),
        order_type=OrderType.MARKET,
        client_order_id=order_id,
    )


def _settings(tmp_path: Path, text: str = "") -> Path:
    path = tmp_path / "risk.toml"
    path.write_text(text, encoding="utf-8")
    return path


def test_reviews_with_settings(tmp_path: Path) -> None:
    """설정의 한도로 판정한다.

    @doc: knowledge/semantic/design/EngineRisk.md#6-riskgate
    """
    gate = RiskGate(_settings(tmp_path, "max_order_value = 1000000\n"))

    small, large = gate.review(STATE, [_order(100, "a"), _order(101, "b")])

    assert small.approved
    assert [r.reason for r in large.rejections] == [RejectReason.ORDER_VALUE]
    assert not gate.is_halted()


def test_halt_file_on_and_off(tmp_path: Path) -> None:
    """긴급 정지 파일이 있으면 모두 거부하고, 지우면 다시 통과한다.

    @doc: knowledge/semantic/design/EngineRisk.md#6-riskgate
    """
    gate = RiskGate(_settings(tmp_path, 'halt_file = "STOP"\n'))
    (tmp_path / "STOP").touch()

    (decision,) = gate.review(STATE, [_order(1)])
    assert [r.reason for r in decision.rejections] == [RejectReason.HALTED]
    assert gate.is_halted()

    (tmp_path / "STOP").unlink()
    assert gate.review(STATE, [_order(1)])[0].approved
    assert not gate.is_halted()


@pytest.mark.parametrize("text", [None, "max_daily_loss = 0.03\n", "oops = 1\n", "[[["])
def test_broken_settings_reject_everything(tmp_path: Path, text: str | None) -> None:
    """설정이 없거나 망가졌으면 모든 주문을 BAD_SETTINGS로 거부하고 정지로 본다.

    @doc: knowledge/semantic/design/EngineRisk.md#6-riskgate
    """
    path = tmp_path / "risk.toml" if text is None else _settings(tmp_path, text)
    gate = RiskGate(path)

    decisions = gate.review(STATE, [_order(1, "a"), _order(1, "b")])

    assert [[r.reason for r in d.rejections] for d in decisions] == [
        [RejectReason.BAD_SETTINGS]
    ] * 2
    assert str(path) in decisions[0].rejections[0].detail
    assert gate.is_halted()
    assert gate.halt_state() is True


def test_settings_are_read_every_time(tmp_path: Path) -> None:
    """설정을 고치면 다시 만들지 않아도 다음 판정에 적용된다.

    @doc: knowledge/semantic/design/EngineRisk.md#31-위치와-형식
    """
    path = _settings(tmp_path)
    gate = RiskGate(path)
    assert gate.review(STATE, [_order(500)])[0].approved

    path.write_text("max_order_value = 1000000\n", encoding="utf-8")

    assert not gate.review(STATE, [_order(500)])[0].approved


def test_logs_rejections(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    """거부한 주문마다 경고 한 줄에 주문과 이유를 남긴다.

    @doc: knowledge/semantic/design/EngineRisk.md#7-기록
    """
    gate = RiskGate(_settings(tmp_path, "max_order_value = 1000000\n"))

    with caplog.at_level(logging.INFO, logger="roboframework.risk"):
        gate.review(STATE, [_order(1, "ok"), _order(101, "big")])

    warnings = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warnings) == 1
    assert "client_order_id=big" in warnings[0]
    assert "symbol=005930" in warnings[0]
    assert "reasons=order_value" in warnings[0]
    assert any("approved=1 rejected=1" in r.getMessage() for r in caplog.records)


def test_from_env_and_bad_input(tmp_path: Path) -> None:
    """환경 변수가 없으면 RiskSettingsError, Path가 아니면 TypeError다.

    @doc: knowledge/semantic/design/EngineRisk.md#6-riskgate
    """
    path = _settings(tmp_path)
    assert RiskGate.from_env({"ROBOFRAMEWORK_RISK_SETTINGS": str(path)}).settings_path == path
    with pytest.raises(RiskSettingsError):
        RiskGate.from_env({})
    with pytest.raises(RiskSettingsError):
        RiskGate.from_env({"ROBOFRAMEWORK_RISK_SETTINGS": " "})
    with pytest.raises(TypeError):
        RiskGate(str(path))  # type: ignore[arg-type]
    with pytest.raises(TypeError):
        RiskGate(path).review("state", [_order(1)])  # type: ignore[arg-type]


def test_does_not_import_models_or_llm() -> None:
    """위험 관리는 모델·LLM 패키지를 가져오지 않는다.

    @doc: knowledge/semantic/design/EngineRisk.md#1-원칙
    """
    code = (
        "import sys, roboframework.risk, roboframework.risk.cli; "
        "bad = [m for m in sys.modules if m.startswith(('roboframework.models', "
        "'roboframework.llm'))]; print(bad); raise SystemExit(1 if bad else 0)"
    )
    result = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)

    assert result.returncode == 0, result.stdout + result.stderr


def test_account_value_stops_buying_only(tmp_path: Path) -> None:
    """총자산이 한도를 넘으면 매수만 거부한다. 같으면 통과다. 밖에서 준 금액은 낮추기만 한다.

    @doc: knowledge/semantic/design/EngineRisk.md#34-계좌의-이름과-실전의-한도
    """
    gate = RiskGate(_settings(tmp_path, "max_account_value = 100000000\n"))
    assert gate.review(STATE, [_order(1)])[0].approved
    assert gate.review(STATE, [_order(1)], account_cap=Decimal(200_000_000))[0].approved
    (decision,) = gate.review(STATE, [_order(1)], account_cap=Decimal(99_999_999))
    assert [r.reason for r in decision.rejections] == [RejectReason.ACCOUNT_VALUE]
    held = replace(STATE, holdings={STOCK: Decimal(5)}, equity=Decimal(100_000_001))
    buy, sell = gate.review(held, [_order(1, "b"), replace(_order(1, "s"), side=OrderSide.SELL)])
    assert not buy.approved and sell.approved
