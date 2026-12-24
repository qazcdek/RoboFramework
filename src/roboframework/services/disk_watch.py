"""남은 디스크 알림: 데이터 폴더의 디스크가 한도보다 적게 남으면 하루 한 번 텔레그램 보낼 함에 둔다.

@doc: knowledge/semantic/design/Deploy.md#87-남은-디스크-알림
"""

import json
import logging
import math
import os
import shutil
import tempfile
import threading
from collections.abc import Callable, Mapping
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

from roboframework.market import Market, require_aware
from roboframework.services.collection_state import service_folder
from roboframework.services.runner import LOGGER_NAME
from roboframework.services.telegram_folder import TELEGRAM_DIR_ENV, TelegramFolder

_LOG = logging.getLogger(LOGGER_NAME)
_KST = Market.KR.timezone

DISK_ALERT_GB_ENV = "ROBOFRAMEWORK_DISK_ALERT_GB"
DEFAULT_DISK_ALERT_GB = 30.0
CHECK_INTERVAL = timedelta(minutes=10)
_GB = 1024**3


def disk_alert_from_env(environ: Mapping[str, str]) -> tuple[float, Path | None]:
    """한도(GB)와 텔레그램 폴더. 폴더를 정하지 않았으면 None이다. 틀리면 변수 이름을 담은 ValueError다.

    @doc: knowledge/semantic/design/Deploy.md#87-남은-디스크-알림
    """
    raw = environ.get(DISK_ALERT_GB_ENV, "").strip()
    try:
        limit = float(raw) if raw else DEFAULT_DISK_ALERT_GB
    except ValueError:
        limit = math.nan
    if not math.isfinite(limit) or limit <= 0:
        raise ValueError(f"{DISK_ALERT_GB_ENV}={raw!r} must be a number of GB greater than 0")
    folder_text = environ.get(TELEGRAM_DIR_ENV, "").strip()
    if not folder_text:
        return limit, None
    folder = Path(folder_text).expanduser()
    if not folder.is_absolute() or not folder.is_dir():
        raise ValueError(f"{TELEGRAM_DIR_ENV}={folder_text!r} is not an existing absolute folder")
    return limit, folder


class DiskWatch:
    """데이터 폴더가 있는 디스크의 남은 공간을 본다.

    @doc: knowledge/semantic/design/Deploy.md#87-남은-디스크-알림
    """

    def __init__(
        self,
        data_dir: Path,
        telegram_dir: Path | None,
        *,
        limit_gb: float = DEFAULT_DISK_ALERT_GB,
        clock: Callable[[], datetime] | None = None,
        free_bytes: Callable[[Path], int] | None = None,
    ) -> None:
        self._data_dir = Path(data_dir)
        self._folder = TelegramFolder(telegram_dir) if telegram_dir is not None else None
        self._limit_gb = limit_gb
        self._clock = clock if clock is not None else lambda: datetime.now(UTC)
        self._free_bytes = free_bytes if free_bytes is not None else _free_bytes
        self._state_file = service_folder(self._data_dir) / "disk_alert.json"
        self._warned_on: date | None = None

    def run(self, stop: threading.Event) -> None:
        """stop이 설정될 때까지 10분마다 본다."""
        while not stop.is_set():
            self.check()
            stop.wait(CHECK_INTERVAL.total_seconds())

    def check(self) -> None:
        """남은 공간이 한도보다 적고 오늘 아직 알리지 않았으면 알린다. 실패는 로그에만 남긴다."""
        today = require_aware(self._clock(), "clock()").astimezone(_KST).date()
        try:
            free_gb = self._free_bytes(self._data_dir) / _GB
        except OSError as error:
            _LOG.warning("cannot read the free disk space of %s: %s", self._data_dir, type(error).__name__)
            return
        if free_gb >= self._limit_gb:
            return
        text = (
            f"[수집] 남은 디스크가 {free_gb:.1f}GB로 {self._limit_gb:g}GB보다 적다 ({self._data_dir})"
        )
        if self._folder is None:
            if self._warned_on != today:
                self._warned_on = today
                _LOG.warning("%s. No telegram folder is set, so only this log tells it.", text)
            return
        if self._alerted_on() == today:
            return
        try:
            self._folder.post_text(text)
            self._remember(today)
        except OSError as error:
            _LOG.error("cannot leave the disk notice: %s", type(error).__name__)
            return
        _LOG.warning("%s", text)

    def _alerted_on(self) -> date | None:
        try:
            data = json.loads(self._state_file.read_text(encoding="utf-8"))
            return date.fromisoformat(data["alerted_on"])
        except (OSError, UnicodeDecodeError, ValueError, KeyError, TypeError):
            return None

    def _remember(self, day: date) -> None:
        path = self._state_file
        path.parent.mkdir(parents=True, exist_ok=True)
        descriptor, temporary = tempfile.mkstemp(dir=path.parent, prefix=".disk-")
        try:
            with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
                json.dump({"alerted_on": day.isoformat()}, stream)
                stream.write("\n")
            os.replace(temporary, path)
        except BaseException:
            Path(temporary).unlink(missing_ok=True)
            raise


def _free_bytes(path: Path) -> int:
    return shutil.disk_usage(path).free
