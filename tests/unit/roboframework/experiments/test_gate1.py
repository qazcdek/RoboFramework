"""에이전트가 읽는 1단계의 값: 마지막 504일의 관문 1 값, 통계량 상관, 휴장일의 셋.

@doc: knowledge/semantic/design/Experiments.md#8-테스트
"""

import functools
import hashlib
import json
import random
import shutil
import statistics
from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, date, datetime
from pathlib import Path

import pytest

from roboframework.agents.model import correlation_lookup
from roboframework.agents.model_view import read_feature_correlations as read_by_agent
from roboframework.backtest import PastMarketData, ResearchSettings, StoredDailyMarketData, split_holdout
from roboframework.backtest.feature_correlation import correlatable_features, measure_feature_correlations
from roboframework.experiments import AttemptStatus, ExperimentJournal, ExperimentRunner, Proposal, gate1
from roboframework.experiments.cli import main
from roboframework.features import PartChoice
from roboframework.models import Experiment
from roboframework.storage import StorageError

NOW = datetime(2025, 1, 10, 3, tzinfo=UTC)
TODAY = date(2025, 1, 10)
DAYS = 40


@pytest.fixture(scope="module")
def saved(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """ran이 한 번 돌린 기록을 두는 폴더. 시험은 복사본만 쓴다.

    @doc: knowledge/semantic/design/Experiments.md#8-테스트
    """
    return tmp_path_factory.mktemp("ran")


@pytest.fixture
def ran(
    data_dir: Path, settings: ResearchSettings, tmp_path: Path, experiment: Callable[..., Experiment],
    monkeypatch: pytest.MonkeyPatch, in_process: None, saved: Path,
) -> Callable[..., ExperimentJournal]:  # fmt: skip
    """실험을 돌려 기록을 주는 함수. 함께 있는 날 수는 작은 시세에 맞춰 줄인다.

    @doc: knowledge/semantic/design/Experiments.md#8-테스트
    """

    def run(*changes: dict[str, object], days: int = DAYS) -> ExperimentJournal:
        monkeypatch.setattr(gate1, "GATE1_DAYS", days)
        journal = ExperimentJournal(tmp_path / "journal")
        kept = saved / f"{days}-{len(changes)}-{sorted(map(sorted, (change.items() for change in changes)))}"
        if kept.is_dir() and not journal.directory.exists():
            shutil.copytree(kept, journal.directory)
            return journal
        runner = ExperimentRunner(
            journal=journal,
            settings=settings,
            load_data=functools.partial(StoredDailyMarketData, data_dir, end=TODAY),
            clock=lambda: NOW,
        )
        for change in changes or ({},):
            attempt = runner.run(Proposal(experiment=experiment(**change), reason="x", proposed_by="user"))
            assert attempt.status is AttemptStatus.SUCCEEDED, attempt.error
        if not kept.is_dir():
            shutil.copytree(journal.directory, kept)
        return journal

    return run


def _open(data_dir: Path, settings: ResearchSettings) -> tuple[StoredDailyMarketData, date]:
    data = StoredDailyMarketData(data_dir, end=TODAY)
    return data, split_holdout(data.trading_days(), as_of=TODAY, gap_days=settings.gap_days).open_end


def _bytes(folder: Path) -> dict[str, str]:
    return {
        str(path.relative_to(folder)): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in sorted(folder.rglob("*"))
        if path.is_file()
    }


class TestCommonValues:
    """성공한 실험이 남기는 gate1_common.json.

    @doc: knowledge/semantic/design/Experiments.md#8-테스트
    """

    def test_a_successful_experiment_leaves_both_files(
        self, ran: Callable[..., ExperimentJournal], data_dir: Path, settings: ResearchSettings
    ) -> None:
        journal = ran()
        saved = journal.read_file(1, gate1.GATE1_FILE)
        data, open_end = _open(data_dir, settings)
        days = PastMarketData(data, open_end).trading_days()[-DAYS:]

        assert saved is not None
        assert list(saved) == [
            "format", "format_version", "first_day", "last_day", "day_count", "sharpe", "t_ic", "t_money", "m",
            "annual_cost", "excess_returns",
        ]  # fmt: skip
        assert (saved["format"], saved["format_version"]) == ("roboframework.gate1-common", 1)
        assert (saved["first_day"], saved["last_day"]) == (days[0].isoformat(), open_end.isoformat())
        assert saved["day_count"] == len(saved["excess_returns"]) == DAYS  # type: ignore[arg-type]
        assert saved["m"] == pytest.approx((saved["t_ic"] + saved["t_money"]) / 2)  # type: ignore[operator]
        assert saved["t_money"] == pytest.approx(saved["sharpe"] * (DAYS / 252) ** 0.5)  # type: ignore[operator]

        found = gate1.read_feature_correlations(journal.directory)
        assert found is not None
        assert (found["first_day"], found["last_day"]) == (saved["first_day"], saved["last_day"])
        assert [(pair["first"], pair["second"]) for pair in found["pairs"]] == [  # type: ignore[attr-defined]
            ({"name": "momentum", "params": {"days": 9, "skip_days": 1}}, {"name": "trading_value", "params": {"days": 5}})
        ]
        assert not list(journal.directory.rglob("*.tmp"))

    def test_the_result_is_the_same_with_and_without_the_values(
        self, ran: Callable[..., ExperimentJournal]
    ) -> None:
        # 504일이 없는 시세에서는 쓰지 않는다. 결과는 둘이 같다.
        journal = ran(days=504)
        assert journal.read_file(1, gate1.GATE1_FILE) is None
        assert gate1.read_feature_correlations(journal.directory) is None
        assert sorted(path.name for path in (journal.directory / "000001").iterdir()) == [
            "environment.json", "predictions.parquet", "proposal.json", "result.json",
        ]  # fmt: skip
        plain = journal.read(1).result
        # 옛 시도를 빼고 다시 돌린다.
        (journal.directory / "000001").rename(journal.directory.parent / "old")
        assert ran().read(1).result == plain

    def test_later_days_do_not_change_it(
        self, ran: Callable[..., ExperimentJournal], data_dir: Path, settings: ResearchSettings
    ) -> None:
        journal = ran()
        _, open_end = _open(data_dir, settings)
        saved = journal.read_predictions(1)
        # 열린 구간 뒤의 날이 아예 없는 시세로도 같은 값이 나온다.
        cut = StoredDailyMarketData(data_dir, end=open_end)
        assert cut.trading_days()[-1] == open_end
        experiment = journal.read(1)
        found = gate1.gate1_common(
            data=PastMarketData(cut, open_end),
            table=saved.table,
            returns=saved.returns,
            horizon_days=5,
            answer_days=gate1.attempt_periods(journal, experiment)[1],
            start=date(2024, 1, 2),
            settings=settings,
            days=DAYS,
        )
        assert found == journal.read_file(1, gate1.GATE1_FILE)
        assert gate1.feature_correlations(
            data=PastMarketData(cut, open_end), features=gate1.journal_features(journal), days=DAYS
        ) == gate1.read_feature_correlations(journal.directory)

    def test_period_never_starts_before_the_first_open_day_or_the_validation(
        self, data_dir: Path, settings: ResearchSettings
    ) -> None:
        data, open_end = _open(data_dir, settings)
        visible = PastMarketData(data, open_end)
        days = visible.trading_days()
        assert gate1.common_period(visible, days[0], days=10) == (days[-10], days[-1])
        assert gate1.common_period(visible, days[-10], days=10) == (days[-10], days[-1])
        assert gate1.common_period(visible, days[-9], days=10) is None
        assert gate1.common_period(visible, days[0], days=10, first_open=days[-9]) is None
        assert gate1.common_period(visible, days[0], days=len(days) + 1) is None
        assert gate1.FIRST_OPEN_DAY == date(2021, 1, 4)
        assert gate1.GATE1_DAYS == 504

    def test_an_old_attempt_can_be_filled_from_its_saved_predictions(
        self, ran: Callable[..., ExperimentJournal], data_dir: Path, settings: ResearchSettings
    ) -> None:
        journal = ran()
        path = journal.directory / "000001" / gate1.GATE1_FILE
        expected = path.read_bytes()
        path.unlink()
        before = _bytes(journal.directory)
        data, open_end = _open(data_dir, settings)
        gate1.fill_gate1(journal, 1, data, settings, open_end=open_end, days=DAYS)
        assert path.read_bytes() == expected
        after = _bytes(journal.directory)
        after.pop(f"000001/{gate1.GATE1_FILE}")
        assert after == before


    def test_a_value_that_cannot_be_written_does_not_leave_the_attempt_unfinished(
        self, data_dir: Path, settings: ResearchSettings, tmp_path: Path, experiment: Callable[..., Experiment],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:  # fmt: skip
        journal = ExperimentJournal(tmp_path / "journal")
        load = functools.partial(StoredDailyMarketData, data_dir, end=TODAY)
        runner = ExperimentRunner(journal=journal, settings=settings, load_data=load, clock=lambda: NOW)
        plain = ExperimentRunner._run_process

        def broken(self: ExperimentRunner, work: object) -> object:
            return replace(plain(self, work), gate1={"m": float("nan")}, correlations={"pairs": [float("nan")]})

        monkeypatch.setattr(ExperimentRunner, "_run_process", broken)
        attempt = runner.run(Proposal(experiment=experiment(), reason="x", proposed_by="user"))
        assert attempt.status is AttemptStatus.SUCCEEDED
        assert journal.read_file(1, gate1.GATE1_FILE) is None
        assert not (journal.directory / gate1.FEATURE_CORRELATION_FILE).exists()


class TestAddedFiles:
    """끝난 시도에 파일을 더하는 기록의 메서드.

    @doc: knowledge/semantic/design/Experiments.md#8-테스트
    """

    def test_nothing_written_before_is_changed(self, ran: Callable[..., ExperimentJournal]) -> None:
        journal = ran(days=504)
        before = _bytes(journal.directory)
        assert not journal.add_file(1, "result.json", {"a": 1})
        assert journal.add_file(1, "remeasure/x.json", {"a": 1})
        assert not journal.add_file(1, "remeasure/x.json", {"a": 2})
        assert journal.read_file(1, "remeasure/x.json") == {"a": 1}
        with pytest.raises(ValueError, match="outside"):
            journal.add_file(1, "../x.json", {})
        with pytest.raises(ValueError, match="not started"):
            journal.add_file(9, "x.json", {})
        after = _bytes(journal.directory)
        after.pop("000001/remeasure/x.json")
        assert after == before
        assert journal.count() == 1

    def test_dying_while_writing_leaves_no_half_file(
        self, ran: Callable[..., ExperimentJournal], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        journal = ran(days=504)
        before = _bytes(journal.directory)

        def die(*_: object) -> None:
            raise KeyboardInterrupt

        monkeypatch.setattr("os.replace", die)
        with pytest.raises(KeyboardInterrupt):
            journal.add_file(1, gate1.GATE1_FILE, {"a": 1})
        with pytest.raises(KeyboardInterrupt):
            gate1.write_feature_correlations(journal.directory, {"pairs": []})
        assert _bytes(journal.directory) == before

    def test_broken_added_file(self, ran: Callable[..., ExperimentJournal]) -> None:
        journal = ran(days=504)
        (journal.directory / "000001" / gate1.GATE1_FILE).write_text("{")
        with pytest.raises(StorageError):
            journal.read_file(1, gate1.GATE1_FILE)


class TestCorrelations:
    """통계량 짝마다의 순위 상관.

    @doc: knowledge/semantic/design/Experiments.md#8-테스트
    """

    def test_known_pairs_stay_and_only_new_pairs_are_measured(
        self, data_dir: Path, settings: ResearchSettings
    ) -> None:
        data, open_end = _open(data_dir, settings)
        visible = PastMarketData(data, open_end)
        one, two, three = (PartChoice("momentum", {"days": days, "skip_days": 1}) for days in (5, 6, 9))
        first = gate1.feature_correlations(data=visible, features=[one, two], days=DAYS)
        assert first is not None
        first["pairs"][0]["rank_correlation"] = 0.5  # type: ignore[index]
        assert gate1.feature_correlations(data=visible, features=[two, one], known=first, days=DAYS) is None
        second = gate1.feature_correlations(data=visible, features=[one, two, three], known=first, days=DAYS)
        assert second is not None
        assert [pair["rank_correlation"] == 0.5 for pair in second["pairs"]] == [True, False, False]  # type: ignore[attr-defined]
        # 기간이 다르면 앞의 값을 쓰지 않는다.
        other = gate1.feature_correlations(data=visible, features=[one, two], known=first, days=DAYS - 1)
        assert other is not None
        assert other["pairs"][0]["rank_correlation"] != 0.5  # type: ignore[index]

    def test_the_model_agent_finds_the_correlation(
        self, ran: Callable[..., ExperimentJournal]
    ) -> None:
        # 읽는 쪽(agents)까지 잇는다: 쓴 파일을 읽어, 실험 파일의 통계량 둘로 상관을 찾는다.
        journal = ran()
        pairs = read_by_agent(journal.directory)
        assert len(pairs) == 1
        features = journal.read(1).experiment["features"]  # type: ignore[index]
        found = correlation_lookup(pairs)(features[1], features[0])
        assert found is not None
        assert found == pairs[0]["rank_correlation"]
        # 이어 쓴 파일(known)도 같은 모양이다.
        ran({"features": tuple(PartChoice("momentum", {"days": days, "skip_days": 1}) for days in (8, 9))})
        lookup = correlation_lookup(read_by_agent(journal.directory))
        eight, nine = journal.read(2).experiment["features"]  # type: ignore[index]
        assert lookup(eight, nine) > 0.7
        assert lookup(features[0], features[1]) == found

    def test_an_unusable_file_is_measured_again(self, tmp_path: Path) -> None:
        path = tmp_path / gate1.FEATURE_CORRELATION_FILE
        one = {"name": "momentum", "params": {"days": 5, "skip_days": 1}}
        document = {"format": "roboframework.feature-correlations", "format_version": 1, "first_day": "2024-01-02",
                    "last_day": "2024-02-02"}  # fmt: skip
        for pair in (
            {"first": "a", "second": "b", "rank_correlation": 0.1},
            {"first": one, "second": one, "rank_correlation": float("nan")},
            {"first": {"name": "x"}, "second": one, "rank_correlation": 0.1},
        ):
            path.write_text(json.dumps(document | {"pairs": [pair]}))
            assert gate1.read_feature_correlations(tmp_path) is None
        path.write_text(json.dumps(document | {"pairs": [{"first": one, "second": one, "rank_correlation": 0.1}]}))
        assert gate1.read_feature_correlations(tmp_path) is not None

    def test_like_features_are_alike(self, data_dir: Path, settings: ResearchSettings) -> None:
        data, open_end = _open(data_dir, settings)
        visible = PastMarketData(data, open_end)
        days = visible.trading_days()
        found = measure_feature_correlations(
            visible,
            [PartChoice("momentum", {"days": days_, "skip_days": 0}) for days_ in (8, 9)]
            + [PartChoice("trading_value", {"days": 5})],
            start=days[-DAYS],
            end=days[-1],
        )
        assert found["return_8d", "return_9d"] > 0.7
        assert len(found) == 3
        assert all(-1 <= value <= 1 for value in found.values())

    def test_only_one_number_per_stock(self) -> None:
        assert list(correlatable_features([PartChoice("market_trend", {"days": 5})])) == []


class TestRemeasures:
    """휴장일의 셋: 체결 씨앗, 해마다의 m, CSCV.

    @doc: knowledge/semantic/design/Experiments.md#8-테스트
    """

    def test_the_three_only_add_files(
        self, ran: Callable[..., ExperimentJournal], data_dir: Path, settings: ResearchSettings
    ) -> None:
        journal = ran({}, {"seed": 7, "training_days": 31})
        before = _bytes(journal.directory)
        data, open_end = _open(data_dir, settings)
        measure = functools.partial(gate1.remeasure, journal, 1, settings=settings, open_end=open_end)

        seeds = measure("fill_seeds", data)
        assert seeds["seeds"] == [0, 1, 2, 3, 4]
        assert seeds["mean"] == pytest.approx(statistics.fmean(seeds["sharpe"]))  # type: ignore[arg-type]
        whole = journal.read(1).result["whole"]  # type: ignore[index]
        assert seeds["recorded_sharpe"] == [whole["adjusted_sharpe"]]
        assert (seeds["first_day"], seeds["last_day"]) == (whole["start"], whole["end"])

        yearly = measure("yearly_m", data)
        (year,) = yearly["years"]  # type: ignore[misc]
        assert year["year"] == 2024
        assert year["sharpe"] == pytest.approx(whole["adjusted_sharpe"])
        assert year["m"] == pytest.approx((year["t_ic"] + year["t_money"]) / 2)

        overfitting = measure("cscv", None)
        assert overfitting["attempts"] == [1, 2]
        assert 0 <= overfitting["probability"] <= 1  # type: ignore[operator]

        # 다시 부르면 적은 것을 그대로 준다(시세를 읽지 않는다).
        assert measure("fill_seeds", None) == seeds
        assert measure("yearly_m", None) == yearly
        after = _bytes(journal.directory)
        added = {name for name in after if name not in before}
        assert all(name.startswith("000001/remeasure/") for name in added)
        assert len(added) == 3
        assert {name: value for name, value in after.items() if name in before} == before
        assert journal.count() == 2

    def test_cscv_does_not_mix_other_research_settings(
        self, ran: Callable[..., ExperimentJournal], data_dir: Path, settings: ResearchSettings,
        experiment: Callable[..., Experiment],
    ) -> None:  # fmt: skip
        journal = ran({}, {"training_days": 31})
        other = replace(settings, holding_count=4)
        ExperimentRunner(
            journal=journal, settings=other, load_data=functools.partial(StoredDailyMarketData, data_dir, end=TODAY),
            clock=lambda: NOW,
        ).run(Proposal(experiment=experiment(), reason="x", proposed_by="user"))  # fmt: skip
        assert journal.read_file(3, gate1.GATE1_FILE) is not None
        _, open_end = _open(data_dir, settings)
        found = gate1.remeasure(journal, 1, "cscv", None, settings, open_end=open_end)
        assert found["attempts"] == [1, 2]
        with pytest.raises(ValueError, match="research settings"):
            gate1.remeasure(journal, 3, "cscv", None, settings, open_end=open_end)

    @pytest.mark.usefixtures("in_process")
    def test_new_seeds_follow_the_ones_used(
        self, data_dir: Path, settings: ResearchSettings, experiment: Callable[..., Experiment], tmp_path: Path
    ) -> None:
        settings = replace(settings, fill_model="triangular", fill_seeds=2)
        journal = ExperimentJournal(tmp_path / "journal")
        load = functools.partial(StoredDailyMarketData, data_dir, end=TODAY)
        ExperimentRunner(journal=journal, settings=settings, load_data=load, clock=lambda: NOW).run(
            Proposal(experiment=experiment(), reason="x", proposed_by="user")
        )
        data, open_end = _open(data_dir, settings)
        found = gate1.remeasure(journal, 1, "fill_seeds", data, settings, open_end=open_end, seed_count=3)
        assert found["seeds"] == [2, 3, 4]
        assert found["seed_count"] == 5

    def test_refusals(
        self, ran: Callable[..., ExperimentJournal], data_dir: Path, settings: ResearchSettings
    ) -> None:
        journal = ran(days=504)
        data, open_end = _open(data_dir, settings)
        measure = functools.partial(gate1.remeasure, journal, settings=settings, open_end=open_end)
        with pytest.raises(ValueError, match="one of"):
            measure(1, "other", data)
        with pytest.raises(ValueError, match="has no gate1_common"):
            measure(1, "cscv", data)
        with pytest.raises(ValueError, match="research settings"):
            measure(9, "cscv", data)
        with pytest.raises(ValueError, match="no attempt"):
            measure(9, "yearly_m", data)
        with pytest.raises(ValueError, match="before"):
            measure(1, "yearly_m", data, first_open=date(2025, 1, 1))
        with pytest.raises(ValueError, match="after the open period"):
            gate1.remeasure(journal, 1, "yearly_m", data, settings, open_end=date(2024, 5, 1))

    def test_command(
        self, ran: Callable[..., ExperimentJournal], data_dir: Path, settings: ResearchSettings, tmp_path: Path,
        capsys: pytest.CaptureFixture[str],
    ) -> None:  # fmt: skip
        journal = ran({}, {"training_days": 31})
        (tmp_path / "settings.json").write_text(settings.to_json(), encoding="utf-8")
        common = ["--journal-dir", str(journal.directory), "--settings", str(tmp_path / "settings.json"),
                  "--data-dir", str(data_dir)]  # fmt: skip
        assert main(["remeasure", "cscv", "1", *common]) == 0
        assert json.loads(capsys.readouterr().out)["what"] == "cscv"
        assert main(["remeasure", "cscv", "9", *common]) == 2
        capsys.readouterr()
        assert main(["gate1-common", "1", "9", *common]) == 1
        shown = json.loads(capsys.readouterr().out)
        assert shown["available"] == [1]
        assert [item["number"] for item in shown["errors"]] == [9]


class TestOverfitting:
    """CSCV의 확률.

    @doc: knowledge/semantic/design/Experiments.md#8-테스트
    """

    def test_a_real_edge_is_not_overfitted_and_noise_is(self) -> None:
        generator = random.Random(3)
        noise = {number: [generator.gauss(0, 0.01) for _ in range(504)] for number in range(1, 21)}
        best = {**noise, 99: [generator.gauss(0.005, 0.01) for _ in range(504)]}
        assert gate1.backtest_overfitting(best).probability < 0.01
        assert gate1.backtest_overfitting(best).chosen_share[99] > 0.99
        assert gate1.backtest_overfitting(noise).split_count == 12_870

    def test_the_winner_that_always_flips_is_overfitted(self) -> None:
        # 한 묶음에서만 번 둘: 고른 쪽은 나머지에서 진다.
        one = [0.01, 0.011] + [0.0, 0.0001]
        two = [0.0, 0.0001] + [0.01, 0.011]
        found = gate1.backtest_overfitting({1: one, 2: two}, blocks=2)
        assert found.probability == 1.0
        assert found.below_median == {1: 1.0, 2: 1.0}

    def test_it_needs_two_series_of_one_length(self) -> None:
        with pytest.raises(ValueError, match="two attempts"):
            gate1.backtest_overfitting({1: [0.0] * 504})
        with pytest.raises(ValueError, match="same number"):
            gate1.backtest_overfitting({1: [0.0] * 504, 2: [0.0] * 503})
        with pytest.raises(ValueError, match="too few"):
            gate1.backtest_overfitting({1: [0.0] * 20, 2: [0.0] * 20})
