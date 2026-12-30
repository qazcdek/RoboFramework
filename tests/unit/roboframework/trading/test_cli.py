"""주문 구성 요소 명령과 계좌 폴더의 단위 테스트. 증권사는 가짜다.

@doc: knowledge/semantic/design/EngineTrading.md#9-명령
"""

import json
import stat
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path

import pytest

from roboframework.broker import AccountMode, CashBalance
from roboframework.experiments.targets import TargetsBook, _weights
from roboframework.market import AssetClass, Bar, BarInterval, Currency, Instrument, Market
from roboframework.models import TargetWeights
from roboframework.services.trading import _copy_targets
from roboframework.storage import RawDailyBarStore
from roboframework.trading.accounts import AccountPaths
from roboframework.trading.cli import main
from roboframework.trading.paper_holdings import PAPER_HOLDINGS_DIR_ENV, PAPER_HOLDINGS_FILE, read_paper_holdings
from roboframework.trading.prices import StalePricesError, read_market
from roboframework.trading.targets import SUM_TOLERANCE, TargetsError, load_target_file, load_targets

NOW = datetime(2026, 12, 24, 0, 0, tzinfo=UTC)
DAY = date(2026, 12, 23)
ALPHA = Instrument(market=Market.KR, symbol="000001", asset_class=AssetClass.STOCK)
BETA = Instrument(market=Market.KR, symbol="000002", asset_class=AssetClass.STOCK)
FUND = Instrument(market=Market.KR, symbol="000009", asset_class=AssetClass.ETF)
ORDER_DAY = date(2026, 12, 24)


def _daily(weights: list[dict], cash: object, **changes: object) -> dict:
    # 실험 설계 5.6의 roboframework.daily-targets 판 1 그대로의 모양이다.
    document = {
        "format": "roboframework.daily-targets",
        "format_version": 1,
        "day": "2026-12-24",
        "attempt": 7,
        "experiment_id": "exp-1",
        "settings_id": "settings-1",
        "chosen_by": "ranking",
        "ranking_quarter": "2026Q4",
        "created_at": "2026-12-23T22:00:00+00:00",
        "close_day": "2026-12-23",
        "target": {"weights": weights, "cash": cash},
        "tranches": [
            {"choice_day": "2026-12-23", "chooses_today": True, "weights": weights, "cash": cash},
        ],
        "predictions": {
            "prediction_name": "return_5d",
            "days": {"2026-12-23": [
                {"market": "KR", "asset_class": "stock", "symbol": "000001", "prediction": 0.01},
            ]},
        },
    }
    document.update(changes)
    return document


def _weight(symbol: str, weight: object, asset_class: str = "stock", market: str = "KR") -> dict:
    return {"market": market, "asset_class": asset_class, "symbol": symbol, "weight": weight}


def _bar(instrument: Instrument, day: date, close: int) -> Bar:
    price = Decimal(close)
    return Bar(
        instrument=instrument,
        interval=BarInterval.DAY,
        start=datetime(day.year, day.month, day.day, tzinfo=Market.KR.timezone),
        open=price,
        high=price,
        low=price,
        close=price,
        volume=Decimal(100),
    )


def _store_bars(data_dir: Path, day: date = DAY) -> None:
    bars = [_bar(ALPHA, day, 10_000), _bar(BETA, day, 10_000), _bar(FUND, day, 5_000)]
    RawDailyBarStore(data_dir).replace_day(
        Market.KR, day, bars, listed_shares={bar.instrument: 1_000 for bar in bars}
    )


@pytest.fixture
def world(tmp_path: Path, broker_class):
    """계좌 폴더, 위험 관리 설정, 원주가가 든 데이터 폴더, 가짜 증권사(BETA 100주, 현금 900만 원).

    @doc: knowledge/semantic/design/EngineTrading.md#11-테스트
    """
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    _store_bars(data_dir)
    risk = tmp_path / "risk"
    risk.mkdir()
    (risk / "risk.toml").write_text('max_position_weight = "0.5"\n', encoding="utf-8")
    broker = broker_class(cash=Decimal(9_000_000), positions={BETA: Decimal(100)})
    calls = []

    def factory(paths, market):
        calls.append((paths, market))
        return broker

    env = {
        "ROBOFRAMEWORK_TRADING_DIR": str(tmp_path / "account"),
        "ROBOFRAMEWORK_RISK_SETTINGS": str(risk / "risk.toml"),
        "ROBOFRAMEWORK_DATA_DIR": str(data_dir),
    }
    targets = tmp_path / "targets.json"
    targets.write_text(
        json.dumps(_daily([_weight("000001", "0.3")], "0.7")), encoding="utf-8"
    )

    def run(*argv: str) -> int:
        return main(list(argv), environ=env, clock=lambda: NOW, broker_factory=factory)

    return {"run": run, "env": env, "broker": broker, "calls": calls, "targets": targets,
            "paths": AccountPaths(tmp_path / "account"), "risk": risk, "data": data_dir}


def test_account_paths(tmp_path: Path) -> None:
    """계좌 폴더 하나에 주문 기록, 토큰, 증권사 주문 기록, 결과 파일을 둔다.

    @doc: knowledge/semantic/design/EngineTrading.md#8-계좌-폴더
    """
    paths = AccountPaths.from_env({"ROBOFRAMEWORK_TRADING_DIR": str(tmp_path)})

    assert paths.journal_file == tmp_path / "journal.jsonl"
    assert paths.lock_file == tmp_path / "lock"
    assert paths.token_file == tmp_path / "kis_token.json"
    assert paths.broker_orders_file == tmp_path / "kis_orders.json"
    assert paths.results_dir == tmp_path / "results"
    assert paths.last_result_file == tmp_path / "last_result.json"
    with pytest.raises(ValueError):
        AccountPaths.from_env({})
    with pytest.raises(ValueError):
        AccountPaths(Path("relative"))


def test_paper_holdings_publishes_only_codes_and_read_time(world, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """보유 조회를 한 번 하고 국내 주식 코드와 시각만 쓴다. 주문이나 장부는 건드리지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#1377-모의-보유-종목의-분석-자료
    """
    shared = tmp_path / "holdings"
    shared.mkdir()
    output = shared / PAPER_HOLDINGS_FILE
    world["env"][PAPER_HOLDINGS_DIR_ENV] = str(shared)
    broker = world["broker"]
    broker.positions = {BETA: Decimal(2), FUND: Decimal(7), ALPHA: Decimal(1)}
    positions = broker.get_positions
    calls: list[str] = []

    def read_positions():
        calls.append("positions")
        return positions()

    monkeypatch.setattr(broker, "get_positions", read_positions)
    assert world["run"]("paper-holdings", "--output", str(output)) == 0
    assert calls == ["positions"] and broker.placed == []
    assert not world["paths"].journal_file.exists()
    assert not world["paths"].lock_file.exists()
    assert stat.S_IMODE(output.stat().st_mode) == 0o600
    snapshot = read_paper_holdings(output)
    assert snapshot is not None and snapshot.as_of == NOW and snapshot.stocks == (ALPHA.symbol, BETA.symbol)
    assert json.loads(output.read_text()) == {
        "version": 1, "account": "paper", "as_of": NOW.isoformat(), "stocks": [ALPHA.symbol, BETA.symbol],
    }


@pytest.mark.parametrize("wrong", ["output", "environment", "folder", "broker"])
def test_paper_holdings_refuses_a_wrong_destination_or_account(
    world, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, wrong: str,
) -> None:
    """틀린 계좌 또는 전용 폴더 밖의 파일을 받으면 계좌를 조회하거나 보유 파일을 바꾸지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#1377-모의-보유-종목의-분석-자료
    """
    shared = tmp_path / "holdings"
    shared.mkdir()
    output = shared / PAPER_HOLDINGS_FILE
    world["env"][PAPER_HOLDINGS_DIR_ENV] = str(shared)
    path = output
    if wrong == "output":
        path = tmp_path / PAPER_HOLDINGS_FILE
    elif wrong == "environment":
        world["env"]["ROBOFRAMEWORK_ACCOUNT"] = "live"
    elif wrong == "folder":
        world["paths"].folder.mkdir()
        world["paths"].account_file.symlink_to(tmp_path / "missing-account")
    else:
        world["broker"].account_mode = AccountMode.LIVE
    monkeypatch.setattr(world["broker"], "get_positions", lambda: pytest.fail("must not query holdings"))

    assert world["run"]("paper-holdings", "--output", str(path)) == (2 if wrong == "output" else 1)
    assert not output.exists() and not world["paths"].journal_file.exists()


def test_read_paper_holdings_rejects_bad_records_and_links(tmp_path: Path) -> None:
    """파일 없음, 확인된 빈 보유, 틀린 파일을 가린다.

    @doc: knowledge/semantic/design/Deploy.md#1377-모의-보유-종목의-분석-자료
    """
    output = tmp_path / PAPER_HOLDINGS_FILE
    assert read_paper_holdings(output) is None
    valid = {"version": 1, "account": "paper", "as_of": NOW.isoformat(), "stocks": []}
    output.write_text(json.dumps(valid))
    snapshot = read_paper_holdings(output)
    assert snapshot is not None and snapshot.stocks == ()
    for invalid in ({"version": True}, {"account": "live"}, {"as_of": "2026-12-24T09:00:00"},
                    {"stocks": [ALPHA.symbol, ALPHA.symbol]}, {"stocks": [BETA.symbol, ALPHA.symbol]},
                    {"stocks": ["not a code"]}, {"quantity": "5"}):
        output.write_text(json.dumps(valid | invalid))
        with pytest.raises(ValueError):
            read_paper_holdings(output)
    output.write_text(json.dumps(valid).replace('"version": 1', '"version": 0, "version": 1'))
    with pytest.raises(ValueError):
        read_paper_holdings(output)
    output.unlink()
    redirected = tmp_path / "other-file"
    redirected.write_text(json.dumps(valid))
    output.symlink_to(redirected)
    with pytest.raises(OSError):
        read_paper_holdings(output)


def test_read_market(tmp_path: Path) -> None:
    """마지막 원주가 종가와 주식·ETF를 읽고, 모르는 코드는 주식으로 본다. 오래되거나 없으면 멈춘다.

    @doc: knowledge/semantic/design/EngineTrading.md#92-최근가와-종목
    """
    _store_bars(tmp_path, date(2026, 12, 21))
    _store_bars(tmp_path)

    market = read_market(tmp_path, date(2026, 12, 24))

    assert market.prices == {ALPHA: Decimal(10_000), BETA: Decimal(10_000), FUND: Decimal(5_000)}
    assert market.instruments["000009"].asset_class is AssetClass.ETF
    assert market.last_day == DAY
    assert market.instrument_for("000009") == FUND
    assert market.instrument_for("123456").asset_class is AssetClass.STOCK
    assert read_market(tmp_path, date(2026, 12, 30)).last_day == DAY
    with pytest.raises(StalePricesError):
        read_market(tmp_path, date(2026, 12, 31))
    with pytest.raises(StalePricesError):
        read_market(tmp_path / "empty", date(2026, 12, 24))


@pytest.mark.parametrize(
    ("document", "match"),
    [
        (_daily([], "1", format="roboframework.other"), "format"),
        (_daily([], "1", format_version=3), "format"),
        (_daily([], "1", format_version=2), "paper account"),
        (_daily([], "1", format_version=True), "format"),
        ({"as_of": "2026-12-24T08:00:00+09:00", "weights": {"000001": "0.3"}, "cash": {"KRW": "0.7"}}, "format"),
        (_daily([], "1", day="2026-12-23"), "not for 2026-12-24"),
        (_daily([], "1", close_day="yesterday"), "close_day"),
        (_daily([_weight("000001", 0.3)], "0.7"), "string"),
        (_daily([_weight("000001", "0.3")], 0.7), "string"),
        (_daily([_weight("000001", "-0.3")], "1"), "at least 0"),
        (_daily([_weight("999999", "0.3")], "0.7"), "999999"),
        (_daily([_weight("000001", "0.3", asset_class="etf")], "0.7"), "daily bars"),
        (_daily([_weight("000001", "0.3", market="US")], "0.7"), "market KR"),
        (_daily([_weight("000001", "0.3"), _weight("000001", "0.3")], "0.4"), "twice"),
        (_daily([_weight("000001", "0.3")], "0.69989"), "within"),
        (_daily([_weight("000001", "0.3")], "0.70011"), "within"),
        (_daily([_weight("000001", "1.00005")], "0"), "not valid"),
        (_daily([{"symbol": "000001", "weight": "0.3"}], "0.7"), "lacks"),
        (_daily([], "1", target={"weights": {}, "cash": "1"}), "weights list"),
    ],
)
def test_bad_targets(tmp_path: Path, document: dict, match: str) -> None:
    """형식·판·날이 틀림, 옛 모양, 실수, 음수, 없는 종목, 종류·시장이 다름, 두 번, 합이 허용 오차보다 더 벗어남, 맞춘 현금이 음수, 빠진 키는 TargetsError다.

    @doc: knowledge/semantic/design/EngineTrading.md#93-목표-파일
    """
    _store_bars(tmp_path)
    market = read_market(tmp_path, ORDER_DAY)
    path = tmp_path / "t.json"
    path.write_text(json.dumps(document), encoding="utf-8")

    with pytest.raises(TargetsError, match=match):
        load_targets(path, market, day=ORDER_DAY)
    path.write_text("{oops", encoding="utf-8")
    with pytest.raises(TargetsError):
        load_targets(path, market, day=ORDER_DAY)


@pytest.mark.parametrize("changes", [
    {"account": "live"},
    {"format_version": 1},
    {"holdings_review": None},
    {"holdings_review": {"known": ["000002"], "review": ["000001"]}},
    {"holdings_review": {"known": ["000002", "000002"], "review": []}},
    {"holdings_review": {"known": ["000002"], "review": ["000002", "000002"]}},
    {"holdings_review": {"known": ["00002"], "review": []}},
    {"holdings_review": {"known": ["000001"], "review": ["000001"]}},
])
def test_bad_holdings_review_targets_are_refused_before_order(world, changes: dict) -> None:
    """검토 계약이 깨지거나 검토 종목의 목표 비중이 있으면 주문하지 않는다.

    @doc: knowledge/semantic/design/EngineTrading.md#93-목표-파일
    """
    assert world["run"]("adopt") == 0
    document = _daily(
        [_weight("000001", "0.3")], "0.7", format_version=2, account="paper",
        holdings_review={"known": ["000002"], "review": []},
    ) | changes
    path = world["targets"]
    path.write_text(json.dumps(document), encoding="utf-8")
    market = read_market(world["data"], ORDER_DAY)
    with pytest.raises(TargetsError):
        load_target_file(path, market, day=ORDER_DAY)
    before = world["paths"].journal_file.read_bytes()
    assert world["run"]("run", "--targets", str(path)) == 2
    assert world["broker"].placed == [] and world["paths"].journal_file.read_bytes() == before


@pytest.mark.parametrize(("known", "review", "sell", "buy", "protected"), [
    (["000002"], ["000002"], False, True, ["000002"]),
    ([], [], False, True, ["000002"]),
    (["000002"], [], True, True, []),
    (["000001", "000002"], ["000002"], False, False, ["000001", "000002"]),
])
def test_paper_review_is_used_in_preview_and_order(world, tmp_path, known, review, sell, buy, protected) -> None:
    """같은 사본에서 누락, 새 보유, 명시한 비중 0과 이미 판 종목을 구별한다.

    @doc: knowledge/semantic/design/EngineTrading.md#93-목표-파일
    """
    assert world["run"]("adopt") == 0
    rows = [_weight("000001", "0.3")]
    if sell:
        rows.append(_weight("000002", "0"))
    path = world["targets"]
    path.write_text(json.dumps(_daily(
        rows, "0.7", format_version=2, account="paper", holdings_review={"known": known, "review": review},
    )), encoding="utf-8")
    with pytest.raises(TargetsError, match="full target file"):
        load_targets(path, read_market(world["data"], ORDER_DAY), day=ORDER_DAY)

    copy = tmp_path / "approved-target.json"
    digest = _copy_targets(path, copy)
    assert digest is not None and load_target_file(copy, read_market(world["data"], ORDER_DAY), day=ORDER_DAY).sha256 == digest
    path.write_text("{}", encoding="utf-8")
    output = tmp_path / "preview.json"
    args = ("run", "--targets", str(copy))
    before = world["paths"].journal_file.read_bytes()
    assert world["run"](*args, "--dry-run", "--preview-out", str(output)) == 0
    assert world["broker"].placed == [] and world["paths"].journal_file.read_bytes() == before
    preview = json.loads(output.read_text(encoding="utf-8"))
    assert preview.get("review_holdings", []) == protected
    assert preview["unfilled"] == []
    expected = ([("000002", "sell", 100)] if sell else []) + ([("000001", "buy", 300)] if buy else [])
    assert [(row["symbol"], row["side"], int(row["quantity"])) for row in preview["orders"]] == expected

    assert world["run"](*args) == 0
    assert [(request.instrument.symbol, request.side.value, int(request.quantity))
            for request in world["broker"].placed] == expected
    journal = [json.loads(line) for line in world["paths"].journal_file.read_text(encoding="utf-8").splitlines()]
    (allocation,) = (row for row in journal if row["type"] == "allocation")
    assert allocation.get("review_holdings", []) == protected


def test_targets_read_daily_targets_file(tmp_path: Path) -> None:
    """backtest가 만든 모양 그대로의 파일에서 종목·ETF·원화 현금과 결정하는 날을 읽는다.

    @doc: knowledge/semantic/design/EngineTrading.md#93-목표-파일
    """
    _store_bars(tmp_path)
    path = tmp_path / "2026-12-24.json"
    document = _daily([_weight("000001", "0.3"), _weight("000009", "0.25", asset_class="etf")], "0.45")
    path.write_text(json.dumps(document), encoding="utf-8")

    target = load_targets(path, read_market(tmp_path, ORDER_DAY), day=ORDER_DAY)
    # 운용의 칸들은 더해지거나 모르는 모양이어도 주문의 목표를 바꾸지 않는다.
    more = {"allocation": {"trial": 3, "choices": {"a": {"strategy": "x"}}, "choices_without_trial": [], "rule_setting": 1}}
    path.write_text(json.dumps({**document, **more}), encoding="utf-8")
    assert load_targets(path, read_market(tmp_path, ORDER_DAY), day=ORDER_DAY) == target

    assert dict(target.weights) == {ALPHA: Decimal("0.3"), FUND: Decimal("0.25")}
    assert dict(target.cash) == {Currency.KRW: Decimal("0.45")}
    assert target.as_of == datetime(2026, 12, 23, 15, 30, tzinfo=Market.KR.timezone)


@pytest.mark.parametrize(("cash", "expected"), [("0.69995", "0.7"), ("0.70005", "0.7"), ("0.7", "0.7")])
def test_targets_rounding_goes_to_cash(tmp_path: Path, cash: str, expected: str) -> None:
    """합이 1에서 허용 오차 안으로 벗어난 차이만 원화 현금으로 맞춘다.

    @doc: knowledge/semantic/design/EngineTrading.md#93-목표-파일
    """
    _store_bars(tmp_path)
    path = tmp_path / "t.json"
    path.write_text(json.dumps(_daily([_weight("000001", "0.3")], cash)), encoding="utf-8")

    target = load_targets(path, read_market(tmp_path, ORDER_DAY), day=ORDER_DAY)

    assert dict(target.cash) == {Currency.KRW: Decimal(expected)}
    assert SUM_TOLERANCE == Decimal("0.0001")


def test_targets_read_book_written_by_experiments(tmp_path: Path) -> None:
    """실험 쪽 TargetsBook이 쓴 파일(목표는 실험 쪽이 만든 모양)을 그대로 읽는다.

    @doc: knowledge/semantic/design/EngineTrading.md#93-목표-파일
    """
    _store_bars(tmp_path)
    made = TargetWeights(
        as_of=datetime(2026, 12, 23, 15, 30, tzinfo=Market.KR.timezone),
        weights={ALPHA: Decimal("0.2"), BETA: Decimal(0), FUND: Decimal("0.3")},
        cash={Currency.KRW: Decimal("0.5")},
    )
    book = TargetsBook(tmp_path / "targets")
    book.write(ORDER_DAY, _daily([], "1", target=_weights(made)))

    target = load_targets(book.path(ORDER_DAY), read_market(tmp_path, ORDER_DAY), day=ORDER_DAY)

    assert dict(target.weights) == {ALPHA: Decimal("0.2"), FUND: Decimal("0.3")}
    assert dict(target.cash) == {Currency.KRW: Decimal("0.5")}


def test_adopt_run_status_and_results(world, capsys: pytest.CaptureFixture[str]) -> None:
    """adopt, run, 다시 run, status의 출력과 종료 코드, 결과 파일의 모양.

    @doc: knowledge/semantic/design/EngineTrading.md#94-명령
    """
    assert world["run"]("adopt", "--note", "first") == 0
    out = capsys.readouterr().out
    assert "baseline equity: 10000000" in out and "1 holdings" in out
    paths, market = world["calls"][0]
    assert paths == world["paths"]
    assert market.instrument_for("000009").asset_class is AssetClass.ETF

    assert world["run"]("run", "--targets", str(world["targets"])) == 0
    out = capsys.readouterr().out
    assert "run 2026-12-24-daily: done, exit code 0" in out
    assert "placed 20261224-daily-001 as B1" in out
    record = json.loads(world["paths"].last_result_file.read_text(encoding="utf-8"))
    assert record == json.loads((world["paths"].results_dir / "2026-12-24-daily.json").read_text(encoding="utf-8"))
    assert record["version"] == 1 and record["status"] == "done" and record["exit_code"] == 0
    assert record["dry_run"] is False
    assert [o["side"] for o in record["orders"]] == ["sell", "buy"]
    assert record["decisions"][0]["approved"] is True and record["decisions"][0]["reasons"] == []

    assert world["run"]("run", "--targets", str(world["targets"])) == 0
    assert "already_ran" in capsys.readouterr().out
    assert len(world["broker"].placed) == 2

    assert world["run"]("transfer", "--amount", "-500000", "--note", "out") == 0
    assert world["run"]("status") == 0
    out = capsys.readouterr().out
    assert "adopted: yes" in out and "baseline equity: 9500000" in out
    assert "last run: 2026-12-24-daily done" in out and "emergency halt: no" in out
    assert "ordered today: 4000000.0000 in 2 orders" in out


def test_paper_debt_is_present_in_dry_run_output_and_fresh_order_result(
    world, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch,
) -> None:
    """미리 보기에는 표준 출력으로, 진짜 회차에는 결과 파일로 모의 미수금을 전한다.

    @doc: knowledge/semantic/design/EngineTrading.md#96-회차-결과-파일
    """
    world["run"]("adopt")
    capsys.readouterr()
    broker = world["broker"]
    balance = CashBalance(currency=Currency.KRW, cash=Decimal("-1234.50"), available=Decimal("50000"))
    monkeypatch.setattr(broker, "_get_balances", lambda: [balance])
    args = ("run", "--targets", str(world["targets"]))
    path = world["paths"].last_result_file

    assert world["run"](*args, "--dry-run") == 0
    assert capsys.readouterr().out.splitlines()[:2] == [
        "run 2026-12-24-daily: done (dry run), exit code 0", "unpaid: 1234.50",
    ]
    assert not path.exists() and broker.placed == []

    preview = path.parent / "missing-folder" / "preview.json"
    assert world["run"](*args, "--dry-run", "--preview-out", str(preview)) == 1
    output = capsys.readouterr()
    assert output.out.splitlines()[:2] == [
        "run 2026-12-24-daily: done (dry run), exit code 1", "unpaid: 1234.50",
    ]
    assert "cannot write preview" in output.err and not path.exists()

    assert world["run"](*args) == 0
    result = json.loads(path.read_text())
    assert result["status"] == "done" and result["unpaid"] == "1234.50" and result["orders"] == []
    assert broker.placed == []


def test_rejected_orders_exit_three(world, capsys: pytest.CaptureFixture[str]) -> None:
    """위험 관리가 거부한 주문이 있으면 종료 코드 3이고 결과에 이유가 있다.

    @doc: knowledge/semantic/design/EngineTrading.md#95-종료-코드
    """
    (world["risk"] / "risk.toml").write_text('max_position_weight = "0.5"\nmax_order_value = 1000000\n', encoding="utf-8")
    world["run"]("adopt")

    assert world["run"]("run", "--targets", str(world["targets"])) == 3
    assert "rejected order_value" in capsys.readouterr().out
    record = json.loads(world["paths"].last_result_file.read_text(encoding="utf-8"))
    assert record["exit_code"] == 3
    assert record["decisions"][1]["reasons"] == ["order_value"]


def test_stops_exit_one(world, capsys: pytest.CaptureFixture[str]) -> None:
    """받아들이지 않은 계좌, 맞춰 보기 문제, 긴급 정지는 종료 코드 1이다.

    @doc: knowledge/semantic/design/EngineTrading.md#95-종료-코드
    """
    assert world["run"]("run", "--targets", str(world["targets"])) == 1
    record = json.loads(world["paths"].last_result_file.read_text(encoding="utf-8"))
    assert record["status"] == "not_adopted" and record["run_id"] is None

    world["run"]("adopt")
    world["broker"].positions[ALPHA] = Decimal(3)
    assert world["run"]("run", "--targets", str(world["targets"])) == 1
    assert "issue position_mismatch 000001" in capsys.readouterr().out

    world["run"]("adopt")
    (world["risk"] / "HALT").touch()
    assert world["run"]("run", "--targets", str(world["targets"]), "--name", "later") == 1
    assert world["run"]("status") == 0
    assert "emergency halt: yes" in capsys.readouterr().out
    assert world["broker"].placed == []


def test_unseen_halt_file_blocks_orders_but_is_shown_as_unknown(world, capsys: pytest.CaptureFixture[str]) -> None:
    """정지 파일을 볼 수 없으면 회차는 주문을 막고, status는 켜졌다고 하지 않는다.

    @doc: knowledge/semantic/design/EngineTrading.md#94-명령
    """
    world["run"]("adopt")
    halt_file = world["risk"] / "HALT"
    halt_file.symlink_to(halt_file)

    assert world["run"]("run", "--targets", str(world["targets"])) == 1
    assert world["broker"].placed == []
    capsys.readouterr()
    assert world["run"]("status") == 0
    assert "emergency halt: unknown" in capsys.readouterr().out


def test_dry_run_writes_nothing(world, capsys: pytest.CaptureFixture[str]) -> None:
    """시험 회차는 판정까지만 하고 주문·기록·결과 파일을 남기지 않는다.

    @doc: knowledge/semantic/design/EngineTrading.md#62-시험-회차
    """
    world["run"]("adopt")
    before = world["paths"].journal_file.read_text(encoding="utf-8")

    assert world["run"]("run", "--targets", str(world["targets"]), "--dry-run") == 0

    out = capsys.readouterr().out
    assert "(dry run)" in out and "approved" in out
    assert world["broker"].placed == []
    assert world["paths"].journal_file.read_text(encoding="utf-8") == before
    assert not world["paths"].last_result_file.exists()
    assert world["run"]("run", "--targets", str(world["targets"])) == 0
    assert len(world["broker"].placed) == 2


def test_usage_errors_exit_two(world, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """환경 변수 없음, 목표 파일 오류, 잘못된 금액은 종료 코드 2, 오래된 가격과 받아들이기 거부는 1이다.

    @doc: knowledge/semantic/design/EngineTrading.md#95-종료-코드
    """
    assert main(["status"], environ={}) == 2
    env = dict(world["env"])
    del env["ROBOFRAMEWORK_RISK_SETTINGS"]
    assert main(["adopt"], environ=env, clock=lambda: NOW, broker_factory=lambda p, m: world["broker"]) == 2
    bad = tmp_path / "bad.json"
    bad.write_text("[]", encoding="utf-8")
    assert world["run"]("run", "--targets", str(bad)) == 2
    assert world["run"]("transfer", "--amount", "lots") == 2
    assert world["run"]("transfer", "--amount", "0") == 2
    late = main(["adopt"], environ=world["env"], clock=lambda: datetime(2027, 2, 1, tzinfo=UTC),
                broker_factory=lambda p, m: world["broker"])
    assert late == 1
    world["run"]("adopt")
    world["run"]("run", "--targets", str(world["targets"]))
    assert world["run"]("adopt") == 1
    assert "open orders" in capsys.readouterr().err
