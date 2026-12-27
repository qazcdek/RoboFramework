"""한 달마다의 다시 학습의 밤(앞쪽): 정한 밤, 관문, 잠금, 사본, 배우는 명령 부르기와 잇기. 가짜 명령과 가짜 시계, 지어낸
자료만 쓴다. 진짜로 배우지 않는다.

@doc: knowledge/semantic/design/EngineRetrain.md#94-단계-4의-코드
"""

import ast
import datetime as dt
import errno
import fcntl
import json
import os
import subprocess
import sys
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field, replace
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

import pytest

import roboframework.agents
from roboframework.agents import retrain, retrain_data, retrain_state
from roboframework.agents.allocation_run import hold_retrain_lock
from roboframework.agents.env import AGENT_ENV, BASE_ENV
from roboframework.agents.errors import AgentFileError, AgentRefused
from roboframework.agents.execute import ChildResult, Terminated, run_child
from roboframework.agents.retrain import main, run_evening, run_night
from roboframework.agents.retrain_child import end_leftover, note_session
from roboframework.agents.retrain_data import CopyProblem, copy_data, copy_is_intact, data_problem, evening_done
from roboframework.agents.retrain_state import (
    MonthState,
    Registered,
    RetrainPlaces,
    closed_gate,
    read_month,
    read_registered,
    retrain_night,
    write_month,
)
from roboframework.allocation import RateCostModel
from roboframework.backtest import ResearchSettings
from roboframework.market import AssetClass, Bar, BarInterval, Instrument, Market
from roboframework.storage import (
    AdjustedDailyBarStore,
    AdjustedDay,
    IndexCloseStore,
    RawDailyBarStore,
    SecurityGroupStore,
)
from roboframework.storage.backfill import BackfillStatus, BackfillStatusLog

KST = dt.timezone(dt.timedelta(hours=9))
HOLIDAYS = {2026: frozenset({dt.date(2026, 12, 25), dt.date(2026, 12, 31)}), 2027: frozenset({dt.date(2027, 1, 1)})}
LAST = dt.date(2026, 12, 30)  # 2026년의 마지막 거래일
NIGHTS = [dt.date(2027, 1, day) for day in (4, 5, 6, 7)]
TEST_ID = "ab" * 32
CHECKED = {"problem": None, "fingerprint": "f" * 64, "max_weight_gap": 0.1, "used_weight_gap": 0.1, "mean_difference": 0.2}
KR = Market.KR
STOCKS = [Instrument(market=KR, symbol=f"{number:06d}", asset_class=AssetClass.STOCK) for number in range(1, 4)]


def _at(day: dt.date, hour: int, minute: int = 0) -> dt.datetime:
    return dt.datetime(day.year, day.month, day.day, hour, minute, tzinfo=KST)


def _bars(day: dt.date) -> list[Bar]:
    price = Decimal(1000)
    return [Bar(instrument=item, interval=BarInterval.DAY, start=dt.datetime.combine(day, dt.time(), KR.timezone),
                open=price, high=price, low=price, close=price, volume=Decimal(10)) for item in STOCKS]


def _store(folder: Path, *, adjusted: int = 3) -> None:
    raw = RawDailyBarStore(folder)
    raw.replace_day(KR, LAST, _bars(LAST), [], listed_shares=dict.fromkeys(STOCKS, 100))
    AdjustedDailyBarStore(folder).replace(
        KR, {bar.instrument: [AdjustedDay(day=LAST, bar=bar)] for bar in _bars(LAST)[:adjusted]})
    IndexCloseStore(folder).update(KR, "KOSPI", {LAST: Decimal(3000)})
    IndexCloseStore(folder).update(KR, "CD91", {LAST: Decimal("3.4")})
    SecurityGroupStore(folder).update(KR, {item.symbol: "ST" for item in STOCKS})
    BackfillStatusLog(folder).write(KR, BackfillStatus(first_day=dt.date(2016, 1, 4), survivors_only=False))


def _evening(folder: Path, day: dt.date) -> None:
    path = folder / "services/collection/state.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"version": 1, "members": [], "jobs": {"daily_raw_kis": {
        "completed_slot": _at(day, 20, 30).astimezone(dt.UTC).isoformat()}}}))


@dataclass
class _Bench:
    """폴더 한 벌과 가짜 시계, 가짜 배우기. 잠잘 때마다 시계가 가고 `on_sleep`을 부른다."""

    places: RetrainPlaces
    clock: dt.datetime
    calls: list[SimpleNamespace] = field(default_factory=list)
    checks: list[SimpleNamespace] = field(default_factory=list)
    check: Callable[["_Bench", SimpleNamespace], ChildResult] | None = None
    child: Callable[["_Bench", SimpleNamespace], ChildResult] | None = None
    on_sleep: Callable[["_Bench"], None] | None = None
    memory: int = 30 * 10**9
    free: int = 10**15

    def now(self) -> dt.datetime:
        return self.clock

    def sleep(self, seconds: float) -> None:
        assert seconds > 0
        self.clock += dt.timedelta(seconds=seconds)
        if self.on_sleep is not None:
            self.on_sleep(self)

    def learner(self, argv, env, fds, deadline, stop, started) -> ChildResult:
        call = SimpleNamespace(argv=list(argv), env=dict(env), fds=tuple(fds), deadline=deadline, stop=stop,
                               started=started, at=self.clock)
        if call.argv[2] == "roboframework.agents.retrain_check":
            self.checks.append(call)
            return ChildResult(0, output=json.dumps(CHECKED)) if self.check is None else self.check(self, call)
        self.calls.append(call)
        assert self.child is not None, "the learner must not be called"
        return self.child(self, call)

    def night(self, day: dt.date, *, hour: int = 20, minute: int = 55, evening: bool = True):
        self.clock = _at(day, hour, minute)
        if evening:
            _evening(self.places.data_dir, day)
        self.last = run_night(self.places, holidays=HOLIDAYS, environ={"PATH": "/bin", "HOME": "/h", "ROBOFRAMEWORK_TRADING_DIR": "/t",
                              "ROBOFRAMEWORK_RETRAIN_DIR": str(self.places.root)}, now=self.now, sleep=self.sleep,
                              learner=self.learner, memory=lambda: self.memory, free_bytes=lambda path: self.free)
        return self.last

    def evening(self, day: dt.date, *, hour: int = 18, minute: int = 10):
        self.clock = _at(day, hour, minute)
        return run_evening(self.places, holidays=HOLIDAYS, environ={"PATH": "/bin"}, now=self.now, sleep=self.sleep,
                           learner=self.learner, memory=lambda: self.memory)

    @property
    def state(self) -> MonthState | None:
        return read_month(self.places, "2027-01")

    @property
    def work(self) -> Path:
        return self.places.work("2027-01")

    def notices(self) -> list[tuple[str, str]]:
        path = self.places.root / "notices.jsonl"
        lines = [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []
        return [(line["key"], line["code"]) for line in lines]


def _gate(places: RetrainPlaces, one: bool = True, two: bool = True) -> None:
    layer = lambda passed: {"passed": passed, "evidence": "x"}  # noqa: E731
    places.trade_gate_dir.mkdir(exist_ok=True)
    (places.trade_gate_dir / "trade_gate.json").write_text(json.dumps({
        "format": "roboframework.trade-gate", "format_version": 1, "layer1": layer(one), "layer2": layer(two),
        "checked_at": "2026-12-20T00:00:00+09:00"}))


@pytest.fixture
def bench(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[_Bench]:
    """관문이 열리고 정책이 등록된 자리.

    @doc: knowledge/semantic/design/EngineRetrain.md#94-단계-4의-코드
    """
    research = tmp_path / "research"
    for name in ("journal", "homework", "allocations", "policy_tests/" + TEST_ID[:12]):
        (research / name).mkdir(parents=True)
    (research / "homework/compute.lock").write_text("")
    settings = ResearchSettings(
        cost_model=RateCostModel(buy_fee_rate=Decimal(0), sell_fee_rate=Decimal(0), sell_tax_rate=Decimal(0)),
        initial_cash=Decimal(100_000_000), calibrated_architectures=())
    (tmp_path / "settings.json").write_text(settings.to_json())
    places = RetrainPlaces(root=tmp_path / "retrain-trusted", data_dir=tmp_path / "data", journal_dir=research / "journal",
                           allocation_dir=research / "allocations", settings_file=tmp_path / "settings.json",
                           agents_dir=tmp_path / "agents", trade_gate_dir=tmp_path / "gate")
    places.root.mkdir()
    _store(places.data_dir)
    _gate(places)
    test_folder = research / "policy_tests" / TEST_ID[:12]
    (test_folder / "policy_test.json").write_text(json.dumps({"id": TEST_ID, "passed": True}))
    (research / "journal/000001").mkdir()
    registered = Registered(trial=5, attempt=1, test_id=TEST_ID, test_folder=test_folder, rounds=50, seeds=(0, 1, 2),
                            setting_id="s" * 64, settings_id=settings.id, early_start=dt.date(2016, 1, 4), folder=places.live / "policies/base-0123456789ab")
    found = _Bench(places, _at(NIGHTS[0], 20, 55))
    found.registered = registered
    monkeypatch.setattr(retrain, "read_registered", lambda places, day: found.registered)
    monkeypatch.setattr(retrain, "external_datasets", lambda experiment: ())
    from roboframework.experiments.journal import ExperimentJournal

    monkeypatch.setattr(ExperimentJournal, "read", lambda self, number: SimpleNamespace(experiment={}))
    yield found


def _finish(bench: _Bench, call: SimpleNamespace, **changed) -> ChildResult:
    """다 배운 명령: `deploy.json`을 쓰고 0."""
    folder = Path(call.argv[call.argv.index("--output-dir") + 1])
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "deploy.json").write_text(json.dumps({
        "based_on": {"test_id": TEST_ID}, "setting_id": "s" * 64, "seeds": [0, 1, 2], "rounds": 50,
        "training": {"end": call.argv[call.argv.index("--data-end") + 1]}, **changed}))
    bench.clock += dt.timedelta(minutes=30)
    return ChildResult(0)


def _advance(bench: _Bench, rounds: int) -> None:
    for seed in range(3):
        folder = bench.work / "deploy/seeds" / str(seed)
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "rounds.jsonl").write_text("{}\n" * rounds)


# ── 정한 밤 ───────────────────────────────────────────────────────────────────


def test_the_nights_are_the_first_four_trading_days() -> None:
    """달의 첫 거래일 넷의 20:55~01:00만 정한 밤이고, 배울 끝은 지난달의 마지막 거래일이다.

    @doc: knowledge/semantic/design/EngineRetrain.md#94-단계-4의-코드
    """
    for number, day in enumerate(NIGHTS, start=1):
        night = retrain_night(_at(day, 20, 55), HOLIDAYS)
        assert night is not None and (night.number, night.day, night.month) == (number, day, "2027-01")
        assert night.training_end == LAST and night.ends == _at(day + dt.timedelta(days=1), 1) and night.calendar_known
        assert retrain_night(_at(day + dt.timedelta(days=1), 0, 59), HOLIDAYS) == night
        assert retrain_night(_at(day, 20, 54), HOLIDAYS) is None
        assert retrain_night(_at(day + dt.timedelta(days=1), 1), HOLIDAYS) is None
    assert retrain_night(_at(dt.date(2027, 1, 8), 22), HOLIDAYS) is None  # 다섯째
    assert retrain_night(_at(dt.date(2027, 1, 2), 22), HOLIDAYS) is None  # 토요일
    unknown = retrain_night(_at(NIGHTS[0], 22), {2027: HOLIDAYS[2027]})
    assert unknown is not None and not unknown.calendar_known


# ── 꺼짐, 등록, 관문 ──────────────────────────────────────────────────────────


def test_it_is_off_without_the_folder(capsys: pytest.CaptureFixture[str]) -> None:
    """폴더의 변수가 없으면 아무것도 하지 않는다.

    @doc: knowledge/semantic/design/EngineRetrain.md#94-단계-4의-코드
    """
    assert main(["night"], environ={}) == 0
    assert json.loads(capsys.readouterr().out) == {"result": "off"}


def test_the_folder_must_be_out_of_the_agents_reach(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """다시 학습의 폴더가 상대 경로, 링크, 에이전트나 자식이 쓰는 폴더와 겹치면 거절한다.

    @doc: knowledge/semantic/design/EngineRetrain.md#94-단계-4의-코드
    """
    agents = tmp_path / "agents"
    monkeypatch.setattr(retrain_state, "agents_root", lambda environ: agents)
    env = {"ROBOFRAMEWORK_DATA_DIR": str(tmp_path / "data"), "ROBOFRAMEWORK_JOURNAL_DIR": str(tmp_path / "research/journal"),
           "ROBOFRAMEWORK_RESEARCH_SETTINGS": str(tmp_path / "s.json"), "ROBOFRAMEWORK_AGENTS_DIR": str(agents)}
    good = RetrainPlaces.from_env({**env, "ROBOFRAMEWORK_RETRAIN_DIR": str(tmp_path / "trusted")})
    assert good is not None and good.allocation_dir == tmp_path / "research/allocations"
    (tmp_path / "link").symlink_to(tmp_path / "trusted")
    for bad in ("relative", str(agents / "x"), str(tmp_path), str(tmp_path / "data"), str(tmp_path / "research/retrain"),
                str(tmp_path / "research/journal/x"), str(tmp_path / "link")):
        with pytest.raises(AgentRefused):
            RetrainPlaces.from_env({**env, "ROBOFRAMEWORK_RETRAIN_DIR": bad})


@pytest.mark.parametrize(("break_it", "code"), [
    (lambda b: (b.places.trade_gate_dir / "trade_gate.json").unlink(), "gate_missing"),
    (lambda b: (b.places.trade_gate_dir / "trade_gate.json").write_text("{"), "gate_broken"),
    (lambda b: _gate(b.places, one=False), "layer1_not_passed"),
    (lambda b: _gate(b.places, two=False), "layer2_not_passed"),
    (lambda b: (b.registered.test_folder / "policy_test.json").unlink(), "test_missing"),
    (lambda b: (b.registered.test_folder / "policy_test.json").write_text('{"id": "other", "passed": true}'), "test_missing"),
    (lambda b: (b.registered.test_folder / "policy_test.json").write_text(json.dumps({"id": TEST_ID, "passed": 1})),
     "test_not_passed"),
])
def test_a_closed_gate_ends_the_month_and_tells_once(bench: _Bench, break_it, code: str) -> None:
    """관문이 닫히면 배우지 않고, 쓰던 정책은 그대로 두고, 까닭은 몇 밤, 몇 달이 이어져도 한 번만 알린다. 잠금은 창의 끝까지
    쥔다. 다시 열려도 그달에는 배우지 않는다.

    @doc: knowledge/semantic/design/EngineRetrain.md#94-단계-4의-코드
    """
    live = bench.places.live / "current.json"
    live.parent.mkdir()
    live.write_text("in use")
    good = {path: path.read_text() for path in (bench.places.trade_gate_dir / "trade_gate.json",
                                                bench.registered.test_folder / "policy_test.json")}
    break_it(bench)
    for day in (*NIGHTS[:2], dt.date(2027, 2, 1)):
        report = bench.night(day)
        assert report.locked and report.problem == code and bench.clock == _at(day + dt.timedelta(days=1), 1)
    assert bench.notices() == [("gate", code)] and bench.calls == [] and live.read_text() == "in use"
    assert bench.state.stage == "closed" and bench.state.reason == code
    for path, text in good.items():
        path.write_text(text)
    bench.night(NIGHTS[2])
    assert bench.notices() == [("gate", code), ("gate", "ok")] and bench.calls == [] and bench.state.stage == "closed"


def test_the_lock_is_held_as_long_without_anything_to_do(bench: _Bench) -> None:
    """등록된 정책이 없어도, 탈이 나도 `retrain.lock`을 창의 끝까지 쥐고 그 뒤에 놓는다. 정한 밤 밖에는 쥐지 않는다.

    @doc: knowledge/semantic/design/EngineRetrain.md#94-단계-4의-코드
    """
    held = []

    def look(found: _Bench) -> None:
        lock = hold_retrain_lock(found.places.journal_dir)
        if lock is not None:
            os.close(lock)
        if found.clock < _at(NIGHTS[0] + dt.timedelta(days=1), 1):
            held.append(lock is None)

    bench.on_sleep, bench.registered = look, None
    report = bench.night(NIGHTS[0])
    assert report.problem == "not_registered" and report.locked and bench.state is None
    assert len(held) > 480 and all(held) and hold_retrain_lock(bench.places.journal_dir) is not None

    bench.on_sleep = None
    assert bench.night(dt.date(2027, 1, 8)).result == "not_tonight"


def test_an_unexpected_error_keeps_the_lock_and_tells(bench: _Bench) -> None:
    """상태가 깨졌으면 처음부터 다시 하지 않는다. 잠금의 길이는 같다.

    @doc: knowledge/semantic/design/EngineRetrain.md#94-단계-4의-코드
    """
    bench.work.mkdir(parents=True)
    (bench.work / "state.json").write_text("{}")
    report = bench.night(NIGHTS[0])
    assert report.problem == "error:AgentFileError" and bench.clock == _at(NIGHTS[1], 1) and bench.calls == []
    assert bench.notices() == [("error:2027-01-04", "error:AgentFileError")] and (bench.work / "state.json").read_text() == "{}"


def test_two_runs_do_not_overlap(bench: _Bench) -> None:
    """둘째 부름은 아무것도 하지 않고 끝난다. 실행기가 잠금을 쥐고 있으면 놓을 때까지 다시 해 본다.

    @doc: knowledge/semantic/design/EngineRetrain.md#94-단계-4의-코드
    """
    bench.registered = None
    lock = hold_retrain_lock(bench.places.journal_dir)

    def second(found: _Bench) -> None:
        nonlocal lock
        found.on_sleep = None
        assert run_night(found.places, holidays=HOLIDAYS, environ={}, now=found.now, sleep=found.sleep).result == "busy"
        os.close(lock)

    bench.on_sleep = second
    assert bench.night(NIGHTS[0]).locked


# ── 배우기 ────────────────────────────────────────────────────────────────────


def test_a_month_learns_once_with_the_registered_setting(bench: _Bench) -> None:
    """등록된 정책의 설정 그대로, 지난달 끝까지의 사본으로 배우고 다시 부르지 않는다. 자식의 환경에는 다시 학습의 폴더도
    계좌 폴더도 없고, 진짜 `deploy-policy`의 인자 검사를 지난다.

    @doc: knowledge/semantic/design/EngineRetrain.md#94-단계-4의-코드
    """
    bench.child = _finish
    assert bench.night(NIGHTS[0]).stage == "checked"
    (call,) = bench.calls
    assert set(call.env) == {"PATH", "HOME", "ROBOFRAMEWORK_DEVICE", "CUDA_VISIBLE_DEVICES"}
    given = dict(zip(call.argv[5::2], call.argv[6::2], strict=True))
    assert call.argv[3:5] == ["deploy-policy", "5"]
    assert given["--data-end"] == "2026-12-30" and given["--rounds"] == "50" and given["--seed-count"] == "3"
    assert given["--trial-count"] == "1" and given["--parallel-seeds"] == "3"
    assert dt.datetime.fromisoformat(given["--stop-at"]) == _at(NIGHTS[1], 1)
    assert call.deadline == _at(NIGHTS[1], 1, 30)
    assert Path(given["--data-dir"]) == bench.work / "data" and Path(given["--output-dir"]) == bench.work / "deploy"
    assert not Path(given["--holdout-dir"]).exists() and given["--trade-gate-dir"] == str(bench.places.trade_gate_dir)
    assert len(call.fds) == 2
    bench.night(NIGHTS[1])
    assert len(bench.calls) == 1


def test_the_real_command_takes_the_arguments(bench: _Bench, tmp_path: Path) -> None:
    """진짜 명령이 인자를 모두 알아듣고, 관문이 닫혀 있으면 배우지 않고 2로 끝난다.

    @doc: knowledge/semantic/design/EngineRetrain.md#94-단계-4의-코드
    """
    state = MonthState(month="2027-01", training_end="2026-12-30", stage="training", test_id=TEST_ID, files={}, trial_count=1)
    argv = retrain.deploy_command(bench.places, state, bench.registered, stop_at=_at(NIGHTS[1], 1), parallel=2)
    done = subprocess.run(argv, capture_output=True, text=True, env={"PATH": os.environ["PATH"], "HOME": str(tmp_path)})
    assert done.returncode == 2 and "usage" not in done.stderr and "unrecognized" not in done.stderr, done.stderr
    assert "attempt" in done.stderr or "000005" in done.stderr, done.stderr


def test_a_pause_continues_the_next_night_from_the_same_copy(bench: _Bench) -> None:
    """멈춤(3)은 다음 밤에 잇고, 사본과 시도 수는 첫 밤의 것이다. 원본이 달라져도 다시 뜨지 않는다.

    @doc: knowledge/semantic/design/EngineRetrain.md#94-단계-4의-코드
    """
    bench.child = lambda found, call: ChildResult(3)
    assert bench.night(NIGHTS[0]).problem == "paused"
    copy = bench.state.files
    (bench.places.journal_dir / "000002").mkdir()
    IndexCloseStore(bench.places.data_dir).update(KR, "KOSPI", {LAST: Decimal(9999)})
    bench.child = _finish

    def check(found: _Bench, call: SimpleNamespace) -> ChildResult:
        assert IndexCloseStore(found.work / "data").read(KR, "KOSPI", LAST, LAST) == {LAST: Decimal(3000)}
        return ChildResult(0, output=json.dumps(CHECKED))

    bench.check = check
    assert bench.night(NIGHTS[1], evening=False).stage == "checked" and len(bench.checks) == 1
    assert bench.state.files == copy and bench.calls[1].argv[:-3] == bench.calls[0].argv[:-3]
    assert bench.state.died == 0


def test_it_yields_to_homework_and_comes_back(bench: _Bench) -> None:
    """배우는 사이 숙제가 기다리면 자식을 끊고 계산 잠금을 놓는다. 숙제가 끝나면 같은 밤에 잇는다. 기다리는 동안에는
    `retrain.wanted`를 새로 하고 쥐면 지운다.

    @doc: knowledge/semantic/design/EngineRetrain.md#94-단계-4의-코드
    """
    wanted = bench.places.homework_wanted
    seen: list[bool] = []

    def child(found: _Bench, call: SimpleNamespace) -> ChildResult:
        assert not found.places.retrain_wanted.exists()
        if len(found.calls) > 1:
            return _finish(found, call)
        assert not call.stop()
        wanted.write_text("")
        os.utime(wanted, (found.clock.timestamp(),) * 2)
        assert call.stop()
        return ChildResult(-9, "stopped")

    def waiting(found: _Bench) -> None:
        if wanted.exists():
            seen.append(found.places.retrain_wanted.exists())
            with found.places.homework_lock.open("r+") as handle:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)  # 놓았다
            if len(seen) == 4:
                wanted.unlink()

    bench.child, bench.on_sleep = child, waiting
    assert bench.night(NIGHTS[0]).stage == "checked"
    assert seen == [True] * 4 and len(bench.calls) == 2 and bench.state.died == 0
    assert not bench.places.retrain_wanted.exists()


def test_the_same_step_dying_three_times_skips_the_month(bench: _Bench) -> None:
    """같은 걸음에서 세 번 죽으면 건너뛰고 사본을 지운다. 걸음이 나아가면 다시 센다. 메모리로 죽으면 다음에는 둘씩이다.

    @doc: knowledge/semantic/design/EngineRetrain.md#94-단계-4의-코드
    """
    def grows(found: _Bench, call: SimpleNamespace) -> ChildResult:
        _advance(found, 2)
        return ChildResult(-9, "memory")

    bench.child = lambda found, call: ChildResult(1)
    assert bench.night(NIGHTS[0]).problem == "exit:1" and bench.state.died == 1
    bench.child = grows
    assert bench.night(NIGHTS[1]).problem == "memory" and bench.state.died == 1
    assert bench.night(NIGHTS[2]).stage == "training" and bench.state.died == 2
    assert bench.calls[2].argv[-1] == "2"
    assert bench.night(NIGHTS[3]).stage == "skipped" and bench.state.reason == "died"
    assert not (bench.work / "data").exists() and bench.notices() == [("skipped:2027-01", "died")]


def test_a_refusal_closes_the_month_without_another_call(bench: _Bench) -> None:
    """종료 2면 다시 부르지 않고 그달을 닫고 알린다. 부르는 사이에 관문이 닫힌 것이면 그 까닭으로 닫는다.

    @doc: knowledge/semantic/design/EngineRetrain.md#94-단계-4의-코드
    """
    bench.child = lambda found, call: ChildResult(2)
    assert bench.night(NIGHTS[0]).stage == "closed" and bench.state.reason == "refused"
    bench.night(NIGHTS[1])
    assert len(bench.calls) == 1 and bench.notices() == [("closed:2027-01", "refused")]


def test_a_gate_closing_during_the_call_is_the_reason(bench: _Bench) -> None:
    """부르는 사이에 관문이 닫혀 2로 끝나면 까닭은 관문이고 한 번만 알린다.

    @doc: knowledge/semantic/design/EngineRetrain.md#94-단계-4의-코드
    """
    def child(found: _Bench, call: SimpleNamespace) -> ChildResult:
        (found.places.trade_gate_dir / "trade_gate.json").unlink()
        return ChildResult(2)

    bench.child = child
    bench.night(NIGHTS[0])
    assert bench.state.reason == "gate_missing" and bench.notices() == [("gate", "gate_missing")]


class _Dead(BaseException):
    """전원이 나간 것처럼, 뒷정리 없이 사라지는 부름."""


@pytest.mark.parametrize("name", ["write_month", "end_month", "copy_data", "data_problem"])
def test_it_continues_wherever_it_was_cut(bench: _Bench, monkeypatch: pytest.MonkeyPatch, name: str) -> None:
    """상태를 적거나 사본을 뜨는 앞뒤 어디서 끊겨도 다음 부름이 이어 끝내고, 다 배운 달을 다시 배우지 않는다.

    @doc: knowledge/semantic/design/EngineRetrain.md#94-단계-4의-코드
    """
    bench.child = _finish
    real = getattr(retrain, name)
    cut = {"left": 0, "after": False}

    def broken(*args, **kwargs):
        cut["left"] -= 1
        if cut["left"] == 0 and not cut["after"]:
            raise _Dead
        found = real(*args, **kwargs)
        if cut["left"] == 0:
            raise _Dead
        return found

    monkeypatch.setattr(retrain, name, broken)
    for at in range(1, 6):
        for after in (False, True):
            for item in bench.places.root.iterdir():
                subprocess.run(["rm", "-rf", str(item)], check=True)
            bench.calls.clear()
            cut.update(left=at, after=after)
            try:
                bench.night(NIGHTS[0])
            except _Dead:
                pass
            learned = (bench.work / "deploy/deploy.json").exists()
            before = len(bench.calls)
            cut["left"] = 0
            assert bench.night(NIGHTS[1]).stage == "checked", (at, after)
            assert len(bench.calls) - before == (0 if learned else 1)
            assert bench.state.running is None and not (bench.work / "data").exists() and bench.checks


def test_a_vanished_run_counts_as_one_death(bench: _Bench) -> None:
    """배우는 중에 부른 쪽이 사라지면 다음 부름이 죽음 하나로 센다. 멈추라는 신호로 물러난 것은 세지 않는다.

    @doc: knowledge/semantic/design/EngineRetrain.md#94-단계-4의-코드
    """
    def told(found: _Bench, call: SimpleNamespace) -> ChildResult:
        raise Terminated("signal 15")

    bench.child = told
    with pytest.raises(Terminated):
        bench.night(NIGHTS[0])
    assert bench.state.running is None and bench.state.died == 0
    write_month(bench.places, replace(bench.state, running="2027-01-04T22:00:00+09:00"))
    bench.child = lambda found, call: ChildResult(3)
    bench.night(NIGHTS[1])
    assert bench.state.died == 1 and bench.state.running is None and len(bench.calls) == 2


def test_a_wrong_policy_is_not_taken(bench: _Bench) -> None:
    """0으로 끝났어도 배운 끝이 다르면 받지 않는다.

    @doc: knowledge/semantic/design/EngineRetrain.md#94-단계-4의-코드
    """
    bench.child = lambda found, call: _finish(found, call, training={"end": "2026-12-29"})
    assert bench.night(NIGHTS[0]).stage == "skipped" and bench.state.reason == "wrong_policy"


def test_too_little_time_or_memory_means_no_call(bench: _Bench) -> None:
    """남은 시간에 첫 걸음이 들지 않거나 메모리가 모자라면 부르지 않는다. 조금 모자라면 둘씩이다.

    @doc: knowledge/semantic/design/EngineRetrain.md#94-단계-4의-코드
    """
    bench.memory = 9 * 10**9
    assert bench.night(NIGHTS[0]).problem == "low_memory" and bench.calls == []
    bench.memory, bench.child = 12 * 10**9, lambda found, call: ChildResult(3)
    bench.clock = _at(NIGHTS[2], 0, 54)
    late = run_night(bench.places, holidays=HOLIDAYS, environ={}, now=bench.now, sleep=bench.sleep, learner=bench.learner,
                     memory=lambda: bench.memory)
    assert late.problem == "no_time" and bench.calls == []
    _advance(bench, 50)  # 바퀴를 다 마쳤으면 다음 걸음은 갈리는 정도(15분)다
    bench.clock = _at(NIGHTS[2], 0, 45)
    assert run_night(bench.places, holidays=HOLIDAYS, environ={}, now=bench.now, sleep=bench.sleep, learner=bench.learner,
                     memory=lambda: bench.memory).problem == "no_time"
    bench.night(NIGHTS[2])
    assert bench.calls[0].argv[-1] == "2"
    assert bench.night(NIGHTS[3]).stage == "skipped" and bench.state.reason == "not_finished"


def test_another_registration_closes_the_month(bench: _Bench) -> None:
    """달 가운데 다른 시험의 정책을 등록하면 그달의 후보를 닫는다. 연구 설정이 바뀌면 배우지 않고 한 번 알린다.

    @doc: knowledge/semantic/design/EngineRetrain.md#94-단계-4의-코드
    """
    bench.child = lambda found, call: ChildResult(3)
    bench.night(NIGHTS[0])
    was = bench.registered
    bench.registered = replace(was, settings_id="other")
    assert bench.night(NIGHTS[1]).problem == "settings_changed" and len(bench.calls) == 1
    other = was.test_folder.with_name("cd" * 6)
    other.mkdir()
    (other / "policy_test.json").write_text(json.dumps({"id": "cd" * 32, "passed": True}))
    bench.registered = replace(was, test_id="cd" * 32, test_folder=other)
    bench.night(NIGHTS[2])
    assert bench.state.reason == "registration_changed" and len(bench.calls) == 1
    assert bench.notices() == [("registration", "settings_changed"), ("registration", "ok"), ("closed:2027-01", "registration_changed")]


# ── 계산 잠금과 자료 ──────────────────────────────────────────────────────────


def test_no_compute_lock_file_means_no_learning(bench: _Bench) -> None:
    """숙제의 잠금 파일이 없으면 만들지 않고 배우지 않는다. 날마다 한 번 알리고 셋째 밤에 건너뛴다.

    @doc: knowledge/semantic/design/EngineRetrain.md#94-단계-4의-코드
    """
    bench.places.homework_lock.unlink()
    for day in NIGHTS[:3]:
        assert bench.night(day).problem == "homework_lock_missing"
    assert not bench.places.homework_lock.exists() and bench.state.stage == "skipped"
    assert [code for _, code in bench.notices()] == ["homework_lock_missing"] * 4 and len(set(bench.notices())) == 4


def test_a_busy_night_ends_with_the_window(bench: _Bench) -> None:
    """숙제가 밤새 쥐고 있으면 창의 끝까지만 기다린다.

    @doc: knowledge/semantic/design/EngineRetrain.md#94-단계-4의-코드
    """
    with bench.places.homework_lock.open("r+") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        assert bench.night(NIGHTS[0]).problem == "no_compute_lock"
    assert bench.clock == _at(NIGHTS[1], 1) and not bench.places.retrain_wanted.exists() and bench.state.stage == "data"


def test_it_waits_for_the_evening_prices(bench: _Bench) -> None:
    """저녁 일봉이 끝난 뒤에 사본을 뜬다. 앞날의 표시나 미래의 표시는 끝난 것이 아니다.

    @doc: knowledge/semantic/design/EngineRetrain.md#94-단계-4의-코드
    """
    data = bench.places.data_dir
    now = _at(NIGHTS[0], 21)
    assert not evening_done(data, NIGHTS[0], now)
    _evening(data, dt.date(2027, 1, 1))
    assert not evening_done(data, NIGHTS[0], now)
    _evening(data, NIGHTS[1])
    assert not evening_done(data, NIGHTS[0], now)
    _evening(data, dt.date(2027, 1, 1))

    def later(found: _Bench) -> None:
        if found.clock >= _at(NIGHTS[0], 21, 10):
            _evening(data, NIGHTS[0])

    bench.child, bench.on_sleep = _finish, later
    assert bench.night(NIGHTS[0], evening=False).stage == "checked"
    assert bench.calls[0].at >= _at(NIGHTS[0], 21, 10)


@pytest.mark.parametrize(("spoil", "code"), [
    (lambda folder: (folder / "marketdata/daily_raw/KR/2026.parquet").unlink(), "raw_missing"),
    (lambda folder: (folder / "marketdata/daily_raw/KR/provisional.json").write_text(
        json.dumps({"version": 1, "days": {LAST.isoformat(): "kis"}})), "raw_provisional"),
    (lambda folder: (folder / "marketdata/index_daily/KR/KOSPI.parquet").unlink(), "index_missing"),
    (lambda folder: AdjustedDailyBarStore(folder).replace(KR, {STOCKS[0]: [AdjustedDay(day=LAST, bar=None)]}), "adjusted_missing"),
    (lambda folder: BackfillStatusLog(folder).write(
        KR, BackfillStatus(first_day=dt.date(2016, 1, 4), survivors_only=True)), "delisted_missing"),
    (lambda folder: (folder / "marketdata/security_group/KR/groups.json").write_text("{"), "data_unreadable"),
])
def test_unready_data_waits_and_skips_on_the_third_night(bench: _Bench, spoil, code: str) -> None:
    """지난달 끝까지 갖춰지지 않았으면 배우지 않고 다음 밤에 다시 보며, 셋째 밤에 그 까닭으로 건너뛴다.

    @doc: knowledge/semantic/design/EngineRetrain.md#94-단계-4의-코드
    """
    assert data_problem(bench.places.data_dir, LAST, dt.date(2016, 1, 4)) is None
    spoil(bench.places.data_dir)
    for day in NIGHTS[:2]:
        assert bench.night(day).problem == code and bench.state.stage == "data"
    bench.night(NIGHTS[2])
    assert (bench.state.stage, bench.state.reason) == ("skipped", code) and bench.calls == []


def test_an_unknown_calendar_never_learns(bench: _Bench) -> None:
    """휴장일 파일이 지난달의 해를 모르면 배울 끝을 믿지 않는다. 잠금은 쥔다.

    @doc: knowledge/semantic/design/EngineRetrain.md#94-단계-4의-코드
    """
    report = run_night(bench.places, holidays={2027: HOLIDAYS[2027]}, environ={}, now=bench.now, sleep=bench.sleep,
                       learner=bench.learner)
    assert report.problem == "holidays_unknown" and report.locked and bench.calls == []


def test_the_coverage_is_the_one_of_the_targets() -> None:
    """수정주가의 덮임 기준은 목표 명령의 것과 같다.

    @doc: knowledge/semantic/design/EngineRetrain.md#94-단계-4의-코드
    """
    from roboframework.experiments.targets import ADJUSTED_COVERAGE

    assert retrain_data.ADJUSTED_COVERAGE == float(ADJUSTED_COVERAGE)


def test_the_copy_has_only_what_learning_reads(tmp_path: Path) -> None:
    """학습이 읽는 파일만 뜨고, 그 사본만으로 시세가 열린다. 바뀌거나 더해진 파일이 있으면 어긋난 것이다.

    @doc: knowledge/semantic/design/EngineRetrain.md#94-단계-4의-코드
    """
    from roboframework.backtest.stored_data import StoredDailyMarketData

    data, target = tmp_path / "data", tmp_path / "work/data"
    _store(data)
    for name in ("daily_raw/KR/2015.parquet", "minute/KR/x.parquet", "flow/KR/investor/2026/00.parquet", "flow/KR/loan/2026/00.parquet",
                 "daily_raw/KR/.2026.parquet.tmp"):
        (data / "marketdata" / name).parent.mkdir(parents=True, exist_ok=True)
        (data / "marketdata" / name).write_text("x")
    files = copy_data(data, target, ("investor",))
    assert {name.split("/")[1] for name in files} == {"daily_raw", "daily_adjusted", "index_daily", "security_group", "backfill", "flow"}
    assert [name for name in files if "flow" in name] == ["marketdata/flow/KR/investor/2026/00.parquet"]
    assert not any("2015" in name or ".tmp" in name for name in files)
    assert StoredDailyMarketData(target, end=LAST).trading_days() == (LAST,) and copy_is_intact(target, files)
    (target / "marketdata/extra").write_text("x")
    assert not copy_is_intact(target, files)


def test_a_source_changing_during_the_copy_is_copied_again(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """뜨는 사이에 원본이 바뀌면 그 파일을 다시 뜬다. 끝없이 바뀌면 사본을 만들지 않는다. 디스크가 모자라면 뜨지 않는다.

    @doc: knowledge/semantic/design/EngineRetrain.md#94-단계-4의-코드
    """
    data, target = tmp_path / "data", tmp_path / "work/data"
    _store(data)
    path = data / "marketdata/index_daily/KR/CD91.parquet"
    real, left = retrain_data._copy_file, [2]

    def touched(source: Path, to: Path) -> str:
        found = real(source, to)
        if source == path and left[0] > 0:
            left[0] -= 1
            IndexCloseStore(data).update(KR, "CD91", {LAST: Decimal(left[0] + 1)})
        return found

    monkeypatch.setattr(retrain_data, "_copy_file", touched)
    files = copy_data(data, target, ())
    assert copy_is_intact(target, files) and IndexCloseStore(target).read(KR, "CD91", LAST, LAST) == {LAST: Decimal(1)}
    left[0] = 99
    with pytest.raises(CopyProblem, match="data_changing"):
        copy_data(data, target, ())
    assert not target.exists()
    with pytest.raises(CopyProblem, match="disk"):
        copy_data(data, target, (), free_bytes=lambda folder: 10)
    size = retrain_data.copy_size(data, ())
    assert size == sum(path.stat().st_size for path in target.rglob("*") if path.is_file()) or not target.exists()
    assert retrain_data.disk_is_enough(size, 2 * size) and not retrain_data.disk_is_enough(size, 2 * size - 1)


def test_a_broken_copy_skips_the_month(bench: _Bench) -> None:
    """사본이 어긋나면 배우지 않고 건너뛴다.

    @doc: knowledge/semantic/design/EngineRetrain.md#94-단계-4의-코드
    """
    bench.child = lambda found, call: ChildResult(3)
    bench.night(NIGHTS[0])
    with (bench.work / "data/marketdata/index_daily/KR/KOSPI.parquet").open("ab") as handle:
        handle.write(b"x")
    bench.night(NIGHTS[1])
    assert bench.state.reason == "copy_changed" and len(bench.calls) == 1 and not (bench.work / "data").exists()


def test_a_full_disk_skips_the_month(bench: _Bench) -> None:
    """사본을 뜰 디스크가 모자라면 뜨지 않고 그달을 건너뛴다.

    @doc: knowledge/semantic/design/EngineRetrain.md#94-단계-4의-코드
    """
    bench.free = 0
    assert bench.night(NIGHTS[0]).stage == "skipped" and bench.state.reason == "disk" and bench.calls == []


def test_the_next_month_tidies_an_unfinished_one(bench: _Bench) -> None:
    """마지막 밤에 꺼져 있어 덜 끝난 달은 다음 달에 건너뛴 것으로 적고, 사본과 배우던 것을 지운다.

    @doc: knowledge/semantic/design/EngineRetrain.md#94-단계-4의-코드
    """
    bench.child = lambda found, call: ChildResult(3)
    bench.night(NIGHTS[0])
    _advance(bench, 1)
    bench.night(dt.date(2027, 2, 1))
    assert bench.state.reason == "not_finished" and [item.name for item in bench.work.iterdir() if item.is_dir()] == []


# ── 자식과 남은 것 ────────────────────────────────────────────────────────────


def _alive(session: int) -> bool:
    try:
        os.killpg(session, 0)
    except ProcessLookupError:
        return False
    return True


def test_a_frozen_leftover_is_ended_with_its_group(tmp_path: Path) -> None:
    """부른 쪽만 죽고 언 채 남은 자식은 그 아래 프로세스까지 끝낸다. 잠금이 비었으면 적힌 번호를 건드리지 않는다.

    @doc: knowledge/semantic/design/EngineRetrain.md#94-단계-4의-코드
    """
    path = tmp_path / "child.lock"
    lock = os.open(path, os.O_RDWR | os.O_CREAT)
    fcntl.flock(lock, fcntl.LOCK_EX)
    code = "import subprocess, sys, time; subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)']); time.sleep(60)"
    child = subprocess.Popen([sys.executable, "-c", code], start_new_session=True, pass_fds=(lock,))
    try:
        note_session(lock, child.pid)
        os.close(lock)  # 부른 쪽이 사라졌다
        assert end_leftover(path)
        child.wait(timeout=10)
        assert not end_leftover(path)
        other = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"], start_new_session=True)
        try:
            path.write_text(str(other.pid))
            assert not end_leftover(path) and other.poll() is None
        finally:
            other.kill()
            other.wait()
    finally:
        if child.poll() is None:
            os.killpg(child.pid, 9)
            child.wait()


def test_a_night_ends_the_leftover_of_a_dead_run_first(bench: _Bench) -> None:
    """부른 쪽만 죽고 언 자식이 계산 잠금까지 쥐고 있어도, 다음 부름이 그것을 끝내고 이어 배운다.

    @doc: knowledge/semantic/design/EngineRetrain.md#94-단계-4의-코드
    """
    bench.work.mkdir(parents=True)
    locks = [os.open(path, os.O_RDWR | os.O_CREAT) for path in (bench.places.homework_lock, bench.work / "child.lock")]
    for lock in locks:
        fcntl.flock(lock, fcntl.LOCK_EX)
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"], start_new_session=True, pass_fds=locks)
    try:
        note_session(locks[1], child.pid)
        for lock in locks:
            os.close(lock)
        bench.child = _finish
        assert bench.night(NIGHTS[0]).stage == "checked"
        assert child.wait(timeout=10) == -9
    finally:
        if child.poll() is None:
            child.kill()
            child.wait()


def test_the_gate_and_the_copy_are_seen_again_before_the_call(bench: _Bench, monkeypatch: pytest.MonkeyPatch) -> None:
    """저녁 일봉을 기다리는 사이 관문이 닫히면 부르지 않는다. 뜬 사본이 온전하지 않으면 쓰지 않는다. 부르는 동안에는
    상태에 도는 중이라고 적혀 있다.

    @doc: knowledge/semantic/design/EngineRetrain.md#94-단계-4의-코드
    """
    real = copy_data

    def spoiled(source: Path, target: Path, datasets, **kwargs):
        found = real(source, target, datasets, **kwargs)
        (target / "marketdata/index_daily/KR/KOSPI.parquet").unlink()
        return found

    monkeypatch.setattr(retrain, "copy_data", spoiled)
    assert bench.night(NIGHTS[0]).problem == "index_missing" and bench.state.stage == "data"
    monkeypatch.setattr(retrain, "copy_data", real)

    def child(found: _Bench, call: SimpleNamespace) -> ChildResult:
        assert found.state.running is not None
        return ChildResult(3)

    bench.child = child
    assert bench.night(NIGHTS[1]).problem == "paused" and bench.state.running is None

    def closing(source: Path, *args, **kwargs):
        (bench.places.trade_gate_dir / "trade_gate.json").unlink()
        return copy_is_intact(source, *args, **kwargs)

    monkeypatch.setattr(retrain, "copy_is_intact", closing)
    bench.night(NIGHTS[2])
    assert len(bench.calls) == 1 and bench.state.reason == "gate_missing"


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="run_child measures memory in Linux's /proc and refuses without it")
def test_run_child_ends_the_whole_group_when_asked() -> None:
    """비키라는 물음이 참이 되거나 시각을 넘기면 언 자식을 세션째 끝낸다.

    @doc: knowledge/semantic/design/EngineRetrain.md#94-단계-4의-코드
    """
    sessions: list[int] = []
    code = "import subprocess, sys, time; subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)']); time.sleep(60)"
    now = dt.datetime.now(dt.UTC)
    for deadline, stop, why in ((now + dt.timedelta(hours=1), lambda: True, "stopped"), (now, lambda: False, "overrun")):
        found = run_child([sys.executable, "-c", code], {}, (), deadline, stop=stop, started=sessions.append)
        assert found.killed == why
    until = time.monotonic() + 5
    while any(_alive(session) for session in sessions) and time.monotonic() < until:
        time.sleep(0.05)
    assert not any(_alive(session) for session in sessions)


# ── 등록과 벽 ─────────────────────────────────────────────────────────────────


def test_the_registration_is_read_like_the_morning_targets(tmp_path: Path) -> None:
    """가리키는 파일과 정책을 아침의 목표와 같은 함수로 읽고 배우기에 쓸 칸을 준다. 어긋나면 ValueError, 없으면 None.

    @doc: knowledge/semantic/design/EngineRetrain.md#94-단계-4의-코드
    """
    from roboframework.experiments.allocation import TRIAL_FORMAT, AllocationSetting
    from roboframework.experiments.live_allocation import policy_fingerprint
    from roboframework.experiments.policy_test import PolicyTestRequest

    research = tmp_path / "research"
    places = RetrainPlaces(root=tmp_path / "t", data_dir=tmp_path / "d", journal_dir=research / "journal",
                           allocation_dir=research / "allocations", settings_file=tmp_path / "s", agents_dir=tmp_path / "a")
    assert read_registered(places, NIGHTS[0]) is None
    setting = AllocationSetting(rule="grpo", portfolios=_portfolios(), values={"hidden": "8"})
    request = PolicyTestRequest(setting=setting, seed_count=3)
    test_id = request.id("e" * 64, "r" * 64)
    trial = places.allocation_dir / "000005"
    trial.mkdir(parents=True)
    (trial / "proposal.json").write_text(json.dumps({
        "format_version": 1, "experiment_id": setting.id, "reason": "r", "parent": None, "proposed_by": "user",
        "started_at": "2026-12-01T00:00:00+00:00", "settings_id": "r" * 64, "settings": {}, "quarter": "2026Q4",
        "experiment": {"format": TRIAL_FORMAT, "setting": setting.to_document(),
                       "predictions": {"number": 1, "experiment_id": "e" * 64}}}))
    (trial / "result.json").write_text(json.dumps({
        "format_version": 1, "status": "succeeded", "finished_at": "2026-12-01T01:00:00+00:00", "seconds": 1.0,
        "result": {"comparison": None, "folds": []}, "error": None}))
    folder = places.live / "policies/base-0123456789ab"
    (folder / "seeds/0/policy").mkdir(parents=True)
    from roboframework.models.allocation_policy import POLICY_FILE, WEIGHTS_FILE

    files = {POLICY_FILE: b"p", WEIGHTS_FILE: b"w"}
    for name, content in files.items():
        (folder / "seeds/0/policy" / name).write_bytes(content)
    deploy = {
        "format": "roboframework.deploy-policy", "format_version": 1, "rounds": 50, "seeds": [0, 1, 2],
        "based_on": {"test_id": test_id, "test_folder": str(research / "policy_tests" / test_id[:12]), "early_passed": True,
                     "late_passed": True, "early_data": {"start": "2016-01-04"}},
        "setting": setting.to_document(), "setting_id": setting.id, "training": {"start": "2020-01-02", "end": "2026-11-30"},
        "policy": "seeds/0/policy", "source": {"allocation_trial": 5, "settings_id": "r" * 64, "trial_count": 1,
                                               "prediction": {"attempt": 1, "experiment_id": "e" * 64}}}
    (folder / "deploy.json").write_text(json.dumps(deploy))
    pointer = {"format": "roboframework.policy-pointer", "format_version": 1, "account": "paper", "policy": "base-0123456789ab",
               "prediction": {"attempt": 1, "experiment_id": "e" * 64, "settings_id": "r" * 64, "roll_start": "2026-10-01"},
               "fingerprint": policy_fingerprint(files), "test_id": test_id, "setting_id": setting.id,
               "training_end": "2026-11-30", "month": "2026-12", "changed_at": "2026-12-01T18:10:00+09:00",
               "changed_by": "register", "stage": "settled", "used_from": "2026-12-02", "registered_from": "2026-12-02",
               "base": "base-0123456789ab", "judged_month": None, "request": None, "previous": None}
    (places.live / "current.json").write_text(json.dumps(pointer))
    found = read_registered(places, NIGHTS[0])
    assert found is not None
    assert (found.trial, found.attempt, found.test_id, found.rounds, found.seeds) == (5, 1, test_id, 50, (0, 1, 2))
    assert found.early_start == dt.date(2016, 1, 4) and found.settings_id == "r" * 64
    for name, value in (("rounds", 0), ("seeds", [0, 1])):
        (folder / "deploy.json").write_text(json.dumps({**deploy, name: value}))
        with pytest.raises(ValueError):
            read_registered(places, NIGHTS[0])


def _portfolios():
    from tests.unit.roboframework.experiments.test_live_allocation import PORTFOLIOS

    return PORTFOLIOS


def test_the_agents_know_nothing_of_the_retraining() -> None:
    """에이전트의 다른 모듈은 다시 학습의 모듈을 가져오거나 부르지 않고 그 폴더의 이름도 모른다. 어느 자식의 허락 목록에도
    그 폴더가 없다. 다시 학습의 모듈은 LLM과 에이전트의 보기를 만들지 않는다.

    @doc: knowledge/semantic/design/EngineRetrain.md#94-단계-4의-코드
    """
    folder = Path(roboframework.agents.__file__).parent
    own = {file.stem for file in folder.glob("retrain*.py")}
    assert {"retrain", "retrain_judge", "retrain_change", "retrain_pointer"} <= own
    for file in sorted(folder.rglob("*.py")):
        code = file.read_text(encoding="utf-8")
        names = set()
        for node in ast.walk(ast.parse(code)):
            if isinstance(node, ast.Import):
                names |= {alias.name for alias in node.names}
            elif isinstance(node, ast.ImportFrom):
                names |= {f"{node.module or ''}.{alias.name}" for alias in node.names}
            elif isinstance(node, ast.Constant) and isinstance(node.value, str) and "\n" not in node.value:
                names.add(node.value)
        words = {part for name in names for part in name.replace("/", ".").split(".")}
        if file.stem in own:
            assert not any(name.startswith("roboframework.llm") for name in names), file.name
            assert not {"view", "model_view", "trade_view", "weekly", "journal_view"} & words, file.name
        else:
            assert not (own - {"retrain"}) & words, file.name
            assert not any(name.endswith("agents.retrain") for name in names), file.name
            # 이름을 아는 곳은 자식에게 넘기지 않는 목록뿐이다.
            assert "ROBOFRAMEWORK_RETRAIN" not in code or file.name == "env.py", file.name
    assert not any("RETRAIN" in name for names in (*AGENT_ENV.values(), BASE_ENV) for name in names)


def test_states_are_checked(bench: _Bench) -> None:
    """다른 달의 상태나 모르는 칸, 배우는 데 필요한 것이 빠진 상태는 깨진 것이다.

    @doc: knowledge/semantic/design/EngineRetrain.md#94-단계-4의-코드
    """
    good = MonthState(month="2027-01", training_end="2026-12-30", stage="training", test_id=TEST_ID, files={"a": "b"}, trial_count=0)
    write_month(bench.places, good)
    assert bench.state == good
    text = json.loads((bench.work / "state.json").read_text())
    for changed in ({"month": "2027-02"}, {"more": 1}, {"files": None}, {"stage": "added"}, {"died": True}, {"reason": "x"}):
        (bench.work / "state.json").write_text(json.dumps({**text, **changed}))
        with pytest.raises(AgentFileError):
            read_month(bench.places, "2027-01")
    assert closed_gate(bench.places, bench.registered, _at(NIGHTS[0], 21)) is None


# ── 진짜 deploy-policy의 죽음 ─────────────────────────────────────────────────


def _dying_prices(folder: str | Path, *, end: dt.date, **_: object):
    """씨앗 8이 첫 바퀴를 마친 뒤 `kill`이 있는 동안 그 프로세스를 SIGKILL로 죽이는 시세."""
    import signal

    from tests.unit.roboframework.experiments.test_deploy_steps import END, _Short

    assert end == END
    prices, work = _Short(END), Path(folder).parent
    answer = prices.quotes

    def quotes(day: dt.date):
        if (work / "kill").exists() and (work / "deploy/seeds/8/rounds.jsonl").exists() and os.getpid() != int((work / "kill").read_text()):
            os.kill(os.getpid(), signal.SIGKILL)
        return answer(day)

    prices.quotes = quotes
    return prices


def test_a_killed_seed_of_the_real_command_is_a_death_and_goes_on(
    bench: _Bench, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capfd: pytest.CaptureFixture
) -> None:
    """진짜 `deploy-policy`에서 씨앗 하나가 죽으면(종료 1) 그달을 닫지 않고 죽음 하나로 세고, 다음 밤에 마친 바퀴부터 이어 다
    배운다. 같은 걸음에서 세 번 죽으면 건너뛴다. 시세만 가짜이고 예측과 배우기는 진짜다.

    @doc: knowledge/semantic/design/EngineRetrain.md#94-단계-4의-코드
    """
    pytest.importorskip("torch")
    from roboframework.experiments import cli
    from roboframework.experiments.journal import ExperimentJournal
    from tests.unit.roboframework.experiments import test_policy_test as base
    from tests.unit.roboframework.experiments.test_deploy_steps import END, SETTING, Nights

    monkeypatch.undo()
    monkeypatch.syspath_prepend(str(Path(__file__).parents[4]))
    settings = ResearchSettings.from_json(bench.places.settings_file.read_text())
    root = tmp_path / "real"
    root.mkdir()
    from roboframework.features import PartChoice
    from roboframework.models import Experiment

    def experiment() -> Experiment:
        return Experiment(
            training_days=30, validation_days=30, universe=PartChoice("top_trading_value", {"days": 5, "size": 20}),
            features=(PartChoice("momentum", {"days": 9, "skip_days": 1}), PartChoice("trading_value", {"days": 5})),
            target=PartChoice("forward_return", {"horizon_days": 5}),
            architecture=PartChoice("rank_linear_with_average", {"uses_market_trend": False}))

    nights = Nights(root, replace(settings, holding_count=3, tranche_count=2), experiment, monkeypatch)
    (root / "settings.json").write_text(nights.command.research.to_json())
    (root / "homework").mkdir()
    (root / "homework/compute.lock").write_text("")
    bench.places = replace(bench.places, root=root / "trusted", journal_dir=root / "journal", settings_file=root / "settings.json",
                           allocation_dir=root / "allocations")
    bench.places.root.mkdir()
    bench.registered = replace(bench.registered, trial=nights.command.trial, attempt=1, test_id=nights.test_id,
                               test_folder=nights.place, rounds=3, seeds=(7, 8), setting_id=SETTING.id,
                               settings_id=nights.command.research.id)
    month = "2021-04"
    work = bench.places.work(month)
    monkeypatch.setattr(retrain, "read_registered", lambda places, day: bench.registered)
    monkeypatch.setattr(retrain, "data_problem", lambda *_: None)
    monkeypatch.setattr(retrain, "external_datasets", lambda experiment: ())
    monkeypatch.setattr(retrain, "copy_data", lambda source, target, *_, **__: target.mkdir(parents=True, exist_ok=True) or {})
    monkeypatch.setattr(cli, "StoredDailyMarketData", _dying_prices)
    monkeypatch.setattr(cli, "check_early_days", lambda *_, **__: SimpleNamespace(to_document=lambda: base.FULL))
    monkeypatch.setattr("tests.unit.roboframework.agents.test_retrain.HOLIDAYS", {2021: frozenset({dt.date(2021, 3, 31)})})
    codes = []

    def real(found: _Bench, call: SimpleNamespace) -> ChildResult:
        argv = call.argv[3:]
        # 가짜 시계의 밤은 지난 때라 멈출 때만 먼 앞날로 준다.
        argv[argv.index("--stop-at") + 1] = "2999-01-01T00:00:00+00:00"
        codes.append(cli.main(argv))
        return ChildResult(codes[-1])

    bench.child = real
    first = dt.date(2021, 4, 1)
    gate = bench.places.trade_gate_dir / "trade_gate.json"
    gate.write_text(gate.read_text().replace("2026-12-20", "2021-03-20"))
    work.mkdir(parents=True)
    (work / "kill").write_text(str(os.getpid()))
    assert bench.night(first).problem == "exit:1" and codes == [1], capfd.readouterr().err
    state = read_month(bench.places, month)
    assert (state.stage, state.died, state.training_end) == ("training", 1, END.isoformat())
    done = retrain.learned_steps(work / "deploy")[1]
    assert done["8"] >= 1
    kept = work.with_name("kept")
    subprocess.run(["cp", "-r", str(work), str(kept)], check=True)
    (work / "kill").unlink()
    assert bench.night(dt.date(2021, 4, 2)).stage == "checked" and codes == [1, 0]
    assert json.loads((work / "deploy/deploy.json").read_text())["seeds"] == [7, 8]
    # 계속 죽으면 세 번까지다.
    subprocess.run(["rm", "-rf", str(work)], check=True)
    kept.rename(work)
    for day in (dt.date(2021, 4, 2), dt.date(2021, 4, 5), dt.date(2021, 4, 6)):
        if not read_month(bench.places, month).ended:
            bench.night(day)
    state = read_month(bench.places, month)
    assert (state.stage, state.reason) == ("skipped", "died") and set(codes[2:]) == {1}
    assert ExperimentJournal(bench.places.journal_dir).count() == state.trial_count


# ── 일찍 불림, 알림을 쓰지 못함, 늦는 자료 ───────────────────────────────────


@pytest.mark.parametrize(("minute", "waits"), [(45, True), (54, True), (44, False)])
def test_a_few_minutes_early_waits_for_the_window(bench: _Bench, minute: int, waits: bool) -> None:
    """20:55보다 10분 안으로 일찍 불리면 잠금을 쥐고 기다렸다가 창이 열리면 배운다. 더 일찍이면 끝낸다.

    @doc: knowledge/semantic/design/EngineRetrain.md#94-단계-4의-코드
    """
    bench.child = _finish
    held = []
    bench.on_sleep = lambda found: held.append(hold_retrain_lock(found.places.journal_dir))
    report = bench.night(NIGHTS[0], minute=minute)
    if waits:
        assert report.locked and report.stage == "checked" and bench.calls[0].at == _at(NIGHTS[0], 20, 55)
        assert bench.clock == _at(NIGHTS[1], 1) and set(held) == {None}
    else:
        assert report.result == "not_tonight" and bench.calls == [] and held == []


@pytest.mark.parametrize("how", ["broken", "full"])
def test_an_unwritable_notice_never_shortens_the_lock(bench: _Bench, monkeypatch: pytest.MonkeyPatch, how: str) -> None:
    """알릴 일이 깨졌거나 디스크가 꽉 차 적지 못해도 `retrain.lock`은 창의 끝까지 쥔다.

    @doc: knowledge/semantic/design/EngineRetrain.md#94-단계-4의-코드
    """
    (bench.places.trade_gate_dir / "trade_gate.json").unlink()
    if how == "broken":
        (bench.places.root / "notices.jsonl").write_text("{broken\n{}\n")
    else:
        def full(*_: object) -> None:
            raise OSError(errno.ENOSPC, "No space left on device")

        monkeypatch.setattr(retrain_state, "append_line", full)
        monkeypatch.setattr(retrain_state, "write_json", full)
    held = []
    bench.on_sleep = lambda found: held.append(hold_retrain_lock(found.places.journal_dir))
    report = bench.night(NIGHTS[0])
    assert report.locked and report.problem.startswith("error:") and bench.calls == []
    assert bench.clock == _at(NIGHTS[1], 1) and set(held) == {None}


def test_late_data_is_waited_for(bench: _Bench) -> None:
    """늦게 올 수 있는 자료는 창의 끝까지 5분마다 다시 보고, 갖춰지면 같은 밤에 배운다.

    @doc: knowledge/semantic/design/EngineRetrain.md#94-단계-4의-코드
    """
    closes = IndexCloseStore(bench.places.data_dir)
    for file in (bench.places.data_dir).rglob("*KOSPI*"):
        file.unlink()
    bench.child = _finish

    def later(found: _Bench) -> None:
        if found.clock >= _at(NIGHTS[0], 22):
            closes.update(KR, "KOSPI", {LAST: Decimal(3000)})

    bench.on_sleep = later
    assert bench.night(NIGHTS[0]).stage == "checked"
    assert _at(NIGHTS[0], 22) <= bench.calls[0].at <= _at(NIGHTS[0], 22, 5) and bench.state.problems == {}


def test_a_lasting_data_problem_gives_up_the_night_at_once(bench: _Bench, monkeypatch: pytest.MonkeyPatch) -> None:
    """폐지 채움처럼 사람이 고쳐야 하는 탈이면 한 번만 보고 그 밤을 그만둔다. 계산 잠금은 놓고 `retrain.lock`은 끝까지 쥔다.

    @doc: knowledge/semantic/design/EngineRetrain.md#94-단계-4의-코드
    """
    looks = []
    monkeypatch.setattr(retrain, "data_problem", lambda *_: looks.append(bench.clock) or "delisted_missing")

    def free(found: _Bench) -> None:
        with found.places.homework_lock.open("r+") as handle:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)

    bench.on_sleep = free
    report = bench.night(NIGHTS[0])
    assert report.problem == "delisted_missing" and len(looks) == 1 and bench.clock == _at(NIGHTS[1], 1)


# ── 검사(4절) ─────────────────────────────────────────────────────────────────


def test_the_check_reads_the_copy_and_ends_the_learning(bench: _Bench) -> None:
    """다 배우면 같은 밤에 사본에서 쓰던 정책과 함께 굴려 비중만 보고, 지나면 검사한 날과 잰 값을 적고 사본을 지운다. 검사의 자식은
    계좌와 다시 학습의 폴더를 모른다. 크게 달라진 것은 막지 않고 적기만 한다.

    @doc: knowledge/semantic/design/EngineRetrain.md#94-단계-4의-코드
    """
    bench.child = _finish
    bench.check = lambda found, call: ChildResult(0, output=json.dumps(
        {**CHECKED, "max_weight_gap": 0.21, "mean_difference": 0.51}))
    assert bench.night(NIGHTS[0]).stage == "checked"
    (call,) = bench.checks
    given = {call.argv[at]: call.argv[at + 1] for at in range(5, len(call.argv), 2)}
    assert call.argv[3:5] == ["roll", str(bench.work / "deploy")]
    assert given["--data-dir"] == str(bench.work / "data") and given["--used"] == str(bench.registered.folder)
    assert given["--end"] == LAST.isoformat() and "ROBOFRAMEWORK_TRADING_DIR" not in call.env
    assert bench.state.check == {"fingerprint": "f" * 64, "on": "2027-01-04", "max_weight_gap": 0.21, "mean_difference": 0.51,
                                 "flags": ["wide_seeds", "big_change"]}
    assert bench.night(NIGHTS[1]).stage == "checked" and len(bench.checks) == 1 and len(bench.calls) == 1


def test_a_policy_that_fails_the_check_closes_the_month(bench: _Bench) -> None:
    """틀린 비중이면 그달을 닫고 알린다. 새 정책은 사람이 보게 남는다.

    @doc: knowledge/semantic/design/EngineRetrain.md#94-단계-4의-코드
    """
    bench.child = _finish
    bench.check = lambda found, call: ChildResult(0, output=json.dumps({"problem": "bad_weights"}))
    assert bench.night(NIGHTS[0]).stage == "closed"
    assert bench.notices() == [("closed:2027-01", "check:bad_weights")] and (bench.work / "deploy/deploy.json").exists()


def test_a_dying_check_is_tried_again_and_not_forever(bench: _Bench) -> None:
    """검사가 죽거나 멎으면 다음 살핌에 다시 하고 세 번이면 건너뛴다. 저녁의 살핌도 남은 검사를 한다. 다시 배우지 않는다.

    @doc: knowledge/semantic/design/EngineRetrain.md#94-단계-4의-코드
    """
    bench.child = _finish
    bench.check = lambda found, call: ChildResult(-9, "overrun")
    assert bench.night(NIGHTS[0]).problem == "check:overrun" and bench.state.stage == "trained"
    bench.check = lambda found, call: ChildResult(0, output="not json")
    assert bench.evening(NIGHTS[1]).problem == "check:0" and bench.state.died == 2
    kept = (bench.work / "state.json").read_text()
    assert bench.night(NIGHTS[1]).stage == "skipped" and bench.state.reason == "died" and len(bench.calls) == 1
    (bench.work / "state.json").write_text(kept)
    (bench.work / "data").mkdir(exist_ok=True)
    assert bench.evening(NIGHTS[2]).stage == "closed" and bench.state.reason == "check:changed"  # 사본이 다르다


def test_the_evening_only_watches(bench: _Bench) -> None:
    """저녁의 살핌은 18:00~20:55에만 하고, 배우지 않고, `retrain.lock`을 쥐지 않으며, 관문이 닫힌 것을 보면 그달을 닫는다.

    @doc: knowledge/semantic/design/EngineRetrain.md#94-단계-4의-코드
    """
    assert bench.evening(NIGHTS[0], hour=17, minute=59).result == "not_now"
    assert bench.evening(NIGHTS[0], hour=20, minute=55).result == "not_now"
    assert bench.evening(NIGHTS[0]).result == "done" and bench.state is None and bench.clock == _at(NIGHTS[0], 18, 10)
    bench.child = lambda found, call: ChildResult(3)
    bench.night(NIGHTS[0])
    bench.evening(NIGHTS[1])
    assert len(bench.calls) == 1 and bench.state.stage == "training"
    _gate(bench.places, two=False)
    assert bench.evening(NIGHTS[1]).stage == "closed" and bench.notices() == [("gate", "layer2_not_passed")]


def test_the_night_waits_for_a_late_evening_to_leave(bench: _Bench) -> None:
    """잠들었다 깬 저녁의 살핌이 `run.lock`을 아직 쥐고 있으면 물러나기를 기다렸다가 밤의 일을 한다. 10분이 지나도 쥐고 있으면
    `busy`다.

    @doc: knowledge/semantic/design/EngineRetrain.md#94-단계-4의-코드
    """
    bench.child = _finish
    other = os.open(bench.places.root / "run.lock", os.O_RDWR | os.O_CREAT, 0o600)
    fcntl.flock(other, fcntl.LOCK_EX)
    assert bench.night(NIGHTS[0]).result == "busy" and bench.clock == _at(NIGHTS[0], 21, 5)

    def leave(found: _Bench) -> None:
        if found.clock >= _at(NIGHTS[0], 20, 57):
            fcntl.flock(other, fcntl.LOCK_UN)

    bench.on_sleep = leave
    report = bench.night(NIGHTS[0])
    os.close(other)
    assert report.locked and report.stage == "checked" and bench.clock == _at(NIGHTS[1], 1)


def test_a_late_evening_leaves_at_once(bench: _Bench) -> None:
    """저녁의 검사 가운데 잠들었다 깨면 남은 일을 하지 않고 곧 물러난다. 저녁의 계산은 저녁 일봉(20:30) 앞에 끝난다.

    @doc: knowledge/semantic/design/EngineRetrain.md#94-단계-4의-코드
    """
    bench.child = _finish
    bench.check = lambda found, call: ChildResult(-9, "overrun")
    bench.night(NIGHTS[0])

    def sleepy(found: _Bench, call: SimpleNamespace) -> ChildResult:
        assert call.deadline == _at(NIGHTS[1], 20, 25)
        found.clock = _at(NIGHTS[1], 21, 3)
        return ChildResult(-9, "overrun")

    bench.check = sleepy
    assert bench.evening(NIGHTS[1]).problem == "check:overrun" and bench.clock == _at(NIGHTS[1], 21, 3)
