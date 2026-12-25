"""한국투자증권 비용 모델: 시장·날짜별 세율, 원 미만 버림, 매수·매도, ETF, 시장 표.

@doc: knowledge/semantic/design/Allocation.md#6-테스트
"""

from datetime import date, datetime
from decimal import Decimal

import pytest

from roboframework.allocation import (
    BANKIS_ETF_FEE_RATE,
    BANKIS_STOCK_FEE_RATE,
    KisCostModel,
    KrxBoard,
    TradeSide,
    boards_from,
    sell_tax_rates,
    stock_sell_tax_rate,
)
from roboframework.market import AssetClass, Instrument, InstrumentInfo, Market

SAMSUNG = Instrument(market=Market.KR, symbol="005930", asset_class=AssetClass.STOCK)
ECOPRO = Instrument(market=Market.KR, symbol="086520", asset_class=AssetClass.STOCK)
KONEX_STOCK = Instrument(market=Market.KR, symbol="900000", asset_class=AssetClass.STOCK)
KODEX = Instrument(market=Market.KR, symbol="069500", asset_class=AssetClass.ETF)
APPLE = Instrument(market=Market.US, symbol="AAPL", asset_class=AssetClass.STOCK)
BOARDS = {SAMSUNG: KrxBoard.KOSPI, ECOPRO: KrxBoard.KOSDAQ, KONEX_STOCK: KrxBoard.KONEX}


def _model(day: date = date(2026, 3, 2)) -> KisCostModel:
    return KisCostModel.bankis(trade_day=day, boards=BOARDS)


def _cost(model: KisCostModel, side: TradeSide, instrument: Instrument, quantity: int, price: int) -> Decimal:
    return model.estimate(side=side, instrument=instrument, quantity=quantity, price=Decimal(price))



class TestKisCostModel:
    """KisCostModel: 시장·날짜별 세율, 원 미만 버림, 매수·매도, ETF, 시장 표.

    @doc: knowledge/semantic/design/Allocation.md#35-kiscostmodel
    """

    @pytest.mark.parametrize(
        ("day", "kospi", "kosdaq"),
        [
            (date(2019, 6, 3), "0.0010", "0.0025"),
            (date(2020, 12, 31), "0.0010", "0.0025"),
            (date(2021, 1, 1), "0.0008", "0.0023"),
            (date(2022, 12, 31), "0.0008", "0.0023"),
            (date(2023, 1, 1), "0.0005", "0.0020"),
            (date(2023, 12, 31), "0.0005", "0.0020"),
            (date(2024, 1, 1), "0.0003", "0.0018"),
            (date(2025, 1, 1), "0", "0.0015"),
            (date(2025, 12, 31), "0", "0.0015"),
            (date(2026, 1, 1), "0.0005", "0.0020"),
            (date(2026, 12, 23), "0.0005", "0.0020"),
        ],
    )
    def test_sell_tax_rates_follow_the_period_and_the_market(self, day: date, kospi: str, kosdaq: str) -> None:
        assert sell_tax_rates(KrxBoard.KOSPI, day) == (Decimal(kospi), Decimal("0.0015"))
        assert sell_tax_rates(KrxBoard.KOSDAQ, day) == (Decimal(kosdaq), Decimal(0))
        assert sell_tax_rates(KrxBoard.KONEX, day) == (Decimal("0.0010"), Decimal(0))


    def test_the_rates_before_the_2019_cut_are_used_from_2016(self) -> None:
        """2019-06-03 앞(2016-01-01부터)은 코스피 0.15% + 농특세 0.15%, 코스닥과 코넥스 0.30%다."""
        for day in (date(2016, 1, 1), date(2016, 1, 4), date(2019, 6, 2)):
            assert sell_tax_rates(KrxBoard.KOSPI, day) == (Decimal("0.0015"), Decimal("0.0015"))
            assert sell_tax_rates(KrxBoard.KOSDAQ, day) == (Decimal("0.0030"), Decimal(0))
            assert sell_tax_rates(KrxBoard.KONEX, day) == (Decimal("0.0030"), Decimal(0))
            assert stock_sell_tax_rate(day) == Decimal("0.0030")
        assert sell_tax_rates(KrxBoard.KONEX, date(2019, 6, 3)) == (Decimal("0.0010"), Decimal(0))

    def test_sell_tax_rates_reject_old_days_and_wrong_types(self) -> None:
        with pytest.raises(ValueError, match="before"):
            sell_tax_rates(KrxBoard.KOSPI, date(2015, 12, 31))
        with pytest.raises(TypeError):
            sell_tax_rates("KOSPI", date(2026, 1, 2))  # type: ignore[arg-type]
        with pytest.raises(TypeError):
            sell_tax_rates(KrxBoard.KOSPI, datetime(2026, 1, 2))


    def test_a_buy_pays_only_the_fee_with_the_won_fraction_dropped(self) -> None:
        # 10 × 70,000 = 700,000원, 수수료 700,000 × 0.0140527% = 98.3689 → 98원.
        assert _cost(_model(), TradeSide.BUY, SAMSUNG, 10, 70000) == Decimal(98)
        assert _cost(_model(), TradeSide.BUY, ECOPRO, 10, 70000) == Decimal(98)
        # 작은 주문은 수수료가 1원이 안 되어 0원.
        assert _cost(_model(), TradeSide.BUY, SAMSUNG, 1, 5000) == Decimal(0)


    def test_a_kospi_sell_drops_the_fraction_of_each_part_apart(self) -> None:
        # 3 × 33,333 = 99,999원(2026년). 수수료 14.05..→14, 거래세 49.99..→49, 농특세 149.99..→149.
        assert _cost(_model(), TradeSide.SELL, SAMSUNG, 3, 33333) == Decimal(14 + 49 + 149)
        # 세금을 합쳐서 버렸다면 199.998 → 199원이라 따로 버린 값(198원)과 다르다.


    def test_sells_follow_the_market_and_the_day(self) -> None:
        amount = 1_000_000
        fee = 140  # 1,000,000 × 0.0140527% = 140.527
        cases = [
            (date(2026, 6, 1), SAMSUNG, fee + 500 + 1500),
            (date(2026, 6, 1), ECOPRO, fee + 2000),
            (date(2026, 6, 1), KONEX_STOCK, fee + 1000),
            (date(2025, 6, 2), SAMSUNG, fee + 0 + 1500),
            (date(2025, 6, 2), ECOPRO, fee + 1500),
            (date(2024, 6, 3), SAMSUNG, fee + 300 + 1500),
            (date(2024, 6, 3), ECOPRO, fee + 1800),
            (date(2022, 6, 2), SAMSUNG, fee + 800 + 1500),
            (date(2022, 6, 2), ECOPRO, fee + 2300),
        ]
        for day, instrument, expected in cases:
            assert _cost(_model(day), TradeSide.SELL, instrument, 100, amount // 100) == Decimal(expected)


    def test_an_etf_pays_its_own_fee_and_no_sell_tax(self) -> None:
        # 100 × 10,000 = 1,000,000원, ETF 수수료 0.0146527% = 146.527 → 146원. 시장 표에 없어도 된다.
        assert _cost(_model(), TradeSide.BUY, KODEX, 100, 10000) == Decimal(146)
        assert _cost(_model(), TradeSide.SELL, KODEX, 100, 10000) == Decimal(146)


    def test_bankis_rates_and_a_day_change(self) -> None:
        model = _model(date(2025, 6, 2))
        assert model.stock_fee_rate == BANKIS_STOCK_FEE_RATE == Decimal("0.000140527")
        assert model.etf_fee_rate == BANKIS_ETF_FEE_RATE == Decimal("0.000146527")
        moved = model.on(date(2026, 6, 1))
        assert moved.trade_day == date(2026, 6, 1)
        assert model.trade_day == date(2025, 6, 2)
        assert _cost(moved, TradeSide.SELL, SAMSUNG, 100, 10000) == Decimal(140 + 500 + 1500)


    def test_custom_fee_rates_have_no_default_and_are_checked(self) -> None:
        model = KisCostModel(
            trade_day=date(2026, 1, 2), boards=BOARDS, stock_fee_rate=Decimal("0.00147"), etf_fee_rate=Decimal(0)
        )
        assert _cost(model, TradeSide.BUY, SAMSUNG, 1, 99999) == Decimal(146)  # 146.99853 → 146
        with pytest.raises(TypeError):
            KisCostModel(trade_day=date(2026, 1, 2), boards=BOARDS)  # type: ignore[call-arg]
        for bad in (Decimal(-1), Decimal(1)):
            with pytest.raises(ValueError):
                KisCostModel(trade_day=date(2026, 1, 2), boards=BOARDS, stock_fee_rate=bad, etf_fee_rate=Decimal(0))
        with pytest.raises(TypeError):
            KisCostModel(trade_day=date(2026, 1, 2), boards=BOARDS, stock_fee_rate=0.001, etf_fee_rate=Decimal(0))  # type: ignore[arg-type]


    def test_bad_inputs_are_refused(self) -> None:
        with pytest.raises(ValueError, match="no trade day"):
            _cost(KisCostModel.bankis(), TradeSide.BUY, SAMSUNG, 1, 1000)
        with pytest.raises(TypeError):
            KisCostModel.bankis().on(datetime(2026, 1, 2))  # type: ignore[arg-type]
        with pytest.raises(ValueError, match="KRW"):
            _cost(_model(), TradeSide.BUY, APPLE, 1, 100)
        with pytest.raises(ValueError, match="before"):
            _cost(_model(date(2015, 12, 30)), TradeSide.SELL, SAMSUNG, 1, 1000)
        with pytest.raises(TypeError):
            KisCostModel.bankis(trade_day=datetime(2026, 1, 2), boards=BOARDS)  # type: ignore[arg-type]
        with pytest.raises(TypeError):
            KisCostModel.bankis(trade_day=date(2026, 1, 2), boards={SAMSUNG: "KOSPI"})  # type: ignore[dict-item]


    def test_the_boards_are_copied_and_read_only(self) -> None:
        boards = dict(BOARDS)
        model = KisCostModel.bankis(trade_day=date(2026, 1, 2), boards=boards)
        boards.pop(SAMSUNG)
        assert model.boards[SAMSUNG] is KrxBoard.KOSPI
        with pytest.raises(TypeError):
            model.boards[SAMSUNG] = KrxBoard.KOSDAQ  # type: ignore[index]


    def test_boards_from_reads_the_exchange_of_instrument_infos(self) -> None:
        infos = [
            InstrumentInfo(instrument=SAMSUNG, name="삼성전자", exchange="KOSPI"),
            InstrumentInfo(instrument=ECOPRO, name="에코프로", exchange="KOSDAQ"),
            InstrumentInfo(instrument=KONEX_STOCK, name="코넥스", exchange="KONEX"),
        ]
        assert boards_from(infos) == BOARDS
        with pytest.raises(ValueError, match="unknown exchange"):
            boards_from([InstrumentInfo(instrument=SAMSUNG, name="삼성전자")])
        with pytest.raises(ValueError, match="unknown exchange"):
            boards_from([InstrumentInfo(instrument=SAMSUNG, name="삼성전자", exchange="NYSE")])
        with pytest.raises(TypeError):
            boards_from([SAMSUNG])  # type: ignore[list-item]

    def test_the_two_markets_add_up_to_the_same_tax_every_period(self) -> None:
        for day in (date(2019, 6, 3), date(2022, 1, 3), date(2023, 6, 1), date(2024, 6, 3), date(2025, 6, 2), date(2026, 6, 1)):
            assert sum(sell_tax_rates(KrxBoard.KOSPI, day)) == sum(sell_tax_rates(KrxBoard.KOSDAQ, day))
            assert stock_sell_tax_rate(day) == sum(sell_tax_rates(KrxBoard.KOSDAQ, day))

    def test_a_stock_without_a_market_pays_the_kospi_kosdaq_total_at_once(self) -> None:
        unknown = Instrument(market=Market.KR, symbol="000999", asset_class=AssetClass.STOCK)
        model = KisCostModel.bankis(trade_day=date(2026, 6, 1))
        # 99,999원: 수수료 14원 + 합계 0.20%의 199.998 → 199원. 코스피로 따로 버리면 198원이다.
        assert _cost(model, TradeSide.SELL, unknown, 3, 33333) == Decimal(14 + 199)
        assert _cost(model, TradeSide.SELL, unknown, 100, 10000) == Decimal(140 + 2000)
        assert _cost(model.on(date(2025, 6, 2)), TradeSide.SELL, unknown, 100, 10000) == Decimal(140 + 1500)
        assert _cost(model, TradeSide.BUY, unknown, 100, 10000) == Decimal(140)

    def test_trade_rates_use_the_latest_period(self) -> None:
        for day in (None, date(2025, 6, 2)):
            model = KisCostModel.bankis(trade_day=day)
            assert model.trade_rates() == (Decimal("0.000140527"), Decimal("0.002140527"))

    def test_on_keeps_the_same_model_for_the_same_day(self) -> None:
        model = _model(date(2026, 1, 2))
        assert model.on(date(2026, 1, 2)) is model
        assert hash(KisCostModel.bankis()) == hash(KisCostModel.bankis())
        assert KisCostModel.bankis() == KisCostModel.bankis(boards={})
        assert KisCostModel.bankis() != KisCostModel.bankis(boards=BOARDS)
