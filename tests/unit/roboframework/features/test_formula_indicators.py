"""지수 평균 ema와 공개 지표(RSI, MACD, ADX, MFI)를 식으로 적은 것의 테스트.

다른 방법으로 셈한 값과 견준다: 같은 자름(3d일)을 쓴 따로 만든 계산과는 거의 같아야 하고,
앞의 값을 끝없이 이어 가는 보통의 계산과는 자른 오차 안이어야 한다.

@doc: knowledge/semantic/design/Features.md#98-지수-평균과-공개-지표
"""

import math
import random
from collections.abc import Sequence
from datetime import date, timedelta
from decimal import Decimal
from fractions import Fraction

import pytest

from roboframework.features import DailySeries, FormulaError, StockHistory, parse_formula
from roboframework.features.formula_text import EMA_WINDOW_MULTIPLE
from roboframework.features.history import StockTrack
from roboframework.features.series import AlignedSeries, Calendar

type Bar = tuple[float, float, float, float, float]

DAYS = [date(2020, 1, 1) + timedelta(days=offset) for offset in range(700)]

UP = "(high-delay(high,1))"
DOWN = "(delay(low,1)-low)"
PLUS_DM = f"max(sign({UP}-{DOWN}),0)*max({UP},0)"
MINUS_DM = f"max(sign({DOWN}-{UP}),0)*max({DOWN},0)"
TYPICAL = "(high+low+close)"
RISE = f"max(sign({TYPICAL}-delay({TYPICAL},1)),0)"
FALL = f"max(sign(delay({TYPICAL},1)-{TYPICAL}),0)"
# Features.md 9.8의 표와 같은 글이다.
INDICATORS = {
    "rsi_14": "ema(max(delta(close,1),0),27)/ema(abs(delta(close,1)),27)",
    "rsi_2": "ema(max(delta(close,1),0),3)/ema(abs(delta(close,1)),3)",
    # 맨 바깥의 −1은 맞추며 떨어진다(9.4). 값은 빠른 평균 ÷ 느린 평균이다.
    "ppo": "ema(close,12)/ema(close,26)-1",
    "ppo_signal": "ema(ema(close,12)/ema(close,26)-1,9)",
    "ppo_histogram": "ema(close,12)/ema(close,26) - ema(ema(close,12)/ema(close,26),9)",
    "adx_14": (
        f"ema(abs(ema({PLUS_DM},27)-ema({MINUS_DM},27))"
        f"/(ema({PLUS_DM},27)+ema({MINUS_DM},27)),27)"
    ),
    "mfi_14": f"sum({TYPICAL}*volume*{RISE},14)/sum({TYPICAL}*volume*({RISE}+{FALL}),14)",
    "close_to_ema": "close/ema(close,20)",
}
WINDOWS = {
    "rsi_14": 102,
    "rsi_2": 30,
    "ppo": 78,
    "ppo_signal": 104,
    "ppo_histogram": 104,
    "adx_14": 182,
    "mfi_14": 35,
    "close_to_ema": 60,
}


def _series(bars: Sequence[Bar | None]) -> DailySeries:
    def column(index: int) -> list[Decimal | None]:
        return [None if bar is None else Decimal(str(bar[index])) for bar in bars]

    return DailySeries(
        days=DAYS[: len(bars)],
        closes=column(3),
        volumes=column(4),
        share_factors=[Fraction(1)] * len(bars),
        opens=column(0),
        highs=column(1),
        lows=column(2),
    )


def _random_bars(count: int, seed: int, *, gaps: float = 0.0) -> list[Bar | None]:
    rng = random.Random(seed)
    price, bars = 1_000.0, []
    for _ in range(count):
        opened = price * (1 + rng.gauss(0, 0.01))
        price *= 1 + rng.gauss(0, 0.02)
        high = max(opened, price) * (1 + abs(rng.gauss(0, 0.01)))
        low = min(opened, price) * (1 - abs(rng.gauss(0, 0.01)))
        bar = (*(round(value, 4) for value in (opened, high, low, price)), rng.randrange(50, 900))
        bars.append(None if rng.random() < gaps else bar)
    return bars


def _values(text: str, bars: Sequence[Bar | None], positions: Sequence[int]) -> list[float | None]:
    track = StockTrack(AlignedSeries(Calendar(DAYS[: len(bars)]), _series(bars)))
    formula = parse_formula(text)
    return [StockHistory(track, position, formula.window).evaluate(formula) for position in positions]


# 따로 만든 계산


def _truncated_ema(values: Sequence[float], position: int, days: int) -> float:
    """오늘에 1, k일 전에 (1 - 2/(d+1))^k를 준 3d일의 가중 평균."""
    keep = 1 - 2 / (days + 1)
    pairs = [(keep**age, values[position - age]) for age in range(EMA_WINDOW_MULTIPLE * days)]
    return sum(w * v for w, v in pairs) / sum(w for w, _ in pairs)


def _running_ema(values: Sequence[float], alpha: float) -> list[float]:
    """첫날에서 시작해 앞의 값을 끝없이 이어 가는 보통의 계산."""
    out = [values[0]]
    for value in values[1:]:
        out.append(alpha * value + (1 - alpha) * out[-1])
    return out


def _columns(bars: Sequence[Bar | None]) -> tuple[list[float], list[float], list[float]]:
    full = [bar for bar in bars if bar is not None]
    assert len(full) == len(bars)
    return [b[1] for b in full], [b[2] for b in full], [b[3] for b in full]


def _rsi_parts(closes: Sequence[float]) -> tuple[list[float], list[float]]:
    changes = [0.0, *(today - before for before, today in zip(closes, closes[1:], strict=False))]
    return [max(c, 0.0) for c in changes], [abs(c) for c in changes]


def _directional(bars: Sequence[Bar | None]) -> tuple[list[float], list[float]]:
    highs, lows, _ = _columns(bars)
    plus, minus = [0.0], [0.0]
    for day in range(1, len(highs)):
        up, down = highs[day] - highs[day - 1], lows[day - 1] - lows[day]
        plus.append(up if up > down and up > 0 else 0.0)
        minus.append(down if down > up and down > 0 else 0.0)
    return plus, minus


def _truncated_indicator(name: str, bars: Sequence[Bar | None], position: int) -> float:
    _, _, closes = _columns(bars)
    if name in ("rsi_14", "rsi_2"):
        days = 27 if name == "rsi_14" else 3
        up, size = _rsi_parts(closes)
        return _truncated_ema(up, position, days) / _truncated_ema(size, position, days)
    if name == "ppo":
        return _truncated_ema(closes, position, 12) / _truncated_ema(closes, position, 26)
    if name == "adx_14":
        plus, minus = _directional(bars)
        dx = [math.nan] * len(closes)
        for day in range(position - 3 * 27 + 1, position + 1):
            p, m = _truncated_ema(plus, day, 27), _truncated_ema(minus, day, 27)
            dx[day] = abs(p - m) / (p + m)
        return _truncated_ema(dx, position, 27)
    raise AssertionError(name)


def _standard_indicator(name: str, bars: Sequence[Bar | None]) -> list[float]:
    """Wilder(1/n)와 보통의 지수 평균(2/(n+1))을 첫날부터 이어 간 값."""
    _, _, closes = _columns(bars)
    if name in ("rsi_14", "rsi_2"):
        n = 14 if name == "rsi_14" else 2
        up, size = _rsi_parts(closes)
        ups, sizes = _running_ema(up, 1 / n), _running_ema(size, 1 / n)
        return [u / s if s else math.nan for u, s in zip(ups, sizes, strict=True)]
    if name == "ppo":
        fast, slow = _running_ema(closes, 2 / 13), _running_ema(closes, 2 / 27)
        return [f / s for f, s in zip(fast, slow, strict=True)]
    if name == "adx_14":
        plus, minus = _directional(bars)
        ps, ms = _running_ema(plus, 1 / 14), _running_ema(minus, 1 / 14)
        dx = [abs(p - m) / (p + m) if p + m else 0.0 for p, m in zip(ps, ms, strict=True)]
        return _running_ema(dx, 1 / 14)
    raise AssertionError(name)


class TestReading:
    """ema의 읽기와 맞추기, 창, 크기 검사.

    @doc: knowledge/semantic/design/Features.md#98-지수-평균과-공개-지표
    """

    @pytest.mark.parametrize("name", list(INDICATORS))
    def test_indicators_are_written_and_fit_the_window(self, name: str) -> None:
        formula = parse_formula(INDICATORS[name])
        assert formula.window == WINDOWS[name]
        # 예측 20일이면 식의 창은 190일까지다(Features.md 9.3).
        assert formula.window <= 190
        assert parse_formula(formula.text).text == formula.text

    def test_canonical_text(self) -> None:
        assert parse_formula("ema(close,12)/ema(close,26)").text == "(ema(close, 12) / ema(close, 26))"
        # 하루의 지수 평균은 그날의 값이다. 바깥의 숫자는 떨어진다.
        assert parse_formula("ema(returns,1)").text == parse_formula("returns").text
        assert parse_formula("2*ema(close/open,5)+1").text == parse_formula("ema(close/open,5)").text
        # 부호만 바꾼 글은 같은 식이다(9.4).
        assert parse_formula("-ema(close/open,5)").text == parse_formula("ema(close/open,5)").text
        assert parse_formula("ema(returns,5)").text != parse_formula("mean(returns,5)").text
        assert parse_formula("ema(returns,5)").column != parse_formula("ema(returns,6)").column

    def test_window_is_three_times_the_period(self) -> None:
        assert parse_formula("ema(close/open,10)").window == 30
        # delay의 22일에 3d − 1일을 더한다.
        assert parse_formula("ema(returns,10)").window == 22 + 29

    @pytest.mark.parametrize("text", ["ema(close,12)", "ema(close,12)-ema(close,26)", "ema(volume,5)"])
    def test_rejects_price_and_volume_levels(self, text: str) -> None:
        with pytest.raises(FormulaError, match="price or volume level"):
            parse_formula(text)

    @pytest.mark.parametrize("days", ["0", "2.5", "1001", "close"])
    def test_period_is_a_whole_number(self, days: str) -> None:
        with pytest.raises(FormulaError, match="whole number from 1 to 1000"):
            parse_formula(f"ema(returns, {days})")

    def test_needs_an_input(self) -> None:
        with pytest.raises(FormulaError, match="not a number"):
            parse_formula("ema(3, 5)*returns")

    def test_parts_are_counted_once(self) -> None:
        # ADX는 같은 가지를 여러 번 적어 나무로는 100마디가 넘지만 서로 다른 마디는 64개 안이다.
        parse_formula(INDICATORS["adx_14"])
        with pytest.raises(FormulaError, match="at most 64 parts"):
            parse_formula("*".join(f"ema(delay(low,{d})/open,{d})" for d in range(2, 26)))


class TestValues:
    """다른 방법으로 셈한 값과 견줌, 빈값과 거래정지.

    @doc: knowledge/semantic/design/Features.md#98-지수-평균과-공개-지표
    """

    @pytest.mark.parametrize("name", ["rsi_14", "rsi_2", "ppo", "adx_14"])
    def test_same_as_a_separate_truncated_calculation(self, name: str) -> None:
        bars = _random_bars(400, seed=3)
        positions = [250, 320, 399]
        got = _values(INDICATORS[name], bars, positions)
        for position, value in zip(positions, got, strict=True):
            assert value == pytest.approx(_truncated_indicator(name, bars, position), rel=1e-9)

    @pytest.mark.parametrize(
        ("name", "tolerance"), [("rsi_14", 0.005), ("rsi_2", 0.02), ("ppo", 0.002), ("adx_14", 0.01)]
    )
    def test_close_to_the_usual_running_calculation(self, name: str, tolerance: float) -> None:
        bars = _random_bars(700, seed=11)
        standard = _standard_indicator(name, bars)
        positions = list(range(400, 700, 7))
        got = _values(INDICATORS[name], bars, positions)
        errors = [abs(value - standard[p]) for p, value in zip(positions, got, strict=True)]
        # RSI와 ADX는 0~1(100으로 나눈 값)이다. 자른 오차가 이 안이다(Features.md 9.8).
        assert max(errors) < tolerance

    def test_weights_by_trading_day_and_skips_missing_days(self) -> None:
        bars = _random_bars(60, seed=5)
        for day in (50, 53, 57):
            bars[day] = None
        value = _values("ema(close/open,5)", bars, [59])[0]
        keep = 1 - 2 / 6
        present = [
            (keep ** (59 - day), bar[3] / bar[0])
            for day in range(45, 60)
            if (bar := bars[day]) is not None
        ]
        expected = sum(w * v for w, v in present) / sum(w for w, _ in present)
        assert value == pytest.approx(expected, rel=1e-12)

    def test_too_many_missing_days_give_nothing(self) -> None:
        bars = _random_bars(60, seed=5)
        # 15일 가운데 10일(3분의 2)이 있어야 한다.
        for day in (45, 47, 49, 51, 53):
            bars[day] = None
        assert _values("ema(close/open,5)", bars, [59])[0] is not None
        bars[55] = None
        assert _values("ema(close/open,5)", bars, [59])[0] is None

    def test_suspended_today(self) -> None:
        bars = _random_bars(60, seed=6)
        bars[59] = None
        # 그날 거래가 없으면 그날의 가격을 쓰는 식은 빈다. 지난 값만 쓰는 지수 평균은 남는다.
        assert _values("close/ema(close,5)", bars, [59])[0] is None
        assert _values("ema(close/open,5)", bars, [59])[0] is not None
        assert _values(INDICATORS["rsi_2"], bars, [59])[0] is not None

    @pytest.mark.parametrize("name", list(INDICATORS))
    def test_does_not_look_ahead(self, name: str) -> None:
        bars = _random_bars(400, seed=8, gaps=0.03)
        changed = [*bars[:301], *_random_bars(99, seed=9)]
        assert _values(INDICATORS[name], bars, [300]) == _values(INDICATORS[name], changed, [300])

    @pytest.mark.parametrize("name", list(INDICATORS))
    def test_only_the_window_is_needed(self, name: str) -> None:
        bars = _random_bars(400, seed=12, gaps=0.03)
        short = bars[400 - WINDOWS[name] :]
        full = _values(INDICATORS[name], bars, [399])[0]
        cut = _values(INDICATORS[name], short, [len(short) - 1])[0]
        assert (full is None and cut is None) or full == pytest.approx(cut, rel=1e-12)
