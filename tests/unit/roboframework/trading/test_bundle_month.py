"""묶음의 한 달을 기록에서 다시 세는 것과 사람의 표시 둘의 단위 테스트. 가짜 계좌 폴더만 쓴다.

@doc: knowledge/semantic/design/EngineTrading.md#912-묶음의-한-달
"""

import argparse
import ast
import hashlib
import json
import shlex
import stat
import subprocess
import sys
import threading
from collections.abc import Mapping, Sequence
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest

from roboframework.experiments.portfolio_choice import PortfolioChoice
from roboframework.allocation import ZeroCostModel
from roboframework.market import AssetClass, Currency, Instrument, Market
from roboframework.models import TargetWeights
from roboframework.risk import RiskGate
from roboframework.services.commands import CommandResult
from roboframework.services.trading import TradingDays, TradingDayState, TradingLoop, TradingServiceSettings
from roboframework.trading import OrderJournal, OrderRunner, RunStatus
from roboframework.trading import bundle_month as bm
from roboframework.trading import bundle_sources
from roboframework.trading.accounts import AccountPaths
from roboframework.trading.cli import main
from roboframework.trading.results import exit_code_for

MONTH = "2027-03"  # 휴장일을 빼면 22거래일(3월 1일은 휴장)
EXP1, EXP2 = "1" * 64, "2" * 64
HOLIDAYS = {date(2027, 3, 1)}
AFTER = date(2027, 4, 5)
AT = datetime(2027, 4, 5, 3, 0, tzinfo=UTC)
CHOICES = {"a": {"strategy": "rank", "params": {"count": 20}}, "b": {"strategy": "low_vol", "params": {}}}


class _Calendar:
    def is_trading_day(self, day: date) -> bool:
        if day.year != 2027:
            raise LookupError(day.year)
        return day.weekday() < 5 and day not in HOLIDAYS


def _trading_days(month: str) -> list[date]:
    first = date.fromisoformat(f"{month}-01")
    days = [first + timedelta(days=n) for n in range(31)]
    return [day for day in days if day.isoformat()[:7] == month and _Calendar().is_trading_day(day)]


DAYS = _trading_days(MONTH)
APRIL = _trading_days("2027-04")


class _Account:
    """날마다의 상태 파일, 목표의 사본, 매매 기록을 쓰는 가짜 계좌 폴더."""

    def __init__(self, folder: Path) -> None:
        self.paths = AccountPaths(folder)
        self.paths.service_days_dir.mkdir(parents=True)
        self.paths.service_targets_dir.mkdir()
        self.write("adopted", date(2027, 1, 4), snapshot={"mode": "paper"})

    def write(self, kind: str, at: date, /, **values: object) -> None:
        line = {"type": kind, "at": f"{at.isoformat()}T09:01:00+09:00", **values}
        with open(self.paths.journal_file, "a", encoding="utf-8") as stream:
            stream.write(json.dumps(line) + "\n")

    def targets(self, day: date, **changes: object) -> None:
        allocation = {"rule": "equal_weight", "trial": 7, "fingerprint": None, "weights": {"a": "0.5", "b": "0.5"}}
        file = {"day": day.isoformat(), "attempt": 90, "experiment_id": EXP1, "chosen_by": "user",
                "allocation": allocation, "full_history": {"used": "full"}}  # fmt: skip
        for name, value in changes.items():
            target = allocation if name in allocation else file
            target[name] = value
        text = json.dumps(file)
        (self.paths.service_targets_dir / f"{day.isoformat()}.json").write_text(text)
        self.state(day, targets={"status": "done", "sha256": hashlib.sha256(text.encode()).hexdigest()})

    def state(self, day: date, **values: object) -> None:
        document = {"day": day.isoformat(), "targets": None, "approval": None, "order": None, **values}
        (self.paths.service_days_dir / f"{day.isoformat()}.json").write_text(json.dumps(document))

    def run(self, day: date, status: str | None = "done", decisions: tuple[bool, ...] = (), error: bool = False) -> None:
        name = f"{day.isoformat()}-daily"
        self.write("run_started", day, run=name, day=day.isoformat())
        for approved in decisions:
            self.write("decision", day, run=name, approved=approved)
        if error:
            self.write("error", day, run=name, error="snapshot after")
        if status is not None:
            self.write("run_finished", day, run=name, status=status, placed=sum(decisions))

    def fill(self, days: list[date], skip: tuple[date, ...] = (), **changes: object) -> None:
        for day in days:
            if day not in skip:
                self.targets(day, **changes)
                self.run(day)


@pytest.fixture
def account(tmp_path: Path) -> _Account:
    """받아들인 모의 계좌의 빈 폴더.

    @doc: knowledge/semantic/design/EngineTrading.md#11-테스트
    """
    return _Account(tmp_path / "account")


@pytest.fixture(autouse=True)
def answered(monkeypatch: pytest.MonkeyPatch) -> None:
    """R79의 셋째에 "바꿔도 된다"는 답을 받은 것으로 둔다. 지금 값은 따로 시험한다.

    @doc: knowledge/semantic/design/EngineTrading.md#11-테스트
    """
    monkeypatch.setattr(bm, "PAPER_POLICY_MAY_CHANGE", True)


def _answer(value: bool | None, *reasons: str):
    return lambda files: {day: bm.Qualification(is_qualified=value, reasons=reasons) for day in files}


def _says(value: bool | None, reason: str | None = None):
    return lambda question: bm.MonthComparison(is_larger=value, reason=reason)


def _sources(account: _Account, **changes: object) -> bm.MonthSources:
    known = {
        "choices": lambda file: CHOICES,
        "qualify": _answer(True),
        **changes,
    }
    return bm.MonthSources(paths=account.paths, calendar=_Calendar(), **known)


def _count(account: _Account, today: date = AFTER, month: str = MONTH, **changes: object) -> bm.MonthReport:
    return bm.count_month(_sources(account, **changes), month, today=today)


def _met(report: bm.MonthReport, name: str) -> bool | None:
    return next(item.is_met for item in report.conditions if item.name == name)


def _why(report: bm.MonthReport, name: str) -> tuple[str, ...]:
    return next(item.reasons for item in report.conditions if item.name == name)


def _review(account: _Account) -> None:
    bm.mark_fills_reviewed(_sources(account), MONTH, at=AT)


def test_a_whole_month_is_met_only_after_a_person_reviews_the_fills(account: _Account) -> None:
    """온전한 달은 사람이 체결의 견줌을 본 뒤에만 지켰음이 된다. 바꿀 것이 없어 주문이 없던 날도 매매한 날이다.

    @doc: knowledge/semantic/design/EngineTrading.md#912-묶음의-한-달
    """
    account.fill(DAYS)
    before = sorted(str(path) for path in account.paths.folder.rglob("*"))
    report = _count(account)
    assert report.status is bm.MonthStatus.TO_REVIEW and report.change is bm.BundleChange.FIRST
    assert report.to_document()["traded_days"] == report.trading_days == len(DAYS) == 22
    assert sorted(str(path) for path in account.paths.folder.rglob("*")) == before
    _review(account)
    report = _count(account)
    assert report.status is bm.MonthStatus.MET and report.recount_from is None
    json.dumps(report.to_document(), allow_nan=False)


def test_a_running_month_is_never_met(account: _Account) -> None:
    """달이 끝나기 앞에는 탈이 없어도 도는 중이고, 오늘은 회차가 끝난 뒤에만 센다. 견줌도 미리 보았다고 적지 못한다.

    @doc: knowledge/semantic/design/EngineTrading.md#912-묶음의-한-달
    """
    account.fill(DAYS[:5])
    assert _count(account, today=DAYS[4]).to_document()["traded_days"] == 5
    assert _count(account, today=DAYS[5]).to_document()["missed_days"] == 0
    assert _count(account, today=DAYS[5]).status is bm.MonthStatus.RUNNING
    with pytest.raises(bm.BundleMonthError, match="not over"):
        bm.mark_fills_reviewed(_sources(account), MONTH, at=datetime(2027, 3, 31, 14, 59, tzinfo=UTC))
    account.fill(DAYS[5:])
    assert _count(account, today=DAYS[-1]).status is bm.MonthStatus.RUNNING


def test_without_the_two_outside_answers_nothing_is_met(account: _Account) -> None:
    """포트폴리오의 선택이나 자격을 모르면(받는 자리가 비었거나 실패하면) 다른 것을 다 채워도 모름이다.

    @doc: knowledge/semantic/design/EngineTrading.md#912-묶음의-한-달
    """
    account.fill(DAYS)
    _review(account)

    def fails(*_: object) -> None:
        raise RuntimeError("no ledger")

    for changes in ({"choices": lambda file: None}, {"choices": fails}, {"qualify": lambda *_: None}, {"qualify": fails},
                    {"qualify": _answer(None)}):  # fmt: skip
        report = _count(account, **changes)
        assert report.status is bm.MonthStatus.UNKNOWN
        assert _met(report, "one_bundle" if "choices" in changes else "qualified") is None
    plain = bm.count_month(bm.MonthSources(paths=account.paths, calendar=_Calendar()), MONTH, today=AFTER)
    assert plain.status is bm.MonthStatus.UNKNOWN
    # 하루의 답만 빠져도 모름이고, 하루만 자격이 없어도 못 지킨 것이다. 물을 때 그날의 목표 파일을 그대로 넘긴다.
    all_but_one = _answer(True)
    partly = _count(account, qualify=lambda files: {d: v for d, v in all_but_one(files).items() if d != DAYS[7]})
    assert partly.status is bm.MonthStatus.UNKNOWN
    first_day = _count(account, today=DAYS[0], choices=lambda file: None)
    assert len(first_day.days) == 1 and _met(first_day, "one_bundle") is None
    lost = _count(account, qualify=lambda files: {
        d: bm.Qualification(is_qualified=files[d]["day"] != DAYS[7].isoformat(), reasons=()) for d in files})  # fmt: skip
    assert _why(lost, "qualified") == (f"day:{DAYS[7].isoformat()}",)


@pytest.mark.parametrize(
    ("missed", "status"), [(4, bm.MonthStatus.TO_REVIEW), (5, bm.MonthStatus.NOT_MET)]
)
def test_a_month_needs_four_fifths_of_its_days(account: _Account, missed: int, status: bm.MonthStatus) -> None:
    """22거래일에서 4일 빠지면 지키고 5일 빠지면 못 지킨다. 채울 수 없게 되면 달이 끝나기 앞에도 다시 센다.

    @doc: knowledge/semantic/design/EngineTrading.md#912-묶음의-한-달
    """
    account.fill(DAYS, skip=tuple(DAYS[3 : 3 + missed]))
    report = _count(account)
    assert report.status is status and report.to_document()["missed_days"] == missed
    if status is bm.MonthStatus.NOT_MET:
        assert report.recount_from == "2027-04" and _count(account, today=DAYS[12]).status is status


def test_the_limits_shared_with_retraining() -> None:
    """10거래일과 5분의 4의 경계.

    @doc: knowledge/semantic/design/EngineTrading.md#912-묶음의-한-달
    """
    assert bm.enough_days(8, 10) and not bm.enough_days(7, 10) and not bm.enough_days(9, 9)


def test_each_missed_day_has_its_cause(account: _Account) -> None:
    """거부한 날, 만료된 날, 목표가 없던 날, 꺼져 있던 날, 회차가 멈춘 날, 모두 거부된 날은 저마다의 까닭으로 빠진 날이다.

    @doc: knowledge/semantic/design/EngineTrading.md#912-묶음의-한-달
    """
    account.fill(DAYS, skip=tuple(DAYS[1:8]))
    for day, approval in ((DAYS[1], "rejected"), (DAYS[2], "expired")):
        account.targets(day)
        path = account.paths.service_days_dir / f"{day.isoformat()}.json"
        path.write_text(json.dumps({**json.loads(path.read_text()), "approval": approval}))
    account.state(DAYS[3], targets={"status": "failed", "detail": "x"})
    for day, status, decisions in ((DAYS[5], "auto_off", ()), (DAYS[6], "done", (False, False)), (DAYS[7], "done", (True, False))):
        account.targets(day)
        account.run(day, status, decisions)
    found = {item.day: item for item in _count(account).days}
    assert [found[day].missed for day in DAYS[1:8]] == [
        "rejected", "expired", "no_targets", "no_run", "auto_off", "all_rejected", None]  # fmt: skip
    assert found[DAYS[7]].rejected_orders == 1
    assert _met(_count(account), "one_bundle") is True and _count(account).problems == ()


@pytest.mark.parametrize(
    ("changes", "reason"),
    [
        ({"experiment_id": EXP2}, "changed"),
        ({"rule": "grpo"}, "changed"),
        ({"fingerprint": "f2"}, "model_changed"),
        ({"full_history": {"used": "tested"}}, "model_changed"),
        ({"experiment_id": None, "chosen_by": "none", "allocation": None}, "cash"),
        ({"allocation": None}, "no_policy"),
    ],
)
def test_a_change_inside_the_month_restarts_the_count(account: _Account, changes: dict, reason: str) -> None:
    """달 가운데 묶음, 정책의 지문, 배운 길이가 바뀌거나 현금이 되면 그 달은 못 지켰고 다음 달부터 다시 센다. 되돌려도 같다.

    @doc: knowledge/semantic/design/EngineTrading.md#912-묶음의-한-달
    """
    account.fill(DAYS)
    account.targets(DAYS[9], **changes)
    report = _count(account)
    assert _why(report, "one_bundle") == (f"{reason}:{DAYS[9].isoformat()}",)
    assert report.status is bm.MonthStatus.NOT_MET and report.recount_from == "2027-04"


def test_a_changed_portfolio_restarts_but_a_new_name_does_not(account: _Account) -> None:
    """포트폴리오의 값이 바뀌면 다른 묶음이고, 이름표만 바뀌면 같은 묶음이다. 운용 시도의 번호만 바뀌면 설정을 보기 앞에는 모름이다.

    @doc: knowledge/semantic/design/EngineTrading.md#912-묶음의-한-달
    """
    account.fill(DAYS)
    late = DAYS[9].isoformat()

    def read(new: dict):
        return lambda file: new if file["day"] >= late else CHOICES

    renamed = {"x": CHOICES["b"], "y": CHOICES["a"]}
    changed = {**CHOICES, "a": {"strategy": "rank", "params": {"count": 30}}}
    assert _met(_count(account, choices=read(renamed)), "one_bundle") is True
    assert _why(_count(account, choices=read(changed)), "one_bundle") == (f"changed:{late}",)
    for day in DAYS[9:]:
        account.targets(day, trial=8)
    assert _met(_count(account), "one_bundle") is None
    assert _met(_count(account, setting=lambda file: {"rebalance_days": 5}), "one_bundle") is True
    assert _met(_count(account, setting=lambda file: {"n": file["allocation"]["trial"]}), "one_bundle") is False


def test_the_bundle_must_run_from_the_first_trading_day(account: _Account) -> None:
    """첫 거래일에 목표가 없었으면 그 앞의 마지막 목표가 이미 이 묶음이어야 한다. 앞의 것을 모르면 모름이다.

    @doc: knowledge/semantic/design/EngineTrading.md#912-묶음의-한-달
    """
    account.fill(DAYS, skip=(DAYS[0],))
    assert _why(_count(account), "one_bundle") == ("unknown_start",)
    last = _trading_days("2027-02")[-1]
    account.targets(last, experiment_id="old")
    assert _met(_count(account), "one_bundle") is False
    account.targets(last)
    assert _met(_count(account), "one_bundle") is True


def test_the_first_layer_must_have_learned_every_day(account: _Account) -> None:
    """모든 날로 다시 배우지 않은 1층의 달은 못 지켰다. 시험한 길이로 돌아간 뒤 처음부터 그 길이로 돈 달은 센다.

    @doc: knowledge/semantic/design/EngineTrading.md#912-묶음의-한-달
    """
    account.fill(DAYS, full_history={"used": "tested"})
    assert _count(account).status is bm.MonthStatus.TO_REVIEW
    account.fill(DAYS, full_history=None)
    assert _met(_count(account), "full_history") is False and _count(account).status is bm.MonthStatus.NOT_MET


def test_unreadable_records_are_unknown_not_met(account: _Account) -> None:
    """상태 파일이 깨지거나, 회차가 있는데 없거나, 사본이 해시와 다르면 그 달은 모름이다. 매매 기록이나 달력을 모를 때도 같다.

    @doc: knowledge/semantic/design/EngineTrading.md#912-묶음의-한-달
    """
    account.fill(DAYS)
    _review(account)
    state = account.paths.service_days_dir / f"{DAYS[4].isoformat()}.json"
    copy = account.paths.service_targets_dir / f"{DAYS[4].isoformat()}.json"
    for path, broken in ((state, "{"), (state, "[]"), (state, None), (copy, "{}"), (copy, None)):
        kept = path.read_text()
        path.unlink() if broken is None else path.write_text(broken)
        assert _count(account).status is bm.MonthStatus.UNKNOWN, (path, broken)
        path.write_text(kept)
    assert _count(account).status is bm.MonthStatus.MET
    journal = account.paths.journal_file
    kept = journal.read_text()
    for broken in (kept + '{"type"', None, kept.replace('"mode": "paper"', '"mode": "live"')):
        journal.unlink() if broken is None else journal.write_text(broken)
        report = _count(account)
        assert report.status is bm.MonthStatus.UNKNOWN and report.to_document()["traded_days"] is None
        journal.write_text(kept)
    assert _count(account, month="2026-12").status is bm.MonthStatus.UNKNOWN


def test_a_deleted_state_file_is_not_a_quiet_day(account: _Account) -> None:
    """상태 파일이 없는데 목표의 사본이 남았으면 꺼져 있던 날이 아니라 지워진 날이라 모름이다.

    @doc: knowledge/semantic/design/EngineTrading.md#912-묶음의-한-달
    """
    account.fill(DAYS, skip=(DAYS[4],))
    account.targets(DAYS[4])
    (account.paths.service_days_dir / f"{DAYS[4].isoformat()}.json").unlink()
    assert _met(_count(account), "one_bundle") is None


def test_problems_must_be_resolved(account: _Account) -> None:
    """멈춘 회차는 문제이고, 뒤의 탈 없는 회차나 계좌 받아들이기가 풀어 준다. 마지막 날의 것은 다음 달 첫 거래일까지 기다린다.

    @doc: knowledge/semantic/design/EngineTrading.md#912-묶음의-한-달
    """
    account.fill(DAYS, skip=(DAYS[3], DAYS[-1]))
    lines = account.paths.journal_file.read_text().splitlines(keepends=True)
    account.paths.journal_file.write_text("".join(lines[:7]))
    account.targets(DAYS[3])
    account.run(DAYS[3], "place_failed", (True, True))
    with open(account.paths.journal_file, "a") as stream:
        stream.writelines(lines[7:])
    account.targets(DAYS[-1])
    account.run(DAYS[-1], error=True)
    first = _trading_days("2027-04")[0]
    report = _count(account, today=first)
    assert [(item.day, item.kind, item.is_resolved) for item in report.problems] == [
        (DAYS[3], "place_failed", True), (DAYS[-1], "error", False)]  # fmt: skip
    assert _met(report, "problems") is None and report.status is bm.MonthStatus.UNKNOWN
    assert _count(account).status is bm.MonthStatus.NOT_MET
    account.write("adopted", AFTER, snapshot={"mode": "paper"})
    assert _count(account).status is bm.MonthStatus.NOT_MET
    text = account.paths.journal_file.read_text().replace("2027-04-05T", f"{first.isoformat()}T")
    account.paths.journal_file.write_text(text)
    assert _count(account).status is bm.MonthStatus.TO_REVIEW


def test_an_unfinished_run_is_a_problem(account: _Account) -> None:
    """끝나지 않은 회차의 날은 빠진 날이고 문제다.

    @doc: knowledge/semantic/design/EngineTrading.md#912-묶음의-한-달
    """
    account.fill(DAYS[:-1])
    account.targets(DAYS[-1])
    account.run(DAYS[-1], None)
    report = _count(account)
    assert report.days[-1].missed == "unfinished" and report.problems[0].kind == "unfinished"
    assert report.status is bm.MonthStatus.NOT_MET


def test_a_second_failure_does_not_resolve_the_first(account: _Account) -> None:
    """뒤의 회차도 멈췄으면 앞의 문제는 풀리지 않았다.

    @doc: knowledge/semantic/design/EngineTrading.md#912-묶음의-한-달
    """
    account.fill(DAYS[:-2])
    for day in DAYS[-2:]:
        account.targets(day)
        account.run(day, "broker_error")
    assert [item.is_resolved for item in _count(account).problems] == [False, False]


def test_the_answers_to_the_three_questions_live_in_one_place(account: _Account, monkeypatch) -> None:
    """지금 값으로는 시도 33의 조건이 자격에 들고, 단순한 규칙의 달은 시작되지 않고, 견줌은 3층만 바뀐 달에만 쓴다. 상수만 바꾸면 달라진다.

    @doc: knowledge/semantic/design/EngineTrading.md#912-묶음의-한-달
    """
    account.fill(DAYS)

    def only(*reasons: str):
        return _answer(False, *reasons)

    assert (bm.FIRST_NEEDS_REPLACEMENT, set(bm.COMPARED_CHANGES)) == (True, {"policy"})
    assert _met(_count(account, qualify=only("prediction:may_not_replace_33")), "qualified") is False
    monkeypatch.setattr(bm, "FIRST_NEEDS_REPLACEMENT", False)
    assert _met(_count(account, qualify=only("prediction:may_not_replace_33")), "qualified") is True
    assert _met(_count(account, qualify=only("prediction:may_not_replace_33", "prediction:not_accepted")), "qualified") is False
    assert _met(_count(account, qualify=only()), "qualified") is False
    half = bm.Qualification(is_qualified=False, reasons=("prediction:may_not_replace_33",), unknown=("policy:allocations",))
    report = _count(account, qualify=lambda files: dict.fromkeys(files, half))
    assert _met(report, "qualified") is None and _why(report, "qualified") == ("policy:allocations",)
    live = bm.Bundle(experiment_id="old", rule="equal_weight", trial=7)
    assert _met(_count(account, qualify=only("prediction:may_not_replace_33"), live=lambda month: live), "qualified") is False
    monkeypatch.setattr(bm, "PAPER_POLICY_MAY_CHANGE", False)
    report = _count(account)
    assert _why(report, "policy_allowed") == ("waiting_for_answer",) and report.status is bm.MonthStatus.NOT_MET
    assert _met(_count(account, live=lambda month: live), "net_return") is True
    monkeypatch.setattr(bm, "COMPARED_CHANGES", frozenset({"prediction"}))
    assert _met(_count(account, live=lambda month: live), "net_return") is None


def test_the_answer_on_the_paper_policy_is_not_given_yet() -> None:
    """셋째의 지금 값은 거짓이다(파일에 적힌 값).

    @doc: knowledge/semantic/design/EngineTrading.md#912-묶음의-한-달
    """
    assert "\nPAPER_POLICY_MAY_CHANGE = False\n" in Path(bm.__file__).read_text(encoding="utf-8")


def test_only_the_third_layer_is_compared_by_net_return(account: _Account) -> None:
    """3층만 바뀐 묶음은 순수익이 더 커야 지키고, 지면 진 것이고, 모르면 모름이다. 다른 조건을 못 채운 달은 진 것이 아니다.

    @doc: knowledge/semantic/design/EngineTrading.md#912-묶음의-한-달
    """
    account.fill(DAYS, rule="grpo", fingerprint="f1")
    _review(account)
    live = bm.Bundle.from_document(
        {"experiment_id": EXP1, "rule": "equal_weight", "trial": 5, "choices": list(CHOICES.values()), "setting": None}
    )
    for answer, status in ((True, "met"), (False, "lost"), (None, "unknown")):
        report = _count(account, live=lambda month: live, compare=_says(answer))
        assert report.change is bm.BundleChange.POLICY and report.status.value == status
    fell = _count(account, live=lambda month: live, compare=_says(False), qualify=_answer(False))
    assert fell.status is bm.MonthStatus.NOT_MET
    assert _count(account, live=lambda month: live, choices=lambda file: None).change is None


def test_a_closed_bundle_stays_closed_under_a_new_number(account: _Account) -> None:
    """닫은 묶음은 달을 채워도 닫힘이다. 운용 시도의 번호와 정책의 지문을 바꿔 돌아와도 열린 것으로 보이지 않는다.

    @doc: knowledge/semantic/design/EngineTrading.md#912-묶음의-한-달
    """
    account.fill(DAYS)
    _review(account)
    bundle = _count(account).bundle
    assert bundle is not None
    assert bm.close_bundle(account.paths, bundle, reason="declined", note="줄\u2028나눔", at=AT)
    assert not bm.close_bundle(account.paths, bundle, reason="declined", note=None, at=AT)
    assert stat.S_IMODE(account.paths.bundle_month_file.stat().st_mode) == 0o600
    assert _count(account).status is bm.MonthStatus.CLOSED
    account.fill(DAYS, trial=8, fingerprint="f9")
    assert _count(account).status is bm.MonthStatus.UNKNOWN and _met(_count(account), "not_closed") is None
    account.fill(DAYS, experiment_id=EXP2)
    assert _count(account).status is bm.MonthStatus.MET
    with pytest.raises(bm.BundleMonthError, match="not known"):
        bm.close_bundle(
            account.paths, bm.Bundle(experiment_id="e", rule="grpo", trial=1), reason="lost", note=None, at=AT
        )


@pytest.mark.parametrize(
    "tail",
    ['{"type":"closed"', "{}\n", "[]\n", '{"type":"closed","at":"2027-04-05T00:00:00+00:00","reason":"lost","bundle":{}}\n',
     '{"type":"other","at":"2027-04-05T00:00:00+00:00"}\n'],
)  # fmt: skip
def test_a_broken_marks_file_never_shows_a_bundle_as_open(account: _Account, tail: str) -> None:
    """표시 파일이 깨졌으면 묶음은 닫혔는지 모름이고 지켰음이 되지 않는다. 깨진 파일에 덧붙이지 않는다.

    @doc: knowledge/semantic/design/EngineTrading.md#912-묶음의-한-달
    """
    account.fill(DAYS)
    _review(account)
    path = account.paths.bundle_month_file
    path.write_text(path.read_text() + tail)
    kept = path.read_bytes()
    report = _count(account)
    assert report.status is bm.MonthStatus.UNKNOWN and _met(report, "not_closed") is None
    assert _met(report, "fills_reviewed") is None
    with pytest.raises(bm.BundleMonthError):
        _review(account)
    assert path.read_bytes() == kept


def test_the_command_counts_and_marks_without_the_broker(account: _Account, tmp_path: Path, capsys) -> None:
    """명령은 증권사를 만들지 않고 달을 JSON으로 낸다. 바깥의 답이 이어지기 전에는 모름이고 묶음을 닫지 못한다.

    @doc: knowledge/semantic/design/EngineTrading.md#94-명령
    """
    account.fill(DAYS)
    holidays = tmp_path / "holidays.json"
    holidays.write_text(json.dumps({"2027": ["2027-03-01"]}))
    env = {"ROBOFRAMEWORK_TRADING_DIR": str(account.paths.folder), "ROBOFRAMEWORK_MARKET_HOLIDAYS": str(holidays)}

    def broker(*_: object):
        raise AssertionError("the broker must not be called")

    def call(*argv: str, environ: dict[str, str] = env) -> int:
        return main(["bundle", *argv], environ=environ, clock=lambda: AT, broker_factory=broker)

    assert call("reviewed", "--month", MONTH) == 0 and call("reviewed", "--month", MONTH) == 0
    capsys.readouterr()
    assert call("status", "--month", MONTH) == 0
    assert json.loads(capsys.readouterr().out)["status"] == "unknown"
    assert call("status") == 0 and json.loads(capsys.readouterr().out)["month"] == "2027-04"
    assert call("close", "--month", MONTH) == 1 and call("reviewed", "--month", "2027-04") == 1
    for argv in (("close",), ("status", "--month", "2027-3"), ("status", "--month", "2027-05"), ("status", "--reason", "x")):
        assert call(*argv) == 2
    assert call("status", environ={"ROBOFRAMEWORK_TRADING_DIR": str(account.paths.folder)}) == 2
    assert call("status", environ={**env, "ROBOFRAMEWORK_CONFIRMATION_DIR": "ledger"}) == 2


def test_counting_never_reaches_the_broker_or_the_switch() -> None:
    """이 모듈은 증권사, 주문하는 회차, 자동 투자 스위치를 켜는 함수를 가져오지 않는다.

    @doc: knowledge/semantic/design/EngineTrading.md#912-묶음의-한-달
    """
    tree = ast.parse(Path(bm.__file__).read_text(encoding="utf-8"))
    names = {
        f"{node.module}.{alias.name}"
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom)
        for alias in node.names
    }
    ours = {name for name in names if name.startswith("roboframework.")}
    assert ours == {
        "roboframework.market.require_aware",
        "roboframework.trading.accounts.AccountPaths",
        "roboframework.trading.auto_switch.require_reason",
        "roboframework.trading.journal.JournalError",
        "roboframework.trading.journal.OrderJournal",
        "roboframework.trading.journal.RECORD_KINDS",
        "roboframework.trading.results.EXIT_OK",
        "roboframework.trading.results.EXIT_REJECTED",
        "roboframework.trading.runner.RunStatus",
    }


_LIVE = bm.Bundle.from_document(
    {"experiment_id": EXP1, "rule": "equal_weight", "trial": 5, "choices": list(CHOICES.values()), "setting": None}
)


@pytest.mark.parametrize("kind", ["other", "holiday"])
def test_a_run_outside_the_morning_round_makes_the_month_unknown(account: _Account, kind: str) -> None:
    """아침의 회차가 아니거나 거래일이 아닌 날의 회차가 있으면 무엇으로 주문했는지 몰라 모름이다. 바뀐 달은 그대로 못 지킨 것이다.

    @doc: knowledge/semantic/design/EngineTrading.md#912-묶음의-한-달
    """
    account.fill(DAYS)
    _review(account)
    if kind == "other":
        account.write("run_started", DAYS[3], run=f"{DAYS[3].isoformat()}-extra", day=DAYS[3].isoformat())
        account.write("run_finished", DAYS[3], run=f"{DAYS[3].isoformat()}-extra", status="done", placed=1)
        reason = f"other_run:{DAYS[3].isoformat()}"
    else:
        account.run(date(2027, 3, 6))
        reason = "not_trading_day:2027-03-06"
    report = _count(account)
    assert _why(report, "one_bundle") == (reason,) and report.status is bm.MonthStatus.UNKNOWN
    account.targets(DAYS[9], experiment_id=EXP2)
    assert _met(_count(account), "one_bundle") is False


def test_a_run_on_a_day_whose_targets_failed_is_unknown(account: _Account) -> None:
    """목표를 만들지 못했다는 날에 회차가 있으면 목표가 없던 날이 아니라 모름이다.

    @doc: knowledge/semantic/design/EngineTrading.md#912-묶음의-한-달
    """
    account.fill(DAYS)
    _review(account)
    account.state(DAYS[4], targets={"status": "failed", "detail": "x"})
    report = _count(account)
    assert report.days[4].targets == "unknown" and report.status is bm.MonthStatus.UNKNOWN


def test_a_lost_bundle_stays_closed_when_nobody_closes_it(account: _Account) -> None:
    """견줌에서 진 묶음은 사람이 닫지도 견줌을 보지도 않아도 뒤의 달에 닫힌 것이다. 새 지문으로도, 실전 묶음이 바뀐 뒤에도 같다.
    앞달의 견줌을 모르면 모름이고, 이겼거나 채우지 못한 앞달은 막지 않는다. 닫을 때는 진 것으로 적는다.

    @doc: knowledge/semantic/design/EngineTrading.md#912-묶음의-한-달
    """
    april = _trading_days("2027-04")
    account.fill(DAYS, rule="grpo", fingerprint="f1")
    account.fill(april, rule="grpo", fingerprint="f2")
    late = datetime(2027, 5, 10, 3, 0, tzinfo=UTC)
    bm.mark_fills_reviewed(_sources(account), "2027-04", at=late)

    def april_after(march: bool | None, **changes: object) -> bm.MonthReport:
        def compare(question: bm.MonthQuestion) -> bm.MonthComparison:
            return _says(march if question.month == MONTH else True)(question)

        given = {"live": lambda month: _LIVE, "compare": compare, **changes}
        return _count(account, late.date(), "2027-04", **given)

    assert april_after(True).status is bm.MonthStatus.MET
    lost = april_after(False)
    assert lost.status is bm.MonthStatus.CLOSED and _why(lost, "not_closed") == ("lost:2027-03",) and lost.has_lost
    assert april_after(None).status is bm.MonthStatus.UNKNOWN
    other = bm.Bundle(experiment_id="new", rule="grpo", trial=1)
    assert april_after(False, live=lambda month: _LIVE if month == MONTH else other).status is bm.MonthStatus.CLOSED

    def not_known(month: str) -> bm.Bundle:
        if month == MONTH:
            raise LookupError(month)
        return _LIVE

    assert april_after(False, live=not_known).status is bm.MonthStatus.UNKNOWN
    march = _count(account, live=lambda month: _LIVE, compare=_says(False))
    assert march.status is bm.MonthStatus.LOST and march.has_lost
    account.targets(DAYS[9], experiment_id=EXP2)
    assert april_after(False).status is bm.MonthStatus.MET


def test_december_needs_the_next_year(account: _Account) -> None:
    """다음 해의 휴장일을 모르면 언제까지 풀어야 하는지 몰라 12월은 모름이다.

    @doc: knowledge/semantic/design/EngineTrading.md#912-묶음의-한-달
    """
    account.fill(_trading_days("2027-12"))
    report = _count(account, date(2028, 1, 5), "2027-12")
    assert _why(report, "problems") == ("no_calendar",) and report.status is bm.MonthStatus.UNKNOWN


def test_a_policy_without_a_fingerprint_is_unknown(account: _Account) -> None:
    """강화학습인데 지문이 없으면 가운데서 정책이 바뀌었는지 몰라 모름이다.

    @doc: knowledge/semantic/design/EngineTrading.md#912-묶음의-한-달
    """
    account.fill(DAYS, rule="grpo")
    assert _met(_count(account), "one_bundle") is None


def test_an_unknown_journal_line_is_unknown_and_adjusted_days_are_shown(account: _Account) -> None:
    """매수를 줄인 날의 수를 보이고, 매매 기록에 모르는 종류의 줄이 있으면 매매한 날도 모름이다.

    @doc: knowledge/semantic/design/EngineTrading.md#912-묶음의-한-달
    """
    account.fill(DAYS)
    account.write("adjusted", DAYS[2], run=f"{DAYS[2].isoformat()}-daily")
    report = _count(account)
    assert report.to_document()["adjusted_days"] == 1 and report.days[2].is_adjusted
    account.write("new_kind", DAYS[2])
    assert _count(account).to_document()["traded_days"] is None


def test_marks_are_written_only_into_a_real_paper_account(account: _Account, tmp_path: Path) -> None:
    """그달의 모의 매매 기록이 없으면 보았다고 적지 못하고 폴더를 만들지 않는다. 표시 파일이 링크면(끊긴 것도) 읽지도 쓰지도 않는다.

    @doc: knowledge/semantic/design/EngineTrading.md#912-묶음의-한-달
    """
    with pytest.raises(bm.BundleMonthError, match="no paper trading record"):
        _review(account)
    nowhere = bm.MonthSources(paths=AccountPaths(tmp_path / "typo"), calendar=_Calendar())
    with pytest.raises(bm.BundleMonthError):
        bm.mark_fills_reviewed(nowhere, MONTH, at=AT)
    with pytest.raises(bm.BundleMonthError):
        bm.close_bundle(nowhere.paths, _LIVE, reason="lost", note=None, at=AT)
    assert not (tmp_path / "typo").exists()
    account.fill(DAYS)
    account.paths.bundle_month_file.symlink_to(tmp_path / "gone.jsonl")
    assert _met(_count(account), "not_closed") is None
    with pytest.raises(bm.BundleMonthError):
        _review(account)
    assert not (tmp_path / "gone.jsonl").exists()


def test_the_close_command_records_a_loss(account: _Account, tmp_path: Path, monkeypatch) -> None:
    """진 달을 닫으면 `lost`, 아니면 `declined`로 적는다.

    @doc: knowledge/semantic/design/EngineTrading.md#912-묶음의-한-달
    """
    account.fill(DAYS, rule="grpo", fingerprint="f1")
    holidays = tmp_path / "holidays.json"
    holidays.write_text(json.dumps({"2027": ["2027-03-01"]}))
    env = {"ROBOFRAMEWORK_TRADING_DIR": str(account.paths.folder), "ROBOFRAMEWORK_MARKET_HOLIDAYS": str(holidays)}
    for won, reason in ((True, "declined"), (False, "lost")):
        given = _sources(account, live=lambda month: _LIVE, compare=_says(won))
        monkeypatch.setattr(bundle_sources, "month_sources", lambda *_, given=given: given)
        assert main(["bundle", "close", "--month", MONTH], environ=env, clock=lambda: AT) == 0
        monkeypatch.undo()
        monkeypatch.setattr(bm, "PAPER_POLICY_MAY_CHANGE", True)
        assert json.loads(account.paths.bundle_month_file.read_text())["reason"] == reason
        account.paths.bundle_month_file.unlink()


def test_a_morning_round_with_another_day_is_unknown_in_both_months(account: _Account) -> None:
    """아침의 회차인데 이름의 날과 적힌 날이 다르면 어느 날의 주문인지 몰라 두 달 모두 모름이다.

    @doc: knowledge/semantic/design/EngineTrading.md#912-묶음의-한-달
    """
    april = _trading_days("2027-04")
    account.fill(DAYS[:-1])
    account.targets(DAYS[-1])
    account.write("run_started", DAYS[-1], run=f"{DAYS[-1].isoformat()}-daily", day=april[0].isoformat())
    account.write("run_finished", DAYS[-1], run=f"{DAYS[-1].isoformat()}-daily", status="done", placed=0)
    account.fill(april)
    for month in (MONTH, "2027-04"):
        report = _count(account, date(2027, 5, 10), month)
        assert _why(report, "one_bundle") == (f"wrong_day:{DAYS[-1].isoformat()}",)
        assert _met(report, "one_bundle") is None


def test_earlier_months_start_when_the_account_was_first_adopted(account: _Account) -> None:
    """앞의 달은 계좌를 처음 받아들인 달부터 세고, 까닭은 다섯까지만 보인다. 받아들이기 앞의 회차가 있으면 모름이다.

    @doc: knowledge/semantic/design/EngineTrading.md#912-묶음의-한-달
    """
    asked: list[str] = []

    def live(month: str) -> bm.Bundle | None:
        asked.append(month)
        return None

    account.fill(DAYS)
    assert _met(_count(account, live=live), "not_closed") is True
    assert set(asked) == {"2027-01", "2027-02", "2027-03"}
    broken = _count(account, choices=lambda file: None)
    assert len(_why(broken, "one_bundle")) == 6 and _why(broken, "one_bundle")[-1] == "more:17"
    account.write("adopted", AFTER, snapshot={"mode": "paper"})
    asked.clear()
    assert _met(_count(account, live=live), "not_closed") is True and "2027-01" in asked
    account.run(date(2026, 12, 1))
    assert _why(_count(account), "not_closed") == ("unknown:2026-12",)


_RULE = {"rule": "equal_weight", "values": {}, "rebalance_days": 5, "settings_days": 60, "setting_id": None, "predictions": None}
# 처음의 셋 가운데 둘. 값은 진짜 전략의 기본값이라 처음 정한 값(FIRST_STRATEGIES)과 같아야 2층의 합격 없이 자격이 있다.
_FULL = {
    name: {**PortfolioChoice(strategy=strategy).resolved(), "candidate_id": None}
    for name, strategy in (("a", "low_volatility"), ("b", "market_wide"))
}


def _joined(account: _Account, root: Path, *, ledgers: bool = True) -> bm.MonthSources:
    for name in ("journal", "allocations", "one", "two", "locked"):
        (root / name).mkdir(exist_ok=True)
    env = {"ROBOFRAMEWORK_JOURNAL_DIR": str(root / "journal")}
    if ledgers:
        env |= {"ROBOFRAMEWORK_CONFIRMATION_DIR": str(root / "one"), "ROBOFRAMEWORK_HOLDOUT_DIR": str(root / "locked"),
                "ROBOFRAMEWORK_PORTFOLIO_CONFIRMATION_DIR": str(root / "two")}  # fmt: skip
    return bundle_sources.month_sources(account.paths, _Calendar(), env)


def _allocation(**changes: object) -> dict[str, object]:
    return {"rule": "equal_weight", "trial": 7, "fingerprint": None, "weights": {"a": "0.5", "b": "0.5"},
            "choices": _FULL, "rule_setting": _RULE, **changes}  # fmt: skip


def test_the_present_paper_account_is_not_qualified(account: _Account, tmp_path: Path) -> None:
    """지금의 모의 계좌(시도 33, 강화학습의 운용 시도 3, 선택을 적지 않은 목표 파일)는 빈 장부로도 자격 없음이다. 장부를 주지
    않아도 모든 날로 배우지 않은 것은 뚜렷하다.

    @doc: knowledge/semantic/design/EngineTrading.md#912-묶음의-한-달
    """
    old = {"rule": "grpo", "trial": 3, "fingerprint": "f1", "weights": {"a": "0.5", "b": "0.5"}}
    account.fill(DAYS, attempt=33, allocation=old, full_history=None)
    for ledgers in (True, False):
        report = bm.count_month(_joined(account, tmp_path, ledgers=ledgers), MONTH, today=AFTER)
        assert report.status is bm.MonthStatus.NOT_MET and _met(report, "qualified") is False
        assert "prediction:not_full_history" in _why(report, "qualified")
        assert ("prediction:not_accepted" in _why(report, "qualified")) is ledgers
        assert _met(report, "one_bundle") is None


def test_the_joined_answers_come_from_the_experiments(account: _Account, tmp_path: Path, monkeypatch) -> None:
    """이은 뒤에는 목표 파일의 선택과 설정으로 묶음을 가르고 실험 쪽의 답으로 자격을 본다. 장부를 읽지 못하거나, 답이 하루 빠지거나,
    선택을 적지 않은 날이 하루라도 있으면 지켰음이 아니다.

    @doc: knowledge/semantic/design/EngineTrading.md#912-묶음의-한-달
    """
    from roboframework.experiments import candidates

    account.fill(DAYS, allocation=_allocation())
    sources = _joined(account, tmp_path)
    bm.mark_fills_reviewed(sources, MONTH, at=AT)

    def status() -> bm.MonthStatus:
        return bm.count_month(sources, MONTH, today=AFTER).status

    assert status() is bm.MonthStatus.NOT_MET  # 진짜 판정: 합격이 없다
    unknown = bm.count_month(_joined(account, tmp_path, ledgers=False), MONTH, today=AFTER)
    assert _met(unknown, "qualified") is None and unknown.status is bm.MonthStatus.UNKNOWN
    assert _why(unknown, "qualified") == ("prediction:prediction_confirmations", "policy:allocations")

    asked: list[dict] = []

    def judge(_: object, bundles: dict) -> dict:
        asked.append(bundles)
        return {day: candidates.Eligibility(is_qualified=True, shortfalls=()) for day in bundles}

    monkeypatch.setattr(candidates, "judge_bundles", judge)
    assert status() is bm.MonthStatus.MET
    assert [*asked[-1]] == DAYS and asked[-1][DAYS[0]].experiment_id == EXP1
    # 번호만 바뀌면 같은 묶음이고, 설정이 바뀌면 번호가 같아도 다른 묶음이다.
    account.targets(DAYS[9], allocation=_allocation(trial=8))
    assert status() is bm.MonthStatus.MET
    account.targets(DAYS[9], allocation=_allocation(rule_setting={**_RULE, "rebalance_days": 6}))
    assert status() is bm.MonthStatus.NOT_MET
    # 시험 중이면 뺀 쪽을 본다.
    trying = _allocation(
        choices={**_FULL, "c": _FULL["a"]}, choices_without_trial=_FULL, exploration={"trial": "c", "entered_on": "2027-03-10"})
    account.targets(DAYS[9], allocation=trying)
    assert status() is bm.MonthStatus.MET
    account.targets(DAYS[9], allocation={name: value for name, value in _allocation().items() if name != "choices"})
    assert status() is bm.MonthStatus.UNKNOWN
    account.targets(DAYS[9], allocation=_allocation(choices={}))  # 비중에 있는 이름의 선택이 없다
    assert status() is bm.MonthStatus.UNKNOWN and DAYS[9] not in asked[-1]


def test_both_sides_agree_on_the_same_bundle(account: _Account, tmp_path: Path) -> None:
    """같은 묶음인지의 답이 실험 쪽의 Bundle.is_same과 같다. 이름표와 차례는 양쪽 다 보지 않는다. 뜻이 다른 것은 배운 길이뿐이고(여기서는
    같은 묶음), 새 칸이 없는 옛 파일에서 모름과 뚜렷한 답이 갈리는 곳이 둘 있다.

    @doc: knowledge/semantic/design/EngineTrading.md#912-묶음의-한-달
    """
    from roboframework.experiments.candidates import read_bundle

    sources = _joined(account, tmp_path)
    other = {**_FULL, "a": {**_FULL["a"], "parameters": {"slots": "30"}}}
    confirmed = {**_FULL, "a": {**_FULL["a"], "candidate_id": "c" * 64}}
    files = [
        {"day": "2027-03-02", "attempt": 90, "chosen_by": "user", "experiment_id": experiment, "full_history": {"used": "full"},
         "allocation": _allocation(**changes)}
        for experiment, changes in (
            (EXP1, {}), (EXP2, {}), (EXP1, {"trial": 8}), (EXP1, {"choices": other}), (EXP1, {"choices": confirmed}),
            (EXP1, {"weights": {"x": "0.5", "y": "0.5"}, "choices": {"x": _FULL["a"], "y": _FULL["b"]}}),
            (EXP1, {"choices": {"a": _FULL["b"], "b": _FULL["a"]}}), (EXP1, {"choices": {**_FULL, "c": _FULL["a"]}}),
            (EXP1, {"rule_setting": {**_RULE, "settings_days": 61}}),
            (EXP1, {"rule": "grpo", "rule_setting": {**_RULE, "rule": "grpo"}}))
    ]  # fmt: skip
    for one in files:
        for two in files:
            mine = bm.same_bundle(bm.read_bundle(one, sources), bm.read_bundle(two, sources))
            assert mine is read_bundle(one).is_same(read_bundle(two))

    def answers(two: dict) -> tuple[bool | None, bool | None]:
        mine = bm.same_bundle(bm.read_bundle(files[0], sources), bm.read_bundle(two, sources))
        return mine, read_bundle(files[0]).is_same(read_bundle(two))

    def without(*names: str, **changes: object) -> dict:
        return {**files[0], "allocation": {k: v for k, v in _allocation(**changes).items() if k not in names}}

    assert answers(files[2]) == answers(files[5]) == answers(files[6]) == (True, True)
    assert answers({**files[0], "full_history": {"used": "tested"}}) == (True, False)
    assert answers(without("choices")) == answers(without("rule_setting", trial=8)) == (None, None)
    assert answers(without("rule_setting")) == (True, None)
    assert answers(without("choices", weights={"a": "1"})) == (None, False)


def _learned(names: tuple[str, str], *, trial: int = 7, written: bool = False, **changes: object) -> dict[str, object]:
    """진짜 운용 설정으로 만든 강화학습의 `allocation`. written이면 기본값과 같은 값을 글로 적은 설정이다."""
    from roboframework.experiments.allocation import AllocationSetting
    from roboframework.experiments.targets import ChosenPolicy, _rule_setting

    picked = [PortfolioChoice(strategy="low_volatility"), PortfolioChoice(strategy="market_wide")]
    if written:
        picked = [PortfolioChoice(strategy=item.strategy, settings=dict(item.build(1).settings)) for item in picked]
        assert picked[0].settings
    setting = AllocationSetting(rule="grpo", portfolios=dict(zip(names, picked, strict=True)), **changes)  # type: ignore[arg-type]
    policy = ChosenPolicy(trial=trial, setting=setting, fingerprint="f1", learned_on={"attempt": 90, "experiment_id": EXP1})
    return {"rule": "grpo", "trial": trial, "fingerprint": "f1", "weights": dict.fromkeys(names, "0.5"),
            "choices": setting.choices(), "rule_setting": _rule_setting(policy)}  # fmt: skip


@pytest.mark.parametrize(
    ("changes", "same"),
    [
        ({"trial": 8}, True),
        ({"trial": 8, "seed": 5}, True),
        ({"trial": 8, "written": True}, True),
        ({"trial": 8, "names": ("x", "y")}, True),
        ({"trial": 8, "names": ("y", "x")}, True),
        ({"trial": 8, "rebalance_days": 6}, False),
        ({"trial": 8, "values": {"steps": "3"}}, False),
        ({"trial": 8, "risk_aversion": 3.0}, False),
    ],
)
def test_a_learned_policy_is_the_same_bundle_whatever_it_is_called(
    account: _Account, tmp_path: Path, changes: dict, same: bool
) -> None:
    """진짜 운용 설정에서 낸 강화학습의 묶음은 번호, 씨앗, 이름표가 바뀌거나 기본값을 글로 적어도 같은 묶음이고, 주기나 값이나 위험
    회피가 바뀌면 다른 묶음이다.

    @doc: knowledge/semantic/design/EngineTrading.md#912-묶음의-한-달
    """
    sources = _joined(account, tmp_path)
    given = {"names": ("a", "b"), **changes}

    def read(allocation: Mapping[str, object]) -> bm.Bundle:
        file = {"day": "2027-03-02", "attempt": 90, "chosen_by": "user", "experiment_id": EXP1,
                "full_history": {"used": "full"}, "allocation": allocation}  # fmt: skip
        return bm.read_bundle(file, sources)

    assert bm.same_bundle(read(_learned(("a", "b"))), read(_learned(**given))) is same


@pytest.mark.parametrize("changes", [{"names": ("x", "y")}, {"names": ("a", "b"), "written": True}, {"names": ("a", "b"), "seed": 5}])
def test_a_lost_policy_does_not_come_back_under_other_names(
    account: _Account, tmp_path: Path, monkeypatch, changes: dict
) -> None:
    """3월에 진 강화학습 묶음은 닫지 않아도, 4월에 새 번호와 새 이름표로(또는 기본값을 글로 적거나 씨앗만 바꿔) 돌아오면 `closed`다.
    진짜로 다른 설정이면 막지 않는다.

    @doc: knowledge/semantic/design/EngineTrading.md#912-묶음의-한-달
    """
    from roboframework.experiments import candidates

    monkeypatch.setattr(candidates, "judge_bundles", lambda _, bundles: {
        day: candidates.Eligibility(is_qualified=True, shortfalls=()) for day in bundles})  # fmt: skip
    april = _trading_days("2027-04")
    account.fill(DAYS, allocation=_learned(("a", "b")))
    account.fill(april, allocation=_learned(trial=8, **changes))
    sources = _joined(account, tmp_path)
    file = json.loads((account.paths.service_targets_dir / f"{DAYS[0].isoformat()}.json").read_text())
    live = replace(bm.read_bundle(file, sources), rule="equal_weight", trial=1, setting=None)
    sources = replace(sources, live=lambda month: live, compare=lambda asked: _says(asked.month != MONTH)(asked))
    late = datetime(2027, 5, 10, 3, 0, tzinfo=UTC)
    bm.mark_fills_reviewed(sources, "2027-04", at=late)

    def april_status() -> tuple[bm.MonthStatus, tuple[str, ...]]:
        report = bm.count_month(sources, "2027-04", today=late.date())
        return report.status, _why(report, "not_closed")

    assert bm.count_month(sources, MONTH, today=late.date()).status is bm.MonthStatus.LOST
    assert april_status() == (bm.MonthStatus.CLOSED, ("lost:2027-03",))
    for day in april:
        account.targets(day, allocation=_learned(("a", "b"), trial=9, rebalance_days=6))
    assert april_status() == (bm.MonthStatus.MET, ())


@pytest.mark.parametrize(
    ("layer", "reason"),
    [
        ("portfolio", "rules_changed"),  # 전략의 규칙의 판이 오름
        ("prediction", "not_accepted"),  # 1층의 기준의 판이 오름
        ("portfolio", "not_accepted"),  # 2층의 기준의 판이 오름
        ("portfolio", "unknown"),
    ],
)
def test_a_lost_bundle_does_not_reopen_when_a_version_rises(
    account: _Account, tmp_path: Path, monkeypatch, layer: str, reason: str
) -> None:
    """3월에 자격이 있고 진 묶음은, 판이 올라 3월의 자격이 없어지고 4월 앞에 새 판으로 다시 합격해도 지켰음이 되지 않는다. 3월에
    이겼거나 다른 조건이 모자랐거나 실전 묶음이 없었거나 다른 묶음이면 막지 않는다. 닫으면 판과 관계없이 닫힌 것이다.

    @doc: knowledge/semantic/design/EngineTrading.md#912-묶음의-한-달
    """
    from roboframework.experiments import candidates

    has_risen = False

    def judge(_: object, bundles: dict) -> dict:
        missing = candidates.Shortfall(layer=layer, name="a", reason=reason, source="x" if reason == "unknown" else None)
        old = candidates.Eligibility(is_qualified=None if reason == "unknown" else False, shortfalls=(missing,))
        new = candidates.Eligibility(is_qualified=True, shortfalls=())
        return {day: old if has_risen and day < APRIL[0] else new for day in bundles}

    monkeypatch.setattr(candidates, "judge_bundles", judge)
    account.fill(DAYS, allocation=_learned(("a", "b")))
    account.fill(APRIL, allocation=_learned(("a", "b")))
    joined = _joined(account, tmp_path)
    file = json.loads((account.paths.service_targets_dir / f"{DAYS[0].isoformat()}.json").read_text())
    live = replace(bm.read_bundle(file, joined), rule="equal_weight", trial=1, setting=None)
    late = datetime(2027, 5, 10, 3, 0, tzinfo=UTC)
    bm.mark_fills_reviewed(joined, "2027-04", at=late)

    def count(march: bool | None = False, month: str = "2027-04", **changes: object) -> bm.MonthReport:
        given = {"live": lambda _: live, "compare": lambda asked: _says(march if asked.month == MONTH else True)(asked), **changes}
        return bm.count_month(replace(joined, **given), month, today=late.date())

    assert _why(count(), "not_closed") == ("lost:2027-03",)
    has_risen = True
    report = count()
    assert (_met(report, "not_closed"), _why(report, "not_closed")) == (None, ("lost_unqualified:2027-03",))
    assert report.status is bm.MonthStatus.UNKNOWN and not report.has_lost
    unknown = count(None)
    assert unknown.status is bm.MonthStatus.UNKNOWN and _why(unknown, "not_closed") == ("unknown:2027-03",)
    march = count(month=MONTH)
    assert march.status is (bm.MonthStatus.UNKNOWN if reason == "unknown" else bm.MonthStatus.NOT_MET)
    assert count(True).status is bm.MonthStatus.MET
    assert count(live=lambda month: None if month == MONTH else live).status is bm.MonthStatus.MET
    account.targets(DAYS[-1], allocation=_learned(("a", "b"), rebalance_days=6))  # 3월은 한 묶음이 아니었다
    assert count().status is bm.MonthStatus.MET
    for day in DAYS:
        account.targets(day, allocation=_learned(("a", "b"), rebalance_days=6))  # 3월에 진 것은 다른 묶음이다
    assert count().status is bm.MonthStatus.MET
    for day in DAYS:
        account.targets(day, allocation=_learned(("a", "b")))
    assert count().status is bm.MonthStatus.UNKNOWN
    bm.close_bundle(account.paths, march.bundle, reason="declined", note="lost in march", at=late)
    assert count().status is bm.MonthStatus.CLOSED


LATE = datetime(2027, 5, 10, 3, 0, tzinfo=UTC)


def _two_months(account: _Account) -> None:
    account.fill(DAYS, rule="grpo", fingerprint="f1")
    account.fill(APRIL, rule="grpo", fingerprint="f2")
    bm.mark_fills_reviewed(_sources(account), "2027-04", at=LATE)


def _given(march: bool | None = False, qualified: bool | None = True, **changes: object) -> dict[str, object]:
    """실전 묶음이 있고 4월은 이긴 자료. march는 3월의 견줌, qualified는 3월의 자격."""
    def qualify(files: Mapping[date, object]) -> dict[date, bm.Qualification]:
        return {day: bm.Qualification(is_qualified=qualified if day < APRIL[0] else True) for day in files}

    return {"live": lambda month: _LIVE, "compare": lambda asked: _says(march if asked.month == MONTH else True)(asked),
            "qualify": qualify, **changes}  # fmt: skip


@pytest.mark.parametrize(
    ("limits", "march", "lacking"),
    [
        ({}, {"qualified": False}, "qualified"),  # 전략의 규칙의 판이나 1층·2층의 기준의 판이 오름
        ({"MIN_MONTH_DAYS": 22}, {"skip": 1}, "days"),
        ({"MIN_TRADED_SHARE": (21, 22)}, {"skip": 1}, "days"),
        ({"COMPARED_CHANGES": frozenset()}, {}, "net_return"),
        ({"PAPER_POLICY_MAY_CHANGE": False}, {}, None),
    ],
)
def test_a_settled_loss_stays_lost_whatever_changes(
    account: _Account, monkeypatch, limits: dict, march: dict, lacking: str | None
) -> None:
    """진 달을 굳히면 뒤에 판, 날의 문턱, 견주는 바뀜이 바뀌어도 그달은 진 것이고 뒤의 달은 닫힌 것이다. 다시 센 것과 다른 조건은
    드러난다. 다시 불러도 한 줄이다.

    @doc: knowledge/semantic/design/EngineTrading.md#912-묶음의-한-달
    """
    _two_months(account)
    if "skip" in march:
        for day in (DAYS[3], DAYS[4]):
            account.state(day, targets=json.loads((account.paths.service_days_dir / f"{day.isoformat()}.json").read_text())["targets"],
                          approval={"status": "expired"})  # fmt: skip
            account.write("run_finished", day, run=f"{day.isoformat()}-daily", status="place_failed", placed=0)
        account.write("adopted", date(2027, 3, 31), snapshot={"mode": "paper"})
    sources = _sources(account, **_given())
    assert bm.count_month(sources, MONTH, today=LATE.date()).status is bm.MonthStatus.LOST
    assert bm.settle_month(sources, MONTH, at=LATE)
    kept = account.paths.bundle_month_file.read_bytes()
    for name, value in limits.items():
        monkeypatch.setattr(bm, name, value)
    if "MIN_MONTH_DAYS" in limits:
        monkeypatch.setattr(bm, "MIN_MONTH_DAYS", 23)
    sources = _sources(account, **_given(qualified=march.get("qualified", True)))
    assert not bm.settle_month(sources, MONTH, at=LATE)
    assert account.paths.bundle_month_file.read_bytes() == kept
    settled = bm.count_month(sources, MONTH, today=LATE.date())
    assert settled.status is bm.MonthStatus.LOST and settled.has_lost
    assert settled.differs == (() if lacking is None else (lacking,))
    assert settled.to_document()["settled"] == {
        "at": LATE.isoformat(), "outcome": "lost", "never_qualified": False, "note": None, "differs": list(settled.differs)}
    april = bm.count_month(sources, "2027-04", today=LATE.date())
    assert april.status is bm.MonthStatus.CLOSED and _why(april, "not_closed") == ("lost:2027-03",) and april.has_lost


def test_a_month_that_was_never_qualified_is_settled_as_not_lost(account: _Account) -> None:
    """자격만 모자라고 견줌에서 이기지 못한 달은 그냥은 굳지 않는다. 사람이 그때도 자격이 없었다고 정해 굳히면 진 것이 아니고 뒤의
    달이 풀린다. 그래도 사람이 닫으면 닫힌 것이다.

    @doc: knowledge/semantic/design/EngineTrading.md#912-묶음의-한-달
    """
    _two_months(account)
    for march in (False, None):
        with pytest.raises(bm.BundleMonthError, match="never-qualified"):
            bm.settle_month(_sources(account, **_given(march, qualified=False)), MONTH, at=LATE)
    sources = _sources(account, **_given(qualified=False))
    assert _why(bm.count_month(sources, "2027-04", today=LATE.date()), "not_closed") == ("lost_unqualified:2027-03",)
    with pytest.raises(ValueError, match="reason"):
        bm.settle_month(sources, MONTH, at=LATE, never_qualified=True)
    with pytest.raises(bm.BundleMonthError, match="does not need"):
        bm.settle_month(_sources(account, **_given()), MONTH, at=LATE, never_qualified=True, note="x")
    assert bm.settle_month(sources, MONTH, at=LATE, never_qualified=True, note="확인한 적이 없음")
    march = bm.count_month(sources, MONTH, today=LATE.date())
    assert march.status is bm.MonthStatus.NOT_MET
    shown = march.to_document()["settled"]
    assert (shown["outcome"], shown["never_qualified"], shown["note"]) == ("not_lost", True, "확인한 적이 없음")
    april = bm.count_month(sources, "2027-04", today=LATE.date())
    assert april.status is bm.MonthStatus.MET and _why(april, "not_closed") == ("never_qualified:2027-03",)
    # 다시 세면 진 것으로 보여도 굳힌 것을 쓰고, 다른 곳을 드러낸다.
    again = _sources(account, **_given())
    assert bm.count_month(again, "2027-04", today=LATE.date()).status is bm.MonthStatus.MET
    assert bm.count_month(again, MONTH, today=LATE.date()).differs == ("qualified",)
    bm.close_bundle(account.paths, april.bundle, reason="declined", note=None, at=LATE)
    assert bm.count_month(sources, "2027-04", today=LATE.date()).status is bm.MonthStatus.CLOSED


def test_a_month_is_settled_only_when_its_result_is_known(account: _Account) -> None:
    """다음 달 첫 거래일이 지나기 앞이거나 결과가 모름이면 아무것도 적지 않고 기다린다. 채우지 못한 달은 견줌을 몰라도 굳는다.
    굳힌 뒤에는 기록이 사라져도 그달의 답이 남고, 체결의 견줌을 보았다는 표시는 뒤에 와도 든다.

    @doc: knowledge/semantic/design/EngineTrading.md#912-묶음의-한-달
    """
    _two_months(account)
    account.paths.bundle_month_file.unlink()
    sources = _sources(account, **_given(True))
    until = APRIL[0]
    with pytest.raises(bm.BundleMonthError, match="after 2027-04-01"):
        bm.settle_month(sources, MONTH, at=datetime(until.year, until.month, until.day, 3, tzinfo=UTC))
    for late in (_given(None), _given(True, qualified=None), _given(True, live=lambda month: 1 / 0)):
        with pytest.raises(bm.BundleMonthError, match="not known yet"):
            bm.settle_month(_sources(account, **late), MONTH, at=AT)
    assert not account.paths.bundle_month_file.exists()
    assert bm.settle_month(sources, MONTH, at=AT)
    assert stat.S_IMODE(account.paths.bundle_month_file.stat().st_mode) == 0o600
    assert bm.count_month(sources, MONTH, today=AFTER).status is bm.MonthStatus.TO_REVIEW
    _review(account)
    for day in DAYS:
        (account.paths.service_targets_dir / f"{day.isoformat()}.json").unlink()
    report = bm.count_month(sources, MONTH, today=AFTER)
    assert report.status is bm.MonthStatus.MET and {"one_bundle", "bundle"} <= set(report.differs)
    for day in APRIL[:8]:
        (account.paths.service_targets_dir / f"{day.isoformat()}.json").unlink()
        (account.paths.service_days_dir / f"{day.isoformat()}.json").unlink()
    account.targets(APRIL[9], experiment_id=EXP2)  # 가운데 바뀐 달
    assert bm.settle_month(_sources(account, **_given(compare=_says(None))), "2027-04", at=LATE)
    april = bm.count_month(sources, "2027-04", today=LATE.date())
    assert april.settled is not None and april.settled.outcome is bm.MonthOutcome.NOT_LOST


def test_a_month_that_will_never_be_known_is_given_up_by_a_person(account: _Account) -> None:
    """끝내 알 수 없는 달은 까닭과 함께 모름으로 굳힌다. 그달의 묶음은 닫힌 것이고 다른 묶음은 막지 않는다. 묶음도 모르면 막지 않고
    드러내기만 한다. 결과를 아는 달은 모름으로 굳히지 못한다.

    @doc: knowledge/semantic/design/EngineTrading.md#912-묶음의-한-달
    """
    _two_months(account)
    marks = account.paths.bundle_month_file.read_bytes()
    with pytest.raises(bm.BundleMonthError, match="is known"):
        bm.settle_month(_sources(account, **_given()), MONTH, at=LATE, give_up=True, note="x")
    sources = _sources(account, **_given(None))
    for note in (None, " "):
        with pytest.raises(ValueError, match="reason"):
            bm.settle_month(sources, MONTH, at=LATE, give_up=True, note=note)
    assert bm.settle_month(sources, MONTH, at=LATE, give_up=True, note="견줄 값을 잃음")
    for month in (MONTH, "2027-04"):
        report = bm.count_month(sources, month, today=LATE.date())
        assert report.status is bm.MonthStatus.CLOSED and _why(report, "not_closed") == ("gave_up:2027-03",)
        assert not report.has_lost
    for day in APRIL:
        account.targets(day, rule="grpo", fingerprint="f2", experiment_id=EXP2)
    assert bm.count_month(sources, "2027-04", today=LATE.date()).status is bm.MonthStatus.MET

    account.paths.bundle_month_file.write_bytes(marks)
    for day in DAYS:
        (account.paths.service_targets_dir / f"{day.isoformat()}.json").write_text("{")
    assert bm.count_month(sources, "2027-04", today=LATE.date()).status is bm.MonthStatus.UNKNOWN
    assert bm.settle_month(sources, MONTH, at=LATE, give_up=True, note="사본을 잃음")
    april = bm.count_month(sources, "2027-04", today=LATE.date())
    assert april.status is bm.MonthStatus.MET and _why(april, "not_closed") == ("gave_up:2027-03",)
    assert bm.count_month(sources, MONTH, today=LATE.date()).status is bm.MonthStatus.UNKNOWN


@pytest.mark.parametrize("change", [
    {"outcome": "not_lost"}, {"outcome": None}, {"bundle": None}, {"bundle": {}}, {"change": "x"}, {"month": "2027-3"},
    {"conditions": []}, {"conditions": None}, {"conditions": [1]}, {"at": "2027-05-10"}, {"is_met": 0}, {"is_met": "no"},
    {"name": "x"}, {"reasons": None}, {"note": 3}, {"sha256": None}, "no_hash", "twice", "cut",
])  # fmt: skip
@pytest.mark.parametrize("rehash", [False, True])
def test_a_broken_settled_line_is_unknown(account: _Account, change: dict | str, rehash: bool) -> None:
    """굳힌 줄이 하나라도 깨졌거나, 결과가 조건과 어긋나거나, 한 달이 두 줄이거나, 끝이 잘렸으면 모름이고 더 적지 않는다.

    @doc: knowledge/semantic/design/EngineTrading.md#912-묶음의-한-달
    """
    _two_months(account)
    sources = _sources(account, **_given())
    bm.settle_month(sources, MONTH, at=LATE)
    path = account.paths.bundle_month_file
    lines = path.read_text().splitlines()
    record = json.loads(lines[-1])
    if isinstance(change, dict):
        inside = {name: value for name, value in change.items() if name in ("is_met", "name", "reasons")}
        record |= {name: value for name, value in change.items() if name not in inside}
        if inside:
            record["conditions"][-1] |= inside
        if "sha256" not in change and rehash:
            record["sha256"] = bm._digest(record)
        lines[-1] = json.dumps(record)
    elif change == "no_hash":
        del record["sha256"]
        lines[-1] = json.dumps(record)
    elif change == "twice":
        lines.append(lines[-1])
    path.write_text("\n".join(lines) + ("" if change == "cut" else "\n"))
    broken = path.read_bytes()
    with pytest.raises(bm.BundleMonthError):
        bm.read_marks(account.paths)
    for month in (MONTH, "2027-04"):
        report = bm.count_month(sources, month, today=LATE.date())
        assert _met(report, "not_closed") is not True and report.status is not bm.MonthStatus.MET and report.settled is None
    with pytest.raises(bm.BundleMonthError):
        bm.settle_month(sources, "2027-04", at=datetime(2027, 6, 10, tzinfo=UTC))
    assert path.read_bytes() == broken


@pytest.mark.parametrize("name", ["experiment_id", "choices", "rule"])
def test_a_changed_name_in_a_settled_line_does_not_open_the_bundle(account: _Account, name: str) -> None:
    """굳힌 줄의 묶음의 이름을 한 글자 바꾸면 해시가 맞지 않아 모름이다. 해시까지 맞춰 바꿔도(또는 이름을 읽는 법이 바뀌어도) 다시 읽은
    이름과 달라 진 묶음이 열리지 않고 까닭이 드러난다. 그 이름이 정말 다른 묶음의 것이면 막지 않는다.

    @doc: knowledge/semantic/design/EngineTrading.md#912-묶음의-한-달
    """
    _two_months(account)
    sources = _sources(account, **_given())
    bm.settle_month(sources, MONTH, at=LATE)
    path = account.paths.bundle_month_file
    lines = path.read_text().splitlines()
    record = json.loads(lines[-1])
    if name == "choices":
        record["bundle"]["choices"][0]["strategy"] += "x"
    else:
        record["bundle"][name] = record["bundle"][name][:-1] + "x"

    def april(sources: bm.MonthSources = sources) -> bm.MonthReport:
        path.write_text("\n".join([*lines[:-1], json.dumps(record)]) + "\n")
        return bm.count_month(sources, "2027-04", today=LATE.date())

    assert _why(april(), "not_closed") == ("lost:2027-03",)  # 줄을 쓰지 못하면 다시 센다
    broken = april(_sources(account, **_given(qualified=False)))  # 판이 올라 다시 세어도 모르는 때
    assert broken.status is bm.MonthStatus.UNKNOWN and "unknown" in _why(broken, "not_closed")
    with pytest.raises(bm.BundleMonthError, match="broken"):
        bm.read_marks(account.paths)
    for other in ({"note": "다른 글"}, {"limits": {}}):  # 모양이 맞아 해시만이 가르는 것
        path.write_text(json.dumps({**json.loads(lines[-1]), **other}) + "\n")
        with pytest.raises(bm.BundleMonthError, match="broken"):
            bm.read_marks(account.paths)
    record["sha256"] = bm._digest(record)
    rehashed = april()
    assert rehashed.status is bm.MonthStatus.UNKNOWN and _why(rehashed, "not_closed") == ("bundle_differs:2027-03",)
    assert "bundle" in bm.count_month(sources, MONTH, today=LATE.date()).differs
    for day in APRIL:
        account.targets(day, rule="grpo", fingerprint="f2", experiment_id=EXP2)
    other = april()
    assert other.status is bm.MonthStatus.MET and _why(other, "not_closed") == ("bundle_differs:2027-03",)


@pytest.mark.parametrize("code", [0, 3, 1])
@pytest.mark.parametrize("cut", ["before", "inside"])
def test_a_cut_journal_does_not_settle_a_lost_month(account: _Account, code: int, cut: str) -> None:
    """진 3월의 주문 기록이 14일까지로 잘리면, 상태 파일은 주문을 마쳤다는데 기록에 회차가 없으므로 "채우지 못한 달"이 아니라 모름이고
    굳지 않는다. 되돌리면 진 달로 굳는다. 회차가 멈췄다고 적힌 날(종료 1)은 기록에 없어도 빠진 날이다.

    @doc: knowledge/semantic/design/EngineTrading.md#912-묶음의-한-달
    """
    account.fill(DAYS, rule="grpo", fingerprint="f1")
    whole = account.paths.journal_file.read_text()
    for day in DAYS:
        file = account.paths.service_days_dir / f"{day.isoformat()}.json"
        order = {"status": "done", "exit_code": code, "at": f"{day.isoformat()}T09:02:00+09:00"}
        file.write_text(json.dumps({**json.loads(file.read_text()), "order": order}))
    lines = whole.splitlines(keepends=True)
    kept = [line for line in lines if json.loads(line)["at"][:10] <= "2027-03-14"]
    if cut == "inside":
        kept.append(lines[len(kept)])  # 15일의 회차를 시작한 줄까지
    account.paths.journal_file.write_text("".join(kept))
    sources = _sources(account, **_given())
    report = bm.count_month(sources, MONTH, today=AFTER)
    if code == 1:
        assert report.status is bm.MonthStatus.NOT_MET
        return
    assert report.status is bm.MonthStatus.UNKNOWN and not report.has_lost
    assert _met(report, "days") is None and _met(report, "problems") is None
    assert _why(report, "problems")[0] == "no_record:2027-03-15"
    with pytest.raises(bm.BundleMonthError, match="not known yet: days, problems"):
        bm.settle_month(sources, MONTH, at=AT)
    assert not account.paths.bundle_month_file.exists()
    account.paths.journal_file.write_text(whole)
    assert bm.settle_month(sources, MONTH, at=AT)
    assert bm.count_month(sources, MONTH, today=AFTER).status is bm.MonthStatus.LOST


def test_a_gap_after_the_next_month_began_reaches_back_unless_the_record_goes_on(account: _Account) -> None:
    """3월의 뒤쪽부터 잘린 기록은, 3월과 4월 첫 거래일의 상태 파일에 흔적이 없어도 그 뒤의 날에 빈틈이 있으면 모름이고 굳지 않는다.
    4월 첫 거래일이나 그 뒤의 회차가 빈틈 앞에 있으면 3월의 기록은 온전하므로 뒤의 빈틈은 4월에만 걸린다.

    @doc: knowledge/semantic/design/EngineTrading.md#912-묶음의-한-달
    """
    account.fill([*DAYS, *APRIL[:8]], rule="grpo", fingerprint="f1")
    path = account.paths.journal_file
    whole = path.read_text().splitlines(keepends=True)
    for number, status in ((3, "failed"), (6, "done")):
        file = account.paths.service_days_dir / f"{APRIL[number].isoformat()}.json"
        order = {"status": "done", "exit_code": 0 if status == "done" else 1}
        file.write_text(json.dumps({**json.loads(file.read_text()), "order": order}))
    sources = _sources(account, **_given())

    def cut(day: date) -> None:
        path.write_text("".join(line for line in whole if json.loads(line)["at"][:10] <= day.isoformat()))

    cut(DAYS[9])
    late = datetime(2027, 4, 20, 3, 0, tzinfo=UTC)
    report = bm.count_month(sources, MONTH, today=late.date())
    assert report.status is bm.MonthStatus.UNKNOWN
    assert _why(report, "days") == _why(report, "problems") == (f"no_record:{APRIL[6].isoformat()}",)
    with pytest.raises(bm.BundleMonthError, match="not known yet"):
        bm.settle_month(sources, MONTH, at=late)
    assert bm.count_month(sources, MONTH, today=APRIL[5]).status is bm.MonthStatus.NOT_MET  # 아직 흔적이 없는 때
    for last in (APRIL[0], APRIL[4]):
        cut(last)
        assert bm.count_month(sources, MONTH, today=late.date()).status is bm.MonthStatus.LOST
        assert _met(bm.count_month(sources, "2027-04", today=late.date()), "problems") is None
    cut(DAYS[-1])
    account.write("adopted", APRIL[2], snapshot={"mode": "paper"})
    assert bm.settle_month(sources, MONTH, at=late)
    assert bm.count_month(sources, MONTH, today=late.date()).status is bm.MonthStatus.LOST


class _Killed(BaseException):
    """프로세스가 그 자리에서 죽은 것. 뒤의 줄은 적히지 않는다."""


def test_a_day_killed_while_ordering_is_a_missed_day_not_a_cut_journal(tmp_path: Path, broker_class, monkeypatch) -> None:
    """진짜 매매 서비스와 진짜 주문 회차로, 첫 주문을 내다 죽었다 다시 켜진 날을 만든다. 상태 파일은 `done`(종료 0, `already_ran`)이고
    기록에는 끝난 줄이 없다. 죽은 직후에는 모름이고, 사람이 계좌를 받아들이면 `unfinished`인 빠진 날이며 그달은 굳는다. 그 회차까지만
    남게 기록을 자르면 다시 모름이다.

    @doc: knowledge/semantic/design/EngineTrading.md#912-묶음의-한-달
    """
    stock = Instrument(market=Market.KR, symbol="000001", asset_class=AssetClass.STOCK)
    prices = {stock: Decimal(10_000)}
    account = _Account(tmp_path / "account")
    account.paths.journal_file.unlink()
    (tmp_path / "risk.toml").write_text('max_position_weight = "0.5"\n')
    holidays = tmp_path / "holidays.json"
    holidays.write_text(json.dumps({"2027": ["2027-03-01"]}))
    now = [datetime(2027, 2, 26, 3, 0, tzinfo=UTC)]
    broker = broker_class(cash=Decimal(9_000_000))
    journal = OrderJournal(account.paths.folder)

    def runner() -> OrderRunner:
        return OrderRunner(broker=broker, gate=RiskGate(tmp_path / "risk.toml"), journal=journal, cost_model=ZeroCostModel(), clock=lambda: now[0])

    runner().adopt(prices=prices)
    killed = DAYS[5]
    account.fill(DAYS[:5], rule="grpo", fingerprint="f1")
    account.targets(killed, rule="grpo", fingerprint="f1")
    state = json.loads((account.paths.service_days_dir / f"{killed.isoformat()}.json").read_text())
    copy = account.paths.service_targets_dir / f"{killed.isoformat()}.json"
    TradingDays(account.paths.folder).write(TradingDayState(
        day=killed, targets={**state["targets"], "copy": str(copy)}, confirmation={"request_id": f"trade-{killed}"}, approval="approved"))  # fmt: skip
    results = []

    def run(module: str, args: Sequence[str], timeout: float, interruptible: bool) -> CommandResult:
        assert (module, args[0]) == ("roboframework.trading", "run")
        target = TargetWeights(as_of=now[0], weights={stock: Decimal("0.3")}, cash={Currency.KRW: Decimal("0.7")})
        results.append(runner().run_once(target=target, prices=prices))
        return CommandResult(exit_code_for(results[-1]), "", "")

    def service() -> TradingLoop:
        settings = TradingServiceSettings(
            trading_dir=account.paths.folder, targets_dir=tmp_path, risk_settings=tmp_path / "risk.toml",
            telegram_dir=tmp_path / "telegram", holidays_file=holidays, approval_days=3, sync_alias=None)  # fmt: skip
        return TradingLoop(settings, run, threading.Event(), clock=lambda: now[0], background=lambda work: work())

    def die(*_: object, **__: object) -> None:
        raise _Killed

    (tmp_path / "telegram").mkdir()
    now[0] = datetime(killed.year, killed.month, killed.day, 0, 1, tzinfo=UTC)
    broker.on_place = die
    with monkeypatch.context() as patch:
        write = OrderRunner._write
        patch.setattr(OrderRunner, "_write", lambda self, kind, **values: die() if broker.placed else write(self, kind, **values))
        with pytest.raises(_Killed):
            service().tick()
    broker.on_place = None
    now[0] += timedelta(minutes=1)
    service().tick()
    assert [item.status for item in results] == [RunStatus.ALREADY_RAN] and len(broker.placed) == 1
    order = TradingDays(account.paths.folder).read(killed).order
    assert (order["status"], order["exit_code"]) == ("done", 0)

    sources = _sources(account, **_given())
    report = bm.count_month(sources, MONTH, today=DAYS[6])
    assert _why(report, "problems") == (f"no_record:{killed.isoformat()}",) and report.days[5].is_traded is None
    cut = account.paths.journal_file.read_text()
    now[0] += timedelta(hours=8)
    runner().adopt(prices=prices, note="죽은 뒤 확인함")
    account.fill(DAYS[6:], rule="grpo", fingerprint="f1")
    report = bm.count_month(sources, MONTH, today=AFTER)
    assert (report.days[5].is_traded, report.days[5].missed) == (False, "unfinished")
    assert [(item.kind, item.is_resolved) for item in report.problems] == [("unfinished", True)]
    whole = account.paths.journal_file.read_text()
    account.paths.journal_file.write_text(cut)
    with pytest.raises(bm.BundleMonthError, match="not known yet"):
        bm.settle_month(sources, MONTH, at=AT)
    account.paths.journal_file.write_text(whole)
    assert bm.settle_month(sources, MONTH, at=AT)
    assert bm.count_month(sources, MONTH, today=AFTER).status is bm.MonthStatus.LOST


def test_a_cure_cut_from_the_journal_is_not_an_unresolved_problem(account: _Account) -> None:
    """3월 마지막 날의 문제를 풀어 준 4월 첫 거래일의 회차가 기록에서 잘리면 풀리지 않은 문제가 아니라 모름이다.

    @doc: knowledge/semantic/design/EngineTrading.md#912-묶음의-한-달
    """
    account.fill(DAYS[:-1], rule="grpo", fingerprint="f1")
    account.targets(DAYS[-1], rule="grpo", fingerprint="f1")
    account.run(DAYS[-1], status="place_failed")
    account.targets(APRIL[0], rule="grpo", fingerprint="f1")
    file = account.paths.service_days_dir / f"{APRIL[0].isoformat()}.json"
    file.write_text(json.dumps({**json.loads(file.read_text()), "order": {"status": "done", "exit_code": 0}}))
    sources = _sources(account, **_given())
    report = bm.count_month(sources, MONTH, today=AFTER)
    assert report.status is bm.MonthStatus.UNKNOWN and _why(report, "problems") == ("no_record:2027-04-01",)
    account.run(APRIL[0])
    assert bm.count_month(sources, MONTH, today=AFTER).status is bm.MonthStatus.LOST


def test_the_settle_command_writes_only_the_marks_file(account: _Account, tmp_path: Path, monkeypatch, capsys) -> None:
    """`bundle settle`은 증권사를 만들지 않고 표시 파일에만 한 줄을 더한다. 아직 모르는 달은 1, 틀린 인자는 2다.

    @doc: knowledge/semantic/design/EngineTrading.md#94-명령
    """
    _two_months(account)
    holidays = tmp_path / "holidays.json"
    holidays.write_text(json.dumps({"2027": ["2027-03-01"]}))
    env = {"ROBOFRAMEWORK_TRADING_DIR": str(account.paths.folder), "ROBOFRAMEWORK_MARKET_HOLIDAYS": str(holidays)}

    def files() -> dict[Path, bytes]:
        return {path: path.read_bytes() for path in account.paths.folder.rglob("*")
                if path.is_file() and path != account.paths.bundle_month_file}  # fmt: skip

    def call(given: dict, *argv: str) -> int:
        def broker(*_: object):
            raise AssertionError("the broker must not be called")

        monkeypatch.setattr(bundle_sources, "month_sources", lambda *_: _sources(account, **given))
        return main(["bundle", *argv], environ=env, clock=lambda: LATE, broker_factory=broker)

    before = files()
    month = ("--month", MONTH)
    assert call(_given(None), "settle", *month) == 1 and "net_return" in capsys.readouterr().err
    for argv in (("settle",), ("settle", *month, "--unknown"), ("settle", *month, "--never-qualified"), ("settle", *month, "--reason", "x"),
                 ("close", *month, "--unknown"), ("settle", *month, "--unknown", "--never-qualified", "--reason", "x")):  # fmt: skip
        assert call(_given(), *argv) == 2
    capsys.readouterr()
    assert call(_given(), "settle", *month) == 0 and capsys.readouterr().out == "settled: 2027-03 as lost\n"
    assert call(_given(True), "settle", *month) == 0 and capsys.readouterr().out == "already settled: 2027-03 as lost\n"
    assert call(_given(True), "status", *month) == 0
    assert json.loads(capsys.readouterr().out)["settled"]["differs"] == ["net_return"]
    assert files() == before


def test_an_impossible_year_of_adoption_is_a_broken_record(account: _Account) -> None:
    """계좌를 받아들인 해가 말이 안 되면(`0026`) 수만 달을 세지 않고 깨진 기록으로 본다.

    @doc: knowledge/semantic/design/EngineTrading.md#912-묶음의-한-달
    """
    account.fill(DAYS)
    text = account.paths.journal_file.read_text()
    account.paths.journal_file.write_text(text.replace("2027-01-04T", "0026-01-04T", 1))
    asked: list[str] = []
    report = _count(account, live=asked.append)
    assert report.to_document()["traded_days"] is None and set(asked) == {MONTH}


# ---- 순수익의 견줌 -------------------------------------------------------------------------


class _Returns:
    """실험 쪽에 이은 진짜 `compare`의 자리들과, 답을 남기는 일(굴리기만 가짜)."""

    def __init__(self, account: _Account, root: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        from roboframework.backtest import ResearchSettings
        from roboframework.allocation import RateCostModel
        from roboframework.experiments import ExperimentJournal

        self.account, self.root, self.patch = account, root, monkeypatch
        zero = Decimal(0)
        self.settings = ResearchSettings(
            cost_model=RateCostModel(buy_fee_rate=zero, sell_fee_rate=zero, sell_tax_rate=zero), initial_cash=Decimal(10**8),
            gap_days=35, comparison_days=40, holding_count=3, tranche_count=2, calibrated_architectures=())  # fmt: skip
        self.settings_file = root / "settings.json"
        self.settings_file.write_text(self.settings.to_json())
        for name in ("one", "locked"):
            (root / name).mkdir()
        self.journal = ExperimentJournal(root / "journal")
        for at in (datetime(2027, 1, 5, tzinfo=UTC), datetime(2027, 4, 1, 9, 10, tzinfo=UTC), datetime(2027, 4, 1, 9, 11, tzinfo=UTC)):
            self.begin(at)
        self.env = {
            "ROBOFRAMEWORK_JOURNAL_DIR": str(root / "journal"), "ROBOFRAMEWORK_BUNDLE_ANSWERS_DIR": str(root / "answers"),
            "ROBOFRAMEWORK_RESEARCH_SETTINGS": str(self.settings_file), "ROBOFRAMEWORK_DATA_DIR": str(root / "my data"),
            "ROBOFRAMEWORK_CONFIRMATION_DIR": str(root / "one"), "ROBOFRAMEWORK_HOLDOUT_DIR": str(root / "locked")}  # fmt: skip
        self.live_file = root / "live.json"
        self.live_file.write_text(json.dumps(self.file()))
        self.live = bm.read_bundle(self.file(), self.sources(live=None))

    def begin(self, at: datetime) -> None:
        from roboframework.experiments import Proposal
        from roboframework.models import Experiment
        from roboframework.features import PartChoice

        experiment = Experiment(
            training_days=30, validation_days=30, universe=PartChoice("top_trading_value", {"days": 5, "size": 20}),
            features=(PartChoice("momentum", {"days": 9, "skip_days": 1}),), target=PartChoice("forward_return", {"horizon_days": 5}),
            architecture=PartChoice("rank_linear_with_average", {"uses_market_trend": False}))  # fmt: skip
        self.journal.begin(Proposal(experiment=experiment, reason="test", proposed_by="test"), self.settings, at)

    def file(self, **changes: object) -> dict[str, object]:
        """실전 묶음의 목표 파일. 새 묶음은 3층만 바뀐 것이다."""
        roll = {"roll_start": "2027-02-01", "retrain_days": 20}
        document = {"day": DAYS[-1].isoformat(), "attempt": 90, "experiment_id": EXP1, "chosen_by": "user",
                    "settings_id": self.settings.id, "full_history": {"used": "full"}}  # fmt: skip
        inside = {name: value for name, value in changes.items() if name not in document}
        return {**document, **{k: v for k, v in changes.items() if k in document}, "allocation": _allocation(**{**roll, **inside})}

    def policy(self, **changes: object) -> dict[str, object]:
        rule = {**_RULE, "rule": "grpo", "setting_id": "s" * 64}
        return self.file(**{"rule": "grpo", "trial": 8, "fingerprint": "f1", "rule_setting": rule, **changes})

    def fill(self, **changes: object) -> None:
        file = self.policy(**changes)
        for day in DAYS:
            self.account.targets(day, **{name: value for name, value in file.items() if name != "day"})
            self.account.run(day)

    def sources(self, live: object = ..., **environ: str) -> bm.MonthSources:
        found = bundle_sources.month_sources(
            self.account.paths, _Calendar(), {**self.env, **environ}, live_targets=lambda month: self.live_file)  # fmt: skip
        return replace(found, qualify=_answer(True), live=lambda month: self.live if live is ... else live)

    def count(self, today: date = AFTER, **given: object) -> bm.MonthReport:
        return bm.count_month(self.sources(**given), MONTH, today=today)

    def answer(self, live: str, new: str, count: int = 2, second: dict | None = None) -> Path:
        """`compare-returns`가 남길 답. 물음은 명령처럼 따로 만들고 굴리기만 가짜다."""
        from roboframework.experiments import bundle_returns
        from roboframework.experiments.candidates import read_bundle

        sources = bundle_returns.ReturnSources(
            journal=self.journal, allocations=self.journal, settings=self.settings, load_data=print, provisional_days=print,
            calendar=bundle_sources._Calendar(_Calendar()), answers=self.root / "answers", roll_start=date(2027, 2, 1))  # fmt: skip
        ends = {"equal_weight": Decimal(live), "grpo": Decimal(new)}
        with self.patch.context() as patch:
            patch.setattr(bundle_returns, "_side",
                          lambda sources, bundle, policy, first_day: argparse.Namespace(rule=bundle.rule, learned_to=None))
            patch.setattr(bundle_returns, "_run", lambda _, sides, __, days, *___: [
                (*(Decimal(100),) * (len(days) - 1), ends[side.rule]) for side in sides])  # fmt: skip
            bundle_returns.compare_bundles(
                sources, read_bundle(self.file()), read_bundle(second or self.policy()), DAYS[0], trial_count=count)  # fmt: skip
        (path,) = (self.root / "answers" / MONTH).glob("*.json")
        return path


@pytest.fixture
def returns(account: _Account, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> _Returns:
    """3층만 바뀐 묶음의 한 달을 채운 계좌와, 실험 쪽에 이은 순수익의 견줌. 두 계좌를 굴리려 하면 멈춘다.

    @doc: knowledge/semantic/design/EngineTrading.md#11-테스트
    """
    from roboframework.experiments import targets

    def rolled(*_: object) -> None:
        raise AssertionError("counting a month must never roll the accounts")

    monkeypatch.setattr(targets, "_run_process", rolled)
    found = _Returns(account, tmp_path, monkeypatch)
    found.fill()
    _review(account)
    return found


def _tree(folder: Path) -> dict[str, bytes | None]:
    return {str(path): path.read_bytes() if path.is_file() else None for path in folder.rglob("*")}


def test_a_month_reads_only_the_saved_answer(returns: _Returns) -> None:
    """남은 답이 없으면 굴리지도 쓰지도 않고 모름과 돌릴 명령을 말한다. 답이 있으면 이긴 달은 지켰고, 비기거나 진 달은 진 것이다. 답을
    읽는 데는 기록에서 묶음을 되찾지 못해도 된다.

    @doc: knowledge/semantic/design/EngineTrading.md#912-묶음의-한-달
    """
    before = _tree(returns.root)
    report = returns.count()
    assert report.change is bm.BundleChange.POLICY and report.status is bm.MonthStatus.UNKNOWN
    assert _met(report, "net_return") is None and _why(report, "net_return") == ("no_answer",)
    with pytest.raises(bm.BundleMonthError, match=r"net_return \(no_answer\)"):
        bm.settle_month(returns.sources(), MONTH, at=AT)
    assert _tree(returns.root) == before
    for live, new, status, larger in (("101", "103", "met", True), ("103", "101", "lost", False), ("101", "101", "lost", False)):
        path = returns.answer(live, new)
        report = returns.count()
        assert report.status.value == status and _met(report, "net_return") is larger
        shown = report.to_document()["comparison"]
        assert (shown["is_larger"], shown["days"], shown["trial_count"], shown["command"]) == (larger, 22, 2, None)
        assert shown["first_return"] == pytest.approx(float(live) / 100 - 1)
        assert shown["difference"] == pytest.approx((float(new) - float(live)) / 100) and shown["luck_width"] is not None
        json.dumps(shown, allow_nan=False)
        path.unlink()


def test_the_told_command_asks_the_same_question(returns: _Returns, monkeypatch) -> None:
    """말해 준 명령을 그대로 돌리면 실험 쪽의 명령이 같은 물음에 답을 남기고, 다음에 셀 때 그 답이 읽힌다.

    @doc: knowledge/semantic/design/EngineTrading.md#912-묶음의-한-달
    """
    from roboframework.experiments import bundle_returns, cli

    holidays = returns.root / "holidays.json"
    holidays.write_text(json.dumps({"2027": ["2027-03-01"]}))
    comparison = returns.count(ROBOFRAMEWORK_MARKET_HOLIDAYS=str(holidays)).comparison
    words = shlex.split(comparison.command)
    assert words[:4] == ["python", "-m", "roboframework.experiments", "compare-returns"] and comparison.trial_count == 2
    assert words[words.index("--data-dir") + 1] == str(returns.root / "my data") and "--holdout-dir" in words
    counts = []

    def run(_: object, sides: list, __: object, days: tuple, count: int, ___: object) -> list:
        counts.append(count)
        return [(*(Decimal(100),) * (len(days) - 1), Decimal(105 if side.rule == "grpo" else 99)) for side in sides]

    with monkeypatch.context() as patch:
        patch.setattr(bundle_returns, "_side",
                          lambda sources, bundle, policy, first_day: argparse.Namespace(rule=bundle.rule, learned_to=None))
        patch.setattr(bundle_returns, "_run", run)
        assert cli.main(words[3:]) == 0
    assert counts == [2] and returns.count().status is bm.MonthStatus.MET


def test_a_retrained_policy_is_compared_by_its_folder(returns: _Returns, monkeypatch) -> None:
    """가리키는 파일로 만든 목표면 그 정책의 폴더를 견줌과 돌릴 명령에 넘긴다. 폴더의 변수가 없거나, 이름이 폴더 밖을 가리키거나,
    폴더가 지워졌으면 견주지 않고 모름이다.

    @doc: knowledge/semantic/design/EngineTrading.md#912-묶음의-한-달
    """
    from roboframework.experiments import bundle_returns

    live = returns.root / "live"
    (live / "policies/2027-02-0123456789ab").mkdir(parents=True)

    def why(name: object, **environ: str) -> tuple[str, ...]:
        returns.fill(source="deployed", deployed={"policy": name})
        return _why(returns.count(**environ), "net_return")

    given = {"ROBOFRAMEWORK_POLICY_POINTER": str(live)}
    assert why("2027-02-0123456789ab") == ("not_set",)
    for name in ("..", "../policies", "/etc", "", 7):
        assert why(name, **given) == ("unknown",)
    assert why("2027-01-0123456789ab", **given) == ("policy_gone",)
    asked = []
    monkeypatch.setattr(bundle_returns, "_trained_again", lambda sources, bundle, folder: asked.append(folder))
    monkeypatch.setattr(bundle_returns, "_identity", lambda sources, bundle, policy: {"rule": bundle.rule})
    folder = live / "policies/2027-02-0123456789ab"
    assert why("2027-02-0123456789ab", **given) == ("no_answer",) and asked == [None, folder]
    words = shlex.split(returns.count(**given).comparison.command)
    assert words[words.index("--second-policy") + 1] == str(folder) and "--first-policy" not in words


def test_the_trial_count_is_the_one_when_the_judgment_began(returns: _Returns) -> None:
    """시도 수는 다음 달 첫 거래일 18:10까지 시작한 것이다. 그 뒤에 시도가 늘어도 같고, 다른 수로 셈한 답은 이겼어도 모름이다.

    @doc: knowledge/semantic/design/EngineTrading.md#912-묶음의-한-달
    """
    path = returns.answer("100", "110", count=3)
    report = returns.count()
    assert _met(report, "net_return") is None and _why(report, "net_return") == ("trial_count_differs",)
    assert report.comparison.second_return is None
    path.unlink()
    returns.answer("100", "110")
    for _ in range(3):
        returns.begin(datetime(2027, 4, 2, tzinfo=UTC))
    assert returns.count().status is bm.MonthStatus.MET


def test_another_question_or_a_broken_answer_is_unknown(returns: _Returns) -> None:
    """1층의 시도 번호나 배운 길이가 다르면 다른 물음이라 그 답을 쓰지 않는다. 고쳐진 답, 실전의 목표 파일이 없거나 다름, 다른 연구
    설정이나 굴리기의 값, 옛 목표 파일, 주지 않은 변수, 깨진 시도 기록은 저마다의 까닭으로 모름이다. 까닭에는 경로도 수익도 없다.

    @doc: knowledge/semantic/design/EngineTrading.md#912-묶음의-한-달
    """
    path = returns.answer("100", "110")

    def why(**given: object) -> str:
        report = returns.count(**given)
        assert _met(report, "net_return") is None and report.status is not bm.MonthStatus.MET
        assert report.comparison.second_return is None
        (reason,) = _why(report, "net_return")
        return reason

    assert returns.count().status is bm.MonthStatus.MET
    text = path.read_text()
    path.write_text(text.replace('"110"', '"111"'))
    assert why() == "failed" and str(path) in returns.count().comparison.message
    path.write_text(text)
    assert why(ROBOFRAMEWORK_BUNDLE_ANSWERS_DIR="") == "not_set"
    assert why(ROBOFRAMEWORK_RESEARCH_SETTINGS="") == "not_set"
    live = returns.live_file.read_text()
    for changes, reason in (
        ({"attempt": 91}, "no_answer"), ({"full_history": {"used": "tested"}}, "no_answer"), ({"trial": 9}, None),
        ({"experiment_id": EXP2}, "live_targets_differ"), ({"settings_id": "x"}, "settings_differ"),
        ({"roll_start": "2027-02-02"}, "roll_differs"), ({"retrain_days": 19}, "roll_differs"),
    ):  # fmt: skip
        returns.live_file.write_text(json.dumps(returns.file(**changes)))
        assert returns.count().status is bm.MonthStatus.MET if reason is None else why() == reason
    returns.live_file.write_text('{"net_return": 0.1234')
    assert why() == "unknown"
    message = returns.count().comparison.message
    assert str(returns.live_file) in message and "JSONDecodeError" in message and "1234" not in message
    returns.live_file.unlink()
    assert why() == "unknown" and "FileNotFoundError" in returns.count().comparison.message
    returns.live_file.write_text(live)
    returns.fill(attempt=91)
    assert why() == "no_answer"
    # 두 파일이 함께 다른 굴리기의 값이면 다른 물음이고, 함께 적지 않았으면 모름이다.
    for changes, reason in (({"retrain_days": 19}, "no_answer"), ({"roll_start": "2027-02-02"}, "no_answer"), ({"roll_start": None}, "roll_differs")):
        returns.live_file.write_text(json.dumps(returns.file(**changes)))
        returns.fill(**changes)
        assert why() == reason
    returns.live_file.write_text(live)
    returns.fill()
    assert returns.count().status is bm.MonthStatus.MET
    broken = returns.root / "journal"
    (next(iter(sorted(broken.glob("*/proposal.json"))))).write_text("{")
    assert why() == "unknown"
    message = returns.count().comparison.message
    assert "proposal.json" in message and "JSONDecodeError" in message


def test_a_month_without_the_live_targets_or_the_roll_is_unknown(returns: _Returns) -> None:
    """실전의 목표 파일을 주는 쪽이 없거나, 목표 파일에 굴리기의 값이 없으면 모름이다. 판정을 시작하는 날에는 아직 묻지 않는다.

    @doc: knowledge/semantic/design/EngineTrading.md#912-묶음의-한-달
    """
    returns.answer("100", "110")
    assert returns.count(APRIL[1]).status is bm.MonthStatus.MET
    early = returns.count(APRIL[0])
    assert _why(early, "net_return") == ("not_over",) and early.comparison is None and early.status is bm.MonthStatus.UNKNOWN
    plain = bundle_sources.month_sources(returns.account.paths, _Calendar(), returns.env)
    plain = replace(plain, qualify=_answer(True), live=lambda month: returns.live)
    assert _why(bm.count_month(plain, MONTH, today=AFTER), "net_return") == ("no_live_targets",)
    for name in ("roll_start", "retrain_days"):
        old = returns.file()
        del old["allocation"][name]
        returns.live_file.write_text(json.dumps(old))
        assert _why(returns.count(), "net_return") == ("roll_differs",)


def test_a_change_below_the_policy_only_shows_the_returns(returns: _Returns) -> None:
    """1층이나 2층이 바뀐 달에는 두 순수익을 보이기만 하고, 졌어도 진 달이 아니다. 실전 묶음이 없거나 그대로인 달에는 묻지 않는다.

    @doc: knowledge/semantic/design/EngineTrading.md#912-묶음의-한-달
    """
    new = {"experiment_id": EXP2, "attempt": 92}
    returns.fill(**new)
    returns.answer("110", "100", second=returns.policy(**new))
    report = returns.count()
    assert report.change is bm.BundleChange.PREDICTION and report.status is bm.MonthStatus.MET and not report.has_lost
    assert _why(report, "net_return") == ("shown_only",) and report.comparison.is_larger is False
    assert returns.count(live=None).comparison is None
    same = returns.count(live=bm.read_bundle(returns.policy(**new), returns.sources()))
    assert same.change is bm.BundleChange.NONE and same.comparison is None


def test_no_return_is_written_with_the_settled_month(returns: _Returns) -> None:
    """굳힌 줄에는 이겼는지만 있고 수익은 없다. 답을 잃어도 굳힌 결과는 그대로다.

    @doc: knowledge/semantic/design/EngineTrading.md#912-묶음의-한-달
    """
    path = returns.answer("110", "101.2345")
    assert bm.settle_month(returns.sources(), MONTH, at=AT)
    line = returns.account.paths.bundle_month_file.read_text()
    assert '"outcome": "lost"' in line and "comparison" not in line and "2345" not in line and "0.0123" not in line
    path.unlink()
    report = returns.count()
    assert report.status is bm.MonthStatus.LOST and report.differs == ("net_return",)


def test_wrong_places_of_the_answers_are_refused(returns: _Returns) -> None:
    """답의 폴더가 시도 기록, 장부, 계좌, 에이전트의 폴더와 겹치거나 연구 설정을 읽을 수 없으면 세기 앞에 멈춘다.

    @doc: knowledge/semantic/design/EngineTrading.md#912-묶음의-한-달
    """
    for place in ("journal/answers", "allocations", "targets/x", "locked", "account/answers", "agents/a", "."):
        with pytest.raises(ValueError, match="must be apart"):
            returns.sources(
                ROBOFRAMEWORK_BUNDLE_ANSWERS_DIR=str(returns.root / place), ROBOFRAMEWORK_AGENTS_DIR=str(returns.root / "agents")
            )
    returns.settings_file.write_text("{")
    with pytest.raises(ValueError, match="ROBOFRAMEWORK_RESEARCH_SETTINGS"):
        returns.sources()


def test_places_the_comparison_does_not_use_never_stop_the_command(returns: _Returns, monkeypatch) -> None:
    """견줌을 쓰지 않을 때는 다른 자리의 변수가 상대 경로여도 전처럼 센다. 쓸 때도 시세와 휴장일은 절대 경로로 바꿔 명령에 적을 뿐이고,
    답과 섞이면 안 되는 자리만 거절한다.

    @doc: knowledge/semantic/design/EngineTrading.md#912-묶음의-한-달
    """
    monkeypatch.chdir(returns.root)
    apart = ("ROBOFRAMEWORK_TARGETS_DIR", "ROBOFRAMEWORK_TARGETS_MODELS_DIR", "ROBOFRAMEWORK_AGENTS_DIR")
    shown = {"ROBOFRAMEWORK_DATA_DIR": "data", "ROBOFRAMEWORK_MARKET_HOLIDAYS": "holidays.json"}
    loose = {name: "somewhere" for name in apart}
    for unset in ("ROBOFRAMEWORK_BUNDLE_ANSWERS_DIR", "ROBOFRAMEWORK_RESEARCH_SETTINGS"):
        rest = {"ROBOFRAMEWORK_BUNDLE_ANSWERS_DIR": "answers", "ROBOFRAMEWORK_RESEARCH_SETTINGS": "none.json", unset: ""}
        report = returns.count(**loose, **shown, **rest)
        assert _why(report, "net_return") == ("not_set",) and report.comparison.message == f"{unset} is not set"
    for name in apart:
        with pytest.raises(ValueError, match=name):
            returns.sources(**{name: "somewhere"})
    words = shlex.split(returns.count(**shown).comparison.command)
    assert words[words.index("--data-dir") + 1] == str(returns.root / "data")
    assert words[words.index("--market-holidays") + 1] == str(returns.root / "holidays.json")


def test_the_daily_round_never_loads_the_experiments() -> None:
    """매매 명령과 매매 서비스를 올려도 실험 쪽과 그것을 잇는 모듈이 올라오지 않는다.

    @doc: knowledge/semantic/design/EngineTrading.md#912-묶음의-한-달
    """
    code = ("import sys, roboframework.trading.cli, roboframework.services.trading; "
            "print([m for m in sys.modules if m.startswith('roboframework.experiments') or 'bundle' in m])")  # fmt: skip
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True)
    assert done.stdout.strip() == "[]"
