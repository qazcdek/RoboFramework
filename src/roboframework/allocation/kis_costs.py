"""한국투자증권 국내 주식·ETF 주문의 수수료와 세금.

@doc: knowledge/semantic/design/Allocation.md#35-kiscostmodel
"""

import enum
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field, replace
from datetime import date, datetime
from decimal import ROUND_FLOOR, Decimal
from types import MappingProxyType

from roboframework.market import AssetClass, Currency, Instrument, InstrumentInfo, require_decimal

from .costs import CostModel, TradeSide


class KrxBoard(enum.StrEnum):
    """국내 주식의 시장. 매도 세율이 시장마다 다르다.

    @doc: knowledge/semantic/design/Allocation.md#35-kiscostmodel
    """

    KOSPI = "KOSPI"
    KOSDAQ = "KOSDAQ"
    KONEX = "KONEX"


# 증권거래세법 시행령 제5조의 탄력세율과 농어촌특별세(코스피에만). 시작일부터 다음 줄의 앞날까지.
# (시작일, {시장: (거래세율, 농특세율)}). 2016-01-01 줄은 1층의 확인 구간을 위한 2019년 인하(대통령령 제29788호)
# 전의 값이다. 세금은 결제일에 매기지만 체결일로 줄을 고르는 어림이다(Allocation.md 3.5).
_RURAL = Decimal("0.0015")
_TAX_PERIODS: tuple[tuple[date, Mapping[KrxBoard, tuple[Decimal, Decimal]]], ...] = tuple(
    (
        start,
        {
            KrxBoard.KOSPI: (Decimal(kospi), _RURAL),
            KrxBoard.KOSDAQ: (Decimal(kosdaq), Decimal(0)),
            KrxBoard.KONEX: (Decimal(konex), Decimal(0)),
        },
    )
    for start, kospi, kosdaq, konex in (
        (date(2016, 1, 1), "0.0015", "0.0030", "0.0030"),
        (date(2019, 6, 3), "0.0010", "0.0025", "0.0010"),
        (date(2021, 1, 1), "0.0008", "0.0023", "0.0010"),
        (date(2023, 1, 1), "0.0005", "0.0020", "0.0010"),
        (date(2024, 1, 1), "0.0003", "0.0018", "0.0010"),
        (date(2025, 1, 1), "0", "0.0015", "0.0010"),
        (date(2026, 1, 1), "0.0005", "0.0020", "0.0010"),
    )
)
# 코스피(거래세 + 농특세)와 코스닥의 합계가 기간마다 같아야 시장을 모르는 주식을 그 합계로 잴 수 있다.
if any(sum(rates[KrxBoard.KOSPI]) != sum(rates[KrxBoard.KOSDAQ]) for _, rates in _TAX_PERIODS):
    raise AssertionError("KOSPI and KOSDAQ sell taxes must add up to the same rate")
# 뱅키스 계좌의 HTS·홈페이지·모바일 수수료(Open API 주문도 같음). 2025-10-27 기준 안내.
# @doc: knowledge/semantic/design/Allocation.md#35-kiscostmodel
BANKIS_STOCK_FEE_RATE = Decimal("0.000140527")
# @doc: knowledge/semantic/design/Allocation.md#35-kiscostmodel
BANKIS_ETF_FEE_RATE = Decimal("0.000146527")


def sell_tax_rates(board: KrxBoard, day: date) -> tuple[Decimal, Decimal]:
    """그날 그 시장 주식을 팔 때의 (증권거래세율, 농어촌특별세율).

    @doc: knowledge/semantic/design/Allocation.md#35-kiscostmodel
    """
    if not isinstance(board, KrxBoard):
        raise TypeError(f"board must be KrxBoard, got {type(board).__name__}")
    return _rates_on(day)[board]


def stock_sell_tax_rate(day: date) -> Decimal:
    """그날 코스피·코스닥 주식을 팔 때의 매도 세금 합계. 두 시장이 같다.

    @doc: knowledge/semantic/design/Allocation.md#35-kiscostmodel
    """
    return sum(_rates_on(day)[KrxBoard.KOSDAQ], Decimal(0))


def _rates_on(day: date) -> Mapping[KrxBoard, tuple[Decimal, Decimal]]:
    _require_day(day)
    found = None
    for start, rates in _TAX_PERIODS:
        if start <= day:
            found = rates
    if found is None:
        raise ValueError(f"no sell tax rate is known before {_TAX_PERIODS[0][0]}, got {day}")
    return found


def boards_from(infos: Iterable[InstrumentInfo]) -> dict[Instrument, KrxBoard]:
    """종목 정보의 거래소 이름(KOSPI, KOSDAQ, KONEX)으로 종목마다의 시장 표를 만든다.

    @doc: knowledge/semantic/design/Allocation.md#35-kiscostmodel
    """
    found = {}
    for info in infos:
        if not isinstance(info, InstrumentInfo):
            raise TypeError(f"infos must hold InstrumentInfo, got {type(info).__name__}")
        try:
            found[info.instrument] = KrxBoard(info.exchange)
        except ValueError:
            raise ValueError(
                f"{info.instrument.symbol}: unknown exchange {info.exchange!r}; expected KOSPI, KOSDAQ or KONEX"
            ) from None
    return found


@dataclass(frozen=True, kw_only=True)
class KisCostModel(CostModel):
    """한국투자증권의 수수료(원 미만 버림)와 매도 세금(시장과 날의 세율, 원 미만 버림).

    @doc: knowledge/semantic/design/Allocation.md#35-kiscostmodel
    """

    trade_day: date | None = None
    boards: Mapping[Instrument, KrxBoard] = field(default_factory=dict, repr=False, hash=False)
    stock_fee_rate: Decimal
    etf_fee_rate: Decimal

    def __post_init__(self) -> None:
        if self.trade_day is not None:
            _require_day(self.trade_day)
        if not isinstance(self.boards, Mapping):
            raise TypeError(f"boards must be a mapping, got {type(self.boards).__name__}")
        for instrument, board in self.boards.items():
            if not isinstance(instrument, Instrument) or not isinstance(board, KrxBoard):
                raise TypeError("boards must map Instrument to KrxBoard")
        object.__setattr__(self, "boards", MappingProxyType(dict(self.boards)))
        for name in ("stock_fee_rate", "etf_fee_rate"):
            rate = require_decimal(getattr(self, name), name)
            if not 0 <= rate < 1:
                raise ValueError(f"{name} must be in [0, 1), got {rate}")

    @classmethod
    def bankis(
        cls,
        *,
        trade_day: date | None = None,
        boards: Mapping[Instrument, KrxBoard] | None = None,
    ) -> "KisCostModel":
        """뱅키스 계좌의 HTS(=Open API) 수수료로 만든다.

        @doc: knowledge/semantic/design/Allocation.md#35-kiscostmodel
        """
        return cls(
            trade_day=trade_day,
            boards={} if boards is None else boards,
            stock_fee_rate=BANKIS_STOCK_FEE_RATE,
            etf_fee_rate=BANKIS_ETF_FEE_RATE,
        )

    def on(self, day: date) -> "KisCostModel":
        """체결하는 날만 바꾼 모델.

        @doc: knowledge/semantic/design/Allocation.md#35-kiscostmodel
        """
        _require_day(day)
        if day == self.trade_day:
            return self
        return replace(self, trade_day=day)

    def trade_rates(self) -> tuple[Decimal, Decimal]:
        """전략이 비용을 어림할 (사는 비율, 파는 비율). 가장 늦은 시행 기간의 세금을 쓴다.

        @doc: knowledge/semantic/design/Allocation.md#35-kiscostmodel
        """
        latest = _TAX_PERIODS[-1][0]
        return self.stock_fee_rate, self.stock_fee_rate + stock_sell_tax_rate(latest)

    def _estimate(
        self, *, side: TradeSide, instrument: Instrument, quantity: int, price: Decimal
    ) -> Decimal:
        if instrument.currency is not Currency.KRW or instrument.asset_class not in (
            AssetClass.STOCK,
            AssetClass.ETF,
        ):
            raise ValueError(f"{instrument.symbol} is not a KRW stock or ETF")
        day = self.trade_day
        if day is None:
            raise ValueError("the cost model has no trade day; call on(day) first")
        amount = quantity * price
        is_etf = instrument.asset_class is AssetClass.ETF
        cost = _floor(amount * (self.etf_fee_rate if is_etf else self.stock_fee_rate))
        # 세금은 매도에만, ETF에는 없다. 거래세와 농특세는 따로 원 미만을 버린다.
        if side is TradeSide.SELL and not is_etf:
            board = self.boards.get(instrument)
            if board is None:
                # 코스피와 코스닥의 합계가 같아 시장을 몰라도 잴 수 있다.
                cost += _floor(amount * stock_sell_tax_rate(day))
            else:
                transaction, rural = sell_tax_rates(board, day)
                cost += _floor(amount * transaction) + _floor(amount * rural)
        return cost


def _floor(value: Decimal) -> Decimal:
    return value.quantize(Decimal(1), rounding=ROUND_FLOOR)


def _require_day(day: object) -> None:
    # datetime은 date의 하위 클래스라 따로 막아야 시각이 섞이지 않는다.
    if not isinstance(day, date) or isinstance(day, datetime):
        raise TypeError(f"day must be date, got {type(day).__name__}")
