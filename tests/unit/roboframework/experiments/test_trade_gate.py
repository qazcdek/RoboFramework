"""강화학습을 시작해도 되는지의 표시.

@doc: knowledge/semantic/design/Experiments.md#8-테스트
"""

import json
from dataclasses import fields, replace
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest

from roboframework.backtest import HoldoutAttempt, HoldoutLedger, HoldoutSplit, PerformanceMetrics
from roboframework.experiments.acceptance import CRITERIA, PORTFOLIO_CRITERIA
from roboframework.experiments.confirmation import (
    TRADE_GATE_FILE,
    ConfirmationAttempt,
    ConfirmationLedger,
    PortfolioConfirmationAttempt,
)
from roboframework.experiments.trade_gate import (
    TrainingNotAllowed,
    refresh_from_ledgers,
    require_trade_gate,
)
from roboframework.storage import StorageError

NOW = datetime(2027, 1, 4, 3, tzinfo=UTC)


METRICS = PerformanceMetrics(**dict.fromkeys((item.name for item in fields(PerformanceMetrics)), 0.1))
SPLIT = HoldoutSplit(
    open_start=date(2020, 1, 2), open_end=date(2025, 1, 1), holdout_start=date(2026, 1, 1),
    holdout_end=date(2026, 9, 30), gap_days=210,
)  # fmt: skip


class Ledgers:
    """세 장부. 후보마다 글자 하나로 부른다.

    @doc: knowledge/semantic/design/Experiments.md#8-테스트
    """

    def __init__(self, root: Path) -> None:
        self.one, self.two, self.holdout = root / "one", root / "two", root / "holdout"
        self.path = self.one / TRADE_GATE_FILE

    def confirm(self, letter: str, layer: int = 1, *, passed: bool | None = True, version: int | None = None,
                kind: str = "confirmation") -> None:  # fmt: skip
        """확인 하나. passed가 None이면 끝나지 않은 것이다."""
        common = {
            "candidate_id": letter * 64, "settings_id": "s", "model_sha256": "f" * 64, "early_data": None,
            "delisted_sha256": None, "started_at": NOW,
            "criteria_version": version or (CRITERIA if layer == 1 else PORTFOLIO_CRITERIA).version,
        }  # fmt: skip
        attempt = (
            ConfirmationAttempt(**common)
            if layer == 1
            else PortfolioConfirmationAttempt(**common, portfolio={"kind": kind})
        )
        ledger = ConfirmationLedger(self.one if layer == 1 else self.two, record=type(attempt))
        # 분기마다의 한도에 걸리지 않게 분기를 나눈다.
        attempt = replace(attempt, started_at=NOW - timedelta(days=100 * ledger.count()))
        ledger.begin(attempt)
        if passed is not None:
            ledger.finish(replace(attempt, passed=passed, gates={}))

    def test(self, letter: str, layer: int = 1, *, passed: bool | None = True, day: datetime = NOW,
             changes: dict | None = None) -> None:  # fmt: skip
        """잠근 시험 하나. changes는 장부의 measures를 바꾸고, None인 값은 칸을 뺀다."""
        ledger = HoldoutLedger(self.holdout, limit=9)
        attempt = HoldoutAttempt(
            experiment_id=letter * 64, model_name="m", model_version="1", split=SPLIT, started_at=day
        )
        ledger.begin(attempt)
        if passed is None:
            return
        measures = {
            "layer": layer, "criteria_version": (CRITERIA if layer == 1 else PORTFOLIO_CRITERIA).version,
            "cost": {"passed": True}, "failed_conditions": [],
        } | (changes or {})  # fmt: skip
        measures = {name: value for name, value in measures.items() if value is not None}
        ledger.finish(replace(attempt, passed=passed, metrics=METRICS, measures=measures))

    def refresh(self, **options: object) -> bool:
        """표시를 새로 하고, 돌려준 값과 파일이 있는지가 같은지 본다."""
        found = refresh_from_ledgers(self.one, self.two, self.holdout, checked_at=NOW, **options)
        assert self.path.exists() is found
        return found

    def accept(self) -> None:
        """두 층에 하나씩 합격한 후보."""
        for letter, layer in (("a", 1), ("b", 2)):
            self.confirm(letter, layer)
            self.test(letter, layer)


@pytest.fixture
def ledgers(tmp_path: Path) -> Ledgers:
    """빈 세 장부.

    @doc: knowledge/semantic/design/Experiments.md#8-테스트
    """
    return Ledgers(tmp_path)


def test_the_mark_needs_gate_5_in_both_layers(ledgers: Ledgers) -> None:
    """확인만 지난 때에는 없고, 두 층 모두 잠근 시험과 비용 견딤까지 지난 때에만 쓰며, 없어지면 지운다.

    @doc: knowledge/semantic/design/Experiments.md#916-강화학습을-시작해도-되는지의-표시
    """
    assert not ledgers.refresh()
    ledgers.confirm("a", 1)
    ledgers.confirm("b", 2)
    assert not ledgers.refresh()
    ledgers.test("b", 2)
    # 1층의 잠근 시험이 없으면 2층이 합격해도 없다.
    assert not ledgers.refresh()
    with pytest.raises(TrainingNotAllowed, match="does not exist"):
        require_trade_gate(ledgers.one, now=NOW)
    ledgers.test("a", 1)
    ledgers.confirm("c", 1)
    ledgers.confirm("d", 2, passed=False)
    assert ledgers.refresh()
    assert json.loads(ledgers.path.read_text(encoding="utf-8")) == {
        "format": "roboframework.trade-gate",
        "format_version": 1,
        "layer1": {"passed": True, "evidence": "a" * 64},
        "layer2": {"passed": True, "evidence": "b" * 64},
        "checked_at": NOW.isoformat(),
    }
    require_trade_gate(ledgers.one, now=NOW)
    # 기준의 판이 오르면 옛 합격은 세지 않는다.
    for name, given in (("criteria", CRITERIA), ("portfolio_criteria", PORTFOLIO_CRITERIA)):
        assert ledgers.refresh()
        assert not ledgers.refresh(**{name: replace(given, version=given.version + 1)})
    (ledgers.holdout / "2027Q1" / f"{'a' * 64}.json").unlink()
    assert ledgers.path.write_text("old") and not ledgers.refresh()


@pytest.mark.parametrize("layer", [1, 2])
@pytest.mark.parametrize(
    ("passed", "changes"),
    [
        (None, {}), (False, {}), (False, {"failed_conditions": ["m"], "cost": None}), (True, {"cost": None}), (True, {"cost": {}}),
        (True, {"cost": {"passed": False}, "failed_conditions": ["cost"]}), (True, {"cost": {"passed": False}}),
        (True, {"failed_conditions": ["cost"]}), (True, {"failed_conditions": None}), (True, {"layer": None}),
        (True, {"layer": 3}), (True, {"layer": True}), (True, {"criteria_version": 99}),
        (True, {"criteria_version": None}),
    ],
)  # fmt: skip
def test_a_locked_test_short_of_gate_5_does_not_count(
    ledgers: Ledgers, layer: int, passed: bool | None, changes: dict
) -> None:
    """끝나지 않았거나, 떨어졌거나, 다른 층이나 판이거나, 칸이 빠진 잠근 시험은 합격이 아니다.

    @doc: knowledge/semantic/design/Experiments.md#916-강화학습을-시작해도-되는지의-표시
    """
    for number, letter in ((1, "a"), (2, "b")):
        ledgers.confirm(letter, number)
        if number == layer:
            ledgers.test(letter, number, passed=passed, changes=changes)
        else:
            ledgers.test(letter, number)
    assert not ledgers.refresh()


def test_the_two_ledgers_must_name_the_same_candidate(ledgers: Ledgers) -> None:
    """확인을 지나지 않은 후보, 다른 층의 후보, 다시 보기, 옛 판, 여러 번 시험한 후보는 세지 않는다.

    @doc: knowledge/semantic/design/Experiments.md#916-강화학습을-시작해도-되는지의-표시
    """
    ledgers.confirm("a", 1)
    ledgers.test("a", 1)
    ledgers.confirm("c", 2, passed=False)
    ledgers.confirm("d", 2, passed=None)
    ledgers.confirm("e", 2, kind="review")
    ledgers.confirm("f", 2, version=PORTFOLIO_CRITERIA.version + 1)
    ledgers.confirm("b", 2)
    # 앞 분기에 떨어진 뒤 다시 본 것.
    ledgers.test("b", 2, passed=False, changes={"failed_conditions": ["m"]}, day=NOW - timedelta(days=100))
    for letter in "bcdef0":
        ledgers.test(letter, 2)
        assert not ledgers.refresh()
    ledgers.confirm("1", 2)
    ledgers.test("1", 2)
    assert ledgers.refresh()


@pytest.mark.parametrize("which", ["one", "two", "holdout"])
def test_a_ledger_that_cannot_be_read_closes_training(ledgers: Ledgers, which: str) -> None:
    """세 장부 어느 것이든 읽을 수 없으면 표시를 지우고 그 오류를 낸다.

    @doc: knowledge/semantic/design/Experiments.md#916-강화학습을-시작해도-되는지의-표시
    """
    ledgers.accept()
    assert ledgers.refresh()
    folder = getattr(ledgers, which)
    ((folder / "2020Q1") if which == "holdout" else folder).mkdir(exist_ok=True)
    ((folder / "2020Q1") if which == "holdout" else folder).joinpath(f"{'9' * 64}.json").write_text("{")
    with pytest.raises(StorageError):
        ledgers.refresh()
    assert not ledgers.path.exists()


def test_dying_while_writing_keeps_the_old_mark(ledgers: Ledgers, monkeypatch: pytest.MonkeyPatch) -> None:
    """쓰다가 죽으면 앞의 표시가 그대로 남는다. 표시와 회차 기록은 확인으로 세지 않고, 모르는 파일도 아니다.

    @doc: knowledge/semantic/design/Experiments.md#8-테스트
    """
    ledgers.accept()
    assert ledgers.refresh()
    before = ledgers.path.read_bytes()

    def die(*_: object) -> None:
        raise KeyboardInterrupt

    with monkeypatch.context() as patch:
        patch.setattr("os.replace", die)
        with pytest.raises(KeyboardInterrupt):
            refresh_from_ledgers(ledgers.one, ledgers.two, ledgers.holdout, checked_at=NOW + timedelta(days=1))
    assert ledgers.path.read_bytes() == before and not [*ledgers.one.glob("*.tmp"), *ledgers.one.glob(".*.tmp")]
    ledger = ConfirmationLedger(ledgers.one)
    (ledgers.one / "trade_rounds.jsonl").write_text("{}\n")
    assert ledger.count() == len(ledger.attempts()) == 1
    ledger.require_known_files()
    ledgers.confirm("c", 1, passed=False)
    (ledgers.one / "other.json").write_text("{}")
    with pytest.raises(ValueError, match="unknown file"):
        ledger.require_known_files()


def test_training_needs_the_mark(tmp_path: Path) -> None:
    """표시가 두 층 모두 통과일 때만 지나고, 없거나 깨졌거나 앞날의 것이거나 링크면 까닭을 말하며 거절한다.

    @doc: knowledge/semantic/design/Experiments.md#8-테스트
    """
    folder = tmp_path / "ledger"
    folder.mkdir()
    path = folder / TRADE_GATE_FILE

    def refused(match: str, directory: Path | None = folder) -> None:
        with pytest.raises(TrainingNotAllowed, match=match):
            require_trade_gate(directory, now=NOW)

    refused("no folder", None)
    refused("does not exist")
    layer = {"passed": True, "evidence": "x"}
    good = {
        "format": "roboframework.trade-gate", "format_version": 1, "layer1": layer, "layer2": layer,
        "checked_at": NOW.isoformat(),
    }  # fmt: skip
    path.write_text(json.dumps(good))
    require_trade_gate(folder, now=NOW)
    for change, match in (
        ({"layer1": {"passed": False, "evidence": "x"}}, "no pass of layer1"),
        ({"layer2": {"passed": True, "evidence": " "}}, "no pass of layer2"),
        ({"layer2": {"passed": 1, "evidence": "x"}}, "cannot read"),
        ({"format_version": 2}, "cannot read"),
        ({"extra": 1}, "cannot read"),
        ({"checked_at": "2027-01-04T03:00:00"}, "cannot read"),
        ({"checked_at": (NOW + timedelta(minutes=6)).isoformat()}, "future"),
    ):
        path.write_text(json.dumps(good | change))
        refused(match)
    path.write_text("{")
    refused("cannot read")
    path.write_text(json.dumps(good))
    (tmp_path / "link").symlink_to(folder)
    refused("symbolic link", tmp_path / "link")


def test_a_folder_without_permission_is_refused_like_the_others(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """표시의 폴더에 들어갈 권한이 없어도 OSError가 아니라 다른 거절과 같은 예외다.

    @doc: knowledge/semantic/design/Experiments.md#916-강화학습을-시작해도-되는지의-표시
    """

    def denied(self: Path) -> bool:
        raise PermissionError(13, "Permission denied")

    # root로 돌리는 곳에서는 권한이 막히지 않으므로 오류를 흉내 낸다.
    monkeypatch.setattr(Path, "is_file", denied)
    with pytest.raises(TrainingNotAllowed, match="Permission denied"):
        require_trade_gate(tmp_path)
