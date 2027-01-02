"""엔진 API 키 경로의 단위 테스트. 보관소와 열쇠는 pytest 임시 폴더에만 만들고 외부를 부르지 않는다.

@doc: knowledge/semantic/design/EngineApi.md#6-테스트
"""

import json
import logging
from datetime import UTC, datetime
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from roboframework.api.app import create_app
from roboframework.api.settings import ApiSettings
from roboframework.secrets import SecretPaths, SecretStore
from roboframework.marketdata.http import HttpRequest, HttpResponse
from roboframework.trading import OrderJournal
from roboframework.trading.accounts import AccountPaths
from roboframework.trading.cli import main as trading_main

TOKEN = "test-token-0123456789abcdef"
NOW = datetime(2026, 12, 28, 0, 10, tzinfo=UTC)
VALUE = "paper-app-key-VALUE-0001"
ACCOUNT = "50123456-01"


@pytest.fixture
def keys(engine, tmp_path: Path):
    """계좌 폴더(engine)와 임시 보관소를 쓰는 앱의 클라이언트.

    @doc: knowledge/semantic/design/EngineApi.md#6-테스트
    """
    paths = SecretPaths(key_file=tmp_path / "config" / "secrets.key", store_file=tmp_path / "data" / "secrets.json")
    clock = {"now": NOW}
    settings = ApiSettings(trading_dir=engine["folder"], secret_paths=paths)
    app = create_app(settings, token=TOKEN, clock=lambda: clock["now"])
    client = TestClient(app, base_url="http://127.0.0.1:8731", headers={"authorization": f"Bearer {TOKEN}"})
    return {"client": client, "paths": paths, "store": SecretStore(paths), "clock": clock, "engine": engine}


def _entry(body: dict, name: str) -> dict:
    return next(key for key in body["keys"] if key["name"] == name)


def test_listing_names_uses_and_live_keys(keys) -> None:
    """정한 이름마다 쓰임과 모의·실전을 답하고, 실전 키는 시세에만 쓴다고 담는다. 보관소가 없으면 모두 없음이다.

    @doc: knowledge/semantic/design/EngineApi.md#213-get-v1keys
    """
    body = keys["client"].get("/v1/keys").json()

    assert body["status"] == "ok" and body["store_exists"] is False and body["live_keys"] == "market_data_only"
    assert [k["name"] for k in body["keys"]] == [
        "KIS_APP_KEY", "KIS_APP_SECRET", "KIS_PAPER_APP_KEY", "KIS_PAPER_APP_SECRET", "KIS_PAPER_ACCOUNT_NO",
        "DATA_GO_KR_API_KEY", "DART_API_KEY", "GEMINI_API_KEY", "GEMINI_FREE_API_KEY", "TELEGRAM_BOT_TOKEN", "SUPABASE_PUBLISHABLE_KEY",
        "SUPABASE_EMAIL", "SUPABASE_PASSWORD"]
    live = [k for k in body["keys"] if k["mode"] == "live"]
    assert {k["name"] for k in live} == {"KIS_APP_KEY", "KIS_APP_SECRET"}
    assert all(k["use"] == "market_data_only" for k in live)
    assert all(k["use"] == "paper_orders" for k in body["keys"] if k["mode"] == "paper")
    assert all(k["stored"] is False and k["updated_at"] is None for k in body["keys"])
    assert _entry(body, "GEMINI_API_KEY")["services"] == []
    free = _entry(body, "GEMINI_FREE_API_KEY")
    assert free["group"] == "llm" and free["services"] == [] and "무료" in free["purpose"]


def test_put_change_delete_and_file_modes(keys) -> None:
    """넣기·바꾸기·지우기. 보관소와 열쇠, 바꾼 때의 기록은 권한 600이고 닿는 서비스와 명령을 알린다.

    @doc: knowledge/semantic/design/EngineApi.md#214-put-v1keysname
    """
    client, paths = keys["client"], keys["paths"]

    first = client.put("/v1/keys/KIS_PAPER_APP_KEY", json={"value": VALUE}).json()

    assert first["created"] is True and first["stored"] is True and first["updated_at"] == NOW.isoformat()
    assert [r["service"] for r in first["reaches"]] == ["trading", "realtime"]
    assert all(r["when"] == "after_split_and_restart" for r in first["reaches"])
    assert "split-secrets --to" in first["reaches"][0]["command"] and "secrets-trading.json" in first["reaches"][0]["command"]
    assert keys["store"].get("KIS_PAPER_APP_KEY") == VALUE
    for path in (paths.key_file, paths.store_file, paths.store_file.with_name("secrets.json.changes.json")):
        assert (path.stat().st_mode & 0o777) == 0o600, path
    keys["clock"]["now"] = datetime(2026, 12, 29, 0, 0, tzinfo=UTC)
    second = client.put("/v1/keys/KIS_PAPER_APP_KEY", json={"value": VALUE + "-new"}).json()
    assert second["created"] is False and keys["store"].get("KIS_PAPER_APP_KEY") == VALUE + "-new"
    listed = _entry(client.get("/v1/keys").json(), "KIS_PAPER_APP_KEY")
    assert listed["stored"] is True and listed["updated_at"] == "2026-12-29T00:00:00+00:00"
    gone = client.delete("/v1/keys/KIS_PAPER_APP_KEY").json()
    assert gone == {"status": "ok", "name": "KIS_PAPER_APP_KEY", "existed": True, "stored": False,
                    "reaches": first["reaches"]}
    assert client.delete("/v1/keys/KIS_PAPER_APP_KEY").json()["existed"] is False
    assert client.put("/v1/keys/GEMINI_API_KEY", json={"value": "gemini"}).json()["reaches"] == []
    assert client.put("/v1/keys/GEMINI_FREE_API_KEY", json={"value": "gemini-free"}).json()["reaches"] == []
    assert keys["store"].get("GEMINI_FREE_API_KEY") == "gemini-free" and keys["store"].get("GEMINI_API_KEY") == "gemini"


def test_change_from_the_command_line_makes_the_date_unknown(keys) -> None:
    """명령줄(SecretStore.set)로 바꾼 뒤에는 바꾼 때를 모른다(null).

    @doc: knowledge/semantic/design/EngineApi.md#213-get-v1keys
    """
    client = keys["client"]
    client.put("/v1/keys/DART_API_KEY", json={"value": "dart-1"})
    keys["store"].set("DART_API_KEY", "dart-2")

    entry = _entry(client.get("/v1/keys").json(), "DART_API_KEY")

    assert entry["stored"] is True and entry["updated_at"] is None


def test_unknown_names_and_bad_values(keys) -> None:
    """정하지 않은 이름은 404 unknown_key, 틀린 값은 400 bad_value이고 보관소를 건드리지 않는다.

    @doc: knowledge/semantic/design/EngineApi.md#216-키-오류
    """
    client = keys["client"]
    for name in ("OPENAI_API_KEY", "kis_app_key", "ROBOFRAMEWORK_SECRETS_FILE"):
        assert client.put(f"/v1/keys/{name}", json={"value": "x"}).json()["error"]["code"] == "unknown_key"
        assert client.delete(f"/v1/keys/{name}").status_code == 404
    for body in (b"{oops", b"[]", json.dumps({"value": ""}).encode(), json.dumps({"value": 5}).encode(),
                 json.dumps({"value": " padded"}).encode(), json.dumps({"value": "a\nb"}).encode(),
                 json.dumps({"value": "x" * 4097}).encode()):
        response = client.put("/v1/keys/DART_API_KEY", content=body)
        assert response.status_code == 400 and response.json()["error"]["code"] == "bad_value"
    bad_account = client.put("/v1/keys/KIS_PAPER_ACCOUNT_NO", json={"value": "501234560"})
    assert bad_account.status_code == 400 and "501234560" not in bad_account.text
    assert not keys["paths"].store_file.exists()


def test_live_order_keys_have_no_way_in(keys) -> None:
    """실전 주문용 키는 보관소에 있어도 목록에 없고, 넣거나 바꾸거나 지울 수 없다. 답에 값이 없다.

    @doc: knowledge/semantic/design/EngineApi.md#216-키-오류
    """
    client = keys["client"]
    before = client.get("/v1/keys").json()
    for name in ("KIS_LIVE_ORDER_APP_KEY", "KIS_LIVE_ORDER_APP_SECRET", "KIS_LIVE_ORDER_ACCOUNT_NO"):
        keys["store"].set(name, VALUE)
        for response in (client.put(f"/v1/keys/{name}", json={"value": "other"}), client.delete(f"/v1/keys/{name}")):
            assert response.status_code == 404 and response.json()["error"]["code"] == "unknown_key"
            assert VALUE not in response.text and "other" not in response.text
        assert keys["store"].get(name) == VALUE
    assert client.get("/v1/keys").json() == before | {"store_exists": True}


def test_broken_store_and_wrong_key_file(keys) -> None:
    """깨진 보관소는 목록이 broken, 쓰기는 500 store_broken이고, 맞지 않는 열쇠는 500 key_file_problem이다.

    @doc: knowledge/semantic/design/EngineApi.md#216-키-오류
    """
    client, paths = keys["client"], keys["paths"]
    client.put("/v1/keys/DART_API_KEY", json={"value": "dart-1"})
    paths.key_file.chmod(0o644)
    response = client.put("/v1/keys/DART_API_KEY", json={"value": "dart-2"})
    assert response.status_code == 500 and response.json()["error"]["code"] == "key_file_problem"
    paths.key_file.chmod(0o600)
    paths.store_file.write_text("{oops", encoding="utf-8")

    body = client.get("/v1/keys").json()

    assert body["status"] == "broken" and "secrets.json" in body["problem"]
    assert all(k["stored"] is None for k in body["keys"])
    assert client.put("/v1/keys/DART_API_KEY", json={"value": "x"}).json()["error"]["code"] == "store_broken"


def test_refusals_while_trading(keys) -> None:
    """끝나지 않은 회차가 있으면 모의 키를 바꾸지 못하고, 받아들인 계좌 폴더의 계좌번호는 바꾸거나 지우지 못한다.

    @doc: knowledge/semantic/design/EngineApi.md#214-put-v1keysname
    """
    client, store, engine = keys["client"], keys["store"], keys["engine"]
    assert client.put("/v1/keys/KIS_PAPER_ACCOUNT_NO", json={"value": ACCOUNT}).status_code == 200
    assert client.put("/v1/keys/KIS_PAPER_APP_KEY", json={"value": VALUE}).status_code == 200
    engine["adopt"]()

    moved = client.put("/v1/keys/KIS_PAPER_ACCOUNT_NO", json={"value": "50999999-01"})
    assert moved.status_code == 409 and moved.json()["error"]["code"] == "account_in_use"
    assert client.delete("/v1/keys/KIS_PAPER_ACCOUNT_NO").json()["error"]["code"] == "account_in_use"
    assert client.delete("/v1/keys/KIS_PAPER_APP_KEY").json()["error"]["code"] == "account_in_use"
    assert client.put("/v1/keys/KIS_PAPER_ACCOUNT_NO", json={"value": ACCOUNT}).status_code == 200  # 같은 값
    assert client.put("/v1/keys/KIS_PAPER_ACCOUNT_NO", json={"value": "50123456"}).status_code == 200  # 같은 계좌
    assert client.put("/v1/keys/KIS_PAPER_APP_KEY", json={"value": VALUE + "-rotated"}).status_code == 200
    assert store.get("KIS_PAPER_ACCOUNT_NO") == "50123456"

    journal = OrderJournal(engine["folder"])
    journal.append("run_started", at=NOW, run="2026-12-28-daily", day="2026-12-28")
    running = client.put("/v1/keys/KIS_PAPER_APP_SECRET", json={"value": "first-secret"})
    assert running.status_code == 200  # 처음 넣는 것은 바꾸는 것이 아니다.
    with journal.lock():  # 회차가 도는 중
        changed = client.put("/v1/keys/KIS_PAPER_APP_SECRET", json={"value": "second-secret"})
    assert changed.status_code == 409 and changed.json()["error"]["code"] == "trading_running"
    # 아무도 잠금을 잡지 않았으면 프로세스가 죽어 끊긴 회차이고, 푸는 방법을 알린다.
    cut = client.put("/v1/keys/KIS_PAPER_APP_SECRET", json={"value": "second-secret"}).json()["error"]
    assert cut["code"] == "trading_interrupted"
    assert "2026-12-28-daily" in cut["message"] and "roboframework.trading adopt" in cut["message"]
    assert "python -m roboframework.secrets set KIS_PAPER_APP_KEY" in cut["message"]  # 옛 키가 만료되었을 때
    assert store.get("KIS_PAPER_APP_SECRET") == "first-secret"
    assert client.put("/v1/keys/DART_API_KEY", json={"value": "dart"}).status_code == 200  # 모의 키가 아님

    with open(engine["folder"] / "journal.jsonl", "a", encoding="utf-8") as stream:
        stream.write('{"type": "mystery", "run": "x"}\n')
    broken = client.put("/v1/keys/KIS_PAPER_APP_KEY", json={"value": "another"})
    assert broken.status_code == 500 and broken.json()["error"]["code"] == "journal_broken"


def test_values_never_in_answers_errors_or_logs(keys, caplog: pytest.LogCaptureFixture) -> None:
    """값과 계좌번호는 응답, 오류 글, 로그 어디에도 없다.

    @doc: knowledge/semantic/design/EngineApi.md#213-get-v1keys
    """
    caplog.set_level(logging.DEBUG)
    client, engine = keys["client"], keys["engine"]
    texts = [
        client.put("/v1/keys/KIS_PAPER_APP_KEY", json={"value": VALUE}).text,
        client.put("/v1/keys/KIS_PAPER_ACCOUNT_NO", json={"value": ACCOUNT}).text,
        client.get("/v1/keys").text,
    ]
    engine["adopt"]()
    texts += [
        client.put("/v1/keys/KIS_PAPER_ACCOUNT_NO", json={"value": "50999999-01"}).text,
        client.put("/v1/keys/KIS_PAPER_ACCOUNT_NO", json={"value": "bad VALUE-0001"}).text,
        client.delete("/v1/keys/KIS_PAPER_APP_KEY").text,
        client.put("/v1/keys/NOT_A_KEY", json={"value": VALUE}).text,
    ]
    changes = keys["paths"].store_file.with_name("secrets.json.changes.json").read_text(encoding="utf-8")
    for text in [*texts, caplog.text, changes]:
        for secret in (VALUE, ACCOUNT, "50999999", "50123456"):
            assert secret not in text, secret


def test_changing_the_password_releases_wrong_password(keys, capsys: pytest.CaptureFixture[str]) -> None:
    """틀린 비밀번호로 저절로 로그인이 멈춘 뒤 키 API로 SUPABASE_PASSWORD를 바꾸면 다음 확인이 다시 로그인한다.

    @doc: knowledge/semantic/design/EngineApi.md#214-put-v1keysname
    """
    client, store, paths = keys["client"], keys["store"], keys["paths"]
    folder = keys["engine"]["folder"]
    sent: list[str] = []

    def http(request: HttpRequest) -> HttpResponse:
        body = json.loads(request.body) if request.body else {}
        if request.url.endswith("grant_type=password"):
            sent.append(body["password"])
            if body["password"] != "right-pw-SECRET":
                return HttpResponse(status=400, body=json.dumps({"error_code": "invalid_credentials"}).encode())
            return HttpResponse(status=200, body=json.dumps({
                "access_token": "access-SECRET", "refresh_token": "refresh-SECRET", "expires_in": 3600,
                "user": {"id": "user-1", "email": "member@example.com"}}).encode())
        return HttpResponse(status=204, body=b"")

    env = {"ROBOFRAMEWORK_TRADING_DIR": str(folder), "SUPABASE_URL": "https://example.supabase.co",
           "ROBOFRAMEWORK_SECRETS_FILE": str(paths.store_file),
           "ROBOFRAMEWORK_SECRETS_KEY_FILE": str(paths.key_file)}

    def check() -> str:
        code = trading_main(["check-session", "--json"], environ=env, http=http,
                            lookup=lambda name: "sb_publishable_x" if name == "SUPABASE_PUBLISHABLE_KEY"
                            else store.get(name))
        status = json.loads(capsys.readouterr().out.strip().splitlines()[-1])["status"]
        assert code == (0 if status == "signed_in_again" else 1)
        return status

    folder.mkdir(parents=True, exist_ok=True)
    AccountPaths(folder).owner_file.write_text(
        json.dumps({"user_id": "user-1", "bound_at": NOW.isoformat()}), encoding="utf-8")
    assert client.put("/v1/keys/SUPABASE_EMAIL", json={"value": "member@example.com"}).status_code == 200
    assert client.put("/v1/keys/SUPABASE_EMAIL", json={"value": "a@@b.c"}).json()["error"]["code"] == "bad_value"
    client.put("/v1/keys/SUPABASE_PASSWORD", json={"value": "wrong-pw-SECRET"})
    assert check() == "wrong_password"
    assert check() == "wrong_password"
    assert sent == ["wrong-pw-SECRET"]

    answer = client.put("/v1/keys/SUPABASE_PASSWORD", json={"value": "right-pw-SECRET"}).json()

    assert [r["service"] for r in answer["reaches"]] == ["trading"]
    assert "SUPABASE_PASSWORD" in answer["reaches"][0]["command"]
    assert check() == "signed_in_again"
    assert sent == ["wrong-pw-SECRET", "right-pw-SECRET"]


def test_split_command_points_at_the_store_the_api_uses(keys, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """보관소가 기본 위치가 아니면 명령이 그 보관소와 열쇠 파일을 셸에 안전하게 가리키고, --to는 늘 절대 경로다.

    @doc: knowledge/semantic/design/EngineApi.md#214-put-v1keysname
    """
    import shlex

    data, config = tmp_path / "xdg data", tmp_path / "xdg config"
    monkeypatch.setenv("XDG_DATA_HOME", str(data))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(config))
    monkeypatch.delenv("ROBOFRAMEWORK_SECRETS_FILE", raising=False)
    monkeypatch.delenv("ROBOFRAMEWORK_SECRETS_KEY_FILE", raising=False)
    monkeypatch.setenv("ROBOFRAMEWORK_REALTIME_SECRETS_FILE", str(tmp_path / "rt keys" / "rt.json"))

    command = keys["client"].put("/v1/keys/KIS_PAPER_APP_KEY", json={"value": VALUE}).json()["reaches"][0]["command"]
    words = shlex.split(command)
    assert words[0] == f"ROBOFRAMEWORK_SECRETS_FILE={keys['paths'].store_file}"
    assert words[1] == f"ROBOFRAMEWORK_SECRETS_KEY_FILE={keys['paths'].key_file}"
    assert words[words.index("--to") + 1] == str(data / "roboframework" / "secrets-trading.json")
    realtime = keys["client"].put("/v1/keys/KIS_PAPER_APP_KEY", json={"value": VALUE}).json()["reaches"][1]["command"]
    assert shlex.split(realtime)[shlex.split(realtime).index("--to") + 1] == str(tmp_path / "rt keys" / "rt.json")

    default = SecretPaths(key_file=config / "roboframework" / "secrets.key",
                          store_file=data / "roboframework" / "secrets.json")
    app = create_app(ApiSettings(trading_dir=keys["engine"]["folder"], secret_paths=default), token=TOKEN)
    client = TestClient(app, base_url="http://127.0.0.1:8731", headers={"authorization": f"Bearer {TOKEN}"})
    plain = client.put("/v1/keys/DART_API_KEY", json={"value": "dart"}).json()["reaches"][0]["command"]
    assert shlex.split(plain)[:3] == ["uv", "run", "python"]
    assert shlex.split(plain)[shlex.split(plain).index("--to") + 1] == str(data / "roboframework" / "secrets-collection.json")


def test_change_record_that_cannot_be_written(keys) -> None:
    """보관소에 쓴 뒤 바꾼 때의 기록을 쓰지 못해도 넣기·지우기는 성공이고 updated_at은 null이다.

    @doc: knowledge/semantic/design/EngineApi.md#213-get-v1keys
    """
    client, paths = keys["client"], keys["paths"]
    client.put("/v1/keys/DART_API_KEY", json={"value": "dart-1"})
    record = paths.store_file.with_name("secrets.json.changes.json")
    record.unlink()
    record.mkdir()  # 이 자리에 파일을 쓸 수 없다

    changed = client.put("/v1/keys/DART_API_KEY", json={"value": "dart-2"})

    assert changed.status_code == 200 and changed.json()["updated_at"] is None
    assert keys["store"].get("DART_API_KEY") == "dart-2"
    assert _entry(client.get("/v1/keys").json(), "DART_API_KEY")["updated_at"] is None
    gone = client.delete("/v1/keys/DART_API_KEY")
    assert gone.status_code == 200 and gone.json()["existed"] is True


def test_values_that_cannot_be_stored_are_400(keys) -> None:
    """짝 없는 서로게이트, 너무 깊은 JSON, 아주 긴 숫자는 500이 아니라 400 bad_value이고, 제어 문자가 든 값은 거절한다.

    @doc: knowledge/semantic/design/EngineApi.md#214-put-v1keysname
    """
    client = keys["client"]
    bodies = [
        b'{"value": "abc\\ud800def"}',
        b"[" * 100_000 + b"]" * 100_000,
        b'{"value": "x", "n": ' + b"9" * 5000 + b"}",
        b'{"value": "a\\u0000b"}',
        b'{"value": "a\\tb"}',
        b'{"value": "a\\u007fb"}',
        b"\xff\xfe",
    ]
    for body in bodies:
        response = client.put("/v1/keys/DART_API_KEY", content=body, headers={"content-type": "application/json"})
        assert response.status_code == 400 and response.json()["error"]["code"] == "bad_value", body[:30]
    assert keys["store"].get("DART_API_KEY") is None
    assert client.put("/v1/keys/DART_API_KEY", json={"value": "한글-값"}).status_code == 200
