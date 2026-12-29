"""실전 텔레그램의 로컬 보유 조회를 가짜 장부로 본다.

@doc: knowledge/semantic/design/Deploy.md#149-실전의-창구켤-때만
"""

import json
import os
import stat
import threading
from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from roboframework.api import reading
from roboframework.services import portfolio_snapshot
from roboframework.services.portfolio_snapshot import (
    LivePortfolioWriter,
    PortfolioRow,
    PortfolioSnapshot,
    read_live_portfolio,
)
from roboframework.services.trading import TradingLoop, TradingServiceSettings

_AT = datetime(2027, 1, 3, 23, 58, tzinfo=UTC)
_NOW = _AT + timedelta(days=1)


@pytest.fixture
def folders(tmp_path: Path) -> tuple[Path, Path]:
    """가짜 실전 계좌 폴더와 그 텔레그램 폴더.

    @doc: knowledge/semantic/design/Deploy.md#149-실전의-창구켤-때만
    """
    trading, telegram = tmp_path / "trading", tmp_path / "live-telegram"
    trading.mkdir()
    telegram.mkdir()
    (trading / "account.json").write_text('{"account_id":"fake-private-12345678"}', encoding="utf-8")
    return trading, telegram


def _record(mode: str, *, quantity: str = "7", at: datetime = _AT) -> dict:
    return {
        "type": "adopted",
        "baseline_equity": "500000",
        "snapshot": {
            "mode": mode,
            "taken_at": at.isoformat(),
            "balances": [{"currency": "KRW", "cash": "12345678", "available": "12345678"}],
            "positions": [{
                "instrument": {"market": "KR", "symbol": "005930", "asset_class": "stock"},
                "quantity": quantity,
                "average_price": "72500",
            }],
            "open_orders": [],
            "account_id": "fake-private-12345678",
            "path": "/fake/path",
        },
    }


def _journal(folder: Path, *records: dict) -> Path:
    path = folder / "journal.jsonl"
    path.write_text("".join(json.dumps(record) + "\n" for record in records), encoding="utf-8")
    return path


def _run_now(work: Callable[[], None]) -> None:
    work()


def test_live_portfolio_is_private_local_and_only_replays_a_changed_journal(
    folders: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    """마지막 조회만 보이고 새 조회가 없으면 시각과 파일이 그대로다.

    @doc: knowledge/semantic/design/Deploy.md#149-실전의-창구켤-때만
    """
    trading, telegram = folders
    newer = _AT + timedelta(hours=1)
    _journal(
        trading,
        _record("live"),
        {"type": "snapshot", "snapshot": _record("live", quantity="2.50", at=newer)["snapshot"]},
    )
    original = reading.read_journal
    reads = []

    def read(folder: Path) -> list[dict]:
        reads.append(folder)
        return original(folder)

    def no_market(*args) -> None:
        pytest.fail("the local portfolio opened a market source")

    monkeypatch.setattr(reading, "read_journal", read)
    monkeypatch.setattr(reading, "read_market", no_market)
    writer = LivePortfolioWriter(trading, telegram)
    writer.tick(_NOW, _run_now)
    path = telegram / "live_portfolio.json"
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert json.loads(path.read_text()) == {
        "version": 1, "as_of": newer.isoformat(), "positions": [{"symbol": "005930", "quantity": "2.5"}],
    }
    original_stamp = path.stat().st_ino, path.stat().st_mtime_ns
    writer.tick(_NOW + timedelta(days=1), _run_now)
    assert reads == [trading]
    assert read_live_portfolio(telegram) == PortfolioSnapshot(newer, (PortfolioRow("005930", "2.5"),))
    assert (path.stat().st_ino, path.stat().st_mtime_ns) == original_stamp

    _journal(trading, _record("live", quantity="13", at=_NOW))
    writer.tick(_NOW, _run_now)
    assert reads == [trading, trading]
    assert read_live_portfolio(telegram) == PortfolioSnapshot(_NOW, (PortfolioRow("005930", "13"),))


def test_empty_live_holdings_are_distinct_from_no_saved_snapshot(folders: tuple[Path, Path]) -> None:
    """저장 조회 전과 보유가 없는 계좌의 응답을 가른다.

    @doc: knowledge/semantic/design/Deploy.md#149-실전의-창구켤-때만
    """
    trading, telegram = folders
    writer = LivePortfolioWriter(trading, telegram)
    writer.tick(_NOW, _run_now)
    assert read_live_portfolio(telegram) is None
    empty = _record("live")
    empty["snapshot"]["positions"] = []
    _journal(trading, empty)
    writer.tick(_NOW, _run_now)
    assert read_live_portfolio(telegram) == PortfolioSnapshot(_AT, ())


@pytest.mark.parametrize(
    "bad_source", ["missing", "bad json", "no live marker", "paper marker", "paper", "paper adoption", "linked"],
)
def test_an_unsafe_source_withdraws_the_previous_projection(folders: tuple[Path, Path], bad_source: str) -> None:
    """모의·깨진·다른 곳의 장부를 마지막 실전 조회라고 보이지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#149-실전의-창구켤-때만
    """
    trading, telegram = folders
    journal = _journal(trading, _record("live"))
    writer = LivePortfolioWriter(trading, telegram)
    writer.tick(_NOW, _run_now)
    assert read_live_portfolio(telegram) is not None
    if bad_source == "missing":
        journal.unlink()
    elif bad_source == "bad json":
        journal.write_text("not json\n")
    elif bad_source == "no live marker":
        (trading / "account.json").unlink()
    elif bad_source == "paper marker":
        (trading / "kis_orders.json").touch()
    elif bad_source == "paper":
        _journal(trading, _record("live"), {"type": "snapshot", "snapshot": _record("paper")["snapshot"]})
    elif bad_source == "paper adoption":
        _journal(trading, _record("paper"), {"type": "snapshot", "snapshot": _record("live")["snapshot"]})
    else:
        outside = trading.parent / "external.jsonl"
        journal.rename(outside)
        journal.symlink_to(outside)
    writer.tick(_NOW, _run_now)
    assert read_live_portfolio(telegram) is None


def test_a_journal_changed_during_read_is_retried_without_publishing_old_rows(
    folders: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    """기록이 바뀐 동안 읽은 결과를 버리고 다음 바퀴에 새 기록을 쓴다.

    @doc: knowledge/semantic/design/Deploy.md#149-실전의-창구켤-때만
    """
    trading, telegram = folders
    _journal(trading, _record("live"))
    original = reading.read_journal

    def read_then_change(folder: Path) -> list[dict]:
        first = original(folder)
        _journal(trading, _record("live", quantity="20", at=_NOW))
        return first

    writer = LivePortfolioWriter(trading, telegram)
    with monkeypatch.context() as patch:
        patch.setattr(reading, "read_journal", read_then_change)
        writer.tick(_NOW, _run_now)
    assert read_live_portfolio(telegram) is None
    writer.tick(_NOW, _run_now)
    assert read_live_portfolio(telegram) == PortfolioSnapshot(_NOW, (PortfolioRow("005930", "20"),))


@pytest.mark.parametrize("problem", ["file link", "folder link", "pipe", "oversize", "bad JSON", "naive", "raw row"])
def test_reader_refuses_unsafe_projection(tmp_path: Path, problem: str) -> None:
    """링크, 특수 파일, 큰 파일, 알 수 없는 모양을 봇에 넘기지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#149-실전의-창구켤-때만
    """
    folder = tmp_path / "live"
    folder.mkdir()
    path = folder / "live_portfolio.json"
    data = {"version": 1, "as_of": _AT.isoformat(), "positions": [{"symbol": "005930", "quantity": "7"}]}
    if problem == "file link":
        target = tmp_path / "outside.json"
        target.write_text(json.dumps(data))
        path.symlink_to(target)
    elif problem == "folder link":
        path.write_text(json.dumps(data))
        link = tmp_path / "outside"
        link.symlink_to(folder, target_is_directory=True)
        folder = link
    elif problem == "pipe":
        os.mkfifo(path)
    elif problem == "oversize":
        path.write_bytes(b" " * (1024 * 1024 + 1))
    elif problem == "bad JSON":
        path.write_bytes(b"[" * 2_000)
    else:
        if problem == "naive":
            data["as_of"] = "2027-01-04T00:00:00"
        else:
            data["positions"][0]["account"] = "fake-12345678"
        path.write_text(json.dumps(data))
    with pytest.raises((OSError, ValueError)):
        read_live_portfolio(folder)


def test_only_the_live_trading_loop_queues_the_projection(
    folders: tuple[Path, Path], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """실전 매매의 읽기 전용 보유 게시가 실패해도 원래 매매 단계는 이어진다.

    @doc: knowledge/semantic/design/Deploy.md#149-실전의-창구켤-때만
    """
    trading, telegram = folders
    other_folder = tmp_path / "paper-telegram"
    other_folder.mkdir()
    holiday_file = tmp_path / "holidays.json"
    holiday_file.write_text('{"2027": []}')
    _journal(trading, _record("live"))
    settings = TradingServiceSettings(
        trading_dir=trading, targets_dir=tmp_path, risk_settings=tmp_path / "risk.toml",
        telegram_dir=telegram, holidays_file=holiday_file, account="live",
    )
    work = []
    steps = []

    def no_command(*args) -> None:
        pytest.fail("the portfolio asked for a trading command")

    live = TradingLoop(settings, no_command, threading.Event(), clock=lambda: _NOW, background=work.append, environ={})
    paper = TradingLoop(
        replace(settings, account="paper", telegram_dir=other_folder), no_command, threading.Event(),
        clock=lambda: _NOW, background=work.append, environ={},
    )
    for loop in (live, paper):
        monkeypatch.setattr(loop, "_trade", lambda *args: steps.append("trade"))
    paper.tick()
    assert not work and not list(other_folder.iterdir())
    live.tick()
    live.tick()
    (publish,) = work
    assert steps == ["trade"] * 3 and read_live_portfolio(telegram) is None
    publish()
    assert read_live_portfolio(telegram) == PortfolioSnapshot(_AT, (PortfolioRow("005930", "7"),))

    def broken(*args) -> None:
        raise OSError("fake outbox error")

    _journal(trading, _record("live", quantity="8"))
    monkeypatch.setattr(portfolio_snapshot, "_write_private", broken)
    live.tick()
    work[-1]()
    assert steps == ["trade"] * 4 and read_live_portfolio(telegram) is None
