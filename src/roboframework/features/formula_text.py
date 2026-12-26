"""글로 적은 식을 읽고, 뜻이 같은 것을 하나로 맞춘다. 코드로 실행하지 않는다.

@doc: knowledge/semantic/design/Features.md#92-문법과-연산자
"""

import hashlib
import re
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from decimal import Decimal
from fractions import Fraction
from functools import lru_cache
from types import MappingProxyType

from .windows import MAX_STALE_DAYS, RANK_DAYS

MAX_LENGTH = 1_000
MAX_NODES = 64
MAX_DEPTH = 16
_MAX_NESTING = 40
# 줄임말을 푸는 동안의 한도. delta는 안의 식을 두 번 적어 겹칠 때마다 두 배가 된다.
_MAX_PARTS_WHILE_READING = 8 * MAX_NODES
_MAX_DAYS = 1_000
_MAX_NUMBER = 10**12
# 지수 평균 ema(x, d)는 앞의 값이 끝없이 이어지므로 3d일에서 자른다. 남는 무게는 1% 아래다.
EMA_WINDOW_MULTIPLE = 3

# 주식 하나가 둘로 나뉠 때 값이 몇 제곱으로 바뀌는지. 가격은 반이 되고 거래량은 두 배가 된다.
_PRICE_INPUTS = {"close": -1, "high": -1, "low": -1, "open": -1, "volume": 1}
# 시세 밖의 자료로 만든 입력(11.1)의 허락 목록. 수량은 거래량과 같이 1이고, 잔고율은 비율이라 0이다.
# @doc: knowledge/semantic/design/Features.md#111-식에-들어가는-새-입력
EXTERNAL_INPUTS = MappingProxyType(
    {
        "credit_balance": 1,
        "credit_ratio": 0,
        "foreign_net": 1,
        "individual_net": 1,
        "institution_net": 1,
        "lending_balance": 1,
        "pension_net": 1,
        "short_volume": 1,
    }
)
_INPUTS = {**_PRICE_INPUTS, **EXTERNAL_INPUTS}
# 식에 적을 수는 있지만 검사와 실험에는 쓰지 않는 입력과 그 까닭(Features.md 11.3, 11.5). 막는 곳은 이 목록 하나다.
# @doc: knowledge/semantic/design/Features.md#115-시험의-차례
BLOCKED_INPUTS = MappingProxyType(
    {
        "short_volume": "short selling was banned for most of the open period (2020-03-16 to 2025-03-30), "
        "so it is collected only and not tested yet",
    }
)


def require_unblocked(formula: "Formula") -> None:
    """막은 입력을 읽는 식이면 ValueError. 검사와 실험을 만들 때 부른다.

    @doc: knowledge/semantic/design/Features.md#115-시험의-차례
    """
    for name in formula.external_inputs:
        if name in BLOCKED_INPUTS:
            raise ValueError(f"the input {name} is blocked: {BLOCKED_INPUTS[name]}")
_FULL_BAR_INPUTS = frozenset({"open", "high", "low"})
# 기간 연산자마다의 식의 수와 가장 짧은 기간.
_PERIOD_OPERATORS = {
    "correlation": (2, 3),
    "covariance": (2, 3),
    "decay_linear": (1, 1),
    "delay": (1, 1),
    "ema": (1, 1),
    "mean": (1, 1),
    "stddev": (1, 2),
    "sum": (1, 1),
    "ts_max": (1, 1),
    "ts_min": (1, 1),
    "ts_rank": (1, 2),
}
_SAME_FOR_ONE_DAY = frozenset({"decay_linear", "ema", "mean", "sum", "ts_max", "ts_min"})
_SYMMETRIC = frozenset({"correlation", "covariance"})
_CHOOSERS = frozenset({"max", "min"})
_SINGLE = frozenset({"abs", "log", "rank", "sign"})
# 안에 든 값의 크기가 결과에 남지 않는 연산자. 값은 모두 -1과 1 사이다.
_SCALE_FREE = frozenset({"correlation", "rank", "sign", "ts_rank"})
_TOKEN = re.compile(r"\s*(?:(?P<number>\d+(?:\.\d{1,6})?)|(?P<name>[a-z_]+)|(?P<mark>[-+*/(),]))")


class FormulaError(ValueError):
    """식을 읽을 수 없거나 쓸 수 없는 식임.

    @doc: knowledge/semantic/design/Features.md#92-문법과-연산자
    """


@dataclass(frozen=True, slots=True, eq=False)
class Node:
    """식의 나무의 마디 하나. 같은 식 안에서 똑같은 가지는 한 객체다.

    @doc: knowledge/semantic/design/Features.md#92-문법과-연산자
    """

    operator: str
    children: tuple["Node", ...] = ()
    days: int = 0
    number: float = 0.0
    # 기간 연산자 안에 있어 여러 날에 다시 쓰이면 참.
    is_revisited: bool = False
    # 값이 분할하면 배율의 몇 제곱으로 바뀌는지.
    scale_power: int = 0
    # 가지에 rank가 있으면 참.
    uses_market: bool = False
    # 가격이나 거래량의 크기를 매기는 rank가 있으면 참. 값이 계산하는 날의 주식 수에 달려 있다.
    ranks_levels: bool = False


@dataclass(frozen=True, slots=True, kw_only=True)
class Formula:
    """읽어서 하나로 맞춘 식.

    @doc: knowledge/semantic/design/Features.md#94-하나로-맞추기와-한도
    """

    text: str
    root: Node
    window: int
    uses_full_bars: bool

    @property
    def is_bounded(self) -> bool:
        """값이 늘 -1과 1 사이면 참."""
        return self.root.operator in _SCALE_FREE

    @property
    def external_inputs(self) -> tuple[str, ...]:
        """식이 읽는 시세 밖의 입력(11.1). 이름순이고, 없으면 빈 튜플이다."""
        return tuple(sorted(_external_names(self.root)))

    @property
    def column(self) -> str:
        """식마다 다른 열 이름."""
        return f"formula_{hashlib.sha256(self.text.encode('utf-8')).hexdigest()[:12]}"


@dataclass(frozen=True, slots=True)
class _Term:
    """맞추는 동안의 나무. 값이 같으면 같은 것으로 본다."""

    operator: str
    children: tuple["_Term", ...] = ()
    days: int = 0
    number: Fraction = Fraction(0)
    count: int = field(init=False, compare=False)

    def __post_init__(self) -> None:
        # 다 만든 뒤에 세면 세는 일 자체가 끝나지 않을 수 있어 마디를 붙일 때마다 본다.
        count = 1 + sum(child.count for child in self.children)
        if count > _MAX_PARTS_WHILE_READING:
            raise FormulaError(
                f"a formula must have at most {MAX_NODES} parts after delta, returns and value "
                f"are written out, got more than {_MAX_PARTS_WHILE_READING}"
            )
        object.__setattr__(self, "count", count)

    @property
    def is_number(self) -> bool:
        return self.operator == "number"


@lru_cache(maxsize=4_096)
def parse_formula(text: str) -> Formula:
    """글을 읽어 하나로 맞춘 식을 만든다. 틀리면 FormulaError.

    @doc: knowledge/semantic/design/Features.md#92-문법과-연산자
    """
    if not isinstance(text, str):
        raise FormulaError(f"a formula must be text, got {type(text).__name__}")
    term = _without_outer_numbers(_Reader(text).read())
    count, depth = _distinct_parts(term), _depth(term)
    if count > MAX_NODES or depth > MAX_DEPTH:
        raise FormulaError(
            f"a formula must have at most {MAX_NODES} parts and {MAX_DEPTH} levels, "
            f"got {count} and {depth}"
        )
    canonical = _write(term)
    # 맞춘 글을 다시 읽어 달라지면 저장한 실험의 ID가 바뀌므로, 그대로일 때까지 맞춘다.
    while (again := _without_outer_numbers(_Reader(canonical).read())) != term:
        term, canonical = again, _write(again)
    if not _has_input(term):
        raise FormulaError("a formula needs at least one of the inputs " + ", ".join(_PRICE_INPUTS))
    if _scale_power(term):
        raise FormulaError(
            "the value changes with the price or volume level; turn it into a return or a ratio"
        )
    root = _build(term, {}, is_revisited=False)
    return Formula(
        text=canonical,
        root=root,
        window=_days_back(term) + 1,
        uses_full_bars=any(name in _FULL_BAR_INPUTS for name in _names(term)),
    )


def canonical_formula(text: str) -> str:
    """식을 하나로 맞춘 글.

    @doc: knowledge/semantic/design/Features.md#94-하나로-맞추기와-한도
    """
    return parse_formula(text).text


class _Reader:
    """글을 앞에서부터 읽어 나무로 바꾼다."""

    def __init__(self, text: str) -> None:
        if len(text) > MAX_LENGTH:
            raise FormulaError(f"a formula must be at most {MAX_LENGTH} characters, got {len(text)}")
        self._tokens: list[tuple[str, str, int]] = []
        stripped = text.rstrip()
        position = 0
        while position < len(stripped):
            match = _TOKEN.match(stripped, position)
            if match is None or match.lastgroup is None:
                found = stripped[position:].lstrip()[:10]
                raise FormulaError(f"cannot read {found!r} at character {position + 1}")
            kind = match.lastgroup
            self._tokens.append((kind, match[kind], match.start(kind) + 1))
            position = match.end()
        self._tokens.append(("end", "the end", len(stripped) + 1))
        self._next = 0
        self._nesting = 0

    def read(self) -> _Term:
        """식 전체."""
        term = self._sum()
        if self._kind != "end":
            raise self._unexpected()
        return term

    @property
    def _kind(self) -> str:
        return self._tokens[self._next][0]

    def _take(self, *marks: str) -> str | None:
        """다음이 이 가운데 하나면 읽고 준다."""
        kind, value, _ = self._tokens[self._next]
        if kind != "mark" or value not in marks:
            return None
        self._next += 1
        return value

    def _expect(self, mark: str) -> None:
        if self._take(mark) is None:
            raise self._unexpected(f"{mark!r}")

    def _unexpected(self, wanted: str = "") -> FormulaError:
        _, value, position = self._tokens[self._next]
        expected = f", expected {wanted}" if wanted else ""
        return FormulaError(f"unexpected {value!r} at character {position}{expected}")

    def _sum(self) -> _Term:
        self._nesting += 1
        if self._nesting > _MAX_NESTING:
            raise FormulaError(f"a formula must have at most {_MAX_NESTING} nested brackets")
        terms = [self._product()]
        while mark := self._take("+", "-"):
            term = self._product()
            terms.append(term if mark == "+" else _negate(term))
        self._nesting -= 1
        return _add(terms)

    def _product(self) -> _Term:
        term = self._signed()
        while mark := self._take("*", "/"):
            other = self._signed()
            term = _multiply([term, other]) if mark == "*" else _divide(term, other)
        return term

    def _signed(self) -> _Term:
        is_negative = False
        while self._take("-"):
            is_negative = not is_negative
        term = self._value()
        return _negate(term) if is_negative else term

    def _value(self) -> _Term:
        if self._take("("):
            term = self._sum()
            self._expect(")")
            return term
        kind, value, position = self._tokens[self._next]
        if kind not in ("number", "name"):
            raise self._unexpected("a value")
        self._next += 1
        if kind == "number":
            return _number(Fraction(value))
        if self._take("("):
            arguments = [self._sum()]
            while self._take(","):
                arguments.append(self._sum())
            self._expect(")")
            return _call(value, arguments, position)
        return _name(value, position)


# 나무를 만들며 맞추기


def _number(value: Fraction) -> _Term:
    if max(abs(value.numerator), value.denominator) > _MAX_NUMBER:
        raise FormulaError("a number is too large or too fine")
    return _Term("number", number=value)


_ZERO = _number(Fraction(0))
_ONE_DAY = _number(Fraction(1))


def _name(name: str, position: int) -> _Term:
    close = _Term("close")
    if name == "returns":
        yesterday = _period("delay", [close], _ONE_DAY, position)
        return _add([_divide(close, yesterday), _number(Fraction(-1))])
    if name == "value":
        return _multiply([close, _Term("volume")])
    if name not in _INPUTS:
        raise FormulaError(f"unknown input {name!r} at character {position}")
    return _Term(name)


def _call(name: str, arguments: list[_Term], position: int) -> _Term:
    def require_count(count: int) -> None:
        if len(arguments) != count:
            raise FormulaError(
                f"{name} at character {position} takes {count} arguments, got {len(arguments)}"
            )

    if name in _CHOOSERS:
        if len(arguments) < 2:
            raise FormulaError(f"{name} at character {position} takes two or more arguments")
        return _choose(name, arguments)
    if name in _SINGLE:
        require_count(1)
        if arguments[0].is_number:
            raise FormulaError(f"{name} at character {position} needs an input, not a number")
        return _Term(name, (arguments[0],))
    if name == "delta":
        require_count(2)
        before = _period("delay", arguments[:1], arguments[1], position)
        return _add([arguments[0], _negate(before)])
    if name in _PERIOD_OPERATORS:
        require_count(_PERIOD_OPERATORS[name][0] + 1)
        return _period(name, arguments[:-1], arguments[-1], position)
    raise FormulaError(f"unknown operator {name!r} at character {position}")


def _period(name: str, arguments: Sequence[_Term], days: _Term, position: int) -> _Term:
    shortest = _PERIOD_OPERATORS[name][1]
    if (
        not days.is_number
        or days.number.denominator != 1
        or not shortest <= days.number <= _MAX_DAYS
    ):
        raise FormulaError(
            f"the period of {name} at character {position} must be a whole number "
            f"from {shortest} to {_MAX_DAYS}"
        )
    if any(argument.is_number for argument in arguments):
        raise FormulaError(f"{name} at character {position} needs an input, not a number")
    if days.number == 1 and name in _SAME_FOR_ONE_DAY:
        return arguments[0]
    ordered = sorted(arguments, key=_write) if name in _SYMMETRIC else arguments
    return _Term(name, tuple(ordered), days=int(days.number))


def _choose(name: str, arguments: Iterable[_Term]) -> _Term:
    flat: dict[str, _Term] = {}
    for argument in arguments:
        for term in argument.children if argument.operator == name else (argument,):
            flat[_write(term)] = term
    terms = tuple(flat[text] for text in sorted(flat))
    if all(term.is_number for term in terms):
        pick: Callable[..., Fraction] = max if name == "max" else min
        return _number(pick(term.number for term in terms))
    return terms[0] if len(terms) == 1 else _Term(name, terms)


def _negate(term: _Term) -> _Term:
    return _multiply([_number(Fraction(-1)), term])


def _split(term: _Term) -> tuple[Fraction, tuple[_Term, ...]]:
    """숫자 계수와, 계수를 뗀 곱하는 것들. 더하기는 앞 항의 계수가 1이 되게 나눈다."""
    if term.is_number:
        return term.number, ()
    if term.operator == "*":
        first, *others = term.children
        return (first.number, tuple(others)) if first.is_number else (Fraction(1), term.children)
    if term.operator == "+":
        share = _leading_share(term)
        return share, (term if share == 1 else _scale_sum(term, 1 / share),)
    return Fraction(1), (term,)


def _leading_share(term: _Term) -> Fraction:
    """계수를 뗀 글이 가장 앞인 항의 계수."""
    parts = [_split(child) for child in term.children if not child.is_number]
    return min(parts, key=lambda part: _write(_join(Fraction(1), part[1])))[0]


def _scale_sum(term: _Term, share: Fraction) -> _Term:
    return _add([_join(share * part[0], part[1]) for part in map(_split, term.children)])


def _join(share: Fraction, factors: Sequence[_Term]) -> _Term:
    """계수와 곱하는 것들을 잇는다. 더하기 하나에 곱한 계수는 안으로 나눠 준다."""
    if not factors:
        return _number(share)
    if share == 0:
        raise FormulaError("a formula must not multiply by zero")
    if len(factors) == 1:
        if share == 1:
            return factors[0]
        if factors[0].operator == "+":
            return _scale_sum(factors[0], share)
    ordered = sorted(factors, key=_write)
    return _Term("*", (*(() if share == 1 else (_number(share),)), *ordered))


def _add(terms: Iterable[_Term]) -> _Term:
    constant = Fraction(0)
    shares: dict[tuple[_Term, ...], Fraction] = {}
    for term in terms:
        for part in term.children if term.operator == "+" else (term,):
            share, factors = _split(part)
            if factors:
                shares[factors] = shares.get(factors, Fraction(0)) + share
            else:
                constant += share
    joined = [_join(share, factors) for factors, share in shares.items() if share]
    if any(term.operator == "+" for term in joined):
        # 합친 계수가 1이 되면 묶여 있던 더하기가 풀려 나온다.
        return _add([*joined, _number(constant)])
    joined.sort(key=_write)
    if constant or not joined:
        joined.append(_number(constant))
    return joined[0] if len(joined) == 1 else _Term("+", tuple(joined))


def _multiply(terms: Iterable[_Term]) -> _Term:
    share = Fraction(1)
    factors: list[_Term] = []
    for term in terms:
        own_share, own_factors = _split(term)
        share *= own_share
        factors.extend(own_factors)
    return _join(share, factors)


def _divide(top: _Term, bottom: _Term) -> _Term:
    top_share, top_factors = _split(top)
    bottom_share, bottom_factors = _split(bottom)
    if bottom_share == 0:
        raise FormulaError("a formula must not divide by zero")
    share = top_share / bottom_share
    if not bottom_factors:
        return _join(share, top_factors)
    ratio = _Term("/", (_join(Fraction(1), top_factors), _join(Fraction(1), bottom_factors)))
    return _join(share, (ratio,))


def _without_outer_numbers(term: _Term) -> _Term:
    """맨 바깥에 더하거나 곱한 숫자를 뗀다. 순위와 모델이 배우는 것이 달라지지 않는다."""
    if term.operator == "+":
        term = _add([child for child in term.children if not child.is_number])
    _, factors = _split(term)
    joined = _join(Fraction(1), factors) if factors else term
    # 계수를 떼면 더하기가 드러나 그 안에 숫자가 있을 수 있다.
    return joined if joined == term else _without_outer_numbers(joined)


# 글로 쓰기와 재기


@lru_cache(maxsize=65_536)
def _write(term: _Term) -> str:
    if term.is_number:
        return _write_number(term.number)
    parts = [_write(child) for child in term.children]
    if term.operator in ("+", "*", "/"):
        return f"({f' {term.operator} '.join(parts)})"
    if term.days:
        parts.append(str(term.days))
    return f"{term.operator}({', '.join(parts)})" if parts else term.operator


def _write_number(value: Fraction) -> str:
    scaled = value * 10**6
    if scaled.denominator != 1:
        return f"({value.numerator} / {value.denominator})"
    return format((Decimal(scaled.numerator) / 10**6).normalize(), "f")


def _names(term: _Term) -> Iterable[str]:
    yield term.operator
    for child in term.children:
        yield from _names(child)


@lru_cache(maxsize=4_096)
def _external_names(node: Node) -> frozenset[str]:
    if not node.children:
        return frozenset({node.operator}) if node.operator in EXTERNAL_INPUTS else frozenset()
    return frozenset().union(*(_external_names(child) for child in node.children))


def _has_input(term: _Term) -> bool:
    return any(name in _INPUTS for name in _names(term))


def _distinct_parts(term: _Term) -> int:
    """서로 다른 마디의 수. 같은 가지를 여러 번 적어도 한 번 센다."""
    seen: set[_Term] = set()
    waiting = [term]
    while waiting:
        part = waiting.pop()
        if part not in seen:
            seen.add(part)
            waiting.extend(part.children)
    return len(seen)


def _depth(term: _Term) -> int:
    return 1 + max(map(_depth, term.children), default=0)


def _days_back(term: _Term) -> int:
    """그날보다 며칠 앞까지 보는지."""
    inner = max(map(_days_back, term.children), default=0)
    if term.operator == "delay":
        # 그날 거래가 없었으면 더 거슬러 올라간다.
        return inner + term.days + MAX_STALE_DAYS
    if term.operator == "rank":
        # 순위를 매길 종목을 고르는 데 필요한 날이다.
        return max(inner, RANK_DAYS - 1)
    if term.operator == "ema":
        return inner + EMA_WINDOW_MULTIPLE * term.days - 1
    return inner + max(term.days - 1, 0)


def _scale_power(term: _Term) -> int | None:
    """분할하면 배율의 몇 제곱으로 바뀌는지. 숫자 0은 무엇과도 맞아 None이다."""
    if term.is_number:
        return 0 if term.number else None
    if not term.children:
        return _INPUTS[term.operator]
    powers = [_scale_power(child) for child in term.children]
    if term.operator in _SCALE_FREE:
        return 0
    if term.operator in ("*", "covariance"):
        return sum(power or 0 for power in powers)
    if term.operator == "/":
        return (powers[0] or 0) - (powers[1] or 0)
    known = {power for power in powers if power is not None}
    if len(known) > 1:
        raise FormulaError(f"{_write(term)} mixes prices, volumes and plain numbers")
    power = known.pop()
    if term.operator == "log" and power:
        raise FormulaError(f"{_write(term)} needs a ratio, not a price or a volume")
    return power


def _build(term: _Term, built: dict[tuple[_Term, bool], Node], *, is_revisited: bool) -> Node:
    """똑같은 가지를 하나로 묶은 나무."""
    key = (term, is_revisited)
    if key not in built:
        inside = is_revisited or term.days > 0
        children = tuple(_build(child, built, is_revisited=inside) for child in term.children)
        is_rank = term.operator == "rank"
        built[key] = Node(
            operator=term.operator,
            children=children,
            scale_power=_scale_power(term) or 0,
            uses_market=is_rank or any(child.uses_market for child in children),
            ranks_levels=(is_rank and children[0].scale_power != 0)
            or any(child.ranks_levels for child in children),
            days=term.days,
            number=float(term.number),
            is_revisited=is_revisited,
        )
    return built[key]
