"""다시 배운 정책의 등록, 판정, 바꾸기와 되돌리기. 가리키는 파일과 정책의 폴더는 아침의 목표가 읽는 진짜 모양이고, 순수익의 답과
함께 굴린 기록, 시계는 지어낸 것이다.

@doc: knowledge/semantic/design/EngineRetrain.md#95-바꾸기와-되돌리기의-코드
"""

import datetime as dt
import json
import os
import shutil
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from roboframework.agents import retrain_change, retrain_judge, retrain_pointer, retrain_state
from roboframework.agents.errors import AgentFileError, AgentRefused
from roboframework.agents.execute import ChildResult
from roboframework.agents.retrain import MEMORY_TO_COMPARE, main, run_evening, run_night
from roboframework.agents.retrain_change import Changes, ask_rollback, check_at, register
from roboframework.agents.retrain_check import mean_difference, weights_problem
from roboframework.agents.retrain_judge import (
    AccountMonth,
    Report,
    account_month,
    account_return,
    compare_command,
    is_bundle_month,
    month_days,
    read_answer,
    read_report,
    shadow_problem,
    write_report,
)
from roboframework.agents.retrain_pointer import (
    Pointer,
    check_pointer,
    describe_policy,
    next_market_day,
    place_policy,
    policy_name,
    read_pending,
    read_pointer,
    write_pointer,
)
from roboframework.agents.retrain_state import MonthState, RetrainPlaces, gate_was_open, read_month, tell_change, write_month

pytest.importorskip("torch")

from tests.unit.roboframework.experiments.conftest import (  # noqa: E402, F401 - 픽스처다
    data_dir,
    experiment,
    in_process,
    research,
    settings,
    stay_here,
)
from tests.unit.roboframework.experiments.test_live_allocation import World, _setting, world  # noqa: E402, F401

KST = dt.timezone(dt.timedelta(hours=9))
HOLIDAYS = {2024: frozenset({dt.date(2024, 9, 16), dt.date(2024, 9, 17), dt.date(2024, 9, 18), dt.date(2024, 10, 3)})}
MONTH, NEXT = "2024-08", "2024-09"
DAYS = month_days(MONTH, HOLIDAYS)
SEPTEMBER = month_days(NEXT, HOLIDAYS)
LEARNED = "2024-07-31"
EVENING, NIGHT = dt.time(18, 10), dt.time(20, 55)


class _Dead(BaseException):
    """전원이 나간 것처럼, 뒷정리 없이 사라지는 부름."""


def _at(day: dt.date, time: dt.time = EVENING) -> dt.datetime:
    return dt.datetime.combine(day, time, KST)


@dataclass
class _Live:
    """등록된 정책 하나와 다시 배운 후보, 지어낸 순수익의 답을 둔 자리."""

    places: RetrainPlaces
    world: World
    clock: dt.datetime
    returns: dict[str, float] = field(default_factory=dict)
    asked: list[list[str]] = field(default_factory=list)
    rolled: list[list[str]] = field(default_factory=list)
    answer: Callable[[list[str]], ChildResult] | None = None
    number: int = 0

    def learn(self, folder: Path, month: str, end: str = LEARNED, seed: int | None = None) -> str:
        """다시 배운 `deploy/`를 만들고 지문을 준다. 배울 때마다 다른 정책이다."""
        from roboframework.experiments.policy_test import PolicyTestRequest
        from roboframework.experiments.targets import choose_policy

        self.number += 1
        made = self.world.trial(_setting(), policy_seed=self.number if seed is None else seed)
        found = choose_policy(self.world.allocations, made)
        attempt = self.world.journal.read(self.world.attempt)
        test_id = PolicyTestRequest(setting=found.setting, seed_count=2).id(attempt.experiment_id, self.world.settings.id)
        tests = self.world.folder / "policy_tests" / test_id[:12]
        tests.mkdir(parents=True, exist_ok=True)
        (tests / "policy_test.json").write_text(json.dumps({"id": test_id, "passed": True}))
        policy = folder / "seeds/0/policy"
        policy.mkdir(parents=True)
        for name, content in found.files.items():
            (policy / name).write_bytes(content)
        (folder / "junk.bin").write_text("not to be moved")
        (folder / "deploy.json").write_text(json.dumps({
            "format": "roboframework.deploy-policy", "format_version": 1, "finished_at": f"{month}-02T00:00:00+09:00",
            "based_on": {"test_id": test_id, "early_passed": True, "late_passed": True, "test_folder": str(tests),
                         "early_data": {"start": "2016-01-04"}},
            "setting": found.setting.to_document(), "setting_id": found.setting.id, "seeds": [0, 1], "rounds": 3,
            "training": {"start": "2020-01-02", "end": end}, "policy": "seeds/0/policy",
            "source": {"allocation_trial": made, "settings_id": self.world.settings.id, "trial_count": 1,
                       "prediction": {"attempt": self.world.attempt, "experiment_id": attempt.experiment_id}}}))
        return found.fingerprint

    def pointer(self, folder: Path, **changes: Any) -> Pointer:
        """folder의 정책을 `live/`에 두고 그것을 가리키는 파일의 내용을 준다."""
        found = describe_policy(folder)
        name = policy_name("base", found["fingerprint"])
        place_policy(self.places, folder, name, found["fingerprint"])
        first = {**found.pop("prediction"), "roll_start": "2024-06-03"}
        return Pointer(**{**found, "policy": name, "prediction": first, "stage": "settled", "changed_at": "2024-06-20T18:10:00+09:00",
                          "changed_by": "register", "used_from": "2024-08-01", "registered_from": "2024-06-03", "base": name, **changes})

    def candidate(self, month: str = MONTH, **changes: Any) -> str:
        """그달에 배우고 검사까지 지난 후보와, 날마다 함께 굴린 기록."""
        fingerprint = self.learn(self.places.work(month) / "deploy", month)
        write_month(self.places, MonthState(**{
            "month": month, "training_end": LEARNED, "stage": "checked", "test_id": self.now_used.test_id, "trial_count": 1,
            "files": {}, "check": {"fingerprint": fingerprint, "on": f"{month}-02", "max_weight_gap": 0.1, "flags": []}, **changes}))
        self.shadow(month, fingerprint)
        return fingerprint

    def shadow(self, month: str, fingerprint: str, skip: tuple[int, ...] = (), **changes: Any) -> None:
        for number, day in enumerate(month_days(month, HOLIDAYS)[2:]):
            path = self.places.root / "shadow" / month / f"{day}.json"
            path.parent.mkdir(parents=True, exist_ok=True)
            other = {"fingerprint": self.now_used.fingerprint, "refused": None, "decided": number == 0, "weights": {"cash": 1.0}}
            if number not in skip:
                path.write_text(json.dumps({"format": "roboframework.retrain-shadow", "format_version": 1, "day": str(day),
                                            "models": [other, {**other, "decided": number % 5 == 0, "fingerprint": fingerprint, **changes}]}))
            else:
                path.unlink(missing_ok=True)

    @property
    def now_used(self) -> Pointer:
        found = read_pointer(self.places)
        assert found is not None
        return found

    def learner(self, argv, env, fds, deadline, stop, started) -> ChildResult:
        argv = list(argv)
        assert "ROBOFRAMEWORK_RETRAIN_DIR" not in env
        if argv[3] == "shadow-targets":
            self.rolled.append(argv)
            return ChildResult(0)
        assert argv[3] == "compare-returns"
        self.asked.append(argv)
        return self.reply(argv) if self.answer is None else self.answer(argv)

    def reply(self, argv: list[str], **changes: Any) -> ChildResult:
        given = dict(zip(argv[4::2], argv[5::2], strict=True))
        sides = [describe_policy(Path(given[name]))["fingerprint"] for name in ("--first-policy", "--second-policy")]
        first, second = (self.returns.get(side, 0.0) for side in sides)
        days = [str(day) for day in month_days(given["--month"], HOLIDAYS) if str(day) >= given["--used-from"]]
        return ChildResult(0, output=json.dumps({
            "days": days, "first": {"identity": {"policy": {"fingerprint": sides[0]}}, "net_return": first},
            "second": {"identity": {"policy": {"fingerprint": sides[1]}}, "net_return": second},
            "difference": second - first, "luck_width": 0.01, "second_is_larger": second > first, **changes}))

    def look(self, day: dt.date, time: dt.time = EVENING):
        """살핌 하나. 저녁이나 밤."""
        self.clock = _at(day, time)
        run = run_evening if time == EVENING else run_night

        def sleep(seconds: float) -> None:
            self.clock += dt.timedelta(seconds=seconds)

        return run(self.places, holidays=HOLIDAYS, environ={"PATH": "/bin"}, now=lambda: self.clock, sleep=sleep,
                   learner=self.learner, memory=lambda: 30 * 10**9)

    def ask(self, name: str, **values: str) -> None:
        folder = self.places.root / "requests"
        folder.mkdir(exist_ok=True)
        (folder / f"{name}.json").write_text(json.dumps(values))

    def notices(self) -> list[tuple[str, str]]:
        path = self.places.root / "notices.jsonl"
        lines = [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []
        return [(line["key"], line["code"]) for line in lines]


@pytest.fixture
def live(world: World, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> _Live:  # noqa: F811
    """관문이 열리고, 정책 하나가 6월부터 돌고, 모의 계좌가 8월과 9월의 모든 날을 그때의 정책으로 매매한 자리.

    @doc: knowledge/semantic/design/EngineRetrain.md#95-바꾸기와-되돌리기의-코드
    """
    (tmp_path / "homework").mkdir()
    (tmp_path / "homework/compute.lock").write_text("")
    (tmp_path / "settings.json").write_text(world.settings.to_json())
    layer = {"passed": True, "evidence": "x"}
    (tmp_path / "gate").mkdir()
    (tmp_path / "gate/trade_gate.json").write_text(json.dumps({
        "format": "roboframework.trade-gate", "format_version": 1, "layer1": layer, "layer2": layer,
        "checked_at": "2024-06-01T00:00:00+09:00"}))
    places = RetrainPlaces(root=tmp_path / "trusted", data_dir=world.data_dir, journal_dir=world.journal.directory,
                           allocation_dir=world.allocations.directory, settings_file=tmp_path / "settings.json",
                           agents_dir=tmp_path / "agents", trade_gate_dir=tmp_path / "gate", is_auto=True)
    places.root.mkdir()
    found = _Live(places, world, _at(dt.date(2024, 9, 2)))
    found.learn(tmp_path / "first", "2024-06")
    write_pointer(places, found.pointer(tmp_path / "first"))

    def account(_: object, month: str, today: dt.date, __: object) -> AccountMonth:
        allocation = {"roll_start": "2024-06-03", "retrain_days": 20}
        return AccountMonth(traded=dict.fromkeys(month_days(month, HOLIDAYS), found.now_used.fingerprint),
                            targets=tmp_path / "targets.json", file={"allocation": allocation})

    monkeypatch.setattr(retrain_change, "account_month", account)
    return found


FIRST, SECOND = SEPTEMBER[0], SEPTEMBER[1]
LATER = month_days("2024-10", HOLIDAYS)[0]


def _added(live: _Live) -> tuple[str, str]:
    """후보가 이겨 더해진 자리로 만든다. 앞 모델과 더해진 모델의 지문을 준다."""
    before, new = live.now_used.fingerprint, live.candidate()
    live.returns[new] = 0.02
    live.look(FIRST)
    live.look(FIRST, NIGHT)
    assert live.now_used.fingerprint == new
    return before, new


# ── 더하기, 굳히기, 돌아가기 ──────────────────────────────────────────────────


def test_a_winning_candidate_is_told_first_and_added_at_the_next_check(live: _Live) -> None:
    """후보의 순수익이 크면 첫 거래일 저녁에 알리고, 바꾸는 것은 그 밤이다. 정책의 파일만 옮기고, 앞 모델은 한 걸음 남는다. 다음
    날부터 쓰인다.

    @doc: knowledge/semantic/design/EngineRetrain.md#95-바꾸기와-되돌리기의-코드
    """
    before, new = live.now_used, live.candidate()
    live.returns[new] = 0.02
    live.look(FIRST)
    report = read_report(live.places, MONTH)
    assert (report.stage, report.action, report.next) == ("judged", "add", new) and live.now_used == before
    assert report.candidate["difference"] == 0.02 and report.trial is None
    (argv,) = live.asked
    given = dict(zip(argv[4::2], argv[5::2], strict=True))
    # 바꾼 것은 첫 거래일 저녁이라 둘째 거래일부터 견준다.
    assert (given["--month"], given["--used-from"]) == (MONTH, str(DAYS[1])) and given["--market-holidays"]
    assert live.notices() == [("judged:2024-08:2024-09-02 evening", "add")]
    live.look(FIRST, NIGHT)
    now = live.now_used
    assert (now.fingerprint, now.stage, now.changed_by, now.used_from, now.month) == (new, "added", "add", str(SECOND), MONTH)
    assert now.previous == before.alone and now.base == before.base and now.judged_month == MONTH
    folder = live.places.live / "policies" / now.policy
    assert sorted(path.name for path in folder.rglob("*") if path.is_file()) == ["deploy.json", "policy.json", "weights.safetensors"]
    assert read_report(live.places, MONTH).stage == "applied" and read_month(live.places, MONTH).reason == "judged"
    for time in (EVENING, NIGHT):
        live.look(SECOND, time)
    assert live.now_used == now and len(live.asked) == 1
    assert [key for key, _ in live.notices()] == ["judged:2024-08:2024-09-02 evening", "applied:2024-08:2024-09-02 evening"]


@pytest.mark.parametrize(("change", "action", "stage"), [(0.03, "settle", "settled"), (0.02, "rollback", "settled"), (0.01, "rollback", "settled")])
def test_the_added_model_must_win_its_month(live: _Live, change: float, action: str, stage: str) -> None:
    """돌려 본 달에 이전 모델보다 크면 굳고, 비기거나 지면 앞 모델로 돌아간다. 돌아가도 되돌릴 자리에 진 모델이 남는다.

    @doc: knowledge/semantic/design/EngineRetrain.md#96-판정의-코드
    """
    before, new = _added(live)
    live.returns.update({before: 0.02, new: change})
    live.look(LATER)
    report = read_report(live.places, NEXT)
    assert (report.action, report.trial["won"]) == (action, action == "settle") and live.now_used.stage == "added"
    live.look(LATER, NIGHT)
    now = live.now_used
    assert (now.fingerprint, now.stage) == (new if action == "settle" else before, stage)
    assert now.previous.fingerprint == (before if action == "settle" else new)
    assert now.changed_by == ("settle" if action == "settle" else "rule_back") and now.judged_month == NEXT


def test_a_losing_candidate_changes_nothing(live: _Live) -> None:
    """후보가 비기거나 지면 그대로 두고 후보를 닫는다.

    @doc: knowledge/semantic/design/EngineRetrain.md#96-판정의-코드
    """
    before = live.now_used
    live.candidate()
    live.look(FIRST)
    report = read_report(live.places, MONTH)
    assert (report.action, report.candidate["reason"]) == ("keep", "not_larger")
    live.look(FIRST, NIGHT)
    assert live.now_used == before and read_month(live.places, MONTH).ended


def test_the_trial_and_the_next_candidate_are_judged_together(live: _Live) -> None:
    """더해진 모델이 지고 새 후보가 이전 모델을 이기면 새 후보를 더하고, `previous`는 진 모델이 아니라 이긴 쪽이다. 더는 쓰지 않는
    정책의 폴더는 지운다.

    @doc: knowledge/semantic/design/EngineRetrain.md#96-판정의-코드
    """
    before, tried = _added(live)
    lost = live.now_used.policy
    new = live.candidate(NEXT)
    live.returns.update({before: 0.02, tried: 0.01, new: 0.03})
    live.look(LATER)
    # 후보의 상대는 진 모델이 아니라 이긴 쪽이다.
    assert read_report(live.places, NEXT).candidate["first"] == before
    live.look(LATER, NIGHT)
    now = live.now_used
    assert (now.fingerprint, now.stage, now.previous.fingerprint) == (new, "added", before)
    assert not (live.places.live / "policies" / lost).exists()
    assert {path.name for path in (live.places.live / "policies").iterdir()} == {now.policy, now.previous.policy}


# ── 이기지 못한 까닭 ──────────────────────────────────────────────────────────


@pytest.mark.parametrize(("spoil", "reason"), [
    (lambda live, new: shutil.rmtree(live.places.root / "shadow"), "not_shadowed"),
    (lambda live, new: live.shadow(MONTH, new, skip=tuple(range(5, 10))), "shadow_missed"),
    (lambda live, new: live.shadow(MONTH, new, refused="no_inputs"), "only_candidate_refused"),
    (lambda live, new: live.shadow(MONTH, new, decided=False), "few_decisions"),
    (lambda live, new: live.shadow(MONTH, new, weights={"cash": 0.5, "a": 0.6}), "bad_weights"),
])
def test_a_candidate_with_a_problem_is_not_added(live: _Live, spoil: Callable, reason: str) -> None:
    """수익이 커도 함께 굴린 한 달에 탈이 있거나 굴린 기록이 없으면 더하지 않는다. 견준 수익은 사람이 보게 남긴다.

    @doc: knowledge/semantic/design/EngineRetrain.md#96-판정의-코드
    """
    before, new = live.now_used, live.candidate()
    live.returns[new] = 0.05
    spoil(live, new)
    live.look(FIRST)
    report = read_report(live.places, MONTH)
    assert (report.action, report.candidate["reason"], report.candidate["second_return"]) == ("keep", reason, 0.05)
    live.look(FIRST, NIGHT)
    assert live.now_used == before


@pytest.mark.parametrize(("used", "previous", "reason"), [
    (None, None, "only_candidate_refused"), ("no_inputs", None, "candidate_refused"),
    (None, "no_policy", "candidate_refused"), ("no_inputs", "no_inputs", "shadow_missed"),
])
def test_a_refusal_shared_with_another_model_has_its_own_name(live: _Live, used: str | None, previous: str | None, reason: str) -> None:
    """후보가 거부된 날에 다른 모델이 모두 냈는지, 일부만 냈는지, 모두 거부됐는지를 가른다.

    @doc: knowledge/semantic/design/EngineRetrain.md#96-판정의-코드
    """
    new = "c" * 64
    live.shadow(MONTH, new, refused="no_inputs")
    days = month_days(MONTH, HOLIDAYS)[2:]
    for day in days:
        path = live.places.root / "shadow" / MONTH / f"{day}.json"
        record = json.loads(path.read_text())
        record["models"][0]["refused"] = used
        record["models"].append({**record["models"][0], "fingerprint": "d" * 64, "refused": previous})
        path.write_text(json.dumps(record))
    assert shadow_problem(live.places, SimpleNamespace(month=MONTH), new, days) == reason


def test_no_candidate_in_the_first_month_of_a_registration(live: _Live) -> None:
    """사람이 등록한 묶음이 온전히 돈 첫 달에는 더하지 않는다. 그 앞달 가운데 등록했으면 그달이고, 첫 거래일에 처음 썼으면 그달이다.

    @doc: knowledge/semantic/design/EngineRetrain.md#96-판정의-코드
    """
    for since, is_first in ((dt.date(2024, 7, 1), False), (dt.date(2024, 7, 2), True), (DAYS[0], True), (DAYS[1], False)):
        pointer = replace(live.now_used, registered_from=str(since))
        assert is_bundle_month(pointer, DAYS, HOLIDAYS) is is_first
    write_pointer(live.places, replace(live.now_used, registered_from="2024-07-10"))
    live.returns[live.candidate()] = 0.05
    live.look(FIRST)
    assert read_report(live.places, MONTH).candidate["reason"] == "first_month"


def test_few_traded_days_lose_the_trial(live: _Live, monkeypatch: pytest.MonkeyPatch) -> None:
    """돌려 본 달에 그 모델로 매매한 날이 5분의 4보다 적으면 수익이 커도 돌아간다.

    @doc: knowledge/semantic/design/EngineRetrain.md#96-판정의-코드
    """
    before, new = _added(live)
    real = retrain_change.account_month

    def missed(*args: Any) -> AccountMonth:
        found = real(*args)
        return replace(found, traded={day: None if number % 4 == 0 else item for number, (day, item) in enumerate(found.traded.items())})

    monkeypatch.setattr(retrain_change, "account_month", missed)
    live.returns[new] = 0.09
    live.look(LATER)
    report = read_report(live.places, NEXT)
    assert (report.action, report.trial["reason"], report.trial["second_return"]) == ("rollback", "few_traded_days", 0.09)


@pytest.mark.parametrize("reason", ["not_final", "crash"])
def test_an_uncounted_month_waits_and_then_loses(live: _Live, reason: str) -> None:
    """셈할 수 없으면 다음 살핌에 다시 묻고, 셋째 거래일의 밤까지 안 되면 이기지 못한 것으로 정한다. 알림은 하루에 하나다.

    @doc: knowledge/semantic/design/EngineRetrain.md#96-판정의-코드
    """
    before, new = _added(live)
    live.answer = lambda argv: ChildResult(4, output=json.dumps({"comparison": None, "reason": reason, "message": ""})) \
        if reason != "crash" else ChildResult(-9)
    october = month_days("2024-10", HOLIDAYS)
    for day in october[:3]:
        for time in (EVENING, NIGHT):
            report = read_report(live.places, NEXT)
            assert report is None or report.stage == "asking"
            live.look(day, time)
    report = read_report(live.places, NEXT)
    assert (report.stage, report.action, report.attempts) == ("judged", "rollback", 6) and live.now_used.fingerprint == new
    assert report.trial["reason"].startswith("uncountable:")
    live.look(october[3])
    assert live.now_used.fingerprint == before
    assert len([key for key, _ in live.notices() if key.startswith("waiting:")]) == 3


def test_a_lasting_refusal_is_final_at_once(live: _Live) -> None:
    """기다려도 달라지지 않는 거절(묶음을 알 수 없음)은 바로 정한다. 물은 것과 다른 정책의 답도 그렇다.

    @doc: knowledge/semantic/design/EngineRetrain.md#96-판정의-코드
    """
    _added(live)
    live.answer = lambda argv: ChildResult(4, output=json.dumps({"comparison": None, "reason": "unknown_bundle", "message": "x"}))
    live.look(LATER)
    assert read_report(live.places, NEXT).trial["reason"] == "uncountable:unknown_bundle"
    days = [dt.date(2024, 9, 3)]
    good = json.loads(live.reply(live.asked[-1]).output) | {"days": ["2024-09-03"]}
    names = [good[side]["identity"]["policy"]["fingerprint"] for side in ("first", "second")]
    assert read_answer(ChildResult(0, output=json.dumps(good)), *names, days)["is_larger"] is True
    assert read_answer(ChildResult(0, output=json.dumps(good)), *reversed(names), days) == "other_answer"
    for wrong in ({"days": []}, {"second_is_larger": 1}, {"difference": None}):
        assert read_answer(ChildResult(0, output=json.dumps(good | wrong)), *names, days) == "other_answer"
    assert read_answer(ChildResult(0, output="x"), *names, days) == "crashed"


# ── 두 번 하지 않기 ───────────────────────────────────────────────────────────


@pytest.mark.parametrize("name", ["write_json", "append_line"])
def test_wherever_it_is_cut_a_change_happens_once(live: _Live, monkeypatch: pytest.MonkeyPatch, name: str) -> None:
    """판정과 바꾸기의 모든 쓰기의 앞뒤에서 끊어도, 이은 끝은 끊지 않은 것과 같다: 한 번 더해지고, 앞 모델이 남고, 같은 알림은
    하나다. 같은 견줌의 답은 명령이 남겨 두므로 다시 물어도 같다.

    @doc: knowledge/semantic/design/EngineRetrain.md#95-바꾸기와-되돌리기의-코드
    """
    before, new = live.now_used, live.candidate()
    live.returns[new] = 0.02
    saved = live.places.root.with_name("saved")
    shutil.copytree(live.places.root, saved)
    cut = {"left": 0, "after": False, "seen": 0}

    def cutting(real: Callable) -> Callable:
        def write(*args: Any, **kwargs: Any) -> Any:
            cut["left"] -= 1
            cut["seen"] += 1
            if cut["left"] == 0 and not cut["after"]:
                raise _Dead
            found = real(*args, **kwargs)
            if cut["left"] == 0:
                raise _Dead
            return found
        return write

    for module in (retrain_state, retrain_judge, retrain_pointer):
        if hasattr(module, name):
            monkeypatch.setattr(module, name, cutting(getattr(module, name)))
    checks = [(FIRST, EVENING), (FIRST, NIGHT), (SECOND, EVENING), (SECOND, NIGHT)]
    ends = set()
    whole = 0
    for at in range(40):
        for after in (False, True):
            shutil.rmtree(live.places.root)
            shutil.copytree(saved, live.places.root)
            cut.update(left=at, after=after, seen=0)
            changes = []
            for day, time in checks:
                try:
                    live.look(day, time)
                except _Dead:
                    pass
                if live.now_used.fingerprint != before.fingerprint:
                    changes.append((live.now_used.fingerprint, live.now_used.changed_at))
            assert set(changes) == {changes[0]} and changes[0][0] == new, (at, after)
            now = live.now_used
            assert now.previous == before.alone and read_report(live.places, MONTH).stage == "applied"
            assert read_month(live.places, MONTH).ended
            told = [key for key, _ in live.notices()]
            assert len(told) == len(set(told)) and sum(key.startswith("applied:") for key in told) == 1
            ends.add(now.fingerprint)
            whole = max(whole, cut["seen"])
    assert ends == {new} and whole < 39  # 모든 쓰기를 한 번씩 끊었다


def test_a_change_from_elsewhere_drops_the_judgment(live: _Live) -> None:
    """알린 뒤에 쓰는 모델이 달라졌으면(되돌리기, 새 등록) 그 판정대로 바꾸지 않는다.

    @doc: knowledge/semantic/design/EngineRetrain.md#95-바꾸기와-되돌리기의-코드
    """
    before, new = _added(live)
    live.returns[new] = 0.05
    live.look(LATER)
    assert read_report(live.places, NEXT).action == "settle"
    live.ask("b1", action="rollback", month=MONTH, fingerprint=before[:16])
    live.look(LATER, NIGHT)
    assert (live.now_used.fingerprint, live.now_used.changed_by) == (before, "rollback")
    assert (read_report(live.places, NEXT).stage, read_report(live.places, NEXT).reason) == ("dropped", "policy_changed")


# ── 저절로 바꾸지 않기 ────────────────────────────────────────────────────────


def test_off_only_tells(live: _Live) -> None:
    """처음 값(`off`)이면 판정해 알리기만 하고 바꾸지 않는다. 사람의 되돌리기는 된다.

    @doc: knowledge/semantic/design/EngineRetrain.md#95-바꾸기와-되돌리기의-코드
    """
    live.places = replace(live.places, is_auto=False)
    before, new = live.now_used, live.candidate()
    live.returns[new] = 0.05
    live.look(FIRST)
    live.look(FIRST, NIGHT)
    assert live.now_used == before and read_report(live.places, MONTH).stage == "held"
    assert live.notices()[-1] == ("held:2024-08:2024-09-02 evening", "add")
    # 나중에 켜도 미뤄 둔 후보는 되살아나지 않는다.
    live.places = replace(live.places, is_auto=True)
    live.look(SECOND)
    live.look(SECOND, NIGHT)
    assert live.now_used == before


def test_a_held_trial_is_told_again_after_it_is_turned_on(live: _Live) -> None:
    """돌려 본 달의 판정을 꺼진 동안 미뤘으면, 켠 뒤 다시 알리고 그다음 살핌에 바꾼다.

    @doc: knowledge/semantic/design/EngineRetrain.md#95-바꾸기와-되돌리기의-코드
    """
    before, new = _added(live)
    auto = live.places
    live.places = replace(auto, is_auto=False)
    live.returns[before] = 0.05
    live.look(LATER)
    live.look(LATER, NIGHT)
    assert live.now_used.fingerprint == new and read_report(live.places, NEXT).stage == "held"
    live.places = auto
    day = next_market_day(LATER, HOLIDAYS)
    live.look(day)
    assert live.now_used.fingerprint == new and live.notices()[-1] == (f"judged:2024-09:{day} evening", "rollback")
    live.look(day, NIGHT)
    assert live.now_used.fingerprint == before


# ── 관문 ──────────────────────────────────────────────────────────────────────


def _no_file(live: _Live) -> None:
    (live.places.trade_gate_dir / "trade_gate.json").unlink()


@pytest.mark.parametrize("at", ["before the judgment", "before the change"])
def test_a_closed_gate_stops_the_judgment_and_the_change(live: _Live, at: str) -> None:
    """관문의 표시가 없어지면 판정도 바꾸기도 하지 않고, 쓰던 모델은 그대로이고, 관문의 알림은 한 번이다. 다시 열려도 그달의
    후보는 닫혀 있다.

    @doc: knowledge/semantic/design/EngineRetrain.md#95-바꾸기와-되돌리기의-코드
    """
    before, new = live.now_used, live.candidate()
    live.returns[new] = 0.05
    gate = live.places.trade_gate_dir / "trade_gate.json"
    content = gate.read_text()
    if at == "before the change":
        live.look(FIRST)
    _no_file(live)
    for time in (EVENING, NIGHT):
        live.look(FIRST if time == NIGHT else SECOND if at == "before the change" else FIRST, time)
    assert read_report(live.places, MONTH).stage == "dropped" and read_month(live.places, MONTH).ended
    assert [code for key, code in live.notices() if key == "gate"] == ["gate_missing"]
    gate.write_text(content)
    for time in (EVENING, NIGHT):
        live.look(SEPTEMBER[2], time)
    assert live.now_used == before


def test_a_month_with_a_closed_gate_has_no_judgment(live: _Live) -> None:
    """지난달에 관문이 하루라도 닫혔으면 그달은 판정하지 않는다.

    @doc: knowledge/semantic/design/EngineRetrain.md#96-판정의-코드
    """
    tell_change(live.places, "gate", "gate_missing", _at(DAYS[5]))
    tell_change(live.places, "gate", None, _at(DAYS[6]))
    assert not gate_was_open(live.places, MONTH) and gate_was_open(live.places, NEXT) and gate_was_open(live.places, "2024-07")
    live.returns[live.candidate()] = 0.05
    live.look(FIRST)
    assert read_report(live.places, MONTH).reason == "gate_was_closed" and live.asked == []


# ── 사람의 버튼과 명령 ────────────────────────────────────────────────────────


def test_a_block_keeps_the_present_model(live: _Live) -> None:
    """알린 뒤 다음 살핌 앞에 막으면 바꾸지 않는다. 두 번 눌러도 같은 답이다.

    @doc: knowledge/semantic/design/EngineRetrain.md#95-바꾸기와-되돌리기의-코드
    """
    before, new = live.now_used, live.candidate()
    live.returns[new] = 0.05
    live.look(FIRST)
    for name in ("a", "b"):
        live.ask(name, action="block", month=MONTH, fingerprint=new[:16])
    live.look(FIRST, NIGHT)
    assert live.now_used == before and read_report(live.places, MONTH).stage == "blocked"
    assert [code for key, code in live.notices() if key.startswith("request:")] == ["blocked", "blocked"]
    assert list((live.places.root / "requests").iterdir()) == [] and read_month(live.places, MONTH).ended


def test_a_block_of_a_return_keeps_the_added_model(live: _Live) -> None:
    """돌려 본 모델이 져 돌아간다는 알림을 막으면 그 모델이 굳고, 다음 달에 다시 돌아가지 않는다.

    @doc: knowledge/semantic/design/EngineRetrain.md#95-바꾸기와-되돌리기의-코드
    """
    before, new = _added(live)
    live.returns[before] = 0.05
    live.look(LATER)
    live.ask("a", action="block", month=NEXT, fingerprint=before[:16])
    live.look(LATER, NIGHT)
    assert (live.now_used.fingerprint, live.now_used.stage, live.now_used.changed_by) == (new, "settled", "block")
    assert read_report(live.places, NEXT).stage == "blocked"


def test_a_late_block_turns_the_change_back(live: _Live) -> None:
    """이미 바뀐 뒤에 온 막기는 되돌리기로 다룬다. 같은 단추를 두 번 눌러도 앞뒤로 오가지 않는다.

    @doc: knowledge/semantic/design/EngineRetrain.md#95-바꾸기와-되돌리기의-코드
    """
    before, new = _added(live)
    for name in ("a", "b"):
        live.ask(name, action="block", month=MONTH, fingerprint=new[:16])
    live.look(SECOND)
    assert (live.now_used.fingerprint, live.now_used.previous.fingerprint) == (before, new)
    assert [code for key, code in live.notices() if key.startswith("request:")] == [f"rolled_back:{live.now_used.policy}", "stale"]


def test_a_rollback_by_hand_goes_one_step(live: _Live) -> None:
    """명령으로 되돌리면 다음 살핌에 앞 모델로 돌아간다. 다시 되돌리면 되돌린 것이 취소된다. 앞 모델이 없으면 거절한다.

    @doc: knowledge/semantic/design/EngineRetrain.md#95-바꾸기와-되돌리기의-코드
    """
    with pytest.raises(AgentRefused, match="no earlier policy"):
        ask_rollback(live.places, "command-1")
    before, new = _added(live)
    ask_rollback(live.places, "command-1")
    assert live.now_used.fingerprint == new
    live.look(SECOND)
    assert (live.now_used.fingerprint, live.now_used.stage) == (before, "settled")
    ask_rollback(live.places, "command-2")
    live.look(SECOND, NIGHT)
    assert (live.now_used.fingerprint, live.now_used.stage) == (new, "settled")


def test_requests_can_only_name_what_we_told(live: _Live) -> None:
    """모르는 동작, 다른 지문이나 달, 이름이 틀린 파일은 아무것도 바꾸지 않는다.

    @doc: knowledge/semantic/design/EngineRetrain.md#95-바꾸기와-되돌리기의-코드
    """
    before, new = _added(live)
    now = live.now_used
    live.ask("a", action="rollback", month=MONTH, fingerprint=new[:16])
    live.ask("b", action="rollback", month="2024-05", fingerprint=before[:16])
    live.ask("c", action="add", month=MONTH, fingerprint=before[:16])
    live.ask("d", action="block", month="../../x", fingerprint=before[:16])
    live.ask("e", action="rollback", month=MONTH, fingerprint=before)
    (live.places.root / "requests/f.json").write_text("{")
    (live.places.root / "requests/g h.json").write_text(json.dumps(
        {"action": "rollback", "month": MONTH, "fingerprint": before[:16]}))
    live.look(SECOND)
    assert live.now_used == now
    assert {key[-1]: code for key, code in live.notices() if key.startswith("request:")} == {
        "a": "stale", "b": "stale", "c": "broken", "d": "stale", "e": "broken", "f": "broken"}
    assert [path.name for path in (live.places.root / "requests").iterdir()] == ["g h.json"]


def test_nothing_changes_between_the_checks(live: _Live) -> None:
    """바꾸는 때는 18:00부터 다음 날 01:00까지뿐이다. 자정을 넘긴 밤은 앞날의 밤이다.

    @doc: knowledge/semantic/design/EngineRetrain.md#95-바꾸기와-되돌리기의-코드
    """
    assert check_at(_at(FIRST, dt.time(17, 59))) is None and check_at(_at(FIRST, dt.time(1))) is None
    assert check_at(_at(SECOND, dt.time(0, 59))).slot == f"{FIRST} night"
    assert check_at(_at(FIRST, dt.time(20, 54))).slot == f"{FIRST} evening"
    before, _ = _added(live)
    live.ask("a", action="rollback", month=MONTH, fingerprint=before[:16])
    now = live.now_used
    live.look(SECOND, dt.time(9))
    assert live.now_used == now


# ── 등록 ──────────────────────────────────────────────────────────────────────


@pytest.fixture
def fresh(live: _Live, monkeypatch: pytest.MonkeyPatch) -> _Live:
    """아직 아무것도 등록하지 않은 자리. 굴리기의 첫날만 지어낸 시세에 맞춘다.

    @doc: knowledge/semantic/design/EngineRetrain.md#95-바꾸기와-되돌리기의-코드
    """
    shutil.rmtree(live.places.live)
    monkeypatch.setattr(retrain_change, "_DEFAULT_ROLL_START", dt.date(2024, 8, 1))
    return live


def _register(live: _Live, folder: Path, confirm: str | None = None, load: Callable = lambda folder: None,
              day: dt.date = FIRST, *, holdout_warm_start: bool = False) -> Mapping[str, Any]:
    return register(live.places, folder, holidays=HOLIDAYS, now=_at(day, dt.time(12)), confirm=confirm, load=load,
                    holdout_warm_start=holdout_warm_start)


def test_a_registration_needs_a_second_look(fresh: _Live, tmp_path: Path) -> None:
    """처음에는 무엇이 될지만 보이고, 지문의 앞자리를 다시 주어야 등록된다. 첫 등록은 바로 쓰고 다음 거래일부터 쓰인다.

    @doc: knowledge/semantic/design/EngineRetrain.md#95-바꾸기와-되돌리기의-코드
    """
    fingerprint = fresh.learn(tmp_path / "one", "2024-08")
    shown = _register(fresh, tmp_path / "one")
    assert shown["result"] == "to_confirm" and shown["confirm"] == fingerprint[:16] and shown["top_attempt"] == fresh.world.attempt
    assert read_pointer(fresh.places) is None and not fresh.places.live.exists()
    with pytest.raises(AgentRefused, match="does not match"):
        _register(fresh, tmp_path / "one", "0" * 16)
    with pytest.raises(AgentRefused, match="cannot be used: no_policy"):
        _register(fresh, tmp_path / "one", fingerprint[:16], load=lambda folder: "no_policy")
    assert read_pointer(fresh.places) is None and not fresh.places.live.exists()
    assert _register(fresh, tmp_path / "one", fingerprint[:16])["result"] == "registered"
    now = fresh.now_used
    assert (now.used_from, now.registered_from, now.stage, now.base) == (str(SECOND), str(SECOND), "settled", now.policy)
    assert now.prediction["roll_start"] == "2024-08-01" and now.previous is None
    with pytest.raises(AgentRefused, match="already in use"):
        _register(fresh, tmp_path / "one", fingerprint[:16])


def test_paper_registration_can_warm_up_during_the_holdout(
    fresh: _Live, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """모의 예열을 택해도 홀드아웃이 끝난 뒤에 등록하며, 확인한 정책과 예열 방식이 함께 쓰인다.

    @doc: knowledge/semantic/design/EngineRetrain.md#92-단계-3-시도-번호에서-넘어가는-법
    """
    from roboframework.experiments.journal import ExperimentJournal

    folder = tmp_path / "one"
    fresh.learn(folder, "2024-08")
    read = ExperimentJournal.read

    def during_holdout(journal: ExperimentJournal, number: int):
        attempt = read(journal, number)
        if number != fresh.world.attempt:
            return attempt
        return replace(attempt, result={**attempt.result, "split": {
            "holdout_start": "2024-08-03", "holdout_end": "2024-08-30",
        }})

    monkeypatch.setattr(ExperimentJournal, "read", during_holdout)
    with pytest.raises(AgentRefused, match="after the close"):
        _register(fresh, folder)
    with pytest.raises(AgentRefused, match="after the close of 2024-08-30"):
        _register(fresh, folder, day=dt.date(2024, 8, 29), holdout_warm_start=True)

    shown = _register(fresh, folder, holdout_warm_start=True)
    assert read_pointer(fresh.places) is None
    assert shown["prediction"]["roll_start"] == "2024-08-03"
    assert shown["prediction"]["holdout_warm_start"] is True
    saved = _register(fresh, folder, shown["confirm"], holdout_warm_start=True)
    assert saved["result"] == "registered" and saved["used_from"] == str(SECOND)
    assert fresh.now_used.prediction == shown["prediction"]


def test_a_second_registration_waits_for_a_check(fresh: _Live, tmp_path: Path) -> None:
    """두 번째부터는 기다리다가 다음 살핌에 바뀌고, 앞의 정책은 되돌릴 자리에 남고, 배우던 달과 후보, 판정은 닫힌다.

    @doc: knowledge/semantic/design/EngineRetrain.md#95-바꾸기와-되돌리기의-코드
    """
    one, two = fresh.learn(tmp_path / "one", "2024-08"), fresh.learn(tmp_path / "two", "2024-08")
    _register(fresh, tmp_path / "one", one[:16])
    fresh.candidate()
    assert _register(fresh, tmp_path / "two", two[:16])["result"] == "waiting" and fresh.now_used.fingerprint == one
    fresh.look(SECOND, dt.time(9))
    assert fresh.now_used.fingerprint == one and read_pending(fresh.places).fingerprint == two
    with pytest.raises(AgentRefused, match="another registration"):
        _register(fresh, tmp_path / "two", two[:16])
    assert fresh.look(SECOND).problem is None
    now = fresh.now_used
    assert (now.fingerprint, now.previous.fingerprint, now.used_from) == (two, one, str(SEPTEMBER[2]))
    assert now.registered_from == now.used_from and read_pending(fresh.places) is None
    assert read_month(fresh.places, MONTH).reason == "registration_changed"


def test_a_registration_cut_after_the_change_is_finished(fresh: _Live, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """기다리던 등록을 바꿔 넣은 바로 뒤에 끊겨도 다음 살핌은 다시 바꾸지 않고 나머지만 한다(앞 정책이 자기 자신이 되지 않음).

    @doc: knowledge/semantic/design/EngineRetrain.md#95-바꾸기와-되돌리기의-코드
    """
    one, two = fresh.learn(tmp_path / "one", "2024-08"), fresh.learn(tmp_path / "two", "2024-08")
    _register(fresh, tmp_path / "one", one[:16])
    _register(fresh, tmp_path / "two", two[:16])

    def dead(*_: object) -> None:
        raise _Dead

    with monkeypatch.context() as patch:
        patch.setattr(retrain_pointer, "drop_old_policies", dead)
        with pytest.raises(_Dead):
            fresh.look(SECOND)
    now = fresh.now_used
    assert now.fingerprint == two and read_pending(fresh.places) is not None
    fresh.look(SECOND, NIGHT)
    assert fresh.now_used == now and now.previous.fingerprint == one and read_pending(fresh.places) is None


def test_what_cannot_be_registered(fresh: _Live, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """관문이 닫혔거나, 연구 설정이 다르거나, 아직 목표를 낼 수 없으면 거절하고 아무것도 쓰지 않는다.

    @doc: knowledge/semantic/design/EngineRetrain.md#95-바꾸기와-되돌리기의-코드
    """
    start = fresh.learn(tmp_path / "one", "2024-08")[:16]
    with monkeypatch.context() as patch:
        patch.setattr(retrain_change, "_DEFAULT_ROLL_START", dt.date(2026, 10, 1))
        with pytest.raises(AgentRefused, match="no targets can be made yet"):
            _register(fresh, tmp_path / "one", start)
    other = replace(fresh.world.settings, holding_count=fresh.world.settings.holding_count + 1)
    fresh.places.settings_file.write_text(other.to_json())
    with pytest.raises(AgentRefused, match="research settings"):
        _register(fresh, tmp_path / "one", start)
    fresh.places.settings_file.write_text(fresh.world.settings.to_json())
    _no_file(fresh)
    with pytest.raises(AgentRefused, match="gate is closed: gate_missing"):
        _register(fresh, tmp_path / "one", start)
    assert not fresh.places.live.exists() and read_pending(fresh.places) is None


# ── 파일과 셈의 조각 ──────────────────────────────────────────────────────────


def test_a_broken_pointer_changes_nothing(live: _Live) -> None:
    """가리키는 파일이 깨졌거나 정책의 폴더와 어긋나면 살핌이 바꾸지 않고 알린다. 어긋난 것은 쓰지도 않는다.

    @doc: knowledge/semantic/design/EngineRetrain.md#95-바꾸기와-되돌리기의-코드
    """
    good = live.now_used
    for changed in ({"fingerprint": "0" * 64}, {"training_end": "2024-07-30"}, {"used_from": LEARNED}):
        with pytest.raises(ValueError):
            write_pointer(live.places, replace(good, **changed))
        with pytest.raises(ValueError):
            check_pointer(live.places, replace(good, **changed))
    assert live.now_used == good
    for changed in ({"policy": "../x"}, {"stage": "added"}, {"changed_by": "x"}, {"changed_at": "2024-08-01T00:00:00"},
                    {"previous": replace(good, previous=good.alone)}):
        with pytest.raises(ValueError):
            replace(good, **changed)
    path = live.places.live / "current.json"
    for content in ("{", json.dumps({**good.to_document(), "account": "live"}), json.dumps({**good.to_document(), "x": 1})):
        path.write_text(content)
        assert live.look(FIRST).problem == "registration_broken" and path.read_text() == content
    assert live.notices() == [("registration", "registration_broken")]
    path.write_text(json.dumps(good.to_document()))
    with pytest.raises(ValueError, match="another fingerprint"):
        place_policy(live.places, live.places.live / "policies" / good.policy, good.policy, "0" * 64)


def test_reports_are_checked(live: _Live) -> None:
    """깨진 판정은 다시 판정하지 않고 탈로 알린다.

    @doc: knowledge/semantic/design/EngineRetrain.md#96-판정의-코드
    """
    report = Report(month=MONTH, stage="asking", slot="x", at="y", used="f", used_stage="settled", trial_count=3)
    write_report(live.places, report)
    assert read_report(live.places, MONTH) == report and not report.ended
    for wrong in ({"stage": "x"}, {"action": "add"}, {"trial": {"won": 1}}, {"attempts": 0}, {"month": "2024-13"}):
        with pytest.raises(ValueError):
            replace(report, **wrong)
    (live.places.root / "reports" / f"{MONTH}.json").write_text("{}")
    with pytest.raises(AgentFileError):
        read_report(live.places, MONTH)
    live.returns[live.candidate()] = 0.05
    before = live.now_used
    live.look(FIRST)
    live.look(FIRST, NIGHT)
    assert live.now_used == before and live.asked == []


def test_the_command_names_the_same_bundle_twice(live: _Live, tmp_path: Path) -> None:
    """두 쪽은 같은 목표 파일이고 정책의 폴더만 다르다. 모든 날로 배운 1층이면 장부의 자리도 주고, 모르면 부르지 않는다.

    @doc: knowledge/semantic/design/EngineRetrain.md#96-판정의-코드
    """
    file = {"allocation": {"roll_start": "2024-06-03", "retrain_days": 20}, "full_history": {"used": "full"}}
    account = AccountMonth(traded={}, targets=tmp_path / "t.json", file=file)
    ask = lambda places, account: compare_command(places, account, "one", "/work/two", MONTH, DAYS[1], 7)  # noqa: E731
    assert ask(live.places, AccountMonth(traded={})) == "no_targets" and ask(live.places, account) == "ledgers_missing"
    argv = ask(replace(live.places, confirmation_dir=tmp_path / "c", holdout_dir=tmp_path / "h"), account)
    given = dict(zip(argv[4::2], argv[5::2], strict=True))
    assert given["--first"] == given["--second"] == str(tmp_path / "t.json")
    assert (given["--first-policy"], given["--second-policy"]) == (str(live.places.live / "policies/one"), "/work/two")
    assert (given["--trial-count"], given["--holdout-dir"]) == ("7", str(tmp_path / "h"))


def test_the_account_is_counted_by_the_same_function(live: _Live, tmp_path: Path) -> None:
    """매매한 날과 그날의 정책은 묶음의 한 달과 같은 함수로 센다. 거절된 날은 매매한 날이 아니다. 계좌의 폴더는 읽기만 한다.

    @doc: knowledge/semantic/design/EngineRetrain.md#96-판정의-코드
    """
    from tests.unit.roboframework.trading.test_bundle_month import _Account

    assert account_month(live.places, MONTH, FIRST, HOLIDAYS) == AccountMonth(traded={})
    account = _Account(tmp_path / "account")
    text = account.paths.journal_file.read_text()
    account.paths.journal_file.write_text(text.replace("2027-01-04", "2024-01-04"))
    deployed = {"rule": "grpo", "trial": 8, "fingerprint": "f1", "weights": {"a": "1"}, "source": "deployed", "deployed": {"policy": "x"}}
    account.fill(DAYS[:3], allocation=deployed)
    account.fill([DAYS[3]], fingerprint="f2")
    account.targets(DAYS[4], allocation=deployed)
    state = account.paths.service_days_dir / f"{DAYS[4]}.json"
    state.write_text(json.dumps({**json.loads(state.read_text()), "approval": "rejected"}))
    before = {path: path.stat().st_mtime_ns for path in account.paths.folder.rglob("*")}
    found = account_month(replace(live.places, trading_dir=account.paths.folder), MONTH, FIRST, HOLIDAYS)
    assert [found.traded[day] for day in DAYS[:6]] == ["f1", "f1", "f1", "f2", None, None]
    assert found.targets.parent == account.paths.service_targets_dir and found.file["allocation"]["source"] == "deployed"
    assert {path: path.stat().st_mtime_ns for path in account.paths.folder.rglob("*")} == before


def test_the_return_of_the_account_is_only_shown(live: _Live, tmp_path: Path) -> None:
    """실제 계좌의 수익은 앞달과 그달의 마지막 평가액에서 그 사이의 입출금을 뺀 것이다. 어느 끝이 없거나, 값을 모르는 종목이 있거나,
    계좌를 새로 받아들였거나, 기록이 깨졌으면 모름이다.

    @doc: knowledge/semantic/design/EngineRetrain.md#96-판정의-코드
    """
    from roboframework.market import AssetClass, Instrument, Market
    from roboframework.trading.accounts import AccountPaths
    from roboframework.trading.records import encode_instrument

    stock = encode_instrument(Instrument(market=Market.KR, symbol="005930", asset_class=AssetClass.STOCK))
    file = AccountPaths(tmp_path).journal_file

    def day(at: str, cash: int, price: int | None = 100, status: str = "run_finished") -> list[dict[str, Any]]:
        money = {"currency": "KRW", "cash": str(cash), "available": str(cash)}
        held = {"instrument": stock, "quantity": "10", "average_price": "90"}
        prices = [] if price is None else [{"instrument": stock, "value": str(price)}]
        taken = f"{at}T09:05:00+09:00"
        account = {"mode": "paper", "taken_at": taken, "balances": [money], "positions": [held], "open_orders": []}
        return [{"type": kind, "at": taken, "run": at, **more} for kind, more in (
            ("run_started", {"day": at}), ("account_state", {"state": {"last_prices": prices}}),
            ("snapshot", {"phase": "after", "snapshot": account}), (status, {}))]

    def found(*records: Any) -> tuple[float, str, str, bool] | None:
        file.write_text("".join(json.dumps(line) + "\n" for part in records for line in (part if isinstance(part, list) else [part])))
        return account_return(tmp_path, MONTH)

    july, early, august = day("2024-07-31", 9_000), day("2024-08-01", 100), day("2024-08-30", 11_000, 150)
    added = {"type": "transfer", "at": "2024-08-05T10:00:00+09:00", "amount": "2000"}
    outside = [{**added, "at": f"{at}T10:00:00+09:00", "amount": "999"} for at in ("2024-07-31", "2024-08-31")]
    # 10,000에서 12,500이 되었고 2,000은 넣은 돈이다. 앞 끝보다 뒤, 뒤 끝보다 앞의 입출금만 뺀다.
    assert found(july, early, added, august) == (0.05, "2024-07-31", "2024-08-30", True)
    assert found(july, early, added, august, outside[1]) == (0.05, "2024-07-31", "2024-08-30", True)
    assert found(outside[0], july, added, august)[0] == pytest.approx(0.05 - 0.0999)
    assert found(july, august, day("2024-08-31", 1, status="error"), day("2024-09-02", 5))[2:] == ("2024-08-30", False)
    # 두 끝 밖의 입출금은 수익에 들지 않으므로 표시하지 않는다.
    assert found(outside[1], july, august)[3] is False
    assert found(july, day("2024-08-30", 1, None)) is None and found(august) is None and found(july) is None
    assert found(july, {**added, "type": "adopted"}, august) is None and found(july, {"type": "x"}, august) is None
    file.write_text("{\n")
    assert account_return(tmp_path, MONTH) is None and account_return(tmp_path / "none", MONTH) is None


def test_the_report_shows_what_is_known(live: _Live, monkeypatch: pytest.MonkeyPatch) -> None:
    """보고에 실제 계좌의 수익과 그 두 끝의 날, 1층 순위 1위의 번호를 참고로 적는다. 모르면 비우고 판정은 그대로 한다.

    @doc: knowledge/semantic/design/EngineRetrain.md#96-판정의-코드
    """
    from roboframework.experiments.journal import ExperimentJournal

    live.returns[live.candidate()] = 0.02
    saved = live.places.root.with_name("saved")
    shutil.copytree(live.places.root, saved)
    names = ("account_return", "account_from", "account_to", "account_transferred", "top_attempt")
    live.look(FIRST)
    report = read_report(live.places, MONTH)
    assert [report.notes[name] for name in names] == [None, None, None, None, live.world.attempt]
    shutil.rmtree(live.places.root)
    shutil.copytree(saved, live.places.root)
    real = retrain_change.account_month
    monkeypatch.setattr(retrain_change, "account_month", lambda *given: replace(real(*given), actual=(-0.03, "2024-07-31", "2024-08-30", True)))

    def broken(*_: object) -> None:
        raise OSError("x")

    monkeypatch.setattr(ExperimentJournal, "ranking", broken)
    live.look(FIRST)
    again = read_report(live.places, MONTH)
    assert [again.notes[name] for name in names] == [-0.03, "2024-07-31", "2024-08-30", True, None]
    assert (again.stage, again.action) == (report.stage, report.action) == ("judged", "add")


def test_the_shape_and_the_difference_of_weights() -> None:
    """검사가 보는 비중의 모양과 두 정책의 차이. 수익은 없다.

    @doc: knowledge/semantic/design/EngineRetrain.md#94-단계-4의-코드
    """
    one, two = dt.date(2024, 8, 1), dt.date(2024, 8, 8)
    half = {"a": Decimal("0.5"), "cash": Decimal("0.5")}
    assert weights_problem({}) == "no_decision" and weights_problem({one: half}) is None
    for wrong in ({"a": Decimal("-0.1")}, {"a": Decimal("0.6"), "b": Decimal("0.5")}, {"a": Decimal("NaN")}):
        assert weights_problem({one: half, two: wrong}) == "bad_weights"
    other = {"b": Decimal("0.5"), "cash": Decimal("0.5")}
    assert mean_difference({one: half, two: half}, {one: other, two: half}, one) == 0.25
    assert mean_difference({one: half, two: half}, {one: other, two: half}, two) == 0
    assert mean_difference({one: half}, {two: half}, one) is None


def test_the_check_loads_and_rolls_real_policies(live: _Live, capsys: pytest.CaptureFixture, tmp_path: Path) -> None:
    """검사의 명령이 진짜 정책 둘을 지어낸 시세에 굴려 비중만 낸다. 수익의 칸은 없다. 정책이 깨졌으면 까닭이다.

    @doc: knowledge/semantic/design/EngineRetrain.md#94-단계-4의-코드
    """
    from roboframework.agents import retrain_check

    live.learn(tmp_path / "new", "2024-08")
    used = live.places.live / "policies" / live.now_used.policy
    argv = ["roll", str(tmp_path / "new"), "--used", str(used), "--data-dir", str(live.places.data_dir), "--journal-dir",
            str(live.places.journal_dir), "--settings", str(live.places.settings_file), "--end", "2024-10-07",
            "--trial-count", "1", "--models-dir", str(tmp_path / "models")]
    assert retrain_check.main(argv) == 0
    found = json.loads(capsys.readouterr().out)
    assert set(found) == {"problem", "fingerprint", "max_weight_gap", "used_weight_gap", "mean_difference"}
    assert found["problem"] is None and 0 <= found["mean_difference"] <= 1
    (tmp_path / "new/seeds/0/policy/weights.safetensors").write_bytes(b"x")
    assert retrain_check.main(["load", str(tmp_path / "new")]) == 0
    assert json.loads(capsys.readouterr().out) == {"problem": "no_policy"}
    assert retrain_check.main(["load", str(used)]) == 0 and json.loads(capsys.readouterr().out) == {"problem": None}


def test_the_commands_refuse_and_ask(live: _Live, capsys: pytest.CaptureFixture) -> None:
    """꺼져 있으면 `off`, 앞 모델이 없으면 되돌리기를 거절하고, 바꾸는 값이 틀리면 돌지 않는다.

    @doc: knowledge/semantic/design/EngineRetrain.md#95-바꾸기와-되돌리기의-코드
    """
    assert main(["evening"], environ={}) == 0 and "off" in capsys.readouterr().out
    places = live.places
    env = {"ROBOFRAMEWORK_RETRAIN_DIR": str(places.root), "ROBOFRAMEWORK_DATA_DIR": str(places.data_dir),
           "ROBOFRAMEWORK_JOURNAL_DIR": str(places.journal_dir), "ROBOFRAMEWORK_RESEARCH_SETTINGS": str(places.settings_file),
           "ROBOFRAMEWORK_AGENTS_DIR": str(places.agents_dir)}
    assert main(["rollback"], environ=env) == 2 and "no earlier policy" in capsys.readouterr().err
    assert main(["evening"], environ={**env, "ROBOFRAMEWORK_RETRAIN_SWAP": "live"}) == 2
    assert not RetrainPlaces.from_env(env).is_auto
    assert RetrainPlaces.from_env({**env, "ROBOFRAMEWORK_RETRAIN_SWAP": "auto"}).is_auto


def test_low_memory_and_a_busy_lock_wait(live: _Live) -> None:
    """메모리가 모자라거나 숙제가 계산 잠금을 쥐고 있으면 견주지 않고 다음 살핌에 다시 한다. 견줌의 시각이 모자라도 그렇다.

    @doc: knowledge/semantic/design/EngineRetrain.md#96-판정의-코드
    """
    live.returns[live.candidate()] = 0.05
    clock = _at(FIRST)
    ask = lambda memory, until: Changes(live.places, check_at(clock), holidays=HOLIDAYS, now=lambda: clock).judge(  # noqa: E731
        environ={}, learner=live.learner, sleep=lambda _: None, until=until, memory=lambda: memory, least_memory=MEMORY_TO_COMPARE)
    assert ask(MEMORY_TO_COMPARE - 1, _at(FIRST, NIGHT)).reason == "low_memory"
    assert ask(MEMORY_TO_COMPARE, clock + dt.timedelta(minutes=9)).reason == "no_compute_lock"
    assert live.asked == [] and ask(MEMORY_TO_COMPARE, _at(FIRST, NIGHT)).stage == "judged"
    # 시도 수는 처음 물은 때의 것이다.
    assert read_report(live.places, MONTH).attempts == 3


def test_an_overslept_judgment_is_left_to_the_next_check(live: _Live) -> None:
    """저녁의 견줌 가운데 컴퓨터가 잠들어 20:55를 넘겨 깨면 알리지도 정하지도 않고 물러난다. 밤의 살핌이 판정하고 바꾸는 것은
    그다음 살핌이다.

    @doc: knowledge/semantic/design/EngineRetrain.md#96-판정의-코드
    """
    before, new = live.now_used, live.candidate()
    live.returns[new] = 0.05

    def sleepy(argv: list[str]) -> ChildResult:
        live.clock = _at(FIRST, dt.time(21, 5))
        return live.reply(argv)

    live.answer = sleepy
    live.look(FIRST)
    report = read_report(live.places, MONTH)
    assert (report.stage, report.reason) == ("asking", "overslept") and live.clock == _at(FIRST, dt.time(21, 5))
    live.answer = None
    live.look(FIRST, NIGHT)
    assert read_report(live.places, MONTH).stage == "judged" and live.now_used == before
    live.look(SECOND)
    assert live.now_used.fingerprint == new


def test_the_same_check_called_twice_does_not_change(live: _Live) -> None:
    """알린 살핌을 한 번 더 불러도 바꾸지 않는다. 막을 틈은 다음 살핌까지다.

    @doc: knowledge/semantic/design/EngineRetrain.md#95-바꾸기와-되돌리기의-코드
    """
    before = live.now_used
    live.returns[live.candidate()] = 0.05
    for _ in range(3):
        live.look(FIRST)
    assert live.now_used == before and read_report(live.places, MONTH).stage == "judged" and len(live.asked) == 1


def test_a_rollback_cut_after_the_change_is_answered_right(live: _Live, monkeypatch: pytest.MonkeyPatch) -> None:
    """되돌린 바로 뒤에 끊기면 다음 살핌은 다시 바꾸지 않고, 되돌렸다고 답한다(지난 버튼이라고 하지 않음).

    @doc: knowledge/semantic/design/EngineRetrain.md#95-바꾸기와-되돌리기의-코드
    """
    before, _ = _added(live)
    live.ask("a", action="rollback", month=MONTH, fingerprint=before[:16])

    def dead(*_: object) -> None:
        raise _Dead

    with monkeypatch.context() as patch:
        patch.setattr(retrain_pointer, "drop_old_policies", dead)
        with pytest.raises(_Dead):
            live.look(SECOND)
    now = live.now_used
    live.look(SECOND, NIGHT)
    assert live.now_used == now and now.fingerprint == before
    assert ("request:a", f"rolled_back:{now.policy}") in live.notices()


# ── 사람의 되돌리기가 먼저다 ──────────────────────────────────────────────────


def _waiting(fresh: _Live, tmp_path: Path) -> tuple[str, str]:
    """첫 등록이 돌고 두 번째 등록이 기다리는 자리. 두 정책의 지문을 준다."""
    one, two = fresh.learn(tmp_path / "one", "2024-08"), fresh.learn(tmp_path / "two", "2024-08")
    _register(fresh, tmp_path / "one", one[:16])
    _register(fresh, tmp_path / "two", two[:16])
    return one, two


def _die_at(monkeypatch: pytest.MonkeyPatch, name: str) -> Callable:
    """retrain_change의 name에서 전원이 나간 것처럼 끊고 살핌을 부르는 함수를 준다."""

    def look(live: _Live, day: dt.date, time: dt.time = EVENING) -> None:
        def dead(*_: object, **__: object) -> None:
            raise _Dead

        with monkeypatch.context() as patch:
            patch.setattr(retrain_change, name, dead)
            with pytest.raises(_Dead):
                live.look(day, time)

    return look


def _touch(path: Path, moment: dt.datetime) -> None:
    os.utime(path, (moment.timestamp(), moment.timestamp()))


def test_a_rollback_is_not_undone_by_the_registration_before_it(fresh: _Live, tmp_path: Path,
                                                                monkeypatch: pytest.MonkeyPatch) -> None:
    """18:10에 등록을 바꿔 넣은 바로 뒤 끊기고, 사람이 되돌리면 20:55과 그 뒤의 살핌은 되돌린 것을 그대로 둔다.

    @doc: knowledge/semantic/design/EngineRetrain.md#95-바꾸기와-되돌리기의-코드
    """
    one, two = _waiting(fresh, tmp_path)
    fresh.candidate()
    _die_at(monkeypatch, "end_month")(fresh, SECOND)
    assert fresh.now_used.fingerprint == two and read_pending(fresh.places) is not None
    ask_rollback(fresh.places, "command-1")
    for day in SEPTEMBER[1:5]:
        for time in (NIGHT,) if day == SECOND else (EVENING, NIGHT):
            fresh.look(day, time)
            assert (fresh.now_used.fingerprint, fresh.now_used.changed_by) == (one, "rollback")
            assert read_pending(fresh.places) is None
    codes = dict(fresh.notices())
    assert codes["request:command-1"] == f"rolled_back:{fresh.now_used.policy}"
    assert sum(key.startswith("registered:") for key, _ in fresh.notices()) == 1
    assert read_month(fresh.places, MONTH).reason == "registration_changed"


@pytest.mark.parametrize("broken", ["work/2024-09/state.json", "reports/2024-08.json"])
def test_a_broken_month_does_not_register_again(fresh: _Live, tmp_path: Path, broken: str) -> None:
    """그달의 상태나 지난달의 보고가 나흘 깨져 있어도 등록은 한 번 들어가고, 되돌린 뒤에 다시 들어가지 않는다.

    @doc: knowledge/semantic/design/EngineRetrain.md#95-바꾸기와-되돌리기의-코드
    """
    one, two = _waiting(fresh, tmp_path)
    (fresh.places.root / broken).parent.mkdir(parents=True, exist_ok=True)
    (fresh.places.root / broken).write_text("{")
    fresh.look(SECOND)
    first = fresh.now_used
    assert (first.fingerprint, first.previous.fingerprint) == (two, one) and read_pending(fresh.places) is None
    fresh.look(SECOND, NIGHT)
    assert fresh.now_used == first
    ask_rollback(fresh.places, "command-1")
    for day in SEPTEMBER[2:6]:
        for time in (EVENING, NIGHT):
            fresh.look(day, time)
            assert fresh.now_used.fingerprint == one
    assert (fresh.places.root / broken).read_text() == "{"


@pytest.mark.parametrize("is_command", [True, False])
@pytest.mark.parametrize("hours", [-1, 1])
def test_the_later_of_a_registration_and_a_rollback_wins(live: _Live, tmp_path: Path, hours: int, is_command: bool,
                                                         monkeypatch: pytest.MonkeyPatch) -> None:
    """아직 들어가지 않은 등록은, 그 뒤에 되돌리면 버리고 알린다. 되돌린 뒤의 등록이면 되돌린 다음에 들어간다.

    @doc: knowledge/semantic/design/EngineRetrain.md#95-바꾸기와-되돌리기의-코드
    """
    monkeypatch.setattr(retrain_change, "_DEFAULT_ROLL_START", dt.date(2024, 8, 1))
    before, _ = _added(live)
    three = live.learn(tmp_path / "three", "2024-09")
    request = live.places.root / "requests/command-1.json"
    if is_command and hours < 0:
        ask_rollback(live.places, "command-1")
    assert _register(live, tmp_path / "three", three[:16], day=SECOND)["result"] == "waiting"
    if is_command and hours > 0:
        ask_rollback(live.places, "command-1")
    if is_command:
        # 명령은 이름으로 가리므로, 시계가 거꾸로여도 차례대로다.
        assert "registration" in json.loads(request.read_text())
        _touch(request, _at(SECOND, dt.time(12 - hours)))
    else:
        live.ask("command-1", action="rollback", month=MONTH, fingerprint=before[:16])
        _touch(request, _at(SECOND, dt.time(12 + hours)))
    live.look(SECOND)
    now, codes = live.now_used, dict(live.notices())
    assert codes["request:command-1"].startswith("rolled_back:") and read_pending(live.places) is None
    if hours > 0:
        assert now.fingerprint == before and [code for key, code in codes.items() if "dropped" in key] == ["rolled_back"]
    else:
        assert (now.fingerprint, now.previous.fingerprint) == (three, before) and not any("dropped" in key for key in codes)


def test_an_unreadable_registration_is_set_aside_by_a_rollback(live: _Live) -> None:
    """읽을 수 없는 등록은 되돌릴 때 옆에 치워, 뒤에 고쳐져도 되돌린 것을 뒤집지 않는다. 지난 버튼은 치우지 않는다.

    @doc: knowledge/semantic/design/EngineRetrain.md#95-바꾸기와-되돌리기의-코드
    """
    before, new = _added(live)
    (live.places.root / "pending.json").write_text("{")
    live.ask("old", action="rollback", month=MONTH, fingerprint=new[:16])
    live.look(SECOND)
    assert live.now_used.fingerprint == new and (live.places.root / "pending.json").exists()
    ask_rollback(live.places, "command-1")
    live.look(SECOND, NIGHT)
    assert live.now_used.fingerprint == before and not (live.places.root / "pending.json").exists()
    assert (live.places.root / "pending.broken.json").read_text() == "{"


def test_a_broken_report_does_not_stop_a_person(live: _Live) -> None:
    """지난달의 보고가 깨져도 되돌리기는 먼저 듣는다.

    @doc: knowledge/semantic/design/EngineRetrain.md#95-바꾸기와-되돌리기의-코드
    """
    before, _ = _added(live)
    (live.places.root / f"reports/{MONTH}.json").write_text("{")
    ask_rollback(live.places, "command-1")
    live.look(SECOND)
    assert live.now_used.fingerprint == before


def test_a_block_is_heard_when_the_report_is_broken(live: _Live) -> None:
    """바꾸기 앞이면 그달을 막힌 것으로 적어 그 판정대로 바뀌지 않는다. 깨진 보고는 옆에 남긴다.

    @doc: knowledge/semantic/design/EngineRetrain.md#95-바꾸기와-되돌리기의-코드
    """
    before, new = live.now_used, live.candidate()
    live.returns[new] = 0.05
    live.look(FIRST)
    path = live.places.root / f"reports/{MONTH}.json"
    path.write_text("{")
    live.ask("a", action="block", month="2024-07", fingerprint=new[:16])
    live.ask("b", action="block", month=MONTH, fingerprint=new[:16])
    live.look(FIRST, NIGHT)
    report = read_report(live.places, MONTH)
    assert (report.stage, report.reason) == ("blocked", "report_broken") and live.now_used == before
    assert path.with_suffix(".broken.json").read_text() == "{" and read_month(live.places, MONTH).ended
    assert [code for key, code in live.notices() if key.startswith("request:")] == ["stale", "blocked"]


def test_a_late_block_with_a_broken_report_turns_the_change_back(live: _Live) -> None:
    """이미 바뀐 뒤에 보고가 깨졌으면 지문이 맞는 막기만 되돌린다.

    @doc: knowledge/semantic/design/EngineRetrain.md#95-바꾸기와-되돌리기의-코드
    """
    _, new = _added(live)
    before = live.now_used.previous
    (live.places.root / f"reports/{MONTH}.json").write_text("{")
    live.ask("c", action="block", month=MONTH, fingerprint="0" * 16)
    live.ask("d", action="block", month=MONTH, fingerprint=new[:16])
    live.look(SECOND, NIGHT)
    codes = dict(live.notices())
    assert codes["request:c"] == "stale" and codes["request:d"] == f"rolled_back:{before.policy}"
    assert live.now_used.fingerprint == before.fingerprint


def test_a_block_with_a_broken_report_settles_the_model_on_trial(live: _Live) -> None:
    """돌려 본 모델이 질 달의 보고가 깨졌을 때 막으면 그 모델이 굳는다.

    @doc: knowledge/semantic/design/EngineRetrain.md#95-바꾸기와-되돌리기의-코드
    """
    before, new = _added(live)
    live.returns[before] = 0.05
    live.look(LATER)
    (live.places.root / f"reports/{NEXT}.json").write_text("{")
    live.ask("a", action="block", month=NEXT, fingerprint=before[:16])
    live.look(LATER, NIGHT)
    assert (live.now_used.fingerprint, live.now_used.stage, live.now_used.changed_by) == (new, "settled", "block")


@pytest.mark.parametrize("name", ["_set_aside_report", "_report_unread", "tell_later", "write_report"])
def test_a_cut_block_still_renews_the_broken_report(live: _Live, monkeypatch: pytest.MonkeyPatch, name: str) -> None:
    """돌려 본 모델을 굳힌 앞뒤 어디서 끊겨도, 다음 살핌이 깨진 보고를 막힌 것으로 마저 새로 적고 그달의 후보까지 닫는다.

    @doc: knowledge/semantic/design/EngineRetrain.md#95-바꾸기와-되돌리기의-코드
    """
    before, new = _added(live)
    live.candidate(NEXT)
    live.returns[before] = 0.05
    live.look(LATER)
    path = live.places.root / f"reports/{NEXT}.json"
    path.write_text("{")
    live.ask("a", action="block", month=NEXT, fingerprint=before[:16])

    def dead(*_: object, **__: object) -> None:
        raise _Dead

    with monkeypatch.context() as patch:
        patch.setattr(Changes if name.startswith("_") else retrain_change, name, dead)
        with pytest.raises(_Dead):
            live.look(LATER, NIGHT)
    assert (live.places.root / "requests/a.json").exists()
    live.look(month_days("2024-10", HOLIDAYS)[1])
    report, now = read_report(live.places, NEXT), live.now_used
    assert (report.stage, report.reason, report.used, report.used_stage) == ("blocked", "report_broken", new, "added")
    assert (now.fingerprint, now.stage, now.changed_by) == (new, "settled", "block")
    assert path.with_suffix(".broken.json").read_text() == "{" and read_month(live.places, NEXT).ended
    assert dict(live.notices())["request:a"] == "blocked" and not (live.places.root / "requests/a.json").exists()


def test_strange_files_do_not_hide_a_request(live: _Live) -> None:
    """이름이 틀린 파일 300개와 폴더, 읽을 수 없는 파일 150개가 앞에 있어도 진짜 요청을 바로 듣는다.

    @doc: knowledge/semantic/design/EngineRetrain.md#95-바꾸기와-되돌리기의-코드
    """
    before, _ = _added(live)
    folder = live.places.root / "requests"
    folder.mkdir(exist_ok=True)
    for number in range(300):
        (folder / f"  {number}.txt").write_text("x")
        if number < 150:
            (folder / f"0{number:03d}.json").write_text("{")
    (folder / "00.json").mkdir()
    os.mkfifo(folder / "01.json")
    ask_rollback(live.places, "zz")
    live.look(SECOND)
    assert live.now_used.fingerprint == before and not (folder / "zz.json").exists()
    assert len(list(folder.iterdir())) == 300 + 2 + 50
    live.look(SECOND, NIGHT)
    assert len(list(folder.iterdir())) == 300 + 2 and live.now_used.fingerprint == before


def test_answers_survive_broken_notices(live: _Live) -> None:
    """알릴 일의 파일이 깨져도 되돌리기를 차례로 듣고, 답은 따로 두었다가 고쳐진 뒤에 한 번씩 적는다.

    @doc: knowledge/semantic/design/EngineRetrain.md#95-바꾸기와-되돌리기의-코드
    """
    before, new = _added(live)
    path = live.places.root / "notices.jsonl"
    whole = path.read_text()
    path.write_text("broken\n" + whole)
    ask_rollback(live.places, "one")
    live.look(SECOND)
    assert live.now_used.fingerprint == before
    back = live.now_used.policy
    ask_rollback(live.places, "a-two")
    live.look(SECOND, NIGHT)
    assert live.now_used.fingerprint == new and path.read_text().startswith("broken")
    assert not list((live.places.root / "requests").iterdir())
    path.write_text(whole)
    for time in (EVENING, NIGHT):
        live.look(SEPTEMBER[2], time)
    told = [item for item in live.notices() if item[0].startswith("request:")]
    assert told == [("request:one", f"rolled_back:{back}"), ("request:a-two", f"rolled_back:{live.now_used.policy}")]
    assert not (live.places.root / "untold.jsonl").exists()


def test_a_broken_line_does_not_lose_the_other_answers(live: _Live) -> None:
    """못 적은 알림의 파일에 깨진 줄이 섞여도 읽히는 줄은 옮기고 새 답은 덧붙는다. 깨진 줄은 옆에 남기고 한 번 알린다. 끝의 줄바꿈이
    없어도 읽히는 줄은 잃지 않는다.

    @doc: knowledge/semantic/design/EngineRetrain.md#95-바꾸기와-되돌리기의-코드
    """
    _added(live)
    path, untold = live.places.root / "notices.jsonl", live.places.root / "untold.jsonl"
    whole = path.read_text()
    path.write_text("broken\n" + whole)
    at = "2024-09-02T00:00:00+09:00"
    line = lambda key, **more: json.dumps({"key": key, "code": "x", "at": at, **more})  # noqa: E731
    wrong = ["{", "[]", line("no-code", code=1), line("no-time", at="x"), "\\udc80"]
    untold.write_text("\n".join([line("one"), *wrong[:3], line("two"), *wrong[3:], "", line("three")]))
    ask_rollback(live.places, "command-1")
    live.look(SECOND)  # 알림이 아직 깨져 있어 답을 덧붙이기만 한다
    assert json.loads(untold.read_text().splitlines()[-1])["key"] == "request:command-1"
    assert not (live.places.root / "untold.broken.jsonl").exists()
    path.write_text(whole)
    live.look(SECOND, NIGHT)
    keys = [key for key, _ in live.notices()][len(whole.splitlines()):]
    assert keys == ["one", "two", "three", "request:command-1", f"untold_broken:{SECOND}"] and not untold.exists()
    assert (live.places.root / "untold.broken.jsonl").read_text().splitlines() == wrong


def test_the_answer_of_a_cut_rollback_comes_before_other_requests(live: _Live, monkeypatch: pytest.MonkeyPatch) -> None:
    """되돌린 바로 뒤 끊긴 요청의 답은, 이름이 앞선 다른 요청이 또 바꾸기 앞에 적는다.

    @doc: knowledge/semantic/design/EngineRetrain.md#95-바꾸기와-되돌리기의-코드
    """
    before, new = _added(live)
    ask_rollback(live.places, "zz")
    _die_at(monkeypatch, "tell_later")(live, SECOND)
    assert live.now_used.fingerprint == before
    ask_rollback(live.places, "aa")
    live.look(SECOND, NIGHT)
    codes = dict(live.notices())
    assert live.now_used.fingerprint == new
    assert codes["request:zz"].startswith("rolled_back:base-") and codes["request:aa"] == f"rolled_back:{live.now_used.policy}"


def test_only_our_leftovers_are_removed(live: _Live, tmp_path: Path) -> None:
    """끊겨 남은 임시 폴더와 파일만 치운다. 비슷한 이름, 링크, 링크가 가리키는 곳은 그대로다.

    @doc: knowledge/semantic/design/EngineRetrain.md#95-바꾸기와-되돌리기의-코드
    """
    root = live.places.root
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "keep").write_text("x")
    for name in (".part-abcd1234", ".try-abcd_234", ".part-mine", ".try-abcd12345", "part-abcd1234"):
        (root / name).mkdir()
        (root / name / "policies").symlink_to(outside)
    (root / ".try-linked00").symlink_to(outside)
    (root / ".tmp-abc.part").write_text("x")
    live.look(SECOND)
    left = {path.name for path in root.iterdir() if path.name.startswith((".", "part"))}
    assert left == {".part-mine", ".try-abcd12345", "part-abcd1234", ".try-linked00"}
    assert (outside / "keep").exists() and (live.places.live / "policies").is_dir()


@pytest.mark.parametrize("name", ["write_json", "append_line", "unlink"])
def test_wherever_a_registration_is_cut_the_rollback_stays(fresh: _Live, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
                                                           name: str) -> None:
    """등록이 들어가는 살핌의 모든 쓰기와 지우기의 앞뒤에서 끊고 되돌려도, 뒤의 살핌은 되돌린 것을 뒤집지 않는다.

    @doc: knowledge/semantic/design/EngineRetrain.md#95-바꾸기와-되돌리기의-코드
    """
    one, two = _waiting(fresh, tmp_path)
    fresh.candidate()
    saved = fresh.places.root.with_name("saved")
    shutil.copytree(fresh.places.root, saved)
    cut = {"left": 0, "after": False, "seen": 0}

    def cutting(real: Callable) -> Callable:
        def write(*args: Any, **kwargs: Any) -> Any:
            cut["left"] -= 1
            cut["seen"] += 1
            if cut["left"] == 0 and not cut["after"]:
                raise _Dead
            found = real(*args, **kwargs)
            if cut["left"] == 0:
                raise _Dead
            return found
        return write

    if name == "unlink":
        monkeypatch.setattr(Path, "unlink", cutting(Path.unlink))
    else:
        for module in (retrain_state, retrain_judge, retrain_pointer):
            if hasattr(module, name):
                monkeypatch.setattr(module, name, cutting(getattr(module, name)))
    entered = whole = 0
    for at in range(1, 16):
        for after in (False, True):
            cut["left"] = 0
            shutil.rmtree(fresh.places.root)
            shutil.copytree(saved, fresh.places.root)
            cut.update(left=at, after=after, seen=0)
            try:
                fresh.look(SECOND)
            except _Dead:
                pass
            whole = max(whole, cut["seen"])
            cut["left"] = 0
            if fresh.now_used.fingerprint == one:  # 아직 들어가지 않았다.
                fresh.look(SECOND, NIGHT)
                assert fresh.now_used.fingerprint == two
                continue
            entered += 1
            ask_rollback(fresh.places, "command-1")
            fresh.look(SECOND, NIGHT)
            fresh.look(SEPTEMBER[2])
            assert fresh.now_used.fingerprint == one and read_pending(fresh.places) is None, (at, after)
    assert entered and whole < 15
