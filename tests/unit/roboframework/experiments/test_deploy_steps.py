"""운용할 정책을 밤에 나눠 배우기: 끊었다 잇기, 씨앗마다의 프로세스, 자료의 끝, 이어도 되는지의 검사.

@doc: knowledge/semantic/design/Experiments.md#8-테스트
"""

import errno
import functools
import importlib.util
import json
import os
import random
import shutil
import signal
import subprocess
import sys
import time
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from xgboost.core import XGBoostError

from roboframework.backtest import MissingIndexError, MissingMarketDataError, ResearchSettings
from roboframework.experiments import AllocationSetting, PortfolioChoice, cli, deploy_steps, grpo, policy_test
from roboframework.experiments.deploy_steps import (
    DeployPlan,
    StepFailed,
    deploy_progress,
    keep_predictions,
    read_kept_predictions,
)
from roboframework.experiments.grpo import TrainingPaused
from roboframework.experiments.policy_test import DEPLOY_FILE, TEST_FILE, PolicyMismatch, PolicyTestRequest
from roboframework.experiments.trade_gate import TrainingNotAllowed
from roboframework.market import AssetClass, Instrument, Market
from roboframework.models.devices import DeviceError
from roboframework.storage import StorageError
from tests.unit.roboframework.backtest.conftest import FakeMarketData
from tests.unit.roboframework.experiments import test_policy_test as base

needs_torch = pytest.mark.skipif(importlib.util.find_spec("torch") is None, reason="PyTorch is not installed")
END = date(2021, 3, 30)
LATER = date(2021, 5, 27)
SEEDS = ("7", "8")
SETTING = AllocationSetting(
    rule="grpo",
    values={"group_size": "2", "rounds": "3", "learning_rate": "0.01", "episode_days": "10", "validation_days": "5"},
    portfolios={"wide": PortfolioChoice(strategy="market_wide"), "top": PortfolioChoice(strategy="top_inverse_volatility")},
    seed=7,
    rebalance_days=10,
)


class _Short(FakeMarketData):
    """2019년 8월부터 last까지, 저마다 다르게 흔들리는 여덟 종목의 시세. changed_after 뒤의 가격만 다르게 할 수 있다."""

    def __init__(self, last: date, changed_after: date | None = None) -> None:
        days = [day for day in base._weekdays(date(2019, 8, 1), last) if base._is_open(day)]
        prices = {}
        for number in range(8):
            chance = random.Random(number)
            value, rows = 10_000.0 * (number + 1), []
            for day in days:
                change = 1 + chance.gauss(0, 0.02)
                if changed_after is not None and day > changed_after:
                    change = 0.97
                rows.append((round(value), round(value * change)))
                value *= change
            prices[Instrument(market=Market.KR, symbol=f"{number + 1:06d}", asset_class=AssetClass.STOCK)] = rows
        kospi = [round(300 * (1.01 if number % 3 else 0.985) ** (number % 40)) for number in range(len(days))]
        super().__init__(prices, named={"KOSPI200": kospi})
        self.days = tuple(days)
        self.quotes = functools.cache(self.quotes)  # type: ignore[method-assign]


class _Dying(_Short):
    """씨앗 8의 첫 바퀴가 남은 뒤 시세를 처음 물은 프로세스를 SIGKILL로 죽인다."""

    def __init__(self, folder: Path) -> None:
        super().__init__(END)
        answer = self.quotes

        def quotes(day: date) -> Any:
            if (folder / "seeds" / "8" / "rounds.jsonl").exists() and not (folder / "died").exists():
                (folder / "died").touch()
                os.kill(os.getpid(), signal.SIGKILL)
            return answer(day)

        self.quotes = quotes  # type: ignore[method-assign]


class Nights:
    """통과한 시험이 있는 기록 폴더와, 진짜 작은 예측·GRPO로 돌리는 deploy-policy.

    @doc: knowledge/semantic/design/Experiments.md#8-테스트
    """

    def __init__(self, root: Path, research: ResearchSettings, experiment: Any, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(base, "REAL", SETTING)
        self.command = base.Command(root, research, experiment)
        source = self.command.journal.read(1)
        request = PolicyTestRequest(setting=SETTING, seed_count=2)
        self.test_id = request.id(source.experiment_id, self.command.research.id)
        self.place = root / "policy_tests" / self.test_id[:12]
        self.place.mkdir(parents=True)
        (self.place / TEST_FILE).write_text(
            json.dumps(
                {
                    "format": "roboframework.policy-test", "id": self.test_id, "passed": True, "why": None,
                    "early": {"passed": True}, "late": {"passed": True, "holdout_attempt_count": 1},
                    "early_data": base.FULL, "setting_id": SETTING.id, "seeds": [7, 8], "rounds": {"chosen": 3},
                    "settings_id": self.command.research.id,
                }
            ),
            encoding="utf-8",
        )  # fmt: skip
        self.root = root

    def run(self, name: str | None = None, *, load: Any = None, **options: Any) -> dict[str, Any]:
        plan = options.pop("plan", {})
        if name is not None:
            plan = {"output_dir": self.root / name} | plan
        return self.command.run(
            deploy=True, rounds=3, plan=DeployPlan(**plan), train=policy_test.train_policy,
            load_data=load or functools.partial(_Short, END), run_in_process=lambda work: work(), **options,
        )  # fmt: skip

    def policies(self, folder: Path) -> dict[str, bytes]:
        return {
            f"{seed}/{path.name}": path.read_bytes()
            for seed in SEEDS
            for path in sorted((folder / "seeds" / seed / "policy").iterdir())
        }


@pytest.fixture
def nights(tmp_path: Path, settings: ResearchSettings, experiment: Any, monkeypatch: pytest.MonkeyPatch) -> Nights:
    """작은 시세와 통과한 시험.

    @doc: knowledge/semantic/design/Experiments.md#8-테스트
    """
    return Nights(tmp_path, settings, experiment, monkeypatch)


def _plain(document: dict[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in document.items() if key != "finished_at"}


FIXED = {"data_end": END, "trial_count": 1}
FAR = datetime(2999, 1, 1, tzinfo=UTC)
NIGHT = datetime(2030, 1, 1, tzinfo=UTC)


class _Clock(datetime):
    """멈춘 시계. 다음 걸음이 1마이크로초 안에 끝날 수는 없으므로 부를 때마다 한 걸음씩 나아간다."""

    @classmethod
    def now(cls, tz: object = None) -> datetime:
        return NIGHT


@pytest.fixture
def stopped_clock(monkeypatch: pytest.MonkeyPatch) -> None:
    """걸음의 시각을 재는 시계를 멈춘다.

    @doc: knowledge/semantic/design/Experiments.md#8-테스트
    """
    monkeypatch.setattr(grpo, "datetime", _Clock)
    monkeypatch.setattr(deploy_steps, "datetime", _Clock)


@pytest.fixture
def importable(monkeypatch: pytest.MonkeyPatch) -> None:
    """새 프로세스가 이 시험의 함수와 시세를 찾게 한다(spawn은 부모의 sys.path를 물려준다).

    @doc: knowledge/semantic/design/Experiments.md#8-테스트
    """
    monkeypatch.syspath_prepend(str(Path(__file__).parents[4]))


SHORT_NIGHT = FIXED | {"stop_at": NIGHT + timedelta(microseconds=1)}


@needs_torch
def test_many_nights_make_the_same_policy(nights: Nights, stopped_clock: None) -> None:
    """부를 때마다 한 걸음씩 나아가고, 몇 번을 끊어도 한 번에 배운 것과 정책이 바이트까지 같다.

    @doc: knowledge/semantic/design/Experiments.md#551-두-구간-시험과-운용할-정책
    """
    whole = nights.run()
    seen = []
    while len(seen) < 30:
        found = nights.run("nights", plan=SHORT_NIGHT)
        if "paused" not in found:
            break
        seen.append((found["progress"]["predicted_to"], tuple(found["progress"]["rounds_done"].values())))
        # 멈춘 폴더에는 다 배운 표시가 없다.
        assert not (nights.root / "nights" / DEPLOY_FILE).exists()
    predicted = [item for item, rounds in seen if not rounds]
    assert predicted == sorted(set(predicted)) and len(predicted) == 4
    # 마지막 예측 묶음은 다 되어 바로 배우기로 넘어가고, 씨앗 7을 마친 부름이 씨앗 8의 첫 바퀴로 넘어간다.
    assert [rounds for _, rounds in seen if rounds] == [(1,), (2,), (3, 1), (3, 2), (3, 3)]
    assert nights.policies(nights.root / "nights") == nights.policies(nights.place / "deploy")
    assert _plain(found) == _plain(whole)
    # 선택을 주지 않은 부름은 잇는 데 쓰는 것을 남기지 않는다.
    names = {path.name for path in (nights.place / "deploy").rglob("*")}
    assert names == {DEPLOY_FILE, "seeds", "7", "8", "policy", "rounds.jsonl", "policy.json", "weights.safetensors"}

    # 다 배운 폴더는 시세를 읽지도 배우지도 않고 그 기록을 낸다. S64의 표시는 그때도 본다.
    def refuse(*_: object) -> Any:
        raise AssertionError("nothing is read again")

    assert nights.run("nights", plan=SHORT_NIGHT, load=refuse) == found
    assert nights.run("nights", plan=FIXED, load=refuse) == found
    with pytest.raises(ValueError, match="not allowed"):
        nights.run("nights", plan=SHORT_NIGHT, before_training=base._refuse)


@needs_torch
def test_a_paused_run_goes_on_in_other_processes(
    nights: Nights, stopped_clock: None, importable: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """차례로 배우다 멈춘 것을 씨앗마다 새 프로세스에서 이어도 정책과 기록이 같다.

    @doc: knowledge/semantic/design/Experiments.md#551-두-구간-시험과-운용할-정책
    """
    whole = nights.run()
    found: dict[str, Any] = {}
    for _ in range(6):
        found = nights.run("apart", plan=SHORT_NIGHT)
    assert found["progress"]["rounds_done"] == {"7": 2}
    # 배우던 씨앗 하나가 바퀴 가운데에서 죽으면 거절이 아니라 죽음이고, 마친 바퀴는 남는다.
    folder = nights.root / "apart"
    options = {"plan": FIXED | {"stop_at": FAR, "parallel_seeds": 2}}
    with pytest.raises(StepFailed, match="the training process ended without a result, exit code -9"):
        nights.run("apart", load=functools.partial(_Dying, folder), **options)
    assert (folder / "died").exists() and "8" in deploy_progress(folder)["rounds_done"]
    assert not (folder / DEPLOY_FILE).exists()
    # 새 프로세스의 시계는 멈추지 않았다.
    found = nights.run("apart", plan=FIXED | {"stop_at": FAR, "parallel_seeds": 2})
    assert nights.policies(nights.root / "apart") == nights.policies(nights.place / "deploy")
    assert _plain(found) == _plain(whole)
    # 새 프로세스의 일은 멈춘 까닭을 글로 낸다.
    monkeypatch.setattr(policy_test._Learning, "run", _pause)
    assert policy_test._learn_apart(lambda: None, _Empty(), 7, True, FAR) == "no time"  # type: ignore[arg-type]


def _pause(*_: object) -> None:
    raise TrainingPaused("no time")


class _Empty:
    run = staticmethod(_pause)

    def specs(self) -> list[Any]:
        return []


def test_processes_answer_in_order_or_fail_together(importable: None, tmp_path: Path) -> None:
    """결과는 준 차례대로이고, 하나가 실패하면 까닭을 낸다. ValueError만 거절이고 나머지는 죽음이다.

    @doc: knowledge/semantic/design/Experiments.md#551-두-구간-시험과-운용할-정책
    """
    works = [functools.partial(_answer, number) for number in (1, 0, 2)]
    began = time.monotonic()
    with pytest.raises(ValueError, match="the training process failed: ValueError: zero"):
        deploy_steps.run_in_processes([*works, functools.partial(time.sleep, 60)], 4, name="training")
    # 남은 일은 기다리지 않고 끝낸다.
    assert time.monotonic() - began < 50
    assert deploy_steps.run_in_processes([works[2], works[0]], 1, name="training") == [2, 1]
    for number, message in ((3, "failed: OSError: .*No space"), (4, "failed: MemoryError"), (8, "cannot predict"), (9, "allocate"), (5, "exit code -9")):
        with pytest.raises(StepFailed, match=message):
            deploy_steps.run_in_processes([functools.partial(_answer, number)], 1, name="training")
    # 사람이 고쳐야 하는 설정과 자료의 탈은 거절이다.
    for number, message in ((6, "DeviceError: no cuda"), (7, "MissingMarketDataError: no rate")):
        with pytest.raises(ValueError, match=message):
            deploy_steps.run_in_processes([functools.partial(_answer, number)], 1, name="training")
    # 정지된 프로세스가 있어도 남은 일을 끝내고 나온다.
    works = [functools.partial(_stay, tmp_path, 1), functools.partial(_fail_after, tmp_path / "1.pid")]
    with pytest.raises(StepFailed, match="RuntimeError: late"):
        deploy_steps.run_in_processes(works, 2, name="training")
    assert not _is_alive(int((tmp_path / "1.pid").read_text(encoding="utf-8")))


def _answer(number: int) -> int:
    if number == 0:
        raise ValueError("zero")
    if number == 3:
        raise OSError(errno.ENOSPC, "No space left on device")
    if number == 4:
        raise MemoryError
    if number == 5:
        os.kill(os.getpid(), signal.SIGKILL)
    if number == 6:
        raise DeviceError("no cuda")
    if number == 7:
        raise MissingMarketDataError("no rate")
    if number == 8:
        try:
            raise XGBoostError("[07:00:00] std::bad_alloc")
        except ValueError as error:
            raise ValueError("cannot predict") from error
    if number == 9:
        raise RuntimeError("DefaultCPUAllocator: can't allocate memory")
    return number


def _fail_after(path: Path) -> None:
    """그 파일을 쓴 프로세스가 정지한 뒤에 실패한다."""
    while not path.exists() or not path.read_text(encoding="utf-8"):
        time.sleep(0.02)
    time.sleep(0.3)
    raise RuntimeError("late")


def _stay(folder: Path, number: int) -> None:
    """살아 있는 동안 자기 번호의 파일에 계속 쓴다. 1번은 스스로 정지하고, 2번은 다른 스레드를 돌리지 않는다."""
    if number == 2:
        sys.setswitchinterval(1000)
    (folder / f"{number}.pid").write_text(str(os.getpid()), encoding="utf-8")
    if number == 1:
        os.kill(os.getpid(), signal.SIGSTOP)
    while True:
        (folder / str(number)).write_text(str(time.monotonic_ns()), encoding="utf-8")


def _is_alive(pid: int) -> bool:
    try:
        state = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8").rsplit(")", 1)[1].split()[0]
    except (FileNotFoundError, ProcessLookupError):
        return False
    return state != "Z"


@pytest.mark.skipif(sys.platform != "linux", reason="the kernel ends the children only on Linux")
def test_the_children_die_with_the_killed_command(tmp_path: Path) -> None:
    """부른 프로세스를 SIGKILL로 죽이면 돌던 자식도 정지된 자식도 끝나 폴더에 더 쓰지 않는다.

    @doc: knowledge/semantic/design/Experiments.md#551-두-구간-시험과-운용할-정책
    """
    root = Path(__file__).parents[4]
    code = (
        "import functools, sys; from pathlib import Path\n"
        f"sys.path.insert(0, {str(root)!r})\n"
        "from roboframework.experiments.deploy_steps import run_in_processes\n"
        "from tests.unit.roboframework.experiments.test_deploy_steps import _stay\n"
        f"works = [functools.partial(_stay, Path({str(tmp_path)!r}), number) for number in range(3)]\n"
        "run_in_processes(works, 3, name='training')\n"
    )
    command = subprocess.Popen([sys.executable, "-c", code], start_new_session=True)
    pids: list[int] = []
    try:
        until = time.monotonic() + 60
        wanted = [tmp_path / "0", tmp_path / "1.pid", tmp_path / "2"]
        while not all(path.exists() and path.stat().st_size for path in wanted):
            assert command.poll() is None and time.monotonic() < until
            time.sleep(0.05)
        pids = [int((tmp_path / f"{number}.pid").read_text(encoding="utf-8")) for number in range(3)]
        assert all(_is_alive(pid) for pid in pids)
        command.kill()
        command.wait()
        until = time.monotonic() + 10
        while any(_is_alive(pid) for pid in pids) and time.monotonic() < until:
            time.sleep(0.02)
        assert [pid for pid in pids if _is_alive(pid)] == []
    finally:
        # 시험이 실패해도 남기지 않는다. 묶음 전체가 이 시험의 것이다.
        try:
            os.killpg(command.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        command.wait()


def test_kept_predictions_are_those_of_one_run(
    tmp_path: Path, experiment: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """묶음마다 남긴 예측은 한 번에 낸 예측과 값도 배운 날도 같고, 빠진 묶음이 있으면 없는 것이다.

    @doc: knowledge/semantic/design/Experiments.md#551-두-구간-시험과-운용할-정책
    """
    data, made = _Short(END), experiment()
    keep_predictions(data=data, experiment=made, folder=tmp_path)
    whole = policy_test.predict_all_periods(data=data, experiment=made)
    kept = read_kept_predictions(tmp_path, data.days, made)
    assert kept is not None and kept.predictions.fingerprint == whole.predictions.fingerprint
    assert kept.model_days == whole.model_days
    files = sorted((tmp_path / "predictions").iterdir())
    assert len(files) == 5 and deploy_progress(tmp_path) == {"predicted_to": END.isoformat(), "rounds_done": {}}
    # 깨진 파일은 거절이고, 읽지 못하게 막힌 파일은 거절이 아니다.
    content = files[2].read_bytes()
    middle = len(content) // 2
    for broken in (b"", b"half", content[:middle], content[:200] + b"\xff" * 400 + content[600:]):
        files[2].write_bytes(broken)
        with pytest.raises(ValueError, match="cannot read"):
            read_kept_predictions(tmp_path, data.days, made)
    files[2].write_bytes(content)
    if os.geteuid() != 0:
        files[2].chmod(0)
        with pytest.raises(StepFailed, match="cannot read"):
            read_kept_predictions(tmp_path, data.days, made)
        files[2].chmod(0o644)

    def fail(path: Path) -> Any:
        raise StorageError("cannot read it") from OSError(errno.EIO, "Input/output error")

    with monkeypatch.context() as patch:
        patch.setattr(deploy_steps, "read_predictions", fail)
        with pytest.raises(StepFailed, match="cannot read"):
            read_kept_predictions(tmp_path, data.days, made)
    before = {path.name: path.stat().st_mtime_ns for path in files}
    files[1].unlink()
    assert read_kept_predictions(tmp_path, data.days, made) is None
    keep_predictions(data=data, experiment=made, folder=tmp_path)
    after = {path.name: path.stat().st_mtime_ns for path in files}
    # 빠진 묶음만 다시 낸다.
    assert [name for name in before if before[name] != after[name]] == [files[1].name]


@needs_torch
def test_prices_after_the_end_change_nothing(nights: Nights) -> None:
    """자료의 끝 뒤에 시세가 더 있거나 그 값이 달라도 결과가 같다.

    @doc: knowledge/semantic/design/Experiments.md#551-두-구간-시험과-운용할-정책
    """
    whole = nights.run("whole")
    assert whole["training"]["end"] == END.isoformat()
    changed = nights.run("cut", plan={"data_end": END}, load=functools.partial(_Short, LATER, END))
    assert nights.policies(nights.root / "cut") == nights.policies(nights.root / "whole")
    assert _plain(changed) == _plain(whole)


def test_an_end_that_is_no_trading_day_leaves_nothing(nights: Nights) -> None:
    """자료의 끝이 거래일이 아니거나 아직 오지 않았으면 폴더도 만들지 않는다.

    @doc: knowledge/semantic/design/Experiments.md#551-두-구간-시험과-운용할-정책
    """
    for day in (END + timedelta(days=1), date(2022, 1, 4)):
        for stop in ({}, {"stop_at": FAR}):
            with pytest.raises(ValueError, match=f"no trading day {day}"):
                nights.run("other", plan=FIXED | {"data_end": day} | stop, load=functools.partial(_Short, LATER))
    assert not (nights.root / "other").exists()


@needs_torch
def test_what_cannot_go_on_exactly_is_refused(nights: Nights, monkeypatch: pytest.MonkeyPatch) -> None:
    """씨앗의 기록이나 다 배운 정책이 손상되면 새로 시작하지 않고 멈추며, 되돌리면 같은 정책으로 이어진다.

    @doc: knowledge/semantic/design/Experiments.md#551-두-구간-시험과-운용할-정책
    """
    monkeypatch.setattr(policy_test, "_in_process", lambda work, name: work())
    monkeypatch.setattr(policy_test, "run_in_processes", lambda works, limit, name: [work() for work in works])
    plan = FIXED | {"stop_at": FAR}
    whole = nights.run("nights", plan=plan)
    folder = nights.root / "nights"
    policies = nights.policies(folder)
    seed = folder / "seeds" / "8"
    done = folder / DEPLOY_FILE
    # 다 배운 뒤 바뀐 것은 그 정책으로 내지 않는다.
    for path in (done, seed / "policy" / "policy.json", seed / "policy" / "weights.safetensors"):
        content = path.read_bytes()
        path.write_bytes(content + b" ")
        with pytest.raises(ValueError, match="changed after they were made"):
            nights.run("nights", plan=plan)
        path.write_bytes(content)
    # 다 배운 것은 코드가 바뀐 뒤에도 낸다.
    with monkeypatch.context() as patch:
        patch.setattr(policy_test, "code_mark", lambda: "other")
        assert nights.run("nights", plan=plan) == whole
    # 배우던 폴더로 되돌려, 하나씩 손상시킨다.
    done.unlink()
    state = seed / "latest" / "training.safetensors"
    for path, change in (
        (state, None), (state, b"{"), (state, (folder / "seeds/7/latest/training.safetensors").read_bytes()),
        (seed / "rounds.jsonl", None), (seed / "rounds.jsonl", b"{"), (seed / "rounds.jsonl", b"{}"), (seed / "rounds.jsonl", b"[" * 100_000),
        (seed / "policy" / "weights.safetensors", None),
        (seed / "policy" / "weights.safetensors", (folder / "seeds/7/policy/weights.safetensors").read_bytes()),
    ):  # fmt: skip
        content = path.read_bytes()
        path.unlink() if change is None else path.write_bytes(change)
        for apart in (1, 2):
            with pytest.raises(ValueError, match="cannot be continued"):
                nights.run("nights", plan=plan | {"parallel_seeds": apart})
        assert not done.exists()
        path.write_bytes(content)
    # 첫 상태를 쓰다 죽은 씨앗은 처음부터 배운다. 다 배웠다는 표시가 없는 deploy.json은 다시 쓴다.
    shutil.rmtree(seed)
    (seed / "latest").mkdir(parents=True)
    (seed / "latest" / ".training.safetensors.tmp").write_bytes(b"half")
    progress = folder / "progress.json"
    progress.write_text(json.dumps(json.loads(progress.read_text(encoding="utf-8")) | {"finished": None}), encoding="utf-8")
    done.write_text("{}", encoding="utf-8")
    assert _plain(nights.run("nights", plan=plan)) == _plain(whole)
    assert nights.policies(folder) == policies and nights.run("nights", plan=plan, load=lambda: pytest.fail("read"))


def test_the_policy_is_told_the_given_number_of_trials(nights: Nights, monkeypatch: pytest.MonkeyPatch) -> None:
    """--trial-count는 정책의 입력에 드는 시도 수이고, 주지 않으면 지금 센 수다. 기록에도 남는다.

    @doc: knowledge/semantic/design/Experiments.md#551-두-구간-시험과-운용할-정책
    """
    told = []

    def fail(**options: Any) -> Any:
        told.append({spec.report["trial_count"] for spec in options["portfolios"]})
        raise ValueError("enough")

    monkeypatch.setattr(policy_test, "train_policy", fail)
    for plan in ({}, {"trial_count": 41}):
        with pytest.raises(ValueError, match="enough"):
            nights.run("told", plan=plan)
    assert told == [{1}, {41}]
    monkeypatch.undo()


def test_only_the_same_run_goes_on(
    nights: Nights, stopped_clock: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """인자나 자료가 달라졌거나 다른 부름이 만든 폴더면 아무것도 바꾸지 않고 멈춘다.

    @doc: knowledge/semantic/design/Experiments.md#551-두-구간-시험과-운용할-정책
    """
    nights.run("nights", plan=SHORT_NIGHT)
    folder = nights.root / "nights"
    before = {path: path.read_bytes() for path in folder.rglob("*") if path.is_file()}
    for plan, message in (
        (SHORT_NIGHT | {"trial_count": 2}, "other trial_count"),
        (SHORT_NIGHT | {"data_end": date(2021, 3, 25)}, "other data_end"),
        ({}, "other data_end"),
    ):
        with pytest.raises(ValueError, match=message):
            nights.run("nights", plan=plan)
    # 코드나 장치가 바뀌었다.
    with monkeypatch.context() as patch:
        patch.setattr(policy_test, "code_mark", lambda: "other")
        patch.setenv("ROBOFRAMEWORK_DEVICE", "other")
        with pytest.raises(ValueError, match="other code, device;"):
            nights.run("nights", plan=SHORT_NIGHT)
    # 사본의 값이 바뀌었다.
    with pytest.raises(ValueError, match="the market data changed"):
        nights.run("nights", plan=SHORT_NIGHT, load=functools.partial(_Short, END, date(2021, 3, 1)))
    assert {path: path.read_bytes() for path in folder.rglob("*") if path.is_file()} == before
    # 깨진 기록은 모두 ValueError다(명령은 2로 끝난다).
    progress = folder / "progress.json"
    document = json.loads(before[progress])
    broken = [b"", b"{", b"[]", b"null", b"\xff", b"{}", b"[" * 100_000]
    broken += [json.dumps(document | {name: 3}).encode() for name in document]
    broken += [json.dumps({key: value for key, value in document.items() if key != name}).encode() for name in document]
    broken.append(json.dumps(document | {"key": document["key"] | {"seeds": None}}).encode())
    for content in broken:
        progress.write_bytes(content)
        with pytest.raises(ValueError, match="progress.json"):
            nights.run("nights", plan=SHORT_NIGHT)
    # 기록만 없어진 폴더는 --stop-at이 있든 없든 잇지도 덮지도 않는다.
    progress.unlink()
    for plan in (SHORT_NIGHT, FIXED):
        with pytest.raises(ValueError, match="no progress.json"):
            nights.run("nights", plan=plan, load=lambda: pytest.fail("read"))
    (nights.root / "lost" / "seeds" / "7" / "latest").mkdir(parents=True)
    with pytest.raises(ValueError, match="no progress.json"):
        nights.run("lost", plan=FIXED, load=lambda: pytest.fail("read"))

    # 사람이 한 번에 만든 폴더는 덮지 않는다.
    made = nights.place / "deploy" / "seeds" / "7"
    made.mkdir(parents=True)
    with pytest.raises(ValueError, match="another --output-dir"):
        nights.run(plan=SHORT_NIGHT)
    assert [path.name for path in (nights.place / "deploy").iterdir()] == ["seeds"]
    # 시각이 이미 지났으면 시세를 읽지 않는다.
    late = nights.run("late", plan=FIXED | {"stop_at": NIGHT}, load=lambda: pytest.fail("read"))
    assert late["progress"] == {"predicted_to": None, "rounds_done": {}} and "passed" in late["paused"]


def test_marks_of_the_data_and_the_code(tmp_path: Path) -> None:
    """자료의 지문은 바구니, 비교 지수, 이름을 준 지수, 금리를, 코드의 지문은 결과를 바꾸는 모듈을 본다.

    @doc: knowledge/semantic/design/Experiments.md#551-두-구간-시험과-운용할-정책
    """
    data = _Short(END)
    day = data.days[5]
    mark = deploy_steps.data_mark(data, {day: 0.1}, ["KOSPI200"])
    assert mark == deploy_steps.data_mark(_Short(END), {day: 0.1}, [])
    assert mark != deploy_steps.data_mark(data, {day: 0.2}, [])

    class Other(_Short):
        changed = ""

        def index_close(self, day: date) -> Decimal:
            return super().index_close(day) + (self.changed == "index" and day == data.days[5])

        def risk_free_rate(self, day: date) -> Decimal:
            return super().risk_free_rate(day) + (self.changed == "rate" and day == data.days[5])

        def named_index_closes(self, name: str, start: date, end: date) -> Any:
            found = dict(super().named_index_closes(name, start, end))
            return found | ({data.days[5]: Decimal(1)} if self.changed == "named" else {})

    other = Other(END)
    assert deploy_steps.data_mark(other, {day: 0.1}, []) == mark
    for changed in ("index", "rate", "named"):
        other.changed = changed
        assert deploy_steps.data_mark(other, {day: 0.1}, []) != mark

    root = tmp_path / "roboframework"
    source = Path(deploy_steps.__file__).parents[1]
    shutil.copytree(source, root, ignore=shutil.ignore_patterns("__pycache__", "agents", "services", "trading"))
    assert deploy_steps.code_mark(root) == deploy_steps.code_mark()
    for name, is_used in (("experiments/catalog.py", False), ("experiments/grpo.py", True), ("features/__init__.py", True)):
        before = deploy_steps.code_mark(root)
        with (root / name).open("a", encoding="utf-8") as file:
            file.write("# changed\n")
        assert (deploy_steps.code_mark(root) != before) is is_used


def test_a_failed_test_stops_before_the_prices_are_read(nights: Nights) -> None:
    """통과하지 않은 시험이면 시세를 읽기 앞에서 멈추고 아무것도 남기지 않는다.

    @doc: knowledge/semantic/design/Experiments.md#551-두-구간-시험과-운용할-정책
    """
    path = nights.place / TEST_FILE
    document = json.loads(path.read_text(encoding="utf-8"))
    path.write_text(json.dumps(document | {"passed": False}), encoding="utf-8")
    with pytest.raises(PolicyMismatch, match="did not pass"):
        nights.run("nights", plan=FIXED | {"stop_at": FAR}, load=lambda: pytest.fail("read"))
    assert not (nights.root / "nights").exists()


def test_plan_values() -> None:
    """시각에 멈추려면 자료의 끝과 시도 수가 있어야 하고, 수와 시각이 바르지 않으면 ValueError다.

    @doc: knowledge/semantic/design/Experiments.md#551-두-구간-시험과-운용할-정책
    """
    for plan, message in (
        ({"stop_at": FAR}, "--data-end, --trial-count"),
        ({"stop_at": FAR, "data_end": END}, "--trial-count"),
        ({"stop_at": FAR, "trial_count": 3}, "--data-end"),
        (FIXED | {"stop_at": FAR.replace(tzinfo=None)}, "stop_at"),
        ({"parallel_seeds": 0}, "parallel_seeds"),
        ({"trial_count": -1}, "trial_count"),
    ):
        with pytest.raises(ValueError, match=message):
            DeployPlan(**plan)


def test_command_passes_the_plan_and_exits_3_when_paused(
    nights: Nights, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
) -> None:
    """명령은 선택을 그대로 넘기고, 멈추면 어디까지 했는지를 출력하고 3으로 끝난다.

    @doc: knowledge/semantic/design/Experiments.md#6-명령줄
    """
    calls = []
    answers = [{"paused": "no time", "progress": {"predicted_to": None, "rounds_done": {}}}, {"done": True}]

    def run(**options: Any) -> Any:
        calls.append(options)
        return answers[len(calls) - 1]

    monkeypatch.setattr(cli, "run_policy_command", run)
    settings = nights.root / "settings.json"
    settings.write_text(nights.command.research.to_json(), encoding="utf-8")
    common = [
        "deploy-policy", "1", "--rounds", "3", "--journal-dir", str(nights.root / "journal"), "--settings",
        str(settings), "--data-dir", str(nights.root / "data"), "--holdout-dir", str(nights.root / "holdout"),
    ]  # fmt: skip
    chosen = ["--output-dir", str(nights.root / "out"), "--data-end", "2021-03-30", "--trial-count", "1"]
    stop = ["--stop-at", "2999-01-01T00:00:00+00:00"]
    assert cli.main([*common, *chosen, *stop, "--parallel-seeds", "3"]) == 3
    assert json.loads(capsys.readouterr().out) == answers[0]
    assert calls[0]["plan"] == DeployPlan(**FIXED, stop_at=FAR, output_dir=nights.root / "out", parallel_seeds=3)
    assert calls[0]["load_data"].keywords["end"] == END
    assert cli.main([*common, "--trade-gate-dir", str(nights.root)]) == 0 and calls[1]["plan"] == DeployPlan()
    # 배우기 앞에 부르는 검사는 S64의 표시가 없거나 깨지면 막는다.
    for content in (None, "{", "{}"):
        if content is not None:
            (nights.root / "trade_gate.json").write_text(content, encoding="utf-8")
        with pytest.raises(TrainingNotAllowed):
            calls[1]["before_training"]()
    assert cli.main([*common, *stop]) == 2 and len(calls) == 2
    assert "--data-end" in capsys.readouterr().err


def test_a_refusal_ends_with_2_and_a_death_with_1(
    nights: Nights, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
) -> None:
    """거절은 2, 죽음과 디스크·메모리 부족과 읽지 못한 시세는 1이다.

    @doc: knowledge/semantic/design/Experiments.md#551-두-구간-시험과-운용할-정책
    """
    settings = nights.root / "settings.json"
    settings.write_text(nights.command.research.to_json(), encoding="utf-8")
    common = [
        "deploy-policy", "1", "--rounds", "3", "--journal-dir", str(nights.root / "journal"), "--settings",
        str(settings), "--data-dir", str(nights.root / "data"), "--holdout-dir", str(nights.root / "holdout"),
    ]  # fmt: skip
    full = OSError(errno.ENOSPC, "No space left on device")
    for error, code in (
        (ValueError("no"), 2), (DeviceError("no cuda"), 2),
        (MissingMarketDataError("no rate"), 2), (MissingIndexError("KOSPI200"), 2), (StepFailed("died"), 1), (full, 1), (MemoryError(), 1),
        (XGBoostError("std::bad_alloc"), 1), (XGBoostError("Check failed: valid"), 2),
    ):  # fmt: skip

        def fail(error: Exception = error, **_: object) -> Any:
            raise error

        monkeypatch.setattr(cli, "run_policy_command", fail)
        assert cli.main(common) == code
        assert capsys.readouterr().err.startswith("error: ")

    # 부른 프로세스에서 시세를 읽지 못한 것도 죽음이고, 이을 폴더를 읽는 가운데의 디스크 오류는 거절이 아니다.
    def unreadable() -> Any:
        raise StorageError("broken")

    with pytest.raises(StepFailed, match="cannot read the market data: broken"):
        nights.run("nights", plan=FIXED, load=unreadable)
    folder = nights.root / "nights"
    folder.mkdir()
    (folder / "progress.json").write_text("{", encoding="utf-8")

    def broken(*_: object, **__: object) -> str:
        raise OSError(errno.EIO, "Input/output error")

    with monkeypatch.context() as patch:
        patch.setattr(deploy_steps.json, "loads", broken)
        with pytest.raises(OSError, match="Input/output"):
            deploy_steps._read(folder / "progress.json")
