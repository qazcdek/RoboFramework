"""Docker 정리 도구: 가짜 docker와 systemctl로 지우는 것과 지우지 않는 것, 예약을 본다.

@doc: knowledge/semantic/design/Deploy.md#16-docker-정리
"""

import io
import json
import subprocess
import sys
from collections.abc import Sequence
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from roboframework.services import cli
from roboframework.services.docker_cleanup import (
    LOG_ENV,
    PROJECT_LABEL,
    PROJECT_VALUE,
    SETTINGS_ENV,
    CleanupPaths,
    CleanupSettings,
    RunLock,
    CommandMissingError,
    CommandResult,
    run_cli,
)

KST = timezone(timedelta(hours=9))
NOW = datetime(2027, 1, 10, 4, 30, 2, tzinfo=KST)
ROOT = Path(__file__).resolve().parents[4]
OURS = {PROJECT_LABEL: PROJECT_VALUE}


def _image(image: str, *, tags: Sequence[str] = (), labels: dict | None = None, size: int = 100):
    return {"Id": image, "RepoTags": list(tags), "Size": size, "Config": {"Labels": labels}}


class FakeDocker:
    """docker와 systemctl을 흉내 낸다. 받은 명령을 모두 적는다.

    `images`는 이미지 ID에서 inspect 모양으로, `dangling_ours`는 docker의 필터가 내는 목록이다.
    필터가 틀린 경우도 보려고 목록과 실제 내용을 따로 둔다.

    @doc: knowledge/semantic/design/Deploy.md#161-지우는-것과-지우지-않는-것
    """

    def __init__(self) -> None:
        self.calls: list[list[str]] = []
        self.images: dict[str, dict] = {}
        self.dangling_ours: list[str] = []
        self.containers: dict[str, str] = {}
        self.missing: set[str] = set()
        self.fail: dict[str, CommandResult] = {}
        self.prune_output = "ID\tRECLAIMABLE\nabc\t1GB\nTotal:\t12.3GB\n"
        self.df = [
            {"Type": "Images", "Size": "40GB", "Reclaimable": "6GB"},
            {"Type": "Build Cache", "Size": "33GB", "Reclaimable": "20GB"},
        ]

    def __call__(self, args: Sequence[str]) -> CommandResult:
        args = list(args)
        self.calls.append(args)
        if args[0] in self.missing:
            raise CommandMissingError(f"{args[0]} not found")
        key = " ".join(args[:3])
        if key in self.fail:
            return self.fail[key]
        if args[0] == "systemctl":
            return CommandResult(0)
        verb = args[1:3]
        if verb == ["image", "ls"]:
            return CommandResult(0, "".join(f"{image}\n" for image in self.dangling_ours))
        if verb == ["container", "ls"]:
            return CommandResult(0, "".join(f"{c}\n" for c in self.containers))
        if verb == ["container", "inspect"]:
            return CommandResult(0, "".join(f"{self.containers[c]}\n" for c in args[5:]))
        if verb == ["image", "inspect"]:
            found = [self.images[i] for i in args[3:] if i in self.images]
            code = 0 if len(found) == len(args[3:]) else 1
            return CommandResult(code, json.dumps(found), "" if code == 0 else "No such image")
        if verb == ["image", "rm"]:
            self.images.pop(args[3], None)
            return CommandResult(0, f"Deleted: {args[3]}\n")
        if verb == ["builder", "prune"]:
            return CommandResult(0, self.prune_output)
        if verb == ["system", "df"]:
            return CommandResult(0, "".join(json.dumps(row) + "\n" for row in self.df))
        raise AssertionError(f"unexpected command {args}")

    def removed(self) -> list[str]:
        return [call[3] for call in self.calls if call[:3] == ["docker", "image", "rm"]]

    def pruned(self) -> list[list[str]]:
        return [call for call in self.calls if call[:3] == ["docker", "builder", "prune"]]

    def systemctl(self) -> list[list[str]]:
        return [call for call in self.calls if call[0] == "systemctl"]


@pytest.fixture
def env(tmp_path: Path) -> dict[str, str]:
    """임시 홈 폴더만 담은 환경 변수. 진짜 설정과 단위 폴더를 건드리지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#162-설정-파일
    """
    return {"HOME": str(tmp_path / "home")}


@pytest.fixture
def docker() -> FakeDocker:
    """빈 가짜 docker와 systemctl.

    @doc: knowledge/semantic/design/Deploy.md#161-지우는-것과-지우지-않는-것
    """
    return FakeDocker()


def _paths(env: dict[str, str]) -> CleanupPaths:
    return CleanupPaths.from_env(env)


def _settings(env: dict[str, str], **changes) -> None:
    data = CleanupSettings().to_mapping()
    cache = changes.pop("build_cache", None)
    data.update(changes)
    if cache is not None:
        data["build_cache"].update(cache)
    path = _paths(env).settings_file
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data))


def _cli(action: str, env, docker, **extra) -> tuple[int, dict]:
    out = io.StringIO()
    code = run_cli(
        action,
        as_json=True,
        environ=env,
        runner=docker,
        now=lambda: NOW,
        platform=extra.pop("platform", "linux"),
        python="/repo/.venv/bin/python",
        working_dir=Path("/repo"),
        out=out,
    )
    return code, json.loads(out.getvalue())


def _mixed(docker: FakeDocker) -> None:
    """지울 것 하나와 지우면 안 되는 이미지들."""
    docker.images = {
        "sha256:free": _image("sha256:free", labels=OURS, size=6_000),
        "sha256:used": _image("sha256:used", labels=OURS, size=7_000),
        "sha256:stopped": _image("sha256:stopped", labels=OURS),
        "sha256:named": _image("sha256:named", tags=["roboframework:gpu"], labels=OURS),
        "sha256:other": _image("sha256:other", labels={PROJECT_LABEL: "someone"}),
        "sha256:nolabel": _image("sha256:nolabel", labels=None),
    }
    # 필터가 틀려 이름 있는 이미지와 남의 이미지까지 내도 지우지 않아야 한다.
    docker.dangling_ours = list(docker.images)
    docker.containers = {"c-running": "sha256:used", "c-exited": "sha256:stopped"}


def test_run_removes_only_unused_unnamed_labelled_images(env, docker) -> None:
    """쓰는 이미지(도는 것과 멈춘 것), 이름 있는 이미지, 라벨 없는 이미지, 다른 라벨의 이미지는 필터가 내도 지우지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#161-지우는-것과-지우지-않는-것
    """
    _settings(env, enabled=True)
    _mixed(docker)
    code, record = _cli("run", env, docker)
    assert code == 0
    assert docker.removed() == ["sha256:free"]
    assert record["status"] == "done"
    assert record["images"] == [{"id": "sha256:free", "size": 6_000}]
    assert record["image_bytes"] == 6_000
    assert docker.pruned() == []  # 빌드 캐시는 따로 켜야 지운다
    lists = [call for call in docker.calls if call[:3] == ["docker", "image", "ls"]]
    assert "dangling=true" in lists[0] and f"label={PROJECT_LABEL}={PROJECT_VALUE}" in lists[0]
    assert all("--force" not in call for call in docker.calls if call[1:3] == ["image", "rm"])


def test_never_uses_prune_commands_that_reach_other_things(env, docker) -> None:
    """이미지·시스템 prune과 볼륨·네트워크 명령을 부르지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#161-지우는-것과-지우지-않는-것
    """
    _settings(env, enabled=True, build_cache={"enabled": True})
    _mixed(docker)
    _cli("run", env, docker)
    for call in docker.calls:
        assert call[1:3] not in (["image", "prune"], ["system", "prune"], ["volume", "rm"])
        assert call[1] not in ("volume", "network")


def test_disabled_run_does_not_call_docker_and_logs(env, docker) -> None:
    """꺼져 있으면 docker를 부르지 않고 disabled를 기록한다.

    @doc: knowledge/semantic/design/Deploy.md#164-정리한-기록
    """
    _mixed(docker)
    code, record = _cli("run", env, docker)
    assert code == 0
    assert docker.calls == []
    assert record["status"] == "disabled"
    lines = _paths(env).log_file.read_text().splitlines()
    assert json.loads(lines[-1])["status"] == "disabled"


def test_preview_removes_nothing(env, docker) -> None:
    """미리 보기는 지우지 않고 기록하지 않으며, 지울 것과 빌드 캐시 크기를 낸다.

    @doc: knowledge/semantic/design/Deploy.md#165-상태와-설정-json
    """
    _settings(env, enabled=True, build_cache={"enabled": True, "older_than_days": 7})
    _mixed(docker)
    code, body = _cli("preview", env, docker)
    assert code == 0
    assert docker.removed() == [] and docker.pruned() == []
    assert [image["id"] for image in body["images"]] == ["sha256:free"]
    assert body["image_bytes"] == 6_000
    assert body["skipped_in_use"] == 2
    assert body["build_cache"] == {
        "enabled": True,
        "older_than_days": 7,
        "total": "33GB",
        "reclaimable": "20GB",
    }
    assert not _paths(env).log_file.exists()


def test_build_cache_is_pruned_by_age_when_enabled(env, docker) -> None:
    """빌드 캐시는 켰을 때 날수×24시간 필터로만 지우고 Total 줄을 기록한다.

    @doc: knowledge/semantic/design/Deploy.md#161-지우는-것과-지우지-않는-것
    """
    _settings(env, enabled=True, build_cache={"enabled": True, "older_than_days": 14})
    code, record = _cli("run", env, docker)
    assert code == 0
    assert docker.pruned() == [["docker", "builder", "prune", "--force", "--filter", "until=336h"]]
    assert record["build_cache"] == {"enabled": True, "older_than_days": 14, "reclaimed": "12.3GB"}


def test_missing_docker_fails_without_removing(env, docker) -> None:
    """docker가 없으면 지우지 않고 failed와 종료 코드 1이다.

    @doc: knowledge/semantic/design/Deploy.md#164-정리한-기록
    """
    _settings(env, enabled=True, build_cache={"enabled": True})
    docker.missing.add("docker")
    code, record = _cli("run", env, docker)
    assert code == 1
    assert record["status"] == "failed"
    assert record["failures"][0]["what"] == "docker"
    assert "not found" in record["failures"][0]["detail"]
    assert json.loads(_paths(env).log_file.read_text())["status"] == "failed"

    code, body = _cli("preview", env, docker)
    assert code == 1 and "not found" in body["error"]


def test_container_listing_failure_removes_nothing(env, docker) -> None:
    """컨테이너 목록을 못 받으면 쓰는 이미지를 알 수 없으므로 아무것도 지우지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#161-지우는-것과-지우지-않는-것
    """
    _settings(env, enabled=True)
    _mixed(docker)
    docker.fail["docker container ls"] = CommandResult(1, "", "permission denied\n")
    code, record = _cli("run", env, docker)
    assert code == 1
    assert docker.removed() == []
    assert record["status"] == "failed"
    assert "permission denied" in record["failures"][0]["detail"]


def test_refused_removal_and_cache_failure_are_partial(env, docker) -> None:
    """지우기 거절과 빌드 캐시 실패는 partial로 기록하고 1이다.

    @doc: knowledge/semantic/design/Deploy.md#164-정리한-기록
    """
    _settings(env, enabled=True, build_cache={"enabled": True})
    _mixed(docker)
    docker.fail["docker image rm"] = CommandResult(1, "", "conflict: image is being used\n")
    docker.fail["docker builder prune"] = CommandResult(1, "", "buildkit down\n")
    code, record = _cli("run", env, docker)
    assert code == 1
    assert record["status"] == "partial"
    assert record["images"] == []
    assert record["failures"] == [
        {"what": "image sha256:free", "detail": "conflict: image is being used"},
        {"what": "build cache", "detail": "docker builder prune: buildkit down"},
    ]


def test_image_gone_between_list_and_inspect_is_skipped(env, docker) -> None:
    """목록과 다시 보기 사이에 사라진 이미지는 건너뛴다.

    @doc: knowledge/semantic/design/Deploy.md#161-지우는-것과-지우지-않는-것
    """
    _settings(env, enabled=True)
    docker.images = {"sha256:free": _image("sha256:free", labels=OURS)}
    docker.dangling_ours = ["sha256:gone", "sha256:free"]
    code, _ = _cli("run", env, docker)
    assert code == 0
    assert docker.removed() == ["sha256:free"]


def test_status_reports_settings_schedule_and_last(env, docker) -> None:
    """상태는 설정, 예약, 마지막 기록을 JSON으로 내고 docker를 부르지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#165-상태와-설정-json
    """
    code, body = _cli("status", env, docker)
    assert code == 0
    assert body["settings"] == CleanupSettings().to_mapping()
    assert body["settings"]["enabled"] is False
    assert body["schedule"] == {
        "kind": "systemd-user",
        "installed": False,
        "unit": "roboframework-docker-cleanup.timer",
    }
    assert body["last"] is None
    _cli("run", env, docker)
    _, body = _cli("status", env, docker)
    assert body["last"]["status"] == "disabled"
    assert docker.calls == []


@pytest.mark.parametrize(
    ("change", "word"),
    [
        ({"surprise": 1}, "surprise"),
        ({"enabled": "yes"}, "enabled"),
        ({"schedule": "hourly"}, "schedule"),
        ({"weekday": "sunday"}, "weekday"),
        ({"time": "25:00"}, "time"),
        ({"time": "０５:３０"}, "time"),
        ({"time": "05:3\u0660"}, "time"),
        ({"time": "\u00b25:30"}, "time"),
        ({"build_cache": {"older_than_days": 0}}, "older_than_days"),
        ({"build_cache": {"keep": 1}}, "build_cache.keep"),
    ],
)
def test_bad_settings_exit_2_without_touching_anything(env, docker, change, word) -> None:
    """틀린 설정은 키 이름을 담은 오류와 2이고 아무것도 부르지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#162-설정-파일
    """
    _settings(env, enabled=True)
    data = json.loads(_paths(env).settings_file.read_text())
    if "build_cache" in change:
        data["build_cache"].update(change["build_cache"])
    else:
        data.update(change)
    _paths(env).settings_file.write_text(json.dumps(data))
    for action in ("run", "enable", "apply", "status"):
        code, body = _cli(action, env, docker)
        assert code == 2
        assert word in body["error"]
    assert docker.calls == []


def test_settings_and_log_paths_follow_env(tmp_path: Path) -> None:
    """설정·기록·단위 자리는 XDG 폴더와 덮어쓰는 환경 변수를 따른다.

    @doc: knowledge/semantic/design/Deploy.md#162-설정-파일
    """
    env = {
        "HOME": str(tmp_path),
        "XDG_CONFIG_HOME": str(tmp_path / "cfg"),
        "XDG_STATE_HOME": str(tmp_path / "state"),
    }
    paths = CleanupPaths.from_env(env)
    assert paths.settings_file == tmp_path / "cfg/roboframework/docker-cleanup.json"
    assert paths.log_file == tmp_path / "state/roboframework/docker-cleanup.jsonl"
    assert paths.unit_dir == tmp_path / "cfg/systemd/user"
    env[SETTINGS_ENV] = str(tmp_path / "s.json")
    env[LOG_ENV] = str(tmp_path / "l.jsonl")
    paths = CleanupPaths.from_env(env)
    assert paths.settings_file == tmp_path / "s.json"
    assert paths.log_file == tmp_path / "l.jsonl"


def _other_units(env) -> dict[Path, str]:
    unit_dir = _paths(env).unit_dir
    unit_dir.mkdir(parents=True, exist_ok=True)
    others = {
        unit_dir / "backup.timer": "[Timer]\nOnCalendar=daily\n",
        unit_dir / "backup.service": "[Service]\nExecStart=/bin/true\n",
    }
    for path, text in others.items():
        path.write_text(text)
    return others


def test_enable_writes_only_its_units_and_turns_on(env, docker) -> None:
    """켜기는 이 도구의 단위 두 개만 쓰고 설정을 켜며 같은 폴더의 다른 단위는 그대로 둔다.

    @doc: knowledge/semantic/design/Deploy.md#163-예약-사용자-권한의-systemd-timer
    """
    others = _other_units(env)
    code, body = _cli("enable", env, docker)
    assert code == 0
    paths = _paths(env)
    assert body["settings"]["enabled"] is True and body["schedule"]["installed"] is True
    assert json.loads(paths.settings_file.read_text())["enabled"] is True
    assert paths.settings_file.stat().st_mode & 0o777 == 0o600
    timer = paths.timer_file.read_text()
    assert "OnCalendar=Sun *-*-* 04:30:00" in timer and "Persistent=true" in timer
    service = paths.service_file.read_text()
    assert "Type=oneshot" in service and "WorkingDirectory=/repo" in service
    assert '"/repo/.venv/bin/python" -m roboframework.services docker-cleanup run' in service
    assert f"{SETTINGS_ENV}={paths.settings_file}" in service
    assert docker.systemctl() == [
        ["systemctl", "--user", "daemon-reload"],
        ["systemctl", "--user", "enable", "--now", "roboframework-docker-cleanup.timer"],
    ]
    assert {path: path.read_text() for path in others} == others
    assert sorted(p.name for p in paths.unit_dir.iterdir()) == [
        "backup.service",
        "backup.timer",
        "roboframework-docker-cleanup.service",
        "roboframework-docker-cleanup.timer",
    ]
    assert not [call for call in docker.calls if call[0] == "docker"]


def test_disable_removes_only_its_units(env, docker) -> None:
    """끄기는 이 도구의 단위 두 개만 지우고 설정을 끈다.

    @doc: knowledge/semantic/design/Deploy.md#163-예약-사용자-권한의-systemd-timer
    """
    others = _other_units(env)
    _cli("enable", env, docker)
    docker.calls.clear()
    code, body = _cli("disable", env, docker)
    assert code == 0
    paths = _paths(env)
    assert body["settings"]["enabled"] is False and body["schedule"]["installed"] is False
    assert json.loads(paths.settings_file.read_text())["enabled"] is False
    assert not paths.timer_file.exists() and not paths.service_file.exists()
    assert {path: path.read_text() for path in others} == others
    assert docker.systemctl() == [
        ["systemctl", "--user", "disable", "--now", "roboframework-docker-cleanup.timer"],
        ["systemctl", "--user", "daemon-reload"],
    ]
    assert all(call[-1] == "daemon-reload" or "roboframework" in call[-1] for call in docker.calls)


def test_disable_without_units_calls_nothing(env, docker) -> None:
    """단위가 없으면 끄기가 systemctl을 부르지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#163-예약-사용자-권한의-systemd-timer
    """
    code, _ = _cli("disable", env, docker)
    assert code == 0
    assert docker.calls == []


def test_enable_failure_keeps_settings_off(env, docker) -> None:
    """systemctl이 없거나 실패하면 설정을 켜지 않고 1이다.

    @doc: knowledge/semantic/design/Deploy.md#163-예약-사용자-권한의-systemd-timer
    """
    docker.fail["systemctl --user enable"] = CommandResult(1, "", "Failed to connect to bus\n")
    code, body = _cli("enable", env, docker)
    assert code == 1 and "Failed to connect to bus" in body["error"]
    assert not _paths(env).settings_file.exists()

    docker.missing.add("systemctl")
    code, body = _cli("enable", env, docker)
    assert code == 1 and "not found" in body["error"]


def test_enable_on_mac_exits_1(env, docker) -> None:
    """Mac에서는 켜기가 1이고 아무것도 쓰지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#163-예약-사용자-권한의-systemd-timer
    """
    code, body = _cli("enable", env, docker, platform="darwin")
    assert code == 1 and "Linux" in body["error"]
    assert docker.calls == []
    assert not _paths(env).timer_file.exists()


def test_apply_follows_the_settings_file(env, docker) -> None:
    """맞추기는 설정 파일대로 예약을 걸거나 지운다.

    @doc: knowledge/semantic/design/Deploy.md#163-예약-사용자-권한의-systemd-timer
    """
    _settings(env, enabled=True, schedule="daily", time="03:15")
    code, body = _cli("apply", env, docker)
    assert code == 0 and body["schedule"]["installed"] is True
    timer = _paths(env).timer_file.read_text()
    assert "OnCalendar=*-*-* 03:15:00" in timer
    _settings(env, enabled=False)
    code, body = _cli("apply", env, docker)
    assert code == 0 and body["schedule"]["installed"] is False
    assert json.loads(_paths(env).settings_file.read_text())["enabled"] is False


def test_cli_dispatches_docker_cleanup(env, capsys) -> None:
    """명령줄의 docker-cleanup이 이 도구를 부른다.

    @doc: knowledge/semantic/design/Deploy.md#16-docker-정리
    """
    code = cli.main(["docker-cleanup", "status", "--json"], environ=env)
    assert code == 0
    body = json.loads(capsys.readouterr().out)
    assert body["settings"]["enabled"] is False
    code = cli.main(["docker-cleanup", "run"], environ=env)
    assert code == 0
    assert "꺼져 있어" in capsys.readouterr().out


def test_text_output_of_preview(env, docker) -> None:
    """미리 보기의 글 출력.

    @doc: knowledge/semantic/design/Deploy.md#165-상태와-설정-json
    """
    _mixed(docker)
    out = io.StringIO()
    code = run_cli("preview", as_json=False, environ=env, runner=docker, out=out)
    assert code == 0
    assert "지울 이미지: 1개, 6.0kB" in out.getvalue()
    assert "빌드 캐시: 꺼짐 (전체 33GB" in out.getvalue()


def test_dockerfile_labels_the_runtime_stage() -> None:
    """Dockerfile의 실행 단계에 프로젝트 라벨이 있다.

    @doc: knowledge/semantic/design/Deploy.md#161-지우는-것과-지우지-않는-것
    """
    text = (ROOT / "deploy" / "Dockerfile").read_text()
    runtime = text.split("AS runtime\n", 1)[1].split("\nFROM ", 1)[0]
    assert f'LABEL {PROJECT_LABEL}="{PROJECT_VALUE}"' in runtime


def test_disable_works_with_broken_settings(env, docker) -> None:
    """설정 파일이 깨져도 끄기는 이 도구의 단위를 지우고, 깨진 파일은 고쳐 쓰지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#163-예약-사용자-권한의-systemd-timer
    """
    others = _other_units(env)
    _cli("enable", env, docker)
    paths = _paths(env)
    paths.settings_file.write_text("{broken")
    docker.calls.clear()
    code, body = _cli("disable", env, docker)
    assert code == 0
    assert body["settings"] is None and "not JSON" in body["settings_error"]
    assert body["schedule"]["installed"] is False
    assert not paths.timer_file.exists() and not paths.service_file.exists()
    assert paths.settings_file.read_text() == "{broken"
    assert {path: path.read_text() for path in others} == others
    out = io.StringIO()
    paths.settings_file.write_text("{broken")
    assert run_cli("disable", as_json=False, environ=env, runner=docker, out=out) == 0
    assert "설정 파일이 틀려 고치지 않았다" in out.getvalue()


def test_unreadable_or_unwritable_settings_exit_2(env, docker, monkeypatch) -> None:
    """설정 파일을 읽거나 쓰지 못하면(OSError) 종료 코드 2다.

    @doc: knowledge/semantic/design/Deploy.md#162-설정-파일
    """
    paths = _paths(env)
    paths.settings_file.mkdir(parents=True)  # 파일 자리에 폴더가 있어 읽을 수 없다
    code, body = _cli("status", env, docker)
    assert code == 2 and "cannot read" in body["error"]
    paths.settings_file.rmdir()

    def refuse(*args, **kwargs):
        raise PermissionError("read-only folder")

    monkeypatch.setattr("roboframework.services.docker_cleanup.save_settings", refuse)
    code, body = _cli("enable", env, docker)
    assert code == 2 and "cannot write" in body["error"]
    assert not paths.timer_file.exists() and not paths.service_file.exists()


def test_preview_says_nothing_is_removed_while_off(env, docker) -> None:
    """꺼져 있으면 미리 보기가 run은 지우지 않는다고 밝힌다.

    @doc: knowledge/semantic/design/Deploy.md#165-상태와-설정-json
    """
    _mixed(docker)
    code, body = _cli("preview", env, docker)
    assert code == 0 and body["enabled"] is False
    out = io.StringIO()
    run_cli("preview", as_json=False, environ=env, runner=docker, out=out)
    assert out.getvalue().startswith("정리가 꺼져 있어 run은 아무것도 지우지 않는다")
    _settings(env, enabled=True)
    out = io.StringIO()
    run_cli("preview", as_json=False, environ=env, runner=docker, out=out)
    assert "꺼져 있어" not in out.getvalue()


def test_clock_takes_only_ascii_digits() -> None:
    """시각은 ASCII 숫자만 받는다. 전각, 아랍, 위 첨자 숫자는 OnCalendar에 적히지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#162-설정-파일
    """
    base = CleanupSettings().to_mapping()
    for bad in ("０５:３０", "05:3\u0660", "\u00b25:30", "05:30 ", "5:30"):
        with pytest.raises(ValueError, match="time"):
            CleanupSettings.from_mapping({**base, "time": bad})
    settings = CleanupSettings.from_mapping({**base, "time": "05:30"})
    assert settings.on_calendar() == "Sun *-*-* 05:30:00"


def _existing_schedule(env, docker) -> tuple[str, str]:
    _settings(env, enabled=True, schedule="daily", time="03:15")
    code, _ = _cli("enable", env, docker)
    assert code == 0
    paths = _paths(env)
    docker.calls.clear()
    return paths.service_file.read_text(), paths.timer_file.read_text()


@pytest.mark.parametrize("step", ["daemon-reload", "enable"])
def test_failed_enable_removes_the_units_it_wrote(env, docker, step) -> None:
    """예약이 없을 때 거는 도중 실패하면 이번에 쓴 두 파일을 치우고 다른 단위는 그대로 둔다.

    @doc: knowledge/semantic/design/Deploy.md#163-예약-사용자-권한의-systemd-timer
    """
    others = _other_units(env)
    docker.fail[f"systemctl --user {step}"] = CommandResult(1, "", "Failed to connect to bus\n")
    for action in ("enable", "apply"):
        if action == "apply":
            _settings(env, enabled=True)
        docker.calls.clear()
        code, body = _cli(action, env, docker)
        paths = _paths(env)
        assert code == 1 and "Failed to connect to bus" in body["error"]
        assert "rollback" not in body["error"]
        assert not paths.timer_file.exists() and not paths.service_file.exists()
        assert {path: path.read_text() for path in others} == others
        # 타이머 파일이 있었으니 켜짐 링크를 먼저 치우고, 지운 뒤 다시 읽힌다.
        assert ["systemctl", "--user", "disable", "--now", "roboframework-docker-cleanup.timer"] in (
            docker.systemctl()
        )
        assert docker.systemctl()[-1] == ["systemctl", "--user", "daemon-reload"]
    assert json.loads(_paths(env).settings_file.read_text())["enabled"] is True  # apply는 설정을 안 바꿈


def test_failed_unit_write_cleans_up_and_keeps_exit_2(env, docker, monkeypatch) -> None:
    """타이머 파일을 쓰지 못하면(OSError) 먼저 쓴 서비스 파일도 치우고 종료 코드는 그대로 2다.

    @doc: knowledge/semantic/design/Deploy.md#163-예약-사용자-권한의-systemd-timer
    """
    from roboframework.services import docker_cleanup

    real = docker_cleanup._write_private

    def refuse_timer(path, text):
        if path.name.endswith(".timer"):
            raise PermissionError("read-only")
        real(path, text)

    monkeypatch.setattr(docker_cleanup, "_write_private", refuse_timer)
    code, body = _cli("enable", env, docker)
    paths = _paths(env)
    assert code == 2
    assert not paths.service_file.exists() and not paths.timer_file.exists()
    assert not paths.settings_file.exists()


def test_failed_change_of_an_existing_schedule_restores_it(env, docker) -> None:
    """걸려 있던 예약을 바꾸다 실패하면 전의 두 파일로 되돌리고 켜짐은 건드리지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#163-예약-사용자-권한의-systemd-timer
    """
    service, timer = _existing_schedule(env, docker)
    _settings(env, enabled=True, schedule="weekly", weekday="mon", time="05:00")
    docker.fail["systemctl --user enable"] = CommandResult(1, "", "Unit file is masked\n")
    code, body = _cli("apply", env, docker)
    paths = _paths(env)
    assert code == 1 and "masked" in body["error"]
    assert paths.service_file.read_text() == service and paths.timer_file.read_text() == timer
    assert "OnCalendar=*-*-* 03:15:00" in paths.timer_file.read_text()
    assert ["systemctl", "--user", "disable", "--now", "roboframework-docker-cleanup.timer"] not in (
        docker.systemctl()
    )
    assert docker.systemctl()[-1] == ["systemctl", "--user", "daemon-reload"]
    _, status = _cli("status", env, docker)
    assert status["schedule"]["installed"] is True


def test_failed_settings_write_restores_the_previous_schedule(env, docker, monkeypatch) -> None:
    """켜진 채 다시 켜다 설정을 쓰지 못하면 전의 예약을 지우지 않고 되돌린다(2).

    @doc: knowledge/semantic/design/Deploy.md#163-예약-사용자-권한의-systemd-timer
    """
    service, timer = _existing_schedule(env, docker)
    settings_before = _paths(env).settings_file.read_text()

    def refuse(*args, **kwargs):
        raise PermissionError("read-only folder")

    monkeypatch.setattr("roboframework.services.docker_cleanup.save_settings", refuse)
    code, body = _cli("enable", env, docker)
    paths = _paths(env)
    assert code == 2 and "cannot write" in body["error"]
    assert paths.service_file.read_text() == service and paths.timer_file.read_text() == timer
    assert paths.settings_file.read_text() == settings_before


def test_failed_rollback_is_told(env, docker, monkeypatch) -> None:
    """되돌리기도 실패하면 오류 글에 rollback 까닭을 붙이고 종료 코드는 처음 실패의 것이다.

    @doc: knowledge/semantic/design/Deploy.md#163-예약-사용자-권한의-systemd-timer
    """
    _existing_schedule(env, docker)
    _settings(env, enabled=True, time="06:00")
    docker.fail["systemctl --user daemon-reload"] = CommandResult(1, "", "bus gone\n")
    code, body = _cli("apply", env, docker)
    assert code == 1
    assert body["error"].startswith("systemctl --user daemon-reload: bus gone; rollback:")


def test_overlapping_run_removes_nothing_and_is_logged(env, docker) -> None:
    """다른 run이 잠금을 쥐고 있으면 docker를 부르지 않고 까닭을 기록하고 1로 끝난다.

    @doc: knowledge/semantic/design/Deploy.md#164-정리한-기록
    """
    _settings(env, enabled=True)
    _mixed(docker)
    paths = _paths(env)
    other = RunLock(paths.lock_file)
    assert other.acquire()
    try:
        code, body = _cli("run", env, docker)
    finally:
        other.release()
    assert code == 1
    assert docker.calls == []
    assert body["status"] == "failed" and body["images"] == []
    assert body["failures"] == [
        {"what": "lock", "detail": "another docker-cleanup run is in progress"}
    ]
    assert set(body) == {"at", "status", "images", "image_bytes", "build_cache", "failures"}
    _, status = _cli("status", env, docker)
    assert status["last"] == body
    assert paths.lock_file.stat().st_mode & 0o777 == 0o600

    code, body = _cli("run", env, docker)  # 잠금이 풀리면 정리한다
    assert code == 0 and body["status"] == "done" and docker.removed()


def test_run_holds_the_lock_while_cleaning(env, docker) -> None:
    """정리하는 동안 잠금을 쥐고, 끝나면 푼다.

    @doc: knowledge/semantic/design/Deploy.md#164-정리한-기록
    """
    _settings(env, enabled=True)
    _mixed(docker)
    paths = _paths(env)
    seen: list[bool] = []
    inner = docker.__call__

    def runner(args):
        probe = RunLock(paths.lock_file)
        got = probe.acquire()
        probe.release()
        seen.append(got)
        return inner(args)

    out = io.StringIO()
    code = run_cli(
        "run", as_json=True, environ=env, runner=runner, now=lambda: NOW, platform="linux", out=out
    )
    assert code == 0 and seen and not any(seen)
    probe = RunLock(paths.lock_file)
    assert probe.acquire()
    probe.release()


def test_lock_of_a_killed_holder_does_not_block(env, docker, tmp_path) -> None:
    """잠금을 쥔 프로세스가 죽으면 다음 run이 막히지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#164-정리한-기록
    """
    _settings(env, enabled=True)
    _mixed(docker)
    lock_file = _paths(env).lock_file
    lock_file.parent.mkdir(parents=True, exist_ok=True)
    holder = subprocess.Popen(
        [
            sys.executable,
            "-I",
            "-c",
            "import fcntl, os, sys, time\n"
            "fd = os.open(sys.argv[1], os.O_RDWR | os.O_CREAT, 0o600)\n"
            "fcntl.flock(fd, fcntl.LOCK_EX)\n"
            "print('held', flush=True)\n"
            "time.sleep(60)\n",
            str(lock_file),
        ],
        stdout=subprocess.PIPE,
        text=True,
    )
    try:
        assert holder.stdout.readline().strip() == "held"
        code, body = _cli("run", env, docker)
        assert code == 1 and body["failures"][0]["what"] == "lock"
    finally:
        holder.kill()
        holder.wait(timeout=10)
        holder.stdout.close()
    code, body = _cli("run", env, docker)
    assert code == 0 and body["status"] == "done"
    assert lock_file.exists()


def test_unopenable_lock_file_cleans_nothing(env, docker) -> None:
    """잠금 파일을 열 수 없으면 정리하지 않고 1이다.

    @doc: knowledge/semantic/design/Deploy.md#164-정리한-기록
    """
    _settings(env, enabled=True)
    _mixed(docker)
    _paths(env).lock_file.mkdir(parents=True)  # 파일 자리에 폴더가 있다
    code, body = _cli("run", env, docker)
    assert code == 1 and "lock file" in body["error"]
    assert docker.calls == []


def test_non_utf8_units_are_restored_byte_for_byte(env, docker) -> None:
    """단위 파일이 UTF-8이 아니어도 enable과 apply가 JSON으로 답하고, 실패하면 바이트 그대로 되돌린다.

    @doc: knowledge/semantic/design/Deploy.md#163-예약-사용자-권한의-systemd-timer
    """
    _existing_schedule(env, docker)
    paths = _paths(env)
    service = b"[Service]\nDescription=\xff\xfe broken\n"
    timer = b"[Timer]\nOnCalendar=\xc3\x28\n"
    paths.service_file.write_bytes(service)
    paths.timer_file.write_bytes(timer)
    docker.fail["systemctl --user enable"] = CommandResult(1, "", "Unit file is masked\n")
    for action in ("apply", "enable"):
        code, body = _cli(action, env, docker)
        assert code == 1 and "masked" in body["error"]
        assert paths.service_file.read_bytes() == service
        assert paths.timer_file.read_bytes() == timer
    del docker.fail["systemctl --user enable"]
    code, body = _cli("apply", env, docker)
    assert code == 0 and body["schedule"]["installed"] is True
    assert "OnCalendar=*-*-* 03:15:00" in paths.timer_file.read_text()
