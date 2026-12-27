"""실전에서만 보는 검사의 단위 테스트. 가짜 증권사와 지어낸 폴더로 명령을 바로 부른다. 진짜 계좌는 부르지 않는다.

@doc: knowledge/semantic/design/EngineTrading.md#82-실전에서만-보는-것
"""

import hashlib
import inspect
import json
import os
from dataclasses import replace
from datetime import date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest

from roboframework.allocation import ZeroCostModel
from roboframework.broker import AccountMode, OrderSide
from roboframework.risk import RiskGate
from roboframework.trading import OrderJournal, OrderRunner, cli
from roboframework.trading.accounts import AccountPaths
from roboframework.trading.auto_switch import AutoSwitch, AutoSwitchError, read_auto_switch, set_auto_switch
from roboframework.trading.live_access import LEAVE_REQUEST_FILE, LiveAccess
from roboframework.trading.live_guard import LiveGuard, LiveInputs, LivePermitError, PermitLevel, live_request_id
from roboframework.trading.runner import RunStatus

KST = "+09:00"
OPEN = datetime.fromisoformat(f"2026-12-24T09:00:00{KST}")
MINUTE, SECOND = timedelta(minutes=1), timedelta(seconds=1)


@pytest.fixture
def live(make_world, targets):
    """받아들이기를 마친 실전 계좌와 그날의 목표. 허가는 run이고 묶음은 오래된 것이라 승인이 필요 없다.

    @doc: knowledge/semantic/design/EngineTrading.md#11-테스트
    """
    world = make_world("live", "live", AccountMode.LIVE)
    world.begin()
    world.day = targets(account="live")
    world.digest = hashlib.sha256(Path(world.day).read_bytes()).hexdigest()
    world.reads, world.lines = world.broker.reads, world.journal()

    def refused(*extra: str, now: datetime = OPEN, code: int = 1) -> str:
        assert world.run("run", "--targets", world.day, *extra, now=now) == code
        assert world.broker.reads == world.reads and world.broker.placed == [] and world.journal() == world.lines
        return world.last()["message"] if world.paths.last_result_file.exists() else ""

    def approve(request: dict | None = None, answer: dict | None = None, name: str | None = None) -> None:
        request_id = name or live_request_id(date(2026, 12, 24), world.digest)
        asked = {
            "format": "roboframework.live-request", "format_version": 1, "request_id": request_id, "account": "live",
            "day": "2026-12-24", "targets_sha256": world.digest,
            "asked_at": f"2026-12-24T08:00:00{KST}", "expires_at": f"2026-12-24T09:00:00{KST}",
        }  # fmt: skip
        given = {"request_id": request_id, "decision": "approved", "expired": False,
                 "answered_at": f"2026-12-24T08:10:00{KST}"}  # fmt: skip
        folder = Path(world.env["ROBOFRAMEWORK_TELEGRAM_DIR"]) / "answers"
        for path, content in (
            (world.paths.live_request_file(request_id), asked | (request or {})),
            (folder / f"{request_id}.json", given | (answer or {})),
        ):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(content), encoding="utf-8")

    world.refused, world.approve = refused, approve
    world.level = lambda level: setattr(world.live, "permit", replace(world.live.permit, level=level))
    return world


def test_everything_in_place_runs_once(live) -> None:
    """모두 갖추면 돈다. 같은 날 두 번째는 이름이 다른 회차가 앞서 있었어도 돌지 않는다.

    @doc: knowledge/semantic/design/EngineTrading.md#82-실전에서만-보는-것
    """
    assert live.run("run", "--targets", live.day, "--dry-run") == 0  # 시험 회차는 그날의 한 번이 아니다
    assert live.run("run", "--targets", live.day) == 0
    assert len(live.broker.placed) == 2 and live.last()["account"] == "live"
    assert live.run("run", "--targets", live.day) == 0
    assert live.last()["status"] == "already_ran" and len(live.broker.placed) == 2


def test_a_run_of_another_name_or_a_failed_one_is_the_run_of_the_day(live) -> None:
    """@doc: knowledge/semantic/design/EngineTrading.md#82-실전에서만-보는-것"""
    journal = OrderJournal(live.paths.folder)
    with journal.lock():
        journal.append("run_started", at=OPEN, run="2026-12-24-other", day="2026-12-24")
        journal.append("run_finished", at=OPEN, run="2026-12-24-other", status="broker_error", placed=0)
    live.lines = live.journal()
    assert "2026-12-24-other already started" in live.refused(code=0)
    assert live.last()["run_id"] is None


def test_no_permit_or_outside_its_days(live, capsys: pytest.CaptureFixture[str]) -> None:
    """허가가 없거나 기간 밖이면 조회만 하는 명령도 증권사 연결을 만들기 앞에 멈춘다.

    @doc: knowledge/semantic/design/EngineTrading.md#82-실전에서만-보는-것
    """
    good = live.live.permit
    for permit in (None, replace(good, first=date(2026, 12, 25)), replace(good, until=date(2026, 12, 23))):
        live.live.permit = permit
        live.refused()
        live.refused("--dry-run")
        assert live.run("adopt") == 1 and live.run("fills") == 1
        assert "live permit" in capsys.readouterr().err
        assert live.broker.reads == live.reads and live.journal() == live.lines
    live.live.permit = replace(good, first=date(2026, 12, 24), until=date(2026, 12, 24))
    assert live.run("run", "--targets", live.day) == 0


def test_name_and_adjust_are_refused(live, tmp_path: Path) -> None:
    """@doc: knowledge/semantic/design/EngineTrading.md#82-실전에서만-보는-것"""
    adjust = tmp_path / "adjust.json"
    adjust.write_text("{}", encoding="utf-8")
    for extra in (("--name", "later"), ("--name", "daily"), ("--adjust", str(adjust), "--dry-run"),
                  ("--adjust", str(adjust), "--adjust-sha256", "0" * 64)):  # fmt: skip
        live.refused(*extra, code=2)


def test_read_permit_only_tries(live) -> None:
    """@doc: knowledge/semantic/design/EngineTrading.md#82-실전에서만-보는-것"""
    live.level(PermitLevel.READ)
    assert "only allows reading" in live.refused()
    assert live.run("run", "--targets", live.day, "--dry-run") == 0
    assert live.broker.placed == [] and live.journal() == live.lines


def test_ask_needs_the_answer_of_the_day(live) -> None:
    """승인이 없으면 거절하고, 있으면 돈다. 시험 회차는 승인도 시간대도 보지 않는다.

    @doc: knowledge/semantic/design/EngineTrading.md#82-실전에서만-보는-것
    """
    live.level(PermitLevel.ASK)
    assert "no readable approval request" in live.refused()
    assert live.run("run", "--targets", live.day, "--dry-run", now=OPEN - timedelta(hours=1)) == 0
    live.approve()
    assert live.run("run", "--targets", live.day) == 0 and len(live.broker.placed) == 2


@pytest.mark.parametrize(
    ("request_change", "answer_change"),
    [
        ({"account": "paper"}, {}),
        ({"day": "2026-12-23"}, {}),
        ({"targets_sha256": "앞 여덟 자만 같은 것"}, {}),
        ({"request_id": "live-trade-2026-12-24-00000000"}, {}),
        ({"format_version": 2}, {}),
        ({"asked_at": "2026-12-24T08:00:00"}, {}),
        ({"asked_at": f"2026-12-24T08:10:01{KST}"}, {}),
        ({"expires_at": f"2026-12-24T08:10:00{KST}"}, {}),
        ({}, {"decision": "rejected"}),
        ({}, {"expired": True}),
        ({}, {"request_id": "live-trade-2026-12-23-00000000"}),
        ({}, {"answered_at": "어제"}),
        ({"expires_at": f"2026-12-24T10:00:00{KST}"}, {"answered_at": f"2026-12-24T09:00:01{KST}"}),
    ],
)
def test_a_wrong_request_or_answer_is_no_approval(live, request_change: dict, answer_change: dict) -> None:
    """요청의 칸과 답의 때를 하나씩 틀리게 한다. 마지막은 지금보다 뒤의 답이다.

    @doc: knowledge/semantic/design/EngineTrading.md#82-실전에서만-보는-것
    """
    if "targets_sha256" in request_change:
        request_change = {"targets_sha256": live.digest[:8] + "0" * 56}
    live.level(PermitLevel.ASK)
    live.approve(request_change, answer_change)
    live.refused()


def test_an_answer_nested_too_deeply_is_refused(live) -> None:
    """읽다 멈추는 답 파일도 까닭을 남기고 거절한다.

    @doc: knowledge/semantic/design/EngineTrading.md#82-실전에서만-보는-것
    """
    live.level(PermitLevel.ASK)
    live.approve()
    (answer,) = (Path(live.env["ROBOFRAMEWORK_TELEGRAM_DIR"]) / "answers").glob("*.json")
    answer.write_text("[" * 100_000, encoding="utf-8")
    assert "nested too deeply" in live.refused()


def test_the_run_of_the_day_is_spent_by_the_switch_but_not_by_a_refusal(live) -> None:
    """꺼진 스위치로 끝난 회차는 그날의 한 번이다. 다시 켜도 그날은 돌지 않는다.

    @doc: knowledge/semantic/design/EngineTrading.md#82-실전에서만-보는-것
    """
    switch = live.paths.auto_trading_file.read_text(encoding="utf-8")
    live.paths.auto_trading_file.unlink()
    assert live.run("run", "--targets", live.day) == 4
    live.paths.auto_trading_file.write_text(switch, encoding="utf-8")
    assert live.run("run", "--targets", live.day) == 0
    assert live.last()["status"] == "already_ran" and live.broker.placed == []


def test_other_targets_need_another_answer(live, targets) -> None:
    """승인한 뒤 목표가 바뀌면 그 승인은 듣지 않는다. 답의 폴더가 없어도 승인이 아니다.

    @doc: knowledge/semantic/design/EngineTrading.md#82-실전에서만-보는-것
    """
    live.level(PermitLevel.ASK)
    live.approve()
    approved, live.day = live.day, targets(account="live", attempt=8)
    live.refused()
    live.day = approved
    del live.env["ROBOFRAMEWORK_TELEGRAM_DIR"]
    assert "no answer" in live.refused()


def test_run_asks_for_three_trading_days_after_a_change(live) -> None:
    """바뀐 날을 넣어 세 거래일은 승인을 받고 넷째 날부터 묻지 않는다. 모르면 거절한다. 주말은 세지 않는다.

    @doc: knowledge/semantic/design/EngineTrading.md#82-실전에서만-보는-것
    """
    for since in (date(2026, 12, 24), date(2026, 12, 22)):
        live.live.since = since
        assert "approval request" in live.refused()
    for since in (None, date(2026, 12, 25)):
        live.live.since = since
        assert "bundle is unknown" in live.refused()
    live.live.since = date(2026, 12, 21)
    assert live.run("run", "--targets", live.day) == 0

    guard = LiveGuard.from_env(live.paths, replace(live.answers(), bundle_since=lambda: date(2026, 12, 18)), live.env)
    asks = {
        day: guard.refusal(now=OPEN.replace(day=day), targets_sha256="a" * 64, cash_only=False, dry_run=False)
        for day in (21, 22, 23)
    }
    assert "approval" in asks[21] and "approval" in asks[22] and asks[23] is None  # 18(금), 21, 22


def test_sell_permit_sells_without_asking(live, targets) -> None:
    """팔기만 하는 허가는 현금 목표를 묻지 않고 판다. 주식이 든 목표는 거절한다.

    @doc: knowledge/semantic/design/EngineTrading.md#82-실전에서만-보는-것
    """
    live.level(PermitLevel.SELL)
    live.live.since = None
    assert "only allows selling" in live.refused()
    live.day = targets(account="live", target={"weights": [], "cash": "1"})
    assert live.run("run", "--targets", live.day) == 0
    assert [order.side for order in live.broker.placed] == [OrderSide.SELL]


def test_buys_are_refused_under_a_sell_permit(live) -> None:
    """목표가 현금이라고 해도 매수 하나는 다시 막는다.

    @doc: knowledge/semantic/design/EngineTrading.md#82-실전에서만-보는-것
    """
    live.level(PermitLevel.SELL)
    guard = LiveGuard.from_env(live.paths, live.answers(), live.env)
    asked = {"now": OPEN, "targets_sha256": None, "cash_only": True, "dry_run": False}
    assert guard.refusal(**asked, placing=OrderSide.SELL) is None
    assert "selling" in guard.refusal(**asked, placing=OrderSide.BUY)


@pytest.mark.parametrize("level", [PermitLevel.ASK, PermitLevel.RUN])
def test_an_unfinished_leave_buys_nothing(live, targets, level: PermitLevel) -> None:
    """물러나기의 요청이 남았거나 있는지 모르면 승인이 있어도 앞 묶음으로 시작하지 않고, 도는 중에 생기면 남은 매수를 내지 않는다. 시험
    회차와, 현금 목표로 파는 것과, `sell` 허가의 팔기는 그대로 된다.

    @doc: knowledge/semantic/design/EngineTrading.md#82-실전에서만-보는-것
    """
    live.level(level)
    live.approve()
    live.live.leaving = "the leave request is not finished"
    assert "leave request" in live.refused()
    assert live.run("run", "--targets", live.day, "--dry-run") == 0 and live.broker.placed == []
    guard = LiveGuard.from_env(live.paths, live.answers(), live.env)
    digest = hashlib.sha256(Path(live.day).read_bytes()).hexdigest()
    asked = {"now": OPEN, "targets_sha256": digest, "dry_run": False}
    assert "leave" in guard.refusal(**asked, cash_only=False, placing=OrderSide.BUY)
    assert "leave" in guard.refusal(**asked, cash_only=True, placing=OrderSide.BUY)
    assert guard.refusal(**asked, cash_only=False, placing=OrderSide.SELL) is None
    assert guard.refusal(**asked, cash_only=True) is None
    live.level(PermitLevel.SELL)
    live.day = targets(account="live", target={"weights": [], "cash": "1"})
    assert live.run("run", "--targets", live.day) == 0
    assert [order.side for order in live.broker.placed] == [OrderSide.SELL]


def test_the_leave_request_is_looked_for_in_the_ledger(tmp_path: Path) -> None:
    """요청이 있으면 까닭이고, 장부의 폴더가 없거나 정하지 않았거나 볼 수 없는 것은 요청이 없는 것이 아니다. 링크와 깨진 파일도 있는 것이다.

    @doc: knowledge/semantic/design/EngineTrading.md#82-실전에서만-보는-것
    """
    ledger, env = tmp_path / "ledger", {}
    access = LiveAccess(AccountPaths(tmp_path / "account"), env, lambda: OPEN)
    leaving = access.inputs().leaving
    assert "unknown" in leaving()
    env["ROBOFRAMEWORK_LIVE_LEDGER_DIR"] = str(ledger)
    assert "unknown" in leaving()
    ledger.mkdir()
    assert leaving() is None
    (ledger / LEAVE_REQUEST_FILE).symlink_to(tmp_path / "nothing")
    assert "not finished" in leaving()
    (ledger / LEAVE_REQUEST_FILE).unlink()
    if os.geteuid() != 0:
        ledger.chmod(0)
        assert "unknown" in leaving()
        ledger.chmod(0o700)
    assert leaving() is None


def test_only_on_known_trading_days(live) -> None:
    """휴장일, 모르는 해, 깨진 파일, 없는 변수는 모두 거절이다. 시험 회차도 같다.

    @doc: knowledge/semantic/design/EngineTrading.md#82-실전에서만-보는-것
    """
    holidays = Path(live.env["ROBOFRAMEWORK_MARKET_HOLIDAYS"])
    for text in ('{"2026": ["2026-12-24"]}', '{"2025": []}', "{", "[" * 100_000, None):
        if text is None:
            del live.env["ROBOFRAMEWORK_MARKET_HOLIDAYS"]
        else:
            holidays.write_text(text, encoding="utf-8")
        assert "trading day" in live.refused()
        live.refused("--dry-run")


def test_the_start_window(live) -> None:
    """개장 앞과 30분 뒤는 시작하지 않는다. 늦게 여는 날은 그날의 개장부터 센다.

    @doc: knowledge/semantic/design/EngineTrading.md#82-실전에서만-보는-것
    """
    for now in (OPEN - SECOND, OPEN + 30 * MINUTE + SECOND):
        assert "after the opening" in live.refused(now=now)
    late = '{"2026": {"holidays": [], "late_open": {"2026-12-24": "10:00"}}}'
    Path(live.env["ROBOFRAMEWORK_MARKET_HOLIDAYS"]).write_text(late, encoding="utf-8")
    live.refused(now=OPEN + 30 * MINUTE)
    assert live.run("run", "--targets", live.day, now=OPEN + 90 * MINUTE) == 0


@pytest.mark.parametrize("what", ["late", "revoked", "lowered"])
def test_orders_left_are_not_sent_when_it_changes(live, what: str) -> None:
    """첫 주문 뒤에 45분이 지나거나 허가가 사라지거나 낮아지면 남은 주문을 내지 않는다.

    @doc: knowledge/semantic/design/EngineTrading.md#82-실전에서만-보는-것
    """
    def change(request) -> None:
        if what == "late":
            live.clock.now = OPEN + 45 * MINUTE + SECOND
        elif what == "revoked":
            live.live.permit = None
        else:
            live.level(PermitLevel.READ)

    live.broker.on_place = change
    assert live.run("run", "--targets", live.day) == 1
    assert len(live.broker.placed) == 1
    assert live.last()["status"] == "live_refused" and "while placing" in live.last()["message"]
    assert OrderJournal(live.paths.folder).view().runs == {"2026-12-24-daily": "live_refused"}


def test_orders_go_on_until_forty_five_minutes(live) -> None:
    """@doc: knowledge/semantic/design/EngineTrading.md#82-실전에서만-보는-것"""
    live.broker.on_place = lambda request: setattr(live.clock, "now", OPEN + 45 * MINUTE)
    assert live.run("run", "--targets", live.day) == 0 and len(live.broker.placed) == 2


@pytest.mark.parametrize("text", [None, "{"])
def test_the_switch_is_off_without_a_file(live, text: str | None, capsys: pytest.CaptureFixture[str]) -> None:
    """스위치 파일이 없거나 깨졌으면 꺼짐이라 조회도 주문도 0건이다. 아직 켜는 길은 없다.

    @doc: knowledge/semantic/design/EngineTrading.md#63-자동-투자-스위치
    """
    live.paths.auto_trading_file.unlink()
    if text is not None:
        live.paths.auto_trading_file.write_text(text, encoding="utf-8")
    assert live.run("auto", "on") == 1 and live.run("auto", "status") == 0 and live.run("status") == 0
    assert capsys.readouterr().out.count("auto trading: off") == 2
    assert live.run("run", "--targets", live.day) == 4
    assert live.broker.reads == live.reads and live.broker.placed == []


def test_a_new_live_folder_cannot_be_turned_on(tmp_path: Path) -> None:
    """받아들이기 앞이라 기록이 계좌의 종류를 몰라도 실전으로 정했으면 켜지 않는다. 모의는 지금처럼 켜짐이다.

    @doc: knowledge/semantic/design/EngineTrading.md#63-자동-투자-스위치
    """
    paths = AccountPaths(tmp_path / "new")
    with pytest.raises(AutoSwitchError) as caught:
        set_auto_switch(paths, enabled=True, by="command", reason=None, at=OPEN, account=AccountMode.LIVE)
    assert caught.value.code == "live_account"
    assert not read_auto_switch(paths, AccountMode.LIVE).enabled and read_auto_switch(paths).enabled


def test_wrong_limits_are_refused_before_the_broker(live) -> None:
    """한도가 하나라도 빠졌거나, 모의의 파일이거나, 읽을 수 없으면 조회하기 앞에 거절한다. 고치면 그날 다시 돌 수 있다.

    @doc: knowledge/semantic/design/EngineRisk.md#34-계좌의-이름과-실전의-한도
    """
    risk = Path(live.env["ROBOFRAMEWORK_RISK_SETTINGS"])
    good = risk.read_text(encoding="utf-8")
    for text, why in (
        (good.replace("max_account_value = 12000000\n", ""), "max_account_value"),
        (good.replace('account = "live"\n', ""), "no account"),
        (good.replace('"live"', '"paper"'), "paper, not live"),
        ("=", "broken"),
    ):
        risk.write_text(text, encoding="utf-8")
        live.refused("--dry-run")
        assert why in live.refused() and live.last()["status"] == "live_refused"
    risk.write_text(good, encoding="utf-8")
    assert live.run("run", "--targets", live.day) == 0 and len(live.broker.placed) == 2


@pytest.mark.parametrize(("permit", "limit"), [(9_999_999, 12_000_000), (12_000_000, 9_999_999)])
def test_the_smaller_account_value_stops_buying(live, permit: int, limit: int) -> None:
    """총자산 1,000만 원이 허가나 한도 파일의 금액을 넘으면 매도만 나간다.

    @doc: knowledge/semantic/design/EngineRisk.md#34-계좌의-이름과-실전의-한도
    """
    live.live.permit = replace(live.live.permit, max_account_value=Decimal(permit))
    risk = Path(live.env["ROBOFRAMEWORK_RISK_SETTINGS"])
    risk.write_text(risk.read_text(encoding="utf-8").replace("= 12000000", f"= {limit}"), encoding="utf-8")
    assert live.run("run", "--targets", live.day) == 3
    assert [order.side for order in live.broker.placed] == [OrderSide.SELL]
    assert live.last()["decisions"][1]["reasons"] == ["account_value"]


def test_a_live_runner_cannot_be_made_without_the_checks(live) -> None:
    """검사, 스위치, 실전의 한도 가운데 하나라도 없으면 회차를 도는 것을 만들 수 없다.

    @doc: knowledge/semantic/design/EngineTrading.md#82-실전에서만-보는-것
    """
    risk = Path(live.env["ROBOFRAMEWORK_RISK_SETTINGS"])
    guard = LiveGuard.from_env(live.paths, live.answers(), live.env)
    whole = {
        "broker": live.broker, "gate": RiskGate(risk, AccountMode.LIVE), "journal": OrderJournal(live.paths.folder),
        "cost_model": ZeroCostModel(), "account": AccountMode.LIVE, "live": guard,
        "auto_switch": lambda: AutoSwitch(enabled=True),
    }  # fmt: skip
    OrderRunner(**whole)
    for change in ({"live": None}, {"auto_switch": None}, {"gate": RiskGate(risk)}, {"account": AccountMode.PAPER}):
        with pytest.raises(ValueError):
            OrderRunner(**whole | change)


def test_the_command_line_cannot_give_a_permit(live, monkeypatch) -> None:
    """기본 입력은 모두 모름이고, 명령줄의 진입점은 입력을 넘기지 않는다. 지금은 실전이 늘 거절된다.

    @doc: knowledge/semantic/design/EngineTrading.md#82-실전에서만-보는-것
    """
    unknown = LiveInputs()
    assert unknown.permit() is None and unknown.bundle_since() is None
    assert unknown.leaving() and unknown.wrong_account() and unknown.wrong_targets(Path("x"), None, date(2026, 12, 24))
    with pytest.raises(LivePermitError):
        unknown.record_account()
    entry = Path(inspect.getfile(cli)).with_name("__main__.py").read_text(encoding="utf-8")
    assert "live_inputs" not in entry
    made = []
    monkeypatch.setattr("roboframework.broker.kis.KisPaperBroker.from_env", lambda **options: made.append(options))
    for command in (("run", "--targets", live.day), ("run", "--targets", live.day, "--dry-run"), ("adopt",), ("fills",)):
        assert live.run(*command, inputs=False) == 1
        assert live.run(*command, own_broker=False) == 1
    assert made == [] and live.broker.reads == live.reads and live.broker.placed == []


def test_paper_does_not_look_at_any_of_it(make_world, targets) -> None:
    """모의는 허가를 묻지 않고, 휴일이나 늦은 시각, --name에도 지금처럼 돈다.

    @doc: knowledge/semantic/design/EngineTrading.md#82-실전에서만-보는-것
    """
    world = make_world("paper")
    late = OPEN + timedelta(hours=9)
    world.run("adopt")
    assert world.run("run", "--targets", targets(), now=late) == 0
    world.broker.fill_all()
    assert world.run("run", "--targets", targets(), "--name", "later", now=late) == 0
    assert world.live.calls == 0
    assert OrderJournal(world.paths.folder).view().runs.keys() == {"2026-12-24-daily", "2026-12-24-later"}
    assert RunStatus.LIVE_REFUSED.value not in world.journal().decode()
