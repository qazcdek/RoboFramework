"""python -m roboframework.api 명령의 단위 테스트. 서버는 띄우지 않고 가짜 serve를 준다.

@doc: knowledge/semantic/design/EngineApi.md#6-테스트
"""

import socket
import stat
from pathlib import Path

import pytest
import uvicorn

from fastapi.testclient import TestClient

from roboframework.api.cli import main


def test_writes_a_600_token_and_removes_it(tmp_path: Path) -> None:
    """토큰 파일은 권한 600이고 앱이 그 토큰만 받으며, 끝나면 지운다.

    @doc: knowledge/semantic/design/EngineApi.md#4-켜기
    """
    seen = {}

    def serve(app, host, port):
        token_file = tmp_path / "account" / "api" / "token"
        seen["mode"] = stat.S_IMODE(token_file.stat().st_mode)
        token = token_file.read_text(encoding="utf-8").strip()
        client = TestClient(app, base_url="http://localhost:8731")
        seen["right"] = client.get("/v1/health", headers={"authorization": f"Bearer {token}"}).status_code
        seen["wrong"] = client.get("/v1/health", headers={"authorization": "Bearer x"}).status_code
        seen["where"] = (host, port)

    code = main(["--port", "0"], environ={"ROBOFRAMEWORK_TRADING_DIR": str(tmp_path / "account")}, serve=serve)

    assert code == 0
    assert seen == {"mode": 0o600, "right": 200, "wrong": 401, "where": ("127.0.0.1", 0)}
    assert not (tmp_path / "account" / "api" / "token").exists()


def test_token_file_option_and_cleanup_on_error(tmp_path: Path) -> None:
    """--token-file로 경로를 바꾸고, 서버가 실패해도 토큰 파일을 지운다.

    @doc: knowledge/semantic/design/EngineApi.md#4-켜기
    """
    token_file = tmp_path / "elsewhere" / "token"

    def serve(app, host, port):
        assert token_file.exists()
        raise RuntimeError("boom")

    environ = {"ROBOFRAMEWORK_TRADING_DIR": str(tmp_path)}
    try:
        main(["--token-file", str(token_file), "--port", "0"], environ=environ, serve=serve)
    except RuntimeError:
        pass
    assert not token_file.exists()


def test_refuses_outside_hosts_and_missing_settings(tmp_path: Path, capsys) -> None:
    """밖 주소와 계좌 폴더가 없는 설정은 2로 끝나고 서버를 띄우지 않는다.

    @doc: knowledge/semantic/design/EngineApi.md#4-켜기
    """
    def serve(app, host, port):
        raise AssertionError("must not serve")

    environ = {"ROBOFRAMEWORK_TRADING_DIR": str(tmp_path)}
    assert main(["--host", "0.0.0.0"], environ=environ, serve=serve) == 2
    assert main([], environ={}, serve=serve) == 2
    assert main([], environ={"ROBOFRAMEWORK_TRADING_DIR": "relative"}, serve=serve) == 2
    assert "ROBOFRAMEWORK_TRADING_DIR" in capsys.readouterr().err
    assert not (tmp_path / "api").exists()


def test_second_api_leaves_the_first_token_alone(tmp_path: Path, capsys) -> None:
    """먼저 켠 API가 떠 있으면 두 번째는(포트가 달라도) 토큰 파일을 덮거나 지우지 않고 3으로 끝난다.

    @doc: knowledge/semantic/design/EngineApi.md#4-켜기
    """
    environ = {"ROBOFRAMEWORK_TRADING_DIR": str(tmp_path)}
    token_file = tmp_path / "api" / "token"
    seen = {}

    def first(app, host, port):
        token = token_file.read_text(encoding="utf-8")

        def second(app, host, port):
            raise AssertionError("the second api must not serve")

        seen["same port"] = main(["--port", "0"], environ=environ, serve=second)
        seen["other port"] = main(["--port", "0", "--host", "localhost"], environ=environ, serve=second)
        seen["kept"] = token_file.read_text(encoding="utf-8") == token
        status = TestClient(app, base_url="http://127.0.0.1").get(
            "/v1/health", headers={"authorization": f"Bearer {token.strip()}"}).status_code
        seen["still works"] = status

    assert main(["--port", "0"], environ=environ, serve=first) == 0
    assert seen == {"same port": 3, "other port": 3, "kept": True, "still works": 200}
    assert "another engine api is running" in capsys.readouterr().err
    assert not token_file.exists()


def test_removes_only_its_own_token(tmp_path: Path) -> None:
    """끝낼 때 토큰 파일이 다른 토큰으로 바뀌어 있으면 지우지 않는다.

    @doc: knowledge/semantic/design/EngineApi.md#4-켜기
    """
    token_file = tmp_path / "api" / "token"

    def serve(app, host, port):
        token_file.write_text("someone-else\n", encoding="utf-8")

    assert main(["--port", "0"], environ={"ROBOFRAMEWORK_TRADING_DIR": str(tmp_path)}, serve=serve) == 0
    assert token_file.read_text(encoding="utf-8") == "someone-else\n"


def test_port_in_use_exits_4(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys) -> None:
    """포트를 남이 쓰면 토큰 파일을 쓰지 않고 4로 끝난다. 검사 뒤 uvicorn이 묶지 못해도 4이고 토큰을 지운다.

    @doc: knowledge/semantic/design/EngineApi.md#4-켜기
    """
    environ = {"ROBOFRAMEWORK_TRADING_DIR": str(tmp_path)}
    with socket.socket() as busy:
        busy.bind(("127.0.0.1", 0))
        busy.listen()
        port = busy.getsockname()[1]
        assert main(["--port", str(port)], environ=environ, serve=lambda *a: None) == 4
    assert "already in use" in capsys.readouterr().err
    assert not (tmp_path / "api" / "token").exists()

    def refuse(*args, **kwargs):
        assert (tmp_path / "api" / "token").exists()
        raise SystemExit(1)

    monkeypatch.setattr(uvicorn.Server, "run", refuse)
    monkeypatch.setattr("signal.signal", lambda *args: None)
    assert main(["--port", "0"], environ=environ) == 4
    assert not (tmp_path / "api" / "token").exists()
    # 묶지 못하면 uvicorn은 시작하지 않은 채 돌아오기도 한다.
    monkeypatch.setattr(uvicorn.Server, "run", lambda self, sockets=None: None)
    assert main(["--port", "0"], environ=environ) == 4
