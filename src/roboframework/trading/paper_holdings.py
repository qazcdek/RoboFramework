"""모의 계좌가 목표 서비스에 넘기는 보유 종목 코드.

@doc: knowledge/semantic/design/Deploy.md#1377-모의-보유-종목의-분석-자료
"""

import json
import os
import re
import stat
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from roboframework.broker import AccountMode, BrokerClient
from roboframework.broker.kis import KisPaperBroker
from roboframework.market import AssetClass, Market, require_aware
from roboframework.services.telegram_folder import _write_private
from roboframework.trading.fills import WrongAccountError

PAPER_HOLDINGS_DIR_ENV = "ROBOFRAMEWORK_PAPER_HOLDINGS_DIR"
PAPER_HOLDINGS_FILE = "paper_holdings.json"
_MAX_BYTES = 1024 * 1024
_MAX_STOCKS = 10_000
_SYMBOL = re.compile(r"[0-9A-Z]{6}")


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
        directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
    except FileNotFoundError:
        return None
    try:
        try:
            info = os.stat(path.name, dir_fd=directory, follow_symlinks=False)
            if not stat.S_ISREG(info.st_mode):
                raise OSError("invalid paper holdings file")
            descriptor = os.open(
                path.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC, dir_fd=directory
            )
        except FileNotFoundError:
            return None
        with os.fdopen(descriptor, "rb") as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_size > _MAX_BYTES:
                raise OSError("invalid paper holdings file")
            data = stream.read(_MAX_BYTES + 1)
    finally:
        os.close(directory)
    if len(data) > _MAX_BYTES:
        raise OSError("invalid paper holdings file")
    try:
        document = json.loads(data.decode("utf-8"), object_pairs_hook=_without_repeated_keys)
    except (ValueError, RecursionError):
        raise ValueError("invalid paper holdings JSON") from None
    return _parse(document)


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
