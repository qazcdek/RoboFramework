"""실전 매매 서비스의 허가·장부 연동(`live_permit_decision`) 단위 시험.

@doc: knowledge/semantic/design/Deploy.md#1315-실전-매매-서비스의-글과-답아직-뜨지-않음
"""

import json
from datetime import date, datetime, time
from decimal import Decimal
from pathlib import Path
from zoneinfo import ZoneInfo

from roboframework.services.market_days import MarketCalendar
from roboframework.services.trading_live import live_permit_decision
from roboframework.trading.bundle_month import Bundle
from roboframework.trading.live_guard import PermitLevel
from roboframework.trading.live_ledger import enter_change, open_ledger, plan_change, pointer_digest
from roboframework.trading.live_permit import CONFIRMATIONS, PERMIT_DIR_ENV, write_permit
from roboframework.trading.live_release import LIVE_RELEASE

_SEOUL = ZoneInfo("Asia/Seoul")
_IMAGE = "sha256:" + "a" * 64
_CHECK = "b" * 64


def _make_calendar(path: Path) -> MarketCalendar:
    path.write_text(json.dumps({"2027": {"holidays": []}}), encoding="utf-8")
    return MarketCalendar(path)


def _permit(folder: Path, level: PermitLevel, *, until: date, at: datetime) -> None:
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    folder.chmod(0o700)
    confirmed = [{"name": name, "at": at.isoformat(), "note": "ok"} for name in CONFIRMATIONS[level]]
    write_permit(
        folder,
        level=level,
        check=_CHECK,
        max_account_value=Decimal(3_600_000),
        until=until,
        release=LIVE_RELEASE,
        image=_IMAGE,
        confirmed=confirmed,
        reason="test",
        at=at,
    )


def _enter_bundle(ledger: Path, first_day: date, at: datetime) -> None:
    ledger.mkdir(mode=0o700, parents=True, exist_ok=True)
    open_ledger(ledger, at=at)
    bundle = Bundle.from_document(
        {
            "experiment_id": "1" * 64,
            "rule": "equal_weight",
            "trial": 1,
            "choices": [{"strategy": "rank", "params": {"count": 20}}],
            "setting": {"rule": "equal_weight"},
        }
    )
    pointer = {"changed_at": at.isoformat(), "rule": {"allocation_trial": 1, "setting_id": "set-1"}}
    planned = plan_change(
        ledger,
        bundle=bundle,
        first_day=first_day,
        pointer=pointer_digest(pointer),
        by="command",
        at=at,
        month="2027-02",
    )
    enter_change(ledger, planned.number, at=at)


def test_unset_permit_dir_keeps_asking_without_refusal(tmp_path: Path) -> None:
    """허가 폴더가 없는 환경(기존 시험 호환)은 거절 없이 매일 묻는 안전 기본값을 돌려준다.

    @doc: knowledge/semantic/design/Deploy.md#1315-실전-매매-서비스의-글과-답아직-뜨지-않음
    """
    calendar = _make_calendar(tmp_path / "holidays.json")
    now = datetime(2027, 3, 2, 8, 0, tzinfo=_SEOUL)
    decision = live_permit_decision({}, now, date(2027, 3, 2), calendar)
    assert decision.approval_needed is True
    assert decision.refusal is None


def test_expired_permit_refuses_with_period_reason(tmp_path: Path) -> None:
    """기간이 끝난 허가는 요청 전에 거절 까닭(허가 기간 종료)을 돌려준다.

    @doc: knowledge/semantic/design/Deploy.md#1315-실전-매매-서비스의-글과-답아직-뜨지-않음
    """
    calendar = _make_calendar(tmp_path / "holidays.json")
    permit_dir = tmp_path / "permit"
    at = datetime(2027, 3, 2, 7, 0, tzinfo=_SEOUL)
    _permit(permit_dir, PermitLevel.RUN, until=date(2027, 3, 2), at=at)
    decision = live_permit_decision(
        {PERMIT_DIR_ENV: str(permit_dir)},
        datetime.combine(date(2027, 3, 3), time(8, 0), tzinfo=_SEOUL),
        date(2027, 3, 3),
        calendar,
    )
    assert decision.approval_needed is True
    assert decision.refusal is not None and "허가" in decision.refusal and "2027-03-02" in decision.refusal


def test_sell_permit_skips_approval(tmp_path: Path) -> None:
    """sell 허가는 승인을 묻지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#1315-실전-매매-서비스의-글과-답아직-뜨지-않음
    """
    calendar = _make_calendar(tmp_path / "holidays.json")
    permit_dir = tmp_path / "permit"
    at = datetime(2027, 3, 2, 7, 0, tzinfo=_SEOUL)
    _permit(permit_dir, PermitLevel.SELL, until=date(2027, 3, 10), at=at)
    decision = live_permit_decision({PERMIT_DIR_ENV: str(permit_dir)}, at, date(2027, 3, 2), calendar)
    assert decision.approval_needed is False
    assert decision.refusal is None


def test_run_permit_asks_first_three_trading_days_then_runs_without_asking(tmp_path: Path) -> None:
    """run 허가는 묶음이 바뀐 뒤 세 거래일까지 묻고, 넷째 거래일부터는 묻지 않는다.

    @doc: knowledge/semantic/design/Deploy.md#1315-실전-매매-서비스의-글과-답아직-뜨지-않음
    """
    calendar = _make_calendar(tmp_path / "holidays.json")
    permit_dir = tmp_path / "permit"
    ledger_dir = tmp_path / "ledger"
    at = datetime(2027, 3, 1, 20, 0, tzinfo=_SEOUL)
    _permit(permit_dir, PermitLevel.RUN, until=date(2027, 4, 1), at=at)
    _enter_bundle(ledger_dir, date(2027, 3, 2), at)
    env = {PERMIT_DIR_ENV: str(permit_dir), "ROBOFRAMEWORK_LIVE_LEDGER_DIR": str(ledger_dir)}

    for idx, day in enumerate((date(2027, 3, 2), date(2027, 3, 3), date(2027, 3, 4)), start=1):
        decision = live_permit_decision(env, datetime.combine(day, time(8, 0), tzinfo=_SEOUL), day, calendar)
        assert decision.approval_needed is True
        assert decision.refusal is None
        assert decision.changed_day == idx

    day4 = date(2027, 3, 5)
    decision4 = live_permit_decision(env, datetime.combine(day4, time(8, 0), tzinfo=_SEOUL), day4, calendar)
    assert decision4.approval_needed is False
    assert decision4.refusal is None
