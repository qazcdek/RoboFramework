"""모의 체결과 백테스트의 견줌 시험: 가짜 일지와 가짜 일봉만 쓴다.

@doc: knowledge/semantic/design/EngineTrading.md#911-모의-체결과-백테스트의-견줌
"""

import json
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest

from roboframework.allocation import KisCostModel, TradeSide
from roboframework.market import AssetClass, Bar, BarInterval, Instrument, Market
from roboframework.storage import RawDailyBarStore
from roboframework.trading.cli import main
from roboframework.trading.compare import (
    MIN_DAYS,
    CompareRow,
    DayComparison,
    compare_day,
    summarize,
    triangular_cdf,
)

COSTS = KisCostModel.bankis()
DAY = date(2026, 12, 28)


def _instrument(symbol: str) -> dict:
    return {"market": "KR", "asset_class": "stock", "symbol": symbol, "currency": "KRW"}


def _bar(symbol: str, day: date, o: int, h: int, low: int, c: int) -> Bar:
    return Bar(instrument=Instrument(market=Market.KR, symbol=symbol, asset_class=AssetClass.STOCK),
               interval=BarInterval.DAY, start=datetime(day.year, day.month, day.day, tzinfo=Market.KR.timezone),
               open=Decimal(o), high=Decimal(h), low=Decimal(low), close=Decimal(c), volume=Decimal(1000))


def _at(day: date, hour: int, minute: int, second: int = 0) -> str:
    return datetime(day.year, day.month, day.day, hour, minute, second, tzinfo=Market.KR.timezone).isoformat()


def _request(order_id: str, symbol: str, side: str, quantity: int) -> dict:
    return {"client_order_id": order_id, "instrument": _instrument(symbol), "side": side, "quantity": str(quantity),
            "order_type": "market", "limit_price": None}


def _journal(day: date, orders: list[dict], *, fills: bool = True, run: str = "daily",
             status: str = "done") -> list[dict]:
    """가짜 일지의 하루. orders는 {symbol, side, quantity, outcome, price?, filled?, rejections?}이고 outcome은
    `filled`, `rejected`, `failed`, `skipped`, `no_fill`이다.

    @doc: knowledge/semantic/design/EngineTrading.md#911-모의-체결과-백테스트의-견줌
    """
    run_id = f"{day.isoformat()}-{run}"
    lines: list[dict] = [{"type": "run_started", "at": _at(day, 9, 0), "run": run_id, "day": day.isoformat()}]
    requests = []
    for number, order in enumerate(orders, start=1):
        order_id = f"{day:%Y%m%d}-{run}-{number:03d}"
        request = _request(order_id, order["symbol"], order["side"], order["quantity"])
        requests.append((order_id, request, order))
        rejections = order.get("rejections", [])
        lines.append({"type": "decision", "at": _at(day, 9, 1), "run": run_id, "request": request,
                      "approved": not rejections, "rejections": rejections, "value": "0"})
    for order_id, request, order in requests:
        outcome = order["outcome"]
        if outcome in ("rejected", "skipped"):
            continue
        lines.append({"type": "submitting", "at": _at(day, 9, 1), "run": run_id, "request": request, "value": "0"})
        if outcome == "failed":
            lines.append({"type": "place_failed", "at": _at(day, 9, 1), "run": run_id, "client_order_id": order_id,
                          "error": "BrokerError: rejected by server"})
            continue
        lines.append({"type": "placed", "at": _at(day, 9, 1), "run": run_id, "client_order_id": order_id,
                      "order": {"order_id": "B" + order_id[-3:], "request": request, "status": "submitted",
                                "filled_quantity": "0", "submitted_at": _at(day, 9, 1)}})
    lines.append({"type": "run_finished", "at": _at(day, 9, 2), "run": run_id, "status": status})
    for order_id, request, order in requests:
        if not fills or order["outcome"] != "filled":
            continue
        filled = order.get("filled", order["quantity"])
        lines.append({"type": "fill", "at": _at(day, 16, 0), "day": day.isoformat(), "client_order_id": order_id,
                      "order_id": "B" + order_id[-3:], "original_order_id": None, "instrument": _instrument(order["symbol"]),
                      "side": order["side"], "filled_quantity": str(filled), "added_quantity": str(filled),
                      "average_price": str(order["price"]), "filled_amount": None,
                      "ordered_at": _at(day, 9, 1), "notified_at": _at(day, 9, 1, 30), "fee": None, "tax": None,
                      "estimated_cost": "15"})
    return lines


def _bars(day: date) -> dict[str, list[Bar]]:
    before = day - timedelta(days=1)
    return {
        "000001": [_bar("000001", before, 10000, 10000, 10000, 10000), _bar("000001", day, 10000, 10600, 9800, 10400)],
        "000002": [_bar("000002", before, 5000, 5000, 5000, 5000), _bar("000002", day, 5000, 5100, 4900, 5000)],
        "000003": [_bar("000003", before, 1000, 1000, 1000, 1000), _bar("000003", day, 1300, 1300, 1300, 1300)],
    }


def test_rows_for_each_outcome() -> None:
    """주문마다: 체결(시가 대비, 저가~고가 자리, 삼각 분포 자리, 걸린 시간), 일부 체결, 상한가로 잠긴 매수, 위험 관리
    거부, 주문 실패와 그 뒤 내지 않은 주문, 봉 없는 종목.

    @doc: knowledge/semantic/design/EngineTrading.md#911-모의-체결과-백테스트의-견줌
    """
    records = _journal(DAY, [
        {"symbol": "000001", "side": "buy", "quantity": 10, "outcome": "filled", "price": 10100},
        {"symbol": "000002", "side": "sell", "quantity": 20, "outcome": "filled", "price": 4950, "filled": 15},
        {"symbol": "000003", "side": "buy", "quantity": 5, "outcome": "no_fill"},
        {"symbol": "000001", "side": "buy", "quantity": 1, "outcome": "rejected",
         "rejections": [{"reason": "max_position_weight", "detail": "x"}]},
        {"symbol": "000009", "side": "buy", "quantity": 3, "outcome": "failed"},
        {"symbol": "000002", "side": "buy", "quantity": 2, "outcome": "skipped"},
    ], status="place_failed")
    result = compare_day(records, _bars(DAY), DAY, COSTS)
    assert result.missing is None
    buy, sell, locked, rejected, failed, skipped = result.rows
    assert buy.status == "filled" and buy.filled_quantity == 10 and buy.average_price == Decimal(10100)
    assert buy.slippage == pytest.approx(0.01)
    assert buy.model_slippage == pytest.approx(((9800 + 10000 + 10600) / 3 - 10000) / 10000)
    assert buy.range_position == pytest.approx(300 / 800)
    assert buy.quantile == pytest.approx(triangular_cdf(Decimal(10100), Decimal(9800), Decimal(10000), Decimal(10600)))
    assert buy.seconds_to_fill == 30 and buy.backtest_fills is True
    assert buy.backtest_cost == COSTS.on(DAY).estimate(
        side=TradeSide.BUY, instrument=Instrument(market=Market.KR, symbol="000001", asset_class=AssetClass.STOCK),
        quantity=10, price=Decimal(10000))
    assert buy.estimated_cost == Decimal(15) and buy.fee is None
    assert sell.status == "partial" and sell.reason == "partial_fill" and sell.slippage == pytest.approx(0.01)
    assert sell.quantile is not None and sell.quantile > 0.5  # 시가보다 싸게 판 것은 나쁜 쪽
    assert locked.status == "unfilled" and locked.reason == "locked_up" and locked.backtest_fills is False
    assert rejected.status == "rejected" and rejected.reason == "max_position_weight"
    assert failed.status == "place_failed" and failed.reason == "BrokerError" and failed.missing == "no_bar"
    assert skipped.status == "not_placed" and skipped.reason == "not_submitted:place_failed"
    document = json.loads(json.dumps(result.to_document()))
    assert document["format"] == "roboframework.fill-compare" and document["rows"][0]["average_price"] == "10100"


def test_days_left_blank_with_a_reason() -> None:
    """회차 없음, 봉 없음, 체결 기록 전의 날은 줄 없이 까닭만 적는다.

    @doc: knowledge/semantic/design/EngineTrading.md#911-모의-체결과-백테스트의-견줌
    """
    orders = [{"symbol": "000001", "side": "buy", "quantity": 1, "outcome": "filled", "price": 10000}]
    assert compare_day(_journal(DAY, orders), _bars(DAY), DAY + timedelta(days=1), COSTS).missing == "no_run"
    assert compare_day(_journal(DAY, orders), _bars(DAY - timedelta(days=7)), DAY, COSTS).missing == "no_bars"
    blank = compare_day(_journal(DAY, orders, fills=False), _bars(DAY), DAY, COSTS)
    assert blank.missing == "no_fills" and blank.rows == ()


def test_triangular_cdf() -> None:
    """삼각 분포의 누적분포: 끝, 최빈값, 대칭, 납작한 봉.

    @doc: knowledge/semantic/design/EngineTrading.md#911-모의-체결과-백테스트의-견줌
    """
    a, c, b = Decimal(90), Decimal(100), Decimal(110)
    assert triangular_cdf(Decimal(80), a, c, b) == 0.0 and triangular_cdf(Decimal(120), a, c, b) == 1.0
    assert triangular_cdf(c, a, c, b) == pytest.approx(0.5)
    assert triangular_cdf(Decimal(95), a, c, b) == pytest.approx(0.125)
    assert triangular_cdf(Decimal(100), Decimal(100), Decimal(100), Decimal(100)) is None
    assert triangular_cdf(Decimal(95), Decimal(90), Decimal(90), Decimal(100)) == pytest.approx(0.75)


def _row(day: date, slippage: float, model: float = 0.0, filled: int = 10, quantity: int = 10) -> CompareRow:
    return CompareRow(day=day, client_order_id=f"{day}-{slippage}", symbol="000001", side="buy",
                      ordered_quantity=quantity, status="filled" if filled == quantity else "partial",
                      filled_quantity=filled, slippage=slippage, model_slippage=model, quantile=0.5,
                      backtest_fills=True)


def _month(per_day: int, days: int, slippage, model: float = 0.0, filled: int = 10) -> list[DayComparison]:
    start = date(2027, 1, 4)
    return [DayComparison(start + timedelta(days=index),
                          tuple(_row(start + timedelta(days=index), slippage(index, order), model, filled)
                                for order in range(per_day)))
            for index in range(days)]


def test_month_clusters_by_day_and_recommends_only_with_enough() -> None:
    """한 달: 날로 묶은 오차, 모자라면 권하지 않음, 후한 모델과 오차 안의 모델의 한 줄 말, 체결 실패의 권함.

    @doc: knowledge/semantic/design/EngineTrading.md#911-모의-체결과-백테스트의-견줌
    """
    # 날마다 같은 쪽으로 움직이는 미끄러짐: 주문으로 세면 오차가 작아 보이지만 날로 묶으면 크다.
    swing = _month(20, 20, lambda day, order: 0.003 if day % 2 else -0.003)
    summary = summarize(swing)
    assert summary.slippage.days == 20 and summary.slippage.orders == 400
    assert summary.slippage.mean == pytest.approx(0.0, abs=1e-12)
    assert summary.slippage.error == pytest.approx(0.003 * (20 / 19) ** 0.5 / 20 ** 0.5)
    assert summary.recommend == () and "match within error" in summary.verdict
    generous = summarize(_month(20, 20, lambda day, order: 0.0015 + (0.0002 if day % 2 else -0.0002)))
    assert generous.verdict.startswith("backtest fills look generous: actual minus triangular +15.0bp")
    assert any("generous" in text for text in generous.recommend)
    assert any(text.startswith("actual fills are 15.0bp per order worse") for text in generous.recommend)
    better = summarize(_month(20, 20, lambda day, order: -0.0015 + (0.0002 if day % 2 else -0.0002)))
    assert any(text.startswith("triangular fills are harsh by 15.0bp") for text in better.recommend)
    assert generous.quantile_spread == 0.0 and generous.statuses == {"filled": 400} and generous.no_fills_days == 0
    few = summarize(_month(5, MIN_DAYS - 1, lambda day, order: 0.0015 + (0.0002 if day % 2 else -0.0002)))
    assert few.recommend == () and len(few.reasons) == 2 and few.verdict.endswith("(too few to recommend)")
    short = summarize(_month(20, 20, lambda day, order: 0.0, filled=9))
    assert short.shortfall.mean == pytest.approx(0.1)
    assert any("not filled on the mock server" in text for text in short.recommend)
    document = json.loads(json.dumps(short.to_document()))
    assert document["format"] == "roboframework.fill-calibration" and document["shortfall"]["orders"] == 400
    with pytest.raises(ValueError, match="empty"):
        summarize([])


@pytest.fixture
def stored(tmp_path: Path) -> dict:
    """가짜 계좌 폴더의 일지와 저장된 원주가 일봉.

    @doc: knowledge/semantic/design/EngineTrading.md#911-모의-체결과-백테스트의-견줌
    """
    folder = tmp_path / "account"
    folder.mkdir()
    records = _journal(DAY, [{"symbol": "000001", "side": "buy", "quantity": 10, "outcome": "filled", "price": 10100}])
    records += _journal(DAY + timedelta(days=1), [
        {"symbol": "000001", "side": "buy", "quantity": 10, "outcome": "filled", "price": 10000}])
    (folder / "journal.jsonl").write_text("".join(json.dumps(line) + "\n" for line in records), encoding="utf-8")
    data = tmp_path / "data"
    store = RawDailyBarStore(data)
    for day, bar in ((DAY - timedelta(days=1), (10000, 10000, 10000, 10000)), (DAY, (10000, 10600, 9800, 10400)),
                     (DAY + timedelta(days=1), (10000, 10200, 9900, 10100))):
        made = _bar("000001", day, *bar)
        store.replace_day(Market.KR, day, [made], listed_shares={made.instrument: 1_000})
    env = {"ROBOFRAMEWORK_TRADING_DIR": str(folder), "ROBOFRAMEWORK_DATA_DIR": str(data)}
    return {"env": env, "journal": folder / "journal.jsonl"}


def test_compare_command(stored: dict, capsys: pytest.CaptureFixture[str]) -> None:
    """`compare --date`와 `--month`: 일지와 일봉만 읽고(증권사를 만들지 않음) JSON을 출력한다. 회차 없는 달은
    `no_run`, 틀린 날짜는 2. 일지는 그대로다.

    @doc: knowledge/semantic/design/EngineTrading.md#911-모의-체결과-백테스트의-견줌
    """
    before = stored["journal"].read_bytes()

    def no_broker(paths, market):
        raise AssertionError("compare must not make a broker")

    def run(*argv: str) -> int:
        return main(list(argv), environ=stored["env"], clock=lambda: datetime(2027, 1, 2, tzinfo=UTC),
                    broker_factory=no_broker)

    assert run("compare", "--date", "2026-12-28") == 0
    day = json.loads(capsys.readouterr().out)
    assert day["missing"] is None and day["rows"][0]["slippage"] == pytest.approx(0.01)
    assert run("compare", "--month", "2026-12") == 0
    month = json.loads(capsys.readouterr().out)
    assert [item["day"] for item in month["days"]] == ["2026-12-28", "2026-12-29"]
    assert month["summary"]["slippage"]["days"] == 2 and month["summary"]["recommend"] == []
    assert month["summary"]["reasons"]
    assert run("compare", "--month", "2027-01") == 0
    assert json.loads(capsys.readouterr().out) == {"month": "2027-01", "days": [], "summary": None, "missing": "no_run"}
    assert run("compare", "--date", "2026-13-01") == 2
    assert run("compare", "--month", "2026-1") == 2
    assert stored["journal"].read_bytes() == before


def test_corrected_order_fills_are_merged() -> None:
    """정정으로 증권사 주문 번호가 둘인 주문: 번호마다 마지막 `fill`을 골라 수량과 비용을 더하고 가격은 수량으로
    가중 평균한다(4주@10,100 + 6주@10,200 = 10주@10,160). 걸린 시간은 가장 늦은 통보, 비용 하나가 모르면 `null`.

    @doc: knowledge/semantic/design/EngineTrading.md#911-모의-체결과-백테스트의-견줌
    """
    records = _journal(DAY, [{"symbol": "000001", "side": "buy", "quantity": 10, "outcome": "filled", "price": 10100,
                              "filled": 2}])
    first = next(line for line in records if line["type"] == "fill")
    later = {**first, "filled_quantity": "4", "added_quantity": "2", "notified_at": _at(DAY, 9, 1, 40)}
    second = {**first, "order_id": "C001", "original_order_id": first["order_id"], "filled_quantity": "6",
              "added_quantity": "6", "average_price": "10200", "notified_at": _at(DAY, 9, 3), "estimated_cost": "20"}
    (row,) = compare_day([*records, later, second], _bars(DAY), DAY, COSTS).rows
    assert row.status == "filled" and row.filled_quantity == 10 and row.average_price == Decimal(10160)
    assert row.estimated_cost == Decimal(35) and row.fee is None and row.seconds_to_fill == 120
    known = {**second, "fee": "3"}
    (row,) = compare_day([*records, {**later, "fee": "1"}, known], _bars(DAY), DAY, COSTS).rows
    assert row.fee == Decimal(4)


def test_month_shows_orders_not_traded_and_days_without_fills() -> None:
    """한 달 요약과 한 줄 말에 거부·내지 않음·주문 실패의 수와 `no_fills` 날 수가 드러난다.

    @doc: knowledge/semantic/design/EngineTrading.md#911-모의-체결과-백테스트의-견줌
    """
    records = _journal(DAY, [
        {"symbol": "000001", "side": "buy", "quantity": 10, "outcome": "filled", "price": 10100},
        {"symbol": "000001", "side": "buy", "quantity": 1, "outcome": "rejected",
         "rejections": [{"reason": "max_position_weight", "detail": "x"}]},
        {"symbol": "000002", "side": "buy", "quantity": 3, "outcome": "failed"},
        {"symbol": "000002", "side": "buy", "quantity": 2, "outcome": "skipped"},
    ], status="place_failed")
    next_day = DAY + timedelta(days=1)
    blank = compare_day(_journal(next_day, [{"symbol": "000001", "side": "buy", "quantity": 1, "outcome": "filled",
                                             "price": 10000}], fills=False), _bars(next_day), next_day, COSTS)
    summary = summarize([compare_day(records, _bars(DAY), DAY, COSTS), blank])
    assert summary.statuses == {"filled": 1, "rejected": 1, "place_failed": 1, "not_placed": 1}
    assert summary.no_fills_days == 1 and summary.missing_days == {"2026-12-29": "no_fills"}
    assert "not traded: rejected 1, not_placed 1, place_failed 1; days without fills 1" in summary.verdict
    assert summary.to_document()["statuses"]["rejected"] == 1


def test_broken_journal_line_is_exit_1(stored: dict, capsys: pytest.CaptureFixture[str]) -> None:
    """모양이 틀린 기록 줄은 입력 오류(2)가 아니라 망가진 기록(1)이다.

    @doc: knowledge/semantic/design/EngineTrading.md#911-모의-체결과-백테스트의-견줌
    """
    with stored["journal"].open("a", encoding="utf-8") as stream:
        stream.write(json.dumps({"type": "decision", "at": _at(DAY, 9, 1), "run": "2026-12-28-daily",
                                 "request": {"client_order_id": "x"}, "approved": True}) + "\n")
    code = main(["compare", "--date", "2026-12-28"], environ=stored["env"],
                clock=lambda: datetime(2027, 1, 2, tzinfo=UTC))
    assert code == 1 and "stopped: JournalError" in capsys.readouterr().err


def test_stored_bar_error_is_not_blamed_on_the_journal(stored: dict, monkeypatch: pytest.MonkeyPatch,
                                                         capsys: pytest.CaptureFixture[str]) -> None:
    """저장된 일봉을 읽지 못한 것(`DailyBarError`, `StorageError`)은 멈춤(1)이지만 망가진 기록으로 적지 않는다.

    @doc: knowledge/semantic/design/EngineTrading.md#911-모의-체결과-백테스트의-견줌
    """
    from roboframework.storage.daily_bars import DailyBarError
    from roboframework.storage.files import StorageError

    for error in (DailyBarError("bad row"), StorageError("unreadable")):
        def broken(*args, error=error, **kwargs):
            raise error

        monkeypatch.setattr(RawDailyBarStore, "read_bars", broken)
        code = main(["compare", "--date", "2026-12-28"], environ=stored["env"],
                    clock=lambda: datetime(2027, 1, 2, tzinfo=UTC))
        err = capsys.readouterr().err
        assert code == 1 and f"stopped: {type(error).__name__}" in err and "JournalError" not in err


def test_compare_command_stops_on_broken_run_days_and_calendar_ends(stored: dict,
                                                                    capsys: pytest.CaptureFixture[str]) -> None:
    """회차 날짜가 깨진 기록은 `--date`로 불러도 1로 멈추고, 날짜 셈의 끝(0001-01-01, 9999-12-31)은 2다.

    @doc: knowledge/semantic/design/EngineTrading.md#911-모의-체결과-백테스트의-견줌
    """
    def run(*argv: str) -> int:
        return main(list(argv), environ=stored["env"], clock=lambda: datetime(2027, 1, 2, tzinfo=UTC),
                    broker_factory=lambda paths, market: None)

    assert run("compare", "--date", "0001-01-01") == 2
    assert run("compare", "--date", "9999-12-31") == 2
    good = stored["journal"].read_text(encoding="utf-8")
    broken = json.dumps({"type": "run_started", "at": "2026-12-30T09:00:00+09:00", "run": "x", "day": "2026-99-01"})
    stored["journal"].write_text(good + broken + "\n", encoding="utf-8")
    assert run("compare", "--date", "2026-12-28") == 1
    capsys.readouterr()


def test_runs_without_decisions_are_no_orders_without_reading_bars(stored: dict, monkeypatch: pytest.MonkeyPatch,
                                                                   capsys: pytest.CaptureFixture[str]) -> None:
    """회차는 있는데 `decision` 줄이 없는 날은 일봉과 관계없이 `no_orders`이고, 기록 전체에 `decision`이 없으면 일봉을
    읽지 않는다(명령과 API가 같은 함수).

    @doc: knowledge/semantic/design/EngineTrading.md#911-모의-체결과-백테스트의-견줌
    """
    stopped = [line for line in _journal(DAY + timedelta(days=2), []) if line["type"] != "decision"]
    assert compare_day(stopped, _bars(DAY + timedelta(days=2)), DAY + timedelta(days=2), COSTS).missing == "no_orders"
    stored["journal"].write_text("".join(json.dumps(line) + "\n" for line in stopped), encoding="utf-8")

    def never(*args, **kwargs):
        raise AssertionError("daily bars must not be read")

    monkeypatch.setattr(RawDailyBarStore, "read_bars", never)
    assert main(["compare", "--date", "2026-12-30"], environ=stored["env"],
                clock=lambda: datetime(2027, 1, 2, tzinfo=UTC), broker_factory=lambda paths, market: None) == 0
    assert json.loads(capsys.readouterr().out)["missing"] == "no_orders"
    assert main(["compare", "--month", "2026-12"], environ=stored["env"],
                clock=lambda: datetime(2027, 1, 2, tzinfo=UTC), broker_factory=lambda paths, market: None) == 0
    month = json.loads(capsys.readouterr().out)
    assert month["summary"]["missing_days"] == {"2026-12-30": "no_orders"}
