"""운용 시도: 운용 설정 파일과 ID, 규칙 둘로 함께 굴리기, 따로 세기, 다시 세지 않기, 깎은 평균, 명령.

@doc: knowledge/semantic/design/Experiments.md#8-테스트
"""

import functools
import hashlib
import importlib.util
import json
import math
import shutil
import statistics
from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

import pytest

from roboframework.backtest import AccountLine, ResearchSettings, StoredDailyMarketData, TrainingRound
from roboframework.experiments import (
    AllocationSetting,
    AllocationTrial,
    Attempt,
    AttemptStatus,
    ExperimentJournal,
    ExperimentRunner,
    PortfolioChoice,
    Proposal,
    read_setting,
)
from roboframework.experiments.allocation import deflate, measure_index_excess, view_allocation
from roboframework.experiments.portfolio_choice import PortfolioTrial, rules_version_of
from roboframework.experiments import grpo
from roboframework.experiments.grpo import read_rounds
from roboframework.experiments.cli import main
from roboframework.models import PORTFOLIO_RULES_VERSION, AllocationPolicy, Experiment, GrpoSettings, write_experiment

NOW = datetime(2025, 1, 10, 3, tzinfo=UTC)
PORTFOLIOS = {
    "top": PortfolioChoice(strategy="cost_aware_top_equal", parameters={"slots": 3}),
    "low_volatility": PortfolioChoice(strategy="low_volatility", parameters={"slots": 3}),
    "market_wide": PortfolioChoice(strategy="market_wide"),
}


# 포트폴리오의 수와 결정의 수가 상관없는 시험은 둘만, 10거래일마다 정해 굴릴 것을 줄인다.
SMALL = {"portfolios": {name: PORTFOLIOS[name] for name in ("top", "market_wide")}, "rebalance_days": 10}


def _setting(rule: str = "equal_weight", **values: object) -> AllocationSetting:
    return AllocationSetting(**({"rule": rule, "portfolios": PORTFOLIOS} | values))


@pytest.fixture(scope="module")
def base_run(tmp_path_factory: pytest.TempPathFactory, data_dir: Path, research: ResearchSettings, plain_experiment: Experiment) -> tuple[Path, Attempt]:
    """운용 시도가 얹힐 실험 하나를 돌린 기록. 읽기만 하고, 시험은 base로 복사본을 받는다.

    @doc: knowledge/semantic/design/Experiments.md#8-테스트
    """
    folder = tmp_path_factory.mktemp("base") / "journal"
    attempt = ExperimentRunner(
        journal=ExperimentJournal(folder), settings=research,
        load_data=functools.partial(StoredDailyMarketData, data_dir, end=date(2025, 1, 10)), clock=lambda: NOW,
    ).run(Proposal(experiment=plain_experiment, reason="기준", proposed_by="user"))  # fmt: skip
    assert attempt.status is AttemptStatus.SUCCEEDED, attempt.error
    return folder, attempt


@pytest.fixture
def base(base_run: tuple[Path, Attempt], tmp_path: Path) -> Attempt:
    """tmp_path/journal에 복사한 실험 시도 1.

    @doc: knowledge/semantic/design/Experiments.md#8-테스트
    """
    folder, attempt = base_run
    shutil.copytree(folder, tmp_path / "journal")
    return attempt


# 두 구간, 두 바퀴의 작은 GRPO 학습. grpo_run과 이것을 끊어 가며 돌리는 시험이 함께 쓴다.
GRPO_VALUES = {
    "group_size": "2", "rounds": "2", "learning_rate": "0.01", "episode_days": "10", "validation_days": "5",
    "validation_starts": "2", "folds": "2",
}  # fmt: skip


@pytest.fixture(scope="module")
def grpo_run(
    base_run: tuple[Path, Attempt], data_dir: Path, research: ResearchSettings,
    stay_here: Callable[[pytest.MonkeyPatch], None], tmp_path_factory: pytest.TempPathFactory,
) -> Path:  # fmt: skip
    """한 번에 끝까지 돌린 GRPO 운용 시도 하나의 기록. 읽기만 하고, 더 적는 시험은 복사본을 쓴다.

    @doc: knowledge/semantic/design/Experiments.md#8-테스트
    """
    folder = tmp_path_factory.mktemp("grpo") / "allocations"
    with pytest.MonkeyPatch.context() as patch:
        stay_here(patch)
        attempt = ExperimentRunner(
            journal=ExperimentJournal(base_run[0]), settings=research,
            load_data=functools.partial(StoredDailyMarketData, data_dir, end=date(2025, 1, 10)), clock=lambda: NOW,
            allocations=ExperimentJournal(folder),
        ).allocate(
            base_run[1].number, _setting("grpo", values=GRPO_VALUES, seed=5, **SMALL), reason="GRPO", proposed_by="user"
        )  # fmt: skip
    assert attempt.status is AttemptStatus.SUCCEEDED, attempt.error
    return folder


@pytest.fixture
def make(data_dir: Path, settings: ResearchSettings, tmp_path: Path, in_process: None) -> Callable:
    """임시 실험 기록과 운용 시도 기록을 쓰는 실행기를 만드는 함수.

    @doc: knowledge/semantic/design/Experiments.md#8-테스트
    """

    def build(*, allocations: bool = True) -> ExperimentRunner:
        return ExperimentRunner(
            journal=ExperimentJournal(tmp_path / "journal"),
            settings=settings,
            load_data=functools.partial(StoredDailyMarketData, data_dir, end=date(2025, 1, 10)),
            clock=lambda: NOW,
            allocations=ExperimentJournal(tmp_path / "allocations") if allocations else None,
        )

    return build


def test_setting_file_and_id(tmp_path: Path) -> None:
    """설정 파일을 쓰고 읽으며, 씨앗은 ID에 들지 않고 그 밖의 값은 든다. 틀린 설정은 ValueError다.

    @doc: knowledge/semantic/design/Experiments.md#55-운용-시도
    """
    setting = _setting("inverse_volatility", values={"cash_share": "0.10"}, seed=7)
    assert setting.values == {"cash_share": "0.1"}
    path = tmp_path / "setting.json"
    path.write_text(json.dumps(setting.to_document()), encoding="utf-8")
    assert read_setting(path) == setting
    assert replace(setting, seed=None).id == setting.id
    assert _setting("inverse_volatility", values={"cash_share": "0.1"}).id == setting.id
    for other in (
        replace(setting, rebalance_days=10),
        replace(setting, values={"cash_share": "0.2"}),
        replace(setting, rule="equal_weight"),
        replace(setting, portfolios={"top": PORTFOLIOS["top"]}),
    ):
        assert other.id != setting.id
    assert setting.build_rule().name == "inverse_volatility"
    trial = AllocationTrial(number=1, experiment_id="a" * 64, setting=setting)
    assert trial.id == AllocationTrial(number=2, experiment_id="a" * 64, setting=replace(setting, seed=1)).id
    assert trial.id != AllocationTrial(number=1, experiment_id="b" * 64, setting=setting).id
    document = setting.to_document()
    for broken, message in (
        (document | {"extra": 1}, "keys"),
        (document | {"format_version": 2}, "version"),
        (document | {"rule": "kelly"}, "rule"),
        (document | {"values": {"group": "16"}}, "no values"),
        (document | {"values": {"cash_share": "1"}}, "cash_share"),
        (document | {"values": {"cash_share": 0.1}}, "decimal string"),
        (document | {"rebalance_days": 0}, "rebalance_days"),
        (document | {"risk_aversion": -1}, "risk_aversion"),
        (document | {"seed": "7"}, "seed"),
        (document | {"portfolios": {}}, "portfolios"),
        (document | {"portfolios": {"top": {}}}, "portfolio choice"),
    ):
        with pytest.raises(ValueError, match=message):
            AllocationSetting.from_document(broken)
    path.write_text("{", encoding="utf-8")
    with pytest.raises(ValueError, match="not JSON"):
        read_setting(path)


def test_the_policy_id_is_the_same_for_the_same_meaning() -> None:
    """이름표, 차례, 적은 법, 씨앗은 policy_id를 바꾸지 않고, 뜻이 다른 설정은 바꾼다. 설정의 ID는 전과 같이 저마다 다르다.

    @doc: knowledge/semantic/design/Experiments.md#561-3층-운용-정책으로-정하기
    """
    one, two = PortfolioChoice(strategy="cost_aware_top_equal"), PortfolioChoice(strategy="low_volatility")
    spelled = PortfolioChoice(strategy="cost_aware_top_equal", parameters={"slots": 20}, settings=dict(one.build(1).settings))
    setting = AllocationSetting(rule="grpo", portfolios={"a": one, "b": two}, seed=1)
    same = (
        replace(setting, portfolios={"x": one, "y": two}),
        replace(setting, portfolios={"a": two, "b": one}),
        replace(setting, portfolios={"a": spelled, "b": two}),
        replace(setting, values={"group_size": "16.0"}),
        replace(setting, seed=2),
        replace(setting, seed=None),
    )
    assert spelled != one and {item.policy_id for item in same} == {setting.policy_id}
    # 시도를 가리는 ID는 그대로다: 이름표와 적은 법이 다르면 다르다.
    assert len({setting.id, *(item.id for item in same[:3])}) == 4
    others = (
        replace(setting, portfolios={"a": one}),
        replace(setting, portfolios={"a": one, "b": two, "c": two}),
        replace(setting, portfolios={"a": one, "b": PortfolioChoice(strategy="low_volatility", parameters={"slots": 7})}),
        replace(setting, values={"group_size": "8"}),
        replace(setting, rebalance_days=6),
        replace(setting, settings_days=21),
        replace(setting, risk_aversion=3.0),
        replace(setting, rule="equal_weight", values={}),
    )
    assert len({setting.policy_id, *(item.policy_id for item in others)}) == len(others) + 1
    # premium_per_day는 B3의 값이라, 다른 기준값이면 있어도 같은 설정이다.
    premium = {"premium_per_day": "0.0005"}
    assert replace(setting, values=premium).policy_id == setting.policy_id
    b3 = replace(setting, values={"baseline": "B3"})
    assert replace(setting, values={"baseline": "B3"} | premium).policy_id != b3.policy_id != setting.policy_id
    # 판 1의 값. 셈의 방법이나 전략의 기본값이 바뀌면 드러난다.
    assert setting.policy_id == "b7d83dba734a64227d875e28ce9a7c0d8516978069c10301d7cba715b4f62d98"


def test_grpo_setting_values_and_id() -> None:
    """grpo는 GRPO의 값을 기본값과 함께 받아 ID에 넣고, 씨앗은 넣지 않으며, 틀린 값은 ValueError다.

    @doc: knowledge/semantic/design/Experiments.md#55-운용-시도
    """
    setting = _setting("grpo", values={"group_size": "8.0", "learning_rate": "0.00030"}, seed=1)
    assert setting.values["group_size"] == "8" and setting.values["learning_rate"] == "0.0003"
    assert setting.values["rounds"] == "50" and setting.values["choose_settings"] == "false"
    assert setting.training_counts() == {
        "rounds": 50, "episode_days": 120, "validation_days": 60, "validation_starts": 5, "patience": 10,
        "folds": 3,
    }  # fmt: skip
    found = setting.grpo_settings()
    assert (found.group_size, found.clip, found.kl, found.entropy, found.steps, found.hidden) == (
        8, 0.2, 0.02, 0.01, 4, 32,
    )  # fmt: skip
    assert setting.rounds == 50 and not found.choose_settings
    assert replace(setting, seed=None).id == setting.id
    for name, value in (
        ("group_size", "16"), ("clip", "0.3"), ("kl", "0.01"), ("entropy", "0"), ("steps", "2"),
        ("learning_rate", "0.001"), ("hidden", "16"), ("rounds", "10"), ("choose_settings", "true"),
        ("episode_days", "60"), ("validation_days", "40"), ("validation_starts", "3"), ("patience", "5"),
        ("folds", "4"),
    ):  # fmt: skip
        assert replace(setting, values={**setting.values, name: value}).id != setting.id
    with pytest.raises(ValueError, match="trained"):
        setting.build_rule()
    with pytest.raises(ValueError, match="no GRPO"):
        _setting().grpo_settings()
    for broken in (
        {"group_size": "1.5"}, {"group_size": "1"}, {"clip": "1"}, {"rounds": "0"}, {"folds": "0"},
        {"episode_days": "2.5"}, {"validation_starts": "0"}, {"patience": "-1"}, {"validation_days": "0"},
        {"choose_settings": "yes"}, {"cash_share": "0"},
    ):  # fmt: skip
        with pytest.raises(ValueError):
            _setting("grpo", values=broken)


def test_both_rules_run_and_are_counted_apart(
    make: Callable, base: Attempt, tmp_path: Path, data_dir: Path
) -> None:
    """규칙 둘로 포트폴리오 셋을 함께 굴리고, 운용 시도 기록에 실험과 따로 센다. 같은 설정은 다시 세지 않는다.

    @doc: knowledge/semantic/design/Experiments.md#55-운용-시도
    """
    journal = ExperimentJournal(tmp_path / "journal")
    allocations = ExperimentJournal(tmp_path / "allocations")
    found = []
    for rule in ("equal_weight", "inverse_volatility"):
        attempt = make().allocate(base.number, _setting(rule), reason="단순 규칙", proposed_by="user")
        assert attempt.status is AttemptStatus.SUCCEEDED, attempt.error
        found.append(attempt)
    assert [attempt.number for attempt in found] == [1, 2]
    assert allocations.count() == 2 and journal.count() == 1
    first = found[0]
    assert first.is_allocation_trial and not first.is_portfolio_trial and first.is_calibrated is None
    assert first.parent == base.experiment_id
    assert first.experiment["setting"] == _setting().to_document()
    assert first.experiment_id == AllocationTrial(
        number=base.number, experiment_id=base.experiment_id, setting=_setting()
    ).id
    result = first.result["allocation"]
    assert first.result["comparison"] is None and first.result["folds"] == []
    assert result["rule"] == "equal_weight" and result["decision_count"] >= 2
    assert result["start"] == base.result["whole"]["start"]
    assert set(result["weights"]) == set(PORTFOLIOS)
    assert set(result["market"]) == {"index_volatility", "trend", "average_correlation"}
    assert result["reward"]["mean"] is not None and set(result["portfolios"]) == set(PORTFOLIOS)
    assert result["fills"] is None and base.result["comparison"]["fills"] is None
    lines = allocations.read_lines(first.number)
    assert len(lines) == result["day_count"] and lines[0]["decided"]
    _check_index_excess(result, lines, data_dir)
    assert found[1].result["allocation"]["weights"] != result["weights"]
    # 씨앗만 다른 설정은 같은 시도이고 다시 세지 않는다.
    again = make().allocate(base.number, replace(_setting(), seed=3), reason="다시", proposed_by="user")
    assert again.number == 1 and allocations.count() == 2
    # 쓸 수 없는 시도나 기록 폴더가 없는 실행기는 세지 않는다.
    with pytest.raises(ValueError, match="no attempt"):
        make().allocate(9, _setting(), reason="없음", proposed_by="user")
    with pytest.raises(ValueError, match="allocation journal"):
        make(allocations=False).allocate(base.number, _setting(), reason="없음", proposed_by="user")
    sized = AllocationSetting(
        rule="equal_weight",
        portfolios={"size": PortfolioChoice(strategy="forecast_size", parameters={"slots": 3, "cap": "0.5"})},
    )
    with pytest.raises(ValueError, match="calibrated"):
        make().allocate(base.number, sized, reason="맞추지 않은 예측", proposed_by="user")
    assert allocations.count() == 2 and journal.count() == 1


@pytest.mark.usefixtures("in_process")
def test_fill_seeds_reach_the_experiment_and_the_allocation_trial(
    experiment: Callable, tmp_path: Path, settings: ResearchSettings, data_dir: Path
) -> None:
    """연구 설정의 체결 모델이 실험의 백테스트와 운용 시도에 닿고, 씨앗마다의 값과 평균을 낸다.

    @doc: knowledge/semantic/design/Experiments.md#55-운용-시도
    """
    drawn = replace(settings, fill_model="triangular", fill_seeds=2)
    runner = ExperimentRunner(
        journal=ExperimentJournal(tmp_path / "journal"),
        settings=drawn,
        load_data=functools.partial(StoredDailyMarketData, data_dir, end=date(2025, 1, 10)),
        clock=lambda: NOW,
        allocations=ExperimentJournal(tmp_path / "allocations"),
    )
    base = runner.run(Proposal(experiment=experiment(), reason="기준", proposed_by="user"))
    assert base.status is AttemptStatus.SUCCEEDED, base.error
    for name in ("comparison", "whole"):
        period = base.result[name]
        fills = period["fills"]
        assert fills["kind"] == "triangular" and fills["seeds"] == [0, 1]
        assert period["adjusted_sharpe"] == fills["adjusted_sharpe"]["mean"]
        assert len(fills["adjusted_sharpe"]["values"]) == 2
        assert period["total_return"] == fills["total_return"]["values"][0]
    attempt = runner.allocate(base.number, _setting(), reason="체결 씨앗", proposed_by="user")
    assert attempt.status is AttemptStatus.SUCCEEDED, attempt.error
    result = attempt.result["allocation"]
    assert result["fills"]["seeds"] == [0, 1]
    assert result["reward"]["mean"] == result["fills"]["reward"]["mean"]
    assert result["net_return"]["mean"] == result["fills"]["net_return"]["mean"]


def _check_index_excess(result: dict, lines: list, data_dir: Path) -> None:
    """저장된 지수와의 차이가, 저장된 줄과 지수의 종가로 따로 셈한 평균과 같고 오차가 있다."""
    data = StoredDailyMarketData(data_dir, end=date(2025, 1, 10))
    days = list(data.trading_days())
    found = []
    for line in lines:
        place = days.index(date.fromisoformat(line["day"]))
        found.append(line["daily_return"] - float(data.index_close(days[place]) / data.index_close(days[place - 1]) - 1))
    assert result["index_excess"]["mean"] == pytest.approx(sum(found) / len(found))
    assert result["index_excess"]["error"] > 0


def test_index_excess_averages_the_fill_seeds_by_day() -> None:
    """앞 거래일부터의 지수 수익률을 뺀다. 체결 씨앗이 여럿이면 날마다 평균한 뒤 잰다. 씨앗끼리 지워지는 흔들림은 오차에 남지 않는다.

    @doc: knowledge/semantic/design/Experiments.md#55-운용-시도
    """
    days = [date(2024, 1, 1) + timedelta(days=n) for n in range(31)]
    closes = {day: Decimal(100 + n * n % 7) for n, day in enumerate(days)}
    data = SimpleNamespace(trading_days=lambda: tuple(days), index_close=closes.__getitem__)

    def lines(sign: int) -> list[AccountLine]:
        return [
            AccountLine(
                day=day, equity=Decimal(1), risk_free=0.5, reward=9.0, cost=Decimal(0), cost_before_netting=Decimal(0),
                saved_cost=Decimal(0), weights={}, cash_weight=Decimal(1), decided=False,
                daily_return=float(closes[day] / closes[before] - 1) + 0.001 + sign * 0.01 * (n % 3),
            )
            for n, (before, day) in enumerate(zip(days[:30], days[1:31], strict=True))
        ]  # fmt: skip

    both = measure_index_excess([lines(1), lines(-1)], data, block_days=5)
    assert both["mean"] == pytest.approx(0.001) and both["error"] == pytest.approx(0, abs=1e-12)


def test_index_excess_error_uses_the_blocks_of_the_trial() -> None:
    """오차는 시도의 결정 주기(10거래일)로 묶어 잰다. 5일로 묶은 값과 다르다.

    @doc: knowledge/semantic/design/Experiments.md#55-운용-시도
    """
    days = [date(2024, 1, 1) + timedelta(days=n) for n in range(44)]
    closes = {day: Decimal(100 + n * n % 7) for n, day in enumerate(days)}
    data = SimpleNamespace(trading_days=lambda: tuple(days), index_close=closes.__getitem__)
    own = [0.01 * (n * n % 11) for n in range(43)]
    lines = [
        AccountLine(
            day=day, equity=Decimal(1), daily_return=value, risk_free=0.0, reward=9.0, cost=Decimal(0),
            cost_before_netting=Decimal(0), saved_cost=Decimal(0), weights={}, cash_weight=Decimal(1), decided=False,
        )
        for day, value in zip(days[1:], own, strict=True)
    ]  # fmt: skip
    excess = [
        value - float(closes[day] / closes[before] - 1)
        for value, before, day in zip(own, days[:-1], days[1:], strict=True)
    ]

    def error(size: int) -> float:
        # 앞에서 남는 날을 버리고 size일씩 묶은 평균들의 표준오차.
        count = len(excess) // size
        rest = excess[len(excess) - count * size :]
        return statistics.stdev(statistics.fmean(rest[i * size : (i + 1) * size]) for i in range(count)) / math.sqrt(count)

    found = measure_index_excess([lines], data, block_days=10)
    assert found["mean"] == pytest.approx(statistics.fmean(excess))
    assert found["error"] == pytest.approx(error(10))
    assert error(5) != pytest.approx(error(10), rel=0.05)


def test_deflate_has_three_cases() -> None:
    """평균이 0 이하면 그대로, 깎은 값이 양수면 그 값, 양수 평균이 0 이하로 깎이면 0이다.

    @doc: knowledge/semantic/design/Experiments.md#55-운용-시도
    """
    assert deflate(0.01, 0.002, 10) == pytest.approx(0.01 - 0.002 * math.sqrt(2 * math.log(10)))
    assert deflate(0.001, 0.002, 10) == 0
    assert deflate(-0.001, 0.002, 10) == -0.001
    assert deflate(0.01, 0.002, 1) == 0.01
    assert deflate(0.01, None, 3) is None and deflate(None, 0.1, 3) is None


def test_command(
    experiment: Callable,
    settings: ResearchSettings,
    data_dir: Path,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """allocate가 시도와 운용 시도 수, 깎은 평균을 출력하고 allocations가 목록을 보인다. 틀린 파일은 2다.

    @doc: knowledge/semantic/design/Experiments.md#6-명령줄
    """
    write_experiment(experiment(), tmp_path / "experiment.json")
    settings_path = tmp_path / "settings.json"
    settings_path.write_text(settings.to_json(), encoding="utf-8")
    setting_path = tmp_path / "setting.json"
    setting_path.write_text(json.dumps(_setting().to_document()), encoding="utf-8")
    common = ["--journal-dir", str(tmp_path / "journal"), "--settings", str(settings_path)]
    attempt = [*common, "--data-dir", str(data_dir), "--reason", "명령"]
    assert main(["run", str(tmp_path / "experiment.json"), *attempt]) == 0
    capsys.readouterr()
    assert main(["allocate", "1", str(setting_path), *attempt]) == 0
    printed = json.loads(capsys.readouterr().out)
    assert printed["number"] == 1 and printed["allocation_count"] == 1
    reward = printed["deflated"]["reward"]
    assert reward["deflated"] == deflate(reward["mean"], reward["error"], 1)
    assert (tmp_path / "allocations" / "000001" / "lines.jsonl").exists()
    assert main(["allocations", *common]) == 0
    listed = json.loads(capsys.readouterr().out)
    assert listed["allocation_count"] == 1
    assert listed["attempts"][0]["rule"] == "equal_weight"
    setting_path.write_text("{}", encoding="utf-8")
    assert main(["allocate", "1", str(setting_path), *attempt]) == 2
    assert main(["allocate", "5", str(tmp_path / "missing.json"), *attempt]) == 2


@pytest.mark.skipif(importlib.util.find_spec("torch") is None, reason="PyTorch is not installed")
def test_grpo_trains_saves_and_resumes(
    make: Callable, base: Attempt, grpo_run: Path, tmp_path: Path, settings: ResearchSettings, data_dir: Path
) -> None:
    """GRPO 운용 시도는 워크포워드 구간마다 앞의 날로 배우고 골라 바퀴마다 진행과 정책을 남기고, 시험 구간을
    최선 정책과 기준들로 굴려 이은 결과를 내며, 멈춘 시도는 다시 세지 않고 구간의 마지막 바퀴에서 이어 간다.

    @doc: knowledge/semantic/design/Experiments.md#55-운용-시도
    """
    shutil.copytree(grpo_run, tmp_path / "allocations")
    allocations = ExperimentJournal(tmp_path / "allocations")
    values = GRPO_VALUES
    first = allocations.read(1)
    result = first.result["allocation"]
    training = result["training"]
    assert result["rule"] == "grpo" and training["seed"] == 5 and training["fold_count"] == 2
    assert training["gap_days"] == 20 and training["validation_days"] == 5
    days = [day.isoformat() for day in StoredDailyMarketData(data_dir, end=date(2025, 1, 10)).trading_days()]
    folds = result["folds"]
    assert [item["number"] for item in folds] == [1, 2]
    for item in folds:
        assert item["training"]["start"] == base.result["whole"]["start"]
        # 학습 마지막 날 < 검증 < 시험 첫날이고, 그 사이를 20거래일 띄운다.
        assert days.index(item["validation"]["start"]) - days.index(item["training"]["end"]) == 21
        assert days.index(item["test"]["start"]) - days.index(item["validation"]["end"]) == 21
        assert item["round_count"] == 2 and item["resumed_at"] is None and item["best_round"]["is_best"]
        assert set(item["rewards"]) == {"grpo", "initial_policy", "equal_weight", "inverse_volatility"}
        place = tmp_path / "allocations" / "000001" / "folds" / str(item["number"])
        assert [found.number for found in read_rounds(place)] == [1, 2]
        files = {"policy.json", "weights.safetensors"}
        assert {path.name for path in (place / "policy").iterdir()} == files
        assert {path.name for path in (place / "latest").iterdir()} == files | {"training.safetensors"}
        assert item["optimizer_restarted_at"] is None
    assert days.index(folds[1]["test"]["start"]) == days.index(folds[0]["test"]["end"]) + 1
    assert result["start"] == folds[0]["test"]["start"] and result["end"] == folds[1]["test"]["end"]
    assert set(result["baselines"]) == {"initial_policy", "equal_weight", "inverse_volatility"}
    assert all(item["reward"]["mean"] is not None for item in result["baselines"].values())
    # 에이전트의 보기가 읽는 칸(EngineAgents.md 18.11).
    assert [(item["start"], item["end"]) for item in result["walk_forward"]] == [
        (item["test"]["start"], item["test"]["end"]) for item in folds
    ]
    equal = [item["rewards"]["grpo"]["reward"]["mean"] - item["rewards"]["equal_weight"]["reward"]["mean"] for item in folds]
    assert [item["excess_vs_equal"] for item in result["walk_forward"]] == pytest.approx(equal)
    rule = result["excess_rule"]
    assert result["mean_excess"] == pytest.approx(
        result["reward"]["mean"] - result["baselines"][rule]["reward"]["mean"]
    )
    assert result["excess_error"] > 0 and result["seed_spread"] is None
    assert result["rounds_done"] == 4 and result["stopped_early"] is False and result["proposed_by"] == "user"
    assert 0 <= result["exploration"]["entropy_end"] <= 1 and result["exploration"]["closed"] is False
    assert result["exploration"]["width_ratio"] == pytest.approx(1, abs=0.2)
    lines = allocations.read_lines(first.number)
    assert len(lines) == result["day_count"] == 40 and lines[0]["day"] == result["start"]
    _check_index_excess(result, lines, data_dir)
    assert result["metrics"] is None and folds[0]["metrics"] and set(folds[0]["portfolios"]) == set(SMALL["portfolios"])
    folder = tmp_path / "allocations" / "000001" / "folds" / "1"

    def stop(number: int) -> Path:
        """구간 1의 바퀴 하나를 마치고 멈춘 시도의 폴더를 만든다."""
        place = allocations.work_folder(number) / "folds" / "1"
        place.mkdir(parents=True)
        (place / "rounds.jsonl").write_text(
            (folder / "rounds.jsonl").read_text(encoding="utf-8").splitlines()[0] + "\n", encoding="utf-8"
        )
        for name in ("policy", "latest"):
            shutil.copytree(folder / name, place / name)
        # 학습 상태를 적기 전의 시도다.
        (place / "latest" / "training.safetensors").unlink()
        return place

    longer = _setting("grpo", values=values | {"rounds": "3"}, seed=5, **SMALL)
    trial = AllocationTrial(number=base.number, experiment_id=base.experiment_id, setting=longer)
    # 앞 판(규칙의 판 1)으로 멈춘 시도는 ID가 달라 이어 가지 않는다(E783).
    older = allocations.begin(
        Proposal(
            experiment=replace(trial, rules_version=1), reason="옛 판", proposed_by="user",
            parent=base.experiment_id,
        ),
        settings,
        NOW,
    )  # fmt: skip
    stop(older)
    stopped = allocations.begin(
        Proposal(experiment=trial, reason="멈춘 학습", proposed_by="user", parent=base.experiment_id),
        settings,
        NOW,
    )
    # 첫 바퀴 앞에서 멈췄어도 제안의 씨앗을 지킨다.
    with pytest.raises(ValueError, match="seed 5"):
        make().allocate(base.number, replace(longer, seed=6), reason="다른 씨앗", proposed_by="user")
    work = stop(stopped)
    # 씨앗은 ID에 들지 않아 같은 시도로 찾아지지만, 다른 씨앗으로는 이어 가지 않고 기록도 그대로 둔다.
    with pytest.raises(ValueError, match="seed 5"):
        make().allocate(base.number, replace(longer, seed=6), reason="다른 씨앗", proposed_by="user")
    assert allocations.read(stopped).status is AttemptStatus.UNFINISHED and allocations.count() == 3
    assert [item.number for item in read_rounds(work)] == [1]
    resumed = make().allocate(base.number, longer, reason="이어 감", proposed_by="user")
    assert resumed.status is AttemptStatus.SUCCEEDED, resumed.error
    assert resumed.number == stopped and resumed.reason == "멈춘 학습"
    assert allocations.count() == 3
    assert allocations.read(older).status is AttemptStatus.UNFINISHED
    assert resumed.experiment["rules_version"] == PORTFOLIO_RULES_VERSION
    folds = resumed.result["allocation"]["folds"]
    assert folds[0]["resumed_at"] == 2 and folds[0]["round_count"] == 3
    # 옛 시도에는 Adam의 상태가 없어 새로 시작했다고 적는다.
    assert folds[0]["optimizer_restarted_at"] == 2 and folds[1]["optimizer_restarted_at"] is None
    assert folds[1]["resumed_at"] is None
    assert [item.number for item in read_rounds(work)] == [1, 2, 3]
    # 첫 구간의 학습 구간이 모자라면 무엇이 모자란지 적고 실패한다.
    short = make().allocate(
        base.number, _setting("grpo", values=values | {"validation_days": "500"}), reason="짧음",
        proposed_by="user",
    )  # fmt: skip
    assert short.status is AttemptStatus.FAILED and "fold 1: the training period" in short.error


@pytest.mark.skipif(importlib.util.find_spec("torch") is None, reason="PyTorch is not installed")
def test_grpo_pauses_between_rounds_and_ends_the_same(
    experiment: Callable, tmp_path: Path, settings: ResearchSettings, data_dir: Path,
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch, stay_here: Callable[[pytest.MonkeyPatch], None],
) -> None:  # fmt: skip
    """--stop-at이면 바퀴 사이에서 멈춰 3으로 끝나고, 같은 명령이 이어 가 시도 하나로 끝난다.

    @doc: knowledge/semantic/design/Experiments.md#55-운용-시도
    """
    write_experiment(experiment(), tmp_path / "experiment.json")
    values = {
        "group_size": "2", "rounds": "1", "episode_days": "10", "validation_days": "5", "validation_starts": "1",
        "folds": "1",
    }  # fmt: skip
    (tmp_path / "settings.json").write_text(settings.to_json(), encoding="utf-8")
    (tmp_path / "setting.json").write_text(json.dumps(_setting("grpo", values=values, **SMALL).to_document()), encoding="utf-8")
    common = [
        "--journal-dir", str(tmp_path / "journal"), "--settings", str(tmp_path / "settings.json"),
        "--data-dir", str(data_dir), "--reason", "멈춤", "--proposed-by", "agent.trade",
    ]  # fmt: skip
    monkeypatch.delenv("ROBOFRAMEWORK_TRADE_GATE_DIR", raising=False)
    # 준비인 실험만 이 프로세스에서 돌린다. 운용 시도의 명령은 진짜 새 프로세스다.
    with monkeypatch.context() as patch:
        stay_here(patch)
        assert main(["run", str(tmp_path / "experiment.json"), *common]) == 0
    capsys.readouterr()
    command = ["allocate", "1", str(tmp_path / "setting.json"), *common]
    allocations = ExperimentJournal(tmp_path / "allocations")
    # S64의 표시가 없으면 배우지 않고 시도로 세지 않는다. 배우지 않는 규칙은 막지 않는다.
    assert main(command) == 2
    assert "S64" in capsys.readouterr().err and allocations.count() == 0
    layer = {"passed": True, "evidence": "x"}
    (tmp_path / "trade_gate.json").write_text(json.dumps({
        "format": "roboframework.trade-gate", "format_version": 1, "layer1": layer, "layer2": layer,
        "checked_at": "2026-01-01T00:00:00+09:00",
    }))  # fmt: skip
    command += ["--trade-gate-dir", str(tmp_path)]
    # 창이 이미 닫혔으면 바퀴를 시작하지 않는다.
    assert main([*command, "--stop-at", "2020-01-01T00:00:00+09:00"]) == 3
    assert json.loads(capsys.readouterr().out)["status"] == "unfinished"
    place = tmp_path / "allocations" / "000001" / "folds"
    assert read_rounds(place / "1") == ()
    # 시각이 넉넉하면 멈추지 않는다. 앞서 멈춘 시도를 이어 가 시도는 하나다.
    assert main([*command, "--stop-at", "2999-01-01T00:00:00+09:00"]) == 0
    found = json.loads(capsys.readouterr().out)
    assert found["number"] == 1 and allocations.count() == 1
    assert allocations.read(1).result["allocation"]["rounds_done"] == 1
    assert allocations.read(1).result["allocation"]["proposed_by"] == "agent.trade"
    with pytest.raises(SystemExit) as stopped:
        main([*command, "--stop-at", "2999-01-01T00:00:00"])
    assert stopped.value.code == 2


@pytest.mark.skipif(importlib.util.find_spec("torch") is None, reason="PyTorch is not installed")
def test_grpo_pause_keeps_every_finished_round(
    make: Callable, base: Attempt, grpo_run: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    """다음 바퀴나 시험의 어림이 시각을 넘으면 그 앞에서 멈추며, 몇 번을 끊어도 한 번에 돌린 것과 같다.

    @doc: knowledge/semantic/design/Experiments.md#55-운용-시도
    """
    # make가 이 프로세스에서 돌리므로, 지금 시각을 바퀴마다 정한다.
    now = datetime(2030, 1, 1, tzinfo=UTC)

    class Clock(datetime):
        """멈춘 시계."""

        @classmethod
        def now(cls, tz: object = None) -> datetime:
            return now

    monkeypatch.setattr("roboframework.experiments.grpo.datetime", Clock)
    allocations = ExperimentJournal(tmp_path / "allocations")
    place = tmp_path / "allocations" / "000001" / "folds"
    setting = _setting("grpo", values=GRPO_VALUES, seed=5, **SMALL)
    played: list[int] = []
    plain = grpo.run_allocation
    monkeypatch.setattr(grpo, "run_allocation", lambda **options: played.append(1) or plain(**options))

    def count(fold: int) -> tuple[int, int]:
        tests = place / str(fold) / "tests"
        return len(read_rounds(place / str(fold))), len(list(tests.iterdir())) if tests.is_dir() else 0

    seen = []
    # 다음 걸음이 1마이크로초 안에 끝날 수는 없으므로 부를 때마다 바퀴나 시험 하나씩 나아간다.
    while not seen or seen[-1][0] is AttemptStatus.UNFINISHED:
        attempt = make().allocate(
            base.number, setting, reason="멈춤", proposed_by="user", stop_at=now + timedelta(microseconds=1)
        )
        seen.append((attempt.status, count(1), count(2)))
        assert len(seen) < 20
    unfinished = AttemptStatus.UNFINISHED
    assert seen == [
        *[(unfinished, item, (0, 0)) for item in ((1, 0), (2, 0), (2, 1), (2, 2), (2, 3), (2, 4))],
        *[(unfinished, (2, 4), item) for item in ((1, 0), (2, 0), (2, 1), (2, 2), (2, 3))],
        (AttemptStatus.SUCCEEDED, (2, 4), (2, 4)),
    ]
    # 끝난 시험은 다시 굴리지 않았다: 구간 둘 × 규칙 넷.
    assert len(played) == 8
    assert allocations.count() == 1

    # 멈추지 않고 한 번에 돌린 것과 정책은 바이트까지, 결과는 걸린 시간과 이은 바퀴만 빼고 같다.
    whole = ExperimentJournal(grpo_run).read(1)
    assert whole.experiment_id == allocations.read(1).experiment_id
    for fold in ("1", "2"):
        for name in ("policy/weights.safetensors", "latest/weights.safetensors"):
            other = grpo_run / "000001" / "folds" / fold / name
            assert (place / fold / name).read_bytes() == other.read_bytes()

    def plain_result(result: object) -> object:
        if isinstance(result, dict):
            return {key: plain_result(value) for key, value in result.items() if key not in ("seconds", "resumed_at")}
        return [plain_result(item) for item in result] if isinstance(result, list) else result

    assert plain_result(allocations.read(1).result) == plain_result(whole.result)
    assert allocations.read_lines(1) == ExperimentJournal(grpo_run).read_lines(1)


@pytest.mark.skipif(importlib.util.find_spec("torch") is None, reason="PyTorch is not installed")
def test_a_round_cut_while_saving_is_completed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """학습 상태를 쓴 뒤 나머지를 쓰다가 죽으면, 이을 때 그 바퀴를 다시 배우지 않고 마저 쓴다.

    @doc: knowledge/semantic/design/Experiments.md#55-운용-시도
    """
    settings = GrpoSettings(group_size=2)
    policy = AllocationPolicy(settings, seed=3)

    def turn(number: int) -> TrainingRound:
        return TrainingRound(
            number=number, seed=3, start=date(2024, 1, 2), end=date(2024, 2, 2), portfolios=("a", "b"),
            decision_count=1, loss=0.1, kl=0.0, entropy=0.0, clipped_share=0.0, reward=0.0, rule_reward=0.0,
            path_reward=0.0, validation_reward=0.0, validation_error=0.0, is_best=True, seconds=1.5,
        )  # fmt: skip

    grpo._save(tmp_path, [turn(1)], policy, is_best=True)
    before = (tmp_path / "rounds.jsonl").read_bytes()
    second = AllocationPolicy(settings, seed=4)
    write = grpo.write_atomically
    calls: list[Path] = []

    def die(path: Path, writer: Callable) -> None:
        calls.append(path)
        if len(calls) > 1:
            raise KeyboardInterrupt
        write(path, writer)

    with monkeypatch.context() as patch:
        patch.setattr(grpo, "write_atomically", die)
        with pytest.raises(KeyboardInterrupt):
            grpo._save(tmp_path, [turn(1), turn(2)], second, is_best=True)
    assert (tmp_path / "rounds.jsonl").read_bytes() == before
    resumed, history, restarted_at = grpo._resume(tmp_path, settings, 3)
    assert [item.number for item in history] == [1, 2] and restarted_at is None
    assert resumed.to_files() == second.to_files()
    assert [item.number for item in read_rounds(tmp_path)] == [1, 2]
    for name in ("policy", "latest"):
        assert (tmp_path / name / "weights.safetensors").read_bytes() == second.to_files()["weights.safetensors"]


@pytest.mark.skipif(importlib.util.find_spec("torch") is None, reason="PyTorch is not installed")
def test_the_adam_state_keeps_the_names_of_the_old_files(tmp_path: Path) -> None:
    """상태 파일은 models의 training_state로 쓰고 읽는다. 앞서 최적화기를 바로 읽어 쓴 파일과 텐서의 묶음이 같다.

    @doc: knowledge/semantic/design/Experiments.md#55-운용-시도
    """
    import torch
    from safetensors.torch import load_file, save_file

    settings = GrpoSettings(group_size=2)
    policy = AllocationPolicy(settings, seed=3)
    # 배운 정책의 Adam 상태를 손으로 넣는다. 옛 코드가 쓴 이름(adam.<번호>.<칸>)이다.
    tensors = {
        f"adam.{number}.{part}": torch.tensor(2.0) if part == "step" else torch.full_like(value.detach().cpu(), 0.25)
        for number, value in enumerate(policy._parameters.values())
        for part in ("step", "exp_avg", "exp_avg_sq")
    }
    policy.load_training_state(tensors)
    last = TrainingRound(
        number=1, seed=3, start=date(2024, 1, 2), end=date(2024, 2, 2), portfolios=("a", "b"),
        decision_count=1, loss=0.1, kl=0.0, entropy=0.0, clipped_share=0.0, reward=0.0, rule_reward=0.0,
        path_reward=0.0, validation_reward=0.0, validation_error=0.0, is_best=True, seconds=1.5,
    )  # fmt: skip
    path = tmp_path / "training.safetensors"
    grpo._write_state(path, policy, last, None)
    written = load_file(path)
    old = {
        f"adam.{number}.{part}": value.detach().cpu()
        for number, values in policy._optimizer.state_dict()["state"].items()
        for part, value in values.items()
    }
    kept = {name: value for name, value in written.items() if name.startswith("adam.")}
    assert kept.keys() == old.keys() == tensors.keys()
    assert all(torch.equal(kept[name], old[name]) for name in old)
    resumed, found, restarted_at = grpo._read_state(path, settings)
    assert found == last and restarted_at is None and resumed.to_files() == policy.to_files()
    state = resumed.training_state()
    assert state.keys() == kept.keys() and all(torch.equal(state[name], kept[name]) for name in kept)

    # 칸이 빠진 파일은 까닭과 함께 거절한다.
    from safetensors import safe_open

    with safe_open(path, framework="pt") as opened:
        metadata = opened.metadata()
    written.pop("adam.0.exp_avg")
    save_file(written, path, metadata=metadata)
    with pytest.raises(ValueError, match="cannot read the training state"):
        grpo._read_state(path, settings)


def test_only_the_table_has_its_proposer_in_the_id(
    make: Callable, base: Attempt, tmp_path: Path
) -> None:
    """숨긴 표의 시도만 낸 쪽이 ID에 들어, 같은 설정이라도 서로의 결과를 바로 받지 않는다.

    @doc: knowledge/semantic/design/Experiments.md#55-운용-시도
    """
    trial = AllocationTrial(number=1, experiment_id="a" * 64, setting=_setting(), rules_version=4)
    # 앞의 시도의 ID는 바이트까지 그대로다.
    expected = json.dumps(
        {"format": "roboframework.allocation-trial", "predictions": "a" * 64, "rules_version": 4,
         "setting": _setting().id},
        ensure_ascii=False, sort_keys=True, separators=(",", ":"),
    )  # fmt: skip
    assert trial.id == hashlib.sha256(expected.encode()).hexdigest()
    assert "proposed_by" not in trial.to_document()
    table = replace(trial, is_table=True)
    assert table.id != trial.id and table.to_document()["proposed_by"] == "table"

    found = [
        make().allocate(base.number, _setting(), reason="같은 설정", proposed_by=name).number
        for name in ("table", "agent.trade", "user", "table")
    ]
    assert found == [1, 2, 2, 1]
    assert ExperimentJournal(tmp_path / "allocations").count() == 2


@pytest.mark.usefixtures("in_process")
@pytest.mark.skipif(importlib.util.find_spec("torch") is None, reason="PyTorch is not installed")
def test_grpo_tests_every_fill_seed(
    experiment: Callable, tmp_path: Path, settings: ResearchSettings, data_dir: Path
) -> None:
    """체결 씨앗이 여럿이면 GRPO 운용 시도는 시험을 씨앗마다 굴려 이은 값과 기준을 씨앗의 평균으로 낸다.
    포트폴리오 셋을 모두 굴린다(다른 GRPO 시험은 둘만 굴린다).

    @doc: knowledge/semantic/design/Experiments.md#55-운용-시도
    """
    runner = ExperimentRunner(
        journal=ExperimentJournal(tmp_path / "journal"),
        settings=replace(settings, fill_model="uniform", fill_seeds=2),
        load_data=functools.partial(StoredDailyMarketData, data_dir, end=date(2025, 1, 10)),
        clock=lambda: NOW,
        allocations=ExperimentJournal(tmp_path / "allocations"),
    )
    base = runner.run(Proposal(experiment=experiment(), reason="기준", proposed_by="user"))
    assert base.status is AttemptStatus.SUCCEEDED, base.error
    values = {
        "group_size": "2", "rounds": "1", "episode_days": "10", "validation_days": "5", "validation_starts": "1",
        "folds": "1", "state_version": "2", "equity_low": "7000000", "equity_high": "30000000",
    }  # fmt: skip
    setting = _setting("grpo", values=values, rebalance_days=10)
    attempt = runner.allocate(base.number, setting, reason="GRPO", proposed_by="user")
    assert attempt.status is AttemptStatus.SUCCEEDED, attempt.error
    result = attempt.result["allocation"]
    # 계좌 크기의 범위는 배운 정책에 남고, 그 정책으로 시험까지 간다.
    (saved,) = (tmp_path / "allocations").rglob("policy/policy.json")
    assert json.loads(saved.read_text(encoding="utf-8"))["settings"]["starting_equity"] == [7_000_000, 30_000_000]
    (fold,) = result["folds"]
    assert len(PORTFOLIOS) == 3
    assert set(fold["portfolios"]) == set(result["weights"]) == set(PORTFOLIOS)
    assert result["fills"]["kind"] == "uniform" and result["fills"]["seeds"] == [0, 1]
    assert result["reward"]["mean"] == result["fills"]["reward"]["mean"]
    assert set(result["baselines"]) == {"initial_policy", "equal_weight", "inverse_volatility"}
    assert all("fills" not in item for item in result["baselines"].values())


def test_rules_version_is_in_the_trial_ids(
    make: Callable, base: Attempt, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """2층 규칙의 판이 전략 시도와 운용 시도의 ID에 들고 기록에 적힌다. 판이 없는 옛 기록은 판 1로
    읽고 그대로 보이며, 같은 설정을 다시 부르면 새 시도가 생긴다.

    @doc: knowledge/semantic/design/Experiments.md#55-운용-시도
    """
    setting = _setting()
    now = AllocationTrial(number=1, experiment_id="a" * 64, setting=setting)
    old = replace(now, rules_version=1)
    assert now.rules_version == PORTFOLIO_RULES_VERSION == 2
    assert now.id != old.id and now.to_document()["rules_version"] == 2
    # 판 1은 판이 생기기 전과 같은 식으로 ID를 계산한다.
    before = {"format": "roboframework.allocation-trial", "predictions": "a" * 64, "setting": setting.id}
    assert old.id == hashlib.sha256(
        json.dumps(before, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()
    choice = PORTFOLIOS["top"]
    strategy = PortfolioTrial(number=1, experiment_id="a" * 64, choice=choice)
    assert strategy.id != replace(strategy, rules_version=1).id
    assert strategy.to_document()["rules_version"] == PORTFOLIO_RULES_VERSION
    assert rules_version_of({"format": "roboframework.portfolio-trial"}) == 1
    assert rules_version_of(strategy.to_document()) == 2
    for wrong in (0, "2", True):
        with pytest.raises(ValueError):
            replace(strategy, rules_version=wrong)

    # 옛 운용 시도: 판이 없는 기록을 만들고, 같은 설정으로 다시 부른다.
    first = make().allocate(base.number, setting, reason="옛 판", proposed_by="user")
    proposal_path = tmp_path / "allocations" / "000001" / "proposal.json"
    proposal = json.loads(proposal_path.read_text(encoding="utf-8"))
    del proposal["experiment"]["rules_version"]
    proposal["experiment_id"] = replace(now, number=base.number, experiment_id=base.experiment_id, rules_version=1).id
    proposal_path.write_text(json.dumps(proposal), encoding="utf-8")
    allocations = ExperimentJournal(tmp_path / "allocations")
    assert view_allocation(allocations.read(first.number), 1)["rules_version"] == 1
    again = make().allocate(base.number, setting, reason="새 판", proposed_by="user")
    assert again.number == 2 and allocations.count() == 2
    settings_path = tmp_path / "settings.json"
    settings_path.write_text(make()._settings.to_json(), encoding="utf-8")
    common = ["--journal-dir", str(tmp_path / "journal"), "--settings", str(settings_path)]
    assert main(["allocations", *common]) == 0
    listed = json.loads(capsys.readouterr().out)["attempts"]
    assert [item["rules_version"] for item in listed] == [1, 2]
