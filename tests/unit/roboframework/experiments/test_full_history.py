"""합격한 1층을 모든 날로 다시 배우는 목표: 자격, 두 길이의 목표와 견줌, 돌아가기, 기록, 명령. 가짜 시세로만 돈다.

@doc: knowledge/semantic/design/Experiments.md#8-테스트
"""

import dataclasses
import functools
import json
from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest

from roboframework.backtest import (
    HoldoutAttempt,
    HoldoutLedger,
    HoldoutSplit,
    PastMarketData,
    PerformanceMetrics,
    ResearchSettings,
    StoredDailyMarketData,
)
from roboframework.experiments import ExperimentJournal, Proposal, cli, full_history, live_allocation, targets
from roboframework.experiments.acceptance import CRITERIA
from roboframework.experiments.cli import _stored_quotes, main
from roboframework.experiments.confirmation import ConfirmationAttempt, ConfirmationLedger
from roboframework.experiments.confirmation_run import confirmation_candidate
from roboframework.experiments.full_history import (
    FullHistory,
    LengthBook,
    LengthCheck,
    LengthRecord,
    compared_days,
    run_due_checks,
)
from roboframework.experiments.targets import RefusalReason, TargetsBook, TargetsRefused, make_daily_targets
from roboframework.market import AssetClass, Instrument, Market

FIRST = date(2024, 1, 2)
NOW = datetime(2024, 8, 15, 3, tzinfo=UTC)
DAY = date(2024, 9, 2)
MARK = {"start": "2016-01-04"}
SPLIT = HoldoutSplit(
    open_start=FIRST, open_end=date(2024, 5, 1), gap_days=30, holdout_start=date(2024, 6, 1), holdout_end=date(2024, 7, 31)
)
METRICS = PerformanceMetrics(
    annual_return=0.1, cagr=0.1, sharpe=1.0, information_ratio=0.5, turnover=0.2, fitness=None, max_drawdown=-0.1,
    margin_bps=None, average_holdings=10.0, average_cash_ratio=0.05, max_weight=0.1,
)  # fmt: skip


class _EveryDay:
    """시험 시세처럼 날마다 장이 열리는 달력."""

    def previous_trading_day(self, day: date) -> date:
        return day - timedelta(days=1)


@dataclasses.dataclass
class World:
    """합격한 시도 하나의 기록과 두 장부, 그날의 목표를 만드는 함수.

    @doc: knowledge/semantic/design/Experiments.md#8-테스트
    """

    root: Path
    data_dir: Path
    journal: ExperimentJournal
    settings: ResearchSettings
    experiment: object
    number: int

    @property
    def full(self) -> FullHistory:
        return FullHistory(
            load_data=functools.partial(_stored_quotes, self.data_dir),
            confirmation_directory=self.root / "layer1", holdout_directory=self.root / "holdout", first_day=FIRST,
        )  # fmt: skip

    def attempt(self, experiment: object, **result: object) -> int:
        """성공한 시도."""
        number = self.journal.begin(Proposal(experiment=experiment, reason="t", proposed_by="t"), self.settings, NOW)
        found = {"comparison": {"adjusted_sharpe": 0.5}, "folds": [], "split": {"holdout_end": "2024-07-31"}}
        self.journal.finish(number, finished_at=NOW, seconds=1.0, result=found | result)
        return number

    def accept(self, settings_id: str | None = None, **measures: object) -> None:
        """1층의 확인과 잠근 시험을 지난 기록. measures는 잠근 시험의 칸을 바꾼다."""
        candidate = confirmation_candidate([self.experiment.id])  # type: ignore[attr-defined]
        confirmed = ConfirmationAttempt(
            candidate_id=candidate, settings_id=settings_id or self.settings.id, model_sha256="f" * 64, early_data=None,
            delisted_sha256=None, started_at=NOW, criteria_version=CRITERIA.version,
        )  # fmt: skip
        ledger = ConfirmationLedger(self.root / "layer1")
        ledger.begin(confirmed)
        ledger.finish(dataclasses.replace(confirmed, passed=True, gates={}))
        test = HoldoutAttempt(experiment_id=candidate, model_name="m", model_version="1", split=SPLIT, started_at=NOW)
        holdout = HoldoutLedger(self.root / "holdout", limit=9)
        holdout.begin(test)
        found = {
            "layer": 1, "criteria_version": CRITERIA.version, "cost": {"passed": True}, "failed_conditions": [],
            "replacement": {"passed": True, "failed_conditions": []},
        } | measures  # fmt: skip
        holdout.finish(dataclasses.replace(test, passed=True, metrics=METRICS, measures=found))

    def make(self, *, book: str = "targets", full: bool = True, **changes: object) -> dict:
        arguments = {
            "journal": self.journal, "settings": self.settings, "book": TargetsBook(self.root / book), "day": DAY,
            "load_data": functools.partial(_stored_quotes, self.data_dir), "clock": lambda: NOW,
            "index_days": lambda day: [day - timedelta(days=number) for number in range(1, 9)],
            "calendar": _EveryDay(), "number": self.number, "full_history": self.full if full else None,
        }  # fmt: skip
        return make_daily_targets(**(arguments | changes))

    @property
    def record(self) -> LengthRecord:
        """목표 폴더의 두 길이의 기록."""
        return LengthBook(self.root / "targets").read(self.experiment.id)  # type: ignore[attr-defined]


@pytest.fixture
def world(
    tmp_path: Path, settings: ResearchSettings, plain_experiment: object, data_dir: Path, in_process: None
) -> World:
    """성공한 시도 하나와 빈 두 장부.

    @doc: knowledge/semantic/design/Experiments.md#8-테스트
    """
    found = World(tmp_path, data_dir, ExperimentJournal(tmp_path / "journal"), settings, plain_experiment, 0)
    found.number = found.attempt(plain_experiment)
    return found


def _weights(**values: str) -> dict:
    from decimal import Decimal

    return {
        Instrument(market=Market.KR, symbol=name[1:], asset_class=AssetClass.STOCK): Decimal(value)
        for name, value in values.items()
    }


ONE, OTHER = _weights(s000001="1"), _weights(s000002="0.5", s000003="0.25")


def _record(count: int, full: dict = ONE, tested: dict = OTHER, last: date = DAY - timedelta(days=1)) -> LengthRecord:
    """last까지 count일의 기록."""
    return LengthRecord(days={last - timedelta(days=number): (full, tested) for number in range(count)})


class TestEligibility:
    """합격하고 자격이 있는 시도에만 연다. 2020년 앞의 날을 쓴 시도의 거절도 그때만 푼다.

    @doc: knowledge/semantic/design/Experiments.md#562-모든-날로-다시-배운-모델
    """

    def _refused(self, world: World, match: str, **changes: object) -> None:
        with pytest.raises(TargetsRefused, match=match) as refused:
            world.make(**changes)
        assert refused.value.reason is RefusalReason.NO_ATTEMPT
        assert not (world.root / "targets").exists()

    def test_not_accepted(self, world: World, experiment: Callable) -> None:
        self._refused(world, "not accepted in layer 1")
        world.accept()
        # 다른 설정의 시도는 여전히 닫혀 있다.
        self._refused(world, "not accepted in layer 1", number=world.attempt(experiment(training_days=31)))
        with pytest.raises(ValueError, match="needs the number"):
            world.make(number=None)

    @pytest.mark.parametrize(
        ("changes", "match"),
        [
            ({"failed_conditions": ["cost"], "cost": {"passed": False}}, "not accepted"),
            ({"criteria_version": CRITERIA.version - 1}, "not accepted"),
            ({"replacement": {"passed": False, "failed_conditions": ["holdout_difference"]}}, "may not replace attempt 33"),
            ({"replacement": None}, "not_measured"),
            ({"settings_id": "other"}, "other research settings"),
        ],
    )
    def test_accepted_is_not_enough(self, world: World, changes: dict, match: str) -> None:
        world.accept(**changes)
        self._refused(world, match)

    def test_an_unreadable_ledger(self, world: World) -> None:
        world.accept()
        (next((world.root / "layer1").glob("*.json"))).write_text("{")
        self._refused(world, "cannot read the confirmation record")

    def test_early_data_is_released_only_for_the_accepted(self, world: World) -> None:
        marked = world.attempt(world.experiment, early_data=MARK)
        self._refused(world, "not accepted", number=marked)
        world.accept()
        self._refused(world, "early_data", number=marked, full=False)
        assert world.make(number=marked)["full_history"]["used"] == "full"


class TestTargets:
    """긴 모델의 목표로 매매하고, 시험한 길이의 목표를 함께 적는다.

    @doc: knowledge/semantic/design/Experiments.md#562-모든-날로-다시-배운-모델
    """

    def test_both_lengths_are_recorded_and_without_it_nothing_changes(self, world: World) -> None:
        world.accept()
        plain = world.make(book="plain", full=False)
        assert "full_history" not in plain and not (world.root / "plain" / "full_history.json").exists()
        made = world.make()
        found = made.pop("full_history")
        # 매매할 목표는 긴 모델의 것이고, 나머지 칸의 모양은 같다.
        assert set(made) == set(plain) and made["predictions"] != plain["predictions"]
        assert [item["choice_day"] for item in made["tranches"]] == [item["choice_day"] for item in plain["tranches"]]
        assert found["tested"]["target"] == plain["target"]
        value = found["tested"]["rank_correlation"]
        assert value["day"] == made["close_day"] and value["stock_count"] == 10 and -1 <= value["value"] <= 1
        assert (found["used"], found["first_day"], found["compared_days"]) == ("full", "2024-01-02", 0)
        assert (found["checks"], found["problem"], found["early_data"]) == ([], None, None)
        ((day, pair),) = world.record.days.items()
        assert day == DAY
        assert [full_history._write_weights(item) for item in pair] == [made["target"]["weights"], plain["target"]["weights"]]
        # 다시 부르면 파일을 그대로 준다. 이 길로 만들지 않은 파일은 쓰지 않는다.
        assert world.make() == made | {"full_history": found}
        with pytest.raises(ValueError, match="without the full history"):
            world.make(book="plain")

    def test_the_history_must_reach_the_first_day(self, world: World) -> None:
        world.accept()
        late = functools.partial(StoredDailyMarketData, world.data_dir, start=FIRST + timedelta(days=3))
        with pytest.raises(TargetsRefused, match="does not have both") as refused:
            world.make(full_history=dataclasses.replace(world.full, load_data=_Until(late)))
        assert refused.value.reason is RefusalReason.FAILED

    def test_a_failure_of_the_tested_length_keeps_the_targets(
        self, world: World, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        world.accept()
        make = targets.make_live_targets

        def broken(**given: object) -> object:
            if given["history"] is None:
                raise RuntimeError("no memory")
            return make(**given)

        monkeypatch.setattr(targets, "make_live_targets", broken)
        found = world.make()["full_history"]
        assert found["used"] == "full" and found["tested"] is None and found["problem"] == "RuntimeError: no memory"
        assert world.record == LengthRecord()

    def test_a_record_that_cannot_be_read_or_written(self, world: World, monkeypatch: pytest.MonkeyPatch) -> None:
        world.accept()
        path = world.root / "targets" / "full_history.json"
        path.parent.mkdir()
        for content in ("{", "{}", '{"format": "roboframework.full-history", "format_version": 1, "experiments": {"%s": {}}}'):
            path.write_text(content.replace("%s", world.experiment.id))  # type: ignore[attr-defined]
            # 이미 돌아갔는지 모르므로 목표를 내지 않는다.
            with pytest.raises(TargetsRefused) as refused:
                world.make()
            assert refused.value.reason is RefusalReason.FAILED
        path.unlink()

        def full(*_: object) -> None:
            raise OSError("no space left")

        monkeypatch.setattr(full_history, "write_atomically", full)
        assert "no space left" in world.make()["full_history"]["problem"]


class _Until:
    """날 하나를 받아 그날까지의 시세를 여는 함수. 새 프로세스로 넘길 수 있다."""

    def __init__(self, load: Callable) -> None:
        self.load = load

    def __call__(self, day: date) -> StoredDailyMarketData:
        return self.load(end=day)


class TestChecks:
    """63일과 126일이 찼을 때 한 번씩 견주고, 긴 모델이 뚜렷이 못하면 시험한 길이로 돌아간다.

    @doc: knowledge/semantic/design/Experiments.md#562-모든-날로-다시-배운-모델
    """

    @pytest.fixture
    def data(self, data_dir: Path) -> StoredDailyMarketData:
        """DAY 앞날까지의 시세.

        @doc: knowledge/semantic/design/Experiments.md#8-테스트
        """
        return _stored_quotes(data_dir, DAY - timedelta(days=1))

    def test_when_and_on_which_days(self, data: StoredDailyMarketData, settings: ResearchSettings) -> None:
        assert run_due_checks(data, _record(62), settings).checks == ()
        # 늦게 불러도 첫 63일로만 견주므로 결과가 같다. 시세가 없는 날은 세지 않는다.
        last = DAY - timedelta(days=1)
        whole = _record(100)
        first = min(whole.days)
        early = LengthRecord(days={day: pair for day, pair in whole.days.items() if day < first + timedelta(days=63)})
        (check,) = run_due_checks(data, whole, settings).checks
        assert (check,) == run_due_checks(data, early, settings).checks
        assert (check.day_count, check.start, check.end) == (63, first, first + timedelta(days=62))
        future = dataclasses.replace(early, days={**_record(5, last=last + timedelta(days=5)).days, **_record(62).days})
        assert len(compared_days(future, data.trading_days())) == 62
        assert run_due_checks(data, future, settings).checks == ()
        both = run_due_checks(data, _record(130), settings).checks
        assert [item.day_count for item in both] == [63, 126] and both[0].start == both[1].start
        # 두 번을 마쳤으면 더 견주지 않는다.
        assert run_due_checks(data, dataclasses.replace(whole, checks=both), settings).checks == both

    def test_the_sign_and_the_days_without_targets(
        self, data: StoredDailyMarketData, settings: ResearchSettings, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        same = run_due_checks(data, _record(63, ONE, ONE), settings).checks[0]
        assert same.t == 0 and not same.reverts
        better = run_due_checks(data, _record(63), settings).checks[0]
        worse = run_due_checks(data, _record(63, OTHER, ONE), settings).checks[0]
        assert better.t == pytest.approx(-worse.t) and better.t != 0
        # 부호: 그동안 가장 오른 종목을 든 쪽이 긴 모델이면 양수, 시험한 길이면 음수다.
        window = sorted(_record(63).days)
        series = PastMarketData(data, window[-1]).daily_series(len(window))
        gains = {item: found.closes[-1] / found.closes[0] for item, found in series.items()}
        best, worst = ({pick(gains, key=gains.__getitem__): Decimal("0.9")} for pick in (max, min))
        assert run_due_checks(data, _record(63, best, worst), settings).checks[0].t > 0
        assert run_due_checks(data, _record(63, worst, best), settings).checks[0].t < 0
        assert LengthCheck(day_count=63, start=FIRST, end=DAY, t=-2.0).reverts
        assert not LengthCheck(day_count=63, start=FIRST, end=DAY, t=-1.99).reverts
        # 목표가 없던 날은 매매도 견줌도 하지 않는다.
        days = _record(70).days
        gaps = LengthRecord(days={day: pair for number, (day, pair) in enumerate(sorted(days.items())) if number % 10 != 5})
        seen = []
        mean = full_history.daily_mean
        monkeypatch.setattr(full_history, "daily_mean", lambda values, lag: seen.append((len(values), lag)) or mean(values, lag))
        run_due_checks(data, gaps, settings)
        assert seen == [(63, 5)]

    def test_going_back_is_kept(self, world: World, monkeypatch: pytest.MonkeyPatch) -> None:
        world.accept()
        plain = world.make(book="plain", full=False)
        LengthBook(world.root / "targets").write(world.experiment.id, _record(63))  # type: ignore[attr-defined]
        monkeypatch.setattr(full_history, "daily_mean", lambda *_: dataclasses.make_dataclass("M", ["t"])(-2.5))
        made = world.make()
        found = made["full_history"]
        # 돌아간 날부터 시험한 길이의 목표이고, 긴 모델은 배우지 않는다.
        assert found["used"] == "tested" and made["target"] == plain["target"] and found["tested"] is None
        assert [(item["day_count"], item["reverts"]) for item in found["checks"]] == [(63, True)]
        assert found["compared_days"] == 63 and world.record.is_reverted
        monkeypatch.undo()

        def refuse(_: date) -> None:
            raise AssertionError("the long history must not be opened")

        monkeypatch.setattr(targets, "_run_process", lambda work: targets_here(work))
        again = world.make(
            day=DAY + timedelta(days=1), full_history=dataclasses.replace(world.full, load_data=refuse)
        )
        assert again["full_history"]["used"] == "tested" and again["full_history"]["checks"] == found["checks"]

    def test_after_both_checks_only_the_long_model_is_made(self, world: World, monkeypatch: pytest.MonkeyPatch) -> None:
        world.accept()
        checks = tuple(LengthCheck(day_count=count, start=FIRST, end=DAY, t=0.5) for count in (63, 126))
        LengthBook(world.root / "targets").write(world.experiment.id, LengthRecord(checks=checks))  # type: ignore[attr-defined]
        found = world.make()["full_history"]
        assert found["used"] == "full" and found["tested"] is None and len(found["checks"]) == 2
        assert world.record.days == {}

    def test_a_failed_comparison_is_tried_again(self, world: World, monkeypatch: pytest.MonkeyPatch) -> None:
        world.accept()
        LengthBook(world.root / "targets").write(world.experiment.id, _record(63))  # type: ignore[attr-defined]

        def broken(*_: object, **__: object) -> None:
            raise RuntimeError("broken")

        monkeypatch.setattr(full_history, "run_benchmark", broken)
        found = world.make()["full_history"]
        assert found["used"] == "full" and found["problem"] == "RuntimeError: broken"
        # 그날의 두 목표는 적고, 견줌은 하지 않은 것으로 남는다.
        assert len(world.record.days) == 64 and world.record.checks == ()


def targets_here(work: Callable) -> object:
    """직렬화하지 않고 이 프로세스에서 한다.

    @doc: knowledge/semantic/design/Experiments.md#8-테스트
    """
    return work()


def test_other_experiments_keep_their_records(tmp_path: Path) -> None:
    """기록은 실험마다 따로다.

    @doc: knowledge/semantic/design/Experiments.md#562-모든-날로-다시-배운-모델
    """
    book = LengthBook(tmp_path)
    check = LengthCheck(day_count=63, start=FIRST, end=DAY, t=-3.0)
    one, two = _record(3), dataclasses.replace(_record(2, OTHER, ONE), checks=(check,))
    book.write("a", one)
    book.write("b", two)
    assert (book.read("a"), book.read("b"), book.read("c")) == (one, two, LengthRecord())
    assert not one.is_reverted and two.is_reverted and not two.is_comparing


def test_the_policy_path_passes_the_history(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """운용 정책의 목표에서는 굴리기의 예측이 긴 시세로 배우고, 견줄 때만 시험한 길이로 한 번 더 굴린다.

    @doc: knowledge/semantic/design/Experiments.md#562-모든-날로-다시-배운-모델
    """
    from roboframework.experiments.live_allocation import InputsUnavailable

    seen = []

    def forward(**given: object) -> None:
        seen.append(given["history"])
        raise ValueError("stop here")

    monkeypatch.setattr(live_allocation, "predict_forward", forward)
    data = _stored_quotes(world.data_dir, DAY)
    history = object()
    with pytest.raises(InputsUnavailable, match="stop here"):
        live_allocation.allocation_parts(
            data=data, close_day=DAY, experiment=world.experiment, experiment_id="x", settings=world.settings,
            setting=None, rule=None, roll_start=date(2024, 8, 1), retrain_days=10, trial_count=1, history=history,
        )  # type: ignore[arg-type]  # fmt: skip
    assert seen == [history]


class TestCommand:
    """targets --full-history의 인자와 자료의 검사.

    @doc: knowledge/semantic/design/Experiments.md#6-명령줄
    """

    def test_arguments(self, world: World, capsys: pytest.CaptureFixture, monkeypatch: pytest.MonkeyPatch) -> None:
        (world.root / "settings.json").write_text(world.settings.to_json(), encoding="utf-8")
        common = [
            "targets", "--date", "2024-09-03", "--close", "2024-09-02", "--journal-dir", str(world.root / "journal"),
            "--settings", str(world.root / "settings.json"), "--data-dir", str(world.data_dir),
        ]  # fmt: skip
        folders = ["--confirmation-dir", str(world.root / "layer1"), "--holdout-dir", str(world.root / "holdout")]
        number = ["--attempt", str(world.number)]
        for wrong in (["--full-history", *folders], ["--full-history", *number, *folders[:2]], [*number, *folders]):
            assert main([*common, *wrong]) == 2 and "--full-history" in capsys.readouterr().err
        full = [*common, "--full-history", *number, *folders]
        assert main(full) == 4 and json.loads(capsys.readouterr().out)["reason"] == "no_attempt"
        world.accept()
        # 폐지 종목까지 합친 자료라는 표시가 없으면 배우지 않는다.
        assert main(full) == 4
        said = json.loads(capsys.readouterr().out)
        assert said["reason"] == "failed" and "no backfill status" in said["message"]
        monkeypatch.setattr(cli, "_stored_history", _stored_quotes)
        monkeypatch.setattr(cli, "FullHistory", functools.partial(FullHistory, first_day=FIRST))
        assert main(full) == 0
        assert json.loads(capsys.readouterr().out)["full_history"]["used"] == "full"
