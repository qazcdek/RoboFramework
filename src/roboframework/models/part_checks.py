"""새 부품을 등록하기 전의 자동 검사.

@doc: knowledge/semantic/design/Features.md#84-자동-검사
"""

import ast
import inspect
import math
import random
import time
from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass, replace
from datetime import date, timedelta
from decimal import Decimal
from fractions import Fraction
from multiprocessing import get_context
from pathlib import Path
from typing import cast

from roboframework.features import (
    Column,
    ColumnScope,
    DailySeries,
    ExampleDay,
    Feature,
    FeatureDay,
    FittedFeature,
    FloatSequence,
    Parameters,
    Part,
    PartChoice,
    PartKind,
    SequenceFeature,
    StockFeature,
    StockHistory,
    Target,
    TrainingExamples,
    UniverseFeature,
    UniverseRule,
    find_part,
    register_part,
)
from roboframework.features.formula_text import BLOCKED_INPUTS, EXTERNAL_INPUTS
from roboframework.features.fundamental_inputs import FUNDAMENTAL_INPUTS, fundamentals_blocked
from roboframework.features.history import StockTrack
from roboframework.features.market_track import MarketTrack
from roboframework.features.series import AlignedSeries, Calendar

from ._checks import require_name
from .architecture import (
    Architecture,
    choose_architecture_device,
    fit_architecture,
    load_architecture,
)
from .devices import Device
from .experiment_folder import check_model_files

_ALLOWED_MODULES = {
    "abc",
    "collections",
    "collections.abc",
    "dataclasses",
    "enum",
    "itertools",
    "json",
    "math",
    "statistics",
    "types",
    "typing",
}
# 패키지 맨 위에서 가져올 수 있는, 부품을 만드는 데 쓰는 이름. 저장 함수 등은 파일에 닿는다.
_ALLOWED_NAMES = {
    "roboframework.features": {
        "Column",
        "ColumnScope",
        "DataKind",
        "ExampleDay",
        "FeatureDay",
        "FittedFeature",
        "PairForm",
        "ParameterSpec",
        "Parameters",
        "PartChoice",
        "SequenceFeature",
        "StockFeature",
        "StockHistory",
        "Target",
        "TrainingExamples",
        "UniverseFeature",
        "UniverseRule",
        "daily_slope",
        "pair_values",
        "register_part",
        "standard_ranks",
    },
    "roboframework.models": {"Architecture", "FittedModel"},
}
# 패키지 안의 기본 제공 부품은 맨 위에서 가져오면 서로 물리므로, 계산만 하는 모듈을 직접 가져온다.
_INNER_MODULES = {
    "roboframework.features": {
        "formula_text",
        "fundamental_inputs",
        "history",
        "pairs",
        "parts",
        "table",
        "windows",
    },
    "roboframework.models": {
        "_checks",
        "_least_squares",
        "_ranks",
        "_time_blocks",
        "_torch",
        "_xgboost",
        "architecture",
        "devices",
        "universe_return",
    },
}
_FORBIDDEN_NAMES = {
    "__builtins__",
    "__import__",
    "compile",
    "eval",
    "exec",
    "getattr",
    "globals",
    "locals",
    "open",
    "setattr",
    "vars",
}

_STOCKS = 12
_EXTRA_DAYS = 15
_PATH_DAYS = 40
_FIRST_DAY = date(2020, 1, 1)
_SEED = 20_261_217

# 부품의 답. 예측 대상과 구조는 줄마다의 값이다.
type _Answer = float | None | tuple[float, ...]


class PartCheckError(ValueError):
    """부품이 자동 검사를 통과하지 못함.

    @doc: knowledge/semantic/design/Features.md#84-자동-검사
    """


def add_part(
    part: Part, examples: Sequence[Mapping[str, object]], *, time_limit: float = 60.0
) -> None:
    """검사하고 통과하면 부품을 목록에 넣는다.

    @doc: knowledge/semantic/design/Features.md#84-자동-검사
    """
    check_part(part, examples, time_limit=time_limit)
    register_part(part)


def check_part(
    part: Part, examples: Sequence[Mapping[str, object]], *, time_limit: float = 60.0
) -> None:
    """가짜 자료로 부품이 규칙을 지키는지 본다. 어기면 PartCheckError.

    @doc: knowledge/semantic/design/Features.md#84-자동-검사
    """
    if not isinstance(part, Part):
        raise TypeError(f"part must be Part, got {type(part).__name__}")
    if not examples:
        raise ValueError("examples must have at least one set of params")
    started = time.monotonic()
    try:
        require_name(part.name, "part name")
        _check_source(part)
        for example in examples:
            params = part.normalize(example)
            if isinstance(part, Architecture):
                _check_architecture(part, params)
            elif isinstance(part, Target):
                _check_target(part, params)
            elif isinstance(part, FittedFeature):
                _check_fitted_feature(part, params)
            elif isinstance(part, Feature | UniverseRule):
                _check_history_part(part, params)
            else:
                raise PartCheckError("part must be one of the four kinds")
    except PartCheckError as error:
        raise PartCheckError(f"{part.name}: {error}") from error
    except Exception as error:
        # 부품의 코드가 무슨 예외를 내든 등록하지 않을 이유 하나로 알린다.
        raise PartCheckError(f"{part.name} failed: {error!r}") from error
    elapsed = time.monotonic() - started
    if elapsed > time_limit:
        raise PartCheckError(f"{part.name}: took {elapsed:.1f}s, limit is {time_limit}s")


def _check_source(part: Part) -> None:
    """부품의 소스 파일이 허락한 모듈만 가져오는지 본다."""
    module = inspect.getmodule(type(part))
    path = inspect.getsourcefile(type(part))
    if module is None or path is None:
        raise PartCheckError("the source file cannot be found")
    package = module.__package__ or ""
    for node in ast.walk(ast.parse(Path(path).read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            for alias in node.names:
                _require_allowed(alias.name)
        elif isinstance(node, ast.ImportFrom):
            _check_import_from(node, package)
        elif isinstance(node, ast.Name) and node.id in _FORBIDDEN_NAMES:
            raise PartCheckError(f"must not use {node.id}")
        elif isinstance(node, ast.Attribute) and not _is_open_attribute(node):
            raise PartCheckError(f"must not use the private attribute {node.attr}")


def _check_import_from(node: ast.ImportFrom, package: str) -> None:
    if node.level:
        inner = _INNER_MODULES.get(package, set())
        if node.level != 1 or node.module not in inner:
            raise PartCheckError(f"must not import {'.' * node.level}{node.module or ''}")
        return
    source = node.module or ""
    if source not in _ALLOWED_NAMES:
        _require_allowed(source)
        return
    for alias in node.names:
        if alias.name not in _ALLOWED_NAMES[source]:
            raise PartCheckError(f"must not import {alias.name} from {source}")


def _require_allowed(module: str) -> None:
    if module not in _ALLOWED_MODULES:
        raise PartCheckError(f"must not import {module}")


def _is_open_attribute(node: ast.Attribute) -> bool:
    """밑줄로 시작하지 않거나 자기 것인 속성이면 참."""
    if not node.attr.startswith("_"):
        return True
    owner = node.value
    if isinstance(owner, ast.Call) and node.attr == "__init__":
        return isinstance(owner.func, ast.Name) and owner.func.id == "super"
    return isinstance(owner, ast.Name) and owner.id in ("self", "cls")


# 종목의 지난 자료를 받는 부품


@dataclass(frozen=True, slots=True)
class _Market:
    """가짜 종목들의 가격, 거래량, 주식 수 배율. 가격이 None이면 거래가 없던 날이다."""

    # 하루의 값은 (시가, 고가, 저가, 종가)다.
    prices: list[list[tuple[int, int, int, int] | None]]
    volumes: list[list[int]]
    factors: list[list[Fraction]]
    # 지수의 종가. 부품이 어느 이름을 물어도 이 값을 준다.
    index: list[float | None]
    # 종목마다 시세 밖의 입력(Features.md 11.1). 수량은 그날의 주식 수로 적은 값이다.
    external: list[dict[str, list[Decimal | None]]]

    def tracks(self, first: int = 0) -> list[StockTrack]:
        """first번째 날부터의 자료만 있는, 한 시장의 종목들."""
        days = [_FIRST_DAY + timedelta(days=offset) for offset in range(len(self.prices[0]))]
        calendar = Calendar(days[first:])
        tracks = [
            StockTrack(
                AlignedSeries(
                    calendar,
                    DailySeries(
                        days=days[first:],
                        volumes=[
                            None if bar is None else Decimal(volume)
                            for bar, volume in zip(bars[first:], volumes[first:], strict=True)
                        ],
                        share_factors=factors[first:],
                        external={name: values[first:] for name, values in external.items()},
                        **{
                            name: [None if bar is None else Decimal(bar[i]) for bar in bars[first:]]
                            for i, name in enumerate(("opens", "highs", "lows", "closes"))
                        },
                    ),
                )
            )
            for bars, volumes, factors, external in zip(
                self.prices, self.volumes, self.factors, self.external, strict=True
            )
        ]
        MarketTrack(tracks, indexes=_AnyIndex(tuple(self.index[first:])))
        return tracks

    def backwards(self) -> "_Market":
        """종목의 순서만 거꾸로인 시장."""
        return _Market(
            self.prices[::-1], self.volumes[::-1], self.factors[::-1], self.index, self.external[::-1]
        )


class _AnyIndex(Mapping[str, Sequence[float | None]]):
    """어느 지수 이름에도 같은 가짜 종가를 준다."""

    def __init__(self, closes: tuple[float | None, ...]) -> None:
        self._closes = closes

    def __getitem__(self, name: str) -> Sequence[float | None]:
        return self._closes

    def __contains__(self, name: object) -> bool:
        return isinstance(name, str)

    def __iter__(self):  # type: ignore[no-untyped-def]
        return iter(())

    def __len__(self) -> int:
        return 0


def _make_market(days: int) -> _Market:
    rng = random.Random(_SEED)
    prices: list[list[tuple[int, int, int, int] | None]] = []
    volumes, factors = [], []
    # 종목의 가짜 값이 바뀌지 않게 지수는 따로 뽑는다.
    index_rng = random.Random(_SEED + 1)
    level, index = 2_500.0, []
    for _ in range(days):
        level *= 1 + index_rng.gauss(0, 0.01)
        index.append(None if index_rng.random() < 0.02 else round(level, 2))
    for stock in range(_STOCKS):
        price = 10_000_000.0
        row: list[tuple[int, int, int, int] | None] = []
        for _ in range(days):
            opened = price * (1 + rng.gauss(0, 0.01))
            price *= 1 + rng.gauss(0, 0.02)
            high = max(opened, price) * (1 + abs(rng.gauss(0, 0.01)))
            low = min(opened, price) * (1 - abs(rng.gauss(0, 0.01)))
            # 짝수로 두면 2:1 분할 뒤의 가격도 정수라 값이 정확히 같다.
            bar = tuple(2 * round(value / 2) for value in (opened, high, low, price))
            row.append(None if stock % 3 == 0 and rng.random() < 0.05 else bar)
        prices.append(row)
        volumes.append([rng.randrange(1_000, 100_000) for _ in range(days)])
        factors.append([Fraction(1)] * days)
    return _Market(prices, volumes, factors, index, _make_external(days))


def _make_external(days: int) -> list[dict[str, list[Decimal | None]]]:
    """시세 밖의 가짜 입력. 종목의 가짜 시세가 바뀌지 않게 따로 뽑는다. 빈값과 0, 음수가 섞인다."""
    rng = random.Random(_SEED + 2)
    external = []
    for _ in range(_STOCKS):
        columns: dict[str, list[Decimal | None]] = {}
        for name, power in EXTERNAL_INPUTS.items():
            values: list[Decimal | None] = []
            for _ in range(days):
                draw = rng.random()
                if draw < 0.03:
                    values.append(None)
                elif draw < 0.06:
                    values.append(Decimal(0))
                elif not power:
                    values.append(Decimal(rng.randrange(1, 10_000)) / 100_000)
                elif name.endswith("_net"):
                    values.append(Decimal(2 * rng.randrange(-50_000, 50_000)))
                else:
                    values.append(Decimal(2 * rng.randrange(1_000, 500_000)))
            columns[name] = values
        external.append(columns)
    # 분기 재무의 분자와 분모(Features.md 12.8). 앞의 입력이 바뀌지 않게 따로 뽑는다. 금액이라 분할과 상관없다.
    rng = random.Random(_SEED + 3)
    for columns in external:
        for name in sorted(FUNDAMENTAL_INPUTS):
            values = []
            for _ in range(days):
                draw = rng.random()
                if draw < 0.03:
                    values.append(None)
                elif draw < 0.05:
                    values.append(Decimal(rng.randrange(-1_000, 1)))
                elif name.endswith("denominator") or name.startswith("fundamental_g1"):
                    values.append(Decimal(rng.randrange(1, 10**9)))
                else:
                    values.append(Decimal(rng.randrange(-10**8, 10**8)))
            columns[name] = values
    return external


def _change_after(market: _Market, position: int) -> _Market:
    """그날 뒤의 값을 모두 다르게 바꾼 시장."""
    cut = position + 1
    return _Market(
        [
            row[:cut] + [None if bar is None else tuple(v * 3 for v in bar) for bar in row[cut:]]
            for row in market.prices
        ],
        [row[:cut] + [value * 7 for value in row[cut:]] for row in market.volumes],
        market.factors,
        market.index[:cut] + [None if v is None else v * 3 for v in market.index[cut:]],
        [
            {
                name: values[:cut] + [None if v is None else v * 5 + 2 for v in values[cut:]]
                for name, values in columns.items()
            }
            for columns in market.external
        ],
    )


def _list_later(market: _Market, position: int) -> _Market:
    """그날 뒤에야 처음 거래되는 종목 셋을 맨 앞에 더한 시장."""
    cut = position + 1
    return _Market(
        [[None] * cut + row[cut:] for row in market.prices[:3]] + market.prices,
        market.volumes[:3] + market.volumes,
        market.factors[:3] + market.factors,
        market.index,
        [
            {name: [None] * cut + values[cut:] for name, values in columns.items()}
            for columns in market.external[:3]
        ]
        + market.external,
    )


def _split_at(market: _Market, position: int) -> _Market:
    """모든 종목이 그날 2:1로 분할한 시장."""
    return _Market(
        [
            [
                bar if bar is None or i < position else tuple(value // 2 for value in bar)
                for i, bar in enumerate(row)
            ]
            for row in market.prices
        ],
        [
            [v if i < position else v * 2 for i, v in enumerate(row)]
            for row in market.volumes
        ],
        [[Fraction(2) if i == position else f for i, f in enumerate(r)] for r in market.factors],
        market.index,
        # 수량은 그날의 주식 수로 오므로 분할한 날부터 두 배다. 잔고율은 그대로다.
        [
            {
                name: [
                    v if v is None or i < position or not EXTERNAL_INPUTS.get(name, 0) else v * 2
                    for i, v in enumerate(values)
                ]
                for name, values in columns.items()
            }
            for columns in market.external
        ],
    )


class _WatchedInputs(Mapping[str, list[float | None]]):
    """밝힌 바깥 입력만 보이는 열 묶음. 밝히지 않은 이름을 물으면 적어 두고 없는 열처럼 군다.

    부품이 그 물음의 예외를 삼켜도 적은 것은 남으므로 검사가 끝난 뒤 거절할 수 있다(Features.md 8.4).
    """

    def __init__(
        self, columns: Mapping[str, list[float | None]], declared: frozenset[str], asked: set[str]
    ) -> None:
        self._columns = columns
        self._declared = declared
        self._asked = asked

    def __getitem__(self, name: str) -> list[float | None]:
        if name not in self._declared:
            self._asked.add(name)
            raise KeyError(name)
        return self._columns[name]

    def __contains__(self, name: object) -> bool:
        if name not in self._declared:
            self._asked.add(str(name))
            return False
        return name in self._columns

    def __iter__(self):  # type: ignore[no-untyped-def]
        return (name for name in self._columns if name in self._declared)

    def __len__(self) -> int:
        return sum(1 for name in self._columns if name in self._declared)


def _declared_inputs(part: Feature | UniverseRule, params: Parameters) -> frozenset[str]:
    """부품이 밝힌 바깥 입력. 모르는 이름이나 막은 입력이면 PartCheckError."""
    names = part.external_inputs(params) if isinstance(part, Feature) else ()
    if isinstance(names, str) or not isinstance(names, tuple):
        raise PartCheckError(f"external_inputs must be a tuple of names, got {names!r}")
    declared = frozenset(names)
    unknown = sorted(
        name for name in declared if name not in EXTERNAL_INPUTS and name not in FUNDAMENTAL_INPUTS
    )
    if unknown:
        raise PartCheckError(f"external_inputs has unknown inputs {unknown}")
    for name in sorted(declared):
        if name in BLOCKED_INPUTS:
            raise PartCheckError(f"the input {name} is blocked: {BLOCKED_INPUTS[name]}")
    reason = fundamentals_blocked()
    if reason is not None and declared & FUNDAMENTAL_INPUTS:
        raise PartCheckError(f"the input {min(declared & FUNDAMENTAL_INPUTS)} is blocked: {reason}")
    return declared


def _watch(tracks: list[StockTrack], declared: frozenset[str], asked: set[str]) -> list[StockTrack]:
    """종목들의 바깥 입력을 밝힌 것만 보이게 바꾼다."""
    for track in tracks:
        track.aligned.external = _WatchedInputs(track.aligned.external, declared, asked)
    return tracks


def _require_declared(part_inputs: frozenset[str], asked: set[str]) -> None:
    undeclared = sorted(asked - part_inputs)
    if undeclared:
        raise PartCheckError(
            f"read the external inputs {undeclared} that external_inputs does not declare; "
            "declare every input the part reads"
        )


def _ask_history_part(
    part: Feature | UniverseRule,
    params: Parameters,
    tracks: Sequence[StockTrack],
    position: int,
    stock: int,
) -> _Answer:
    """그날의 값 하나. 종목군 전체의 통계량이면 stock은 쓰지 않는다."""
    window = part.window(params)

    def history(track: StockTrack) -> StockHistory:
        return StockHistory(track, position, window)

    if not isinstance(part, UniverseFeature):
        track = tracks[stock]
        if track.aligned.closes[position] is None:
            return None
        if isinstance(part, StockFeature):
            return _to_number(part.compute(history(track), params))
        if isinstance(part, SequenceFeature):
            return _to_path(part, params, part.compute(history(track), params))
        if isinstance(part, UniverseRule):
            return _to_number(part.score(history(track), params))
        raise PartCheckError("a feature must be StockFeature, SequenceFeature or UniverseFeature")
    histories = [
        history(track)
        for track in tracks
        if track.aligned.closes[position] is not None and part.is_ready(history(track), params)
    ]
    return _to_number(part.compute(histories, params)) if histories else None


def _check_history_part(part: Feature | UniverseRule, params: Parameters) -> None:
    declared = _declared_inputs(part, params)
    asked: set[str] = set()
    try:
        _check_history_values(part, params, declared, asked)
    except Exception:
        # 밝히지 않은 입력을 읽어 생긴 오류면 그 까닭을 먼저 알린다.
        _require_declared(declared, asked)
        raise
    _require_declared(declared, asked)


def _check_history_values(
    part: Feature | UniverseRule, params: Parameters, declared: frozenset[str], asked: set[str]
) -> None:
    window = part.window(params)
    if isinstance(window, bool) or not isinstance(window, int) or window < 1:
        raise PartCheckError(f"window must be a positive int, got {window!r}")
    if isinstance(part, Feature):
        require_name(part.column(params), "column name")
    elif part.size(params) < 1:
        raise PartCheckError("size must be at least 1")
    market = _make_market(window + _EXTRA_DAYS)
    tracks = _watch(market.tracks(), declared, asked)
    stocks = range(1) if isinstance(part, UniverseFeature) else range(_STOCKS)
    last = window + _EXTRA_DAYS - 1
    keys = [(position, stock) for position in range(window - 1, last + 1) for stock in stocks]
    answers = _check_order(
        keys, lambda key: _ask_history_part(part, params, tracks, key[0], key[1])
    )
    if all(answer is None for answer in answers.values()):
        raise PartCheckError("never gave a value")
    middle = window - 1 + _EXTRA_DAYS // 2
    first = middle + 1 - window
    changed = _watch(_change_after(market, middle).tracks(first), declared, asked)
    split = _watch(_split_at(market, max(middle - window // 2, 1)).tracks(), declared, asked)
    for stock in stocks:
        answer = answers[middle, stock]
        _require_same(
            answer,
            _ask_history_part(part, params, changed, middle - first, stock),
            "only the days of the window may change the value",
        )
        _require_close(
            answer,
            _ask_history_part(part, params, split, middle, stock),
            "a share split must not change the value",
        )
    if isinstance(part, UniverseFeature):
        _require_close(
            answers[middle, 0],
            _ask_history_part(part, params, tracks[::-1], middle, 0),
            "the order of stocks must not change the value",
        )
    else:
        backwards = _watch(market.backwards().tracks(), declared, asked)
        listed_later = _watch(_list_later(market, middle).tracks(), declared, asked)
        for stock in stocks:
            _require_close(
                answers[middle, stock],
                _ask_history_part(part, params, backwards, middle, _STOCKS - 1 - stock),
                "the order of stocks must not change the value",
            )
            _require_close(
                answers[middle, stock],
                _ask_history_part(part, params, listed_later, middle, stock + 3),
                "a stock that is listed later must not change the value",
            )
    key = (middle, stocks[-1])
    fresh = _in_new_process(_ask_fresh_history_part, part, dict(params), sorted(declared), *key)
    _require_same(answers[key], fresh, "a new process must give the same value")


def _ask_fresh_history_part(
    part: Feature | UniverseRule, params: Parameters, names: list[str], position: int, stock: int
) -> _Answer:
    # 막음은 지금 프로세스에서 이미 보았다. 새 프로세스는 바꾼 막음(시험의 monkeypatch)을 모른다.
    declared = frozenset(names)
    asked: set[str] = set()
    tracks = _watch(_make_market(part.window(params) + _EXTRA_DAYS).tracks(), declared, asked)
    try:
        answer = _ask_history_part(part, params, tracks, position, stock)
    except Exception:
        _require_declared(declared, asked)
        raise
    _require_declared(declared, asked)
    return answer


# 통계량 표를 받는 부품


def _make_examples(
    stock_columns: int,
    universe_columns: int,
    required: Sequence[PartChoice] = (),
    *,
    path_columns: int = 0,
) -> TrainingExamples:
    """이름에 뜻이 없는 열과, 부품이 밝힌 통계량의 열을 갖춘 가짜 자료."""
    rng = random.Random(_SEED)
    pools: dict[Column, Sequence[_Answer] | None] = {
        Column(f"stock_{number}", ColumnScope.STOCK): None for number in range(stock_columns)
    }
    pools |= {
        Column(f"universe_{number}", ColumnScope.UNIVERSE): None
        for number in range(universe_columns)
    }
    pools |= {
        Column(f"path_{number}", ColumnScope.SEQUENCE, _PATH_DAYS): None
        for number in range(path_columns)
    }
    for choice in required:
        normalized = choice.normalized(PartKind.FEATURE)
        feature = cast(Feature, find_part(PartKind.FEATURE, normalized.name))
        name = feature.column(normalized.params)
        column = Column(name, feature.scope)
        if isinstance(feature, SequenceFeature):
            length = feature.length(normalized.params)
            needs_scaling = feature.needs_scaling(normalized.params)
            column = Column(name, feature.scope, length, needs_scaling)
        pools[column] = _sample_values(feature, normalized.params)
    stock = [column for column in pools if column.scope is ColumnScope.STOCK]
    shared = [column for column in pools if column.scope is ColumnScope.UNIVERSE]

    paths = [column for column in pools if column.scope is ColumnScope.SEQUENCE]

    def draw(column: Column) -> float:
        pool = pools[column]
        return rng.gauss(0, 1) if pool is None else cast(float, rng.choice(pool))

    def draw_path(column: Column) -> FloatSequence:
        pool = pools[column]
        if pool is not None:
            return FloatSequence(cast(tuple[float, ...], rng.choice(pool)))
        steps = [rng.gauss(0, 1) for _ in range(column.length)]
        return FloatSequence(math.fsum(steps[: day + 1]) for day in range(column.length))

    columns = (*stock, *paths, *shared)
    days = []
    for _ in range(80):
        lines = [
            (tuple(draw(column) for column in stock), tuple(draw_path(column) for column in paths))
            for _ in range(25)
        ]
        # 첫 열이 크거나 흐름이 많이 오른 줄일수록 정답도 크게 해, 배울 것이 있게 한다.
        lines.sort(key=lambda line: (line[0], [path[-1] - path[0] for path in line[1]]))
        rows = tuple(values for values, _ in lines)
        day = FeatureDay(
            columns=columns,
            stock_rows=rows,
            universe_values=tuple(draw(c) for c in shared),
            sequences=tuple(sequences for _, sequences in lines) if paths else (),
        )
        targets = tuple(0.02 * (n / len(rows) - 0.5) + rng.gauss(0, 0.05) for n in range(len(rows)))
        days.append(ExampleDay(features=day, targets=targets))
    return TrainingExamples(columns=columns, horizon_days=5, days=tuple(days))


def _sample_values(feature: Feature, params: Parameters) -> list[_Answer]:
    """가짜 시세로 계산한 통계량의 값들."""
    window = feature.window(params)
    tracks = _make_market(window + _EXTRA_DAYS).tracks()
    stocks = range(1) if isinstance(feature, UniverseFeature) else range(_STOCKS)
    answers = [
        _ask_history_part(feature, params, tracks, position, stock)
        for position in range(window - 1, window + _EXTRA_DAYS)
        for stock in stocks
    ]
    return [answer for answer in answers if answer is not None]


def _target_examples(part: Target, params: Parameters) -> TrainingExamples:
    return _make_examples(3, 0, part.required_features(params))


def _reverse_rows(day: FeatureDay) -> FeatureDay:
    return replace(day, stock_rows=day.stock_rows[::-1], sequences=day.sequences[::-1])


def _label_fresh(part: Target, params: Parameters, number: int) -> _Answer:
    return _label(part, params, _target_examples(part, params).days[number])


def _label(part: Target, params: Parameters, example: ExampleDay) -> _Answer:
    return _to_rows(part.label(example.targets, example.features, params), example.features)


def _check_target(part: Target, params: Parameters) -> None:
    require_name(part.prediction_name(params), "prediction name")
    if part.horizon_days(params) < 1:
        raise PartCheckError("horizon_days must be at least 1")
    if part.answer_days(params) != part.horizon_days(params) + int(part.buys_at_next_open):
        raise PartCheckError("answer_days must follow from horizon_days and buys_at_next_open")
    days = _target_examples(part, params).days
    answers = _check_order(range(len(days)), lambda number: _label(part, params, days[number]))
    for number, example in enumerate(days):
        backwards = _reverse_rows(example.features)
        _require_close(
            answers[number],
            _to_rows(part.label(example.targets[::-1], backwards, params), backwards)[::-1],
            "the order of rows must not change the value",
        )
        if part.is_tradable:
            returns = part.to_returns(answers[number], example.features, params)
            _require_close(
                example.targets,
                _to_rows(returns, example.features),
                "to_returns must undo label",
            )
    fresh = _in_new_process(_label_fresh, part, dict(params), len(days) // 2)
    _require_same(answers[len(days) // 2], fresh, "a new process must give the same value")


def _fitted_examples(part: FittedFeature, params: Parameters) -> TrainingExamples:
    """부모의 열과, 이름에 뜻이 없는 열 하나를 갖춘 가짜 자료. 첫 부모가 클수록 정답도 크다."""
    parents = tuple(require_name(name, "parent column") for name in part.parents(params))
    if not parents or len(set(parents)) != len(parents):
        raise PartCheckError("parents must name at least one column without repeats")
    columns = tuple(Column(name, ColumnScope.STOCK) for name in (*parents, "stock_extra"))
    rng = random.Random(_SEED)
    days = []
    for _ in range(40):
        rows = tuple(tuple(rng.gauss(0, 1) for _ in columns) for _ in range(25))
        targets = tuple(0.02 * row[0] + rng.gauss(0, 0.05) for row in rows)
        day = FeatureDay(columns=columns, stock_rows=rows, universe_values=())
        days.append(ExampleDay(features=day, targets=targets))
    return TrainingExamples(columns=columns, horizon_days=5, days=tuple(days))


def _fit(part: FittedFeature, params: Parameters) -> tuple[tuple[str, float], ...]:
    fitted = part.fit(_fitted_examples(part, params), params)
    if not isinstance(fitted, Mapping) or not fitted:
        raise PartCheckError("fit must give a mapping with at least one number")
    return tuple(
        (require_name(name, "fitted name"), cast(float, _to_number(value)))
        for name, value in sorted(fitted.items())
    )


def _fit_and_apply(part: FittedFeature, params: Parameters, number: int) -> _Answer:
    fitted = dict(_fit(part, params))
    day = _fitted_examples(part, params).days[number].features
    return _to_rows(part.apply(day, fitted, params), day)


def _check_fitted_feature(part: FittedFeature, params: Parameters) -> None:
    require_name(part.column(params), "column name")
    if part.window(params) != 1:
        raise PartCheckError("a fitted feature does not read prices, so its window must be 1")
    fitted = _fit(part, params)
    if fitted != _fit(part, params):
        raise PartCheckError("fit must give the same numbers for the same examples")
    days = _fitted_examples(part, params).days
    numbers = dict(fitted)
    answers = _check_order(
        range(len(days)),
        lambda number: _to_rows(part.apply(days[number].features, numbers, params), days[number].features),
    )
    for number, example in enumerate(days):
        backwards = _reverse_rows(example.features)
        _require_close(
            answers[number],
            _to_rows(part.apply(backwards, numbers, params), backwards)[::-1],
            "the order of rows must not change the value",
        )
    fresh = _in_new_process(_fit_and_apply, part, dict(params), len(days) // 2)
    _require_same(answers[len(days) // 2], fresh, "a new process must give the same value")


def _accepted_examples(part: Architecture, params: Parameters) -> TrainingExamples:
    """구조가 받는 열을 갖춘 첫 가짜 자료."""
    required = part.required_features(params)
    # 밝힌 통계량만 받는 구조도 있으므로 그것만 있는 자료를 먼저 준다.
    shapes = [(0, 0, 0)] if required else []
    for stock, shared, paths in [*shapes, (3, 0, 0), (3, 1, 0), (3, 2, 0), (0, 0, 2), (3, 0, 2)]:
        examples = _make_examples(stock, shared, required, path_columns=paths)
        try:
            part.check_columns(examples.columns, params)
        except ValueError:
            continue
        return examples
    raise PartCheckError("no set of columns was accepted")


def _predict_from_files(
    part: Architecture,
    params: Parameters,
    files: Mapping[str, bytes],
    number: int,
    device: Device,
) -> _Answer:
    day = _accepted_examples(part, params).days[number].features
    return _to_rows(load_architecture(part, files, device).predict(day), day)


def _check_architecture(part: Architecture, params: Parameters) -> None:
    examples = _accepted_examples(part, params)
    device = choose_architecture_device(part).device
    fitted = fit_architecture(part, examples, params, 1, device)
    files = dict(fitted.to_files())
    check_model_files(files)
    if dict(fit_architecture(part, examples, params, 1, device).to_files()) != files:
        raise PartCheckError("the same examples and seed must give the same model")
    days = [example.features for example in examples.days]
    loaded = load_architecture(part, files, device)
    answers = _check_order(
        range(len(days)), lambda number: _to_rows(loaded.predict(days[number]), days[number])
    )
    for number, day in enumerate(days):
        _require_same(
            answers[number],
            _to_rows(fitted.predict(day), day),
            "a loaded model must predict the same",
        )
        _require_close(
            answers[number],
            _to_rows(loaded.predict(_reverse_rows(day)), day)[::-1],
            "the order of rows must not change the value",
            # Mac GPU에는 배정밀도가 없어, 줄의 자리에 따라 끝자리가 달라진다.
            relative=1e-5 if device is Device.MPS else 1e-9,
        )
    middle = len(days) // 2
    fresh = _in_new_process(_predict_from_files, part, dict(params), files, middle, device)
    _require_same(answers[middle], fresh, "a new process must give the same value")


# 공통


def _check_order[Key](
    keys: Sequence[Key], ask: Callable[[Key], _Answer]
) -> dict[Key, _Answer]:
    """차례로, 거꾸로, 섞어서 물어도 같은 답인지 본다."""
    answers = {key: ask(key) for key in keys}
    shuffled = random.Random(_SEED).sample(keys, len(keys))
    for order in (reversed(keys), shuffled):
        for key in order:
            _require_same(
                answers[key], ask(key), "the order of calls must not change the value"
            )
    return answers


def _in_new_process(function: Callable[..., _Answer], *args: object) -> _Answer:
    # 지금 프로세스에서 기억한 것이 남지 않게 복제(fork)가 아니라 새로 시작(spawn)한다.
    with ProcessPoolExecutor(max_workers=1, mp_context=get_context("spawn")) as pool:
        return pool.submit(function, *args).result()


def _to_number(value: object) -> float | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int | float) or not math.isfinite(value):
        raise PartCheckError(f"values must be finite numbers or None, got {value!r}")
    return float(value)


def _to_path(
    part: SequenceFeature, params: Parameters, values: Sequence[float] | None
) -> tuple[float, ...] | None:
    if values is None:
        return None
    numbers = tuple(_to_number(value) for value in values)
    if len(numbers) != part.length(params) or None in numbers:
        raise PartCheckError(f"must give {part.length(params)} finite numbers or None")
    return numbers


def _to_rows(values: Sequence[float], day: FeatureDay) -> tuple[float, ...]:
    numbers = tuple(_to_number(value) for value in values)
    if len(numbers) != len(day.stock_rows) or None in numbers:
        raise PartCheckError("must give one finite number per row")
    return numbers


def _require_same(one: _Answer, other: _Answer, rule: str) -> None:
    if one != other:
        raise PartCheckError(f"{rule}: {one} and {other}")


def _require_close(
    one: _Answer, other: _Answer, rule: str, *, relative: float = 1e-9
) -> None:
    ones = one if isinstance(one, tuple) else (one,)
    others = other if isinstance(other, tuple) else (other,)
    for a, b in zip(ones, others, strict=True):
        if a is None or b is None:
            _require_same(a, b, rule)
        elif not math.isclose(a, b, rel_tol=relative, abs_tol=relative * 1e-3):
            raise PartCheckError(f"{rule}: {a} and {b}")
