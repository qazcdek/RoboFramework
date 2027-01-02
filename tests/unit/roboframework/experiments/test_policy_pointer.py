"""가리키는 파일의 1층과 정책으로 그날의 목표를 만들기: 같은 목표, 어긋난 것의 거부, 같은 날의 파일, 명령.

@doc: knowledge/semantic/design/Experiments.md#8-테스트
"""

import dataclasses
import functools
import importlib.util
import json
from collections.abc import Callable
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import pytest

from roboframework.experiments import ExperimentJournal, PortfolioChoice, Proposal, targets
from roboframework.experiments.bundle_returns import compare_bundles
from roboframework.experiments.candidates import read_bundle
from roboframework.experiments.catalog import CatalogSources, current_models
from roboframework.experiments.cli import _stored_quotes, main
from roboframework.experiments.exploration import PortfolioLine
from roboframework.experiments.exploration_slot import ExplorationBook, ExplorationSlot, QueuedPortfolio
from roboframework.experiments.full_history import FullHistory
from roboframework.experiments.policy_pointer import PointerUnusable, WrongAccount, read_policy_pointer
from roboframework.experiments.policy_test import PolicyTestRequest
from roboframework.experiments.targets import RefusalReason, TargetsRefused, choose_policy

from .test_bundle_returns import MONTH, USED_FROM, _refused, _sources
from .test_live_allocation import (  # noqa: F401 - world는 픽스처다
    BETWEEN_ORDER,
    REBALANCE_ORDER,
    ROLL,
    STARTED,
    World,
    _setting,
    world,
)

pytestmark = pytest.mark.skipif(importlib.util.find_spec("torch") is None, reason="PyTorch is not installed")

NAME = "2024-08-0123456789ab"


class Live:
    """운용 시도 하나의 정책을 다시 배운 정책인 것처럼 둔 live 폴더.

    @doc: knowledge/semantic/design/Experiments.md#8-테스트
    """

    def __init__(self, world: World) -> None:  # noqa: F811
        self.world = world
        self.folder = world.folder / "live"
        self.trial = world.trial(_setting())
        found = choose_policy(world.allocations, self.trial)
        attempt = world.journal.read(world.attempt)
        request = PolicyTestRequest(setting=found.setting, seed_count=2)
        test_id = request.id(attempt.experiment_id, world.settings.id)
        self.place = self.folder / "policies" / NAME
        policy = self.place / "seeds" / "0" / "policy"
        policy.mkdir(parents=True)
        assert found.files is not None
        for name, content in found.files.items():
            (policy / name).write_bytes(content)
        self.deploy: dict[str, Any] = {
            "format": "roboframework.deploy-policy", "format_version": 1,
            "based_on": {"test_id": test_id, "early_passed": True, "late_passed": True},
            "setting": found.setting.to_document(), "setting_id": found.setting.id, "seeds": [0, 1],
            "training": {"start": "2020-01-02", "end": "2024-08-20"}, "policy": "seeds/0/policy",
            "source": {
                "allocation_trial": self.trial, "settings_id": world.settings.id, "trial_count": 1,
                "prediction": {"attempt": world.attempt, "experiment_id": attempt.experiment_id},
            },
        }  # fmt: skip
        self.pointer: dict[str, Any] = {
            "format": "roboframework.policy-pointer", "format_version": 1, "account": "paper",
            "prediction": {
                "attempt": world.attempt, "experiment_id": attempt.experiment_id, "settings_id": world.settings.id,
                "roll_start": ROLL.isoformat(),
            },
            "policy": NAME, "fingerprint": found.fingerprint, "test_id": test_id, "setting_id": found.setting.id,
            "training_end": "2024-08-20", "month": "2024-08", "changed_at": "2024-08-21T20:55:00+09:00",
            "changed_by": "add", "stage": "added", "used_from": None, "previous": None,
        }  # fmt: skip
        self.write()

    def write(self, pointer: dict[str, Any] | None = None, deploy: dict[str, Any] | None = None) -> None:
        """두 파일을 쓴다. 준 것은 바꾼 내용이다."""
        for path, document in (
            (self.folder / "current.json", self.pointer | (pointer or {})),
            (self.place / "deploy.json", self.deploy | (deploy or {})),
        ):
            path.write_text(json.dumps(document), encoding="utf-8")

    def make(self, day: date = BETWEEN_ORDER, **changes: object) -> dict[str, Any]:
        """가리키는 파일로 그날의 목표를 만든다."""
        given: dict[str, object] = {
            "allocations": self.world.allocations, "retrain_days": 10, "models_dir": self.world.folder / "models",
            "policy_pointer": self.folder,
        }  # fmt: skip
        return self.world.make(day, None, **(given | changes))

    def refused(self, **changes: object) -> tuple[RefusalReason, str]:
        """거부의 까닭과 글. 그날 파일을 쓰지 않았는지도 본다."""
        with pytest.raises(TargetsRefused) as caught:
            self.make(book="refused", **changes)
        assert not (self.world.folder / "refused").exists()
        return caught.value.reason, str(caught.value)


@pytest.fixture
def live(world: World) -> Live:  # noqa: F811
    """정책 하나를 가리키는 live 폴더.

    @doc: knowledge/semantic/design/Experiments.md#8-테스트
    """
    return Live(world)


def _better(live: Live, experiment: Callable) -> int:
    """새로 끝난, 순위 1위의 다른 시도. 홀드아웃이 굴리기의 첫날을 덮는다."""
    journal: ExperimentJournal = live.world.journal
    number = journal.begin(
        Proposal(experiment=experiment(training_days=31), reason="t", proposed_by="t"), live.world.settings, STARTED
    )
    result = {"comparison": {"adjusted_sharpe": 9.0}, "folds": [], "split": {"holdout_end": "2024-08-14"}}
    journal.finish(number, finished_at=STARTED, seconds=1.0, result=result)
    return number


def test_the_targets_are_those_of_the_same_policy(live: Live, experiment: Callable) -> None:
    """운용 시도로 고른 같은 정책과 목표가 같고, 어디서 온 정책인지를 더한다. 순위가 바뀌어도 1층은 굳힌 번호다.

    @doc: knowledge/semantic/design/Experiments.md#564-가리키는-파일의-1층과-정책
    """
    by_trial = live.world.make(BETWEEN_ORDER, live.trial, book="trial")
    assert "source" not in by_trial["allocation"] and "deployed" not in by_trial["allocation"]
    # 시도 수는 정책의 입력이므로 두 목표를 같은 기록에서 만든 뒤에 더한다.
    made = live.make()
    assert {key: made[key] for key in made if key not in ("chosen_by", "ranking_quarter", "allocation")} == {
        key: by_trial[key] for key in by_trial if key not in ("chosen_by", "ranking_quarter", "allocation")
    }
    assert (made["chosen_by"], made["ranking_quarter"]) == ("policy", None)
    assert made["allocation"] == by_trial["allocation"] | {
        "fold": None, "source": "deployed",
        "deployed": {
            "account": "paper", "policy": NAME, "test_id": live.pointer["test_id"],
            "setting_id": live.pointer["setting_id"], "training_end": "2024-08-20", "month": "2024-08",
            "changed_at": "2024-08-21T20:55:00+09:00",
        },
    }  # fmt: skip
    assert _better(live, experiment) != live.world.attempt
    assert live.make(REBALANCE_ORDER)["attempt"] == live.world.attempt
    # 번호로 만들면 새 1위의 홀드아웃이 굴리기의 첫날을 덮어 거부된다.
    with pytest.raises(TargetsRefused, match="inside the holdout"):
        live.world.make(REBALANCE_ORDER, live.trial, book="ranked")


def test_paper_targets_can_warm_up_during_the_holdout(live: Live, monkeypatch: pytest.MonkeyPatch) -> None:
    """예열한 모의 정책의 목표는 홀드아웃 뒤에 만들며, 그날 목표에 적은 예열 방식도 확인한다.

    @doc: knowledge/semantic/design/Experiments.md#564-가리키는-파일의-1층과-정책
    """
    journal = live.world.journal
    attempt = journal.read(live.world.attempt)
    split = {"holdout_start": ROLL.isoformat(), "holdout_end": (BETWEEN_ORDER - timedelta(days=1)).isoformat()}
    monkeypatch.setattr(journal, "read", lambda number: dataclasses.replace(
        attempt, result={**attempt.result, "split": split},
    ))
    with pytest.raises(TargetsRefused, match="inside the holdout"):
        live.make()

    prediction = live.pointer["prediction"]
    live.write(pointer={"prediction": prediction | {"holdout_warm_start": True}})
    made = live.make()
    assert made["allocation"]["holdout_warm_start"] is True
    assert made["allocation"]["roll_start"] == ROLL.isoformat()
    assert read_bundle(made).holdout_warm_start
    assert live.make() == made
    with pytest.raises(TargetsRefused, match="inside the holdout"):
        live.make(REBALANCE_ORDER, book="still-held")

    live.write()
    with pytest.raises(ValueError, match="different holdout warm start mode"):
        live.make()


def test_whatever_differs_is_refused(live: Live, monkeypatch: pytest.MonkeyPatch) -> None:
    """없거나 깨지거나 어긋난 것이 하나라도 있으면 까닭과 함께 거부하고 다른 정책으로 바꾸지 않는다.

    @doc: knowledge/semantic/design/Experiments.md#564-가리키는-파일의-1층과-정책
    """
    # 거부는 새 프로세스를 띄우기 앞에서 난다.
    monkeypatch.setattr(targets, "_run_process", lambda work: pytest.fail("the targets are made"))
    first, source, based_on = live.pointer["prediction"], live.deploy["source"], live.deploy["based_on"]
    other = live.world.trial(_setting(4))
    pointers: tuple[tuple[dict[str, Any], str], ...] = (
        ({"format": "x"}, "unknown format"),
        ({"format_version": 2}, "unknown format"),
        ({"account": "live"}, "account"),
        ({"policy": "../" + NAME}, "name of a folder"),
        ({"policy": ".."}, "name of a folder"),
        ({"policy": "gone"}, "not a deployed policy"),
        ({"fingerprint": "0" * 64}, "differ in fingerprint"),
        ({"test_id": "0" * 64}, "differ in test_id"),
        ({"setting_id": "0" * 64}, "differ in setting_id"),
        ({"training_end": "2024-08-19"}, "differ in training_end"),
        ({"changed_at": "2024-08-21T20:55:00"}, "changed_at"),
        ({"month": "August"}, "cannot be used"),
        ({"prediction": first | {"attempt": 99}}, "differ in attempt"),
        ({"prediction": first | {"attempt": True}}, "must be a number"),
        ({"prediction": first | {"experiment_id": "0" * 64}}, "differ in experiment_id"),
        ({"prediction": first | {"settings_id": "0" * 64}}, "differ in settings_id"),
        ({"prediction": {key: first[key] for key in first if key != "roll_start"}}, "roll_start"),
    )
    deploys: tuple[tuple[dict[str, Any], str], ...] = (
        ({"format": "x"}, "unknown format"),
        ({"source": None}, "cannot be used"),
        ({"based_on": based_on | {"late_passed": False}}, "passed two-period test"),
        ({"based_on": based_on | {"early_passed": None}}, "passed two-period test"),
        ({"seeds": [0]}, "two-period test of this setting"),
        ({"policy": "../" + NAME + "/seeds/0/policy"}, "outside the folder"),
        ({"source": source | {"allocation_trial": 99}}, "no allocation attempt with the number 99"),
        ({"source": source | {"allocation_trial": other}}, "another setting"),
        ({"source": source | {"prediction": source["prediction"] | {"attempt": 7}}}, "differ in attempt"),
    )
    for pointer, deploy, message in (*((a, {}, b) for a, b in pointers), *(({}, a, b) for a, b in deploys)):
        live.write(pointer, deploy)
        reason, said = live.refused()
        assert reason is RefusalReason.NO_POLICY and message in said, (pointer, deploy, said)
    live.write()
    # 배운 날의 목표는 내지 않는다.
    with pytest.raises(PointerUnusable, match="learned up to 2024-08-20"):
        read_policy_pointer(live.folder, live.world.allocations, date(2024, 8, 20))
    weights = live.place / "seeds" / "0" / "policy" / "weights.safetensors"
    weights.write_bytes(weights.read_bytes() + b"\0")
    assert "differ in fingerprint" in live.refused()[1]
    weights.unlink()
    assert live.refused()[0] is RefusalReason.NO_POLICY
    for content in ("{", "[]", "[" * 100_000):
        (live.folder / "current.json").write_text(content, encoding="utf-8")
        assert live.refused()[0] is RefusalReason.NO_POLICY
    (live.folder / "current.json").unlink()
    assert live.refused()[0] is RefusalReason.NO_POLICY


def test_the_first_layer_must_still_be_that_attempt(live: Live, monkeypatch: pytest.MonkeyPatch) -> None:
    """굳힌 번호의 기록이 다른 실험이거나 연구 설정이 바뀌었으면 no_attempt, 첫날이 홀드아웃 안이면 no_inputs다.

    @doc: knowledge/semantic/design/Experiments.md#564-가리키는-파일의-1층과-정책
    """
    monkeypatch.setattr(targets, "_run_process", lambda work: pytest.fail("the targets are made"))
    changed = dataclasses.replace(live.world.settings, holding_count=live.world.settings.holding_count + 1)
    assert live.refused(settings=changed)[0] is RefusalReason.NO_ATTEMPT
    real = ExperimentJournal.read

    def read(journal: ExperimentJournal, number: int) -> Any:
        found = real(journal, number)
        is_first = journal.directory == live.world.journal.directory
        return dataclasses.replace(found, experiment_id="0" * 64) if is_first else found

    with monkeypatch.context() as patched:
        patched.setattr(ExperimentJournal, "read", read)
        reason, said = live.refused()
    assert reason is RefusalReason.NO_ATTEMPT and "another experiment" in said
    live.write({"prediction": live.pointer["prediction"] | {"roll_start": "2024-07-31"}})
    assert live.refused()[0] is RefusalReason.NO_INPUTS


def test_the_account_must_be_the_one_of_the_pointer(live: Live) -> None:
    """이름을 주면 맨 바깥에도 적고, 가리키는 파일이 다른 계좌의 것이면 no_policy가 아니라 틀린 부름으로 거절한다.

    @doc: knowledge/semantic/design/Experiments.md#56-그날의-목표-비중
    """
    named = live.make(account="paper")
    assert named["account"] == named["allocation"]["deployed"]["account"] == "paper"
    plain = live.make(book="plain")
    assert plain | {"account": "paper"} == named
    # 운용 시도 번호의 길도 같은 자리다.
    trial = live.world.make(BETWEEN_ORDER, live.trial, book="trial", account="paper")
    assert (trial["account"], trial["allocation"]["trial"]) == ("paper", live.trial)
    # 실전의 이름은 실전의 길만 쓴다.
    for changes in ({}, {"policy_pointer": None, "number": live.world.attempt}):
        with pytest.raises(ValueError, match="only from its own pointer"):
            live.make(book="wrong", account="live", **changes)
    live.write({"account": "live"})
    with pytest.raises(WrongAccount, match="for the account 'live', not 'paper'"):
        live.make(book="wrong", account="paper")
    assert not (live.world.folder / "wrong").exists()


def test_the_targets_of_a_day_are_not_made_again(live: Live, monkeypatch: pytest.MonkeyPatch) -> None:
    """그날 파일은 지금 가리키는 것과 모두 같을 때만 돌려주고, 바뀌었거나 다른 길로 만든 것이면 ValueError다.

    @doc: knowledge/semantic/design/Experiments.md#564-가리키는-파일의-1층과-정책
    """
    made = live.make()
    live.world.make(BETWEEN_ORDER, live.trial, book="trial")
    monkeypatch.setattr(targets, "_run_process", lambda work: pytest.fail("the targets are made"))
    path = live.world.folder / "targets" / f"{BETWEEN_ORDER.isoformat()}.json"
    before = path.read_bytes()
    assert live.make() == made
    # 가리키는 파일을 주지 않은 부름은 앞처럼 있는 것을 돌려준다.
    assert live.world.make(BETWEEN_ORDER, None) == made
    with pytest.raises(ValueError, match="made with source None"):
        live.make(book="trial")
    # 번호가 같아도 정책이 다르다.
    with pytest.raises(ValueError, match="allocation attempt of a policy pointer"):
        live.world.make(BETWEEN_ORDER, live.trial)
    live.write({"prediction": live.pointer["prediction"] | {"roll_start": "2024-08-02"}})
    with pytest.raises(ValueError, match="made with roll_start 2024-08-01"):
        live.make()
    # 다음 달의 정책으로 갈아 끼웠다.
    policy = live.place / "seeds" / "0" / "policy"
    swapped = choose_policy(live.world.allocations, live.world.trial(_setting(), policy_seed=3))
    assert swapped.files is not None
    for name, content in swapped.files.items():
        (policy / name).write_bytes(content)
    live.write({"fingerprint": swapped.fingerprint})
    with pytest.raises(ValueError, match="made with fingerprint"):
        live.make()
    (live.folder / "current.json").unlink()
    with pytest.raises(TargetsRefused):
        live.make()
    assert path.read_bytes() == before


def test_wrong_pairs(live: Live) -> None:
    """가리키는 파일이 정하는 것을 함께 주면 어느 쪽인지 모르므로 거절한다.

    @doc: knowledge/semantic/design/Experiments.md#564-가리키는-파일의-1층과-정책
    """
    for changes in ({"number": 1}, {"roll_start": ROLL}, {"cash_only": True}):
        with pytest.raises(ValueError, match="the policy pointer fixes"):
            live.make(book="wrong", **changes)
    with pytest.raises(ValueError, match="the policy pointer fixes"):
        live.world.make(BETWEEN_ORDER, live.trial, book="wrong", roll_start=None, policy_pointer=live.folder)
    with pytest.raises(ValueError, match="needs the allocation journal"):
        live.make(book="wrong", allocations=None)
    assert not (live.world.folder / "wrong").exists()


def test_the_full_history_takes_the_fixed_number(live: Live, monkeypatch: pytest.MonkeyPatch) -> None:
    """--full-history와 함께 쓰면 굳힌 번호로 자격을 보고 긴 모델로 만든다.

    @doc: knowledge/semantic/design/Experiments.md#564-가리키는-파일의-1층과-정책
    """
    full = FullHistory(
        load_data=functools.partial(_stored_quotes, live.world.data_dir), first_day=date(2024, 1, 2),
        confirmation_directory=live.world.folder / "layer1", holdout_directory=live.world.folder / "holdout",
    )  # fmt: skip
    # 합격하지 않은 1층은 여기서도 쓰지 못한다.
    assert live.refused(full_history=full)[0] is RefusalReason.NO_ATTEMPT
    asked: list[str] = []
    monkeypatch.setattr(targets, "require_eligible", lambda _, experiment, settings: asked.append(experiment.id))
    made = live.make(full_history=full)
    assert asked == [live.pointer["prediction"]["experiment_id"]]
    assert made["full_history"]["used"] == "full" and made["allocation"]["source"] == "deployed"
    assert made["chosen_by"] == "policy" and made["attempt"] == live.world.attempt


def test_the_exploration_slot_of_another_setting_is_refused(live: Live) -> None:
    """탐색 자리의 바탕이 정책의 설정이 아니면 번호로 줄 때처럼 no_policy다.

    @doc: knowledge/semantic/design/Experiments.md#564-가리키는-파일의-1층과-정책
    """
    line = PortfolioLine(
        passed_on=date(2024, 8, 1), chosen_on=date(2024, 7, 1), review_id="b" * 64, review_version=1, trial_count=3
    )
    new = PortfolioChoice(strategy="low_volatility", parameters={"slots": 5})
    queued = QueuedPortfolio(name="new", portfolio=new, line=line, queued_on=line.passed_on)
    entered_on = date(2024, 8, 20)
    slot = ExplorationSlot(base=_setting(4), running=_setting(4)).add(queued, entered_on)
    ExplorationBook(live.world.allocations.directory).write(slot.enter(entered_on, lambda _: 0.1))
    reason, said = live.refused()
    assert reason is RefusalReason.NO_POLICY and "another setting" in said


def test_the_comparison_needs_the_folder_of_the_policy(live: Live) -> None:
    """가리키는 파일로 만든 목표의 묶음은 정책의 폴더 없이 견주지 않는다. 주면 같은 파일로 찾는다.

    @doc: knowledge/semantic/design/Experiments.md#573-두-묶음의-같은-날-순수익-견줌
    """
    bundle = read_bundle(live.make())
    before = read_bundle(live.world.make(BETWEEN_ORDER, live.trial, book="trial"))
    assert bundle.fingerprint == live.pointer["fingerprint"] and before.fingerprint is None
    # 정책만 바뀐 것은 같은 묶음이다.
    assert bundle.is_same(before) is True and bundle == before
    ask = functools.partial(compare_bundles, _sources(live.world), before, bundle, MONTH, used_from=USED_FROM)
    reason, said = _refused(ask)
    assert reason == "unknown_bundle" and "give the folder of the policy" in said
    found = ask(second_policy=live.folder / "policies" / live.make()["allocation"]["deployed"]["policy"])
    assert found.second.identity["policy"] == {"fingerprint": bundle.fingerprint, "training_end": "2024-08-20"}
    assert found.first.equities == found.second.equities


def test_monthly_comparison_only_scores_dates_after_warm_start_history(
    live: Live, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """월간 비교가 홀드아웃을 초기 상태에 쓰고, 그 안의 날은 성과로 재지 않는다.

    @doc: knowledge/semantic/design/Experiments.md#573-두-묶음의-같은-날-순수익-견줌
    """
    journal = live.world.journal
    attempt = journal.read(live.world.attempt)
    split = {"holdout_start": ROLL.isoformat(), "holdout_end": "2024-08-24"}
    monkeypatch.setattr(journal, "read", lambda number: dataclasses.replace(
        attempt, result={**attempt.result, "split": split},
    ))
    live.write({"prediction": live.pointer["prediction"] | {"holdout_warm_start": True}})
    bundle = read_bundle(live.make())
    ask = functools.partial(
        compare_bundles, _sources(live.world), bundle, bundle, MONTH, first_policy=live.place, second_policy=live.place,
    )
    found = ask(used_from=USED_FROM)
    assert found.first.identity["holdout_warm_start"] is True
    assert found.first.equities == found.second.equities
    reason, said = _refused(lambda: ask(used_from=date(2024, 8, 24)))
    assert reason == "learned_days" and "inside the holdout" in said


def test_the_screen_shows_where_the_policy_came_from(live: Live) -> None:
    """지금 쓰는 것의 자료는 굳힌 1층과 가리키는 파일의 정책이라고 말한다.

    @doc: knowledge/semantic/design/Experiments.md#57-모델-관리-화면이-읽을-자료
    """
    made = live.make()
    folder = live.world.folder

    def show(trial: int | None) -> dict[str, Any]:
        return current_models(
            CatalogSources(
                journal=folder / "journal", allocations=folder / "allocations", targets=folder / "targets",
                allocation_trial=trial,
            )
        )  # fmt: skip

    found = show(None)
    assert found["prediction"]["why"] == "fixed by the policy pointer"
    assert found["allocation"]["deployed"] == made["allocation"]["deployed"] and found["allocation"]["source"] == "deployed"
    assert "policy pointer" in found["allocation"]["why"] and found["allocation_mismatch"] is False
    # 번호가 설정되어 있으면 같은 번호라도 그 시도의 정책을 쓴 것이 아니다.
    assert show(live.trial)["allocation_mismatch"] is True


def test_command(live: Live, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture) -> None:
    """명령은 --policy-pointer로만 켜지고, 운용 시도의 환경 변수가 함께 있으면 2, 가리키는 것이 깨지면 4다.

    @doc: knowledge/semantic/design/Experiments.md#6-명령줄
    """
    folder = live.world.folder
    (folder / "settings.json").write_text(live.world.settings.to_json(), encoding="utf-8")
    base = [
        "targets", "--journal-dir", str(folder / "journal"), "--settings", str(folder / "settings.json"),
        "--data-dir", str(live.world.data_dir), "--date", "2024-09-02", "--close", "2024-09-01", "--retrain-days", "10",
        "--targets-dir", str(folder / "one"), "--models-dir", str(folder / "models"), "--policy-pointer", str(live.folder),
    ]  # fmt: skip
    for name, value in (("ROBOFRAMEWORK_ALLOCATION_TRIAL", str(live.trial)), ("ROBOFRAMEWORK_ALLOCATION_START", "2024-08-01")):
        with monkeypatch.context() as patched:
            patched.setenv(name, value)
            assert main(base) == 2 and name in capsys.readouterr().err
    for wrong in (["--attempt", "1"], ["--attempt", "none"], ["--allocation", "1"], ["--roll-start", "2024-08-01"]):
        assert main([*base, *wrong]) == 2 and "the policy pointer fixes" in capsys.readouterr().err
    assert not (folder / "one").exists()
    assert main(base) == 0
    assert json.loads(capsys.readouterr().out)["allocation"]["source"] == "deployed"
    (live.folder / "current.json").unlink()
    assert main(base) == 4 and json.loads(capsys.readouterr().out)["reason"] == "no_policy"
