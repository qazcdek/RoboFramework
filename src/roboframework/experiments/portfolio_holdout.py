"""2층의 잠근 시험(관문 4)과 비용 견딤(관문 5): 확인을 지난 전략 하나를 홀드아웃에서 한 번 재고 장부에 적는다.

@doc: knowledge/semantic/design/Experiments.md#918-2층의-잠근-시험과-비용-견딤
"""

import dataclasses
import os
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import date, datetime

from roboframework.backtest import (
    DailyMarketData,
    HoldoutSplit,
    PredictionTable,
    ResearchSettings,
)
from roboframework.backtest.gate_measure import GateMeasure, period_days, predict_table
from roboframework.backtest.strategy_comparison import DAILY_SINGLE_TRANCHE
from roboframework.models import (
    PORTFOLIO_RULES_VERSION,
    ExperimentModel,
    InverseVolatilityRule,
    load_experiment_model,
)

from .acceptance import (
    CRITERIA,
    PORTFOLIO_CRITERIA,
    AcceptanceCriteria,
    added_t,
    combined_t,
    holdout_gate,
    money_t,
    seed_sharpes,
)
from .confirmation import ConfirmationLedger, PortfolioConfirmationAttempt, read_passed_portfolio
from .confirmation_run import folder_sha256, require_open_model
from .counted_run import returns_file
from .locked_run import LockedCandidate, LockedRun, LockedVerdict, holdout_data, require_not_tested
from .portfolio_confirmation import (
    PortfolioMeter,
    adjusted_returns,
    candidate_choice,
    existing_choices,
    passed_layer1,
    portfolio_candidate,
    require_indexes,
)


@dataclass(frozen=True, slots=True, kw_only=True)
class PortfolioHoldoutVerdict(LockedVerdict):
    """2층의 잠근 시험이 보이는 것. 홀드아웃의 값은 넣지 않는다. 관문 4를 지나지 못하면 관문 5는 None이다.

    @doc: knowledge/semantic/design/Experiments.md#918-2층의-잠근-시험과-비용-견딤
    """

    name: str

    def to_document(self) -> dict[str, object]:
        """명령이 출력하는 JSON 값."""
        return {"name": self.name, **LockedVerdict.to_document(self)}


class PortfolioHoldoutRunner:
    """2층 확인을 통과한 후보 하나를 홀드아웃에서 재 관문 4와 5를 판정하고 홀드아웃 장부에 적는다.

    predictions는 매일의 목표가 쓰는 운용 시도의 예측의 실험 ID다.

    @doc: knowledge/semantic/design/Experiments.md#918-2층의-잠근-시험과-비용-견딤
    """

    def __init__(
        self,
        *,
        data: DailyMarketData,
        settings: ResearchSettings,
        directory: str | os.PathLike[str],
        confirmation_directory: str | os.PathLike[str],
        layer1_directory: str | os.PathLike[str],
        predictions: str,
        load_data: Callable[[], DailyMarketData] | None = None,
        clock: Callable[[], datetime] | None = None,
        create_ledger: bool = False,
        criteria: AcceptanceCriteria = PORTFOLIO_CRITERIA,
        layer1_criteria: AcceptanceCriteria = CRITERIA,
    ) -> None:
        self._run = LockedRun(
            data=data,
            settings=settings,
            directory=directory,
            criteria=criteria,
            load_data=load_data,
            clock=clock,
            create_ledger=create_ledger,
        )
        self._confirmations = ConfirmationLedger(confirmation_directory, record=PortfolioConfirmationAttempt)
        self._layer1 = ConfirmationLedger(layer1_directory)
        self._predictions = predictions
        self._criteria = criteria
        self._layer1_version = layer1_criteria.version

    def test(self, folder: str | os.PathLike[str], candidate: str) -> PortfolioHoldoutVerdict:
        """잠근 시험을 한 번 한다. 미리 알 수 있는 실패는 적기 전에 거절하고, 준비를 마치면 적은 뒤에만 홀드아웃을 잰다."""
        record = read_passed_portfolio(self._confirmations.directory, candidate, criteria=self._criteria)
        require_not_tested(self._run.ledger, candidate)
        settings = self._run.settings
        if record.settings_id != settings.id:
            raise ValueError("the research settings are not the ones of the confirmation")
        model = load_experiment_model(folder)
        experiment_id = model.experiment.id
        layer1_passed = passed_layer1(self._layer1, self._layer1_version)
        source = self._confirmed_with(record, model, layer1_passed)
        require_open_model(model, settings, self._run.split.open_end)
        uses_forecast = candidate_choice(record.portfolio).build(model.experiment.horizon_days).uses_forecast
        # 새 프로세스에서 다시 읽는다. 이 프로세스에는 남기지 않는다.
        del model
        name = str(record.portfolio["name"])
        verdict, _ = self._run.run(
            LockedCandidate(
                candidate_id=candidate,
                layer=2,
                title=f"portfolio {name}",
                version=experiment_id[:12],
                confirmed_returns=returns_file(self._confirmations, source),
                model_sha256=folder_sha256(folder),
                facts={
                    "name": name,
                    "predictions": experiment_id,
                    "confirmed_with": source,
                    "provisional": "1층 미합격" if uses_forecast and experiment_id not in layer1_passed else None,
                },
            ),
            prepare=prepare_locked,
            measure=measure_locked,
            arguments=(os.fspath(folder), dict(record.portfolio)),
            judge=lambda found: judge_locked(found, self._criteria),
        )
        return PortfolioHoldoutVerdict(name=name, **dataclasses.asdict(verdict))

    def _confirmed_with(
        self, record: PortfolioConfirmationAttempt, model: ExperimentModel, layer1_passed: set[str]
    ) -> str:
        """이 모델로 시험해도 되는지 보고, 관문 5가 쓸 확인 구간의 수익의 후보 ID를 준다(Portfolio.md 12.6)."""
        portfolio, own = record.portfolio, model.experiment.id
        confirmed = str(portfolio["predictions"])
        # 1층의 예측이 바뀌었으면(운용이 1층을 지난 새 예측을 쓰면) 새 예측으로, 아니면 확인한 예측으로 시험한다.
        wanted = self._predictions if self._predictions in layer1_passed else confirmed
        if own != wanted:
            raise ValueError(f"the model is experiment {own}, but the locked test needs the predictions of {wanted}")
        choice = candidate_choice(portfolio)
        if portfolio["rules_version"] != PORTFOLIO_RULES_VERSION or portfolio["resolved"] != choice.resolved():
            raise ValueError("the portfolio strategies changed after the confirmation")
        horizon = model.experiment.horizon_days
        if own == confirmed or not choice.build(horizon).uses_forecast:
            return record.candidate_id
        review = portfolio_candidate(choice, horizon_days=horizon, experiment_id=own, review=True)
        if not any(
            item.candidate_id == review and item.passed and item.criteria_version == self._criteria.version
            for item in self._confirmations.attempts()
        ):
            raise ValueError("the candidate has not passed its review with the new predictions (confirm-portfolio --review)")
        return review


@dataclass(slots=True, kw_only=True)
class PreparedLocked:
    """준비를 마친 잠근 시험. 홀드아웃의 날은 아직 예측하지도 돌리지도 않았다.

    @doc: knowledge/semantic/design/Experiments.md#918-2층의-잠근-시험과-비용-견딤
    """

    model: ExperimentModel
    meter: PortfolioMeter
    days: list[date]
    start: date
    end: date


def prepare_locked(
    data: DailyMarketData, settings_json: str, folder: str, portfolio: Mapping[str, object], split: HoldoutSplit
) -> PreparedLocked:
    """시세와 모델을 열고, 후보와 E의 전략을 만들 수 있는지, 창과 지수가 다 있는지만 본다. 값을 보지 않는다.

    @doc: knowledge/semantic/design/Experiments.md#918-2층의-잠근-시험과-비용-견딤
    """
    settings = ResearchSettings.from_json(settings_json)
    model = load_experiment_model(folder)
    experiment = model.experiment
    visible = holdout_data(data, split)
    days = list(visible.trading_days())
    meter = PortfolioMeter(
        data=visible,
        settings=settings,
        portfolio=portfolio,
        experiment_id=experiment.id,
        horizon_days=experiment.horizon_days,
        answer_days=experiment.answer_days,
        is_calibrated=experiment.calibration is not None,
    )
    choices = {**existing_choices(portfolio), str(portfolio["name"]): candidate_choice(portfolio)}
    wanted = set(
        period_days(
            visible, split.holdout_start, split.holdout_end, horizon_days=experiment.horizon_days, settings=settings
        )
    )
    if any(isinstance(choice.build(experiment.horizon_days), DAILY_SINGLE_TRANCHE) for choice in choices.values()):
        # 몫 하나로 날마다 고르는 전략은 첫날에 바로 전 거래일의 고름을 쓴다.
        wanted.add(days[days.index(split.holdout_start) - 1])
    first = min(wanted)
    empty = PredictionTable(prediction_name=experiment.prediction_name, days={})
    strategies = {name: meter.strategies(choice, empty)[0] for name, choice in choices.items()}
    short = sorted(name for name, item in strategies.items() if item.history_days > days.index(first) + 1)
    if short:
        raise ValueError(f"{short} need more trading days before {first}")
    require_indexes(visible, days, strategies, first, split.holdout_end)
    return PreparedLocked(model=model, meter=meter, days=sorted(wanted), start=split.holdout_start, end=split.holdout_end)


def measure_locked(prepared: PreparedLocked) -> dict[str, object]:
    """홀드아웃을 예측하고 후보와 E를 돌린다. 장부에 적은 뒤에만 부른다.

    @doc: knowledge/semantic/design/Experiments.md#918-2층의-잠근-시험과-비용-견딤
    """
    meter = prepared.meter
    table = predict_table(prepared.model, meter.data, prepared.days)
    period = (table, prepared.start, prepared.end)
    return {
        "candidate": meter.alone(candidate_choice(meter.portfolio), *period),
        "existing": meter.account(existing_choices(meter.portfolio), InverseVolatilityRule(), *period),
    }


def judge_locked(
    found: Mapping[str, object], criteria: AcceptanceCriteria = PORTFOLIO_CRITERIA
) -> tuple[dict[str, object], tuple[str, ...]]:
    """관문 4(S > 0, m₂ > 0)의 값과 지키지 못한 조건의 이름.

    @doc: knowledge/semantic/design/Experiments.md#918-2층의-잠근-시험과-비용-견딤
    """
    candidate: GateMeasure = found["candidate"]  # type: ignore[assignment]
    sharpe = seed_sharpes(candidate.seed_returns, candidate.benchmark)
    t_money = money_t(sharpe.mean, len(candidate.benchmark))
    t_added = added_t(adjusted_returns(candidate), adjusted_returns(found["existing"]))  # type: ignore[arg-type]
    m = combined_t(t_added, t_money)
    gate = holdout_gate(sharpe=sharpe.mean, m=m, criteria=criteria)
    failed = [name for name, ok in (("sharpe", sharpe.mean > 0), ("m", m > criteria.holdout_m)) if not ok]
    return {
        "passed": gate.passed,
        "failures": list(gate.failures),
        "sharpe": sharpe.mean,
        "seed_sharpes": list(sharpe.values),
        "money_t": t_money,
        "added_t": t_added,
        "m": m,
        "start": candidate.start.isoformat(),
        "end": candidate.end.isoformat(),
        "day_count": len(candidate.benchmark),
    }, tuple(failed)
