"""같은 날에 모델들을 함께 굴리기: 아침과 같은 비중, 성과 없는 기록, 잇기, 적는 거부와 적지 않는 탈, 읽는 쪽의 모양, 명령.

@doc: knowledge/semantic/design/Experiments.md#8-테스트
"""

import errno
import functools
import importlib.util
import json
from collections.abc import Callable
from dataclasses import replace
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from xgboost.core import XGBoostError

from roboframework.backtest import StoredDailyMarketData
from roboframework.experiments import cli, live_allocation, shadow_targets, targets
from roboframework.experiments.cli import _stored_quotes, main
from roboframework.experiments.deploy_steps import StepFailed
from roboframework.experiments.full_history import FullHistory
from roboframework.experiments.live_allocation import DEFAULT_RETRAIN_DAYS, InputsUnavailable, PolicyUnusable, policy_fingerprint
from roboframework.experiments.policy_test import PolicyTestRequest
from roboframework.experiments.shadow_targets import make_shadow_targets
from roboframework.experiments.targets import RefusalReason, TargetsRefused
from roboframework.storage.files import StorageError, write_lock

from .test_live_allocation import (  # noqa: F401 - world는 픽스처다
    BETWEEN_ORDER,
    DAYS,
    REBALANCE_ORDER,
    ROLL,
    World,
    _EveryDay,
    _setting,
    world,
)
from .test_policy_pointer import Live, live  # noqa: F401 - live는 픽스처다

pytestmark = pytest.mark.skipif(importlib.util.find_spec("torch") is None, reason="PyTorch is not installed")


class Shadow:
    """live 폴더 하나와, 같은 설정으로 다시 배운 후보의 폴더.

    @doc: knowledge/semantic/design/Experiments.md#8-테스트
    """

    def __init__(self, live: Live) -> None:  # noqa: F811
        self.live, self.world = live, live.world
        self.folder = self.world.folder / "retrain"
        self.candidate = self.world.folder / "work" / "deploy"
        self.fingerprint = self.deploy(self.candidate, seed=5)

    def deploy(self, folder: Path, *, seed: int, **changes: object) -> str:
        """다른 씨앗의 정책을 후보처럼 두고 지문을 낸다."""
        from roboframework.models.allocation_policy import AllocationPolicy

        files = AllocationPolicy(_setting().grpo_settings(), seed=seed).to_files()
        place = folder / "seeds" / "0" / "policy"
        place.mkdir(parents=True, exist_ok=True)
        for name, content in files.items():
            (place / name).write_bytes(content)
        (folder / "deploy.json").write_text(json.dumps(self.live.deploy | changes), encoding="utf-8")
        return policy_fingerprint(files)

    def path(self, day: date) -> Path:
        return self.folder / "shadow" / f"{day:%Y-%m}" / f"{day}.json"

    def make(self, day: date = BETWEEN_ORDER, **changes: object) -> dict[str, Any]:
        """쓰는 모델과 후보를 그날에 굴린다."""
        given: dict[str, Any] = {
            "journal": self.world.journal, "allocations": self.world.allocations, "settings": self.world.settings, "day": day,
            "policy_pointer": self.live.folder, "policies": [(self.candidate, self.fingerprint)],
            "shadow_dir": self.folder / "shadow", "models_dir": self.folder / "models",
            "load_data": functools.partial(_stored_quotes, self.world.data_dir), "index_days": lambda _: DAYS,
            "calendar": _EveryDay(), "retrain_days": 10, "apart": [self.world.folder / "targets", self.world.folder / "models"],
        }  # fmt: skip
        return make_shadow_targets(**(given | changes))


@pytest.fixture
def shadow(live: Live, monkeypatch: pytest.MonkeyPatch) -> Shadow:  # noqa: F811
    """새 프로세스 대신 이 프로세스에서 굴리는 함께 굴리기.

    @doc: knowledge/semantic/design/Experiments.md#8-테스트
    """
    monkeypatch.setattr(shadow_targets, "run_in_processes", lambda works, limit, name: [work() for work in works])
    return Shadow(live)


def _closed(*_: object) -> Any:
    raise AssertionError("the prices are not opened")


@pytest.mark.parametrize("day", [REBALANCE_ORDER, BETWEEN_ORDER])
def test_the_weights_are_those_of_the_morning(shadow: Shadow, day: date) -> None:
    """쓰는 모델과 후보의 비중과 목표는 그 정책을 가리키는 파일로 만든 아침의 목표와 같고, 성과는 어디에도 없다.

    @doc: knowledge/semantic/design/Experiments.md#565-같은-날에-모델들을-함께-굴리기
    """
    found = shadow.make(day)
    assert json.loads(shadow.path(day).read_text(encoding="utf-8")) == found
    assert not (shadow.world.folder / "targets").exists() and not (shadow.world.folder / "models").exists()
    used, candidate = found["models"]
    live = shadow.live  # noqa: F811
    mornings = [live.make(day, book="one")]
    live.write({"fingerprint": shadow.fingerprint})
    shadow.deploy(live.place, seed=5)
    mornings.append(live.make(day, book="two"))
    for model, morning in zip((used, candidate), mornings, strict=True):
        made = morning["allocation"]
        assert model["fingerprint"] == made["fingerprint"] and model["refused"] is None
        assert model["target"] == morning["target"] and model["missing_inputs"] == made["missing_inputs"]
        assert model["weights"] == {name: float(value) for name, value in made["policy_weights"].items()}
        assert (model["cash"], model["decided"]) == (float(made["policy_cash"]), made["rebalances_today"])
        assert model["last_rebalance_day"] == made["last_rebalance_day"] and found["trial_count"] == made["trial_count"]
    assert used["decided"] is (day == REBALANCE_ORDER) and found["close_day"] == str(day - timedelta(days=1))
    names = {*used["weights"]}
    gap = sum(abs(used["weights"][name] - candidate["weights"][name]) for name in names) + abs(used["cash"] - candidate["cash"])
    assert used["difference"] is None and candidate["difference"] == pytest.approx(gap / 2) and gap > 0

    assert set(found) == {
        "format", "format_version", "day", "close_day", "prediction", "retrain_days", "trial_count", "full_history", "used",
        "models",
    }  # fmt: skip
    assert set(used) == {
        "fingerprint", "refused", "message", "decided", "last_rebalance_day", "weights", "cash", "difference", "target",
        "missing_inputs",
    }  # fmt: skip


def test_shadow_targets_keep_the_warm_start_mode(shadow: Shadow, monkeypatch: pytest.MonkeyPatch) -> None:
    """함께 굴리기도 홀드아웃 뒤부터 예열한 정책을 쓰고 그 방식을 기록한다.

    @doc: knowledge/semantic/design/Experiments.md#565-같은-날에-모델들을-함께-굴리기
    """
    journal = shadow.world.journal
    attempt = journal.read(shadow.world.attempt)
    split = {"holdout_start": ROLL.isoformat(), "holdout_end": (BETWEEN_ORDER - timedelta(days=1)).isoformat()}
    monkeypatch.setattr(journal, "read", lambda number: replace(attempt, result={**attempt.result, "split": split}))
    shadow.live.write({"prediction": shadow.live.pointer["prediction"] | {"holdout_warm_start": True}})

    found = shadow.make()
    assert found["prediction"]["holdout_warm_start"] is True
    assert found["models"][0]["target"] == shadow.live.make()["target"]
    with pytest.raises(TargetsRefused, match="inside the holdout"):
        shadow.make(REBALANCE_ORDER)
    assert not shadow.path(REBALANCE_ORDER).exists()


def test_a_stopped_day_goes_on_and_is_written_once(shadow: Shadow, monkeypatch: pytest.MonkeyPatch) -> None:
    """후보를 굴리다 죽으면 쓰는 모델만 남고, 다음 부름은 후보만 더해 끊지 않은 것과 같은 기록이 된다.

    @doc: knowledge/semantic/design/Experiments.md#565-같은-날에-모델들을-함께-굴리기
    """
    whole = shadow.make(shadow_dir=shadow.folder / "whole")
    rolled: list[int] = []

    def dies(works: list[Callable[[], Any]], limit: int, name: str) -> list[Any]:
        rolled.append(1)
        if len(rolled) == 2:
            raise StepFailed("exit code -9")
        return [work() for work in works]

    monkeypatch.setattr(shadow_targets, "run_in_processes", dies)
    with pytest.raises(StepFailed):
        shadow.make()
    left = json.loads(shadow.path(BETWEEN_ORDER).read_text(encoding="utf-8"))
    assert left["models"] == whole["models"][:1]
    # 그 사이 늘어난 시도 수가 섞이지 않는다.
    monkeypatch.setattr(type(shadow.world.journal), "count", lambda self: 99)
    assert shadow.make() == whole and len(rolled) == 3
    before = shadow.path(BETWEEN_ORDER).stat().st_mtime_ns
    # 다 적은 날은 시세도 달력도 보지 않고 그대로 낸다.
    assert shadow.make(load_data=_closed, index_days=_closed) == whole
    # 뒤에 준 모델은 앞의 것을 고치지 않고 더한다.
    other = shadow.world.folder / "previous"
    added = shadow.make(policies=[(other, shadow.deploy(other, seed=9))])
    assert added["models"][:2] == whole["models"] and len(added["models"]) == 3 and len(rolled) == 4
    assert shadow.path(BETWEEN_ORDER).stat().st_mtime_ns != before


class _Later(StoredDailyMarketData):
    """결정하는 날 뒤의 닷새가 더 저장된 시세. 뒤의 날의 종목 시세를 읽으면 실패한다."""

    def __init__(self, data_dir: Path, close_day: date) -> None:
        super().__init__(data_dir, end=close_day + timedelta(days=5))
        self._close_day = close_day
        assert self.trading_days()[-1] > close_day

    def quotes(self, day: date) -> Any:
        assert day <= self._close_day, "a later day is read"
        return super().quotes(day)


def test_later_prices_do_not_change_an_earlier_day(shadow: Shadow) -> None:
    """뒤의 날이 더 있는 시세로 늦게 굴려도 그날의 기록이 같고, 뒤의 날은 읽지 않는다.

    @doc: knowledge/semantic/design/Experiments.md#565-같은-날에-모델들을-함께-굴리기
    """
    whole = shadow.make()
    late = functools.partial(_Later, shadow.world.data_dir)
    assert shadow.make(shadow_dir=shadow.folder / "late", models_dir=shadow.folder / "late_models", load_data=late) == whole


def test_a_model_that_cannot_be_used_is_recorded(shadow: Shadow, monkeypatch: pytest.MonkeyPatch) -> None:
    """정책의 탈은 까닭과 함께 그 모델에만 적고, 나머지는 굴린다.

    @doc: knowledge/semantic/design/Experiments.md#565-같은-날에-모델들을-함께-굴리기
    """
    folder = shadow.world.folder
    other = shadow.live.deploy["source"] | {"prediction": {"attempt": 7, "experiment_id": "other"}}
    wrong: list[tuple[Path, str]] = [(folder / "gone", "a" * 64), (shadow.candidate, "b" * 64)]
    larger, based_on = _setting(hidden=16), shadow.live.deploy["based_on"]
    test_id = PolicyTestRequest(setting=larger, seed_count=2).id(
        shadow.live.pointer["prediction"]["experiment_id"], shadow.world.settings.id
    )
    for number, changes in enumerate((
        {"setting": larger.to_document(), "based_on": based_on | {"test_id": test_id}}, {"training": {"end": "2024-09-02"}}, {"source": other}, {"source": None},
        {"based_on": {"test_id": "x"}}, {"based_on": based_on | {"late_passed": False}}, {"format": "other"},
        {"source": shadow.live.deploy["source"] | {"allocation_trial": 99}},
    )):  # fmt: skip
        place = folder / f"wrong{number}"
        wrong.append((place, shadow.deploy(place, seed=20 + number, **changes)))
    found = shadow.make(policies=[*wrong, (shadow.candidate, shadow.fingerprint)])
    refused = found["models"][1:-1]
    assert [item["fingerprint"] for item in refused] == [fingerprint for _, fingerprint in wrong]
    assert {item["refused"] for item in refused} == {"no_policy"} and all(item["message"] for item in refused)
    assert all(item["weights"] is None and item["decided"] is None for item in refused)
    assert found["models"][0]["refused"] is None and found["models"][-1]["refused"] is None

    # 굴리기가 낸 값의 오류는 failed로, 굴릴 날이 모자라면 no_inputs로 적는다.
    def broken(**_: object) -> Any:
        raise ArithmeticError("not a number")

    with monkeypatch.context() as patch:
        patch.setattr(shadow_targets, "allocation_parts", broken)
        assert [item["refused"] for item in shadow.make(shadow_dir=folder / "s1")["models"]] == ["failed", "failed"]
    shadow.live.write({"training_end": "2024-07-20"}, {"training": {"end": "2024-07-20"}})
    early = shadow.make(ROLL + timedelta(days=2), shadow_dir=folder / "s2", policies=[])
    assert early["models"][0]["refused"] == "no_inputs"


def test_a_trouble_of_the_computer_or_the_data_is_not_recorded(shadow: Shadow, monkeypatch: pytest.MonkeyPatch) -> None:
    """자료가 아직 없거나, 읽지 못하거나, 라이브러리가 없으면 적지 않아 다음 부름이 다시 한다.

    @doc: knowledge/semantic/design/Experiments.md#565-같은-날에-모델들을-함께-굴리기
    """
    path = shadow.path(BETWEEN_ORDER)
    with pytest.raises(TargetsRefused) as stale:
        shadow.make(index_days=lambda _: DAYS[:20])
    assert stale.value.reason is RefusalReason.STALE_CALENDAR and not path.exists()
    with pytest.raises(TargetsRefused) as stale:
        shadow.make(load_data=lambda day: _stored_quotes(shadow.world.data_dir, day - timedelta(days=1)))
    assert stale.value.reason is RefusalReason.STALE_QUOTES and not path.exists()

    def no_library(*_: object) -> Any:
        raise PolicyUnusable("no torch") from ImportError("torch")

    with monkeypatch.context() as patch:
        patch.setattr(shadow_targets, "load_policy", no_library)
        with pytest.raises(ImportError):
            shadow.make()
    # PyTorch와 XGBoost가 메모리를 얻지 못한 것은 MemoryError가 아니다. 적으면 후보가 그달을 잃는다.
    torch_error = RuntimeError("[enforce fail] DefaultCPUAllocator: can't allocate memory: you tried to allocate 8 bytes")

    def no_memory(*_: object, **__: object) -> Any:
        raise torch_error

    def no_tree_memory(**_: object) -> Any:
        raise XGBoostError("[07:00:00] std::bad_alloc")

    for module, name, fail, error in (
        (live_allocation.AllocationPolicy, "from_files", no_memory, PolicyUnusable),
        (live_allocation, "predict_forward", no_tree_memory, InputsUnavailable),
        (live_allocation, "decide_allocation_day", no_tree_memory, XGBoostError),
        (live_allocation, "decide_allocation_day", no_memory, RuntimeError),
    ):
        with monkeypatch.context() as patch:
            patch.setattr(module, name, fail)
            with pytest.raises(error):
                shadow.make()
    assert not path.exists()
    read = Path.read_text

    def unreadable(self: Path, *given: Any, **named: Any) -> str:
        if self == shadow.candidate / "deploy.json":
            raise OSError(errno.EIO, "Input/output error")
        return read(self, *given, **named)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "read_text", unreadable)
        with pytest.raises(StepFailed, match="Input/output"):
            shadow.make()
    # 쓰는 모델은 이미 적었고, 후보만 다음에 한다.
    assert len(json.loads(path.read_text(encoding="utf-8"))["models"]) == 1
    assert [item["refused"] for item in shadow.make()["models"]] == [None, None]
    with write_lock(path.parent, 0), pytest.raises(StorageError, match="locked"):
        shadow.make()


def test_what_does_not_match_is_refused(shadow: Shadow) -> None:
    """다른 모델과 값으로 적은 날, 깨진 기록과 모델, 겹치는 폴더는 고치지 않고 거절한다.

    @doc: knowledge/semantic/design/Experiments.md#565-같은-날에-모델들을-함께-굴리기
    """
    shadow.make()
    path, folder = shadow.path(BETWEEN_ORDER), shadow.world.folder
    content = path.read_bytes()
    for changes, message in (
        ({"retrain_days": 20}, "retrain_days"), ({"trial_count": 50}, "trial_count"),
        ({"policies": [(shadow.candidate, shadow.live.pointer["fingerprint"])]}, "given twice"), ({"trial_count": 0}, "positive"),
        ({"shadow_dir": folder / "targets" / "shadow"}, "apart"), ({"models_dir": folder / "models"}, "apart"),
        ({"models_dir": folder}, "apart"),
    ):  # fmt: skip
        with pytest.raises(ValueError, match=message):
            shadow.make(**changes)
    other_format, no_cash = content.replace(b"retrain-shadow", b"other"), content.replace(b'"cash"', b'"c"')
    for broken in (b"", b"[]", b"{", b"[" * 100_000, other_format, no_cash):
        path.write_bytes(broken)
        with pytest.raises(ValueError, match="cannot be read"):
            shadow.make()
        assert path.read_bytes() == broken
    path.write_bytes(content)
    # 가리키는 정책이 바뀐 뒤에는 그날의 기록에 섞지 않는다.
    shadow.live.write({"fingerprint": shadow.fingerprint})
    shadow.deploy(shadow.live.place, seed=5)
    with pytest.raises(ValueError, match="another used"):
        shadow.make(policies=[])
    assert path.read_bytes() == content
    (shadow.live.folder / "current.json").unlink()
    with pytest.raises(TargetsRefused) as refused:
        shadow.make()
    assert refused.value.reason is RefusalReason.NO_POLICY
    (shadow.folder / "models" / "broken").mkdir()
    shadow.live.write()
    shadow.deploy(shadow.live.place, seed=0)
    with pytest.raises(ValueError, match="remove it"):
        shadow.make(date(2024, 9, 1), policies=[])


def test_the_first_layer_of_the_full_history(shadow: Shadow, monkeypatch: pytest.MonkeyPatch) -> None:
    """모든 날로 배운 1층은 자격을 보고, 같은 1층으로 만든 아침의 목표와 같다. 두 길이의 기록에는 섞지 않는다.

    @doc: knowledge/semantic/design/Experiments.md#565-같은-날에-모델들을-함께-굴리기
    """
    folder = shadow.world.folder
    full = FullHistory(
        load_data=functools.partial(_stored_quotes, shadow.world.data_dir), first_day=date(2024, 1, 2),
        confirmation_directory=folder / "layer1", holdout_directory=folder / "holdout",
    )  # fmt: skip
    with pytest.raises(TargetsRefused) as refused:
        shadow.make(full_history=full)
    assert refused.value.reason is RefusalReason.NO_ATTEMPT
    for module in (shadow_targets, targets):
        monkeypatch.setattr(module, "require_eligible", lambda *_: None)
    morning = shadow.live.make(book="one", full_history=full)
    found = shadow.make(full_history=full, policies=[])
    assert found["full_history"] is True and found["models"][0]["target"] == morning["target"]
    assert found["models"][0]["target"] != shadow.make(shadow_dir=folder / "short", policies=[])["models"][0]["target"]
    with pytest.raises(ValueError, match="another full_history"):
        shadow.make()


def test_the_judge_reads_the_records(shadow: Shadow, monkeypatch: pytest.MonkeyPatch) -> None:
    """다시 학습의 판정과 검사가 진짜 기록을 그대로 읽는다. 후보만 거부된 날과 빠진 날도 가른다.

    @doc: knowledge/semantic/design/Experiments.md#565-같은-날에-모델들을-함께-굴리기
    """
    judge = pytest.importorskip("roboframework.agents.retrain_judge")
    check = pytest.importorskip("roboframework.agents.retrain_check")
    # 다시 정하는 날이 둘(8월 26일, 31일) 드는 열흘이다. 첫 결정에서 정책만 다르다.
    days = [date(2024, 8, 22) + timedelta(days=offset) for offset in range(10)]
    records = {day: shadow.make(day) for day in days}
    state, places = SimpleNamespace(month="2024-08"), SimpleNamespace(root=shadow.folder)

    def problem(fingerprint: str = shadow.fingerprint) -> str | None:
        return judge.shadow_problem(places, state, fingerprint, days)

    assert problem() is None and problem("c" * 64) == "not_shadowed"
    assert sum(record["models"][1]["decided"] for record in records.values()) == 2
    decided = {
        day: {name: Decimal(str(value)) for name, value in {**item["weights"], "cash": item["cash"]}.items()}
        for day, record in records.items()
        for item in record["models"][1:]
    }
    assert check.weights_problem(decided) is None
    for day in days[:3]:
        shadow.path(day).unlink()
    assert problem() == "shadow_missed"
    # 그 가운데 하루에 후보의 정책이 깨졌다면 후보만 거부된 날이다.
    (shadow.candidate / "deploy.json").write_text("{", encoding="utf-8")
    shadow.make(days[0])
    assert problem() == "only_candidate_refused"


def test_the_command(shadow: Shadow, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    """shadow-targets는 새 프로세스에서 굴려 기록을 출력한다. 죽음은 1, 틀린 인자는 2, 자료가 늦으면 3, 못 굴리면 4다.

    @doc: knowledge/semantic/design/Experiments.md#6-명령줄
    """
    monkeypatch.undo()
    monkeypatch.setattr(cli, "_market_holidays", lambda _: _EveryDay())
    monkeypatch.setattr(cli, "_kospi_days", lambda data_dir, day: DAYS)
    folder = shadow.world.folder
    (folder / "settings.json").write_text(shadow.world.settings.to_json(), encoding="utf-8")
    base = [
        "shadow-targets", "--date", str(BETWEEN_ORDER), "--policy-pointer", str(shadow.live.folder), "--policy",
        str(shadow.candidate), shadow.fingerprint, "--shadow-dir", str(shadow.folder / "shadow"), "--models-dir",
        str(shadow.folder / "models"), "--data-dir", str(shadow.world.data_dir), "--journal-dir", str(folder / "journal"),
        "--settings", str(folder / "settings.json"), "--retrain-days", "10",
    ]  # fmt: skip
    assert main(base) == 0
    found = json.loads(capsys.readouterr().out)
    assert found == json.loads(shadow.path(BETWEEN_ORDER).read_text(encoding="utf-8"))
    assert [item["refused"] for item in found["models"]] == [None, None]
    # 새 프로세스에서 굴린 것도 이 프로세스에서 굴린 것과 같다.
    monkeypatch.setattr(shadow_targets, "run_in_processes", lambda works, limit, name: [work() for work in works])
    assert shadow.make(shadow_dir=shadow.folder / "again") == found

    assert main([*base, "--retrain-days", str(DEFAULT_RETRAIN_DAYS)]) == 2
    assert main([*base, "--full-history"]) == 2 and main([*base, "--holdout-dir", str(folder / "h")]) == 2
    with monkeypatch.context() as patch:
        patch.setenv("ROBOFRAMEWORK_TARGETS_MODELS_DIR", str(shadow.folder / "models"))
        assert main(base) == 2 and "apart" in capsys.readouterr().err
    new = [*base, "--shadow-dir", str(shadow.folder / "new")]
    for error in (StepFailed("died"), OSError(errno.ENOSPC, "full"), MemoryError()):

        def fail(*_: object, error: Exception = error, **__: object) -> Any:
            raise error

        with monkeypatch.context() as patch:
            patch.setattr(shadow_targets, "run_in_processes", fail)
            assert main(new) == 1
    capsys.readouterr()
    with monkeypatch.context() as patch:
        patch.setattr(cli, "_kospi_days", lambda data_dir, day: DAYS[:20])
        assert main(new) == 3 and json.loads(capsys.readouterr().out)["reason"] == "stale_calendar"
    (shadow.live.folder / "current.json").unlink()
    assert main(new) == 4
    refused = json.loads(capsys.readouterr().out)
    assert (refused["shadow"], refused["reason"]) == (None, "no_policy")
