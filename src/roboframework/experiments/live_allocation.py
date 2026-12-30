"""그날의 목표 비중을 3층 운용 정책(GRPO)으로 정하는 계산. 새 프로세스에서 부른다.

@doc: knowledge/semantic/design/Experiments.md#561-3층-운용-정책으로-정하기
"""

import hashlib
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, fields, is_dataclass
from datetime import date
from os import PathLike
from pathlib import Path
from typing import Any

from roboframework.backtest import (
    AllocationDay,
    DailyMarketData,
    DecisionClock,
    PastMarketData,
    PredictionTable,
    ResearchSettings,
    TrainingHistory,
    decide_allocation_day,
    predict_forward,
    run_benchmark,
)
from roboframework.backtest.model_strategy import find_choice_day
from roboframework.backtest.predictions import PredictedDay
from roboframework.backtest.strategy_comparison import DAILY_SINGLE_TRANCHE
from roboframework.backtest.validation import make_schedule
from roboframework.market import Instrument
from roboframework.models import AllocationInputs, AllocationRule, Experiment, load_experiment_model
from roboframework.models.allocation_policy import AllocationPolicy, GrpoRule

from .allocation import AllocationSetting
from .counted_run import describe_error
from .deploy_steps import is_out_of_memory
from .exploration_slot import AccountDays, compare_accounts
from .runner import make_allocation_specs

# 굴리기의 첫날. 이번 분기 예측 시도의 홀드아웃(2026-09-30에 끝남) 다음 날이고, 분기가 바뀌어도 옮기지 않는다.
# @doc: knowledge/semantic/design/Experiments.md#561-3층-운용-정책으로-정하기
DEFAULT_ROLL_START = date(2026, 10, 1)
# 굴리기의 예측을 다시 학습하는 거래일 수.
# @doc: knowledge/semantic/design/Experiments.md#561-3층-운용-정책으로-정하기
DEFAULT_RETRAIN_DAYS = 20


class PolicyUnusable(ValueError):
    """저장된 정책을 읽을 수 없거나 운용 설정과 맞지 않는다.

    @doc: knowledge/semantic/design/Experiments.md#561-3층-운용-정책으로-정하기
    """


class InputsUnavailable(ValueError):
    """정책의 입력을 만들 시세나 날이 모자란다.

    @doc: knowledge/semantic/design/Experiments.md#561-3층-운용-정책으로-정하기
    """


@dataclass(frozen=True, slots=True, kw_only=True)
class LiveAllocation:
    """3층 운용 정책으로 낸 그날의 결과: 결정하는 날의 계좌 목표와 굴리기의 값.

    @doc: knowledge/semantic/design/Experiments.md#561-3층-운용-정책으로-정하기
    """

    close_day: date
    day: AllocationDay
    predictions: PredictionTable
    choice_days: Mapping[str, tuple[date, ...]]
    roll_start: date
    retrain_days: int
    trial_count: int
    missing_inputs: tuple[str, ...]
    # 시험 중인 후보가 있을 때 들어온 날부터의 두 계좌(5.8). 없으면 None이다.
    accounts: AccountDays | None = None
    # 후보가 있는데 두 계좌를 견주지 못한 까닭. 목표는 그대로 낸다.
    accounts_problem: str | None = None
    held_predictions: PredictedDay | None = None


def policy_fingerprint(files: Mapping[str, bytes]) -> str:
    """정책 파일들을 이름 순서로 `이름 0 길이 0 내용`으로 이어 붙인 SHA-256.

    @doc: knowledge/semantic/design/Experiments.md#561-3층-운용-정책으로-정하기
    """
    digest = hashlib.sha256()
    for name in sorted(files):
        content = files[name]
        digest.update(name.encode("utf-8") + b"\0" + str(len(content)).encode("ascii") + b"\0")
        digest.update(content)
    return digest.hexdigest()


def load_policy(files: Mapping[str, bytes], setting: AllocationSetting) -> GrpoRule:
    """저장된 정책을 CPU에 읽어 가장 그럴듯한 행동을 내는 규칙으로 만든다. 쓸 수 없으면 PolicyUnusable.

    @doc: knowledge/semantic/design/Experiments.md#561-3층-운용-정책으로-정하기
    """
    try:
        policy = AllocationPolicy.from_files(files, device="cpu")
    except (ValueError, ImportError, RuntimeError) as error:
        raise PolicyUnusable(f"the saved policy cannot be read: {error}") from error
    if policy.settings != setting.grpo_settings():
        raise PolicyUnusable("the saved policy has other settings than its allocation setting")
    return GrpoRule(policy)


def broken_model(folder: Path) -> Path | None:
    """폴더에 남은 1층 모델 가운데 읽을 수 없는 것. 없으면 None. 쓰는 중이거나 쓰다 끊긴 임시 폴더는 보지 않는다.

    @doc: knowledge/semantic/design/Experiments.md#565-같은-날에-모델들을-함께-굴리기
    """
    for place in sorted(folder.iterdir()) if folder.is_dir() else ():
        if place.name.startswith(".") and place.name.endswith(".tmp"):
            continue
        try:
            load_experiment_model(place)
        except Exception as error:  # noqa: BLE001 - 깨진 파일은 어떤 오류로도 드러난다
            if is_out_of_memory(error):
                raise MemoryError(f"no memory to read {place}: {error}") from error
            return place
    return None


def allocation_parts(
    *,
    data: DailyMarketData,
    close_day: date,
    experiment: Experiment,
    experiment_id: str,
    settings: ResearchSettings,
    setting: AllocationSetting,
    rule: AllocationRule,
    roll_start: date,
    retrain_days: int,
    trial_count: int,
    models_dir: str | PathLike[str] | None = None,
    history: TrainingHistory | None = None,
    held_stocks: Sequence[Instrument] = (),
    apply_held_stocks: bool = False,
) -> LiveAllocation:
    """roll_start부터 워크포워드로 예측해 포트폴리오들을 굴리고, close_day 장 마감에 정책이나 규칙으로 정한다.

    history를 주면 예측의 모델이 그 시세의 첫날부터 모두 배운다.
    apply_held_stocks를 주면 보유를 더한 예측을 오늘의 판단에도 쓴다.

    @doc: knowledge/semantic/design/Experiments.md#561-3층-운용-정책으로-정하기
    @doc: knowledge/semantic/design/Experiments.md#567-모의-보유-종목의-추가-예측
    """
    past = PastMarketData(data, close_day)
    trading_days = list(past.trading_days())
    if not trading_days or trading_days[-1] != close_day:
        raise InputsUnavailable(f"{close_day} is not a trading day of the market data")
    first = next((number for number, day in enumerate(trading_days) if day >= roll_start), None)
    horizon = experiment.horizon_days
    # 첫 결정의 날에 몫마다 쓰는 고르는 날이 모두 roll_start 뒤에 오게, H거래일 뒤부터 굴린다.
    if first is None or first + horizon >= len(trading_days):
        raise InputsUnavailable(
            f"the roll from {roll_start} needs {horizon} trading days before its first decision, "
            f"and {close_day} comes too early"
        )
    try:
        forward = predict_forward(
            data=past,
            experiment=experiment,
            first=roll_start,
            last=close_day,
            retrain_days=retrain_days,
            models_dir=models_dir,
            history=history,
            held_stocks=held_stocks,
            apply_held_stocks=apply_held_stocks,
        )
    except ValueError as error:
        raise InputsUnavailable(str(error)) from error
    expanded_close = forward.expanded_close
    if apply_held_stocks:
        close_scores = forward.predictions.on(close_day) if expanded_close is None else expanded_close.predictions
        if not close_scores:
            raise InputsUnavailable(f"the expanded paper forecast for {close_day} is empty")
    specs = make_allocation_specs(
        setting,
        predictions=forward.predictions,
        horizon_days=horizon,
        research=settings,
        is_calibrated=experiment.calibration is not None,
        experiment_id=experiment_id,
        trial_count=trial_count,
        model_days=dict(forward.model_days),
        answer_days=experiment.answer_days,
        expanded_close=None if expanded_close is None else (close_day, expanded_close.predictions),
    )
    if apply_held_stocks and not any(spec.predictions for spec in specs):
        raise InputsUnavailable("applying paper holdings requires a portfolio strategy that uses forecasts")
    start = trading_days[first + horizon]
    benchmark = run_benchmark(past, start, close_day)

    def decide(used: AllocationSetting) -> AllocationDay:
        clock = DecisionClock()
        return decide_allocation_day(
            data=past,
            portfolios=[spec for spec in specs if spec.name in used.run_portfolios],
            rule=used.wrap_rule(rule, trading_days, clock.today),
            start=start,
            end=close_day,
            initial_cash=settings.initial_cash,
            cost_model=settings.cost_model,
            costs=settings.trade_costs,
            skip_threshold=settings.skip_threshold,
            annualization=settings.annualization,
            rebalance_days=setting.rebalance_days,
            settings_days=setting.settings_days,
            risk_aversion=setting.risk_aversion,
            benchmark=benchmark,
            fill=settings.fills()[0],
            clock=clock,
            watch=used.trial,
        )

    day = decide(setting)
    accounts = accounts_problem = None
    if setting.trial is not None and setting.exploration is not None:
        try:
            accounts = compare_accounts(
                day.lines,
                decide(setting.without_trial()).lines,
                trial=setting.trial,
                entered_on=setting.exploration.entered_on,  # type: ignore[arg-type]
                trading_days=trading_days,
                left=setting.exploration.left,
            )
        except Exception as error:  # noqa: BLE001 - 견줌은 기록이라, 실패해도 그날의 목표는 낸다
            accounts_problem = describe_error(error)
    schedule = make_schedule(horizon, settings)
    # make_portfolio_strategies는 일정의 차례대로 몫마다 전략 하나를 만든다. 몫 하나로 날마다 고르는 전략은
    # 고르는 날이 결정하는 날 하나다.
    choices = tuple(find_choice_day(trading_days, horizon, offset) for offset in schedule.offsets)
    choice_days = {
        name: (close_day,) if isinstance(choice.build(horizon), DAILY_SINGLE_TRANCHE) else choices
        for name, choice in setting.run_portfolios.items()
    }
    return LiveAllocation(
        close_day=close_day,
        day=day,
        predictions=PredictionTable(
            prediction_name=forward.predictions.prediction_name,
            days={choice: forward.predictions.on(choice) for choice in sorted({item for days in choice_days.values() for item in days})},
        ),
        choice_days=choice_days,
        roll_start=roll_start,
        retrain_days=retrain_days,
        trial_count=trial_count,
        missing_inputs=missing_inputs(day.last_decision.inputs),
        accounts=accounts,
        accounts_problem=accounts_problem,
        held_predictions=forward.held_predictions,
    )


def missing_inputs(inputs: AllocationInputs) -> tuple[str, ...]:
    """결정의 입력에서 빈(None) 값의 이름: 포트폴리오의 명세와 그 안의 키, 놀람, 시장 상태의 값.

    @doc: knowledge/semantic/design/Experiments.md#561-3층-운용-정책으로-정하기
    """
    found: list[str] = []
    for name, item in sorted(inputs.portfolios.items()):
        if item.report is None:
            found.append(f"{name}.report")
        else:
            found.extend(_empty(item.report, f"{name}.report"))
        if item.surprise is None:
            found.append(f"{name}.surprise")
    market = inputs.market
    if market is None:
        found.append("market")
    elif is_dataclass(market):
        found.extend(
            f"market.{field.name}" for field in fields(market) if getattr(market, field.name) is None
        )
    return tuple(found)


def _empty(document: Mapping[str, Any], prefix: str) -> list[str]:
    found = []
    for key, value in sorted(document.items()):
        if value is None:
            found.append(f"{prefix}.{key}")
        elif isinstance(value, Mapping):
            found.extend(_empty(value, f"{prefix}.{key}"))
    return found
