"""주문 조정 파일(roboframework.order-adjust 판 1): 매수를 줄이기만 하는 조정.

@doc: knowledge/semantic/design/EngineTrading.md#910-주문-조정-파일
"""

import hashlib
import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

from roboframework.market import Instrument

# @doc: knowledge/semantic/design/EngineTrading.md#910-주문-조정-파일
ADJUST_FORMAT = "roboframework.order-adjust"
# @doc: knowledge/semantic/design/EngineTrading.md#910-주문-조정-파일
ADJUST_FORMAT_VERSION = 1
# 조정 파일의 최대 크기(바이트). 이보다 크면 읽지 않는다.
# @doc: knowledge/semantic/design/EngineTrading.md#910-주문-조정-파일
ADJUST_MAX_BYTES = 1_000_000
# 종목 하나의 매수 상한이 가질 수 있는 가장 큰 수량과 금액(원). 넘으면 읽지 않는다.
# @doc: knowledge/semantic/design/EngineTrading.md#910-주문-조정-파일
ADJUST_MAX_QUANTITY = 10**12
# @doc: knowledge/semantic/design/EngineTrading.md#910-주문-조정-파일
ADJUST_MAX_AMOUNT = Decimal(10**15)

_PREVIEW_FORMAT = "roboframework.order-preview"
_KEYS = {"format", "format_version", "day", "targets_sha256", "buys"}
_BUY_KEYS = {"symbol", "max_quantity", "max_amount"}
_SHA256 = re.compile(r"[0-9a-f]{64}")
_SYMBOL = re.compile(r"[0-9A-Z]{1,12}")
_NUMBER = re.compile(r"[0-9]{1,16}(\.[0-9]{1,4})?")


class AdjustError(ValueError):
    """조정 파일이 없거나 읽을 수 없거나 모양·값이 틀리거나 다른 날·다른 목표의 것이다.

    @doc: knowledge/semantic/design/EngineTrading.md#910-주문-조정-파일
    """


@dataclass(frozen=True)
class BuyCap:
    """종목 하나의 매수 상한: 수량과 금액.

    @doc: knowledge/semantic/design/EngineTrading.md#910-주문-조정-파일
    """

    max_quantity: int
    max_amount: Decimal

    def __post_init__(self) -> None:
        if type(self.max_quantity) is not int or not 0 <= self.max_quantity <= ADJUST_MAX_QUANTITY:
            raise AdjustError(f"max_quantity must be an int from 0 to {ADJUST_MAX_QUANTITY}")
        if (
            not isinstance(self.max_amount, Decimal)
            or not self.max_amount.is_finite()
            or not 0 <= self.max_amount <= ADJUST_MAX_AMOUNT
        ):
            raise AdjustError(f"max_amount must be a number from 0 to {ADJUST_MAX_AMOUNT}")


@dataclass(frozen=True)
class OrderAdjust:
    """읽은 조정 파일. `buys`에 없는 종목의 매수는 상한이 0이다.

    @doc: knowledge/semantic/design/EngineTrading.md#910-주문-조정-파일
    """

    day: date
    targets_sha256: str
    buys: Mapping[str, BuyCap]
    file_sha256: str

    def __post_init__(self) -> None:
        if not isinstance(self.day, date):
            raise AdjustError("day must be a date")
        _require_sha256(self.targets_sha256)
        _require_sha256(self.file_sha256, "file_sha256")
        if not isinstance(self.buys, Mapping):
            raise AdjustError("buys must be a mapping")
        for symbol, cap in self.buys.items():
            _symbol(symbol)
            if not isinstance(cap, BuyCap):
                raise AdjustError(f"cap of {symbol} must be BuyCap")


@dataclass(frozen=True)
class AdjustChange:
    """조정으로 바뀐 매수 하나: 종목 코드와 조정 전후의 수량.

    @doc: knowledge/semantic/design/EngineTrading.md#910-주문-조정-파일
    """

    symbol: str
    before: int
    after: int


@dataclass(frozen=True)
class AdjustedTrades:
    """조정을 적용한 매매 수량(양수는 매수)과 바뀐 매수, 조정 파일의 SHA-256.

    @doc: knowledge/semantic/design/EngineTrading.md#910-주문-조정-파일
    """

    trades: Mapping[Instrument, int]
    changes: tuple[AdjustChange, ...]
    file_sha256: str


def file_sha256(path: Path) -> str:
    """파일 내용의 SHA-256(소문자 16진수). 읽지 못하면 AdjustError다.

    @doc: knowledge/semantic/design/EngineTrading.md#910-주문-조정-파일
    """
    try:
        return hashlib.sha256(Path(path).read_bytes()).hexdigest()
    except OSError as error:
        raise AdjustError(f"cannot read {Path(path).name}: {type(error).__name__}") from None


def load_adjust_file(
    path: Path, *, day: date, targets_sha256: str, expected_sha256: str | None = None
) -> OrderAdjust:
    """조정 파일을 읽고 검사한다. 날짜와 목표 파일의 SHA-256이 이번 회차와 같아야 하고,
    expected_sha256을 주면 읽은 바이트의 SHA-256이 그것과 같아야 한다(승인받은 그 파일).

    @doc: knowledge/semantic/design/EngineTrading.md#910-주문-조정-파일
    """
    path = Path(path)
    try:
        with path.open("rb") as stream:
            raw = stream.read(ADJUST_MAX_BYTES + 1)
    except OSError as error:
        raise AdjustError(f"cannot read adjust file {path.name}: {type(error).__name__}") from None
    if len(raw) > ADJUST_MAX_BYTES:
        raise AdjustError(f"adjust file is larger than {ADJUST_MAX_BYTES} bytes")
    if expected_sha256 is not None:
        _require_sha256(expected_sha256, "adjust sha256")
        if hashlib.sha256(raw).hexdigest() != expected_sha256:
            raise AdjustError("adjust file is not the approved one (sha256 differs)")
    try:
        data = json.loads(raw.decode("utf-8"), parse_float=_no_float, parse_constant=_no_float)
    except AdjustError:
        raise
    except (UnicodeDecodeError, ValueError, RecursionError) as error:
        raise AdjustError(f"adjust file is not valid JSON: {type(error).__name__}") from None
    adjust = _parse(data, hashlib.sha256(raw).hexdigest())
    if adjust.day != day:
        raise AdjustError(f"adjust file is for {adjust.day.isoformat()}, not {day.isoformat()}")
    if adjust.targets_sha256 != targets_sha256:
        raise AdjustError("adjust file was made from a different targets file")
    return adjust


def adjust_trades(
    adjust: OrderAdjust, trades: Mapping[Instrument, int], prices: Mapping[Instrument, Decimal]
) -> AdjustedTrades:
    """매수 수량을 min(배분 수량, max_quantity, floor(max_amount ÷ (최근가 × 승수)))로 줄인다. 매도는 그대로다.

    @doc: knowledge/semantic/design/EngineTrading.md#910-주문-조정-파일
    """
    adjusted: dict[Instrument, int] = {}
    changes = []
    for instrument in sorted(trades, key=lambda i: i.symbol):
        quantity = trades[instrument]
        if quantity <= 0:
            adjusted[instrument] = quantity
            continue
        after = _capped(quantity, adjust.buys.get(instrument.symbol), prices.get(instrument), instrument)
        if after != quantity:
            changes.append(AdjustChange(symbol=instrument.symbol, before=quantity, after=after))
        if after > 0:
            adjusted[instrument] = after
    return AdjustedTrades(trades=adjusted, changes=tuple(changes), file_sha256=adjust.file_sha256)


def _capped(quantity: int, cap: BuyCap | None, price: Decimal | None, instrument: Instrument) -> int:
    # 회차를 시작한 뒤에 부르므로 예외를 내지 않는다. 모르면 0(사지 않음)이다.
    if cap is None or price is None:
        return 0
    try:
        unit = price * instrument.multiplier
        if not unit > 0:
            return 0
        limit = min(quantity, cap.max_quantity)
        # 수량 상한 안의 금액이면 금액 상한이 더 줄이지 않는다. 나눗셈은 몫이 limit보다 작을 때만 한다.
        if unit * limit <= cap.max_amount:
            return limit
        return min(limit, int(cap.max_amount // unit))
    except ArithmeticError:
        return 0


def adjust_record(
    preview: Mapping[str, Any], *, max_quantities: Mapping[str, int], targets_sha256: str
) -> dict[str, Any]:
    """원래 미리 보기와 종목마다의 수량 상한으로 조정 파일의 JSON을 만든다.

    상한의 바탕은 미리 보기에서 위험 관리를 통과한 매수다. `max_quantities`에 없는 통과한 매수는
    통과한 수량 그대로이고, 통과하지 못한 매수와 목록에 없는 종목은 파일에 넣지 않는다(상한 0).

    @doc: knowledge/semantic/design/EngineTrading.md#910-주문-조정-파일
    """
    if not isinstance(preview, Mapping) or preview.get("format") != _PREVIEW_FORMAT:
        raise AdjustError("preview must be a roboframework.order-preview record")
    if preview.get("format_version") != 1:
        raise AdjustError("preview format_version must be 1")
    _require_sha256(targets_sha256)
    day = _day(preview.get("day"))
    orders = preview.get("orders")
    if not isinstance(orders, list):
        raise AdjustError("preview orders must be a list")
    approved: dict[str, tuple[int, Decimal]] = {}
    for order in orders:
        if not isinstance(order, Mapping):
            raise AdjustError("preview order must be an object")
        if order.get("side") != "buy" or order.get("approved") is not True:
            continue
        symbol = _symbol(order.get("symbol"))
        if symbol in approved:
            raise AdjustError(f"preview lists the buy of {symbol} twice")
        quantity = _count(_decimal(order.get("quantity"), "quantity"), "quantity")
        amount = _decimal(order.get("amount"), "amount")
        if quantity <= 0:
            raise AdjustError(f"approved buy of {symbol} must have a positive quantity")
        approved[symbol] = (quantity, amount)
    for symbol, value in max_quantities.items():
        if symbol not in approved:
            raise AdjustError(f"{symbol} is not an approved buy in the preview")
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise AdjustError(f"max quantity of {symbol} must be a non-negative int")
        if value > approved[symbol][0]:
            raise AdjustError(f"max quantity of {symbol} is more than the approved quantity")
    buys = []
    for symbol in sorted(approved):
        quantity, amount = approved[symbol]
        cap = max_quantities.get(symbol, quantity)
        # 원 단위 내림: 통과한 금액 × 상한 ÷ 통과한 수량.
        max_amount = (amount * cap) // quantity
        if max_amount > ADJUST_MAX_AMOUNT:
            raise AdjustError(f"max amount of {symbol} is more than {ADJUST_MAX_AMOUNT}")
        buys.append({"symbol": symbol, "max_quantity": cap, "max_amount": str(max_amount)})
    return {
        "format": ADJUST_FORMAT,
        "format_version": ADJUST_FORMAT_VERSION,
        "day": day.isoformat(),
        "targets_sha256": targets_sha256,
        "buys": buys,
    }


def _parse(data: object, sha256: str) -> OrderAdjust:
    if not isinstance(data, dict):
        raise AdjustError("adjust file must be a JSON object")
    if set(data) != _KEYS:
        raise AdjustError(f"adjust file keys must be {sorted(_KEYS)}")
    if data["format"] != ADJUST_FORMAT:
        raise AdjustError(f"adjust file format must be {ADJUST_FORMAT}")
    if type(data["format_version"]) is not int or data["format_version"] != ADJUST_FORMAT_VERSION:
        raise AdjustError(f"adjust file format_version must be {ADJUST_FORMAT_VERSION}")
    day = _day(data["day"])
    _require_sha256(data["targets_sha256"])
    if not isinstance(data["buys"], list):
        raise AdjustError("buys must be a list")
    buys: dict[str, BuyCap] = {}
    for item in data["buys"]:
        if not isinstance(item, dict) or set(item) != _BUY_KEYS:
            raise AdjustError(f"each buy must have exactly {sorted(_BUY_KEYS)}")
        symbol = _symbol(item["symbol"])
        if symbol in buys:
            raise AdjustError(f"buys lists {symbol} twice")
        quantity = item["max_quantity"]
        if type(quantity) is not int or quantity < 0:
            raise AdjustError(f"max_quantity of {symbol} must be a non-negative int")
        # BuyCap이 크기 한도를 검사한다.
        buys[symbol] = BuyCap(max_quantity=quantity, max_amount=_decimal(item["max_amount"], "max_amount"))
    return OrderAdjust(day=day, targets_sha256=data["targets_sha256"], buys=buys, file_sha256=sha256)


def _no_float(text: str) -> object:
    raise AdjustError(f"numbers must be written as text or int, got {text}")


def _day(value: object) -> date:
    if not isinstance(value, str):
        raise AdjustError("day must be YYYY-MM-DD")
    try:
        parsed = date.fromisoformat(value)
    except ValueError:
        raise AdjustError("day must be YYYY-MM-DD") from None
    if parsed.isoformat() != value:
        raise AdjustError("day must be YYYY-MM-DD")
    return parsed


def _require_sha256(value: object, name: str = "targets_sha256") -> None:
    if not isinstance(value, str) or not _SHA256.fullmatch(value):
        raise AdjustError(f"{name} must be 64 lowercase hex digits")


def _symbol(value: object) -> str:
    if not isinstance(value, str) or not _SYMBOL.fullmatch(value):
        raise AdjustError("symbol must be 1-12 digits or capital letters")
    return value


def _decimal(value: object, name: str) -> Decimal:
    if not isinstance(value, str) or not _NUMBER.fullmatch(value):
        raise AdjustError(f"{name} must be a non-negative number written as text")
    try:
        return Decimal(value)
    except InvalidOperation:
        raise AdjustError(f"{name} must be a non-negative number written as text") from None


def _count(value: Decimal, name: str) -> int:
    if value != value.to_integral_value():
        raise AdjustError(f"{name} must be a whole number")
    return int(value)
