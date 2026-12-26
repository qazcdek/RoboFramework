"""강화학습을 시작해도 되는지의 표시.

@doc: knowledge/semantic/design/Experiments.md#8-테스트
"""

import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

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
    refresh_trade_gate,
    require_trade_gate,
)
from roboframework.storage import StorageError

NOW = datetime(2027, 1, 4, 3, tzinfo=UTC)


def _confirm(ledger: ConfirmationLedger, letter: str, *, passed: bool, version: int = CRITERIA.version) -> None:
    attempt = ConfirmationAttempt(
        candidate_id=letter * 64, settings_id="settings", criteria_version=version, model_sha256="f" * 64,
        early_data=None, delisted_sha256=None, started_at=NOW,
    )  # fmt: skip
    ledger.begin(attempt)
    ledger.finish(replace(attempt, passed=passed, gates={}))


def test_the_mark_needs_a_pass_in_both_layers(tmp_path: Path) -> None:
    """둘 다 통과한 것이 있을 때만 쓰고, 통과가 없어지면 지운다.

    @doc: knowledge/semantic/design/Experiments.md#8-테스트
    """
    ledger = ConfirmationLedger(tmp_path)
    path = tmp_path / TRADE_GATE_FILE
    assert not refresh_trade_gate(ledger, ["x"], checked_at=NOW)
    _confirm(ledger, "a", passed=False)
    assert not refresh_trade_gate(ledger, ["x"], checked_at=NOW) and not path.exists()
    _confirm(ledger, "b", passed=True)
    assert not refresh_trade_gate(ledger, [], checked_at=NOW) and not path.exists()
    assert refresh_trade_gate(ledger, ["second", "first", "first"], checked_at=NOW)
    assert json.loads(path.read_text(encoding="utf-8")) == {
        "format": "roboframework.trade-gate",
        "format_version": 1,
        "layer1": {"passed": True, "evidence": "b" * 64},
        "layer2": {"passed": True, "evidence": "first, second"},
        "checked_at": NOW.isoformat(),
    }
    assert not refresh_trade_gate(ledger, [], checked_at=NOW + timedelta(days=1))
    assert not path.exists()


def test_the_mark_is_not_a_confirmation(tmp_path: Path) -> None:
    """표시와 회차 기록은 장부의 기록으로 세지 않고, 모르는 파일로 거절하지도 않는다.

    @doc: knowledge/semantic/design/Experiments.md#8-테스트
    """
    ledger = ConfirmationLedger(tmp_path)
    _confirm(ledger, "b", passed=True)
    refresh_trade_gate(ledger, ["x"], checked_at=NOW)
    (tmp_path / "trade_rounds.jsonl").write_text("{}\n")
    assert ledger.count() == len(ledger.attempts()) == 1
    ledger.require_known_files()
    _confirm(ledger, "c", passed=False)
    (tmp_path / "other.json").write_text("{}")
    with pytest.raises(ValueError, match="unknown file"):
        ledger.require_known_files()


def test_a_broken_ledger_takes_the_mark_away(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """장부를 읽을 수 없으면 표시를 지우고, 쓰다가 죽으면 앞의 표시가 그대로 남는다.

    @doc: knowledge/semantic/design/Experiments.md#8-테스트
    """
    ledger = ConfirmationLedger(tmp_path)
    _confirm(ledger, "b", passed=True)
    refresh_trade_gate(ledger, ["x"], checked_at=NOW)
    path = tmp_path / TRADE_GATE_FILE
    before = path.read_bytes()

    def die(*_: object) -> None:
        raise KeyboardInterrupt

    with monkeypatch.context() as patch:
        patch.setattr("os.replace", die)
        with pytest.raises(KeyboardInterrupt):
            refresh_trade_gate(ledger, ["y"], checked_at=NOW)
    assert path.read_bytes() == before and not list(tmp_path.glob("*.tmp")) and not list(tmp_path.glob(".*.tmp"))
    (tmp_path / f"{'d' * 64}.json").write_text("{")
    with pytest.raises(StorageError):
        refresh_trade_gate(ledger, ["x"], checked_at=NOW)
    assert not path.exists()
    for wrong in ("x", [""], [1]):
        with pytest.raises(ValueError, match="layer2_passed"):
            refresh_trade_gate(ledger, wrong, checked_at=NOW)  # type: ignore[arg-type]


def test_only_a_pass_by_the_present_criteria_counts(tmp_path: Path) -> None:
    """옛 기준의 판으로 통과한 1층의 기록은 세지 않는다.

    @doc: knowledge/semantic/design/Experiments.md#8-테스트
    """
    ledger = ConfirmationLedger(tmp_path)
    _confirm(ledger, "b", passed=True, version=CRITERIA.version + 1)
    assert not refresh_trade_gate(ledger, ["x"], checked_at=NOW)
    assert refresh_trade_gate(
        ledger, ["x"], checked_at=NOW, criteria=replace(CRITERIA, version=CRITERIA.version + 1)
    )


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


def test_the_mark_needs_passes_of_the_current_versions_in_both_ledgers(tmp_path: Path) -> None:
    """두 장부 모두 지금 판으로 통과한 확인만 센다. 다시 보기는 세지 않고, 2층 장부가 깨지면 표시를 지운다.

    @doc: knowledge/semantic/design/Experiments.md#916-강화학습을-시작해도-되는지의-표시
    """
    now = datetime(2026, 12, 26, tzinfo=UTC)
    common = {
        "settings_id": "s", "model_sha256": "b" * 64, "early_data": {}, "delisted_sha256": None, "started_at": now,
        "passed": True, "gates": {},
    }  # fmt: skip
    one, two = tmp_path / "one", tmp_path / "two"

    def put(folder: Path, attempt: ConfirmationAttempt) -> bool:
        ledger = ConfirmationLedger(folder, record=type(attempt))
        ledger.begin(replace(attempt, passed=None, gates=None))
        ledger.finish(attempt)
        return refresh_from_ledgers(one, two, checked_at=now)

    def portfolio(letter: str, version: int, kind: str) -> ConfirmationAttempt:
        return PortfolioConfirmationAttempt(
            candidate_id=letter * 64, criteria_version=version, portfolio={"kind": kind}, **common
        )

    assert not refresh_from_ledgers(one, two, checked_at=now)
    assert not put(one, ConfirmationAttempt(candidate_id="a" * 64, criteria_version=CRITERIA.version, **common))
    assert not put(two, portfolio("b", PORTFOLIO_CRITERIA.version + 1, "confirmation"))
    assert not put(two, portfolio("c", PORTFOLIO_CRITERIA.version, "review"))
    assert put(two, portfolio("d", PORTFOLIO_CRITERIA.version, "confirmation"))
    require_trade_gate(one, now=now)
    assert "b" * 64 not in (one / TRADE_GATE_FILE).read_text(encoding="utf-8")
    (two / f"{'e' * 64}.json").write_text("{", encoding="utf-8")
    with pytest.raises(StorageError):
        refresh_from_ledgers(one, two, checked_at=now)
    assert not (one / TRADE_GATE_FILE).exists()
