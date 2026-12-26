"""묶음의 한 달을 기록에서 다시 세는 것과 사람의 표시 둘의 단위 테스트. 가짜 계좌 폴더만 쓴다.

@doc: knowledge/semantic/design/EngineTrading.md#912-묶음의-한-달
"""

import ast
import hashlib
import json
import stat
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest

from roboframework.trading import bundle_month as bm
from roboframework.trading.accounts import AccountPaths
from roboframework.trading.cli import main

MONTH = "2027-03"  # 휴장일을 빼면 22거래일(3월 1일은 휴장)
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
        file = {"day": day.isoformat(), "attempt": 90, "experiment_id": "exp1", "chosen_by": "user",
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
    """15거래일과 5분의 4의 경계.

    @doc: knowledge/semantic/design/EngineTrading.md#912-묶음의-한-달
    """
    assert bm.enough_days(12, 15) and not bm.enough_days(11, 15) and not bm.enough_days(14, 14)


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
        ({"experiment_id": "exp2"}, "changed"),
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
    assert _met(_count(account, qualify=only("may_not_replace_33")), "qualified") is False
    monkeypatch.setattr(bm, "FIRST_NEEDS_REPLACEMENT", False)
    assert _met(_count(account, qualify=only("may_not_replace_33")), "qualified") is True
    assert _met(_count(account, qualify=only("may_not_replace_33", "not_accepted")), "qualified") is False
    assert _met(_count(account, qualify=only()), "qualified") is False
    live = bm.Bundle(experiment_id="old", rule="equal_weight", trial=7)
    assert _met(_count(account, qualify=only("may_not_replace_33"), live=lambda month: live), "qualified") is False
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
        {"experiment_id": "exp1", "rule": "equal_weight", "trial": 5, "choices": list(CHOICES.values()), "setting": None}
    )
    for answer, status in ((True, "met"), (False, "lost"), (None, "unknown")):
        report = _count(account, live=lambda month: live, compare=lambda *_, value=answer: value)
        assert report.change is bm.BundleChange.POLICY and report.status.value == status
    fell = _count(account, live=lambda month: live, compare=lambda *_: False, qualify=_answer(False))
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
    account.fill(DAYS, experiment_id="exp2")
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
        "roboframework.trading.runner.RunStatus",
    }


_LIVE = bm.Bundle.from_document(
    {"experiment_id": "exp1", "rule": "equal_weight", "trial": 5, "choices": list(CHOICES.values()), "setting": None}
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
    account.targets(DAYS[9], experiment_id="exp2")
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
        def compare(live: bm.Bundle, bundle: bm.Bundle, month: str) -> bool | None:
            return march if month == MONTH else True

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
    march = _count(account, live=lambda month: _LIVE, compare=lambda *_: False)
    assert march.status is bm.MonthStatus.LOST and march.has_lost
    account.targets(DAYS[9], experiment_id="exp2")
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
        given = _sources(account, live=lambda month: _LIVE, compare=lambda *_, value=won: value)
        monkeypatch.setattr(bm, "MonthSources", lambda given=given, **_: given)
        assert main(["bundle", "close", "--month", MONTH], environ=env, clock=lambda: AT) == 0
        monkeypatch.undo()
        monkeypatch.setattr(bm, "PAPER_POLICY_MAY_CHANGE", True)
        assert json.loads(account.paths.bundle_month_file.read_text())["reason"] == reason
        account.paths.bundle_month_file.unlink()
