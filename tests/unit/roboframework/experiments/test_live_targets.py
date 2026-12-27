"""실전 계좌의 목표: 실전의 가리키는 파일의 모양과 쓰기, 세 가지 목표, 모의와 가르기, 장부의 길이 줄, 명령.

@doc: knowledge/semantic/design/Experiments.md#8-테스트
"""

import dataclasses
import functools
import importlib.util
import json
import os
from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from roboframework.broker import AccountMode
from roboframework.experiments import AllocationSetting, AllocationTrial, ExperimentJournal, PortfolioChoice, Proposal
from roboframework.experiments import cli, live_pointer_change, targets
from roboframework.experiments.cli import _stored_quotes, main
from roboframework.experiments.exploration import PortfolioLine
from roboframework.experiments.exploration_slot import ExplorationBook, ExplorationSlot, QueuedPortfolio
from roboframework.experiments.full_history import FullHistory, LengthBook, LengthCheck, LengthRecord
from roboframework.experiments.live_pointer import (
    LivePointer,
    LivePolicy,
    LivePrediction,
    LiveRule,
    PointerKind,
    read_live_pointer,
)
from roboframework.experiments.live_pointer_change import write_live_pointer
from roboframework.experiments.policy_pointer import PointerUnusable, WrongAccount
from roboframework.experiments.targets import RefusalReason, TargetsRefused, choose_live
from roboframework.storage import StorageError
from roboframework.storage.files import write_lock
from roboframework.trading import live_ledger
from roboframework.trading.bundle_month import Bundle

from .test_live_allocation import BETWEEN_ORDER, PORTFOLIOS, ROLL, STARTED, World, world  # noqa: F401 - 픽스처다
from .test_policy_pointer import NAME, Live, live  # noqa: F401 - 픽스처다

# 서울의 9월 1일 18:10.
NIGHT = datetime(2024, 9, 1, 9, 10, tzinfo=UTC)
HASH = "a" * 64
needs_torch = pytest.mark.skipif(importlib.util.find_spec("torch") is None, reason="PyTorch is not installed")


class Account:
    """실전의 폴더와 장부, equal_weight 운용 시도 하나.

    @doc: knowledge/semantic/design/Experiments.md#8-테스트
    """

    def __init__(self, world: World) -> None:  # noqa: F811
        self.world = world
        self.folder = world.folder / "live-account"
        self.folder.mkdir()
        self.ledger = world.folder / "ledger"
        self.ledger.mkdir()
        live_ledger.open_ledger(self.ledger, at=NIGHT - timedelta(days=60))
        self.trial = self.add(AllocationSetting(rule="equal_weight", portfolios=PORTFOLIOS))
        self.first = LivePrediction(
            attempt=world.attempt, experiment_id=self.experiment_id, settings_id=world.settings.id, roll_start=ROLL,
            full_history=False,
        )  # fmt: skip
        self.rule = LiveRule(allocation_trial=self.trial, setting_id=self.setting.id)

    @property
    def experiment_id(self) -> str:
        return self.world.journal.read(self.world.attempt).experiment_id

    @property
    def setting(self) -> AllocationSetting:
        return AllocationSetting(rule="equal_weight", portfolios=PORTFOLIOS)

    def add(self, setting: AllocationSetting) -> int:
        """성공한 운용 시도."""
        trial = AllocationTrial(number=self.world.attempt, experiment_id="0" * 64, setting=setting)
        number = self.world.allocations.begin(
            Proposal(experiment=trial, reason="t", proposed_by="t"), self.world.settings, STARTED
        )
        result = {"comparison": None, "folds": [], "allocation": {"folds": []}}
        self.world.allocations.finish(number, finished_at=STARTED, seconds=1.0, result=result)
        return number

    def pointer(self, **changes: object) -> LivePointer:
        """규칙을 가리키는 내용. 준 칸만 바꾼다."""
        given = {"changed_at": NIGHT, "planned": HASH, "prediction": self.first, "rule": self.rule}
        return LivePointer(**(given | changes))  # type: ignore[arg-type]

    def cash(self) -> LivePointer:
        """현금을 가리키는 내용."""
        return LivePointer(changed_at=NIGHT, planned=HASH)

    def write(self, pointer: LivePointer, **changes: object) -> Path | None:
        """write_live_pointer로 쓴다."""
        given: dict[str, object] = {"journal": self.world.journal, "allocations": self.world.allocations, "settings": self.world.settings}
        given["clock"] = lambda: pointer.changed_at
        return write_live_pointer(self.folder, pointer, **(given | changes))  # type: ignore[arg-type]

    def put(self, pointer: LivePointer | dict) -> None:
        """검사 없이 파일을 둔다."""
        document = pointer if isinstance(pointer, dict) else pointer.to_document()
        (self.folder / "current.json").write_text(json.dumps(document), encoding="utf-8")

    def make(self, day: date = BETWEEN_ORDER, *, book: str = "live-targets", **changes: object) -> dict[str, Any]:
        """실전의 목표."""
        given: dict[str, object] = {
            "allocations": self.world.allocations, "retrain_days": 10, "models_dir": self.world.folder / "live-models",
            "live_pointer": self.folder, "live_ledger": self.ledger,
        }  # fmt: skip
        given |= changes
        allocation = given.pop("allocation", None)
        extra = {} if allocation is None else {"roll_start": given.get("roll_start")}
        return self.world.make(day, allocation, book=book, **(given | extra))  # type: ignore[arg-type]

    def refused(self, **changes: object) -> tuple[RefusalReason, str]:
        """거부의 까닭과 글. 파일을 쓰지 않았는지도 본다."""
        with pytest.raises(TargetsRefused) as caught:
            self.make(book="refused", **changes)
        assert not (self.world.folder / "refused").exists()
        return caught.value.reason, str(caught.value)

    def length(self, experiment_id: str, first_day: date) -> None:
        """장부에 length 한 줄."""
        at = datetime.combine(first_day - timedelta(days=1), NIGHT.timetz())
        assert live_ledger.record_length(
            self.ledger, experiment_id=experiment_id, first_day=first_day, account=AccountMode.PAPER, reason="견줌", at=at
        )


@pytest.fixture
def account(world: World) -> Account:  # noqa: F811
    """빈 실전의 폴더와 연 장부.

    @doc: knowledge/semantic/design/Experiments.md#8-테스트
    """
    return Account(world)


@pytest.fixture
def no_work(monkeypatch: pytest.MonkeyPatch) -> None:
    """목표를 만들기 시작하면 실패한다.

    @doc: knowledge/semantic/design/Experiments.md#8-테스트
    """
    monkeypatch.setattr(targets, "_run_process", lambda work: pytest.fail("the targets are made"))


def test_both_accounts_make_their_own_targets(account: Account, monkeypatch: pytest.MonkeyPatch) -> None:
    """실전을 먼저, 모의를 나중에 만들면 같은 묶음의 목표가 같고, 계좌와 가리키는 파일의 칸만 다르다. 서로의 파일은 받지 않는다.

    @doc: knowledge/semantic/design/Experiments.md#566-실전-계좌의-목표
    """
    account.write(account.pointer())
    world = account.world  # noqa: F811
    made = account.make()
    paper = world.make(BETWEEN_ORDER, account.trial, number=world.attempt, account="paper")
    changed = {"account": "live", "pointer": account.pointer().to_document(), "chosen_by": "policy"}
    assert made == paper | changed
    assert made["allocation"]["trial"] == account.trial and made["target"]["weights"]
    path = world.folder / "live-targets" / f"{BETWEEN_ORDER}.json"
    assert json.loads(path.read_text(encoding="utf-8")) == made
    monkeypatch.setattr(targets, "_run_process", lambda work: pytest.fail("the targets are made again"))
    assert account.make() == made
    with pytest.raises(ValueError, match="for the account live, not paper"):
        world.make(BETWEEN_ORDER, account.trial, book="live-targets")
    with pytest.raises(ValueError, match="for the account paper, not live"):
        account.make(book="targets")
    # 같은 정책이라도 장부의 다른 줄이 넣은 것이면 그날 파일을 돌려주지 않는다.
    account.put(account.pointer(planned="b" * 64))
    with pytest.raises(ValueError, match="another live pointer"):
        account.make()


@pytest.mark.usefixtures("no_work")
def test_cash_opens_no_model(account: Account) -> None:
    """현금은 시도 기록, 시세, 모델을 열지 않고 종목 없이 현금 1이다. 다른 것의 그날 파일과는 바꾸지 않는다.

    @doc: knowledge/semantic/design/Experiments.md#566-실전-계좌의-목표
    """
    assert account.write(account.cash(), journal=None, allocations=None, settings=None) is None
    gone = ExperimentJournal(account.world.folder / "gone")

    def closed(_: date) -> None:
        raise AssertionError("the market data is opened")

    made = account.make(journal=gone, allocations=gone, load_data=closed)
    assert made["target"] == {"weights": [], "cash": "1"} and made["tranches"] == []
    assert (made["account"], made["chosen_by"], made["attempt"]) == ("live", "none", None)
    assert made["pointer"] == account.cash().to_document() and "allocation" not in made
    assert not gone.directory.exists()
    account.put(account.pointer())
    with pytest.raises(ValueError, match="another live pointer"):
        account.make()


@needs_torch
def test_the_retrained_policy(account: Account, live: Live) -> None:  # noqa: F811
    """다시 배운 정책의 목표는 모의의 가리키는 파일로 만든 것과 같다. 정책의 폴더에 링크가 있으면 쓰지 않는다.

    @doc: knowledge/semantic/design/Experiments.md#566-실전-계좌의-목표
    """
    live.place.parent.rename(account.folder / "policies")
    pointer = account.pointer(
        rule=None,
        policy=LivePolicy(
            name=NAME, fingerprint=live.pointer["fingerprint"], test_id=live.pointer["test_id"],
            setting_id=live.pointer["setting_id"], training_end=date(2024, 8, 20), month="2024-08",
        ),
    )  # fmt: skip
    account.write(pointer)
    made = account.make()
    (live.folder / "policies").symlink_to(account.folder / "policies")
    paper = live.make(account="paper")
    shown = paper["allocation"]["deployed"] | {"account": "live", "changed_at": NIGHT.isoformat()}
    assert made == paper | {
        "account": "live", "pointer": pointer.to_document(), "allocation": paper["allocation"] | {"deployed": shown},
    }  # fmt: skip
    assert pointer.policy is not None
    for changes in ({"fingerprint": HASH}, {"test_id": HASH}, {"setting_id": HASH}, {"training_end": date(2024, 8, 19)}):
        wrong = dataclasses.replace(pointer, policy=dataclasses.replace(pointer.policy, **changes))
        with pytest.raises(TargetsRefused, match=f"differ in {next(iter(changes))}"):
            account.write(wrong)
    weights = account.folder / "policies" / NAME / "seeds" / "0" / "policy" / "weights.safetensors"
    weights.rename(account.world.folder / "weights")
    weights.symlink_to(account.world.folder / "weights")
    reason, said = account.refused()
    assert reason is RefusalReason.NO_POLICY and "is a link" in said
    weights.unlink()
    (account.folder / "policies").rename(account.world.folder / "elsewhere")
    (account.folder / "policies").symlink_to(account.world.folder / "elsewhere")
    assert "links are not followed" in account.refused()[1]


def _changed(document: dict, *path: str, value: object) -> dict:
    found = json.loads(json.dumps(document))
    place = found
    for name in path[:-1]:
        place = place[name]
    place[path[-1]] = value
    return found


@pytest.mark.usefixtures("no_work")
def test_a_wrong_file_is_refused(account: Account) -> None:
    """모르는 칸, 빠진 칸, 틀린 값과 짝, 깨진 파일, 링크, 다른 계좌의 것은 까닭과 함께 거절한다.

    @doc: knowledge/semantic/design/Experiments.md#566-실전-계좌의-목표
    """
    good = account.pointer().to_document()
    account.put(good)
    assert read_live_pointer(account.folder) == account.pointer() and account.pointer().kind is PointerKind.RULE
    path = account.folder / "current.json"
    missing = {key: good[key] for key in good if key != "policy"}
    wrong = [
        good | {"more": 1}, missing, good | {"format": "x"}, good | {"format_version": 1}, good | {"account": None},
        good | {"kind": "cash"}, good | {"kind": "policy"}, good | {"planned": None}, good | {"planned": "A" * 64},
        good | {"changed_at": "2024-09-01T18:10:00"}, good | {"changed_at": "2024-09-01 09:10:00+00:00"},
        good | {"changed_at": 1}, good | {"prediction": None}, good | {"rule": None}, good | {"prediction": []},
        _changed(good, "prediction", "more", value=1), _changed(good, "prediction", "attempt", value=True),
        _changed(good, "prediction", "attempt", value=1.0), _changed(good, "prediction", "attempt", value=0),
        _changed(good, "prediction", "full_history", value=0), _changed(good, "prediction", "roll_start", value="20240801"),
        _changed(good, "prediction", "experiment_id", value="0"), _changed(good, "prediction", "settings_id", value=None),
        _changed(good, "rule", "name", value="grpo"), _changed(good, "rule", "allocation_trial", value="1"),
        _changed(good, "rule", "setting_id", value=""), good | {"policy": good["rule"]},
        [good], None,
    ]  # fmt: skip
    for document in wrong:
        path.write_text(json.dumps(document), encoding="utf-8")
        with pytest.raises(PointerUnusable):
            read_live_pointer(account.folder)
        assert account.refused()[0] is RefusalReason.NO_POLICY, document
    text = json.dumps(good)
    for content in (b"", b"{", b"[" * 60_000, b"\xff", text.encode() + b" " * 70_000, ('{"kind": "cash", ' + text[1:]).encode()):
        path.write_bytes(content)
        with pytest.raises(PointerUnusable):
            read_live_pointer(account.folder)
    # 모의의 파일은 정책의 탈이 아니라 틀린 설정이다.
    account.put(good | {"account": "paper", "format_version": 1})
    with pytest.raises(WrongAccount, match="'paper', not 'live'"):
        account.make(book="refused")
    path.unlink()
    assert account.refused()[0] is RefusalReason.NO_POLICY
    real = account.world.folder / "real.json"
    real.write_text(text, encoding="utf-8")
    path.symlink_to(real)
    assert account.refused()[0] is RefusalReason.NO_POLICY
    path.unlink()
    os.mkfifo(path)
    assert "not a regular file" in account.refused()[1]
    path.unlink()
    account.put(good)
    linked = account.world.folder / "linked"
    linked.symlink_to(account.folder)
    assert "links are not followed" in account.refused(live_pointer=linked)[1]
    assert account.refused(live_pointer=account.world.folder / "gone")[0] is RefusalReason.NO_POLICY


@pytest.mark.usefixtures("no_work")
def test_what_the_live_account_may_not_use(account: Account, experiment: Callable) -> None:
    """1층과 3층이 파일의 값과 다르거나 쓸 수 없으면 쓰기도 목표도 거절한다.

    @doc: knowledge/semantic/design/Experiments.md#566-실전-계좌의-목표
    """
    world, first, rule = account.world, account.first, account.rule  # noqa: F811
    other = account.add(AllocationSetting(rule="equal_weight", portfolios=PORTFOLIOS, rebalance_days=10))
    inverse = AllocationSetting(rule="inverse_volatility", portfolios=PORTFOLIOS)
    failed = world.journal.begin(
        Proposal(experiment=experiment(training_days=31), reason="t", proposed_by="t"), world.settings, STARTED
    )
    world.journal.finish(failed, finished_at=STARTED, seconds=1.0, error="ValueError: x")
    replace = dataclasses.replace
    cases: list[tuple[dict[str, object], RefusalReason]] = [
        ({"prediction": replace(first, experiment_id=HASH)}, RefusalReason.NO_ATTEMPT),
        ({"prediction": replace(first, settings_id=HASH)}, RefusalReason.NO_ATTEMPT),
        ({"prediction": replace(first, attempt=99)}, RefusalReason.NO_ATTEMPT),
        ({"prediction": replace(first, attempt=failed)}, RefusalReason.NO_ATTEMPT),
        ({"prediction": replace(first, roll_start=date(2024, 7, 31))}, RefusalReason.NO_INPUTS),
        ({"rule": replace(rule, allocation_trial=99)}, RefusalReason.NO_POLICY),
        ({"rule": replace(rule, allocation_trial=other)}, RefusalReason.NO_POLICY),
        ({"rule": replace(rule, setting_id=HASH)}, RefusalReason.NO_POLICY),
        ({"rule": LiveRule(allocation_trial=account.add(inverse), setting_id=inverse.id)}, RefusalReason.NO_POLICY),
    ]
    for changes, reason in cases:
        with pytest.raises(TargetsRefused) as caught:
            account.write(account.pointer(**changes))
        assert caught.value.reason is reason, changes
        assert not (account.folder / "current.json").exists()
        account.put(account.pointer(**changes))
        assert account.refused()[0] is reason, changes
        (account.folder / "current.json").unlink()
    with pytest.raises(ValueError, match="holds only cash"):
        choose_live(
            account.folder, account.cash(), BETWEEN_ORDER, journal=world.journal, allocations=world.allocations,
            settings=world.settings,
        )  # fmt: skip


@pytest.mark.usefixtures("no_work")
def test_a_first_layer_of_tool_columns_is_refused(account: Account) -> None:
    """에이전트의 코드가 계산한 열을 읽는 실험은 실전의 1층이 되지 못한다. 쓰기도 목표도 거절한다.

    @doc: knowledge/semantic/design/Experiments.md#566-실전-계좌의-목표
    """
    path = account.world.journal.directory / f"{account.world.attempt:06d}" / "proposal.json"
    document = json.loads(path.read_text(encoding="utf-8"))
    params = {"tool": "1" * 64, "key": "2" * 64, "sha256": "3" * 64, "window": 5}
    document["experiment"]["features"][0] = {"name": "tool_column", "params": params}
    path.write_text(json.dumps(document), encoding="utf-8")
    pointer = account.pointer(prediction=dataclasses.replace(account.first, experiment_id=account.experiment_id))
    with pytest.raises(TargetsRefused, match="reads tool columns"):
        account.write(pointer)
    account.put(pointer)
    reason, said = account.refused()
    assert reason is RefusalReason.CANNOT_RERUN and "reads tool columns" in said


@pytest.mark.usefixtures("no_work")
def test_each_account_has_its_own_folder(account: Account) -> None:
    """다른 계좌의 목표가 하루라도 있는 폴더에는 아무것도 쓰지 않는다. 현금도 같다.

    @doc: knowledge/semantic/design/Experiments.md#566-실전-계좌의-목표
    """
    account.put(account.cash())
    folder = account.world.folder / "shared"
    folder.mkdir()
    given = {"book": "shared", "cash_only": True}
    account.world.make(date(2024, 8, 27), None, **given)
    plain = (folder / "2024-08-27.json").read_bytes()

    def refuse(make: Callable[[], object], message: str) -> None:
        before = sorted((item.name, item.read_bytes()) for item in folder.iterdir())
        with pytest.raises(ValueError, match=message):
            make()
        assert sorted((item.name, item.read_bytes()) for item in folder.iterdir()) == before

    # 계좌의 이름이 없는 것도, 이름을 적은 것도 모의의 것이다. 앞날과 뒷날을 가리지 않는다.
    for content in (plain, json.dumps(json.loads(plain) | {"account": "paper"}).encode()):
        (folder / "2024-08-27.json").write_bytes(content)
        for day in (date(2024, 8, 26), date(2024, 8, 27), BETWEEN_ORDER):
            refuse(lambda day=day: account.make(day, book="shared"), "2024-08-27 are for the account paper, not live")
    # 누구의 것인지 모르면 실전만 거절한다.
    for content in (b"{", b"[]", b"\xff"):
        (folder / "2024-08-27.json").write_bytes(content)
        refuse(lambda: account.make(book="shared"), "cannot tell which account")
        account.world.make(BETWEEN_ORDER, None, **given)
        (folder / f"{BETWEEN_ORDER}.json").unlink()
    (folder / "2024-08-27.json").unlink()
    # 보통 파일이 아니면 열지 않고 건너뛴다. 그날의 자리면 거절한다.
    os.mkfifo(folder / "2024-08-26.json")
    (folder / "2024-08-25.json").mkdir()
    for make in (account.make, functools.partial(account.world.make, allocation=None, cash_only=True)):
        make(BETWEEN_ORDER, book="shared")
        (folder / f"{BETWEEN_ORDER}.json").unlink()
        for day in (25, 26):
            with pytest.raises(ValueError, match="is not a regular file"):
                make(date(2024, 8, day), book="shared")
    (folder / "2024-08-26.json").unlink()
    (folder / "2024-08-25.json").rmdir()
    account.make(date(2024, 8, 27), book="shared")
    account.make(book="shared")
    (folder / f"{BETWEEN_ORDER}.json").unlink()
    for name in (None, "paper"):
        refuse(lambda name=name: account.world.make(BETWEEN_ORDER, None, account=name, **given), "for the account live, not paper")


def test_the_exploration_slot_does_not_reach_the_live_account(account: Account) -> None:
    """모의에서 시험 중인 후보는 실전의 묶음을 바꾸지 않는다. 설정에 그런 후보가 든 운용 시도도 가리키지 못한다.

    @doc: knowledge/semantic/design/Experiments.md#566-실전-계좌의-목표
    """
    account.write(account.pointer())
    before = account.make(book="before")
    line = PortfolioLine(
        passed_on=date(2024, 8, 1), chosen_on=date(2024, 7, 1), review_id="b" * 64, review_version=1, trial_count=3
    )
    new = PortfolioChoice(strategy="low_volatility", parameters={"slots": 5})
    entered_on = date(2024, 8, 20)
    queued = QueuedPortfolio(name="new", portfolio=new, line=line, queued_on=line.passed_on)
    slot = ExplorationSlot(base=account.setting, running=account.setting).add(queued, entered_on)
    slot = slot.enter(entered_on, lambda _: 0.1)
    ExplorationBook(account.world.allocations.directory).write(slot)
    paper = account.world.make(BETWEEN_ORDER, account.trial)
    assert "new" in paper["allocation"]["weights"]
    assert account.make() == before and "new" not in before["allocation"]["weights"]
    trial = account.add(slot.running)
    with pytest.raises(TargetsRefused, match="still on trial"):
        account.write(account.pointer(rule=LiveRule(allocation_trial=trial, setting_id=slot.running.id)))


def test_wrong_calls(account: Account) -> None:
    """실전의 길에 다른 고르는 값을 주거나, 실전의 이름을 다른 길에 주면 시작하지 않는다.

    @doc: knowledge/semantic/design/Experiments.md#566-실전-계좌의-목표
    """
    account.write(account.pointer())
    wrong: tuple[dict[str, object], ...] = (
        {"number": 1}, {"allocation": 1}, {"roll_start": ROLL}, {"cash_only": True}, {"policy_pointer": account.folder},
        {"close": date(2024, 9, 1)}, {"account": "paper"},
    )  # fmt: skip
    for changes in wrong:
        with pytest.raises(ValueError, match="alone fixes the targets"):
            account.make(book="wrong", **changes)
    for name in ("allocations", "live_ledger"):
        with pytest.raises(ValueError, match="needs the allocation journal and the live ledger"):
            account.make(book="wrong", **{name: None})
    for changes in ({}, {"cash_only": True}, {"policy_pointer": account.folder, "allocations": account.world.allocations}):
        with pytest.raises(ValueError, match="only from its own pointer"):
            account.world.make(BETWEEN_ORDER, None, book="wrong", account="live", **changes)
    # 모의의 길은 실전의 가리키는 파일을 읽지 못한다.
    with pytest.raises(TargetsRefused, match="unknown format"):
        account.world.make(
            BETWEEN_ORDER, None, book="wrong", policy_pointer=account.folder, allocations=account.world.allocations
        )
    account.put(account.pointer(prediction=dataclasses.replace(account.first, full_history=True)))
    with pytest.raises(ValueError, match="give the two ledgers"):
        account.make(book="wrong")
    assert not (account.world.folder / "wrong").exists()


class TestWriting:
    """write_live_pointer: 때, 앞 파일을 남김, 실패하면 그대로, 장부의 해시.

    @doc: knowledge/semantic/design/Experiments.md#566-실전-계좌의-목표
    """

    def test_the_file_before_is_kept(self, account: Account) -> None:
        path = account.folder / "current.json"
        assert account.write(account.pointer()) is None
        first = path.read_bytes()
        assert read_live_pointer(account.folder) == account.pointer()
        assert account.write(account.pointer()) is None and not (account.folder / "previous").exists()
        kept = account.write(account.cash())
        assert kept is not None and kept.read_bytes() == first and kept.parent == account.folder / "previous"
        assert kept.name.startswith("20240901T091000Z-")
        # 깨진 파일도 남기고 현금으로 바꿀 수 있다.
        path.write_bytes(b"{broken")
        broken = account.write(account.cash())
        assert broken is not None and broken.read_bytes() == b"{broken" and broken != kept
        assert read_live_pointer(account.folder) == account.cash()
        assert sorted(item.name for item in account.folder.iterdir()) == [".lock", "current.json", "previous"]

    def test_the_time_is_seen_again(self, account: Account) -> None:
        """검사하는 사이에 07:00이 지났거나 쓰일 첫날이 달라졌으면 바꾸지 않는다."""
        account.write(account.pointer())
        path = account.folder / "current.json"
        before = path.read_bytes()
        # 서울의 9월 2일 06:59
        early = dataclasses.replace(account.cash(), changed_at=datetime(2024, 9, 1, 21, 59, tzinfo=UTC))
        for later, message in ((timedelta(minutes=1), "between 07:00 and 18:00"), (timedelta(hours=12), "used from 2024-09-02")):
            with pytest.raises(ValueError, match=message):
                account.write(early, clock=lambda later=later: early.changed_at + later)
            assert path.read_bytes() == before
        with pytest.raises(ValueError, match="clock must have a time zone"):
            account.write(early, clock=lambda: datetime(2024, 9, 1, 21, 59))
        assert path.read_bytes() == before
        with pytest.raises(ValueError):
            # 시계를 주지 않으면 지금이다.
            account.write(early, clock=None)
        # 저녁에 만들어 자정을 넘기면 쓰일 첫날이 같다.
        account.write(account.cash(), clock=lambda: NIGHT + timedelta(hours=6))
        assert read_live_pointer(account.folder) == account.cash()

    def test_only_one_changes_at_a_time(self, account: Account, monkeypatch: pytest.MonkeyPatch) -> None:
        """다른 쪽이 쥐고 있으면 검사도 쓰기도 하지 않고 실패한다. 검사와 시각을 보는 동안에도 쥐고 있다."""
        account.write(account.pointer())
        before = sorted((item.name, item.read_bytes()) for item in account.folder.iterdir())
        monkeypatch.setattr(live_pointer_change, "_LOCK_SECONDS", 0.0)
        with write_lock(account.folder), monkeypatch.context() as patch:
            patch.setattr(live_pointer_change, "choose_live", lambda *_, **__: pytest.fail("not locked"))
            with pytest.raises(StorageError, match="is locked by another"):
                account.write(account.pointer(planned="b" * 64))
        assert sorted((item.name, item.read_bytes()) for item in account.folder.iterdir()) == before

        def other() -> datetime:
            with pytest.raises(StorageError, match="is locked by another"):
                account.write(account.pointer(planned="b" * 64))
            return NIGHT

        account.write(account.cash(), clock=other)
        assert read_live_pointer(account.folder) == account.cash()
        lock = account.folder / ".lock"
        lock.unlink()
        lock.symlink_to(account.world.folder / "elsewhere")
        with pytest.raises(ValueError, match="is a link"):
            account.write(account.pointer())
        assert not (account.world.folder / "elsewhere").exists()

    @pytest.mark.parametrize("has_before", [True, False])
    def test_a_failure_after_the_change(
        self, account: Account, monkeypatch: pytest.MonkeyPatch, has_before: bool
    ) -> None:
        """바꿔 넣은 뒤에 실패했다고 답하면 그 내용은 남지 않는다."""
        path = account.folder / "current.json"
        if has_before:
            account.write(account.pointer())
        before = path.read_bytes() if has_before else None
        real = os.fsync

        def fail(descriptor: int) -> None:
            if os.readlink(f"/proc/self/fd/{descriptor}") == str(account.folder.resolve()):
                assert path.read_bytes() != before
                raise OSError("the disk is gone")
            real(descriptor)

        monkeypatch.setattr(os, "fsync", fail)
        with pytest.raises(OSError, match="the disk is gone"):
            account.write(account.cash())
        assert (path.read_bytes() if path.exists() else None) == before

        # 되돌리기도 실패하면 새 내용이 남았을 수 있다고 알린다.
        def undo(*_: object, **__: object) -> None:
            raise PermissionError("read only")

        def fail_and_lock(descriptor: int) -> None:
            try:
                fail(descriptor)
            except OSError:
                monkeypatch.setattr(live_pointer_change, "write_atomically", undo)
                monkeypatch.setattr(Path, "unlink", undo)
                raise

        monkeypatch.setattr(os, "fsync", fail_and_lock)
        with pytest.raises(OSError, match="the disk is gone.*read only.*the new content may be there"):
            account.write(account.cash())
        assert read_live_pointer(account.folder) == account.cash()

    def test_a_failure_leaves_the_file(self, account: Account, tmp_path: Path) -> None:
        account.write(account.pointer())
        path = account.folder / "current.json"
        before = path.read_bytes()
        with pytest.raises(ValueError, match="needs the hash of the planned line"):
            account.write(dataclasses.replace(account.cash(), planned=None))
        with pytest.raises(ValueError, match="needs the two journals"):
            account.write(account.pointer(planned="b" * 64), journal=None)
        # 남기지 못하면 바꾸지 않는다.
        (account.folder / "previous").write_text("", encoding="utf-8")
        with pytest.raises(OSError):
            account.write(account.cash())
        (account.folder / "previous").unlink()
        (account.folder / "previous").symlink_to(tmp_path)
        with pytest.raises(ValueError, match="is a link"):
            account.write(account.cash())
        (account.folder / "previous").unlink()
        assert path.read_bytes() == before
        real = tmp_path / "real.json"
        path.rename(real)
        path.symlink_to(real)
        with pytest.raises(ValueError, match="not a regular file"):
            account.write(account.cash())
        assert real.read_bytes() == before
        path.unlink()
        # 남은 임시 파일이 링크여도 그 너머에 쓰지 않는다.
        (account.folder / ".current.json.tmp").symlink_to(real)
        account.write(account.cash())
        assert real.read_bytes() == before and not path.is_symlink()
        for place in (tmp_path / "gone", tmp_path / "linked"):
            if place.name == "linked":
                place.symlink_to(account.folder)
            with pytest.raises(ValueError, match="is not a folder"):
                write_live_pointer(place, account.cash())

    def test_when_it_may_change(self, account: Account) -> None:
        def at(hour: int, minute: int = 0) -> datetime:
            # 서울의 9월 2일
            return datetime(2024, 9, 1, 15, tzinfo=UTC) + timedelta(hours=hour, minutes=minute)

        for moment in (at(7), at(12), at(17, 59)):
            with pytest.raises(ValueError, match="between 07:00 and 18:00"):
                account.write(dataclasses.replace(account.cash(), changed_at=moment))
        assert not (account.folder / "current.json").exists()
        for moment in (at(0), at(6, 59), at(18), at(23, 59)):
            account.write(dataclasses.replace(account.cash(), changed_at=moment))

    @needs_torch
    def test_the_policy_must_be_older_than_its_first_day(self, account: Account, live: Live) -> None:  # noqa: F811
        live.place.parent.rename(account.folder / "policies")
        policy = LivePolicy(
            name=NAME, fingerprint=live.pointer["fingerprint"], test_id=live.pointer["test_id"],
            setting_id=live.pointer["setting_id"], training_end=date(2024, 8, 20), month="2024-08",
        )  # fmt: skip
        # 8월 20일까지 배운 정책은 20일 새벽에는 그날에 쓰이므로 안 되고, 그날 저녁에는 된다.
        early, late = datetime(2024, 8, 19, 21, tzinfo=UTC), datetime(2024, 8, 20, 9, tzinfo=UTC)
        with pytest.raises(TargetsRefused, match="learned up to 2024-08-20"):
            account.write(account.pointer(rule=None, policy=policy, changed_at=early))
        account.write(account.pointer(rule=None, policy=policy, changed_at=late))

    def test_the_full_history_needs_its_right(self, account: Account, monkeypatch: pytest.MonkeyPatch) -> None:
        pointer = account.pointer(prediction=dataclasses.replace(account.first, full_history=True))
        with pytest.raises(ValueError, match="give the two ledgers"):
            account.write(pointer)
        full = _full(account)
        with pytest.raises(ValueError, match="not accepted in layer 1"):
            account.write(pointer, full_history=full)
        assert not (account.folder / "current.json").exists()

    def test_the_ledger_knows_the_file(self, account: Account) -> None:
        """장부에 적고, 그 줄의 해시를 넣어 쓰고, 끝맺는다."""
        bundle = Bundle.from_document({
            "experiment_id": account.experiment_id, "rule": "equal_weight", "trial": account.trial,
            "choices": [choice.resolved() for choice in PORTFOLIOS.values()], "setting": {"rule": "equal_weight"},
        })  # fmt: skip
        draft = account.pointer(planned=None)
        change = live_ledger.plan_change(
            account.ledger, bundle=bundle, first_day=BETWEEN_ORDER, at=NIGHT, month="2024-08", by="command",
            pointer=live_ledger.pointer_digest(draft.to_document()),
        )  # fmt: skip
        account.write(dataclasses.replace(draft, planned=change.sha256))
        live_ledger.enter_change(account.ledger, change.number, at=NIGHT)
        now = live_ledger.read_ledger(account.ledger).current
        assert now is not None
        made = account.make()
        assert now.is_pointer(made["pointer"]) and not now.is_pointer(account.pointer().to_document())


def _full(account: Account) -> FullHistory:
    folder = account.world.folder
    return FullHistory(
        load_data=functools.partial(_stored_quotes, account.world.data_dir), first_day=date(2024, 1, 2),
        confirmation_directory=folder / "layer1", holdout_directory=folder / "holdout",
    )  # fmt: skip


def _no_history(_: date) -> None:
    raise AssertionError("the long history is opened")


class TestLength:
    """장부의 마지막 length 줄을 두 계좌가 함께 읽는다. 읽지 못하면 실전은 쉬고 모의는 앞의 길이를 잇는다.

    @doc: knowledge/semantic/design/Experiments.md#566-실전-계좌의-목표
    """

    @pytest.fixture
    def quick(self, account: Account, monkeypatch: pytest.MonkeyPatch) -> list[str]:
        """자격은 다른 시험이 본다. 목표를 셈하는 대신 어느 길이로 셈하려 했는지를 차례로 적는다.

        @doc: knowledge/semantic/design/Experiments.md#8-테스트
        """
        monkeypatch.setattr(targets, "require_eligible", lambda *_: None)
        asked: list[str] = []

        def make(history: object) -> tuple[dict, SimpleNamespace]:
            asked.append("tested" if history is None else "full")
            weights = {"weights": [], "cash": "1"}
            return {"close_day": "2024-09-01", "target": weights, "tranches": [], "allocation": {}}, SimpleNamespace(days={})

        def run(work: functools.partial) -> dict:
            data = _stored_quotes(account.world.data_dir, work.args[2])
            return targets._with_lengths(data, work.args[2], account.world.settings, work.keywords["lengths"], make)

        monkeypatch.setattr(targets, "_run_process", run)
        account.put(account.pointer(prediction=dataclasses.replace(account.first, full_history=True)))
        return asked

    @staticmethod
    def _paper(account: Account, day: date = BETWEEN_ORDER, **changes: object) -> dict[str, Any]:
        given = {"number": account.world.attempt, "full_history": _full(account), "live_ledger": account.ledger}
        return account.world.make(day, account.trial, **(given | changes))

    def test_the_line_of_this_first_layer(self, account: Account, quick: list[str]) -> None:
        def used(day: date) -> list[tuple[str, str | None]]:
            made = (account.make(day, full_history=_full(account)), self._paper(account, day))
            assert all("ledger" not in item for item in made)
            return [(item["full_history"]["used"], item["full_history"].get("reverted_by")) for item in made]

        full, by_ledger, by_before = ("full", None), ("tested", "ledger"), ("tested", "previous_targets")
        account.length("c" * 64, date(2024, 8, 27))
        assert used(date(2024, 8, 27)) == [full, full]
        account.length(account.experiment_id, date(2024, 8, 29))
        # 줄의 첫날 앞에는 듣지 않는다.
        assert used(date(2024, 8, 28)) == [full, full]
        del quick[:]
        assert used(date(2024, 8, 29)) == [by_ledger, by_ledger]
        # 긴 모델을 배우지 않고, 견주던 것도 더하지 않는다.
        assert quick == ["tested", "tested"]
        book = LengthBook(account.world.folder / "targets")
        assert sorted(book.read(account.experiment_id).days) == [date(2024, 8, 27), date(2024, 8, 28)]
        # 줄이 다른 1층의 것으로 바뀌어도 긴 길이로 돌아가지 않는다.
        account.length("d" * 64, date(2024, 8, 30))
        assert used(date(2024, 8, 30)) == [by_before, by_before]
        # 스스로 견준 기록이 돌아간 것은 앞처럼 적는다.
        check = LengthCheck(day_count=63, start=date(2024, 1, 2), end=date(2024, 8, 1), t=-3.0)
        book.write(account.experiment_id, LengthRecord(checks=(check,)))
        assert self._paper(account, date(2024, 8, 31))["full_history"].keys() == {
            "used", "first_day", "early_data", "compared_days", "checks", "tested", "problem",
        }  # fmt: skip

    def test_an_unknown_ledger(self, account: Account, quick: list[str]) -> None:
        full = _full(account)
        account.length(account.experiment_id, date(2024, 8, 27))
        assert self._paper(account, date(2024, 8, 27))["full_history"]["used"] == "tested"
        path = account.ledger / live_ledger.LEDGER_FILE_NAME
        good = path.read_bytes()
        path.write_bytes(good[:-3])
        # 그날 파일이 있어도, 현금이어도 실전은 쉰다.
        account.put(account.cash())
        assert account.refused()[0] is RefusalReason.NO_LEDGER
        account.put(account.pointer(prediction=dataclasses.replace(account.first, full_history=True)))
        for ledger in (account.ledger, account.world.folder / "gone"):
            assert account.refused(full_history=full, live_ledger=ledger)[0] is RefusalReason.NO_LEDGER
        made = self._paper(account, date(2024, 8, 28))
        assert made["ledger"] == "unknown" and made["full_history"]["reverted_by"] == "previous_targets"
        # 다른 1층, 깨진 앞 파일은 앞의 길이가 아니다. 앞의 길이를 모르면 스스로 견준 기록만 따른다.
        folder = account.world.folder / "other"
        folder.mkdir()
        before = made | {"day": "2024-08-29"}
        (folder / "2024-08-28.json").write_text(json.dumps(before | {"experiment_id": "0" * 64}), encoding="utf-8")
        (folder / "2024-08-30.json").write_text("{", encoding="utf-8")
        (folder / "2024-09-03.json").write_text(json.dumps(before), encoding="utf-8")
        found = self._paper(account, BETWEEN_ORDER, book="other")
        assert found["ledger"] == "unknown" and found["full_history"]["used"] == "full"
        # 모든 날로 배우지 않는 목표와 현금도 모름을 적는다.
        cash = account.world.make(BETWEEN_ORDER, None, book="cash", cash_only=True, live_ledger=account.ledger)
        assert cash["ledger"] == "unknown" and cash["target"]["cash"] == "1"
        path.write_bytes(good)
        assert "ledger" not in account.world.make(
            BETWEEN_ORDER, None, book="known", cash_only=True, live_ledger=account.ledger
        )

    def test_without_the_ledger_nothing_changes(self, account: Account, quick: list[str]) -> None:
        account.length(account.experiment_id, date(2024, 8, 27))
        made = [self._paper(account, day, live_ledger=None) for day in (date(2024, 8, 27), date(2024, 8, 28))]
        assert [item["full_history"]["used"] for item in made] == ["full", "full"]
        assert not {"ledger", "pointer", "account"} & made[0].keys()

    def test_the_targets_are_those_of_the_tested_length(
        self, account: Account, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """장부로 돌아간 날의 목표는 시험한 길이만으로 만든 것과 같고, 긴 시세는 열지도 견주지도 않는다."""
        monkeypatch.setattr(targets, "require_eligible", lambda *_: None)
        monkeypatch.setattr(targets, "run_due_checks", lambda *_: pytest.fail("the lengths are compared"))
        account.length(account.experiment_id, date(2024, 8, 27))
        full = dataclasses.replace(_full(account), load_data=_no_history)
        account.put(account.pointer(prediction=dataclasses.replace(account.first, full_history=True)))
        made = account.make(full_history=full)
        plain = account.world.make(BETWEEN_ORDER, account.trial, number=account.world.attempt)
        assert made["target"] == plain["target"] and made["allocation"] == plain["allocation"]
        assert made["full_history"]["used"] == "tested"


class TestCommand:
    """targets --live: 다른 고르는 값이 있으면 2, 목표를 내지 못하면 4, 모의의 명령은 앞과 같음.

    @doc: knowledge/semantic/design/Experiments.md#6-명령줄
    """

    DAY = "2024-09-04"

    @pytest.fixture
    def run(self, account: Account, monkeypatch: pytest.MonkeyPatch) -> Callable[..., int]:
        """명령을 부른다. 장부의 변수만 정해져 있다.

        @doc: knowledge/semantic/design/Experiments.md#8-테스트
        """
        folder = account.world.folder
        (folder / "settings.json").write_text(account.world.settings.to_json(), encoding="utf-8")
        (folder / "holidays.json").write_text('{"2024": []}', encoding="utf-8")
        for name in ("ACCOUNT", "TARGETS_ATTEMPT", "ALLOCATION_TRIAL", "ALLOCATION_START", "TARGETS_MODELS_DIR"):
            monkeypatch.delenv(f"ROBOFRAMEWORK_{name}", raising=False)
        monkeypatch.setenv("ROBOFRAMEWORK_LIVE_LEDGER_DIR", str(account.ledger))
        monkeypatch.setattr(cli, "make_daily_targets", functools.partial(targets.make_daily_targets, clock=lambda: STARTED))

        def run(*extra: str) -> int:
            return main([
                "targets", "--journal-dir", str(folder / "journal"), "--settings", str(folder / "settings.json"),
                "--data-dir", str(account.world.data_dir), "--market-holidays", str(folder / "holidays.json"),
                "--date", self.DAY, "--retrain-days", "10", *extra,
            ])  # fmt: skip

        return run

    @staticmethod
    def _live(account: Account, book: str = "live-targets") -> list[str]:
        folder = account.world.folder
        return ["--live", str(account.folder), "--targets-dir", str(folder / book), "--models-dir", str(folder / "m")]

    def test_only_the_pointer(
        self, account: Account, run: Callable[..., int], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
    ) -> None:
        account.write(account.pointer())
        base = self._live(account, "wrong")
        monkeypatch.setattr(targets, "_run_process", lambda work: pytest.fail("the targets are made"))
        for name, value in (
            ("TARGETS_ATTEMPT", "1"), ("TARGETS_ATTEMPT", "none"), ("ALLOCATION_TRIAL", "1"), ("ALLOCATION_START", "x"),
            ("ACCOUNT", "paper"),
        ):  # fmt: skip
            with monkeypatch.context() as patched:
                patched.setenv(f"ROBOFRAMEWORK_{name}", value)
                assert run(*base) == 2, name
                said = capsys.readouterr()
                assert (name in said.err or value in said.err) and not said.out
        for wrong in (
            ["--attempt", "1"], ["--attempt", "none"], ["--allocation", "1"], ["--roll-start", "2024-08-01"],
            ["--close", "2024-09-03"], ["--policy-pointer", str(account.folder)], ["--full-history"], ["--account", "paper"],
            ["--confirmation-dir", "x"],
        ):  # fmt: skip
            assert run(*base, *wrong) == 2, wrong
            assert not capsys.readouterr().out
        for name in ("--targets-dir", "--models-dir"):
            place = base.index(name)
            monkeypatch.setenv("ROBOFRAMEWORK_TARGETS_MODELS_DIR", str(account.world.folder / "models"))
            assert run(*base[:place], *base[place + 2 :]) == 2 and name in capsys.readouterr().err
        monkeypatch.setenv("ROBOFRAMEWORK_LIVE_LEDGER_DIR", "")
        assert run(*base) == 2 and "LIVE_LEDGER_DIR" in capsys.readouterr().err
        # 다른 길에 실전의 이름만 주는 것도 거절한다.
        assert run("--attempt", "none", "--account", "live", *base[2:]) == 2
        assert "only from its own pointer" in capsys.readouterr().err
        assert not (account.world.folder / "wrong").exists()

    def test_the_targets_and_the_refusals(
        self, account: Account, run: Callable[..., int], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
    ) -> None:
        base = self._live(account)
        assert run(*base) == 4
        refused = json.loads(capsys.readouterr().out)
        assert (refused["targets"], refused["reason"], refused["account"]) == (None, "no_policy", "live")
        account.write(account.pointer())
        # 이름을 함께 주어도 되고, 빈 변수는 없는 것이다.
        monkeypatch.setenv("ROBOFRAMEWORK_ACCOUNT", "live")
        monkeypatch.setenv("ROBOFRAMEWORK_TARGETS_ATTEMPT", "")
        assert run(*base) == 0
        made = json.loads(capsys.readouterr().out)
        assert (made["account"], made["close_day"]) == ("live", "2024-09-03") and made["target"]["weights"]
        assert made["pointer"] == account.pointer().to_document()
        (account.ledger / live_ledger.LEDGER_FILE_NAME).unlink()
        assert run(*base) == 4 and json.loads(capsys.readouterr().out)["reason"] == "no_ledger"

    def test_the_paper_command(
        self, account: Account, run: Callable[..., int], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
    ) -> None:
        """장부의 폴더를 정하지 않으면 읽지 않는다. 읽지 못하면 적고 알리되 목표는 낸다."""

        def made(book: str) -> tuple[bytes, str, str]:
            folder = account.world.folder / book
            assert run("--allocation", str(account.trial), "--roll-start", "2024-08-01", "--targets-dir", str(folder)) == 0
            said = capsys.readouterr()
            return (folder / f"{self.DAY}.json").read_bytes(), said.out, said.err

        known = made("known")
        path = account.ledger / live_ledger.LEDGER_FILE_NAME
        path.write_bytes(b"x")
        unknown = made("unknown")
        monkeypatch.setenv("ROBOFRAMEWORK_LIVE_LEDGER_DIR", "")
        plain = made("plain")
        assert known == plain and not plain[2]
        assert json.loads(unknown[0]) == json.loads(plain[0]) | {"ledger": "unknown"}
        assert "the live ledger cannot be read" in unknown[2]
