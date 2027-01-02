"""엔진 API 에이전트 경로의 단위 테스트. 카드는 pytest 임시 폴더에 만들고, 일은 진짜 자식 프로세스가 한다.

@doc: knowledge/semantic/design/EngineApi.md#6-테스트
"""

import datetime as dt
import json
import subprocess
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from roboframework.api.agents import AgentRoutes
from roboframework.api.app import create_app
from roboframework.api.settings import ApiSettings

TOKEN = "test-token-0123456789abcdef"
BASE = "http://127.0.0.1:8731"
CARD = "c-0123456789abcdef"


def _card_file(root: Path) -> None:
    root.mkdir(parents=True, exist_ok=True)
    (root / "cards").mkdir(exist_ok=True)
    record = {"format": "roboframework.strategy-card", "format_version": 1, "card_id": CARD, "status": "ready",
              "title": "지어낸 카드", "source": {"kind": "alpha_list", "id": "C1", "url": None},
              "history": [{"at": "2027-01-06T19:00:00+09:00", "status": "ready", "by": "collect"}]}
    (root / "cards" / f"{CARD}.json").write_text(json.dumps(record, ensure_ascii=False))


@pytest.fixture
def client(tmp_path: Path):
    """에이전트 폴더에 카드 하나가 있는 앱.

    @doc: knowledge/semantic/design/EngineApi.md#6-테스트
    """
    root = tmp_path / "agents"
    _card_file(root)
    (root / "control").mkdir(mode=0o700)
    trading = tmp_path / "trading"
    trading.mkdir()
    settings = ApiSettings(trading_dir=trading, agents_dir=root, agents_check=(("HOME", str(tmp_path / "home")),))
    app = create_app(settings, token=TOKEN)
    with TestClient(app, base_url=BASE, headers={"authorization": f"Bearer {TOKEN}"}) as test:
        test.root = root
        yield test


def test_status_shows_agent_spending(client, tmp_path: Path, monkeypatch) -> None:
    """상태는 API 프로세스의 `ROBOFRAMEWORK_LLM_DIR`(자리만 자식에게 넘김)의 비용 기록에서 `agent.` 무리가 오늘과
    이번 달에 쓴 원화를 보인다.

    @doc: knowledge/semantic/design/EngineApi.md#6-테스트
    """
    llm_dir = tmp_path / "llm"
    llm_dir.mkdir()
    monkeypatch.setenv("ROBOFRAMEWORK_LLM_DIR", str(llm_dir))
    status = client.get("/v1/agents/status").json()
    assert status["spent"] == {"today_krw": "0", "month_krw": "0", "free_shadow_today_krw": "0"}


def test_scoreboard_tells_none_off_on_and_broken_apart(client) -> None:
    """성적표는 자식이 읽어 돌려준다. 기록이 없음, 꺼짐과 켜짐, 깨짐을 가르고 아무 파일도 만들지 않는다. 토큰이 없으면 401,
    설정 파일이 틀리면 상태와 같이 500이다.

    @doc: knowledge/semantic/design/EngineApi.md#6-테스트
    """
    before = sorted(str(path) for path in client.root.rglob("*"))
    found = client.get("/v1/agents/scoreboard")
    assert found.status_code == 200
    assert (found.json()["records"], found.json()["enabled"], found.json()["unreadable"]) == ("none", False, [])
    assert [item["state"] for item in found.json()["costs"]] == ["none"]
    assert sorted(str(path) for path in client.root.rglob("*")) == before
    settings = client.root / "agents.toml"
    settings.write_text("[enable]\nmodel_agent = true\n")
    assert client.get("/v1/agents/scoreboard").json()["enabled"] is True
    runs = client.root / "runs" / "execute"
    runs.mkdir(parents=True)
    (runs / "scores.jsonl").write_text("{broken\n{}\n")
    broken = client.get("/v1/agents/scoreboard").json()
    assert broken["records"] == "broken" and broken["unreadable"] == ["records"]
    assert client.get("/v1/agents/scoreboard", headers={"authorization": "Bearer no"}).status_code == 401
    settings.write_text("[enable]\nmodel_agent = 3\n")
    refused = client.get("/v1/agents/scoreboard")
    assert (refused.status_code, refused.json()["error"]["code"]) == (
        client.get("/v1/agents/status").status_code, client.get("/v1/agents/status").json()["error"]["code"])
    assert refused.status_code == 500


def test_read_cards_card_and_status(client, monkeypatch) -> None:
    """목록, 일지, 상태를 자식 프로세스가 읽어 그대로 돌려준다. 읽기는 아무 파일도 만들지 않는다.

    @doc: knowledge/semantic/design/EngineApi.md#6-테스트
    """
    monkeypatch.delenv("ROBOFRAMEWORK_LLM_DIR", raising=False)
    before = sorted(str(path) for path in client.root.rglob("*"))
    listing = client.get("/v1/agents/cards")
    assert listing.status_code == 200 and listing.json()["cards"][0]["card_id"] == CARD
    assert client.get("/v1/agents/cards", params={"status": "ready"}).json()["count"] == 1
    card = client.get(f"/v1/agents/cards/{CARD}")
    assert card.status_code == 200 and card.json()["title"] == "지어낸 카드"
    status = client.get("/v1/agents/status")
    assert status.status_code == 200 and status.json()["stopped"] is False
    assert status.json()["spent"] == {"error": "LLMBudgetError"}  # 비용 기록의 자리가 없으면 종류만 보인다
    assert sorted(str(path) for path in client.root.rglob("*")) == before
    missing = client.get("/v1/agents/cards/c-" + "f" * 16)
    assert missing.status_code == 404 and missing.json()["error"]["code"] == "card_not_found"
    assert client.get("/v1/agents/cards/nope").status_code == 400
    assert client.get("/v1/agents/cards", params={"status": "nonsense"}).status_code == 400
    assert client.get("/v1/agents/cards", params={"since": "2027-01-01"}).status_code == 400


def test_decision_and_stop_write_only_their_files(client) -> None:
    """결정은 결정 파일과 이력만, 멈춤은 STOP만 쓴다. 카드 파일은 그대로다. 틀린 본문은 400.

    @doc: knowledge/semantic/design/EngineApi.md#6-테스트
    """
    card_bytes = (client.root / "cards" / f"{CARD}.json").read_bytes()
    answer = client.post(f"/v1/agents/cards/{CARD}/decision", json={"choice": "reject", "note": "아니다"})
    assert answer.status_code == 200 and answer.json()["choice"] == "reject" and answer.json()["by"] == "api"
    assert json.loads((client.root / "control" / "decisions" / f"{CARD}.json").read_text())["choice"] == "reject"
    assert (client.root / "cards" / f"{CARD}.json").read_bytes() == card_bytes
    assert client.get(f"/v1/agents/cards/{CARD}").json()["status"] == "rejected_by_human"
    for body in ({"choice": "delete"}, {"choice": "hold", "status": "approved"}, {"choice": "hold", "note": 3},
                 {"choice": "hold", "note": "x" * 401}):
        assert client.post(f"/v1/agents/cards/{CARD}/decision", json=body).status_code == 400
    assert client.post(f"/v1/agents/cards/{CARD}/decision", content=b"{").status_code == 400
    missing = client.post("/v1/agents/cards/c-" + "f" * 16 + "/decision", json={"choice": "hold"})
    assert missing.status_code == 404
    assert client.post("/v1/agents/stop").json() == {"stopped": True} and (client.root / "control" / "STOP").exists()
    assert client.post("/v1/agents/resume").json() == {"stopped": False} and not (client.root / "control" / "STOP").exists()


def test_not_configured_refused_and_token(tmp_path: Path) -> None:
    """에이전트 폴더를 정하지 않으면 503, 보호할 자리와 겹치거나 링크면 500 agents_refused, 토큰이 없으면 401.

    @doc: knowledge/semantic/design/EngineApi.md#6-테스트
    """
    trading = tmp_path / "trading"
    trading.mkdir()
    bare = TestClient(create_app(ApiSettings(trading_dir=trading), token=TOKEN), base_url=BASE,
                      headers={"authorization": f"Bearer {TOKEN}"})
    assert bare.get("/v1/agents/status").json()["error"]["code"] == "not_configured"
    inside = trading / "agents"
    _card_file(inside)
    overlapping = ApiSettings(trading_dir=trading, agents_dir=inside,
                              agents_check=(("HOME", str(tmp_path / "home")), ("ROBOFRAMEWORK_TRADING_DIR", str(trading))))
    refused = TestClient(create_app(overlapping, token=TOKEN), base_url=BASE,
                         headers={"authorization": f"Bearer {TOKEN}"})
    answer = refused.post("/v1/agents/stop")
    assert answer.status_code == 500 and answer.json()["error"]["code"] == "agents_refused"
    assert not (inside / "control" / "STOP").exists()
    anonymous = TestClient(create_app(overlapping, token=TOKEN), base_url=BASE)
    assert anonymous.get("/v1/agents/status").status_code == 401


def test_slow_worker_times_out(tmp_path: Path) -> None:
    """자식이 시간 안에 끝나지 않으면 504 agents_timeout이다.

    @doc: knowledge/semantic/design/EngineApi.md#6-테스트
    """
    trading = tmp_path / "trading"
    trading.mkdir()
    settings = ApiSettings(trading_dir=trading, agents_dir=tmp_path / "agents")
    slow = AgentRoutes(settings, timeout=0.5, worker=(sys.executable, "-c", "import time; time.sleep(30)"))
    client = TestClient(create_app(settings, token=TOKEN, agents=slow), base_url=BASE,
                        headers={"authorization": f"Bearer {TOKEN}"})
    answer = client.get("/v1/agents/status")
    assert answer.status_code == 504 and answer.json()["error"]["code"] == "agents_timeout"


def test_api_process_does_not_load_agents() -> None:
    """API 프로세스는 roboframework.agents와 roboframework.llm을 올리지 않는다(자식만 올림).

    @doc: knowledge/semantic/design/EngineApi.md#6-테스트
    """
    code = ("import sys, roboframework.api.app; "
            "print(any(m.startswith(('roboframework.agents', 'roboframework.llm')) for m in sys.modules))")
    assert subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True).stdout.strip() == "False"
    assert dt.datetime  # 쓰는 모듈
