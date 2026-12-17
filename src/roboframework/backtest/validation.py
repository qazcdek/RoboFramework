"""워크포워드로 구간마다 학습하고 검증 구간을 백테스트한다.

@doc: knowledge/semantic/design/Backtest.md#63-run_walk_forward
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Protocol

from roboframework.allocation import CostModel
from roboframework.features import FEATURE_WINDOW, PREDICTION_DAYS, DailySeries
from roboframework.market import Instrument
from roboframework.models import (
    PredictionModel,
    RankCorrelation,
    RiskPremiumModel,
    TradingPolicy,
    UniverseReturnError,
    measure_rank_correlation,
    measure_universe_return_error,
)

from .market_data import DailyMarketData, PastMarketData
from .model_strategy import DEFAULT_REBALANCE_DAYS, ModelStrategy
from .runner import BacktestResult, require_run_settings, run_backtest
from .splits import HoldoutSplit, WalkForwardFold, require_length, split_holdout, walk_forward


class TrainModel(Protocol):
    """학습 기간의 시세로 예측 모델을 만드는 함수의 모양.

    @doc: knowledge/semantic/design/Backtest.md#63-run_walk_forward
    """

    def __call__(
        self,
        trading_days: Sequence[date],
        series: Mapping[Instrument, DailySeries],
        *,
        rates: Mapping[date, Decimal],
        start: date,
        end: date,
        version: str,
    ) -> PredictionModel:
        """start부터 end까지로 학습한 모델."""


@dataclass(frozen=True, slots=True, kw_only=True)
class FoldResult:
    """워크포워드 구간 하나의 모델과 검증 결과.

    @doc: knowledge/semantic/design/Backtest.md#63-run_walk_forward
    """

    fold: WalkForwardFold
    model: PredictionModel
    training_correlation: RankCorrelation
    validation_correlation: RankCorrelation
    training_universe_error: UniverseReturnError | None
    validation_universe_error: UniverseReturnError | None
    backtest: BacktestResult

    @property
    def model_name(self) -> str:
        """모델 설명서의 이름."""
        return self.model.manifest.name

    @property
    def model_version(self) -> str:
        """모델 설명서의 버전."""
        return self.model.manifest.version

    @property
    def total_return(self) -> float:
        """검증 구간의 총수익률."""
        return float(self.backtest.records[-1].equity / self.backtest.initial_equity - 1)

    @property
    def index_return(self) -> float:
        """같은 기간 비교 지수의 수익률."""
        return float(self.backtest.records[-1].index_value / self.backtest.initial_index - 1)

    @property
    def excess_return(self) -> float:
        """총수익률에서 지수 수익률을 뺀 값."""
        return self.total_return - self.index_return


@dataclass(frozen=True, slots=True, kw_only=True)
class WalkForwardResult:
    """홀드아웃 경계와 이른 구간부터의 결과, 결과를 구분할 주기와 정책.

    @doc: knowledge/semantic/design/Backtest.md#63-run_walk_forward
    """

    split: HoldoutSplit
    folds: tuple[FoldResult, ...]
    rebalance_days: int
    policy_name: str
    policy_version: str


def run_walk_forward(
    *,
    data: DailyMarketData,
    as_of: date,
    train: TrainModel,
    policy: TradingPolicy,
    training_days: int,
    validation_days: int,
    initial_cash: Decimal,
    cost_model: CostModel,
    rebalance_days: int = DEFAULT_REBALANCE_DAYS,
    skip_threshold: Decimal = Decimal("0.005"),
    annualization: int = 252,
) -> WalkForwardResult:
    """열린 구간을 나눠 구간마다 학습, 순위 상관, 백테스트를 차례로 한다.

    @doc: knowledge/semantic/design/Backtest.md#63-run_walk_forward
    """
    # 학습은 오래 걸리므로 틀린 설정은 시작하기 전에 알린다.
    if not callable(train):
        raise TypeError("train must be callable")
    if not isinstance(policy, TradingPolicy):
        raise TypeError(f"policy must be TradingPolicy, got {type(policy).__name__}")
    require_run_settings(initial_cash, cost_model, skip_threshold, annualization)
    require_length(validation_days, "validation_days")
    if validation_days <= PREDICTION_DAYS:
        raise ValueError(
            f"validation_days must be more than {PREDICTION_DAYS}, got {validation_days}"
        )
    split = split_holdout(
        data.trading_days(),
        as_of=as_of,
        feature_window=FEATURE_WINDOW,
        prediction_horizon=PREDICTION_DAYS,
    )
    require_length(rebalance_days, "rebalance_days")
    if rebalance_days > split.gap_days:
        raise ValueError(
            f"rebalance_days must not exceed the gap of {split.gap_days} days, "
            f"got {rebalance_days}"
        )
    open_data = PastMarketData(data, split.open_end)
    folds = walk_forward(
        open_data.trading_days(),
        training_days=training_days,
        validation_days=validation_days,
        gap_days=split.gap_days,
    )
    results = []
    for number, fold in enumerate(folds, start=1):
        days, series, rates = _history(open_data, fold.training_end, training_days)
        period = {"start": fold.training_start, "end": fold.training_end}
        model = train(days, series, rates=rates, **period, version=f"0.0.{number}")
        if not isinstance(model, PredictionModel):
            raise TypeError(f"train must return PredictionModel, got {type(model).__name__}")
        training_correlation = measure_rank_correlation(
            model, days, series, rates=rates, **period
        )
        training_error = _universe_error(model, days, series, **period)
        days, series, rates = _history(open_data, fold.validation_end, validation_days)
        period = {"start": fold.validation_start, "end": fold.validation_end}
        validation_correlation = measure_rank_correlation(
            model, days, series, rates=rates, **period
        )
        validation_error = _universe_error(model, days, series, **period)
        backtest = run_backtest(
            data=open_data,
            strategy=ModelStrategy(model=model, policy=policy, rebalance_days=rebalance_days),
            **period,
            initial_cash=initial_cash,
            cost_model=cost_model,
            skip_threshold=skip_threshold,
            annualization=annualization,
        )
        results.append(
            FoldResult(
                fold=fold,
                model=model,
                training_correlation=training_correlation,
                validation_correlation=validation_correlation,
                training_universe_error=training_error,
                validation_universe_error=validation_error,
                backtest=backtest,
            )
        )
    return WalkForwardResult(
        split=split,
        folds=tuple(results),
        rebalance_days=rebalance_days,
        policy_name=policy.manifest.name,
        policy_version=policy.manifest.version,
    )


def _universe_error(
    model: PredictionModel,
    trading_days: Sequence[date],
    series: Mapping[Instrument, DailySeries],
    *,
    start: date,
    end: date,
) -> UniverseReturnError | None:
    """종목군 평균을 따로 예측하는 모델이면 그 오차, 아니면 None."""
    if not isinstance(model, RiskPremiumModel):
        return None
    return measure_universe_return_error(model, trading_days, series, start=start, end=end)


def _history(
    data: PastMarketData, end: date, count: int
) -> tuple[Sequence[date], Mapping[Instrument, DailySeries], Mapping[date, Decimal]]:
    """end에서 끝나는 count거래일과, 그 첫날의 통계량에 필요한 앞 기간의 시세와 금리."""
    past = PastMarketData(data, end)
    length = count + FEATURE_WINDOW - 1
    return past.trading_days()[-length:], past.daily_series(length), past.risk_free_rates(length)
