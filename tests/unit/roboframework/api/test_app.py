"""엔진 API 경로의 단위 테스트. 증권사는 가짜이고 외부 API를 부르지 않는다.

@doc: knowledge/semantic/design/EngineApi.md#6-테스트
"""

import io
import json
import os
import logging
import threading
import zipfile
from datetime import UTC, date, datetime, time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from roboframework.api.reading import targets_latest
from roboframework.broker import AccountMode
from roboframework.market import Market
from roboframework.storage import MasterFileStore
from roboframework.trading import OrderJournal, RunStatus

TOKEN = "test-token-0123456789abcdef"


def _target_file(folder: Path, day: str, **extra) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    document = {
        "format": "roboframework.daily-targets",
        "format_version": 1,
        "day": day,
        "close_day": "2026-12-23",
        "attempt": 33,
        "created_at": "2026-12-23T22:31:04+00:00",
        "target": {
            "weights": [
                {"market": "KR", "asset_class": "stock", "symbol": "000002", "weight": "0.05"},
                {"market": "KR", "asset_class": "stock", "symbol": "000001", "weight": "0.07"},
            ],
            "cash": "0.88",
        },
        **extra,
    }
    (folder / f"{day}.json").write_text(json.dumps(document), encoding="utf-8")


def test_health_and_token(engine) -> None:
    """토큰이 없거나 틀리면 401이고 오류 모양이 같다. 맞으면 판과 시각을 준다.

    @doc: knowledge/semantic/design/EngineApi.md#31-인증
    """
    client = engine["client"]()
    body = client.get("/v1/health").json()
    assert body["status"] == "ok" and body["api_version"] == 1 and body["time"] == "2026-12-24T00:00:00+00:00"
    bare = TestClient(client.app, base_url="http://127.0.0.1:8731")
    for headers in ({}, {"authorization": "Bearer wrong-token-0123456789"}, {"authorization": TOKEN}):
        response = bare.get("/v1/account", headers=headers)
        assert response.status_code == 401
        assert response.json() == {"error": {"code": "unauthorized", "message": "missing or wrong token"}}
    assert bare.post("/v1/safety/stop").status_code == 401
    assert not (engine["risk"] / "HALT").exists()


def test_errors_have_one_shape(engine) -> None:
    """없는 경로, 다른 방법, 틀린 기간은 정해진 오류 모양이다.

    @doc: knowledge/semantic/design/EngineApi.md#32-오류-모양
    """
    client = engine["client"]()
    assert client.get("/v1/nothing").json()["error"]["code"] == "not_found"
    assert client.post("/v1/account").json()["error"]["code"] == "method_not_allowed"
    for query in ("from=bad", "from=2026-12-10&to=2026-12-01", "from=2024-01-01&to=2026-12-01"):
        response = client.get(f"/v1/orders?{query}")
        assert response.status_code == 400 and response.json()["error"]["code"] == "bad_request"


def test_empty_answers(engine) -> None:
    """기록과 목표가 없으면 오류가 아니라 비었다고 답한다.

    @doc: knowledge/semantic/design/EngineApi.md#33-자료의-상태
    """
    client = engine["client"]()
    account = client.get("/v1/account").json()
    assert account["status"] == "empty" and account["positions"] == [] and account["mode"] is None
    targets = client.get("/v1/targets/latest").json()
    assert targets["status"] == "empty" and targets["weights"] == [] and targets["portfolios"] == []
    orders = client.get("/v1/orders").json()
    assert orders == {"status": "empty", "as_of": None, "problem": None, "from": "2026-11-24", "to": "2026-12-24",
                      "orders": []}
    history = client.get("/v1/history").json()
    assert history["status"] == "empty" and history["days"] == [] and history["baseline_equity"] is None
    safety = client.get("/v1/safety").json()
    assert safety["status"] == "ok" and safety["halted"] is False and safety["used"]["order_count_today"] == 0


def test_account_orders_history_after_a_run(engine) -> None:
    """회차 뒤의 계좌, 주문(통과·체결), 평가액.

    @doc: knowledge/semantic/design/EngineApi.md#2-응답-예시
    """
    engine["adopt"]()
    assert engine["run"]().status is RunStatus.DONE
    OrderJournal(engine["folder"]).append(
        "fill", at=datetime(2026, 12, 24, 6, 40, tzinfo=UTC), day="2026-12-24",
        client_order_id="20261224-daily-002", order_id="B2", original_order_id=None,
        filled_quantity="300", added_quantity="300", average_price="10010",
    )
    client = engine["client"]()

    account = client.get("/v1/account").json()
    assert account["status"] == "ok" and account["mode"] == "paper"
    assert account["cash"] == "9000000" and account["equity"] == "10000000"
    assert account["prices_as_of"] == "2026-12-24"
    [beta] = account["positions"]
    assert beta == {"symbol": "000002", "name": None, "asset_class": "stock", "quantity": "100", "average_price": "9000",
                    "price": "10000", "value": "1000000", "profit": "100000", "profit_rate": "0.1111111"}

    orders = client.get("/v1/orders?from=2026-12-24&to=2026-12-24").json()
    assert orders["status"] == "ok"
    assert [(o["client_order_id"], o["side"], o["result"]) for o in orders["orders"]] == [
        ("20261224-daily-002", "buy", "placed"),
        ("20261224-daily-001", "sell", "placed"),
    ]
    buy = orders["orders"][0]
    assert buy["quantity"] == "300" and buy["order_value"] == "3000000" and buy["broker_status"] == "pending"
    assert buy["filled_quantity"] == "300" and buy["average_price"] == "10010"
    assert buy["filled_as_of"] == "2026-12-24T06:40:00+00:00" and buy["run_id"] == "2026-12-24-daily"
    assert orders["orders"][1]["filled_quantity"] == "0" and orders["orders"][1]["average_price"] is None

    history = client.get("/v1/history?from=2026-12-01&to=2026-12-31").json()
    assert history["status"] == "ok" and history["baseline_equity"] == "10000000"
    [day] = history["days"]
    assert day["taken_at"]
    assert {k: v for k, v in day.items() if k != "taken_at"} == {
        "day": "2026-12-24", "equity": "10000000", "cash": "9000000", "holdings_value": "1000000"}

    safety = client.get("/v1/safety").json()
    assert safety["used"] == {"ordered_value_today": "4000000", "order_count_today": 2,
                              "day_start_equity": "10000000", "baseline_equity": "10000000"}
    assert safety["limits"]["max_position_weight"] == "0.5"


def test_rejected_order_is_listed(engine) -> None:
    """위험 관리가 막은 주문은 rejected와 까닭으로 나온다.

    @doc: knowledge/semantic/design/EngineApi.md#24-get-v1ordersfrom2026-12-01to2026-12-28
    """
    (engine["risk"] / "risk.toml").write_text('max_position_weight = "0.5"\nmax_order_value = "2000000"\n',
                                             encoding="utf-8")
    engine["adopt"]()
    engine["run"]()

    orders = engine["client"]().get("/v1/orders").json()["orders"]

    rejected = [o for o in orders if o["result"] == "rejected"]
    assert len(rejected) == 1 and rejected[0]["reasons"] == ["order_value"] and rejected[0]["submitted_at"] is None


def test_targets_latest_with_allocation(engine) -> None:
    """가장 늦은 목표 파일과 3층 운용의 포트폴리오 비중.

    @doc: knowledge/semantic/design/EngineApi.md#23-get-v1targetslatest
    """
    _target_file(engine["targets"], "2026-12-23")
    _target_file(engine["targets"], "2026-12-24",
                 allocation={"trial": 3, "weights": {"value": "0.05", "momentum": "0.07"}, "cash": "0.88"})
    (engine["targets"] / "notes.json").write_text("{}", encoding="utf-8")

    body = engine["client"]().get("/v1/targets/latest").json()

    assert body["status"] == "ok" and body["day"] == "2026-12-24" and body["attempt"] == 33
    assert body["as_of"] == "2026-12-23T22:31:04+00:00" and body["cash"] == "0.88"
    assert [w["symbol"] for w in body["weights"]] == ["000001", "000002"]
    assert body["portfolios"] == [{"name": "momentum", "weight": "0.07"}, {"name": "value", "weight": "0.05"}]
    assert body["portfolio_cash"] == "0.88" and body["allocation_trial"] == 3


def test_paper_targets_support_review_without_changing_the_response(engine) -> None:
    """판 2의 보유 검토 정보는 검사하고, 응답에는 기존 목표 비중을 같은 모양으로 준다.

    @doc: knowledge/semantic/design/EngineApi.md#23-get-v1targetslatest
    """
    folder = engine["targets"]
    _target_file(folder, "2026-12-24")
    original = targets_latest(folder)

    _target_file(folder, "2026-12-24", format_version=2, account="paper",
                 holdings_review={"known": ["000001", "000003"], "review": ["000003"]})

    assert original["status"] == "ok"
    assert targets_latest(folder, account=AccountMode.PAPER) == original
    assert targets_latest(folder) == original
    assert targets_latest(folder, account=AccountMode.LIVE)["status"] == "broken"


@pytest.mark.parametrize("extra", [
    {"format_version": 2, "account": "paper"},
    {"format_version": 2, "account": "live", "holdings_review": {"known": [], "review": []}},
    {"format_version": 2, "account": "paper", "holdings_review": {"known": [], "review": ["000003"]}},
    {"format_version": 2, "account": "paper", "holdings_review": {"known": ["000001"], "review": ["000001"]}},
    {"format_version": 1, "account": "paper", "holdings_review": {"known": [], "review": []}},
])
def test_targets_latest_refuses_invalid_review(engine, extra: dict) -> None:
    """판과 계좌, 보유 검토 정보가 맞지 않으면 깨진 목표로 보고한다.

    @doc: knowledge/semantic/design/EngineApi.md#23-get-v1targetslatest
    """
    _target_file(engine["targets"], "2026-12-24", **extra)
    body = targets_latest(engine["targets"])
    assert body["status"] == "broken"
    assert "2026-12-24.json" in body["problem"]


def test_broken_data(engine) -> None:
    """깨진 기록, 목표 파일, 위험 관리 설정은 broken과 까닭으로 답한다.

    @doc: knowledge/semantic/design/EngineApi.md#33-자료의-상태
    """
    engine["adopt"]()
    with open(engine["folder"] / "journal.jsonl", "a", encoding="utf-8") as stream:
        stream.write("{oops\n")
    engine["targets"].mkdir()
    (engine["targets"] / "2026-12-24.json").write_text('{"format": "other"}', encoding="utf-8")
    client = engine["client"]()

    for path in ("/v1/account", "/v1/orders", "/v1/history"):
        body = client.get(path).json()
        assert body["status"] == "broken" and "journal.jsonl line 2" in body["problem"], path
    targets = client.get("/v1/targets/latest").json()
    assert targets["status"] == "broken" and "2026-12-24.json" in targets["problem"]
    safety = client.get("/v1/safety").json()
    assert safety["status"] == "broken" and safety["halted"] is False and safety["used"] is None
    (engine["risk"] / "risk.toml").write_text("max_daily_loss = 0.03\n", encoding="utf-8")
    safety = engine["client"]().get("/v1/safety").json()
    assert safety["status"] == "broken" and safety["settings_ok"] is False and safety["halted"] is True
    no_settings = engine["client"](risk=None).get("/v1/safety").json()
    assert no_settings["status"] == "broken" and "ROBOFRAMEWORK_RISK_SETTINGS" in no_settings["problem"]
    assert no_settings["halted"] is None and "unknown" in no_settings["problem"]
    assert no_settings["settings_ok"] is False and no_settings["halt"] is None


def test_stop_turns_on_the_halt(engine) -> None:
    """정지가 실제로 정지 파일을 만들고, 다음 회차가 주문하지 않는다. 두 번 눌러도 된다.

    @doc: knowledge/semantic/design/EngineApi.md#27-post-v1safetystop
    """
    engine["adopt"]()
    client = engine["client"]()

    response = client.post("/v1/safety/stop", json={"reason": "화면에서 정지"})

    body = response.json()
    assert response.status_code == 200 and body["stopped"] is True and body["already_halted"] is False
    assert body["halt"] == {"halted_at": "2026-12-24T00:00:00+00:00", "reason": "desktop: 화면에서 정지"}
    assert (engine["risk"] / "HALT").exists()
    again = client.post("/v1/safety/stop").json()
    assert again["already_halted"] is True and again["halt"]["reason"] == "desktop: 화면에서 정지"
    safety = client.get("/v1/safety").json()
    assert safety["halted"] is True and safety["halt"]["reason"] == "desktop: 화면에서 정지"
    assert engine["run"]().status is RunStatus.HALTED
    assert engine["broker"].open == []
    (engine["risk"] / "HALT").write_text("by hand\n", encoding="utf-8")
    assert client.get("/v1/safety").json()["halt"] == {"halted_at": None, "reason": None, "note": "by hand"}


def test_stop_failures_and_bad_body(engine) -> None:
    """설정이 없으면 stop_not_applied, 망가지면 stop_failed_settings_broken, 틀린 본문은 bad_request다.

    @doc: knowledge/semantic/design/EngineApi.md#27-post-v1safetystop
    """
    unset = engine["client"](risk=None).post("/v1/safety/stop").json()["error"]
    assert unset["code"] == "stop_not_applied" and "NOT turned on" in unset["message"]
    client = engine["client"]()
    assert client.post("/v1/safety/stop", content=b"{oops").status_code == 400
    assert client.post("/v1/safety/stop", json={"reason": "x" * 201}).status_code == 400
    assert client.post("/v1/safety/stop", json=["no"]).status_code == 400
    (engine["risk"] / "risk.toml").write_text("max_daily_loss = 0.03\n", encoding="utf-8")
    response = engine["client"]().post("/v1/safety/stop")
    error = response.json()["error"]
    assert response.status_code == 500 and error["code"] == "stop_failed_settings_broken"
    assert "every order is refused" in error["message"]


def test_no_secrets_in_responses_or_logs(engine, caplog: pytest.LogCaptureFixture) -> None:
    """응답과 로그에 토큰과 계좌번호가 없다.

    @doc: knowledge/semantic/design/EngineApi.md#31-인증
    """
    engine["adopt"]()
    engine["run"]()
    caplog.set_level(logging.DEBUG)
    client = engine["client"]()
    texts = [client.get(path).text for path in
             ("/v1/health", "/v1/account", "/v1/targets/latest", "/v1/orders", "/v1/history", "/v1/safety")]
    texts.append(client.post("/v1/safety/stop").text)
    texts.append(TestClient(client.app, base_url="http://127.0.0.1:8731").get("/v1/account", headers={"authorization": "Bearer nope"}).text)
    for text in [*texts, caplog.text]:
        assert TOKEN not in text and "50123456" not in text


def test_reading_does_not_block_a_run(engine) -> None:
    """회차가 기록을 잠그고 쓰는 중에도 읽고, 끊긴 마지막 줄은 뺀다. 읽는 쪽은 잠그지 않는다.

    @doc: knowledge/semantic/design/EngineApi.md#1-원칙
    """
    engine["adopt"]()
    client = engine["client"]()
    journal = OrderJournal(engine["folder"])
    with journal.lock():
        assert client.get("/v1/account").json()["status"] == "ok"
        with open(engine["folder"] / "journal.jsonl", "a", encoding="utf-8") as stream:
            stream.write('{"type": "run_sta')
        body = client.get("/v1/history").json()
        assert body["status"] != "broken"
    # 끊긴 줄을 지운 뒤 회차는 잠금이 풀렸으니 그대로 돈다.
    path = engine["folder"] / "journal.jsonl"
    path.write_text(path.read_text(encoding="utf-8").rsplit("\n", 1)[0] + "\n", encoding="utf-8")
    done = []
    worker = threading.Thread(target=lambda: done.append(engine["run"]().status))
    worker.start()
    for _ in range(20):
        client.get("/v1/orders")
    worker.join()
    assert done == [RunStatus.DONE]


def test_wrong_shaped_journal_line_breaks_every_journal_answer(engine) -> None:
    """JSON이지만 모양이 틀린 줄(빠진 값, 모르는 종류)이 있으면 account·orders·history 모두 broken이다.

    @doc: knowledge/semantic/design/EngineApi.md#33-자료의-상태
    """
    engine["adopt"]()
    engine["run"]()
    path = engine["folder"] / "journal.jsonl"
    good = path.read_text(encoding="utf-8")
    for line in ('{"type": "snapshot", "at": "2026-12-24T00:00:00+00:00"}', '{"type": "mystery", "run": "x"}'):
        path.write_text(good + line + "\n", encoding="utf-8")
        client = engine["client"]()
        for route in ("/v1/account", "/v1/orders", "/v1/history"):
            body = client.get(route).json()
            assert body["status"] == "broken" and "is broken" in body["problem"], (line, route)
        safety = client.get("/v1/safety").json()
        assert safety["status"] == "broken" and safety["used"] is None


def test_last_line_cut_inside_a_korean_character_is_dropped(engine) -> None:
    """한글 글자 중간에서 끊긴 마지막 줄도 쓰는 중인 줄로 보고 뺀다.

    @doc: knowledge/semantic/design/EngineApi.md#1-원칙
    """
    engine["adopt"]()
    partial = json.dumps({"type": "transfer", "amount": "1", "note": "입금"}, ensure_ascii=False).encode()
    cut = partial[: partial.index("입".encode()) + 1]
    with open(engine["folder"] / "journal.jsonl", "ab") as stream:
        stream.write(cut)

    client = engine["client"]()

    for route in ("/v1/account", "/v1/orders", "/v1/history", "/v1/safety"):
        assert client.get(route).json()["status"] != "broken", route


@pytest.mark.parametrize("query", ["to=0001-01-01", "from=0001-01-01", "to=20261224", "to=2026-W52-1",
                                   "to=2026-12-24T00:00", "to=2101-01-01", "from=1999-12-31"])
def test_dates_outside_the_form_or_range(engine, query: str) -> None:
    """YYYY-MM-DD가 아니거나 2000-01-01~2100-12-31 밖의 날짜는 400이다(500이 아니다).

    @doc: knowledge/semantic/design/EngineApi.md#32-오류-모양
    """
    client = engine["client"]()
    for route in ("/v1/orders", "/v1/history"):
        response = client.get(f"{route}?{query}")
        assert response.status_code == 400 and response.json()["error"]["code"] == "bad_request"


def test_host_header_must_be_loopback(engine) -> None:
    """Host가 로컬 주소가 아니면 토큰이 맞아도 400 bad_host다(DNS rebinding 막기).

    @doc: knowledge/semantic/design/EngineApi.md#31-인증
    """
    app = engine["client"]().app
    headers = {"authorization": f"Bearer {TOKEN}"}
    for host in ("127.0.0.1:8731", "localhost:8731", "[::1]:8731", "localhost", "LOCALHOST:8731"):
        response = TestClient(app).get("/v1/health", headers={**headers, "host": host})
        assert response.status_code == 200, host
    for host in ("evil.example", "evil.example:8731", "127.0.0.1.evil.example", "127.0.0.1:x", "", "[::1]x"):
        response = TestClient(app).get("/v1/health", headers={**headers, "host": host})
        assert response.status_code == 400 and response.json()["error"]["code"] == "bad_host", host
    assert not TestClient(app).post("/v1/safety/stop", headers={**headers, "host": "evil.example"}).is_success
    assert not (engine["risk"] / "HALT").exists()


def _master_zip(file: str, rows: dict[str, str], tail: int) -> bytes:
    lines = [f"{code:<9}{'KR7' + code + '003':<12}{name}" + "S" * tail for code, name in rows.items()]
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr(file, "\n".join(lines).encode("cp949"))
    return buffer.getvalue()


def test_names_from_the_stored_master(engine, tmp_path: Path) -> None:
    """종목 이름은 데이터 폴더의 종목 마스터에서 읽고, 없으면 null, 날이 바뀌면 다시 읽는다.

    @doc: knowledge/semantic/design/EngineApi.md#2-응답-예시
    """
    data = tmp_path / "data"
    store = MasterFileStore(data)
    store.write(Market.KR, "kospi_code.mst", _master_zip("kospi_code.mst", {"000002": "베타전자"}, 227),
                datetime.combine(date(2026, 12, 23), time(23), UTC))
    engine["adopt"]()
    engine["run"]()
    _target_file(engine["targets"], "2026-12-24")
    clock = {"now": datetime(2026, 12, 24, 0, 0, tzinfo=UTC)}
    client = engine["client"](data=data, clock=lambda: clock["now"])

    [position] = client.get("/v1/account").json()["positions"]
    assert position["symbol"] == "000002" and position["name"] == "베타전자"
    weights = client.get("/v1/targets/latest").json()["weights"]
    assert [(w["symbol"], w["name"]) for w in weights] == [("000001", None), ("000002", "베타전자")]
    orders = client.get("/v1/orders").json()["orders"]
    assert {(o["symbol"], o["name"]) for o in orders} == {("000001", None), ("000002", "베타전자")}

    store.write(Market.KR, "kospi_code.mst", _master_zip("kospi_code.mst", {"000001": "알파화학", "000002": "베타전자"}, 227),
                datetime.combine(date(2026, 12, 24), time(23), UTC))
    assert client.get("/v1/account").json()["positions"][0]["name"] == "베타전자"
    weights = client.get("/v1/targets/latest").json()["weights"]
    assert weights[0]["name"] is None  # 같은 날에는 한 번 읽은 것을 쓴다.
    clock["now"] = datetime(2026, 12, 25, 0, 0, tzinfo=UTC)
    weights = client.get("/v1/targets/latest").json()["weights"]
    assert [w["name"] for w in weights] == ["알파화학", "베타전자"]


def test_stop_that_cannot_write_the_halt_file_says_orders_may_go_out(engine) -> None:
    """정지 파일을 쓰지 못하면 stop_not_applied이고, 정지가 걸리지 않아 다음 회차가 주문을 낸다.

    @doc: knowledge/semantic/design/EngineApi.md#27-post-v1safetystop
    """
    engine["adopt"]()
    blocked = engine["risk"] / "not-a-folder"
    blocked.write_text("a file, so the halt file inside it cannot be written", encoding="utf-8")
    (engine["risk"] / "risk.toml").write_text(
        f'max_position_weight = "0.5"\nhalt_file = "{blocked / "HALT"}"\n', encoding="utf-8")

    response = engine["client"]().post("/v1/safety/stop", json={"reason": "화면에서 정지"})

    error = response.json()["error"]
    assert response.status_code == 500 and error["code"] == "stop_not_applied"
    assert "NOT turned on" in error["message"] and "orders may still go out" in error["message"]
    assert engine["client"]().get("/v1/safety").json()["halted"] is False
    assert engine["run"]().status is RunStatus.DONE and engine["broker"].open != []


def test_stop_with_an_unseen_halt_file_is_not_answered_as_already_halted(engine) -> None:
    """정지 파일의 폴더를 볼 권한이 없으면 "이미 정지"가 아니라 stop_not_applied다.

    @doc: knowledge/semantic/design/EngineApi.md#27-post-v1safetystop
    """
    if os.geteuid() == 0:
        pytest.skip("root ignores folder permissions")
    closed = engine["risk"] / "closed"
    closed.mkdir()
    (engine["risk"] / "risk.toml").write_text('halt_file = "closed/HALT"\n', encoding="utf-8")
    closed.chmod(0o000)
    try:
        response = engine["client"]().post("/v1/safety/stop", json={})
    finally:
        closed.chmod(0o700)

    assert response.status_code == 500 and response.json()["error"]["code"] == "stop_not_applied"


def test_an_unseen_halt_file_is_unknown_not_halted(engine) -> None:
    """정지 파일을 볼 수 없으면 halted가 null이다. 나머지 칸은 보일 때와 같다. 회차의 안전한 쪽은 그대로다.

    @doc: knowledge/semantic/design/EngineApi.md#26-get-v1safety
    """
    if os.geteuid() == 0:
        pytest.skip("root ignores folder permissions")
    engine["adopt"]()
    closed = engine["risk"] / "closed"
    closed.mkdir()
    (engine["risk"] / "risk.toml").write_text('halt_file = "closed/HALT"\n', encoding="utf-8")
    client = engine["client"]()
    seen = client.get("/v1/safety").json()
    (closed / "HALT").write_text("by hand\n", encoding="utf-8")
    closed.chmod(0o000)
    try:
        unseen = client.get("/v1/safety").json()
        run = engine["run"]().status
    finally:
        closed.chmod(0o700)

    assert seen["halted"] is False and seen["status"] == "ok" and seen["used"] is not None
    assert unseen == seen | {"halted": None}
    assert run is RunStatus.HALTED and engine["broker"].open == []
    assert client.get("/v1/safety").json()["halted"] is True


def test_broken_settings_refuse_orders_without_a_halt_file(engine) -> None:
    """설정이 망가져 정지를 못 켜도(stop_failed_settings_broken) 그동안 회차는 주문하지 않는다.

    @doc: knowledge/semantic/design/EngineApi.md#27-post-v1safetystop
    """
    engine["adopt"]()
    (engine["risk"] / "risk.toml").write_text("max_daily_loss = 0.03\n", encoding="utf-8")

    response = engine["client"]().post("/v1/safety/stop")

    assert response.json()["error"]["code"] == "stop_failed_settings_broken"
    assert not (engine["risk"] / "HALT").exists()
    assert engine["run"]().status is not RunStatus.DONE and engine["broker"].open == []
