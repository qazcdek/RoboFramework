"""전환기(1~3개월)에 기존 모델과 새 모델의 목표 비중을 반반(기본 50:50)으로 합산하는 순수 함수들.

우열 비교 목적이 아니라 실전 교체 충격을 절반으로 줄이고 분산 효과를 얻기 위한 수단이다(E3278, S85).
계좌는 paper와 live 둘로 유지하고, 정수 주식 배분(`allocate`) 앞에서 비중을 합산한다.

@doc: knowledge/semantic/design/EngineLive.md#77-전환기-반반5050-비중-합산
"""

from dataclasses import dataclass
from datetime import date, datetime, time
from decimal import ROUND_DOWN, Decimal, InvalidOperation
from typing import Any
from zoneinfo import ZoneInfo

from roboframework.market import AssetClass, Currency, Instrument, Market, require_decimal
from roboframework.models import TargetWeights

# 목표 JSON과 같은 소수점 아래 12자리 내림 단위.
_WEIGHT_STEP = Decimal("0.000000000001")
_TARGETS_FORMAT = "roboframework.daily-targets"
_CLOSE_TIME = time(15, 30)
_SEOUL = ZoneInfo("Asia/Seoul")
# 1~3개월 전환기의 최대 길이(일).
MAX_TRANSITION_DAYS = 93
# 반반 분산 시 정수 주식 내림 왜곡이 커질 수 있다고 알리는 기준 총자산(원).
# @doc: knowledge/semantic/design/EngineLive.md#77-전환기-반반5050-비중-합산
SMALL_ACCOUNT_WARNING_WON = Decimal(20_000_000)


@dataclass(frozen=True, slots=True, kw_only=True)
class TransitionWindow:
    """전환기 설정: 시작일, 종료일(최대 93일), 새 모델 비중 `new_share`(0과 1 사이).

    기간이 끝나도 저절로 100% 전환하거나 되돌리지 않고 사람이 결정한다.

    @doc: knowledge/semantic/design/EngineLive.md#77-전환기-반반5050-비중-합산
    """

    start_day: date
    until_day: date
    new_share: Decimal = Decimal("0.5")

    def __post_init__(self) -> None:
        if type(self.start_day) is not date or type(self.until_day) is not date:
            raise TypeError("start_day and until_day must be date objects")
        span = (self.until_day - self.start_day).days
        if not 0 <= span <= MAX_TRANSITION_DAYS:
            raise ValueError(f"transition window must be 0..{MAX_TRANSITION_DAYS} days, got {span}")
        share = require_decimal(self.new_share, "new_share")
        if not Decimal(0) < share < Decimal(1):
            raise ValueError(f"new_share must be strictly between 0 and 1, got {share}")
        object.__setattr__(self, "new_share", share)

    @property
    def old_share(self) -> Decimal:
        """기존 모델 비중(`1 - new_share`)."""
        return Decimal(1) - self.new_share

    def is_active(self, day: date) -> bool:
        """day가 전환기 안인지."""
        return self.start_day <= day <= self.until_day


def small_account_warning(account_value_won: Decimal) -> str | None:
    """소액 계좌에서 반반 분산 시 정수 주식 내림 왜곡이 커질 수 있다는 경고. 막지는 않는다.

    @doc: knowledge/semantic/design/EngineLive.md#77-전환기-반반5050-비중-합산
    """
    value = require_decimal(account_value_won, "account_value_won")
    if value < 0:
        raise ValueError(f"account_value_won must be non-negative, got {value}")
    if value < SMALL_ACCOUNT_WARNING_WON:
        return (
            f"계좌 총자산({value:,}원)이 {SMALL_ACCOUNT_WARNING_WON:,}원 미만이라 "
            "반반 분산 시 정수 주식 내림 왜곡과 잔여 현금이 커질 수 있습니다"
        )
    return None


def canceled_share(
    current: TargetWeights,
    old: TargetWeights,
    new: TargetWeights,
    *,
    new_share: Decimal = Decimal("0.5"),
) -> Decimal:
    """현재 비중에서 기존·새 모델을 따로 옮길 때와 합산해 옮길 때 줄어드는 편도 회전 비중 합.

    @doc: knowledge/semantic/design/EngineLive.md#77-전환기-반반5050-비중-합산
    """
    share = require_decimal(new_share, "new_share")
    if not Decimal(0) < share < Decimal(1):
        raise ValueError(f"new_share must be strictly between 0 and 1, got {share}")
    old_share = Decimal(1) - share
    blended = blend_weights(old, new, new_share=share)
    instruments = set(current.weights) | set(old.weights) | set(new.weights)
    separate = sum(
        (
            old_share * abs(old.weights.get(item, Decimal(0)) - current.weights.get(item, Decimal(0)))
            + share * abs(new.weights.get(item, Decimal(0)) - current.weights.get(item, Decimal(0)))
            for item in instruments
        ),
        Decimal(0),
    )
    combined = sum(
        (abs(blended.weights.get(item, Decimal(0)) - current.weights.get(item, Decimal(0))) for item in instruments),
        Decimal(0),
    )
    return max(Decimal(0), separate - combined)


def blend_weights(
    old: TargetWeights,
    new: TargetWeights,
    *,
    new_share: Decimal = Decimal("0.5"),
    cash_currency: Currency = Currency.KRW,
) -> TargetWeights:
    """기존 모델과 새 모델의 목표 비중을 합산한다.

    종목 비중은 소수점 아래 12자리에서 내림하고, 남는 몫을 기준 통화 현금에 더해 합을 정확히 1로 맞춘다.

    @doc: knowledge/semantic/design/EngineLive.md#77-전환기-반반5050-비중-합산
    """
    if old.as_of != new.as_of:
        raise ValueError(f"as_of must match: {old.as_of.isoformat()} != {new.as_of.isoformat()}")
    share = require_decimal(new_share, "new_share")
    if not Decimal(0) < share < Decimal(1):
        raise ValueError(f"new_share must be strictly between 0 and 1, got {share}")
    old_share = Decimal(1) - share

    instruments = sorted(set(old.weights) | set(new.weights), key=lambda item: (item.market.value, item.symbol))
    weights: dict[Instrument, Decimal] = {}
    for instrument in instruments:
        raw = old_share * old.weights.get(instrument, Decimal(0)) + share * new.weights.get(instrument, Decimal(0))
        floored = raw.quantize(_WEIGHT_STEP, rounding=ROUND_DOWN)
        if floored > 0:
            weights[instrument] = floored

    other_currencies = sorted((set(old.cash) | set(new.cash)) - {cash_currency}, key=lambda item: item.value)
    cash: dict[Currency, Decimal] = {}
    for currency in other_currencies:
        raw_cash = old_share * old.cash.get(currency, Decimal(0)) + share * new.cash.get(currency, Decimal(0))
        floored_cash = raw_cash.quantize(_WEIGHT_STEP, rounding=ROUND_DOWN)
        if floored_cash > 0:
            cash[currency] = floored_cash

    residual = Decimal(1) - sum((*weights.values(), *cash.values()), Decimal(0))
    if residual < 0:
        raise ValueError(f"blended weights exceed 1 by {-residual}")
    if residual > 0 or not cash:
        cash[cash_currency] = residual
    return TargetWeights(as_of=old.as_of, weights=weights, cash=cash)


def _doc_weights(document: dict[str, Any], label: str) -> tuple[str | None, date, date, TargetWeights]:
    if document.get("format") != _TARGETS_FORMAT or type(document.get("format_version")) is not int or document["format_version"] != 1:
        raise ValueError(f"{label} target must be {_TARGETS_FORMAT} version 1")
    account = document.get("account")
    if account is not None and account not in ("paper", "live"):
        raise ValueError(f"{label} account must be paper or live, got {account!r}")
    day = date.fromisoformat(str(document["day"]))
    close_day = date.fromisoformat(str(document["close_day"]))
    target = document.get("target")
    if not isinstance(target, dict) or not isinstance(target.get("weights"), list) or "cash" not in target:
        raise ValueError(f"{label} target must contain weights list and cash")
    weights: dict[Instrument, Decimal] = {}
    for row in target["weights"]:
        if not isinstance(row, dict):
            raise ValueError(f"{label} weight row must be an object")
        if row.get("market") != Market.KR.value:
            raise ValueError(f"{label} only supports market KR, got {row.get('market')!r}")
        instrument = Instrument(
            market=Market.KR,
            symbol=str(row["symbol"]),
            asset_class=AssetClass(str(row["asset_class"])),
        )
        raw_weight = row.get("weight")
        if not isinstance(raw_weight, str):
            raise ValueError(f"{label} weight for {instrument.symbol} must be a string")
        try:
            weight = Decimal(raw_weight)
        except InvalidOperation:
            raise ValueError(f"{label} invalid weight for {instrument.symbol}: {raw_weight!r}") from None
        if instrument in weights:
            raise ValueError(f"{label} duplicate symbol {instrument.symbol}")
        weights[instrument] = weight
    raw_cash = target["cash"]
    if not isinstance(raw_cash, str):
        raise ValueError(f"{label} cash must be a string")
    try:
        cash = Decimal(raw_cash)
    except InvalidOperation:
        raise ValueError(f"{label} invalid cash: {raw_cash!r}") from None
    as_of = datetime.combine(close_day, _CLOSE_TIME, tzinfo=_SEOUL)
    return account, day, close_day, TargetWeights(as_of=as_of, weights=weights, cash={Currency.KRW: cash})


def blend_target_documents(
    old_doc: dict[str, Any],
    new_doc: dict[str, Any],
    *,
    window: TransitionWindow,
    old_sha256: str | None = None,
    new_sha256: str | None = None,
) -> dict[str, Any]:
    """두 `roboframework.daily-targets`(v1) 문서를 전환기 비율로 합산한 목표 문서를 돌려준다.

    기간 밖의 날짜, 다른 계좌, 다른 기준일이면 `ValueError`를 낸다.

    @doc: knowledge/semantic/design/EngineLive.md#77-전환기-반반5050-비중-합산
    @doc: knowledge/semantic/design/Deploy.md#1378-전환기-반반-합산-목표-만들기켤-때만
    """
    old_account, old_day, old_close, old_tw = _doc_weights(old_doc, "old")
    new_account, new_day, new_close, new_tw = _doc_weights(new_doc, "new")
    if old_account != new_account:
        raise ValueError(f"account mismatch: {old_account!r} != {new_account!r}")
    if old_day != new_day or old_close != new_close:
        raise ValueError(f"day/close_day mismatch: ({old_day}, {old_close}) != ({new_day}, {new_close})")
    if not window.is_active(old_day):
        raise ValueError(f"target day {old_day} is outside transition window {window.start_day}..{window.until_day}")
    blended = blend_weights(old_tw, new_tw, new_share=window.new_share)
    rows = [
        {
            "market": instrument.market.value,
            "asset_class": instrument.asset_class.value,
            "symbol": instrument.symbol,
            "weight": f"{weight:.12f}",
        }
        for instrument, weight in sorted(blended.weights.items(), key=lambda item: (item[0].market.value, item[0].symbol))
    ]
    cash = blended.cash.get(Currency.KRW, Decimal(0))
    document: dict[str, Any] = {
        "format": _TARGETS_FORMAT,
        "format_version": 1,
        "day": old_day.isoformat(),
        "close_day": old_close.isoformat(),
        "target": {"weights": rows, "cash": f"{cash:.12f}"},
        "transition": {
            "start_day": window.start_day.isoformat(),
            "until_day": window.until_day.isoformat(),
            "new_share": str(window.new_share),
            "old_share": str(window.old_share),
            "old_file_sha256": old_sha256,
            "new_file_sha256": new_sha256,
        },
    }
    if old_account is not None:
        document["account"] = old_account
    return document
