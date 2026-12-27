"""가짜 파일로 계좌 조회와 두 계좌를 멈추는 API를 확인한다.

@doc: knowledge/semantic/design/EngineApi.md#6-테스트
"""

import json
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import UTC, date, datetime
from threading import Event

from fastapi.testclient import TestClient
import pytest

from roboframework.api import account_stops
from roboframework.api.app import create_app
from roboframework.api.settings import ApiSettings
from roboframework.services.trading import TradingDayState
from roboframework.trading.accounts import AccountPaths
from roboframework.trading.live_permit import record_account
from roboframework.trading.live_stop import LiveStop

_AT = datetime(2026, 12, 28, tzinfo=UTC)
_TOKEN = "fake-local-test-token"


def _client(settings):
    return TestClient(create_app(settings, token=_TOKEN, clock=lambda: _AT),
                      base_url="http://localhost", headers={"Authorization": f"Bearer {_TOKEN}"})


# @doc: knowledge/semantic/design/EngineApi.md#6-테스트
@pytest.fixture
def accounts(tmp_path):
    paper, live, live_halt, telegram, permit = (tmp_path / name for name in ("paper", "live", "halt", "telegram", "permit"))
    for folder in (paper, live, live_halt, telegram, permit):
        folder.mkdir(mode=0o700)
    risk = paper / "risk.toml"
    risk.write_text('max_position_weight = "0.5"\n')
    record_account(live / "account.json", "a" * 64)
    return ApiSettings(trading_dir=paper, risk_settings=risk, live_trading_dir=live, live_halt_dir=live_halt,
                       live_telegram_dir=telegram, live_permit_dir=permit)


# @doc: knowledge/semantic/design/EngineApi.md#6-테스트
def test_legacy_paper_and_scoped_reads(accounts):
    client = _client(accounts)
    for old, suffix in (("account", "balance"), ("targets/latest", "targets/latest"), ("orders", "orders"),
                        ("history", "history"), ("safety", "safety"), ("auto-trading", "auto-trading")):
        old_body = client.get(f"/v1/{old}").json()
        assert client.get(f"/v1/accounts/paper/{suffix}").json() == {**old_body, "account": "paper"}
        assert client.get(f"/v1/{old}?account=live").status_code == 400
    assert client.get("/v1/accounts/live/balance").json()["status"] == "empty"
    assert client.get("/v1/accounts/live/orders").json()["status"] == "empty"
    assert client.get("/v1/accounts/live/history").json()["status"] == "empty"
    assert client.get("/v1/accounts/other/balance").json()["error"]["code"] == "unknown_account"
    assert client.get("/v1/accounts/paper/today").status_code == 404


# @doc: knowledge/semantic/design/EngineApi.md#6-테스트
def test_missing_live_paths_are_not_reported_as_off(accounts):
    settings = replace(accounts, live_trading_dir=None, live_halt_dir=None)
    client = _client(settings)
    balance = client.get("/v1/accounts/live/balance")
    assert (balance.status_code, balance.json()["account"]) == (503, "live")
    safety = client.get("/v1/accounts/live/safety").json()
    assert (safety["status"], safety["halted"], safety["used"]) == ("broken", None, None)
    today = client.get("/v1/accounts/live/today").json()
    assert today["day"] == "2026-12-28"
    assert all(today[key]["state"] is None for key in ("question", "order", "lock"))
    assert today["permit"]["state"] == "none"


# @doc: knowledge/semantic/design/EngineApi.md#6-테스트
def test_paper_folder_cannot_be_read_or_changed_as_live(accounts):
    client = _client(replace(accounts, live_trading_dir=accounts.trading_dir))
    assert client.get("/v1/accounts/live/balance").json()["status"] == "broken"
    assert client.get("/v1/accounts/live/auto-trading").json()["enabled"] is None
    response = client.put("/v1/accounts/live/auto-trading", json={"enabled": False})
    assert response.status_code == 500
    assert not (accounts.trading_dir / "auto_trading.json").exists()
    assert str(accounts.trading_dir) not in response.text


# @doc: knowledge/semantic/design/EngineApi.md#6-테스트
def test_today_reads_dates_and_lock_without_writing(accounts):
    paths = AccountPaths(accounts.live_trading_dir)
    paths.service_days_dir.mkdir(parents=True)
    path = paths.service_days_dir / "2026-12-28.json"
    path.write_text(TradingDayState(day=date(2026, 12, 27), account="live", approval="approved").to_json())
    LiveStop(paths).lock("fake-run", "place_failed", "fake failure", _AT)
    client = _client(accounts)
    result = client.get("/v1/accounts/live/today").json()
    assert result["status"] == "empty" and result["question"]["state"] == "not_asked"
    assert result["order"]["state"] == "not_yet" and result["lock"]["cause"] == "place_failed"
    assert not paths.lock_file.exists()
    path.write_text("{")
    paths.live_stop_file.write_text("{")
    broken = client.get("/v1/accounts/live/today").json()
    assert broken["status"] == "broken" and broken["question"]["state"] is None
    assert broken["lock"] == {"state": "locked", "since": None, "cause": "unreadable", "message": None}


# @doc: knowledge/semantic/design/EngineApi.md#6-테스트
def test_stop_checks_each_account_even_if_one_cannot_be_stopped(accounts):
    paper_halt, live_halt = accounts.risk_settings.parent / "HALT", accounts.live_halt_dir / "HALT"
    client = _client(replace(accounts, live_halt_dir=accounts.risk_settings.parent))
    failed = client.post("/v1/safety/stop")
    assert failed.status_code == 500 and failed.json()["error"]["code"] == "stop_live_not_applied"
    assert failed.json()["accounts"]["live"]["code"] == "halt_file_shared" and paper_halt.is_file()
    client = _client(accounts)
    both = client.post("/v1/safety/stop").json()["accounts"]
    assert both["paper"]["already_halted"] is True and both["live"]["stopped"] is True
    assert live_halt.is_file()
    assert client.get("/v1/accounts/live/safety").json()["halted"] is True
    accounts.risk_settings.write_text('unreadable')
    assert client.post("/v1/safety/stop").json()["error"]["code"] == "stop_failed_settings_broken"
    assert live_halt.is_file()


# @doc: knowledge/semantic/design/EngineApi.md#6-테스트
def test_disabling_both_turns_off_live_when_paper_is_already_off(accounts):
    live = accounts.live_trading_dir / "auto_trading.json"
    live.write_text(json.dumps({"enabled": True, "changed_at": _AT.isoformat(), "changed_by": "command", "reason": None}))
    client = _client(accounts)
    assert client.put("/v1/accounts/paper/auto-trading", json={"enabled": False}).status_code == 200
    assert client.get("/v1/accounts/live/auto-trading").json()["enabled"] is True
    assert client.put("/v1/accounts/live/auto-trading", json={"enabled": True}).status_code == 409
    result = client.put("/v1/auto-trading", json={"enabled": False})
    assert result.status_code == 200
    assert result.json()["accounts"] == {
        "paper": {"enabled": False, "code": None}, "live": {"enabled": False, "code": None},
    }
    live.unlink()
    live.symlink_to(accounts.trading_dir / "auto_trading.json")
    failure = client.put("/v1/auto-trading", json={"enabled": False})
    assert failure.status_code == 500 and failure.json()["error"]["code"] == "auto_trading_partial"
    assert live.is_symlink()


# @doc: knowledge/semantic/design/EngineApi.md#6-테스트
def test_stop_timeout_does_not_block_other_routes_or_queue_more_than_one_retry(accounts, monkeypatch):
    entered, release, retried = Event(), Event(), Event()
    slow_halt = accounts.live_halt_dir / "HALT"
    calls = []
    original = account_stops.halt

    def wait_for_disk(path, **kwargs):
        if path == slow_halt:
            calls.append(path)
            if len(calls) == 1:
                entered.set()
                assert release.wait(5)
            else:
                retried.set()
        return original(path, **kwargs)

    monkeypatch.setattr(account_stops, "halt", wait_for_disk)
    monkeypatch.setattr(account_stops, "_TIMEOUT", 0.2)
    client = _client(accounts)
    with ThreadPoolExecutor(max_workers=5) as pool:
        first = pool.submit(client.post, "/v1/safety/stop")
        try:
            assert entered.wait(2)
            copies = [pool.submit(client.post, "/v1/safety/stop") for _ in range(4)]
            assert client.get("/v1/health").status_code == 200
            for request in [first, *copies]:
                answer = request.result(timeout=3).json()
                assert answer["error"]["code"] == "stop_unconfirmed"
                assert answer["accounts"]["paper"]["stopped"] is True
                assert answer["accounts"]["live"]["stopped"] is None
            assert len(calls) == 1
        finally:
            release.set()
    assert retried.wait(2) and len(calls) == 2


# @doc: knowledge/semantic/design/EngineApi.md#6-테스트
def test_live_fill_compare_uses_only_the_live_journal(accounts, tmp_path):
    client = _client(replace(accounts, data_dir=tmp_path))
    result = client.get("/v1/accounts/live/fill-compare/day?date=2026-12-28")
    assert result.status_code == 200 and result.json()["account"] == "live"
    assert result.json()["rows"] == []
    AccountPaths(accounts.live_trading_dir).journal_file.write_text("{\n")
    failure = client.get("/v1/accounts/live/fill-compare/day")
    assert failure.json()["error"]["code"] == "fill_compare_unreadable"
    assert str(accounts.live_trading_dir) not in failure.text
    wrong = _client(replace(accounts, data_dir=tmp_path, live_trading_dir=accounts.trading_dir))
    assert wrong.get("/v1/accounts/live/fill-compare/day").json()["error"]["code"] == "account_folder_wrong"
