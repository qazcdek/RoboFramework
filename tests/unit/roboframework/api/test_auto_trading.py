"""자동 투자 스위치 경로(2.19~2.20)의 단위 테스트. 외부 API를 부르지 않는다.

@doc: knowledge/semantic/design/EngineApi.md#219-get-v1auto-trading
"""

import json
import os
from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient

from roboframework.broker import AccountMode
from roboframework.trading import OrderJournal
from roboframework.trading.accounts import AccountPaths
from roboframework.trading.auto_switch import read_auto_switch

NOW = datetime(2026, 12, 28, 0, 10, tzinfo=UTC)
LATER = datetime(2026, 12, 28, 0, 20, tzinfo=UTC)
OFF = {"enabled": False, "reason": "연말 휴가"}


@pytest.fixture
def switch(engine):
    """받아들인 계좌 폴더와, 시각을 옮길 수 있는 앱.

    @doc: knowledge/semantic/design/EngineApi.md#6-테스트
    """
    engine["adopt"]()
    now = {"at": NOW}
    client = engine["client"](clock=lambda: now["at"])
    return {"client": client, "now": now, "paths": AccountPaths(engine["folder"]), "engine": engine}


def test_missing_and_broken_file(switch) -> None:
    """파일이 없으면 켜짐(나머지 null), 망가졌으면 꺼짐과 problem이다.

    @doc: knowledge/semantic/design/EngineApi.md#219-get-v1auto-trading
    """
    client, paths = switch["client"], switch["paths"]
    assert client.get("/v1/auto-trading").json() == {
        "enabled": True, "changed_at": None, "changed_by": None, "reason": None, "problem": None}  # fmt: skip
    paths.auto_trading_file.write_text("{", encoding="utf-8")
    broken = client.get("/v1/auto-trading").json()
    assert broken["enabled"] is False and "auto_trading.json" in broken["problem"]
    assert broken["changed_at"] is None and broken["changed_by"] is None and broken["reason"] is None


def test_turn_off_and_on(switch) -> None:
    """끄고 켜면 같은 모양으로 답하고 바꾼 곳은 app이다. 같은 상태면 200이고 changed_at은 그대로다.

    @doc: knowledge/semantic/design/EngineApi.md#220-put-v1auto-trading
    """
    client, now = switch["client"], switch["now"]
    off = client.put("/v1/auto-trading", json=OFF)
    assert off.status_code == 200
    assert off.json() == {"enabled": False, "changed_at": NOW.isoformat(), "changed_by": "app",
                          "reason": "연말 휴가", "problem": None}  # fmt: skip
    assert client.get("/v1/auto-trading").json() == off.json()
    assert read_auto_switch(switch["paths"]).enabled is False  # 매매가 읽는 파일
    now["at"] = LATER
    same = client.put("/v1/auto-trading", json={"enabled": False})
    assert same.status_code == 200 and same.json() == off.json()
    on = client.put("/v1/auto-trading", json={"enabled": True, "reason": None})
    assert on.status_code == 200 and on.json()["enabled"] is True and on.json()["changed_at"] == LATER.isoformat()
    assert on.json()["reason"] is None


def test_turning_on_keeps_the_emergency_halt(switch) -> None:
    """켜기는 긴급 정지를 풀지 않는다.

    @doc: knowledge/semantic/design/EngineApi.md#220-put-v1auto-trading
    """
    client = switch["client"]
    assert client.post("/v1/safety/stop", json={"reason": "점검"}).json()["stopped"] is True
    client.put("/v1/auto-trading", json=OFF)
    assert client.put("/v1/auto-trading", json={"enabled": True}).status_code == 200
    assert client.get("/v1/safety").json()["halted"] is True


def test_live_account_refuses_turning_on(switch) -> None:
    """실계좌에서 켜기는 409 live_account이고 끄기는 받는다.

    @doc: knowledge/semantic/design/EngineApi.md#220-put-v1auto-trading
    """
    client = switch["client"]
    client.put("/v1/auto-trading", json=OFF)
    journal = OrderJournal(switch["engine"]["folder"])
    [adopted] = [r for r in journal.records() if r["type"] == "adopted"]
    with journal.lock():
        journal.append("adopted", at=LATER, **{k: v for k, v in adopted.items() if k not in ("type", "at")}
                       | {"snapshot": adopted["snapshot"] | {"mode": AccountMode.LIVE.value}})  # fmt: skip
    refused = client.put("/v1/auto-trading", json={"enabled": True})
    assert refused.status_code == 409 and refused.json()["error"]["code"] == "live_account"
    assert client.get("/v1/auto-trading").json()["enabled"] is False
    assert client.put("/v1/auto-trading", json={"enabled": False, "reason": "다시"}).status_code == 200


def test_needs_the_token(switch) -> None:
    """토큰 없이는 읽지도 바꾸지도 못하고 파일은 그대로다.

    @doc: knowledge/semantic/design/EngineApi.md#220-put-v1auto-trading
    """
    app = switch["client"].app
    anonymous = TestClient(app, base_url="http://127.0.0.1:8731")
    wrong = TestClient(app, base_url="http://127.0.0.1:8731", headers={"authorization": "Bearer nope-nope-nope-nope"})
    for client in (anonymous, wrong):
        assert client.put("/v1/auto-trading", json=OFF).status_code == 401
        assert client.get("/v1/auto-trading").status_code == 401
    assert not switch["paths"].auto_trading_file.exists()


def test_bad_bodies_unwritable_and_not_configured(switch, engine, tmp_path) -> None:
    """틀린 본문은 400, 쓰지 못하면 500 auto_trading_unwritable, 계좌 폴더가 없으면 503 not_configured다.

    @doc: knowledge/semantic/design/EngineApi.md#220-put-v1auto-trading
    """
    client = switch["client"]
    for body in (b"{", b"[]", b'{"enabled": "false"}', b"{}", b'{"enabled": true, "extra": 1}',
                 b'{"enabled": true, "reason": 3}', json.dumps({"enabled": True, "reason": "x" * 201}).encode(),
                 b'{"enabled": false, "reason": "a\\u0000b"}', b"[" * 100_000):  # fmt: skip
        response = client.put("/v1/auto-trading", content=body, headers={"content-type": "application/json"})
        assert response.status_code == 400 and response.json()["error"]["code"] == "bad_request", body[:30]
    assert not switch["paths"].auto_trading_file.exists()

    if os.geteuid() != 0:
        folder = switch["paths"].folder
        folder.chmod(0o500)
        try:
            response = client.put("/v1/auto-trading", json=OFF)
        finally:
            folder.chmod(0o700)
        assert response.status_code == 500 and response.json()["error"]["code"] == "auto_trading_unwritable"

    from roboframework.api.app import create_app
    from roboframework.api.settings import ApiSettings

    app = create_app(ApiSettings(trading_dir=tmp_path / "missing"), token="test-token-0123456789abcdef")
    missing = TestClient(app, base_url="http://127.0.0.1:8731",
                         headers={"authorization": "Bearer test-token-0123456789abcdef"})  # fmt: skip
    for response in (missing.get("/v1/auto-trading"), missing.put("/v1/auto-trading", json=OFF)):
        assert response.status_code == 503 and response.json()["error"]["code"] == "not_configured"
