"""1층의 잠근 시험(관문 4)과 비용 견딤(관문 5), 시도 33을 바꾸는 조건, 그 명령과 강화학습의 표시. 가짜 시세로만 돈다.

@doc: knowledge/semantic/design/Experiments.md#8-테스트
"""

import dataclasses
import functools
import importlib.util
import json
import os
import shutil
import time
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from roboframework.backtest import (
    HoldoutAlreadyUsedError,
    HoldoutAttempt,
    HoldoutLedger,
    HoldoutLimitError,
    PastMarketData,
    StoredDailyMarketData,
    split_holdout,
)
from roboframework.backtest.gate_measure import predict_table
from roboframework.backtest.holdout import read_returns
from roboframework.experiments import (
    Proposal,
    choosing,
    cli,
    locked_run,
    portfolio_cli,
    prediction_cli,
    prediction_holdout,
)
from roboframework.experiments.acceptance import CRITERIA, difference_t
from roboframework.experiments.agent_window import AgentWindowError
from roboframework.experiments.cli import main
from roboframework.experiments.confirmation_run import ConfirmationRunner, folder_sha256
from roboframework.experiments.counted_run import ConfirmationRunError, ProcessSession, failure_text
from roboframework.experiments.portfolio_confirmation import adjusted_returns
from roboframework.experiments.portfolio_holdout import PortfolioHoldoutRunner
from roboframework.experiments.prediction_holdout import PredictionHoldoutRunner
from roboframework.experiments.trade_gate import require_trade_gate
from roboframework.models import Experiment

from .test_portfolio_confirmation import (  # noqa: F401 - early와 world는 픽스처다
    FIRST,
    MERGED,
    MODEL_DAY,
    NOW,
    Early,
    World,
    _experiment,
    _settings,
    early,
    world,
)
from .test_portfolio_holdout import _ledger, _other_layer, confirmed  # noqa: F401 - confirmed는 픽스처다

# 후보는 새 예측(early.other), 시도 33은 early.model이다.
ID = _experiment(31).id
OLD = _experiment().id
_SHOWN = {
    "candidate_id", "outcome", "measured", "gates", "failed_conditions", "holdout_count", "replacement", "eligible",
}  # fmt: skip


@pytest.fixture(scope="module")
def passed(early: Early, tmp_path_factory: pytest.TempPathFactory) -> Path:  # noqa: F811
    """시도 33과 함께 진짜로 확인한 뒤, 가짜 시세의 성적과 관계없이 통과로 고친 1층 확인 장부. 차이의 t도 정해 둔다.

    @doc: knowledge/semantic/design/Experiments.md#8-테스트
    """
    root = tmp_path_factory.mktemp("passed")
    ConfirmationRunner(
        data=early.data, settings=_settings(), directory=root / "layer1", backfill_status=MERGED, clock=lambda: NOW,
        null_scale_count=3, create_ledger=True, incumbent_id=OLD,
        criteria=dataclasses.replace(CRITERIA, min_confirmation_days=20, min_value_stocks=1),
    ).confirm(early.other, incumbent=early.model)  # fmt: skip
    path = root / "layer1" / f"{ID}.json"
    document = json.loads(path.read_text(encoding="utf-8"))
    assert isinstance(document["gates"]["incumbent"]["difference_t"], float)
    document["passed"] = True
    document["gates"]["incumbent"]["difference_t"] = 1.5
    path.write_text(json.dumps(document), encoding="utf-8")
    return root


@pytest.fixture
def root(passed: Path, tmp_path: Path) -> Path:
    """passed의 복사본.

    @doc: knowledge/semantic/design/Experiments.md#8-테스트
    """
    shutil.copytree(passed, tmp_path / "root")
    return tmp_path / "root"


@pytest.fixture(scope="module")
def found(early: Early) -> tuple[object, dict[str, object]]:  # noqa: F811
    """한 번 준비하고 잰 것. 판정과 장부만 보는 시험은 이것을 읽기만 한다.

    @doc: knowledge/semantic/design/Experiments.md#8-테스트
    """
    split = split_holdout(early.data.trading_days(), as_of=NOW.date(), gap_days=_settings().gap_days)
    prepared = prediction_holdout.prepare_prediction(
        early.data, _settings().to_json(), _checked(early.other), _checked(early.model), split
    )
    return prepared, {
        **prediction_holdout.measure_prediction(prepared), "incumbent": prediction_holdout.measure_incumbent(prepared),
    }  # fmt: skip


def _checked(folder: Path) -> tuple[str, str]:
    return str(folder), folder_sha256(folder)


@pytest.fixture
def quick(found: tuple[object, dict[str, object]], monkeypatch: pytest.MonkeyPatch) -> Callable[..., None]:
    """준비와 재기를 이미 잰 것으로 바꾼다. 후보의 수익은 시장에 날마다 gain을, 시도 33은 other를 더한 것이다.

    @doc: knowledge/semantic/design/Experiments.md#8-테스트
    """

    def patch(gain: float = 0.002, other: float = 0.001, costs: float = 0.0, ic: float = 0.05) -> None:
        def made(name: str, more: float) -> object:
            measure = found[1][name]
            # 흩어짐이 있어야 t값이 있다.
            seed = {day: value + more * (1.5 if number % 2 else 0.5) for number, (day, value) in enumerate(measure.benchmark.items())}
            days = {day: ic * (1.5 if number % 2 else 0.5) for number, day in enumerate(measure.daily_ic)}
            return dataclasses.replace(
                measure, seed_returns=(seed,) * len(measure.seed_returns), daily_ic=days, null_scale=1.0,
                annual_costs=(costs,) * len(measure.annual_costs),
            )  # fmt: skip

        candidate, incumbent = made("candidate", gain), made("incumbent", other)
        monkeypatch.setattr(prediction_holdout, "prepare_prediction", lambda *_: found[0])
        monkeypatch.setattr(prediction_holdout, "measure_prediction", lambda _: {"candidate": candidate})
        monkeypatch.setattr(prediction_holdout, "measure_incumbent", lambda _: incumbent)

    patch()
    return patch


def _locked(early: Early, root: Path, **overrides: object) -> PredictionHoldoutRunner:  # noqa: F811
    arguments = {
        "data": early.data, "settings": _settings(), "directory": root / "holdout",
        "confirmation_directory": root / "layer1", "incumbent_id": OLD, "clock": lambda: NOW, "create_ledger": True,
    }  # fmt: skip
    return PredictionHoldoutRunner(**(arguments | overrides))


def _edit(path: Path, **changes: object) -> None:
    path.write_text(json.dumps(json.loads(path.read_text(encoding="utf-8")) | changes), encoding="utf-8")


def _measures(root: Path) -> dict:
    (record,) = _ledger(root).find(ID)
    return record.measures


class TestLockedTest:
    """먼저 적고, 통과 여부만 보이고, 한 번만 세고, 시도 33과의 차이를 늘 적는다.

    @doc: knowledge/semantic/design/Experiments.md#920-1층의-잠근-시험과-비용-견딤
    """

    def test_records_before_the_holdout_is_seen_and_shows_only_the_verdict(
        self, early: Early, root: Path, found: tuple, monkeypatch: pytest.MonkeyPatch  # noqa: F811
    ) -> None:
        split = found[0].split
        seen: list[tuple[bool, bool]] = []

        def predict(model: object, data: object, days: list) -> object:
            recorded = any(not item.is_finished for item in _ledger(root).find(ID))
            seen.append((recorded, max(days) > split.open_end))
            return predict_table(model, data, days)  # type: ignore[arg-type]

        monkeypatch.setattr(prediction_holdout, "predict_table", predict)
        verdict = _locked(early, root).test(early.other, incumbent=early.model)
        # 적기 앞에는 열린 구간의 하루만, 적은 뒤에 두 모델의 홀드아웃을 예측한다.
        assert seen == [(False, False), (False, False), (True, True), (True, True)]
        document = verdict.to_document()
        assert set(document) == _SHOWN and document["candidate_id"] == ID and document["holdout_count"] == 1
        (record,) = _ledger(root).attempts()
        measures = record.measures
        values, incumbent = measures["holdout"], measures["incumbent"]
        assert (measures["layer"], measures["criteria_version"]) == (1, CRITERIA.version)
        assert measures["model_sha256"] == folder_sha256(early.other)
        assert values["m"] is not None and values["null_scale"] == found[1]["candidate"].null_scale
        assert (values["start"], values["end"]) == (split.holdout_start.isoformat(), split.holdout_end.isoformat())
        # IC의 정답은 홀드아웃의 끝을 넘지 않는다.
        assert max(found[1]["candidate"].daily_ic) < split.holdout_end
        # 시도 33과의 차이는 떨어져도 적는다. 확인의 것과 같은 셈이다.
        one, other = (adjusted_returns(found[1][name]) for name in ("candidate", "incumbent"))
        assert incumbent["difference_mean"] == pytest.approx(sum(one[day] - other[day] for day in one) / len(one))
        assert incumbent["difference_t"] == pytest.approx(difference_t(one, other, answer_days=5))
        assert (incumbent["experiment_id"], incumbent["confirmation_t"], incumbent["error"]) == (OLD, 1.5, None)
        shown = json.dumps(document)
        assert not any(repr(value) in shown for value in (values["sharpe"], values["m"], incumbent["difference_mean"]))

    @pytest.mark.parametrize(
        ("changes", "failed", "gates"),
        [
            ({}, (), (True, True)),
            ({"gain": -0.002}, ("sharpe",), (False, None)),
            ({"gain": -0.0001, "ic": -0.05}, ("sharpe", "m"), (False, None)),
            ({"ic": -0.5}, ("m",), (False, None)),
            ({"costs": 99.0}, ("cost",), (True, False)),
        ],
    )
    def test_the_two_gates(
        self, early: Early, root: Path, quick: Callable, changes: dict, failed: tuple, gates: tuple  # noqa: F811
    ) -> None:
        quick(other=-1.0, **changes)
        verdict = _locked(early, root).test(early.other, incumbent=early.model)
        assert verdict.failed_conditions == failed and (verdict.holdout_passed, verdict.cost_passed) == gates
        assert verdict.is_accepted is verdict.is_eligible is (not failed)
        measures = _measures(root)
        assert measures["failed_conditions"] == list(failed) and measures["replacement"]["passed"] is True
        # 떨어졌으면 33과의 견줌은 장부에만 있다.
        assert (verdict.to_document()["replacement"] is None) is bool(failed)
        assert (measures["cost"] is None) is (gates[1] is None)

    def test_gate_5_pools_the_confirmed_days(self, early: Early, root: Path, quick: Callable) -> None:  # noqa: F811
        _locked(early, root).test(early.other, incumbent=early.model)
        measures = _measures(root)
        days = read_returns(root / "layer1" / "returns" / f"{ID}.json")["benchmark"]
        assert measures["cost"]["day_count"] == measures["holdout"]["day_count"] + len(days)
        assert measures["cost"]["cost_multiple"] == 1.5

    @pytest.mark.parametrize(
        ("confirmation_t", "other", "failed"),
        [
            (1.0, 0.002, []), (0.99, 0.001, ["confirmation_difference"]), (1.0, 0.003, ["holdout_difference"]),
            (None, 0.003, ["confirmation_difference", "holdout_difference"]),
        ],
    )  # fmt: skip
    def test_replacing_attempt_33_does_not_change_the_pass(
        self, early: Early, root: Path, quick: Callable, confirmation_t: float | None, other: float, failed: list  # noqa: F811
    ) -> None:
        path = root / "layer1" / f"{ID}.json"
        gates = json.loads(path.read_text(encoding="utf-8"))["gates"]
        if confirmation_t is None:
            # 시도 33 없이 한 확인이다.
            gates.pop("incumbent")
            _edit(path, gates=gates, incumbent=None)
        else:
            gates["incumbent"]["difference_t"] = confirmation_t
            _edit(path, gates=gates)
        quick(other=other)
        verdict = _locked(early, root).test(early.other, incumbent=early.model)
        assert verdict.is_accepted and verdict.is_eligible is (not failed)
        assert verdict.to_document()["replacement"] == {"passed": not failed, "failed_conditions": failed}
        assert _measures(root)["failed_conditions"] == [] and _measures(root)["replacement"]["failed_conditions"] == failed

    def test_a_failure_of_attempt_33_keeps_the_candidate(
        self, early: Early, root: Path, found: tuple, quick: Callable, monkeypatch: pytest.MonkeyPatch  # noqa: F811
    ) -> None:
        def broken(_: object) -> object:
            # 후보의 수익은 33을 재기 앞에 남긴다.
            assert (path.exists(), [item.is_finished for item in _ledger(root).find(ID)]) == (True, [False])
            raise RuntimeError("secret")

        split = found[0].split
        path = _ledger(root).returns_path(
            HoldoutAttempt(experiment_id=ID, model_name="m", model_version="1", split=split, started_at=NOW)
        )
        monkeypatch.setattr(prediction_holdout, "measure_incumbent", broken)
        verdict = _locked(early, root).test(early.other, incumbent=early.model)
        assert verdict.is_accepted and verdict.failed_replacement == ("holdout_difference",)
        assert "secret" not in json.dumps(verdict.to_document())
        assert _measures(root)["incumbent"]["error"] == "RuntimeError: secret"

    def test_stopping_while_attempt_33_runs_keeps_the_candidate(
        self, early: Early, root: Path, quick: Callable, monkeypatch: pytest.MonkeyPatch  # noqa: F811
    ) -> None:
        def stop(_: object) -> None:
            raise KeyboardInterrupt

        monkeypatch.setattr(prediction_holdout, "measure_incumbent", stop)
        with pytest.raises(KeyboardInterrupt):
            _locked(early, root).test(early.other, incumbent=early.model)
        (record,) = _ledger(root).find(ID)
        assert record.passed is True and record.measures["cost"]["passed"] is True
        assert record.measures["incumbent"]["error"].startswith("KeyboardInterrupt")
        assert record.measures["replacement"]["failed_conditions"] == ["holdout_difference"]
        with pytest.raises(HoldoutAlreadyUsedError, match="passed"):
            _locked(early, root).test(early.other, incumbent=early.model)

    def test_a_process_that_dies_while_attempt_33_runs_keeps_the_candidate(self) -> None:
        def session(value: int, follow: Callable) -> ProcessSession:
            # 새 프로세스가 읽을 수 있게 내장 함수로 준비하고 잰다. 준비한 값이 follow의 인자다.
            return ProcessSession(functools.partial(int, value), int, int, (), follow)

        dead = session(9, os._exit)
        assert dead.measure() == 9
        with pytest.raises(Exception, match="exit code 9") as raised:
            dead.follow()
        assert "exit code 9" in failure_text(raised.value)
        dead.stop()
        # 이어 잴 것을 받지 않고 멈춰도 프로세스가 남지 않는다.
        waiting = session(600, time.sleep)
        assert waiting.measure() == 600
        waiting.stop()
        assert not waiting._process.is_alive()
        good = session(3, int)
        assert (good.measure(), good.follow()) == (3, 3)

    @pytest.mark.parametrize("where", ["prepare", "begin", "measure", "returns", "finish"])
    def test_dying_anywhere_counts_at_most_once(
        self, early: Early, root: Path, quick: Callable, monkeypatch: pytest.MonkeyPatch, where: str  # noqa: F811
    ) -> None:
        def die(*_: object, **__: object) -> object:
            raise KeyboardInterrupt

        target = {
            "prepare": (prediction_holdout, "prepare_prediction"), "measure": (prediction_holdout, "measure_prediction"),
            "returns": (locked_run, "save_returns"), "begin": (HoldoutLedger, "begin"), "finish": (HoldoutLedger, "finish"),
        }[where]  # fmt: skip
        with monkeypatch.context() as patch:
            patch.setattr(*target, die)
            with pytest.raises(KeyboardInterrupt):
                _locked(early, root).test(early.other, incumbent=early.model)
        if where in ("prepare", "begin"):
            assert _ledger(root).count() == 0
            assert _locked(early, root).test(early.other, incumbent=early.model).attempt_count == 1
            return
        with pytest.raises(HoldoutAlreadyUsedError, match="not finished"):
            _locked(early, root).test(early.other, incumbent=early.model)
        assert _ledger(root).count() == 1

    def test_one_test_even_in_another_quarter_and_a_shared_limit(
        self, early: Early, root: Path, quick: Callable, monkeypatch: pytest.MonkeyPatch  # noqa: F811
    ) -> None:
        for digit in "abc":
            _other_layer(root, digit)
        with pytest.raises(HoldoutLimitError):
            _locked(early, root).test(early.other, incumbent=early.model)
        shutil.rmtree(root / "holdout")

        def broken(_: object) -> object:
            raise RuntimeError("secret 9.9")

        monkeypatch.setattr(prediction_holdout, "measure_prediction", broken)
        with pytest.raises(ConfirmationRunError) as raised:
            _locked(early, root).test(early.other, incumbent=early.model)
        assert "9.9" not in str(raised.value) and _ledger(root).count() == 1
        with pytest.raises(HoldoutAlreadyUsedError, match="failed with an error"):
            _locked(early, root, clock=lambda: datetime(2023, 1, 10, 3, tzinfo=UTC)).test(
                early.other, incumbent=early.model
            )
        assert _ledger(root).count() == 1

    def test_another_process_that_tested_it_while_this_one_prepared(
        self, early: Early, root: Path, found: tuple, quick: Callable, monkeypatch: pytest.MonkeyPatch  # noqa: F811
    ) -> None:
        def prepare(*_: object) -> object:
            # 앞 분기의 장부라 begin은 보지 않는다.
            _ledger(root).begin(
                HoldoutAttempt(
                    experiment_id=ID, model_name="m", model_version="1", split=found[0].split,
                    started_at=NOW - timedelta(days=100),
                )  # fmt: skip
            )
            return found[0]

        monkeypatch.setattr(prediction_holdout, "prepare_prediction", prepare)
        with pytest.raises(HoldoutAlreadyUsedError):
            _locked(early, root).test(early.other, incumbent=early.model)
        assert _ledger(root).count() == 1

    def test_an_old_evaluation_already_saw_the_holdout(self, early: Early, root: Path, quick: Callable) -> None:  # noqa: F811
        _locked(early, root).test(early.other, incumbent=early.model)
        (path,) = (root / "holdout").glob("*/*.json")
        document = json.loads(path.read_text(encoding="utf-8"))
        for measures in ({"measures": {"sharpe": 1.0}}, {}):
            path.write_text(json.dumps({k: v for k, v in document.items() if k != "measures"} | measures))
            with pytest.raises(HoldoutAlreadyUsedError, match="older evaluation"):
                _locked(early, root).test(early.other, incumbent=early.model)

    def test_refused_before_recording(self, early: Early, root: Path, quick: Callable) -> None:  # noqa: F811
        def refused(match: str, model: Path = early.other, incumbent: Path = early.model, **changes: object) -> None:
            with pytest.raises(ValueError, match=match):
                _locked(early, root, **changes).test(model, incumbent=incumbent)

        refused("layer 1 confirmation ledger has no candidate", model=early.model)
        refused("has no candidate", confirmation_directory=root / "typo")
        refused("not the ones of the confirmation", settings=dataclasses.replace(_settings(), holding_count=4))
        refused("criteria version", criteria=dataclasses.replace(CRITERIA, version=CRITERIA.version + 1))
        refused("attempt 33 itself", incumbent_id=ID)
        refused("not attempt 33", incumbent=early.other)
        refused("trained after the open period", clock=lambda: datetime(2021, 8, 2, 3, tzinfo=UTC))
        refused("has no record", create_ledger=False)
        path = root / "layer1" / f"{ID}.json"
        whole = json.loads(path.read_text(encoding="utf-8"))
        for changes, match in (
            ({"passed": False}, "did not pass"),
            ({"passed": None, "gates": None}, "did not pass"),
            ({"model_sha256": "0" * 64}, "not the one that was confirmed"),
            ({"incumbent": whole["incumbent"] | {"model_sha256": "0" * 64}}, "the confirmation compared with"),
        ):
            _edit(path, **changes)
            refused(match)
            path.write_text(json.dumps(whole), encoding="utf-8")
        (root / "layer1" / "returns" / f"{ID}.json").unlink()
        refused("gate 5 cannot be measured")
        assert _ledger(root).count() == 0

    def test_preparing_refuses_what_would_fail_later(
        self, early: Early, found: tuple, monkeypatch: pytest.MonkeyPatch  # noqa: F811
    ) -> None:
        split = found[0].split
        prepare = functools.partial(
            _real_prepare, settings_json=_settings().to_json(), candidate=_checked(early.other),
            incumbent=_checked(early.model),
        )  # fmt: skip
        # 부른 쪽이 검사한 뒤 폴더가 바뀌었으면 재지 않고 실패한다.
        for name, folder in (("candidate", early.other), ("incumbent", early.model)):
            changed = prepare(early.data, split=split, **{name: (str(folder), "0" * 64)})
            with pytest.raises(ValueError, match=f"changed after it was checked: {folder}$"):
                _real_measure(changed)
        # 5일 뒤의 정답이 나올 날이 하루도 없는 구간과 꼭 하루 있는 구간.
        days = early.data.trading_days()
        first = days.index(split.holdout_start)
        with pytest.raises(ValueError, match="no day of the holdout has its answer"):
            prepare(early.data, split=dataclasses.replace(split, holdout_end=days[first + 4]))
        prepare(early.data, split=dataclasses.replace(split, holdout_end=days[first + 5]))
        with pytest.raises(ValueError, match="does not have the holdout"):
            prepare(early.data, split=dataclasses.replace(split, holdout_end=split.holdout_end.replace(year=2035)))
        # 고르는 날은 있어도 통계량의 창이 차지 않는다.
        start = split.holdout_start - timedelta(days=3)
        late = StoredDailyMarketData(early.folder, end=split.holdout_end, start=start, early_days=True)
        with pytest.raises(ValueError, match="trading days"):
            prepare(late, split=split)
        with monkeypatch.context() as patch:
            patch.setattr(Experiment, "indexes", property(lambda _: ("KOSPI",)))
            patch.setattr(PastMarketData, "named_index_closes", lambda *_: {})
            with pytest.raises(ValueError, match="needs the index KOSPI"):
                prepare(early.data, split=split)
        # 적기 앞에 모델이 도는지 본다.
        empty = predict_table(found[0].model, early.data, [split.open_end])
        empty = dataclasses.replace(empty, days={split.open_end: {}})
        monkeypatch.setattr(prediction_holdout, "predict_table", lambda *_: empty)
        with pytest.raises(ValueError, match="the candidate predicts no stock"):
            prepare(early.data, split=split)


# quick이 바꾸기 앞의 것.
_real_prepare = prediction_holdout.prepare_prediction
_real_measure = prediction_holdout.measure_prediction


@pytest.mark.skipif(importlib.util.find_spec("torch") is None, reason="PyTorch is not installed")
class TestCommand:
    """holdout-prediction 명령과 강화학습의 표시.

    @doc: knowledge/semantic/design/Experiments.md#920-1층의-잠근-시험과-비용-견딤
    """

    @pytest.fixture
    def ready(self, world: World, passed: Path, monkeypatch: pytest.MonkeyPatch) -> World:  # noqa: F811
        """1층의 확인을 통과한 후보가 있는 폴더. 명령의 시계는 NOW다."""
        shutil.copytree(passed / "layer1", world.root / "layer1")
        monkeypatch.setattr(choosing, "DEFAULT_REFERENCE", world.attempt)
        opened = functools.partial(StoredDailyMarketData, start=FIRST, early_days=True)
        for module, runner in (
            (prediction_cli, PredictionHoldoutRunner), (portfolio_cli, PortfolioHoldoutRunner),
        ):  # fmt: skip
            monkeypatch.setattr(module, runner.__name__, functools.partial(runner, clock=lambda: NOW))
            monkeypatch.setattr(module, "StoredDailyMarketData", opened)
        return world

    def _here(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """새 프로세스 대신 이 프로세스에서 잰다."""
        for module, name in ((prediction_cli, "PredictionHoldoutRunner"), (portfolio_cli, "PortfolioHoldoutRunner")):
            real = getattr(module, name)
            monkeypatch.setattr(module, name, lambda real=real, **given: real(**(given | {"load_data": None})))

    def _run(self, ready: World, **changes: Path) -> int:
        folders = {
            "--confirmation-dir": ready.root / "layer1", "--portfolio-confirmation-dir": ready.root / "layer2",
            "--holdout-dir": ready.root / "holdout", "--incumbent": ready.early.model,
        } | {f"--{name}-dir": folder for name, folder in changes.items()}  # fmt: skip
        files = ready._files()
        files = files[: files.index("--allocation")]
        return main(
            [
                "holdout-prediction", str(ready.early.other), "--new-ledger", *files,
                *(str(item) for pair in folders.items() for item in pair),
            ]
        )  # fmt: skip

    def test_the_command_runs_in_a_new_process(self, ready: World, capsys: pytest.CaptureFixture) -> None:
        code = self._run(ready)
        said = capsys.readouterr()
        shown = json.loads(said.out)
        assert set(shown) == _SHOWN | {"trade_gate"} and shown["trade_gate"] is False
        assert code == (0 if shown["outcome"] == "passed" else 1)
        assert "layer 2 confirmation folder" in said.err
        measures = _measures(ready.root)
        assert measures["incumbent"]["difference_mean"] is not None and measures["returns_saved"] is True
        assert self._run(ready) == 2 and "already had its locked test" in capsys.readouterr().err
        assert _ledger(ready.root).count() == 1

    def test_from_an_attempt_number_to_the_locked_test(
        self, ready: World, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
    ) -> None:
        """시도 번호 둘로 저장 모델을 만들고, 그 폴더로 확인과 잠근 시험을 끝까지 한다."""
        self._here(monkeypatch)
        shutil.rmtree(ready.root / "layer1")
        monkeypatch.setattr(prediction_cli, "_today", MODEL_DAY.date)
        # 저장은 진짜 명령처럼 2020년부터의 시세로 한다.
        opened = prediction_cli.StoredDailyMarketData
        monkeypatch.setattr(prediction_cli, "StoredDailyMarketData", StoredDailyMarketData)
        candidate = ready.journal.begin(
            Proposal(experiment=_experiment(31), reason="t", proposed_by="t"), _settings(), MODEL_DAY
        )
        settings = ready.root / "settings.json"
        settings.write_text(_settings().to_json(), encoding="utf-8")
        places = ["--settings", str(settings), "--data-dir", str(ready.early.folder)]
        journal = ["--journal-dir", str(ready.root / "journal")]

        def save(number: int, folder: str) -> int:
            return main(["save-model", str(number), str(ready.root / folder), *places, *journal])

        assert save(candidate, "new") == 2 and "did not succeed" in capsys.readouterr().err
        ready.journal.finish(
            candidate, finished_at=MODEL_DAY, seconds=1.0, result={"comparison": {"adjusted_sharpe": 0.1}, "folds": []}
        )
        assert save(999, "new") == 2 and "no attempt" in capsys.readouterr().err
        settings.write_text(dataclasses.replace(_settings(), holding_count=4).to_json(), encoding="utf-8")
        assert save(candidate, "new") == 2 and "other research settings" in capsys.readouterr().err
        settings.write_text(_settings().to_json(), encoding="utf-8")
        with monkeypatch.context() as patch:
            patch.setattr(Experiment, "part_revisions", property(lambda _: []))
            assert save(candidate, "new") == 2 and "its parts changed" in capsys.readouterr().err
        assert not (ready.root / "new").exists()
        count = ready.journal.count()
        for number, folder, made in ((candidate, "new", ready.early.other), (ready.attempt, "old", ready.early.model)):
            assert save(number, folder) == 0
            shown = json.loads(capsys.readouterr().out)
            # 같은 자료로 만든 것은 해시까지 같다. 성적은 내지 않는다.
            assert shown["model_sha256"] == folder_sha256(ready.root / folder) == folder_sha256(made)
            assert set(shown) == {
                "number", "experiment_id", "candidate_id", "folder", "model_sha256", "training_start", "training_end",
            }  # fmt: skip
        before = folder_sha256(ready.root / "new")
        assert save(ready.attempt, "new") == 2 and "never replaced" in capsys.readouterr().err
        assert folder_sha256(ready.root / "new") == before and ready.journal.count() == count

        loose = dataclasses.replace(CRITERIA, min_confirmation_days=20, min_value_stocks=1)
        real = ConfirmationRunner
        monkeypatch.setattr(
            cli, "ConfirmationRunner",
            lambda **given: real(**(given | {"clock": lambda: NOW, "criteria": loose, "null_scale_count": 3, "load_data": None, "data": ready.early.data})),
        )  # fmt: skip
        models = [str(ready.root / "new"), "--incumbent", str(ready.root / "old")]
        ledger = ready.root / "layer1"
        assert main(["confirm", *models, *places, *journal, "--confirmation-dir", str(ledger), "--new-ledger"]) in (0, 1)
        path = ledger / f"{ID}.json"
        assert json.loads(path.read_text(encoding="utf-8"))["error"] is None
        # 가짜 시세라 떨어졌을 수 있다. 여기서 보는 것은 두 명령이 폴더를 받는지다.
        _edit(path, passed=True)
        capsys.readouterr()
        monkeypatch.setattr(prediction_cli, "StoredDailyMarketData", opened)
        code = main(
            [
                "holdout-prediction", *models, *places, *journal, "--confirmation-dir", str(ledger), "--new-ledger",
                "--portfolio-confirmation-dir", str(ready.root / "layer2"), "--holdout-dir", str(ready.root / "holdout"),
            ]
        )  # fmt: skip
        said = capsys.readouterr()
        assert code in (0, 1), said.err
        assert _measures(ready.root)["incumbent"]["error"] is None

    def test_the_mark_after_both_layers_are_accepted(
        self, ready: World, confirmed: Path, quick: Callable, monkeypatch: pytest.MonkeyPatch,  # noqa: F811
        capsys: pytest.CaptureFixture,
    ) -> None:  # fmt: skip
        self._here(monkeypatch)
        shutil.copytree(confirmed / "layer2", ready.root / "layer2")
        mark = ready.root / "layer1" / "trade_gate.json"
        # 시도 33보다 못해 자격은 없어도 1층 합격이다.
        quick(other=0.01)
        assert self._run(ready) == 0
        shown = json.loads(capsys.readouterr().out)
        assert (shown["outcome"], shown["eligible"], shown["trade_gate"]) == ("passed", False, False)
        assert not mark.exists()
        (record,) = (ready.root / "layer2").glob("*.json")
        assert main(
            [
                "holdout-portfolio", str(ready.early.model), record.stem, "--confirmation-dir",
                str(ready.root / "layer2"), "--layer1-dir", str(ready.root / "layer1"), "--holdout-dir",
                str(ready.root / "holdout"), *ready._files(),
            ]
        ) == 0  # fmt: skip
        assert json.loads(capsys.readouterr().out)["trade_gate"] is True
        require_trade_gate(ready.root / "layer1")
        mark.unlink()
        # 1층의 명령을 다시 불러도 같다.
        assert self._run(ready) == 2
        assert json.loads(mark.read_text(encoding="utf-8"))["layer1"]["evidence"] == ID
        # 잘못 친 폴더면 알린다.
        capsys.readouterr()
        assert self._run(ready, confirmation=ready.root / "typo") == 2
        assert "layer 1 confirmation folder" in capsys.readouterr().err and mark.exists()

    def test_any_end_refreshes_the_mark(
        self, ready: World, quick: Callable, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
    ) -> None:
        mark = ready.root / "layer1" / "trade_gate.json"
        confirm = [
            "confirm", str(ready.early.other), "--settings", str(ready.root / "settings.json"), "--data-dir", "x",
            "--confirmation-dir", str(ready.root / "layer1"), "--portfolio-confirmation-dir",
            str(ready.root / "layer2"), "--holdout-dir", str(ready.root / "holdout"), "--incumbent",
            str(ready.early.model), "--journal-dir", "journal",
        ]  # fmt: skip
        commands = (
            (cli, lambda: main(confirm)), (portfolio_cli, ready.confirm), (prediction_cli, lambda: self._run(ready)),
        )  # fmt: skip
        for error in (RuntimeError, KeyboardInterrupt):

            def broken(*_: object, error: type = error) -> None:
                raise error("unexpected")

            for module, command in commands:
                mark.write_text("{}", encoding="utf-8")
                with monkeypatch.context() as patch:
                    patch.setattr(module, "load_experiment_model", broken)
                    with pytest.raises(error, match="unexpected"):
                        command()
                assert not mark.exists()
        assert _ledger(ready.root).count() == 0

    def test_does_not_start_in_the_window_of_the_agent(
        self, ready: World, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
    ) -> None:
        def busy(*_: object) -> None:
            raise AgentWindowError("busy")

        monkeypatch.setattr(prediction_cli, "require_outside_window", busy)
        assert self._run(ready) == 2 and "busy" in capsys.readouterr().err
        assert _ledger(ready.root).count() == 0


def test_a_confirmation_needs_attempt_33(
    early: Early, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture  # noqa: F811
) -> None:
    """확인은 한 번뿐이라 시도 33 없이는 시작하지 않고, 33의 저장 모델이 없거나 후보가 33 자신이면 세지 않고 거절한다.

    @doc: knowledge/semantic/design/Experiments.md#913-확인-명령과-잠근-시험의-관문
    """
    (tmp_path / "settings.json").write_text(_settings().to_json(), encoding="utf-8")
    arguments = [
        "confirm", os.fspath(early.model), "--settings", str(tmp_path / "settings.json"), "--data-dir",
        os.fspath(early.folder), "--confirmation-dir", str(tmp_path / "ledger"), "--new-ledger",
    ]  # fmt: skip
    journal, incumbent = ["--journal-dir", "journal"], ["--incumbent", os.fspath(early.model)]
    for missing, given in (("--incumbent", journal), ("--journal-dir", incumbent)):
        with pytest.raises(SystemExit) as stopped:
            main([*arguments, *given])
        assert stopped.value.code == 2 and missing in capsys.readouterr().err
    monkeypatch.setattr(cli, "read_incumbent_id", lambda _: OLD)
    gone = str(tmp_path / "gone")
    assert main([*arguments, *journal, "--incumbent", gone]) == 2
    said = capsys.readouterr().err
    assert "No such file or directory" in said and gone in said
    assert main([*arguments, *journal, *incumbent]) == 2 and "attempt 33 itself" in capsys.readouterr().err
    assert not (tmp_path / "ledger").exists()
