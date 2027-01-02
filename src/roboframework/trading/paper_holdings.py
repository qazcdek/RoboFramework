"""모의 계좌가 목표 서비스에 넘기는 보유 종목 코드.

@doc: knowledge/semantic/design/Deploy.md#1377-모의-보유-종목의-분석-자료
"""

import fcntl
import json
import os
import re
import stat
from collections.abc import Callable, Mapping
from contextlib import suppress
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from typing import TYPE_CHECKING
from uuid import uuid4

from roboframework.broker import AccountMode, BrokerClient
from roboframework.broker.kis import KisPaperBroker
from roboframework.market import AssetClass, Market, require_aware
from roboframework.services.telegram_folder import _write_private
from roboframework.trading.fills import WrongAccountError

if TYPE_CHECKING:
    from roboframework.allocation.fx import FxQuote
    from roboframework.broker.kis_us import KisUsHoldingsSnapshot

PAPER_HOLDINGS_DIR_ENV = "ROBOFRAMEWORK_PAPER_HOLDINGS_DIR"
PAPER_HOLDINGS_FILE = "paper_holdings.json"
US_PAPER_HOLDINGS_FILE = "us_paper_holdings.json"
USD_KRW_RATE_FILE = "usd_krw_rate.json"
_US_PAPER_HOLDINGS_LOCK = ".us_paper_holdings.lock"
_MAX_BYTES = 1024 * 1024
_MAX_STOCKS = 10_000
_SYMBOL = re.compile(r"[0-9A-Z]{6}")
_US_AMOUNT = re.compile(r"[0-9]+(?:\.[0-9]+)?")


@dataclass(frozen=True, slots=True)
class PaperHoldings:
    """모의 계좌에서 저장한 조회 시각과 국내 보유 주식 코드.

    @doc: knowledge/semantic/design/Deploy.md#1377-모의-보유-종목의-분석-자료
    """

    as_of: datetime
    stocks: tuple[str, ...]


def paper_holdings_path(environ: Mapping[str, str]) -> Path | None:
    """설정한 전용 폴더의 보유 파일. 설정을 켜지 않았으면 None이다.

    @doc: knowledge/semantic/design/Deploy.md#1377-모의-보유-종목의-분석-자료
    """
    raw = environ.get(PAPER_HOLDINGS_DIR_ENV, "").strip()
    if not raw:
        return None
    folder = Path(raw).expanduser()
    if not folder.is_absolute() or folder.is_symlink() or not folder.is_dir():
        raise ValueError(f"{PAPER_HOLDINGS_DIR_ENV} must be an existing absolute directory, not a symlink")
    return folder / PAPER_HOLDINGS_FILE


def read_paper_holdings(path: Path) -> PaperHoldings | None:
    """크기를 제한한 보통 파일만 읽고, 없으면 None을 돌려준다.

    @doc: knowledge/semantic/design/Deploy.md#1377-모의-보유-종목의-분석-자료
    """
    try:
        return _parse(_read_holdings_document(path))
    except FileNotFoundError:
        return None


def read_us_paper_holdings(folder: Path) -> "KisUsHoldingsSnapshot | None":
    """모의 미국 보유의 로컬 저장본을 읽는다. 파일이 없으면 None이다.

    @doc: knowledge/semantic/design/EngineApi.md#2311-경로
    """
    try:
        return _parse_us_holdings(_read_holdings_document(folder / US_PAPER_HOLDINGS_FILE))
    except FileNotFoundError:
        return None


def publish_us_paper_holdings(
    folder: Path, read_snapshot: Callable[[], "KisUsHoldingsSnapshot"]
) -> "KisUsHoldingsSnapshot":
    """미국 모의 보유 조회 전체를 검증해 고정 이름의 저장본을 원자적으로 갱신한다.

    @doc: knowledge/semantic/design/EngineApi.md#2311-경로
    @doc: knowledge/semantic/design/EngineTrading.md#94-명령
    """
    directory = os.open(folder, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
    try:
        lock = os.open(
            _US_PAPER_HOLDINGS_LOCK,
            os.O_RDWR | os.O_CREAT | os.O_NONBLOCK | os.O_NOFOLLOW | os.O_CLOEXEC,
            0o600,
            dir_fd=directory,
        )
        try:
            if not stat.S_ISREG(os.fstat(lock).st_mode):
                raise OSError("invalid US paper holdings lock")
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            _us_holdings_destination(directory)
            document = _us_holdings_document(read_snapshot())
            snapshot = _parse_us_holdings(document)
            data = (json.dumps(document, ensure_ascii=False) + "\n").encode("utf-8")
            if len(data) > _MAX_BYTES:
                raise ValueError("US paper holdings file is too large")
            previous = _previous_us_holdings(directory)
            if previous is not None:
                if snapshot.finished_at < previous.finished_at:
                    raise ValueError("US paper holdings snapshot is older than the stored snapshot")
                if snapshot.finished_at == previous.finished_at:
                    return previous
            _replace_us_holdings(directory, data)
            return snapshot
        finally:
            os.close(lock)
    finally:
        os.close(directory)


def _us_holdings_document(snapshot: "KisUsHoldingsSnapshot") -> dict[str, object]:
    from roboframework.broker.kis_us import KisUsHoldingsSnapshot

    if not isinstance(snapshot, KisUsHoldingsSnapshot):
        raise TypeError("US paper holdings must be a complete snapshot")
    if len(snapshot.positions) > _MAX_STOCKS:
        raise ValueError("too many US paper holdings")
    return {
        "version": 1,
        "account": "paper",
        "started_at": snapshot.started_at.isoformat(),
        "finished_at": snapshot.finished_at.isoformat(),
        "positions": [
            {
                "symbol": position.symbol,
                "name": position.name,
                "exchange": position.exchange,
                "quantity": _us_amount_text(position.quantity),
                "value_usd": None if position.value_usd is None else _us_amount_text(position.value_usd),
            }
            for position in sorted(snapshot.positions, key=lambda item: (item.exchange, item.symbol))
        ],
    }


def _us_amount_text(value: Decimal) -> str:
    if not value:
        return "0"
    scale = max(0, -value.as_tuple().exponent)
    # 지수만 아주 크거나 작은 값은 고정 소수점 문자열을 만들기 전에 거절한다.
    if max(1, value.adjusted() + 1) + (scale + 1 if scale else 0) > 64:
        raise ValueError("invalid US paper holdings amount")
    return format(value, "f")


def _us_holdings_destination(directory: int) -> os.stat_result | None:
    try:
        info = os.stat(US_PAPER_HOLDINGS_FILE, dir_fd=directory, follow_symlinks=False)
    except FileNotFoundError:
        return None
    if not stat.S_ISREG(info.st_mode):
        raise OSError("invalid US paper holdings destination")
    return info


def _previous_us_holdings(directory: int) -> "KisUsHoldingsSnapshot | None":
    info = _us_holdings_destination(directory)
    if info is None or info.st_size > _MAX_BYTES:
        return None
    try:
        return _parse_us_holdings(_read_holdings_at(directory, US_PAPER_HOLDINGS_FILE))
    except (FileNotFoundError, TypeError, ValueError, OverflowError):
        return None


def _replace_us_holdings(directory: int, data: bytes) -> None:
    # 처음 확인한 디렉터리의 파일만 바꾸도록 열린 디렉터리에 상대적인 이름을 쓴다.
    temporary = f".{US_PAPER_HOLDINGS_FILE}.{uuid4().hex}.tmp"
    descriptor = os.open(
        temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_CLOEXEC, 0o600, dir_fd=directory
    )
    try:
        with os.fdopen(descriptor, "wb") as stream:
            os.fchmod(stream.fileno(), 0o600)
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, US_PAPER_HOLDINGS_FILE, src_dir_fd=directory, dst_dir_fd=directory)
    except BaseException:
        with suppress(FileNotFoundError):
            os.unlink(temporary, dir_fd=directory)
        raise
    with suppress(OSError):
        os.fsync(directory)


def _parse_us_holdings(document: object) -> "KisUsHoldingsSnapshot":
    from roboframework.broker.kis_us import KisUsHolding, KisUsHoldingsSnapshot
    if (
        not isinstance(document, dict)
        or document.keys() != {"version", "account", "started_at", "finished_at", "positions"}
        or type(document["version"]) is not int
        or document["version"] != 1
        or document["account"] != "paper"
    ):
        raise ValueError("invalid US paper holdings schema")
    started, finished = document["started_at"], document["finished_at"]
    if any(not isinstance(value, str) or len(value) > 40 for value in (started, finished)):
        raise ValueError("invalid US paper holdings timestamp")
    positions = document["positions"]
    if not isinstance(positions, list) or len(positions) > _MAX_STOCKS:
        raise ValueError("invalid US paper holdings rows")
    holdings = []
    for row in positions:
        if not isinstance(row, dict) or row.keys() != {"symbol", "name", "exchange", "quantity", "value_usd"}:
            raise ValueError("invalid US paper holdings row")
        value = row["value_usd"]
        holding = KisUsHolding(
            symbol=row["symbol"], name=row["name"], exchange=row["exchange"],
            quantity=_us_amount(row["quantity"]), average_price_usd=None, price_usd=None,
            value_usd=None if value is None else _us_amount(value),
        )
        # JSON escapes can represent a lone surrogate that the HTTP response cannot encode.
        holding.symbol.encode("utf-8")
        if holding.name is not None:
            holding.name.encode("utf-8")
        holdings.append(holding)
    return KisUsHoldingsSnapshot(
        started_at=datetime.fromisoformat(started),
        finished_at=datetime.fromisoformat(finished),
        positions=tuple(holdings),
    )


def _us_amount(value: object) -> Decimal:
    if not isinstance(value, str) or len(value) > 64 or _US_AMOUNT.fullmatch(value) is None:
        raise ValueError("invalid US paper holdings amount")
    return Decimal(value)


def _read_holdings_document(path: Path) -> object:
    directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
    try:
        return _read_holdings_at(directory, path.name)
    finally:
        os.close(directory)


def _read_holdings_at(directory: int, name: str) -> object:
    info = os.stat(name, dir_fd=directory, follow_symlinks=False)
    if not stat.S_ISREG(info.st_mode):
        raise OSError("invalid paper holdings file")
    descriptor = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC, dir_fd=directory)
    with os.fdopen(descriptor, "rb") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_size > _MAX_BYTES:
            raise OSError("invalid paper holdings file")
        data = stream.read(_MAX_BYTES + 1)
    if len(data) > _MAX_BYTES:
        raise OSError("invalid paper holdings file")
    try:
        return json.loads(data.decode("utf-8"), object_pairs_hook=_without_repeated_keys)
    except (ValueError, RecursionError):
        raise ValueError("invalid paper holdings JSON") from None


def publish_paper_holdings(path: Path, broker: BrokerClient, *, clock: Callable[[], datetime]) -> None:
    """증권사의 모의 보유를 한 번 읽고 코드와 시각만 원자적으로 쓴다.

    @doc: knowledge/semantic/design/Deploy.md#1377-모의-보유-종목의-분석-자료
    """
    if broker.mode is not AccountMode.PAPER:
        raise WrongAccountError("refusing to read holdings of a non-paper account")
    at = require_aware(clock(), "holdings read time")
    positions = broker.get_positions_for_export() if isinstance(broker, KisPaperBroker) else broker.get_positions()
    stocks = sorted({
        position.instrument.symbol
        for position in positions
        if position.quantity > 0
        and position.instrument.market is Market.KR
        and position.instrument.asset_class is AssetClass.STOCK
    })
    document = {"version": 1, "account": "paper", "as_of": at.isoformat(), "stocks": stocks}
    _parse(document)
    _write_private(path, document)


def _without_repeated_keys(items: list[tuple[str, object]]) -> dict[str, object]:
    result = dict(items)
    if len(result) != len(items):
        raise ValueError("duplicate paper holdings field")
    return result


def _parse(document: object) -> PaperHoldings:
    if (not isinstance(document, dict) or document.keys() != {"version", "account", "as_of", "stocks"}
            or type(document["version"]) is not int or document["version"] != 1 or document["account"] != "paper"):
        raise ValueError("invalid paper holdings schema")
    as_of, stocks = document["as_of"], document["stocks"]
    if not isinstance(as_of, str) or len(as_of) > 40:
        raise ValueError("invalid paper holdings time")
    try:
        at = require_aware(datetime.fromisoformat(as_of), "paper holdings time")
        at.astimezone(Market.KR.timezone)
    except (ValueError, OverflowError):
        raise ValueError("invalid paper holdings time") from None
    if (not isinstance(stocks, list) or len(stocks) > _MAX_STOCKS
            or any(not isinstance(item, str) or _SYMBOL.fullmatch(item) is None for item in stocks)
            or stocks != sorted(set(stocks))):
        raise ValueError("invalid paper holdings stock list")
    return PaperHoldings(at, tuple(stocks))


def publish_usd_krw_rate(folder: Path, quote: "FxQuote") -> Path:
    """원·달러 환율 저장본(`usd_krw_rate.json`)을 권한 600으로 원자적으로 교체한다.

    더 오래된 `as_of`는 기존 저장본을 덮지 않는다.

    @doc: knowledge/semantic/design/EngineApi.md#2311-경로
    """
    from roboframework.allocation.fx import FxQuote

    if not isinstance(quote, FxQuote):
        raise TypeError("quote must be FxQuote")
    path = Path(folder) / USD_KRW_RATE_FILE
    try:
        existing = read_usd_krw_rate(folder)
    except (OSError, TypeError, ValueError, ArithmeticError):
        existing = None
    if existing is not None and quote.as_of < existing.as_of:
        return path
    document = {
        "format": "roboframework.usd-krw-rate",
        "format_version": 1,
        "krw_per_usd": format(quote.krw_per_usd, "f"),
        "as_of": quote.as_of.isoformat(),
        "source": quote.source,
    }
    _write_private(path, document)
    return path


def read_usd_krw_rate(folder: Path) -> "FxQuote | None":
    """폴더의 `usd_krw_rate.json`을 검증해 돌려준다. 파일이 없으면 None이다.

    @doc: knowledge/semantic/design/EngineApi.md#2311-경로
    """
    from roboframework.allocation.fx import FxQuote

    path = Path(folder) / USD_KRW_RATE_FILE
    try:
        document = _read_holdings_document(path)
    except FileNotFoundError:
        return None
    if (
        not isinstance(document, dict)
        or document.keys() != {"format", "format_version", "krw_per_usd", "as_of", "source"}
        or document["format"] != "roboframework.usd-krw-rate"
        or type(document["format_version"]) is not int
        or document["format_version"] != 1
    ):
        raise ValueError("invalid USD/KRW rate schema")
    raw_rate = document["krw_per_usd"]
    raw_as_of = document["as_of"]
    raw_source = document["source"]
    if not isinstance(raw_rate, str) or len(raw_rate) > 64 or _US_AMOUNT.fullmatch(raw_rate) is None:
        raise ValueError("invalid USD/KRW rate value")
    if not isinstance(raw_as_of, str) or len(raw_as_of) > 40:
        raise ValueError("invalid USD/KRW rate timestamp")
    return FxQuote(
        krw_per_usd=Decimal(raw_rate),
        as_of=datetime.fromisoformat(raw_as_of),
        source=raw_source,
    )
