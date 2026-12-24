"""목표 서비스의 단위 테스트. 시계와 명령은 가짜이고 폴더는 임시 폴더다.

@doc: knowledge/semantic/design/Deploy.md#71-단위-테스트
"""

import json
import threading
from collections.abc import Sequence
from datetime import date, datetime, time
from pathlib import Path

import pytest

from roboframework.market import Market
from roboframework.services.cli import main
from roboframework.services.commands import CommandResult
from roboframework.services.targets import (
    TargetsLoop,
    TargetsServiceSettings,
    read_result,
    result_path,
)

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
