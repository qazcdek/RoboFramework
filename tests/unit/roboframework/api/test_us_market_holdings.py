"""미국 모의 보유 저장본이 계좌 API에 붙는 경계의 시험.

@doc: knowledge/semantic/design/EngineApi.md#2311-경로
"""

import json
import stat
from collections import deque
from pathlib import Path

import pytest

from roboframework.trading.cli import main
from roboframework.trading.paper_holdings import US_PAPER_HOLDINGS_FILE
from tests.unit.roboframework.broker.test_kis_us import _ACCOUNT, _APP_KEY, _APP_SECRET, _TOKEN, _PaperHttp, _json, _page, _row

_SCOPED = "/v1/accounts/paper/balance"
_STARTED = "2026-12-24T04:00:00+00:00"
_FINISHED = "2026-12-24T04:00:02+00:00"
_EARLIER = "2026-12-24T00:00:00+00:00"
_APPLE = {"symbol": "AAPL", "name": "애플", "exchange": "NASD", "quantity": "1.25", "value_usd": "246.75"}


def _save(folder: Path, positions: list[dict], **changes: object) -> Path:
    document = {
        "version": 1, "account": "paper", "started_at": _STARTED, "finished_at": _FINISHED,
        "positions": positions, **changes,
    }
    path = folder / US_PAPER_HOLDINGS_FILE
    path.write_text(json.dumps(document), encoding="utf-8")
    return path


def test_us_market_snapshot_is_additive_only_for_the_scoped_paper_balance(engine) -> None:
    """@doc: knowledge/semantic/design/EngineApi.md#2311-경로"""
    engine["adopt"]()
    client = engine["client"]()
    legacy = client.get("/v1/account").json()
    domestic = client.get(_SCOPED).json()
    assert domestic == {**legacy, "account": "paper"}
    path = _save(engine["folder"], [_APPLE, {**_APPLE, "exchange": "NYSE", "name": None, "value_usd": "0.05"}])
    before = path.read_bytes()

    response = client.get(_SCOPED)
    assert response.status_code == 200
    body = response.json()
    mixed = body.pop("market_snapshot")

    assert body == domestic
    assert mixed == {
        "us_status": "ok", "us_as_of": _FINISHED, "usd_krw_rate": None,
        "balances": [
            {"currency": "KRW", "cash": domestic["cash"], "holdings_value": domestic["holdings_value"]},
            {"currency": "USD", "cash": None, "holdings_value": "246.8"},
        ],
        "positions": [
            {"market": "KR", "name": None, "symbol": "000002", "exchange": None,
             "quantity": "100", "currency": "KRW", "value": domestic["positions"][0]["value"]},
            {"market": "US", "name": "애플", "symbol": "AAPL", "exchange": "NASDAQ",
             "quantity": "1.25", "currency": "USD", "value": "246.75"},
            {"market": "US", "name": None, "symbol": "AAPL", "exchange": "NYSE",
             "quantity": "1.25", "currency": "USD", "value": "0.05"},
        ],
    }
    assert client.get("/v1/account").json() == legacy
    live = client.get("/v1/accounts/live/balance")
    assert live.status_code == 503 and "market_snapshot" not in live.json()
    assert path.read_bytes() == before


@pytest.mark.parametrize(
    ("rows", "total"),
    [([], "0"), ([{**_APPLE, "value_usd": "0"}], "0"), ([_APPLE, {**_APPLE, "symbol": "META", "value_usd": None}], None)],
)
def test_us_market_snapshot_preserves_empty_zero_and_missing_values(engine, rows, total) -> None:
    """@doc: knowledge/semantic/design/EngineApi.md#2311-경로"""
    engine["adopt"]()
    _save(engine["folder"], rows)
    snapshot = engine["client"]().get(_SCOPED).json()["market_snapshot"]
    assert snapshot["us_status"] == "ok"
    assert snapshot["balances"][1] == {"currency": "USD", "cash": None, "holdings_value": total}
    assert [p["value"] for p in snapshot["positions"] if p["market"] == "US"] == [r["value_usd"] for r in rows]


@pytest.mark.parametrize("failure", ["other_account", "duplicate_row", "duplicate_key", "reversed_time", "surrogate", "symlink"])
def test_us_market_snapshot_failure_preserves_domestic_data(engine, failure, tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/EngineApi.md#2311-경로"""
    engine["adopt"]()
    folder = engine["folder"]
    client = engine["client"]()
    domestic = client.get(_SCOPED).json()
    path = _save(folder, [_APPLE])
    if failure == "other_account":
        _save(folder, [_APPLE], account="live")
    elif failure == "duplicate_row":
        _save(folder, [_APPLE, _APPLE])
    elif failure == "duplicate_key":
        path.write_text(path.read_text().replace('"version": 1', '"version": 1, "version": 1'))
    elif failure == "reversed_time":
        _save(folder, [_APPLE], finished_at=_EARLIER)
    elif failure == "surrogate":
        _save(folder, [{**_APPLE, "name": chr(0xD800)}])
    else:
        outside = tmp_path / "outside.json"
        path.rename(outside)
        path.symlink_to(outside)

    response = client.get(_SCOPED)
    assert response.status_code == 200
    body = response.json()
    snapshot = body.pop("market_snapshot")
    assert body == domestic
    assert (snapshot["us_status"], snapshot["us_as_of"]) == ("broken", None)
    assert snapshot["balances"][1] == {"currency": "USD", "cash": None, "holdings_value": None}
    assert [p["market"] for p in snapshot["positions"]] == ["KR"]
    assert str(folder) not in response.text


def test_refresh_us_paper_holdings_writes_the_snapshot_read_by_the_api(engine, capsys) -> None:
    """@doc: knowledge/semantic/design/EngineApi.md#2311-경로"""
    engine["adopt"]()
    folder = engine["folder"]
    journal = folder / "journal.jsonl"
    domestic = journal.read_bytes()
    http = _PaperHttp()
    http.responses["NASD"] = deque([_page(_row("AAPL", ovrs_item_name="애플"))])
    environ = {"ROBOFRAMEWORK_TRADING_DIR": str(folder)}
    secrets = {
        "KIS_PAPER_APP_KEY": _APP_KEY, "KIS_PAPER_APP_SECRET": _APP_SECRET,
        "KIS_PAPER_ACCOUNT_NO": f"{_ACCOUNT}-01",
    }

    def refresh() -> int:
        return main(["paper-us-holdings"], environ=environ, clock=lambda: http.now, http=http, lookup=secrets.get)

    assert refresh() == 0
    path = folder / US_PAPER_HOLDINGS_FILE
    original = path.read_bytes()
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert stat.S_IMODE((folder / "kis_us_holdings_token.json").stat().st_mode) == 0o600
    client = engine["client"]()
    snapshot = client.get(_SCOPED).json()["market_snapshot"]
    assert snapshot["us_status"] == "ok"
    assert snapshot["us_as_of"] == "2027-01-04T14:00:04+00:00"
    assert snapshot["positions"][1] == {
        "market": "US", "symbol": "AAPL", "name": "애플", "exchange": "NASDAQ",
        "quantity": "1.25", "currency": "USD", "value": "23.5956790125",
    }
    assert snapshot["balances"][1] == {"currency": "USD", "cash": None, "holdings_value": "23.5956790125"}

    http.responses = {
        "NASD": deque([_page()]), "NYSE": deque([_page()]),
        "AMEX": deque([_json({"rt_cd": "0", "output2": []}, continuation="D")]),
    }
    assert refresh() == 1
    assert path.read_bytes() == original
    assert client.get(_SCOPED).json()["market_snapshot"] == snapshot
    assert journal.read_bytes() == domestic
    assert len(http.tokens) == 1
    assert [len(calls) for calls in http.reads.values()] == [2, 2, 2]
    output = capsys.readouterr()
    assert "1 positions" in output.out
    assert "KisBrokerError" in output.err
    for secret in (_APP_KEY, _APP_SECRET, _ACCOUNT, _TOKEN):
        assert secret not in output.out + output.err
        assert secret.encode() not in original


@pytest.mark.parametrize("unsafe_folder", ["live_selection", "live_marker", "linked_token"])
def test_us_paper_refresh_rejects_an_unsafe_destination_before_broker_access(
    engine, tmp_path: Path, unsafe_folder: str, capsys,
) -> None:
    """@doc: knowledge/semantic/design/EngineTrading.md#94-명령"""
    folder = engine["folder"]
    folder.mkdir()
    environ = {"ROBOFRAMEWORK_TRADING_DIR": str(folder)}
    if unsafe_folder == "live_selection":
        environ["ROBOFRAMEWORK_ACCOUNT"] = "live"
    elif unsafe_folder == "live_marker":
        (folder / "account.json").write_text("{}", encoding="utf-8")
    else:
        (folder / "kis_us_holdings_token.json").symlink_to(tmp_path / "other-token.json")

    def lookup(name: str) -> str:
        pytest.fail(f"unsafe refresh reached the {name} secret lookup")

    assert main(["paper-us-holdings"], environ=environ, lookup=lookup) == 1
    assert "stopped:" in capsys.readouterr().err
    assert not (folder / US_PAPER_HOLDINGS_FILE).exists()


def test_usd_krw_rate_snapshot_is_shown_and_broken_rate_preserves_holdings(engine) -> None:
    """유효한 `usd_krw_rate.json`은 `market_snapshot`에 담고, 오래된 값과 깨진 파일은 안전하게 다룬다.

    @doc: knowledge/semantic/design/EngineApi.md#2311-경로
    """
    from datetime import UTC, datetime
    from decimal import Decimal
    from roboframework.allocation.fx import FxQuote
    from roboframework.trading.paper_holdings import USD_KRW_RATE_FILE, publish_usd_krw_rate, read_usd_krw_rate

    engine["adopt"]()
    folder = engine["folder"]
    _save(folder, [_APPLE])
    newer = FxQuote(krw_per_usd=Decimal("1326.8"), as_of=datetime(2027, 1, 1, 10, 0, tzinfo=UTC), source="fmp")
    older = FxQuote(krw_per_usd=Decimal("1310.5"), as_of=datetime(2026, 12, 31, 10, 0, tzinfo=UTC), source="fmp")
    publish_usd_krw_rate(folder, newer)
    publish_usd_krw_rate(folder, older)
    assert read_usd_krw_rate(folder) == newer

    snap = engine["client"]().get(_SCOPED).json()["market_snapshot"]
    assert snap["usd_krw_rate"] == "1326.8"
    assert snap["usd_krw_as_of"] == newer.as_of.isoformat()
    assert snap["usd_krw_source"] == "fmp"

    (folder / USD_KRW_RATE_FILE).write_text("{broken", encoding="utf-8")
    broken_snap = engine["client"]().get(_SCOPED).json()["market_snapshot"]
    assert broken_snap["us_status"] == "ok"
    assert broken_snap["usd_krw_rate"] is None
    assert "usd_krw_as_of" not in broken_snap
