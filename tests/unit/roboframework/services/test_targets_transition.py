"""목표 서비스의 전환기 반반 합산 연동 단위 시험.

@doc: knowledge/semantic/design/Deploy.md#1378-전환기-반반-합산-목표-만들기켤-때만
@doc: knowledge/semantic/design/EngineLive.md#77-전환기-반반5050-비중-합산
"""

import json
from datetime import date, datetime, time
from decimal import Decimal
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from roboframework.services.commands import CommandResult
from roboframework.services.targets import TargetsLoop, TargetsServiceSettings, result_path
from roboframework.services.targets_transition import (
    TRANSITION_CONFIG_ENV,
    read_transition_plan,
    run_transition_targets,
)

_SEOUL = ZoneInfo("Asia/Seoul")
_DAY = date(2027, 1, 4)


def _target_doc(day: date, weights: list[tuple[str, str]], cash: str, *, account: str = "paper") -> dict:
    return {
        "format": "roboframework.daily-targets",
        "format_version": 1,
        "account": account,
        "day": day.isoformat(),
        "close_day": "2026-12-30",
        "target": {
            "weights": [
                {"market": "KR", "asset_class": "stock", "symbol": sym, "weight": weight}
                for sym, weight in weights
            ],
            "cash": cash,
        },
    }


def _write_config(
    path: Path,
    *,
    start_day: str = "2027-01-04",
    until_day: str = "2027-03-31",
    new_share: str = "0.5",
    account_value_won: str | None = "5000000",
) -> Path:
    data: dict = {
        "format": "roboframework.transition-blend",
        "format_version": 1,
        "start_day": start_day,
        "until_day": until_day,
        "new_share": new_share,
        "old": {"attempt": 33, "allocation_trial": 3},
        "new": {"attempt": 34, "allocation_trial": 4},
    }
    if account_value_won is not None:
        data["account_value_won"] = account_value_won
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


def test_read_transition_plan_validates_format_window_and_symlink(tmp_path: Path) -> None:
    """설정 파일 판, 기간(93일 한도), 링크 거부를 검증한다.

    @doc: knowledge/semantic/design/Deploy.md#1378-전환기-반반-합산-목표-만들기켤-때만
    """
    cfg = _write_config(tmp_path / "transition.json")
    plan = read_transition_plan(cfg)
    assert plan.window.new_share == Decimal("0.5")
    assert plan.old.attempt == 33 and plan.new.attempt == 34

    link = tmp_path / "link.json"
    link.symlink_to(cfg)
    with pytest.raises(ValueError, match="symlink"):
        read_transition_plan(link)

    bad = _write_config(tmp_path / "bad.json", start_day="2027-01-01", until_day="2027-05-01")
    with pytest.raises(ValueError, match="transition window"):
        read_transition_plan(bad)


def test_run_transition_targets_blends_and_cleans_temp_dirs(tmp_path: Path) -> None:
    """전환기 안에서 두 목표를 임시 폴더에 생성해 합산하고, 임시 폴더를 지우며 소액 경고를 남긴다.

    @doc: knowledge/semantic/design/Deploy.md#1378-전환기-반반-합산-목표-만들기켤-때만
    """
    cfg = _write_config(tmp_path / "transition.json")
    plan = read_transition_plan(cfg)
    targets_dir = tmp_path / "targets"
    targets_dir.mkdir()
    alloc_dir = tmp_path / "alloc"
    models_dir = tmp_path / "models"
    calls: list[list[str]] = []

    def fake_run(module: str, args: list[str], timeout: float, capture: bool) -> CommandResult:
        calls.append(list(args))
        out = Path(args[args.index("--targets-dir") + 1]) / f"{_DAY.isoformat()}.json"
        attempt = args[args.index("--attempt") + 1]
        if attempt == "33":
            doc = _target_doc(_DAY, [("000001", "0.600000000000"), ("000002", "0.400000000000")], "0.000000000000")
        else:
            doc = _target_doc(_DAY, [("000002", "0.500000000000"), ("000003", "0.300000000000")], "0.200000000000")
        out.write_text(json.dumps(doc), encoding="utf-8")
        return CommandResult(code=0, stdout="", stderr="")

    outcome = run_transition_targets(
        plan,
        day=_DAY,
        base_args=["targets", "--date", _DAY.isoformat()],
        targets_dir=targets_dir,
        allocation_dir=alloc_dir,
        models_dir=models_dir,
        run_module=fake_run,  # type: ignore[arg-type]
        timeout=60.0,
    )
    assert outcome.status == "done"
    assert outcome.warning is not None and "20,000,000" in outcome.warning
    assert len(calls) == 2
    assert not list(targets_dir.glob(".transition-*"))

    saved = json.loads((targets_dir / f"{_DAY.isoformat()}.json").read_text(encoding="utf-8"))
    by_sym = {row["symbol"]: row["weight"] for row in saved["target"]["weights"]}
    assert by_sym == {
        "000001": "0.300000000000",
        "000002": "0.450000000000",
        "000003": "0.150000000000",
    }
    assert saved["target"]["cash"] == "0.100000000000"
    assert saved["transition"]["old_file_sha256"] and saved["transition"]["new_file_sha256"]


def test_transition_stops_after_window_and_skips_before(tmp_path: Path) -> None:
    """시작 전은 단일 모델 기본 경로(before_window), 종료 뒤는 자동 전환 없이 실패로 멈춘다.

    @doc: knowledge/semantic/design/Deploy.md#1378-전환기-반반-합산-목표-만들기켤-때만
    """
    cfg = _write_config(tmp_path / "transition.json", start_day="2027-01-10", until_day="2027-02-10")
    plan = read_transition_plan(cfg)
    targets_dir = tmp_path / "targets"
    targets_dir.mkdir()

    def never_run(module: str, args: list[str], timeout: float, capture: bool) -> CommandResult:
        raise AssertionError("should not invoke target generator outside active window")

    before = run_transition_targets(
        plan,
        day=date(2027, 1, 9),
        base_args=[],
        targets_dir=targets_dir,
        allocation_dir=None,
        models_dir=None,
        run_module=never_run,  # type: ignore[arg-type]
        timeout=60.0,
    )
    assert before.status == "before_window"

    after = run_transition_targets(
        plan,
        day=date(2027, 2, 11),
        base_args=[],
        targets_dir=targets_dir,
        allocation_dir=None,
        models_dir=None,
        run_module=never_run,  # type: ignore[arg-type]
        timeout=60.0,
    )
    assert after.status == "failed" and after.detail is not None and "자동으로" in after.detail


def test_targets_service_uses_transition_config_and_guards_incompatible_flags(tmp_path: Path) -> None:
    """TargetsLoop가 전환기 설정으로 결과 파일을 기록하고, 비호환 설정을 거부한다.

    @doc: knowledge/semantic/design/Deploy.md#1378-전환기-반반-합산-목표-만들기켤-때만
    """
    import threading

    data_dir = tmp_path / "data"
    journal_dir = tmp_path / "journal"
    targets_dir = tmp_path / "targets"
    for folder in (data_dir, journal_dir, targets_dir):
        folder.mkdir()
    settings_file = tmp_path / "settings.json"
    settings_file.write_text("{}", encoding="utf-8")
    holidays_file = tmp_path / "holidays.json"
    holidays_file.write_text(json.dumps({"2027": {"holidays": []}}), encoding="utf-8")
    cfg = _write_config(tmp_path / "transition.json", start_day="2027-01-04", until_day="2027-01-31")

    env = {
        "ROBOFRAMEWORK_DATA_DIR": str(data_dir),
        "ROBOFRAMEWORK_JOURNAL_DIR": str(journal_dir),
        "ROBOFRAMEWORK_RESEARCH_SETTINGS": str(settings_file),
        "ROBOFRAMEWORK_TARGETS_DIR": str(targets_dir),
        "ROBOFRAMEWORK_MARKET_HOLIDAYS": str(holidays_file),
        TRANSITION_CONFIG_ENV: str(cfg),
    }
    parsed = TargetsServiceSettings.from_env(env)
    assert parsed.transition_config == cfg

    with pytest.raises(ValueError, match=TRANSITION_CONFIG_ENV):
        TargetsServiceSettings.from_env({**env, "ROBOFRAMEWORK_TARGETS_ATTEMPT": "none"})

    def fake_run(module: str, args: list[str], timeout: float, capture: bool) -> CommandResult:
        out = Path(args[args.index("--targets-dir") + 1]) / f"{_DAY.isoformat()}.json"
        out.write_text(json.dumps(_target_doc(_DAY, [("000001", "1.000000000000")], "0.000000000000")), encoding="utf-8")
        return CommandResult(code=0, stdout="", stderr="")

    # allocation dirs for trial 3/4
    from roboframework.services.targets import AllocationSettings

    parsed = TargetsServiceSettings(
        data_dir=data_dir,
        journal_dir=journal_dir,
        research_settings=settings_file,
        targets_dir=targets_dir,
        holidays_file=holidays_file,
        allocation=AllocationSettings(trial=3, allocation_dir=tmp_path / "a", models_dir=tmp_path / "m", roll_start=date(2026, 10, 1)),
        account="paper",
        transition_config=cfg,
    )
    loop = TargetsLoop(
        parsed,
        fake_run,  # type: ignore[arg-type]
        threading.Event(),
        clock=lambda: datetime.combine(_DAY, time(7, 35), tzinfo=_SEOUL),
    )
    loop.tick()
    res = json.loads(result_path(targets_dir, _DAY).read_text(encoding="utf-8"))
    assert res["status"] == "done" and res["file"] == f"{_DAY.isoformat()}.json"
    assert res["transition"]["new_share"] == "0.5"
    assert "warning" in res["transition"]
