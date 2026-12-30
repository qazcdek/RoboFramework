"""미국 모의 보유 저장본이 계좌 API에 붙는 경계의 시험.

@doc: knowledge/semantic/design/EngineApi.md#2311-경로
"""

import json
from pathlib import Path

import pytest

from roboframework.trading.paper_holdings import US_PAPER_HOLDINGS_FILE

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
