"""시험 회차의 주문 미리 보기 파일 단위 테스트. 증권사는 가짜다.

@doc: knowledge/semantic/design/EngineTrading.md#98-주문-미리-보기-파일
"""

import json
import stat
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path

import pytest

from roboframework.allocation import KisCostModel, TradeSide
from roboframework.market import AssetClass, Bar, BarInterval, Instrument, Market
from roboframework.storage import RawDailyBarStore
from roboframework.trading.cli import main

NOW = datetime(2026, 12, 24, 0, 0, tzinfo=UTC)
DAY = date(2026, 12, 23)
ALPHA = Instrument(market=Market.KR, symbol="000001", asset_class=AssetClass.STOCK)
BETA = Instrument(market=Market.KR, symbol="000002", asset_class=AssetClass.STOCK)
DEAR = Instrument(market=Market.KR, symbol="000003", asset_class=AssetClass.STOCK)
TINY = Instrument(market=Market.KR, symbol="000004", asset_class=AssetClass.STOCK)
CLOSES = {ALPHA: 10_000, BETA: 10_000, DEAR: 2_000_000, TINY: 10_000}


def _weight(symbol: str, weight: str) -> dict:
    return {"market": "KR", "asset_class": "stock", "symbol": symbol, "weight": weight}


@pytest.fixture
def world(tmp_path: Path, broker_class):
    """BETA 100주와 현금 900만 원 계좌, 비싼 종목이 든 원주가, 목표 파일(ALPHA 0.3, DEAR 0.1, TINY 0.004).

    @doc: knowledge/semantic/design/EngineTrading.md#11-테스트
    """
    data = tmp_path / "data"
    bars = [
        Bar(
            instrument=instrument,
            interval=BarInterval.DAY,
            start=datetime(DAY.year, DAY.month, DAY.day, tzinfo=Market.KR.timezone),
            open=Decimal(close),
            high=Decimal(close),
            low=Decimal(close),
            close=Decimal(close),
            volume=Decimal(100),
        )
        for instrument, close in CLOSES.items()
    ]
    RawDailyBarStore(data).replace_day(Market.KR, DAY, bars, listed_shares={b.instrument: 1_000 for b in bars})
    risk = tmp_path / "risk"
    risk.mkdir()
    (risk / "risk.toml").write_text('max_position_weight = "0.5"\n', encoding="utf-8")
    broker = broker_class(cash=Decimal(9_000_000), positions={BETA: Decimal(100)})
    targets = tmp_path / "targets.json"
    targets.write_text(
        json.dumps({
            "format": "roboframework.daily-targets",
            "format_version": 1,
            "day": "2026-12-24",
            "close_day": "2026-12-23",
            "attempt": 33,
            "target": {
                "weights": [_weight("000001", "0.3"), _weight("000003", "0.1"), _weight("000004", "0.004")],
                "cash": "0.596",
            },
        }),
        encoding="utf-8",
    )
    env = {
        "ROBOFRAMEWORK_TRADING_DIR": str(tmp_path / "account"),
        "ROBOFRAMEWORK_RISK_SETTINGS": str(risk / "risk.toml"),
        "ROBOFRAMEWORK_DATA_DIR": str(data),
    }

    def run(*argv: str) -> int:
        return main(list(argv), environ=env, clock=lambda: NOW, broker_factory=lambda p, m: broker)

    assert run("adopt") == 0
    return {"run": run, "broker": broker, "targets": targets, "risk": risk, "out": tmp_path / "preview.json",
            "account": tmp_path / "account"}


def _cost(side: TradeSide, instrument: Instrument, quantity: int) -> Decimal:
    model = KisCostModel.bankis().on(date(2026, 12, 24))
    return model.estimate(side=side, instrument=instrument, quantity=quantity, price=Decimal(CLOSES[instrument]))


def test_mixed_day_orders_unfilled_and_cash(world, capsys: pytest.CaptureFixture[str]) -> None:
    """매도·매수가 섞인 날의 주문, 비싼 종목과 작은 비중의 unfilled, 비용을 넣은 현금 어림, 권한 600.

    @doc: knowledge/semantic/design/EngineTrading.md#98-주문-미리-보기-파일
    """
    capsys.readouterr()
    code = world["run"]("run", "--targets", str(world["targets"]), "--dry-run", "--preview-out", str(world["out"]))
    with_preview = capsys.readouterr().out
    assert code == 0
    assert world["run"]("run", "--targets", str(world["targets"]), "--dry-run") == 0
    assert capsys.readouterr().out == with_preview

    record = json.loads(world["out"].read_text(encoding="utf-8"))
    assert stat.S_IMODE(world["out"].stat().st_mode) == 0o600
    assert {k: record[k] for k in ("format", "format_version", "day", "price_day", "attempt")} == {
        "format": "roboframework.order-preview",
        "format_version": 1,
        "day": "2026-12-24",
        "price_day": "2026-12-23",
        "attempt": 33,
    }
    assert record["equity"] == "10000000" and record["cash_before"] == "9000000"
    assert record["target_cash"] == "0.596"
    assert record["orders"] == [
        {"symbol": "000002", "side": "sell", "quantity": "100", "price": "10000", "amount": "1000000",
         "held_before": "100", "target_weight": "0", "approved": True, "reasons": []},
        {"symbol": "000001", "side": "buy", "quantity": "300", "price": "10000", "amount": "3000000",
         "held_before": "0", "target_weight": "0.3", "approved": True, "reasons": []},
    ]
    expected = (
        Decimal(9_000_000)
        + Decimal(1_000_000) - _cost(TradeSide.SELL, BETA, 100)
        - Decimal(3_000_000) - _cost(TradeSide.BUY, ALPHA, 300)
    )
    assert Decimal(record["cash_after"]) == expected
    assert record["unfilled"] == [
        {"symbol": "000003", "target_weight": "0.1", "price": "2000000", "allotted": "1000000",
         "reason": "below_one_share"},
        {"symbol": "000004", "target_weight": "0.004", "price": "10000", "allotted": "40000",
         "reason": "below_skip_threshold"},
    ]
    assert record["issues"] == []
    assert not (world["account"] / "results").exists()
    assert not list(world["out"].parent.glob(".preview-*"))


def test_rejected_order_is_marked_and_left_out_of_cash(world) -> None:
    """위험 관리가 막은 주문은 approved가 거짓이고 까닭이 있으며 현금 어림에서 빠진다.

    @doc: knowledge/semantic/design/EngineTrading.md#98-주문-미리-보기-파일
    """
    (world["risk"] / "risk.toml").write_text('max_position_weight = "0.5"\nmax_order_value = "2000000"\n', encoding="utf-8")

    code = world["run"]("run", "--targets", str(world["targets"]), "--dry-run", "--preview-out", str(world["out"]))

    assert code == 3
    record = json.loads(world["out"].read_text(encoding="utf-8"))
    buy = record["orders"][1]
    assert buy["approved"] is False and buy["reasons"] == ["order_value"]
    expected = Decimal(9_000_000) + Decimal(1_000_000) - _cost(TradeSide.SELL, BETA, 100)
    assert Decimal(record["cash_after"]) == expected


def test_halted_writes_preview_with_exit_one(world) -> None:
    """판정 뒤 긴급 정지가 켜져 있으면 파일은 쓰고 종료 코드는 1이다.

    @doc: knowledge/semantic/design/EngineTrading.md#98-주문-미리-보기-파일
    """
    (world["risk"] / "HALT").write_text("stop\n", encoding="utf-8")

    code = world["run"]("run", "--targets", str(world["targets"]), "--dry-run", "--preview-out", str(world["out"]))

    assert code == 1
    assert json.loads(world["out"].read_text(encoding="utf-8"))["orders"]


def test_no_preview_when_run_stops_early_and_old_file_removed(world) -> None:
    """판정까지 가지 못하면 파일을 쓰지 않고, 앞서 있던 파일도 지운다.

    @doc: knowledge/semantic/design/EngineTrading.md#98-주문-미리-보기-파일
    """
    world["out"].write_text("old", encoding="utf-8")
    world["broker"].fail_snapshot = True

    code = world["run"]("run", "--targets", str(world["targets"]), "--dry-run", "--preview-out", str(world["out"]))

    assert code == 1
    assert not world["out"].exists()


def test_preview_out_without_dry_run_is_refused(world, capsys: pytest.CaptureFixture[str]) -> None:
    """--dry-run 없이 --preview-out을 주면 2로 끝나고 주문도 기록도 하지 않는다.

    @doc: knowledge/semantic/design/EngineTrading.md#94-명령
    """
    before = (world["account"] / "journal.jsonl").read_text(encoding="utf-8")

    code = world["run"]("run", "--targets", str(world["targets"]), "--preview-out", str(world["out"]))

    assert code == 2
    assert "--preview-out needs --dry-run" in capsys.readouterr().err
    assert world["broker"].placed == []
    assert (world["account"] / "journal.jsonl").read_text(encoding="utf-8") == before
    assert not world["out"].exists()


def test_unwritable_preview_folder_stops(world, capsys: pytest.CaptureFixture[str]) -> None:
    """미리 보기 파일을 쓸 수 없으면 1로 끝난다.

    @doc: knowledge/semantic/design/EngineTrading.md#98-주문-미리-보기-파일
    """
    missing = world["out"].parent / "no-such-folder" / "preview.json"

    code = world["run"]("run", "--targets", str(world["targets"]), "--dry-run", "--preview-out", str(missing))

    assert code == 1
    assert "cannot write preview" in capsys.readouterr().err
