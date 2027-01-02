"""전략 견주기: 같은 예측으로 지금 정책과 전략을 돌리기, 전략마다 세기, 다시 세지 않기, 명령.

@doc: knowledge/semantic/design/Experiments.md#8-테스트
"""

import functools
from dataclasses import replace
import json
from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest

from roboframework.backtest import (
    ResearchSettings,
    StoredDailyMarketData,
    compare_strategies,
    run_predictions,
)
from roboframework.experiments import (
    AttemptStatus,
    ExperimentJournal,
    ExperimentRunner,
    PortfolioChoice,
    PortfolioTrial,
    Proposal,
    load_members,
    read_choice,
)
from roboframework.experiments.cli import main
from roboframework.models import CostAwareTopEqualStrategy, write_experiment

NOW = datetime(2025, 1, 10, 3, tzinfo=UTC)
TOP = PortfolioChoice(strategy="cost_aware_top_equal", parameters={"slots": 3})


@pytest.fixture
def make(data_dir: Path, settings: ResearchSettings, tmp_path: Path, in_process: None) -> Callable:
    """임시 기록 폴더에 시도를 남기는 실행기를 만드는 함수.

    @doc: knowledge/semantic/design/Experiments.md#8-테스트
    """

    def build() -> ExperimentRunner:
        return ExperimentRunner(
            journal=ExperimentJournal(tmp_path / "journal"),
            settings=settings,
            load_data=functools.partial(StoredDailyMarketData, data_dir, end=date(2025, 1, 10)),
            clock=lambda: NOW,
        )

    return build


def _base(make: Callable, experiment: Callable) -> int:
    attempt = make().run(Proposal(experiment=experiment(), reason="기준", proposed_by="user"))
    assert attempt.status is AttemptStatus.SUCCEEDED, attempt.error
    return attempt.number


def test_each_strategy_is_one_attempt_beside_the_policy(
    make: Callable,
    experiment: Callable,
    settings: ResearchSettings,
    data_dir: Path,
    tmp_path: Path,
) -> None:
    """전략마다 시도 하나이고, 지금 정책의 결과는 예측만으로 실행한 것과 같으며, 줄과 명세가 남는다.

    @doc: knowledge/semantic/design/Experiments.md#53-전략-견주기
    """
    number = _base(make, experiment)
    banded = PortfolioChoice(
        strategy="cost_aware_top_equal", parameters={"slots": 3}, settings={"rebalance": "always"}
    )
    attempts = make().compare_strategies(number, [TOP, banded], reason="비용 기준", proposed_by="user")
    journal = ExperimentJournal(tmp_path / "journal")
    assert [attempt.number for attempt in attempts] == [2, 3]
    assert journal.count() == 3
    for attempt in attempts:
        assert attempt.status is AttemptStatus.SUCCEEDED, attempt.error
        assert attempt.is_portfolio_trial
        assert attempt.is_calibrated is None
        assert attempt.parent == journal.read(number).experiment_id
    first, second = attempts
    assert first.experiment["choice"] == TOP.to_document()
    assert first.experiment_id == PortfolioTrial(
        number=number, experiment_id=first.parent, choice=TOP
    ).id
    # 순위에는 서지 않지만 시도로는 센다.
    ranking = journal.ranking(settings.id, "2025Q1")
    assert [item.number for item in ranking.attempts] == [number]
    assert ranking.trial_count == 3

    saved = journal.read_predictions(number)
    data = StoredDailyMarketData(data_dir, end=date(2025, 1, 10))
    start = date.fromisoformat(journal.read(number).result["whole"]["start"])
    expected = run_predictions(
        data=data,
        as_of=date(2025, 1, 10),
        predictions=saved.table,
        horizon_days=5,
        start=start,
        settings=settings,
    )
    whole = first.result["strategies"]["whole"]
    assert whole["policy"]["total_return"] == pytest.approx(expected.whole.costs.total_return)
    assert whole["policy"] == second.result["strategies"]["whole"]["policy"]
    assert set(whole["strategy"]) >= {"total_return", "gross_return", "annual_cost"}
    assert first.result["comparison"] is None

    report = first.result["report"]
    assert report["format"] == "roboframework.portfolio_report"
    assert report["recipe"]["strategy"] == "top-3-cost-aware-5d-kr"
    assert report["recipe"]["parameters"] == {"slots": 3}
    assert report["settings"]["rebalance"] == "band"
    assert second.result["report"]["settings"]["rebalance"] == "always"
    # 하이퍼파라미터의 값은 만드는 법에 들지 않아 같은 포트폴리오다.
    assert report["portfolio"] == second.result["report"]["portfolio"]
    assert report["trial_count"] == 3
    lines = journal.read_lines(first.number)
    assert len(lines) == report["before_choice"]["all"]["day_count"]
    assert lines[0]["day"] == start.isoformat()
    assert all(line["settings"]["rebalance"] == "band" for line in lines)
    assert all(line["training_end"] is not None for line in lines)
    assert all(len(line["moving"]) == 5 for line in lines)
    with pytest.raises(ValueError, match="no daily lines"):
        journal.read_lines(number)
    with pytest.raises(ValueError, match="portfolio trial"):
        load_members(journal, [number, first.number], settings, "2025Q1")

    # 같은 예측과 전략을 다시 견주면 세지 않는다.
    again = make().compare_strategies(number, [banded], reason="다시", proposed_by="user")
    assert [attempt.number for attempt in again] == [3]
    assert journal.count() == 3


def test_function_matches_the_attempt(
    make: Callable, experiment: Callable, settings: ResearchSettings, data_dir: Path, tmp_path: Path
) -> None:
    """함수로 견준 값이 시도에 적힌 값과 같다.

    @doc: knowledge/semantic/design/Experiments.md#53-전략-견주기
    """
    number = _base(make, experiment)
    (attempt,) = make().compare_strategies(number, [TOP], reason="함수", proposed_by="user")
    journal = ExperimentJournal(tmp_path / "journal")
    saved = journal.read_predictions(number)
    found = compare_strategies(
        data=StoredDailyMarketData(data_dir, end=date(2025, 1, 10)),
        as_of=date(2025, 1, 10),
        predictions=saved.table,
        horizon_days=5,
        start=date.fromisoformat(journal.read(number).result["whole"]["start"]),
        settings=settings,
        strategies={"top": CostAwareTopEqualStrategy(slots=3, horizon_days=5)},
        is_calibrated=False,
        experiment=attempt.parent,
    )
    whole = attempt.result["strategies"]["whole"]["strategy"]
    assert whole["total_return"] == pytest.approx(found.whole.runs["top"].costs.total_return)
    assert whole["annual_cost"] == pytest.approx(found.whole.runs["top"].costs.annual_cost)


def test_unusable_attempts_and_choices_are_not_counted(
    make: Callable, experiment: Callable, tmp_path: Path
) -> None:
    """없는 시도, 전략 시도, 크기를 맞춘 예측이 필요한 전략, 겹친 전략은 시도로 세지 않는다.

    @doc: knowledge/semantic/design/Experiments.md#53-전략-견주기
    """
    number = _base(make, experiment)
    runner = make()
    journal = ExperimentJournal(tmp_path / "journal")
    with pytest.raises(ValueError, match="no attempt"):
        runner.compare_strategies(9, [TOP], reason="r", proposed_by="user")
    with pytest.raises(ValueError, match="calibrated"):
        runner.compare_strategies(
            number, [PortfolioChoice(strategy="forecast_size")], reason="r", proposed_by="user"
        )
    with pytest.raises(ValueError, match="repeat"):
        runner.compare_strategies(number, [TOP, TOP], reason="r", proposed_by="user")
    with pytest.raises(ValueError, match="at least one"):
        runner.compare_strategies(number, [], reason="r", proposed_by="user")
    assert journal.count() == 1
    (trial,) = runner.compare_strategies(number, [TOP], reason="r", proposed_by="user")
    with pytest.raises(ValueError, match="portfolio trial"):
        runner.compare_strategies(trial.number, [TOP], reason="r", proposed_by="user")


def test_choice_file(tmp_path: Path) -> None:
    """전략 파일을 읽고, 틀린 전략과 값은 거부한다.

    @doc: knowledge/semantic/design/Experiments.md#53-전략-견주기
    """
    path = tmp_path / "choice.json"
    document = {
        "format": "roboframework.portfolio-choice",
        "format_version": 1,
        "strategy": "forecast_size",
        "parameters": {"slots": 10, "cap": "0.2"},
        "settings": {"band_upper": 3},
    }
    path.write_text(json.dumps(document), encoding="utf-8")
    choice = read_choice(path)
    strategy = choice.build(5)
    assert strategy.manifest.name == "forecast-size-10-cap-20-5d-kr"
    assert strategy.settings["band_upper"] == 3
    assert choice.id != PortfolioChoice(strategy="forecast_size").id
    for change in (
        {"strategy": "unknown"},
        {"parameters": {"slots": "10"}},
        {"parameters": {"cap": 0.2}},
        {"parameters": {"count": 3}},
        {"settings": {"rebalance": "sometimes"}},
        {"settings": {"uncalibrated": "skip"}},
        {"format_version": 2},
        {"extra": 1},
    ):
        with pytest.raises(ValueError):
            PortfolioChoice.from_document(document | change)


def test_first_candidate_strategies_have_names() -> None:
    """2층의 첫 후보 A(top_inverse_volatility), G(low_beta), C(slow_trade), D(min_variance)를 이름으로 부른다. 지금 이름 넷은 그대로다.

    @doc: knowledge/semantic/design/Experiments.md#53-전략-견주기
    """
    inverse = PortfolioChoice(strategy="top_inverse_volatility", parameters={"slots": 10, "cap": "0.2"})
    assert inverse.build(5).manifest.name == "top-10-inverse-volatility-cap-20-5d-kr"
    beta = PortfolioChoice(strategy="low_beta", parameters={"slots": 10})
    assert beta.build(5).manifest.features == ("beta_kospi200_252d",)
    assert TOP.build(5).manifest.name == CostAwareTopEqualStrategy(slots=3, horizon_days=5).manifest.name
    slow = PortfolioChoice(strategy="slow_trade", parameters={"slots": 10, "cap": "0.2"})
    assert slow.build(5).manifest.name == "slow-trade-10-cap-20-5d-kr"
    with pytest.raises(ValueError):
        PortfolioChoice(strategy="low_beta", parameters={"cap": "0.2"})
    # 후보 D(min_variance): 하한과 상한을 글로 받고, 252일의 일수익률 흐름을 밝힌다.
    variance = PortfolioChoice(strategy="min_variance", parameters={"floor": "0.105", "cap": "0.25"})
    built = variance.build(5)
    assert built.manifest.name == "min-variance-floor-10_5-cap-25-5d-kr"
    assert built.manifest.features == ("return_path_252d",)
    assert PortfolioChoice.from_document(variance.to_document()) == variance
    with pytest.raises(ValueError):
        PortfolioChoice(strategy="min_variance", parameters={"slots": 10})
    with pytest.raises(ValueError):
        PortfolioChoice(strategy="min_variance", parameters={"floor": "0.3", "cap": "0.25"})


def test_command(
    make: Callable,
    experiment: Callable,
    settings: ResearchSettings,
    data_dir: Path,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """명령이 시도를 출력하고, 틀린 전략 파일은 2로 끝난다.

    @doc: knowledge/semantic/design/Experiments.md#6-명령줄
    """
    write_experiment(experiment(), tmp_path / "experiment.json")
    settings_path = tmp_path / "settings.json"
    settings_path.write_text(settings.to_json(), encoding="utf-8")
    choice_path = tmp_path / "choice.json"
    choice_path.write_text(json.dumps(TOP.to_document()), encoding="utf-8")
    common = [
        "--journal-dir", str(tmp_path / "journal"),
        "--settings", str(settings_path),
        "--data-dir", str(data_dir),
        "--reason", "명령",
    ]  # fmt: skip
    assert main(["run", str(tmp_path / "experiment.json"), *common]) == 0
    capsys.readouterr()
    assert main(["compare-strategies", "1", str(choice_path), *common]) == 0
    printed = json.loads(capsys.readouterr().out)
    (attempt,) = printed["attempts"]
    assert attempt["number"] == 2
    assert attempt["result"]["report"]["recipe"]["strategy"] == "top-3-cost-aware-5d-kr"
    choice_path.write_text("{}", encoding="utf-8")
    assert main(["compare-strategies", "1", str(choice_path), *common]) == 2


def test_strategies_with_features_run(
    experiment: Callable, settings: ResearchSettings, data_dir: Path, tmp_path: Path
) -> None:
    """변동성을 쓰는 저변동성과 크기 비례 전략이 전략 파일로 돈다. 크기 비례는 크기를 맞춘 예측으로.

    @doc: knowledge/semantic/design/Experiments.md#53-전략-견주기
    """
    used = replace(settings, calibrated_architectures=("rank_linear_with_average",))
    runner = ExperimentRunner(
        journal=ExperimentJournal(tmp_path / "journal"),
        settings=used,
        load_data=functools.partial(StoredDailyMarketData, data_dir, end=date(2025, 1, 10)),
        clock=lambda: NOW,
    )
    base = runner.run(
        Proposal(
            experiment=experiment(training_days=90, calibration="evidence"),
            reason="크기를 맞춤",
            proposed_by="user",
        )
    )
    assert base.status is AttemptStatus.SUCCEEDED, base.error
    low = PortfolioChoice(strategy="low_volatility", parameters={"slots": 3})
    sized = PortfolioChoice(strategy="forecast_size", parameters={"slots": 3, "cap": "0.4"})
    attempts = runner.compare_strategies(
        base.number, [low, sized], reason="통계량을 쓰는 전략", proposed_by="user"
    )
    for attempt in attempts:
        assert attempt.status is AttemptStatus.SUCCEEDED, attempt.error
    # 크기를 맞춘 가짜 예측은 비용을 넘는 종목이 없을 수 있어, 담은 종목은 저변동성만 본다.
    whole = attempts[0].result["strategies"]["whole"]["strategy"]
    assert whole["metrics"]["average_holdings"] > 0
    assert attempts[0].result["report"]["recipe"]["strategy"] == "low-volatility-3-5d-kr"
    assert attempts[0].result["report"]["outlook"] is None
    assert attempts[1].result["report"]["recipe"]["is_calibrated"] is True


def test_chosen_on_is_the_first_day_of_the_portfolio(
    experiment: Callable, settings: ResearchSettings, data_dir: Path, tmp_path: Path
) -> None:
    """고른 날은 같은 포트폴리오의 전략 시도를 처음 성공한 날이고, 예측의 값들이 명세에 찬다.

    @doc: knowledge/semantic/design/Experiments.md#53-전략-견주기
    """

    def runner(moment: datetime) -> ExperimentRunner:
        return ExperimentRunner(
            journal=ExperimentJournal(tmp_path / "journal"),
            settings=settings,
            load_data=functools.partial(StoredDailyMarketData, data_dir, end=date(2025, 1, 10)),
            clock=lambda: moment,
        )

    base = runner(NOW).run(Proposal(experiment=experiment(), reason="기준", proposed_by="user"))
    (first,) = runner(NOW).compare_strategies(base.number, [TOP], reason="처음", proposed_by="user")
    report = first.result["report"]
    assert report["chosen_on"] == "2025-01-10"
    assert report["before_choice"]["all"]["rank_correlation"]["day_count"] > 0
    assert report["outlook"]["kept_periods"] >= 1
    # 하이퍼파라미터의 값만 바꾼 것은 같은 포트폴리오라 처음 고른 날이 그대로다.
    always = PortfolioChoice(
        strategy="cost_aware_top_equal", parameters={"slots": 3}, settings={"rebalance": "always"}
    )
    (later,) = runner(NOW + timedelta(days=1)).compare_strategies(
        base.number, [always], reason="다음 날", proposed_by="user"
    )
    assert later.result["report"]["chosen_on"] == "2025-01-10"
    assert later.result["report"]["portfolio"] == report["portfolio"]
