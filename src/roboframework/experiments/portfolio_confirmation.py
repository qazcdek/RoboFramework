"""2층의 확인(관문 2·3): 포트폴리오 전략 하나를 2019년과 2020년에서 재고 2층 확인 장부에 적는다.

@doc: knowledge/semantic/design/Experiments.md#917-2층의-확인-명령
"""

import dataclasses
import hashlib
import json
import multiprocessing
import os
import statistics
import threading
from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal
from functools import partial
from pathlib import Path
from types import MappingProxyType
from typing import Any

from roboframework.backtest import (
    DailyMarketData,
    PastMarketData,
    PredictionTable,
    ResearchSettings,
    split_holdout,
)
from roboframework.backtest.comparison import BENCHMARK_CASH, EqualWeightStrategy, choose_largest
from roboframework.backtest.fills import FillModel
from roboframework.backtest.gate_measure import (
    AccountMeasure,
    DelistingCheck,
    GateMeasure,
    check_delistings,
    market_adjusted,
    measure_account,
    measure_strategies,
    period_days,
    predict_table,
)
from roboframework.backtest.model_strategy import PortfolioModelStrategy, reuse_portfolio_inputs
from roboframework.backtest.references import InverseVolatilityStrategy
from roboframework.backtest.strategy_comparison import DAILY_SINGLE_TRANCHE, make_portfolio_strategies
from roboframework.backtest.validation import make_schedule
from roboframework.market import Market, require_aware
from roboframework.models import (
    PORTFOLIO_RULES_VERSION,
    AllocationRule,
    EqualWeightRule,
    InverseVolatilityRule,
    load_experiment_model,
)
from roboframework.storage.backfill import BackfillStatus

from .acceptance import (
    CRITERIA,
    PORTFOLIO_CRITERIA,
    AcceptanceCriteria,
    added_t,
    annual_alpha,
    combined_t,
    cost_gate,
    money_t,
    positive_quarter_share,
    seed_sharpes,
    yearly_mean_t,
)
from .allocation import AllocationSetting
from .confirmation import PORTFOLIO_KINDS, ConfirmationLedger, PortfolioConfirmationAttempt
from .confirmation_run import (
    CONFIRMATION_FIRST_DAY,
    CONFIRMATION_REQUIRED_YEARS,
    HOLD_LIMIT,
    LIQUIDATION_LIMIT,
    STRESS_PERIOD,
    STRESS_TRAINING_FROM,
    ConfirmationDataError,
    confirmation_days,
    confirmation_prediction_days,
    first_measured_day,
    folder_sha256,
    measured_coverage,
    require_merged,
    require_not_confirmed,
    require_usable,
    save_returns,
)
from .counted_run import (
    LocalSession,
    ProcessSession,
    _exit_with_parent,
    prepare_folder,
    require_loader,
    returns_file,
    run_counted,
)
from .exploration import MAX_PORTFOLIOS
from .portfolio_choice import PortfolioChoice
from .runner import make_allocation_specs

# 관문 1을 지난 우연한 후보가 관문 5까지 지날 확률의 범위(Portfolio.md 12.5의 판 2 모의).
_CHANCE_PER_LOOK = (0.015, 0.041)


def portfolio_chance_of_luck(count: int, version: int = PORTFOLIO_CRITERIA.version) -> tuple[float, float]:
    """확인 count번이 모두 우연한 후보였을 때 하나라도 관문 5까지 지날 확률의 범위(Portfolio.md 12.5).

    1년 기준의 확률은 따로 모의하기 전까지 가능한 범위 0~1만 준다.

    @doc: knowledge/semantic/design/Experiments.md#917-2층의-확인-명령
    """
    if version >= 3:
        return 0.0, 1.0 if count else 0.0
    low, high = _CHANCE_PER_LOOK
    return 1 - (1 - low) ** count, 1 - (1 - high) ** count


_FORMAT = "roboframework.portfolio-confirmation-gates"
_ID_FORMAT = "roboframework.portfolio-candidate"


@dataclass(frozen=True, slots=True, kw_only=True)
class PortfolioRequest:
    """2층 확인의 신청: 후보와, 신청하는 날의 운용 설정에서 정한 이미 쓰는 묶음 E.

    is_running은 다시 보기의 전략이 이미 운용 설정에 있어 관문 5도 보는지다.

    @doc: knowledge/semantic/design/Experiments.md#917-2층의-확인-명령
    """

    kind: str
    name: str
    choice: PortfolioChoice
    existing: Mapping[str, PortfolioChoice]
    left: str | None
    allocation_trial: int
    rebalance_days: int
    chosen_on: date
    trial_count: int
    is_running: bool = False

    def __post_init__(self) -> None:
        if self.kind not in PORTFOLIO_KINDS:
            raise ValueError(f"kind must be one of {PORTFOLIO_KINDS}, got {self.kind!r}")
        if not isinstance(self.name, str) or not self.name.strip():
            raise ValueError(f"name must be a non-empty str, got {self.name!r}")
        if not self.existing:
            raise ValueError("no other portfolio is running to compare with")
        if self.name in self.existing:
            raise ValueError(f"{self.name} is already the name of a running portfolio")
        object.__setattr__(self, "existing", MappingProxyType(dict(sorted(self.existing.items()))))

    @property
    def is_review(self) -> bool:
        """한도에 세지 않는 다시 보기면 참."""
        return self.kind == "review"


def make_request(
    setting: AllocationSetting,
    choice: PortfolioChoice,
    *,
    name: str,
    chosen_on: date,
    allocation_trial: int,
    trial_count: int,
    left: str | None = None,
    taken: Sequence[str] = (),
    review: bool = False,
) -> PortfolioRequest:
    """지금 쓰는 운용 설정으로 신청을 만든다. 이미 쓰는 전략이나 이름이면 ValueError.

    포트폴리오가 넷이면 left(나갈 것)를 뺀 셋이 E다. taken은 이미 쓴 다른 이름(기다리는 줄 등)이다. 다시 보기의
    전략이 운용 설정에 있으면 그것을 뺀 나머지가 E다.

    @doc: knowledge/semantic/design/Experiments.md#917-2층의-확인-명령
    """
    wanted = choice.resolved()
    same = [key for key, item in setting.portfolios.items() if item.resolved() == wanted]
    existing = dict(setting.portfolios)
    if review:
        for key in same:
            del existing[key]
    else:
        if same:
            raise ValueError(f"the strategy is already running as {same[0]}")
        if name in setting.run_portfolios or name in taken:
            raise ValueError(f"the name {name} is already used")
    if len(existing) >= MAX_PORTFOLIOS:
        if left not in existing:
            raise ValueError(f"with {len(existing)} portfolios the one that leaves must be given, got {left!r}")
        del existing[left]
    else:
        left = None
    return PortfolioRequest(
        kind="review" if review else "confirmation",
        name=name,
        choice=choice,
        existing=existing,
        left=left,
        allocation_trial=allocation_trial,
        rebalance_days=setting.rebalance_days,
        chosen_on=chosen_on,
        trial_count=trial_count,
        is_running=bool(same) and review,
    )


def portfolio_candidate(
    choice: PortfolioChoice, *, horizon_days: int, experiment_id: str, review: bool = False
) -> str:
    """2층 확인 장부의 후보 ID. 이름과 적는 법은 보지 않고, 예측의 실험은 예측을 쓰는 전략일 때만 본다.

    @doc: knowledge/semantic/design/Experiments.md#917-2층의-확인-명령
    """
    content = {
        "format": _ID_FORMAT,
        "kind": "review" if review else "confirmation",
        "choice": choice.resolved(),
        "horizon_days": horizon_days,
        "rules_version": PORTFOLIO_RULES_VERSION,
        "predictions": experiment_id if choice.build(horizon_days).uses_forecast else None,
    }
    text = json.dumps(content, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


@dataclass(frozen=True, slots=True, kw_only=True)
class PortfolioVerdict:
    """2층 확인이 보이는 것. 성적의 크기는 넣지 않는다.

    @doc: knowledge/semantic/design/Experiments.md#917-2층의-확인-명령
    """

    candidate_id: str
    name: str
    kind: str
    outcome: str
    confirmation_passed: bool
    stress_passed: bool
    failed_conditions: tuple[str, ...]
    attempt_count: int
    start: date
    day_count: int
    returns_saved: bool

    criteria_version: int = PORTFOLIO_CRITERIA.version

    @property
    def chance_range(self) -> tuple[float, float]:
        """지금까지의 확인이 모두 우연한 후보였을 때 하나라도 관문 5까지 지날 확률의 범위(Portfolio.md 12.5)."""
        return portfolio_chance_of_luck(self.attempt_count, self.criteria_version)

    def to_document(self) -> dict[str, object]:
        """명령이 출력하는 JSON 값."""
        low, high = self.chance_range
        return {
            "candidate_id": self.candidate_id,
            "name": self.name,
            "kind": self.kind,
            "outcome": self.outcome,
            "measured": {"start": self.start.isoformat(), "day_count": self.day_count},
            "returns_saved": self.returns_saved,
            "gates": {"confirmation": self.confirmation_passed, "stress": self.stress_passed},
            "failed_conditions": list(self.failed_conditions),
            "confirmation_count": self.attempt_count,
            "chance_any_luck_passed": [round(low, 4), round(high, 4)],
        }


class PortfolioConfirmationRunner:
    """포트폴리오 전략 하나를 2019년과 2020년에서 재 관문 2와 3을 판정하고 2층 확인 장부에 적는다.

    reference는 시도 33의 (실험 ID, 연구 설정 ID)다.

    @doc: knowledge/semantic/design/Experiments.md#917-2층의-확인-명령
    """

    def __init__(
        self,
        *,
        data: DailyMarketData,
        settings: ResearchSettings,
        directory: str | os.PathLike[str],
        layer1_directory: str | os.PathLike[str],
        backfill_status: BackfillStatus | None,
        reference: tuple[str, str],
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
        if Path(directory).resolve() == Path(layer1_directory).resolve():
            raise ValueError("the two layers must have different confirmation folders")
        self._data = data
        self._settings = settings
        self._ledger = ConfirmationLedger(directory, criteria=criteria, record=PortfolioConfirmationAttempt)
        self._layer1 = ConfirmationLedger(layer1_directory)
        self._status = backfill_status
        self._reference_id, self._reference_settings = reference
        self._load_data = load_data
        self._clock = clock or (lambda: datetime.now(UTC))
        self._create_ledger = create_ledger
        self._criteria = criteria
        self._layer1_version = layer1_criteria.version
        self._today = require_aware(self._clock(), "clock").astimezone(Market.KR.timezone).date()
        self._open_end = split_holdout(
            data.trading_days(), as_of=self._today, gap_days=settings.gap_days
        ).open_end

    def confirm(self, folder: str | os.PathLike[str], request: PortfolioRequest) -> PortfolioVerdict:
        """확인이나 다시 보기를 한 번 한다. 미리 알 수 있는 실패는 적기 전에 거절하고, 준비를 마치면 적은 뒤 잰다."""
        model = load_experiment_model(folder)
        experiment = model.experiment
        horizon = experiment.horizon_days
        candidate = portfolio_candidate(
            request.choice, horizon_days=horizon, experiment_id=experiment.id, review=request.is_review
        )
        # 이미 확인한 후보면 다른 검사보다 먼저 그렇다고 답한다.
        require_not_confirmed(self._ledger.directory, candidate, record=PortfolioConfirmationAttempt)
        status = require_merged(self._status, CONFIRMATION_FIRST_DAY)
        require_usable(model, self._settings, self._open_end)
        if self._settings.id != self._reference_settings:
            raise ValueError("the research settings are not the ones of attempt 33")
        if request.chosen_on > self._today:
            raise ValueError(f"chosen_on {request.chosen_on} is after today {self._today}")
        uses_forecast = request.choice.build(horizon).uses_forecast
        layer1_passed = passed_layer1(self._layer1, self._layer1_version)
        if request.is_review:
            self._require_review(request, experiment.id, horizon, uses_forecast, layer1_passed)
        elif experiment.id != self._reference_id:
            raise ValueError(f"the model is experiment {experiment.id}, not attempt 33 ({self._reference_id})")
        provisional = "1층 미합격" if uses_forecast and experiment.id not in layer1_passed else None
        period = model.manifest.training_period
        assert period is not None
        training_start = period.start.astimezone(Market.KR.timezone).date()
        portfolio = _portfolio_document(request, experiment.id, provisional)
        model_sha256 = folder_sha256(folder)
        if self._load_data is not None:
            del model
        prepare_folder(self._ledger, candidate, create=self._create_ledger)
        self._ledger.require_open(self._attempt(candidate, model_sha256, status, portfolio))
        arguments = (
            self._settings.to_json(),
            os.fspath(folder),
            portfolio,
            self._open_end,
            training_start,
            self._criteria,
        )
        # 준비(시세, 예측, 첫날)는 수익을 보지 않는다. 여기서 실패하면 세지 않는다.
        session = (
            ProcessSession(
                self._load_data, prepare_portfolio,
                partial(measure_portfolio, load_data=self._load_data), arguments,
            )
            if self._load_data is not None
            else LocalSession(prepare_portfolio(self._data, *arguments), measure_portfolio)
        )
        started = self._attempt(candidate, model_sha256, status, portfolio)

        def judge(found: Mapping[str, object]) -> tuple[bool, dict[str, object], PortfolioVerdict]:
            outcome = judge_portfolio(found, request, self._criteria)
            outcome["returns_saved"] = save_returns(returns_file(self._ledger, candidate), found["candidate"])
            confirmation, stress = outcome["confirmation"], outcome["stress"]
            held = bool(outcome["held"])
            passed = bool(confirmation["passed"]) and bool(stress["passed"]) and not held
            return passed, outcome, PortfolioVerdict(
                criteria_version=self._criteria.version,
                candidate_id=candidate,
                name=request.name,
                kind=request.kind,
                outcome="held" if held else "passed" if passed else "failed",
                confirmation_passed=bool(confirmation["passed"]),
                stress_passed=bool(stress["passed"]),
                failed_conditions=tuple(outcome["failed_conditions"]),
                attempt_count=self._ledger.count(),
                start=date.fromisoformat(confirmation["start"]),
                day_count=int(confirmation["day_count"]),
                returns_saved=bool(outcome["returns_saved"]),
            )

        return run_counted(self._ledger, session, started, judge)

    def _require_review(
        self, request: PortfolioRequest, experiment_id: str, horizon: int, uses_forecast: bool, passed: set[str]
    ) -> None:
        if not uses_forecast:
            raise ValueError("a strategy without predictions is not reviewed when the predictions change")
        if experiment_id == self._reference_id or experiment_id not in passed:
            raise ValueError("a review needs the new predictions of an experiment that passed the layer 1 confirmation")
        wanted = request.choice.resolved()
        if not any(
            item.passed
            and item.is_counted
            and item.criteria_version == self._criteria.version
            and item.portfolio["predictions"] == self._reference_id
            and item.portfolio["resolved"] == wanted
            for item in self._ledger.attempts()
        ):
            raise ValueError("the strategy has not passed its confirmation with the predictions of attempt 33")

    def _attempt(
        self, candidate: str, model_sha256: str, status: BackfillStatus, portfolio: Mapping[str, object]
    ) -> PortfolioConfirmationAttempt:
        return PortfolioConfirmationAttempt(
            candidate_id=candidate,
            settings_id=self._settings.id,
            criteria_version=self._criteria.version,
            model_sha256=model_sha256,
            early_data={
                "backfill_first_day": status.first_day.isoformat(),
                "delisted_count": status.delisted_count,
            },
            delisted_sha256=status.delisted_sha256,
            started_at=self._clock(),
            portfolio=dict(portfolio),
        )


def passed_layer1(ledger: ConfirmationLedger, version: int) -> set[str]:
    """1층 확인을 기준 판 version으로 통과한 후보 ID들. 장부가 아직 없으면 비어 있다.

    @doc: knowledge/semantic/design/Experiments.md#917-2층의-확인-명령
    """
    if not ledger.directory.is_dir():
        return set()
    return {
        item.candidate_id for item in ledger.attempts() if item.passed and item.criteria_version == version
    }


@dataclass(slots=True, kw_only=True)
class PreparedPortfolio:
    """준비를 마친 2층 확인: 시세, 표, 정한 첫날과 끝날. 수익은 아직 보지 않았다.

    @doc: knowledge/semantic/design/Experiments.md#917-2층의-확인-명령
    """

    data: PastMarketData
    settings: ResearchSettings
    portfolio: Mapping[str, object]
    experiment_id: str
    horizon_days: int
    answer_days: int
    is_calibrated: bool
    start: date
    end: date
    table: PredictionTable
    stress_table: PredictionTable | None
    stress_start: date | None
    stress_end: date | None
    coverage: dict[str, object]


def prepare_portfolio(
    data: DailyMarketData,
    settings_json: str,
    folder: str,
    portfolio: Mapping[str, object],
    open_end: date,
    training_start: date,
    criteria: AcceptanceCriteria = PORTFOLIO_CRITERIA,
) -> PreparedPortfolio:
    """확인 구간을 예측하고, 후보와 E의 모든 전략이 고를 수 있는 첫날을 정한다. 수익은 보지 않는다.

    모자란 자료, 빠진 지수, 짧은 잰 구간은 여기서 실패하고, 부르는 쪽은 장부에 적지 않는다.

    @doc: knowledge/semantic/design/Experiments.md#917-2층의-확인-명령
    """
    settings = ResearchSettings.from_json(settings_json)
    model = load_experiment_model(folder)
    experiment = model.experiment
    horizon = experiment.horizon_days
    is_calibrated = experiment.calibration is not None
    visible = PastMarketData(data, open_end)
    days = list(visible.trading_days())
    inside = confirmation_days(days)
    end = inside[-1]
    needed = confirmation_prediction_days(visible, inside, horizon, settings)
    full = predict_table(model, visible, needed)
    choices = {**existing_choices(portfolio), str(portfolio["name"]): candidate_choice(portfolio)}
    strategies = {
        name: make_portfolio_strategies(
            full, horizon, settings, choice.build(horizon), is_calibrated=is_calibrated
        )[0]
        for name, choice in choices.items()
    }
    is_daily = any(isinstance(choice.build(horizon), DAILY_SINGLE_TRANCHE) for choice in choices.values())
    start, chosen = _first_day(visible, days, inside, full, strategies, horizon, settings, criteria, is_daily)
    stress_days = [day for day in days if STRESS_PERIOD[0] <= day <= STRESS_PERIOD[1]]
    has_stress = bool(stress_days) and training_start >= STRESS_TRAINING_FROM
    require_indexes(visible, days, strategies, chosen[0], stress_days[-1] if has_stress else end)
    table = _table(full, chosen)
    coverage = measured_coverage(inside, start, {"predictions": table}, criteria)
    stress_table = None
    if has_stress:
        wanted = set(period_days(visible, stress_days[0], stress_days[-1], horizon_days=horizon, settings=settings))
        if is_daily:
            wanted.add(days[days.index(stress_days[0]) - 1])
        stress_table = predict_table(model, visible, sorted(wanted))
    return PreparedPortfolio(
        data=visible,
        settings=settings,
        portfolio=portfolio,
        experiment_id=experiment.id,
        horizon_days=horizon,
        answer_days=experiment.answer_days,
        is_calibrated=is_calibrated,
        start=start,
        end=end,
        table=table,
        stress_table=stress_table,
        stress_start=stress_days[0] if has_stress else None,
        stress_end=stress_days[-1] if has_stress else None,
        coverage=coverage,
    )


@dataclass(frozen=True, slots=True, kw_only=True)
class PortfolioMeter:
    """전략 하나를 혼자, 또는 여러 포트폴리오를 우리 계좌로 합쳐 재는 법. 확인과 잠근 시험이 함께 쓴다.

    portfolio는 장부에 적는 신청이다.

    @doc: knowledge/semantic/design/Experiments.md#917-2층의-확인-명령
    @doc: knowledge/semantic/design/Experiments.md#918-2층의-잠근-시험과-비용-견딤
    """

    data: PastMarketData
    settings: ResearchSettings
    portfolio: Mapping[str, object]
    experiment_id: str
    horizon_days: int
    answer_days: int
    is_calibrated: bool
    fills: Sequence[FillModel] | None = None

    def strategies(self, choice: PortfolioChoice, used: PredictionTable) -> list[PortfolioModelStrategy]:
        """표 used로 고르는, 전략의 몫들."""
        return make_portfolio_strategies(
            used, self.horizon_days, self.settings, choice.build(self.horizon_days), is_calibrated=self.is_calibrated
        )

    def alone(
        self, choice: PortfolioChoice, used: PredictionTable, first: date, last: date, **changes: Decimal
    ) -> GateMeasure:
        """전략 하나를 연구 설정의 현금과 건너뛰기로 돌린다."""
        return measure_strategies(
            self.data, self.strategies(choice, used), settings=self.settings, start=first, end=last,
            fills=self.fills, **changes
        )

    def account(
        self,
        choices: Mapping[str, PortfolioChoice],
        rule: AllocationRule,
        used: PredictionTable,
        first: date,
        last: date,
        watch: str | None = None,
    ) -> AccountMeasure:
        """포트폴리오들을 rule로 나눈 우리 계좌를 돌린다."""
        specs = make_allocation_specs(
            AllocationSetting(rule="equal_weight", portfolios=choices),
            predictions=used,
            horizon_days=self.horizon_days,
            research=self.settings,
            is_calibrated=self.is_calibrated,
            experiment_id=self.experiment_id,
            trial_count=int(self.portfolio["trial_count"]),
            # 배운 구간을 넘기지 않아, 두 구간에서 같은 방법(앞의 줄)으로 변동성을 잰다.
            model_days=None,
            answer_days=self.answer_days,
        )
        return measure_account(
            self.data,
            specs,
            rule,
            settings=self.settings,
            start=first,
            end=last,
            rebalance_days=int(self.portfolio["rebalance_days"]),
            watch=watch,
            fills=self.fills,
        )


def measure_portfolio(
    prepared: PreparedPortfolio,
    load_data: Callable[[], DailyMarketData] | None = None,
    *,
    workers: int = 3,
) -> dict[str, object]:
    """같은 2층 확인을 씨앗마다 나눠 재고, 들어온 씨앗의 순서로 합친다.

    @doc: knowledge/semantic/design/Experiments.md#917-2층의-확인-명령
    """
    fills = prepared.settings.fills()
    count = min(workers, len(fills), os.cpu_count() or 1)
    if load_data is None or count < 2:
        with reuse_portfolio_inputs():
            return _measure_portfolio(prepared, fills, check_delisting=True)
    fields = {
        field.name: getattr(prepared, field.name)
        for field in dataclasses.fields(prepared)
        if field.name != "data"
    }
    with ProcessPoolExecutor(max_workers=count - 1, mp_context=multiprocessing.get_context("spawn")) as pool:
        futures = [
            pool.submit(_measure_loaded_fills, load_data, prepared.data.last_day, fields, fills[index::count])
            for index in range(1, count)
        ]
        parts = [_measure_fill_batch(prepared, fills[::count], primary=True)]
        parts.extend(future.result() for future in futures)
    results = [parts[index % count][index // count] for index in range(len(fills))]
    return _merge_fill_results(results)


def _measure_loaded_fills(
    load_data: Callable[[], DailyMarketData],
    as_of: date,
    fields: dict[str, Any],
    fills: Sequence[FillModel],
) -> list[dict[str, Any]]:
    threading.Thread(target=_exit_with_parent, daemon=True).start()
    data = PastMarketData(load_data(), as_of)
    return _measure_fill_batch(PreparedPortfolio(data=data, **fields), fills)


def _measure_fill_batch(
    prepared: PreparedPortfolio,
    fills: Sequence[FillModel],
    *,
    primary: bool = False,
) -> list[dict[str, Any]]:
    with reuse_portfolio_inputs():
        return [
            _measure_portfolio(prepared, (fill,), check_delisting=primary and index == 0)
            for index, fill in enumerate(fills)
        ]


def _merge_fill_results(results: Sequence[dict[str, Any]]) -> dict[str, object]:
    def gate(values: Sequence[GateMeasure]) -> GateMeasure:
        return dataclasses.replace(
            values[0],
            seed_returns=tuple(value.seed_returns[0] for value in values),
            annual_costs=tuple(value.annual_costs[0] for value in values),
        )

    def account(values: Sequence[AccountMeasure]) -> AccountMeasure:
        shares = [value.unbought_share for value in values if value.unbought_share is not None]
        return dataclasses.replace(
            values[0],
            seed_returns=tuple(value.seed_returns[0] for value in values),
            unbought_share=statistics.fmean(shares) if shares else None,
        )

    merged = dict(results[0])
    merged["candidate"] = gate([result["candidate"] for result in results])
    for name in ("existing", "existing_equal", "joined"):
        merged[name] = account([result[name] for result in results])
    merged["references"] = {
        name: statistics.fmean(result["references"][name] for result in results)
        for name in results[0]["references"]
    }
    if merged["stress"] is not None:
        merged["stress"] = {
            "candidate": gate([result["stress"]["candidate"] for result in results]),
            "existing": account([result["stress"]["existing"] for result in results]),
        }
    return merged


def _measure_portfolio(
    prepared: PreparedPortfolio,
    fills: Sequence[FillModel],
    *,
    check_delisting: bool,
) -> dict[str, Any]:
    data, settings, table = prepared.data, prepared.settings, prepared.table
    start, end = prepared.start, prepared.end
    name, candidate = str(prepared.portfolio["name"]), candidate_choice(prepared.portfolio)
    existing = existing_choices(prepared.portfolio)

    meter = PortfolioMeter(
        data=data,
        settings=settings,
        portfolio=prepared.portfolio,
        experiment_id=prepared.experiment_id,
        horizon_days=prepared.horizon_days,
        answer_days=prepared.answer_days,
        is_calibrated=prepared.is_calibrated,
        fills=fills,
    )
    alone, account = meter.alone, meter.account
    measured = alone(candidate, table, start, end)
    schedule = make_schedule(prepared.horizon_days, settings)
    large = {"initial_cash": BENCHMARK_CASH, "skip_threshold": Decimal(0)}
    references = {
        "equal_weight": measure_strategies(
            data,
            [
                EqualWeightStrategy(choose_largest, rebalance_days=schedule.horizon_days, offset=offset)
                for offset in schedule.offsets
            ],
            settings=settings,
            start=start,
            end=end,
            fills=fills,
            **large,
        ),
        "inverse_volatility": measure_strategies(
            data,
            [
                InverseVolatilityStrategy(rebalance_days=schedule.horizon_days, offset=offset)
                for offset in schedule.offsets
            ],
            settings=settings,
            start=start,
            end=end,
            fills=fills,
            **large,
        ),
        **{
            # 시장 전체는 종목마다의 목표가 작아 큰돈과 건너뛰기 0으로 돌린다(Portfolio.md 12.1).
            f"portfolio:{key}": alone(choice, table, start, end, **(large if choice.strategy == "market_wide" else {}))
            for key, choice in existing.items()
        },
    }
    joined = {**existing, name: candidate}
    stress = None
    if prepared.stress_table is not None and prepared.stress_start is not None and prepared.stress_end is not None:
        period = (prepared.stress_table, prepared.stress_start, prepared.stress_end)
        stress = {
            "candidate": alone(candidate, *period),
            "existing": account(existing, InverseVolatilityRule(), *period),
        }
    return {
        "candidate": measured,
        "existing": account(existing, InverseVolatilityRule(), table, start, end),
        "existing_equal": account(existing, EqualWeightRule(), table, start, end),
        "joined": account(joined, EqualWeightRule(), table, start, end, watch=name),
        "references": {
            key: seed_sharpes(item.seed_returns, item.benchmark).mean for key, item in references.items()
        },
        "delisting": check_delistings(
            data, measured.backtest, table=table, returns={}, answer_days=prepared.answer_days, start=start, end=end
        ) if check_delisting else None,
        "stress": stress,
        "coverage": prepared.coverage,
    }


def judge_portfolio(
    found: Mapping[str, object], request: PortfolioRequest, criteria: AcceptanceCriteria = PORTFOLIO_CRITERIA
) -> dict[str, object]:
    """잰 값으로 관문 2와 3(다시 보기면 그 조건만)을 판정하고 장부에 적을 값을 낸다.

    @doc: knowledge/semantic/design/Experiments.md#917-2층의-확인-명령
    """
    candidate: GateMeasure = found["candidate"]
    check: DelistingCheck = found["delisting"]
    sharpe = seed_sharpes(candidate.seed_returns, candidate.benchmark)
    adjusted = adjusted_returns(candidate)
    t_money = money_t(sharpe.mean, len(candidate.benchmark))
    t_added = added_t(adjusted, adjusted_returns(found["existing"]))
    m = combined_t(t_added, t_money)
    quarters = positive_quarter_share(adjusted, criteria=criteria)
    years = yearly_mean_t(adjusted)
    accounts = {
        key: seed_sharpes(found[key].seed_returns, found[key].benchmark).mean
        for key in ("existing", "existing_equal", "joined")
    }
    annual_cost = statistics.fmean(candidate.annual_costs)
    alpha = annual_alpha(_mean(candidate), candidate.benchmark)
    conditions = {
        "sharpe": sharpe.mean > 0,
        "account": accounts["joined"] > accounts["existing"],
    }
    if not request.is_review:
        conditions |= {
            "m": m >= criteria.confirmation_m,
            "quarters": quarters is not None and quarters >= criteria.quarter_share,
            "years": set(CONFIRMATION_REQUIRED_YEARS) <= set(years)
            and all(value > criteria.year_t_floor for value in years.values()),
            "delisting": check.liquidation_share <= LIQUIDATION_LIMIT,
        }
    elif request.is_running:
        conditions["cost"] = cost_gate(alpha=alpha, annual_cost=annual_cost, criteria=criteria).passed
    stress = found["stress"]
    stress_sharpe = stress_added = None
    if stress is not None:
        tested: GateMeasure = stress["candidate"]
        stress_sharpe = seed_sharpes(tested.seed_returns, tested.benchmark).mean
        stress_added = added_t(adjusted_returns(tested), adjusted_returns(stress["existing"]))
    stress_passed = (
        stress_sharpe is not None
        and stress_added is not None
        and stress_sharpe > criteria.stress_sharpe_floor
        and stress_added > criteria.stress_ic_t_floor
    )
    failed = [key for key, ok in conditions.items() if not ok]
    metrics = candidate.backtest.metrics
    return {
        "format": _FORMAT,
        "confirmation": {
            "passed": not failed,
            "sharpe": sharpe.mean,
            "seed_sharpes": list(sharpe.values),
            "money_t": t_money,
            "added_t": t_added,
            "m": m,
            "quarter_share": quarters,
            "yearly_t": {str(year): value for year, value in years.items()},
            "existing_sharpe": accounts["existing"],
            "existing_equal_sharpe": accounts["existing_equal"],
            "joined_sharpe": accounts["joined"],
            "unbought_share": found["joined"].unbought_share,
            "alpha": alpha,
            "annual_cost": annual_cost,
            "max_drawdown": metrics.max_drawdown,
            "average_cash_ratio": metrics.average_cash_ratio,
            "references": dict(found["references"]),
            "start": candidate.start.isoformat(),
            "end": candidate.end.isoformat(),
            "day_count": len(candidate.benchmark),
            "coverage": dict(found["coverage"]),
            "delisting": check.to_document(),
        },
        "stress": {
            "passed": stress_passed,
            "failures": [] if stress is not None else ["cannot be measured"],
            "sharpe": stress_sharpe,
            "added_t": stress_added,
        },
        "held": check.missing_adjusted_share > HOLD_LIMIT or check.unpriced_share > HOLD_LIMIT,
        "failed_conditions": [*failed, *([] if stress_passed else ["stress"])],
    }


def _portfolio_document(request: PortfolioRequest, experiment_id: str, provisional: str | None) -> dict[str, object]:
    return {
        "kind": request.kind,
        "name": request.name,
        "choice": request.choice.to_document(),
        "resolved": request.choice.resolved(),
        "existing": {name: choice.to_document() for name, choice in request.existing.items()},
        "left": request.left,
        "allocation_trial": request.allocation_trial,
        "rebalance_days": request.rebalance_days,
        "predictions": experiment_id,
        "rules_version": PORTFOLIO_RULES_VERSION,
        "chosen_on": request.chosen_on.isoformat(),
        "trial_count": request.trial_count,
        "provisional": provisional,
    }


def candidate_choice(portfolio: Mapping[str, object]) -> PortfolioChoice:
    """장부의 신청에 적힌 후보.

    @doc: knowledge/semantic/design/Experiments.md#917-2층의-확인-명령
    """
    return PortfolioChoice.from_document(portfolio["choice"])


def is_same_strategy(portfolio: Mapping[str, object], resolved: Mapping[str, object]) -> bool:
    """장부의 신청이 지금 규칙의 판으로 잰, 값이 resolved인 전략이면 참. 잰 뒤에 규칙이나 값이 바뀌었으면 거짓이다.

    @doc: knowledge/semantic/design/Experiments.md#918-2층의-잠근-시험과-비용-견딤
    """
    return portfolio.get("rules_version") == PORTFOLIO_RULES_VERSION and portfolio.get("resolved") == resolved


def existing_choices(portfolio: Mapping[str, object]) -> dict[str, PortfolioChoice]:
    """장부의 신청에 적힌 E의 포트폴리오들(이름 순).

    @doc: knowledge/semantic/design/Experiments.md#917-2층의-확인-명령
    """
    return {name: PortfolioChoice.from_document(item) for name, item in sorted(portfolio["existing"].items())}  # type: ignore[attr-defined]


def _table(full: PredictionTable, days: Sequence[date]) -> PredictionTable:
    return dataclasses.replace(full, days={day: full.days[day] for day in days})


def _first_day(
    data: PastMarketData,
    days: Sequence[date],
    inside: Sequence[date],
    full: PredictionTable,
    strategies: Mapping[str, PortfolioModelStrategy],
    horizon: int,
    settings: ResearchSettings,
    criteria: AcceptanceCriteria,
    is_daily: bool,
) -> tuple[date, list[date]]:
    """잴 첫날과 표에 둘 날. 첫날에 쓰는 고르는 날마다 모든 전략이 min_value_stocks종목 이상을 셀 수 있어야 한다."""
    minimum = criteria.min_value_stocks
    longest = max(item.history_days for item in strategies.values())
    usable = [day for day in inside if days.index(day) + 1 >= longest]
    while usable:
        try:
            start, (found,) = first_measured_day(days, usable, [([full], horizon)], settings, minimum)
        except ConfirmationDataError:
            break
        chosen = set(found)
        if is_daily:
            # 몫 하나로 날마다 고르는 전략은 첫날에 바로 전 거래일의 고름을 쓴다.
            chosen.add(days[days.index(start) - 1])
        checked = sorted(day for day in chosen if day <= start)
        bad = [
            day
            for day in checked
            if any(item.countable(data, day) < minimum for item in strategies.values())
        ]
        if not bad:
            return start, sorted(chosen)
        later = max(max(bad), usable[0])
        usable = [day for day in usable if day > later]
    raise ConfirmationDataError(
        f"the strategies never all have {minimum} stocks with their statistics in the confirmation period"
    )


def require_indexes(
    data: PastMarketData,
    days: Sequence[date],
    strategies: Mapping[str, PortfolioModelStrategy],
    first: date,
    last: date,
) -> None:
    """전략이 쓰는 지수의 종가가 창의 첫날부터 끝까지 빠짐없이 있는지 본다.

    @doc: knowledge/semantic/design/Experiments.md#917-2층의-확인-명령
    """
    for name, strategy in strategies.items():
        for index in strategy.index_names:
            begin = max(0, days.index(first) + 1 - strategy.history_days)
            wanted = [day for day in days[begin:] if day <= last]
            closes = data.named_index_closes(index, wanted[0], last)
            missing = [day for day in wanted if day not in closes]
            if missing:
                raise ConfirmationDataError(
                    f"{name} needs the index {index}, which has no close on {len(missing)} days (first {missing[0]})"
                )


def _mean(measure: GateMeasure | AccountMeasure) -> dict[date, float]:
    return {day: statistics.fmean(seed[day] for seed in measure.seed_returns) for day in measure.benchmark}


def adjusted_returns(measure: GateMeasure | AccountMeasure) -> dict[date, float]:
    """씨앗 평균의 날마다 수익에서 시장 몫을 뺀 것.

    @doc: knowledge/semantic/design/Experiments.md#917-2층의-확인-명령
    """
    return market_adjusted(_mean(measure), measure.benchmark)
