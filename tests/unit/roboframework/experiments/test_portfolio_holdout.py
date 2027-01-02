"""2층의 잠근 시험(관문 4)과 비용 견딤(관문 5), 그 결과를 탐색 자리에 옮기는 길. 가짜 시세로만 돈다.

@doc: knowledge/semantic/design/Experiments.md#8-테스트
"""

import dataclasses
import functools
import importlib.util
import json
import os
import shutil
from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest

from roboframework.backtest import (
    HoldoutAlreadyUsedError,
    HoldoutAttempt,
    HoldoutLedger,
    HoldoutLimitError,
    StoredDailyMarketData,
    split_holdout,
)
from roboframework.backtest.gate_measure import predict_table
from roboframework.backtest.holdout import read_returns
from roboframework.experiments import PortfolioChoice, exploration_run, locked_run, portfolio_cli, portfolio_holdout
from roboframework.experiments.acceptance import CRITERIA, PORTFOLIO_CRITERIA
from roboframework.experiments.agent_window import AgentWindowError
from roboframework.experiments.cli import main
from roboframework.experiments.counted_run import ConfirmationRunError
from roboframework.experiments.exploration_run import (
    enter_candidate,
    open_slot,
    queue_passed,
    queue_tested,
    withdraw_candidate,
)
from roboframework.experiments.exploration_slot import ExplorationBook
from roboframework.experiments.locked_run import hold_test, read_tested
from roboframework.experiments.portfolio_confirmation import portfolio_candidate
from roboframework.experiments.portfolio_holdout import (
    PortfolioHoldoutRunner,
    PortfolioHoldoutVerdict,
)
from roboframework.experiments.trading_days import MarketHolidays

from .test_portfolio_confirmation import (  # noqa: F401 - early와 world는 픽스처다
    FIRST,
    NEW,
    NOW,
    Early,
    World,
    _days,
    _experiment,
    _layer1_pass,
    _request,
    _runner,
    _settings,
    early,
    world,
)

ID = portfolio_candidate(NEW, horizon_days=5, experiment_id=_experiment().id)
FORECAST = PortfolioChoice(strategy="cost_aware_top_equal", parameters={"slots": 2})
_SHOWN = {"candidate_id", "name", "outcome", "measured", "gates", "failed_conditions", "holdout_count"}


@pytest.fixture(scope="module")
def confirmed(early: Early, tmp_path_factory: pytest.TempPathFactory) -> Path:  # noqa: F811
    """2층 확인을 통과한 후보 NEW가 있는 폴더. 시험은 복사본만 고친다.

    @doc: knowledge/semantic/design/Experiments.md#8-테스트
    """
    root = tmp_path_factory.mktemp("confirmed")
    verdict = _runner(early, root).confirm(early.model, _request())
    assert verdict.candidate_id == ID and verdict.outcome == "passed"
    return root


@pytest.fixture
def root(confirmed: Path, tmp_path: Path) -> Path:
    """confirmed의 복사본.

    @doc: knowledge/semantic/design/Experiments.md#8-테스트
    """
    shutil.copytree(confirmed, tmp_path / "root")
    return tmp_path / "root"


@pytest.fixture(scope="module")
def found(early: Early, confirmed: Path) -> tuple[object, dict[str, object]]:  # noqa: F811
    """한 번 준비하고 잰 것. 판정과 장부만 보는 시험은 이것을 읽기만 한다.

    @doc: knowledge/semantic/design/Experiments.md#8-테스트
    """
    record = json.loads((confirmed / "layer2" / f"{ID}.json").read_text(encoding="utf-8"))
    split = split_holdout(early.data.trading_days(), as_of=NOW.date(), gap_days=_settings().gap_days)
    prepared = portfolio_holdout.prepare_locked(
        early.data, _settings().to_json(), str(early.model), record["portfolio"], split
    )
    return prepared, portfolio_holdout.measure_locked(prepared)


@pytest.fixture
def quick(found: tuple[object, dict[str, object]], monkeypatch: pytest.MonkeyPatch) -> Callable[..., None]:
    """준비와 재기를 이미 잰 것으로 바꾼다. sign은 후보의 수익에, costs는 한 해 비용에 넣는다.

    @doc: knowledge/semantic/design/Experiments.md#8-테스트
    """

    def patch(sign: float = 1.0, costs: float = 0.0) -> None:
        measure = found[1]["candidate"]
        changed = dataclasses.replace(
            measure,  # type: ignore[type-var]
            seed_returns=tuple({day: sign * value for day, value in seed.items()} for seed in measure.seed_returns),
            annual_costs=(costs,) * len(measure.annual_costs),
        )
        monkeypatch.setattr(portfolio_holdout, "prepare_locked", lambda *_: found[0])
        monkeypatch.setattr(portfolio_holdout, "measure_locked", lambda _: found[1] | {"candidate": changed})

    patch()
    return patch


def _locked(early: Early, root: Path, **overrides: object) -> PortfolioHoldoutRunner:  # noqa: F811
    arguments = {
        "data": early.data,
        "settings": _settings(),
        "directory": root / "holdout",
        "confirmation_directory": root / "layer2",
        "layer1_directory": root / "layer1",
        "predictions": _experiment().id,
        "clock": lambda: NOW,
        "create_ledger": True,
    }
    return PortfolioHoldoutRunner(**(arguments | overrides))


def _ledger(root: Path) -> HoldoutLedger:
    return HoldoutLedger(root / "holdout", limit=3)


def _other_layer(root: Path, digit: str) -> None:
    """다른 층이 쓴 잠근 시험 하나."""
    split = split_holdout(_days(), as_of=NOW.date(), gap_days=50)
    (root / "holdout").mkdir(exist_ok=True)
    _ledger(root).begin(
        HoldoutAttempt(experiment_id=digit * 64, model_name="m", model_version="1", split=split, started_at=NOW)
    )


class TestLockedTest:
    """먼저 적고, 통과 여부만 보이고, 어디서 죽어도 한 번만 센다.

    @doc: knowledge/semantic/design/Experiments.md#918-2층의-잠근-시험과-비용-견딤
    """

    def test_shows_only_the_verdict_and_records_before_the_holdout_is_seen(
        self, early: Early, root: Path, monkeypatch: pytest.MonkeyPatch  # noqa: F811
    ) -> None:
        seen: list[bool] = []

        def predict(*arguments: object) -> object:
            # 홀드아웃을 처음 예측할 때 기록이 이미 있다.
            seen.append(any(not item.is_finished for item in _ledger(root).find(ID)))
            return predict_table(*arguments)  # type: ignore[arg-type]

        monkeypatch.setattr(portfolio_holdout, "predict_table", predict)
        verdict = _locked(early, root).test(early.model, ID)
        assert seen == [True]
        assert verdict.is_accepted and verdict.failed_conditions == () and verdict.attempt_count == 1
        document = verdict.to_document()
        assert set(document) == _SHOWN and document["gates"] == {"holdout": True, "cost": True}
        (record,) = _ledger(root).attempts()
        values, cost = record.measures["holdout"], record.measures["cost"]
        # 공통 코드로 옮기기 앞의 장부와 같은 차례다.
        assert list(record.measures) == [
            "layer", "name", "predictions", "confirmed_with", "model_sha256", "criteria_version", "provisional",
            "holdout", "cost", "failed_conditions", "returns_saved", "judged_on",
        ]  # fmt: skip
        assert record.passed and record.measures["layer"] == 2 and record.measures["confirmed_with"] == ID
        assert values["m"] == pytest.approx((values["money_t"] + values["added_t"]) / 2)
        # 관문 5는 확인 구간과 홀드아웃의 날을 모두 모은다.
        early_days = read_returns(root / "layer2" / "returns" / f"{ID}.json")["benchmark"]
        assert cost["day_count"] == values["day_count"] + len(early_days) and cost["cost_multiple"] == 1.5
        assert values["start"] == record.split.holdout_start.isoformat() and values["end"] == "2022-09-30"
        # 값은 화면에 없다.
        shown = json.dumps(document)
        assert not any(repr(value) in shown for value in (values["sharpe"], values["m"], cost["alpha"]))

    @pytest.mark.parametrize(
        ("sign", "costs", "failed", "gates"),
        [(-1.0, 0.0, {"sharpe", "m"}, (False, None)), (1.0, 99.0, {"cost"}, (True, False))],
    )
    def test_failing_either_gate(
        self, early: Early, root: Path, quick: Callable, sign: float, costs: float, failed: set, gates: tuple  # noqa: F811
    ) -> None:
        quick(sign=sign, costs=costs)
        verdict = _locked(early, root).test(early.model, ID)
        assert not verdict.is_accepted and set(verdict.failed_conditions) == failed
        assert (verdict.holdout_passed, verdict.cost_passed) == gates
        tested = read_tested(root / "holdout", ID)
        assert tested is not None and tested.day == NOW.date()
        assert tested.failure == f"failed gate {5 if gates[0] else 4} ({', '.join(verdict.failed_conditions)})"

    def test_the_day_it_passed_is_the_day_gate_5_was_judged(self, early: Early, root: Path, quick: Callable) -> None:  # noqa: F811
        # 자정을 넘겨 끝난 시험. 분기를 정할 때, 신청, 적기, 판정의 차례로 시계를 읽는다.
        start = datetime(2022, 12, 20, 14, 59, tzinfo=UTC)
        ticks = iter([start, start, start, start + timedelta(minutes=2)])
        assert _locked(early, root, clock=lambda: next(ticks)).test(early.model, ID).is_accepted
        assert read_tested(root / "holdout", ID).day == date(2022, 12, 21)

    def test_the_second_condition_of_gate_4(self, found: tuple) -> None:
        # S가 0보다 커도 더한 것이 없어 m₂가 0 이하면 떨어진다.
        values, failed = portfolio_holdout.judge_locked(
            found[1], dataclasses.replace(PORTFOLIO_CRITERIA, holdout_m=99.0)
        )
        assert values["sharpe"] > 0 and failed == ("m",) and values["passed"] is False

    @pytest.mark.parametrize("where", ["prepare", "begin", "measure", "returns", "judge", "finish"])
    def test_dying_anywhere_counts_at_most_once(
        self, early: Early, root: Path, quick: Callable, monkeypatch: pytest.MonkeyPatch, where: str  # noqa: F811
    ) -> None:
        def die(*arguments: object, **options: object) -> object:
            raise KeyboardInterrupt

        with monkeypatch.context() as patch:
            if where in ("begin", "finish"):
                patch.setattr(HoldoutLedger, where, die)
            else:
                module, name = (locked_run, "save_returns") if where == "returns" else (portfolio_holdout, f"{where}_locked")
                patch.setattr(module, name, die)
            with pytest.raises(KeyboardInterrupt):
                _locked(early, root).test(early.model, ID)
        if where in ("prepare", "begin"):
            assert _ledger(root).count() == 0 and read_tested(root / "holdout", ID) is None
            assert _locked(early, root).test(early.model, ID).attempt_count == 1
            return
        with pytest.raises(HoldoutAlreadyUsedError, match="not finished"):
            _locked(early, root).test(early.model, ID)
        assert _ledger(root).count() == 1
        # 다른 프로세스가 돌리는 동안은 죽은 것으로 보지 않는다.
        with hold_test(root / "holdout", ID):
            assert read_tested(root / "holdout", ID) is None
        assert read_tested(root / "holdout", ID).failure == "the locked test did not finish"

    def test_a_process_that_dies_while_preparing_is_not_counted(self, early: Early, root: Path) -> None:  # noqa: F811
        with pytest.raises(ValueError, match="nothing was recorded"):
            _locked(early, root, load_data=functools.partial(os._exit, 9)).test(early.model, ID)
        assert _ledger(root).count() == 0

    def test_a_failure_hides_its_reason_and_counts(
        self, early: Early, root: Path, quick: Callable, monkeypatch: pytest.MonkeyPatch  # noqa: F811
    ) -> None:
        def broken(_: object) -> object:
            raise RuntimeError("secret sharpe 9.9")

        monkeypatch.setattr(portfolio_holdout, "measure_locked", broken)
        with pytest.raises(ConfirmationRunError) as raised:
            _locked(early, root).test(early.model, ID)
        assert "9.9" not in str(raised.value) and "9.9" in str(_ledger(root).attempts()[0].error)
        assert read_tested(root / "holdout", ID).failure == "the locked test failed with an error"

    def test_one_test_even_in_another_quarter(self, early: Early, root: Path, quick: Callable) -> None:  # noqa: F811
        quick(sign=-1.0)
        _locked(early, root).test(early.model, ID)
        with pytest.raises(HoldoutAlreadyUsedError, match="failed gate 4"):
            _locked(early, root, clock=lambda: datetime(2023, 1, 10, 3, tzinfo=UTC)).test(early.model, ID)
        assert _ledger(root).count() == 1

    def test_the_limit_is_shared_with_the_other_layers(self, early: Early, root: Path, quick: Callable) -> None:  # noqa: F811
        for digit in "ab":
            _other_layer(root, digit)
        assert _locked(early, root, create_ledger=False).test(early.model, ID).attempt_count == 3
        shutil.rmtree(root / "holdout")
        for digit in "abc":
            _other_layer(root, digit)
        with pytest.raises(HoldoutLimitError):
            _locked(early, root).test(early.model, ID)
        assert _ledger(root).count() == 3

    def test_refused_before_recording(self, early: Early, root: Path, quick: Callable) -> None:  # noqa: F811
        def refused(match: str, model: Path = early.model, candidate: str = ID, **changes: object) -> None:
            with pytest.raises(ValueError, match=match):
                _locked(early, root, **changes).test(model, candidate)

        refused("has no candidate", candidate="e" * 64)
        refused("has no candidate", confirmation_directory=root / "typo")
        refused("needs the predictions", early.other)
        refused("not the ones of the confirmation", settings=dataclasses.replace(_settings(), holding_count=4))
        refused("criteria version", criteria=dataclasses.replace(PORTFOLIO_CRITERIA, version=2))
        refused("has no record", create_ledger=False)
        refused("trained after the open period", clock=lambda: datetime(2021, 8, 2, 3, tzinfo=UTC))
        ticks = iter([NOW, NOW, datetime(2023, 1, 2, 3, tzinfo=UTC)])
        refused("2022Q4 is over", clock=lambda: next(ticks))
        with hold_test(root / "holdout", ID):
            refused("another process")
        stray = root / "holdout" / "2022Q4" / "returns" / f"{ID}.json"
        stray.write_text("{}", encoding="utf-8")
        refused("without a ledger record")
        stray.unlink()

        path = root / "layer2" / f"{ID}.json"
        whole = json.loads(path.read_text(encoding="utf-8"))
        for changes, match in (
            ({"passed": False}, "did not pass"),
            ({"passed": None, "gates": None}, "did not pass"),
            ({"portfolio": whole["portfolio"] | {"kind": "review"}}, "did not pass"),
            ({"portfolio": whole["portfolio"] | {"rules_version": -1}}, "changed after the confirmation"),
        ):
            path.write_text(json.dumps(whole | changes), encoding="utf-8")
            refused(match)
        path.write_text(json.dumps(whole), encoding="utf-8")
        (root / "layer2" / "returns" / f"{ID}.json").unlink()
        refused("gate 5 cannot be measured")
        assert _ledger(root).count() == 0

    def test_new_predictions_need_the_layer_1_pass_and_a_review(
        self, early: Early, root: Path, quick: Callable  # noqa: F811
    ) -> None:
        other = _experiment(31).id
        # 운용이 쓰는 새 예측이 1층을 지나기 전에는 확인한 예측으로 시험한다.
        with pytest.raises(ValueError, match="needs the predictions"):
            _locked(early, root, predictions=other).test(early.other, ID)
        _layer1_pass(root, other)
        with pytest.raises(ValueError, match="needs the predictions"):
            _locked(early, root, predictions=other).test(early.model, ID)

        # 예측을 쓰는 후보: 통과한 것으로 고친 확인 기록에 새 예측의 다시 보기가 더 있어야 한다.
        first, review = (
            portfolio_candidate(FORECAST, horizon_days=5, experiment_id=item, review=again)
            for item, again in ((_experiment().id, False), (other, True))
        )
        folder = root / "layer2"
        whole = json.loads((folder / f"{ID}.json").read_text(encoding="utf-8"))
        portfolio = whole["portfolio"] | {
            "name": "fc", "choice": FORECAST.to_document(), "resolved": FORECAST.resolved(), "provisional": "1층 미합격",
        }  # fmt: skip

        def put(candidate: str, **changes: object) -> None:
            document = whole | {"candidate_id": candidate, "portfolio": portfolio | changes}
            (folder / f"{candidate}.json").write_text(json.dumps(document), encoding="utf-8")
            shutil.copy(folder / "returns" / f"{ID}.json", folder / "returns" / f"{candidate}.json")

        put(first)
        with pytest.raises(ValueError, match="has not passed its review"):
            _locked(early, root, predictions=other).test(early.other, first)
        put(review, kind="review", predictions=other)
        assert _ledger(root).count() == 0
        _locked(early, root, predictions=other).test(early.other, first)
        (record,) = _ledger(root).find(first)
        assert record.measures["confirmed_with"] == review and record.measures["predictions"] == other
        assert record.measures["provisional"] is None

        # 예측을 쓰지 않는 후보는 다시 보기 없이, 처음 확인의 수익을 쓴다.
        _locked(early, root, predictions=other).test(early.other, ID)
        assert _ledger(root).find(ID)[0].measures["confirmed_with"] == ID

    def test_an_unpassed_layer_1_stays_marked(self, early: Early, root: Path, quick: Callable) -> None:  # noqa: F811
        path = root / "layer2" / f"{ID}.json"
        whole = json.loads(path.read_text(encoding="utf-8"))
        portfolio = whole["portfolio"] | {"choice": FORECAST.to_document(), "resolved": FORECAST.resolved()}
        path.write_text(json.dumps(whole | {"portfolio": portfolio}), encoding="utf-8")
        _locked(early, root).test(early.model, ID)
        assert read_tested(root / "holdout", ID).provisional == "1층 미합격"
        shutil.rmtree(root / "holdout")
        _layer1_pass(root, _experiment().id, CRITERIA.version)
        _locked(early, root).test(early.model, ID)
        assert read_tested(root / "holdout", ID).provisional is None


@pytest.mark.skipif(importlib.util.find_spec("torch") is None, reason="PyTorch is not installed")
class TestResultToSlot:
    """holdout-portfolio 명령이 지난 후보를 2층 합격으로 바꾸고, 못 지난 후보를 줄에서 뺀다.

    @doc: knowledge/semantic/design/Experiments.md#918-2층의-잠근-시험과-비용-견딤
    """

    @pytest.fixture
    def ready(self, world: World, confirmed: Path, monkeypatch: pytest.MonkeyPatch) -> World:  # noqa: F811
        """확인을 통과한 NEW가 줄에 선 운용. 명령의 시계는 NOW다."""
        shutil.copytree(confirmed / "layer2", world.root / "layer2")
        monkeypatch.setattr(
            portfolio_cli, "PortfolioHoldoutRunner", functools.partial(PortfolioHoldoutRunner, clock=lambda: NOW)
        )
        monkeypatch.setattr(
            portfolio_cli, "StoredDailyMarketData", functools.partial(StoredDailyMarketData, start=FIRST, early_days=True)
        )
        assert queue_passed(world.allocations, world.number, world.root / "layer2", ID, today=NOW.date())
        return world

    def _here(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """새 프로세스 대신 이 프로세스에서 잰다."""
        real = portfolio_cli.PortfolioHoldoutRunner
        monkeypatch.setattr(
            portfolio_cli, "PortfolioHoldoutRunner", lambda **given: real(**(given | {"load_data": None}))
        )

    def _run(self, ready: World, model: Path | None = None) -> int:
        return main(
            [
                "holdout-portfolio", str(model or ready.early.model), ID, "--confirmation-dir",
                str(ready.root / "layer2"), "--layer1-dir", str(ready.root / "layer1"), "--holdout-dir",
                str(ready.root / "holdout"), "--new-ledger", *ready._files(),
            ]
        )  # fmt: skip

    def _enter(self, ready: World, **changes: object) -> object:
        arguments = {
            "day": date(2022, 12, 21), "today": NOW.date(), "targets": ready.root / "targets",
            "confirmations": ready.root / "layer2", "calendar": MarketHolidays({2022: frozenset()}), "correlate": lambda *_: 0.1,
        } | changes  # fmt: skip
        return enter_candidate(ready.allocations, ready.number, **arguments)

    def test_a_passed_candidate_enters_without_the_flag(self, ready: World, capsys: pytest.CaptureFixture) -> None:
        # 새 프로세스로 끝까지 도는 명령이다.
        before = ready.make(date(2022, 2, 10), "plain")
        with pytest.raises(ValueError, match="accept-provisional"):
            self._enter(ready)
        assert self._run(ready) == 0
        shown = json.loads(capsys.readouterr().out)
        assert set(shown) == _SHOWN | {"slot", "trade_gate"}
        assert (shown["outcome"], shown["slot"], shown["trade_gate"]) == ("passed", "waiting", False)
        path = ready.allocations.directory / "exploration.json"
        kept = path.read_bytes()
        (waiting,) = open_slot(ready.allocations, ready.number).queue
        assert waiting.line.provisional is None and waiting.line.passed_on == waiting.queued_on == NOW.date()
        # 다시 부르면 다시 재지 않고 줄도 그대로다.
        assert self._run(ready) == 2 and "already had its locked test" in capsys.readouterr().err
        assert path.read_bytes() == kept and _ledger(ready.root).count() == 1
        # 줄에 서 있기만 하면 목표는 바이트까지 같다.
        assert ready.make(date(2022, 2, 10), "queued") == before
        assert self._enter(ready).running.trial == "new"

    def test_a_broken_review_is_refused_before_the_test_is_counted(
        self, ready: World, quick: Callable, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
    ) -> None:
        """줄에 적을 값을 만들 수 없는 다시 보기가 있으면, 잠근 시험을 세기 앞에 까닭을 밝히고 거절한다."""
        self._here(monkeypatch)
        whole = json.loads((ready.root / "layer2" / f"{ID}.json").read_text(encoding="utf-8"))
        path = ready.root / "layer2" / f"{'7' * 64}.json"
        whole |= {"candidate_id": "7" * 64, "started_at": (NOW + timedelta(minutes=1)).isoformat()}
        for name, bad in (("resolved", None), ("provisional", None), ("provisional", 3), ("provisional", "\ud800")):
            portfolio = whole["portfolio"] | {"kind": "review", name: bad}
            if bad is None:
                del portfolio[name]
            path.write_text(json.dumps(whole | {"portfolio": portfolio}), encoding="utf-8")
            assert self._run(ready) == 2
            shown = capsys.readouterr().err
            assert "codec" not in shown and (name in shown or "UTF-8" in shown)
            assert not (ready.root / "holdout").exists()
        # 전략을 풀지 못하는 다시 보기는 ID로만 찾으므로 이 후보의 시험을 막지 않는다.
        portfolio = whole["portfolio"] | {"kind": "review", "choice": {}}
        path.write_text(json.dumps(whole | {"portfolio": portfolio}), encoding="utf-8")
        assert self._run(ready) == 0
        assert json.loads(capsys.readouterr().out)["slot"] == "waiting"

    @pytest.mark.parametrize("is_queued", [True, False])
    def test_a_result_that_could_not_be_moved_is_not_measured(
        self, ready: World, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture, is_queued: bool
    ) -> None:
        """확인 기록의 칸이 깨져 결과를 탐색 자리에 옮길 수 없으면, 세기 앞에 정리된 글로 거절한다."""
        self._here(monkeypatch)
        slot = ready.allocations.directory / "exploration.json"
        if not is_queued:
            slot.unlink()
        before = slot.read_bytes() if is_queued else None
        path = ready.root / "layer2" / f"{ID}.json"
        whole = json.loads(path.read_text(encoding="utf-8"))
        cells = [
            ("name", 3), ("name", None), ("name", " "), ("name", "\ud800"), ("provisional", "\ud800"),
            ("predictions", "\ud800"), ("left", "\ud800"),
            ("chosen_on", "2099-01-01"), ("chosen_on", 3), ("trial_count", "3"), ("rebalance_days", 0), ("choice", {}),
            *((name, "missing") for name in (
                "name", "choice", "resolved", "existing", "predictions", "rules_version", "chosen_on", "trial_count",
                "provisional", "rebalance_days",
            )),
        ]  # fmt: skip
        for name, bad in cells:
            portfolio = {key: item for key, item in whole["portfolio"].items() if key != name}
            if bad != "missing":
                portfolio[name] = bad
            path.write_text(json.dumps(whole | {"portfolio": portfolio}), encoding="utf-8")
            assert self._run(ready) == 2, (name, bad)
            shown = capsys.readouterr()
            assert "error: " in shown.err and "Traceback" not in shown.err and "codec" not in shown.err and shown.out == ""
            assert not (ready.root / "holdout").exists(), (name, bad)
            assert (slot.read_bytes() if slot.exists() else None) == before

    def test_another_result_or_candidate_in_the_slot_is_refused(
        self, ready: World, quick: Callable, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
    ) -> None:
        """같은 이름의 다른 후보, 이미 적힌 시험 결과, 쓸 수 없는 폴더도 세기 앞에 안다."""
        self._here(monkeypatch)
        book = ExplorationBook(ready.allocations.directory)
        slot = open_slot(ready.allocations, ready.number)
        (waiting,) = slot.queue
        other = dataclasses.replace(waiting, line=dataclasses.replace(waiting.line, review_id="8" * 64))
        for changed, message in (
            (dataclasses.replace(slot, queue=(other,)), "another candidate"),
            (slot.reject("new", NOW.date(), "failed gate 4"), "already has a locked test"),
            (slot.accept("new", NOW.date(), None), "already has a locked test"),
        ):
            book.write(changed)
            kept = book.slot_path.read_bytes()
            assert self._run(ready) == 2 and message in capsys.readouterr().err
            assert not (ready.root / "holdout").exists() and book.slot_path.read_bytes() == kept
        book.write(slot)
        ready.allocations.directory.chmod(0o555)
        try:
            assert self._run(ready) == 2 and "cannot be written" in capsys.readouterr().err
        finally:
            ready.allocations.directory.chmod(0o755)
        assert not (ready.root / "holdout").exists()
        assert self._run(ready) == 0

    def test_a_result_that_was_not_moved_is_not_a_success(
        self, ready: World, quick: Callable, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
    ) -> None:
        """재는 사이 탐색 자리를 쓸 수 없게 되면 2로 끝나고, 고친 뒤 같은 명령을 다시 부르면 옮긴다."""
        self._here(monkeypatch)

        def full(*_: object, **__: object) -> object:
            raise OSError("no space")

        with monkeypatch.context() as patch:
            patch.setattr(portfolio_cli, "queue_tested", full)
            assert self._run(ready) == 2
        shown = capsys.readouterr()
        assert json.loads(shown.out)["slot"] is None and "run the same command again" in shown.err
        assert self._run(ready) == 2 and _ledger(ready.root).count() == 1
        (waiting,) = open_slot(ready.allocations, ready.number).queue
        assert not waiting.line.is_before_locked_test

    def test_every_command_leaves_the_same_mark(
        self, ready: World, quick: Callable, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
    ) -> None:
        """2층이 합격해도 1층이 관문 5까지 지나야 표시가 생기고, 어느 명령을 다시 불러도 같다."""
        self._here(monkeypatch)
        mark, one = ready.root / "layer1" / "trade_gate.json", "d" * 64
        commands = (ready.confirm, functools.partial(self._run, ready))
        _layer1_pass(ready.root, one)
        # 확인만 보고 쓴 옛 표시가 남아 있다.
        mark.write_text("{}", encoding="utf-8")
        assert self._run(ready) == 0 and json.loads(capsys.readouterr().out)["trade_gate"] is False
        assert not mark.exists()
        for command in commands:
            mark.write_text("{}", encoding="utf-8")
            assert command() == 2 and not mark.exists()
        # 1층에 잠근 시험의 명령이 생긴 뒤를 흉내 낸다: 2층의 합격 기록을 1층의 것으로 옮긴다.
        (path,) = (ready.root / "holdout").glob("*/*.json")
        document = json.loads(path.read_text(encoding="utf-8"))
        document["experiment_id"] = one
        document["measures"] |= {"layer": 1, "criteria_version": CRITERIA.version}
        path.with_name(f"{one}.json").write_text(json.dumps(document), encoding="utf-8")
        for command in commands:
            assert command() == 2
            written = json.loads(mark.read_text(encoding="utf-8"))
            assert (written["layer1"]["evidence"], written["layer2"]["evidence"]) == (one, ID)
            mark.unlink()
        # 장부가 깨져 거절하는 길에서도 닫힌다.
        for folder in ("layer1", "layer2", path.parent.relative_to(ready.root)):
            broken = ready.root / folder / f"{'9' * 64}.json"
            for command in commands:
                assert command() == 2 and mark.exists()
                broken.write_text("{", encoding="utf-8")
                assert command() == 2 and not mark.exists()
                broken.unlink()
        assert _ledger(ready.root).count() == 2

    def test_a_failed_candidate_leaves_the_queue(
        self, ready: World, quick: Callable, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
    ) -> None:
        self._here(monkeypatch)
        quick(sign=-1.0)
        assert self._run(ready) == 1
        assert json.loads(capsys.readouterr().out)["slot"] == "removed"
        slot = open_slot(ready.allocations, ready.number)
        assert slot.queue == () and (slot.events[-1].kind, slot.events[-1].reason) == (
            "rejected", "failed gate 4 (sharpe, m)",
        )  # fmt: skip
        put = functools.partial(
            queue_passed, ready.allocations, ready.number, ready.root / "layer2", ID, today=NOW.date()
        )
        assert put() is False
        with pytest.raises(ValueError, match="does not wait again: failed gate 4"):
            put(again=True)

    def test_the_commands_do_not_start_in_the_window_of_the_agent(
        self, ready: World, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
    ) -> None:
        def busy(*_: object) -> None:
            raise AgentWindowError("busy")

        monkeypatch.setattr(portfolio_cli, "require_outside_window", busy)
        assert self._run(ready) == 2 and "busy" in capsys.readouterr().err
        assert _ledger(ready.root).count() == 0
        # 장부에 없는 2층 후보의 확인도 시작하지 않는다.
        for record in (ready.root / "layer2").glob("*.json"):
            record.unlink()
        assert ready.confirm() == 2 and "busy" in capsys.readouterr().err
        assert not list((ready.root / "layer2").glob("*.json"))

    def test_dying_before_the_queue_changes(
        self, ready: World, quick: Callable, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
    ) -> None:
        def die(*arguments: object, **options: object) -> object:
            raise KeyboardInterrupt

        self._here(monkeypatch)
        with monkeypatch.context() as patch:
            patch.setattr(portfolio_cli, "queue_tested", die)
            with pytest.raises(KeyboardInterrupt):
                self._run(ready)
        (waiting,) = open_slot(ready.allocations, ready.number).queue
        assert waiting.line.is_before_locked_test
        # 줄에 세우기 앞에 죽은 것처럼 자리도 비운다. 다시 부르면 세우고 합격으로 적는다.
        (ready.allocations.directory / "exploration.json").unlink()
        assert self._run(ready) == 2 and _ledger(ready.root).count() == 1
        (waiting,) = open_slot(ready.allocations, ready.number).queue
        assert not waiting.line.is_before_locked_test
        # 거둔 뒤에 사람이 다시 세워도 합격은 그대로다.
        self._enter(ready)
        withdraw_candidate(ready.allocations, ready.number, today=NOW.date(), reason="stop")
        add = [
            "exploration", "add", ID, "--confirmation-dir", str(ready.root / "layer2"),
            "--journal-dir", str(ready.journal.directory), "--allocation", str(ready.number),
        ]  # fmt: skip
        capsys.readouterr()
        assert main(add) == 2 and "--holdout-dir" in capsys.readouterr().err
        assert main([*add, "--holdout-dir", str(ready.root / "holdout")]) == 0
        (again,) = open_slot(ready.allocations, ready.number).queue
        assert again.line.provisional is None and again.line.passed_on == NOW.date()

    def test_an_unfinished_test_leaves_the_queue(
        self, ready: World, quick: Callable, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        def die(_: object) -> object:
            raise KeyboardInterrupt

        self._here(monkeypatch)
        with monkeypatch.context() as patch:
            patch.setattr(portfolio_holdout, "measure_locked", die)
            with pytest.raises(KeyboardInterrupt):
                self._run(ready)
        assert len(open_slot(ready.allocations, ready.number).queue) == 1
        assert self._run(ready) == 2
        slot = open_slot(ready.allocations, ready.number)
        assert slot.queue == () and slot.events[-1].reason == "the locked test did not finish"

    def test_a_running_candidate_stays_and_the_user_is_told(
        self, ready: World, quick: Callable, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
    ) -> None:
        self._here(monkeypatch)
        entered = self._enter(ready, accept_provisional=True)
        quick(sign=-1.0)
        assert self._run(ready) == 1
        said = capsys.readouterr()
        assert json.loads(said.out)["slot"] == "testing" and "withdraw it" in said.err
        slot = ExplorationBook(ready.allocations.directory).read()
        assert slot.running == entered.running and slot.events[-1].kind == "rejected"
        show = ["exploration", "show", "--journal-dir", str(ready.journal.directory), "--allocation", str(ready.number)]
        assert main(show) == 0
        assert json.loads(capsys.readouterr().out)["rejected"] == {"new": "failed gate 4 (sharpe, m)"}

    def test_a_result_does_not_reach_another_candidate_of_the_same_name(self, ready: World) -> None:
        path = ready.allocations.directory / "exploration.json"
        passed = locked_run.TestedCandidate(started_at=NOW, day=NOW.date(), failure=None, provisional=None)
        move = functools.partial(queue_tested, ready.allocations, ready.number, ready.root / "layer2", ID)
        # 줄에 있는 것과 들어와 있는 것 모두 ID를 견준다.
        for enter in (False, True):
            if enter:
                self._enter(ready, accept_provisional=True)
            mine = path.read_text(encoding="utf-8")
            path.write_text(mine.replace(ID, "f" * 64), encoding="utf-8")
            before = path.read_bytes()
            for result in (passed, dataclasses.replace(passed, failure="failed gate 4 (m)")):
                with pytest.raises(ValueError, match="another candidate"):
                    move(result)
            assert path.read_bytes() == before
            path.write_text(mine, encoding="utf-8")
        assert move(passed) == "testing"

    @pytest.mark.parametrize("version", [2, PORTFOLIO_CRITERIA.version])
    def test_changed_predictions_are_marked_until_the_review(
        self, ready: World, monkeypatch: pytest.MonkeyPatch, version: int,
    ) -> None:
        folder, other = ready.root / "layer2", _experiment(31).id
        recorded = dataclasses.replace(PORTFOLIO_CRITERIA, version=version)
        whole = json.loads((folder / f"{ID}.json").read_text(encoding="utf-8"))
        first, review = (
            portfolio_candidate(FORECAST, horizon_days=5, experiment_id=item, review=again)
            for item, again in ((_experiment().id, False), (other, True))
        )

        def put(candidate: str, day: datetime, **changes: object) -> None:
            portfolio = whole["portfolio"] | {
                "name": "fc", "choice": FORECAST.to_document(), "resolved": FORECAST.resolved(),
            }  # fmt: skip
            document = whole | {
                "candidate_id": candidate, "portfolio": portfolio | changes, "started_at": day.isoformat(),
                "criteria_version": version,
            }  # fmt: skip
            (folder / f"{candidate}.json").write_text(json.dumps(document), encoding="utf-8")

        def line(name: str = "fc") -> object:
            slot = open_slot(ready.allocations, ready.number)
            return next(item.line for item in slot.queue if item.name == name)

        # 앞의 후보 NEW는 예측을 쓰지 않아 표시가 붙지 않는다. 그 자리를 비워 둔다.
        (ready.allocations.directory / "exploration.json").unlink()
        put(first, datetime(2022, 12, 2, 3, tzinfo=UTC), provisional="1층 미합격")
        queue = functools.partial(
            queue_passed, ready.allocations, ready.number, folder, first, today=NOW.date(),
            criteria=recorded,
        )
        assert queue() and line().provisional == "1층 미합격, 관문 4·5 전"
        # 줄에 선 뒤 운용의 예측이 바뀌었다. 들어올 때 표시가 붙는다.
        monkeypatch.setattr(exploration_run, "predictions_in_use", lambda *_: other)
        entered = self._enter(ready, accept_provisional=True)
        assert entered.running.exploration.lines["fc"].provisional == "1층 미합격, 관문 4·5 전, 예측 바뀜"
        withdraw_candidate(ready.allocations, ready.number, today=NOW.date(), reason="stop")
        assert queue(again=True) and line().provisional == "1층 미합격, 예측 바뀜, 관문 4·5 전"
        # 새 예측의 다시 보기를 지나면 가장 새 기록의 것이라 두 표시가 모두 사라진다.
        put(review, datetime(2022, 12, 10, 3, tzinfo=UTC), kind="review", predictions=other, provisional=None)
        entered = self._enter(ready, accept_provisional=True)
        assert "예측 바뀜" not in entered.running.exploration.lines["fc"].provisional
        withdraw_candidate(ready.allocations, ready.number, today=NOW.date(), reason="stop")
        assert queue(again=True) and line().provisional == "관문 4·5 전"
        # 줄의 후보를 볼 수 없어 거절하면 그 이름을 말한다.
        (folder / f"{first}.json").rename(folder.parent / "aside")
        with pytest.raises(ValueError, match="fc in the queue"):
            self._enter(ready, accept_provisional=True)
        (folder.parent / "aside").rename(folder / f"{first}.json")
        # 잠근 시험이 더 새 기록이면 그 표시다.
        tested = locked_run.TestedCandidate(started_at=NOW, day=NOW.date(), failure=None, provisional="1층 미합격")
        if version != PORTFOLIO_CRITERIA.version:
            with pytest.raises(ValueError, match="criteria version"):
                queue_tested(ready.allocations, ready.number, folder, first, tested)
        assert queue_tested(ready.allocations, ready.number, folder, first, tested, criteria=recorded) == "waiting"
        assert line().provisional == "1층 미합격"
        assert self._enter(ready).running.trial == "fc"

    def test_a_refusal_does_not_touch_the_queue(
        self, ready: World, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
    ) -> None:
        self._here(monkeypatch)
        path = ready.allocations.directory / "exploration.json"
        before = path.read_bytes()
        assert self._run(ready, ready.early.other) == 2
        assert "needs the predictions" in capsys.readouterr().err
        assert path.read_bytes() == before and _ledger(ready.root).count() == 0


def test_verdict_without_gate_5_is_not_accepted() -> None:
    """관문 4만 지난 것은 합격이 아니다.

    @doc: knowledge/semantic/design/Experiments.md#918-2층의-잠근-시험과-비용-견딤
    """
    verdict = PortfolioHoldoutVerdict(
        candidate_id=ID, name="new", holdout_passed=True, cost_passed=False, failed_conditions=("cost",),
        attempt_count=1, start=NOW.date() - timedelta(days=200), day_count=138,
    )  # fmt: skip
    assert not verdict.is_accepted and verdict.to_document()["outcome"] == "failed"
