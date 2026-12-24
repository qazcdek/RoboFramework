"""목표 서비스: 거래일 아침에 그날의 목표 파일을 만들고 결과를 결과 파일에 적는다.

키, 위험 관리, 계좌, 텔레그램을 모른다. 매매 서비스는 결과 파일을 기다린다.

@doc: knowledge/semantic/design/Deploy.md#137-목표-서비스
"""

import json
import logging
import os
import tempfile
import threading
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path
from typing import Any

from roboframework.market import Market, require_aware
from roboframework.services.commands import CommandResult, RunModule
from roboframework.services.market_days import HOLIDAYS_ENV, MarketCalendar, MarketCalendarError
from roboframework.services.runner import LOGGER_NAME

_LOG = logging.getLogger(LOGGER_NAME)
_KST = Market.KR.timezone

DATA_DIR_ENV = "ROBOFRAMEWORK_DATA_DIR"
JOURNAL_DIR_ENV = "ROBOFRAMEWORK_JOURNAL_DIR"
RESEARCH_SETTINGS_ENV = "ROBOFRAMEWORK_RESEARCH_SETTINGS"
TARGETS_DIR_ENV = "ROBOFRAMEWORK_TARGETS_DIR"

TARGETS_TIME = time(7, 30)
# 개장 뒤 이만큼 지나면 그날은 더 하지 않는다. 매매 서비스의 건너뛰기 기준과 같다.
DEADLINE_AFTER_OPEN = timedelta(minutes=30)
CHECK_INTERVAL = timedelta(seconds=30)


@dataclass(frozen=True, slots=True, kw_only=True)
class TargetsServiceSettings:
    """목표 서비스의 설정.

    @doc: knowledge/semantic/design/Deploy.md#137-목표-서비스
    """

    data_dir: Path
    journal_dir: Path
    research_settings: Path
    targets_dir: Path
    holidays_file: Path

    @classmethod
    def from_env(cls, environ: Mapping[str, str]) -> "TargetsServiceSettings":
        """환경 변수에서 읽는다. 틀리면 변수 이름을 담은 ValueError다.

        @doc: knowledge/semantic/design/Deploy.md#137-목표-서비스
        """
        journal_dir = existing_path(environ, JOURNAL_DIR_ENV, folder=True)
        raw_targets = environ.get(TARGETS_DIR_ENV, "").strip()
        targets_dir = (
            existing_path(environ, TARGETS_DIR_ENV, folder=True)
            if raw_targets
            else journal_dir.parent / "targets"
        )
        return cls(
            data_dir=existing_path(environ, DATA_DIR_ENV, folder=True),
            journal_dir=journal_dir,
            research_settings=existing_path(environ, RESEARCH_SETTINGS_ENV, folder=False),
            targets_dir=targets_dir,
            holidays_file=existing_path(environ, HOLIDAYS_ENV, folder=False),
        )


def existing_path(environ: Mapping[str, str], name: str, *, folder: bool) -> Path:
    """환경 변수 name이 가리키는 이미 있는 폴더나 파일의 절대 경로. 아니면 ValueError다.

    @doc: knowledge/semantic/design/Deploy.md#131-설정
    """
    raw = environ.get(name, "").strip()
    if not raw:
        raise ValueError(f"{name} is required")
    path = Path(raw).expanduser()
    if not path.is_absolute():
        raise ValueError(f"{name}={raw!r} must be an absolute path")
    if folder and not path.is_dir():
        raise ValueError(f"{name}={raw!r} is not an existing folder")
    if not folder and not path.is_file():
        raise ValueError(f"{name}={raw!r} is not an existing file")
    return path


def result_path(targets_dir: Path, day: date) -> Path:
    """그날 결과 파일의 경로.

    @doc: knowledge/semantic/design/Deploy.md#137-목표-서비스
    """
    return Path(targets_dir) / "service" / f"{day.isoformat()}.json"


def read_result(targets_dir: Path, day: date) -> dict[str, Any] | None:
    """그날 결과. 아직 없으면 None이고, 깨졌으면 `failed`와 까닭이다.

    @doc: knowledge/semantic/design/Deploy.md#137-목표-서비스
    """
    path = result_path(targets_dir, day)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, UnicodeDecodeError, ValueError) as error:
        return {"status": "failed", "detail": f"결과 파일 {path}을 읽을 수 없음: {type(error).__name__}"}
    ok = isinstance(data, dict) and data.get("day") == day.isoformat()
    if ok and data.get("status") == "done" and isinstance(data.get("file"), str):
        return data
    if ok and data.get("status") == "failed":
        return {"status": "failed", "detail": str(data.get("detail") or "까닭 없음")}
    return {"status": "failed", "detail": f"결과 파일 {path}의 모양이 틀림"}


class TargetsLoop:
    """거래일마다 07:30부터 그날 목표를 한 번 만든다.

    @doc: knowledge/semantic/design/Deploy.md#137-목표-서비스
    """

    def __init__(
        self,
        settings: TargetsServiceSettings,
        run_module: RunModule,
        stop: threading.Event,
        *,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._settings = settings
        self._run_module = run_module
        self._stop = stop
        self._clock = clock if clock is not None else lambda: datetime.now(UTC)
        self._calendar = MarketCalendar(settings.holidays_file)
        self._told: set[date] = set()

    def run(self) -> None:
        """종료할 때까지 돈다."""
        while not self._stop.is_set():
            self.tick()
            self._stop.wait(CHECK_INTERVAL.total_seconds())

    def tick(self) -> None:
        """할 때가 되었고 그날 결과가 없으면 목표를 만든다."""
        now = self._now()
        local = now.astimezone(_KST)
        day = local.date()
        if local.time() < TARGETS_TIME:
            return
        try:
            if not self._calendar.is_trading_day(day):
                return
            opening = datetime.combine(day, self._calendar.open_time(day), _KST)
        except MarketCalendarError as error:
            if day not in self._told:
                self._told.add(day)
                _LOG.error("cannot tell whether %s is a trading day: %s", day, error)
            return
        deadline = opening + DEADLINE_AFTER_OPEN
        if now >= deadline or result_path(self._settings.targets_dir, day).exists():
            return
        self._make(day, deadline)

    def _make(self, day: date, deadline: datetime) -> None:
        settings = self._settings
        args = [
            "targets",
            "--date", day.isoformat(),
            "--data-dir", str(settings.data_dir),
            "--journal-dir", str(settings.journal_dir),
            "--settings", str(settings.research_settings),
            "--targets-dir", str(settings.targets_dir),
        ]  # fmt: skip
        _LOG.info("making the targets of %s", day)
        timeout = (deadline - self._now()).total_seconds()
        result = self._run_module("roboframework.experiments", args, timeout, True)
        if self._stop.is_set() and result.code is None:
            return
        name = f"{day.isoformat()}.json"
        record: dict[str, Any] = {"day": day.isoformat(), "at": self._now().isoformat()}
        if result.code == 0 and (settings.targets_dir / name).is_file():
            record |= {"status": "done", "file": name}
            _LOG.info("targets of %s are %s", day, name)
        else:
            record |= {"status": "failed", "detail": targets_failure(result)}
            _LOG.error("targets of %s failed: %s", day, record["detail"])
        _write(result_path(settings.targets_dir, day), record)

    def _now(self) -> datetime:
        return require_aware(self._clock(), "clock()")


def targets_failure(result: CommandResult) -> str:
    """목표 명령이 실패한 까닭을 한 줄로.

    @doc: knowledge/semantic/design/Deploy.md#137-목표-서비스
    """
    if result.code is None:
        return "시간 안에 끝나지 않음"
    try:
        data = json.loads(result.stdout)
    except ValueError:
        data = None
    if isinstance(data, dict) and data.get("reason"):
        return f"{data['reason']}: {data.get('message', '')}".rstrip(": ")
    if result.code == 0:
        return "목표 파일이 없음"
    return f"종료 코드 {result.code}" + (f", {result.last_error_line}" if result.last_error_line else "")


def _write(path: Path, record: dict[str, Any]) -> None:
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(dir=path.parent, prefix=".result-")
    try:
        os.chmod(temporary, 0o600)
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            json.dump(record, stream, ensure_ascii=False, indent=2, sort_keys=True)
            stream.write("\n")
        os.replace(temporary, path)
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise
