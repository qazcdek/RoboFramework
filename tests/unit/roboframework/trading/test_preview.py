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
from roboframework.broker import AccountMode, AccountSnapshot, CashBalance, OrderRequest, OrderSide, OrderType, Position
from roboframework.market import AssetClass, Bar, BarInterval, Currency, Instrument, Market
from roboframework.storage import RawDailyBarStore
from roboframework.trading.cash_check import check_cash
from roboframework.trading.cli import main
from roboframework.trading.records import encode_instrument, encode_request, encode_snapshot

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
    assert "review_holdings" not in record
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


def _preview(world) -> dict:
    # 현금이 크게 줄면 하루 손실 한도가 매수를 막아 3이다. 회차는 그래도 끝까지 간다.
    assert world["run"]("run", "--targets", str(world["targets"]), "--dry-run", "--preview-out", str(world["out"])) in (0, 3)
    return json.loads(world["out"].read_text(encoding="utf-8"))["cash_check"]


@pytest.mark.parametrize(
    ("change", "text"),
    [(0, None), (1_000, None), (-1_000, None), (1_001, "현금이 기록보다 1,001원 많음"), (-1_001, "현금이 기록보다 1,001원 적음"),
     (2_000_000, "현금이 기록보다 2,000,000원 많음"), (-2_700_000, "현금이 기록보다 2,700,000원 적음")],
)  # fmt: skip
def test_cash_that_differs_from_the_journal_is_told(world, capsys: pytest.CaptureFixture[str], change: int, text: str | None) -> None:
    """현금이 기록과 다르면 멈추지 않고 글로 보인다. 입출금을 적으면 사라진다. 기준까지는 보이지 않는다.

    @doc: knowledge/semantic/design/EngineTrading.md#53-현금의-견줌
    """
    world["broker"].cash += change
    capsys.readouterr()
    found = _preview(world)
    assert found["text"] == text and (found["recorded"], found["allowance"], found["problem"]) == ("9000000", "1000", None)
    assert [line for line in capsys.readouterr().out.splitlines() if line.startswith("cash: ")] == ([f"cash: {text}"] if text else [])
    if text is not None:
        assert world["run"]("transfer", "--amount", str(change)) == 0
        assert _preview(world)["text"] is None


def _snapshot(cash: str, held: dict[Instrument, int]) -> AccountSnapshot:
    return AccountSnapshot(
        mode=AccountMode.PAPER,
        balances=(CashBalance(currency=Currency.KRW, cash=Decimal(cash), available=Decimal(cash)),),
        positions=tuple(Position(instrument=i, quantity=Decimal(q), average_price=Decimal(10_000)) for i, q in held.items()),
        open_orders=(),
        taken_at=NOW,
    )


def _order(name: str, side: OrderSide, instrument: Instrument, quantity: int) -> dict:
    request = OrderRequest(
        client_order_id=name, instrument=instrument, side=side, order_type=OrderType.MARKET, quantity=Decimal(quantity)
    )
    return {"type": "submitting", "request": encode_request(request)}


def _fill(name: str, side: str, instrument: Instrument, quantity: int, **changes: object) -> dict:
    return {
        "type": "fill", "day": "2026-12-23", "order_id": f"B-{name}", "client_order_id": name, "instrument": encode_instrument(instrument),
        "side": side, "filled_quantity": str(quantity), "average_price": "10000", "filled_amount": str(quantity * 10_000),
        "fee": None, "tax": None, "estimated_cost": "300",
    } | changes  # fmt: skip


def test_the_recorded_cash_counts_transfers_and_the_last_fills() -> None:
    """받아들인 뒤의 입출금과, 주문마다 마지막 체결 줄을 센다. 받아들이기 앞의 주문과 옛 받아들이기는 세지 않는다.

    @doc: knowledge/semantic/design/EngineTrading.md#53-현금의-견줌
    """
    def adopted(cash: str) -> dict:
        return {"type": "adopted", "snapshot": encode_snapshot(_snapshot(cash, {BETA: 10}))}

    records = [
        adopted("1"), {"type": "transfer", "amount": "7000000"}, _order("old", OrderSide.BUY, BETA, 10), adopted("1000000"),
        _fill("old", "buy", BETA, 10),
        {"type": "transfer", "amount": "50000"}, {"type": "transfer", "amount": "-20000"},
        _order("sell", OrderSide.SELL, BETA, 10), _order("buy", OrderSide.BUY, ALPHA, 5),
        _fill("sell", "sell", BETA, 4), _fill("sell", "sell", BETA, 10, fee="14", tax="200"),
        _fill("buy", "buy", ALPHA, 5, filled_amount=None),
    ]  # fmt: skip
    # 1,000,000 + 30,000 + (100,000 - 214) - (50,000 + 300)
    found = check_cash(records, _snapshot("1079486", {ALPHA: 5}))
    assert (found.recorded, found.difference, found.text, found.problem) == (Decimal(1_079_486), 0, None, None)
    assert found.allowance == 1_000 + 2 * 50 + Decimal("0.0002") * 150_000
    half = [*records[:-2], _fill("sell", "sell", BETA, 10, fee="14"), records[-1]]  # 세금을 주지 않은 매도는 어림을 쓴다
    assert check_cash(half, _snapshot("1", {ALPHA: 5})).recorded == Decimal(1_079_400)


@pytest.mark.parametrize("records", [[], [{"type": "adopted"}], [{"type": "adopted", "snapshot": {}}]])
def test_cash_that_cannot_be_counted_is_a_problem_not_a_number(records: list[dict]) -> None:
    """체결 줄이 빠져 보유가 맞지 않거나 기록을 읽을 수 없으면 수를 보이지 않고 까닭만 준다. 예외는 없다.

    @doc: knowledge/semantic/design/EngineTrading.md#53-현금의-견줌
    """
    own = [{"type": "adopted", "snapshot": encode_snapshot(_snapshot("5", {BETA: 1}))}]
    for given, held in ((records, {}), (own, {BETA: 2}), (own, {})):
        found = check_cash(given, _snapshot("9000000", held))
        assert (found.recorded, found.difference, found.text) == (None, None, None) and found.problem


@pytest.mark.parametrize("amount", ["NaN", "Infinity", "-Infinity"])
def test_nonfinite_fill_amount_leaves_only_a_cash_problem(amount: str) -> None:
    """보유가 맞더라도 유한한 금액이 아니면 수를 보이지 않는다.

    @doc: knowledge/semantic/design/EngineTrading.md#53-현금의-견줌
    """
    records = [
        {"type": "adopted", "snapshot": encode_snapshot(_snapshot("60000", {}))},
        _order("buy", OrderSide.BUY, ALPHA, 5),
        _fill("buy", "buy", ALPHA, 5, filled_amount=amount),
    ]
    found = check_cash(records, _snapshot("10000", {ALPHA: 5}))
    assert (found.recorded, found.difference, found.text) == (None, None, None) and found.problem
