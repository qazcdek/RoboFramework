"""시도 기록: 다시 열어도 남는 값, 멈춘 시도, 순위와 우연의 기준, 깨진 파일.

@doc: knowledge/semantic/design/Experiments.md#8-테스트
"""

from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from roboframework.backtest import ResearchSettings, chance_threshold
from roboframework.experiments import AttemptStatus, ExperimentJournal, Proposal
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


def _result(score: float | None) -> dict[str, object]:
    return {"comparison": None if score is None else {"adjusted_sharpe": score}}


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
    journal.finish(2, finished_at=NOW, seconds=1.0, result={"comparison": {}})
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
