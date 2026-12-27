"""지난달의 묶음 굳히기(13.13)의 테스트. 가짜 명령과 가짜 시계로 돌리고, 한 번은 진짜 명령을 가짜 계좌 폴더에 부른다.

@doc: knowledge/semantic/design/Deploy.md#71-단위-테스트
"""

import contextlib
import hashlib
import io
import json
import re
import shutil
import subprocess
import sys
import threading
from collections.abc import Sequence
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest

from roboframework.backtest.holdout import HoldoutAttempt, HoldoutLedger, HoldoutSplit
from roboframework.experiments.confirmation import (
    ConfirmationAttempt,
    ConfirmationLedger,
    PortfolioConfirmationAttempt,
)
from roboframework.services import bundle_settle
from roboframework.services.bundle_settle import (
    BundleSettler,
    RecordFolders,
    settle_enabled,
)
from roboframework.services.commands import CommandResult
from roboframework.services.market_days import MarketCalendar
from roboframework.services.trading import TradingLoop
from roboframework.trading.cli import main
from tests.unit.roboframework.services.test_trading_service import World, kst

MONTH = "2027-01"
# 2월의 거래일. 첫 거래일은 2027-02-01이다.
FEBRUARY = [date(2027, 2, day) for day in (1, 2, 3, 4, 5, 10, 11, 12, 15, 16, 17, 18, 19, 22)]
HOLIDAYS = {"2027": ["2027-01-01", "2027-02-08", "2027-02-09"]}
NOT_KNOWN = CommandResult(1, "", f"stopped: the result of {MONTH} is not known yet: net_return (no_answer)\n")
DECIDE = CommandResult(1, "", "stopped: the bundle did not win: close the bundle, or settle with --never-qualified\n")
SETTLED = CommandResult(0, f"settled: {MONTH} as not_lost\n", "")
_CONDITIONS = ("one_bundle", "full_history", "qualified", "policy_allowed", "days", "problems", "fills_reviewed",
               "net_return", "not_closed")
_SECRET = {"is_larger": None, "first_return": 0.1234, "second_return": 0.5678, "message": "/research/attempts"}


def _report(status: str = "met", outcome: str | None = "not_lost", command: str | None = None, **answers: object) -> dict:
    conditions = [{"name": name, "is_met": answers.get(name, True), "reasons": ["day:/x"]} for name in _CONDITIONS]
    return {
        "month": MONTH, "status": status, "bundle": {"experiment_id": "x"}, "conditions": conditions,
        "recount_from": "2027-02" if status == "not_met" else None, "comparison": {**_SECRET, "command": command},
        "settled": None if outcome is None else {"outcome": outcome},
    }


class Bench:
    """가짜 명령을 부르는 굳히기 단계 하나.

    @doc: knowledge/semantic/design/Deploy.md#71-단위-테스트
    """

    def __init__(self, folder: Path, *, is_counted: bool = True) -> None:
        self.folder = folder
        self.targets = folder / "service" / "targets"
        self.targets.mkdir(parents=True)
        content = {"day": "2027-01-04", "full_history": {"used": "full"} if is_counted else None}
        (self.targets / "2027-01-04.json").write_text(json.dumps(content))
        holidays = folder / "holidays.json"
        holidays.write_text(json.dumps(HOLIDAYS))
        self.calls: list[tuple[str, ...]] = []
        self.settle = SETTLED
        self.status: dict | str = _report()
        self.posts: list[str] = []
        self.can_post = True
        self.stop = threading.Event()
        self.settler = BundleSettler(folder, MarketCalendar(holidays), self._run, self._post, self.stop)

    def _run(self, module: str, args: Sequence[str], timeout: float, interruptible: bool) -> CommandResult:
        assert module == "roboframework.trading" and interruptible and 0 < timeout <= 300
        self.calls.append(tuple(args))
        if args[1] == "settle":
            return self.settle
        text = self.status if isinstance(self.status, str) else json.dumps(self.status)
        return CommandResult(0, text, "")

    def _post(self, text: str) -> bool:
        if self.can_post:
            self.posts.append(text)
        return self.can_post

    def evenings(self, days: Sequence[date] = tuple(FEBRUARY)) -> None:
        """날마다 저녁에 한 번."""
        for day in days:
            if self.settler.due(day):
                self.settler.run(day)

    @property
    def settles(self) -> int:
        """굳히기를 부른 수."""
        return sum(args[1] == "settle" for args in self.calls)


def test_the_last_month_is_settled_once_after_the_first_trading_day(tmp_path: Path) -> None:
    """첫 거래일에는 부르지 않고 그 뒤 거래일에 한 번 불러 굳히고 알린다. 굳힌 뒤에는 다시 부르지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#1313-지난달의-묶음-굳히기켤-때만
    """
    bench = Bench(tmp_path)
    assert not bench.settler.due(FEBRUARY[0])
    bench.evenings()
    assert bench.calls == [("bundle", "settle", "--month", MONTH), ("bundle", "status", "--month", MONTH)]
    assert len(bench.posts) == 1 and bench.posts[0].startswith(f"[매매] {MONTH} 모의 한 달: 결과를 굳혔다. 조건을 모두")
    record = json.loads(bench.settler.path(MONTH).read_text())
    assert record == {"month": MONTH, "status": "done", "attempts": 1, "last_day": "2027-02-02", "told": ["settled"]}


@pytest.mark.parametrize("settle", [SETTLED, NOT_KNOWN, DECIDE, CommandResult(None, "", ""), CommandResult(2, "", "error: x")])
@pytest.mark.parametrize("why", ["no_full_history", "policy", "no_bundle"])
def test_an_account_without_a_counted_month_hears_nothing(tmp_path: Path, settle: CommandResult, why: str) -> None:
    """세는 달이 없으면 굳히든 못 굳히든 끝까지 아무것도 보내지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#1313-지난달의-묶음-굳히기켤-때만
    """
    bench = Bench(tmp_path, is_counted=why != "no_full_history")
    bench.settle = settle
    bench.status = _report("not_met", policy_allowed=why != "policy", net_return=None, command="run")
    if why == "no_bundle":
        bench.status["bundle"] = None
    bench.evenings()
    assert bench.posts == [] and bench.settles == (1 if settle is SETTLED else bundle_settle.SETTLE_ATTEMPTS)


@pytest.mark.parametrize(
    ("report", "said"),
    [
        (_report("to_review", fills_reviewed=None), f"bundle reviewed --month {MONTH}"),
        (_report("not_met", days=False, qualified=False), "자격, 매매한 날. 빨라도 2027-02부터 새로 센다."),
        (_report("closed", "lost", net_return=False, not_closed=False), "순수익이 크지 않아 이 묶음은 닫혔다"),
        (_report("closed", not_closed=False), "닫힌 묶음이라"),
        (_report("unknown", not_closed=None), "모르는 조건이 있다: 닫히지 않은 묶음."),
        (_report(command="python -m x --data-dir /data"), "순수익은 셈하지 않았다(이 결과에는 들지 않음)"),
        ("not json", f"bundle status --month {MONTH}"),
    ],
)
def test_the_settled_result_is_told_without_returns_or_paths(tmp_path: Path, report: dict | str, said: str) -> None:
    """결과마다의 글이다. 수익 수치, 폴더의 자리, 돌릴 명령의 온 글은 싣지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#1313-지난달의-묶음-굳히기켤-때만
    """
    bench = Bench(tmp_path)
    bench.status = report
    bench.evenings()
    assert len(bench.posts) == 1 and said in bench.posts[0]
    for word in ("0.12", "0.56", "/research", "/data", "/x", "%"):
        assert word not in bench.posts[0]


def test_a_comparison_to_run_is_told_once_and_the_month_is_settled_after_it(tmp_path: Path) -> None:
    """견줌에 돌릴 명령이 있으면 한 번만 알리고, 답이 생긴 뒤의 저녁에 굳힌다. 명령의 온 글은 싣지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#1313-지난달의-묶음-굳히기켤-때만
    """
    bench = Bench(tmp_path)
    bench.settle = NOT_KNOWN
    bench.status = _report("unknown", None, "python -m roboframework.experiments compare-returns --first /a", net_return=None)
    bench.evenings(FEBRUARY[:4])
    assert len(bench.posts) == 1 and f"bundle status --month {MONTH}" in bench.posts[0]
    assert "compare-returns" not in bench.posts[0] and "/a" not in bench.posts[0]
    bench.settle, bench.status = SETTLED, _report()
    bench.evenings()
    assert len(bench.posts) == 2 and "조건을 모두 지켰다" in bench.posts[1] and bench.settles == 4


@pytest.mark.parametrize("settle", [NOT_KNOWN, DECIDE, CommandResult(None, "", ""), CommandResult(2, "", "error: /secret")])
def test_it_gives_up_after_ten_evenings_and_says_so(tmp_path: Path, settle: CommandResult) -> None:
    """끝내 굳히지 못하면 열 번째에 그친다고 알리고 더 부르지 않는다. 사람이 정할 달은 그 앞에 한 번 알린다.

    @doc: knowledge/semantic/design/Deploy.md#1313-지난달의-묶음-굳히기켤-때만
    """
    bench = Bench(tmp_path)
    bench.settle, bench.status = settle, _report("unknown", None, qualified=None)
    bench.evenings()
    assert bench.settles == bundle_settle.SETTLE_ATTEMPTS == 10
    assert len(bench.posts) == (2 if settle is DECIDE else 1)
    assert "10번 보았지만" in bench.posts[-1] and "모르는 조건: 자격." in bench.posts[-1]
    if settle is DECIDE:
        assert "bundle close" in bench.posts[0] and "--never-qualified --reason" in bench.posts[0]
    assert not any("/secret" in text for text in bench.posts)


def test_a_stopped_service_and_an_unsent_notice_are_tried_again(tmp_path: Path) -> None:
    """멈춤 신호에 끊긴 저녁은 세지 않고 다음 거래일에 다시 부른다. 알리지 못했을 때도 그렇다. 쓸 수 없으면 부르지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#1313-지난달의-묶음-굳히기켤-때만
    """
    bench = Bench(tmp_path)
    bench.settle = CommandResult(None, "", "")
    bench.stop.set()
    bench.evenings(FEBRUARY[1:2])
    assert bench.settler.read(MONTH).attempts == 0
    assert not bench.settler.due(FEBRUARY[1]) and bench.settler.due(FEBRUARY[2])
    bench.stop.clear()
    bench.settle, bench.can_post = SETTLED, False
    bench.evenings(FEBRUARY[2:3])
    assert bench.settler.read(MONTH).attempts == 1 and bench.settler.due(FEBRUARY[3])
    bench.can_post = True
    folder = bench.settler.path(MONTH).parent
    folder.chmod(0o500)
    calls = len(bench.calls)
    try:
        bench.evenings(FEBRUARY[3:4])
        assert len(bench.calls) == calls
    finally:
        folder.chmod(0o700)
    bench.settler.path(MONTH).write_text("{broken")
    bench.evenings(FEBRUARY[4:])
    assert len(bench.posts) == 1


@pytest.mark.parametrize("where", ["command", "after"])
def test_failures_are_counted_and_no_notice_repeats(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, where: str
) -> None:
    """명령을 부르다 난 예외도, 그 밖의 예외도 한 번으로 센다. 부른 뒤의 기록을 끝내 쓰지 못해도 같은 글은 한 번만 간다.

    @doc: knowledge/semantic/design/Deploy.md#1313-지난달의-묶음-굳히기켤-때만
    """
    bench = Bench(tmp_path)

    def fails(*_: object) -> CommandResult:
        raise RuntimeError("cannot start")

    if where == "command":
        bench.settler._run_module = fails
        bench.evenings()
        assert len(bench.posts) == 1 and "10번 보았지만" in bench.posts[0]
    else:
        monkeypatch.setattr(BundleSettler, "_settle", fails)
        for day in FEBRUARY:
            with contextlib.suppress(RuntimeError):
                bench.evenings([day])
        assert bench.posts == []
    assert bench.settler.read(MONTH).attempts == 10 and not bench.settler.due(FEBRUARY[-1])

    # 부르기 앞의 기록만 써지고 부른 뒤의 것은 늘 실패한다.
    other = Bench(_made(tmp_path / "other"))
    monkeypatch.undo()
    write = BundleSettler._write
    monkeypatch.setattr(BundleSettler, "_write", lambda self, record: record.attempts == 0 and write(self, record))
    other.evenings()
    assert other.settles == len(FEBRUARY) - 1 and len(other.posts) == 1


def test_the_real_command_settles_a_month_without_targets(tmp_path: Path) -> None:
    """진짜 `bundle settle`을 가짜 모의 계좌 폴더에 부르면 한 줄이 굳고, 세는 달이 없으므로 알리지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#1313-지난달의-묶음-굳히기켤-때만
    """
    bench = Bench(tmp_path, is_counted=False)
    # 받아들이기는 1월 첫 거래일에 했고 매매는 하지 않았다(채우지 못한 달).
    adopted = {"type": "adopted", "at": "2027-01-04T08:00:00+09:00", "snapshot": {"mode": "paper"}}
    (tmp_path / "journal.jsonl").write_text(json.dumps(adopted) + "\n")
    (bench.targets / "2027-01-04.json").unlink()
    env = {"ROBOFRAMEWORK_TRADING_DIR": str(tmp_path), "ROBOFRAMEWORK_MARKET_HOLIDAYS": str(tmp_path / "holidays.json")}
    now = kst(FEBRUARY[0], 18, 10)

    def run(module: str, args: Sequence[str], timeout: float, interruptible: bool) -> CommandResult:
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = main(args, environ=env, clock=lambda: now)
        return CommandResult(code, out.getvalue(), err.getvalue())

    # 첫 거래일 저녁에는 명령이 거절한다. 그래서 그 뒤의 거래일부터 부른다.
    refused = run("", ["bundle", "settle", "--month", MONTH], 1, True)
    assert refused.code == 1 and "can be settled after 2027-02-01" in refused.stderr
    now += timedelta(days=1)
    bench.settler._run_module = run
    bench.evenings()
    marks = [json.loads(line) for line in (tmp_path / "bundle_month.jsonl").read_text().splitlines()]
    assert [(item["type"], item["month"], item["outcome"]) for item in marks] == [("settled", MONTH, "not_lost")]
    assert bench.posts == [] and bench.settler.read(MONTH).status == "done"


EXPERIMENT, SECOND, POLICY = "a" * 64, "b" * 64, "c" * 64


def _policy_test(folder: Path, test_id: str) -> Path:
    """명령이 읽을 수 있는, 지나지 못한 두 구간 시험의 결과."""
    file = folder / "research" / "policy_tests" / test_id[:12] / "policy_test.json"
    file.parent.mkdir(parents=True)
    failed = {"passed": False}
    file.write_text(json.dumps({"id": test_id, "early": failed, "late": failed, "seed_count": 3, "rounds": {"chosen": 1},
                                "finished_at": "2026-11-03T00:00:00+00:00", **failed}))
    return file


def _paper_month(folder: Path, *, rule: str, has_policy_test: bool) -> dict[str, str]:
    """모든 날로 배운 목표로 1월을 모두 매매한 모의 계좌와, 그 목표를 낼 때 있었을 기록들. 명령에 줄 변수를 돌려준다."""
    account = folder / "account"
    (account / "service" / "days").mkdir(parents=True)
    (account / "service" / "targets").mkdir()
    lines: list[dict] = [{"type": "adopted", "at": "2027-01-04T08:00:00+09:00", "snapshot": {"mode": "paper"}}]
    for day in (date(2027, 1, 4) + timedelta(days=n) for n in range(28)):
        if day.weekday() > 4 or day.month != 1:
            continue
        allocation = {"rule": rule, "trial": 7, "fingerprint": None, "weights": {"a": "1"}}
        file = {"day": str(day), "attempt": 90, "experiment_id": EXPERIMENT, "chosen_by": "user",
                "allocation": allocation, "full_history": {"used": "full"}}
        text = json.dumps(file)
        (account / "service" / "targets" / f"{day}.json").write_text(text)
        state = {"day": str(day), "targets": {"status": "done", "sha256": hashlib.sha256(text.encode()).hexdigest()},
                 "approval": None, "order": {"status": "done", "exit_code": 0}}
        (account / "service" / "days" / f"{day}.json").write_text(json.dumps(state))
        run = {"at": f"{day}T09:01:00+09:00", "run": f"{day}-daily"}
        lines += [{"type": "run_started", "day": str(day), **run},
                  {"type": "run_finished", "status": "done", "placed": 0, **run}]
    (account / "journal.jsonl").write_text("".join(json.dumps(line) + "\n" for line in lines))
    (folder / "holidays.json").write_text(json.dumps(HOLIDAYS))

    for name, number in (("attempts", 90), ("allocations", 7)):
        (folder / "research" / name / f"{number:06d}").mkdir(parents=True)
        (folder / "research" / name / f"{number:06d}" / "proposal.json").write_text("{}")
    at = datetime(2026, 11, 2, tzinfo=UTC)
    started = {"settings_id": "s", "criteria_version": 1, "model_sha256": "d" * 64, "early_data": None,
               "delisted_sha256": None, "started_at": at}
    ConfirmationLedger(folder / "first").begin(ConfirmationAttempt(candidate_id=EXPERIMENT, **started))
    ConfirmationLedger(folder / "second", record=PortfolioConfirmationAttempt).begin(PortfolioConfirmationAttempt(
        candidate_id=SECOND, portfolio={"kind": "confirmation", "name": "a", "predictions": EXPERIMENT}, **started))
    split = HoldoutSplit(open_start=date(2020, 1, 2), open_end=date(2025, 12, 1), holdout_start=date(2026, 1, 2),
                         holdout_end=date(2026, 6, 30), gap_days=20)
    locked = {EXPERIMENT: "prediction", SECOND: "portfolio"}
    if has_policy_test:
        locked[POLICY] = bundle_settle.POLICY_MODEL_NAME
        _policy_test(folder, POLICY)
    else:
        (folder / "research" / "policy_tests").mkdir()
    for candidate, name in locked.items():
        HoldoutLedger(folder / "locked", limit=9).begin(HoldoutAttempt(
            experiment_id=candidate, model_name=name, model_version="1", split=split, started_at=at))
    return {
        "ROBOFRAMEWORK_TRADING_DIR": str(account), "ROBOFRAMEWORK_MARKET_HOLIDAYS": str(folder / "holidays.json"),
        "ROBOFRAMEWORK_JOURNAL_DIR": str(folder / "research" / "attempts"),
        "ROBOFRAMEWORK_CONFIRMATION_DIR": str(folder / "first"),
        "ROBOFRAMEWORK_PORTFOLIO_CONFIRMATION_DIR": str(folder / "second"),
        "ROBOFRAMEWORK_HOLDOUT_DIR": str(folder / "locked"),
    }


@pytest.mark.parametrize(
    ("emptied", "said"),
    [(None, None), ("research/attempts", "시도 기록"), ("research/allocations", "운용 시도"), ("first", "1층 확인 장부"),
     ("second", "2층 확인 장부"), ("locked", "홀드아웃 장부"), ("research/policy_tests", "두 구간 시험")],
)
def test_the_real_command_does_not_settle_while_a_record_folder_is_empty(
    tmp_path: Path, emptied: str | None, said: str | None
) -> None:
    """있어야 할 폴더 하나가 빈 자리이면 진짜 명령으로도 한 줄도 굳지 않고 한 번 알린다. 되돌리면 다음 저녁에 굳는다.

    지키지 않으면 명령은 빈 폴더로도 굳힌다(아래에서 바로 불러 본다).

    @doc: knowledge/semantic/design/Deploy.md#1313-지난달의-묶음-굳히기켤-때만
    """
    env = _paper_month(tmp_path, rule="grpo", has_policy_test=True)
    account = Path(env["ROBOFRAMEWORK_TRADING_DIR"])
    evening = FEBRUARY[1]

    def run(module: str, args: Sequence[str], timeout: float, interruptible: bool, given: dict | None = None) -> CommandResult:
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = main(args, environ=given or env, clock=lambda: kst(evening, 18, 10))
        return CommandResult(code, out.getvalue(), err.getvalue())

    posts: list[str] = []
    settler = BundleSettler(account, MarketCalendar(tmp_path / "holidays.json"), run, lambda text: posts.append(text) or True,
                            threading.Event(), RecordFolders.from_env(env))  # fmt: skip
    marks = account / "bundle_month.jsonl"
    if emptied is not None:
        folder = tmp_path / emptied
        folder.rename(tmp_path / "aside")
        folder.mkdir()
        copy = tmp_path / "copy"
        shutil.copytree(account, copy)
        assert run("", ["bundle", "settle", "--month", MONTH], 1, True, {**env, "ROBOFRAMEWORK_TRADING_DIR": str(copy)}).code == 0
        for evening in FEBRUARY[1:4]:
            settler.run(evening)
        assert not marks.exists() and len(posts) == 1 and f"굳히지 않았다: {said}." in posts[0]
        folder.rmdir()
        (tmp_path / "aside").rename(folder)
        posts.clear()
    evening = FEBRUARY[4]
    settler.run(evening)
    assert len(marks.read_text().splitlines()) == 1 and settler.read(MONTH).status == "done"
    assert len(posts) == 1 and "조건을 채우지 못했다: 자격." in posts[0]


def test_what_was_never_done_does_not_block(tmp_path: Path) -> None:
    """2층의 확인이나 정책 시험을 한 적이 없으면 그 폴더가 비어 있는 것이 맞으므로 막지 않는다. 세는 달이 아니면 장부를 보지 않는다.

    정답의 판이 오른 뒤의 후보 이름도 그 실험의 기록으로 본다.

    @doc: knowledge/semantic/design/Deploy.md#1313-지난달의-묶음-굳히기켤-때만
    """
    env = _paper_month(tmp_path, rule="grpo", has_policy_test=False)
    folders = RecordFolders.from_env(env)
    bench = Bench(_made(tmp_path / "bench"))
    settler = BundleSettler(Path(env["ROBOFRAMEWORK_TRADING_DIR"]), bench.settler._calendar, bench._run, bench._post,
                            bench.stop, folders)  # fmt: skip
    files = settler._full_history_targets(MONTH)
    assert files and settler._missing_records(files) == ""
    (tmp_path / "second" / f"{SECOND}.json").unlink()
    assert settler._missing_records(files) == "2층 확인 장부"
    next((tmp_path / "locked").glob(f"*/{SECOND}.json")).unlink()
    assert settler._missing_records(files) == ""
    renamed = hashlib.sha256(f"answer-v2\n{EXPERIMENT}".encode()).hexdigest()
    for path in (tmp_path / "first" / f"{EXPERIMENT}.json", next((tmp_path / "locked").glob("*/a*.json"))):
        path.rename(path.with_name(f"{renamed}.json"))
    assert settler._missing_records(files) == ""
    (tmp_path / "first" / f"{renamed}.json").rename(tmp_path / "first" / f"{'e' * 64}.json")
    assert settler._missing_records(files) == "1층 확인 장부"
    assert settler._missing_records([]) == ""
    assert BundleSettler(tmp_path, bench.settler._calendar, bench._run, bench._post, bench.stop)._missing_records(files) == ""


def test_every_policy_test_needs_its_result_and_every_record_a_name(tmp_path: Path) -> None:
    """정책 시험이 둘이면 둘 다 결과 파일이 있어야 한다. 예외로 끝난 시험은 결과가 없는 것이 맞다. 이름을 읽지 못한 잠근
    시험은 2층이 아니라 홀드아웃 장부로 알린다.

    @doc: knowledge/semantic/design/Deploy.md#1313-지난달의-묶음-굳히기켤-때만
    """
    env = _paper_month(tmp_path, rule="grpo", has_policy_test=True)
    calendar = MarketCalendar(tmp_path / "holidays.json")
    settler = BundleSettler(Path(env["ROBOFRAMEWORK_TRADING_DIR"]), calendar, lambda *_: CommandResult(0, "", ""),
                            lambda _: True, threading.Event(), RecordFolders.from_env(env))  # fmt: skip
    files = settler._full_history_targets(MONTH)
    assert settler._missing_records(files) == ""
    record = next((tmp_path / "locked").glob(f"*/{POLICY}.json"))
    second = record.with_name(f"{'d' * 64}.json")
    second.write_text(record.read_text())
    assert settler._missing_records(files) == "두 구간 시험"
    result = _policy_test(tmp_path, "d" * 64)
    assert settler._missing_records(files) == ""
    result.unlink()  # 폴더만 남음
    assert settler._missing_records(files) == "두 구간 시험"
    second.write_text(json.dumps({**json.loads(record.read_text()), "error": "MemoryError"}))
    assert settler._missing_records(files) == ""
    for broken in (b"{", b"\xff", b"[]", b"{}", b'{"model_name": null}'):
        second.write_bytes(broken)
        assert settler._missing_records(files) == "홀드아웃 장부"


def test_the_name_of_a_policy_test_is_the_one_the_experiments_write() -> None:
    """매매 서비스가 따로 적어 둔 정책 시험의 이름이 실험 쪽과 같다. 폴더의 변수도 명령의 것과 같다.

    @doc: knowledge/semantic/design/Deploy.md#1313-지난달의-묶음-굳히기켤-때만
    """
    from roboframework.experiments.policy_test import POLICY_MODEL_NAME, TEST_FILE
    from roboframework.trading import bundle_sources

    assert (bundle_settle.POLICY_MODEL_NAME, bundle_settle.POLICY_TEST_FILE) == (POLICY_MODEL_NAME, TEST_FILE)
    names = (bundle_sources._JOURNAL, bundle_sources._ALLOCATIONS, *bundle_sources._LEDGERS.values())
    found = RecordFolders.from_env({name: f"/{name}" for name in names})
    assert None not in (found.attempts, found.trials, found.first, found.second, found.locked, found.policy_tests)


def _loop(world: World, **changes: object) -> TradingLoop:
    given = {"background": lambda work: work(), **changes}
    return TradingLoop(
        replace(world.settings, bundle_settle=True), world.commands, world.stop, clock=lambda: world.now, **given
    )


def _evening(world: World, monkeypatch: pytest.MonkeyPatch, ran: list[date], fails: bool = False) -> list[datetime]:
    """2027-01-07의 하루를 돌리며 굳히기를 부른 시각을 모은다. 첫 거래일은 01-04다."""
    at: list[datetime] = []

    def run(settler: BundleSettler, day: date) -> None:
        ran.append(day)
        at.append(world.now)
        if fails:
            raise RuntimeError("boom")

    monkeypatch.setattr(BundleSettler, "run", run)
    day = date(2027, 1, 7)
    for hour, minute in ((7, 30), (8, 0), (9, 1), (15, 59), (16, 0), (18, 9), (18, 10), (18, 40), (21, 0), (22, 1)):
        world.at(kst(day, hour, minute))
    return at


@pytest.mark.parametrize("fails", [False, True])
def test_the_loop_settles_in_the_evening_after_the_after_close_step(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fails: bool
) -> None:
    """매매 고리는 18:10 뒤에 하루 한 번 맡긴다. 실패해도 고리가 멈추지 않고, 부른 명령의 차례는 끈 날과 같다.

    @doc: knowledge/semantic/design/Deploy.md#1313-지난달의-묶음-굳히기켤-때만
    """
    ran: list[date] = []
    off = World(_made(tmp_path / "off"), approval_days=0)
    assert _evening(off, monkeypatch, ran) == [] and ran == []
    on = World(_made(tmp_path / "on"), approval_days=0)
    on.loop = _loop(on)
    assert _evening(on, monkeypatch, ran, fails) == [kst(date(2027, 1, 7), 18, 10)]

    def shown(world: World, folder: Path) -> str:
        return repr(world.commands.calls).replace(str(folder), "") + repr(world.texts()).replace(str(folder), "")

    assert shown(on, tmp_path / "on") == shown(off, tmp_path / "off")


def test_the_loop_waits_for_the_after_close_step_and_does_not_block(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """체결 적기가 끝나지 않았으면 기다리고 22:00 뒤에는 맡긴다. 앞에 맡긴 것이 도는 동안에도 고리는 돌고 또 맡기지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#1313-지난달의-묶음-굳히기켤-때만
    """
    works: list = []
    world = World(tmp_path, approval_days=0)
    world.loop = _loop(world, background=works.append)
    world.commands.fills = [CommandResult(1, "", "stopped: down\n")]
    monkeypatch.setattr(BundleSettler, "run", lambda *_: None)
    day = date(2027, 1, 7)
    world.at(kst(day, 18, 10))
    world.at(kst(day, 18, 20))
    assert works == []
    world.at(kst(day, 22, 0))
    world.at(kst(day, 22, 1))
    assert len(works) == 1
    # 끝나지 않은 채 다음 날이 와도 매매는 그대로 한다.
    orders = len([args for _, args in world.commands.calls if args[0] == "run" and "--dry-run" not in args])
    for moment in (kst(date(2027, 1, 8), 7, 30), kst(date(2027, 1, 8), 8), kst(date(2027, 1, 8), 9, 1)):
        world.at(moment)
    world.at(kst(date(2027, 1, 8), 22, 0))
    after = len([args for _, args in world.commands.calls if args[0] == "run" and "--dry-run" not in args])
    assert after == orders + 1 and len(works) == 1


def test_it_is_off_unless_the_variable_is_on() -> None:
    """처음 값은 꺼짐이고 모르는 값은 설정 오류다. 꺼져 있으면 모듈을 가져오지도 않는다.

    @doc: knowledge/semantic/design/Deploy.md#131-설정
    """
    name = bundle_settle.BUNDLE_SETTLE_ENV
    assert [settle_enabled({name: value}) for value in ("", "off", "on", " ON ")] == [False, False, True, True]
    assert not settle_enabled({})
    with pytest.raises(ValueError, match=name):
        settle_enabled({name: "yes"})
    code = "import sys, roboframework.services.trading; print('roboframework.services.bundle_settle' in sys.modules)"
    found = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True, timeout=60)
    assert found.stdout.strip() == "False"


def test_the_overlay_turns_it_on_for_the_trading_container_only() -> None:
    """켜는 변수는 덧붙임 구성 하나에만 있고, 그 구성은 매매 컨테이너에 모두 읽기 전용으로 붙인다.

    @doc: knowledge/semantic/design/Deploy.md#1313-지난달의-묶음-굳히기켤-때만
    """
    deploy = Path(__file__).parents[4] / "deploy"
    files = {path.name: path.read_text(encoding="utf-8") for path in deploy.glob("*.yaml")}
    assert [name for name, text in files.items() if bundle_settle.BUNDLE_SETTLE_ENV in text] == ["compose.trading.bundle.yaml"]
    text = files["compose.trading.bundle.yaml"]
    assert [line for line in text.splitlines() if line.startswith("  ") and not line.startswith("   ")] == ["  trading:"]
    assert text.count("type: bind") == text.count("read_only: true") == text.count("create_host_path: false") == 8


def test_the_live_ledger_overlay_is_the_only_one_with_live_folders() -> None:
    """모의의 매매 컨테이너에 실전의 폴더를 넘기는 구성은 덧붙임 구성 하나뿐이고(봇과 실전의 것은 다른 시험이 봄), 매매 컨테이너에 셋만 읽기 전용으로 붙인다. 허가와 계좌와 키는 없다.

    @doc: knowledge/semantic/design/Deploy.md#13131-실전-장부-붙이기켤-때만
    """
    deploy = Path(__file__).parents[4] / "deploy"
    files = {path.name: path.read_text(encoding="utf-8") for path in deploy.glob("*.yaml")}
    assert {name for name, text in files.items() if "ROBOFRAMEWORK_LIVE_" in text} == {
        "compose.trading.live-ledger.yaml", "compose.trading.live-telegram.yaml", "compose.trading-live.yaml"}
    text = files["compose.trading.live-ledger.yaml"]
    assert [line for line in text.splitlines() if line.startswith("  ") and not line.startswith("   ")] == ["  trading:"]
    assert text.count("type: bind") == text.count("read_only: true") == text.count("create_host_path: false") == 3
    assert set(re.findall(r"ROBOFRAMEWORK_[A-Z_]+", text)) == {
        "ROBOFRAMEWORK_LIVE_LEDGER_DIR", "ROBOFRAMEWORK_LIVE_TARGETS_DIR", "ROBOFRAMEWORK_LIVE_POLICY_POINTER"}


def _made(folder: Path) -> Path:
    folder.mkdir()
    return folder
