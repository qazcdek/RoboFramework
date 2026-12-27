"""쓰지 않는 Docker 이미지와 오래된 빌드 캐시를 정리하는 호스트 명령과 그 예약.

컨테이너 안에서 돌지 않는다. docker와 systemctl은 새 프로세스로 부르고, 테스트는 `runner`를
가짜로 넘긴다. 지우는 것은 이 프로젝트의 라벨이 있고 이름이 없고 어느 컨테이너도 쓰지 않는
이미지와, 따로 켰을 때의 오래된 빌드 캐시뿐이다.

@doc: knowledge/semantic/design/Deploy.md#16-docker-정리
"""

import fcntl
import json
import os
import subprocess
import sys
import tempfile
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, TextIO

PROJECT_LABEL = "org.roboframework.project"
PROJECT_VALUE = "roboframework"
SETTINGS_ENV = "ROBOFRAMEWORK_DOCKER_CLEANUP_SETTINGS"
LOG_ENV = "ROBOFRAMEWORK_DOCKER_CLEANUP_LOG"
UNIT_NAME = "roboframework-docker-cleanup"
TIMER_UNIT = f"{UNIT_NAME}.timer"
SERVICE_UNIT = f"{UNIT_NAME}.service"
WEEKDAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
SCHEDULES = ("daily", "weekly")
COMMAND_TIMEOUT_SECONDS = 1800.0

EXIT_OK = 0
EXIT_FAILED = 1
EXIT_BAD_SETTINGS = 2

LOCK_BUSY_DETAIL = "another docker-cleanup run is in progress"
OFF_PREVIEW_LINE = "정리가 꺼져 있어 run은 아무것도 지우지 않는다(아래는 켰을 때 지울 것)."
ACTIONS = ("preview", "run", "status", "enable", "disable", "apply")


@dataclass(frozen=True)
class CommandResult:
    """새 프로세스 하나의 결과.

    @doc: knowledge/semantic/design/Deploy.md#16-docker-정리
    """

    returncode: int
    stdout: str = ""
    stderr: str = ""


class CommandMissingError(RuntimeError):
    """docker나 systemctl을 찾을 수 없다.

    @doc: knowledge/semantic/design/Deploy.md#16-docker-정리
    """


class CleanupError(RuntimeError):
    """docker나 systemctl을 부를 수 없거나 실패했다(종료 코드 1).

    @doc: knowledge/semantic/design/Deploy.md#16-docker-정리
    """


Runner = Callable[[Sequence[str]], CommandResult]


def run_command(args: Sequence[str]) -> CommandResult:
    """명령을 셸 없이 돌려 결과를 돌려준다. 실행 파일이 없으면 `CommandMissingError`.

    @doc: knowledge/semantic/design/Deploy.md#16-docker-정리
    """
    try:
        done = subprocess.run(  # 인자 목록으로 부르고 셸을 쓰지 않는다
            list(args),
            capture_output=True,
            text=True,
            check=False,
            timeout=COMMAND_TIMEOUT_SECONDS,
        )
    except FileNotFoundError as error:
        raise CommandMissingError(f"{args[0]} not found") from error
    except subprocess.TimeoutExpired as error:
        return CommandResult(124, "", f"{args[0]} timed out: {error}")
    return CommandResult(done.returncode, done.stdout, done.stderr)


@dataclass(frozen=True)
class CleanupSettings:
    """설정 파일의 내용. 기본은 꺼져 있다.

    @doc: knowledge/semantic/design/Deploy.md#162-설정-파일
    """

    enabled: bool = False
    schedule: str = "weekly"
    weekday: str = "sun"
    time: str = "04:30"
    build_cache_enabled: bool = False
    build_cache_older_than_days: int = 14

    @classmethod
    def from_mapping(cls, data: object) -> "CleanupSettings":
        """JSON 객체를 읽는다. 모르는 키나 틀린 값은 `ValueError`."""
        if not isinstance(data, dict):
            raise _invalid("settings must be a JSON object")
        known = {"enabled", "schedule", "weekday", "time", "build_cache"}
        unknown = sorted(set(data) - known)
        if unknown:
            raise ValueError(f"unknown settings key: {', '.join(unknown)}")
        default = cls()
        enabled = _boolean(data.get("enabled", default.enabled), "enabled")
        schedule = data.get("schedule", default.schedule)
        if schedule not in SCHEDULES:
            raise ValueError(f"schedule must be one of {', '.join(SCHEDULES)}")
        weekday = data.get("weekday", default.weekday)
        if weekday not in WEEKDAYS:
            raise ValueError(f"weekday must be one of {', '.join(WEEKDAYS)}")
        time = data.get("time", default.time)
        if not isinstance(time, str) or not _is_clock(time):
            raise ValueError("time must be HH:MM")
        cache = data.get("build_cache", {})
        if not isinstance(cache, dict):
            raise _invalid("build_cache must be a JSON object")
        unknown = sorted(set(cache) - {"enabled", "older_than_days"})
        if unknown:
            raise ValueError(f"unknown settings key: build_cache.{', build_cache.'.join(unknown)}")
        cache_enabled = _boolean(
            cache.get("enabled", default.build_cache_enabled), "build_cache.enabled"
        )
        days = cache.get("older_than_days", default.build_cache_older_than_days)
        if isinstance(days, bool) or not isinstance(days, int) or days < 1:
            raise ValueError("build_cache.older_than_days must be an integer of 1 or more")
        return cls(enabled, schedule, weekday, time, cache_enabled, days)

    def to_mapping(self) -> dict[str, Any]:
        """설정 파일과 상태 JSON의 모양."""
        return {
            "enabled": self.enabled,
            "schedule": self.schedule,
            "weekday": self.weekday,
            "time": self.time,
            "build_cache": {
                "enabled": self.build_cache_enabled,
                "older_than_days": self.build_cache_older_than_days,
            },
        }

    def on_calendar(self) -> str:
        """systemd 타이머의 `OnCalendar` 값."""
        clock = f"*-*-* {self.time}:00"
        if self.schedule == "daily":
            return clock
        return f"{self.weekday.capitalize()} {clock}"


def _boolean(value: object, key: str) -> bool:
    if not isinstance(value, bool):
        raise _invalid(f"{key} must be true or false")
    return value


def _invalid(message: str) -> ValueError:
    # 설정 파일의 틀린 값은 모두 ValueError(종료 코드 2)로 다룬다.
    return ValueError(message)


def _is_clock(text: str) -> bool:
    # systemd의 OnCalendar는 ASCII 숫자만 읽는다. `isdigit`은 전각(０)이나 아랍(٠) 숫자도 받으므로 직접 본다.
    parts = text.split(":")
    if len(parts) != 2 or not all(len(part) == 2 and all(c in "0123456789" for c in part) for part in parts):
        return False
    return int(parts[0]) < 24 and int(parts[1]) < 60


@dataclass(frozen=True)
class CleanupPaths:
    """설정 파일, 기록 파일, systemd 사용자 단위 폴더.

    @doc: knowledge/semantic/design/Deploy.md#162-설정-파일
    """

    settings_file: Path
    log_file: Path
    unit_dir: Path

    @classmethod
    def from_env(cls, environ: Mapping[str, str]) -> "CleanupPaths":
        """XDG 폴더와 덮어쓰는 환경 변수로 자리를 정한다."""
        home = Path(environ.get("HOME") or Path.home())
        config = Path(environ.get("XDG_CONFIG_HOME") or home / ".config")
        state = Path(environ.get("XDG_STATE_HOME") or home / ".local" / "state")
        settings = environ.get(SETTINGS_ENV) or str(config / "roboframework" / "docker-cleanup.json")
        log = environ.get(LOG_ENV) or str(state / "roboframework" / "docker-cleanup.jsonl")
        return cls(Path(settings), Path(log), config / "systemd" / "user")

    @property
    def service_file(self) -> Path:
        return self.unit_dir / SERVICE_UNIT

    @property
    def timer_file(self) -> Path:
        return self.unit_dir / TIMER_UNIT

    @property
    def lock_file(self) -> Path:
        """`run`끼리 겹치지 않게 거는 잠금 파일. 기록 파일 옆에 둔다."""
        return self.log_file.with_name(self.log_file.name + ".lock")


def load_settings(paths: CleanupPaths) -> CleanupSettings:
    """설정 파일을 읽는다. 없으면 기본값, 읽을 수 없거나 깨졌으면 `ValueError`.

    @doc: knowledge/semantic/design/Deploy.md#162-설정-파일
    """
    try:
        text = paths.settings_file.read_text(encoding="utf-8")
    except FileNotFoundError:
        return CleanupSettings()
    except (OSError, UnicodeDecodeError) as error:
        raise ValueError(f"cannot read the settings file: {error}") from error
    try:
        data = json.loads(text)
    except json.JSONDecodeError as error:
        raise ValueError(f"settings file is not JSON: {error}") from error
    return CleanupSettings.from_mapping(data)


def save_settings(paths: CleanupPaths, settings: CleanupSettings) -> None:
    """설정 파일을 임시 파일에 써서 바꾼다(주인만 읽고 씀).

    @doc: knowledge/semantic/design/Deploy.md#162-설정-파일
    """
    _write_private(paths.settings_file, json.dumps(settings.to_mapping(), indent=2) + "\n")


def _write_private(path: Path, text: str | bytes) -> None:
    data = text.encode("utf-8") if isinstance(text, str) else text
    path.parent.mkdir(parents=True, exist_ok=True)
    handle, name = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    try:
        with os.fdopen(handle, "wb") as file:
            file.write(data)
            file.flush()
            os.fsync(file.fileno())
        os.chmod(name, 0o600)
        os.replace(name, path)
    except BaseException:
        Path(name).unlink(missing_ok=True)
        raise


@dataclass(frozen=True)
class ImageEntry:
    """지울 이미지 하나.

    @doc: knowledge/semantic/design/Deploy.md#161-지우는-것과-지우지-않는-것
    """

    id: str
    size: int

    def to_mapping(self) -> dict[str, Any]:
        return {"id": self.id, "size": self.size}


@dataclass(frozen=True)
class CleanupPlan:
    """지울 이미지와 쓰는 중이라 뺀 수.

    @doc: knowledge/semantic/design/Deploy.md#161-지우는-것과-지우지-않는-것
    """

    images: tuple[ImageEntry, ...]
    skipped_in_use: int

    @property
    def image_bytes(self) -> int:
        return sum(image.size for image in self.images)


def plan_cleanup(runner: Runner) -> CleanupPlan:
    """지울 이미지를 고른다. docker가 없거나 목록을 못 받으면 `CleanupError`.

    @doc: knowledge/semantic/design/Deploy.md#161-지우는-것과-지우지-않는-것
    """
    listed = _docker(
        runner,
        "image",
        "ls",
        "--all",
        "--no-trunc",
        "--quiet",
        "--filter",
        "dangling=true",
        "--filter",
        f"label={PROJECT_LABEL}={PROJECT_VALUE}",
    )
    candidates = _unique_lines(listed)
    if not candidates:
        return CleanupPlan((), 0)
    in_use = _images_in_use(runner)
    free = [image for image in candidates if image not in in_use]
    skipped = len(candidates) - len(free)
    if not free:
        return CleanupPlan((), skipped)
    return CleanupPlan(tuple(_verified(runner, free)), skipped)


def _images_in_use(runner: Runner) -> set[str]:
    containers = _unique_lines(_docker(runner, "container", "ls", "--all", "--quiet", "--no-trunc"))
    if not containers:
        return set()
    used = _docker(runner, "container", "inspect", "--format", "{{.Image}}", *containers)
    return set(_unique_lines(used))


def _verified(runner: Runner, images: list[str]) -> list[ImageEntry]:
    # 필터가 틀려도 지우지 않도록 이름이 없고 라벨이 맞는지 하나씩 다시 본다.
    # 그 사이에 사라진 이미지가 있으면 docker가 1로 끝나도 찾은 것은 출력하므로 출력을 읽는다.
    result = _call(runner, ["docker", "image", "inspect", *images])
    try:
        details = json.loads(result.stdout or "[]")
    except json.JSONDecodeError as error:
        raise CleanupError(f"docker image inspect: {_last_line(result.stderr)}") from error
    if not isinstance(details, list):
        raise CleanupError("docker image inspect gave no list")
    wanted = set(images)
    entries: list[ImageEntry] = []
    for detail in details:
        if not isinstance(detail, dict):
            continue
        image = detail.get("Id")
        labels = (detail.get("Config") or {}).get("Labels") or {}
        if image not in wanted or detail.get("RepoTags"):
            continue
        if labels.get(PROJECT_LABEL) != PROJECT_VALUE:
            continue
        size = detail.get("Size")
        entries.append(ImageEntry(image, size if isinstance(size, int) else 0))
    order = {image: index for index, image in enumerate(images)}
    return sorted(entries, key=lambda entry: order[entry.id])


def build_cache_usage(runner: Runner) -> tuple[str | None, str | None]:
    """빌드 캐시의 전체 크기와 되찾을 수 있는 크기(`docker system df`의 글 그대로).

    @doc: knowledge/semantic/design/Deploy.md#161-지우는-것과-지우지-않는-것
    """
    output = _docker(runner, "system", "df", "--format", "{{json .}}")
    for line in output.splitlines():
        try:
            row = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(row, dict) and row.get("Type") == "Build Cache":
            return row.get("Size"), row.get("Reclaimable")
    return None, None


@dataclass
class CleanupRecord:
    """`run` 한 번의 기록 한 줄.

    @doc: knowledge/semantic/design/Deploy.md#164-정리한-기록
    """

    at: str
    status: str
    settings: CleanupSettings
    images: list[ImageEntry] = field(default_factory=list)
    reclaimed: str | None = None
    failures: list[dict[str, str]] = field(default_factory=list)

    def to_mapping(self) -> dict[str, Any]:
        return {
            "at": self.at,
            "status": self.status,
            "images": [image.to_mapping() for image in self.images],
            "image_bytes": sum(image.size for image in self.images),
            "build_cache": {
                "enabled": self.settings.build_cache_enabled,
                "older_than_days": self.settings.build_cache_older_than_days,
                "reclaimed": self.reclaimed,
            },
            "failures": self.failures,
        }


class CleanupLog:
    """기록 파일(JSON 줄). 덧붙이기만 한다.

    @doc: knowledge/semantic/design/Deploy.md#164-정리한-기록
    """

    def __init__(self, path: Path) -> None:
        self.path = path

    def append(self, record: Mapping[str, Any]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        line = json.dumps(record, ensure_ascii=False) + "\n"
        handle = os.open(self.path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        with os.fdopen(handle, "a", encoding="utf-8") as file:
            file.write(line)
            file.flush()
            os.fsync(file.fileno())

    def last(self) -> dict[str, Any] | None:
        try:
            lines = self.path.read_text(encoding="utf-8").splitlines()
        except FileNotFoundError:
            return None
        for line in reversed(lines):
            try:
                row = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(row, dict):
                return row
        return None


class RunLock:
    """`run` 하나만 돌게 하는 잠금(`flock`, 기다리지 않음). 쥔 프로세스가 죽으면 커널이 푼다.

    @doc: knowledge/semantic/design/Deploy.md#164-정리한-기록
    """

    def __init__(self, path: Path) -> None:
        self.path = path
        self._handle: int | None = None

    def acquire(self) -> bool:
        """잠금을 쥐면 `True`, 다른 프로세스가 쥐고 있으면 `False`. 열 수 없으면 `OSError`."""
        self.path.parent.mkdir(parents=True, exist_ok=True)
        handle = os.open(self.path, os.O_RDWR | os.O_CREAT, 0o600)
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            os.close(handle)
            return False
        except BaseException:
            os.close(handle)
            raise
        self._handle = handle
        return True

    def release(self) -> None:
        if self._handle is not None:
            os.close(self._handle)  # 닫으면 잠금이 풀린다. 파일은 지우지 않는다.
            self._handle = None


def busy_record(settings: CleanupSettings, log: CleanupLog, *, now: datetime) -> CleanupRecord:
    """다른 `run`이 잠금을 쥐고 있어 하지 않은 것을 기록 한 줄로 남긴다. docker는 부르지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#164-정리한-기록
    """
    at = now.isoformat(timespec="seconds")
    record = CleanupRecord(at, "failed", settings, failures=[_failure("lock", LOCK_BUSY_DETAIL)])
    log.append(record.to_mapping())
    return record


def run_cleanup(
    settings: CleanupSettings, runner: Runner, log: CleanupLog, *, now: datetime
) -> CleanupRecord:
    """설정대로 정리하고 기록 한 줄을 덧붙인다. 꺼져 있으면 docker를 부르지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#164-정리한-기록
    """
    at = now.isoformat(timespec="seconds")
    if not settings.enabled:
        record = CleanupRecord(at, "disabled", settings)
        log.append(record.to_mapping())
        return record
    try:
        plan = plan_cleanup(runner)
    except CleanupError as error:
        record = CleanupRecord(at, "failed", settings, failures=[_failure("docker", str(error))])
        log.append(record.to_mapping())
        return record
    record = CleanupRecord(at, "done", settings)
    for image in plan.images:
        try:
            result = _call(runner, ["docker", "image", "rm", image.id])
        except CleanupError as error:
            record.failures.append(_failure(f"image {image.id}", str(error)))
            continue
        if result.returncode == 0:
            record.images.append(image)
        else:
            record.failures.append(_failure(f"image {image.id}", _last_line(result.stderr)))
    if settings.build_cache_enabled:
        hours = settings.build_cache_older_than_days * 24
        try:
            output = _docker(runner, "builder", "prune", "--force", "--filter", f"until={hours}h")
            record.reclaimed = _total(output)
        except CleanupError as error:
            record.failures.append(_failure("build cache", str(error)))
    if record.failures:
        record.status = "partial"
    log.append(record.to_mapping())
    return record


def _total(output: str) -> str | None:
    for line in reversed(output.splitlines()):
        if line.strip().startswith("Total:"):
            return line.split(":", 1)[1].strip()
    return None


@dataclass(frozen=True)
class ScheduleFiles:
    """systemd 사용자 단위 두 파일의 내용.

    @doc: knowledge/semantic/design/Deploy.md#163-예약-사용자-권한의-systemd-timer
    """

    service: str
    timer: str

    @classmethod
    def build(
        cls, settings: CleanupSettings, paths: CleanupPaths, *, python: str, working_dir: Path
    ) -> "ScheduleFiles":
        service = "\n".join(
            [
                "[Unit]",
                "Description=RoboFramework Docker cleanup",
                "",
                "[Service]",
                "Type=oneshot",
                f"WorkingDirectory={working_dir}",
                f'Environment="{SETTINGS_ENV}={paths.settings_file}"',
                f'Environment="{LOG_ENV}={paths.log_file}"',
                f'ExecStart="{python}" -m roboframework.services docker-cleanup run',
                "",
            ]
        )
        timer = "\n".join(
            [
                "[Unit]",
                "Description=RoboFramework Docker cleanup schedule",
                "",
                "[Timer]",
                f"OnCalendar={settings.on_calendar()}",
                "Persistent=true",
                "",
                "[Install]",
                "WantedBy=timers.target",
                "",
            ]
        )
        return cls(service, timer)


@dataclass(frozen=True)
class UnitFiles:
    """예약을 바꾸기 전 두 단위 파일의 바이트(없으면 `None`). 실패했을 때 되돌리는 데 쓴다.

    UTF-8이 아닌 파일도 그대로 되돌리도록 글로 풀지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#163-예약-사용자-권한의-systemd-timer
    """

    service: bytes | None
    timer: bytes | None

    @property
    def empty(self) -> bool:
        return self.service is None and self.timer is None


@dataclass
class Scheduler:
    """이 도구의 단위 두 개만 만들고 지운다. 그 폴더의 다른 파일은 건드리지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#163-예약-사용자-권한의-systemd-timer
    """

    paths: CleanupPaths
    runner: Runner
    platform: str = sys.platform

    def installed(self) -> bool:
        return self.paths.service_file.exists() and self.paths.timer_file.exists()

    def current(self) -> UnitFiles:
        """지금 두 단위 파일의 내용. 읽을 수 없으면 `OSError`."""
        return UnitFiles(_read_or_none(self.paths.service_file), _read_or_none(self.paths.timer_file))

    def install(self, files: ScheduleFiles) -> UnitFiles:
        """두 파일을 쓰고 타이머를 켠다. 실패하면 전으로 되돌리고 같은 종류의 오류를 낸다.

        돌려주는 것은 바꾸기 전의 내용이다(뒤에 설정을 쓰지 못하면 `restore`에 넘긴다).
        """
        if not self.platform.startswith("linux"):
            raise CleanupError("systemd user timers need Linux; run the cleanup by hand")
        before = self.current()
        try:
            self.paths.unit_dir.mkdir(parents=True, exist_ok=True)
            _write_private(self.paths.service_file, files.service)
            _write_private(self.paths.timer_file, files.timer)
            self._systemctl("daemon-reload")
            self._systemctl("enable", "--now", TIMER_UNIT)
        except (CleanupError, OSError) as error:
            problems = self.restore(before)
            if problems:
                raise _with_rollback(error, problems) from error
            raise
        return before

    def restore(self, before: UnitFiles) -> list[str]:
        """두 단위 파일을 `before`로 돌린다. 되돌리지 못한 까닭의 목록을 돌려준다(비면 됨).

        @doc: knowledge/semantic/design/Deploy.md#163-예약-사용자-권한의-systemd-timer
        """
        problems: list[str] = []
        if before.empty:
            if self.paths.timer_file.exists():
                try:
                    self._systemctl("disable", "--now", TIMER_UNIT)
                except CleanupError:
                    pass  # 켜짐 링크가 없거나 systemd가 없어도 파일은 지운다.
            for path in (self.paths.timer_file, self.paths.service_file):
                try:
                    path.unlink(missing_ok=True)
                except OSError as error:
                    problems.append(f"cannot remove {path.name}: {error}")
            try:
                self._systemctl("daemon-reload")
            except CleanupError:
                pass
            return problems
        pairs = ((self.paths.service_file, before.service), (self.paths.timer_file, before.timer))
        for path, text in pairs:
            try:
                if text is None:
                    path.unlink(missing_ok=True)
                else:
                    _write_private(path, text)
            except OSError as error:
                problems.append(f"cannot restore {path.name}: {error}")
        try:
            self._systemctl("daemon-reload")
        except CleanupError as error:
            problems.append(str(error))
        return problems

    def remove(self) -> None:
        had_files = self.paths.timer_file.exists() or self.paths.service_file.exists()
        if not had_files:
            return
        if self.paths.timer_file.exists():
            try:
                self._systemctl("disable", "--now", TIMER_UNIT)
            except CleanupError:
                pass  # 이미 꺼졌거나 systemd가 없어도 파일은 지운다.
        self.paths.timer_file.unlink(missing_ok=True)
        self.paths.service_file.unlink(missing_ok=True)
        try:
            self._systemctl("daemon-reload")
        except CleanupError:
            pass

    def _systemctl(self, *args: str) -> None:
        result = _call(self.runner, ["systemctl", "--user", *args])
        if result.returncode != 0:
            raise CleanupError(f"systemctl --user {' '.join(args)}: {_last_line(result.stderr)}")


def _read_or_none(path: Path) -> bytes | None:
    try:
        return path.read_bytes()
    except FileNotFoundError:
        return None


def _with_rollback(error: Exception, problems: list[str]) -> Exception:
    message = f"{error}; rollback: {'; '.join(problems)}"
    return CleanupError(message) if isinstance(error, CleanupError) else OSError(message)


def _docker(runner: Runner, *args: str) -> str:
    result = _call(runner, ["docker", *args])
    if result.returncode != 0:
        raise CleanupError(f"docker {' '.join(args[:2])}: {_last_line(result.stderr)}")
    return result.stdout


def _call(runner: Runner, args: list[str]) -> CommandResult:
    try:
        return runner(args)
    except CommandMissingError as error:
        raise CleanupError(str(error)) from error
    except OSError as error:
        raise CleanupError(f"{args[0]}: {error}") from error


def _unique_lines(text: str) -> list[str]:
    seen: dict[str, None] = {}
    for line in text.splitlines():
        line = line.strip()
        if line:
            seen.setdefault(line, None)
    return list(seen)


def _last_line(text: str) -> str:
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    return lines[-1] if lines else "no message"


def _failure(what: str, detail: str) -> dict[str, str]:
    return {"what": what, "detail": detail}


def human_size(size: int) -> str:
    """사람이 읽는 크기(1000 단위, docker와 같은 표기).

    @doc: knowledge/semantic/design/Deploy.md#16-docker-정리
    """
    value = float(size)
    for unit in ("B", "kB", "MB", "GB"):
        if value < 1000:
            return f"{value:.1f}{unit}" if unit != "B" else f"{int(value)}B"
        value /= 1000
    return f"{value:.1f}TB"


def run_cli(
    action: str,
    *,
    as_json: bool,
    environ: Mapping[str, str],
    runner: Runner = run_command,
    now: Callable[[], datetime] | None = None,
    platform: str = sys.platform,
    python: str = sys.executable,
    working_dir: Path | None = None,
    out: TextIO | None = None,
) -> int:
    """`docker-cleanup <action>`을 돌려 종료 코드를 돌려준다.

    @doc: knowledge/semantic/design/Deploy.md#16-docker-정리
    """
    stream = sys.stdout if out is None else out
    paths = CleanupPaths.from_env(environ)
    scheduler = Scheduler(paths, runner, platform)
    try:
        settings = load_settings(paths)
    except ValueError as error:
        if action == "disable":
            # 깨진 설정 파일은 고쳐 쓰지 않고 예약만 지운다. 설정이 깨져 있으면 run도 정리하지 않는다.
            return _disable_with_bad_settings(stream, as_json, paths, scheduler, str(error))
        return _emit(stream, as_json, {"error": f"bad settings: {error}"}, EXIT_BAD_SETTINGS)
    clock = now or (lambda: datetime.now().astimezone())
    if action == "status":
        return _emit(stream, as_json, _status(settings, paths, scheduler), EXIT_OK)
    if action == "preview":
        return _preview(stream, as_json, settings, runner)
    if action == "run":
        return _run(stream, as_json, settings, paths, runner, clock)
    # 따로 둔 엔진의 파이썬이면 업데이트 뒤에도 맞는 자리를 적는다(19.3).
    from roboframework.services.engine_service import steady_python

    files = ScheduleFiles.build(
        settings, paths, python=steady_python(python), working_dir=working_dir or Path.cwd()
    )
    try:
        if action == "enable":
            before = scheduler.install(files)
            settings = _with_enabled(settings, True)
            try:
                save_settings(paths, settings)
            except OSError as error:
                # 설정을 켜지 못했으면 예약도 걸기 전으로 돌린다.
                problems = scheduler.restore(before)
                if problems:
                    raise _with_rollback(error, problems) from error
                raise
        elif action == "disable":
            settings = _with_enabled(settings, False)
            save_settings(paths, settings)
            scheduler.remove()
        elif action == "apply":
            if settings.enabled:
                scheduler.install(files)
            else:
                scheduler.remove()
        else:
            raise ValueError(f"unknown action {action}")
    except CleanupError as error:
        return _emit(stream, as_json, {"error": str(error)}, EXIT_FAILED)
    except OSError as error:
        message = f"cannot write the settings file: {error}"
        return _emit(stream, as_json, {"error": message}, EXIT_BAD_SETTINGS)
    return _emit(stream, as_json, _status(settings, paths, scheduler), EXIT_OK)


def _run(
    stream: TextIO,
    as_json: bool,
    settings: CleanupSettings,
    paths: CleanupPaths,
    runner: Runner,
    clock: Callable[[], datetime],
) -> int:
    log = CleanupLog(paths.log_file)
    lock = RunLock(paths.lock_file)
    try:
        held = lock.acquire()
    except OSError as error:
        return _emit(stream, as_json, {"error": f"cannot open the lock file: {error}"}, EXIT_FAILED)
    if not held:
        record = busy_record(settings, log, now=clock())
        return _emit(stream, as_json, record.to_mapping(), EXIT_FAILED)
    try:
        record = run_cleanup(settings, runner, log, now=clock())
    finally:
        lock.release()
    code = EXIT_OK if record.status in ("done", "disabled") else EXIT_FAILED
    return _emit(stream, as_json, record.to_mapping(), code)


def _disable_with_bad_settings(
    stream: TextIO, as_json: bool, paths: CleanupPaths, scheduler: Scheduler, problem: str
) -> int:
    try:
        scheduler.remove()
    except OSError as error:
        return _emit(stream, as_json, {"error": f"cannot remove the units: {error}"}, EXIT_FAILED)
    body = _status(None, paths, scheduler)
    body["settings_error"] = problem
    return _emit(stream, as_json, body, EXIT_OK)


def _with_enabled(settings: CleanupSettings, enabled: bool) -> CleanupSettings:
    mapping = settings.to_mapping()
    mapping["enabled"] = enabled
    return CleanupSettings.from_mapping(mapping)


def _status(
    settings: CleanupSettings | None, paths: CleanupPaths, scheduler: Scheduler
) -> dict[str, Any]:
    return {
        "settings": None if settings is None else settings.to_mapping(),
        "schedule": {"kind": "systemd-user", "installed": scheduler.installed(), "unit": TIMER_UNIT},
        "last": CleanupLog(paths.log_file).last(),
        "settings_file": str(paths.settings_file),
        "log_file": str(paths.log_file),
    }


def _preview(stream: TextIO, as_json: bool, settings: CleanupSettings, runner: Runner) -> int:
    try:
        plan = plan_cleanup(runner)
        total, reclaimable = build_cache_usage(runner)
    except CleanupError as error:
        return _emit(stream, as_json, {"error": str(error)}, EXIT_FAILED)
    body = {
        "enabled": settings.enabled,
        "images": [image.to_mapping() for image in plan.images],
        "image_bytes": plan.image_bytes,
        "skipped_in_use": plan.skipped_in_use,
        "build_cache": {
            "enabled": settings.build_cache_enabled,
            "older_than_days": settings.build_cache_older_than_days,
            "total": total,
            "reclaimable": reclaimable,
        },
    }
    return _emit(stream, as_json, body, EXIT_OK)


def _emit(stream: TextIO, as_json: bool, body: Mapping[str, Any], code: int) -> int:
    if as_json:
        stream.write(json.dumps(body, ensure_ascii=False) + "\n")
    else:
        stream.write(_text(body) + "\n")
    return code


def _text(body: Mapping[str, Any]) -> str:
    if "error" in body:
        return f"오류: {body['error']}"
    if "schedule" in body and body["settings"] is None:
        installed = "걸림" if body["schedule"]["installed"] else "없음"
        return (
            f"설정 파일이 틀려 고치지 않았다: {body.get('settings_error')}\n"
            f"예약: {installed} ({body['schedule']['unit']})"
        )
    if "schedule" in body:
        settings = body["settings"]
        cache = settings["build_cache"]
        when = settings["time"] if settings["schedule"] == "daily" else (
            f"{settings['weekday']} {settings['time']}"
        )
        lines = [
            f"정리: {'켜짐' if settings['enabled'] else '꺼짐'}, {settings['schedule']} {when}",
            f"빌드 캐시: {'켜짐' if cache['enabled'] else '꺼짐'}, {cache['older_than_days']}일보다 오래된 것",
            f"예약: {'걸림' if body['schedule']['installed'] else '없음'} ({body['schedule']['unit']})",
            f"설정 파일: {body['settings_file']}",
            f"기록 파일: {body['log_file']}",
        ]
        last = body.get("last")
        if last:
            lines.append(f"마지막 정리: {last.get('at')} {last.get('status')}")
        return "\n".join(lines)
    if "status" in body:
        if body["status"] == "disabled":
            return "꺼져 있어 정리하지 않았다."
        lines = [
            (
                f"정리 {body['status']}: 이미지 {len(body['images'])}개, "
                f"{human_size(body['image_bytes'])}"
            )
        ]
        if body["build_cache"]["enabled"]:
            lines.append(f"빌드 캐시: {body['build_cache']['reclaimed'] or '되찾은 크기 모름'}")
        lines.extend(f"실패: {item['what']}: {item['detail']}" for item in body["failures"])
        return "\n".join(lines)
    cache = body["build_cache"]
    lines = [] if body["enabled"] else [OFF_PREVIEW_LINE]
    lines.append(
        f"지울 이미지: {len(body['images'])}개, {human_size(body['image_bytes'])}"
        f" (쓰는 중이라 뺀 것 {body['skipped_in_use']}개)"
    )
    lines.extend(f"  {image['id']} {human_size(image['size'])}" for image in body["images"])
    state = (
        f"켜짐, {cache['older_than_days']}일보다 오래된 것을 지움" if cache["enabled"] else "꺼짐"
    )
    lines.append(
        f"빌드 캐시: {state} (전체 {cache['total'] or '모름'}, 되찾을 수 있음 "
        f"{cache['reclaimable'] or '모름'})"
    )
    return "\n".join(lines)
