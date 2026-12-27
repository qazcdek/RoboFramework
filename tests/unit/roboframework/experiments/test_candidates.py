"""후보를 한눈에 보는 자료: 단계와 관문, 읽지 못한 장부, 남은 자리, 할 일의 명령, 새지 않는 값.

@doc: knowledge/semantic/design/Experiments.md#8-테스트
"""

import itertools
import json
import os
import shlex
import shutil
import subprocess
import sys
from collections.abc import Callable
from dataclasses import fields, replace
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from random import Random
from typing import Any

import pytest

from roboframework.backtest import HoldoutAttempt, HoldoutLedger, HoldoutSplit, PerformanceMetrics, ResearchSettings
from roboframework.broker import AccountMode
from roboframework.models import PORTFOLIO_RULES_VERSION
from roboframework.experiments import AllocationSetting, AllocationTrial, ExperimentJournal, PortfolioChoice, Proposal
from roboframework.experiments.acceptance import CRITERIA, PORTFOLIO_CRITERIA
from roboframework.experiments.candidates import (
    FIRST_STRATEGIES,
    SHOWN_CANDIDATES,
    Bundle,
    CandidateSources,
    Eligibility,
    judge_bundles,
    read_bundle,
    show_candidates,
)
from roboframework.experiments.cli import _parse, main
from roboframework.experiments.confirmation import (
    TRADE_GATE_FILE,
    ConfirmationAttempt,
    ConfirmationLedger,
    PortfolioConfirmationAttempt,
)
from roboframework.experiments.exploration import BEFORE_LOCKED_TEST, PortfolioLine
from roboframework.experiments.exploration_slot import AccountDays, AccountDaysBook, ExplorationBook, QueuedPortfolio
from roboframework.experiments.exploration_run import open_slot
from roboframework.experiments.gate1 import GATE1_FILE
from roboframework.experiments.policy_test import POLICY_MODEL_NAME, PolicyTestRequest
from roboframework.trading import live_ledger
from roboframework.trading.bundle_month import Bundle as LiveBundle

NOW = datetime(2027, 1, 4, 3, tzinfo=UTC)
# 확인과 잠근 시험의 기록에 넣는 크기. 어디에도 나오면 안 된다.
SECRET = 0.7654321
_METRICS = PerformanceMetrics(**dict.fromkeys((item.name for item in fields(PerformanceMetrics)), SECRET))
_SPLIT = HoldoutSplit(
    open_start=date(2020, 1, 2), open_end=date(2025, 1, 1), holdout_start=date(2026, 1, 1),
    holdout_end=date(2026, 9, 30), gap_days=210,
)  # fmt: skip
_PORTFOLIOS = {
    "size": PortfolioChoice(strategy="low_volatility"), "top": PortfolioChoice(strategy="cost_aware_top_equal"),
    "wide": PortfolioChoice(strategy="market_wide"),
}  # fmt: skip
_BETA = PortfolioChoice(strategy="low_beta")


class World:
    """tmp_path 아래의 기록과 장부. 시도 33까지 있고, 후보는 34부터다.

    @doc: knowledge/semantic/design/Experiments.md#8-테스트
    """

    def __init__(self, root: Path, settings: ResearchSettings, experiment: Callable, *, is_new: bool = True) -> None:
        self.root, self.settings, self.experiment = root, settings, experiment
        self.journal = ExperimentJournal(root / "journal")
        self.allocations = ExperimentJournal(root / "allocations")
        if not is_new:
            return
        for name in ("one", "two", "holdout", "targets"):
            (root / name).mkdir()
        (root / "settings.json").write_text(settings.to_json(), encoding="utf-8")
        for _ in range(33):
            self.attempt(None)

    def attempt(self, m: float | None, **changes: object) -> int:
        """성공한 실험 하나. m이 있으면 고르기의 값을 저장한다."""
        number = self.journal.count() + 1
        overrides = {"training_days": 30 + number} | changes
        self.journal.begin(
            Proposal(experiment=self.experiment(**overrides), reason="까닭", proposed_by="agent"), self.settings, NOW
        )
        self.journal.finish(number, finished_at=NOW, seconds=1.0, result={"comparison": None, "whole": None, "folds": []})
        if m is not None:
            self.journal.add_file(number, GATE1_FILE, {
                "m": m, "sharpe": 0.8, "first_day": "2022-06-01", "last_day": "2024-07-08", "day_count": 504,
            })  # fmt: skip
        return number

    def id(self, number: int) -> str:
        return self.journal.read(number).experiment_id

    def allocation(self, rule: str = "equal_weight", source: int = 33, mean: float = 0.001, excess: float | None = 0.001,
                   index: float | None = None, **changes: object) -> int:  # fmt: skip
        """성공한 운용 시도. excess는 저장된 두 규칙과의 차이(어려운 쪽)이고, None이면 값이 없는 옛 기록이다."""
        setting = AllocationSetting(**({"rule": rule, "portfolios": _PORTFOLIOS} | changes))  # type: ignore[arg-type]
        trial = AllocationTrial(number=source, experiment_id=self.id(source), setting=setting)
        number = self.allocations.begin(Proposal(experiment=trial, reason="운용", proposed_by="user"), self.settings, NOW)
        values = {"mean": mean, "error": 0.0001}
        measured = {} if rule != "grpo" or excess is None else {
            "mean_excess": excess, "excess_error": 0.0005, "excess_rule": "inverse_volatility",
        }  # fmt: skip
        measured |= {} if index is None else {"index_excess": {"mean": index, "error": 0.001}}
        self.allocations.finish(number, finished_at=NOW, seconds=1.0, result={
            "comparison": None, "whole": None, "folds": [],
            "allocation": {"rule": rule, "start": "2023-01-02", "end": "2024-07-08", "day_count": 300, "reward": values,
                           "net_return": values, **measured},
        })  # fmt: skip
        return number

    def confirm(self, candidate: str, *, passed: bool | None = True, layer: int = 1, error: str | None = None,
                failed: tuple[str, ...] = (), held: bool = False, settings_id: str | None = None, version: int | None = None, day: datetime = NOW,
                returns: bool = True, **portfolio: object) -> None:  # fmt: skip
        """확인 하나. passed와 error가 모두 None이면 끝나지 않은 것이다."""
        common = {
            "candidate_id": candidate, "settings_id": settings_id or self.settings.id, "model_sha256": "f" * 64, "early_data": None,
            "delisted_sha256": None, "started_at": day,
            "criteria_version": version or (CRITERIA if layer == 1 else PORTFOLIO_CRITERIA).version,
        }  # fmt: skip
        document = {
            "kind": "confirmation", "name": "beta", "choice": _BETA.to_document(), "predictions": self.id(33),
            "trial_count": 40, "chosen_on": "2026-12-01", "provisional": "1층 미합격",
            "rules_version": PORTFOLIO_RULES_VERSION,
        } | portfolio  # fmt: skip
        document = {"resolved": PortfolioChoice.from_document(document["choice"]).resolved()} | document
        made = ConfirmationAttempt(**common) if layer == 1 else PortfolioConfirmationAttempt(**common, portfolio=document)
        folder = self.root / ("one" if layer == 1 else "two")
        ledger = ConfirmationLedger(folder, record=type(made))
        ledger.begin(made)
        if returns:
            (folder / "returns").mkdir(exist_ok=True)
            (folder / "returns" / f"{candidate}.json").write_text("{}", encoding="utf-8")
        gates = {
            "confirmation": {"passed": bool(passed), "sharpe": SECRET, "m": SECRET, "failures": [f"m {SECRET}"]},
            "stress": {"passed": "stress" not in failed, "sharpe": SECRET}, "held": held, "failed_conditions": list(failed),
        }  # fmt: skip
        if error is not None:
            ledger.finish(replace(made, error=error))
        elif passed is not None:
            ledger.finish(replace(made, passed=passed, gates=gates))

    def lock(self, candidate: str, *, passed: bool | None = True, layer: int = 1, day: datetime = NOW,
             error: str | None = None, name: str = "m", **changes: object) -> None:  # fmt: skip
        """잠근 시험 하나."""
        made = HoldoutAttempt(experiment_id=candidate, model_name=name, model_version="1", split=_SPLIT, started_at=day)
        ledger = HoldoutLedger(self.root / "holdout", limit=9)
        ledger.begin(made)
        measures = {
            "layer": layer, "criteria_version": (CRITERIA if layer == 1 else PORTFOLIO_CRITERIA).version,
            "holdout": {"sharpe": SECRET, "m": SECRET}, "cost": {"passed": True, "alpha": SECRET}, "failed_conditions": [],
            "replacement": {"passed": True, "failed_conditions": []}, "judged_on": "2027-01-04",
        } | changes  # fmt: skip
        if error is not None:
            ledger.finish(replace(made, error=error))
        elif passed is not None:
            ledger.finish(replace(made, passed=passed, metrics=_METRICS, measures=measures))

    def targets(self, day: str, number: int | None = 33, trial: int | None = None, names: tuple[str, ...] = tuple(_PORTFOLIOS),
                used: str | None = None, **allocation: object) -> None:  # fmt: skip
        """목표 파일 하나. allocation은 그 칸에 더 적을 것(choices 따위)이고, 없으면 선택을 적지 않은 옛 파일이다."""
        document: dict[str, object] = {
            "day": day, "attempt": number, "experiment_id": None if number is None else self.id(number),
            "chosen_by": "none" if number is None else "user",
        }  # fmt: skip
        if trial is not None:
            rule = self.allocations.read(trial).experiment["setting"]["rule"]  # type: ignore[index]
            document["allocation"] = {"trial": trial, "rule": rule, "weights": dict.fromkeys(names, "0.3")} | allocation
        if used is not None:
            document["full_history"] = {"used": used}
        (self.root / "targets" / f"{day}.json").write_text(json.dumps(document), encoding="utf-8")

    def sources(self, **changes: object) -> CandidateSources:
        values = {
            "journal": self.root / "journal", "allocations": self.root / "allocations", "targets": self.root / "targets",
            "policy_tests": self.root / "policy_tests", "settings": self.root / "settings.json",
            "prediction_confirmations": self.root / "one", "portfolio_confirmations": self.root / "two",
            "locked_tests": self.root / "holdout", "allocation_trial": 1,
        } | changes  # fmt: skip
        return CandidateSources(**values)  # type: ignore[arg-type]

    def show(self, **changes: object) -> dict:
        found = show_candidates(self.sources(**changes), now=NOW)
        text = json.dumps(found, ensure_ascii=False, allow_nan=False)
        text.encode()
        # 어떤 모습에서도 크기와 경로가 새지 않는다.
        assert str(SECRET) not in text and str(self.root) not in text
        return found

    def rows(self, layer: str = "prediction", **changes: object) -> dict[str, dict]:
        return {row["name"]: row for row in self.show(**changes)["layers"][layer]["candidates"]}


@pytest.fixture
def world(tmp_path: Path, settings: ResearchSettings, experiment: Callable) -> World:
    """시도 33과 단순한 규칙의 운용 시도 1만 있는 기록과 빈 장부.

    @doc: knowledge/semantic/design/Experiments.md#8-테스트
    """
    world = World(tmp_path, settings, experiment)
    world.allocation()
    return world


def _status(row: dict) -> list[str | None]:
    return [gate["status"] for gate in row["gates"]]


def _conditions(row: dict) -> list[str]:
    return [name for gate in row["gates"] for name in gate["failed_conditions"]]


def _open_gate(world: World) -> None:
    """강화학습의 표시를 둔다."""
    passed = {"passed": True, "evidence": "a"}
    mark = {"format": "roboframework.trade-gate", "format_version": 1, "layer1": passed, "layer2": passed,
            "checked_at": NOW.isoformat()}  # fmt: skip
    (world.root / "one" / TRADE_GATE_FILE).write_text(json.dumps(mark), encoding="utf-8")


def _why(found: dict) -> dict[str, str]:
    return {item["name"]: item["why"] for item in found["unreadable"]}


class TestPredictions:
    """1층의 줄: 단계, 관문, 차례.

    @doc: knowledge/semantic/design/Experiments.md#571-후보를-한눈에-보는-자료
    """

    def test_stages_and_order(self, world: World) -> None:
        numbers = [world.attempt(m) for m in (0.6, 2.0, 1.0, 0.9, 0.8, 0.7, 0.2, None)]
        chosen, accepted, waiting, held, stressed, unfinished, _, unmeasured = numbers
        for number in (accepted, waiting):
            world.confirm(world.id(number), day=NOW - timedelta(days=100))
        world.lock(world.id(accepted))
        world.lock(world.id(waiting), replacement={"failed_conditions": ["holdout_difference"]})
        world.confirm(world.id(held), passed=False, held=True, failed=("m",))
        world.confirm(world.id(stressed), passed=False, failed=("stress",), day=NOW - timedelta(days=200))
        world.confirm(world.id(unfinished), passed=None)
        layer = world.show()["layers"]["prediction"]
        rows = {row["number"]: row for row in layer["candidates"]}
        # 고르기의 m이 큰 것부터다. 문턱에 못 미친 것과 재지 않은 것은 줄에 없고 센다.
        assert list(rows) == [accepted, waiting, held, stressed, unfinished, chosen]
        assert (layer["chosen_count"], layer["unmeasured_count"], layer["broken_count"]) == (6, 33, 0)
        assert unmeasured not in rows
        p, n = "passed", "not_yet"
        assert {number: (row["stage"], _status(row), _conditions(row), row["next_gate"]) for number, row in rows.items()} == {
            accepted: ("accepted", [p] * 5, [], None),
            waiting: ("waiting", [p] * 5, [], None),
            held: ("failed", [p, "held", p, n, n], ["m"], None),
            stressed: ("failed", [p, p, "failed", n, n], ["stress"], None),
            unfinished: ("chosen", [p, n, n, n, n], ["not_finished"], None),
            chosen: ("chosen", [p, n, n, n, n], [], "confirmation"),
        }
        assert rows[waiting]["replacement"] == {"passed": False, "failed_conditions": ["holdout_difference"]}
        assert rows[chosen]["replacement"] is None
        choosing = rows[chosen]["choosing"]
        assert choosing["value"] == {"m": 0.6, "sharpe": 0.8} and choosing["trial_count"] == 41
        assert (choosing["period"]["first_day"], choosing["period"]["day_count"]) == ("2022-06-01", 504)
        assert "inflated" in choosing["note"]

    @pytest.mark.parametrize(
        ("changes", "status", "conditions"),
        [
            ({"passed": False, "failed_conditions": ["m"], "cost": None}, ["failed", "not_yet"], ["m"]),
            ({"failed_conditions": ["cost"], "cost": {"passed": False}}, ["passed", "failed"], ["cost"]),
            ({"criteria_version": 1}, ["failed", "not_yet"], ["old_criteria"]),
            ({"layer": 2}, ["failed", "not_yet"], ["older_evaluation"]),
            ({"error": f"broken at {SECRET}"}, ["failed", "not_yet"], ["error"]),
            ({"passed": None}, ["not_yet", "not_yet"], ["not_finished"]),
        ],
    )
    def test_locked_tests(self, world: World, changes: dict, status: list[str], conditions: list[str]) -> None:
        number = world.attempt(1.0)
        world.confirm(world.id(number))
        assert world.rows()[f"attempt {number}"]["stage"] == "confirmed"
        world.lock(world.id(number), **changes)
        row = world.rows()[f"attempt {number}"]
        assert (_status(row)[3:], _conditions(row), row["next_gate"]) == (status, conditions, None)
        assert row["stage"] == ("confirmed" if changes == {"passed": None} else "failed")
        # 뒤 분기에 다시 지난 기록이 있어도 합격이 아니다.
        world.lock(world.id(number), day=NOW + timedelta(days=100))
        assert world.rows()[f"attempt {number}"]["stage"] != "accepted"

    @pytest.mark.parametrize(
        ("changes", "conditions"),
        [({"version": 1}, ["old_criteria"]), ({"error": f"at {SECRET}"}, ["error"]),
         ({"passed": False, "failed": ("sharpe", f"m {SECRET}")}, ["sharpe", "unknown"])],
    )  # fmt: skip
    def test_failed_confirmations(self, world: World, changes: dict, conditions: list[str]) -> None:
        number = world.attempt(1.0)
        world.confirm(world.id(number), **changes)
        row = world.rows()[f"attempt {number}"]
        assert (row["stage"], _status(row)[1], _conditions(row), row["next_gate"]) == ("failed", "failed", conditions, None)

    def test_the_first_twenty_and_every_confirmed_one(self, world: World) -> None:
        numbers = [world.attempt(3 - 0.1 * step) for step in range(SHOWN_CANDIDATES + 3)]
        last, low = numbers[-1], world.attempt(0.1)
        world.confirm(world.id(last), passed=False, failed=("m",))
        world.confirm(world.id(low), passed=False, failed=("m",))
        world.confirm("9" * 64, passed=False, failed=("m",))
        layer = world.show()["layers"]["prediction"]
        assert [row["number"] for row in layer["candidates"]] == [*numbers[:SHOWN_CANDIDATES], last, low, None]
        assert layer["chosen_count"] == len(numbers)

    def test_the_latest_measured_attempt_of_one_experiment(self, world: World) -> None:
        first = world.attempt(2.0)
        same = {"training_days": 30 + first}
        later = world.attempt(1.0, **same)
        world.attempt(None, **same)
        world.attempt(5.0, training_days=63)  # 시도 33과 같은 실험
        (row,) = world.show()["layers"]["prediction"]["candidates"]
        assert (row["number"], row["choosing"]["value"]["m"]) == (later, 1.0)

    def test_broken_records_are_counted_and_stop_the_commands(self, world: World) -> None:
        good, bad = world.attempt(1.0), world.attempt(2.0)
        (world.root / "journal" / f"{bad:06d}" / GATE1_FILE).write_text("{", encoding="utf-8")
        found = world.show()
        assert found["layers"]["prediction"]["broken_count"] == 1 and found["next"] == []
        assert found["unreadable"] == [{"name": "journal", "why": "broken_records", "count": 1}]
        # 고르기의 값만 깨졌으면 시도 기록을 읽는 2층의 일은 할 수 있다.
        world.confirm("b" * 64, layer=2)
        assert [item["layer"] for item in world.show()["next"]] == ["portfolio"]
        (world.root / "journal" / f"{bad:06d}" / "result.json").write_text("{", encoding="utf-8")
        found = world.show()
        assert found["unreadable"] == [{"name": "journal", "why": "broken_records", "count": 1}]
        assert [row["number"] for row in found["layers"]["prediction"]["candidates"]] == [good]
        assert found["next"] == []


class TestUnreadable:
    """읽지 못한 쪽은 null이고, "없음"이나 "자리 남음"으로 보이지 않는다.

    @doc: knowledge/semantic/design/Experiments.md#571-후보를-한눈에-보는-자료
    """

    LEDGERS = {"prediction_confirmations": "one", "portfolio_confirmations": "two", "locked_tests": "holdout"}

    @pytest.fixture
    def full(self, world: World) -> World:
        """1층과 2층에 저마다 확인을 지난 후보와 고르기만 지난 후보가 있다."""
        world.confirm(world.id(world.attempt(2.0)))
        world.attempt(1.0)
        world.confirm("b" * 64, layer=2)
        assert world.show()["unreadable"] == []
        return world

    @pytest.mark.parametrize("why", ["not_given", "missing", "broken", "no_permission"])
    @pytest.mark.parametrize("name", LEDGERS)
    def test_ledgers(self, full: World, name: str, why: str) -> None:
        folder = full.root / self.LEDGERS[name]
        changes: dict[str, object] = {}
        if why == "not_given":
            changes = {name: None}
        elif why == "missing":
            changes = {name: full.root / "typo"}
        elif why == "broken":
            place = folder / "2027Q1" if name == "locked_tests" else folder
            place.mkdir(exist_ok=True)
            (place / f"{'c' * 64}.json").write_text("{", encoding="utf-8")
        else:
            folder.chmod(0)
        try:
            found = full.show(**changes)
        finally:
            folder.chmod(0o755)
        assert _why(found) == {name: "broken" if why == "no_permission" else why}
        assert found["slots"][name] is None
        assert all(value is not None for key, value in found["slots"].items() if key != name)
        layers = found["layers"]
        assert (layers["prediction"] is None) == (name == "prediction_confirmations")
        assert (layers["portfolio"] is None) == (name == "portfolio_confirmations")
        assert all(item["uses"] != name for item in found["next"])
        if name == "locked_tests":
            row = layers["prediction"]["candidates"][0]
            assert (row["stage"], _status(row)[3:], row["next_gate"]) == (None, [None, None], None)
            assert layers["portfolio"]["candidates"][0]["stage"] is None
            # 고르기만 지난 것의 다음 일은 잠근 시험과 관계없다. 다만 표시를 새로 하는 인자는 뺀다.
            (item,) = found["next"]
            assert item["action"] == "confirm" and "--holdout-dir" not in item["commands"][-1]

    def test_other_sources(self, full: World) -> None:
        for name, changes, layer in (
            ("settings", {"settings": None}, None),
            ("journal", {"journal": full.root / "typo"}, "prediction"),
            ("allocations", {"allocations": full.root / "typo"}, "policy"),
            ("allocation_trial", {"allocation_trial": None}, None),
            ("allocation_trial", {"allocation_trial": 9}, None),
            ("targets", {"targets": full.root / "typo"}, None),
        ):
            found = full.show(**changes)
            assert name in _why(found)
            if layer is not None:
                assert found["layers"][layer] is None
            if name in ("settings", "journal"):
                assert found["next"] == []
            if name == "settings":
                assert found["slots"]["locked_tests"] is None
            if name == "targets":
                # 지금 쓰는 것인지 모르므로 단계도 모른다.
                assert found["now"]["paper"] is None and found["layers"]["prediction"]["candidates"][0]["stage"] is None
        full.targets("2027-01-04")
        (full.root / "targets" / "2027-01-05.json").write_text("{", encoding="utf-8")
        found = full.show()
        assert _why(found) == {"targets": "broken"} and found["now"]["paper"] is None
        (full.root / "allocations" / "exploration.json").write_text("{", encoding="utf-8")
        found = full.show(targets=full.root / "one" / "returns")
        assert _why(found) == {"exploration": "broken"}
        row = found["layers"]["portfolio"]["candidates"][0]
        assert (row["stage"], row["gates"][-1]["status"]) == (None, None)
        (full.root / "policy_tests" / "x").mkdir(parents=True)
        (full.root / "policy_tests" / "x" / "policy_test.json").write_text("{}", encoding="utf-8")
        assert _why(full.show())["policy_tests"] == "broken"

    def test_a_locked_parent_folder(self, full: World) -> None:
        # 기본 폴더 셋은 같은 폴더 아래라 함께 잠기고, 나머지는 보인다.
        parent = full.root / "locked"
        parent.mkdir()
        names = ("journal", "allocations", "policy_tests")
        for name in names:
            changes = {name: parent / name}
            parent.chmod(0)
            try:
                found = full.show(**changes)
            finally:
                parent.chmod(0o755)
            assert _why(found) == {name: "broken"}
            assert found["slots"]["locked_tests"] is not None
        assert _why(full.show(policy_tests=parent / "policy_tests")) == {}

    def test_an_unreadable_policy_folder(self, full: World) -> None:
        deploy = full.root / "policy_tests" / "x" / "deploy"
        deploy.mkdir(parents=True)
        part = {"passed": True}
        document = {"id": "7" * 64, "seed_count": 3, "rounds": {"chosen": 1}, "early": part, "late": part, **part}
        (deploy.parent / "policy_test.json").write_text(json.dumps(document), encoding="utf-8")
        deploy.chmod(0)
        try:
            assert _why(full.show()) == {"policy_tests": "broken"}
        finally:
            deploy.chmod(0o755)

    @pytest.mark.parametrize("bad", [
        {"m": float("nan")}, {"sharpe": float("inf")}, {"day_count": float("-inf")}, {"first_day": "\ud800"},
    ])  # fmt: skip
    def test_values_that_json_cannot_carry(self, full: World, bad: dict) -> None:
        number = full.attempt(None)
        path = full.root / "journal" / f"{number:06d}" / GATE1_FILE
        value = {"m": 3.0, "sharpe": 0.8, "first_day": "2022-06-01", "last_day": "2024-07-08", "day_count": 504}
        path.write_text(json.dumps(value | bad), encoding="utf-8")
        found = full.show()
        assert found["unreadable"] == [{"name": "journal", "why": "broken_records", "count": 1}]
        layer = found["layers"]["prediction"]
        assert layer["broken_count"] == 1 and [row["number"] for row in layer["candidates"]] == [34, 35]

    def test_other_values_that_json_cannot_carry(self, full: World) -> None:
        trial = full.allocation("grpo")
        path = full.root / "allocations" / f"{trial:06d}" / "result.json"
        path.write_text(path.read_text(encoding="utf-8").replace('"mean_excess": 0.001', '"mean_excess": NaN'), encoding="utf-8")
        found = full.show()
        assert found["unreadable"] == [{"name": "allocations", "why": "broken_records", "count": 1}]
        assert found["layers"]["policy"]["candidates"] == []
        full.targets("2027-01-04")
        path = full.root / "targets" / "2027-01-04.json"
        document = json.loads(path.read_text(encoding="utf-8")) | {"day": "\udc00"}
        path.write_text(json.dumps(document), encoding="utf-8")
        assert _why(full.show())["targets"] == "broken"
        (path,) = (full.root / "two").glob("*.json")
        text = path.read_text(encoding="utf-8")
        assert text.count('"beta"') == 1
        path.write_text(text.replace('"beta"', r'"\ud800"'), encoding="utf-8")
        assert _why(full.show())["portfolio_confirmations"] == "broken"


def test_slots(world: World) -> None:
    """분기와 모두의 남은 자리. 2층의 다시 보기는 세지 않는다.

    @doc: knowledge/semantic/design/Experiments.md#571-후보를-한눈에-보는-자료
    """
    empty = world.show()["slots"]
    assert empty["locked_tests"] == {"used": 0, "quarter_used": 0, "quarter_left": 3, "quarter_limit": 3}
    assert empty["prediction_confirmations"] == {
        "used": 0, "quarter_used": 0, "quarter_left": 3, "quarter_limit": 3, "total_left": 10, "total_limit": 10,
        "chance_any_luck_passed": [0.0, 0.0], "chance_up_to_gate": 2,
    }  # fmt: skip
    for step in range(9):
        world.confirm(f"{step}" * 64, passed=False, failed=("m",), day=NOW - timedelta(days=100 * step))
    world.confirm("b" * 64, layer=2)
    world.confirm("c" * 64, layer=2, kind="review")
    for letter, day in (("1", NOW), ("2", NOW), ("3", NOW), ("4", NOW - timedelta(days=100))):
        world.lock(letter * 64, day=day)
    slots = world.show()["slots"]
    one, two = slots["prediction_confirmations"], slots["portfolio_confirmations"]
    # 모두의 남은 자리가 하나면 이 분기에도 하나다.
    assert (one["used"], one["quarter_used"], one["quarter_left"], one["total_left"]) == (9, 1, 1, 1)
    assert one["chance_any_luck_passed"] == [round(1 - 0.979**9, 4), round(1 - 0.971**9, 4)]
    assert (two["used"], two["quarter_left"], two["chance_up_to_gate"]) == (1, 2, 5)
    assert slots["locked_tests"] == {"used": 4, "quarter_used": 3, "quarter_left": 0, "quarter_limit": 3}


class TestPaper:
    """지금의 묶음과 모자란 자격.

    @doc: knowledge/semantic/design/Experiments.md#571-후보를-한눈에-보는-자료
    """

    def test_since_and_what_is_missing(self, world: World) -> None:
        assert world.show()["now"] == {"paper": None, "live": None}
        world.targets("2026-12-28", 32, 1)
        for day in ("2026-12-29", "2026-12-30", "2027-01-04"):
            world.targets(day, 33, 1)
        paper = world.show()["now"]["paper"]
        assert (paper["targets_day"], paper["since"]) == ("2027-01-04", "2026-12-29")
        assert paper["prediction"] == {"number": 33, "experiment_id": world.id(33), "is_full_history": False}
        assert paper["policy"] == {"trial": 1, "rule": "equal_weight"}
        assert {item["name"]: item["status"] for item in paper["portfolios"]} == dict.fromkeys(_PORTFOLIOS, "initial")
        reasons = [(item["layer"], item["reason"]) for item in paper["unqualified"]]
        assert reasons == [("prediction", "not_accepted"), ("prediction", "not_full_history")]
        assert world.show(locked_tests=None)["now"]["paper"]["unqualified"][0]["reason"] == "unknown"
        (world.root / "targets" / "2026-12-30.json").write_text("{", encoding="utf-8")
        assert world.show()["now"]["paper"]["since"] is None

    def test_an_accepted_bundle(self, world: World) -> None:
        number = world.attempt(1.0)
        world.confirm(world.id(number))
        world.lock(world.id(number), replacement={"failed_conditions": ["confirmation_difference"]})
        world.targets("2027-01-04", number, 1, used="full")
        found = world.show()
        assert found["layers"]["prediction"]["candidates"][0]["stage"] == "in_use"
        assert [item["reason"] for item in found["now"]["paper"]["unqualified"]] == ["may_not_replace_33"]
        path = next((world.root / "holdout").glob("*/*.json"))
        document = json.loads(path.read_text(encoding="utf-8"))
        document["measures"]["replacement"]["failed_conditions"] = []
        path.write_text(json.dumps(document), encoding="utf-8")
        assert world.show()["now"]["paper"]["unqualified"] == []

    @pytest.mark.parametrize("measured", [False, True])
    def test_what_is_in_use_always_has_a_row(self, world: World, measured: bool) -> None:
        # 처음의 모습: 시도 33과 처음의 세 전략을 쓰고, 확인한 것이 없다.
        if measured:
            world.journal.add_file(33, GATE1_FILE, {
                "m": 9.0, "sharpe": 0.8, "first_day": "2022-06-01", "last_day": "2024-07-08", "day_count": 504,
            })  # fmt: skip
        before = world.show()
        world.targets("2027-01-04", 33, 1)
        found = world.show()
        layers = found["layers"]
        (row,) = layers["prediction"]["candidates"]
        assert (row["number"], row["stage"], row["next_gate"]) == (33, "in_use", None)
        assert _status(row)[0] == ("passed" if measured else "not_yet")
        assert (row["choosing"]["value"] is None) == (not measured)
        rows = layers["portfolio"]["candidates"]
        assert [(row["name"], row["stage"], row["candidate_id"], row["next_gate"]) for row in rows] == [
            (name, "in_use", None, None) for name in sorted(_PORTFOLIOS)
        ]
        assert {gate["name"] for gate in rows[0]["gates"]} == {
            "choosing", "confirmation", "stress", "locked_test", "cost", "trial",
        }  # fmt: skip
        assert [row["stage"] for row in layers["policy"]["simple_rules"]] == ["in_use"]
        # 후보의 수에도 할 일에도 들지 않는다.
        for name in ("prediction", "portfolio"):
            for key in ("chosen_count", "unmeasured_count"):
                assert layers[name][key] == before["layers"][name][key]
        assert (found["next"], found["blocked"], found["unreadable"]) == ([], [], [])

    @pytest.mark.parametrize("m", [None, 0.1])
    def test_a_candidate_in_use_that_did_not_pass_the_first_gate(self, world: World, m: float | None) -> None:
        number = world.attempt(m)
        before = world.show()["layers"]["prediction"]
        assert before["candidates"] == []
        world.targets("2027-01-04", number, 1)
        found = world.show()
        layer = found["layers"]["prediction"]
        assert [(row["number"], row["stage"], row["next_gate"]) for row in layer["candidates"]] == [(number, "in_use", None)]
        assert (layer["chosen_count"], layer["unmeasured_count"]) == (0, before["unmeasured_count"])
        assert (found["next"], found["blocked"]) == ([], [])
        # 확인을 지났으면 전처럼 다음 일이 있다.
        world.confirm(world.id(number))
        assert [item["action"] for item in world.show()["next"]] == ["locked_test"]

    def test_a_strategy_in_use_and_a_confirmed_one_with_its_name(self, world: World) -> None:
        world.targets("2027-01-04", 33, 1)
        world.confirm("b" * 64, layer=2, name="top", passed=False, failed=("m",))
        rows = [row for row in world.show()["layers"]["portfolio"]["candidates"] if row["name"] == "top"]
        assert [(row["stage"], row["candidate_id"]) for row in rows] == [("failed", "b" * 64), ("in_use", None)]
        # 탐색 자리를 모르면 그 후보를 쓰는 것인지 가릴 수 없다.
        rows = world.show(allocation_trial=None)["layers"]["portfolio"]["candidates"]
        assert [row["name"] for row in rows] == ["top", "size", "wide"]

    def test_other_portfolios_policies_and_cash(self, world: World) -> None:
        trial = world.allocation("grpo", portfolios={"beta": _BETA, "top": _PORTFOLIOS["top"]})
        world.targets("2027-01-04", 33, trial, names=("beta", "top"))
        paper = world.show(allocation_trial=trial)["now"]["paper"]
        reasons = [(item["layer"], item["name"], item["reason"]) for item in paper["unqualified"][2:]]
        name = f"allocation attempt {trial}"
        # 옛 파일이라 정책이 배운 예측을 모른다.
        assert reasons == [("portfolio", "beta", "not_accepted"), ("policy", name, "unknown"), ("policy", name, "not_tested")]
        # 설정한 운용 시도가 목표를 낸 것과 다르면 그 이름이 무엇이었는지 모른다.
        assert world.show()["now"]["paper"]["portfolios"][0] == {"name": "beta", "strategy": None, "status": None}
        world.targets("2027-01-05", None)
        paper = world.show()["now"]["paper"]
        assert (paper["prediction"], paper["portfolios"], paper["policy"]) == (None, [], None)
        assert [(item["layer"], item["reason"]) for item in paper["unqualified"]] == [
            ("prediction", "none"), ("portfolio", "none"), ("policy", "none"),
        ]  # fmt: skip


class TestLive:
    """실전 장부의 지금 묶음: 칸, 현금, 모름, 다른 보기에 드러나지 않음.

    @doc: knowledge/semantic/design/Experiments.md#571-후보를-한눈에-보는-자료
    """

    @pytest.fixture
    def ledger(self, world: World) -> Path:
        """`opened` 한 줄만 있는 장부의 폴더.

        @doc: knowledge/semantic/design/Experiments.md#8-테스트
        """
        folder = world.root / "ledger"
        folder.mkdir()
        live_ledger.open_ledger(folder, at=NOW - timedelta(days=90))
        return folder

    @staticmethod
    def _bundle(world: World, number: int = 33, trial: int = 1, names: tuple[str, ...] = tuple(_PORTFOLIOS)) -> LiveBundle:
        choices = [_PORTFOLIOS[name].resolved() for name in names]
        return LiveBundle.from_document({
            "experiment_id": world.id(number), "rule": "equal_weight", "trial": trial, "choices": choices,
            "setting": {"rule": "equal_weight"},
        })  # fmt: skip

    @staticmethod
    def _enter(folder: Path, bundle: LiveBundle | None, first_day: date, *, is_finished: bool = True) -> None:
        at = datetime.combine(first_day - timedelta(days=1), NOW.timetz())
        why = {"reason": "물러남", "by": "leave"} if bundle is None else {"month": "2026-11", "by": "command"}
        change = live_ledger.plan_change(folder, bundle=bundle, first_day=first_day, pointer="a" * 64, at=at, **why)
        if is_finished:
            live_ledger.enter_change(folder, change.number, at=at)

    def test_the_bundle_of_the_ledger(self, world: World, ledger: Path) -> None:
        world.targets("2027-01-04", 33, 1)
        without = world.show()
        # 열기만 한 장부는 아직 실전이 없는 것이다.
        assert world.show(live_ledger=ledger) == without
        self._enter(ledger, self._bundle(world, 32), date(2026, 12, 1))
        self._enter(ledger, self._bundle(world), date(2026, 12, 10))
        # 정책을 새로 배워 다시 넣은 것은 같은 묶음이다.
        self._enter(ledger, self._bundle(world, trial=2), date(2026, 12, 20))
        found = world.show(live_ledger=ledger)
        live = {
            "targets_day": None, "since": "2026-12-10",
            "prediction": {"number": 33, "experiment_id": world.id(33), "is_full_history": None},
            "portfolios": [
                {"name": None, "strategy": strategy, "status": None}
                for strategy in ("cost_aware_top_equal", "low_volatility", "market_wide")
            ],
            "policy": {"trial": 2, "rule": "equal_weight"}, "unqualified": None,
        }  # fmt: skip
        # 실전의 묶음은 다른 칸을 바꾸지 않는다. 칸의 이름은 모의와 같다.
        assert found == without | {"now": without["now"] | {"live": live}}
        assert live.keys() == without["now"]["paper"].keys()
        # 포트폴리오만 달라도 다른 묶음이다. 첫날이 오늘보다 뒤여도 장부의 지금 묶음이다.
        self._enter(ledger, self._bundle(world, names=("top",)), date(2027, 1, 5))
        live = world.show(live_ledger=ledger)["now"]["live"]
        assert (live["since"], len(live["portfolios"])) == ("2027-01-05", 1)

    def test_the_length_and_the_number(self, world: World, ledger: Path) -> None:
        self._enter(ledger, self._bundle(world), date(2026, 12, 10))

        def prediction(now: datetime = NOW, **changes: object) -> dict:
            return show_candidates(world.sources(live_ledger=ledger, **changes), now=now)["now"]["live"]["prediction"]

        def back(number: int, first_day: date) -> None:
            live_ledger.record_length(
                ledger, experiment_id=world.id(number), first_day=first_day, account=AccountMode.PAPER, reason="견줌",
                at=datetime.combine(first_day - timedelta(days=1), NOW.timetz()),
            )  # fmt: skip

        back(32, date(2026, 12, 11))
        assert prediction()["is_full_history"] is None
        back(33, date(2027, 1, 5))
        assert prediction()["is_full_history"] is None
        assert prediction(NOW + timedelta(days=1))["is_full_history"] is False
        # 어느 시도인지 하나로 정해지지 않으면 짐작하지 않는다.
        assert prediction(journal=world.root / "gone")["number"] is None
        world.attempt(None, training_days=63)
        assert world.id(34) == world.id(33)
        assert prediction()["number"] is None

    def test_cash(self, world: World, ledger: Path) -> None:
        self._enter(ledger, self._bundle(world), date(2026, 12, 10))
        for day in (20, 22):
            self._enter(ledger, None, date(2026, 12, day))
        found = world.show(live_ledger=ledger)
        assert found["now"]["live"] == {
            "targets_day": None, "since": "2026-12-20", "prediction": None, "portfolios": [], "policy": None,
            "unqualified": None,
        }  # fmt: skip
        assert "live" not in _why(found)

    def _since(self, world: World, name: str, changes: list[tuple[LiveBundle | None, int, int]]) -> tuple[str, list]:
        """(묶음, 적은 날, 첫날)을 차례로 넣은 장부의 since와 들어간 것들. 장부가 거절한 것은 건너뛴다. 날은 12월 1일부터의 수다."""
        folder, start = world.root / name, datetime(2026, 12, 1, 9, tzinfo=UTC)
        folder.mkdir()
        live_ledger.open_ledger(folder, at=start)
        for bundle, written, first_day in changes:
            at = start + timedelta(days=written)
            why = {"reason": "물러남", "by": "leave"} if bundle is None else {"month": "2026-11", "by": "command"}
            try:
                change = live_ledger.plan_change(
                    folder, bundle=bundle, first_day=(start + timedelta(days=first_day)).date(), pointer="a" * 64, at=at, **why
                )
            except live_ledger.LiveLedgerError:
                continue
            live_ledger.enter_change(folder, change.number, at=at)
        live = world.show(live_ledger=folder)["now"]["live"]
        return live["since"], list(live_ledger.read_ledger(folder).entered)

    def test_changes_that_were_never_used(self, world: World) -> None:
        one, two = self._bundle(world, 33), self._bundle(world, 32)
        # 앞날의 현금 뒤에 더 앞선 날의 현금.
        assert self._since(world, "cash", [(one, 0, 1), (None, 2, 9), (None, 3, 4)])[0] == "2026-12-05"
        # 넣었으나 같은 첫날로 되돌려 하루도 쓰이지 않은 묶음.
        assert self._since(world, "back", [(one, 0, 1), (two, 4, 8), (one, 5, 8)])[0] == "2026-12-02"
        # 하루라도 쓰였으면 다시 들어간 날부터다.
        assert self._since(world, "used", [(one, 0, 1), (two, 4, 8), (one, 8, 9)])[0] == "2026-12-10"

    def test_since_is_the_one_counted_day_by_day(self, world: World) -> None:
        random = Random(7)
        bundles = [self._bundle(world, 33), self._bundle(world, 32), None]
        backward = unused = 0
        for number in range(60):
            written, changes = 0, []
            for _ in range(random.randint(1, 7)):
                changes.append((random.choice(bundles), written, written + random.randint(1, 5)))
                written += random.randint(0, 3)
            since, entered = self._since(world, f"random{number}", changes)
            # 날마다 쓰인 묶음을 앞에서부터 적고, 끝에서부터 같은 것이 이어진 첫날을 찾는다.
            days = [date(2026, 12, 1) + timedelta(days=ahead) for ahead in range(40)]
            used: list[Any] = []
            for day in days:
                started = [item.bundle for item in entered if item.first_day <= day]
                used.append(started[-1] if started else "nothing")
            first = len(days) - 1
            while used[first - 1] == entered[-1].bundle:
                first -= 1
            assert since == days[first].isoformat()
            backward += any(one.first_day > other.first_day for one, other in itertools.pairwise(entered))
            unused += any(item.bundle not in used for item in entered)
        # 드문 두 모습이 정말 들었다.
        assert backward and unused

    def test_an_unknown_ledger_is_not_nothing(self, world: World, ledger: Path) -> None:
        def why(folder: Path) -> str | None:
            found = world.show(live_ledger=folder)
            assert found["now"]["live"] is None
            return _why(found).get("live")

        self._enter(ledger, self._bundle(world), date(2026, 12, 10))
        path = ledger / live_ledger.LEDGER_FILE_NAME
        before = path.read_bytes()
        assert why(world.root / "gone") == "missing"
        path.write_bytes(before[:-1])
        assert why(ledger) == "broken"
        path.write_bytes(before)
        self._enter(ledger, None, date(2026, 12, 20), is_finished=False)
        assert why(ledger) == "broken"
        path.unlink()
        assert why(ledger) == "missing"

    def test_a_strategy_without_a_name_is_broken(self, world: World, ledger: Path) -> None:
        document = self._bundle(world).to_document() | {"choices": [{"strategy": None}]}
        self._enter(ledger, LiveBundle.from_document(document), date(2026, 12, 10))
        assert _why(world.show(live_ledger=ledger))["live"] == "broken"

    def test_only_this_view_of_the_command_knows_it(
        self, world: World, ledger: Path, capsys: pytest.CaptureFixture, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        self._enter(ledger, self._bundle(world), date(2026, 12, 10))
        world.targets("2027-01-04", 33, 1)
        monkeypatch.setenv("ROBOFRAMEWORK_ALLOCATION_TRIAL", "1")
        views = (("list",), ("list", "--allocations"), ("show", "33"), ("current",), ("candidates",))

        def printed(value: str) -> list[str]:
            monkeypatch.setenv("ROBOFRAMEWORK_LIVE_LEDGER_DIR", value)
            found = []
            for view in views:
                assert main(["catalog", *view, "--journal-dir", str(world.root / "journal")]) == 0
                found.append(capsys.readouterr().out)
            return found

        for value, live in ((str(ledger), "2026-12-10"), (str(world.root / "gone"), None)):
            *others, candidates = printed(value)
            *before, plain = printed("")
            assert others == before
            now = json.loads(candidates)["now"]["live"]
            assert (now and now["since"]) == live
            assert ("live" in _why(json.loads(candidates))) == (live is None)
            assert json.loads(plain)["now"]["live"] is None and "live" not in _why(json.loads(plain))

    def test_only_these_modules_name_the_ledger(self) -> None:
        folder = Path(live_ledger.__file__).parents[1] / "experiments"
        named = {path.name for path in folder.rglob("*.py") if "live_ledger" in path.read_text(encoding="utf-8").lower()}
        assert named == {"candidates.py", "cli.py", "targets.py"}

    def test_trading_is_not_loaded_without_the_ledger(self, world: World) -> None:
        code = (
            "import sys; from roboframework.experiments.cli import main;"
            "main(['catalog', 'candidates', '--journal-dir', sys.argv[1]]);"
            "assert not [name for name in sys.modules if name.startswith('roboframework.trading')]"
        )
        environment = {key: value for key, value in os.environ.items() if key != "ROBOFRAMEWORK_LIVE_LEDGER_DIR"}
        command = [sys.executable, "-c", code, str(world.root / "journal")]
        subprocess.run(command, env=environment, check=True, capture_output=True)


class TestNext:
    """할 일의 차례와 자리, 그 명령이 지금의 명령줄로 읽히는지.

    @doc: knowledge/semantic/design/Experiments.md#571-후보를-한눈에-보는-자료
    """

    @staticmethod
    def _parsed(item: dict) -> list:
        """명령마다 지금의 명령줄로 읽는다. 대문자 자리는 모두 fill_in에 설명이 있어야 한다."""
        found = []
        for command in item["commands"]:
            words = shlex.split(command)
            assert words[:3] == ["python", "-m", "roboframework.experiments"]
            assert {word for word in words if word.isupper()} <= item["fill_in"].keys()
            assert not set(command) & set("<>|&;$`")
            found.append(_parse(words[3:]))
        return found

    def test_the_first_layer_goes_from_saving_to_the_locked_test(self, world: World) -> None:
        number, second = world.attempt(2.0), world.attempt(1.0)
        (item,) = world.show()["next"]
        assert (item["layer"], item["action"], item["uses"]) == ("prediction", "confirm", "prediction_confirmations")
        old, new, confirm = self._parsed(item)
        assert [old.command, new.command, confirm.command] == ["save-model", "save-model", "confirm"]
        assert (old.number, new.number) == (33, number)
        assert (confirm.incumbent, confirm.model) == (old.folder, new.folder)
        assert confirm.new_ledger and confirm.holdout_dir and confirm.portfolio_confirmation_dir
        world.confirm(world.id(number))
        (item,) = world.show()["next"]
        assert (item["action"], item["name"], item["uses"]) == ("locked_test", f"attempt {number}", "locked_tests")
        (locked,) = self._parsed(item)
        # 확인한 그 모델 폴더와 시도 33의 폴더를 준다.
        assert locked.command == "holdout-prediction" and locked.new_ledger
        assert (locked.model, locked.incumbent) == (confirm.model, confirm.incumbent)
        world.lock(world.id(number))
        (item,) = world.show()["next"]
        assert (item["action"], item["commands"], item["uses"]) == ("use_prediction", [], None)
        assert item["guide"] == "Deploy.md 13.7.4"
        world.targets("2027-01-04", number, 1, used="full")
        (item,) = world.show()["next"]
        assert (item["action"], item["name"]) == ("confirm", f"attempt {second}")
        assert not self._parsed(item)[-1].new_ledger
        assert "skip" in item["fill_in"][f"MODEL_{second}"]

    def test_two_accepted_predictions_do_not_take_turns(self, world: World) -> None:
        low, high, third = world.attempt(1.0), world.attempt(2.0), world.attempt(0.6)
        for number in (low, high):
            world.confirm(world.id(number), day=NOW - timedelta(days=100))
            world.lock(world.id(number))
        world.targets("2027-01-04", 33, 1)
        # 아직 33을 쓰면 고르기의 m이 큰 것 하나다.
        assert [(item["action"], item["name"]) for item in world.show()["next"]] == [("use_prediction", f"attempt {high}")]
        for day, number in (("2027-01-05", low), ("2027-01-06", high)):
            world.targets(day, number, 1, used="full")
            assert [(item["action"], item["name"]) for item in world.show()["next"]] == [("confirm", f"attempt {third}")]

    def test_no_room_other_settings_and_missing_returns(self, world: World) -> None:
        number, second = world.attempt(2.0), world.attempt(1.0)
        world.confirm(world.id(number), returns=False)
        # 관문 5가 쓸 수익이 없으면 잠근 시험이 받지 않는다.
        found = world.show()
        assert found["next"][0]["name"] == f"attempt {second}"
        assert found["blocked"] == [
            {"layer": "prediction", "action": "locked_test", "name": f"attempt {number}", "why": "no_returns"}
        ]
        (world.root / "one" / "returns").mkdir()
        (world.root / "one" / "returns" / f"{world.id(number)}.json").write_text("{}", encoding="utf-8")
        assert world.show()["next"][0]["action"] == "locked_test"
        for letter in "123":
            world.lock(letter * 64)
        assert world.show()["next"][0]["action"] == "confirm"
        for letter in "12":
            world.confirm(letter * 64, passed=False, failed=("m",))
        found = world.show()
        assert found["next"] == []
        assert [(item["action"], item["why"]) for item in found["blocked"]] == [
            ("locked_test", "no_room"), ("confirm", "no_room"),
        ]  # fmt: skip
        other = replace(world.settings, holdout_limit=2)
        (world.root / "settings.json").write_text(other.to_json(), encoding="utf-8")
        for path in [*(world.root / "one").glob("*.json"), *(world.root / "holdout").glob("*/*.json")]:
            path.unlink()
        found = world.show()
        assert found["next"] == [] and found["blocked"][0]["why"] == "other_settings"

    def test_the_second_layer(self, world: World) -> None:
        candidate = "b" * 64
        world.confirm(candidate, layer=2)
        world.confirm("c" * 64, layer=2, kind="review")
        (row,) = world.show()["layers"]["portfolio"]["candidates"]
        assert (row["stage"], row["next_gate"], row["choosing"]["value"]) == ("confirmed", "locked_test", None)
        assert "not saved" in row["choosing"]["note"] and row["choosing"]["trial_count"] == 40
        (item,) = world.show()["next"]
        saved, locked = self._parsed(item)
        assert (saved.number, saved.folder) == (33, locked.model)
        assert (locked.command, locked.candidate, locked.allocation) == ("holdout-portfolio", candidate, 1)

        def queue(provisional: str | None) -> ExplorationBook:
            line = PortfolioLine(
                passed_on=date(2026, 12, 1), chosen_on=date(2026, 11, 1), review_id=candidate,
                review_version=PORTFOLIO_CRITERIA.version, trial_count=40, provisional=provisional,
            )  # fmt: skip
            waiting = QueuedPortfolio(name="beta", portfolio=_BETA, line=line, queued_on=date(2026, 12, 1))
            book = ExplorationBook(world.root / "allocations")
            book.slot_path.unlink(missing_ok=True)
            book.write(open_slot(world.allocations, 1).add(waiting, date(2026, 12, 1)))
            return book

        # 잠근 시험 앞에 줄에 서 있어도 다음은 잠근 시험이다.
        queue(BEFORE_LOCKED_TEST)
        assert world.rows("portfolio")["beta"]["stage"] == "confirmed"
        assert world.show()["next"][0]["action"] == "locked_test"
        world.lock(candidate, layer=2)
        # 장부에 적고 탐색 자리에 옮기기 앞에 죽었다. 같은 명령을 다시 부르고, 자리는 쓰지 않는다.
        for passed in (True, False):
            if not passed:
                next((world.root / "holdout").glob("*/*.json")).unlink()
                world.lock(candidate, layer=2, passed=False, failed_conditions=["m"])
            (item,) = world.show()["next"]
            (again,) = self._parsed(item)
            assert (item["action"], item["uses"]) == ("record_locked_test", None)
            assert (again.command, again.candidate) == ("holdout-portfolio", candidate)
        for hours, action in ((1, None), (25, "record_locked_test")):
            next((world.root / "holdout").glob("*/*.json")).unlink()
            world.lock(candidate, layer=2, passed=None, day=NOW - timedelta(hours=hours))
            found = world.show()
            assert [item["action"] for item in found["next"]] == [action] * (action is not None)
            assert [item["why"] for item in found["blocked"]] == ["not_finished"] * (action is None)
        next((world.root / "holdout").glob("*/*.json")).unlink()
        world.lock(candidate, layer=2)
        book = queue(None)
        slot = book.read()
        assert slot is not None
        book.write(slot.accept("beta", date(2026, 12, 2), None))
        found = world.show()
        assert found["layers"]["portfolio"]["candidates"][0]["stage"] == "waiting"
        (item,) = found["next"]
        (enter,) = self._parsed(item)
        assert (item["action"], item["uses"], enter.action, enter.market_holidays) == (
            "enter_trial", None, "enter", Path("MARKET_HOLIDAYS_FILE"),
        )  # fmt: skip
        slot = book.read()
        assert slot is not None
        book.write(slot.enter(date(2026, 12, 2), lambda _: 0.1))
        row = world.rows("portfolio")["beta"]
        assert (row["stage"], row["gates"][-1]["status"], row["next_gate"]) == ("trying", "not_yet", None)
        found = world.show()
        assert found["next"] == [] and [item["why"] for item in found["blocked"]] == ["no_days"]
        days = tuple(date(2026, 12, 2) + timedelta(days=step) for step in range(252))
        accounts = AccountDays(
            trial="beta", entered_on=days[0], days=days, with_trial=(SECRET, 0.0) * 126, without_trial=(0.0,) * 252,
            watched=((10, 0),) * 252,  # type: ignore[arg-type]
        )  # fmt: skip
        AccountDaysBook(world.root / "targets").write(accounts)
        before = book.slot_path.read_bytes()
        (item,) = world.show()["next"]
        assert (item["action"], self._parsed(item)[0].action) == ("settle_trial", "settle")
        assert book.slot_path.read_bytes() == before
        running = book.read()
        assert running is not None
        book.write(running.reject("beta", date(2026, 12, 5), "failed gate 4 (m)"))
        (item,) = world.show()["next"]
        assert (item["action"], self._parsed(item)[0].action) == ("withdraw_trial", "withdraw")
        book.write(running.withdraw(date(2026, 12, 6), "까닭"))
        row = world.rows("portfolio")["beta"]
        assert (row["stage"], row["gates"][-1]["failed_conditions"]) == ("failed", ["withdrawn"])
        book.write(running.settle(accounts))
        assert world.rows("portfolio")["beta"]["stage"] == "in_use"

    def test_the_second_layer_is_locked_with_the_predictions_in_use(self, world: World) -> None:
        number = world.attempt(1.0)
        world.confirm(world.id(number), returns=False)
        trial = world.allocation(source=number)
        world.confirm("b" * 64, layer=2)
        saved = self._parsed(world.show(allocation_trial=trial)["next"][0])[0]
        assert saved.number == number  # 예측을 쓰지 않는 전략은 다시 보기가 필요 없다
        choice = PortfolioChoice(strategy="forecast_size").to_document()
        world.confirm("c" * 64, layer=2, name="size2", choice=choice, day=NOW - timedelta(days=1))
        found = world.show(allocation_trial=trial)
        assert found["next"][0]["name"] == "beta"
        assert {"layer": "portfolio", "action": "locked_test", "name": "size2", "why": "needs_review"} in found["blocked"]
        world.confirm("d" * 64, layer=2, name="size2", choice=choice, kind="review", predictions=world.id(number))
        assert world.show(allocation_trial=trial)["next"][0]["name"] == "size2"
        (world.root / "two" / "returns" / f"{'d' * 64}.json").unlink()
        found = world.show(allocation_trial=trial)
        assert {"layer": "portfolio", "action": "locked_test", "name": "size2", "why": "no_returns"} in found["blocked"]

    def test_the_third_layer(self, world: World) -> None:
        low = world.allocation("grpo", mean=0.003, excess=0.001)
        high = world.allocation("grpo", mean=0.002, excess=0.002, rebalance_days=10)
        beaten = world.allocation("grpo", mean=0.009, excess=-0.001, rebalance_days=15)
        world.allocation("grpo", mean=0.009, excess=None, rebalance_days=20)
        better = world.allocation("inverse_volatility", mean=0.004, index=0.002)
        layer = world.show()["layers"]["policy"]
        # 보상이 커도 두 규칙과의 차이의 t값(작은 쪽)으로 세운다. 이기지 못한 것과 재지 않은 것은 줄에 없다.
        assert [row["number"] for row in layer["candidates"]] == [high, low]
        assert (layer["chosen_count"], layer["unmeasured_count"]) == (2, 1)
        assert [(row["stage"], row["gates"][1]["status"]) for row in layer["candidates"]] == [("chosen", "not_yet")] * 2
        value = layer["candidates"][0]["choosing"]["value"]
        assert value["rules_t"] == pytest.approx(4) and value["harder_rule"] == "inverse_volatility"
        # 배우지 않는 규칙은 따로 선다.
        assert [(row["number"], row["stage"], row["gates"][1]["status"]) for row in layer["simple_rules"]] == [
            (better, "accepted", "not_needed"), (1, "accepted", "not_needed"),
        ]  # fmt: skip
        value = layer["simple_rules"][0]["choosing"]["value"]
        assert value["cash_t"] == pytest.approx(40) and value["index_t"] == pytest.approx(2)
        # 지수와의 차이를 저장하기 전의 시도다.
        assert layer["simple_rules"][1]["choosing"]["value"]["index_t"] is None
        # 지금 쓰는 정책은 이기지 못했어도 보이지만, 잠근 시험을 권하지 않는다.
        world.targets("2027-01-04", 33, beaten)
        row = world.rows("policy")[f"allocation attempt {beaten}"]
        assert (row["stage"], row["gates"][0]["failed_conditions"], row["next_gate"]) == ("in_use", ["rules"], None)
        (world.root / "targets" / "2027-01-04.json").unlink()
        # 두 층의 합격 표시가 없으면 강화학습의 일을 내지 않는다.
        found = world.show()
        assert found["next"] == []
        assert found["blocked"] == [
            {"layer": "policy", "action": "two_period_test", "name": f"allocation attempt {high}", "why": "no_trade_gate"}
        ]
        _open_gate(world)
        (item,) = world.show()["next"]
        (test,) = self._parsed(item)
        assert (item["action"], item["uses"], test.command, test.number) == (
            "two_period_test", "locked_tests", "policy-test", high,
        )  # fmt: skip
        setting = AllocationSetting.from_document(world.allocations.read(high).experiment["setting"])
        test_id = PolicyTestRequest(setting=setting, seed_count=2).id(world.id(33), world.settings.id)
        folder = world.root / "policy_tests" / test_id[:12]
        folder.mkdir(parents=True)
        document = {
            "id": test_id, "seed_count": 2, "rounds": {"chosen": 7}, "passed": True, "finished_at": NOW.isoformat(),
            "early": {"passed": True, "reward": SECRET}, "late": {"passed": True, "reward": SECRET},
        }  # fmt: skip
        (folder / "policy_test.json").write_text(json.dumps(document), encoding="utf-8")
        (item,) = world.show()["next"]
        (deploy,) = self._parsed(item)
        assert (item["action"], item["uses"], deploy.number, deploy.rounds, deploy.seed_count) == (
            "deploy_policy", None, high, 7, 2,
        )  # fmt: skip
        world.targets("2027-01-04", 33, high, rule_setting={"rule": "grpo", "predictions": world.id(33)})
        assert all(item["layer"] != "policy" for item in world.show(allocation_trial=high)["now"]["paper"]["unqualified"])
        (folder / "deploy").mkdir()
        (folder / "deploy" / "deploy.json").write_text("{}", encoding="utf-8")
        assert self._parsed(world.show()["next"][0])[0].number == low
        late = document | {"passed": False, "late": {"passed": False}}
        (folder / "policy_test.json").write_text(json.dumps(late), encoding="utf-8")
        row = world.show(targets=world.root / "one" / "returns", allocation_trial=1)["layers"]["policy"]
        assert row is not None
        gate = world.rows("policy")[f"allocation attempt {high}"]["gates"][1]
        assert (gate["status"], gate["failed_conditions"]) == ("failed", ["late"])
        # 장부에 적혔는데 결과가 없으면 시험하지 않은 것으로 보지 않는다.
        setting = AllocationSetting.from_document(world.allocations.read(low).experiment["setting"])
        # 씨앗의 수나 씨앗이 다른 시험도, 다시 낸 같은 설정의 옛 시험도 이 후보의 것이다.
        again = world.allocation("grpo", mean=0.003, seed=5)
        assert again != low
        world.lock(PolicyTestRequest(setting=setting, seed_count=5).id(world.id(33), world.settings.id), passed=None,
                   name=POLICY_MODEL_NAME)  # fmt: skip
        found = world.show()
        row = next(item for item in found["layers"]["policy"]["candidates"] if item["number"] == again)
        assert (row["gates"][1]["failed_conditions"], row["next_gate"]) == (["not_finished"], None)
        assert found["next"] == [] and found["unreadable"] == []

    @pytest.mark.parametrize("rule", ["grpo", "equal_weight"])
    def test_running_the_setting_again_keeps_the_one_in_use(self, world: World, rule: str) -> None:
        # 지금 쓰는 것은 단순한 규칙을 이기지 못했고 앞의 20개 밖이라, 쓰는 것임을 알 때만 보인다.
        used = world.allocation(rule, mean=0.0001, excess=-0.001, rebalance_days=7)
        for days in range(20, 20 + SHOWN_CANDIDATES):
            world.allocation(rule, mean=0.01, rebalance_days=days)
        again = world.allocation(rule, mean=0.0001, excess=-0.002, rebalance_days=7, seed=9)
        assert again != used
        world.targets("2027-01-04", 33, used)
        found = world.show()
        rows = found["layers"]["policy"]["candidates" if rule == "grpo" else "simple_rules"]
        (row,) = (row for row in rows if row["stage"] == "in_use")
        assert (row["number"], row["in_use_number"], found["now"]["paper"]["policy"]["trial"]) == (again, used, used)
        assert all(item["in_use_number"] is None for item in rows if item is not row)

    def test_work_is_found_beyond_the_shown_candidates(self, world: World, settings: ResearchSettings) -> None:
        # 앞의 20개는 연구 설정이 달라 할 수 없고, 21번째만 할 수 있다.
        world.settings = replace(settings, comparison_days=settings.comparison_days + 1)
        for step in range(SHOWN_CANDIDATES):
            world.attempt(3 - 0.1 * step)
            world.allocation("grpo", excess=0.01, rebalance_days=20 + step)
        world.settings = settings
        first, second = world.attempt(0.6), world.allocation("grpo", excess=0.001)
        _open_gate(world)
        found = world.show()
        for layer, number in (("prediction", first), ("policy", second)):
            assert number not in [row["number"] for row in found["layers"][layer]["candidates"]]
        assert [(item["action"], item["name"]) for item in found["next"]] == [
            ("confirm", f"attempt {first}"), ("two_period_test", f"allocation attempt {second}"),
        ]  # fmt: skip
        assert {(item["layer"], item["why"]) for item in found["blocked"]} == {
            ("prediction", "other_settings"), ("policy", "other_settings"),
        }  # fmt: skip

    @pytest.mark.parametrize("excess", [-0.001, 0.0, None])
    def test_a_policy_that_does_not_beat_the_rules_is_not_tested(self, world: World, excess: float | None) -> None:
        trial = world.allocation("grpo", excess=excess)
        _open_gate(world)
        world.targets("2027-01-04", 33, trial)
        found = world.show()
        assert (found["next"], found["blocked"]) == ([], [])
        assert found["layers"]["policy"]["unmeasured_count"] == (excess is None)

    def test_an_unknown_policy_test_stops_a_new_one(self, world: World) -> None:
        world.allocation("grpo")
        _open_gate(world)
        assert world.show()["next"][0]["action"] == "two_period_test"
        world.lock("9" * 64, passed=None, name=POLICY_MODEL_NAME)
        found = world.show()
        assert found["next"] == []
        assert found["unreadable"] == [{"name": "policy_tests", "why": "unmatched_records", "count": 1}]


def _queue(world: World, *, accepted: bool) -> None:
    """beta(b…)를 줄에 세운다. accepted면 잠근 시험의 결과까지 옮긴 것이다."""
    line = PortfolioLine(
        passed_on=date(2026, 12, 1), chosen_on=date(2026, 11, 1), review_id="b" * 64,
        review_version=PORTFOLIO_CRITERIA.version, trial_count=40, provisional=BEFORE_LOCKED_TEST,
    )  # fmt: skip
    waiting = QueuedPortfolio(name="beta", portfolio=_BETA, line=line, queued_on=date(2026, 12, 1))
    slot = open_slot(world.allocations, 1).add(waiting, date(2026, 12, 1))
    ExplorationBook(world.root / "allocations").write(slot.accept("beta", date(2027, 1, 4), None) if accepted else slot)


@pytest.mark.parametrize("used", ["33", "accepted", "nothing"])
@pytest.mark.parametrize("full", [False, True])
def test_work_never_disappears_silently(
    tmp_path: Path, settings: ResearchSettings, experiment: Callable, used: str, full: bool
) -> None:
    """층마다의 상태를 두루 짝지어, 할 일이 있는 층은 next나 blocked나 unreadable에 꼭 드러난다.

    할 일이 있는지는 자료의 줄이 아니라 만든 상태로 안다.

    @doc: knowledge/semantic/design/Experiments.md#571-후보를-한눈에-보는-자료
    """
    # 1층: 상태마다 (만들기, 할 일이 있는지). 2층과 3층도 같다.
    firsts = ("chosen", "confirmed", "no_returns", "old_settings", "accepted", "cannot_replace", "failed", "dead")
    seconds = ("none", "confirmed", "queued", "tested", "test_failed", "dead", "recorded", "other_rules", "lost_attempt")
    thirds = ("rule", "fresh", "begun", "stranger", "passed", "deployed")
    base = tmp_path / "base"
    base.mkdir()
    World(base, settings, experiment).allocation()
    for case in range(24):
        first, second, third = firsts[case % 8], seconds[case % 9], thirds[case // 4 % 6]
        shutil.copytree(base, tmp_path / f"{case}")
        world = World(tmp_path / f"{case}", settings, experiment, is_new=False)
        work = set()
        number = world.attempt(1.0)
        other = "other" if first == "old_settings" else None
        if first != "chosen":
            world.confirm(world.id(number), passed=None if first == "dead" else first != "failed",
                          returns=first != "no_returns", settings_id=other)  # fmt: skip
        if first in ("accepted", "cannot_replace"):
            failed = ["holdout_difference"] if first == "cannot_replace" else []
            world.lock(world.id(number), replacement={"failed_conditions": failed})
        in_use = first == "accepted" and used == "accepted"
        if first in ("chosen", "confirmed", "no_returns", "old_settings") or (first == "accepted" and not in_use):
            work.add("prediction")
        if used != "nothing":
            world.targets("2027-01-04", number if used == "accepted" else 33, 1, used="full")
        if second != "none":
            changes = {"rules_version": 0} if second == "other_rules" else {}
            changes |= {"predictions": "9" * 64} if second == "lost_attempt" else {}
            world.confirm("b" * 64, layer=2, **changes)
            work.add("portfolio")
        if second in ("queued", "tested", "test_failed", "recorded"):
            _queue(world, accepted=second == "recorded")
        if second in ("tested", "recorded"):
            world.lock("b" * 64, layer=2)
        elif second == "test_failed":
            world.lock("b" * 64, layer=2, passed=False, failed_conditions=["m"])
        elif second == "dead":
            world.lock("b" * 64, layer=2, passed=None, day=NOW - timedelta(days=2))
        if case // 2 % 2:
            _open_gate(world)
        if third != "rule":
            trial = world.allocation("grpo")
            setting = AllocationSetting.from_document(world.allocations.read(trial).experiment["setting"])
            test_id = PolicyTestRequest(setting=setting).id(world.id(33), settings.id)
            if third in ("begun", "stranger"):
                world.lock(test_id if third == "begun" else "8" * 64, passed=None, name=POLICY_MODEL_NAME)
            elif third in ("passed", "deployed"):
                part = {"passed": True}
                document = {"id": test_id, "seed_count": 3, "rounds": {"chosen": 1}, "early": part, "late": part, **part}
                folder = world.root / "policy_tests" / "x"
                (folder / "deploy").mkdir(parents=True)
                (folder / "policy_test.json").write_text(json.dumps(document), encoding="utf-8")
                if third == "deployed":
                    (folder / "deploy" / "deploy.json").write_text("{}", encoding="utf-8")
            if third not in ("begun", "deployed"):
                work.add("policy")
        if full:
            for letter in "234":
                world.lock(letter * 64)
            for letter in "56":
                world.confirm(letter * 64, passed=False, failed=("m",))
        found = world.show()
        shown = {item["layer"] for item in (*found["next"], *found["blocked"])}
        if _why(found):
            assert _why(found) == {"policy_tests": "unmatched_records"} and third == "stranger"
            shown.add("policy")
        assert shown == work | ({"policy"} & shown if third == "stranger" else set()), (first, second, third)
        for item in found["next"]:
            TestNext._parsed(item)
            assert not (full and item["uses"] == "locked_tests")


# 칸마다 넣는 깨진 값.
_BROKEN = (float("nan"), float("inf"), "\ud800", None, -1, [], {}, True, "", 10**400)
# 칸마다 열 값을 모두 넣으면 오래 걸려, 칸을 옮겨 가며 하나나 둘씩 넣는다. 1로 바꾸면 모두 넣는다.
_STEP = 7


def _cells(value: Any, path: tuple[Any, ...] = ()) -> list[tuple[Any, ...]]:
    """JSON 문서의 칸마다의 자리. 목록은 첫 값만 본다."""
    items = value.items() if isinstance(value, dict) else list(enumerate(value))[:1] if isinstance(value, list) else ()
    return [place for key, item in items for place in ((*path, key), *_cells(item, (*path, key)))]


def _full_world(world: World, state: str) -> int:
    """세 층에 확인, 잠근 시험, 정책 시험, 탐색 자리가 모두 있는 정상 상태. 쓰는 운용 시도의 번호를 낸다."""
    accepted, _ = world.attempt(2.0), world.attempt(1.0)
    # 볼 것이 없는 옛 시도를 지워 빨리 읽는다.
    for number in range(1, 32):
        shutil.rmtree(world.root / "journal" / f"{number:06d}")
    world.confirm(world.id(accepted))
    world.lock(world.id(accepted), replacement={"failed_conditions": ["m"]})
    trial = world.allocation("grpo", index=0.001)
    world.confirm("b" * 64, layer=2)
    if state != "confirmed":
        _queue(world, accepted=state == "trying")
        world.lock("b" * 64, layer=2)
    if state == "trying":
        book = ExplorationBook(world.root / "allocations")
        book.write(book.read().enter(date(2027, 1, 4), lambda _: 0.1))  # type: ignore[union-attr]
        days = tuple(date(2027, 1, 4) + timedelta(days=step) for step in range(3))
        AccountDaysBook(world.root / "targets").write(AccountDays(
            trial="beta", entered_on=days[0], days=days, with_trial=(0.1,) * 3, without_trial=(0.0,) * 3,
            watched=((10, 0),) * 3,  # type: ignore[arg-type]
        ))  # fmt: skip
    setting = AllocationSetting.from_document(world.allocations.read(trial).experiment["setting"])  # type: ignore[index]
    part = {"passed": True}
    test_id = PolicyTestRequest(setting=setting).id(world.id(33), world.settings.id)
    document = {"id": test_id, "seed_count": 3, "rounds": {"chosen": 1}, "early": part, "late": part, **part, "finished_at": NOW.isoformat()}
    (world.root / "policy_tests" / "x").mkdir(parents=True)
    (world.root / "policy_tests" / "x" / "policy_test.json").write_text(json.dumps(document), encoding="utf-8")
    _open_gate(world)
    world.targets("2027-01-01", 33, 1)
    more: dict[str, Any] = {"choices": setting.choices(), "rule_setting": {"rule": "grpo", "values": {}}}
    if state == "trying":
        more["choices"]["beta"] = {**_BETA.resolved(), "candidate_id": "b" * 64}
        more |= {"choices_without_trial": setting.choices(), "exploration": {"trial": "beta"}}
    world.targets("2027-01-04", accepted, trial, tuple(more["choices"]), used="full", **more)
    return trial


@pytest.mark.parametrize("state", ["confirmed", "queued", "trying"])
def test_no_broken_cell_stops_the_view(world: World, state: str) -> None:
    """정상 상태의 기록마다 칸 하나를 깨진 값으로 바꿔도 예외가 없고, 다른 층은 그대로 보인다.

    @doc: knowledge/semantic/design/Experiments.md#571-후보를-한눈에-보는-자료
    """
    _full_world(world, state)
    normal = world.show()
    assert normal["unreadable"] == [] and None not in normal["layers"].values()
    bundle = read_bundle(json.loads((world.root / "targets" / "2027-01-04.json").read_text(encoding="utf-8")))
    turn, problems = itertools.count(), []
    for path in sorted(world.root.rglob("*.json")):
        text = path.read_text(encoding="utf-8")
        for cell in _cells(json.loads(text)):
            for bad in _BROKEN[next(turn) % _STEP :: _STEP]:
                document = json.loads(text)
                place = document
                for key in cell[:-1]:
                    place = place[key]
                place[cell[-1]] = bad
                path.write_text(json.dumps(document), encoding="utf-8")
                try:
                    world.show()
                    judge_bundles(world.sources(), {date(2027, 2, 1): bundle})
                except Exception as error:  # noqa: BLE001 - 자리를 모두 모아 보인다
                    problems.append(f"{path.relative_to(world.root)} {cell} {str(bad)[:9]}: {error!r}"[:200])
        path.write_text(text, encoding="utf-8")
    assert next(turn) > 300 and problems == []


@pytest.mark.parametrize(("file", "cell", "bad", "name"), [
    ("journal/000034/proposal.json", "experiment", None, "journal"),
    ("journal/000034/proposal.json", "experiment", [], "journal"),
    ("journal/000034/proposal.json", "experiment_id", 3, "journal"),
    ("journal/000034/proposal.json", "settings_id", [], "journal"),
    ("allocations/000002/proposal.json", "settings_id", 3, "allocations"),
    ("targets/2027-01-04.json", "experiment_id", "", "targets"),
    ("targets/2027-01-04.json", "experiment_id", 3, "targets"),
    ("targets/2027-01-04.json", "full_history", [], "targets"),
    ("policy_tests/x/policy_test.json", "seed_count", -1, "policy_tests"),
    ("policy_tests/x/policy_test.json", "seed_count", 10**9, "policy_tests"),
])  # fmt: skip
def test_a_broken_cell_is_named(world: World, file: str, cell: str, bad: object, name: str) -> None:
    """형식이 틀린 칸이 있는 기록의 이름이 unreadable에 있다.

    @doc: knowledge/semantic/design/Experiments.md#571-후보를-한눈에-보는-자료
    """
    _full_world(world, "queued")
    path = world.root / file
    path.write_text(json.dumps(json.loads(path.read_text(encoding="utf-8")) | {cell: bad}), encoding="utf-8")
    found = world.show()
    counted = name in ("journal", "allocations")
    assert {"name": name, "why": "broken_records" if counted else "broken", "count": 1 if counted else None} in found["unreadable"]


@pytest.mark.parametrize("rule", ["grpo", "equal_weight"])
def test_a_huge_result_is_one_broken_record(world: World, rule: str) -> None:
    """셈이 넘치는 큰 수는 그 기록만 깨진 것이다.

    @doc: knowledge/semantic/design/Experiments.md#571-후보를-한눈에-보는-자료
    """
    trial = world.allocation(rule, rebalance_days=9)
    path = world.root / "allocations" / f"{trial:06d}" / "result.json"
    document = json.loads(path.read_text(encoding="utf-8"))
    document["result"]["allocation"]["net_return"] = {"mean": 10**400, "error": 0.1}
    path.write_text(json.dumps(document), encoding="utf-8")
    found = world.show()
    assert found["unreadable"] == [{"name": "allocations", "why": "broken_records", "count": 1}]
    assert [row["number"] for row in found["layers"]["policy"]["simple_rules"]] == [1]


def _edit(path: Path, change: Callable[[dict], object]) -> None:
    document = json.loads(path.read_text(encoding="utf-8"))
    change(document)
    path.write_text(json.dumps(document), encoding="utf-8")


def test_rules_changed_is_only_about_the_candidate(world: World) -> None:
    """그 후보 자신의 전략을 풀지 못할 때만 rules_changed다. 못 푸는 다시 보기는 없는 것으로 본다.

    @doc: knowledge/semantic/design/Experiments.md#571-후보를-한눈에-보는-자료
    """
    number = world.attempt(1.0)
    world.confirm(world.id(number), returns=False)
    trial = world.allocation(source=number)
    choice = PortfolioChoice(strategy="forecast_size").to_document()
    world.confirm("c" * 64, layer=2, name="size2", choice=choice)
    world.confirm("d" * 64, layer=2, name="size2", choice=choice, kind="review", predictions=world.id(number))

    def shown() -> list[str]:
        found = world.show(allocation_trial=trial)
        return [item["action"] for item in found["next"] if item["layer"] == "portfolio"] + [
            item["why"] for item in found["blocked"] if item["layer"] == "portfolio"
        ]

    assert shown() == ["locked_test"]
    # 명령은 다시 보기를 후보 ID로 찾아 그 전략을 풀지 않는다.
    review = world.root / "two" / f"{'d' * 64}.json"
    _edit(review, lambda item: item["portfolio"].update(choice={}))
    assert shown() == ["locked_test"]
    _edit(review, lambda item: item["portfolio"].update(resolved=None))
    assert shown() == ["needs_review"]
    _edit(world.root / "two" / f"{'c' * 64}.json", lambda item: item["portfolio"].update(choice={}))
    assert shown() == ["rules_changed"]


@pytest.mark.parametrize(("folder", "name", "layer"), [
    ("one", "prediction_confirmations", "prediction"), ("two", "portfolio_confirmations", "portfolio"),
])  # fmt: skip
def test_returns_whose_files_cannot_be_seen(world: World, folder: str, name: str, layer: str) -> None:
    """이름만 읽을 수 있는 수익 폴더(444)는 그 장부를 읽지 못한 것이고, 나머지는 보인다.

    @doc: knowledge/semantic/design/Experiments.md#571-후보를-한눈에-보는-자료
    """
    _full_world(world, "confirmed")
    returns = world.root / folder / "returns"
    returns.chmod(0o444)
    try:
        found = world.show()
    finally:
        returns.chmod(0o755)
    assert _why(found) == {name: "broken"}
    assert [key for key, value in found["layers"].items() if value is None] == [layer]
    assert found["blocked"] == [] or all(item["why"] != "rules_changed" for item in found["blocked"])


def test_a_trial_that_is_not_in_the_records_is_unknown(world: World) -> None:
    """번호가 기록에 없으면 equal_weight여도 모른다. 신청이 깨진 equal_weight는 모자란 것이 없다.

    @doc: knowledge/semantic/design/Experiments.md#571-후보를-한눈에-보는-자료
    """

    def reasons(**changes: object) -> list[str]:
        paper = world.show(**changes)["now"]["paper"]
        return [item["reason"] for item in paper["unqualified"] if item["layer"] == "policy"]

    path = world.root / "targets" / "2027-01-04.json"
    world.targets("2027-01-04", 33, 1)
    assert reasons() == [] and reasons(allocation_trial=9) == ["unknown"]
    _edit(world.root / "allocations" / "000001" / "proposal.json", lambda item: item.update(settings_id=3))
    assert reasons() == []
    _edit(path, lambda item: item["allocation"].update(trial=9))
    assert reasons() == ["unknown"]


@pytest.mark.parametrize("bad", ["40", None, -1, True, "\ud800", [], 1.5])
def test_a_broken_trial_count_is_one_broken_record(world: World, bad: object) -> None:
    """2층 확인의 시도 수가 틀리면 그 기록만 센다. 자리는 쓴 것이고, 쓰는 전략을 확인한 적 없다고 하지 않는다.

    @doc: knowledge/semantic/design/Experiments.md#571-후보를-한눈에-보는-자료
    """
    world.confirm("b" * 64, layer=2)
    world.confirm("c" * 64, layer=2, name="top")
    world.targets("2027-01-04", 33, 1)
    _edit(world.root / "two" / f"{'c' * 64}.json", lambda item: item["portfolio"].update(trial_count=bad))
    found = world.show()
    assert found["unreadable"] == [{"name": "portfolio_confirmations", "why": "broken_records", "count": 1}]
    layer = found["layers"]["portfolio"]
    assert ([row["name"] for row in layer["candidates"]], layer["broken_count"]) == (["beta", "size", "wide"], 1)
    assert found["slots"]["portfolio_confirmations"]["used"] == 2


@pytest.mark.parametrize("bad", [3, "", "grpo", None, [], True])
def test_a_broken_harder_rule_is_one_broken_record(world: World, bad: object) -> None:
    """3층에서 견준 규칙의 이름이 틀리면 그 기록만 센다.

    @doc: knowledge/semantic/design/Experiments.md#571-후보를-한눈에-보는-자료
    """
    good, trial = world.allocation("grpo"), world.allocation("grpo", rebalance_days=9)
    path = world.root / "allocations" / f"{trial:06d}" / "result.json"
    _edit(path, lambda item: item["result"]["allocation"].update(excess_rule=bad))
    found = world.show()
    assert found["unreadable"] == [{"name": "allocations", "why": "broken_records", "count": 1}]
    assert [row["number"] for row in found["layers"]["policy"]["candidates"]] == [good]


def test_a_broken_proposal_in_use_is_unknown(world: World) -> None:
    """쓰는 운용 시도의 신청을 풀지 못하면 3층의 자격을 모르고, 1층은 그대로 보인다.

    @doc: knowledge/semantic/design/Experiments.md#571-후보를-한눈에-보는-자료
    """
    trial = _full_world(world, "queued")
    path = world.root / "allocations" / f"{trial:06d}" / "proposal.json"
    text = path.read_text(encoding="utf-8")
    normal = world.show()
    for cell, bad in (
        (("experiment",), None), (("experiment", "setting"), []), (("experiment", "predictions"), ""),
        (("experiment", "setting", "format"), "later"), (("experiment", "setting", "risk_aversion"), 10**400),
        (("experiment", "predictions", "experiment_id"), 3), (("settings_id",), []),
    ):  # fmt: skip
        document = json.loads(text)
        place = document
        for key in cell[:-1]:
            place = place[key]
        place[cell[-1]] = bad
        path.write_text(json.dumps(document), encoding="utf-8")
        found = world.show()
        assert found["unreadable"][0] == {"name": "allocations", "why": "broken_records", "count": 1}, cell
        reasons = [item["reason"] for item in found["now"]["paper"]["unqualified"] if item["layer"] == "policy"]
        assert reasons == ["unknown"], cell
        assert found["layers"]["prediction"] == normal["layers"]["prediction"]
        assert found["layers"]["policy"]["candidates"] == []


def test_command(world: World, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture) -> None:
    """명령은 같은 JSON을 내고 아무것도 쓰지 않는다. 읽지 못한 쪽이 있어도 0이다.

    @doc: knowledge/semantic/design/Experiments.md#571-후보를-한눈에-보는-자료
    """
    world.confirm(world.id(world.attempt(1.0)))
    world.targets("2027-01-04", 33, 1)
    before = {path: path.stat().st_mtime_ns for path in world.root.rglob("*")}
    monkeypatch.setenv("ROBOFRAMEWORK_ALLOCATION_TRIAL", "1")
    common = ["--journal-dir", str(world.root / "journal")]
    folders = [
        "--settings", str(world.root / "settings.json"), "--confirmation-dir", str(world.root / "one"),
        "--portfolio-confirmation-dir", str(world.root / "two"), "--holdout-dir", str(world.root / "holdout"),
    ]  # fmt: skip
    assert main(["catalog", "candidates", *common, *folders]) == 0
    found = json.loads(capsys.readouterr().out)
    assert found["unreadable"] == [] and found["now"]["paper"]["prediction"]["number"] == 33
    assert set(found) == {"created_at", "quarter", "now", "next", "layers", "slots", "blocked", "unreadable"}
    assert main(["catalog", "candidates", *common]) == 0
    assert set(_why(json.loads(capsys.readouterr().out)).values()) == {"not_given"}
    assert {path: path.stat().st_mtime_ns for path in world.root.rglob("*")} == before
    assert main(["catalog", "candidates", "3", *common]) == 2
    assert main(["catalog", "list", *common, *folders]) == 2


class TestBundles:
    """날마다의 묶음의 자격: 층마다의 까닭, 그날 앞에 끝난 기록, 다시 보기, 모름.

    @doc: knowledge/semantic/design/Experiments.md#572-묶음의-자격을-날마다-보기
    """

    # 확인은 12월 1일, 잠근 시험은 9일에 시작해 10일에 판정했다.
    CONFIRMED, LOCKED = datetime(2026, 12, 1, 3, tzinfo=UTC), datetime(2026, 12, 9, 3, tzinfo=UTC)

    @pytest.fixture
    def accepted(self, world: World) -> int:
        """12월 10일에 합격한 1층."""
        number = world.attempt(1.0)
        world.confirm(world.id(number), day=self.CONFIRMED)
        world.lock(world.id(number), day=self.LOCKED, judged_on="2026-12-10")
        return number

    def _bundle(self, world: World, number: int | None, trial: int | None = 1, **more: object) -> Bundle:
        if trial is not None and not more:
            setting = AllocationSetting.from_document(world.allocations.read(trial).experiment["setting"])  # type: ignore[index]
            more = {"choices": setting.choices()}
        names = tuple(more.get("choices", _PORTFOLIOS))  # type: ignore[arg-type]
        world.targets("2026-12-31", number, trial, names, used="full", **more)
        return read_bundle(json.loads((world.root / "targets" / "2026-12-31.json").read_text(encoding="utf-8")))

    def _judge(self, world: World, bundle: Bundle, day: str = "2027-02-01", **changes: object) -> Eligibility:
        found = date.fromisoformat(day)
        return judge_bundles(world.sources(**changes), {found: bundle})[found]

    def _reasons(self, found: Eligibility) -> list[tuple[str, str, str | None]]:
        return [(item.layer, item.reason, item.source) for item in found.shortfalls]

    def test_only_the_records_before_the_day_count(self, world: World, accepted: int) -> None:
        bundle = self._bundle(world, accepted)
        days = [date(2026, 12, day) for day in (1, 2, 3, 10, 11, 12)]
        found = judge_bundles(world.sources(), dict.fromkeys(days, bundle))
        # 10일에 판정한 것은 11일의 목표부터다.
        assert [found[day].is_qualified for day in days] == [False] * 4 + [True] * 2
        assert found[date(2026, 12, 11)].shortfalls == ()
        assert self._reasons(found[date(2026, 12, 10)]) == [("prediction", "not_accepted", None)]
        # 뒤에 떨어진 기록은 앞의 날을 바꾸지 않고, 시작한 다음 날부터는 돌고 있어도 합격이 아니다.
        world.lock(world.id(accepted), day=NOW, passed=False, failed_conditions=["m"], judged_on="2027-01-08")
        for day, is_qualified in (("2027-01-04", True), ("2027-01-05", False), ("2027-01-09", False)):
            assert self._judge(world, bundle, day).is_qualified is is_qualified

    def test_records_without_an_end_are_taken_a_day_later(self, world: World) -> None:
        number = world.attempt(1.0)
        # 한국 날짜로 12월 11일에 시작한 확인은 12일에 끝난 것으로 보아 13일의 목표부터 있다.
        world.confirm(world.id(number), day=datetime(2026, 12, 10, 16, tzinfo=UTC))
        world.lock(world.id(number), day=self.LOCKED, judged_on="2026-12-10")
        bundle = self._bundle(world, number)
        assert self._judge(world, bundle, "2026-12-12").is_qualified is False
        assert self._judge(world, bundle, "2026-12-13").is_qualified is True

    def test_the_same_reasons_as_the_view(self, world: World, accepted: int) -> None:
        trial = world.allocation("grpo", portfolios={"beta": _BETA, "top": _PORTFOLIOS["top"]})
        for number, used in ((33, trial), (accepted, trial), (accepted, 1), (None, None)):
            found = self._judge(world, self._bundle(world, number, used))
            shown = world.show()["now"]["paper"]["unqualified"]
            assert [(item.layer, item.name, item.reason) for item in found.shortfalls] == [
                (item["layer"], item["name"], item["reason"]) for item in shown
            ]
            assert found.is_qualified is (not shown)
        world.targets("2026-12-31", accepted, 1)
        assert "not_full_history" in [item["reason"] for item in world.show()["now"]["paper"]["unqualified"]]

    def test_the_second_layer_and_its_review(self, world: World, accepted: int) -> None:
        score = PortfolioChoice(strategy="forecast_size")
        assert score.build(1).uses_forecast and not _BETA.build(1).uses_forecast
        choices = {
            "a": {**score.resolved(), "candidate_id": "a" * 64},
            "b": {**_BETA.resolved(), "candidate_id": "b" * 64},
        }
        bundle = self._bundle(world, accepted, choices=choices)
        assert self._reasons(self._judge(world, bundle)) == [("portfolio", "not_accepted", None)] * 2
        for candidate, choice in (("a" * 64, score), ("b" * 64, _BETA)):
            world.confirm(candidate, layer=2, name=candidate[0], choice=choice.to_document(), day=self.CONFIRMED)
            world.lock(candidate, layer=2, day=self.LOCKED, judged_on="2026-12-10")
        # 시도 33의 예측으로 확인했다. 예측을 쓰지 않는 것은 다시 보지 않는다.
        found = self._judge(world, bundle)
        assert (found.is_qualified, [(item.name, item.reason) for item in found.shortfalls]) == (False, [("a", "needs_review")])
        assert [item["reason"] for item in world.show()["now"]["paper"]["unqualified"]] == ["needs_review"]
        review = {"layer": 2, "kind": "review", "choice": score.to_document(), "day": NOW}
        world.confirm("c" * 64, predictions=world.id(33), **review)
        world.confirm("d" * 64, predictions=world.id(accepted), passed=False, failed=("m",), **review)
        assert self._judge(world, bundle).is_qualified is False
        world.confirm("e" * 64, predictions=world.id(accepted), **review)
        assert self._judge(world, bundle).is_qualified is True
        # 다시 보기를 지난 날보다 앞은 그대로 모자란다.
        assert self._judge(world, bundle, "2027-01-05").is_qualified is False
        assert self._judge(world, bundle, "2027-01-06").is_qualified is True
        # 처음부터 있던 것이면 같은 전략의 합격을 이름과 관계없이 찾는다.
        for strategy, is_qualified in ((_BETA, True), (PortfolioChoice(strategy="low_beta", parameters={"slots": 7}), False)):
            choices = {"other": {**strategy.resolved(), "candidate_id": None}}
            assert self._judge(world, self._bundle(world, accepted, choices=choices)).is_qualified is is_qualified
        # 처음의 셋과 같은 전략이어도 후보로 들어온 것이면 합격이 있어야 한다.
        choices = {"top": {**_PORTFOLIOS["top"].resolved(), "candidate_id": "f" * 64}}
        assert self._judge(world, self._bundle(world, accepted, choices=choices)).is_qualified is False

    def test_a_strategy_changed_after_it_passed(self, world: World, accepted: int) -> None:
        """합격한 뒤 규칙의 판이나 값이 바뀐 전략과, 처음 정한 값이 아닌 처음의 셋은 합격한 것이 아니다."""

        def reasons(choice: PortfolioChoice, candidate: str | None) -> list[str]:
            choices = {"p": {**choice.resolved(), "candidate_id": candidate}}
            found = self._judge(world, self._bundle(world, accepted, choices=choices))
            shown = [item["reason"] for item in world.show()["now"]["paper"]["unqualified"]]
            assert [item.reason for item in found.shortfalls] == shown
            return shown

        assert {name: PortfolioChoice(strategy=name).resolved() for name in FIRST_STRATEGIES} == {
            name: {"strategy": name, **values} for name, values in FIRST_STRATEGIES.items()
        }
        top = PortfolioChoice(strategy="cost_aware_top_equal", parameters={"slots": 9})
        slow = PortfolioChoice(strategy="market_wide", settings={"speed": 0.5})
        assert reasons(PortfolioChoice(strategy="cost_aware_top_equal", parameters={"slots": 20}), None) == []
        assert reasons(top, None) == reasons(slow, None) == ["not_accepted"]
        world.confirm("a" * 64, layer=2, choice=slow.to_document(), day=self.CONFIRMED)
        world.lock("a" * 64, layer=2, day=self.LOCKED)
        assert reasons(slow, None) == reasons(slow, "a" * 64) == []
        # 합격한 것과 다른 값을 돌렸다.
        assert reasons(PortfolioChoice(strategy="market_wide", settings={"speed": 0.25}), "a" * 64) == ["rules_changed"]
        path = world.root / "two" / f"{'a' * 64}.json"
        _edit(path, lambda item: item["portfolio"].update(rules_version=PORTFOLIO_RULES_VERSION - 1))
        assert reasons(slow, None) == reasons(slow, "a" * 64) == ["rules_changed"]
        # 옛 판의 다시 보기도 쓰지 않는다.
        world.confirm("b" * 64, layer=2, choice=top.to_document(), day=self.CONFIRMED)
        world.lock("b" * 64, layer=2, day=self.LOCKED)
        review = {"layer": 2, "kind": "review", "choice": top.to_document(), "predictions": world.id(accepted)}
        world.confirm("c" * 64, rules_version=PORTFOLIO_RULES_VERSION - 1, **review)
        assert reasons(top, "b" * 64) == ["needs_review"]
        world.confirm("d" * 64, **review)
        assert reasons(top, "b" * 64) == []

    @pytest.mark.parametrize("bad", [None, 3, "soon", "missing"])
    def test_the_view_does_not_know_a_test_without_its_day(self, world: World, accepted: int, bad: object) -> None:
        """판정한 날을 읽을 수 없으면 한눈 보기와 날마다의 판정이 모두 모른다."""

        def spoil(place: dict, name: str) -> None:
            place.pop(name, None) if bad == "missing" else place.update({name: bad})

        trial = world.allocation("grpo", source=accepted)
        setting = AllocationSetting.from_document(world.allocations.read(trial).experiment["setting"])  # type: ignore[index]
        policy = {"rule": "grpo", "predictions": world.id(accepted)}
        bundle = self._bundle(world, accepted, trial, choices=setting.choices(), rule_setting=policy)
        part = {"passed": True}
        document = {
            "id": PolicyTestRequest(setting=setting).id(world.id(accepted), world.settings.id), "seed_count": 3,
            "rounds": {"chosen": 1}, "early": part, "late": part, "passed": True, "finished_at": "2026-12-13T16:00:00+00:00",
        }  # fmt: skip
        path = world.root / "policy_tests" / "x" / "policy_test.json"
        path.parent.mkdir(parents=True)
        path.write_text(json.dumps(document), encoding="utf-8")
        assert world.show()["now"]["paper"]["unqualified"] == [] and self._judge(world, bundle).is_qualified is True
        _edit(path, lambda item: spoil(item, "finished_at"))
        locked = next((world.root / "holdout").glob("*/*.json"))
        for layers in (["policy"], ["prediction", "policy"]):
            shown = world.show()["now"]["paper"]["unqualified"]
            assert [(item["layer"], item["reason"]) for item in shown] == [(layer, "unknown") for layer in layers]
            assert self._judge(world, bundle).is_qualified is None
            _edit(locked, lambda item: spoil(item["measures"], "judged_on"))

    @pytest.mark.parametrize("change", [{"passed": False}, {"early": {"passed": False}}, {"late": {"passed": False}}])
    def test_a_policy_test_that_does_not_match_its_periods(self, world: World, change: dict) -> None:
        _full_world(world, "queued")
        _edit(world.root / "policy_tests" / "x" / "policy_test.json", lambda item: item.update(change))
        assert _why(world.show()) == {"policy_tests": "broken"}

    def test_a_policy_counts_after_its_two_period_test(self, world: World, accepted: int) -> None:
        trial = world.allocation("grpo", source=accepted)
        setting = AllocationSetting.from_document(world.allocations.read(trial).experiment["setting"])  # type: ignore[index]
        policy = {"rule": "grpo", "predictions": world.id(accepted)}
        bundle = self._bundle(world, accepted, trial, choices=setting.choices(), rule_setting=policy)
        assert self._reasons(self._judge(world, bundle)) == [("policy", "not_tested", None)]
        test_id = PolicyTestRequest(setting=setting).id(world.id(accepted), world.settings.id)
        world.lock(test_id, day=self.LOCKED, name=POLICY_MODEL_NAME)
        part = {"passed": True}
        document = {"id": test_id, "seed_count": 3, "rounds": {"chosen": 1}, "early": part, "late": part, **part}
        path = world.root / "policy_tests" / "x" / "policy_test.json"
        path.parent.mkdir(parents=True)
        path.write_text(json.dumps(document | {"finished_at": "2026-12-13T16:00:00+00:00"}), encoding="utf-8")
        assert self._judge(world, bundle, "2026-12-14").is_qualified is False
        assert self._judge(world, bundle, "2026-12-15").is_qualified is True
        # 정책은 지금 1층의 예측으로 배우고 시험한 것이어야 한다. 돌아간 길이는 같은 1층이다.
        assert self._judge(world, replace(bundle, is_full_history=False, is_reverted=True)).is_qualified is True
        for changed, reasons in (
            (replace(bundle, rule_setting=policy | {"predictions": world.id(33)}), [("other_predictions", None)]),
            (replace(bundle, rule_setting=None), [("unknown", "targets")]),
            (replace(bundle, rule_setting={"rule": "grpo"}), [("unknown", "targets")]),
            (replace(bundle, trial=world.allocation("grpo")), [("other_predictions", None), ("not_tested", None)]),
            (replace(bundle, trial=world.allocation("grpo"), rule_setting=None),
             [("other_predictions", None), ("not_tested", None)]),
            # 단순한 규칙에는 보지 않는다.
            (replace(bundle, trial=1, rule="equal_weight", rule_setting={"rule": "equal_weight"}), []),
        ):  # fmt: skip
            found = self._judge(world, changed)
            assert [(item.reason, item.source) for item in found.shortfalls] == reasons
        world.targets("2026-12-31", accepted, trial, used="full", choices=setting.choices(),
                      rule_setting=policy | {"predictions": world.id(33)})  # fmt: skip
        assert [item["reason"] for item in world.show()["now"]["paper"]["unqualified"]] == ["other_predictions"]
        # 앞날에 끝났다고 적힌 시험은 한눈 보기에서도 끝나지 않은 것이다.
        world.targets("2026-12-31", accepted, trial, used="full", choices=setting.choices(), rule_setting=policy)
        for finished, reasons in (("2027-01-04T01:00:00+00:00", []), ("2027-01-05T01:00:00+00:00", ["not_tested"])):
            path.write_text(json.dumps(document | {"finished_at": finished}), encoding="utf-8")
            assert [item["reason"] for item in world.show()["now"]["paper"]["unqualified"]] == reasons
        # 끝난 때를 모르면 그날의 자격도 모른다.
        path.write_text(json.dumps(document), encoding="utf-8")
        found = self._judge(world, bundle)
        assert (found.is_qualified, self._reasons(found)) == (None, [("policy", "unknown", "policy_tests")])

    def test_the_side_without_the_tested_candidate(self, world: World, accepted: int) -> None:
        first = AllocationSetting(rule="equal_weight", portfolios=_PORTFOLIOS).choices()
        beta = {"beta": {**_BETA.resolved(), "candidate_id": "b" * 64}}
        shown = {name: item for name, item in first.items() if name != "wide"} | beta
        more = {"choices": shown, "choices_without_trial": first, "exploration": {"trial": "beta"}}
        bundle = self._bundle(world, accepted, **more)
        assert bundle.portfolios.keys() == _PORTFOLIOS.keys()
        assert self._judge(world, bundle).is_qualified is True
        paper = world.show(allocation_trial=None)["now"]["paper"]
        assert paper["unqualified"] == []
        assert {item["name"]: item["status"] for item in paper["portfolios"]} == {
            "beta": "trying", "size": "initial", "top": "initial",
        }  # fmt: skip
        # 남기로 한 뒤에는 그것이 든 묶음이다.
        kept = self._bundle(world, accepted, choices=shown)
        assert self._reasons(self._judge(world, kept)) == [("portfolio", "not_accepted", None)]
        assert world.show(allocation_trial=None)["now"]["paper"]["portfolios"][0]["status"] == "kept"

    def test_what_is_not_known(self, world: World, accepted: int) -> None:
        bundle = self._bundle(world, accepted, choices={"b": {**_BETA.resolved(), "candidate_id": "b" * 64}})
        for name, layers in (
            ("prediction_confirmations", ["prediction"]),
            ("portfolio_confirmations", ["portfolio"]),
            ("locked_tests", ["prediction", "portfolio"]),
        ):
            missing = [item for item in self._judge(world, bundle, **{name: None}).shortfalls if item.reason == "unknown"]
            assert [(item.layer, item.source) for item in missing] == [(layer, name) for layer in layers]
        found = self._judge(world, self._bundle(world, accepted), allocations=world.root / "typo", allocation_trial=None)
        assert (found.is_qualified, self._reasons(found)) == (None, [("policy", "unknown", "allocations")])
        # 선택을 적지 않은 옛 파일이다. 시험 중이던 후보는 뺀 쪽에 없다.
        world.targets("2026-12-30", accepted, 1, ("beta", "top"), used="full", exploration={"trial": "beta"})
        old = read_bundle(json.loads((world.root / "targets" / "2026-12-30.json").read_text(encoding="utf-8")))
        assert dict(old.portfolios) == {"top": None}
        found = self._judge(world, old)
        assert (found.is_qualified, self._reasons(found)) == (None, [("portfolio", "unknown", "targets")])
        # 뚜렷이 모자란 것이 있으면 다른 것을 몰라도 자격이 없다.
        assert self._judge(world, replace(old, is_full_history=False)).is_qualified is False
        path = next((world.root / "holdout").glob("*/*.json"))
        _edit(path, lambda item: item["measures"].update(judged_on="soon"))
        found = self._judge(world, self._bundle(world, accepted))
        assert (found.is_qualified, self._reasons(found)) == (None, [("prediction", "unknown", "locked_tests")])

    def test_a_test_dated_in_the_future_is_not_finished(self, world: World, accepted: int) -> None:
        self._bundle(world, accepted)
        path = next((world.root / "holdout").glob("*/*.json"))
        for day, reasons in (("2027-01-04", []), ("2027-01-05", ["not_accepted"])):
            _edit(path, lambda item, day=day: item["measures"].update(judged_on=day))
            assert [item["reason"] for item in world.show()["now"]["paper"]["unqualified"]] == reasons

    def test_a_model_that_went_back_to_the_tested_length(self, world: World, accepted: int) -> None:
        choices = AllocationSetting(rule="equal_weight", portfolios=_PORTFOLIOS).choices()
        for used, is_qualified in (("full", True), ("tested", True), (None, False)):
            world.targets("2026-12-31", accepted, 1, used=used, choices=choices)
            bundle = read_bundle(json.loads((world.root / "targets" / "2026-12-31.json").read_text(encoding="utf-8")))
            assert (bundle.is_full_history, bundle.is_reverted) == (used == "full", used == "tested")
            assert self._judge(world, bundle).is_qualified is is_qualified
            assert (world.show()["now"]["paper"]["unqualified"] == []) is is_qualified

    def test_the_same_bundle_with_another_trial_number(self, world: World, accepted: int) -> None:
        choices = AllocationSetting(rule="equal_weight", portfolios=_PORTFOLIOS).choices()
        setting = {"rule": "equal_weight", "values": {"cash_share": "0"}, "rebalance_days": 5}
        one = self._bundle(world, accepted, 1, choices=choices, rule_setting=setting)
        two = self._bundle(world, accepted, world.allocation(), choices=choices, rule_setting=dict(setting))
        assert one.trial != two.trial and one.is_same(two) is True
        kept = {name: item | {"candidate_id": "b" * 64} for name, item in choices.items()}
        assert one.is_same(self._bundle(world, accepted, 1, choices=kept, rule_setting=setting)) is True
        named = {f"new {name}": choices[name] for name in reversed(choices)}
        assert one.is_same(self._bundle(world, accepted, 1, choices=named, rule_setting=setting)) is True
        twice = {"a": choices["top"], "b": choices["top"], "c": choices["wide"]}
        two = self._bundle(world, accepted, 1, choices=twice, rule_setting=setting)
        # 같은 전략이 둘이면 둘로 센다.
        assert two.is_same(self._bundle(world, accepted, 1, choices=twice | {"b": choices["wide"]}, rule_setting=setting)) is False
        slower = choices | {"top": PortfolioChoice(strategy="cost_aware_top_equal", parameters={"slots": 9}).resolved()
                            | {"candidate_id": None}}  # fmt: skip
        for other in (
            replace(one, experiment_id="9" * 64),
            replace(one, is_full_history=False, is_reverted=True),
            replace(one, trial=None, rule=None, rule_setting=None),
            replace(one, portfolios={name: item for name, item in one.portfolios.items() if name != "top"}),
            self._bundle(world, accepted, 1, choices=twice, rule_setting=setting),
            self._bundle(world, accepted, 1, choices=slower, rule_setting=setting),
            self._bundle(world, accepted, 1, choices=choices, rule_setting=setting | {"rebalance_days": 6}),
        ):
            assert one.is_same(other) is False and other.is_same(one) is False
        short = replace(one, is_full_history=False)
        assert short.is_same(replace(short, is_reverted=True)) is False
        # 옛 파일이면 모른다. 다른 것이 보이면 다르다.
        old = replace(one, portfolios=dict.fromkeys(one.portfolios), rule_setting=None)
        assert one.is_same(old) is None and old.is_same(old) is None
        assert one.is_same(replace(one, rule_setting=None)) is None
        assert one.is_same(replace(old, experiment_id="9" * 64)) is False
        cash = self._bundle(world, None, None)
        assert cash.is_same(cash) is True

    @pytest.mark.parametrize("change", [
        {"rule_setting": None}, {"rule_setting": {"rule": "grpo"}},
        {"rule_setting": {"rule": "equal_weight", "predictions": 3}}, {"choices": None}, {"choices": {}}, {"choices_without_trial": None, "exploration": {"trial": "top"}},
        {"exploration": {"trial": 3}},
    ])  # fmt: skip
    def test_broken_targets_are_refused(self, world: World, change: dict) -> None:
        self._bundle(world, 33)
        path = world.root / "targets" / "2026-12-31.json"
        _edit(path, lambda item: item["allocation"].update(change))
        with pytest.raises(ValueError):
            read_bundle(json.loads(path.read_text(encoding="utf-8")))
        with pytest.raises(TypeError, match="date"):
            judge_bundles(world.sources(), {NOW: None})  # type: ignore[dict-item]
