"""정지가 매매에 닿는지 묻는 경로(2.30)의 단위 테스트. `engine-api check`는 정한 답을 내는 가짜 프로그램이고, docker와
진짜 `.env`를 쓰지 않는다.

@doc: knowledge/semantic/design/EngineApi.md#230-get-v1engine-check
"""

import json
import os
import sys
import threading
import time
from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.testclient import TestClient

from roboframework.api.app import create_app
from roboframework.api.engine_check import EngineCheckRoutes
from roboframework.api.settings import ApiSettings
from roboframework.services.engine_api import PASSED_PATHS, SettingsError, plan_api

TOKEN = "test-token-0123456789abcdef"
NOW = datetime(2027, 1, 10, 4, 0, tzinfo=UTC)
PATHS = ("trading_dir", "risk_settings", "targets_dir", "data_dir")

# 부른 것(인자, 환경)을 남기고 정한 답을 낸다. hold가 있으면 손자를 띄우고 그 파일이 없어질 때까지 기다린다.
_FAKE = r'''
import json, os, subprocess, sys, time
from pathlib import Path
here = Path(sys.argv[1])
hold = here / "hold"
grandchild = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"]).pid if hold.exists() else None
with (here / "calls.jsonl").open("a") as stream:
    stream.write(json.dumps({"argv": sys.argv[2:], "env": dict(os.environ), "group": os.getpgid(0)}) + "\n")
if (here / "leave").exists():
    os._exit(0)
while hold.exists():
    time.sleep(0.02)
if grandchild:
    os.kill(grandchild, 9)
answer = json.loads((here / "answer.json").read_text())
sys.stdout.write(answer["out"])
sys.exit(answer["code"])
'''


@pytest.fixture
def world(tmp_path: Path) -> Iterator[SimpleNamespace]:
    """엔진 API의 폴더 넷과 가짜 check. body를 바꾸고 answer()를 부르면 다음 답이 된다.

    @doc: knowledge/semantic/design/EngineApi.md#230-get-v1engine-check
    """
    fake = tmp_path / "fake"
    for name in ("fake", "trading", "risk", "targets", "data"):
        (tmp_path / name).mkdir()
    (fake / "check.py").write_text(_FAKE, encoding="utf-8")
    (tmp_path / "risk" / "risk.toml").write_text("", encoding="utf-8")
    places = {"trading_dir": tmp_path / "trading", "risk_settings": tmp_path / "risk" / "risk.toml",
              "targets_dir": tmp_path / "targets", "data_dir": tmp_path / "data"}
    found = SimpleNamespace(root=tmp_path, fake=fake, now=NOW, clients=[])
    found.settings = ApiSettings(**places, engine_env_file=tmp_path / ".env")
    found.environ = {"PATH": os.environ["PATH"], "HOME": str(tmp_path)}

    def answer(code: int = 0, out: str | None = None, **changes: Any) -> None:
        body = {"state": "running", "port": 8731, "token_file": "TOKEN-FILE", "container": "running",
                "settings": {name: str(path) for name, path in places.items()}, "problems": [], "warnings": [],
                "stop_reach": "yes", "findings": []}
        body = {name: value for name, value in (body | changes).items() if value != "gone"}
        text = json.dumps(body, ensure_ascii=False) + "\n" if out is None else out
        (fake / "answer.json").write_text(json.dumps({"code": code, "out": text}), encoding="utf-8")

    def client(settings: ApiSettings | None = None, timeout: float = 30.0) -> TestClient:
        settings = settings or found.settings
        routes = EngineCheckRoutes(settings, lambda: found.now, command=(sys.executable, str(fake / "check.py"), str(fake)),
                                   environ=found.environ, timeout=timeout)
        app = create_app(settings, token=TOKEN, clock=lambda: found.now, engine_check=routes)
        opened = TestClient(app, base_url="http://127.0.0.1:8731", headers={"Authorization": f"Bearer {TOKEN}"})
        opened.__enter__()
        found.clients.append(opened)
        return opened

    def ask(settings: ApiSettings | None = None, **options: Any) -> dict[str, Any]:
        response = client(settings, **options).get("/v1/engine-check")
        assert response.status_code == 200
        body = response.json()
        assert list(body) == ["status", "reason", "checked_at", "container", "settings", "findings", "problems", "warnings"]
        return body

    def calls() -> list[dict[str, Any]]:
        path = fake / "calls.jsonl"
        return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []

    found.answer, found.client, found.ask, found.calls = answer, client, ask, calls
    answer()
    yield found
    (fake / "hold").unlink(missing_ok=True)
    for opened in found.clients:
        opened.__exit__(None, None, None)


def _until(is_true: Callable[[], bool]) -> None:
    until = time.monotonic() + 15
    while not is_true():
        assert time.monotonic() < until
        time.sleep(0.01)


def _is_gone(group: int) -> bool:
    try:
        os.killpg(group, 0)
    except (ProcessLookupError, PermissionError):  # Mac은 거두지 않은 것만 남은 묶음에 PermissionError를 낸다
        return True
    return False


def _find(code: str, reach: str | None) -> dict[str, str | None]:
    return {"code": code, "reach": reach}


def test_same_only_when_everything_was_seen(world: SimpleNamespace) -> None:
    """모두 확인했을 때의 응답은 문서의 꼴이고, check의 다른 칸(토큰 파일, 포트)은 싣지 않는다.

    @doc: knowledge/semantic/design/EngineApi.md#230-get-v1engine-check
    """
    assert world.ask() == {
        "status": "same", "reason": None, "checked_at": NOW.isoformat(), "container": "running",
        "settings": {name: str(getattr(world.settings, name)) for name in PATHS},
        "findings": [], "problems": [], "warnings": [],
    }


@pytest.mark.parametrize(("code", "changes", "status", "reason"), [
    (5, {"state": "mismatch", "stop_reach": "no", "findings": [_find("risk_differs", "no")]}, "different", "risk_differs"),
    (5, {"state": "mismatch", "stop_reach": "no", "findings": [
        _find("shell_conflict", "unknown"), _find("targets_differs", None), _find("halt_symlink", "no"), _find("risk_differs", "no"),
    ]}, "different", "halt_symlink"),
    (5, {"state": "mismatch", "findings": [_find("targets_differs", None)]}, "unknown", "targets_differs"),
    (5, {"state": "mismatch", "stop_reach": "unknown", "container": "unreachable", "findings": [
        _find("targets_differs", None), _find("docker_unreachable", "unknown")]}, "unknown", "docker_unreachable"),
    (0, {"stop_reach": "unknown", "container": "daemon_off", "findings": [_find("daemon_off", "unknown")]}, "unknown", "daemon_off"),
    (0, {"state": "ready"}, "unknown", "check_failed"),
    (4, {"state": "port_in_use"}, "unknown", "check_failed"),
    (5, {}, "unknown", "check_failed"),
    (0, {"problems": ["까닭"]}, "unknown", "check_failed"),
    (0, {"problems": ["ROBOFRAMEWORK_JOURNAL_DIR"]}, "unknown", "check_failed"),
    *((0, {"container": name}, "unknown", "check_failed")
      for name in (None, "not_running", "unverified", "no_docker", "daemon_off", "unreachable")),
    (0, {"container": "stopped"}, "same", None),
    (0, {"stop_reach": "unknown"}, "unknown", "check_failed"),
    (1, {}, "unknown", "check_failed"),
    (1, {"stop_reach": "no", "findings": [_find("risk_differs", "no")]}, "unknown", "check_failed"),
    (2, {"stop_reach": "no", "findings": [_find("risk_differs", "no")]}, "unknown", "check_failed"),
], ids=lambda value: value if isinstance(value, str) else "")
def test_the_code_of_the_finding_decides(world: SimpleNamespace, code: int, changes: dict[str, Any], status: str, reason: str) -> None:
    """종료 코드 5를 그대로 다름으로 옮기지 않고 까닭의 이름으로 가른다. 조건이 하나라도 빠지면 same이 아니다.

    @doc: knowledge/semantic/design/EngineApi.md#230-get-v1engine-check
    """
    world.answer(code, **changes)
    body = world.ask()
    assert (body["status"], body["reason"]) == (status, reason)
    assert body["findings"] == ([] if code in (1, 2) else changes.get("findings", []))


@pytest.mark.parametrize("changes", [
    {"stop_reach": "gone"}, {"findings": "gone"}, {"settings": "gone"}, {"problems": "gone"},
    {"stop_reach": "maybe"}, {"stop_reach": "no"}, {"findings": [_find("risk_differs", "no")]},
    {"findings": [_find("daemon_off", "unknown")]}, {"findings": [_find("x", "other")]}, {"findings": ["x"]},
    {"findings": {}}, {"findings": ""},
    {"findings": [{"code": 3, "reach": None}]}, {"settings": None}, {"settings": {"trading_dir": "/a"}},
    {"settings": 3}, {"warnings": [3]}, {"container": 3}, {"state": None},
], ids=str)
def test_an_answer_that_is_not_whole_is_not_trusted(world: SimpleNamespace, changes: dict[str, Any]) -> None:
    """옛 check의 답(새 칸이 없음), 모양이 다른 답, 서로 어긋나는 답은 check_failed다.

    @doc: knowledge/semantic/design/EngineApi.md#230-get-v1engine-check
    """
    world.answer(0, **changes)
    body = world.ask()
    assert (body["status"], body["reason"], body["settings"], body["findings"]) == ("unknown", "check_failed", None, [])


@pytest.mark.parametrize("out", ["", "Traceback\n", "[]\n", "3\n", "{\n", "[" * 100_000])
def test_no_answer_is_unknown(world: SimpleNamespace, out: str) -> None:
    """답이 없거나 JSON이 아니면 check_failed다.

    @doc: knowledge/semantic/design/EngineApi.md#230-get-v1engine-check
    """
    world.answer(0, out)
    assert world.ask()["reason"] == "check_failed"


def test_bad_settings_are_told_without_the_other_values(world: SimpleNamespace) -> None:
    """2로 끝나면 까닭의 글만 싣는다. 정지와 상관없는 변수의 글은 값이 섞일 수 있어 어느 때나 뺀다.

    @doc: knowledge/semantic/design/EngineApi.md#230-get-v1engine-check
    """
    ours = "ROBOFRAMEWORK_TRADING_DIR must be an absolute path, got x"
    secret = "ROBOFRAMEWORK_SECRETS_FILE must be an absolute path, got KEY-VALUE"
    bad = {"state": "bad_settings", "settings": None, "container": None, "stop_reach": "unknown"}
    world.answer(2, **bad, problems=[ours])
    body = world.ask()
    assert (body["status"], body["reason"], body["problems"]) == ("unknown", "check_failed", [ours])
    world.answer(2, **bad, problems=[secret])
    assert "KEY-VALUE" not in json.dumps(world.ask())
    mixed = "셸의 ROBOFRAMEWORK_RISK_DIR와 ROBOFRAMEWORK_JOURNAL_DIR(KEY-VALUE)"
    world.answer(0, warnings=["Docker가 꺼져 있다.", secret, mixed], problems=[])
    body = world.ask()
    assert body["status"] == "same" and body["warnings"] == ["Docker가 꺼져 있다."]


def test_no_risk_settings_on_both_sides_is_not_the_same(world: SimpleNamespace) -> None:
    """위험 관리 설정이 양쪽에 다 없으면 경로는 같지만 정지를 걸 수 없다. check가 yes라 해도 same이 아니다.

    @doc: knowledge/semantic/design/EngineApi.md#230-get-v1engine-check
    """
    places = {name: getattr(world.settings, name) for name in PATHS} | {"risk_settings": None}
    world.answer(0, settings={name: path and str(path) for name, path in places.items()})
    body = world.ask(ApiSettings(**places, engine_env_file=world.settings.engine_env_file))
    assert (body["status"], body["reason"]) == ("unknown", "check_failed")


@pytest.mark.parametrize("name", [*PASSED_PATHS, "ROBOFRAMEWORK_TRADING_DIR"])
def test_the_variable_to_fix_is_named_without_its_value(world: SimpleNamespace, name: str) -> None:
    """2로 끝난 까닭이 다른 변수면 이름만 알린다. 글은 진짜 check의 것이고, 값에 다른 변수의 이름이 들어도 헷갈리지 않는다.

    @doc: knowledge/semantic/design/EngineApi.md#230-get-v1engine-check
    """
    value = "KEY-VALUE ROBOFRAMEWORK_SECRETS_FILE must be an absolute path, got ROBOFRAMEWORK_OTHER"
    env = {"ROBOFRAMEWORK_TRADING_DIR": str(world.root / "trading")} | {name: value}
    with pytest.raises(SettingsError) as raised:
        plan_api(env, {}, home=world.root, docker=lambda args: pytest.fail("docker"))
    bad = {"state": "bad_settings", "settings": None, "container": None, "stop_reach": "unknown"}
    world.answer(2, **bad, problems=[str(raised.value)])
    body = world.ask()
    assert (body["status"], body["reason"]) == ("unknown", "check_failed")
    assert body["problems"] == [f"환경 변수 파일의 {name}는 절대 경로여야 한다."]


@pytest.mark.parametrize(("code", "text"), [
    (2, "ROBOFRAMEWORK_KEY_VALUE must be an absolute path, got x"),
    (2, "KEY-VALUE: ROBOFRAMEWORK_SECRETS_FILE must be an absolute path, got x"),
    (2, "ROBOFRAMEWORK_SECRETS_FILE is wrong: KEY-VALUE"),
    (5, "ROBOFRAMEWORK_SECRETS_FILE must be an absolute path, got KEY-VALUE"),
])
def test_a_variable_that_is_not_certain_is_not_named(world: SimpleNamespace, code: int, text: str) -> None:
    """모르는 이름이거나 글의 꼴이 다르면 아무것도 싣지 않는다.

    @doc: knowledge/semantic/design/EngineApi.md#230-get-v1engine-check
    """
    world.answer(code, state="bad_settings", settings=None, container=None, stop_reach="unknown", problems=[text])
    body = world.ask()
    assert (body["reason"], body["problems"]) == ("check_failed", [])


@pytest.mark.parametrize("name", PATHS)
def test_a_path_that_is_not_the_one_in_use_is_stale(world: SimpleNamespace, name: str) -> None:
    """떠 있는 API의 경로가 지금의 환경 변수 파일과 다르면, check가 맞다고 해도 다름이다. 한쪽만 비어도 같다.

    @doc: knowledge/semantic/design/EngineApi.md#230-get-v1engine-check
    """
    places = {item: str(getattr(world.settings, item)) for item in PATHS}
    for value in (None, str(world.root / "other")):
        world.answer(0, settings=places | {name: value})
        body = world.ask()
        assert (body["status"], body["reason"]) == ("different", "stale_settings")
        assert body["findings"] == [_find("stale_settings", "no")] and name in body["problems"][0]
        assert body["settings"][name] == value
    if name != "trading_dir":
        world.answer()
        changed = {item: getattr(world.settings, item) for item in PATHS} | {name: None}
        body = world.ask(ApiSettings(**changed, engine_env_file=world.settings.engine_env_file))
        assert (body["status"], body["reason"]) == ("different", "stale_settings")


def test_stale_comes_before_unknown_and_after_the_other_differences(world: SimpleNamespace) -> None:
    """다름은 모름보다 먼저이고, 다름끼리는 check가 찾은 것이 먼저다.

    @doc: knowledge/semantic/design/EngineApi.md#230-get-v1engine-check
    """
    places = {name: str(getattr(world.settings, name)) for name in PATHS} | {"risk_settings": None}
    world.answer(0, settings=places, stop_reach="unknown", findings=[_find("no_risk_settings", "unknown")])
    assert world.ask()["reason"] == "stale_settings"
    world.answer(5, settings=places, state="mismatch", stop_reach="no", findings=[_find("risk_differs", "no")])
    assert world.ask()["reason"] == "risk_differs"


def test_a_link_to_the_same_folder_is_the_same(world: SimpleNamespace) -> None:
    """경로는 링크를 푼 실제 경로로 견준다.

    @doc: knowledge/semantic/design/EngineApi.md#230-get-v1engine-check
    """
    (world.root / "link").symlink_to(world.root / "trading")
    places = {name: str(getattr(world.settings, name)) for name in PATHS}
    world.answer(0, settings=places | {"trading_dir": str(world.root / "link")})
    assert world.ask()["status"] == "same"


@pytest.mark.parametrize("env_file", [None, Path("relative/.env")])
def test_an_api_not_started_by_run_does_not_know(world: SimpleNamespace, env_file: Path | None) -> None:
    """어느 환경 변수 파일로 떴는지 모르면 자식을 부르지 않는다.

    @doc: knowledge/semantic/design/EngineApi.md#230-get-v1engine-check
    """
    body = world.ask(ApiSettings(trading_dir=world.root / "trading", engine_env_file=env_file))
    assert (body["status"], body["reason"]) == ("unknown", "not_started_by_run") and world.calls() == []


def test_the_child_gets_no_setting_of_the_api(world: SimpleNamespace) -> None:
    """인자는 check, --json, 환경 변수 파일뿐이고, 정한 이름의 환경 변수만 넘긴다.

    @doc: knowledge/semantic/design/EngineApi.md#230-get-v1engine-check
    """
    passed = {"LANG": "C.UTF-8", "XDG_STATE_HOME": "/s", "XDG_RUNTIME_DIR": "/r", "DOCKER_HOST": "unix:///d"}
    world.environ |= passed | {
        "ROBOFRAMEWORK_RISK_DIR": "/old", "ROBOFRAMEWORK_ENGINE_ENV_FILE": "/old/.env", "SUPABASE_URL": "x", "KIS_APP_KEY": "x",
    }
    assert world.ask()["status"] == "same"
    (call,) = world.calls()
    assert call["argv"] == ["check", "--json", "--env-file", str(world.root / ".env")]
    kept = {name: value for name, value in call["env"].items() if name not in ("LC_CTYPE", "__CF_USER_TEXT_ENCODING")}
    assert kept == {"PATH": os.environ["PATH"], "HOME": str(world.root)} | passed


def test_the_env_file_comes_from_the_variable_of_run() -> None:
    """`ROBOFRAMEWORK_ENGINE_ENV_FILE`을 읽는다. 틀린 값도 API가 뜨는 것을 막지 않는다.

    @doc: knowledge/semantic/design/EngineApi.md#4-켜기
    """
    base = {"ROBOFRAMEWORK_TRADING_DIR": "/t"}
    assert ApiSettings.from_env(base).engine_env_file is None
    for value in ("/a/.env", "a/.env"):
        assert ApiSettings.from_env(base | {"ROBOFRAMEWORK_ENGINE_ENV_FILE": value}).engine_env_file == Path(value)


def test_questions_share_the_running_check(world: SimpleNamespace) -> None:
    """도는 중에 물으면 같은 답을 함께 기다리고, 시작한 때를 적는다. 그동안 정지는 바로 답한다. 끝난 답은 다시 주지 않는다.

    @doc: knowledge/semantic/design/EngineApi.md#230-get-v1engine-check
    """
    client, answers = world.client(), []
    (world.fake / "hold").touch()
    askers = [threading.Thread(target=lambda: answers.append(client.get("/v1/engine-check").json())) for _ in range(3)]
    askers[0].start()
    _until(lambda: len(world.calls()) == 1)
    world.now = NOW + timedelta(seconds=30)
    for asker in askers[1:]:
        asker.start()
    began = time.monotonic()
    assert client.post("/v1/safety/stop").json()["stopped"] is True
    assert client.get("/v1/health").json()["api_version"] == 1
    assert time.monotonic() - began < 10 and answers == []
    time.sleep(0.3)  # 뒤의 둘이 닿을 틈
    (world.fake / "hold").unlink()
    for asker in askers:
        asker.join(20)
    assert len(answers) == 3 and answers[0] == answers[1] == answers[2] and answers[0]["checked_at"] == NOW.isoformat()
    assert len(world.calls()) == 1
    world.answer(0, stop_reach="unknown", findings=[_find("no_container", "unknown")])
    again = client.get("/v1/engine-check").json()
    assert again["reason"] == "no_container" and again["checked_at"] == world.now.isoformat() and len(world.calls()) == 2


@pytest.mark.parametrize("leaves", [False, True])
def test_a_slow_check_is_ended_with_its_children(world: SimpleNamespace, leaves: bool) -> None:
    """시간을 넘기면 timeout이고, 자식이 부른 것까지 남지 않는다. 자식만 먼저 끝나고 그 아래가 남아도 같다.

    @doc: knowledge/semantic/design/EngineApi.md#230-get-v1engine-check
    """
    (world.fake / "hold").touch()
    if leaves:
        (world.fake / "leave").touch()
    body = world.ask(timeout=2.0)
    assert (body["status"], body["reason"], body["settings"]) == ("unknown", "timeout", None)
    (call,) = world.calls()
    _until(lambda: _is_gone(call["group"]))


def test_a_command_that_cannot_start_is_unknown(world: SimpleNamespace) -> None:
    """자식을 띄우지 못해도 오류가 아니라 모름이다.

    @doc: knowledge/semantic/design/EngineApi.md#230-get-v1engine-check
    """
    routes = EngineCheckRoutes(world.settings, lambda: NOW, command=(str(world.root / "missing"),), environ={})
    app = create_app(world.settings, token=TOKEN, engine_check=routes)
    with TestClient(app, base_url="http://127.0.0.1:8731", headers={"Authorization": f"Bearer {TOKEN}"}) as client:
        assert client.get("/v1/engine-check").json()["reason"] == "check_failed"


def test_shutting_down_ends_the_check(world: SimpleNamespace) -> None:
    """API가 꺼질 때 도는 확인을 바로 끝내고, 그 뒤에는 새로 띄우지 않는다.

    @doc: knowledge/semantic/design/EngineApi.md#230-get-v1engine-check
    """
    client, answers = world.client(), []
    (world.fake / "hold").touch()
    asker = threading.Thread(target=lambda: answers.append(client.get("/v1/engine-check").json()))
    asker.start()
    _until(lambda: len(world.calls()) == 1)
    client.app.state.stop_workers()
    asker.join(20)
    assert [body["reason"] for body in answers] == ["check_failed"]
    _until(lambda: _is_gone(world.calls()[0]["group"]))
    (world.fake / "hold").unlink()
    assert client.get("/v1/engine-check").json()["reason"] == "check_failed" and len(world.calls()) == 1


def test_the_token_is_needed(world: SimpleNamespace) -> None:
    """토큰이 없으면 401이고 자식을 부르지 않는다.

    @doc: knowledge/semantic/design/EngineApi.md#31-인증
    """
    assert world.client().get("/v1/engine-check", headers={"Authorization": ""}).status_code == 401
    assert world.calls() == []
