"""장기 보상의 운용 설정 값과 기준값 진단: 옛 설정 그대로, 학습에 넘김, 프로세스 수와 관계없이 같음, 이어 가기, 명령.

@doc: knowledge/semantic/design/Experiments.md#8-테스트
"""

import functools
import importlib.util
import json
import pickle
from concurrent.futures import Future
from dataclasses import replace
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path

import pytest

from roboframework.backtest import ResearchSettings, StoredDailyMarketData
from roboframework.experiments import (
    AllocationSetting,
    AttemptStatus,
    ExperimentJournal,
    ExperimentRunner,
    PortfolioChoice,
    Proposal,
)
from roboframework.experiments import allocation_diagnosis
from roboframework.experiments.allocation_diagnosis import (
    DiagnosisRequest,
    run_diagnosis,
    summarize_folder,
)
from roboframework.experiments.cli import main
from roboframework.experiments.live_allocation import PolicyUnusable

NOW = datetime(2025, 1, 10, 3, tzinfo=UTC)
PORTFOLIOS = {
    "top": PortfolioChoice(strategy="cost_aware_top_equal", parameters={"slots": 3}),
    "low_volatility": PortfolioChoice(strategy="low_volatility", parameters={"slots": 3}),
    "market_wide": PortfolioChoice(strategy="market_wide"),
}
LONG = {"reward_days": "10", "discount": "0.95", "baseline": "B4_1", "cash_low": "5000000", "cash_high": "100000000"}


class _Here:
    """일과 결과를 직렬화해 이 프로세스에서 돌리는 ProcessPoolExecutor."""

    def __init__(self, **options: object) -> None:
        pass

    def __enter__(self) -> "_Here":
        return self

    def __exit__(self, *error: object) -> None:
        pass

    def submit(self, work: object, *arguments: object) -> Future:
        found: Future = Future()
        call, values = pickle.loads(pickle.dumps((work, arguments)))
        try:
            found.set_result(call(*values))
        except Exception as error:  # noqa: BLE001 - 부른 쪽이 result()로 받는다
            found.set_exception(error)
        return found


class TestLongRewardSetting:
    """장기 보상 값: 기본값이면 적지 않아 옛 설정의 내용과 ID가 그대로이고, 값이 있으면 ID가 바뀌며, 틀리면 ValueError.

    @doc: knowledge/semantic/design/Experiments.md#55-운용-시도
    """

    def test_defaults_are_left_out(self) -> None:
        plain = AllocationSetting(rule="grpo", portfolios=PORTFOLIOS)
        # 이 값을 쓰지 않는 옛 설정의 ID(운용 시도 3과 같은 꼴의 기본 설정)는 바뀌지 않는다.
        assert plain.id == "4ded44ef9c417fb9b9b88748a0361059faf7bed12c8aa08b9c689be00ff08999"
        assert set(plain.values) == {
            "group_size", "clip", "kl", "entropy", "steps", "learning_rate", "hidden", "rounds", "choose_settings",
            "episode_days", "validation_days", "validation_starts", "patience", "folds",
        }  # fmt: skip
        explicit = AllocationSetting(
            rule="grpo", portfolios=PORTFOLIOS,
            values={"reward_days": "0", "discount": "1.0", "baseline": "B0", "premium_per_day": "0.00020",
                    "cash_low": "0", "cash_high": "0", "reward_scale": "1.0", "advantage": "group_std",
                    "state_version": "1", "equity_low": "0", "equity_high": "0.0"},
        )  # fmt: skip
        assert explicit == plain and explicit.id == plain.id
        assert plain.grpo_settings().starting_equity is None
        assert plain.grpo_settings() == AllocationSetting(rule="grpo", portfolios=PORTFOLIOS).grpo_settings()
        assert (plain.grpo_settings().advantage, plain.grpo_settings().state_version) == ("group_std", 1)
        assert plain.long_reward() == {
            "reward_scale": 1.0, "reward_days": None, "discount": 1.0, "baseline": "B0", "premium_per_day": 0.0002, "cash_range": None,
        }  # fmt: skip

    def test_values_change_the_id_and_reach_training(self) -> None:
        plain = AllocationSetting(rule="grpo", portfolios=PORTFOLIOS)
        long = AllocationSetting(rule="grpo", portfolios=PORTFOLIOS, values=LONG)
        assert long.id != plain.id
        assert AllocationSetting.from_document(long.to_document()) == long
        assert long.long_reward() == {
            "reward_scale": 1.0, "reward_days": 10, "discount": 0.95, "baseline": "B4_1", "premium_per_day": 0.0002,
            "cash_range": (Decimal(5_000_000), Decimal(100_000_000)),
        }  # fmt: skip
        policy = AllocationSetting(
            rule="grpo", portfolios=PORTFOLIOS,
            values={"advantage": "leave_one_out", "state_version": "2", "reward_scale": "1000"},
        )  # fmt: skip
        assert (policy.grpo_settings().advantage, policy.grpo_settings().state_version) == ("leave_one_out", 2)
        assert policy.long_reward()["reward_scale"] == 1000.0
        assert policy.id != plain.id and AllocationSetting.from_document(policy.to_document()) == policy
        sized = replace(policy, values={**policy.values, "equity_low": "7000000", "equity_high": "30000000"})
        assert sized.grpo_settings() == replace(policy.grpo_settings(), starting_equity=(7_000_000, 30_000_000))
        assert sized.long_reward() == policy.long_reward()
        assert sized.id != policy.id and AllocationSetting.from_document(sized.to_document()) == sized
        two = {"state_version": "2"}
        for names in (("reward_days",), ("discount",), ("baseline",), ("cash_low", "cash_high")):
            fewer = {key: value for key, value in long.values.items() if key not in names}
            assert replace(long, values=fewer).id != long.id
        for broken in (
            {"reward_days": "-1"}, {"reward_days": "1.5"}, {"discount": "0"}, {"discount": "1.1"},
            {"baseline": "B5"}, {"baseline": "B1"}, {"cash_low": "100"}, {"cash_low": "10", "cash_high": "5"},
            {"advantage": "B1"}, {"state_version": "3"}, {"reward_scale": "0"}, {"reward_scale": "-2"},
            {"equity_low": "100", "equity_high": "200"}, two | {"equity_low": "100"}, two | {"equity_high": "100"},
            two | {"equity_low": "200", "equity_high": "100"}, two | {"equity_low": "1.5", "equity_high": "2"},
            two | {"equity_low": "100", "equity_high": "200", "cash_low": "100", "cash_high": "200"},
        ):  # fmt: skip
            with pytest.raises(ValueError):
                AllocationSetting(rule="grpo", portfolios=PORTFOLIOS, values=broken)
        with pytest.raises(ValueError, match="no values"):
            AllocationSetting(rule="equal_weight", portfolios=PORTFOLIOS, values={"reward_days": "5"})


@pytest.mark.skipif(importlib.util.find_spec("torch") is None, reason="PyTorch is not installed")
class TestDiagnosis:
    """진단: 장기 보상으로 학습한 GRPO 시도의 정책으로 돌리고, 프로세스 수와 관계없이 같으며, 끊긴 뒤 이어 가고,
    운용 시도로 세지 않으며, 명령이 요약을 낸다.

    @doc: knowledge/semantic/design/Experiments.md#55-운용-시도
    """

    def test_workers_resume_and_the_command(
        self, data_dir: Path, settings: ResearchSettings, tmp_path: Path, experiment: object,
        capsys: pytest.CaptureFixture, in_process: None, monkeypatch: pytest.MonkeyPatch,
    ) -> None:  # fmt: skip
        journal = ExperimentJournal(tmp_path / "journal")
        allocations = ExperimentJournal(tmp_path / "allocations")
        load = functools.partial(StoredDailyMarketData, data_dir, end=date(2025, 1, 10))
        runner = ExperimentRunner(
            journal=journal, settings=settings, load_data=load, clock=lambda: NOW, allocations=allocations
        )
        base = runner.run(Proposal(experiment=experiment(), reason="기준", proposed_by="user"))  # type: ignore[operator]
        assert base.status is AttemptStatus.SUCCEEDED, base.error
        values = {
            "group_size": "2", "rounds": "1", "learning_rate": "0.01", "episode_days": "10", "validation_days": "5",
            "validation_starts": "1", "folds": "1",
        } | LONG  # fmt: skip
        two = {name: PORTFOLIOS[name] for name in ("top", "market_wide")}
        setting = AllocationSetting(rule="grpo", portfolios=two, rebalance_days=10, values=values, seed=5)
        trial = runner.allocate(base.number, setting, reason="장기 보상", proposed_by="user")
        assert trial.status is AttemptStatus.SUCCEEDED, trial.error
        count = allocations.count()
        request = DiagnosisRequest(
            trial=trial.number, episodes=3, horizons=(3, 6), discount=0.95, episode_days=6, seed=2,
            cash_low=Decimal(5_000_000), cash_high=Decimal(100_000_000),
        )  # fmt: skip

        def diagnose(folder: Path, workers: int) -> dict:
            return run_diagnosis(
                allocations=allocations, journal=journal, settings=settings, load_data=load, request=request,
                folder=folder, workers=workers, clock=lambda: NOW,
            )  # fmt: skip

        # 작업자 둘로 나눈 것과 이어 하는 것은 진짜 새 프로세스에서 돌리고, 나머지는 이 프로세스에서 돌려
        # PyTorch를 다시 가져오지 않는다.
        two = diagnose(tmp_path / "two", 2)
        with monkeypatch.context() as patch:
            patch.setattr(allocation_diagnosis, "ProcessPoolExecutor", _Here)
            one = diagnose(tmp_path / "one", 1)
        place = tmp_path / "one" / request.id[:12]
        assert {key: value for key, value in one.items() if key != "folder"} == {
            key: value for key, value in two.items() if key != "folder"
        }
        for number in (1, 2, 3):
            assert (place / "episodes" / f"{number}.json").read_text() == (
                tmp_path / "two" / request.id[:12] / "episodes" / f"{number}.json"
            ).read_text()
        run = json.loads((place / "run.json").read_text())
        assert run["allocation_trial"] == trial.number and run["finished_at"] == NOW.isoformat()
        assert json.loads((place / "summary.json").read_text()) == one
        assert one["decision_count"] > 0 and "B6_0" in one["baselines"]
        # 운용 시도로 세지 않는다.
        assert allocations.count() == count
        # 끊긴 뒤: 없는 에피소드만 다시 돌리고 있는 파일은 건너뛴다.
        (place / "episodes" / "2.json").unlink()
        kept = [(place / "episodes" / name).stat().st_mtime_ns for name in ("1.json", "3.json")]
        assert diagnose(tmp_path / "one", 2) == one
        assert [(place / "episodes" / name).stat().st_mtime_ns for name in ("1.json", "3.json")] == kept
        monkeypatch.setattr(allocation_diagnosis, "ProcessPoolExecutor", _Here)
        # 요약만 다시: 에피소드 파일로 같은 요약을 내고 파일은 쓰지 않는다.
        again = summarize_folder(place)
        assert {key: value for key, value in again.items() if key != "episode_count"} == one
        assert again["episode_count"] == 3 and one["episode_version"] == 2
        assert main(["summarize-diagnosis", str(place)]) == 0
        assert main(["summarize-diagnosis", str(tmp_path / "missing")]) == 2
        # 결정 주기를 바꾸면 다른 요청(폴더)이다. 에피소드가 그 주기로 정하는 것은 아래의 명령이 본다.
        daily = replace(request, episodes=1, rebalance_days=1)
        assert daily.id != request.id and daily.to_document()["episode_version"] == 2
        with pytest.raises(PolicyUnusable):
            run_diagnosis(
                allocations=allocations, journal=journal, settings=settings, load_data=load,
                request=replace(request, trial=99), folder=tmp_path / "none",
            )  # fmt: skip
        with pytest.raises(ValueError, match="workers"):
            diagnose(tmp_path / "one", 0)
        settings_file = tmp_path / "settings.json"
        settings_file.write_text(settings.to_json(), encoding="utf-8")
        common = [
            "--journal-dir", str(tmp_path / "journal"), "--settings", str(settings_file),
            "--data-dir", str(data_dir), "--diagnosis-dir", str(tmp_path / "cli"),
        ]  # fmt: skip
        assert main(["diagnose-allocation", "99", *common]) == 4
        assert main(["diagnose-allocation", str(trial.number), *common, "--cash-range", "5"]) == 2
        capsys.readouterr()
        # 에피소드 1개와 결정 주기를 명령에 주면 그대로 닿는다.
        short = ["--episodes", "1", "--horizons", "3", "--episode-days", "6", "--rebalance-days", "1"]
        assert main(["diagnose-allocation", str(trial.number), *common, *short]) == 0
        assert json.loads(capsys.readouterr().out)["rebalance_days"] == [1]
