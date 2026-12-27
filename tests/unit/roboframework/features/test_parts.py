"""부품의 설정값, 목록, 기본 제공 부품, 종목의 지난 자료 테스트.

@doc: knowledge/semantic/design/Features.md#8-통계량과-예측-대상을-바꾸고-더하기
"""

from collections.abc import Callable
from datetime import date, timedelta
from decimal import Decimal
from fractions import Fraction
from types import SimpleNamespace

import pytest

from roboframework.features import (
    Column,
    ColumnScope,
    DailySeries,
    FeatureDay,
    ParameterSpec,
    PartChoice,
    PartKind,
    StockHistory,
    find_part,
    register_part,
)
from roboframework.features.formula_text import parse_formula
from roboframework.features.history import StockTrack
from roboframework.features.market_track import MarketTrack
from roboframework.features.series import AlignedSeries, Calendar


class TestParameters:
    """설정값을 하나로 맞추기.

    @doc: knowledge/semantic/design/Features.md#81-통계량
    """

    def test_same_meaning_becomes_same_value(self) -> None:
        whole = ParameterSpec(type=int).normalize(126.0, "days")
        assert (whole, type(whole)) == (126, int)
        real = ParameterSpec(type=float).normalize(1, "rate")
        assert (real, type(real)) == (1.0, float)
        assert str(ParameterSpec(type=float).normalize(-0.0, "rate")) == "0.0"

    @pytest.mark.parametrize(
        ("spec", "value"),
        [
            (ParameterSpec(type=int), 126.5),
            (ParameterSpec(type=int), True),
            (ParameterSpec(type=int), "126"),
            (ParameterSpec(type=int, minimum=1), 0),
            (ParameterSpec(type=int, maximum=5), 6),
            (ParameterSpec(type=float), float("nan")),
            (ParameterSpec(type=float), float("inf")),
            (ParameterSpec(type=float), 10**400),
            (ParameterSpec(type=bool), 1),
            (ParameterSpec(type=str, choices=("a",)), "b"),
            (ParameterSpec(type=str, choices=("a",)), None),
        ],
    )
    def test_rejects_wrong_values(self, spec: ParameterSpec, value: object) -> None:
        with pytest.raises(ValueError, match="value"):
            spec.normalize(value, "value")

    @pytest.mark.parametrize(
        "params",
        [
            {"days": 126},
            {"days": 126, "skip_days": 21, "extra": 1},
            {"days": 21, "skip_days": 21},
            [126, 21],
        ],
    )
    def test_rejects_wrong_sets(self, params: object) -> None:
        with pytest.raises(ValueError, match="momentum"):
            find_part(PartKind.FEATURE, "momentum").normalize(params)

    def test_params_are_read_only(self) -> None:
        choice = PartChoice("volatility", {"days": 60}).normalized(PartKind.FEATURE)
        with pytest.raises(TypeError):
            choice.params["days"] = 1  # type: ignore[index]


class TestCatalog:
    """부품 목록.

    @doc: knowledge/semantic/design/Features.md#81-통계량
    """

    def test_kinds_are_separate(self) -> None:
        with pytest.raises(ValueError, match="unknown target"):
            find_part(PartKind.TARGET, "momentum")

    def test_rejects_repeated_name(self) -> None:
        with pytest.raises(ValueError, match="already"):
            register_part(find_part(PartKind.FEATURE, "momentum"))
        with pytest.raises(TypeError):
            register_part("momentum")  # type: ignore[arg-type]


class TestStockHistory:
    """StockHistory: 부품이 받는 지난 자료.

    @doc: knowledge/semantic/design/Features.md#81-통계량
    """

    @staticmethod
    def _history(
        days: list[date], series: DailySeries, position: int, window: int
    ) -> StockHistory:
        return StockHistory(StockTrack(AlignedSeries(Calendar(days), series)), position, window)

    def test_values_are_adjusted_and_end_today(
        self, trading_days: list[date], make_series: Callable[..., DailySeries]
    ) -> None:
        series = make_series([100, 120, None, 80, 999], factors={3: Fraction(2)})
        history = self._history(trading_days, series, 3, 5)
        assert history.closes == pytest.approx((None, 100 / 160, 120 / 160, None, 1.0))
        assert history.trading_values == (0.0, 100_000.0, 120_000.0, 0.0, 80_000.0)

    def test_never_looks_outside(
        self, trading_days: list[date], make_series: Callable[..., DailySeries]
    ) -> None:
        series = make_series(list(range(100, 200)))
        history = self._history(trading_days, series, 60, 31)
        assert history.return_between(10, 0) == pytest.approx(160 / 150 - 1)
        with pytest.raises(ValueError, match="too short"):
            history.return_between(11, 0)
        with pytest.raises(ValueError, match="too short"):
            history.daily_returns(11)
        with pytest.raises(ValueError, match="days ago"):
            history.return_between(0, -1)


class _Ahead(int):
    """빼면 도리어 앞날을 가리키는 수."""

    def __rsub__(self, other: int) -> int:
        return other + 1

    def __add__(self, other: int) -> int:
        return 0


class TestRealNumbersOnly:
    """날 수는 진짜 int, 식은 진짜 Formula만 받는다.

    @doc: knowledge/semantic/design/Features.md#81-통계량
    """

    @pytest.mark.parametrize(
        "ask",
        [
            lambda history: history.return_between(_Ahead(5), 0),
            lambda history: history.return_between(5, _Ahead(0)),
            lambda history: history.return_between(5, False),
            lambda history: history.daily_returns(_Ahead(5)),
            lambda history: history.evaluate(SimpleNamespace(window=1)),
            lambda history: history.evaluate_path(SimpleNamespace(window=1), 5),
            lambda history: history.evaluate_path(parse_formula("returns"), _Ahead(5)),
            lambda history: history.market.equal_weight_returns(_Ahead(5)),
            lambda history: history.market.index_returns("KOSPI", _Ahead(5)),
            lambda history: history.market.dispersion(_Ahead(5)),
            lambda history: history.market.limit_balance(_Ahead(5)),
            lambda history: history.market.share_above_average(_Ahead(5)),
            lambda history: history.market.average_correlation(_Ahead(5)),
            lambda history: history.market.turnover_change(_Ahead(5), 20),
            lambda history: history.market.turnover_change(5, _Ahead(20)),
        ],
    )
    def test_refuses(self, ask: Callable[[StockHistory], object]) -> None:
        days = [date(2024, 1, 1) + timedelta(days=offset) for offset in range(100)]
        series = DailySeries(
            days=days,
            closes=[Decimal(100)] * 100,
            volumes=[Decimal(1)] * 100,
            share_factors=[Fraction(1)] * 100,
        )
        track = StockTrack(AlignedSeries(Calendar(days), series))
        MarketTrack([track], indexes={"KOSPI": [100.0] * 100})
        with pytest.raises(TypeError, match="must be"):
            ask(StockHistory(track, 95, 90))
        with pytest.raises(TypeError, match="must be int"):
            StockHistory(track, 95, _Ahead(90))


class TestTargets:
    """기본 제공 예측 대상.

    @doc: knowledge/semantic/design/Features.md#83-예측-대상
    """

    def test_labels(self) -> None:
        day = FeatureDay(
            columns=(Column("a", ColumnScope.STOCK),),
            stock_rows=((1.0,), (2.0,)),
            universe_values=(),
        )
        plain = find_part(PartKind.TARGET, "forward_return")
        excess = find_part(PartKind.TARGET, "forward_excess_return")
        params = {"horizon_days": 5}
        assert plain.label((0.1, 0.3), day, params) == (0.1, 0.3)
        assert plain.to_returns((0.1, 0.3), day, params) == (0.1, 0.3)
        assert excess.label((0.1, 0.3), day, params) == pytest.approx([-0.1, 0.1])
        assert plain.is_tradable
        assert not excess.is_tradable
        with pytest.raises(NotImplementedError):
            excess.to_returns((0.1, 0.3), day, params)
