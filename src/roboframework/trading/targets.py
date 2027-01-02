"""연구 쪽이 낸 그날의 목표 파일 읽기.

@doc: knowledge/semantic/design/EngineTrading.md#93-목표-파일
"""

import hashlib
import json
import re
from dataclasses import dataclass
from datetime import date, datetime, time
from decimal import Decimal, InvalidOperation
from pathlib import Path
from zoneinfo import ZoneInfo

from roboframework.broker import AccountMode
from roboframework.market import AssetClass, Currency, Instrument, Market
from roboframework.models import TargetWeights
from roboframework.trading.prices import MarketView

_FORMAT = "roboframework.daily-targets"
_SYMBOL = re.compile(r"[0-9A-Z]{6}")
_MAX_REVIEW_STOCKS = 10_000
# @doc: knowledge/semantic/design/EngineTrading.md#93-목표-파일
SUM_TOLERANCE = Decimal("0.0001")
# 결정하는 날의 장 마감 시각을 목표의 기준 시각으로 쓴다.
_CLOSE_TIME = time(15, 30)
_SEOUL = ZoneInfo("Asia/Seoul")


class TargetsError(ValueError):
    """목표 파일을 읽을 수 없거나 모양·값이 틀렸다.

    @doc: knowledge/semantic/design/EngineTrading.md#93-목표-파일
    """


@dataclass(frozen=True, slots=True, kw_only=True)
class HoldingsReview:
    """기준 종가일에 확인한 모의 보유와 그중 예측 자료가 부족한 코드.

    @doc: knowledge/semantic/design/EngineTrading.md#93-목표-파일
    """

    known: frozenset[str]
    review: frozenset[str]

    def check_weights(self, weights: TargetWeights) -> None:
        """검토 대상 주식이 비중에 있으면 주문에 쓰기 전에 거절한다.

        @doc: knowledge/semantic/design/EngineTrading.md#93-목표-파일
        """
        if any(
            instrument.market is Market.KR and instrument.asset_class is AssetClass.STOCK
            and instrument.symbol in self.review
            for instrument in weights.weights
        ):
            raise TargetsError("a review holding must not appear in target weights")


def _share(value: object, name: str) -> Decimal:
    # JSON 실수는 이진 부동소수라 받지 않는다.
    if not isinstance(value, str):
        raise TargetsError(f"{name} must be a number written as a string, got {type(value).__name__}")
    try:
        share = Decimal(value)
    except InvalidOperation:
        raise TargetsError(f"{name} is not a number: {value!r}") from None
    if not share.is_finite() or share < 0:
        raise TargetsError(f"{name} must be a finite number at least 0, got {value!r}")
    return share


def _day(value: object, name: str) -> date:
    if not isinstance(value, str):
        raise TargetsError(f"{name} must be a YYYY-MM-DD date")
    try:
        return date.fromisoformat(value)
    except ValueError:
        raise TargetsError(f"{name} must be a YYYY-MM-DD date, got {value!r}") from None


def _account(document: dict) -> AccountMode | None:
    if "account" not in document:
        return None
    try:
        return AccountMode(document["account"])
    except ValueError:
        raise TargetsError(f"account must be paper or live, got {document['account']!r}") from None


def _review_symbols(value: object, name: str) -> frozenset[str]:
    if (not isinstance(value, list) or len(value) > _MAX_REVIEW_STOCKS
            or any(not isinstance(symbol, str) or _SYMBOL.fullmatch(symbol) is None for symbol in value)):
        raise TargetsError(f"holdings_review.{name} must be a list of stock symbols")
    symbols = frozenset(value)
    if len(symbols) != len(value):
        raise TargetsError(f"holdings_review.{name} has duplicate symbols")
    return symbols


def validate_target_header(document: object) -> tuple[AccountMode | None, HoldingsReview | None]:
    """목표의 판과 계좌 및 그 판의 보유 검토 자료를 확인한다.

    @doc: knowledge/semantic/design/EngineTrading.md#93-목표-파일
    """
    if not isinstance(document, dict):
        raise TargetsError("targets must be a JSON object")
    version = document.get("format_version")
    if document.get("format") != _FORMAT or type(version) is not int or version not in (1, 2):
        raise TargetsError(f"targets format must be {_FORMAT} version 1 or 2")
    account = _account(document)
    if version == 1:
        if "holdings_review" in document:
            raise TargetsError("holdings_review requires targets version 2")
        return account, None
    if account is not AccountMode.PAPER:
        raise TargetsError("targets version 2 requires the paper account")
    raw = document.get("holdings_review")
    if not isinstance(raw, dict) or raw.keys() != {"known", "review"}:
        raise TargetsError("targets version 2 requires holdings_review with known and review lists")
    known = _review_symbols(raw["known"], "known")
    review = _review_symbols(raw["review"], "review")
    if not review <= known:
        raise TargetsError("holdings_review.review must be a subset of known")
    target = document.get("target")
    rows = target.get("weights") if isinstance(target, dict) else None
    if isinstance(rows, list) and any(
        isinstance(row, dict) and row.get("market") == Market.KR.value and row.get("asset_class") == AssetClass.STOCK.value
        and isinstance(symbol := row.get("symbol"), str) and symbol in review
        for row in rows
    ):
        raise TargetsError("a review holding must not appear in target weights")
    return account, HoldingsReview(known=known, review=review)


def _instrument(item: object, market: MarketView) -> tuple[Instrument, Decimal]:
    if not isinstance(item, dict):
        raise TargetsError("each target weight must be an object")
    missing = {"market", "asset_class", "symbol", "weight"} - set(item)
    if missing:
        raise TargetsError(f"target weight lacks {', '.join(sorted(missing))}")
    symbol = item["symbol"]
    if not isinstance(symbol, str):
        raise TargetsError("symbol must be a string")
    if item["market"] != Market.KR.value:
        raise TargetsError(f"symbol {symbol}: only market KR is traded, got {item['market']!r}")
    try:
        asset_class = AssetClass(item["asset_class"])
    except ValueError:
        raise TargetsError(f"symbol {symbol}: unknown asset_class {item['asset_class']!r}") from None
    stored = market.instruments.get(symbol)
    if stored is None:
        raise TargetsError(f"symbol {symbol} is not in the stored daily bars")
    if stored.asset_class is not asset_class:
        raise TargetsError(
            f"symbol {symbol} is {asset_class.value} in targets but {stored.asset_class.value} in daily bars"
        )
    return stored, _share(item["weight"], f"weight of {symbol}")


@dataclass(frozen=True, slots=True, kw_only=True)
class TargetFile:
    """읽은 목표 파일: 목표 비중, 시도 번호, 파일에 적힌 현금 비중, 파일에 적힌 계좌(칸이 없으면 None), 읽은 파일 전체의 SHA-256.

    @doc: knowledge/semantic/design/EngineTrading.md#93-목표-파일
    """

    target: TargetWeights
    attempt: int | None
    cash: Decimal
    account: AccountMode | None = None
    sha256: str | None = None
    holdings_review: HoldingsReview | None = None

    def is_for(self, account: AccountMode) -> bool:
        """그 계좌의 목표면 참. 칸이 없는 파일은 모의의 것이다.

        @doc: knowledge/semantic/design/EngineTrading.md#81-정한-계좌
        """
        return (self.account or AccountMode.PAPER) is account


def load_targets(path: Path, market: MarketView, *, day: date) -> TargetWeights:
    """그날의 목표 파일을 TargetWeights로 읽는다.

    @doc: knowledge/semantic/design/EngineTrading.md#93-목표-파일
    """
    found = load_target_file(path, market, day=day)
    if found.holdings_review is not None:
        raise TargetsError("targets version 2 requires the full target file")
    return found.target


def load_target_file(path: Path, market: MarketView, *, day: date) -> TargetFile:
    """그날의 목표 파일을 읽는다.

    @doc: knowledge/semantic/design/EngineTrading.md#93-목표-파일
    """
    try:
        content = Path(path).read_bytes()
        document = json.loads(content.decode("utf-8"))
    except (OSError, UnicodeDecodeError) as error:
        raise TargetsError(f"cannot read targets {path}: {type(error).__name__}") from None
    except json.JSONDecodeError:
        raise TargetsError(f"targets {path} is not JSON") from None
    except RecursionError:
        raise TargetsError(f"targets {path} is nested too deeply") from None
    account, holdings_review = validate_target_header(document)
    target_day = _day(document.get("day"), "day")
    if target_day != day:
        raise TargetsError(f"targets are for {target_day}, not for {day}")
    close_day = _day(document.get("close_day"), "close_day")
    target = document.get("target")
    if not isinstance(target, dict) or not isinstance(target.get("weights"), list) or "cash" not in target:
        raise TargetsError("target must be an object with a weights list and cash")
    weights: dict[Instrument, Decimal] = {}
    for item in target["weights"]:
        instrument, weight = _instrument(item, market)
        if instrument in weights:
            raise TargetsError(f"symbol {instrument.symbol} appears twice")
        weights[instrument] = weight
    cash = _share(target["cash"], "cash weight")
    total = sum(weights.values(), cash)
    if abs(total - 1) > SUM_TOLERANCE:
        raise TargetsError(f"sum of weights and cash must be 1 within {SUM_TOLERANCE}, got {total}")
    try:
        target_weights = TargetWeights(
            as_of=datetime.combine(close_day, _CLOSE_TIME, tzinfo=_SEOUL),
            weights=weights,
            cash={Currency.KRW: cash + (1 - total)},
        )
    except (TypeError, ValueError) as error:
        raise TargetsError(f"targets are not valid: {error}") from None
    attempt = document.get("attempt")
    if isinstance(attempt, bool) or not isinstance(attempt, int):
        attempt = None
    return TargetFile(
        target=target_weights,
        attempt=attempt,
        cash=cash,
        account=account,
        sha256=hashlib.sha256(content).hexdigest(),
        holdings_review=holdings_review,
    )
