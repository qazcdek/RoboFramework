"""목표 서비스의 단위 테스트. 시계와 명령은 가짜이고 폴더는 임시 폴더다.

@doc: knowledge/semantic/design/Deploy.md#71-단위-테스트
"""

import contextlib
import dataclasses
import io
import json
import logging
import threading
from decimal import Decimal
from collections.abc import Sequence
from datetime import UTC, date, datetime, time
from pathlib import Path

import pytest

from roboframework.market import Market
from roboframework.services.cli import main
from roboframework.services.commands import CommandResult
from roboframework.services.targets import (
    ACCOUNT_ENV,
    AllocationSettings,
    FULL_HISTORY_ENV,
    NO_LAYER1,
    POLICY_POINTER_ENV,
    RETRYABLE_REASONS,
    FullHistorySettings,
    LiveTargetsSettings,
    TargetsLoop,
    TargetsServiceSettings,
    another_account,
    chosen_account,
    made_with_another,
    read_result,
    result_path,
    used_attempt,
)
from roboframework.services.trading import TradingLoop

KST = Market.KR.timezone
DAY = date(2027, 1, 4)  # 월요일, 10시에 연다
NEXT = date(2027, 1, 5)


def _kst(day: date, hour: int, minute: int = 0) -> datetime:
    return datetime.combine(day, time(hour, minute), KST)


class Setup:
    """임시 폴더와 가짜 명령으로 만든 목표 서비스 하나.

    @doc: knowledge/semantic/design/Deploy.md#71-단위-테스트
    """

    def __init__(self, tmp_path: Path, holidays: object = None) -> None:
        for name in ("data", "journal", "targets"):
            (tmp_path / name).mkdir()
        (tmp_path / "research.json").write_text("{}")
        holiday_file = tmp_path / "holidays.json"
        default = {"2027": {"holidays": [], "late_open": {DAY.isoformat(): "10:00"}}}
        holiday_file.write_text(json.dumps(default if holidays is None else holidays))
        self.settings = TargetsServiceSettings(
            data_dir=tmp_path / "data",
            journal_dir=tmp_path / "journal",
            research_settings=tmp_path / "research.json",
            targets_dir=tmp_path / "targets",
            holidays_file=holiday_file,
        )
        self.now = _kst(DAY, 7)
        self.calls: list[tuple[tuple[str, ...], float]] = []
        self.result = CommandResult(0, "{}", "")
        self.writes_file = True
        self.stop = threading.Event()
        self.loop = TargetsLoop(self.settings, self._run, self.stop, clock=lambda: self.now)

    def _run(self, module: str, args: Sequence[str], timeout: float, interruptible: bool) -> CommandResult:
        assert module == "roboframework.experiments" and interruptible
        self.calls.append((tuple(args), timeout))
        if self.writes_file:
            day = args[args.index("--date") + 1]
            (self.settings.targets_dir / f"{day}.json").write_text("{}")
        return self.result

    def at(self, moment: datetime) -> None:
        self.now = moment
        self.loop.tick()


def test_targets_are_made_once_and_the_result_is_written(tmp_path: Path) -> None:
    """07:30에 한 번 부르고, 시간 한도는 개장 30분 뒤까지이며, 결과 파일에 목표 파일 이름을 적는다.

    @doc: knowledge/semantic/design/Deploy.md#137-목표-서비스
    """
    setup = Setup(tmp_path)
    setup.at(_kst(DAY, 7, 29))
    assert setup.calls == []

    setup.at(_kst(DAY, 7, 30))
    setup.at(_kst(DAY, 8))

    assert len(setup.calls) == 1
    args, timeout = setup.calls[0]
    assert args[:3] == ("targets", "--date", "2027-01-04")
    assert args[args.index("--targets-dir") + 1] == str(setup.settings.targets_dir)
    assert timeout == 3 * 3600  # 07:30부터 10:30까지
    result = read_result(setup.settings.targets_dir, DAY)
    assert result is not None and result["status"] == "done" and result["file"] == "2027-01-04.json"
    assert oct(result_path(setup.settings.targets_dir, DAY).stat().st_mode & 0o777) == "0o600"


@pytest.mark.parametrize(
    ("result", "writes", "detail"),
    [
        (CommandResult(3, json.dumps({"reason": "stale", "message": "prices are old"}), ""), False, "stale: prices are old"),
        (CommandResult(0, "{}", ""), False, "목표 파일이 없음"),
        (CommandResult(1, "", "Traceback\nValueError: bad\n"), False, "종료 코드 1, ValueError: bad"),
        (CommandResult(None, "", ""), False, "시간 안에 끝나지 않음"),
    ],
)
def test_failures_are_written_and_not_retried(
    tmp_path: Path, result: CommandResult, writes: bool, detail: str
) -> None:
    """실패하면 까닭을 결과 파일에 적고 그날 다시 하지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#137-목표-서비스
    """
    setup = Setup(tmp_path)
    setup.result, setup.writes_file = result, writes

    setup.at(_kst(DAY, 7, 30))
    setup.at(_kst(DAY, 7, 31))

    assert len(setup.calls) == 1
    assert read_result(setup.settings.targets_dir, DAY) == {"status": "failed", "detail": detail}


def test_stop_signal_leaves_no_result_and_restart_retries(tmp_path: Path) -> None:
    """멈춤 신호로 끊긴 목표는 결과를 적지 않아, 다시 켜면 마감 전이면 다시 부른다.

    @doc: knowledge/semantic/design/Deploy.md#137-목표-서비스
    """
    setup = Setup(tmp_path)
    setup.result, setup.writes_file = CommandResult(None, "", ""), False
    setup.stop.set()
    setup.at(_kst(DAY, 7, 30))
    assert read_result(setup.settings.targets_dir, DAY) is None

    setup.stop.clear()
    setup.result, setup.writes_file = CommandResult(0, "{}", ""), True
    setup.at(_kst(DAY, 7, 40))
    assert len(setup.calls) == 2
    assert read_result(setup.settings.targets_dir, DAY)["status"] == "done"  # type: ignore[index]


def test_holidays_late_starts_and_unknown_years_call_nothing(tmp_path: Path) -> None:
    """휴장일, 주말, 개장 30분 뒤, 휴장일 파일에 없는 해에는 부르지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#137-목표-서비스
    """
    setup = Setup(tmp_path, {"2027": {"holidays": [NEXT.isoformat()]}})
    setup.at(_kst(NEXT, 7, 30))
    setup.at(_kst(date(2027, 1, 9), 7, 30))
    setup.at(_kst(DAY, 9, 30))
    setup.at(_kst(date(2028, 1, 4), 7, 30))
    assert setup.calls == []


def test_settings_and_run_targets(tmp_path: Path) -> None:
    """설정을 환경 변수에서 읽고 목표 폴더의 기본값은 시도 기록 옆의 targets다. 틀리면 `run targets`가 `2`다.

    @doc: knowledge/semantic/design/Deploy.md#137-목표-서비스
    """
    setup = Setup(tmp_path)
    s = setup.settings
    environ = {
        "ROBOFRAMEWORK_DATA_DIR": str(s.data_dir),
        "ROBOFRAMEWORK_JOURNAL_DIR": str(s.journal_dir),
        "ROBOFRAMEWORK_RESEARCH_SETTINGS": str(s.research_settings),
        "ROBOFRAMEWORK_MARKET_HOLIDAYS": str(s.holidays_file),
    }
    assert TargetsServiceSettings.from_env(environ) == s
    with pytest.raises(ValueError, match="ROBOFRAMEWORK_DATA_DIR"):
        TargetsServiceSettings.from_env({**environ, "ROBOFRAMEWORK_DATA_DIR": "relative"})

    stop = threading.Event()
    stop.set()
    assert main(["run", "targets"], environ={**environ, "ROBOFRAMEWORK_MARKET_HOLIDAYS": ""}, stop=stop) == 2


@pytest.mark.parametrize("apply", ["off", "on"])
def test_paper_holdings_are_forwarded_to_the_target_command(tmp_path: Path, apply: str) -> None:
    """모의로 설정한 경우에만 전용 폴더의 파일을 목표 명령으로 넘긴다.

    @doc: knowledge/semantic/design/Deploy.md#1377-모의-보유-종목의-분석-자료
    """
    setup = Setup(tmp_path)
    s = setup.settings
    folder = tmp_path / "holdings"
    folder.mkdir()
    environ = {
        "ROBOFRAMEWORK_DATA_DIR": str(s.data_dir),
        "ROBOFRAMEWORK_JOURNAL_DIR": str(s.journal_dir),
        "ROBOFRAMEWORK_RESEARCH_SETTINGS": str(s.research_settings),
        "ROBOFRAMEWORK_MARKET_HOLIDAYS": str(s.holidays_file),
        "ROBOFRAMEWORK_PAPER_HOLDINGS_DIR": str(folder),
        "ROBOFRAMEWORK_PAPER_HOLDINGS_APPLY": apply,
    }
    setup.settings = TargetsServiceSettings.from_env(environ)
    assert setup.settings.paper_holdings_file == folder / "paper_holdings.json"
    assert setup.settings.account == ("paper" if apply == "on" else None)
    setup.loop = TargetsLoop(setup.settings, setup._run, setup.stop, clock=lambda: setup.now)
    setup.at(_kst(DAY, 7, 30))
    args, _ = setup.calls[0]
    assert args[args.index("--paper-holdings-file") + 1] == str(folder / "paper_holdings.json")
    assert ("--apply-paper-holdings" in args) is (apply == "on")
    if apply == "on":
        assert args[args.index("--account") + 1] == "paper"
    with pytest.raises(ValueError, match="only be used for paper targets"):
        TargetsServiceSettings.from_env({**environ, ACCOUNT_ENV: "live"})
    with pytest.raises(ValueError, match="requires ROBOFRAMEWORK_PAPER_HOLDINGS_DIR"):
        TargetsServiceSettings.from_env({**environ, "ROBOFRAMEWORK_PAPER_HOLDINGS_APPLY": "on",
                                         "ROBOFRAMEWORK_PAPER_HOLDINGS_DIR": ""})


def _allocated(tmp_path: Path, setup: Setup) -> dict[str, str]:
    (tmp_path / "allocations").mkdir()
    (tmp_path / "models").mkdir()
    s = setup.settings
    return {
        "ROBOFRAMEWORK_DATA_DIR": str(s.data_dir),
        "ROBOFRAMEWORK_JOURNAL_DIR": str(s.journal_dir),
        "ROBOFRAMEWORK_RESEARCH_SETTINGS": str(s.research_settings),
        "ROBOFRAMEWORK_MARKET_HOLIDAYS": str(s.holidays_file),
        "ROBOFRAMEWORK_ALLOCATION_TRIAL": "3",
        "ROBOFRAMEWORK_TARGETS_MODELS_DIR": str(tmp_path / "models"),
        "ROBOFRAMEWORK_ALLOCATION_START": "2026-10-01",
    }


def test_allocation_trial_adds_the_allocation_arguments(tmp_path: Path) -> None:
    """번호가 있으면 목표 명령에 운용 인자(번호, 운용 시도 기록 폴더, 모델 폴더, 굴리기 첫날)를 더하고, 없으면 더하지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#1371-3층-운용-정책강화학습으로-목표-만들기
    """
    setup = Setup(tmp_path)
    setup.at(_kst(DAY, 7, 30))
    assert not any(arg.startswith("--allocation") or arg in ("--models-dir", "--roll-start") for arg in setup.calls[0][0])

    (tmp_path / "second").mkdir()
    other = Setup(tmp_path / "second")
    environ = _allocated(tmp_path / "second", other)
    settings = TargetsServiceSettings.from_env(environ)
    assert settings.allocation is not None
    other.settings = settings
    other.loop = TargetsLoop(settings, other._run, other.stop, clock=lambda: other.now)
    other.at(_kst(DAY, 7, 30))
    args = other.calls[0][0]
    assert args[args.index("--allocation") + 1] == "3"
    assert args[args.index("--allocation-dir") + 1] == str(tmp_path / "second" / "allocations")
    assert args[args.index("--models-dir") + 1] == str(tmp_path / "second" / "models")
    assert args[args.index("--roll-start") + 1] == "2026-10-01"

    assert TargetsServiceSettings.from_env({**environ, "ROBOFRAMEWORK_ALLOCATION_TRIAL": " "}).allocation is None


@pytest.mark.parametrize("reason", ["no_policy", "no_inputs"])
def test_refused_allocation_is_not_replaced_by_the_fixed_rule(tmp_path: Path, reason: str) -> None:
    """운용 정책이 거부되면(종료 코드 4) 그날 failed로 남기고, 번호 없이 다시 부르지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#1371-3층-운용-정책강화학습으로-목표-만들기
    """
    setup = Setup(tmp_path)
    settings = TargetsServiceSettings.from_env(_allocated(tmp_path, setup))
    setup.settings = settings
    setup.loop = TargetsLoop(settings, setup._run, setup.stop, clock=lambda: setup.now)
    setup.result = CommandResult(4, json.dumps({"targets": None, "reason": reason, "message": "policy refused"}), "")
    setup.writes_file = False

    for minute in (30, 31, 45):
        setup.at(_kst(DAY, 7, minute))

    assert len(setup.calls) == 1 and "--allocation" in setup.calls[0][0]
    assert read_result(settings.targets_dir, DAY) == {"status": "failed", "detail": f"{reason}: policy refused"}
    assert not (settings.targets_dir / "2027-01-04.json").exists()


@pytest.mark.parametrize(
    ("change", "name"),
    [
        ({"ROBOFRAMEWORK_ALLOCATION_TRIAL": "three"}, "ROBOFRAMEWORK_ALLOCATION_TRIAL"),
        ({"ROBOFRAMEWORK_ALLOCATION_TRIAL": "0"}, "ROBOFRAMEWORK_ALLOCATION_TRIAL"),
        ({"ROBOFRAMEWORK_ALLOCATION_START": "October"}, "ROBOFRAMEWORK_ALLOCATION_START"),
        ({"ROBOFRAMEWORK_TARGETS_MODELS_DIR": ""}, "ROBOFRAMEWORK_TARGETS_MODELS_DIR"),
        ({"ROBOFRAMEWORK_ALLOCATION_DIR": "/no/such/folder"}, "ROBOFRAMEWORK_ALLOCATION_DIR"),
    ],
)
def test_bad_allocation_settings_stop_the_service_at_start(tmp_path: Path, change: dict[str, str], name: str) -> None:
    """번호·첫날이 틀리거나 폴더가 없으면 설정 오류이고 `run targets`가 2로 끝난다(07:30 전에 알게).

    @doc: knowledge/semantic/design/Deploy.md#1371-3층-운용-정책강화학습으로-목표-만들기
    """
    setup = Setup(tmp_path)
    environ = {**_allocated(tmp_path, setup), **change}
    with pytest.raises(ValueError, match=name):
        TargetsServiceSettings.from_env(environ)
    stop = threading.Event()
    stop.set()
    assert main(["run", "targets"], environ=environ, stop=stop) == 2

    (tmp_path / "allocations").rmdir()
    with pytest.raises(ValueError, match="ROBOFRAMEWORK_ALLOCATION_DIR"):
        TargetsServiceSettings.from_env(_allocated_without_folder(tmp_path, setup))


def _pinned(setup: Setup, attempt: int | str | None, run: object = None) -> None:
    setup.settings = dataclasses.replace(setup.settings, attempt=attempt)
    setup.loop = TargetsLoop(setup.settings, run or setup._run, setup.stop, clock=lambda: setup.now)  # type: ignore[arg-type]


def test_attempt_setting_is_passed_and_checked_at_start(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """번호를 주면 `--attempt`로 넘기고, 비면 앞과 같은 인자다. 틀린 번호는 띄울 때 2다. 시작 로그에 번호가 보인다.

    @doc: knowledge/semantic/design/Deploy.md#1373-1층-시도의-번호-굳히기
    """
    setup = Setup(tmp_path)
    s = setup.settings
    environ = {
        "ROBOFRAMEWORK_DATA_DIR": str(s.data_dir),
        "ROBOFRAMEWORK_JOURNAL_DIR": str(s.journal_dir),
        "ROBOFRAMEWORK_RESEARCH_SETTINGS": str(s.research_settings),
        "ROBOFRAMEWORK_MARKET_HOLIDAYS": str(s.holidays_file),
        "ROBOFRAMEWORK_HEARTBEAT_FILE": str(tmp_path / "heartbeat"),
    }
    assert TargetsServiceSettings.from_env({**environ, "ROBOFRAMEWORK_TARGETS_ATTEMPT": " "}) == s
    assert TargetsServiceSettings.from_env({**environ, "ROBOFRAMEWORK_TARGETS_ATTEMPT": "33"}).attempt == 33
    stop = threading.Event()
    stop.set()
    for wrong in ("top", "0", "-1", "3.0"):
        assert main(["run", "targets"], environ={**environ, "ROBOFRAMEWORK_TARGETS_ATTEMPT": wrong}, stop=stop) == 2
    caplog.set_level(logging.INFO)
    assert main(["run", "targets"], environ={**environ, "ROBOFRAMEWORK_TARGETS_ATTEMPT": "33"}, stop=stop) == 0
    assert "layer 1 attempt: 33 (fixed)" in caplog.text

    setup.at(_kst(DAY, 7, 30))
    assert "--attempt" not in setup.calls[0][0]
    _pinned(setup, 33)
    setup.at(_kst(NEXT, 7, 30))
    args = setup.calls[1][0]
    assert args[args.index("--attempt") + 1] == "33"


def test_targets_made_with_another_attempt_are_not_used(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    """명령이 됐다고 해도 목표 파일의 번호가 굳힌 것과 다르거나 없으면 failed다. 같으면 번호가 로그에 남고, 운용 정책이
    다른 시도로 배웠으면 경고한다.

    @doc: knowledge/semantic/design/Deploy.md#1373-1층-시도의-번호-굳히기
    """
    caplog.set_level(logging.INFO)
    written: dict[str, object] = {}

    def made(module: str, args: Sequence[str], timeout: float, interruptible: bool) -> CommandResult:
        name = args[args.index("--date") + 1]
        (tmp_path / "targets" / f"{name}.json").write_text(json.dumps(written))
        return CommandResult(0, "{}", "")

    setup = Setup(tmp_path)
    setup.settings = dataclasses.replace(
        setup.settings, allocation=AllocationSettings(trial=3, allocation_dir=tmp_path, models_dir=tmp_path))
    _pinned(setup, 33, made)
    results = []
    for day, content in (
        (DAY, {"attempt": 40}),
        (date(2027, 1, 5), {}),
        (date(2027, 1, 6), {"attempt": 33, "allocation": {"learned_on": {"attempt": 33}}}),
        (date(2027, 1, 7), {"attempt": 33, "allocation": {"learned_on": {"attempt": 12}}}),
    ):
        written.clear()
        written.update(content)
        caplog.clear()
        setup.at(_kst(day, 7, 30))
        result = read_result(setup.settings.targets_dir, day)
        assert result is not None
        results.append((result["status"], result.get("detail"), caplog.text))
    assert [status for status, _, _ in results] == ["failed", "failed", "done", "done"]
    assert results[0][1] == "굳힌 1층 시도 33번이 아니라 40번으로 만든 목표"
    assert "layer 1 attempt 33 (fixed by ROBOFRAMEWORK_TARGETS_ATTEMPT)" in results[2][2]
    assert "learned on" not in results[2][2]
    assert "learned on layer 1 attempt 12" in results[3][2]


def test_targets_already_made_with_another_attempt_are_told_at_start(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """띄울 때 오늘(한국 시각)의 목표가 이미 다른 번호로 만들어져 있으면 시작 로그에 경고 한 줄을 낸다. 같은 번호이거나,
    다른 날의 것이거나, 번호를 굳히지 않았으면 내지 않는다. 파일은 그대로다.

    @doc: knowledge/semantic/design/Deploy.md#1373-1층-시도의-번호-굳히기
    """
    s = Setup(tmp_path).settings
    monkeypatch.setattr("roboframework.services.cli._utc_now", lambda: _kst(DAY, 7).astimezone(UTC))
    environ = {
        "ROBOFRAMEWORK_DATA_DIR": str(s.data_dir),
        "ROBOFRAMEWORK_JOURNAL_DIR": str(s.journal_dir),
        "ROBOFRAMEWORK_RESEARCH_SETTINGS": str(s.research_settings),
        "ROBOFRAMEWORK_MARKET_HOLIDAYS": str(s.holidays_file),
        "ROBOFRAMEWORK_HEARTBEAT_FILE": str(tmp_path / "heartbeat"),
    }
    stop = threading.Event()
    stop.set()

    def warned(day: date, attempt: int, fixed: str) -> list[str]:
        path = s.targets_dir / f"{day}.json"
        text = json.dumps({"attempt": attempt})
        path.write_text(text)
        caplog.clear()
        assert main(["run", "targets"], environ={**environ, "ROBOFRAMEWORK_TARGETS_ATTEMPT": fixed}, stop=stop) == 0
        assert path.read_text() == text
        path.unlink()
        return [item.getMessage() for item in caplog.records if item.levelno == logging.WARNING]

    (line,) = warned(DAY, 40, "33")
    assert line.startswith("the targets of 2027-01-04 were already made with layer 1 attempt 40, not 33;")
    assert warned(DAY, 33, "33") == warned(DAY, 40, "") == warned(NEXT, 40, "33") == []


class RealTargets:
    """시도 기록과 목표 명령은 진짜이고 학습만 빼는 목표 서비스. 2026년 12월 말과 2027년 1월 초를 산다.

    @doc: knowledge/semantic/design/Deploy.md#1373-1층-시도의-번호-굳히기
    """

    def __init__(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        from roboframework.allocation import RateCostModel
        from roboframework.backtest import ResearchSettings
        from roboframework.experiments import ExperimentJournal, targets
        from roboframework.storage import IndexCloseStore

        zero = Decimal(0)
        self.setup = Setup(tmp_path, {"2026": {"holidays": ["2026-12-25"]}, "2027": {"holidays": ["2027-01-01"]}})
        self.research = ResearchSettings(
            cost_model=RateCostModel(buy_fee_rate=zero, sell_fee_rate=zero, sell_tax_rate=zero),
            initial_cash=Decimal(100_000_000), gap_days=35, comparison_days=40, holding_count=3, tranche_count=2,
            calibrated_architectures=(),
        )
        self.setup.settings.research_settings.write_text(self.research.to_json(), encoding="utf-8")
        self.journal = ExperimentJournal(self.setup.settings.journal_dir)
        days = [date(2026, 12, day) for day in (28, 29, 30, 31)] + [DAY]
        closes = {day: Decimal(2600) for day in days}
        IndexCloseStore(self.setup.settings.data_dir).update(Market.KR, "KOSPI", closes)
        parts = {"close_day": "2026-12-28", "target": {}, "tranches": [], "predictions": {}}
        monkeypatch.setattr(targets, "_run_process", lambda work: dict(parts))
        monkeypatch.setenv("ROBOFRAMEWORK_MARKET_HOLIDAYS", str(self.setup.settings.holidays_file))
        monkeypatch.delenv("ROBOFRAMEWORK_ALLOCATION_TRIAL", raising=False)

    def add(self, score: float | None, day: date = date(2026, 12, 20), *, research: object = None) -> int:
        """day에 돈, 성적이 score인 시도를 더한다. None이면 실패한 시도다."""
        from roboframework.experiments import Proposal
        from roboframework.features import PartChoice
        from roboframework.models import Experiment

        at = datetime(day.year, day.month, day.day, 3, tzinfo=UTC)
        experiment = Experiment(
            training_days=30 + self.journal.count(), validation_days=30,
            universe=PartChoice("top_trading_value", {"days": 5, "size": 20}),
            features=(PartChoice("momentum", {"days": 9, "skip_days": 1}),),
            target=PartChoice("forward_return", {"horizon_days": 5}),
            architecture=PartChoice("rank_linear_with_average", {"uses_market_trend": False}),
        )
        proposal = Proposal(experiment=experiment, reason="test", proposed_by="test")
        number = self.journal.begin(proposal, research or self.research, at)  # type: ignore[arg-type]
        result = None if score is None else {"comparison": {"adjusted_sharpe": score}, "folds": []}
        self.journal.finish(number, finished_at=at, seconds=1.0, result=result,
                            error="ValueError: x" if score is None else None)
        return number

    def morning(self, day: date, attempt: int | str | None) -> tuple[dict, dict | None]:
        """그 번호로 켜서 아침을 보내고, 결과와 목표 파일을 돌려준다."""
        from roboframework.experiments.cli import main as experiments

        def run(module: str, args: Sequence[str], timeout: float, interruptible: bool) -> CommandResult:
            out, err = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                code = experiments(list(args))
            return CommandResult(code, out.getvalue(), err.getvalue())

        _pinned(self.setup, attempt, run)
        self.setup.at(_kst(day, 7, 30))
        result = read_result(self.setup.settings.targets_dir, day)
        assert result is not None
        path = self.setup.settings.targets_dir / f"{day}.json"
        return result, json.loads(path.read_text()) if path.exists() else None


@pytest.mark.parametrize(
    ("score", "ran", "quarter"),
    [(0.9, date(2026, 12, 29), "2026Q4"), (0.1, date(2027, 1, 2), "2027Q1")],
    ids=["same_quarter", "first_of_the_new_quarter"],
)
def test_a_fixed_attempt_stays_when_the_ranking_changes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, score: float, ran: date, quarter: str
) -> None:
    """번호가 없으면 같은 분기에 더 나은 실험이 나오거나, 새 분기의 첫 실험이 (성적이 더 나빠도) 나오면 다음 아침부터
    그것을 쓴다. 번호를 주면 그 시도 그대로다(진짜 목표 명령).

    @doc: knowledge/semantic/design/Deploy.md#1373-1층-시도의-번호-굳히기
    """
    world = RealTargets(tmp_path, monkeypatch)
    first = world.add(0.5)
    assert world.morning(date(2026, 12, 29), None)[1]["attempt"] == first  # type: ignore[index]
    second = world.add(score, ran)
    _, moved = world.morning(DAY, None)
    assert moved is not None
    assert (moved["attempt"], moved["chosen_by"], moved["ranking_quarter"]) == (second, "ranking", quarter)
    result, kept = world.morning(NEXT, first)
    assert result["status"] == "done"
    assert kept is not None and (kept["attempt"], kept["chosen_by"]) == (first, "user")


@pytest.mark.parametrize("case", ["gone", "failed", "other_settings"])
def test_an_unusable_fixed_attempt_makes_no_targets(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, case: str
) -> None:
    """굳힌 시도가 지워졌거나, 성공하지 않았거나, 다른 연구 설정의 것이면 쓸 만한 다른 시도가 있어도 failed로 남는다.
    매매 서비스가 이것을 읽고 알린다(진짜 목표 명령).

    @doc: knowledge/semantic/design/Deploy.md#1373-1층-시도의-번호-굳히기
    """
    world = RealTargets(tmp_path, monkeypatch)
    world.add(0.9)
    number = {
        "gone": lambda: 77,
        "failed": lambda: world.add(None),
        "other_settings": lambda: world.add(0.5, research=dataclasses.replace(world.research, holding_count=4)),
    }[case]()
    result, document = world.morning(date(2026, 12, 29), number)
    assert result["status"] == "failed" and str(result["detail"]).startswith("no_attempt: ")
    assert str(number) in str(result["detail"])
    assert document is None


def _allocated_without_folder(tmp_path: Path, setup: Setup) -> dict[str, str]:
    s = setup.settings
    return {
        "ROBOFRAMEWORK_DATA_DIR": str(s.data_dir),
        "ROBOFRAMEWORK_JOURNAL_DIR": str(s.journal_dir),
        "ROBOFRAMEWORK_RESEARCH_SETTINGS": str(s.research_settings),
        "ROBOFRAMEWORK_MARKET_HOLIDAYS": str(s.holidays_file),
        "ROBOFRAMEWORK_ALLOCATION_TRIAL": "3",
        "ROBOFRAMEWORK_TARGETS_MODELS_DIR": str(tmp_path / "models"),
    }


# ---- 13.7.4 1층 "없음"과 모든 날로 다시 배우기 ----

CASH_FILE = {"attempt": None, "chosen_by": "none", "target": {"weights": [], "cash": "1"}}
NOT_CASH = "1층이 없는 현금 목표가 아니라 {}번으로 만든 목표"
BROKEN_CASH = "1층이 없다고 적혔는데 시도 번호나 종목이 남은 깨진 목표"


def _environ(tmp_path: Path, setup: Setup) -> dict[str, str]:
    s = setup.settings
    return {
        "ROBOFRAMEWORK_DATA_DIR": str(s.data_dir),
        "ROBOFRAMEWORK_JOURNAL_DIR": str(s.journal_dir),
        "ROBOFRAMEWORK_RESEARCH_SETTINGS": str(s.research_settings),
        "ROBOFRAMEWORK_MARKET_HOLIDAYS": str(s.holidays_file),
        "ROBOFRAMEWORK_HEARTBEAT_FILE": str(tmp_path / "heartbeat"),
    }


def _stopped() -> threading.Event:
    stop = threading.Event()
    stop.set()
    return stop


def _made(setup: Setup, content: dict[str, object], day: date) -> tuple[list[str], dict]:
    """content를 쓰는 가짜 명령으로 그날의 아침을 보내고 (인자, 결과)를 준다."""
    calls: list[list[str]] = []

    def run(module: str, args: Sequence[str], timeout: float, interruptible: bool) -> CommandResult:
        calls.append(list(args))
        (setup.settings.targets_dir / f"{day}.json").write_text(json.dumps(content))
        return CommandResult(0, "{}", "")

    setup.loop = TargetsLoop(setup.settings, run, setup.stop, clock=lambda: setup.now)
    setup.at(_kst(day, 7, 30))
    result = read_result(setup.settings.targets_dir, day)
    assert result is not None
    return calls[0], result


def test_no_layer1_asks_for_cash_without_the_allocation(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    """`none`이면 `--attempt none`을 넘기고 운용 번호는 넘기지 않는다. 그 설정이 틀려도 막지 않는다. 다른 글은 2다.

    @doc: knowledge/semantic/design/Deploy.md#1374-1층-없음과-모든-날로-다시-배우기
    """
    from roboframework.experiments import targets as experiment_targets

    assert NO_LAYER1 == experiment_targets.NO_LAYER1
    setup = Setup(tmp_path)
    environ = {**_environ(tmp_path, setup), "ROBOFRAMEWORK_ALLOCATION_TRIAL": "3"}  # 모델 폴더가 없다
    setup.settings = TargetsServiceSettings.from_env({**environ, "ROBOFRAMEWORK_TARGETS_ATTEMPT": " none "})
    assert setup.settings.attempt == NO_LAYER1 and setup.settings.allocation is None
    args, result = _made(setup, CASH_FILE, DAY)
    assert args[args.index("--attempt") + 1] == "none" and "--allocation" not in args
    assert result["status"] == "done"

    caplog.set_level(logging.INFO)
    del environ["ROBOFRAMEWORK_ALLOCATION_TRIAL"]
    assert main(["run", "targets"], environ={**environ, "ROBOFRAMEWORK_TARGETS_ATTEMPT": "none"}, stop=_stopped()) == 0
    assert "layer 1 attempt: none (only cash" in caplog.text
    for wrong in ("None", "no", "없음", "none 33"):
        assert main(["run", "targets"], environ={**environ, "ROBOFRAMEWORK_TARGETS_ATTEMPT": wrong}, stop=_stopped()) == 2


@pytest.mark.parametrize(("content", "detail"), [
    ({"attempt": 33, "chosen_by": "user"}, NOT_CASH.format(33)),
    ({}, NOT_CASH.format(None)),
    ({"chosen_by": "none"}, BROKEN_CASH),  # 번호의 칸이 없는 깨진 파일
    ({"attempt": None, "chosen_by": "user"}, NOT_CASH.format(None)),  # 번호를 잃은 파일
    ({"attempt": "33", "chosen_by": "none"}, BROKEN_CASH),
    ({**CASH_FILE, "target": {"weights": [{"symbol": "005930"}], "cash": "0"}}, BROKEN_CASH),
    ({**CASH_FILE, "allocation": {"trial": 3}}, BROKEN_CASH),
])
def test_only_a_true_cash_file_passes_as_no_layer1(tmp_path: Path, content: dict[str, object], detail: str) -> None:
    """`none`인데 다른 1층으로 만들었거나 번호를 잃은 깨진 파일이면 failed다.

    @doc: knowledge/semantic/design/Deploy.md#1374-1층-없음과-모든-날로-다시-배우기
    """
    setup = Setup(tmp_path)
    setup.settings = dataclasses.replace(setup.settings, attempt=NO_LAYER1)
    _, result = _made(setup, content, DAY)
    assert result == {"status": "failed", "detail": detail}


@pytest.mark.parametrize("content", [
    CASH_FILE,
    {**CASH_FILE, "attempt": 33},  # 번호가 있어도 chosen_by가 "없음"이면 현금 목표다
    {"chosen_by": "none"},
])
@pytest.mark.parametrize(("attempt", "wanted"), [(None, "순위 1위가"), (33, "굳힌 1층 시도 33번이")])
def test_cash_that_was_not_chosen_fails(
    tmp_path: Path, content: dict[str, object], attempt: int | None, wanted: str
) -> None:
    """현금을 고르지 않은 서비스가 현금 목표를 만나면 failed다. done이면 매매 서비스가 보유를 모두 판다.

    @doc: knowledge/semantic/design/Deploy.md#1374-1층-없음과-모든-날로-다시-배우기
    """
    setup = Setup(tmp_path)
    setup.settings = dataclasses.replace(setup.settings, attempt=attempt)
    _, result = _made(setup, content, DAY)
    assert result == {"status": "failed", "detail": f"{wanted} 아니라 1층이 없는 현금 목표"}


def test_files_already_made_another_way_are_told(tmp_path: Path) -> None:
    """`none`과 번호, 모든 날로 배우기가 그날의 파일과 다르면 띄울 때 알린다. 맞으면 알리지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#1374-1층-없음과-모든-날로-다시-배우기
    """
    base = Setup(tmp_path).settings
    full = FullHistorySettings(confirmation_dir=tmp_path, holdout_dir=tmp_path)

    def told(content: dict[str, object], **changes: object) -> str | None:
        (base.targets_dir / f"{DAY}.json").write_text(json.dumps(content))
        return made_with_another(dataclasses.replace(base, **changes), _kst(DAY, 7))  # type: ignore[arg-type]

    assert told(CASH_FILE, attempt=NO_LAYER1) is None
    assert "attempt none (only cash), not the top of the ranking" in str(told(CASH_FILE))
    assert told({"attempt": 40, "chosen_by": "ranking"}) is None and told({}) is None
    assert "layer 1 attempt 33, not none" in str(told({"attempt": 33}, attempt=NO_LAYER1))
    assert "attempt none (only cash), not 33" in str(told(CASH_FILE, attempt=33))
    assert "without the full history" in str(told({"attempt": 33}, attempt=33, full_history=full))
    assert told({"attempt": 33, "full_history": {"used": "tested"}}, attempt=33, full_history=full) is None
    assert "with the full history, but" in str(told({"attempt": 33, "full_history": {"used": "full"}}, attempt=33))
    assert "/auto off" in str(told(CASH_FILE)) and "13.7.4" in str(told(CASH_FILE, attempt=33))


def test_the_real_command_makes_the_cash_targets(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """진짜 목표 명령: 쓸 만한 시도가 있어도 `none`이면 현금만 든 목표이고, 서비스가 됐다고 적는다.

    @doc: knowledge/semantic/design/Deploy.md#1374-1층-없음과-모든-날로-다시-배우기
    """
    world = RealTargets(tmp_path, monkeypatch)
    world.add(0.9)
    result, document = world.morning(date(2026, 12, 29), NO_LAYER1)
    assert result["status"] == "done" and document is not None
    assert document["target"] == {"weights": [], "cash": "1"} and used_attempt(document).is_cash


def test_full_history_is_passed_only_when_on(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    """켜면 `--full-history`와 두 장부의 폴더를 넘긴다. 번호가 없거나 `none`, 폴더가 없음, 다른 값이면 띄울 때 2다. 끄면
    폴더의 값이 있어도 앞과 같은 설정이다.

    @doc: knowledge/semantic/design/Deploy.md#1374-1층-없음과-모든-날로-다시-배우기
    """
    setup = Setup(tmp_path)
    ledgers = {}
    for name in ("CONFIRMATION", "HOLDOUT"):
        (tmp_path / name).mkdir()
        ledgers[f"ROBOFRAMEWORK_{name}_DIR"] = str(tmp_path / name)
    plain = _environ(tmp_path, setup)
    for off in ({}, {FULL_HISTORY_ENV: ""}, {FULL_HISTORY_ENV: "off"}):
        assert TargetsServiceSettings.from_env({**plain, **ledgers, **off}) == setup.settings
    on = {**plain, **ledgers, FULL_HISTORY_ENV: "on", "ROBOFRAMEWORK_TARGETS_ATTEMPT": "33"}
    for wrong in ({"ROBOFRAMEWORK_TARGETS_ATTEMPT": ""}, {"ROBOFRAMEWORK_TARGETS_ATTEMPT": "none"},
                  {FULL_HISTORY_ENV: "yes"}, {"ROBOFRAMEWORK_HOLDOUT_DIR": ""},
                  {"ROBOFRAMEWORK_CONFIRMATION_DIR": str(tmp_path / "none")}):
        assert main(["run", "targets"], environ={**on, **wrong}, stop=_stopped()) == 2

    setup.settings = TargetsServiceSettings.from_env(on)
    args, result = _made(setup, {"attempt": 33, "full_history": {"used": "tested", "problem": "OSError: /a/b"}}, DAY)
    assert args[args.index("--full-history"):] == [
        "--full-history", "--confirmation-dir", str(tmp_path / "CONFIRMATION"), "--holdout-dir", str(tmp_path / "HOLDOUT")]
    assert result["status"] == "done" and "돌아갔다" in caplog.text and "OSError: /a/b" in caplog.text
    _, result = _made(setup, {"attempt": 33}, NEXT)
    assert result == {"status": "failed", "detail": "모든 날로 다시 배우지 않은 모델로 만든 목표"}
    setup.settings = dataclasses.replace(setup.settings, full_history=None)
    _, result = _made(setup, {"attempt": 33, "full_history": {"used": "tested"}}, date(2027, 1, 6))
    assert result == {"status": "failed", "detail": "모든 날로 다시 배우기를 껐는데 그 길로 만든 목표"}


# ---- 13.7.5 가리키는 파일로 목표 만들기 ----

DEPLOYED = {"attempt": 33, "chosen_by": "policy",
            "allocation": {"trial": 3, "source": "deployed", "deployed": {"month": "2027-01"}}}
BY_TRIAL = {"attempt": 33, "chosen_by": "user", "allocation": {"trial": 3}}


def _live(folder: Path, content: str | None = None) -> Path:
    folder.mkdir()
    (folder / "current.json").write_text(content or json.dumps({"prediction": {"attempt": 33}, "month": "2027-01"}))
    return folder


def test_the_policy_pointer_replaces_the_numbers(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    """켜면 `--policy-pointer`와 두 폴더만 넘기고 번호와 첫날은 넘기지 않는다. 번호와 함께 있거나 가리키는 파일을 읽을 수
    없으면 띄울 때 2다. `none`은 이긴다. 끄면 앞과 같은 인자다.

    @doc: knowledge/semantic/design/Deploy.md#1375-가리키는-파일로-목표-만들기켤-때만
    """
    setup = Setup(tmp_path)
    numbers = _allocated(tmp_path, setup)
    live = _live(tmp_path / "live")
    on = {**_environ(tmp_path, setup), "ROBOFRAMEWORK_TARGETS_MODELS_DIR": str(tmp_path / "models"),
          POLICY_POINTER_ENV: str(live)}
    before = TargetsServiceSettings.from_env(numbers)
    assert before == TargetsServiceSettings.from_env({**numbers, POLICY_POINTER_ENV: ""})
    assert before.allocation is not None and before.allocation.args() == [
        "--allocation", "3", "--allocation-dir", str(tmp_path / "allocations"), "--models-dir", str(tmp_path / "models"),
        "--roll-start", "2026-10-01"]

    caplog.set_level(logging.INFO)
    assert main(["run", "targets"], environ=on, stop=_stopped()) == 0
    assert "the policy pointer (attempt 33, policy of 2027-01)" in caplog.text and "ranking" not in caplog.text
    (tmp_path / "empty").mkdir()
    for name, value in {
        "ROBOFRAMEWORK_ALLOCATION_TRIAL": "3", "ROBOFRAMEWORK_ALLOCATION_START": "2026-10-01",
        "ROBOFRAMEWORK_TARGETS_ATTEMPT": "33", "ROBOFRAMEWORK_TARGETS_MODELS_DIR": "",
        "ROBOFRAMEWORK_ALLOCATION_DIR": str(tmp_path / "gone"), POLICY_POINTER_ENV: str(tmp_path / "empty"),
    }.items():
        caplog.clear()
        assert main(["run", "targets"], environ={**on, name: value}, stop=_stopped()) == 2 and name in caplog.text
        assert "compose.trading.policy-pointer.yaml" not in caplog.text
    caplog.clear()
    assert main(["run", "targets"], environ={**on, POLICY_POINTER_ENV: "/host/live"}, stop=_stopped()) == 2
    assert "compose.trading.policy-pointer.yaml" in caplog.text
    # 목표 명령은 빈칸만 든 값도 있는 것으로 보고 거절한다.
    assert main(["run", "targets"], environ={**on, "ROBOFRAMEWORK_ALLOCATION_TRIAL": " "}, stop=_stopped()) == 2
    cash = TargetsServiceSettings.from_env({**on, "ROBOFRAMEWORK_TARGETS_ATTEMPT": "none", POLICY_POINTER_ENV: "/gone"})
    assert cash.attempt == NO_LAYER1 and cash.allocation is None
    for broken in ("[broken", "[" * 100_000, '{"prediction": {"attempt": 33}, "month": "2027-13"}'):
        caplog.clear()
        (live / "current.json").write_text(broken)
        assert main(["run", "targets"], environ=on, stop=_stopped()) == 0 and "(unreadable)" in caplog.text

    ledgers = {FULL_HISTORY_ENV: "on", "ROBOFRAMEWORK_CONFIRMATION_DIR": str(tmp_path / "empty"),
               "ROBOFRAMEWORK_HOLDOUT_DIR": str(tmp_path / "empty")}
    setup.settings = TargetsServiceSettings.from_env({**on, **ledgers})
    args, result = _made(setup, {**DEPLOYED, "full_history": {"used": "full"}}, DAY)
    assert args[args.index("--policy-pointer"):] == [
        "--policy-pointer", str(live), "--allocation-dir", str(tmp_path / "allocations"),
        "--models-dir", str(tmp_path / "models"), "--full-history",
        "--confirmation-dir", str(tmp_path / "empty"), "--holdout-dir", str(tmp_path / "empty")]
    assert not {"--attempt", "--allocation", "--roll-start"} & set(args) and result["status"] == "done"
    assert "layer 1 attempt 33 (the policy pointer, policy of 2027-01)" in caplog.text


def test_a_refused_retrained_policy_is_marked(tmp_path: Path) -> None:
    """가리키는 파일로 만들 때의 `no_policy`에만 까닭의 이름이 결과 파일에 따로 남는다.

    @doc: knowledge/semantic/design/Deploy.md#1484-아침의-거부-알림
    """
    setup = Setup(tmp_path)
    _allocated(tmp_path, setup)
    live = _live(tmp_path / "live")
    setup.settings = TargetsServiceSettings.from_env({
        **_environ(tmp_path, setup), "ROBOFRAMEWORK_TARGETS_MODELS_DIR": str(tmp_path / "models"),
        POLICY_POINTER_ENV: str(live)})
    for reason, extra in (("no_policy", {"reason": "no_policy"}), ("no_attempt", {})):
        setup.loop = TargetsLoop(setup.settings, setup._run, setup.stop, clock=lambda: setup.now)
        setup.result = CommandResult(4, json.dumps({"targets": None, "reason": reason, "message": "x"}), "")
        setup.writes_file = False
        setup.at(_kst(DAY, 7, 30))
        assert read_result(setup.settings.targets_dir, DAY) == {"status": "failed", "detail": f"{reason}: x", **extra}
        (setup.settings.targets_dir / "service" / f"{DAY}.json").unlink()


@pytest.mark.parametrize(("is_on", "content", "changes", "detail"), [
    (True, DEPLOYED, {}, None),
    (True, BY_TRIAL, {}, "가리키는 파일의 정책으로 만들지 않은 목표"),
    (True, {"attempt": 33, "chosen_by": "ranking"}, {}, "가리키는 파일의 정책으로 만들지 않은 목표"),
    (True, CASH_FILE, {}, "가리키는 파일의 1층이 아니라 1층이 없는 현금 목표"),
    (True, {**DEPLOYED, "full_history": {"used": "full"}}, {}, "모든 날로 다시 배우기를 껐는데 그 길로 만든 목표"),
    (True, DEPLOYED, {"full": True}, "모든 날로 다시 배우지 않은 모델로 만든 목표"),
    (False, BY_TRIAL, {"trial": 3}, None),
    (False, BY_TRIAL, {}, "운용 시도를 쓰지 않는데 운용 시도로 만든 목표"),
    (False, BY_TRIAL, {"attempt": 33}, "운용 시도를 쓰지 않는데 운용 시도로 만든 목표"),
    (False, {"attempt": 33, "allocation": None}, {"attempt": 33}, None),
    (False, DEPLOYED, {"trial": 3}, "가리키는 파일을 껐는데 그 정책으로 만든 목표"),
    (False, DEPLOYED, {}, "가리키는 파일을 껐는데 그 정책으로 만든 목표"),
    (False, DEPLOYED, {"attempt": 33}, "가리키는 파일을 껐는데 그 정책으로 만든 목표"),
    (False, DEPLOYED, {"attempt": NO_LAYER1}, NOT_CASH.format(33)),
])
def test_only_targets_of_the_chosen_policy_pass(
    tmp_path: Path, is_on: bool, content: dict[str, object], changes: dict[str, object], detail: str | None
) -> None:
    """켰을 때는 가리키는 파일의 정책으로 만든 목표만, 껐을 때는 그것이 아닌 목표만 done이다. 띄울 때의 경고도 같다.

    @doc: knowledge/semantic/design/Deploy.md#1375-가리키는-파일로-목표-만들기켤-때만
    """
    setup = Setup(tmp_path)
    allocation = AllocationSettings(allocation_dir=tmp_path, models_dir=tmp_path, pointer=tmp_path) if is_on else None
    if "trial" in changes:
        allocation = AllocationSettings(allocation_dir=tmp_path, models_dir=tmp_path, trial=3)
    full = FullHistorySettings(confirmation_dir=tmp_path, holdout_dir=tmp_path) if changes.get("full") else None
    setup.settings = dataclasses.replace(
        setup.settings, allocation=allocation, full_history=full, attempt=changes.get("attempt"))  # type: ignore[arg-type]
    _, result = _made(setup, content, DAY)
    assert result.get("detail") == detail and result["status"] == ("done" if detail is None else "failed")
    assert (made_with_another(setup.settings, _kst(DAY, 7)) is None) is (detail is None)


class PointedTargets(RealTargets):
    """같은 1층과 같은 운용 시도를 번호로도, 가리키는 파일로도 쓸 수 있는 진짜 목표 명령. 배우기와 예측만 가짜다.

    @doc: knowledge/semantic/design/Deploy.md#1375-가리키는-파일로-목표-만들기켤-때만
    """

    def __init__(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        from roboframework.experiments import ExperimentJournal, Proposal, targets
        from roboframework.experiments.allocation import AllocationSetting, AllocationTrial
        from roboframework.experiments.live_allocation import policy_fingerprint
        from roboframework.experiments.policy_test import PolicyTestRequest
        from roboframework.experiments.portfolio_choice import PortfolioChoice
        from roboframework.models.allocation_policy import POLICY_FILE, WEIGHTS_FILE

        super().__init__(tmp_path, monkeypatch)
        attempt = self.journal.begin(self._proposal(), self.research, datetime(2026, 12, 20, tzinfo=UTC))
        split = {"split": {"holdout_end": "2026-09-30"}, "comparison": {"adjusted_sharpe": 0.5}, "folds": []}
        self.journal.finish(attempt, finished_at=datetime(2026, 12, 21, tzinfo=UTC), seconds=1.0, result=split, error=None)
        experiment_id = self.journal.read(attempt).experiment_id
        setting = AllocationSetting(rule="grpo", portfolios={"top": PortfolioChoice(strategy="market_wide")})
        allocations = ExperimentJournal(tmp_path / "allocations")
        trial = allocations.begin(
            Proposal(experiment=AllocationTrial(number=attempt, experiment_id=experiment_id, setting=setting),
                     reason="test", proposed_by="test"), self.research, datetime(2026, 12, 22, tzinfo=UTC))
        allocations.finish(trial, finished_at=datetime(2026, 12, 23, tzinfo=UTC), seconds=1.0,
                           result={**split, "allocation": {"folds": [{"number": 1}]}}, error=None)
        old = targets.fold_folder(allocations.finished_folder(trial), 1) / targets.POLICY_FOLDER
        self.live = tmp_path / "live"
        new = self.live / "policies" / "base" / "seeds" / "0" / "policy"
        for place, text in ((old, b"old"), (new, b"new")):
            place.mkdir(parents=True)
            for name in (POLICY_FILE, WEIGHTS_FILE):
                (place / name).write_bytes(text)
        prediction = {"attempt": attempt, "experiment_id": experiment_id}
        test_id = PolicyTestRequest(setting=setting, seed_count=1).id(experiment_id, self.research.id)
        (self.live / "policies" / "base" / "deploy.json").write_text(json.dumps({
            "format": "roboframework.deploy-policy", "format_version": 1, "setting": setting.to_document(),
            "policy": "seeds/0/policy", "seeds": [0], "training": {"end": "2026-12-24"},
            "based_on": {"test_id": test_id, "early_passed": True, "late_passed": True},
            "source": {"allocation_trial": trial, "prediction": prediction, "settings_id": self.research.id},
        }))
        (self.live / "current.json").write_text(json.dumps({
            "format": "roboframework.policy-pointer", "format_version": 1, "account": "paper", "policy": "base",
            "prediction": {**prediction, "settings_id": self.research.id, "roll_start": "2026-10-01"},
            "fingerprint": policy_fingerprint(dict.fromkeys((POLICY_FILE, WEIGHTS_FILE), b"new")), "test_id": test_id,
            "setting_id": setting.id, "training_end": "2026-12-24", "month": "2026-12",
            "changed_at": "2026-12-26T18:10:00+09:00",
        }))

        def make(work: object) -> dict:
            parts = {"close_day": "2026-12-31", "target": {}, "tranches": [], "predictions": {}}
            start = work.keywords.get("roll_start")  # type: ignore[attr-defined]
            if start is None:
                return parts
            return {**parts, "allocation": {"weights": {"top": "1"}, "cash": "0", "roll_start": start.isoformat()}}

        monkeypatch.setattr(targets, "_run_process", make)
        base = self.setup.settings
        folders = {"allocation_dir": tmp_path / "allocations", "models_dir": tmp_path / "data"}
        self.settings = {
            "pointer": dataclasses.replace(base, allocation=AllocationSettings(pointer=self.live, **folders)),
            "trial": dataclasses.replace(base, attempt=attempt, allocation=AllocationSettings(trial=trial, **folders)),
            "plain": dataclasses.replace(base, attempt=attempt),
        }
        self.trial, self.calls = trial, 0

    @staticmethod
    def _proposal() -> object:
        from roboframework.experiments import Proposal
        from roboframework.features import PartChoice
        from roboframework.models import Experiment

        return Proposal(reason="test", proposed_by="test", experiment=Experiment(
            training_days=30, validation_days=30, universe=PartChoice("top_trading_value", {"days": 5, "size": 20}),
            features=(PartChoice("momentum", {"days": 9, "skip_days": 1}),),
            target=PartChoice("forward_return", {"horizon_days": 5}),
            architecture=PartChoice("rank_linear_with_average", {"uses_market_trend": False})))

    def command(self, args: Sequence[str]) -> CommandResult:
        from roboframework.experiments.cli import main as experiments

        self.calls += 1
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = experiments(list(args))
        return CommandResult(code, out.getvalue(), err.getvalue())

    def service(self, how: str, world: "World") -> TargetsLoop:
        """그 설정으로 다시 띄운 목표 서비스."""
        def run(module: str, args: Sequence[str], timeout: float, interruptible: bool) -> CommandResult:
            return self.command(args)

        return TargetsLoop(self.settings[how], run, world.stop, clock=lambda: world.now)

    def method(self, how: str) -> str:
        text = f"다시 배운 강화학습 정책(2026-12의 것, 운용 시도 {self.trial}번의 설정)으로"
        return {"pointer": text, "trial": f"강화학습 운용 시도 {self.trial}번으로"}.get(how, "1층 예측과 고정 규칙으로")


@pytest.mark.parametrize("cut", ["before", "done", "file_left"])
@pytest.mark.parametrize(("old", "new"), [
    ("trial", "pointer"), ("plain", "pointer"), ("pointer", "trial"), ("pointer", "plain"),
    ("trial", "plain"), ("plain", "trial")])
def test_a_day_of_the_change_makes_targets_and_orders_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, old: str, new: str, cut: str
) -> None:
    """번호와 가리키는 파일을 바꾸는 날, 진짜 목표 명령과 매매 서비스로. 07:30 전이면 새 것으로, 만든 뒤면 앞의 것으로 한 번만
    주문한다. 앞의 것이 파일만 남기고 끊겼으면 그날은 주문하지 않는다. 다음 거래일은 새 것이다.

    @doc: knowledge/semantic/design/Deploy.md#1375-가리키는-파일로-목표-만들기켤-때만
    """
    from tests.unit.roboframework.services.test_trading_service import World

    real = PointedTargets(tmp_path, monkeypatch)
    (tmp_path / "trading").mkdir()
    holidays = json.loads(real.setup.settings.holidays_file.read_text())
    world = World(tmp_path / "trading", approval_days=9, holidays=holidays)
    world.settings = dataclasses.replace(world.settings, targets_dir=real.setup.settings.targets_dir)
    world.loop = TradingLoop(world.settings, world.commands, world.stop, clock=lambda: world.now, background=lambda w: w())

    def day(which: date, expected: str | None) -> None:
        orders = world.commands.names().count("run")
        for hour, minute in ((8, 0), (8, 30)):
            world.at(_kst(which, hour, minute))
        asked = [item for item in world.outbox() if item.get("request_id") == f"trade-{which}"]
        assert len(asked) == (expected is not None)
        if expected is not None:
            assert f"목표: {real.method(expected)} 정했다" in asked[0]["text"]
            world.answer("approved", day=which)
        for minute in (1, 2, 30):
            world.at(_kst(which, 9, minute))
        assert world.commands.names().count("run") - orders == (expected is not None)

    world.targets = real.service(old, world)
    if cut == "done":
        world.at(_kst(DAY, 7, 30))
    elif cut == "file_left":
        world.now = _kst(DAY, 7, 30)
        world.targets.tick()
        result_path(real.setup.settings.targets_dir, DAY).unlink()
    world.targets = real.service(new, world)
    warned = made_with_another(real.settings[new], _kst(DAY, 7, 31))
    # 번호 없이 만든 파일은 띄울 때 알리지 않는다(앞과 같음). 남은 파일은 목표 명령이 거절한다.
    assert (warned is None) is (cut == "before" or (old, new) == ("plain", "trial"))
    world.at(_kst(DAY, 7, 32))
    day(DAY, {"before": new, "done": old, "file_left": None}[cut])
    assert real.calls == {"before": 1, "done": 1, "file_left": 2}[cut]
    if cut == "file_left":
        assert any("만들지 못해 오늘은 주문하지 않는다" in text for text in world.texts())

    world.at(_kst(NEXT, 7, 30))
    day(NEXT, new)


def test_a_waiting_day_goes_on_with_the_new_setting(tmp_path: Path) -> None:
    """종가를 기다리는 동안 바꿔 띄우면 새 자료가 온 뒤 새 설정으로 한 번 만든다.

    @doc: knowledge/semantic/design/Deploy.md#1375-가리키는-파일로-목표-만들기켤-때만
    """
    setup = _refused_at_7_30(tmp_path)
    setup.settings = dataclasses.replace(setup.settings, allocation=AllocationSettings(
        allocation_dir=tmp_path, models_dir=tmp_path, pointer=tmp_path))
    (setup.settings.targets_dir / f"{DAY}.json").unlink(missing_ok=True)
    _close(setup, date(2027, 1, 1))
    args, result = _made(setup, DEPLOYED, DAY)
    assert "--policy-pointer" in args and result["status"] == "done"


def test_a_pointer_that_cannot_be_used_is_not_replaced(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """정책 파일이 바뀌었으면 진짜 명령이 no_policy로 거부하고 그날은 failed다. 운용 시도의 정책으로 가지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#1375-가리키는-파일로-목표-만들기켤-때만
    """
    from tests.unit.roboframework.services.test_trading_service import World

    real = PointedTargets(tmp_path, monkeypatch)
    next(real.live.glob("policies/base/seeds/0/policy/*")).write_bytes(b"other")
    (tmp_path / "trading").mkdir()
    world = World(tmp_path / "trading")
    world.now = _kst(DAY, 7, 30)
    real.service("pointer", world).tick()
    result = read_result(real.setup.settings.targets_dir, DAY)
    assert result is not None and result["status"] == "failed" and str(result["detail"]).startswith("no_policy: ")
    assert real.calls == 1 and not (real.setup.settings.targets_dir / f"{DAY}.json").exists()


# ---- 13.7.2 묵은 종가로 거부된 날 다시 만들기 ----

STALE = CommandResult(
    5,
    json.dumps({"targets": None, "reason": "stale_calendar", "message": "2026-12-31 종가가 없음"}),
    "",
)


def _named(setup: Setup, account: str | None) -> None:
    setup.settings = dataclasses.replace(setup.settings, account=account)
    setup.loop = TargetsLoop(setup.settings, setup._run, setup.stop, clock=lambda: setup.now)


@pytest.mark.parametrize("value", ["", " ", "paper", " live ", "real", "PAPER"])
def test_the_account_is_named_like_the_order_command(tmp_path: Path, value: str, caplog: pytest.LogCaptureFixture) -> None:
    """계좌의 이름을 주문 명령과 똑같이 읽고, 두 이름이 아니면 띄울 때 2다. 정한 때만 시작 로그에 보인다.

    @doc: knowledge/semantic/design/Deploy.md#1376-정한-계좌의-목표만-쓰기켤-때만
    """
    from roboframework.trading.accounts import ACCOUNT_ENV as ORDER_ENV
    from roboframework.trading.accounts import named_account

    assert ACCOUNT_ENV == ORDER_ENV
    environ = _environ(tmp_path, Setup(tmp_path)) | {ACCOUNT_ENV: value}
    if value.strip() == "live":  # 실전만의 자리가 더 있어야 뜬다(test_live_start가 하나씩 본다)
        with pytest.raises(ValueError, match="live account|is required"):
            TargetsServiceSettings.from_env(environ)
        assert main(["run", "targets"], environ=environ, stop=_stopped()) == 2
        return
    caplog.set_level(logging.INFO)
    try:
        named = named_account(environ)
    except ValueError:
        with pytest.raises(ValueError, match=ACCOUNT_ENV):
            chosen_account(environ)
        assert main(["run", "targets"], environ=environ, stop=_stopped()) == 2
        return
    assert TargetsServiceSettings.from_env(environ).account == (None if named is None else named.value)
    assert main(["run", "targets"], environ=environ, stop=_stopped()) == 0
    assert ("for the account" in caplog.text) is (named is not None)


@pytest.mark.parametrize("account", [None, "paper", "live"])
def test_every_result_names_the_account(tmp_path: Path, account: str | None) -> None:
    """정한 이름을 명령에 넘기고 기다림, 끝내 실패, 출력 없는 실패, 성공의 결과에 모두 적는다. 정하지 않으면 인자도 칸도 없다.

    @doc: knowledge/semantic/design/Deploy.md#1376-정한-계좌의-목표만-쓰기켤-때만
    """
    named = {} if account is None else {"account": account}
    setup = Setup(tmp_path)
    _named(setup, account)
    _close(setup, date(2026, 12, 30))
    setup.result, setup.writes_file = STALE, False
    setup.at(_kst(DAY, 7, 30))
    waiting = _raw(setup)
    setup.at(_kst(DAY, 9, 30))
    failed = _raw(setup)
    result_path(setup.settings.targets_dir, DAY).unlink()
    setup.result = CommandResult(2, "", "error: wrong\n")
    setup.at(_kst(DAY, 9, 31))
    silent = _raw(setup)
    args, _ = _made(setup, dict(named), NEXT)
    assert ("--account" in args) is (account is not None)
    assert args[-2:] == ["--account", account] if account else args[-2] == "--targets-dir"
    done = json.loads(result_path(setup.settings.targets_dir, NEXT).read_text())
    assert [record["status"] for record in (waiting, failed, silent, done)] == ["waiting", "failed", "failed", "done"]
    for record in (waiting, failed, silent, done):
        assert {key: record[key] for key in record if key == "account"} == named
    assert set(failed) - {"account"} == set(silent) - {"account"} == {"day", "at", "status", "detail"}
    assert set(done) - {"account"} == {"day", "at", "status", "file"}


@pytest.mark.parametrize(("account", "found", "is_mine"), [
    *((account, found, is_mine) for account in (None, "paper") for found, is_mine in (
        ({}, True), ({"account": "paper"}, True), ({"account": "live"}, False), ({"account": None}, False),
        ({"account": ["paper"]}, False), ({"account": "x" * 5000}, False))),
    ("live", {}, False), ("live", {"account": "paper"}, False), ("live", {"account": None}, False),
    ("live", {"account": "live"}, True),
])
def test_only_the_targets_of_the_account_pass(
    tmp_path: Path, account: str | None, found: dict[str, object], is_mine: bool
) -> None:
    """모의는 이름이 없는 옛 목표를 받고 실전의 것을 거절하며, 실전은 이름이 없는 것도 거절한다. 띄울 때도 알린다.

    @doc: knowledge/semantic/design/Deploy.md#1376-정한-계좌의-목표만-쓰기켤-때만
    """
    setup = Setup(tmp_path)
    _named(setup, account)
    _made(setup, found, DAY)
    record = _raw(setup)
    assert record["status"] == ("done" if is_mine else "failed")
    if not is_mine:
        assert "정한 계좌는" in record["detail"] and len(record["detail"]) < 100
    assert (made_with_another(setup.settings, _kst(DAY, 8)) is None) is is_mine
    # 결과 파일도 같은 규칙이다. 되돌리기 버튼의 까닭(no_policy)도 다른 계좌의 것이면 넘기지 않는다.
    for status in ({"status": "done", "file": "x.json"}, {"status": "waiting"}, {"status": "failed", "reason": "no_policy"}):
        result_path(setup.settings.targets_dir, DAY).write_text(json.dumps({"day": DAY.isoformat(), **status, **found}))
        read = read_result(setup.settings.targets_dir, DAY, account)
        assert read is not None
        if is_mine:
            assert read["status"] == status["status"]
        else:
            assert set(read) == {"status", "detail"} and read["status"] == "failed" and "결과 파일이" in read["detail"]


@pytest.mark.parametrize("source", ["soft_pilot", "deployed", None])
def test_the_target_service_knows_the_soft_live_pointer(tmp_path: Path, source: str | None) -> None:
    """완화 포인터에는 같은 출처의 실전 목표를 받는다.

    @doc: knowledge/semantic/design/Deploy.md#1376-정한-계좌의-목표만-쓰기켤-때만
    """
    setup = Setup(tmp_path)
    live = LiveTargetsSettings(
        pointer=tmp_path, allocation_dir=tmp_path, models_dir=tmp_path,
        confirmation_dir=tmp_path, holdout_dir=tmp_path,
    )
    pointer = {"kind": "pilot"}
    (live.pointer / "current.json").write_text(json.dumps(pointer))
    assert live.shown() == "pilot"
    target = setup.settings.targets_dir / f"{DAY}.json"
    target.write_text(json.dumps({"account": "live", "pointer": pointer, "attempt": 33, "allocation": {"source": source}}))
    live_settings = dataclasses.replace(setup.settings, live=live, account="live")
    assert (made_with_another(live_settings, _kst(DAY, 8)) is None) is (source == "soft_pilot")
    target.write_text(json.dumps({"account": "paper", "pointer": pointer, "attempt": 33, "allocation": {"source": source}}))
    assert made_with_another(setup.settings, _kst(DAY, 8)) is not None


def test_an_unreadable_file_is_not_live(tmp_path: Path) -> None:
    """읽을 수 없는 파일은 실전의 것으로 보지 않는다. 모의에서는 앞과 같이 이 검사가 막지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#1376-정한-계좌의-목표만-쓰기켤-때만
    """
    path = tmp_path / "x.json"
    for text in ("{broken", "[]"):
        path.write_text(text)
        assert another_account(path, "live") is not None
        assert another_account(path, "paper") is None and another_account(path, None) is None


def test_a_waiting_result_of_another_account_is_left_alone(tmp_path: Path) -> None:
    """폴더를 잘못 나눠 써 다른 계좌가 기다리는 결과를 만나면 다시 만들지도 실패로 덮지도 않고, 띄울 때 알린다.

    @doc: knowledge/semantic/design/Deploy.md#1376-정한-계좌의-목표만-쓰기켤-때만
    """
    setup = _refused_at_7_30(tmp_path)
    path = result_path(setup.settings.targets_dir, DAY)
    path.write_text(json.dumps(_raw(setup) | {"account": "live"}))
    before = path.read_bytes()
    _close(setup, date(2026, 12, 31))
    setup.at(_kst(DAY, 8))
    setup.at(_kst(DAY, 9, 40))
    assert len(setup.calls) == 1 and path.read_bytes() == before
    assert "not for the account paper" in (made_with_another(setup.settings, _kst(DAY, 8)) or "")


@pytest.mark.parametrize("account", [None, "paper", "live"])
def test_the_real_command_names_the_account(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, account: str | None
) -> None:
    """진짜 목표 명령이 넘긴 이름을 목표 파일에 적고, 서비스가 그것을 자기 것으로 받는다. 실전은 제 가리키는 파일 없이는 거절된다.

    @doc: knowledge/semantic/design/Deploy.md#1376-정한-계좌의-목표만-쓰기켤-때만
    """
    monkeypatch.delenv(ACCOUNT_ENV, raising=False)
    real = RealTargets(tmp_path, monkeypatch)
    real.setup.settings = dataclasses.replace(real.setup.settings, account=account)
    result, target = real.morning(DAY, NO_LAYER1)
    if account == "live":
        # 이 서비스는 아직 실전의 가리키는 파일을 넘기지 않는다. 모의의 설정으로 실전의 목표가 만들어지지 않는다.
        named = read_result(real.setup.settings.targets_dir, DAY, "live")
        assert named is not None and named["status"] == "failed" and target is None
        assert "종료 코드 2" in str(named) and "live_pointer" in str(named)
        assert not (real.setup.settings.targets_dir / f"{DAY}.json").exists()
        return
    assert result["status"] == "done" and result.get("account") == account
    assert target is not None and target.get("account") == account


def _close(setup: Setup, day: date) -> None:
    from roboframework.storage import IndexCloseStore

    IndexCloseStore(setup.settings.data_dir).update(Market.KR, "KOSPI", {day: Decimal("2500")})


def _raw(setup: Setup) -> dict:
    return json.loads(result_path(setup.settings.targets_dir, DAY).read_text())


def _refused_at_7_30(tmp_path: Path) -> Setup:
    setup = Setup(tmp_path)
    _close(setup, date(2026, 12, 30))
    setup.result, setup.writes_file = STALE, False
    setup.at(_kst(DAY, 7, 30))
    return setup


def test_stale_calendar_waits_and_is_made_again_when_the_close_arrives(tmp_path: Path) -> None:
    """07:30에 묵은 종가로 거부되면 기다리고, 새 종가가 저장된 것을 본 뒤에만 다시 불러 목표를 만든다.

    @doc: knowledge/semantic/design/Deploy.md#1372-묵은-종가로-거부된-날-다시-만들기
    """
    assert RETRYABLE_REASONS == {"stale_calendar", "stale_adjusted"}
    setup = _refused_at_7_30(tmp_path)
    record = _raw(setup)
    assert record["status"] == "waiting" and record["reason"] == "stale_calendar"
    assert record["attempts"] == 1 and record["last_close"] == "2026-12-30"
    assert record["retry_until"] == _kst(DAY, 9, 30).isoformat()  # 10시에 여는 날
    assert read_result(setup.settings.targets_dir, DAY)["status"] == "waiting"  # type: ignore[index]
    setup.at(_kst(DAY, 7, 31))
    setup.at(_kst(DAY, 8))
    assert len(setup.calls) == 1  # 새 종가가 없으면 부르지 않는다

    _close(setup, date(2026, 12, 31))
    setup.result, setup.writes_file = CommandResult(0, "{}", ""), True
    setup.at(_kst(DAY, 8, 10))
    assert len(setup.calls) == 2
    assert read_result(setup.settings.targets_dir, DAY) == {
        "day": "2027-01-04", "status": "done", "file": "2027-01-04.json", "at": _kst(DAY, 8, 10).isoformat()
    }
    setup.at(_kst(DAY, 8, 20))
    assert len(setup.calls) == 2


def test_stale_calendar_that_never_resolves_fails_at_the_last_time(tmp_path: Path) -> None:
    """마지막 시각(개장 30분 전)까지 종가가 오지 않으면 실패로 바꾸고 더 부르지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#1372-묵은-종가로-거부된-날-다시-만들기
    """
    setup = _refused_at_7_30(tmp_path)
    setup.at(_kst(DAY, 9, 29))
    assert _raw(setup)["status"] == "waiting"
    setup.at(_kst(DAY, 9, 30))
    result = read_result(setup.settings.targets_dir, DAY)
    assert result is not None and result["status"] == "failed"
    assert result["detail"].startswith("stale_calendar: 2026-12-31 종가가 없음")
    assert "09:30까지 직전 거래일의 종가가 오지 않음, 1번 시도" in result["detail"]
    _close(setup, date(2026, 12, 31))
    setup.at(_kst(DAY, 9, 31))
    assert len(setup.calls) == 1


def test_close_just_before_the_last_time_still_makes_the_targets(tmp_path: Path) -> None:
    """마지막 시각 바로 전에 종가가 오면 다시 만들고, 다시 거부되면 남은 시간에 따라 기다리거나 실패한다.

    @doc: knowledge/semantic/design/Deploy.md#1372-묵은-종가로-거부된-날-다시-만들기
    """
    setup = _refused_at_7_30(tmp_path)
    _close(setup, date(2026, 12, 31))
    setup.at(_kst(DAY, 9, 29))
    assert len(setup.calls) == 2 and _raw(setup)["attempts"] == 2
    _close(setup, date(2027, 1, 1))
    setup.now = _kst(DAY, 9, 29)

    def late_refusal(module, args, timeout, interruptible):  # type: ignore[no-untyped-def]
        setup.calls.append((tuple(args), timeout))
        setup.now = _kst(DAY, 9, 31)  # 명령이 마지막 시각을 넘겨 끝남
        return STALE

    setup.loop._run_module = late_refusal  # type: ignore[assignment]
    setup.loop.tick()
    result = read_result(setup.settings.targets_dir, DAY)
    assert result is not None and result["status"] == "failed" and "3번 시도" in result["detail"]


@pytest.mark.parametrize("reason", ["stale_quotes", "unknown_calendar", "no_attempt", "no_policy"])
def test_other_refusals_are_not_retried(tmp_path: Path, reason: str) -> None:
    """묵은 종가가 아닌 까닭의 거부는 지금처럼 실패로 끝나고 새 종가가 와도 다시 하지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#1372-묵은-종가로-거부된-날-다시-만들기
    """
    setup = Setup(tmp_path)
    _close(setup, date(2026, 12, 30))
    setup.result = CommandResult(4, json.dumps({"targets": None, "reason": reason, "message": "x"}), "")
    setup.writes_file = False
    setup.at(_kst(DAY, 7, 30))
    _close(setup, date(2026, 12, 31))
    setup.at(_kst(DAY, 8))
    assert len(setup.calls) == 1
    assert read_result(setup.settings.targets_dir, DAY) == {"status": "failed", "detail": f"{reason}: x"}


def test_waiting_survives_a_restart_and_a_stop(tmp_path: Path) -> None:
    """다시 켜도 기다림을 이어 가고, 멈춤 신호에 끊긴 다시 하기는 결과 파일을 바꾸지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#1372-묵은-종가로-거부된-날-다시-만들기
    """
    setup = _refused_at_7_30(tmp_path)
    setup.loop = TargetsLoop(setup.settings, setup._run, setup.stop, clock=lambda: setup.now)
    setup.at(_kst(DAY, 7, 40))
    assert len(setup.calls) == 1
    _close(setup, date(2026, 12, 31))
    setup.result = CommandResult(None, "", "")
    setup.stop.set()
    setup.at(_kst(DAY, 7, 50))
    assert len(setup.calls) == 2 and _raw(setup)["status"] == "waiting" and _raw(setup)["attempts"] == 1
    setup.stop.clear()
    setup.result, setup.writes_file = CommandResult(0, "{}", ""), True
    setup.at(_kst(DAY, 8))
    assert read_result(setup.settings.targets_dir, DAY)["status"] == "done"  # type: ignore[index]


def test_close_arriving_during_the_run_is_not_missed(tmp_path: Path) -> None:
    """명령이 도는 동안 종가가 와서 거부되었어도, 부르기 전의 종가 날을 적어 다음 차례에 다시 만든다.

    @doc: knowledge/semantic/design/Deploy.md#1372-묵은-종가로-거부된-날-다시-만들기
    """
    setup = Setup(tmp_path)
    _close(setup, date(2026, 12, 30))

    def refused_while_close_arrives(module, args, timeout, interruptible):  # type: ignore[no-untyped-def]
        setup.calls.append((tuple(args), timeout))
        _close(setup, date(2026, 12, 31))
        return STALE

    setup.loop._run_module = refused_while_close_arrives  # type: ignore[assignment]
    setup.at(_kst(DAY, 7, 30))
    assert _raw(setup)["last_close"] == "2026-12-30"
    setup.loop._run_module = setup._run  # type: ignore[assignment]
    setup.result, setup.writes_file = CommandResult(0, "{}", ""), True
    setup.at(_kst(DAY, 7, 31))
    assert len(setup.calls) == 2
    assert read_result(setup.settings.targets_dir, DAY)["status"] == "done"  # type: ignore[index]


_HOLIDAYS_WITH_2026 = {
    "2026": {"holidays": ["2026-12-31"], "late_open": {}},
    "2027": {"holidays": ["2027-01-01"], "late_open": {DAY.isoformat(): "10:00"}},
}


def test_wrong_calendar_fails_at_once_without_waiting(tmp_path: Path) -> None:
    """휴장이라는 날(12-31)에 KOSPI 종가가 있으면 기다려도 낫지 않으므로 기다리지 않고 바로 실패한다.

    @doc: knowledge/semantic/design/Deploy.md#1372-묵은-종가로-거부된-날-다시-만들기
    """
    from roboframework.services.targets import CALENDAR_WRONG

    setup = Setup(tmp_path, holidays=_HOLIDAYS_WITH_2026)
    _close(setup, date(2026, 12, 31))
    setup.result, setup.writes_file = STALE, False
    setup.at(_kst(DAY, 7, 30))

    result = read_result(setup.settings.targets_dir, DAY)
    assert result is not None and result["status"] == "failed"
    assert result["detail"].startswith(f"{CALENDAR_WRONG}: stale_calendar")
    setup.at(_kst(DAY, 8))
    assert len(setup.calls) == 1


def test_calendar_that_turns_out_wrong_while_waiting_fails_then(tmp_path: Path) -> None:
    """기다리다 휴장이라는 날의 종가가 저장되면, 다시 부른 명령이 거부한 그때 바로 실패한다.

    @doc: knowledge/semantic/design/Deploy.md#1372-묵은-종가로-거부된-날-다시-만들기
    """
    holidays = {
        "2026": {"holidays": [], "late_open": {}},
        "2027": {"holidays": ["2027-01-01"], "late_open": {DAY.isoformat(): "10:00"}},
    }
    setup = Setup(tmp_path, holidays=holidays)
    _close(setup, date(2026, 12, 30))
    setup.result, setup.writes_file = STALE, False
    setup.at(_kst(DAY, 7, 30))
    assert _raw(setup)["status"] == "waiting"  # 직전 거래일(12-31)의 종가가 아직 없다

    _close(setup, date(2027, 1, 1))
    setup.at(_kst(DAY, 8))
    assert len(setup.calls) == 2
    assert _raw(setup)["status"] == "failed"
    setup.at(_kst(DAY, 8, 30))
    assert len(setup.calls) == 2


def test_calendar_is_wrong_only_when_the_close_is_after_the_previous_trading_day(tmp_path: Path) -> None:
    """종가가 없거나 휴장일 파일이 그 해를 모르면 틀렸다고 보지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#1372-묵은-종가로-거부된-날-다시-만들기
    """
    from roboframework.services.market_days import MarketCalendar
    from roboframework.services.targets import calendar_is_wrong

    known = tmp_path / "known.json"
    known.write_text(json.dumps(_HOLIDAYS_WITH_2026))
    unknown = tmp_path / "unknown.json"
    unknown.write_text(json.dumps({"2027": {"holidays": [], "late_open": {}}}))
    calendar = MarketCalendar(known)
    assert calendar_is_wrong(calendar, DAY, date(2026, 12, 31)) is True
    assert calendar_is_wrong(calendar, DAY, date(2026, 12, 30)) is False
    assert calendar_is_wrong(calendar, DAY, date(2026, 12, 29)) is False
    assert calendar_is_wrong(calendar, DAY, None) is False
    assert calendar_is_wrong(MarketCalendar(unknown), DAY, date(2026, 12, 31)) is False


STALE_ADJUSTED = CommandResult(
    3,
    json.dumps({"targets": None, "reason": "stale_adjusted", "message": "2026-12-31 수정주가 1200/2400"}),
    "error\n",
)


def _touch_adjusted(setup: Setup, content: bytes) -> None:
    from roboframework.storage.files import market_folder

    folder = market_folder(setup.settings.data_dir, "daily_adjusted", Market.KR)
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "2026.parquet").write_bytes(content)


def test_stale_adjusted_waits_and_is_made_again_when_adjusted_prices_change(tmp_path: Path) -> None:
    """수정주가가 모자라 거부되면 기다리고, 마지막 날이 그대로여도 수정주가 파일이 바뀌면 다시 만든다.

    @doc: knowledge/semantic/design/Deploy.md#1372-묵은-종가로-거부된-날-다시-만들기
    """
    setup = Setup(tmp_path)
    _close(setup, date(2026, 12, 31))
    _touch_adjusted(setup, b"half")
    setup.result, setup.writes_file = STALE_ADJUSTED, False
    setup.at(_kst(DAY, 7, 30))

    record = _raw(setup)
    assert record["status"] == "waiting" and record["reason"] == "stale_adjusted"
    assert record["last_data"]["index"] == "2026-12-31" and record["last_data"]["adjusted"] is not None
    assert record["last_close"] == "2026-12-31"
    assert read_result(setup.settings.targets_dir, DAY)["reason"] == "stale_adjusted"  # type: ignore[index]
    setup.at(_kst(DAY, 7, 40))
    assert len(setup.calls) == 1

    _touch_adjusted(setup, b"all of it")
    setup.result, setup.writes_file = CommandResult(0, "{}", ""), True
    setup.at(_kst(DAY, 7, 50))
    assert len(setup.calls) == 2
    assert read_result(setup.settings.targets_dir, DAY)["status"] == "done"  # type: ignore[index]


def test_stale_adjusted_that_never_resolves_names_the_adjusted_prices(tmp_path: Path) -> None:
    """마지막 시각까지 수정주가가 오지 않으면 그것을 적고 실패한다.

    @doc: knowledge/semantic/design/Deploy.md#1372-묵은-종가로-거부된-날-다시-만들기
    """
    setup = Setup(tmp_path)
    _close(setup, date(2026, 12, 31))
    setup.result, setup.writes_file = STALE_ADJUSTED, False
    setup.at(_kst(DAY, 7, 30))
    setup.at(_kst(DAY, 9, 30))
    result = read_result(setup.settings.targets_dir, DAY)
    assert result is not None and result["status"] == "failed"
    assert "09:30까지 마지막 날의 수정주가가 오지 않음, 1번 시도" in result["detail"]


def test_waiting_written_by_the_old_version_compares_the_close_only(tmp_path: Path) -> None:
    """옛 판의 기다림(`last_data` 없음)은 KOSPI 종가의 날만 견준다.

    @doc: knowledge/semantic/design/Deploy.md#1372-묵은-종가로-거부된-날-다시-만들기
    """
    setup = Setup(tmp_path)
    _close(setup, date(2026, 12, 30))
    old = {
        "day": DAY.isoformat(), "status": "waiting", "reason": "stale_calendar", "detail": "stale_calendar: x",
        "attempts": 1, "last_close": "2026-12-30", "retry_until": _kst(DAY, 9, 30).isoformat(),
        "at": _kst(DAY, 7, 30).isoformat(),
    }  # fmt: skip
    path = result_path(setup.settings.targets_dir, DAY)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(old))
    _touch_adjusted(setup, b"changed")
    setup.at(_kst(DAY, 7, 40))
    assert setup.calls == []
    _close(setup, date(2026, 12, 31))
    setup.at(_kst(DAY, 7, 50))
    assert len(setup.calls) == 1
