"""그날의 목표 비중: 시도 고르기, 결정하는 날, 파일, 다시 부르기, 명령과 종료 코드.

@doc: knowledge/semantic/design/Experiments.md#8-테스트
"""

import dataclasses
import functools
import json
import os
import shutil
from collections.abc import Callable
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from pathlib import Path

import pytest

from roboframework.backtest import DailyMarketData, DailyQuote, ResearchSettings
from roboframework.experiments import (
    AllocationSetting,
    Combination,
    ExperimentJournal,
    PortfolioChoice,
    Proposal,
    targets,
)
from roboframework.experiments.cli import _stored_quotes, main
from roboframework.experiments.targets import (
    RefusalReason,
    TargetsBook,
    TargetsRefused,
    _run_process,
    check_adjusted_coverage,
    choose_attempt,
    find_close_day,
    make_daily_targets,
)
from roboframework.experiments.trading_days import MarketHolidays
from roboframework.features import PartChoice
from roboframework.market import AssetClass, Bar, BarInterval, Instrument, Market
from roboframework.models import experiment_to_json
from roboframework.storage import (
    AdjustedDailyBarStore,
    IndexCloseStore,
    RawDailyBarStore,
)

LAST = date(2024, 1, 2) + timedelta(days=279)
DAY = date(2024, 9, 2)
STARTED = datetime(2024, 8, 15, 3, tzinfo=UTC)


def _add(
    journal: ExperimentJournal,
    settings: ResearchSettings,
    experiment: object,
    score: float | None,
    started_at: datetime = STARTED,
) -> int:
    number = journal.begin(
        Proposal(experiment=experiment, reason="test", proposed_by="test"), settings, started_at
    )
    if score is None:
        journal.finish(number, finished_at=started_at, seconds=1.0, error="ValueError: x")
    else:
        journal.finish(
            number,
            finished_at=started_at,
            seconds=1.0,
            result={"comparison": {"adjusted_sharpe": score}, "folds": []},
        )
    return number


def _days(start: date, end: date) -> list[date]:
    return [start + timedelta(days=offset) for offset in range((end - start).days + 1)]


class _EveryDay:
    """시험 시세처럼 날마다 장이 열리는 달력."""

    def previous_trading_day(self, day: date) -> date:
        return day - timedelta(days=1)


class TestChooseAttempt:
    """choose_attempt: 순위 1위, 고른 번호, 앞 분기, 쓸 수 없는 시도.

    @doc: knowledge/semantic/design/Experiments.md#56-그날의-목표-비중
    """

    def test_the_top_of_the_ranking_or_the_chosen_number(
        self, tmp_path: Path, settings: ResearchSettings, experiment: Callable
    ) -> None:
        journal = ExperimentJournal(tmp_path / "journal")
        low = _add(journal, settings, experiment(training_days=31), 0.1)
        high = _add(journal, settings, experiment(training_days=32), 0.5)
        _add(journal, settings, experiment(training_days=33), None)
        top = choose_attempt(journal, settings, DAY)
        assert (top.attempt.number, top.chosen_by, top.ranking_quarter) == (high, "ranking", "2024Q3")
        assert top.experiment.training_days == 32
        picked = choose_attempt(journal, settings, DAY, low)
        assert (picked.attempt.number, picked.chosen_by, picked.ranking_quarter) == (low, "user", None)
        # 다음 분기에 아직 돈 시도가 없으면 앞 분기의 순위를 쓴다.
        later = choose_attempt(journal, settings, date(2024, 10, 2))
        assert (later.attempt.number, later.ranking_quarter) == (high, "2024Q3")

    def test_unusable_attempts_are_refused(
        self, tmp_path: Path, settings: ResearchSettings, experiment: Callable
    ) -> None:
        journal = ExperimentJournal(tmp_path / "journal")
        with pytest.raises(TargetsRefused) as empty:
            choose_attempt(journal, settings, DAY)
        assert empty.value.reason is RefusalReason.NO_ATTEMPT
        first = experiment(training_days=31)
        second = experiment(training_days=32)
        one = _add(journal, settings, first, 0.1)
        two = _add(journal, settings, second, 0.2)
        failed = _add(journal, settings, experiment(training_days=34), None)
        other = dataclasses.replace(settings, holding_count=4)
        foreign = _add(journal, other, experiment(training_days=35), 0.9)
        combined = _add(journal, settings, Combination(members={one: first.id, two: second.id}), 0.7)
        # 매매할 수 없는 예측 대상은 성공해도 비교 기간의 값이 없다.
        untradable = journal.begin(
            Proposal(
                experiment=experiment(
                    target=PartChoice("forward_excess_return", {"horizon_days": 5}),
                    architecture=PartChoice("rank_linear", {}),
                ),
                reason="test",
                proposed_by="test",
            ),
            settings,
            STARTED,
        )
        journal.finish(
            untradable, finished_at=STARTED, seconds=1.0, result={"comparison": None, "folds": []}
        )
        cases = {
            999: RefusalReason.NO_ATTEMPT,
            failed: RefusalReason.NO_ATTEMPT,
            foreign: RefusalReason.NO_ATTEMPT,
            combined: RefusalReason.CANNOT_RERUN,
            untradable: RefusalReason.CANNOT_RERUN,
        }
        for number, reason in cases.items():
            with pytest.raises(TargetsRefused) as refused:
                choose_attempt(journal, settings, DAY, number)
            assert refused.value.reason is reason
        # 순위 1위가 합친 시도면 다시 돌릴 수 없다.
        with pytest.raises(TargetsRefused) as top:
            choose_attempt(journal, settings, DAY)
        assert top.value.reason is RefusalReason.CANNOT_RERUN


class TestFindCloseDay:
    """find_close_day: KOSPI 종가의 마지막 날, 고른 날, 갱신되지 않은 시세와 달력.

    @doc: knowledge/semantic/design/Experiments.md#56-그날의-목표-비중
    """

    def test_close_days(self) -> None:
        friday, monday = date(2026, 3, 6), date(2026, 3, 9)
        index = [date(2026, 3, 5), friday, monday]
        week = MarketHolidays({2026: frozenset()})
        assert find_close_day(monday, index, [date(2026, 3, 5), friday], calendar=week) == friday
        assert find_close_day(date(2026, 3, 10), index, [friday, monday], calendar=week) == monday
        assert find_close_day(date(2026, 3, 10), index, [date(2026, 3, 5), friday], close=friday) == friday
        with pytest.raises(TargetsRefused) as quotes:
            find_close_day(date(2026, 3, 10), index, [date(2026, 3, 5), friday], calendar=week)
        assert quotes.value.reason is RefusalReason.STALE_QUOTES
        with pytest.raises(TargetsRefused) as calendar:
            find_close_day(date(2026, 3, 20), index, index, calendar=week)
        assert calendar.value.reason is RefusalReason.STALE_CALENDAR
        for close in (date(2026, 3, 7), monday):
            with pytest.raises(ValueError):
                find_close_day(monday, index, index, close=close)


class TestMakeDailyTargets:
    """make_daily_targets: 새 프로세스에서 만든 파일, 다시 부르기, 거부.

    @doc: knowledge/semantic/design/Experiments.md#56-그날의-목표-비중
    """

    def test_targets_are_written_once_and_read_again(
        self, tmp_path: Path, data_dir: Path, settings: ResearchSettings, experiment: Callable
    ) -> None:
        journal = ExperimentJournal(tmp_path / "journal")
        number = _add(journal, settings, experiment(), 0.3)
        book = TargetsBook(tmp_path / "targets")
        clock = iter([datetime(2024, 9, 1, 23, tzinfo=UTC), datetime(2024, 9, 2, 1, tzinfo=UTC)])
        arguments = {
            "journal": journal,
            "settings": settings,
            "book": book,
            "day": DAY,
            "load_data": functools.partial(_stored_quotes, data_dir),
            "index_days": lambda day: _days(date(2024, 8, 1), date(2024, 9, 1)),
            "clock": lambda: next(clock),
            "calendar": _EveryDay(),
        }
        document = make_daily_targets(**arguments)
        assert (document["day"], document["close_day"], document["attempt"]) == (
            "2024-09-02",
            "2024-09-01",
            number,
        )
        assert document["settings_id"] == settings.id
        assert document["created_at"] == "2024-09-01T23:00:00+00:00"
        weights = [Decimal(item["weight"]) for item in document["target"]["weights"]]
        assert sum(weights) + Decimal(document["target"]["cash"]) == 1
        assert 0 < len(weights) and sum(weights) <= 1
        # 5일 예측, 몫 둘(at_least(5, 2) = 5몫)이 하루씩 다른 날에 고른다.
        tranches = document["tranches"]
        assert [item["choice_day"] for item in tranches] == [
            day.isoformat() for day in _days(date(2024, 8, 28), date(2024, 9, 1))
        ]
        assert [item["chooses_today"] for item in tranches] == [False] * 4 + [True]
        assert sorted(document["predictions"]["days"]) == [item["choice_day"] for item in tranches]
        assert json.loads(book.path(DAY).read_text(encoding="utf-8")) == document
        assert "account" not in document
        # 같은 날 다시 부르면 다시 학습하지 않고 같은 파일을 준다.
        again = make_daily_targets(**(arguments | {"load_data": functools.partial(os._exit, 9)}))
        assert again == document
        assert make_daily_targets(**(arguments | {"number": number})) == document
        for change in (
            {"number": number + 1},
            {"close": date(2024, 8, 30)},
            {"settings": dataclasses.replace(settings, holding_count=4)},
        ):
            with pytest.raises(ValueError, match="move"):
                make_daily_targets(**(arguments | change))
        # 칸이 없는 파일은 모의의 것이다. 실전의 이름은 실전의 길만 쓰고, 파일은 그대로다.
        assert make_daily_targets(**(arguments | {"account": "paper"})) == document
        with pytest.raises(ValueError, match="only from its own pointer"):
            make_daily_targets(**(arguments | {"account": "live"}))
        assert json.loads(book.path(DAY).read_text(encoding="utf-8")) == document
        assert journal.count() == 1

    def test_held_predictions_preserve_the_goal_and_report_missing_names(
        self, tmp_path: Path, data_dir: Path, settings: ResearchSettings, experiment: Callable
    ) -> None:
        """보유 예측에서는 빠진 보유도 보이고, 기존 주문 목표와 승인용 파일은 그대로다.

        @doc: knowledge/semantic/design/Experiments.md#567-모의-보유-종목의-추가-예측
        """
        journal = ExperimentJournal(tmp_path / "journal")
        _add(journal, settings, experiment(), 0.3)
        base_book = TargetsBook(tmp_path / "base")
        book = TargetsBook(tmp_path / "with-holdings")
        source = tmp_path / "paper_holdings.json"
        at = "2024-09-01T16:07:00+09:00"
        arguments = dict(
            journal=journal, settings=settings, day=DAY,
            load_data=functools.partial(_stored_quotes, data_dir),
            index_days=lambda day: _days(date(2024, 8, 1), date(2024, 9, 1)),
            clock=lambda: datetime(2024, 9, 1, 23, tzinfo=UTC), calendar=_EveryDay(),
        )
        base = make_daily_targets(**arguments, book=base_book)
        scored = base["predictions"]["days"]["2024-09-01"][0]["symbol"]
        source.write_text(json.dumps({"version": 1, "account": "paper", "as_of": at, "stocks": [scored, "999999"]}))
        document = make_daily_targets(**arguments, book=book, paper_holdings_file=source)
        held = document["held_predictions"]
        assert (held["status"], held["close_day"], held["as_of"], held["universe"]) == (
            "ok", "2024-09-01", at, "base_plus_held",
        )
        assert held["stocks"][0]["symbol"] == scored
        assert held["stocks"][0]["status"] == "predicted" and isinstance(held["stocks"][0]["prediction"], float)
        assert held["stocks"][1] == {"symbol": "999999", "status": "unavailable", "reason": "no_close_or_features"}
        assert {name: value for name, value in document.items() if name != "held_predictions"} == base
        assert "account" not in document
        original = book.path(DAY).read_bytes()
        source.write_text("unreadable")
        assert make_daily_targets(**arguments, book=book, paper_holdings_file=source) == document
        assert book.path(DAY).read_bytes() == original
        with pytest.raises(ValueError, match="only be used for paper targets"):
            make_daily_targets(**arguments, book=book, paper_holdings_file=source, account="live")

    @pytest.mark.parametrize("case", ["unavailable", "invalid", "stale", "ok"])
    def test_held_report_distinguishes_bad_input_and_empty_holdings(self, tmp_path: Path, case: str) -> None:
        """빈 스냅샷과 잘못되거나 지난 스냅샷을 구별하며, 실패를 보유 0종목으로 보지 않는다.

        @doc: knowledge/semantic/design/Experiments.md#567-모의-보유-종목의-추가-예측
        """
        source = tmp_path / "paper_holdings.json"
        close_day = date(2024, 9, 1)
        if case != "unavailable":
            as_of = "2024-09-02T00:05:00+09:00" if case == "stale" else "2024-09-01T16:07:00+09:00"
            account = "live" if case == "invalid" else "paper"
            source.write_text(json.dumps({"version": 1, "account": account, "as_of": as_of, "stocks": []}))
        report = targets._read_held_stocks(source, close_day).report(None)
        assert report["status"] == case and report["stocks"] == []

    def test_refusals_write_no_file(
        self, tmp_path: Path, data_dir: Path, settings: ResearchSettings, experiment: Callable
    ) -> None:
        journal = ExperimentJournal(tmp_path / "journal")
        _add(journal, settings, experiment(), 0.3)
        book = TargetsBook(tmp_path / "targets")
        day = LAST + timedelta(days=2)
        arguments = {
            "journal": journal,
            "settings": settings,
            "book": book,
            "day": day,
            "load_data": functools.partial(_stored_quotes, data_dir),
            # KOSPI 종가는 원주가의 마지막 날 다음 날까지 있다.
            "index_days": lambda found: _days(LAST - timedelta(days=5), LAST + timedelta(days=1)),
            "calendar": _EveryDay(),
        }
        with pytest.raises(TargetsRefused) as quotes:
            make_daily_targets(**arguments)
        assert quotes.value.reason is RefusalReason.STALE_QUOTES
        with pytest.raises(TargetsRefused) as calendar:
            make_daily_targets(**(arguments | {"day": LAST + timedelta(days=30)}))
        assert calendar.value.reason is RefusalReason.STALE_CALENDAR
        with pytest.raises(TargetsRefused) as failed:
            make_daily_targets(**(arguments | {"load_data": functools.partial(os._exit, 9)}))
        assert failed.value.reason is RefusalReason.FAILED
        assert not book.path(day).exists()
        assert journal.count() == 1

    def test_a_dead_process_is_a_failure(self) -> None:
        with pytest.raises(TargetsRefused) as dead:
            _run_process(functools.partial(os._exit, 9))
        assert dead.value.reason is RefusalReason.FAILED
        assert "exit code 9" in str(dead.value)


class TestTargetsCommand:
    """targets 명령: 출력, 다시 부르기, 종료 코드.

    @doc: knowledge/semantic/design/Experiments.md#6-명령줄
    """

    def test_exit_codes(
        self,
        tmp_path: Path,
        data_dir: Path,
        settings: ResearchSettings,
        experiment: Callable,
        capsys: pytest.CaptureFixture,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        settings_file = tmp_path / "settings.json"
        settings_file.write_text(settings.to_json(), encoding="utf-8")
        journal_dir = tmp_path / "journal"
        # 시험 시세는 날마다 있으므로 평일만 거래일인 달력에 맞는 화요일을 주문할 날로 쓴다.
        holidays = tmp_path / "holidays.json"
        holidays.write_text('{"2024": []}', encoding="utf-8")
        common = [
            "--journal-dir", str(journal_dir), "--settings", str(settings_file), "--data-dir", str(data_dir),
            "--market-holidays", str(holidays),
        ]  # fmt: skip

        def run(*extra: str) -> tuple[int, dict]:
            code = main(["targets", *common, *extra])
            return code, json.loads(capsys.readouterr().out)

        code, empty = run("--date", "2024-09-03")
        assert (code, empty["targets"], empty["reason"]) == (4, None, "no_attempt")
        number = _add(ExperimentJournal(journal_dir), settings, experiment(), 0.3)
        code, made = run("--date", "2024-09-03")
        assert (code, made["attempt"], made["close_day"]) == (0, number, "2024-09-02")
        assert (tmp_path / "targets" / "2024-09-03.json").exists()
        assert run("--date", "2024-09-03") == (0, made)
        assert main(["targets", *common, "--date", "2024-09-03", "--attempt", str(number + 1)]) == 2
        capsys.readouterr()
        code, stale = run("--date", (LAST + timedelta(days=20)).isoformat())
        assert (code, stale["reason"]) == (3, "stale_calendar")
        code, chosen = run("--date", "2024-09-04", "--close", "2024-08-30", "--attempt", str(number))
        assert (code, chosen["close_day"], chosen["chosen_by"]) == (0, "2024-08-30", "user")
        # 휴장일 파일이 없으면 짐작하지 않고 목표를 내지 않는다. --close로 정하면 달력을 보지 않는다.
        monkeypatch.delenv("ROBOFRAMEWORK_MARKET_HOLIDAYS", raising=False)
        bare = common[:-2]
        assert main(["targets", *bare, "--date", "2024-09-05"]) == 4
        assert json.loads(capsys.readouterr().out)["reason"] == "unknown_calendar"
        monkeypatch.setenv("ROBOFRAMEWORK_MARKET_HOLIDAYS", str(holidays))
        assert main(["targets", *bare, "--date", "2024-09-05"]) == 0
        capsys.readouterr()

    def test_the_account_is_written(
        self, tmp_path: Path, data_dir: Path, settings: ResearchSettings, experiment: Callable,
        capsys: pytest.CaptureFixture, monkeypatch: pytest.MonkeyPatch,
    ) -> None:  # fmt: skip
        """인자나 환경 변수의 이름을 현금과 규칙의 목표, 목표를 내지 않은 때의 출력에 적는다."""
        settings_file = tmp_path / "settings.json"
        settings_file.write_text(settings.to_json(), encoding="utf-8")
        holidays = tmp_path / "holidays.json"
        holidays.write_text('{"2024": []}', encoding="utf-8")
        monkeypatch.delenv("ROBOFRAMEWORK_ACCOUNT", raising=False)

        def run(folder: str, *extra: str, day: str = "2024-09-03") -> int:
            return main([
                "targets", "--journal-dir", str(tmp_path / "journal"), "--settings", str(settings_file),
                "--data-dir", str(data_dir), "--market-holidays", str(holidays), "--date", day,
                "--targets-dir", str(tmp_path / folder), *extra,
            ])  # fmt: skip

        def printed() -> dict:
            return json.loads(capsys.readouterr().out)

        cash = ("--attempt", "none")
        assert run("plain", *cash) == 0
        plain = printed()
        assert "account" not in plain
        assert run("named", *cash, "--account", "paper") == 0
        named = printed()
        path = tmp_path / "named" / "2024-09-03.json"
        assert named == json.loads(path.read_text(encoding="utf-8"))
        assert named | {"created_at": ""} == plain | {"created_at": "", "account": "paper"}
        path.write_text(json.dumps(named | {"account": "live"}), encoding="utf-8")
        # 그날 파일이 다른 계좌의 것이면 주지 않는다. 이름을 주지 않은 부름은 모의다.
        for extra in ((), ("--account", "paper")):
            assert run("named", *cash, *extra) == 2
            said = capsys.readouterr()
            assert "for the account live, not paper" in said.err
            assert not said.out
        assert run("plain", *cash, "--account", "live") == 2
        assert "only from its own pointer" in capsys.readouterr().err
        # 거절의 출력. 이름을 주지 않았으면 앞과 같은 칸뿐이다.
        assert run("none") == 4
        assert printed().keys() == {"targets", "reason", "message"}
        assert run("none", "--account", "paper") == 4
        refused = printed()
        assert (refused["reason"], refused["account"]) == ("no_attempt", "paper")
        late = (LAST + timedelta(days=20)).isoformat()
        monkeypatch.setenv("ROBOFRAMEWORK_ACCOUNT", "paper")
        assert run("none", *cash, day=late) == 3
        assert printed()["account"] == "paper"
        _add(ExperimentJournal(tmp_path / "journal"), settings, experiment(), 0.3)
        assert run("rule") == 0
        made = printed()
        assert (made["account"], made["chosen_by"]) == ("paper", "ranking")
        # 둘이 다르거나 모르는 이름이면 시작하지 않는다. 빈 변수는 주지 않은 것이다.
        assert run("wrong", *cash, "--account", "live") == 2
        assert "differs from ROBOFRAMEWORK_ACCOUNT=paper" in capsys.readouterr().err
        monkeypatch.setenv("ROBOFRAMEWORK_ACCOUNT", "Live")
        assert run("wrong", *cash) == 2
        assert "must be one of paper, live" in capsys.readouterr().err
        assert not (tmp_path / "wrong").exists()
        monkeypatch.setenv("ROBOFRAMEWORK_ACCOUNT", "")
        assert run("empty", *cash) == 0
        assert "account" not in printed()

    def test_no_first_layer_holds_only_cash(
        self, tmp_path: Path, data_dir: Path, settings: ResearchSettings, experiment: Callable,
        capsys: pytest.CaptureFixture, monkeypatch: pytest.MonkeyPatch,
    ) -> None:  # fmt: skip
        """1층이 "없음"이면 배우거나 시세를 열지 않고 현금 1을 낸다. 함께 줄 수 없는 것은 거절한다."""
        settings_file = tmp_path / "settings.json"
        settings_file.write_text(settings.to_json(), encoding="utf-8")
        holidays = tmp_path / "holidays.json"
        holidays.write_text('{"2024": []}', encoding="utf-8")
        journal_dir = tmp_path / "journal"
        number = _add(ExperimentJournal(journal_dir), settings, experiment(), 0.3)
        common = [
            "targets", "--journal-dir", str(journal_dir), "--settings", str(settings_file), "--data-dir", str(data_dir),
            "--market-holidays", str(holidays),
        ]  # fmt: skip

        def run(day: str, *extra: str) -> int:
            return main([*common, "--date", day, *extra])

        with monkeypatch.context() as patch:

            def refuse(*_: object) -> None:
                raise AssertionError("no process and no prices are needed")

            patch.setattr(targets, "_run_process", refuse)
            # 늘 켜 두는 서비스의 정책 설정은 쓰지 않고 알리기만 한다.
            patch.setenv("ROBOFRAMEWORK_ALLOCATION_TRIAL", "3")
            assert run("2024-09-03", "--attempt", "none") == 0
            said = capsys.readouterr()
            assert "ROBOFRAMEWORK_ALLOCATION_TRIAL=3 is not used" in said.err
            # 그 설정이 틀려도 현금의 목표를 막지 않는다. 현금이 아니면 앞처럼 거절한다.
            patch.setenv("ROBOFRAMEWORK_ALLOCATION_TRIAL", "three")
            patch.setenv("ROBOFRAMEWORK_ALLOCATION_START", "soon")
            assert run("2024-09-06", "--attempt", "none") == 0
            assert "ROBOFRAMEWORK_ALLOCATION_TRIAL=three is not used" in capsys.readouterr().err
            assert run("2024-09-09") == 2
            capsys.readouterr()
            made = json.loads(said.out)
            assert made == json.loads((tmp_path / "targets" / "2024-09-03.json").read_text(encoding="utf-8"))
            assert made.pop("created_at")
            assert made == {
                "format": "roboframework.daily-targets", "format_version": 1, "day": "2024-09-03",
                "close_day": "2024-09-02", "attempt": None, "experiment_id": None, "settings_id": settings.id,
                "chosen_by": "none", "ranking_quarter": None, "target": {"weights": [], "cash": "1"},
                "tranches": [], "predictions": {"prediction_name": None, "days": {}},
            }  # fmt: skip
            assert run("2024-09-03", "--attempt", "none") == 0
            # 결정하는 날과 달력의 검사는 다른 목표와 같다.
            assert run((LAST + timedelta(days=20)).isoformat(), "--attempt", "none") == 3
        capsys.readouterr()
        # 현금 목표의 날에 현금을 달라고 하지 않거나(번호가 없는 순위의 부름도), 번호로 만든 날에 현금을 달라는 것.
        saved = tmp_path / "targets" / "2024-09-03.json"
        before = saved.read_bytes()
        for extra in ([], ["--attempt", str(number)], ["--allocation", "3"]):
            assert run("2024-09-03", *extra) == 2
            said = capsys.readouterr()
            assert "hold only cash" in said.err and f"move {saved} away" in said.err
            assert "weights" not in said.out
        assert saved.read_bytes() == before
        # 무엇으로 만들었는지 적히지 않은 파일은 어느 부름이든 정리된 글로 거절한다.
        for name in ("attempt", "settings_id", "close_day", "chosen_by"):
            document = json.loads(before)
            del document[name]
            saved.write_text(json.dumps(document), encoding="utf-8")
            for extra in ([], ["--attempt", "none"], ["--attempt", str(number)]):
                assert run("2024-09-03", *extra) == 2
                assert f"(no {name})" in capsys.readouterr().err
        assert run("2024-09-04", "--attempt", str(number)) == 0
        plain = json.loads((tmp_path / "targets" / "2024-09-04.json").read_text(encoding="utf-8"))
        assert plain.keys() == made.keys() | {"created_at"}
        assert run("2024-09-04", "--attempt", "none") == 2
        assert "not with cash only" in capsys.readouterr().err
        # 정책, 굳힌 번호, 모든 날로 다시 배우기와 함께 준 것.
        folders = ["--full-history", "--confirmation-dir", str(tmp_path), "--holdout-dir", str(tmp_path)]
        for extra in (["--allocation", "3"], folders):
            assert run("2024-09-05", "--attempt", "none", *extra) == 2
            assert "hold only cash" in capsys.readouterr().err
        for pair in (["none", str(number)], [str(number), "none"], ["x"]):
            with pytest.raises(SystemExit) as wrong:
                run("2024-09-05", *(item for value in pair for item in ("--attempt", value)))
            assert wrong.value.code == 2
        with pytest.raises(ValueError, match="hold only cash"):
            make_daily_targets(
                journal=ExperimentJournal(journal_dir), settings=settings, book=TargetsBook(tmp_path / "targets"),
                day=date(2024, 9, 5), load_data=lambda _: None, index_days=lambda _: [], number=number, cash_only=True,
            )  # fmt: skip
        assert not (tmp_path / "targets" / "2024-09-05.json").exists()


class _Coverage(DailyMarketData):
    """하루의 거래된 종목, 수정주가가 없는 종목, 거래가 없던 종목만 주는 시세.

    @doc: knowledge/semantic/design/Experiments.md#8-테스트
    """

    def __init__(self, present: int, absent: int, untraded: int = 0) -> None:
        self.day = date(2024, 9, 2)
        stocks = [
            Instrument(
                market=Market.KR, symbol=f"{number:06d}", asset_class=AssetClass.STOCK
            )
            for number in range(present + absent + untraded)
        ]
        start = datetime.combine(self.day, time(0), tzinfo=Market.KR.timezone)
        price = Decimal(1000)
        self._quotes = {
            item: DailyQuote(
                bar=Bar(
                    instrument=item, interval=BarInterval.DAY, start=start,
                    open=price, high=price, low=price, close=price, volume=Decimal(10),
                )
            )
            for item in stocks[:present]
        }  # fmt: skip
        # 수정주가가 없는 종목과 거래정지 종목은 모두 거래가 없던 날로 보인다.
        self._quotes |= {item: DailyQuote(bar=None) for item in stocks[present:]}
        self.missing_adjusted = {
            item: (self.day,) for item in stocks[present : present + absent]
        }

    def trading_days(self) -> list[date]:
        return [self.day]

    def quotes(self, day: date) -> dict[Instrument, DailyQuote]:
        return self._quotes

    def index_close(self, day: date) -> Decimal:
        return Decimal(100)

    def risk_free_rate(self, day: date) -> Decimal:
        return Decimal("3.5")


def _copy_without_adjusted(
    source: Path,
    target: Path,
    symbols: range,
    untraded: range = range(0),
    days: tuple[date, ...] = (LAST,),
) -> Path:
    """시험 시세를 베끼고, days(기본은 마지막 날)에 symbols의 수정주가를 지우고 마지막 날 untraded를 거래정지로 바꾼다."""
    shutil.copytree(source, target)
    items = [
        Instrument(
            market=Market.KR, symbol=f"{number:06d}", asset_class=AssetClass.STOCK
        )
        for number in range(10)
    ]
    raw = RawDailyBarStore(target)
    bars = raw.read_bars(Market.KR, LAST, LAST)
    if untraded:
        raw.replace_day(
            Market.KR,
            LAST,
            [
                bars[item][0]
                for index, item in enumerate(items)
                if index not in untraded
            ],
            [item for index, item in enumerate(items) if index in untraded],
            listed_shares=dict.fromkeys(items, 1000),
        )
    adjusted = AdjustedDailyBarStore(target)
    stored = adjusted.read_days(Market.KR, LAST - timedelta(days=400), LAST)
    adjusted.replace(
        Market.KR,
        {
            item: [day for day in stored[item] if day.day not in days]
            for index, item in enumerate(items)
            if index in symbols or index in untraded
        },
    )
    return target


@pytest.mark.usefixtures("in_process")
class TestStaleAdjusted:
    """결정하는 날의 수정주가가 모자라면 stale_adjusted로 거부한다.

    @doc: knowledge/semantic/design/Experiments.md#56-그날의-목표-비중
    """

    @pytest.mark.parametrize(
        ("present", "absent", "untraded", "refused"),
        [
            (990, 10, 0, False),  # 기준 그대로
            (991, 9, 0, False),  # 기준 바로 위
            (989, 11, 0, True),  # 기준 바로 아래
            (900, 100, 0, True),  # 끝 번호 쪽 한 묶음(100개)이 빠짐
            (0, 10, 0, True),
            (9, 1, 0, True),  # 100개보다 적으면 하나도 빠지면 안 된다
            (10, 0, 90, False),  # 거래정지 종목이 많은 날
            (10, 0, 0, False),
        ],
    )
    def test_the_threshold(
        self, present: int, absent: int, untraded: int, refused: bool
    ) -> None:
        data = _Coverage(present, absent, untraded)
        if not refused:
            check_adjusted_coverage(data, data.day)
            return
        with pytest.raises(TargetsRefused) as stale:
            check_adjusted_coverage(data, data.day)
        assert stale.value.reason is RefusalReason.STALE_ADJUSTED
        assert stale.value.reason.is_stale
        assert f"for {present} of the {present + absent} traded stocks" in str(
            stale.value
        )

    def test_without_the_mark_the_check_does_not_turn_off(self) -> None:
        data = _Coverage(3, 0, 5)
        del data.missing_adjusted
        with pytest.raises(TargetsRefused) as unknown:
            check_adjusted_coverage(data, data.day)
        assert unknown.value.reason is RefusalReason.FAILED
        assert "does not tell which adjusted prices are missing" in str(unknown.value)

    def test_a_stale_rate_is_not_blamed_on_adjusted_prices(
        self, tmp_path: Path, data_dir: Path, settings: ResearchSettings, experiment: Callable
    ) -> None:
        folder = _copy_without_adjusted(data_dir, tmp_path / "data", range(0))
        # CD 금리가 마지막 날보다 40일 앞에서 멈췄다(30일 규칙에 걸린다).
        rates = IndexCloseStore(folder)
        kept = rates.read(Market.KR, "CD91", date(2024, 1, 2), LAST - timedelta(days=40))
        rates._path(Market.KR, "CD91").unlink()
        rates.update(Market.KR, "CD91", kept)
        refused = self._refusal(tmp_path, folder, settings, experiment)
        assert refused.reason is RefusalReason.FAILED
        assert "CD91" in str(refused) and "adjusted" not in str(refused)

    def test_earlier_empty_days_are_named(
        self, tmp_path: Path, data_dir: Path, settings: ResearchSettings, experiment: Callable
    ) -> None:
        before = LAST - timedelta(days=1)
        folder = _copy_without_adjusted(data_dir, tmp_path / "data", range(10), days=(before, LAST))
        refused = self._refusal(tmp_path, folder, settings, experiment)
        assert refused.reason is RefusalReason.STALE_ADJUSTED
        assert f"for 0 traded stocks; no adjusted price is stored on the earlier days {before}" in str(refused)
        # 결정하는 날은 차 있고 앞날만 통째로 비었으면 기다려도 풀리지 않으므로 실패다.
        older = _copy_without_adjusted(data_dir, tmp_path / "older", range(10), days=(before,))
        assert self._refusal(tmp_path / "o", older, settings, experiment).reason is RefusalReason.FAILED

    @pytest.mark.parametrize(("symbols", "message"), [(range(1), "for 9 of the 10"), (range(10), "for 0 traded")])
    def test_the_policy_path_refuses_too(
        self,
        tmp_path: Path,
        data_dir: Path,
        settings: ResearchSettings,
        experiment: Callable,
        monkeypatch: pytest.MonkeyPatch,
        symbols: range,
        message: str,
    ) -> None:
        folder = _copy_without_adjusted(data_dir, tmp_path / "data", symbols)

        def never(**options: object) -> object:
            raise AssertionError("allocation_parts must not run on a refused day")

        monkeypatch.setattr(targets, "load_policy", lambda files, chosen: object())
        monkeypatch.setattr(targets, "allocation_parts", never)
        setting = AllocationSetting(
            rule="grpo", portfolios={"market_wide": PortfolioChoice(strategy="market_wide")}, values={}
        )
        found = targets._allocate_in_process(
            functools.partial(_stored_quotes, folder), LAST + timedelta(days=1), LAST,
            experiment_to_json(experiment()), settings.to_json(), json.dumps(setting.to_document()), {},
            experiment_id="e", roll_start=date(2024, 6, 1), retrain_days=20, trial_count=1, models_dir=None,
        )  # fmt: skip
        assert isinstance(found, TargetsRefused) and found.reason is RefusalReason.STALE_ADJUSTED
        assert message in str(found)

    def _refusal(
        self, tmp_path: Path, folder: Path, settings: ResearchSettings, experiment: Callable
    ) -> TargetsRefused:
        journal = ExperimentJournal(tmp_path / "journal")
        _add(journal, settings, experiment(), 0.3)
        with pytest.raises(TargetsRefused) as refused:
            make_daily_targets(
                journal=journal, settings=settings, book=TargetsBook(tmp_path / "targets"),
                day=LAST + timedelta(days=1), load_data=functools.partial(_stored_quotes, folder),
                index_days=lambda found: _days(LAST - timedelta(days=5), LAST), calendar=_EveryDay(),
            )  # fmt: skip
        assert not (tmp_path / "targets").exists()
        return refused.value

    @pytest.mark.parametrize(
        ("symbols", "message"),
        [(range(1), "for 9 of the 10"), (range(10), "for 0 traded")],
    )
    def test_stored_prices_with_missing_adjusted_prices(
        self,
        tmp_path: Path,
        data_dir: Path,
        settings: ResearchSettings,
        experiment: Callable,
        symbols: range,
        message: str,
    ) -> None:
        folder = _copy_without_adjusted(data_dir, tmp_path / "data", symbols)
        journal = ExperimentJournal(tmp_path / "journal")
        _add(journal, settings, experiment(), 0.3)
        book = TargetsBook(tmp_path / "targets")
        day = LAST + timedelta(days=1)
        with pytest.raises(TargetsRefused) as stale:
            make_daily_targets(
                journal=journal,
                settings=settings,
                book=book,
                day=day,
                load_data=functools.partial(_stored_quotes, folder),
                index_days=lambda found: _days(LAST - timedelta(days=5), LAST),
                calendar=_EveryDay(),
            )
        assert stale.value.reason is RefusalReason.STALE_ADJUSTED
        assert message in str(stale.value)
        assert not book.path(day).exists()

    def test_halted_stocks_are_not_missing(
        self,
        tmp_path: Path,
        data_dir: Path,
        settings: ResearchSettings,
        experiment: Callable,
        capsys: pytest.CaptureFixture,
    ) -> None:
        settings_file = tmp_path / "settings.json"
        settings_file.write_text(settings.to_json(), encoding="utf-8")
        holidays = tmp_path / "holidays.json"
        holidays.write_text('{"2024": []}', encoding="utf-8")
        halted = _copy_without_adjusted(
            data_dir, tmp_path / "halted", range(0), range(4)
        )
        partial = _copy_without_adjusted(data_dir, tmp_path / "partial", range(1))
        journal_dir = tmp_path / "journal"
        _add(ExperimentJournal(journal_dir), settings, experiment(), 0.3)
        # 시험 시세의 마지막 날 다음 날은 평일이어야 평일 달력의 직전 거래일이 마지막 날이다.
        day = LAST + timedelta(days=1)
        assert day.weekday() < 5 and LAST.weekday() < 5

        def run(folder: Path, targets: str) -> tuple[int, dict]:
            code = main([
                "targets", "--journal-dir", str(journal_dir), "--settings", str(settings_file),
                "--data-dir", str(folder), "--market-holidays", str(holidays),
                "--targets-dir", str(tmp_path / targets), "--date", day.isoformat(),
            ])  # fmt: skip
            return code, json.loads(capsys.readouterr().out)

        code, stale = run(partial, "partial_targets")
        assert (code, stale["reason"]) == (3, "stale_adjusted")
        code, made = run(halted, "halted_targets")
        assert (code, made["close_day"]) == (0, LAST.isoformat())
