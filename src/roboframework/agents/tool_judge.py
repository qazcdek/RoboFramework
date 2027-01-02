"""코드 툴의 검사: 가짜 자료로 컨테이너마다의 물음을 만들고, 돌아온 숫자를 밖에서 견준다.

부품을 부르거나 가져오지 않는다. 컨테이너에 묻는 일은 받은 함수(ask)가 한다.

@doc: knowledge/semantic/design/EngineAgents.md#193-무엇을-묻고-어떻게-견주나
"""

import math
import random
from collections.abc import Callable, Hashable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from roboframework.agents.tool_files import ToolExample
from roboframework.models.fake_market import FakeMarket, make_fake_market

# 창보다 더 두는 날. 바깥 입력과 지수가 첫 7일에 비므로 그보다 길어야 한다.
_EXTRA_DAYS = 15
_TOLERANCE = 1e-9

type Value = float | tuple[float, ...] | None
# 물음 하나의 답. 종목의 자리(종목군에 하나인 통계량이면 하나뿐인 열쇠)마다의 값이다.
type Values = Mapping[Hashable, Value]


class PartRejected(Exception):
    """부품을 거절한다. reason은 까닭의 이름이고, stderr는 안에서 나온 믿지 않는 글이다.

    @doc: knowledge/semantic/design/EngineAgents.md#196-실패와-다시-하기
    """

    def __init__(self, reason: str, stderr: str = "") -> None:
        super().__init__(reason)
        self.reason = reason
        self.stderr = stderr


@dataclass(frozen=True)
class Seeds:
    """설정값 한 벌의 검사에 쓰는 씨앗: 기준 자료, 그날 뒤를 다시 뽑는 것, 묻는 차례를 섞는 것.

    @doc: knowledge/semantic/design/EngineAgents.md#193-무엇을-묻고-어떻게-견주나
    """

    market: int
    redraw: int
    order: int


@dataclass(frozen=True)
class Question:
    """하루를 묻는 줄 하나와, 답의 차례대로의 열쇠.

    @doc: knowledge/semantic/design/EngineAgents.md#193-무엇을-묻고-어떻게-견주나
    """

    message: Mapping[str, Any]
    keys: tuple[Hashable, ...]


# 컨테이너 하나에 물음들을 차례로 묻고 답을 돌려주는 함수. 첫 인자는 19.3의 번호다.
type Ask = Callable[[int, Sequence[Question]], Sequence[Values]]


def describe_question(example: ToolExample) -> dict[str, Any]:
    """컨테이너마다 처음 묻는 줄.

    @doc: knowledge/semantic/design/EngineAgents.md#192-안에서-도는-것과-밖에서-하는-것
    """
    return {"type": "describe", "params": dict(example.params)}


def check_description(answer: Mapping[str, Any], kind: str, example: ToolExample) -> None:
    """부품이 밝힌 것이 tool.json과 같은지 본다. 다르면 PartRejected.

    @doc: knowledge/semantic/design/EngineAgents.md#192-안에서-도는-것과-밖에서-하는-것
    """
    expected = {
        "kind": kind,
        "window": example.window,
        "length": example.length,
        "external_inputs": list(example.external_inputs),
        "indexes": list(example.indexes),
    }
    if set(answer) != set(expected):
        raise PartRejected("bad_answer")
    for name, value in expected.items():
        given = answer[name]
        # 1과 true와 1.0은 파이썬에서 같으므로 종류까지 본다.
        if type(given) is not type(value):
            raise PartRejected("describe_mismatch")
        if isinstance(given, list):
            # 이름을 어떤 차례로 말해도 뜻은 같다. 겹친 이름은 tool.json에 없으므로 여기서 다르다.
            given = sorted(given) if all(isinstance(item, str) for item in given) else None
        if given != value:
            raise PartRejected("describe_mismatch")


def read_values(answer: Mapping[str, Any], question: Question, length: int | None) -> Values:
    """답 하나를 검사해 열쇠마다의 값으로 바꾼다. 모양이 틀리면 PartRejected.

    @doc: knowledge/semantic/design/EngineAgents.md#192-안에서-도는-것과-밖에서-하는-것
    """
    values = answer.get("values")
    if set(answer) != {"values"} or not isinstance(values, list):
        raise PartRejected("bad_answer")
    if len(values) != len(question.keys):
        raise PartRejected("bad_answer")
    return {
        key: _read_value(value, length) for key, value in zip(question.keys, values, strict=True)
    }


def check_example(kind: str, example: ToolExample, seeds: Seeds, ask: Ask) -> None:
    """설정값 한 벌을 컨테이너 일곱에 묻고 견준다. 처음 걸린 까닭으로 PartRejected를 낸다.

    @doc: knowledge/semantic/design/EngineAgents.md#193-무엇을-묻고-어떻게-견주나
    """
    maker = _Maker(kind, example)
    first = example.window - 1
    days = range(first, first + _EXTRA_DAYS + 1)
    middle, before_last = first + _EXTRA_DAYS // 2, days[-2]
    market = make_fake_market(seeds.market, days.stop)
    answers = _check_order(maker, market, days, middle, seeds, ask)

    redrawn = make_fake_market(
        seeds.market, days.stop, redraw_after=middle, redraw_seed=seeds.redraw
    )
    (seen,) = ask(4, [maker.make(redrawn, middle)])
    _require(seen == answers[middle], "looks_ahead")

    # 가운데 날을 먼저 물어 앞의 컨테이너와 다르게 보이지 않게 한다.
    asked = (middle, first, before_last)
    cut = [maker.make(market.cut(day - first, day + 1), first) for day in asked]
    for day, seen in zip(asked, ask(5, cut), strict=True):
        _require(seen == answers[day], "outside_window")

    split = [maker.make(market.split_at(max(day - example.window // 2, 1)), day) for day in asked]
    for day, seen in zip(asked, ask(6, split), strict=True):
        _require(_is_close(seen, answers[day]), "split")

    # 뒤집으면 그날 뒤에 상장하는 종목이 맨 뒤로 가고, 기준의 마지막 종목이 맨 앞에 온다.
    last = len(market.prices) - 1
    moved = [
        maker.make(market.list_later(day).backwards(), day, name=lambda index: last - index)
        for day in asked
    ]
    for day, seen in zip(asked, ask(7, moved), strict=True):
        _require(_is_close(seen, answers[day]), "stock_order")


def _check_order(
    maker: "_Maker", market: FakeMarket, days: range, middle: int, seeds: Seeds, ask: Ask
) -> dict[int, Values]:
    """1~3: 날과 종목의 차례를 바꿔 모든 날을 묻는다. 기준이 되는 날마다의 값을 돌려준다."""
    # 4와 견줄 가운데 날을 맨 먼저 묻는다. 부품은 첫 물음에서 어느 컨테이너인지 모른다.
    repeated, *seen = ask(1, [maker.make(market, day) for day in (middle, *days)])
    answers = dict(zip(days, seen, strict=True))
    if all(value is None for values in seen for value in values.values()):
        raise PartRejected("never_value")
    _require(repeated == answers[middle], "not_repeatable")
    rng = random.Random(seeds.order)
    for step, asked, reorder in (
        (2, days[::-1], lambda indexes: indexes[::-1]),
        (3, rng.sample(days, len(days)), lambda indexes: rng.sample(indexes, len(indexes))),
    ):
        questions = [maker.make(market, day, reorder=reorder) for day in asked]
        for day, values in zip(asked, ask(step, questions), strict=True):
            _require(values == answers[day], "not_repeatable")
    return answers


@dataclass(frozen=True)
class _Maker:
    """한 설정값의 물음을 만든다."""

    kind: str
    example: ToolExample

    def make(
        self,
        market: FakeMarket,
        position: int,
        *,
        reorder: Callable[[list[int]], list[int]] = list,
        name: Callable[[int], int] = int,
    ) -> Question:
        """그날의 물음. reorder는 종목을 묻는 차례를, name은 그 시장의 자리를 기준 자료의 자리로 바꾼다."""
        order = [index for index, bars in enumerate(market.prices) if bars[position] is not None]
        if self.kind != "universe":
            order = reorder(order)
        message = {
            "type": "values",
            "params": dict(self.example.params),
            "window": self.example.window,
            "stocks": [self._stock(market, index) for index in range(len(market.prices))],
            "position": position,
            "order": order,
        }
        keys = ("universe",) if self.kind == "universe" else tuple(name(index) for index in order)
        return Question(message, keys)

    def _stock(self, market: FakeMarket, index: int) -> dict[str, Any]:
        return {
            "closes": [None if bar is None else bar[3] for bar in market.prices[index]],
            "volumes": list(market.volumes[index]),
            "splits": [
                [day, factor.numerator, factor.denominator]
                for day, factor in enumerate(market.factors[index])
                if factor != 1
            ],
            "external": {
                name: [
                    None if value is None else float(value) for value in market.external[index][name]
                ]
                for name in self.example.external_inputs
            },
        }


def _read_value(value: object, length: int | None) -> Value:
    if value is None:
        return None
    if isinstance(value, list):
        numbers = tuple(_read_number(item) for item in value)
        # 안쪽 도우미는 수가 아닌 값을 빈 묶음으로 알린다.
        if length is None or len(numbers) != length:
            raise PartRejected("bad_value")
        return numbers
    number = _read_number(value)
    if length is not None:
        raise PartRejected("bad_value")
    return number


def _read_number(value: object) -> float:
    if type(value) not in (int, float):
        raise PartRejected("bad_answer")
    try:
        number = float(value)  # type: ignore[arg-type]
    except OverflowError:
        raise PartRejected("bad_answer") from None
    if not math.isfinite(number):
        raise PartRejected("bad_answer")
    return number


def _is_close(seen: Values, base: Values) -> bool:
    if seen.keys() != base.keys():
        return False
    for key, value in seen.items():
        other = base[key]
        if value is None or other is None:
            if value is not other:
                return False
            continue
        ones = value if isinstance(value, tuple) else (value,)
        others = other if isinstance(other, tuple) else (other,)
        if not all(
            math.isclose(one, two, rel_tol=_TOLERANCE, abs_tol=_TOLERANCE * 1e-3)
            for one, two in zip(ones, others, strict=True)
        ):
            return False
    return True


def _require(is_met: bool, reason: str) -> None:
    if not is_met:
        raise PartRejected(reason)
