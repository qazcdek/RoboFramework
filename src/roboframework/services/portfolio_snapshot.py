"""실전 텔레그램 폴더로 마지막 계좌 조회의 보유 종목만 옮긴다.

@doc: knowledge/semantic/design/Deploy.md#149-실전의-창구켤-때만
"""

import json
import logging
import os
import re
import stat
import threading
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from pathlib import Path

from roboframework.broker import AccountMode
from roboframework.market import Market
from roboframework.services.runner import LOGGER_NAME
from roboframework.services.telegram_folder import _write_private
from roboframework.trading.accounts import AccountPaths

_LOG = logging.getLogger(LOGGER_NAME)
_FILE = "live_portfolio.json"
_VERSION = 1
_MAX_BYTES = 1024 * 1024
_MAX_JOURNAL_BYTES = 64 * 1024 * 1024
# 가장 긴 코드와 수량을 가진 줄도 모아 1MiB가 되기 전에 막는다.
_MAX_ROWS = 10_000
_SYMBOL = re.compile(r"[0-9A-Z]{6}")
_QUANTITY = re.compile(r"-?[0-9]+(?:\.[0-9]+)?")
_Fingerprint = tuple[int, int, int, int, int]


@dataclass(frozen=True, slots=True)
class PortfolioRow:
    """종목 코드와 수량.

    @doc: knowledge/semantic/design/Deploy.md#149-실전의-창구켤-때만
    """

    symbol: str
    quantity: str


@dataclass(frozen=True, slots=True)
class PortfolioSnapshot:
    """마지막 실전 계좌 조회의 시각과 보유.

    @doc: knowledge/semantic/design/Deploy.md#149-실전의-창구켤-때만
    """

    as_of: datetime
    positions: tuple[PortfolioRow, ...]


def read_live_portfolio(folder: Path) -> PortfolioSnapshot | None:
    """실전 텔레그램 폴더의 작은 보통 파일만 읽는다. 망가진 자료는 ValueError다.

    @doc: knowledge/semantic/design/Deploy.md#149-실전의-창구켤-때만
    """
    try:
        directory = os.open(folder, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
    except FileNotFoundError:
        return None
    try:
        try:
            if not stat.S_ISREG(os.stat(_FILE, dir_fd=directory, follow_symlinks=False).st_mode):
                raise OSError("invalid live portfolio file")
            descriptor = os.open(
                _FILE, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC, dir_fd=directory
            )
        except FileNotFoundError:
            return None
        with os.fdopen(descriptor, "rb") as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_size > _MAX_BYTES:
                raise OSError("invalid live portfolio file")
            data = stream.read(_MAX_BYTES + 1)
    finally:
        os.close(directory)
    if len(data) > _MAX_BYTES:
        raise OSError("invalid live portfolio file")
    try:
        raw = json.loads(data)
    except (ValueError, RecursionError):
        raise ValueError("invalid live portfolio JSON") from None
    if (not isinstance(raw, dict) or raw.keys() != {"version", "as_of", "positions"}
            or type(raw["version"]) is not int or raw["version"] != _VERSION):
        raise ValueError("invalid live portfolio schema")
    return _snapshot(raw["as_of"], raw["positions"])


def _snapshot(as_of: object, rows: object) -> PortfolioSnapshot:
    if not isinstance(as_of, str) or len(as_of) > 40 or not isinstance(rows, list) or len(rows) > _MAX_ROWS:
        raise ValueError("invalid live portfolio")
    try:
        at = datetime.fromisoformat(as_of)
        if at.utcoffset() is None:
            raise ValueError("live portfolio needs a timezone")
        at.astimezone(Market.KR.timezone)
    except (ValueError, OverflowError):
        raise ValueError("invalid live portfolio time") from None
    positions = []
    for row in rows:
        if not isinstance(row, dict) or row.keys() != {"symbol", "quantity"}:
            raise ValueError("invalid live portfolio row")
        symbol, quantity = row["symbol"], row["quantity"]
        if (not isinstance(symbol, str) or _SYMBOL.fullmatch(symbol) is None
                or not isinstance(quantity, str) or len(quantity) > 32
                or _QUANTITY.fullmatch(quantity) is None or Decimal(quantity) == 0):
            raise ValueError("invalid live portfolio row")
        positions.append(PortfolioRow(symbol, quantity))
    return PortfolioSnapshot(at, tuple(sorted(positions, key=lambda row: row.symbol)))


def _fingerprint(info: os.stat_result) -> _Fingerprint:
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


class LivePortfolioWriter:
    """장부가 바뀐 때에만 실전의 보유를 보낼 폴더에 옮긴다.

    @doc: knowledge/semantic/design/Deploy.md#149-실전의-창구켤-때만
    """

    def __init__(self, trading_dir: Path, telegram_dir: Path) -> None:
        self._paths = AccountPaths(trading_dir)
        self._path = telegram_dir / _FILE
        self._checked: tuple[tuple[_Fingerprint, _Fingerprint] | None, _Fingerprint | None] | None = None
        self._running = threading.Event()

    def tick(self, now: datetime, background: Callable[[Callable[[], None]], None]) -> None:
        """바뀐 파일만 다시 읽는다. 장부를 읽거나 텔레그램 폴더에 쓰는 일은 매매 고리 밖에서 한다."""
        if self._running.is_set() or not stat.S_ISDIR(self._path.parent.lstat().st_mode):
            return
        source, published = self._source(), self._published()
        if (source is None and published is None) or self._checked == (source, published):
            return
        self._running.set()
        try:
            background(lambda: self._refresh(now, source))
        except Exception:
            self._running.clear()
            raise

    def _published(self) -> _Fingerprint | None:
        try:
            return _fingerprint(self._path.lstat())
        except FileNotFoundError:
            return None

    def _source(self) -> tuple[_Fingerprint, _Fingerprint] | None:
        try:
            if not stat.S_ISDIR(self._paths.folder.lstat().st_mode) or os.path.lexists(self._paths.broker_orders_file):
                return None
            marker = self._paths.account_file.lstat()
            journal = self._paths.journal_file.lstat()
        except OSError:
            return None
        if not stat.S_ISREG(marker.st_mode) or not stat.S_ISREG(journal.st_mode) or journal.st_size > _MAX_JOURNAL_BYTES:
            return None
        return _fingerprint(marker), _fingerprint(journal)

    def _from_journal(self, now: datetime) -> PortfolioSnapshot | None:
        from roboframework.api import reading

        try:
            records = reading.read_journal(self._paths.folder)
            adoption = next((record for record in reversed(records) if record["type"] == "adopted"), None)
            if adoption is None or adoption["snapshot"]["mode"] != AccountMode.LIVE.value:
                return None
            account = reading.account(records, None, now)
            if account["status"] != "ok" or account["mode"] != AccountMode.LIVE.value:
                return None
            rows = [{"symbol": row["symbol"], "quantity": row["quantity"]} for row in account["positions"]]
            return _snapshot(account["as_of"], rows)
        except (reading.BrokenData, OSError, KeyError, TypeError, ValueError, ArithmeticError, RecursionError):
            return None

    def _refresh(self, now: datetime, source: tuple[_Fingerprint, _Fingerprint] | None) -> None:
        try:
            if self._source() != source:
                return
            snapshot = None if source is None else self._from_journal(now)
            # 읽는 동안 다른 회차가 적었으면 다음 바퀴에서 온전한 장부를 읽는다.
            if self._source() != source or not stat.S_ISDIR(self._path.parent.lstat().st_mode):
                return
            if snapshot is None:
                self._path.unlink(missing_ok=True)
            else:
                self._publish(snapshot)
            self._checked = source, self._published()
        except Exception as error:  # noqa: BLE001 - 보유 조회가 매매를 멈추면 안 된다.
            _LOG.warning("cannot refresh the live portfolio: %s", type(error).__name__)
        finally:
            self._running.clear()

    def _publish(self, snapshot: PortfolioSnapshot) -> None:
        try:
            previous = read_live_portfolio(self._path.parent)
        except (OSError, ValueError):
            previous = None
        if snapshot == previous:
            return
        try:
            _write_private(self._path, {
                "version": _VERSION,
                "as_of": snapshot.as_of.isoformat(),
                "positions": [{"symbol": row.symbol, "quantity": row.quantity} for row in snapshot.positions],
            })
        except OSError:
            # 새 조회를 두지 못하면 지난 값을 지금의 조회로 보이지 않게 한다.
            self._path.unlink(missing_ok=True)
            raise
