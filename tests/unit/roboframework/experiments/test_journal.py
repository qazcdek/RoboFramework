"""시도 기록: 다시 열어도 남는 값, 멈춘 시도, 순위와 우연의 기준, 깨진 파일.

@doc: knowledge/semantic/design/Experiments.md#8-테스트
"""

from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest

from roboframework.backtest import (
    PredictionTable,
    ResearchSettings,
    chance_threshold,
    fingerprint_returns,
)
from roboframework.experiments import AttemptStatus, ExperimentJournal, Proposal
from roboframework.experiments.prediction_file import write_predictions
from roboframework.market import AssetClass, Instrument, Market
from roboframework.storage import StorageError

NOW = datetime(2026, 11, 2, 3, tzinfo=UTC)


@pytest.fixture
def propose(experiment: Callable) -> Callable[..., Proposal]:
    """학습 길이만 다른 제안을 만드는 함수.

    @doc: knowledge/semantic/design/Experiments.md#8-테스트
    """

    def make(training_days: int = 30, **changes: object) -> Proposal:
        arguments = {
            "experiment": experiment(training_days=training_days),
            "reason": "기준 실험",
            "proposed_by": "user",
        }
        return Proposal(**(arguments | changes))

    return make


def _result(score: float | None, *folds: dict[str, object]) -> dict[str, object]:
    return {
        "comparison": None if score is None else {"adjusted_sharpe": score},
        "folds": list(folds),
    }


def _fold(training: str, inference: str) -> dict[str, object]:
    return {
        name: {"device": device, "requested": "auto", "note": ""}
        for name, device in (("training_device", training), ("inference_device", inference))
    }


def test_attempts_survive_reopening(
    propose: Callable, settings: ResearchSettings, tmp_path: Path
) -> None:
    """성공, 실패, 멈춤이 번호 순서로 남고 다시 열어도 같다.

    @doc: knowledge/semantic/design/Experiments.md#3-시도-기록
    """
    journal = ExperimentJournal(tmp_path / "journal")
    assert (journal.count(), journal.attempts()) == (0, ())
    parent = propose().experiment.id
    numbers = [
        journal.begin(propose(31, parent=parent), settings, NOW),
        journal.begin(propose(32), settings, NOW),
        journal.begin(propose(33), settings, NOW),
    ]
    later = NOW + timedelta(minutes=5)
    journal.finish(1, finished_at=later, seconds=300.5, result=_result(0.5))
    journal.finish(2, finished_at=later, seconds=1.0, error="ValueError: 짧음")

    reopened = ExperimentJournal(tmp_path / "journal")
    first, second, third = reopened.attempts()
    assert numbers == [1, 2, 3]
    assert [item.status for item in (first, second, third)] == [
        AttemptStatus.SUCCEEDED,
        AttemptStatus.FAILED,
        AttemptStatus.UNFINISHED,
    ]
    assert (first.parent, first.reason, first.proposed_by) == (parent, "기준 실험", "user")
    assert first.experiment["periods"] == {"training_days": 31, "validation_days": 30}
    assert (first.started_at, first.finished_at, first.seconds) == (NOW, later, 300.5)
    assert (first.settings_id, first.quarter) == (settings.id, "2026Q4")
    assert first.adjusted_sharpe == 0.5
    assert (second.error, second.result, second.adjusted_sharpe) == ("ValueError: 짧음", None, None)


def test_finish_is_allowed_once(
    propose: Callable, settings: ResearchSettings, tmp_path: Path
) -> None:
    """시작하지 않은 시도와 끝난 시도에는 결과를 적지 못한다.

    @doc: knowledge/semantic/design/Experiments.md#3-시도-기록
    """
    journal = ExperimentJournal(tmp_path)
    with pytest.raises(ValueError, match="not started"):
        journal.finish(1, finished_at=NOW, seconds=0.0, error="x")
    journal.begin(propose(), settings, NOW)
    with pytest.raises(ValueError, match="either"):
        journal.finish(1, finished_at=NOW, seconds=0.0)
    journal.finish(1, finished_at=NOW, seconds=0.0, error="x")
    with pytest.raises(ValueError, match="already"):
        journal.finish(1, finished_at=NOW, seconds=0.0, result=_result(9))


def test_ranking_compares_only_the_same_conditions(
    propose: Callable, settings: ResearchSettings, tmp_path: Path
) -> None:
    """설정과 분기가 같은 것만 세우되, 우연의 기준은 모든 시도를 센다.

    @doc: knowledge/semantic/design/Experiments.md#3-시도-기록
    """
    journal = ExperimentJournal(tmp_path)
    assert journal.ranking(settings.id, "2026Q4").chance_threshold is None
    other = replace(settings, holding_count=4)
    next_quarter = NOW + timedelta(days=90)
    for days, score, used, moment in (
        (31, 0.5, settings, NOW),
        (32, 2.5, settings, NOW),
        (33, None, settings, NOW),
        (34, 9.0, other, NOW),
        (35, 9.0, settings, next_quarter),
    ):
        number = journal.begin(propose(days), used, moment)
        journal.finish(number, finished_at=moment, seconds=1.0, result=_result(score))
    journal.begin(propose(36), settings, NOW)
    # 제안을 적다가 멈춘 빈 폴더도 시도로 센다.
    (tmp_path / "000007").mkdir()

    ranking = journal.ranking(settings.id, "2026Q4")
    assert [item.number for item in ranking.attempts] == [2, 1]
    assert ranking.trial_count == 7
    assert ranking.chance_threshold == chance_threshold(7, [2.5, 0.5])
    found = journal.find_result(propose(34).experiment.id, settings.id, "2026Q4")
    assert found is None
    assert journal.find_result(propose(33).experiment.id, settings.id, "2026Q4").number == 3


def test_ranking_shows_mixed_devices(
    propose: Callable, settings: ResearchSettings, tmp_path: Path
) -> None:
    """장치가 없는 옛 결과는 CPU로 읽어 순위에 들고, 다른 장치가 섞이면 알 수 있다.

    @doc: knowledge/semantic/design/Experiments.md#3-시도-기록
    """
    journal = ExperimentJournal(tmp_path)

    def add(score: float | None, *folds: dict[str, object]) -> None:
        number = journal.begin(propose(31 + journal.count()), settings, NOW)
        journal.finish(number, finished_at=NOW, seconds=1.0, result=_result(score, *folds))

    add(0.5, {"training_day_count": 10}, {"training_day_count": 11})
    add(1.5, _fold("cpu", "cpu"), _fold("cpu", "cpu"))
    # 매매할 수 없어 순위에 들지 않는 시도의 장치는 보지 않는다.
    add(None, _fold("cuda", "cuda"))
    same = journal.ranking(settings.id, "2026Q4")
    assert [item.number for item in same.attempts] == [2, 1]
    assert [item.training_devices for item in same.attempts] == [("cpu",), ("cpu",)]
    assert same.devices_differ is False

    add(2.5, _fold("cpu", "cuda"), _fold("cpu", "cpu"))
    mixed = journal.ranking(settings.id, "2026Q4")
    assert mixed.attempts[0].training_devices == ("cpu",)
    assert mixed.attempts[0].inference_devices == ("cpu", "cuda")
    assert mixed.devices_differ is True

    add(0.1, {"training_device": {"device": "abacus"}})
    with pytest.raises(StorageError, match=r"000005/result\.json"):
        journal.ranking(settings.id, "2026Q4")


def test_broken_files_are_reported(
    propose: Callable, settings: ResearchSettings, tmp_path: Path
) -> None:
    """읽을 수 없는 기록을 조용히 빼지 않고, 횟수에는 넣는다.

    @doc: knowledge/semantic/design/Experiments.md#3-시도-기록
    """
    journal = ExperimentJournal(tmp_path)
    journal.begin(propose(), settings, NOW)
    for content in ("", "[]", '{"format_version": 1}', '{"format_version": 2}'):
        (tmp_path / "000001" / "proposal.json").write_text(content)
        with pytest.raises(StorageError, match=r"000001/proposal\.json"):
            journal.attempts()
    assert journal.count() == 1

    journal.begin(propose(), settings, NOW)
    (tmp_path / "000001").rename(tmp_path / "broken")
    journal.finish(2, finished_at=NOW, seconds=1.0, result={"comparison": {}, "folds": []})
    with pytest.raises(StorageError, match=r"000002/result\.json"):
        journal.ranking(settings.id, "2026Q4")


def test_proposal_needs_a_reason(propose: Callable) -> None:
    """이유와 제안한 쪽이 있어야 하고 바탕은 실험 ID여야 한다.

    @doc: knowledge/semantic/design/Experiments.md#3-시도-기록
    """
    for change, error in (
        ({"reason": " "}, ValueError),
        ({"proposed_by": ""}, ValueError),
        ({"reason": None}, TypeError),
        ({"parent": "abc"}, ValueError),
        ({"experiment": None}, TypeError),
    ):
        with pytest.raises(error):
            propose(**change)


def test_attempts_without_predictions_are_still_read(
    propose: Callable, settings: ResearchSettings, tmp_path: Path
) -> None:
    """예측을 남기기 전의 시도는 그대로 읽고 순위에 들며, 예측을 달라고 할 때만 거부한다.

    @doc: knowledge/semantic/design/Experiments.md#3-시도-기록
    """
    journal = ExperimentJournal(tmp_path)
    journal.begin(propose(), settings, NOW)
    table = PredictionTable(prediction_name="x", days={date(2026, 1, 5): {}})
    with pytest.raises(ValueError, match="no saved predictions"):
        journal.read_predictions(1)
    journal.finish(1, finished_at=NOW, seconds=1.0, result=_result(0.5))
    assert [item.number for item in journal.ranking(settings.id, "2026Q4").attempts] == [1]
    assert (journal.read(1).is_calibrated, journal.read(1).members) == (False, ())
    with pytest.raises(ValueError, match="no saved predictions"):
        journal.read_predictions(1)
    # 끝났거나 시작하지 않은 시도에는 예측을 더하지 못한다.
    for number in (1, 2):
        with pytest.raises(ValueError, match="attempt"):
            journal.save_predictions(number, table, {})


def test_changed_returns_are_found(
    propose: Callable, settings: ResearchSettings, tmp_path: Path
) -> None:
    """예측은 그대로여도 실제 수익률이 바뀌거나 하루가 통째로 빠지면 오류다.

    @doc: knowledge/semantic/design/Experiments.md#3-시도-기록
    """
    stock = Instrument(market=Market.KR, symbol="000010", asset_class=AssetClass.STOCK)
    days = [date(2026, 1, day) for day in (5, 6, 7)]
    table = PredictionTable(prediction_name="x", days={day: {stock: 1.0} for day in days})
    # 마지막 날은 정답이 아직 없다.
    returns = {days[0]: {stock: 0.1}, days[1]: {stock: 0.2}}
    journal = ExperimentJournal(tmp_path)
    for recorded in (True, False):
        number = journal.begin(propose(), settings, NOW)
        journal.save_predictions(number, table, returns)
        result = {**_result(0.5), "prediction_fingerprint": table.fingerprint}
        if recorded:
            result["return_fingerprint"] = fingerprint_returns({**returns, days[2]: {}})
        journal.finish(number, finished_at=NOW, seconds=1.0, result=result)
    assert journal.read_predictions(1).returns == returns

    for changed in (
        {**returns, days[1]: {stock: 0.2000001}},
        {days[0]: {stock: 0.1}},
        {**returns, days[2]: {stock: 0.0}},
    ):
        for number in (1, 2):
            write_predictions(tmp_path / f"{number:06d}" / "predictions.parquet", table, changed)
        with pytest.raises(StorageError, match=r"000001/predictions\.parquet.*returns"):
            journal.read_predictions(1)
        # 지문을 적기 전의 시도는 확인할 수 없어 그대로 읽는다.
        assert journal.read_predictions(2).returns == changed
