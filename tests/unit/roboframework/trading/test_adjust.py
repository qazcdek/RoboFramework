"""주문 조정 파일(--adjust)의 단위 테스트. 증권사는 가짜다.

@doc: knowledge/semantic/design/EngineTrading.md#910-주문-조정-파일
"""

import hashlib
import json
import random
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path

import pytest

from roboframework.allocation import ZeroCostModel
from roboframework.broker import OrderSide
from roboframework.market import AssetClass, Bar, BarInterval, Currency, Instrument, Market
from roboframework.models import TargetWeights
from roboframework.risk import RejectReason, RiskGate
from roboframework.storage import RawDailyBarStore
from roboframework.trading import OrderJournal, OrderRunner, RunStatus
from roboframework.trading.adjust import (
    AdjustError,
    BuyCap,
    OrderAdjust,
    adjust_record,
    adjust_trades,
    load_adjust_file,
)
from roboframework.trading.cli import main
from roboframework.trading.preview import preview_record
from roboframework.trading.results import exit_code_for, result_record
from roboframework.trading.targets import TargetFile

NOW = datetime(2026, 12, 24, 0, 0, tzinfo=UTC)
DAY = date(2026, 12, 24)
SHA = "a" * 64
ALPHA = Instrument(market=Market.KR, symbol="000001", asset_class=AssetClass.STOCK)
BETA = Instrument(market=Market.KR, symbol="000002", asset_class=AssetClass.STOCK)


def _instrument(number: int) -> Instrument:
    return Instrument(market=Market.KR, symbol=f"{number:06d}", asset_class=AssetClass.STOCK)


def _target(weights: dict[Instrument, Decimal]) -> TargetWeights:
    cash = Decimal(1) - sum(weights.values(), Decimal(0))
    return TargetWeights(as_of=NOW, weights=weights, cash={Currency.KRW: cash})


class Account:
    """계좌 하나: 가짜 증권사, 위험 관리 설정, 주문 기록, 주문 구성 요소.

    @doc: knowledge/semantic/design/EngineTrading.md#11-테스트
    """

    def __init__(self, folder: Path, broker_class, *, cash: Decimal, positions=None, settings: str,
                 prices: dict[Instrument, Decimal]) -> None:
        folder.mkdir(parents=True)
        self.settings = folder / "risk.toml"
        self.settings.write_text(settings, encoding="utf-8")
        self.broker = broker_class(cash=cash, positions=positions or {})
        self.journal = OrderJournal(folder / "journal")
        self.runner = OrderRunner(
            broker=self.broker,
            gate=RiskGate(self.settings),
            journal=self.journal,
            cost_model=ZeroCostModel(),
            clock=lambda: NOW,
        )
        self.runner.adopt(prices=prices)
        self.folder = folder

    def preview(self, target: TargetWeights, prices: dict[Instrument, Decimal]) -> dict:
        result = self.runner.run_once(target=target, prices=prices, dry_run=True)
        record = preview_record(
            result,
            target=TargetFile(target=target, attempt=None, cash=target.cash[Currency.KRW]),
            day=DAY,
            price_day=date(2026, 12, 23),
            prices=prices,
            cost_model=ZeroCostModel(),
        )
        assert record is not None
        return json.loads(json.dumps(record))

    def adjust(self, preview: dict, max_quantities: dict[str, int]):
        path = self.folder / "adjust.json"
        path.write_text(json.dumps(adjust_record(preview, max_quantities=max_quantities, targets_sha256=SHA)))
        return load_adjust_file(path, day=DAY, targets_sha256=SHA)


def _approved_buys(decisions) -> dict[str, tuple[int, Decimal]]:
    return {
        d.request.instrument.symbol: (int(d.request.quantity), d.request.instrument)
        for d in decisions
        if d.approved and d.request.side is OrderSide.BUY
    }


def _preview_buys(preview: dict) -> dict[str, tuple[int, Decimal]]:
    return {
        o["symbol"]: (int(o["quantity"]), Decimal(o["amount"]))
        for o in preview["orders"]
        if o["side"] == "buy" and o["approved"]
    }


def test_blocked_by_position_limit_is_not_unblocked_by_halving(tmp_path: Path, broker_class) -> None:
    """평가자의 경우 1: 비중 한도에 막힌 A 300만 원과 통과한 B 100만 원에서 "전부 절반"이면 B 50만 원만 산다.

    @doc: knowledge/semantic/design/EngineTrading.md#910-주문-조정-파일
    """
    prices = {ALPHA: Decimal(10_000), BETA: Decimal(10_000)}
    account = Account(tmp_path / "a", broker_class, cash=Decimal(10_000_000), prices=prices,
                      settings='max_position_weight = "0.2"\n')
    target = _target({ALPHA: Decimal("0.3"), BETA: Decimal("0.1")})
    preview = account.preview(target, prices)
    assert _preview_buys(preview) == {"000002": (100, Decimal(1_000_000))}

    adjust = account.adjust(preview, {"000002": 50})
    result = account.runner.run_once(target=target, prices=prices, adjust=adjust)

    assert result.status is RunStatus.DONE
    assert [(r.instrument, r.quantity) for r in account.broker.placed] == [(BETA, Decimal(50))]
    assert [(c.symbol, c.before, c.after) for c in result.adjusted.changes] == [
        ("000001", 300, 0), ("000002", 100, 50)]


def test_dropping_one_buy_does_not_free_the_daily_limit(tmp_path: Path, broker_class) -> None:
    """평가자의 경우 2: 하루 한도 200만 원에서 A 50만 원을 빼도 막혔던 B 180만 원은 사지 않는다.

    @doc: knowledge/semantic/design/EngineTrading.md#910-주문-조정-파일
    """
    prices = {ALPHA: Decimal(10_000), BETA: Decimal(10_000)}
    account = Account(tmp_path / "a", broker_class, cash=Decimal(10_000_000), prices=prices,
                      settings='max_position_weight = "0.5"\nmax_daily_order_value = 2000000\n')
    target = _target({ALPHA: Decimal("0.05"), BETA: Decimal("0.18")})
    preview = account.preview(target, prices)
    assert _preview_buys(preview) == {"000001": (50, Decimal(500_000))}
    blocked = [o for o in preview["orders"] if not o["approved"]]
    assert [(o["symbol"], o["amount"]) for o in blocked] == [("000002", "1800000")]

    adjust = account.adjust(preview, {"000001": 0})
    result = account.runner.run_once(target=target, prices=prices, adjust=adjust)

    assert result.status is RunStatus.DONE
    assert account.broker.placed == [] and result.decisions == ()


def test_property_adjusted_buys_never_exceed_the_original(tmp_path: Path, broker_class) -> None:
    """속성 시험: 임의의 계좌·목표·한도·상한·가격 변화에서 조정 뒤 산 수량과 금액이 종목마다, 합으로도
    원래 통과한 매수를 넘지 않고, 수량은 설계의 식 min(배분, max_quantity, floor(max_amount ÷ 가격))과 같다.
    막힌 매수와 원래 없던 매수는 0이고 매도는 그대로다.

    @doc: knowledge/semantic/design/EngineTrading.md#910-주문-조정-파일
    """
    rng = random.Random(20261224)
    checked_buys = 0
    for case in range(300):
        instruments = [_instrument(n) for n in range(1, rng.randint(2, 7))]
        prices = {i: Decimal(rng.choice([1_000, 5_000, 12_340, 55_500, 99_900, 250_000, 480_000]))
                  for i in instruments}
        positions = {i: Decimal(rng.randint(1, 300)) for i in instruments if rng.random() < 0.4}
        settings = "\n".join([
            f'max_position_weight = "{rng.choice(["0.05", "0.1", "0.2", "0.35", "0.6"])}"',
            f"max_order_value = {rng.choice([300_000, 1_000_000, 3_000_000, 20_000_000])}",
            f"max_daily_order_value = {rng.choice([500_000, 2_000_000, 8_000_000, 60_000_000])}",
            f"max_daily_order_count = {rng.randint(1, 8)}",
        ]) + "\n"
        account = Account(tmp_path / f"case{case}", broker_class,
                          cash=Decimal(rng.randint(1, 50) * 1_000_000), positions=positions,
                          settings=settings, prices=prices)
        raw = [Decimal(rng.randint(0, 30)) for _ in instruments]
        scale = Decimal(rng.randint(30, 100)) / Decimal(100) / max(sum(raw), Decimal(1))
        target = _target({i: (w * scale).quantize(Decimal("0.0001")) for i, w in zip(instruments, raw)})

        preview = account.preview(target, prices)
        original = _preview_buys(preview)
        caps = {s: rng.randint(0, q) for s, (q, _) in original.items() if rng.random() < 0.6}
        adjust = account.adjust(preview, caps)
        # 진짜 회차의 최근가는 아침과 다를 수 있다.
        later = {i: Decimal(int(p * Decimal(rng.choice(["0.8", "0.95", "1", "1.1", "1.3"])))) for i, p in prices.items()}
        plain = account.runner.run_once(target=target, prices=later, dry_run=True)
        result = account.runner.run_once(target=target, prices=later, dry_run=True, adjust=adjust)

        assert result.status is plain.status
        bought = {}
        for decision in result.decisions:
            request = decision.request
            symbol = request.instrument.symbol
            if request.side is OrderSide.SELL:
                continue
            allocated = result.allocation.trades[request.instrument]
            cap = adjust.buys[symbol]
            formula = min(allocated, cap.max_quantity, int(cap.max_amount // later[request.instrument]))
            assert int(request.quantity) == formula, (case, symbol)
            if decision.approved:
                bought[symbol] = (int(request.quantity), request.quantity * later[request.instrument])
        total = Decimal(0)
        for symbol, (quantity, amount) in bought.items():
            assert symbol in original, (case, symbol)
            assert quantity <= original[symbol][0], (case, symbol)
            assert amount <= original[symbol][1], (case, symbol)
            total += amount
            checked_buys += 1
        assert total <= sum((a for _, a in original.values()), Decimal(0)), case
        sells = [(d.request.instrument, d.request.quantity) for d in result.decisions
                 if d.request.side is OrderSide.SELL]
        assert sells == [(d.request.instrument, d.request.quantity) for d in plain.decisions
                         if d.request.side is OrderSide.SELL], case
    assert checked_buys > 50


def test_rising_price_is_capped_by_amount(tmp_path: Path, broker_class) -> None:
    """최근가가 오르면 max_amount 때문에 수량이 줄어 금액이 늘지 않는다. 원래 없던 매수는 0이다.

    @doc: knowledge/semantic/design/EngineTrading.md#910-주문-조정-파일
    """
    gamma = _instrument(3)
    adjust_path = tmp_path / "adjust.json"
    adjust_path.write_text(json.dumps({
        "format": "roboframework.order-adjust", "format_version": 1, "day": "2026-12-24",
        "targets_sha256": SHA,
        "buys": [{"symbol": "000001", "max_quantity": 10, "max_amount": "100000"}],
    }))
    adjust = load_adjust_file(adjust_path, day=DAY, targets_sha256=SHA)

    adjusted = adjust_trades(adjust, {ALPHA: 10, BETA: -5, gamma: 3},
                             {ALPHA: Decimal(12_000), BETA: Decimal(1), gamma: Decimal(1)})

    assert dict(adjusted.trades) == {ALPHA: 8, BETA: -5}
    assert [(c.symbol, c.before, c.after) for c in adjusted.changes] == [("000001", 10, 8), ("000003", 3, 0)]


def test_halt_and_limits_still_come_first(tmp_path: Path, broker_class) -> None:
    """조정 뒤에도 긴급 정지와 위험 관리 한도가 그대로 걸린다.

    @doc: knowledge/semantic/design/EngineTrading.md#910-주문-조정-파일
    """
    prices = {ALPHA: Decimal(10_000), BETA: Decimal(10_000)}
    account = Account(tmp_path / "a", broker_class, cash=Decimal(10_000_000), prices=prices,
                      settings='max_position_weight = "0.5"\n')
    target = _target({ALPHA: Decimal("0.3")})
    adjust = account.adjust(account.preview(target, prices), {"000001": 200})
    account.settings.write_text('max_position_weight = "0.5"\nmax_order_value = 1000000\n', encoding="utf-8")

    limited = account.runner.run_once(target=target, prices=prices, dry_run=True, adjust=adjust)
    assert [r.reason for d in limited.decisions for r in d.rejections] == [RejectReason.ORDER_VALUE]

    (tmp_path / "a" / "HALT").touch()
    halted = account.runner.run_once(target=target, prices=prices, adjust=adjust)
    assert halted.status is RunStatus.HALTED and account.broker.placed == []


def test_journal_result_and_idempotence(tmp_path: Path, broker_class) -> None:
    """진짜 회차는 adjusted 줄과 결과 파일의 adjust를 남기고, 시험 회차는 쓰지 않으며, 같은 회차는 한 번이다.
    조정 없이 돌면 결과와 미리 보기의 모양이 지금과 같다.

    @doc: knowledge/semantic/design/EngineTrading.md#910-주문-조정-파일
    """
    prices = {ALPHA: Decimal(10_000), BETA: Decimal(10_000)}
    account = Account(tmp_path / "a", broker_class, cash=Decimal(10_000_000), prices=prices,
                      settings='max_position_weight = "0.5"\n')
    target = _target({ALPHA: Decimal("0.3")})
    preview = account.preview(target, prices)
    assert all("original_quantity" not in o for o in preview["orders"])
    adjust = account.adjust(preview, {"000001": 120})
    before = account.journal.records()

    dry = account.runner.run_once(target=target, prices=prices, dry_run=True, adjust=adjust)
    assert account.journal.records() == before and dry.adjusted is not None
    plain_record = result_record(dry.__class__(status=dry.status), at=NOW, exit_code=0)
    assert "adjust" not in plain_record

    real = account.runner.run_once(target=target, prices=prices, adjust=adjust)
    assert [(r.instrument, r.quantity) for r in account.broker.placed] == [(ALPHA, Decimal(120))]
    assert [r.client_order_id for r in account.broker.placed] == ["20261224-daily-001"]
    line = next(r for r in account.journal.records() if r["type"] == "adjusted")
    assert line["file_sha256"] == adjust.file_sha256
    assert line["changes"] == [{"symbol": "000001", "before": 300, "after": 120}]
    record = result_record(real, at=NOW, exit_code=0)
    assert record["adjust"] == {"file_sha256": adjust.file_sha256,
                                "changes": [{"symbol": "000001", "before": "300", "after": "120"}]}
    again = account.runner.run_once(target=target, prices=prices, adjust=adjust)
    assert again.status is RunStatus.ALREADY_RAN and len(account.broker.placed) == 1


def _write(path: Path, document: object) -> Path:
    path.write_text(document if isinstance(document, str) else json.dumps(document), encoding="utf-8")
    return path


GOOD = {
    "format": "roboframework.order-adjust", "format_version": 1, "day": "2026-12-24", "targets_sha256": SHA,
    "buys": [{"symbol": "000001", "max_quantity": 5, "max_amount": "50000"}],
}


@pytest.mark.parametrize(
    ("change", "match"),
    [
        ({"format": "other"}, "format"),
        ({"format_version": 2}, "format_version"),
        ({"format_version": True}, "format_version"),
        ({"extra": 1}, "keys"),
        ({"day": "2026-12-23"}, "not 2026-12-24"),
        ({"day": "20261224"}, "YYYY-MM-DD"),
        ({"targets_sha256": "b" * 64}, "different targets"),
        ({"targets_sha256": "A" * 64}, "hex"),
        ({"buys": {}}, "list"),
        ({"buys": [{"symbol": "000001", "max_quantity": -1, "max_amount": "1"}]}, "non-negative int"),
        ({"buys": [{"symbol": "000001", "max_quantity": True, "max_amount": "1"}]}, "non-negative int"),
        ({"buys": [{"symbol": "000001", "max_quantity": 1, "max_amount": "-1"}]}, "max_amount"),
        ({"buys": [{"symbol": "000001", "max_quantity": 1, "max_amount": "NaN"}]}, "max_amount"),
        ({"buys": [{"symbol": "000001", "max_quantity": 1}]}, "exactly"),
        ({"buys": [GOOD["buys"][0], GOOD["buys"][0]]}, "twice"),
        ({"buys": [{"symbol": "../x", "max_quantity": 1, "max_amount": "1"}]}, "symbol"),
        ({"buys": [{"symbol": "000001", "max_quantity": 1, "max_amount": "9" * 40}]}, "max_amount"),
        ({"buys": [{"symbol": "000001", "max_quantity": 1, "max_amount": "1000000000000001"}]}, "max_amount"),
        ({"buys": [{"symbol": "000001", "max_quantity": 1, "max_amount": "1.00001"}]}, "max_amount"),
        ({"buys": [{"symbol": "000001", "max_quantity": 10**12 + 1, "max_amount": "1"}]}, "max_quantity"),
        ({"buys": [{"symbol": "000001", "max_quantity": 10**40, "max_amount": "1"}]}, "max_quantity"),
    ],
)
def test_bad_adjust_files(tmp_path: Path, change: dict, match: str) -> None:
    """틀린 모양, 다른 날, 다른 목표 파일의 조정 파일은 AdjustError다.

    @doc: knowledge/semantic/design/EngineTrading.md#910-주문-조정-파일
    """
    path = _write(tmp_path / "adjust.json", {**GOOD, **change})
    with pytest.raises(AdjustError, match=match):
        load_adjust_file(path, day=DAY, targets_sha256=SHA)


def test_unreadable_adjust_files(tmp_path: Path) -> None:
    """없는 파일, JSON이 아닌 파일, JSON 실수, 너무 큰 파일은 AdjustError다.

    @doc: knowledge/semantic/design/EngineTrading.md#910-주문-조정-파일
    """
    for path in (
        tmp_path / "missing.json",
        _write(tmp_path / "text.json", "not json"),
        _write(tmp_path / "float.json", json.dumps(GOOD).replace('"50000"', "50000.5")),
        _write(tmp_path / "big.json", " " * 1_000_001),
        _write(tmp_path / "long-int.json", json.dumps(GOOD).replace('"max_quantity": 5', '"max_quantity": ' + "9" * 5000)),
    ):
        with pytest.raises(AdjustError):
            load_adjust_file(path, day=DAY, targets_sha256=SHA)
    loaded = load_adjust_file(_write(tmp_path / "good.json", GOOD), day=DAY, targets_sha256=SHA)
    digest = hashlib.sha256((tmp_path / "good.json").read_bytes()).hexdigest()
    assert loaded.file_sha256 == digest
    assert load_adjust_file(tmp_path / "good.json", day=DAY, targets_sha256=SHA, expected_sha256=digest) == loaded
    with pytest.raises(AdjustError, match="approved"):
        load_adjust_file(tmp_path / "good.json", day=DAY, targets_sha256=SHA, expected_sha256="d" * 64)
    with pytest.raises(AdjustError, match="hex"):
        load_adjust_file(tmp_path / "good.json", day=DAY, targets_sha256=SHA, expected_sha256="nothex")


def test_caps_never_raise_after_the_run_started() -> None:
    """상한을 적용하는 셈은 아주 작은 가격이나 큰 상한에서도 예외를 내지 않는다. 직접 만든 틀린 상한은 만들 때 막는다.

    @doc: knowledge/semantic/design/EngineTrading.md#910-주문-조정-파일
    """
    adjust = OrderAdjust(day=DAY, targets_sha256=SHA, file_sha256=SHA, buys={
        "000001": BuyCap(max_quantity=10**12, max_amount=Decimal(10**15)),
        "000002": BuyCap(max_quantity=10**12, max_amount=Decimal(10**15)),
    })
    adjusted = adjust_trades(adjust, {ALPHA: 10**11, BETA: 7},
                             {ALPHA: Decimal("1E-30"), BETA: Decimal("123456789012345678901234567.89")})
    assert dict(adjusted.trades) == {ALPHA: 10**11}
    for bad in (dict(max_quantity=-1, max_amount=Decimal(1)), dict(max_quantity=10**13, max_amount=Decimal(1)),
                dict(max_quantity=1, max_amount=Decimal("1E16")), dict(max_quantity=1, max_amount=Decimal("NaN")),
                dict(max_quantity=True, max_amount=Decimal(1)), dict(max_quantity=1, max_amount=1)):
        with pytest.raises(AdjustError):
            BuyCap(**bad)
    with pytest.raises(AdjustError):
        OrderAdjust(day=DAY, targets_sha256=SHA, file_sha256=SHA, buys={"000001": (1, 1)})


def test_adjust_record_rules() -> None:
    """조정 파일은 통과한 매수만 담고, 상한은 통과한 수량을 넘을 수 없으며, 금액은 원 단위로 내린다.

    @doc: knowledge/semantic/design/EngineTrading.md#910-주문-조정-파일
    """
    preview = {
        "format": "roboframework.order-preview", "format_version": 1, "day": "2026-12-24",
        "orders": [
            {"symbol": "000009", "side": "sell", "quantity": "4", "amount": "40000", "approved": True},
            {"symbol": "000001", "side": "buy", "quantity": "3", "amount": "100000", "approved": True},
            {"symbol": "000002", "side": "buy", "quantity": "7", "amount": "70000", "approved": False},
            {"symbol": "000003", "side": "buy", "quantity": "2", "amount": "30000", "approved": True},
        ],
    }
    record = adjust_record(preview, max_quantities={"000001": 2}, targets_sha256=SHA)
    assert record["buys"] == [
        {"symbol": "000001", "max_quantity": 2, "max_amount": "66666"},
        {"symbol": "000003", "max_quantity": 2, "max_amount": "30000"},
    ]
    for caps, match in (({"000002": 1}, "not an approved buy"), ({"000009": 1}, "not an approved buy"),
                        ({"000001": 4}, "more than"), ({"000001": -1}, "non-negative")):
        with pytest.raises(AdjustError, match=match):
            adjust_record(preview, max_quantities=caps, targets_sha256=SHA)


@pytest.fixture
def world(tmp_path: Path, broker_class):
    """현금 1,000만 원 계좌, 원주가, 목표 파일(ALPHA 0.3)과 명령.

    @doc: knowledge/semantic/design/EngineTrading.md#11-테스트
    """
    data = tmp_path / "data"
    day = date(2026, 12, 23)
    bars = [
        Bar(instrument=i, interval=BarInterval.DAY,
            start=datetime(day.year, day.month, day.day, tzinfo=Market.KR.timezone),
            open=Decimal(10_000), high=Decimal(10_000), low=Decimal(10_000), close=Decimal(10_000),
            volume=Decimal(100))
        for i in (ALPHA, BETA)
    ]
    RawDailyBarStore(data).replace_day(Market.KR, day, bars, listed_shares={b.instrument: 1_000 for b in bars})
    risk = tmp_path / "risk"
    risk.mkdir()
    (risk / "risk.toml").write_text('max_position_weight = "0.5"\n', encoding="utf-8")
    broker = broker_class(cash=Decimal(10_000_000))
    targets = _write(tmp_path / "targets.json", {
        "format": "roboframework.daily-targets", "format_version": 1, "day": "2026-12-24",
        "close_day": "2026-12-23", "attempt": 1,
        "target": {"weights": [{"market": "KR", "asset_class": "stock", "symbol": "000001", "weight": "0.3"}],
                   "cash": "0.7"},
    })
    env = {
        "ROBOFRAMEWORK_TRADING_DIR": str(tmp_path / "account"),
        "ROBOFRAMEWORK_RISK_SETTINGS": str(risk / "risk.toml"),
        "ROBOFRAMEWORK_DATA_DIR": str(data),
    }

    def run(*argv: str) -> int:
        return main(list(argv), environ=env, clock=lambda: NOW, broker_factory=lambda p, m: broker)

    assert run("adopt") == 0
    sha = hashlib.sha256(targets.read_bytes()).hexdigest()
    return {"run": run, "broker": broker, "targets": targets, "sha": sha, "tmp": tmp_path,
            "account": tmp_path / "account"}


def test_cli_adjust_preview_and_run(world) -> None:
    """--adjust를 준 시험 회차는 미리 보기에 조정 전 수량을 적고, 진짜 회차는 줄인 매수만 낸다.

    @doc: knowledge/semantic/design/EngineTrading.md#910-주문-조정-파일
    """
    out = world["tmp"] / "preview.json"
    targets = str(world["targets"])
    assert world["run"]("run", "--targets", targets, "--dry-run", "--preview-out", str(out)) == 0
    preview = json.loads(out.read_text(encoding="utf-8"))
    adjust = _write(world["tmp"] / "adjust.json",
                    adjust_record(preview, max_quantities={"000001": 100}, targets_sha256=world["sha"]))

    revised = world["tmp"] / "revised.json"
    assert world["run"]("run", "--targets", targets, "--adjust", str(adjust), "--dry-run",
                        "--preview-out", str(revised)) == 0
    orders = json.loads(revised.read_text(encoding="utf-8"))["orders"]
    assert [(o["symbol"], o["quantity"], o["original_quantity"]) for o in orders] == [("000001", "100", "300")]

    digest = hashlib.sha256(adjust.read_bytes()).hexdigest()
    assert world["run"]("run", "--targets", targets, "--adjust", str(adjust), "--adjust-sha256", digest) == 0
    assert [(r.instrument, r.quantity) for r in world["broker"].placed] == [(ALPHA, Decimal(100))]
    result = json.loads((world["account"] / "last_result.json").read_text(encoding="utf-8"))
    assert result["adjust"]["changes"] == [{"symbol": "000001", "before": "300", "after": "100"}]


def test_cli_bad_adjust_stops_with_two(world, capsys: pytest.CaptureFixture[str]) -> None:
    """틀린 파일, 다른 날의 파일, 다른 목표 파일로 만든 파일, 없는 파일은 주문하지 않고 2로 끝난다.

    @doc: knowledge/semantic/design/EngineTrading.md#910-주문-조정-파일
    """
    targets = str(world["targets"])
    good = {**GOOD, "targets_sha256": world["sha"]}
    cases = [
        _write(world["tmp"] / "broken.json", "{"),
        _write(world["tmp"] / "other-day.json", {**good, "day": "2026-12-23"}),
        _write(world["tmp"] / "other-targets.json", {**good, "targets_sha256": "c" * 64}),
        world["tmp"] / "missing.json",
    ]
    for path in cases:
        assert world["run"]("run", "--targets", targets, "--adjust", str(path), "--dry-run") == 2, path
        assert "error:" in capsys.readouterr().err
    assert world["broker"].placed == []
    assert not (world["account"] / "last_result.json").exists()


def test_cli_only_the_approved_plan_runs(world, capsys: pytest.CaptureFixture[str]) -> None:
    """같은 목표에서 나온 두 안(-r1, -r2)의 파일은 targets_sha256이 같으므로 --adjust-sha256으로 가린다.
    진짜 회차는 그 값이 꼭 있어야 하고, 너무 큰 상한은 회차를 시작하기 전에 2로 끝나 그날을 잃지 않는다.

    @doc: knowledge/semantic/design/EngineTrading.md#910-주문-조정-파일
    """
    targets = str(world["targets"])
    good = {**GOOD, "targets_sha256": world["sha"]}
    first = _write(world["tmp"] / "r1.json", {**good, "buys": [{"symbol": "000001", "max_quantity": 100,
                                                                 "max_amount": "1000000"}]})
    second = _write(world["tmp"] / "r2.json", {**good, "buys": [{"symbol": "000001", "max_quantity": 200,
                                                                  "max_amount": "2000000"}]})
    approved = hashlib.sha256(first.read_bytes()).hexdigest()
    huge = _write(world["tmp"] / "huge.json", {**good, "buys": [{"symbol": "000001", "max_quantity": 1,
                                                                  "max_amount": "9" * 40}]})

    for argv in (
        ("--adjust", str(second), "--adjust-sha256", approved),
        ("--adjust", str(first)),
        ("--adjust-sha256", approved),
        ("--adjust", str(huge), "--adjust-sha256", hashlib.sha256(huge.read_bytes()).hexdigest()),
    ):
        assert world["run"]("run", "--targets", targets, *argv) == 2, argv
        assert "error:" in capsys.readouterr().err
    assert world["broker"].placed == []
    assert not (world["account"] / "journal.jsonl").read_text(encoding="utf-8").count("run_started")

    assert world["run"]("run", "--targets", targets, "--adjust", str(first), "--adjust-sha256", approved) == 0
    assert [(r.instrument, r.quantity) for r in world["broker"].placed] == [(ALPHA, Decimal(100))]


def test_all_buys_zero_is_a_done_run(tmp_path: Path, broker_class) -> None:
    """매수가 모두 0이 된 날은 매도만(없으면 아무 주문 없이) 내고 DONE, 종료 코드 0이다.

    @doc: knowledge/semantic/design/EngineTrading.md#910-주문-조정-파일
    """
    prices = {ALPHA: Decimal(10_000), BETA: Decimal(10_000)}
    account = Account(tmp_path / "a", broker_class, cash=Decimal(9_000_000), positions={BETA: Decimal(100)},
                      prices=prices, settings='max_position_weight = "0.5"\n')
    target = _target({ALPHA: Decimal("0.3")})
    adjust = account.adjust(account.preview(target, prices), {"000001": 0})

    result = account.runner.run_once(target=target, prices=prices, adjust=adjust)

    assert result.status is RunStatus.DONE and exit_code_for(result) == 0
    assert [(r.side, r.instrument, r.quantity) for r in account.broker.placed] == [(OrderSide.SELL, BETA, Decimal(100))]
