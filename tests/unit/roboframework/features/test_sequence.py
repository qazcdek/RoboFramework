"""여러 날의 흐름을 담는 값과 흐름 통계량 테스트.

@doc: knowledge/semantic/design/Features.md#87-여러-날의-흐름
"""

import math
import random
from array import array
from collections.abc import Callable
from datetime import date
from decimal import Decimal
from fractions import Fraction
from typing import Any

import pytest

from roboframework.features import (
    DailySeries,
    FloatSequence,
    PartChoice,
    PartKind,
    SequenceFeature,
    StockHistory,
    compute_selected_features,
    find_part,
    parse_formula,
)
from roboframework.features.history import StockTrack
from roboframework.features.market_track import MarketTrack
from roboframework.features.series import AlignedSeries, Calendar
from roboframework.market import Instrument

type Compute = Callable[[str, DailySeries, int], list[float] | None]


class TestFloatSequence:
    """FloatSequence: 바꿀 수 없는 단정밀도 묶음.

    @doc: knowledge/semantic/design/Features.md#87-여러-날의-흐름
    """

    def test_reads_like_a_tuple(self) -> None:
        values = FloatSequence([0.5, 1, -2.25])
        assert list(values) == [0.5, 1.0, -2.25]
        assert (len(values), values[-1], values[:2]) == (3, -2.25, (0.5, 1.0))
        assert values == FloatSequence((0.5, 1.0, -2.25))
        assert hash(values) == hash(FloatSequence((0.5, 1.0, -2.25)))
        assert values != FloatSequence([0.5, 1.0])
        assert len(values.to_bytes()) == 12
        with pytest.raises(TypeError):
            values[0] = 1.0  # type: ignore[index]

    def test_parts_share_their_values(self) -> None:
        shared = array("f", [9.0, 1.0, 2.0, 3.0, math.nan])
        part = FloatSequence.part_of(shared, 1, 3)
        assert part == FloatSequence([1, 2, 3])
        assert hash(part) == hash(FloatSequence([1, 2, 3]))
        assert (list(part), part[-1], part[1:], len(part)) == ([1, 2, 3], 3, (2, 3), 3)
        assert part.to_bytes() == shared[1:4].tobytes()
        with pytest.raises(IndexError):
            part[3]
        for first, length in ((3, 2), (4, 2), (-1, 2), (0, 0)):
            with pytest.raises(ValueError):
                FloatSequence.part_of(shared, first, length)
        with pytest.raises(ValueError):
            FloatSequence.part_of(array("d", [1.0]), 0, 1)

    @pytest.mark.parametrize("values", [[], [1.0, float("nan")], [float("inf")], [1e300]])
    def test_rejects_values_that_cannot_be_used(self, values: list[float]) -> None:
        with pytest.raises((ValueError, OverflowError)):
            FloatSequence(values)


class TestPaths:
    """price_path, trading_value_path, return_path: 기간의 최저와 최고에 맞춘 흐름과 일수익률.

    @doc: knowledge/semantic/design/Features.md#87-여러-날의-흐름
    """

    @pytest.fixture
    def compute(self, trading_days: list[date]) -> Compute:
        """마지막 날의 흐름을 계산하는 함수.

        @doc: knowledge/semantic/design/Features.md#87-여러-날의-흐름
        """

        def run(name: str, series: DailySeries, days: int) -> list[float] | None:
            part = find_part(PartKind.FEATURE, name)
            assert isinstance(part, SequenceFeature)
            params = part.normalize({"days": days})
            count = len(series.days)
            track = StockTrack(AlignedSeries(Calendar(trading_days[:count]), series))
            values = part.compute(StockHistory(track, count - 1, part.window(params)), params)
            return None if values is None else list(values)

        return run

    def test_price(self, compute: Compute, make_series: Callable[..., DailySeries]) -> None:
        assert compute("price_path", make_series([900, 100, 300, 200]), 3) == [0, 1, 0.5]
        # 거래가 없던 날은 앞 가격이고, 첫날이면 기간 앞에서 찾는다.
        values = compute("price_path", make_series([200, None, 100, 300]), 3)
        assert values == pytest.approx([0.5, 0, 1])
        assert compute("price_path", make_series([100, None, None, 300]), 3) is None
        assert compute("price_path", make_series([None, None, 100, 300]), 3) is None
        assert compute("price_path", make_series([100, 100, 100]), 3) == [0.5] * 3
        # 2대 1로 나뉘어 100원이 된 날은 값이 그대로다.
        split = make_series([100, 200, 100, 150], factors={2: Fraction(2)})
        assert compute("price_path", split, 4) == pytest.approx([0, 0.5, 0.5, 1])

    def test_trading_value(self, compute: Compute, make_series: Callable[..., DailySeries]) -> None:
        series = make_series([900, 100, None, 200])
        assert compute("trading_value_path", series, 3) == [0.5, 0, 1]
        assert compute("trading_value_path", make_series([100, None, None, 200]), 3) is None

    def test_returns(self, compute: Compute, make_series: Callable[..., DailySeries]) -> None:
        assert compute("return_path", make_series([100, 110, 99, 99]), 3) == pytest.approx([0.1, -0.1, 0])
        # 거래가 없던 날은 0이고, 다시 거래한 날의 수익률이 그 사이를 모두 담는다.
        assert compute("return_path", make_series([100, 110, None, 121]), 3) == pytest.approx([0.1, 0, 0.1])
        # 기간 첫날의 앞 가격이 없으면 그날은 0이다.
        assert compute("return_path", make_series([None, 100, 110, 121]), 3) == pytest.approx([0, 0.1, 0.1])
        assert compute("return_path", make_series([100, None, None, 200]), 3) is None
        # 2대 1로 나뉜 날은 수익률이 0이다.
        split = make_series([100, 200, 100, 150], factors={2: Fraction(2)})
        assert compute("return_path", split, 3) == pytest.approx([1, 0, 0.5])

    def test_universe_rows_hold_sequences(
        self,
        trading_days: list[date],
        make_stock: Callable[[int], Instrument],
        make_series: Callable[..., DailySeries],
    ) -> None:
        series = {
            make_stock(1): make_series([100, 300, 200]),
            make_stock(2): make_series([None, None, 900]),
            make_stock(3): make_series([100, 200, 400]),
        }
        rows = compute_selected_features(
            trading_days[:3],
            series,
            [trading_days[2]],
            universe=PartChoice("top_trading_value", {"days": 1, "size": 2}),
            features=[
                PartChoice("price_path", {"days": 3}),
                PartChoice("trading_value", {"days": 1}),
            ],
            horizon_days=1,
        )[trading_days[2]]
        # 거래대금이 가장 큰 2번은 흐름을 만들 수 없어 빠진다.
        assert rows == {
            make_stock(3): {
                "price_path_3d": FloatSequence([0, 1 / 3, 1]),
                "trading_value_1d": 400_000.0,
            },
            make_stock(1): {
                "price_path_3d": FloatSequence([0, 1, 0.5]),
                "trading_value_1d": 200_000.0,
            },
        }


class TestFormulaPath:
    """formula_path: 식의 여러 날의 값.

    @doc: knowledge/semantic/design/Features.md#87-여러-날의-흐름
    """

    def _tracks(self, days: list[date], seed: int = 1, count: int = 12) -> list[StockTrack]:
        """분할과 거래정지가 섞인 종목들."""
        rng = random.Random(seed)
        tracks = []
        for _ in range(count):
            price = rng.uniform(6_000, 7_000)
            closes: list[Decimal | None] = []
            factors = []
            for _ in days:
                factor = Fraction(6, 5) if rng.random() < 0.01 else Fraction(1)
                price *= (1 + rng.gauss(0, 0.03)) / float(factor)
                factors.append(factor)
                closes.append(None if rng.random() < 0.03 else Decimal(str(round(price, 4))))
            series = DailySeries(
                days=days,
                closes=closes,
                volumes=[None if c is None else Decimal(rng.randrange(900, 9_000)) for c in closes],
                share_factors=factors,
            )
            tracks.append(StockTrack(AlignedSeries(Calendar(days), series)))
        MarketTrack(tracks, size=8)
        return tracks

    @pytest.mark.parametrize(
        "text", ["close/mean(close,5)", "rank(returns)", "ts_rank(rank(close),5)"]
    )
    def test_each_day_is_what_was_known_that_day(self, trading_days: list[date], text: str) -> None:
        formula = parse_formula(text)
        tracks = self._tracks(trading_days)
        checked = 0
        for day in (110, 150, 199):
            for number, track in enumerate(tracks):
                path = StockHistory(track, day, formula.window + 9).evaluate_path(formula, 10)
                if path is None:
                    continue
                for ago in range(10):
                    # 그날 뒤의 자료가 아예 없는 시장에서 그날 계산한 값이다.
                    then = self._cut(trading_days, day - ago)[number]
                    value = StockHistory(then, day - ago, formula.window).evaluate(formula)
                    if value is not None:
                        assert path[9 - ago] == pytest.approx(value, rel=1e-6)
                        checked += 1
        assert checked > 200

    def _cut(self, days: list[date], last: int) -> list[StockTrack]:
        if last not in self._cuts:
            tracks = []
            for track in self._tracks(days):
                aligned = track.aligned
                scales = aligned.share_scales()
                series = DailySeries(
                    days=days[: last + 1],
                    closes=[None if c is None else Decimal(c) for c in aligned.closes[: last + 1]],
                    volumes=[
                        None if v is None else Decimal(v) for v in aligned.volumes[: last + 1]
                    ],
                    share_factors=[
                        Fraction(6, 5) if day in aligned.share_event_days else Fraction(1)
                        for day in range(last + 1)
                    ],
                )
                assert scales[0] >= 1
                tracks.append(StockTrack(AlignedSeries(Calendar(days[: last + 1]), series)))
            MarketTrack(tracks, size=8)
            self._cuts[last] = tracks
        return self._cuts[last]

    @pytest.fixture(autouse=True)
    def _no_cuts(self) -> None:
        self._cuts: dict[int, list[StockTrack]] = {}

    def test_blank_days(
        self, trading_days: list[date], make_series: Callable[..., DailySeries]
    ) -> None:
        def path(closes: list[int | None], days: int, text: str = "close/open") -> Any:
            # 시가를 100원으로 두면 값이 종가의 100분의 1이다.
            plain = make_series(closes)
            opens = [None if c is None else Decimal(100) for c in closes]
            series = DailySeries(
                days=plain.days,
                closes=[None if c is None else Decimal(c) for c in closes],
                volumes=[None if c is None else Decimal(1) for c in closes],
                share_factors=plain.share_factors,
                opens=opens,
                highs=[None if c is None else Decimal(900) for c in closes],
                lows=[None if c is None else Decimal(1) for c in closes],
            )
            count = len(closes)
            track = StockTrack(AlignedSeries(Calendar(trading_days[:count]), series))
            formula = parse_formula(text)
            history = StockHistory(track, count - 1, formula.window + days - 1)
            found = history.evaluate_path(formula, days)
            return None if found is None else list(found)

        assert path([100, 200, 300], 3) == [1, 2, 3]
        assert path([100, None, 300], 3) == [1, 1, 3]
        # 처음부터 빈 날은 기간 안의 첫 값이다. 기간 앞의 값은 창 밖이라 보지 않는다.
        assert path([900, None, 200, 300], 3) == [2, 2, 3]
        assert path([100, 200, None], 3) is None
        assert path([100, None, None, 200], 4) is None
        assert path([100, 200], 3) is None

    def test_part(self, trading_days: list[date]) -> None:
        part = find_part(PartKind.FEATURE, "formula_path")
        assert isinstance(part, SequenceFeature)
        params = part.normalize({"days": 60, "text": "-rank(close / ts_max(high, 120))"})
        assert params["text"] == "rank((close / ts_max(high, 120)))"
        assert (part.window(params), part.length(params)) == (179, 60)
        assert part.uses_full_bars(params)
        assert not part.needs_scaling(params)
        raw = part.normalize({"days": 20, "text": "returns"})
        assert part.needs_scaling(raw)
        assert not part.uses_full_bars(raw)
        assert part.column(raw) == f"{parse_formula('returns').column}_20d"
        track = self._tracks(trading_days)[0]
        with pytest.raises(ValueError, match="too short for 20 days"):
            StockHistory(track, 199, 40).evaluate_path(parse_formula("returns"), 20)
