"""2층의 잠근 시험(관문 4)과 비용 견딤(관문 5): 확인을 지난 전략 하나를 홀드아웃에서 한 번 재고 장부에 적는다.

@doc: knowledge/semantic/design/Experiments.md#918-2층의-잠근-시험과-비용-견딤
"""

import dataclasses
import fcntl
import os
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path

from roboframework.backtest import (
    DailyMarketData,
    HoldoutAlreadyUsedError,
    HoldoutAttempt,
    HoldoutLedger,
    HoldoutSplit,
    PastMarketData,
    PredictionTable,
    ResearchSettings,
    quarter_of,
    split_holdout,
)
from roboframework.backtest.gate_measure import GateMeasure, period_days, predict_table
from roboframework.backtest.holdout import read_returns
from roboframework.backtest.strategy_comparison import DAILY_SINGLE_TRANCHE
from roboframework.market import Market, require_aware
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
from .confirmation_run import folder_sha256, pooled_cost_gate, require_open_model, save_returns
from .counted_run import (
    LocalSession,
    ProcessSession,
    require_loader,
    require_writable_folder,
    returns_file,
    run_recorded,
)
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
class PortfolioHoldoutVerdict:
    """2층의 잠근 시험이 보이는 것. 홀드아웃의 값은 넣지 않는다. 관문 4를 지나지 못하면 관문 5는 None이다.

    @doc: knowledge/semantic/design/Experiments.md#918-2층의-잠근-시험과-비용-견딤
    """

    candidate_id: str
    name: str
    holdout_passed: bool
    cost_passed: bool | None
    failed_conditions: tuple[str, ...]
    attempt_count: int
    start: date
    day_count: int

    @property
    def is_accepted(self) -> bool:
        """관문 4와 5를 모두 지나 2층 합격이면 참."""
        return self.holdout_passed and self.cost_passed is True

    def to_document(self) -> dict[str, object]:
        """명령이 출력하는 JSON 값."""
        return {
            "candidate_id": self.candidate_id,
            "name": self.name,
            "outcome": "passed" if self.is_accepted else "failed",
            "measured": {"start": self.start.isoformat(), "day_count": self.day_count},
            "gates": {"holdout": self.holdout_passed, "cost": self.cost_passed},
            "failed_conditions": list(self.failed_conditions),
            "holdout_count": self.attempt_count,
        }


@dataclass(frozen=True, slots=True, kw_only=True)
class TestedPortfolio:
    """장부에서 읽은, 끝난 잠근 시험. failure가 None이면 2층 합격이고, day는 관문 5를 지난 날이다.

    @doc: knowledge/semantic/design/Experiments.md#918-2층의-잠근-시험과-비용-견딤
    """

    started_at: datetime
    day: date
    failure: str | None
    provisional: str | None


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
        if not isinstance(settings, ResearchSettings):
            raise TypeError(f"settings must be ResearchSettings, got {type(settings).__name__}")
        if load_data is not None:
            require_loader(load_data)
        self._data = data
        self._settings = settings
        self._directory = Path(directory)
        self._ledger = HoldoutLedger(directory, limit=settings.holdout_limit)
        self._confirmations = ConfirmationLedger(confirmation_directory, record=PortfolioConfirmationAttempt)
        self._layer1 = ConfirmationLedger(layer1_directory)
        self._predictions = predictions
        self._load_data = load_data
        self._clock = clock or (lambda: datetime.now(UTC))
        self._create_ledger = create_ledger
        self._criteria = criteria
        self._layer1_version = layer1_criteria.version
        # 부르는 쪽이 지난 분기의 경계를 주어 그 분기의 상한을 피하지 못하게 직접 정한다.
        today = require_aware(self._clock(), "clock").astimezone(Market.KR.timezone).date()
        self._quarter = quarter_of(today)
        self._split = split_holdout(data.trading_days(), as_of=today, gap_days=settings.gap_days)

    def test(self, folder: str | os.PathLike[str], candidate: str) -> PortfolioHoldoutVerdict:
        """잠근 시험을 한 번 한다. 미리 알 수 있는 실패는 적기 전에 거절하고, 준비를 마치면 적은 뒤에만 홀드아웃을 잰다."""
        record = read_passed_portfolio(self._confirmations.directory, candidate, criteria=self._criteria)
        require_not_tested(self._ledger, candidate)
        if record.settings_id != self._settings.id:
            raise ValueError("the research settings are not the ones of the confirmation")
        model = load_experiment_model(folder)
        experiment_id = model.experiment.id
        layer1_passed = passed_layer1(self._layer1, self._layer1_version)
        source = self._confirmed_with(record, model, layer1_passed)
        require_open_model(model, self._settings, self._split.open_end)
        uses_forecast = candidate_choice(record.portfolio).build(model.experiment.horizon_days).uses_forecast
        confirmed = returns_file(self._confirmations, source)
        if read_returns(confirmed) is None:
            raise ValueError(f"the returns of the confirmation {confirmed} are missing, so gate 5 cannot be measured")
        model_sha256 = folder_sha256(folder)
        if self._load_data is not None:
            del model
        self._prepare_folder()
        started = self._attempt(record, experiment_id)
        self._ledger.require_open(started)
        returns = self._ledger.returns_path(started)
        if returns.exists():
            raise ValueError(f"a returns file for {candidate} already exists without a ledger record")
        require_writable_folder(returns.parent)
        with hold_test(self._directory, candidate):
            arguments = (self._settings.to_json(), os.fspath(folder), dict(record.portfolio), self._split)
            # 준비는 홀드아웃의 날을 예측하거나 돌리지 않는다. 여기서 실패하면 세지 않는다.
            session = (
                ProcessSession(self._load_data, prepare_locked, measure_locked, arguments)
                if self._load_data is not None
                else LocalSession(prepare_locked(self._data, *arguments), measure_locked)
            )
            started = self._attempt(record, experiment_id)

            def check() -> None:
                if started.quarter != self._quarter:
                    raise ValueError(f"the holdout of {self._quarter} is over; run the command again")
                # 다른 분기의 장부에 적힌 것은 begin이 보지 않는다.
                require_not_tested(self._ledger, candidate)
                require_writable_folder(returns.parent)

            def judge(found: Mapping[str, object]) -> tuple[HoldoutAttempt, PortfolioHoldoutVerdict]:
                measured: GateMeasure = found["candidate"]  # type: ignore[assignment]
                values, failed = judge_locked(found, self._criteria)
                # 판정을 적기 전에 날마다의 수익을 남긴다. 관문 5는 두 파일로만 잰다.
                saved = save_returns(returns, measured)
                cost = None
                if not failed:
                    cost = pooled_cost_gate(confirmed, returns, criteria=self._criteria)
                    if not cost["passed"]:
                        failed = ("cost",)
                measures = {
                    "layer": 2,
                    "name": record.portfolio["name"],
                    "predictions": experiment_id,
                    "confirmed_with": source,
                    "model_sha256": model_sha256,
                    "criteria_version": self._criteria.version,
                    "provisional": "1층 미합격" if uses_forecast and experiment_id not in layer1_passed else None,
                    "holdout": values,
                    "cost": cost,
                    "failed_conditions": list(failed),
                    "returns_saved": saved,
                    "judged_on": self._clock().astimezone(Market.KR.timezone).date().isoformat(),
                }
                finished = dataclasses.replace(
                    started, passed=bool(values["passed"]), metrics=measured.backtest.metrics, measures=measures
                )
                return finished, PortfolioHoldoutVerdict(
                    candidate_id=candidate,
                    name=str(record.portfolio["name"]),
                    holdout_passed=bool(values["passed"]),
                    cost_passed=None if cost is None else bool(cost["passed"]),
                    failed_conditions=failed,
                    attempt_count=self._ledger.count(),
                    start=measured.start,
                    day_count=len(measured.benchmark),
                )

            return run_recorded(
                self._ledger, session, started, judge, check=check, name=f"the locked test of {candidate}"
            )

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

    def _prepare_folder(self) -> None:
        """장부의 기록이 하나도 없으면 새로 만든다고 밝혔을 때만 쓴다. 잘못 친 경로에서 횟수를 처음부터 세지 않게 한다."""
        if not self._create_ledger and self._ledger.count() == 0:
            raise ValueError(
                f"the holdout folder {self._directory} has no record; say that a new ledger is wanted to use it"
            )
        self._directory.mkdir(parents=True, exist_ok=True)

    def _attempt(self, record: PortfolioConfirmationAttempt, experiment_id: str) -> HoldoutAttempt:
        return HoldoutAttempt(
            experiment_id=record.candidate_id,
            model_name=f"portfolio {record.portfolio['name']}",
            model_version=experiment_id[:12],
            split=self._split,
            started_at=self._clock(),
        )


def require_not_tested(ledger: HoldoutLedger, candidate: str) -> None:
    """어느 분기에든 이 후보의 잠근 시험이 있으면 언제 어떻게 끝났는지와 함께 HoldoutAlreadyUsedError.

    @doc: knowledge/semantic/design/Experiments.md#918-2층의-잠근-시험과-비용-견딤
    """
    for item in ledger.find(candidate):
        if not item.is_finished:
            result = "not finished (counted once)"
        else:
            failure = _failure(item)
            result = "passed" if failure is None else failure
        raise HoldoutAlreadyUsedError(
            f"candidate {candidate} already had its locked test at {item.started_at.isoformat()}: {result}"
        )


def read_tested(directory: str | os.PathLike[str], candidate: str) -> TestedPortfolio | None:
    """장부에서 이 후보의 잠근 시험이 어떻게 끝났는지 읽는다. 없거나 지금 돌고 있으면 None이다.

    끝나지 않은 기록은 돌고 있는 시험이 없으면 죽은 것이라 지나지 못한 것으로 본다.

    @doc: knowledge/semantic/design/Experiments.md#918-2층의-잠근-시험과-비용-견딤
    """
    ledger = HoldoutLedger(directory, limit=1)
    if not ledger.find(candidate):
        return None
    try:
        with hold_test(directory, candidate):
            # 잠금을 쥔 뒤에 읽어야, 방금 끝난 시험을 죽은 것으로 보지 않는다.
            attempt = ledger.find(candidate)[0]
    except ValueError:
        return None
    measures = attempt.measures or {}
    judged_on = measures.get("judged_on")
    return TestedPortfolio(
        started_at=attempt.started_at,
        # 끝내지 못했거나 오류로 끝난 것은 판정한 날이 없어 시작한 날이다.
        day=attempt.started_at.astimezone(Market.KR.timezone).date()
        if judged_on is None
        else date.fromisoformat(str(judged_on)),
        failure=_failure(attempt) if attempt.is_finished else "the locked test did not finish",
        provisional=measures.get("provisional"),  # type: ignore[arg-type]
    )


@contextmanager
def hold_test(directory: str | os.PathLike[str], candidate: str) -> Iterator[None]:
    """이 후보의 시험이 도는 동안 잠금 파일을 쥔다. 다른 프로세스가 쥐고 있으면 ValueError. 죽으면 저절로 풀린다.

    @doc: knowledge/semantic/design/Experiments.md#918-2층의-잠근-시험과-비용-견딤
    """
    with (Path(directory) / f".{candidate}.lock").open("w") as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ValueError(f"the locked test of {candidate} is running in another process") from None
        yield


def _failure(attempt: HoldoutAttempt) -> str | None:
    """끝난 시험이 지나지 못한 까닭. 조건의 이름만 적고 값은 적지 않는다. 지났으면 None."""
    if attempt.error is not None:
        return "the locked test failed with an error"
    failed = (attempt.measures or {}).get("failed_conditions")
    if not isinstance(failed, list):
        raise ValueError(f"the holdout record of {attempt.experiment_id} is not a layer 2 test")
    if not failed:
        return None
    gate = 5 if attempt.passed else 4
    return f"failed gate {gate} ({', '.join(failed)})"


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
    visible = PastMarketData(data, split.holdout_end)
    days = list(visible.trading_days())
    if split.holdout_start not in days or days[-1] != split.holdout_end:
        raise ValueError(f"the data does not have the holdout from {split.holdout_start} to {split.holdout_end}")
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
