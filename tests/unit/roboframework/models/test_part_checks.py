"""부품의 자동 검사 테스트.

@doc: knowledge/semantic/design/Features.md#84-자동-검사
"""

import importlib
import json
from pathlib import Path
from typing import Any

import pytest

from roboframework.features import Part, PartKind, find_part
from roboframework.models import (
    ExperimentError,
    PartCheckError,
    add_part,
    check_part,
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
            (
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
