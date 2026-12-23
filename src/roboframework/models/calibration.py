"""예측의 크기를 배우지 않은 날에 맞추고, 얼마나 틀릴 수 있는지 잰다.

@doc: knowledge/semantic/design/Models.md#14-예측의-크기-맞추기
"""

import math
import statistics
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass, fields
from datetime import date

from roboframework.market import Instrument

from ._checks import require_real
from ._ranks import rank_scores

EVIDENCE = "evidence"
# 결과가 달라지게 계산을 고치면 올린다.
CALIBRATION_REVISION = 1
# 토막을 뺀 나머지를 구조가 다시 네 토막으로 나눌 수 있어야 한다.
MIN_HORIZONS = 8
_RANK_GROUPS = 10
# 배율의 증거가 뚜렷하다고 보는 t값과, 그때 다시 잰 기울기가 이보다 작으면 계산을 의심하는 값.
_CLEAR_T = 2.0
_LOWEST_SLOPE = 0.8
# 같은 값이 된 종목을 원래 순서로 세우는 크기. 0보다 커지지 않게 늘 뺀다.
_ORDER_STEP = 1e-9

type DailyValues = Mapping[date, Mapping[Instrument, float]]


class CalibrationError(RuntimeError):
    """맞춘 크기가 그것을 맞춘 자료와 어긋남. 계산이 틀렸을 때만 생긴다.

    @doc: knowledge/semantic/design/Models.md#142-종목의-몫
    """


@dataclass(frozen=True, slots=True, kw_only=True)
class MarketShare:
    """종목군 평균이 무위험 수익률을 넘는 몫.

    @doc: knowledge/semantic/design/Models.md#141-시장의-몫
    """

    average: float
    kept_share: float
    error: float
    variance: float
    sample_count: float

    def __post_init__(self) -> None:
        _require_numbers(self)

    @property
    def premium(self) -> float:
        """증거만큼 남긴 몫."""
        return self.average * self.kept_share


@dataclass(frozen=True, slots=True, kw_only=True)
class StockShare:
    """종목의 몫에 곱하는 배율과, 예측 순위의 묶음마다의 오차.

    @doc: knowledge/semantic/design/Models.md#142-종목의-몫
    """

    low_scale: float
    high_scale: float
    scale_t: float
    bend_t: float
    measured_slope: float
    block_count: int
    rank_errors: tuple[float, ...]

    def __post_init__(self) -> None:
        object.__setattr__(
            self, "rank_errors", tuple(require_real(v, "rank error") for v in self.rank_errors)
        )
        _require_numbers(self)
        if self.low_scale < 0 or self.high_scale < 0 or not self.rank_errors:
            raise ValueError("scales must not be negative and rank_errors must not be empty")

    def apply(self, values: Sequence[float]) -> list[float]:
        """하루의 값에서 평균을 빼고 두 쪽의 배율을 곱한다. 합은 0이다."""
        return _center([low * self.low_scale + high * self.high_scale for low, high in _sides(values)])


@dataclass(frozen=True, slots=True, kw_only=True)
class Calibration:
    """구조가 낸 예상 수익률을 무위험을 넘는 몫으로 바꾸는 값.

    @doc: knowledge/semantic/design/Models.md#14-예측의-크기-맞추기
    """

    market: MarketShare
    stock: StockShare

    def apply(self, returns: Sequence[float]) -> list[float]:
        """하루의 종목군 전체의 예측. 종목의 순서는 바뀌지 않는다."""
        return [
            self.market.premium + value - (0.5 - score) * _ORDER_STEP
            for value, score in zip(self.stock.apply(returns), rank_scores(returns), strict=True)
        ]

    def standard_errors(self, returns: Sequence[float]) -> list[float]:
        """종목마다의 표준오차. 시장의 몫의 오차는 모든 종목에 함께 걸린다."""
        groups = self.stock.rank_errors
        return [
            math.hypot(self.market.error, groups[min(int((score + 0.5) * len(groups)), len(groups) - 1)])
            for score in rank_scores(returns)
        ]

    def to_document(self) -> dict[str, dict[str, object]]:
        """JSON으로 적을 값."""
        stock = asdict(self.stock)
        return {"market": asdict(self.market), "stock": stock | {"rank_errors": list(stock["rank_errors"])}}

    @classmethod
    def from_document(cls, document: object) -> "Calibration":
        """to_document가 준 값에서 다시 만든다. 틀리면 ValueError나 TypeError."""
        if not isinstance(document, dict) or set(document) != {"market", "stock"}:
            raise ValueError("calibration must have market and stock")
        market, stock = document["market"], document["stock"]
        if not isinstance(market, dict) or not isinstance(stock, dict):
            raise ValueError("market and stock must be JSON objects")
        if not isinstance(stock.get("rank_errors"), list):
            raise ValueError("rank_errors must be a JSON array")
        return cls(
            market=MarketShare(**market),
            stock=StockShare(**stock | {"rank_errors": tuple(stock["rank_errors"])}),
        )


def fit_market_share(excess_returns: Sequence[float], horizon_days: int) -> MarketShare:
    """날마다의 종목군 평균 − 무위험 수익률에서, 증거만큼 남길 몫을 구한다.

    @doc: knowledge/semantic/design/Models.md#141-시장의-몫
    """
    if not excess_returns:
        raise ValueError("need at least one day")
    average = statistics.fmean(excess_returns)
    variance = statistics.fmean((value - average) ** 2 for value in excess_returns)
    sample_count = len(excess_returns) / horizon_days
    # 겹치지 않는 표본이 하나뿐이면 얼마나 틀릴지 알 수 없어 흩어진 만큼으로 둔다.
    error = math.sqrt(variance / (sample_count - 1) if sample_count > 1 else variance)
    is_known = sample_count > 1 and error > 0
    return MarketShare(
        average=average,
        kept_share=_kept_share(average / error) if is_known else 0.0,
        error=error,
        variance=variance,
        sample_count=sample_count,
    )


def fit_stock_share(
    predictions: Sequence[Sequence[float]],
    returns: Sequence[Sequence[float]],
    horizon_days: int,
) -> StockShare:
    """배우지 않은 날의 예측과 실제 수익률에서 배율과 오차를 구한다. 날은 이른 순서다.

    @doc: knowledge/semantic/design/Models.md#142-종목의-몫
    """
    if len(predictions) != len(returns) or len(predictions) < 2 * horizon_days:
        raise ValueError("need the same days and at least two horizons of them")
    actual = [_center(day) for day in returns]
    sides = [_sides(day) for day in predictions]
    blocks = _blocks(len(sides), horizon_days)
    sums = _SideSums.of(sides, actual, blocks)
    scales, scale_t, bend_t = sums.fit()
    share = StockShare(
        low_scale=scales[0],
        high_scale=scales[1],
        scale_t=scale_t,
        bend_t=bend_t,
        measured_slope=0.0,
        block_count=len(blocks),
        rank_errors=(0.0,),
    )
    fitted = [share.apply(day) for day in predictions]
    slope = _slope(fitted, actual)
    # 한쪽을 0으로 자르면 계산이 맞아도 기울기가 1에서 벗어나 의심할 근거가 되지 않는다.
    if share.low_scale > 0 and share.high_scale > 0:
        check_slope(slope, scale_t)
    return StockShare(
        low_scale=share.low_scale,
        high_scale=share.high_scale,
        scale_t=scale_t,
        bend_t=bend_t,
        measured_slope=slope or 0.0,
        block_count=len(blocks),
        rank_errors=_rank_errors(predictions, fitted, actual, blocks),
    )


def check_slope(slope: float | None, scale_t: float) -> None:
    """배율을 곱한 예측이 실제보다 뚜렷이 크면 CalibrationError.

    @doc: knowledge/semantic/design/Models.md#142-종목의-몫
    """
    if slope is not None and scale_t >= _CLEAR_T and slope < _LOWEST_SLOPE:
        raise CalibrationError(
            f"the calibrated predictions explain the same days with a slope of {slope:.2f}, "
            f"which must be at least {_LOWEST_SLOPE}"
        )


def measure_slope(predictions: DailyValues, returns: DailyValues) -> float | None:
    """예측의 크기가 맞았는지. 1이면 맞고 0.5면 절반만 필요했다. 예측에 차이가 없으면 None.

    @doc: knowledge/semantic/design/Models.md#142-종목의-몫
    """
    pairs = _paired_days(predictions, returns)
    return _slope([own for own, _ in pairs], [real for _, real in pairs])


def compare_errors(
    calibrated: DailyValues, plain: DailyValues, returns: DailyValues, *, horizon_days: int
) -> float:
    """크기를 맞춘 예측이 더 틀린 정도의 t값. 음수면 맞춘 쪽이 덜 틀렸다.

    @doc: knowledge/semantic/design/Models.md#145-어디에-두고-어떻게-켜나
    """
    if calibrated.keys() != plain.keys():
        raise ValueError("calibrated and plain must have the same days")
    ours, theirs = _paired_days(calibrated, returns), _paired_days(plain, returns)
    differences = [
        _squared_error(*one) - _squared_error(*other)
        for one, other in zip(ours, theirs, strict=True)
    ]
    if len(differences) < 2 * horizon_days:
        raise ValueError(f"need at least {2 * horizon_days} days, got {len(differences)}")
    means = [
        statistics.fmean(differences[block.start : block.stop])
        for block in _blocks(len(differences), horizon_days)
    ]
    spread = statistics.stdev(means)
    average = statistics.fmean(means)
    if spread == 0:
        return 0.0 if average == 0 else math.copysign(math.inf, average)
    return average / (spread / math.sqrt(len(means)))


@dataclass(frozen=True, slots=True)
class _SideSums:
    """묶음마다의 곱의 합. low와 high는 예측의 두 쪽, real은 실제다. 계수와 그 오차가 여기서 나온다."""

    low_low: list[float]
    low_high: list[float]
    high_high: list[float]
    low_real: list[float]
    high_real: list[float]

    @classmethod
    def of(
        cls,
        sides: Sequence[Sequence[tuple[float, float]]],
        actual: Sequence[Sequence[float]],
        blocks: Sequence[range],
    ) -> "_SideSums":
        daily: list[tuple[float, ...]] = []
        for pairs, real in zip(sides, actual, strict=True):
            # 두 쪽의 배율이 다르면 하루의 합이 0이 아니게 되므로 쪽마다 평균을 뺀다.
            low = _center([pair[0] for pair in pairs])
            high = _center([pair[1] for pair in pairs])
            daily.append(
                (
                    math.sumprod(low, low),
                    math.sumprod(low, high),
                    math.sumprod(high, high),
                    math.sumprod(low, real),
                    math.sumprod(high, real),
                )
            )
        return cls(
            *(
                [math.fsum(daily[day][column] for day in block) for block in blocks]
                for column in range(5)
            )
        )

    def fit(self) -> tuple[tuple[float, float], float, float]:
        """(낮은 쪽, 높은 쪽)의 배율, 배율 하나의 t값, 두 쪽의 차이의 t값. 실제와 반대면 배율이 0이다."""
        ll, lh, hh = (math.fsum(v) for v in (self.low_low, self.low_high, self.high_high))
        lr, hr = math.fsum(self.low_real), math.fsum(self.high_real)
        size = ll + 2 * lh + hh
        if size <= 0:
            return (0.0, 0.0), 0.0, 0.0
        one = (lr + hr) / size
        leftovers = [
            self.low_real[b] + self.high_real[b]
            - one * (self.low_low[b] + 2 * self.low_high[b] + self.high_high[b])
            for b in range(len(self.low_low))
        ]
        scale_t = _t_value(one, _spread(leftovers) / size)
        # 남길 비율은 t의 제곱만 보므로, 실제와 반대인 예측도 증거가 뚜렷한 것으로 친다.
        if scale_t <= 0:
            return (0.0, 0.0), scale_t, 0.0
        low, high, bend_t = one, one, 0.0
        determinant = ll * hh - lh * lh
        # 한쪽에 예측이 없으면 두 배율을 따로 구할 수 없다.
        if determinant > 1e-12 * ll * hh:
            split_low = (hh * lr - lh * hr) / determinant
            split_high = (ll * hr - lh * lr) / determinant
            # 두 배율의 차이는 남은 오차의 (낮은 쪽, 높은 쪽) 합에 이 무게를 곱한 만큼 흔들린다.
            weights = (-(lh + hh) / determinant, (ll + lh) / determinant)
            leftovers = [
                weights[0]
                * (self.low_real[b] - split_low * self.low_low[b] - split_high * self.low_high[b])
                + weights[1]
                * (self.high_real[b] - split_low * self.low_high[b] - split_high * self.high_high[b])
                for b in range(len(self.low_low))
            ]
            bend_t = _t_value(split_high - split_low, _spread(leftovers))
            kept = _kept_share(bend_t)
            low = one + kept * (split_low - one)
            high = one + kept * (split_high - one)
        kept = _kept_share(scale_t)
        return (max(low * kept, 0.0), max(high * kept, 0.0)), scale_t, bend_t


def _kept_share(t_value: float) -> float:
    """증거만큼 남길 비율. 우연으로 나올 만하면 0이다."""
    return max(0.0, 1 - 1 / t_value**2) if t_value else 0.0


def _t_value(value: float, error: float) -> float:
    # 오차가 0이면 완전히 들어맞는 자료다. 무한대는 JSON에 적을 수 없어 큰 수로 둔다.
    return value / error if error > 0 else math.copysign(1e9, value) if value else 0.0


def _spread(block_sums: Sequence[float]) -> float:
    """서로 독립인 묶음의 합을 모두 더한 값의 표준오차. 합의 기댓값은 0이다."""
    count = len(block_sums)
    return math.sqrt(math.fsum(value**2 for value in block_sums) * count / (count - 1))


def _blocks(day_count: int, horizon_days: int) -> list[range]:
    """예측 기간 이상의 길이로 고르게 나눈 날의 번호."""
    count = day_count // horizon_days
    edges = [day_count * number // count for number in range(count + 1)]
    return [range(first, stop) for first, stop in zip(edges, edges[1:], strict=False)]


def _center(values: Sequence[float]) -> list[float]:
    average = statistics.fmean(values)
    return [value - average for value in values]


def _sides(values: Sequence[float]) -> list[tuple[float, float]]:
    """평균을 뺀 값을 (0 아래, 0 위)로 나눈 것."""
    return [(min(value, 0.0), max(value, 0.0)) for value in _center(values)]


def _slope(
    predictions: Sequence[Sequence[float]], returns: Sequence[Sequence[float]]
) -> float | None:
    """날마다 평균을 뺀 예측으로 실제를 설명하는 기울기."""
    centered = [_center(day) for day in predictions]
    size = math.fsum(math.sumprod(day, day) for day in centered)
    if size <= 0:
        return None
    return math.fsum(map(math.sumprod, centered, returns)) / size


def _squared_error(prediction: Sequence[float], actual: Sequence[float]) -> float:
    own, real = _center(prediction), _center(actual)
    return statistics.fmean((a - b) ** 2 for a, b in zip(own, real, strict=True))


def _paired_days(
    predictions: DailyValues, returns: DailyValues
) -> list[tuple[list[float], list[float]]]:
    """날짜 순서로, 종목을 맞춘 예측과 실제. 종목군이 없던 날은 뺀다."""
    pairs = []
    for day in sorted(predictions):
        row = predictions[day]
        if not row:
            continue
        if day not in returns or returns[day].keys() != row.keys():
            raise ValueError(f"predictions and returns must have the same instruments on {day}")
        pairs.append((list(row.values()), [returns[day][item] for item in row]))
    return pairs


def _rank_errors(
    predictions: Sequence[Sequence[float]],
    fitted: Sequence[Sequence[float]],
    actual: Sequence[Sequence[float]],
    blocks: Sequence[range],
) -> tuple[float, ...]:
    """예측 순위의 묶음마다, 맞춘 예측과 실제의 차이의 평균이 흔들리는 크기."""
    groups = min(_RANK_GROUPS, *map(len, predictions))
    leftovers: list[list[list[float]]] = [[[] for _ in blocks] for _ in range(groups)]
    for number, block in enumerate(blocks):
        for day in block:
            values = predictions[day]
            order = sorted(range(len(values)), key=values.__getitem__)
            for place, row in enumerate(order):
                leftovers[place * groups // len(order)][number].append(
                    actual[day][row] - fitted[day][row]
                )
    return tuple(
        statistics.stdev(map(statistics.fmean, group)) / math.sqrt(len(blocks))
        for group in leftovers
    )


def _require_numbers(value: MarketShare | StockShare) -> None:
    for field in fields(value):
        if field.name != "rank_errors":
            require_real(getattr(value, field.name), field.name)
