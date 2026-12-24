"""남은 디스크 알림의 단위 테스트. 남은 공간과 시계는 가짜이고 폴더는 임시 폴더다.

@doc: knowledge/semantic/design/Deploy.md#71-단위-테스트
"""

import json
from datetime import date, datetime, time
from pathlib import Path

import pytest

from roboframework.market import Market
from roboframework.services.disk_watch import DiskWatch, disk_alert_from_env
from roboframework.services.telegram_folder import TelegramFolder

KST = Market.KR.timezone
GB = 1024**3


class Disk:
    """정해 둔 남은 공간을 주는 가짜 디스크와 가짜 시계.

    @doc: knowledge/semantic/design/Deploy.md#71-단위-테스트
    """

    def __init__(self) -> None:
        self.free = 10 * GB
        self.now = datetime.combine(date(2027, 1, 4), time(8), KST)
        self.fails = False

    def free_bytes(self, path: Path) -> int:
        if self.fails:
            raise OSError("gone")
        return self.free


def _watch(tmp_path: Path, disk: Disk, *, telegram: bool = True) -> tuple[DiskWatch, TelegramFolder]:
    for name in ("data", "telegram"):
        (tmp_path / name).mkdir(exist_ok=True)
    folder = TelegramFolder(tmp_path / "telegram")
    watch = DiskWatch(
        tmp_path / "data",
        folder.folder if telegram else None,
        limit_gb=30,
        clock=lambda: disk.now,
        free_bytes=disk.free_bytes,
    )
    return watch, folder


def test_low_disk_is_told_once_a_korean_day_even_after_a_restart(tmp_path: Path) -> None:
    """30GB보다 적으면 보낼 함에 알리고, 그날은 다시 켜도 또 알리지 않으며, 다음 날 다시 알린다.

    @doc: knowledge/semantic/design/Deploy.md#87-남은-디스크-알림
    """
    disk = Disk()
    watch, folder = _watch(tmp_path, disk)
    watch.check()
    watch.check()
    texts = [item.content["text"] for item in folder.outbox()]  # type: ignore[index]
    assert texts == [f"[수집] 남은 디스크가 10.0GB로 30GB보다 적다 ({tmp_path / 'data'})"]

    again, _ = _watch(tmp_path, disk)
    disk.now = datetime.combine(date(2027, 1, 4), time(23, 59), KST)
    again.check()
    assert len(list(folder.outbox())) == 1

    disk.now = datetime.combine(date(2027, 1, 5), time(0, 1), KST)
    again.check()
    assert len(list(folder.outbox())) == 2
    state = tmp_path / "data" / "services" / "collection" / "disk_alert.json"
    assert json.loads(state.read_text()) == {"alerted_on": "2027-01-05"}


def test_enough_disk_unreadable_disk_and_no_folder_send_nothing(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    """공간이 넉넉하거나 읽지 못하면 알리지 않고, 텔레그램 폴더가 없으면 로그에만 남긴다.

    @doc: knowledge/semantic/design/Deploy.md#87-남은-디스크-알림
    """
    disk = Disk()
    disk.free = 31 * GB
    watch, folder = _watch(tmp_path, disk)
    watch.check()
    disk.fails = True
    watch.check()
    assert list(folder.outbox()) == []

    disk.fails, disk.free = False, 1 * GB
    quiet, _ = _watch(tmp_path, disk, telegram=False)
    quiet.check()
    quiet.check()
    assert list(folder.outbox()) == []
    assert sum("No telegram folder" in record.message for record in caplog.records) == 1


def test_settings_come_from_the_environment(tmp_path: Path) -> None:
    """한도의 기본값은 30GB이고 틀린 한도나 없는 폴더는 이름을 담은 ValueError다.

    @doc: knowledge/semantic/design/Deploy.md#87-남은-디스크-알림
    """
    assert disk_alert_from_env({}) == (30.0, None)
    assert disk_alert_from_env({"ROBOFRAMEWORK_DISK_ALERT_GB": "50", "ROBOFRAMEWORK_TELEGRAM_DIR": str(tmp_path)}) == (50.0, tmp_path)
    for value in ("0", "-1", "lots", "nan"):
        with pytest.raises(ValueError, match="ROBOFRAMEWORK_DISK_ALERT_GB"):
            disk_alert_from_env({"ROBOFRAMEWORK_DISK_ALERT_GB": value})
    with pytest.raises(ValueError, match="ROBOFRAMEWORK_TELEGRAM_DIR"):
        disk_alert_from_env({"ROBOFRAMEWORK_TELEGRAM_DIR": str(tmp_path / "missing")})
