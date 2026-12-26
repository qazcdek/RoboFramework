"""주문하는 모델과 다시 배운 후보, 이전 모델을 같은 날에 함께 굴려 목표와 비중만 날마다 한 번 적는다. 성과는 적지 않는다.

@doc: knowledge/semantic/design/Experiments.md#565-같은-날에-모델들을-함께-굴리기
"""

import json
import os
from collections.abc import Mapping, Sequence
from datetime import date
from decimal import Decimal
from functools import partial
from pathlib import Path
from typing import Any

from roboframework.backtest import PastMarketData, ResearchSettings, TrainingHistory
from roboframework.models import experiment_from_json, experiment_to_json
from roboframework.storage.files import write_atomically, write_lock

from . import targets
from .allocation import AllocationSetting
from .deploy_steps import StepFailed, run_in_processes
from .full_history import FullHistory, require_eligible
from .journal import ExperimentJournal
from .live_allocation import (
    DEFAULT_RETRAIN_DAYS,
    InputsUnavailable,
    PolicyUnusable,
    allocation_parts,
    broken_model,
    load_policy,
    policy_fingerprint,
)
from .policy_pointer import PointedPolicy, PointerUnusable, read_deployed_policy, read_policy_pointer
from .targets import LoadQuotes, ReadIndexDays, RefusalReason, TargetsRefused, choose_attempt
from .trading_days import TradingCalendar

_FORMAT = "roboframework.retrain-shadow"
_FORMAT_VERSION = 1
_MADE = ("decided", "last_rebalance_day", "weights", "cash", "difference", "target", "missing_inputs")


def make_shadow_targets(
    *,
    journal: ExperimentJournal,
    allocations: ExperimentJournal,
    settings: ResearchSettings,
    day: date,
    policy_pointer: str | os.PathLike[str],
    policies: Sequence[tuple[str | os.PathLike[str], str]],
    shadow_dir: str | os.PathLike[str],
    models_dir: str | os.PathLike[str],
    load_data: LoadQuotes,
    index_days: ReadIndexDays,
    calendar: TradingCalendar | None,
    apart: Sequence[str | os.PathLike[str]] = (),
    retrain_days: int = DEFAULT_RETRAIN_DAYS,
    trial_count: int | None = None,
    full_history: FullHistory | None = None,
) -> dict[str, Any]:
    """가리키는 파일의 모델과 policies(폴더, 지문)를 차례로 굴려 그날의 기록에 더하고 기록을 돌려준다.

    이미 적은 모델은 다시 굴리지 않는다. 어느 모델도 굴릴 수 없거나 자료가 아직 없으면 TargetsRefused, 다시 부르면 될
    수 있는 실패는 StepFailed이고, 그때 못 한 모델은 적지 않는다.

    @doc: knowledge/semantic/design/Experiments.md#565-같은-날에-모델들을-함께-굴리기
    """
    if retrain_days < 1 or (trial_count is not None and trial_count < 1):
        raise ValueError("the retrain days and the trial count must be positive integers")
    _require_apart((shadow_dir, models_dir), (journal.directory, allocations.directory, policy_pointer, *apart))
    try:
        pointed = read_policy_pointer(policy_pointer, allocations, day)
    except PointerUnusable as unusable:
        raise TargetsRefused(RefusalReason.NO_POLICY, str(unusable)) from None
    wanted = [pointed.fingerprint, *(fingerprint for _, fingerprint in policies)]
    if len(set(wanted)) != len(wanted):
        raise ValueError("a model is given twice; the model of the policy pointer is always rolled")
    fixed = {
        "day": day.isoformat(),
        "prediction": {
            "attempt": pointed.attempt, "experiment_id": pointed.experiment_id, "settings_id": pointed.settings_id,
            "roll_start": pointed.roll_start.isoformat(),
        },
        "retrain_days": retrain_days, "full_history": full_history is not None, "used": pointed.fingerprint,
        **({} if trial_count is None else {"trial_count": trial_count}),
    }  # fmt: skip
    path = Path(shadow_dir) / f"{day:%Y-%m}" / f"{day.isoformat()}.json"
    with write_lock(path.parent, 0):
        record = _read(path, fixed)
        done = set() if record is None else {item["fingerprint"] for item in record["models"]}
        if done.issuperset(wanted):
            assert record is not None
            return record
        chosen = targets._pointed_attempt(
            choose_attempt(journal, settings, day, pointed.attempt, allows_early_data=full_history is not None), pointed
        )
        targets._require_after_holdout(chosen.attempt, pointed.roll_start)
        if full_history is not None:
            try:
                require_eligible(full_history, chosen.experiment, settings)
            except ValueError as error:
                raise TargetsRefused(RefusalReason.NO_ATTEMPT, str(error)) from None
        policy = targets._explored(targets._pointed_policy(pointed), allocations)
        if record is None:
            close_day = targets._calendar_close(day, list(index_days(day)), None, calendar)
            record = {
                "format": _FORMAT, "format_version": _FORMAT_VERSION, **fixed, "close_day": close_day.isoformat(),
                "trial_count": journal.count() if trial_count is None else trial_count, "models": [],
            }  # fmt: skip
        if broken := broken_model(Path(models_dir)):
            raise ValueError(f"the saved first layer model {broken} cannot be read; remove it to train it again")
        work = partial(
            _roll, load_data, None if full_history is None else (full_history.load_data, full_history.first_day), day,
            date.fromisoformat(record["close_day"]), experiment_to_json(chosen.experiment), settings.to_json(),
            json.dumps(policy.setting.to_document()), experiment_id=pointed.experiment_id, roll_start=pointed.roll_start,
            retrain_days=retrain_days, trial_count=record["trial_count"], models_dir=str(models_dir),
        )  # fmt: skip
        for folder, fingerprint in ((None, pointed.fingerprint), *policies):
            if fingerprint in done:
                continue
            files = pointed.files if folder is None else _policy_files(folder, fingerprint, pointed, day)
            outcome = files
            if not isinstance(files, TargetsRefused):
                outcome = run_in_processes([partial(work, dict(files))], 1, name="shadow")[0]
            if isinstance(outcome, TargetsRefused) and outcome.reason.is_stale:
                raise outcome
            record = {**record, "models": [*record["models"], _entry(fingerprint, outcome, record)]}
            _write(path, record)
        return record


def _require_apart(written: Sequence[str | os.PathLike[str]], others: Sequence[str | os.PathLike[str]]) -> None:
    for folder in written:
        place = Path(folder).resolve()
        for other in others:
            kept = Path(other).resolve()
            if place.is_relative_to(kept) or kept.is_relative_to(place):
                raise ValueError(f"the folder {place} must be apart from {kept}")


def _policy_files(
    folder: str | os.PathLike[str], fingerprint: str, pointed: PointedPolicy, day: date
) -> Mapping[str, bytes] | TargetsRefused:
    """가리키는 정책과 같은 설정과 1층으로 배운, 지문이 맞는 정책의 파일. 쓸 수 없으면 적을 거부다."""
    try:
        found = read_deployed_policy(folder)
        source = found.document["source"]
        learned = {**source["prediction"], "settings_id": source["settings_id"]}
        first = {name: getattr(pointed, name) for name in ("attempt", "experiment_id", "settings_id")}
        differing = [name for name, value in first.items() if learned.get(name) != value]
        if policy_fingerprint(found.files) != fingerprint:
            differing.append("fingerprint")
        if found.setting.id != pointed.setting.id:
            differing.append("setting")
        if found.test_id != found.request.id(pointed.experiment_id, pointed.settings_id):
            differing.append("test")
        if differing:
            raise PointerUnusable(f"the policy in {folder} has another {', '.join(differing)}")
        if found.learned_to >= day:
            raise PointerUnusable(f"the policy learned up to {found.learned_to}, so it cannot decide for {day}")
        return found.files
    except (AttributeError, KeyError, TypeError, ValueError) as error:
        cause = error.__cause__
        if isinstance(cause, OSError) and not isinstance(cause, FileNotFoundError | NotADirectoryError | IsADirectoryError):
            # 디스크나 권한의 탈이지 정책의 탈이 아니다.
            raise StepFailed(str(error)) from error
        return TargetsRefused(RefusalReason.NO_POLICY, str(error))


def _roll(
    load_data: LoadQuotes,
    history: tuple[LoadQuotes, date] | None,
    day: date,
    close_day: date,
    experiment: str,
    settings: str,
    setting: str,
    files: dict[str, bytes],
    *,
    experiment_id: str,
    roll_start: date,
    retrain_days: int,
    trial_count: int,
    models_dir: str,
) -> dict[str, Any] | TargetsRefused:
    """새 프로세스에서 아침의 목표와 같은 셈으로 굴려 비중만 낸다. 다시 해도 같은 거부는 값으로 돌려준다."""
    chosen = AllocationSetting.from_document(json.loads(setting))
    try:
        # 정책은 예측 앞에 읽는다. XGBoost가 계산한 프로세스에 PyTorch를 가져오면 죽는다.
        rule = load_policy(files, chosen)
    except PolicyUnusable as unusable:
        if isinstance(unusable.__cause__, ImportError):
            raise unusable.__cause__ from None
        return TargetsRefused(RefusalReason.NO_POLICY, str(unusable))
    try:
        data = targets._open_quotes(load_data, close_day)
        targets.find_close_day(day, [close_day], data.trading_days(), close_day)
        targets.check_adjusted_coverage(data, close_day)
        full = None
        if history is not None:
            load_history, first_day = history
            longer = PastMarketData(targets._open_quotes(load_history, close_day), close_day)
            full = TrainingHistory(data=longer, first_day=first_day)
    except TargetsRefused as refused:
        return refused
    try:
        found = allocation_parts(
            data=data, close_day=close_day, experiment=experiment_from_json(experiment), experiment_id=experiment_id,
            settings=ResearchSettings.from_json(settings), setting=chosen, rule=rule, roll_start=roll_start,
            retrain_days=retrain_days, trial_count=trial_count, models_dir=models_dir, history=full,
        )  # fmt: skip
    except InputsUnavailable as missing:
        return TargetsRefused(RefusalReason.NO_INPUTS, str(missing))
    except (ArithmeticError, ValueError) as error:
        return TargetsRefused(RefusalReason.FAILED, targets._describe(error))
    parts = targets._allocation_parts(found, chosen)
    decided: dict[str, Any] = parts["allocation"]  # type: ignore[assignment]
    return {
        "decided": decided["rebalances_today"],
        "last_rebalance_day": decided["last_rebalance_day"],
        "weights": {name: float(value) for name, value in decided["policy_weights"].items()},
        "cash": float(decided["policy_cash"]),
        "target": parts["target"],
        "missing_inputs": decided["missing_inputs"],
    }


def _entry(fingerprint: str, outcome: Any, record: Mapping[str, Any]) -> dict[str, Any]:
    """기록의 models에 넣을 모델 하나."""
    if isinstance(outcome, TargetsRefused):
        refused = {"refused": outcome.reason.value, "message": str(outcome)}
        return {"fingerprint": fingerprint, **refused, **dict.fromkeys(_MADE)}
    used = record["models"][0] if record["models"] else None
    difference = None
    if used is not None and used["refused"] is None:
        one_side, other_side = ({**item["weights"], "": item["cash"]} for item in (used, outcome))
        pairs = [(one_side.get(name, 0), other_side.get(name, 0)) for name in {**one_side, **other_side}]
        difference = float(sum(abs(Decimal(str(one)) - Decimal(str(two))) for one, two in pairs) / 2)
    return {"fingerprint": fingerprint, "refused": None, "message": None, **outcome, "difference": difference}


def _read(path: Path, fixed: Mapping[str, Any]) -> dict[str, Any] | None:
    """그날의 기록. 없으면 None. 깨졌거나 다른 모델과 값으로 굴린 것이면 ValueError."""
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    try:
        record = json.loads(text)
        if (record["format"], record["format_version"]) != (_FORMAT, _FORMAT_VERSION):
            raise ValueError("unknown format")
        date.fromisoformat(record["close_day"])
        if type(record["trial_count"]) is not int or not isinstance(record["models"], list):
            raise ValueError("a value is broken")
        for item in record["models"]:
            if not {"fingerprint", "refused", *_MADE} <= item.keys():
                raise ValueError("a model is broken")
        if record["models"] and record["models"][0]["fingerprint"] != record["used"]:
            raise ValueError("the first model is not the used one")
    except (AttributeError, KeyError, RecursionError, TypeError, ValueError) as error:
        raise ValueError(f"the shadow record {path} cannot be read: {error!r}") from error
    differing = [name for name, value in fixed.items() if record.get(name) != value]
    if differing:
        raise ValueError(f"the shadow record {path} was made with another {', '.join(differing)}")
    return record


def _write(path: Path, record: Mapping[str, Any]) -> None:
    text = json.dumps(record, ensure_ascii=False, indent=2, sort_keys=True, allow_nan=False) + "\n"
    write_atomically(path, lambda temporary: temporary.write_text(text, encoding="utf-8"))
