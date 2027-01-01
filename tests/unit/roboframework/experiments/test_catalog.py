"""모델 관리 화면이 읽을 자료: 기록 없음, 깨진 기록, 끝나지 않은·실패한 시도, 홀드아웃, 지금 쓰는 모델, 명령.

@doc: knowledge/semantic/design/Experiments.md#8-테스트
"""

import dataclasses
import json
from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest

from roboframework.backtest import (
    HoldoutAttempt,
    HoldoutLedger,
    PerformanceMetrics,
    ResearchSettings,
    split_holdout,
)
from roboframework.experiments import (
    AllocationSetting,
    AllocationTrial,
    ExperimentJournal,
    PortfolioChoice,
    PortfolioTrial,
    Proposal,
)
from roboframework.experiments.catalog import (
    CatalogSources,
    current_models,
    list_attempts,
    show_attempt,
    show_portfolio,
)
from roboframework.experiments.cli import main

STARTED = datetime(2026, 12, 20, 3, tzinfo=UTC)
METRICS = PerformanceMetrics(
    annual_return=0.1, cagr=0.1, sharpe=1.0, information_ratio=0.5, turnover=0.2, fitness=None, max_drawdown=-0.1,
    margin_bps=None, average_holdings=10.0, average_cash_ratio=0.05, max_weight=0.1,
)  # fmt: skip


def _period(sharpe: float) -> dict:
    return {
        "start": "2025-01-02", "end": "2025-12-30", "adjusted_sharpe": sharpe, "choice_count": 48,
        "total_return": 0.12, "gross_return": 0.15, "annual_cost": 0.02, "index_return": 0.08,
        "fills": {"adjusted_sharpe": {"spread": 0.03}},
        "references": {"kospi": {"total_return": 0.08, "metrics": {"sharpe": 0.5}},
                       "equal_weight": {"total_return": 0.1, "metrics": {"sharpe": 0.4}}},
    }  # fmt: skip


def _result(sharpe: float) -> dict:
    return {
        "comparison": _period(sharpe), "whole": _period(sharpe), "split": {"holdout_end": "2026-09-30"},
        "folds": [{
            "training_start": "2023-01-02", "training_end": "2024-06-28", "validation_start": "2024-12-02",
            "validation_end": "2025-12-30", "total_return": 0.1, "index_return": 0.07,
            "validation": {"rank_correlation": 0.03, "error_ratio": 0.98},
        }],
    }  # fmt: skip


class World:
    """시도 기록, 운용 시도 기록, 목표 폴더, 홀드아웃 장부를 tmp_path 아래에 만든다.

    @doc: knowledge/semantic/design/Experiments.md#8-테스트
    """

    def __init__(self, root: Path, settings: ResearchSettings, experiment: Callable) -> None:
        self.root = root
        self.settings = settings
        self.experiment = experiment
        self.journal = ExperimentJournal(root / "journal")
        self.allocations = ExperimentJournal(root / "allocations")

    def sources(self, **changes: object) -> CatalogSources:
        values = {
            "journal": self.root / "journal", "allocations": self.root / "allocations",
            "targets": self.root / "targets", "holdout": self.root / "holdout",
        } | changes  # fmt: skip
        return CatalogSources(**values)  # type: ignore[arg-type]

    def attempt(self, seed: int, *, result: dict | None = None, error: str | None = None, finish: bool = True) -> int:
        number = self.journal.begin(
            Proposal(experiment=self.experiment(training_days=30 + seed), reason=f"시도 {seed}", proposed_by="user"),
            self.settings, STARTED,
        )  # fmt: skip
        if finish:
            self.journal.finish(number, finished_at=STARTED, seconds=1.0, result=result, error=error)
        return number

    def allocation(self, source: int) -> int:
        setting = AllocationSetting(rule="equal_weight", portfolios={"top": PortfolioChoice(strategy="market_wide")})
        trial = AllocationTrial(number=source, experiment_id=self.journal.read(source).experiment_id, setting=setting)
        number = self.allocations.begin(Proposal(experiment=trial, reason="운용", proposed_by="user"), self.settings, STARTED)
        allocation = {
            "rule": "equal_weight", "start": "2025-06-02", "end": "2025-12-30", "day_count": 140,
            "reward": {"mean": 0.0004, "error": 0.0002}, "net_return": {"mean": 0.0005, "error": 0.0003},
            "baselines": {"B_hold": {"reward": {"mean": 0.0001, "error": 0.0001},
                                     "net_return": {"mean": 0.0002, "error": 0.0001}}},
            "folds": [{"number": 1, "test": {"start": "2025-06-02", "end": "2025-09-30"},
                       "rewards": {"grpo": {"reward": {"mean": 0.0003, "error": 0.0002},
                                            "net_return": {"mean": 0.0004, "error": 0.0002}}}}],
        }  # fmt: skip
        self.allocations.finish(
            number, finished_at=STARTED, seconds=1.0,
            result={"comparison": None, "whole": None, "folds": [], "allocation": allocation},
        )  # fmt: skip
        return number

    def holdout(self, experiment_id: str, *, passed: bool | None = None, error: str | None = None,
                measures: dict | None = None) -> None:  # fmt: skip
        days = [date(2024, 1, 1) + timedelta(days=offset) for offset in range(800)]
        attempt = HoldoutAttempt(
            experiment_id=experiment_id, model_name="m", model_version="1",
            split=split_holdout(days, as_of=date(2026, 12, 20), gap_days=35), started_at=STARTED,
        )  # fmt: skip
        ledger = HoldoutLedger(self.root / "holdout", limit=3)
        ledger.begin(attempt)
        if passed is not None:
            ledger.finish(dataclasses.replace(attempt, passed=passed, metrics=METRICS, measures=measures))
        elif error is not None:
            ledger.finish(dataclasses.replace(attempt, error=error))

    def targets(self, day: str, document: dict) -> None:
        (self.root / "targets").mkdir(exist_ok=True)
        (self.root / "targets" / f"{day}.json").write_text(json.dumps(document), encoding="utf-8")


@pytest.fixture
def world(tmp_path: Path, settings: ResearchSettings, experiment: Callable) -> World:
    """빈 기록들.

    @doc: knowledge/semantic/design/Experiments.md#8-테스트
    """
    return World(tmp_path, settings, experiment)


class TestCatalog:
    """목록과 자세한 내용: 기록 없음, 깨진 기록, 끝나지 않은·실패한 시도, 숫자의 기간·비용·지수, 시도 횟수, 홀드아웃.

    @doc: knowledge/semantic/design/Experiments.md#57-모델-관리-화면이-읽을-자료
    """

    def test_no_records(self, world: World) -> None:
        assert list_attempts(world.sources()) == {"kind": "prediction", "attempt_count": 0, "broken_count": 0, "attempts": []}
        assert list_attempts(world.sources(), kind="allocation")["attempts"] == []
        with pytest.raises(ValueError, match="no prediction attempt"):
            show_attempt(world.sources(), 1)
        current = current_models(world.sources())
        assert current["prediction"] is None and "no targets file" in current["reason"]

    def test_broken_unfinished_failed_and_good(self, world: World) -> None:
        good = world.attempt(1, result=_result(0.9))
        failed = world.attempt(2, error="ValueError: 실패")
        unfinished = world.attempt(3, finish=False)
        broken = world.attempt(4, result=_result(0.1))
        (world.root / "journal" / f"{broken:06d}" / "result.json").write_text("{", encoding="utf-8")
        (world.root / "journal" / "000009").mkdir()
        found = list_attempts(world.sources())
        assert (found["attempt_count"], found["broken_count"]) == (5, 2)
        entries = {item["number"]: item for item in found["attempts"]}
        assert entries[broken]["status"] == "broken" and "result.json" in entries[broken]["error"]
        assert entries[9]["status"] == "broken"
        assert entries[failed]["status"] == "failed" and entries[failed]["error"] == "ValueError: 실패"
        assert entries[failed]["validation"] is None
        assert entries[unfinished]["status"] == "unfinished" and entries[unfinished]["finished_at"] is None
        item = entries[good]
        assert item["kind"] == "experiment" and item["reason"] == "시도 1" and item["created_at"] == STARTED.isoformat()
        assert set(item["model"]) == {"architecture", "target", "features", "calibrated"}
        validation = item["validation"]
        assert (validation["adjusted_sharpe"], validation["sample_count"], validation["spread"]) == (0.9, 48, 0.03)
        # 수익률은 늘 기간, 비용을 뺐는지, 견준 지수와 함께 싣는다.
        assert validation["total_return"] == {
            "value": 0.12, "start": "2025-01-02", "end": "2025-12-30", "after_costs": True,
            "benchmark": {"name": "KOSPI", "value": 0.08},
        }  # fmt: skip
        assert validation["gross_return"]["after_costs"] is False
        detail = show_attempt(world.sources(), good)
        assert detail["experiment"]["architecture"]["name"] == item["model"]["architecture"]
        assert detail["folds"][0]["total_return"]["benchmark"]["value"] == 0.07
        assert detail["folds"][0]["rank_correlation"] == 0.03
        kospi, basket = detail["references"]["kospi"], detail["references"]["equal_weight"]
        # 견줄 기준의 수익률도 기간, 비용, 지수와 함께 싣는다. 지수에는 비용이 없다.
        assert kospi["total_return"] == {
            "value": 0.08, "start": "2025-01-02", "end": "2025-12-30", "after_costs": False,
            "benchmark": {"name": "KOSPI", "value": 0.08},
        }  # fmt: skip
        assert basket["after_costs"] is True and basket["metrics"] == {"sharpe": 0.4}
        assert basket["total_return"]["start"] == "2025-01-02"
        testing = detail["multiple_testing"]
        assert testing["trial_count"] == 5 and testing["broken_count"] == 2
        assert testing["chance_threshold"] is not None and testing["passes"] == (0.9 > testing["chance_threshold"])
        assert show_attempt(world.sources(), broken)["status"] == "broken"

    def test_holdout_only_shows_what_the_user_evaluated(self, world: World) -> None:
        evaluated = world.attempt(1, result=_result(0.9))
        never = world.attempt(2, result=_result(0.5))
        running = world.attempt(3, result=_result(0.4))
        world.holdout(world.journal.read(evaluated).experiment_id, passed=True)
        world.holdout(world.journal.read(running).experiment_id)
        holdout = show_attempt(world.sources(), evaluated)["holdout"]
        assert holdout["seen"] is True and holdout["incomplete_count"] == 0
        first = holdout["evaluated"][0]
        assert first["passed"] is True and first["metrics"]["sharpe"] == 1.0
        # 홀드아웃 성적에도 기간, 비용, 견준 지수(없다는 까닭)를 붙인다.
        assert (first["start"], first["end"]) == (first["start"][:10], first["end"][:10]) and first["start"] < first["end"]
        assert first["after_costs"] is True and first["benchmark"]["name"] == "KOSPI"
        assert first["benchmark"]["value"] is None and "information_ratio" in first["benchmark"]["why"]
        assert show_attempt(world.sources(), never)["holdout"] == {
            "seen": False, "evaluated": [], "incomplete_count": 0, "ledger_broken_count": 0,
        }  # fmt: skip
        # 끝나지 않은 평가는 본 것으로 치지만 성적은 내지 않는다.
        unfinished = show_attempt(world.sources(), running)["holdout"]
        assert unfinished["seen"] is True and unfinished["evaluated"] == [] and unfinished["incomplete_count"] == 1
        assert show_attempt(world.sources(holdout=None), evaluated)["holdout"]["seen"] is None
        # 1층의 잠근 시험은 본 것으로만 치고 성적은 내지 않는다.
        locked = world.attempt(4, result=_result(0.3))
        world.holdout(world.journal.read(locked).experiment_id, passed=True, measures={"layer": 1})
        assert show_attempt(world.sources(), locked)["holdout"] == {
            "seen": True, "evaluated": [], "incomplete_count": 0, "ledger_broken_count": 0,
        }  # fmt: skip
        # 깨진 장부 파일은 세기만 하고, 파일 이름으로 본 적이 있는지는 안다.
        never_id = world.journal.read(never).experiment_id
        (world.root / "holdout" / "2026Q3").mkdir()
        (world.root / "holdout" / "2026Q3" / f"{never_id}.json").write_text("{", encoding="utf-8")
        broken_ledger = show_attempt(world.sources(), never)["holdout"]
        assert broken_ledger["seen"] is True and broken_ledger["evaluated"] == []
        assert broken_ledger["ledger_broken_count"] == 1 and broken_ledger["incomplete_count"] == 0
        assert len(HoldoutLedger(world.root / "holdout", limit=3).readable_attempts()[0]) == 3
        # 운용 시도는 빌려 온 예측의 홀드아웃을 보인다.
        trial = world.allocation(evaluated)
        detail = show_attempt(world.sources(), trial, kind="allocation")
        assert detail["holdout"]["seen"] is True and detail["kind"] == "allocation"
        net = detail["validation"]["net_return"]
        assert net["after_costs"] is True and net["start"] == "2025-06-02" and net["per"] == "day"
        assert net["benchmark"] == {"name": "risk_free", "already_subtracted": True} and "value" not in net
        reward = detail["validation"]["reward"]
        assert reward["unit"] == "utility" and "benchmark" not in reward and "after_costs" not in reward
        assert reward["deflated"] is not None
        fold = detail["folds"][0]["rewards"]["grpo"]
        assert (fold["net_return"]["start"], fold["net_return"]["end"]) == ("2025-06-02", "2025-09-30")
        assert fold["net_return"]["benchmark"]["already_subtracted"] is True and fold["reward"]["unit"] == "utility"
        baseline = detail["references"]["B_hold"]["net_return"]
        assert (baseline["start"], baseline["end"], baseline["per"]) == ("2025-06-02", "2025-12-30", "day")
        assert detail["multiple_testing"]["allocation_count"] == 1

    def test_strategy_trial_uses_strategies(self, world: World) -> None:
        source = world.attempt(1, result=_result(0.9))
        trial = PortfolioTrial(number=source, experiment_id=world.journal.read(source).experiment_id,
                               choice=PortfolioChoice(strategy="market_wide"))  # fmt: skip
        number = world.journal.begin(Proposal(experiment=trial, reason="전략", proposed_by="user"), world.settings, STARTED)
        run = {"adjusted_sharpe": 0.3, "total_return": 0.05, "gross_return": 0.06, "annual_cost": 0.01,
               "index_return": 0.04, "fills": None}  # fmt: skip
        period = {"start": "2025-01-02", "end": "2025-12-30", "policy": run, "strategy": run}
        whole = {**period, "start": "2024-01-02"}
        world.journal.finish(number, finished_at=STARTED, seconds=1.0, result={
            "comparison": None, "whole": None, "folds": [], "strategies": {"comparison": period, "whole": whole},
        })  # fmt: skip
        detail = show_attempt(world.sources(), number)
        assert detail["kind"] == "strategy" and detail["validation"]["strategy"]["adjusted_sharpe"] == 0.3
        assert detail["whole"]["start"] == "2024-01-02"
        assert detail["whole"]["policy"]["total_return"]["benchmark"] == {"name": "KOSPI", "value": 0.04}


    def test_early_data_is_shown_everywhere(self, world: World) -> None:
        mark = {"start": "2016-01-04", "survivors_only": True, "accepted_survivors_only": True}
        plain = world.attempt(1, result=_result(0.5))
        marked = world.attempt(2, result=_result(0.9) | {"early_data": mark})
        listed = {item["number"]: item for item in list_attempts(world.sources())["attempts"]}
        assert listed[marked]["early_data"] == mark and listed[plain]["early_data"] is None
        assert show_attempt(world.sources(), marked)["early_data"] == mark
        world.targets("2026-12-29", {"day": "2026-12-29", "close_day": "2026-12-28", "attempt": marked,
                                     "experiment_id": "x", "chosen_by": "user", "ranking_quarter": None})  # fmt: skip
        assert current_models(world.sources())["prediction"]["attempt"]["early_data"] == mark
        # 우연의 기준은 순위와 같이 표시된 시도의 성적을 빼고, 횟수에는 넣는다.
        ranking = world.journal.ranking(world.settings.id, world.journal.read(plain).quarter)
        testing = show_attempt(world.sources(), plain)["multiple_testing"]
        assert testing["trial_count"] == ranking.trial_count == 2
        assert testing["chance_threshold"] == ranking.chance_threshold


class TestCurrentModels:
    """지금 매매에 쓰는 것: 가장 늦은 목표 파일의 예측 시도와 운용 정책, 고른 까닭, 설정한 운용 시도와 다름.

    @doc: knowledge/semantic/design/Experiments.md#57-모델-관리-화면이-읽을-자료
    """

    def test_latest_targets_and_why(self, world: World) -> None:
        old = world.attempt(1, result=_result(0.5))
        used = world.attempt(2, result=_result(0.9))
        trial = world.allocation(used)
        world.targets("2026-12-28", {"day": "2026-12-28", "close_day": "2026-12-24", "attempt": old,
                                     "experiment_id": "x", "chosen_by": "user", "ranking_quarter": None})  # fmt: skip
        world.targets("2026-12-29", {
            "day": "2026-12-29", "close_day": "2026-12-28", "created_at": "2026-12-28T22:00:00+00:00",
            "attempt": used, "experiment_id": world.journal.read(used).experiment_id, "chosen_by": "ranking",
            "ranking_quarter": "2026Q4",
            "allocation": {"trial": trial, "rule": "grpo", "fold": 3, "fingerprint": "f" * 64,
                           "learned_on": {"attempt": used}, "roll_start": "2026-10-01"},
        })  # fmt: skip
        found = current_models(world.sources(allocation_trial=trial))
        assert found["targets_day"] == "2026-12-29" and found["prediction"]["number"] == used
        assert found["prediction"]["chosen_by"] == "ranking" and "2026Q4" in found["prediction"]["why"]
        assert found["prediction"]["attempt"]["validation"]["adjusted_sharpe"] == 0.9
        assert found["allocation"]["trial"] == trial and found["allocation"]["attempt"]["kind"] == "allocation"
        assert found["allocation_mismatch"] is False
        assert current_models(world.sources(allocation_trial=trial + 5))["allocation_mismatch"] is True
        assert "full_history" not in found["prediction"]
        # 1층이 "없음"인 날에는 쓰는 모델이 없고, 정책을 쓰지 않은 것은 어긋남이 아니다.
        world.targets("2026-12-30", {"day": "2026-12-30", "close_day": "2026-12-29", "attempt": None,
                                     "experiment_id": None, "chosen_by": "none", "ranking_quarter": None})  # fmt: skip
        cash = current_models(world.sources(allocation_trial=trial))
        assert (cash["targets_day"], cash["prediction"], cash["allocation"]) == ("2026-12-30", None, None)
        assert "only cash" in cash["reason"] and cash["allocation_mismatch"] is False
        (world.root / "targets" / "2026-12-30.json").unlink()
        # 모든 날로 다시 배운 날에만 두 길이의 견줌이 보인다. 견줌을 마친 뒤에는 상관이 없다.
        path = world.root / "targets" / "2026-12-29.json"
        document = json.loads(path.read_text(encoding="utf-8"))
        shown = {"used": "full", "first_day": "2016-01-04", "compared_days": 3, "checks": [], "problem": None}
        for tested, value in (({"target": {}, "rank_correlation": {"value": 0.6}}, {"value": 0.6}), (None, None)):
            path.write_text(json.dumps(document | {"full_history": shown | {"early_data": {}, "tested": tested}}))
            assert current_models(world.sources())["prediction"]["full_history"] == shown | {"rank_correlation": value}
        assert current_models(world.sources(targets=None))["reason"] == "the targets folder is not known"
        (world.root / "targets" / "2026-12-30.json").write_text("{", encoding="utf-8")
        assert "cannot read" in current_models(world.sources())["reason"]

    def test_command(self, world: World, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture) -> None:
        good = world.attempt(1, result=_result(0.9))
        broken = world.attempt(2, result=_result(0.1))
        (world.root / "journal" / f"{broken:06d}" / "proposal.json").write_text("{", encoding="utf-8")
        common = ["--journal-dir", str(world.root / "journal"), "--holdout-dir", str(world.root / "holdout")]
        assert main(["catalog", "list", *common]) == 0
        listed = json.loads(capsys.readouterr().out)
        assert listed["broken_count"] == 1 and listed["attempts"][0]["number"] == good
        assert main(["catalog", "show", str(good), *common]) == 0
        assert json.loads(capsys.readouterr().out)["number"] == good
        assert main(["catalog", "show", str(broken), *common]) == 2
        assert main(["catalog", "show", "99", *common]) == 2
        assert main(["catalog", "show", *common]) == 2
        monkeypatch.setenv("ROBOFRAMEWORK_ALLOCATION_TRIAL", "7")
        capsys.readouterr()
        assert main(["catalog", "current", *common]) == 0
        assert json.loads(capsys.readouterr().out)["configured_allocation"] == 7
        assert main(["catalog", "list", "--allocations", *common]) == 0

    def test_portfolio_catalog_hides_magnitudes_and_tracks_current(self, world: World) -> None:
        from roboframework.experiments.confirmation import PortfolioConfirmationAttempt
        from roboframework.models import PORTFOLIO_RULES_VERSION

        source = world.attempt(1, result=_result(0.9))
        trial = world.allocation(source)
        # 2층 확인 장부가 없을 때: unreadable에 not_given이 남고 운용 시도의 초기 전략은 그대로 보인다.
        empty = list_attempts(world.sources(), kind="portfolio")
        assert empty["kind"] == "portfolio" and empty["attempt_count"] == 1
        assert {"name": "portfolio_confirmations", "why": "not_given", "count": None} in empty["unreadable"]
        assert empty["attempts"][0]["qualification"] == "initial"
        assert empty["attempts"][0]["links"]["allocation_trials"] == [trial]

        # 확인 기록(수치 크기 0.7654321 심음)과 깨진 기록을 만든다.
        conf_dir = world.root / "portfolio_confirmations"
        conf_dir.mkdir()
        cid = "a" * 64
        choice = PortfolioChoice(strategy="low_volatility")
        exp_id = world.journal.read(source).experiment_id
        attempt = PortfolioConfirmationAttempt(
            candidate_id=cid,
            settings_id="s1",
            criteria_version=2,
            model_sha256="b" * 64,
            early_data={},
            delisted_sha256=None,
            started_at=STARTED,
            passed=True,
            gates={
                "confirmation": {"passed": True, "sharpe": 0.7654321, "m": 2.345},
                "stress": {"passed": True, "sharpe": 0.54321},
                "failed_conditions": [],
            },
            portfolio={
                "kind": "confirmation",
                "name": "low_vol",
                "choice": choice.to_document(),
                "resolved": choice.resolved(),
                "existing": {},
                "left": None,
                "allocation_trial": trial,
                "rebalance_days": 5,
                "predictions": exp_id,
                "rules_version": PORTFOLIO_RULES_VERSION,
                "chosen_on": "2026-12-10",
                "trial_count": 3,
                "provisional": "1층 미합격",
            },
        )
        (conf_dir / f"{cid}.json").write_text(json.dumps(attempt.to_document()), encoding="utf-8")
        broken_id = "c" * 64
        (conf_dir / f"{broken_id}.json").write_text("{", encoding="utf-8")

        # 옛 규칙 판 기록도 rules_changed로 드러낸다.
        old_id = "d" * 64
        old_choice = PortfolioChoice(strategy="cost_aware_top_equal")
        old_attempt = PortfolioConfirmationAttempt(
            candidate_id=old_id,
            settings_id="s1",
            criteria_version=2,
            model_sha256="e" * 64,
            early_data={},
            delisted_sha256=None,
            started_at=STARTED,
            passed=True,
            gates={"confirmation": {"passed": True}, "stress": {"passed": False}, "failed_conditions": ["stress"]},
            portfolio={
                "kind": "confirmation",
                "name": "old_top",
                "choice": old_choice.to_document(),
                "resolved": old_choice.resolved(),
                "existing": {},
                "left": None,
                "allocation_trial": trial,
                "rebalance_days": 5,
                "predictions": exp_id,
                "rules_version": PORTFOLIO_RULES_VERSION - 1,
                "chosen_on": "2026-12-01",
                "trial_count": 1,
                "provisional": None,
            },
        )
        (conf_dir / f"{old_id}.json").write_text(json.dumps(old_attempt.to_document()), encoding="utf-8")

        sources = world.sources(portfolio_confirmations=conf_dir, allocation_trial=trial)
        listed = list_attempts(sources, kind="portfolio")
        assert listed["broken_count"] == 1 and listed["unreadable"] == []
        assert "0.7654321" not in json.dumps(listed) and "2.345" not in json.dumps(listed)
        by_id = {item["id"]: item for item in listed["attempts"]}
        assert by_id[cid]["qualification"] == "provisional"
        assert by_id[cid]["gates"] == {"confirmation": True, "stress": True, "failed_conditions": []}
        assert by_id[old_id]["qualification"] == "rules_changed" and by_id[old_id]["rules_changed"] is True
        assert by_id[broken_id]["status"] == "broken"

        detail = show_portfolio(sources, cid)
        assert detail["id"] == cid and "0.7654321" not in json.dumps(detail)
        assert detail["criteria_version"] == 2 and detail["chosen_on"] == "2026-12-10"
        assert show_portfolio(sources, broken_id)["status"] == "broken"
        with pytest.raises(ValueError, match="no portfolio"):
            show_portfolio(sources, "f" * 64)
        with pytest.raises(ValueError, match="64 lowercase hex"):
            show_portfolio(sources, "123")

        # current_models()["portfolio"]는 현재 목표의 전략 목록과 비중을 돌려준다.
        world.targets("2026-12-29", {
            "day": "2026-12-29", "close_day": "2026-12-28", "created_at": "2026-12-28T22:00:00+00:00",
            "attempt": source, "experiment_id": exp_id, "chosen_by": "ranking", "ranking_quarter": "2026Q4",
            "allocation": {"trial": trial, "rule": "equal_weight", "weights": {"top": "1.0"}},
        })  # fmt: skip
        current = current_models(sources)
        assert current["portfolio"]["number"] is None
        assert current["portfolio"]["source"] == "allocation_trial"
        assert current["portfolio"]["allocation_trial"] == trial
        assert current["portfolio"]["count"] == 1
        assert current["portfolio"]["strategies"][0]["name"] == "top"
        assert current["portfolio"]["strategies"][0]["qualification"] == "initial"
        assert current["portfolio"]["strategies"][0]["weight"] == "1.0"

        # exploration.json이 running을 바꾸면 source가 exploration으로 반영된다.
        (world.root / "allocations" / "exploration.json").write_text(
            json.dumps({"running": {"portfolios": {"low_vol": choice.to_document()}, "exploration": {"trial": "low_vol"}}}),
            encoding="utf-8",
        )
        explored = current_models(sources)
        assert explored["portfolio"]["source"] == "exploration"
        assert explored["portfolio"]["strategies"][0]["name"] == "low_vol"
        assert explored["portfolio"]["strategies"][0]["qualification"] == "provisional"
