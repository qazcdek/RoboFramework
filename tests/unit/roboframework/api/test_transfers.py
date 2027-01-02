"""입출금 기록 API(`POST /v1/accounts/{account}/transfers`) 단위 시험.

@doc: knowledge/semantic/design/EngineApi.md#232-post-v1accountsaccounttransfers
"""

from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

import pytest

from roboframework.api.app import create_app
from roboframework.api.settings import ApiSettings
from roboframework.broker import AccountMode, AccountSnapshot, CashBalance
from roboframework.market import Currency
from roboframework.trading.journal import OrderJournal
from roboframework.trading.live_permit import record_account
from roboframework.trading.records import encode_snapshot
from fastapi.testclient import TestClient

TOKEN = "test-token-for-transfers"
NOW = datetime(2027, 1, 1, 9, 0, tzinfo=UTC)


def _client(tmp_path: Path, *, live_dir: Path | None = None) -> TestClient:
    paper = tmp_path / "paper"
    paper.mkdir(exist_ok=True)
    settings = ApiSettings(
        trading_dir=paper,
        targets_dir=tmp_path / "targets",
        risk_settings=None,
        live_trading_dir=live_dir,
    )
    app = create_app(settings, token=TOKEN, clock=lambda: NOW)
    return TestClient(app, base_url="http://127.0.0.1")


def _auth() -> dict[str, str]:
    return {"Authorization": f"Bearer {TOKEN}"}


def _seed_journal(folder: Path, mode: AccountMode) -> None:
    journal = OrderJournal(folder)
    snap = AccountSnapshot(
        mode=mode,
        balances=[CashBalance(currency=Currency.KRW, cash=Decimal(5_000_000), available=Decimal(5_000_000))],
        positions=[],
        open_orders=[],
        taken_at=NOW,
    )
    journal.append("adopted", at=NOW, snapshot=encode_snapshot(snap), baseline_equity="5000000", note="init")


def test_records_paper_deposit_and_withdrawal(tmp_path: Path) -> None:
    """모의 계좌 입금·출금을 `transfer` 줄로 남긴다.

    @doc: knowledge/semantic/design/EngineApi.md#232-post-v1accountsaccounttransfers
    """
    client = _client(tmp_path)
    _seed_journal(tmp_path / "paper", AccountMode.PAPER)
    dep = client.post("/v1/accounts/paper/transfers", headers=_auth(), json={"amount": "1000000", "note": "입금"})
    assert dep.status_code == 201
    assert dep.json() == {
        "status": "ok",
        "account": "paper",
        "amount": "1000000",
        "note": "입금",
        "recorded_at": NOW.isoformat(),
    }
    wd = client.post("/v1/accounts/paper/transfers", headers=_auth(), json={"amount": "-500000"})
    assert wd.status_code == 201 and wd.json()["amount"] == "-500000" and wd.json()["note"] == ""
    idem_headers = {**_auth(), "Idempotency-Key": "req-001"}
    first = client.post("/v1/accounts/paper/transfers", headers=idem_headers, json={"amount": "10000", "note": "중복"})
    assert first.status_code == 201 and first.json()["request_id"] == "req-001"
    replay = client.post("/v1/accounts/paper/transfers", headers=idem_headers, json={"amount": "10000", "note": "중복"})
    assert replay.status_code == 200 and replay.json()["duplicate"] is True and replay.json()["recorded_at"] == first.json()["recorded_at"]
    conflict = client.post("/v1/accounts/paper/transfers", headers=idem_headers, json={"amount": "20000", "note": "중복"})
    assert conflict.status_code == 409 and conflict.json()["error"]["code"] == "idempotency_conflict"
    bad_key = client.post("/v1/accounts/paper/transfers", headers={**_auth(), "Idempotency-Key": "bad key!"}, json={"amount": "1"})
    assert bad_key.status_code == 400 and bad_key.json()["error"]["code"] == "invalid_request"
    transfers = [r for r in OrderJournal(tmp_path / "paper").records() if r["type"] == "transfer"]
    assert [(t["amount"], t["note"]) for t in transfers] == [("1000000", "입금"), ("-500000", ""), ("10000", "중복")]


def test_records_live_transfer_and_refuses_wrong_folder(tmp_path: Path) -> None:
    """실전 계좌 입출금은 정상 기록하고, 다른 계좌 폴더는 409로 거부한다.

    @doc: knowledge/semantic/design/EngineApi.md#232-post-v1accountsaccounttransfers
    """
    live = tmp_path / "live"
    live.mkdir(mode=0o700)
    record_account(live / "account.json", "a" * 64)
    _seed_journal(live, AccountMode.LIVE)
    client = _client(tmp_path, live_dir=live)
    ok = client.post("/v1/accounts/live/transfers", headers=_auth(), json={"amount": "2000000", "note": "실전입금"})
    assert ok.status_code == 201 and ok.json()["account"] == "live"

    # account.json 없는 폴더나 모의 폴더와 겹치면 409로 거부한다.
    bad = tmp_path / "bad_live"
    bad.mkdir()
    _seed_journal(bad, AccountMode.PAPER)
    bad_client = _client(tmp_path, live_dir=bad)
    refused = bad_client.post("/v1/accounts/live/transfers", headers=_auth(), json={"amount": "1000"})
    assert refused.status_code == 409 and refused.json()["error"]["code"] == "wrong_account"

    # account.json이 있어도 장부가 모의 계좌면 500이 아닌 409 wrong_account로 거부한다(wrong.value 회귀 방지).
    mixed = tmp_path / "mixed_live"
    mixed.mkdir(mode=0o700)
    record_account(mixed / "account.json", "b" * 64)
    _seed_journal(mixed, AccountMode.PAPER)
    mixed_res = _client(tmp_path, live_dir=mixed).post("/v1/accounts/live/transfers", headers=_auth(), json={"amount": "1000"})
    assert mixed_res.status_code == 409 and mixed_res.json()["error"]["code"] == "wrong_account"


@pytest.mark.parametrize(
    "payload",
    [
        {},
        {"amount": 1000},
        {"amount": True},
        {"amount": "0"},
        {"amount": "1,000"},
        {"amount": "1000", "note": "bad\nline"},
        {"amount": "1000", "note": "[자동보정] 위조"},
        {"amount": "1000", "extra": "x"},
    ],
)
def test_rejects_invalid_transfer_bodies(tmp_path: Path, payload: dict) -> None:
    """잘못된 금액·제어 문자·모르는 키는 400으로 거부한다.

    @doc: knowledge/semantic/design/EngineApi.md#232-post-v1accountsaccounttransfers
    """
    client = _client(tmp_path)
    response = client.post("/v1/accounts/paper/transfers", headers=_auth(), json=payload)
    assert response.status_code == 400 and response.json()["error"]["code"] == "invalid_request"


def test_rejects_missing_token_unknown_account_and_locked_journal(tmp_path: Path) -> None:
    """토큰 없음(401), 없는 계좌(404), 실전 미설정(503), 장부 잠김(409)을 구분한다.

    @doc: knowledge/semantic/design/EngineApi.md#232-post-v1accountsaccounttransfers
    """
    client = _client(tmp_path)
    assert client.post("/v1/accounts/paper/transfers", json={"amount": "1000"}).status_code == 401
    assert client.post("/v1/accounts/unknown/transfers", headers=_auth(), json={"amount": "1000"}).status_code == 404
    assert client.post("/v1/accounts/live/transfers", headers=_auth(), json={"amount": "1000"}).status_code == 503
    not_adopted = client.post("/v1/accounts/paper/transfers", headers=_auth(), json={"amount": "1000"})
    assert not_adopted.status_code == 409 and not_adopted.json()["error"]["code"] == "not_adopted"

    journal = OrderJournal(tmp_path / "paper")
    with journal.lock():
        locked = client.post("/v1/accounts/paper/transfers", headers=_auth(), json={"amount": "1000"})
        assert locked.status_code == 409 and locked.json()["error"]["code"] == "journal_locked"
