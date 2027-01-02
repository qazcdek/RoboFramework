"""Docker 정리 경로(2.21~2.25)의 단위 테스트.

도구 명령은 진짜 정리 도구(run_cli)를 가짜 docker·systemctl로 돌리는 작은 프로그램이다. 진짜 docker와
systemctl을 부르지 않고, 경로는 모두 임시 폴더(HOME, XDG_*)라 진짜 설정 폴더를 읽거나 쓰지 않는다.

@doc: knowledge/semantic/design/EngineApi.md#221-get-v1docker-cleanup
"""

import json
import os
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from roboframework.api.app import create_app
from roboframework.api.docker_cleanup import DockerCleanupRoutes
from roboframework.api.settings import ApiSettings

TOKEN = "test-token-0123456789abcdef"
NOW = datetime(2027, 1, 10, 4, 0, tzinfo=UTC)
LABEL = "org.roboframework.project"

_FAKE_TOOL = r'''
import json, os, sys, time
from pathlib import Path
from roboframework.services.docker_cleanup import CommandMissingError, CommandResult, run_cli

state = Path(os.environ["XDG_STATE_HOME"])
behaviour = json.loads((state / "fake.json").read_text()) if (state / "fake.json").exists() else {}
(state / "env.json").write_text(json.dumps(dict(os.environ)))
images = behaviour.get("images", [])

def runner(args):
    with (state / "calls.jsonl").open("a") as stream:
        stream.write(json.dumps(list(args)) + "\n")
    tool = args[0]
    if behaviour.get(tool) == "missing":
        raise CommandMissingError(f"{tool} not found")
    if tool == "systemctl":
        if behaviour.get("systemctl") == "fail":
            return CommandResult(1, "", "Failed to connect to bus: No medium found")
        return CommandResult(0)
    rest = list(args[1:])
    if behaviour.get("docker") == "stopped":
        return CommandResult(1, "", "Cannot connect to the Docker daemon. Is the docker daemon running?")
    if rest[:2] == ["image", "ls"]:
        ids = [i["id"] for i in images if not i.get("tags") and i.get("label") == "roboframework"]
        return CommandResult(0, "\n".join(ids))
    if rest[:2] == ["container", "ls"]:
        return CommandResult(0, "c1" if any(i.get("in_use") for i in images) else "")
    if rest[:2] == ["container", "inspect"]:
        return CommandResult(0, "\n".join(i["id"] for i in images if i.get("in_use")))
    if rest[:2] == ["image", "inspect"]:
        wanted = set(rest[2:])
        return CommandResult(0, json.dumps([
            {"Id": i["id"], "RepoTags": i.get("tags", []), "Size": i["size"],
             "Config": {"Labels": {"org.roboframework.project": i.get("label")}}}
            for i in images if i["id"] in wanted]))
    if rest[:2] == ["image", "rm"]:
        return CommandResult(0, rest[2])
    if rest[:2] == ["system", "df"]:
        return CommandResult(0, json.dumps({"Type": "Build Cache", "Size": "15.2GB", "Reclaimable": "12.3GB"}))
    if rest[:2] == ["builder", "prune"]:
        return CommandResult(0, "Deleted build cache objects:\nabc\nTotal:\t1.2GB")
    return CommandResult(2, "", "unexpected docker call")

action = sys.argv[1]
if action == "enable":
    counter = state / "enable_count"
    count = int(counter.read_text()) + 1 if counter.exists() else 1
    counter.write_text(str(count))
    mode = behaviour.get("enable_always") or (behaviour.get("enable_first") if count == 1 else None)
    if mode == "sleep":
        time.sleep(30)
    if mode == "die":
        os._exit(3)  # 답 없이 죽음
    if mode == "systemctl":
        behaviour["systemctl"] = "fail"
if action == "enable" and behaviour.get("enable_after") == "die":
    # 예약을 걸고 설정까지 켠 뒤 답 없이 죽는다.
    run_cli(action, as_json=True, environ=os.environ, runner=runner, platform="linux", out=open(os.devnull, "w"))
    os._exit(3)
if action == "disable" and behaviour.get("disable") == "die":
    os._exit(3)
if action == "run":
    time.sleep(behaviour.get("run_delay", 0))
sys.exit(run_cli(action, as_json="--json" in sys.argv, environ=os.environ, runner=runner, platform="linux"))
'''


@pytest.fixture
def cleanup(tmp_path: Path):
    """임시 HOME·XDG 폴더와 가짜 도구 명령을 쓰는 앱. behave로 가짜 docker·systemctl의 동작을 정한다.

    @doc: knowledge/semantic/design/EngineApi.md#6-테스트
    """
    home = tmp_path / "home"
    environ = {
        "HOME": str(home),
        "XDG_CONFIG_HOME": str(home / ".config"),
        "XDG_STATE_HOME": str(home / ".local" / "state"),
        "PATH": os.environ.get("PATH", ""),
        "TELEGRAM_BOT_TOKEN": "123:secret",
        "ROBOFRAMEWORK_SECRETS_FILE": "/secret/place",
    }
    state = home / ".local" / "state"
    state.mkdir(parents=True)
    script = tmp_path / "fake_tool.py"
    script.write_text(_FAKE_TOOL, encoding="utf-8")
    routes = DockerCleanupRoutes(lambda: NOW, command=(sys.executable, str(script)), environ=environ, timeout=5)
    folder = tmp_path / "account"
    folder.mkdir()
    app = create_app(ApiSettings(trading_dir=folder), token=TOKEN, docker_cleanup=routes)
    # 한 이벤트 루프를 계속 쓴다(정리는 요청이 끝난 뒤에도 그 루프에서 돈다. uvicorn과 같다).
    client = TestClient(app, base_url="http://127.0.0.1:8731", headers={"authorization": f"Bearer {TOKEN}"})
    client.__enter__()

    def behave(**values: object) -> None:
        (state / "fake.json").write_text(json.dumps(values), encoding="utf-8")

    def calls() -> list[list[str]]:
        path = state / "calls.jsonl"
        return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []

    settings_file = home / ".config" / "roboframework" / "docker-cleanup.json"
    units = home / ".config" / "systemd" / "user"
    yield {"client": client, "behave": behave, "calls": calls, "settings": settings_file, "units": units,
            "state": state, "log": state / "roboframework" / "docker-cleanup.jsonl", "app": app}  # fmt: skip
    client.__exit__(None, None, None)


IMAGES = [
    {"id": "sha256:old", "size": 6_200_000_000, "label": "roboframework"},
    {"id": "sha256:used", "size": 100, "label": "roboframework", "in_use": True},
    {"id": "sha256:named", "size": 100, "label": "roboframework", "tags": ["roboframework:latest"]},
    {"id": "sha256:other", "size": 100, "label": "someone-else"},
]


def _wait_idle(client: TestClient) -> dict:
    for _ in range(200):
        body = client.get("/v1/docker-cleanup").json()
        if not body["running"]:
            return body
        time.sleep(0.05)
    raise AssertionError("the cleanup did not end")


def test_status_without_docker_and_with_broken_settings(cleanup) -> None:
    """상태는 docker를 부르지 않는다: 기본값, 깨진 설정의 null과 까닭, 경로가 임시 폴더다.

    @doc: knowledge/semantic/design/EngineApi.md#221-get-v1docker-cleanup
    """
    cleanup["behave"](docker="missing", systemctl="missing")
    body = cleanup["client"].get("/v1/docker-cleanup").json()
    assert body["settings"] == {"enabled": False, "schedule": "weekly", "weekday": "sun", "time": "04:30",
                                "build_cache": {"enabled": False, "older_than_days": 14}}  # fmt: skip
    assert body["settings_error"] is None and body["last"] is None and body["running"] is False
    assert body["schedule"] == {"kind": "systemd-user", "installed": False, "unit": "roboframework-docker-cleanup.timer"}
    assert body["settings_file"] == str(cleanup["settings"])
    assert cleanup["calls"]() == []
    cleanup["settings"].parent.mkdir(parents=True)
    cleanup["settings"].write_text('{"enabled": true, "colour": "red"}', encoding="utf-8")
    broken = cleanup["client"].get("/v1/docker-cleanup")
    assert broken.status_code == 200 and broken.json()["settings"] is None
    assert "colour" in broken.json()["settings_error"]


def test_preview_and_docker_unavailable(cleanup) -> None:
    """미리 보기는 지울 이미지(라벨 있고 이름 없고 쓰지 않음)와 뺀 수, 빌드 캐시 크기다. docker가 없거나 멈추면 503이다.

    @doc: knowledge/semantic/design/EngineApi.md#222-get-v1docker-cleanuppreview
    """
    client = cleanup["client"]
    cleanup["behave"](images=IMAGES)
    body = client.get("/v1/docker-cleanup/preview").json()
    assert body["images"] == [{"id": "sha256:old", "size": 6_200_000_000}] and body["image_bytes"] == 6_200_000_000
    assert body["skipped_in_use"] == 1 and body["enabled"] is False
    assert body["build_cache"] == {"enabled": False, "older_than_days": 14, "total": "15.2GB", "reclaimable": "12.3GB"}
    for mode, words in (("missing", "docker not found"), ("stopped", "Cannot connect")):
        cleanup["behave"](docker=mode)
        response = client.get("/v1/docker-cleanup/preview")
        assert response.status_code == 503 and response.json()["error"]["code"] == "docker_unavailable"
        assert words in response.json()["error"]["message"]
    cleanup["settings"].parent.mkdir(parents=True)
    cleanup["settings"].write_text("{", encoding="utf-8")
    assert client.get("/v1/docker-cleanup/preview").json()["error"]["code"] == "cleanup_settings_broken"


def test_change_settings_rejects_unknown_and_wrong_values(cleanup) -> None:
    """모르는 키와 틀린 값은 400(글에 키 이름)이고 파일과 예약을 바꾸지 않는다.

    @doc: knowledge/semantic/design/EngineApi.md#223-put-v1docker-cleanupsettings
    """
    client = cleanup["client"]
    for body, words in (
        ({"colour": "red"}, "colour"), ({"build_cache": {"size": 1}}, "build_cache.size"),
        ({"schedule": "hourly"}, "schedule"), ({"weekday": "sunday"}, "weekday"), ({"time": "25:00"}, "time"),
        ({"enabled": "yes"}, "enabled"), ({"build_cache": {"older_than_days": 0}}, "older_than_days"),
        ({"build_cache": []}, "build_cache"), ([], "object"),
    ):  # fmt: skip
        response = client.put("/v1/docker-cleanup/settings", json=body)
        assert response.status_code == 400 and response.json()["error"]["code"] == "bad_request", body
        assert words in response.json()["error"]["message"]
    assert client.put("/v1/docker-cleanup/settings", content=b"{", headers={"content-type": "application/json"}).status_code == 400
    assert not cleanup["settings"].exists() and cleanup["calls"]() == []


def test_turn_on_change_and_turn_off(cleanup) -> None:
    """켜면 예약을 걸고 켜졌다고 답하고, 일부만 바꾸면 덮어 쓰고 예약을 다시 걸며, 끄면 예약을 지운다.

    @doc: knowledge/semantic/design/EngineApi.md#223-put-v1docker-cleanupsettings
    """
    client = cleanup["client"]
    on = client.put("/v1/docker-cleanup/settings", json={"enabled": True, "schedule": "daily", "time": "03:00",
                                                         "build_cache": {"enabled": True}})  # fmt: skip
    assert on.status_code == 200
    body = on.json()
    assert body["settings"] == {"enabled": True, "schedule": "daily", "weekday": "sun", "time": "03:00",
                                "build_cache": {"enabled": True, "older_than_days": 14}}  # fmt: skip
    assert body["schedule"]["installed"] is True
    assert "OnCalendar=*-*-* 03:00:00" in (cleanup["units"] / "roboframework-docker-cleanup.timer").read_text()
    assert ["systemctl", "--user", "enable", "--now", "roboframework-docker-cleanup.timer"] in cleanup["calls"]()
    moved = client.put("/v1/docker-cleanup/settings", json={"schedule": "weekly", "weekday": "mon"}).json()
    assert moved["settings"]["enabled"] is True and moved["settings"]["build_cache"]["enabled"] is True
    assert "OnCalendar=Mon *-*-* 03:00:00" in (cleanup["units"] / "roboframework-docker-cleanup.timer").read_text()
    off = client.put("/v1/docker-cleanup/settings", json={"enabled": False}).json()
    assert off["settings"]["enabled"] is False and off["schedule"]["installed"] is False
    assert json.loads(cleanup["settings"].read_text())["enabled"] is False


def test_failed_schedule_is_not_reported_as_on(cleanup) -> None:
    """예약을 걸지 못하면 502이고 설정은 꺼진 채, 단위 파일은 치워진다.

    @doc: knowledge/semantic/design/EngineApi.md#223-put-v1docker-cleanupsettings
    """
    client = cleanup["client"]
    cleanup["behave"](systemctl="fail")
    response = client.put("/v1/docker-cleanup/settings", json={"enabled": True})
    assert response.status_code == 502 and response.json()["error"]["code"] == "schedule_failed"
    assert "cleanup stays off" in response.json()["error"]["message"]
    assert response.json()["error"]["state"] == {"outcome": "stayed_off", "enabled": False, "schedule_installed": False}
    status = client.get("/v1/docker-cleanup").json()
    assert status["settings"]["enabled"] is False and status["schedule"]["installed"] is False


def test_turning_off_works_with_broken_settings(cleanup) -> None:
    """설정이 깨져도 끄기는 예약만 지우고 200이다. 일부만 바꾸기는 409, 다섯 키를 모두 주면 새로 쓴다.

    @doc: knowledge/semantic/design/EngineApi.md#223-put-v1docker-cleanupsettings
    """
    client = cleanup["client"]
    assert client.put("/v1/docker-cleanup/settings", json={"enabled": True}).status_code == 200
    cleanup["settings"].write_text("{", encoding="utf-8")
    partial = client.put("/v1/docker-cleanup/settings", json={"time": "02:00"})
    assert partial.status_code == 409 and partial.json()["error"]["code"] == "cleanup_settings_broken"
    off = client.put("/v1/docker-cleanup/settings", json={"enabled": False})
    assert off.status_code == 200 and off.json()["settings"] is None and off.json()["settings_error"]
    assert off.json()["schedule"]["installed"] is False and cleanup["settings"].read_text() == "{"
    full = {"enabled": False, "schedule": "daily", "weekday": "sun", "time": "02:00",
            "build_cache": {"enabled": False, "older_than_days": 3}}  # fmt: skip
    replaced = client.put("/v1/docker-cleanup/settings", json=full)
    assert replaced.status_code == 200 and replaced.json()["settings"] == full


def test_run_now(cleanup) -> None:
    """지금 정리하기: 꺼져 있으면 409, 켜져 있으면 202로 바로 답하고, 도는 동안 겹친 요청은 409이며 다른 경로가 바로 답한다.
    지우는 것은 라벨 있고 이름 없고 쓰지 않는 이미지와 켰을 때의 빌드 캐시뿐이다. 자식에 키·토큰을 넘기지 않는다.

    @doc: knowledge/semantic/design/EngineApi.md#224-post-v1docker-cleanuprun
    """
    client = cleanup["client"]
    refused = client.post("/v1/docker-cleanup/run")
    assert refused.status_code == 409 and refused.json()["error"]["code"] == "cleanup_disabled"
    client.put("/v1/docker-cleanup/settings", json={"enabled": True, "build_cache": {"enabled": True}})
    cleanup["behave"](images=IMAGES, run_delay=1.5)

    started = client.post("/v1/docker-cleanup/run")
    assert started.status_code == 202 and started.json() == {"started": True, "started_at": NOW.isoformat()}
    begin = time.monotonic()
    again = client.post("/v1/docker-cleanup/run")
    assert again.status_code == 409 and again.json()["error"]["code"] == "cleanup_busy"
    busy = client.put("/v1/docker-cleanup/settings", json={"time": "02:00"})
    assert busy.status_code == 409 and busy.json()["error"]["code"] == "cleanup_busy"
    status = client.get("/v1/docker-cleanup").json()
    assert client.get("/v1/safety").status_code == 200
    assert time.monotonic() - begin < 1.0  # 정리를 기다리지 않았다
    assert status["running"] is True and status["run_started_at"] == NOW.isoformat()

    done = _wait_idle(client)
    assert done["last"]["status"] == "done" and done["last"]["images"] == [{"id": "sha256:old", "size": 6_200_000_000}]
    assert done["last"]["build_cache"]["reclaimed"] == "1.2GB" and done["last_request"] is None
    removed = [call for call in cleanup["calls"]() if call[:3] == ["docker", "image", "rm"]]
    assert removed == [["docker", "image", "rm", "sha256:old"]]
    assert ["docker", "builder", "prune", "--force", "--filter", "until=336h"] in cleanup["calls"]()
    env = json.loads((cleanup["state"] / "env.json").read_text())
    assert "TELEGRAM_BOT_TOKEN" not in env and "ROBOFRAMEWORK_SECRETS_FILE" not in env
    assert env["XDG_CONFIG_HOME"].startswith(str(cleanup["settings"].parents[2]))


def test_run_without_docker_and_with_settings_broken_midway(cleanup) -> None:
    """docker가 없으면 도구가 failed를 기록하고, 깨진 설정이면 시작하지 않고 409다.

    @doc: knowledge/semantic/design/EngineApi.md#224-post-v1docker-cleanuprun
    """
    client = cleanup["client"]
    client.put("/v1/docker-cleanup/settings", json={"enabled": True})
    cleanup["behave"](docker="missing")
    assert client.post("/v1/docker-cleanup/run").status_code == 202
    done = _wait_idle(client)
    assert done["last"]["status"] == "failed" and "docker not found" in done["last"]["failures"][0]["detail"]
    cleanup["settings"].write_text("{", encoding="utf-8")
    response = client.post("/v1/docker-cleanup/run")
    assert response.status_code == 409 and response.json()["error"]["code"] == "cleanup_settings_broken"


def test_needs_the_token(cleanup) -> None:
    """토큰 없이는 읽지도 바꾸지도 정리하지도 못한다.

    @doc: knowledge/semantic/design/EngineApi.md#225-docker-정리-오류
    """
    anonymous = TestClient(cleanup["app"], base_url="http://127.0.0.1:8731")
    for method, path in (("get", "/v1/docker-cleanup"), ("get", "/v1/docker-cleanup/preview"),
                         ("put", "/v1/docker-cleanup/settings"), ("post", "/v1/docker-cleanup/run")):  # fmt: skip
        response = getattr(anonymous, method)(path)
        assert response.status_code == 401 and response.json()["error"]["code"] == "unauthorized"
    assert cleanup["calls"]() == [] and not cleanup["settings"].exists()


@pytest.mark.parametrize(
    ("mode", "status", "code"),
    [("systemctl", 502, "schedule_failed"), ("sleep", 504, "cleanup_timeout"), ("die", 500, "cleanup_failed")],
)
def test_changing_cleanup_that_was_on_puts_it_back(cleanup, mode: str, status: int, code: str) -> None:
    """켜져 있던 정리의 시각만 바꾸다 예약 실패·시간 넘김·답 없이 죽음이면 앞 설정과 예약으로 되돌리고 그렇게 말한다.
    되돌리기도 실패하면 켜져 있던 정리가 꺼졌다고 말하고, 뒷정리도 실패해 단위 파일이 남으면 그것도 말한다.

    @doc: knowledge/semantic/design/EngineApi.md#223-put-v1docker-cleanupsettings
    """
    client, timer = cleanup["client"], cleanup["units"] / "roboframework-docker-cleanup.timer"
    assert client.put("/v1/docker-cleanup/settings", json={"enabled": True, "time": "04:30"}).status_code == 200
    (cleanup["state"] / "enable_count").unlink()

    cleanup["behave"](enable_first=mode)
    first = client.put("/v1/docker-cleanup/settings", json={"time": "02:00"})
    assert first.status_code == status and first.json()["error"]["code"] == code
    assert first.json()["error"]["state"] == {"outcome": "restored", "enabled": True, "schedule_installed": True}
    assert "still on" in first.json()["error"]["message"]
    now = client.get("/v1/docker-cleanup").json()
    assert now["settings"]["enabled"] is True and now["settings"]["time"] == "04:30"
    assert "04:30:00" in timer.read_text()

    (cleanup["state"] / "enable_count").unlink()
    cleanup["behave"](enable_always=mode)
    second = client.put("/v1/docker-cleanup/settings", json={"time": "02:00"})
    assert second.status_code == status and second.json()["error"]["code"] == code
    assert second.json()["error"]["state"] == {"outcome": "turned_off", "enabled": False, "schedule_installed": False}
    assert "cleanup that was on is now off" in second.json()["error"]["message"]
    assert client.get("/v1/docker-cleanup").json()["settings"]["enabled"] is False


def test_cleanup_after_failure_that_leaves_unit_files(cleanup) -> None:
    """되돌리기와 뒷정리가 모두 실패해 단위 파일이 남으면 답이 그것을 말한다.

    @doc: knowledge/semantic/design/EngineApi.md#223-put-v1docker-cleanupsettings
    """
    client = cleanup["client"]
    assert client.put("/v1/docker-cleanup/settings", json={"enabled": True}).status_code == 200
    cleanup["behave"](enable_always="die", disable="die")
    response = client.put("/v1/docker-cleanup/settings", json={"time": "02:00"})
    error = response.json()["error"]
    assert response.status_code == 500 and error["code"] == "cleanup_failed"
    assert error["state"] == {"outcome": "turned_off", "enabled": False, "schedule_installed": True}
    assert "unit files are left behind" in error["message"]


def test_tool_that_turned_cleanup_on_before_dying(cleanup) -> None:
    """enable이 설정까지 켜 놓고 죽고 뒷정리 disable도 실패하면 꺼졌다고 말하지 않는다(left_on, enabled 참).

    @doc: knowledge/semantic/design/EngineApi.md#223-put-v1docker-cleanupsettings
    """
    client = cleanup["client"]
    cleanup["behave"](enable_after="die", disable="die")
    response = client.put("/v1/docker-cleanup/settings", json={"enabled": True})
    error = response.json()["error"]
    assert response.status_code == 500 and error["code"] == "cleanup_failed"
    assert error["state"] == {"outcome": "left_on", "enabled": True, "schedule_installed": True}
    assert "cleanup is on" in error["message"] and "off" not in error["message"].split("(")[0]
    assert client.get("/v1/docker-cleanup").json()["settings"]["enabled"] is True
