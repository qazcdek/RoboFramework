"""새 부품을 등록하기 전의 자동 검사.

@doc: knowledge/semantic/design/Features.md#84-자동-검사
@doc: knowledge/semantic/design/Models.md#114-부품의-판과-코드
"""

import ast
import builtins
import codecs
import collections.abc
import inspect
import io
import itertools
import math
import random
import statistics
import sys
import time
import tokenize
import warnings
from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import ProcessPoolExecutor
from dataclasses import replace
from datetime import date, timedelta
from decimal import Decimal
from multiprocessing import get_context
from pathlib import Path
from types import (
    AsyncGeneratorType,
    CodeType,
    CoroutineType,
    FrameType,
    GeneratorType,
    ModuleType,
    TracebackType,
)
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
from .fake_market import FakeMarket, make_fake_market

def _public_names(module: ModuleType) -> frozenset[str]:
    return frozenset(name for name in dir(module) if not name.startswith("_"))


# 부품이 쓸 수 있는 모듈과 그 안의 이름. 허락한 모듈도 sys 같은 다른 모듈을 품고 있어 이름까지 정한다.
# math와 itertools는 다른 모듈을 품지 않는 C 모듈이다.
_ALLOWED_MODULES: dict[str, frozenset[str]] = {
    "__future__": frozenset({"annotations"}),
    "abc": frozenset({"ABC", "abstractmethod"}),
    "collections": frozenset({"ChainMap", "Counter", "OrderedDict", "defaultdict", "deque"}),
    "collections.abc": frozenset(collections.abc.__all__),
    "dataclasses": frozenset({"dataclass", "field"}),
    "enum": frozenset({"Enum", "IntEnum", "StrEnum", "auto", "unique"}),
    "itertools": _public_names(itertools),
    "json": frozenset({"JSONDecodeError", "dumps", "loads"}),
    "math": _public_names(math),
    "statistics": frozenset(statistics.__all__),
    "types": frozenset({"MappingProxyType"}),
    "typing": frozenset(
        {
            "Annotated",
            "Any",
            "Callable",
            "ClassVar",
            "Dict",
            "Final",
            "FrozenSet",
            "Generic",
            "Iterable",
            "Iterator",
            "List",
            "Literal",
            "Mapping",
            "NamedTuple",
            "Optional",
            "Protocol",
            "Self",
            "Sequence",
            "Set",
            "Tuple",
            "TypeVar",
            "Union",
            "cast",
            "final",
            "override",
        }
    ),
}
# 기본 제공 부품만 더 쓰는 이름. 글자로 적은 이름의 값을 읽는 함수다.
_INNER_NAMES = {"dataclasses": frozenset({"asdict", "replace"})}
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
# 부품이 쓸 수 있는 내장 이름. 예외는 Exception의 하위 클래스를 모두 쓴다.
_ALLOWED_BUILTINS = {
    "False",
    "None",
    "NotImplemented",
    "True",
    "abs",
    "all",
    "any",
    "bool",
    "bytearray",
    "bytes",
    "callable",
    "classmethod",
    "complex",
    "dict",
    "divmod",
    "enumerate",
    "filter",
    "float",
    "format",
    "frozenset",
    "int",
    "isinstance",
    "issubclass",
    "iter",
    "len",
    "list",
    "map",
    "max",
    "min",
    "next",
    "object",
    "pow",
    "property",
    "range",
    "repr",
    "reversed",
    "round",
    "set",
    "slice",
    "sorted",
    "staticmethod",
    "str",
    "sum",
    "super",
    "tuple",
    "type",
    "zip",
} | {
    name
    for name, value in vars(builtins).items()
    if isinstance(value, type) and issubclass(value, Exception)
}
_FORBIDDEN_BUILTINS = vars(builtins).keys() - _ALLOWED_BUILTINS
_ALLOWED_DUNDER_NAMES = {"__all__", "__name__", "__slots__"}
# 부품의 클래스가 정의할 수 있는 특수 메서드. 클래스를 만드는 일에 끼어드는 것(__new__, __prepare__ 등)과
# 남의 계산에 끼어드는 것(__rsub__, __index__ 등)은 없다.
_ALLOWED_DUNDER_METHODS = {
    "__bool__",
    "__call__",
    "__contains__",
    "__eq__",
    "__ge__",
    "__getitem__",
    "__gt__",
    "__hash__",
    "__init__",
    "__iter__",
    "__le__",
    "__len__",
    "__lt__",
    "__next__",
    "__post_init__",
    "__repr__",
    "__str__",
}
# 글자로 적은 속성 이름을 읽는 메서드와, 실행 중인 코드의 안쪽을 여는 속성(gi_frame, f_globals 등).
_FORBIDDEN_ATTRIBUTES = {"format", "format_map"} | {
    name
    for kind in (
        AsyncGeneratorType,
        CodeType,
        CoroutineType,
        FrameType,
        GeneratorType,
        TracebackType,
    )
    for name in dir(kind)
    if name.startswith(("ag_", "co_", "cr_", "f_", "gi_", "tb_"))
}

# 파이썬 문법의 마디마다 이름을 글자로 담는 칸. 이름의 규칙은 모두 _find_names가 여기서 모은 것을 본다.
# 여기 없는 마디는 거절하므로, 새 파이썬이 더한 문법이 검사를 비켜 가지 못한다.
_NAME_FIELDS: dict[str, tuple[str, ...]] = {
    "AsyncFunctionDef": ("name",),
    "Attribute": ("attr",),
    "ClassDef": ("name",),
    "ExceptHandler": ("name",),
    "FunctionDef": ("name",),
    "Global": ("names",),
    "ImportFrom": ("module",),
    "MatchAs": ("name",),
    "MatchClass": ("kwd_attrs",),
    "MatchMapping": ("rest",),
    "MatchStar": ("name",),
    "Name": ("id",),
    "Nonlocal": ("names",),
    "ParamSpec": ("name",),
    "TypeVar": ("name",),
    "TypeVarTuple": ("name",),
    "alias": ("name", "asname"),
    "arg": ("arg",),
    "keyword": ("arg",),
}
_NODES_WITHOUT_NAMES = frozenset(
    """
    Add And AnnAssign Assert Assign AsyncFor AsyncWith AugAssign Await BinOp BitAnd BitOr
    BitXor BoolOp Break Call Compare Constant Continue Del Delete Dict DictComp Div Eq Expr
    FloorDiv For FormattedValue GeneratorExp Gt GtE If IfExp Import In Invert Is IsNot
    JoinedStr LShift Lambda List ListComp Load Lt LtE MatMult Match MatchOr MatchSequence
    MatchSingleton MatchValue Mod Module Mult NamedExpr Not NotEq NotIn Or Pass Pow RShift
    Raise Return Set SetComp Slice Starred Store Sub Subscript Try TryStar Tuple TypeAlias
    UAdd USub UnaryOp While With Yield YieldFrom arguments comprehension match_case withitem
    """.split()
)

# 부품 하나인 소스의 한도. 외운 답의 표를 숨기지 못하게 개수가 아니라 길이로 센다.
_MAX_SOURCE_BYTES = 32_768
_MAX_NUMBER_LENGTH = 400
_MAX_TEXT_BYTES = 2_000
_MAX_NAMES_BYTES = 2_000
_MAX_ITEMS = 64

_STOCKS = 12
_EXTRA_DAYS = 15
_PATH_DAYS = 40
_FIRST_DAY = date(2020, 1, 1)
_SEED = 20_261_217

# 부품의 답. 예측 대상과 구조는 줄마다의 값이다.
type _Answer = float | None | tuple[float, ...]


class PartCheckError(ValueError):
    """부품이 자동 검사를 통과하지 못함. 소스 검사의 거절이면 code가 까닭의 이름이다.

    @doc: knowledge/semantic/design/Features.md#84-자동-검사
    """

    def __init__(self, message: str, *, code: str | None = None) -> None:
        super().__init__(message)
        self.code = code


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
        raise PartCheckError(f"{part.name}: {error}", code=error.code) from error
    except Exception as error:
        # 부품의 코드가 무슨 예외를 내든 등록하지 않을 이유 하나로 알린다.
        raise PartCheckError(f"{part.name} failed: {error!r}") from error
    elapsed = time.monotonic() - started
    if elapsed > time_limit:
        raise PartCheckError(f"{part.name}: took {elapsed:.1f}s, limit is {time_limit}s")


def check_part_source(source: str, *, package: str = "") -> None:
    """부품의 소스가 허락한 모듈과 이름만 쓰는지 본다. 어기면 PartCheckError.

    글을 읽기만 하고 가져오거나 실행하지 않는다. 실수를 잡는 첫 거름이고, 막는 것은 격리다.
    package는 기본 제공 부품의 패키지 이름이고, 에이전트의 부품은 비워 둔다.

    @doc: knowledge/semantic/design/Features.md#84-자동-검사
    """
    try:
        _check_text(source, package)
    except PartCheckError:
        raise
    except Exception as error:
        # 깊이 겹친 글이나 읽을 수 없는 글자로 검사가 죽지 않게, 무슨 오류든 읽지 못한 글로 본다.
        raise PartCheckError(
            f"the source cannot be read: {type(error).__name__}", code="source_syntax"
        ) from error


def _check_text(source: str, package: str) -> None:
    is_builtin = package in _INNER_MODULES
    if not is_builtin and len(source) > _MAX_SOURCE_BYTES:
        raise PartCheckError(
            f"the source is longer than {_MAX_SOURCE_BYTES} bytes", code="source_too_big"
        )
    # 홀로 선 \r은 줄바꿈으로도 아닌 것으로도 읽혀, 글자 방식을 적은 줄을 숨길 수 있다.
    if "\r" in source.replace("\r\n", "\n"):
        raise PartCheckError("the source must not have a lone carriage return", code="source_syntax")
    data = source.encode("utf-8")
    # 파이썬은 첫 두 줄에 적힌 글자 방식으로 파일을 읽는다. 다르게 적으면 여기서 본 글과 달라진다.
    encoding, _ = tokenize.detect_encoding(io.BytesIO(data).readline)
    if codecs.lookup(encoding).name != "utf-8":
        raise PartCheckError(f"the source must be utf-8, not {encoding}", code="source_syntax")
    with warnings.catch_warnings():
        # "\\d" 같은 글의 경고가 부르는 쪽에 나가거나 오류로 바뀌지 않게 한다.
        warnings.simplefilter("ignore")
        nodes = list(ast.walk(ast.parse(source)))
    names = _find_names(nodes)
    if not is_builtin:
        _check_size(len(data), nodes, names)
    modules: dict[str, str] = {}
    dataclass_names: dict[str, str] = {}
    for node in nodes:
        if isinstance(node, ast.Import):
            for alias in node.names:
                _add_module(modules, alias)
        elif isinstance(node, ast.ImportFrom):
            _check_import_from(node, package)
            if node.module == "dataclasses":
                dataclass_names |= {a.asname or a.name: a.name for a in node.names}
    _check_dataclasses(nodes, modules, dataclass_names)
    _check_type_calls(nodes)
    _check_self(nodes, names)
    _check_names(names)
    owners = {id(node.value) for node in nodes if isinstance(node, ast.Attribute)}
    for node in nodes:
        if isinstance(node, ast.Name):
            if node.id in modules and id(node) not in owners:
                raise PartCheckError(
                    f"must use the module {node.id} only as {node.id}.<name>",
                    code="name_not_allowed",
                )
        elif isinstance(node, ast.Attribute):
            _check_attribute(node, modules, package)
        elif isinstance(node, ast.ClassDef):
            if any(keyword.arg in (None, "metaclass") for keyword in node.keywords):
                raise PartCheckError("must not choose a metaclass", code="name_not_allowed")
        elif isinstance(node, ast.MatchClass):
            raise PartCheckError("must not use a class pattern in match", code="private_attribute")


def _find_names(nodes: Sequence[ast.AST]) -> list[tuple[ast.AST, str, str]]:
    """소스에 적힌 모든 이름을 (마디, 칸, 이름)으로 모은다. 모르는 마디나 글자 칸이 있으면 거절한다."""
    found = []
    for node in nodes:
        kind = type(node).__name__
        fields = _NAME_FIELDS.get(kind, ())
        if not fields and kind not in _NODES_WITHOUT_NAMES:
            raise PartCheckError(f"must not use the syntax {kind}", code="name_not_allowed")
        if isinstance(node, ast.Constant):
            continue
        for field, value in ast.iter_fields(node):
            for item in value if isinstance(value, list) else (value,):
                if isinstance(item, str):
                    if field not in fields:
                        raise PartCheckError(
                            f"must not use the syntax {kind}.{field}", code="name_not_allowed"
                        )
                    found.append((node, field, item))
    return found


def _check_names(names: Sequence[tuple[ast.AST, str, str]]) -> None:
    """모든 이름에 같은 규칙을 건다. 속성과 가져오는 이름은 저마다의 규칙이 보고, 클래스 꼴은 통째로 거절한다."""
    for node, field, name in names:
        if isinstance(node, ast.Attribute | ast.ImportFrom | ast.MatchClass) or (
            isinstance(node, ast.alias) and field == "name"
        ):
            continue
        if isinstance(node, ast.keyword):
            if name.startswith("_"):
                raise PartCheckError(
                    f"must not use the private argument {name}", code="private_attribute"
                )
        elif isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef) and name.startswith("__"):
            if name not in _ALLOWED_DUNDER_METHODS:
                raise PartCheckError(f"must not define {name}", code="name_not_allowed")
        else:
            _check_name(name)


def _check_dataclasses(
    nodes: Sequence[ast.AST], modules: Mapping[str, str], names: Mapping[str, str]
) -> None:
    """dataclass와 field를 정해진 자리에서만 쓴다. 다른 데서 쓰면 칸의 이름을 코드로 돌린다.

    dataclass는 class 문에 바로 붙은 장식이고, field는 그 class 문 바로 안의 `이름: 타입 = field(…)`이다.
    names는 dataclasses에서 가져온 이름마다의 본래 이름이다.
    """

    def name_of(node: ast.AST) -> str | None:
        if isinstance(node, ast.Name):
            return names.get(node.id)
        if isinstance(node, ast.Attribute) and _module_of(node.value, modules) == "dataclasses":
            return node.attr
        return None

    decorators, fields = set(), set()
    for node in nodes:
        if not isinstance(node, ast.ClassDef) or not node.decorator_list:
            continue
        # 마지막 장식이 클래스에 바로 붙는다. 앞의 장식은 다른 장식이 준 것을 받는다.
        last = node.decorator_list[-1]
        decorator = last.func if isinstance(last, ast.Call) else last
        decorators.add(id(decorator))
        if name_of(decorator) != "dataclass":
            # dataclass가 아니면 Field가 클래스에 그대로 남아 꺼낼 수 있다.
            continue
        made = set()
        for item in node.body:
            if (
                isinstance(item, ast.AnnAssign)
                and isinstance(item.target, ast.Name)
                and isinstance(item.value, ast.Call)
                and name_of(item.value.func) == "field"
            ):
                # dataclass는 글로 적은 타입을 풀어 읽는다. "dataclasses.KW_ONLY"면 Field가 남는다.
                if any(
                    isinstance(part, ast.JoinedStr)
                    or (isinstance(part, ast.Constant) and isinstance(part.value, str))
                    for part in ast.walk(item.annotation)
                ):
                    raise PartCheckError(
                        f"must not write text in the type of the field {item.target.id}",
                        code="name_not_allowed",
                    )
                fields.add(id(item.value.func))
                made.add(item.target.id)
        # dataclass가 거두어 가기 앞의 class 문의 몸에서는 그 이름이 Field다.
        read = made & _read_in_class_body(node) if made else set()
        if read:
            raise PartCheckError(
                f"must not read the field {min(read)} in the class body", code="name_not_allowed"
            )
    for node in nodes:
        name = name_of(node)
        if name == "dataclass" and id(node) not in decorators:
            raise PartCheckError(
                "must use dataclass only as the decorator right above a class",
                code="name_not_allowed",
            )
        if name == "field" and id(node) not in fields:
            raise PartCheckError(
                "must use field only as <name>: <type> = field(...) right inside a dataclass",
                code="name_not_allowed",
            )


def _read_in_class_body(owner: ast.ClassDef) -> set[str]:
    """class 문의 몸이 돌 때 읽는 이름. 함수의 몸은 나중에 돌고 클래스의 이름을 보지 못하므로 뺀다."""
    read = set()
    waiting: list[ast.AST] = list(owner.body)
    while waiting:
        node = waiting.pop()
        if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load):
            read.add(node.id)
        inside: list[ast.AST] = []
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            inside = list(node.body)
        elif isinstance(node, ast.Lambda):
            inside = [node.body]
        skipped = {id(item) for item in inside}
        waiting.extend(item for item in ast.iter_child_nodes(node) if id(item) not in skipped)
    return read


def _check_type_calls(nodes: Sequence[ast.AST]) -> None:
    """type은 type(x)를 견주는 데만 쓴다. 클래스를 만들거나 클래스의 클래스를 꺼내지 못한다."""
    compared = {
        id(side.func)
        for node in nodes
        if isinstance(node, ast.Compare)
        for side in (node.left, *node.comparators)
        if isinstance(side, ast.Call)
        and len(side.args) == 1
        and not isinstance(side.args[0], ast.Starred)
        and not side.keywords
    }
    if any(
        isinstance(node, ast.Name) and node.id == "type" and id(node) not in compared
        for node in nodes
    ):
        raise PartCheckError("must use type only to compare type(x)", code="name_not_allowed")


def _check_self(
    nodes: Sequence[ast.AST], names: Sequence[tuple[ast.AST, str, str]]
) -> None:
    """self와 cls는 class 문 바로 안의 함수의 첫 인자로만 만든다. 다른 것을 담아 속성을 바꾸지 못한다."""
    firsts = set()
    for node in nodes:
        if isinstance(node, ast.ClassDef):
            for item in node.body:
                if isinstance(item, ast.FunctionDef | ast.AsyncFunctionDef):
                    arguments = [*item.args.posonlyargs, *item.args.args]
                    firsts |= {id(argument) for argument in arguments[:1]}
    for node, _, name in names:
        if name not in ("self", "cls") or isinstance(node, ast.Attribute):
            continue
        is_read = isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load)
        if not is_read and id(node) not in firsts:
            raise PartCheckError(
                "self and cls must be the first argument of a method", code="name_not_allowed"
            )


def _check_size(
    size: int, nodes: Sequence[ast.AST], names: Sequence[tuple[ast.AST, str, str]]
) -> None:
    """소스에 표를 숨길 만한 자리의 길이를 잰다."""
    numbers = texts = 0
    different = {name for _, _, name in names}
    for node in nodes:
        if isinstance(node, ast.Constant):
            if isinstance(node.value, str):
                texts += len(node.value.encode("utf-8", "surrogatepass"))
            elif isinstance(node.value, bytes):
                texts += len(node.value)
            else:
                # 수는 한 줄에 적히므로 칸의 차이가 적힌 글자 수다.
                numbers += (node.end_col_offset or 0) - node.col_offset
            continue
        if isinstance(node, ast.expr | ast.pattern) and any(
            isinstance(value, list) and len(value) > _MAX_ITEMS
            for _, value in ast.iter_fields(node)
        ):
            raise PartCheckError(
                f"one expression has more than {_MAX_ITEMS} items", code="too_many_constants"
            )
    for what, length, limit in (
        ("source bytes", size, _MAX_SOURCE_BYTES),
        ("numbers", numbers, _MAX_NUMBER_LENGTH),
        ("texts", texts, _MAX_TEXT_BYTES),
        ("names", sum(len(name.encode("utf-8")) for name in different), _MAX_NAMES_BYTES),
    ):
        if length > limit:
            code = "source_too_big" if what == "source bytes" else "too_many_constants"
            raise PartCheckError(f"the {what} are too long: {length}, limit is {limit}", code=code)


def _check_source(part: Part) -> None:
    """부품의 소스 파일을 찾아 check_part_source로 본다."""
    module = inspect.getmodule(type(part))
    path = inspect.getsourcefile(type(part))
    if module is None or path is None:
        raise PartCheckError("the source file cannot be found")
    package = module.__package__ or ""
    # read_text는 줄바꿈을 바꿔 읽어 홀로 선 \r을 가린다.
    check_part_source(Path(path).read_bytes().decode("utf-8"), package=package)


def _names_of(module: str, package: str) -> frozenset[str]:
    """그 패키지의 부품이 그 모듈에서 쓸 수 있는 이름."""
    if module not in _ALLOWED_MODULES:
        raise PartCheckError(f"must not import {module}", code="module_not_allowed")
    extra = _INNER_NAMES.get(module, frozenset()) if package in _INNER_MODULES else frozenset()
    return _ALLOWED_MODULES[module] | extra


def _add_module(modules: dict[str, str], alias: ast.alias) -> None:
    """import 한 줄이 만드는 이름과 모듈을 적는다."""
    _names_of(alias.name, "")
    # import collections.abc는 collections를, import collections.abc as c는 collections.abc를 담는다.
    name = alias.asname or alias.name.partition(".")[0]
    module = alias.name if alias.asname else name
    if modules.setdefault(name, module) != module:
        raise PartCheckError(f"must not import two modules as {name}", code="name_not_allowed")


def _check_import_from(node: ast.ImportFrom, package: str) -> None:
    source = node.module or ""
    if node.level:
        inner = _INNER_MODULES.get(package, set())
        if node.level != 1 or source not in inner:
            raise PartCheckError(
                f"must not import {'.' * node.level}{source}", code="module_not_allowed"
            )
        for alias in node.names:
            if alias.name.startswith(("_", "*")) or alias.name in sys.stdlib_module_names:
                raise PartCheckError(
                    f"must not import {alias.name} from .{source}", code="name_not_allowed"
                )
        return
    allowed = _ALLOWED_NAMES.get(source)
    if allowed is None:
        allowed = _names_of(source, package)
    for alias in node.names:
        if alias.name not in allowed:
            raise PartCheckError(
                f"must not import {alias.name} from {source}", code="name_not_allowed"
            )


def _check_name(name: str) -> None:
    # 가려진 이름인지 진짜 내장 함수인지 가리지 않고 같은 이름이면 거절한다.
    if name in _FORBIDDEN_BUILTINS and name not in _ALLOWED_DUNDER_NAMES:
        raise PartCheckError(f"must not use {name}", code="name_not_allowed")
    if name.startswith("__") and name not in _ALLOWED_DUNDER_NAMES:
        raise PartCheckError(f"must not use {name}", code="name_not_allowed")


def _check_attribute(node: ast.Attribute, modules: Mapping[str, str], package: str) -> None:
    owner = node.value
    if node.attr.startswith("_") and not (
        node.attr == "__init__"
        and isinstance(owner, ast.Call)
        and isinstance(owner.func, ast.Name)
        and owner.func.id == "super"
    ):
        raise PartCheckError(
            f"must not use the private attribute {node.attr}", code="private_attribute"
        )
    module = _module_of(owner, modules)
    if module is not None:
        inner = f"{module}.{node.attr}" in _ALLOWED_MODULES
        if not inner and node.attr not in _names_of(module, package):
            raise PartCheckError(f"must not use {module}.{node.attr}", code="name_not_allowed")
    elif node.attr in _FORBIDDEN_ATTRIBUTES:
        raise PartCheckError(f"must not use the attribute {node.attr}", code="name_not_allowed")
    if not isinstance(node.ctx, ast.Load) and not (
        isinstance(owner, ast.Name) and owner.id == "self"
    ):
        raise PartCheckError(
            f"must not change the attribute {node.attr} of another object", code="name_not_allowed"
        )


def _module_of(node: ast.expr, modules: Mapping[str, str]) -> str | None:
    """그 식이 가리키는 모듈의 이름. 모듈이 아니면 None."""
    if isinstance(node, ast.Name):
        return modules.get(node.id)
    # 두 겹까지만 본다(collections.abc). 끝까지 따라가면 긴 줄에서 검사가 죽는다.
    if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name):
        name = f"{modules.get(node.value.id)}.{node.attr}"
        return name if name in _ALLOWED_MODULES else None
    return None


# 종목의 지난 자료를 받는 부품


def _make_market(window: int) -> FakeMarket:
    return make_fake_market(_SEED, window + _EXTRA_DAYS, stocks=_STOCKS)


def _tracks(market: FakeMarket) -> list[StockTrack]:
    """한 시장의 종목들. 가짜 시장에는 날짜가 없어 정해 둔 날부터 하루씩 붙인다."""
    days = [_FIRST_DAY + timedelta(days=offset) for offset in range(market.days)]
    calendar = Calendar(days)
    tracks = [
        StockTrack(
            AlignedSeries(
                calendar,
                DailySeries(
                    days=days,
                    volumes=[None if volume is None else Decimal(volume) for volume in volumes],
                    share_factors=factors,
                    external=external,
                    **{
                        name: [None if bar is None else Decimal(bar[i]) for bar in bars]
                        for i, name in enumerate(("opens", "highs", "lows", "closes"))
                    },
                ),
            )
        )
        for bars, volumes, factors, external in zip(
            market.prices, market.volumes, market.factors, market.external, strict=True
        )
    ]
    MarketTrack(tracks, indexes=_AnyIndex(market.index))
    return tracks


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


def _change_after(market: FakeMarket, position: int) -> FakeMarket:
    """그날 뒤의 값을 모두 다르게 바꾼 시장. 새로 뽑으면 우연히 같은 값이 남을 수 있어 곱해서 바꾼다."""
    cut = position + 1
    return replace(
        market,
        prices=tuple(
            row[:cut]
            + tuple(
                None if bar is None else (bar[0] * 3, bar[1] * 3, bar[2] * 3, bar[3] * 3)
                for bar in row[cut:]
            )
            for row in market.prices
        ),
        volumes=tuple(
            row[:cut] + tuple(None if v is None else v * 7 for v in row[cut:])
            for row in market.volumes
        ),
        index=market.index[:cut] + tuple(None if v is None else v * 3 for v in market.index[cut:]),
        external=tuple(
            {
                name: values[:cut] + tuple(None if v is None else v * 5 + 2 for v in values[cut:])
                for name, values in columns.items()
            }
            for columns in market.external
        ),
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
    if type(window) is not int or window < 1:
        raise PartCheckError(f"window must be a positive int, got {window!r}")
    if isinstance(part, Feature):
        require_name(part.column(params), "column name")
    elif part.size(params) < 1:
        raise PartCheckError("size must be at least 1")
    market = _make_market(window)
    tracks = _watch(_tracks(market), declared, asked)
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
    changed = _watch(
        _tracks(_change_after(market, middle).cut(first, market.days)), declared, asked
    )
    split = _watch(
        _tracks(market.split_at(max(middle - window // 2, 1))), declared, asked
    )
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
        backwards = _watch(_tracks(market.backwards()), declared, asked)
        listed_later = _watch(_tracks(market.list_later(middle)), declared, asked)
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
    tracks = _watch(_tracks(_make_market(part.window(params))), declared, asked)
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
    tracks = _tracks(_make_market(window))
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
