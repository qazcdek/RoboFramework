"""식 읽기와 하나로 맞추기 테스트.

@doc: knowledge/semantic/design/Features.md#92-문법과-연산자
"""

import random
import time

import pytest

from roboframework.features import FormulaError, parse_formula

TRUE_RANGE = "(max(high,delay(close,1)) - min(low,delay(close,1)))"
# 공개 알파 목록 5절의 10개와 그 창.
LISTED = [
    ("-ts_max(returns, 20)", 41),
    ("-mean(open/delay(close,1)-1, 20)", 41),
    ("-(delay(close,20)/delay(close,40)-1)", 61),
    ("close/ts_max(high,120)", 120),
    ("log(mean(volume,5)/mean(volume,60))", 60),
    ("ts_rank(volume/mean(volume,20),20) * ts_rank(-(close/delay(close,7)-1),8)", 39),
    ("-correlation(close, volume, 10)", 10),
    ("-mean((close-low)/(high-low), 5)", 5),
    (f"-(mean({TRUE_RANGE},5)/mean({TRUE_RANGE},60))", 81),
    ("(close-delay(close,60)) / sum(abs(delta(close,1)),60)", 81),
]


def _random_formula(rng: random.Random, depth: int) -> str:
    choice = rng.random()
    if depth == 0 or choice < 0.15:
        names = ["close", "open", "high", "low", "volume", "returns", "value", "close/open"]
        return rng.choice(names)
    if choice < 0.22:
        return rng.choice(["0.5", "2", "3", "1", "0", "7.25", "0.000001"])

    def inner() -> str:
        return _random_formula(rng, depth - 1)

    if choice < 0.62:
        return f"({inner()}{rng.choice('+-*/')}{inner()})"
    if choice < 0.68:
        return f"-{inner()}"
    days = rng.choice((1, 2, 3, 5, 20))
    name = rng.choice(("abs", "rank", "sign", "max", "min", "delay", "mean", "ts_rank", "correlation"))
    if name in ("abs", "rank", "sign"):
        return f"{name}({inner()})"
    if name in ("max", "min"):
        return f"{name}({', '.join(inner() for _ in range(rng.choice((2, 3))))})"
    if name == "correlation":
        return f"correlation({inner()}, {inner()}, {days})"
    return f"{name}({inner()}, {days})"


class TestParseFormula:
    """parse_formula: 읽기, 창의 길이, 거부.

    @doc: knowledge/semantic/design/Features.md#93-창의-길이
    """

    @pytest.mark.parametrize(("text", "window"), LISTED)
    def test_listed_alphas(self, text: str, window: int) -> None:
        formula = parse_formula(text)
        assert formula.window == window
        assert parse_formula(formula.text).text == formula.text

    @pytest.mark.parametrize(
        ("text", "window"),
        [
            ("rank(returns)", 60),
            ("ts_rank(rank(low),9)", 68),
            ("rank(ts_max(high,120)/close)", 120),
            ("delay(rank(volume),5)", 85),
        ],
    )
    def test_rank_needs_sixty_days(self, text: str, window: int) -> None:
        assert parse_formula(text).window == window

    def test_full_bars_and_column(self) -> None:
        assert parse_formula("close/open").uses_full_bars
        assert not parse_formula("returns*mean(volume,5)/volume").uses_full_bars
        column = parse_formula("returns").column
        assert column.startswith("formula_")
        assert len(column) == len("formula_") + 12
        assert column != parse_formula("close/open").column

    @pytest.mark.parametrize(
        ("text", "message"),
        [
            ("__import__('os')", "character"),
            ("close.real", "cannot read '.real' at character 6"),
            ("close[0]", "cannot read"),
            ("Close/open", "cannot read 'Close/open' at character 1"),
            ("eval(close)", "unknown operator 'eval' at character 1"),
            ("close/price", "unknown input 'price' at character 7"),
            ("scale(returns)", "unknown operator 'scale'"),
            ("rank(3)*returns", "not a number"),
            ("rank(close, 2)", "takes 1 arguments, got 2"),
            ("returns; returns", "cannot read"),
            ("1e5*returns", "unexpected 'e' at character 2"),
            ("close**2/close", "unexpected"),
            ("(close/open", "expected '\\)'"),
            ("close/open)", "unexpected '\\)'"),
            ("", "unexpected 'the end'"),
            ("max(close)/open", "two or more"),
            ("mean(close)/close", "takes 2 arguments, got 1"),
            ("abs(2)*returns", "not a number"),
            ("mean(3, 5)*returns", "not a number"),
        ],
    )
    def test_rejects_what_it_cannot_read(self, text: str, message: str) -> None:
        with pytest.raises(FormulaError, match=message):
            parse_formula(text)

    @pytest.mark.parametrize("days", ["0", "-1", "2.5", "1001", "close"])
    def test_periods_cannot_reach_the_future(self, days: str) -> None:
        with pytest.raises(FormulaError, match="whole number from 1 to 1000"):
            parse_formula(f"delay(close, {days})/close")

    @pytest.mark.parametrize(
        "text",
        ["delta(close,1)", "close", "volume/mean(value,20)", "covariance(close,volume,5)/volume"],
    )
    def test_rejects_price_and_volume_levels(self, text: str) -> None:
        with pytest.raises(FormulaError, match="price or volume level"):
            parse_formula(text)

    @pytest.mark.parametrize(
        ("text", "message"),
        [
            ("(close-open)/((high-low)+0.001)", "mixes"),
            ("max(close, volume)/close", "mixes"),
            ("log(volume)", "needs a ratio"),
            ("1+2", "at least one of the inputs"),
            ("close-close", "at least one of the inputs"),
            ("returns/(1-1)", "divide by zero"),
            ("0*returns", "multiply by zero"),
            ("returns*99999999999999", "too large"),
            ("(" * 41 + "close" + ")" * 41, "nested"),
            ("returns" + "+close/open" * 100, "1000 characters"),
            ("*".join(f"mean(delay(low,{d})/open,{d})" for d in range(2, 26)), "at most 64 parts"),
        ],
    )
    def test_rejects_meaningless_or_huge(self, text: str, message: str) -> None:
        with pytest.raises(FormulaError, match=message):
            parse_formula(text)


    @pytest.mark.parametrize("times", [8, 20, 38])
    @pytest.mark.parametrize(
        "wrap",
        [
            "delta({},1)",
            "delta({},1)*returns",
            "max(delta({},1),returns)",
            "mean({}-delay({},1),2)",
            "correlation({},delta({},1),3)",
        ],
    )
    def test_nested_short_forms_are_rejected_quickly(self, wrap: str, times: int) -> None:
        text = "close"
        for _ in range(times):
            text = wrap.replace("{}", text) if len(text) < 2_000 else text
        started = time.monotonic()
        with pytest.raises(FormulaError, match="at most"):
            parse_formula(text + "/close")
        assert time.monotonic() - started < 1


class TestCanonical:
    """맞춘 글: 뜻이 같으면 같고, 다시 읽어도 같다.

    @doc: knowledge/semantic/design/Features.md#94-하나로-맞추기와-한도
    """

    @pytest.mark.parametrize(
        ("one", "other"),
        [
            ("returns", "close / delay(close,1) - 1.0"),
            ("delta(close,5)/close", "(close-delay(close,5))/close"),
            ("value/mean(value,5)", "(volume*close)/mean(close*volume,5)"),
            ("-(close/open)", "(-close)/open"),
            ("-returns", "2*returns+3"),
            ("returns+returns", "returns"),
            ("value - returns", "returns - value"),
            ("2*(close/open-high/low)", "2*close/open - 2*high/low"),
            ("(2*open+4*close)/close", "(open+2*close)/close"),
            ("max(max(close,open),low)/close", "max(low, open, close, low)/close"),
            ("correlation(close,volume,5)", "correlation(volume,close,5)"),
            ("mean(volume,1)/volume", "volume/volume"),
            ("returns/4", "0.25*returns"),
            ("returns*max(1,2)", "returns"),
        ],
    )
    def test_same_meaning(self, one: str, other: str) -> None:
        assert parse_formula(one).text == parse_formula(other).text

    @pytest.mark.parametrize(
        ("one", "other"),
        [
            ("close/open", "open/close"),
            ("returns-1*value", "returns-2*value"),
            ("abs(returns-1)", "abs(returns)"),
            ("mean(returns,20)", "mean(returns,21)"),
            ("covariance(returns,value,5)", "correlation(returns,value,5)"),
            ("max(returns,0)", "min(returns,0)"),
        ],
    )
    def test_other_meaning(self, one: str, other: str) -> None:
        assert parse_formula(one).text != parse_formula(other).text

    def test_reading_again_changes_nothing(self) -> None:
        rng = random.Random(4)
        read = 0
        for _ in range(20_000):
            text = _random_formula(rng, rng.choice((1, 2, 3, 4)))
            try:
                formula = parse_formula(text)
            except FormulaError:
                continue
            read += 1
            again = parse_formula(formula.text)
            assert (again.text, again.window) == (formula.text, formula.window), text
        assert read > 3_000
