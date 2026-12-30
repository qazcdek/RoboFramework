"""그날 목표를 3층 운용 정책으로 정하기: 정책 고르기, 거부, 합, 다시 계산, 결정 시점, 정책 바꾸기, 명령.

@doc: knowledge/semantic/design/Experiments.md#8-테스트
"""

import functools
import importlib.util
import json
import shutil
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest

from roboframework.backtest import (
    PastMarketData,
    ResearchSettings,
    StoredDailyMarketData,
    run_allocation,
    run_benchmark,
)
from roboframework.backtest import strategy_comparison, validation
from roboframework.backtest.predictions import PredictedDay
from roboframework.experiments import live_allocation, targets
from roboframework.experiments import (
    AllocationSetting,
    AllocationTrial,
    ExperimentJournal,
    PortfolioChoice,
    Proposal,
)
from roboframework.experiments.cli import _stored_quotes, main
from roboframework.experiments.exploration import PortfolioLine
from roboframework.experiments.exploration_slot import AccountDaysBook, ExplorationBook, ExplorationSlot, QueuedPortfolio
from roboframework.experiments.live_allocation import (
    PolicyUnusable,
    allocation_parts,
    load_policy,
    policy_fingerprint,
)
from roboframework.experiments.runner import make_allocation_specs
from roboframework.experiments.targets import (
    RefusalReason,
    TargetsBook,
    TargetsRefused,
    choose_policy,
    make_daily_targets,
)
from roboframework.market import Currency
from roboframework.models import MarketWideStrategy

pytestmark = pytest.mark.skipif(importlib.util.find_spec("torch") is None, reason="PyTorch is not installed")

DAYS = [date(2024, 1, 2) + timedelta(days=offset) for offset in range(280)]


class _EveryDay:
    """시험 시세처럼 날마다 장이 열리는 달력."""

    def previous_trading_day(self, day: date) -> date:
        return day - timedelta(days=1)
STARTED = datetime(2024, 8, 15, 3, tzinfo=UTC)
ROLL = date(2024, 8, 1)
HOLDOUT_END = date(2024, 7, 31)
PORTFOLIOS = {
    "top": PortfolioChoice(strategy="cost_aware_top_equal", parameters={"slots": 3}),
    "low_volatility": PortfolioChoice(strategy="low_volatility", parameters={"slots": 3}),
    "market_wide": PortfolioChoice(strategy="market_wide"),
}
# 굴리기의 첫 결정은 8월 5일(첫날 8월 1일 + 예측 기간 5일 - 1)이고 5일마다 정한다.
REBALANCE_ORDER = date(2024, 8, 31)
BETWEEN_ORDER = date(2024, 9, 2)


def _setting(hidden: int = 8, seed: int | None = None) -> AllocationSetting:
    return AllocationSetting(rule="grpo", portfolios=PORTFOLIOS, values={"hidden": str(hidden)}, seed=seed)


@dataclass
class World:
    """시도 기록, 운용 시도 기록, 목표 폴더와 그날 목표를 만드는 함수.

    @doc: knowledge/semantic/design/Experiments.md#8-테스트
    """

    journal: ExperimentJournal
    allocations: ExperimentJournal
    settings: ResearchSettings
    data_dir: Path
    folder: Path
    attempt: int

    def trial(self, setting: AllocationSetting, *, policy_seed: int = 0, policy_hidden: int | None = None,
              learned_to: date = date(2024, 7, 20), learned_on: int | None = None) -> int:  # fmt: skip
        """정책을 학습한 것처럼 저장한 성공한 GRPO 운용 시도를 적는다."""
        from roboframework.models.allocation_policy import (
            AllocationPolicy,
            GrpoSettings,
        )

        source = self.journal.read(learned_on or self.attempt)
        trial = AllocationTrial(number=source.number, experiment_id=source.experiment_id, setting=setting)
        number = self.allocations.begin(
            Proposal(experiment=trial, reason="test", proposed_by="test"), self.settings, STARTED
        )
        grpo = setting.grpo_settings()
        if policy_hidden is not None:
            grpo = GrpoSettings(hidden=policy_hidden)
        place = self.allocations.work_folder(number) / "folds" / "2" / "policy"
        place.mkdir(parents=True)
        for name, content in AllocationPolicy(grpo, seed=policy_seed).to_files().items():
            (place / name).write_bytes(content)
        self.allocations.finish(
            number,
            finished_at=STARTED,
            seconds=1.0,
            result={
                "comparison": None, "whole": None, "folds": [],
                "allocation": {"rule": setting.rule, "folds": [{"number": 1}, {
                    "number": 2, "training": {"end": "2024-06-30"}, "validation": {"end": learned_to.isoformat()},
                }]},
            },
        )
        return number

    def make(self, day: date, allocation: int | None, *, book: str = "targets", **changes: object) -> dict:
        arguments = {
            "journal": self.journal,
            "settings": self.settings,
            "book": TargetsBook(self.folder / book),
            "day": day,
            "load_data": functools.partial(_stored_quotes, self.data_dir),
            "index_days": lambda _: DAYS,
            "clock": lambda: STARTED,
            # 시험 시세는 날마다 있다.
            "calendar": _EveryDay(),
        }
        if allocation is not None:
            arguments |= {
                "allocations": self.allocations,
                "allocation": allocation,
                "roll_start": ROLL,
                "retrain_days": 10,
                "models_dir": self.folder / "models",
            }
        return make_daily_targets(**(arguments | changes))


@pytest.fixture
def world(
    tmp_path: Path, settings: ResearchSettings, experiment: Callable, data_dir: Path, in_process: None
) -> World:
    """순위 1위의 예측 시도 하나와 빈 운용 시도 기록.

    @doc: knowledge/semantic/design/Experiments.md#8-테스트
    """
    journal = ExperimentJournal(tmp_path / "journal")
    number = journal.begin(Proposal(experiment=experiment(), reason="test", proposed_by="test"), settings, STARTED)
    journal.finish(
        number,
        finished_at=STARTED,
        seconds=1.0,
        result={
            "comparison": {"adjusted_sharpe": 0.5},
            "folds": [],
            "split": {"holdout_end": HOLDOUT_END.isoformat()},
        },
    )
    return World(
        journal=journal,
        allocations=ExperimentJournal(tmp_path / "allocations"),
        settings=settings,
        data_dir=data_dir,
        folder=tmp_path,
        attempt=number,
    )


def _total(part: dict) -> Decimal:
    return sum((Decimal(item["weight"]) for item in part["weights"]), Decimal(0)) + Decimal(part["cash"])


class TestChoosePolicy:
    """choose_policy와 정책 읽기: 마지막 구간의 정책과 지문, 없거나 깨지거나 다른 정책의 거부.

    @doc: knowledge/semantic/design/Experiments.md#561-3층-운용-정책으로-정하기
    """

    def test_the_last_fold_and_its_fingerprint(self, world: World) -> None:
        number = world.trial(_setting())
        chosen = choose_policy(world.allocations, number)
        assert (chosen.trial, chosen.fold, chosen.setting) == (number, 2, _setting())
        assert set(chosen.files) == {"policy.json", "weights.safetensors"}
        assert chosen.fingerprint == policy_fingerprint(chosen.files)
        assert chosen.learned_on == {
            "attempt": world.attempt,
            "experiment_id": world.journal.read(world.attempt).experiment_id,
            "settings_id": world.settings.id,
        }
        assert load_policy(chosen.files, chosen.setting).name == "grpo"
        changed = dict(chosen.files) | {"policy.json": chosen.files["policy.json"] + b" "}
        assert policy_fingerprint(changed) != chosen.fingerprint

    def test_missing_or_unusable_policies_are_refused(self, world: World) -> None:
        def refused(number: int) -> RefusalReason:
            with pytest.raises(TargetsRefused) as caught:
                choose_policy(world.allocations, number)
            return caught.value.reason

        assert refused(1) is RefusalReason.NO_POLICY
        plain = AllocationSetting(rule="equal_weight", portfolios=PORTFOLIOS)
        trial = AllocationTrial(number=world.attempt, experiment_id="0" * 64, setting=plain)
        simple = world.allocations.begin(Proposal(experiment=trial, reason="t", proposed_by="t"), world.settings, STARTED)
        world.allocations.finish(simple, finished_at=STARTED, seconds=1.0, result={"comparison": None, "folds": [], "allocation": {"folds": []}})
        assert refused(simple) is RefusalReason.NO_POLICY
        failed = world.allocations.begin(
            Proposal(experiment=AllocationTrial(number=world.attempt, experiment_id="0" * 64, setting=_setting()),
                     reason="t", proposed_by="t"),
            world.settings, STARTED,
        )  # fmt: skip
        world.allocations.finish(failed, finished_at=STARTED, seconds=1.0, error="ValueError: x")
        assert refused(failed) is RefusalReason.NO_POLICY
        missing = world.trial(_setting())
        (world.allocations.finished_folder(missing) / "folds" / "2" / "policy" / "weights.safetensors").unlink()
        assert refused(missing) is RefusalReason.NO_POLICY
        good = choose_policy(world.allocations, world.trial(_setting()))
        with pytest.raises(PolicyUnusable, match="cannot be read"):
            load_policy(dict(good.files) | {"weights.safetensors": b"broken"}, good.setting)
        other = choose_policy(world.allocations, world.trial(_setting(), policy_hidden=4))
        with pytest.raises(PolicyUnusable, match="other settings"):
            load_policy(other.files, other.setting)

    def test_a_broken_policy_refuses_the_targets(self, world: World) -> None:
        number = world.trial(_setting())
        (world.allocations.finished_folder(number) / "folds" / "2" / "policy" / "weights.safetensors").write_bytes(b"x")
        with pytest.raises(TargetsRefused) as caught:
            world.make(BETWEEN_ORDER, number)
        assert caught.value.reason is RefusalReason.NO_POLICY
        assert not (world.folder / "targets").exists()


class TestTargetsFromPolicy:
    """make_daily_targets에 운용 시도 번호를 주면 그 정책으로 포트폴리오의 비중과 현금을 정한다.

    @doc: knowledge/semantic/design/Experiments.md#561-3층-운용-정책으로-정하기
    """

    def test_the_file_sums_to_one_and_is_the_same_when_made_again(self, world: World) -> None:
        number = world.trial(_setting())
        document = world.make(BETWEEN_ORDER, number)
        assert (document["format"], document["format_version"]) == ("roboframework.daily-targets", 1)
        assert document["close_day"] == "2024-09-01" and document["attempt"] == world.attempt
        assert _total(document["target"]) == 1
        assert all(Decimal(item["weight"]) > 0 for item in document["target"]["weights"])
        found = document["allocation"]
        assert (found["trial"], found["rule"], found["fold"]) == (number, "grpo", 2)
        assert found["fingerprint"] == choose_policy(world.allocations, number).fingerprint
        assert found["learned_on"]["attempt"] == world.attempt
        assert found["roll_start"] == "2024-08-01" and found["first_decision_day"] == "2024-08-05"
        assert found["rebalances_today"] is False and found["last_rebalance_day"] == "2024-08-30"
        assert set(found["weights"]) == set(PORTFOLIOS) == set(found["policy_weights"])
        assert sum(Decimal(value) for value in found["weights"].values()) + Decimal(found["cash"]) == 1
        assert sum(Decimal(value) for value in found["policy_weights"].values()) + Decimal(found["policy_cash"]) == 1
        assert found["trial_count"] == 1 and isinstance(found["missing_inputs"], list)
        assert not any(key in json.dumps(found) for key in ("equity", "reward", "return"))
        # 몫이 둘(5일 예측, 적어도 2몫이면 5몫)이고 포트폴리오마다 적는다.
        assert {item["portfolio"] for item in document["tranches"]} == set(PORTFOLIOS)
        assert all(_total(item) == 1 for item in document["tranches"])
        assert sorted(document["predictions"]["days"]) == [f"2024-08-{day}" for day in range(28, 32)] + ["2024-09-01"]
        # 같은 날 다시 부르면 파일을 그대로 돌려주고, 파일을 치우고 다시 만들어도 같다.
        assert world.make(BETWEEN_ORDER, number) == document
        assert world.make(BETWEEN_ORDER, number, book="again") == document
        shutil.rmtree(world.folder / "models")
        assert world.make(BETWEEN_ORDER, number, book="fresh") == document
        with pytest.raises(ValueError, match="allocation attempt"):
            world.make(BETWEEN_ORDER, number + 1)

    def test_a_rebalance_day_uses_the_policy_of_that_day(self, world: World) -> None:
        number = world.trial(_setting())
        document = world.make(REBALANCE_ORDER, number)
        found = document["allocation"]
        assert document["close_day"] == "2024-08-30"
        assert found["rebalances_today"] is True and found["last_rebalance_day"] == "2024-08-30"
        assert found["weights"] == found["policy_weights"] and found["cash"] == found["policy_cash"]
        assert found["backtest_trades"] is True
        between = world.make(BETWEEN_ORDER, number)["allocation"]
        # 사이의 날에는 정책의 결정이 그대로이고 비중만 움직인다.
        assert between["policy_weights"] == found["policy_weights"]

    def test_another_policy_is_used_when_swapped(self, world: World) -> None:
        first = world.make(REBALANCE_ORDER, world.trial(_setting(), policy_seed=1))
        second = world.make(REBALANCE_ORDER, world.trial(_setting(), policy_seed=2), book="swapped")
        assert first["allocation"]["fingerprint"] != second["allocation"]["fingerprint"]
        assert first["allocation"]["policy_weights"] != second["allocation"]["policy_weights"]

    def test_inputs_that_cannot_be_made_are_refused(self, world: World) -> None:
        number = world.trial(_setting())
        with pytest.raises(TargetsRefused) as inside:
            world.make(BETWEEN_ORDER, number, roll_start=HOLDOUT_END)
        assert inside.value.reason is RefusalReason.NO_INPUTS
        with pytest.raises(TargetsRefused) as early:
            world.make(date(2024, 8, 5), number)
        assert early.value.reason is RefusalReason.NO_INPUTS
        assert not (world.folder / "targets").exists()

    def test_without_a_number_the_targets_are_as_before(self, world: World) -> None:
        world.trial(_setting())
        plain = world.make(BETWEEN_ORDER, None)
        with_journal = world.make(BETWEEN_ORDER, None, book="journal", allocations=world.allocations)
        assert plain == with_journal and "allocation" not in plain
        assert len(plain["tranches"]) == 5 and "portfolio" not in plain["tranches"][0]

    def test_paper_holdings_change_only_the_close_day_forecast_decision(
        self, world: World, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """확장한 기준일 점수는 목표에 쓰고, 과거 기록과 기존 목표 파일은 보존한다.

        @doc: knowledge/semantic/design/Experiments.md#567-모의-보유-종목의-추가-예측
        """
        close = BETWEEN_ORDER - timedelta(days=1)
        data = StoredDailyMarketData(world.data_dir, end=close + timedelta(days=1))
        base, review, strong, weak = sorted(data.quotes(close), key=lambda item: item.symbol)[:4]
        source = world.folder / "paper_holdings.json"
        known = sorted(item.symbol for item in (review, strong, weak))
        source.write_text(json.dumps({
            "version": 1, "account": "paper", "as_of": "2024-09-01T16:00:00+09:00", "stocks": known,
        }))
        expanded_days = []

        def forecasts(model, past, days, *, held_by_day=None):
            if held_by_day:
                assert tuple(days) == (past.last_day,) == (close,)
                assert set(held_by_day[close]) == {review, strong, weak}
                expanded_days.extend(days)
                return {close: PredictedDay(predictions={base: 0.02, strong: 0.6, weak: -0.8}, risk_free=0.0)}
            return {
                day: PredictedDay(predictions={base: 0.1, **({review: 0.25} if day < close else {})}, risk_free=0.0)
                for day in days
            }

        outcomes = []
        calculate = targets.allocation_parts

        def capture(**arguments):
            found = calculate(**arguments)
            outcomes.append(found)
            return found

        monkeypatch.setattr(validation, "predict_days", forecasts)
        monkeypatch.setattr(targets, "allocation_parts", capture)
        number = world.trial(_setting())
        old = world.make(BETWEEN_ORDER, number, account="paper")
        options = {"account": "paper", "paper_holdings_file": source, "apply_paper_holdings": True}
        with pytest.raises(ValueError, match="different paper holdings mode"):
            world.make(BETWEEN_ORDER, number, **options)
        new = world.make(BETWEEN_ORDER, number, book="held", **options)
        before, after = outcomes
        assert expanded_days == [close]
        assert old["format_version"] == 1 and new["format_version"] == 2
        assert new["holdings_review"] == {"known": known, "review": [review.symbol]}
        assert old["predictions"] == new["predictions"]
        assert before.day.lines == after.day.lines
        assert tuple(item for item in before.day.decisions if item.day < close) == tuple(
            item for item in after.day.decisions if item.day < close
        )
        assert after.day.portfolio_targets["low_volatility"] == before.day.portfolio_targets["low_volatility"]
        assert after.day.portfolio_targets["market_wide"] == before.day.portfolio_targets["market_wide"]
        assert strong in after.day.portfolio_targets["top"].weights
        assert strong not in before.day.target.weights and strong in after.day.target.weights
        assert weak not in after.day.target.weights
        assert review in after.day.target.weights
        assert {review.symbol, weak.symbol}.isdisjoint(item["symbol"] for item in new["target"]["weights"])
        assert _total(new["target"]) == 1
        assert Decimal(new["target"]["cash"]) >= after.day.target.cash[Currency.KRW] + after.day.target.weights[review]
        source.unlink()
        assert world.make(BETWEEN_ORDER, number, book="held", **options) == new
        with pytest.raises(ValueError, match="different paper holdings mode"):
            world.make(BETWEEN_ORDER, number, book="held", account="paper")

    def test_missing_stale_and_empty_paper_holdings_are_distinct(self, world: World) -> None:
        """모의 보유 파일이 없거나 오래되거나 깨지면 거절하고, 확인한 빈 목록은 허용한다.

        @doc: knowledge/semantic/design/Experiments.md#567-모의-보유-종목의-추가-예측
        """
        source = world.folder / "paper_holdings.json"
        number = world.trial(_setting())
        options = {"account": "paper", "paper_holdings_file": source, "apply_paper_holdings": True}
        for content, status in (
            (None, "unavailable"),
            ("{}", "invalid"),
            ('{"version": 1, "account": "paper", "as_of": "2024-08-30T16:00:00+09:00", "stocks": []}', "stale"),
        ):
            if content is not None:
                source.write_text(content)
            with pytest.raises(TargetsRefused, match=status) as caught:
                world.make(BETWEEN_ORDER, number, **options)
            assert caught.value.reason is RefusalReason.NO_INPUTS
            assert not (world.folder / "targets").exists()
        source.write_text('{"version": 1, "account": "paper", "as_of": "2024-09-01T16:00:00+09:00", "stocks": []}')
        with pytest.raises(TargetsRefused, match="requires a layer 3 allocation"):
            world.make(BETWEEN_ORDER, None, **options)
        with pytest.raises(ValueError, match="explicit paper account"):
            world.make(BETWEEN_ORDER, number, **(options | {"account": None}))
        document = world.make(BETWEEN_ORDER, number, **options)
        assert document["holdings_review"] == {"known": [], "review": []}

    def test_empty_expanded_forecast_cannot_fall_back_to_an_order_goal(
        self, world: World, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """확장 예측의 실패를 기존 목표로 이어서 주문할 수 없다.

        @doc: knowledge/semantic/design/Experiments.md#567-모의-보유-종목의-추가-예측
        """
        source = world.folder / "paper_holdings.json"
        source.write_text('{"version": 1, "account": "paper", "as_of": "2024-09-01T16:00:00+09:00", "stocks": ["0000AB"]}')
        number = world.trial(_setting())
        actual = validation.predict_days

        def no_expansion(model, data, days, *, held_by_day=None):
            if held_by_day:
                return {days[-1]: PredictedDay(predictions={}, risk_free=None)}
            return actual(model, data, days)

        monkeypatch.setattr(validation, "predict_days", no_expansion)
        with pytest.raises(TargetsRefused, match="expanded paper forecast .* is empty") as caught:
            world.make(BETWEEN_ORDER, number, account="paper", paper_holdings_file=source, apply_paper_holdings=True)
        assert caught.value.reason is RefusalReason.NO_INPUTS
        assert not (world.folder / "targets").exists()

    def test_paper_target_folder_preserves_legacy_files_during_enable_and_rollback(self, world: World) -> None:
        """이름 없는 모의 목표 폴더로 새 판을 쓰거나 되돌려도 이전 목표를 보존한다.

        @doc: knowledge/semantic/design/Experiments.md#567-모의-보유-종목의-추가-예측
        """
        source = world.folder / "paper_holdings.json"
        source.write_text('{"version": 1, "account": "paper", "as_of": "2024-09-01T16:00:00+09:00", "stocks": []}')
        book = TargetsBook(world.folder / "targets")
        number = world.trial(_setting())
        legacy = world.make(REBALANCE_ORDER, number)
        legacy_bytes = book.path(REBALANCE_ORDER).read_bytes()
        applied = world.make(BETWEEN_ORDER, number, account="paper", paper_holdings_file=source, apply_paper_holdings=True)
        applied_bytes = book.path(BETWEEN_ORDER).read_bytes()
        rolled_back = world.make(BETWEEN_ORDER + timedelta(days=1), number)
        assert legacy["format_version"] == rolled_back["format_version"] == 1
        assert "account" not in legacy and "account" not in rolled_back
        assert applied["format_version"] == 2 and applied["account"] == "paper"
        assert book.path(REBALANCE_ORDER).read_bytes() == legacy_bytes
        assert book.path(BETWEEN_ORDER).read_bytes() == applied_bytes

        book.write(REBALANCE_ORDER - timedelta(days=1), {**legacy, "account": "live"})
        with pytest.raises(ValueError, match="for the account live, not paper"):
            world.make(BETWEEN_ORDER + timedelta(days=2), number)


class TestSimpleRule:
    """배운 정책 없이 포트폴리오마다 같은 몫을 주는 규칙의 운용 시도로 낸 목표.

    @doc: knowledge/semantic/design/Experiments.md#561-3층-운용-정책으로-정하기
    """

    def _trial(self, world: World, rule: str = "equal_weight", *, error: str | None = None) -> int:
        setting = AllocationSetting(rule=rule, portfolios=PORTFOLIOS)
        trial = AllocationTrial(number=world.attempt, experiment_id="0" * 64, setting=setting)
        number = world.allocations.begin(
            Proposal(experiment=trial, reason="t", proposed_by="t"), world.settings, STARTED
        )
        ended = {"error": error} if error else {"result": {"comparison": None, "folds": [], "allocation": {"folds": []}}}
        world.allocations.finish(number, finished_at=STARTED, seconds=1.0, **ended)
        return number

    def test_every_portfolio_gets_the_same_share(self, world: World) -> None:
        number = self._trial(world)
        document = world.make(REBALANCE_ORDER, number)
        found = document["allocation"]
        assert (found["trial"], found["rule"]) == (number, "equal_weight")
        assert [found[name] for name in ("fold", "fingerprint", "learned_on")] == [None] * 3
        assert found["rule_setting"] == {
            "rule": "equal_weight", "values": {"cash_share": "0"}, "rebalance_days": 5, "settings_days": 20,
            "setting_id": None, "predictions": None,
        }  # fmt: skip
        # 규칙이 비중의 자리를 백만분의 1에서 버리고 남은 것은 현금이다.
        assert found["policy_weights"] == dict.fromkeys(PORTFOLIOS, "0.333333") and found["policy_cash"] == "0.000001"
        assert found["weights"] == found["policy_weights"]
        assert _total(document["target"]) == 1 and document["target"]["weights"]
        # 정책으로 만든 목표와 파일의 모양이 같다.
        learned = world.make(REBALANCE_ORDER, world.trial(_setting()), book="learned")
        assert document.keys() == learned.keys() and found.keys() == learned["allocation"].keys()
        assert document["predictions"] == learned["predictions"]
        assert document["target"] != learned["target"]
        # 계좌의 이름을 주면 그 칸만 는다.
        assert world.make(REBALANCE_ORDER, number, book="named", account="paper") == document | {"account": "paper"}
        with pytest.raises(ValueError, match="made with allocation attempt"):
            world.make(REBALANCE_ORDER, number + 1)

    def test_only_this_rule_is_taken(self, world: World) -> None:
        for number in (self._trial(world, "inverse_volatility"), self._trial(world, error="ValueError: x")):
            with pytest.raises(TargetsRefused) as refused:
                world.make(REBALANCE_ORDER, number)
            assert refused.value.reason is RefusalReason.NO_POLICY
        assert not (world.folder / "targets").exists()


def test_the_decision_is_the_one_of_run_allocation(world: World, settings: ResearchSettings, experiment: Callable) -> None:
    """allocation_parts의 굴리기와 결정이 같은 명세로 다음 날까지 굴린 run_allocation의 것과 같다.

    @doc: knowledge/semantic/design/Experiments.md#561-3층-운용-정책으로-정하기
    @doc: knowledge/semantic/design/Experiments.md#567-모의-보유-종목의-추가-예측
    """
    chosen = choose_policy(world.allocations, world.trial(_setting()))
    close = date(2024, 8, 30)
    data = StoredDailyMarketData(world.data_dir, end=close + timedelta(days=1))
    held = next(iter(data.quotes(close)))
    made = experiment()
    found = allocation_parts(
        data=data, close_day=close, experiment=made, experiment_id=made.id, settings=settings,
        setting=chosen.setting, rule=load_policy(chosen.files, chosen.setting), roll_start=ROLL,
        retrain_days=10, trial_count=1, held_stocks=(held,),
    )  # fmt: skip
    from roboframework.backtest import predict_forward

    forward = predict_forward(data=data, experiment=made, first=ROLL, last=close, retrain_days=10)
    specs = make_allocation_specs(
        chosen.setting, predictions=forward.predictions, horizon_days=5, research=settings,
        is_calibrated=False, experiment_id=made.id, trial_count=1, model_days=dict(forward.model_days), answer_days=5,
    )  # fmt: skip
    start = date(2024, 8, 6)
    later = run_allocation(
        data=PastMarketData(data, close + timedelta(days=1)), portfolios=specs,
        rule=load_policy(chosen.files, chosen.setting), start=start, end=close + timedelta(days=1),
        initial_cash=settings.initial_cash, cost_model=settings.cost_model, costs=settings.trade_costs,
        skip_threshold=settings.skip_threshold, rebalance_days=5, settings_days=20, risk_aversion=2.0,
        benchmark=run_benchmark(PastMarketData(data, close), start, close), keep_history=False,
    )  # fmt: skip
    assert found.day.lines == later.lines[:-1]
    assert [item.decision for item in found.day.decisions] == [item.decision for item in later.decisions]
    assert found.day.decided and later.decisions[-1].day == close
    assert found.held_predictions is not None and set(found.held_predictions.predictions) == {held}
    assert all(found.predictions.on(day) == forward.predictions.on(day) for day in found.predictions.days)


def test_command_and_environment(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """targets 명령은 --allocation이나 ROBOFRAMEWORK_ALLOCATION_TRIAL로 운용 정책을 쓴다.

    @doc: knowledge/semantic/design/Experiments.md#6-명령줄
    """
    number = world.trial(_setting())
    path = world.folder / "settings.json"
    path.write_text(world.settings.to_json(), encoding="utf-8")
    base = [
        "targets", "--journal-dir", str(world.folder / "journal"), "--settings", str(path),
        "--data-dir", str(world.data_dir), "--close", "2024-09-01", "--roll-start", ROLL.isoformat(),
        "--retrain-days", "10",
    ]  # fmt: skip
    # KOSPI 종가의 날은 저장소에서 읽는다(시험 시세는 날마다 있다).
    assert main([*base, "--date", "2024-09-02", "--targets-dir", str(world.folder / "one"), "--allocation", str(number)]) == 0
    # 두 번째는 실제처럼 새 프로세스에서 돌린다. 결과는 같아야 한다.
    monkeypatch.undo()
    monkeypatch.setenv("ROBOFRAMEWORK_ALLOCATION_TRIAL", str(number))
    monkeypatch.setenv("ROBOFRAMEWORK_TARGETS_MODELS_DIR", str(world.folder / "models"))
    assert main([*base, "--date", "2024-09-02", "--targets-dir", str(world.folder / "two")]) == 0
    one = json.loads((world.folder / "one" / "2024-09-02.json").read_text(encoding="utf-8"))
    two = json.loads((world.folder / "two" / "2024-09-02.json").read_text(encoding="utf-8"))
    assert one["allocation"] == two["allocation"] and one["target"] == two["target"]
    assert (world.folder / "models").is_dir()
    source = world.folder / "paper_holdings.json"
    source.write_text('{"version": 1, "account": "paper", "as_of": "2024-09-01T16:00:00+09:00", "stocks": []}')
    apply = ["--apply-paper-holdings", "--paper-holdings-file", str(source), "--account", "paper"]
    output = world.folder / "v2"
    assert main([*base, "--date", "2024-09-02", "--targets-dir", str(output), *apply]) == 0
    v2 = json.loads((output / "2024-09-02.json").read_text(encoding="utf-8"))
    assert v2["format_version"] == 2 and v2["holdings_review"] == {"known": [], "review": []}
    assert v2["target"] == one["target"]
    monkeypatch.setenv("ROBOFRAMEWORK_ALLOCATION_TRIAL", "x")
    assert main([*base, "--date", "2024-09-02", "--targets-dir", str(world.folder / "three")]) == 2
    monkeypatch.setenv("ROBOFRAMEWORK_ALLOCATION_TRIAL", "99")
    assert main([*base, "--date", "2024-09-02", "--targets-dir", str(world.folder / "four")]) == 4


def test_a_candidate_on_trial_gets_its_share(world: World) -> None:
    """탐색 자리의 장부가 있으면 정책의 결정 뒤에 후보의 몫을 자르고 두 계좌의 날을 둔다. 없거나 비면 그대로다.

    @doc: knowledge/semantic/design/Experiments.md#58-탐색-자리
    """
    base = AllocationSetting(rule="grpo", portfolios=PORTFOLIOS, values={"hidden": "8", "state_version": "2"})
    number = world.trial(base)
    book = ExplorationBook(world.allocations.directory)
    plain = world.make(REBALANCE_ORDER, number)
    slot = ExplorationSlot(base=base, running=base)
    book.write(slot)
    # 시험 중인 후보가 없으면 배포된 시도의 답이 그대로다.
    assert world.make(REBALANCE_ORDER, number, book="empty") == plain
    assert AccountDaysBook(world.folder / "empty").read() is None
    line = PortfolioLine(
        passed_on=date(2024, 8, 1), chosen_on=date(2024, 7, 1), review_id="b" * 64, review_version=1, trial_count=3
    )
    new = PortfolioChoice(strategy="low_volatility", parameters={"slots": 5})
    entered_on = date(2024, 8, 20)
    slot = slot.add(
        QueuedPortfolio(name="new", portfolio=new, line=line, queued_on=line.passed_on), entered_on
    ).enter(entered_on, lambda _: 0.1)
    book.write(slot)
    tested = world.make(REBALANCE_ORDER, number, book="tested")
    found = tested["allocation"]
    # 후보가 들어와도 3층의 설정은 운용 시도의 것 그대로다.
    assert found["rule_setting"] == plain["allocation"]["rule_setting"] == {
        "rule": "grpo", "values": dict(base.values), "rebalance_days": 5, "settings_days": 20, "setting_id": base.policy_id,
        "predictions": found["learned_on"]["experiment_id"],
    }  # fmt: skip
    # 그날의 선택과, 후보가 없는 뺀 쪽의 선택. 뺀 쪽은 후보가 들어오기 앞의 목표에 적힌 것과 같다.
    before = plain["allocation"]["choices"]
    assert found["choices"].keys() == found["weights"].keys() == {*PORTFOLIOS, "new"}
    assert found["choices"] == before | {"new": {**new.resolved(), "candidate_id": "b" * 64}}
    assert found["choices_without_trial"] == before == {
        name: {**choice.resolved(), "candidate_id": None} for name, choice in PORTFOLIOS.items()
    }  # fmt: skip
    assert "choices_without_trial" not in plain["allocation"]
    assert found["exploration"] == {
        "trial": "new", "entered_on": "2024-08-20", "days_saved": True, "days_problem": None,
    }  # fmt: skip
    assert Decimal("0.15") <= Decimal(found["policy_weights"]["new"]) <= Decimal("0.25")
    assert _total(tested["target"]) == 1
    # 두 계좌의 날들은 읽기 전용인 운용 시도 폴더가 아니라 목표 폴더에 있다.
    accounts = AccountDaysBook(world.folder / "tested").read()
    assert not (world.allocations.directory / "exploration_days.json").exists()
    assert accounts.trial == "new" and accounts.days[0] == entered_on and accounts.days[-1] == date(2024, 8, 30)
    assert "exploration_days" not in tested
    assert world.allocations.count() == 1
    # 다른 시도의 장부는 쓰지 않는다.
    other = world.trial(_setting())
    with pytest.raises(TargetsRefused) as wrong:
        world.make(REBALANCE_ORDER, other, book="other")
    assert wrong.value.reason is RefusalReason.NO_POLICY


def test_a_daily_single_tranche_chooses_on_the_close_day(
    world: World, settings: ResearchSettings, experiment: Callable, monkeypatch: pytest.MonkeyPatch
) -> None:
    """날마다 몫 하나로 고르는 전략(전략 C)의 고르는 날은 결정하는 날 하나이고, 그날의 예측도 남는다.

    @doc: knowledge/semantic/design/Experiments.md#58-탐색-자리
    """
    # 전략 C는 크기를 맞춘 예측이 필요해, 시험 실험에서는 시장 전체를 몫 하나인 전략으로 여긴다.
    for module in (strategy_comparison, live_allocation):
        monkeypatch.setattr(module, "DAILY_SINGLE_TRANCHE", (MarketWideStrategy,))
    chosen = choose_policy(world.allocations, world.trial(_setting()))
    close, made = date(2024, 8, 30), experiment()
    found = allocation_parts(
        data=StoredDailyMarketData(world.data_dir, end=close), close_day=close, experiment=made,
        experiment_id=made.id, settings=settings, setting=chosen.setting,
        rule=load_policy(chosen.files, chosen.setting), roll_start=ROLL, retrain_days=10, trial_count=1,
    )  # fmt: skip
    assert found.choice_days["market_wide"] == (close,) and len(found.choice_days["top"]) == 5
    assert {name: len(items) for name, items in found.day.tranches.items()} == {
        name: len(days) for name, days in found.choice_days.items()
    }
    assert close in found.predictions.days and found.accounts is None
