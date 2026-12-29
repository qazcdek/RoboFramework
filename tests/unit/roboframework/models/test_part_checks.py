"""부품의 자동 검사 테스트.

@doc: knowledge/semantic/design/Features.md#84-자동-검사
"""

import _ast
import ast
import importlib
import json
import re
import warnings
from pathlib import Path
from typing import Any

import pytest

from roboframework.features import Part, PartKind, find_part
from roboframework.models import (
    ExperimentError,
    PartCheckError,
    add_part,
    check_part,
    check_part_source,
    experiment_from_json,
)

_FEATURE = '''
import math
from roboframework.features import ParameterSpec, StockFeature

SEEN = []

class Gap(StockFeature):
    name = "{name}"
    parameters = {{"days": ParameterSpec(type=int, minimum=1)}}

    def column(self, params):
        return f"{name}_{{params['days']}}d"

    def window(self, params):
        return params["days"] + 21

    def compute(self, history, params):
        value = history.return_between(params["days"], 0)
        {body}
'''
_TARGET = '''
from roboframework.features import ParameterSpec, Target

class Scaled(Target):
    name = "{name}"
    parameters = {{"horizon_days": ParameterSpec(type=int, minimum=1)}}
    is_tradable = True

    def horizon_days(self, params):
        return params["horizon_days"]

    def prediction_name(self, params):
        return "scaled"

    def label(self, returns, day, params):
        return [value / (1 + row[0] ** 2) for value, row in zip(returns, day.stock_rows)]

    def to_returns(self, predictions, day, params):
        return [value * {body} for value, row in zip(predictions, day.stock_rows)]
'''
_ARCHITECTURE = '''
import json
from roboframework.models import Architecture, FittedModel

class Fit(FittedModel):
    def __init__(self, scale):
        self.scale = scale
        self.seen = []

    def predict(self, day):
        {body}

    def to_files(self):
        return {{"{file}": json.dumps(self.scale).encode()}}

class Simple(Architecture):
    name = "{name}"

    def check_columns(self, columns, params):
        pass

    def fit(self, examples, params, seed):
        return Fit(len(examples.days))

    def load(self, files):
        return Fit(json.loads(files["{file}"]) + {drift})
'''


# 통계량 설계 8.3절의 예: 변동성으로 나눈 수익률.
_PER_RISK = '''
from roboframework.features import ParameterSpec, PartChoice, Target

class PerRisk(Target):
    name = "{name}"
    parameters = {{
        "horizon_days": ParameterSpec(type=int, minimum=1),
        "volatility_days": ParameterSpec(type=int, minimum=3),
    }}
    is_tradable = True

    def required_features(self, params):
        return (PartChoice("volatility", {{"days": params["volatility_days"]}}),)

    def horizon_days(self, params):
        return params["horizon_days"]

    def prediction_name(self, params):
        return f"forward_return_per_risk_{{params['horizon_days']}}d"

    def label(self, returns, day, params):
        risks = day.stock_column(f"volatility_{{params['volatility_days']}}d")
        return [value / risk for value, risk in zip(returns, risks)]

    def to_returns(self, predictions, day, params):
        risks = day.stock_column(f"volatility_{{params['volatility_days']}}d")
        return [value * risk for value, risk in zip(predictions, risks)]
'''
_NAMED_COLUMN = '''
import json
from roboframework.features import PartChoice
from roboframework.models import Architecture, FittedModel

class Fit(FittedModel):
    def predict(self, day):
        return [-value for value in day.stock_column("volatility_60d")]

    def to_files(self):
        return {{"fit.json": b"1"}}

class LowRisk(Architecture):
    name = "{name}"

    def required_features(self, params):
        return (PartChoice("volatility", {{"days": 60}}),)

    def check_columns(self, columns, params):
        if [column.name for column in columns] != ["volatility_60d"]:
            raise ValueError("needs volatility_60d only")

    def fit(self, examples, params, seed):
        return Fit()

    def load(self, files):
        return Fit()
'''


class _Maker:
    """새 프로세스에서도 가져올 수 있는 모듈 파일로 부품을 만든다."""

    def __init__(self, folder: Path) -> None:
        self._folder = folder
        self._count = 0

    def make(self, source: str, class_name: str, **values: object) -> Part:
        self._count += 1
        name = f"made_{self._folder.name.replace('-', '_').lower()}_{self._count}"
        text = source.format(name=name, **values)
        (self._folder / f"{name}.py").write_text(text, encoding="utf-8")
        return getattr(importlib.import_module(name), class_name)()


@pytest.fixture
def maker(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> _Maker:
    """임시 폴더의 부품 만들기.

    @doc: knowledge/semantic/design/Features.md#84-자동-검사
    """
    monkeypatch.syspath_prepend(str(tmp_path))
    return _Maker(tmp_path)


class TestCheckPart:
    """check_part: 규칙을 어기는 부품을 찾는다.

    @doc: knowledge/semantic/design/Features.md#84-자동-검사
    """

    @pytest.mark.parametrize(
        ("kind", "name", "params"),
        [
            (PartKind.UNIVERSE, "top_trading_value", {"days": 60, "size": 200}),
            (PartKind.FEATURE, "momentum", {"days": 126, "skip_days": 21}),
            (PartKind.FEATURE, "volatility", {"days": 60}),
            (PartKind.FEATURE, "trading_value", {"days": 60}),
            (PartKind.FEATURE, "universe_return", {"days": 126}),
            (PartKind.FEATURE, "price_path", {"days": 60}),
            (PartKind.FEATURE, "trading_value_path", {"days": 60}),
            (PartKind.FEATURE, "formula_path", {"days": 20, "text": "open/mean(close,20)"}),
            (PartKind.FEATURE, "formula_path", {"days": 20, "text": "ts_rank(rank(low),9)"}),
            (PartKind.TARGET, "forward_return", {"horizon_days": 20}),
            (PartKind.TARGET, "forward_excess_return", {"horizon_days": 20}),
            (PartKind.TARGET, "forward_open_return", {"horizon_days": 1}),
            (PartKind.FEATURE, "market_trend", {"days": 30, "volatility_days": 20}),
            (PartKind.FEATURE, "market_volatility", {"days": 20}),
            (PartKind.FEATURE, "volatility_trend", {"short_days": 5, "long_days": 20}),
            (PartKind.FEATURE, "average_correlation", {"days": 20}),
            (PartKind.FEATURE, "cross_dispersion", {"days": 10}),
            (PartKind.FEATURE, "breadth_above_average", {"days": 20}),
            (PartKind.FEATURE, "turnover_heat", {"short_days": 5, "long_days": 30}),
            (PartKind.FEATURE, "limit_balance", {"days": 10}),
            (PartKind.FEATURE, "concentration", {"days": 10}),
            (PartKind.FEATURE, "market_volatility", {"days": 15, "index": "KOSPI"}),
            (PartKind.FEATURE, "volatility_x_return", {"market_days": 10, "days": 5}),
            (
                PartKind.FEATURE,
                "bear_variance_x_momentum",
                {"market_days": 20, "days": 20, "skip_days": 5},
            ),
            (
                PartKind.FEATURE,
                "turnover_heat_x_volatility",
                {"short_days": 5, "long_days": 30, "days": 10},
            ),
            (
                PartKind.FEATURE,
                "dispersion_x_momentum",
                {"market_days": 10, "days": 20, "skip_days": 5},
            ),
            (
                PartKind.FEATURE,
                "pair_deviation",
                {"first": "return_21d", "second": "volatility_60d", "form": "target_distance"},
            ),
            (PartKind.ARCHITECTURE, "rank_linear", {}),
            (PartKind.ARCHITECTURE, "rank_linear_with_average", {"uses_market_trend": False}),
            (PartKind.ARCHITECTURE, "rank_linear_with_average", {"uses_market_trend": True}),
            pytest.param(
                PartKind.ARCHITECTURE,
                "boosted_trees",
                {
                    "depth": 2,
                    "feature_share": 0.8,
                    "l2": 1.0,
                    "learning_rate": 0.1,
                    "max_trees": 50,
                    "min_rows_per_leaf": 20,
                    "row_share": 0.7,
                },
                marks=pytest.mark.xgboost_process,
            ),
        ],
    )
    def test_builtin_parts_pass(
        self, kind: PartKind, name: str, params: dict[str, object]
    ) -> None:
        check_part(find_part(kind, name), [params])

    def test_formula_passes(self) -> None:
        # 공개 알파 목록 5절의 10개.
        spread = "(max(high,delay(close,1)) - min(low,delay(close,1)))"
        texts = [
            "-ts_max(returns, 20)",
            "-mean(open/delay(close,1)-1, 20)",
            "-(delay(close,20)/delay(close,40)-1)",
            "close/ts_max(high,120)",
            "log(mean(volume,5)/mean(volume,60))",
            "ts_rank(volume/mean(volume,20),20) * ts_rank(-(close/delay(close,7)-1),8)",
            "-correlation(close, volume, 10)",
            "-mean((close-low)/(high-low), 5)",
            f"-(mean({spread},5)/mean({spread},60))",
            "(close-delay(close,60)) / sum(abs(delta(close,1)),60)",
            # 종목 사이의 순위가 안과 밖에 든 식(WorldQuant 3, 15, 88번).
            "-correlation(rank(open), rank(volume), 10)",
            "-sum(rank(correlation(rank(high), rank(volume), 3)), 3)",
            "min(rank(decay_linear(rank(open)+rank(low)-(rank(high)+rank(close)), 8)),"
            " ts_rank(decay_linear(correlation(ts_rank(close,8), ts_rank(mean(value,60),20), 8),"
            " 6), 2))",
            # 지수 평균(Features.md 9.8): RSI(14), MACD의 신호선, 순위 안의 지수 평균.
            "ema(max(delta(close,1),0),27)/ema(abs(delta(close,1)),27)",
            "ema(ema(close,12)/ema(close,26),9)",
            "-rank(ema(open/delay(close,1),5))",
        ]
        check_part(find_part(PartKind.FEATURE, "formula"), [{"text": text} for text in texts])

    @pytest.mark.parametrize(
        ("body", "message"),
        [
            # 앞서 본 값을 기억해 더한다.
            ("SEEN.append(value); return value and value + len(SEEN)", "order of calls"),
            # 안쪽 값을 꺼내면 그날 뒤를 볼 수 있다.
            (
                "closes = history._track.aligned.closes; "
                "return closes[min(history._position + 1, len(closes) - 1)]",
                "private attribute _track",
            ),
            ("return getattr(history, '_position')", "must not use getattr"),
            # 창보다 앞을 본다.
            ("return history.return_between(params['days'] + 1, 0)", "too short"),
            ("return math.nan", "finite"),
            ("return 'high'", "finite"),
            ("return None", "never gave"),
            ("open('x'); return value", "must not use open"),
        ],
    )
    def test_finds_broken_features(self, maker: _Maker, body: str, message: str) -> None:
        part = maker.make(_FEATURE, "Gap", body=body)
        with pytest.raises(PartCheckError, match=message):
            check_part(part, [{"days": 10}])

    @pytest.mark.parametrize(
        "line",
        [
            "import os",
            "import urllib.request",
            "from pathlib import Path",
            "from roboframework.storage import StorageError",
            "from roboframework.features.future import compute_future_returns",
            "from roboframework.features.history import StockTrack",
            "from roboframework.models.experiment_folder import Path",
            "from roboframework.models import experiment_folder",
            "from roboframework.models import load_experiment_model",
            "from roboframework.models import *",
            "import operator",
            "from roboframework.features import future",
            "import roboframework.features.future",
        ],
    )
    def test_finds_forbidden_imports(self, maker: _Maker, line: str) -> None:
        part = maker.make(f"{line}\n{_FEATURE}", "Gap", body="return value")
        with pytest.raises(PartCheckError, match="must not import"):
            check_part(part, [{"days": 10}])

    def test_finds_target_that_does_not_undo(self, maker: _Maker) -> None:
        check_part(maker.make(_TARGET, "Scaled", body="(1 + row[0] ** 2)"), [{"horizon_days": 5}])
        with pytest.raises(PartCheckError, match="undo"):
            check_part(
                maker.make(_TARGET, "Scaled", body="(2 + row[0] ** 2)"), [{"horizon_days": 5}]
            )

    @pytest.mark.parametrize(
        ("body", "file", "drift", "message"),
        [
            ("return [row[0] * self.scale for row in day.stock_rows]", "a.json", 0, None),
            ("return [row[0] * self.scale for row in day.stock_rows]", "a.json", 1, "loaded"),
            ("return [row[0] * self.scale for row in day.stock_rows]", "a.pkl", 0, "not allowed"),
            (
                "self.seen.append(day); return [len(self.seen) for row in day.stock_rows]",
                "a.json",
                0,
                "order of calls",
            ),
            ("return list(range(len(day.stock_rows)))", "a.json", 0, "order of rows"),
            ("return [0.0]", "a.json", 0, "per row"),
        ],
    )
    def test_architectures(
        self, maker: _Maker, body: str, file: str, drift: int, message: str | None
    ) -> None:
        part = maker.make(_ARCHITECTURE, "Simple", body=body, file=file, drift=drift)
        if message is None:
            check_part(part, [{}])
        else:
            with pytest.raises(PartCheckError, match=message):
                check_part(part, [{}])

    @pytest.mark.parametrize("leak", ["order", "split", "window"])
    def test_finds_leaks_that_the_source_hides(
        self, monkeypatch: pytest.MonkeyPatch, maker: _Maker, leak: str
    ) -> None:
        # 소스 검사를 지나친 부품도 값으로 찾아내는지 본다.
        checks = importlib.import_module("roboframework.models.part_checks")
        monkeypatch.setattr(checks, "_check_source", lambda part: None)
        body, message = {
            "order": ("return history._track.market_index + 1.0", "order of stocks"),
            "split": ("return history._track.aligned.closes[history._position]", "split"),
            "window": (
                "closes = history._track.aligned.closes; "
                "return closes[min(history._position + 1, len(closes) - 1)]",
                "only the days of the window",
            ),
        }[leak]
        with pytest.raises(PartCheckError, match=message):
            check_part(maker.make(_FEATURE, "Gap", body=body), [{"days": 10}])

    def test_time_limit(self) -> None:
        part = find_part(PartKind.ARCHITECTURE, "rank_linear")
        with pytest.raises(PartCheckError, match="limit"):
            check_part(part, [{}], time_limit=0.0)


class TestPartSource:
    """check_part_source: 글만 읽고 거절한다. 나쁜 소스는 문자열로만 두고 실행하지 않는다.

    @doc: knowledge/semantic/design/Features.md#84-자동-검사
    """

    @pytest.mark.parametrize(
        ("source", "message"),
        [
            # 허락한 모듈을 거쳐 다른 모듈에 닿는다.
            ('import statistics\nstatistics.sys.modules["os"]', "statistics.sys"),
            ("import statistics as s\ns.sys", "statistics.sys"),
            ("from collections import _sys", "import _sys from collections"),
            ("from statistics import sys", "import sys from statistics"),
            ("from collections import abc", "import abc from collections"),
            ("from math import *", r"import \* from math"),
            ("import json\njson.decoder.scanner", "json.decoder"),
            ("import json.decoder", "import json.decoder"),
            ("import collections.abc\ncollections.abc.sys", "collections.abc.sys"),
            ("import collections.abc as c\nc.sys", "collections.abc.sys"),
            ("import enum\nenum.bltns.open('x')", "enum.bltns"),
            ("import statistics\nm = statistics\nm.sys", "only as statistics"),
            ("import statistics\n[m.sys for m in (statistics,)]", "only as statistics"),
            ("import statistics\n(m := statistics).sys", "only as statistics"),
            ("import math as m\nimport statistics as m\nm.sys", "two modules as m"),
            ("import typing\ntyping.get_type_hints(f)", "typing.get_type_hints"),
            ("from dataclasses import make_dataclass", "import make_dataclass"),
            ("from dataclasses import asdict", "import asdict"),
            ("from dataclasses import KW_ONLY", "import KW_ONLY"),
            ("from types import FunctionType", "import FunctionType"),
            ("from .history import StockTrack", "must not import .history"),
            # 밑줄 이름을 글자나 다른 문법으로 닿는다.
            ('"{0._track.aligned.closes}".format(history)', "attribute format"),
            ('"{h._track}".format_map({"h": history})', "attribute format_map"),
            ("render = str.format", "attribute format"),
            ('f"{history._track}"', "private attribute _track"),
            ('f"{1:{history._track}}"', "private attribute _track"),
            ("match history:\n case object(_track=t): pass", "class pattern"),
            ("match history:\n case [Mine(t)]: pass", "class pattern"),
            ("import operator", "import operator"),
            ("getattr(history, name)", "must not use getattr"),
            ("hasattr(history, name)", "must not use hasattr"),
            ("delattr(history, name)", "must not use delattr"),
            ("dir(history)", "must not use dir"),
            ("object.__getattribute__(history, name)", "private attribute __getattribute__"),
            ("history._\uff54rack", "private attribute _track"),
            ("make(_position=3)", "private argument _position"),
            # 이름을 담는 자리마다 같은 규칙이다.
            (
                "from dataclasses import dataclass\n@dataclass\nclass A:\n"
                ' match {"<text>": int}:\n  case {**__annotations__}: pass',
                "must not use __annotations__",
            ),
            ("match f:\n case __annotations__: pass", "must not use __annotations__"),
            ("match f:\n case 1 as __annotations__: pass", "must not use __annotations__"),
            ("match f:\n case [*__annotations__]: pass", "must not use __annotations__"),
            ("try: f()\nexcept ValueError as __dict__: pass", "must not use __dict__"),
            ("try: f()\nexcept* ValueError as open: pass", "must not use open"),
            ("import math as __builtins__", "must not use __builtins__"),
            ("from math import sqrt as open", "must not use open"),
            ("class __annotations__: pass", "must not use __annotations__"),
            ("class open: pass", "must not use open"),
            ("def open(): pass", "must not use open"),
            ("async def __annotations__(): pass", "must not define __annotations__"),
            ("def f[__annotations__](): pass", "must not use __annotations__"),
            ("def f[**__annotations__](): pass", "must not use __annotations__"),
            ("class A[*__annotations__]: pass", "must not use __annotations__"),
            ("type __annotations__ = int", "must not use __annotations__"),
            ("def f():\n global __annotations__", "must not use __annotations__"),
            ("def f():\n global self", "first argument of a method"),
            ("def f():\n def g():\n  nonlocal open", "must not use open"),
            ("def f(*__annotations__): pass", "must not use __annotations__"),
            ("def f(**__annotations__): pass", "must not use __annotations__"),
            ("[x for __annotations__ in y]", "must not use __annotations__"),
            ("__annotations__: int", "must not use __annotations__"),
            ("(__annotations__ := {})", "must not use __annotations__"),
            ("with f() as __annotations__: pass", "must not use __annotations__"),
            # 이름을 가려 부른다.
            ("look = getattr", "must not use getattr"),
            ("def f(open): pass", "must not use open"),
            ("self = history\nself._track", "first argument of a method"),
            ("class A:\n def peek(self): return self._track\nA.peek(history)", "_track"),
            ("[x._track for x in y]", "private attribute _track"),
            ('__builtins__["open"]', "must not use __builtins__"),
            ("__loader__", "must not use __loader__"),
            ("__spec__", "must not use __spec__"),
            ("(x for x in y).gi_frame.f_builtins", "attribute (gi_frame|f_builtins)"),
            ("import math\nmath.sqrt = f", "change the attribute sqrt"),
            ("StockHistory.closes = f", "change the attribute closes"),
            ("del StockHistory.closes", "change the attribute closes"),
            ("cls = StockHistory\ncls.closes = f", "first argument of a method"),
            ("def put(self): self.closes = f", "first argument of a method"),
            ("(lambda self: self.closes)(history)", "first argument of a method"),
            ("for self in (StockHistory,): self.closes = f", "first argument of a method"),
            ("(self := StockHistory)", "first argument of a method"),
            ("from math import sqrt as self", "first argument of a method"),
            ("try: f()\nexcept ValueError as self: pass", "first argument of a method"),
            ("match f:\n case self: pass", "first argument of a method"),
            ("class A:\n def f(self, cls): pass", "first argument of a method"),
            ("class A:\n def f(self):\n  def g(self): pass", "first argument of a method"),
            ("class A:\n def f(cls): cls.x = 1", "change the attribute x"),
            # 글을 이름으로 하는 클래스를 만들어 코드로 돌린다.
            (
                "from dataclasses import dataclass\n"
                'dataclass(type("X", (object,), {"__annotations__": {"<text>": int}}))',
                "dataclass only as",
            ),
            ("from dataclasses import dataclass as d\nmake = d", "dataclass only as"),
            ("import dataclasses as d\nd.dataclass(X)", "dataclass only as"),
            (
                "from dataclasses import dataclass\n@dataclass\n@other\nclass A: pass",
                "dataclass only as",
            ),
            ('type("X", (object,), {})', "type only to compare"),
            ("make = type", "type only to compare"),
            ("make = type(Gap)", "type only to compare"),
            ("type(Gap)(*a) is b", "type only to compare"),
            ("type(*a) is b", "type only to compare"),
            ("class A(metaclass=f): pass", "metaclass"),
            ("class A(**f): pass", "metaclass"),
            ("from abc import ABCMeta", "import ABCMeta"),
            ("from typing import TypedDict", "import TypedDict"),
            ("class A(int):\n def __rsub__(self, other): return 1", "must not define __rsub__"),
            ("class A:\n def __new__(cls): pass", "must not define __new__"),
            ("from __future__ import division", "import division"),
            # 파이썬이 다르게 읽거나 읽을 수 없는 글.
            ("# coding: utf-7\nx = 1", "must be utf-8"),
            ("\r# coding: utf-7\rx = 1", "carriage return"),
            ("x = 1\r\r\ny = 2", "carriage return"),
            ("x = '\ud800'", "cannot be read"),
            ("x = (", "cannot be read"),
            ("x = 1\0", "cannot be read"),
            ("(" * 30_000, "cannot be read"),
            ("-" * 30_000 + "1", "cannot be read"),
            # 외운 답의 표를 숨긴다.
            ("#" * 40_000, "longer than 32768"),
            ("#" + "가" * 20_000, "source bytes are too long"),
            ("x = " + "7" * 4_000, "numbers are too long"),
            ("x = 0x" + "f" * 4_000, "numbers are too long"),
            ("x = b'" + "a" * 20_000 + "'", "texts are too long"),
            ("x = '" + "가" * 700 + "'", "texts are too long"),
            ("\n".join(f"n{number} = 1.5" for number in range(150)), "numbers are too long"),
            ("\n".join(f"n{number} = x" for number in range(1_500)), "names are too long"),
            ("\n".join(f"가나다라{number} = x" for number in range(150)), "names are too long"),
            ("x = [" + "a, b, " * 40 + "]", "more than 64 items"),
            ("match f:\n case " + "|".join(["True"] * 65) + ": pass", "more than 64 items"),
            ("dict(" + "".join(f"n{number}=x, " for number in range(70)) + ")", "more than 64"),
        ],
    )
    def test_refuses(self, source: str, message: str) -> None:
        with pytest.raises(PartCheckError, match=message):
            check_part_source(source)

    @pytest.mark.parametrize(
        ("source", "message"),
        [
            ("from .history import _hidden", "import _hidden"),
            ("from .history import math", "import math"),
            ("from .history import *", r"import \*"),
            ("from .series import Calendar", "must not import .series"),
            ("(" * 100_000, "cannot be read"),
            ("-" * 100_000 + "1", "cannot be read"),
        ],
    )
    def test_refuses_in_the_package(self, source: str, message: str) -> None:
        with pytest.raises(PartCheckError, match=message):
            check_part_source(source, package="roboframework.features")

    @pytest.mark.parametrize(
        ("source", "code"),
        [
            ("#" * 40_000, "source_too_big"),
            ("#" + "가" * 20_000, "source_too_big"),
            ("x = (", "source_syntax"),
            ("# coding: utf-7", "source_syntax"),
            ("import os", "module_not_allowed"),
            ("from .history import StockTrack", "module_not_allowed"),
            ("from collections import _sys", "name_not_allowed"),
            ("import statistics\nstatistics.sys", "name_not_allowed"),
            ("open('x')", "name_not_allowed"),
            ('"{0._track}".format(history)', "name_not_allowed"),
            ("history._track", "private_attribute"),
            ("match history:\n case object(_track=t): pass", "private_attribute"),
            ("make(_position=3)", "private_attribute"),
            ("x = " + "7" * 4_000, "too_many_constants"),
            ("x = [" + "a, " * 65 + "]", "too_many_constants"),
        ],
    )
    def test_gives_the_code(self, source: str, code: str) -> None:
        with pytest.raises(PartCheckError) as caught:
            check_part_source(source)
        assert caught.value.code == code

    def test_check_part_keeps_the_code(self, maker: _Maker) -> None:
        with pytest.raises(PartCheckError) as caught:
            check_part(maker.make(_FEATURE, "Gap", body="open('x')"), [{"days": 10}])
        assert caught.value.code == "name_not_allowed"
        with pytest.raises(PartCheckError) as caught:
            check_part(maker.make(_FEATURE, "Gap", body="return None"), [{"days": 10}])
        assert caught.value.code is None

    def test_knows_every_name_in_the_grammar(self) -> None:
        """파이썬의 문법에 표가 모르는 마디나 글자 칸이 생기면 실패한다."""
        checks = importlib.import_module("roboframework.models.part_checks")
        # 파일을 읽을 때는 나오지 않는 마디
        never = {"Expression", "FunctionType", "Interactive", "TypeIgnore"}
        other_plain_fields = set()
        nodes = set()
        for name, kind in vars(_ast).items():
            if not isinstance(kind, type) or not issubclass(kind, ast.AST):
                continue
            # 문서에 문법이 "Name(identifier id, expr_context ctx)"처럼 적혀 있다. 묶는 이름은 "expr = …"다.
            grammar = kind.__doc__ or ""
            if kind is ast.AST or name in never or re.match(rf"{name}\s*=", grammar):
                continue
            nodes.add(name)
            assert grammar.startswith(name)
            fields = re.findall(r"(\w+)[?*]* (\w+)(?=[,)])", grammar)
            assert [field for _, field in fields] == list(kind._fields)
            names = tuple(field for type_, field in fields if type_ == "identifier")
            assert checks._NAME_FIELDS.get(name, ()) == names
            assert (name in checks._NODES_WITHOUT_NAMES) == (not names)
            other_plain_fields |= {
                (name, field) for type_, field in fields if type_ in ("string", "constant")
            }
        assert nodes == checks._NAME_FIELDS.keys() | checks._NODES_WITHOUT_NAMES
        assert {item for item in other_plain_fields if item[1] != "type_comment"} == {
            ("Constant", "value"),
            ("Constant", "kind"),
            # True, False, None뿐이다.
            ("MatchSingleton", "value"),
        }

    def test_refuses_unknown_syntax(self, monkeypatch: pytest.MonkeyPatch) -> None:
        checks = importlib.import_module("roboframework.models.part_checks")
        known = checks._NODES_WITHOUT_NAMES
        monkeypatch.setattr(checks, "_NODES_WITHOUT_NAMES", known - {"Lambda"})
        with pytest.raises(PartCheckError, match="must not use the syntax Lambda"):
            check_part_source("f = lambda: 1")
        monkeypatch.setitem(checks._NAME_FIELDS, "alias", ("name",))
        with pytest.raises(PartCheckError, match="must not use the syntax alias.asname"):
            check_part_source("import math as m")

    def test_gives_no_warnings(self) -> None:
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            check_part_source("x = '\\d'\ny = 1 is 1")
        assert caught == []
        with warnings.catch_warnings():
            warnings.simplefilter("error")
            check_part_source("x = '\\d'")

    @pytest.mark.parametrize("package", ["", "roboframework.features"])
    @pytest.mark.parametrize(
        ("start", "piece", "end"),
        [
            ("x", ".a", ""),
            ("x", "[0]", ""),
            ("x", "()", ""),
            ("x", "+x", ""),
            ("", "f(", ")"),
            ("", "[", "]"),
            ("", "not ", "x"),
            ("", "-", "1"),
            ("", "lambda:", "x"),
            ("", "x if x else ", "x"),
            ("", "x and (", "x"),
            ("if x: pass\n", "elif x: pass\n", ""),
            ("", "@x\n", "class A: pass"),
            ("", "x = 1\n", ""),
            ("", "f'{", "x"),
            ("x = '", "\\N{", "'"),
            ("", "\ud800", ""),
        ],
    )
    def test_never_dies(self, start: str, piece: str, end: str, package: str) -> None:
        for count in (50, 1_000, 2_500, 32_000 // len(piece)):
            source = start + piece * count + end
            closed = source + end * (count - 1) if end in (")", "]") else source
            for text in (source, closed):
                try:
                    check_part_source(text, package=package)
                except PartCheckError as error:
                    assert error.code is not None

    @pytest.mark.parametrize("coding", ["utf-8", "utf8", "UTF-8", "U8"])
    def test_accepts_every_name_of_utf_8(self, coding: str) -> None:
        check_part_source(f"# coding: {coding}\r\nx = 1\r\n")

    @pytest.mark.parametrize(
        ("body", "message"),
        [
            # 값으로 꺼내 이름을 바꿀 수 있는 자리
            ("made = field()", "field only as"),
            ("make = field", "field only as"),
            ("make = d.field", "field only as"),
            ("one: int = field()", "field only as"),
            ("Gap.put(field(), 'x')", "field only as"),
            ("class A:\n    one: int = field()", "field only as"),
            ("@other\nclass A:\n    one: int = field()", "field only as"),
            ("@dataclass\nclass A:\n    one = field()", "field only as"),
            ("@dataclass\nclass A:\n    one: int = (field(),)", "field only as"),
            ("@dataclass\nclass A:\n    one: int = field(default=field())", "field only as"),
            ("@dataclass\nclass A:\n    one: int = (two := field())", "field only as"),
            ("@dataclass\nclass A:\n    one: field() = 1", "field only as"),
            ("@dataclass\nclass A:\n    if True:\n        one: int = field()", "field only as"),
            (
                "@dataclass\nclass A:\n    def make(self):\n        one: int = field()",
                "field only as",
            ),
            # 글로 적은 타입
            *(
                (f"@dataclass\nclass A:\n    one: {text} = {call}(default=1)", "write text in")
                for text in (
                    '"dataclasses.KW_ONLY"',
                    '"d.KW_ONLY"',
                    '"d." "KW_ONLY"',
                    '("d." + "KW_ONLY")',
                    'f"{d}.KW_ONLY"',
                    'f"{A}"',
                    '"int"',
                )
                for call in ("field", "d.field")
            ),
            # 제자리에서 만들고 dataclass가 거두어 가기 앞에 꺼내기
            ("@dataclass\nclass A:\n    one: int = field()\n    kept = [one]", "the field one"),
            (
                "@dataclass\nclass A:\n    one: int = d.field()\n    def get(self, x=one): pass",
                "the field one",
            ),
            (
                "@dataclass\nclass A:\n    one: int = field()\n    get = lambda x=one: x",
                "the field one",
            ),
            (
                "@dataclass\nclass A:\n    one: int = field()\n"
                "    class B:\n        kept = one",
                "the field one",
            ),
        ],
    )
    def test_refuses_field_in_other_places(self, body: str, message: str) -> None:
        start = "import dataclasses as d\nfrom dataclasses import dataclass, field\n"
        with pytest.raises(PartCheckError, match=message) as caught:
            check_part_source(start + body)
        assert caught.value.code == "name_not_allowed"

    def test_accepts_field_in_its_place(self) -> None:
        check_part_source(
            """import dataclasses as d
from dataclasses import dataclass, field as made

@dataclass(frozen=True, kw_only=True)
class A:
    one: float = made(default=0.0)
    two: tuple[int, ...] = d.field(default_factory=tuple)

    def scaled(self, one: float) -> float:
        two = one * self.one
        return two + sum(one for _ in self.two)

@d.dataclass
class B:
    one: int = made()
    two: "int" = 1
    three: list[int] | None = made(default=None)
"""
        )

    def test_accepts_plain_code(self) -> None:
        check_part_source(
            """# -*- coding: utf-8 -*-
from __future__ import annotations
import collections.abc
import math as m
import statistics
from collections import Counter, deque
from dataclasses import dataclass, field
from typing import Any

_DAYS = 5

@dataclass(frozen=True)
class Pair:
    __slots__ = ("one",)
    one: float = field(default=0.0)

class Gap(Base):
    def __init__(self, scale: float) -> None:
        super().__init__()
        self.scale = scale

    def compute(self, history: Any, params: collections.abc.Mapping[str, Any]) -> float | None:
        values = [value for value in history.closes if type(value) is float]
        try:
            text = f"{statistics.fmean(values):.{_DAYS}f}"
        except (ValueError, ZeroDivisionError):
            return None
        match params:
            case {"days": 1 | 2 as days, **rest}:
                return m.sqrt(days) + len(rest)
            case _:
                return float(text) * self.scale
"""
        )


class TestAddPart:
    """add_part: 통과한 부품만 등록한다.

    @doc: knowledge/semantic/design/Features.md#84-자동-검사
    """

    def test_registers_only_passed_parts(
        self, maker: _Maker, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # 이 테스트가 넣은 부품이 다른 테스트에 남지 않게 한다.
        parts = importlib.import_module("roboframework.features.parts")
        monkeypatch.setattr(parts, "_PARTS", dict(parts._PARTS))
        good = maker.make(_FEATURE, "Gap", body="return value")
        add_part(good, [{"days": 10}])
        assert find_part(PartKind.FEATURE, good.name) is good
        bad = maker.make(_FEATURE, "Gap", body="return math.nan")
        with pytest.raises(PartCheckError):
            add_part(bad, [{"days": 10}])
        with pytest.raises(ValueError, match="unknown"):
            find_part(PartKind.FEATURE, bad.name)

    def test_parts_that_need_named_columns(
        self,
        maker: _Maker,
        monkeypatch: pytest.MonkeyPatch,
        experiment_document: dict[str, Any],
    ) -> None:
        parts = importlib.import_module("roboframework.features.parts")
        monkeypatch.setattr(parts, "_PARTS", dict(parts._PARTS))
        target = maker.make(_PER_RISK, "PerRisk")
        add_part(target, [{"horizon_days": 20, "volatility_days": 60}])
        experiment_document["target"] = {
            "name": target.name,
            "params": {"horizon_days": 20, "volatility_days": 60},
        }
        assert experiment_from_json(json.dumps(experiment_document)).is_tradable
        # 고르지 않은 통계량이 필요하면 시세를 읽기 전에 거부한다.
        experiment_document["target"]["params"]["volatility_days"] = 30
        with pytest.raises(ExperimentError, match="needs the feature volatility"):
            experiment_from_json(json.dumps(experiment_document))

        architecture = maker.make(_NAMED_COLUMN, "LowRisk")
        add_part(architecture, [{}])
        experiment_document["target"] = {
            "name": "forward_return",
            "params": {"horizon_days": 20},
        }
        experiment_document["architecture"] = {"name": architecture.name, "params": {}}
        experiment_document["features"] = [{"name": "volatility", "params": {"days": 60}}]
        assert experiment_from_json(json.dumps(experiment_document))
        experiment_document["features"] = [{"name": "volatility", "params": {"days": 30}}]
        with pytest.raises(ExperimentError, match="needs the feature volatility"):
            experiment_from_json(json.dumps(experiment_document))

    def test_needs_examples(self) -> None:
        with pytest.raises(ValueError, match="examples"):
            check_part(find_part(PartKind.FEATURE, "momentum"), [])
        with pytest.raises(TypeError):
            check_part("momentum", [{}])  # type: ignore[arg-type]


_READER = '''
from roboframework.features import ParameterSpec, StockFeature

class Reader(StockFeature):
    name = "{name}"
    parameters = {{"days": ParameterSpec(type=int, minimum=1)}}

    def column(self, params):
        return f"{name}_{{params['days']}}d"

    def window(self, params):
        return params["days"] + 21

    def external_inputs(self, params):
        return {declared}

    def compute(self, history, params):
        {body}
'''
_READ = "return history.external_value('{input}')"


class TestExternalInputs:
    """밝히지 않은 바깥 입력을 읽거나 막은 입력을 밝힌 부품을 거절한다(Features.md 8.4).

    @doc: knowledge/semantic/design/Features.md#84-자동-검사
    """

    def test_declared_input_passes(self, maker: _Maker) -> None:
        part = maker.make(_READER, "Reader", declared="('credit_ratio',)", body=_READ.format(input="credit_ratio"))
        check_part(part, [{"days": 5}])

    @pytest.mark.parametrize(
        "body",
        [
            _READ.format(input="credit_ratio"),
            # 예외를 삼켜도 읽은 것은 남는다.
            "try:\n            return history.external_value('credit_ratio')\n"
            "        except ValueError:\n            return 0.5",
            # 조건 안에 숨은 읽기도 검사에서 그 길을 타면 잡힌다.
            "value = history.return_between(1, 0)\n"
            "        if value is not None and value > 0.01:\n"
            "            try:\n                return history.external_value('credit_ratio')\n"
            "            except ValueError:\n                pass\n"
            "        return value",
        ],
    )
    def test_undeclared_read_is_rejected(self, maker: _Maker, body: str) -> None:
        part = maker.make(_READER, "Reader", declared="()", body=body)
        with pytest.raises(PartCheckError, match=r"\['credit_ratio'\].*does not declare"):
            check_part(part, [{"days": 5}])

    def test_other_undeclared_read_is_rejected(self, maker: _Maker) -> None:
        body = "history.external_value('credit_ratio')\n        return history.external_value('foreign_net')"
        part = maker.make(_READER, "Reader", declared="('credit_ratio',)", body=body)
        with pytest.raises(PartCheckError, match=r"\['foreign_net'\]"):
            check_part(part, [{"days": 5}])

    @pytest.mark.parametrize(
        ("declared", "message"),
        [
            ("('short_volume',)", "short_volume is blocked"),
            ("('fundamental_p1_numerator',)", "fundamental_p1_numerator is blocked"),
            ("('price_target',)", "unknown inputs"),
            ("'credit_ratio'", "tuple of names"),
        ],
    )
    def test_blocked_or_unknown_declaration(self, maker: _Maker, declared: str, message: str) -> None:
        part = maker.make(_READER, "Reader", declared=declared, body="return 0.5")
        with pytest.raises(PartCheckError, match=message):
            check_part(part, [{"days": 5}])

    def test_fundamentals_once_unblocked(self, maker: _Maker, monkeypatch: pytest.MonkeyPatch) -> None:
        inputs = importlib.import_module("roboframework.features.fundamental_inputs")
        monkeypatch.setattr(inputs, "FUNDAMENTALS_BLOCKED", None)
        body = (
            "value = history.external_value('fundamental_p1_denominator')\n"
            "        return None if value is None or value <= 0 else 1 / value"
        )
        part = maker.make(_READER, "Reader", declared="('fundamental_p1_denominator',)", body=body)
        check_part(part, [{"days": 5}])
