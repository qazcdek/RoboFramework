"""미국 모의 보유 저장본의 발행, 검증, 다시 읽기.

@doc: knowledge/semantic/design/EngineApi.md#2311-경로
"""

import json
import os
import stat
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest

from roboframework.broker.kis_us import KisUsHolding, KisUsHoldingsSnapshot
from roboframework.trading import paper_holdings
from roboframework.trading.paper_holdings import (
    US_PAPER_HOLDINGS_FILE,
    publish_us_paper_holdings,
    read_us_paper_holdings,
)

NOW = datetime(2027, 1, 4, 19, tzinfo=UTC)


def _position(**changes: object) -> KisUsHolding:
    return KisUsHolding(**({
        "symbol": "ABC",
        "name": "미국 주식",
        "exchange": "NASD",
        "quantity": Decimal("1.2500"),
        "average_price_usd": Decimal("100"),
        "price_usd": Decimal("200"),
        "value_usd": Decimal("250.00"),
    } | changes))


def _snapshot(*positions: KisUsHolding, at: datetime = NOW) -> KisUsHoldingsSnapshot:
    return KisUsHoldingsSnapshot(started_at=at - timedelta(seconds=2), finished_at=at, positions=positions)


def test_round_trip_is_private_and_keeps_only_supported_fields(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/EngineApi.md#2311-경로"""
    other = _position(symbol="XYZ", exchange="NYSE", name=None, value_usd=None)
    source = _snapshot(other, _position())
    saved = publish_us_paper_holdings(tmp_path, lambda: source)
    path = tmp_path / US_PAPER_HOLDINGS_FILE
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert read_us_paper_holdings(tmp_path) == saved
    assert saved.started_at == source.started_at and saved.finished_at == source.finished_at
    assert json.loads(path.read_text())["positions"] == [
        {"symbol": "ABC", "name": "미국 주식", "exchange": "NASD", "quantity": "1.2500", "value_usd": "250.00"},
        {"symbol": "XYZ", "name": None, "exchange": "NYSE", "quantity": "1.2500", "value_usd": None},
    ]
    assert saved.positions[0].average_price_usd is None and saved.positions[0].price_usd is None
    after = _snapshot(at=NOW + timedelta(seconds=1))
    assert publish_us_paper_holdings(tmp_path, lambda: after) == after
    assert read_us_paper_holdings(tmp_path) == after


def test_duplicate_clock_is_idempotent_and_older_data_is_rejected(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/EngineApi.md#2311-경로"""
    first = publish_us_paper_holdings(tmp_path, lambda: _snapshot(_position()))
    path = tmp_path / US_PAPER_HOLDINGS_FILE
    original = path.read_bytes()
    inode = path.stat().st_ino
    assert publish_us_paper_holdings(tmp_path, lambda: _snapshot()) == first
    assert path.stat().st_ino == inode
    with pytest.raises(ValueError, match="older"):
        publish_us_paper_holdings(tmp_path, lambda: _snapshot(at=NOW - timedelta(seconds=1)))
    assert read_us_paper_holdings(tmp_path) == first and path.read_bytes() == original


@pytest.mark.parametrize("kind", ["missing_folder", "symlink_folder", "file_folder", "symlink", "directory", "fifo"])
def test_unsafe_destination_is_rejected_before_read(tmp_path: Path, kind: str) -> None:
    """@doc: knowledge/semantic/design/EngineApi.md#2311-경로"""
    folder = tmp_path / "account"
    outside = tmp_path / "outside"
    outside.mkdir()
    if kind == "symlink_folder":
        folder.symlink_to(outside, target_is_directory=True)
    elif kind == "file_folder":
        folder.touch()
    elif kind != "missing_folder":
        folder.mkdir()
        target = folder / US_PAPER_HOLDINGS_FILE
        if kind == "symlink":
            target.symlink_to(outside / "nonexistent")
        elif kind == "directory":
            target.mkdir()
        else:
            os.mkfifo(target)

    def unexpected() -> KisUsHoldingsSnapshot:
        pytest.fail("called a broker for an unsafe destination")

    with pytest.raises(OSError):
        publish_us_paper_holdings(folder, unexpected)
    assert not list(outside.iterdir())


@pytest.mark.parametrize("failure", ["read", "amount", "size", "replace"])
def test_failed_update_keeps_last_success(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failure: str) -> None:
    """@doc: knowledge/semantic/design/EngineApi.md#2311-경로"""
    first = publish_us_paper_holdings(tmp_path, lambda: _snapshot(_position()))
    path = tmp_path / US_PAPER_HOLDINGS_FILE
    original = path.read_bytes()

    def unavailable() -> None:
        raise OSError("unavailable")

    def fetch() -> KisUsHoldingsSnapshot:
        if failure == "read":
            unavailable()
        changes = {}
        if failure == "amount":
            changes["quantity"] = Decimal("1e100000000")
        elif failure == "size":
            changes["name"] = "가" * 400_000
        return _snapshot(_position(**changes), at=NOW + timedelta(seconds=1))

    if failure == "replace":
        monkeypatch.setattr(paper_holdings.os, "replace", lambda *_args, **_kwargs: unavailable())
    with pytest.raises((OSError, ValueError), match="unavailable|amount|too large"):
        publish_us_paper_holdings(tmp_path, fetch)
    assert path.read_bytes() == original and read_us_paper_holdings(tmp_path) == first
    assert not list(tmp_path.glob("*.tmp"))


def test_valid_snapshot_recovers_a_broken_regular_file(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/EngineApi.md#2311-경로"""
    path = tmp_path / US_PAPER_HOLDINGS_FILE
    path.write_text('{"version": 1,')
    with pytest.raises(ValueError):
        read_us_paper_holdings(tmp_path)
    expected = _snapshot()
    assert publish_us_paper_holdings(tmp_path, lambda: expected) == read_us_paper_holdings(tmp_path) == expected


def test_concurrent_update_does_not_start_second_read(tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/EngineApi.md#2311-경로"""
    def unexpected() -> KisUsHoldingsSnapshot:
        pytest.fail("called a second broker lookup while the folder was locked")

    def fetch() -> KisUsHoldingsSnapshot:
        with pytest.raises(BlockingIOError):
            publish_us_paper_holdings(tmp_path, unexpected)
        return _snapshot()

    assert publish_us_paper_holdings(tmp_path, fetch) == _snapshot()
    after = _snapshot(at=NOW + timedelta(seconds=1))
    assert publish_us_paper_holdings(tmp_path, lambda: after) == after
