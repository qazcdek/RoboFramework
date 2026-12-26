"""확인이 새어 나간 횟수의 장부와, 확인 명령을 모델 에이전트의 계산 창에 시작하지 않기.

@doc: knowledge/semantic/design/Experiments.md#919-새어-나간-횟수의-장부와-확인-명령의-시간
"""

import argparse
import json
import os
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest

from roboframework.backtest import HoldoutAttempt, HoldoutLedger, HoldoutSplit
from roboframework.experiments import agent_window, leak_ledger
from roboframework.experiments.agent_window import AgentWindowError, require_outside_window
from roboframework.experiments.cli import main
from roboframework.experiments.confirmation import (
    ConfirmationAttempt,
    ConfirmationLedger,
    PortfolioConfirmationAttempt,
)
from roboframework.experiments.exploration_slot import SlotEvent
from roboframework.experiments.journal import Attempt, AttemptStatus
from roboframework.experiments.leak_ledger import LEAK_THRESHOLD, leak_lines, report_leaks, update_leaks
from roboframework.market import Market
from roboframework.storage import StorageError

NOW = datetime(2027, 1, 4, 3, tzinfo=UTC)


def _hex(number: int) -> str:
    return f"{number:064x}"


def _confirm(folder: Path, number: int, *, layer: int = 1, passed: bool | None = False, kind: str = "confirmation",
             name: str = "new") -> str:  # fmt: skip
    values = {
        "candidate_id": _hex(number), "settings_id": "s", "criteria_version": 1, "model_sha256": "f" * 64,
        "early_data": None, "delisted_sha256": None, "started_at": NOW + timedelta(days=100 * number),
    }  # fmt: skip
    if layer == 1:
        attempt: ConfirmationAttempt = ConfirmationAttempt(**values)
    else:
        attempt = PortfolioConfirmationAttempt(**values, portfolio={"kind": kind, "name": name})
    ledger = ConfirmationLedger(folder, record=type(attempt))
    ledger.begin(attempt)
    if passed is not None:
        ledger.finish(replace(attempt, passed=passed, gates={}))
    return attempt.candidate_id


def _keys(folder: Path) -> list[str]:
    return [json.loads(line)["key"] for line in (folder / "leaks.jsonl").read_text().splitlines()]


@pytest.fixture
def layers(tmp_path: Path) -> tuple[Path, Path]:
    """새어 나간 횟수의 파일이 없던 때의 두 장부: 1층 둘(하나는 끝나지 않음), 2층 확인 하나와 다시 보기 하나.

    @doc: knowledge/semantic/design/Experiments.md#8-테스트
    """
    one, two = tmp_path / "layer1", tmp_path / "layer2"
    _confirm(one, 1, passed=True)
    _confirm(one, 2, passed=None)
    _confirm(two, 3, layer=2, passed=True)
    _confirm(two, 4, layer=2, kind="review")
    return one, two


class TestLedger:
    """장부의 줄과 요약.

    @doc: knowledge/semantic/design/Experiments.md#919-새어-나간-횟수의-장부와-확인-명령의-시간
    """

    def test_one_line_for_each_record_however_often_it_runs(self, layers: tuple[Path, Path]) -> None:
        one, two = layers
        # 2층을 주지 않은 것과 준 것을 섞어 돌려도 같다.
        assert update_leaks(one)[1] == 2 and update_leaks(one, two)[1] == 2
        files = [one / "leaks.jsonl", one / "leaks_summary.json"]
        before = [path.read_bytes() for path in files]
        for given in ((one, two), (one,), (one, two)):
            assert update_leaks(*given)[1] == 0
            assert [path.read_bytes() for path in files] == before
        layer = {1: 1, 2: 1, 3: 2, 4: 2}
        assert _keys(one) == [f"confirmation:{layer[number]}:{_hex(number)}" for number in (1, 2, 3, 4)]
        # 끝나도(합격해도) 한 줄이다.
        ledger = ConfirmationLedger(one)
        ledger.finish(replace(ledger.attempts()[1], passed=True, gates={}))
        assert update_leaks(one, two)[1] == 0

    def test_the_summary_holds_numbers_only(self, layers: tuple[Path, Path]) -> None:
        update_leaks(*layers)
        text = (layers[0] / "leaks_summary.json").read_text()
        assert json.loads(text) == {
            "format": "roboframework.leaks-summary", "format_version": 1, "confirmations": 4,
            "threshold": 10, "after_review": None,
        }  # fmt: skip
        assert not any(_hex(number) in text for number in range(1, 5)) and "pass" not in text

    def test_a_broken_summary_is_made_again(self, layers: tuple[Path, Path]) -> None:
        update_leaks(*layers)
        path = layers[0] / "leaks_summary.json"
        right = path.read_bytes()
        for wrong in ("", "[]", "{}", "[" * 200_000):
            path.write_text(wrong)
            assert update_leaks(*layers)[1] == 0 and path.read_bytes() == right

    @pytest.mark.parametrize("dies_at", [0, 1])
    def test_dying_between_the_two_files(
        self, layers: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch, dies_at: int
    ) -> None:
        real, calls = leak_ledger.write_atomically, []

        def write(path: Path, how: object) -> None:
            calls.append(path)
            if len(calls) > dies_at:
                # 강제로 죽으면 임시 파일이 남는다.
                path.with_name(f".{path.name}.tmp").write_text("cut")
                raise KeyboardInterrupt
            real(path, how)

        with monkeypatch.context() as patch:
            patch.setattr(leak_ledger, "write_atomically", write)
            with pytest.raises(KeyboardInterrupt):
                update_leaks(*layers)
        # 남은 임시 파일이 다음 확인을 막지 않는다.
        ConfirmationLedger(layers[0]).require_known_files()
        summary, _ = update_leaks(*layers)
        assert summary["confirmations"] == 4 and len(_keys(layers[0])) == 4
        assert json.loads((layers[0] / "leaks_summary.json").read_text()) == summary
        assert not list(layers[0].glob(".leaks*"))

    def test_the_files_are_not_confirmations(self, layers: tuple[Path, Path]) -> None:
        update_leaks(*layers)
        ledger = ConfirmationLedger(layers[0])
        ledger.require_known_files()
        assert ledger.count() == len(ledger.attempts()) == 2
        _confirm(layers[0], 9)

    def test_what_cannot_be_read_is_refused_and_nothing_is_written(self, layers: tuple[Path, Path]) -> None:
        one, two = layers
        for wrong in ("{}\n", '{"day": "2027-01-04", "key": "a"}', "[1]\n", '{"day": "x", "key": "a"}\n'):
            (one / "leaks.jsonl").write_text(wrong)
            with pytest.raises(StorageError, match="leak ledger"):
                update_leaks(one, two)
            assert (one / "leaks.jsonl").read_text() == wrong and not (one / "leaks_summary.json").exists()
        (one / "leaks.jsonl").unlink()
        (two / f"{_hex(8)}.json").write_text("{")
        with pytest.raises(StorageError):
            update_leaks(one, two)
        assert not (one / "leaks.jsonl").exists()
        with pytest.raises(ValueError, match="does not exist"):
            update_leaks(one, two.parent / "typo")
        # 확인 장부가 아닌 폴더에는 만들지 않는다.
        with pytest.raises(ValueError, match="unknown file"):
            update_leaks(one.parent)

    def test_the_threshold_is_told(
        self, tmp_path: Path, capsys: pytest.CaptureFixture, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        for number in range(LEAK_THRESHOLD - 1):
            _confirm(tmp_path, number)
        report_leaks(tmp_path, tmp_path / "missing")
        assert capsys.readouterr().err == ""
        _confirm(tmp_path, 9)
        report_leaks(tmp_path, None)
        said = capsys.readouterr().err
        assert said.startswith("warning: 10 confirmations") and said.count("\n") == 1
        (tmp_path / "leaks.jsonl").write_text("{")
        report_leaks(tmp_path, None)
        assert "was not updated" in capsys.readouterr().err


def _attempt(number: int, by: str, days: int) -> Attempt:
    return Attempt(
        number=number, experiment_id=_hex(number), experiment={}, reason="r", proposed_by=by, parent=None,
        started_at=NOW + timedelta(days=days), settings_id="s", quarter="2027Q1", status=AttemptStatus.SUCCEEDED,
    )  # fmt: skip


def _shown(day: int, *numbers: int, version: int = 1, written: str = "2026-12-26") -> dict[str, object]:
    return {
        "at": (NOW + timedelta(days=day)).isoformat(), "bases": [_hex(number) for number in numbers],
        "prompt": {"version": version, "written_at": written},
    }  # fmt: skip


class TestAfterReview:
    """사람이 확인 뒤에 쓴 것의 표시와 탐색 자리에서 나간 것.

    @doc: knowledge/semantic/design/Experiments.md#919-새어-나간-횟수의-장부와-확인-명령의-시간
    """

    def test_only_what_a_person_made_after_a_record(self) -> None:
        review = [NOW]
        experiments = [
            _attempt(1, "user", -1), _attempt(2, "user", 1), _attempt(3, "agent.model", 1), _attempt(4, "homework", 1),
        ]  # fmt: skip
        shown = [_shown(5, 1, 2, 3, 4), _shown(4, 1), _shown(9, 2, version=2, written="2027-01-04")]
        lines = leak_lines({}, holdout=review, shown=shown, experiments=experiments)
        assert lines == {
            f"after_review:experiment:{_hex(2)}": date(2027, 1, 9),
            "after_review:prompt:2": date(2027, 1, 13),
        }
        # 뒤에 확인이 더 생겨도 앞에 붙은 표시는 그대로다.
        assert leak_lines({}, holdout=[*review, NOW + timedelta(days=50)], shown=shown, experiments=experiments) == lines
        assert leak_lines({}, shown=shown, experiments=experiments) == {}
        with pytest.raises(ValueError, match="no experiment"):
            leak_lines({}, holdout=review, shown=shown, experiments=experiments[:1])

    def test_leaving_the_exploration_slot(self, layers: tuple[Path, Path]) -> None:
        confirmed = {2: ConfirmationLedger(layers[1], record=PortfolioConfirmationAttempt).attempts()}
        day = date(2028, 1, 3)

        class Slot:
            events = tuple(SlotEvent(day=day, name="new", kind=kind, reason="r") for kind in ("entered", "dropped"))

        assert f"seat:{_hex(3)}:2028-01-03" in leak_lines(confirmed, slot=Slot())  # type: ignore[arg-type]
        assert len(leak_lines(confirmed, slot=Slot())) == 3  # type: ignore[arg-type]

    def test_the_command(
        self, layers: tuple[Path, Path], tmp_path: Path, capsys: pytest.CaptureFixture, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        one, two = layers
        journal, agents, holdout = (tmp_path / name for name in ("journal", "agents", "holdout"))
        (agents / "runs" / "model").mkdir(parents=True)
        journal.mkdir()
        # 잠근 시험이 확인보다 먼저 있었다.
        HoldoutLedger(holdout, limit=3).begin(
            HoldoutAttempt(
                experiment_id=_hex(7), model_name="m", model_version="1", started_at=NOW,
                split=HoldoutSplit(
                    open_start=date(2020, 1, 2), open_end=date(2025, 1, 1), holdout_start=date(2026, 1, 1),
                    holdout_end=date(2026, 9, 30), gap_days=210,
                ),
            )
        )  # fmt: skip
        monkeypatch.setattr(leak_ledger.ExperimentJournal, "attempts", lambda _: (_attempt(2, "user", 1),))
        command = ["leak-ledger", "--layer1-dir", str(one), "--layer2-dir", str(two), "--journal-dir", str(journal)]
        full = [*command, "--holdout-dir", str(holdout), "--agents-dir", str(agents)]
        assert main(full) == 0
        first = capsys.readouterr()
        assert json.loads(first.out)["after_review"] is None and first.err == ""
        # 쓰는 중인 마지막 줄은 건너뛴다.
        (agents / leak_ledger.SHOWN_FILE).write_text(json.dumps(_shown(2, 2)) + "\n" + '{"at"')
        assert main(full) == 0
        found = json.loads(capsys.readouterr().out)
        assert (found["after_review"], found["confirmations"], found["added"]) == (1, 4, 1)
        # 홀드아웃 장부를 주지 않으면 적게 셀 수 있다고 알린다.
        assert main(command) == 0
        without = capsys.readouterr()
        assert json.loads(without.out)["after_review"] == 1
        assert "--holdout-dir" in without.err and "too low" in without.err and without.err.count("\n") == 1
        (agents / leak_ledger.SHOWN_FILE).write_text("{}\n")
        assert main(full) == 2 and "wrong line" in capsys.readouterr().err


# 2027-01-04는 월요일(개장일), 01-05는 휴장일로 둔 평일, 01-09는 토요일이다.
def _kst(day: int, hour: int, minute: int = 0) -> datetime:
    return datetime(2027, 1, day, hour, minute, tzinfo=Market.KR.timezone)


class TestWindow:
    """모델 에이전트의 계산 창에는 확인을 시작하지 않는다.

    @doc: knowledge/semantic/design/Experiments.md#919-새어-나간-횟수의-장부와-확인-명령의-시간
    """

    def _options(self, tmp_path: Path, *, on: bool | None = True, holidays: bool = True, command: str = "confirm"):
        agents = tmp_path / "agents"
        agents.mkdir(exist_ok=True)
        if on is not None:
            (agents / "agents.toml").write_text(f"[enable]\nmodel_agent = {str(on).lower()}\n")
        file = tmp_path / "holidays.json"
        file.write_text(json.dumps({"2027": ["2027-01-05"]} if holidays else {}))
        return argparse.Namespace(command=command, agents_dir=agents, market_holidays=file)

    @pytest.mark.parametrize(
        ("moment", "refused"),
        [
            (_kst(4, 12), False), (_kst(4, 21), True), (_kst(5, 0, 59), True), (_kst(5, 1), False),
            (_kst(5, 10), True), (_kst(5, 21, 59), True), (_kst(5, 22), False), (_kst(9, 12), True),
            (_kst(6, 10), False),
        ],
    )  # fmt: skip
    def test_the_window(self, tmp_path: Path, moment: datetime, refused: bool) -> None:
        options = self._options(tmp_path)
        if refused:
            with pytest.raises(AgentWindowError, match="Nothing was recorded"):
                require_outside_window(options, moment)
        else:
            require_outside_window(options, moment)

    def test_an_agent_that_is_off_blocks_nothing(self, tmp_path: Path, capsys: pytest.CaptureFixture) -> None:
        for on in (None, False):
            require_outside_window(self._options(tmp_path, on=on), _kst(4, 22))
            require_outside_window(self._options(tmp_path, on=on), _kst(4, 20, 30))
        assert capsys.readouterr().err == ""

    def test_not_knowing_is_like_on(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.delenv("ROBOFRAMEWORK_AGENTS_DIR")
        options = self._options(tmp_path)
        (options.agents_dir / "agents.toml").write_text("broken")
        for folder in (options.agents_dir, None, tmp_path / "typo"):
            options.agents_dir = folder
            with pytest.raises(AgentWindowError, match="--agents-dir"):
                require_outside_window(options, _kst(4, 22))
            require_outside_window(options, _kst(4, 12))

    def test_an_unknown_year_may_be_a_holiday(self, tmp_path: Path) -> None:
        options = self._options(tmp_path, holidays=False)
        for moment in (_kst(4, 12), _kst(4, 22)):
            with pytest.raises(AgentWindowError):
                require_outside_window(options, moment)

    def test_holidays_that_cannot_be_read_refuse_outside_the_window_too(self, tmp_path: Path) -> None:
        options = self._options(tmp_path)
        for content in ("{", None):
            if content is None:
                options.market_holidays.unlink()
            else:
                options.market_holidays.write_text(content)
            with pytest.raises(ValueError, match="cannot read the market holidays"):
                require_outside_window(options, _kst(4, 12))
        # 꺼져 있으면 읽지 않는다.
        (options.agents_dir / "agents.toml").write_text("[enable]\nmodel_agent = false\n")
        require_outside_window(options, _kst(4, 12))

    def test_running_into_the_window_is_told(self, tmp_path: Path, capsys: pytest.CaptureFixture) -> None:
        require_outside_window(self._options(tmp_path), _kst(4, 19, 29))
        assert capsys.readouterr().err == ""
        require_outside_window(self._options(tmp_path), _kst(4, 19, 31))
        assert "2027-01-04 21:00" in capsys.readouterr().err
        require_outside_window(self._options(tmp_path, command="holdout-portfolio"), _kst(4, 20))
        assert capsys.readouterr().err == ""

    def test_the_guard_is_the_shorter_window_of_the_settings(self, tmp_path: Path) -> None:
        options = self._options(tmp_path)
        with (options.agents_dir / "agents.toml").open("a") as handle:
            handle.write("[choices]\ncompute_hours_trading_night = 1\n")
        with pytest.raises(AgentWindowError):
            require_outside_window(options, _kst(4, 21, 30))
        require_outside_window(options, _kst(4, 22))

    def test_every_estimate_has_a_command(self) -> None:
        assert set(agent_window.ESTIMATED_TIME) == {
            "confirm", "holdout-prediction", "confirm-portfolio", "holdout-portfolio",
        }  # fmt: skip
        assert os.environ["ROBOFRAMEWORK_AGENTS_DIR"]
