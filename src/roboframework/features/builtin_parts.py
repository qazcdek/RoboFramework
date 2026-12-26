"""기본 제공 종목군, 통계량, 예측 대상.

@doc: knowledge/semantic/design/Features.md#8-통계량과-예측-대상을-바꾸고-더하기
"""

import math
import statistics
from collections.abc import Mapping, Sequence
from types import MappingProxyType

from .formula_text import canonical_formula, parse_formula, require_unblocked
from .history import StockHistory
from .pairs import PairForm, daily_slope, pair_values, standard_ranks
from .parts import (
    DataKind,
    FittedFeature,
    Parameters,
    ParameterSpec,
    SequenceFeature,
    StockFeature,
    Target,
    UniverseFeature,
    UniverseRule,
    register_part,
)
from .table import FeatureDay, TrainingExamples
from .windows import MAX_STALE_DAYS

_MAX_DAYS = 1000


def _days(minimum: int) -> ParameterSpec:
    return ParameterSpec(type=int, minimum=minimum, maximum=_MAX_DAYS)


def _average_trading_value(history: StockHistory, days: int) -> float:
    return math.fsum(history.trading_values[-days:]) / days


class TopTradingValue(UniverseRule):
    """평균 거래대금이 큰 종목.

    @doc: knowledge/semantic/design/Features.md#82-종목군
    """

    name = "top_trading_value"
    parameters = MappingProxyType(
        {"days": _days(1), "size": ParameterSpec(type=int, minimum=2, maximum=5000)}
    )

    def window(self, params: Parameters) -> int:
        """평균을 내는 거래일 수."""
        return params["days"]

    def size(self, params: Parameters) -> int:
        """고를 종목 수."""
        return params["size"]

    def score(self, history: StockHistory, params: Parameters) -> float | None:
        """거래가 없던 날을 0원으로 센 평균 거래대금."""
        return _average_trading_value(history, params["days"])


class Momentum(StockFeature):
    """days일 전부터 skip_days일 전까지의 수익률.

    @doc: knowledge/semantic/design/Features.md#81-통계량
    """

    name = "momentum"
    parameters = MappingProxyType({"days": _days(1), "skip_days": _days(0)})

    def check_params(self, params: Parameters) -> None:
        """건너뛰는 날이 전체보다 짧아야 한다."""
        if params["skip_days"] >= params["days"]:
            raise ValueError("momentum: skip_days must be less than days")

    def column(self, params: Parameters) -> str:
        """건너뛰는 날이 있을 때만 이름에 적는다."""
        skip = params["skip_days"]
        return f"return_{params['days']}d" + (f"_skip_{skip}d" if skip else "")

    def window(self, params: Parameters) -> int:
        """기준 가격을 찾는 날까지 더한 길이."""
        return params["days"] + MAX_STALE_DAYS + 1

    def compute(self, history: StockHistory, params: Parameters) -> float | None:
        """두 날의 기준 가격 사이의 수익률."""
        return history.return_between(params["days"], params["skip_days"])


class Volatility(StockFeature):
    """일수익률의 표본 표준편차.

    @doc: knowledge/semantic/design/Features.md#81-통계량
    """

    name = "volatility"
    parameters = MappingProxyType({"days": _days(3)})

    def column(self, params: Parameters) -> str:
        """기간이 든 이름."""
        return f"volatility_{params['days']}d"

    def window(self, params: Parameters) -> int:
        """첫 일수익률의 기준 가격을 찾는 날까지 더한 길이."""
        return params["days"] + MAX_STALE_DAYS + 1

    def compute(self, history: StockHistory, params: Parameters) -> float | None:
        """일수익률이 기간의 3분의 2보다 적으면 None."""
        days = params["days"]
        values = history.daily_returns(days)
        if 3 * len(values) < 2 * days:
            return None
        mean = statistics.fmean(values)
        return math.sqrt(math.fsum((value - mean) ** 2 for value in values) / (len(values) - 1))


class TradingValue(StockFeature):
    """평균 거래대금.

    @doc: knowledge/semantic/design/Features.md#81-통계량
    """

    name = "trading_value"
    parameters = MappingProxyType({"days": _days(1)})

    def column(self, params: Parameters) -> str:
        """기간이 든 이름."""
        return f"trading_value_{params['days']}d"

    def window(self, params: Parameters) -> int:
        """평균을 내는 거래일 수."""
        return params["days"]

    def compute(self, history: StockHistory, params: Parameters) -> float | None:
        """거래가 없던 날을 0원으로 센 평균."""
        return _average_trading_value(history, params["days"])


# 시세 밖의 입력마다 그 자료의 종류(Features.md 11.1).
_EXTERNAL_KINDS = MappingProxyType(
    {
        "credit_balance": DataKind.CREDIT,
        "credit_ratio": DataKind.CREDIT,
        "foreign_net": DataKind.INVESTOR_FLOWS,
        "individual_net": DataKind.INVESTOR_FLOWS,
        "institution_net": DataKind.INVESTOR_FLOWS,
        "lending_balance": DataKind.LENDING,
        "pension_net": DataKind.INVESTOR_FLOWS,
        "short_volume": DataKind.SHORT_SELLING,
    }
)


def _formula_data(text: str) -> frozenset[DataKind]:
    names = parse_formula(text).external_inputs
    return frozenset({DataKind.DAILY_BARS, *(_EXTERNAL_KINDS[name] for name in names)})


class FormulaFeature(StockFeature):
    """글로 적은 식.

    @doc: knowledge/semantic/design/Features.md#91-실험-파일에-적는-모양
    """

    name = "formula"
    parameters = MappingProxyType({"text": ParameterSpec(type=str, to_canonical=canonical_formula)})

    def column(self, params: Parameters) -> str:
        """식마다 다른 이름."""
        return parse_formula(params["text"]).column

    def window(self, params: Parameters) -> int:
        """식이 보는 거래일 수."""
        return parse_formula(params["text"]).window

    def uses_full_bars(self, params: Parameters) -> bool:
        """시가·고가·저가가 식에 있으면 참."""
        return parse_formula(params["text"]).uses_full_bars

    def external_inputs(self, params: Parameters) -> tuple[str, ...]:
        """식이 읽는 시세 밖의 입력."""
        return parse_formula(params["text"]).external_inputs

    def data_for(self, params: Parameters) -> frozenset[DataKind]:
        """일봉에 식이 읽는 시세 밖의 자료를 더한 것."""
        return _formula_data(params["text"])

    def check_params(self, params: Parameters) -> None:
        """막은 입력(Features.md 11.5)을 읽는 식은 쓰지 않는다."""
        require_unblocked(parse_formula(params["text"]))

    def compute(self, history: StockHistory, params: Parameters) -> float | None:
        """그날의 값."""
        return history.evaluate(parse_formula(params["text"]))


class FormulaPath(SequenceFeature):
    """글로 적은 식의 여러 날의 흐름.

    @doc: knowledge/semantic/design/Features.md#87-여러-날의-흐름
    """

    name = "formula_path"
    parameters = MappingProxyType(
        {"days": _days(2), "text": ParameterSpec(type=str, to_canonical=canonical_formula)}
    )

    def column(self, params: Parameters) -> str:
        """식과 기간마다 다른 이름."""
        return f"{parse_formula(params['text']).column}_{params['days']}d"

    def window(self, params: Parameters) -> int:
        """첫날의 값을 계산하는 데 필요한 날까지 더한 길이."""
        return parse_formula(params["text"]).window + params["days"] - 1

    def length(self, params: Parameters) -> int:
        """기간의 날 수."""
        return params["days"]

    def uses_full_bars(self, params: Parameters) -> bool:
        """시가·고가·저가가 식에 있으면 참."""
        return parse_formula(params["text"]).uses_full_bars

    def external_inputs(self, params: Parameters) -> tuple[str, ...]:
        """식이 읽는 시세 밖의 입력."""
        return parse_formula(params["text"]).external_inputs

    def data_for(self, params: Parameters) -> frozenset[DataKind]:
        """일봉에 식이 읽는 시세 밖의 자료를 더한 것."""
        return _formula_data(params["text"])

    def check_params(self, params: Parameters) -> None:
        """막은 입력(Features.md 11.5)을 읽는 식은 쓰지 않는다."""
        require_unblocked(parse_formula(params["text"]))

    def needs_scaling(self, params: Parameters) -> bool:
        """순위나 상관이 아니면 값의 크기가 식마다 다르다."""
        return not parse_formula(params["text"]).is_bounded

    def compute(self, history: StockHistory, params: Parameters) -> Sequence[float] | None:
        """날마다 그날 알던 자료로 계산한 값."""
        return history.evaluate_path(parse_formula(params["text"]), params["days"])


def _has_enough_trading(closes: Sequence[float | None]) -> bool:
    return 3 * sum(close is not None for close in closes) >= 2 * len(closes)


class PricePath(SequenceFeature):
    """종가의 흐름. 그 기간의 최저가 0, 최고가 1이다.

    @doc: knowledge/semantic/design/Features.md#87-여러-날의-흐름
    """

    name = "price_path"
    parameters = MappingProxyType({"days": _days(2)})

    def column(self, params: Parameters) -> str:
        """기간이 든 이름."""
        return f"price_path_{params['days']}d"

    def window(self, params: Parameters) -> int:
        """첫날의 기준 가격을 찾는 날까지 더한 길이."""
        return params["days"] + MAX_STALE_DAYS

    def length(self, params: Parameters) -> int:
        """기간의 날 수."""
        return params["days"]

    def compute(self, history: StockHistory, params: Parameters) -> Sequence[float] | None:
        """거래가 없던 날은 앞 가격이다. 거래한 날이 3분의 2보다 적으면 None."""
        closes = history.closes
        if not _has_enough_trading(closes[-params["days"] :]):
            return None
        filled: list[float | None] = []
        for close in closes:
            filled.append(filled[-1] if close is None and filled else close)
        path = [price for price in filled[-params["days"] :] if price is not None]
        if len(path) < params["days"]:
            return None
        low, high = min(path), max(path)
        return [(price - low) / (high - low) if high > low else 0.5 for price in path]


class ReturnPath(SequenceFeature):
    """일수익률의 흐름. 거래가 없던 날은 0이고, 다시 거래한 날의 수익률이 그 사이를 모두 담는다.

    @doc: knowledge/semantic/design/Features.md#87-여러-날의-흐름
    """

    name = "return_path"
    parameters = MappingProxyType({"days": _days(2)})

    def column(self, params: Parameters) -> str:
        """기간이 든 이름."""
        return f"return_path_{params['days']}d"

    def window(self, params: Parameters) -> int:
        """첫날의 전날 가격을 20거래일 앞까지 찾는 날을 더한 길이."""
        return params["days"] + 1 + MAX_STALE_DAYS

    def length(self, params: Parameters) -> int:
        """기간의 날 수."""
        return params["days"]

    def needs_scaling(self, params: Parameters) -> bool:
        """일수익률은 크기가 정해져 있지 않다."""
        return True

    def compute(self, history: StockHistory, params: Parameters) -> Sequence[float] | None:
        """분할을 반영한 종가의 일수익률. 오늘 거래가 없거나 거래한 날이 3분의 2보다 적으면 None."""
        days = params["days"]
        closes = history.closes
        recent = closes[-days:]
        if recent[-1] is None or not _has_enough_trading(recent):
            return None
        path: list[float] = []
        last: tuple[int, float] | None = None
        for position, close in enumerate(closes):
            in_path = position >= len(closes) - days
            if close is None:
                if in_path:
                    path.append(0.0)
                continue
            if in_path:
                # 앞 가격이 20거래일보다 오래됐거나 없으면 그날의 움직임을 알 수 없어 0으로 둔다.
                fresh = last is not None and position - last[0] <= MAX_STALE_DAYS
                path.append(close / last[1] - 1 if fresh and last is not None else 0.0)
            last = (position, close)
        return path


class TradingValuePath(SequenceFeature):
    """거래대금의 흐름. 그 기간의 최고가 1이다.

    @doc: knowledge/semantic/design/Features.md#87-여러-날의-흐름
    """

    name = "trading_value_path"
    parameters = MappingProxyType({"days": _days(2)})

    def column(self, params: Parameters) -> str:
        """기간이 든 이름."""
        return f"trading_value_path_{params['days']}d"

    def window(self, params: Parameters) -> int:
        """기간의 날 수."""
        return params["days"]

    def length(self, params: Parameters) -> int:
        """기간의 날 수."""
        return params["days"]

    def compute(self, history: StockHistory, params: Parameters) -> Sequence[float] | None:
        """거래가 없던 날은 0이다. 거래한 날이 3분의 2보다 적으면 None."""
        values = history.trading_values
        if 3 * sum(value > 0 for value in values) < 2 * len(values):
            return None
        highest = max(values)
        return [value / highest for value in values]


class UniverseReturn(UniverseFeature):
    """종목군의 지난 수익률의 단순 평균.

    @doc: knowledge/semantic/design/Features.md#81-통계량
    """

    name = "universe_return"
    parameters = MappingProxyType({"days": _days(1)})

    def column(self, params: Parameters) -> str:
        """기간이 든 이름."""
        return f"universe_return_{params['days']}d"

    def window(self, params: Parameters) -> int:
        """기준 가격을 찾는 날까지 더한 길이."""
        return params["days"] + MAX_STALE_DAYS + 1

    def is_ready(self, history: StockHistory, params: Parameters) -> bool:
        """기간의 수익률을 계산할 수 있으면 참."""
        return history.return_between(params["days"], 0) is not None

    def compute(self, histories: Sequence[StockHistory], params: Parameters) -> float:
        """종목마다의 수익률의 평균."""
        returns = [history.return_between(params["days"], 0) for history in histories]
        return statistics.fmean(value for value in returns if value is not None)


_HORIZON: Mapping[str, ParameterSpec] = MappingProxyType({"horizon_days": _days(1)})


def _column_name(value: str) -> str:
    if not value or not "a" <= value[0] <= "z" or not all(
        char.isdigit() or char == "_" or ("a" <= char <= "z") for char in value
    ):
        raise ValueError(f"must be a column name like return_21d, got {value!r}")
    return value


_COLUMN = ParameterSpec(type=str, to_canonical=_column_name)


class PairDeviation(FittedFeature):
    """두 알파가 저마다 정답과 맺은 선을 이은 선에서 벗어난 값.

    @doc: knowledge/semantic/design/Models.md#134-선을-맞추고-실험에-넣는-방법
    @doc: knowledge/semantic/design/Features.md#89-학습-자료로-맞추는-통계량
    """

    name = "pair_deviation"
    parameters = MappingProxyType(
        {
            "first": _COLUMN,
            "second": _COLUMN,
            "form": ParameterSpec(type=str, choices=tuple(form.value for form in PairForm)),
        }
    )

    def normalize(self, params: object) -> Parameters:
        """부모를 이름순으로 맞춘다. 뒤집어 적어도 같은 실험이다."""
        normalized = super().normalize(params)
        if normalized["first"] > normalized["second"]:
            normalized = MappingProxyType(
                {**normalized, "first": normalized["second"], "second": normalized["first"]}
            )
        return normalized

    def check_params(self, params: Parameters) -> None:
        """두 부모가 같으면 ValueError."""
        if params["first"] == params["second"]:
            raise ValueError(f"{self.name}: first and second must differ")

    def column(self, params: Parameters) -> str:
        """pair_<form>_<first>_vs_<second>."""
        return f"pair_{params['form']}_{params['first']}_vs_{params['second']}"

    def parents(self, params: Parameters) -> tuple[str, ...]:
        """이름순의 두 부모."""
        return (str(params["first"]), str(params["second"]))

    def fit(self, examples: TrainingExamples, params: Parameters) -> Mapping[str, float]:
        """날마다 순위 점수의 기울기를 구해 평균한다. 둘 다 0이면 ValueError."""
        slopes = {"first_slope": [], "second_slope": []}
        for example in examples.days:
            answers = standard_ranks(example.targets)
            for key, parent in zip(slopes, self.parents(params), strict=True):
                scores = standard_ranks(example.features.stock_column(parent))
                slopes[key].append(daily_slope(scores, answers))
        fitted = {key: math.fsum(values) / len(values) for key, values in slopes.items()}
        if not any(fitted.values()):
            raise ValueError(f"{self.column(params)}: both slopes are 0")
        return fitted

    def apply(
        self, day: FeatureDay, fitted: Mapping[str, float], params: Parameters
    ) -> Sequence[float]:
        """그날 두 부모의 순위 점수에 맞춘 기울기를 써서 값을 낸다."""
        first, second = (standard_ranks(day.stock_column(parent)) for parent in self.parents(params))
        return pair_values(
            PairForm(params["form"]),
            fitted["first_slope"],
            fitted["second_slope"],
            first,
            second,
        )


class ForwardReturn(Target):
    """앞으로의 수익률.

    @doc: knowledge/semantic/design/Features.md#83-예측-대상
    """

    name = "forward_return"
    parameters = _HORIZON
    is_tradable = True

    def horizon_days(self, params: Parameters) -> int:
        """예측 기간."""
        return params["horizon_days"]

    def prediction_name(self, params: Parameters) -> str:
        """기간이 든 이름."""
        return f"forward_return_{params['horizon_days']}d"

    def label(
        self, returns: Sequence[float], day: FeatureDay, params: Parameters
    ) -> Sequence[float]:
        """수익률 그대로."""
        return returns

    def to_returns(
        self, predictions: Sequence[float], day: FeatureDay, params: Parameters
    ) -> Sequence[float]:
        """예측이 곧 예상 수익률이다."""
        return predictions


class ForwardOpenReturn(ForwardReturn):
    """다음 거래일 시가에 사서 예측 기간 뒤의 시가에 판 수익률.

    @doc: knowledge/semantic/design/Features.md#83-예측-대상
    """

    name = "forward_open_return"
    buys_at_next_open = True

    def prediction_name(self, params: Parameters) -> str:
        """기간이 든 이름."""
        return f"forward_open_return_{params['horizon_days']}d"


class ForwardExcessReturn(Target):
    """앞으로의 수익률에서 종목군 평균을 뺀 값.

    @doc: knowledge/semantic/design/Features.md#83-예측-대상
    """

    name = "forward_excess_return"
    parameters = _HORIZON
    is_tradable = False

    def horizon_days(self, params: Parameters) -> int:
        """예측 기간."""
        return params["horizon_days"]

    def prediction_name(self, params: Parameters) -> str:
        """기간이 든 이름."""
        return f"forward_excess_return_{params['horizon_days']}d"

    def label(
        self, returns: Sequence[float], day: FeatureDay, params: Parameters
    ) -> Sequence[float]:
        """그날 종목군의 평균을 뺀다."""
        mean = statistics.fmean(returns)
        return [value - mean for value in returns]


for _part in (
    TopTradingValue(),
    Momentum(),
    Volatility(),
    TradingValue(),
    FormulaFeature(),
    FormulaPath(),
    PricePath(),
    TradingValuePath(),
    UniverseReturn(),
    PairDeviation(),
    ForwardReturn(),
    ForwardOpenReturn(),
    ForwardExcessReturn(),
    ReturnPath(),
):
    register_part(_part)
