"""분기에 한 번의 확인 추천: 고르는 규칙, 때, 한 번만, 닮은 것 빼기, 알리기만 하기. 가짜 시도 기록만 쓴다.

@doc: knowledge/semantic/design/EngineAgents.md#1712-시험
"""

import datetime as dt
import json
import random
from collections.abc import Mapping
from pathlib import Path

import pytest

from roboframework.agents import AgentPaths, AgentSettings, prepare_folders
from roboframework.agents.confirm_advice import ADVICE_FOLDER, advise_confirmation, keep_advice, shared_correlation
from roboframework.agents.execute import ChildResult, ExecutePlaces, execute_once
from roboframework.agents.files import append_line
from roboframework.agents.weekly import summary_text, weekly_summary

KST = dt.timezone(dt.timedelta(hours=9))
DUE = dt.datetime(2027, 4, 15, 21, 30, tzinfo=KST)  # 1분기가 끝나고 14일 뒤, 목요일의 계산 창
HOLIDAYS = {2026: frozenset(), 2027: frozenset({dt.date(2027, 1, 1)})}


def _series(seed: int, days: int = 504) -> list[float]:
    luck = random.Random(seed)
    return [luck.gauss(0, 0.01) for _ in range(days)]


@pytest.fixture
def paths(tmp_path: Path) -> AgentPaths:
    """빈 에이전트 폴더와, 견줄 대상(시도 33)이 든 시도 기록 폴더.

    @doc: knowledge/semantic/design/EngineAgents.md#1712-시험
    """
    found = AgentPaths(tmp_path / "agents")
    prepare_folders(found)
    _attempt(found, 33, _series(33))
    return found


def _journal(paths: AgentPaths) -> Path:
    return paths.root.parent / "research/journal"


def _attempt(paths: AgentPaths, number: int, returns: list[float]) -> None:
    folder = _journal(paths) / f"{number:06d}"
    folder.mkdir(parents=True)
    (folder / "proposal.json").write_text(json.dumps({"experiment_id": f"{number:064d}", "reason": "r", "experiment": {
        "architecture": {"name": "rank_linear"}, "features": []}}))
    (folder / "result.json").write_text(json.dumps({"status": "succeeded", "result": {
        "folds": [{"validation_start": "2021-03-02"}]}}))
    (folder / "gate1_common.json").write_text(json.dumps({
        "format": "roboframework.gate1-common", "format_version": 1, "first_day": "2025-01-02",
        "last_day": "2026-12-24", "sharpe": 1.0, "t_ic": 1.0, "t_money": 1.0, "m": 1.0, "annual_cost": 0.01,
        "excess_returns": returns}))


def _line(paths: AgentPaths, attempt: int, m: float | None, *, week: str = "2027-W05", agent: str = "model",
          sharpe: float = 1.0) -> None:
    append_line(paths.runs_dir("execute") / "scores.jsonl", {
        "agent": agent, "number": attempt, "week": week, "arm": "model:1" if agent == "model" else "random:2",
        "base": "a", "attempt": attempt, "experiment_id": f"{attempt:064d}",
        "status": "failed" if m is None else "measured", "cut": False, "m": m, "sharpe": sharpe, "nearest": None,
        "nearest_passed": None, "last_day": "2026-12-24", "cpu_seconds": None})


def _advise(paths: AgentPaths, now: dt.datetime = DUE) -> Mapping | None:
    return advise_confirmation(paths, _journal(paths), now=now, holidays=HOLIDAYS)


def test_the_best_unlike_the_reference_is_advised_once(paths: AgentPaths) -> None:
    """`m`이 큰 차례로 보아 시도 33과 닮은 것은 빼고 첫 것을 고른다. 무작위 제안기, 관문 1을 못 지난 것, 다른 분기의 것은
    고르지 않는다. 14일이 지나야 하고, 한 번 굳히면 뒤에 자료가 바뀌어도 다시 하지 않는다. 주간 요약에 한 번만 나온다.

    @doc: knowledge/semantic/design/EngineAgents.md#1712-시험
    """
    runs = paths.runs_dir("execute")
    for attempt, m, more in ((40, 4.0, {}), (41, 3.0, {}), (42, 2.8, {}), (43, 9.0, {"agent": "random"}),
                             (44, 9.0, {"sharpe": -1.0}), (45, 9.0, {"week": "2026-W50"}), (46, None, {})):
        _attempt(paths, attempt, [value * 2 for value in _series(33)] if attempt == 40 else _series(attempt))
        _line(paths, attempt, m, **more)
    assert _advise(paths, DUE - dt.timedelta(days=1)) is None and not (runs / ADVICE_FOLDER).exists()
    found = _advise(paths)
    assert found["quarter"] == "2027Q1" and found["advice"]["attempt"] == 41
    assert (found["ran"], found["passed"], found["too_close"]) == (5, 3, 1)
    assert abs(found["advice"]["correlation_to_reference"]) < 0.9
    kept = (runs / ADVICE_FOLDER / "2027Q1.json").read_bytes()
    _line(paths, 47, 8.0)
    assert _advise(paths, DUE + dt.timedelta(days=5)) is None
    assert (runs / ADVICE_FOLDER / "2027Q1.json").read_bytes() == kept
    monday = dt.datetime(2027, 4, 19, 8, 0, tzinfo=KST)
    text = summary_text(weekly_summary(paths, now=monday))
    assert "확인 추천(2027Q1): 시도 41(m 3.00" in text and "직접 정합니다" in text
    assert "확인 추천" not in summary_text(weekly_summary(paths, now=monday + dt.timedelta(weeks=1)))


@pytest.mark.parametrize(("m", "advised"), [(2.5, True), (2.49, False)])
def test_the_threshold_and_a_quarter_without_advice(paths: AgentPaths, m: float, advised: bool) -> None:
    """`m`이 2.5보다 작으면 추천이 없고, 없다는 것도 한 번 알린다. 상관을 잴 수 없으면 빼지 않고 그렇게 적는다.

    @doc: knowledge/semantic/design/EngineAgents.md#1712-시험
    """
    _attempt(paths, 40, _series(33)[:100])
    _line(paths, 40, m)
    assert (_advise(paths)["advice"] is not None) is advised
    text = summary_text(weekly_summary(paths, now=dt.datetime(2027, 4, 19, 8, 0, tzinfo=KST)))
    assert ("상관 잴 수 없음" in text) is advised and ("확인 추천(2027Q1): 없음. 돈 실험 1개" in text) is not advised


def test_a_quarter_without_model_experiments_writes_nothing(paths: AgentPaths) -> None:
    """모델 에이전트가 돈 것이 없는 분기에는 파일도 알림도 없다. 깨진 성적표는 그 일만의 실패다.

    @doc: knowledge/semantic/design/EngineAgents.md#1712-시험
    """
    _line(paths, 40, 3.0, agent="random")
    assert keep_advice(paths, _journal(paths), now=DUE, holidays=HOLIDAYS) is None
    assert not (paths.runs_dir("execute") / ADVICE_FOLDER).exists()
    (paths.runs_dir("execute") / "scores.jsonl").write_text("{broken\n{}\n")
    assert keep_advice(paths, _journal(paths), now=DUE, holidays=HOLIDAYS) == "failed: AgentFileError"


def test_windows_of_two_quarters_are_shifted_before_the_correlation() -> None:
    """504일의 끝이 다르면 그 사이의 거래일 수만큼 밀어 같은 날끼리 잰다. 휴장일을 모르는 해가 끼면 재지 않는다.

    @doc: knowledge/semantic/design/EngineAgents.md#1712-시험
    """
    days = _series(5, 510)
    early = {"last_day": "2026-12-30", "excess_returns": days[:504]}
    late = {"last_day": "2027-01-08", "excess_returns": days[6:]}  # 12-31과 1-4~1-8의 6거래일(1-1은 쉼)
    assert shared_correlation(early, late, HOLIDAYS) == pytest.approx(1.0)
    assert shared_correlation(late, early, HOLIDAYS) == pytest.approx(1.0)
    assert abs(shared_correlation(early, {**late, "last_day": "2027-01-07"}, HOLIDAYS)) < 0.9
    assert shared_correlation(early, late, {2026: frozenset()}) is None
    assert shared_correlation(early, {**early, "excess_returns": [0.0] * 504}, HOLIDAYS) is None


@pytest.mark.parametrize("on", [True, False])
def test_the_executor_only_writes_the_advice(paths: AgentPaths, on: bool) -> None:
    """켰을 때만 창의 처음에 정하고 실행 기록에 `made`로 남긴다. 추천한 시도를 확인하는 명령은 부르지 않는다. 꺼져 있으면
    파일도 칸도 없다.

    @doc: knowledge/semantic/design/EngineAgents.md#1712-시험
    """
    root = paths.root.parent
    for name in ("data", "research/screenings", "research/homework"):
        (root / name).mkdir(parents=True)
    (root / "research/homework/compute.lock").write_text("")
    (root / "settings.json").write_text("{}")
    _attempt(paths, 40, _series(40))
    _line(paths, 40, 3.0)
    calls: list[list[str]] = []

    def child(argv, env, fds, deadline) -> ChildResult:
        calls.append(list(argv))
        return ChildResult(2)

    execute_once(paths, AgentSettings(model_agent=on),
                 ExecutePlaces(root / "data", _journal(paths), root / "research/screenings", root / "settings.json"),
                 executor_env={}, now=lambda: DUE, holidays=HOLIDAYS, runner=child)
    runs = paths.runs_dir("execute")
    result = json.loads((runs / "000001/result.json").read_text())
    assert ("confirm_advice" in result) is on and result.get("confirm_advice", "made") == "made"
    assert (runs / ADVICE_FOLDER / "2027Q1.json").exists() is on
    assert not any(word.startswith("confirm") for argv in calls for word in argv)
