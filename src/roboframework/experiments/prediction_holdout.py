"""1층의 잠근 시험(관문 4)과 비용 견딤(관문 5), 시도 33을 바꾸는 조건: 확인을 지난 모델 하나를 홀드아웃에서 한 번 잰다.

@doc: knowledge/semantic/design/Experiments.md#920-1층의-잠근-시험과-비용-견딤
"""

import dataclasses
import os
import statistics
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import date, datetime

from roboframework.backtest import DailyMarketData, HoldoutSplit, PastMarketData, ResearchSettings
from roboframework.backtest.gate_measure import (
    GateMeasure,
    estimate_null_scale,
    future_returns,
    measure_table,
    period_days,
    predict_table,
)
from roboframework.models import ExperimentModel, load_experiment_model

from .acceptance import CRITERIA, AcceptanceCriteria, difference_t, may_enter, replacement_failures, seed_sharpes
from .confirmation import ConfirmationAttempt, ConfirmationLedger, read_passed_prediction
from .confirmation_run import confirmation_candidate, folder_sha256, holdout_gate_judge, require_open_model
from .counted_run import describe_error, returns_file
from .locked_run import LockedCandidate, LockedRun, LockedVerdict, holdout_data, require_not_tested
from .portfolio_confirmation import adjusted_returns


@dataclass(frozen=True, slots=True, kw_only=True)
class PredictionHoldoutVerdict(LockedVerdict):
    """1층의 잠근 시험이 보이는 것. failed_replacement는 시도 33을 바꾸는 조건 가운데 지키지 못한 것의 이름이다.

    @doc: knowledge/semantic/design/Experiments.md#920-1층의-잠근-시험과-비용-견딤
    """

    failed_replacement: tuple[str, ...]

    @property
    def is_eligible(self) -> bool:
        """모의 계좌에 들어갈 자격이 있으면 참."""
        return may_enter(is_accepted=self.is_accepted, failed_replacement=self.failed_replacement)

    def to_document(self) -> dict[str, object]:
        """명령이 출력하는 JSON 값. 합격하지 못했으면 바꾸는 조건은 보이지 않는다."""
        replacement = {"passed": not self.failed_replacement, "failed_conditions": list(self.failed_replacement)}
        return LockedVerdict.to_document(self) | {
            "replacement": replacement if self.is_accepted else None,
            "eligible": self.is_eligible,
        }


class PredictionHoldoutRunner:
    """1층 확인을 통과한 저장 모델 하나를 홀드아웃에서 재 관문 4와 5를 판정하고, 시도 33과의 차이를 함께 적는다.

    incumbent_id는 시도 기록에 있는 시도 33의 실험 ID다.

    @doc: knowledge/semantic/design/Experiments.md#920-1층의-잠근-시험과-비용-견딤
    """

    def __init__(
        self,
        *,
        data: DailyMarketData,
        settings: ResearchSettings,
        directory: str | os.PathLike[str],
        confirmation_directory: str | os.PathLike[str],
        incumbent_id: str,
        load_data: Callable[[], DailyMarketData] | None = None,
        clock: Callable[[], datetime] | None = None,
        create_ledger: bool = False,
        criteria: AcceptanceCriteria = CRITERIA,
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
        self._confirmations = ConfirmationLedger(confirmation_directory)
        self._incumbent_id = incumbent_id
        self._criteria = criteria

    def test(
        self, folder: str | os.PathLike[str], *, incumbent: str | os.PathLike[str]
    ) -> PredictionHoldoutVerdict:
        """잠근 시험을 한 번 한다. 미리 알 수 있는 실패는 적기 전에 거절하고, 준비를 마치면 적은 뒤에만 홀드아웃을 잰다."""
        settings = self._run.settings
        model = load_experiment_model(folder)
        experiment = model.experiment
        candidate = confirmation_candidate([experiment.id])
        require_not_tested(self._run.ledger, candidate)
        record = read_passed_prediction(self._confirmations.directory, candidate, criteria=self._criteria)
        if record.settings_id != settings.id:
            raise ValueError("the research settings are not the ones of the confirmation")
        model_sha256 = folder_sha256(folder)
        if record.model_sha256 != model_sha256:
            raise ValueError("the model folder is not the one that was confirmed")
        require_open_model(model, settings, self._run.split.open_end)
        title, version = model.manifest.name, model.manifest.version
        del model
        other_sha256 = self._require_incumbent(incumbent, experiment.id, record)
        confirmation_t = _confirmed_difference(record)
        judge = holdout_gate_judge(experiment.answer_days, self._criteria)

        def judge_candidate(found: Mapping[str, object]) -> tuple[dict[str, object], tuple[str, ...]]:
            passed, values = judge(found["candidate"])  # type: ignore[arg-type]
            m = values["m"]
            checks = (("sharpe", values["sharpe"] > 0), ("m", m is not None and m > self._criteria.holdout_m))
            failed = tuple(name for name, ok in checks if not ok)
            assert passed is not bool(failed)
            measured: GateMeasure = found["candidate"]  # type: ignore[assignment]
            days = {
                "start": measured.start.isoformat(), "end": measured.end.isoformat(),
                "day_count": len(measured.benchmark),
            }  # fmt: skip
            return values | days, failed

        def compare(found: Mapping[str, object], other: object, problem: str | None) -> dict[str, object]:
            values = _difference(found["candidate"], other, problem, experiment.answer_days)  # type: ignore[arg-type]
            failed = replacement_failures(
                confirmation_t=confirmation_t,
                holdout_mean=values["difference_mean"],  # type: ignore[arg-type]
                criteria=self._criteria,
            )
            return {
                "incumbent": {
                    "experiment_id": self._incumbent_id,
                    "model_sha256": other_sha256,
                    "confirmation_t": confirmation_t,
                    **values,
                },
                "replacement": {"passed": not failed, "failed_conditions": list(failed)},
            }

        verdict, measures = self._run.run(
            LockedCandidate(
                candidate_id=candidate,
                layer=1,
                title=title,
                version=version,
                confirmed_returns=returns_file(self._confirmations, candidate),
                model_sha256=model_sha256,
                facts={"predictions": experiment.id},
            ),
            prepare=prepare_prediction,
            measure=measure_prediction,
            follow=measure_incumbent,
            arguments=((os.fspath(folder), model_sha256), (os.fspath(incumbent), other_sha256)),
            judge=judge_candidate,
            more=compare,
        )
        return PredictionHoldoutVerdict(
            failed_replacement=tuple(measures["replacement"]["failed_conditions"]),  # type: ignore[index]
            **dataclasses.asdict(verdict),
        )

    def _require_incumbent(self, folder: str | os.PathLike[str], own: str, record: ConfirmationAttempt) -> str:
        """견줄 시도 33의 모델이 맞는지 보고 폴더의 해시를 준다."""
        if own == self._incumbent_id:
            raise ValueError("the candidate is attempt 33 itself")
        other = load_experiment_model(folder)
        if other.experiment.id != self._incumbent_id:
            raise ValueError(f"the incumbent is experiment {other.experiment.id}, not attempt 33 ({self._incumbent_id})")
        require_open_model(other, self._run.settings, self._run.split.open_end)
        found = folder_sha256(folder)
        confirmed = {"experiment_id": self._incumbent_id, "model_sha256": found}
        if record.incumbent is not None and dict(record.incumbent) != confirmed:
            raise ValueError("the incumbent is not the saved model that the confirmation compared with")
        return found


@dataclass(slots=True, kw_only=True)
class PreparedPrediction:
    """준비를 마친 1층의 잠근 시험. 홀드아웃의 날은 아직 예측하지도 돌리지도 않았다.

    @doc: knowledge/semantic/design/Experiments.md#920-1층의-잠근-시험과-비용-견딤
    """

    data: PastMarketData
    settings: ResearchSettings
    split: HoldoutSplit
    model: ExperimentModel
    incumbent: ExperimentModel
    # 읽는 사이에 바뀐 폴더. 장부에 적은 해시와 잴 모델이 다르다는 뜻이라 재지 않고 실패로 적는다.
    changed: tuple[str, ...] = ()


def prepare_prediction(
    data: DailyMarketData,
    settings_json: str,
    candidate: tuple[str, str],
    incumbent: tuple[str, str],
    split: HoldoutSplit,
) -> PreparedPrediction:
    """시세와 두 모델을 열고, 창과 지수가 다 있는지와 열린 구간의 마지막 날을 예측할 수 있는지만 본다.

    candidate와 incumbent는 모델의 폴더와, 부른 쪽이 검사한 그 폴더의 해시다. 정답이 나올 날도 하루는 있어야 한다.

    @doc: knowledge/semantic/design/Experiments.md#920-1층의-잠근-시험과-비용-견딤
    """
    settings = ResearchSettings.from_json(settings_json)
    visible = holdout_data(data, split)
    days = visible.trading_days()
    models = [load_experiment_model(folder) for folder, _ in (candidate, incumbent)]
    changed = tuple(folder for folder, sha256 in (candidate, incumbent) if folder_sha256(folder) != sha256)
    answer_days = max(model.experiment.answer_days for model in models)
    if days.index(split.holdout_start) + answer_days >= len(days):
        raise ValueError(f"no day of the holdout has its answer by {split.holdout_end}: it takes {answer_days} trading days")
    for name, model in zip(("the candidate", "the incumbent"), models, strict=True):
        experiment = model.experiment
        first = _days(visible, model, settings, split)[0]
        begin = days.index(first) + 1 - experiment.window
        if begin < 0:
            raise ValueError(f"{name} needs {experiment.window} trading days up to {first}")
        for index in experiment.indexes:
            closes = visible.named_index_closes(index, days[begin], split.holdout_end)
            missing = [day for day in days[begin:] if day not in closes]
            if missing:
                raise ValueError(
                    f"{name} needs the index {index}, which has no close on {len(missing)} days (first {missing[0]})"
                )
        # 적은 뒤에야 모델이 돌지 않는 것을 알면 한 번을 잃는다. 이미 본 열린 구간의 하루로 돌려 본다.
        opened = PastMarketData(visible, split.open_end)
        if not any(predict_table(model, opened, opened.trading_days()[-1:]).days.values()):
            raise ValueError(f"{name} predicts no stock on {split.open_end}")
    return PreparedPrediction(
        data=visible, settings=settings, split=split, model=models[0], incumbent=models[1], changed=changed
    )


def measure_prediction(prepared: PreparedPrediction) -> dict[str, object]:
    """홀드아웃을 예측하고 후보를 돌린다. 장부에 적은 뒤에만 부른다.

    두 모델 가운데 하나라도 읽는 사이에 폴더가 바뀌었으면 재지 않고 ValueError다.

    @doc: knowledge/semantic/design/Experiments.md#920-1층의-잠근-시험과-비용-견딤
    """
    if prepared.changed:
        raise ValueError(f"the model folder changed after it was checked: {', '.join(prepared.changed)}")
    return {"candidate": _measure(prepared, prepared.model)}


def measure_incumbent(prepared: PreparedPrediction) -> GateMeasure:
    """시도 33을 후보와 같은 날로 돌린다. 후보의 수익을 남기고 판정한 뒤에 부른다.

    @doc: knowledge/semantic/design/Experiments.md#920-1층의-잠근-시험과-비용-견딤
    """
    return _measure(prepared, prepared.incumbent)


def _measure(prepared: PreparedPrediction, model: ExperimentModel) -> GateMeasure:
    data, split, experiment = prepared.data, prepared.split, model.experiment
    start, end = split.holdout_start, split.holdout_end
    table = predict_table(model, data, _days(data, model, prepared.settings, split))
    # 정답도 홀드아웃의 마지막 날 안에서만 잰다. 그 뒤(이번 분기)는 아무도 보지 않은 날이다.
    returns = future_returns(data, experiment, table, start=start, end=end, answer_end=end)
    return measure_table(
        data, table, horizon_days=experiment.horizon_days, settings=prepared.settings, start=start, end=end,
        returns=returns, null_scale=estimate_null_scale(table, returns, lag=2 * experiment.answer_days),
    )  # fmt: skip


def _days(data: PastMarketData, model: ExperimentModel, settings: ResearchSettings, split: HoldoutSplit) -> list[date]:
    return period_days(
        data, split.holdout_start, split.holdout_end, horizon_days=model.experiment.horizon_days, settings=settings
    )


def _difference(
    candidate: GateMeasure, incumbent: GateMeasure | None, problem: str | None, answer_days: int
) -> dict[str, object]:
    """홀드아웃에서 후보와 시도 33의 날마다 시장 영향을 뺀 수익의 차이. 33을 재지 못했으면 값이 None이다."""
    values: dict[str, object] = {"sharpe": None, "difference_mean": None, "difference_t": None}
    if incumbent is None:
        return values | {"error": problem}
    try:
        one, other = adjusted_returns(candidate), adjusted_returns(incumbent)
        return {
            "sharpe": seed_sharpes(incumbent.seed_returns, incumbent.benchmark).mean,
            "difference_mean": statistics.fmean(one[day] - other[day] for day in one.keys() & other.keys()),
            "difference_t": difference_t(one, other, answer_days=answer_days),
            "error": None,
        }
    except Exception as error:  # noqa: BLE001 - 후보의 판정을 견줄 대상 때문에 잃지 않는다
        return values | {"error": describe_error(error)}


def _confirmed_difference(record: ConfirmationAttempt) -> float | None:
    """확인이 적은 시도 33과의 차이의 t값. 33 없이 확인했으면 None이다."""
    incumbent = (record.gates or {}).get("incumbent")
    return incumbent["difference_t"] if isinstance(incumbent, Mapping) else None  # type: ignore[return-value]
