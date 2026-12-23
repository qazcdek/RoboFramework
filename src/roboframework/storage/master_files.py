"""한국투자증권 테마·업종 파일의 원본을 받은 날마다 그대로 두는 저장소.

@doc: knowledge/semantic/design/Data.md#112-저장소
"""

import hashlib
import os
import re
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path

from roboframework.market import Market, require_aware, require_text
from roboframework.storage.files import (
    StorageError,
    day_path,
    market_folder,
    read_json,
    require_day,
    write_atomically,
    write_json,
)

_KIND = "master_file"
_VERSION = 1
_NAME = re.compile(r"[a-z0-9_]+\.mst")


@dataclass(frozen=True, slots=True, kw_only=True)
class MasterFile:
    """저장한 원본 하나. received_at은 다 받은 순간이다.

    @doc: knowledge/semantic/design/Data.md#112-저장소
    """

    name: str
    received_at: datetime
    content: bytes


@dataclass(frozen=True, slots=True, kw_only=True)
class _Receipt:
    """압축 파일 옆에 두는 받은 기록."""

    received_at: datetime
    byte_count: int
    sha256: str


class MasterFileStore:
    """받은 압축 파일을 날짜 폴더에 바이트 그대로 둔다. 있는 파일은 바꾸지 않는다.

    @doc: knowledge/semantic/design/Data.md#112-저장소
    """

    def __init__(self, data_dir: str | os.PathLike[str]) -> None:
        self._data_dir = Path(data_dir)

    def write(self, market: Market, name: str, content: bytes, received_at: datetime) -> date:
        """받은 시각의 시장 날짜에 저장하고 그 날짜를 돌려준다."""
        if not isinstance(content, bytes):
            raise TypeError(f"content must be bytes, got {type(content).__name__}")
        if not content:
            raise ValueError(f"{name} is empty")
        require_aware(received_at, "received_at")
        day = received_at.astimezone(market.timezone).date()
        archive, receipt = self._paths(market, name, day)
        if archive.exists():
            raise FileExistsError(f"{archive} is already stored")
        # 받은 기록을 먼저 써야, 사이에 멈춰도 언제 받았는지 모르는 원본이 남지 않는다.
        write_json(
            receipt,
            _VERSION,
            {
                "received_at": received_at.astimezone(UTC).isoformat(),
                "byte_count": len(content),
                "sha256": hashlib.sha256(content).hexdigest(),
            },
        )
        write_atomically(archive, lambda temporary: temporary.write_bytes(content))
        return day

    def read(self, market: Market, name: str, day: date) -> MasterFile | None:
        """그날 받은 원본을 확인해 돌려준다. 저장하지 않았으면 None이다."""
        archive, receipt_path = self._paths(market, name, day)
        try:
            content = archive.read_bytes()
        except FileNotFoundError:
            return None
        except OSError as error:
            raise StorageError(f"cannot read {archive}: {error!r}") from error
        receipt = read_json(receipt_path, _VERSION, _parse_receipt, None)
        if receipt is None:
            raise StorageError(f"{archive} has no receipt {receipt_path.name}")
        if len(content) != receipt.byte_count:
            raise StorageError(f"{archive} has {len(content)} bytes, expected {receipt.byte_count}")
        if hashlib.sha256(content).hexdigest() != receipt.sha256:
            raise StorageError(f"{archive} does not match its checksum")
        received_at = receipt.received_at.astimezone(market.timezone)
        if received_at.date() != day:
            raise StorageError(f"{archive} was received at {received_at}, not on {day}")
        return MasterFile(name=name, received_at=received_at, content=content)

    def stored_days(self, market: Market, name: str, start: date, end: date) -> frozenset[date]:
        """start부터 end까지 원본이 있는 날을 돌려준다."""
        if require_day(start, "start") > require_day(end, "end"):
            raise ValueError(f"start {start} must not be after end {end}")
        folder = market_folder(self._data_dir, _KIND, market)
        days: set[date] = set()
        for path in folder.glob(f"[0-9]*/[0-9]*/{_checked(name)}.zip"):
            try:
                day = date.fromisoformat(path.parent.name)
            except ValueError:
                # 사람이나 백업 프로그램이 만든 폴더 때문에 수집이 멈추면 안 된다.
                continue
            is_ours = path == self._paths(market, name, day)[0] and path.is_file()
            if is_ours and start <= day <= end:
                days.add(day)
        return frozenset(days)

    def _paths(self, market: Market, name: str, day: date) -> tuple[Path, Path]:
        folder = day_path(self._data_dir, _KIND, market, day, "")
        _checked(name)
        return folder / f"{name}.zip", folder / f"{name}.json"


def _checked(name: str) -> str:
    # 이름이 파일 이름이 되므로 다른 폴더를 가리킬 수 없게 한다.
    if _NAME.fullmatch(require_text(name, "name")) is None:
        raise ValueError(f"name must look like 'theme_code.mst', got {name!r}")
    return name


def _parse_receipt(content: dict[str, object]) -> _Receipt:
    received_at = datetime.fromisoformat(content["received_at"])
    return _Receipt(
        received_at=require_aware(received_at, "received_at"),
        byte_count=content["byte_count"],
        sha256=content["sha256"],
    )
