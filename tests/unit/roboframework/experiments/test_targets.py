"""그날의 목표 비중: 시도 고르기, 결정하는 날, 파일, 다시 부르기, 명령과 종료 코드.

@doc: knowledge/semantic/design/Experiments.md#8-테스트
"""

import dataclasses
import functools
import json
import os
from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest

from roboframework.backtest import ResearchSettings
from roboframework.experiments import Combination, ExperimentJournal, Proposal
from roboframework.experiments.cli import _stored_quotes, main
from roboframework.experiments.targets import (
    RefusalReason,
    TargetsBook,
    TargetsRefused,
    _run_process,
    choose_attempt,
    find_close_day,
    make_daily_targets,
)
from roboframework.experiments.trading_days import MarketHolidays
from roboframework.features import PartChoice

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
        assert journal.count() == 1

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
