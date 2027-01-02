"""검사용 가짜 시세 테스트.

@doc: knowledge/semantic/design/Features.md#84-자동-검사
"""

import hashlib
import os
import subprocess
import sys
from fractions import Fraction
from itertools import pairwise

import pytest

from roboframework.models import FakeMarket, make_fake_market


def _digest(market: FakeMarket) -> str:
    return hashlib.sha256(repr(market).encode()).hexdigest()


class TestMakeFakeMarket:
    """make_fake_market: 씨앗으로 정해지고, 실제 시세의 모양을 갖춘다.

    @doc: knowledge/semantic/design/Features.md#84-자동-검사
    """

    def test_same_seed_gives_same_bytes_in_a_new_process(self) -> None:
        code = (
            "import hashlib; from roboframework.models import make_fake_market; "
            "print(hashlib.sha256(repr(make_fake_market(7, 40)).encode()).hexdigest())"
        )
        ran = [
            subprocess.run(
                [sys.executable, "-c", code],
                env=os.environ | {"PYTHONHASHSEED": seed},
                capture_output=True,
                text=True,
                check=True,
            ).stdout.strip()
            for seed in ("1", "2")
        ]
        assert ran == [_digest(make_fake_market(7, 40))] * 2

    def test_other_seed_gives_other_data(self) -> None:
        one, other = make_fake_market(7, 40), make_fake_market(8, 40)
        for name in ("prices", "volumes", "index", "external"):
            assert getattr(one, name) != getattr(other, name)

    @pytest.mark.parametrize(("days", "stocks"), [(1, 1), (2, 6), (40, 3), (600, 30)])
    def test_shape(self, days: int, stocks: int) -> None:
        market = make_fake_market(3, days, stocks=stocks)
        assert market.days == days
        for rows in (market.prices, market.volumes, market.factors):
            assert len(rows) == stocks
            assert {len(row) for row in rows} == {days}
        assert len(market.external) == stocks
        assert {len(values) for columns in market.external for values in columns.values()} == {days}

    @pytest.mark.parametrize("seed", range(5))
    def test_looks_like_real_prices(self, seed: int) -> None:
        market = make_fake_market(seed, 300)
        starts = [next(i for i, bar in enumerate(row) if bar is not None) for row in market.prices]
        gaps = [row[start:].count(None) for row, start in zip(market.prices, starts, strict=True)]
        assert sum(start > 0 for start in starts) in (1, 2)
        assert sum(gap > 0 for gap in gaps) == 4
        assert sum(None not in row for row in market.prices) == 6
        assert None not in market.index[7:]
        # 거래가 멈추는 종목의 바깥 입력은 아무 때나, 빠진 날이 없는 종목은 첫 며칠에만 빈다.
        for row, start, gap, columns in zip(
            market.prices, starts, gaps, market.external, strict=True
        ):
            late = any(None in values[max(start, 7) :] for values in columns.values())
            assert late == (gap > 0)
            assert any(None in values for values in columns.values()), row
        for bars, volumes in zip(market.prices, market.volumes, strict=True):
            assert [bar is None for bar in bars] == [volume is None for volume in volumes]
            traded = [bar for bar in bars if bar is not None]
            for opened, high, low, close in traded:
                assert 0 < low <= min(opened, close) <= max(opened, close) <= high
                assert not (opened % 2 or high % 2 or low % 2 or close % 2)
            for before, after in pairwise(traded):
                assert abs(after[3] / before[3] - 1) <= 0.3

    def test_index_has_missing_days(self) -> None:
        assert sum(None in make_fake_market(seed, 30).index for seed in range(20)) > 10

    @pytest.mark.parametrize("seed", range(5))
    def test_redraws_only_the_days_after(self, seed: int) -> None:
        market = make_fake_market(seed, 60)
        redrawn = make_fake_market(seed, 60, redraw_after=30, redraw_seed=seed + 100)
        assert market.cut(0, 31) == redrawn.cut(0, 31)
        for one, other in zip(market.prices, redrawn.prices, strict=True):
            assert one[31:] != other[31:]
        assert market.index[31:] != redrawn.index[31:]
        assert market.external[0] != redrawn.external[0]
        assert make_fake_market(seed, 60, redraw_after=59, redraw_seed=1) == market

    def test_changed_shapes(self) -> None:
        market = make_fake_market(3, 40)
        assert market.cut(5, 25).prices[2] == market.prices[2][5:25]
        split = market.split_at(20)
        full = next(i for i, row in enumerate(market.prices) if None not in row)
        assert split.cut(0, 20) == market.cut(0, 20)
        assert split.factors[full][19:22] == (Fraction(1), Fraction(2), Fraction(1))
        before, after = market.prices[full][20], split.prices[full][20]
        assert before is not None and after is not None
        assert before == tuple(value * 2 for value in after)
        later = market.list_later(20)
        assert later.prices[3:] == market.prices
        assert len(later.prices) == len(later.external) == len(later.factors) == 15
        for row in later.prices[:3]:
            assert set(row[:21]) == {None}
            assert row not in market.prices
            assert set(row[21:]) != {None}
        assert later == market.list_later(20)
        assert market.backwards().prices == market.prices[::-1]
        assert market.backwards().backwards() == market

    def test_refuses_wrong_arguments(self) -> None:
        market = make_fake_market(1, 10)
        for wrong in (
            lambda: make_fake_market(1, 0),
            lambda: make_fake_market(1, 10, stocks=0),
            lambda: make_fake_market(1, 10, redraw_after=3),
            lambda: make_fake_market(1, 10, redraw_after=10, redraw_seed=2),
            lambda: market.cut(5, 5),
            lambda: market.cut(0, 11),
            lambda: market.split_at(10),
            lambda: market.list_later(9),
        ):
            with pytest.raises(ValueError, match="must|cannot"):
                wrong()
