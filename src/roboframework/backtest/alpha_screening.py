"""알파 검사의 기간을 자르고, 그 안의 통계량과 앞으로의 수익률을 만들어 검사에 넘긴다.

@doc: knowledge/semantic/design/Backtest.md#614-알파-검사의-기간과-입력
"""

import logging
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date
from typing import cast

from roboframework.features import (
    DailySeries,
    Feature,
    FeatureValue,
    PartChoice,
    PartKind,
    StockFeature,
    Target,
    ToolColumn,
    ToolColumnError,
    compute_selected_features,
    find_part,
)
from roboframework.features.future import compute_future_open_returns, compute_future_returns
from roboframework.features.tool_columns import is_tool_column
from roboframework.market import Instrument
from roboframework.models import ReferenceAlpha, Screening, screen_alphas

from .base_universe import BASE_FEATURES, BASE_UNIVERSE
from .market_data import DailyMarketData, MissingIndexError, PastMarketData
from .predictions import require_tool_columns
from .research import ResearchSettings
from .splits import HoldoutSplit, split_holdout

_LOG = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True, kw_only=True)
class ScreeningPeriod:
    """검사 기간. 정답은 `data_end`까지의 시세로 끝나고, 그 뒤는 비교 기간과 잠긴 기간이다.

    @doc: knowledge/semantic/design/Backtest.md#614-알파-검사의-기간과-입력
    """

    split: HoldoutSplit
    comparison_start: date
    first_day: date
    last_day: date
    data_end: date


@dataclass(frozen=True, slots=True, kw_only=True)
class ScreeningRun:
    """검사 기간과 검사 결과, 알파와 기본 지표의 열 이름.

    @doc: knowledge/semantic/design/Backtest.md#614-알파-검사의-기간과-입력
    """

    period: ScreeningPeriod
    screening: Screening
    alphas: tuple[str, ...]
    base: tuple[str, ...]
    volatility: str
    reference_errors: Mapping[str, str] = field(default_factory=dict)


def alpha_columns(alphas: Sequence[PartChoice]) -> tuple[str, ...]:
    """알파마다의 열 이름. 시세에서 계산하는 종목마다의 숫자가 아니거나 겹치면 ValueError.

    @doc: knowledge/semantic/design/Backtest.md#614-알파-검사의-기간과-입력
    """
    if isinstance(alphas, PartChoice) or not alphas:
        raise ValueError("alphas must have at least one feature")
    names = []
    for choice in alphas:
        if not isinstance(choice, PartChoice):
            raise TypeError(f"alphas must hold PartChoice, got {type(choice).__name__}")
        part = find_part(PartKind.FEATURE, choice.name)
        if is_tool_column(choice) and not isinstance(part, StockFeature):
            raise ValueError(
                f"{choice.name} is a sequence per stock that an agent's code computed; a screening ranks stocks "
                "by one number each, so it takes tool_column only. Use a sequence in an experiment instead"
            )
        if not isinstance(part, StockFeature):
            raise ValueError(f"{choice.name} is not one number per stock computed from prices")
        names.append(part.column(choice.params))
    if len(set(names)) != len(names):
        raise ValueError(f"alphas must not repeat, got columns {names}")
    return tuple(names)


def required_indexes(features: Sequence[PartChoice]) -> tuple[str, ...]:
    """통계량들이 종가를 쓰는 지수의 이름. 이름순이고 겹치지 않는다.

    @doc: knowledge/semantic/design/Backtest.md#614-알파-검사의-기간과-입력
    """
    return tuple(
        sorted(
            {
                name
                for choice in features
                for name in cast(Feature, find_part(PartKind.FEATURE, choice.name)).indexes(
                    choice.params
                )
            }
        )
    )


def required_external_inputs(features: Sequence[PartChoice]) -> tuple[str, ...]:
    """통계량들이 읽는 시세 밖의 입력의 이름. 이름순이고 겹치지 않는다.

    @doc: knowledge/semantic/design/Backtest.md#614-알파-검사의-기간과-입력
    """
    return tuple(
        sorted(
            {
                name
                for choice in features
                for name in cast(Feature, find_part(PartKind.FEATURE, choice.name)).external_inputs(
                    choice.params
                )
            }
        )
    )


def find_screening_period(
    trading_days: Sequence[date], *, as_of: date, answer_days: int, window: int, settings: ResearchSettings
) -> ScreeningPeriod:
    """자료의 첫날(통계량 창이 차는 날)부터, 비교 기간 첫날 앞에 A일을 띄운 날까지다.

    @doc: knowledge/semantic/design/Backtest.md#614-알파-검사의-기간과-입력
    """
    split = split_holdout(trading_days, as_of=as_of, gap_days=settings.gap_days)
    open_days = [day for day in trading_days if day <= split.open_end]
    if len(open_days) < settings.comparison_days:
        raise ValueError("the open period is shorter than the comparison period")
    first_comparison = len(open_days) - settings.comparison_days
    last = first_comparison - answer_days - 1
    first = window - 1
    # 쌍의 네 토막 사이를 A일씩 띄우므로 4A일보다 짧으면 잴 수 없다.
    if last - first + 1 < 4 * answer_days:
        raise ValueError(
            f"only {max(last - first + 1, 0)} days are left before the comparison period, "
            f"fewer than {4 * answer_days}"
        )
    return ScreeningPeriod(
        split=split,
        comparison_start=open_days[first_comparison],
        first_day=open_days[first],
        last_day=open_days[last],
        data_end=open_days[first_comparison - 1],
    )


def find_alpha_period(
    trading_days: Sequence[date],
    *,
    as_of: date,
    alphas: Sequence[PartChoice],
    target: PartChoice,
    settings: ResearchSettings,
) -> ScreeningPeriod:
    """알파들을 검사할 기간. run_screening이 쓰는 것과 같다.

    @doc: knowledge/semantic/design/Backtest.md#614-알파-검사의-기간과-입력
    """
    target = target.normalized(PartKind.TARGET)
    choices = [item.normalized(PartKind.FEATURE) for item in [*alphas, *BASE_FEATURES]]
    window = max(
        [find_part(PartKind.UNIVERSE, BASE_UNIVERSE.name).window(BASE_UNIVERSE.params)]
        + [find_part(PartKind.FEATURE, choice.name).window(choice.params) for choice in choices]
    )
    answer_days = cast(Target, find_part(PartKind.TARGET, target.name)).answer_days(target.params)
    return find_screening_period(
        trading_days, as_of=as_of, answer_days=answer_days, window=window, settings=settings
    )


def run_screening(
    *,
    data: DailyMarketData,
    as_of: date,
    alphas: Sequence[PartChoice],
    target: PartChoice,
    settings: ResearchSettings,
    make_pairs: bool = True,
    fake_alphas: int = 50,
    fake_answers: int = 40,
    seed: int = 0,
    references: Sequence[ReferenceAlpha] = (),
    reference_features: Sequence[PartChoice] = (),
    tool_columns: Mapping[str, ToolColumn] | None = None,
) -> ScreeningRun:
    """검사 기간의 거래일마다 알파와 기본 지표, 앞으로의 수익률을 만들어 검사한다.

    시세는 `data_end`(비교 기간 첫날의 전 거래일)까지만 읽는다. tool_columns는 알파와 비교용 알파가 읽는,
    에이전트의 코드가 계산한 열이다. 하나라도 빠뜨리면 시세를 읽기 앞에 ToolColumnError.

    @doc: knowledge/semantic/design/Backtest.md#614-알파-검사의-기간과-입력
    """
    columns = alpha_columns(alphas)
    references = tuple(references)
    for reference in references:
        if not isinstance(reference, ReferenceAlpha):
            raise TypeError(f"references must hold ReferenceAlpha, got {type(reference).__name__}")
    reference_features = tuple(reference_features)
    for choice in reference_features:
        if not isinstance(choice, PartChoice):
            raise TypeError(f"reference_features must hold PartChoice, got {type(choice).__name__}")
    # 비교용 알파의 열도 여기서 본다. 아래에서 계산할 수 없는 통계량과 섞여 조용히 빠지지 않게 한다.
    require_tool_columns([*alphas, *reference_features], tool_columns)
    if not isinstance(target, PartChoice):
        raise TypeError(f"target must be PartChoice, got {type(target).__name__}")
    target = target.normalized(PartKind.TARGET)
    part = cast(Target, find_part(PartKind.TARGET, target.name))
    if not part.is_tradable:
        raise ValueError(f"{target.name} is not a return that can be traded")
    horizon_days = part.horizon_days(target.params)
    answer_days = part.answer_days(target.params)
    # 알파가 기본 지표와 같으면 한 번만 계산한다.
    unique = {
        choice.sort_key: choice
        for choice in (item.normalized(PartKind.FEATURE) for item in [*alphas, *BASE_FEATURES])
    }
    choices = list(unique.values())
    period = find_alpha_period(
        data.trading_days(), as_of=as_of, alphas=alphas, target=target, settings=settings
    )
    visible = PastMarketData(data, period.data_end)
    trading_days = list(visible.trading_days())
    days = [day for day in trading_days if period.first_day <= day <= period.last_day]
    full_bars = any(
        find_part(PartKind.FEATURE, choice.name).uses_full_bars(choice.params) for choice in choices
    ) or part.buys_at_next_open
    # 시세 밖의 입력은 그것을 읽는 알파가 있을 때만 읽는다. 없으면 앞과 같은 요청이다.
    external = required_external_inputs(choices)
    series = visible.daily_series(full_bars=full_bars, external=external)
    names = required_indexes(choices)
    features = compute_selected_features(
        trading_days,
        series,
        days,
        universe=BASE_UNIVERSE,
        features=choices,
        horizon_days=horizon_days,
        indexes=visible.index_closes(names) if names else None,
        tool_columns=tool_columns,
    )
    known = {column for row in features.values() for values in row.values() for column in values}
    extra = [
        choice.normalized(PartKind.FEATURE)
        for choice in reference_features
        if cast(Feature, find_part(PartKind.FEATURE, choice.name)).column(choice.params) not in known
    ]
    errors: dict[str, str] = {}
    if extra:
        errors = _add_reference_columns(
            features, visible, series, full_bars, external, trading_days, days, extra, horizon_days,
            tool_columns,
        )  # fmt: skip
    compute = compute_future_open_returns if part.buys_at_next_open else compute_future_returns
    returns = compute(
        trading_days,
        series,
        {day: row.keys() for day, row in features.items()},
        horizon_days=horizon_days,
    )
    base = tuple(
        find_part(PartKind.FEATURE, choice.name).column(choice.params) for choice in BASE_FEATURES
    )
    volatility = base[-1]
    # 검사는 통계량과 수익률만 쓴다. 다 쓴 시세를 들고 있으면 가장 큰 메모리가 그만큼 는다.
    del series, visible
    screening = screen_alphas(
        features,
        returns,
        alphas=list(columns),
        base=[name for name in base if name not in columns],
        volatility=volatility,
        answer_days=answer_days,
        make_pairs=make_pairs,
        fake_alphas=fake_alphas,
        fake_answers=fake_answers,
        seed=seed,
        references=references,
    )
    return ScreeningRun(
        period=period,
        screening=screening,
        alphas=columns,
        base=base,
        volatility=volatility,
        reference_errors=errors,
    )


def _add_reference_columns(
    features: dict[date, dict[Instrument, dict[str, FeatureValue]]],
    visible: PastMarketData,
    candidate_series: Mapping[Instrument, DailySeries],
    candidate_full_bars: bool,
    candidate_external: Sequence[str],
    trading_days: Sequence[date],
    days: Sequence[date],
    choices: Sequence[PartChoice],
    horizon_days: int,
    tool_columns: Mapping[str, ToolColumn] | None,
) -> dict[str, str]:
    """비교용 알파의 열을 따로 계산해, 후보의 종목의 줄에 그 종목의 값이 있으면 더한다.

    후보의 종목군과 기간을 바꾸지 않는다. 통계량마다 따로 계산하고, 계산할 수 없는 것은 열을
    비워 두고(검사가 계산할 수 없는 비교용 알파로 낸다) 열 이름마다 그 오류의 글을 낸다. 에이전트의 코드가
    계산한 열은 넘겼는지를 부르는 쪽이 이미 보았으므로, 여기서 나는 그 오류는 옛 열에 새 날이나 종목이 없는 것이다.
    """
    full_bars = any(
        find_part(PartKind.FEATURE, choice.name).uses_full_bars(choice.params) for choice in choices
    )
    errors: dict[str, str] = {}
    # 후보를 계산하며 읽은 시세가 필요한 것(시가·고가·저가, 시세 밖의 입력)을 모두 가졌으면 다시 읽지 않는다.
    plain = candidate_series
    if full_bars and not candidate_full_bars:
        plain = visible.daily_series(full_bars=True)
    have = set(candidate_external)
    # 시세 밖의 입력을 더 읽어야 하는 비교용 알파는 그 입력을 넣은 시세로 따로 계산한다. 읽지 못하면
    # (원천이 없음, 모으지 않은 자료) 그 알파들만 계산할 수 없는 것으로 남긴다.
    needing = [choice for choice in choices if set(required_external_inputs([choice])) - have]
    wider: Mapping[Instrument, DailySeries] | None = None
    if needing:
        try:
            wider = visible.daily_series(
                full_bars=full_bars or candidate_full_bars,
                external=sorted(have | set(required_external_inputs(needing))),
            )
        except (ValueError, LookupError) as error:
            for choice in needing:
                column = cast(Feature, find_part(PartKind.FEATURE, choice.name)).column(choice.params)
                errors[column] = f"{type(error).__name__}: {error}"

    def compute(group: Sequence[PartChoice]) -> dict[date, dict[Instrument, dict[str, FeatureValue]]]:
        names = required_indexes(group)
        in_wider = any(choice in needing for choice in group)
        return compute_selected_features(
            trading_days,
            cast(Mapping[Instrument, DailySeries], wider) if in_wider else plain,
            days,
            universe=BASE_UNIVERSE,
            features=list(group),
            horizon_days=horizon_days,
            indexes=visible.index_closes(names) if names else None,
            tool_columns=tool_columns,
        )

    # 함께 계산하면 한 열이라도 없는 종목의 줄이 모두 빠지므로, 열마다 따로 계산한다.
    found = []
    for choice in choices:
        if wider is None and choice in needing:
            continue
        try:
            found.append(compute([choice]))
        except (ValueError, LookupError, MissingIndexError) as error:
            column = cast(Feature, find_part(PartKind.FEATURE, choice.name)).column(choice.params)
            errors[column] = f"{type(error).__name__}: {error}"
            if isinstance(error, ToolColumnError):
                _LOG.warning("the reference alpha %s was not computed: %s", column, error)
    wanted = {
        cast(Feature, find_part(PartKind.FEATURE, choice.name)).column(choice.params) for choice in choices
    }
    for computed in found:
        for day, rows in features.items():
            extra = computed.get(day, {})
            for instrument, row in rows.items():
                values = extra.get(instrument)
                if values is not None:
                    row.update({name: value for name, value in values.items() if name in wanted})
    return errors
